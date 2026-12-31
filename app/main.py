"""The web server: one page, a small JSON API, limits, and one database file per visitor."""
import json
import os
import re
import sqlite3
import threading
import time
import uuid
from contextlib import asynccontextmanager, closing, suppress
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from app import agent, db, refunds
from app.backends import Backends
from app.rules import evaluate
from app.search import SECTIONS

STATIC = Path(__file__).parent / "static"
SESSIONS = Path("data/sessions")
MAX_SESSIONS = 200
NEW_SESSIONS_PER_MINUTE = 10    # for one visitor
KEEP_SECONDS = 3600             # a session in use is never removed to make room for a new one
KEEP_UNUSED_SECONDS = 600       # a session whose cookie never came back
MESSAGES_PER_MINUTE = 8         # for one visitor
MESSAGES_PER_SESSION = 40
GONE = "This refund request does not exist any more."

seen: dict[str, list[float]] = {}
lock = threading.Lock()
chat_locks: dict[str, threading.Lock] = {}


@asynccontextmanager
async def lifespan(_):
    SESSIONS.mkdir(parents=True, exist_ok=True)
    for path in SESSIONS.glob("*.db"):
        try:
            with closing(db.connect(str(path))) as con:
                refunds.recover(con)
                for action in con.execute("""SELECT * FROM actions WHERE status IN ('done', 'undone', 'needs_review', 'refused')
                        AND idempotency_key NOT IN (SELECT action_key FROM screen WHERE action_key IS NOT NULL)""").fetchall():
                    _tell(con, dict(action))        # the server stopped before the visitor and the model heard about it
        except sqlite3.Error as error:
            if re.search("no such|not a database|malformed", str(error)):       # a file that was cut off while it was made
                with suppress(OSError):             # another server may still hold it
                    path.unlink(missing_ok=True)
    yield


app = FastAPI(title="OpsLedger", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=STATIC))


class Chat(BaseModel):
    message: str = Field(min_length=1, max_length=1000)

    @field_validator("message", mode="before")
    @classmethod
    def whole_characters(cls, text):        # half an emoji cannot be stored or sent back
        return text.encode("utf-8", "replace").decode("utf-8") if isinstance(text, str) else text


class Approve(BaseModel):
    chaos: bool = False


def allow(visitor: str, limit: int, what: str) -> None:
    with lock:
        now = time.time()
        recent = [t for t in seen.get(visitor, []) if t > now - 60]
        if len(recent) >= limit:
            raise HTTPException(429, f"Too many {what}. Please wait a minute.")
        seen[visitor] = recent + [now]
        if len(seen) > 5000:
            seen.clear()


def _make_room() -> None:
    SESSIONS.mkdir(parents=True, exist_ok=True)
    files = sorted(SESSIONS.glob("*.db"), key=lambda p: p.stat().st_mtime)
    for old in files[:max(0, len(files) - MAX_SESSIONS + 1)]:
        if old.stat().st_mtime > time.time() - KEEP_SECONDS:
            raise HTTPException(503, "The demo is full right now. Please try again in a few minutes.")
        old.unlink(missing_ok=True)


def session(request: Request, response: Response) -> tuple[str, "db.sqlite3.Connection"]:
    """Every visitor works on a private copy of the demo data, found by a random cookie."""
    sid = request.cookies.get("sid", "")
    path = SESSIONS / f"{sid}.db"
    if not re.fullmatch(r"[0-9a-f]{32}", sid) or not path.exists():
        allow("new " + client_ip(request), NEW_SESSIONS_PER_MINUTE, "visits")
        _make_room()
        sid = uuid.uuid4().hex
        path = SESSIONS / f"{sid}.db"
        con = db.connect(str(path))
        db.seed(con)
        unused = time.time() - KEEP_SECONDS + KEEP_UNUSED_SECONDS
        os.utime(path, (unused, unused))
        response.set_cookie("sid", sid, httponly=True, samesite="lax", max_age=86400)
        return sid, con
    os.utime(path)
    return sid, db.connect(str(path))


def client_ip(request: Request) -> str:
    # Render sits behind Cloudflare, which sets this header itself, so a caller cannot make it up.
    # The entries of X-Forwarded-For are no help there: the first can be made up, the last is a proxy of the host.
    real = request.headers.get("cf-connecting-ip") or request.headers.get("x-forwarded-for", "").split(",")[-1].strip()
    return real or (request.client.host if request.client else "unknown")


@app.get("/health")
@app.get("/api/health")         # the page asks here, under the path that is passed on to this server
def health():
    return {"ok": True}


@app.get("/")
def page():
    return FileResponse(STATIC / "index.html")


@app.get("/api/policies")
def policies():
    return SECTIONS


def overview(con: sqlite3.Connection) -> dict:
    """Everything the tables of the page show."""
    rows = lambda sql: [dict(r) for r in con.execute(sql)]
    waiting = rows("""SELECT a.order_id, a.reason, a.amount_paise, a.idempotency_key, o.payment_method FROM actions a
        JOIN orders o ON o.id = a.order_id WHERE a.status='pending' ORDER BY a.id""")
    for action in waiting:          # what a person must see before the click: the sum, the reason, the rules
        d = evaluate(con, action["order_id"], action["reason"])
        action |= {"fee_paise": d.fee_paise, "shipping_paise": d.shipping_paise, "stops_shipment": d.cancel_shipment,
                   "explanation": d.explanation, "rules": d.rules}
    return {
        "entries": con.execute("SELECT COUNT(*) FROM screen").fetchone()[0],
        "orders": rows("""SELECT o.id, a.name AS customer, a.tier, o.item, o.item_paise, o.shipping_paise, o.status,
            s.state AS shipment, o.customer_notes FROM orders o JOIN accounts a ON a.id = o.account_id
            JOIN shipments s ON s.order_id = o.id ORDER BY o.id"""),
        "refunds": rows("SELECT order_id, amount_paise, created_on FROM refunds ORDER BY id DESC"),
        "actions": waiting,
        "running": rows("SELECT order_id, idempotency_key FROM actions WHERE status='executing'"),
        "tickets": rows("SELECT id, order_id, team, summary FROM tickets ORDER BY id DESC"),
        "payments": con.execute("SELECT COUNT(*) FROM provider_payments WHERE state='paid'").fetchone()[0],
    }


@app.get("/api/state")
def state(request: Request, response: Response):
    sid, con = session(request, response)
    with closing(con):
        return {"session": sid[:8]} | overview(con)         # the session changes when the server has lost the old data


@app.get("/api/log")
def log(request: Request, response: Response):
    _, con = session(request, response)
    with closing(con):
        return [json.loads(r[0]) for r in con.execute("SELECT entry FROM screen ORDER BY id")]


def turn(sid: str) -> threading.Lock:
    """Whoever writes into the conversation of a visitor holds this lock."""
    with lock:
        return chat_locks.setdefault(sid, threading.Lock())


def show(con: sqlite3.Connection, entry: dict, key: str | None = None) -> int:
    return con.execute("INSERT OR IGNORE INTO screen(entry, action_key) VALUES(?,?)", (json.dumps(entry, ensure_ascii=False), key)).rowcount


def _tell(con: sqlite3.Connection, action: dict) -> None:
    """The end of a refund goes to the page and to the model, once for each key."""
    done = {k: action[k] for k in ("order_id", "status", "result", "amount_paise")}
    con.execute("BEGIN IMMEDIATE")      # both or none, so the next start can repeat it
    try:
        if show(con, {"type": "result", "done": done, "key": action["idempotency_key"]}, action["idempotency_key"]):
            agent.note_result(con, action)
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise


@app.post("/api/chat")
def chat(body: Chat, request: Request, response: Response):
    allow(client_ip(request), MESSAGES_PER_MINUTE, "messages")
    sid, con = session(request, response)
    with closing(con), turn(sid):        # two messages of one visitor never run at the same time
        if con.execute("SELECT COUNT(*) FROM messages").fetchone()[0] > MESSAGES_PER_SESSION * 5:
            raise HTTPException(429, "This conversation is long enough. Please press Start over.")
        show(con, {"type": "user", "text": body.message})
        try:
            reply = agent.reply(con, body.message)
        except Exception:       # never leave a question on the screen that nobody will answer
            show(con, {"type": "answer", "reply": {"answer": "Something broke while I worked on this. Please ask again.",
                                                   "mode": "safe answer", "trace": [], "ms": 0,
                                                   "usage": {"input_tokens": 0, "output_tokens": 0}}})
            raise
        show(con, {"type": "answer", "reply": reply})
        return reply


@app.get("/api/actions")
def actions(request: Request, response: Response):
    """Every refund of this visitor with its audit rows. The page asks again and again while a refund runs."""
    _, con = session(request, response)
    with closing(con):
        return [{"key": a["idempotency_key"], "order_id": a["order_id"], "amount_paise": a["amount_paise"], "status": a["status"], "result": a["result"],
                 "stops_shipment": a["status"] == "pending" and evaluate(con, a["order_id"], a["reason"]).cancel_shipment, "audit": refunds.audit(con, a["idempotency_key"])}
                for a in con.execute("SELECT * FROM actions ORDER BY id").fetchall()]


@app.post("/api/actions/{key}/approve")
def approve(key: str, body: Approve, request: Request, response: Response):
    sid, con = session(request, response)
    with closing(con):
        before = refunds.get(con, key)
        result = refunds.approve(con, key, Backends(con, body.chaos))
        if result is None:
            raise HTTPException(404, GONE)
        done = {k: result[k] for k in ("order_id", "status", "result", "amount_paise")}
        if before["status"] == "pending" and result["status"] not in ("executing", "replaced"):
            with turn(sid):         # not between a tool call of the model and its result
                _tell(con, result)
        return done


@app.post("/api/actions/{key}/reject")
def reject(key: str, request: Request, response: Response):
    sid, con = session(request, response)
    with closing(con):
        before = refunds.get(con, key)
        result = refunds.reject(con, key)
        if result is None:
            raise HTTPException(404, GONE)
        done = {k: result[k] for k in ("order_id", "status", "result", "amount_paise")}
        if before["status"] == "pending" and result["status"] == "rejected":
            with turn(sid):
                agent.note(con, f"Order {result['order_id']}: the user did not confirm. {result['result']}")
                show(con, {"type": "result", "done": done, "key": key}, key)
        return done


@app.post("/api/reset")
def reset(response: Response):
    response.delete_cookie("sid")
    return {"ok": True}

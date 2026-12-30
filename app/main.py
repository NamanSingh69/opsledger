"""The web server: one page, a small JSON API, limits, and one database file per visitor."""
import re
import threading
import time
import uuid
from contextlib import asynccontextmanager, closing
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app import agent, db, llm, refunds
from app.backends import Backends

SESSIONS = Path("data/sessions")
MAX_SESSIONS = 200
MESSAGES_PER_MINUTE = 8         # for one visitor
MESSAGES_PER_SESSION = 40
MODEL_CALLS_PER_MINUTE = 14     # for all visitors together; the free plan allows 15
MODEL_CALLS_PER_DAY = 450       # the free plan allows 500

seen: dict[str, list[float]] = {}
calls: list[float] = []
lock = threading.Lock()
chat_locks: dict[str, threading.Lock] = {}


@asynccontextmanager
async def lifespan(_):
    SESSIONS.mkdir(parents=True, exist_ok=True)
    for path in SESSIONS.glob("*.db"):
        with closing(db.connect(str(path))) as con:
            refunds.recover(con)
    yield


app = FastAPI(title="OpsLedger", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


class Chat(BaseModel):
    message: str = Field(min_length=1, max_length=1000)


class Approve(BaseModel):
    chaos: bool = False


def limited_model(body: dict) -> dict:
    """Keeps the shared free quota. Over the limit, the agent answers from rules and documents only."""
    with lock:
        now = time.time()
        calls[:] = [t for t in calls if t > now - 86400]
        if len(calls) >= MODEL_CALLS_PER_DAY or sum(t > now - 60 for t in calls) >= MODEL_CALLS_PER_MINUTE:
            raise llm.ModelUnavailable("the demo's own limit is reached")
        calls.append(now)
    return llm.generate(body)


def allow(visitor: str) -> None:
    with lock:
        now = time.time()
        recent = [t for t in seen.get(visitor, []) if t > now - 60]
        if len(recent) >= MESSAGES_PER_MINUTE:
            raise HTTPException(429, "Too many messages. Please wait a minute.")
        seen[visitor] = recent + [now]
        if len(seen) > 5000:
            seen.clear()


def session(request: Request, response: Response) -> tuple[str, "db.sqlite3.Connection"]:
    """Every visitor works on a private copy of the demo data, found by a random cookie."""
    sid = request.cookies.get("sid", "")
    path = SESSIONS / f"{sid}.db"
    if not re.fullmatch(r"[0-9a-f]{32}", sid) or not path.exists():
        sid = uuid.uuid4().hex
        path = SESSIONS / f"{sid}.db"
        SESSIONS.mkdir(parents=True, exist_ok=True)
        for old in sorted(SESSIONS.glob("*.db"), key=lambda p: p.stat().st_mtime)[:-MAX_SESSIONS]:
            old.unlink(missing_ok=True)
        con = db.connect(str(path))
        db.seed(con)
        response.set_cookie("sid", sid, httponly=True, samesite="lax", max_age=86400)
        return sid, con
    return sid, db.connect(str(path))


def client_ip(request: Request) -> str:
    # The host's proxy appends the real address as the last entry; earlier entries can be made up by the caller.
    forwarded = request.headers.get("x-forwarded-for", "")
    return forwarded.split(",")[-1].strip() or (request.client.host if request.client else "unknown")


@app.get("/health")
def health():
    return {"ok": True}


@app.get("/")
def page():
    return FileResponse(Path(__file__).parent / "static" / "index.html")


@app.get("/api/state")
def state(request: Request, response: Response):
    _, con = session(request, response)
    with closing(con):
        rows = lambda sql: [dict(r) for r in con.execute(sql)]
        return {
            "orders": rows("""SELECT o.id, a.name AS customer, a.tier, o.item, o.item_paise, o.shipping_paise, o.status,
                s.state AS shipment, o.customer_notes FROM orders o JOIN accounts a ON a.id = o.account_id
                JOIN shipments s ON s.order_id = o.id ORDER BY o.id"""),
            "refunds": rows("SELECT order_id, amount_paise, created_on FROM refunds ORDER BY id DESC"),
            "actions": rows("""SELECT order_id, reason, amount_paise, idempotency_key FROM actions
                WHERE status='pending' ORDER BY id"""),
            "tickets": rows("SELECT id, order_id, team, summary FROM tickets ORDER BY id DESC"),
            "payments": con.execute("SELECT COUNT(*) FROM provider_payments WHERE state='paid'").fetchone()[0],
        }


@app.post("/api/chat")
def chat(body: Chat, request: Request, response: Response):
    allow(client_ip(request))
    sid, con = session(request, response)
    with lock:
        turn = chat_locks.setdefault(sid, threading.Lock())
    with closing(con), turn:        # two messages of one visitor never run at the same time
        if con.execute("SELECT COUNT(*) FROM messages").fetchone()[0] > MESSAGES_PER_SESSION * 5:
            raise HTTPException(429, "This conversation is long enough. Please press Start over.")
        return agent.reply(con, body.message, limited_model)


@app.post("/api/actions/{key}/approve")
def approve(key: str, body: Approve, request: Request, response: Response):
    _, con = session(request, response)
    with closing(con):
        before = refunds.get(con, key)
        result = refunds.approve(con, key, Backends(con, body.chaos))
        if result is None:
            raise HTTPException(404, "This action does not exist.")
        if before["status"] == "pending" and result["status"] != "executing":
            agent.note_result(con, result)
        return {k: result[k] for k in ("order_id", "status", "result", "amount_paise")}


@app.post("/api/actions/{key}/reject")
def reject(key: str, request: Request, response: Response):
    _, con = session(request, response)
    with closing(con):
        result = refunds.reject(con, key)
        if result is None:
            raise HTTPException(404, "This action does not exist.")
        agent.note(con, f"Order {result['order_id']}: the user did not confirm. {result['result']}")
        return {k: result[k] for k in ("order_id", "status", "result", "amount_paise")}


@app.post("/api/reset")
def reset(response: Response):
    response.delete_cookie("sid")
    return {"ok": True}

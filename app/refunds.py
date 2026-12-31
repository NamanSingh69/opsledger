"""Proposing and executing refunds. This is the only file that moves money or changes an order."""
import sqlite3
import time
import uuid
from contextlib import suppress

from app.backends import Backends, TemporaryError
from app.db import TODAY
from app.rules import evaluate, rupees

PAUSES = (0.4, 0.8)     # seconds between the 3 tries of one step (OUT §1)


def open_ticket(con: sqlite3.Connection, order_id: str | None, team: str, summary: str) -> int:
    return con.execute("INSERT INTO tickets(order_id, team, summary) VALUES(?,?,?)", (order_id, team, summary)).lastrowid


def record(con: sqlite3.Connection, key: str, step: str, outcome: str, note: str = "", ms: float | None = None) -> None:
    con.execute("INSERT INTO audit(action_key, step, outcome, note, ms, at) VALUES(?,?,?,?,?,?)", (key, step, outcome, note, ms, time.time()))


def audit(con: sqlite3.Connection, key: str) -> list[dict]:
    return [dict(r) for r in con.execute("SELECT step, outcome, note, ms, at FROM audit WHERE action_key=? ORDER BY id", (key,))]


def _steps(con, key) -> str:
    """The same rows as text, for the ticket and for the model."""
    return "; ".join(f"{r['step']}: {r['note']}" for r in audit(con, key) if r["step"] not in ("prepared", "confirmed", "ticket", "finished"))


def propose(con: sqlite3.Connection, order_id: str, reason: str) -> dict | None:
    """Write down a refund that waits for a click. None when the rules do not allow it."""
    d = evaluate(con, order_id, reason)
    if d is None or d.outcome != "eligible":
        return None
    key = uuid.uuid4().hex
    # Only the newest request can wait for a click, so the screen never offers an old one.
    con.execute("BEGIN IMMEDIATE")
    try:
        for old in con.execute("UPDATE actions SET status='replaced', result='Replaced by a newer request. Nothing was changed.' "
                               "WHERE status='pending' RETURNING idempotency_key").fetchall():
            record(con, old[0], "finished", "replaced", "a newer request took its place")
        con.execute("INSERT INTO actions(order_id, reason, amount_paise, idempotency_key) VALUES(?,?,?,?)",
                    (order_id, reason, d.amount_paise, key))
        record(con, key, "prepared", "ok", f"{rupees(d.amount_paise)} by {', '.join(d.rules)}")
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise
    return get(con, key)


def get(con: sqlite3.Connection, key: str) -> dict | None:
    row = con.execute("SELECT * FROM actions WHERE idempotency_key=?", (key,)).fetchone()
    return dict(row) if row else None


def approve(con: sqlite3.Connection, key: str, backends: Backends) -> dict | None:
    """Run an action after the click. Calling it again with the same key only returns the first result."""
    action = get(con, key)
    if action is None:
        return None
    try:
        # Only one caller can move the row from pending to executing. The index one_live_action in db.py
        # also stops a second action for the same order.
        won = con.execute("UPDATE actions SET status='executing' WHERE idempotency_key=? AND status='pending'",
                          (key,)).rowcount
    except sqlite3.IntegrityError:
        _finish(con, key, "refused", "Another refund for this order is already running or finished. Nothing was paid.")
        return get(con, key)
    if not won:
        return _wait(con, key)
    try:
        return _run(con, key, action, backends)
    except sqlite3.Error as error:      # the database failed in the middle: lock the order and tell Operations
        if con.in_transaction:
            con.execute("ROLLBACK")
        with suppress(sqlite3.Error):
            record(con, key, "database", "failed", f"failed ({error}), so check the payment and the shipment")
        return _unclear(con, key, action["order_id"])


def _run(con, key: str, action: dict, backends: Backends) -> dict:
    """The steps of one confirmed refund."""
    record(con, key, "confirmed", "ok", "by a click on the page")

    order_id, amount = action["order_id"], action["amount_paise"]
    d = evaluate(con, order_id, action["reason"])
    if d.outcome != "eligible" or d.amount_paise != amount:
        told = ""
        con.execute("BEGIN IMMEDIATE")      # ticket and result together
        if d.outcome == "escalate":         # a person has to decide now, so a person has to hear of it
            ticket = open_ticket(con, order_id, d.team, d.explanation)
            record(con, key, "ticket", "ok", f"Ticket {ticket}, {d.team}")
            told = f" Ticket {ticket} is with the {d.team} team."
        _finish(con, key, "refused", f"The rules no longer allow this refund. Nothing was changed. {d.explanation}{told}")
        con.execute("COMMIT")
        return get(con, key)

    before = con.execute("SELECT state FROM shipments WHERE order_id=?", (order_id,)).fetchone()[0]
    touched = stopped = False
    try:
        if d.cancel_shipment:
            touched = True      # from here on it may be stopped, even if the reply gets lost
            _retry(lambda: backends.stop_shipment(order_id), con, key, "stop shipment")
            stopped = True
        _retry(lambda: backends.pay(key, order_id, amount), con, key, "refund")
        paid = True
    except Exception:
        # The money may or may not have gone out. Ask the provider, and close the key so it cannot pay later.
        try:
            paid = _retry(lambda: backends.void(key, order_id, amount), con, key, "ask the provider") == "paid"
            record(con, key, "answer of the provider", "info", "the money was sent" if paid else "no payment, and the closed key can never pay later")
        except Exception:
            return _unclear(con, key, order_id)

    if paid:
        try:
            return _paid(con, key, order_id, amount, d.cancel_shipment)
        except sqlite3.Error as error:
            if con.in_transaction:
                con.execute("ROLLBACK")
            record(con, key, "writing the refund", "failed", f"failed ({error})")
            return _unclear(con, key, order_id)

    if touched:
        try:
            _retry(lambda: backends.restore_shipment(order_id, before), con, key, "restore shipment")
        except Exception:
            return _unclear(con, key, order_id, f"No money was sent. The shipment {'is' if stopped else 'may be'} still stopped.")
    con.execute("BEGIN IMMEDIATE")      # ticket and result together
    steps = _steps(con, key)
    ticket = open_ticket(con, order_id, "Operations", f"Refund of {rupees(amount)} failed, no money was sent. {steps}")
    record(con, key, "ticket", "ok", f"Ticket {ticket}, Operations")
    shipment = " The shipment was stopped and is moving again." if stopped else " The shipment is in its old state." if touched else ""
    _finish(con, key, "undone", f"No money was sent.{shipment} "
                                f"Ticket {ticket} is with the Operations team. Steps: {steps}.")
    con.execute("COMMIT")
    return get(con, key)


def _wait(con, key) -> dict:
    """The second click of a double click waits for the first one, so both get the same result."""
    for _ in range(300):
        if get(con, key)["status"] != "executing":
            break
        time.sleep(0.1)
    return get(con, key)


def reject(con: sqlite3.Connection, key: str) -> dict | None:
    if con.execute("UPDATE actions SET status='rejected', result='Not confirmed. Nothing was changed.' "
                   "WHERE idempotency_key=? AND status='pending'", (key,)).rowcount:
        record(con, key, "finished", "rejected", "not confirmed")
    return get(con, key)


def recover(con: sqlite3.Connection) -> list[dict]:
    """After a crash: an action that is still 'executing' was cut off. Lock the order and tell Operations."""
    found = []
    for key, order_id in con.execute("SELECT idempotency_key, order_id FROM actions WHERE status='executing'").fetchall():
        record(con, key, "server", "failed", "stopped during this refund, so check the payment and the shipment")
        found.append(_unclear(con, key, order_id))
    return found


def _retry(step, con, key: str, name: str):
    for attempt in range(1, 4):
        start = time.perf_counter()
        try:
            result = step()
            ms = (time.perf_counter() - start) * 1000
            record(con, key, name, "ok", f"ok on try {attempt}, {ms:.1f} ms", ms)
            return result
        except (TemporaryError, TimeoutError) as error:
            pause = f", next try after {PAUSES[attempt - 1]} s" if attempt < 3 else ", no more tries"
            record(con, key, name, "failed", f"try {attempt} failed ({error}){pause}", (time.perf_counter() - start) * 1000)
            if attempt == 3:
                raise
            time.sleep(PAUSES[attempt - 1])


def _paid(con, key, order_id, amount, cancelled) -> dict:
    con.execute("BEGIN IMMEDIATE")      # refund row, order status and action change together or not at all
    con.execute("INSERT INTO refunds(order_id, amount_paise, idempotency_key, created_on) VALUES(?,?,?,?)",
                (order_id, amount, key, TODAY.isoformat()))
    con.execute("UPDATE orders SET status='refunded' WHERE id=?", (order_id,))
    _finish(con, key, "done", f"{rupees(amount)} refunded.{' The shipment was stopped.' if cancelled else ''} "
                              f"Steps: {_steps(con, key)}.")
    con.execute("COMMIT")
    return get(con, key)


def _unclear(con, key, order_id, known="It is not clear whether money was sent.") -> dict:
    con.execute("BEGIN IMMEDIATE")      # lock, ticket and result together, so a crash in between cannot open a second ticket
    con.execute("UPDATE orders SET status='locked' WHERE id=?", (order_id,))
    ticket = open_ticket(con, order_id, "Operations", f"Refund not finished, order locked. {known} {_steps(con, key)}")
    record(con, key, "ticket", "ok", f"Ticket {ticket}, Operations")
    _finish(con, key, "needs_review", f"{known} The order is locked and ticket "
                                      f"{ticket} is with the Operations team. Steps: {_steps(con, key)}.")
    con.execute("COMMIT")
    return get(con, key)


def _finish(con, key, status, result) -> None:
    con.execute("UPDATE actions SET status=?, result=? WHERE idempotency_key=?", (status, result, key))
    record(con, key, "finished", status)

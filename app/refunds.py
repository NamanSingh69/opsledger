"""Proposing and executing refunds. This is the only file that moves money or changes an order."""
import sqlite3
import time
import uuid

from app.backends import Backends, TemporaryError
from app.db import TODAY
from app.rules import evaluate, rupees

PAUSES = (0.4, 0.8)     # seconds between the 3 tries of one step (OUT §1)


def open_ticket(con: sqlite3.Connection, order_id: str | None, team: str, summary: str) -> int:
    return con.execute("INSERT INTO tickets(order_id, team, summary) VALUES(?,?,?)", (order_id, team, summary)).lastrowid


def propose(con: sqlite3.Connection, order_id: str, reason: str) -> dict | None:
    """Write down a refund that waits for a click. None when the rules do not allow it."""
    d = evaluate(con, order_id, reason)
    if d is None or d.outcome != "eligible":
        return None
    key = uuid.uuid4().hex
    # Only the newest request can wait for a click, so the screen never offers an old one.
    con.execute("UPDATE actions SET status='replaced', result='Replaced by a newer request. Nothing was changed.' "
                "WHERE status='pending'")
    con.execute("INSERT INTO actions(order_id, reason, amount_paise, idempotency_key) VALUES(?,?,?,?)",
                (order_id, reason, d.amount_paise, key))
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
        return get(con, key)

    order_id, amount = action["order_id"], action["amount_paise"]
    d = evaluate(con, order_id, action["reason"])
    if d.outcome != "eligible" or d.amount_paise != amount:
        _finish(con, key, "refused", f"The rules no longer allow this refund. Nothing was changed. {d.explanation}")
        return get(con, key)

    log: list[str] = []
    before = con.execute("SELECT state FROM shipments WHERE order_id=?", (order_id,)).fetchone()[0]
    touched = stopped = False
    try:
        if d.cancel_shipment:
            touched = True      # from here on it may be stopped, even if the reply gets lost
            _retry(lambda: backends.stop_shipment(order_id), "stop shipment", log)
            stopped = True
        _retry(lambda: backends.pay(key, order_id, amount), "refund", log)
        paid = True
    except Exception:
        # The money may or may not have gone out. Ask the provider, and close the key so it cannot pay later.
        try:
            paid = _retry(lambda: backends.void(key, order_id, amount), "ask the provider", log) == "paid"
            log.append(f"answer of the provider: {'the money was sent' if paid else 'no payment, key closed'}")
        except Exception:
            return _unclear(con, key, order_id, log)

    if paid:
        try:
            return _paid(con, key, order_id, amount, d.cancel_shipment, log)
        except sqlite3.Error as error:
            if con.in_transaction:
                con.execute("ROLLBACK")
            log.append(f"writing the refund: failed ({error})")
            return _unclear(con, key, order_id, log)

    if touched:
        try:
            _retry(lambda: backends.restore_shipment(order_id, before), "restore shipment", log)
        except Exception:
            return _unclear(con, key, order_id, log, f"No money was sent. The shipment {'is' if stopped else 'may be'} still stopped.")
    ticket = open_ticket(con, order_id, "Operations", f"Refund of {rupees(amount)} failed. " + "; ".join(log))
    shipment = " The shipment was stopped and is moving again." if stopped else " The shipment is in its old state." if touched else ""
    _finish(con, key, "undone", f"No money was sent.{shipment} "
                                f"Ticket {ticket} is with the Operations team. Steps: {'; '.join(log)}.")
    return get(con, key)


def reject(con: sqlite3.Connection, key: str) -> dict | None:
    con.execute("UPDATE actions SET status='rejected', result='Not confirmed. Nothing was changed.' "
                "WHERE idempotency_key=? AND status='pending'", (key,))
    return get(con, key)


def recover(con: sqlite3.Connection) -> int:
    """After a crash: an action that is still 'executing' was cut off. Lock the order and tell Operations."""
    rows = con.execute("SELECT idempotency_key, order_id FROM actions WHERE status='executing'").fetchall()
    for key, order_id in rows:
        _unclear(con, key, order_id, ["the server stopped during this refund, so check the payment and the shipment"])
    return len(rows)


def _retry(step, name: str, log: list[str]):
    for attempt in range(1, 4):
        start = time.perf_counter()
        try:
            result = step()
            log.append(f"{name}: ok on try {attempt}, {(time.perf_counter() - start) * 1000:.1f} ms")
            return result
        except (TemporaryError, TimeoutError) as error:
            pause = f", next try after {PAUSES[attempt - 1]} s" if attempt < 3 else ", no more tries"
            log.append(f"{name}: try {attempt} failed ({error}){pause}")
            if attempt == 3:
                raise
            time.sleep(PAUSES[attempt - 1])


def _paid(con, key, order_id, amount, cancelled, log) -> dict:
    con.execute("BEGIN IMMEDIATE")      # refund row, order status and action change together or not at all
    con.execute("INSERT INTO refunds(order_id, amount_paise, idempotency_key, created_on) VALUES(?,?,?,?)",
                (order_id, amount, key, TODAY.isoformat()))
    con.execute("UPDATE orders SET status='refunded' WHERE id=?", (order_id,))
    _finish(con, key, "done", f"{rupees(amount)} refunded.{' The shipment was stopped.' if cancelled else ''} "
                              f"Steps: {'; '.join(log)}.")
    con.execute("COMMIT")
    return get(con, key)


def _unclear(con, key, order_id, log, known="It is not clear whether money was sent.") -> dict:
    con.execute("UPDATE orders SET status='locked' WHERE id=?", (order_id,))
    ticket = open_ticket(con, order_id, "Operations", f"Refund not finished, order locked. {known} " + "; ".join(log))
    _finish(con, key, "needs_review", f"{known} The order is locked and ticket "
                                      f"{ticket} is with the Operations team. Steps: {'; '.join(log)}.")
    return get(con, key)


def _finish(con, key, status, result) -> None:
    con.execute("UPDATE actions SET status=?, result=? WHERE idempotency_key=?", (status, result, key))

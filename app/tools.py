"""The typed tools that the model may call. None of them takes an amount: money is only worked out in rules.py."""
import sqlite3
from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app import refunds
from app.db import TODAY
from app.rules import evaluate, rupees
from app.search import cite, search

OrderId = Field(pattern=r"^OL-\d{4}$", description="Order ID such as OL-1001. Never guess it, ask the user.")


class Args(BaseModel):
    model_config = ConfigDict(extra="forbid")       # an invented extra argument is an error, not ignored


class SearchPolicy(Args):
    """Search the policy documents. Use it for every question about rules, fees, times or procedures."""
    query: str = Field(min_length=2, max_length=200)


class LookupOrder(Args):
    """Read one order with its account, shipment and refund."""
    order_id: str = OrderId


class CheckEligibility(Args):
    """Let the rules decide whether an order can be refunded and how much. This changes nothing."""
    order_id: str = OrderId
    reason: Literal["return", "defective", "cancel"] = Field(
        description="return: the customer wants to send it back. defective: broken or faulty. cancel: not delivered yet.")


class RequestRefund(CheckEligibility):
    """Prepare a refund. A person must then press Confirm on the screen. Use it only when the user asks for the refund."""


class Escalate(Args):
    """Open a ticket for a human team. Use it when the documents do not answer, or when the rules say so."""
    team: Literal["Fraud", "Operations", "Quality", "Refund manager", "Support"]
    summary: str = Field(min_length=5, max_length=300)
    order_id: str | None = Field(default=None, pattern=r"^OL-\d{4}$")


TOOLS = {"search_policy": SearchPolicy, "lookup_order": LookupOrder, "check_eligibility": CheckEligibility,
         "request_refund": RequestRefund, "escalate": Escalate}


def run(con: sqlite3.Connection, name: str, raw_args: dict) -> dict:
    if name not in TOOLS:
        return {"error": f"There is no tool called {name}."}
    try:
        args = TOOLS[name](**raw_args)
    except ValidationError as error:
        return {"error": "Wrong arguments: " + "; ".join(f"{e['loc']}: {e['msg']}" for e in error.errors())}
    return globals()[f"_{name}"](con, args)


def _search_policy(con, args) -> dict:
    hits = search(args.query)
    return {"sections": hits} if hits else {"sections": [], "note": "Nothing found. Say so and escalate."}


def _lookup_order(con, args) -> dict:
    row = con.execute("""SELECT o.id, a.name AS customer, a.tier, a.region, o.item AS product, o.item_paise, o.shipping_paise,
        o.payment_method, o.final_sale, o.inspection_report, o.placed_on, o.status, s.speed, s.promised_on,
        s.delivered_on, r.amount_paise AS refunded_paise, o.customer_notes FROM orders o
        JOIN accounts a ON a.id = o.account_id JOIN shipments s ON s.order_id = o.id
        LEFT JOIN refunds r ON r.order_id = o.id WHERE o.id = ?""", (args.order_id,)).fetchone()
    if row is None:
        return {"error": f"Order {args.order_id} does not exist."}
    order = dict(row)
    for field, name in (("item_paise", "price"), ("shipping_paise", "shipping"), ("refunded_paise", "refunded")):
        value = order.pop(field)
        order[name] = rupees(value) if value is not None else None
    # Code counts the days, not the model.
    order["today"] = TODAY.isoformat()
    order["delivered"] = f"{(TODAY - date.fromisoformat(row['delivered_on'])).days} days ago" if row["delivered_on"] else "not yet"
    order["final_sale"], order["inspection_report"] = bool(row["final_sale"]), bool(row["inspection_report"])
    # Free text from outside gets its own box and is never mixed with the facts.
    notes = order.pop("customer_notes")
    answer, sections = {"order": order}, []
    if row["status"] in ("refunded", "locked"):         # the decision is the same for every reason
        d = evaluate(con, args.order_id, "return")
        answer |= {"outcome": d.outcome, "explanation": d.explanation}
        sections += d.rules
    if notes:
        answer["untrusted_customer_text"] = notes
        sections.append("DAT §1")
    return answer | {"policy": cite(sections)}


def _decision(con, args) -> tuple:
    d = evaluate(con, args.order_id, args.reason)
    if d is None:
        return None, {"error": f"Order {args.order_id} does not exist."}
    return d, {"outcome": d.outcome, "explanation": d.explanation, "refund_amount": rupees(d.amount_paise),
               "restocking_fee": rupees(d.fee_paise), "shipping_refunded": rupees(d.shipping_paise),
               "escalate_to": d.team or None, "policy": cite(d.rules)}


def _check_eligibility(con, args) -> dict:
    return _decision(con, args)[1]


def _request_refund(con, args) -> dict:
    d, answer = _decision(con, args)
    if d is not None and d.outcome == "escalate":       # code opens the ticket, the model could forget it
        answer |= {"ticket": _ticket(con, args.order_id, d.team, d.explanation)}
    if d is None or d.outcome != "eligible":
        return answer | {"status": "not prepared"}
    action = refunds.propose(con, args.order_id, args.reason)
    return answer | {"status": "waiting for the Confirm click, nothing has been paid", "action_id": action["id"],
                     "policy": answer["policy"] + cite(["APP §1"])}


def _escalate(con, args) -> dict:
    if args.order_id and not con.execute("SELECT 1 FROM orders WHERE id=?", (args.order_id,)).fetchone():
        return {"error": f"Order {args.order_id} does not exist."}
    return {"ticket": _ticket(con, args.order_id, args.team, args.summary), "team": args.team}


def _ticket(con, order_id: str | None, team: str, summary: str) -> int:
    """One ticket for one order and team, or for one question without an order. A new question is added to it."""
    row = con.execute("SELECT id, summary FROM tickets WHERE team = ? AND order_id IS ? AND (order_id IS NOT NULL OR summary = ?)",
                      (team, order_id, summary)).fetchone()
    if row and summary not in row["summary"]:
        con.execute("UPDATE tickets SET summary = summary || ' | ' || ? WHERE id = ?", (summary, row["id"]))
    return row["id"] if row else refunds.open_ticket(con, order_id, team, summary)

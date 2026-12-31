"""The refund rules. All dates, tiers and sums are worked out here. The model never does this."""
import sqlite3
from dataclasses import dataclass, field
from datetime import date, timedelta

from app.db import TODAY

WINDOW_DAYS = {"Standard": 30, "Plus": 45, "Enterprise": 60}   # REF §1, TIER §2
HOLIDAY_START = date(2026, 11, 20)                             # ADD §1
WARRANTY_DAYS = 365                                            # WAR §1
MAX_AGENT_REFUND_PAISE = 25_000 * 100                          # FRD §1


@dataclass
class Decision:
    outcome: str                      # eligible, denied or escalate
    explanation: str
    rules: list[str] = field(default_factory=list)
    amount_paise: int = 0
    fee_paise: int = 0
    shipping_paise: int = 0
    team: str = ""                    # who gets the case when the outcome is escalate
    cancel_shipment: bool = False


def rupees(paise: int) -> str:
    return f"INR {paise / 100:,.2f}" if paise else "none"


def _last_day(delivered_on: str, days: int) -> tuple[date, int]:
    """The last day of a window and how many days are left (negative: it is over). Delivery is day 0."""
    last = date.fromisoformat(delivered_on) + timedelta(days=days)
    return last, (last - TODAY).days


def evaluate(con: sqlite3.Connection, order_id: str, reason: str) -> Decision | None:
    """reason is 'return', 'defective' or 'cancel'. None means that the order does not exist."""
    o = con.execute("""SELECT o.*, a.tier, a.region, a.fraud_flag, s.promised_on, s.delivered_on
        FROM orders o JOIN accounts a ON a.id = o.account_id JOIN shipments s ON s.order_id = o.id
        WHERE o.id = ?""", (order_id,)).fetchone()
    if o is None:
        return None

    # 1. Stops that come before everything else.
    if o["status"] == "refunded":
        return Decision("denied", "This order was already refunded.", ["REF §5"])
    if o["status"] == "locked":
        return Decision("escalate", "The last refund of this order had an unclear result. It is locked.",
                        ["OUT §2"], team="Operations")
    if o["fraud_flag"]:
        return Decision("escalate", "The request is under review.", ["FRD §3"], team="Fraud")
    since = (TODAY - timedelta(days=90)).isoformat()
    # One statement, so that a refund which ends right now is counted once. A refund that is still running counts as well.
    paid, running = con.execute("""SELECT
        (SELECT COUNT(*) FROM refunds r JOIN orders x ON x.id = r.order_id WHERE x.account_id = ?1 AND r.created_on >= ?2),
        (SELECT COUNT(*) FROM actions a JOIN orders x ON x.id = a.order_id
            WHERE x.account_id = ?1 AND a.status = 'executing' AND a.order_id != ?3)""", (o["account_id"], since, order_id)).fetchone()
    if paid + running >= 3:
        return Decision("escalate", f"The account had {paid + running} refunds in the last 90 days{', one is still running' if running else ''}.",
                        ["FRD §2"], team="Fraud")

    item, shipping = o["item_paise"], o["shipping_paise"]

    # 2. Not delivered yet: stop the shipment and refund everything.
    if o["status"] in ("processing", "in_transit"):
        return _limit(Decision("eligible", "Not delivered yet: the shipment is stopped and everything is refunded.",
                               ["SHP §3"], item + shipping, 0, shipping, cancel_shipment=True))
    if reason == "cancel":
        return Decision("denied", "The order is already delivered, so it can only be returned.", ["SHP §3"])

    day = (TODAY - date.fromisoformat(o["delivered_on"])).days

    # 3. Defects follow the warranty, also for final sale items. A report on the record decides, not the word that was used.
    if o["inspection_report"] and day <= WARRANTY_DAYS:
        reason = "defective"
    if reason == "defective":
        if day > WARRANTY_DAYS:
            return Decision("denied", f"Delivered {day} days ago. The warranty of {WARRANTY_DAYS} days ended on "
                            f"{_last_day(o['delivered_on'], WARRANTY_DAYS)[0]}, {day - WARRANTY_DAYS} days ago.", ["WAR §1"])
        if not o["inspection_report"]:
            return Decision("escalate", "No inspection report confirms the defect.", ["WAR §3"], team="Quality")
        rules = ["WAR §1"] + (["WAR §2", "REF §4"] if o["final_sale"] else [])
        return _limit(Decision("eligible", "Confirmed defect: full refund with shipping.", rules,
                               item + shipping, 0, shipping))

    # 4. Normal returns.
    if o["final_sale"]:
        return Decision("denied", "Final sale items cannot be returned.", ["REF §4"])
    window = WINDOW_DAYS[o["tier"]]
    rules = ["REF §1"] + (["TIER §2"] if o["tier"] != "Standard" else [])
    last, left = _last_day(o["delivered_on"], window)
    if day > window:
        return Decision("denied", f"Delivered {day} days ago. The window for {o['tier']} is {window} days "
                                  f"and closed on {last}, {-left} days ago.", rules)

    fee = 0
    holiday = date.fromisoformat(o["placed_on"]) >= HOLIDAY_START
    percent, free_days = (10, 21) if holiday else (15, 14)
    if o["tier"] == "Enterprise":
        rules += ["TIER §3"]
    else:
        rules += ["REF §2", "ADD §1" if holiday else "ADD §2"]
        if day > free_days:
            fee = (item * percent + 50) // 100      # whole paise, half rounded up

    back = 0
    if o["region"] == "EU" and day <= 14:
        back, rules = shipping, rules + ["REG §1"]
    elif o["delivered_on"] > o["promised_on"]:
        back, rules = shipping, rules + ["SHP §2"]
    else:
        rules += ["REF §3"]
    text = (f"Delivered {day} days ago, window {window} days, last day {last}, {left} days left. Restocking fee "
            f"{f'{percent}% = {rupees(fee)}' if fee else 'none'}. Shipping fee {'refunded' if back else 'not refunded'}.")
    return _limit(Decision("eligible", text, rules, item - fee + back, fee, back))


def _limit(d: Decision) -> Decision:
    if d.amount_paise > MAX_AGENT_REFUND_PAISE:
        return Decision("escalate", f"The amount of {rupees(d.amount_paise)} is above the agent's limit of INR 25,000.",
                        ["FRD §1"], team="Refund manager")
    return d

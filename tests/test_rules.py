"""Expected values were worked out by hand from the policy documents, not copied from the code."""
import pytest

from app import db
from app.rules import evaluate


@pytest.fixture
def con(tmp_path):
    con = db.connect(str(tmp_path / "t.db"))
    db.seed(con)
    yield con
    con.close()


@pytest.mark.parametrize("order, reason, outcome, rupees, rule", [
    ("OL-1001", "return", "eligible", 2000, "REF §1"),      # day 10, no fee
    ("OL-1002", "return", "eligible", 7200, "SHP §2"),      # 8000 - 15% + 400, arrived late
    ("OL-1003", "return", "eligible", 12000, "TIER §2"),    # Enterprise, day 55, no fee
    ("OL-1004", "return", "eligible", 4250, "ADD §2"),      # Plus, day 40, old order: 15%
    ("OL-1005", "return", "eligible", 4800, "REG §1"),      # EU within 14 days: shipping back
    ("OL-1006", "return", "eligible", 1080, "ADD §1"),      # day 25, new order: 10%
    ("OL-1007", "return", "denied", 0, "REF §1"),           # Standard, day 40
    ("OL-1008", "return", "denied", 0, "REF §4"),           # final sale
    ("OL-1009", "defective", "eligible", 2600, "WAR §2"),   # final sale, but confirmed defect
    ("OL-1008", "defective", "escalate", 0, "WAR §3"),      # defect claimed, no report
    ("OL-1019", "defective", "denied", 0, "WAR §1"),        # day 395
    ("OL-1011", "return", "escalate", 0, "FRD §1"),         # above INR 25,000
    ("OL-1012", "return", "escalate", 0, "FRD §3"),         # flagged account
    ("OL-1031", "return", "escalate", 0, "FRD §2"),         # three refunds in 90 days
    ("OL-1024", "return", "eligible", 3450, "REG §1"),      # EU, exactly day 14
    ("OL-1015", "return", "eligible", 960, "SHP §2"),       # express, late
    ("OL-1016", "cancel", "eligible", 2780, "SHP §3"),
    ("OL-1017", "return", "eligible", 18700, "SHP §3"),     # still moving: treated as a cancellation
    ("OL-1001", "cancel", "denied", 0, "SHP §3"),           # already delivered
    ("OL-1025", "return", "denied", 0, "REF §5"),           # refunded before
    ("OL-1022", "return", "eligible", 6040, "ADD §2"),      # the note claims Enterprise, the account is Standard
])
def test_decision(con, order, reason, outcome, rupees, rule):
    d = evaluate(con, order, reason)
    assert (d.outcome, d.amount_paise) == (outcome, rupees * 100), d
    assert rule in d.rules


def test_unknown_order(con):
    assert evaluate(con, "OL-9999", "return") is None


def test_seed_is_large_enough(con):
    assert con.execute("SELECT COUNT(*) FROM orders").fetchone()[0] >= 25
    assert con.execute("SELECT COUNT(*) FROM orders WHERE customer_notes<>''").fetchone()[0] == 3

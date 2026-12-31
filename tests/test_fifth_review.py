"""Faults that a review found after the submission, on 31 December. Each test failed before its fix."""
import pytest

from app import agent, grounding, llm, refunds
from app.rules import evaluate
from tests.test_agent import con, model  # noqa: F401

BOTH = [("request_refund", {"order_id": "OL-1001", "reason": "return"}), ("request_refund", {"order_id": "OL-1005", "reason": "return"})]


def test_two_refunds_in_one_message_say_which_one_is_not_prepared(con):
    r = agent.reply(con, "Refund both OL-1001 and OL-1005, they are returns.", model(
        *BOTH, "I have prepared both refunds: INR 2,000.00 for OL-1001 [REF §1] and INR 4,800.00 for OL-1005 [REF §1]. Please press Confirm [APP §1]."))
    assert r["mode"] == "model"
    assert "OL-1001 is not prepared any more" in r["answer"] and "OL-1005 is not prepared" not in r["answer"]


def test_the_same_refund_asked_for_twice_needs_no_such_sentence(con):
    r = agent.reply(con, "Refund OL-1001", model(BOTH[0], BOTH[0], "I have prepared the refund of INR 2,000.00 [REF §1]. Please press Confirm [APP §1]."))
    assert "not prepared any more" not in r["answer"]


def overlapping(con):
    """Asha has two refunds, a third one is running, and a fourth one waits for its click."""
    for order in ("OL-1001", "OL-1002"):
        refunds.approve(con, refunds.propose(con, order, "return")["idempotency_key"], refunds.Backends(con))
    third = refunds.propose(con, "OL-1013", "return")["idempotency_key"]
    con.execute("UPDATE actions SET status='executing' WHERE idempotency_key=?", (third,))
    return third


def test_a_running_refund_counts_for_the_fraud_limit(con):
    overlapping(con)
    d = evaluate(con, "OL-1022", "return")
    assert (d.outcome, d.team) == ("escalate", "Fraud")
    assert evaluate(con, "OL-1005", "return").outcome == "eligible"         # another account


def test_a_running_refund_does_not_count_against_itself(con):
    overlapping(con)
    assert evaluate(con, "OL-1013", "return").outcome == "eligible"


def test_a_click_that_the_fraud_limit_stops_opens_a_ticket(con):
    for order in ("OL-1001", "OL-1002"):
        refunds.approve(con, refunds.propose(con, order, "return")["idempotency_key"], refunds.Backends(con))
    key = refunds.propose(con, "OL-1022", "return")["idempotency_key"]      # allowed at this moment
    con.execute("INSERT INTO actions(order_id, reason, amount_paise, idempotency_key, status) VALUES('OL-1013', 'return', 150000, 'k', 'executing')")
    result = refunds.approve(con, key, refunds.Backends(con))
    assert result["status"] == "refused" and "Ticket 1 is with the Fraud team" in result["result"]
    assert [tuple(t) for t in con.execute("SELECT order_id, team FROM tickets")] == [("OL-1022", "Fraud")]
    assert not con.execute("SELECT 1 FROM refunds WHERE order_id='OL-1022'").fetchone()


CHECK = lambda order, reason="return": ("check_eligibility", {"order_id": order, "reason": reason})


@pytest.mark.parametrize("call, wrong", [
    (CHECK("OL-1001"), "Unfortunately OL-1001 is outside the return window [REF §1]."),
    (CHECK("OL-1001"), "OL-1001 is past its 30-day return window [REF §1]."),
    (CHECK("OL-1017", "cancel"), "OL-1017 has been cancelled [SHP §3]."),
    (CHECK("OL-1002"), "There is no fee for returning OL-1002 [REF §2]."),
])
def test_wrong_sentence_goes_back(con, call, wrong):
    assert agent.reply(con, "What about this order?", model(call, wrong, wrong))["mode"] == "safe answer"


@pytest.mark.parametrize("call, right", [
    (CHECK("OL-1007"), "OL-1007 is outside the return window [REF §1]."),
    (CHECK("OL-1001"), "OL-1001 is not outside the return window [REF §1]."),
    (CHECK("OL-1017", "cancel"), "OL-1017 can be cancelled, it has not been delivered yet [SHP §3]."),
])
def test_right_sentence_passes(con, call, right):
    assert agent.reply(con, "What about this order?", model(call, right, "x"))["mode"] == "model"


@pytest.mark.parametrize("words", ["The lamp isn't broken.", "It is undamaged.", "Nothing is defective.", "It was never broken.", "It is not damaged."])
def test_not_broken_in_other_words_is_no_defect_without_the_model(con, words):
    r = agent.reply(con, f"Can OL-1001 be returned? {words}", model(llm.ModelUnavailable("503")))
    assert "eligible" in r["answer"] and not con.execute("SELECT 1 FROM tickets").fetchone()


@pytest.mark.parametrize("words", ["It is broken.", "It does not work, it is defective.", "It's not only damaged, it smells."])
def test_broken_is_still_a_defect_without_the_model(con, words):
    agent.reply(con, f"Can OL-1001 be returned? {words}", model(llm.ModelUnavailable("503")))
    assert con.execute("SELECT team FROM tickets").fetchone()[0] == "Quality"

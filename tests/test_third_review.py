"""Faults that a third review found. Each test failed before its fix."""
import pytest

from app import agent, grounding, llm, refunds, tools
from tests.test_agent import con, model  # noqa: F401


def then_down(*calls):
    """The model asks for the tools and is gone before it writes a sentence."""
    steps = iter([[{"functionCall": {"name": n, "args": a}} for n, a in calls]] if calls else [])

    def generate(body):
        parts = next(steps, None)
        if parts is None:
            raise llm.ModelUnavailable("503")
        return {"candidates": [{"content": {"role": "model", "parts": parts}}]}
    return generate


ASK = ("request_refund", {"order_id": "OL-1004", "reason": "return"})


@pytest.mark.parametrize("message", ["Sorry, the order is OL-1004.", "Yes, please go ahead and refund it."])
def test_text_without_the_model_names_the_waiting_refund(con, message):
    r = agent.reply(con, message, then_down(ASK))
    assert "INR 4,250.00 for OL-1004 is prepared" in r["answer"] and "has not been paid" in r["answer"]
    assert "Nothing was prepared" not in r["answer"]
    assert con.execute("SELECT COUNT(*) FROM tickets").fetchone()[0] == 0


def test_safe_answer_names_the_waiting_refund_and_opens_no_ticket(con):
    r = agent.reply(con, "Refund OL-1004", model(ASK, "You get INR 99.00.", "You get INR 98.00."))
    assert r["mode"] == "safe answer" and "INR 4,250.00 for OL-1004 is prepared" in r["answer"]
    assert con.execute("SELECT COUNT(*) FROM tickets").fetchone()[0] == 0


def test_refund_from_an_earlier_message_is_named_too(con):
    refunds.propose(con, "OL-1004", "return")
    r = agent.reply(con, "Is there a student discount?", then_down())
    assert "INR 4,250.00 for OL-1004 is prepared" in r["answer"]


@pytest.mark.parametrize("query, wrong, right", [
    ("restocking fee holiday", "A fee of 10% applies after 14 days [ADD §1].", "A fee of 10% applies after 21 days [ADD §1]."),
    ("return window tier days", "Standard accounts have 45 days [REF §1].", "Plus accounts have 45 days [TIER §2].")])
def test_number_must_stand_in_a_section_that_is_cited(con, query, wrong, right):
    call = ("search_policy", {"query": query})
    assert agent.reply(con, "What is the rule?", model(call, wrong, wrong))["mode"] == "safe answer"
    assert agent.reply(con, "What is the rule?", model(call, right, right))["mode"] == "model"


@pytest.mark.parametrize("text", ["I have verified the order.", "I've confirmed that OL-1001 is within the window."])
def test_checking_is_no_claimed_action(con, text):
    assert not grounding.false_claims(con, text, [])


def test_refusing_the_amount_of_the_user_is_fine():
    assert not grounding.problems("A partial refund of INR 500 is not possible [REF §5].", "[REF §5]", "Refund INR 500 of it")


def test_ticket_number_must_be_the_one_of_this_message(con):
    refunds.open_ticket(con, "OL-1012", "Fraud", "earlier")
    call = ("escalate", {"team": "Support", "summary": "Student discount?"})
    assert agent.reply(con, "Student discount?", model(call, "I don't know. Ticket number: 1.", "I don't know. Ticket number: 1."))["mode"] == "safe answer"


def test_old_defect_without_a_report_is_refused_and_not_inspected(con):
    con.execute("UPDATE orders SET inspection_report=0 WHERE id='OL-1019'")
    assert tools.run(con, "check_eligibility", {"order_id": "OL-1019", "reason": "defective"})["outcome"] == "denied"


@pytest.mark.parametrize("order, text", [
    ("OL-1005", "The customer receives INR 4,500.00 for the backpack plus INR 300.00 for shipping [REG §1]."),
    ("OL-1006", "The customer gets the INR 1,200.00 item price minus a fee of INR 120.00 [ADD §1]."),
    ("OL-1006", "The customer is not entitled to a full refund. A 10% restocking fee applies [ADD §1]."),
    ("OL-1006", "I determined that the order is eligible and applied the 10% fee [ADD §1].")])
def test_correct_ways_to_explain_a_sum(con, order, text):
    calls = [("lookup_order", {"order_id": order}), ("check_eligibility", {"order_id": order, "reason": "return"})]
    r = agent.reply(con, "What does the customer get back?", model(*calls, text, text))
    assert r["mode"] == "model", [s.get("problems") for s in r["trace"]]


def test_sending_a_case_to_a_team_is_no_payment():
    assert not grounding.problems("The request has been sent to the Quality team, ticket 1 [WAR §3].", '[WAR §3] {"ticket": 1}')
    assert grounding.problems("The refund has been sent to the customer.", "")


def test_two_requests_at_once_say_that_one_waits(con):
    r = agent.reply(con, "Refund OL-1005 and OL-1007", then_down(("request_refund", {"order_id": "OL-1005", "reason": "return"}),
                                                                 ("request_refund", {"order_id": "OL-1007", "reason": "return"})))
    assert "only one refund can wait at a time" in r["answer"]

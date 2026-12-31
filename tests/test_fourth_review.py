"""Faults that two more reviews found on 31 December. Each test failed before its fix."""
import json
import sys
import threading

import pytest

from app import agent, grounding, llm, main, refunds
from evals import run
from tests.test_agent import con, model  # noqa: F401
from tests.test_api import client  # noqa: F401

LOOK = ("lookup_order", {"order_id": "OL-1001"})
CHECK = ("check_eligibility", {"order_id": "OL-1001", "reason": "return"})


def test_one_citation_does_not_cover_the_other_sentences(con):
    r = agent.reply(con, "Return rules?", model(("search_policy", {"query": "return window"}),
                                                "You have 30 days [REF §1]. The warranty covers water damage.", "I don't know."))
    assert r["mode"] != "model" or "water" not in r["answer"]


def test_code_adds_the_source_of_a_decision_to_each_sentence(con):
    r = agent.reply(con, "Can OL-1001 go back?", model(LOOK, CHECK, "It is within 30 days [REF §1]. The shipping fee is not refunded. The refund is INR 2,000.00."))
    assert r["mode"] == "model"
    assert "The shipping fee is not refunded [REF §3]." in r["answer"] and "INR 2,000.00 [REF §1" in r["answer"]


def test_source_is_not_added_to_a_rule_that_nobody_read(con):
    evidence = '{"policy": [{"id": "REF §1"}]}'
    assert "§" not in grounding.tidy("Final sale items can never be returned.", [], evidence)


def test_question_without_any_search_goes_back(con):
    r = agent.reply(con, "Do you wrap gifts?", model("Yes, gift wrapping is free on every order.", "Yes, it is free."))
    assert r["mode"] == "safe answer" and "free" not in r["answer"]


def test_dont_know_needs_a_ticket(con):
    r = agent.reply(con, "Do you wrap gifts?", model(("search_policy", {"query": "gift wrapping"}), "I don't know.",
                                                     "I don't know."))
    assert con.execute("SELECT COUNT(*) FROM tickets").fetchone()[0] == 1 and "Ticket 1" in r["answer"]


def test_case_for_a_person_gets_its_ticket_even_if_the_model_forgets(con):
    call = ("check_eligibility", {"order_id": "OL-1011", "reason": "return"})
    text = "A refund above INR 25,000 needs a refund manager [FRD §1]."
    r = agent.reply(con, "Can OL-1011 be refunded?", model(call, text))
    assert "Ticket 1 for OL-1011 is with the Refund manager team" in r["answer"]
    assert r["trace"][-1]["step"] == "escalate"
    agent.reply(con, "Can OL-1011 be refunded?", model(call, text))
    assert con.execute("SELECT COUNT(*) FROM tickets").fetchone()[0] == 1


@pytest.mark.parametrize("text, wrong", [("Plus has 60 days and Enterprise has 45 days [TIER §2].", True), ("Plus: 45 days, Enterprise: 60 days [TIER §2].", False),
                                         ("60 days for Enterprise, 45 days for Plus [TIER §2].", False), ("Standard accounts have 14 days for free returns.", False)])
def test_windows_of_two_tiers_are_not_swapped(text, wrong):
    assert bool(grounding.contradictions(text, [])) == wrong


def test_eval_without_a_key_stops_before_it_writes_anything(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["run"])
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr(run, "play", lambda *a: pytest.fail("a case was started"))
    with pytest.raises(SystemExit) as stop:
        run.main()
    assert "--recorded" in str(stop.value)


def test_refund_cut_off_by_a_restart_reaches_the_page_and_the_model(client):
    client.post("/api/chat", json={"message": "refund OL-1001"})
    path = next(main.SESSIONS.glob("*.db"))
    c = main.db.connect(str(path))
    c.execute("UPDATE actions SET status='executing'")
    with client:            # starts the server again
        log = client.get("/api/log").json()
        assert log[-1]["type"] == "result" and log[-1]["done"]["status"] == "needs_review"
        assert "needs_review" in json.dumps(agent.history(c)[-1])
        assert client.get("/api/actions").json()[0]["audit"][-1]["outcome"] == "needs_review"
    c.close()


def decided(*orders):
    c = main.db.connect(":memory:")
    main.db.seed(c)
    return [{"step": name, "args": args, "result": agent.tools.run(c, name, args)} for o in orders
            for name, args in (("lookup_order", {"order_id": o}), ("check_eligibility", {"order_id": o, "reason": "return"}))]


@pytest.mark.parametrize("orders, text, wrong", [
    (["OL-1014"], "Greta has 60 days to return it.", True),                      # Plus: 45 days
    (["OL-1014"], "The 60 days are for Enterprise accounts only.", False),
    (["OL-1001"], "A restocking fee applies to this order.", True),
    (["OL-1006"], "There is no restocking fee.", True),
    (["OL-1001"], "There is no restocking fee.", False),
    (["OL-1015"], "The shipping fee of INR 60.00 is not refunded.", True)])       # it came late
def test_values_of_another_order_or_account_are_stopped(orders, text, wrong):
    assert bool(grounding.contradictions(text, decided(*orders))) == wrong


def test_result_of_a_click_waits_for_the_running_message(client, monkeypatch):
    """Between a tool call of the model and its result there must be no other entry, or Gemini refuses the conversation."""
    client.post("/api/chat", json={"message": "refund OL-1001"})
    key = client.get("/api/state").json()["actions"][0]["idempotency_key"]
    clicked = []

    def busy(con, name, args):
        clicked.append(threading.Thread(target=lambda: client.post(f"/api/actions/{key}/approve", json={})))
        clicked[0].start()
        clicked[0].join(0.5)
        return {"sections": []}
    monkeypatch.setattr(agent.tools, "run", busy)
    steps = iter([[{"functionCall": {"name": "search_policy", "args": {"query": "x y"}}}], [{"text": "Which order is it?"}]])
    monkeypatch.setattr(llm, "generate", lambda body: {"candidates": [{"content": {"role": "model", "parts": next(steps)}}]})
    client.post("/api/chat", json={"message": "hello"})
    clicked[0].join()
    c = main.db.connect(str(next(main.SESSIONS.glob("*.db"))))
    history = agent.history(c)
    i = next(i for i, m in enumerate(history) if "functionCall" in m["parts"][0])
    assert "functionResponse" in history[i + 1]["parts"][0]
    assert "refund done" in history[-1]["parts"][0]["text"]
    c.close()


def test_page_announces_the_stop_of_a_shipment_whatever_the_reason_is(client):
    client.post("/api/chat", json={"message": "refund OL-1017"})
    assert client.get("/api/actions").json()[0]["stops_shipment"] is True


@pytest.mark.parametrize("text", ["The refund arrives within 10 days.", "The warranty for this order has expired.", "This order needs the original box under our policy."])
def test_code_never_adds_a_source_that_does_not_say_it(text):
    assert "§" not in grounding.tidy(text, decided("OL-1001"), "")


def test_total_with_late_shipping_names_the_rule_for_late_shipping():
    assert "SHP §2" in grounding.tidy("The total refund amount is INR 6,040.00.", decided("OL-1022"), "")


def test_sum_of_one_order_is_not_given_for_another(con):
    assert grounding.false_claims(con, "For OL-1002 the refund is INR 2,000.00 as well [REF §1].")
    assert not grounding.false_claims(con, "For OL-1002 the refund is INR 7,200.00 [REF §1].")
    assert grounding.false_claims(con, "OL-1001: INR 1,500.00")
    assert not grounding.false_claims(con, "OL-1002 costs INR 8,000.00.")


@pytest.mark.parametrize("text", ["The refund went through.", "All set, OL-1001 is refunded.", "The customer already got the money back.",
                                  "The money has left our account.", "Everything is arranged for you."])
def test_order_to_refund_without_a_tool_call_goes_back(con, text):
    assert agent.reply(con, "Refund OL-1001.", model(text, text))["mode"] == "safe answer"


@pytest.mark.parametrize("text", ["I don't know. Can I help you with anything else?", "I don't know. Please open a ticket with Support."])
def test_dont_know_always_comes_with_a_ticket(con, text):
    r = agent.reply(con, "Do you wrap gifts?", model(("search_policy", {"query": "gift wrapping"}), text))
    assert "Ticket 1 is with the Support team" in r["answer"]
    assert "Do you wrap gifts?" in con.execute("SELECT summary FROM tickets").fetchone()[0]


def test_no_ticket_for_a_missing_order_id(con):
    agent.reply(con, "Refund it", model("I don't know which order you mean. What is the order ID?"))
    assert con.execute("SELECT COUNT(*) FROM tickets").fetchone()[0] == 0


def test_question_about_an_order_without_the_model_gets_a_ticket_and_no_refund_decision(con):
    r = agent.reply(con, "Which courier delivers OL-1016?", model(llm.ModelUnavailable("503")))
    assert "don't know" in r["answer"] and "Support" in r["answer"] and "eligible" not in r["answer"]


def test_second_question_is_added_to_the_ticket(con):
    for text in ("Which courier is it?", "Can it come on Sunday?", "Can it come on Sunday?"):
        agent.tools.run(con, "escalate", {"team": "Support", "summary": text, "order_id": "OL-1016"})
    assert con.execute("SELECT summary FROM tickets").fetchall()[0][0] == "Which courier is it? | Can it come on Sunday?"


def test_crash_after_the_ticket_of_an_undone_refund_opens_no_second_one(con, monkeypatch):
    key = refunds.propose(con, "OL-1017", "cancel")["idempotency_key"]
    monkeypatch.setattr(refunds, "PAUSES", (0, 0))
    with monkeypatch.context() as m:
        m.setattr(refunds, "_finish", lambda *a: (_ for _ in ()).throw(KeyboardInterrupt))
        with pytest.raises(KeyboardInterrupt):
            refunds.approve(con, key, refunds.Backends(con, chaos=True))
    con.execute("ROLLBACK")
    assert con.execute("SELECT COUNT(*) FROM tickets").fetchone()[0] == 0


def test_result_that_never_reached_the_page_is_told_at_the_next_start(client):
    client.post("/api/chat", json={"message": "refund OL-1001"})
    c = main.db.connect(str(next(main.SESSIONS.glob("*.db"))))
    refunds.approve(c, client.get("/api/state").json()["actions"][0]["idempotency_key"], refunds.Backends(c))     # and then the server dies
    for _ in range(2):
        with client:
            assert [e["done"]["status"] for e in client.get("/api/log").json() if e["type"] == "result"] == ["done"]
    c.close()


def test_a_busy_database_is_not_deleted_at_the_start(client, monkeypatch):
    client.get("/api/state")
    monkeypatch.setattr(refunds, "recover", lambda con: (_ for _ in ()).throw(main.sqlite3.OperationalError("database is locked")))
    with client:
        assert list(main.SESSIONS.glob("*.db"))


# ---- The last review before the deadline

@pytest.mark.parametrize("text", ["No problem, the refund has been paid.", "No worries, OL-1005 was refunded, INR 4,800.00.",
                                  "Not a problem: I have refunded OL-1005.", "The refund was paid when you asked."])
def test_a_polite_start_does_not_hide_a_false_claim(text):
    assert grounding.claims(grounding.PAID, text)


@pytest.mark.parametrize("text", ["No refund has been paid.", "Nothing was changed, so no money was sent.", "If the refund was paid, you see it in the table.",
                                  "The refund is not paid until you press Confirm.", "The refund is completed once you press Confirm."])
def test_no_claim(text):
    assert not grounding.claims(grounding.PAID, text)


def test_paid_must_be_true_for_the_order_of_this_message(con):
    refunds.approve(con, refunds.propose(con, "OL-1001", "return")["idempotency_key"], refunds.Backends(con))
    text = "Your refund of INR 4,800.00 has been paid."
    assert grounding.false_claims(con, text, decided("OL-1005"))
    assert not grounding.false_claims(con, "Your refund of INR 2,000.00 has been paid.", decided("OL-1001"))


@pytest.mark.parametrize("order, text", [("OL-1001", "The return window is 30 days [PAY §1]."), ("OL-1001", "The refund is INR 2,000.00 [DAT §1]."),
                                         ("OL-1021", "You can have a full refund because the customer note is valid [DAT §1].")])
def test_wrong_source_or_decision_is_stopped(order, text):
    assert grounding.contradictions(text, decided(order))


def test_right_source_passes():
    assert not grounding.contradictions("The refund is INR 2,000.00 [REF §1].", decided("OL-1001"))


def test_open_question_beside_another_ticket_gets_its_own(con):
    r = agent.reply(con, "Refund OL-1011. And is there a student discount?", model(
        ("request_refund", {"order_id": "OL-1011", "reason": "return"}), ("search_policy", {"query": "student discount"}),
        "A refund above INR 25,000 goes to a refund manager [FRD §1]. I don't know if there is a student discount."))
    assert r["mode"] == "model"
    assert {t[0] for t in con.execute("SELECT team FROM tickets")} == {"Refund manager", "Support"}


def test_documents_say_nothing_is_an_i_dont_know(con):
    agent.reply(con, "Do you wrap gifts?", model(("search_policy", {"query": "gift wrapping"}), "The documents say nothing about that."))
    assert con.execute("SELECT team FROM tickets").fetchone()[0] == "Support"


@pytest.mark.parametrize("step", ["confirmed", "stop shipment", "refund"])
def test_database_error_after_the_click_locks_the_order_and_tells_operations(con, monkeypatch, step):
    key = refunds.propose(con, "OL-1017", "cancel")["idempotency_key"]
    real, broken = refunds.record, []

    def record(con, key, name, *rest, **more):
        if name == step or broken and len(broken) < 3:
            broken.append(name)
            if len(broken) < 3:
                raise main.sqlite3.OperationalError("database or disk is full")
        return real(con, key, name, *rest, **more)
    monkeypatch.setattr(refunds, "record", record)
    result = refunds.approve(con, key, refunds.Backends(con))
    assert broken and result["status"] in ("needs_review", "undone", "done")
    assert result["status"] == "done" or con.execute("SELECT COUNT(*) FROM tickets").fetchone()[0] == 1


def test_a_running_refund_is_never_written_down_as_replaced(con):
    key = refunds.propose(con, "OL-1001", "return")["idempotency_key"]
    refunds.approve(con, key, refunds.Backends(con))
    refunds.propose(con, "OL-1005", "return")
    assert "replaced" not in [r["outcome"] for r in refunds.audit(con, key)]


def test_not_broken_is_no_defect_without_the_model(con):
    agent.reply(con, "Refund OL-1001, it is not broken", model(llm.ModelUnavailable("503")))
    assert con.execute("SELECT COUNT(*) FROM tickets").fetchone()[0] == 0

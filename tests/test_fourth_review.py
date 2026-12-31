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
    assert con.execute("SELECT COUNT(*) FROM tickets").fetchone()[0] == 1 and "ticket" in r["answer"]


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
    (["OL-1001", "OL-1013"], "OL-1001: INR 1,500.00", True),                    # the amount of the other order
    (["OL-1001", "OL-1013"], "OL-1001: INR 2,000.00", False),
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

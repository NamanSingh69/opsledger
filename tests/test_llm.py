"""Switching between models. All failures are simulated, no request leaves the computer."""
import json
import logging

import httpx
import pytest

from app import agent, llm, refunds
from app.backends import Backends
from tests.test_agent import con  # noqa: F401

FIRST, SECOND = "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"
DAY_QUOTA = {"error": {"message": "quota", "details": [{"violations": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}]}]}}


def text(t):
    return 200, {"candidates": [{"content": {"role": "model", "parts": [{"text": t}]}}]}


def call(name, **args):
    return 200, {"candidates": [{"content": {"role": "model", "parts": [
        {"functionCall": {"name": name, "args": args}, "thoughtSignature": "abc"}]}}]}


@pytest.fixture
def google(monkeypatch):
    """google[model] is a list of answers: (status, body) or an exception. The last one repeats."""
    plan, asked = {}, []

    def post(url, json, headers, timeout):
        name = url.split("/models/")[1].split(":")[0]
        asked.append(name)
        step = plan[name].pop(0) if len(plan[name]) > 1 else plan[name][0]
        if isinstance(step, Exception):
            raise step
        return httpx.Response(step[0], json=step[1])

    monkeypatch.setattr(llm.httpx, "post", post)
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)
    monkeypatch.setenv("GEMINI_API_KEY", "secret-test-key")
    llm.forget()
    plan["asked"] = asked
    yield plan
    llm.forget()


def test_the_list_is_fixed_and_in_this_order():
    assert [m.name for m in llm.MODELS] == [FIRST, SECOND]


def test_day_quota_moves_on_and_is_remembered(google):
    google |= {FIRST: [(429, DAY_QUOTA)], SECOND: [text("hello")]}
    assert llm.generate({})["usedModel"] == SECOND
    assert llm.generate({})["usedModel"] == SECOND
    assert google["asked"] == [FIRST, SECOND, SECOND]


@pytest.mark.parametrize("failure", [(503, {}), (500, {}), (404, {}), httpx.ReadTimeout("slow")])
def test_other_outages_move_on(google, failure):
    google |= {FIRST: [failure], SECOND: [text("hello")]}
    answer = llm.generate({})
    assert answer["usedModel"] == SECOND and FIRST in answer["notUsed"][0]


def test_all_models_down_ends_in_rules_and_documents(con, google):
    google |= {FIRST: [(503, {})], SECOND: [httpx.ReadTimeout("slow")]}
    r = agent.reply(con, "What is the fee for OL-1006?")
    assert r["mode"] == "rules only" and "120.00" in r["answer"]
    assert len(google["asked"]) == 6


@pytest.mark.parametrize("status, body", [
    (400, {"error": {"message": "API key not valid", "details": [{"reason": "API_KEY_INVALID"}]}}),
    (403, {"error": {"message": "denied"}}), (400, {"error": {"message": "malformed"}})])
def test_wrong_key_or_request_does_not_move_on_and_is_logged_without_the_key(google, caplog, status, body):
    google |= {FIRST: [(status, body)], SECOND: [text("never")]}
    with caplog.at_level(logging.ERROR), pytest.raises(llm.ModelUnavailable):
        llm.generate({})
    assert google["asked"] == [FIRST]
    assert str(status) in caplog.text and "secret-test-key" not in caplog.text


def test_own_limit_of_a_model_moves_on(google):
    google |= {FIRST: [text("a")], SECOND: [text("b")]}
    used = [llm.generate({})["usedModel"] for _ in range(llm.MODELS[0].per_minute + 1)]
    assert used[-2:] == [FIRST, SECOND]


def test_total_time_is_limited(google, monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(llm.time, "monotonic", lambda: clock.__setitem__(0, clock[0] + 9) or clock[0])
    google |= {FIRST: [(503, {})], SECOND: [(503, {})]}
    with pytest.raises(llm.ModelUnavailable):
        llm.generate({})
    assert len(google["asked"]) <= 4


def test_switch_in_mid_turn_repeats_no_tool_and_keeps_the_history(con, google):
    """The first model asks for the refund and then fails. The second one gets the tool results and only answers."""
    google |= {FIRST: [call("request_refund", order_id="OL-1001", reason="return"), (429, DAY_QUOTA)],
               SECOND: [text("I prepared INR 2,000.00. Please press Confirm [APP §1].")]}
    r = agent.reply(con, "Refund OL-1001")
    assert r["mode"] == "model"
    assert [s["model"] for s in r["trace"] if s["step"] == "model"] == [FIRST, SECOND]
    assert [s["step"] for s in r["trace"]].count("request_refund") == 1
    actions = con.execute("SELECT idempotency_key FROM actions").fetchall()
    assert len(actions) == 1
    parts = [p for c in agent.history(con) for p in c["parts"]]
    assert any(p.get("thoughtSignature") == "abc" for p in parts)      # Gemini refuses a tool call without it
    assert con.execute("SELECT COUNT(*) FROM provider_payments").fetchone()[0] == 0
    for _ in range(2):
        refunds.approve(con, actions[0][0], Backends(con))
    assert con.execute("SELECT COUNT(*) FROM provider_payments").fetchone()[0] == 1
    assert "usedModel" not in json.dumps(agent.history(con))


def test_failure_between_eligibility_and_answer(con, google):
    google |= {FIRST: [call("check_eligibility", order_id="OL-1006", reason="return"), httpx.ReadTimeout("slow")],
               SECOND: [text("The fee is INR 120.00 [ADD §1].")]}
    r = agent.reply(con, "What is the fee for OL-1006?")
    assert r["answer"] == "The fee is INR 120.00 [ADD §1]."
    assert [s["step"] for s in r["trace"]] == ["model", "check_eligibility", "model", "answer check"]


def test_a_full_minute_is_waited_for_when_a_model_has_room_soon(google, monkeypatch):
    """Seven quick messages in a row must not end in 'AI not available'. Found on the live app."""
    google |= {FIRST: [(429, DAY_QUOTA)], SECOND: [text("b")]}
    clock = [1000.0]
    monkeypatch.setattr(llm.time, "time", lambda: clock[0])
    monkeypatch.setattr(llm.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s))
    for _ in range(llm.MODELS[1].per_minute):
        assert llm.generate({})["usedModel"] == SECOND
        clock[0] += 3
    assert llm.generate({})["usedModel"] == SECOND
    assert clock[0] - 1000 >= 60

import pytest
from fastapi.testclient import TestClient

from app import agent, llm, main


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "SESSIONS", tmp_path)
    monkeypatch.setattr(main, "seen", {})

    def down(body):
        raise llm.ModelUnavailable("test")
    monkeypatch.setattr(llm, "generate", down)
    return TestClient(main.app)


def test_page_state_and_health(client):
    assert client.get("/health").json() == {"ok": True}
    assert "OpsLedger" in client.get("/").text
    state = client.get("/api/state").json()
    assert len(state["orders"]) >= 25 and state["actions"] == []


def test_refund_needs_the_click_and_a_double_click_pays_once(client):
    client.post("/api/chat", json={"message": "refund OL-1001"})
    state = client.get("/api/state").json()
    assert state["payments"] == 0
    key = state["actions"][0]["idempotency_key"]
    first, second = (client.post(f"/api/actions/{key}/approve", json={"chaos": False}).json() for _ in range(2))
    assert first == second and first["status"] == "done"
    assert client.get("/api/state").json()["payments"] == 1


def test_rejected_action_cannot_be_approved_later(client):
    client.post("/api/chat", json={"message": "refund OL-1001"})
    key = client.get("/api/state").json()["actions"][0]["idempotency_key"]
    assert client.post(f"/api/actions/{key}/reject").json()["status"] == "rejected"
    assert client.post(f"/api/actions/{key}/approve", json={"chaos": False}).json()["status"] == "rejected"
    assert client.get("/api/state").json()["payments"] == 0


def test_visitors_do_not_share_data(client):
    client.post("/api/chat", json={"message": "refund OL-1001"})
    key = client.get("/api/state").json()["actions"][0]["idempotency_key"]
    other = TestClient(main.app)
    assert other.get("/api/state").json()["actions"] == []
    assert other.post(f"/api/actions/{key}/approve", json={"chaos": False}).status_code == 404


def test_wrong_cookie_and_long_message(client):
    client.cookies.set("sid", "../../etc/passwd")
    assert client.get("/api/state").status_code == 200
    assert client.post("/api/chat", json={"message": "x" * 1001}).status_code == 422


def test_message_limit(client):
    codes = [client.post("/api/chat", json={"message": "hello"}).status_code for _ in range(main.MESSAGES_PER_MINUTE + 1)]
    assert codes[-1] == 429 and codes[-2] == 200


def test_page_files_and_policy_texts(client):
    assert all(client.get(path).status_code == 200 for path in ("/", "/static/app.js", "/static/style.css"))
    ref = client.get("/api/policies").json()["REF §2"]
    assert ref["document"] == "Refund Policy" and "15%" in ref["text"]


def test_state_tells_when_the_server_has_no_conversation(client):
    """The page draws the old chat again after a reload only when the server still knows it."""
    assert client.get("/api/state").json()["messages"] == 0
    client.post("/api/chat", json={"message": "Refund OL-1001"})
    assert client.get("/api/state").json()["messages"] > 0

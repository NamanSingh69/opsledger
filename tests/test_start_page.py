"""The page opens while the server sleeps: it shows a saved start state and sends nothing before the server is up."""
import json
import re

from fastapi.testclient import TestClient

from app import main, start_page

JS = (main.STATIC / "app.js").read_text(encoding="utf-8")


def test_saved_start_is_what_a_new_visitor_gets():
    assert start_page.FILE.read_text(encoding="utf-8") == start_page.text(), "run: python -m app.start_page"
    with TestClient(main.app) as visitor:
        saved, real = json.loads(start_page.text()), visitor.get("/api/state").json()
        del real["session"]
        assert saved == {"policies": visitor.get("/api/policies").json(), "state": real}


def test_health_is_under_the_path_that_is_passed_on():
    with TestClient(main.app) as visitor:
        assert visitor.get("/api/health").json() == visitor.get("/health").json() == {"ok": True}
        assert not visitor.cookies         # waiting for the server makes no session


def test_page_asks_the_server_only_through_api_which_waits_first():
    calls = re.findall(r'fetch\((.*?)[,)]', JS)
    assert sorted(calls) == ['"/api/health"', '"/static/start.json"', "path"]
    assert re.search(r"async function api\(path, body\) \{\s+await awake\(\);", JS)

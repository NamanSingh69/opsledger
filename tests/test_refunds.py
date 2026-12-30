import threading

import pytest

from app import db, refunds
from app.backends import Backends


@pytest.fixture
def path(tmp_path):
    p = str(tmp_path / "t.db")
    con = db.connect(p)
    db.seed(con)
    con.close()
    return p


@pytest.fixture
def con(path):
    con = db.connect(path)
    yield con
    con.close()


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(refunds, "PAUSES", (0, 0))


def one(con, sql, *args):
    return con.execute(sql, args).fetchone()[0]


def test_proposal_changes_nothing_until_the_click(con):
    a = refunds.propose(con, "OL-1001", "return")
    assert a["status"] == "pending" and a["amount_paise"] == 200000
    assert one(con, "SELECT status FROM orders WHERE id='OL-1001'") == "delivered"
    assert one(con, "SELECT COUNT(*) FROM provider_payments") == 0


def test_ineligible_order_gets_no_action(con):
    assert refunds.propose(con, "OL-1007", "return") is None
    assert one(con, "SELECT COUNT(*) FROM actions") == 0


def test_second_click_returns_the_first_result(con):
    key = refunds.propose(con, "OL-1001", "return")["idempotency_key"]
    first = refunds.approve(con, key, Backends(con))
    second = refunds.approve(con, key, Backends(con))
    assert first["status"] == "done" and second == first
    assert one(con, "SELECT COUNT(*) FROM provider_payments") == 1


def test_two_clicks_at_the_same_moment_pay_once(path):
    con = db.connect(path)
    key = refunds.propose(con, "OL-1001", "return")["idempotency_key"]
    barrier, results = threading.Barrier(8), []

    def click():
        c = db.connect(path)
        barrier.wait()
        results.append(refunds.approve(c, key, Backends(c))["status"])
        c.close()

    threads = [threading.Thread(target=click) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(results) == 8 and set(results) <= {"done", "executing"}
    assert one(con, "SELECT COUNT(*) FROM provider_payments") == 1
    assert one(con, "SELECT COUNT(*) FROM refunds WHERE order_id='OL-1001'") == 1


def test_two_different_actions_for_one_order_pay_once(path):
    """Two proposals with different keys, approved at once: the database lets only one through."""
    con = db.connect(path)
    keys = [refunds.propose(con, "OL-1001", "return")["idempotency_key"] for _ in range(2)]
    con.execute("UPDATE actions SET status='pending'")      # propose() keeps only one, so force the worst case
    barrier = threading.Barrier(2)

    def click(key):
        c = db.connect(path)
        barrier.wait()
        refunds.approve(c, key, Backends(c))
        c.close()

    threads = [threading.Thread(target=click, args=(k,)) for k in keys]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert one(con, "SELECT COUNT(*) FROM provider_payments") == 1
    assert one(con, "SELECT COUNT(*) FROM refunds WHERE order_id='OL-1001'") == 1


def test_database_itself_refuses_a_second_refund(con):
    import sqlite3
    con.execute("INSERT INTO refunds(order_id, amount_paise, idempotency_key) VALUES('OL-1001', 1, 'a')")
    with pytest.raises(sqlite3.IntegrityError):
        con.execute("INSERT INTO refunds(order_id, amount_paise, idempotency_key) VALUES('OL-1001', 1, 'b')")


def test_short_503_is_retried_and_paid_once(con):
    key = refunds.propose(con, "OL-1013", "return")["idempotency_key"]
    r = refunds.approve(con, key, Backends(con, chaos=True))
    assert r["status"] == "done" and "503" in r["result"]
    assert one(con, "SELECT COUNT(*) FROM provider_payments") == 1


def test_timeout_puts_the_shipment_back_and_tells_operations(con):
    key = refunds.propose(con, "OL-1017", "cancel")["idempotency_key"]
    r = refunds.approve(con, key, Backends(con, chaos=True))
    assert r["status"] == "undone"
    assert one(con, "SELECT state FROM shipments WHERE order_id='OL-1017'") == "moving"
    assert one(con, "SELECT status FROM orders WHERE id='OL-1017'") == "in_transit"
    assert one(con, "SELECT COUNT(*) FROM refunds WHERE order_id='OL-1017'") == 0
    assert one(con, "SELECT team FROM tickets WHERE order_id='OL-1017'") == "Operations"


def test_after_an_undone_refund_a_new_try_works_and_the_old_key_does_not(con):
    old = refunds.propose(con, "OL-1017", "cancel")["idempotency_key"]
    refunds.approve(con, old, Backends(con, chaos=True))
    new = refunds.propose(con, "OL-1017", "cancel")["idempotency_key"]
    assert refunds.approve(con, new, Backends(con))["status"] == "done"
    assert refunds.approve(con, old, Backends(con))["status"] == "undone"
    assert one(con, "SELECT COUNT(*) FROM provider_payments WHERE state='paid'") == 1


def test_lost_answer_but_money_sent_counts_as_paid(con):
    """The provider paid, only its answer was lost. Undoing here would give away the goods and the money."""
    class LostAnswer(Backends):
        def pay(self, key, order_id, amount):
            super().pay(key, order_id, amount)
            raise TimeoutError("no answer")

    key = refunds.propose(con, "OL-1018", "cancel")["idempotency_key"]
    assert refunds.approve(con, key, LostAnswer(con))["status"] == "done"
    assert one(con, "SELECT COUNT(*) FROM provider_payments") == 1


def test_unclear_state_locks_the_order(con):
    class Dark(Backends):
        def pay(self, key, order_id, amount):
            raise TimeoutError("no answer")

        def void(self, key, order_id, amount):
            raise TimeoutError("no answer")

    key = refunds.propose(con, "OL-1018", "cancel")["idempotency_key"]
    assert refunds.approve(con, key, Dark(con))["status"] == "needs_review"
    assert one(con, "SELECT status FROM orders WHERE id='OL-1018'") == "locked"
    assert one(con, "SELECT COUNT(*) FROM tickets WHERE order_id='OL-1018'") == 1
    assert refunds.propose(con, "OL-1018", "cancel") is None


def test_rules_are_checked_again_at_the_click(con):
    key = refunds.propose(con, "OL-1001", "return")["idempotency_key"]
    con.execute("UPDATE accounts SET fraud_flag = 1 WHERE id = 'A01'")
    assert refunds.approve(con, key, Backends(con))["status"] == "refused"
    assert one(con, "SELECT COUNT(*) FROM provider_payments") == 0


def test_unknown_key(con):
    assert refunds.approve(con, "no-such-key", Backends(con)) is None


def test_failed_bookkeeping_after_payment_is_never_silent(con):
    """The money went out, but the refund row cannot be written. The order is locked and a person is told."""
    key = refunds.propose(con, "OL-1001", "return")["idempotency_key"]
    con.execute("INSERT INTO refunds(order_id, amount_paise, idempotency_key, created_on) VALUES('OL-1001',1,'x','2026-01-01')")
    assert refunds.approve(con, key, Backends(con))["status"] == "needs_review"
    assert one(con, "SELECT status FROM orders WHERE id='OL-1001'") == "locked"
    assert one(con, "SELECT COUNT(*) FROM tickets WHERE order_id='OL-1001'") == 1


def test_action_cut_off_by_a_crash_is_found_at_the_next_start(con):
    key = refunds.propose(con, "OL-1001", "return")["idempotency_key"]
    con.execute("UPDATE actions SET status='executing' WHERE idempotency_key=?", (key,))
    assert len(refunds.recover(con)) == 1
    assert refunds.get(con, key)["status"] == "needs_review"
    assert one(con, "SELECT team FROM tickets WHERE order_id='OL-1001'") == "Operations"


def test_every_step_is_written_down_at_the_moment_it_happens(con, monkeypatch):
    seen_while_waiting = []
    action = refunds.propose(con, "OL-1017", "cancel")
    key = action["idempotency_key"]
    monkeypatch.setattr(refunds.time, "sleep", lambda s: seen_while_waiting.append(len(refunds.audit(con, key))))
    refunds.approve(con, key, Backends(con, chaos=True))
    assert [(r["step"], r["outcome"]) for r in refunds.audit(con, key)] == [
        ("prepared", "ok"), ("confirmed", "ok"), ("stop shipment", "ok"), ("refund", "failed"), ("refund", "failed"), ("refund", "failed"),
        ("ask the provider", "ok"), ("answer of the provider", "info"), ("restore shipment", "ok"), ("ticket", "ok"), ("finished", "undone")]
    assert seen_while_waiting == [4, 5]


def test_after_a_crash_the_steps_before_it_are_known(con):
    key = refunds.propose(con, "OL-1017", "cancel")["idempotency_key"]
    con.execute("UPDATE actions SET status='executing' WHERE idempotency_key=?", (key,))
    refunds.record(con, key, "stop shipment", "ok", "ok on try 1")
    refunds.recover(con)
    assert "stop shipment: ok on try 1; server: stopped" in refunds.get(con, key)["result"]


def test_a_crash_while_the_order_is_locked_leaves_nothing_half_done(con, monkeypatch):
    key = refunds.propose(con, "OL-1017", "cancel")["idempotency_key"]
    con.execute("UPDATE actions SET status='executing' WHERE idempotency_key=?", (key,))
    with monkeypatch.context() as m:
        m.setattr(refunds, "_finish", lambda *a: (_ for _ in ()).throw(KeyboardInterrupt))
        with pytest.raises(KeyboardInterrupt):
            refunds.recover(con)
    con.execute("ROLLBACK")         # what SQLite does by itself when the process is gone
    assert one(con, "SELECT COUNT(*) FROM tickets") == 0
    refunds.recover(con)
    assert one(con, "SELECT COUNT(*) FROM tickets") == 1


def test_second_click_waits_and_gets_the_same_result(con, monkeypatch):
    """The first click is still trying when the second arrives."""
    key = refunds.propose(con, "OL-1013", "return")["idempotency_key"]
    second, sleep = [], refunds.time.sleep

    def click_again(seconds):
        if not second:
            second.append(None)
            other = db.connect(con.execute("PRAGMA database_list").fetchone()["file"])
            t = threading.Thread(target=lambda: second.append(refunds.approve(other, key, Backends(other, chaos=True))))
            t.start()
            second[0] = t
        sleep(0.05)
    monkeypatch.setattr(refunds.time, "sleep", click_again)
    first = refunds.approve(con, key, Backends(con, chaos=True))
    second[0].join()
    assert first["status"] == "done" and second[1] == first
    assert one(con, "SELECT COUNT(*) FROM provider_payments") == 1

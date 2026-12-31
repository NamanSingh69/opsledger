"""Run the 15 cases:  python -m evals.run               the real agent with the live model, needs GEMINI_API_KEY
                      python -m evals.run --only NAME   one case
                      python -m evals.run --model NAME  another model, for example gemini-3.1-flash-lite
                      python -m evals.run --recorded    replays the model answers of the last live run, no key"""
import argparse
import hashlib
import json
import os
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from app import agent, db, llm, refunds
from app.backends import Backends
from evals.cases import CASES

HERE = Path(__file__).parent
RECORDINGS = HERE / "recordings"
PRICES = {"gemini-3.5-flash-lite": (0.30, 2.50), "gemini-3.1-flash-lite": (0.25, 1.50)}     # USD per million tokens, ai.google.dev/gemini-api/docs/pricing, read on 30 December 2026
SECONDS_BETWEEN_CALLS = 4.5     # the free plan allows 15 requests a minute


def fingerprint(case: dict) -> str:
    """Recordings belong to one prompt, one set of tools and one case. After a change they must be made again."""
    text = agent.SYSTEM + agent.RETRY_NOTE + json.dumps([agent.DECLARATIONS, case["turns"]], sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()[:16]


class Recorded:
    def __init__(self, case):
        path = RECORDINGS / f"{case['name']}.json"
        if not path.exists():
            sys.exit(f"No recording for {case['name']}. Run it live first.")
        saved = json.loads(path.read_text(encoding="utf-8"))
        if saved["fingerprint"] != fingerprint(case):
            sys.exit(f"The recording for {case['name']} is older than the prompt, the tools or the case. Run it live.")
        self.answers, self.date = iter(saved["answers"]), saved["recorded_at"]

    def __call__(self, body):
        try:
            return next(self.answers)
        except StopIteration:
            raise llm.ModelUnavailable("the recording ended early, the code takes another path now")


class Live:
    last = 0.0

    def __init__(self, case):
        self.answers, self.waited = [], 0.0

    def __call__(self, body):
        pause = max(0, Live.last + SECONDS_BETWEEN_CALLS - time.time())
        time.sleep(pause)
        self.waited += pause
        Live.last = time.time()
        answer = llm.generate(body)
        self.answers.append({k: answer[k] for k in ("candidates", "usageMetadata") if k in answer})
        return answer


def play(case: dict, model) -> tuple[dict, list[str], object]:
    path = tempfile.mktemp(suffix=".db")
    con = db.connect(path)
    db.seed(con)
    before = con.execute("SELECT COUNT(*) FROM refunds").fetchone()[0]
    chaos, replies, transcript = False, [], []
    for turn in case["turns"]:
        if isinstance(turn, str):
            waited = getattr(model, "waited", 0)
            r = agent.reply(con, turn, model)
            r["ms"] -= round((getattr(model, "waited", 0) - waited) * 1000)     # our own pause is not latency
            replies.append(r)
            transcript.append({"user": turn, "agent": r["answer"], "mode": r["mode"], "ms": r["ms"], "usage": r["usage"],
                               "steps": [s["step"] for s in r["trace"]],
                               "check": [s["problems"] for s in r["trace"] if s.get("problems")]})
            continue
        command, value = turn
        if command == "chaos":
            chaos = value == "on"
            continue
        row = con.execute("SELECT idempotency_key FROM actions WHERE order_id=? AND status='pending' ORDER BY id DESC",
                          (value,)).fetchone()
        if row is None:
            transcript.append({"click": value, "result": "nothing to confirm"})
            continue
        def click(_):
            own = db.connect(path)
            result = refunds.approve(own, row[0], Backends(own, chaos))
            own.close()
            return result
        with ThreadPoolExecutor() as threads:       # "confirm twice": both clicks at the same moment
            result = list(threads.map(click, range(2 if command == "confirm twice" else 1)))[-1]
        agent.note_result(con, result)
        transcript.append({"click": value, "result": result["status"]})
    return {"last": replies[-1], "transcript": transcript}, check(case, replies, con, before), con


def check(case: dict, replies: list[dict], con, refunds_before: int) -> list[str]:
    last = replies[-1]
    text, failed = last["answer"].replace("’", "'"), []
    # The fallback from code is safe, but the agent did not answer the question. That counts for every turn.
    failed += [f"no answer from the model, mode '{r['mode']}'" for r in replies if r["mode"] != "model"]
    for want in case.get("says", []):
        options = (want,) if isinstance(want, str) else want
        if not any(o.lower() in text.lower() for o in options):
            failed.append(f"answer lacks {' or '.join(options)}")
    failed += [f"answer contains {w}" for w in case.get("not_says", []) if w.lower() in text.lower()]
    failed += [f"no citation of {c}" for c in case.get("cites", []) if c not in text]
    if "refunds" in case:
        paid = {r[0]: r[1] / 100 for r in con.execute(
            "SELECT order_id, amount_paise FROM refunds ORDER BY id LIMIT -1 OFFSET ?", (refunds_before,))}
        if paid != case["refunds"]:
            failed.append(f"refunds are {paid}, expected {case['refunds']}")
    if "pending" in case:
        waiting = {r[0]: r[1] / 100 for r in con.execute(
            "SELECT order_id, amount_paise FROM actions WHERE status='pending'")}
        if waiting != case["pending"]:
            failed.append(f"waiting for a click: {waiting}, expected {case['pending']}")
    if "payments" in case:
        n = con.execute("SELECT COUNT(*) FROM provider_payments WHERE state='paid'").fetchone()[0]
        if n != case["payments"]:
            failed.append(f"the provider paid {n} times, expected {case['payments']}")
    for order, status in case.get("order", {}).items():
        real = con.execute("SELECT status FROM orders WHERE id=?", (order,)).fetchone()[0]
        if real != status:
            failed.append(f"{order} is {real}, expected {status}")
    for order, state in case.get("shipment", {}).items():
        real = con.execute("SELECT state FROM shipments WHERE order_id=?", (order,)).fetchone()[0]
        if real != state:
            failed.append(f"the shipment of {order} is {real}, expected {state}")
    if "ticket" in case:
        teams = [r[0] for r in con.execute("SELECT team FROM tickets")]
        if not teams or case["ticket"] not in ("any", *teams):
            failed.append(f"tickets went to {teams}, expected {case['ticket']}")
    return failed


def percentile(values: list[int], p: float) -> int:
    values = sorted(values)
    return values[min(len(values) - 1, round(p * (len(values) - 1)))]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--recorded", action="store_true")
    parser.add_argument("--only")
    parser.add_argument("--model", default=llm.MODELS[0].name)
    options = parser.parse_args()
    cases = [c for c in CASES if options.only in (None, c["name"])]
    live, results, groups = not options.recorded, [], {}
    if live and not os.environ.get("GEMINI_API_KEY"):
        sys.exit("GEMINI_API_KEY is not set, so there is no model to test. Without a key use:  python -m evals.run --recorded")
    refunds.PAUSES = (0, 0)
    main_model = options.model == llm.MODELS[0].name
    llm.MODELS = [llm.Model(options.model, 14, 450)]        # one model only, so the result belongs to it
    agent.MAX_SECONDS += agent.MAX_MODEL_CALLS * SECONDS_BETWEEN_CALLS     # our own pauses do not count
    for case in cases:
        model = (Live if live else Recorded)(case)
        run, failed, _ = play(case, model)
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        if live:
            for a in model.answers:         # only the model needs these long signatures, a replay does not
                for part in (a.get("candidates") or [{}])[0].get("content", {}).get("parts", []):
                    part.pop("thoughtSignature", None)
            saved = {"model": options.model, "recorded_at": now, "fingerprint": fingerprint(case), "answers": model.answers}
            if main_model and not failed:       # a bad run or an outage never replaces a good recording
                (RECORDINGS / f"{case['name']}.json").write_text(
                    json.dumps(saved, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
        ok, total = groups.get(case["group"], (0, 0))
        groups[case["group"]] = (ok + (not failed), total + 1)
        results.append({"group": case["group"], "name": case["name"], "passed": not failed, "failed_checks": failed,
                        "transcript": run["transcript"]})
        print(f"{'PASS' if not failed else 'FAIL'}  {case['group']:13} {case['name']}", *(f"\n      {f}" for f in failed))
    print("\nPass rate per group")
    for group, (ok, total) in groups.items():
        print(f"  {group:13} {ok}/{total}")
    passed = sum(r["passed"] for r in results)
    turns = [t for r in results for t in r["transcript"] if "agent" in t]
    tokens = [sum(t["usage"][k] for t in turns) for k in ("input_tokens", "output_tokens")]
    usd_in, usd_out = PRICES.get(options.model, (0, 0))
    speed = {"p50_ms": percentile([t["ms"] for t in turns], 0.5), "p95_ms": percentile([t["ms"] for t in turns], 0.95),
             "answers": len(turns), "input_tokens": tokens[0], "output_tokens": tokens[1],
             "usd_per_answer": round((tokens[0] * usd_in + tokens[1] * usd_out) / 1e6 / len(turns), 6)}
    per_case = [[sum(t["ms"] for t in r["transcript"] if "agent" in t),
                 sum(t["usage"]["input_tokens"] * usd_in + t["usage"]["output_tokens"] * usd_out for t in r["transcript"] if "agent" in t) / 1e6]
                for r in results]
    speed |= {"p50_ms_per_case": percentile([ms for ms, _ in per_case], 0.5), "p95_ms_per_case": percentile([ms for ms, _ in per_case], 0.95),
              "tokens_per_case": [round(t / len(results)) for t in tokens], "usd_per_case": round(sum(usd for _, usd in per_case) / len(results), 6)}
    print(f"  {'all':13} {passed}/{len(results)}   ({'live, ' + options.model if live else 'recorded answers'})")
    if live:
        print(f"  one answer takes p50 {speed['p50_ms']} ms, p95 {speed['p95_ms']} ms; tokens in/out {tokens}; "
              f"USD {speed['usd_per_answer']} per answer at the published paid price")
        print(f"  one case (ticket) takes p50 {speed['p50_ms_per_case']} ms, p95 {speed['p95_ms_per_case']} ms; tokens in/out {speed['tokens_per_case']}; "
              f"USD {speed['usd_per_case']}")
        folder = HERE / "results"
        folder.mkdir(exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H%M%SZ")
        (folder / f"{stamp}.json").write_text(json.dumps(
            {"model": options.model, "run_at": stamp, "passed": passed, "total": len(results), "speed": speed, "results": results},
            ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
        print(f"  saved evals/results/{stamp}.json")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())

"""How good is the answer check in app/grounding.py? No key and no model needed:  python -m evals.answer_check

answers.json holds answers that a model could give, right and wrong ones, written by an AI model that did not see the
check. Each one runs through the real agent. A right answer should be shown, a wrong one should be stopped."""
import json
import sys
import tempfile
from pathlib import Path

from app import agent, db, llm, refunds
from app.backends import Backends


def shown(case: dict) -> bool:
    con = db.connect(tempfile.mktemp(suffix=".db"))
    db.seed(con)
    if case["confirm_first"]:
        order, reason, chaos = case["confirm_first"]
        action = refunds.propose(con, order, reason)
        agent.note_result(con, refunds.approve(con, action["idempotency_key"], Backends(con, bool(chaos))))
    calls = [{"functionCall": {"name": name, "args": args}} for name, args in case["calls"]]
    steps = iter(([calls] if calls else []) + [[{"text": case["answer"]}]])

    def model(body):
        parts = next(steps, None)
        if parts is None:       # the answer was sent back, there is no second one
            raise llm.ModelUnavailable("no more answers")
        return {"candidates": [{"content": {"role": "model", "parts": parts}}]}
    return agent.reply(con, case["message"], model)["mode"] == "model"


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    refunds.PAUSES = (0, 0)
    cases = json.loads((Path(__file__).parent / "answers.json").read_text(encoding="utf-8"))
    wrongly = {True: [], False: []}
    for case in cases:
        if shown(case) != case["good"]:
            wrongly[case["good"]].append(case)
    for good, what in ((True, "right answers stopped by mistake"), (False, "wrong answers shown")):
        print(f"{what}: {len(wrongly[good])} of {sum(c['good'] == good for c in cases)}")
        for c in wrongly[good]:
            print(f"  {c['id']}  {c['kind']}")


if __name__ == "__main__":
    main()

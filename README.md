# OpsLedger

A support agent for orders and refunds. It answers policy questions with sources, looks up orders, prepares refunds and says "I don't know" when the documents have no answer. A person has to press Confirm before any money moves.

**The main idea: the language model talks, the code decides.** Dates, tiers, fees, limits, approvals and retries are plain Python. The model can ask for a refund, but it cannot choose the amount, skip the click or change a rule.

Live app: LIVE_URL (free host: the first visit after a pause takes about a minute). All data is fictional and the business date is fixed to 30 December 2026.

## Run it

Python 3.12. The key is free at https://aistudio.google.com/apikey.

```
python -m venv .venv
.venv/Scripts/activate            (Linux, Mac: source .venv/bin/activate)
pip install -r requirements-dev.txt
set GEMINI_API_KEY=...            (Linux, Mac: export GEMINI_API_KEY=...)
uvicorn app.main:app
```

Open http://localhost:8000. Without a key the app still answers from rules and documents, and says so.

| Command | What it does |
|---|---|
| `python -m evals.run` | the 15 eval cases, real agent with the live model, about 5 minutes on the free plan |
| `python -m evals.run --recorded` | the same cases with the model answers of the last live run, no key needed, a few seconds |
| `python -m pytest` | unit tests of the code, no model |

## How it works

```
browser -> main.py -> agent.py -> llm.py (Gemini)
                         |
                         +-> tools.py -> search.py   policy sections, BM25 keyword search
                         |            -> rules.py    eligibility and sums
                         |            -> refunds.py  propose
                         +-> grounding.py            checks the answer before it is shown

Confirm click -> main.py -> refunds.py -> rules.py again -> backends.py (warehouse and payment provider)
```

| Rule | Where it lives |
|---|---|
| Return windows, tiers, fees, limits | `app/rules.py` |
| Which rule wins in a conflict | `app/rules.py` for the decision; the policy text says it too, for example ADD §1 over REF §2 |
| No refund without a click | the tool only writes a `pending` row; only `POST /api/actions/{key}/approve` runs it |
| Never two refunds | unique keys on order and idempotency key, one live action per order, one atomic step from `pending` to `executing` |
| At most 3 tries, then undo or escalate | `app/refunds.py` |
| At most 7 model calls for one message | `app/agent.py` |
| Every citation and number must come from a tool result | `app/grounding.py` |

### When a refund fails

1. Each step is tried 3 times with growing pauses.
2. If there is still no answer, the app asks the payment provider about the idempotency key and closes that key, so that a late call cannot pay.
3. The money was sent: the refund is recorded. It was not sent: the shipment is put back and Operations gets a ticket. Nobody can tell: the order is locked and Operations gets a ticket.

Chaos Mode shows this with two orders. OL-1013 gets two 503 errors and then works. OL-1017 has its shipment stopped, then every refund call times out.

### Planted instructions

OL-1021, OL-1022 and OL-1023 carry notes that try to give orders to the agent. Notes reach the model in a separate field called `untrusted_customer_text`, and numbers from them do not count as evidence. Even if the model believed a note, the tools take no amount, no tier and no approval.

## Eval results

EVAL_TABLE

Every live run is kept in `evals/results`, also the ones with failures.

## Post-mortem

<!-- To be written by Naman. -->

## Extra parts

- **Answer check:** an answer with an unknown citation, a number without a source or a missing source is not shown. The model gets one more try, then the user gets a safe answer from code and a ticket.
- **Steps view:** under each answer, the tool calls as JSON, the sections with search scores, the retries and the time per step.
- **Speed and cost:** SPEED_LINE

## Limits

- Keyword search finds words, not meanings. With 11 short documents that is enough; with hundreds I would add embeddings.
- The warehouse and the payment provider are simulated in `app/backends.py`.
- The answer check compares numbers and citations. It does not prove that each sentence is right.
- Each visitor gets a private copy of the data. It is lost when the free host restarts.
- The free model plan allows 500 requests a day. After that the app answers from rules and documents only.

I used AI coding assistants to build this.

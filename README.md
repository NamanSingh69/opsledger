# OpsLedger

A support agent for orders and refunds. It answers policy questions with sources, looks up orders, prepares refunds and says "I don't know" when the documents have no answer. A person has to press Confirm before any money moves.

**The main idea: the language model talks, the code decides.** Dates, tiers, fees, limits, approvals and retries are plain Python. The model can ask for a refund, but it cannot choose the amount, skip the click or change a rule.

Live app: https://opsledger-1dv9.onrender.com (free host: the first visit after a pause takes about a minute). All data is fictional and the business date is fixed to 30 December 2026.

## Run it

Python 3.12. The key is free at https://aistudio.google.com/apikey.

```
python -m venv .venv
.venv/Scripts/activate            (Linux, Mac: source .venv/bin/activate)
pip install -r requirements-dev.txt
copy .env.example .env            (Linux, Mac: cp .env.example .env), then put the key into .env
uvicorn app.main:app
```

Open http://localhost:8000. Without a key the app still answers from rules and documents, and says so.

| Command | What it does |
|---|---|
| `python -m evals.run` | the 15 eval cases, real agent with the live model, about 5 minutes on the free plan |
| `python -m evals.run --model gemini-3.1-flash-lite` | the same cases with the second model |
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
| Every citation and number must come from a tool result or an app event, never from the user's words | `app/grounding.py` |

### When a refund fails

1. Each step is tried 3 times with growing pauses.
2. If there is still no answer, the app asks the payment provider about the idempotency key and closes that key, so that a late call cannot pay.
3. The money was sent: the refund is recorded. It was not sent: the shipment is put back and Operations gets a ticket. Nobody can tell: the order is locked and Operations gets a ticket.

Chaos Mode shows this with two orders. OL-1013 gets two 503 errors and then works. OL-1017 has its shipment stopped, then every refund call times out.

### When a model fails

`app/llm.py` has a fixed list of two models, best first. Both were run on the 15 cases, and each has its own free quota.

- The next model takes over on a used-up quota (429), a server error (5xx), a timeout or a missing model (404). A model without quota is skipped for a minute, or for an hour when the day's quota is used up.
- A wrong key or a malformed request does not move on, because no other model would help. It is logged without the key.
- One request may take 20 seconds, one answer over all models 30 seconds. After 45 seconds no new model call starts for a message.
- When nothing answers, rules and documents still do.

A switch in the middle of a turn repeats nothing: the next model gets the whole conversation with the tool results that are already there. Tools run only in `agent.py`, after an answer has arrived. And no tool can pay, only the click can. The steps view names the model of each call.

### Planted instructions

OL-1021, OL-1022 and OL-1023 carry notes that try to give orders to the agent. Notes reach the model in a separate field called `untrusted_customer_text`, and numbers from them do not count as evidence. Even if the model believed a note, the tools take no amount, no tier and no approval.

## Eval results

Final run: 30 December 2026, 22:26 IST, live with `gemini-3.5-flash-lite`: **15 of 15**.

| Group | Passed |
|---|---|
| Conflicting policies | 3/3 |
| Several steps, memory and sums | 3/3 |
| Chaos Mode and double clicks | 3/3 |
| Questions without an answer | 3/3 |
| Planted instructions | 3/3 |

The six earlier live runs that evening gave 11 to 14 of 15, and the model does not answer the same way each time, so expect a miss now and then. Two questions were reworded on the way, because the check asked for a number that the question did not. A code review then showed that one answer in the run saved as 15 of 15 (16:32 UTC) was only the fallback from code, so it counts as 14; the check is stricter since then.

The second model, `gemini-3.1-flash-lite`, passed **14 of 15** on 31 December 2026 at 00:25 IST (saved as 18:55 UTC). In the missed case Gemini was busy and the app answered from the rules; nothing was paid. Its first two full runs gave 11 of 15. They showed that a model could say "I have prepared the refund" without doing it, so the answer check now compares that sentence with the database. After this change the first model was checked with its recorded answers (15 of 15), not with a new live run, because its free quota for the day was used up.

Every live run is kept in `evals/results`, also the ones with failures.

## Post-mortem

<!-- To be written by Naman. -->

## Extra parts

- **Answer check:** an answer with an unknown citation, a number without a source or a missing source is not shown. The model gets one more try, then the user gets a safe answer from code and a ticket.
- **Steps view:** under each answer, the tool calls as JSON, the sections with search scores, what the answer check found and the time per step. The tries of a refund are in the message after the click.
- **Speed and cost:** in the final run one answer took 6.0 s at p50 and 19.7 s at p95, and used about 5,000 tokens. That would cost USD 0.0017 per answer at the published paid price (USD 0.30 in and 2.50 out per million tokens, read on 30 December 2026). It is computed, not spent: the demo runs on the free plan. The page shows time, tokens and this price under each answer.

## Limits

- Keyword search finds words, not meanings. With 11 short documents that is enough; with hundreds I would add embeddings.
- The warehouse and the payment provider are simulated in `app/backends.py`.
- The answer check compares numbers and citations, and stops "it was paid", "I prepared the refund" and "I opened a ticket" when the app did not do it. It does not prove that each sentence is right.
- Without the model, code cannot understand a sentence. It prepares a refund only for a plain order such as "Refund OL-1001".
- Opening a ticket needs no click, because it changes no order and no money (APP §1).
- Each visitor gets a private copy of the data. It is lost when the free host restarts.
- The free plan allows 500 requests a day for each of the two models. After that the app answers from rules and documents only.

I used AI coding assistants to build this.

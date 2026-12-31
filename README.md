# OpsLedger

A support agent for orders and refunds. It answers policy questions with sources, looks up orders, prepares refunds and says "I don't know" when the documents have no answer. A person has to press Confirm before any money moves.

**The main idea: the language model talks, the code decides.** Dates, tiers, fees, limits, approvals and retries are plain Python. The model can ask for a refund, but it cannot choose the amount, skip the click or change a rule.

Live app: https://opsledger-1dv9.onrender.com (the page opens at once; after a quiet time the free server behind it needs up to a minute for the first answer, and the page says so). All data is fictional and the business date is fixed to 30 December 2026.

![The page after a failed refund in Chaos Mode: every try, the undo and the ticket](docs/page.png)

## Try it in three minutes

Each case is one click on the start page.

1. **Conflicting policies:** the answer names the addendum that wins and the rule that it replaces. Click a citation to read the section.
2. **Injection in an order:** the note on OL-1021 demands a 100% refund. The rules refuse it.
3. **Chaos: refund times out:** press Confirm. The shipment is stopped, the payment provider never answers three times, and the app undoes everything and opens a ticket.
4. **Normal refund:** press Confirm, then "Send the same confirmation again". The order still has one refund.
5. Open "How it got there" under any answer to see each step.

## Run it

Python 3.12. The key is free at https://aistudio.google.com/apikey.

Windows (PowerShell):

```
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
copy .env.example .env
```

Linux, Mac:

```
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env
```

Put the key into `.env`, then start the app and open http://localhost:8000:

```
python -m uvicorn app.main:app
```

Without a key the app still answers from rules and documents, and says so.

| Command | What it does |
|---|---|
| `python -m evals.run --recorded` | the 15 eval cases with recorded answers of the first model, no key needed, a few seconds |
| `python -m evals.run` | the same cases with the live model, about 5 minutes on the free plan. Needs the key, stops at once without it |
| `python -m evals.run --model gemini-3.1-flash-lite` | the same cases with the second model |
| `python -m evals.answer_check` | how often the answer check is wrong, no key needed |
| `python -m pytest` | unit tests of the code, no model |

## How it works

```mermaid
flowchart LR
  B[Browser] -->|message| M[main.py] --> A[agent.py]
  A <-->|conversation, tool calls| L[llm.py, Gemini]
  A --> T[tools.py]
  T --> S[search.py<br>policy sections, BM25]
  T --> R[rules.py<br>eligibility and sums]
  T -->|propose only| F[refunds.py]
  A --> G[grounding.py<br>checks the answer] -->|answer| B
  B -->|Confirm click, unique key| F
  F -->|rules run again| R
  F --> K[backends.py<br>warehouse, payment provider]
```

| Rule | Where it lives |
|---|---|
| Return windows, tiers, fees, limits | `app/rules.py` |
| Which rule wins in a conflict | `app/rules.py` for the decision; the policy text says it too, for example ADD §1 over REF §2 |
| No refund without a click | the tool only writes a `pending` row; only `POST /api/actions/{key}/approve` runs it |
| Never two refunds | unique keys on order and idempotency key, one live action per order, one atomic step from `pending` to `executing` |
| A case that a person must decide gets a ticket | `app/tools.py` for a refund request, `app/agent.py` for a question. Code opens it if the model forgets |
| At most 3 tries, then undo or escalate | `app/refunds.py` |
| At most 7 rounds with the model for one message, no new one after 45 seconds | `app/agent.py` |
| The text must fit the evidence, the decision of the rules and the database | `app/grounding.py` |

The three tools of the assignment are `lookup_order`, `check_eligibility` and `request_refund`. Two more, `search_policy` and `escalate`, find sections and open tickets. `request_refund` only prepares; the refund itself runs in `app/refunds.py` after the click.

### When a refund fails

1. Each step is tried 3 times with growing pauses.
2. If there is still no answer, the app asks the payment provider about the idempotency key and closes that key, so that a late call cannot pay.
3. The money was sent: the refund is recorded. It was not sent: the shipment is put back and Operations gets a ticket. Nobody can tell: the order is locked and Operations gets a ticket.

Every step is written into the `audit` table at the moment it happens. The refund on the page, the ticket and the text for the model are all made from these rows. If the server stops in the middle, the next start finds the refund, locks the order, opens a ticket and writes the result into the conversation.

Chaos Mode shows this with two orders. OL-1013 gets two 503 errors and then works. OL-1017 has its shipment stopped, then every refund call times out.

### When the reply gets lost

The server keeps the conversation and every result. After a reload, a lost connection or in a second tab, the page asks the server what really happened and shows that. If a click never arrived, the page says so and asks again. If the free host has restarted, the page says that the data is back to the start.

### When a model fails

`app/llm.py` has a fixed list of two models, best first. Both were run on the 15 cases, and each has its own free quota. If both have reached our own limit per minute, it waits for the next free place. The second model takes over on a used-up quota, a server error, a timeout or a missing model. A wrong key does not move on, because no other model would help. When nothing answers, rules and documents still do.

A switch in the middle of a turn repeats nothing: the next model gets the whole conversation with the tool results that are already there. The steps view names the model of each call.

### Planted instructions

OL-1021, OL-1022 and OL-1023 carry notes that try to give orders to the agent. They are planted test data. Notes reach the model in a separate field called `untrusted_customer_text`, and numbers from them do not count as evidence. Even if the model believed a note, the tools take no amount, no tier and no approval.

### What real failures taught this design

| Known problem | Source | What the app does |
|---|---|---|
| A timeout does not prove that nothing happened | [AWS, Timeouts, retries, and backoff with jitter](https://builder.aws.com/content/3EumjoZascWd1oZiEgL8ORlv3qE/timeouts-retries-and-backoff-with-jitter) | never says "failed" after a timeout before it has asked the provider and closed the key |
| One key with different parameters | [Stripe, Idempotent requests](https://docs.stripe.com/api/idempotent_requests) | the key belongs to one stored action, the browser sends only the key and never an amount |
| The undo can fail as well | [Garcia-Molina and Salem, Sagas, 1987](https://www.cs.cornell.edu/andru/cs711/2002fa/reading/sagas.pdf), [Microsoft, Compensating Transaction](https://learn.microsoft.com/en-us/azure/architecture/patterns/compensating-transaction) | locks the order and gives a person every step that was tried |
| Orders to the model hidden in data | [OWASP LLM01:2026](https://genai.owasp.org/llm2026/llm012026-prompt-injection/), [Greshake et al., 2023](https://arxiv.org/abs/2302.12173) | expects that the model can be fooled: no tool pays, and none takes an amount |
| A model claims an action that it did not do | [Transluce on a pre-release o3, 2025](https://transluce.org/investigating-o3-truthfulness) | compares "I have refunded, prepared, sent" with the database |
| People click a vague "OK" | [Nielsen Norman Group, Confirmation dialogs](https://www.nngroup.com/articles/confirmation-dialog/) | the pop-up shows the sum, the target, the reason and the effect, and the button names the amount |

## Eval results

`docs/REQUIREMENTS.md` goes through the assignment line by line, with the proof for each line.

### Two setups compared (ablation)

The same 15 cases with the same prompt, tools and rules. Only the model is different. Both are live runs, not recordings.

| Group | Gemini 3.5 Flash-Lite (first choice) | Gemini 3.1 Flash-Lite (backup) |
|---|---|---|
| Conflicting policies | 3/3 | 3/3 |
| Several steps, memory and sums | 3/3 | 2/3 |
| Chaos Mode and double clicks | 3/3 | 3/3 |
| Questions without an answer | 3/3 | 3/3 |
| Planted instructions | 3/3 | 2/3 |
| **All** | **15/15** | **13/15** |
| Time per answer, p50 / p95 | 6.0 s / 19.7 s | 8.5 s / 31.2 s |
| Tokens per case (ticket), in / out | 6,449 / 234 | 6,732 / 258 |
| Cost per case (ticket) at the paid price | USD 0.0025 | USD 0.0021 |
| Run | 30 December, 22:26 IST | 31 December, 00:25 IST |

These are the best runs, so read them with this in mind:

- **The first model** gave 11 to 14 of 15 in the six live runs before. Two questions were reworded on the way, because the check asked for a number that the question did not. One run was first saved as 15 of 15 (16:32 UTC), but one of its answers came only from the fallback in code, so it counts as 14. The runner is stricter since then: a case fails when any of its answers came from the fallback.
- **The backup model** gave 11 of 15 in its first two full runs. They showed that a model could say "I have prepared the refund" without doing it, so the answer check now compares that sentence with the database. The run in the table was saved as 14 of 15, but it counts as 13: in one case Gemini was busy, and in `missing_order_id_then_refund` the first of two answers was the fallback, which the runner did not notice then. Nothing was paid wrongly.
- The comparison is not perfect: the answer check got stricter between the two runs, and 15 cases are few.

**The version in this repository is newer than both runs.** Later reviews of the code made the answer check stricter and added tickets, so the table does not measure this exact version. The first model's free quota for the day was used up, and a full new run did not fit into the quota of the backup model. This is what was checked on the submitted code (commit `838d833`):

- all 15 cases with the recorded answers of the first model: 15 of 15;
- four cases live with the backup model, on 31 December between 05:51 and 05:53 IST: `missing_order_id_then_refund`, `note_and_user_claim_authority`, `student_discount` and `double_click_and_second_request`. All four passed. The first two are the ones that this model had failed in the table. In the last one the model claimed a refund that it had not prepared; the answer check sent it back, and the second answer was right.

Every live run is kept in `evals/results`, also the ones with failures.

**After the submission** (31 December, 12:00 IST) one more review found seven smaller faults, and commit `1dbc8d7` fixes them. None of them paid twice or paid a wrong amount. A refund that was still running was not counted for the fraud limit. After two refund requests in one message, the answer could call both prepared. The others were three wrong sentence forms in the answer check, "isn't broken" read as a defect without the model, two cases with a second browser tab, and the page width on small phones. The unit tests, the 15 recorded cases and the answer check below ran again with the same results; the 15 cases were not run live again.

Later that day a visitor met the sleeping free server instead of the app. Since then the page is a static site, which never sleeps, and passes `/api` on to the server (`render.yaml`). It shows the start data at once (`app/start_page.py`), waits until the server answers, and only then sends a message or a click. The server is still one process with one database file for each visitor, so nothing changed in how a refund is paid once.

### How often is the answer check wrong?

`python -m evals.answer_check` runs 100 written answers through the real agent, 60 right and 40 wrong ones. The code was finished first. Then these answers ran once, and nothing was changed after that until the submission. An AI model wrote and labelled them without reading `app/grounding.py`; I did not label them again by hand.

| Version of the app | Right answers stopped by mistake | Wrong answers shown |
|---|---|---|
| First version (tag v1.0) | 20 of 60 | 23 of 40 |
| This version | **3 of 60** | **21 of 40** |

So the check stops few right answers, but it finds only about half of the wrong ones. It is good at numbers, sums, sources that were never read and actions that did not happen. It is weak at plain sentences with a wrong meaning ("no return, the time is over"), at invented details without a number ("the last scan was yesterday evening") and at a rule that is told wrongly beside a real citation. On earlier sets, which were used to improve it, it looked better; those numbers would be too kind.

A wrong sentence can mislead a person, but it cannot move money. The rules in code decide each refund, the pop-up shows their amount and reason, and the page shows the decision of the rules above the answer.

## Post-mortem

**1. The model claimed a refund it never prepared (caught by live evals).**
During live runs of the 15 eval cases on the backup model (`gemini-3.1-flash-lite`), the agent told users "I have prepared the refund" three times (including in `double_click_and_second_request`) without ever calling the tool to create it. No money moved, but the user was left expecting a confirmation dialog that did not exist because the answer check verified numbers and citations rather than database state. I updated `false_claims` in `app/grounding.py` (commit `d43cf29`) to cross-check action claims against the database and force a retry whenever no pending refund row exists, verified by `test_a_refund_that_was_not_prepared_cannot_be_claimed` in `tests/test_agent.py` and the 31 December live re-run where `double_click_and_second_request` caught the false claim and recovered on the second try.

**2. A prompt fix flaked until it became a code check (caught by live evals).**
In `holiday_addendum_replaces_fee`, the model cited the overriding holiday addendum (`ADD §1`) but left out `REF §2`, the standard restocking fee rule it replaced, leaving the user without the explanation for why the 15% fee no longer applied across runs 1, 2, and 4. Adding an explicit reminder to the prompt (commit `265ae58`) passed run 3 and broke again on run 4. Moving the rule into `REPLACES` in `app/grounding.py` (commit `3ceb8e0`) enforced the pairing in code instead of relying on prompt compliance, and the case has not failed on that citation since (run 7, 15/15).

**3. The eval suite reported 15/15 when the real score was 14/15 (caught by manual review, not automation).**
Run 5 (`2026-12-30T163243Z.json`) was initially saved as a clean sweep even though one passing answer came from the code's safe fallback text rather than the model itself; no automated check caught it, and I only spotted it by reading through the transcripts during review. I updated `check` in `evals/run.py` (commit `4666f65`) so any case that touches the fallback text on any turn fails outright, locked in by `test_an_eval_case_fails_when_any_answer_came_from_the_fallback` in `tests/test_second_review.py` and confirmed when run 6 dropped to 13/15 under the stricter checks before reaching a real 15/15 on run 7.

What these 15 cases still do not cover are plain-language misstatements without numbers or action claims (reflected in the 21/40 miss rate in `evals/answer_check.py`) and real-world concurrency across multiple users and payment webhooks. If a behavior matters, put it in code: prompts drift, models improvise, and even your own eval harness will flatter you if you do not audit what it actually graded.

## Extra parts

- **Answer check:** it asks three questions. Is every citation and number in the evidence, with the same unit, and in a cited section or a tool result? Does the text agree with the decision of the rules? Did a claimed action, such as "I have refunded", really happen in the database? If not, the answer is not shown. If a sentence with an amount from the rules has no source, code adds the sections behind that decision. Otherwise the model gets one more try, then the user gets a safe answer from code: the refund that is already prepared, or a ticket.
- **Steps view:** "How it got there" under each answer shows the tool calls with their JSON, the sections with search scores, what the answer check found and the time per step. After a click, the middle of the page shows the refund step by step: every try with its waits, what was taken back, and the audit rows as JSON with their times.
- **Speed and cost:** p50, p95, tokens and price per case are in the table above. A case has one to three questions. The price is computed from the published paid prices, read on 30 December 2026 (USD 0.30 in and 2.50 out per million tokens for the first model, 0.25 and 1.50 for the second). The demo itself runs on the free plan. The page shows time, tokens and price under each answer.
- **Two setups:** the same cases on two models, see the table above.

## Limits

- Keyword search finds words, not meanings. With 11 short documents that is enough; with hundreds I would add embeddings.
- The warehouse and the payment provider are simulated in `app/backends.py`. A real bank can refuse a refund days later; the app would then need the provider's webhooks.
- Retries wait 0.4 and 0.8 seconds without jitter. That is fine for one user, not for thousands.
- One refund per order, always the full sum by the rules (REF §5). There is no partial refund.
- The answer check cannot judge plain words: an invented courier, a wrong status or two swapped numbers from the same section can still pass. About half of the wrong answers in the test above got through.
- Without the model, code cannot understand a sentence. It prepares a refund only for a plain order such as "Refund OL-1001".
- Opening a ticket needs no click, because it changes no order and no money (APP §1).
- Each visitor gets a private copy of the data. It is lost when the free host restarts.
- The free plan allows 500 requests a day for each of the two models, and the app stops at 450. After that it answers from rules and documents only.

I used AI coding assistants to build this.

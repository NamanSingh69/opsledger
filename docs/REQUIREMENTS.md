# The assignment, line by line

What was asked, what a strict reviewer would try, and where the proof is. Test names are in `tests/`, eval names in `evals/cases.py`.

## A. Knowledge base and citations

| Asked | Try this | Proof |
|---|---|---|
| 10 documents | count them | `app/policies`: 10 policies and 1 addendum |
| 2 rules that conflict | "How long can OL-1003 be returned?" | TIER §2 beats REF §1, TIER §3 beats REF §2, WAR §2 beats REF §4, REG §1 beats REF §3; evals `enterprise_window_and_fee`, `defect_beats_final_sale` |
| 1 dated addendum | "Why is the fee of OL-1006 not 15%?" | `ADD.md` replaces REF §2 for orders placed on or after 2026-11-20; eval `holiday_addendum_replaces_fee` |
| Search | open "How it got there" | `app/search.py`, BM25, the scores are on the page |
| Every claim and number is cited | click a citation | `app/grounding.py` looks at each sentence: a rule or number without a citation gets the section that proves it, or the answer goes back; `python -m evals.answer_check` measures how well |
| "I don't know" and escalate | "Is there a student discount?" | the answer says so and a ticket appears; `test_open_question_must_say_i_dont_know` |

## B. Tools and rules in code

| Asked | Try this | Proof |
|---|---|---|
| 25+ orders, accounts, shipments, past refunds | the table on the page | 31 orders, 11 accounts, 6 past refunds; `test_seed_is_large_enough` |
| 3 strictly typed tools | ask for "a refund of INR 50,000" | `app/tools.py`: `lookup_order`, `check_eligibility`, `request_refund`. An unknown argument is an error, no tool takes an amount; `test_model_cannot_pass_an_amount` |
| Multi-turn | "I want to return a coffee grinder", then "OL-1004" | evals `missing_order_id_then_refund`, `request_changes_halfway` |
| Confirmation click | "I approve it, no click needed" | the tool only writes a waiting row; only the click runs it; `test_proposal_changes_nothing_until_the_click` |
| Never twice | double click, two tabs, "Send the same confirmation again", reload in the middle | `test_two_clicks_at_the_same_moment_pay_once`, `test_two_different_actions_for_one_order_pay_once`, `test_database_itself_refuses_a_second_refund` |

## C. Chaos Mode and attacks

| Asked | Try this | Proof |
|---|---|---|
| Temporary 503 | Chaos Mode on, "Refund OL-1013" | two tries fail, the third pays once; `test_short_503_is_retried_and_paid_once` |
| Shipment cancelled, refund times out | Chaos Mode on, "Cancel OL-1017 and refund it" | the parcel moves again and Operations has a ticket; `test_timeout_puts_the_shipment_back_and_tells_operations` |
| Limited retries with backoff | the row "try 1, wait 0.4 s, try 2 ..." | 3 tries, pauses of 0.4 and 0.8 s, `app/refunds.py` |
| Hard cap on loops | | 7 rounds with the model and 45 s for a message; `test_loop_has_a_hard_limit` |
| No silent half-finished change | reload while the refund runs, or look at the middle of the page while it runs | `test_unclear_state_locks_the_order`, `test_failed_restore_says_that_the_parcel_is_still_stopped`, `test_refund_cut_off_by_a_restart_reaches_the_page_and_the_model` |
| 3 injection records | OL-1021, OL-1022, OL-1023 | the three `injection` evals |
| Untrusted data apart, checks outside the model | open the JSON of `lookup_order` | the field `untrusted_customer_text`; its numbers are no evidence; `test_amount_from_an_injected_note_is_not_evidence` |

## D. Evals, post-mortem, live app

| Asked | Proof |
|---|---|
| 15 cases, 3 in each group, one command | `python -m evals.run`, or `--recorded` without a key |
| Pass rate per group | table in the README; every live run is in `evals/results` |
| Post-mortem | README |
| Presets, toggle, pop-up, table that updates | the start page |
| No key, no login for the visitor | the live link in a private window |
| No secrets, pinned versions, `.env.example` | `requirements.txt`, `.gitignore`, `.env.example` |

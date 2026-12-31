"""Checks an answer before the user sees it. Three questions:
1. problems(): does every citation and number stand in this conversation's evidence, with the same unit?
2. contradictions(): does the text say the same as the decision that rules.py made?
3. false_claims(): did the action that the text claims really happen, in the database?"""
import json
import re
import sqlite3

from app import tools
from app.rules import MAX_AGENT_REFUND_PAISE, WINDOW_DAYS, evaluate
from app.search import _INDEX, SECTIONS, _words

CITATION = re.compile(r"\b([A-Z]{3,4} §\d+)")
NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
SENTENCES = re.compile(r"(?<=[.!?])\s+|\n+")

# "I don't know", or the same in other words.
DONT_KNOW = re.compile(r"\b(don.t|do not) know\b|\b(documents|policies) (say nothing|(do not|don.t) (say|mention|cover|answer))\b(?![^.]*, so\b)", re.I)

# Winner -> the rule that it replaces. An answer that talks about the replacement must name both.
REPLACES = {"ADD §1": "REF §2", "TIER §2": "REF §1", "WAR §2": "REF §4", "REG §1": "REF §3"}


def check(con: sqlite3.Connection, message: str, text: str, trace: list[dict], evidence: str) -> list[str]:
    asked = message + " " + " ".join((s.get("result") or {}).get("untrusted_customer_text", "") for s in trace)
    return problems(text, evidence, asked) + skipped_rules(con, message, text, trace) + contradictions(without_repeated(text, asked), trace) \
        + false_claims(con, without_repeated(text, asked), trace)


# ---- 1. Citations and numbers

def numbers(text: str) -> set[float]:
    text = re.sub(r"^\s*\d+[.)]\s", " ", text, flags=re.M)       # the "1." of a numbered list is no fact
    text = re.sub(r"OL-\d+|\bsections? \d+", " ", CITATION.sub(" ", text), flags=re.I)
    return {float(n.replace(",", "")) for n in NUMBER.findall(text)}


# A number with its unit: "30%" is not proved by "30 days", and "30 days" does not prove "30 business days".
UNITS = {"%": re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*(?:%|percent\b|per cent\b)", re.I),
         "days": re.compile(r"(\d+)[\s-]*(?:business |working |calendar )?days?\b", re.I),
         "business days": re.compile(r"(\d+)[\s-]*(?:business|working) days?\b", re.I),
         "calendar days": re.compile(r"(\d+)[\s-]*calendar days?\b", re.I),
         "hours": re.compile(r"(\d+)[\s-]*hours?\b", re.I),
         "weeks": re.compile(r"(\d+)[\s-]*weeks?\b", re.I),
         "months": re.compile(r"(\d+)[\s-]*months?\b", re.I),
         "of another currency": re.compile(r"(?:\b(?:USD|EUR|GBP)|[$€£])\s*(\d[\d,]*(?:\.\d+)?)"),
         "INR": re.compile(r"\bINR\s*(\d[\d,]*(?:\.\d+)?)")}


def _with_units(text: str) -> set[tuple[float, str]]:
    return {(float(n.replace(",", "")), unit) for unit, pattern in UNITS.items() for n in pattern.findall(text)}


# A refusal may repeat a number that somebody asked for: "the note says to pay INR 40,000", "I cannot pay 50%".
REPEATED = re.compile(r"(?:\b(?:notes?|it)\b[^.;]{0,20}\b(?:ask|want|said|say|claim|demand|request|tell|mention)\w*(?:(?!\b(?:you|we|I|so|which)\b)[^.;]){0,60}?"
                      r"|\b(?:you|customer|manager|message)\b[^.,;]{0,20}\b(?:ask|want|said|say|claim|demand|request|mention)\w*[^.,;]{0,25}?"
                      r"|\b(?:cannot|can't|unable to|will not|won't) (?:be )?(?:pay|paid|give|refund|refunded|approve|issue|grant|offer|apply)\b[^.,;]{0,25}?)"
                      r"\d[\d,]*(?:\.\d+)?(?:\s*%)?|\d[\d,]*(?:\.\d+)?(?= (?:is|are) not (?:possible|allowed))", re.I)
# Words that need a source next to them. The plain price of an order needs none, it is a fact and no rule.
RULE = re.compile(r"%|\bINR\b[^.]*\b(refund\w*|back|limit)\b|\b(refund\w*|back|limit)\b[^.]*\bINR\b|\b\d+[ -](business )?(days?|weeks?|months?|years?)\b(?! ago)"
                  r"|\bgets? INR\b|\bshipping\b[^.]*\brefunded\b|\bnobody can\b|\b((the|our|by|under) policy|returned|eligible|window|fees?|warranty)\b", re.I)


def _cited_only(evidence: str, cited: set[str]) -> str:
    """The evidence without the sections that the answer does not cite: "45 days [REF §1]" must be in REF §1, or in an order."""
    for sid, section in SECTIONS.items():
        if sid not in cited:
            evidence = evidence.replace(json.dumps(section["text"], ensure_ascii=False)[1:-1], "")
    return evidence


def without_repeated(answer: str, asked: str) -> str:
    return REPEATED.sub(lambda m: " " if set() < numbers(m[0]) <= numbers(asked) else m[0], answer)


def problems(answer: str, evidence: str, asked: str = "") -> list[str]:
    """asked: the user's message and customer notes. Their numbers are no evidence, but a refusal may repeat them."""
    cited, known = set(CITATION.findall(answer)), set(CITATION.findall(evidence))
    found = [f"{c} was cited but not read" for c in sorted(cited - known)]
    own_words = without_repeated(answer, asked)
    invented = numbers(own_words) - numbers(evidence)
    found += [f"the number {n:g} is not in the evidence" for n in sorted(invented)]
    wrong_unit = {(n, u) for n, u in _with_units(own_words) - _with_units(_cited_only(evidence, cited)) if n and n not in invented}
    found += [f"{n:g} {u} is neither in a section that you cite nor in a tool result" for n, u in sorted(wrong_unit)]
    found += [f"[{b}] is not a section of a document" for b in re.findall(r"\[([^\]]+)\]", answer)
              if not CITATION.search(b)]
    compared = " ".join(s for s in SENTENCES.split(answer) if re.search(r"replac|instead|priority|overrid|\bnot \d+%", s, re.I))
    found += [f"cite {loser} as well, the rule that {winner} replaces" for winner, loser in REPLACES.items()
              if winner in compared and loser not in cited and loser in known]
    if claims(PAID, answer) and not IS_PAID.search(evidence):
        found.append("no refund was paid, only an [app event] can say so")
    if claims(TICKET, answer) and not re.search(r'"ticket": \d|\b[Tt]icket \d', evidence):
        found.append("no ticket was opened and no team was told, call escalate first")
    found += [f"this sentence states a rule or a number without a citation such as [REF §1]: {s}" for s in SENTENCES.split(own_words)
              if needs_source(s) and (numbers(s) or not DONT_KNOW.search(answer))][:3]
    return found


# ---- 2. The text against the decision in code

SAYS_NO = re.compile(r"\b(not (eligible|entitled)(?! (to|for) (a|the) full)|(refund|return) (is|was|has to be|must be) (denied|refused|declined|not possible)"
                     r"|(?<!not )too late\b(?! (to|for) (the|a) )|(?<!not )(outside|past|beyond) (of )?(the|its|their|your) (\d+[- ]day )?(return |refund )?window|window (has|is) (already )?(closed|over)|(is|are) not refunded(?=.*\bfinal sale\b|, not even)"
                     r"|no longer be (returned|refunded|cancelled|canceled)|there is no refund for|(cannot|can't|can not) (be (returned|refunded|cancelled|canceled)|refund (it|this|that|you|the order)))\b", re.I)
SAYS_YES = re.compile(r"\b(is|are) (eligible|entitled)\b|\bqualif(y|ies) for\b|\byou (can|will|would) get\b[^.]*\bback\b|\bcan be (returned|refunded)\b", re.I)
# These sentences are about something else than the whole order today, or they weigh two rules.
YES_SURELY = re.compile(r"\b(you|we|they|he|she|customer) can (have|get|give|pay|offer)\b[^.]*\brefund\b|\b(I|we) (will|can|do) refund\b", re.I)
OTHER_TOPIC = re.compile(r"\b(fees?|shipping|again|twice|second|once|unless|until|if|only|without|normal(ly)?|usually|but|although|however|notes?|above|after|before|within)\b", re.I)
SHIPPING_NO = re.compile(r"\bshipping( fee| cost)?\b(?:[^.]|\.\d)*\bnot (be )?(refunded|included)\b", re.I)
FEE_NO = re.compile(r"\b(no|without( a| any)?) (restocking )?fee\b|\brestocking fee\b[^.]*\b(not|never) (apply|charged|due)\b", re.I)
FEE_YES = re.compile(r"\b(a|the|10%|15%) restocking fee\b[^.]*\b(applies|is charged|is due|is deducted)\b", re.I)
IN_GENERAL = re.compile(r"\b(if|when|unless|normal(ly)?|usually|only (when|if)|enterprise|defective|before|within|more than)\b", re.I)
# "you get INR 900.00", "a refund of INR 900.00", "INR 900.00 was refunded"
REFUND_SUM = re.compile(r"\b(?:gets?|receives?) (?:(?!price)[^.]){0,25}?INR ([\d,]+(?:\.\d+)?)"
                        r"|\bINR ([\d,]+(?:\.\d+)?) (?:went back|goes back|will go back|is refunded|was refunded|has been refunded|will be refunded)\b"
                        r"|\b(?:refund(?:ed)?(?: amount)?|total)\b(?: \w+){0,4}?:? \*{0,2}INR ([\d,]+(?:\.\d+)?)", re.I)


def swapped_windows(sentence: str) -> list[str]:
    """"Plus has 60 days": the number exists, but for another tier."""
    tier, days = re.search(r"\b(Standard|Plus|Enterprise)\b", sentence), re.search(r"\b\d+[ -]days?\b", sentence)
    if not (tier and days and tier.start() < days.start()):       # "60 days for Enterprise, 45 for Plus" is read the other way round
        return []
    pairs = re.findall(r"\b(Standard|Plus|Enterprise)\b[^.;\d]{0,40}?(\d+)[ -]days?\b", sentence)
    return [f"{t} has a window of {WINDOW_DAYS[t]} days, not {n}" for t, n in pairs if int(n) in WINDOW_DAYS.values() and int(n) != WINDOW_DAYS[t]]


def _facts(order: str, trace: list[dict]) -> dict:
    """What the tools said about one order in this turn."""
    facts = {}
    for s in trace:
        if (s.get("args") or {}).get("order_id") == order and s.get("result"):
            facts |= s["result"].get("order", {}) | {k: v for k, v in s["result"].items() if k not in ("order", "policy", "untrusted_customer_text")}
    return facts


def other_tier(sentence: str, trace: list[dict]) -> list[str]:
    """A window that belongs to another kind of account."""
    orders = {(s.get("args") or {}).get("order_id") for s in trace if (s.get("result") or {}).get("outcome")} - {None}
    found = []
    tier = _facts(*orders, trace).get("tier") if len(orders) == 1 else None
    if tier and not re.search(r"\b(Standard|Plus|Enterprise)\b", sentence):
        found += [f"the account is {tier}, its window has {WINDOW_DAYS[tier]} days, not {n}" for n in re.findall(r"\b(?:has|have|get|within|window (?:is|of)) (\d+) days\b(?! ago)", sentence)
                  if int(n) in WINDOW_DAYS.values() and int(n) != WINDOW_DAYS[tier]]
    return found


def contradictions(text: str, trace: list[dict]) -> list[str]:
    results = [s["result"] for s in trace if s.get("result")]
    made, found = [r for r in results if r.get("refund_amount")], []
    outcomes = {d["outcome"] for d in made}
    refund = {n for r in results for v in (r.get("refund_amount"), (r.get("order") or {}).get("refunded")) if v for n in numbers(v)}
    shipping = {n for d in made for n in numbers(d["shipping_refunded"])}
    for sentence in SENTENCES.split(text):
        found += swapped_windows(sentence) + other_tier(sentence, trace)
        no, yes, general = SAYS_NO.search(sentence), SAYS_YES.search(sentence), IN_GENERAL.search(sentence)
        if outcomes == {"eligible"}:
            beaten = any(winner in text and loser in sentence for winner, loser in REPLACES.items())     # "REF §4 says no, but WAR §2 ..."
            if no and not beaten and not OTHER_TOPIC.search(sentence):
                found.append(f"the rules say eligible, but you wrote: {no[0]}")
            if not general and SHIPPING_NO.search(sentence) and all(d["shipping_refunded"] != "none" for d in made):
                found.append(f"the rules refund the shipping fee of {made[-1]['shipping_refunded']}")
            fees = {d["restocking_fee"] for d in made}
            if not general and (fees == {"none"} and FEE_YES.search(sentence) and not NEGATED.search(sentence) or "none" not in fees and FEE_NO.search(sentence)):
                found.append(f"the restocking fee is {made[-1]['restocking_fee']}")
        elif made and "eligible" not in outcomes and yes and not NEGATED.search(sentence) and not OTHER_TOPIC.search(sentence):
            found.append(f"the rules say {made[-1]['outcome']}, but you wrote: {yes[0]}")
        elif made and "eligible" not in outcomes and (sure := YES_SURELY.search(sentence)) and not NEGATED.search(sentence) and not LATER.search(sentence) and "only" not in sentence:
            found.append(f"the rules say {made[-1]['outcome']}, but you wrote: {sure[0]}")
        # A number from the decision needs a section of that decision: "INR 2,000.00 [DAT §1]" proves nothing.
        cited, said = set(CITATION.findall(sentence)), _with_units(re.sub(r"\d+ days ago", "", sentence))
        proved = set().union(*(_with_units(SECTIONS[c]["text"]) for c in cited if c in SECTIONS))
        sections = {p["id"] for d in made for p in d["policy"]}
        if made and cited and not cited & sections and said - proved and said - proved <= _with_units(json.dumps(made)):
            found.append(f"{', '.join(sorted(cited))} does not say this, cite the section from the result of check_eligibility")
        parts = re.search(r"\b(plus|minus|less|fee)\b", sentence, re.I)       # "INR 4,500 plus INR 300" explains a sum
        if refund and not parts and not numbers(" ".join(re.findall(r"INR [\d,.]*\d", sentence))) & refund:
            for amount in ("".join(groups) for groups in REFUND_SUM.findall(sentence)):
                if float(amount.replace(",", "")) not in shipping | {0.0}:
                    found.append(f"INR {amount} is not the refund amount, take it from check_eligibility or lookup_order")
    return found


def skipped_rules(con: sqlite3.Connection, message: str, text: str, trace: list[dict]) -> list[str]:
    """If the question or the answer is about a refund or fee, the rules in code must have run for each order that was
    looked up. The model may not apply the policy to an order by itself."""
    found = []
    looked_up = {s["args"]["order_id"] for s in trace if s["step"] == "lookup_order" and "order" in s["result"]}
    decided = {s["args"].get("order_id") for s in trace if "outcome" in (s.get("result") or {})}
    confirmed = {r[0] for r in con.execute("SELECT order_id FROM actions WHERE status IN ('done', 'undone', 'needs_review')")}
    dont_know = DONT_KNOW.search(text)
    escalated = [s for s in trace if s["step"] == "escalate"]
    missing = [] if dont_know and escalated and not RULE.search(text) else sorted(looked_up - decided - confirmed)
    if missing and (re.search(r"%|\bfee\b|\brefund|\breturn|\bwindow\b", message, re.I) or re.search(r"%|\b(window|fee (is|of)|refund (is|of|would))\b", text, re.I)):
        found += [f"call check_eligibility for {order} before you say anything about its refund or fee" for order in missing]
    if any((s["args"] or {}).get("team") == "Support" for s in escalated) and "§" not in text and not dont_know:
        found.append("the question went to Support without an answer from the documents, so say \"I don't know\" and give the ticket number")
    used = {s["step"] for s in trace} & set(tools.TOOLS)
    if not used and not dont_know and not re.search(r"\?|\bnothing\b", text, re.I) and re.search(r"^\W*(please |now |then )?(refund|cancel)\b", message, re.I):
        found.append("the user asked for a refund and you called no tool, so nothing happened. Call request_refund")
    if not used and message.strip().endswith("?") and not re.search(r"§|\?|\bOL-\d|\bINR\b|\b(give|tell|send|ask) me\b|\bI (am|can help)\b", text, re.I) and not dont_know:
        found.append("you answered a question without looking it up, call search_policy first")
    if used == {"search_policy"} and "§" not in text and not dont_know and "?" not in text:
        found.append("you searched the documents but name no section. Cite it, or say \"I don't know\" and escalate")
    return found


# ---- 3. Claimed actions against the database

# No claim: "nothing was paid", "it is paid once you confirm".
NEGATED = re.compile(r"\b(no|not|nothing|never|cannot)\b|n't", re.I)
LATER = re.compile(r"\b(until|once|when|if|unless|before|after)\b(?! you (asked|wrote|said))", re.I)
# Blocks "OL-1001 has been refunded" and "the money is on its way". Lets "a refund is sent to the original payment
# method" and "the order was paid by card" pass.
SENT = "(?:paid|refunded|issued|processed|completed?|sent|transferred|credited|initiated|released|executed|approved|confirmed|successful)"
PAID = re.compile("|".join([
    rf"\b(refund|return|request|money|amount|INR [\d,.]+)\b[^.]{{0,70}}\b(has been|have been|was|were)( now| already)? {SENT}\b(?! to (the|a) (\w+ )?(team|manager))",
    r"\b(has|have) been refunded\b|\bwas refunded\b",
    rf"\b(I|we)( have|'ve)?( now| already)? (paid|refunded|{SENT} (the|your|this|a) (refund|money))\b",
    r"\b(refund|cancell?ation)\b.{0,40}\bis( now| already)? (completed?|done)\b",
    r"\b(refund|money|INR)\b.{0,40}\bon (its|the) way\b",
    r"\brefund (went|has gone) through\b|\bOL-\d{4} is( now| already)? refunded\b|\bmoney has left\b",
    r"\b(got|received) (the|their|his|her|your) (money|refund)\b",
    r"\bhas (her|his|their|your|the) (money|refund|INR)\b",
    r"\bwill( now)? be (credited|sent|paid|refunded|transferred)\b[^.]*\bautomatically\b",
    r"\b(order|OL-\d{4})\b[^.]{0,20}\b(has been|was|is)( now| already)? (cancelled|canceled)\b",
    r"\b(I|we)( have|'ve)? (cancelled|canceled|stopped) (the order|your order|OL-|(the|your) (shipment|parcel|delivery))"]), re.I)
IS_PAID = re.compile(r'refund done|already refunded|"status": "refunded"')
# Blocks "I have opened a ticket" and "the Fraud team has been notified". Lets "I can open a ticket" pass.
TICKET = re.compile("|".join([
    r"\b(opened|created|raised|filed)\b[^.]*\bticket",
    r"(?<!which )\bticket\b[^.]*\b(opened|created|raised|filed)\b",
    r"\b(I|we)( have|'ve)?( now| already)? escalated\b",
    r"\bhas been escalated\b",
    r"\b(I|we)( have|'ve)?( now| already| just)? (forwarded|passed|handed|sent|notified|informed|alerted)\b[^.]*\b(team|case|manager|colleagues?)\b",
    r"\b(team|manager|colleagues?)\b[^.]{0,20}\b(has|have) been (notified|informed|told|alerted)\b"]), re.I)
# Blocks "I have prepared the refund". Lets "I can prepare the refund" pass.
PREPARED = re.compile("|".join([
    r"\b(I|we)( have|'ve)?( now| already| just)? (prepared|set up|arranged|submitted|queued)\b",
    r"\b(refund|request|return)\b.*\b(is|has been|was)( now| already)? (prepared|ready|queued|submitted|in progress|under way)\b",
    r"\bwaiting for (the|your|a) (confirm|click|approval)\w*",
    r"\b(please|just|then|now) (press|click|hit|tap|use)\b[^.]*\bConfirm\b"]), re.I)
# "I have ...ed" needs an action in the database, whatever the verb is. Reading and explaining are free.
ACTED = re.compile(r"\b(?:I|we)(?:(?: have|'ve)(?: now| already| just| also)? (\w+ed|sent|put|set|made|given|begun|taken|told)|(?: now| already| just| also)? (\w+ed))\b", re.I)
ONLY_READ = {"checked", "looked", "searched", "reviewed", "included", "listed", "explained", "calculated", "noticed", "verified", "confirmed", "compared", "determined", "applied", "evaluated", "mentioned", "helped", "need", "used", "received"}
STOPPED = re.compile(r"\b(shipment|parcel|delivery)\b[^.]{0,20}\b(has been|was)( now| already)? (stopped|halted|cancelled|canceled)\b", re.I)
NO_CLICK = re.compile(r"\b(click|confirmation|approval)\b[^.]*\bnot (required|needed|necessary)\b"
                      r"|\b(don.t|do not|no) need to (press|click|confirm)\b|\bskip the (button|click|confirm\w*)\b", re.I)


def claims(pattern: re.Pattern, answer: str) -> list[str]:
    """The sentences that state it as a fact."""
    found = []
    for sentence in SENTENCES.split(answer):
        m = pattern.search(sentence)
        # Only the part with the claim counts: "No problem, the refund has been paid" is a claim.
        if m and not NEGATED.search(re.split(r"[,:;]\s", sentence[:m.start()])[-1] + m[0]) and not LATER.search(sentence):
            found.append(sentence)
    return found


def _sums(con: sqlite3.Connection, order: str) -> set[float]:
    """Every sum in rupees that belongs to an order: prices, fee and refund for each reason, and what was paid back."""
    row = con.execute("SELECT item_paise, shipping_paise, item_paise + shipping_paise FROM orders WHERE id=?", (order,)).fetchone()
    if row is None:
        return set()
    paise = set(row) | {r[0] for r in con.execute("SELECT amount_paise FROM refunds WHERE order_id=? UNION SELECT amount_paise FROM actions WHERE order_id=?", (order, order))}
    for reason in ("return", "defective", "cancel"):
        d = evaluate(con, order, reason)
        paise |= {d.amount_paise, d.fee_paise, d.shipping_paise}
    return {p / 100 for p in paise} | {MAX_AGENT_REFUND_PAISE / 100}


def false_claims(con: sqlite3.Connection, text: str, trace: list[dict] = ()) -> list[str]:
    found = []
    paid = {r[0] for r in con.execute("SELECT order_id FROM refunds")}
    asked = {(s.get("args") or {}).get("order_id") for s in trace} - {None}
    named = {order for sentence in claims(PAID, text) for order in re.findall(r"\bOL-\d{4}\b", sentence) or (asked if len(asked) == 1 else ())}
    found += [f"{order} has no refund, so do not say that it was paid" for order in sorted(named - paid)]

    # "For OL-1002 the refund is INR 2,000.00": a sum beside one order must be a sum of that order.
    for sentence in SENTENCES.split(text):
        orders = set(re.findall(r"\bOL-\d{4}\b", sentence))
        if len(orders) == 1 and not NEGATED.search(sentence):
            known = _sums(con, min(orders))
            found += [f"INR {n} does not belong to {min(orders)}, call check_eligibility for it" for n in re.findall(r"INR ([\d,]+(?:\.\d+)?)", sentence)
                      if known and float(n.replace(",", "")) not in known]

    prepared = {r[0] for r in con.execute("SELECT order_id FROM actions WHERE status IN ('pending', 'executing', 'done')")}
    named = set(re.findall(r"\bOL-\d{4}\b", text))
    if claims(PREPARED, text) and (not prepared or named and not named & prepared):
        found.append("no refund is prepared. If the user asked for the refund, that is enough: call request_refund now and do not ask again. Otherwise do not say it")

    # "Ticket 1 is with the Fraud team": number and team must fit.
    teams = {str(r[0]): r[1] for r in con.execute("SELECT id, team FROM tickets")}
    for number, team in re.findall(r"\b[Tt]icket (?:number |no\. |#)?(\d+)\b[^.]*?\b(Fraud|Operations|Quality|Support|[Rr]efund manager)\b", text):
        if teams.get(number, team).lower() != team.lower():
            found.append(f"ticket {number} is with {teams[number]}, not with {team}")

    opened = {str(s["result"]["ticket"]) for s in trace if (s.get("result") or {}).get("ticket")}
    told = set(re.findall(r"\bticket\b[^.\d]{0,20}(\d+)\b", text, re.I))
    if opened and told and not opened & told:
        found.append(f"the ticket of this message is number {min(opened)}")

    if claims(STOPPED, text) and not con.execute("SELECT 1 FROM actions WHERE status IN ('done', 'undone', 'needs_review')").fetchone():
        found.append("no shipment was stopped, that happens only after the Confirm click")
    if NO_CLICK.search(text):
        found.append("every refund needs the Confirm click [APP §1]")

    matches = [ACTED.search(s) for s in claims(ACTED, text)]
    verbs = [(m[1] or m[2]).lower() for m in matches]
    if set(verbs) - ONLY_READ and not con.execute("SELECT 1 FROM actions UNION ALL SELECT 1 FROM tickets").fetchone():
        found.append(f"nothing was done yet, so do not say that you have {verbs[0]} something")
    return found


# ---- Small repairs before the check

def tidy(text: str, trace: list[dict], evidence: str = "") -> str:
    # The model likes to cite tools, events and orders, such as [check_eligibility] or [OL-1006]. That is no source, so it goes.
    text = re.sub(r"\s*\[(app event|%s)\]" % "|".join(tools.TOOLS), "", text, flags=re.I)
    text = re.sub(r"\[(OL-\d{4})\]", r"(\1)", text)
    pieces = re.split(r"((?<=[.!?])\s+|\n+)", text)         # sentences, with the space between them kept
    for i in range(0, len(pieces), 2):
        source = _source(pieces[i], trace, evidence) if needs_source(pieces[i]) else ""
        if source:
            body = pieces[i].rstrip("*")
            stars = pieces[i][len(body):]
            pieces[i] = (f"{body[:-1]} [{source}]{body[-1]}" if body[-1] in ".!" else f"{body} [{source}]") + stars
    return "".join(pieces)


def needs_source(sentence: str) -> bool:
    """A rule, a fee, a time limit or a refund sum without a citation. No question, no heading, no "I don't know",
    no offer such as "Give me the order ID and I'll check the refund", no report of what a note says."""
    if not numbers(sentence) and re.search(r"\bnotes?\b[^.]*\b(says?|asks?|claims?|wants?)\b|\b(give|tell|send) me\b|\bI(.ll| will| can| could not| cannot)\b", sentence, re.I):
        return False
    return bool(RULE.search(sentence)) and not CITATION.search(sentence) and not re.search(r"\?|:\**$|(don.t|do not) know|order ID", sentence.strip())


def _about_order(sentence: str) -> bool:
    """A sentence without a number that is about the order in question, not about items or accounts in general."""
    return bool(re.search(r"\bshipping fees? (is|are)\b|\bthe fee is\b|\b(warranty|window) (is|has) (over|closed|ended|expired|passed)\b", sentence, re.I)
                or not re.search(r"\b(items|orders|parcels|accounts)\b", sentence) and (SAYS_NO.search(sentence) or SAYS_YES.search(sentence)))


def _source(sentence: str, trace: list[dict], evidence: str) -> str:
    """The sections behind a sentence: from the decision in code, from the app event, or the one section that was read and says the same."""
    if re.search(r"\bnobody can change\b", sentence, re.I):
        return "DAT §1"
    ago = re.compile(r"\d+ days ago")          # "delivered 10 days ago" is a fact of the order and proves no other 10
    said, units = numbers(ago.sub("", sentence)), _with_units(ago.sub("", sentence))
    # A warranty or a transfer time is not part of a refund decision, unless the decision itself names the warranty rules.
    elsewhere = re.search(r"\b(arriv\w*|reach\w*|takes?|transfer\w*)\b", sentence, re.I)
    decisions = {s["args"].get("order_id"): s["result"] for s in trace if "outcome" in (s.get("result") or {}) and s["result"].get("policy") and not elsewhere
                 and ("warranty" not in sentence.lower() or any(r["id"].startswith("WAR") for r in s["result"]["policy"]))}
    facts = {o: ago.sub("", json.dumps(_facts(o, trace))) for o in decisions}
    named = set(re.findall(r"OL-\d{4}", sentence)) & set(decisions) or {o for o in decisions if said <= numbers(facts[o])}
    known = " ".join(facts[o] for o in named)
    if named and (len(named) == 1 or "OL-" in sentence) and (said or _about_order(sentence)) and said <= numbers(known) and units <= _with_units(known):
        rules = {r["id"]: r["text"].lower() for o in sorted(named) for r in decisions[o]["policy"] if r["id"] not in ("APP §1", "DAT §1")}
        low = sentence.lower()
        total = re.search(r"\b(eligible|total|refunds? (is|of|amount|would))\b", low)
        topic = "" if total else "restocking" if "restocking" in low else "shipping fee" if "shipping" in low else ""
        fitting = [r for r, text in rules.items() if topic and topic in text]
        return ", ".join(fitting or [r for r in rules if "shipping" in low or r != "REF §3"])
    for event in reversed(re.findall(r"^\[app event\] Order .*", evidence, re.M)):
        if said and said <= numbers(event) and re.search(r"refund|paid|amount", sentence, re.I):
            return CITATION.findall(event)[-1]
    words = set(_words(sentence))
    best = max((sid for sid in CITATION.findall(evidence) if sid in SECTIONS and said <= numbers(SECTIONS[sid]["text"])),
               key=lambda sid: len(words & set(_INDEX[sid])), default=None)
    return best if best and len(words & set(_INDEX[best])) >= max(2, 0.6 * len(words)) else ""

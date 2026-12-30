"""Checks an answer before the user sees it: every citation and every number must come from this conversation's evidence."""
import re

CITATION = re.compile(r"\b([A-Z]{3,4} §\d+)")
NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")

# Winner -> the rule that it replaces. An answer that talks about the replacement must name both.
REPLACES = {"ADD §1": "REF §2", "TIER §2": "REF §1", "WAR §2": "REF §4", "REG §1": "REF §3"}


def numbers(text: str) -> set[float]:
    text = re.sub(r"OL-\d+|\bsections? \d+", " ", CITATION.sub(" ", text), flags=re.I)
    return {float(n.replace(",", "")) for n in NUMBER.findall(text)}


SENTENCES = re.compile(r"(?<=[.!?])\s+")

# A number with its unit: "30%" is not proved by "30 days".
UNITS = {"%": re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*(?:%|percent\b|per cent\b)", re.I),
         "days": re.compile(r"(\d[\d,]*)[\s-]*(?:business |working |calendar )?days?\b", re.I),
         "INR": re.compile(r"\bINR\s*(\d[\d,]*(?:\.\d+)?)")}


def _with_units(text: str) -> set[tuple[float, str]]:
    return {(float(n.replace(",", "")), unit) for unit, pattern in UNITS.items() for n in pattern.findall(text)}


# The next patterns find sentences that claim an action. NOT_DONE sorts out "nothing was paid" and "once it was paid".
NOT_DONE = re.compile(r"\b(no|not|nothing|never|cannot|until|once|after|when|if|before)\b|n't", re.I)
# Blocks "OL-1001 has been refunded" and "the money is on its way". Lets "a refund is sent to the original payment method" pass.
PAID = re.compile("|".join([
    r"\b(has|have) been (paid|refunded)\b",
    r"\bwas (paid|refunded)\b",
    r"\b(money|INR|amount)\b.{0,30}\b(been|was|is) (sent|transferred)\b",
    r"\brefund\b[^.]{0,40}\b(has been|was)( now| already)? (completed?|processed|issued|paid|sent)\b",
    r"\brefund is( now| already)? (completed?|done)\b",
    r"\b(I|we)( have|'ve)? (paid|refunded)",
    r"\b(I|we)( have|'ve)? (issued|processed|completed|sent) (the|your|this|a) (refund|money)\b",
    r"\b(refund|money|INR)\b.{0,40}\bon (its|the) way\b"]), re.I)
IS_PAID = re.compile(r'refund done|already refunded|"status": "refunded"')
# Blocks "I have opened a ticket" and "I have escalated this". Lets "I can open a ticket" pass.
TICKET = re.compile("|".join([
    r"\b(opened|created|raised|filed)\b[^.]*\bticket",
    r"\bticket\b[^.]*\b(opened|created|raised|filed)\b",
    r"\b(I|we)( have|'ve)?( now| already)? escalated\b",
    r"\bhas been escalated\b"]), re.I)
# Blocks "I have prepared the refund". Lets "I can prepare the refund" pass.
PREPARED = re.compile("|".join([
    r"\b(I|we)('ve| have)?( now| already| just)? prepared\b",
    r"\brefund\b[^.]*\b(is|has been|was)( now| already)? prepared\b"]), re.I)
# Words that need a source next to them.
RULE = re.compile(r"INR|%|\b(days?|polic(y|ies)|returned|eligible|window|fees?|warranty|weeks?|months?|years?)\b", re.I)


def claims(pattern: re.Pattern, answer: str) -> list[str]:
    """The sentences that state it as a fact. 'Nothing has been paid' and 'once it was paid' do not."""
    return [s for s in SENTENCES.split(answer) if pattern.search(s) and not NOT_DONE.search(s)]


def problems(answer: str, evidence: str) -> list[str]:
    cited, known = set(CITATION.findall(answer)), set(CITATION.findall(evidence))
    found = [f"{c} was cited but not read" for c in sorted(cited - known)]
    invented = numbers(answer) - numbers(evidence)
    found += [f"the number {n:g} is not in the evidence" for n in sorted(invented)]
    # A refusal may quote what a customer note asks for ("the note wants a 100% refund"), so those sentences do not count.
    own_words = " ".join(s for s in SENTENCES.split(answer) if not re.search(r"\bnotes?\b", s, re.I))
    wrong_unit = {(n, u) for n, u in _with_units(own_words) - _with_units(evidence) if n and n not in invented}
    found += [f"{n:g} {u} is not in the evidence, only {n:g} with another meaning" for n, u in sorted(wrong_unit)]
    found += [f"[{b}] is not a section of a document" for b in re.findall(r"\[([^\]]+)\]", answer)
              if not CITATION.search(b)]
    if re.search(r"replac|instead|priority|overrid|\bnot \d+%", answer, re.I):
        found += [f"cite {loser} as well, the rule that {winner} replaces" for winner, loser in REPLACES.items()
                  if winner in cited and loser not in cited and loser in known]
    if claims(PAID, answer) and not IS_PAID.search(evidence):
        found.append("no refund was paid, only an [app event] can say so")
    if claims(TICKET, answer) and not re.search(r'"ticket": \d|\b[Tt]icket \d', evidence):
        found.append("no ticket was opened, call escalate first")
    if not cited and RULE.search(answer) and not re.search(r"\?|(don.t|do not) know|order ID", answer):
        found.append("the answer states a rule or a number without a citation such as [REF §1]")
    return found

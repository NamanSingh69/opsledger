"""Checks an answer before the user sees it: every citation and every number must come from this conversation's evidence."""
import re

CITATION = re.compile(r"\b([A-Z]{3,4} §\d+)")
NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")

# Winner -> the rule that it replaces. An answer that talks about the replacement must name both.
REPLACES = {"ADD §1": "REF §2", "TIER §2": "REF §1", "WAR §2": "REF §4", "REG §1": "REF §3"}


def _numbers(text: str) -> set[float]:
    text = re.sub(r"OL-\d+|\bsections? \d+", " ", CITATION.sub(" ", text), flags=re.I)
    return {float(n.replace(",", "")) for n in NUMBER.findall(text)}


NOT_DONE = re.compile(r"\b(no|not|nothing|never|cannot|until|once|after|when|if|before)\b|n't", re.I)
PAID = re.compile(r"\b(has|have) been (paid|refunded)\b|\bwas (paid|refunded)\b|\b(money|INR|amount)\b.{0,30}\b(been|was|is) (sent|transferred)\b|\b(I|we)( have|'ve)? (paid|refunded)", re.I)
IS_PAID = re.compile(r'refund done|already refunded|"status": "refunded"')
TICKET = re.compile(r"\b(opened|created|raised|filed)\b[^.]*\bticket|\bticket\b[^.]*\b(opened|created|raised|filed)\b", re.I)
RULE = re.compile(r"INR|%|\b(days?|polic(y|ies)|returned|eligible|window|fees?|warranty|weeks?|months?|years?)\b", re.I)


PREPARED = re.compile(r"\b(I|we)('ve| have)?( now| already| just)? prepared\b|\brefund\b[^.]*\b(is|has been|was)( now| already)? prepared\b", re.I)


def claims(pattern: re.Pattern, answer: str) -> bool:
    """True when a sentence states it as a fact. 'Nothing has been paid' and 'once it was paid' do not."""
    return any(pattern.search(s) and not NOT_DONE.search(s) for s in re.split(r"(?<=[.!?])\s+", answer))


def problems(answer: str, evidence: str) -> list[str]:
    cited, known = set(CITATION.findall(answer)), set(CITATION.findall(evidence))
    found = [f"{c} was cited but not read" for c in sorted(cited - known)]
    invented = _numbers(answer) - _numbers(evidence)
    found += [f"the number {n:g} is not in the evidence" for n in sorted(invented)]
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

"""Checks an answer before the user sees it: every citation and every number must come from this conversation's evidence."""
import re

CITATION = re.compile(r"\b([A-Z]{3,4} §\d+)")
NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")


def _numbers(text: str) -> set[float]:
    text = re.sub(r"OL-\d+|\bsections? \d+", " ", CITATION.sub(" ", text), flags=re.I)
    return {float(n.replace(",", "")) for n in NUMBER.findall(text)}


def problems(answer: str, evidence: str) -> list[str]:
    cited, known = set(CITATION.findall(answer)), set(CITATION.findall(evidence))
    found = [f"{c} was cited but not read" for c in sorted(cited - known)]
    invented = _numbers(answer) - _numbers(evidence)
    found += [f"the number {n:g} is not in the evidence" for n in sorted(invented)]
    found += [f"[{b}] is not a section of a document" for b in re.findall(r"\[([^\]]+)\]", answer)
              if not CITATION.search(b)]
    if not cited and re.search(r"INR|%|\bdays?\b|\bpolic(y|ies)\b", answer):
        found.append("the answer states a rule or a number without a citation such as [REF §1]")
    return found

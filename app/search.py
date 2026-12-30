"""Keyword search (BM25) over the policy sections. Section ids such as 'REF §2' are the citations."""
import math
import re
from pathlib import Path

K1, B = 1.5, 0.75
STOP = set("a an the is are was be of to in on for and or it its i my me you your we our do does can what when how "
           "which who if not no with at by this that from there will would should get have has too many much something another happens".split())

# Everyday words of customers -> the words of the policies. Short on purpose: BM25 only finds words that are there.
SAME = {"often": "repeated", "friend": "person", "someone": "person", "send": "return", "broken": "defect", "faulty": "defect", "damaged": "defect",
        "germany": "eu", "france": "eu", "spain": "eu", "italy": "eu", "money": "refund", "long": "days"}


def _words(text: str) -> list[str]:
    words = [SAME.get(w, w) for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in STOP]
    # "confirms", "confirmed" and "confirmation" become the same word.
    return [re.sub(r"(ations?|ing|ed|es|s|e)$", "", w) if len(w) > 4 else w for w in words]


def _load() -> dict[str, dict]:
    sections = {}
    for path in sorted((Path(__file__).parent / "policies").glob("*.md")):
        head, *parts = re.split(r"^## ", path.read_text(encoding="utf-8"), flags=re.M)
        title = head.splitlines()[0].lstrip("# ")
        for part in parts:
            heading, body = part.split("\n", 1)
            number, name = heading.split(" ", 1)
            sections[f"{path.stem} §{number}"] = {"document": title, "section": name, "text": body.strip()}
    return sections


SECTIONS = _load()
_INDEX = {sid: _words(f"{s['document']} {s['section']} {s['section']} {s['text']}") for sid, s in SECTIONS.items()}
_AVERAGE = sum(map(len, _INDEX.values())) / len(_INDEX)


def search(query: str, limit: int = 4) -> list[dict]:
    terms = set(_words(query))
    hits = []
    for sid, words in _INDEX.items():
        score = 0.0
        for term in terms:
            count = words.count(term)
            if count:
                having = sum(term in other for other in _INDEX.values())
                rarity = math.log(1 + (len(_INDEX) - having + 0.5) / (having + 0.5))
                score += rarity * count * (K1 + 1) / (count + K1 * (1 - B + B * len(words) / _AVERAGE))
        if score > 0:
            hits.append({"id": sid, "score": round(score, 2), **SECTIONS[sid]})
    return sorted(hits, key=lambda h: -h["score"])[:limit]


def cite(ids: list[str]) -> list[dict]:
    return [{"id": sid, **SECTIONS[sid]} for sid in ids]

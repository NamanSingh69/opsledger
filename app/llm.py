"""The calls to the Gemini API, and the switch to another model. The key comes from the environment and is only sent in a header."""
import logging
import os
import threading
import time
from dataclasses import dataclass

import httpx
from dotenv import load_dotenv

load_dotenv()       # reads a local .env file if there is one


@dataclass(frozen=True)
class Model:
    name: str
    per_minute: int     # our own limits, a little below the free plan's
    per_day: int


# A fixed list, best first. New model names do not show which model is better, so nothing is ranked by name.
# Free limits read on 30 December 2026 on aistudio.google.com/rate-limit. Each model has its own quota there.
MODELS = [
    Model("gemini-3.5-flash-lite", 14, 450),    # passed 15 of 15 eval cases; 15 requests a minute, 500 a day
    Model("gemini-3.1-flash-lite", 14, 450),    # the only other Gemini with 500 a day; 13 of 15; takes over a started tool history
]
# Left out: Gemini Helium, Hydrogen, 3.8, 3.6 and 3 Flash allow 20 free requests a day, about 7 answers.
# Gemini Carbon and Neon have no free plan. Gemma 4 has 14,400 a day, but answered only 1 of 9 test requests, the others
# with "high demand" after up to 56 seconds.
if os.environ.get("OPSLEDGER_MODELS"):
    MODELS = [Model(name.strip(), 14, 450) for name in os.environ["OPSLEDGER_MODELS"].split(",")]

URL = "https://generativelanguage.googleapis.com/v1beta/models/{}:generateContent"
ROUNDS = 3              # times through the list when all models are busy
CALL_SECONDS = 20       # for one request
TOTAL_SECONDS = 30      # for one answer, over all models

log = logging.getLogger("opsledger")
lock = threading.Lock()
used: dict[str, list[float]] = {}           # model -> times of our requests
skip_until: dict[str, float] = {}           # model -> time when it may be asked again


class ModelUnavailable(Exception):
    pass


def forget() -> None:
    used.clear()
    skip_until.clear()


def generate(body: dict) -> dict:
    """Ask the first model that can answer. The body has the whole conversation with all tool results, so another model
    can go on in the middle of a turn. This function never runs a tool, so a switch cannot repeat one."""
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        raise ModelUnavailable("no key is set")
    not_used, end = [], time.monotonic() + TOTAL_SECONDS
    for attempt in range(ROUNDS):
        for model in MODELS:
            left = end - time.monotonic()
            if left < 1:
                raise ModelUnavailable("; ".join(not_used + ["no time left"]))
            problem = _reserve(model)
            if not problem:
                answer, problem = _ask(model, body, key, min(CALL_SECONDS, left))
                if answer:
                    return answer | {"usedModel": model.name, "notUsed": not_used}
            if f"{model.name}: {problem}" not in not_used:
                not_used.append(f"{model.name}: {problem}")
        wait = max(attempt + 1, _free_in())
        if attempt == ROUNDS - 1 or wait > end - time.monotonic():
            break
        time.sleep(wait)
    raise ModelUnavailable("; ".join(not_used))


def _reserve(model: Model) -> str:
    """Count the request, or say why this model must not be asked now."""
    with lock:
        now = time.time()
        if skip_until.get(model.name, 0) > now:
            return "skipped, its quota was used up or it does not exist"
        times = used[model.name] = [t for t in used.get(model.name, []) if t > now - 86400]
        if len(times) >= model.per_day or sum(t > now - 60 for t in times) >= model.per_minute:
            return "our own limit is reached"
        times.append(now)
    return ""


def _free_in() -> float:
    """Seconds until a model has room again under our limit for a minute. 0 when no model waits only for that."""
    with lock:
        now = time.time()
        waits = [used[m.name][-m.per_minute] + 60 - now for m in MODELS
                 if skip_until.get(m.name, 0) <= now and len(used.get(m.name, [])) < m.per_day
                 and sum(t > now - 60 for t in used.get(m.name, [])) >= m.per_minute]
    return max(0, min(waits, default=0)) + (0.1 if waits else 0)


def _ask(model: Model, body: dict, key: str, seconds: float) -> tuple[dict | None, str]:
    """The answer, or the reason to go on with the next model. A wrong key or request raises: no other model would help."""
    try:
        r = httpx.post(URL.format(model.name), json=body, headers={"x-goog-api-key": key}, timeout=seconds)
    except httpx.HTTPError as error:
        return None, type(error).__name__
    if r.status_code == 200:
        return r.json(), ""
    if r.status_code == 429:        # quota: ask again in an hour when the day is used up, else in a minute
        skip_until[model.name] = time.time() + (3600 if "PerDay" in r.text else 60)
    elif r.status_code == 404:
        skip_until[model.name] = time.time() + 3600
    elif r.status_code < 500:
        reason = "the key is not valid" if "API_KEY_INVALID" in r.text or r.status_code in (401, 403) else "the request is not valid"
        log.error("Gemini refused the call to %s: HTTP %s, %s", model.name, r.status_code, reason)
        raise ModelUnavailable(f"HTTP {r.status_code}, {reason}")
    return None, f"HTTP {r.status_code}"

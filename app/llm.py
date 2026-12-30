"""One call to the Gemini API. The key is read from the environment and is only sent in a header."""
import os
import time

import httpx
from dotenv import load_dotenv

load_dotenv()       # reads a local .env file if there is one

MODEL = os.environ.get("OPSLEDGER_MODEL", "gemini-3.5-flash-lite")
URL = "https://generativelanguage.googleapis.com/v1beta/models/{}:generateContent"


class ModelUnavailable(Exception):
    pass


def generate(body: dict) -> dict:
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        raise ModelUnavailable("no key is set")
    for attempt in range(3):
        try:
            answer = httpx.post(URL.format(MODEL), json=body, headers={"x-goog-api-key": key}, timeout=30)
        except httpx.HTTPError as error:
            reason = type(error).__name__
        else:
            if answer.status_code == 200:
                return answer.json()
            reason = f"HTTP {answer.status_code}"
            if answer.status_code not in (429, 500, 502, 503, 504):
                break
        if attempt < 2:
            time.sleep(2 ** attempt)
    raise ModelUnavailable(reason)

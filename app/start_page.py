"""What a new visitor sees first, saved as a file: python -m app.start_page

The page is served from a place that never sleeps, the server behind it may need a minute to start.
Until it answers, the page shows this file. A test compares it with the real start data."""
import json
from contextlib import closing
from pathlib import Path

from app import db
from app.search import SECTIONS

FILE = Path(__file__).parent / "static" / "start.json"


def text() -> str:
    from app.main import overview
    with closing(db.connect(":memory:")) as con:
        db.seed(con)
        return json.dumps({"policies": SECTIONS, "state": overview(con)}, ensure_ascii=False, indent=1) + "\n"


if __name__ == "__main__":
    FILE.write_text(text(), encoding="utf-8", newline="\n")

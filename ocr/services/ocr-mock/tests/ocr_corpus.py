"""Read-only corpus helpers; the mock test environment needs only the stdlib."""

import json
import unicodedata
from pathlib import Path

FIXTURES = Path(__file__).resolve().parent / "fixtures"
CORPUS = json.loads((FIXTURES / "manifest.json").read_text(encoding="utf-8"))[
    "fixtures"
]


def content(entry):
    path = (FIXTURES / entry["file"]).resolve()
    if path.parent != FIXTURES.resolve():
        raise ValueError("Fixture must remain inside the test corpus")
    return path.read_bytes()


def normalize(text, *, accents=True):
    """Explicit Unicode/case/whitespace normalization; accents checked separately."""
    text = unicodedata.normalize("NFC", text).casefold()
    if not accents:
        text = "".join(
            char
            for char in unicodedata.normalize("NFD", text)
            if not unicodedata.combining(char)
        )
    return " ".join(text.split())

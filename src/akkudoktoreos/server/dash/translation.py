"""Request-local translations for the setup assistant.

The initial German catalogue incorporates work by Wiesel1885 in EOS pull request
1658. English source strings are the message identifiers; missing translations
fall back to English so another language can be added incrementally.
"""

import json
from contextvars import ContextVar
from pathlib import Path

LANGUAGE: ContextVar[str] = ContextVar("wizard_language", default="en")
CATALOGUES: dict[str, dict[str, str]] = {
    "de": json.loads(
        (Path(__file__).parent / "translations" / "german.json").read_text(encoding="utf-8")
    ),
}
LANGUAGES = {"en": "English", "de": "Deutsch"}


def translate(text: str, **values: object) -> str:
    """Translate display text for the current request, retaining an English fallback."""
    result = CATALOGUES.get(LANGUAGE.get(), {}).get(text, text)
    return result.format(**values) if values else result

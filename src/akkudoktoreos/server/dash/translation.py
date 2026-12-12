"""Request-local dashboard translations, independent of EOS configuration and data."""

import json
from contextvars import ContextVar
from pathlib import Path

from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

LANGUAGE: ContextVar[str] = ContextVar("eosdash_language", default="en")
SUPPORTED_LANGUAGES = ("en", "de")
COOKIE_NAME = "eosdash_language"
GERMAN: dict[str, str] = json.loads(
    Path(__file__).with_name("german.json").read_text(encoding="utf-8")
)


def translate(text: str, **values: object) -> str:
    """Translate explicitly marked display text; preserve unknown text as English.

    Args:
        text: English catalogue key, optionally containing named format placeholders.
        values: Values inserted after translation, never translated themselves.

    Returns:
        Localized text, or the English source when no translation is available.
    """
    result = GERMAN.get(text, text) if LANGUAGE.get() == "de" else text
    return result.format(**values) if values else result


def preferred_language(cookie: str | None, accept_language: str) -> str:
    """Choose an explicit supported preference, then a browser language, then English.

    Args:
        cookie: Previously selected dashboard language.
        accept_language: HTTP Accept-Language header with optional quality weights.

    Returns:
        A supported two-letter language code.
    """
    if cookie in SUPPORTED_LANGUAGES:
        return str(cookie)
    choices: list[tuple[float, str]] = []
    for item in accept_language.split(","):
        parts = item.strip().lower().split(";")
        language = parts[0].split("-")[0]
        weight = 1.0
        for parameter in parts[1:]:
            if parameter.strip().startswith("q="):
                try:
                    weight = float(parameter.strip()[2:])
                except ValueError:
                    weight = 0.0
        if language in SUPPORTED_LANGUAGES and 0 < weight <= 1:
            choices.append((weight, language))
    return max(choices, key=lambda item: item[0])[1] if choices else "en"


class LanguageMiddleware:
    """Keep language isolated per request, including HTMX fragments and worker threads."""

    def __init__(self, app: ASGIApp) -> None:
        """Wrap an ASGI application without changing its response body."""
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Resolve language for an HTTP request and reset it even when rendering fails."""
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        language = preferred_language(
            request.cookies.get(COOKIE_NAME), request.headers.get("accept-language", "")
        )
        token = LANGUAGE.set(language)

        async def send_localized(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                headers.append((b"content-language", language.encode("ascii")))
                headers.append((b"vary", b"Accept-Language, Cookie"))
                message = {**message, "headers": headers}
            await send(message)

        try:
            await self.app(scope, receive, send_localized)
        finally:
            LANGUAGE.reset(token)

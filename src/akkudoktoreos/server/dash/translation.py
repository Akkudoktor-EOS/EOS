"""Request-local translations for EOSdash."""

import json
import re
from contextvars import ContextVar
from pathlib import Path
from string import Formatter

from babel import Locale, UnknownLocaleError
from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

COOKIE_NAME = "eosdash_language"

LANGUAGE: ContextVar[str] = ContextVar("wizard_language", default="en")


def unique_messages(pairs: list[tuple[str, str]]) -> dict[str, str]:
    """Build a catalogue and reject repeated message keys."""
    messages: dict[str, str] = {}
    for key, value in pairs:
        if key in messages:
            raise ValueError(f"Duplicate translation key: {key!r}")
        messages[key] = value
    return messages


def load_catalogues(directory: Path) -> tuple[dict[str, dict[str, str]], dict[str, str]]:
    """Load message catalogues and language names from the packaged JSON files.

    Args:
        directory: Directory containing files named by language code.

    Returns:
        Message catalogues and the names shown in the language selector.
    """
    catalogues: dict[str, dict[str, str]] = {}
    languages = {"en": "English"}
    for path in sorted(directory.glob("*.json")):
        code = path.stem
        if code == "en" or not re.fullmatch(r"[a-z]{2,3}", code):
            continue
        try:
            locale = Locale.parse(code)
        except UnknownLocaleError:
            continue
        catalogues[code] = json.loads(
            path.read_text(encoding="utf-8"), object_pairs_hook=unique_messages
        )
        languages[code] = locale.get_display_name() or code
    return catalogues, languages


CATALOGUES, LANGUAGES = load_catalogues(Path(__file__).with_name("translations"))


def translate(text: str, **values: object) -> str:
    """Translate display text for the current request, retaining an English fallback."""
    result = CATALOGUES.get(LANGUAGE.get(), {}).get(text, text)
    return result.format(**values) if values else result


def preferred_language(cookie: str | None, accept_language: str) -> str:
    """Choose an explicit supported preference, then a browser language, then English.

    Args:
        cookie: Previously selected dashboard language.
        accept_language: HTTP Accept-Language header with optional quality weights.

    Returns:
        A supported language code.
    """
    if cookie in LANGUAGES:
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
        if language in LANGUAGES and 0 < weight <= 1:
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
                # A file that browsers keep is the same in every language. With this Vary header,
                # they would load it again after each change of a cookie.
                if not any(
                    name.lower() == b"cache-control" and b"immutable" in value
                    for name, value in headers
                ):
                    headers.append((b"content-language", language.encode("ascii")))
                    headers.append((b"vary", b"Accept-Language, Cookie"))
                message = {**message, "headers": headers}
            await send(message)

        try:
            await self.app(scope, receive, send_localized)
        finally:
            LANGUAGE.reset(token)


# Readiness is an existing API that returns formatted messages. Keep its response
# unchanged and match the known dynamic messages only at the dashboard boundary.
_PV_PLANE_MESSAGE = "Plane {index} of pvforecast.planes has no {fields}."
_READINESS_TEMPLATES = (
    "Latitude and longitude are still the default values ({latitude}, {longitude}). "
    "Set the location of your home.",
    "prediction.hours ({prediction}) is shorter than {horizon_name} ({horizon}). "
    "Optimization runs fail until the predictions cover the optimization horizon.",
    "{name} is not set.",
    "{name} is still the example value.",
    "{provider} needs at least one plane with a peakpower in pvforecast.planes.",
    "{provider} needs at least one plane in pvforecast.planes.",
    "{device_id} has no {setting}: its profile does not give one. Set profile_adjustment.{setting}, or select a profile that has it.",
    "{inverter_id} refers to battery {battery_id}, which is not configured in devices.batteries.",
    "{battery_id} has no inverter: set battery_id of an inverter to it.",
    "{battery_id} has more than one inverter ({inverters}). "
    'See "Several inverters at one battery" in the documentation.',
    "No Home Assistant entity is set for the state of charge of {device_id} ({key}) in adapter.homeassistant.device_measurement_entity_ids.",
)


def _readiness_pattern(template: str) -> re.Pattern[str]:
    parts: list[str] = []
    fields: set[str] = set()
    for literal, field, _, _ in Formatter().parse(template):
        parts.append(re.escape(literal))
        if field:
            parts.append(f"(?P={field})" if field in fields else f"(?P<{field}>.+?)")
            fields.add(field)
    return re.compile("".join(parts))


_READINESS_PATTERNS = tuple(
    (message, _readiness_pattern(message)) for message in _READINESS_TEMPLATES
)
_PV_PLANE_PATTERN = _readiness_pattern(_PV_PLANE_MESSAGE)


_ADAPTER_MESSAGE = (
    "No adapter is selected, so no source for the state of charge{devices} is known. "
    "Select an adapter, or make sure your own system sends the state of charge "
    "with PUT /v1/measurement/value."
)
_ADAPTER_PATTERN = re.compile(
    re.escape(_ADAPTER_MESSAGE).replace(re.escape("{devices}"), r"(?: of (?P<devices>.+?))?")
)


def translate_readiness(message: str) -> str:
    """Translate a readiness message while preserving its setting names and values."""
    if (match := _PV_PLANE_PATTERN.fullmatch(message)) and match["index"].isdecimal():
        return translate(_PV_PLANE_MESSAGE, index=int(match["index"]) + 1, fields=match["fields"])
    if LANGUAGE.get() != "en":
        for template, pattern in _READINESS_PATTERNS:
            if match := pattern.fullmatch(message):
                return translate(template, **match.groupdict())
        if match := _ADAPTER_PATTERN.fullmatch(message):
            devices = match["devices"]
            return translate(
                _ADAPTER_MESSAGE,
                devices=translate(" of {devices}", devices=devices) if devices else "",
            )
    return translate(message)

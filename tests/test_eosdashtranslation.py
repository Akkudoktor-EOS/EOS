"""Request-local language selection and catalogue invariants."""

import ast
import asyncio
import json
from pathlib import Path
from string import Formatter
from typing import Sequence

from starlette.requests import Request
from starlette.types import Message, Scope, Receive, Send

import pytest
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Route
from starlette.testclient import TestClient
from starlette.middleware import Middleware

from akkudoktoreos.server.dash.translation import (
    GERMAN, LANGUAGE, LanguageMiddleware, preferred_language, translate,
)


class TestPreferredLanguage:
    @pytest.mark.parametrize("cookie,header,expected", [
        (None, "de-DE,de;q=0.9,en;q=0.8", "de"),
        ("en", "de", "en"),
        ("de", "en", "de"),
        (None, "fr, en;q=0.8, de;q=0.4", "en"),
        ("bad", "de;q=0,en;q=0.2", "en"),
        (None, "de;q=broken", "en"),
        (None, "de;q=nan", "en"),
        (None, "fr", "en"),
    ])
    def test_preference_and_fallback(self, cookie: str | None, header: str, expected: str) -> None:
        assert preferred_language(cookie, header) == expected


class TestTranslate:
    def test_placeholders_preserve_user_values(self) -> None:
        token = LANGUAGE.set("de")
        try:
            assert translate("Alias for {value0}", value0="Battery") == "Anzeigename für Battery"
            assert translate("unknown-api-key") == "unknown-api-key"
        finally:
            LANGUAGE.reset(token)
        assert translate("Battery") == "Battery"

    def test_formatted_catalogue_placeholders_match(self) -> None:
        """Every formatted call has a translation with matching fields and specifiers."""
        formatter = Formatter()
        folder = Path(__file__).parents[1] / "src/akkudoktoreos/server/dash"
        for path in folder.glob("*.py"):
            for call in ast.walk(ast.parse(path.read_text())):
                if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Name):
                    continue
                if call.func.id != "tr" or not call.keywords or not call.args:
                    continue
                if not isinstance(call.args[0], ast.Constant):
                    continue
                original = call.args[0].value
                assert original in GERMAN, (path, original)
                def fields(value: str) -> list[tuple[str, str | None, str | None]]:
                    return sorted((field, spec, conv) for _, field, spec, conv in formatter.parse(value) if field is not None)
                assert fields(original) == fields(GERMAN[original]), original

    def test_catalogue_has_no_duplicate_keys(self) -> None:
        path = Path(__file__).parents[1] / "src/akkudoktoreos/server/dash/german.json"
        pairs = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=list)
        assert len(pairs) == len(dict(pairs))

    def test_configuration_translates_descriptions_not_values(self) -> None:
        """German help must not change config names, defaults or user data."""
        from pydantic import Field
        from akkudoktoreos.core.pydantic import PydanticBaseModel
        from akkudoktoreos.server.dash.configuration import create_config_details

        class Example(PydanticBaseModel):
            name: str = Field(default="Battery", description="Battery")

        original_schema = Example.model_json_schema()
        english = create_config_details(Example, {"name": "Battery"})
        token = LANGUAGE.set("de")
        try:
            german = create_config_details(Example, {"name": "Battery"})
        finally:
            LANGUAGE.reset(token)
        assert german["name"]["description"] == "Batterie"
        german["name"]["description"] = english["name"]["description"]
        assert german == english
        assert Example.model_json_schema() == original_schema

    def test_context_isolated_between_tasks(self) -> None:
        async def render(language: str) -> str:
            token = LANGUAGE.set(language)
            try:
                await asyncio.sleep(0)
                return translate("Battery")
            finally:
                LANGUAGE.reset(token)
        async def run() -> Sequence[str]:
            return await asyncio.gather(render("de"), render("en"))
        assert asyncio.run(run()) == ["Batterie", "Battery"]


class TestLanguageMiddleware:
    def test_fragments_and_threaded_handlers(self) -> None:
        def endpoint(request: Request) -> PlainTextResponse:
            return PlainTextResponse(translate("Total costs"))
        app = Starlette(routes=[Route("/fragment", endpoint)], middleware=[Middleware(LanguageMiddleware)])
        with TestClient(app) as client:
            response = client.get("/fragment", headers={"Accept-Language": "de-DE", "HX-Request": "true"})
            assert response.text == "Gesamtkosten"
            assert response.headers["content-language"] == "de"
            client.cookies.set("eosdash_language", "en")
            assert client.get("/fragment", headers={"Accept-Language": "de"}).text == "Total costs"
        assert LANGUAGE.get() == "en"

    def test_context_reset_after_exception(self) -> None:
        async def fail(scope: Scope, receive: Receive, send: Send) -> None:
            assert LANGUAGE.get() == "de"
            raise RuntimeError("render failed")
        async def receive() -> Message:
            return {"type": "http.request", "body": b""}
        async def send(message: Message) -> None:
            pass
        async def run() -> None:
            scope = {"type": "http", "headers": [(b"accept-language", b"de")]}
            with pytest.raises(RuntimeError, match="render failed"):
                await LanguageMiddleware(fail)(scope, receive, send)
            assert LANGUAGE.get() == "en"
        asyncio.run(run())

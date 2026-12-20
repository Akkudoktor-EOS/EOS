"""Check the EOSdash catalogue and request-local language."""

import ast
import asyncio
from pathlib import Path
from string import Formatter

import anyio
import pytest
from starlette.requests import Request

from akkudoktoreos.server.dash.translation import (
    CATALOGUES,
    LANGUAGE,
    LanguageMiddleware,
    translate_readiness,
    unique_messages,
)


class TestCatalogue:
    def test_literal_keys_exist(self):
        root = Path(__file__).resolve().parents[1] / "src/akkudoktoreos/server"
        keys = set()
        for path in root.rglob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id == "tr"
                    and node.args
                    and isinstance(node.args[0], ast.Constant)
                    and isinstance(node.args[0].value, str)
                ):
                    keys.add(node.args[0].value)
        assert not keys.difference(CATALOGUES["de"])

    def test_placeholders_match(self):
        formatter = Formatter()

        def fields(text: str) -> set[str]:
            return {field for _, field, _, _ in formatter.parse(text) if field}

        for source, translation in CATALOGUES["de"].items():
            assert fields(source) == fields(translation), source

    def test_duplicate_keys_are_rejected(self):
        with pytest.raises(ValueError, match="Duplicate translation key"):
            unique_messages([("Back", "Zurück"), ("Back", "Rückwärts")])


@pytest.mark.asyncio
async def test_language_isolated_between_requests_and_worker_threads():
    seen = {}
    both_entered = asyncio.Event()
    entered = 0

    async def app(scope, receive, send):
        nonlocal entered
        entered += 1
        if entered == 2:
            both_entered.set()
        await both_entered.wait()
        seen[Request(scope).url.path] = await anyio.to_thread.run_sync(LANGUAGE.get)

    async def receive():
        return {"type": "http.request"}

    async def send(message):
        pass

    async def request(path, headers):
        await middleware({"type": "http", "path": path, "headers": headers}, receive, send)

    middleware = LanguageMiddleware(app)
    await asyncio.gather(
        request("/cookie", [(b"cookie", b"eosdash_language=de"), (b"accept-language", b"en")]),
        request("/header", [(b"accept-language", b"de;q=0.2,en-US;q=0.9")]),
    )
    assert seen == {"/cookie": "de", "/header": "en"}
    assert LANGUAGE.get() == "en"


def test_readiness_translation_preserves_setting_name():
    token = LANGUAGE.set("de")
    try:
        assert translate_readiness("general.latitude is not set.") == "general.latitude fehlt noch."
    finally:
        LANGUAGE.reset(token)

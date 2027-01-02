"""Check the EOSdash catalogue and request-local language."""

import ast
import asyncio
from pathlib import Path
from string import Formatter

import anyio
import pytest
from starlette.requests import Request

from akkudoktoreos.server.dash import translation
from akkudoktoreos.server.dash.translation import (
    CATALOGUES,
    LANGUAGE,
    LanguageMiddleware,
    load_catalogues,
    translate_readiness,
    unique_messages,
)


class TestCatalogue:
    @pytest.mark.parametrize("language", CATALOGUES)
    def test_literal_keys_exist(self, language: str) -> None:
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
        assert not keys.difference(CATALOGUES[language])

    @pytest.mark.parametrize("language", CATALOGUES)
    def test_placeholders_match(self, language: str) -> None:
        formatter = Formatter()

        def fields(text: str) -> set[str]:
            return {field for _, field, _, _ in formatter.parse(text) if field}

        for source, message in CATALOGUES[language].items():
            assert fields(source) == fields(message), source

    def test_new_catalogue_is_available_without_registration(self, tmp_path, monkeypatch):
        """A new catalogue supplies its language name, negotiation and translations."""
        (tmp_path / "fr.json").write_text('{"Back": "Retour"}', encoding="utf-8")
        catalogues, languages = load_catalogues(tmp_path)
        monkeypatch.setattr(translation, "CATALOGUES", catalogues)
        monkeypatch.setattr(translation, "LANGUAGES", languages)

        assert languages == {"en": "English", "fr": "français"}
        assert translation.preferred_language(None, "fr-FR,en;q=0.5") == "fr"
        token = LANGUAGE.set("fr")
        try:
            assert translation.translate("Back") == "Retour"
            assert translation.translate("Next") == "Next"
        finally:
            LANGUAGE.reset(token)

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
        assert translate_readiness(
            "bat1 has more than one inverter (inv1, inv2). "
            'See "Several inverters at one battery" in the documentation.'
        ) == (
            "bat1 ist mehreren Wechselrichtern zugeordnet (inv1, inv2). "
            'Siehe "Several inverters at one battery" in der Dokumentation.'
        )
        translated = translate_readiness(
            "PVForecastAdaptiveAkkudoktor keeps its learning only in memory because "
            "database.provider is not set or is NoDB, so every restart of EOS loses it. "
            "Set database.provider to SQLite or LMDB to keep future learning; "
            "current in-memory learning is lost when switching."
        )
        assert "PVForecastAdaptiveAkkudoktor" in translated
        assert "database.provider" in translated
        assert "Arbeitsspeicher" in translated
        assert "künftige Lerndaten" in translated
        assert "verloren" in translated
    finally:
        LANGUAGE.reset(token)


def test_pv_readiness_uses_the_same_plane_number_as_the_editor() -> None:
    message = "Plane 1 of pvforecast.planes has no inverter_paco."
    assert translate_readiness(message) == "Plane 2 of pvforecast.planes has no inverter_paco."
    token = LANGUAGE.set("de")
    try:
        assert (
            translate_readiness(message)
            == "In Fläche 2 aus pvforecast.planes fehlen folgende Angaben: inverter_paco."
        )
    finally:
        LANGUAGE.reset(token)

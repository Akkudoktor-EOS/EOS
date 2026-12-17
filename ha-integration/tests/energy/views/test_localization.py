"""Panel language packs: complete keys and English fallback."""
import json
import re
import unittest

from custom_components.eos_energiezentrale.energy.views.localization import load_language, PACKS

from helpers.common import ROOT, temporary_project_directory


class LanguageTests(unittest.TestCase):
    def test_default_covers_static_and_dynamic_ui_keys(self):
        pack = load_language()
        # Panel texts are used by the Vue app (frontend/src); tests and test helpers are not part of it.
        source = ROOT / "frontend" / "src"
        keys = set()
        for path in source.rglob("*"):
            if path.suffix in (".ts", ".vue") and not {"__tests__", "test"} & set(path.parts):
                # Complete keys only; a prefix joined with a backend value ends with "_" or ".".
                keys.update(re.findall(r"\bt\('([a-z0-9_]+(?:\.[a-z0-9_]+)*\.[a-z0-9_]*[a-z0-9])'", path.read_text(encoding="utf-8")))
        self.assertGreater(len(keys), 300)
        for page in ("solar", "grid", "battery", "house", "car", "heat"):
            keys.update((f"device.{page}", f"chart.{page}"))
        from dataclasses import fields
        from custom_components.eos_energiezentrale.energy.sdk.contracts import BatteryFeatures, WallboxFeatures
        keys.update("plugin.feature."+field.name for model in (BatteryFeatures,WallboxFeatures) for field in fields(model))
        from custom_components.eos_energiezentrale.energy.views.status import (
            CONTROL_STATUSES, BATTERY_LIMIT_STATUSES, CONNECTION_STATUSES, ERROR_MESSAGES,
        )
        keys.update('control.'+key for key in CONTROL_STATUSES)
        keys.update('settings.battery_limits_'+key for key in BATTERY_LIMIT_STATUSES)
        keys.update('status.'+key for key in CONNECTION_STATUSES)
        keys.update(ERROR_MESSAGES.values())
        from custom_components.eos_energiezentrale.energy.sdk.failures import FORECAST_REASONS
        keys.update('notice.forecast_'+reason for reason in FORECAST_REASONS)
        from custom_components.eos_energiezentrale.energy.sdk.failures import COMMAND_REASONS
        keys.update('notice.runtime_'+reason for reason in COMMAND_REASONS)
        keys.update(('notice.unknown', 'notice.eos_cached', 'notice.sources_missing', 'notice.eos_plan_stale',
                     'notice.eos_plan_incomplete', 'notice.plan_fallback_charge', 'notice.plan_fallback_wait',
                     'notice.plan_fallback_no_prices',
                     'notice.sources_unavailable', 'timeline.history', 'timeline.plan'))
        self.assertEqual(keys - pack["messages"].keys(), set())
        self.assertEqual(pack["locale"], "en-GB")
        self.assertEqual(pack["messages"]["settings.save"], "Save")
        german = json.loads((PACKS / "de.json").read_text(encoding="utf-8"))
        self.assertEqual(german["messages"].keys(), pack["messages"].keys())
        self.assertEqual(load_language("auto", ha_language="de-AT")["messages"]["settings.save"], "Speichern")
        self.assertEqual(load_language("en", ha_language="de")["messages"]["settings.save"], "Save")
        spanish = json.loads((PACKS / "es.json").read_text(encoding="utf-8"))
        self.assertEqual(spanish["messages"].keys(), pack["messages"].keys())
        self.assertEqual(load_language("auto", ha_language="es-ES")["messages"]["settings.save"], "Guardar")

    def test_optional_pack_merges_and_invalid_language_falls_back(self):
        with temporary_project_directory() as directory:
            english = load_language()
            (directory / "en.json").write_text(json.dumps(english), encoding="utf-8")
            partial = {"locale": "fr-FR", "messages": {"settings.save": "Enregistrer"}}
            (directory / "fr.json").write_text(json.dumps(partial), encoding="utf-8")
            selected = load_language("auto", directory, ha_language="fr-CA")
            self.assertEqual(selected["locale"], "fr-FR")
            self.assertEqual(selected["messages"]["settings.save"], "Enregistrer")
            self.assertEqual(selected["messages"]["nav.overview"], english["messages"]["nav.overview"])
            self.assertEqual(load_language("../fr", directory), english)
            self.assertEqual(load_language("es", directory), english)


def _leaves(tree, path=()):
    if isinstance(tree, dict):
        for key, value in tree.items():
            yield from _leaves(value, path + (key,))
    else:
        yield path, tree


class SpanishTests(unittest.TestCase):
    def test_native_spanish_texts_cover_every_english_text_with_the_same_placeholders(self):
        folder = ROOT / "custom_components" / "eos_energiezentrale" / "translations"
        english = dict(_leaves(json.loads((folder / "en.json").read_text(encoding="utf-8"))))
        spanish = dict(_leaves(json.loads((folder / "es.json").read_text(encoding="utf-8"))))
        self.assertEqual(spanish.keys(), english.keys())
        placeholder = re.compile(r"\{\w+\}")
        for path, text in english.items():
            with self.subTest(path="/".join(path)):
                self.assertTrue(spanish[path].strip())
                self.assertEqual(sorted(placeholder.findall(spanish[path])), sorted(placeholder.findall(text)))

    def test_spanish_can_be_chosen_and_drives_the_native_dialog_labels(self):
        from types import SimpleNamespace
        from custom_components.eos_energiezentrale.const import DEFAULTS
        from custom_components.eos_energiezentrale.flow.translations import _translations, flow_language
        from custom_components.eos_energiezentrale.flow.validation import validate_options

        validate_options({**DEFAULTS, "language": "es"})
        with self.assertRaises(ValueError):
            validate_options({**DEFAULTS, "language": "fr"})

        def flow(language):
            return SimpleNamespace(context={}, hass=SimpleNamespace(config=SimpleNamespace(language=language)))

        self.assertEqual(flow_language(flow("es-ES")), "es")
        self.assertEqual(flow_language(flow("fr")), "en")
        self.assertEqual(_translations("es")["config"]["step"]["user"]["title"], "Conexión con EOS")

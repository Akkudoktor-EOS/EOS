"""Tests for the EOSdash setup wizard."""

import json
from typing import Any
from unittest.mock import Mock

import pytest
import requests
import yaml
from bs4 import BeautifulSoup
from fasthtml.common import to_xml

from akkudoktoreos.config.config import GeneralSettings
from akkudoktoreos.config.readiness import (
    PROVIDER_REQUIREMENTS,
    PV_PLANES,
    ConfigReadiness,
    config_readiness,
)
from akkudoktoreos.devices.devicesabc import BatteryOperationMode
from akkudoktoreos.prediction.pvforecast import PVForecastPlaneSetting
from akkudoktoreos.server.dash import configuration, geocoding, pvplanes, wizard
from akkudoktoreos.server.dash.configuration import create_config_details
from akkudoktoreos.server.dash.translation import CATALOGUES
from akkudoktoreos.server.dash.wizard import (
    WIZARD_STEPS,
    Wizard,
    config_value,
    peakpower_from_modules,
    step_config_names,
    step_todo,
    wizard_step,
)


@pytest.fixture
def config(config_eos) -> dict[str, Any]:
    """The default EOS configuration as the EOS server returns it."""
    return json.loads(config_eos.model_dump_json())


@pytest.fixture
def config_details(config_eos, config) -> dict[str, dict]:
    """Configuration details of the default EOS configuration."""
    return create_config_details(type(config_eos), config)


def set_value(config_details: dict[str, dict], name: str, value: Any) -> None:
    """Set the current value in configuration details."""
    config_details[name]["value"] = json.dumps(value)


class TestLocationSearch:
    """The external location service is explicit, bounded and validated."""

    def test_search_uses_open_meteo_and_filters_bad_results(self, monkeypatch):
        calls = []

        class Response:
            def raise_for_status(self):
                pass

            def json(self):
                return {
                    "results": [
                        {
                            "name": "München",
                            "admin1": "Bayern",
                            "country": "Deutschland",
                            "latitude": 48.137,
                            "longitude": 11.575,
                        },
                        {"name": "Bad", "latitude": 999, "longitude": 1},
                    ]
                }

        def get(url, **kwargs):
            calls.append((url, kwargs))
            return Response()

        monkeypatch.setattr(geocoding.requests, "get", get)
        assert geocoding.search_locations(" München ", "de") == [
            {"name": "München, Bayern, Deutschland", "latitude": 48.137, "longitude": 11.575}
        ]
        assert calls[0][0] == geocoding.GEOCODING_URL
        assert calls[0][1]["params"]["name"] == "München"
        assert calls[0][1]["params"]["language"] == "de"

    def test_a_district_names_its_town(self, monkeypatch):
        """A district carries its town; a town that is its own municipality is named once."""

        class Response:
            def raise_for_status(self):
                pass

            def json(self):
                return {
                    "results": [
                        {
                            "name": "Leipzig",
                            "admin1": "Sachsen",
                            "admin4": "Leipzig",
                            "country": "Deutschland",
                            "latitude": 51.34,
                            "longitude": 12.37,
                        },
                        {
                            "name": "Plagwitz",
                            "admin1": "Sachsen",
                            "admin4": "Leipzig",
                            "country": "Deutschland",
                            "latitude": 51.33,
                            "longitude": 12.33,
                        },
                    ]
                }

        monkeypatch.setattr(geocoding.requests, "get", lambda *a, **k: Response())
        names = [location["name"] for location in geocoding.search_locations("Leipzig", "de")]
        assert names == ["Leipzig, Sachsen, Deutschland", "Plagwitz, Leipzig, Sachsen, Deutschland"]

    @pytest.mark.parametrize("query", ["", "a", "x" * 121])
    def test_rejects_bad_queries_without_network(self, monkeypatch, query):
        monkeypatch.setattr(
            geocoding.requests, "get", lambda *a, **k: pytest.fail("network called")
        )
        with pytest.raises(ValueError):
            geocoding.search_locations(query, "en")

    def test_empty_results_and_malformed_response(self, monkeypatch):
        class Response:
            def __init__(self, value):
                self.value = value

            def raise_for_status(self):
                pass

            def json(self):
                return self.value

        monkeypatch.setattr(geocoding.requests, "get", lambda *a, **k: Response({}))
        assert geocoding.search_locations("Berlin", "en") == []
        monkeypatch.setattr(geocoding.requests, "get", lambda *a, **k: Response({"results": {}}))
        with pytest.raises(geocoding.LocationServiceError):
            geocoding.search_locations("Berlin", "en")

    @pytest.mark.parametrize("lat,lon", [("nan", 1), (91, 1), (1, -181), (True, 1), (None, 1)])
    def test_rejects_invalid_coordinates(self, lat, lon):
        with pytest.raises((ValueError, TypeError)):
            geocoding.coordinates(lat, lon)


class TestWizardSteps:
    """The step definitions."""

    def test_german_catalogue_covers_step_configuration_descriptions(self, config_details):
        names = {name for step in WIZARD_STEPS for name in step.config_names}
        for step in WIZARD_STEPS:
            for choice in step.choices:
                for values in choice.config_names.values():
                    names.update(values)
        missing = [
            name
            for name in sorted(names)
            if name in config_details
            and config_details[name]["description"] not in CATALOGUES["de"]
        ]
        assert not missing, f"Untranslated configuration descriptions: {missing}"

    def test_german_catalogue_covers_device_details(self):
        from akkudoktoreos.devices.settings.batterysettings import (
            BatteriesCommonSettings,
        )
        from akkudoktoreos.devices.settings.homeappliancesettings import (
            HomeApplianceCommonSettings,
        )
        from akkudoktoreos.devices.settings.invertersettings import (
            InverterCommonSettings,
        )

        for model in (BatteriesCommonSettings, InverterCommonSettings, HomeApplianceCommonSettings):
            details = create_config_details(model, {})
            missing = [
                name
                for name, value in details.items()
                if value["description"] and value["description"] not in CATALOGUES["de"]
            ]
            assert not missing, f"Untranslated {model.__name__} descriptions: {missing}"

    def test_step_ids_are_unique(self):
        ids = [step.id for step in WIZARD_STEPS]
        assert len(ids) == len(set(ids))

    def test_steps_have_title_and_intro(self):
        for step in WIZARD_STEPS:
            assert step.title
            assert step.intro.strip()

    def test_config_names_exist(self, config_details):
        """A renamed configuration value must not silently drop out of the wizard."""
        for step in WIZARD_STEPS:
            names = list(step.config_names)
            for choice in step.choices:
                assert choice.name in step.config_names, f"{step.id}: {choice.name}"
                for chosen in choice.config_names.values():
                    names.extend(chosen)
            for name in names:
                assert name in config_details, f"Step {step.id}: unknown {name}."
                assert config_details[name]["read-only"] == "rw", name
                assert not config_details[name]["deprecated"], name

    def test_choice_values_exist(self, config_details):
        """A renamed provider must not silently lose its settings in the wizard."""
        for step in WIZARD_STEPS:
            for choice in step.choices:
                assert choice.name.endswith(".provider")
                available = config_value(config_details, f"{choice.name}s")
                for value in choice.config_names:
                    assert value in available, f"Step {step.id}: unknown {value}."

    def test_checked_steps_are_the_readiness_areas(self, config):
        """Each checked step shows the area of the same id, and every area has a step."""
        fields = GeneralSettings.model_fields
        areas = config_readiness(
            config,
            default_location=(fields["latitude"].default, fields["longitude"].default),
            addon=False,
        ).areas
        assert {step.id for step in WIZARD_STEPS if step.checked} == set(areas)

    def test_planes_providers_show_the_planes(self):
        """Providers that need planes show them in the PV step."""
        choice = wizard_step("pv").choices[0]
        for provider, names in PROVIDER_REQUIREMENTS["pvforecast"].items():
            if PV_PLANES in names:
                assert PV_PLANES in choice.config_names[provider], provider

    def test_choice_follows_value(self, config_details):
        step = wizard_step("load")
        set_value(config_details, "load.provider", "LoadVrm")
        assert step_config_names(step, config_details) == [
            "load.provider",
            "load.vrm.site_id",
            "load.vrm.token",
        ]
        set_value(config_details, "load.provider", None)
        assert step_config_names(step, config_details) == ["load.provider"]

    def test_choice_with_list_value(self, config_details):
        step = wizard_step("measurements")
        set_value(config_details, "adapter.provider", ["HomeAssistant", "NodeRED"])
        names = step_config_names(step, config_details)
        assert "adapter.nodered.host" in names
        assert "adapter.nodered.port" in names
        assert len(names) == len(set(names))

    def test_homeassistant_step_shows_all_adapter_settings(self, config_details):
        """Every writable setting of the Home Assistant adapter is in its step."""
        adapter_names = [
            name
            for name, details in config_details.items()
            if name.startswith("adapter.homeassistant.")
            and name.count(".") == 2
            and details["read-only"] == "rw"
            and not details["deprecated"]
        ]
        assert adapter_names
        names = step_config_names(wizard_step("homeassistant"), config_details)
        assert sorted(names) == sorted(adapter_names)

    def test_homeassistant_soc_template_requires_valid_percentage(self) -> None:
        """The wizard must not turn a missing battery reading into an empty battery."""
        example = wizard_step("homeassistant").example
        block = example.split("```yaml", 1)[1].split("```", 1)[0]
        sensor = yaml.safe_load(block)["template"][0]["sensor"][0]

        assert sensor["availability"] == (
            "{{ states('sensor.battery_soc') | is_number and "
            "0 <= (states('sensor.battery_soc') | float(-1)) <= 100 }}"
        )
        assert sensor["state"] == "{{ (states('sensor.battery_soc') | float / 100) | round(3) }}"

    def test_horizon_step_exposes_the_planning_horizon(self, config_details):
        names = step_config_names(wizard_step("horizon"), config_details)
        assert "optimization.horizon_hours" in names

    def test_wizard_step(self):
        assert wizard_step("location").id == "location"
        assert wizard_step(None) is WIZARD_STEPS[0]
        assert wizard_step("unknown") is WIZARD_STEPS[0]

    def test_config_value(self, config_details):
        assert config_value(config_details, "prediction.hours") == 48
        assert config_value(config_details, "no.such.value", "default") == "default"


class TestWizardStatus:
    """What the steps show as still to do: the result of the EOS server."""

    def test_step_shows_its_area(self):
        readiness = ConfigReadiness(
            ready=False, areas={"location": ["one"], "pv": []}, hints={"pv": ["hint"]}
        )
        assert step_todo(wizard_step("location"), readiness) == ["one"]
        assert step_todo(wizard_step("pv"), readiness) == []
        assert wizard.step_hints(wizard_step("pv"), readiness) == ["hint"]
        assert wizard.step_hints(wizard_step("location"), readiness) == []

    def test_step_without_check_has_nothing_to_do(self):
        readiness = ConfigReadiness(ready=False, areas={"start": ["x"]}, hints={"start": ["y"]})
        assert step_todo(wizard_step("start"), readiness) == []
        assert wizard.step_hints(wizard_step("start"), readiness) == []

    def test_unknown_readiness_reports_nothing(self):
        assert step_todo(wizard_step("location"), None) == []
        assert wizard.step_hints(wizard_step("location"), None) == []

    def test_hints_do_not_make_a_step_undone(self):
        readiness = ConfigReadiness(ready=True, areas={"prices": []}, hints={"prices": ["hint"]})
        html = to_xml(wizard._todo_list(wizard_step("prices"), readiness))
        assert "Nothing left to do in this step." in html
        assert "hint" in html

    def test_get_readiness(self, monkeypatch):
        class Response:
            def raise_for_status(self) -> None:
                pass

            def json(self) -> dict:
                return {"ready": False, "areas": {"location": ["one"]}}

        urls: list[str] = []

        def get(url: str, timeout: float) -> Response:
            urls.append(url)
            return Response()

        monkeypatch.setattr(wizard.requests, "get", get)
        readiness = wizard.get_readiness("localhost", 8503)
        assert readiness is not None
        assert (readiness.ready, readiness.areas, readiness.hints) == (
            False,
            {"location": ["one"]},
            {},
        )
        assert urls == ["http://localhost:8503/v1/config/readiness"]

    def test_get_readiness_without_server(self, monkeypatch):
        def get(url: str, timeout: float) -> None:
            raise wizard.requests.exceptions.ConnectionError("down")

        monkeypatch.setattr(wizard.requests, "get", get)
        assert wizard.get_readiness("localhost", 8503) is None


class TestWizardPage:
    """The rendered wizard page."""

    @pytest.fixture
    def eos(self, monkeypatch, config) -> dict[str, list]:
        """Replace the access to the EOS server; records the calls."""
        calls: dict[str, list] = {"update": [], "save": []}

        def save_config(eos_host, eos_port):
            calls["save"].append((eos_host, eos_port))
            return "saved-by-test"

        monkeypatch.setattr(wizard, "get_config", lambda eos_host, eos_port: config)
        fields = GeneralSettings.model_fields
        monkeypatch.setattr(
            wizard,
            "get_readiness",
            lambda eos_host, eos_port: config_readiness(
                config,
                default_location=(fields["latitude"].default, fields["longitude"].default),
                addon=False,
            ),
        )
        monkeypatch.setattr(
            wizard, "config_update", lambda eos_host, eos_port, data: calls["update"].append(data)
        )
        monkeypatch.setattr(wizard, "save_config", save_config)
        return calls

    def test_first_step_is_default(self, eos):
        html = to_xml(Wizard("localhost", 8503))
        assert f"Step 1 of {len(WIZARD_STEPS)}: Start" in html
        assert 'id="wizard-next"' in html
        assert 'id="wizard-back"' not in html

    @pytest.mark.parametrize("step", WIZARD_STEPS, ids=lambda step: step.id)
    def test_german_step_text_is_available(self, eos, step):
        """Every step has German explanations and keeps the selected language.

        Variants: one per step of the wizard.
        """
        assert step.title in CATALOGUES["de"]
        assert step.intro in CATALOGUES["de"]
        if step.example:
            assert step.example in CATALOGUES["de"]
        page = Wizard("localhost", 8503, {"wizard_step": step.id, "wizard_language": "de"})
        html = to_xml(page)
        assert "Schritt" in html
        assert json.loads(page.attrs["hx-vals"])["wizard_language"] == "de"

    def test_german_location_cards_are_translated(self, eos):
        html = to_xml(
            Wizard("localhost", 8503, {"wizard_step": "location", "wizard_language": "de"})
        )
        assert "Breitengrad" in html
        assert "Ort oder Postleitzahl" in html
        assert "Diesen Standort übernehmen" not in html

    def test_invalid_language_falls_back_to_english(self, eos):
        html = to_xml(Wizard("localhost", 8503, {"wizard_language": "unsupported"}))
        assert "Step 1" in html

    @pytest.mark.parametrize("step_id", [step.id for step in WIZARD_STEPS])
    def test_every_step_renders(self, eos, step_id):
        """Every step shows its number and its title.

        Variants: one per step of the wizard.
        """
        html = to_xml(Wizard("localhost", 8503, {"wizard_step": step_id}))
        number = [step.id for step in WIZARD_STEPS].index(step_id) + 1
        assert f"Step {number} of {len(WIZARD_STEPS)}: {wizard_step(step_id).title}" in html

    def test_step_shows_only_its_config(self, eos):
        html = to_xml(Wizard("localhost", 8503, {"wizard_step": "location"}))
        assert "Location" in html
        assert "general.latitude" in html
        assert "general.longitude" in html
        # Example, status and navigation
        assert "Munich" in html
        assert "still the default values" in html
        assert 'id="wizard-back"' in html
        assert 'id="wizard-next"' in html
        # Configuration of other steps is not shown
        assert "ems.interval" not in html
        assert "server.port" not in html

    def test_requests_carry_the_step(self, eos):
        """Updates sent by the configuration cards must come back to the wizard."""
        page = Wizard("localhost", 8503, {"wizard_step": "horizon"})
        assert page.attrs["id"] == "wizard"
        assert json.loads(page.attrs["hx-vals"]) == {
            "wizard_step": "horizon",
            "wizard_language": "en",
        }

    def test_provider_settings_are_shown(self, eos, config):
        config["pvforecast"]["provider"] = "PVForecastSolcast"
        html = to_xml(Wizard("localhost", 8503, {"wizard_step": "pv"}))
        assert "pvforecast.solcast.api_key" in html
        assert "pvforecast.vrm.token" not in html

    def test_weather_provider_select(self, eos: dict[str, list], config: dict[str, Any]) -> None:
        """Use the server's provider list and display settings for the selected provider."""
        config["weather"]["provider"] = "WeatherImport"
        html = to_xml(Wizard("localhost", 8503, {"wizard_step": "weather"}))
        page = BeautifulSoup(html, "html.parser")
        options = page.select("#weather-provider-value-select option[value]:not([disabled])")
        assert [option["value"] for option in options] == [
            *config["weather"]["providers"],
            "None",
        ]
        assert (
            page.select_one(
                '#weather-provider-value-select option[value="WeatherImport"][selected]'
            )
            is not None
        )
        assert "weather.weatherimport.import_file_path" in html

    def test_update(self, eos):
        data = {
            "wizard_step": "location",
            "action": "update",
            "key": "general.latitude",
            "value": "48.137",
        }
        html = to_xml(Wizard("localhost", 8503, data))
        assert eos["update"] == [data]
        assert eos["save"] == []
        assert f"Step 2 of {len(WIZARD_STEPS)}: Location" in html

    def test_location_search_form_through_ingress(self, eos: dict[str, list]) -> None:
        """Send the query and the current wizard step without multipart encoding."""
        html = to_xml(Wizard("localhost", 8503, {"wizard_step": "location"}))
        page = BeautifulSoup(html, "html.parser")
        query = page.select_one("input[name=location_query]")
        assert query is not None
        form = query.find_parent("form")
        assert form is not None
        assert form["enctype"] == "application/x-www-form-urlencoded"
        assert form.select_one("input[name=action][value=search_location]") is not None
        wizard_page = form.find_parent(id="wizard")
        assert wizard_page is not None
        assert json.loads(str(wizard_page["hx-vals"]))["wizard_step"] == "location"

    def test_search_does_not_change_config(self, eos, monkeypatch):
        calls = []
        monkeypatch.setattr(
            wizard,
            "search_locations",
            lambda query, language: [
                {"name": "München, Bayern, Deutschland", "latitude": 48.137, "longitude": 11.575}
            ],
        )
        monkeypatch.setattr(wizard.requests, "put", lambda *a, **kw: calls.append((a, kw)))
        html = to_xml(
            Wizard(
                "localhost",
                8503,
                {
                    "wizard_step": "location",
                    "wizard_language": "de",
                    "action": "search_location",
                    "location_query": "München",
                },
            )
        )
        assert "München, Bayern, Deutschland" in html
        assert "Diesen Standort übernehmen" in html
        assert not calls

    def test_apply_location_updates_both_coordinates(self, eos, monkeypatch):
        calls = []

        class Response:
            def raise_for_status(self):
                pass

        def put(url, **kwargs):
            calls.append((url, kwargs))
            return Response()

        monkeypatch.setattr(wizard.requests, "put", put)
        html = to_xml(
            Wizard(
                "localhost",
                8503,
                {
                    "wizard_step": "location",
                    "action": "apply_location",
                    "latitude": "48.137",
                    "longitude": "11.575",
                },
            )
        )
        assert calls[0][1]["json"] == {"general": {"latitude": 48.137, "longitude": 11.575}}
        assert "Location applied" in html

    def test_homeassistant_location_preview_dismiss_and_apply(
        self, eos: dict[str, list], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Only explicit confirmation of the displayed pair changes the selected EOS server."""
        get, put = Mock(), Mock()
        get.return_value.status_code = 200
        get.return_value.json.return_value = {"latitude": 0.0, "longitude": -8.123456}
        monkeypatch.setattr(requests, "get", get)
        monkeypatch.setattr(requests, "put", put)
        step = {"wizard_step": "location", "wizard_language": "de"}

        def render(**action: Any) -> BeautifulSoup:
            page = Wizard("eos.example", 9000, {**step, **action})
            return BeautifulSoup(to_xml(page), "html.parser")

        page = render()
        get.assert_not_called()
        button = page.find("button", string="Standort aus Home Assistant anzeigen")
        assert button is not None
        assert button["hx-target"] == "#wizard-ha-preview"
        assert page.select_one("#wizard-ha-preview[aria-live=polite]") is not None
        action = json.loads(str(button["hx-vals"]))
        preview = render(**action)
        get.assert_called_once_with("http://eos.example:9000/v1/homeassistant/location", timeout=10)
        assert "Breitengrad" in preview.text and "0.0°" in preview.text
        assert "Längengrad" in preview.text and "-8.123456°" in preview.text
        assert "general.latitude" not in preview.text
        dismiss = preview.find("button", string="Verwerfen")
        assert dismiss is not None
        assert dismiss["hx-target"] == "#wizard-ha-preview"
        assert not render(**json.loads(str(dismiss["hx-vals"]))).text.strip()
        get.assert_called_once()
        put.assert_not_called()
        assert eos == {"update": [], "save": []}

        apply = render(**action).find("button", string="Diesen Standort übernehmen")
        assert apply is not None
        result = render(**json.loads(str(apply["hx-vals"])))
        put.assert_called_once_with(
            "http://eos.example:9000/v1/config",
            json={"general": {"latitude": 0.0, "longitude": -8.123456}},
            timeout=10,
        )
        assert "Standort übernommen" in result.text
        assert result.select_one("#wizard-location-query") is not None

    @pytest.mark.parametrize("failure", ["timeout", "access", "invalid"])
    def test_homeassistant_location_unavailable(
        self, eos: dict[str, list], monkeypatch: pytest.MonkeyPatch, failure: str
    ) -> None:
        """A failed preview offers manual entry without returning upstream error details."""
        get, put = Mock(), Mock()
        if failure == "timeout":
            get.side_effect = requests.Timeout("private")
        else:
            get.return_value.status_code = 503 if failure == "access" else 200
            get.return_value.json.return_value = {"latitude": 52, "longitude": "private"}
        monkeypatch.setattr(requests, "get", get)
        monkeypatch.setattr(requests, "put", put)
        data = {"wizard_step": "location", "action": "preview_homeassistant_location"}
        html = to_xml(Wizard("localhost", 8503, data))
        assert "enter coordinates manually" in html
        assert "private" not in html
        assert "apply_location" not in html
        put.assert_not_called()

    def test_invalid_coordinates_are_not_applied(self, eos, monkeypatch):
        calls = []
        monkeypatch.setattr(wizard.requests, "put", lambda *a, **kw: calls.append((a, kw)))
        html = to_xml(
            Wizard(
                "localhost",
                8503,
                {
                    "wizard_step": "location",
                    "action": "apply_location",
                    "latitude": "NaN",
                    "longitude": "11",
                },
            )
        )
        assert not calls
        assert "Could not confirm the location update" in html

    def test_failed_search_never_updates_coordinates(self, eos, monkeypatch):
        def fail(*args, **kwargs):
            raise requests.Timeout("service unavailable")

        monkeypatch.setattr(wizard, "search_locations", fail)
        monkeypatch.setattr(wizard.requests, "put", lambda *a, **k: pytest.fail("unexpected write"))
        html = to_xml(
            Wizard(
                "localhost",
                8503,
                {
                    "wizard_step": "location",
                    "wizard_language": "de",
                    "action": "search_location",
                    "location_query": "Berlin",
                },
            )
        )
        assert "Die Ortssuche ist nicht erreichbar" in html

    def test_german_device_card_controls(self, eos):
        html = to_xml(
            Wizard("localhost", 8503, {"wizard_step": "devices", "wizard_language": "de"})
        )
        assert "0 Einträge" in html
        assert "Eintrag hinzufügen" in html

    def test_finish_step(self, eos):
        html = to_xml(Wizard("localhost", 8503, {"wizard_step": "finish"}))
        assert 'id="wizard-save"' in html
        assert 'id="wizard-next"' not in html
        # Summary of all steps with a check
        assert "still the default values" in html
        assert eos["save"] == []

    def test_unknown_readiness_is_reported(self, eos, monkeypatch):
        monkeypatch.setattr(wizard, "get_readiness", lambda eos_host, eos_port: None)
        html = to_xml(Wizard("localhost", 8503, {"wizard_step": "location"}))
        assert "Can not read from EOS what is still to do." in html
        assert "Nothing left to do" not in html

    def test_unavailable_server(self, monkeypatch):
        """Without an answer of EOS the wizard says so instead of failing."""

        def get(url: str, timeout: float) -> None:
            raise wizard.requests.exceptions.ConnectionError("refused")

        monkeypatch.setattr(wizard.requests, "get", get)
        page = Wizard("localhost", 8503, {"wizard_step": "location"})
        html = to_xml(page)
        assert "Can not read the configuration from &#x27;localhost&#x27;" in html or (
            "Can not read the configuration from 'localhost'" in html
        )
        assert json.loads(page.attrs["hx-vals"]) == {"wizard_step": "location"}
        # The navigation stays
        assert 'id="wizard-next"' in html
        assert 'id="wizard-step-pv"' in html

    def test_unavailable_server_on_update(self, eos, monkeypatch):
        """A failing update shows the error instead of failing the page."""

        def put(url: str, json: Any, timeout: float) -> None:
            raise wizard.requests.exceptions.Timeout("timeout")

        monkeypatch.setattr(configuration.requests, "put", put)
        monkeypatch.setattr(wizard, "config_update", configuration.config_update)
        page = Wizard(
            "localhost",
            8503,
            {
                "wizard_step": "location",
                "action": "update",
                "key": "general.latitude",
                "value": "1",
            },
        )
        assert "Check whether general.latitude was changed" in to_xml(page)

    def test_configuration_error_of_the_server(self, eos, monkeypatch):
        """A configuration the server could not give is no empty setup."""
        monkeypatch.setattr(wizard, "get_config", lambda eos_host, eos_port: {})
        html = to_xml(Wizard("localhost", 8503, {"wizard_step": "location"}))
        assert "Can not read the configuration from" in html
        assert "Nothing left to do" not in html
        assert 'id="wizard-back"' in html

    def test_server_error_without_detail(self, monkeypatch):
        """An error answer of the server without ``detail`` is no crash."""

        class Response:
            text = "Internal Server Error"
            status_code = 500

            def raise_for_status(self) -> None:
                raise wizard.requests.exceptions.HTTPError("500 Server Error")

            def json(self) -> dict:
                return {"title": "Internal Server Error"}

        monkeypatch.setattr(configuration.requests, "get", lambda url, timeout: Response())
        assert configuration.get_config("localhost", 8503) == {}
        html = to_xml(Wizard("localhost", 8503, {"wizard_step": "location"}))
        assert "Can not read the configuration from" in html

    def test_tibber_feed_in_shows_the_tibber_token(self):
        """FeedInTariffTibber needs the token of the electricity price: the step shows it."""
        choice = next(c for c in wizard_step("prices").choices if c.name == "feedintariff.provider")
        assert "elecprice.tibber.access_token" in choice.config_names["FeedInTariffTibber"]

    def test_save(self, eos):
        html = to_xml(
            Wizard("localhost", 8503, {"wizard_step": "finish", "action": "save_to_file"})
        )
        assert eos["save"] == [("localhost", 8503)]
        assert "saved-by-test" in html

    def test_devices_step_has_an_example_for_every_device_type(self, eos):
        html = to_xml(Wizard("localhost", 8503, {"wizard_step": "devices"}))
        for device_type in ("Battery", "Inverter", "Electric vehicle", "Home appliance"):
            assert f"<strong>{device_type}</strong>" in html

    def test_devices_step_names_existing_settings(self, eos):
        """The device settings the step names exist (they moved into profiles before)."""
        from akkudoktoreos.devices.settings.batterysettings import (
            BatteriesCommonSettings,
            BatteryProfileAdjustment,
        )
        from akkudoktoreos.devices.settings.invertersettings import (
            InverterCommonSettings,
            InverterProfileAdjustment,
        )

        html = to_xml(Wizard("localhost", 8503, {"wizard_step": "devices"}))
        for model, names in (
            (BatteriesCommonSettings, ("battery_profile", "min_soc_percentage")),
            (BatteryProfileAdjustment, ("nominal_capacity_wh", "max_charge_power_w")),
            (InverterCommonSettings, ("inverter_profile", "battery_id")),
            (InverterProfileAdjustment, ("nominal_power_w",)),
        ):
            for name in names:
                assert name in model.model_fields
                assert f"<code>{name}</code>" in html or f"profile_adjustment.{name}" in html
        for stale in (
            "<code>capacity_wh</code>",
            "<code>charging_efficiency</code>",
            "<code>max_power_w</code>",
        ):
            assert stale not in html

    def test_homeassistant_example_handles_every_battery_mode(self):
        """No mode in which the battery must not discharge ends up in self consumption."""
        example = next(step.example for step in WIZARD_STEPS if step.id == "homeassistant")
        text = next(part for part in example.split("```yaml") if "automation:" in part)
        actions = yaml.safe_load(text.split("```")[0])["automation"][0]["actions"][0]
        options = {
            choice["conditions"].split("'")[1]: choice["sequence"][-1]["data"]["option"]
            for choice in actions["choose"]
        }

        assert options == {
            "forced_charge": "Charge from grid",
            "self_consumption": "Self consumption",
            "grid_support_export": "Feed into grid",
            "non_export": "Charge from PV only",
            "idle": "Stop",
        }
        assert {mode.upper() for mode in options} <= {mode.value for mode in BatteryOperationMode}
        default = [action["action"] for action in actions["default"]]
        assert default == ["persistent_notification.create"]

    def test_homeassistant_step_example_renders_yaml(self, eos):
        html = to_xml(Wizard("localhost", 8503, {"wizard_step": "homeassistant"}))
        assert "<pre" in html
        assert "sensor.eos_battery1" in html
        assert "add-on" in html


def _plane_form_data(plane: dict[str, Any]) -> dict[str, str]:
    """Encode a plane as the browser form sends it."""
    data = {}
    for key in pvplanes.FIELD_LABELS:
        value = plane.get(key)
        if isinstance(value, bool):
            value = str(value).lower()
        elif isinstance(value, list):
            value = "; ".join(str(item) for item in value)
        data[key] = "" if value is None else str(value)
    return data


class TestPVPlanesEditor:
    """Rendering and recovering PV plane forms."""

    def test_all_model_fields_are_editable_and_translated(self) -> None:
        assert set(pvplanes.FIELD_LABELS) == set(PVForecastPlaneSetting.model_fields)
        assert set(pvplanes.FIELD_LABELS.values()) <= set(CATALOGUES["de"])
        html = to_xml(pvplanes.PVPlanesEditor([PVForecastPlaneSetting().model_dump(mode="json")]))
        for field in pvplanes.FIELD_LABELS:
            assert f'name="{field}"' in html
        assert 'name="shown"' in html
        assert "Add PV plane" in html

    @pytest.mark.parametrize(("azimuth", "expected"), [(270.0, ["West"]), (200.0, []), (None, [])])
    def test_stored_direction_is_selected(self, azimuth: float | None, expected: list[str]) -> None:
        html = to_xml(pvplanes.PVPlanesEditor([{"surface_azimuth": azimuth}]))
        options = BeautifulSoup(html, "html.parser").select(
            "#pv-plane-0-surface_azimuth-direction option[selected]"
        )
        assert [option.text for option in options] == expected

    def test_status_number_is_shown_for_each_plane(self) -> None:
        html = to_xml(pvplanes.PVPlanesEditor([{"name": "Garage"}, {"name": None}]))
        assert "1: Garage" in html
        assert "Plane 2" in html

    def test_german_labels_and_explanations(self) -> None:
        language = wizard.LANGUAGE.set("de")
        try:
            html = to_xml(pvplanes.PVPlanesEditor([]))
        finally:
            wizard.LANGUAGE.reset(language)
        assert "PV-Fläche hinzufügen" in html
        assert "Himmelsrichtung wählen" in html
        assert "Nordost" in html
        assert "Horizonthöhen" in html
        assert "Erweiterte Einstellungen" in html

    def test_conflict_keeps_form_data(self, monkeypatch: pytest.MonkeyPatch) -> None:
        original = PVForecastPlaneSetting().model_dump(mode="json")
        data = _plane_form_data(original)
        data.update(plane_index="0", shown=json.dumps(original), name="Unsaved")

        def conflict(host: str, port: int, payload: dict[str, Any]) -> None:
            pvplanes.config_update_latest[PV_PLANES] = {"error": "changed meanwhile"}

        monkeypatch.setattr(pvplanes, "config_entry_change", conflict)
        status, saved = pvplanes.save_plane("localhost", 8503, data)
        assert not saved
        current = {**original, "name": "Changed elsewhere"}
        html = to_xml(pvplanes.PVPlanesEditor([current], status, data))
        assert "changed meanwhile" in html
        assert 'value="Unsaved"' in html
        form = BeautifulSoup(html, "html.parser").select_one(
            "form:has(input[name=plane_index][value=new])"
        )
        assert form is not None
        shown = form.select_one("input[name=shown]")
        assert shown is not None
        assert json.loads(str(shown["value"])) == original
        assert "Recover unsaved plane as new" in html

    def test_matching_edit_resolves_conflict_without_offering_a_duplicate(
        self, monkeypatch: pytest.MonkeyPatch, config: dict[str, Any]
    ) -> None:
        original = PVForecastPlaneSetting(peakpower=3).model_dump(mode="json")
        saved = {**original, "peakpower": 4.0}
        config["pvforecast"].update(provider="PVForecastAkkudoktor", planes=[saved])
        get = Mock(status_code=200, headers={"ETag": '"current"'}, json=lambda: [saved])
        put = Mock()
        monkeypatch.setattr(configuration.requests, "get", lambda *args, **kwargs: get)
        monkeypatch.setattr(configuration.requests, "put", put)
        monkeypatch.setattr(wizard, "get_config", lambda *args: config)
        monkeypatch.setattr(wizard, "get_readiness", lambda *args: None)
        data = _plane_form_data(saved)
        data.update(
            wizard_step="pv",
            action="save_pv_plane",
            plane_index="0",
            shown=json.dumps(original),
            browser_draft="true",
        )
        html = to_xml(Wizard("localhost", 8503, data))
        put.assert_not_called()
        assert "Recover unsaved plane as new" not in html
        assert "PV plane saved." not in html
        assert "The plane already has these values." in html
        assert 'data-pv-draft-status="resolved"' in html

    def test_uncertain_edit_does_not_offer_to_save_as_new(self) -> None:
        original = PVForecastPlaneSetting(peakpower=3).model_dump(mode="json")
        saved = {**original, "peakpower": 4.0}
        data = _plane_form_data(saved)
        data.update(plane_index="0", shown=json.dumps(original), unconfirmed="true")
        html = to_xml(pvplanes.PVPlanesEditor([saved], "EOS did not answer", data))
        assert "Unconfirmed PV plane" in html
        assert "Recover unsaved plane as new" not in html
        assert "You can save your entries as a new plane" not in html
        assert BeautifulSoup(html, "html.parser").find("button", disabled=True) is not None
        index = BeautifulSoup(html, "html.parser").select_one(
            "form:has([name=unconfirmed]) [name=plane_index]"
        )
        assert index is not None and index["value"] == "0"
        check = BeautifulSoup(html, "html.parser").select_one("form button[type=button][hx-post]")
        assert check is not None
        assert json.loads(str(check["hx-vals"])) == {"action": "check_pv_planes"}

    @pytest.mark.parametrize(
        ("appeared", "unconfirmed"),
        [(False, "[{plane}, 1]"), (True, "[{plane}, 1]"), (True, "[{plane}]"), (True, "[1, 0]")],
    )
    def test_new_plane_after_save_failure(self, appeared: bool, unconfirmed: str) -> None:
        plane = PVForecastPlaneSetting(name="New plane").model_dump(mode="json")
        data: dict[str, Any] = dict(_plane_form_data(plane))
        data.update(plane_index="new", shown="{}")
        data["unconfirmed"] = unconfirmed.replace("{plane}", json.dumps(plane))
        html = to_xml(pvplanes.PVPlanesEditor([plane] * (1 + appeared), "Save failed", data))
        assert "PV plane saved." not in html
        assert "Save failed" in html
        assert "The save result is unknown." in html

    def test_conflict_after_deletion_keeps_unsaved_plane(self) -> None:
        original = PVForecastPlaneSetting(name="Original").model_dump(mode="json")
        data = _plane_form_data(original)
        data.update(plane_index="0", shown=json.dumps(original), name="Unsaved")
        html = to_xml(pvplanes.PVPlanesEditor([], "conflict", data))
        assert "Recover unsaved plane as new" in html
        assert 'value="Unsaved"' in html
        assert 'name="plane_index" value="new"' in html


class TestSavePlane:
    """Validated and atomic PV plane writes."""

    @pytest.mark.parametrize(
        ("field", "value", "expected"),
        [
            ("userhorizon", "north", "Horizonthöhen"),
            ("userhorizon", "10,20", "Semikolons"),
            ("inverter_paco", "1.5", "Wechselrichter-Nennleistung"),
            ("peakpower", "wrong", "Modulleistung"),
            ("learning_guard_max_gap_seconds", "", "Gib einen Wert ein."),
            ("peakpower", "nan", "endliche Zahl"),
            ("surface_azimuth", "361", "Darf höchstens 360"),
            ("correction_group", "x" * 129, "höchstens 128 Zeichen"),
        ],
    )
    def test_invalid_number_names_the_field_in_german(
        self, monkeypatch: pytest.MonkeyPatch, field: str, value: str, expected: str
    ) -> None:
        data = _plane_form_data(PVForecastPlaneSetting().model_dump(mode="json"))
        data.update(plane_index="new", shown="{}", **{field: value})
        monkeypatch.setattr(
            pvplanes, "config_entry_change", lambda *args: pytest.fail("unexpected write")
        )
        language = wizard.LANGUAGE.set("de")
        try:
            status, saved = pvplanes.save_plane("localhost", 8503, data)
        finally:
            wizard.LANGUAGE.reset(language)
        assert not saved
        html = to_xml(status)
        assert expected in html
        assert "could not convert" not in html

    def test_update_preserves_all_advanced_values(self, monkeypatch: pytest.MonkeyPatch) -> None:
        original = PVForecastPlaneSetting(
            name="West",
            peakpower=3.5,
            measurement_key="pv-west-w",
            learning_guard_key="battery-soc",
            learning_guard_max=90,
            userhorizon=[1.0, 2.0],
            inverter_paco=3000,
        ).model_dump(mode="json")
        data = _plane_form_data(original)
        data.update(plane_index="0", shown=json.dumps(original), peakpower="4.25")
        calls: list[dict[str, Any]] = []

        def change(host: str, port: int, payload: dict[str, Any]) -> None:
            calls.append(payload)
            pvplanes.config_update_latest[PV_PLANES] = {"error": None}

        monkeypatch.setattr(pvplanes, "config_entry_change", change)
        _, saved = pvplanes.save_plane("localhost", 8503, data)
        assert saved
        assert json.loads(calls[0]["entry"]) == original
        result = json.loads(calls[0]["change"])
        assert result == {**original, "peakpower": 4.25}
        assert calls[0]["action"] == "change_entry"

    def test_invalid_input_never_writes(self, monkeypatch: pytest.MonkeyPatch) -> None:
        original = PVForecastPlaneSetting().model_dump(mode="json")
        data = _plane_form_data(original)
        data.update(plane_index="0", shown=json.dumps(original), surface_azimuth="361")
        monkeypatch.setattr(
            pvplanes, "config_entry_change", lambda *args: pytest.fail("unexpected write")
        )
        status, saved = pvplanes.save_plane("localhost", 8503, data)
        assert not saved
        assert "Could not save" in to_xml(status)


class TestSubmittedPlane:
    """Conversion of the values shown in a plane form."""

    @pytest.mark.parametrize("horizon", ["10,5, 20,5", "10,5,20,5"])
    def test_ambiguous_horizons_are_rejected(self, horizon: str) -> None:
        with pytest.raises(ValueError, match="semicolons"):
            pvplanes._submitted_plane({"userhorizon": horizon})

    def test_horizon_accepts_both_decimal_styles(self) -> None:
        data = _plane_form_data(PVForecastPlaneSetting().model_dump(mode="json"))
        data["userhorizon"] = "10,5; 20.25;30"
        assert pvplanes._submitted_plane(data)["userhorizon"] == [10.5, 20.25, 30]

    def test_unchanged_empty_horizon_and_whitespace_survive(self) -> None:
        original = PVForecastPlaneSetting(name="  roof  ", userhorizon=[]).model_dump(mode="json")
        data = _plane_form_data(original)
        data["shown"] = json.dumps(original)
        assert pvplanes._submitted_plane(data) == original

    def test_text_keeps_line_breaks_and_new_text_is_stripped(self) -> None:
        original = PVForecastPlaneSetting(name="roof\nwest").model_dump(mode="json")
        data = _plane_form_data(original)
        data.update(shown=json.dumps(original), name="roofwest", measurement_key=" pv-west-w ")
        expected = {**original, "measurement_key": "pv-west-w"}
        assert pvplanes._submitted_plane(data) == expected

    def test_whole_numbers_as_browsers_accept_them(self) -> None:
        data = _plane_form_data(PVForecastPlaneSetting().model_dump(mode="json"))
        data.update(shown="{}", inverter_paco="8e3", modules_per_string="10.0")
        plane = pvplanes._submitted_plane(data)
        assert (plane["inverter_paco"], plane["modules_per_string"]) == (8000, 10)


class TestWizardPVOutage:
    """PV form recovery when EOS cannot be reached."""

    @pytest.mark.parametrize("index", ["new", "0"])
    def test_restoring_a_draft_keeps_its_original_index_and_uncertainty(
        self, monkeypatch: pytest.MonkeyPatch, config: dict[str, Any], index: str
    ) -> None:
        plane = PVForecastPlaneSetting(name="Existing").model_dump(mode="json")
        config["pvforecast"].update(provider="PVForecastAkkudoktor", planes=[plane])
        monkeypatch.setattr(wizard, "get_config", lambda *args: config)
        monkeypatch.setattr(wizard, "get_readiness", lambda *args: None)
        monkeypatch.setattr(
            pvplanes, "config_entry_change", lambda *args: pytest.fail("unexpected write")
        )
        data: dict[str, Any] = dict(_plane_form_data({**plane, "name": "Draft"}))
        data.update(
            wizard_step="pv",
            action="restore_pv_plane",
            plane_index=index,
            shown=json.dumps(plane),
            unconfirmed=json.dumps([plane, 1]),
        )
        html = to_xml(Wizard("localhost", 8503, data))
        form = BeautifulSoup(html, "html.parser").select_one('form[data-pv-draft-form="true"]')
        assert form is not None
        index_field = form.select_one('[name="plane_index"]')
        unconfirmed_field = form.select_one('[name="unconfirmed"]')
        name_field = form.select_one('[name="name"]')
        assert index_field is not None and index_field["value"] == index
        assert unconfirmed_field is not None
        assert json.loads(str(unconfirmed_field["value"])) == [plane, 1]
        assert name_field is not None and name_field["value"] == "Draft"
        assert "Check the current planes" in form.get_text()
        assert "Discard draft" in form.get_text()

    @pytest.mark.parametrize(
        ("index", "current", "text", "kept"),
        [
            ("new", [], "may have succeeded", True),
            ("new", ["old", "draft"], "Plane 2 has the values you sent", True),
            ("0", ["old"], "may have succeeded", True),
            ("0", ["draft"], "already has these values", False),
            ("0", ["other", "draft"], "Plane 2 has the values you sent", True),
        ],
    )
    def test_checking_a_draft_without_a_server_reply(
        self, index: str, current: list[str], text: str, kept: bool
    ) -> None:
        """The browser lost the answer, so only the entries tell which plane was sent."""

        def plane(name: str) -> dict[str, Any]:
            return PVForecastPlaneSetting(name=name).model_dump(mode="json")

        data: dict[str, Any] = dict(_plane_form_data(plane("draft")))
        data.update(plane_index=index, shown=json.dumps(plane("old")), unconfirmed="pending")
        message, draft = pvplanes.check_planes([plane(name) for name in current], data)
        assert text in to_xml(message)
        assert (draft is not None) == kept
        assert draft is None or draft["unconfirmed"] == ""

    def test_check_uses_original_lost_save_after_editing_the_draft(self) -> None:
        stored = PVForecastPlaneSetting(name="Sent").model_dump(mode="json")
        edited = PVForecastPlaneSetting(name="Edited").model_dump(mode="json")
        data: dict[str, Any] = dict(_plane_form_data(edited))
        data.update(plane_index="new", unconfirmed=json.dumps({"form": _plane_form_data(stored)}))
        message, draft = pvplanes.check_planes([stored], data)
        assert "Plane 1 has the values of your earlier save" in to_xml(message)
        assert draft is not None
        assert draft["name"] == "Edited"
        # The draft now changes the stored plane and does not add another one
        assert (draft["plane_index"], json.loads(draft["shown"])) == ("0", stored)
        assert draft["unconfirmed"] == ""

    @pytest.mark.parametrize("index", ["new", "1"])
    @pytest.mark.parametrize("stored", [False, True])
    def test_check_counts_the_planes_equal_to_a_lost_save(self, index: str, stored: bool) -> None:
        """Plane 1 had the sent values before the save, so only another one proves the save."""
        sent, old, edited = (
            PVForecastPlaneSetting(name=name).model_dump(mode="json")
            for name in ("Sent", "Old", "Edited")
        )
        known = [sent, old]
        planes = [sent, old, sent] if stored else known
        original = {**_plane_form_data(sent), "known": json.dumps(known)}
        data: dict[str, Any] = dict(_plane_form_data(edited))
        data.update(
            plane_index=index, shown=json.dumps(old), unconfirmed=json.dumps({"form": original})
        )
        message, draft = pvplanes.check_planes(planes, data)
        assert ("the values of your earlier save" in to_xml(message)) == stored
        assert draft is not None and draft["plane_index"] == ("2" if stored else index)

    @pytest.mark.parametrize(
        ("change", "empty"),
        [
            ({"action": "add_entry", "key": "pvforecast.planes", "entry": "{}"}, []),
            (
                {
                    "action": "add_entry",
                    "key": "devices.batteries",
                    "entry_key": "a",
                    "entry": "{}",
                },
                {},
            ),
        ],
    )
    def test_null_group_is_returned_as_the_right_empty_container(
        self, monkeypatch: pytest.MonkeyPatch, change: dict[str, str], empty: Any
    ) -> None:
        response = requests.Response()
        response.status_code = 200
        response._content = b"null"
        response.headers["ETag"] = '"before"'
        monkeypatch.setattr(requests, "get", lambda *args, **kwargs: response)

        def fail(*args: Any, **kwargs: Any) -> None:
            raise requests.exceptions.ReadTimeout("timed out")

        monkeypatch.setattr(requests, "put", fail)
        assert configuration.config_entry_change("localhost", 8503, change) == empty

    @pytest.mark.parametrize("error", ["EOS unavailable", None])
    def test_only_a_failed_save_keeps_the_form_when_eos_cannot_be_read(
        self, monkeypatch: pytest.MonkeyPatch, error: str | None
    ) -> None:
        original = PVForecastPlaneSetting(name="Unsaved unique roof").model_dump(mode="json")
        data = _plane_form_data(original)
        data.update(wizard_step="pv", action="save_pv_plane", plane_index="new", shown="{}")

        def fail(host: str, port: int, change: dict[str, Any]) -> None:
            pvplanes.config_update_latest[PV_PLANES] = {"error": error}

        monkeypatch.setattr(pvplanes, "config_entry_change", fail)
        monkeypatch.setattr(wizard, "get_config", lambda *args: None)
        html = to_xml(wizard.Wizard("localhost", 8503, data))
        assert "Can not read the configuration" in html
        for text in ("Unsaved unique roof", "EOS unavailable", "check the current planes"):
            assert (text in html) == (error is not None)
        assert ("PV plane saved." in html) == (error is None)

    @pytest.mark.parametrize(
        ("index", "stored", "name", "expected"),
        [
            ("new", True, "Roof", ["Roof", "Roof"]),
            ("new", True, "Garage", ["Roof", "Roof"]),
            ("new", False, "Roof", ["Roof"]),
            ("0", True, "Garage", ["Roof"]),
            ("0", False, "Garage", ["Roof"]),
        ],
    )
    def test_plane_is_stored_once_after_a_lost_answer(
        self,
        monkeypatch: pytest.MonkeyPatch,
        index: str,
        stored: bool,
        name: str,
        expected: list[str],
    ) -> None:
        """An unanswered save cannot be repeated without checking the current planes."""
        roof = PVForecastPlaneSetting(name="Roof").model_dump(mode="json")
        # To add: an identical plane exists before. To edit: the first save changes the tilt.
        shown = roof if index == "new" else {**roof, "surface_tilt": 10.0}
        planes = [shown]
        online = False

        def answer() -> Mock:
            return Mock(status_code=200, headers={"ETag": "1"}, json=lambda: list(planes))

        def put(url: str, json: list[dict[str, Any]], **kwargs: Any) -> Mock:
            if online or stored:
                planes[:] = json
            if not online:
                raise wizard.requests.exceptions.ReadTimeout("no answer")
            return answer()

        monkeypatch.setattr(configuration.requests, "get", lambda *args, **kwargs: answer())
        monkeypatch.setattr(configuration.requests, "put", put)
        monkeypatch.setattr(wizard, "get_config", lambda *args: None)
        data: dict[str, Any] = dict(_plane_form_data(roof))
        data.update(wizard_step="pv", action="save_pv_plane", plane_index=index)
        data["shown"] = "{}" if index == "new" else json.dumps(shown)
        draft = BeautifulSoup(to_xml(Wizard("localhost", 8503, dict(data))), "html.parser")
        data |= {str(field["name"]): field["value"] for field in draft.select("input[type=hidden]")}
        online = True
        html = to_xml(Wizard("localhost", 8503, {**data, "name": name}))
        assert "The save result is unknown." in html
        assert [plane["name"] for plane in planes] == expected

    @pytest.mark.parametrize(
        ("index", "current", "title", "text", "saved"),
        [
            ("new", ["old"], "Add PV plane", "No additional matching plane", ["old", "draft"]),
            ("new", ["old", "sent"], "2: sent", "Plane 2 has the values of your", ["old", "draft"]),
            ("0", ["old"], "1: old", "Your entries are kept", ["draft"]),
            ("0", ["sent"], "1: sent", "Your entries are kept", ["draft"]),
            ("0", ["draft"], None, "already has these values", None),
            ("0", ["other"], "Recover unsaved plane as new", "was changed", ["other", "draft"]),
            ("0", [], "Recover unsaved plane as new", "was changed", ["draft"]),
            # Another plane was deleted meanwhile: the changed plane has another number
            ("1", ["sent"], "1: sent", "Plane 1 has the values of your", ["draft"]),
        ],
    )
    def test_checking_the_planes_keeps_the_draft_of_an_uncertain_save(
        self,
        monkeypatch: pytest.MonkeyPatch,
        index: str,
        current: list[str],
        title: str | None,
        text: str,
        saved: list[str] | None,
    ) -> None:
        """The name was edited again after the save: the draft differs from the plane sent."""

        def plane(name: str) -> dict[str, Any]:
            return PVForecastPlaneSetting(name=name).model_dump(mode="json")

        planes = [plane(name) for name in current]

        def put(url: str, json: list[dict[str, Any]], **kwargs: Any) -> Mock:
            planes[:] = json
            return Mock(status_code=200, json=lambda: {"pvforecast": {"planes": planes}})

        monkeypatch.setattr(
            configuration.requests,
            "get",
            lambda *args, **kwargs: Mock(
                status_code=200, headers={"ETag": "1"}, json=lambda: list(planes)
            ),
        )
        monkeypatch.setattr(configuration.requests, "put", put)
        monkeypatch.setattr(wizard, "get_readiness", lambda *args: None)
        online = False
        monkeypatch.setattr(
            wizard,
            "get_config",
            lambda *args: (
                {"pvforecast": {"provider": "PVForecastAkkudoktor", "planes": list(planes)}}
                if online
                else None
            ),
        )
        data: dict[str, Any] = dict(_plane_form_data(plane("draft")))
        data.update(wizard_step="pv", action="check_pv_planes", plane_index=index)
        data["shown"] = "{}" if index == "new" else json.dumps(plane("old"))
        data["unconfirmed"] = json.dumps([plane("sent"), 0])

        # Without the planes, the save stays uncertain
        page = BeautifulSoup(to_xml(Wizard("localhost", 8503, dict(data))), "html.parser")
        assert page.select_one("input[name=unconfirmed]") is not None
        online = True
        page = BeautifulSoup(to_xml(Wizard("localhost", 8503, dict(data))), "html.parser")
        assert text in page.get_text()
        form = page.select_one("details[open] > form")
        assert page.select_one("input[name=unconfirmed]") is None
        assert "check_pv_planes" not in str(page)
        if saved is None:
            assert form is None
            return
        assert form is not None and form.parent is not None
        summary = form.parent.select_one("summary")
        assert summary is not None and title is not None and title in summary.get_text()
        name = form.select_one("input[name=name]")
        assert name is not None and name["value"] == "draft"
        data |= {str(field["name"]): field["value"] for field in form.select("input[type=hidden]")}
        html = to_xml(Wizard("localhost", 8503, {**data, "unconfirmed": ""}))
        assert "PV plane saved." in html
        assert [entry["name"] for entry in planes] == saved

    @pytest.mark.parametrize(
        ("stored", "text"),
        [(1, "No additional matching plane"), (2, "Plane 2 has the values you sent")],
    )
    def test_an_equal_plane_from_before_is_not_the_one_sent(self, stored: int, text: str) -> None:
        plane = PVForecastPlaneSetting().model_dump(mode="json")
        data: dict[str, Any] = dict(_plane_form_data(plane))
        data.update(plane_index="new", shown="{}", unconfirmed=json.dumps([plane, 1]))
        message, draft = pvplanes.check_planes([plane] * stored, data)
        assert text in to_xml(message)
        if stored == 1:
            assert "may still have succeeded" in to_xml(message)
        assert draft is not None

        # The browser keeps the draft. A check after a reload gives the same answer.
        html = to_xml(pvplanes.PVPlanesEditor([plane] * stored, message, draft))
        field = BeautifulSoup(html, "html.parser").select_one("input[name=submission]")
        assert field is not None
        again, second = pvplanes.check_planes(
            [plane] * stored, {**draft, "unconfirmed": str(field["value"])}
        )
        assert to_xml(again) == to_xml(message)
        assert second == draft

    def test_checking_the_planes_keeps_an_invalid_draft(self) -> None:
        plane = PVForecastPlaneSetting().model_dump(mode="json")
        data: dict[str, Any] = dict(_plane_form_data(plane))
        data.update(plane_index="0", shown=json.dumps(plane), surface_tilt="100")
        data["unconfirmed"] = json.dumps([{**plane, "name": "sent"}, 0])
        message, draft = pvplanes.check_planes([plane], data)
        assert "Your entries are kept" in to_xml(message)
        assert draft is not None and draft["surface_tilt"] == "100"

    def test_identical_concurrent_plane_is_not_replaced_or_duplicated(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A matching plane does not prove that the earlier unanswered write succeeded."""
        plane = PVForecastPlaneSetting(name="Roof").model_dump(mode="json")
        data: dict[str, Any] = dict(_plane_form_data(plane))
        data.update(plane_index="new", shown="{}", unconfirmed=json.dumps([plane, 0]))
        writes: list[dict[str, Any]] = []
        monkeypatch.setattr(pvplanes, "config_entry_change", lambda *args: writes.append(args[2]))
        message, saved = pvplanes.save_plane("localhost", 8503, data)
        assert not saved
        assert not writes
        assert "The save result is unknown." in to_xml(message)
        html = to_xml(pvplanes.PVPlanesEditor([plane], message, data))
        assert "PV plane saved." not in html
        assert BeautifulSoup(html, "html.parser").find("button", disabled=True) is not None

    @pytest.mark.parametrize(
        "reply", ["invalid_json", "empty_object", "null", "partial", "wrong_type", "server_error"]
    )
    def test_unreliable_response_is_treated_as_an_uncertain_save(
        self, monkeypatch: pytest.MonkeyPatch, reply: str
    ) -> None:
        plane = PVForecastPlaneSetting(name="Roof").model_dump(mode="json")
        before = [plane]  # An equal plane exists already
        get = Mock(status_code=200, headers={"ETag": '"before"'}, json=lambda: before)
        put = Mock(status_code=200)
        if reply == "server_error":
            put.status_code = 500
            put.raise_for_status.side_effect = requests.exceptions.HTTPError("server error")
        elif reply == "invalid_json":
            put.json.side_effect = ValueError("invalid JSON")
        elif reply == "partial":
            put.json.return_value = {"pvforecast": {}}
        elif reply == "wrong_type":
            put.json.return_value = {"pvforecast": {"planes": {}}}
        else:
            put.json.return_value = {} if reply == "empty_object" else None
        monkeypatch.setattr(configuration.requests, "get", lambda *args, **kwargs: get)
        monkeypatch.setattr(configuration.requests, "put", lambda *args, **kwargs: put)
        data: dict[str, Any] = dict(_plane_form_data(plane))
        data.update(plane_index="new", shown="{}")
        message, saved = pvplanes.save_plane("localhost", 8503, data)
        assert not saved
        assert json.loads(data["unconfirmed"]) == [plane, 1]
        assert "may have succeeded" in to_xml(message)

    def test_a_server_error_before_the_write_is_not_an_uncertain_save(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        response = requests.Response()
        response.status_code = 503
        response._content = b'{"detail": "EOS is starting"}'
        put = Mock()
        monkeypatch.setattr(configuration.requests, "get", lambda *args, **kwargs: response)
        monkeypatch.setattr(configuration.requests, "put", put)
        data: dict[str, Any] = dict(
            _plane_form_data(PVForecastPlaneSetting().model_dump(mode="json"))
        )
        data.update(plane_index="new", shown="{}")
        message, saved = pvplanes.save_plane("localhost", 8503, data)
        assert not saved
        assert "unconfirmed" not in data
        assert "EOS is starting" in to_xml(message)
        put.assert_not_called()

    def test_wrong_group_type_is_rejected_before_writing(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        get = Mock(status_code=200, headers={"ETag": '"before"'}, json=lambda: {})
        put = Mock()
        monkeypatch.setattr(configuration.requests, "get", lambda *args, **kwargs: get)
        monkeypatch.setattr(configuration.requests, "put", put)
        data: dict[str, Any] = dict(
            _plane_form_data(PVForecastPlaneSetting().model_dump(mode="json"))
        )
        data.update(plane_index="new", shown="{}")
        _, saved = pvplanes.save_plane("localhost", 8503, data)
        assert not saved
        put.assert_not_called()


class TestDeletePlane:
    """Result of a deletion in the PV plane editor."""

    @pytest.mark.parametrize(
        ("error", "expected"), [(None, "PV plane deleted."), ("changed meanwhile",) * 2]
    )
    def test_result_is_shown(
        self,
        monkeypatch: pytest.MonkeyPatch,
        config: dict[str, Any],
        error: str | None,
        expected: str,
    ) -> None:
        config["pvforecast"].update(provider="PVForecastAkkudoktor", planes=[])
        monkeypatch.setattr(wizard, "get_config", lambda *args: config)
        monkeypatch.setattr(wizard, "get_readiness", lambda *args: None)
        monkeypatch.setattr(wizard, "config_entry_change", lambda *args: None)
        monkeypatch.setitem(wizard.config_update_latest, PV_PLANES, {"error": error})
        data = {"wizard_step": "pv", "action": "delete_entry", "key": PV_PLANES}
        html = to_xml(Wizard("localhost", 8503, data))
        expert = BeautifulSoup(html, "html.parser").find("summary", string="Expert configuration")
        assert expert is not None
        assert expert.parent is not None and expert.parent.has_attr("open")
        editor = html.split("Expert configuration")[0]
        assert expected in editor
        assert ("PV plane deleted." in editor) == (error is None)


class TestPeakpowerHelper:
    """Peak power of a plane from its modules."""

    @pytest.mark.parametrize(
        ("modules", "module_power", "expected"),
        [
            ("4", "500", 2.0),
            ("3", "445", 1.335),
            (20, 430.5, 8.61),
            ("2", "445,5", 0.891),
        ],
    )
    def test_peakpower_from_modules(self, modules, module_power, expected):
        assert peakpower_from_modules(modules, module_power) == expected

    @pytest.mark.parametrize(
        ("modules", "module_power"),
        [("", "500"), ("4", ""), ("0", "500"), ("2.5", "500"), ("4", "-1"), ("4", "5000")],
    )
    def test_peakpower_from_modules_invalid(self, modules, module_power):
        with pytest.raises(ValueError):
            peakpower_from_modules(modules, module_power)

    @pytest.fixture
    def eos(self, monkeypatch, config) -> dict[str, list]:
        """Replace the access to the EOS server; records the changes."""
        calls: dict[str, list] = {"change": []}

        def change(eos_host, eos_port, data):
            calls["change"].append(data)
            wizard.config_update_latest[data["key"]] = {"error": None, "value": "", "open": True}

        monkeypatch.setattr(wizard, "get_config", lambda eos_host, eos_port: config)
        monkeypatch.setattr(wizard, "get_readiness", lambda eos_host, eos_port: None)
        monkeypatch.setattr(wizard, "config_entry_change", change)
        monkeypatch.delitem(wizard.config_update_latest, "pvforecast.planes", raising=False)
        return calls

    def test_shown_with_the_planes(self, eos, config):
        config["pvforecast"]["provider"] = "PVForecastAkkudoktor"
        config["pvforecast"]["planes"] = [
            {"name": "West", "surface_azimuth": 270.0, "surface_tilt": 40.0},
            {"name": "East", "surface_azimuth": 90.0, "surface_tilt": 25.0},
        ]
        html = to_xml(Wizard("localhost", 8503, {"wizard_step": "pv"}))
        assert "Peak power from modules" in html
        assert 'id="wizard-peakpower-set"' in html
        assert "1: West" in html
        assert "2: East" in html

    def test_asks_for_a_plane_first(self, eos, config):
        config["pvforecast"]["provider"] = "PVForecastAkkudoktor"
        config["pvforecast"]["planes"] = None
        html = to_xml(Wizard("localhost", 8503, {"wizard_step": "pv"}))
        assert "Add a plane in pvforecast.planes first" in html
        assert 'id="wizard-peakpower-set"' not in html

    def test_not_shown_without_planes_provider(self, eos, config):
        config["pvforecast"]["provider"] = "PVForecastSolcast"
        config["pvforecast"]["planes"] = [{"name": "West"}]
        html = to_xml(Wizard("localhost", 8503, {"wizard_step": "pv"}))
        assert 'id="wizard-peakpower-set"' not in html

    def test_not_shown_for_a_provider_without_peakpower(self, eos, config):
        config["pvforecast"]["provider"] = "PVForecastPVLib"
        config["pvforecast"]["planes"] = [{"name": "West"}]
        html = to_xml(Wizard("localhost", 8503, {"wizard_step": "pv"}))
        assert "pvforecast.planes" in html
        assert 'id="wizard-peakpower-set"' not in html

    def test_form_through_ingress(self, eos, config):
        """Send the form without multipart encoding, like the location search."""
        config["pvforecast"]["provider"] = "PVForecastAkkudoktor"
        config["pvforecast"]["planes"] = [{"name": "West"}]
        html = to_xml(Wizard("localhost", 8503, {"wizard_step": "pv"}))
        button = BeautifulSoup(html, "html.parser").select_one("#wizard-peakpower-set")
        assert button is not None
        form = button.find_parent("form")
        assert form is not None
        assert form["enctype"] == "application/x-www-form-urlencoded"
        wizard_page = form.find_parent(id="wizard")
        assert wizard_page is not None
        assert json.loads(str(wizard_page["hx-vals"]))["wizard_step"] == "pv"

    def test_invalid_input_sets_nothing(self, eos, config):
        config["pvforecast"]["provider"] = "PVForecastAkkudoktor"
        config["pvforecast"]["planes"] = [{"name": "West"}]
        data = {
            "wizard_step": "pv",
            "action": "peakpower_from_modules",
            "plane": "0",
            "shown": '[{"name": "West"}]',
            "modules": "0",
            "module_power": "500",
        }
        html = to_xml(Wizard("localhost", 8503, data))
        assert eos["change"] == []
        assert "at least 1" in html

    def test_texts_in_german(self, eos, config):
        config["pvforecast"]["provider"] = "PVForecastAkkudoktor"
        config["pvforecast"]["planes"] = [{"name": "West"}]
        data = {
            "wizard_step": "pv",
            "wizard_language": "de",
            "action": "peakpower_from_modules",
            "plane": "0",
            "shown": '[{"name": "West"}]',
            "modules": "1",
            "module_power": "500",
        }
        html = to_xml(Wizard("localhost", 8503, data))
        assert "Leistung aus den Modulen" in html
        assert "pvforecast.planes.0.peakpower auf 0.5 kW gesetzt." in html

    @pytest.mark.parametrize("shown", ["", "[]", "no json"])
    def test_a_form_without_the_plane_sets_nothing(self, eos, config, shown):
        config["pvforecast"]["provider"] = "PVForecastAkkudoktor"
        config["pvforecast"]["planes"] = [{"name": "West"}]
        data = {
            "wizard_step": "pv",
            "action": "peakpower_from_modules",
            "plane": "0",
            "shown": shown,
            "modules": "3",
            "module_power": "500",
        }
        html = to_xml(Wizard("localhost", 8503, data))
        assert eos["change"] == []
        assert "Select a plane." in html

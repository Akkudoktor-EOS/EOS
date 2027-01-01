"""EOSdash adds and deletes one entry of a group without losing changes made elsewhere."""

import json
import re
from typing import Any, Callable

import pytest
import requests
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient
from fasthtml.common import to_xml

from akkudoktoreos.config.config import ConfigEOS
from akkudoktoreos.devices.settings.batterysettings import BatteriesCommonSettings
from akkudoktoreos.server.dash import components, configuration, prediction, wizard
from akkudoktoreos.server.dash.itemscard import _delete_control as item_delete_control
from akkudoktoreos.server.dash.mapcard import _add_control as map_add_control
from akkudoktoreos.server.dash.mapcard import _delete_control as map_delete_control
from akkudoktoreos.server.eos import app

BATTERY: dict[str, Any] = {"device_id": "bat1", "min_soc_percentage": 10}
PLANE_A: dict[str, Any] = {"surface_tilt": 30.0, "surface_azimuth": 180.0, "peakpower": 5.0}
PLANE_B: dict[str, Any] = {"surface_tilt": 45.0, "surface_azimuth": 90.0, "peakpower": 3.0}
PLANE_C: dict[str, Any] = {"surface_tilt": 10.0, "surface_azimuth": 270.0, "peakpower": 1.0}


def battery(device_id: str) -> dict[str, Any]:
    return {**BATTERY, "device_id": device_id}


@pytest.fixture
def eos(config_eos: ConfigEOS) -> TestClient:
    """EOS in this process, with one battery and two planes."""
    http = TestClient(app)
    assert http.put("/v1/config/devices/batteries", json={"bat1": battery("bat1")}).status_code == 200
    assert http.put("/v1/config/pvforecast/planes", json=[PLANE_A, PLANE_B]).status_code == 200
    return http


def _response(answer: Any) -> requests.Response:
    """The answer of the in-process EOS as a response of ``requests``."""
    response = requests.Response()
    response.status_code = answer.status_code
    response._content = answer.content
    response.headers.update(answer.headers)
    response.url = str(answer.url)
    return response


@pytest.fixture
def dashboard(
    eos: TestClient, monkeypatch: pytest.MonkeyPatch
) -> Callable[[dict[str, Any]], dict[str, Any]]:
    """EOSdash talking to the in-process EOS: returns the remembered result of a change."""

    def path(url: str) -> str:
        return "/" + url.split("/", 3)[3]

    def get(url: str, timeout: float) -> requests.Response:
        return _response(eos.get(path(url)))

    def put(url: str, json: Any, timeout: float, headers: Any = None) -> requests.Response:
        sent.append(json)
        return _response(eos.put(path(url), json=json, headers=headers or {}))

    sent: list[Any] = []

    monkeypatch.setattr(configuration.requests, "get", get)
    monkeypatch.setattr(configuration.requests, "put", put)
    monkeypatch.setattr(configuration, "config_update_latest", {})

    def change(data: dict[str, Any]) -> dict[str, Any]:
        configuration.config_entry_change("localhost", 8503, data)
        return dict(configuration.config_update_latest[data["key"]])

    change.sent = sent  # type: ignore[attr-defined]
    return change


@pytest.fixture
def update(
    dashboard: Callable[[dict[str, Any]], dict[str, Any]],
) -> Callable[[dict[str, Any]], dict[str, Any]]:
    """EOSdash setting a whole value, as its list, map and time window forms do."""

    def change(data: dict[str, Any]) -> dict[str, Any]:
        configuration.config_update("localhost", 8503, data)
        return dict(configuration.config_update_latest[data["key"]])

    change.sent = dashboard.sent  # type: ignore[attr-defined]
    return change


def shown(eos: TestClient, key: str) -> str:
    """The value of a configuration key as the configuration page shows it to its forms."""
    return json.dumps(configuration.get_nested_value(eos.get("/v1/config").json(), key.split(".")))


def batteries(eos: TestClient) -> list[str]:
    return sorted(eos.get("/v1/config/devices/batteries").json())


def planes(eos: TestClient) -> list[dict[str, Any]]:
    return [
        {key: plane[key] for key in PLANE_A} for plane in eos.get("/v1/config/pvforecast/planes").json()
    ]


def put_elsewhere(eos: TestClient, path: str, value: Any) -> None:
    """A change in another browser tab, the wizard or a REST client."""
    assert eos.put(f"/v1/config/{path}", json=value).status_code == 200


class TestEntryOfAMap:
    def test_adding_keeps_an_entry_added_elsewhere_meanwhile(self, eos, dashboard) -> None:
        # The page shows bat1 only; meanwhile bat2 is added elsewhere.
        put_elsewhere(eos, "devices/batteries", {"bat1": battery("bat1"), "bat2": battery("bat2")})

        result = dashboard(
            {
                "action": "add_entry",
                "key": "devices.batteries",
                "entry_key": "bat3",
                "entry": json.dumps(battery("bat3")),
            }
        )

        assert result["error"] is None
        assert batteries(eos) == ["bat1", "bat2", "bat3"]

    def test_deleting_keeps_an_entry_added_elsewhere_meanwhile(self, eos, dashboard) -> None:
        put_elsewhere(eos, "devices/batteries", {"bat1": battery("bat1"), "bat2": battery("bat2")})

        result = dashboard(
            {"action": "delete_entry", "key": "devices.batteries", "entry_key": "bat1"}
        )

        assert result["error"] is None
        assert batteries(eos) == ["bat2"]

    def test_a_new_vehicle_gets_the_vehicle_default(self, eos, dashboard) -> None:
        name = "devices.electric_vehicles"
        control = to_xml(map_add_control(name, BatteriesCommonSettings, "ev", "rw"))
        button = BeautifulSoup(control, "html.parser").select_one("button[hx-vals]")
        assert button is not None
        sent = re.search(r"const defaults = (\{.*\});", str(button["hx-vals"]))
        assert sent is not None
        entry = {**json.loads(sent[1]), "device_id": "car"}

        result = dashboard(
            {"action": "add_entry", "key": name, "entry_key": "car", "entry": json.dumps(entry)}
        )

        assert result["error"] is None
        car = eos.get("/v1/config/devices/electric_vehicles/car").json()
        assert car["battery_profile"] == "generic-ev"

    def test_deleting_an_entry_deleted_elsewhere_sends_nothing(self, eos, dashboard) -> None:
        put_elsewhere(eos, "devices/batteries", {"bat2": battery("bat2")})

        result = dashboard(
            {"action": "delete_entry", "key": "devices.batteries", "entry_key": "bat1"}
        )

        assert "not there any more" in str(result["error"])
        assert dashboard.sent == []
        assert batteries(eos) == ["bat2"]

    def test_an_entry_without_a_name_is_refused(self, eos, dashboard) -> None:
        result = dashboard(
            {"action": "add_entry", "key": "devices.batteries", "entry_key": "", "entry": "{}"}
        )

        assert "name of the entry is missing" in str(result["error"])
        assert batteries(eos) == ["bat1"]

    def test_the_delete_control_does_not_carry_the_group_as_shown(self) -> None:
        # Sending the group as shown would drop every entry added after the page was shown.
        control = str(map_delete_control("devices.batteries", "bat1"))

        assert '"delete_entry"' in control and "bat1" in control
        assert "min_soc_percentage" not in control


class TestItemOfAList:
    def test_adding_keeps_an_item_added_elsewhere_meanwhile(self, eos, dashboard) -> None:
        put_elsewhere(eos, "pvforecast/planes", [PLANE_A, PLANE_B, PLANE_C])

        result = dashboard(
            {"action": "add_entry", "key": "pvforecast.planes", "entry": json.dumps(PLANE_A)}
        )

        assert result["error"] is None
        assert planes(eos) == [PLANE_A, PLANE_B, PLANE_C, PLANE_A]

    @pytest.mark.parametrize(
        "elsewhere",
        [
            pytest.param([PLANE_C, PLANE_A, PLANE_B], id="inserted-before"),
            pytest.param([PLANE_B], id="deleted-before"),
        ],
    )
    def test_a_moved_item_is_not_deleted_by_its_former_position(
        self, eos, dashboard, elsewhere: list[dict[str, Any]]
    ) -> None:
        shown = eos.get("/v1/config/pvforecast/planes").json()  # the page shows [A, B]
        put_elsewhere(eos, "pvforecast/planes", elsewhere)
        current = planes(eos)

        # The user deletes B, shown at index 1.
        result = dashboard(
            {
                "action": "delete_entry",
                "key": "pvforecast.planes",
                "entry_key": "1",
                "entry": json.dumps(shown[1]),
            }
        )

        assert "changed meanwhile" in str(result["error"])
        assert planes(eos) == current

    def test_the_item_still_at_its_position_is_deleted(self, eos, dashboard) -> None:
        shown = eos.get("/v1/config/pvforecast/planes").json()

        result = dashboard(
            {
                "action": "delete_entry",
                "key": "pvforecast.planes",
                "entry_key": "0",
                "entry": json.dumps(shown[0]),
            }
        )

        assert result["error"] is None
        assert planes(eos) == [PLANE_B]

    def test_the_delete_control_does_not_carry_the_list_as_shown(self) -> None:
        control = str(item_delete_control("pvforecast.planes", [PLANE_A, PLANE_B], 1))

        assert '"delete_entry"' in control
        assert "180.0" not in control  # nothing of plane A


class TestPrecondition:
    def test_the_value_read_has_an_entity_tag_that_changes_with_it(self, eos) -> None:
        before = eos.get("/v1/config/devices/batteries").headers["ETag"]
        put_elsewhere(eos, "devices/batteries", {"bat2": battery("bat2")})

        assert eos.get("/v1/config/devices/batteries").headers["ETag"] != before

    def test_a_change_with_the_current_tag_is_made(self, eos) -> None:
        tag = eos.get("/v1/config/devices/batteries").headers["ETag"]

        answer = eos.put(
            "/v1/config/devices/batteries",
            json={"bat2": battery("bat2")},
            headers={"If-Match": tag},
        )

        assert answer.status_code == 200
        assert batteries(eos) == ["bat2"]

    def test_a_change_after_another_one_is_refused_and_changes_nothing(self, eos) -> None:
        tag = eos.get("/v1/config/devices/batteries").headers["ETag"]
        put_elsewhere(eos, "devices/batteries", {"bat1": battery("bat1"), "bat2": battery("bat2")})

        answer = eos.put(
            "/v1/config/devices/batteries",
            json={"bat3": battery("bat3")},
            headers={"If-Match": tag},
        )

        assert answer.status_code == 412
        assert answer.json()["title"] == "Configuration changed meanwhile"
        assert batteries(eos) == ["bat1", "bat2"]

    def test_any_tag_and_no_tag_change_as_before(self, eos) -> None:
        assert eos.put(
            "/v1/config/devices/batteries",
            json={"bat2": battery("bat2")},
            headers={"If-Match": "*"},
        ).status_code == 200
        assert eos.put("/v1/config/devices/batteries", json={"bat3": battery("bat3")}).status_code == 200
        assert batteries(eos) == ["bat3"]

    def test_a_change_between_reading_and_writing_is_not_overwritten(
        self, eos, dashboard, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        read = configuration.requests.get

        def read_then_changed_elsewhere(url: str, timeout: float) -> requests.Response:
            response = read(url, timeout=timeout)
            put_elsewhere(
                eos, "devices/batteries", {"bat1": battery("bat1"), "bat2": battery("bat2")}
            )
            return response

        monkeypatch.setattr(configuration.requests, "get", read_then_changed_elsewhere)

        result = dashboard(
            {
                "action": "add_entry",
                "key": "devices.batteries",
                "entry_key": "bat3",
                "entry": json.dumps(battery("bat3")),
            }
        )

        assert "changed meanwhile" in str(result["error"])
        assert batteries(eos) == ["bat1", "bat2"]


class TestEdgeCases:
    def test_the_first_plane_is_added_to_a_configuration_without_planes(
        self, eos, dashboard
    ) -> None:
        put_elsewhere(eos, "pvforecast/planes", None)

        result = dashboard(
            {"action": "add_entry", "key": "pvforecast.planes", "entry": json.dumps(PLANE_A)}
        )

        assert result["error"] is None
        assert planes(eos) == [PLANE_A]

    def test_nothing_is_changed_without_an_entity_tag(
        self, eos, dashboard, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        read = configuration.requests.get

        def read_from_an_older_eos(url: str, timeout: float) -> requests.Response:
            response = read(url, timeout=timeout)
            del response.headers["ETag"]
            return response

        monkeypatch.setattr(configuration.requests, "get", read_from_an_older_eos)

        result = dashboard(
            {"action": "delete_entry", "key": "devices.batteries", "entry_key": "bat1"}
        )

        assert "can not change it safely" in str(result["error"])
        assert batteries(eos) == ["bat1"]

    def test_a_refused_change_leaves_no_stale_group_for_the_editor(
        self, eos, dashboard, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        read = configuration.requests.get

        def read_then_changed_elsewhere(url: str, timeout: float) -> requests.Response:
            response = read(url, timeout=timeout)
            put_elsewhere(eos, "devices/batteries", {"bat2": battery("bat2")})
            return response

        monkeypatch.setattr(configuration.requests, "get", read_then_changed_elsewhere)

        result = dashboard(
            {"action": "delete_entry", "key": "devices.batteries", "entry_key": "bat1"}
        )

        # The editor of the card shows the group as it is, not the refused one.
        assert result["error"] and not result["value"]

    def test_the_wizard_passes_entry_changes_on(self, monkeypatch: pytest.MonkeyPatch) -> None:
        changes: list[dict[str, Any]] = []
        monkeypatch.setattr(wizard, "config_entry_change", lambda host, port, data: changes.append(data))
        monkeypatch.setattr(wizard, "get_config", lambda host, port: {})
        data = {"wizard_step": "pv", "action": "add_entry", "key": "pvforecast.planes", "entry": "{}"}

        wizard.Wizard("localhost", 8503, data)

        assert changes == [data]


class TestEntityTag:
    def test_a_changed_secret_changes_the_tag_but_not_the_answer(self, eos) -> None:
        put_elsewhere(eos, "elecprice/tibber/access_token", "first-dummy")
        before = eos.get("/v1/config/elecprice/tibber")
        put_elsewhere(eos, "elecprice/tibber/access_token", "second-dummy")
        after = eos.get("/v1/config/elecprice/tibber")

        assert after.json() == before.json()  # masked either way
        assert after.headers["ETag"] != before.headers["ETag"]
        assert "dummy" not in after.headers["ETag"]

    def test_an_unchanged_value_keeps_its_tag(self, eos) -> None:
        first = eos.get("/v1/config/devices/batteries").headers["ETag"]

        assert eos.get("/v1/config/devices/batteries").headers["ETag"] == first

    def test_the_same_value_at_two_paths_has_two_tags(self, eos) -> None:
        # Otherwise a guess written to one secret would confirm the masked other one.
        put_elsewhere(eos, "elecprice/tibber/access_token", "same-dummy")
        put_elsewhere(eos, "load/vrm/token", "same-dummy")

        assert (
            eos.get("/v1/config/elecprice/tibber/access_token").headers["ETag"]
            != eos.get("/v1/config/load/vrm/token").headers["ETag"]
        )

    def test_the_api_documents_the_tag_and_the_refusal(self) -> None:
        operations = app.openapi()["paths"]["/v1/config/{path}"]

        assert "ETag" in operations["get"]["responses"]["200"]["headers"]
        assert "412" in operations["put"]["responses"]


LIST_KEY = "adapter.homeassistant.load_emr_entity_ids"
WINDOWS_KEY = "elecprice.elecpricefixed.elecprice_marketprice_amt_kwh.windows"
WINDOW: dict[str, Any] = {"start_time": "08:00", "duration": "PT2H", "value": 0.3}


class TestWholeValueForms:
    """The list, map and time window forms send the whole value, built from the value shown."""

    def test_a_list_changed_elsewhere_meanwhile_is_not_overwritten(self, eos, update) -> None:
        put_elsewhere(eos, LIST_KEY.replace(".", "/"), ["sensor.a"])
        page = shown(eos, LIST_KEY)
        put_elsewhere(eos, LIST_KEY.replace(".", "/"), ["sensor.a", "sensor.b"])

        result = update(
            {"action": "update", "key": LIST_KEY, "shown": page,
             "value": json.dumps(["sensor.a", "sensor.c"])}
        )

        assert "changed meanwhile" in str(result["error"])
        assert update.sent == []
        assert result["value"] == ""  # the card shows the value as it is
        assert eos.get("/v1/config/" + LIST_KEY.replace(".", "/")).json() == ["sensor.a", "sensor.b"]

    def test_a_list_as_shown_is_changed(self, eos, update) -> None:
        put_elsewhere(eos, LIST_KEY.replace(".", "/"), ["sensor.a"])

        result = update(
            {"action": "update", "key": LIST_KEY, "shown": shown(eos, LIST_KEY),
             "value": json.dumps(["sensor.a", "sensor.c"])}
        )

        assert result["error"] is None
        assert eos.get("/v1/config/" + LIST_KEY.replace(".", "/")).json() == ["sensor.a", "sensor.c"]

    def test_time_windows_as_shown_are_changed(self, eos, update) -> None:
        result = update(
            {"action": "update", "key": WINDOWS_KEY, "shown": shown(eos, WINDOWS_KEY),
             "value": json.dumps([WINDOW])}
        )

        assert result["error"] is None
        assert len(eos.get("/v1/config/" + WINDOWS_KEY.replace(".", "/")).json()) == 1

    def test_a_time_window_added_elsewhere_is_not_deleted(self, eos, update) -> None:
        page = shown(eos, WINDOWS_KEY)
        put_elsewhere(eos, WINDOWS_KEY.replace(".", "/"), [WINDOW])

        result = update(
            {"action": "update", "key": WINDOWS_KEY, "shown": page, "value": json.dumps([])}
        )

        assert "changed meanwhile" in str(result["error"])
        assert len(eos.get("/v1/config/" + WINDOWS_KEY.replace(".", "/")).json()) == 1

    def test_a_form_without_the_shown_value_sets_it_as_before(self, eos, update) -> None:
        result = update({"action": "update", "key": LIST_KEY, "value": json.dumps(["sensor.x"])})

        assert result["error"] is None
        assert eos.get("/v1/config/" + LIST_KEY.replace(".", "/")).json() == ["sensor.x"]

    @pytest.mark.parametrize(
        "form, value",
        [
            (components.make_config_update_list_form(["sensor.a"]), '["sensor.a"]'),
            (components.make_config_update_map_form(), '{"a": "b"}'),
            (
                components.make_config_update_time_windows_windows_form(value_description="Price"),
                json.dumps([WINDOW]),
            ),
        ],
    )
    def test_every_change_of_the_forms_sends_the_value_they_show(self, form, value) -> None:
        html = to_xml(form("some.key", value))

        changes = html.count("action: &quot;update&quot;") + html.count('action: "update"')
        assert changes >= 2
        assert html.count("shown:") == changes


class TestStalePage:
    """A form changes a value only if it is still the one the page shows."""

    @staticmethod
    def submit(search: str, key: str, value: Callable[[str], str]) -> dict[str, Any]:
        """Render the page, run the returned function to send its form with a new value."""
        page = to_xml(configuration.Configuration("localhost", 8503, {"search": search}))
        forms = BeautifulSoup(page, "html.parser").find_all("form")
        form = next(f for f in forms if f.find("input", {"id": "key", "value": key}))
        data = {str(i["name"]): str(i["value"]) for i in form.find_all("input")}
        return {**data, "value": value(data["value"])}

    def test_field_of_a_plane_that_moved(self, eos: TestClient, dashboard: Any) -> None:
        key = "pvforecast.planes.1.peakpower"
        data = self.submit("pvforecast.planes", key, lambda shown: "3.5")
        assert eos.put("/v1/config/pvforecast/planes", json=[PLANE_B, PLANE_C]).status_code == 200

        configuration.config_update("localhost", 8503, data)

        latest = configuration.config_update_latest[key]
        assert "changed meanwhile" in str(latest["error"])
        assert latest["value"] == "3.5"  # the text is offered again
        planes = eos.get("/v1/config/pvforecast/planes").json()
        assert [plane["peakpower"] for plane in planes] == [3.0, 1.0]

        # The page now shows the current value, so the change can be repeated.
        again = self.submit("pvforecast.planes", key, lambda text: text)
        configuration.config_update("localhost", 8503, again)
        assert configuration.config_update_latest[key]["error"] is None
        assert eos.get("/v1/config/pvforecast/planes/1/peakpower").json() == 3.5

    def test_json_text_of_a_group(self, eos: TestClient, dashboard: Any) -> None:
        key = "devices.batteries"
        data = self.submit(key, key, lambda text: text.replace("10", "15"))
        both = {name: battery(name) for name in ("bat1", "bat2")}
        assert eos.put("/v1/config/devices/batteries", json=both).status_code == 200

        configuration.config_update("localhost", 8503, data)

        assert "changed meanwhile" in str(configuration.config_update_latest[key]["error"])
        assert sorted(eos.get("/v1/config/devices/batteries").json()) == ["bat1", "bat2"]

    def test_select_forms_send_the_shown_value(self) -> None:
        for factory in (
            components.make_config_update_value_form(["a", "b"]),
            components.make_config_update_lazy_select_form("source"),
        ):
            for value, sent in (('"a"', True), (components.UNKNOWN_VALUE, False)):
                soup = BeautifulSoup(to_xml(factory("x.y", value)), "html.parser")
                button = soup.find("button")
                assert button is not None
                assert (f"shown: {json.dumps(value)}" in str(button["hx-vals"])) == sent


class TestPeakpowerHelper:
    """The wizard sets the peak power of the plane its form shows, or of none."""

    @pytest.fixture(autouse=True)
    def provider(self, eos: TestClient, dashboard: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        put_elsewhere(eos, "pvforecast/provider", "PVForecastAkkudoktor")
        # The wizard and the configuration module share the remembered results
        monkeypatch.setattr(
            wizard, "config_update_latest", configuration.config_update_latest
        )

    @staticmethod
    def form(plane: int) -> dict[str, str]:
        """Render the PV step and fill in its form for a plane: 3 modules of 500 Wp."""
        page = BeautifulSoup(
            to_xml(wizard.Wizard("localhost", 8503, {"wizard_step": "pv"})), "html.parser"
        )
        button = page.select_one("#wizard-peakpower-set")
        assert button is not None
        form = button.find_parent("form")
        assert form is not None
        assert form.select_one(f"option[value='{plane}']") is not None
        hidden = {str(i["name"]): str(i["value"]) for i in form.select("input[type=hidden]")}
        return {
            **hidden,
            "wizard_step": "pv",
            "plane": str(plane),
            "modules": "3",
            "module_power": "500",
        }

    def test_the_plane_shown_is_changed(self, eos, dashboard, update) -> None:
        # The error of a value typed into the card before is outdated then
        rejected = update({"key": "pvforecast.planes.1.peakpower", "value": "abc"})
        assert "Can not set pvforecast.planes.1.peakpower" in rejected["error"]

        html = to_xml(wizard.Wizard("localhost", 8503, self.form(1)))

        assert planes(eos) == [PLANE_A, {**PLANE_B, "peakpower": 1.5}]
        assert "Set pvforecast.planes.1.peakpower to 1.5 kW." in html
        assert "Can not set pvforecast.planes.1.peakpower" not in html

    def test_a_plane_added_elsewhere_is_kept(self, eos, dashboard) -> None:
        data = self.form(1)
        put_elsewhere(eos, "pvforecast/planes", [PLANE_A, PLANE_B, PLANE_C])

        wizard.Wizard("localhost", 8503, data)

        assert planes(eos) == [PLANE_A, {**PLANE_B, "peakpower": 1.5}, PLANE_C]

    @pytest.mark.parametrize(
        ("plane", "elsewhere"),
        [
            pytest.param(1, [PLANE_A], id="deleted"),
            pytest.param(0, [PLANE_B], id="shifted"),
        ],
    )
    def test_a_deleted_or_shifted_plane_changes_nothing(
        self, eos, dashboard, plane: int, elsewhere: list[dict[str, Any]]
    ) -> None:
        data = self.form(plane)
        put_elsewhere(eos, "pvforecast/planes", elsewhere)

        html = to_xml(wizard.Wizard("localhost", 8503, data))

        assert planes(eos) == elsewhere
        assert dashboard.sent == []
        assert "The list was changed meanwhile, nothing was changed." in html
        assert "Set pvforecast.planes" not in html

    def test_a_value_eos_refuses_is_an_error(self, eos, dashboard, monkeypatch) -> None:
        data = self.form(0)
        monkeypatch.setattr(wizard, "peakpower_from_modules", lambda modules, power: "none")

        html = to_xml(wizard.Wizard("localhost", 8503, data))

        assert planes(eos) == [PLANE_A, PLANE_B]
        assert "Can not set pvforecast.planes" in html
        assert "Set pvforecast.planes" not in html


class TestEntryNames:
    @pytest.mark.parametrize("name", ["Akku 2.0", "a/b"])
    def test_a_name_that_can_not_be_edited_is_refused(
        self, eos: TestClient, dashboard: Any, name: str
    ) -> None:
        entry = json.dumps(battery(name))
        latest = dashboard(
            {"key": "devices.batteries", "action": "add_entry", "entry_key": name, "entry": entry}
        )
        assert "contains a dot or a slash" in latest["error"]
        assert list(eos.get("/v1/config/devices/batteries").json()) == ["bat1"]

    def test_a_name_is_no_script(self) -> None:
        """The request values are evaluated as JavaScript in the browser of the user."""
        name = """x"+(XSS=1)+"']"""
        for factory in (
            components.make_config_update_form(),
            components.make_config_update_value_form(["a"]),
            components.make_config_update_list_form(["a"]),
            components.make_config_update_lazy_select_form("source"),
            components.make_config_update_map_form(),
            components.make_config_update_time_windows_windows_form("value"),
        ):
            soup = BeautifulSoup(to_xml(factory(f"devices.{name}.field", "null")), "html.parser")
            for element in soup.select("[hx-vals]"):
                script = str(element["hx-vals"]).replace(json.dumps(f"devices.{name}.field"), "")
                assert "XSS=1" not in script.replace("xss", "XSS")


class TestNoAnswer:
    """EOS does not answer, e.g. while it restarts: htmx shows no answer with an error status."""

    @pytest.fixture(autouse=True)
    def unreachable(self, config_eos: ConfigEOS, monkeypatch: pytest.MonkeyPatch) -> None:
        def fail(*args: Any, **kwargs: Any) -> None:
            raise requests.exceptions.ReadTimeout("timed out")

        monkeypatch.setattr(requests, "get", fail)
        monkeypatch.setattr(requests, "put", fail)
        monkeypatch.setattr(configuration, "config_update_latest", {})

    def test_configuration(self) -> None:
        page = to_xml(configuration.Configuration("localhost", 8503))
        assert "Can not read the configuration" in page

    @pytest.mark.parametrize(
        ("change", "empty"),
        [
            ({"action": "add_entry", "key": "pvforecast.planes", "entry": "{}"}, []),
            (
                {"action": "add_entry", "key": "devices.batteries", "entry_key": "a", "entry": "{}"},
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
        assert configuration.config_entry_change("localhost", 8503, change) == empty

    @pytest.mark.parametrize(
        "change",
        [
            {"action": "update", "key": "general.latitude", "value": "50.0"},
            {"action": "add_entry", "key": "devices.batteries", "entry_key": "a", "entry": "{}"},
        ],
    )
    def test_change(self, change: dict[str, str]) -> None:
        page = to_xml(configuration.Configuration("localhost", 8503, change))
        assert f"Check whether {change['key']} was changed" in page

    def test_prediction(self) -> None:
        page = to_xml(prediction.Prediction("localhost", 8503))
        assert "Can not retrieve configuration" in page

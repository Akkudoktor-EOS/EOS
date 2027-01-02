"""Test suite for the EOS Dash configuration module.

This module tests the utility functions that read configuration data from Pydantic
models. It also tests the search of the Config page and its route in the EOSdash app.
"""

import json
from collections.abc import Iterator
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Union
from unittest.mock import patch

import pytest
import requests
from bs4 import BeautifulSoup, Tag
from fastapi.testclient import TestClient
from pydantic.fields import FieldInfo

import akkudoktoreos.server.dash.configuration as configuration
from akkudoktoreos.config.config import ConfigEOS
from akkudoktoreos.core.pydantic import PydanticBaseModel
from akkudoktoreos.prediction.pvforecast import PVForecastPlaneSetting
from akkudoktoreos.server.dash.configuration import (
    config_matches_search,
    create_config_details,
    get_default_value,
    get_nested_value,
    resolve_nested_types,
)

DIR_TESTDATA = Path(__file__).absolute().parent.joinpath("testdata")

# An empty search text and a search text of spaces only.
EMPTY_SEARCHES: list[pytest.ParameterSet] = [
    pytest.param("", id="empty"),
    pytest.param("   ", id="spaces"),
]

FILE_TESTDATA_EOSSERVER_CONFIG_1 = DIR_TESTDATA.joinpath("eosserver_config_1.json")


class SampleModel(PydanticBaseModel):
    field1: str = "default_value"
    field2: int = 10


class TestEOSdashConfig:
    """Test case for EOS Dash configuration utility functions.

    This class tests functions for retrieving nested values, extracting default values,
    resolving nested types, and generating configuration details from Pydantic models.
    """

    def test_get_nested_value_from_dict(self):
        """Test retrieving a nested value from a dictionary using a sequence of keys."""
        data = {"a": {"b": {"c": 42}}}
        assert get_nested_value(data, ["a", "b", "c"]) == 42
        assert get_nested_value(data, ["a", "x"], default="not found") == "not found"
        with pytest.raises(TypeError):
            get_nested_value("not_a_dict", ["a"])  # type: ignore

    def test_get_nested_value_from_list(self):
        """Test retrieving a nested value from a list using a sequence of keys."""
        data = {"a": {"b": {"c": [42]}}}
        assert get_nested_value(data, ["a", "b", "c", 0]) == 42
        assert get_nested_value(data, ["a", "b", "c", "0"]) == 42

    def test_get_default_value(self):
        """Test retrieving the default value of a field based on FieldInfo metadata."""
        field_info = FieldInfo(default="test_value")
        assert get_default_value(field_info, True) == "test_value"
        field_info_no_default = FieldInfo()
        assert get_default_value(field_info_no_default, True) == ""
        assert get_default_value(field_info, False) == "N/A"

    def test_resolve_nested_types(self):
        """Test resolving nested types within a field, ensuring correct type extraction."""
        nested_types = resolve_nested_types(Union[int, str], [])
        assert (int, []) in nested_types
        assert (str, []) in nested_types

    def test_configuration(self):
        """Test extracting configuration details from a Pydantic model based on provided values."""
        values = {"field1": "custom_value", "field2": 20}
        config_details = create_config_details(SampleModel, values)

        assert any(
            item["name"] == "field1" and item["value"] == '"custom_value"'
            for key, item in config_details.items()
        )
        assert any(
            item["name"] == "field2" and item["value"] == "20"
            for key, item in config_details.items()
        )

    def test_configuration_eos(self, config_eos):
        """Test extracting EOS configuration details from EOS config based on provided values."""
        with FILE_TESTDATA_EOSSERVER_CONFIG_1.open("r", encoding="utf-8", newline=None) as fd:
            values = json.load(fd)
        config_details = create_config_details(type(config_eos), values)
        assert any(
            item["name"] == "server.eosdash_port" and item["value"] == "8504"
            for key, item in config_details.items()
        )
        assert any(
            item["name"] == "server.eosdash_host" and item["value"] == '"127.0.0.1"'
            for key, item in config_details.items()
        )

    def test_configuration_pvforecast_plane_settings(self):
        """Test extracting EOS PV forecast plane configuration details from EOS config based on provided values."""
        with FILE_TESTDATA_EOSSERVER_CONFIG_1.open("r", encoding="utf-8", newline=None) as fd:
            values = json.load(fd)
        config_details = create_config_details(
            PVForecastPlaneSetting, values, values_prefix=["pvforecast", "planes", "0"]
        )
        assert any(
            item["name"] == "pvforecast.planes.0.surface_azimuth" and item["value"] == "170"
            for key, item in config_details.items()
        )
        assert any(
            item["name"] == "pvforecast.planes.0.userhorizon"
            and item["value"] == "[20, 27, 22, 20]"
            for key, item in config_details.items()
        )


class ConfigPage(HTMLParser):
    """The structure of a rendered Config page.

    A section is a ``details`` element at the top level of the page. A card is a
    ``details`` element inside a section.
    """

    def __init__(self, html: str) -> None:
        super().__init__()
        self.html: str = html
        self.sections: list[str] = []
        self.open_sections: list[str] = []
        self.card_count: int = 0
        self.search_text: str | None = None
        self._depth: int = 0
        self._section_open: bool = False
        self._in_title: bool = False
        self._title: str = ""
        self.feed(html)
        self.close()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Read a section, a card or the search box at its start tag.

        A section start tag tells whether the section is open. A card start
        tag inside a section counts the card. The start tag of the search box
        gives its text.
        """
        attributes = dict(attrs)
        if tag == "details":
            if self._depth == 0:
                self._section_open = "open" in attributes
            elif self._depth == 1:
                self.card_count += 1
            self._depth += 1
        elif tag == "h3" and self._depth == 1:
            self._in_title = True
            self._title = ""
        elif tag == "input" and attributes.get("name") == "search":
            self.search_text = attributes.get("value", "")

    def handle_endtag(self, tag: str) -> None:
        """Store the title of a section at its end tag."""
        if tag == "details":
            self._depth -= 1
        elif tag == "h3" and self._in_title:
            self._in_title = False
            self.sections.append(self._title)
            if self._section_open:
                self.open_sections.append(self._title)

    def handle_data(self, data: str) -> None:
        """Collect the text inside the title of a section."""
        if self._in_title:
            self._title += data.strip()


def config_page(client: TestClient, search: str | None = None) -> ConfigPage:
    """The Config page that EOSdash answers to a GET request.

    A search text of ``None`` sends the request without a search.
    """
    params = None if search is None else {"search": search}
    response = client.get("/eosdash/configuration", params=params)
    assert response.status_code == 200
    return ConfigPage(response.text)


class TestConfigMatchesSearch:
    """The match of a configuration card with the text of the search box."""

    @pytest.fixture
    def latitude(self) -> dict[str, str]:
        """The card of ``general.latitude`` with the four texts that a search compares."""
        return {
            "name": "general.latitude",
            "description": "Latitude in decimal degrees between -90 and 90.",
            "type": "Optional[float]",
            "value": "52.52",
        }

    @pytest.mark.parametrize(
        "search",
        [
            pytest.param("general.l", id="name"),
            pytest.param("decimal degrees", id="description"),
            pytest.param("float", id="type"),
            pytest.param("52.5", id="value"),
        ],
    )
    def test_matches_text_in_a_field(self, latitude: dict[str, str], search: str) -> None:
        """A card matches when the text is in its name, description, type or value."""
        assert config_matches_search(latitude, search)

    def test_does_not_match_without_the_text(self, latitude: dict[str, str]) -> None:
        """A card does not match when the text is in none of its four texts."""
        assert not config_matches_search(latitude, "notify")

    @pytest.mark.parametrize("search", EMPTY_SEARCHES)
    def test_empty_search_matches_every_card(self, config_eos: ConfigEOS, search: str) -> None:
        """An empty or blank search matches every card of the configuration."""
        values = config_eos.model_dump(mode="json")
        cards = create_config_details(type(config_eos), values)
        assert cards
        assert all(config_matches_search(card, search) for card in cards.values())

    @pytest.mark.parametrize("search", ["General.Latitude", " General.Latitude "])
    def test_matches_text_as_typed(self, latitude: dict[str, str], search: str) -> None:
        """A card matches the text that a person types, whatever its capital letters."""
        assert config_matches_search(latitude, search)


class TestConfigurationPage:
    """The Config page that the route ``GET /eosdash/configuration`` of the EOSdash app answers."""

    ROUTE = "/eosdash/configuration"
    UPDATE_DATA: dict[str, str] = {
        "action": "update",
        "key": "general.latitude",
        "value": "1",
        "search": "x",
    }
    VISIBLE_DATA: dict[str, str] = {
        "action": "visible",
        "renderer": "config-visible-read-only",
        "config-visible-read-only-visible": "true",
    }
    VISIBLE_UNCHECKED_DATA: dict[str, str] = {
        "action": "visible",
        "renderer": "config-visible-read-only",
    }

    @pytest.fixture
    def values(self, config_eos: ConfigEOS) -> dict[str, Any]:
        """Current EOS configuration as returned to the dashboard."""
        return config_eos.model_dump(mode="json")

    @pytest.fixture
    def client(
        self, values: dict[str, Any], monkeypatch: pytest.MonkeyPatch
    ) -> Iterator[TestClient]:
        """A client of the EOSdash app. EOS answers with the configuration of the test.

        The fixture imports the module of the app. At import it reads the EOS
        configuration. The configuration of the test must be active then.
        """
        from akkudoktoreos.server import eosdash

        # The page changes these module values. Restore them after the test.
        monkeypatch.setattr(configuration, "eos_server_address", configuration.eos_server_address)
        monkeypatch.setattr(configuration, "config_update_latest", {})
        monkeypatch.setitem(
            configuration.config_visible["config-visible-read-only"], "visible", False
        )
        with patch.object(configuration, "get_config", return_value=values):
            yield TestClient(eosdash.app)

    def test_search_shows_only_the_matching_cards(self, client: TestClient) -> None:
        """A search text leaves only the matching cards in the answer."""
        without_search = config_page(client).html
        with_search = config_page(client, "general.latitude").html
        assert 'id="ems-notify_url-update-form"' in without_search
        assert 'id="ems-notify_url-update-form"' not in with_search
        assert 'id="general-latitude-update-form"' in with_search

    def test_search_shows_fewer_cards_than_without_a_search(self, client: TestClient) -> None:
        """A search text shows fewer cards than the page without a search."""
        assert config_page(client, "general.latitude").card_count < config_page(client).card_count

    @pytest.mark.parametrize("search", EMPTY_SEARCHES)
    def test_empty_search_shows_all_cards(self, client: TestClient, search: str) -> None:
        """An empty or blank search shows all cards. It leaves the sections closed."""
        page = config_page(client, search)
        assert page.card_count == config_page(client).card_count
        assert page.open_sections == []

    def test_search_leaves_out_sections_without_a_matching_card(self, client: TestClient) -> None:
        """Only the sections with a matching card are in the answer."""
        assert config_page(client, "general.latitude").sections == ["general"]

    def test_search_opens_the_matching_section(self, client: TestClient) -> None:
        """The section of a matching card is open."""
        assert "general" in config_page(client, "general.latitude").open_sections

    @pytest.mark.parametrize("search", ["general.latitude", "General.Latitude"])
    def test_search_box_keeps_the_search_text_as_typed(
        self, client: TestClient, search: str
    ) -> None:
        """The search box keeps the search text that a person typed.

        The cards still match a text with capital letters.
        """
        page = config_page(client, search)
        assert page.search_text == search
        assert 'id="general-latitude-update-form"' in page.html

    def test_every_action_of_the_page_sends_the_search_box(self, client: TestClient) -> None:
        """Each action that sends a change to the configuration route also sends the search box.

        So the page keeps the search text when a person changes a value or clicks
        **Configuration (read-only)**. htmx finds the box through the ``id`` that the
        ``hx-include`` of the action names.
        """
        page = BeautifulSoup(config_page(client).html, "html.parser")
        box = page.select_one("input[name='search']")
        assert box is not None
        actions = page.select(f"[hx-put='{self.ROUTE}'], [hx-post='{self.ROUTE}']")
        assert actions
        for action in actions:
            include = action.get("hx-include")
            assert isinstance(include, str)
            assert page.select_one(include) is box

    def test_a_search_swaps_only_the_cards(self, client: TestClient) -> None:
        """A search does not replace the search box. So every key that a person types stays.

        A search replaces the element that ``hx-target`` names with the part of its answer
        that ``hx-select`` names. That element holds each section of the page and not the box.
        """
        page = BeautifulSoup(config_page(client).html, "html.parser")
        box = page.select_one("input[name='search']")
        assert isinstance(box, Tag)
        target = page.select_one(str(box["hx-target"]))
        assert isinstance(target, Tag)
        # Each section of the page is inside that element, and the box is outside it.
        assert target.find_all("details") == page.find_all("details")
        assert target.find("input", attrs={"name": "search"}) is None
        # htmx takes from the answer the same element that a search replaces in the page.
        assert box.get("hx-select") == box["hx-target"]

    def test_an_unreadable_configuration_keeps_the_target_of_a_search(
        self, client: TestClient
    ) -> None:
        """A search that EOS can not answer shows the error in the place of the cards.

        The error carries the element that the search box swaps. So the next search
        finds its target again.
        """
        page = BeautifulSoup(config_page(client).html, "html.parser")
        box = page.select_one("input[name='search']")
        assert isinstance(box, Tag)
        with patch.object(configuration, "get_config", return_value={}):
            response = client.get("/eosdash/configuration", params={"search": "general"})
        assert response.status_code == 200
        error = BeautifulSoup(response.text, "html.parser")
        assert error.select_one(str(box["hx-target"])) is not None
        assert "Can not read the configuration" in response.text

    def test_get_with_update_data_does_not_update_eos(self, client: TestClient) -> None:
        """A GET request with the data of an update does not send the update to EOS."""
        with patch.object(configuration.requests, "put") as put:
            response = client.get("/eosdash/configuration", params=self.UPDATE_DATA)
        assert response.status_code == 200
        put.assert_not_called()

    def test_get_with_visible_data_does_not_change_visibility(self, client: TestClient) -> None:
        """A GET request with the data of the visibility action shows the same cards.

        The test runs with hidden and with shown read-only cards. A route that
        takes the action would change one of the two.
        """
        hidden_count = config_page(client).card_count
        response = client.get("/eosdash/configuration", params=self.VISIBLE_DATA)
        assert response.status_code == 200
        assert ConfigPage(response.text).card_count == hidden_count
        assert config_page(client).card_count == hidden_count

        shown_page = ConfigPage(client.post("/eosdash/configuration", data=self.VISIBLE_DATA).text)
        shown_count = shown_page.card_count
        response = client.get("/eosdash/configuration", params=self.VISIBLE_UNCHECKED_DATA)
        assert response.status_code == 200
        assert ConfigPage(response.text).card_count == shown_count
        assert config_page(client).card_count == shown_count

    def test_post_with_visible_data_changes_visibility(self, client: TestClient) -> None:
        """The same data in a POST request shows the read-only cards.

        This shows that the test of the GET request can see a change.
        """
        hidden_count = config_page(client).card_count
        response = client.post("/eosdash/configuration", data=self.VISIBLE_DATA)
        assert response.status_code == 200
        assert ConfigPage(response.text).card_count > hidden_count

    def test_post_with_update_data_updates_eos(self, client: TestClient) -> None:
        """The same data in a POST request sends the update to EOS.

        This shows that the test of the GET request can see an update.
        """
        with patch.object(configuration.requests, "put") as put:
            client.post("/eosdash/configuration", data=self.UPDATE_DATA)
        put.assert_called_once()

    def test_edit_field_uses_current_eos_value_after_success(
        self, client: TestClient, values: dict[str, Any]
    ) -> None:
        """An earlier successful edit does not shadow a later API change."""
        data = {**self.UPDATE_DATA, "search": "general.latitude"}
        values["general"]["latitude"] = 1.0
        with patch.object(configuration.requests, "put") as put:
            response = client.put("/eosdash/configuration", data=data)
        assert response.status_code == 200
        put.assert_called_once()

        selector = "#general-latitude-update-form input[type='text']"
        page = BeautifulSoup(response.text, "html.parser")
        field = page.select_one(selector)
        assert field is not None
        assert field["value"] == "1.0"

        values["general"]["latitude"] = 2.5
        page = BeautifulSoup(config_page(client, "general.latitude").html, "html.parser")
        field = page.select_one(selector)
        assert field is not None
        assert field["value"] == "2.5"

    def test_rejected_edit_keeps_input_and_error(self, client: TestClient) -> None:
        """A refused update keeps the card open and its input available for correction."""
        data = {**self.UPDATE_DATA, "value": "invalid", "search": "general.latitude"}
        with patch.object(configuration.requests, "put") as put:
            put.return_value.raise_for_status.side_effect = requests.HTTPError("Invalid latitude")
            put.return_value.json.return_value = {"detail": "Latitude must be a number"}
            response = client.put("/eosdash/configuration", data=data)
        assert response.status_code == 200
        page = BeautifulSoup(response.text, "html.parser")
        field = page.select_one("#general-latitude-update-form input[type='text']")
        assert field is not None
        assert field["value"] == "invalid"
        card = field.find_parent("details")
        assert card is not None and card.has_attr("open")
        assert "Latitude must be a number" in card.get_text()

    @pytest.mark.parametrize(
        ("pv_provider", "db_provider", "expect_notice"),
        [
            pytest.param("PVForecastAdaptiveAkkudoktor", None, True, id="adaptive-none"),
            pytest.param("PVForecastAdaptiveAkkudoktor", "NoDB", True, id="adaptive-nodb"),
            pytest.param("PVForecastAdaptiveAkkudoktor", "SQLite", False, id="adaptive-sqlite"),
            pytest.param("PVForecastAkkudoktor", None, False, id="other-provider"),
        ],
    )
    def test_adaptive_pv_without_database_shows_notice(
        self,
        client: TestClient,
        values: dict[str, Any],
        pv_provider: str,
        db_provider: str | None,
        expect_notice: bool,
    ) -> None:
        """The pvforecast.provider card warns when adaptive PV learning has no persistent DB."""
        values["pvforecast"]["provider"] = pv_provider
        values["database"]["provider"] = db_provider
        page = BeautifulSoup(config_page(client, ".provider").html, "html.parser")
        card = page.select_one("#pvforecast-provider-value-select")
        assert card is not None
        wrapper = card.find_parent("details")
        assert wrapper is not None and wrapper.parent is not None
        alerts = wrapper.parent.select("[role='alert']")
        assert page.select("#config-sections [role='alert']") == alerts  # On no other card
        if expect_notice:
            assert len(alerts) == 1
            text = alerts[0].get_text()
            assert "database.provider" in text
            assert "SQLite" in text and "LMDB" in text
            assert "future learning" in text
            assert "in-memory learning is lost when switching" in text
        else:
            assert alerts == []

    def test_adaptive_pv_notice_is_translated(
        self, client: TestClient, values: dict[str, Any]
    ) -> None:
        values["pvforecast"]["provider"] = "PVForecastAdaptiveAkkudoktor"
        values["database"]["provider"] = "NoDB"
        client.cookies.set("eosdash_language", "de")
        page = BeautifulSoup(config_page(client, "pvforecast.provider").html, "html.parser")
        text = page.select("#config-sections [role='alert']")[0].get_text()
        assert "Arbeitsspeicher" in text
        assert "künftige Lerndaten" in text
        assert "verloren" in text

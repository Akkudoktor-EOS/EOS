"""Tests for the EOSdash Admin page."""

import json
from collections.abc import Iterator
from typing import Optional
from unittest.mock import MagicMock, patch

import pytest
import requests
from bs4 import BeautifulSoup
from fasthtml.common import to_xml

from akkudoktoreos.server.dash import admin

SERVER = "http://127.0.0.1:8503"
CLEAR = {"category": "cache", "action": "clear"}
CLEAR_EXPIRED = {"category": "cache", "action": "clear-expired"}
DETAIL = "Cache folder can not be cleared"
ERROR_TEXT = "EOS did not answer"
HTTP_ERROR_TEXT = "400 Client Error"

EOS_FAILS: list[pytest.ParameterSet] = [
    pytest.param(
        CLEAR,
        "Clear all",
        "Clear expired",
        "Can not clear all cache files on 'EOS server'",
        id="clear",
    ),
    pytest.param(
        CLEAR_EXPIRED,
        "Clear expired",
        "Clear all",
        "Can not clear expired cache files on 'EOS server'",
        id="clear-expired",
    ),
]


class TestAdminReports:
    """Report times and availability on the Admin page."""

    def test_report_time_at_site(self) -> None:
        with patch.object(admin.requests, "get") as get:
            reports = [
                {
                    "report_id": "b3758592-d92e-4565-8360-57a6b3018330",
                    "timestamp": "2026-12-24T12:00:00Z",
                },
                {
                    "report_id": "aa0f2088-84e1-4b0a-97fa-fc28a0427b61",
                    "timestamp": "9999-12-31T23:59:59Z",
                },
            ]
            get.return_value.content = json.dumps(reports).encode()
            _, card = admin.AdminReports(SERVER, "Europe/Berlin")
        html = to_xml(card)
        assert "2026-12-24T13:00:00+01:00" in html
        assert "9999-12-31T23:59:59Z" in html

    def test_empty_and_unavailable(self) -> None:
        with patch.object(admin.requests, "get") as get:
            get.return_value.content = b"[]"
            _, empty = admin.AdminReports(SERVER, "UTC")
            get.return_value.content = b'[{"timestamp":"2026-12-24T12:00:00Z"}]'
            _, incomplete = admin.AdminReports(SERVER, "UTC")
            get.side_effect = requests.Timeout()
            _, unavailable = admin.AdminReports(SERVER, "UTC")
        assert "No diagnostic reports available." in to_xml(empty)
        assert "Could not load diagnostic reports." in to_xml(incomplete)
        assert "Could not load diagnostic reports." in to_xml(unavailable)


class TestAdminCache:
    """The cache cards of the Admin page show what EOS did after a click."""

    @pytest.fixture
    def eos(self) -> Iterator[MagicMock]:
        """The POST endpoint of EOS, replaced so that no request leaves the test."""
        with patch.object(admin.requests, "post") as post:
            yield post

    @staticmethod
    def cards(data: Optional[dict[str, str]]) -> dict[str, BeautifulSoup]:
        """The cache cards as pages, by the text of their button."""
        _, cards = admin.AdminCache("127.0.0.1", 8503, data, None)
        pages: dict[str, BeautifulSoup] = {}
        for card in cards:
            page = BeautifulSoup(to_xml(card), "html.parser")
            for button in page.select("button"):
                pages[button.get_text()] = page
        return pages

    @staticmethod
    def message(card: BeautifulSoup) -> Optional[str]:
        """The status message in the header of the card, or `None` when the card shows none."""
        alert = card.select_one('summary [role="alert"]')
        return alert.get_text(strip=True) if alert else None

    @pytest.mark.parametrize(
        "data, button, other, message, url",
        [
            pytest.param(
                CLEAR,
                "Clear all",
                "Clear expired",
                "Cleared all cache files on 'EOS server'",
                f"{SERVER}/v1/admin/cache/clear",
                id="clear",
            ),
            pytest.param(
                CLEAR_EXPIRED,
                "Clear expired",
                "Clear all",
                "Cleared expired cache files on 'EOS server'",
                f"{SERVER}/v1/admin/cache/clear-expired",
                id="clear-expired",
            ),
        ],
    )
    def test_accepted(
        self,
        eos: MagicMock,
        data: dict[str, str],
        button: str,
        other: str,
        message: str,
        url: str,
    ) -> None:
        """After EOS accepted the action, only the card of the action shows the message."""
        eos.return_value = MagicMock()

        cards = self.cards(data)

        assert self.message(cards[button]) == message
        assert self.message(cards[other]) is None
        eos.assert_called_once_with(url, timeout=10)

    @pytest.mark.parametrize("data, button, other, first_part", EOS_FAILS)
    def test_http_error(
        self, eos: MagicMock, data: dict[str, str], button: str, other: str, first_part: str
    ) -> None:
        """After EOS answered with an HTTP error, only the card of the action shows a message.

        It names the error and the detail.
        """
        response = MagicMock()
        response.raise_for_status.side_effect = requests.exceptions.HTTPError(HTTP_ERROR_TEXT)
        response.json.return_value = {"detail": DETAIL}
        eos.return_value = response

        cards = self.cards(data)

        text = self.message(cards[button])

        assert text is not None
        assert text.startswith(first_part)
        assert HTTP_ERROR_TEXT in text
        assert DETAIL in text
        assert self.message(cards[other]) is None

    @pytest.mark.parametrize("data, button, other, first_part", EOS_FAILS)
    def test_no_answer(
        self, eos: MagicMock, data: dict[str, str], button: str, other: str, first_part: str
    ) -> None:
        """After EOS did not answer, only the card of the action shows a message.

        It names the error and the text of the exception.
        """
        eos.side_effect = requests.exceptions.ConnectionError(ERROR_TEXT)

        cards = self.cards(data)

        text = self.message(cards[button])

        assert text is not None
        assert text.startswith(first_part)
        assert ERROR_TEXT in text
        assert self.message(cards[other]) is None

    @pytest.mark.parametrize(
        "data",
        [
            pytest.param(None, id="no-data"),
            pytest.param({"category": "database", "action": "vacuum"}, id="database-action"),
        ],
    )
    def test_without_cache_action(self, eos: MagicMock, data: Optional[dict[str, str]]) -> None:
        """Without a cache action no cache card shows a message. EOSdash sends nothing to EOS."""
        messages = {label: self.message(card) for label, card in self.cards(data).items()}

        assert messages == {"Clear all": None, "Clear expired": None}
        eos.assert_not_called()

    @pytest.mark.parametrize(
        "button, action",
        [
            pytest.param("Clear all", CLEAR, id="clear"),
            pytest.param("Clear expired", CLEAR_EXPIRED, id="clear-expired"),
        ],
    )
    def test_button_request(self, button: str, action: dict[str, str]) -> None:
        """A button posts its cache action to the Admin page, which replaces the page content."""
        element = self.cards(None)[button].select_one("button")

        assert element is not None
        assert element["hx-post"] == "/eosdash/admin"
        assert element["hx-target"] == "#page-content"
        assert element["hx-swap"] == "innerHTML"
        posted = element["hx-vals"]
        assert isinstance(posted, str)
        assert json.loads(posted) == action

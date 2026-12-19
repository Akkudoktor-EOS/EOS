"""Tests for the controller types of the EOS REST API and their device pictures."""

from pathlib import Path
from typing import Iterator, Optional

import pytest
import requests
from fastapi import FastAPI
from fastapi.testclient import TestClient

from akkudoktoreos.adapter.control import controller_types
from akkudoktoreos.core.cache import CacheFileStore
from akkudoktoreos.server.rest import control as api
from akkudoktoreos.server.rest.controlpicture import (
    PICTURE_MAX_BYTES,
    PICTURE_RETRY_S,
    DevicePictureCache,
    DevicePictureError,
    fetch_picture,
    picture_media_type,
)
from akkudoktoreos.server.rest.error import register_problem_handlers

DIR_DOCS = Path(__file__).parent.parent / "docs"

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 16
WEBP = b"RIFF\x00\x00\x00\x00WEBPVP8 "
SVG = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
URL = "https://vendor.example/picture.png"


class FakeFetch:
    """Stands in for the vendor: returns ``content`` or raises, counts the calls."""

    def __init__(self, content: Optional[bytes] = PNG, error: Optional[str] = None) -> None:
        self.content = content
        self.error = error
        self.calls = 0

    def __call__(self, url: str) -> bytes:
        self.calls += 1
        if self.error is not None:
            raise DevicePictureError(self.error)
        assert self.content is not None
        return self.content


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def cache_store(config_eos) -> Iterator[CacheFileStore]:
    """The file cache, empty before and after the test."""
    store = CacheFileStore()
    store.clear(clear_all=True)
    yield store
    store.clear(clear_all=True)


@pytest.fixture
def client(cache_store: CacheFileStore, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """Client of the control router, with a picture cache that fetches from a fake vendor."""
    monkeypatch.setattr(api, "device_pictures", DevicePictureCache(fetch=FakeFetch()))
    app = FastAPI()
    register_problem_handlers(app)
    app.include_router(api.router)
    with TestClient(app) as test_client:
        yield test_client


class TestControllerTypes:
    def test_every_type_has_a_device_description(self) -> None:
        for controller_type, controller_class in controller_types().items():
            device = controller_class.DEVICE_DESCRIPTION
            assert device is not None, controller_type
            assert device.image_url.startswith("https://"), controller_type
            assert device.product_url.startswith("https://"), controller_type

    def test_every_type_has_a_device_page_named_after_its_module(self) -> None:
        for controller_type, controller_class in controller_types().items():
            device = controller_class.DEVICE_DESCRIPTION
            assert device is not None, controller_type
            module_name = controller_class.__module__.rsplit(".", 1)[-1]
            assert device.doc_page == f"akkudoktoreos/adapter/control/{module_name}", controller_type
            assert (DIR_DOCS / f"{device.doc_page}.md").is_file(), controller_type

    def test_device_page_shows_the_picture_of_the_description(self) -> None:
        for controller_type, controller_class in controller_types().items():
            device = controller_class.DEVICE_DESCRIPTION
            assert device is not None, controller_type
            page = (DIR_DOCS / f"{device.doc_page}.md").read_text(encoding="utf-8")
            assert f"```{{figure}} {device.image_url}\n" in page, controller_type
            assert f":target: {device.product_url}\n" in page, controller_type
            assert f"`{controller_type}`" in page, controller_type

    def test_device_page_includes_the_generated_settings_table(self) -> None:
        for controller_type, controller_class in controller_types().items():
            device = controller_class.DEVICE_DESCRIPTION
            assert device is not None, controller_type
            settings = controller_class.Settings
            marker = f"config-table {settings.__module__}.{settings.__qualname__}"
            page = (DIR_DOCS / f"{device.doc_page}.md").read_text(encoding="utf-8")
            assert f":start-after: <!-- {marker} begin -->" in page, controller_type
            generated = (DIR_DOCS / "_generated" / "configadapter.md").read_text(encoding="utf-8")
            assert f"<!-- {marker} begin -->" in generated, controller_type

    def test_types_are_listed_with_their_devices(self, client: TestClient) -> None:
        response = client.get("/v1/control/types")

        assert response.status_code == 200
        views = {view["controller_type"]: view for view in response.json()}
        assert list(views) == sorted(controller_types())
        stpe = views["sma:sunny-tripower-smart-energy"]
        assert stpe["vendor"] == "SMA"
        assert stpe["doc_url"] == (
            "https://akkudoktor-eos.readthedocs.io/en/latest/akkudoktoreos/adapter/control/smastpe.html"
        )

    def test_image_is_served_with_its_media_type(self, client: TestClient) -> None:
        response = client.get("/v1/control/types/sma:energy-meter/image")

        assert response.status_code == 200
        assert response.headers["content-type"] == "image/png"
        assert response.headers["cache-control"] == f"max-age={api.PICTURE_MAX_AGE_S}"
        assert response.content == PNG

    def test_unknown_type_is_404(self, client: TestClient) -> None:
        response = client.get("/v1/control/types/acme:nothing/image")

        assert response.status_code == 404
        assert response.json()["title"] == "Unknown controller type"

    def test_unavailable_image_is_404(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            api, "device_pictures", DevicePictureCache(fetch=FakeFetch(error="offline"))
        )

        response = client.get("/v1/control/types/sma:energy-meter/image")

        assert response.status_code == 404
        assert response.json()["title"] == "Device picture not available"


class TestPictureMediaType:
    @pytest.mark.parametrize(
        ("content", "media_type"),
        [
            (PNG, "image/png"),
            (JPEG, "image/jpeg"),
            (b"GIF89a\x00", "image/gif"),
            (WEBP, "image/webp"),
            (SVG, None),
            (b"", None),
            (b"<html></html>", None),
        ],
    )
    def test_media_type_by_leading_bytes(self, content: bytes, media_type: Optional[str]) -> None:
        assert picture_media_type(content) == media_type


class TestDevicePictureCache:
    def test_picture_is_fetched_once(self, cache_store: CacheFileStore) -> None:
        fetch = FakeFetch()
        cache = DevicePictureCache(fetch=fetch)

        first = cache.get(URL)
        second = cache.get(URL)

        assert first is not None and second is not None
        assert first.content == second.content == PNG
        assert fetch.calls == 1

    def test_cached_picture_survives_a_new_cache_object(self, cache_store: CacheFileStore) -> None:
        DevicePictureCache(fetch=FakeFetch()).get(URL)
        offline = FakeFetch(error="offline")

        picture = DevicePictureCache(fetch=offline).get(URL)

        assert picture is not None and picture.media_type == "image/png"
        assert offline.calls == 0

    def test_new_url_is_fetched_again(self, cache_store: CacheFileStore) -> None:
        fetch = FakeFetch()
        cache = DevicePictureCache(fetch=fetch)

        cache.get(URL)
        cache.get(URL + "?v=2")

        assert fetch.calls == 2

    def test_failed_fetch_backs_off_and_is_logged_once(
        self, cache_store: CacheFileStore, caplog: pytest.LogCaptureFixture
    ) -> None:
        fetch = FakeFetch(error="offline")
        clock = FakeClock()
        cache = DevicePictureCache(fetch=fetch, clock=clock)

        assert cache.get(URL) is None
        assert cache.get(URL) is None
        assert fetch.calls == 1
        clock.now += PICTURE_RETRY_S
        assert cache.get(URL) is None
        assert fetch.calls == 2
        assert caplog.text.count("not available") == 1

        fetch.error = None
        clock.now += PICTURE_RETRY_S
        assert cache.get(URL) is not None
        assert "available again" in caplog.text

    def test_svg_is_refused(self, cache_store: CacheFileStore) -> None:
        cache = DevicePictureCache(fetch=FakeFetch(content=SVG))

        assert cache.get(URL) is None


class FakeResponse:
    def __init__(self, content: bytes, content_type: str, status: int = 200) -> None:
        self.content = content
        self.headers = {"Content-Type": content_type}
        self.status = status

    def __enter__(self) -> "FakeResponse":
        return self

    def __exit__(self, *args: object) -> None:
        pass

    def raise_for_status(self) -> None:
        if self.status >= 400:
            raise requests.HTTPError(f"{self.status}")

    def iter_content(self, chunk_size: int) -> Iterator[bytes]:
        for start in range(0, len(self.content), chunk_size):
            yield self.content[start : start + chunk_size]


class TestFetchPicture:
    def test_picture_is_returned(self, monkeypatch: pytest.MonkeyPatch) -> None:
        seen: dict = {}

        def get(url: str, **kwargs: object) -> FakeResponse:
            seen.update(kwargs)
            return FakeResponse(PNG, "image/png")

        monkeypatch.setattr(requests, "get", get)

        assert fetch_picture(URL) == PNG
        assert seen["headers"] == {"User-Agent": "Akkudoktor-EOS/device picture"}
        assert seen["stream"] is True

    @pytest.mark.parametrize(
        ("response", "message"),
        [
            (FakeResponse(b"<html>", "text/html"), "not an image"),
            (FakeResponse(PNG, "image/png", status=404), "404"),
            (FakeResponse(b"\x00" * (PICTURE_MAX_BYTES + 1), "image/png"), "larger than"),
        ],
    )
    def test_bad_answers_raise(
        self, response: FakeResponse, message: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(requests, "get", lambda url, **kwargs: response)

        with pytest.raises(DevicePictureError, match=message):
            fetch_picture(URL)

    def test_network_error_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def get(url: str, **kwargs: object) -> FakeResponse:
            raise requests.ConnectionError("no route")

        monkeypatch.setattr(requests, "get", get)

        with pytest.raises(DevicePictureError, match="no route"):
            fetch_picture(URL)

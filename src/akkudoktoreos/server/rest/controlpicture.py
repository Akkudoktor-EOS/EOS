"""Device pictures of the controller types, fetched from the vendor and cached locally.

The pictures belong to the vendors. EOS never stores them in the repository; the EOS server
fetches a picture from the vendor's URL once and keeps the copy in its local file
cache, so EOSdash shows it without contacting the vendor from the browser and also offline
(ADR 0015).

A picture is cached for ``PICTURE_CACHE_TTL``, keyed by its URL: a new URL in the device
description of a controller type is fetched again. A failed fetch is logged once and retried
after ``PICTURE_RETRY_S``, not on every request.
"""

import hashlib
import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional

import requests
from loguru import logger

from akkudoktoreos.core.cache import CacheFileStore

#: Largest picture accepted from a vendor [bytes].
PICTURE_MAX_BYTES = 2 * 1024 * 1024

#: Time a cached picture is kept: practically unlimited, a new URL is a new cache key.
PICTURE_CACHE_TTL = "3650 days"

#: Seconds before a failed fetch of a picture is tried again.
PICTURE_RETRY_S = 3600.0

#: Connect and read timeout of a fetch [s].
PICTURE_TIMEOUT_S = (5.0, 30.0)

#: User agent of a fetch, without any installation or user data.
PICTURE_USER_AGENT = "Akkudoktor-EOS/device picture"

# Leading bytes of the accepted picture formats. SVG is refused: served from the EOS origin,
# its scripts would run in EOSdash.
_SIGNATURES: tuple[tuple[bytes, str], ...] = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
)


class DevicePictureError(Exception):
    """A vendor picture cannot be fetched or is not an accepted picture."""


@dataclass(frozen=True)
class DevicePicture:
    """A device picture.

    Attributes:
        content: The picture file.
        media_type: Its media type, e.g. ``"image/png"``.
    """

    content: bytes
    media_type: str


def picture_media_type(content: bytes) -> Optional[str]:
    """Return the media type of a picture by its leading bytes.

    Args:
        content: The picture file.

    Returns:
        ``image/png``, ``image/jpeg``, ``image/gif`` or ``image/webp``; None for any other
        content, including SVG.
    """
    for signature, media_type in _SIGNATURES:
        if content.startswith(signature):
            return media_type
    if content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return "image/webp"
    return None


def fetch_picture(url: str) -> bytes:
    """Fetch a picture from the vendor.

    Args:
        url: Image URL of the device description.

    Returns:
        The picture file.

    Raises:
        DevicePictureError: The request failed, the answer is not an image, or it is larger
            than ``PICTURE_MAX_BYTES``.
    """
    try:
        with requests.get(
            url,
            headers={"User-Agent": PICTURE_USER_AGENT},
            timeout=PICTURE_TIMEOUT_S,
            stream=True,
        ) as response:
            response.raise_for_status()
            content_type = response.headers.get("Content-Type", "")
            if not content_type.startswith("image/"):
                raise DevicePictureError(f"content type '{content_type}' is not an image")
            content = bytearray()
            for chunk in response.iter_content(chunk_size=64 * 1024):
                content.extend(chunk)
                if len(content) > PICTURE_MAX_BYTES:
                    raise DevicePictureError(f"larger than {PICTURE_MAX_BYTES} bytes")
    except requests.RequestException as exc:
        raise DevicePictureError(str(exc)) from exc
    return bytes(content)


class DevicePictureCache:
    """Vendor pictures in the local file cache, with a back-off for failed fetches.

    Thread-safe: the endpoint that serves the pictures runs in the thread pool of the server.
    """

    def __init__(
        self,
        fetch: Callable[[str], bytes] = fetch_picture,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Create the cache.

        Args:
            fetch: Fetches a picture from its URL, raises ``DevicePictureError`` on failure.
            clock: Monotonic clock in seconds, for the back-off.
        """
        self._fetch = fetch
        self._clock = clock
        self._lock = threading.Lock()
        # Image URL -> clock time of its last failed fetch.
        self._failed_at: dict[str, float] = {}

    @staticmethod
    def cache_key(url: str) -> str:
        """Return the file cache key of the picture at ``url``."""
        return "device-picture:" + hashlib.sha256(url.encode("utf-8")).hexdigest()

    def get(self, url: str) -> Optional[DevicePicture]:
        """Return the picture at ``url``, from the cache or fetched from the vendor.

        Args:
            url: Image URL of the device description.

        Returns:
            The picture; None while it cannot be fetched (logged once at INFO, tried again
            after ``PICTURE_RETRY_S``).
        """
        key = self.cache_key(url)
        with self._lock:
            cached = self._cached(key)
            if cached is not None:
                return cached
            failed_at = self._failed_at.get(url)
            if failed_at is not None and self._clock() - failed_at < PICTURE_RETRY_S:
                return None
            try:
                content = self._fetch(url)
                media_type = picture_media_type(content)
                if media_type is None:
                    raise DevicePictureError("not a PNG, JPEG, GIF or WebP picture")
            except DevicePictureError as exc:
                if failed_at is None:
                    logger.info(f"Device picture '{url}' not available: {exc}")
                self._failed_at[url] = self._clock()
                return None
            if failed_at is not None:
                logger.info(f"Device picture '{url}' available again")
            self._failed_at.pop(url, None)
            cache_file = CacheFileStore().create(key, with_ttl=PICTURE_CACHE_TTL)
            cache_file.seek(0)
            cache_file.truncate()
            cache_file.write(content)
            cache_file.flush()
            return DevicePicture(content=content, media_type=media_type)

    @staticmethod
    def _cached(key: str) -> Optional[DevicePicture]:
        cache_file = CacheFileStore().get(key, ttl_duration=PICTURE_CACHE_TTL)
        if cache_file is None:
            return None
        cache_file.seek(0)
        content = cache_file.read()
        media_type = picture_media_type(content)
        if media_type is None:  # empty or damaged file
            return None
        return DevicePicture(content=content, media_type=media_type)


#: The picture cache of the EOS server.
device_pictures = DevicePictureCache()

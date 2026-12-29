"""Accept changes of a browser only from the own address of the server.

Browsers tell the address of the page that sends a request. Behind a reverse proxy, the own address
is the one the proxy passes on, or the configured public URL.
"""

from collections.abc import Awaitable, Callable
from typing import Optional
from urllib.parse import urlsplit

from loguru import logger
from starlette.datastructures import Headers
from starlette.requests import Request
from starlette.responses import Response
from starlette.types import ASGIApp, Receive, Scope, Send

# Methods that only read, see RFC 9110
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_DEFAULT_PORTS = {"http": 80, "https": 443}


def _origin_address(url: Optional[str]) -> Optional[tuple[str, int]]:
    """Return the host name and the port of an origin or URL, None if it has none."""
    if not url:
        return None
    try:
        parsed = urlsplit(url)
        port = parsed.port or _DEFAULT_PORTS.get(parsed.scheme)
    except ValueError:
        return None
    return (parsed.hostname, port) if parsed.hostname and port else None


def _is_host(origin: tuple[str, int], host: str) -> bool:
    """Tell if an origin is the address in a `Host` header.

    Some proxies pass on the host name without the port, e.g. nginx with `$host`. The port is
    therefore only compared if the header has one.
    """
    try:
        parsed = urlsplit(f"//{host.strip()}")
        return parsed.hostname == origin[0] and parsed.port in (None, origin[1])
    except ValueError:
        return False


def is_other_address(
    method: str, headers: Headers, public_url: Callable[[], Optional[str]] = lambda: None
) -> bool:
    """Tell if a request that may change something comes from a page with another address.

    The rules are the ones of `CrossOriginProtection` in the Go package `net/http`, extended for
    proxies. Browsers send `Sec-Fetch-Site` only over HTTPS and to localhost, and `Origin` with
    every request that is not GET or HEAD. Programs usually send neither.

    Args:
        method: The HTTP method.
        headers: The headers of the request.
        public_url: Returns the configured address of the server in the browser, for proxies that
            do not pass on the host. Called only if the host does not fit, so that the other
            requests do not depend on the configuration.

    Returns:
        bool: True if the request has to be refused.
    """
    if method in _SAFE_METHODS:
        return False
    if site := headers.get("Sec-Fetch-Site"):
        return site not in ("same-origin", "none")
    origin_header = headers.get("Origin")
    if origin_header is None:
        return False
    origin = _origin_address(origin_header)
    if origin is None:  # "null", e.g. a sandboxed frame or a local file
        return True
    hosts = [headers.get("Host", ""), *headers.get("X-Forwarded-Host", "").split(",")]
    if any(_is_host(origin, host) for host in hosts):
        return False
    return origin != _origin_address(public_url())


class RequestAddressMiddleware:
    """Refuse changes from another address, see `is_other_address`."""

    def __init__(
        self,
        app: ASGIApp,
        public_url: Callable[[], Optional[str]],
        refuse: Callable[[Request], Awaitable[Response]],
    ) -> None:
        """Wrap the application.

        Args:
            app: The ASGI application that gets the requests.
            public_url: Returns the configured public URL of the server, if any.
            refuse: Creates the answer to a refused request.
        """
        self.app = app
        self.public_url = public_url
        self.refuse = refuse

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Pass on the request, or refuse it.

        Args:
            scope: The scope of the connection.
            receive: Channel to receive messages from the client.
            send: Channel to send messages to the client.
        """
        if scope["type"] == "http":
            headers = Headers(scope=scope)
            if is_other_address(scope["method"], headers, self.public_url):
                # Without the path, the one of Ingress is a credential
                logger.warning(
                    "Refused a {} request from another address: origin {!r}, host {!r}",
                    scope["method"],
                    headers.get("Origin"),
                    headers.get("Host"),
                )
                response = await self.refuse(Request(scope))
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)

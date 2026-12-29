"""Protect EOS and EOSdash against foreign web pages in the browser of a user, if it is set up.

EOS and EOSdash have no login. Two settings close ways that a foreign page can use:

- `server.trusted_hosts`: a page whose host name points to the address of EOS (DNS rebinding).
- `server.frame_ancestors`: a page that shows EOSdash in a frame.
"""

import ipaddress
import socket
from collections.abc import Awaitable, Callable
from urllib.parse import urlsplit

from loguru import logger
from starlette.datastructures import Headers, MutableHeaders
from starlette.requests import Request
from starlette.responses import Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from akkudoktoreos.server.server import ServerCommonSettings


def _host_name(host: str) -> str:
    """Return the name in a `Host` header in lower case, without port and final dot."""
    try:
        return (urlsplit(f"//{host.strip()}").hostname or "").removesuffix(".")
    except ValueError:
        return ""


def is_trusted_host(host: str, settings: ServerCommonSettings) -> bool:
    """Tell if a request may use this host to reach the server.

    With DNS rebinding, a foreign page lets its own host name point to the address of the server. For
    the browser, the server then belongs to that page. The name in `Host` is the only trace of it: the
    page can set all other headers, also `X-Forwarded-Host`. An IP address can not be rebound.

    Args:
        host: The `Host` header of the request.
        settings: The server settings.

    Returns:
        bool: True if `server.trusted_hosts` is not set, or if the host is an IP address, localhost,
        the name of this computer or container, a host of the server settings or in the list.
    """
    if settings.trusted_hosts is None:
        return True
    name = _host_name(host)
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        pass
    public_urls = (settings.eos_public_url, settings.eosdash_public_url)
    trusted = [
        "localhost",
        socket.gethostname(),  # Home Assistant reaches the add-on by it
        settings.host,
        settings.eosdash_host,
        *(urlsplit(url).netloc for url in public_urls if url),
        *settings.trusted_hosts,
    ]
    return name != "" and name in map(_host_name, trusted)


class TrustedHostMiddleware:
    """Refuse the requests to unknown host names, see `is_trusted_host`."""

    def __init__(
        self,
        app: ASGIApp,
        settings: Callable[[], ServerCommonSettings],
        refuse: Callable[[Request], Awaitable[Response]],
    ) -> None:
        """Wrap the application.

        Args:
            app: The ASGI application that gets the requests.
            settings: Returns the current server settings.
            refuse: Creates the answer to a refused request.
        """
        self.app = app
        self.settings = settings
        self.refuse = refuse

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Pass on the request, or refuse it.

        Args:
            scope: The scope of the connection.
            receive: Channel to receive messages from the client.
            send: Channel to send messages to the client.
        """
        if scope["type"] == "http":
            host = Headers(scope=scope).get("Host", "")
            if not is_trusted_host(host, self.settings()):
                # Without the path, the one of Ingress is a credential
                logger.warning(
                    "Refused a {} request to the host {!r}, it is not in 'server.trusted_hosts'",
                    scope["method"],
                    host,
                )
                response = await self.refuse(Request(scope))
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


class FrameAncestorsMiddleware:
    """Tell the browser which pages may show the server in a frame, see `server.frame_ancestors`.

    Only the page for an unhandled error (500) goes out without the header: Starlette creates it
    outside of all middlewares. There is nothing to click in it.
    """

    def __init__(self, app: ASGIApp, settings: Callable[[], ServerCommonSettings]) -> None:
        """Wrap the application.

        Args:
            app: The ASGI application that gets the requests.
            settings: Returns the current server settings.
        """
        self.app = app
        self.settings = settings

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Pass on the request, and add the header to its answer.

        Args:
            scope: The scope of the connection.
            receive: Channel to receive messages from the client.
            send: Channel to send messages to the client.
        """
        origins = self.settings().frame_ancestors if scope["type"] == "http" else None
        if origins is None:
            await self.app(scope, receive, send)
            return
        policy = " ".join(["frame-ancestors 'self'", *origins])

        async def send_with_policy(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message).append("Content-Security-Policy", policy)
            await send(message)

        await self.app(scope, receive, send_with_policy)

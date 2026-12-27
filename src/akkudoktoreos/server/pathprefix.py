"""Path prefix that a reverse proxy strips from the requests to EOS and EOSdash."""

import re

from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

# Path prefix accepted from a request header
_PATH_PREFIX = re.compile(r"(?:/[A-Za-z0-9._~-]+)+/?")


def valid_path_prefix(value: str) -> str:
    """Return the path prefix of a request header without a trailing slash.

    Args:
        value: The value of the header.

    Returns:
        str: The path prefix, or an empty string if the value is not a valid one.
    """
    return value.rstrip("/") if _PATH_PREFIX.fullmatch(value) else ""


class PathPrefixMiddleware:
    """Set the root path of a request from its `X-Forwarded-Prefix` header.

    FastAPI uses the root path for the links of the API documentation and as the server of the
    API description. Requests without a valid header are passed on unchanged.
    """

    def __init__(self, app: ASGIApp) -> None:
        """Wrap the application.

        Args:
            app: The ASGI application that gets the requests.
        """
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Pass on the request with its root path.

        Args:
            scope: The scope of the connection.
            receive: Channel to receive messages from the client.
            send: Channel to send messages to the client.
        """
        if scope["type"] == "http":
            prefix = valid_path_prefix(Headers(scope=scope).get("X-Forwarded-Prefix", ""))
            if prefix:
                # In ASGI, the path includes the root path. The proxy has stripped it, so add it
                # again. Otherwise a prefix such as /v1 is taken from the path of the route.
                scope = {**scope, "root_path": prefix, "path": prefix + scope["path"]}
        await self.app(scope, receive, send)

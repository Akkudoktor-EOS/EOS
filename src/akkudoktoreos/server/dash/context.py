import hashlib
import os
from contextvars import ContextVar
from pathlib import Path
from typing import Awaitable, Callable, Optional

from loguru import logger
from platformdirs import user_config_dir
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

from akkudoktoreos.server.pathprefix import valid_path_prefix

# Home assistant token, if running under Home Assistant
HASSIO_TOKEN = os.environ.get("HASSIO_TOKEN")

# Root path without Ingress
ROOT_PATH = "/"

# Root path of the current request. Every visitor has an own one under Ingress.
_request_root_path: ContextVar[str] = ContextVar("request_root_path", default=ROOT_PATH)

# EOSdash path prefix
EOSDASH_ROOT = "eosdash/"

# Directory of the packaged assets
ASSETS_DIRECTORY = Path(__file__).parent / "assets"

# Directory to export files to, or to import files from
export_import_directory = (
    Path(os.environ.get("EOS_DATA_DIR", user_config_dir("net.akkudoktor.eosdash", "akkudoktor")))
    if not HASSIO_TOKEN
    else Path("/data")
)


def _path_below(prefix: str, path: str) -> str:
    """Return the path of a request including the prefix, as ASGI expects it with a root path.

    Most proxies strip the prefix, some keep it. With a prefix such as `/eosdash`, the start of the
    own routes, a stripped `/eosdash/about` looks like a kept prefix. The prefix is only taken as
    kept there if the rest is a path of EOSdash, too.

    Args:
        prefix: The path prefix without a trailing slash.
        path: The path the proxy requested.

    Returns:
        str: The path with the prefix.
    """
    own_root = f"/{EOSDASH_ROOT}"
    if path == prefix or path.startswith(f"{prefix}/"):
        rest = path[len(prefix) :]
        is_own_path = rest in ("", "/", "/favicon.ico") or rest.startswith(own_root)
        if is_own_path or not path.startswith(own_root):
            return path
    return prefix + path


class IngressMiddleware(BaseHTTPMiddleware):
    """Middleware to handle Home Assistant Ingress path prefixes.

    This middleware enables FastHTML applications to work seamlessly both with
    and without Home Assistant Ingress. When deployed as a Home Assistant add-on
    with Ingress enabled, it automatically handles the path prefix routing.

    Home Assistant Ingress proxies add-on traffic through paths like
    `/api/hassio_ingress/<token>/`, which requires setting the application's
    root_path for correct URL generation. This middleware detects the Ingress
    path from the X-Forwarded-Prefix or X-Ingress-Path header and configures the request scope
    accordingly.

    When running standalone (development or direct access), the middleware
    passes requests through unchanged, allowing normal operation.

    Attributes:
        None

    Examples:
        >>> from fasthtml.common import FastHTML
        >>> from starlette.middleware import Middleware
        >>>
        >>> app = FastHTML(middleware=[Middleware(IngressMiddleware)])
        >>>
        >>> @app.get("/")
        >>> def home():
        ...     return "Hello World"

    Notes:
        - All htmx and route URLs should use relative paths (e.g., "/api/data")
        - The middleware automatically adapts to both Ingress and direct access
        - No code changes needed when switching between deployment modes
    """

    async def dispatch(
        self, request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        """Process the request and set root_path if running under Ingress.

        Args:
            request: The incoming Starlette Request object.
            call_next: Callable to invoke the next middleware or route handler.

        Returns:
            Response: The response from the application after processing.

        Note:
            Home Assistant supplies the Ingress path in X-Forwarded-Prefix or,
            on older versions, X-Ingress-Path. Invalid paths are ignored.
        """
        ingress_path = valid_path_prefix(
            request.headers.get("X-Forwarded-Prefix") or request.headers.get("X-Ingress-Path") or ""
        )

        # Otherwise, root_path remains empty (normal operation)
        if ingress_path:
            request.scope["root_path"] = ingress_path
            request.scope["path"] = _path_below(ingress_path, request.scope["path"])

        # The handler runs in a copy of this context
        token = _request_root_path.set(ingress_path or ROOT_PATH)
        try:
            return await call_next(request)
        finally:
            _request_root_path.reset(token)


# Helper functions
def request_url_for(path: str, root_path: Optional[str] = None) -> str:
    """Generate a full URL including the root_path.

    Args:
        path: Relative path **inside the app** (e.g., "eosdash/footer" or "eosdash/assets/logo.png").
        root_path: Root path. Defaults to the one of the current request.

    Returns:
        str: Absolute URL including the root_path.
    """
    if root_path is None:
        root_path = _request_root_path.get()

    # Normalize root path
    root_path = root_path.rstrip("/") + "/"

    # Normalize path
    if path.startswith(root_path):
        # Strip root_path prefix
        path = path[len(root_path) :]

    # Remove leading / if any
    path = path.lstrip("/")

    # Strip EOSDASH_ROOT if present
    if path.startswith(EOSDASH_ROOT):
        path = path[len(EOSDASH_ROOT) :]

    # Build final URL
    result = root_path + EOSDASH_ROOT + path.lstrip("/")

    # Normalize accidental double slashes (except leading)
    while "//" in result[1:]:
        result = result.replace("//", "/")

    # The ingress path is a credential, do not log it
    logger.debug(f"URL for path '{path}'")

    return result


def display_parameters(data: Optional[dict], *names: str) -> dict:
    """Pick the parameters of a GET request that only select what is displayed.

    FastHTML passes the query to the handler like the data of a POST request. A link must never
    execute an action, so everything else is left out.

    Args:
        data (Optional[dict]): The request data.
        names (str): Names of the display parameters.

    Returns:
        dict: The display parameters the request has.
    """
    return {name: data[name] for name in names if name in data} if data else {}


def safe_asset_path(filepath: str) -> Path:
    """Return a safe filesystem path for an asset under dash/assets/.

    This prevents directory traversal attacks by restricting paths to
    the assets folder.

    Args:
        filepath (str): Relative asset path requested by the client.

    Returns:
        Path: Absolute Path object pointing to the asset file.

    Raises:
        ValueError: If the filepath leads outside of the assets folder.
    """
    asset_path = (ASSETS_DIRECTORY / filepath).resolve()
    if not asset_path.is_relative_to(ASSETS_DIRECTORY.resolve()):
        raise ValueError(f"Forbidden file path: {filepath}")
    return asset_path


def asset_version(asset_path: Path) -> str:
    """Return the version of an asset for its URL.

    Args:
        asset_path (Path): Path of the asset file.

    Returns:
        str: A short hash of the content. It changes with the content.
    """
    return hashlib.sha256(asset_path.read_bytes()).hexdigest()[:12]

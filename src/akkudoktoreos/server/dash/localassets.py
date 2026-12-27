"""The third-party scripts and styles of EOSdash, served by EOSdash itself.

FastHTML and MonsterUI link their scripts and styles on content delivery networks. EOSdash replaces
these links by files in ``assets/vendor``, so that it works without internet access and no third
party learns who opens it. ``scripts/update_dash_assets.py`` downloads the files and builds the
stylesheets.
"""

import hashlib
from typing import Any

from fasthtml.common import FT, Link, flat_xt, ft_hx

from akkudoktoreos.server.dash.context import ASSETS_DIRECTORY, request_url_for

VENDOR_DIRECTORY = ASSETS_DIRECTORY / "vendor"

_JSDELIVR = "https://cdn.jsdelivr.net"
_HIGHLIGHT = f"{_JSDELIVR}/gh/highlightjs/cdn-release@11.9.0/build"
_HIGHLIGHT_COPY = f"{_JSDELIVR}/gh/arronhunt/highlightjs-copy/dist"

# The Tailwind classes that EOSdash and MonsterUI use
STYLESHEET = "eosdash.css"

# Links of FastHTML and MonsterUI, and the file that replaces each. None: EOSdash does not need it.
VENDOR_FILES: dict[str, str | None] = {
    f"{_JSDELIVR}/npm/htmx.org@2.0.7/dist/htmx.js": "htmx.min.js",
    f"{_JSDELIVR}/gh/answerdotai/fasthtml-js@1.0.13/fasthtml.js": "fasthtml.js",
    f"{_JSDELIVR}/npm/franken-ui@2.0.0/dist/css/core.min.css": "franken-ui.min.css",
    f"{_JSDELIVR}/npm/franken-ui@2.0.0/dist/js/core.iife.js": "franken-ui.js",
    f"{_JSDELIVR}/npm/franken-ui@2.0.0/dist/js/icon.iife.js": "franken-ui-icon.js",
    f"{_HIGHLIGHT}/highlight.min.js": "highlight.min.js",
    f"{_HIGHLIGHT}/styles/atom-one-light.css": "highlight-light.css",
    f"{_HIGHLIGHT}/styles/atom-one-dark.css": "highlight-dark.css",
    f"{_HIGHLIGHT_COPY}/highlightjs-copy.min.js": "highlight-copy.min.js",
    f"{_HIGHLIGHT_COPY}/highlightjs-copy.min.css": "highlight-copy.min.css",
    # Part of highlight.min.js
    f"{_HIGHLIGHT}/languages/python.min.js": None,
    # Only the classes that EOSdash and MonsterUI use
    f"{_JSDELIVR}/npm/daisyui@4.12.24/dist/full.min.css": "daisyui.css",
    # Built the classes in the browser, replaced by the stylesheet
    "https://cdn.tailwindcss.com/3.4.17": None,
}

# Configures the Tailwind script, which is left out
_TAILWIND_CONFIG = "tailwind.config ="


class LocalElement:
    """A header element whose link depends on the Ingress path of the request.

    The page headers are created once for all requests, so the link is built when the page is
    rendered. It has a hash of the file, so browsers may keep the file until it changes.
    """

    def __init__(self, element: FT, attribute: str, filename: str) -> None:
        """Remember the element and the file it links.

        Args:
            element: The element to render.
            attribute: The attribute with the link, ``src`` or ``href``.
            filename: Name of the file in ``assets/vendor``.
        """
        content = (VENDOR_DIRECTORY / filename).read_bytes()
        self.element = element
        self.attribute = attribute
        self.path = (
            f"/eosdash/assets/vendor/{filename}?v={hashlib.sha256(content).hexdigest()[:12]}"
        )

    def __ft__(self) -> FT:
        """Build the element for the current request."""
        attributes = {**self.element.attrs, self.attribute: request_url_for(self.path)}
        return ft_hx(self.element.tag, *self.element.children, **attributes)


def localize_headers(headers: Any) -> list[Any]:
    """Replace the external links of page headers by files of EOSdash.

    Args:
        headers: The header elements, may be nested.

    Returns:
        The header elements without external links, and the stylesheet as the last one: its
        utility classes have to win over the other styles.

    Raises:
        ValueError: If a header has an unknown external link, e.g. after an update of MonsterUI.
    """
    local: list[Any] = []
    for header in flat_xt(headers):
        attributes = header.attrs if isinstance(header, FT) else {}
        attribute = next((name for name in ("src", "href") if name in attributes), None)
        if attribute is None:
            if not (isinstance(header, FT) and _TAILWIND_CONFIG in str(header.children)):
                local.append(header)
            continue
        url = attributes[attribute]
        if url not in VENDOR_FILES:
            raise ValueError(
                f"No local file for '{url}'. Add it to VENDOR_FILES and "
                "scripts/update_dash_assets.py."
            )
        filename = VENDOR_FILES[url]
        if filename is not None:
            local.append(LocalElement(header, attribute, filename))
    local.append(LocalElement(Link(rel="stylesheet"), "href", STYLESHEET))
    return local

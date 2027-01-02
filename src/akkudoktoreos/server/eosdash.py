import argparse
import os
import sys
import traceback
from pathlib import Path
from typing import Optional, TypeVar, Union
from uuid import UUID

import psutil
import requests
import uvicorn
from fasthtml.common import (
    Base,
    Button,
    FileResponse,
    Form,
    JSONResponse,
    Label,
    Meta,
    Option,
    Script,
    Select,
    Style,
)
from loguru import logger
from monsterui.core import FastHTML, Theme
from monsterui.franken import ButtonT, Div
from starlette.middleware import Middleware
from starlette.middleware.gzip import GZipMiddleware
from starlette.requests import Request
from starlette.responses import RedirectResponse, Response

from akkudoktoreos.core.coreabc import get_config
from akkudoktoreos.core.logabc import LOGGING_LEVELS
from akkudoktoreos.core.logging import (
    logging_track_config,
    logging_until_configured,
    uvicorn_log_config,
)
from akkudoktoreos.core.version import __version__

# Pages
from akkudoktoreos.server.dash.about import About
from akkudoktoreos.server.dash.admin import Admin

# helpers
from akkudoktoreos.server.dash.bokeh import (
    BOKEHJS_FILENAME,
    BOKEHJS_FILEPATH,
    RELEASE_CHARTS_JS,
    BokehJS,
)
from akkudoktoreos.server.dash.components import AssetScript, Page, TabLoader
from akkudoktoreos.server.dash.configuration import Configuration, config_options
from akkudoktoreos.server.dash.context import (
    IngressMiddleware,
    asset_version,
    display_parameters,
    request_url_for,
    safe_asset_path,
)
from akkudoktoreos.server.dash.footer import Footer
from akkudoktoreos.server.dash.plan import Plan
from akkudoktoreos.server.dash.prediction import Prediction, PredictionDetails
from akkudoktoreos.server.dash.profile import Profile
from akkudoktoreos.server.dash.translation import (
    COOKIE_NAME,
    LANGUAGE,
    LANGUAGES,
    LanguageMiddleware,
)
from akkudoktoreos.server.dash.translation import translate as tr
from akkudoktoreos.server.dash.wizard import WIZARD_PATH, Wizard, get_readiness
from akkudoktoreos.server.requestaddress import RequestAddressMiddleware
from akkudoktoreos.server.server import (
    get_default_host,
    switch_user,
    wait_for_port_free,
)
from akkudoktoreos.server.trustedhosts import (
    FrameAncestorsMiddleware,
    TrustedHostMiddleware,
)
from akkudoktoreos.utils.stringutil import str2bool

# Config is the EOS configuration
# Config uses sysv args for initialisation
# sysv host and port is set for EOSdash but expected to be set for EOS
logging_until_configured()
config_eos = get_config(init=True)


# ------------------------------------
# Logging configuration at import time
# ------------------------------------

logger.remove()
logging_track_config(config_eos, "logging", None, None)
config_eos.track_nested_value("/logging", logging_track_config)


# ----------------------------
# Safe argparse at import time
# ----------------------------

parser = argparse.ArgumentParser(description="Start EOSdash server.")

parser.add_argument(
    "--host",
    type=str,
    help="Host for the EOSdash server (default: value from config)",
)
parser.add_argument(
    "--port",
    type=int,
    help="Port for the EOSdash server (default: value from config)",
)
parser.add_argument(
    "--eos-host",
    type=str,
    help="Host of the EOS server (default: value from config)",
)
parser.add_argument(
    "--eos-port",
    type=int,
    help="Port of the EOS server (default: value from config)",
)
parser.add_argument(
    "--log_level",
    type=str,
    default="INFO",
    help='Log level for the server. Options: "critical", "error", "warning", "info", "debug", "trace" (default: "INFO")',
)
parser.add_argument(
    "--access_log",
    type=str2bool,
    default=False,
    help="Enable or disable access logging. Options: True or False (default: False)",
)
parser.add_argument(
    "--reload",
    type=str2bool,
    default=False,
    help="Enable or disable auto-reload. Useful for development. Options: True or False (default: False)",
)
parser.add_argument(
    "--run_as_user",
    type=str,
    help="The unprivileged user account the EOSdash server shall run if started in root-level.",
)


# Command line arguments
args: argparse.Namespace
args_unknown: list[str]
args, args_unknown = parser.parse_known_args()


# -----------------------------
# Prepare config at import time
# -----------------------------

# Set EOS config to actual environment variable & config file content
try:
    config_eos.reset_settings()
except ValueError:
    # get_config() reported the invalid value. EOSdash runs with the default configuration like
    # EOS, so that the user can see and correct it.
    logger.warning("The configuration file holds an invalid value and is not in use.")

# Setup parameters from args, config_eos and default
# Remember parameters in config
config_eosdash = {}

# Setup EOSdash logging level - first to have the other logging messages logged
# - log level
if args and args.log_level is not None:
    config_eosdash["log_level"] = args.log_level.upper()
else:
    config_eosdash["log_level"] = "info"
# Ensure log_level from command line is in config settings
if config_eosdash["log_level"] in LOGGING_LEVELS:
    # Setup console logging level using nested value
    # - triggers logging configuration by logging_track_config
    config_eos.set_nested_value("logging/console_level", config_eosdash["log_level"])
    logger.debug(
        f"logging/console_level configuration set by argument to {config_eosdash['log_level']}"
    )

# Setup EOS server host
if args and args.eos_host:
    config_eosdash["eos_host"] = args.eos_host
elif config_eos.server.host:
    config_eosdash["eos_host"] = str(config_eos.server.host)
else:
    config_eosdash["eos_host"] = get_default_host()

# Setup EOS server port
if args and args.eos_port:
    config_eosdash["eos_port"] = args.eos_port
elif config_eos.server.port:
    config_eosdash["eos_port"] = config_eos.server.port
else:
    config_eosdash["eos_port"] = 8503

# - EOSdash host
if args and args.host:
    config_eosdash["eosdash_host"] = args.host
elif config_eos.server.eosdash_host:
    config_eosdash["eosdash_host"] = str(config_eos.server.eosdash_host)
else:
    config_eosdash["eosdash_host"] = get_default_host()

# - EOS port
if args and args.port:
    config_eosdash["eosdash_port"] = args.port
elif config_eos.server.eosdash_port:
    config_eosdash["eosdash_port"] = config_eos.server.eosdash_port
else:
    config_eosdash["eosdash_port"] = 8504

# - access log
if args and args.access_log:
    config_eosdash["access_log"] = args.access_log
else:
    config_eosdash["access_log"] = False

# - reload
if args is None and args.reload is None:
    config_eosdash["reload"] = False
else:
    config_eosdash["reload"] = args.reload


# ---------------------
# Prepare FastHTML app
# ---------------------

# The favicon for EOSdash
favicon_filepath = Path(__file__).parent.joinpath("dash/assets/favicon/favicon.ico")
if not favicon_filepath.exists():
    raise ValueError(f"Does not exist {favicon_filepath}")


# Add Bokeh headers
# Get frankenui and tailwind headers via CDN using Theme.green.headers()
hdrs = (
    BokehJS(),
    Script(RELEASE_CHARTS_JS),
    AssetScript("menu.js"),
    AssetScript("requests.js"),
    # The script locks these parts of the page with `inert`. Only a longer wait shows.
    Style(
        "#page-content[inert], #dashboard-menu[inert], #dashboard-controls[inert] "
        "{ opacity: 0.6; transition: opacity 0.2s 0.3s; }"
    ),
    Theme.green.headers(highlightjs=True),
    # MonsterUI runs hljs.highlightAll() on every swap. On the Config page that takes seconds, as
    # the copy button makes the browser compute the styles again for every block. So highlight
    # only the blocks that show, and the others when their section is opened. The summary of a
    # closed section shows, too. MonsterUI's script is a module and runs after this one. It adds the
    # copy buttons and then calls highlightAll(). A section that comes back open sends its event
    # before that. A block highlighted then would never get its button.
    Script("""
    (function () {
        if (!window.hljs) return;
        let ready = false;
        function isHidden(block) {
            let section = block.closest('details:not([open])');
            while (section) {
                const summary = section.querySelector(':scope > summary');
                if (!summary || !summary.contains(block)) return true;
                section = section.parentElement.closest('details:not([open])');
            }
            return false;
        }
        function highlightShown() {
            if (!ready) return;
            document.querySelectorAll('pre code:not(.nohighlight):not([data-highlighted])')
                .forEach(block => { if (!isHidden(block)) hljs.highlightElement(block); });
        }
        hljs.highlightAll = () => { ready = true; highlightShown(); };
        // The event does not bubble
        document.addEventListener('toggle', highlightShown, true);
        // htmx saves a page as text for **Back**. The text has the copy buttons, but not their click
        // handlers. So remove the buttons and highlight the blocks that show again.
        document.addEventListener('htmx:historyRestore', event => {
            if (event.detail.cacheMiss) return;
            document.querySelectorAll('pre code[data-highlighted]').forEach(block => {
                block.parentElement.querySelectorAll('.hljs-copy-container, .hljs-copy-alert')
                    .forEach(element => element.remove());
                block.textContent = block.textContent;
                block.removeAttribute('data-highlighted');
            });
            highlightShown();
        });
    })();
    """),
    # Highlight.js creates its own copy controls after the server renders the wizard.
    # Keep those controls in the wizard's request-local language, including after a copy.
    Script("""
    document.addEventListener('DOMContentLoaded', () => {
        function localizeCopyControls() {
            const wizard = document.getElementById('wizard');
            if (!wizard) return;
            wizard.querySelectorAll('.hljs-copy-button').forEach(button => {
                const text = button.dataset.copied === 'true'
                    ? wizard.dataset.copiedLabel : wizard.dataset.copyLabel;
                if (text && button.textContent !== text) button.textContent = text;
            });
            wizard.querySelectorAll('.hljs-copy-alert').forEach(alert => {
                if (wizard.dataset.copyAlert && alert.textContent !== wizard.dataset.copyAlert)
                    alert.textContent = wizard.dataset.copyAlert;
            });
        }
        new MutationObserver(localizeCopyControls).observe(document.body, {
            childList: true, subtree: true, attributes: true, attributeFilter: ['data-copied']
        });
        localizeCopyControls();
    });
    """),
    # Keep the scroll position when a control on the page replaces the page content.
    # Without this the content is shorter for a moment (plots not yet rendered,
    # sections closed) and the browser clamps the scroll position to the bottom.
    Script("""
    (function () {
        let saved = null;
        function scroller(el) {
            for (let e = el.parentElement; e; e = e.parentElement) {
                const overflowY = getComputedStyle(e).overflowY;
                if (overflowY === "auto" || overflowY === "scroll") return e;
            }
            return document.scrollingElement;
        }
        document.addEventListener("htmx:beforeSwap", (evt) => {
            const target = evt.detail.target;
            const elt = (evt.detail.requestConfig && evt.detail.requestConfig.elt) || evt.detail.elt;
            saved = null;
            if (!evt.detail.shouldSwap) return;
            // Only for controls inside the page content, navigation still starts at the top
            if (!target || target.id !== "page-content" || !elt || !target.contains(elt)) return;
            const s = scroller(target);
            saved = { target: target, s: s, top: s.scrollTop };
            target.style.minHeight = target.offsetHeight + "px";
        });
        document.addEventListener("htmx:afterSettle", () => {
            if (!saved) return;
            const { target, s, top } = saved;
            saved = null;
            s.scrollTop = top;
            // Give the plots time to render before the content may shrink again
            setTimeout(() => { target.style.minHeight = ""; }, 1500);
        });
    })();
    """),
    # Home Assistant answers with "Referrer-Policy: no-referrer". The browser would then send the
    # language form with the origin "null" instead of the own address.
    Meta(name="referrer", content="same-origin"),
    # htmx saves the whole page into the session storage before each search on the Config page.
    # That page has up to about 1.3 million characters, and the storage holds about 5 million.
    # So the default of 10 pages does not fit, and htmx reports `htmx:historyCacheError`.
    # 2 pages need about 2.5 million characters.
    Meta(name="htmx-config", content='{"historyCacheSize": 2}'),
    # The session storage outlives a page load, e.g. the one after the language form. htmx would
    # then save the new page under the address of the page before, and **Back** would show the
    # wrong cards or the language before. So each page load starts with its own address and no
    # saved page. **Back** to an older page loads that page from EOSdash. The browser can also
    # bring back a page from its back/forward cache without a page load. That page loads again.
    Script("""
    try {
        sessionStorage.removeItem("htmx-history-cache");
        sessionStorage.setItem(
            "htmx-current-path-for-history", location.pathname + location.search);
    } catch (error) {
        // The browser refuses the storage. Then htmx saves no page.
    }
    window.addEventListener("pageshow", (event) => {
        if (event.persisted) {
            location.reload();
        }
    });
    """),
    # htmx shows no error answers. Without a message, all buttons would just do nothing.
    Script("""
    document.addEventListener("htmx:responseError", (evt) => {
        if (evt.detail.xhr.status === 403) alert(evt.detail.xhr.responseText);
    });
    """),
)


async def _refuse_other_address(request: Request) -> Response:
    """Answer a change that comes from another address."""
    return Response(
        tr(
            "EOSdash refused this request, because the browser sent it from another address. "
            "Behind a reverse proxy, let it pass on the host, or set "
            "'server.eosdash_public_url' and restart EOSdash."
        ),
        status_code=403,
        media_type="text/plain",
    )


async def _refuse_unknown_host(request: Request) -> Response:
    """Answer a request to a host name that is not trusted."""
    return Response(
        tr(
            "EOSdash does not know the host name of this request. Add it to "
            "'server.trusted_hosts' and restart EOSdash, or open EOSdash by its IP address."
        ),
        status_code=403,
        media_type="text/plain",
    )


# The EOSdash application
app: FastHTML = FastHTML(
    title="EOSdash",  # Default page title
    hdrs=hdrs,  # Additional FT elements to add to <HEAD>
    # htmx=True,  # Include HTMX header?
    # htmx 2: the wizard passes its step to the configuration cards through inherited hx-vals,
    # which htmx 4 (the default from python-fasthtml 0.15 on) no longer inherits implicitly.
    htmx4=False,
    middleware=[
        Middleware(FrameAncestorsMiddleware, settings=lambda: config_eos.server),
        Middleware(IngressMiddleware),
        Middleware(LanguageMiddleware),
        Middleware(
            TrustedHostMiddleware,
            settings=lambda: config_eos.server,
            refuse=_refuse_unknown_host,
        ),
        Middleware(
            RequestAddressMiddleware,
            public_url=lambda: config_eos.server.eosdash_public_url,
            refuse=_refuse_other_address,
        ),
        # A low level: the Config page is over 1 MB of repetitive HTML, and EOSdash also runs on
        # small computers. The last one: IngressMiddleware turns each answer into a stream, and
        # minimum_size has no effect on a stream
        Middleware(GZipMiddleware, minimum_size=1000, compresslevel=4),
    ],
    secret_key=os.getenv("EOS_SERVER__EOSDASH_SESSKEY"),  # Signing key for sessions
)


def eos_server() -> tuple[str, int]:
    """Retrieves the EOS server host and port configuration.

    Takes values from `config_eos.server` or default.

    Returns:
        tuple[str, int]: A tuple containing:
            - `eos_host` (str): The EOS server hostname or IP.
            - `eos_port` (int): The EOS server port.
    """
    return config_eosdash["eos_host"], config_eosdash["eos_port"]


# The whole page of EOSdash: the base for relative links, a script and the dashboard.
DashboardPage = tuple[Optional[Base], Script, Div]
PageContent = TypeVar("PageContent")


# -------------------------------------------------------------------
# Routes
# -------------------------------------------------------------------


@app.get("/favicon.ico")
def get_eosdash_favicon(request: Request):  # type: ignore
    """Get the EOSdash favicon.

    Args:
        request (Request): The incoming FastHTML request.

    Returns:
        FileResponse: The favicon file.
    """
    return FileResponse(path=favicon_filepath)


# Path of the Plan page.
PLAN_PATH = "/eosdash/plan"

# Areas of the readiness that EOS needs for a plan. The others stay open on systems that work: the
# weather forecast is optional, and measurements can come from the REST API without an adapter.
SETUP_AREAS = ("location", "horizon", "pv", "prices", "load", "devices")


def plan_is_missing(eos_host: str, eos_port: Union[str, int]) -> bool:
    """Tell whether the EOS server answers that it has no plan.

    EOS can have one although its energy management is disabled: ``POST /v1/optimize`` makes a
    plan in each mode.

    Args:
        eos_host: The hostname or IP of the EOS server.
        eos_port: The port of the EOS server.

    Returns:
        True if EOS has no plan. False if it has one, or if this is unknown because EOS does not
        answer or fails.
    """
    try:
        result = requests.get(f"http://{eos_host}:{eos_port}/v1/energy-management/plan", timeout=10)
    except requests.exceptions.RequestException:
        return False
    return result.status_code == 404


def start_path() -> str:
    """Return the path of the menu tab that the start page opens.

    Returns:
        The path of the setup assistant while EOS has no plan and can not make one with its
        configuration. Else the path of the Plan page, also if EOS does not answer or fails: that
        page shows the error.
    """
    server = eos_server()
    readiness = get_readiness(*server)
    if readiness is None or not any(readiness.areas.get(area) for area in SETUP_AREAS):
        return PLAN_PATH
    return WIZARD_PATH if plan_is_missing(*server) else PLAN_PATH


@app.get("/")
def get_eosdash(request: Request) -> DashboardPage:
    """Serve the start page. It opens the setup assistant or the Plan page.

    Args:
        request (Request): The incoming FastHTML request.

    Returns:
        DashboardPage: The whole page with navigation links and footer.
    """
    path = start_path()
    return dashboard(request, TabLoader(path), path)


def is_htmx_swap(request: Request) -> bool:
    """Tell whether htmx asks for the content of a tab for a swap in the page.

    htmx sends the header HX-Request with each of its requests. That includes the request for
    a page that is missing in its history cache. That request also has the header
    HX-History-Restore-Request.
    """
    restore = "hx-history-restore-request" in request.headers
    return "hx-request" in request.headers and not restore


def dashboard(
    request: Request, content: Union[Div, str], active_path: Optional[str] = None
) -> DashboardPage:
    """Build the whole page of EOSdash with the content in its content area.

    Args:
        request (Request): The incoming FastHTML request.
        content (Union[Div, str]): The content of a tab.
        active_path (Optional[str]): The path of that tab. Defaults to the path of the request.

    Returns:
        DashboardPage: The whole page with navigation links and footer.
    """
    root_path: str = request.scope.get("root_path", "")

    return (
        Base(href=f"{root_path}/") if root_path else None,
        Script(f"document.documentElement.lang = '{LANGUAGE.get()}';"),
        Page(
            None,
            {
                tr("Plan"): PLAN_PATH,
                tr("Prediction"): "/eosdash/prediction",
                tr("Config"): "/eosdash/configuration",
                tr("Profiles"): "/eosdash/profile",
                tr("Setup"): WIZARD_PATH,
                tr("Admin"): "/eosdash/admin",
                tr("About"): "/eosdash/about",
            },
            content,
            Footer(*eos_server(), request.url.hostname or "localhost", api_link=not root_path),
            "/eosdash/footer",
            active_path=active_path or request.scope["path"].removeprefix(root_path),
            controls=Form(
                Label(tr("Language"), fr="dashboard-language", cls="text-sm"),
                Select(
                    *(
                        Option(label, value=code, selected=code == LANGUAGE.get())
                        for code, label in LANGUAGES.items()
                    ),
                    id="dashboard-language",
                    name="language",
                    cls="uk-select uk-form-small w-auto",
                ),
                Button(
                    tr("Apply"),
                    type="submit",
                    cls=f"{ButtonT.secondary} uk-button-small rounded-md",
                ),
                action=request_url_for("/eosdash/language"),
                method="post",
                id="dashboard-controls",
                cls="flex items-center justify-end gap-2",
            ),
        ),
    )


def tab_page(request: Request, content: PageContent) -> Union[PageContent, DashboardPage]:
    """Answer a route of a menu tab with the content for a swap of htmx, else the whole page.

    A reload, a new browser tab and a bookmark ask for the path of a menu tab. htmx asks for it
    too when a page is missing in its history cache. Each request needs the menu and the
    footer around the content.
    """
    if is_htmx_swap(request):
        return content
    return dashboard(request, content)


@app.post("/eosdash/language")
def post_eosdash_language(request: Request, language: str) -> Response:
    """Store a browser-local language preference without changing EOS settings.

    Args:
        request: Incoming request, including the ingress prefix.
        language: Explicitly selected supported language.

    Returns:
        A redirect to the dashboard or a validation error for an unknown language.
    """
    if language not in LANGUAGES:
        return Response("Unsupported language", status_code=400)
    root = request.scope.get("root_path", "").rstrip("/")
    response = RedirectResponse(root + "/", status_code=303)
    response.set_cookie(
        COOKIE_NAME,
        language,
        max_age=31536000,
        path=root + "/",
        httponly=True,
        samesite="lax",
        secure=request.url.scheme == "https",
    )
    return response


@app.get("/eosdash/footer")
def get_eosdash_footer(request: Request):  # type: ignore
    """Serve the EOSdash Footer information.

    Args:
        request (Request): The incoming FastHTML request.

    Returns:
        Footer: The Footer component.
    """
    return Footer(
        *eos_server(),
        request.url.hostname or "localhost",
        api_link=not request.scope.get("root_path"),
    )


@app.get("/eosdash/about")
def get_eosdash_about(request: Request) -> Union[Div, DashboardPage]:
    """Serve the EOSdash About page.

    Args:
        request (Request): The incoming FastHTML request.

    Returns:
        The About page for a swap of htmx, and the whole page for each other request.
    """
    return tab_page(request, About())


@app.get("/eosdash/admin")
def get_eosdash_admin(request: Request) -> Union[Div, DashboardPage]:
    """Serve the EOSdash Admin page.

    Args:
        request (Request): The incoming FastHTML request.

    Returns:
        The Admin page for a swap of htmx, and the whole page for each other request.
    """
    return tab_page(request, Admin(*eos_server()))


@app.get("/eosdash/admin/reports/{report_id}")
def get_eosdash_report(report_id: str, download: bool = False) -> Response:
    """Serve the selected report through the dashboard's configured EOS connection.

    Args:
        report_id: UUID of the requested report as a string.
        download: Serve the report as an attachment when true.

    Returns:
        The JSON report, a 404 if unavailable, or a 502 if EOS cannot serve it.
    """
    try:
        identifier = UUID(report_id)
    except ValueError:
        return Response(tr("Report unavailable."), status_code=404)
    host, port = eos_server()
    url = f"http://{host}:{port}/v1/energy-management/reports/{identifier}"
    try:
        report = requests.get(url, params={"download": "true"} if download else {}, timeout=10)
        if report.status_code == 404:
            return Response(tr("Report unavailable."), status_code=404)
        report.raise_for_status()
    except requests.RequestException:
        return Response(tr("Could not load diagnostic reports."), status_code=502)
    headers = {"Cache-Control": "no-store"}
    if download:
        headers["Content-Disposition"] = report.headers.get(
            "Content-Disposition", f'attachment; filename="{identifier}.json"'
        )
    return Response(report.content, media_type="application/json", headers=headers)


def config_download(method: str, path: str, body: Optional[dict[str, str]] = None) -> Response:
    """Pass on the configuration of EOS as a download.

    Args:
        method: HTTP method of the request to EOS.
        path: Path of the endpoint of EOS.
        body: JSON body of the request.

    Returns:
        The configuration file, the refusal of EOS, or a 502 if EOS does not answer.
    """
    host, port = eos_server()
    headers = {"Cache-Control": "no-store"}
    try:
        export = requests.request(method, f"http://{host}:{port}{path}", json=body, timeout=10)
        if not export.ok:
            return Response(
                export.json()["detail"],
                status_code=export.status_code,
                media_type="text/plain",
                headers=headers,
            )
    except (requests.RequestException, KeyError):
        return Response(
            tr("Could not load the configuration."), status_code=502, media_type="text/plain"
        )
    headers["Content-Disposition"] = export.headers.get(
        "Content-Disposition", 'attachment; filename="eos_config.json"'
    )
    return Response(export.content, media_type="application/json", headers=headers)


@app.get("/eosdash/admin/config/export")
def get_eosdash_config_export() -> Response:
    """Serve the configuration of EOS with masked secrets as a download."""
    return config_download("GET", "/v1/config/export")


@app.post("/eosdash/admin/config/export")
def post_eosdash_config_export(data: dict) -> Response:
    """Serve the full backup of the configuration as a download.

    Args:
        data: The form: ``backup_password`` encrypts the backup, ``backup_password_repeat`` is the
            same password again.

    Returns:
        The backup, or a 400 if the passwords are not the same. See also `config_download`.
    """
    password = data.get("backup_password") or ""
    if password != (data.get("backup_password_repeat") or ""):
        return Response(
            tr("The passwords are not the same."), status_code=400, media_type="text/plain"
        )
    if not password:
        return config_download("GET", "/v1/config/export/secrets")
    return config_download("POST", "/v1/config/export/secrets", {"password": password})


@app.post("/eosdash/admin")
def post_eosdash_admin(request: Request, data: dict):  # type: ignore
    """Provide control data to the Admin page.

    Args:
        request (Request): The incoming FastHTML request.
        data (dict): User-submitted data from the Admin page.

    Returns:
        Admin: The Admin page component.
    """
    return Admin(*eos_server(), data)


@app.get("/eosdash/configuration/options/{options_source:path}")
def get_eosdash_configuration_options(  # type: ignore
    request: Request,
    options_source: str,
    search: str = "",
    select_id: str = "",
    name: str = "",
    current: str = "",
):
    """Serve a filtered <select> fragment for a select_lazy config field."""
    return config_options(options_source, search, select_id, name, current)


@app.get("/eosdash/configuration")
def get_eosdash_configuration(
    request: Request, search: str = "", dark: str = ""
) -> Union[Div, DashboardPage]:
    """Serve the EOSdash Config page.

    The route gives only the search text and the dark mode to the page.
    Then a GET request cannot change a configuration value.

    Args:
        request (Request): The incoming FastHTML request.
        search (str): The text of the search box. An empty text shows all cards.
        dark (str): "true" when the browser is in dark mode.

    Returns:
        The Config page for a swap of htmx, and the whole page for each other request.
    """
    return tab_page(request, Configuration(*eos_server(), {"search": search, "dark": dark}))


@app.put("/eosdash/configuration")
def put_eosdash_configuration(request: Request, data: dict):  # type: ignore
    """Update a configuration key/value pair.

    Args:
        request (Request): The incoming FastHTML request.
        data (dict): Dictionary containing 'key' and 'value' to trigger configuration update.

    Returns:
        Configuration: The Configuration page component with updated configuration, or the
            setup wizard if the update was sent from the wizard.
    """
    if data.get("wizard_step"):
        return Wizard(*eos_server(), data)
    return Configuration(*eos_server(), data)


@app.post("/eosdash/configuration")
def post_eosdash_configuration(request: Request, data: dict):  # type: ignore
    """Provide control data to the configuration page.

    Args:
        request (Request): The incoming FastHTML request.
        data (dict): User-submitted data from the configuration page.

    Returns:
        Configuration: The Configuration page component with updated configuration.
    """
    return Configuration(*eos_server(), data)


@app.get("/eosdash/profile")
def get_eosdash_profile(request: Request, data: dict) -> Union[Div, DashboardPage]:
    """Serve the EOSdash battery profile page.

    Args:
        request (Request): The incoming FastHTML request.
        data (dict): Optional query data (e.g. dark mode). Actions are left out.

    Returns:
        The profile page for a swap of htmx, and the whole page for each other request.
    """
    return tab_page(
        request, Profile(*eos_server(), display_parameters(data, "kind", "profile_name", "dark"))
    )


@app.post("/eosdash/profile")
def post_eosdash_profile(request: Request, data: dict):  # type: ignore
    """Run an action of the battery profile page (select, save, save as, delete).

    Args:
        request (Request): The incoming FastHTML request.
        data (dict): User-submitted data from the battery profile page.

    Returns:
        Profile: The battery profile page component.
    """
    return Profile(*eos_server(), data)


@app.get("/eosdash/wizard")
def get_eosdash_wizard(request: Request, data: dict) -> Union[Div, DashboardPage]:
    """Serve the EOSdash setup wizard.

    Args:
        request (Request): The incoming FastHTML request.
        data (dict): Optional query data, the step to show in 'wizard_step'. Actions are left out.

    Returns:
        The setup wizard for a swap of htmx, and the whole page for each other request.
    """
    parameters = display_parameters(data, "wizard_step", "wizard_language")
    return tab_page(request, Wizard(*eos_server(), parameters))


@app.post("/eosdash/wizard")
def post_eosdash_wizard(request: Request, data: dict):  # type: ignore
    """Provide control data to the setup wizard.

    Args:
        request (Request): The incoming FastHTML request.
        data (dict): User-submitted data from the setup wizard.

    Returns:
        Wizard: The setup wizard page component.
    """
    return Wizard(*eos_server(), data)


@app.get("/eosdash/plan")
def get_eosdash_plan(request: Request, data: dict) -> Union[Div, DashboardPage]:
    """Serve the EOSdash Plan page.

    Args:
        request (Request): The incoming FastHTML request.
        data (dict): Optional query data. Actions are left out.

    Returns:
        The Plan page for a swap of htmx, and the whole page for each other request.
    """
    return tab_page(request, Plan(*eos_server(), display_parameters(data, "dark", "open", "close")))


@app.post("/eosdash/plan")
def post_eosdash_plan(request: Request, data: dict):  # type: ignore
    """Provide control data to the Plan page.

    Args:
        request (Request): The incoming FastHTML request.
        data (dict): User-submitted data from the Plan page.

    Returns:
        Plan: The Plan page component.
    """
    return Plan(*eos_server(), data)


@app.get("/eosdash/prediction")
def get_eosdash_prediction(request: Request, data: dict) -> Union[str, DashboardPage]:
    """Serve the EOSdash Prediction page.

    Args:
        request (Request): The incoming FastHTML request.
        data (dict): Optional query data, for example dark mode.
            The route gives the page only the dark mode.

    Returns:
        The Prediction page for a swap of htmx, and the whole page for each other request.
    """
    return tab_page(request, Prediction(*eos_server(), display_parameters(data, "dark")))


@app.get("/eosdash/prediction/details")
def get_eosdash_prediction_details(request: Request, data: dict) -> tuple[Div, Div]:
    """Serve the details of the Prediction page, which it loads when a person needs them.

    Args:
        request (Request): The incoming FastHTML request.
        data (dict): Optional query data. The route gives the page only the dark mode.

    Returns:
        PredictionDetails: The charts of the weather and of the entire forecast.
    """
    return PredictionDetails(*eos_server(), display_parameters(data, "dark"))


@app.get("/eosdash/health")
def get_eosdash_health(request: Request):  # type: ignore
    """Health check endpoint to verify the EOSdash server is alive.

    Args:
        request (Request): The incoming FastHTML request.

    Returns:
        JSONResponse: Server status including PID and version.
    """
    return JSONResponse(
        {
            "status": "alive",
            "pid": psutil.Process().pid,
            "version": __version__,
        }
    )


@app.get("/eosdash/bokeh/{filename}")
def get_eosdash_bokehjs(filename: str) -> Response:
    """Serve BokehJS of the installed bokeh package.

    The file name has the version of bokeh, so browsers may keep the file.

    Args:
        filename: Name of the file, ``BOKEHJS_FILENAME``.

    Returns:
        The script, or a 404 for any other file, for example of another version.
    """
    if filename != BOKEHJS_FILENAME:
        return JSONResponse({"error": "File not found"}, status_code=404)
    return FileResponse(
        path=BOKEHJS_FILEPATH,
        media_type="text/javascript",
        headers={"Cache-Control": "public, max-age=31536000, immutable"},
    )


@app.get("/eosdash/assets/{filepath:path}")
def get_eosdash_assets(request: Request, filepath: str):  # type: ignore
    """Serve static assets for EOSdash safely.

    Browsers may keep a file whose URL has its current version, see ``AssetScript``.

    Args:
        request (Request): The incoming FastHTML request.
        filepath (str): Relative path of the asset under dash/assets/.

    Returns:
        FileResponse: The requested asset file if it exists.

    Raises:
        404: If the file does not exist.
        403: If the file path is forbidden (directory traversal attempt).
    """
    try:
        asset_filepath = safe_asset_path(filepath)
    except ValueError:
        return JSONResponse({"error": "Forbidden"}, status_code=403)

    if not asset_filepath.exists() or not asset_filepath.is_file():
        return JSONResponse({"error": "File not found"}, status_code=404)

    headers = (
        {"Cache-Control": "public, max-age=31536000, immutable"}
        if request.query_params.get("v") == asset_version(asset_filepath)
        else None
    )
    # Windows can have another type for .js in its registry
    media_type = "text/javascript" if asset_filepath.suffix == ".js" else None
    return FileResponse(path=asset_filepath, media_type=media_type, headers=headers)


# ----------------------
# Run the EOSdash server
# ----------------------


def run_eosdash() -> None:
    """Run the EOSdash server with the specified configurations.

    This function starts the EOSdash server using the Uvicorn ASGI server. It accepts
    arguments for the host, port, log level, access log, and reload options. The
    log level is converted to lowercase to ensure compatibility with Uvicorn's
    expected log level format. If an error occurs while attempting to bind the
    server to the specified host and port, an error message is logged and the
    application exits.

    Returns:
        None
    """
    if args:
        run_as_user = args.run_as_user
    else:
        run_as_user = None

    # Drop root privileges if running as root
    switch_user(run_as_user=run_as_user)

    # Wait for EOSdash port to be free - e.g. in case of restart
    wait_for_port_free(config_eosdash["eosdash_port"], timeout=120, waiting_app_name="EOSdash")

    # Normalize log_level to uvicorn log level
    VALID_UVICORN_LEVELS = {"critical", "error", "warning", "info", "debug", "trace"}
    uv_log_level = config_eosdash["log_level"].lower()
    if uv_log_level == "none":
        uv_log_level = "critical"  # effectively disables logging
    elif uv_log_level not in VALID_UVICORN_LEVELS:
        uv_log_level = "info"  # fallback

    logger.info(
        f"Starting EOSdash server on {config_eosdash['eosdash_host']}:{config_eosdash['eosdash_port']}"
    )

    try:
        uvicorn.run(
            "akkudoktoreos.server.eosdash:app",
            host=config_eosdash["eosdash_host"],
            port=config_eosdash["eosdash_port"],
            log_level=uv_log_level,
            log_config=uvicorn_log_config(uv_log_level),
            access_log=config_eosdash["access_log"],
            reload=config_eosdash["reload"],
            proxy_headers=True,
            forwarded_allow_ips="*",
        )
    except Exception as e:
        logger.error(
            f"Could not bind to host {config_eosdash['eosdash_host']}:{config_eosdash['eosdash_port']}. Error: {e}"
        )
        raise e


def main() -> None:
    """Parse command-line arguments and start the EOSdash server with the specified options.

    This function sets up the argument parser to accept command-line arguments for
    host, port, log_level, access_log, and reload. It uses default values from the
    config module if arguments are not provided. After parsing the arguments,
    it starts the EOSdash server with the specified configurations.

    Command-line Arguments:
    --host (str): Host for the EOSdash server (default: value from config).
    --port (int): Port for the EOSdash server (default: value from config).
    --eos-host (str): Host for the EOS server (default: value from config).
    --eos-port (int): Port for the EOS server (default: value from config).
    --log_level (str): Log level for the server. Options: "critical", "error", "warning", "info", "debug", "trace" (default: "info").
    --access_log (bool): Enable or disable access log. Options: True or False (default: False).
    --reload (bool): Enable or disable auto-reload. Useful for development. Options: True or False (default: False).
    """
    try:
        run_eosdash()
    except Exception as ex:
        error_msg = f"Failed to run EOSdash: {ex}"
        logger.error(error_msg)
        traceback.print_exc()
        sys.exit(1)


if __name__ == "__main__":
    main()

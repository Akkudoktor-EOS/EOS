import socket
from typing import Optional, Union
from urllib.parse import urlsplit, urlunsplit

import requests
from loguru import logger
from monsterui.daisy import Loading, LoadingT
from monsterui.franken import A, ButtonT, DivFullySpaced, P, Span
from requests.exceptions import RequestException

import akkudoktoreos.server.dash.eosstatus as eosstatus
from akkudoktoreos.config.configabc import is_home_assistant_addon
from akkudoktoreos.core.coreabc import get_config
from akkudoktoreos.core.version import __version__
from akkudoktoreos.server.dash.translation import translate as tr


def get_alive(eos_host: str, eos_port: Union[str, int]) -> str:
    """Fetch alive information from the specified EOS server.

    Args:
        eos_host (str): The hostname of the server.
        eos_port (Union[str, int]): The port of the server.

    Returns:
        str: Alive data.
    """
    global eos_health
    result = requests.Response()
    try:
        result = requests.get(f"http://{eos_host}:{eos_port}/v1/health", timeout=10)
        if result.status_code == 200:
            eosstatus.eos_health = result.json()
            alive = eosstatus.eos_health["status"]
        else:
            eosstatus.eos_health = None
            alive = f"Server responded with status code: {result.status_code}"
    except RequestException as e:
        warning_msg = f"{e}"
        logger.warning(warning_msg)
        alive = warning_msg

    return alive


def running_versions(health: Optional[dict]) -> Optional[str]:
    """Return the version of the running EOS server, and of EOSdash if it differs.

    EOSdash and the EOS server can be restarted separately, so they can run different builds.

    Args:
        health: The answer of ``GET /v1/health``, or None if the server did not answer.

    Returns:
        E.g. ``v0.4.2`` or ``v0.4.2 · EOSdash v0.4.1``; None without a version of the server.
    """
    server_version = (health or {}).get("version")
    if not server_version:
        return None
    if server_version == __version__:
        return f"v{server_version}"
    return f"v{server_version} · EOSdash v{__version__}"


def Footer(
    eos_host: Optional[str],
    eos_port: Optional[Union[str, int]],
    request_host: str,
    *,
    api_link: bool = True,
) -> str:
    """Render the footer with the state of the EOS server and a link to its API.

    The link uses `server.eos_public_url` if it is set. Without a link, the Home Assistant add-on
    shows its internal address, the one that integrations use. The state is always requested from
    `eos_host` and `eos_port`.

    Args:
        eos_host: The hostname EOSdash reaches the EOS server at. Defaults to the configured one.
        eos_port: The port EOSdash reaches the EOS server at. Defaults to the configured one.
        request_host: The hostname the browser used to reach EOSdash.
        api_link: Whether the browser can reach EOS directly. If not, the link is only shown with
            `server.eos_public_url`.

    Returns:
        The footer component.
    """
    if eos_host is None:
        eos_host = get_config().server.host
    if eos_port is None:
        eos_port = get_config().server.port
    # A bind address is useful inside the container, but cannot be opened by a browser.
    public_host = request_host if eos_host in ("0.0.0.0", "::") else eos_host  # noqa: S104
    if not api_link and is_home_assistant_addon():
        # The add-on publishes no port. Integrations reach EOS by the host name of the container.
        public_host = socket.gethostname()
    url_host = f"[{public_host}]" if public_host and ":" in public_host else public_host
    public_url = get_config().server.eos_public_url
    if public_url:
        api_link = True
        docs_url = f"{public_url}/docs"
        parsed_url = urlsplit(public_url)
        address = f"{parsed_url.netloc}{parsed_url.path}"
    else:
        address = f"{url_host}:{eos_port}"
        docs_url = urlunsplit(("http", address, "/docs", "", ""))
    alive_icon = None
    versions = None
    if eos_host is None or eos_port is None:
        alive = "EOS server not given: {eos_host}:{eos_port}"
    else:
        alive = get_alive(eos_host, eos_port)
        if alive == "alive":
            alive_icon = Loading(
                cls=(
                    LoadingT.ring,
                    LoadingT.sm,
                ),
            )
            alive = f"EOS {address}"
            versions = running_versions(eosstatus.eos_health)
    if alive_icon:
        alive_cls = f"{ButtonT.primary} uk-link rounded-md"
    else:
        alive_cls = f"{ButtonT.secondary} uk-link rounded-md"
    return DivFullySpaced(
        P(
            alive_icon,
            A(alive, href=docs_url, target="_blank", cls=alive_cls) if api_link else alive,
            Span(versions, cls="ml-2 text-xs text-muted-foreground") if versions else None,
        ),
        P(
            A(
                tr("Documentation"),
                href="https://akkudoktor-eos.readthedocs.io/en/latest/",
                target="_blank",
                cls="uk-link",
            ),
        ),
        P(
            A(
                tr("Issues"),
                href="https://github.com/Akkudoktor-EOS/EOS/issues",
                target="_blank",
                cls="uk-link",
            ),
        ),
        P(
            A(
                tr("GitHub"),
                href="https://github.com/Akkudoktor-EOS/EOS/",
                target="_blank",
                cls="uk-link",
            ),
        ),
        cls="uk-padding-remove-top uk-padding-remove-botton",
    )

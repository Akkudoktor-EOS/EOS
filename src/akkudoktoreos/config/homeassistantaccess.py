"""Access to the REST API of Home Assistant, shared by the adapter and the PV forecast provider.

As a Home Assistant add-on EOS reaches Home Assistant through the Supervisor API with the
``SUPERVISOR_TOKEN`` the add-on container gets. Outside of an add-on, e.g. next to Home Assistant
Container, a ``base_url`` and a long-lived access ``token`` address Home Assistant directly.
"""

import os
from typing import Optional

from pydantic import Field

from akkudoktoreos.config.configabc import SettingsBaseModel, is_home_assistant_addon

# Supervisor API endpoint (the token is injected automatically in the add-on container)
SUPERVISOR_API = "http://supervisor/core/api"


class HomeAssistantAccessSettings(SettingsBaseModel):
    """How EOS reaches Home Assistant outside of an add-on."""

    base_url: Optional[str] = Field(
        default=None,
        json_schema_extra={
            "description": (
                "Base URL of the Home Assistant instance. Only required when EOS is not "
                "running as a Home Assistant add-on (no SUPERVISOR_TOKEN available), "
                "e.g. with Home Assistant Container."
            ),
            "examples": ["http://homeassistant.local:8123"],
        },
    )
    token: Optional[str] = Field(
        default=None,
        json_schema_extra={
            "description": (
                "Long-lived access token for the Home Assistant instance. Only required "
                "when EOS is not running as a Home Assistant add-on."
            ),
            "examples": [None],
        },
    )


def forecast_homeassistant_access(
    forecast: HomeAssistantAccessSettings, adapter: HomeAssistantAccessSettings
) -> tuple[HomeAssistantAccessSettings, str]:
    """Use the shared connection unless the forecast has its own access configured."""
    if (
        not forecast.base_url
        and not forecast.token
        and not is_home_assistant_addon()
        and adapter.base_url
    ):
        return adapter, "adapter.homeassistant"
    return forecast, "pvforecast.homeassistant"


def homeassistant_api(
    settings: HomeAssistantAccessSettings, settings_name: str
) -> tuple[str, dict[str, str]]:
    """Return the Home Assistant REST API base URL and the request headers.

    A configured ``base_url`` addresses Home Assistant directly with the configured token.
    Otherwise the Supervisor API of the add-on environment and its ``SUPERVISOR_TOKEN`` are used.

    Args:
        settings: The access settings of the caller.
        settings_name: Dotted name of the settings, e.g. ``adapter.homeassistant``, for the
            error message.

    Raises:
        RuntimeError: If no access token is available.
    """
    if settings.base_url:
        base_url = settings.base_url.rstrip("/") + "/api"
        token = settings.token
    else:
        base_url = SUPERVISOR_API
        token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        raise RuntimeError(
            f"No Home Assistant access token available. Set '{settings_name}.token' (and "
            "'base_url') when EOS is not running as a Home Assistant add-on."
        )
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    return base_url, headers

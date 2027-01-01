"""Read-only Home Assistant suggestions for EOS setup."""

import math
from typing import Literal
from urllib.parse import quote

import requests
from fastapi import APIRouter, Query, Response
from pydantic import BaseModel

from akkudoktoreos.config.homeassistantaccess import (
    HomeAssistantAccessSettings,
    forecast_homeassistant_access,
    homeassistant_api,
)
from akkudoktoreos.core.coreabc import get_config
from akkudoktoreos.server.location import LocationCoordinates, coordinates
from akkudoktoreos.server.rest.error import EOSProblem
from akkudoktoreos.utils.datetimeutil import to_datetime

router = APIRouter(prefix="/v1/homeassistant", tags=["homeassistant"])


class HomeAssistantEntitySuggestion(BaseModel):
    """The information needed to identify and assess a Home Assistant sensor."""

    entity_id: str
    name: str
    state: str
    unit: str | None
    device_class: str | None
    state_class: str | None
    last_updated: str | None


class HomeAssistantEntitySuggestions(BaseModel):
    """A bounded page of sensor candidates and an indication of further matches."""

    entities: list[HomeAssistantEntitySuggestion]
    truncated: bool


class HomeAssistantForecastEntry(BaseModel):
    """One usable forecast value, converted to watts."""

    datetime: str
    watts: float


class HomeAssistantForecastPreview(BaseModel):
    """A small preview of the saved Home Assistant forecast configuration."""

    entries: list[HomeAssistantForecastEntry]
    usable_count: int
    skipped_count: int


@router.get("/forecast", summary="Preview the configured Home Assistant PV forecast")
def get_homeassistant_forecast(response: Response) -> HomeAssistantForecastPreview:
    """Read and validate a few configured forecast entries without changing EOS."""
    config = get_config()
    settings = config.pvforecast.homeassistant
    access, access_name = forecast_homeassistant_access(settings, config.adapter.homeassistant)
    try:
        base_url, headers = homeassistant_api(access, access_name)
    except RuntimeError as exc:
        raise EOSProblem(
            status=503,
            title="Home Assistant access unavailable",
            detail="Configure Home Assistant access or run EOS as an add-on.",
        ) from exc
    try:
        result = requests.get(
            f"{base_url}/states/{quote(settings.entity_id, safe='')}",
            headers=headers,
            timeout=10,
            allow_redirects=False,
        )
        if result.status_code != 200:
            raise ValueError("Home Assistant forecast unavailable")
        payload = result.json()
        attributes = payload.get("attributes") if isinstance(payload, dict) else None
        forecast = attributes.get(settings.attribute) if isinstance(attributes, dict) else None
        if not isinstance(forecast, list) or not forecast:
            raise ValueError("Missing forecast entries")
    except (requests.RequestException, ValueError) as exc:
        raise EOSProblem(
            status=502,
            title="Home Assistant forecast unavailable",
            detail="Could not read the configured forecast entity and attribute.",
        ) from exc

    entries: list[HomeAssistantForecastEntry] = []
    usable_count = 0
    for row in forecast:
        try:
            if not isinstance(row, dict) or isinstance(row[settings.value_key], bool):
                raise ValueError("Invalid forecast value")
            if row[settings.datetime_key] is None:
                raise ValueError("Missing forecast timestamp")
            instant = to_datetime(row[settings.datetime_key], in_timezone=config.general.timezone)
            watts = float(row[settings.value_key]) * (
                1000.0 if settings.value_unit == "kW" else 1.0
            )
            if not math.isfinite(watts):
                raise ValueError("Non-finite forecast value")
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        usable_count += 1
        if len(entries) < 5:
            entries.append(
                HomeAssistantForecastEntry(
                    datetime=to_datetime(
                        instant, as_string=True, in_timezone=config.general.timezone
                    ),
                    watts=watts,
                )
            )
    if not entries:
        raise EOSProblem(
            status=502,
            title="Home Assistant forecast unavailable",
            detail="The configured forecast attribute contains no usable timestamp and power values.",
        )
    response.headers["Cache-Control"] = "no-store"
    return HomeAssistantForecastPreview(
        entries=entries, usable_count=usable_count, skipped_count=len(forecast) - usable_count
    )


@router.get("/entities", summary="Find Home Assistant sensors for setup")
def get_homeassistant_entities(
    response: Response,
    role: Literal["energy", "power", "soc", "temperature", "forecast"],
    search: str = Query(default="", max_length=100),
) -> HomeAssistantEntitySuggestions:
    """Find sensor candidates without changing settings or enabling an adapter.

    Unit and state class are hints about compatibility, not evidence that a sensor measures
    the intended circuit. A user must select the correct meter for their installation.
    """
    try:
        config = get_config()
        access: HomeAssistantAccessSettings = config.adapter.homeassistant
        access_name = "adapter.homeassistant"
        if role == "forecast":
            access, access_name = forecast_homeassistant_access(
                config.pvforecast.homeassistant, config.adapter.homeassistant
            )
        base_url, headers = homeassistant_api(access, access_name)
    except RuntimeError as exc:
        raise EOSProblem(
            status=503,
            title="Home Assistant access unavailable",
            detail="Configure Home Assistant access or run EOS as an add-on.",
        ) from exc
    try:
        result = requests.get(
            f"{base_url}/states", headers=headers, timeout=5, allow_redirects=False
        )
        if result.status_code != 200:
            raise ValueError("Home Assistant states unavailable")
        payload = result.json()
        if not isinstance(payload, list):
            raise ValueError("Invalid Home Assistant states")
    except (requests.RequestException, ValueError) as exc:
        raise EOSProblem(
            status=502,
            title="Home Assistant sensors unavailable",
            detail="Could not read sensors from Home Assistant. Check the connection and access.",
        ) from exc

    candidates: list[HomeAssistantEntitySuggestion] = []
    needle = search.strip().casefold()
    for item in payload:
        if not isinstance(item, dict):
            continue
        entity_id, attrs, state = item.get("entity_id"), item.get("attributes"), item.get("state")
        if (
            not isinstance(entity_id, str)
            or not entity_id.startswith("sensor.")
            or entity_id.startswith("sensor.eos_")
            or entity_id == "sensor.akkudoktor_eos_plan_status"
            or not isinstance(attrs, dict)
            or not isinstance(state, str)
        ):
            continue
        unit = attrs.get("unit_of_measurement")
        state_class = attrs.get("state_class")
        device_class = attrs.get("device_class")
        if role == "energy" and (
            unit not in ("Wh", "kWh", "MWh") or state_class != "total_increasing"
        ):
            continue
        if role == "power" and unit not in ("W", "kW", "MW"):
            continue
        if role == "soc" and unit not in ("%", "factor", None, ""):
            continue
        if role == "temperature" and unit not in ("°C", "°F", "K"):
            continue
        name = attrs.get("friendly_name")
        name = name if isinstance(name, str) else entity_id
        if needle and needle not in name.casefold() and needle not in entity_id.casefold():
            continue
        # A forecast candidate can be any sensor; its state may contain unrelated private text.
        # Other roles need only numeric readings or the standard unavailable markers.
        display_state = ""
        if role != "forecast":
            if state.lower() in ("unavailable", "unknown"):
                display_state = state.lower()
            else:
                try:
                    display_state = state if math.isfinite(float(state)) else "unknown"
                except ValueError:
                    display_state = "unknown"
        candidates.append(
            HomeAssistantEntitySuggestion(
                entity_id=entity_id,
                name=name,
                state=display_state,
                unit=unit if isinstance(unit, str) else None,
                device_class=device_class if isinstance(device_class, str) else None,
                state_class=state_class if isinstance(state_class, str) else None,
                last_updated=item.get("last_updated")
                if isinstance(item.get("last_updated"), str)
                else None,
            )
        )
    candidates.sort(key=lambda item: (item.name.casefold(), item.entity_id))
    response.headers["Cache-Control"] = "no-store"
    return HomeAssistantEntitySuggestions(
        entities=candidates[:100], truncated=len(candidates) > 100
    )


@router.get(
    "/connection",
    summary="Check the Home Assistant connection",
    responses={
        502: {"description": "Home Assistant could not be reached"},
        503: {"description": "Home Assistant access is not configured"},
    },
)
def get_homeassistant_connection(response: Response) -> dict[str, bool]:
    """Check the configured access without enabling the adapter or changing either system."""
    try:
        base_url, headers = homeassistant_api(
            get_config().adapter.homeassistant, "adapter.homeassistant"
        )
    except RuntimeError as exc:
        raise EOSProblem(
            status=503,
            title="Home Assistant access unavailable",
            detail="Configure Home Assistant access or run EOS as an add-on.",
        ) from exc

    try:
        result = requests.get(f"{base_url}/", headers=headers, timeout=5, allow_redirects=False)
    except requests.RequestException as exc:
        raise EOSProblem(
            status=502,
            title="Home Assistant connection failed",
            detail="Could not reach Home Assistant. Check the address and network connection.",
        ) from exc
    if result.status_code in (401, 403):
        raise EOSProblem(
            status=502,
            title="Home Assistant authentication failed",
            detail="Home Assistant rejected the configured access credentials.",
        )
    if result.status_code != 200:
        raise EOSProblem(
            status=502,
            title="Home Assistant connection failed",
            detail="Home Assistant did not respond successfully to the connection check.",
        )
    try:
        payload = result.json()
        if not isinstance(payload, dict) or payload.get("message") != "API running.":
            raise ValueError("Invalid Home Assistant API response")
    except ValueError as exc:
        raise EOSProblem(
            status=502,
            title="Home Assistant connection failed",
            detail="The address did not return a Home Assistant API response.",
        ) from exc
    response.headers["Cache-Control"] = "no-store"
    return {"connected": True}


@router.get(
    "/location",
    summary="Preview the Home Assistant location",
    responses={
        502: {"description": "Home Assistant did not provide valid coordinates"},
        503: {"description": "Home Assistant access is not configured"},
    },
)
def get_homeassistant_location(response: Response) -> LocationCoordinates:
    """Preview the home coordinates from Home Assistant without changing EOS.

    Uses the configured Home Assistant access or the add-on Supervisor, even when
    the measurement adapter is inactive. Only the two coordinates are returned.
    """
    settings = get_config().adapter.homeassistant
    try:
        base_url, headers = homeassistant_api(settings, "adapter.homeassistant")
    except RuntimeError as exc:
        raise EOSProblem(
            status=503,
            title="Home Assistant access unavailable",
            detail="Configure Home Assistant access or run EOS as an add-on.",
        ) from exc

    try:
        result = requests.get(
            f"{base_url}/config", headers=headers, timeout=5, allow_redirects=False
        )
        if result.status_code != 200:
            raise ValueError("Home Assistant configuration unavailable")
        payload = result.json()
        if not isinstance(payload, dict):
            raise ValueError("Invalid Home Assistant configuration")
        lat, lon = coordinates(payload.get("latitude"), payload.get("longitude"))
    except (requests.RequestException, ValueError, TypeError, OverflowError) as exc:
        # The URL, headers and response may contain credentials or private home data.
        raise EOSProblem(
            status=502,
            title="Home Assistant location unavailable",
            detail="Could not read valid home coordinates from Home Assistant.",
        ) from exc

    response.headers["Cache-Control"] = "no-store"
    return {"latitude": lat, "longitude": lon}

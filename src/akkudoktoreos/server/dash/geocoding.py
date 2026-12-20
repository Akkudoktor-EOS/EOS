"""Location search for the setup assistant using Open-Meteo's geocoding API."""

import math
from typing import Any, TypedDict

import requests

GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"


class LocationServiceError(Exception):
    """The location service returned an unusable response."""


class Location(TypedDict):
    """A location displayed to the user before it is selected."""

    name: str
    latitude: float
    longitude: float


def coordinates(latitude: Any, longitude: Any) -> tuple[float, float]:
    """Validate geographic coordinates from an external service or user request."""
    if isinstance(latitude, bool) or isinstance(longitude, bool):
        raise ValueError("Invalid coordinates")
    lat, lon = float(latitude), float(longitude)
    if (
        not math.isfinite(lat)
        or not math.isfinite(lon)
        or not (-90 <= lat <= 90 and -180 <= lon <= 180)
    ):
        raise ValueError("Invalid coordinates")
    return lat, lon


def search_locations(query: str, language: str) -> list[Location]:
    """Search for places or postal codes; raise on unavailable or malformed responses.

    Search terms are deliberately not logged, as they can identify a home location.
    """
    query = query.strip()
    if not 2 <= len(query) <= 120:
        raise ValueError("Search terms must contain 2 to 120 characters")
    response = requests.get(
        GEOCODING_URL,
        params={"name": query, "count": "10", "language": language, "format": "json"},
        timeout=8,
    )
    response.raise_for_status()
    try:
        payload = response.json()
    except ValueError as exc:
        raise LocationServiceError("Invalid geocoding response") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("results", []), list):
        raise LocationServiceError("Unexpected geocoding response")
    locations: list[Location] = []
    for item in payload.get("results", [])[:10]:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str):
            continue
        try:
            lat, lon = coordinates(item.get("latitude"), item.get("longitude"))
        except (TypeError, ValueError, OverflowError):
            continue
        label = ", ".join(
            dict.fromkeys(
                value
                # The municipality (admin4) names the town of a district such as "Plagwitz".
                for key in ("name", "admin4", "admin2", "admin1", "country")
                if isinstance((value := item.get(key)), str) and value
            )
        )
        locations.append({"name": label, "latitude": lat, "longitude": lon})
    return locations

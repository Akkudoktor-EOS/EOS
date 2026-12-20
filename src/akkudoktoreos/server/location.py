"""Geographic coordinates shared by EOS and the EOSdash setup assistant."""

import math
from typing import Any

from typing_extensions import TypedDict


class LocationCoordinates(TypedDict):
    """A complete location in decimal degrees."""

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

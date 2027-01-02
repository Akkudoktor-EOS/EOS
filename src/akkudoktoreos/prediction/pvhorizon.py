"""Shading of PV planes by the configured horizon."""

import numpy as np
import pandas as pd


def horizon_elevation(userhorizon: list[float], solar_azimuth: np.ndarray) -> np.ndarray:
    """Interpolate the elevation of the horizon at each azimuth of the sun.

    Args:
        userhorizon: Elevations [deg] in the PVGIS convention: at equally spaced azimuths clockwise
            from north, the first one due north. The profile wraps around.
        solar_azimuth: Azimuth of the sun [deg], clockwise from north.

    Returns:
        Elevation of the horizon at each azimuth of the sun [deg].
    """
    horizon = np.asarray(userhorizon, dtype=float)
    count = len(horizon)
    azimuths = np.arange(count, dtype=float) * (360.0 / count)
    return np.interp(
        np.asarray(solar_azimuth, dtype=float) % 360.0,
        np.append(azimuths, 360.0),
        np.append(horizon, horizon[0]),
    )


def irradiance_above_horizon(
    userhorizon: list[float] | None,
    solar_position: pd.DataFrame,
    ghi: pd.Series,
    dni: pd.Series,
    dhi: pd.Series,
) -> tuple[pd.Series, pd.Series]:
    """Return the global and the direct irradiance that reach a plane behind its horizon.

    The horizon takes the direct light while the sun is below it. What is left of the global
    irradiance is the diffuse one. Call this before the transposition to the plane, so that the sky
    model gets consistent values.

    Args:
        userhorizon: Elevations of the horizon [deg], see `horizon_elevation`. None or empty: no
            shading.
        solar_position: Columns ``azimuth`` and ``apparent_elevation`` of pvlib [deg], one row per
            value of the irradiance.
        ghi: Global horizontal irradiance [W/m2].
        dni: Direct normal irradiance [W/m2].
        dhi: Diffuse horizontal irradiance [W/m2].

    Returns:
        Global horizontal and direct normal irradiance [W/m2].
    """
    if not userhorizon:
        return ghi, dni
    horizon = horizon_elevation(userhorizon, solar_position["azimuth"].to_numpy())
    # An unknown elevation of the horizon or the sun compares as False: no shading.
    shaded = solar_position["apparent_elevation"].to_numpy() < horizon
    return ghi.mask(shaded, dhi), dni.mask(shaded, 0.0)

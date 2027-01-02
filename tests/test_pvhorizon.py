"""Tests for the shading of PV planes by the configured horizon."""

import numpy as np
import pandas as pd
import pytest

from akkudoktoreos.prediction.pvhorizon import (
    horizon_elevation,
    irradiance_above_horizon,
)


def test_the_horizon_wraps_around_north() -> None:
    found = horizon_elevation([0.0, 10.0, 20.0, 30.0], np.array([0.0, 90.0, 225.0, 270.0, 315.0]))

    np.testing.assert_allclose(found, [0.0, 10.0, 25.0, 30.0, 15.0])


class TestIrradianceAboveHorizon:
    """The horizon takes the direct light and leaves the diffuse one."""

    SUN = pd.DataFrame({"azimuth": [90.0, 90.0, 90.0], "apparent_elevation": [9.9, 10.0, 30.0]})
    GHI = pd.Series([300.0, 310.0, 600.0])
    DNI = pd.Series([700.0, 710.0, 800.0])
    DHI = pd.Series([90.0, 95.0, 100.0])

    def test_a_sun_below_the_horizon_gives_diffuse_light_only(self) -> None:
        ghi, dni = irradiance_above_horizon(
            [0.0, 10.0, 0.0, 0.0], self.SUN, self.GHI, self.DNI, self.DHI
        )

        assert ghi.tolist() == [90.0, 310.0, 600.0]
        assert dni.tolist() == [0.0, 710.0, 800.0]

    def test_an_unknown_elevation_does_not_shade(self) -> None:
        ghi, dni = irradiance_above_horizon(
            [float("nan")], self.SUN, self.GHI, self.DNI, self.DHI
        )

        assert ghi.tolist() == self.GHI.tolist() and dni.tolist() == self.DNI.tolist()

    @pytest.mark.parametrize("userhorizon", [None, []])
    def test_without_a_horizon_nothing_changes(self, userhorizon: list[float] | None) -> None:
        ghi, dni = irradiance_above_horizon(userhorizon, self.SUN, self.GHI, self.DNI, self.DHI)

        assert ghi is self.GHI and dni is self.DNI

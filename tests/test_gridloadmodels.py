"""Numerical parts of the grid load index: connection diagnosis and transformer load."""

from dataclasses import replace

import numpy as np
import pytest

from akkudoktoreos.gridload.connection import (
    Impedance,
    LoadSteps,
    find_load_steps,
    find_tap_changes,
    impedance_of,
    resample,
    sign_is_wrong,
    without_own_share,
)
from akkudoktoreos.gridload.gridload import assess
from akkudoktoreos.gridload.transformer import (
    LoadRange,
    TransformerData,
    assumed_range,
    failed_days,
    features,
    household_load_kw,
    learn,
)

GRID = TransformerData(
    rated_power_kva=400.0,
    households=60,
    pv_kwp=200.0,
    household_peak_kw=30.0,
    other_load_kw=0.0,
    impedance_voltage_pct=4.0,
    copper_loss_pct=1.2,
    supply_voltage_pct=None,
    supply_tolerance_pct=2.0,
)


class TestResample:
    """Readings at any time become values on an even grid."""

    def test_a_reading_holds_for_a_limited_time(self) -> None:
        found = resample(np.array([0.0, 1.0, 50.0]), np.array([2.0, 4.0, 8.0]), 0.0, 10.0, 8, 20.0)

        np.testing.assert_array_equal(found, [3.0, 3.0, 3.0, np.nan, np.nan, 8.0, 8.0, 8.0])


class TestLoadSteps:
    """Only abrupt changes of the own load tell the impedance."""

    def steps(self, at_s: float, dark: bool = True, ramp_s: float = 0.0) -> LoadSteps:
        """Return the steps of an hour with 5 kW switched on at a time; 5 s per sample."""
        time = np.arange(720) * 5.0
        part = np.clip((time - at_s) / ramp_s, 0, 1) if ramp_s else (time >= at_s).astype(float)
        power = 5000.0 * part
        return find_load_steps(235.0 - power / 10000.0, power, 5.0, 0.0, np.full(720, dark))

    def test_a_switched_load_is_found(self) -> None:
        found = self.steps(at_s=400.0)

        assert found.power_kw == pytest.approx([5.0])
        assert found.voltage_v == pytest.approx([-0.5])

    @pytest.mark.parametrize(
        "case",
        [
            pytest.param({"at_s": 900.0}, id="quarter hour: timers of all neighbours"),
            pytest.param({"at_s": 400.0, "dark": False}, id="daylight: clouds over all neighbours"),
            pytest.param({"at_s": 300.0, "ramp_s": 200.0}, id="slow change"),
        ],
    )
    def test_what_the_neighbours_can_share_does_not_count(self, case: dict) -> None:
        assert len(self.steps(**case).power_kw) == 0


class TestOffsetReadings:
    """Voltage and power are often read by different devices at different moments."""

    @pytest.mark.parametrize("step_s", [5, 10, 30, 60])
    def test_the_ratio_is_right(self, step_s: int) -> None:
        """Half a sample between the two readings must not lower the impedance."""
        power_w = 300.0 + 4000.0 * (np.arange(14400) // 723 % 2)
        voltage_v = 235.0 - 0.1 * power_w / 1000.0
        cells = 14400 // step_s
        at = np.arange(cells) * step_s
        late = at + step_s // 2
        power = resample(at, power_w[at], 0.0, step_s, cells, 60.0)
        voltage = resample(late, voltage_v[late], 0.0, step_s, cells, 60.0)

        steps = find_load_steps(voltage, power, step_s)

        assert len(steps.power_kw) >= 8
        assert np.median(-steps.voltage_v / steps.power_kw) == pytest.approx(0.1, rel=0.1)

    def test_a_short_pulse_is_no_load_step(self) -> None:
        """A battery takes over 8 s after the load: the voltage 12 s later misses the pulse."""
        seconds = np.arange(28800)
        pulse_w = 300.0 + 4000.0 * (seconds % 630 < 8)
        voltage_v = 235.0 - 0.1 * pulse_w / 1000.0
        at = seconds[::30]
        power = resample(at, pulse_w[at], 0.0, 30.0, len(at), 60.0)
        voltage = resample(at + 12, voltage_v[at + 12], 0.0, 30.0, len(at), 60.0)
        assert (power > 4000.0).sum() > 10

        assert not len(find_load_steps(voltage, power, 30.0).time_s)


class TestImpedance:
    """The impedance comes with an error and is only reliable with enough steps."""

    def noisy(self, count: int) -> LoadSteps:
        random = np.random.default_rng(3)
        power = random.choice([-1.0, 1.0], count) * random.uniform(2.0, 8.0, count)
        voltage = -0.1 * power + random.normal(0.0, 0.15, count)
        voltage[::10] += 2.9  # a tap change meanwhile
        return LoadSteps(np.arange(count, dtype=float), power, voltage)

    def test_outliers_do_not_matter(self) -> None:
        found = impedance_of(self.noisy(300))

        assert found is not None and found.reliable
        assert found.volt_per_kw == pytest.approx(0.1, abs=0.01)
        assert abs(found.volt_per_kw - 0.1) < 2.0 * found.error_volt_per_kw

    @pytest.mark.parametrize(("count", "known"), [(10, False), (60, True)])
    def test_few_steps_are_not_reliable(self, count: int, known: bool) -> None:
        found = impedance_of(self.noisy(count))

        assert (found is not None) is known
        assert found is None or not found.reliable

    def test_a_voltage_that_rises_with_the_load_is_no_impedance(self) -> None:
        """The sign of the power is the wrong way round."""
        steps = self.noisy(100)

        reversed_steps = replace(steps, power_kw=-steps.power_kw)

        assert impedance_of(reversed_steps) is None
        assert sign_is_wrong(reversed_steps)
        assert not sign_is_wrong(steps)

    def test_a_voltage_that_ignores_the_load_is_no_wrong_sign(self) -> None:
        """Without a clear rise nobody is told to reverse a right sign."""
        steps = self.noisy(100)
        noise = np.random.default_rng(1).normal(0.002, 0.3, 100) * np.sign(steps.power_kw)

        assert impedance_of(replace(steps, voltage_v=noise)) is None
        assert not sign_is_wrong(replace(steps, voltage_v=noise))


class TestTapChanges:
    """A tap change is abrupt, lasts, and moves all phases alike."""

    def found(self, change_v: list[float], own_w: float = 0.0) -> list[float]:
        """Return the tap changes in an hour with a change of the three voltages at 30 minutes."""
        after = np.arange(720) >= 360
        voltage = 235.0 + after[:, None] * np.array(change_v)
        return find_tap_changes(voltage, after * own_w, 5.0).size_v.tolist()

    def test_it_is_found_on_all_phases(self) -> None:
        assert self.found([-2.9, -2.8, -3.0]) == pytest.approx([-2.9])

    @pytest.mark.parametrize(
        ("change_v", "own_w"),
        [([-6.0, 0.0, 0.0], 0.0), ([-2.9, -2.9, -2.9], 3000.0), ([-0.5, -0.5, -0.5], 0.0)],
        ids=["load of a neighbour", "own load", "too small"],
    )
    def test_other_changes_are_not(self, change_v: list[float], own_w: float) -> None:
        assert self.found(change_v, own_w) == []

    @pytest.mark.parametrize(
        ("failed", "count"),
        [(slice(365, 367), 1), (slice(340, 350), 1), (slice(365, 390), 0)],
        ids=["after it", "before it", "most of the time"],
    )
    def test_a_failed_reading_does_not_hide_it(self, failed: slice, count: int) -> None:
        """One phase has no value, and the power of this moment is wrong as well."""
        voltage = np.where(np.arange(720) >= 360, 232.0, 235.0)[:, None] + np.zeros(3)
        power = np.full(720, 5000.0)
        voltage[failed, 1] = np.nan
        power[failed] = 0.0

        assert find_tap_changes(voltage, power, 5.0).size_v.tolist() == [-3.0] * count

    def test_the_own_share_is_removed_from_each_phase(self) -> None:
        found = without_own_share(
            np.array([[230.0, 231.0]]), np.array([5000.0]), Impedance(0.1, 0, 9)
        )

        np.testing.assert_allclose(found, [[230.5, 231.5]])


class TestAssumedRange:
    """What the houses and their PV can do at most."""

    def test_the_sun_limits_the_feedback_and_the_houses_the_load(self) -> None:
        found = assumed_range(GRID, np.array([0.0, 1.0, np.nan]))

        # 1.25 * 200 kWp / 400 kVA + 5 %; an unknown irradiance counts as full sun.
        np.testing.assert_allclose(found.low, [-0.05, -0.675, -0.675])
        np.testing.assert_allclose(found.high, household_load_kw(60, 30.0) / 400.0)

    @pytest.mark.parametrize(("households", "expected_kw"), [(0, 0.0), (1, 30.0), (100, 298.23)])
    def test_households_do_not_peak_together(self, households: int, expected_kw: float) -> None:
        assert household_load_kw(households, 30.0) == pytest.approx(expected_kw, abs=0.1)

    def test_a_known_supply_voltage_narrows_it(self) -> None:
        """At 103.9 % with a supply of 102 +-2 % the transformer lowers the voltage by 0.1 %."""
        known = replace(GRID, supply_voltage_pct=102.0)

        wide = assumed_range(GRID, np.zeros(1), np.array([103.9]))
        narrow = assumed_range(known, np.zeros(1), np.array([103.9]))

        assert narrow.high[0] == pytest.approx(1.0 / 3.0)
        assert narrow.high[0] < wide.high[0]
        assert narrow.low[0] == wide.low[0]

    def test_it_does_not_jump_at_the_highest_supply_voltage(self) -> None:
        voltage = np.array([102.9, 102.99, 103.0, 103.01, 103.1])
        data = replace(GRID, supply_voltage_pct=100.0, supply_tolerance_pct=3.0)

        high = assumed_range(data, np.zeros(5), voltage).high

        assert np.abs(np.diff(high)).max() < 0.05 and high.min() == pytest.approx(0.3)

    def test_a_high_voltage_still_leaves_some_load_possible(self) -> None:
        """PV on the same cable raises the voltage too, even if the transformer is loaded."""
        known = replace(GRID, supply_voltage_pct=100.0)

        found = assumed_range(known, np.ones(1), np.array([106.0]))

        assert (found.low[0], found.high[0]) == (pytest.approx(-0.675), 0.3)


class TestLearning:
    """The learned range is checked on days that were not used for it."""

    def data(self, days: int, drift: float = 0.0) -> tuple[np.ndarray, ...]:
        random = np.random.default_rng(5)
        rows = days * 96
        day = np.repeat(np.arange(days), 96)
        hour = np.tile(np.arange(96) // 4, days)
        sun = np.clip(np.sin((hour - 6.0) / 12.0 * np.pi), 0.0, None) * random.uniform(
            0.2, 1.0, rows
        )
        load = 0.3 - 0.9 * sun + random.normal(0.0, 0.05, rows) + drift * day
        inputs = features(hour, day % 7 >= 5, sun)
        return inputs, load, day, 1 + day

    def test_the_range_contains_the_load_as_often_as_it_says(self) -> None:
        inputs, load, day, day_of_year = self.data(60)
        model = learn(inputs[day < 40], load[day < 40], day[day < 40], day_of_year[day < 40])
        assert model is not None

        found: LoadRange = model.predict(inputs[day >= 40])

        inside = (load[day >= 40] >= found.low) & (load[day >= 40] <= found.high)
        assert model.reliable
        assert inside.mean() == pytest.approx(model.coverage, abs=0.03)
        assert model.width == pytest.approx(0.05 * 3.29, rel=0.1)

    def test_more_sun_than_learned_gives_at_least_the_highest_known_feedback(self) -> None:
        """The first clear day after dull weeks is the one with the highest feedback."""
        inputs, load, day, day_of_year = self.data(20)
        dull = inputs[:, 25] < 0.4
        model = learn(inputs[dull], load[dull], day[dull], day_of_year[dull])
        assert model is not None
        noon = features(np.full(4, 12), np.zeros(4), np.array([0.3, 0.48, 0.9, np.nan]))

        found = model.predict(noon)

        assert model.covers(noon).tolist() == [True, True, True, False]
        assert model.sunnier(noon).tolist() == [False, True, True, False]
        assert found.expected is not None
        assert found.expected[0] > found.expected[1] == found.expected[2]
        assert found.expected[1] == pytest.approx(0.3 - 0.9 * 0.4, abs=0.02)

    @pytest.mark.parametrize(
        ("factor", "failed"),
        [(1.0, False), (0.02, False), (0.001, True), (0.0, True), (1000.0, True)],
        ids=["right", "few houses", "kW read as W", "always 0", "W read as kW"],
    )
    def test_days_with_a_meter_that_can_not_be_right(self, factor: float, failed: bool) -> None:
        _, load, day, _ = self.data(20)
        load = np.where(day >= 15, load * factor, load)

        found = failed_days(load, day)

        assert not found[day < 15].any()
        assert (found[day >= 15] == failed).all()

    def test_some_hours_do_not_tell_a_failed_meter(self) -> None:
        load = np.where(np.arange(96) < 20, 0.1, np.nan)

        assert not failed_days(load, np.zeros(96)).any()

    def test_too_few_days_give_no_model(self) -> None:
        assert learn(*self.data(13)) is None

    def test_gaps_in_the_measurement_are_left_out(self) -> None:
        inputs, load, day, day_of_year = self.data(20)
        load[::3] = np.nan

        model = learn(inputs, load, day, day_of_year)

        assert model is not None and model.days == 20

    @pytest.mark.parametrize(("day", "gap"), [(1, 0), (40, 20), (360, 6)])
    def test_the_distance_to_a_season_goes_around_the_year(self, day: int, gap: int) -> None:
        model = learn(*self.data(20))

        assert model is not None and model.season_gap_days(day) == gap


class TestAssessment:
    """A range only says something if all of it does."""

    @pytest.mark.parametrize(
        ("low", "high", "expected"),
        [
            (0.85, 1.1, "high_load"),
            (-0.9, -0.6, "high_feedback"),
            (-0.3, 0.6, "normal"),
            (0.5, 0.9, "possible"),
        ],
    )
    def test_verdict(self, low: float, high: float, expected: str) -> None:
        assert assess(low, high, 0.8, 0.5) == expected

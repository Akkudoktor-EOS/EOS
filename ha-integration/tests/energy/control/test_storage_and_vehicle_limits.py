"""Storage groups, backup reports and vehicle limits behave as planned, also at the edges."""
from dataclasses import replace
from datetime import datetime, timedelta
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

import pytest

from custom_components.eos_energiezentrale.energy.control.devices import DeviceSite
from custom_components.eos_energiezentrale.energy.control.late_charging import BUFFER_S, MARGIN, latest_start
from custom_components.eos_energiezentrale.energy.model.domain import current_for_power, estimate_soc
from custom_components.eos_energiezentrale.energy.plugins.fronius import Fronius
from custom_components.eos_energiezentrale.energy.sdk import BatteryReading
from custom_components.eos_energiezentrale.energy.sdk.contracts import BatteryCommand, PowerSupplyReading
from helpers.common import NOW
from helpers.controller import case, plan_charging, tick  # noqa: F401 (fixture)
from helpers.deye_modbus import deye


def test_a_backup_report_without_any_numbers_stops_the_wallbox(case):
    charging = plan_charging(case)
    case.box.pause.reset_mock()
    case.battery.read.return_value = BatteryReading(50, 0, 0, power_supply=PowerSupplyReading('grid', NOW + timedelta(seconds=145)))
    tick(case, 145, charging)
    assert not case.app.backup_paused
    # The numbers are missing and bridged, the fresh backup report is not.
    case.battery.read.return_value = BatteryReading(
        None, None, None, power_supply=PowerSupplyReading('backup', NOW + timedelta(seconds=150)))
    tick(case, 150, charging)
    assert case.app.backup_paused
    case.box.pause.assert_called()


def test_deye_support_never_discharges_into_the_grid():
    with deye() as (driver, server, _):
        server.registers[590] = 0
        server.registers[625] = -500 & 65535
        server.registers[690] = 65535
        # The vehicle draws nothing yet: the required support is checked, not forced.
        driver.apply(BatteryCommand('limits', discharge_w=4000, min_soc=20, max_soc=90, required_discharge_w=880), {})
        assert server.registers[1109] == 0


class TestStorageGroup:
    def group(self):
        rows = {}
        ha = Mock()
        ha.state.side_effect = lambda entity: rows[entity]
        ha.set.side_effect = lambda entity, value: rows[entity].update(state=str(value))
        devices = []
        for name in ('a', 'b'):
            ids = {key: f"{'select' if key == 'mode' else 'sensor' if key in ('soc', 'charge_power', 'discharge_power') else 'number'}.{name}_{key}"
                   for key in Fronius.defaults if key != 'grid_discharge'}
            for key, entity in ids.items():
                unit = {'soc': '%', 'mode': None}.get(key, 'W')
                rows[entity] = {'state': 'Auto' if key == 'mode' else '50' if key == 'soc' else '0',
                                'attributes': {'unit_of_measurement': unit, 'max': 5000, 'step': 10},
                                'last_updated': NOW.isoformat(), 'last_reported': NOW.isoformat()}
            devices.append({'id': name, 'name': name, 'kind': 'battery', 'plugin': 'fronius', 'parameters': ids,
                            'capacity_wh': 10000, 'charge_w': 3000, 'discharge_w': 3000})
        return DeviceSite(ha, devices), ha, rows

    def apply(self, site, rows, command):
        with patch('custom_components.eos_energiezentrale.energy.control.devices.datetime') as clock:
            clock.now.return_value = NOW
            site.apply(replace(command, min_soc=10, max_soc=90), {key: dict(row) for key, row in rows.items()})

    def modes(self, rows):
        return [rows[f'select.{name}_mode']['state'] for name in ('a', 'b')]

    def test_unchanged_charging_does_not_switch_the_mode_back_and_forth(self):
        site, ha, rows = self.group()
        for watts in (4000, 4000, 3000):
            self.apply(site, rows, BatteryCommand('grid_charge', watts))
            assert self.modes(rows) == [Fronius.modes['grid_charge']] * 2
        mode_writes = [call.args for call in ha.set.call_args_list if call.args[0].startswith('select.')]
        # One neutral step before the new direction, then the mode itself.
        assert len(mode_writes) == 4
        assert [rows[f'number.{name}_grid_charge']['state'] for name in ('a', 'b')] == ['1500.0', '1500.0']

    def test_a_restarted_group_reaches_the_mode_it_already_had(self):
        site, ha, rows = self.group()
        for name in ('a', 'b'):
            rows[f'select.{name}_mode']['state'] = Fronius.modes['grid_charge']
        self.apply(site, rows, BatteryCommand('grid_charge', 4000))
        assert self.modes(rows) == [Fronius.modes['grid_charge']] * 2


    def sent(self, site):
        """Record the share each storage receives, without changing what it does."""
        shares = {}
        for row, driver in site.batteries:
            def spy(command, states, apply=driver.apply, name=row['id']):
                shares[name] = command
                return apply(command, states)
            driver.apply = spy
        return shares

    def test_each_discharging_storage_covers_only_its_share_of_the_demand(self):
        site, _, rows = self.group()
        site.batteries[1][0]['discharge_w'] = 1000
        shares = self.sent(site)
        self.apply(site, rows, BatteryCommand('limits', charge_w=0, discharge_w=4000, net_demand_w=3000))
        assert shares['a'].discharge_w > shares['b'].discharge_w > 0
        # Each storage regulates to its own share; together they cover the demand once.
        assert sum(share.net_demand_w for share in shares.values()) == pytest.approx(3000)
        for share in shares.values():
            assert share.net_demand_w == pytest.approx(share.discharge_w)

    def test_a_storage_without_discharge_and_a_surplus_keep_the_whole_value(self):
        site, _, rows = self.group()
        rows['sensor.b_soc']['state'] = '10'  # At its lower bound: no discharge share.
        shares = self.sent(site)
        self.apply(site, rows, BatteryCommand('limits', charge_w=0, discharge_w=4000, net_demand_w=2000))
        assert shares['b'].discharge_w == 0 and shares['b'].net_demand_w == 2000
        assert shares['a'].discharge_w == shares['a'].net_demand_w == 2000
        shares.clear()
        rows['sensor.b_soc']['state'] = '50'
        self.apply(site, rows, BatteryCommand('limits', charge_w=4000, discharge_w=0, net_demand_w=-2000))
        assert [shares[name].net_demand_w for name in ('a', 'b')] == [-2000, -2000]


def test_the_latest_start_counts_real_hours_when_the_clocks_change():
    departure = datetime(2026, 3, 29, 4, tzinfo=ZoneInfo('Europe/Berlin'))
    start = latest_start(50, 70, 36800, 1, 3680, departure)
    assert departure.timestamp() - start.timestamp() == pytest.approx(2 * 3600 * MARGIN + BUFFER_S)


def test_without_a_vehicle_capacity_only_a_reading_counts():
    # No crash, and no frozen estimate that keeps a charge going once the sensor is gone.
    assert estimate_soc(50, None, False, True, 3600, 3600, 5, 0, .9) is None
    assert estimate_soc(50, 48, False, True, 3600, 3600, 5, 0, .9) == 48


def test_a_rounded_factor_of_eos_keeps_the_lowest_current():
    # A factor sent with few digits lands just below 6 A; that is no stop.
    assert current_for_power(6 * 690 * (1 - 1e-7), 3, .1, 16) == 6
    assert current_for_power(12 * 690 * (1 - 1e-8), 3, .1, 16) == 12


def test_the_rounding_tolerance_never_exceeds_a_device_or_grid_limit():
    assert current_for_power(11040, 3, .1, 15.9999995) == 15.9
    assert current_for_power(11040, 3, .1, 16, hard_limit=16 * 690 * (1 - 1e-7)) == 15.9

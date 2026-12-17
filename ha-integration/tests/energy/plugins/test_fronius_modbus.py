"""Exercise the native plugin against a local Modbus TCP inverter emulator."""
from datetime import timedelta
import json
import socket
import struct
from unittest.mock import Mock, patch

import pytest

from custom_components.eos_energiezentrale.energy.plugins._transport.modbus_tcp import ModbusError, ModbusTCP
from custom_components.eos_energiezentrale.energy.sdk.contracts import UnsupportedFeature
from custom_components.eos_energiezentrale.energy.sdk.contracts import BatteryCommand
from custom_components.eos_energiezentrale.energy.control.drivers import BATTERY_DRIVERS

from helpers.common import NOW
from helpers.fronius_modbus import inverter


@pytest.mark.parametrize("address", [40342, 40352])
@pytest.mark.parametrize("mode,charge,discharge,expected", [
    ("limits", 2500, 1000, [2000, 5000]),
    ("block_discharge", 2500, 1000, [0, 5000]),
    ("grid_charge", 2500, 0, [65536 - 5000, 5000]),
    ("grid_discharge", 0, 2500, [5000, 65536 - 5000]),
])
def test_power_windows_are_scaled_signed_atomic_and_confirmed(address, mode, charge, discharge, expected):
    with inverter(address, export=True) as (driver, server):
        driver.apply(BatteryCommand(mode, charge, discharge), {})
        assert (server.base + 10, expected) in server.writes
        assert server.registers[server.base + 3] == 3
        assert server.registers[server.base + 13] == 300
        assert server.registers[server.base + 15] == int(mode == "grid_charge")


def test_limits_clamp_and_round_down_and_renew_unchanged_commands():
    with inverter() as (driver, server):
        command = BatteryCommand("limits", 999999, 1234.56)
        driver.apply(command, {})
        driver.apply(command, {})
        assert server.writes.count((server.base + 13, [300])) == 2
        assert server.registers[server.base + 11] == 10000
        assert server.registers[server.base + 10] == 2469


def test_release_disables_limits_and_restores_original_grid_permission():
    with inverter() as (driver, server):
        driver.apply(BatteryCommand("grid_charge", 1000, 0), {})
        driver.release({})
        assert server.registers[server.base + 3] == 0
        assert server.registers[server.base + 15] == 0
        # Retrying release after a reconnect also disables leftover limits.
        server.registers[server.base + 3] = 3
        driver.original_grid = None
        driver.release({})
        assert server.registers[server.base + 3] == 0


def test_export_requires_explicit_capability_before_any_connection():
    with inverter() as (driver, server):
        with pytest.raises(UnsupportedFeature):
            driver.apply(BatteryCommand("grid_discharge", 0, 1000), {})
        assert not server.writes
        assert driver.model is None


@pytest.mark.parametrize("offset,value", [(0, 0), (0, 65535), (16, 32768), (23, 32768), (3, 4), (15, 65535)])
def test_invalid_device_data_prevents_all_writes(offset, value):
    with inverter() as (driver, server):
        server.registers[server.base + offset] = value
        with pytest.raises(ModbusError):
            driver.apply(BatteryCommand("limits", 1000, 1000), {})
        assert not server.writes


def test_missing_or_changed_model_never_writes_to_cached_addresses():
    with inverter() as (driver, server):
        server.registers[server.base - 2] = 65535
        with pytest.raises(ModbusError):
            driver.apply(BatteryCommand("limits", 1000, 1000), {})
        assert not server.writes

        # Rediscover a valid model, then refuse a changed cached layout.
        server.registers[server.base - 2] = 124
        driver.apply(BatteryCommand("limits", 1000, 1000), {})
        server.writes.clear()
        server.registers[server.base - 2] = 65535
        with pytest.raises(ModbusError):
            driver.apply(BatteryCommand("limits", 1000, 1000), {})
        assert not server.writes


def test_non_fronius_device_is_not_controlled():
    with inverter() as (driver, server):
        server.registers[40004] = 0
        with pytest.raises(ModbusError):
            driver.apply(BatteryCommand("limits", 1000, 1000), {})
        assert not server.writes


def test_rejected_and_unconfirmed_commands_are_failures():
    with inverter() as (driver, server):
        server.reject = True
        with pytest.raises(ModbusError):
            driver.apply(BatteryCommand("limits", 1000, 1000), {})
        server.reject = False
        server.ignore_writes = True
        with pytest.raises(ModbusError):
            driver.apply(BatteryCommand("limits", 1000, 1000), {})
        assert server.registers[server.base + 3] == 0


@pytest.mark.parametrize("address", [40342, 40352])
def test_telemetry_is_read_directly_without_ha_entities(address):
    with inverter(address) as (driver, server):
        measured = driver.read({}, NOW)
        assert (measured.soc, measured.charge, measured.discharge) == (55, 1500, 0)
        assert (measured.soc_sample, measured.charge_sample, measured.discharge_sample) == (NOW, NOW, NOW)
        assert all(not identity for identity in driver.ids.values())
        assert not server.writes


def test_telemetry_reads_new_values_on_each_poll():
    with inverter() as (driver, server):
        measured = driver.read({}, NOW)
        assert (measured.soc, measured.charge, measured.discharge) == (55, 1500, 0)
        server.registers[server.base + 6] = 5700
        server.registers[40130] = 0
        server.registers[40150] = 2500
        later = NOW + timedelta(seconds=120)
        measured = driver.read({}, later)
        assert (measured.soc, measured.charge, measured.discharge) == (57, 0, 2500)
        assert measured.discharge_sample == later
        server.reject = True
        with pytest.raises(ModbusError):
            driver.read({}, later + timedelta(seconds=20))


@pytest.mark.parametrize("offset,value", [(6, 65535), (20, 32768), (6, 10001)])
def test_invalid_soc_is_unknown_not_zero(offset, value):
    with inverter() as (driver, server):
        server.registers[server.base + offset] = value
        measured = driver.read({}, NOW)
        assert measured.soc is None and measured.soc_sample is None
        assert measured.charge == 1500


@pytest.mark.parametrize("register,value", [(40130, 65535), (40073, 32768), (40073, 5)])
def test_invalid_power_and_scale_are_unknown(register, value):
    with inverter() as (driver, server):
        server.registers[register] = value
        measured = driver.read({}, NOW)
        assert measured.charge is None and measured.charge_sample is None


def test_power_scaling_uses_unsigned_words_and_channel_ids():
    with inverter() as (driver, server):
        server.registers[40073] = 65535  # -1 power scale
        server.registers[40119] = 4     # Swap storage channels: classify by ID.
        server.registers[40139] = 3
        server.registers[40130] = 40000  # uint16, not signed int16
        server.registers[40150] = 15000
        measured = driver.read({}, NOW)
        assert (measured.charge, measured.discharge) == (1500, 4000)


@pytest.mark.parametrize('scale,factor', [(65531, 1e-5), (65526, 1e-10)])
def test_fine_power_scales_keep_pv_and_battery_power(scale, factor):
    # A GEN24 reports small night-time DC power with a finer scale such as -5.
    with inverter() as (driver, server):
        server.registers[40073] = scale
        server.registers[40130], server.registers[40150] = 33091, 36105
        measured = driver.read({}, NOW)
        assert measured.charge == pytest.approx(33091 * factor)
        assert measured.discharge == pytest.approx(36105 * factor)
        assert measured.measurements['solar'].value == pytest.approx((900 + 1100) * factor)
        assert not any(issue['code'] == 'plugin_measurements_incomplete' for issue in driver.telemetry_status)


@pytest.mark.parametrize('register,value,reason,address', [
    (40073, 65525, 'scale_invalid', 40073), (40130, 65535, 'not_implemented', 40130), (40073, 10, 'out_of_range', 40130)])
def test_missing_mppt_power_names_its_cause_and_register(register, value, reason, address):
    with inverter() as (driver, server):
        server.registers[register] = value
        driver.read({}, NOW)
        issue = next(item for item in driver.telemetry_status if item.get('source_problems'))
        problems = {row['measurement']: row['reason'] for row in issue['source_problems']}
        assert problems['battery_charge'] == reason
        assert issue['details']['stage'] == 'mppt' and issue['details']['address'] == address


def test_coarse_power_scale_keeps_implausible_values_unknown():
    with inverter() as (driver, server):
        server.registers[40073] = 10
        measured = driver.read({}, NOW)
        # 1500 W raw * 10^10 exceeds the plausible range: unknown, never a wrong value.
        assert measured.charge is None and measured.measurements['solar'].value is None
        assert measured.discharge == 0


@pytest.mark.parametrize('scale', [65525, 11, 32768])
def test_power_scales_outside_the_sunspec_range_are_unknown(scale):
    with inverter() as (driver, server):
        server.registers[40073] = scale
        measured = driver.read({}, NOW)
        assert measured.charge is None and measured.discharge is None
        assert measured.measurements['solar'].value is None


def test_missing_battery_channel_never_uses_pv_power():
    with inverter() as (driver, server):
        server.registers[40119] = 5  # No channel 3.
        measured = driver.read({}, NOW)
        assert measured.charge is None
        assert measured.discharge == 0


@pytest.mark.parametrize("raw,expected", [(0, 0), (10000, 100)])
def test_soc_endpoints_and_idle_power_are_valid(raw, expected):
    with inverter() as (driver, server):
        server.registers[server.base + 6] = raw
        server.registers[40130] = 0
        measured = driver.read({}, NOW)
        assert (measured.soc, measured.charge, measured.discharge) == (expected, 0, 0)
        assert measured.soc_sample == NOW


def test_missing_mppt_still_allows_returning_storage_control_to_auto():
    with inverter() as (driver, server):
        server.registers[40069] = 999  # No model 160.
        server.registers[server.base + 3] = 3
        with pytest.raises(ModbusError):
            driver.read({}, NOW)
        assert not server.writes
        driver.release({})
        assert server.registers[server.base + 3] == 0


@pytest.mark.parametrize("register,value", [(40070, 89), (40077, 3), (40139, 3)])
def test_inconsistent_mppt_layout_is_rejected(register, value):
    with inverter() as (driver, server):
        server.registers[register] = value
        with pytest.raises(ModbusError):
            driver.read({}, NOW)
        assert not server.writes


@pytest.mark.parametrize("override", [{"port": 0}, {"port": 502.5}, {"unit_id": 0}, {"unit_id": 248},
                                      {"host": "http://inverter"}, {"host": "host/path"}, {"host": "a\nb"}])
def test_bad_connection_settings_fail_without_connecting(override):
    params = {"host": "inverter.local", **override}
    with patch("socket.create_connection") as connect, pytest.raises(ValueError):
        BATTERY_DRIVERS["fronius_modbus"](None, params)
    connect.assert_not_called()


@pytest.mark.parametrize("header,pdu", [
    ((2, 0, 5, 1), b"\x03\x02\x00\x01"),  # Wrong transaction.
    ((1, 1, 5, 1), b"\x03\x02\x00\x01"),  # Wrong protocol.
    ((1, 0, 5, 2), b"\x03\x02\x00\x01"),  # Wrong unit.
    ((1, 0, 65535, 1), b""),  # Unbounded length.
    ((1, 0, 5, 1), b"\x04\x02\x00\x01"),  # Wrong function.
    ((1, 0, 5, 1), b"\x03\x04\x00\x01"),  # Wrong byte count.
    ((1, 0, 3, 1), b"\x83\x03"),  # Device exception.
])
def test_invalid_transport_responses_fail_closed(header, pdu):
    connection = Mock()
    buffer = bytearray(struct.pack(">HHHB", *header) + pdu)

    def recv(count):
        data = bytes(buffer[:count])
        del buffer[:count]
        return data

    connection.recv.side_effect = recv
    connection.__enter__ = Mock(return_value=connection)
    connection.__exit__ = Mock(return_value=False)
    with patch("socket.create_connection", return_value=connection), pytest.raises(ModbusError):
        ModbusTCP("inverter.local", 502, 1).read(40000, 1)


def test_transport_timeout_propagates_without_retrying_writes():
    with patch("socket.create_connection", side_effect=socket.timeout), pytest.raises(TimeoutError):
        ModbusTCP("inverter.local", 502, 1).write(40345, [3])


@pytest.mark.parametrize("identity,value,expected", [(203,1234,123.4),(203,65536-1234,-123.4),
                                                   (203,0,0),(213,1234.5,1234.5),(213,-456.5,-456.5)])
def test_grid_meter_uses_gateway_unit_and_signed_integer_or_float_model(identity,value,expected):
    with inverter() as (driver, server):
        meter=server.meters[200]
        meter[40069]=identity
        meter[40070]=105 if identity==203 else 124
        if identity==203:
            meter[40087]=value
            meter[40091]=65535  # -1 scaling, read each time.
        else:
            meter[40097],meter[40098]=struct.unpack('>HH',struct.pack('>f',value))
        measured=driver.read({},NOW)
        assert measured.measurements['grid'].value==expected
        assert measured.measurements['grid'].sample==NOW
        assert 200 in server.read_units and not server.writes


def test_grid_meter_failure_keeps_battery_data_and_never_reuses_a_value():
    with inverter() as (driver,server):
        assert driver.read({},NOW).measurements['grid'].value==1000
        server.meters.clear()
        measured=driver.read({},NOW+timedelta(seconds=20))
        assert measured.measurements['grid'].value is None
        assert (measured.soc,measured.charge,measured.discharge)==(55,1500,0)


@pytest.mark.parametrize("identity,value", [(203,32768),(213,float('nan')),(213,float('inf'))])
def test_invalid_grid_meter_values_are_unknown(identity,value):
    with inverter() as (driver,server):
        meter=server.meters[200]
        meter[40069]=identity
        meter[40070]=105 if identity==203 else 124
        if identity==203: meter[40087]=value
        else: meter[40097],meter[40098]=struct.unpack('>HH',struct.pack('>f',value))
        assert driver.read({},NOW).measurements['grid'].value is None


def test_meter_sign_override_and_disabling_the_meter():
    with inverter() as (driver,server):
        driver.grid_invert=True
        assert driver.read({},NOW).measurements['grid'].value==-1000
        params={'host':'127.0.0.1','port':server.server_address[1],'grid_meter_enabled':False}
        disabled=BATTERY_DRIVERS['fronius_modbus'](None,params)
        server.read_units.clear()
        assert 'grid' not in disabled.measurement_keys
        values=disabled.read({},NOW).measurements
        assert 'grid' not in values and 'house_total' not in values
        assert values['solar'].value==2000
        assert 200 not in server.read_units


@pytest.mark.parametrize('identity,ac,grid,house',[
    (103,500,1000,1500), (113,500,1000,1500),
    (103,2000,-1500,500), (113,2000,-1500,500),
    (103,-1000,1500,500), (113,-1000,1500,500),
    (103,0,0,0), (113,0,0,0),
])
def test_pv_and_house_are_available_from_modbus_with_correct_ac_balance(identity,ac,grid,house):
    with inverter() as (driver,server):
        server.registers[40159]=identity
        if identity==103:
            server.registers[40160]=50
            server.registers[40211],server.registers[40212]=999,server.base-2-40213
            server.registers[40173]=int(ac*10)&65535
            server.registers[40174]=65535  # -1 scale
        else:
            server.registers[40181],server.registers[40182]=struct.unpack('>HH',struct.pack('>f',ac))
        server.meters[200][40087]=grid&65535
        measured=driver.read({},NOW)
        assert measured.measurements['solar'].value==2000
        assert measured.measurements['house_total'].value==house
        assert measured.measurements['grid'].value==grid
        assert not server.writes


@pytest.mark.parametrize('register,value',[(40159,999),(40181,32704)])
def test_missing_or_invalid_ac_power_keeps_house_unknown_but_pv_and_grid_available(register,value):
    with inverter() as (driver,server):
        # Float high word 0x7FC0 represents NaN.
        server.registers[register]=value
        values=driver.read({},NOW).measurements
        assert values['house_total'].value is None
        assert values['solar'].value==2000 and values['grid'].value==1000
        server.registers[40159]=113
        server.registers[40181],server.registers[40182]=struct.unpack('>HH',struct.pack('>f',500.))
        assert driver.read({},NOW+timedelta(seconds=20)).measurements['house_total'].value==1500


def test_inconsistent_negative_house_balance_is_unknown_not_clamped_to_zero():
    with inverter() as (driver,server):
        server.meters[200][40087]=(-1000)&65535
        assert driver.read({},NOW).measurements['house_total'].value is None


def test_invalid_pv_channel_is_not_a_partial_or_zero_pv_total():
    with inverter() as (driver,server):
        server.registers[40090]=65535  # MPP1 power unavailable.
        values=driver.read({},NOW).measurements
        assert values['solar'].value is None
        assert values['house_total'].value==1500  # AC balance is independent.


def test_missing_grid_meter_keeps_house_unknown_and_pv_available():
    with inverter() as (driver,server):
        server.meters.clear()
        values=driver.read({},NOW).measurements
        assert values['grid'].value is None and values['house_total'].value is None
        assert values['solar'].value==2000


def test_three_empty_sensor_fields_use_the_real_plugin_in_controller_and_accounting():
    import helpers.controller as requirements
    from custom_components.eos_energiezentrale.energy.accounting.ledger import Accounting
    from custom_components.eos_energiezentrale.const import DEFAULTS
    from custom_components.eos_energiezentrale.energy.control.settings import Configuration
    from custom_components.eos_energiezentrale.flow.validation import validate_options
    fixture=requirements.ControllerCase();fixture.setUp()
    try:
        with inverter() as (driver,server):
            options={**DEFAULTS,**fixture.config.options,'pv_entity':'','house_entity':'','grid_entity':'',
                     'wallbox_type':'none','battery_type':'fronius_modbus',
                     'battery_parameters':json.dumps({'host':'127.0.0.1','port':server.server_address[1]})}
            validate_options(options)
            fixture.app.config=Configuration(options,fixture.ha,fixture.directory)
            fixture.app.config.eos=fixture.eos
            ledger=Accounting(fixture.directory,fixture.config.zone)
            ledger.configure({'efficiency_source':'manual','pv_price_source':'manual','pv_price_ct':8.2})
            for seconds in (0,60):
                now=NOW+timedelta(seconds=seconds)
                # Keep the other, explicitly configured sensors fresh.
                fixture.ha.states.return_value=fixture.states(when=now)
                fixture.app.tick(now,seconds)
                ledger.observe(fixture.app.live)
            assert fixture.app.live['solar']==2000
            assert fixture.app.live['grid']==1000
            assert fixture.app.live['house_total']==1500
            sources=fixture.app.snapshot(now)['source_configuration']
            for key in ('solar','grid','house_total'):
                assert sources['sources'][key]['source']['type']=='plugin'
                assert sources['sources'][key]['available']
                assert key not in sources['missing']
            report=ledger.report({'period':'day'},now)
            amount=report['consumers']['house']['total']
            assert amount['kwh']==pytest.approx(500/60000)
            assert amount['cost_unknown_kwh']==0
            assert amount['cost_eur']>0
            assert not server.writes
    finally:
        fixture.doCleanups()

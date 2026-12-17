"""Huawei SUN2000 / LUNA2000 register profile and control over a local Modbus TCP emulator."""
from unittest.mock import patch

import pytest

from custom_components.eos_energiezentrale.energy.plugins._transport import modbus_tcp as _modbus_tcp
from custom_components.eos_energiezentrale.energy.plugins._transport.modbus_tcp import ModbusError
from custom_components.eos_energiezentrale.energy.sdk.contracts import UnsupportedFeature
from custom_components.eos_energiezentrale.energy.sdk.failures import GridChargeUnavailable
from custom_components.eos_energiezentrale.energy.sdk.issues import failure_details
from custom_components.eos_energiezentrale.energy.sdk.contracts import BatteryCommand
from custom_components.eos_energiezentrale.energy.control.drivers import BATTERY_DRIVERS, INVERTER_DRIVERS
from custom_components.eos_energiezentrale.energy.plugins import huawei_modbus

from helpers.common import NOW
from helpers.fronius_modbus import inverter
from helpers.huawei_modbus import huawei, load, put32


def get32(server,address):
    return server.registers[address]<<16 | server.registers[address+1]


def written(server):
    return {address for address,_ in server.writes}


def test_direct_read_includes_soc_battery_pv_grid_ac_and_house_without_ha_sensors():
    with huawei() as (driver,server,_):
        value=driver.read({},NOW)
        assert (value.soc,value.charge,value.discharge)==(60.5,0,1500)
        assert {key:item.value for key,item in value.measurements.items()}=={
            'solar':5500,'grid':1200,'inverter_ac':4000,'house_total':5200}
        assert value.soc_sample==NOW and all(item.sample==NOW for item in value.measurements.values())
        assert not any(driver.ids.values()) and not server.writes


def test_charging_power_export_and_inverted_meter_keep_canonical_signs():
    with huawei() as (driver,server,_):
        put32(server,37765,2000)
        put32(server,37113,800)
        put32(server,32080,-300)
        value=driver.read({},NOW)
        assert (value.charge,value.discharge)==(2000,0)
        assert value.measurements['grid'].value==-800
        assert value.measurements['inverter_ac'].value==-300
    with huawei(invert=True) as (driver,_,_params):
        assert driver.read({},NOW).measurements['grid'].value==-1200


@pytest.mark.parametrize('status',[0,3])
def test_offline_or_faulted_storage_is_not_reported_while_generation_stays(status):
    with huawei() as (driver,server,_):
        server.registers[37762]=status
        value=driver.read({},NOW)
        assert (value.soc,value.charge,value.discharge)==(None,None,None)
        assert value.measurements['solar'].value==5500
        assert driver._source_problems['battery_soc']['address']==37762


@pytest.mark.parametrize('ac,house',[(-1300,0),(-1400,0),(-1401,None)])
def test_house_total_tolerates_skew_between_inverter_and_meter_reads(ac,house):
    with huawei() as (driver,server,_):
        put32(server,32080,ac)  # Grid import 1200 W.
        value=driver.read({},NOW)
        assert value.measurements['house_total'].value==house
        assert value.measurements['inverter_ac'].value==ac and value.measurements['grid'].value==1200
        problem=driver._source_problems.get('house_total')
        assert (problem is None) if house is not None else problem['reason']=='out_of_range'


def test_offline_meter_hides_grid_and_house_but_keeps_battery():
    with huawei() as (driver,server,_):
        server.registers[37100]=0
        value=driver.read({},NOW)
        assert value.measurements['grid'].value is None and value.measurements['house_total'].value is None
        assert value.soc==60.5 and value.measurements['solar'].value==5500
    with huawei(grid=False) as (driver,_,_params):
        assert 'grid' not in driver.read({},NOW).measurements and 'grid' not in driver.measurement_keys


def test_rejected_meter_request_is_a_partial_failure():
    with huawei() as (driver,_,_params):
        with patch.object(driver.connection,'meter',side_effect=ModbusError('Illegal address',exception_code=2)):
            value=driver.read({},NOW)
        assert value.measurements['grid'].value is None and value.soc==60.5
        assert driver._source_problems['grid']['address']==37100


def test_device_site_reads_huawei_as_grid_source():
    from custom_components.eos_energiezentrale.energy.control.devices import DeviceSite
    with huawei() as (_,_server,params):
        site=DeviceSite(None,[{'id':'huawei','name':'Huawei','kind':'battery','plugin':'huawei_modbus',
            'parameters':params,'charge_w':5000,'discharge_w':4500,'capacity_wh':10000,'grid_source':True}])
        value=site.read({},NOW)
        assert value.soc==60.5 and value.measurements['grid'].value==1200


@pytest.mark.parametrize('address,value',[(30000,0x4142),(30071,0),(30073,0),(47000,0)])
def test_wrong_device_or_missing_luna2000_is_rejected_before_any_write(address,value):
    with huawei() as (driver,server,_):
        if address==30073: put32(server,address,value)
        else: server.registers[address]=value
        with pytest.raises(ModbusError): driver.apply(BatteryCommand('limits',1000,1000),{})
        assert not server.writes


def test_pv_variant_reads_an_inverter_without_battery_and_has_no_commands():
    with huawei(enabled=False) as (_,server,params):
        server.registers[47000]=0
        pv=INVERTER_DRIVERS['huawei_modbus'](None,{key:value for key,value in params.items()
            if key not in {'remote_control','grid_discharge_supported'}})
        value=pv.read({},NOW)
        assert value.measurements['solar'].value==5500 and value.measurements['house_total'].value==5200
        assert not hasattr(pv,'apply') and not server.writes
        assert all(address<37700 for function,_,address,_ in server.requests if function==3)


def identity_reads(server):
    return sum(1 for _,_,address,_ in server.requests if address==30000)


def test_identity_is_read_once_and_not_again_after_a_brief_reconnect():
    with huawei() as (driver,server,_):
        driver.read({},NOW)
        driver.read({},NOW)
        assert identity_reads(server)==1
        # A dropped request reconnects; an overloaded SDongle gets no extra identity requests.
        driver.client.close()
        driver.read({},NOW)
        assert identity_reads(server)==1 and driver.client.opened==2
        clock=huawei_modbus.monotonic()+huawei_modbus.IDENTITY_RECHECK_S
        with patch.object(huawei_modbus,'monotonic',return_value=clock):
            driver.read({},NOW)
            assert identity_reads(server)==1  # The same connection stays verified.
            driver.client.close()
            driver.read({},NOW)
        assert identity_reads(server)==2


def test_new_connections_wait_before_the_first_request():
    with inverter() as (_,server),patch.object(_modbus_tcp,'sleep') as sleep:
        load(server)
        driver=BATTERY_DRIVERS['huawei_modbus'](None,{'host':'127.0.0.1','port':server.server_address[1]})
        driver.read({},NOW)
        driver.read({},NOW)
        sleep.assert_called_once_with(1.0)


@pytest.mark.parametrize('mode,charge,discharge,expected',[
    ('limits',3000,2000,(3000,2000)),('limits',999999,1234.9,(5000,1234)),
    ('block_discharge',3000,3000,(3000,0)),('limits',0,0,(0,0))])
def test_limits_set_maximum_powers_only(mode,charge,discharge,expected):
    with huawei() as (driver,server,_):
        driver.apply(BatteryCommand(mode,charge,discharge),{})
        assert (get32(server,47075),get32(server,47077))==expected
        assert written(server)<={47075,47077} and server.registers[47100]==0


def test_unchanged_limits_are_not_written_again():
    with huawei() as (driver,server,_):
        command=BatteryCommand('limits',3000,2000)
        driver.apply(command,{})
        server.writes.clear()
        driver.apply(command,{})
        assert not server.writes


def test_grid_charge_uses_a_renewed_forcible_period_and_starts_last():
    with huawei() as (driver,server,_):
        command=BatteryCommand('grid_charge',2500)
        driver.apply(command,{})
        assert server.registers[47100]==1 and server.registers[47083]==5 and server.registers[47246]==0
        assert get32(server,47247)==2500 and get32(server,47077)==0
        assert server.writes[-1]==(47100,[1])
        server.writes.clear()
        driver.apply(command,{})
        assert server.writes==[(47083,[5]),(47100,[1])]
        driver.apply(BatteryCommand('limits',3000,3000),{})
        assert server.registers[47100]==0 and not driver.owns_forcible


def test_grid_charge_requires_the_inverter_grid_charge_function():
    with huawei() as (driver,server,_):
        server.registers[47087]=0
        with pytest.raises(GridChargeUnavailable) as raised: driver.apply(BatteryCommand('grid_charge',2500),{})
        assert raised.value.reason=='grid_charge_disabled' and not server.writes
        # A refusal by the inverter's own setting is no device failure in the plugin diagnostics.
        assert getattr(driver,'telemetry_status',[])==[]
        # Holding the charge instead needs no grid charge function.
        driver.apply(BatteryCommand('block_discharge',2500),{})
        assert server.registers[47100]==0 and get32(server,47075)==2500 and get32(server,47077)==0


def test_grid_discharge_needs_opt_in_and_uses_forcible_discharge():
    with huawei() as (driver,server,_):
        with pytest.raises(UnsupportedFeature): driver.apply(BatteryCommand('grid_discharge',discharge_w=2000),{})
        assert not server.writes
    with huawei(export=True) as (driver,server,_):
        driver.apply(BatteryCommand('grid_discharge',discharge_w=9000),{})
        assert server.registers[47100]==2 and get32(server,47249)==4500 and get32(server,47075)==0


@pytest.mark.parametrize('register,value,reason',[(47086,5,'storage_mode'),(47100,1,'forcible_foreign'),
                                                  (47100,7,'forcible_foreign')])
def test_foreign_working_mode_or_forcible_command_fails_without_writes(register,value,reason):
    with huawei() as (driver,server,_):
        server.registers[register]=value
        with pytest.raises(ModbusError) as raised: driver.apply(BatteryCommand('limits',1000,1000),{})
        assert not server.writes
        # The cause reaches the notice and the log, the register value does not.
        assert failure_details(raised.value)['reason']==reason
        assert driver.telemetry_status[0]['details']['reason']==reason
        driver.release({})
        assert not server.writes and server.registers[register]==value


def test_release_restores_battery_maxima_after_control():
    with huawei() as (driver,server,_):
        driver.apply(BatteryCommand('grid_charge',2000),{})
        driver.release({})
        assert server.registers[47100]==0
        assert (get32(server,47075),get32(server,47077))==(5000,4500)
        server.writes.clear()
        put32(server,47075,3000)  # A setting chosen elsewhere is kept.
        driver.release({})
        assert not server.writes


def test_release_after_restart_restores_a_leftover_zero_limit():
    with huawei() as (driver,server,_):
        put32(server,47077,0)
        driver.release({})
        assert get32(server,47077)==4500 and get32(server,47075)==5000


def test_lost_start_acknowledgement_stops_the_forcible_command():
    with huawei() as (driver,server,_):
        write=driver.client.write
        def lost_ack(address,values):
            write(address,values)
            if address==47100 and values==[1]: raise ModbusError('Lost start acknowledgement')
        with patch.object(driver.client,'write',side_effect=lost_ack):
            with pytest.raises(ModbusError,match='Lost start'):
                driver.apply(BatteryCommand('grid_charge',1200),{})
        assert server.registers[47100]==0 and not driver.owns_forcible
        assert server.writes[-1]==(47100,[0])


def late_start(driver,server):
    """The SDongle misses the start confirmation and applies the start only afterwards."""
    write=driver.client.write
    def unconfirmed(address,values):
        if address==47100 and values==[1]: raise ModbusError('Start not confirmed')
        write(address,values)
    with patch.object(driver.client,'write',side_effect=unconfirmed):
        with pytest.raises(ModbusError,match='not confirmed'):
            driver.apply(BatteryCommand('grid_charge',1200),{})
    assert not driver.owns_forcible
    server.registers[47100]=1


def test_a_late_applied_own_start_is_stopped_instead_of_seen_as_foreign():
    with huawei() as (driver,server,_):
        late_start(driver,server)
        server.writes.clear()
        driver.apply(BatteryCommand('limits',3000,3000),{})
        assert server.registers[47100]==0 and (47100,[0]) in server.writes and not driver.owns_forcible
        late_start(driver,server)
        driver.apply(BatteryCommand('grid_charge',1500),{})  # Renewed instead of rejected.
        assert server.registers[47100]==1 and get32(server,47247)==1500 and driver.owns_forcible


def test_release_stops_a_late_applied_own_start():
    with huawei() as (driver,server,_):
        late_start(driver,server)
        driver.release({})
        assert server.registers[47100]==0


def test_a_forcible_command_after_the_own_period_is_foreign_again():
    with huawei() as (driver,server,_):
        late_start(driver,server)
        later=huawei_modbus.monotonic()+huawei_modbus.FORCIBLE_OWN_S+1
        server.writes.clear()
        with patch.object(huawei_modbus,'monotonic',return_value=later):
            with pytest.raises(ModbusError,match='outside'):
                driver.apply(BatteryCommand('limits',1000,1000),{})
            driver.release({})
        assert server.registers[47100]==1 and all(address!=47100 for address,_ in server.writes)


def test_unconfirmed_writes_are_not_successful():
    with huawei() as (driver,server,_):
        driver.client.confirm_timeout,driver.client.confirm_interval=.3,.05
        server.ignore_writes=True
        with pytest.raises(ModbusError): driver.apply(BatteryCommand('limits',1000,1000),{})
        assert get32(server,47075)==5000


def test_a_setting_the_sdongle_applies_late_is_still_confirmed():
    with huawei() as (driver,server,_):
        assert driver.client.confirm_timeout>=10 and driver.client.timeout>=10
        driver.client.confirm_interval=.01
        server.apply_after_reads=3
        driver.apply(BatteryCommand('limits',3000,2000),{})
        assert (get32(server,47075),get32(server,47077))==(3000,2000)


def test_a_command_reuses_the_cycle_reading_and_cached_power_limits():
    with huawei() as (driver,server,_):
        driver.read({},NOW)
        server.requests.clear()
        driver.apply(BatteryCommand('limits',3000,2000),{})
        driver.apply(BatteryCommand('limits',3000,2000),{})
        read=[(address,count) for function,_,address,count in server.requests if function==3]
        # Telemetry comes from the cycle's read; both limits arrive in one request, once.
        assert read.count((37046,4))==1 and (37048,2) not in read
        assert (37760,1) not in read and (37762,5) not in read
        server.requests.clear()
        driver.release({})
        read=[(address,count) for function,_,address,count in server.requests if function==3]
        assert (47075,4) in read and (37046,4) not in read


def test_missing_battery_telemetry_blocks_commands():
    with huawei() as (driver,server,_):
        server.registers[37762]=3
        with pytest.raises(ModbusError,match='telemetry') as raised: driver.apply(BatteryCommand('limits',1000,1000),{})
        assert not server.writes and raised.value.reason=='telemetry_missing'


def test_power_limits_come_from_the_battery():
    with huawei() as (driver,server,_):
        assert driver.power_limits({})==(5000,4500)
        put32(server,37048,4000)
        assert driver.power_limits({})==(5000,4000)  # Read fresh; only commands reuse them.
        put32(server,37048,0)
        with pytest.raises(ModbusError): driver.power_limits({})


def test_read_only_configuration_never_writes():
    with huawei(enabled=False) as (driver,server,_):
        driver.read({},NOW)
        driver.release({})
        with pytest.raises(UnsupportedFeature): driver.apply(BatteryCommand('limits'),{})
        assert not server.writes


@pytest.mark.parametrize('params',[{'host':'http://dongle'},{'host':'dongle.local','port':0},
    {'host':'dongle.local','unit_id':0},{'host':'dongle.local','unit_id':1.5},
    {'host':'dongle.local','remote_control':'true'}])
def test_invalid_parameters_fail_without_network_access(params):
    with patch('socket.create_connection') as connect,pytest.raises(ValueError):
        BATTERY_DRIVERS['huawei_modbus'](None,params)
    connect.assert_not_called()

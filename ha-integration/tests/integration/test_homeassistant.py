"""Behavior at HA boundaries, using HA's real state machine and service registry."""
import asyncio
from datetime import datetime, timedelta, timezone
import json
import logging
from pathlib import Path
from time import monotonic
from types import MappingProxyType, SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.exceptions import Unauthorized

from custom_components.eos_energiezentrale import async_setup_entry, async_unload_entry
from custom_components.eos_energiezentrale.bridge.adapter import HomeAssistantAdapter
from custom_components.eos_energiezentrale.bridge.eos_sync import desired_goal, sync_failure
from custom_components.eos_energiezentrale.binary_sensor import EnergyBinarySensor
from custom_components.eos_energiezentrale.config_flow import check, ConfigFlow, OptionsFlow
from custom_components.eos_energiezentrale.const import DOMAIN, GROUPS
from custom_components.eos_energiezentrale.coordinator import EnergyCoordinator
from custom_components.eos_energiezentrale.diagnostics import async_get_config_entry_diagnostics
from custom_components.eos_energiezentrale.energy.control.controller import Controller
from custom_components.eos_energiezentrale.energy.control.settings import Configuration
from custom_components.eos_energiezentrale.panel.frontend import websocket_request
from custom_components.eos_energiezentrale.number import EnergyNumber
from custom_components.eos_energiezentrale.select import ScheduleSelect
from custom_components.eos_energiezentrale.sensor import EnergySensor
from custom_components.eos_energiezentrale.switch import EnergySwitch
from custom_components.eos_energiezentrale.text import EnergyText
from custom_components.eos_energiezentrale.flow.validation import validate_options

from helpers.common import DEFAULTS, ROOT
from helpers.homeassistant import HomeAssistantCase


class HomeAssistantRequirements(HomeAssistantCase):
    async def test_native_backup_sensor_exposes_confirmed_status_and_expires_without_false_grid_recovery(self):
        from custom_components.eos_energiezentrale.binary_sensor import async_setup_entry as setup_sensors
        from custom_components.eos_energiezentrale.energy.views.status import view_state
        coordinator, _ = self.controller()
        sensors = []
        await setup_sensors(self.hass, self.entry, lambda entities:sensors.extend(entities))
        sensor = next(entity for entity in sensors if entity.key == 'backup_power')
        problem = next(entity for entity in sensors if entity.key == 'problem')
        assert sensor.unique_id == self.entry.entry_id+'_backup_power'
        now = datetime.now(timezone.utc)
        for mode, sample, expected, available in (
            ('backup',now,True,True), ('grid',now,False,True),
            ('unknown',None,None,False), ('unsupported',None,None,False),
            ('backup',now-timedelta(seconds=120),None,False)):
            data = view_state({'power_supply':{'state':mode,'sample':sample.isoformat() if sample else None}}, now)
            coordinator.async_set_updated_data(data)
            assert sensor.is_on is expected
            assert sensor.available is available
            assert problem.is_on is (data['power_supply']['state'] == 'unknown')
        coordinator.async_set_updated_data(view_state({'power_supply':{'state':'backup','sample':now.isoformat()}}, now))
        assert sensor.extra_state_attributes['operating_state'] == 'backup'
        assert not problem.is_on  # Normal backup information is not a problem.
        coordinator.closing = True
        assert not sensor.available

    async def test_victron_forms_show_specific_parameter_errors_in_both_configuration_paths(self):
        for params,key in (({'port':502.5},'port'),({'host':'http://private-host'},'host'),
            ({'charge_efficiency':95},'charge_efficiency'),({'discharge_efficiency':0},'discharge_efficiency'),
            ({'control_enabled':True},'release_charge_current'),
            ({'control_enabled':True,'release_charge_current':-1},'release_discharge_power'),
            ({'control_enabled':True,'release_charge_current':''},'release_charge_current'),
            ({'max_discharge_power':4501},'max_discharge_power')):
            for path in ('device','hardware'):
                with self.subTest(params=params,path=path):
                    flow=ConfigFlow();flow.hass=self.hass;flow.context={'language':'de'}
                    raw={'host':'gx.test',**params}
                    with patch('socket.create_connection') as connect:
                        if path=='device':
                            flow._device_kind='battery';flow._device_plugin='victron_modbus';flow._editing_device=None
                            result=await flow.async_step_device_parameters({'id':'device1','name':'Victron','grid_source':True,
                                'capacity_wh':32000,'charge_w':5000,'discharge_w':5000,'parameters':raw})
                        else:
                            flow._hardware_values={**flow.values,'battery_type':'victron_modbus','devices':'null'}
                            result=await flow.async_step_hardware_parameters({'battery_parameters':raw,'wallbox_parameters':{}})
                        connect.assert_not_called()
                    self.assertEqual(result['errors'],{'base':'victron_'+key})
                    self.assertEqual(result['type'],'form')

    async def test_fronius_backup_sensor_is_found_by_registry_after_renaming(self):
        from homeassistant.helpers import entity_registry as er
        from custom_components.eos_energiezentrale.energy.plugins.fronius import Fronius
        from custom_components.eos_energiezentrale.energy.measurements.sources import resolve_sources
        registry = er.async_get(self.hass)
        fronius_entry = ConfigEntry(domain='fronius', data={'host':'inverter.test'}, options={}, version=1,
            minor_version=1, source='user', title='Solar', unique_id='fronius-test',
            discovery_keys=MappingProxyType({}), subentries_data=[])
        with patch.object(self.hass.config_entries, 'async_setup', new_callable=AsyncMock):
            await self.hass.config_entries.async_add(fronius_entry)
        backup = registry.async_get_or_create('binary_sensor','fronius','system-power_flow-backup_mode',
            config_entry=fronius_entry, suggested_object_id='renamed_supply_status')
        power = registry.async_get_or_create('sensor','fronius','system-storage_charging_power',
            config_entry=fronius_entry, suggested_object_id='renamed_charging')
        now = datetime.now(timezone.utc)
        self.hass.states.async_set(backup.entity_id, 'on', timestamp=now.timestamp())
        states = await HomeAssistantAdapter(self.hass)._states()
        driver = Fronius(None, {'charge_power':power.entity_id})
        assert driver.read(states, now).power_supply.mode == 'backup'
        # Fleet source resolution must retain the associations in copied batches.
        _, fleet_states, _ = resolve_sources(DEFAULTS, states, (), now)
        assert driver.read(fleet_states, now).power_supply.mode == 'backup'
        self.hass.states.async_set(backup.entity_id, 'off')
        states = await HomeAssistantAdapter(self.hass)._states()
        assert driver.read(states, states.captured_at).power_supply.mode == 'grid'

    async def test_backup_notice_is_logged_by_coordinator_without_browser_calls(self):
        from custom_components.eos_energiezentrale.energy.sdk.power_supply import supply_view
        from custom_components.eos_energiezentrale.energy.sdk.contracts import PowerSupplyReading
        coordinator, _ = self.controller()
        now = datetime.now(timezone.utc)
        raw = {'live':{}, 'power_supply':supply_view(PowerSupplyReading('backup', now), now)}
        with self.assertLogs('custom_components.eos_energiezentrale.coordinator', level='INFO') as logs:
            coordinator.async_set_updated_data(raw)
            first = coordinator.data
            coordinator.async_set_updated_data(raw)
        assert first['power_supply']['grid_active'] is False
        assert sum('backup_power_active' in item for item in logs.output) == 1
        # The settings diagnostics are presented by the backend with every snapshot.
        assert first['source_diagnostics']['sources'] == [] and first['source_diagnostics']['balance'] is None

    async def test_mode_timeline_splits_history_and_plan_at_the_snapshot_time(self):
        from datetime import timedelta
        coordinator, _ = self.controller()
        measured = datetime.now(timezone.utc) - timedelta(minutes=10)
        raw = {'live':{'time':measured.isoformat()}, 'plan':{'battery':[{'time':measured.isoformat(), 'mode':'IDLE'}]}}
        coordinator.async_set_updated_data(raw)
        battery = coordinator.data['mode_timeline']['battery']
        split = measured.timestamp() * 1000
        assert max(row['end'] for row in battery if row['kind'] == 'history') == split
        assert min(row['start'] for row in battery if row['kind'] == 'plan') == split

    async def test_listener_shutdown_follows_confirmed_release_and_runs_outside_ha_loop(self):
        from threading import get_ident
        coordinator, app = self.controller()
        events=[]
        loop_thread=get_ident()
        app.set_armed.side_effect=lambda *args,**kwargs:events.append('release')
        def close():
            self.assertNotEqual(get_ident(),loop_thread)
            events.append('close')
        app.close_resources.side_effect=close
        await coordinator.async_stop()
        self.assertEqual(events,['release','close'])
        coordinator, app = self.controller()
        app.set_armed.side_effect=OSError('Release unconfirmed')
        with self.assertRaises(OSError):
            await coordinator.async_stop()
        app.close_resources.assert_not_called()

    async def test_ocpp_configuration_has_translated_labels_and_does_not_start_a_server(self):
        from custom_components.eos_energiezentrale.flow.plugin_forms import async_plugin_object, configured
        from custom_components.eos_energiezentrale.energy.control.drivers import WALLBOX_DRIVERS
        flow=OptionsFlow();flow.hass=self.hass;flow.context={'language':'de'}
        with patch('socket.socket.bind',side_effect=AssertionError('Listener in configuration')):
            configured(WALLBOX_DRIVERS['ocpp'],{'password':'test-only-password'})
            control,defaults=await async_plugin_object(flow,WALLBOX_DRIVERS['ocpp'],{'password':'test-only-password'})
        self.assertIn('Ladepunkt',control.config['fields']['charge_point_id']['label'])
        self.assertIn('Messwerte',control.config['fields']['configure_meter_values']['label'])
        self.assertNotIn('password',defaults)

    async def test_slow_history_database_does_not_block_control_changes(self):
        from threading import Event
        coordinator, app = self.controller()
        started, finish = Event(), Event()
        def delayed_history(_config):
            started.set()
            if not finish.wait(5):
                raise TimeoutError("test did not release history request")
            return [{"solar": 123}]
        app.history.read.return_value = []
        with patch("custom_components.eos_energiezentrale.bridge.history.influx_series", side_effect=delayed_history):
            history = asyncio.create_task(coordinator.async_history())
            try:
                self.assertTrue(await asyncio.to_thread(started.wait, 2))
                await asyncio.wait_for(coordinator.async_change(enabled=True), timeout=2)
                app.set_armed.assert_called_once_with(True)
            finally:
                finish.set()
            self.assertEqual((await history)["influx"], [{"solar": 123}])

    async def test_slow_eos_plan_does_not_block_control_or_local_measurements(self):
        from threading import Event
        started, finish = Event(), Event()
        adapter = Mock()
        adapter.states.return_value = {}
        config = Configuration({**DEFAULTS, "wallbox_type": "none"}, adapter, self.directory)
        config.eos = Mock()
        config.eos.solution.return_value = {}

        def delayed_plan():
            started.set()
            if not finish.wait(5):
                raise TimeoutError("test did not release EOS plan request")
            raise OSError("offline")

        config.eos.plan.side_effect = delayed_plan
        app = Controller(adapter, config)
        coordinator = EnergyCoordinator(self.hass, self.entry, app)
        try:
            result = await asyncio.wait_for(coordinator._async_update_data(), timeout=2)
            self.assertIn("time", result["live"])
            self.assertTrue(await asyncio.to_thread(started.wait, 2))
            await asyncio.wait_for(coordinator.async_change(enabled=True), timeout=2)
            self.assertTrue(app.armed)
            self.assertTrue(app.restore_pending)
            self.assertIsNone(app.order_for("battery1", datetime.now(timezone.utc)))
        finally:
            finish.set()
        await asyncio.wait_for(coordinator.eos_sync.poll_tasks["plan"], timeout=3)
        self.assertIn("eos", app.errors)

    async def test_reporting_storage_error_never_disables_device_control(self):
        coordinator, app = self.controller()
        app.armed = True
        coordinator.accounting.current = Mock()
        coordinator.accounting.current.observe.side_effect = OSError("disk full")
        result = await self.poll(coordinator)
        self.assertTrue(result["armed"])
        self.assertIn("accounting",result["errors"])
        app.release.assert_not_called()
        app.remember_control.assert_not_called()

    async def test_slow_accounting_refresh_does_not_block_control_or_apply_stale_settings(self):
        from threading import Event
        from zoneinfo import ZoneInfo
        from custom_components.eos_energiezentrale.energy.accounting.ledger import Accounting

        coordinator, app = self.controller()
        coordinator.accounting.current = Accounting(self.directory, ZoneInfo("Europe/Berlin"))
        started, finish = Event(), Event()

        def delayed_tariff(_now):
            started.set()
            if not finish.wait(5):
                raise TimeoutError("test did not release EOS accounting request")
            return {"constant_ct": 8.2}

        app.config.eos.feedin_accounting.side_effect = delayed_tariff
        app.config.eos.battery_accounting.return_value = {
            "capacity_wh": 11000, "charge_efficiency": .95, "discharge_efficiency": .95}
        try:
            await self.poll(coordinator)
            self.assertTrue(await asyncio.to_thread(started.wait, 2))
            await asyncio.wait_for(coordinator.async_change(enabled=True), timeout=2)
            await asyncio.wait_for(coordinator.async_accounting({"settings": {"pv_price_source": "manual", "pv_price_ct": 12}}), timeout=2)
            self.assertEqual(coordinator.accounting.current.pv_price(), 12)
        finally:
            finish.set()
        await self.settle()
        self.assertIsNone(coordinator.accounting.current.pv_tariff)
        self.assertEqual(coordinator.accounting.current.pv_price(), 12)

    async def test_accounting_refresh_applies_valid_eos_results_after_control_tick(self):
        from zoneinfo import ZoneInfo
        from custom_components.eos_energiezentrale.energy.accounting.ledger import Accounting

        coordinator, app = self.controller()
        coordinator.accounting.current = Accounting(self.directory, ZoneInfo("Europe/Berlin"))
        app.config.eos.feedin_accounting.return_value = {"constant_ct": 8.2}
        app.config.eos.battery_accounting.return_value = {
            "capacity_wh": 11000, "charge_efficiency": .95, "discharge_efficiency": .95}
        await self.poll(coordinator)
        await self.settle()
        self.assertEqual(coordinator.accounting.current.pv_price(), 8.2)
        self.assertEqual(coordinator.accounting.current.effective()["capacity_wh"], 11000)

    async def test_accounting_refresh_keeps_why_efficiency_curves_are_missing_and_warns_once(self):
        from zoneinfo import ZoneInfo
        from custom_components.eos_energiezentrale.energy.accounting.ledger import Accounting

        coordinator, app = self.controller()
        ledger = coordinator.accounting.current = Accounting(self.directory, ZoneInfo("Europe/Berlin"))
        app.config.eos.feedin_accounting.return_value = {"constant_ct": 8.2}
        app.config.eos.battery_accounting.side_effect = lambda _resource: {
            "capacity_wh": 11000, "charge_efficiency": .95, "discharge_efficiency": .95,
            "curves": None, "curves_reason": "battery_profile_unavailable"}
        with self.assertLogs("custom_components.eos_energiezentrale.energy.accounting.ledger", "INFO") as logs:
            for _ in range(2):
                ledger.last_eos_attempt = None
                coordinator.accounting.schedule_refresh()
                await self.settle()
        self.assertEqual(ledger.curves_reason_view(), "battery_profile_unavailable")
        self.assertEqual(sum("battery_profile_unavailable" in line for line in logs.output), 1)

    async def test_shutdown_does_not_wait_for_slow_accounting_request(self):
        from threading import Event
        from zoneinfo import ZoneInfo
        from custom_components.eos_energiezentrale.energy.accounting.ledger import Accounting

        coordinator, app = self.controller()
        coordinator.accounting.current = Accounting(self.directory, ZoneInfo("Europe/Berlin"))
        started, finish = Event(), Event()

        def delayed_tariff(_now):
            started.set()
            if not finish.wait(5):
                raise TimeoutError("test did not release EOS request")
            return {"constant_ct": 8.2}

        app.config.eos.feedin_accounting.side_effect = delayed_tariff
        try:
            await self.poll(coordinator)
            self.assertTrue(await asyncio.to_thread(started.wait, 2))
            await asyncio.wait_for(coordinator.async_stop(), timeout=2)
            self.assertTrue(coordinator.closing)
            self.assertIsNone(coordinator.accounting.current.pv_tariff)
        finally:
            finish.set()

    async def test_cost_settings_are_persisted_and_reported_via_authenticated_api(self):
        from zoneinfo import ZoneInfo
        coordinator, app = self.controller()
        app.config.directory = self.directory
        app.config.zone = ZoneInfo("Europe/Berlin")
        app.config.influx.url = None
        app.controllers = []
        coordinator.accounting.day_historical = {'old_tariff': True}
        await coordinator.async_accounting({"settings":{"pv_price_ct":8,"efficiency_source":"manual"}})
        self.assertIsNone(coordinator.accounting.day_historical)
        report = await coordinator.async_accounting({"period":"month","date":"2026-11-09"})
        self.assertEqual(report["settings"]["pv_price_ct"],8)
        self.assertEqual(report["date"],"2026-11-01")
        self.assertEqual(report["consumers"],{})
        self.assertNotIn("power_profile",report)
        # A day report carries the power profile from the local minute history.
        from custom_components.eos_energiezentrale.energy.adapters.history import History
        app.history = History(self.directory/"profile.sqlite3")
        stamp = datetime(2026,11,9,9,tzinfo=timezone.utc)
        app.history.write(stamp,{"time":stamp.isoformat(),"solar":2000,"grid":0,"battery_charge":0,"battery_discharge":0,"house_total":2000})
        app.config.options["timezone"] = "Europe/Berlin"
        day = await coordinator.async_accounting({"period":"day","date":"2026-11-09"})
        self.assertEqual(day["power_profile"]["points"][0]["total"],{"pv":2000,"battery":0,"grid":0,"unknown":0})
        with self.assertRaises(ValueError):
            await coordinator.async_accounting({"settings":{"charge_efficiency":0}})

    async def test_first_setup_routes_from_sensor_selection_to_plugin_selection(self):
        flow=ConfigFlow();flow.hass=self.hass
        flow.values={**DEFAULTS,'wallbox_type':'none','heat_entity':'','car_soc_entity':''}
        result=await flow.async_step_sensors({key:flow.values[key] for key in ('pv_entity','house_entity','grid_entity','heat_entity','price_entity','car_soc_entity','car_soc_scale')})
        self.assertEqual(result['step_id'],'devices')
        params=await flow.async_step_hardware({'battery_type':'fronius','wallbox_type':'none','vehicle_name':'E-Auto'})
        self.assertEqual(params['step_id'],'hardware_parameters')
        following=await flow.async_step_hardware_parameters({'battery_parameters':{}})
        self.assertEqual(following['step_id'],'limits')

    async def test_plugin_selection_builds_battery_and_wallbox_fields_from_their_schemas(self):
        flow=OptionsFlow();flow.hass=self.hass;flow.handler=self.entry.entry_id;flow.context={"entry_id":self.entry.entry_id}
        selected=await flow.async_step_hardware({"battery_type":"generic","wallbox_type":"generic","vehicle_name":"E-Auto"})
        self.assertEqual(selected["step_id"],"hardware_parameters")
        schema={str(key):value for key,value in selected["data_schema"].schema.items()}
        battery_fields=schema['battery_parameters'].serialize()['selector']['object']['fields']
        wallbox_fields=schema['wallbox_parameters'].serialize()['selector']['object']['fields']
        self.assertIn('soc_scale',battery_fields)
        self.assertIn('phase_switching',wallbox_fields)
        self.assertIn('input_boolean',wallbox_fields['enable']['selector']['entity']['domain'])
        battery={"soc":"sensor.soc","charge_power":"sensor.charge","discharge_power":"sensor.discharge",
                 "mode":"input_select.battery","charge_limit":"input_number.charge","discharge_limit":"input_number.discharge"}
        from helpers.plugins import generic_wallbox
        wallbox,_=generic_wallbox()
        result=await flow.async_step_hardware_parameters({"battery_parameters":battery,"wallbox_parameters":wallbox})
        self.assertEqual(result['type'],'create_entry')
        self.assertEqual(result['data']['battery_type'],'generic')
        self.assertFalse(json.loads(result['data']['wallbox_parameters'])['phase_switching'])

    async def test_direct_fronius_setup_needs_only_connection_settings_without_network_access(self):
        flow=OptionsFlow();flow.hass=self.hass;flow.handler=self.entry.entry_id;flow.context={"entry_id":self.entry.entry_id}
        with patch('socket.create_connection') as connect:
            selected=await flow.async_step_hardware({"battery_type":"fronius_modbus","wallbox_type":"none","vehicle_name":"E-Auto"})
            schema={str(key):value for key,value in selected['data_schema'].schema.items()}
            fields=schema['battery_parameters'].serialize()['selector']['object']['fields']
            self.assertEqual(set(fields),{'host','port','unit_id','grid_discharge_supported',
                                          'grid_meter_enabled','grid_meter_unit_id','grid_meter_invert',
                                          'battery_capacity_wh','additional_inverters','grid_meter_host','grid_meter_port',
                                          'backup_detection_enabled','backup_api_url'})
            result=await flow.async_step_hardware_parameters({'battery_parameters':{'host':'inverter.local'}})
            self.assertEqual(result['type'],'create_entry')
            self.assertEqual(result['data']['battery_type'],'fronius_modbus')
            self.assertEqual(json.loads(result['data']['battery_parameters'])['host'],'inverter.local')
            connect.assert_not_called()

    async def test_http_wallbox_configuration_never_loads_certificates_in_event_loop(self):
        from custom_components.eos_energiezentrale.flow.plugin_forms import configured
        from custom_components.eos_energiezentrale.energy.control.drivers import WALLBOX_DRIVERS
        with (patch('ssl.SSLContext.load_default_certs',side_effect=AssertionError('Certificate I/O in config validation')) as certs,
              patch('socket.create_connection') as connect):
            for plugin in ('goe_http_v2','nrgkick_local'):
                for scheme in ('http','https'):
                    with self.subTest(plugin=plugin,scheme=scheme):
                        values={'url':f'{scheme}://charger.local'}
                        configured(WALLBOX_DRIVERS[plugin],values)
                        validate_options({**DEFAULTS,'wallbox_type':plugin,'wallbox_parameters':json.dumps(values)})
            certs.assert_not_called()
            connect.assert_not_called()

    async def test_http_wallbox_clients_are_created_once_with_the_first_executor_request(self):
        import threading
        import ssl
        from urllib.request import HTTPSHandler
        from helpers.goe import api as goe_api
        from helpers.nrgkick import api as nrgkick_api
        from custom_components.eos_energiezentrale.energy.plugins import goe_http_v2,nrgkick_local
        from datetime import datetime,timezone
        loop_thread=threading.get_ident()
        for module,api in ((goe_http_v2,goe_api),(nrgkick_local,nrgkick_api)):
            with self.subTest(plugin=module.__name__):
                threads=[];original=module.build_opener
                # go-e reads a failed status once more at once, so both attempts fail here.
                failures=2 if module is goe_http_v2 else 1

                def checked_build(*args,**kwargs):
                    threads.append(threading.get_ident())
                    self.assertNotEqual(threads[-1],loop_thread)
                    if len(threads)<=failures: raise OSError('Simulated certificate loading failure')
                    return original(*args,**kwargs)

                with patch.object(module,'build_opener',side_effect=checked_build),api() as (driver,server):
                    self.assertEqual(threads,[])
                    failed=await self.hass.async_add_executor_job(driver.read,{},datetime.now(timezone.utc))
                    self.assertEqual(failed.status,'unavailable')
                    self.assertFalse(server.requests)
                    for _ in range(2):
                        sample=await self.hass.async_add_executor_job(driver.read,{},datetime.now(timezone.utc))
                        self.assertEqual(sample.status,'connected')
                    self.assertEqual(len(threads),failures+1)  # Failures, then one cached successful client.
                    context=next(handler._context for handler in driver.opener.handlers if isinstance(handler,HTTPSHandler))
                    self.assertEqual(context.verify_mode,ssl.CERT_REQUIRED)
                    self.assertTrue(context.check_hostname)

    async def test_multi_fronius_form_roundtrips_without_connecting_and_syncs_eos_group_capacity(self):
        params={'host':'primary.local','battery_capacity_wh':10000,'additional_inverters':json.dumps({
            'roof':{'host':'pv.local'},'garage':{'host':'battery.local','battery':True,'capacity_wh':20000}})}
        flow=OptionsFlow();flow.hass=self.hass;flow.handler=self.entry.entry_id;flow.context={'entry_id':self.entry.entry_id}
        with patch('socket.create_connection') as connect:
            await flow.async_step_hardware({'battery_type':'fronius_modbus','wallbox_type':'none','vehicle_name':'E-Auto'})
            result=await flow.async_step_hardware_parameters({'battery_parameters':params})
            self.assertEqual(result['type'],'create_entry')
            saved=json.loads(result['data']['battery_parameters'])
            self.assertTrue(saved['additional_inverters']['garage']['battery'])
            config=Configuration(result['data'],Mock(),self.directory)
            connect.assert_not_called()
        config.eos=Mock()
        app=Controller(Mock(),config)
        coordinator=EnergyCoordinator(self.hass,self.entry,app)
        coordinator.eos_sync.schedule_battery()
        await self.settle()
        config.eos.set_battery_limits.assert_called_once_with('battery1',20,100,30000,
            config.options['battery_charge_w'],config.options['battery_discharge_w'])
        self.assertTrue(app.snapshot(datetime.now(timezone.utc))['battery_limits']['confirmed'])
        ledger=coordinator.accounting.open()
        ledger.eos_battery={'capacity_wh':10000,'charge_efficiency':.95,'discharge_efficiency':.95}
        self.assertEqual(ledger.effective()['capacity_wh'],30000)

    async def test_general_source_fields_can_be_explicitly_cleared_for_plugin_sources(self):
        from custom_components.eos_energiezentrale.config_flow import schema_for
        cleared={key:'' for key in ('pv_entity','grid_entity','house_entity','price_entity')}
        checked=schema_for('sensors',DEFAULTS)(cleared)
        self.assertTrue(all(checked[key]=='' for key in cleared))
        flow=OptionsFlow();flow.hass=self.hass;flow.handler=self.entry.entry_id;flow.context={"entry_id":self.entry.entry_id}
        result=await flow.async_step_sensors(cleared)
        self.assertEqual(result['type'],'create_entry')
        self.assertTrue(all(result['data'][key]=='' for key in cleared))

    async def test_cleared_pv_house_and_grid_pickers_do_not_reinsert_previous_sensor_ids(self):
        from custom_components.eos_energiezentrale.config_flow import schema_for
        schema=schema_for('sensors',DEFAULTS)
        fields={str(key):key for key in schema.schema}
        for key in ('pv_entity','house_entity','grid_entity'):
            self.assertEqual(fields[key].description['suggested_value'],DEFAULTS[key])
        # The HA form can omit a cleared optional entity picker entirely.
        submitted=schema({'price_entity':DEFAULTS['price_entity']})
        self.assertFalse(any(key in submitted for key in ('pv_entity','house_entity','grid_entity')))
        flow=OptionsFlow();flow.hass=self.hass;flow.handler=self.entry.entry_id;flow.context={"entry_id":self.entry.entry_id}
        result=await flow.async_step_sensors(submitted)
        self.assertEqual(result['type'],'create_entry')
        self.assertTrue(all(result['data'][key]=='' for key in ('pv_entity','house_entity','grid_entity')))
        self.assertEqual(result['data']['price_entity'],DEFAULTS['price_entity'])

    async def test_native_nrgkick_form_contains_no_entity_fields_and_saves_without_network(self):
        flow=OptionsFlow();flow.hass=self.hass;flow.handler=self.entry.entry_id;flow.context={"entry_id":self.entry.entry_id}
        with patch('urllib.request.OpenerDirector.open') as open_request:
            selected=await flow.async_step_hardware({'battery_type':'fronius','wallbox_type':'nrgkick_local','vehicle_name':'E-Auto'})
            schema={str(key):value for key,value in selected['data_schema'].schema.items()}
            fields=schema['wallbox_parameters'].serialize()['selector']['object']['fields']
            self.assertEqual(set(fields),{'url','phase_switching','username','password_env'})
            self.assertFalse(any('entity' in field['selector'] for field in fields.values()))
            result=await flow.async_step_hardware_parameters({'battery_parameters':{},'wallbox_parameters':{'url':'http://nrgkick.local'}})
            self.assertEqual(result['type'],'create_entry')
            self.assertEqual(result['data']['wallbox_type'],'nrgkick_local')
            open_request.assert_not_called()

    async def test_common_battery_form_does_not_edit_hidden_wallboxes_in_a_fleet(self):
        from helpers.controller import definitions
        self.hass.config_entries.async_update_entry(self.entry,options={"vehicles":json.dumps(definitions())})
        flow=OptionsFlow();flow.hass=self.hass;flow.handler=self.entry.entry_id;flow.context={"entry_id":self.entry.entry_id}
        result=await flow.async_step_hardware()
        self.assertEqual(result['step_id'],'devices')
        result=await flow._hardware_selection()
        self.assertEqual({str(key) for key in result['data_schema'].schema},{'battery_type'})
        result=await flow.async_step_hardware({'battery_type':'fronius'})
        self.assertEqual({str(key) for key in result['data_schema'].schema},{'battery_parameters'})
        result=await flow.async_step_hardware_parameters({'battery_parameters':{}})
        self.assertEqual(json.loads(result['data']['vehicles']),definitions())

    async def test_goe_api_v2_is_named_in_wallbox_selector_and_needs_no_entities(self):
        from custom_components.eos_energiezentrale.flow.plugin_forms import plugin_choices
        from custom_components.eos_energiezentrale.energy.control.drivers import WALLBOX_DRIVERS
        self.assertIn('v2',next(row['label'] for row in plugin_choices(WALLBOX_DRIVERS) if row['value']=='goe_http_v2'))
        flow=OptionsFlow();flow.hass=self.hass;flow.handler=self.entry.entry_id;flow.context={'entry_id':self.entry.entry_id}
        with patch('socket.create_connection') as connect:
            await flow.async_step_device_add({'kind':'wallbox'})
            result=await flow.async_step_vehicle_plugin({'wallbox_type':'goe_http_v2'})
            control=next(value for key,value in result['data_schema'].schema.items() if str(key)=='wallbox_parameters')
            self.assertIn('url',control.config['fields'])
            self.assertNotIn('power',control.config['fields'])
            result=await flow.async_step_vehicle_parameters({'id':'goe','name':'go-e car','resource':'ev2',
                'soc_entity':'','soc_scale':'percent','capacity_wh':60000,'charging_efficiency':.9,
                'max_current_a':32,'wallbox_parameters':{'url':'http://charger.local'}})
            self.assertEqual(result['type'],'create_entry')
            rows=json.loads(result['data']['vehicles'])
            self.assertEqual(rows[-1]['wallbox_type'],'goe_http_v2')
            connect.assert_not_called()

    async def test_victron_hacs_can_be_added_read_only_with_entity_selectors(self):
        await self._check_victron_entity_form('victron_ha')

    async def test_official_victron_gx_can_be_added_read_only_with_entity_selectors(self):
        await self._check_victron_entity_form('victron_gx')

    async def _check_victron_entity_form(self,plugin_id):
        flow=ConfigFlow();flow.hass=self.hass;flow.context={'language':'de'}
        with patch('socket.create_connection') as connect:
            await flow.async_step_device_add({'kind':'battery'})
            form=await flow.async_step_device_plugin({'plugin':plugin_id})
            control=next(value for key,value in form['data_schema'].schema.items() if str(key)=='parameters')
            self.assertEqual(control.config['fields']['soc']['selector'].config['domain'],['sensor'])
            self.assertEqual(control.config['fields']['charge_limit']['selector'].config['domain'],['number'])
            self.assertFalse(control.config['fields']['control_enabled']['default'])
            result=await flow.async_step_device_parameters({'id':'venus','name':'Victron Venus','grid_source':True,
                'capacity_wh':10000,'charge_w':5000,'discharge_w':5000,
                'parameters':{'soc':'sensor.victron_soc','battery_power':'sensor.victron_power','grid':'sensor.victron_grid'}})
            self.assertEqual(result['step_id'],'devices')
            validate_options(flow.values)
            config=Configuration(flow.values,Mock(),self.directory)
            driver=config.battery.batteries[0][1]
            self.assertEqual(driver.info.identifier,plugin_id)
            self.assertFalse(driver.features.grid_charge)
            self.assertIn('grid',config.battery.measurement_keys)
            connect.assert_not_called()

    async def test_deye_plugin_form_needs_no_ha_entities_and_opens_no_connections(self):
        flow=ConfigFlow();flow.hass=self.hass;flow.context={'language':'de'}
        with patch('socket.create_connection') as connect:
            await flow.async_step_device_add({'kind':'battery'})
            form=await flow.async_step_device_plugin({'plugin':'deye_modbus'})
            control=next(value for key,value in form['data_schema'].schema.items() if str(key)=='parameters')
            self.assertIn('remote_control',control.config['fields'])
            self.assertNotIn('soc',control.config['fields'])
            result=await flow.async_step_device_parameters({'id':'deye','name':'Deye','grid_source':True,
                'capacity_wh':10000,'charge_w':5000,'discharge_w':5000,'parameters':{'host':'gateway.local'}})
            self.assertEqual(result['step_id'],'devices')
            validate_options(flow.values)
            config=Configuration(flow.values,Mock(),self.directory)
            driver=config.battery.batteries[0][1]
            self.assertEqual(driver.info.identifier,'deye_modbus')
            self.assertFalse(driver.features.grid_charge)
            self.assertTrue(config.battery.uses_dispatch_context)
            connect.assert_not_called()

    async def test_direct_victron_modbus_form_requires_no_homeassistant_entities(self):
        flow=ConfigFlow();flow.hass=self.hass;flow.context={'language':'de'}
        with patch('socket.create_connection') as connect:
            await flow.async_step_device_add({'kind':'battery'})
            form=await flow.async_step_device_plugin({'plugin':'victron_modbus'})
            control=next(value for key,value in form['data_schema'].schema.items() if str(key)=='parameters')
            self.assertIn('host',control.config['fields'])
            self.assertNotIn('soc',control.config['fields'])
            self.assertFalse(control.config['fields']['control_enabled']['default'])
            result=await flow.async_step_device_parameters({'id':'gx','name':'Direct GX','grid_source':True,
                'capacity_wh':10000,'charge_w':5000,'discharge_w':5000,'parameters':{'host':'gx.local'}})
            self.assertEqual(result['step_id'],'devices')
            validate_options(flow.values)
            config=Configuration(flow.values,Mock(),self.directory)
            driver=config.battery.batteries[0][1]
            self.assertEqual(driver.info.identifier,'victron_modbus')
            self.assertFalse(driver.features.grid_charge)
            self.assertIn('house_total',config.battery.measurement_keys)
            connect.assert_not_called()

    async def test_plugin_form_labels_resolve_through_native_ha_translations_with_english_fallback(self):
        from homeassistant.helpers.translation import async_get_translations
        root=ROOT/'custom_components'/DOMAIN
        integration=SimpleNamespace(file_path=root,has_translations=True,name='EOS Energiezentrale')
        flow=ConfigFlow();flow.hass=self.hass;flow.context={'language':'de'}
        await flow.async_step_device_add({'kind':'battery'})
        form=await flow.async_step_device_plugin({'plugin':'victron_modbus'})
        control=next(value for key,value in form['data_schema'].schema.items() if str(key)=='parameters')
        config=control.serialize()['selector']['object']
        prefix=f"component.{DOMAIN}.selector.{config['translation_key']}"
        phases=config['fields']['phases']['selector']['select']
        phase_prefix=f"component.{DOMAIN}.selector.{phases['translation_key']}"
        with patch('homeassistant.helpers.translation.async_get_integrations',
                   new=AsyncMock(return_value={DOMAIN:integration})):
            for language,phase_label,output_label,phase_option in (
                ('de','Phasenanzahl der Anlage','AC-PV am Wechselrichterausgang auslesen','Dreiphasig'),
                ('en','System phases','Read AC PV on inverter output','Three phases'),
                ('fr','System phases','Read AC PV on inverter output','Three phases')):
                with self.subTest(language=language):
                    translated=await async_get_translations(self.hass,language,'selector',{DOMAIN})
                    self.assertEqual(translated[f'{prefix}.fields.phases.name'],phase_label)
                    self.assertEqual(translated[f'{prefix}.fields.ac_pv_output_enabled.name'],output_label)
                    self.assertEqual(translated[f'{phase_prefix}.options.3'],phase_option)
        self.assertEqual(config['fields']['phases']['default'],'3')
        self.assertEqual(phases['options'],[{'value':'1','label':'Einphasig'},{'value':'3','label':'Dreiphasig'}])
        self.assertFalse(config['fields']['control_enabled']['default'])

    async def test_existing_victron_inner_editor_has_translated_labels_without_frontend_lookup(self):
        from threading import get_ident
        from custom_components.eos_energiezentrale.flow.translations import _translations
        _translations.cache_clear()
        row={'id':'gx','name':'GX','kind':'battery','plugin':'victron_modbus','grid_source':True,
             'capacity_wh':10000,'charge_w':5000,'discharge_w':5000,
             'parameters':{'host':'gx.local','phases':'1','dc_pv_enabled':False,'ac_pv_output_enabled':True}}
        self.hass.config_entries.async_update_entry(self.entry,options={'devices':json.dumps([row])})
        self.hass.config.language='de'
        main_thread=get_ident();read=Path.read_text;read_threads=[]
        def checked_read(path,*args,**kwargs):
            read_threads.append(get_ident())
            self.assertNotEqual(get_ident(),main_thread)
            return read(path,*args,**kwargs)
        with patch.object(Path,'read_text',checked_read):
            for language,label,output_label,option in (
                ('de','Phasenanzahl der Anlage','AC-PV am Wechselrichterausgang auslesen','Dreiphasig'),
                ('en','System phases','Read AC PV on inverter output','Three phases'),
                ('fr','System phases','Read AC PV on inverter output','Three phases'),
                ('de-DE','Phasenanzahl der Anlage','AC-PV am Wechselrichterausgang auslesen','Dreiphasig'),
                (None,'Phasenanzahl der Anlage','AC-PV am Wechselrichterausgang auslesen','Dreiphasig')):
                with self.subTest(language=language):
                    flow=OptionsFlow();flow.hass=self.hass;flow.handler=self.entry.entry_id
                    flow.context={'entry_id':self.entry.entry_id,**({'language':language} if language else {})}
                    await flow.async_step_device_edit({'device_id':'gx'})
                    form=await flow.async_step_device_plugin({'plugin':'victron_modbus'})
                    control=next(value for key,value in form['data_schema'].schema.items() if str(key)=='parameters')
                    # This is the actual wire payload used by the nested edit dialog;
                    # no translation callback or client resource lookup is involved.
                    fields=json.loads(json.dumps(control.serialize()))['selector']['object']['fields']
                    self.assertEqual(fields['phases']['label'],label)
                    self.assertEqual(fields['ac_pv_output_enabled']['label'],output_label)
                    phases=fields['phases']['selector']['select']
                    self.assertEqual(phases['options'][1],{'value':'3','label':option})
                    self.assertEqual(fields['host']['default'],'gx.local')
                    self.assertEqual(fields['phases']['default'],'1')
                    self.assertFalse(fields['dc_pv_enabled']['default'])
                    self.assertTrue(fields['ac_pv_output_enabled']['default'])
                    submitted={key:field['default'] for key,field in fields.items() if 'default' in field}
                    submitted['phases']='3'
                    self.assertEqual(control(submitted),submitted)
        self.assertTrue(read_threads)
        self.assertEqual(json.loads(self.entry.options['devices']),[row])

    async def test_new_installation_device_list_starts_empty_and_returns_added_device_by_name(self):
        flow=ConfigFlow();flow.hass=self.hass;flow.context={'language':'de'}
        empty=await flow.async_step_devices()
        self.assertEqual(set(empty['menu_options']),{'device_add','device_done'})
        await flow.async_step_device_add({'kind':'inverter'})
        await flow.async_step_device_plugin({'plugin':'generic'})
        result=await flow.async_step_device_parameters({'id':'roof','name':'Roof inverter','grid_source':False,
            'parameters':{'solar':'sensor.pv','inverter_ac':'sensor.ac'}})
        self.assertEqual(result['menu_options']['device_item_0'],'Roof inverter')
        edit=await getattr(flow,'async_step_device_item_0')()
        self.assertEqual(edit['step_id'],'device_plugin')
        fields={str(key):value for key,value in edit['data_schema'].schema.items()}
        self.assertIn('remove_device',fields)
        result=await flow.async_step_device_plugin({'plugin':'generic','remove_device':True})
        self.assertEqual(result['step_id'],'device_delete')
        self.assertEqual(result['description_placeholders']['device'],'Roof inverter')
        cancelled=await flow.async_step_device_delete({'confirm':False})
        self.assertEqual(cancelled['menu_options']['device_item_0'],'Roof inverter')
        await flow.async_step_device_item_0()
        await flow.async_step_device_plugin({'plugin':'generic','remove_device':True})
        removed=await flow.async_step_device_delete({'confirm':True})
        self.assertEqual(set(removed['menu_options']),{'device_add','device_done'})
        self.assertEqual(json.loads(flow.values['devices']),[])

    async def test_native_options_flow_dispatches_device_list_and_confirmed_removal(self):
        manager=self.hass.config_entries.options
        with patch('homeassistant.config_entries._async_get_flow_handler',new=AsyncMock(return_value=ConfigFlow)), \
                patch('socket.create_connection') as connect:
            result=await manager.async_init(self.entry.entry_id)
            flow_id=result['flow_id']
            result=await manager.async_configure(flow_id,{'next_step_id':'devices'})
            self.assertEqual(result['menu_options']['device_item_0'],'Primary')
            self.assertIn('Wallbox',result['menu_options']['device_item_1'])
            result=await manager.async_configure(flow_id,{'next_step_id':'device_item_0'})
            self.assertEqual(result['step_id'],'device_plugin')
            result=await manager.async_configure(flow_id,{'plugin':'fronius','remove_device':True})
            self.assertEqual(result['step_id'],'device_delete')
            result=await manager.async_configure(flow_id,{'confirm':True})
            self.assertEqual(result['type'],'create_entry')
            self.assertEqual(json.loads(self.entry.options['devices']),[])
            self.assertEqual(self.entry.options['wallbox_type'],self.entry.data['wallbox_type'])
            connect.assert_not_called()

    async def test_listed_wallbox_can_be_removed_without_removing_storage(self):
        flow=OptionsFlow();flow.hass=self.hass;flow.handler=self.entry.entry_id
        flow.context={'entry_id':self.entry.entry_id}
        menu=await flow.async_step_devices()
        self.assertIn('device_item_1',menu['menu_options'])
        edit=await flow.async_step_device_item_1()
        self.assertEqual(edit['step_id'],'vehicle_plugin')
        result=await flow.async_step_vehicle_plugin({'wallbox_type':'nrgkick','remove_device':True})
        self.assertEqual(result['step_id'],'device_delete')
        result=await flow.async_step_device_delete({'confirm':True})
        self.assertEqual(result['data']['wallbox_type'],'none')
        self.assertEqual(result['data']['battery_type'],self.entry.data['battery_type'])
        self.assertEqual(result['data']['devices'],'null')

    async def test_configuration_menus_send_visible_labels_without_frontend_translations(self):
        for language,device,add,continue_label in (
                ('de','Geräte','Gerät hinzufügen','Weiter'),('en','Devices','Add device','Continue')):
            flow=OptionsFlow();flow.hass=self.hass;flow.handler=self.entry.entry_id
            flow.context={'entry_id':self.entry.entry_id,'language':language}
            init=await flow.async_step_init()
            self.assertIsInstance(init['menu_options'],dict)
            self.assertEqual(init['menu_options']['devices'],device)
            menu=await flow.async_step_devices()
            self.assertEqual(menu['menu_options']['device_add'],add)
            self.assertEqual(set(menu['menu_options']),{'device_item_0','device_item_1','device_add'})
            self.assertEqual(menu['menu_options']['device_item_0'],'Primary')
            vehicles=await flow.async_step_vehicles()
            self.assertTrue(all(vehicles['menu_options'].values()))
            # Labels travel with the JSON response even if the browser still has
            # translations from an older integration version.
            payload=json.loads(json.dumps(menu['menu_options']))
            self.assertEqual(payload['device_add'],add)
            self.assertEqual(menu['data_schema']({'next_step_id':'device_add'}),{'next_step_id':'device_add'})
            setup=ConfigFlow();setup.hass=self.hass;setup.context={'language':language}
            after_save=await setup._save_devices([])
            self.assertEqual(after_save['menu_options']['device_done'],continue_label)
            self.assertTrue(all(after_save['menu_options'].values()))

    async def test_menu_labels_use_ha_language_and_english_fallback_without_event_loop_io(self):
        from threading import get_ident
        from custom_components.eos_energiezentrale.flow.menus import _translations
        _translations.cache_clear()
        main_thread=get_ident();read=Path.read_text;threads=[]
        def checked_read(path,*args,**kwargs):
            threads.append(get_ident())
            self.assertNotEqual(get_ident(),main_thread)
            return read(path,*args,**kwargs)
        flow=OptionsFlow();flow.hass=self.hass;flow.handler=self.entry.entry_id
        self.hass.config.language='de'
        flow.context={'entry_id':self.entry.entry_id}
        with patch.object(Path,'read_text',checked_read):
            result=await flow.async_step_init()
            self.assertEqual(result['menu_options']['devices'],'Geräte')
            flow.context['language']='fr'
            result=await flow.async_step_devices()
            self.assertEqual(result['menu_options']['device_add'],'Add device')
            flow.context['language']='de-DE'
            result=await flow.async_step_devices()
            self.assertEqual(result['menu_options']['device_add'],'Gerät hinzufügen')
        self.assertTrue(threads)

    async def test_device_manager_adds_edits_and_removes_plugins_independently(self):
        flow=OptionsFlow();flow.hass=self.hass;flow.handler=self.entry.entry_id;flow.context={'entry_id':self.entry.entry_id}
        with patch('socket.create_connection') as connect:
            menu=await flow.async_step_hardware()
            self.assertEqual(menu['step_id'],'devices')
            result=await flow.async_step_device_add({'kind':'inverter'})
            self.assertEqual(result['step_id'],'device_plugin')
            result=await flow.async_step_device_plugin({'plugin':'generic'})
            self.assertEqual(result['step_id'],'device_parameters')
            result=await flow.async_step_device_parameters({'id':'roof','name':'Roof','grid_source':False,
                'parameters':{'solar':'sensor.roof_pv','inverter_ac':'sensor.roof_ac'}})
            self.assertEqual(result['type'],'create_entry')
            values=result['data'];rows=json.loads(values['devices'])
            self.assertEqual([row['plugin'] for row in rows],['fronius','generic'])
            self.assertEqual(values['wallbox_parameters'],self.entry.data['wallbox_parameters'])
            self.hass.config_entries.async_update_entry(self.entry,options=values)
            legacy=await flow.async_step_hardware({'battery_type':'fronius'})
            self.assertEqual(legacy['reason'],'use_device_manager')
            self.assertEqual(self.entry.options['devices'],values['devices'])
            result=await flow.async_step_device_edit({'device_id':'roof'})
            self.assertEqual(result['step_id'],'device_plugin')
            result=await flow.async_step_device_plugin({'plugin':'fronius_modbus'})
            control=next(value for key,value in result['data_schema'].schema.items() if str(key)=='parameters')
            self.assertIn('host',control.config['fields'])
            self.assertNotIn('solar',control.config['fields'])
            result=await flow.async_step_device_parameters({'id':'roof','name':'Roof','grid_source':False,
                'parameters':{'host':'roof.local'}})
            values=result['data'];rows=json.loads(values['devices'])
            self.assertEqual(rows[1]['plugin'],'fronius_modbus')
            self.assertEqual(rows[1]['parameters']['host'],'roof.local')
            self.hass.config_entries.async_update_entry(self.entry,options=values)
            result=await flow.async_step_device_remove({'device_id':'roof'})
            self.assertEqual([row['id'] for row in json.loads(result['data']['devices'])],['primary'])
            self.assertEqual(result['data']['wallbox_parameters'],values['wallbox_parameters'])
            connect.assert_not_called()

    async def test_device_manager_rejects_duplicate_ids_without_replacing_an_existing_device(self):
        flow=OptionsFlow();flow.hass=self.hass;flow.handler=self.entry.entry_id;flow.context={'entry_id':self.entry.entry_id}
        await flow.async_step_device_add({'kind':'inverter'})
        await flow.async_step_device_plugin({'plugin':'generic'})
        result=await flow.async_step_device_parameters({'id':'primary','name':'Duplicate','grid_source':False,
            'parameters':{'solar':'sensor.pv','inverter_ac':'sensor.ac'}})
        self.assertEqual(result['errors'],{'base':'invalid_config'})
        self.assertNotIn('devices',self.entry.options)

    async def test_first_setup_can_add_multiple_devices_before_continuing(self):
        flow=ConfigFlow();flow.hass=self.hass;flow.context={'source':'user'}
        with patch('socket.create_connection') as connect:
            result=await flow.async_step_hardware()
            self.assertEqual(result['step_id'],'devices')
            await flow.async_step_device_add({'kind':'battery'})
            await flow.async_step_device_plugin({'plugin':'fronius_modbus'})
            result=await flow.async_step_device_parameters({'id':'main','name':'Main','grid_source':True,
                'capacity_wh':10000,'charge_w':5000,'discharge_w':5000,'parameters':{'host':'main.local'}})
            self.assertEqual(result['step_id'],'devices')
            await flow.async_step_device_add({'kind':'inverter'})
            await flow.async_step_device_plugin({'plugin':'generic'})
            await flow.async_step_device_parameters({'id':'roof','name':'Roof','grid_source':False,
                'parameters':{'solar':'sensor.pv','inverter_ac':'sensor.ac'}})
            result=await flow.async_step_device_done()
            self.assertEqual(result['step_id'],'limits')
            self.assertEqual(len(json.loads(flow.values['devices'])),2)
            config=Configuration(flow.values,Mock(),self.directory)
            self.assertEqual(len(config.battery.devices),2)
            connect.assert_not_called()

    async def test_device_manager_routes_each_wallbox_to_its_own_plugin(self):
        flow=OptionsFlow();flow.hass=self.hass;flow.handler=self.entry.entry_id;flow.context={'entry_id':self.entry.entry_id}
        result=await flow.async_step_device_add({'kind':'wallbox'})
        self.assertEqual(result['step_id'],'vehicle_plugin')
        result=await flow.async_step_device_edit({'device_id':'vehicle:vehicle1'})
        self.assertEqual(result['step_id'],'vehicle_plugin')

    async def test_wallbox_add_wizard_uses_selected_plugin_and_preserves_first_vehicle(self):
        flow=OptionsFlow();flow.hass=self.hass;flow.handler=self.entry.entry_id;flow.context={"entry_id":self.entry.entry_id}
        choice=await flow.async_step_vehicle_add()
        self.assertEqual(choice['step_id'],'vehicle_plugin')
        selected=await flow.async_step_vehicle_plugin({'wallbox_type':'generic'})
        self.assertEqual(selected['step_id'],'vehicle_parameters')
        from helpers.plugins import generic_wallbox
        params,_=generic_wallbox()
        result=await flow.async_step_vehicle_parameters({'id':'second','name':'Second EV','resource':'ev2','soc_entity':'sensor.ev2_soc',
            'soc_scale':'factor','range_entity':'sensor.ev2_range','capacity_wh':60000,'charging_efficiency':.9,'max_current_a':16,'wallbox_parameters':params})
        self.assertEqual(result['type'],'create_entry')
        stored=json.loads(result['data']['vehicles'])
        self.assertEqual(len(stored),2)
        self.assertEqual(stored[0]['wallbox_type'],'nrgkick')
        self.assertEqual(stored[1]['wallbox_type'],'generic')
        self.assertEqual(stored[1]['range_entity'],'sensor.ev2_range')
        # Without a submitted value the vehicle charges on up to three phases.
        self.assertEqual([row['max_phases'] for row in stored],[3,3])
        result=await flow.async_step_vehicle_parameters({'id':'third','name':'Single-phase EV','resource':'ev3','soc_entity':'sensor.ev3_soc',
            'soc_scale':'factor','capacity_wh':40000,'charging_efficiency':.9,'max_current_a':16,'max_phases':1,'wallbox_parameters':params})
        self.assertEqual(result['type'],'create_entry')
        self.assertEqual(json.loads(result['data']['vehicles'])[-1]['max_phases'],1)

    async def test_switched_socket_wallbox_can_be_added_in_the_options(self):
        # Regression: the plugin's entity mapping did not satisfy the wallbox contract, so the
        # form always failed with invalid_config.
        for optional in ({}, {'plugged':'','soc':''}, {'plugged':None,'soc':None},
                         {'plugged':'binary_sensor.plug','soc':'sensor.car_soc'}):
            flow=OptionsFlow();flow.hass=self.hass;flow.handler=self.entry.entry_id;flow.context={"entry_id":self.entry.entry_id}
            await flow.async_step_vehicle_add()
            selected=await flow.async_step_vehicle_plugin({'wallbox_type':'switched_socket'})
            self.assertEqual(selected['step_id'],'vehicle_parameters')
            result=await flow.async_step_vehicle_parameters({'id':'socket','name':'Socket EV','resource':'ev2','soc_entity':'',
                'soc_scale':'factor','capacity_wh':60000,'charging_efficiency':.9,'max_current_a':16,'max_phases':1,
                'wallbox_parameters':{'switch':'switch.socket','power':'sensor.socket_power','current':16,'phases':'1',**optional}})
            self.assertEqual(result['type'],'create_entry',optional)
            self.assertEqual(json.loads(result['data']['vehicles'])[-1]['wallbox_type'],'switched_socket')

    async def test_generic_helpers_use_only_the_matching_home_assistant_services(self):
        seen=[]
        async def record(call):seen.append((call.domain,call.service,dict(call.data)))
        for domain,service in (('input_number','set_value'),('input_boolean','turn_on'),('input_select','select_option')):
            self.hass.services.async_register(domain,service,record)
        adapter=HomeAssistantAdapter(self.hass)
        for entity,value in (('input_number.current',6.2),('input_boolean.charging',True),('input_select.mode','limits')):
            await self.hass.async_add_executor_job(adapter.set,entity,value)
        self.assertEqual([(domain,service) for domain,service,_ in seen],[('input_number','set_value'),('input_boolean','turn_on'),('input_select','select_option')])
        self.assertEqual(seen[0][2]['value'],6.2)
        with self.assertRaises(ValueError):await self.hass.async_add_executor_job(adapter.set,'script.unrestricted',True)

    async def test_driver_service_uses_native_registry_and_preserves_tenths(self):
        seen = []
        async def handle(call):
            seen.append(dict(call.data))
            self.hass.states.async_set("number.charger", call.data["value"])
        self.hass.services.async_register("number", "set_value", handle)
        adapter = HomeAssistantAdapter(self.hass)
        await self.hass.async_add_executor_job(adapter.set, "number.charger", 6.2)
        value = await self.hass.async_add_executor_job(adapter.state, "number.charger")
        self.assertEqual(seen, [{"entity_id": "number.charger", "value": 6.2}])
        self.assertEqual(value["state"], "6.2")
        self.assertIn("last_reported", value)

    async def test_driver_cannot_call_unrelated_services_or_nonfinite_current(self):
        adapter = HomeAssistantAdapter(self.hass)
        for entity, value in (("homeassistant.restart", True), ("sensor.read_only", 1),
                              ("number.current", float("nan")), ("number.current", True)):
            with self.subTest(entity=entity, value=value):
                with self.assertRaises(ValueError):
                    await self.hass.async_add_executor_job(adapter.set, entity, value)

    async def test_controller_failure_disarms_and_attempts_device_release(self):
        coordinator, app = self.controller()
        app.armed = app.owned = True
        app.tick.side_effect = OSError("connection lost")
        result = await self.poll(coordinator)
        self.assertFalse(result["armed"])
        self.assertIn("runtime", result["errors"])
        app.release.assert_called_once()

    async def test_failure_survives_read_only_polls_with_actionable_confirmation_context(self):
        from custom_components.eos_energiezentrale.energy.sdk import DeviceConfirmationError
        ha=Mock()
        config=Configuration(dict(DEFAULTS),ha,self.directory)
        app=Controller(ha,config)
        app.set_armed(True)
        app.control_step="battery_control"
        app.tick=Mock(side_effect=DeviceConfirmationError("number.battery_limit"))
        coordinator=EnergyCoordinator(self.hass,self.entry,app)
        self.entry.runtime_data=coordinator
        with self.assertLogs("custom_components.eos_energiezentrale.coordinator",level="ERROR"):
            await self.poll(coordinator)
        app.tick.side_effect=None
        result = await self.poll(coordinator)
        self.assertFalse(result["armed"])
        self.assertEqual(result["errors"]["runtime"],"DeviceConfirmationError")
        coordinator.async_set_updated_data(result)
        diagnostic=await async_get_config_entry_diagnostics(self.hass,self.entry)
        self.assertEqual(diagnostic["last_failure"]["entity"],"number.battery_limit")
        self.assertEqual(diagnostic["last_failure"]["step"],"battery_control")
        app.set_armed(True)
        self.assertNotIn("runtime",app.errors)

    async def test_pending_mode_values_keep_control_enabled_and_resume_on_next_poll(self):
        from custom_components.eos_energiezentrale.energy.sdk import DeviceNotReady
        coordinator,app=self.controller()
        app.armed=app.owned=True
        app.tick.side_effect=DeviceNotReady("number.pv_limit")
        result = await self.poll(coordinator)
        self.assertTrue(result["armed"])
        self.assertIn("device_pending",result["errors"])
        app.remember_control.assert_not_called()
        app.release.assert_not_called()
        app.tick.side_effect=None
        result = await self.poll(coordinator)
        self.assertTrue(result["armed"])
        self.assertNotIn("device_pending",result["errors"])

    async def test_control_and_meter_poll_never_overlap_in_worker(self):
        coordinator, app = self.controller()
        entered = asyncio.Event()
        release = asyncio.Event()
        async def delayed(job, *args):
            if job == coordinator._tick:
                entered.set()
                await release.wait()
                return {"live": {}}
            return job(*args)
        with patch.object(self.hass, "async_add_executor_job", side_effect=delayed):
            polling = asyncio.create_task(coordinator._async_update_data())
            await entered.wait()
            changing = asyncio.create_task(coordinator.async_change(enabled=True))
            await asyncio.sleep(0)
            app.set_armed.assert_not_called()
            release.set()
            await asyncio.gather(polling, changing)
        app.set_armed.assert_called_once_with(True)

    async def test_invalid_daily_setting_does_not_persist_or_arm(self):
        coordinator, app = self.controller()
        for values in ({"target_soc": 101}, {"fast": "true"}, {"eos_url": "http://other"}):
            with self.subTest(values=values), self.assertRaises(ValueError):
                await coordinator.async_change(settings=values)
        app.config.update.assert_not_called()
        app.set_armed.assert_not_called()

    async def test_unload_releases_devices_before_removing_platforms(self):
        coordinator, app = self.controller()
        events = []
        app.set_armed.side_effect = lambda enabled, **kwargs: events.append(("control", enabled))
        async def unload(*_):
            events.append(("unload", True))
            return True
        with (patch.object(self.hass.config_entries, "async_unload_platforms", side_effect=unload),
              patch("custom_components.eos_energiezentrale.async_remove_panel")):
            self.assertTrue(await async_unload_entry(self.hass, self.entry))
        self.assertEqual(events, [("control", False), ("unload", True)])
        with self.assertRaises(ValueError):
            await coordinator.async_change(enabled=True)

    async def test_unconfirmed_release_keeps_entities_available_for_retry(self):
        coordinator, app = self.controller()
        app.set_armed.side_effect = OSError("device unavailable")
        with patch.object(self.hass.config_entries, "async_unload_platforms", new_callable=AsyncMock) as unload:
            self.assertFalse(await async_unload_entry(self.hass, self.entry))
            unload.assert_not_called()
        self.assertFalse(coordinator.closing)
        app.set_armed.side_effect = None
        await coordinator.async_change(enabled=False)

    async def test_native_sensor_converts_power_and_estimated_soc_consistently(self):
        coordinator, _ = self.controller()
        coordinator.async_set_updated_data({"live": {"car": 6443.378, "car_soc": 32.5,
                                                     "soc_source": "estimate"}})
        power = EnergySensor(coordinator, "car")
        self.assertEqual(power.native_unit_of_measurement, "kW")
        self.assertAlmostEqual(power.native_value, 6.443378)
        soc = EnergySensor(coordinator, "car_soc_factor")
        self.assertEqual(soc.native_value, .325)
        self.assertEqual(soc.extra_state_attributes, {"source": "estimate"})
        self.assertIsNone(EnergySensor(coordinator, "solar").native_value)

    async def test_mode_and_status_sensors_publish_text_through_ha_state_machine(self):
        coordinator, _ = self.controller()
        readings = {"battery_mode": "NON_EXPORT", "car_mode": "IDLE", "car_status": "connected"}
        coordinator.async_set_updated_data({"live": readings})
        for key, value in readings.items():
            with self.subTest(key=key):
                entity = EnergySensor(coordinator, key)
                entity.hass = self.hass
                entity.entity_id = "sensor.regression_" + key
                entity.platform_data = SimpleNamespace(platform_name=DOMAIN, domain="sensor",
                                                       default_language_platform_translations={})
                self.hass.states.async_set(entity.entity_id, entity.state)
                self.assertEqual(self.hass.states.get(entity.entity_id).state, value)

    async def test_language_failures_are_not_mislabeled_as_invalid_settings(self):
        self.controller()
        for failure,code in ((ValueError("broken JSON"),'language_invalid'),(FileNotFoundError("missing file"),'language_unavailable')):
            with self.subTest(code=code),patch('custom_components.eos_energiezentrale.panel.frontend.load_language',side_effect=failure):
                connection=await self.invoke({'action':'language','language':'de'})
                self.assertEqual(connection.send_error.call_args.args[1],code)
                self.assertNotIn('missing file',connection.send_error.call_args.args[2])

    async def test_rejected_settings_return_reason_and_field_names_only(self):
        from custom_components.eos_energiezentrale.energy.sdk.failures import BackendError
        coordinator,_=self.controller()
        coordinator.async_change=AsyncMock(side_effect=BackendError('private value 96',reason='battery_bounds',
            fields=('battery_min_soc','battery_max_soc','not_allowed')))
        connection=await self.invoke({'action':'settings','values':{'battery_min_soc':96}})
        args,kwargs=connection.send_error.call_args
        self.assertEqual(args[1],'invalid_settings')
        self.assertEqual(kwargs['translation_key'],'invalid_settings')
        self.assertEqual(kwargs['translation_placeholders'],{'reason':'battery_bounds','fields':'battery_max_soc,battery_min_soc'})
        self.assertNotIn('96',json.dumps([args,kwargs],default=str))
        coordinator.async_change=AsyncMock(side_effect=ValueError('plain private failure'))
        connection=await self.invoke({'action':'settings','values':{}})
        self.assertNotIn('translation_placeholders',connection.send_error.call_args.kwargs)

    async def test_unexpected_ui_backend_failure_returns_an_error_instead_of_timing_out(self):
        coordinator,_=self.controller()
        coordinator.async_history=AsyncMock(side_effect=RuntimeError('private backend detail'))
        connection=await self.invoke({'action':'history'})
        self.assertEqual(connection.send_error.call_args.args[1],'internal_error')
        self.assertNotIn('private backend detail',connection.send_error.call_args.args[2])

    async def test_frontend_registration_uses_one_asset_version_for_panel_and_iframe(self):
        from custom_components.eos_energiezentrale.panel.frontend import async_register_frontend
        self.hass.http=Mock(async_register_static_paths=AsyncMock())
        with patch('custom_components.eos_energiezentrale.panel.frontend.asset_version',return_value='newbuild'),patch('custom_components.eos_energiezentrale.panel.frontend.panel_custom.async_register_panel',new_callable=AsyncMock) as register,patch('custom_components.eos_energiezentrale.panel.frontend.websocket_api.async_register_command'),patch('custom_components.eos_energiezentrale.panel.frontend.frontend.add_extra_js_url') as add_icons:
            await async_register_frontend(self.hass)
        self.assertTrue(register.call_args.kwargs['module_url'].endswith('panel.js?v=newbuild'))
        self.assertEqual(register.call_args.kwargs['config']['asset_version'],'newbuild')
        self.assertEqual(register.call_args.kwargs['sidebar_icon'],'eos-energy:logo')
        add_icons.assert_called_once_with(self.hass,'/eos-energiezentrale-static/icons.js?v=newbuild')

    async def test_frontend_registration_warns_once_about_a_missing_vue_bundle(self):
        from custom_components.eos_energiezentrale.panel.frontend import async_register_frontend
        self.hass.http=Mock(async_register_static_paths=AsyncMock())
        base='custom_components.eos_energiezentrale.panel.frontend'
        with patch(base+'.asset_version',return_value='build'),patch(base+'.panel_custom.async_register_panel',new_callable=AsyncMock),patch(base+'.websocket_api.async_register_command'),patch(base+'.frontend.add_extra_js_url'),patch(base+'.vue_bundle_present',return_value=False):
            with self.assertLogs('custom_components.eos_energiezentrale.panel.frontend','WARNING') as logs:
                await async_register_frontend(self.hass)
                await async_register_frontend(self.hass)
                # Keep assertLogs satisfied when the repeated call is correctly silent.
                logging.getLogger('custom_components.eos_energiezentrale.panel.frontend').warning('marker')
        self.assertEqual([line for line in logs.output if 'vue/eos-vue.js' in line],['WARNING:custom_components.eos_energiezentrale.panel.frontend:Panel asset vue/eos-vue.js is missing; build the frontend with npm run build'])
        with patch(base+'.asset_version',return_value='build'),patch(base+'.panel_custom.async_register_panel',new_callable=AsyncMock),patch(base+'.frontend.add_extra_js_url'),patch(base+'.vue_bundle_present',return_value=True):
            with self.assertLogs('custom_components.eos_energiezentrale.panel.frontend','INFO') as logs:
                await async_register_frontend(self.hass)
        self.assertIn('available again',logs.output[0])

    async def test_language_request_loads_translations_without_blocking_event_loop(self):
        self.controller()
        from custom_components.eos_energiezentrale.energy.views.localization import load_language
        def checked_load(*args, **kwargs):
            with self.assertRaises(RuntimeError):
                asyncio.get_running_loop()
            return load_language(*args, **kwargs)
        with patch("custom_components.eos_energiezentrale.panel.frontend.load_language", side_effect=checked_load):
            connection = await self.invoke({"action": "language", "language": "de"})
        connection.send_error.assert_not_called()
        self.assertEqual(connection.send_result.call_args.args[1]["locale"], "de-DE")

    async def test_websocket_waits_for_delayed_language_response(self):
        from threading import Event
        from custom_components.eos_energiezentrale.energy.views.localization import load_language

        self.controller()
        started, finish = Event(), Event()

        def delayed_load(*args, **kwargs):
            started.set()
            if not finish.wait(5):
                raise TimeoutError("test did not release language request")
            return load_language(*args, **kwargs)

        with patch("custom_components.eos_energiezentrale.panel.frontend.load_language", side_effect=delayed_load):
            request = asyncio.create_task(self.invoke({"action": "language", "language": "de"}))
            try:
                self.assertTrue(await asyncio.to_thread(started.wait, 2))
                self.assertFalse(request.done())
            finally:
                finish.set()
            connection = await request
        connection.send_error.assert_not_called()
        self.assertEqual(connection.send_result.call_args.args[1]["locale"], "de-DE")

    async def test_first_setup_starts_without_control_permission(self):
        # Real config, SQLite cache and drivers, while external APIs remain offline.
        self.entry._async_set_state(self.hass, ConfigEntryState.SETUP_IN_PROGRESS, None)
        with (patch("custom_components.eos_energiezentrale.energy.adapters.eos_api.request", side_effect=OSError("offline")),
              patch.object(self.hass.config_entries, "async_forward_entry_setups", new_callable=AsyncMock),
              patch("custom_components.eos_energiezentrale.async_register_frontend", new_callable=AsyncMock)):
            self.assertTrue(await async_setup_entry(self.hass, self.entry))
            coordinator = self.entry.runtime_data
            await asyncio.gather(*coordinator.eos_sync.poll_tasks.values())
            coordinator.async_set_updated_data(await coordinator._async_update_data())
        coordinator = self.entry.runtime_data
        self.assertFalse(coordinator.app.armed)
        self.assertFalse(coordinator.app.owned)
        self.assertIn("eos", coordinator.data["errors"])
        with patch.object(self.hass.config_entries, "async_unload_platforms", new_callable=AsyncMock, return_value=True), patch("custom_components.eos_energiezentrale.async_remove_panel"):
            self.assertTrue(await async_unload_entry(self.hass, self.entry))
        # Dispose scheduled callbacks in this direct lifecycle harness.
        await self.entry._async_process_on_unload(self.hass)

    async def test_new_installation_has_no_optional_consumers_and_accepts_empty_sources(self):
        from custom_components.eos_energiezentrale.config_flow import schema_for
        flow=ConfigFlow()
        self.assertEqual(flow.values["wallbox_type"],"none")
        self.assertEqual(flow.values['vehicle_resource'],'')
        self.assertEqual(flow.values["heat_entity"],"")
        validate_options(flow.values)
        config=Configuration(flow.values,Mock(),self.directory)
        self.assertEqual(config.wallbox.ids,{})
        fields=schema_for("sensors",flow.values)
        submitted={key:flow.values[key] for key in GROUPS["sensors"]
                   if key not in {"heat_entity","car_soc_entity","heat_load_entity"}}
        fields(submitted)

    async def test_setup_connection_accepts_omitted_vehicle_resource_without_a_vehicle(self):
        from custom_components.eos_energiezentrale.config_flow import schema_for, vol
        flow=ConfigFlow();flow.hass=self.hass;flow.context={'source':'user'}
        schema=schema_for('connection',flow.values)
        marker=next(key for key in schema.schema if str(key)=='vehicle_resource')
        self.assertIsInstance(marker,vol.Optional)
        submitted={key:flow.values[key] for key in GROUPS['connection'] if key!='vehicle_resource'}
        submitted=schema(submitted)
        self.assertNotIn('vehicle_resource',submitted)
        with patch('custom_components.eos_energiezentrale.config_flow.request',return_value={}):
            result=await flow._step('connection',submitted)
        self.assertEqual(result['step_id'],'sensors')
        self.assertEqual(flow.values['vehicle_resource'],'')

    async def test_no_vehicle_options_can_clear_unused_resource_explicitly_or_by_omission(self):
        from custom_components.eos_energiezentrale.config_flow import vol
        self.hass.config_entries.async_update_entry(self.entry,options={'wallbox_type':'none'})
        for submitted in ({'vehicle_resource':''},{'battery_resource':'battery1'}):
            flow=OptionsFlow();flow.hass=self.hass;flow.handler=self.entry.entry_id
            flow.context={'entry_id':self.entry.entry_id}
            form=await flow.async_step_connection()
            marker=next(key for key in form['data_schema'].schema if str(key)=='vehicle_resource')
            self.assertIsInstance(marker,vol.Optional)
            with patch('custom_components.eos_energiezentrale.config_flow.request',return_value={}):
                result=await flow.async_step_connection(submitted)
            self.assertEqual(result['type'],'create_entry')
            self.assertEqual(result['data']['vehicle_resource'],'')

    async def test_no_vehicle_coordinator_never_schedules_vehicle_or_goal_sync(self):
        options={**DEFAULTS,'wallbox_type':'none','vehicle_resource':''}
        config=Configuration(options,Mock(),self.directory)
        app=Controller(Mock(),config);app.armed=True
        app.goal_sync_ready=True
        # Stale in-memory profile data must not override the absent-vehicle setting.
        app.vehicle_profile=(11000,690,(1.,),True)
        coordinator=EnergyCoordinator(self.hass,self.entry,app)
        coordinator.eos_sync.schedule_goals();coordinator.eos_sync.schedule_vehicles()
        self.assertFalse(coordinator.eos_sync.goal_tasks)
        self.assertFalse(coordinator.eos_sync.vehicle_tasks)

    async def test_config_wizard_preserves_selected_hardware_and_limits(self):
        flow = ConfigFlow()
        flow.hass = self.hass
        flow.context = {"source": "user"}
        with (patch("custom_components.eos_energiezentrale.config_flow.request", return_value={}),
              patch.object(flow, "_async_current_entries", return_value=[])):
            result = await flow.async_step_user({k: DEFAULTS[k] for k in GROUPS["connection"]})
        self.assertEqual(result["step_id"], "sensors")
        for group in ("sensors", "hardware", "limits", "history"):
            values = {k: DEFAULTS[k] for k in GROUPS[group]}
            if group == "limits":
                values["phase_wait_s"] = 90
            result = await getattr(flow, "async_step_" + group)(values)
        self.assertEqual(result["data"]["phase_wait_s"], 90)
        self.assertEqual(result["data"]["car_soc_scale"], "factor")

    def fleet_connection_flow(self):
        from helpers.controller import definitions
        rows=definitions()
        self.hass.config_entries.async_update_entry(self.entry,options={'vehicles':json.dumps(rows)})
        flow=OptionsFlow();flow.hass=self.hass;flow.handler=self.entry.entry_id
        flow.context={'entry_id':self.entry.entry_id}
        return flow,rows

    async def test_eos_connection_lists_each_configured_vehicle_and_saves_resources_in_the_device_list(self):
        from threading import get_ident
        flow,rows=self.fleet_connection_flow()
        result=await flow.async_step_connection()
        fields={str(key):(key,value) for key,value in result['data_schema'].schema.items()}
        self.assertNotIn('vehicle_resource',fields)
        marker,control=fields['vehicle_resources']
        self.assertEqual(marker.default(),{'first':'ev1','second':'ev2'})
        self.assertEqual(set(control.config['fields']),{'first','second'})
        self.assertIn('Auto first',control.config['fields']['first']['label'])
        self.assertEqual(control.config['fields']['second']['default'],'ev2')
        threads=[]
        def config_request(*args, **kwargs):
            threads.append(get_ident())
            return {}
        with patch('custom_components.eos_energiezentrale.config_flow.request',side_effect=config_request) as request:
            result=await flow.async_step_connection({'eos_url':DEFAULTS['eos_url'],'language':'de',
                'battery_resource':'battery1','vehicle_resources':{'first':'ev2','second':'ev1'}})
        self.assertEqual(result['type'],'create_entry')
        expected=[{**row,'resource':{'first':'ev2','second':'ev1'}[row['id']]} for row in rows]
        self.assertEqual(json.loads(result['data']['vehicles']),expected)
        self.assertNotIn('vehicle_resources',result['data'])
        request.assert_called_once_with(DEFAULTS['eos_url']+'/v1/config', timeout=10.0)
        self.assertNotEqual(threads[0],get_ident())
        self.hass.config_entries.async_update_entry(self.entry,options=result['data'])
        self.assertEqual(flow._vehicle_rows(),expected)

    async def test_eos_connection_rejects_invalid_partial_and_conflicting_vehicle_assignments_atomically(self):
        flow,rows=self.fleet_connection_flow()
        for resources in ({'first':'ev3'},{'first':'ev3','second':'ev4','ghost':'ev5'},None,[],
                          {'first':'ev1','second':'ev1'},{'first':'battery1','second':'ev2'},
                          {'first':'','second':'ev2'},{'first':'invalid/resource','second':'ev2'},
                          {'first':42,'second':'ev2'}):
            with self.subTest(resources=resources),patch('custom_components.eos_energiezentrale.config_flow.request') as request:
                result=await flow.async_step_connection({'vehicle_resources':resources})
                self.assertEqual(result['errors'],{'base':'invalid_config'})
                self.assertEqual(flow._vehicle_rows(),rows)
                request.assert_not_called()

    async def test_fleet_connection_ignores_unused_legacy_resource_and_preserves_connection_failures(self):
        flow,rows=self.fleet_connection_flow()
        with patch('custom_components.eos_energiezentrale.config_flow.request',return_value={}):
            result=await flow.async_step_connection({'battery_resource':'ev1',
                'vehicle_resources':{'first':'ev3','second':'ev4'}})
        self.assertEqual(result['type'],'create_entry')
        with patch('custom_components.eos_energiezentrale.config_flow.request',side_effect=OSError('offline')):
            result=await flow.async_step_connection({'vehicle_resources':{'first':'ev3','second':'ev4'}})
        self.assertEqual(result['errors'],{'base':'cannot_connect'})
        self.assertEqual(flow._vehicle_rows(),rows)
        fields={str(key):key for key in result['data_schema'].schema}
        self.assertEqual(fields['vehicle_resources'].default(),{'first':'ev3','second':'ev4'})

    async def test_legacy_eos_connection_retains_single_resource_and_cannot_create_phantom_vehicles(self):
        flow=OptionsFlow();flow.hass=self.hass;flow.handler=self.entry.entry_id
        flow.context={'entry_id':self.entry.entry_id}
        result=await flow.async_step_connection()
        self.assertIn('vehicle_resource',{str(key) for key in result['data_schema'].schema})
        with patch('custom_components.eos_energiezentrale.config_flow.request',return_value={}):
            result=await flow.async_step_connection({'vehicle_resource':'legacy_ev'})
        self.assertEqual(result['data']['vehicle_resource'],'legacy_ev')
        self.assertEqual(result['data']['vehicles'],'[]')
        with patch('custom_components.eos_energiezentrale.config_flow.request') as request:
            result=await flow.async_step_connection({'vehicle_resources':{'ghost':'ev2'}})
        self.assertEqual(result['errors'],{'base':'invalid_config'})
        request.assert_not_called()

    async def test_invalid_urls_driver_parameters_and_ranges_are_rejected(self):
        for change in ({"eos_url": "http://user:secret@eos:8503"}, {"phase_wait_s": 0},
                       {"battery_min_soc": 100}, {"battery_parameters": '{"mode":"sensor.invalid"}'},
                       {"wallbox_type": "unknown"}, {"battery_resource": "ev1"}):
            with self.subTest(change=change):
                self.assertEqual(await check(self.hass, {**DEFAULTS, **change}), {"base": "invalid_config"})
        with patch("custom_components.eos_energiezentrale.config_flow.request", side_effect=OSError("offline")):
            self.assertEqual(await check(self.hass, DEFAULTS, True), {"base": "cannot_connect"})

    async def test_websocket_rejects_non_admin_before_accessing_controller(self):
        connection = Mock(user=SimpleNamespace(is_admin=False))
        for action in ('control', 'client_event', 'eos_setup'):
            with self.assertRaises(Unauthorized):
                websocket_request(self.hass, connection, {"id": 1, "action": action, "values": {"enabled": True}})

    async def invoke(self, msg):
        answered = asyncio.Event()
        connection = Mock(user=SimpleNamespace(is_admin=True))
        connection.send_result.side_effect = lambda *_: answered.set()
        connection.send_error.side_effect = lambda *_, **__: answered.set()
        websocket_request(self.hass, connection, {"id": 1, **msg})
        await asyncio.wait_for(answered.wait(), timeout=5)
        return connection

    async def test_websocket_control_rejects_ambiguous_payload(self):
        coordinator, app = self.controller()
        for values in ({"enabled": 1}, {"enabled": True, "entity": "switch.other"}):
            connection = await self.invoke({"action": "control", "values": values})
            connection.send_error.assert_called_once()
        app.set_armed.assert_not_called()

    async def test_setup_requires_released_control_and_only_runs_in_executor(self):
        app = Controller(Mock(), Configuration(dict(DEFAULTS), Mock(), self.directory))
        coordinator = EnergyCoordinator(self.hass, self.entry, app)
        self.entry.runtime_data = coordinator
        coordinator.commissioning.setup = Mock()
        coordinator.commissioning.setup.load.return_value = {'draft': {}}
        app.armed = True
        connection = await self.invoke({'action': 'eos_setup', 'values': {'operation': 'load'}})
        connection.send_error.assert_called_once()
        coordinator.commissioning.setup.load.assert_not_called()
        app.armed = False
        connection = await self.invoke({'action': 'eos_setup', 'values': {'operation': 'load'}})
        connection.send_result.assert_called_once_with(1, {'draft': {}})
        hardware, location = coordinator.commissioning.setup.load.call_args.args
        self.assertEqual(hardware[0]['resource'], DEFAULTS['battery_resource'])
        self.assertEqual(location['latitude'], self.hass.config.latitude)
        for values in ({'operation': []}, {'operation': 'apply', 'token': 'x', 'confirm': False}):
            connection = await self.invoke({'action': 'eos_setup', 'values': values})
            connection.send_error.assert_called_once()
        coordinator.commissioning.setup.apply.assert_not_called()

    async def test_setup_offers_a_fixed_current_charger_only_off_or_full_power(self):
        def vehicle_row(**options):
            values = {**DEFAULTS, 'wallbox_type': 'switched_socket', 'vehicle_resource': 'ev1', **options,
                      'wallbox_parameters': json.dumps({'switch': 'switch.socket', 'power': 'sensor.socket_power',
                                                        'current': 16, 'phases': '3'})}
            app = Controller(Mock(), Configuration(values, Mock(), self.directory))
            coordinator = EnergyCoordinator(self.hass, self.entry, app)
            return next(row for row in coordinator.commissioning.hardware() if row['kind'] == 'electric_vehicles')
        row = vehicle_row(max_current_a=32, max_phases=3)
        # The charger's own power, not the vehicle's limit, and no partial power.
        self.assertEqual((row['charge_w'], row['charge_rates']), (16 * 3 * 230, [0., 1.]))
        self.assertEqual(vehicle_row(max_current_a=32, max_phases=1)['charge_w'], 16 * 230)
        values = {**DEFAULTS, 'wallbox_type': 'nrgkick', 'vehicle_resource': 'ev1'}
        app = Controller(Mock(), Configuration(values, Mock(), self.directory))
        rows = EnergyCoordinator(self.hass, self.entry, app).commissioning.hardware()
        self.assertFalse(any('charge_rates' in row for row in rows))

    async def test_websocket_control_switches_single_areas_and_rejects_unknown_ones(self):
        coordinator, app = self.controller()
        for values in ({}, {"battery": 1}, {"battery": True, "heat": True}, {"enabled": True, "battery": True}):
            connection = await self.invoke({"action": "control", "values": values})
            connection.send_error.assert_called_once()
        app.set_control.assert_not_called()
        connection = await self.invoke({"action": "control", "values": {"vehicle": False}})
        connection.send_result.assert_called_once()
        app.set_control.assert_called_once_with(vehicle=False)

    async def test_backend_source_warning_is_logged_without_a_frontend_request(self):
        app = Controller(Mock(), Configuration(dict(DEFAULTS), Mock(), self.directory))
        app.tick = Mock()
        app.source_configuration = {'unavailable':['solar'], 'sources':{
            'solar':{'reason':'stale','max_age_s':45,'source':{'name':'private-sensor'}}}}
        coordinator = EnergyCoordinator(self.hass, self.entry, app)
        with self.assertNoLogs('custom_components.eos_energiezentrale.coordinator',level='WARNING'):
            result = await self.hass.async_add_executor_job(coordinator._tick)
        self.assertFalse(result['notices'])
        from datetime import timedelta
        app.pv_availability.missing_since -= timedelta(minutes=5)
        with self.assertLogs('custom_components.eos_energiezentrale.coordinator',level='WARNING') as logs:
            result = await self.hass.async_add_executor_job(coordinator._tick)
        self.assertEqual(result['notices'][0]['code'],'sources_unavailable')
        self.assertIn('stale', '\n'.join(logs.output))
        self.assertNotIn('private-sensor', '\n'.join(logs.output))

    async def test_plan_fetch_failure_is_logged_immediately_with_safe_http_context(self):
        from urllib.error import HTTPError
        app = Controller(Mock(), Configuration(dict(DEFAULTS), Mock(), self.directory))
        app.config.eos = Mock()
        # A permanent HTTP error is not a short EOS outage: no grace period.
        app.config.eos.plan.side_effect = HTTPError('http://private-host',404,'test-secret',{},None)
        coordinator = EnergyCoordinator(self.hass, self.entry, app)
        with self.assertLogs('custom_components.eos_energiezentrale.coordinator',level='WARNING') as logs:
            await coordinator.eos_sync.poll('plan')
        self.assertEqual(coordinator.data['notices'][0]['code'],'eos')
        self.assertIn('404', logs.output[0])
        self.assertIn('HTTPError', logs.output[0])
        self.assertNotIn('private-host','\n'.join(logs.output))
        self.assertNotIn('test-secret','\n'.join(logs.output))

    async def test_diagnostics_contain_the_chargers_own_decision_without_addresses(self):
        app = Controller(Mock(), Configuration(dict(DEFAULTS), Mock(), self.directory))
        app.config.wallbox = SimpleNamespace(charger_status={'car':{'code':3,'name':'WaitCar'},
            'reason':{'code':3,'name':'ChargingBecauseForceStateOn'}})
        coordinator = EnergyCoordinator(self.hass, self.entry, app)
        self.entry.runtime_data = coordinator
        diagnostic = await async_get_config_entry_diagnostics(self.hass, self.entry)
        self.assertEqual(diagnostic['wallbox_status'], [{'vehicle':1,'car':{'code':3,'name':'WaitCar'},
            'reason':{'code':3,'name':'ChargingBecauseForceStateOn'}}])
        app.config.wallbox = SimpleNamespace()
        self.assertEqual((await async_get_config_entry_diagnostics(self.hass, self.entry))['wallbox_status'], [])
    async def test_accounting_holds_back_a_short_eos_timeout_but_shows_other_errors_at_once(self):
        from custom_components.eos_energiezentrale.energy.sdk.issues import EOS_ISSUE_GRACE_S
        app = Controller(Mock(), Configuration(dict(DEFAULTS), Mock(), self.directory))
        coordinator = EnergyCoordinator(self.hass, self.entry, app)
        ledger = SimpleNamespace(settings={}, refresh_eos=Mock(), last_eos_attempt=None, eos_battery=None,
            eos_error='unavailable', eos_failure_details={'exception':'TimeoutError'},
            last_pv_attempt=None, pv_tariff=None, pv_error='unavailable',
            pv_failure_details={'exception':'HTTPError','http_status':404})
        coordinator.accounting.current = ledger
        async def refresh():
            await coordinator.accounting.refresh(ledger, ledger, {}, coordinator.accounting.revision)
            return {item['code'] for item in coordinator.issue_log.diagnostics()['active']}
        self.assertEqual(await refresh(), {'pv_error'})
        coordinator.accounting.grace.since['eos_error'] -= timedelta(seconds=EOS_ISSUE_GRACE_S)
        self.assertEqual(await refresh(), {'pv_error','eos_error'})
        ledger.eos_error = ledger.pv_error = None
        self.assertEqual(await refresh(), set())

    async def test_eos_status_is_polled_and_busy_window_is_visible_without_eos_warning(self):
        from datetime import timedelta
        from helpers.common import NOW
        app = Controller(Mock(), Configuration(dict(DEFAULTS), Mock(), self.directory))
        app.config.eos=Mock()
        app.config.eos.health.return_value={'status':'alive','energy-management':{
            'stage':'OPTIMIZATION','start_datetime':NOW.isoformat(),'last_run_datetime':None}}
        app.config.eos.plan.side_effect=TimeoutError()
        coordinator=EnergyCoordinator(self.hass,self.entry,app)
        for seconds in (0,299,301):
            now=NOW+timedelta(seconds=seconds)
            with patch('custom_components.eos_energiezentrale.coordinator.datetime') as clock,                     patch('custom_components.eos_energiezentrale.bridge.eos_sync.datetime', clock):
                clock.now.return_value=now
                await coordinator.eos_sync.poll('plan')
            self.assertEqual(coordinator.data['eos_run']['state'],'calculating')
            self.assertEqual(coordinator.data['eos_run']['elapsed_s'],seconds)
            self.assertEqual('eos' in coordinator.data['errors'],seconds>=300)
            self.assertEqual(any(row['code']=='eos' for row in coordinator.data['notices']),seconds>=300)
        self.assertEqual(app.config.eos.health.call_count,3)

    async def test_invalid_settings_log_backend_reason_and_do_not_modify_bounds(self):
        app = Controller(Mock(), Configuration(dict(DEFAULTS), Mock(), self.directory))
        self.entry.runtime_data = coordinator = EnergyCoordinator(self.hass, self.entry, app)
        coordinator.async_set_updated_data(app.snapshot(datetime.now(timezone.utc)))
        with self.assertLogs('custom_components.eos_energiezentrale.coordinator',level='WARNING') as logs:
            result = await self.invoke({'action':'settings','values':{'battery_min_soc':90,'battery_max_soc':80}})
        result.send_error.assert_called_once()
        self.assertEqual(len(logs.output),1,logs.output)
        self.assertIn('battery_bounds',logs.output[0])
        self.assertEqual(app.config.daily['battery_min_soc'],20)
        issue = next(item for item in coordinator.issue_log.diagnostics()['active'] if item['scope'] == 'api/settings')
        self.assertEqual(issue['details']['fields'],['battery_max_soc','battery_min_soc'])

    async def test_invalid_goal_list_logs_safe_reason_and_preserves_settings(self):
        app = Controller(Mock(), Configuration(dict(DEFAULTS), Mock(), self.directory))
        self.entry.runtime_data = coordinator = EnergyCoordinator(self.hass, self.entry, app)
        coordinator.async_set_updated_data(app.snapshot(datetime.now(timezone.utc)))
        with self.assertLogs('custom_components.eos_energiezentrale.coordinator',level='WARNING') as logs:
            result = await self.invoke({'action':'settings','values':{'charge_plans':[
                {'id':'invalid-goal','schedule':'once','departure':'not-a-date','target_soc':80}]}})
        result.send_error.assert_called_once()
        self.assertIn('invalid_charge_plan',logs.output[0])
        self.assertNotIn('not-a-date',' '.join(logs.output))
        self.assertIsNone(app.config.daily['charge_plans'])
        issue = next(item for item in coordinator.issue_log.diagnostics()['active'] if item['scope'] == 'api/settings')
        self.assertEqual(issue['details']['fields'],['charge_plans'])

    async def test_cached_browser_reports_are_discarded_without_logs_even_during_restart(self):
        coordinator,_ = self.controller()
        with self.assertNoLogs('custom_components.eos_energiezentrale',level='INFO'):
            for active in (True,False):
                result = await self.invoke({'action':'client_event','values':{'events':[
                    {'code':'connection_lost','action':'snapshot','active':active,'message':'test-secret'}]}})
                result.send_result.assert_called_once()
            self.entry.runtime_data = None
            result = await self.invoke({'action':'client_event','values':{'events':[]}})
            result.send_result.assert_called_once()
        self.assertEqual(coordinator.issue_log.diagnostics()['history'],[])

    async def test_browser_startup_requests_do_not_log_integration_not_ready(self):
        self.entry.runtime_data = None
        with self.assertNoLogs('custom_components.eos_energiezentrale',level='INFO'):
            result = await self.invoke({'action':'snapshot'})
        result.send_error.assert_called_once()

    async def test_native_configuration_logs_plugin_parameter_failure_and_recovery(self):
        values = {**DEFAULTS,'battery_type':'fronius_modbus','battery_parameters':json.dumps({'host':'inverter.test','port':'test-secret'})}
        with self.assertLogs('custom_components.eos_energiezentrale.flow.config_logging',level='WARNING') as logs:
            self.assertEqual(await check(self.hass,values),{'base':'invalid_config'})
        self.assertIn('fronius_modbus',logs.output[0])
        self.assertIn('port',logs.output[0])
        self.assertNotIn('test-secret','\n'.join(logs.output))
        with self.assertLogs('custom_components.eos_energiezentrale.flow.config_logging',level='INFO') as logs:
            self.assertEqual(await check(self.hass,{**values,'battery_parameters':json.dumps({'host':'inverter.test'})}),{})
        self.assertIn('resolved',logs.output[-1])

    async def test_failed_first_refresh_closes_plugin_listeners(self):
        from homeassistant.exceptions import ConfigEntryNotReady
        self.entry._async_set_state(self.hass, ConfigEntryState.SETUP_IN_PROGRESS, None)
        closed=[]
        with (patch.object(EnergyCoordinator,'async_config_entry_first_refresh',side_effect=ConfigEntryNotReady('offline')),
              patch.object(Controller,'close_resources',autospec=True,side_effect=lambda app:closed.append(app)),
              patch.object(self.hass.config_entries, "async_unload_platforms", new_callable=AsyncMock, return_value=True)):
            with self.assertRaises(ConfigEntryNotReady):
                await async_setup_entry(self.hass,self.entry)
        self.assertEqual(len(closed),1)

    async def test_entry_setup_logs_invalid_plugin_before_a_coordinator_exists(self):
        from homeassistant.exceptions import ConfigEntryError
        self.hass.config_entries.async_update_entry(self.entry,data={**DEFAULTS,'battery_type':'fronius_modbus',
            'battery_parameters':json.dumps({'host':'inverter.test','port':'test-secret'})})
        with self.assertLogs('custom_components.eos_energiezentrale.flow.config_logging',level='WARNING') as logs:
            with self.assertRaises(ConfigEntryError):
                await async_setup_entry(self.hass,self.entry)
        self.assertIn('entry_setup',logs.output[0])
        self.assertIn('fronius_modbus',logs.output[0])
        self.assertIn('port',logs.output[0])
        self.assertNotIn('test-secret','\n'.join(logs.output))
        self.assertIsNone(getattr(self.entry,'runtime_data',None))

    async def test_departure_local_api_input_is_normalized_by_backend(self):
        app = Controller(Mock(), Configuration(dict(DEFAULTS), Mock(), self.directory))
        app.config.eos = Mock()
        self.entry.runtime_data = coordinator = EnergyCoordinator(self.hass, self.entry, app)
        result = await self.invoke({'action':'settings','values':{
            'schedule':'once','departure_local':'2026-11-14T07:30','target_soc':75}})
        result.send_result.assert_called_once()
        self.assertEqual(coordinator.data['settings']['departure'],'2026-11-14T07:30:00+01:00')
        self.assertNotIn('departure_local',app.config.daily)

    async def test_weather_forecast_request_is_read_only_and_rejects_source_overrides(self):
        coordinator,app=self.controller()
        with patch.object(coordinator.weather_forecast,'async_read',return_value={'status':'empty','rows':[]}) as read:
            connection=await self.invoke({'action':'weather_forecast'})
            connection.send_result.assert_called_once()
            sent=connection.send_result.call_args.args[1]
            # Without weather rows the PV strip still comes from the snapshot forecast; no weather is invented.
            self.assertEqual((sent['status'],sent['rows'],sent['days']),('empty',[],[]))
            self.assertTrue(sent['hours'] and all(item['condition'] is None for item in sent['hours']))
            read.assert_awaited_once_with(app.config.options)
            connection=await self.invoke({'action':'weather_forecast','values':{'entity_id':'weather.other'}})
            connection.send_error.assert_called_once()
        app.set_armed.assert_not_called()

    async def test_slow_weather_service_never_holds_the_device_control_lock(self):
        coordinator,app=self.controller()
        started,finish=asyncio.Event(),asyncio.Event()
        async def slow(_options):
            started.set();await finish.wait();return {'rows':[],'status':'empty'}
        with patch.object(coordinator.weather_forecast,'async_read',side_effect=slow):
            pending=asyncio.create_task(coordinator.async_weather_forecast({}))
            try:
                await asyncio.wait_for(started.wait(),2)
                await asyncio.wait_for(coordinator.async_change(enabled=True),2)
                app.set_armed.assert_called_once_with(True)
            finally:
                finish.set();await pending
        coordinator.closing=True
        with self.assertRaises(ValueError): await coordinator.async_weather_forecast({})

    async def test_websocket_history_keeps_local_data_on_influx_failure(self):
        coordinator, app = self.controller()
        app.history.read.return_value = [{"time": "2026-11-08T12:00:00+00:00", "solar": 1000}]
        with patch("custom_components.eos_energiezentrale.bridge.history.influx_series", side_effect=OSError("offline")):
            connection = await self.invoke({"action": "history"})
        payload = connection.send_result.call_args.args[1]
        self.assertTrue(payload["influx_error"])
        self.assertEqual(payload["local"][0]["solar"], 1000)

    async def test_diagnostics_exclude_credentials_and_private_readings(self):
        coordinator, app = self.controller()
        app.config.options.update(influx_password="test-secret", eos_url="http://private-host:8503")
        coordinator.async_set_updated_data({"live": {"car_soc": 32}, "errors": {"eos": "OSError"}})
        diagnostics = json.dumps(await async_get_config_entry_diagnostics(self.hass, self.entry))
        for private in ("test-secret", "private-host", "car_soc"):
            self.assertNotIn(private, diagnostics)

    async def test_device_diagnostics_keep_read_context_without_names_settings_or_measurements(self):
        coordinator,app=self.controller()
        coordinator.async_set_updated_data({'battery_group':{'capacity_wh':32000,'devices':[
            {'name':'Private home','id':'private-id','capacity_wh':32000,'soc':61,'solar':4321,
             'plugin':{'identifier':'victron_modbus'},'available':False,'read_error':'ModbusError',
             'read_diagnostics':{'phases':3,'dc_pv_enabled':True,'ac_pv_output_enabled':False,
                 'host':'private-host','serial':'private-serial','failure':{
                     'type':'ModbusError','stage':'dc_pv','unit':100,'address':850,'count':1,
                     'exception_code':2,'message':'private-error'}}}]}})
        diagnostic=await async_get_config_entry_diagnostics(self.hass,self.entry)
        self.assertEqual(diagnostic['devices'],[{'device':1,'plugin':'victron_modbus',
            'available':False,'read_error':'ModbusError','configuration':{
                'phases':3,'dc_pv_enabled':True,'ac_pv_output_enabled':False},
            'failure':{'type':'ModbusError','stage':'dc_pv','unit':100,'address':850,'count':1,'exception_code':2}}])
        payload=json.dumps(diagnostic)
        for private in ('Private home','private-id','private-host','private-serial','private-error','32000','4321','"soc"'):
            self.assertNotIn(private,payload)

    async def test_native_controls_preserve_independent_pv_target_and_restart_safety(self):
        app = Controller(Mock(), Configuration(dict(DEFAULTS), Mock(), self.directory))
        coordinator = EnergyCoordinator(self.hass, self.entry, app)
        coordinator.async_set_updated_data(app.snapshot(datetime.now(timezone.utc)))
        await EnergyNumber(coordinator, "target_soc").async_set_native_value(70)
        await EnergyNumber(coordinator, "pv_target_soc").async_set_native_value(85)
        await EnergySwitch(coordinator, "pv").async_turn_on()
        await EnergySwitch(coordinator, "fast").async_turn_on()
        self.assertEqual(EnergyNumber(coordinator, "target_soc").native_value, 70)
        self.assertEqual(EnergyNumber(coordinator, "pv_target_soc").native_value, 85)
        restored = Configuration(dict(DEFAULTS), Mock(), self.directory)
        self.assertTrue(restored.daily["pv"])
        self.assertFalse(restored.daily["fast"])
        self.assertFalse(app.armed)

    async def test_battery_assisted_pv_start_controls_persist_and_can_be_disabled(self):
        app = Controller(Mock(), Configuration(dict(DEFAULTS), Mock(), self.directory))
        coordinator = EnergyCoordinator(self.hass, self.entry, app)
        coordinator.async_set_updated_data(app.snapshot(datetime.now(timezone.utc)))
        switch = EnergySwitch(coordinator, 'battery_pv_start')
        self.assertFalse(switch.is_on)
        await EnergyNumber(coordinator, 'battery_pv_min_soc').async_set_native_value(45)
        await EnergyNumber(coordinator, 'battery_pv_wait_s').async_set_native_value(90)
        await EnergyNumber(coordinator, 'battery_pv_surplus_w').async_set_native_value(250)
        await switch.async_turn_on()
        self.assertTrue(switch.is_on)
        restored = Configuration(dict(DEFAULTS), Mock(), self.directory)
        self.assertTrue(restored.daily['battery_pv_start'])
        self.assertEqual(restored.daily['battery_pv_min_soc'],45)
        self.assertEqual(restored.daily['battery_pv_wait_s'],90)
        self.assertEqual(restored.daily['battery_pv_surplus_w'],250)
        await switch.async_turn_off()
        self.assertFalse(switch.is_on)
        self.assertFalse(Configuration(dict(DEFAULTS), Mock(), self.directory).daily['battery_pv_start'])

    async def test_native_schedule_requires_valid_departure_and_keeps_previous_plan_on_error(self):
        app = Controller(Mock(), Configuration(dict(DEFAULTS), Mock(), self.directory))
        coordinator = EnergyCoordinator(self.hass, self.entry, app)
        coordinator.async_set_updated_data(app.snapshot(datetime.now(timezone.utc)))
        schedule = ScheduleSelect(coordinator, "schedule")
        with self.assertRaises(ValueError):
            await schedule.async_select_option("once")
        self.assertEqual(schedule.current_option, "off")
        departure = EnergyText(coordinator, "departure")
        await departure.async_set_value("2026-11-10T09:45:00+01:00")
        await schedule.async_select_option("once")
        with self.assertRaises(ValueError):
            await departure.async_set_value("not-a-date")
        self.assertEqual(departure.native_value, "2026-11-10T09:45:00+01:00")
        self.assertEqual(schedule.current_option, "once")

    async def test_goal_list_replaces_legacy_schedule_fields_without_silent_ignored_edits(self):
        app = Controller(Mock(), Configuration(dict(DEFAULTS), Mock(), self.directory))
        coordinator = EnergyCoordinator(self.hass, self.entry, app)
        coordinator.async_set_updated_data(app.snapshot(datetime.now(timezone.utc)))
        await coordinator.async_change(settings={'charge_plans':[{'id':'work','schedule':'weekly',
            'weekdays':[0,1,2,3,4],'departure_time':'07:30','target_soc':75}]})
        schedule=ScheduleSelect(coordinator,'schedule')
        departure=EnergyText(coordinator,'departure')
        self.assertFalse(schedule.available)
        self.assertFalse(departure.available)
        for change in (schedule.async_select_option('off'),departure.async_set_value('2027-01-01T07:30:00Z')):
            with self.assertRaises(ValueError):
                await change
        self.assertEqual(app.config.daily['charge_plans'][0]['target_soc'],75)
        restored=Configuration(dict(DEFAULTS),Mock(),self.directory)
        self.assertEqual(restored.daily['charge_plans'],app.config.daily['charge_plans'])

    async def test_pending_release_visible_immediately_after_failed_native_switch_off(self):
        ha = Mock()
        app = Controller(ha, Configuration(dict(DEFAULTS), ha, self.directory))
        app.armed = app.owned = True
        ha.states.side_effect = OSError("offline")
        coordinator = EnergyCoordinator(self.hass, self.entry, app)
        coordinator.async_set_updated_data(app.snapshot(datetime.now(timezone.utc)))
        switch = EnergySwitch(coordinator, "control")
        from homeassistant.exceptions import HomeAssistantError
        with self.assertRaises(HomeAssistantError):
            await switch.async_turn_off()
        self.assertFalse(switch.is_on)
        self.assertTrue(EnergyBinarySensor(coordinator, "release_pending").is_on)
        self.assertTrue(EnergyBinarySensor(coordinator, "problem").is_on)

    async def test_vehicle_manager_adds_second_charger_without_losing_existing_vehicle(self):
        from helpers.controller import definitions
        flow=OptionsFlow()
        flow.hass=self.hass
        flow.handler=self.entry.entry_id
        flow.context={"entry_id":self.entry.entry_id}
        row=definitions()[1]
        fields={key:value for key,value in row.items() if key!="wallbox_parameters"}
        fields.pop("wallbox_type",None)
        fields.update(capacity_wh=77000,charging_efficiency=.9,max_current_a=16,soc_scale="factor")
        fields.update({"wallbox_"+key:value for key,value in row["wallbox_parameters"].items()})
        result=await flow.async_step_vehicle_add(fields)
        self.assertEqual(result["type"],"create_entry")
        stored=json.loads(result["data"]["vehicles"])
        self.assertEqual(len(stored),2)
        self.assertEqual(stored[0]["resource"],"ev1")
        self.assertEqual(stored[1]["id"],"second")
        self.assertEqual(result["data"]["battery_type"],DEFAULTS["battery_type"])

    async def test_vehicle_manager_adds_a_vehicle_without_own_wallbox(self):
        flow=OptionsFlow()
        flow.hass=self.hass
        flow.handler=self.entry.entry_id
        flow.context={"entry_id":self.entry.entry_id}
        choice=await flow.async_step_vehicle_add()
        options=choice["data_schema"].schema["wallbox_type"].config["options"]
        self.assertIn({"value":"none","label":"No own wallbox (vehicle only)"},options)
        form=await flow.async_step_vehicle_plugin({"wallbox_type":"none"})
        self.assertNotIn("resource",{str(key) for key in form["data_schema"].schema})
        self.assertIn("connected_entity",{str(key) for key in form["data_schema"].schema})
        result=await flow.async_step_vehicle_parameters({"id":"zoe","name":"Zoe","soc_entity":"sensor.soc_zoe",
            "connected_entity":"binary_sensor.zoe_plug","soc_scale":"percent","capacity_wh":52000,
            "charging_efficiency":.9,"max_current_a":16,"max_phases":3})
        self.assertEqual(result["type"],"create_entry")
        stored=json.loads(result["data"]["vehicles"])
        self.assertEqual([row["id"] for row in stored],["vehicle1","zoe"])
        self.assertEqual((stored[1]["wallbox_type"],stored[1]["connected_entity"]),("none","binary_sensor.zoe_plug"))
        # The vehicle that remains without the only wallbox could not charge anywhere.
        self.hass.config_entries.async_update_entry(self.entry,options=result["data"])
        removed=await flow.async_step_vehicle_remove({"vehicle_id":"vehicle1"})
        self.assertEqual((removed["type"],removed["reason"]),("abort","wallbox_required"))

    async def test_the_vehicle_at_a_wallbox_is_chosen_through_the_settings_request(self):
        from custom_components.eos_energiezentrale.energy.control.fleet import create_controller
        for fleet in (False, True):
            with self.subTest(fleet=fleet):
                options = {**DEFAULTS, "vehicles": json.dumps([{"id":"car", "resource":"ev1"}]) if fleet else "[]"}
                app = create_controller(Mock(), options, self.directory)
                app.config.eos = Mock()
                coordinator = EnergyCoordinator(self.hass, self.entry, app)
                point = {"vehicle_id":"car"} if fleet else {}
                await coordinator.async_change(settings={"assigned_vehicle":"guest", **point})
                self.assertEqual(coordinator.data["assignment"]["vehicle"] if not fleet else
                                 app.assignments.vehicle("car"), "guest")
                self.assertEqual(app.config.options["car_soc_entity"], "")
                with self.assertRaises(ValueError):
                    await coordinator.async_change(settings={"assigned_vehicle":"guest", "target_soc":70, **point})
                with self.assertRaises(ValueError):
                    await coordinator.async_change(settings={"assigned_vehicle":"other", **point})
                await coordinator.async_change(settings={"assigned_vehicle":"auto", **point})
                self.assertNotEqual(app.assignments.vehicle("car" if fleet else "vehicle"), "guest")

    async def test_removing_last_vehicle_does_not_restore_legacy_charger(self):
        flow=OptionsFlow()
        flow.hass=self.hass
        flow.handler=self.entry.entry_id
        flow.context={"entry_id":self.entry.entry_id}
        result=await flow.async_step_vehicle_remove({"vehicle_id":"vehicle1"})
        self.assertEqual(json.loads(result["data"]["vehicles"]),[])
        self.assertEqual(result["data"]["wallbox_type"],"none")
        self.assertEqual(result['data']['vehicle_resource'],'')

    async def test_eos_price_poll_runs_in_executor_independently_of_optimization_and_recovers(self):
        from threading import get_ident
        from custom_components.eos_energiezentrale.energy.sdk.states import reading
        from custom_components.eos_energiezentrale.energy.measurements.sources import resolve_sources
        options = {**DEFAULTS, 'price_entity': ''}
        app = Controller(Mock(), Configuration(options, Mock(), self.directory))
        app.config.eos = Mock()
        event_thread = get_ident()
        def prices(now):
            assert get_ident() != event_thread
            return [{'time': now.isoformat(), 'end': (now + timedelta(minutes=15)).isoformat(), 'price_ct': 31.25}]
        app.config.eos.electricity_prices.side_effect = TimeoutError()
        coordinator = EnergyCoordinator(self.hass, self.entry, app)
        await coordinator.eos_sync.poll('prices')
        assert 'eos_price' in app.errors
        assert app.eos_prices.current(datetime.now(timezone.utc)).value is None
        app.config.eos.electricity_prices.side_effect = prices
        await coordinator.eos_sync.poll('prices')
        now = datetime.now(timezone.utc)
        opts, states, report = resolve_sources(options, {}, (), now, eos_prices=app.eos_prices)
        assert reading(states, opts['price_entity'], now, 'price', 3600) == 31.25
        assert 'eos_price' not in app.errors and 'price' not in report['unavailable']
        app.config.eos.plan.assert_not_called()
        app.config.eos.solution.assert_not_called()
        # An in-flight response from before a wizard change cannot restore old prices.
        app.config.eos_configured_at = now + timedelta(hours=1)
        app.eos_prices.clear()
        await coordinator.eos_sync.poll('prices')
        assert app.eos_prices.current(now).value is None

    async def test_background_forecast_poll_uses_warning_grace_and_clears_on_recovery(self):
        from datetime import timedelta
        app = Controller(Mock(), Configuration(dict(DEFAULTS), Mock(), self.directory))
        app.config.eos = Mock()
        app.config.eos.solution.side_effect = TimeoutError()
        coordinator = EnergyCoordinator(self.hass, self.entry, app)
        await coordinator.eos_sync.poll('solution')
        failed = app.forecast_failure_since
        self.assertIsNotNone(failed)
        self.assertNotIn('forecast',app.snapshot(failed+timedelta(seconds=299))['errors'])
        self.assertIn('forecast',app.snapshot(failed+timedelta(seconds=300))['errors'])
        app.config.eos.solution.side_effect = None
        app.config.eos.solution.return_value = {}
        await coordinator.eos_sync.poll('solution')
        self.assertNotIn('forecast',app.snapshot(datetime.now(timezone.utc))['errors'])

    async def test_the_background_poll_keeps_the_forecast_while_eos_calculates(self):
        app = Controller(Mock(), Configuration(dict(DEFAULTS), Mock(), self.directory))
        app.config.eos = Mock()
        app.config.eos.solution.side_effect = TimeoutError()
        coordinator = EnergyCoordinator(self.hass, self.entry, app)
        sync, now = coordinator.eos_sync, datetime.now(timezone.utc)
        app.forecast = [{'time': now.isoformat()}]
        health = {'status': 'alive', 'energy-management': {'stage': 'OPTIMIZATION', 'start_datetime': now.isoformat()}}
        app.apply_eos_health(health, now)
        sync.poll_started = {'plan': float('inf'), 'prices': float('inf')}
        sync.schedule_polling()
        self.assertNotIn('solution', sync.poll_tasks)
        # Asked just before the calculation began: the answer fails, the finished forecast stays.
        await sync.poll('solution')
        self.assertTrue(app.forecast)
        app.config.eos.solution.reset_mock(side_effect=True)
        sync.poll_started['solution'] = monotonic()
        app.apply_eos_health({**health, 'energy-management': {'stage': 'IDLE'}}, datetime.now(timezone.utc))
        sync.schedule_polling()
        await self.hass.async_block_till_done(wait_background_tasks=True)
        app.config.eos.solution.assert_called_once()

    async def test_individual_vehicle_sensors_use_distinct_values_and_stable_identity(self):
        from custom_components.eos_energiezentrale.sensor import VehicleSensor
        coordinator,_=self.controller()
        coordinator.async_set_updated_data({"vehicles":[
            {"id":"one","live":{"car":1000,"car_soc":40}},
            {"id":"two","live":{"car":2000,"car_soc":60}}]})
        one=VehicleSensor(coordinator,"one","Auto 1","car")
        two=VehicleSensor(coordinator,"two","Auto 2","car")
        self.assertEqual((one.native_value,two.native_value),(1,2))
        self.assertNotEqual(one.unique_id,two.unique_id)
        renamed=VehicleSensor(coordinator,"one","Neuer Name","car")
        self.assertEqual(one.unique_id,renamed.unique_id)
        self.assertEqual(VehicleSensor(coordinator,"two","Auto 2","car_soc_factor").native_value,.6)

    async def test_options_edit_keeps_other_hardware_and_sensor_settings(self):
        flow = OptionsFlow()
        flow.hass = self.hass
        flow.handler = self.entry.entry_id
        flow.context = {"entry_id": self.entry.entry_id}
        result = await flow.async_step_limits({"phase_wait_s": 90})
        self.assertEqual(result["data"]["phase_wait_s"], 90)
        self.assertEqual(result["data"]["grid_entity"], DEFAULTS["grid_entity"])
        result = await flow.async_step_limits({"battery_min_soc": 101})
        self.assertEqual(result["type"], "form")
        self.assertEqual(result["errors"], {"base": "invalid_config"})


    async def test_identical_meter_reports_refresh_freshness_without_faking_missing_reports(self):
        from datetime import timedelta
        from custom_components.eos_energiezentrale.energy.sdk.states import reading
        now = datetime.now(timezone.utc)
        earlier = now - timedelta(minutes=10)
        attrs = {"unit_of_measurement": "W"}
        self.hass.states.async_set("sensor.idle_heat", "0", attrs, timestamp=earlier.timestamp())
        adapter = HomeAssistantAdapter(self.hass)
        # Other HA consumers may already have serialized the original state.
        self.hass.states.get("sensor.idle_heat").as_dict()
        self.hass.states.async_set("sensor.idle_heat", "0", attrs, timestamp=now.timestamp())
        rows = await self.hass.async_add_executor_job(adapter.states)
        single = await self.hass.async_add_executor_job(adapter.state, "sensor.idle_heat")
        self.assertEqual(reading(rows, "sensor.idle_heat", now, "power", 120), 0)
        self.assertEqual(single["last_reported"], now.isoformat())
        self.assertEqual(single["last_updated"], earlier.isoformat())
        # Polling the registry must never manufacture fresh data for an offline meter.
        later = now + timedelta(minutes=3)
        rows = await self.hass.async_add_executor_job(adapter.states)
        self.assertIsNone(reading(rows, "sensor.idle_heat", later, "power", 120))

    async def test_read_only_flow_shows_470w_battery_supply_with_idle_car_and_heat(self):
        from datetime import timedelta
        from custom_components.eos_energiezentrale.energy.plugins.fronius import Fronius
        from custom_components.eos_energiezentrale.energy.plugins.nrgkick import NRGkick
        now = datetime.now(timezone.utc)
        earlier = now - timedelta(minutes=10)
        battery, box = Fronius.defaults, NRGkick.defaults
        samples = {
            DEFAULTS["pv_entity"]: (0, "W"), DEFAULTS["house_entity"]: (470, "W"),
            DEFAULTS["grid_entity"]: (0, "W"), DEFAULTS["heat_entity"]: (0, "W"),
            DEFAULTS["price_entity"]: (.44, "EUR/kWh"), DEFAULTS["car_soc_entity"]: (.33, None),
            battery["soc"]: (55.4, "%"), battery["charge_power"]: (0, "W"),
            battery["discharge_power"]: (470, "W"), box["power"]: (0, "W"),
            box["status"]: ("connected", None), box["enable"]: ("off", None),
            box["phases"]: (3, None), box["current"]: (6, "A"),
        }
        def report(stamp):
            for entity, (value, unit) in samples.items():
                attrs = {"unit_of_measurement": unit} if unit else {}
                if entity == box["current"]:
                    attrs.update(step=.1, max=16)
                self.hass.states.async_set(entity, str(value), attrs, timestamp=stamp.timestamp())
        report(earlier)
        adapter = HomeAssistantAdapter(self.hass)
        await self.hass.async_add_executor_job(adapter.states)
        report(now)
        def collect():
            config = Configuration(dict(DEFAULTS), adapter, self.directory)
            config.eos = Mock()
            config.eos.plan.return_value = {}
            config.eos.solution.return_value = {}
            app = Controller(adapter, config)
            app.tick(now, 0)
            return app.snapshot(now)
        result = await self.hass.async_add_executor_job(collect)
        self.assertFalse(result["armed"])
        live = result["live"]
        self.assertEqual((live["battery_charge"], live["battery_discharge"], live["battery"]), (0, 470, -470))
        self.assertEqual((live["car"], live["heat"], live["house"]), (0, 0, 470))


    async def test_native_battery_limits_send_immediately_even_in_read_only_mode(self):
        ha = Mock()
        config = Configuration(dict(DEFAULTS),ha,self.directory)
        config.eos = Mock()
        app = Controller(ha,config)
        coordinator = EnergyCoordinator(self.hass,self.entry,app)
        coordinator.async_set_updated_data(app.snapshot(datetime.now(timezone.utc)))
        await EnergyNumber(coordinator,"battery_min_soc").async_set_native_value(30)
        await self.settle()
        config.eos.set_battery_limits.assert_called_once_with("battery1",30,100)
        await EnergyNumber(coordinator,"battery_max_soc").async_set_native_value(90)
        await self.settle()
        config.eos.set_battery_limits.assert_called_with("battery1",30,90)
        self.assertFalse(app.armed)
        self.assertTrue(EnergyBinarySensor(coordinator,"battery_limits_confirmed").is_on)
        self.assertEqual(EnergyNumber(coordinator,"battery_min_soc").native_value,30)

    async def test_failed_eos_sync_keeps_local_bounds_and_exposes_pending_state(self):
        ha = Mock()
        config = Configuration(dict(DEFAULTS),ha,self.directory)
        config.eos = Mock()
        config.eos.set_battery_limits.side_effect = OSError("EOS offline")
        app = Controller(ha,config)
        coordinator = EnergyCoordinator(self.hass,self.entry,app)
        coordinator.async_set_updated_data(app.snapshot(datetime.now(timezone.utc)))
        await coordinator.async_change(settings={"battery_min_soc":30,"battery_max_soc":90})
        await self.settle()
        self.assertEqual(coordinator.data["settings"]["battery_min_soc"],30)
        self.assertFalse(EnergyBinarySensor(coordinator,"battery_limits_confirmed").is_on)
        self.assertTrue(EnergyBinarySensor(coordinator,"problem").is_on)
        self.assertTrue(Configuration(dict(DEFAULTS),ha,self.directory).battery_limits_managed)

    async def test_vehicle_form_preserves_unchanged_battery_confirmation_and_retry_interval(self):
        from datetime import timedelta
        from time import monotonic
        from custom_components.eos_energiezentrale.energy.control.fleet import create_controller
        for fleet in (False, True):
            with self.subTest(fleet=fleet):
                options = {**DEFAULTS, "vehicles": json.dumps([{"id":"car", "resource":"ev1"}]) if fleet else "[]"}
                app = create_controller(Mock(), options, self.directory)
                app.config.update({**app.config.daily, "battery_min_soc":30}, manage_battery_limits=True)
                app.config.eos = Mock()
                now = datetime.now(timezone.utc)
                app.battery_limits_confirmed = app.battery_limits_request()
                app.battery_limits_confirmed_at = now
                app.armed, app.restore_pending, app.goal_sync_ready = True, False, True
                coordinator = EnergyCoordinator(self.hass, self.entry, app)
                coordinator.eos_sync.battery_last = monotonic()
                coordinator.eos_sync.battery_last_revision = coordinator.eos_sync.battery_revision
                departure = now + timedelta(hours=3)
                values = {**app.config.daily, "target_soc":75, "schedule":"once", "departure":departure.isoformat(),
                          **({"vehicle_id":"car"} if fleet else {})}
                await coordinator.async_change(settings=values)
                self.assertTrue(coordinator.data["battery_limits"]["confirmed"])
                self.assertEqual(app.battery_limits_confirmed_at, now)
                self.assertEqual(coordinator.eos_sync.battery_revision, 0)
                self.assertIsNone(coordinator.eos_sync.battery_task)
                app.config.eos.set_battery_limits.assert_not_called()
                self.assertEqual(coordinator.data["vehicle_planning"], "goal_pending")
                await asyncio.gather(*coordinator.eos_sync.goal_tasks.values())
                app.config.eos.set_vehicle_goal.assert_called_once_with("ev1",75,departure)

    async def test_first_save_of_default_battery_bounds_still_enables_sync(self):
        app = Controller(Mock(), Configuration(dict(DEFAULTS), Mock(), self.directory))
        app.config.eos = Mock()
        coordinator = EnergyCoordinator(self.hass, self.entry, app)
        self.assertFalse(app.battery_sync_managed())
        await coordinator.async_change(settings={"battery_min_soc":app.config.daily["battery_min_soc"]})
        await self.settle()
        self.assertTrue(app.battery_sync_managed())
        app.config.eos.set_battery_limits.assert_called_once_with("battery1", *app.battery_limits_request())

    async def test_first_panel_save_of_other_site_settings_hands_the_limits_over(self):
        app = Controller(Mock(), Configuration(dict(DEFAULTS), Mock(), self.directory))
        app.config.eos = Mock()
        coordinator = EnergyCoordinator(self.hass, self.entry, app)
        # The panel sends only the edited fields; the limits shown with them are confirmed as well.
        await coordinator.async_change(settings={"regulation_interval_s": 30})
        await self.settle()
        self.assertTrue(app.battery_sync_managed())
        app.config.eos.set_battery_limits.assert_called_once_with("battery1", *app.battery_limits_request())

    async def test_other_settings_from_entities_or_without_storage_keep_the_limits_unmanaged(self):
        for source, battery_count in (("entity:user", None), ("panel", 0)):
            with self.subTest(source=source):
                app = Controller(Mock(), Configuration(dict(DEFAULTS), Mock(), self.directory))
                app.config.eos = Mock()
                app.config.battery_limits_managed = False
                if battery_count is not None:
                    app.config.battery = Mock(driver=Mock(site_summary={'battery_count': battery_count}))
                coordinator = EnergyCoordinator(self.hass, self.entry, app)
                await coordinator.async_change(settings={"reserve_w": 200}, source=source)
                await self.settle()
                self.assertFalse(app.battery_sync_managed())
                app.config.eos.set_battery_limits.assert_not_called()

    async def test_a_site_without_storage_never_sends_battery_limits(self):
        app = Controller(Mock(), Configuration(dict(DEFAULTS), Mock(), self.directory))
        app.config.eos = Mock()
        # Saved by an earlier release; EOS holds no battery for this site.
        app.config.battery_limits_managed = True
        app.config.battery = Mock(driver=Mock(site_summary={'battery_count': 0}))
        coordinator = EnergyCoordinator(self.hass, self.entry, app)
        coordinator.eos_sync.schedule_battery()
        self.assertIsNone(coordinator.eos_sync.battery_task)

    async def test_eos_sync_failure_log_excludes_exception_details_and_repeated_retries(self):
        app = Controller(Mock(), Configuration(dict(DEFAULTS), Mock(), self.directory))
        coordinator = EnergyCoordinator(self.hass, self.entry, app)
        coordinator.async_set_updated_data(app.snapshot(datetime.now(timezone.utc)))
        with self.assertLogs("custom_components.eos_energiezentrale.coordinator", level="WARNING") as logs:
            for _ in range(2):
                sync_failure(app, "vehicle_limits", OSError("http://private-host/test-secret"))
                coordinator.async_set_updated_data(app.snapshot(datetime.now(timezone.utc)))
        self.assertEqual(len(logs.output), 1, logs.output)
        self.assertIn("vehicle_limits", logs.output[0])
        self.assertIn("OSError", logs.output[0])
        self.assertNotIn("private-host", logs.output[0])
        self.assertNotIn("test-secret", logs.output[0])

    async def test_vehicle_edit_keeps_pending_battery_sync_result_valid(self):
        from threading import Event
        started, finish = Event(), Event()
        app = Controller(Mock(), Configuration(dict(DEFAULTS), Mock(), self.directory))
        app.config.eos = Mock()
        def sync(*_args):
            started.set()
            if not finish.wait(5):
                raise TimeoutError("test did not release EOS battery limits")
        app.config.eos.set_battery_limits.side_effect = sync
        coordinator = EnergyCoordinator(self.hass, self.entry, app)
        try:
            await coordinator.async_change(settings={"battery_min_soc":30})
            task = coordinator.eos_sync.battery_task
            self.assertTrue(await asyncio.to_thread(started.wait, 2))
            await asyncio.wait_for(coordinator.async_change(settings={**app.config.daily, "target_soc":75}), timeout=2)
            self.assertEqual(coordinator.eos_sync.battery_revision, 1)
        finally:
            finish.set()
        await asyncio.wait_for(task, timeout=3)
        self.assertTrue(coordinator.data["battery_limits"]["confirmed"])
        app.config.eos.set_battery_limits.assert_called_once_with("battery1",30,100)

    async def test_slow_battery_sync_does_not_block_changes_and_newest_limits_win(self):
        from threading import Event
        started, finish = Event(), Event()
        ha = Mock()
        config = Configuration(dict(DEFAULTS), ha, self.directory)
        config.eos = Mock()
        calls = []

        def sync(_resource, minimum, maximum):
            calls.append((minimum, maximum))
            if len(calls) == 1:
                started.set()
                if not finish.wait(5):
                    raise TimeoutError("test did not release first EOS update")

        config.eos.set_battery_limits.side_effect = sync
        app = Controller(ha, config)
        coordinator = EnergyCoordinator(self.hass, self.entry, app)
        coordinator.async_set_updated_data(app.snapshot(datetime.now(timezone.utc)))
        try:
            await coordinator.async_change(settings={"battery_min_soc": 30})
            first = coordinator.eos_sync.battery_task
            self.assertTrue(await asyncio.to_thread(started.wait, 2))
            await asyncio.wait_for(coordinator.async_change(settings={"battery_min_soc": 40}), timeout=2)
            await asyncio.wait_for(coordinator.async_change(enabled=True), timeout=2)
            self.assertFalse(coordinator.data["battery_limits"]["confirmed"])
        finally:
            finish.set()
        await asyncio.wait_for(first, timeout=3)
        if coordinator.eos_sync.battery_task is not None:
            await asyncio.wait_for(coordinator.eos_sync.battery_task, timeout=3)
        self.assertEqual(calls, [(30, 100), (40, 100)])
        self.assertEqual(app.battery_limits_confirmed, (40, 100))
        self.assertTrue(coordinator.data["battery_limits"]["confirmed"])

    async def test_slow_vehicle_goal_never_confirms_a_disabled_schedule(self):
        from datetime import timedelta
        from threading import Event
        started, finish = Event(), Event()
        ha = Mock()
        config = Configuration(dict(DEFAULTS), ha, self.directory)
        config.eos = Mock()
        departure = datetime.now(timezone.utc) + timedelta(hours=3)
        config.update({**config.daily, "schedule": "once", "departure": departure.isoformat(), "target_soc": 70})
        calls = []

        def sync(resource, target, deadline):
            calls.append((resource, target, deadline))
            if len(calls) == 1:
                started.set()
                if not finish.wait(15):
                    raise TimeoutError("test did not release EOS vehicle goal")

        config.eos.set_vehicle_goal.side_effect = sync
        app = Controller(ha, config)
        app.armed, app.restore_pending, app.goal_sync_ready = True, False, True
        coordinator = EnergyCoordinator(self.hass, self.entry, app)
        coordinator.async_set_updated_data(app.snapshot(datetime.now(timezone.utc)))
        try:
            coordinator.eos_sync.schedule_goals()
            first = coordinator.eos_sync.goal_tasks["ev1"]
            self.assertTrue(await asyncio.to_thread(started.wait, 10))
            await asyncio.wait_for(coordinator.async_change(settings={"schedule": "off"}), timeout=10)
            self.assertIsNone(app.goal_at)
            self.assertFalse(app.sync_goal(datetime.now(timezone.utc), 0, None))
        finally:
            finish.set()
        await asyncio.wait_for(first, timeout=10)
        if "ev1" in coordinator.eos_sync.goal_tasks:
            await asyncio.wait_for(coordinator.eos_sync.goal_tasks["ev1"], timeout=3)
        self.assertEqual(calls, [("ev1", 70, departure), ("ev1", 0, None)])
        self.assertIsNone(app.goal)
        self.assertFalse(app.sync_goal(datetime.now(timezone.utc), 0, None))

    async def test_vehicle_goal_failure_does_not_confirm_charging_and_retries(self):
        from datetime import timedelta
        ha = Mock()
        config = Configuration(dict(DEFAULTS), ha, self.directory)
        config.eos = Mock()
        config.eos.set_vehicle_goal.side_effect = [OSError("offline"), None]
        departure = datetime.now(timezone.utc) + timedelta(hours=3)
        config.update({**config.daily, "schedule": "once", "departure": departure.isoformat(), "target_soc": 70})
        app = Controller(ha, config)
        app.armed, app.restore_pending, app.goal_sync_ready = True, False, True
        coordinator = EnergyCoordinator(self.hass, self.entry, app)
        coordinator.eos_sync.schedule_goals()
        await coordinator.eos_sync.goal_tasks["ev1"]
        self.assertFalse(app.sync_goal(datetime.now(timezone.utc), 0, departure))
        self.assertIn("goal", app.errors)
        coordinator.eos_sync.schedule_goals()
        self.assertEqual(config.eos.set_vehicle_goal.call_count, 1)
        desired, revision, _ = coordinator.eos_sync.goal_last["ev1"]
        coordinator.eos_sync.goal_last["ev1"] = (desired, revision, float("-inf"))
        coordinator.eos_sync.schedule_goals()
        await coordinator.eos_sync.goal_tasks["ev1"]
        self.assertTrue(app.sync_goal(datetime.now(timezone.utc), 0, departure))
        self.assertNotIn("goal", app.errors)

    async def test_slow_vehicle_limits_do_not_confirm_an_unplugged_charger(self):
        from threading import Event
        started, finish = Event(), Event()
        config = Configuration(dict(DEFAULTS), Mock(), self.directory)
        config.eos = Mock()
        active = (2300., 1380., (0., .6, 1.), True)
        absent = (2300., 1380., (0.,), False)
        calls = []
        def sync(resource, *profile):
            calls.append((resource, profile))
            if len(calls) == 1:
                started.set()
                if not finish.wait(5):
                    raise TimeoutError('test did not release EOS vehicle limits')
        config.eos.set_vehicle_charging_limits.side_effect = sync
        app = Controller(Mock(), config)
        app.vehicle_profile = active
        coordinator = EnergyCoordinator(self.hass, self.entry, app)
        try:
            coordinator.eos_sync.schedule_vehicles()
            first = coordinator.eos_sync.vehicle_tasks['ev1']
            self.assertTrue(await asyncio.to_thread(started.wait, 2))
            # The event loop and controller lock remain available during EOS I/O.
            async with coordinator.work_lock:
                app.vehicle_profile = absent
                app.vehicle_connected = False
            self.assertIsNone(app.vehicle_profile_confirmed)
        finally:
            finish.set()
        await asyncio.wait_for(first, timeout=3)
        if 'ev1' in coordinator.eos_sync.vehicle_tasks:
            await asyncio.wait_for(coordinator.eos_sync.vehicle_tasks['ev1'], timeout=3)
        self.assertEqual(calls, [('ev1', active), ('ev1', absent)])
        self.assertEqual(app.vehicle_profile_confirmed, absent)
        self.assertIsNone(desired_goal(app, datetime.now(timezone.utc)))

    async def test_vehicle_goals_are_tracked_independently_in_fleet(self):
        from datetime import timedelta
        from custom_components.eos_energiezentrale.energy.control.fleet import create_controller
        from helpers.controller import definitions

        options = {**DEFAULTS, "vehicles": json.dumps(definitions())}
        app = create_controller(Mock(), options, self.directory)
        departure = datetime.now(timezone.utc) + timedelta(hours=3)
        for index, (_, vehicle, _) in enumerate(app.controllers):
            vehicle.config.update({**vehicle.config.daily, "schedule": "once",
                                   "departure": departure.isoformat(), "target_soc": 70 + 10 * index})
            vehicle.config.eos = Mock()
            vehicle.goal_sync_ready, vehicle.restore_pending = True, False
        app.armed = True
        coordinator = EnergyCoordinator(self.hass, self.entry, app)
        coordinator.eos_sync.schedule_goals()
        tasks = tuple(coordinator.eos_sync.goal_tasks.values())
        self.assertEqual(len(tasks), 2)
        await asyncio.gather(*tasks)
        first, second = (item[1] for item in app.controllers)
        first.config.eos.set_vehicle_goal.assert_called_once_with("ev1", 70, departure)
        second.config.eos.set_vehicle_goal.assert_called_once_with("ev2", 80, departure)
        self.assertEqual(first.goal, (70, departure))
        self.assertEqual(second.goal, (80, departure))

    async def test_failed_local_save_does_not_write_eos_or_claim_changed_limits(self):
        ha = Mock()
        config = Configuration(dict(DEFAULTS),ha,self.directory)
        config.eos = Mock()
        app = Controller(ha,config)
        coordinator = EnergyCoordinator(self.hass,self.entry,app)
        coordinator.async_set_updated_data(app.snapshot(datetime.now(timezone.utc)))
        with patch("custom_components.eos_energiezentrale.energy.control.settings.save", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                await coordinator.async_change(settings={"battery_min_soc":30})
        config.eos.set_battery_limits.assert_not_called()
        self.assertEqual(config.daily["battery_min_soc"],20)
        self.assertFalse(config.battery_limits_managed)


    async def test_graceful_stop_remembers_enabled_setting_for_next_start(self):
        ha = Mock()
        config = Configuration(dict(DEFAULTS),ha,self.directory)
        app = Controller(ha,config)
        coordinator = EnergyCoordinator(self.hass,self.entry,app)
        await coordinator.async_change(enabled=True)
        await coordinator.async_stop()
        self.assertFalse(app.armed)
        restored = Controller(ha,Configuration(dict(DEFAULTS),ha,self.directory))
        self.assertTrue(restored.armed)
        self.assertTrue(restored.restore_pending)

    async def test_runtime_fault_disables_persistently_instead_of_rearming_after_restart(self):
        ha = Mock()
        config = Configuration(dict(DEFAULTS),ha,self.directory)
        app = Controller(ha,config)
        app.set_armed(True)
        app.owned = True
        app.tick = Mock(side_effect=OSError("unconfirmed command"))
        app.release = Mock()
        coordinator = EnergyCoordinator(self.hass,self.entry,app)
        result = await self.poll(coordinator)
        self.assertFalse(result["armed"])
        app.release.assert_called_once()
        self.assertFalse(Controller(ha,Configuration(dict(DEFAULTS),ha,self.directory)).armed)

    async def test_an_unreachable_device_pauses_control_and_it_resumes_on_its_own(self):
        from custom_components.eos_energiezentrale.energy.control.controller import CONNECTION_RETRY_S
        ha = Mock()
        config = Configuration(dict(DEFAULTS),ha,self.directory)
        app = Controller(ha,config)
        app.set_armed(True)
        app.owned = True
        outage = TimeoutError("timed out")
        app.tick = Mock(side_effect=outage)
        app.release = Mock(side_effect=TimeoutError("timed out"))
        coordinator = EnergyCoordinator(self.hass,self.entry,app)
        clock = Mock(return_value=1000.0)
        with patch("custom_components.eos_energiezentrale.coordinator.monotonic", clock):
            result = await self.poll(coordinator)
            # Released as far as possible and shown as a pause, never stored as switched off.
            self.assertFalse(result["armed"])
            app.release.assert_called_once()
            self.assertIn("control_resume", app.errors)
            self.assertNotIn("runtime", app.errors)
            self.assertTrue(Controller(ha,Configuration(dict(DEFAULTS),ha,self.directory)).armed)
            # Within the retry interval nothing is commanded.
            clock.return_value = 1000.0 + CONNECTION_RETRY_S - 1
            app.tick.side_effect = None
            await self.poll(coordinator)
            self.assertFalse(app.armed)
            # Then control is taken back like a manual takeover: it waits for valid readings.
            clock.return_value = 1000.0 + CONNECTION_RETRY_S
            result = await self.poll(coordinator)
            self.assertTrue(result["armed"])
            self.assertTrue(app.restore_pending)
            self.assertIsNone(app.connection_pause)
            self.assertNotIn("control_resume", app.errors)

    async def test_a_storage_command_briefly_lacking_its_confirmation_keeps_control_on(self):
        from custom_components.eos_energiezentrale.energy.plugins._transport.modbus_tcp import ModbusError
        from custom_components.eos_energiezentrale.energy.control.controller import COMMAND_RETRY_S
        ha = Mock()
        app = Controller(ha,Configuration(dict(DEFAULTS),ha,self.directory))
        app.set_armed(True)
        app.owned = True
        app.release = Mock()
        command = Mock(side_effect=ModbusError("late", reason="readback_mismatch"))
        app.tick = Mock(side_effect=lambda now, clock: app.battery_call(command))
        coordinator = EnergyCoordinator(self.hass,self.entry,app)
        clock = Mock(return_value=0.0)
        with patch("custom_components.eos_energiezentrale.coordinator.monotonic", clock):
            for second in (0.0, 5.0, COMMAND_RETRY_S - 1):
                clock.return_value = second
                result = await self.poll(coordinator)
                # Sent again next cycle: control stays on, no notice, nothing released.
                self.assertTrue(result["armed"])
                self.assertNotIn("runtime", app.errors)
                app.release.assert_not_called()
            # Confirmed late: the retry ends without a trace.
            command.side_effect = None
            clock.return_value = float(COMMAND_RETRY_S)
            await self.poll(coordinator)
            self.assertIsNone(app.command_retry_since)
            # A lasting failure switches control off as before.
            command.side_effect = ModbusError("late", reason="readback_mismatch")
            for second in (100.0, 100.0 + COMMAND_RETRY_S):
                clock.return_value = second
                result = await self.poll(coordinator)
            self.assertFalse(result["armed"])
            self.assertIn("runtime", app.errors)
            app.release.assert_called_once()
            # A refusal or a failure outside the storage command is not retried.
            for failure, call in ((ModbusError("no", exception_code=3, reason="rejected"), True),
                                  (TimeoutError("read"), False)):
                app.set_armed(True)
                command.side_effect = failure
                app.tick.side_effect = (lambda now, clock: app.battery_call(command)) if call else failure
                clock.return_value += 5
                result = await self.poll(coordinator)
                self.assertFalse(result["armed"])

    async def test_a_long_outage_or_a_refused_command_still_switches_control_off(self):
        from custom_components.eos_energiezentrale.energy.plugins._transport.modbus_tcp import ModbusError
        from custom_components.eos_energiezentrale.energy.control.controller import (
            CONNECTION_GIVE_UP_S, CONNECTION_RETRY_S,
        )
        ha = Mock()
        app = Controller(ha,Configuration(dict(DEFAULTS),ha,self.directory))
        app.set_armed(True)
        app.release = Mock()
        app.tick = Mock(side_effect=TimeoutError("timed out"))
        coordinator = EnergyCoordinator(self.hass,self.entry,app)
        clock = Mock(return_value=0.0)
        with patch("custom_components.eos_energiezentrale.coordinator.monotonic", clock):
            await self.poll(coordinator)
            for second in range(CONNECTION_RETRY_S, CONNECTION_GIVE_UP_S + CONNECTION_RETRY_S, CONNECTION_RETRY_S):
                clock.return_value = float(second)
                await self.poll(coordinator)
            self.assertIsNone(app.connection_pause)
            self.assertIn("runtime", app.errors)
            self.assertNotIn("control_resume", app.errors)
            self.assertFalse(Controller(ha,Configuration(dict(DEFAULTS),ha,self.directory)).armed)
            # A device that answered with a wrong confirmation is no outage, even after a timeout.
            app.set_armed(True)
            try:
                try:
                    raise TimeoutError("first read")
                except TimeoutError:
                    raise ModbusError("readback", reason="readback_mismatch")
            except ModbusError as error:
                refused = error
            app.tick.side_effect = refused
            await self.poll(coordinator)
            self.assertIsNone(app.connection_pause)
            self.assertFalse(Controller(ha,Configuration(dict(DEFAULTS),ha,self.directory)).armed)

    async def test_a_resume_takes_back_only_the_areas_that_were_controlled(self):
        from custom_components.eos_energiezentrale.energy.control.controller import CONNECTION_RETRY_S
        ha = Mock()
        app = Controller(ha,Configuration(dict(DEFAULTS),ha,self.directory))
        app.set_armed(True)
        app.set_control(battery=True, vehicle=False)
        app.release = Mock()
        app.tick = Mock(side_effect=TimeoutError())
        coordinator = EnergyCoordinator(self.hass,self.entry,app)
        clock = Mock(return_value=0.0)
        with patch("custom_components.eos_energiezentrale.coordinator.monotonic", clock):
            await self.poll(coordinator)
            self.assertEqual(app.control_domains(), set())
            app.tick.side_effect = None
            clock.return_value = float(CONNECTION_RETRY_S)
            await self.poll(coordinator)
            self.assertEqual(app.control_domains(), {"battery"})

    async def test_switching_control_off_cancels_an_automatic_resume(self):
        from custom_components.eos_energiezentrale.energy.control.controller import CONNECTION_RETRY_S
        ha = Mock()
        app = Controller(ha,Configuration(dict(DEFAULTS),ha,self.directory))
        app.set_armed(True)
        app.release = Mock()
        app.tick = Mock(side_effect=ConnectionRefusedError())
        coordinator = EnergyCoordinator(self.hass,self.entry,app)
        clock = Mock(return_value=0.0)
        with patch("custom_components.eos_energiezentrale.coordinator.monotonic", clock):
            await self.poll(coordinator)
            self.assertIsNotNone(app.connection_pause)
            app.set_armed(False)
            app.tick.side_effect = None
            clock.return_value = float(CONNECTION_RETRY_S * 2)
            await self.poll(coordinator)
            self.assertFalse(app.armed)

    async def test_restart_waits_for_real_inputs_then_resumes_without_manual_enable(self):
        from datetime import timedelta
        from custom_components.eos_energiezentrale.energy.plugins.fronius import Fronius
        from custom_components.eos_energiezentrale.energy.plugins.nrgkick import NRGkick
        from helpers.common import instruction
        now = datetime.now(timezone.utc)
        adapter = HomeAssistantAdapter(self.hass)
        config = Configuration(dict(DEFAULTS),adapter,self.directory)
        config.set_control_enabled(True)
        config.eos = Mock()
        config.eos.plan.return_value = {"generated_at":now.isoformat(),"instructions":[instruction(now,"NON_EXPORT")]}
        config.eos.solution.return_value = {}
        app = Controller(adapter,config)
        with (patch.object(config.battery,'apply') as apply,
              patch.object(config.battery,'release') as release,
              patch.object(config.wallbox,'pause') as pause):
            await self.hass.async_add_executor_job(app.tick,now,0)
            self.assertTrue(app.snapshot(now)["control_waiting"])
            self.assertTrue(app.armed)
            apply.assert_not_called()
            release.assert_not_called()
            pause.assert_not_called()
            battery,box = Fronius.defaults,NRGkick.defaults
            samples = {DEFAULTS["pv_entity"]:(0,"W"),DEFAULTS["grid_entity"]:(0,"W"),
                       battery["soc"]:(55.4,"%"),battery["charge_power"]:(0,"W"),
                       battery["discharge_power"]:(470,"W"),battery["mode"]:("Auto",None),
                       box["power"]:(0,"W"),box["status"]:("connected",None),
                       box["enable"]:("off",None),box["phases"]:(3,None),box["current"]:(6,"A")}
            for entity,(value,unit) in samples.items():
                attrs = {"unit_of_measurement":unit} if unit else {}
                if entity == box["current"]:
                    attrs.update(step=.1,max=16)
                self.hass.states.async_set(entity,str(value),attrs,timestamp=now.timestamp())
            await self.hass.async_add_executor_job(app.tick,now+timedelta(seconds=5),5)
            self.assertFalse(app.snapshot(now+timedelta(seconds=5))["control_waiting"])
            self.assertTrue(app.armed)
            apply.assert_called_once()


    async def test_eos_startup_errors_keep_saved_permission_and_resume_after_recovery(self):
        from datetime import timedelta
        from urllib.error import HTTPError
        from custom_components.eos_energiezentrale.energy.plugins.fronius import Fronius
        from custom_components.eos_energiezentrale.energy.plugins.nrgkick import NRGkick
        from helpers.common import instruction
        now = datetime.now(timezone.utc)
        adapter = HomeAssistantAdapter(self.hass)
        config = Configuration(dict(DEFAULTS),adapter,self.directory)
        config.eos = Mock()
        config.eos.solution.side_effect = TimeoutError("optimization not ready")
        app = Controller(adapter,config)
        app.set_armed(True)
        coordinator = EnergyCoordinator(self.hass,self.entry,app)
        battery,box = Fronius.defaults,NRGkick.defaults
        samples = {DEFAULTS["pv_entity"]:(0,"W"),DEFAULTS["grid_entity"]:(0,"W"),
                   battery["soc"]:(55.4,"%"),battery["charge_power"]:(0,"W"),
                   battery["discharge_power"]:(0,"W"),battery["mode"]:("Auto",None),
                   box["power"]:(0,"W"),box["status"]:("connected",None),
                   box["enable"]:("off",None),box["phases"]:(3,None),box["current"]:(6,"A")}
        for entity,(value,unit) in samples.items():
            attrs = {"unit_of_measurement":unit} if unit else {}
            if entity == box["current"]:
                attrs.update(step=.1,max=16)
            self.hass.states.async_set(entity,str(value),attrs,timestamp=now.timestamp())
        with (patch.object(config.battery,'apply') as apply,
              patch.object(config.battery,'release') as release,
              patch.object(config.wallbox,'pause') as pause):
            for response in (TimeoutError("offline"), HTTPError("http://eos",503,"not ready",{},None),
                             ValueError("invalid JSON"), None, {"detail":"still planning"}):
                coordinator.eos_sync.poll_started = {"plan": -1000, "solution": -1000}
                config.eos.plan.side_effect = response if isinstance(response,Exception) else None
                config.eos.plan.return_value = response
                await self.poll(coordinator)
                await asyncio.gather(*coordinator.eos_sync.poll_tasks.values())
                result = await self.poll(coordinator)
                self.assertTrue(result["armed"])
                self.assertTrue(result["control_waiting"])
                # Short EOS failures are held back as notices; control still sees them.
                self.assertIn("eos",app.errors)
                self.assertNotIn("runtime",result["errors"])
                self.assertTrue(Configuration(dict(DEFAULTS),adapter,self.directory).control_enabled)
            apply.assert_not_called()
            release.assert_not_called()
            pause.assert_not_called()
            config.eos.plan.side_effect = None
            config.eos.plan.return_value = {"generated_at":now.isoformat(),"instructions":[instruction(now-timedelta(seconds=1),"NON_EXPORT"),{**instruction(now-timedelta(seconds=1),"IDLE"),"resource_id":"ev1"}]}
            config.eos.solution.side_effect = None
            config.eos.solution.return_value = {}
            coordinator.eos_sync.poll_started = {"plan": -1000, "solution": -1000}
            await self.poll(coordinator)
            await asyncio.gather(*coordinator.eos_sync.poll_tasks.values())
            result = await self.poll(coordinator)
            self.assertTrue(result["armed"])
            self.assertFalse(result["control_waiting"])
            self.assertNotIn("eos",result["errors"])
            apply.assert_called_once()

    async def test_shutdown_service_error_does_not_erase_saved_control_permission(self):
        from threading import Event
        ha = Mock()
        config = Configuration(dict(DEFAULTS),ha,self.directory)
        app = Controller(ha,config)
        app.set_armed(True)
        entered,finish = Event(),Event()
        def tick(*_):
            entered.set()
            if not finish.wait(5):
                raise TimeoutError("test worker did not finish")
            raise OSError("service disappeared during HA shutdown")
        app.tick = Mock(side_effect=tick)
        app.release = Mock()
        app.owned = True
        coordinator = EnergyCoordinator(self.hass,self.entry,app)
        polling = asyncio.create_task(coordinator._async_update_data())
        self.assertTrue(await self.hass.async_add_executor_job(entered.wait,5))
        stopping = asyncio.create_task(coordinator.async_stop())
        await asyncio.sleep(0)
        finish.set()
        await asyncio.gather(polling,stopping)
        self.assertFalse(app.armed)
        self.assertTrue(Controller(ha,Configuration(dict(DEFAULTS),ha,self.directory)).armed)


    async def test_vehicle_name_can_be_changed_without_changing_eos_or_source_identity(self):
        flow = OptionsFlow()
        flow.hass = self.hass
        flow.handler = self.entry.entry_id
        flow.context = {"entry_id":self.entry.entry_id}
        result = await flow.async_step_hardware({"vehicle_name":"Familienauto"})
        self.assertEqual(result["data"]["vehicle_name"],"Familienauto")
        config = Configuration(result["data"],Mock(),self.directory)
        app = Controller(Mock(),config)
        self.assertEqual(app.snapshot(datetime.now(timezone.utc))["vehicle_name"],"Familienauto")
        self.assertEqual(config.options["vehicle_resource"],"ev1")
        self.assertEqual(config.options["car_soc_entity"],DEFAULTS["car_soc_entity"])

    async def test_vehicle_name_validation_and_existing_entry_default(self):
        for name in ("", "   ", "x"*61, "car\nname", 123):
            with self.subTest(name=name):
                self.assertEqual(await check(self.hass,{**DEFAULTS,"vehicle_name":name}),{"base":"invalid_config"})
        old_options = dict(DEFAULTS)
        old_options.pop("vehicle_name")
        self.assertEqual(await check(self.hass,old_options),{})
        config = Configuration(old_options,Mock(),self.directory)
        self.assertEqual(Controller(Mock(),config).snapshot(datetime.now(timezone.utc))["vehicle_name"],"E-Auto")

    async def test_native_vehicle_sensor_names_use_configured_name_with_stable_identity(self):
        coordinator,app = self.controller()
        before = EnergySensor(coordinator,"car")
        # On the vehicle's own device the configured name is the device name.
        self.assertEqual((before.device_info["name"],before.translation_key),("E-Auto","own_car"))
        app.config.options["vehicle_name"] = "Familienauto"
        renamed = EnergySensor(coordinator,"car")
        self.assertEqual(renamed.device_info["name"],"Familienauto")
        self.assertEqual(before.unique_id,renamed.unique_id)
        # Without a wallbox of its own the vehicle has no device: the hub entity carries the name.
        app.config.options["wallbox_type"] = "none"
        self.assertEqual(EnergySensor(coordinator,"car").translation_placeholders["vehicle"],"Familienauto")


    async def test_start_page_layout_is_saved_via_the_api_and_its_tiles_get_their_values(self):
        coordinator, app = self.controller()
        # The snapshot of the first poll carries the default layout with the values of today's tiles.
        snapshot = await self.poll(coordinator)
        self.assertEqual([item['id'] for item in snapshot['overview']['layout']],
                         ['pv_today', 'grid', 'battery', 'savings', 'flow', 'plan'])
        self.assertIn('savings:day:total', snapshot['overview']['values'])
        self.assertFalse((self.directory/'overview.json').exists())
        coordinator.data = {**snapshot, 'features': {'heat': True},
                            'accounting': {'savings': {'saving_eur': 0.4, 'percent': 5.0, 'estimated': False}}}
        month = {'total': {'total': {'kwh': 120.0, 'cost_eur': 30.0, 'cost_available': True}}}
        layout = [{'id': 'flow'}, {'id': 'consumption', 'period': 'month', 'consumer': 'total'},
                  {'id': 'savings', 'period': 'day', 'consumer': 'total'}]
        with patch.object(coordinator, 'async_accounting', AsyncMock(return_value=month)) as accounting:
            connection = await self.invoke({'action': 'overview', 'values': {'layout': layout}})
            result = connection.send_result.call_args.args[1]
            self.assertEqual(result['layout'], layout)
            self.assertEqual(result['values']['consumption:month:total'], {'available': True, 'kwh': 120.0, 'estimated': False})
            self.assertEqual(result['values']['savings:day:total']['eur'], 0.4)
            self.assertEqual([item['key'] for item in result['consumers']], ['total', 'house', 'heat'])
            self.assertEqual(json.loads((self.directory/'overview.json').read_text(encoding='utf-8')), layout)
            # The panel sees the saved layout at once; the month report is reused.
            self.assertEqual(coordinator.data['overview']['layout'], layout)
            await self.invoke({'action': 'overview', 'values': {}})
            accounting.assert_awaited_once_with({'period': 'month'})
            # The editor previews an unsaved layout with real values; the stored layout stays.
            preview = [{'id': 'cost', 'period': 'month', 'consumer': 'total'}]
            connection = await self.invoke({'action': 'overview', 'values': {'preview': preview}})
            result = connection.send_result.call_args.args[1]
            self.assertEqual(result['layout'], preview)
            self.assertEqual(result['values'], {'cost:month:total': {'available': True, 'eur': 30.0, 'partial': False,
                                                                     'estimated': False, 'price_ct': None}})
            self.assertEqual(coordinator.data['overview']['layout'], layout)
        for values in ({'layout': [{'id': 'flow'}, {'id': 'flow'}]}, {'layout': layout, 'extra': 1},
                       {'preview': [{'id': 'unknown'}]}, {'layout': layout, 'preview': layout}):
            connection = await self.invoke({'action': 'overview', 'values': values})
            connection.send_error.assert_called_once()
        self.assertEqual(json.loads((self.directory/'overview.json').read_text(encoding='utf-8')), layout)

    async def test_an_unreadable_start_page_layout_falls_back_to_the_default_and_is_logged(self):
        coordinator, _ = self.controller()
        (self.directory/'overview.json').write_text('{broken', encoding='utf-8')
        with self.assertLogs('custom_components.eos_energiezentrale.coordinator', level='WARNING') as logs:
            snapshot = await self.poll(coordinator)
        self.assertEqual(snapshot['overview']['layout'], snapshot['overview']['default'])
        self.assertTrue(any('overview_layout_invalid' in line for line in logs.output))
        # Saving a new layout replaces the unreadable file and resolves the notice.
        with self.assertLogs('custom_components.eos_energiezentrale.coordinator', level='INFO') as logs:
            await coordinator.async_overview({'layout': [{'id': 'grid'}]})
        self.assertTrue(any('overview_layout' in line and 'resolved' in line for line in logs.output))


    async def test_every_tile_value_is_a_native_sensor_with_translated_name_and_only_some_enabled(self):
        from custom_components.eos_energiezentrale.sensor import TILE_SENSORS, TileSensor, tile_translation_key
        from custom_components.eos_energiezentrale.energy.views.overview_layout import entity_items
        coordinator, _ = self.controller()
        coordinator.data = {'features': {'heat': True, 'car': True}, 'vehicles': [
            {'id': 'id4', 'name': 'VW ID.4'}, {'id': 'a/b', 'name': 'Leapmotor'}]}
        items = entity_items(coordinator.data['features'], coordinator.data['vehicles'])
        sensors = [TileSensor(coordinator, item, field) for item in items
                   for field in (('range_km', 'reached_at') if item['id'] == 'vehicle' else (None,))]
        strings = {lang: json.loads((ROOT/'custom_components/eos_energiezentrale/translations'/f'{lang}.json')
                                    .read_text(encoding='utf-8'))['entity']['sensor'] for lang in ('de', 'en', 'es')}
        for sensor in sensors:
            for lang in ('de', 'en', 'es'):
                self.assertIn(sensor.translation_key, strings[lang], sensor.translation_key)
        self.assertEqual(len({sensor.unique_id for sensor in sensors}), len(sensors))
        enabled = sorted(sensor.translation_key for sensor in sensors if sensor.entity_registry_enabled_default)
        self.assertEqual(enabled, sorted([
            'tile_autarky_month', 'tile_battery_outlook', 'tile_cheapest_window', 'tile_co2_savings_month', 'tile_co2_savings_year',
            'tile_cost_month_total', 'tile_feed_in_month',
            'tile_net_cost_month', 'tile_pv_today', 'tile_pv_tomorrow', 'tile_savings_day_total', 'tile_savings_month_total',
            'tile_savings_year_total', *['tile_vehicle_range_km', 'tile_vehicle_reached_at'] * 2]))
        self.assertEqual(strings['de'][tile_translation_key({'id': 'cost', 'period': 'month', 'consumer': 'car/a/b'})]['name'],
                         'Kosten diesen Monat {vehicle}')
        leap = next(sensor for sensor in sensors if sensor.item == {'id': 'vehicle', 'consumer': 'car/a/b'} and sensor.spec[0] == 'range_km')
        self.assertEqual(leap.translation_placeholders, {'vehicle': 'Leapmotor'})
        self.assertEqual(leap.native_unit_of_measurement, 'km')
        self.assertTrue(set(TILE_SENSORS) >= {item['id'] for item in items if item['id'] != 'vehicle'})

    async def test_tile_sensors_follow_the_poll_and_a_background_refresh_for_month_values(self):
        from custom_components.eos_energiezentrale.sensor import TileSensor
        coordinator, _ = self.controller()
        coordinator.async_update_listeners = Mock()
        today = TileSensor(coordinator, {'id': 'savings', 'period': 'day', 'consumer': 'total'})
        month = TileSensor(coordinator, {'id': 'cost', 'period': 'month', 'consumer': 'total'})
        window = TileSensor(coordinator, {'id': 'cheapest_window'})
        for sensor in (today, month, window):
            coordinator.register_tile_entity(sensor.item)
        now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
        forecast = [{'time': (now + timedelta(hours=index)).isoformat(), 'end': (now + timedelta(hours=index + 1)).isoformat(),
                     'price': price} for index, price in enumerate((30, 12, 25))]
        coordinator.data = {'accounting': {'savings': {'saving_eur': 0.8, 'percent': 7.0, 'estimated': False}}, 'forecast': forecast}
        coordinator.data['tile_entities'] = coordinator.overview.tile_entity_values(coordinator.data)
        self.assertEqual(today.native_value, 0.8)
        self.assertEqual(today.extra_state_attributes, {'percent': 7.0, 'estimated': False})
        self.assertEqual(today.last_reset.hour, 0)
        self.assertEqual(window.native_value, now + timedelta(hours=1))
        self.assertEqual(window.device_class, 'timestamp')
        self.assertIsNone(month.native_value)
        report = {'total': {'total': {'kwh': 300., 'cost_eur': 81.5, 'cost_available': True}}}
        with patch.object(coordinator, 'async_accounting', AsyncMock(return_value=report)) as accounting:
            coordinator.overview.schedule_tile_refresh()
            await coordinator.overview.tile_refresh_task
            # Within the interval no further refresh starts.
            coordinator.overview.schedule_tile_refresh()
            self.assertTrue(coordinator.overview.tile_refresh_task.done())
        accounting.assert_awaited_once_with({'period': 'month'})
        coordinator.async_update_listeners.assert_called_once()
        self.assertEqual(month.native_value, 81.5)
        self.assertEqual(month.last_reset.day, 1)
        self.assertEqual(month.native_unit_of_measurement, 'EUR')
        # A disabled (removed) sensor is no longer computed.
        coordinator.unregister_tile_entity(month.item)
        self.assertNotIn('cost:month:total', coordinator.overview.tile_entities)
        self.assertIsNone(month.native_value)


class CredentialRetentionRequirements(unittest.TestCase):
    def test_only_superseded_password_is_removed_and_other_data_is_preserved(self):
        from custom_components.eos_energiezentrale import remove_superseded_password
        hass=Mock()
        entry=SimpleNamespace(data={'influx_password':'old','eos_url':'http://eos'},
                              options={'influx_password':'new'})
        remove_superseded_password(hass,entry)
        hass.config_entries.async_update_entry.assert_called_once_with(entry,data={'eos_url':'http://eos'})

    def test_original_password_is_not_removed_if_options_do_not_override_it(self):
        from custom_components.eos_energiezentrale import remove_superseded_password
        hass=Mock();entry=SimpleNamespace(data={'influx_password':'only'},options={})
        remove_superseded_password(hass,entry)
        hass.config_entries.async_update_entry.assert_not_called()

    def test_password_is_not_rendered_in_config_form_default(self):
        import probatio
        from homeassistant.helpers.config_validation import custom_serializer
        from custom_components.eos_energiezentrale.config_flow import schema_for
        fields=probatio.to_field_list(schema_for('history',{**DEFAULTS,'influx_password':'do-not-echo'}),
                                      custom_serializer=custom_serializer)
        self.assertNotIn('do-not-echo',json.dumps(fields))
        password=next(field for field in fields if field['name']=='influx_password')
        self.assertFalse(password['required'])


class ExternalSecretRequirements(unittest.TestCase):
    def test_external_secret_is_resolved_without_persisting_its_value(self):
        from custom_components.eos_energiezentrale.energy.control.settings import influx_credential
        options={**DEFAULTS,'influx_password':'','influx_password_env':'EOS_INFLUX_SECRET'}
        self.assertEqual(influx_credential(options,{'EOS_INFLUX_SECRET':'private-value'}),'private-value')
        self.assertNotIn('private-value',json.dumps(options))

    def test_missing_external_secret_and_invalid_name_fail_closed_without_disclosing_it(self):
        from custom_components.eos_energiezentrale.energy.control.settings import influx_credential
        for name in ('MISSING_SECRET','INVALID SECRET'):
            with self.subTest(name=name),self.assertRaises(ValueError) as error:
                influx_credential({**DEFAULTS,'influx_password_env':name},{})
            self.assertNotIn('private-value',str(error.exception))

    def test_legacy_password_remains_usable_without_external_secret(self):
        from custom_components.eos_energiezentrale.energy.control.settings import influx_credential
        self.assertEqual(influx_credential({**DEFAULTS,'influx_password':'legacy'},{}),'legacy')

    def test_config_does_not_accept_two_password_sources(self):
        from custom_components.eos_energiezentrale.flow.validation import validate_options
        with self.assertRaises(ValueError):
            validate_options({**DEFAULTS,'influx_password':'legacy','influx_password_env':'EOS_INFLUX_SECRET'})

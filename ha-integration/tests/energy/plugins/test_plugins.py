"""Plugin requirements: discovery, contract failures, capability safety and HA I/O."""
from dataclasses import replace
from datetime import timedelta
import importlib
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

import pytest

from custom_components.eos_energiezentrale.energy.sdk.contracts import (
    BatteryReading, PluginContractError, PluginInfo, UnsupportedFeature, WallboxFeatures,
    WallboxReading,
)
from custom_components.eos_energiezentrale.energy.sdk.contracts import BatteryCommand
from custom_components.eos_energiezentrale.energy.control.drivers import BATTERY_DRIVERS, WALLBOX_DRIVERS
from custom_components.eos_energiezentrale.energy.plugins.nrgkick import NRGkick
from custom_components.eos_energiezentrale.energy.control.plugin_registry import (
    describe, load_plugins, PluginFactory, validate_class,
)
from custom_components.eos_energiezentrale.energy.plugins.generic_wallbox import GenericWallbox
from custom_components.eos_energiezentrale.energy.sdk.sanitiser import battery_reading, wallbox_reading

from helpers.common import NOW, temporary_project_directory
import helpers.controller as requirements
from helpers.controller import wallbox
from helpers.plugins import EntityHA, generic_wallbox, row


class PluginRequirements(unittest.TestCase):
    def test_registry_discovers_names_schemas_and_both_generic_types(self):
        self.assertTrue({'fronius','generic'}.issubset(BATTERY_DRIVERS))
        self.assertTrue({'nrgkick','generic','none'}.issubset(WALLBOX_DRIVERS))
        self.assertTrue(WALLBOX_DRIVERS['generic'].configuration)
        self.assertIn('Home Assistant',BATTERY_DRIVERS['generic'].info.name)

    def test_local_modules_are_discovered_without_editing_a_registry_and_bad_module_is_quarantined(self):
        with temporary_project_directory() as directory:
            package='plugin_fixture_'+uuid4().hex
            folder=directory/package;folder.mkdir();(folder/'__init__.py').write_text('')
            common='from custom_components.eos_energiezentrale.energy.plugins.nrgkick import NRGkick\nfrom custom_components.eos_energiezentrale.energy.sdk.contracts import PluginInfo\n'
            (folder/'good.py').write_text(common+'class TestBox(NRGkick):\n info=PluginInfo("discovered","Discovered wallbox","wallbox")\nPLUGINS=(TestBox,)\n')
            (folder/'broken.py').write_text('PLUGINS=(object,)')
            sys.path.insert(0,str(directory));importlib.invalidate_caches()
            try:
                batteries,boxes,errors=load_plugins(package)
                self.assertIn('discovered',boxes)
                self.assertEqual(boxes['discovered'](None,{}).info.name,'Discovered wallbox')
                self.assertIn('broken',errors)
            finally:
                sys.path.remove(str(directory))
                for name in list(sys.modules):
                    if name==package or name.startswith(package+'.'):sys.modules.pop(name)

    def test_incompatible_version_wrong_signature_and_sanitiser_bypass_are_rejected(self):
        class WrongVersion(NRGkick):info=PluginInfo('wrong','Wrong','wallbox',99)
        class WrongSignature(NRGkick):
            def _read(self,states): return None
        class UnsafeRead(NRGkick):
            def read(self,states,now): return None
        for plugin in (WrongVersion,WrongSignature,UnsafeRead,object):
            with self.subTest(plugin=plugin),self.assertRaises(PluginContractError):validate_class(plugin)

    def test_invalid_features_are_rejected_before_a_device_is_used(self):
        class WrongFeatures(NRGkick):features=WallboxFeatures(phase_switching='yes')
        with self.assertRaises(PluginContractError):PluginFactory(WrongFeatures)(None,{})

    def test_duplicate_plugin_identifiers_do_not_replace_an_existing_driver(self):
        from types import ModuleType
        first=ModuleType('first');first.PLUGINS=(NRGkick,)
        second=ModuleType('second');second.PLUGINS=(NRGkick,)
        package=SimpleNamespace(__path__=[])
        with patch('custom_components.eos_energiezentrale.energy.control.plugin_registry.import_module',side_effect=[package,first,second]),patch('custom_components.eos_energiezentrale.energy.control.plugin_registry.pkgutil.iter_modules',return_value=[SimpleNamespace(name='first',ispkg=False),SimpleNamespace(name='second',ispkg=False)]):
            _,boxes,errors=load_plugins('fixture')
        self.assertIs(boxes['nrgkick'].plugin_class,NRGkick)
        self.assertIn('second',errors)

    def test_bad_numeric_measurements_become_missing_not_zero(self):
        self.assertEqual(battery_reading(BatteryReading(101,float('nan'),-10)),BatteryReading(None,None,None))
        for value in (float('inf'),True,'500',-1,10**1000):
            reading=wallbox_reading(WallboxReading(value,' CHARGING ',True,3,6,.1,16,NOW),NOW)
            self.assertIsNone(reading.watts)
            self.assertEqual(reading.status,'charging')
        with self.assertRaises(PluginContractError):battery_reading({'soc':50})
        with self.assertRaises(PluginContractError):wallbox_reading(WallboxReading(0,'connected','on',3,6,.1,16,NOW))

    def test_stale_future_and_naive_wallbox_samples_are_not_used_as_current_power(self):
        for stamp in (NOW-timedelta(minutes=3),NOW+timedelta(seconds=1),NOW.replace(tzinfo=None)):
            with self.subTest(stamp=stamp):
                result=wallbox_reading(WallboxReading(7000,'charging',True,3,10,.1,16,stamp),NOW)
                self.assertIsNone(result.watts)
                self.assertIsNone(result.sample)

    def test_generic_wallbox_reads_helpers_and_blocks_unsupported_phase_switches(self):
        params,ha=generic_wallbox();box=WALLBOX_DRIVERS['generic'](ha,params)
        reading=box.read(ha.rows,NOW)
        self.assertEqual((reading.status,reading.phases,reading.amps),('connected',3,6))
        box.charge(6.2,reading)
        self.assertEqual(ha.commands,[('input_number.ev_current',6.2),('input_boolean.ev_enable',True)])
        with self.assertRaises(UnsupportedFeature):box.phase(1,reading)
        self.assertEqual(len(ha.commands),2)
        self.assertFalse(describe(box)['features']['phase_switching'])

    def test_generic_wallbox_rejects_wrong_entities_units_and_invalid_current(self):
        params,ha=generic_wallbox()
        with self.assertRaises(ValueError):WALLBOX_DRIVERS['generic'](ha,{**params,'enable':'sensor.cannot_write'})
        with self.assertRaises(ValueError):WALLBOX_DRIVERS['generic'](ha,{**params,'unknown':1})
        box=WALLBOX_DRIVERS['generic'](ha,params)
        state=box.read(ha.rows,NOW)
        for amps in (float('nan'),5,17,6.25):
            with self.subTest(amps=amps),self.assertRaises(PluginContractError):box.charge(amps,state)
        self.assertEqual(ha.commands,[])
        ha.rows['input_number.ev_current']['attributes']['unit_of_measurement']='W'
        self.assertIsNone(box.read(ha.rows,NOW).amps)

    def test_generic_phase_switch_waits_for_stop_and_two_new_zero_samples(self):
        params,ha=generic_wallbox()
        params.update(phases='input_select.ev_phases',phase_feedback='sensor.ev_phases',phase_switching=True)
        ha.rows['input_select.ev_phases']=row('3',options=['1','3'])
        ha.rows['input_boolean.ev_enable']=row('on')
        box=WALLBOX_DRIVERS['generic'](ha,params)
        reading=box.read(ha.rows,NOW)
        with patch('custom_components.eos_energiezentrale.energy.sdk.entity_wallbox.datetime') as clock:
            clock.now.return_value=NOW
            self.assertFalse(box.phase(1,reading))
        self.assertEqual(ha.commands,[('input_boolean.ev_enable',False)])
        # Old zero measurements cannot prove that the relay has opened.
        self.assertFalse(box.phase(1,replace(reading,enabled=False,status='connected')))
        for seconds in (1,2):
            self.assertFalse(box.phase(1,replace(reading,enabled=False,status='connected',sample=NOW+timedelta(seconds=seconds))))
        self.assertEqual(len(ha.commands),1)
        self.assertFalse(box.phase(1,replace(reading,enabled=False,status='connected',sample=NOW+timedelta(seconds=4))))
        self.assertEqual(ha.commands[-1],('input_select.ev_phases','1'))

    def test_generic_battery_maps_normalized_commands_to_helpers_with_kw_conversion(self):
        params={'soc':'sensor.soc','soc_scale':'factor','charge_power':'sensor.charge','discharge_power':'sensor.discharge',
                'mode':'input_select.battery_mode','charge_limit':'input_number.charge','discharge_limit':'input_number.discharge'}
        ha=EntityHA({'sensor.soc':row(.6),'sensor.charge':row(1,'kW'),'sensor.discharge':row(0,'W'),
            'input_select.battery_mode':row('auto',options=['auto','limits','block_discharge','grid_charge','grid_discharge']),
            'input_number.charge':row(0,'kW',min=0,max=10,step=.01),
            'input_number.discharge':row(0,'W',min=0,max=10000,step=10)})
        battery=BATTERY_DRIVERS['generic'](ha,params)
        sample=battery.read(ha.rows,NOW)
        self.assertEqual((sample.soc,sample.charge,sample.discharge),(60,1000,0))
        battery.apply(BatteryCommand('limits',4760,1000),ha.rows)
        self.assertAlmostEqual(float(ha.rows['input_number.charge']['state']),4.76)
        self.assertEqual(ha.rows['input_select.battery_mode']['state'],'limits')
        ha.commands.clear()
        with self.assertRaises(UnsupportedFeature):battery.apply(BatteryCommand('grid_discharge',0,1000),ha.rows)
        self.assertEqual(ha.commands,[])
        battery.release(ha.rows)
        self.assertEqual(ha.rows['input_select.battery_mode']['state'],'auto')


class CapabilityRegulation(unittest.TestCase):
    def test_regulator_cannot_request_phase_switch_on_a_fixed_three_phase_wallbox(self):
        fixture=requirements.ControllerCase();fixture.setUp()
        try:
            fixture.box.features=WallboxFeatures(phase_switching=False)
            fixture.app.regulate_car(wallbox(watts=6900,enabled=True,status='charging',phases=3,amps=10),
                {'grid':-1000,'solar':10000,'battery_discharge':0},5000,False,NOW,0,fixture.states())
            fixture.box.phase.assert_not_called()
            amps=fixture.box.charge.call_args.args[0]
            self.assertGreaterEqual(amps,6)
            self.assertLessEqual(amps*3*230,5000)
        finally:fixture.doCleanups()


class BatteryFreshnessRequirements(unittest.TestCase):
    def test_individual_battery_values_require_their_own_fresh_timestamp(self):
        from custom_components.eos_energiezentrale.energy.sdk.sanitiser import battery_reading
        from datetime import timedelta
        value=BatteryReading(70,1000,500,NOW,NOW-timedelta(seconds=120),NOW+timedelta(seconds=1))
        result=battery_reading(value,NOW)
        self.assertEqual(result.soc,70)
        self.assertIsNone(result.charge)
        self.assertIsNone(result.discharge)

    def test_missing_or_naive_battery_timestamps_fail_closed_at_plugin_boundary(self):
        from custom_components.eos_energiezentrale.energy.sdk.sanitiser import battery_reading
        value=BatteryReading(70,1000,500,None,NOW.replace(tzinfo=None),None)
        result=battery_reading(value,NOW)
        self.assertEqual((result.soc,result.charge,result.discharge),(None,None,None))

    def test_plugin_api_version_one_is_rejected(self):
        class OldPlugin(NRGkick):
            info=PluginInfo('legacy','Old plugin','wallbox',1)
        with self.assertRaises(PluginContractError):
            validate_class(OldPlugin)


class ScopedHardwareRequirements(unittest.TestCase):
    def test_plugin_can_only_access_its_configured_entities(self):
        params,ha=generic_wallbox()
        plugin=WALLBOX_DRIVERS['generic'](ha,params)
        self.assertEqual(plugin.ha.state('sensor.ev_w')['state'],'0')
        for entity in ('input_boolean.other','sensor.other',''):
            with self.subTest(entity=entity),self.assertRaises(PermissionError):
                plugin.ha.set(entity,True)
        self.assertEqual(ha.commands,[])
        plugin.charge(6.2,plugin.read(ha.rows,NOW))
        self.assertEqual(ha.commands,[('input_number.ev_current',6.2),('input_boolean.ev_enable',True)])

    def test_unbound_adapter_cannot_access_any_entity(self):
        from custom_components.eos_energiezentrale.energy.sdk.device_io import ScopedHardwareAdapter
        adapter=ScopedHardwareAdapter(Mock())
        with self.assertRaises(PermissionError):
            adapter.state('sensor.anything')


class StuckSwitchHA(EntityHA):
    """The HA service call succeeds, but the switch never reports off."""
    def set(self,entity,value):
        self.commands.append((entity,value))


def test_unavailable_enable_switch_never_reports_a_successful_stop():
    from custom_components.eos_energiezentrale.energy.sdk.device_io import DeviceConfirmationError
    params,ha=generic_wallbox()
    ha=StuckSwitchHA(ha.rows)
    box=GenericWallbox(ha,params)
    ha.rows['input_boolean.ev_enable']=row('unavailable')
    sample=box.read(ha.rows,NOW)
    assert not sample.enabled and sample.status=='unknown'
    with patch('custom_components.eos_energiezentrale.energy.sdk.device_io.sleep'),pytest.raises(DeviceConfirmationError):
        box.pause(sample)
    assert ha.commands==[('input_boolean.ev_enable',False)]


def test_stop_is_confirmed_by_the_switch_and_an_off_switch_needs_no_command():
    params,ha=generic_wallbox()
    box=GenericWallbox(ha,params)
    ha.rows['input_boolean.ev_enable']=row('unavailable')
    box.pause(box.read(ha.rows,NOW))
    assert ha.commands==[('input_boolean.ev_enable',False)]
    assert ha.rows['input_boolean.ev_enable']['state']=='off'
    box.pause(box.read(ha.rows,NOW))
    assert len(ha.commands)==1


class CountingHA(EntityHA):
    def __init__(self,rows): super().__init__(rows);self.reads=0
    def state(self,entity): self.reads+=1;return super().state(entity)


def test_a_stop_of_a_wallbox_known_to_be_off_needs_no_live_query():
    params,ha=generic_wallbox()
    ha=CountingHA(ha.rows)
    box=GenericWallbox(ha,params)
    box.pause(box.read(ha.rows,NOW))
    assert ha.reads==0 and ha.commands==[]


def test_an_unavailable_switch_is_confirmed_briefly_to_keep_polls_short():
    params,ha=generic_wallbox()
    ha=StuckSwitchHA(ha.rows)
    box=GenericWallbox(ha,params)
    ha.rows['input_boolean.ev_enable']=row('unavailable')
    with patch('custom_components.eos_energiezentrale.energy.sdk.entity_wallbox.confirmed_state',
               side_effect=ValueError('unconfirmed')) as confirm,pytest.raises(ValueError):
        box.pause(box.read(ha.rows,NOW))
    assert confirm.call_args.kwargs['timeout']==1

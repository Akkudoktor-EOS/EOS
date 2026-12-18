"""Built-in Fronius and NRGkick drivers against Home Assistant entities."""
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

from custom_components.eos_energiezentrale.energy.sdk.states import reading
from custom_components.eos_energiezentrale.energy.control.controller import Controller
from custom_components.eos_energiezentrale.energy.sdk.contracts import BatteryCommand
from custom_components.eos_energiezentrale.energy.sdk import BatteryReading, WallboxReading
from custom_components.eos_energiezentrale.energy.plugins.fronius import Fronius
from custom_components.eos_energiezentrale.energy.plugins.nrgkick import NRGkick
from custom_components.eos_energiezentrale.energy.control.settings import daily_settings

from helpers.common import instruction, NOW, temporary_project_directory


class DriverTests(unittest.TestCase):
    def test_read_only_tick_builds_live_balance_without_commands(self):
        with temporary_project_directory() as directory:
            ha, box, battery, eos = Mock(), Mock(), Mock(), Mock()
            box.read.return_value = WallboxReading(2800,"charging",True,1,12,.1,16,NOW)
            battery.read.return_value = BatteryReading(68,1150,0)
            eos.plan.return_value = {"generated_at":NOW.isoformat(),"instructions":[instruction(NOW)]}
            eos.solution.return_value = {}
            values = {"pv":6200,"grid":0,"house":5050,"heat":1300,"price":.294,"car_soc":.57}
            opts = {key + "_entity":"sensor." + key for key in values}
            opts.update(battery_resource="battery1",vehicle_resource="ev1",car_soc_scale="factor",
                        capacity_wh=77000,charging_efficiency=.9,timezone="Europe/Berlin")
            ha.states.return_value = {opts[key+"_entity"]:{"state":value,"last_updated":NOW.isoformat(),
                                       "attributes":{"unit_of_measurement":"EUR/kWh" if key == "price" else "W"}}
                                      for key,value in values.items()}
            app = Controller(ha, SimpleNamespace(directory=directory, options=opts, wallbox=box,
                             battery=battery, eos=eos, influx=SimpleNamespace(url=None),
                             daily=daily_settings({},20), zone=ZoneInfo("Europe/Berlin")))
            app.tick(NOW,0)
            snapshot = app.snapshot(NOW)
            self.assertEqual(snapshot["live"]["house"],950)
            self.assertAlmostEqual(snapshot["live"]["car_soc"],57)
            self.assertEqual(snapshot["live"]["battery_mode"],"IDLE")
            self.assertEqual(snapshot["live"]["car_actual_mode"],"CHARGING")
            self.assertEqual(len(app.history.read(NOW)),1)
            ha.publish_soc.assert_not_called()
            battery.apply.assert_not_called()
            box.pause.assert_not_called()
            box.charge.assert_not_called()

    def test_pv_start_chooses_three_phases_before_enabling(self):
        with temporary_project_directory() as directory:
            driver = Mock()
            driver.phase.return_value = False
            config = SimpleNamespace(directory=directory, wallbox=driver, daily=daily_settings({"pv":True},20),
                                     options={"grid_limit_w":17250,"max_current_a":16,"phase_wait_s":60})
            app = Controller(Mock(),config)
            state = WallboxReading(0,"connected",False,1,6,.1,16,NOW)
            live = {"grid":-5000,"solar":8000,"battery_discharge":0}
            app.regulate_car(state,live,0,True,NOW,0,{})
            driver.phase.assert_not_called()
            app.regulate_car(state,live,0,True,NOW+timedelta(seconds=60),60,{})
            driver.phase.assert_called_once_with(3,state)
            driver.charge.assert_not_called()

    def test_nrgkick_stops_and_uses_two_fresh_zero_samples(self):
        ha = Mock()
        box = NRGkick(ha, {})
        def sample(enabled, offset, watts=0, status="connected", phase=1):
            return WallboxReading(watts,status,enabled,phase,6,.1,16,NOW+timedelta(seconds=offset))
        with patch("custom_components.eos_energiezentrale.energy.sdk.entity_wallbox.datetime") as clock:
            clock.now.return_value = NOW + timedelta(seconds=2)
            self.assertFalse(box.phase(3, sample(True,0,1380,"charging")))
        ha.set.assert_called_once_with(box.ids["enable"], False)
        self.assertFalse(box.phase(3, sample(False,1)))
        ha.set.assert_called_once()
        self.assertFalse(box.phase(3, sample(False,5)))
        ha.set.assert_called_once()
        self.assertFalse(box.phase(3, sample(False,6)))
        ha.set.assert_called_once()
        self.assertFalse(box.phase(3, sample(False,10)))
        ha.set.assert_called_with(box.ids["phases"], 3)
        self.assertTrue(box.phase(3, sample(False,15,phase=3)))

    def test_nrgkick_current_is_confirmed_before_enabling(self):
        ha = Mock()
        box = NRGkick(ha, {})
        ha.state.return_value = {"state":"6.2"}
        box.charge(6.2, WallboxReading(0,"connected",False,1,6,.1,16,NOW))
        self.assertEqual([call.args for call in ha.set.call_args_list], [(box.ids["current"],6.2),(box.ids["enable"],True)])

    def test_fronius_maps_generic_commands(self):
        ha = Mock()
        driver = Fronius(ha, {})
        ha.state.return_value = {"state":"4760","attributes":{"max":10240,"step":10,"unit_of_measurement":"W"}}
        driver.apply(BatteryCommand("block_discharge",4760),
                     {driver.ids["mode"]:{"state":"Block Discharging"}})
        ha.set.assert_not_called()
        with self.assertRaises(ValueError):
            driver.apply(BatteryCommand("grid_discharge",discharge_w=200), {})
        with self.assertRaises(ValueError):
            NRGkick(ha, {"enable":"sensor.wrong_domain"})

    def test_fronius_waits_for_mode_dependent_limit_and_resumes_without_repeating_mode_write(self):
        from custom_components.eos_energiezentrale.energy.sdk import DeviceNotReady
        ha=Mock()
        driver=Fronius(ha,{})
        command=BatteryCommand("block_discharge",4760)
        mode={driver.ids["mode"]:{"state":"Block Discharging"}}
        with patch("custom_components.eos_energiezentrale.energy.plugins.fronius.monotonic",return_value=100):
            ha.state.return_value={"state":"unavailable"}
            with self.assertRaises(DeviceNotReady):
                driver.apply(command,mode)
        with patch("custom_components.eos_energiezentrale.energy.plugins.fronius.monotonic",return_value=130):
            ha.state.return_value={"state":"4760","attributes":{"max":10240,"step":10,"unit_of_measurement":"W"}}
            driver.apply(command,mode)
        ha.set.assert_not_called()

    def test_fronius_permanently_missing_limit_fails_after_bounded_wait(self):
        from custom_components.eos_energiezentrale.energy.sdk import DeviceNotReady, DeviceConfirmationError
        ha=Mock()
        ha.state.return_value={"state":"unavailable"}
        driver=Fronius(ha,{})
        mode={driver.ids["mode"]:{"state":"Block Discharging"}}
        with patch("custom_components.eos_energiezentrale.energy.plugins.fronius.monotonic",return_value=100):
            with self.assertRaises(DeviceNotReady):
                driver.apply(BatteryCommand("block_discharge",4760),mode)
        with patch("custom_components.eos_energiezentrale.energy.plugins.fronius.monotonic",return_value=145):
            with self.assertRaises(DeviceConfirmationError):
                driver.apply(BatteryCommand("block_discharge",4760),mode)
        ha.set.assert_not_called()

    def test_measurement_age_and_units(self):
        rows = {"sensor.power":{"state":"1.5","attributes":{"unit_of_measurement":"kW"},"last_updated":NOW.isoformat()}}
        self.assertEqual(reading(rows,"sensor.power",NOW,"power",45),1500)
        self.assertIsNone(reading(rows,"sensor.power",NOW+timedelta(seconds=50),"power",45))

    def test_control_can_be_enabled_without_querying_old_helpers(self):
        with temporary_project_directory() as directory:
            ha = Mock()
            ha.states.return_value = {"automation.eos_auto_laderegler":{"state":"on"}}
            from custom_components.eos_energiezentrale.energy.sdk.contracts import BatteryFeatures
            battery = SimpleNamespace(features=BatteryFeatures())
            app = Controller(ha, SimpleNamespace(directory=Path(directory), battery=battery))
            app.set_armed(True)
            self.assertTrue(app.armed)
            ha.states.assert_not_called()
            ha.set.assert_not_called()

    def test_control_cannot_be_enabled_without_a_controllable_device(self):
        from custom_components.eos_energiezentrale.energy.sdk.contracts import BatteryFeatures
        with temporary_project_directory() as directory:
            read_only = SimpleNamespace(features=BatteryFeatures(False, False, False, False))
            app = Controller(Mock(), SimpleNamespace(directory=Path(directory), battery=read_only,
                                                     options={"wallbox_type": "none"}))
            with self.assertRaises(ValueError):
                app.set_armed(True)
            with self.assertRaises(ValueError):
                app.set_control(battery=True)
            self.assertFalse(app.armed)
            self.assertEqual(app.control_view(), {
                'battery': {'available': False, 'enabled': False, 'release_pending': False},
                'vehicle': {'available': False, 'enabled': False, 'release_pending': False}})

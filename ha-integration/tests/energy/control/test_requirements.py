"""Regression tests for device ownership, timing, and external data boundaries."""
from dataclasses import replace
from datetime import timedelta
import json
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

from custom_components.eos_energiezentrale.energy.adapters.eos_api import EOS
from custom_components.eos_energiezentrale.energy.adapters.influx import Influx
from custom_components.eos_energiezentrale.energy.sdk.contracts import BatteryCommand
from custom_components.eos_energiezentrale.energy.control.charge_plans import next_departure
from custom_components.eos_energiezentrale.energy.sdk import BatteryReading
from custom_components.eos_energiezentrale.energy.plugins.fronius import Fronius
from custom_components.eos_energiezentrale.energy.plugins.nrgkick import NRGkick
from custom_components.eos_energiezentrale.energy.adapters.history import forecast_rows, influx_series
from custom_components.eos_energiezentrale.energy.control.settings import Configuration, daily_settings

from helpers.common import instruction, NOW, temporary_project_directory
from helpers.controller import ControllerCase, OPTIONS, state, wallbox


class ControllerRequirements(ControllerCase):
    def test_planned_grid_charge_waits_for_new_plan_after_confirmed_goal(self):
        departure = NOW + timedelta(hours=4)
        self.config.daily = daily_settings({"schedule":"once", "departure":departure.isoformat(),
                                           "target_soc":70}, 20)
        self.app.set_armed(True)
        for offset in (0, 119):
            now = NOW + timedelta(seconds=offset)
            self.eos.plan.return_value = self.plan(now)
            self.ha.states.return_value = self.states(when=now)
            self.app.tick(now, offset)
            self.box.charge.assert_not_called()
            self.assertEqual(self.app.snapshot(now)["vehicle_planning"], "plan_pending")
            self.assertEqual(self.app.errors, {})
        self.eos.set_vehicle_goal.assert_called_once_with("ev1", 70, departure)
        # Wall-clock time alone cannot make an old generation reflect new inputs.
        later = NOW + timedelta(minutes=5)
        self.assertEqual(self.app.snapshot(later)["vehicle_planning"], "plan_pending")
        now = NOW + timedelta(seconds=134)
        self.eos.plan.return_value = self.plan(now)
        self.ha.states.return_value = self.states(when=now)
        self.app.tick(now, 134)
        self.box.charge.assert_called_once_with(8.0, self.box.read.return_value)
        self.assertIsNone(self.app.snapshot(now)["vehicle_planning"])

    def test_vehicle_planning_distinguishes_sync_and_plan_wait_without_hiding_failures(self):
        departure = NOW + timedelta(hours=4)
        self.config.daily = daily_settings({"schedule":"once", "departure":departure.isoformat(), "target_soc":70},20)
        self.app.armed = True
        self.assertEqual(self.app.snapshot(NOW)["vehicle_planning"], "goal_pending")
        self.app.goal, self.app.goal_at = (70, departure), NOW
        self.box.features.optional_connection = True
        self.app.vehicle_profile = (11040,1380,(0.,1.),True)
        self.assertEqual(self.app.snapshot(NOW)["vehicle_planning"], "limits_pending")
        self.app.errors["vehicle_limits"] = "TimeoutError"
        self.assertIn("vehicle_limits",self.app.snapshot(NOW)["errors"])
        self.app.vehicle_profile_confirmed = self.app.vehicle_profile
        self.app.vehicle_profile_at = NOW
        self.assertEqual(self.app.snapshot(NOW)["vehicle_planning"], "plan_pending")
        self.app.vehicle_connected = False
        self.assertIsNone(self.app.snapshot(NOW)["vehicle_planning"])

    def test_running_charge_tracks_new_eos_power_without_waiting_for_wallbox_report(self):
        self.config.daily=daily_settings({"target_soc":70,"phase_auto":False},20)
        self.app.sync_goal=Mock(return_value=True)
        self.app.goal_at=NOW-timedelta(minutes=3)
        self.app.set_armed(True)
        # An unchanged power report is still valid, but predates the previous command.
        for elapsed, factor, previous_amps, expected_amps in (
                (0,.5,6,8.0),(20,.8,8.0,12.8),(40,.6,12.8,9.6)):
            now=NOW+timedelta(seconds=elapsed)
            self.eos.plan.return_value=self.plan(now,factor=factor)
            self.ha.states.return_value=self.states(when=now)
            self.box.read.return_value=wallbox(watts=4140,status="charging",enabled=True,amps=previous_amps)
            self.app.tick(now,elapsed)
            self.assertAlmostEqual(self.box.charge.call_args.args[0],expected_amps)
        self.assertEqual(self.box.charge.call_count,3)
        self.box.pause.assert_not_called()
        # A valid zero-power instruction stops immediately, without waiting for the interval.
        now=NOW+timedelta(seconds=55)
        self.eos.plan.return_value=self.plan(now,factor=0)
        self.ha.states.return_value=self.states(when=now)
        self.app.tick(now,55)
        self.box.pause.assert_called_once()

    def test_absolute_charge_target_still_obeys_regulation_interval_and_grid_limit(self):
        self.config.daily=daily_settings({"phase_auto":False},20)
        self.app.last_write=NOW
        current=wallbox(watts=4140,enabled=True,status="charging")
        self.app.regulate_car(current,{"grid":0,"battery_discharge":0},8800,False,
                              NOW+timedelta(seconds=19),19,self.states())
        self.box.charge.assert_not_called()
        self.app.regulate_car(current,{"grid":18000,"battery_discharge":0},8800,False,
                              NOW+timedelta(seconds=19),19,self.states())
        self.box.pause.assert_called_once()

    def test_failed_goal_sync_does_not_enable_grid_charge(self):
        self.config.daily = daily_settings({"schedule":"once", "departure":(NOW+timedelta(hours=2)).isoformat()}, 20)
        self.eos.set_vehicle_goal.side_effect = ValueError("EOS rejected goal")
        self.app.set_armed(True)
        self.app.tick(NOW, 0)
        self.box.charge.assert_not_called()
        self.assertIn("goal", self.app.snapshot(NOW)["errors"])

    def test_actual_solar_charging_only_supports_storage_above_minimum(self):
        self.config.daily = daily_settings({"pv":True}, 20)
        self.app.set_armed(True)
        self.ha.states.return_value = self.states(grid=-2000)
        self.app.tick(NOW, 0)
        self.assertEqual(self.battery.apply.call_args.args[0], BatteryCommand("limits"))
        self.box.read.return_value = wallbox(watts=4140, enabled=True, status="charging")
        self.app.tick(NOW+timedelta(seconds=5), 5)
        self.assertEqual(self.battery.apply.call_args.args[0].discharge_w, 4760)
        self.battery.read.return_value = BatteryReading(20, 0, 0)
        self.app.tick(NOW+timedelta(seconds=10), 10)
        self.assertEqual(self.battery.apply.call_args.args[0].discharge_w, 0)
        self.battery.read.return_value = BatteryReading(50, 0, 0)
        self.box.read.return_value = wallbox(watts=0, enabled=True, status="connected")
        self.app.tick(NOW+timedelta(seconds=15), 15)
        self.assertEqual(self.battery.apply.call_args.args[0].discharge_w, 0)

    def test_solar_adjustment_requires_interval_and_fresh_grid_sample(self):
        self.config.daily = daily_settings({"pv":True, "regulation_interval_s":20}, 20)
        self.app.last_write = NOW
        current = wallbox(watts=4140, enabled=True, status="charging")
        live = {"grid":-259.17, "solar":7000, "battery_discharge":0}
        for elapsed, sample in ((19, NOW+timedelta(seconds=18)), (20, NOW)):
            self.app.regulate_car(current, dict(live), 0, True, NOW+timedelta(seconds=elapsed), elapsed,
                                  self.states(when=sample))
            self.box.charge.assert_not_called()
        fresh=replace(current,sample=NOW+timedelta(seconds=19))
        self.app.regulate_car(fresh, dict(live), 0, True, NOW+timedelta(seconds=20), 20,
                              self.states(when=NOW+timedelta(seconds=19)))
        self.box.charge.assert_called_once_with(6.4, fresh)

    def test_late_wallbox_sample_cannot_trigger_stop_or_phase_switch_after_charging_command(self):
        self.app.last_write=NOW
        current=wallbox(watts=0,enabled=True,status="connected")
        self.app.regulate_car(current,{"grid":2000,"solar":7000,"battery_discharge":0},
                              0,True,NOW+timedelta(seconds=25),25,self.states(when=NOW+timedelta(seconds=24)))
        self.box.pause.assert_not_called()
        self.box.phase.assert_not_called()
        self.box.charge.assert_not_called()
        self.assertIsNone(self.app.candidate)

    def test_sensor_settling_timeout_pauses_but_grid_overload_is_not_delayed(self):
        self.app.last_write=NOW
        current=wallbox(watts=4140,enabled=True,status="charging")
        self.app.regulate_car(current,{"grid":0,"solar":7000,"battery_discharge":0},
                              0,True,NOW+timedelta(seconds=61),61,self.states(when=NOW+timedelta(seconds=60)))
        self.box.pause.assert_called_once()
        self.box.reset_mock()
        self.app.regulate_car(current,{"grid":18000,"solar":7000,"battery_discharge":0},
                              0,True,NOW+timedelta(seconds=1),1,self.states(when=NOW+timedelta(seconds=1)))
        self.box.pause.assert_called_once()

    def test_actual_charging_continues_through_eos_outage_then_pauses_after_five_minutes(self):
        self.config.daily=daily_settings({"target_soc":70,"phase_auto":False},20)
        self.app.sync_goal=Mock(return_value=True)
        self.app.goal_at=NOW-timedelta(minutes=3)
        self.app.set_armed(True)
        for elapsed in (0,15,150,314):
            now=NOW+timedelta(seconds=elapsed)
            self.ha.states.return_value=self.states(when=now)
            self.box.read.return_value=replace(wallbox(watts=4140,enabled=True,status="charging"),sample=now)
            if elapsed:
                self.eos.plan.side_effect=TimeoutError("EOS not ready")
            self.app.tick(now,elapsed)
            self.box.pause.assert_not_called()
            self.assertTrue(self.app.armed)
        now=NOW+timedelta(seconds=315)
        self.ha.states.return_value=self.states(when=now)
        self.box.read.return_value=replace(wallbox(watts=4140,enabled=True,status="charging"),sample=now)
        self.app.tick(now,315)
        self.box.pause.assert_called_once()
        self.assertTrue(self.app.armed)
        # Recovery requires no manual re-arming.
        self.eos.plan.side_effect=None
        self.eos.plan.return_value=self.plan(NOW+timedelta(seconds=330))
        now=NOW+timedelta(seconds=330)
        self.ha.states.return_value=self.states(when=now)
        self.box.read.return_value=replace(wallbox(watts=4140,enabled=True,status="charging"),sample=now)
        self.box.reset_mock()
        self.app.tick(now,330)
        self.box.pause.assert_not_called()
        self.assertEqual(self.app.live["car_mode"],"GRID_SUPPORT_IMPORT")

    def test_sensor_reports_received_during_eos_request_are_not_rejected_as_future(self):
        from custom_components.eos_energiezentrale.bridge.adapter import StateSnapshot
        captured=NOW+timedelta(seconds=10)
        states=StateSnapshot(self.states(when=captured))
        states.captured_at=captured
        self.ha.states.return_value=states
        self.app.tick(NOW,0)
        self.assertEqual(self.app.live["solar"],7000)
        self.assertEqual(self.app.live["grid"],0)
        self.assertEqual(self.app.live["time"],captured.isoformat())

    def test_mixed_mode_uses_nearest_tenth_only_when_pv_dominates(self):
        self.config.daily = daily_settings({"pv":True}, 20)
        box = wallbox(watts=4209, enabled=True, status="charging", amps=6.1)
        self.app.regulate_car(box, {"grid":-54.058, "solar":7000, "battery_discharge":0},
                              2760, True, NOW, 0, self.states())
        self.box.charge.assert_called_once_with(6.2, box)

    def test_cloud_cancels_phase_change_until_a_full_new_wait(self):
        self.config.daily = daily_settings({"pv":True}, 20)
        current = wallbox(watts=4140, enabled=True, status="charging")
        for seconds, grid in ((0, 500), (40, -100), (60, 500), (119, 500)):
            fresh=replace(current,sample=NOW+timedelta(seconds=seconds))
            self.app.regulate_car(fresh, {"grid":grid, "solar":7000, "battery_discharge":0},
                                  0, True, NOW+timedelta(seconds=seconds), seconds,
                                  self.states(when=NOW+timedelta(seconds=seconds)))
            self.box.phase.assert_not_called()
        fresh=replace(current,sample=NOW+timedelta(seconds=120))
        self.app.regulate_car(fresh, {"grid":500, "solar":7000, "battery_discharge":0},
                              0, True, NOW+timedelta(seconds=120), 120,
                              self.states(when=NOW+timedelta(seconds=120)))
        self.box.phase.assert_called_once_with(1, fresh)

    def test_absent_consumers_do_not_block_storage_or_reduce_house_consumption(self):
        from custom_components.eos_energiezentrale.energy.plugins.none import NoWallbox
        self.config.options.update(wallbox_type="none",heat_entity="",car_soc_entity="")
        self.config.wallbox=NoWallbox(self.ha,{})
        self.ha.states.return_value={key:value for key,value in self.states().items() if key not in {"sensor.heat","sensor.soc"}}
        # Consistent sources: the AC balance equals the 4000 W site consumption.
        self.ha.states.return_value["sensor.pv"]=state(4000)
        self.app.set_armed(True)
        self.app.tick(NOW,0)
        result=self.app.snapshot(NOW)
        self.assertEqual(result["features"],{"car":False,"heat":False})
        self.assertEqual(result["live"]["house"],4000)
        self.assertFalse(result["control_waiting"])
        self.assertTrue(result["armed"])
        self.battery.apply.assert_called_once()
        self.eos.set_vehicle_goal.assert_not_called()
        self.box.charge.assert_not_called()
        self.assertEqual(result["plan"]["car"],[])

    def test_configured_but_unavailable_heat_meter_is_not_treated_as_absent(self):
        self.ha.states.return_value.pop("sensor.heat")
        self.app.tick(NOW,0)
        result=self.app.snapshot(NOW)
        self.assertTrue(result["features"]["heat"])
        self.assertIsNone(result["live"]["house"])

    def test_stale_grid_pauses_and_plan_expiry_releases_battery(self):
        self.config.daily = daily_settings({"pv":True}, 20)
        self.app.set_armed(True)
        self.box.read.return_value = wallbox(watts=4140, enabled=True, status="charging")
        self.app.tick(NOW, 0)
        self.box.reset_mock()
        self.battery.reset_mock()
        self.app.tick(NOW+timedelta(hours=1), 3600)
        self.box.pause.assert_called_once()
        self.battery.release.assert_called_once()
        self.box.charge.assert_not_called()

    def test_disarm_stops_writes_even_if_release_fails_and_can_retry(self):
        self.app.armed = self.app.owned = True
        self.ha.states.side_effect = OSError("HA unavailable")
        with self.assertRaises(OSError):
            self.app.set_armed(False)
        self.assertFalse(self.app.armed)
        self.assertTrue(self.app.snapshot(NOW)["release_pending"])
        self.ha.states.side_effect = None
        self.app.set_armed(False)
        self.box.pause.assert_called_once()
        self.battery.release.assert_called_once()
        self.assertFalse(self.app.snapshot(NOW)["release_pending"])

    def test_solar_stops_at_estimated_target_before_vehicle_updates(self):
        self.config.daily = daily_settings({"pv":True, "pv_target_soc":80}, 20)
        self.app.set_armed(True)
        self.app.soc = 79.99
        self.app.soc_time = NOW - timedelta(seconds=10)
        self.app.soc_report = NOW.isoformat()
        self.app.soc_w = 7700
        self.ha.states.return_value = self.states(soc=.79, grid=-500)
        self.box.read.return_value = wallbox(watts=7700, status="charging", enabled=True, amps=11.2)
        self.app.tick(NOW, 0)
        self.assertGreater(self.app.soc, 80)
        self.assertEqual(self.app.live["soc_source"], "estimate")
        self.box.pause.assert_called_once_with(self.box.read.return_value)
        self.box.charge.assert_not_called()

    def test_eos_outage_keeps_valid_battery_plan_but_releases_on_expiry(self):
        self.eos.plan.return_value = {
            "generated_at": NOW.isoformat(),
            "valid_until": (NOW + timedelta(minutes=1)).isoformat(),
            "instructions": [instruction(NOW, "NON_EXPORT")],
        }
        self.app.set_armed(True)
        self.app.tick(NOW, 0)
        self.eos.plan.side_effect = OSError("EOS offline")
        self.battery.reset_mock()
        self.app.tick(NOW + timedelta(seconds=15), 15)
        self.assertEqual(self.battery.apply.call_args.args[0].mode, "block_discharge")
        self.battery.release.assert_not_called()
        self.assertIn("eos", self.app.snapshot(NOW + timedelta(seconds=15))["errors"])
        self.battery.reset_mock()
        self.app.tick(NOW + timedelta(minutes=1), 60)
        self.battery.apply.assert_not_called()
        self.battery.release.assert_called_once()

    def test_unconfirmed_device_command_returns_control_and_does_not_retry_writes(self):
        self.config.daily = daily_settings({"fast": True}, 20)
        self.app.set_armed(True)
        self.box.charge.side_effect = ValueError("Wallbox did not confirm current")
        with (patch("custom_components.eos_energiezentrale.energy.control.controller.datetime") as clock,
              patch("custom_components.eos_energiezentrale.energy.control.controller.monotonic", return_value=0),
              patch.object(self.app.stop_event, "wait", side_effect=lambda _: self.app.stop_event.set())):
            clock.now.return_value = NOW
            self.app.run()
        result = self.app.snapshot(NOW)
        self.assertFalse(result["armed"])
        self.assertIn("runtime", result["errors"])
        self.box.pause.assert_called_once()
        self.battery.release.assert_called_once()
        self.box.charge.reset_mock()
        self.battery.apply.reset_mock()
        self.app.tick(NOW + timedelta(seconds=5), 5)
        self.box.charge.assert_not_called()
        self.battery.apply.assert_not_called()

    def test_a_storage_command_briefly_lacking_confirmation_keeps_control_on(self):
        self.app.set_armed(True)
        self.battery.apply.side_effect = self.battery.release.side_effect = TimeoutError("late answer")
        with (patch("custom_components.eos_energiezentrale.energy.control.controller.datetime") as clock,
              patch("custom_components.eos_energiezentrale.energy.control.controller.monotonic", return_value=0),
              patch.object(self.app.stop_event, "wait", side_effect=lambda _: self.app.stop_event.set())):
            clock.now.return_value = NOW
            self.app.run()
        # The next cycle sends the command again; control is neither paused nor switched off.
        self.assertTrue(self.app.armed)
        self.assertNotIn("runtime", self.app.errors)
        self.assertIsNone(self.app.connection_pause)
        self.assertEqual(self.app.command_retry_since, 0)

    def test_an_unacknowledged_storage_command_is_sent_again_in_the_next_cycle(self):
        # An overloaded SDongle answers one write with a wrong echo (#153); the next
        # cycle of the control loop sends the command again and it is confirmed.
        from custom_components.eos_energiezentrale.energy.plugins._transport.modbus_tcp import ModbusError
        self.app.set_armed(True)
        unacknowledged = ModbusError("Modbus write was not acknowledged", reason="not_acknowledged")
        self.battery.apply.side_effect = [unacknowledged, None]
        self.battery.release.side_effect = [unacknowledged, None]
        cycles = []

        def next_cycle(_):
            # Stop after the second cycle; between them nothing else happens.
            cycles.append(self.app.armed)
            if len(cycles) == 2:
                self.app.stop_event.set()

        with (patch("custom_components.eos_energiezentrale.energy.control.controller.datetime") as clock,
              patch("custom_components.eos_energiezentrale.energy.control.controller.monotonic", return_value=0),
              patch.object(self.app.stop_event, "wait", side_effect=next_cycle),
              patch.object(self.app, "remember_control") as remember):
            clock.now.return_value = NOW
            self.app.run()
        sent = self.battery.apply.call_count + self.battery.release.call_count
        self.assertEqual(sent, 2)
        # Control stayed on through both cycles and was never switched off or persisted off.
        self.assertEqual(cycles, [True, True])
        self.assertTrue(self.app.armed)
        self.assertNotIn("runtime", self.app.errors)
        self.assertIsNone(self.app.failed_command)
        self.assertIsNone(self.app.command_retry_since)
        remember.assert_not_called()

    def test_storage_refusing_grid_charge_holds_its_charge_and_control_stays_on(self):
        # "Charge from grid" is off in the inverter (#153): EOS plans a grid charge, the
        # storage refuses it before any write. Control keeps running, holds the charge
        # (no discharge) and warns; a grid charge accepted later clears the warning.
        from custom_components.eos_energiezentrale.energy.sdk import GridChargeUnavailable
        from custom_components.eos_energiezentrale.energy.views.status import view_state
        self.app.set_armed(True)
        self.eos.plan.return_value = {"generated_at": NOW.isoformat(),
            "instructions": [instruction(NOW - timedelta(minutes=5), "FORCED_CHARGE", 1)]}
        self.battery.apply.side_effect = [GridChargeUnavailable(), None, GridChargeUnavailable(), None, None]
        cycles = []

        def next_cycle(_):
            cycles.append(self.app.armed)
            if len(cycles) == 2:
                self.app.stop_event.set()

        with (patch("custom_components.eos_energiezentrale.energy.control.controller.datetime") as clock,
              patch("custom_components.eos_energiezentrale.energy.control.controller.monotonic", return_value=0),
              patch.object(self.app.stop_event, "wait", side_effect=next_cycle),
              patch.object(self.app, "remember_control") as remember):
            clock.now.return_value = NOW
            self.app.run()
        modes = [call.args[0].mode for call in self.battery.apply.call_args_list]
        self.assertEqual(modes, ["grid_charge", "block_discharge"] * 2)
        held = self.battery.apply.call_args_list[1].args[0]
        self.assertEqual((held.discharge_w, held.charge_w),
                         (0, self.battery.apply.call_args_list[0].args[0].charge_w))
        self.assertEqual(cycles, [True, True])
        self.assertTrue(self.app.armed)
        remember.assert_not_called()
        self.assertNotIn("runtime", self.app.errors)
        self.assertEqual(self.app.live["battery_control"], "block_discharge")
        notice, = [row for row in view_state(self.app.snapshot(NOW), NOW)["notices"]
                   if row["id"] == "system/battery_grid_charge"]
        self.assertEqual((notice["severity"], notice["message"], notice["details"]["reason"]),
                         ("warning", "notice.battery_grid_charge", "grid_charge_disabled"))
        # The inverter accepts grid charging again: the plan is followed and the warning ends.
        self.ha.states.return_value = self.states()
        self.app.tick(NOW, 0)
        self.assertEqual(self.battery.apply.call_args.args[0].mode, "grid_charge")
        self.assertNotIn("battery_grid_charge", self.app.errors)

    def test_refused_grid_charge_frees_its_reserved_import(self):
        # The grid limit reserves a grid charge before it is sent (storage_power.sending).
        # A storage that refuses it holds instead, so the reserved import is free again;
        # an accepted grid charge keeps it.
        from custom_components.eos_energiezentrale.energy.sdk import GridChargeUnavailable
        self.app.set_armed(True)
        self.eos.plan.return_value = {"generated_at": NOW.isoformat(),
            "instructions": [instruction(NOW - timedelta(minutes=5), "FORCED_CHARGE", 1)]}
        self.battery.apply.side_effect = [GridChargeUnavailable(), None]
        reserved = []
        sending = self.app.storage_power.sending

        def spy(command, *args, **kwargs):
            sending(command, *args, **kwargs)
            reserved.append(self.app.storage_power.charge_w)

        with patch.object(self.app.storage_power, "sending", side_effect=spy):
            self.app.tick(NOW, 0)
        self.assertGreater(reserved[0], 0)
        self.assertEqual(self.app.storage_power.charge_w, 0)
        self.battery.apply.side_effect = None
        self.app.tick(NOW, 0)
        self.assertEqual(self.battery.apply.call_args.args[0].mode, "grid_charge")
        self.assertGreater(self.app.storage_power.charge_w, 0)

    def test_storage_refusing_another_command_still_switches_control_off(self):
        # Only a planned grid charge has a safe replacement; any other refused command
        # keeps the previous behaviour.
        from custom_components.eos_energiezentrale.energy.sdk import GridChargeUnavailable
        self.app.set_armed(True)
        self.battery.apply.side_effect = GridChargeUnavailable()
        self.eos.plan.return_value = self.plan()
        with self.assertRaises(GridChargeUnavailable):
            self.app.tick(NOW, 0)
        self.assertNotIn("battery_grid_charge", self.app.errors)

    def test_malformed_forecast_keeps_live_metering_available(self):
        self.eos.solution.return_value = {"start_solution_datetime": NOW.isoformat(),
                                          "interval_seconds": 900, "parameters": "invalid"}
        self.app.tick(NOW, 0)
        result = self.app.snapshot(NOW)
        self.assertEqual(result["live"]["solar"], 7000)
        self.assertEqual(self.app.forecast, [])
        self.assertEqual(result['vehicle_forecast_source'], 'constant')
        self.assertEqual({row['car_soc'] for row in result['forecast']}, {40})
        self.assertTrue(all(set(row)=={'time','end','car_soc'} for row in result['forecast']))
        self.assertNotIn("forecast", result["errors"])
        self.assertIn("forecast", self.app.snapshot(NOW + timedelta(minutes=5))["errors"])

    def test_failed_emergency_release_leaves_control_off_and_marks_release_pending(self):
        self.config.daily = daily_settings({"fast": True}, 20)
        self.app.set_armed(True)
        self.box.charge.side_effect = OSError("Connection lost while setting current")
        self.box.pause.side_effect = OSError("Charger still offline")
        with (patch("custom_components.eos_energiezentrale.energy.control.controller.datetime") as clock,
              patch("custom_components.eos_energiezentrale.energy.control.controller.monotonic", return_value=0),
              patch.object(self.app.stop_event, "wait", side_effect=lambda _: self.app.stop_event.set())):
            clock.now.return_value = NOW
            self.app.run()
        result = self.app.snapshot(NOW)
        self.assertFalse(result["armed"])
        self.assertTrue(result["release_pending"])
        self.assertIn("release", result["errors"])
        self.battery.release.assert_called_once()

    def test_unrelated_old_entities_do_not_interrupt_active_charging(self):
        self.config.daily = daily_settings({"fast": True}, 20)
        self.app.set_armed(True)
        self.ha.states.return_value = {**self.states(), "automation.eos_auto_laderegler": {"state": "on"}}
        self.app.tick(NOW, 0)
        result = self.app.snapshot(NOW)
        self.assertTrue(result["armed"])
        self.box.charge.assert_called_once()
        self.box.pause.assert_not_called()

    def test_slow_heat_meter_keeps_marked_overview_estimate_without_fresh_history(self):
        states = self.states(grid=0)
        states["sensor.house"] = state(574.1381)
        states["sensor.pv"] = state(574.1381)
        states["sensor.heat"] = state(29.8753452301025, when=NOW-timedelta(seconds=390))
        self.ha.states.return_value = states
        self.box.read.return_value = wallbox(watts=1.072)
        self.app.tick(NOW, 0)
        result = self.app.snapshot(NOW)
        self.assertIsNone(result["live"]["heat"])
        self.assertIsNone(result["live"]["house"])
        self.assertEqual(result["display"]["heat"], {"value":29.8753452301025, "age_s":390})
        estimate = result["display"]["house"]
        self.assertAlmostEqual(estimate["value"], 543.1907547698975)
        self.assertTrue(estimate["estimated"])
        history = self.app.history.read(NOW)[0]
        self.assertIsNone(history["heat"])
        self.assertIsNone(history["house"])
        self.ha.states.return_value = {**states, "sensor.heat":state(30, when=NOW+timedelta(seconds=5))}
        self.app.tick(NOW+timedelta(seconds=5), 5)
        self.assertEqual(self.app.snapshot(NOW+timedelta(seconds=5))["display"], {})

    def test_unavailable_heat_meter_does_not_become_zero_or_estimated_house(self):
        states = self.states()
        states["sensor.heat"] = state("unavailable")
        self.ha.states.return_value = states
        self.app.tick(NOW, 0)
        result = self.app.snapshot(NOW)
        self.assertIsNone(result["live"]["house"])
        self.assertEqual(result["display"], {})

    def test_held_grid_value_is_visible_but_never_used_for_pv_charging_or_history(self):
        self.config.daily=daily_settings({"pv":True},20)
        self.app.set_armed(True)
        self.app.tick(NOW,0)
        states=self.states(when=NOW+timedelta(seconds=60))
        states["sensor.grid"]=state("unavailable",when=NOW+timedelta(seconds=60))
        self.ha.states.return_value=states
        self.box.read.return_value=wallbox(watts=4140,enabled=True,status="charging")
        self.box.reset_mock()
        self.app.tick(NOW+timedelta(seconds=60),60)
        result=self.app.snapshot(NOW+timedelta(seconds=60))
        self.assertIsNone(result["live"]["grid"])
        self.assertEqual(result["display"]["grid"],{"value":0,"age_s":60})
        self.box.pause.assert_called_once()
        self.box.charge.assert_not_called()
        self.assertIsNone(self.app.history.read(NOW+timedelta(seconds=60))[-1]["grid"])

    def test_daily_storage_limits_override_commissioning_values_in_real_commands(self):
        self.config.daily = daily_settings({"battery_min_soc":40,"battery_max_soc":80},20)
        self.eos.plan.return_value = {"generated_at":NOW.isoformat(),
                                     "instructions":[instruction(NOW,"SELF_CONSUMPTION")]}
        self.app.set_armed(True)
        self.battery.read.return_value = BatteryReading(35,0,0)
        self.app.tick(NOW,0)
        self.assertEqual(self.battery.apply.call_args.args[0],BatteryCommand("limits",4760,0))
        self.battery.read.return_value = BatteryReading(85,0,0)
        self.app.tick(NOW+timedelta(seconds=5),5)
        self.assertEqual(self.battery.apply.call_args.args[0],BatteryCommand("limits",0,4760))


class DataAndConfigurationRequirements(unittest.TestCase):
    def test_nrgkick_cannot_enable_with_unconfirmed_current(self):
        ha = Mock()
        driver = NRGkick(ha, {})
        with patch("custom_components.eos_energiezentrale.energy.sdk.entity_wallbox.confirmed_state", side_effect=ValueError("No acknowledgement")):
            with self.assertRaises(ValueError):
                driver.charge(6.2, wallbox(phases=1))
        ha.set.assert_called_once_with(driver.ids["current"], 6.2)

    def test_nrgkick_rejects_unconfirmed_phase_change(self):
        ha = Mock()
        driver = NRGkick(ha, {})
        connected = wallbox(phases=1)
        self.assertFalse(driver.phase(3, connected))
        self.assertFalse(driver.phase(3, replace(connected, sample=NOW + timedelta(seconds=5))))
        with self.assertRaises(ValueError):
            driver.phase(3, replace(connected, sample=NOW + timedelta(seconds=51)))
        self.assertNotIn((driver.ids["enable"], True), [call.args for call in ha.set.call_args_list])

    def test_fronius_refuses_unconfirmed_mode_before_setting_power(self):
        ha = Mock()
        driver = Fronius(ha, {})
        selector = driver.ids["mode"]
        ha.state.return_value = {"state":"Auto"}
        with patch("custom_components.eos_energiezentrale.energy.sdk.device_io.monotonic", side_effect=iter(range(0, 30, 6))):
            with self.assertRaises(ValueError):
                driver.apply(BatteryCommand("grid_charge", charge_w=3000), {selector: {"state":"Auto"}})
        ha.set.assert_called_once_with(selector, "Charge from Grid")

    def test_daily_settings_persist_except_fast_charge(self):
        with temporary_project_directory() as directory:
            ha = Mock()
            config = Configuration(OPTIONS, ha, directory)
            config.update({"pv":True, "fast":True, "reserve_w":30, "regulation_interval_s":25})
            self.assertTrue(config.daily["fast"])
            reloaded = Configuration(OPTIONS, ha, directory)
            self.assertFalse(reloaded.daily["fast"])
            self.assertTrue(reloaded.daily["pv"])
            self.assertEqual((reloaded.daily["reserve_w"], reloaded.daily["regulation_interval_s"]), (30,25))
            with self.assertRaises(ValueError):
                config.update({"fast": "on"})
            self.assertEqual(json.loads(config.file.read_text(encoding="utf-8")), reloaded.daily)

    def test_driver_overrides_and_unknown_types_are_validated(self):
        with temporary_project_directory() as directory:
            options = {**OPTIONS, "wallbox_parameters":'{"enable":"switch.other"}',
                       "battery_parameters":'{"mode":"select.other"}'}
            config = Configuration(options, Mock(), directory)
            self.assertIsInstance(config.battery, Fronius)
            self.assertIsInstance(config.wallbox, NRGkick)
            self.assertEqual(config.wallbox.ids["enable"], "switch.other")
            self.assertEqual(config.battery.ids["mode"], "select.other")
            with self.assertRaises(ValueError):
                Configuration({**OPTIONS, "battery_type":"unregistered"}, Mock(), directory)

    def test_influx_respects_measurement_units_and_rejects_unsafe_entity(self):
        client = Influx("http://influx:8086", "homeassistant", "reader", "secret")
        with patch("custom_components.eos_energiezentrale.energy.adapters.influx.request", side_effect=[{"results":[{}]},
                   {"results":[{"series":[{"values":[[NOW.isoformat(),1.5],[NOW.isoformat(),None]]}]}]}]) as http:
            self.assertEqual(client.history("sensor.power",[("W",1),("kW",1000)]), [[NOW.isoformat(),1500]])
            query = parse_qs(urlsplit(http.call_args.args[0]).query)
            self.assertIn('FROM "kW"', query["q"][0])
            self.assertEqual(query["db"],["homeassistant"])
            self.assertNotIn("secret", http.call_args.args[0])
            self.assertEqual(client.history("sensor.power' OR true",[("W",1)]),[])
            self.assertEqual(http.call_count,2)

    def test_influx_history_aligns_consumers_and_preserves_gaps(self):
        stamps = [NOW.isoformat(), (NOW + timedelta(minutes=5)).isoformat()]
        with temporary_project_directory() as directory:
            config = Configuration({**OPTIONS, "influx_url":"http://influx:8086"}, Mock(), directory)
            samples = {
                "house": [5050, 5200], "heat": [1300, None],
                config.wallbox.ids["power"].split(".")[1]: [2800, 3000],
                config.battery.ids["charge_power"].split(".")[1]: [0, 300],
                config.battery.ids["discharge_power"].split(".")[1]: [800, None],
                "soc": [.45, None],
            }

            def respond(url, **kwargs):
                query = parse_qs(urlsplit(url).query)["q"][0]
                entity = query.split('"entity_id"=\'')[1].split("'")[0]
                return {"results":[{"series":[{"values":list(zip(stamps, samples[entity]))}]}]} if entity in samples else {"results":[{}]}

            with patch("custom_components.eos_energiezentrale.energy.adapters.influx.request", side_effect=respond):
                first, second = influx_series(config)
        self.assertEqual((first["house"], first["battery"], first["car_soc"]), (950, -800, 45))
        self.assertEqual(second["house_total"], 5200)
        self.assertIsNone(second["house"])
        self.assertIsNone(second.get("battery"))

    def test_pv_forecast_retains_available_energy_beyond_the_chart_day(self):
        solution = {"start_solution_datetime": NOW.isoformat(), "interval_seconds": 3600,
                    "parameters": {"ems": {"pv_forecast_wh": [1000] * 60}}, "result": {}}
        rows = forecast_rows(solution, NOW)
        self.assertEqual(len(rows), 60)
        self.assertEqual(sum(row["solar"] for row in rows), 60000)
        self.assertEqual(rows[-1]["end"], (NOW + timedelta(hours=60)).isoformat())

    def test_forecast_signed_power_and_units_with_missing_values(self):
        solution = {"start_solution_datetime":NOW.isoformat(), "interval_seconds":900,
                    "parameters":{"ems":{"pv_forecast_wh":[1500,None], "total_load":[750,800]},
                                  "pv_battery":{"capacity_wh":10000,"charging_efficiency":.9,"discharging_efficiency":.9},
                                  "ev":{"capacity_wh":77000,"charging_efficiency":.9}},
                    "result":{"battery_soc_per_hour":[60,55],"ev_soc_per_hour":[40,42],
                              "grid_consumption_wh_per_hour":[100],"grid_feed_in_wh_per_hour":[400]}}
        first, second = forecast_rows(solution,NOW)
        self.assertEqual((first["solar"],first["house_total"],first["grid"],first["battery"]), (6000,3000,-1200,-1800))
        self.assertAlmostEqual(first["car"],6844.444444,places=5)
        self.assertIsNone(second["solar"])
        self.assertIsNone(second["battery"])
        self.assertNotIn("heat", first)

    def test_unchanged_eos_goal_avoids_write_and_unconfirmed_goal_is_rejected(self):
        eos = EOS("http://eos:8503")
        vehicle = {"min_soc_percentage":80, "max_soc_percentage":80, "min_soc_deadline_datetime":NOW.isoformat()}
        response = {"devices":{"electric_vehicles":{"ev1":vehicle}}}
        with patch("custom_components.eos_energiezentrale.energy.adapters.eos_api.request", return_value=response) as http:
            eos.set_vehicle_goal("ev1",80,NOW)
            http.assert_called_once()
        with patch("custom_components.eos_energiezentrale.energy.adapters.eos_api.request", return_value=response):
            with self.assertRaises(ValueError):
                eos.set_vehicle_goal("ev1",70,NOW)

    def test_departure_handles_nonexistent_local_time(self):
        sunday = daily_settings({"schedule":"weekly","weekdays":[6],"departure_time":"02:30"}, 20)
        now = NOW.replace(month=3, day=28)
        departure = next_departure(sunday, now, ZoneInfo("Europe/Berlin"))
        self.assertEqual(departure.isoformat(), "2026-03-29T03:30:00+02:00")



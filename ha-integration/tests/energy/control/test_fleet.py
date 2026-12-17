"""Fleet requirements: distinct resources, shared budgets and independent settings."""
from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
import json
from unittest.mock import Mock

import pytest

from custom_components.eos_energiezentrale.energy.sdk.contracts import Measurement
from custom_components.eos_energiezentrale.energy.control.fleet import (
    create_controller, reserved_grid, vehicle_options,
)
from custom_components.eos_energiezentrale.flow.validation import validate_options

from helpers.common import DEFAULTS, instruction, NOW, temporary_project_directory
from helpers.controller import definitions, FleetCase, LocalHA


class FleetRequirements(FleetCase):
    def test_the_shared_battery_and_every_vehicle_reach_the_eos_measurement_store_once(self):
        app,_,_,_=self.setup_fleet()
        keys=["battery1-soc-factor","battery1-charge-power-w","battery1-discharge-power-w",
              "ev1-soc-factor","ev1-charge-power-w","ev2-soc-factor","ev2-charge-power-w"]
        writes=[]
        for _,controller,_ in app.controllers:
            controller.config.eos.measurement_keys=Mock(return_value=frozenset(keys))
            controller.config.eos.put_measurement=Mock(side_effect=lambda key,value,when:writes.append((key,value)))
        app.tick(NOW,0)
        sent=dict(writes)
        # Without the battery SoC EOS plans from 0 % and holds the battery (Issue #33).
        self.assertEqual(sent["battery1-soc-factor"],.6)
        self.assertEqual(sorted(sent),sorted(keys))
        self.assertEqual(len(writes),len(keys))

    def test_eos_price_is_shared_by_all_vehicles_and_their_persisted_history(self):
        app, _, _, _ = self.setup_fleet()
        for _, child, _ in app.controllers:
            child.config.options['price_entity'] = ''
        app.external_eos_polling = True
        app.apply_eos_prices([{'time': NOW.isoformat(), 'end': (NOW + timedelta(hours=1)).isoformat(), 'price_ct': 31.25}], NOW)
        app.tick(NOW, 0)
        assert app.live['price'] == 31.25
        assert app.history.read(NOW)[-1]['price'] == 31.25
        for snapshot in app.vehicle_snapshots:
            assert snapshot['live']['price'] == 31.25
            assert snapshot['source_configuration']['sources']['price']['available']
            assert snapshot['source_configuration']['sources']['price']['source']['type'] == 'eos'
        for _, child, _ in app.controllers:
            if child is not app:
                assert child.history.read(NOW)[-1]['price'] == 31.25
        app.config.eos.electricity_prices.assert_not_called()
        app.eos_prices.clear()
        app.tick(NOW + timedelta(seconds=5), 5)
        assert all(row['live']['price'] is None for row in app.vehicle_snapshots)

    def test_duplicate_wallbox_or_eos_resource_is_rejected(self):
        for key in ("resource","wallbox_parameters"):
            rows=definitions()
            rows[1][key]=rows[0][key]
            with self.subTest(key=key),self.assertRaises(ValueError):
                validate_options({**DEFAULTS,"vehicles":json.dumps(rows)})

    def test_new_secondary_goal_updates_planning_status_before_next_device_poll(self):
        app,_,_,_=self.setup_fleet()
        app.tick(NOW,0)
        app.armed = True
        second = app.controllers[1][1]
        second.armed = True
        app.change_vehicle_settings("second",{"schedule":"once", "departure":(NOW+timedelta(hours=3)).isoformat()})
        snapshot = app.snapshot(NOW)
        self.assertIsNone(snapshot["vehicles"][0]["vehicle_planning"])
        self.assertEqual(snapshot["vehicles"][1]["vehicle_planning"], "goal_pending")
        self.assertIsNone(app.vehicle_snapshots[1]["vehicle_planning"])

    def test_active_vehicle_list_replaces_unused_legacy_resource_for_json_and_decoded_options(self):
        rows=definitions()
        # Without a vehicle list the legacy resource is used and must be a valid EOS name.
        with self.assertRaisesRegex(ValueError,'vehicle resource'):
            validate_options({**DEFAULTS,'vehicles':'[]','vehicle_resource':'unused/resource'})
        for raw in (rows,json.dumps(rows)):
            with self.subTest(serialized=isinstance(raw,str)):
                self.assertIsNone(validate_options({**DEFAULTS,'vehicles':raw,'vehicle_resource':'unused/resource'}))

    def test_pending_increases_are_reserved_but_unconfirmed_reductions_are_not_spent(self):
        self.assertEqual(reserved_grid(-6000,{"a":0,"b":0},{"a":3680},"b"),-2320)
        self.assertEqual(reserved_grid(-1000,{"a":3000,"b":0},{"a":0},"b"),-1000)
        self.assertEqual(reserved_grid(-1000,{"a":3000},{"a":3680},"a"),-1000)

    def test_two_pv_chargers_share_surplus_even_before_their_power_meters_catch_up(self):
        app,ha,_,_=self.setup_fleet()
        for key,_,_ in app.controllers:
            app.change_vehicle_settings(key,{"pv":True,"phase_auto":False})
        app.set_armed(True)
        app.tick(NOW,0)
        app.tick(NOW+timedelta(seconds=20),20)
        self.assertGreater(app.targets["first"],0)
        self.assertGreater(app.targets["second"],0)
        self.assertLessEqual(sum(app.targets.values()),6000)
        # Meter values intentionally remain zero after both commands.
        app.tick(NOW+timedelta(seconds=25),25)
        self.assertLessEqual(sum(app.targets.values()),6000)
        self.assertEqual(len(app.snapshot(NOW)["vehicles"]),2)
        app.battery_driver.apply.assert_called()

    def test_plugin_grid_meter_keeps_shared_reservations_without_a_grid_sensor(self):
        app,ha,_,_=self.setup_fleet()
        for key,child,_ in app.controllers:
            child.config.options['grid_entity']=''
            app.change_vehicle_settings(key,{"pv":True,"phase_auto":False})
        driver=app.battery_driver
        driver.measurement_keys=driver.measurement_keys+('grid',)
        original_read=driver.read
        driver.read=lambda rows,now:replace(original_read(rows,now),measurements={'grid':Measurement(-6000,now)})
        app.set_armed(True)
        for clock in (0,20,25):
            app.tick(NOW+timedelta(seconds=clock),clock)
        self.assertGreater(app.targets['first'],0)
        self.assertGreater(app.targets['second'],0)
        self.assertLessEqual(sum(app.targets.values()),6000)
        self.assertEqual(app.live['grid'],-6000)
        self.assertEqual(app.snapshot(NOW)['source_configuration']['sources']['grid']['source']['type'],'plugin')
        ha.rows['sensor.second_power']['state']='unavailable'
        held=dict(app.targets)
        # A released charger briefly without power keeps its command and reservation.
        app.tick(NOW+timedelta(seconds=35),35)
        self.assertEqual(app.targets['second'],held['second'])
        self.assertTrue(all(ha.rows[proxy.ids['enable']]['state']=='on' for _,_,proxy in app.controllers))
        # Lasting beyond the wallbox hold, all chargers stop as before.
        for row in ha.rows.values():
            row.update(last_reported=(NOW+timedelta(seconds=146)).isoformat(),last_updated=(NOW+timedelta(seconds=146)).isoformat())
        app.tick(NOW+timedelta(seconds=146),146)
        self.assertTrue(all(target==0 for target in app.targets.values()))
        self.assertTrue(all(ha.rows[proxy.ids['enable']]['state']=='off' for _,_,proxy in app.controllers))
        self.assertTrue(app.snapshot(NOW)['source_configuration']['sources']['grid']['available'])

    def test_vehicle_soc_from_plugins_is_never_shared_between_vehicles(self):
        app,_,_,_=self.setup_fleet()
        for index,(_,child,_) in enumerate(app.controllers):
            child.config.options['car_soc_entity']=''
            box=child.config.wallbox
            box.measurement_keys=box.measurement_keys+('car_soc',)
            original=box.read
            percent=40+index*20
            box.read=lambda rows,now,original=original,percent=percent:replace(
                original(rows,now),measurements={'car_soc':Measurement(percent,now)})
        app.tick(NOW,0)
        self.assertEqual([item['live']['car_soc'] for item in app.snapshot(NOW)['vehicles']],[40,60])
        self.assertIsNone(app.live['car_soc'])

    def test_settings_and_soc_are_independent_and_survive_restart(self):
        app,ha,opts,directory=self.setup_fleet()
        app.change_vehicle_settings("first",{"target_soc":70})
        app.change_vehicle_settings("second",{"target_soc":90})
        ha.rows["sensor.soc_second"]["state"]="0.6"
        app.tick(NOW,0)
        vehicles=app.snapshot(NOW)["vehicles"]
        self.assertEqual([v["live"]["car_soc"] for v in vehicles],[40,60])
        self.assertEqual([v["settings"]["target_soc"] for v in vehicles],[70,90])
        restored=create_controller(ha,opts,directory)
        self.assertEqual([child.config.daily["target_soc"] for _,child,_ in restored.controllers],[70,90])
        with self.assertRaises(ValueError):
            app.change_vehicle_settings("missing",{"target_soc":50})

    def test_multiple_goals_stay_with_vehicle_and_general_calendar_is_shared(self):
        app,ha,opts,directory=self.setup_fleet()
        def goal(identity, target):
            return {'id':identity,'schedule':'once','target_soc':target,
                    'departure':(NOW+timedelta(hours=4)).isoformat()}
        app.change_vehicle_settings('first',{'charge_plans':[goal('work',65)]})
        app.change_vehicle_settings('second',{'charge_plans':[goal('trip',90)]})
        app.config.update({**app.config.daily,'holiday_state':'BY','holiday_locality':'augsburg','reserve_w':100})
        app.share_general_settings()
        app.persist_primary_settings()
        self.assertEqual([child.goal_target(NOW) for _,child,_ in app.controllers],[65,90])
        for _,child,_ in app.controllers:
            self.assertEqual(child.config.daily['holiday_locality'],'augsburg')
            self.assertEqual(child.config.daily['reserve_w'],100)
        restored=create_controller(ha,opts,directory)
        self.assertEqual([child.goal_target(NOW) for _,child,_ in restored.controllers],[65,90])
        app.tick(NOW,0)
        payload=app.snapshot(NOW)['vehicles']
        self.assertEqual([row['charge_target_soc'] for row in payload],[65,90])
        self.assertEqual([row['charge_goal_active'] for row in payload],[True,True])
        self.assertEqual([row['charge_plan_view'][0]['id'] for row in payload],['work','trip'])

    def test_shared_pv_gap_defers_warning_and_keeps_only_display_value(self):
        from custom_components.eos_energiezentrale.energy.views.status import view_state
        app,ha,opts,_=self.setup_fleet()
        ha.rows[opts['pv_entity']]['state']='2'
        app.tick(NOW,0)
        now=NOW+timedelta(minutes=1)
        for row in ha.rows.values():
            row['last_reported']=row['last_updated']=now.isoformat()
        ha.rows[opts['pv_entity']]['state']='unavailable'
        app.tick(now,60)
        result=app.snapshot(now)
        self.assertIsNone(result['live']['solar'])
        self.assertEqual(result['display']['solar'],{'value':2,'age_s':60})
        self.assertFalse(any('solar' in row.get('measurements',[]) for row in view_state(result,now)['notices']))
        self.assertFalse(result['source_configuration']['sources']['solar']['available'])
        for vehicle in result['vehicles']:
            self.assertIn('warning_after',vehicle['source_configuration']['sources']['solar'])

    def test_house_subtracts_all_vehicle_measurements_once(self):
        app,ha,opts,_=self.setup_fleet()
        ha.rows[opts["house_entity"]]["state"]="5000"
        # Consistent sources: 7500 W PV and 2500 W export leave 5000 W site consumption.
        ha.rows[opts["grid_entity"]]["state"]="-2500"
        ha.rows["sensor.first_power"]["state"]="1000"
        ha.rows["sensor.second_power"]["state"]="2000"
        app.tick(NOW,0)
        self.assertEqual(app.live["house"],2000)
        self.assertEqual(app.live["car"],3000)
        # Accounting receives the balanced split per vehicle on the real (not reserved) grid meter.
        consumers=app.live["balance"]["consumers"]
        self.assertEqual((consumers["house"],consumers["car/first"],consumers["car/second"]),(2000,1000,2000))
        self.assertEqual(app.live["house_total"],5000)

    def test_disarm_attempts_every_charger_and_releases_storage(self):
        app,ha,_,_=self.setup_fleet()
        app.set_armed(True)
        app.owned=True
        for row in definitions():
            ha.rows[row["wallbox_parameters"]["enable"]]["state"]="on"
        app.set_armed(False)
        switches={entity for entity,value in ha.writes if value is False}
        self.assertEqual(switches,{"switch.first_enabled","switch.second_enabled"})
        app.battery_driver.release.assert_called_once()

    def test_grid_plans_share_connection_headroom(self):
        app,ha,opts,_=self.setup_fleet()
        ha.rows[opts["grid_entity"]]["state"]="12000"
        plan={"generated_at":NOW.isoformat(),"instructions":[instruction(NOW,"NON_EXPORT")]+[
            {**instruction(NOW,"GRID_SUPPORT_IMPORT"),"resource_id":row["resource"]} for row in definitions()]}
        app.config.eos.plan.return_value=plan
        for _,child,_ in app.controllers:
            child.sync_goal=Mock(return_value=True)
            child.goal_at=NOW-timedelta(minutes=3)
            child.config.daily["phase_auto"]=False
        app.set_armed(True)
        app.tick(NOW,0)
        self.assertLessEqual(sum(app.targets.values()),opts["grid_limit_w"]-12000)
        self.assertGreater(sum(app.targets.values()),0)

    def test_reordering_vehicle_list_keeps_settings_bound_to_vehicle_identity(self):
        app,ha,opts,directory=self.setup_fleet()
        app.change_vehicle_settings("first",{"target_soc":70})
        app.change_vehicle_settings("second",{"target_soc":90})
        opts["vehicles"]=json.dumps(list(reversed(definitions())))
        restored=create_controller(ha,opts,directory)
        self.assertEqual({key:child.config.daily["target_soc"] for key,child,_ in restored.controllers},{"first":70,"second":90})

    def test_invalid_vehicle_settings_do_not_partially_save(self):
        app,_,_,_=self.setup_fleet()
        before=[deepcopy(child.config.daily) for _,child,_ in app.controllers]
        with self.assertRaises(ValueError):
            app.change_vehicle_settings("second",{"target_soc":70,"battery_min_soc":100})
        self.assertEqual([child.config.daily for _,child,_ in app.controllers],before)

    def test_release_failure_of_one_charger_does_not_prevent_attempts_for_the_others(self):
        app,ha,_,_=self.setup_fleet()
        for row in definitions():
            ha.rows[row["wallbox_parameters"]["enable"]]["state"]="on"
        original_set=ha.set
        def fail_first(entity,value):
            if entity=="switch.first_enabled":
                raise OSError("charger offline")
            return original_set(entity,value)
        ha.set=fail_first
        app.set_armed(True)  # Release acts on the enabled control areas.
        with self.assertRaises(OSError):
            app.release(ha.states(),NOW)
        self.assertIn(("switch.second_enabled",False),ha.writes)
        app.battery_driver.release.assert_called_once()

    def test_each_vehicle_updates_its_own_eos_goal(self):
        app,_,_,_=self.setup_fleet()
        deadline=NOW+timedelta(hours=4)
        for index,(identity,child,_) in enumerate(app.controllers):
            if child is not app:
                child.config.eos=Mock()
            app.change_vehicle_settings(identity,{"schedule":"once","departure":deadline.isoformat(),"target_soc":70+index*20})
        app.set_armed(True)
        app.tick(NOW,0)
        for index,(_,child,_) in enumerate(app.controllers):
            child.config.eos.set_vehicle_goal.assert_called_once_with("ev"+str(index+1),70+index*20,deadline)

    def test_vehicle_histories_remain_distinct_when_aggregate_power_is_written(self):
        app,ha,_,_=self.setup_fleet()
        ha.rows["sensor.first_power"]["state"]="1000"
        ha.rows["sensor.second_power"]["state"]="2000"
        app.tick(NOW,0)
        histories=app.vehicle_histories(NOW)
        self.assertEqual(histories["first"][-1]["car"],1000)
        self.assertEqual(histories["second"][-1]["car"],2000)
        self.assertEqual(app.history.read(NOW)[-1]["car"],3000)
        self.assertNotIn("history",app.snapshot(NOW)["vehicles"][0])

    def test_retained_fleet_power_sums_all_chargers_without_filling_live_measurements(self):
        app,ha,opts,_=self.setup_fleet()
        ha.rows[opts["house_entity"]]["state"]="5000"
        # Consistent sources: 7500 W PV and 2500 W export leave 5000 W site consumption.
        ha.rows[opts["grid_entity"]]["state"]="-2500"
        ha.rows["sensor.first_power"]["state"]="1000"
        ha.rows["sensor.second_power"]["state"]="2000"
        app.tick(NOW,0)
        ha.rows["sensor.first_power"]["state"]="unavailable"
        ha.rows["sensor.second_power"]["state"]="unavailable"
        app.tick(NOW+timedelta(seconds=30),30)
        result=app.snapshot(NOW+timedelta(seconds=30))
        self.assertIsNone(result["live"]["car"])
        self.assertEqual(result["display"]["car"]["value"],3000)
        self.assertEqual(result["display"]["house"]["value"],2000)

    def test_every_vehicle_leaves_room_for_an_appliance_about_to_start(self):
        app,_,_,_=self.setup_fleet()
        app.appliance_reserve_w=3000
        app.tick(NOW,0)
        self.assertEqual([child.import_limit() for _,child,_ in app.controllers],
                         [app.config.options['grid_limit_w']-3000]*len(app.controllers))

    def test_missing_second_vehicle_plan_keeps_only_its_own_last_instruction_for_grace(self):
        app,_,_,_=self.setup_fleet()
        app.tick(NOW,0)
        later=NOW+timedelta(seconds=15)
        app.config.eos.plan.return_value={"generated_at":later.isoformat(),"instructions":[
            instruction(later,"NON_EXPORT"),{**instruction(later,"IDLE"),"resource_id":"ev1"}]}
        app.tick(later,15)
        self.assertEqual(app.order_for("ev1",later).mode,"IDLE")
        second=app.controllers[1][1]
        self.assertEqual(second.order_for("ev2",later).mode,"NON_EXPORT")
        self.assertIsNone(second.order_for("ev2",NOW+timedelta(seconds=315)))


def test_restored_fleet_intent_owns_every_wallbox_and_explicit_off_releases_all():
    case = FleetRequirements()
    try:
        directory = case.enterContext(temporary_project_directory())
        opts = {**DEFAULTS, "vehicles":json.dumps(definitions()), "heat_entity":"", "phase_wait_s":10}
        ha = LocalHA(opts)
        create_controller(ha, opts, directory).set_armed(True)
        app = create_controller(ha, opts, directory)
        assert app.armed and all(child.owned for _, child, _ in app.controllers)
        app.battery_driver.release = Mock()
        pauses = []
        for _, child, _ in app.controllers:
            child.config.wallbox.pause = Mock(side_effect=lambda state, child=child: pauses.append(child))
        app.set_armed(False)
        app.battery_driver.release.assert_called_once()
        assert pauses == [child for _, child, _ in app.controllers]
        assert not any(child.owned for _, child, _ in app.controllers)
    finally:
        case.doCleanups()


def test_waiting_primary_vehicle_never_releases_a_vehicle_that_already_regulates():
    case = FleetRequirements()
    try:
        directory = case.enterContext(temporary_project_directory())
        opts = {**DEFAULTS, "vehicles":json.dumps(definitions()), "heat_entity":"", "phase_wait_s":10}
        ha = LocalHA(opts)
        create_controller(ha, opts, directory).set_armed(True)
        app = create_controller(ha, opts, directory)
        app.config.eos = Mock()
        app.config.eos.plan.return_value = {"generated_at":NOW.isoformat(),"instructions":[instruction(NOW,"NON_EXPORT")]+[
            {**instruction(NOW,"NON_EXPORT"),"resource_id":row["resource"]} for row in definitions()]}
        app.config.eos.solution.return_value = {}
        app.battery_driver.apply = Mock()
        app.battery_driver.release = Mock()
        ha.rows["number.first_phases"]["state"] = "unavailable"  # Primary stays in the restore gate.
        first, second = (child for _, child, _ in app.controllers)
        for seconds in (0, 5, 10):
            app.tick(NOW+timedelta(seconds=seconds), seconds)
            assert second.owned  # Regulating vehicle keeps its wallbox and the storage.
            assert first.restore_pending
        app.battery_driver.release.assert_not_called()
        assert not any(entity.startswith("switch.second") and value is False for entity, value in ha.writes)
    finally:
        case.doCleanups()


def test_fleet_vehicle_area_release_pauses_every_wallbox_and_keeps_the_storage():
    case = FleetRequirements()
    try:
        directory = case.enterContext(temporary_project_directory())
        opts = {**DEFAULTS, "vehicles":json.dumps(definitions()), "heat_entity":"", "phase_wait_s":10}
        # A restored intent: devices may still hold commands of every area.
        create_controller(LocalHA(opts), opts, directory).set_armed(True)
        app = create_controller(LocalHA(opts), opts, directory)
        app.battery_driver.release = Mock()
        pauses = []
        for _, child, _ in app.controllers:
            child.config.wallbox.pause = Mock(side_effect=lambda state, child=child: pauses.append(child))
        app.set_control(vehicle=False)
        assert pauses == [child for _, child, _ in app.controllers]
        app.battery_driver.release.assert_not_called()
        assert app.control_domains() == {'battery'}
        assert not any('vehicle' in child.holding for _, child, _ in app.controllers)
        # The persisted choice is restored for every vehicle of the fleet.
        restored = create_controller(LocalHA(opts), opts, directory)
        assert restored.control_domains() == {'battery'}
        assert all(child.control_domains() == {'battery'} for _, child, _ in restored.controllers)
    finally:
        case.doCleanups()


def _fleet(rows):
    return {**DEFAULTS, "vehicles": json.dumps(rows)}


@pytest.mark.parametrize("rows,message", [
    ("{}", "Up to eight vehicles"),
    ([{"id": "v%d" % i} for i in range(9)], "Up to eight vehicles"),
    (["first"], "Invalid vehicle definition"),
    ([{"id": "first", "colour": "red"}], "Invalid vehicle definition"),
    ([{"id": "first car"}], "Vehicle IDs must be unique"),
    ([{"id": "first"}, {"id": "first"}], "Vehicle IDs must be unique"),
    ([{"id": "first", "connected_entity": "switch.plug"}], "connection sensor"),
    ([{"id": "first", "wallbox_type": "unknown"}], "supported wallbox"),
], ids=["not_a_list", "nine", "row_type", "unknown_key", "id_format", "duplicate_id", "connection", "wallbox"])
def test_an_invalid_vehicle_list_is_refused_completely(rows, message):
    options = {**DEFAULTS, "vehicles": rows} if isinstance(rows, str) else _fleet(rows)
    with pytest.raises(ValueError, match=message):
        vehicle_options(options)


def test_vehicles_cannot_share_an_eos_resource_or_a_wallbox_control():
    first, second = definitions()
    with pytest.raises(ValueError, match="own EOS resource"):
        vehicle_options(_fleet([first, {**second, "resource": first["resource"]}]))
    with pytest.raises(ValueError, match="cannot be shared"):
        vehicle_options(_fleet([first, {**second, "wallbox_parameters": first["wallbox_parameters"]}]))

"""Shared test helpers (controller); no tests are defined here."""
from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
import json
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

import pytest

from custom_components.eos_energiezentrale.energy.sdk.contracts import Measurement, WallboxReading
from custom_components.eos_energiezentrale.energy.control.controller import Controller
from custom_components.eos_energiezentrale.energy.sdk.contracts import BatteryCommand
from custom_components.eos_energiezentrale.energy.sdk import BatteryReading
from custom_components.eos_energiezentrale.energy.plugins.fronius import Fronius
from custom_components.eos_energiezentrale.energy.control.fleet import create_controller, reserved_grid
from custom_components.eos_energiezentrale.energy.control.settings import daily_settings
from custom_components.eos_energiezentrale.energy.views.status import view_state
from custom_components.eos_energiezentrale.flow.validation import validate_options

from helpers.common import DEFAULTS, instruction, LIMITS, NOW, temporary_project_directory


OPTIONS = {
    **LIMITS,
    "timezone": "Europe/Berlin", "battery_resource": "battery1", "vehicle_resource": "ev1",
    "battery_type": "fronius", "wallbox_type": "nrgkick", "battery_parameters": "{}",
    "wallbox_parameters": "{}", "eos_url": "http://eos:8503", "influx_url": "",
    "influx_database": "homeassistant", "influx_user": "", "influx_password": "",
    "pv_entity": "sensor.pv", "house_entity": "sensor.house", "grid_entity": "sensor.grid",
    "heat_entity": "sensor.heat", "price_entity": "sensor.price", "car_soc_entity": "sensor.soc",
    "car_soc_scale": "factor", "capacity_wh": 77000, "charging_efficiency": .9,
    "max_current_a": 16, "phase_wait_s": 60, "regulation_interval_s": 20,
}


def wallbox(*, watts=0, status="connected", enabled=False, phases=3, amps=6, step=.1):
    return WallboxReading(watts, status, enabled, phases, amps, step, 16, NOW)


def state(value, unit="W", when=NOW):
    return {"state": str(value), "attributes": {"unit_of_measurement": unit},
            "last_updated": when.isoformat(), "last_reported": when.isoformat()}


class ControllerCase(unittest.TestCase):
    def setUp(self):
        self.directory = self.enterContext(temporary_project_directory())
        self.ha, self.battery, self.box, self.eos = Mock(), Mock(), Mock(), Mock()
        self.config = SimpleNamespace(directory=self.directory, options=dict(OPTIONS), zone=ZoneInfo("Europe/Berlin"),
                                      daily=daily_settings({}, 20), battery=self.battery,
                                      wallbox=self.box, eos=self.eos, influx=SimpleNamespace(url=None))
        self.app = Controller(self.ha, self.config)
        self.box.read.return_value = wallbox()
        self.battery.read.return_value = BatteryReading(50, 0, 0)
        self.eos.solution.return_value = {}
        self.eos.plan.return_value = self.plan()
        self.ha.states.return_value = self.states()

    @staticmethod
    def states(soc=.4, grid=0, when=NOW):
        return {"sensor.soc": state(soc, when=when), "sensor.grid": state(grid, when=when),
                "sensor.pv": state(7000, when=when), "sensor.house": state(4000, when=when),
                "sensor.heat": state(1000, when=when), "sensor.price": state(.3, "EUR/kWh", when)}

    @staticmethod
    def plan(generated=NOW, mode="GRID_SUPPORT_IMPORT", factor=.5):
        orders = [instruction(NOW - timedelta(minutes=5)),
                  {**instruction(NOW - timedelta(minutes=5), mode, factor), "resource_id": "ev1"}]
        return {"generated_at": generated.isoformat(), "instructions": orders}


def definitions():
    return [{"id":key,"name":"Auto "+key,"resource":"ev"+str(i),"soc_entity":"sensor.soc_"+key,
             "wallbox_parameters":{"power":"sensor."+key+"_power","status":"sensor."+key+"_status",
                "enable":"switch."+key+"_enabled","current":"number."+key+"_current","phases":"number."+key+"_phases"}}
            for i,key in enumerate(("first","second"),1)]


class LocalHA:
    def __init__(self,options):
        self.rows={}
        self.writes=[]
        def put(entity,value,unit=None,**attrs):
            self.rows[entity]={"state":str(value),"attributes":{**attrs,**({"unit_of_measurement":unit} if unit else {})},
                "last_reported":NOW.isoformat(),"last_updated":NOW.isoformat()}
        for entity,value in ((options["pv_entity"],7500),(options["grid_entity"],-6000),(options["house_entity"],1500)):
            put(entity,value,"W")
        for entity,value,unit in ((Fronius.defaults["soc"],60,"%"),(Fronius.defaults["charge_power"],0,"W"),
                                  (Fronius.defaults["discharge_power"],0,"W"),(Fronius.defaults["mode"],"Auto",None)):
            put(entity,value,unit)
        for row in definitions():
            ids=row["wallbox_parameters"]
            put(ids["power"],0,"W")
            put(ids["status"],"connected")
            put(ids["enable"],"off")
            put(ids["current"],6,"A",step=.1,max=16)
            put(ids["phases"],1)
            put(row["soc_entity"],.4)
    def states(self):
        return deepcopy(self.rows)
    def state(self,entity):
        return deepcopy(self.rows.get(entity,{}))
    def set(self,entity,value):
        self.writes.append((entity,value))
        self.rows[entity]["state"]=("on" if value else "off") if isinstance(value,bool) else str(value)


class FleetCase(unittest.TestCase):
    def setup_fleet(self):
        directory=self.enterContext(temporary_project_directory())
        opts={**DEFAULTS,"vehicles":json.dumps(definitions()),"heat_entity":"","phase_wait_s":10}
        ha=LocalHA(opts)
        app=create_controller(ha,opts,directory)
        app.config.eos=Mock()
        app.config.eos.plan.return_value={"generated_at":NOW.isoformat(),"instructions":[instruction(NOW,"NON_EXPORT")]+[
            {**instruction(NOW,"NON_EXPORT"),"resource_id":row["resource"]} for row in definitions()]}
        app.config.eos.solution.return_value={}
        app.battery_driver.apply=Mock()
        app.battery_driver.release=Mock()
        return app,ha,opts,directory


DEPARTURE = NOW + timedelta(hours=4)


def reading(**values):
    return WallboxReading(**{'watts': 0, 'status': 'connected', 'enabled': False, 'phases': 3, 'amps': 6,
                             'step': 1, 'maximum': 16, 'sample': NOW, 'max_phases': 3,
                             'nominal_voltage': 230, **values})


@pytest.fixture
def case():
    harness = ControllerCase()
    harness.setUp()
    harness.box.features = SimpleNamespace(phase_switching=False, optional_connection=True)
    harness.box.read.return_value = reading()
    try:
        yield harness
    finally:
        harness.doCleanups()


def tick(case, seconds, box):
    now = NOW + timedelta(seconds=seconds)
    case.ha.states.return_value = case.states(when=now)
    case.box.read.return_value = replace(box, sample=now)
    case.app.tick(now, seconds)
    return view_state(case.app.snapshot(now), now)


def plan_charging(case):
    """Plan-based grid charging runs with a confirmed goal and confirmed limits."""
    case.config.daily = daily_settings({'schedule': 'once', 'departure': DEPARTURE.isoformat(),
                                        'target_soc': 70}, 20)
    case.app.set_armed(True)
    for offset in (0, 134):
        case.eos.plan.return_value = case.plan(NOW + timedelta(seconds=offset))
        view = tick(case, offset, reading())
    assert view['vehicle_planning'] is None
    case.box.charge.assert_called()
    charging = reading(enabled=True, amps=case.box.charge.call_args.args[0], watts=4000, status='charging')
    tick(case, 140, charging)
    case.eos.set_vehicle_goal.reset_mock()
    case.box.charge.reset_mock()
    return charging

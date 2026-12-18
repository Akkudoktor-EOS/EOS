"""Every control-initiated wallbox pause is logged once with a fixed cause."""
import logging
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import pytest

from custom_components.eos_energiezentrale.energy.control.settings import daily_settings
from helpers.common import NOW
import helpers.controller as requirements

LOGGER = 'custom_components.eos_energiezentrale.energy.control.controller'


@pytest.fixture
def case():
    case = requirements.ControllerCase()
    case.setUp()
    case.box.features = SimpleNamespace(phase_switching=False, optional_connection=False)
    case.config.daily = daily_settings({}, 20)
    try:
        yield case
    finally:
        case.doCleanups()


def regulate(case, seconds, discharge=0, phases=3, planned=4140):
    now = NOW + timedelta(seconds=seconds)
    reading = replace(requirements.wallbox(watts=4140, status='charging', enabled=True, phases=phases, amps=6),
                      sample=now)
    case.app.regulate_car(reading, {'grid': 4140, 'solar': 0, 'battery_charge': 0, 'battery_discharge': discharge},
                          planned, False, now, seconds, case.states(when=now))


def records(caplog):
    return [(record.levelno, record.getMessage()) for record in caplog.records if record.name == LOGGER]


def test_a_missing_battery_discharge_pause_is_a_warning_logged_once_until_charging_resumes(case, caplog):
    caplog.set_level(logging.INFO, logger=LOGGER)
    regulate(case, 0, discharge=None)
    regulate(case, 10, discharge=None)
    assert case.box.pause.called
    assert records(caplog) == [(logging.WARNING, 'Vehicle charging paused by control: '
                                'reason=battery_discharge_missing mode=plan scope=plugin/wallbox charging=True')]
    caplog.clear()
    regulate(case, 400)
    assert records(caplog) == [(logging.INFO, 'Vehicle charging released by control after pause: '
                                'reason=battery_discharge_missing')]


def test_missing_wallbox_phases_name_their_cause(case, caplog):
    caplog.set_level(logging.INFO, logger=LOGGER)
    regulate(case, 0, phases=None)
    assert [message for _, message in records(caplog)] == [
        'Vehicle charging paused by control: reason=wallbox_phases_missing mode=plan scope=plugin/wallbox charging=True']


def test_a_pause_without_demand_is_information_only(case, caplog):
    caplog.set_level(logging.INFO, logger=LOGGER)
    regulate(case, 0, planned=0)
    assert records(caplog) == [(logging.INFO, 'Vehicle charging paused by control: '
                                'reason=no_charge_demand mode=plan scope=plugin/wallbox charging=True')]

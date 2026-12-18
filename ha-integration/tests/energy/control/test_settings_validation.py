"""Invalid user input and corrupted persisted settings never become a control basis."""
import json
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import pytest

from custom_components.eos_energiezentrale.const import DEFAULTS
from custom_components.eos_energiezentrale.energy.sdk.failures import BackendError
from custom_components.eos_energiezentrale.energy.control.settings import (
    DAILY, Configuration, daily_settings, settings_payload,
)
from helpers.common import temporary_project_directory

BERLIN = ZoneInfo('Europe/Berlin')


def test_a_local_departure_becomes_an_iso_time_in_the_installation_zone():
    assert settings_payload({'departure_local': '2026-12-24T07:30'}, BERLIN)['departure'] == '2026-12-24T07:30:00+01:00'
    # An emptied field clears the departure.
    assert settings_payload({'departure_local': ''}, BERLIN) == {'departure': ''}
    # Rows of a charge plan list are interpreted the same way.
    rows = settings_payload({'charge_plans': [{'departure_local': '2026-07-01T06:00'}, 'kept']}, BERLIN)['charge_plans']
    assert rows == [{'departure': '2026-07-01T06:00:00+02:00'}, 'kept']


@pytest.mark.parametrize('raw', [
    {'departure_local': '2026-12-24T07:30', 'departure': '2026-12-24T07:30:00+01:00'},  # ambiguous input
    {'departure_local': 730},
    {'departure_local': '2026-12-24T07:30+01:00'},  # local input with its own zone
    {'departure_local': '2026-03-29T02:30'},        # skipped by the change to summer time
    {'departure_local': 'tomorrow'},
], ids=['both', 'number', 'zone', 'nonexistent', 'text'])
def test_an_invalid_local_departure_is_rejected_with_its_field(raw):
    with pytest.raises(BackendError) as error:
        settings_payload(raw, BERLIN)
    assert error.value.reason == 'invalid_departure' and 'departure' in error.value.fields


@pytest.mark.parametrize('change,reason,field', [
    ({'schedule': 'daily'}, 'invalid_schedule', 'schedule'),
    ({'departure_time': '24:00'}, 'invalid_departure_time', 'departure_time'),
    ({'departure_time': 730}, 'invalid_departure_time', 'departure_time'),
    ({'weekdays': [7]}, 'invalid_weekdays', 'weekdays'),
    ({'weekdays': [True]}, 'invalid_weekdays', 'weekdays'),
    ({'weekdays': 'mon'}, 'invalid_weekdays', 'weekdays'),
    ({'schedule': 'weekly', 'weekdays': []}, 'invalid_weekdays', 'weekdays'),
    ({'schedule': 'once', 'departure': '2026-12-24T07:30'}, 'invalid_departure', 'departure'),
    ({'fixed_phases': 2}, 'out_of_range', 'fixed_phases'),
    ({'pv': 1}, 'invalid_type', 'pv'),
    ({'battery_min_soc': 80, 'battery_max_soc': 80}, 'battery_bounds', 'battery_min_soc'),
], ids=['schedule', 'hour', 'time_type', 'weekday', 'weekday_bool', 'weekday_text', 'weekly_empty',
        'once_without_zone', 'phases', 'bool', 'battery_bounds'])
def test_invalid_daily_settings_name_the_rejected_field(change, reason, field):
    with pytest.raises(BackendError) as error:
        daily_settings(change, 30)
    assert error.value.reason == reason and field in error.value.fields


def test_weekdays_are_stored_once_and_in_order():
    assert daily_settings({'schedule': 'weekly', 'weekdays': [4, 0, 4]}, 30)['weekdays'] == [0, 4]
    with pytest.raises(BackendError) as error:
        daily_settings({'unknown': True}, 30)
    assert error.value.reason == 'unknown_fields'
    assert set(DAILY) >= {'schedule', 'weekdays', 'departure_time'}


@pytest.mark.parametrize('change', [
    {'grid_entity': 'switch.grid'},
    {'pv_entity': 'sensor.Bad Name'},
    {'battery_min_soc': 90, 'battery_max_soc': 90},
    {'grid_limit_w': 500},
    {'max_current_a': 'many'},
    {'max_phases': 2},
    {'wallbox_type': 'unknown'},
], ids=['domain', 'entity', 'battery_bounds', 'grid_limit', 'current', 'phases', 'hardware'])
def test_an_invalid_installation_is_not_started(change):
    with temporary_project_directory() as directory, pytest.raises(ValueError):
        Configuration({**DEFAULTS, **change}, Mock(), directory)


@pytest.mark.parametrize('name,content', [
    ('eos_setup.json', {'at': 'yesterday'}),
    ('daily.json', {'_battery_limits_managed': 'yes'}),
    ('control.json', {'enabled': 1}),
    ('control.json', {'enabled': True, 'extra': True}),
], ids=['setup_boundary', 'limits_metadata', 'control_type', 'control_keys'])
def test_corrupted_persisted_settings_are_refused_instead_of_guessed(name, content):
    with temporary_project_directory() as directory:
        (directory / name).write_text(json.dumps(content), encoding='utf-8')
        with pytest.raises(ValueError):
            Configuration(dict(DEFAULTS), Mock(), directory)


def test_control_permission_needs_an_explicit_boolean():
    with temporary_project_directory() as directory:
        config = Configuration(dict(DEFAULTS), Mock(), directory)
        for value in (1, 'true', None):
            with pytest.raises(ValueError, match='Explicit boolean'):
                config.set_control_enabled(value)
        with pytest.raises(ValueError, match='Explicit boolean'):
            config.set_control_scope(dict(config.control_scope), 1)
        assert not (directory / 'control.json').exists()

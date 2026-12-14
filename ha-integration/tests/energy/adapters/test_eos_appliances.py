"""Appliance runs in the EOS configuration: only own devices are written, changed or removed."""
from copy import deepcopy
from unittest.mock import patch

import pytest

from custom_components.eos_energiezentrale.energy.adapters.eos_api import EOS
from custom_components.eos_energiezentrale.energy.sdk.failures import BackendError

REQUEST = 'custom_components.eos_energiezentrale.energy.adapters.eos_api.request'
RUN = {'device_id': 'dishwasher_1', 'deadline_datetime': '2026-11-09T17:00:00+00:00', 'load_profile_power_w': [600.0]}
FOREIGN = {'device_id': 'pool', 'consumption_wh': 900, 'measurement_keys': ['pool.run_started_at'], 'effective_num_cycles': 1}


class FakeEOS:
    """The device configuration of an EOS that applies writes unless it ignores them."""

    def __init__(self, devices, *, ignoring=False):
        self.devices, self.ignoring, self.writes = devices, ignoring, []

    def __call__(self, url, method='GET', payload=None, **_):
        if method == 'GET':
            return {'devices': deepcopy(self.devices)}
        key = url.rsplit('/', 1)[1]
        self.writes.append(key)
        if not self.ignoring:
            self.devices[key] = deepcopy(payload)
            if key == 'home_appliances' and 'dishwasher_1' in payload:
                # EOS answers in its own timezone.
                self.devices[key]['dishwasher_1']['deadline_datetime'] = '2026-11-09T18:00:00+01:00'
        return {}


def write(eos, owned, desired):
    with patch(REQUEST, side_effect=eos):
        EOS('http://eos').set_home_appliances(owned, desired)


def test_a_run_is_added_once_and_removed_without_touching_other_appliances():
    eos = FakeEOS({'home_appliances': {'pool': FOREIGN}, 'max_home_appliances': None})
    for _ in range(2):
        write(eos, {'dishwasher_1'}, {'dishwasher_1': RUN})
    assert eos.writes == ['home_appliances'] and set(eos.devices['home_appliances']) == {'pool', 'dishwasher_1'}
    # Values EOS computes are not sent back as configuration.
    assert eos.devices['home_appliances']['pool'] == {'device_id': 'pool', 'consumption_wh': 900}
    write(eos, {'dishwasher_1'}, {})
    assert set(eos.devices['home_appliances']) == {'pool'}


def test_the_limit_is_raised_first_because_eos_would_refuse_the_whole_plan():
    eos = FakeEOS({'home_appliances': {'pool': FOREIGN}, 'max_home_appliances': 1})
    write(eos, set(), {'dishwasher_1': RUN})
    assert eos.writes == ['max_home_appliances', 'home_appliances'] and eos.devices['max_home_appliances'] == 2


def test_a_limit_lowered_later_is_raised_again_although_the_runs_already_match():
    eos = FakeEOS({'home_appliances': {'pool': FOREIGN, 'dishwasher_1': RUN}, 'max_home_appliances': 1})
    write(eos, {'dishwasher_1'}, {'dishwasher_1': RUN})
    assert eos.devices['max_home_appliances'] == 2
    # Without an own run the limit is none of this integration's business.
    eos = FakeEOS({'home_appliances': {'pool': FOREIGN}, 'max_home_appliances': 0})
    write(eos, {'dishwasher_1'}, {})
    assert eos.writes == []


@pytest.mark.parametrize('devices, ignoring, reason', [
    ({}, False, 'appliances_unsupported'), ({'home_appliances': {}}, True, 'settings_unconfirmed')])
def test_an_eos_without_appliances_or_confirmation_is_reported(devices, ignoring, reason):
    with pytest.raises(BackendError) as failure:
        write(FakeEOS(devices, ignoring=ignoring), set(), {'dishwasher_1': RUN})
    assert failure.value.reason == reason

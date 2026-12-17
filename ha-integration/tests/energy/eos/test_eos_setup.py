"""Commissioning writes stay reviewed, bounded, confirmed and independent of device control."""
from copy import deepcopy
from datetime import timedelta
import json
from unittest.mock import Mock, patch

import pytest

from custom_components.eos_energiezentrale.energy.adapters.eos_api import EOS
from custom_components.eos_energiezentrale.energy.eos.setup import EOSSetup, TTL
from custom_components.eos_energiezentrale.energy.sdk.failures import BackendError
from custom_components.eos_energiezentrale.energy.control.settings import Configuration, save
from custom_components.eos_energiezentrale.energy.control.controller import Controller
from custom_components.eos_energiezentrale.const import DEFAULTS
from helpers.common import instruction, NOW, temporary_project_directory
from helpers.eos_setup import Backend, HARDWARE, LOCATION

@pytest.fixture
def setup_backend():
    backend = Backend()
    with patch('custom_components.eos_energiezentrale.energy.eos.setup.request', side_effect=backend.request):
        yield EOSSetup(EOS('http://eos')), backend


def draft(setup):
    return setup.load(HARDWARE, LOCATION)['draft']


def test_load_is_read_only_exposes_no_credentials_and_maps_all_local_devices(setup_backend):
    setup, backend = setup_backend
    result = setup.load(HARDWARE, LOCATION)
    assert result['draft']['latitude'] == 0 and result['draft']['longitude'] == 0
    assert [row['resource'] for row in result['draft']['devices']] == ['battery1', 'ev1']
    assert result['draft']['price_provider'] == 'keep'
    assert all(method == 'GET' for method, _, _ in backend.calls)
    assert 'secret' not in json.dumps(result)


def test_review_then_apply_merges_only_wizard_fields_and_saves_permanently(setup_backend):
    setup, backend = setup_backend
    values = draft(setup)
    values.update(latitude=48.1, longitude=11.5, price_provider='ElecPriceFixed', price_zones=[{'start': '00:00', 'price_ct': 29.99}],
                  feedin_provider='FeedInTariffFixed', feedin_ct=8.2, load_provider='LoadAkkudoktor', annual_kwh=5500)
    preview = setup.preview(values, HARDWARE)
    assert not any(method == 'PUT' for method, _, _ in backend.calls)
    assert 'secret' not in json.dumps(preview)
    before_write = Mock()
    assert setup.apply(preview['token'], HARDWARE, before_write)['ok']
    before_write.assert_called_once_with()
    assert backend.saved
    assert backend.current['elecprice']['tibber']['access_token'] == 'secret-not-for-browser'
    assert backend.current['adapter']['homeassistant']['token'] == 'another-secret'
    assert backend.current['adapter']['provider'] == []
    assert backend.current['server']['port'] == 8503
    assert backend.current['elecfee']['elecfeefixed']['consumption_percent_amt']['windows'][0]['value'] == 0
    assert backend.current['elecprice']['elecpricefixed']['elecprice_marketprice_amt_kwh']['windows'][0]['value'] == .2999
    assert backend.current['devices']['electric_vehicles']['ev1']['charge_rates'] == [0.]
    assert [path for method, path, _ in backend.calls if method == 'PUT'] == ['/v1/config', '/v1/config/file']
    with pytest.raises(BackendError, match='rejected'):
        setup.apply(preview['token'], HARDWARE)


def test_a_fixed_current_charger_gets_only_off_or_full_power_in_eos(setup_backend):
    setup, backend = setup_backend
    hardware = deepcopy(HARDWARE)
    hardware[1].update(charge_w=3680, charge_rates=[0., 1.])
    values = setup.load(hardware, LOCATION)['draft']
    # The browser neither sees nor returns the rates; they come from the local plugin.
    assert all('charge_rates' not in row for row in values['devices'])
    preview = setup.preview(values, hardware)
    assert setup.apply(preview['token'], hardware)['ok']
    vehicle = backend.current['devices']['electric_vehicles']['ev1']
    assert vehicle['charge_rates'] == [0., 1.]
    # Also an existing vehicle gets the rates again from the next setup run.
    vehicle['charge_rates'] = [0., .5, 1.]
    preview = setup.preview(setup.load(hardware, LOCATION)['draft'], hardware)
    assert setup.apply(preview['token'], hardware)['ok']
    assert backend.current['devices']['electric_vehicles']['ev1']['charge_rates'] == [0., 1.]


def test_a_charger_without_running_limit_synchronisation_is_released_by_the_wizard(setup_backend):
    setup, backend = setup_backend
    hardware = deepcopy(HARDWARE)
    hardware[1]['initial_charge_rates'] = [0., .5, 1.]

    def run():
        values = setup.load(hardware, LOCATION)['draft']
        assert all('initial_charge_rates' not in row for row in values['devices'])
        setup.apply(setup.preview(values, hardware)['token'], hardware)
        return backend.current['devices']['electric_vehicles']['ev1']

    vehicle = run()
    assert vehicle['charge_rates'] == [0., .5, 1.]
    # Rates chosen in EOS stay; a vehicle an earlier version left without any is repaired.
    vehicle['charge_rates'] = [0., .7]
    assert run()['charge_rates'] == [0., .7]
    vehicle['charge_rates'] = [0.]
    assert run()['charge_rates'] == [0., .5, 1.]


def test_a_changed_inverter_id_never_leaves_two_inverters_on_one_battery(setup_backend):
    setup, backend = setup_backend
    setup.apply(setup.preview(draft(setup), HARDWARE)['token'], HARDWARE)
    values = draft(setup)
    assert values['inverter_id'] == 'inverter1'
    values['inverter_id'] = 'other'
    with pytest.raises(BackendError) as error:
        setup.preview(values, HARDWARE)
    assert (error.value.reason, error.value.fields) == ('invalid_type', ['resource'])
    assert list(backend.current['devices']['inverters']) == ['inverter1']


def test_an_inverter_assigned_after_the_preview_stops_the_setup(setup_backend):
    setup, backend = setup_backend
    token = setup.preview(draft(setup), HARDWARE)['token']
    backend.current['devices']['inverters'] = {'other': {'device_id': 'other', 'battery_id': HARDWARE[0]['resource']}}
    with pytest.raises(BackendError) as error:
        setup.apply(token, HARDWARE)
    assert error.value.reason == 'setup_conflict'


def test_a_site_without_storage_and_pv_gets_the_inverter_eos_needs(setup_backend):
    setup, backend = setup_backend
    hardware = HARDWARE[1:]
    values = {**setup.load(hardware, LOCATION)['draft'], 'planes': [], 'pv_provider': 'keep'}
    backend.current['pvforecast'] = {'provider': None, 'planes': []}
    setup.apply(setup.preview(values, hardware)['token'], hardware)
    assert [row['battery_id'] for row in backend.current['devices']['inverters'].values()] == [None]


@pytest.mark.parametrize('rates', [[], [True], [1.5], 'full'])
def test_invalid_charge_rates_never_write_configuration(setup_backend, rates):
    setup, backend = setup_backend
    hardware = deepcopy(HARDWARE)
    hardware[1]['charge_rates'] = rates
    with pytest.raises(BackendError):
        setup.preview(setup.load(hardware, LOCATION)['draft'], hardware)
    assert not any(method == 'PUT' for method, _, _ in backend.calls)


EOS_WEATHER_PROVIDERS = ['BrightSky', 'ClearOutside', 'WeatherImport', 'OpenMeteo']


def test_without_an_eos_weather_provider_the_wizard_preselects_a_provider_eos_offers(setup_backend):
    setup, backend = setup_backend
    backend.current['weather'] = {'provider': None, 'providers': EOS_WEATHER_PROVIDERS}
    result = setup.load(HARDWARE, LOCATION)
    assert result['providers']['weather'] == ['ClearOutside', 'BrightSky', 'OpenMeteo']
    assert result['draft']['weather_provider'] == 'ClearOutside'
    preview = setup.preview(result['draft'], HARDWARE)
    assert setup.apply(preview['token'], HARDWARE)['ok']
    assert backend.current['weather']['provider'] == 'ClearOutside'


@pytest.mark.parametrize('kind,field', [('weather', 'weather_provider'), ('elecprice', 'price_provider'),
                                        ('load', 'load_provider')])
def test_keeping_a_provider_eos_does_not_have_is_rejected_as_missing(setup_backend, kind, field):
    setup, backend = setup_backend
    values = draft(setup)
    values[field] = 'keep'
    backend.current[kind] = {'provider': None}
    with pytest.raises(BackendError) as error:
        setup.preview(values, HARDWARE)
    assert (error.value.reason, error.value.fields) == ('provider_missing', [field])
    assert not any(method == 'PUT' for method, _, _ in backend.calls)


def test_weather_provider_ids_eos_does_not_know_are_rejected(setup_backend):
    setup, backend = setup_backend
    backend.current['weather']['providers'] = EOS_WEATHER_PROVIDERS
    values = draft(setup)
    values['weather_provider'] = 'WeatherBrightSky'
    with pytest.raises(BackendError) as error:
        setup.preview(values, HARDWARE)
    assert (error.value.reason, error.value.fields) == ('invalid_type', ['weather_provider'])


def test_dynamic_fees_are_separate_and_existing_secrets_stay_out_of_patch(setup_backend):
    setup, backend = setup_backend
    values = draft(setup)
    values.update(price_provider='ElecPriceEnergyCharts', fee_ct=15, vat_percent=19)
    preview = setup.preview(values, HARDWARE)
    setup.apply(preview['token'], HARDWARE)
    submitted = next(payload for method, path, payload in backend.calls if method == 'PUT')
    assert 'tibber' not in submitted['elecprice']
    assert submitted['elecfee']['elecfeefixed']['consumption_amt_kwh']['windows'][0]['value'] == .15
    assert submitted['elecfee']['elecfeefixed']['consumption_percent_amt']['windows'][0]['value'] == 19


OCTOPUS_GO = [{'start': '00:30', 'price_ct': 8.5}, {'start': '05:30', 'price_ct': 28}]


def fixed_windows(backend):
    """The windows as EOS returns them."""
    return backend.request('http://eos/v1/config')['elecprice']['elecpricefixed']['elecprice_marketprice_amt_kwh']['windows']


def test_a_fixed_tariff_with_daily_price_zones_is_written_without_windows_across_midnight(setup_backend):
    setup, backend = setup_backend
    values = draft(setup)
    values.update(price_provider='ElecPriceFixed', price_zones=list(reversed(OCTOPUS_GO)))
    preview = setup.preview(values, HARDWARE)
    change = next(row for row in preview['changes'] if row['path'].endswith('elecprice_marketprice_amt_kwh/windows'))
    assert change['after'] == [{'start': '00:00', 'end': '00:30', 'value': .28},
                               {'start': '00:30', 'end': '05:30', 'value': .085},
                               {'start': '05:30', 'end': '24:00', 'value': .28}]
    assert setup.apply(preview['token'], HARDWARE)['ok'] and backend.saved
    submitted = next(payload for method, path, payload in backend.calls if method == 'PUT')
    assert submitted['elecprice']['elecpricefixed']['elecprice_marketprice_amt_kwh']['windows'] == [
        {'start_time': '00:00:00', 'duration': 'PT30M', 'value': .28},
        {'start_time': '00:30:00', 'duration': 'PT5H', 'value': .085},
        {'start_time': '05:30:00', 'duration': 'PT18H30M', 'value': .28}]
    # The gross zone prices get no additional fees in EOS.
    assert submitted['elecfee']['elecfeefixed']['consumption_amt_kwh']['windows'][0]['value'] == 0
    # EOS returns the windows in its own notation; the wizard shows the same zones again.
    assert fixed_windows(backend)[2]['duration'] == '18 hours 30 minutes'
    assert draft(setup)['price_zones'] == OCTOPUS_GO
    values = draft(setup)
    values['price_provider'] = 'ElecPriceFixed'
    assert not any('elecprice_marketprice' in row['path'] for row in setup.preview(values, HARDWARE)['changes'])


def test_zones_starting_at_midnight_and_a_single_zone_keep_one_window_per_zone(setup_backend):
    setup, backend = setup_backend
    zones = [{'start': '00:00', 'price_ct': 21}, {'start': '05:00', 'price_ct': 31}]
    values = draft(setup)
    values.update(price_provider='ElecPriceFixed', price_zones=zones)
    setup.apply(setup.preview(values, HARDWARE)['token'], HARDWARE)
    assert [(row['start_time'], row['duration']) for row in fixed_windows(backend)] == [
        ('00:00:00.000000', '5 hours'), ('05:00:00.000000', '19 hours')]
    assert draft(setup)['price_zones'] == zones
    values = draft(setup)
    values.update(price_provider='ElecPriceFixed', price_zones=[{'start': '07:00', 'price_ct': 30}])
    setup.apply(setup.preview(values, HARDWARE)['token'], HARDWARE)
    assert [(row['start_time'], row['duration'], row['value']) for row in fixed_windows(backend)] == [
        ('00:00:00.000000', '1 day', .3)]


@pytest.mark.parametrize('windows', [
    [{'start_time': '00:00', 'duration': 'PT5H', 'value': .2}],
    [{'start_time': '00:00', 'duration': 'P1D', 'value': .2, 'day_of_week': 1}],
    [{'start_time': '00:00', 'duration': 'PT6H', 'value': .2}, {'start_time': '05:00', 'duration': 'PT19H', 'value': .3}],
    [{'start_time': 'noon', 'duration': 'P1D', 'value': .2}],
])
def test_tariff_windows_that_are_not_daily_zones_are_not_shown_as_zones(setup_backend, windows):
    setup, backend = setup_backend
    backend.current['elecprice'] = {'provider': 'ElecPriceFixed',
                                    'elecpricefixed': {'elecprice_marketprice_amt_kwh': {'windows': windows}}}
    result = setup.load(HARDWARE, LOCATION)
    assert result['draft']['price_provider'] == 'keep'
    assert result['draft']['price_zones'] == [{'start': '00:00', 'price_ct': 30}]


@pytest.mark.parametrize('zones', [
    [], [{'start': '24:00', 'price_ct': 20}], [{'start': '5:00', 'price_ct': 20}],
    [{'start': '01:00', 'price_ct': 20}, {'start': '01:00', 'price_ct': 30}],
    [{'start': '01:00', 'price_ct': -1}], [{'start': '01:00', 'price_ct': 20, 'end': '02:00'}],
    [{'start': f'{hour:02d}:00', 'price_ct': 20} for hour in range(13)], 'cheap'])
def test_invalid_price_zones_never_write_configuration(setup_backend, zones):
    setup, backend = setup_backend
    values = draft(setup)
    values.update(price_provider='ElecPriceFixed', price_zones=zones)
    with pytest.raises(BackendError) as error:
        setup.preview(values, HARDWARE)
    assert error.value.fields == ['price_zones']
    assert all(method == 'GET' for method, _, _ in backend.calls)


@pytest.mark.parametrize('field,value', [('latitude', True), ('longitude', float('nan')), ('price_provider', 'untrusted'),
                                        ('prediction_hours', 1), ('interval_seconds', 59), ('timezone', 'unknown/zone')])
def test_invalid_values_never_write_configuration(setup_backend, field, value):
    setup, backend = setup_backend
    values = draft(setup)
    values[field] = value
    with pytest.raises(BackendError):
        setup.preview(values, HARDWARE)
    assert all(method == 'GET' for method, _, _ in backend.calls)


def test_conflict_rejects_stale_review_but_unrelated_credentials_do_not_conflict(setup_backend):
    setup, backend = setup_backend
    values = draft(setup)
    preview = setup.preview(values, HARDWARE)
    backend.current['general']['latitude'] = 12
    with pytest.raises(BackendError) as error:
        setup.apply(preview['token'], HARDWARE)
    assert error.value.reason == 'setup_conflict'
    assert not backend.saved
    preview = setup.preview(values, HARDWARE)
    backend.current['elecprice']['tibber']['access_token'] = 'updated-private-token'
    setup.apply(preview['token'], HARDWARE)
    assert backend.current['elecprice']['tibber']['access_token'] == 'updated-private-token'


def test_expired_preview_or_changed_local_hardware_cannot_write(setup_backend):
    setup, backend = setup_backend
    preview = setup.preview(draft(setup), HARDWARE)
    setup.pending['at'] -= TTL + 1
    with pytest.raises(BackendError) as error:
        setup.apply(preview['token'], HARDWARE)
    assert error.value.reason == 'setup_preview_expired'
    preview = setup.preview(draft(setup), HARDWARE)
    with pytest.raises(BackendError):
        setup.apply(preview['token'], HARDWARE[:1])
    assert all(method == 'GET' for method, _, _ in backend.calls)


def test_unconfirmed_effective_limits_never_claim_success_or_persist(setup_backend):
    setup, backend = setup_backend
    preview = setup.preview(draft(setup), HARDWARE)
    backend.confirm_limits = False
    with pytest.raises(BackendError) as error:
        setup.apply(preview['token'], HARDWARE)
    assert error.value.reason == 'effective_limits_unavailable'
    assert not backend.saved
    assert setup.pending is None


def test_failed_persistence_is_explicit_and_not_automatically_retried(setup_backend):
    setup, backend = setup_backend
    preview = setup.preview(draft(setup), HARDWARE)
    backend.fail_save = True
    with pytest.raises(BackendError) as error:
        setup.apply(preview['token'], HARDWARE)
    assert error.value.reason == 'setup_save_failed'
    assert setup.pending is None
    assert len([call for call in backend.calls if call[0] == 'PUT']) == 2


def test_existing_devices_plane_metadata_and_profiles_are_preserved(setup_backend):
    setup, backend = setup_backend
    backend.current['devices']['batteries'] = {'unmanaged': {'device_id': 'unmanaged', 'battery_profile': 'custom'}}
    backend.current['pvforecast'] = {'provider': 'PVForecastAkkudoktor', 'max_planes': 1, 'planes': [
        {'name': 'Roof', 'peakpower': 5, 'surface_tilt': 30, 'surface_azimuth': 180, 'inverter_paco': 5000,
         'loss': 14, 'measurement_key': 'pv-production', 'learning_guard_key': 'guard'}]}
    values = draft(setup)
    values['planes'][0]['peakpower'] = 6
    preview = setup.preview(values, HARDWARE)
    setup.apply(preview['token'], HARDWARE)
    assert backend.current['devices']['batteries']['unmanaged']['battery_profile'] == 'custom'
    assert backend.current['pvforecast']['planes'][0]['learning_guard_key'] == 'guard'
    assert backend.current['pvforecast']['planes'][0]['peakpower'] == 6


def test_schema_without_required_api_is_rejected_before_writing(setup_backend):
    setup, backend = setup_backend
    del backend.api['paths']['/v1/config/file']
    with pytest.raises(BackendError) as error:
        draft(setup)
    assert error.value.reason == 'setup_unsupported'
    assert all(method == 'GET' for method, _, _ in backend.calls)


def test_removing_a_plane_preserves_the_remaining_planes_measurement_assignment(setup_backend):
    setup, backend = setup_backend
    backend.current['pvforecast'] = {'provider': 'PVForecastAkkudoktor', 'max_planes': 2, 'planes': [
        {'name': name, 'peakpower': 5, 'surface_tilt': 30, 'surface_azimuth': azimuth, 'inverter_paco': 5000,
         'loss': 14, 'measurement_key': meter} for name, azimuth, meter in (('East', 90, 'meter-east'), ('West', 270, 'meter-west'))]}
    values = draft(setup)
    values['planes'].pop(0)
    preview = setup.preview(values, HARDWARE)
    setup.apply(preview['token'], HARDWARE)
    assert backend.current['pvforecast']['planes'][0]['measurement_key'] == 'meter-west'


def test_concurrent_plane_changes_are_detected_before_creating_the_review(setup_backend):
    setup, backend = setup_backend
    backend.current['pvforecast'] = {'provider': 'PVForecastAkkudoktor', 'planes': [
        {'name': 'Roof', 'peakpower': 5, 'surface_tilt': 30, 'surface_azimuth': 180, 'inverter_paco': 5000, 'loss': 14}]}
    values = draft(setup)
    backend.current['pvforecast']['planes'][0]['measurement_key'] = 'changed-meter'
    with pytest.raises(BackendError) as error:
        setup.preview(values, HARDWARE)
    assert error.value.reason == 'setup_conflict'
    assert all(method == 'GET' for method, _, _ in backend.calls)


def test_device_mapping_is_not_supplied_by_the_browser(setup_backend):
    setup, backend = setup_backend
    values = draft(setup)
    values['devices'][0]['resource'] = 'other-device'
    with pytest.raises(BackendError):
        setup.preview(values, HARDWARE)
    assert all(method == 'GET' for method, _, _ in backend.calls)


def test_known_local_hardware_limits_cannot_be_overridden_in_eos_only(setup_backend):
    setup, backend = setup_backend
    values = draft(setup)
    values['devices'][0]['charge_w'] = 9000
    with pytest.raises(BackendError) as error:
        setup.preview(values, HARDWARE)
    assert error.value.fields == ['max_charge_power_w']
    assert all(method == 'GET' for method, _, _ in backend.calls)


def test_unknown_profiles_and_unsupported_fields_do_not_reach_eos_writes(setup_backend):
    setup, backend = setup_backend
    values = draft(setup)
    values['devices'][0]['profile'] = 'missing-profile'
    with pytest.raises(BackendError):
        setup.preview(values, HARDWARE)
    values = draft(setup)
    del backend.api['components']['schemas']['BatteriesCommonSettings-Input']['properties']['profile_adjustment']
    with pytest.raises(BackendError) as error:
        setup.preview(values, HARDWARE)
    assert error.value.reason == 'setup_unsupported'
    assert all(method == 'GET' for method, _, _ in backend.calls)


def test_plan_barrier_survives_restart_and_rejects_old_plans():
    with temporary_project_directory() as directory:
        save(directory/'eos_setup.json', {'at': NOW.isoformat()})
        config = Configuration(dict(DEFAULTS), Mock(), directory)
        app = Controller(Mock(), config)
        old = NOW - timedelta(minutes=1)
        app.apply_eos_plan({'generated_at': old.isoformat(), 'instructions': [instruction(NOW, 'NON_EXPORT')]}, NOW)
        assert not app.resource_plans
        assert app.error_details['eos']['reason'] == 'setup_plan_pending'
        app.apply_eos_plan({'generated_at': NOW.isoformat(), 'instructions': [instruction(NOW, 'NON_EXPORT')]}, NOW)
        assert 'battery1' in app.resource_plans


def test_an_existing_fixed_tariff_opens_with_its_zones_and_unchanged_applies_nothing_new(setup_backend):
    setup, backend = setup_backend
    values = draft(setup)
    values.update(price_provider='ElecPriceFixed', price_zones=OCTOPUS_GO)
    setup.apply(setup.preview(values, HARDWARE)['token'], HARDWARE)
    loaded = draft(setup)
    assert loaded['price_provider'] == 'ElecPriceFixed' and loaded['price_zones'] == OCTOPUS_GO
    changes = setup.preview(loaded, HARDWARE)['changes']
    assert not any(row['path'].startswith(('elecprice', 'elecfee')) for row in changes)


@pytest.mark.parametrize('fees', [
    {'provider': 'ElecFeeFixed', 'elecfeefixed': {'consumption_amt_kwh': {'windows': [{'start_time': '00:00', 'duration': 'P1D', 'value': .05}]},
                                                  'consumption_percent_amt': {'windows': [{'start_time': '00:00', 'duration': 'P1D', 'value': 0}]}}},
    {'provider': 'ElecFeeFixed', 'elecfeefixed': {}},
    {},
])
def test_a_fixed_tariff_with_other_fees_keeps_the_current_configuration(setup_backend, fees):
    setup, backend = setup_backend
    backend.current['elecprice'] = {'provider': 'ElecPriceFixed', 'elecpricefixed': {'elecprice_marketprice_amt_kwh': {
        'windows': [{'start_time': '00:00', 'duration': 'P1D', 'value': .3}]}}}
    backend.current['elecfee'] = fees
    loaded = draft(setup)
    # Selecting the fixed tariff would reset the fees to 0; the user decides that explicitly.
    assert loaded['price_provider'] == 'keep' and loaded['price_zones'] == [{'start': '00:00', 'price_ct': 30}]


def test_saved_fees_and_feed_in_are_shown_again_in_the_eos_notation(setup_backend):
    setup, backend = setup_backend
    values = draft(setup)
    values.update(price_provider='ElecPriceEnergyCharts', fee_ct=15, vat_percent=7, feedin_provider='FeedInTariffFixed', feedin_ct=6.5)
    setup.apply(setup.preview(values, HARDWARE)['token'], HARDWARE)
    assert backend.request('http://eos/v1/config')['elecfee']['elecfeefixed']['consumption_amt_kwh']['windows'][0]['start_time'] == '00:00:00.000000'
    loaded = draft(setup)
    assert (round(loaded['fee_ct'], 6), loaded['vat_percent'], round(loaded['feedin_ct'], 6)) == (15, 7, 6.5)


def ohmrakel42_api(backend):
    """The optimization settings of EOS 0.4.0rc4: no algorithm choice, the horizon is general."""
    schemas = backend.api['components']['schemas']
    schemas['OptimizationCommonSettings-Input'] = {'type': 'object', 'properties': {
        'horizon_hours': {'type': 'integer', 'minimum': 0}, 'tail_horizon_hours': {'type': 'integer', 'minimum': 0},
        'interval_sec': {'type': 'integer', 'enum': [900, 3600]}}}
    for name in ('OptimizationAlgorithm', 'GeneticCommonSettings-Input'):
        schemas.pop(name)


def test_the_wizard_writes_the_general_horizon_to_eos_0_4_0rc4(setup_backend):
    setup, backend = setup_backend
    ohmrakel42_api(backend)
    backend.current['optimization'] = {'horizon_hours': 36, 'tail_horizon_hours': 48, 'interval_sec': 900}
    values = draft(setup)
    assert values['horizon_hours'] == 36
    values.update(horizon_hours=24, prediction_hours=72)

    preview = setup.preview(values, HARDWARE)
    assert {'path': 'optimization/horizon_hours', 'before': 36, 'after': 24} in preview['changes']
    assert setup.apply(preview['token'], HARDWARE)['ok']
    assert backend.current['optimization'] == {'horizon_hours': 24, 'tail_horizon_hours': 48, 'interval_sec': 900}


def test_the_tail_of_eos_0_4_0rc4_needs_enough_prediction_hours(setup_backend):
    setup, backend = setup_backend
    ohmrakel42_api(backend)
    backend.current['optimization'] = {'horizon_hours': 24, 'tail_horizon_hours': 48}
    values = draft(setup)
    values.update(horizon_hours=24, prediction_hours=48)
    with pytest.raises(BackendError) as error:
        setup.preview(values, HARDWARE)
    assert (error.value.reason, error.value.fields) == ('out_of_range', ['prediction_hours'])
    assert not any(method == 'PUT' for method, _, _ in backend.calls)


def test_older_eos_keeps_the_horizon_in_the_genetic_settings(setup_backend):
    setup, backend = setup_backend
    backend.current['optimization'] = {'algorithm': 'GENETIC', 'genetic': {'horizon_hours': 30}}
    values = draft(setup)
    assert values['horizon_hours'] == 30
    preview = setup.preview(values, HARDWARE)
    assert setup.apply(preview['token'], HARDWARE)['ok']
    assert backend.current['optimization'] == {'algorithm': 'GENETIC', 'genetic': {'horizon_hours': 30}}


def test_an_eos_without_a_known_horizon_setting_is_rejected_before_writing(setup_backend):
    setup, backend = setup_backend
    backend.api['components']['schemas']['OptimizationCommonSettings-Input']['properties'] = {}
    with pytest.raises(BackendError) as error:
        setup.preview(draft(setup), HARDWARE)
    assert error.value.reason == 'setup_unsupported'
    assert not any(method == 'PUT' for method, _, _ in backend.calls)


def submitted(backend):
    return next(payload for method, path, payload in backend.calls if method == 'PUT' and path == '/v1/config')


def test_a_new_tibber_token_is_written_but_never_shown_and_confirmed_although_eos_masks_it(setup_backend):
    setup, backend = setup_backend
    backend.current['elecprice'] = {'provider': 'ElecPriceFixed'}
    loaded = setup.load(HARDWARE, LOCATION)
    assert loaded['tibber_token_stored'] is False and 'tibber_token' not in loaded['draft']
    values = {**loaded['draft'], 'price_provider': 'ElecPriceTibber', 'fee_ct': 0, 'vat_percent': 0}
    with pytest.raises(BackendError) as error:
        setup.preview(values, HARDWARE)
    assert (error.value.reason, error.value.fields) == ('provider_missing', ['tibber_token'])
    for wrong in ('short', 'with space inside', 42):
        with pytest.raises(BackendError, match='rejected'):
            setup.preview({**values, 'tibber_token': wrong}, HARDWARE)
    preview = setup.preview({**values, 'tibber_token': 'tibber_pat_new-token-value', 'tibber_home_id': 'home-1'}, HARDWARE)
    assert 'tibber_pat' not in json.dumps(preview)
    assert {'path': 'elecprice/tibber/access_token', 'before': None, 'after': '***'} in preview['changes']
    assert setup.apply(preview['token'], HARDWARE)['ok']
    assert backend.current['elecprice']['tibber'] == {'access_token': 'tibber_pat_new-token-value', 'home_id': 'home-1'}
    assert backend.request('http://eos/v1/config')['elecprice']['tibber']['access_token'] == '***'
    assert setup.load(HARDWARE, LOCATION)['tibber_token_stored'] is True


def test_without_a_new_tibber_token_the_one_eos_holds_stays(setup_backend):
    setup, backend = setup_backend
    values = {**draft(setup), 'price_provider': 'ElecPriceTibber', 'fee_ct': 0, 'vat_percent': 0, 'tibber_token': ''}
    setup.apply(setup.preview(values, HARDWARE)['token'], HARDWARE)
    assert 'tibber' not in submitted(backend)['elecprice']
    assert backend.current['elecprice']['tibber']['access_token'] == 'secret-not-for-browser'
    fees = submitted(backend)['elecfee']['elecfeefixed']
    # Tibber's price already holds taxes and grid fees.
    assert fees['consumption_amt_kwh']['windows'][0]['value'] == 0 and fees['consumption_percent_amt']['windows'][0]['value'] == 0


@pytest.mark.parametrize('provider,extra', [
    ('FeedInTariffEnergyCharts', {'energycharts': {'bidding_zone': 'AT'}}),
    ('FeedInTariffSMARD', {}),
])
def test_direct_marketing_sells_at_the_exchange_price_minus_the_marketer_fee(setup_backend, provider, extra):
    setup, backend = setup_backend
    values = {**draft(setup), 'price_provider': 'ElecPriceEnergyCharts', 'fee_ct': 15, 'vat_percent': 19,
              'feedin_provider': provider, 'feedin_bidding_zone': 'AT', 'feedin_fee_ct': 0.4, 'direct_marketing': True}
    setup.apply(setup.preview(values, HARDWARE)['token'], HARDWARE)
    patch = submitted(backend)
    assert patch['feedintariff'] == {'provider': provider, 'direct_marketing_enabled': True, **extra}
    fees = patch['elecfee']['elecfeefixed']
    assert fees['feedin_amt_kwh']['windows'][0]['value'] == 0.004 and fees['feedin_percent_amt']['windows'][0]['value'] == 0
    loaded = draft(setup)
    assert (loaded['feedin_provider'], loaded['direct_marketing'], round(loaded['feedin_fee_ct'], 6)) == ('keep', True, 0.4)
    assert loaded['feedin_bidding_zone'] == ('AT' if extra else 'DE-LU')


def test_a_fixed_feed_in_clears_the_marketer_fee_and_turns_direct_marketing_off(setup_backend):
    setup, backend = setup_backend
    backend.current['feedintariff'].update(direct_marketing_enabled=True)
    values = {**draft(setup), 'price_provider': 'ElecPriceFixed', 'feedin_provider': 'FeedInTariffFixed', 'feedin_ct': 0,
              'feedin_fee_ct': 0, 'direct_marketing': False}
    setup.apply(setup.preview(values, HARDWARE)['token'], HARDWARE)
    patch = submitted(backend)
    assert patch['feedintariff']['direct_marketing_enabled'] is False
    assert patch['feedintariff']['feedintarifffixed']['feed_in_tariff_amt_kwh']['windows'][0]['value'] == 0
    assert patch['elecfee']['elecfeefixed']['feedin_amt_kwh']['windows'][0]['value'] == 0


def test_feed_in_settings_eos_cannot_take_are_rejected_before_writing(setup_backend):
    setup, backend = setup_backend
    base = draft(setup)
    for values, field in (({'feedin_provider': 'FeedInTariffEnergyCharts', 'feedin_bidding_zone': 'XX'}, 'feedin_bidding_zone'),
                          ({'feedin_provider': 'FeedInTariffSomething'}, 'feedin_ct'),
                          ({'direct_marketing': 'yes'}, 'direct_marketing'),
                          ({'feedin_fee_ct': 500}, 'feedin_fee_ct'), ({'feedin_fee_ct': -0.2}, 'feedin_fee_ct'),
                          # Without fixed fees in EOS a deduction would change its consumption fees as well.
                          ({'feedin_fee_ct': 0.4}, 'feedin_fee_ct')):
        with pytest.raises(BackendError) as error:
            setup.preview({**base, **values}, HARDWARE)
        assert field in error.value.fields
    backend.current['feedintariff']['providers'] = ['FeedInTariffFixed']
    with pytest.raises(BackendError):
        setup.preview({**base, 'feedin_provider': 'FeedInTariffSMARD'}, HARDWARE)
    # An EOS without the switch: turning it on is unsupported, leaving it off writes nothing.
    schemas = backend.api['components']['schemas']
    schemas['FeedInTariffCommonSettings-Input']['properties'].pop('direct_marketing_enabled')
    with pytest.raises(BackendError, match='rejected'):
        setup.preview({**base, 'direct_marketing': True}, HARDWARE)
    assert 'feedintariff' not in str(setup.preview({**base, 'direct_marketing': False}, HARDWARE)['changes'])
    assert not any(method == 'PUT' for method, _, _ in backend.calls)


def test_consumption_fee_zones_replace_the_single_fee_and_are_shown_again(setup_backend):
    setup, backend = setup_backend
    zones = [{'start': '00:00', 'fee_ct': 10}, {'start': '06:00', 'fee_ct': 16}, {'start': '17:00', 'fee_ct': 20},
             {'start': '21:00', 'fee_ct': 16}]
    values = {**draft(setup), 'price_provider': 'ElecPriceEnergyCharts', 'fee_ct': 16, 'vat_percent': 19, 'fee_zones': zones}
    setup.apply(setup.preview(values, HARDWARE)['token'], HARDWARE)
    windows = submitted(backend)['elecfee']['elecfeefixed']['consumption_amt_kwh']['windows']
    assert [(row['start_time'], row['duration'], row['value']) for row in windows] == [
        ('00:00:00', 'PT6H', .1), ('06:00:00', 'PT11H', .16), ('17:00:00', 'PT4H', .2), ('21:00:00', 'PT3H', .16)]
    loaded = draft(setup)
    assert loaded['fee_zones'] == zones and loaded['fee_ct'] == 0
    # Applied unchanged (as the panel does), the zones stay.
    changes = setup.preview(loaded, HARDWARE)['changes']
    assert not any(row['path'].startswith('elecfee/elecfeefixed/consumption_amt_kwh') for row in changes)


@pytest.mark.parametrize('zones', [[{'start': '00:00', 'fee_ct': -1}], [{'start': '00:00', 'price_ct': 1}], [], 'x'])
def test_invalid_fee_zones_never_write_configuration(setup_backend, zones):
    setup, backend = setup_backend
    values = {**draft(setup), 'price_provider': 'ElecPriceEnergyCharts', 'fee_zones': zones}
    with pytest.raises(BackendError) as error:
        setup.preview(values, HARDWARE)
    assert error.value.fields == ['fee_zones']
    assert not any(method == 'PUT' for method, _, _ in backend.calls)

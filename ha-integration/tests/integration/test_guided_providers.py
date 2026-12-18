"""The guide reads every price and feed-in provider of EOS back as what it is and keeps what it cannot ask for."""
from unittest.mock import patch

import pytest

from custom_components.eos_energiezentrale.energy.adapters.eos_api import EOS
from custom_components.eos_energiezentrale.energy.eos import guided
from custom_components.eos_energiezentrale.energy.eos.setup import EOSSetup
from custom_components.eos_energiezentrale.flow.guided_setup import answers_from, planes_text, tariff_text
from helpers.eos_setup import Backend, HARDWARE, LOCATION

PRICE_PROVIDERS = ['ElecPriceAkkudoktor', 'ElecPriceEnergyCharts', 'ElecPriceFixed', 'ElecPriceImport',
                   'ElecPriceResidualLoad', 'ElecPriceSMARD', 'ElecPriceTibber']
FEEDIN_PROVIDERS = ['FeedInTariffAkkudoktor', 'FeedInTariffDvhubOnline', 'FeedInTariffEnergyCharts', 'FeedInTariffFixed',
                    'FeedInTariffImport', 'FeedInTariffSMARD', 'FeedInTariffTibber']
SITE = {'latitude': 48.1, 'longitude': 11.5}


def loaded(price=None, feedin=None, feedin_ct=8.2):
    """What ``EOSSetup.load`` gives for EOS with the named providers."""
    draft = {'latitude': 48.1, 'longitude': 11.5, 'price_provider': 'keep' if price else 'ElecPriceEnergyCharts',
             'price_zones': [{'start': '00:00', 'price_ct': 30}], 'fee_ct': 12.5, 'vat_percent': 19,
             'bidding_zone': 'DE-LU', 'feedin_ct': feedin_ct, 'feedin_bidding_zone': 'DE-LU', 'feedin_fee_ct': 0,
             'planes': []}
    return {'draft': draft, 'current_providers': {'elecprice': price, 'feedintariff': feedin}}


@pytest.mark.parametrize('provider,kind', [
    ('ElecPriceEnergyCharts', 'dynamic'), ('ElecPriceResidualLoad', 'dynamic'), ('ElecPriceSMARD', 'dynamic'),
    ('ElecPriceAkkudoktor', 'dynamic'), ('ElecPriceTibber', 'tibber'), ('ElecPriceFixed', 'fixed'),
    ('ElecPriceImport', guided.CURRENT), ('ElecPriceSomethingNew', guided.CURRENT)])
def test_each_price_provider_is_read_back_as_what_it_is(provider, kind):
    tariff = answers_from(loaded(price=provider), SITE)['tariff']
    assert tariff['kind'] == kind
    if kind == 'dynamic':
        assert (tariff['fee_ct'], tariff['vat_percent'], tariff['bidding_zone']) == (12.5, 19, 'DE-LU')
    if kind == guided.CURRENT:
        assert tariff['provider'] == provider


@pytest.mark.parametrize('provider,expected', [
    ('FeedInTariffEnergyCharts', {'kind': 'market', 'source': 'energycharts'}),
    ('FeedInTariffSMARD', {'kind': 'market', 'source': 'smard'}),
    ('FeedInTariffFixed', {'kind': 'fixed', 'price_ct': 8.2}),
    ('FeedInTariffDvhubOnline', {'kind': guided.CURRENT, 'provider': 'FeedInTariffDvhubOnline'}),
    ('FeedInTariffImport', {'kind': guided.CURRENT, 'provider': 'FeedInTariffImport'}),
    ('FeedInTariffTibber', {'kind': guided.CURRENT, 'provider': 'FeedInTariffTibber'}),
    ('FeedInTariffAkkudoktor', {'kind': guided.CURRENT, 'provider': 'FeedInTariffAkkudoktor'})])
def test_each_feed_in_provider_is_read_back_as_what_it_is(provider, expected):
    feedin = answers_from(loaded(price='ElecPriceFixed', feedin=provider), SITE)['feedin']
    assert {key: feedin[key] for key in expected} == expected


def test_a_fixed_feed_in_of_zero_is_no_payment():
    found = answers_from(loaded(price='ElecPriceFixed', feedin='FeedInTariffFixed', feedin_ct=0), SITE)
    assert found['feedin'] == {'kind': 'none'}


def test_what_the_setup_cannot_ask_for_is_told_in_words_in_every_language():
    found = answers_from(loaded(price='ElecPriceImport', feedin='FeedInTariffDvhubOnline'), SITE)
    for language, word in (('de', 'Wie in EOS eingestellt'), ('en', 'As set in EOS'), ('es', 'Como está en EOS')):
        words = tariff_text(language, found)
        assert word in words['tariff'] and 'ElecPriceImport' in words['tariff']
        assert word in words['feedin'] and 'FeedInTariffDvhubOnline' in words['feedin']


def test_plane_power_has_at_most_two_decimals():
    planes = [guided.plane('PV 1', 1.98619, 180, 30), guided.plane('PV 2', 6, 90, 30), guided.plane('PV 3', 3.8, 270, 30)]
    assert planes_text('de', planes).startswith('1,99 kWp nach Süd, 6 kWp nach Ost, 3,8 kWp nach West')
    assert planes_text('en', planes).startswith('1.99 kWp')
    assert '1,98619' not in planes_text('de', planes) and '1.98619' not in planes_text('en', planes)


@pytest.fixture
def setup_backend():
    backend = Backend()
    with patch('custom_components.eos_energiezentrale.energy.eos.setup.request', side_effect=backend.request):
        yield EOSSetup(EOS('http://eos')), backend


def confirm(setup, change=None):
    """The guide opened and confirmed: what it reads from EOS goes back, with ``change`` applied to the answers."""
    found = setup.load(HARDWARE, LOCATION)
    given = answers_from(found, LOCATION)
    if change:
        change(given)
    token = setup.preview(guided.fill_draft(found, given), HARDWARE)['token']
    setup.apply(token, HARDWARE)
    return given


def writes(backend):
    """The configuration changes sent to EOS."""
    return [payload for method, path, payload in backend.calls if method == 'PUT' and path == '/v1/config']


def fee_values(backend):
    return {key: [row['value'] for row in backend.current['elecfee']['elecfeefixed'][key]['windows']]
            for key in ('consumption_amt_kwh', 'consumption_percent_amt')}


@pytest.mark.parametrize('provider', ['ElecPriceResidualLoad', 'ElecPriceSMARD', 'ElecPriceAkkudoktor', 'ElecPriceEnergyCharts'])
def test_confirming_an_exchange_price_without_a_change_keeps_its_provider_and_fees(setup_backend, provider):
    setup, backend = setup_backend
    # The fee and the VAT of the supplier were set once, as the guide writes them.
    backend.current['elecprice'] = {'provider': 'ElecPriceEnergyCharts', 'providers': PRICE_PROVIDERS}
    confirm(setup, lambda given: given['tariff'].update(fee_ct=12.5, vat_percent=19.0))
    backend.current['elecprice']['provider'] = provider
    fees = fee_values(backend)
    backend.calls.clear()

    given = confirm(setup)

    assert given['tariff']['kind'] == 'dynamic'
    assert backend.current['elecprice']['provider'] == provider
    assert fee_values(backend) == fees == {'consumption_amt_kwh': [0.125], 'consumption_percent_amt': [19.0]}


def test_an_exchange_price_the_user_keeps_as_dynamic_stays_when_the_page_is_opened_again(setup_backend):
    setup, backend = setup_backend
    backend.current['elecprice'] = {'provider': 'ElecPriceResidualLoad', 'providers': PRICE_PROVIDERS}
    # The page "dynamic" writes its own answer without a provider; the provider EOS has still decides.
    confirm(setup, lambda given: given.update(tariff={'kind': 'dynamic', 'fee_ct': 9.0, 'bidding_zone': 'DE-LU', 'vat_percent': 19.0}))
    assert backend.current['elecprice']['provider'] == 'ElecPriceResidualLoad'
    assert fee_values(backend)['consumption_amt_kwh'] == [0.09]


def test_a_price_the_setup_cannot_ask_for_is_not_written_at_all(setup_backend):
    setup, backend = setup_backend
    backend.current['elecprice'] = {'provider': 'ElecPriceImport', 'providers': PRICE_PROVIDERS}

    given = confirm(setup)

    assert given['tariff'] == {'kind': guided.CURRENT, 'provider': 'ElecPriceImport'}
    assert backend.current['elecprice']['provider'] == 'ElecPriceImport'
    assert not any('elecprice' in payload for payload in writes(backend))
    assert not any('consumption_amt_kwh' in payload.get('elecfee', {}).get('elecfeefixed', {}) for payload in writes(backend))


def test_another_kind_picked_over_a_kept_price_replaces_it(setup_backend):
    setup, backend = setup_backend
    backend.current['elecprice'] = {'provider': 'ElecPriceImport', 'providers': PRICE_PROVIDERS}

    confirm(setup, lambda given: given.update(tariff={'kind': 'fixed', 'price_ct': 29.5}))

    assert backend.current['elecprice']['provider'] == 'ElecPriceFixed'


@pytest.mark.parametrize('provider', ['FeedInTariffDvhubOnline', 'FeedInTariffImport', 'FeedInTariffTibber'])
def test_a_feed_in_the_setup_cannot_ask_for_is_kept(setup_backend, provider):
    setup, backend = setup_backend
    backend.current['feedintariff'] = {'provider': provider, 'providers': FEEDIN_PROVIDERS}

    given = confirm(setup)

    assert given['feedin'] == {'kind': guided.CURRENT, 'provider': provider}
    assert backend.current['feedintariff']['provider'] == provider
    assert not any('feedintarifffixed' in payload.get('feedintariff', {}) for payload in writes(backend))


def test_direct_marketing_through_energy_charts_is_kept(setup_backend):
    setup, backend = setup_backend
    backend.current['feedintariff'] = {'provider': 'FeedInTariffEnergyCharts', 'providers': FEEDIN_PROVIDERS,
                                       'direct_marketing_enabled': True, 'energycharts': {'bidding_zone': 'DE-LU'}}

    given = confirm(setup)

    assert given['feedin']['kind'] == 'market' and given['feedin']['source'] == 'energycharts'
    assert backend.current['feedintariff']['provider'] == 'FeedInTariffEnergyCharts'
    assert backend.current['feedintariff']['direct_marketing_enabled'] is True


# --- A new exchange price in DE-LU is the residual-load forecast ------------------------------------------------------

def dynamic(zone='DE-LU', fee=12.5):
    return lambda given: given.update(tariff={'kind': 'dynamic', 'fee_ct': fee, 'bidding_zone': zone, 'vat_percent': 19.0})


def eos_with(backend, current, providers=None):
    """EOS with this price provider now (a fresh one has Tibber's or none) and these providers to choose from."""
    backend.current['elecprice'] = {'provider': current, 'providers': PRICE_PROVIDERS if providers is None else providers}


@pytest.mark.parametrize('current', ['ElecPriceTibber', 'ElecPriceFixed', 'ElecPriceImport'])
def test_a_new_exchange_price_in_de_lu_is_the_residual_load_forecast(setup_backend, current):
    setup, backend = setup_backend
    eos_with(backend, current)

    confirm(setup, dynamic())

    price = backend.current['elecprice']
    assert (price['provider'], price['energycharts']) == ('ElecPriceResidualLoad', {'bidding_zone': 'DE-LU'})
    # The supplier's fee and the VAT go to the fee settings, as for every exchange price.
    assert fee_values(backend) == {'consumption_amt_kwh': [0.125], 'consumption_percent_amt': [19.0]}


@pytest.mark.parametrize('zone', ['AT', 'CH', 'FR', 'NL'])
def test_a_new_exchange_price_in_another_zone_is_energy_charts(setup_backend, zone):
    setup, backend = setup_backend
    eos_with(backend, 'ElecPriceTibber')

    confirm(setup, dynamic(zone))

    price = backend.current['elecprice']
    assert (price['provider'], price['energycharts']) == ('ElecPriceEnergyCharts', {'bidding_zone': zone})


def test_an_eos_without_the_residual_load_forecast_gets_energy_charts(setup_backend):
    setup, backend = setup_backend
    eos_with(backend, 'ElecPriceTibber', [name for name in PRICE_PROVIDERS if name != 'ElecPriceResidualLoad'])

    confirm(setup, dynamic())

    assert backend.current['elecprice']['provider'] == 'ElecPriceEnergyCharts'
    assert backend.current['elecprice']['energycharts'] == {'bidding_zone': 'DE-LU'}


@pytest.mark.parametrize('current', ['ElecPriceEnergyCharts', 'ElecPriceResidualLoad', 'ElecPriceSMARD', 'ElecPriceAkkudoktor'])
def test_an_exchange_price_eos_has_stays_in_de_lu_when_the_guide_runs_again(setup_backend, current):
    setup, backend = setup_backend
    eos_with(backend, current)

    confirm(setup, dynamic(fee=9.0))

    assert backend.current['elecprice']['provider'] == current
    assert fee_values(backend)['consumption_amt_kwh'] == [0.09]


def schema_with_smard(backend):
    """The schema of an EOS that has the settings of SMARD (the fixture of EOS 0.4.1 has not)."""
    backend.api['components']['schemas']['ElecPriceCommonSettings-Input']['properties']['smard'] = {
        'type': 'object', 'properties': {'region': {'type': 'string'}, 'filter_id': {'type': 'integer'}}}


@pytest.mark.parametrize('region,written', [('AT', 'DE'), ('FR', 'DE'), ('DE', None), ('DE-LU', None), (None, None)])
def test_the_smard_region_is_only_corrected_when_it_does_not_fit(setup_backend, region, written):
    setup, backend = setup_backend
    schema_with_smard(backend)
    eos_with(backend, 'ElecPriceTibber')
    if region is not None:
        backend.current['elecprice']['smard'] = {'region': region, 'filter_id': 4169}

    confirm(setup, dynamic())

    sent = [payload['elecprice']['smard'] for payload in writes(backend) if 'smard' in payload.get('elecprice', {})]
    assert sent == ([{'region': written}] if written else [])
    if region is not None:
        assert backend.current['elecprice']['smard'] == {'region': written or region, 'filter_id': 4169}


def test_the_summary_names_the_forecast_only_for_the_residual_load_price():
    tariff = {'kind': 'dynamic', 'bidding_zone': 'DE-LU', 'fee_ct': 12.5, 'vat_percent': 19.0}
    answers = {'tariff': tariff, 'feedin': {'kind': 'none'}}
    for language, plain, forecast in (
            ('de', 'Börsenpreis DE-LU plus 12,5 ct/kWh und 19 % Mehrwertsteuer',
             'Börsenpreis DE-LU mit Preisprognose bis 5 Tage, plus 12,5 ct/kWh und 19 % Mehrwertsteuer'),
            ('en', 'Exchange price DE-LU plus 12.5 ct/kWh and 19 % VAT',
             'Exchange price DE-LU with a price forecast up to 5 days, plus 12.5 ct/kWh and 19 % VAT'),
            ('es', 'Precio de bolsa DE-LU más 12,5 ct/kWh y 19 % de IVA',
             'Precio de bolsa DE-LU con previsión de precios de hasta 5 días, más 12,5 ct/kWh y 19 % de IVA')):
        assert tariff_text(language, answers, 'ElecPriceResidualLoad')['tariff'] == forecast
        assert tariff_text(language, answers, 'ElecPriceEnergyCharts')['tariff'] == plain
        assert tariff_text(language, answers)['tariff'] == plain
    # Which provider the summary names is the one that is written.
    loaded_now = {'providers': {'elecprice': PRICE_PROVIDERS}, 'current_providers': {'elecprice': 'ElecPriceTibber'}}
    assert guided.market_provider(loaded_now, 'DE-LU') == 'ElecPriceResidualLoad'
    assert guided.market_provider(loaded_now, 'AT') == 'ElecPriceEnergyCharts'
    assert guided.market_provider({**loaded_now, 'providers': {'elecprice': ['ElecPriceEnergyCharts']}}, 'DE-LU') == 'ElecPriceEnergyCharts'

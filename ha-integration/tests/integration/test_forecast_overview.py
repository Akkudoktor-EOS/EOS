"""The forecast overview of EOS is read under the work lock, kept for five minutes and never breaks the panel."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError
from zoneinfo import ZoneInfo

from custom_components.eos_energiezentrale.bridge import forecast_overview as module
from custom_components.eos_energiezentrale.bridge.forecast_overview import ForecastOverview
from custom_components.eos_energiezentrale.energy.adapters.eos_api import EOS

PLAN_VALUE = {'terminal': None, 'objective': {'balance_eur': 1.25, 'total_eur': 1.25}}
# What the panel gets of it: the facts worked out here, not the figures EOS reported.
PLAN_FACTS = {'saving': None, 'cost': {'lines': [{'id': 'balance', 'amount_euro': 1.25}], 'total_euro': 1.25}}
OVERVIEW = {'timezone': 'Europe/Berlin', 'today': 1797462000000, 'pv': None, 'load': {'forecast': [[1797462000000, 400.0]]}}
HOUR = 3_600_000
PRICED = {**OVERVIEW, 'generated_at': 1797462000000 + 14 * HOUR, 'start': 1797462000000 - 7 * 24 * HOUR, 'end': 1797462000000 + 72 * HOUR,
          'price': {'price': [[1797462000000 + index * HOUR, 20 + index % 24] for index in range(48)]}}


class FakeCoordinator:
    """What the service uses of the coordinator: the work lock, the executor, EOS and the notices."""

    def __init__(self, *answers):
        self.closing = False
        self.work_lock = asyncio.Lock()
        self.eos = MagicMock()
        self.eos.forecast_overview.side_effect = list(answers)
        self.app = SimpleNamespace(config=SimpleNamespace(eos=self.eos, zone=ZoneInfo('Europe/Berlin')))
        self.hass = SimpleNamespace(async_add_executor_job=self.executor)
        self.notices = []
        self.successes = []

    async def executor(self, function, *arguments):
        return function(*arguments)

    def report_notice(self, area, code, details=None):
        self.notices.append((area, code, details))

    def report_success(self, area):
        self.successes.append(area)


class ForecastOverviewServiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_answer_is_read_once_and_kept_for_five_minutes(self):
        coordinator = FakeCoordinator(OVERVIEW, {**OVERVIEW, 'today': 1})
        service = ForecastOverview(coordinator)
        with patch.object(module, 'monotonic') as clock:
            clock.return_value = 1000.0
            first = await service.async_request({})
            clock.return_value = 1299.0
            kept = await service.async_request({})
            self.assertIs(kept, first)
            self.assertEqual(coordinator.eos.forecast_overview.call_count, 1)
            clock.return_value = 1301.0
            fresh = await service.async_request({})
        self.assertEqual(first['status'], 'available')
        self.assertEqual(first['overview'], OVERVIEW)
        self.assertIsNotNone(first['fetched_at'])
        self.assertEqual(fresh['overview']['today'], 1)
        self.assertEqual(coordinator.eos.forecast_overview.call_count, 2)
        self.assertEqual(coordinator.successes, ['plan_value', 'price_facts', 'forecast_overview'] * 2)

    async def test_the_plan_value_comes_with_the_overview_in_one_answer_as_facts(self):
        coordinator = FakeCoordinator(OVERVIEW)
        coordinator.eos.plan_value.return_value = PLAN_VALUE
        result = await ForecastOverview(coordinator).async_request({})
        self.assertEqual(result['plan_value'], PLAN_FACTS)
        self.assertEqual(result['overview'], OVERVIEW)
        coordinator.eos.plan_value.assert_called_once_with()
        self.assertEqual(coordinator.notices, [])
        self.assertEqual(coordinator.successes, ['plan_value', 'price_facts', 'forecast_overview'])

    async def test_the_price_facts_are_worked_out_for_the_windows_of_the_panel(self):
        coordinator = FakeCoordinator(PRICED)
        coordinator.eos.plan_value.return_value = None
        result = await ForecastOverview(coordinator).async_request({})
        self.assertEqual(sorted(result['price_facts']), ['1', '3', '7'])
        window = result['price_facts']['1']
        self.assertEqual(len(window['hours']), 48)
        self.assertEqual(window['hours'][0], [1797462000000, 20.0, 'low'])
        self.assertEqual(window['heat']['rows'][0]['day'], '2026-12-17')
        # An overview without a price has no price facts, and the answer says so.
        none = await ForecastOverview(FakeCoordinator(OVERVIEW)).async_request({})
        self.assertIsNone(none['price_facts'])

    async def test_an_eos_without_a_plan_value_gives_none_and_a_foreign_answer_is_ignored(self):
        for answer in (None, ['not', 'an', 'object']):
            coordinator = FakeCoordinator(OVERVIEW)
            coordinator.eos.plan_value.return_value = answer
            result = await ForecastOverview(coordinator).async_request({})
            self.assertIsNone(result['plan_value'])
            self.assertEqual(result['status'], 'available')

    async def test_a_read_error_of_the_plan_value_does_not_hide_the_forecasts_but_is_a_notice_of_its_own(self):
        for error in (OSError('http://private-host/secret'), ValueError('bad'), HTTPError('http://eos/x', 500, 'Error', {}, None)):
            coordinator = FakeCoordinator(OVERVIEW)
            coordinator.eos.plan_value.side_effect = error
            result = await ForecastOverview(coordinator).async_request({})
            self.assertEqual((result['status'], result['overview'], result['plan_value']), ('available', OVERVIEW, None))
            (area, code, details), = coordinator.notices
            self.assertEqual((area, code, details['exception']), ('plan_value', 'plan_value', type(error).__name__))
            self.assertNotIn('private', str(coordinator.notices))
            # The overview itself was read, so its notice is resolved; the one of the plan value stays.
            self.assertEqual(coordinator.successes, ['price_facts', 'forecast_overview'])

    async def test_an_answer_without_the_plan_value_because_reading_it_failed_is_not_kept(self):
        coordinator = FakeCoordinator(OVERVIEW, OVERVIEW)
        coordinator.eos.plan_value.side_effect = [OSError('down'), PLAN_VALUE]
        service = ForecastOverview(coordinator)
        with patch.object(module, 'monotonic') as clock:
            clock.return_value = 1000.0
            failed = await service.async_request({})
            # One second later, not five minutes: the next request reads again and brings the plan value.
            clock.return_value = 1001.0
            retried = await service.async_request({})
            clock.return_value = 1002.0
            kept = await service.async_request({})
        self.assertIsNone(failed['plan_value'])
        self.assertEqual(retried['plan_value'], PLAN_FACTS)
        self.assertIs(kept, retried)
        self.assertEqual(coordinator.eos.forecast_overview.call_count, 2)
        self.assertEqual(coordinator.eos.plan_value.call_count, 2)

    async def test_the_notice_of_the_plan_value_is_resolved_by_the_next_read_that_works(self):
        coordinator = FakeCoordinator(OVERVIEW, OVERVIEW)
        coordinator.eos.plan_value.side_effect = [OSError('down'), PLAN_VALUE]
        service = ForecastOverview(coordinator)
        with patch.object(module, 'monotonic') as clock:
            clock.return_value = 1000.0
            await service.async_request({})
            clock.return_value = 1001.0
            fresh = await service.async_request({})
        self.assertEqual(len(coordinator.notices), 1)
        self.assertEqual(coordinator.successes, ['price_facts', 'forecast_overview', 'plan_value', 'price_facts', 'forecast_overview'])
        self.assertEqual(fresh['plan_value'], PLAN_FACTS)

    async def test_facts_that_cannot_be_worked_out_drop_the_price_facts_not_the_page(self):
        for error in (OverflowError('date value out of range'), ValueError('bad'), KeyError('zone'), RecursionError()):
            coordinator = FakeCoordinator(PRICED)
            coordinator.eos.plan_value.return_value = PLAN_VALUE
            with patch.object(module, 'price_facts', side_effect=error):
                result = await ForecastOverview(coordinator).async_request({})
            self.assertEqual((result['status'], result['overview']), ('available', PRICED))
            self.assertIsNone(result['price_facts'])
            self.assertEqual(result['plan_value'], PLAN_FACTS)
            (area, code, details), = coordinator.notices
            self.assertEqual((area, code, details['exception']), ('price_facts', 'price_facts', type(error).__name__))
            self.assertNotIn('range', str(coordinator.notices))
            self.assertNotIn('price_facts', coordinator.successes)
            self.assertIn('forecast_overview', coordinator.successes)

    async def test_the_notice_of_the_price_facts_is_resolved_by_the_next_overview_they_can_read(self):
        coordinator = FakeCoordinator(PRICED, PRICED)
        coordinator.eos.plan_value.return_value = None
        service = ForecastOverview(coordinator)
        real = module.price_facts

        def flaky(*arguments):
            if work.call_count == 1:
                raise OverflowError('x')
            return real(*arguments)

        with patch.object(module, 'monotonic') as clock, patch.object(module, 'price_facts', side_effect=flaky) as work:
            clock.return_value = 1000.0
            broken = await service.async_request({})
            # The facts do not depend on a connection: the answer is kept like any other until it is five minutes old.
            clock.return_value = 1100.0
            self.assertIs(await service.async_request({}), broken)
            clock.return_value = 1301.0
            fresh = await service.async_request({})
        self.assertIsNone(broken['price_facts'])
        self.assertEqual(sorted(fresh['price_facts']), ['1', '3', '7'])
        self.assertEqual(len(coordinator.notices), 1)
        self.assertEqual(coordinator.successes.count('price_facts'), 1)
        self.assertEqual(work.call_count, 2)

    async def test_a_foreign_time_stamp_that_no_date_can_hold_does_not_break_the_overview(self):
        huge = {**PRICED, 'price': {'price': [[1e300, 5], [253_402_300_800_000, 6]] + PRICED['price']['price']}}
        coordinator = FakeCoordinator(huge)
        coordinator.eos.plan_value.return_value = None
        result = await ForecastOverview(coordinator).async_request({})
        self.assertEqual(result['status'], 'available')
        self.assertEqual(len(result['price_facts']['1']['hours']), 48)
        self.assertEqual(coordinator.notices, [])

    async def test_an_eos_without_plan_figures_is_no_fault(self):
        coordinator = FakeCoordinator(OVERVIEW)
        coordinator.eos.plan_value.return_value = None
        result = await ForecastOverview(coordinator).async_request({})
        self.assertIsNone(result['plan_value'])
        self.assertEqual(coordinator.notices, [])

    async def test_an_eos_without_the_overview_is_not_asked_for_the_plan_value(self):
        coordinator = FakeCoordinator(None)
        result = await ForecastOverview(coordinator).async_request({})
        self.assertNotIn('plan_value', result)
        coordinator.eos.plan_value.assert_not_called()

    async def test_an_eos_without_the_endpoint_is_unsupported_and_no_notice(self):
        coordinator = FakeCoordinator(None)
        result = await ForecastOverview(coordinator).async_request({})
        self.assertEqual(result, {'status': 'unsupported', 'overview': None, 'fetched_at': None})
        self.assertEqual(coordinator.notices, [])

    async def test_a_read_error_is_a_notice_without_details_of_the_error_and_is_not_kept(self):
        coordinator = FakeCoordinator(OSError('http://private-host/secret'), OVERVIEW)
        service = ForecastOverview(coordinator)
        failed = await service.async_request({})
        self.assertEqual(failed, {'status': 'unavailable', 'overview': None, 'fetched_at': None})
        (area, code, details), = coordinator.notices
        self.assertEqual((area, code, details['exception']), ('forecast_overview', 'forecast_overview', 'OSError'))
        self.assertNotIn('private', str(coordinator.notices))
        self.assertEqual(coordinator.successes, [])
        self.assertEqual((await service.async_request({}))['status'], 'available')
        self.assertEqual(coordinator.successes, ['plan_value', 'price_facts', 'forecast_overview'])

    async def test_an_answer_that_is_not_an_object_is_unavailable(self):
        coordinator = FakeCoordinator(['not', 'an', 'object'])
        result = await ForecastOverview(coordinator).async_request({})
        self.assertEqual(result['status'], 'unavailable')
        self.assertEqual(coordinator.notices[0][2]['exception'], 'ValueError')

    async def test_a_request_with_values_or_during_shutdown_is_refused_before_asking_eos(self):
        coordinator = FakeCoordinator(OVERVIEW)
        service = ForecastOverview(coordinator)
        with self.assertRaises(ValueError):
            await service.async_request({'past_days': 30})
        coordinator.closing = True
        with self.assertRaises(ValueError):
            await service.async_request({})
        coordinator.eos.forecast_overview.assert_not_called()

    async def test_shutdown_while_waiting_for_the_work_lock_refuses_the_request(self):
        coordinator = FakeCoordinator(OVERVIEW)
        async with coordinator.work_lock:
            pending = asyncio.create_task(ForecastOverview(coordinator).async_request({}))
            await asyncio.sleep(0)
            self.assertFalse(pending.done())
            coordinator.closing = True
        with self.assertRaises(ValueError):
            await pending
        coordinator.eos.forecast_overview.assert_not_called()

    async def test_the_read_waits_for_the_work_lock_of_the_poll(self):
        coordinator = FakeCoordinator(OVERVIEW)
        async with coordinator.work_lock:
            pending = asyncio.create_task(ForecastOverview(coordinator).async_request({}))
            await asyncio.sleep(0)
            self.assertFalse(pending.done())
            coordinator.eos.forecast_overview.assert_not_called()
        self.assertEqual((await pending)['status'], 'available')


class EOSClientTests(unittest.TestCase):
    def test_the_window_is_asked_in_days(self):
        with patch('custom_components.eos_energiezentrale.energy.adapters.eos_api.request', return_value=OVERVIEW) as request:
            self.assertEqual(EOS('http://eos:8503').forecast_overview(), OVERVIEW)
            EOS('http://eos:8503').forecast_overview(2, 1)
        self.assertEqual([call.args[0] for call in request.call_args_list], [
            'http://eos:8503/v1/prediction/overview?past_days=7&future_days=3',
            'http://eos:8503/v1/prediction/overview?past_days=2&future_days=1'])

    def test_an_eos_that_does_not_know_the_endpoint_gives_none_and_other_errors_are_raised(self):
        url = 'http://eos:8503/v1/prediction/overview'
        with patch('custom_components.eos_energiezentrale.energy.adapters.eos_api.request',
                   side_effect=HTTPError(url, 404, 'Not Found', {}, None)):
            self.assertIsNone(EOS('http://eos:8503').forecast_overview())
        with patch('custom_components.eos_energiezentrale.energy.adapters.eos_api.request',
                   side_effect=HTTPError(url, 500, 'Server Error', {}, None)):
            with self.assertRaises(HTTPError):
                EOS('http://eos:8503').forecast_overview()

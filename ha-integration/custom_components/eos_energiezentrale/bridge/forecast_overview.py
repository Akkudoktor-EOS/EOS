"""The forecast overview of EOS for the Forecasts page, read on demand and kept for a few minutes.

EOS prepares the forecasts, the measured values next to them and the plan (``GET /v1/prediction/overview``);
the browser never talks to EOS. This service reads the answer through the integration's EOS connection,
under the work lock like every other EOS request, and keeps it for five minutes, so reloads and several
open panels cost one request. The facts the page states are worked out here, not in the browser: the price levels,
the cheapest stretch and the price as days by hours (``price_facts``, from the overview itself) and what the battery
left at the plan end saves and what the plan cost is made of (``plan_value``, from the answer of the optimizer);
without the latter the page is complete as before.
"""
import asyncio
from datetime import datetime, timezone
from http.client import HTTPException
from time import monotonic

from ..energy.sdk.issues import failure_details
from ..energy.views.forecast_facts import plan_facts, price_facts

OVERVIEW_REFRESH_S = 300


class ForecastOverview:
    def __init__(self, coordinator):
        self.coordinator = coordinator
        self.lock = asyncio.Lock()
        # (monotonic time read, answer of the panel) of the last answer that was not an error.
        self.cached = None

    async def async_request(self, values):
        """``available`` with the overview, ``unsupported`` for an EOS without it, ``unavailable`` on a read error."""
        coordinator = self.coordinator
        if values or coordinator.closing:
            raise ValueError('Invalid forecast overview request')
        async with self.lock:
            if self.cached is not None and monotonic() - self.cached[0] < OVERVIEW_REFRESH_S:
                return self.cached[1]
            async with coordinator.work_lock:
                if coordinator.closing:
                    raise ValueError('Integration is stopping')
                try:
                    overview = await coordinator.hass.async_add_executor_job(coordinator.app.config.eos.forecast_overview)
                    if overview is not None and not isinstance(overview, dict):
                        raise ValueError('Invalid EOS forecast overview')
                except (OSError, ValueError, HTTPException) as error:
                    # The previous answer stays on the page; the next request asks EOS again.
                    coordinator.report_notice('forecast_overview', 'forecast_overview', failure_details(error))
                    return {'status': 'unavailable', 'overview': None, 'fetched_at': None}
                value = await self.read_plan_value() if overview is not None else None
                # Loading a time zone reads a file, so the facts are worked out in the executor.
                facts = (await coordinator.hass.async_add_executor_job(price_facts, overview, coordinator.app.config.zone)
                         if overview is not None else None)
            coordinator.report_success('forecast_overview')
            result = {'status': 'available' if overview is not None else 'unsupported', 'overview': overview,
                      'fetched_at': datetime.now(timezone.utc).isoformat() if overview is not None else None}
            if overview is not None:
                result['plan_value'] = value
                result['price_facts'] = facts
            self.cached = (monotonic(), result)
            return result

    async def read_plan_value(self):
        """What the battery left at the plan end saves and what the plan cost is made of; None where EOS has none.

        A read error does not hide the forecasts: the answer is kept without it, the failure is reported as a notice
        of its own (``plan_value``, resolved by the next read that works) and the next read asks again.
        """
        coordinator = self.coordinator
        try:
            value = await coordinator.hass.async_add_executor_job(coordinator.app.config.eos.plan_value)
        except (OSError, ValueError, HTTPException) as error:
            coordinator.report_notice('plan_value', 'plan_value', failure_details(error))
            return None
        coordinator.report_success('plan_value')
        return plan_facts(value)

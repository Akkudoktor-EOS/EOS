"""The forecast overview of EOS for the Forecasts page, read on demand and kept for a few minutes.

EOS prepares the forecasts, the measured values next to them and the plan (``GET /v1/prediction/overview``);
the browser never talks to EOS. This service reads the answer through the integration's EOS connection,
under the work lock like every other EOS request, and keeps it for five minutes, so reloads and several
open panels cost one request. The worth of the battery left at the plan end and the parts of the objective of the
plan (``plan_value``) come from the answer of the optimizer with it; without them the page is complete as before.
"""
import asyncio
from datetime import datetime, timezone
from http.client import HTTPException
import logging
from time import monotonic

from ..energy.sdk.issues import failure_details

_LOGGER = logging.getLogger(__name__)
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
            coordinator.report_success('forecast_overview')
            result = {'status': 'available' if overview is not None else 'unsupported', 'overview': overview,
                      'fetched_at': datetime.now(timezone.utc).isoformat() if overview is not None else None}
            if overview is not None:
                result['plan_value'] = value
            self.cached = (monotonic(), result)
            return result

    async def read_plan_value(self):
        """The worth of the battery left at the plan end and the parts of the objective; None where EOS has none.

        A read error does not hide the forecasts: the answer is kept without it and the next read asks again.
        """
        try:
            value = await self.coordinator.hass.async_add_executor_job(self.coordinator.app.config.eos.plan_value)
        except (OSError, ValueError, HTTPException) as error:
            _LOGGER.debug('EOS plan value is unavailable: %s', type(error).__name__)
            return None
        return value if isinstance(value, dict) else None

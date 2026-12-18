"""Measured history for the panel: the local minute history and the optional InfluxDB series.

InfluxDB is read at most every five minutes under its own lock, so a slow or unreachable
database never blocks control and concurrent panel requests do not query it twice.
"""
import asyncio
from datetime import datetime, timezone
from time import monotonic

from ..energy.adapters.history import influx_series

INFLUX_REFRESH_S = 300


class HistoryService:
    def __init__(self, coordinator):
        self.coordinator = coordinator
        self.lock = asyncio.Lock()
        self.influx_at = float('-inf')
        self.influx_rows = []
        self.influx_error = False
        # Local histories of the last poll for the mode timeline (executor-read, used in the loop).
        self.for_view = {'local': [], 'vehicles': {}}

    def read_for_view(self, now):
        """Executor only: local histories of the site and its vehicles."""
        app = self.coordinator.app
        local = app.history.read(now)
        self.for_view = {'local': local, 'vehicles': app.vehicle_histories(now)
                         if callable(getattr(type(app), 'vehicle_histories', None)) else {}}
        return local

    async def async_request(self):
        coordinator = self.coordinator
        app = coordinator.app
        async with self.lock:
            if coordinator.closing:
                raise ValueError('Integration is stopping')
            if monotonic() - self.influx_at >= INFLUX_REFRESH_S:
                self.influx_at = monotonic()
                try:
                    rows = await coordinator.hass.async_add_executor_job(influx_series, app.config)
                except Exception as error:
                    self.influx_error = True
                    coordinator.report_failure('influx_history', error, 'history_unavailable')
                else:
                    self.influx_rows = rows
                    self.influx_error = False
                    coordinator.report_success('influx_history')
            async with coordinator.work_lock:
                if coordinator.closing:
                    raise ValueError('Integration is stopping')

                def read():
                    now = datetime.now(timezone.utc)
                    status = ('local_history' if not app.config.influx.url else 'fetch_failed' if self.influx_error
                              else 'history_available' if self.influx_rows else 'no_samples')
                    result = {'local': app.history.read(now), 'influx': self.influx_rows,
                              'influx_error': self.influx_error, 'status': status}
                    if callable(getattr(type(app), 'vehicle_histories', None)):
                        result['vehicles'] = app.vehicle_histories(now)
                    return result
                return await coordinator.hass.async_add_executor_job(read)

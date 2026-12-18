"""Start page: stored layout, tile values and the native tile sensors enabled in HA.

Month, year and comparison values come from accounting reports that are reused for a few
minutes; live and today's values are computed from the current snapshot without I/O.
"""
from datetime import datetime
from pathlib import Path
import sqlite3
from time import monotonic

from ..energy.sdk.failures import BackendError
from ..energy.views.overview_layout import (
    consumer_options, default_layout, live_values, load_layout, needs_period_reports, periods, previous_date,
    previous_periods, save_layout, tile_key, tile_values, validate_layout,
)

# Reports of the start page are reused for this long.
REPORT_CACHE_S = 300
# Month, year and comparison values of enabled tile sensors are refreshed at this interval.
TILE_REFRESH_S = 900


class OverviewService:
    def __init__(self, coordinator):
        self.coordinator = coordinator
        # Read once in the executor; until then the default layout applies.
        self.layout = None
        self.reports = {}
        # Native tile sensors that are enabled in HA, and their month/year/comparison values.
        self.tile_entities = {}
        self.tile_period_values = {}
        self.tile_refresh_task = None
        self.tile_refresh_at = float('-inf')

    @property
    def zone(self):
        return self.coordinator.app.config.zone

    def _path(self):
        return Path(self.coordinator.app.config.directory) / 'overview.json'

    def load(self):
        """Stored start page layout (executor only); an unreadable file falls back to the default."""
        if self.layout is None:
            layout, error = load_layout(self._path())
            if error is None:
                self.coordinator.report_success('overview_layout')
            else:
                self.coordinator.report_failure('overview_layout', error, 'overview_layout_invalid')
            self.layout = layout
        return self.layout

    def view(self, data, reports, layout=None, previous=None):
        """Layout, choices and tile values; no I/O, so the event loop may call it too."""
        if layout is None:
            layout = self.layout if self.layout is not None else default_layout()
        now = datetime.now(self.zone)
        values = {**live_values(layout, data, now), **tile_values(layout, reports, previous, now)}
        if previous is None:
            # Comparisons need the previous period, which only the "overview" request loads.
            values = {key: value for key, value in values.items() if not key.startswith('cost_compare:')}
        return {'layout': layout, 'default': default_layout(),
                'consumers': consumer_options(data.get('features'), data.get('vehicles')), 'values': values}

    async def _report(self, period, previous=False):
        """Report of the current (or previous) period for the start page, reused for five minutes."""
        coordinator = self.coordinator
        today = datetime.now(self.zone).date()
        key = (period, previous, today.isoformat(), coordinator.accounting.revision)
        cached = self.reports.get(key)
        if cached is not None and monotonic() - cached[0] < REPORT_CACHE_S:
            return cached[1]
        request = {'period': period, 'date': previous_date(period, today).isoformat()} if previous else {'period': period}
        try:
            report = await coordinator.async_accounting(request)
        except (OSError, sqlite3.Error, ValueError, TypeError, KeyError) as error:
            coordinator.report_failure('overview', error, 'report_unavailable')
            return None
        coordinator.report_success('overview')
        self.reports = {item: value for item, value in self.reports.items() if item[2:] == key[2:]}
        self.reports[key] = (monotonic(), report)
        return report

    async def _period_reports(self, items, data):
        reports, previous = {}, {}
        for period in periods(items):
            reports[period] = data.get('accounting') if period == 'day' else await self._report(period)
        for period in previous_periods(items):
            previous[period] = await self._report(period, previous=True)
        return reports, previous

    async def async_request(self, values):
        """Start page layout with the values of all its tiles.

        ``layout`` saves a layout first; ``preview`` only computes the values of an edited,
        unsaved layout for the editor and leaves the stored one unchanged.
        """
        coordinator = self.coordinator
        if coordinator.closing:
            raise ValueError('Integration is stopping')
        if values and values.keys() not in ({'layout'}, {'preview'}):
            raise BackendError('Unknown start page fields', reason='unknown_fields')
        save = 'layout' in values
        if 'preview' in values:
            layout = validate_layout(values['preview'])
        else:
            async with coordinator.work_lock:
                def run():
                    if save:
                        checked = validate_layout(values['layout'])
                        save_layout(self._path(), checked)
                        self.layout = checked
                        coordinator.report_success('overview_layout')
                    return self.load()
                layout = await coordinator.hass.async_add_executor_job(run)
        data = coordinator.data or {}
        reports, previous = await self._period_reports(layout, data)
        result = self.view(data, reports, layout, previous)
        if save and coordinator.data:
            # The next snapshot shows the saved layout at once, before the next poll.
            coordinator.data = {**coordinator.data,
                                'overview': self.view(coordinator.data, {'day': coordinator.data.get('accounting')})}
        return result

    # Native tile sensors ---------------------------------------------------------------------
    def register_tile(self, item):
        """An enabled tile sensor; its month or year values are computed from now on."""
        key = tile_key(item)
        first = key not in self.tile_entities
        self.tile_entities[key] = item
        if first and needs_period_reports(item):
            # A newly enabled sensor gets its value soon instead of after the next interval.
            self.tile_refresh_at = float('-inf')

    def unregister_tile(self, item):
        self.tile_entities.pop(tile_key(item), None)
        self.tile_period_values.pop(tile_key(item), None)

    def tile_value(self, key):
        return self.tile_period_values.get(key) or ((self.coordinator.data or {}).get('tile_entities') or {}).get(key)

    def tile_entity_values(self, data):
        """Live and today's values of the enabled tile sensors; no I/O."""
        items = [item for item in self.tile_entities.values() if not needs_period_reports(item)]
        if not items:
            return {}
        now = datetime.now(self.zone)
        return {**live_values(items, data, now), **tile_values(items, {'day': data.get('accounting')}, None, now)}

    def schedule_tile_refresh(self):
        items = [item for item in self.tile_entities.values() if needs_period_reports(item)]
        if (not items or self.coordinator.closing or monotonic() - self.tile_refresh_at < TILE_REFRESH_S
                or (self.tile_refresh_task and not self.tile_refresh_task.done())):
            return
        self.tile_refresh_at = monotonic()
        self.tile_refresh_task = self.coordinator.hass.async_create_background_task(
            self._refresh_tiles(items), 'EOS tile sensor refresh')

    async def _refresh_tiles(self, items):
        """Month, year and comparison values of the enabled tile sensors, outside the control lock."""
        coordinator = self.coordinator
        reports, previous = await self._period_reports(items, coordinator.data or {})
        if coordinator.closing:
            return
        self.tile_period_values = tile_values(items, reports, previous, datetime.now(self.zone))
        coordinator.async_update_listeners()

    def cancel(self):
        if self.tile_refresh_task and not self.tile_refresh_task.done():
            self.tile_refresh_task.cancel()

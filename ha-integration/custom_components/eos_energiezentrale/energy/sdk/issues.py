"""Privacy-safe failure details, grace for short communication problems and the issue log."""
from collections import deque
from datetime import datetime, timezone
import json
import logging
import re
from pathlib import Path
from threading import RLock
from traceback import walk_tb
from urllib.error import HTTPError, URLError

from .failures import (
    BackendError, PluginParameterError, HardwareAPIError, REASONS, FIELDS, TRANSPORT_REASONS, IDLE_REASONS,
    DEVICE_STATE_REASONS,
)
from .measurements import MEASUREMENT_KEYS
from .values import instant

# Short EOS communication failures (e.g. EOS busy optimizing) are shown only once they last.
EOS_ISSUE_GRACE_S = 120
# A device read failing on a short communication problem is bridged by control and
# shown only once it lasts this long (controller.READ_HOLD_S, plugin_diagnostics).
DEVICE_READ_GRACE_S = 30
# A device failure counts as lasting only while it recurs: control reads and commands
# a device at least once per regulation interval (at most 120 s). A failure after a
# longer quiet spell, e.g. of a command not sent in the meantime, starts a new grace.
DEVICE_FAILURE_GAP_S = DEVICE_READ_GRACE_S + 120
TRANSIENT_HTTP_STATUSES = frozenset({408, 409, 423, 429, 500, 502, 503, 504})
TRANSIENT_EXCEPTIONS = frozenset({'TimeoutError', 'URLError', 'ConnectionError', 'ConnectionRefusedError',
    'ConnectionResetError', 'ConnectionAbortedError', 'BrokenPipeError', 'RemoteDisconnected', 'IncompleteRead'})


def failure_details(error):
    """Never retain raw exceptions, URLs, response bodies or configuration."""
    result = {'exception': type(error).__name__}
    if isinstance(error, HTTPError):
        result['http_status'] = error.code
    if isinstance(error, URLError) and isinstance(error.reason, Exception):
        result['cause'] = type(error.reason).__name__
    nested = error.__cause__ or error.__context__
    for _ in range(4):
        if not isinstance(nested, Exception):
            break
        result['cause'] = type(nested).__name__
        if isinstance(nested, HTTPError):
            result['http_status'] = nested.code
        if isinstance(nested, URLError) and isinstance(nested.reason, Exception):
            result['cause'] = type(nested.reason).__name__
        nested = nested.__cause__ or nested.__context__
    if isinstance(error, (BackendError, HardwareAPIError)):
        result.update(reason=error.reason, fields=error.fields)
    elif isinstance(getattr(error, 'reason', None), str) and error.reason in TRANSPORT_REASONS | DEVICE_STATE_REASONS:
        # Modbus transport or device state: the fixed cause and the exception code, never the request or values.
        result['reason'] = error.reason
        code = getattr(error, 'exception_code', None)
        if type(code) is int and 0 < code < 256:
            result['exception_code'] = code
    if isinstance(error, PluginParameterError) and isinstance(error.parameter, str):
        result['parameter'] = safe_kind(error.parameter)
    if isinstance(getattr(error, 'plugin_identifier', None), str):
        result['plugin'] = safe_kind(error.plugin_identifier)
    if error.__traceback__ is not None:
        result['trace'] = [{'module':Path(frame.f_code.co_filename).stem, 'function':frame.f_code.co_name, 'line':line}
                           for frame, line in list(walk_tb(error.__traceback__))[-8:]]
    return result


def transient_failure(details):
    """A timeout, a refused or dropped connection or a temporary HTTP status."""
    if not isinstance(details, dict):
        return False
    return (details.get('http_status') in TRANSIENT_HTTP_STATUSES
            or details.get('exception') in TRANSIENT_EXCEPTIONS or details.get('cause') in TRANSIENT_EXCEPTIONS)


class TransientGrace:
    """Hold back a short communication failure until it lasts ``seconds``.

    Any other failure is visible at once. A visible failure stays visible until it
    ends, also when its cause becomes transient, so a notice does not flap. With
    ``gap``, a failure reported again only after more than ``gap`` seconds counts as
    a new one, so an earlier isolated failure does not make a single one visible.
    """

    def __init__(self, seconds=EOS_ISSUE_GRACE_S, gap=None):
        self.seconds = seconds
        self.gap = gap
        self.since = {}
        self.shown = set()
        self.last = {}

    def visible(self, key, details, now, brief=None):
        """``brief`` overrides whether ``details`` describe a short problem."""
        last, self.last[key] = self.last.get(key), now
        if self.gap is not None and last is not None and not 0 <= (now - last).total_seconds() <= self.gap:
            self.since.pop(key, None)
            self.shown.discard(key)
        if key in self.shown:
            return True
        if not (transient_failure(details) if brief is None else brief):
            self.since.pop(key, None)
            self.shown.add(key)
            return True
        since = self.since.setdefault(key, now)
        if now < since:
            self.since[key] = since = now
        if (now - since).total_seconds() >= self.seconds:
            self.since.pop(key, None)
            self.shown.add(key)
            return True
        return False

    def clear(self, key):
        self.since.pop(key, None)
        self.shown.discard(key)
        self.last.pop(key, None)

    def retain(self, keys):
        """Forget every failure that is no longer present."""
        for key in (set(self.since) | self.shown | set(self.last)) - set(keys):
            self.clear(key)


def safe_kind(value):
    return value if isinstance(value, str) and re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,63}', value) else 'unavailable'


class IssueLog:
    """Log transitions without poll spam; keep a bounded, privacy-safe history."""
    def __init__(self, logger=None):
        self.logger = logger or logging.getLogger('custom_components.eos_energiezentrale')
        self.groups = {}
        self.events = deque(maxlen=50)
        self.since = {}
        self.lock = RLock()

    def update(self, group, notices):
        with self.lock:
            self._update(group, notices)

    def _update(self, group, notices):
        current = {}
        for item in notices:
            details = item.get('details', {})
            safe = {'code': safe_kind(item['code']), 'scope': item.get('scope', 'system'),
                'severity': item.get('severity', 'warning'),
                'details': {key: safe_kind(details[key]) for key in ('exception', 'cause') if key in details}}
            status = details.get('http_status')
            if type(status) is int and 100 <= status <= 599:
                safe['details']['http_status'] = status
            if details.get('reason') in REASONS:
                safe['details']['reason'] = details['reason']
                safe['details']['fields'] = sorted(key for key in details.get('fields', []) if key in FIELDS)
            elif details.get('reason') in TRANSPORT_REASONS | DEVICE_STATE_REASONS | IDLE_REASONS:
                safe['details']['reason'] = details['reason']
            if details.get('trace'):
                safe['details']['trace'] = [{'module':safe_kind(frame.get('module')),
                    'function':safe_kind(frame.get('function')), 'line':frame['line']}
                    for frame in details['trace'][-8:] if type(frame.get('line')) is int and 0 < frame['line'] < 1000000]
            if details.get('stage'):
                safe['details']['stage'] = safe_kind(details['stage'])
            if details.get('parameter'):
                safe['details']['parameter'] = safe_kind(details['parameter'])
            for key in ('unit','address','count','exception_code'):
                value = details.get(key)
                if type(value) is int and 0 <= value <= 65535:
                    safe['details'][key] = value
            if item.get('plugin'):
                safe['plugin'] = safe_kind(item['plugin'])
            if item.get('missing_controls'):
                safe['missing_controls'] = sorted(key for key in item['missing_controls'] if key in
                    {'phases','amps','step','maximum','max_phases','nominal_voltage'})
            if item.get('control_problems'):
                safe['control_problems'] = [{'parameter':row['parameter'],'reason':safe_kind(row.get('reason'))}
                    for row in item['control_problems'] if row.get('parameter') in
                    {'status','plugged','enable','current','phases','phase_feedback','step','maximum'}]
            if item.get('measurements'):
                safe['measurements'] = sorted(key for key in item['measurements'] if key in MEASUREMENT_KEYS)
            if item.get('source_problems'):
                safe['source_problems'] = [{'measurement':row['measurement'], 'reason':safe_kind(row.get('reason')),
                    'max_age_s':row['max_age_s'] if type(row.get('max_age_s')) is int else None}
                    for row in item['source_problems'] if row.get('measurement') in MEASUREMENT_KEYS]
            current[item['id']] = safe
        previous = self.groups.get(group, {})
        for key, item in current.items():
            def signature(value):
                if value is None:
                    return None
                details = value['details']
                return {**value, 'details':{**details, 'trace':details.get('trace', [])[-1:]}}
            if key not in previous:
                self.since[(group, key)] = datetime.now(timezone.utc).isoformat()
            if signature(previous.get(key)) != signature(item):
                self._event('active' if key not in previous else 'changed', item, key, self.since.get((group, key)), group)
        for key, item in previous.items():
            if key not in current:
                self._event('resolved', item, key, self.since.pop((group, key), None), group)
        self.groups[group] = current

    def active_since(self, group):
        """First activation per notice id; cause changes keep the original time."""
        with self.lock:
            return {key: since for (name, key), since in self.since.items() if name == group}

    def recently_resolved(self, group, now, *, hours=24, limit=5):
        """Resolved notices of one group for display, newest first, without details."""
        with self.lock:
            result = []
            for event in reversed(self.events):
                at = instant(event.get('at'))
                if (event.get('state') != 'resolved' or event.get('group') != group or at is None
                        or not 0 <= (now - at).total_seconds() <= hours * 3600):
                    continue
                result.append({key: event[key] for key in ('id', 'code', 'scope', 'severity', 'at', 'since')
                               if event.get(key) is not None})
                if len(result) >= limit:
                    break
            return result

    def _event(self, state, item, key=None, since=None, group=None):
        event = {'state': state, **item, 'at': datetime.now(timezone.utc).isoformat()}
        if isinstance(group, str):
            event['group'] = group
        if isinstance(key, str) and re.fullmatch(r'[A-Za-z0-9_/]{1,80}', key):
            event['id'] = key
        if since is not None:
            event['since'] = since
        self.events.append(event)
        level = logging.INFO if state == 'resolved' or item['severity'] == 'info' else logging.ERROR if item['severity'] == 'error' else logging.WARNING
        self.logger.log(level, 'EOS issue %s: %s', state, json.dumps(item, sort_keys=True))

    def diagnostics(self):
        with self.lock:
            return {'active': [item for group in self.groups.values() for item in group.values()],
                    'history': list(self.events)}

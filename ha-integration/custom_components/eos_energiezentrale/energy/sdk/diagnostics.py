"""Plugin read incidents, including partial/empty returns, without private data."""
from datetime import datetime, timezone
from functools import wraps
from .contracts import BatteryReading, WallboxReading, PluginInfo
from .issues import (
    DEVICE_FAILURE_GAP_S, DEVICE_READ_GRACE_S, IssueLog, TransientGrace, failure_details,
    transient_failure,
)
from .states import reading, report_time, measurement_max_age
from .values import number
from .failures import GridChargeUnavailable, brief_device_failure


def entity_reading(plugin, states, now, key, kind, age, measurements, units=None):
    """Keep the original HA read contract and retain only its safe failure cause."""
    entity=plugin.ids[key];row=states.get(entity,{})
    if kind == 'power' and tuple(measurements) == ('solar',):
        kind = 'solar'
    age = measurement_max_age(kind, row.get('state'), age, row.get('attributes',{}).get('unit_of_measurement'))
    value=reading(states,entity,now,kind,age)
    stamp=report_time(states,entity)
    if units is not None and row.get('attributes',{}).get('unit_of_measurement') not in units:
        value=None
    if value is None:
        reason=('entity_missing' if entity not in states else
            'state_unavailable' if row.get('state') in (None,'unknown','unavailable') else
            'invalid_value' if number(row.get('state')) is None else
            'sample_missing' if stamp is None else 'future_sample' if stamp>now else
            'stale' if (now-stamp).total_seconds()>=age else 'unit_invalid')
        for measurement in measurements:
            plugin._source_problems[measurement]={'reason':reason,'max_age_s':age}
    return value


def partial_read_failure(plugin, error, stage):
    failures = getattr(plugin, '_partial_read_failures', None)
    if failures is not None:
        failures.append({**failure_details(error), 'stage':stage})


def report_plugin_read(plugin, missing=(), *, error=None, controls=(), problems=(), control_problems=(), stage=None, scope=None, group='read', status=None, include_partial=True, context=None, failure_code='plugin_read_failed', severity='warning', now=None, brief=None):
    info = getattr(plugin, 'info', None)
    if not isinstance(info, PluginInfo) or info.identifier in {'none','devices'}:
        return
    log = getattr(plugin, '_telemetry_log', None)
    if log is None:
        plugin._telemetry_log = log = IssueLog()
    details = failure_details(error) if error is not None else {}
    partial = getattr(plugin, '_partial_read_failures', ()) if include_partial else ()
    if not details and partial:
        details = dict(partial[0])
    if stage:
        details['stage'] = stage
    if context is None:
        diagnostics = getattr(plugin, 'read_diagnostics', None)
        context = diagnostics.get('failure') if isinstance(diagnostics, dict) else None
    if isinstance(context, dict):
        details.update({key:context[key] for key in ('stage','parameter','unit','address','count','exception_code','reason')
                        if key in context})
    code = (failure_code if error is not None or partial else
            'plugin_device_error' if status == 'error' else
            'plugin_unavailable' if status in {'unknown','unavailable'} else
            'plugin_measurements_incomplete' if missing or controls else None)
    if now is not None:
        # A device read failing on a short communication problem is bridged by
        # control and becomes a notice and log entry only once it lasts.
        grace = getattr(plugin, '_read_grace', None)
        if grace is None:
            plugin._read_grace = grace = TransientGrace(DEVICE_READ_GRACE_S, DEVICE_FAILURE_GAP_S)
        if code is None:
            grace.clear(group)
        elif not grace.visible(group, details, now, brief=(
                (transient_failure(details) if brief is None else brief) if code == failure_code else
                # A charging wallbox that answers without its power is bridged like a timeout.
                code == 'plugin_measurements_incomplete' and status == 'charging' and set(missing) == {'car'}
                and not controls and all(problem.get('reason') == 'not_reported' for problem in problems))):
            code = None
    log.update(group, [{'id':group, 'code':code, 'plugin':info.identifier, 'severity':severity,
        'scope':scope or getattr(plugin, 'diagnostic_scope', 'plugin/' + info.kind),
        'measurements':sorted(missing), 'missing_controls':sorted(controls), 'source_problems':list(problems),
        'control_problems':list(control_problems), 'details':details}]
        if code else [])
    plugin.telemetry_status = log.diagnostics()['active']


def plugin_operation(operation):
    """Preserve command behavior while logging per-device failures and recovery."""
    def decorate(method):
        @wraps(method)
        def checked(plugin, *args, **kwargs):
            previous=getattr(plugin,'_operation_context',{})
            plugin._operation_context = {}
            scope = getattr(plugin, 'diagnostic_scope', 'plugin/' + plugin.info.kind) + '/' + operation
            try:
                result = method(plugin, *args, **kwargs)
            except GridChargeUnavailable:
                # A refused grid charge is no device failure: control holds the charge
                # instead and shows its own warning (Controller.apply_battery).
                raise
            except Exception as error:
                context=getattr(error,'_plugin_failure_context',None)
                if context is None:
                    error._plugin_failure_context=context=dict(plugin._operation_context)
                # A command that briefly lacked its confirmation is retried by control and
                # becomes a notice only once it lasts, like a short read failure.
                report_plugin_read(plugin, error=error, group=operation, scope=scope, include_partial=False,
                    context={'stage':operation, **context}, failure_code='plugin_operation_failed', severity='error',
                    now=datetime.now(timezone.utc), brief=brief_device_failure(error))
                raise
            finally:
                plugin._operation_context=previous
            # False means that phase feedback is still pending, not confirmed.
            if result is not False:
                report_plugin_read(plugin, group=operation, context={}, include_partial=False,
                                   now=datetime.now(timezone.utc))
            return result
        return checked
    return decorate


def checked_plugin_read(plugin, now, collect):
    plugin._partial_read_failures = []
    try:
        result, raw = collect()
    except Exception as error:
        report_plugin_read(plugin, error=error, now=now)
        raise
    # Containers report each physical child separately, including the legacy pool.
    if getattr(plugin, 'site', None) is not None:
        return result
    expected = set(getattr(plugin, 'measurement_keys', ()))
    core, controls, status = {}, [], None
    if isinstance(result, BatteryReading):
        core = {'battery_soc':result.soc, 'battery_charge':result.charge, 'battery_discharge':result.discharge}
    elif isinstance(result, WallboxReading):
        core, status = {'car':result.watts}, result.status
        # A wallbox that is only measured has no current or phases to report.
        if result.plugged and getattr(plugin.features, 'control', True) is not False:
            controls = [key for key in ('phases','amps','step','maximum') if getattr(result,key) is None]
            if getattr(plugin.features, 'optional_connection', False):
                controls += [key for key in ('max_phases','nominal_voltage') if getattr(result,key) is None]
    missing = {key for key in expected if (core[key] if key in core else
               getattr(result.measurements.get(key), 'value', None)) is None}
    problems = []
    for key in sorted(missing):
        source_problem = getattr(plugin, '_source_problems', {}).get(key)
        if source_problem:
            problems.append({'measurement':key, **source_problem})
            continue
        if key in core:
            attribute = {'battery_soc':'soc','battery_charge':'charge','battery_discharge':'discharge','car':'watts'}[key]
            value = getattr(raw, attribute)
            stamp = getattr(raw, 'sample' if key == 'car' else attribute+'_sample')
            age = getattr(plugin, 'soc_max_age', 120) if key == 'battery_soc' else 120
            age = age if type(age) in (int,float) and 1 <= age <= 360 else 120
        else:
            item = raw.measurements.get(key)
            value, stamp = getattr(item, 'value', None), getattr(item, 'sample', None)
            from .measurements import SOURCES
            age = SOURCES[key][3] if key in SOURCES else 120
        age = measurement_max_age(key, value, age)
        reason = ('not_reported' if value is None else
            'sample_missing' if not isinstance(stamp, datetime) or stamp.utcoffset() is None else
            'future_sample' if stamp > now else 'stale' if (now-stamp).total_seconds() >= age else 'invalid_value')
        problems.append({'measurement':key,'reason':reason,'max_age_s':age})
    report_plugin_read(plugin, missing, controls=controls, problems=problems, status=status,
        control_problems=getattr(plugin,'_control_problems',()) if controls or status in {'unknown','unavailable','error'} else (),
        context=next((problem for problem in problems if 'address' in problem),None), now=now)
    return result

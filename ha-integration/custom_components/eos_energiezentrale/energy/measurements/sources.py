"""Resolve optional HA sensors before declared plugin measurements, per poll.

Internal rows are local snapshots, never registered HA entities. This lets all
consumers (control, fleet reservation, display, history) use the same source.
"""
from collections.abc import Mapping
from datetime import datetime

from ..sdk.contracts import BatteryReading, Measurement
from ..sdk.states import reading, measurement_max_age
from ..sdk.sanitiser import bounded
from ..sdk.values import instant, number
from ..eos.prices import EOSPrices, PRICE_MAX_AGE_S
from ..sdk.measurements import SOURCES

def resolve_sources(options, states, providers, now, keys=None, eos_prices=None):
    """Sensor first; then battery plugin, then wallbox plugin. Never fail over a
    configured-but-unavailable sensor. Preserve fleet-adjusted internal rows.
    Confirmed backup replaces grid-based house totals with fresh inverter AC.
    """
    from copy import copy
    from ..sdk.power_supply import configured_supply, supply_view
    providers = tuple(providers)
    supply = (configured_supply(options, states, now) if options.get('backup_mode_entity') else
              next((sample.power_supply for _, sample in providers if isinstance(sample, BatteryReading)), None))
    backup = supply_view(supply, now)['state'] == 'backup'
    # Preserve metadata on a captured HA state batch (e.g. registry associations).
    opts, rows = dict(options), copy(states) if isinstance(states, dict) else dict(states)
    sources = {}
    for key, (option, kind, unit, age) in SOURCES.items():
        if keys is not None and key not in keys:
            continue
        entity = options.get(option, "")
        if key == 'price' and entity == '@eos:price':
            entity = ''
        opts.setdefault(option, entity)
        source = {"type": "sensor", "name": entity} if entity else None
        if key == 'house_total' and backup:
            for driver, sample in providers:
                declared = getattr(driver, 'measurement_keys', ())
                if not isinstance(declared, tuple) or 'inverter_ac' not in declared:
                    continue
                item = getattr(sample, 'measurements', {}).get('inverter_ac')
                value = bounded(item.value, 0, 1000000) if isinstance(item, Measurement) else None
                stamp = item.sample if isinstance(item, Measurement) else None
                if (not isinstance(stamp, datetime) or stamp.utcoffset() is None
                        or not 0 <= (now-stamp).total_seconds() < age):
                    value = None
                entity = '@backup:house_total'
                opts[option] = entity
                rows[entity] = {'state':value, 'last_reported':stamp.isoformat() if value is not None else None,
                                'attributes':{'unit_of_measurement':unit}}
                source = {'type':'backup', 'name':driver.info.name, 'measurement':'inverter_ac'}
                break
        if not entity:
            for driver, sample in providers:
                declared = getattr(driver, "measurement_keys", ())
                if not isinstance(declared, tuple) or key not in declared:
                    continue
                entity = "@plugin:" + key
                opts[option] = entity
                extra = getattr(sample, "measurements", {})
                item = extra.get(key) if isinstance(extra, Mapping) else None
                if entity not in rows:
                    rows[entity] = {"state": item.value if isinstance(item, Measurement) else None,
                        "last_reported": item.sample.isoformat() if isinstance(item, Measurement) and item.sample else None,
                        "last_updated": item.sample.isoformat() if isinstance(item, Measurement) and item.sample else None,
                        "attributes": {"unit_of_measurement": unit}}
                if key == "car_soc": opts["car_soc_scale"] = "percent"
                if key == "heat_load": opts["heat_load_scale"] = "percent"
                source = {"type": "plugin", "name": driver.info.name}
                break
        if key == 'price' and not entity and options.get('eos_url'):
            entity = '@eos:price'
            opts[option] = entity
            item = eos_prices.current(now) if isinstance(eos_prices, EOSPrices) else Measurement(None, None)
            rows[entity] = {'state': item.value, 'last_reported': item.sample.isoformat() if item.sample else None,
                            'attributes': {'unit_of_measurement': unit}}
            source = {'type': 'eos', 'name': 'Akkudoktor EOS'}
            age = PRICE_MAX_AGE_S
        raw = rows.get(entity, {})
        age = measurement_max_age(kind, raw.get('state'), age, raw.get('attributes', {}).get('unit_of_measurement'))
        available = bool(source and reading(rows, entity, now, kind, age) is not None)
        row = rows.get(entity, {})
        stamp = instant(row.get('last_reported') or row.get('last_updated'))
        reason = (None if available else 'not_configured' if source is None else
            'state_unavailable' if number(row.get('state')) is None else
            'sample_missing' if stamp is None else 'future_sample' if now < stamp else
            'stale' if (now-stamp).total_seconds() >= age else 'unit_invalid')
        if source and source['type'] == 'eos' and not available:
            if stamp and (now - stamp).total_seconds() >= age:
                reason = 'stale'
            elif isinstance(eos_prices, EOSPrices) and eos_prices.pending(now):
                # The first poll after start comes before the first price fetch: no source problem yet.
                reason = 'pending'
            rows[entity]['state'] = None  # Live/control/history also reject expired cached prices.
        sources[key] = {"source": source, "available": available, 'reason':reason, 'max_age_s':age,
                        'sample': stamp.isoformat() if source and stamp else None}
    required = {"solar", "grid", "house_total", "price"}
    if options.get("wallbox_type") != "none": required.add("car_soc")
    if opts.get("heat_entity"): required.add("heat")
    required &= sources.keys()
    if ('house_total' in required and sources['house_total']['source'] is None
            and all(sources.get(key, {}).get('source') is not None for key in ('solar', 'grid'))):
        # Without a sensor of its own the house consumption is the balance of PV, grid and storage
        # (``consumption.py``); it is missing only when one of those is.
        required.discard('house_total')
    report = {"sources": sources,
              "missing": sorted(key for key in required if sources[key]["source"] is None),
              "unavailable": sorted(key for key in required if sources[key]["source"] is not None and not sources[key]["available"]
                                    and sources[key]['reason'] != 'pending')}
    return opts, rows, report

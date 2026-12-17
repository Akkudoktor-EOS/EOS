"""EOS configuration API double for commissioning tests; no tests are defined here."""
from copy import deepcopy
import json
from urllib.parse import urlsplit

from custom_components.eos_energiezentrale.energy.eos.setup import duration_seconds
from helpers.common import FIXTURES

API = json.loads((FIXTURES/'eos_setup_api.json').read_text(encoding='utf-8'))
HARDWARE = [{'kind': 'batteries', 'resource': 'battery1', 'name': 'battery', 'capacity_wh': 10000,
             'charge_w': 5000, 'discharge_w': 4500, 'min_soc': 20, 'max_soc': 100},
            {'kind': 'electric_vehicles', 'resource': 'ev1', 'name': 'Vehicle', 'capacity_wh': 60000, 'charge_w': 11040}]
LOCATION = {'latitude': 0., 'longitude': 0., 'timezone': 'Europe/Berlin'}


def merge(target, changes):
    for key, value in changes.items():
        if isinstance(value, dict):
            if not isinstance(target.get(key), dict):
                target[key] = {}
            merge(target[key], value)
        else:
            target[key] = deepcopy(value)


class Backend:
    def __init__(self):
        self.current = {key: {} for key in ('general', 'devices', 'pvforecast', 'weather', 'elecprice',
                                           'elecfee', 'feedintariff', 'load', 'optimization', 'prediction', 'ems', 'adapter')}
        self.current['devices'] = {'batteries': None, 'electric_vehicles': None, 'inverters': None}
        self.current['elecprice'] = {'provider': 'ElecPriceTibber', 'tibber': {'access_token': 'secret-not-for-browser'}}
        self.current['weather']['provider'] = 'BrightSky'
        self.current['feedintariff']['provider'] = 'FeedInTariffFixed'
        self.current['load']['provider'] = 'LoadAkkudoktor'
        self.current['adapter'] = {'provider': ['HomeAssistant'], 'homeassistant': {'token': 'another-secret'}}
        self.current['server'] = {'port': 8503}
        self.calls = []
        self.api = deepcopy(API)
        self.saved = False
        self.fail_save = False
        self.confirm_limits = True

    def request(self, url, method='GET', payload=None):
        path = urlsplit(url).path
        self.calls.append((method, path, deepcopy(payload)))
        if path == '/openapi.json':
            return self.api
        if path == '/v1/profile/battery':
            return [{'name': 'generic-lfp'}, {'name': 'generic-nmc'}]
        if path == '/v1/profile/inverter':
            return [{'name': 'generic-hybrid'}]
        if path == '/v1/config' and method == 'PUT':
            merge(self.current, payload)
            for kind in ('batteries', 'electric_vehicles'):
                for row in (self.current['devices'].get(kind) or {}).values():
                    if self.confirm_limits:
                        row.update({'effective_' + key: value for key, value in row.get('profile_adjustment', {}).items()})
            for row in (self.current['devices'].get('inverters') or {}).values():
                row['effective_nominal_power_w'] = row.get('profile_adjustment', {}).get('nominal_power_w')
        if path == '/v1/config/file':
            if self.fail_save:
                raise TimeoutError('private server response')
            self.saved = True
        if path in ('/v1/config', '/v1/config/file'):
            response = deepcopy(self.current)
            # Real EOS serializes the supplied time windows with additional defaults,
            # times with microseconds and durations in words.
            def defaults(node):
                if isinstance(node, dict):
                    if 'windows' in node:
                        for row in node['windows']:
                            row.update(end_time=None, locale=None, start_time=eos_time(row['start_time']),
                                       duration=eos_duration(row['duration']))
                    for value in node.values():
                        defaults(value)
                elif isinstance(node, list):
                    for value in node:
                        defaults(value)
            defaults(response)
            return response
        raise AssertionError((method, path))


def eos_time(value):
    if ':' not in value:
        return value
    hour, minute, *rest = value.split(':')
    return f'{hour}:{minute}:{(rest or ["00"])[0].split(".")[0]}.000000'


def eos_duration(value):
    seconds = duration_seconds(value)
    days, rest = divmod(seconds, 86400)
    parts = [(days, 'day'), (rest // 3600, 'hour'), (rest // 60 % 60, 'minute')]
    return ' '.join(f'{amount} {unit}' + ('s' if amount != 1 else '') for amount, unit in parts if amount)

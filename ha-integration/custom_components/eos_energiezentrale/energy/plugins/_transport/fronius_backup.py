"""Bounded Solar API backup status, independent of SunSpec power telemetry."""
from datetime import datetime, timezone
from time import monotonic

from ...sdk import PowerSupplyReading, base_url, checked_supply, instant, request


def wall_clock():
    return datetime.now(timezone.utc)


class FroniusBackup:
    def __init__(self, url):
        self.url = base_url(url)+'/solar_api/v1/GetPowerFlowRealtimeData.fcgi'
        self.last_probe = None
        self.value = None
        self.error = None

    def read(self, now):
        clock = monotonic()
        if self.last_probe is None or clock-self.last_probe >= 30:
            self.last_probe = clock
            self.error = None
            self.value = PowerSupplyReading('unknown', None)
            try:
                payload = request(self.url)
                head = payload['Head']
                if type(head['Status']['Code']) is not int or head['Status']['Code'] != 0:
                    raise ValueError('Solar API status request failed')
                site = payload['Body']['Data']['Site']
                if not isinstance(site, dict):
                    raise ValueError('Solar API site data is invalid')
                if 'BackupMode' not in site:
                    raise ValueError('Solar API backup state missing')
                if type(site['BackupMode']) is not bool:
                    raise ValueError('Solar API backup state must be boolean')
                stamp = instant(head.get('Timestamp'))
                # `now` is the start of the control cycle and can be several seconds
                # old here (EOS requests, other devices, further vehicles). Judge the
                # inverter time against the actual completion of this request.
                completed = wall_clock()
                if stamp is None or not -5 <= (completed-stamp).total_seconds() < 120:
                    raise ValueError('Solar API backup timestamp is invalid')
                self.value = PowerSupplyReading('backup' if site['BackupMode'] else 'grid', min(stamp, now))
            except (OSError, ValueError, KeyError, TypeError) as error:
                self.error = error
                self.value = PowerSupplyReading('unknown', None)
        return checked_supply(self.value, now)

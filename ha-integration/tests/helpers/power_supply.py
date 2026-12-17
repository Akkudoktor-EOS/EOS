"""Shared test helpers (power_supply); no tests are defined here."""
from helpers.common import NOW


def api(mode=False, stamp=NOW):
    return {'Head':{'Status':{'Code':0}, 'Timestamp':stamp.isoformat()},
            'Body':{'Data':{'Site':{'BackupMode':mode}}}}

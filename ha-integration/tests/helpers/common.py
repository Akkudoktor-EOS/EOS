"""Shared test helpers (common); no tests are defined here."""
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
import shutil
import tempfile
from uuid import uuid4

from custom_components.eos_energiezentrale.const import DEFAULTS as PRODUCT_DEFAULTS


# Repository root and test data, independent of where a test module lives.
ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / 'tests' / 'fixtures'

SENSORS = {'pv_entity': 'sensor.pv_power', 'house_entity': 'sensor.house_power',
           'grid_entity': 'sensor.grid_power', 'heat_entity': 'sensor.heat_pump_power',
           'price_entity': 'sensor.electricity_price', 'car_soc_entity': 'sensor.ev_soc'}


DEFAULTS = {**PRODUCT_DEFAULTS, **SENSORS}


NOW = datetime(2026, 11, 8, 12, tzinfo=timezone.utc)


LIMITS = dict(battery_min_soc=20, battery_max_soc=100, battery_charge_w=4760,
              battery_discharge_w=4760, allow_battery_export=False, grid_limit_w=17250)


def instruction(when, mode="IDLE", factor=1):
    return dict(resource_id="battery1", execution_time=when.isoformat(), operation_mode_id=mode,
                operation_mode_factor=factor, type="FRBCInstruction")


@contextmanager
def temporary_project_directory():
    # Outside the repository: a synchronised folder (e.g. OneDrive) briefly locks fresh files, and the
    # atomic replace of persisted settings then fails at random in parallel runs.
    base = Path(tempfile.gettempdir()).resolve()
    path = base / ("eos-test-" + uuid4().hex)
    path.mkdir()
    try:
        yield path
    finally:
        if path.resolve().parent != base:
            raise ValueError("Test directory escaped the temporary directory")
        shutil.rmtree(path)

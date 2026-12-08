"""Fetch and cache inputs for the residual-load price provider.

SMARD (Bundesnetzagentur, CC BY 4.0) provides hourly German and Luxembourg
day-ahead prices and German grid load, wind and solar output in weekly chunks.
Open-Meteo's previous-runs API provides ECMWF IFS 0.25-degree weather data at
12 fixed locations. Historical and future weather use the same lead times, so
the training and forecast inputs are comparable.

The local cache stores compressed CSV files and updates incrementally.
"""

from __future__ import annotations

import datetime as dt
import json
import time
from pathlib import Path
from typing import Callable, Optional

import pandas as pd

from akkudoktoreos.prediction import elecpriceresidualloadcore as core
from akkudoktoreos.utils.datetimeutil import to_datetime, to_duration

USER_AGENT = "Akkudoktor-EOS/ElecPriceResidualLoad"
SMARD_BASE = "https://www.smard.de/app/chart_data"
OPENMETEO_PREVIOUS_RUNS = "https://previous-runs-api.open-meteo.com/v1/forecast"
WEATHER_MODEL = "ecmwf_ifs025"
SMARD_START = to_datetime("2024-01-01", in_timezone="UTC").date()
WEATHER_START = to_datetime("2024-03-01", in_timezone="UTC").date()
SERIES = {  # Column: (filter, region)
    "price_eur_mwh": (4169, "DE-LU"),
    "load_mw": (410, "DE"),
    "wind_on_mw": (4067, "DE"),
    "wind_off_mw": (1225, "DE"),
    "pv_mw": (4068, "DE"),
}
WEATHER_REFETCH_DAYS = 10  # Re-fetch this many days to replace forecasts with finalized data.
WEATHER_FORWARD_DAYS = 6  # Includes D+2 through D+5 relative to the issue date.
WEATHER_CHUNK_DAYS = 92
WEATHER_WEIGHT_PER_DAY = 1.75  # Weighted requests per day for 12 locations and 20 features.
WEATHER_WEIGHT_PER_MINUTE = 300.0  # Keep below the 600-per-minute limit.


class RateLimited(RuntimeError):
    """Open-Meteo or SMARD rate-limited the request (HTTP 429)."""


Getter = Callable[[str, Optional[dict]], bytes]


def http_get(url: str, params: Optional[dict] = None) -> bytes:
    """Fetch data with bounded retries, raising RateLimited on HTTP 429."""
    import requests

    last: Optional[Exception] = None
    for attempt in range(1, 4):
        try:
            r = requests.get(
                url, params=params, headers={"User-Agent": USER_AGENT}, timeout=(5, 120)
            )
            if r.status_code == 429:
                raise RateLimited(f"HTTP 429 from {url.split('?')[0]}")
            r.raise_for_status()
            return r.content
        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as exc:
            last = exc
            time.sleep(2 * attempt)
    raise last if last is not None else RuntimeError("HTTP request failed without an error")


# ------------------------------ SMARD ---------------------------------------------------------
def fetch_smard_series(get: Getter, column: str, since: pd.Timestamp) -> pd.Series:
    """Return a SMARD hourly series using weekly chunks overlapping the start date."""
    flt, reg = SERIES[column]
    index = json.loads(get(f"{SMARD_BASE}/{flt}/{reg}/index_hour.json", None))["timestamps"]
    chunks = sorted(
        t for t in index if pd.Timestamp(t, unit="ms", tz="UTC") >= since - pd.Timedelta(days=8)
    )
    parts = []
    for t in chunks:
        raw = json.loads(get(f"{SMARD_BASE}/{flt}/{reg}/{flt}_{reg}_hour_{t}.json", None))
        df = pd.DataFrame(raw["series"], columns=["ts", column])
        df.index = pd.to_datetime(df.pop("ts"), unit="ms", utc=True)
        parts.append(df[column])
    if not parts:
        return pd.Series(dtype=float, name=column)
    s = pd.concat(parts)
    return s[~s.index.duplicated(keep="last")].sort_index().rename(column).astype(float)


def fetch_smard(get: Getter, since: pd.Timestamp) -> pd.DataFrame:
    """Fetch all SMARD columns on a common UTC index."""
    return pd.DataFrame({c: fetch_smard_series(get, c, since) for c in SERIES})


# ------------------------------ Open-Meteo ----------------------------------------------------
def weather_params(start: dt.date, end: dt.date) -> dict[str, str]:
    """Build the previous-runs query for the requested UTC dates."""
    cols = ",".join(f"{v}_previous_day{k}" for k in core.WEATHER_LEADS for v in core.WEATHER_VARS)
    return {
        "latitude": ",".join(str(p[1]) for p in core.WEATHER_POINTS),
        "longitude": ",".join(str(p[2]) for p in core.WEATHER_POINTS),
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "hourly": cols,
        "models": WEATHER_MODEL,
        "timezone": "UTC",
    }


def parse_weather(payload: bytes) -> dict[int, pd.DataFrame]:
    """Decode Open-Meteo weather frames indexed by target hour, one per lead day."""
    data = json.loads(payload)
    if isinstance(data, dict):
        data = [data]
    if len(data) != len(core.WEATHER_POINTS):
        raise ValueError(
            f"Open-Meteo returned {len(data)} locations, expected {len(core.WEATHER_POINTS)}"
        )
    frames: dict[int, list[pd.DataFrame]] = {k: [] for k in core.WEATHER_LEADS}
    for (pid, _, _), entry in zip(core.WEATHER_POINTS, data):
        h = pd.DataFrame(entry["hourly"])
        h.index = pd.to_datetime(h.pop("time"), utc=True)
        for k in core.WEATHER_LEADS:
            sub = h[[f"{v}_previous_day{k}" for v in core.WEATHER_VARS]].astype(float)
            sub.columns = [f"{pid}__{v}" for v in core.WEATHER_VARS]
            frames[k].append(sub)
    return {k: pd.concat(v, axis=1)[core.weather_columns()] for k, v in frames.items()}


def fetch_weather(get: Getter, start: dt.date, end: dt.date) -> dict[int, pd.DataFrame]:
    """Fetch weather for the inclusive date range in chunks of up to 92 days."""
    out: dict[int, list[pd.DataFrame]] = {k: [] for k in core.WEATHER_LEADS}
    cur = start
    while cur <= end:
        stop = min(end, cur + to_duration((WEATHER_CHUNK_DAYS - 1, 0, 0, 0)))
        got = parse_weather(get(OPENMETEO_PREVIOUS_RUNS, weather_params(cur, stop)))
        for k, df in got.items():
            out[k].append(df)
        cur = stop + to_duration((1, 0, 0, 0))
    return {k: pd.concat(v).sort_index() for k, v in out.items()}


# Local cache
class DataCache:
    """Store measured and forecast time series and merge incremental updates."""

    def __init__(self, folder: Path) -> None:
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)

    # Cache files
    def _smard_path(self) -> Path:
        return self.folder / "smard_hourly.csv.gz"

    def _weather_path(self, k: int) -> Path:
        return self.folder / f"weather_prev_day{k}.csv.gz"

    @staticmethod
    def _read(path: Path) -> Optional[pd.DataFrame]:
        if not path.exists():
            return None
        df = pd.read_csv(path, index_col=0)
        df.index = pd.to_datetime(df.index, utc=True)
        return df

    @staticmethod
    def _write(path: Path, df: pd.DataFrame) -> None:
        tmp = path.with_suffix(".tmp")
        df.to_csv(tmp, compression={"method": "gzip", "mtime": 0})
        tmp.replace(path)

    def load_smard(self) -> Optional[pd.DataFrame]:
        """Return cached SMARD data when available."""
        return self._read(self._smard_path())

    def load_weather(self) -> Optional[dict[int, pd.DataFrame]]:
        """Return cached weather once every lead day is available."""
        frames = {k: self._read(self._weather_path(k)) for k in core.WEATHER_LEADS}
        if any(v is None for v in frames.values()):
            return None
        return frames  # type: ignore[return-value]

    # Incremental updates
    def update_smard(self, get: Getter, now: Optional[pd.Timestamp] = None) -> pd.DataFrame:
        """Refresh recent SMARD chunks and merge them with the stored series."""
        old = self.load_smard()
        since = (
            pd.Timestamp(SMARD_START, tz="UTC")
            if old is None or old.empty
            else old.index.max() - pd.Timedelta(days=14)
        )
        new = fetch_smard(get, since)
        merged = new if old is None else new.combine_first(old)
        merged = merged.sort_index()
        merged = merged[merged.index >= pd.Timestamp(SMARD_START, tz="UTC")]
        merged = merged.dropna(how="all")
        self._write(self._smard_path(), merged)
        return merged

    def update_weather(
        self, get: Getter, today: dt.date, sleep: Callable[[float], None] = time.sleep
    ) -> dict[int, pd.DataFrame]:
        """Update weather through six days ahead and refresh the most recent ten days.

        Space out requests according to Open-Meteo's quota and save each chunk
        so a subsequent run can resume after a failed request.
        """
        old = self.load_weather()
        end = today + to_duration((WEATHER_FORWARD_DAYS, 0, 0, 0))
        start: dt.date
        if old is None:
            start = WEATHER_START
        else:
            last = max(df.dropna(how="all").index.max() for df in old.values())
            # Refresh recent forecasts with finalized data.
            start = min(last.date(), today) - to_duration((WEATHER_REFETCH_DAYS, 0, 0, 0))
        cur = start
        out = old
        while cur <= end:
            stop = min(end, cur + to_duration((WEATHER_CHUNK_DAYS - 1, 0, 0, 0)))
            got = parse_weather(get(OPENMETEO_PREVIOUS_RUNS, weather_params(cur, stop)))
            merged = {}
            for k in core.WEATHER_LEADS:
                df = got[k]
                if out is not None:
                    df = pd.concat([out[k][out[k].index < df.index.min()], df])
                merged[k] = df.sort_index()
                self._write(self._weather_path(k), merged[k])
            out = merged
            n_days = (stop - cur).days + 1
            cur = stop + to_duration((1, 0, 0, 0))
            if cur <= end:
                sleep(WEATHER_WEIGHT_PER_DAY * n_days * 60.0 / WEATHER_WEIGHT_PER_MINUTE)
        if out is None:
            raise RuntimeError("No weather data requested")
        return out


def to_inputs(
    smard: pd.DataFrame,
    weather: dict[int, pd.DataFrame],
    price_override_ct: Optional[pd.Series] = None,
) -> core.Inputs:
    """Build model inputs in ct/kWh and prefer supplied prices over cached prices."""
    price = (smard["price_eur_mwh"] / 10.0).dropna()
    if price_override_ct is not None and len(price_override_ct):
        price = price_override_ct.combine_first(price).sort_index()
    meas = smard[list(core.STAGE_A_TARGETS)]
    return core.Inputs(
        price=price,
        meas=meas,
        weather={k: weather[k][core.weather_columns()] for k in core.WEATHER_LEADS},
    )

"""Daily immutable as-observed revision snapshot and price/band alignment."""

from __future__ import annotations

import datetime as dt
import json
import os
import tempfile
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd

from akkudoktoreos.prediction import elecpricerevision as runtime
from akkudoktoreos.prediction.elecpriceresidualloadcore import (
    BASIS_VERSION,
    DayForecast,
    Inputs,
    Knowledge,
    week_start,
)
from akkudoktoreos.utils.datetimeutil import to_duration

if TYPE_CHECKING:
    from akkudoktoreos.prediction.elecpriceresidualloadengine import ResidualLoadEngine


OBSERVED_ISSUE_STATUSES = frozenset(
    {
        "revision",
        "profile_fallback",
        "missing_weekly_fit",
        "incompatible_weekly_fit",
        "invalid_weekly_fit",
    }
)


def _write(path: Path, document: dict[str, Any]) -> None:
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False, encoding="utf8") as handle:
        tmp = Path(handle.name)
        try:
            json.dump(document, handle, allow_nan=False, separators=(",", ":"))
            handle.flush()
            os.fsync(handle.fileno())
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.link(tmp, path)  # first publication wins, including concurrent engines
    except FileExistsError:
        pass
    finally:
        tmp.unlink(missing_ok=True)


def _read_frame(doc: dict[str, Any]) -> pd.DataFrame:
    return pd.DataFrame(doc["raw"], index=pd.to_datetime(doc["hours"], utc=True))


def _read_issue(path: Path, day: dt.date) -> dict[str, Any]:
    doc = json.loads(path.read_text(encoding="utf-8"))
    if (
        not isinstance(doc, dict)
        or doc.get("basis_version") != BASIS_VERSION
        or doc.get("issue") != day.isoformat()
    ):
        raise ValueError("issue identity or basis differs")
    return doc


def _read_weights(path: Path, monday: dt.date) -> tuple[dict[str, Any] | None, str]:
    try:
        weights = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None, "missing_weekly_fit"
    except (OSError, ValueError):
        return None, "invalid_weekly_fit"
    if (
        not isinstance(weights, dict)
        or weights.get("week") != monday.isoformat()
        or weights.get("basis_version") != BASIS_VERSION
        or not isinstance(weights.get("models"), dict)
    ):
        return None, "incompatible_weekly_fit"
    models = weights["models"]
    if not any(
        isinstance(models.get(str(horizon)), dict)
        and any(models[str(horizon)].get(name) is not None for name in runtime.FEATURES)
        for horizon in runtime.DAMP
    ):
        return None, "invalid_weekly_fit"
    return weights, "revision"


def correct(
    engine: ResidualLoadEngine,
    inputs: Inputs,
    k: Knowledge,
    month: dt.date,
    known: pd.Series,
    fc: DayForecast,
    q: np.ndarray | None,
) -> tuple[DayForecast, np.ndarray | None, dict[str, Any]]:
    """Apply or publish the first observed daily revision and align its quantiles."""
    day = fc.day
    folder = engine.folder / runtime.REVISION_DIRECTORY
    folder.mkdir(parents=True, exist_ok=True)
    snap = folder / ("issue-" + day.isoformat() + ".json")
    if not snap.exists():
        now = engine.clock().tz_convert(runtime.ZONE)
        if now.date() != day or now.hour < 13:
            return fc, q, {"status": "awaiting_observed_issue"}
        monday = week_start(day)
        wp = folder / ("weights-" + monday.isoformat() + ".json")
        weights, status = _read_weights(wp, monday)
        i = fc.point.index
        d1i = runtime.hours(day + to_duration((1, 0, 0, 0)))
        a = known.reindex(d1i)
        if not np.isfinite(a).all():
            return fc, q, {"status": "incomplete_published_day"}
        sa = engine.stage_a.predict(k, inputs, month=month)
        curve = engine.curve.price_from_resid
        resid = fc.resid_hat
        base = curve(inputs, day, resid)
        d1 = pd.DataFrame({"actual": a, "curve": curve(inputs, day, sa.resid_mw.reindex(d1i))})
        horizon = sa.n.reindex(i)
        damping = horizon.map(runtime.DAMP)
        # Undamped anchor actually applied to each target hour (normal and scarcity hours can differ).
        anchor: Any = fc.offset
        if fc.adjustment is None:
            adjustment = damping * fc.offset
        else:
            adjustment = fc.adjustment.reindex(i)
            anchor = adjustment / damping
        frame = pd.DataFrame(
            {
                "point": fc.point,
                "rl_gw": resid / 1000,
                "anchor": anchor,
                "horizon": horizon,
                "curve_up10": curve(inputs, day, resid + 10000) - base,
                "curve_down10": base - curve(inputs, day, resid - 10000),
            }
        )
        for col in ("load", "wind_on", "wind_off", "pv"):
            frame[col + "_gw"] = sa[col + "_mw"].reindex(i) / 1000
        if not np.isfinite(frame.to_numpy()).all() or not np.isfinite(d1.to_numpy()).all():
            return fc, q, {"status": "incomplete_inputs"}
        previous_day = day - to_duration((1, 0, 0, 0))
        prev = folder / ("issue-" + previous_day.isoformat() + ".json")
        previous: pd.DataFrame | None
        try:
            previous = _read_frame(_read_issue(prev, previous_day))
            if not set(frame.columns).issubset(previous.columns):
                previous = None
        except (OSError, ValueError, TypeError, KeyError):
            previous = None
        features = runtime.feature_frame(frame, d1, previous, day)
        if features is None:
            return fc, q, {"status": "incomplete_hours"}
        prediction = fc.point
        if weights is not None:
            try:
                prediction = runtime.apply_revision(frame, d1, previous, weights, day)
                status = "revision" if previous is not None else "profile_fallback"
                if not np.isfinite(prediction).all():
                    raise ValueError("revision contains non-finite prices")
            except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
                prediction = fc.point
                status = "invalid_weekly_fit"
        # A first observed raw issue is usable for fitting even without weekly weights.
        snapdoc = {
            "issue": day.isoformat(),
            "basis_version": BASIS_VERSION,
            "status": status,
            "observed_at": now.isoformat(),
            "hours": [t.isoformat() for t in i],
            "raw": frame.to_dict("list"),
            "anchor_adjustment_ct": adjustment.tolist(),
            "d1_hours": [t.isoformat() for t in d1i],
            "d1": d1.to_dict("list"),
            "corrected": prediction.tolist(),
            "had_previous": previous is not None,
            "week": monday.isoformat(),
        }
        _write(snap, snapdoc)
    try:
        doc = _read_issue(snap, day)
    except (OSError, ValueError):
        return fc, q, {"status": "incompatible_issue"}
    meta = {k: doc[k] for k in ("status", "basis_version", "observed_at", "had_previous", "week")}
    if meta["status"] not in {"revision", "profile_fallback"}:
        return fc, q, meta
    idx = pd.to_datetime(doc["hours"], utc=True)
    if not idx.equals(fc.point.index):
        raise ValueError("issue grid mismatch")
    corrected = pd.Series(doc["corrected"], index=fc.point.index, name=fc.point.name)
    delta = corrected.to_numpy() - fc.point.to_numpy()
    return replace(fc, point=corrected), None if q is None else q + delta[None, :], meta

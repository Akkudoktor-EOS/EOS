"""Reported absences: the one entry point that feeds the presence forecast of the heat planning.

An absence reported here (dashboard, calendar, a script) is evidence for the presence forecast of
the next hours, never a command: it is stored, merged into ``PresenceHistory.forecast_zone`` and
read from there by the planner. Nothing here reaches a device.
"""

from typing import Annotated, Any

from fastapi import APIRouter, Body

from akkudoktoreos.core.coreabc import get_prediction
from akkudoktoreos.prediction.presence import PresenceHistory
from akkudoktoreos.server.rest.error import EOSProblem
from akkudoktoreos.thermal.thermalabsences import (
    AbsenceInput,
    AbsenceRecord,
    AbsenceStore,
)

router = APIRouter(prefix="/v1/thermal/absences", tags=["presence"])


def _store() -> AbsenceStore:
    try:
        provider = get_prediction().provider_by_id("PresenceHistory")
    except ValueError as exc:
        raise EOSProblem(
            status=503,
            title="Presence provider unavailable",
            detail="Presence provider is not available",
            cause=exc,
        ) from exc
    if not isinstance(provider, PresenceHistory):
        raise EOSProblem(
            status=503,
            title="Presence provider unavailable",
            detail="Presence provider is not available",
        )
    return provider.absence_store()


def _local(record: AbsenceRecord, store: AbsenceStore) -> dict[str, Any]:
    return {
        **record.model_dump(mode="json"),
        "start": store.tz.convert(record.start).isoformat(),
        "end": store.tz.convert(record.end).isoformat() if record.end is not None else None,
    }


@router.get("")
async def get_absences() -> dict[str, Any]:
    """Stored absences with the running and the next one."""
    return _store().summary()


@router.post("")
async def post_absence(body: Annotated[AbsenceInput, Body()]) -> dict[str, Any]:
    """Report a new absence (``start`` defaults to now, ``end`` None = until back home)."""
    store = _store()
    try:
        return _local(store.add(body), store)
    except ValueError as error:
        raise EOSProblem(status=422, title="Invalid absence", detail=str(error)) from error


@router.post("/back")
async def post_back() -> dict[str, Any]:
    """Back home: end every running absence now (kept for learning)."""
    store = _store()
    return {"ended": [_local(record, store) for record in store.back_home()]}


@router.put("/{ident}")
async def put_absence(ident: str, body: Annotated[AbsenceInput, Body()]) -> dict[str, Any]:
    """Create or replace the absence with this id."""
    store = _store()
    try:
        return _local(store.replace(ident, body), store)
    except ValueError as error:
        raise EOSProblem(status=422, title="Invalid absence", detail=str(error)) from error


@router.delete("/{ident}")
async def delete_absence(ident: str) -> dict[str, Any]:
    """Revoke an absence (a running one ends now, a future one is removed)."""
    store = _store()
    record = store.revoke(ident)
    if record is None:
        raise EOSProblem(status=404, title="Absence not found", detail="Unknown absence")
    return _local(record, store)

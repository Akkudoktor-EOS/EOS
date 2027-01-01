"""Grid load index: diagnosis of the grid connections and load of the local transformer."""

from typing import Annotated, Any

from fastapi import APIRouter, BackgroundTasks, Query

from akkudoktoreos.core.coreabc import get_config
from akkudoktoreos.gridload.gridload import GridLoad
from akkudoktoreos.server.rest.error import EOSProblem

router = APIRouter(prefix="/v1/gridload", tags=["gridload"])


@router.get("/status")
async def get_gridload_status() -> dict[str, Any]:
    """Diagnosis of each grid connection and the present load of the transformer as a range.

    Loads are in percent of the rated power, positive towards the houses and negative for
    feedback. ``basis`` tells whether the range was ``learned`` from a measurement at the
    transformer or is ``assumed`` from your settings. Only a learned range gives an
    ``assessment``.
    """
    return GridLoad().status()


@router.get("/history")
async def get_gridload_history(
    hours: Annotated[
        int, Query(ge=1, le=744, description="Hours back from the last evaluation.")
    ] = 48,
) -> list[dict[str, Any]]:
    """Range of the transformer load per quarter hour of the last hours."""
    return GridLoad().history(hours)


@router.get("/forecast")
async def get_gridload_forecast() -> list[dict[str, Any]]:
    """Expected transformer load per quarter hour of the next two days, or of the planning horizon.

    The list is empty without a reliable model learned from a measurement at the transformer.
    """
    return GridLoad().forecast()


@router.post("/rebuild", status_code=202)
async def post_gridload_rebuild(background: BackgroundTasks) -> dict[str, str]:
    """Evaluate all stored measurements again, for example after a later import of readings.

    The work starts after the answer. With more than two weeks of measurements the next periodic
    runs go on with it.
    """
    if not get_config().gridload.enabled:
        raise EOSProblem(
            status=409,
            title="Grid load index disabled",
            detail="The grid load index is switched off (gridload.enabled).",
        )
    grid_load = GridLoad()
    if missing := grid_load.missing_settings():
        raise EOSProblem(
            status=409,
            title="Grid load index incomplete",
            detail=f"The grid load index lacks settings: {'; '.join(missing)}.",
        )
    grid_load.request_rebuild()
    background.add_task(grid_load.update)
    return {"status": "scheduled"}

"""Settings of the device by device search.

Kept in a module of its own, free of the compiled optimizer code, so that reading the
configuration does not import the numerical packages.
"""

from enum import StrEnum
from typing import Optional

from pydantic import Field

from akkudoktoreos.config.configabc import ConfigScope, SettingsBaseModel


class SearchEffort(StrEnum):
    """How much work the search puts into one planning.

    - LOW: coarse state grid and few passes; fastest.
    - NORMAL: the measured default.
    - HIGH: finer state grid and more passes; slower, rarely better by more than a percent.
    """

    LOW = "LOW"
    NORMAL = "NORMAL"
    HIGH = "HIGH"


class SearchCommonSettings(SettingsBaseModel):
    """Effort limits of the device by device search."""

    time_budget_seconds: Optional[float] = Field(
        default=None,
        gt=0,
        allow_inf_nan=False,
        json_schema_extra={
            "x-scope": [str(ConfigScope.OHMRAKEL42)],
            "description": (
                "Time after which the optimizer stops starting new search moves [s]. A move in "
                "progress finishes, and the planner may still try a bounded heat fallback for "
                "sources with no heat scheduled. The result is never worse than the start plan. "
                "None means no time limit."
            ),
            "examples": [None, 30.0],
        },
    )
    effort: SearchEffort = Field(
        default=SearchEffort.NORMAL,
        json_schema_extra={
            "x-scope": [str(ConfigScope.OHMRAKEL42)],
            "description": (
                f"Search effort [{' | '.join(level.value for level in SearchEffort)}]. "
                "Sets the resolution of the state grid and the number of passes over the devices."
            ),
            "examples": ["NORMAL", "LOW"],
        },
    )
    active_slot_hold_eur: float = Field(
        default=0.0,
        ge=0,
        allow_inf_nan=False,
        json_schema_extra={
            "x-scope": [str(ConfigScope.OHMRAKEL42)],
            "description": (
                "Hold of the slot carried out now [EUR]. A run keeps the mode and level of the "
                "current slot from the last plan unless changing them saves more than this. "
                "Damps a battery mode or vehicle level that would flip from run to run on small "
                "changes of the state of charge or the prices. A held slot never violates the "
                "allowed values, never misses more of a battery reserve and never imports more "
                "above the grid limit. Applies only to runs in the same slot as the last plan and "
                "not to an event for a planned device. 0 turns the hold off."
            ),
            "examples": [0.0, 0.05],
        },
    )

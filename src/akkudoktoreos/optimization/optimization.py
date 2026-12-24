import json
import math
from enum import StrEnum
from typing import Annotated, Any, Literal, Optional, Union

from loguru import logger
from pydantic import (
    Field,
    TypeAdapter,
    computed_field,
    field_validator,
    model_validator,
)

from akkudoktoreos.config.configabc import SettingsBaseModel
from akkudoktoreos.core.coreabc import documentation_mode, get_ems
from akkudoktoreos.core.pydantic import (
    PydanticBaseModel,
    PydanticDateTimeDataFrame,
)
from akkudoktoreos.optimization.searchsettings import SearchCommonSettings
from akkudoktoreos.utils.datetimeutil import DateTime
from akkudoktoreos.utils.gridinterpolator import GridInterpolatorBackend

# Prices of the objective, with their default (see ``OptimizationCommonSettings.penalties``).
DEFAULT_PENALTIES: dict[str, float | int | str] = {
    "ev_soc_miss": 10,
    "ac_charge_break_even": 1.0,
    "battery_full_charge_miss": 10,
    "battery_reserve_miss": 10,
}
_unknown_penalties: set[str] = set()


class TerminalValueMode(StrEnum):
    """How the energy left in the battery at the end of the horizon is valued.

    Modes
    -----
    - AUTO:
        Solve the deterministic forecast tail and apply a conservative
        continuation proxy at its end. Tail values may decrease with SOC when
        empty capacity is valuable. With a zero tail, use the proxy directly.

    - FIXED:
        Credit every stored kWh with the configured
        ``terminal_value_euro_per_kwh`` (or ``preis_euro_pro_wh_akku`` of the
        request). The historical behaviour; a value of 0 makes the optimizer
        empty the battery towards the end of the horizon.
    """

    AUTO = "AUTO"
    FIXED = "FIXED"


# Former fields of 'genetic' and 'genetic0' that are fields of the optimization now.
FORMER_PLANNING_FIELDS = (
    "interval_sec",
    "horizon_hours",
    "tail_horizon_hours",
    "measurement_max_age_seconds",
    "terminal_value_mode",
    "terminal_value_euro_per_kwh",
    "terminal_value_window_hours",
    "penalties",
)


def planning_setting_path(path: str) -> str:
    """Translate old configuration paths for settings that still control the plan."""
    keys = path.strip("/").split("/")
    if len(keys) >= 3 and keys[0] == "optimization":
        if keys[1] == "genetic" and keys[2] in FORMER_PLANNING_FIELDS:
            return "/".join(["optimization", *keys[2:]])
        if keys[1:3] == ["genetic0", "penalties"]:
            return "/".join(["optimization", *keys[2:]])
    return path


# GENETIC0 used a SoC measurement of up to 24 h ago.
GENETIC0_MEASUREMENT_MAX_AGE_SECONDS = 86400


# Former settings without effect, by their path below 'optimization', with the rules of
# 0.4.0rc3. There is only one optimizer now; its search has other settings.
_GENETIC0_SEARCH: dict[str, Any] = {
    "individuals": Optional[Annotated[int, Field(ge=10)]],
    "generations": Optional[Annotated[int, Field(ge=10)]],
    "seed": Optional[Annotated[int, Field(ge=0)]],
}
_GENETIC_SEARCH: dict[str, Any] = {
    **_GENETIC0_SEARCH,
    "fitness_cache_max_entries": Optional[Annotated[int, Field(ge=0)]],
    "workers": Optional[Annotated[int, Field(ge=1)]],
    "pin_workers": bool,
}
FORMER_SEARCH_SETTINGS: dict[str, TypeAdapter] = {
    "algorithm": TypeAdapter(Literal["GENETIC", "GENETIC0", "OHMRAKEL42"]),
    **{f"genetic/{name}": TypeAdapter(rule) for name, rule in _GENETIC_SEARCH.items()},
    **{f"genetic0/{name}": TypeAdapter(rule) for name, rule in _GENETIC0_SEARCH.items()},
}
_ignored_search_settings: set[str] = set()


def ignore_former_search_setting(path: str, value: Any) -> None:
    """Check a former setting of `FORMER_SEARCH_SETTINGS` and log once that it has no effect.

    Raises:
        ValueError: If 0.4.0rc3 refused the value.
    """
    FORMER_SEARCH_SETTINGS[path].validate_python(value)
    if value in (None, "OHMRAKEL42") or path in _ignored_search_settings:
        return
    _ignored_search_settings.add(path)
    logger.warning(
        "Configuration: optimization/{} is ignored. It has no effect, as OHMRAKEL42 is always "
        "used. See optimization/search for the settings of its search.",
        path,
    )


def client_optimization_settings(optimization: Any) -> Any:
    """Return the optimization settings of a client without the defaults of GENETIC0.

    They are for migrated systems only. Like every name, 'algorithm' alone changes nothing.
    """
    return normalize_optimization_settings(optimization, migration=False)


def former_planning_values(section: str, former: dict[str, Any]) -> dict[str, Any]:
    """Return the values of a former section, 'genetic' or 'genetic0', that still apply.

    GENETIC0 planned up to the end of the forecasts. Its ``horizon_hours`` only limited the
    charging of the vehicle, so it is no planning horizon.

    Raises:
        ValueError: If the penalties are a text that is no JSON. The environment does not decode
            the fields of a former section.
    """
    values = {name: former[name] for name in FORMER_PLANNING_FIELDS if name in former}
    if section == "genetic0":
        values.pop("horizon_hours", None)
    if isinstance(values.get("penalties"), str):
        values["penalties"] = json.loads(values["penalties"])
    return values


def normalize_optimization_settings(value: Any, migration: bool = True) -> Any:
    """Move active legacy planning settings to their canonical top-level keys."""
    if not isinstance(value, dict):
        return value
    data = dict(value)
    for path in FORMER_SEARCH_SETTINGS:
        *parent, name = path.split("/")
        former = data.get(parent[0]) if parent else data
        if isinstance(former, dict) and name in former:
            ignore_former_search_setting(path, former[name])
    algorithm = data.pop("algorithm", None)
    genetic = data.pop("genetic", None) or {}
    genetic0 = data.pop("genetic0", None) or {}
    is_genetic0 = algorithm == "GENETIC0"
    classic = not is_genetic0 and (
        # Without an algorithm, 0.4.0rc3 ran GENETIC, whatever 'genetic0' holds.
        algorithm is None
        and not genetic
        and not genetic0
        and ("hours" in data or "penalty" in data)
    )
    legacy = genetic0 if is_genetic0 else genetic
    section = "genetic0" if is_genetic0 else "genetic"
    for key, former_value in former_planning_values(section, legacy).items():
        data.setdefault(key, former_value)
    if "interval" in data:
        data.setdefault("interval_sec", data.pop("interval"))
    if "hours" in data:
        data.setdefault("horizon_hours", data.pop("hours"))
    if "penalty" in data:
        data.setdefault("penalties", {"ev_soc_miss": float(data.pop("penalty"))})
    if is_genetic0 and migration:
        # Without a value of the user, the horizon of 24 h, the tail and the terminal value have
        # the defaults. A horizon up to the end of the forecasts would depend on the time of day,
        # and a longer fixed one ends without a plan where the forecasts are shorter.
        data.setdefault("interval_sec", 3600)
        data.setdefault("measurement_max_age_seconds", GENETIC0_MEASUREMENT_MAX_AGE_SECONDS)
    if classic:
        data.setdefault("interval_sec", 3600)
        data.setdefault("tail_horizon_hours", 0)
        data.setdefault("terminal_value_mode", "FIXED")
    return data


class OptimizationCommonSettings(SettingsBaseModel):
    """Settings of the device-by-device optimizer."""

    @model_validator(mode="before")
    @classmethod
    def normalize_legacy_settings(cls, value: Any) -> Any:
        """Load persisted configurations from previous releases."""
        return normalize_optimization_settings(value)

    interval_sec: Literal[900, 3600] = Field(
        default=3600,
        json_schema_extra={
            "description": "The optimization interval [sec]. Defaults to 3600 seconds (1 hour)",
            "examples": [60 * 60, 15 * 60],
        },
    )

    horizon_hours: int = Field(
        default=24,
        ge=0,
        json_schema_extra={
            "description": "The general time window within which the energy optimization goal shall be achieved [h]. Defaults to 24 hours.",
            "examples": [24],
        },
    )

    measurement_max_age_seconds: int = Field(
        default=900,
        gt=0,
        description=(
            "Maximum age of SoC measurements used for configuration-based optimization [s]. "
            "Set it to more than twice ems.interval, so that the last SoC still counts if a "
            "single run cannot read a new one. "
            "Without an explicit SoC or usable measurement, the initial SoC defaults to 0%."
        ),
    )

    tail_horizon_hours: int = Field(
        default=48,
        ge=0,
        json_schema_extra={
            "description": "Forecast lookahead after the control horizon [h]. No tail commands are issued. Set 0 to disable."
        },
    )

    terminal_value_mode: TerminalValueMode = Field(
        default=TerminalValueMode.AUTO,
        json_schema_extra={
            "description": (
                "How to value the energy left in the battery at the end of the "
                "control horizon. AUTO solves the forecast tail with an AUTO "
                "continuation proxy at its end (or only the proxy if tail is zero); FIXED "
                "uses 'terminal_value_euro_per_kwh'. Defaults to AUTO."
            ),
            "examples": ["AUTO", "FIXED"],
        },
    )

    terminal_value_euro_per_kwh: float = Field(
        default=0.0,
        json_schema_extra={
            "description": (
                "Value assigned to usable battery energy remaining at the end of the "
                "optimization horizon [EUR/kWh]. This terminal value is independent "
                "of the battery LCOS. Only used with terminal_value_mode = FIXED. "
                "Defaults to 0 EUR/kWh."
            ),
            "examples": [0.0, 0.20],
        },
    )

    terminal_value_window_hours: int = Field(
        default=24,
        ge=1,
        json_schema_extra={
            "description": (
                "Length of the trailing window at the effective tail end the AUTO continuation "
                "curve is derived from [h]. One day covers a full load and PV "
                "cycle. Defaults to 24 hours."
            ),
            "examples": [24],
        },
    )

    # --- Penalties (existing) -------------------------------------------------

    penalties: dict[str, Union[float, int, str]] = Field(
        default_factory=lambda: dict(DEFAULT_PENALTIES),
        json_schema_extra={
            "description": "Penalty parameters used in fitness evaluation.",
            "examples": [{"ev_soc_miss": 10}],
        },
    )

    @field_validator("penalties", mode="after")
    @classmethod
    def validate_penalties(
        cls, value: dict[str, Union[float, int, str]]
    ) -> dict[str, Union[float, int, str]]:
        """Require finite prices of at least 0; a negative one would reward missing the target.

        A number given as text is converted. A name the optimizer does not know, for example one
        of an earlier version, stays without effect and is logged once.
        """
        prices: dict[str, Union[float, int, str]] = {}
        for name, price in value.items():
            if name not in DEFAULT_PENALTIES:
                if name not in _unknown_penalties:
                    _unknown_penalties.add(name)
                    logger.warning(
                        "optimization.penalties: '{}' is unknown and has no effect. Known are: {}.",
                        name,
                        ", ".join(DEFAULT_PENALTIES),
                    )
                prices[name] = price
                continue
            try:
                number = float(price)
            except (ValueError, OverflowError) as exc:
                raise ValueError(
                    f"penalties.{name} must be a finite number, got {price!r}."
                ) from exc
            if not math.isfinite(number) or number < 0:
                raise ValueError(f"penalties.{name} must be finite and at least 0, got {price!r}.")
            prices[name] = number if isinstance(price, str) else price
        return prices

    @computed_field  # type: ignore[prop-decorator]
    @property
    def horizon(self) -> int:
        """Number of optimization steps."""
        if self.interval_sec is None or self.interval_sec == 0 or self.horizon_hours is None:
            return 0
        num_steps = int(float(self.horizon_hours * 3600) / self.interval_sec)
        return num_steps

    search: SearchCommonSettings = Field(
        default_factory=SearchCommonSettings,
        json_schema_extra={
            "description": "OHMRAKEL42 optimizer configuration.",
            "examples": [{"time_budget_seconds": 30.0, "effort": "NORMAL"}],
        },
    )

    self_consumption_interpolator: GridInterpolatorBackend = Field(
        default=GridInterpolatorBackend.SCIPY,
        json_schema_extra={
            "description": (
                "How the inverter's self-consumption probability table is evaluated "
                "[scipy | numpy]. 'scipy' (default) uses scipy.interpolate. 'numpy' gives "
                "the same values without importing SciPy, which saves about 35 MB RSS "
                "after the first optimization run (useful on devices with little RAM); "
                "a run takes about 2.5 % longer."
            ),
            "examples": ["scipy", "numpy"],
        },
    )

    @computed_field  # type: ignore[prop-decorator]
    @property
    def keys(self) -> list[str]:
        """The keys of the solution."""
        if documentation_mode():
            # Documentation shows no runtime state, e.g. of a previous run.
            return []
        try:
            ems_eos = get_ems()
        except Exception:
            # ems might not be initialized
            return []

        key_list = []
        optimization_solution = ems_eos.optimization_solution()
        if optimization_solution:
            # Prepare mapping
            df = optimization_solution.solution.to_dataframe()
            key_list = df.columns.tolist()
        return sorted(set(key_list))


class OptimizationSolution(PydanticBaseModel):
    """General Optimization Solution."""

    id: str = Field(
        ..., json_schema_extra={"description": "Unique ID for the optimization solution."}
    )

    generated_at: DateTime = Field(
        ..., json_schema_extra={"description": "Timestamp when the solution was generated."}
    )

    comment: Optional[str] = Field(
        default=None,
        json_schema_extra={"description": "Optional comment or annotation for the solution."},
    )

    valid_from: Optional[DateTime] = Field(
        default=None, json_schema_extra={"description": "Start time of the optimization solution."}
    )

    valid_until: Optional[DateTime] = Field(
        default=None, json_schema_extra={"description": "End time of the optimization solution."}
    )

    total_losses_energy_wh: float = Field(
        json_schema_extra={"description": "The total losses in watt-hours over the entire period."}
    )

    total_revenues_amt: float = Field(
        json_schema_extra={"description": "The total revenues [money amount]."}
    )

    total_costs_amt: float = Field(
        json_schema_extra={"description": "The total costs [money amount]."}
    )

    fitness_score: set[float] = Field(
        json_schema_extra={"description": "The fitness score as a set of fitness values."}
    )

    prediction: PydanticDateTimeDataFrame = Field(
        json_schema_extra={
            "description": (
                "Datetime data frame with time series prediction data per optimization interval. "
                "The first interval holds the energy of the whole interval, also if the run "
                "started within it: "
                "- pvforecast_ac_energy_wh: PV energy prediction (positive) in wh "
                "- loadforecast_energy_wh: Load energy prediction in wh "
                "- elec_price_amt_kwh: Electricity price prediction in money per kwh "
                "- feed_in_tariff_amt_kwh: Feed in tariff prediction in money per kwh "
                "- weather_air_temp_celcius: Outdoor temperature in °C (only with a planned heat "
                "source) "
                "- <source-id>_planned_heat_w, <source-id>_planned_electric_w: Planned heat and "
                "electric power of a heat source in w "
                "- <source-id>_room_temperature_c: Planned room temperature in °C "
                "- <source-id>_presence_probability, <source-id>_presence_comfort_weight: Chance "
                "of presence and weight of the comfort, only with a presence forecast."
            )
        }
    )

    solution: PydanticDateTimeDataFrame = Field(
        json_schema_extra={
            "description": (
                "Datetime data frame with time series solution data per optimization interval. "
                "The first interval holds only the energy from the start of the run on: "
                "- load_energy_wh: Load of all energy consumers in wh "
                "- grid_feedin_energy_wh: Energy fed into the grid in wh "
                "- grid_consumption_energy_wh: Energy drawn from the grid in wh "
                "- costs_amt: Costs in money amount "
                "- revenue_amt: Revenue in money amount "
                "- losses_energy_wh: Energy losses in wh "
                "- <device-id>_<mode>_op_mode: 1 if the operation mode of the device is active, else 0 "
                "- <device-id>_<mode>_op_factor: Operation mode factor of the active mode, else 0 "
                "- <device-id>_soc_factor: State of charge of a battery/ electric vehicle device as "
                "factor of total capacity at the start of the interval "
                "- <device-id>_pv_charge_limit_w: Limit of the PV charging power of a battery in w, "
                "only if its adapter can apply it "
                "- <device-id>_energy_wh: Energy consumption (positive) of an electric vehicle or "
                "home appliance in wh "
                "- genetic_...: Controls of the first devices in the form of the former optimizer."
            )
        }
    )

"""Battery and electric vehicle device settings.

Note: Used for the OHMRAKEL42 optimizer.

The technical battery data (capacity, power limits, efficiencies, technical
SOC bounds) comes from a battery profile (see BatteryProfileSettings). The user
selects the profile by name via ``battery_profile`` (default ``generic-lfp``);
there is always a profile.

Responsibilities
----------------

``BatteriesCommonSettings`` holds the configuration fields, their validation and
the measurement keys. The other concerns live in their own modules, the
settings methods delegate to them:

- ``profilestore``: loading (and caching) the compiled battery profile.
- ``batterymeasurement``: reading the operating point from the measurements.
- ``batteryresolution``: resolving the effective parameters from profile,
  profile adjustment and operating point (pure functions).

Configuration fields versus computed fields
-------------------------------------------

Configuration fields are inputs, in three groups:

- The battery profile: ``battery_profile`` names the profile, and
  ``profile_adjustment`` holds how this unit differs from it: its nominal
  capacity (replaces the profile capacity; required for a generic profile) and
  the charge / discharge power limits of the installation (can only lower the
  profile limits), and the periodic full charge interval and detection
  threshold (replace the profile values).
- Operating policy: ``min_soc_percentage`` / ``max_soc_percentage`` (kept within
  the technical SOC bounds of the profile), ``charge_rates``,
  ``min_charge_power_w``, ``levelized_cost_of_storage_amt_kwh``, the minimum SoC
  deadline, the grid export rates, the periodic full charge target
  (``full_charge_soc_percentage``, ``full_charge_allow_grid``,
  ``full_charge_completion`` with its counter, hold estimate and hold limit) and
  the reserve for unplanned consumption (``reserve_soc_percentage``,
  ``reserve_soc_time_windows``).
- Runtime state: ``capacity_estimation`` / ``capacity_estimate``.

Computed fields are outputs, all named ``effective_*``. They are evaluated on
every access (pydantic does not cache them and does not evaluate them while
validating or constructing the model). They depend on the configuration and the
battery profile only, never on measurements, and are evaluated at the reference
operating point (``BatteryOperatingPoint()``: 25 degC, 50 % SoC, no measured
power):

- ``effective_nominal_capacity_wh``: profile adjustment, else profile.
- ``effective_max_charge_power_w`` / ``effective_max_discharge_power_w``: profile
  limits at the reference operating point, capped by the profile adjustment.
- ``effective_charging_efficiency`` / ``effective_discharging_efficiency``: profile
  efficiency curve at the maximum charge / discharge power.
- ``effective_min_soc_percentage`` / ``effective_max_soc_percentage``.
- ``effective_full_charge_interval_days`` / ``effective_full_charge_detect_percentage``:
  profile adjustment, else profile (``resolve_full_charge``).

Because pydantic also evaluates computed fields on every serialization
(``model_dump``, ``model_dump_json``), they never raise: they are None if the
battery cannot be resolved, e.g. the profile does not exist. The strict methods
below raise a ``BatteryResolutionError`` naming the battery instead, and
``check_profile`` reports the problem.

Measurements versus resolution
------------------------------

- ``measure_operating_point`` (async) reads temperature, SoC and charge /
  discharge power (``<device_id>-charge-power-w`` / ``<device_id>-discharge-power-w``)
  from the measurements and returns a ``BatteryOperatingPoint``.
- ``resolve_operating_parameters`` (sync, strict) evaluates the profile at a given
  operating point, the reference operating point by default.
- ``resolve_current_operating_parameters`` (async, strict) combines both.
- The optimizer conversions (``to_*_param``) take a resolved snapshot, so async
  callers resolve once at the measured operating point and convert.
"""

import re
from typing import TYPE_CHECKING, Any, Literal, Optional, get_args

import numpy as np
from loguru import logger
from numpydantic import NDArray, Shape
from pydantic import (
    Field,
    PrivateAttr,
    SerializationInfo,
    SerializerFunctionWrapHandler,
    computed_field,
    field_validator,
    model_serializer,
    model_validator,
)

from akkudoktoreos.config.configabc import (
    ConfigScope,
    SettingsBaseModel,
    ValueTimeWindowSequence,
    is_partial_update,
    to_site_datetime,
)
from akkudoktoreos.devices.devicesabc import validate_soc_value_steps
from akkudoktoreos.devices.settings import batterymeasurement
from akkudoktoreos.devices.settings.batterymeasurement import (
    BATTERY_MEASUREMENT_MAX_AGE as BATTERY_MEASUREMENT_MAX_AGE,
)
from akkudoktoreos.devices.settings.batteryresolution import (
    BATTERY_DEFAULT_SOC_FACTOR as BATTERY_DEFAULT_SOC_FACTOR,
)
from akkudoktoreos.devices.settings.batteryresolution import (
    BATTERY_DEFAULT_TEMPERATURE_DEGC as BATTERY_DEFAULT_TEMPERATURE_DEGC,
)
from akkudoktoreos.devices.settings.batteryresolution import (
    BATTERY_FALLBACK_CAPACITY_WH,
    BATTERY_GENERIC_MAX_CHARGE_POWER_W,
    BATTERY_GENERIC_MAX_DISCHARGE_POWER_W,
    BatteryFullCharge,
    BatteryOperatingParameters,
    BatteryOperatingPoint,
    BatteryPowerCurves,
    BatteryResolutionError,
    BatterySocRangeError,
    profile_peak_power_w,
    resolve_battery_parameters,
    resolve_battery_parameters_without_profile,
    resolve_battery_power_curves,
    resolve_full_charge,
    resolve_nominal_capacity_wh,
    resolve_soc_range,
)
from akkudoktoreos.devices.settings.devicebasesettings import DevicesBaseSettings
from akkudoktoreos.measurement.batterycapacity import (
    BatteryCapacityEstimate,
    BatteryCapacityEstimationSettings,
)
from akkudoktoreos.utils.datetimeutil import DateTime

if TYPE_CHECKING:
    from akkudoktoreos.devices.models.storage import StorageParams
    from akkudoktoreos.devices.profile.batteryprofileruntime import BatteryProfile


# Default charge rates for battery
BATTERY_DEFAULT_CHARGE_RATES: list[float] = [0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0]


BATTERY_DEFAULT_GRID_EXPORT_RATES: list[float] = [0.25, 0.5, 0.75, 1.0]

# Default discharge ceilings of a battery: factors of the maximum discharge power.
BATTERY_DEFAULT_DISCHARGE_RATES: list[float] = [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0]

EV_SOC_VALUE_STEPS_DESCRIPTION = (
    "Electric vehicles only; ignored for stationary batteries. Value of the energy stored in "
    "the vehicle above 'min_soc_percentage', as steps [[soc_percentage, amount_per_kwh], ...] "
    "with strictly ascending state of charge in ]0, 100] and finite amounts that are not "
    "negative and do not rise with the state of charge. Every kWh stored (after the charging losses) "
    "between the previous step (at first 'min_soc_percentage') and the state of charge of a "
    "step, at most 'max_soc_percentage', is credited with the amount of the step [€/kWh] at "
    "the moment the target is checked: the deadline, or else the end of the optimization "
    "horizon. The optimizer then charges beyond the target where that costs less than it is "
    "worth, e.g. in a cheap night or from PV surplus. Energy below the target earns nothing, "
    "so the target keeps its penalty. High amounts can outweigh the penalty of the grid import "
    "limit (10 per kWh by default), so the plan can exceed the limit: with 5 per kWh and a short "
    "time until the departure, a plan took 8.46 kW with a limit of 8 kW. "
    "None or an empty list: energy above the target is "
    "worth nothing."
)

# Name of the battery profile used when the user selects none.
BATTERY_DEFAULT_PROFILE: str = "generic-lfp"
VEHICLE_DEFAULT_PROFILE: str = "generic-ev"


# Operation modes of a stationary battery that a plan can contain.
PlannedBatteryMode = Literal[
    "IDLE", "SELF_CONSUMPTION", "NON_EXPORT", "FORCED_CHARGE", "GRID_SUPPORT_EXPORT"
]


_FULL_CHARGE_HOLD_UNSUPPORTED = (
    "A full charge from the grid (full_charge_allow_grid) that waits for its measurement "
    "(full_charge_completion) holds the battery and needs FORCED_CHARGE or NON_EXPORT in "
    "supported_operation_modes."
)


class BatteryProfileAdjustment(SettingsBaseModel):
    """How a battery unit differs from its battery profile.

    Each field is named after the profile field it adjusts. None keeps the
    profile value.
    """

    nominal_capacity_wh: Optional[int] = Field(
        default=None,
        gt=0,
        json_schema_extra={
            "description": (
                "Nominal capacity of the installed battery [Wh]. Replaces the capacity "
                "of the battery profile. Required if the profile is generic and "
                "provides no capacity. The effective value is available as "
                "'effective_nominal_capacity_wh'."
            ),
            "examples": [None, 8000],
        },
    )
    max_charge_power_w: Optional[float] = Field(
        default=None,
        gt=0,
        json_schema_extra={
            "description": (
                "Maximum charging power of the installation, e.g. the inverter limit [W]. "
                "Can only lower the limits of the battery profile. The effective value "
                "is available as 'effective_max_charge_power_w'."
            ),
            "examples": [None, 5000],
        },
    )
    max_discharge_power_w: Optional[float] = Field(
        default=None,
        gt=0,
        json_schema_extra={
            "description": (
                "Maximum discharging power of the installation, e.g. the inverter limit "
                "[W]. Can only lower the limits of the battery profile. The effective "
                "value is available as 'effective_max_discharge_power_w'."
            ),
            "examples": [None, 5000],
        },
    )
    full_charge_interval_days: Optional[float] = Field(
        default=None,
        gt=0,
        allow_inf_nan=False,
        json_schema_extra={
            "x-scope": [str(ConfigScope.OHMRAKEL42)],
            "description": (
                "Maximum number of days between two full charges of a stationary "
                "battery [d]. Replaces the interval of the battery profile. When the "
                "next full charge falls due within the optimization horizon, the "
                "maximum state of charge is raised to 'full_charge_soc_percentage'. "
                "The periodic full charge is disabled if neither this nor the profile "
                "sets an interval. Ignored for electric vehicles. The effective value "
                "is available as 'effective_full_charge_interval_days'."
            ),
            "examples": [None, 21],
        },
    )
    full_charge_detect_percentage: Optional[int] = Field(
        default=None,
        ge=1,
        le=100,
        json_schema_extra={
            "x-scope": [str(ConfigScope.OHMRAKEL42)],
            "description": (
                "Measured state of charge from which the battery counts as fully "
                "charged [%]. Replaces the threshold of the battery profile. The "
                "effective value is available as "
                "'effective_full_charge_detect_percentage'."
            ),
            "examples": [None, 98],
        },
    )
    charge_efficiency: Optional[float] = Field(
        default=None,
        gt=0,
        le=1,
        allow_inf_nan=False,
        json_schema_extra={
            "description": (
                "Charging efficiency at the configured maximum power when the "
                "profile scales efficiency curves, otherwise constant. "
                "None uses the profile."
            ),
            "examples": [None, 0.95],
        },
    )
    discharge_efficiency: Optional[float] = Field(
        default=None,
        gt=0,
        le=1,
        allow_inf_nan=False,
        json_schema_extra={
            "description": (
                "Discharging efficiency at the configured maximum power when the "
                "profile scales efficiency curves, otherwise constant. "
                "None uses the profile."
            ),
            "examples": [None, 0.95],
        },
    )


class BatteriesCommonSettings(DevicesBaseSettings):
    """Battery and electric vehicle device settings.

    Used for both stationary batteries and EV battery packs.

    Note: Used for the OHMRAKEL42 optimizer.
    """

    _fallback_profile: str = PrivateAttr(default=BATTERY_DEFAULT_PROFILE)

    # Reference resolution shared by the effective_* computed fields, see
    # _reference_resolution(): (settings key, compiled profile or load error,
    # parameters, full charge).
    _reference_cache: Optional[
        tuple[tuple[Any, ...], Any, Optional[BatteryOperatingParameters], BatteryFullCharge]
    ] = PrivateAttr(default=None)

    capacity_estimation: Optional[BatteryCapacityEstimationSettings] = None
    capacity_estimate: Optional[BatteryCapacityEstimate] = Field(
        default=None,
        description=(
            "Last explicitly stored capacity estimate; does not override the "
            "effective nominal capacity."
        ),
    )

    battery_profile: str = Field(
        default=BATTERY_DEFAULT_PROFILE,
        min_length=1,
        json_schema_extra={
            "description": (
                "Name of the battery profile (without '.json') providing the nominal "
                "capacity, power limits, efficiency curves and technical SOC bounds. "
                "Differences of this unit go into 'profile_adjustment'."
            ),
            "examples": [BATTERY_DEFAULT_PROFILE],
        },
    )
    profile_adjustment: BatteryProfileAdjustment = Field(
        default_factory=BatteryProfileAdjustment,
        json_schema_extra={
            "description": (
                "How this battery unit differs from its battery profile: nominal "
                "capacity, installation power limits and periodic full charge."
            ),
            "examples": [{"nominal_capacity_wh": 8000, "max_charge_power_w": 5000}],
        },
    )
    levelized_cost_of_storage_amt_kwh: float = Field(
        default=0.0,
        ge=0,
        allow_inf_nan=False,
        json_schema_extra={
            "description": (
                "Levelized cost of storage (LCOS), the average lifetime cost "
                "of delivering one kWh [€/kWh]."
            ),
            "examples": [0.12],
        },
    )
    min_charge_power_w: Optional[float] = Field(
        default=50,
        gt=0,
        allow_inf_nan=False,
        json_schema_extra={
            "description": (
                "Minimum charging power [W]. Charge rates below it at the highest charging "
                "power are not planned."
            ),
            "examples": [50],
        },
    )
    charge_rates: Optional[list[float]] = Field(
        default=BATTERY_DEFAULT_CHARGE_RATES,
        json_schema_extra={
            "description": (
                "Charge rates as factor of maximum charging power [0.00 ... 1.00]. "
                "None triggers fallback to default charge-rates."
            ),
            "examples": [[0.0, 0.25, 0.5, 0.75, 1.0], None],
        },
    )
    charge_power_step_w: Optional[float] = Field(
        default=None,
        ge=10.0,
        allow_inf_nan=False,
        json_schema_extra={
            "x-scope": [str(ConfigScope.OHMRAKEL42)],
            "description": (
                "Finest step in which the charge power of the device can be set [W]. With a "
                "grid import limit, the optimizer can then use every multiple of it between "
                "the smallest and the largest positive charge rate to fill the limit. Without "
                "a limit it changes nothing. Set it only if the adapter or flow applies the "
                "operation_mode_factor of grid charging in these steps. null means only the "
                "charge rates."
            ),
            "examples": [None, 100],
        },
    )
    adapter_supports_discharge_limit: bool = Field(
        default=False,
        description=(
            "Enable staged discharge only if the adapter or flow controlling this battery "
            "applies SELF_CONSUMPTION's operation_mode_factor as a discharge power ceiling. "
            "When false, the planner uses only on/off discharge."
        ),
    )
    adapter_supports_peak_shaving: bool = Field(
        default=False,
        json_schema_extra={
            "x-scope": [str(ConfigScope.OHMRAKEL42)],
            "description": (
                "Enable only if the adapter or flow controlling this battery applies "
                "peak_shaving_threshold_w of its instructions. With a grid import limit, the "
                "plan then expects that the battery, where the operation mode holds it, still "
                "covers the import above the limit, and that its grid charging is reduced to "
                "stay within the limit. With a reserve ('reserve_soc_percentage', 'reserve_mode' "
                "'window'), the instructions inside the reserve windows carry the grid import "
                "the plan expects as the threshold (not while the plan charges it from the grid "
                "or holds a full charge) and hold the battery where the reserve limits the "
                "planned discharge: the reserve then covers only what the house draws beyond "
                "the plan. Without a limit and without such a reserve it changes nothing. "
                "Stationary batteries only."
            ),
            "examples": [False, True],
        },
    )
    adapter_supports_pv_charge_limit: bool = Field(
        default=False,
        json_schema_extra={
            "x-scope": [str(ConfigScope.OHMRAKEL42)],
            "description": (
                "Enable only if the adapter or flow controlling this battery applies "
                "pv_charge_limit_w of its instructions as the highest power the battery takes "
                "from PV surplus. With a grid export limit, the plan may then feed PV in up to "
                "the limit first and charge only the rest, per time step. Without an export "
                "limit it does not change the plan. Stationary batteries only."
            ),
            "examples": [False, True],
        },
    )
    discharge_rates: Optional[list[float]] = Field(
        default_factory=lambda: list(BATTERY_DEFAULT_DISCHARGE_RATES),
        json_schema_extra={
            "x-scope": [str(ConfigScope.OHMRAKEL42)],
            "description": (
                "Discharge ceilings the optimizer may choose per time step, as factor of the "
                "maximum discharge power ]0.00 ... 1.00]. The battery then covers at most this "
                "share of the maximum power of the load that is left, never more than the load. "
                "An empty list or [1.0] allows plain on/off discharging. None uses the default "
                "levels 0.1 ... 1.0. Stationary batteries only."
            ),
            "examples": [[0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0], [1.0], []],
        },
    )
    pv_charge_switchable: bool = Field(
        default=False,
        json_schema_extra={
            "x-scope": [str(ConfigScope.OHMRAKEL42)],
            "description": (
                "Whether the optimizer may switch off charging from PV surplus per time step "
                "(for example to keep capacity for cheaper grid energy). A step without PV "
                "charging is a step without discharging, grid charging and export (operation "
                "mode IDLE). False keeps PV charging always on, as the former optimizers did when "
                "no direct marketing is active. Stationary batteries only."
            ),
            "examples": [False, True],
        },
    )
    supported_operation_modes: Optional[list[PlannedBatteryMode]] = Field(
        default=None,
        json_schema_extra={
            "x-scope": [str(ConfigScope.OHMRAKEL42)],
            "description": (
                "Operation modes the battery can carry out. The plan uses only these. None means "
                "all of them. The list only restricts: IDLE also needs 'pv_charge_switchable', "
                "GRID_SUPPORT_EXPORT direct marketing. At least one of IDLE, SELF_CONSUMPTION and "
                "NON_EXPORT is required, because the other modes are not possible in every state "
                "of charge. A reserve ('reserve_soc_percentage', 'reserve_mode' 'window') with "
                "'adapter_supports_peak_shaving' holds the battery and needs NON_EXPORT, with "
                "'adapter_supports_pv_charge_limit' also IDLE, unless SELF_CONSUMPTION is left "
                "out. A periodic full charge with 'full_charge_allow_grid' and "
                "'full_charge_completion' 'measurement' needs FORCED_CHARGE or NON_EXPORT. "
                "Stationary batteries only: leave it out for electric vehicles."
            ),
            "examples": [None, ["IDLE", "SELF_CONSUMPTION", "FORCED_CHARGE"]],
        },
    )
    min_soc_percentage: int = Field(
        default=0,
        ge=0,
        le=100,
        json_schema_extra={
            "description": (
                "Minimum state of charge (SOC) as percentage of capacity [%]. "
                "This is the target SoC for charging. Raised to the technical minimum "
                "SOC of the battery profile if that is higher."
            ),
            "examples": [10],
        },
    )
    max_soc_percentage: int = Field(
        default=100,
        ge=0,
        le=100,
        json_schema_extra={
            "description": (
                "Maximum state of charge (SOC) as percentage of capacity [%]. "
                "Lowered to the technical maximum SOC of the battery profile if that "
                "is lower."
            ),
            "examples": [100],
        },
    )

    # ------------------------------------------------------------------
    # Battery profile loading (see profilestore)
    # ------------------------------------------------------------------

    def get_battery_profile(self) -> "BatteryProfile":
        """Return the compiled battery profile for ``battery_profile``.

        The profile is loaded lazily (not at validation time, so configuration
        loading does not depend on the data directories). The profile store
        caches the compiled profile and recompiles it when the file changes.

        Returns:
            The ready-to-use profile.

        Raises:
            FileNotFoundError: If the configured battery profile does not exist.
            ValueError: If the profile document fails validation.
        """
        from akkudoktoreos.devices.profile.batteryprofile import BatteryProfileSettings
        from akkudoktoreos.devices.profile.profilestore import get_profile_store

        return get_profile_store().get(BatteryProfileSettings, self.battery_profile)

    def _load_battery_profile(self) -> "BatteryProfile":
        """Return the compiled battery profile, or raise an error naming the battery.

        Raises:
            BatteryResolutionError: If the profile does not exist, cannot be
                read or fails validation.
        """
        try:
            return self.get_battery_profile()
        except BatteryResolutionError:
            raise
        except (OSError, ValueError) as exc:
            raise BatteryResolutionError(
                f"Battery '{self.device_id}': battery profile '{self.battery_profile}' "
                f"is not usable: {exc}"
            ) from exc

    def resolve_power_curves(
        self, operating_parameters: BatteryOperatingParameters
    ) -> BatteryPowerCurves:
        """Evaluate the battery profile over the whole SoC range.

        The profile is evaluated at the temperature of the operating parameters,
        i.e. the measured battery temperature or the default temperature if
        there is no measurement.

        Args:
            operating_parameters: Resolved snapshot providing temperature and
                capacity.

        Returns:
            The power curves. A direction the profile inhibits at this
            temperature has 0 W at every SoC.

        Raises:
            BatteryResolutionError: If the profile cannot be loaded or its
                limits cannot be converted to power.
        """
        return self._power_curves(operating_parameters, self._load_battery_profile())

    def _power_curves(
        self, operating_parameters: BatteryOperatingParameters, profile: "BatteryProfile"
    ) -> BatteryPowerCurves:
        """Evaluate a loaded profile like ``resolve_power_curves``."""
        try:
            return resolve_battery_power_curves(
                self,
                profile,
                operating_parameters.capacity_wh,
                operating_parameters.temperature_degC,
            )
        except BatteryResolutionError:
            raise
        except ValueError as exc:
            raise BatteryResolutionError(f"Battery '{self.device_id}': {exc}") from exc

    def _storage_snapshot(
        self, operating_parameters: Optional[BatteryOperatingParameters], use_profile_tables: bool
    ) -> tuple[BatteryOperatingParameters, Optional["BatteryProfile"]]:
        """Return the snapshot to convert and the profile, loading the profile once.

        Without profile tables, the given snapshot is converted as is and no
        profile is loaded. A given snapshot brings the profile it was resolved
        from, so the conversion does not load it again: it cannot fail on a
        profile that was changed or deleted meanwhile, and the power tables
        belong to the same profile version as the snapshot.

        Raises:
            BatteryResolutionError: See ``resolve_operating_parameters``; only
                if no snapshot is given.
        """
        if not use_profile_tables:
            if operating_parameters is None:
                raise ValueError("Converting without profile tables requires a resolved snapshot.")
            return operating_parameters, None
        if operating_parameters is not None:
            # None if the snapshot was resolved without profile: no tables then.
            return operating_parameters, operating_parameters.profile
        profile = self._load_battery_profile()
        capacity_wh = resolve_nominal_capacity_wh(self, profile)
        return (
            resolve_battery_parameters(self, profile, capacity_wh, BatteryOperatingPoint()),
            profile,
        )

    def _storage_power_parameters(
        self, p: BatteryOperatingParameters, profile: Optional["BatteryProfile"]
    ) -> dict[str, Any]:
        """Return the power and efficiency fields of the storage parameters.

        With power curves from the profile, the rated powers are the highest
        powers over SoC; the per-SoC tables limit them in the simulation.
        Without (no profile, or its limits cannot be converted to power), the
        powers resolved at the operating point apply.
        """
        curves = None
        if profile is not None:
            try:
                curves = self._power_curves(p, profile)
            except BatteryResolutionError as exc:
                # Never abort the optimization: use the powers of the snapshot.
                logger.error(
                    "{} Using the powers at the operating point without power tables.", exc
                )
        if curves is None or profile is None:
            return {
                "max_charge_power_w": p.max_charge_power_w,
                "max_discharge_power_w": p.max_discharge_power_w,
            }
        return {
            "max_charge_power_w": curves.max_charge_power_w,
            "max_discharge_power_w": curves.max_discharge_power_w,
            "charge_power_limit_w_by_soc": curves.charge_power_limit_w_by_soc,
            "discharge_power_limit_w_by_soc": curves.discharge_power_limit_w_by_soc,
            # Only profiles that opt into calibration retain a curve with a scalar setting.
            "charging_efficiency_curve": (
                None
                if self.profile_adjustment.charge_efficiency and not profile.scale_efficiency_curves
                else curves.charging_efficiency_curve
            ),
            "discharging_efficiency_curve": (
                None
                if self.profile_adjustment.discharge_efficiency
                and not profile.scale_efficiency_curves
                else curves.discharging_efficiency_curve
            ),
        }

    # ------------------------------------------------------------------
    # Measurement access (see batterymeasurement)
    # ------------------------------------------------------------------

    async def measure_operating_point(
        self, target_datetime: Optional[DateTime] = None
    ) -> BatteryOperatingPoint:
        """Read the current operating point from the battery measurements.

        Missing, non-finite or unavailable measurements fall back to the
        reference operating point (25 degC, SoC 0.5, no power); the SoC factor
        is clamped to [0.0 ... 1.0]. This method never raises for missing
        measurements.

        Args:
            target_datetime: Datetime the measurements are looked up for, now if None.

        Returns:
            The measured operating point.
        """
        return await batterymeasurement.measure_operating_point(self, target_datetime)

    # ------------------------------------------------------------------
    # Resolution (see batteryresolution)
    # ------------------------------------------------------------------

    def resolve_nominal_capacity_wh(self) -> int:
        """Return the effective nominal capacity [Wh].

        Order: ``profile_adjustment.nominal_capacity_wh``, then the capacity of
        the battery profile.

        Raises:
            BatteryResolutionError: If the profile cannot be loaded, or it is
                generic and the profile adjustment provides no capacity.
        """
        return resolve_nominal_capacity_wh(self, self._load_battery_profile())

    def resolve_operating_parameters(
        self, operating_point: Optional[BatteryOperatingPoint] = None
    ) -> BatteryOperatingParameters:
        """Resolve the effective battery parameters as one snapshot.

        Synchronous and deterministic: measurements are not read here. Use
        ``resolve_current_operating_parameters`` for the measured operating point.
        The efficiencies are taken at the charge / discharge power of the
        operating point, or at the maximum power if there is none.

        Args:
            operating_point: Operating point to evaluate the profile at, the
                reference operating point ``BatteryOperatingPoint()`` if None.

        Returns:
            The effective parameters.

        Raises:
            BatteryResolutionError: If the profile cannot be loaded, provides no
                capacity, or the technical SOC bounds leave an empty SOC range.
                An operating point the profile inhibits charging or discharging
                at gives a maximum power of 0, no error.
        """
        if operating_point is None:
            operating_point = BatteryOperatingPoint()
        profile = self._load_battery_profile()
        capacity_wh = resolve_nominal_capacity_wh(self, profile)
        return resolve_battery_parameters(self, profile, capacity_wh, operating_point)

    async def resolve_current_operating_parameters(
        self, target_datetime: Optional[DateTime] = None
    ) -> BatteryOperatingParameters:
        """Resolve the effective battery parameters at the measured operating point.

        Reads the operating point once (see ``measure_operating_point``) and
        resolves all parameters from it, so the snapshot is consistent even if
        measurements change meanwhile.

        Args:
            target_datetime: Datetime the measurements are looked up for, now if None.

        Returns:
            The effective parameters.

        Raises:
            BatteryResolutionError: See ``resolve_operating_parameters``.
        """
        operating_point = await self.measure_operating_point(target_datetime)
        return self.resolve_operating_parameters(operating_point)

    def as_vehicle(self) -> "BatteriesCommonSettings":
        """Return a vehicle copy, preserving explicit profiles and partial update semantics."""
        vehicle = self.model_copy()
        vehicle._fallback_profile = VEHICLE_DEFAULT_PROFILE
        if "battery_profile" not in self.model_fields_set:
            vehicle.battery_profile = VEHICLE_DEFAULT_PROFILE
            # A partial config update must not overwrite an existing profile.
            vehicle.model_fields_set.discard("battery_profile")
        return vehicle

    @property
    def default_battery_profile(self) -> str:
        """Profile used if none is named: the one of a home battery or of a vehicle."""
        return self._fallback_profile

    # Without a return type: one would replace the JSON schema of the model.
    @model_serializer(mode="wrap")
    def _serialize_vehicle_profile(  # type: ignore[no-untyped-def]
        self, handler: SerializerFunctionWrapHandler, info: SerializationInfo
    ):
        """Let ``exclude_defaults`` keep the profile a vehicle names, and only that one.

        Pydantic compares with the field default, the profile of a stationary battery. A
        vehicle without an entry uses another one, see ``as_vehicle``. Comparing with the
        field default would drop an explicit ``generic-lfp`` of a vehicle from the
        configuration file, and write ``generic-ev`` into a vehicle that names no profile.
        """
        data = handler(self)
        if info.exclude_defaults and self._fallback_profile == VEHICLE_DEFAULT_PROFILE:
            if "battery_profile" not in self.model_fields_set:
                data.pop("battery_profile", None)
            elif (info.include is None or "battery_profile" in info.include) and (
                "battery_profile" not in (info.exclude or ())
            ):
                data["battery_profile"] = self.battery_profile
        return data

    def _load_generic_battery_profile(self) -> "BatteryProfile":
        """Return the packaged generic battery profile, the fallback for an unusable profile.

        Raises:
            BatteryResolutionError: If the generic profile cannot be loaded.
        """
        from akkudoktoreos.devices.profile.batteryprofile import BatteryProfileSettings
        from akkudoktoreos.devices.profile.profilestore import get_profile_store

        try:
            return get_profile_store().get(BatteryProfileSettings, self._fallback_profile)
        except (OSError, ValueError) as exc:
            raise BatteryResolutionError(
                f"Battery '{self.device_id}': generic battery profile "
                f"'{self._fallback_profile}' is not usable: {exc}"
            ) from exc

    def _resolve_with_profile_or_defaults(
        self,
        profile: "BatteryProfile",
        operating_point: BatteryOperatingPoint,
        problems: list[str],
        defaults: list[str],
        technical_soc_range: bool,
    ) -> BatteryOperatingParameters:
        """Resolve with a loaded profile, with a default for the capacity.

        Appends the problems and the defaults used to the given lists. Only with
        ``technical_soc_range`` the technical bounds of the profile replace an empty
        SoC range, and only if they do not raise the configured maximum.

        Raises:
            BatterySocRangeError: If the SoC range is empty and not replaced.
            BatteryResolutionError: If the profile cannot be resolved, e.g. its
                limits cannot be converted to power.
        """
        try:
            capacity_wh = resolve_nominal_capacity_wh(self, profile)
        except BatteryResolutionError as exc:
            problems.append(str(exc))
            capacity_wh = BATTERY_FALLBACK_CAPACITY_WH
            defaults.append(f"nominal capacity {capacity_wh} Wh")
        try:
            return resolve_battery_parameters(self, profile, capacity_wh, operating_point)
        except BatterySocRangeError as exc:
            if (
                not technical_soc_range
                or profile.technical_max_soc_percent > self.max_soc_percentage
            ):
                raise  # never charge a vehicle above its maximum
            problems.append(str(exc))
            full_range = self.model_copy(
                update={"min_soc_percentage": 0, "max_soc_percentage": 100}
            )
            parameters = resolve_battery_parameters(
                full_range, profile, capacity_wh, operating_point
            )
            defaults.append(
                f"SoC range {parameters.min_soc_percentage} ... "
                f"{parameters.max_soc_percentage} % (technical bounds of the profile)"
            )
            return parameters

    def resolve_operating_parameters_or_defaults(
        self,
        operating_point: Optional[BatteryOperatingPoint] = None,
        report: bool = True,
        technical_soc_range: bool = False,
    ) -> tuple[BatteryOperatingParameters, bool]:
        """Resolve the parameters for the optimization, with defaults for configuration errors.

        The parameter preparation of the optimizations succeeds for a configuration
        error, except for an empty SoC range. Its limits protect the battery, so no
        default and no other profile replaces them, and the optimization ends without
        a plan. Whatever the configuration allows is resolved from
        the battery profile and the profile adjustment; only the values that
        cannot be resolved are filled with the former defaults:

        - The profile cannot be used (missing, unreadable, invalid, limits not
          convertible to power): the packaged generic profile
          ``generic-lfp`` for a house battery or ``generic-ev`` for a vehicle.
        - The generic profile cannot be used either: the profile adjustment
          where set, else 8000 Wh, 5000 W charge and discharge power,
          efficiencies 0.88, no SoC dependent power limits.
        - A generic profile without capacity in the profile adjustment: the
          capacity 8000 Wh.

        Args:
            operating_point: Operating point to evaluate the profile at, the
                reference operating point if None.
            report: Whether to log an error that names the battery, the problem
                and the default values used.
            technical_soc_range: For a vehicle, whose minimum is a charge target:
                replace a SoC range above the technical bounds of the profile by them.
                The maximum is never raised: a minimum above the maximum and a range
                below the bounds stay an error.
                Never set this for a battery that can be discharged.

        Returns:
            ``(parameters, use_profile_tables)``. ``use_profile_tables`` is
            False if the parameters were resolved without profile; pass it to
            storage conversion. The parameters are always valid; if the
            profile inhibits charging at the operating point (e.g. too cold),
            the maximum charge power is 0.

        Raises:
            BatterySocRangeError: If the SoC range is empty (see ``resolve_soc_range``)
                and not replaced, see ``technical_soc_range``.
        """
        # Also without a usable profile: there, no other check follows.
        resolve_soc_range(self, None)
        if operating_point is None:
            operating_point = BatteryOperatingPoint()
        problems: list[str] = []
        defaults: list[str] = []
        parameters: Optional[BatteryOperatingParameters] = None
        use_profile_tables = True
        try:
            parameters = self._resolve_with_profile_or_defaults(
                self._load_battery_profile(),
                operating_point,
                problems,
                defaults,
                technical_soc_range,
            )
        except BatteryResolutionError as exc:
            if isinstance(exc, BatterySocRangeError):
                raise  # the generic profile could allow more than this one
            # Defaults of the failed attempt do not apply.
            defaults.clear()
            problems.append(str(exc))
        if parameters is None and self.battery_profile != self._fallback_profile:
            generic_defaults = [f"battery profile '{self._fallback_profile}'"]
            try:
                parameters = self._resolve_with_profile_or_defaults(
                    self._load_generic_battery_profile(),
                    operating_point,
                    problems,
                    generic_defaults,
                    technical_soc_range,
                )
                defaults.extend(generic_defaults)
            except BatteryResolutionError as exc:
                if isinstance(exc, BatterySocRangeError):
                    raise
                problems.append(str(exc))
        if parameters is None:
            parameters, defaults = resolve_battery_parameters_without_profile(self, operating_point)
            use_profile_tables = False
        if problems and report:
            logger.error(
                "{} Using defaults for the optimization: {}.",
                " ".join(problems),
                ", ".join(defaults),
            )
        return parameters, use_profile_tables

    async def resolve_current_operating_parameters_or_defaults(
        self,
        target_datetime: Optional[DateTime] = None,
        report: bool = True,
        technical_soc_range: bool = False,
    ) -> tuple[BatteryOperatingParameters, bool]:
        """Resolve like ``resolve_operating_parameters_or_defaults`` at the measured operating point.

        Args:
            target_datetime: Datetime the measurements are looked up for, now if None.
            report: Whether to log the configuration error and the defaults used.
            technical_soc_range: Only for a vehicle, see there.

        Returns:
            ``(parameters, use_profile_tables)``.

        Raises:
            BatterySocRangeError: See ``resolve_operating_parameters_or_defaults``.
        """
        operating_point = await self.measure_operating_point(target_datetime)
        return self.resolve_operating_parameters_or_defaults(
            operating_point, report, technical_soc_range
        )

    def uses_profile(self, kind: str, name: str) -> bool:
        """Return whether this battery uses the profile of the given kind and name."""
        from akkudoktoreos.devices.profile.batteryprofile import BatteryProfileSettings

        return kind == BatteryProfileSettings.profile_kind and name == self.battery_profile

    def check_profile(self) -> tuple[list[str], list[str]]:
        """Check that the battery can be resolved from its profile and adjustment.

        Resolves the battery at the reference operating point. Also checks
        that every power limit of the profile adjustment lowers the profile
        limit (a higher one has no effect), whether the default power limit
        for a generic profile without own power limits lowers the profile
        power (only for charging of an electric vehicle, EOS never discharges
        it), whether a minimum charging power above the highest charge level
        leaves none to plan with, and whether the full charge interval of the
        profile leads to a hold that no supported operation mode allows.

        Returns:
            ``(errors, warnings)``: messages naming the battery. No errors means
            the battery can be resolved.
        """
        try:
            profile = self._load_battery_profile()
            capacity_wh = resolve_nominal_capacity_wh(self, profile)
            reference = resolve_battery_parameters(
                self, profile, capacity_wh, BatteryOperatingPoint()
            )
            peak_charge_w, peak_discharge_w = profile_peak_power_w(
                profile, capacity_wh, BatteryOperatingPoint().temperature_degC
            )
        except ValueError as exc:
            return [str(exc)], []
        if reference.max_charge_power_w <= 0:
            # At the reference operating point the battery must be able to charge;
            # otherwise the profile or the adjustment is wrong.
            return [
                f"Battery '{self.device_id}': battery profile '{self.battery_profile}' "
                f"allows no charging at the reference operating point "
                f"({reference.temperature_degC} degC / {reference.soc_factor * 100.0} % SoC)."
            ], []
        warnings: list[str] = []
        is_vehicle = self._fallback_profile == VEHICLE_DEFAULT_PROFILE  # see as_vehicle()
        if (
            not is_vehicle
            and self._cannot_hold_full_charge()
            and resolve_full_charge(self, profile).interval_days is not None
        ):
            warnings.append(
                f"Battery '{self.device_id}': {_FULL_CHARGE_HOLD_UNSUPPORTED} Otherwise runs fail "
                "while the full charge is held."
            )
        for name, limit_w, profile_cap_w, default_w, peak_w in (
            (
                "max_charge_power_w",
                self.profile_adjustment.max_charge_power_w,
                profile.max_charge_power_w,
                BATTERY_GENERIC_MAX_CHARGE_POWER_W,
                peak_charge_w,
            ),
            (
                "max_discharge_power_w",
                self.profile_adjustment.max_discharge_power_w,
                profile.max_discharge_power_w,
                BATTERY_GENERIC_MAX_DISCHARGE_POWER_W,
                peak_discharge_w,
            ),
        ):
            if limit_w is not None and limit_w > peak_w:
                warnings.append(
                    f"Battery '{self.device_id}': 'profile_adjustment.{name}' {limit_w} W is "
                    f"above the {peak_w} W of battery profile '{self.battery_profile}' and "
                    "has no effect; the profile value applies."
                )
            elif (
                limit_w is None
                and profile.nominal_capacity_wh is None
                and profile_cap_w is None
                and peak_w > default_w
                and not (is_vehicle and name == "max_discharge_power_w")
            ):
                warnings.append(
                    f"Battery '{self.device_id}': 'profile_adjustment.{name}' is not set; "
                    f"generic battery profile '{self.battery_profile}' allows {peak_w} W, "
                    f"but EOS limits it to the default {default_w} W. "
                    f"Set 'profile_adjustment.{name}' to the power of your installation, "
                    f"at most {peak_w} W."
                )
        # Power and tolerance as in to_storage_params(), which drops the levels below the minimum.
        power_w = self._storage_power_parameters(reference, profile)["max_charge_power_w"]
        highest_w = max(self.charge_rates or [1.0]) * power_w
        least_w = self.min_charge_power_w
        if least_w is not None and 0.0 < highest_w < least_w - 1e-6:
            warnings.append(
                f"Battery '{self.device_id}': 'min_charge_power_w' {least_w} W is above the "
                f"{highest_w:.1f} W of its highest charge level; it is never charged at a planned "
                "level, e.g. from the grid."
            )
        return [], warnings

    def _reference_key(self) -> tuple[Any, ...]:
        """Return the settings the reference resolution depends on.

        Exactly the fields the resolution functions of ``batteryresolution``
        read, and all fields of the profile adjustment. Cheaper than a dump of
        all settings, which each effective_* field would otherwise pay.
        """
        adjustment = self.profile_adjustment
        return (
            self.device_id,
            self.battery_profile,
            self.min_soc_percentage,
            self.max_soc_percentage,
            self.full_charge_soc_percentage,
            tuple(getattr(adjustment, name) for name in type(adjustment).model_fields),
        )

    def _reference_resolution(
        self,
    ) -> tuple[Optional[BatteryOperatingParameters], BatteryFullCharge]:
        """Resolve the parameters and the full charge policy at the reference operating point.

        The effective_* computed fields share the result: a configuration dump
        evaluates all of them. It is reused while the battery settings and the
        compiled profile are unchanged; the profile store hands out the same
        compiled profile until its file changes, so a changed profile applies
        at once.

        Returns:
            ``(parameters, full_charge)``; parameters is None if the battery
            cannot be resolved.
        """
        key = self._reference_key()
        profile: Any
        try:
            profile = self._load_battery_profile()
        except BatteryResolutionError as exc:
            profile = str(exc)
        cached = self._reference_cache
        if cached is not None and cached[0] == key:
            cached_profile = cached[1]
            unchanged = (
                cached_profile is profile
                if not isinstance(profile, str)
                else cached_profile == profile
            )
            if unchanged:
                return cached[2], cached[3]
        parameters: Optional[BatteryOperatingParameters] = None
        if isinstance(profile, str):
            logger.debug(f"Battery '{self.device_id}' not resolvable: {profile}")
            full_charge = resolve_full_charge(self, None)
        else:
            # Resolve with the profile loaded above, not loading it again.
            try:
                capacity_wh = resolve_nominal_capacity_wh(self, profile)
                parameters = resolve_battery_parameters(
                    self, profile, capacity_wh, BatteryOperatingPoint()
                )
            except ValueError as exc:
                logger.debug(f"Battery '{self.device_id}' not resolvable: {exc}")
            full_charge = resolve_full_charge(self, profile)
        self._reference_cache = (key, profile, parameters, full_charge)
        return parameters, full_charge

    def _effective_parameters(self) -> Optional[BatteryOperatingParameters]:
        """Resolve at the reference operating point, None if that is not possible."""
        return self._reference_resolution()[0]

    # ------------------------------------------------------------------
    # Computed fields, evaluated on every access at the reference operating point
    # ------------------------------------------------------------------

    @computed_field  # type: ignore[prop-decorator]
    @property
    def effective_nominal_capacity_wh(self) -> Optional[int]:
        """Effective nominal capacity [Wh]: profile adjustment, else profile.

        None if the battery cannot be resolved.
        """
        p = self._effective_parameters()
        return p.capacity_wh if p is not None else None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def effective_max_charge_power_w(self) -> Optional[float]:
        """Maximum charging power [W] at the reference operating point."""
        p = self._effective_parameters()
        return p.max_charge_power_w if p is not None else None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def effective_max_discharge_power_w(self) -> Optional[float]:
        """Maximum discharging power [W] at the reference operating point."""
        p = self._effective_parameters()
        return p.max_discharge_power_w if p is not None else None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def effective_charging_efficiency(self) -> Optional[float]:
        """Charging efficiency [0.01 ... 1.00] at the maximum charge power."""
        p = self._effective_parameters()
        return p.charging_efficiency if p is not None else None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def effective_discharging_efficiency(self) -> Optional[float]:
        """Discharging efficiency [0.01 ... 1.00] at the maximum discharge power."""
        p = self._effective_parameters()
        return p.discharging_efficiency if p is not None else None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def effective_min_soc_percentage(self) -> Optional[int]:
        """Effective minimum SoC [%], within the technical bounds of the profile."""
        p = self._effective_parameters()
        return p.min_soc_percentage if p is not None else None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def effective_max_soc_percentage(self) -> Optional[int]:
        """Effective maximum SoC [%], within the technical bounds of the profile."""
        p = self._effective_parameters()
        return p.max_soc_percentage if p is not None else None

    # ------------------------------------------------------------------
    # Stationary battery domain settings
    # ------------------------------------------------------------------

    grid_export_rates: Optional[list[float]] = Field(
        default=BATTERY_DEFAULT_GRID_EXPORT_RATES,
        json_schema_extra={
            "description": (
                "Battery-to-grid export rates as factor of maximum discharge "
                "power ]0.00 ... 1.00]. Available to algorithms that explicitly "
                "enable battery-to-grid export; configuring rates alone does not "
                "enable export. [] disables battery export, [1.0] selects full-power export. None uses the "
                "default export rates."
            ),
            "examples": [[0.25, 0.5, 0.75, 1.0], [], [1.0], None],
        },
    )

    @field_validator("grid_export_rates", mode="before")
    def validate_and_sort_grid_export_rates(cls, v: Any) -> list[float]:
        """Normalize export rates to a finite, sorted, duplicate-free list in ]0, 1]."""
        # None means fallback to default values
        if v is None:
            return BATTERY_DEFAULT_GRID_EXPORT_RATES.copy()

        if isinstance(v, str):
            numbers = re.split(r"[,\s]+", v.strip("[]"))
            arr = np.array([float(x) for x in numbers if x])
        else:
            arr = np.array(v, dtype=float)

        if arr.ndim != 1:
            raise ValueError("grid_export_rates must be a one-dimensional list.")
        if not np.isfinite(arr).all():
            raise ValueError("grid_export_rates must contain finite values.")

        # A rate of 0.0 is not an export level - "no export" is expressed by the
        # other battery states - so the lower bound is exclusive.
        if (arr <= 0.0).any() or (arr > 1.0).any():
            raise ValueError("grid_export_rates must be within ]0.0, 1.0].")

        arr = np.unique(arr)
        arr.sort()

        return arr.tolist()

    min_soc_deadline_datetime: Optional[DateTime] = Field(
        default=None,
        json_schema_extra={
            "x-scope": [str(ConfigScope.OHMRAKEL42)],
            "description": (
                "Absolute moment by which 'min_soc_percentage' has to be "
                "reached (departure time). A date time without timezone is read "
                "as local time of the configured location ('general.timezone'). None means end of the optimization horizon."
            ),
            "examples": [None, "2026-07-16T07:00:00+02:00"],
        },
    )
    min_soc_max_duration_h: Optional[float] = Field(
        default=None,
        gt=0,
        allow_inf_nan=False,
        json_schema_extra={
            "x-scope": [str(ConfigScope.OHMRAKEL42)],
            "description": (
                "Maximum time from the start of the optimization until "
                "'min_soc_percentage' has to be reached [h]. Combined with "
                "'min_soc_deadline_datetime' the earlier of the two applies. The time starts "
                "again with every run: with periodic runs the charging can be put off again and "
                "again. Use 'min_soc_deadline_datetime' there."
            ),
            "examples": [None, 6.0],
        },
    )

    charge_start_datetime: Optional[DateTime] = Field(
        default=None,
        json_schema_extra={
            "x-scope": [str(ConfigScope.OHMRAKEL42)],
            "description": (
                "Earliest absolute moment from which the electric vehicle may charge "
                "(electric vehicles only; ignored for stationary batteries), e.g. the "
                "expected plug-in time of a vehicle that is not connected yet. A slot that "
                "begins before this moment is not used for charging; a moment already "
                "reached is no limit. 'min_soc_deadline_datetime' only sets when the target "
                "has to be reached. If the deadline is not after this moment, the target "
                "applies at the end of the optimization horizon, with a warning. A date time "
                "without timezone is read as local time of the configured location "
                "('general.timezone'). None means the vehicle can charge "
                "from the start of the optimization."
            ),
            "examples": [None, "2026-07-15T20:00:00+02:00"],
        },
    )

    soc_value_steps: Optional[list[tuple[float, float]]] = Field(
        default=None,
        json_schema_extra={
            "x-scope": [str(ConfigScope.OHMRAKEL42)],
            "description": EV_SOC_VALUE_STEPS_DESCRIPTION,
            "examples": [None, [[80, 0.25]], [[60, 0.3], [80, 0.22]]],
        },
    )

    @field_validator("soc_value_steps", mode="after")
    @classmethod
    def _validate_soc_value_steps(
        cls, value: Optional[list[tuple[float, float]]]
    ) -> Optional[list[tuple[float, float]]]:
        """Ascending SoC, non-increasing finite amounts; an empty list means no value."""
        return validate_soc_value_steps(value)

    @field_validator("min_soc_deadline_datetime", "charge_start_datetime", mode="before")
    @classmethod
    def transform_deadline_to_datetime(cls, value: Any) -> Optional[DateTime]:
        """Accept the usual date time representations, naive input is local time at the site."""
        if value is None:
            return None
        return to_site_datetime(value)

    # ------------------------------------------------------------------
    # Periodic full charge (stationary batteries)
    # ------------------------------------------------------------------
    #
    # The interval and the detection threshold are battery model properties:
    # they come from the battery profile, see ``resolve_full_charge``.

    full_charge_soc_percentage: int = Field(
        default=100,
        ge=1,
        le=100,
        json_schema_extra={
            "x-scope": [str(ConfigScope.OHMRAKEL42)],
            "description": (
                "State of charge a periodic full charge has to reach [%]. May be "
                "above 'max_soc_percentage', which then applies on the other days. "
                "Capped by the technical maximum SOC of the battery profile. The "
                "interval comes from the battery profile or "
                "'profile_adjustment.full_charge_interval_days'."
            ),
            "examples": [100],
        },
    )
    full_charge_allow_grid: bool = Field(
        default=False,
        json_schema_extra={
            "x-scope": [str(ConfigScope.OHMRAKEL42)],
            "description": (
                "Enforce a due full charge, charging from the grid if needed. "
                "False only raises the maximum state of charge, so that PV surplus "
                "can fill the battery, without enforcing the target."
            ),
            "examples": [False, True],
        },
    )
    full_charge_completion: Literal["soc", "measurement"] = Field(
        default="soc",
        json_schema_extra={
            "x-scope": [str(ConfigScope.OHMRAKEL42)],
            "description": (
                "When a periodic full charge counts as done. 'soc': as soon as the "
                "measured state of charge reaches the detection threshold once. "
                "'measurement': when the completion counter "
                "'measurement_key_full_charge_completed' goes up. Your own script "
                "increments it by whatever rule fits the battery management system "
                "(hold time, cell voltage difference, balancing finished). While the "
                "counter is pending and the measured state of charge is at or above "
                "the detection threshold, an enforced full charge "
                "('full_charge_allow_grid') keeps the battery charging without "
                "discharge, see 'full_charge_max_hold_hours'."
            ),
            "examples": ["soc", "measurement"],
        },
    )
    full_charge_completed_measurement_key: Optional[str] = Field(
        default=None,
        json_schema_extra={
            "x-scope": [str(ConfigScope.OHMRAKEL42)],
            "description": (
                "Measurement key of the full charge completion counter. Defaults to "
                "'<device_id>-full-charge-completed' when null. Only read if "
                "'full_charge_completion' is 'measurement'."
            ),
            "examples": [None, "battery1-full-charge-completed"],
        },
    )
    full_charge_hold_hours: Optional[float] = Field(
        default=None,
        gt=0,
        allow_inf_nan=False,
        json_schema_extra={
            "x-scope": [str(ConfigScope.OHMRAKEL42)],
            "description": (
                "Expected time the battery has to stay at 'full_charge_soc_percentage' "
                "until your script reports the full charge as done [h]. Only a planning "
                "estimate for 'full_charge_completion' 'measurement': the optimizer "
                "places the full charge so that the battery can stay full this long "
                "before the deadline, e.g. in cheap hours or under PV. Whether the full "
                "charge is done still comes only from the completion counter."
            ),
            "examples": [None, 4],
        },
    )
    full_charge_max_hold_hours: float = Field(
        default=12.0,
        gt=0,
        allow_inf_nan=False,
        json_schema_extra={
            "x-scope": [str(ConfigScope.OHMRAKEL42)],
            "description": (
                "Safety limit for 'full_charge_completion' 'measurement' [h]. If the "
                "battery has been at or above the detection threshold this long and "
                "the completion counter has still not gone up, the battery is no longer "
                "held full and an error is logged."
            ),
            "examples": [12.0],
        },
    )

    # ------------------------------------------------------------------
    # Reserve for unplanned consumption (stationary batteries)
    # ------------------------------------------------------------------
    #
    # Operating policy of the household, not a property of the battery model,
    # so it is not part of the battery profile. Same names and meaning as the
    # reserve of the GENETIC optimizer (Akkudoktor-EOS pull request 1552).

    reserve_soc_percentage: Optional[int] = Field(
        default=None,
        ge=0,
        le=100,
        json_schema_extra={
            "x-scope": [str(ConfigScope.OHMRAKEL42)],
            "description": (
                "Reserve for unplanned consumption of a stationary battery [%] (ignored for "
                "electric vehicles). Within 'reserve_soc_time_windows' the plan keeps at least "
                "this state of charge for the planned consumption and reaches it by each window "
                "start, charging from the grid in the cheapest slots if needed. The battery may "
                "still discharge into the reserve down to 'min_soc_percentage' for consumption "
                "the forecast does not contain: with 'adapter_supports_peak_shaving' it covers "
                "the grid import above the planned one from the reserve, otherwise a battery at "
                "its reserve is allowed to discharge and spends the reserve on the planned "
                "consumption as well. With 'reserve_mode' 'load_margin' the energy up "
                "to this state of charge is planned as additional consumption of the windows "
                "ahead instead. Between 'min_soc_percentage' and "
                "'max_soc_percentage'; kept within the technical SOC bounds of the battery "
                "profile. A window of 'reserve_soc_time_windows' with a 'value' uses that value "
                "instead. None disables the reserve in windows without a value."
            ),
            "examples": [None, 40],
        },
    )
    reserve_soc_time_windows: Optional[ValueTimeWindowSequence] = Field(
        default=None,
        json_schema_extra={
            "x-scope": [str(ConfigScope.OHMRAKEL42)],
            "description": (
                "Time windows in local time in which the reserve has to be "
                "available, e.g. different ones on weekends or only in winter months. "
                "A window may set its own reserve [%] as 'value' (e.g. more in winter "
                "than in summer); the first window that contains a slot applies. "
                "None means 06:00-22:00 every day."
            ),
            "examples": [
                None,
                {"windows": [{"start_time": "06:00", "duration": "16 hours"}]},
                {
                    "windows": [
                        {"start_time": "06:00", "duration": "16 hours", "month": 12, "value": 40},
                        {"start_time": "06:00", "duration": "16 hours", "month": 6, "value": 10},
                    ]
                },
            ],
        },
    )
    reserve_mode: Literal["window", "load_margin"] = Field(
        default="window",
        json_schema_extra={
            "x-scope": [str(ConfigScope.OHMRAKEL42)],
            "description": (
                "How the reserve of a stationary battery is planned (ignored for electric "
                "vehicles). "
                "'window': planned discharge stops at the reserve inside the windows, and the "
                "reserve is reached by each window start. "
                "'load_margin': the reserve is no state of charge to keep. The energy between "
                "'min_soc_percentage' and the reserve is added to the load forecast of the "
                "windows ahead, spread evenly over each window, so the plan charges for it "
                "before a window where that is cheaper than importing later. The cheap hours "
                "have to lie before the window start. A window that has begun carries no "
                "margin: the plan follows the forecast there and keeps no energy back for that "
                "window, so the battery covers the consumption as it comes, also with "
                "'adapter_supports_peak_shaving' (no floor, no import threshold of the reserve). "
                "Ahead of a window the plan (load, grid import, costs, state of charge) includes "
                "the margin."
            ),
            "examples": ["window", "load_margin"],
        },
    )

    def resolve_full_charge(self) -> BatteryFullCharge:
        """Return the effective periodic full charge policy of this battery.

        Never raises: if the battery profile is not usable, only the profile
        adjustment and the defaults apply.
        """
        try:
            profile: Optional["BatteryProfile"] = self._load_battery_profile()
        except BatteryResolutionError as exc:
            logger.debug(f"Battery '{self.device_id}': full charge without profile: {exc}")
            profile = None
        return resolve_full_charge(self, profile)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def effective_full_charge_interval_days(self) -> Optional[float]:
        """Maximum days between two full charges [d]: profile adjustment, else profile.

        None if the periodic full charge is disabled.
        """
        return self._reference_resolution()[1].interval_days

    @computed_field  # type: ignore[prop-decorator]
    @property
    def effective_full_charge_detect_percentage(self) -> int:
        """Measured SoC from which the battery counts as fully charged [%]."""
        return self._reference_resolution()[1].detect_percentage

    def to_storage_params(
        self,
        operating_parameters: Optional[BatteryOperatingParameters],
        use_profile_tables: bool,
        *,
        initial_soc_percentage: float,
        is_vehicle: bool = False,
    ) -> "StorageParams":
        """Return the storage parameters of the device by device optimizer.

        Args:
            operating_parameters: Resolved snapshot to convert, e.g. from
                ``resolve_current_operating_parameters_or_defaults``.
            use_profile_tables: Whether to add the SoC dependent power limits and efficiency
                curves of the profile (False for a snapshot resolved without profile).
            initial_soc_percentage: State of charge at the start of the horizon [%].
            is_vehicle: Convert an electric vehicle: it has no minimum state of charge (the
                configured minimum is its charge target, see ``VehicleTarget``), no storage
                cost and no discharging.

        Raises:
            BatteryResolutionError: See ``resolve_operating_parameters``.
        """
        import numpy as np

        from akkudoktoreos.devices.models.storage import (
            DEFAULT_CHARGE_RATES,
            StorageParams,
        )

        p, profile = self._storage_snapshot(operating_parameters, use_profile_tables)
        power = self._storage_power_parameters(p, profile)

        def table(values: Optional[list[float]]) -> Optional[tuple[float, ...]]:
            return None if values is None else tuple(float(v) for v in values)

        def curve(
            points: Optional[list[tuple[float, float]]],
        ) -> Optional[tuple[tuple[float, float], ...]]:
            return None if points is None else tuple((float(a), float(b)) for a, b in points)

        max_charge = power["max_charge_power_w"]
        max_charge = float(p.capacity_wh) if max_charge is None else float(max_charge)
        max_discharge = power.get("max_discharge_power_w")
        rates = (
            tuple(float(r) for r in np.unique(np.asarray(self.charge_rates, dtype=float)))
            if self.charge_rates is not None and len(self.charge_rates)
            else DEFAULT_CHARGE_RATES
        )
        # Levels the device cannot run are no choice of the plan (0 = no charging stays).
        least_w = self.min_charge_power_w or 0.0
        rates = tuple(
            r for r in rates if r == 0.0 or (max_charge > 0.0 and r * max_charge >= least_w - 1e-6)
        ) or (0.0,)
        modes = self.supported_operation_modes
        if modes is not None and "FORCED_CHARGE" not in modes and not is_vehicle:
            rates = (0.0,)
        return StorageParams(
            capacity_wh=float(p.capacity_wh),
            initial_soc_pct=float(initial_soc_percentage),
            min_soc_pct=0.0 if is_vehicle else float(p.min_soc_percentage),
            max_soc_pct=float(p.max_soc_percentage),
            charging_efficiency=float(p.charging_efficiency),
            discharging_efficiency=float(p.discharging_efficiency),
            max_charge_power_w=max_charge,
            max_discharge_power_w=max_charge if max_discharge is None else float(max_discharge),
            lcos_per_kwh=0.0 if is_vehicle else float(self.levelized_cost_of_storage_amt_kwh),
            standby_power_w=0.0 if is_vehicle or profile is None else profile.standby_power_w,
            self_discharge_per_day=(
                0.0 if is_vehicle or profile is None else profile.self_discharge_per_day
            ),
            charge_rates=rates,
            peak_shaving=self.adapter_supports_peak_shaving and not is_vehicle,
            charge_power_step_w=self.charge_power_step_w,
            charge_power_limit_w_by_soc=table(power.get("charge_power_limit_w_by_soc")),
            discharge_power_limit_w_by_soc=table(power.get("discharge_power_limit_w_by_soc")),
            charging_efficiency_curve=curve(power.get("charging_efficiency_curve")),
            discharging_efficiency_curve=curve(power.get("discharging_efficiency_curve")),
            interpolate_charge_efficiency=profile is not None
            and profile.charge_efficiency_map is not None,
            interpolate_discharge_efficiency=profile is not None
            and profile.discharge_efficiency_map is not None,
            is_vehicle=is_vehicle,
        )

    @field_validator("charge_rates", mode="before")
    def validate_and_sort_charge_rates(cls, v: Any) -> NDArray[Shape["*"], float]:
        # None means fallback to default values
        if v is None:
            return np.asarray(BATTERY_DEFAULT_CHARGE_RATES, dtype=float).copy()

        # Convert to numpy array
        if isinstance(v, str):
            # Remove brackets and split by comma or whitespace
            numbers = re.split(r"[,\s]+", v.strip("[]"))

            # Filter out any empty strings and convert to floats
            arr = np.array([float(x) for x in numbers if x])
        else:
            arr = np.array(v, dtype=float)

        # Must not be empty
        if arr.size == 0:
            raise ValueError("charge_rates must contain at least one value.")
        if arr.ndim != 1 or not np.isfinite(arr).all():
            raise ValueError("charge_rates must be a one-dimensional list of finite values.")

        # Enforce bounds: 0.0 ≤ x ≤ 1.0
        if (arr < 0.0).any() or (arr > 1.0).any():
            raise ValueError("charge_rates must be within [0.0, 1.0].")

        # Remove duplicates + sort
        arr = np.unique(arr)
        arr.sort()

        return arr

    @field_validator("discharge_rates", mode="before")
    @classmethod
    def validate_and_sort_discharge_rates(cls, v: Any) -> list[float]:
        """Normalize discharge ceilings to a finite, sorted, duplicate-free list in ]0, 1]."""
        if v is None:
            return list(BATTERY_DEFAULT_DISCHARGE_RATES)
        if isinstance(v, str):
            numbers = re.split(r"[,\s]+", v.strip("[]"))
            arr = np.array([float(x) for x in numbers if x], dtype=float)
        else:
            arr = np.array(v, dtype=float)
        if arr.size == 0:
            return []
        if arr.ndim != 1 or not np.isfinite(arr).all():
            raise ValueError("discharge_rates must be a one-dimensional list of finite values.")
        # 0.0 is not a level: "no discharging" is always available to the optimizer.
        if (arr <= 0.0).any() or (arr > 1.0).any():
            raise ValueError("discharge_rates must be within ]0.0, 1.0].")
        return [float(x) for x in np.unique(arr)]

    @field_validator("supported_operation_modes", mode="after")
    @classmethod
    def _validate_supported_operation_modes(
        cls, modes: Optional[list[PlannedBatteryMode]]
    ) -> Optional[list[PlannedBatteryMode]]:
        if modes is None:
            return None
        if len(set(modes)) != len(modes):
            raise ValueError("supported_operation_modes must not contain a mode twice.")
        if not {"IDLE", "SELF_CONSUMPTION", "NON_EXPORT"} & set(modes):
            raise ValueError(
                "supported_operation_modes needs at least one of IDLE, SELF_CONSUMPTION and "
                "NON_EXPORT: the other modes are not possible in every state of charge."
            )
        return modes

    def _cannot_hold_full_charge(self) -> bool:
        """Return whether a full charge has to be held, but no supported mode can hold it."""
        modes = self.supported_operation_modes
        return (
            modes is not None
            and self.full_charge_allow_grid
            and self.full_charge_completion == "measurement"
            and not {"FORCED_CHARGE", "NON_EXPORT"} & set(modes)
        )

    @model_validator(mode="after")
    def _validate_supported_modes_of_other_settings(self) -> "BatteriesCommonSettings":
        modes = self.supported_operation_modes
        if modes is None or len(modes) == len(get_args(PlannedBatteryMode)):
            return self
        if is_partial_update():  # the merged configuration is checked again
            return self
        if "IDLE" in modes and not self.pv_charge_switchable:
            raise ValueError(
                "supported_operation_modes contains IDLE, which needs pv_charge_switchable = true. "
                "Set it or remove IDLE."
            )
        # An interval of the profile cannot be read here, see check_profile().
        if (
            self.profile_adjustment.full_charge_interval_days is not None
            and self._cannot_hold_full_charge()
        ):
            raise ValueError(_FULL_CHARGE_HOLD_UNSUPPORTED)
        # A window without a value uses reserve_soc_percentage. No window means every slot.
        windows = self.reserve_soc_time_windows.windows if self.reserve_soc_time_windows else []
        reserves = [
            self.reserve_soc_percentage if window.value is None else window.value
            for window in windows
        ] or [self.reserve_soc_percentage]
        # A reserve at the minimum state of charge keeps nothing back.
        reserve = self.reserve_mode == "window" and any(
            value is not None and value > self.min_soc_percentage for value in reserves
        )
        if not (reserve and self.adapter_supports_peak_shaving and "SELF_CONSUMPTION" in modes):
            return self
        # Where the reserve limits the discharge, the instructions hold the battery instead.
        needed = ["NON_EXPORT"]
        if self.adapter_supports_pv_charge_limit:
            needed.append("IDLE")
        missing = [mode for mode in needed if mode not in modes]
        if missing:
            raise ValueError(
                "The reserve with adapter_supports_peak_shaving holds the battery and needs "
                f"{' and '.join(missing)} in supported_operation_modes."
            )
        return self

    @model_validator(mode="after")
    def _validate_soc_range(self) -> "BatteriesCommonSettings":
        if self.min_soc_percentage > self.max_soc_percentage:
            raise ValueError("min_soc_percentage must be <= max_soc_percentage")
        reserve = self.reserve_soc_percentage
        if reserve is not None and not (
            self.min_soc_percentage <= reserve <= self.max_soc_percentage
        ):
            raise ValueError(
                "reserve_soc_percentage must be between min_soc_percentage and max_soc_percentage"
            )
        if self.reserve_soc_time_windows is not None:
            for window in self.reserve_soc_time_windows.windows:
                if window.value is not None and not (
                    self.min_soc_percentage <= window.value <= self.max_soc_percentage
                ):
                    raise ValueError(
                        "reserve_soc_time_windows values must be between min_soc_percentage "
                        "and max_soc_percentage"
                    )
        detect_percentage = self.profile_adjustment.full_charge_detect_percentage
        if detect_percentage is not None and detect_percentage > self.full_charge_soc_percentage:
            raise ValueError(
                "profile_adjustment.full_charge_detect_percentage must be <= "
                "full_charge_soc_percentage"
            )
        max_charge_power_w = self.profile_adjustment.max_charge_power_w
        if (
            self.min_charge_power_w is not None
            and max_charge_power_w is not None
            and self.min_charge_power_w > max_charge_power_w
        ):
            raise ValueError("min_charge_power_w must be <= profile_adjustment.max_charge_power_w")
        return self

    @computed_field  # type: ignore[prop-decorator]
    @property
    def measurement_key_soc_factor(self) -> str:
        """Measurement key for SoC as factor of total capacity [0.0 ... 1.0]."""
        return f"{self.device_id}-soc-factor"

    @computed_field  # type: ignore[prop-decorator]
    @property
    def measurement_key_temperature_degc(self) -> str:
        """Measurement key for the battery temperature [degC]."""
        return f"{self.device_id}-temperature-degc"

    @computed_field  # type: ignore[prop-decorator]
    @property
    def measurement_key_charge_power_w(self) -> str:
        """Measurement key for the charge power [W], used to compute the charging efficiency."""
        return f"{self.device_id}-charge-power-w"

    @computed_field  # type: ignore[prop-decorator]
    @property
    def measurement_key_discharge_power_w(self) -> str:
        """Measurement key for the discharge power [W], used for the discharging efficiency."""
        return f"{self.device_id}-discharge-power-w"

    @computed_field  # type: ignore[prop-decorator]
    @property
    def measurement_key_power_l1_w(self) -> str:
        """Measurement key for L1 power [W]."""
        return f"{self.device_id}-power-l1-w"

    @computed_field  # type: ignore[prop-decorator]
    @property
    def measurement_key_power_l2_w(self) -> str:
        """Measurement key for L2 power [W]."""
        return f"{self.device_id}-power-l2-w"

    @computed_field  # type: ignore[prop-decorator]
    @property
    def measurement_key_power_l3_w(self) -> str:
        """Measurement key for L3 power [W]."""
        return f"{self.device_id}-power-l3-w"

    @computed_field  # type: ignore[prop-decorator]
    @property
    def measurement_key_power_3_phase_sym_w(self) -> str:
        """Measurement key for symmetric 3-phase power [W]."""
        return f"{self.device_id}-power-3-phase-sym-w"

    @computed_field  # type: ignore[prop-decorator]
    @property
    def measurement_key_full_charge_completed(self) -> str:
        """Measurement key for the full charge completion counter."""
        return self.full_charge_completed_measurement_key or (
            f"{self.device_id}-full-charge-completed"
        )

    @computed_field  # type: ignore[prop-decorator]
    @property
    def measurement_keys(self) -> list[str]:
        """All measurement keys for this battery."""
        keys = [
            self.measurement_key_soc_factor,
            self.measurement_key_temperature_degc,
            self.measurement_key_charge_power_w,
            self.measurement_key_discharge_power_w,
            self.measurement_key_power_l1_w,
            self.measurement_key_power_l2_w,
            self.measurement_key_power_l3_w,
            self.measurement_key_power_3_phase_sym_w,
        ]
        if self.full_charge_completion == "measurement":
            keys.append(self.measurement_key_full_charge_completed)
        return keys

"""Inverter device settings.

The technical inverter data (nominal power, efficiency curves, AC charge power
limit of the model, power derating) comes from an inverter profile (see
``InverterProfileSettings``). The user selects the profile by name via
``inverter_profile`` (default ``generic-hybrid``) and describes how the
installed unit differs from it in ``profile_adjustment``.

``InverterCommonSettings`` holds the configuration fields, their validation and
the measurement keys. The other concerns live in their own modules:

- ``profilestore``: loading (and caching) the compiled inverter profile.
- ``invertermeasurement``: reading the ambient temperature from the
  measurements.
- ``inverterresolution``: resolving the effective parameters from profile,
  profile adjustment and operating point (pure functions).

The computed ``effective_*`` fields are evaluated at the reference operating
point (``InverterOperatingPoint()``: 45 degC ambient temperature). They never
raise; they are None if the inverter cannot be resolved.
"""

from typing import TYPE_CHECKING, Any, Optional

from loguru import logger
from pydantic import Field, computed_field, field_validator

from akkudoktoreos.config.configabc import ConfigScope, SettingsBaseModel
from akkudoktoreos.devices.devicesabc import validate_efficiency_curve
from akkudoktoreos.devices.settings import invertermeasurement
from akkudoktoreos.devices.settings.devicebasesettings import (
    DevicesBaseSettings,
)
from akkudoktoreos.devices.settings.inverterresolution import (
    INVERTER_FALLBACK_NOMINAL_POWER_W,
    InverterOperatingParameters,
    InverterOperatingPoint,
    InverterResolutionError,
    check_inverter_adjustment,
    resolve_inverter_parameters,
    resolve_inverter_parameters_without_profile,
    resolve_nominal_power_w,
)
from akkudoktoreos.utils.datetimeutil import DateTime

if TYPE_CHECKING:
    from akkudoktoreos.devices.models.inverter import InverterParams
    from akkudoktoreos.devices.profile.inverterprofile import InverterProfile


# Name of the inverter profile used when the user selects none.
INVERTER_DEFAULT_PROFILE: str = "generic-hybrid"


class InverterProfileAdjustment(SettingsBaseModel):
    """How an inverter unit differs from its inverter profile.

    None keeps the profile value.
    """

    nominal_power_w: Optional[float] = Field(
        default=None,
        gt=0,
        allow_inf_nan=False,
        json_schema_extra={
            "description": (
                "Nominal AC power of the installed inverter [W]. Replaces the nominal "
                "power of the inverter profile. Required if the profile is generic and "
                "provides no nominal power. The effective value is available as "
                "'effective_nominal_power_w'."
            ),
            "examples": [None, 10000],
        },
    )
    max_power_w: Optional[float] = Field(
        default=None,
        gt=0,
        allow_inf_nan=False,
        json_schema_extra={
            "description": (
                "Maximum AC power of the installation [W], e.g. a configured output "
                "limit. Can only lower the (derated) nominal power. The effective value "
                "is available as 'effective_max_power_w'."
            ),
            "examples": [None, 8000],
        },
    )
    max_ac_charge_power_w: Optional[float] = Field(
        default=None,
        ge=0,
        allow_inf_nan=False,
        json_schema_extra={
            "description": (
                "AC charge power limit of the installation [W]. Can only lower the limit "
                "of the inverter profile. 0 disables AC charging. The effective value is "
                "available as 'effective_max_ac_charge_power_w'."
            ),
            "examples": [None, 0, 5000],
        },
    )
    ac_to_dc_efficiency: Optional[float] = Field(
        default=None,
        ge=0,
        le=1,
        allow_inf_nan=False,
        json_schema_extra={
            "description": (
                "AC to DC efficiency. Scales the efficiency curve of the profile so that "
                "this is its highest value; the curve keeps its shape over the load. 1 is "
                "constant (no losses). 0 disables AC charging. None uses the profile."
            ),
            "examples": [None, 0.95],
        },
    )
    dc_to_ac_efficiency: Optional[float] = Field(
        default=None,
        gt=0,
        le=1,
        allow_inf_nan=False,
        json_schema_extra={
            "description": (
                "DC to AC efficiency. Scales the efficiency curve of the profile so that "
                "this is its highest value; the curve keeps its shape over the load. 1 is "
                "constant (no losses). None uses the profile."
            ),
            "examples": [None, 0.95],
        },
    )
    dc_to_ac_efficiency_curve: Optional[list[tuple[float, float]]] = Field(
        default=None,
        json_schema_extra={
            "description": (
                "DC to AC efficiency over the load fraction of the nominal power. Replaces "
                "'dc_to_ac_efficiency' and the curve of the profile. None uses these."
            ),
            "examples": [None, [[0.05, 0.9], [1.0, 0.96]]],
        },
    )
    ac_charge_limits_total_charge: Optional[bool] = Field(
        default=None,
        json_schema_extra={
            "description": (
                "Whether the AC charge power limit also limits PV charging. None uses the profile."
            ),
            "examples": [None, True],
        },
    )

    @field_validator("dc_to_ac_efficiency_curve")
    @classmethod
    def _validate_dc_to_ac_efficiency_curve(
        cls, value: Optional[list[tuple[float, float]]]
    ) -> Optional[list[tuple[float, float]]]:
        return validate_efficiency_curve(value)


class InverterCommonSettings(DevicesBaseSettings):
    """Inverter device settings.

    An inverter bridges a DC bus (PV / battery) and an AC bus (grid /
    household). It must therefore have at least one DC port and one AC
    port.
    """

    # ------------------------------------------------------------------
    # Shared inverter fields
    # ------------------------------------------------------------------

    inverter_profile: str = Field(
        default=INVERTER_DEFAULT_PROFILE,
        min_length=1,
        json_schema_extra={
            "description": (
                "Name of the inverter profile (without '.json') providing the nominal "
                "power, efficiency curves, AC charge power limit and power derating. "
                "Differences of this unit go into 'profile_adjustment'."
            ),
            "examples": [INVERTER_DEFAULT_PROFILE],
            "x-scope": [
                str(ConfigScope.OHMRAKEL42),
            ],
        },
    )
    profile_adjustment: InverterProfileAdjustment = Field(
        default_factory=InverterProfileAdjustment,
        json_schema_extra={
            "description": (
                "How this inverter unit differs from its inverter profile: nominal power "
                "and installation limits."
            ),
            "examples": [{"nominal_power_w": 10000}],
            "x-scope": [
                str(ConfigScope.OHMRAKEL42),
            ],
        },
    )
    dc_to_ac_efficiency_reference_load_fraction: float = Field(
        default=0.06,
        ge=0,
        le=1,
        json_schema_extra={
            "description": (
                "Load fraction of the effective maximum power (0–1) at which the DC→AC "
                "efficiency curve is evaluated to value stored battery energy without a "
                "specific conversion (remaining energy at the end of the horizon, AC "
                "charge break-even). Should represent the typical load served by the "
                "battery, e.g. the night-time base load. Default 0.06."
            ),
            "examples": [0.06, 0.1],
            "x-scope": [str(ConfigScope.OHMRAKEL42)],
        },
    )
    battery_id: Optional[str] = Field(
        default=None,
        json_schema_extra={
            "description": ("Device ID of the battery."),
            "examples": [None],
            "x-scope": [
                str(ConfigScope.OHMRAKEL42),
            ],
        },
    )

    # ------------------------------------------------------------------
    # Inverter profile loading (see profilestore)
    # ------------------------------------------------------------------

    def get_inverter_profile(self) -> "InverterProfile":
        """Return the compiled inverter profile for ``inverter_profile``.

        Raises:
            FileNotFoundError: If the configured inverter profile does not exist.
            ValueError: If the profile document fails validation.
        """
        from akkudoktoreos.devices.profile.inverterprofile import (
            InverterProfileSettings,
        )
        from akkudoktoreos.devices.profile.profilestore import get_profile_store

        return get_profile_store().get(InverterProfileSettings, self.inverter_profile)

    def _load_inverter_profile(self) -> "InverterProfile":
        """Return the compiled inverter profile, or raise an error naming the inverter.

        Raises:
            InverterResolutionError: If the profile does not exist, cannot be
                read or fails validation.
        """
        try:
            return self.get_inverter_profile()
        except InverterResolutionError:
            raise
        except (OSError, ValueError) as exc:
            raise InverterResolutionError(
                f"Inverter '{self.device_id}': inverter profile '{self.inverter_profile}' "
                f"is not usable: {exc}"
            ) from exc

    # ------------------------------------------------------------------
    # Measurement access (see invertermeasurement)
    # ------------------------------------------------------------------

    async def measure_operating_point(
        self, target_datetime: Optional[DateTime] = None
    ) -> InverterOperatingPoint:
        """Read the ambient temperature from the measurements, 45 degC if unavailable."""
        return await invertermeasurement.measure_operating_point(self, target_datetime)

    # ------------------------------------------------------------------
    # Parameter resolution (see inverterresolution)
    # ------------------------------------------------------------------

    def resolve_operating_parameters(
        self, operating_point: Optional[InverterOperatingPoint] = None
    ) -> InverterOperatingParameters:
        """Resolve the effective parameters at an operating point.

        Args:
            operating_point: Conditions to evaluate the profile at, the reference
                operating point (45 degC) if None.

        Raises:
            InverterResolutionError: If the profile is not usable or the
                parameters cannot be resolved.
        """
        return resolve_inverter_parameters(
            self, self._load_inverter_profile(), operating_point or InverterOperatingPoint()
        )

    async def resolve_current_operating_parameters(
        self, target_datetime: Optional[DateTime] = None
    ) -> InverterOperatingParameters:
        """Resolve the effective parameters at the measured ambient temperature.

        Raises:
            InverterResolutionError: See ``resolve_operating_parameters``.
        """
        operating_point = await self.measure_operating_point(target_datetime)
        return self.resolve_operating_parameters(operating_point)

    def resolve_operating_parameters_or_defaults(
        self, operating_point: Optional[InverterOperatingPoint] = None, report: bool = True
    ) -> InverterOperatingParameters:
        """Resolve for the optimizations; never raises.

        Optimization parameters must always be valid, so a configuration that
        cannot be resolved gives defaults and an error log:

        - an unusable inverter profile is replaced by the packaged
          ``generic-hybrid`` profile with this unit's profile adjustment,
        - a missing nominal power, or no usable profile at all, gives the
          fallback values (``INVERTER_FALLBACK_*``),

        An inverter derated to zero power at the operating point gets a maximum
        power of 0 W and a warning log. Its limit is never replaced by the one at
        another temperature.

        Args:
            operating_point: Operating point to evaluate the profile at, the
                reference operating point if None.
            report: Whether to log an error naming the inverter, the problem
                and the defaults used.

        Returns:
            The parameters.
        """
        if operating_point is None:
            operating_point = InverterOperatingPoint()
        problems: list[str] = []
        defaults: list[str] = []
        profile: Optional["InverterProfile"] = None
        try:
            profile = self._load_inverter_profile()
        except InverterResolutionError as exc:
            problems.append(str(exc))
            if self.inverter_profile != INVERTER_DEFAULT_PROFILE:
                try:
                    from akkudoktoreos.devices.profile.inverterprofile import (
                        InverterProfileSettings,
                    )
                    from akkudoktoreos.devices.profile.profilestore import (
                        get_profile_store,
                    )

                    profile = get_profile_store().get(
                        InverterProfileSettings, INVERTER_DEFAULT_PROFILE
                    )
                    defaults.append(f"inverter profile '{INVERTER_DEFAULT_PROFILE}'")
                except (OSError, ValueError) as default_exc:
                    problems.append(str(default_exc))

        parameters: Optional[InverterOperatingParameters] = None
        if profile is not None:
            settings: InverterCommonSettings = self
            try:
                resolve_nominal_power_w(settings, profile)
            except InverterResolutionError as exc:
                problems.append(str(exc))
                defaults.append(f"nominal power {INVERTER_FALLBACK_NOMINAL_POWER_W:g} W")
                settings = self.model_copy(
                    update={
                        "profile_adjustment": self.profile_adjustment.model_copy(
                            update={"nominal_power_w": INVERTER_FALLBACK_NOMINAL_POWER_W}
                        )
                    }
                )
            parameters = resolve_inverter_parameters(
                settings, profile, operating_point, allow_zero_power=True
            )
            if parameters.max_power_w == 0.0 and report:
                logger.warning(
                    "Inverter '{}': its profile allows no power at the ambient temperature. "
                    "It is planned with 0 W.",
                    self.device_id,
                )
        if parameters is None:
            parameters, fallback_defaults = resolve_inverter_parameters_without_profile(
                self, operating_point
            )
            defaults.extend(fallback_defaults)
        if problems and report:
            logger.error(
                "{} Using defaults for the optimization: {}.",
                " ".join(problems),
                ", ".join(defaults),
            )
        return parameters

    async def resolve_current_operating_parameters_or_defaults(
        self, target_datetime: Optional[DateTime] = None, report: bool = True
    ) -> InverterOperatingParameters:
        """Resolve like ``resolve_operating_parameters_or_defaults`` at the measured temperature.

        Args:
            target_datetime: Datetime the measurement is looked up for, now if None.
            report: Whether to log the configuration error and the defaults used.

        Returns:
            The parameters.
        """
        operating_point = await self.measure_operating_point(target_datetime)
        parameters = self.resolve_operating_parameters_or_defaults(operating_point, report)
        logger.debug(
            f"Inverter '{self.device_id}' at {parameters.temperature_degC} degC: "
            f"maximum power {parameters.max_power_w} W."
        )
        return parameters

    def uses_profile(self, kind: str, name: str) -> bool:
        """Return whether this inverter uses the profile of the given kind and name."""
        from akkudoktoreos.devices.profile.inverterprofile import (
            InverterProfileSettings,
        )

        return kind == InverterProfileSettings.profile_kind and name == self.inverter_profile

    def check_profile(self) -> tuple[list[str], list[str]]:
        """Check that the inverter can be resolved from its profile.

        Returns:
            ``(errors, warnings)``: an error if the inverter cannot be resolved,
            warnings for installation limits without effect.
        """
        try:
            parameters = self.resolve_operating_parameters()
        except InverterResolutionError as exc:
            return [str(exc)], []
        return [], check_inverter_adjustment(self, parameters)

    def _effective_parameters(self) -> Optional[InverterOperatingParameters]:
        """Resolve at the reference operating point, None if that is not possible."""
        try:
            return self.resolve_operating_parameters()
        except ValueError as exc:
            logger.debug(f"Inverter '{self.device_id}' not resolvable: {exc}")
            return None

    # ------------------------------------------------------------------
    # Computed fields, evaluated on every access at the reference operating point
    # ------------------------------------------------------------------

    @computed_field  # type: ignore[prop-decorator]
    @property
    def effective_nominal_power_w(self) -> Optional[float]:
        """Effective nominal AC power [W]: profile adjustment, else profile."""
        p = self._effective_parameters()
        return p.nominal_power_w if p is not None else None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def effective_max_power_w(self) -> Optional[float]:
        """Maximum AC power [W] at the reference temperature, derated and capped."""
        p = self._effective_parameters()
        return p.max_power_w if p is not None else None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def effective_max_ac_charge_power_w(self) -> Optional[float]:
        """AC charge power limit [W] at the reference temperature; 0 disables AC charging."""
        p = self._effective_parameters()
        return p.max_ac_charge_power_w if p is not None else None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def effective_dc_to_ac_efficiency(self) -> Optional[float]:
        """DC→AC efficiency at the reference load fraction."""
        p = self._effective_parameters()
        return p.dc_to_ac_efficiency if p is not None else None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def effective_ac_to_dc_efficiency(self) -> Optional[float]:
        """AC→DC efficiency at the AC charge power limit."""
        p = self._effective_parameters()
        return p.ac_to_dc_efficiency if p is not None else None

    # ------------------------------------------------------------------
    # Inverter model conversion
    # ------------------------------------------------------------------

    def to_inverter_params(
        self,
        operating_parameters: Optional[InverterOperatingParameters] = None,
        battery_index: Optional[int] = None,
    ) -> "InverterParams":
        """Return the inverter parameters of the device by device optimizer.

        Args:
            operating_parameters: Resolved snapshot to convert, e.g. from
                ``resolve_current_operating_parameters_or_defaults``. None resolves at the
                reference operating point.
            battery_index: Index of the attached battery in the list of batteries of the plan,
                None for an inverter without battery.

        Raises:
            InverterResolutionError: If the snapshot is resolved here and the inverter cannot
                be resolved.
        """
        from akkudoktoreos.devices.models.inverter import InverterParams

        p = operating_parameters or self.resolve_operating_parameters()

        def curve(points: Any) -> Optional[tuple[tuple[float, float], ...]]:
            return tuple((float(a), float(b)) for a, b in points) if points else None

        return InverterParams(
            max_power_w=float(p.max_power_w),
            battery_index=battery_index,
            dc_to_ac_efficiency=float(p.dc_to_ac_efficiency),
            ac_to_dc_efficiency=float(p.ac_to_dc_efficiency),
            dc_to_ac_efficiency_curve=curve(p.dc_to_ac_efficiency_curve),
            ac_to_dc_efficiency_curve=curve(p.ac_to_dc_efficiency_curve),
            max_ac_charge_power_w=p.max_ac_charge_power_w,
            ac_charge_limits_total_charge=p.ac_charge_limits_total_charge,
            dc_to_ac_efficiency_reference_load_fraction=float(
                self.dc_to_ac_efficiency_reference_load_fraction
            ),
        )

    @computed_field  # type: ignore[prop-decorator]
    @property
    def measurement_key_temperature_degc(self) -> str:
        """Measurement key for the ambient temperature of the inverter [degC]."""
        return f"{self.device_id}-temperature-degc"

    @computed_field  # type: ignore[prop-decorator]
    @property
    def measurement_keys(self) -> list[str]:
        """Measurement keys for this inverter: the ambient temperature."""
        return [self.measurement_key_temperature_degc]

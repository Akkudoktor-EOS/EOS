"""Versioned hardware plugin API. Public methods enforce the safety boundary."""
from abc import ABC, abstractmethod
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import ClassVar, Mapping

API_VERSION = 2


@dataclass(frozen=True)
class BatteryCommand:
    mode: str
    charge_w: float = 0
    discharge_w: float = 0
    min_soc: float | None = None
    max_soc: float | None = None
    net_demand_w: float | None = None
    required_discharge_w: float = 0


@dataclass(frozen=True)
class PluginInfo:
    identifier: str
    name: str
    kind: str
    api_version: int = API_VERSION


@dataclass(frozen=True)
class PluginField:
    key: str
    label: str
    kind: str = "entity"
    required: bool = True
    default: object = None
    domains: tuple[str, ...] = ()
    choices: tuple[str, ...] = ()


@dataclass(frozen=True)
class BatteryFeatures:
    charge_limit: bool = True
    discharge_limit: bool = True
    grid_charge: bool = True
    grid_discharge: bool = False


@dataclass(frozen=True)
class WallboxFeatures:
    phase_switching: bool = True
    optional_connection: bool = False
    # Only on or off at the charger's own current (e.g. a switched socket); see controller.
    fixed_current: bool = False
    # False: the wallbox is only measured (e.g. the generic wallbox without control entities);
    # the vehicle is planned by EOS, but charging control cannot be enabled.
    control: bool = True


@dataclass(frozen=True)
class Measurement:
    """Canonical units: W, ct/kWh or percent; timestamp of the observation."""
    value: float | None
    sample: datetime | None


@dataclass(frozen=True)
class InverterReading:
    measurements: Mapping[str, Measurement] = field(default_factory=dict)


class InverterDriver(ABC):
    """Read-only generation device, with the same measurement safety boundary."""
    provides_site_consumption: ClassVar[bool] = False
    measurement_keys: ClassVar[tuple[str, ...]] = ("solar", "inverter_ac")
    info: ClassVar[PluginInfo]
    configuration: ClassVar[tuple[PluginField, ...]]
    ids: Mapping[str, str]

    def read(self, states: dict, now: datetime) -> InverterReading:
        from .measurements import checked_measurements
        from .diagnostics import checked_plugin_read
        def collect():
            value = self._read(states, now)
            if not isinstance(value, InverterReading):
                raise PluginContractError("Inverter plugin must return InverterReading")
            return replace(value, measurements=checked_measurements(value.measurements, self.measurement_keys, now)), value
        return checked_plugin_read(self, now, collect)

    @abstractmethod
    def _read(self, states: dict, now: datetime) -> InverterReading: ...


@dataclass(frozen=True)
class PowerSupplyReading:
    """Explicit operating mode, independent of measured grid power."""
    mode: str
    sample: datetime | None


@dataclass(frozen=True)
class BatteryReading:
    soc: float | None
    charge: float | None
    discharge: float | None
    soc_sample: datetime | None = None
    charge_sample: datetime | None = None
    discharge_sample: datetime | None = None
    measurements: Mapping[str, Measurement] = field(default_factory=dict)
    power_supply: PowerSupplyReading | None = None


@dataclass(frozen=True)
class WallboxReading:
    watts: float | None
    status: str
    enabled: bool
    phases: int | None
    amps: float | None
    step: float | None
    maximum: float | None
    sample: datetime | None
    measurements: Mapping[str, Measurement] = field(default_factory=dict)
    max_phases: int | None = None
    nominal_voltage: float | None = None

    @property
    def max_power_w(self):
        return self.maximum * self.max_phases * self.nominal_voltage if all(
            value is not None for value in (self.maximum, self.max_phases, self.nominal_voltage)) else None

    @property
    def plugged(self):
        return self.status in {"connected", "charging", "wakeup"}

    @property
    def charging(self):
        return self.enabled and self.status == "charging" and (self.watts or 0) > 500


class PluginContractError(ValueError):
    """A plugin does not satisfy the published API."""


class UnsupportedFeature(PluginContractError):
    """A command requests a capability this device does not provide."""


class BatteryDriver(ABC):
    uses_dispatch_context: ClassVar[bool] = False
    # True only for a measured site total, not grid + this inverter's output.
    provides_site_consumption: ClassVar[bool] = False
    soc_max_age: ClassVar[int] = 120
    measurement_keys: ClassVar[tuple[str, ...]] = ("battery_soc", "battery_charge", "battery_discharge")
    info: ClassVar[PluginInfo]
    configuration: ClassVar[tuple[PluginField, ...]]
    features: BatteryFeatures
    ids: Mapping[str, str]

    def power_limits(self, states: dict) -> tuple[float, float] | None:
        """Optional current hardware caps (charge W, discharge W), without writes."""
        return None

    def read(self, states: dict, now: datetime) -> BatteryReading:
        from .sanitiser import battery_reading
        from .measurements import checked_measurements
        from .diagnostics import checked_plugin_read
        def collect():
            raw = self._read(states,now)
            result = battery_reading(raw,now,soc_max_age=self.soc_max_age)
            return replace(result, measurements=checked_measurements(result.measurements, self.measurement_keys, now)), raw
        return checked_plugin_read(self, now, collect)

    def apply(self, command: BatteryCommand, states: dict) -> None:
        from .sanitiser import battery_command
        command = battery_command(command)
        if command.mode in {"grid_charge","grid_discharge"} and not getattr(self.features,command.mode):
            raise UnsupportedFeature(command.mode)
        if command.mode in {"limits","block_discharge"} and (not self.features.charge_limit or not self.features.discharge_limit):
            raise UnsupportedFeature("battery limits")
        if self._apply(command,states) is not None:
            raise PluginContractError("Battery apply must return None")

    def release(self, states: dict) -> None:
        if self._release(states) is not None:
            raise PluginContractError("Battery release must return None")

    @abstractmethod
    def _read(self, states: dict, now: datetime) -> BatteryReading: ...
    @abstractmethod
    def _apply(self, command: BatteryCommand, states: dict) -> None: ...
    @abstractmethod
    def _release(self, states: dict) -> None: ...


class WallboxDriver(ABC):
    device_key: ClassVar[str | None] = None
    measurement_keys: ClassVar[tuple[str, ...]] = ("car",)
    info: ClassVar[PluginInfo]
    configuration: ClassVar[tuple[PluginField, ...]]
    features: WallboxFeatures
    ids: Mapping[str, str]

    def read(self, states: dict, now: datetime) -> WallboxReading:
        from .sanitiser import wallbox_reading
        from .measurements import checked_measurements
        from .diagnostics import checked_plugin_read
        def collect():
            raw = self._read(states,now)
            result = wallbox_reading(raw,now)
            return replace(result, measurements=checked_measurements(result.measurements, self.measurement_keys, now)), raw
        return checked_plugin_read(self, now, collect)

    def pause(self, state: WallboxReading) -> None:
        from .sanitiser import wallbox_reading
        if self._pause(wallbox_reading(state)) is not None:
            raise PluginContractError("Wallbox pause must return None")

    def phase(self, phases: int, state: WallboxReading) -> bool:
        from .sanitiser import wallbox_reading
        if type(phases) is not int or phases not in (1,3):
            raise PluginContractError("Invalid phase count")
        if not self.features.phase_switching:
            raise UnsupportedFeature("phase_switching")
        result = self._phase(phases,wallbox_reading(state))
        if type(result) is not bool:
            raise PluginContractError("Phase switch must return bool")
        return result

    def charge(self, amps: float, state: WallboxReading) -> None:
        from .sanitiser import charging_current, wallbox_reading
        state = wallbox_reading(state)
        amps = charging_current(amps,state)
        if self._charge(amps,state) is not None:
            raise PluginContractError("Wallbox charge must return None")

    #: Vehicle restarts sent by ``_hold`` so far. A plugin that restarts a vehicle raises it
    #: by one before the restart command and never lowers it. Control compares it before and
    #: after each ``hold``: a restarted vehicle may draw its full power again, so its power
    #: counts against the import limit like a new release, also if the restart failed.
    restarts: int = 0

    def hold(self, amps: float, state: WallboxReading) -> None:
        """An unchanged charging release continues; drivers may recover a stalled vehicle,
        counted in ``restarts``."""
        from .sanitiser import charging_current, wallbox_reading
        state = wallbox_reading(state)
        amps = charging_current(amps,state)
        if self._hold(amps,state) is not None:
            raise PluginContractError("Wallbox hold must return None")

    def _hold(self, amps: float, state: WallboxReading) -> None:
        """Optional; the default sends nothing."""
        return None

    @abstractmethod
    def _read(self, states: dict, now: datetime) -> WallboxReading: ...
    @abstractmethod
    def _pause(self, state: WallboxReading) -> None: ...
    @abstractmethod
    def _phase(self, phases: int, state: WallboxReading) -> bool: ...
    @abstractmethod
    def _charge(self, amps: float, state: WallboxReading) -> None: ...

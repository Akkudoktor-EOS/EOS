"""Settings of the grid load index."""

from typing import Literal, Optional

from pydantic import Field, model_validator

from akkudoktoreos.config.configabc import SettingsBaseModel


class MeasuredConnectionSettings(SettingsBaseModel):
    """Measurements of one house at its grid connection."""

    voltage_keys: list[str] = Field(
        default_factory=list,
        max_length=3,
        json_schema_extra={
            "description": (
                "Measurement keys of the voltage at the grid connection [V], one key per phase. "
                "One key is enough, three are better: they tell a tap change of the grid from "
                "the load of a neighbour. Readings every 5 to 60 seconds are needed."
            ),
            "examples": [["grid_voltage_l1", "grid_voltage_l2", "grid_voltage_l3"]],
        },
    )
    voltage_reference: Literal["phase_neutral", "phase_phase"] = Field(
        default="phase_neutral",
        json_schema_extra={
            "description": (
                "What the voltage is measured against: 'phase_neutral' (about 230 V) or "
                "'phase_phase' (about 400 V)."
            ),
            "examples": ["phase_neutral"],
        },
    )
    import_power_keys: list[str] = Field(
        default_factory=list,
        json_schema_extra={
            "description": (
                "Measurement keys of the power drawn from the grid [W]; they are added up. A "
                "meter with one signed value (import positive) belongs here."
            ),
            "examples": [["grid_power"]],
        },
    )
    export_power_keys: list[str] = Field(
        default_factory=list,
        json_schema_extra={
            "description": (
                "Measurement keys of the power fed into the grid [W], as positive values; they "
                "are added up and subtracted. Empty for a meter with one signed value. A signed "
                "meter that counts feeding in as positive belongs here, without an import key."
            ),
            "examples": [[]],
        },
    )

    @model_validator(mode="after")
    def validate_keys(self) -> "MeasuredConnectionSettings":
        """Reject two phases, which no grid connection has, and keys that are used twice."""
        if len(self.voltage_keys) == 2:
            raise ValueError("voltage_keys needs one or three keys.")
        keys = [*self.voltage_keys, *self.import_power_keys, *self.export_power_keys]
        if len(set(keys)) != len(keys):
            raise ValueError("A measurement key is used twice in a grid connection.")
        return self


class LocalTransformerSettings(SettingsBaseModel):
    """What is known about the local transformer and the houses behind it."""

    rated_power_kva: Optional[float] = Field(
        default=None,
        gt=0,
        allow_inf_nan=False,
        json_schema_extra={
            "description": (
                "Rated power of the local transformer [kVA]. It is written on the type plate and "
                "in the grid plan of the network operator. Without it there is no load index."
            ),
            "examples": [None, 400],
        },
    )
    households: int = Field(
        default=0,
        ge=0,
        json_schema_extra={
            "description": "Number of households behind the transformer.",
            "examples": [0, 60],
        },
    )
    pv_kwp: float = Field(
        default=0.0,
        ge=0,
        allow_inf_nan=False,
        json_schema_extra={
            "description": (
                "PV power installed behind the transformer on the low voltage side [kWp], your "
                "own included. Public registers of generators list it."
            ),
            "examples": [0.0, 250.0],
        },
    )
    household_peak_kw: float = Field(
        default=30.0,
        gt=0,
        allow_inf_nan=False,
        json_schema_extra={
            "description": (
                "Highest load of one household alone [kW]. Many houses do not reach it at the "
                "same time; EOS takes that into account. The default covers houses with a heat "
                "pump or a wallbox."
            ),
            "examples": [30.0, 14.5],
        },
    )
    other_load_kw: float = Field(
        default=0.0,
        ge=0,
        allow_inf_nan=False,
        json_schema_extra={
            "description": "Highest load of farms, shops and other consumers behind it [kW].",
            "examples": [0.0, 50.0],
        },
    )
    impedance_voltage_pct: float = Field(
        default=4.0,
        gt=0,
        le=20,
        json_schema_extra={
            "description": (
                "Short-circuit voltage u_k of the transformer [%], see its type plate. Only used "
                "with 'supply_voltage_pct'."
            ),
            "examples": [4.0, 6.0],
        },
    )
    copper_loss_pct: float = Field(
        default=1.2,
        gt=0,
        le=10,
        json_schema_extra={
            "description": (
                "Short-circuit losses in percent of the rated power, at most "
                "'impedance_voltage_pct'. Only used with 'supply_voltage_pct'."
            ),
            "examples": [1.2],
        },
    )
    supply_voltage_pct: Optional[float] = Field(
        default=None,
        ge=80,
        le=120,
        json_schema_extra={
            "description": (
                "Mean voltage in front of the transformer, referred to the low voltage side "
                "without load, in percent of 230 V. Set it only if you know it: it narrows the "
                "range, and a wrong value makes the range wrong."
            ),
            "examples": [None, 102.0],
        },
    )
    supply_tolerance_pct: float = Field(
        default=3.0,
        ge=0,
        le=20,
        json_schema_extra={
            "description": "How far 'supply_voltage_pct' is exceeded or missed at most [%].",
            "examples": [3.0],
        },
    )
    load_power_keys: list[str] = Field(
        default_factory=list,
        json_schema_extra={
            "description": (
                "Measurement keys of the power at the transformer towards the houses [W]; they "
                "are added up. EOS learns from it how the load depends on the time, the sun and "
                "the houses measured. The measurement may end after the learning."
            ),
            "examples": [[], ["transformer_power"]],
        },
    )
    feedback_power_keys: list[str] = Field(
        default_factory=list,
        json_schema_extra={
            "description": (
                "Measurement keys of the power from the houses back through the transformer [W], "
                "as positive values. Empty for a meter with one signed value."
            ),
            "examples": [[]],
        },
    )

    @model_validator(mode="after")
    def validate_values(self) -> "LocalTransformerSettings":
        """Reject keys that are used twice and losses above the short-circuit voltage."""
        keys = [*self.load_power_keys, *self.feedback_power_keys]
        if len(set(keys)) != len(keys):
            raise ValueError("A measurement key is used twice at the transformer.")
        if self.copper_loss_pct > self.impedance_voltage_pct:
            raise ValueError("copper_loss_pct must not be above impedance_voltage_pct.")
        return self


class GridLoadPlanningSettings(SettingsBaseModel):
    """How the planner takes the expected load of the transformer into account."""

    enabled: bool = Field(
        default=False,
        json_schema_extra={
            "description": (
                "Let the planner avoid hours with a high expected load or feedback of the "
                "transformer. It needs a model learned from a measurement at the transformer, "
                "and the plan can become more expensive for you."
            ),
            "examples": [False],
        },
    )
    load_threshold_pct: float = Field(
        default=80.0,
        ge=0,
        lt=100,
        json_schema_extra={
            "description": (
                "Load from which on it counts as high [% of the rated power]: for the verdict on "
                "the page Grid load, and for a surcharge on drawing power in the planning. It "
                "rises up to the full surcharge at 100 %."
            ),
            "examples": [80.0],
        },
    )
    feedback_threshold_pct: float = Field(
        default=50.0,
        ge=0,
        lt=100,
        json_schema_extra={
            "description": (
                "Feedback from which on it counts as high [% of the rated power]: for the verdict "
                "on the page Grid load, and for a surcharge on feeding in in the planning. It "
                "rises up to the full surcharge at 100 %."
            ),
            "examples": [50.0],
        },
    )
    import_surcharge_eur_per_kwh: float = Field(
        default=0.05,
        ge=0,
        allow_inf_nan=False,
        json_schema_extra={
            "description": (
                "Full surcharge on power drawn from the grid [EUR/kWh]. Only the search for the "
                "plan uses it, the reported costs stay those of your tariff."
            ),
            "examples": [0.05],
        },
    )
    export_surcharge_eur_per_kwh: float = Field(
        default=0.05,
        ge=0,
        allow_inf_nan=False,
        json_schema_extra={
            "description": (
                "Full surcharge on power fed into the grid [EUR/kWh]. Only the search for the "
                "plan uses it. It never turns a positive feed-in tariff negative, and it has no "
                "effect with a tariff of 0 or below."
            ),
            "examples": [0.05],
        },
    )


class GridLoadCommonSettings(SettingsBaseModel):
    """Grid load index: diagnosis of grid connections and load of the local transformer."""

    enabled: bool = Field(
        default=False,
        json_schema_extra={"description": "Switch the grid load index on.", "examples": [False]},
    )
    interval_sec: int = Field(
        default=900,
        ge=60,
        json_schema_extra={
            "description": "Time between two evaluations of the measurements [s].",
            "examples": [900],
        },
    )
    history_days: int = Field(
        default=730,
        ge=30,
        le=3660,
        json_schema_extra={
            "description": (
                "Days the quarter-hour values are kept. At least one year is useful: a learned "
                "model only holds for the seasons it has seen."
            ),
            "examples": [730],
        },
    )
    max_gap_seconds: int = Field(
        default=300,
        ge=10,
        le=900,
        json_schema_extra={
            "description": (
                "Longest time a reading holds until the next one [s]. A source that only sends "
                "changes has to repeat its value within this time. A reading of the meter at the "
                "transformer always holds for 900 s."
            ),
            "examples": [300],
        },
    )
    connections: dict[str, MeasuredConnectionSettings] = Field(
        default_factory=dict,
        max_length=32,
        json_schema_extra={
            "description": (
                "Measured grid connections by name: your own, and those of other houses behind "
                "the same transformer whose owners agree."
            ),
            "examples": [
                {
                    "home": {
                        "voltage_keys": ["grid_voltage_l1", "grid_voltage_l2", "grid_voltage_l3"],
                        "import_power_keys": ["grid_power"],
                    }
                }
            ],
        },
    )
    transformer: LocalTransformerSettings = Field(
        default_factory=LocalTransformerSettings,
        json_schema_extra={"description": "The local transformer and the houses behind it."},
    )
    planning: GridLoadPlanningSettings = Field(
        default_factory=GridLoadPlanningSettings,
        json_schema_extra={"description": "Use of the expected load in the planning."},
    )

    @property
    def measurement_quantities(self) -> dict[str, Literal["voltage", "power"]]:
        """What each measurement key measures; a key bound twice keeps its first meaning."""
        quantities: dict[str, Literal["voltage", "power"]] = {}
        for connection in self.connections.values():
            for key in connection.voltage_keys:
                quantities.setdefault(key, "voltage")
            for key in (*connection.import_power_keys, *connection.export_power_keys):
                quantities.setdefault(key, "power")
        for key in (*self.transformer.load_power_keys, *self.transformer.feedback_power_keys):
            quantities.setdefault(key, "power")
        return quantities

    @property
    def measurement_keys(self) -> list[str]:
        """The measurement keys of all connections and the transformer, without duplicates."""
        return list(self.measurement_quantities)

    @model_validator(mode="after")
    def validate_keys(self) -> "GridLoadCommonSettings":
        """Reject a key that is a voltage in one place and a power in another."""
        voltages = {k for c in self.connections.values() for k in c.voltage_keys}
        powers = {
            k
            for c in self.connections.values()
            for k in (*c.import_power_keys, *c.export_power_keys)
        }
        powers |= {*self.transformer.load_power_keys, *self.transformer.feedback_power_keys}
        if both := sorted(voltages & powers):
            raise ValueError(f"Measurement keys used as voltage and as power: {both}")
        return self

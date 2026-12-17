"""Mobile charger on a switched socket: only on or off, at a fixed current.

A charger such as a Juice Booster on a switchable CEE socket (e.g. a Sonoff POWR320D) can only
be switched on or off; it charges with the current set on the device. The plugin reports that
fixed current as the only one possible, so the control switches it on only when the full power
is wanted and available, and off otherwise.

Without a plug sensor a switched-off socket cannot tell whether a vehicle is connected. The
plugin then reports the vehicle as connected; a released socket without power is recognised by
the control's idle detection (vehicle full or not connected).
"""
from dataclasses import replace

from ..sdk import (
    Measurement, PendingStart, PluginField, PluginInfo, PluginParameterError, WallboxDriver, WallboxFeatures,
    WallboxReading, confirmed_state, entity_reading, instant, number, parameters, plugin_operation,
    reading,
)

# A vehicle draws power above this; below it the socket is released but idle.
CHARGING_W = 300
VOLTAGE = 230


class SwitchedSocket(WallboxDriver):
    info = PluginInfo("switched_socket", "Switched socket (on/off, fixed current)", "wallbox")
    configuration = (
        PluginField("switch", "Socket switch", domains=("switch", "input_boolean")),
        PluginField("power", "Charging power", domains=("sensor",)),
        PluginField("current", "Fixed charging current set on the charger (A)", "number", default=16),
        PluginField("phases", "Phases the charger uses", "choice", default="1", choices=("1", "3")),
        PluginField("plugged", "Plug connected (optional)", required=False, default="",
                    domains=("binary_sensor", "input_boolean")),
        # Without a wallbox SoC a vehicle integration can provide it.
        PluginField("soc", "Vehicle SoC (%) (optional)", required=False, default="", domains=("sensor",)),
    )
    _pending_start = None

    @property
    def pending_start(self):
        """The own start; created on first use, like in ``EntityWallbox``."""
        if self._pending_start is None:
            self._pending_start = PendingStart()
        return self._pending_start

    def __init__(self, ha, params):
        values = parameters(self.configuration, params)
        if not 6 <= values["current"] <= 32:
            raise PluginParameterError("The fixed current must be between 6 and 32 A", "current")
        self.ha = ha
        self.amps = float(values["current"])
        self.phase_count = int(values["phases"])
        # The wallbox contract maps enable, status, current and phases; this charger has no
        # entities for current or phases, and the status comes from the optional plug sensor.
        self.ids = {"power": values["power"], "status": values["plugged"] or "", "enable": values["switch"],
                    "current": "", "phases": ""}
        self.features = WallboxFeatures(phase_switching=False, optional_connection=False, fixed_current=True)
        self.soc_entity = values["soc"] or ""
        if self.soc_entity:
            self.measurement_keys = ("car", "car_soc")

    def _read(self, states, now):
        self._source_problems = {}
        self._control_problems = []
        entity_reading(self, states, now, 'power', 'power', 120, ('car',))
        switch = states.get(self.ids["enable"], {}).get("state")
        if switch not in {"on", "off"}:
            self._control_problems.append({'parameter': 'switch', 'reason': 'entity_missing'
                                           if self.ids["enable"] not in states else 'state_unavailable'})
        watts = reading(states, self.ids["power"], now, "power", 120)
        power = states.get(self.ids["power"], {})
        enabled = switch == "on"
        self.pending_start.observe(states.get(self.ids["enable"], {}))
        if switch not in {"on", "off"}:
            status = "unknown"
        elif self.ids["status"]:
            plug = states.get(self.ids["status"], {}).get("state")
            status = ("disconnected" if plug == "off" else "unknown" if plug != "on"
                      else "charging" if enabled and (watts or 0) > CHARGING_W else "connected")
        else:
            # Without a plug sensor only the power shows a vehicle; see the module docstring.
            status = "charging" if enabled and (watts or 0) > CHARGING_W else "connected"
        # The step equals the fixed current: the only possible commands are this current or off.
        state = WallboxReading(watts, status, enabled, self.phase_count, self.amps, self.amps, self.amps,
                               instant(power.get("last_reported") or power.get("last_updated")),
                               max_phases=self.phase_count, nominal_voltage=VOLTAGE)
        if self.soc_entity:
            row = states.get(self.soc_entity, {})
            value = number(row.get("state")) if row.get("attributes", {}).get("unit_of_measurement") == "%" else None
            stamp = instant(row.get("last_reported") or row.get("last_updated"))
            plugged = status in {"connected", "charging"}
            state = replace(state, measurements={"car_soc": Measurement(value if plugged else None, stamp if plugged else None)})
        return state

    @plugin_operation('pause')
    def _pause(self, state):
        self._operation_context = {'stage': 'stop_request', 'parameter': 'switch'}
        entity = self.ids["enable"]
        if self.pending_start.active():
            self._operation_context = {'stage': 'stop_confirmation', 'parameter': 'switch'}
            self.pending_start.stop(self.ha, entity)
            return
        if not state.enabled and state.status not in {"unknown", "unavailable", ""}:
            return
        current = self.ha.state(entity).get("state")
        if current == "off":
            return
        self.ha.set(entity, False)
        self._operation_context = {'stage': 'stop_confirmation', 'parameter': 'switch'}
        confirmed_state(self.ha, entity, lambda row: row.get("state") == "off", timeout=5 if current == "on" else 1)

    @plugin_operation('charge')
    def _charge(self, amps, state):
        # The charger always uses its own current; only the release is switched.
        if state.enabled:
            return
        self._operation_context = {'stage': 'enable_request', 'parameter': 'switch'}
        # Set before the command: a timeout does not prove that it was not carried out.
        self.pending_start.begin()
        self.ha.set(self.ids["enable"], True)
        self._operation_context = {'stage': 'enable_confirmation', 'parameter': 'switch'}
        confirmed_state(self.ha, self.ids["enable"], lambda row: row.get("state") == "on")

    @plugin_operation('phase')
    def _phase(self, phases, state):
        return state.phases == phases


PLUGINS = (SwitchedSocket,)

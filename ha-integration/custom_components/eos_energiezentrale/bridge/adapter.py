"""Synchronous driver interface to HA's event loop, only used in an executor."""
from asyncio import run_coroutine_threadsafe
from datetime import datetime, timezone

from ..energy.sdk.states import ENTITY
from ..energy.sdk.values import number

# Longest wait of a driver for HA's event loop (state reads and blocking service calls).
CALL_TIMEOUT_S = 15


class StateSnapshot(dict):
    """State batch with the time at which the HA loop finished reading it."""
    captured_at = None
    fronius_backup_modes = None


class HomeAssistantAdapter:
    def __init__(self, hass):
        self.hass = hass

    def _wait(self, coroutine):
        pending = run_coroutine_threadsafe(coroutine, self.hass.loop)
        try:
            return pending.result(timeout=CALL_TIMEOUT_S)
        except BaseException:
            # Also on a timeout: the call must not complete later, after control has moved on.
            pending.cancel()
            raise

    @staticmethod
    def _snapshot(state):
        # HA mutates last_reported for identical reports, but State.as_dict()
        # may still contain the time cached by an earlier consumer. Read the
        # public properties directly so idle power remains fresh when reported.
        return {"entity_id": state.entity_id, "state": state.state,
                "attributes": dict(state.attributes),
                "last_changed": state.last_changed.isoformat(),
                "last_updated": state.last_updated.isoformat(),
                "last_reported": state.last_reported.isoformat()}

    async def _states(self, entity=None):
        if entity is not None:
            state = self.hass.states.get(entity)
            return self._snapshot(state) if state else {}
        result=StateSnapshot({state.entity_id:self._snapshot(state) for state in self.hass.states.async_all()})
        # Registry identity survives entity renaming and keeps distinct SolarNet
        # installations apart. Registry access stays on HA's loop, without I/O.
        from homeassistant.helpers import entity_registry as er
        registry = er.async_get(self.hass)
        entries = tuple(getattr(registry, 'entities', {}).values())
        backup = {}
        ambiguous = set()
        for entry in entries:
            if (entry.platform == 'fronius' and entry.domain == 'binary_sensor'
                    and entry.unique_id.endswith('-power_flow-backup_mode')):
                if entry.config_entry_id in backup:
                    ambiguous.add(entry.config_entry_id)
                backup[entry.config_entry_id] = entry.entity_id
        result.fronius_backup_modes = {entry.entity_id:backup[entry.config_entry_id]
            for entry in entries if entry.platform == 'fronius'
            and entry.config_entry_id in backup and entry.config_entry_id not in ambiguous}
        result.captured_at=datetime.now(timezone.utc)
        return result

    def states(self):
        return self._wait(self._states())

    def state(self, entity):
        return self._wait(self._states(entity))

    def set(self, entity, value):
        if not isinstance(entity, str) or not ENTITY.fullmatch(entity):
            raise ValueError("Invalid control entity")
        domain = entity.split(".", 1)[0]
        if domain in {"switch","input_boolean"} and type(value) is bool:
            service, extra = ("turn_on" if value else "turn_off"), {}
        elif domain in {"select","input_select"} and isinstance(value, str):
            service, extra = "select_option", {"option": value}
        elif domain in {"number","input_number"} and type(value) is not bool and number(value) is not None:
            service, extra = "set_value", {"value": value}
        else:
            raise ValueError("Unsupported driver command")
        self._wait(self.hass.services.async_call(domain, service,
                   {"entity_id": entity, **extra}, blocking=True))

    def publish_soc(self, value, measured):
        # The coordinator-backed sensor owns its state and entity registry identity.
        pass

"""
Tests for Adapter and AdapterContainer integration.
"""

from __future__ import annotations

from datetime import datetime
from typing import TypeAlias
from unittest.mock import AsyncMock, patch

import pytest

from akkudoktoreos.adapter.adapter import (
    Adapter,
    AdapterCommonSettings,
)
from akkudoktoreos.adapter.adapterabc import AdapterContainer
from akkudoktoreos.adapter.homeassistant import HomeAssistantAdapter
from akkudoktoreos.adapter.mqtt import MQTTAdapter
from akkudoktoreos.adapter.nodered import NodeREDAdapter
from akkudoktoreos.core.coreabc import get_adapter

# ---------- Typed aliases for fixtures ----------
AdapterFixture: TypeAlias = Adapter
SettingsFixture: TypeAlias = AdapterCommonSettings


# ---------- Fixtures ----------
@pytest.fixture
def adapter() -> AdapterFixture:
    """Fixture returning a fully initialized Adapter instance."""
    return get_adapter()


@pytest.fixture
def settings() -> SettingsFixture:
    """Fixture providing default adapter common settings."""
    return AdapterCommonSettings()


# ---------- Test Class ----------
class TestAdapter:
    def test_is_adapter_container(self, adapter: AdapterFixture) -> None:
        """Adapter should be an AdapterContainer and an Adapter."""
        assert isinstance(adapter, AdapterContainer)
        assert isinstance(adapter, Adapter)

    def test_providers_present(self, adapter: AdapterFixture) -> None:
        """Adapter must contain HA, NodeRED and MQTT providers."""
        assert len(adapter.providers) == 3
        assert any(isinstance(p, HomeAssistantAdapter) for p in adapter.providers)
        assert any(isinstance(p, NodeREDAdapter) for p in adapter.providers)
        assert any(isinstance(p, MQTTAdapter) for p in adapter.providers)

    def test_adapter_order(self, adapter: AdapterFixture) -> None:
        """Provider order should match HomeAssistantAdapter -> NodeREDAdapter -> MQTTAdapter."""
        assert isinstance(adapter.providers[0], HomeAssistantAdapter)
        assert isinstance(adapter.providers[1], NodeREDAdapter)
        assert isinstance(adapter.providers[2], MQTTAdapter)

    @pytest.mark.asyncio
    async def test_a_failing_adapter_does_not_stop_the_others(self, adapter: AdapterFixture) -> None:
        """The Home Assistant adapter leaves entities to MQTT, which runs after Node-RED."""
        with (
            patch.object(HomeAssistantAdapter, "update_data", AsyncMock()) as homeassistant,
            patch.object(
                NodeREDAdapter, "update_data", AsyncMock(side_effect=RuntimeError("refused"))
            ),
            patch.object(MQTTAdapter, "update_data", AsyncMock()) as mqtt,
        ):
            with pytest.raises(RuntimeError, match="Adapter NodeRED fails on update:\nrefused"):
                await adapter.update_data()
        homeassistant.assert_awaited_once()
        mqtt.assert_awaited_once()

    # ----- AdapterCommonSettings -----

    def test_settings_default_provider(self, settings: SettingsFixture) -> None:
        """Default provider should be None."""
        assert settings.provider is None

    def test_settings_accepts_single_provider(self, settings: SettingsFixture) -> None:
        """Settings should accept a single provider literal."""
        settings.provider = ["HomeAssistant"]
        assert settings.provider == ["HomeAssistant"]

    def test_settings_accepts_multiple_providers(self, settings: SettingsFixture) -> None:
        """Settings should accept multiple provider literals."""
        settings.provider = ["HomeAssistant", "NodeRED"]
        assert isinstance(settings.provider, list)
        assert settings.provider == ["HomeAssistant", "NodeRED"]

    def test_provider_sub_settings(self, settings: SettingsFixture) -> None:
        """sub-settings (homeassistant, nodered & mqtt) must be initialized."""
        assert hasattr(settings, "homeassistant")
        assert hasattr(settings, "nodered")
        assert hasattr(settings, "mqtt")
        assert settings.homeassistant is not None
        assert settings.nodered is not None
        assert settings.mqtt is not None


def test_instruction_payload_carries_mode_factor_and_peak_threshold() -> None:
    from akkudoktoreos.adapter.adapterabc import instruction_payload
    from akkudoktoreos.core.emplan import (
        DDBCInstruction,
        FRBCInstruction,
        OMBCInstruction,
    )
    from akkudoktoreos.utils.datetimeutil import to_datetime

    now = to_datetime()
    battery = FRBCInstruction(
        resource_id="battery1", operation_mode_id="PEAK_SHAVING", operation_mode_factor=0.5,
        actuator_id="battery1", execution_time=now, peak_shaving_threshold_w=4000.0,
    )
    appliance = DDBCInstruction(
        resource_id="wash", operation_mode_id="RUN", operation_mode_factor=1.0,
        actuator_id="wash", execution_time=now,
    )
    assert instruction_payload(battery) == (
        "PEAK_SHAVING", {"operation_mode_factor": 0.5, "peak_shaving_threshold_w": 4000.0}
    )
    assert instruction_payload(appliance) == ("RUN", {"operation_mode_factor": 1.0})
    # Adapters only send FRBC and DDBC instructions, as before.
    other = OMBCInstruction(
        resource_id="heat", operation_mode_id="ON", operation_mode_factor=1.0,
        execution_time=now,
    )
    assert instruction_payload(other) is None

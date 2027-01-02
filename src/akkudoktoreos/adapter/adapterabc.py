"""Abstract and base classes for adapters."""

import asyncio
import traceback
from abc import abstractmethod
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from typing import Any, Generic, Optional, TypeVar

from loguru import logger
from pydantic import (
    Field,
    field_validator,
)

from akkudoktoreos.core.coreabc import (
    ConfigMixin,
    MeasurementMixin,
    SingletonMixin,
    StartMixin,
)
from akkudoktoreos.core.emplan import DDBCInstruction, FRBCInstruction
from akkudoktoreos.core.pydantic import PydanticBaseModel
from akkudoktoreos.utils.datetimeutil import (
    DateTime,
)


def instruction_payload(instruction: Any) -> Optional[tuple[str, dict[str, float]]]:
    """Return the operation mode and the control values an adapter sends for an instruction.

    Args:
        instruction: An active instruction of the energy management plan.

    Returns:
        ``(operation_mode_id, values)`` with ``values["operation_mode_factor"]`` and, for a
        battery with a peak shaving threshold, ``values["peak_shaving_threshold_w"]`` and, for a
        battery whose PV charge power is limited, ``values["pv_charge_limit_w"]``.
        None for other instruction types, which the adapters do not send.
    """
    if not isinstance(instruction, (DDBCInstruction, FRBCInstruction)):
        return None
    values = {"operation_mode_factor": instruction.operation_mode_factor}
    if (
        isinstance(instruction, FRBCInstruction)
        and instruction.peak_shaving_threshold_w is not None
    ):
        values["peak_shaving_threshold_w"] = instruction.peak_shaving_threshold_w
    if isinstance(instruction, FRBCInstruction) and instruction.pv_charge_limit_w is not None:
        values["pv_charge_limit_w"] = instruction.pv_charge_limit_w
    return instruction.operation_mode_id, values


class AdapterProvider(SingletonMixin, ConfigMixin, MeasurementMixin, StartMixin, PydanticBaseModel):
    """Abstract base class for adapter providers with singleton thread-safety and configurable data parameters.

    Note:
        Derived classes have to provide their own _update_data method.
    """

    update_datetime: Optional[DateTime] = Field(
        None, json_schema_extra={"description": "Latest update datetime for adapter data"}
    )

    @abstractmethod
    def provider_id(self) -> str:
        """Return the unique identifier for the adapter provider.

        To be implemented by derived classes.
        """
        return "AdapterProvider"

    def enabled(self) -> bool:
        """Return True if the provider is enabled according to configuration.

        Can be overwritten by derived classes.
        """
        if self.config.adapter is None:
            return False
        if isinstance(self.config.adapter.provider, str):
            return self.provider_id() == self.config.adapter.provider
        if isinstance(self.config.adapter.provider, list):
            return self.provider_id() in self.config.adapter.provider
        return False

    @property
    def _adapter_lock(self) -> asyncio.Lock:
        """Per-instance asyncio lock guarding adapter-level bulk operations.

        The lock guards the full adapter state during bulk operations.
        """
        try:
            return object.__getattribute__(self, "_adapter_lock_instance")
        except AttributeError:
            lock = asyncio.Lock()
            object.__setattr__(self, "_adapter_lock_instance", lock)
            return lock

    @abstractmethod
    async def _update_data(self) -> None:
        """Abstract method for custom adapter data update logic, to be implemented by derived classes.

        Data update may be requested at different stages of energy management. The stage can be
        detected by self.ems.stage().

        This method is always called while `_adapter_lock` is held by the caller.
        """
        pass

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        if hasattr(self, "_initialized"):
            return
        super().__init__(*args, **kwargs)

    async def _after_provider_updates(self, callback: Callable[[], Awaitable[None]]) -> None:
        """Run optional I/O after all provider updates, or now for a direct update."""
        deferred = _deferred_updates.get()
        if deferred is None:
            await callback()
        else:
            deferred.append((self, callback))

    async def update_data(
        self,
        force_enable: Optional[bool] = False,
    ) -> None:
        """Calls the custom update function if enabled or forced.

        Args:
            force_enable (bool, optional): If True, forces the update even if the provider is disabled.
        """
        # Check after configuration is updated.
        if not force_enable and not self.enabled():
            return

        # Call the custom update logic
        async with self._adapter_lock:
            logger.debug(f"Update adapter provider: {self.provider_id()}")
            await self._update_data()


_deferred_updates: ContextVar[
    list[tuple[AdapterProvider, Callable[[], Awaitable[None]]]] | None
] = ContextVar("adapter_deferred_updates", default=None)


AdapterProviderT = TypeVar("AdapterProviderT", bound=AdapterProvider)


class AdapterContainer(SingletonMixin, ConfigMixin, PydanticBaseModel, Generic[AdapterProviderT]):
    """A container for managing multiple adapter provider instances.

    This class enables to control multiple adapter providers
    """

    providers: list[AdapterProviderT] = Field(
        default_factory=list, json_schema_extra={"description": "List of adapter providers"}
    )

    @field_validator("providers")
    def check_providers(cls, value: list[AdapterProviderT]) -> list[AdapterProviderT]:
        # Check each item in the list
        for item in value:
            if not isinstance(item, AdapterProvider):
                raise TypeError(
                    f"Each item in the adapter providers list must be an AdapterProvider, got {type(item).__name__}"
                )
        return value

    @property
    def _container_lock(self) -> asyncio.Lock:
        """Coarse-grained lock for bulk operations across providers.

        The lock guards cross-provider consistency during container operations.
        """
        try:
            return object.__getattribute__(self, "_container_lock_instance")
        except AttributeError:
            lock = asyncio.Lock()
            object.__setattr__(self, "_container_lock_instance", lock)
            return lock

    @property
    def enabled_providers(self) -> list[Any]:
        """List of providers that are currently enabled."""
        enab = []
        for provider in self.providers:
            if provider.enabled():
                enab.append(provider)
        return enab

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        if hasattr(self, "_initialized"):
            return
        super().__init__(*args, **kwargs)

    def provider_by_id(self, provider_id: str) -> AdapterProviderT:
        """Retrieves an adapter provider by its unique identifier.

        This method searches through the list of all available providers and
        returns the first provider whose `provider_id` matches the given
        `provider_id`. If no matching provider is found, the method returns `None`.

        Args:
            provider_id (str): The unique identifier of the desired data provider.

        Returns:
            DataProvider: The data provider matching the given `provider_id`.

        Raises:
            ValueError if provider id is unknown.

        Example:
            provider = data.provider_by_id("WeatherImport")
        """
        providers = {provider.provider_id(): provider for provider in self.providers}
        if provider_id not in providers:
            error_msg = f"Unknown provider id: '{provider_id}' of '{providers.keys()}'."
            logger.error(error_msg)
            raise ValueError(error_msg)
        return providers[provider_id]

    async def update_data(
        self,
        force_enable: Optional[bool] = False,
    ) -> None:
        """Calls the custom update function of all adapters if enabled or forced.

        A failing adapter does not stop the others: they are updated first, then the failures
        are raised together. An adapter may rely on a later one, e.g. the Home Assistant adapter
        leaves the entities to the MQTT adapter that this one publishes.

        Args:
            force_enable (bool, optional): If True, forces the update even if the provider is disabled.

        Raises:
            RuntimeError: If one or more adapters fail, after all adapters have been updated.
        """
        if len(self.providers) <= 0:
            return

        # Call the custom update logic
        async with self._container_lock:
            errors: list[str] = []
            deferred: list[tuple[AdapterProvider, Callable[[], Awaitable[None]]]] = []
            token = _deferred_updates.set(deferred)
            try:
                for provider in self.providers:
                    try:
                        await provider.update_data(force_enable=force_enable)
                    except Exception as e:
                        trace = "".join(traceback.TracebackException.from_exception(e).format())
                        errors.append(
                            f"Adapter {provider.provider_id()} fails on update:\n{e}\n{trace}"
                        )
            finally:
                _deferred_updates.reset(token)
            for deferred_provider, callback in deferred:
                async with deferred_provider._adapter_lock:
                    await callback()
        if errors:
            raise RuntimeError("\n".join(errors))

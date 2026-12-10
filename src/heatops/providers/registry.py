from collections.abc import Callable

from heatops.core.config import Settings
from heatops.providers.base import TemperatureProvider

ProviderFactory = Callable[[], TemperatureProvider]


class UnknownTemperatureProviderError(LookupError):
    """Raised when configuration selects an unregistered provider."""

    def __init__(self, provider_name: str) -> None:
        self.provider_name = provider_name
        super().__init__(f"temperature provider '{provider_name}' is not registered")


class TemperatureProviderRegistry:
    """Resolve a provider implementation from the configured provider name."""

    def __init__(self) -> None:
        self._factories: dict[str, ProviderFactory] = {}

    def register(self, provider_name: str, factory: ProviderFactory) -> None:
        """Register one lazy provider factory under a normalized name."""
        normalized_name = self._normalize_name(provider_name)
        if normalized_name in self._factories:
            raise ValueError(f"temperature provider '{normalized_name}' is already registered")
        self._factories[normalized_name] = factory

    def create(self, provider_name: str) -> TemperatureProvider:
        """Create the provider selected by configuration."""
        normalized_name = self._normalize_name(provider_name)
        try:
            provider = self._factories[normalized_name]()
        except KeyError as error:
            raise UnknownTemperatureProviderError(normalized_name) from error
        if not isinstance(provider, TemperatureProvider):
            raise TypeError(f"registered provider '{normalized_name}' violates the contract")
        return provider

    @staticmethod
    def _normalize_name(provider_name: str) -> str:
        normalized_name = provider_name.strip().lower()
        if not normalized_name:
            raise ValueError("provider_name must not be empty")
        return normalized_name


def create_configured_temperature_provider(
    settings: Settings,
    registry: TemperatureProviderRegistry,
) -> TemperatureProvider:
    """Resolve the provider selected through TEMPERATURE_PROVIDER settings."""
    return registry.create(settings.temperature_provider)

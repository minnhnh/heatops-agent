from heatops.core.config import Settings
from heatops.providers.base import TemperatureProvider
from heatops.providers.fortyguard import FortyGuardMcpClient, FortyGuardTemperatureProvider
from heatops.providers.mock import MockProviderScenario, MockTemperatureProvider
from heatops.providers.registry import (
    TemperatureProviderRegistry,
    create_configured_temperature_provider,
)


def build_temperature_provider_registry(settings: Settings) -> TemperatureProviderRegistry:
    """Register provider implementations available in this build."""
    registry = TemperatureProviderRegistry()
    registry.register(
        "mock",
        lambda: MockTemperatureProvider(
            scenario=MockProviderScenario(settings.mock_provider_scenario),
            processing_polls=settings.mock_provider_processing_polls,
        ),
    )
    api_key = settings.fortyguard_api_key
    if api_key is not None:
        registry.register(
            "fortyguard",
            lambda: FortyGuardTemperatureProvider(
                FortyGuardMcpClient(
                    api_key,
                    url=settings.fortyguard_mcp_url,
                )
            ),
        )
    return registry


def create_temperature_provider(settings: Settings) -> TemperatureProvider:
    """Create the implementation selected by TEMPERATURE_PROVIDER."""
    registry = build_temperature_provider_registry(settings)
    return create_configured_temperature_provider(settings, registry)

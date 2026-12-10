import pytest

from heatops.core.config import Settings
from heatops.providers.registry import (
    TemperatureProviderRegistry,
    UnknownTemperatureProviderError,
    create_configured_temperature_provider,
)
from tests.contracts.temperature_provider import ContractStubTemperatureProvider


def test_registry_selects_provider_from_environment_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TEMPERATURE_PROVIDER", "fortyguard")
    monkeypatch.setenv("FORTYGUARD_API_KEY", "test-only-provider-key")
    settings = Settings(_env_file=None)
    registry = TemperatureProviderRegistry()
    registry.register("mock", lambda: ContractStubTemperatureProvider("mock"))
    registry.register("fortyguard", lambda: ContractStubTemperatureProvider("fortyguard"))

    provider = create_configured_temperature_provider(settings, registry)

    assert provider.provider_name == "fortyguard"


def test_registry_normalizes_names_and_rejects_duplicates() -> None:
    registry = TemperatureProviderRegistry()
    registry.register(" Mock ", lambda: ContractStubTemperatureProvider("mock"))

    assert registry.create("MOCK").provider_name == "mock"
    with pytest.raises(ValueError, match="already registered"):
        registry.register("mock", lambda: ContractStubTemperatureProvider("other"))


def test_registry_rejects_unknown_provider() -> None:
    registry = TemperatureProviderRegistry()

    with pytest.raises(UnknownTemperatureProviderError) as error:
        registry.create("missing")

    assert error.value.provider_name == "missing"

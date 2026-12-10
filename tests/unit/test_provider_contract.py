import pytest

from heatops.providers.base import TemperatureProvider
from tests.contracts.temperature_provider import (
    ContractStubTemperatureProvider,
    TemperatureProviderContract,
)


class TestContractStubTemperatureProvider(TemperatureProviderContract):
    """Prove the reusable provider contract detects a conforming implementation."""

    @pytest.fixture
    def provider(self) -> TemperatureProvider:
        return ContractStubTemperatureProvider()

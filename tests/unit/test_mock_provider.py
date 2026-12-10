import asyncio

import pytest

from heatops.core.config import Settings
from heatops.providers.base import TemperatureProvider
from heatops.providers.errors import (
    ProviderAuthenticationError,
    ProviderTemporaryError,
    ProviderTerminalError,
    ProviderValidationError,
)
from heatops.providers.factory import create_temperature_provider
from heatops.providers.mock import MockProviderScenario, MockTemperatureProvider
from heatops.providers.schemas import RouteActivityStatus
from tests.contracts.temperature_provider import (
    TemperatureProviderContract,
    contract_environment_request,
    contract_route_request,
)


class TestMockTemperatureProviderContract(TemperatureProviderContract):
    """Apply the shared provider contract to the real mock implementation."""

    @pytest.fixture
    def provider(self) -> TemperatureProvider:
        return MockTemperatureProvider()


async def test_async_success_processes_before_completion() -> None:
    provider = MockTemperatureProvider(
        scenario=MockProviderScenario.ASYNC_SUCCESS,
        processing_polls=2,
    )
    submission = await provider.create_route(contract_route_request())

    first = await provider.read_route(submission.activity_id)
    second = await provider.read_route(submission.activity_id)
    completed = await provider.read_route(submission.activity_id)

    assert first.status is RouteActivityStatus.PROCESSING
    assert second.status is RouteActivityStatus.PROCESSING
    assert completed.status is RouteActivityStatus.COMPLETED
    assert completed.result is not None
    assert completed.result.distance_meters > 0


async def test_route_submissions_have_unique_instance_local_activity_ids() -> None:
    provider = MockTemperatureProvider()
    request = contract_route_request()

    submissions = await asyncio.gather(
        provider.create_route(request),
        provider.create_route(request),
        provider.create_route(request),
    )

    assert {item.activity_id for item in submissions} == {
        "mock-route-0001",
        "mock-route-0002",
        "mock-route-0003",
    }


async def test_route_reads_do_not_submit_another_activity() -> None:
    provider = MockTemperatureProvider(scenario=MockProviderScenario.ASYNC_SUCCESS)
    request = contract_route_request()
    first_submission = await provider.create_route(request)

    await provider.read_route(first_submission.activity_id)
    await provider.read_route(first_submission.activity_id)
    second_submission = await provider.create_route(request)

    assert first_submission.activity_id == "mock-route-0001"
    assert second_submission.activity_id == "mock-route-0002"


async def test_timeout_once_then_environment_succeeds() -> None:
    provider = MockTemperatureProvider(scenario=MockProviderScenario.TIMEOUT_ONCE_THEN_SUCCESS)
    request = contract_environment_request()

    with pytest.raises(ProviderTemporaryError) as error:
        await provider.get_environment(request)
    result = await provider.get_environment(request)

    assert error.value.retryable is True
    assert error.value.code == "MOCK_TIMEOUT"
    assert result.provider == "mock"


async def test_timeout_once_applies_independently_to_submit_and_read() -> None:
    provider = MockTemperatureProvider(scenario=MockProviderScenario.TIMEOUT_ONCE_THEN_SUCCESS)
    request = contract_route_request()

    with pytest.raises(ProviderTemporaryError):
        await provider.create_route(request)
    submission = await provider.create_route(request)

    with pytest.raises(ProviderTemporaryError):
        await provider.read_route(submission.activity_id)
    processing = await provider.read_route(submission.activity_id)
    completed = await provider.read_route(submission.activity_id)

    assert processing.status is RouteActivityStatus.PROCESSING
    assert completed.status is RouteActivityStatus.COMPLETED


async def test_terminal_failure_supports_direct_and_async_failure_paths() -> None:
    provider = MockTemperatureProvider(scenario=MockProviderScenario.TERMINAL_FAILURE)

    with pytest.raises(ProviderTerminalError) as error:
        await provider.get_environment(contract_environment_request())

    submission = await provider.create_route(contract_route_request())
    failed = await provider.read_route(submission.activity_id)

    assert error.value.retryable is False
    assert failed.status is RouteActivityStatus.FAILED
    assert failed.error_code == "MOCK_ROUTE_FAILURE"
    assert failed.result is None


async def test_invalid_credentials_fail_every_provider_operation() -> None:
    provider = MockTemperatureProvider(scenario=MockProviderScenario.INVALID_CREDENTIALS)

    with pytest.raises(ProviderAuthenticationError):
        await provider.get_environment(contract_environment_request())
    with pytest.raises(ProviderAuthenticationError):
        await provider.create_route(contract_route_request())
    with pytest.raises(ProviderAuthenticationError):
        await provider.read_route("unknown-activity")


async def test_unknown_and_empty_activity_ids_are_validation_errors() -> None:
    provider = MockTemperatureProvider()

    with pytest.raises(ProviderValidationError) as empty_error:
        await provider.read_route("   ")
    with pytest.raises(ProviderValidationError) as missing_error:
        await provider.read_route("missing-activity")

    assert empty_error.value.code == "INVALID_ACTIVITY_ID"
    assert missing_error.value.code == "ACTIVITY_NOT_FOUND"


async def test_timeout_state_is_isolated_between_provider_instances() -> None:
    first = MockTemperatureProvider(scenario=MockProviderScenario.TIMEOUT_ONCE_THEN_SUCCESS)
    second = MockTemperatureProvider(scenario=MockProviderScenario.TIMEOUT_ONCE_THEN_SUCCESS)
    request = contract_environment_request()

    with pytest.raises(ProviderTemporaryError):
        await first.get_environment(request)
    with pytest.raises(ProviderTemporaryError):
        await second.get_environment(request)

    assert (await first.get_environment(request)).provider == "mock"
    assert (await second.get_environment(request)).provider == "mock"


def test_factory_uses_mock_scenario_from_settings() -> None:
    settings = Settings(
        _env_file=None,
        temperature_provider="mock",
        mock_provider_scenario="async_success",
        mock_provider_processing_polls=3,
    )

    provider = create_temperature_provider(settings)

    assert isinstance(provider, MockTemperatureProvider)
    assert provider.scenario is MockProviderScenario.ASYNC_SUCCESS
    assert provider.processing_polls == 3


def test_provider_rejects_invalid_processing_poll_count() -> None:
    with pytest.raises(ValueError, match="at least 1"):
        MockTemperatureProvider(processing_polls=0)

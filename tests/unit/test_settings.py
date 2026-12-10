import pytest
from pydantic import SecretStr, ValidationError

from heatops.core.config import Settings


def test_settings_default_to_mock_provider() -> None:
    settings = Settings(_env_file=None)

    assert settings.temperature_provider == "mock"
    assert settings.mock_provider_scenario == "direct_success"
    assert settings.mock_provider_processing_polls == 1
    assert settings.provider_max_attempts == 3
    assert settings.provider_retry_base_seconds == 0.1
    assert settings.app_env == "development"


def test_fortyguard_provider_requires_api_key() -> None:
    with pytest.raises(ValidationError, match="FORTYGUARD_API_KEY is required"):
        Settings(_env_file=None, temperature_provider="fortyguard")


def test_slack_delivery_requires_webhook_url() -> None:
    with pytest.raises(ValidationError, match="SLACK_WEBHOOK_URL must be"):
        Settings(_env_file=None, notification_mode="slack")


def test_fortyguard_api_key_is_stored_as_secret() -> None:
    settings = Settings(
        _env_file=None,
        temperature_provider="fortyguard",
        fortyguard_api_key="fortyguard-test-key",
    )

    assert isinstance(settings.fortyguard_api_key, SecretStr)
    assert "fortyguard-test-key" not in repr(settings)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("MOCK_PROVIDER_SCENARIO", "unknown"),
        ("MOCK_PROVIDER_PROCESSING_POLLS", "0"),
        ("MOCK_PROVIDER_PROCESSING_POLLS", "101"),
        ("PROVIDER_MAX_ATTEMPTS", "0"),
        ("PROVIDER_MAX_ATTEMPTS", "6"),
        ("PROVIDER_RETRY_BASE_SECONDS", "-1"),
        ("PROVIDER_RETRY_BASE_SECONDS", "11"),
    ],
)
def test_settings_reject_invalid_mock_configuration(
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    value: str,
) -> None:
    monkeypatch.setenv(name, value)

    with pytest.raises(ValidationError):
        Settings(_env_file=None)

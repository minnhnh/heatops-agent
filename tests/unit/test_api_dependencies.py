import pytest

from heatops.api.dependencies import require_internal_token
from heatops.api.errors import ApiError
from heatops.core.config import Settings


async def test_internal_auth_accepts_matching_token() -> None:
    settings = Settings(_env_file=None, internal_api_token="configured-token")

    await require_internal_token(settings, "configured-token")


async def test_internal_auth_rejects_invalid_token_without_echoing_it() -> None:
    settings = Settings(_env_file=None, internal_api_token="configured-token")

    with pytest.raises(ApiError) as error:
        await require_internal_token(settings, "supplied-secret-token")

    assert error.value.status_code == 401
    assert error.value.code == "invalid_internal_token"
    assert "supplied-secret-token" not in error.value.message


async def test_internal_auth_reports_missing_configuration() -> None:
    settings = Settings(_env_file=None)

    with pytest.raises(ApiError) as error:
        await require_internal_token(settings, None)

    assert error.value.status_code == 503
    assert error.value.code == "internal_auth_not_configured"

import pytest

from heatops.providers.errors import (
    ProviderAuthenticationError,
    ProviderError,
    ProviderErrorCategory,
    ProviderRateLimitError,
    ProviderTemporaryError,
    ProviderTerminalError,
    ProviderValidationError,
)


@pytest.mark.parametrize(
    ("error_type", "category", "retryable"),
    [
        (ProviderValidationError, ProviderErrorCategory.VALIDATION, False),
        (ProviderAuthenticationError, ProviderErrorCategory.AUTHENTICATION, False),
        (ProviderRateLimitError, ProviderErrorCategory.RATE_LIMIT, True),
        (ProviderTemporaryError, ProviderErrorCategory.TEMPORARY, True),
        (ProviderTerminalError, ProviderErrorCategory.TERMINAL, False),
    ],
)
def test_provider_error_taxonomy_exposes_retry_policy(
    error_type: type[ProviderError],
    category: ProviderErrorCategory,
    retryable: bool,
) -> None:
    error = error_type("Safe provider failure", code="PROVIDER_FAILURE")

    assert error.category is category
    assert error.retryable is retryable
    assert error.code == "PROVIDER_FAILURE"
    assert str(error) == "Safe provider failure"


def test_rate_limit_error_carries_valid_retry_delay() -> None:
    error = ProviderRateLimitError(
        "Provider rate limit reached",
        code="RATE_LIMITED",
        retry_after_seconds=2.5,
    )

    assert error.retry_after_seconds == 2.5

    with pytest.raises(ValueError, match="must not be negative"):
        ProviderRateLimitError(
            "Provider rate limit reached",
            code="RATE_LIMITED",
            retry_after_seconds=-1,
        )


@pytest.mark.parametrize(
    ("message", "code"),
    [("", "ERROR"), ("message", ""), ("message", "x" * 101), ("x" * 1001, "ERROR")],
)
def test_provider_errors_reject_invalid_safe_details(message: str, code: str) -> None:
    with pytest.raises(ValueError):
        ProviderTerminalError(message, code=code)

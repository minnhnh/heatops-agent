from enum import StrEnum


class ProviderErrorCategory(StrEnum):
    """Stable categories used by retry and failure policy."""

    VALIDATION = "validation"
    AUTHENTICATION = "authentication"
    RATE_LIMIT = "rate_limit"
    TEMPORARY = "temporary"
    TERMINAL = "terminal"


class ProviderError(Exception):
    """Base exception containing only safe, provider-independent details."""

    category: ProviderErrorCategory
    retryable: bool

    def __init__(self, message: str, *, code: str) -> None:
        normalized_code = code.strip()
        normalized_message = message.strip()
        if not normalized_code or len(normalized_code) > 100:
            raise ValueError("provider error code must contain 1-100 characters")
        if not normalized_message or len(normalized_message) > 1000:
            raise ValueError("provider error message must contain 1-1000 characters")
        self.code = normalized_code
        self.message = normalized_message
        super().__init__(normalized_message)


class ProviderValidationError(ProviderError):
    """The provider rejected domain input; retrying is not useful."""

    category = ProviderErrorCategory.VALIDATION
    retryable = False


class ProviderAuthenticationError(ProviderError):
    """Provider credentials are absent or invalid."""

    category = ProviderErrorCategory.AUTHENTICATION
    retryable = False


class ProviderRateLimitError(ProviderError):
    """Provider throttled the request and may allow a bounded retry."""

    category = ProviderErrorCategory.RATE_LIMIT
    retryable = True

    def __init__(
        self,
        message: str,
        *,
        code: str,
        retry_after_seconds: float | None = None,
    ) -> None:
        if retry_after_seconds is not None and retry_after_seconds < 0:
            raise ValueError("retry_after_seconds must not be negative")
        self.retry_after_seconds = retry_after_seconds
        super().__init__(message, code=code)


class ProviderTemporaryError(ProviderError):
    """Timeout, connectivity, or upstream 5xx failure eligible for retry."""

    category = ProviderErrorCategory.TEMPORARY
    retryable = True


class ProviderActivityPendingError(ProviderError):
    """A newly submitted activity is not queryable yet; retry on the next poll."""

    category = ProviderErrorCategory.TEMPORARY
    retryable = False


class ProviderTerminalError(ProviderError):
    """Non-retryable upstream failure not caused by request validation."""

    category = ProviderErrorCategory.TERMINAL
    retryable = False

import json
import logging
import re
import sys
from collections.abc import Mapping
from datetime import UTC, datetime

from pydantic import SecretStr

from heatops.core.context import get_correlation_id

REDACTED = "[REDACTED]"
REDACTED_EMAIL = "[REDACTED_EMAIL]"
REDACTED_WEBHOOK_URL = "[REDACTED_WEBHOOK_URL]"

_EMAIL_PATTERN = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.IGNORECASE)
_WEBHOOK_URL_PATTERN = re.compile(
    r"https?://[^\s\"']*(?:webhook|hooks)[^\s\"']*",
    re.IGNORECASE,
)
_BEARER_PATTERN = re.compile(r"\bBearer\s+[A-Za-z0-9._~+/-]+=*", re.IGNORECASE)
_COMMON_TOKEN_PATTERN = re.compile(r"\b(?:sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,})\b")

_EXACT_SENSITIVE_KEYS = {
    "authorization",
    "proxy_authorization",
    "api_key",
    "apikey",
    "x_api_key",
    "password",
    "passwd",
    "client_secret",
    "access_token",
    "refresh_token",
    "webhook_url",
    "email",
}

_STANDARD_LOG_RECORD_KEYS = frozenset(
    logging.LogRecord(
        name="",
        level=0,
        pathname="",
        lineno=0,
        msg="",
        args=(),
        exc_info=None,
    ).__dict__
) | {"message", "asctime"}


def is_sensitive_key(key: str) -> bool:
    """Return whether a structured field name should always be redacted."""
    normalized = key.strip().lower().replace("-", "_")
    return (
        normalized in _EXACT_SENSITIVE_KEYS
        or normalized.endswith("_password")
        or normalized.endswith("_secret")
        or normalized.endswith("_token")
        or normalized.endswith("_api_key")
    )


def redact_text(value: str) -> str:
    """Redact sensitive values embedded in unstructured text."""
    redacted = _EMAIL_PATTERN.sub(REDACTED_EMAIL, value)
    redacted = _WEBHOOK_URL_PATTERN.sub(REDACTED_WEBHOOK_URL, redacted)
    redacted = _BEARER_PATTERN.sub(f"Bearer {REDACTED}", redacted)
    return _COMMON_TOKEN_PATTERN.sub(REDACTED, redacted)


def redact_data(value: object, *, key: str | None = None) -> object:
    """Recursively redact structured and unstructured sensitive data."""
    if key is not None and is_sensitive_key(key):
        return REDACTED
    if isinstance(value, SecretStr):
        return REDACTED
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, Mapping):
        return {
            str(item_key): redact_data(item_value, key=str(item_key))
            for item_key, item_value in value.items()
        }
    if isinstance(value, list):
        return [redact_data(item) for item in value]
    if isinstance(value, tuple):
        return [redact_data(item) for item in value]
    if isinstance(value, set):
        return sorted((redact_data(item) for item in value), key=str)
    return value


class CorrelationIdFilter(logging.Filter):
    """Attach the current correlation ID to each application log record."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.correlation_id = get_correlation_id()
        return True


class JsonFormatter(logging.Formatter):
    """Format application logs as one redacted JSON object per line."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": redact_text(record.getMessage()),
            "correlation_id": getattr(record, "correlation_id", get_correlation_id()),
        }

        for field_name, field_value in record.__dict__.items():
            if field_name not in _STANDARD_LOG_RECORD_KEYS and field_name != "correlation_id":
                payload[field_name] = redact_data(field_value, key=field_name)

        if record.exc_info:
            payload["exception"] = redact_text(self.formatException(record.exc_info))

        return json.dumps(payload, default=str, separators=(",", ":"), ensure_ascii=False)


def configure_logging(level: str = "INFO") -> None:
    """Configure the HeatOps logger without mutating third-party loggers."""
    handler = logging.StreamHandler(sys.stdout)
    handler.addFilter(CorrelationIdFilter())
    handler.setFormatter(JsonFormatter())

    logger = logging.getLogger("heatops")
    logger.handlers.clear()
    logger.addHandler(handler)
    logger.setLevel(level)
    logger.propagate = False

import json
import logging

from heatops.core.context import bind_correlation_id, reset_correlation_id
from heatops.core.logging import (
    REDACTED,
    REDACTED_EMAIL,
    REDACTED_WEBHOOK_URL,
    CorrelationIdFilter,
    JsonFormatter,
    redact_data,
    redact_text,
)


def test_redact_data_removes_nested_sensitive_fields() -> None:
    value = {
        "authorization": "Bearer super-secret-token",
        "nested": {
            "api-key": "secret-key",
            "safe": "visible",
        },
        "recipients": ["person@example.com"],
    }

    assert redact_data(value) == {
        "authorization": REDACTED,
        "nested": {"api-key": REDACTED, "safe": "visible"},
        "recipients": [REDACTED_EMAIL],
    }


def test_redact_text_removes_email_webhook_and_bearer_token() -> None:
    value = "notify person@example.com at https://example.com/webhook/abc using Bearer abc.def.ghi"

    redacted = redact_text(value)

    assert "person@example.com" not in redacted
    assert "https://example.com/webhook/abc" not in redacted
    assert "abc.def.ghi" not in redacted
    assert REDACTED_EMAIL in redacted
    assert REDACTED_WEBHOOK_URL in redacted


def test_json_formatter_outputs_redacted_structured_log() -> None:
    token = bind_correlation_id("correlation-test")
    try:
        record = logging.LogRecord(
            name="heatops.test",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg="notification prepared for person@example.com",
            args=(),
            exc_info=None,
        )
        record.api_key = "should-not-appear"
        record.webhook_url = "https://example.com/hooks/secret"
        CorrelationIdFilter().filter(record)

        payload = json.loads(JsonFormatter().format(record))
    finally:
        reset_correlation_id(token)

    rendered = json.dumps(payload)
    assert payload["message"] == f"notification prepared for {REDACTED_EMAIL}"
    assert payload["correlation_id"] == "correlation-test"
    assert payload["api_key"] == REDACTED
    assert payload["webhook_url"] == REDACTED
    assert "should-not-appear" not in rendered
    assert "person@example.com" not in rendered


def test_json_formatter_redacts_auth_headers_in_nested_fields() -> None:
    record = logging.LogRecord(
        name="heatops.security",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="request accepted",
        args=(),
        exc_info=None,
    )
    record.headers = {
        "Authorization": "Bearer test-secret-value",
        "X-Internal-Token": "private-internal-token",
        "X-HeatOps-Webhook-Secret": "private-webhook-secret",
    }

    rendered = JsonFormatter().format(record)
    payload = json.loads(rendered)

    assert all(value == REDACTED for value in payload["headers"].values())
    assert "test-secret-value" not in rendered
    assert "private-internal-token" not in rendered
    assert "private-webhook-secret" not in rendered

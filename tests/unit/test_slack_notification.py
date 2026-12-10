from uuid import uuid4

import httpx
import pytest

from heatops.notifications.delivery import NotificationDeliveryError, SlackWebhookTransport

URL = "https://hooks.slack.com/services/example"


@pytest.mark.parametrize(
    ("status", "body", "retryable"),
    [
        (200, "ok", None),
        (429, "rate_limited", True),
        (503, "error", True),
        (403, "invalid_token", False),
    ],
)
async def test_slack_webhook_result(status: int, body: str, retryable: bool | None) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == URL
        assert request.method == "POST"
        assert request.headers["content-type"] == "application/json"
        assert request.content == b'{"text":"Safe message"}'
        return httpx.Response(status, text=body)

    sender = SlackWebhookTransport(URL, transport=httpx.MockTransport(handler))
    if retryable is None:
        await sender.send("Safe message", uuid4())
    else:
        with pytest.raises(NotificationDeliveryError) as captured:
            await sender.send("Safe message", uuid4())
        assert captured.value.retryable is retryable
        assert URL not in str(captured.value)


def test_slack_webhook_url_must_use_slack_https_origin() -> None:
    with pytest.raises(ValueError):
        SlackWebhookTransport("https://example.com/webhook")

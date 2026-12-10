from typing import Protocol
from uuid import UUID

import httpx

from heatops.core.config import Settings
from heatops.core.logging import redact_text
from heatops.db.models import AssessmentJob
from heatops.risk.engine import RiskResult


class NotificationDeliveryError(Exception):
    def __init__(self, *, retryable: bool) -> None:
        self.retryable = retryable
        super().__init__("Notification delivery failed")


class NotificationTransport(Protocol):
    async def send(self, message: str, notification_id: UUID) -> str | None: ...


class MockNotificationTransport:
    async def send(self, message: str, notification_id: UUID) -> str:
        del message
        return f"mock-{notification_id}"


class SlackWebhookTransport:
    """Send plain text through a channel-bound Slack Incoming Webhook."""

    def __init__(self, url: str, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        if not url.startswith("https://hooks.slack.com/"):
            raise ValueError("Slack webhook URL must use https://hooks.slack.com/")
        self._url = url
        self._transport = transport

    async def send(self, message: str, notification_id: UUID) -> None:
        del notification_id
        try:
            async with httpx.AsyncClient(timeout=10, transport=self._transport) as client:
                response = await client.post(self._url, json={"text": message})
        except httpx.RequestError as error:
            raise NotificationDeliveryError(retryable=True) from error
        if response.status_code != 200 or response.text.strip() != "ok":
            raise NotificationDeliveryError(
                retryable=response.status_code in {429} or response.status_code >= 500
            )


def create_notification_transport(settings: Settings) -> NotificationTransport:
    if settings.notification_mode == "mock":
        return MockNotificationTransport()
    webhook = settings.slack_webhook_url
    if webhook is None:
        raise ValueError("SLACK_WEBHOOK_URL is required")
    return SlackWebhookTransport(webhook.get_secret_value())


def build_notification_message(job: AssessmentJob) -> str:
    """Build an allowlisted message from validated risk facts or a safe error code."""
    if job.risk_result is None:
        error_code = redact_text(job.error_code or "assessment_failed")
        return f"HeatOps assessment {job.id} failed. Error code: {error_code}."
    result = RiskResult.model_validate(job.risk_result)
    if job.risk_level is not result.risk_level:
        raise ValueError("stored risk level and result disagree")
    return "\n".join(
        [
            f"HeatOps assessment {job.id}: {result.risk_level.value.upper()} risk",
            "Reasons: " + " ".join(result.reasons),
            "Actions: " + " ".join(result.recommended_actions),
            result.disclaimer,
        ]
    )

"""FortyGuard remote MCP adapter. Upstream payloads never enter application logs."""

import json
import re
from collections.abc import Mapping
from datetime import UTC
from typing import Any, Protocol, cast
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from pydantic import SecretStr, ValidationError
from timezonefinder import timezone_at

from heatops.providers.errors import (
    ProviderActivityPendingError,
    ProviderAuthenticationError,
    ProviderError,
    ProviderRateLimitError,
    ProviderTemporaryError,
    ProviderTerminalError,
    ProviderValidationError,
)
from heatops.providers.schemas import (
    EnvironmentRequest,
    EnvironmentResult,
    RouteActivityStatus,
    RoutePollResult,
    RouteRequest,
    RouteResult,
    RouteSubmissionResult,
)

DEFAULT_MCP_URL = "https://tos-mcp.app.fortyguard.com/mcp"
REQUIRED_TOOLS = frozenset({"env_params", "temperature_routing", "temperature_routing_read"})


class McpToolCaller(Protocol):
    async def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]: ...

    async def list_tools(self) -> set[str]: ...


def _safe_error(message: str) -> ProviderError:
    """Classify an upstream failure without retaining its potentially sensitive text."""
    lowered = message.lower()
    if re.search(r"\b(401|unauthorized|invalid.api.key|expired.token)\b", lowered):
        return ProviderAuthenticationError("FortyGuard authentication failed", code="FG_AUTH")
    if re.search(r"\b(429|rate.limit|too.many.requests)\b", lowered):
        return ProviderRateLimitError("FortyGuard rate limit reached", code="FG_RATE_LIMIT")
    if re.search(r"\b(404|not.found)\b", lowered):
        return ProviderActivityPendingError(
            "FortyGuard activity is not available", code="FG_NOT_FOUND"
        )
    if re.search(r"\b(400|422|invalid.input|validation.error)\b", lowered):
        return ProviderValidationError("FortyGuard rejected the request", code="FG_VALIDATION")
    if re.search(
        r"\b(403|forbidden|insufficient|plan|credits|coverage|unavailable.area)\b", lowered
    ):
        return ProviderTerminalError(
            "FortyGuard capability or coverage unavailable", code="FG_ACCESS"
        )
    if re.search(r"\b(408|500|502|503|504|timeout|timed.out|connect)\b", lowered):
        return ProviderTemporaryError("FortyGuard is temporarily unavailable", code="FG_TEMPORARY")
    return ProviderTerminalError("FortyGuard operation failed", code="FG_UPSTREAM")


def _exception_details(error: BaseException) -> str:
    """Inspect wrapped transport failures; only safe classifications leave this module."""
    if isinstance(error, BaseExceptionGroup):
        return " ".join(_exception_details(child) for child in error.exceptions)
    response = getattr(error, "response", None)
    status_code = getattr(response, "status_code", None)
    if isinstance(status_code, int):
        return f"HTTP {status_code}: {error}"
    return str(error)


class FortyGuardMcpClient:
    """One short-lived MCP session per operation; safe across worker restarts."""

    def __init__(self, api_key: SecretStr, *, url: str = DEFAULT_MCP_URL) -> None:
        if not url.startswith("https://"):
            raise ValueError("FortyGuard MCP URL must use HTTPS")
        self._api_key = api_key
        self._url = url

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        try:
            async with httpx2.AsyncClient(
                headers={"Authorization": f"Bearer {self._api_key.get_secret_value()}"},
                timeout=httpx2.Timeout(30.0, read=120.0),
            ) as http_client:
                transport = streamable_http_client(self._url, http_client=http_client)
                async with Client(transport) as client:
                    response = await client.call_tool(name, arguments)
        except Exception as error:
            raise _safe_error(_exception_details(error)) from None

        if response.is_error:
            raw = " ".join(getattr(item, "text", "") for item in response.content)
            if response.structured_content is not None:
                raw += " " + json.dumps(response.structured_content, default=str)
            raise _safe_error(raw)
        if isinstance(response.structured_content, dict):
            structured = cast(dict[str, Any], response.structured_content)
            if structured.get("ok") is False:
                raise _safe_error(json.dumps(structured, default=str))
            return structured
        for item in response.content:
            raw_text = getattr(item, "text", None)
            if isinstance(raw_text, str):
                try:
                    payload = json.loads(raw_text)
                except json.JSONDecodeError:
                    continue
                if isinstance(payload, dict):
                    return cast(dict[str, Any], payload)
        raise ProviderTerminalError("FortyGuard returned an unsupported payload", code="FG_SHAPE")

    async def list_tools(self) -> set[str]:
        try:
            async with httpx2.AsyncClient(
                headers={"Authorization": f"Bearer {self._api_key.get_secret_value()}"},
                timeout=httpx2.Timeout(30.0, read=120.0),
            ) as http_client:
                transport = streamable_http_client(self._url, http_client=http_client)
                async with Client(transport) as client:
                    response = await client.list_tools()
                    return {tool.name for tool in response.tools}
        except Exception as error:
            raise _safe_error(_exception_details(error)) from None


def _unwrap(payload: Mapping[str, Any]) -> Mapping[str, Any]:
    current = payload
    for _ in range(3):
        child = current.get("data") or current.get("result")
        if not isinstance(child, dict):
            break
        current = child
    return current


def _number(value: Any) -> float:
    if isinstance(value, list) and len(value) == 1:
        value = value[0]
    if isinstance(value, dict):
        value = value.get("value")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ProviderTerminalError("FortyGuard metric is missing", code="FG_SHAPE")
    return float(value)


def _metric(payload: Mapping[str, Any], *names: str) -> float:
    for name in names:
        if name in payload:
            return _number(payload[name])
    raise ProviderTerminalError("FortyGuard metric is missing", code="FG_SHAPE")


class FortyGuardTemperatureProvider:
    """Normalize the documented FortyGuard MCP tools into HeatOps facts."""

    provider_name = "fortyguard"

    def __init__(self, caller: McpToolCaller) -> None:
        self._caller = caller

    async def check_connection(self) -> None:
        """Explicit health probe; startup itself does not spend credits or require network."""
        tools = await self._caller.list_tools()
        if not REQUIRED_TOOLS <= tools:
            raise ProviderTerminalError("FortyGuard MCP tools are unavailable", code="FG_TOOLS")

    async def get_environment(self, request: EnvironmentRequest) -> EnvironmentResult:
        reference = request.reference_temperature_c
        if reference is None:
            raise ProviderValidationError(
                "reference_temperature_c is required for FortyGuard",
                code="FG_REFERENCE_TEMPERATURE_REQUIRED",
            )
        timezone_name = timezone_at(lng=request.location.longitude, lat=request.location.latitude)
        if timezone_name is None:
            raise ProviderValidationError(
                "Could not determine the location time zone", code="FG_TIMEZONE_UNKNOWN"
            )
        try:
            local_hour = request.scheduled_at.astimezone(ZoneInfo(timezone_name)).replace(
                minute=0, second=0, microsecond=0
            )
        except ZoneInfoNotFoundError:
            raise ProviderTerminalError(
                "Local time zone data is unavailable", code="FG_TIMEZONE_DATA"
            ) from None
        payload = _unwrap(
            await self._caller.call_tool(
                "env_params",
                {
                    "latitude": request.location.latitude,
                    "longitude": request.location.longitude,
                    "temperature": reference,
                    "date_time": {
                        "filter_type": 1,
                        "start_date": local_hour.strftime("%Y-%m-%d"),
                        "start_time": local_hour.strftime("%H:%M"),
                    },
                    "analysis": ["apparent_temperature_celsius", "relative_humidity_percent"],
                },
            )
        )
        value = payload.get("value")
        if isinstance(value, dict) and isinstance(value.get("parameters"), dict):
            payload = value["parameters"]
        try:
            return EnvironmentResult(
                provider=self.provider_name,
                location=request.location,
                valid_at=local_hour.astimezone(UTC),
                reference_temperature_c=reference,
                feels_like_temperature_c=_metric(payload, "apparent_temperature_celsius"),
                relative_humidity_percent=_metric(payload, "relative_humidity_percent"),
            )
        except ValidationError:
            raise ProviderTerminalError(
                "FortyGuard environmental data is invalid", code="FG_SHAPE"
            ) from None

    async def create_route(self, request: RouteRequest) -> RouteSubmissionResult:
        try:
            response = await self._caller.call_tool(
                "temperature_routing",
                {
                    "origin": {"lat": request.origin.latitude, "lon": request.origin.longitude},
                    "destination": {
                        "lat": request.destination.latitude,
                        "lon": request.destination.longitude,
                    },
                    "departure_time": request.departure_at.isoformat(),
                },
            )
        except ProviderTemporaryError:
            # The server may have accepted a billable route before the connection failed.
            raise ProviderTerminalError(
                "Route submission outcome is unknown; inspect FortyGuard before resubmitting",
                code="FG_SUBMISSION_UNKNOWN",
            ) from None
        payload = _unwrap(response)
        activity_id = payload.get("activity_id")
        if not isinstance(activity_id, str) or not activity_id.strip():
            raise ProviderTerminalError("FortyGuard route activity ID is missing", code="FG_SHAPE")
        return RouteSubmissionResult(activity_id=activity_id)

    async def read_route(self, activity_id: str) -> RoutePollResult:
        if not activity_id.strip():
            raise ProviderValidationError("Route activity ID is required", code="FG_ACTIVITY_ID")
        raw_payload = await self._caller.call_tool(
            "temperature_routing_read", {"activity_id": activity_id}
        )
        envelope = raw_payload.get("data")
        if not isinstance(envelope, dict):
            envelope = raw_payload.get("result")
        if not isinstance(envelope, dict):
            envelope = raw_payload
        value = envelope.get("value")
        if isinstance(value, dict):
            envelope = value
        status = str(envelope.get("status", "")).lower()
        if status in {"processing", "pending", "queued", "running"}:
            return RoutePollResult(activity_id=activity_id, status=RouteActivityStatus.PROCESSING)
        if status in {"failed", "error"}:
            return RoutePollResult(
                activity_id=activity_id,
                status=RouteActivityStatus.FAILED,
                error_code="FG_ROUTE_FAILED",
                error_message="FortyGuard route analysis failed",
            )
        if status not in {"completed", "succeeded"}:
            raise ProviderTerminalError("FortyGuard route status is unknown", code="FG_SHAPE")
        route_payload = envelope.get("result")
        if not isinstance(route_payload, dict):
            route_payload = envelope
        route = route_payload.get("selected_route")
        if not isinstance(route, dict):
            routes = route_payload.get("routes")
            if isinstance(routes, list):
                selected = [
                    item
                    for item in routes
                    if isinstance(item, dict)
                    and isinstance(item.get("properties"), dict)
                    and item["properties"].get("selected") is True
                ]
                if len(selected) == 1:
                    route = selected[0]
                elif not selected and len(routes) == 1 and isinstance(routes[0], dict):
                    route = routes[0]
        if not isinstance(route, dict):
            raise ProviderTerminalError("FortyGuard selected route is missing", code="FG_SHAPE")
        properties = route.get("properties")
        if not isinstance(properties, dict):
            properties = route
        thermal = properties.get("thermal")
        if not isinstance(thermal, dict):
            thermal = properties
        try:
            distance_meters = (
                _metric(properties, "distance_meters")
                if "distance_meters" in properties
                else _metric(properties, "distance_km") * 1000
            )
            duration_seconds = (
                _metric(properties, "duration_seconds")
                if "duration_seconds" in properties
                else _metric(properties, "duration_min") * 60
            )
            result = RouteResult(
                provider=self.provider_name,
                distance_meters=distance_meters,
                duration_seconds=round(duration_seconds),
                average_temperature_c=_metric(
                    thermal, "average_temperature_c", "average_temperature_celsius", "mean_c"
                ),
                maximum_temperature_c=_metric(
                    thermal, "maximum_temperature_c", "maximum_temperature_celsius", "peak_c"
                ),
            )
        except ValidationError:
            raise ProviderTerminalError(
                "FortyGuard route data is invalid", code="FG_SHAPE"
            ) from None
        return RoutePollResult(
            activity_id=activity_id,
            status=RouteActivityStatus.COMPLETED,
            result=result,
        )

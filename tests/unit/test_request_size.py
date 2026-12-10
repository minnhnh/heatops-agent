from collections.abc import AsyncIterator

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from heatops.api.body_limit import MAX_REQUEST_BODY_BYTES


async def test_declared_oversized_body_is_rejected_with_correlation_id(app: FastAPI) -> None:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/api/v1/assessments",
            content=b"x" * (MAX_REQUEST_BODY_BYTES + 1),
            headers={"X-Correlation-ID": "large-body-test"},
        )

    assert response.status_code == 413
    assert response.headers["X-Correlation-ID"] == "large-body-test"
    assert response.json()["error"]["code"] == "request_too_large"
    assert response.json()["correlation_id"] == "large-body-test"


async def test_streamed_oversized_body_is_rejected_without_content_length(app: FastAPI) -> None:
    async def chunks() -> AsyncIterator[bytes]:
        yield b"x" * MAX_REQUEST_BODY_BYTES
        yield b"y"

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/api/v1/assessments",
            content=chunks(),
            headers={"Content-Type": "application/json"},
        )

    assert response.status_code == 413
    assert response.json()["error"]["code"] == "request_too_large"

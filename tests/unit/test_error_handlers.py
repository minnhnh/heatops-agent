from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from heatops.schemas.assessments import AssessmentRequest


async def test_request_validation_error_uses_standard_envelope(app: FastAPI) -> None:
    @app.post("/_test/assessment")
    async def validate_assessment(payload: AssessmentRequest) -> AssessmentRequest:
        return payload

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/_test/assessment",
            json={
                "location": {"latitude": 95, "longitude": 106.7},
                "scheduled_at": "2027-01-15T14:00:00Z",
                "activity_type": "outdoor_maintenance",
                "duration_minutes": 120,
            },
            headers={"X-Correlation-ID": "validation-test"},
        )

    body = response.json()
    assert response.status_code == 422
    assert response.headers["X-Correlation-ID"] == "validation-test"
    assert body["correlation_id"] == "validation-test"
    assert body["error"]["code"] == "validation_error"
    assert body["error"]["field_errors"][0]["location"] == ["body", "location", "latitude"]


async def test_validation_error_redacts_sensitive_input(app: FastAPI) -> None:
    @app.post("/_test/assessment-sensitive")
    async def validate_assessment(payload: AssessmentRequest) -> AssessmentRequest:
        return payload

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/_test/assessment-sensitive",
            json={
                "location": {"latitude": 33.4, "longitude": -112.0},
                "scheduled_at": "2027-01-15T14:00:00Z",
                "activity_type": "outdoor_maintenance",
                "duration_minutes": 120,
                "api_key": "must-not-be-returned",
            },
        )

    rendered = response.text
    assert response.status_code == 422
    assert "must-not-be-returned" not in rendered

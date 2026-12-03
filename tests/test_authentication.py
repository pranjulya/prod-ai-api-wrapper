import json
import uuid

import pytest
import redis
from conftest import FakeRedis
from fastapi.testclient import TestClient

from app.config import ConfigError
from app.main import create_app

pytestmark = pytest.mark.filterwarnings("ignore:Using `httpx` with `starlette.testclient` is deprecated")


def event(records, name):
    return [record for record in records if record["event"] == name]


PROTECTED = "/v1/responses/job_00000000-0000-4000-8000-000000000000"


def test_missing_bearer_key_returns_correlated_error():
    with TestClient(create_app()) as client:
        response = client.get(PROTECTED)

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "authentication_failed"
    assert response.headers["X-Correlation-ID"] == response.json()["error"]["correlation_id"]


@pytest.mark.parametrize("authorization", ["Basic test-wrapper-key", "Bearer wrong-key"])
def test_invalid_bearer_key_is_rejected(authorization):
    with TestClient(create_app()) as client:
        response = client.get(PROTECTED, headers={"Authorization": authorization})

    assert response.status_code == 401


def test_non_ascii_bearer_key_is_rejected():
    with TestClient(create_app(), raise_server_exceptions=False) as client:
        response = client.get(PROTECTED, headers={"Authorization": b"Bearer caf\xc3\xa9"})

    assert response.status_code == 401


def test_health_live_and_ready_do_not_require_bearer_key():
    with TestClient(create_app()) as client:
        live = client.get("/health/live")
        ready = client.get("/health/ready")

    assert live.status_code == 200
    assert live.json() == {"status": "live"}
    assert ready.status_code == 200
    assert ready.json() == {"status": "ready"}


def test_valid_client_correlation_id_is_returned():
    headers = {
        "Authorization": "Bearer test-wrapper-key",
        "X-Correlation-ID": "client.request-1",
    }
    with TestClient(create_app()) as client:
        response = client.get("/health/live", headers=headers)

    assert response.status_code == 200
    assert response.headers["X-Correlation-ID"] == "client.request-1"


def test_missing_correlation_id_is_a_uuid4():
    with TestClient(create_app()) as client:
        response = client.get("/health/live", headers={"Authorization": "Bearer test-wrapper-key"})

    assert response.status_code == 200
    assert uuid.UUID(response.headers["X-Correlation-ID"]).version == 4


def test_malformed_correlation_id_returns_generated_correlated_error():
    with TestClient(create_app()) as client:
        response = client.get("/health/live", headers={"X-Correlation-ID": "bad id"})

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_correlation_id"
    assert response.headers["X-Correlation-ID"] == response.json()["error"]["correlation_id"]
    assert uuid.UUID(response.headers["X-Correlation-ID"]).version == 4


def test_downstream_exception_returns_correlated_error():
    app = create_app()

    @app.get("/__review_boom")
    async def review_boom():
        raise RuntimeError("boom")

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/__review_boom", headers={"Authorization": "Bearer test-wrapper-key"})

    assert response.status_code == 500
    assert response.headers["X-Correlation-ID"] == response.json()["error"]["correlation_id"]


def test_framework_errors_are_correlated_standard_errors():
    app = create_app()

    @app.get("/__review_validation/{value}")
    async def review_validation(value: int):
        return {"value": value}

    with TestClient(app) as client:
        responses = [
            client.get("/health/missing", headers={"Authorization": "Bearer test-wrapper-key"}),
            client.post("/health/live", headers={"Authorization": "Bearer test-wrapper-key"}),
            client.get("/__review_validation/nope", headers={"Authorization": "Bearer test-wrapper-key"}),
            client.post("/webhooks/openai"),
        ]

    assert [response.status_code for response in responses] == [404, 405, 422, 401]
    assert responses[1].headers["Allow"] == "GET"
    for response in responses:
        body = response.json()
        assert set(body) == {"error"}
        assert response.headers["X-Correlation-ID"] == body["error"]["correlation_id"]


@pytest.mark.parametrize("path", ["/webhooks/openai", "/webhooks/openai/"])
def test_webhook_path_is_exempt_from_wrapper_authentication(path):
    with TestClient(create_app()) as client:
        response = client.post(path)

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_webhook_signature"
    assert response.headers["X-Correlation-ID"]


def test_request_completion_event_excludes_credentials(captured_events):
    headers = {
        "Authorization": "Bearer test-wrapper-key",
        "X-Correlation-ID": "client.request-1",
    }
    with TestClient(create_app()) as client:
        response = client.get("/health/live", headers=headers)

    completed = event(captured_events, "request_completed")[-1]
    assert response.status_code == 200
    assert completed["correlation_id"] == "client.request-1"
    assert completed["status_code"] == 200
    assert "test-wrapper-key" not in json.dumps(captured_events)


def test_downstream_exception_event_excludes_exception_details(captured_events):
    app = create_app()

    @app.get("/__review_secret_boom")
    async def review_secret_boom():
        raise RuntimeError("Bearer test-wrapper-key")

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/__review_secret_boom", headers={"Authorization": "Bearer test-wrapper-key"})

    failed = event(captured_events, "request_failed")[-1]
    assert response.status_code == 500
    assert failed["status_code"] == 500
    assert failed["error_category"] == "internal"
    assert "test-wrapper-key" not in json.dumps(captured_events)


def test_authentication_failure_is_structured_and_redacted(captured_events):
    with TestClient(create_app()) as client:
        response = client.get(
            PROTECTED,
            headers={"Authorization": "Bearer secret-auth-value"},
        )

    rejected = event(captured_events, "authentication_failed")[-1]
    assert response.status_code == 401
    assert rejected["status_code"] == 401
    assert rejected["error_category"] == "authentication"
    assert "secret-auth-value" not in json.dumps(captured_events)


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
def test_api_docs_do_not_require_bearer_key(path):
    with TestClient(create_app()) as client:
        response = client.get(path)

    assert response.status_code == 200


def test_api_docs_stay_available_when_redis_is_down(monkeypatch):
    monkeypatch.setattr("app.main.create_redis", lambda url: FakeRedis(redis.exceptions.ConnectionError("offline")))

    with TestClient(create_app()) as client:
        docs = client.get("/docs")
        protected = client.get(PROTECTED, headers={"Authorization": "Bearer test-wrapper-key"})

    assert docs.status_code == 200
    assert protected.status_code == 503
    assert protected.json()["error"]["code"] == "redis_unavailable"


def test_paths_that_only_resemble_docs_still_require_bearer_key():
    with TestClient(create_app()) as client:
        response = client.get("/docs-private")

    assert response.status_code == 401


def test_non_ascii_wrapper_key_fails_at_startup_not_per_request(monkeypatch):
    monkeypatch.setenv("WRAPPER_API_KEY", "clé-secrète")

    with pytest.raises(ConfigError, match="WRAPPER_API_KEY"):
        with TestClient(create_app()):
            pass

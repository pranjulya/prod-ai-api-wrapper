from functools import partial

import httpx
import pytest
from conftest import FakeRedis
from fastapi.testclient import TestClient
from openai import APIConnectionError, APIStatusError, AuthenticationError
from redis.exceptions import ConnectionError as RedisConnectionError

from app.main import create_app
from app.services.retry import retry_async


def _request() -> httpx.Request:
    return httpx.Request("POST", "https://api.openai.com/v1/responses")


def _status_error(kind, status_code):
    response = httpx.Response(status_code, request=_request())
    return kind(message="provider secret: prompt", response=response, body=None)


class RedisFailsOnCleanup(FakeRedis):
    async def delete(self, key):
        raise RedisConnectionError("redis went away")


class AlwaysFails:
    def __init__(self, error):
        self.error = error

    async def create(self, **kwargs):
        raise self.error


class FakeOpenAI:
    def __init__(self, error):
        self.responses = AlwaysFails(error)

    async def close(self):
        pass


async def _no_wait(seconds):
    pass


@pytest.mark.parametrize(
    "error",
    [
        APIConnectionError(request=_request()),
        _status_error(APIStatusError, 503),
        _status_error(AuthenticationError, 401),
    ],
    ids=["connection", "5xx", "auth"],
)
def test_redis_failure_while_releasing_claim_keeps_provider_error(monkeypatch, error):
    monkeypatch.setattr("app.main.create_openai_client", lambda settings: FakeOpenAI(error))
    monkeypatch.setattr("app.main.create_redis", lambda url: RedisFailsOnCleanup())
    monkeypatch.setattr("app.api.responses.retry_async", partial(retry_async, sleep=_no_wait))

    with TestClient(create_app(), raise_server_exceptions=False) as client:
        result = client.post(
            "/v1/responses",
            headers={
                "Authorization": "Bearer test-wrapper-key",
                "Idempotency-Key": "cleanup-key",
                "X-Correlation-ID": "cleanup-test",
            },
            json={"input": "Hi"},
        )

    assert result.status_code == 503
    assert result.json()["error"] == {
        "code": "upstream_unavailable",
        "message": "Request failed.",
        "correlation_id": "cleanup-test",
    }

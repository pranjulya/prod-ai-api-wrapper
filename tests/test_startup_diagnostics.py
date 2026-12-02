import json
import logging
import sys

import pytest
from fastapi.testclient import TestClient

from app.config import ConfigError
from app.logging import JsonFormatter
from app.main import create_app

pytestmark = pytest.mark.filterwarnings("ignore:Using `httpx` with `starlette.testclient` is deprecated")


def uvicorn_record(message, args=(), exc_info=None, level=logging.INFO):
    return logging.LogRecord("uvicorn.error", level, __file__, 1, message, args, exc_info)


def decode(record):
    return json.loads(JsonFormatter().format(record))


@pytest.mark.parametrize(
    ("message", "args", "expected"),
    [
        (
            "Uvicorn running on %s://%s:%d (Press CTRL+C to quit)",
            ("http", "127.0.0.1", 8000),
            "Uvicorn running on http://127.0.0.1:8000 (Press CTRL+C to quit)",
        ),
        (
            "Uvicorn running on %s://[%s]:%d (Press CTRL+C to quit)",
            ("http", "::1", 8000),
            "Uvicorn running on http://[::1]:8000 (Press CTRL+C to quit)",
        ),
        ("Started server process [%d]", (4242,), "Started server process [4242]"),
        ("Waiting for application startup.", (), "Waiting for application startup."),
        ("Application startup failed. Exiting.", (), "Application startup failed. Exiting."),
        ("Loading environment from '%s'", (".env",), "Loading environment from '.env'"),
    ],
)
def test_known_uvicorn_lifecycle_messages_are_rendered(message, args, expected):
    payload = decode(uvicorn_record(message, args))

    assert payload["event"] == "uvicorn_server"
    assert payload["message"] == expected


@pytest.mark.parametrize(
    ("message", "args"),
    [
        ("Started server process [%d]", ("pid-secret",)),
        ("Started server process [%d]", (True,)),
        ("Uvicorn running on %s://%s:%d (Press CTRL+C to quit)", ("http", "host secret", 8000)),
        ("Uvicorn running on %s://%s:%d (Press CTRL+C to quit)", ("ftp-secret", "localhost", 8000)),
        ("Loading environment from '%s'", ("token=secret value",)),
        ("Waiting for application startup.", ("extra-secret",)),
    ],
)
def test_known_templates_with_unexpected_arguments_stay_redacted(message, args):
    payload = decode(uvicorn_record(message, args))

    assert payload["message"] == "Uvicorn server record."
    assert "secret" not in json.dumps(payload)


def test_socket_bind_error_shows_errno_and_reason_only():
    error = OSError(98, "Address already in use", "/path/with-secret")

    payload = decode(uvicorn_record(error, level=logging.ERROR))

    assert payload["message"] == "Could not start server socket: [Errno 98] Address already in use"
    assert "secret" not in json.dumps(payload)


def test_uvicorn_exception_keeps_frames_but_redacts_exception_message():
    try:
        raise RuntimeError("exception-secret")
    except RuntimeError:
        exc_info = sys.exc_info()

    payload = decode(uvicorn_record("Exception in 'lifespan' protocol\n", exc_info=exc_info, level=logging.ERROR))

    assert payload["message"] == "Uvicorn server record."
    assert payload["error_type"] == "RuntimeError"
    assert payload["traceback"].startswith("Traceback (most recent call last):")
    assert "test_uvicorn_exception_keeps_frames_but_redacts_exception_message" in payload["traceback"]
    assert "exception-secret" not in json.dumps(payload)


def startup_failures(captured_events):
    return [record for record in captured_events if record["event"] == "startup_failed"]


def test_missing_required_setting_logs_clear_config_error(monkeypatch, captured_events):
    monkeypatch.delenv("OPENAI_API_KEY")

    with pytest.raises(ConfigError):
        with TestClient(create_app()):
            pass

    [failure] = startup_failures(captured_events)
    assert failure["level"] == "critical"
    assert failure["error_category"] == "configuration"
    assert failure["error_type"] == "ConfigError"
    assert failure["config_error"].startswith("OPENAI_API_KEY is required. Copy .env.example to .env")


def test_placeholder_secret_logs_clear_config_error(monkeypatch, captured_events):
    monkeypatch.setenv("WRAPPER_API_KEY", "replace-with-wrapper-api-key")

    with pytest.raises(ConfigError):
        with TestClient(create_app()):
            pass

    [failure] = startup_failures(captured_events)
    assert "WRAPPER_API_KEY still has its .env.example placeholder value" in failure["config_error"]
    assert "test-openai-key" not in json.dumps(captured_events)


def test_unexpected_startup_error_logs_type_and_frames_without_message(monkeypatch, captured_events):
    def broken_redis(url):
        raise RuntimeError("startup-secret")

    monkeypatch.setattr("app.main.create_redis", broken_redis)

    with pytest.raises(RuntimeError):
        with TestClient(create_app()):
            pass

    [failure] = startup_failures(captured_events)
    assert failure["error_category"] == "startup"
    assert failure["error_type"] == "RuntimeError"
    assert "broken_redis" in failure["traceback"]
    assert "config_error" not in failure
    assert "startup-secret" not in json.dumps(captured_events)

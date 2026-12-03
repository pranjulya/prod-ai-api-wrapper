import importlib.util
import json
from pathlib import Path

import httpx
import pytest

SCRIPT = Path(__file__).parents[1] / "scripts" / "smoke_test.py"
ENV_EXAMPLE = Path(__file__).parents[1] / ".env.example"
README = Path(__file__).parents[1] / "README.md"


@pytest.fixture
def smoke(monkeypatch):
    spec = importlib.util.spec_from_file_location("smoke_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.delenv("WRAPPER_API_KEY", raising=False)
    monkeypatch.delenv("WRAPPER_BASE_URL", raising=False)
    monkeypatch.setattr("sys.argv", ["smoke_test.py"])
    return module


def wrapper(sync_status=200, output_text="OK", key="local-dev-wrapper-key"):
    stored = {}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path in {"/health/live", "/health/ready"}:
            return httpx.Response(200, json={"status": "ok"})
        if request.headers.get("Authorization") != f"Bearer {key}":
            return httpx.Response(401, json={"error": {"code": "authentication_failed"}})
        if request.method == "POST" and "Idempotency-Key" not in request.headers:
            return httpx.Response(422, json={"error": {"code": "validation_error"}})
        headers = {"X-Correlation-ID": request.headers.get("X-Correlation-ID", "generated")}
        if path == "/v1/responses":
            if sync_status != 200:
                return httpx.Response(sync_status, json={"error": {"code": "upstream_unavailable"}}, headers=headers)
            body = json.loads(request.content)
            previous = stored.get(request.headers["Idempotency-Key"])
            if previous is not None and previous != body:
                return httpx.Response(409, json={"error": {"code": "idempotency_key_reused"}}, headers=headers)
            stored[request.headers["Idempotency-Key"]] = body
            return httpx.Response(
                200, json={"id": "wrp_resp_1", "model": "gpt-5-mini", "output_text": output_text}, headers=headers
            )
        if path == "/v1/responses/background":
            return httpx.Response(202, json={"id": "job_1", "status": "in_progress"})
        if path == "/v1/responses/job_1":
            return httpx.Response(202, json={"id": "job_1", "status": "in_progress"})
        return httpx.Response(404)

    return handler


def install(monkeypatch, smoke, handler):
    real_client = httpx.Client
    monkeypatch.setattr(
        smoke.httpx,
        "Client",
        lambda base_url, timeout: real_client(
            base_url=base_url, timeout=timeout, transport=httpx.MockTransport(handler)
        ),
    )


def test_all_checks_pass_against_a_healthy_wrapper(monkeypatch, smoke, capsys):
    install(monkeypatch, smoke, wrapper())

    assert smoke.main() == 0
    assert "[FAIL]" not in capsys.readouterr().out


def test_missing_output_text_does_not_crash(monkeypatch, smoke, capsys):
    install(monkeypatch, smoke, wrapper(output_text=None))

    assert smoke.main() == 0
    assert "Synchronous API Execution" not in capsys.readouterr().out


def test_failed_synchronous_call_fails_the_run(monkeypatch, smoke, capsys):
    install(monkeypatch, smoke, wrapper(sync_status=503))

    assert smoke.main() == 1
    out = capsys.readouterr().out
    assert "Synchronous Response (/v1/responses)" in out
    assert "HTTP 503 (upstream_unavailable)" in out
    assert "placeholder" not in out


def test_wrong_wrapper_key_fails_with_a_hint(monkeypatch, smoke, capsys):
    install(monkeypatch, smoke, wrapper(key="some-other-key"))

    assert smoke.main() == 1
    assert "pass --key or set WRAPPER_API_KEY" in capsys.readouterr().out


def test_default_key_matches_env_example_and_readme(smoke):
    example = dict(
        line.split("=", 1) for line in ENV_EXAMPLE.read_text().splitlines() if line and not line.startswith("#")
    )
    readme = README.read_text()

    assert smoke.DEFAULT_WRAPPER_API_KEY == example["WRAPPER_API_KEY"]
    assert f"Bearer {example['WRAPPER_API_KEY']}" in readme
    assert "test-wrapper-key" not in readme

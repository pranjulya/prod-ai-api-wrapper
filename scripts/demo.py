#!/usr/bin/env python3
"""Free demo: the real wrapper and real Redis, with a fake OpenAI server on localhost.

No API key and no cost. The script starts a small HTTP server that imitates the OpenAI
Responses API and counts the calls it receives. It points the wrapper at that server with
OPENAI_BASE_URL, sends requests as a client would, and compares the two counts.

Usage:
    docker run -d --name redis -p 127.0.0.1:6379:6379 redis:7-alpine
    make demo

DEMO_REDIS_URL selects the Redis (default redis://localhost:6379/15). Only this demo's
own rate-limit counters are deleted from it.
"""

import json
import os
import socket
import subprocess
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import redis

ROOT = Path(__file__).resolve().parents[1]
KEY = "demo-wrapper-key"
RATE_LIMIT = 8


class FakeOpenAI(ThreadingHTTPServer):
    """Answers POST /v1/responses with a fixed completion and counts the calls."""

    def __init__(self):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.calls = 0
        self.failures_left = 0
        self.lock = threading.Lock()

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.server_port}/v1"


class _Handler(BaseHTTPRequestHandler):
    server: FakeOpenAI

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        with self.server.lock:
            self.server.calls += 1
            number = self.server.calls
            failing = self.server.failures_left > 0
            self.server.failures_left -= failing
        if failing:
            self._send(503, {"error": {"message": "simulated outage", "type": "server_error"}})
            return
        text = {"type": "output_text", "text": f"Fake answer from provider call {number}.", "annotations": []}
        self._send(
            200,
            {
                "id": f"resp_fake_{number}",
                "object": "response",
                "created_at": int(time.time()),
                "status": "completed",
                "model": request["model"],
                "output": [
                    {"id": "msg_1", "type": "message", "role": "assistant", "status": "completed", "content": [text]}
                ],
                "parallel_tool_calls": True,
                "tool_choice": "auto",
                "tools": [],
                "usage": {
                    "input_tokens": 9,
                    "output_tokens": 6,
                    "total_tokens": 15,
                    "input_tokens_details": {"cached_tokens": 0},
                    "output_tokens_details": {"reasoning_tokens": 0},
                },
            },
        )

    def _send(self, status: int, body: dict):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _wait_until_ready(client: httpx.Client, process: subprocess.Popen) -> bool:
    for _ in range(100):
        if process.poll() is not None:
            return False
        try:
            if client.get("/health/ready").status_code == 200:
                return True
        except httpx.TransportError:
            pass
        time.sleep(0.1)
    return False


def run_scenarios(client: httpx.Client, provider: FakeOpenAI) -> bool:
    ok = True
    run_id = uuid.uuid4().hex[:8]

    def send(key: str, text: str, token: str = KEY) -> httpx.Response:
        headers = {"Authorization": f"Bearer {token}", "Idempotency-Key": f"demo-{run_id}-{key}"}
        return client.post("/v1/responses", headers=headers, json={"input": text})

    def show(title: str, passed: bool, detail: str):
        nonlocal ok
        ok = ok and passed
        print(f"[{'PASS' if passed else 'FAIL'}] {title}\n       {detail}")

    first = send("a", "Say OK.")
    second = send("a", "Say OK.")
    same = first.status_code == second.status_code == 200 and first.json()["id"] == second.json()["id"]
    show(
        "A client retry is not billed twice",
        same and provider.calls == 1,
        f"2 identical requests -> HTTP {first.status_code}, {second.status_code}. Provider calls: {provider.calls}",
    )

    conflict = send("a", "Something else.")
    show(
        "A reused key with a different body is refused",
        conflict.status_code == 409 and provider.calls == 1,
        f"HTTP {conflict.status_code} {conflict.json()['error']['code']}. Provider calls: {provider.calls}",
    )

    denied = send("b", "Say OK.", token="wrong-key")
    show(
        "A wrong client key never reaches the provider",
        denied.status_code == 401 and provider.calls == 1,
        f"HTTP {denied.status_code} {denied.json()['error']['code']}. Provider calls: {provider.calls}",
    )

    before = provider.calls
    provider.failures_left = 1
    recovered = send("c", "Say OK.")
    show(
        "A short provider outage is retried",
        recovered.status_code == 200 and provider.calls - before == 2,
        f"Provider returned 503 once -> client still got HTTP {recovered.status_code} "
        f"after {provider.calls - before} provider calls",
    )

    before = provider.calls
    statuses = [send(f"flood-{i}", "Say OK.").status_code for i in range(RATE_LIMIT)]
    show(
        "The rate limit stops a flood",
        429 in statuses and provider.calls - before == statuses.count(200),
        f"{len(statuses)} more requests -> {statuses.count(200)} accepted, {statuses.count(429)} got HTTP 429",
    )
    return ok


def main() -> int:
    redis_url = os.getenv("DEMO_REDIS_URL", "redis://localhost:6379/15")
    store = redis.Redis.from_url(redis_url)
    try:
        for key in store.scan_iter("wrapper:rate-limit:*"):
            store.delete(key)
    except redis.RedisError:
        print(f"Redis is not reachable at {redis_url}. Start it with:")
        print("  docker run -d --name redis -p 127.0.0.1:6379:6379 redis:7-alpine")
        return 1

    provider = FakeOpenAI()
    threading.Thread(target=provider.serve_forever, daemon=True).start()
    port = _free_port()
    env = {
        **os.environ,
        "OPENAI_BASE_URL": provider.base_url,
        "OPENAI_API_KEY": "fake-key-for-demo",
        "OPENAI_WEBHOOK_SECRET": "fake-webhook-secret-for-demo",
        "OPENAI_ALLOWED_MODELS": "gpt-5-mini",
        "OPENAI_DEFAULT_MODEL": "gpt-5-mini",
        "WRAPPER_API_KEY": KEY,
        "REDIS_URL": redis_url,
        "RATE_LIMIT_REQUESTS": str(RATE_LIMIT),
        # One long window, so the counter cannot reset in the middle of the demo.
        "RATE_LIMIT_WINDOW_SECONDS": "86400",
        "LOG_LEVEL": "ERROR",
        "NO_PROXY": "127.0.0.1,localhost",
        "no_proxy": "127.0.0.1,localhost",
    }
    command = [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port), "--log-level", "error"]
    print("Provider: FAKE OpenAI server on localhost (no key, no cost). Wrapper and Redis: real.\n")
    process = subprocess.Popen(command, cwd=ROOT, env=env)
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=30, trust_env=False) as client:
            if not _wait_until_ready(client, process):
                print("The wrapper did not start. See the log lines above.")
                return 1
            passed = run_scenarios(client, provider)
    finally:
        process.terminate()
        process.wait(timeout=10)
        provider.shutdown()
        for key in store.scan_iter("wrapper:rate-limit:*"):
            store.delete(key)
    print("\nDemo complete: all checks passed." if passed else "\nDemo failed: see the checks above.")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())

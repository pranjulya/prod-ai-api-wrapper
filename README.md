<div align="center">

# Production AI API Wrapper

**A small FastAPI gateway that puts authentication, rate limits, idempotency, retries, background jobs and signed webhooks in front of the OpenAI Responses API.**

[![CI](https://github.com/pranjulya/prod-ai-api-wrapper/actions/workflows/ci.yml/badge.svg)](https://github.com/pranjulya/prod-ai-api-wrapper/actions/workflows/ci.yml)
[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-blue.svg)](https://www.python.org/downloads/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115%2B-009688.svg?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com)
[![Redis 7](https://img.shields.io/badge/Redis-7%2B-DC382D.svg?logo=redis&logoColor=white)](https://redis.io)
[![Ruff](https://img.shields.io/badge/lint-ruff-000000.svg)](https://github.com/astral-sh/ruff)
[![License: MIT](https://img.shields.io/badge/license-MIT-yellow.svg)](LICENSE)

[Free demo](#try-it-free-no-api-key) · [Quickstart](#quickstart) · [How it works](#how-it-works) · [API](#api) · [Learn step by step](#learn-it-step-by-step) · [Troubleshooting](#troubleshooting)

</div>

---

Project **01** of the *Building AI Systems from Scratch* series: **reliability and security for LLM calls**.

Calling an LLM from a script is easy. Calling it from production is harder. You need to keep the provider key away from every client, avoid paying twice when a client retries, survive provider outages, stop one caller from using up the quota, and trace a failed request without writing prompts to your logs. This repository does all of that in about 1,800 lines of typed Python. Every behaviour has a test that runs offline and costs nothing.

```bash
curl -X POST http://localhost:8000/v1/responses \
  -H "Authorization: Bearer local-dev-wrapper-key" \
  -H "Idempotency-Key: demo-001" \
  -H "Content-Type: application/json" \
  -d '{"input": "Say OK.", "max_output_tokens": 50}'
```

```json
{
  "id": "wrp_resp_4acabae0-14a7-4af3-903f-03ed2d2096a4",
  "openai_response_id": "resp_abc123",
  "status": "completed",
  "model": "gpt-5-mini",
  "output_text": "OK.",
  "usage": { "input_tokens": 9, "output_tokens": 3, "total_tokens": 12 },
  "correlation_id": "0b6f6c1e-2a7e-4b8e-9d55-3f1f3f0d9a10"
}
```

If you send the same request again with the same `Idempotency-Key`, you get the same answer back from Redis. OpenAI is not called a second time and you are not billed again.

## What you get

| Concern | What the wrapper does | Where to read it |
| :--- | :--- | :--- |
| **Secret isolation** | Clients use a wrapper bearer key. The OpenAI key stays on the server and is never logged or returned. | `app/config.py`, `app/middleware/authentication.py` |
| **Authentication** | `Authorization: Bearer <WRAPPER_API_KEY>`, compared in constant time | `app/middleware/authentication.py` |
| **Rate limiting** | Fixed-window counter in Redis (`INCR` + `EXPIRE NX` in one transaction), shared by every worker. Returns `429` with `Retry-After`. | `app/services/rate_limit.py` |
| **Idempotency** | `SET NX EX` claim keyed by `Idempotency-Key`, with a SHA-256 fingerprint of the request. Replays the stored result or returns `409` on conflict. | `app/services/idempotency.py` |
| **Retries** | At most 2 retries, only for timeouts, connection errors, `429` and `5xx`. Uses exponential backoff with jitter and honours `Retry-After` (capped at 5 s). The SDK's own retries are disabled. | `app/services/retry.py` |
| **Model allowlist** | Rejects any model outside `OPENAI_ALLOWED_MODELS` before OpenAI is called | `app/api/responses.py` |
| **Background jobs** | Returns `202` with a `job_…` ID. Job state lives in Redis, and polling reconciles it with OpenAI. | `app/api/responses.py`, `app/services/job_reconciliation.py` |
| **Signed webhooks** | Verifies OpenAI webhook signatures, limits bodies to 1 MiB, and handles each event once using atomic Lua scripts | `app/api/webhooks.py`, `app/services/webhooks.py` |
| **Observability** | JSON logs on an allowlist with correlation IDs, durations, retry counts and error categories. Prompts and outputs are never logged. | `app/logging.py`, `app/middleware/correlation.py` |
| **Health probes** | `/health/live` (process only) and `/health/ready` (Redis `PING`) | `app/api/health.py` |

## How it works

```mermaid
flowchart LR
    C[Client app] -->|Bearer key, Idempotency-Key, X-Correlation-ID| W
    subgraph W[FastAPI wrapper]
        direction TB
        M1[Correlation ID + JSON logs] --> M2[Bearer auth] --> M3[Rate limit] --> R[Routes: validate, allowlist, idempotency, retry]
    end
    R -->|responses.create / retrieve| O[(OpenAI Responses API)]
    R <-->|claims, jobs, counters| D[(Redis 7)]
    O -->|signed webhook| H["POST /webhooks/openai"] --> D
```

The request path, from outside in:

1. **`CorrelationMiddleware`** accepts a safe `X-Correlation-ID` or creates one. It echoes the ID on every response and attaches it to every log line.
2. **`AuthenticationMiddleware`** rejects a missing or wrong bearer key with `401`. Health, docs and webhook routes are exempt.
3. **`RateLimitingMiddleware`** increments the Redis counter for the current window and returns `429` with `Retry-After` when it is full.
4. **The route** validates the body with Pydantic (unknown fields are rejected), checks the model allowlist and claims the idempotency key. Then it calls OpenAI through the bounded retry loop and saves the normalized result.

## Try it free (no API key)

The demo runs the real wrapper and real Redis against a fake OpenAI server on your machine. You need Docker and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/pranjulya/prod-ai-api-wrapper.git
cd prod-ai-api-wrapper
docker run -d --name redis -p 127.0.0.1:6379:6379 redis:7-alpine
make demo
```

```text
[PASS] A client retry is not billed twice
       2 identical requests -> HTTP 200, 200. Provider calls: 1
[PASS] A reused key with a different body is refused
       HTTP 409 idempotency_key_reused. Provider calls: 1
[PASS] A wrong client key never reaches the provider
       HTTP 401 authentication_failed. Provider calls: 1
[PASS] A short provider outage is retried
       Provider returned 503 once -> client still got HTTP 200 after 2 provider calls
[PASS] The rate limit stops a flood
       8 more requests -> 4 accepted, 4 got HTTP 429
```

The answers are fixed text, so this proves the gateway behaviour and not model quality. The code is in [`scripts/demo.py`](scripts/demo.py).

## Quickstart

### Prerequisites

| You need | Why |
| :--- | :--- |
| **Docker** (for Option A, or just to run Redis) | Simplest way to run Redis 7 |
| **Python 3.12+** and **[uv](https://docs.astral.sh/uv/)** (Option B) | `curl -LsSf https://astral.sh/uv/install.sh \| sh` |
| **An OpenAI API key** | Needed only for the two endpoints that create responses. They are **billable**, so read [Cost safety](#cost-safety). Health checks, docs, auth, validation and the whole test suite work without a key. |

### 1. Configure

```bash
git clone https://github.com/pranjulya/prod-ai-api-wrapper.git
cd prod-ai-api-wrapper
cp .env.example .env
```

Open `.env` and replace the two values that start with `replace-with-`:

- `OPENAI_API_KEY`: your OpenAI key. Ideally create it in a separate project with a budget limit.
- `OPENAI_WEBHOOK_SECRET`: the `whsec_…` secret of an OpenAI webhook endpoint. If you are not receiving webhooks locally, any other string works.

`WRAPPER_API_KEY=local-dev-wrapper-key` is the key **your clients** send to this wrapper. It works as is on localhost. Change it to a long random value (`openssl rand -hex 32`) before you expose the service. The server refuses to start while any secret still has its placeholder value.

### 2a. Run with Docker Compose (recommended)

```bash
docker compose up --build
```

This starts Redis 7 and the API on <http://localhost:8000>. The `api` container reports healthy once `/health/ready` succeeds.

### 2b. Run locally with uv

```bash
docker run -d --name redis -p 127.0.0.1:6379:6379 redis:7-alpine   # Redis bound to localhost only
make install    # uv sync: creates .venv from uv.lock
make run        # uvicorn with --env-file .env and auto-reload on :8000
```

<details>
<summary>Without make or uv (plain pip)</summary>

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
uvicorn app.main:app --env-file .env --reload --port 8000
```
</details>

### 3. Verify

```bash
curl http://localhost:8000/health/ready
# {"status":"ready"}      <- 503 redis_unavailable means Redis is not reachable

make test                                     # offline test suite, no key and no Redis needed
uv run python scripts/smoke_test.py           # end-to-end check of a running server (2 billable calls)
```

The interactive API docs are at <http://localhost:8000/docs> and do not need auth.

## API

Every `/v1` route needs `Authorization: Bearer <WRAPPER_API_KEY>`. Every response, including errors, has an `X-Correlation-ID` header.

| Method & path | Purpose | Success |
| :--- | :--- | :--- |
| `POST /v1/responses` | Synchronous generation (needs `Idempotency-Key`) | `200` normalized response |
| `POST /v1/responses/background` | Start a background job (needs `Idempotency-Key`) | `202` job with `status_url` |
| `GET /v1/responses/{job_id}` | Poll a job | `202` while `pending`/`in_progress`, `200` once terminal |
| `POST /webhooks/openai` | OpenAI webhook receiver (signature-verified, no bearer key) | `200 {"received": true}` |
| `GET /health/live`, `GET /health/ready` | Liveness and Redis readiness | `200` |

**Request body** for both create endpoints. Unknown fields are rejected with `422`.

| Field | Type | Rules |
| :--- | :--- | :--- |
| `input` | string | required, 1 to 50,000 characters, not blank |
| `instructions` | string | optional, up to 10,000 characters |
| `model` | string | optional, must be in `OPENAI_ALLOWED_MODELS` (defaults to `OPENAI_DEFAULT_MODEL`) |
| `max_output_tokens` | integer | optional, 1 to 16,384 |
| `metadata` | object of strings | optional, up to 16 keys (1 to 64 characters), values up to 512 characters |

**Background flow:**

```bash
# 1. Submit
curl -X POST http://localhost:8000/v1/responses/background \
  -H "Authorization: Bearer local-dev-wrapper-key" \
  -H "Idempotency-Key: bg-001" -H "Content-Type: application/json" \
  -d '{"input": "Write a haiku about retries.", "max_output_tokens": 200}'
# -> 202 {"id": "job_9542a3f5-…", "status": "in_progress", "status_url": "/v1/responses/job_9542a3f5-…", …}

# 2. Poll until status is completed, failed, cancelled or incomplete
curl http://localhost:8000/v1/responses/job_9542a3f5-… -H "Authorization: Bearer local-dev-wrapper-key"
```

### Errors

All errors have the same shape: `{"error": {"code": "...", "message": "...", "correlation_id": "..."}}`. Upstream messages and secrets are never included.

| Situation | Status | `code` |
| :--- | :---: | :--- |
| Missing or wrong bearer key | 401 | `authentication_failed` |
| Invalid `X-Correlation-ID` | 400 | `invalid_correlation_id` |
| Model not in the allowlist | 400 | `unsupported_model` |
| Invalid body or missing `Idempotency-Key` | 422 | `validation_error` |
| Same key with a different body | 409 | `idempotency_key_reused` |
| Same key while the first call is still running | 409 | `idempotency_in_progress` |
| Rate limit window full (has a `Retry-After` header) | 429 | `rate_limit_exceeded` |
| Unknown or expired job | 404 | `job_not_found` |
| Bad webhook signature / body over 1 MiB | 401 / 413 | `invalid_webhook_signature` / `request_too_large` |
| OpenAI unreachable, `5xx`, `429` or rejected the server key (after retries) | 503 | `upstream_unavailable` |
| OpenAI timed out (after retries) | 504 | `upstream_timeout` |
| Redis unreachable | 503 | `redis_unavailable` |
| Any other upstream `4xx`, or an unexpected error | 500 | `internal_error` |

**Retries and billing, honestly:** after a **timeout**, the idempotency claim is kept on purpose, because OpenAI may still finish and bill the request. A retry with the same key gets `409 idempotency_in_progress` until the claim expires. With the default 30 s timeout that is 110 s (`3 × OPENAI_TIMEOUT_SECONDS + 20`, and never less than 60 s). After any other provider failure the claim is released, so you can retry right away.

## Configuration

Settings come from environment variables and are checked at startup. A bad value stops the server with a `startup_failed` log line that names the setting but never shows its value.

| Variable | Default | Notes |
| :--- | :---: | :--- |
| `OPENAI_API_KEY` | required | Never logged or returned |
| `OPENAI_WEBHOOK_SECRET` | required | Used only by `POST /webhooks/openai` |
| `WRAPPER_API_KEY` | required | Bearer key for your clients |
| `REDIS_URL` | required | `redis://` or `rediss://` |
| `OPENAI_ALLOWED_MODELS` | required | Comma-separated allowlist |
| `OPENAI_DEFAULT_MODEL` | `gpt-5-mini` | Must be in the allowlist |
| `OPENAI_TIMEOUT_SECONDS` | `30` | Timeout for each attempt |
| `RATE_LIMIT_REQUESTS` / `RATE_LIMIT_WINDOW_SECONDS` | `60` / `60` | One counter shared by all clients |
| `JOB_TTL_SECONDS` | `86400` | How long job state is kept |
| `IDEMPOTENCY_TTL_SECONDS` | `86400` | How long completed results can be replayed |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL` |

## Cost safety

`make test` never contacts OpenAI. Only two endpoints cost money: `POST /v1/responses` and `POST /v1/responses/background`. Polling and webhooks call `retrieve`, which does not create a new completion. Against a live key, `scripts/smoke_test.py` makes exactly **two** billable calls.

To keep spend small, allow a single low-cost model, send short prompts with a small `max_output_tokens`, and use a separate OpenAI project with a budget limit. `RATE_LIMIT_REQUESTS` limits how many requests are made, not how much they cost. The smoke script sends 6 authenticated requests, so keep the limit at 6 or more.

## Project structure

```text
app/
├── main.py                 # App factory, lifespan (config, Redis, OpenAI client), middleware order
├── config.py               # Settings validated at startup
├── errors.py               # One error envelope and the status → code mapping
├── logging.py              # JSON logs on an allowlist, Uvicorn log redaction
├── middleware/             # correlation → authentication → rate limiting
├── api/                    # health, responses (sync, background, polling), webhooks
├── services/               # idempotency, rate_limit, retry, jobs, job_reconciliation, webhooks
├── schemas/                # Pydantic request/response/job models
└── clients/                # OpenAI and Redis client factories
tests/                      # Offline suite with in-memory fakes for OpenAI and Redis
scripts/demo.py             # Free demo: real wrapper, fake OpenAI server
scripts/smoke_test.py       # End-to-end check against a running server
Learning/                   # Student guides: learning path, API design, Q&A, glossary, PDF
docs/design/                # The design note written before each build phase
docs/roadmap.md             # The original phase-by-phase build plan
```

## Learn it step by step

This repository was built one operational concern at a time, and every step is still visible. For each phase:

1. Read the design note in [`docs/design/`](docs/design/).
2. Read the code it introduced.
3. Run its tests, for example `uv run pytest tests/test_idempotency.py -v`.

| # | Concept | Design note | Code | Tests |
| :-: | :--- | :--- | :--- | :--- |
| 1 | Validated configuration | `04-configuration.md` | `app/config.py` | `test_config.py` |
| 2 | Auth + correlation IDs | `05-authentication-correlation.md` | `app/middleware/` | `test_authentication.py` |
| 3 | Redis + readiness | `06-redis-readiness.md` | `app/api/health.py` | `test_readiness.py` |
| 4 | Distributed rate limiting | `07-rate-limiting.md` | `app/services/rate_limit.py` | `test_rate_limit*.py` |
| 5 | Calling the Responses API | `08-openai-responses.md` | `app/api/responses.py` | `test_responses.py` |
| 6 | Retries and error translation | `09-upstream-errors.md` | `app/services/retry.py` | `test_retry.py`, `test_upstream_errors.py` |
| 7 | Idempotency | `10-idempotency.md` | `app/services/idempotency.py` | `test_idempotency*.py` |
| 8 | Background jobs + polling | `11-…`, `12-…`, `15-background-job-poll-reconciliation.md` | `app/services/job*.py` | `test_background_responses.py`, `test_job_*.py` |
| 9 | Signed webhooks | `13-openai-webhooks.md` | `app/api/webhooks.py` | `test_webhooks.py`, `test_webhook_service.py` |
| 10 | Structured logging | `14-structured-json-logging.md` | `app/logging.py` | `test_logging.py` |

Then go deeper with the [learning path](Learning/learning-path.md), the [API design guide](Learning/api-design.md), the [questions and answers](Learning/questions-and-answers.md), the [glossary](Learning/student-glossary.md) and the printable [interview study guide](Learning/interview-study-guide.pdf).

**Exercises to try:** change the rate limit to a per-client key. Add a `429` that tells the client which limit it hit. Write a test that proves two concurrent requests with the same `Idempotency-Key` make exactly one provider call (start from `tests/test_idempotency.py`).

## Development

```bash
make install   # uv sync --all-extras (from uv.lock)
make test      # pytest
make demo      # free demo against a fake OpenAI server (needs Redis)
make lint      # ruff check + ruff format --check (app, tests, scripts)
make format    # ruff format
make run       # dev server on :8000
make docker-up / make docker-down
```

CI runs lint, tests and a Docker build on every pull request to `main`, plus a test run against the newest dependency versions installed with pip.

## Troubleshooting

| Symptom | Cause and fix |
| :--- | :--- |
| Server exits with `startup_failed` and `config_error: … still has its .env.example placeholder value` | Replace the `replace-with-…` values in `.env`. |
| `config_error: OPENAI_ALLOWED_MODELS is required` (or other settings) | Start with `--env-file .env` (`make run` does this) so the variables are loaded. |
| Every call returns `503 redis_unavailable` | Redis is not running or `REDIS_URL` is wrong. Run `docker ps` and `redis-cli ping`. |
| `401 authentication_failed` | Send `Authorization: Bearer <WRAPPER_API_KEY>`. This is the wrapper key from `.env`, not your OpenAI key. |
| `503 upstream_unavailable` on create | OpenAI rejected the server key, is rate limiting you, or is unreachable. The server log line `openai_request_failed` shows the `error_category` (for example `openai_authentication`). |
| `409 idempotency_in_progress` right after a `504` | Expected. The claim is kept after a timeout so you are not billed twice. Wait for it to expire or use a new key. |
| `429 rate_limit_exceeded` | Wait for the number of seconds in `Retry-After`, or raise `RATE_LIMIT_REQUESTS` for local work. |
| `make install` says `uv: command not found` | Install uv (see Prerequisites) or use the plain pip steps. |

## Contributing and security

Pull requests are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md). Report vulnerabilities privately as described in [SECURITY.md](SECURITY.md), not in public issues.

## License

[MIT](LICENSE) © Pranjulya Bajpai

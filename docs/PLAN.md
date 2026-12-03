# Improvement plan

This is a review document, not an implementation. Each item below is scoped so that it can become one branch and one pull request with its own tests, after it has been approved. Items are ordered by value to a student who clones the repository and wants to learn from it.

Status key: **Proposed**. Nothing here has been built yet.

## Summary

| # | Item | Why it matters | Size | Changes the API? |
| :-: | :--- | :--- | :-: | :-: |
| 1 | Mock OpenAI mode for offline learning | Lets students run the whole flow without a paid key | M | No (opt-in setting) |
| 2 | Clear error for upstream `4xx` | Today a rejected request returns `500 internal_error` | S | Yes (new code) |
| 3 | Error details on failed and incomplete jobs | Failed jobs currently report no reason | S | Additive |
| 4 | Request body size limit on `/v1` | The JSON body is parsed before the 50,000-character limit is checked | S | Additive (`413`) |
| 5 | Per-client keys and per-client rate limits | One shared key and one global counter cannot tell callers apart | M | Additive |
| 6 | Rate-limit headers on every response | Clients cannot see how much quota is left until they get a `429` | S | Additive |
| 7 | Token budget guard | Connects reliability to cost control (bridge to Project 02) | M | Additive (`429`) |
| 8 | Metrics and traces | Logs exist, but there are no counters, latency histograms or traces | M | Additive (`/metrics`) |
| 9 | Circuit breaker for OpenAI | Stops piling retries onto a provider that is already down | M | No |
| 10 | Config consistency checks | `IDEMPOTENCY_TTL_SECONDS` > `JOB_TTL_SECONDS` can replay a job ID that already returns `404` | S | No |

---

## 1. Mock OpenAI mode for offline learning

**Problem.** A student without an OpenAI key can run the tests, but on a running server both create endpoints return `503 upstream_unavailable`. Idempotency replay, background jobs, polling and webhooks cannot be seen end to end.

**Proposal.** Add `OPENAI_MODE=live|mock` (default `live`). In `mock` mode, `create_openai_client()` returns a deterministic fake that matches the SDK surface the app uses (`responses.create`, `responses.retrieve`, `webhooks.unwrap`, `close`):

- Synchronous create echoes a short, deterministic `output_text` and realistic `usage`.
- Background jobs move from `queued` to `in_progress` to `completed` over a few polls.
- Optional failure injection (`MOCK_OPENAI_FAILURE=timeout|5xx|429|auth`) so students can watch retries, `503` and `504` happen live.

**Guardrails.** Every log line and the `/health/ready` body include `"openai_mode": "mock"`. Startup fails if `mock` is combined with a real-looking `sk-` key, which prevents confusion.

**Tests.** A smoke run in mock mode passes every check. Each injected failure maps to the documented status and code. Live mode is unchanged.

**README.** Add a "Run without an OpenAI key" path to the Quickstart.

## 2. Clear error for upstream `4xx`

**Problem.** When OpenAI rejects a request with `400`, `404` or `422` (for example a parameter the model does not support), the wrapper re-raises the SDK error and the client gets `500 internal_error`. That looks like a bug in the wrapper, not like a rejected request. `tests/test_upstream_errors.py` and `tests/test_job_status.py` currently assert this `500` on purpose.

**Proposal.** Map those cases to `502 upstream_rejected` with a fixed, safe message. Upstream text can contain prompt fragments, so it is never passed through. Log the category `openai_4xx` (already present). Release the idempotency claim (already done).

**Decision needed.** This changes the public error contract, so both tests and `Learning/api-design.md` change. Choose between `502 upstream_rejected` and passing the `4xx` through as `400 upstream_rejected`.

## 3. Error details on failed and incomplete jobs

**Problem.** `BackgroundJobError` is only filled in when OpenAI no longer has the response (`404`). A `response.failed` webhook or a poll that finds `failed` or `incomplete` stores the status with `error: null`, so the client knows it failed but not why.

**Proposal.** Copy safe, enumerated fields from the provider: `error.code` for failed responses and `incomplete_details.reason` for incomplete ones (for example `max_output_tokens`). Use a fixed message for each code. Never copy free text.

**Tests.** Webhook and poll paths for `failed` and `incomplete` include `error.code`. Unknown codes map to `provider_error`.

## 4. Request body size limit on `/v1`

**Problem.** Webhooks are limited to 1 MiB, but `/v1/responses*` parses the whole JSON body before Pydantic enforces `input ≤ 50,000` characters. An authenticated caller can send a very large body and use up memory and CPU.

**Proposal.** Add a small middleware or dependency that rejects `Content-Length` values over a limit (default 256 KiB, configurable) and also counts streamed bytes, like the webhook handler already does. It returns `413 request_too_large` in the standard error envelope.

## 5. Per-client keys and per-client rate limits

**Problem.** There is one `WRAPPER_API_KEY` and one global Redis counter (`wrapper:rate-limit:{window}`), so one noisy client can use up everyone's quota, and the logs cannot say who made a call.

**Proposal.** `WRAPPER_API_KEYS=client_a:<sha256>,client_b:<sha256>`. Store only hashes, compare in constant time, and add a `client_id` to `request.state` and the logs. Use the rate-limit key `wrapper:rate-limit:{client_id}:{window}`, with optional per-client limits. Keep `WRAPPER_API_KEY` as a single-client shortcut so existing setups keep working.

**Teaching value.** This is the step from a demo gateway to a multi-tenant one. Pairs well with an exercise on key rotation.

## 6. Rate-limit headers on every response

Add `RateLimit-Limit`, `RateLimit-Remaining` and `RateLimit-Reset` (IETF draft names) to successful authenticated responses, not only `Retry-After` on `429`. The data is already returned by `check_rate_limit()`.

## 7. Token budget guard (bridge to Project 02)

Track `usage.total_tokens` for each client and day in Redis (`INCRBY` with a TTL that ends at midnight UTC). Reject new create calls with `429 token_budget_exceeded` once a configurable daily budget is used up. This shows students that request-count rate limits do not bound spend. Project 02 (Token & Cost Estimator) then adds the cost estimate before the call.

## 8. Metrics and traces

- `/metrics` (Prometheus format, behind the bearer key or on a separate port) with request counts by route and status, OpenAI latency histograms, retry counts, idempotency replays and conflicts, and webhook outcomes.
- Optional OpenTelemetry tracing (`OTEL_EXPORTER_OTLP_ENDPOINT`) with the correlation ID as a span attribute.
- A `docker compose --profile observability` with Prometheus and Grafana for a local dashboard.

## 9. Circuit breaker for OpenAI

When most recent calls failed (for example 50% of the last 20 within 30 s), fail fast with `503 upstream_unavailable` for a cool-down period instead of making three attempts per request. Keep the state in Redis so all workers share it. Half-open probes let traffic resume.

## 10. Config consistency checks

At startup, reject or warn about combinations that produce confusing behaviour:

- `IDEMPOTENCY_TTL_SECONDS > JOB_TTL_SECONDS`: a background replay can return a job ID that has already expired (`404`).
- `RATE_LIMIT_REQUESTS < 6` while running the smoke script (warn only).
- `OPENAI_TIMEOUT_SECONDS` so large that the idempotency claim (`3 × timeout + 20` s) becomes impractical.

---

## Housekeeping (no behaviour change)

- Add `dependabot.yml` for `pip` (uv), GitHub Actions and Docker base images.
- Add pinned `pre-commit` hooks for `ruff check` and `ruff format`.
- Add a test coverage report (`pytest-cov`) to CI with a floor, and publish the number in the job summary instead of a hard-coded badge.
- Regenerate `Learning/interview-study-guide.pdf` from `Learning/build_study_guide_pdf.py` after the README and docs changes (needs `reportlab`, which is not a project dependency today).

## Suggested order

1 → 2 → 3 → 4 first: small, high-value changes that each fit one pull request. Then 5 → 6 → 7 as a "multi-tenant gateway" set. Then 8 → 9 as an "operate it in production" set. 10 can come at any time.

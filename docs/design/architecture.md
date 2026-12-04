# How the wrapper works today

This page describes the code as it exists on `main`. It is the map to read first. The numbered notes in this folder are the original design documents, written before each feature was built; some details in them were later changed. When a note and this page disagree, trust this page, the code, and the tests.

If a word is new, check the [student glossary](../../Learning/student-glossary.md).

## What problem this service solves

Client apps should not hold the OpenAI API key or retry blindly. This wrapper sits in the middle. It checks who is calling, limits how often they can call, remembers a request so a retry is not billed twice, talks to OpenAI, and (for long work) stores a job that the client can poll.

Only two endpoints spend money: `POST /v1/responses` and `POST /v1/responses/background`. Health checks, docs, authentication failures, validation errors, job polling, and webhooks do not create a new completion. There is no token-price estimator here; that is the next project in the series (see [PLAN.md](../PLAN.md)).

## Request path

Middleware runs **outside-in**. In `app/main.py`, rate limiting is added first, then authentication, then correlation. Starlette wraps so the last one added is the first to see the request:

```mermaid
flowchart TD
    C[Client] --> Corr[CorrelationMiddleware]
    Corr --> Auth[AuthenticationMiddleware]
    Auth --> Rate[RateLimitingMiddleware]
    Rate --> Route[Route handler]
    Route --> Redis[(Redis)]
    Route --> OpenAI[OpenAI Responses API]
```

1. **`CorrelationMiddleware`** (`app/middleware/correlation.py`) reads `X-Correlation-ID` or creates a UUID. An invalid ID returns `400 invalid_correlation_id`. Every response, error body, and log line carries the ID.
2. **`AuthenticationMiddleware`** (`app/middleware/authentication.py`) requires `Authorization: Bearer <WRAPPER_API_KEY>`, compared with `hmac.compare_digest`. Exempt paths (no wrapper key): `/health/live`, `/health/ready`, `/docs`, `/redoc`, `/openapi.json`, `/webhooks/openai`.
3. **`RateLimitingMiddleware`** (`app/middleware/rate_limiting.py`) increments a shared Redis counter. The same paths are exempt. A full window returns `429 rate_limit_exceeded` with a `Retry-After` header. There is one counter for the whole wrapper, not one per client.
4. **The route** validates the JSON body (unknown fields are rejected), checks the model allowlist in `OPENAI_ALLOWED_MODELS`, then runs the feature (idempotency, OpenAI call, job storage).

Settings load at process start in `app/config.py` (`load_settings`). A bad value or a leftover `replace-with-` placeholder stops the server with a `startup_failed` log that names the variable, never its value. `WRAPPER_API_KEY` must be printable ASCII, because `hmac.compare_digest` cannot compare non-ASCII strings.

## Redis keys

All keys use a `wrapper:` prefix. Client secrets and raw idempotency keys are not stored in the key name (the key or the OpenAI id is hashed first).

| Key pattern | Written by | Purpose |
| :--- | :--- | :--- |
| `wrapper:rate-limit:{window}` | `check_rate_limit` in `app/services/rate_limit.py` | Request count for the current fixed window |
| `wrapper:idempotency:{sha256(key)}` | `claim` / `store` in `app/services/idempotency.py` | In-progress claim, then the replayed response |
| `wrapper:job:{job_id}` | `app/services/jobs.py` | Background job record (`JobRecord`) |
| `wrapper:openai-response-job:{sha256(id)}` | `update_job_with_response_id` | Maps an OpenAI response id to a wrapper job id, so a webhook can find the job |
| `wrapper:webhook:event:{sha256(event_id)}` | `app/services/webhooks.py` | Makes sure each webhook event is processed at most once |
| `wrapper:job-reconciliation:{sha256(job_id)}` | `app/services/job_reconciliation.py` | Short lock so two pollers do not retrieve the same job at once |

## Rate limiting

`check_rate_limit` uses a **fixed window**: it divides the current time by `RATE_LIMIT_WINDOW_SECONDS` (default 60) and increments `wrapper:rate-limit:{that number}`. The first increment also sets a TTL with `EXPIRE NX` in the same Redis transaction (`INCR` + `EXPIRE NX`), so the counter cannot live forever if the process crashes mid-window.

When the count is above `RATE_LIMIT_REQUESTS` (default 60), the client gets `429` and `Retry-After` seconds until the window ends. This limits **request volume**, not spend.

## Idempotency

An **idempotency key** is a string the client chooses and sends in the `Idempotency-Key` header. The idea: if the client retries the same work, the wrapper returns the first result instead of calling OpenAI again.

Flow in `create_response` / `create_background_response` (`app/api/responses.py`):

1. Hash the validated body plus the effective model (`request_hash`).
2. `SET` the Redis record `NX` (only if it does not exist) with a short **processing TTL** (`processing_ttl` in `app/services/webhooks.py`: `max(60, 3 × OPENAI_TIMEOUT_SECONDS + 20)` seconds, 110s at the default 30s timeout).
3. If this request won the claim, it is the only one that calls OpenAI.
4. On success, `store` overwrites the record with the response and the long `IDEMPOTENCY_TTL_SECONDS` (default 24 hours). A later retry with the same key and body is replayed from Redis.
5. Same key, different body: `409 idempotency_key_reused`.
6. Same key while the first call is still running: `409 idempotency_in_progress`.

**Timeouts are special.** After `APITimeoutError`, the claim is **kept**. OpenAI may still have finished and billed the request; a retry with the same key must not start a second one. You get `504 upstream_timeout`, then `409` until the processing TTL expires. Other provider failures (connection, auth, 429, 5xx, most 4xx) release the claim so a retry can try again.

If Redis fails while this request is only *reading* an existing background record, the handler must not delete that record (otherwise the next retry would create a second billable job). See `owns_claim` in `create_background_response`.

## Background jobs, polling, and webhooks

`POST /v1/responses/background` creates a Redis job (`job_<uuid>`), calls OpenAI with `background=True`, and returns `202` with a `status_url`. After a successful provider create, the job is `in_progress` and stores the OpenAI response id.

`GET /v1/responses/{job_id}` (`get_background_response`):

- `202` while `pending` or `in_progress`
- `200` once `completed`, `failed`, `cancelled`, or `incomplete`
- `404 job_not_found` for a bad id, a missing key, or an `expired` job

If the job is not yet terminal and has an OpenAI id, polling **reconciles** it: it calls `responses.retrieve` (this is not a new billable completion) and updates Redis. That is how a job still finishes if a webhook never arrives.

`POST /webhooks/openai` is not wrapper-authenticated. It checks the OpenAI signature headers, caps the body at 1 MiB, unwraps the event, and for terminal types (`response.completed`, `failed`, `cancelled`, `incomplete`) updates the matching job. A `completed` event also retrieves the full response so `output_text` and usage are stored.

### Lua scripts, in plain language

Webhooks and pollers can run at the same time. Ordinary `GET` then `SET` would race (both might think the job is still running). The wrapper therefore runs small Lua scripts **inside Redis**, so the check and the write happen as one step:

| Script | File | What it does |
| :--- | :--- | :--- |
| `FINALIZE_EVENT_SCRIPT` | `app/services/webhooks.py` | If we still own the event lock and the job is not already terminal, write the new job and mark the event processed |
| `MARK_PROCESSED_SCRIPT` / `RELEASE_EVENT_SCRIPT` | same | Mark an event done, or drop a lock we still own |
| `WRITE_RECONCILED_JOB_SCRIPT` | `app/services/job_reconciliation.py` | Write a poll result only if the job is not already terminal |
| `FINISH_RECONCILIATION_SCRIPT` | same | Turn the poll lock into a short cooldown so we do not retrieve in a tight loop |

You do not need to memorise the Lua. The rule to remember is: **a terminal job is never moved backwards**, and **the owner of a lock is the only one allowed to release it**.

## Errors

Every error body looks like `{"error": {"code": "...", "message": "...", "correlation_id": "..."}}`. Provider text is never copied into the body (it might contain prompt fragments).

| Situation | Status | Code |
| :--- | :---: | :--- |
| Missing or wrong bearer key | 401 | `authentication_failed` |
| Invalid `X-Correlation-ID` | 400 | `invalid_correlation_id` |
| Model not on the allowlist | 400 | `unsupported_model` |
| Bad body or missing `Idempotency-Key` | 422 | `validation_error` |
| Same key, different body | 409 | `idempotency_key_reused` |
| Same key, first call still running | 409 | `idempotency_in_progress` |
| Window is full | 429 | `rate_limit_exceeded` |
| Unknown or expired job | 404 | `job_not_found` |
| Bad webhook signature / body over 1 MiB | 401 / 413 | `invalid_webhook_signature` / `request_too_large` |
| OpenAI unreachable, 5xx, 429, or rejected the server key | 503 | `upstream_unavailable` |
| OpenAI timed out after retries | 504 | `upstream_timeout` |
| Redis unreachable | 503 | `redis_unavailable` |
| Other upstream 4xx, or an unexpected error | 500 | `internal_error` |

Upstream `400`/`422` from OpenAI currently become `500 internal_error`. That is deliberate in today's tests, and changing it is listed in [PLAN.md](../PLAN.md).

## Health

- `GET /health/live` — process is up. No Redis, no OpenAI, no auth.
- `GET /health/ready` — `PING`s Redis. No auth. Returns `503 redis_unavailable` if Redis is down. Does not check OpenAI.

## Suggested reading order

Start here, then follow the table in [README.md in this folder](README.md). After each note, open the code and run the tests named in that table. The [learning path](../../Learning/learning-path.md) and [Q&A](../../Learning/questions-and-answers.md) go deeper on *why* a choice was made.

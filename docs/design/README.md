# Design notes — start here

This folder is the written design for the Production AI API Wrapper. If you are learning AI engineering (fresher or 1–2 years of experience), read in this order:

1. **[How the wrapper works today](architecture.md)** — current request flow, Redis keys, rate limiting, idempotency, background jobs, Lua scripts, and the error model. This page matches the code on `main`.
2. **The numbered notes below** — one short document written *before* each feature was built. They show the original goal, scope, and tests. Some later work changed earlier choices, so each stale note has a “Current behaviour” box at the top. When a note and the architecture page disagree, trust the architecture page, the code, and the tests.
3. **Code and tests** in the table, then the [learning path](../../Learning/learning-path.md), [API contract](../../Learning/api-design.md), [Q&A](../../Learning/questions-and-answers.md), and [glossary](../../Learning/student-glossary.md).

The original build plan is in [roadmap.md](../roadmap.md). Proposed next features (not built yet) are in [PLAN.md](../PLAN.md).

## Why the numbers jump from 00 to 04

Phases 1–3 were not separate design files in this folder. They were the learning foundation, the API contract, and the first FastAPI skeleton, and they live in `Learning/` and `docs/roadmap.md`. Design notes in this folder start at project setup (00) and configuration (04).

There are two notes prefixed `15-`. Both were written on 18 August 2026, after phase 14: one is about **finishing a job when the webhook is late**, the other is about **not billing twice if Redis fails after OpenAI already accepted the work**. The names were kept so existing links still work.

## Notes, in build order

| Note | What you will learn | Read the code | Run the tests | Watch out |
| :--- | :--- | :--- | :--- | :--- |
| [00-project-setup.md](00-project-setup.md) | Repo layout, `.env.example`, keeping secrets out of git | `pyproject.toml`, `.gitignore`, `.env.example` | — | The README has since been rewritten for students. |
| [04-configuration.md](04-configuration.md) | Settings from environment variables, rejected at startup | `app/config.py` (`load_settings`, `_secret`, `_bearer_token`) | `tests/test_config.py` | Placeholders starting with `replace-with-` are rejected. `WRAPPER_API_KEY` must be printable ASCII. |
| [05-authentication-correlation.md](05-authentication-correlation.md) | Bearer key and `X-Correlation-ID` | `app/middleware/authentication.py`, `app/middleware/correlation.py` | `tests/test_authentication.py` | Health and `/docs` are now also exempt from the bearer key. |
| [06-redis-readiness.md](06-redis-readiness.md) | One Redis client per process; liveness vs readiness | `app/clients/redis_client.py`, `app/api/health.py` | `tests/test_readiness.py` | Readiness is unauthenticated. Redis errors use `503 redis_unavailable`. |
| [07-rate-limiting.md](07-rate-limiting.md) | Shared fixed-window counter in Redis | `app/services/rate_limit.py`, `app/middleware/rate_limiting.py` | `tests/test_rate_limiting.py`, `tests/test_rate_limit_service.py` | Redis errors use `redis_unavailable`. `/docs` is exempt too. One global counter, not per client. |
| [08-openai-responses.md](08-openai-responses.md) | `POST /v1/responses` and the small request body | `app/api/responses.py` (`create_response`), `app/schemas/responses.py` | `tests/test_responses.py` | — |
| [09-upstream-errors.md](09-upstream-errors.md) | Retries, timeouts, and wrapper error codes | `app/services/retry.py` (`retry_async`) | `tests/test_retry.py`, `tests/test_upstream_errors.py` | Timeouts keep the idempotency claim. Other upstream 4xx currently return `500 internal_error`. |
| [10-idempotency.md](10-idempotency.md) | `Idempotency-Key`, `SET NX`, replay vs `409` | `app/services/idempotency.py` | `tests/test_idempotency.py`, `tests/test_idempotency_service.py` | A timeout does **not** delete the claim. Redis errors use `redis_unavailable`. The first claim uses `processing_ttl`, not 24h. |
| [11-background-responses.md](11-background-responses.md) | `POST /v1/responses/background` and `202` | `app/api/responses.py` (`create_background_response`), `app/services/jobs.py` | `tests/test_background_responses.py` | After a successful OpenAI create, Redis failure no longer turns into `503`; the client still gets `202`. See also the 15-redis note. |
| [12-job-status.md](12-job-status.md) | `GET /v1/responses/{job_id}` | `app/api/responses.py` (`get_background_response`) | `tests/test_job_status.py` | Polling **does** call OpenAI `retrieve` to reconcile a non-terminal job. Clients can see `pending`. Redis errors use `redis_unavailable`. |
| [13-openai-webhooks.md](13-openai-webhooks.md) | Signed `POST /webhooks/openai` | `app/api/webhooks.py`, `app/services/webhooks.py` | `tests/test_webhooks.py`, `tests/test_webhook_service.py` | Redis errors use `redis_unavailable`. |
| [14-structured-json-logging.md](14-structured-json-logging.md) | JSON logs on an allowlist, no prompts or secrets | `app/logging.py` | `tests/test_logging.py` | — |
| [15-background-job-poll-reconciliation.md](15-background-job-poll-reconciliation.md) | Finishing a job when the webhook is late | `app/services/job_reconciliation.py` | `tests/test_job_reconciliation.py`, `tests/test_job_status.py` | This is implemented, not just a plan. |
| [15-redis-post-provider-failure.md](15-redis-post-provider-failure.md) | Do not bill twice if Redis fails after OpenAI accepts | `app/api/responses.py`, `app/services/jobs.py` | `tests/test_background_responses.py`, `tests/test_claim_release.py` | — |
| [16-blockers-and-local-operations.md](16-blockers-and-local-operations.md) | Health probes, timeout claims, Docker Compose | `Dockerfile`, `docker-compose.yml`, `Makefile` | `tests/test_compose.py` plus the timeout tests in `tests/test_idempotency.py` | `processing_ttl` is `max(60, 3 × timeout + 20)` seconds (110s at the default 30s), not `+ 10`. Compose now binds the API to `127.0.0.1`. |

## How to study one phase

```bash
# example: idempotency
less docs/design/10-idempotency.md
less app/services/idempotency.py
uv run pytest tests/test_idempotency.py tests/test_idempotency_service.py -v
```

If a sentence in a design note is hard to parse, read the architecture page for that topic, then the function named in the table. The tests are the final description of what “correct” means.

# Design notes

Before each build phase, a short design note was written: the goal, the scope, the error contract and the tests that would prove it. They are kept here in build order. Read one before the code it describes.

These notes record what was decided **at the time**. Some later phases changed earlier choices. For example, Redis failures now return `503 redis_unavailable` instead of `upstream_unavailable`. When a note and the code disagree, the code and its tests are correct.

| Note | Topic |
| :--- | :--- |
| [`00-project-setup.md`](00-project-setup.md) | Phase 0 Project Setup Design |
| [`04-configuration.md`](04-configuration.md) | Phase 4 Configuration Design |
| [`05-authentication-correlation.md`](05-authentication-correlation.md) | Phase 5 Authentication and Correlation Design |
| [`06-redis-readiness.md`](06-redis-readiness.md) | Phase 6 Redis Integration and Readiness Design |
| [`07-rate-limiting.md`](07-rate-limiting.md) | Phase 7 Redis-Backed Rate Limiting Design |
| [`08-openai-responses.md`](08-openai-responses.md) | Phase 8 Synchronous OpenAI Responses Design |
| [`09-upstream-errors.md`](09-upstream-errors.md) | Phase 9 Upstream Errors, Timeouts, and Retries |
| [`10-idempotency.md`](10-idempotency.md) | Phase 10 Redis-Backed Idempotency Design |
| [`11-background-responses.md`](11-background-responses.md) | Phase 11 Background Response Creation Design |
| [`12-job-status.md`](12-job-status.md) | Phase 12 Background Job Status Design |
| [`13-openai-webhooks.md`](13-openai-webhooks.md) | Phase 13: OpenAI Webhook Verification Design |
| [`14-structured-json-logging.md`](14-structured-json-logging.md) | Phase 14 Structured JSON Logging Design |
| [`15-background-job-poll-reconciliation.md`](15-background-job-poll-reconciliation.md) | Background Job Poll Reconciliation Design |
| [`15-redis-post-provider-failure.md`](15-redis-post-provider-failure.md) | Redis Failure After Provider Acceptance |
| [`16-blockers-and-local-operations.md`](16-blockers-and-local-operations.md) | Remaining Blockers and Phase 16 Local Operations |

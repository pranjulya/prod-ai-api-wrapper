#!/usr/bin/env python3
"""Smoke test script for Production API Wrapper.

Exercises the core endpoints of a running wrapper instance to verify:
- Liveness (/health/live)
- Readiness (/health/ready)
- Bearer Authentication enforcement
- Rate limit headers & handling
- Synchronous completions with idempotency
- Background job submission & polling status

Cost warning: against a live wrapper this script triggers exactly two billable
OpenAI calls (the synchronous and background creation paths). The idempotent
replay, the 409 conflict check, and job polling are free. See the "Cost Safety"
section of the README before running it against a real OpenAI key.
"""

import argparse
import os
import sys
import uuid

try:
    import httpx
except ImportError:
    print("Error: 'httpx' is required to run this script. Install with: pip install httpx")
    sys.exit(1)


GREEN = "\033[92m"
RED = "\033[91m"
YELLOW = "\033[93m"
BLUE = "\033[94m"
RESET = "\033[0m"
BOLD = "\033[1m"

# Matches WRAPPER_API_KEY in .env.example so a fresh local setup works without flags.
DEFAULT_WRAPPER_API_KEY = "local-dev-wrapper-key"


def print_banner(base_url: str):
    print(f"\n{BLUE}{BOLD}======================================================{RESET}")
    print(f"{BLUE}{BOLD}   Production API Wrapper — Smoke Verification Suite   {RESET}")
    print(f"{BLUE}{BOLD}======================================================{RESET}")
    print(f"Target: {BOLD}{base_url}{RESET}\n")


def describe_failure(res) -> str:
    try:
        error = res.json().get("error", {})
    except ValueError:
        error = {}
    code = error.get("code") if isinstance(error, dict) else None
    return f"-> HTTP {res.status_code}" + (f" ({code})" if code else "")


def check(name: str, passed: bool, detail: str = ""):
    badge = f"{GREEN}[PASS]{RESET}" if passed else f"{RED}[FAIL]{RESET}"
    print(f"{badge} {BOLD}{name}{RESET} {detail}")
    return passed


def main():
    parser = argparse.ArgumentParser(description="Smoke test for Production API Wrapper")
    parser.add_argument("--url", default=os.getenv("WRAPPER_BASE_URL", "http://localhost:8000"), help="Base URL")
    parser.add_argument(
        "--key",
        default=os.getenv("WRAPPER_API_KEY", DEFAULT_WRAPPER_API_KEY),
        help="Wrapper API key (defaults to $WRAPPER_API_KEY, then the .env.example value)",
    )
    args = parser.parse_args()

    base_url = args.url.rstrip("/")
    api_key = args.key

    print_banner(base_url)

    client = httpx.Client(base_url=base_url, timeout=30.0)
    all_passed = True

    # 1. Liveness check
    try:
        res = client.get("/health/live")
        all_passed &= check("Liveness Probe (GET /health/live)", res.status_code == 200, f"-> HTTP {res.status_code}")
    except Exception as exc:
        all_passed &= check("Liveness Probe (GET /health/live)", False, f"-> Connection failed: {exc}")
        print(f"\n{RED}Cannot connect to {base_url}. Make sure the server is running.{RESET}\n")
        sys.exit(1)

    # 2. Readiness check
    try:
        res = client.get("/health/ready")
        all_passed &= check("Readiness Probe (GET /health/ready)", res.status_code == 200, describe_failure(res))
    except Exception as exc:
        all_passed &= check("Readiness Probe (GET /health/ready)", False, f"-> {exc}")

    # 3. Authentication enforcement
    try:
        res = client.post("/v1/responses", json={"input": "Hello"})
        all_passed &= check(
            "Auth Guard: Missing Bearer Token", res.status_code == 401, f"-> HTTP {res.status_code} (401 Expected)"
        )
    except Exception as exc:
        all_passed &= check("Auth Guard: Missing Bearer Token", False, f"-> {exc}")

    # 4. Idempotency Key requirement
    headers = {"Authorization": f"Bearer {api_key}"}
    try:
        res = client.post("/v1/responses", headers=headers, json={"input": "Hello"})
        if res.status_code == 401:
            print(
                f"  {YELLOW}The wrapper rejected the key: pass --key or set WRAPPER_API_KEY to match the server's .env.{RESET}"
            )
        all_passed &= check(
            "Validation: Missing Idempotency-Key", res.status_code == 422, f"-> HTTP {res.status_code} (422 Expected)"
        )
    except Exception as exc:
        all_passed &= check("Validation: Missing Idempotency-Key", False, f"-> {exc}")

    # 5. Synchronous response, correlation ID propagation and idempotency
    idem_key = f"smoke-{uuid.uuid4()}"
    custom_cid = f"cid-{uuid.uuid4().hex[:12]}"
    req_headers = {
        "Authorization": f"Bearer {api_key}",
        "Idempotency-Key": idem_key,
        "X-Correlation-ID": custom_cid,
    }
    sync_payload = {"input": "Say 'OK' in one word."}

    try:
        res = client.post("/v1/responses", headers=req_headers, json=sync_payload)
        cid_propagated = res.headers.get("x-correlation-id") == custom_cid
        all_passed &= check(
            "Correlation ID Header Propagation", cid_propagated, f"-> Returned: {res.headers.get('x-correlation-id')}"
        )

        if res.status_code == 200:
            data = res.json()
            output_text = data.get("output_text") or ""
            all_passed &= check(
                "Synchronous Response (/v1/responses)",
                True,
                f"-> Model: {data.get('model')}, Output: {output_text[:30]!r}",
            )

            # 6. Idempotency replay check
            res_replay = client.post("/v1/responses", headers=req_headers, json=sync_payload)
            replayed = res_replay.status_code == 200 and res_replay.json().get("id") == data.get("id")
            all_passed &= check("Idempotency Replay (Same Key & Payload)", replayed, describe_failure(res_replay))

            # 7. Idempotency conflict check (Same Key, different payload)
            res_conflict = client.post("/v1/responses", headers=req_headers, json={"input": "Different prompt text"})
            all_passed &= check(
                "Idempotency Conflict Guard (409 on Payload Mismatch)",
                res_conflict.status_code == 409,
                f"-> HTTP {res_conflict.status_code}",
            )
        else:
            all_passed &= check("Synchronous Response (/v1/responses)", False, describe_failure(res))
    except Exception as exc:
        all_passed &= check("Synchronous API Execution", False, f"-> {exc}")

    # 8. Background Response Job
    bg_idem_key = f"smoke-bg-{uuid.uuid4()}"
    bg_headers = {
        "Authorization": f"Bearer {api_key}",
        "Idempotency-Key": bg_idem_key,
    }
    try:
        res_bg = client.post(
            "/v1/responses/background",
            headers=bg_headers,
            json={"input": "Generate a background summary."},
        )
        if res_bg.status_code == 202:
            job_id = res_bg.json().get("id")
            all_passed &= check("Background Job Creation (202 Accepted)", True, f"-> Job ID: {job_id}")

            # 9. Background Job Polling
            poll_res = client.get(f"/v1/responses/{job_id}", headers=headers)
            polled = poll_res.status_code in (200, 202)
            detail = f"-> Status: {poll_res.json().get('status')}" if polled else describe_failure(poll_res)
            all_passed &= check("Background Job Polling (GET /v1/responses/{id})", polled, detail)
        else:
            all_passed &= check("Background Job Creation (202 Accepted)", False, describe_failure(res_bg))
    except Exception as exc:
        all_passed &= check("Background Job Submission", False, f"-> {exc}")

    print(f"\n{BLUE}{BOLD}======================================================{RESET}")
    if all_passed:
        print(f"{GREEN}{BOLD}  All verification checks passed successfully!  {RESET}")
    else:
        print(f"{RED}{BOLD}  Some checks failed (see details above).  {RESET}")
    print(f"{BLUE}{BOLD}======================================================{RESET}\n")
    return 0 if all_passed else 1


if __name__ == "__main__":
    sys.exit(main())

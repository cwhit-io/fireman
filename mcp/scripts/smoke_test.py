#!/usr/bin/env python3
"""Read-only smoke test for the Fireman MCP HTTP client.

Default: GET /api/hello only. Does not upload, impose, or send.

Set FIREMAN_MCP_ALLOW_PRINT=1 *and* pass --send-test-job to actually
queue a print. That is off by default and should stay off until
Christian/CoS approve a first real print.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

# Allow `python scripts/smoke_test.py` without installing the package.
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fireman_mcp.client import FiremanClient, FiremanError  # noqa: E402


def allow_print() -> bool:
    return os.environ.get("FIREMAN_MCP_ALLOW_PRINT", "").strip() in {
        "1",
        "true",
        "yes",
        "on",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Fireman MCP read-only smoke test")
    parser.add_argument(
        "--read-more",
        action="store_true",
        help="Also GET /api/jobs/ and /api/routing/printer-profiles (still read-only).",
    )
    parser.add_argument(
        "--send-test-job",
        metavar="JOB_ID",
        help="POST /api/routing/{id}/send. Requires FIREMAN_MCP_ALLOW_PRINT=1.",
    )
    args = parser.parse_args()

    client = FiremanClient()
    print(f"FIREMAN_BASE_URL={client.base_url.rstrip('/')}")
    print("auth: FIREMAN_API_TOKEN / FIREMAN_API_HEADER (token value not printed)")

    try:
        hello = client.hello()
    except FiremanError as exc:
        print(f"FAIL hello: HTTP {exc.status_code} {exc.body!r}")
        return 1
    except Exception as exc:
        print(f"FAIL hello: {type(exc).__name__}: {exc}")
        return 1

    print(f"PASS hello: {hello!r}")

    if args.read_more:
        try:
            jobs = client.list_jobs()
            profiles = client.list_printer_profiles()
        except Exception as exc:
            print(f"FAIL read-more: {type(exc).__name__}: {exc}")
            return 1
        n_jobs = len(jobs) if isinstance(jobs, list) else "?"
        n_profiles = len(profiles) if isinstance(profiles, list) else "?"
        print(f"PASS list_jobs: {n_jobs} job(s)")
        print(f"PASS list_printer_profiles: {n_profiles} profile(s)")

    if args.send_test_job:
        if not allow_print():
            print(
                "REFUSED send: set FIREMAN_MCP_ALLOW_PRINT=1 to queue a real "
                "send_job_task. Smoke test stays read-only by default."
            )
            return 2
        try:
            result = client.send_job(args.send_test_job)
        except Exception as exc:
            print(f"FAIL send: {type(exc).__name__}: {exc}")
            return 1
        print(f"QUEUED send: {result!r}")
        print(
            "Note: queued != printed. send_job_task needs a template with a paired PrinterProfile."
        )
        return 0

    print("Smoke test did not upload or send any print job.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

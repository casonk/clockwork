#!/usr/bin/env python3
"""Re-run a workflow run whose only failures are jobs GitHub never assigned a runner.

GitHub ends such a job after about 15 minutes without running a step ("The job was not acquired
by Runner of type hosted even after multiple attempts"), mostly when macOS capacity is short.
Called by ``.github/workflows/rerun-unassigned.yml`` with ``GH_TOKEN``, ``REPO``, ``RUN_ID``
and ``RUN_ATTEMPT`` set. A run with any other failure is left as it is.
"""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Callable
from typing import Any

MESSAGE = "was not acquired by Runner"
# The first run and two re-runs; after that the shortage needs a person to look.
MAX_ATTEMPTS = 3


def gh_api(path: str, *, method: str = "GET") -> Any:
    done = subprocess.run(
        ["gh", "api", "--method", method, path], capture_output=True, text=True, check=True
    )
    return json.loads(done.stdout or "{}")


def rerun(api: Callable[..., Any], repo: str, run_id: int, attempt: int) -> list[str]:
    """Re-run the failed jobs when none of them ever started; returns their names."""
    if attempt >= MAX_ATTEMPTS:
        return []
    jobs = api(f"repos/{repo}/actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100")["jobs"]
    failed = [job for job in jobs if job["conclusion"] == "failure"]
    for job in failed:
        # A job's id is also the id of its check run, which carries GitHub's reason.
        notes = api(f"repos/{repo}/check-runs/{job['id']}/annotations")
        if not any(MESSAGE in str(note.get("message", "")) for note in notes):
            return []
    if failed:
        api(f"repos/{repo}/actions/runs/{run_id}/rerun-failed-jobs", method="POST")
    return [job["name"] for job in failed]


def main() -> int:
    names = rerun(
        gh_api, os.environ["REPO"], int(os.environ["RUN_ID"]), int(os.environ["RUN_ATTEMPT"])
    )
    print(f"re-running: {', '.join(names)}" if names else "nothing to re-run")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

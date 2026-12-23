"""The re-run of CI jobs that GitHub never assigned a runner."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts import rerun_unassigned_jobs as rerun

NEVER = "The job was not acquired by Runner of type hosted even after multiple attempts"


class Api:
    """Answers the two reads from a table of job id -> (conclusion, annotation messages)."""

    def __init__(self, jobs):
        self.jobs, self.posted = jobs, []

    def __call__(self, path, *, method="GET"):
        if method == "POST":
            self.posted.append(path)
            return {}
        if "/jobs?" in path:
            return {
                "jobs": [
                    {"id": ident, "name": f"job {ident}", "conclusion": conclusion}
                    for ident, (conclusion, _messages) in self.jobs.items()
                ]
            }
        ident = int(path.split("/check-runs/")[1].split("/")[0])
        return [{"message": message} for message in self.jobs[ident][1]]


def test_jobs_that_never_got_a_runner_are_run_again():
    api = Api({1: ("success", []), 2: ("failure", [NEVER]), 3: ("skipped", [])})

    assert rerun.rerun(api, "o/r", 7, 1) == ["job 2"]
    assert api.posted == ["repos/o/r/actions/runs/7/rerun-failed-jobs"]


@pytest.mark.parametrize(
    "jobs",
    [
        {1: ("success", [])},
        {1: ("failure", ["Process completed with exit code 1."])},
        # One real failure: re-running would hide it behind a second result.
        {1: ("failure", [NEVER]), 2: ("failure", ["tests failed"])},
        {1: ("failure", [])},
    ],
)
def test_anything_else_is_left_alone(jobs):
    api = Api(jobs)

    assert rerun.rerun(api, "o/r", 7, 1) == []
    assert api.posted == []


def test_it_gives_up_after_the_last_attempt():
    api = Api({1: ("failure", [NEVER])})

    assert rerun.rerun(api, "o/r", 7, rerun.MAX_ATTEMPTS) == []
    assert api.posted == []


def test_the_workflow_watches_the_workflows_that_use_macos_and_runs_the_script():
    workflows = Path(__file__).resolve().parents[1] / ".github" / "workflows"
    text = (workflows / "rerun-unassigned.yml").read_text(encoding="utf-8")
    assert "workflows: [CI, Safari]" in text
    for name in ("ci.yml", "safari.yml"):
        first = (workflows / name).read_text(encoding="utf-8").split("\n", 1)[0]
        assert first.removeprefix("name: ") in ("CI", "Safari")
    assert "scripts/rerun_unassigned_jobs.py" in text and "actions: write" in text

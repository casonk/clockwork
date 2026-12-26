"""The player's buffering diagnosis, run as the browser would run it."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

TEMPLATE = Path(__file__).parents[1] / "web" / "templates" / "library-play.html"
HEALTHY = {
    "ahead": 40,
    "speed": 8.0,
    "needs": 1.5,
    "dropped": 0,
    "waitingForFirstByte": 0,
    "stalled": False,
}


def _line(**state):
    source = TEMPLATE.read_text()
    functions = re.search(r"function streamVerdict.*?(?=\n  const health)", source, re.S).group(0)
    script = f"{functions}\nprocess.stdout.write(JSON.stringify(healthLine({json.dumps(HEALTHY | state)})));"
    result = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
    return json.loads(result.stdout)


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
@pytest.mark.parametrize(
    ("state", "verdict"),
    [
        ({"ahead": 1, "speed": 1.4, "stalled": True}, "network is too slow"),
        ({"ahead": 0, "waitingForFirstByte": 6, "stalled": True}, "waiting for the server"),
        ({"ahead": 30, "dropped": 0.3}, "dropping frames"),
        ({"ahead": 1, "stalled": True}, "filling the read-ahead"),
    ],
)
def test_the_cause_of_a_stall_is_named(state, verdict):
    line = _line(**state)
    assert verdict in line["text"] and line["slow"]


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_healthy_and_unmeasured_playback_report_only_numbers():
    assert _line() == {
        "text": "Read ahead 40 s · download 8.0 Mb/s, video needs 1.5 · dropped frames 0%",
        "slow": False,
    }
    assert _line(speed=None, needs=None, dropped=None)["text"] == "Read ahead 40 s"

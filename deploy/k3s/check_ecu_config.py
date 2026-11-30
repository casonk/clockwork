"""Check that the ECU's upscaler consumer also matches the process inside the render pod.

Usage: check_ecu_config.py CONFIG.toml. Exit 1, saying what to change, when it does not.
"""

from __future__ import annotations

import sys
import tomllib

POD_PROCESS = "/opt/clockwork/upscale-venv/bin/python"
BOTH = "clockwork/upscale-venv/bin/python"


def problem(document: dict) -> str | None:
    for consumer in document.get("consumers", []):
        if consumer.get("name") == "clockwork-upscale":
            process = consumer.get("process", "")
            if process and process not in POD_PROCESS:
                return (
                    f'set  process = "{BOTH}"  on the clockwork-upscale consumer '
                    f"(it is {process!r}, which matches only the host venv)"
                )
    return None


def main(argv: list[str]) -> int:
    with open(argv[0], "rb") as stream:
        found = problem(tomllib.load(stream))
    if found:
        print(f"{argv[0]}: {found}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

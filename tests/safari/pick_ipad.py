"""Print the UDID of an iPad Pro simulator on the newest iOS runtime.

Reads ``xcrun simctl list devices available --json`` on standard input.
"""

from __future__ import annotations

import json
import re
import sys

_IOS_RUNTIME = re.compile(r"\.iOS-(\d+(?:-\d+)*)$")


def pick(listing: dict) -> str | None:
    runtimes = []
    for runtime, devices in listing.get("devices", {}).items():
        match = _IOS_RUNTIME.search(runtime)
        ipads = [device for device in devices if device.get("name", "").startswith("iPad")]
        if match and ipads:
            runtimes.append((tuple(int(part) for part in match[1].split("-")), ipads))
    if not runtimes:
        return None
    _version, ipads = max(runtimes, key=lambda entry: entry[0])
    ipads.sort(key=lambda device: (not device["name"].startswith("iPad Pro"), device["name"]))
    return ipads[0]["udid"]


if __name__ == "__main__":
    udid = pick(json.load(sys.stdin))
    if not udid:
        sys.exit("no available iPad simulator")
    print(udid)

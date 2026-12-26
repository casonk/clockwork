"""The `/access` page: who has connected to this host, and what raised an alert.

Read only. wiring-harness's access watch records and judges connections; this page shows the state file it
writes and keeps no data of its own. See wiring-harness `docs/access-watch.md`.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
import re
import time
from pathlib import Path

from flask import Blueprint, make_response, render_template

LOG = logging.getLogger(__name__)
bp = Blueprint("access", __name__)

# The collector runs every two minutes; well past that, the page says so instead of looking calm.
STALE_AFTER = 600
CERTIFICATE_NAME = re.compile(r"^(?:Wiring Harness )?(.*?)(?: Client)? ([0-9a-f]{16})$")
SOURCE_NAMES = {"web": "Web", "ssh": "SSH", "smb": "File share", "wireguard": "VPN"}


def state_file() -> Path:
    if configured := os.environ.get("CLOCKWORK_ACCESS_STATE"):
        return Path(configured).expanduser()
    base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
    return base / "wiring-harness" / "access-watch" / "state.json"


def labels_file() -> Path:
    configured = os.environ.get("CLOCKWORK_ACCESS_LABELS")
    return Path(configured or "~/.config/wiring-harness/access-watch-labels.json").expanduser()


def _read(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path.name} is not a JSON object")
    return data


def _when(timestamp: float) -> str:
    return dt.datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M")


def display_name(source: str, who: str, labels: dict) -> str:
    """Your own label when one matches, else the certificate's name, else the identity itself."""
    for text, label in labels.items():
        if text in who:
            return str(label)
    if source == "web" and (found := CERTIFICATE_NAME.match(who)):
        return found[1]
    if source == "wireguard":
        return f"Peer {who[:8]}…"
    return who or "(no name)"


def summarize(state: dict, labels: dict) -> dict:
    identities = []
    for key, seen in state.get("known", {}).items():
        source, who, where = key.split("|", 2)
        identities.append(
            {
                "kind": SOURCE_NAMES.get(source, source),
                "name": display_name(source, who, labels),
                "detail": who,
                "where": "this machine" if where == "loopback" else where,
                "first": _when(seen["first"]),
                "last": _when(seen["last"]),
                "order": seen["last"],
                "count": seen["count"],
            }
        )
    identities.sort(key=lambda row: row["order"], reverse=True)

    grouped: dict[tuple, dict] = {}
    for failure in state.get("recent_failures", []):
        key = (failure["source"], failure["address"], failure["who"])
        row = grouped.setdefault(
            key,
            {
                "kind": SOURCE_NAMES.get(key[0], key[0]),
                "address": key[1],
                "who": key[2],
                "count": 0,
                "order": 0,
            },
        )
        row["count"] += 1
        row["order"] = max(row["order"], failure["t"])
        row["last"] = _when(row["order"])

    alerts = [{"when": _when(a["t"]), "text": a["text"]} for a in reversed(state.get("alerts", []))]
    return {
        "identities": identities,
        "alerts": alerts,
        "failures": sorted(grouped.values(), key=lambda row: row["order"], reverse=True),
    }


def load(now: float | None = None) -> tuple[dict | None, list[str]]:
    """The page's data and the problems to warn about (none when all is well)."""
    path = state_file()
    try:
        labels = _read(labels_file())
    except FileNotFoundError:
        labels = {}
    except (OSError, ValueError):
        LOG.warning("cannot read access labels", exc_info=True)
        labels = {}
    try:
        written = path.stat().st_mtime
        state = _read(path)
        document = summarize(state, labels)
    except FileNotFoundError:
        return None, ["Access watch has not run on this host."]
    except (OSError, ValueError, KeyError, TypeError):
        LOG.warning("cannot read the access watch state", exc_info=True)
        return None, ["The access watch record could not be read."]
    problems = [
        f"The {SOURCE_NAMES.get(s, s)} log cannot be read." for s in state.get("broken", [])
    ]
    if (now or time.time()) - written > STALE_AFTER:
        # A fixed time, not an age, so that a closed popup stays closed.
        problems.insert(0, f"Collection has stopped: nothing recorded since {_when(written)}.")
    return document, problems


@bp.get("/access")
def page():
    document, problems = load()
    response = make_response(render_template("access.html", access=document, problems=problems))
    response.headers["Cache-Control"] = "no-store"
    return response

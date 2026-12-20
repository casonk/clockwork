"""The /search page: one semantic query over the intake mail index and OCR'd scans.

Clockwork holds no mail or scan data and no vectors. Each query runs the ``intake search --json``
command of the sibling intake checkout (local embedding model, read-only) and passes its result
on. The command is named by ``CLOCKWORK_INTAKE_COMMAND`` or ``[paths] intake_command`` in
``config/integrations.local.toml`` (see ``web/integrations.py``); when neither is set the page says
so. The query is a single argument after ``--`` (never a shell string), so it cannot be read as an
option.

The route only reads: it cannot sync, embed, move or label anything.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
from pathlib import Path

from flask import Blueprint, Response, render_template, request

try:
    from web import integrations
except ModuleNotFoundError:
    import integrations

bp = Blueprint("semantic_search", __name__)

SOURCES = ("mail", "ocr")
MAX_QUERY = 300
MAX_LIMIT = 50
TIMEOUT_SECONDS = 120  # the first query after a cold start loads the embedding model
# The vector store is a single-process file, so queries are served one at a time.
_ONE_AT_A_TIME = threading.Lock()
FIELDS = ("source", "score", "date", "label", "where", "gone", "excerpt", "url")


def command() -> Path | None:
    """The intake executable, from the environment or the local integrations file."""
    configured = integrations.configured_path("intake_command", "CLOCKWORK_INTAKE_COMMAND")
    if configured is not None:
        return configured if configured.is_file() and os.access(configured, os.X_OK) else None
    found = shutil.which("intake")
    return Path(found) if found else None


def _json(status: int, body: dict) -> Response:
    return Response(
        json.dumps(body),
        status=status,
        mimetype="application/json",
        headers={"Cache-Control": "no-store"},
    )


def clean(document: dict) -> dict:
    """Only the fields the page shows, so nothing else the command printed is passed on."""
    results = []
    for row in document.get("results", []):
        if not isinstance(row, dict):
            continue
        shown = {key: row.get(key) for key in FIELDS}
        # A link is only ever followed to a secure address, never a script or local file.
        if not str(shown["url"] or "").startswith("https://"):
            shown["url"] = ""
        results.append(shown)
    skipped = document.get("skipped") if isinstance(document.get("skipped"), dict) else {}
    return {"results": results, "skipped": {str(k): str(v)[:300] for k, v in skipped.items()}}


@bp.get("/search")
def page():
    return render_template("search.html")


@bp.get("/api/search")
def api():
    query = " ".join(request.args.get("q", "").split())
    if not query:
        return _json(400, {"error": "type something to search for"})
    if len(query) > MAX_QUERY:
        return _json(400, {"error": f"keep the query under {MAX_QUERY} characters"})
    raw_limit = request.args.get("limit", "10")
    if not raw_limit.isdigit() or not 1 <= int(raw_limit) <= MAX_LIMIT:
        return _json(400, {"error": f"limit must be 1 to {MAX_LIMIT}"})
    sources = [s for s in request.args.getlist("source") if s]
    if any(s not in SOURCES for s in sources):
        return _json(400, {"error": "source must be mail or ocr"})
    exe = command()
    if exe is None:
        return _json(503, {"error": "the intake command is not set up (see integrations)"})
    argv = [str(exe), "search", "--json", "--limit", raw_limit]
    for source in dict.fromkeys(sources):
        argv += ["--source", source]
    if request.args.get("live_only") in {"1", "true", "on"}:
        argv.append("--live-only")
    argv += ["--", query]
    if not _ONE_AT_A_TIME.acquire(timeout=TIMEOUT_SECONDS):
        return _json(503, {"error": "another search is running; try again"})
    try:
        done = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return _json(504, {"error": "the search timed out"})
    except OSError:
        return _json(502, {"error": "the intake command could not be run"})
    finally:
        _ONE_AT_A_TIME.release()
    if done.returncode != 0:
        reason = (done.stderr.strip().splitlines() or ["the search failed"])[-1]
        return _json(502, {"error": reason[:300]})
    try:
        return _json(200, clean(json.loads(done.stdout)))
    except (json.JSONDecodeError, AttributeError):
        return _json(502, {"error": "the search returned something unreadable"})

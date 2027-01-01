"""The /files page: browse this machine, choose which folders search indexes, and open files.

The rules live in intake (``intake library browse|mark``): what may be listed, what is excluded and
which types may be opened. This module passes requests on and serves the bytes of a file intake
listed. A file address is a short-lived token signed here over a path intake returned, so the
page cannot be asked for any other path. Uploads, new folders, renames, moves and the trash are
intake's too (only inside its writable folders, never a permanent delete); they need the CSRF token.
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import threading
from pathlib import Path

from flask import Blueprint, Response, abort, current_app, render_template, request, send_file
from itsdangerous import BadData, URLSafeTimedSerializer

try:
    from web import semantic_search as search
except ModuleNotFoundError:
    import semantic_search as search

bp = Blueprint("files_browser", __name__)

LINK_SECONDS = 6 * 3600
MARKS = ("include", "exclude", "clear")
MAX_UPLOAD = 2_000_000_000
# action -> the request fields that become its arguments, in order
ACTIONS = {
    "mkdir": ("path", "name"),
    "rename": ("path", "name"),
    "move": ("path", "folder"),
    "trash": ("path",),
    "restore": ("id",),
}
_PREVIEWS = threading.BoundedSemaphore(2)  # the extractor sandbox is small
_thumbs: dict[tuple[str, int], str] = {}
# Sent with the type the browser should use; anything else is offered as a download.
INLINE = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".heic": "image/heic",
    ".heif": "image/heif",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".mov": "video/quicktime",
    ".pdf": "application/pdf",
    # Text is never rendered as a page, whatever it claims to be.
    **dict.fromkeys((".txt", ".md", ".tex", ".csv", ".html", ".htm"), "text/plain; charset=utf-8"),
}


def _signer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(current_app.secret_key, salt="files-browser")


def link(path: str) -> str:
    return "/files/open?t=" + _signer().dumps(path)


def thumb_link(path: str) -> str:
    return "/files/thumb?t=" + _signer().dumps(path)


def _signed_file() -> Path:
    try:
        path = Path(_signer().loads(request.args.get("t", ""), max_age=LINK_SECONDS))
    except BadData:
        abort(404)
    # The path was real when it was listed; refuse it if a link has been swapped in since.
    if os.path.realpath(path) != str(path) or not path.is_file():
        abort(404)
    return path


def _exe():
    exe = search.command()
    if exe is None:
        abort(search._json(503, {"error": "the intake command is not set up (see integrations)"}))
    return str(exe)


def _require_token() -> None:
    """Changing what gets indexed needs the token itself, not only a same-origin header."""
    sent = request.headers.get("X-CSRF-Token", "")
    from flask import session  # noqa: PLC0415

    if not sent or sent != session.get("_csrf_token"):
        abort(search._json(403, {"error": "reload the page and try again"}))


def _clean_listing(document: dict) -> dict:
    def folder(row: dict) -> dict:
        return {key: str(row.get(key, "")) for key in ("name", "path", "mark", "state")}

    files = [
        {
            "name": str(row["name"]),
            "path": str(row["path"]),
            "thumb": thumb_link(str(row["path"])) if row["type"] in ("image", "video") else "",
            "type": str(row["type"]),
            "size": int(row["size"]),
            "date": str(row["date"]),
            "url": link(str(row["path"])),
        }
        for row in document["files"]
    ]
    parent = document.get("parent")
    return {
        "writable": bool(document.get("writable")),
        "path": str(document.get("path", "")),
        "parent": None if parent is None else str(parent),
        "mark": str(document.get("mark", "")),
        "state": str(document.get("state", "")),
        "folders": [folder(row) for row in document["folders"]],
        "files": files,
        "total": int(document.get("total", 0)),
        "offset": int(document.get("offset", 0)),
    }


@bp.get("/files")
def page():
    return render_template("files.html")


@bp.get("/api/files")
def listing():
    path = request.args.get("path", "")
    offset = request.args.get("offset", "0")
    if len(path) > 4096 or "\0" in path or not offset.isdigit():
        return search._json(400, {"error": "that is not a folder I can open"})
    return search.run([_exe(), "library", "browse", "--offset", offset, "--", path], _clean_listing)


@bp.post("/api/files/mark")
def mark():
    _require_token()
    body = request.get_json(silent=True) or {}
    path, choice = str(body.get("path", "")), body.get("mark")
    if not path or len(path) > 4096 or "\0" in path or choice not in MARKS:
        return search._json(400, {"error": "that is not a folder choice"})
    return search.run(
        [_exe(), "library", "mark", choice, "--", path],
        lambda doc: {"ok": True, "forgotten": int(doc.get("forgotten", 0))},
    )


@bp.get("/api/files/status")
def status():
    return search.run(
        [_exe(), "library", "status"],
        lambda doc: {
            "running": bool(doc.get("running")),
            "message": str(doc.get("message", ""))[:300],
            "phase": str(doc.get("phase", "")),
            "updated": str(doc.get("updated", "")),
        },
    )


@bp.post("/api/files/index")
def index():
    """Start a run in the background; intake's own lock stops a second one."""
    _require_token()
    try:
        started = subprocess.Popen(
            [_exe(), "library", "index"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        return search._json(502, {"error": "the intake command could not be run"})
    current_app.extensions["files_index"] = started  # kept so it is reaped on the next poll
    return search._json(202, {"ok": True})


@bp.get("/files/open")
def open_file() -> Response:
    path = _signed_file()
    kind = INLINE.get(path.suffix.lower())
    reply = send_file(
        path,
        mimetype=kind or "application/octet-stream",
        as_attachment=kind is None,
        download_name=path.name,
        conditional=True,
        max_age=0,
    )
    reply.headers["Cache-Control"] = "private, no-store"
    reply.headers["X-Content-Type-Options"] = "nosniff"
    if kind != "application/pdf":  # a sandbox would stop the browser's PDF viewer
        reply.headers["Content-Security-Policy"] = (
            "default-src 'none'; img-src 'self'; media-src 'self'; style-src 'unsafe-inline'; sandbox"
        )
    return reply


@bp.get("/files/thumb")
def thumb() -> Response:
    """A small preview, made (and cached) by intake; the original is never decoded here."""
    path = _signed_file()
    key = (str(path), path.stat().st_mtime_ns)
    made = _thumbs.get(key, "")
    if not os.path.isfile(made):
        with _PREVIEWS:
            try:
                done = subprocess.run(
                    [_exe(), "library", "thumb", "--", str(path)],
                    capture_output=True,
                    text=True,
                    timeout=search.TIMEOUT_SECONDS,
                    check=False,
                )
                made = json.loads(done.stdout)["thumb"]
            except (subprocess.TimeoutExpired, OSError, ValueError, KeyError, TypeError):
                abort(404)
        _thumbs[key] = made
    reply = send_file(made, mimetype="image/jpeg", max_age=0)
    reply.headers["Cache-Control"] = "private, max-age=3600"
    reply.headers["X-Content-Type-Options"] = "nosniff"
    return reply


@bp.post("/api/files/action")
def action():
    _require_token()
    body = request.get_json(silent=True) or {}
    name = body.get("action")
    if name not in ACTIONS:
        return search._json(400, {"error": "that is not something I can do"})
    values = [str(body.get(field, "")) for field in ACTIONS[name]]
    if not all(values) or any(len(v) > 4096 or "\0" in v for v in values):
        return search._json(400, {"error": "something is missing"})
    return search.run([_exe(), "library", name, "--", *values], lambda doc: {"ok": True})


@bp.post("/api/files/upload")
def upload():
    _require_token()
    if (request.content_length or 0) > MAX_UPLOAD:
        return search._json(413, {"error": "that file is too large to upload here"})
    folder = request.form.get("path", "")
    sent = request.files.get("file")
    if not folder or sent is None or not sent.filename or "\0" in folder + sent.filename:
        return search._json(400, {"error": "choose a file and a folder"})
    with tempfile.TemporaryDirectory() as temp:
        held = os.path.join(temp, "upload")
        sent.save(held)
        argv = [_exe(), "library", "put", "--", held, folder, sent.filename]
        return search.run(argv, lambda doc: {"ok": True})


@bp.get("/api/files/trash")
def trash():
    return search.run(
        [_exe(), "library", "trashed"],
        lambda doc: {
            "items": [
                {key: str(row.get(key, "")) for key in ("id", "from", "when")}
                for row in doc["items"]
            ]
        },
    )

"""The /files page passes choices to intake and only serves files intake listed."""

from __future__ import annotations

import io
import json
import subprocess

import pytest

from web import app as web_app
from web import files_browser


@pytest.fixture()
def client(tmp_path, monkeypatch):
    exe = tmp_path / "intake"
    exe.write_text("#!/bin/sh\n")
    exe.chmod(0o755)
    monkeypatch.setenv("CLOCKWORK_INTAKE_COMMAND", str(exe))
    return web_app.app.test_client()


def token(client) -> str:
    client.get("/files")
    with client.session_transaction() as session:
        return session["_csrf_token"]


def answer(monkeypatch, document) -> list:
    seen = []

    def run(argv, **kwargs):
        seen.append(argv[1:])
        return subprocess.CompletedProcess(argv, 0, json.dumps(document), "")

    monkeypatch.setattr(subprocess, "run", run)
    return seen


def listed(client, monkeypatch, path) -> str:
    row = {"name": path.name, "path": str(path), "type": "text", "size": 1, "date": "2026-01-01"}
    answer(monkeypatch, {"folders": [], "files": [row], "parent": "", "path": str(path.parent)})
    return client.get("/api/files").get_json()["files"][0]["url"]


def test_a_listed_file_opens_as_plain_text(client, monkeypatch, tmp_path) -> None:
    page = tmp_path / "page.html"
    page.write_text("<script>alert(1)</script>")
    reply = client.get(listed(client, monkeypatch, page))
    assert reply.status_code == 200 and reply.mimetype == "text/plain"
    assert "sandbox" in reply.headers["Content-Security-Policy"]
    reply.close()


def test_other_paths_and_swapped_links_are_not_served(client, monkeypatch, tmp_path) -> None:
    note = tmp_path / "note.md"
    note.write_text("x")
    url = listed(client, monkeypatch, note)
    assert client.get("/files/open?t=/etc/passwd").status_code == 404
    assert client.get(url + "x").status_code == 404
    note.unlink()
    note.symlink_to("/etc/passwd")
    assert client.get(url).status_code == 404


def test_choosing_a_folder_needs_the_token(client, monkeypatch) -> None:
    seen = answer(monkeypatch, {"ok": True, "forgotten": 2})
    body = {"path": "/mnt/x", "mark": "include"}
    headers = {"Sec-Fetch-Site": "same-origin"}
    assert client.post("/api/files/mark", json=body, headers=headers).status_code == 403
    reply = client.post("/api/files/mark", json=body, headers={"X-CSRF-Token": token(client)})
    assert reply.get_json() == {"ok": True, "forgotten": 2}
    assert seen == [["library", "mark", "include", "--", "/mnt/x"]]


def test_index_now_starts_one_background_run(client, monkeypatch) -> None:
    seen = []
    monkeypatch.setattr(files_browser.subprocess, "Popen", lambda argv, **kw: seen.append(argv[1:]))
    reply = client.post("/api/files/index", headers={"X-CSRF-Token": token(client)})
    assert reply.status_code == 202 and seen == [["library", "index"]]


def test_changes_need_the_token_and_pass_values_after_double_dash(client, monkeypatch) -> None:
    seen = answer(monkeypatch, {"ok": True})
    body = {"action": "rename", "path": "/mnt/x", "name": "-y"}
    assert client.post("/api/files/action", json=body).status_code == 403
    headers = {"X-CSRF-Token": token(client)}
    assert client.post("/api/files/action", json=body, headers=headers).status_code == 200
    assert seen == [["library", "rename", "--", "/mnt/x", "-y"]]
    bad = client.post("/api/files/action", json={"action": "delete"}, headers=headers)
    assert bad.status_code == 400


def test_an_upload_is_handed_to_intake(client, monkeypatch) -> None:
    seen = answer(monkeypatch, {"ok": True})
    data = {"path": "/mnt/x", "file": (io.BytesIO(b"hi"), "a.md")}
    reply = client.post("/api/files/upload", data=data, headers={"X-CSRF-Token": token(client)})
    assert reply.status_code == 200
    assert seen[0][:3] == ["library", "put", "--"] and seen[0][-2:] == ["/mnt/x", "a.md"]

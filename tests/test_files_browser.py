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


CHANGES = [
    ("/api/files/mark", {"path": "/mnt/x", "mark": "sideways"}),
    ("/api/files/action", {"action": "rename", "path": "/mnt/x"}),
]


@pytest.mark.parametrize(("url", "body"), CHANGES)
def test_incomplete_choices_are_refused(client, url, body) -> None:
    headers = {"X-CSRF-Token": token(client)}
    assert client.post(url, json=body, headers=headers).status_code == 400


def test_bad_folders_and_uploads_are_refused(client, monkeypatch) -> None:
    headers = {"X-CSRF-Token": token(client)}
    assert client.get("/api/files?offset=-1").status_code == 400
    assert client.post("/api/files/upload", data={}, headers=headers).status_code == 400
    monkeypatch.setattr(files_browser, "MAX_UPLOAD", 1)
    big = {"path": "/mnt/x", "file": (io.BytesIO(b"too big"), "a.md")}
    assert client.post("/api/files/upload", data=big, headers=headers).status_code == 413


def test_without_intake_the_page_says_so(client, monkeypatch) -> None:
    monkeypatch.setattr(files_browser.search, "command", lambda: None)
    assert client.get("/api/files").status_code == 503


def test_status_and_trash_pass_on_only_known_fields(client, monkeypatch) -> None:
    answer(monkeypatch, {"running": True, "message": "Reading", "extra": "no"})
    assert client.get("/api/files/status").get_json() == {
        "running": True,
        "message": "Reading",
        "phase": "",
        "updated": "",
    }
    item = {"id": "a", "from": "/mnt/x/y", "when": "2026-01-01", "extra": "no"}
    answer(monkeypatch, {"items": [item]})
    assert client.get("/api/files/trash").get_json()["items"] == [
        {"id": "a", "from": "/mnt/x/y", "when": "2026-01-01"}
    ]


def test_a_listing_passes_on_only_known_folder_fields(client, monkeypatch) -> None:
    folder = {"name": "Pictures", "path": "/mnt/pictures", "mark": "include", "extra": "no"}
    answer(
        monkeypatch,
        {"folders": [folder], "files": [], "parent": None, "path": "", "total": 1},
    )

    shown = client.get("/api/files").get_json()["folders"]

    assert shown == [{"name": "Pictures", "path": "/mnt/pictures", "mark": "include", "state": ""}]


def test_a_failed_start_is_reported(client, monkeypatch) -> None:
    def refuse(argv, **kwargs):
        raise OSError("no")

    monkeypatch.setattr(files_browser.subprocess, "Popen", refuse)
    reply = client.post("/api/files/index", headers={"X-CSRF-Token": token(client)})
    assert reply.status_code == 502


def test_a_preview_is_made_once_and_failure_is_not_found(client, monkeypatch, tmp_path) -> None:
    photo, small = tmp_path / "a.jpg", tmp_path / "small.jpg"
    photo.write_bytes(b"x")
    small.write_bytes(b"jpeg")
    row = {"name": "a.jpg", "path": str(photo), "type": "image", "size": 1, "date": "2026-01-01"}
    answer(monkeypatch, {"folders": [], "files": [row], "parent": "", "path": str(tmp_path)})
    url = client.get("/api/files").get_json()["files"][0]["thumb"]

    files_browser._thumbs.clear()
    answer(monkeypatch, {})
    assert client.get(url).status_code == 404

    seen = answer(monkeypatch, {"thumb": str(small)})
    for _ in range(2):
        reply = client.get(url)
        assert reply.status_code == 200 and reply.data == b"jpeg"
        reply.close()
    assert len(seen) == 1


def test_a_photo_in_search_gets_signed_addresses_and_no_path(client, monkeypatch) -> None:
    hit = {"source": "files", "id": "1", "score": 1, "label": "a.jpg", "path": "/mnt/x/a.jpg"}
    answer(monkeypatch, {"results": [hit]})
    shown = client.get("/api/search?q=a&source=files").get_json()["results"][0]
    assert shown["thumb"].startswith("/files/thumb?t=") and "path" not in shown

    record = {"source": "files", "id": "1", "meta": [], "path": "/mnt/x/a.jpg", "notes": []}
    answer(monkeypatch, record)
    item = client.get("/api/search/item?source=files&id=1").get_json()
    assert item["view"].startswith("/files/open?t=")

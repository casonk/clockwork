"""The /search page runs one read-only command and passes on only the fields it shows."""

from __future__ import annotations

import json
import subprocess

import pytest

from web import app as web_app
from web import semantic_search


@pytest.fixture()
def client(tmp_path, monkeypatch):
    exe = tmp_path / "intake"
    exe.write_text("#!/bin/sh\n")
    exe.chmod(0o755)
    monkeypatch.setenv("CLOCKWORK_INTAKE_COMMAND", str(exe))
    return web_app.app.test_client()


def completed(stdout="", returncode=0, stderr=""):
    return subprocess.CompletedProcess([], returncode, stdout, stderr)


DOC = {
    "query": "tuition",
    "results": [
        {
            "source": "mail",
            "score": 0.9,
            "date": "2026-02-01",
            "label": "bursar | Tuition reminder",
            "where": "needs",
            "gone": True,
            "excerpt": "tuition due",
            "url": "https://mail.google.com/mail/u/0/#all/abc",
            "secret": "must not pass",
        },
        {"source": "letters", "score": 0.5, "label": "x", "url": "javascript:alert(1)"},
        {"source": "receipts", "score": 0.4, "label": "y", "url": "file:///etc/passwd"},
    ],
    "skipped": {"ocr": "Nothing embedded yet"},
    "extra": 1,
}


def test_the_page_renders_with_the_site_bar(client) -> None:
    reply = client.get("/search")
    assert reply.status_code == 200
    assert b"Search" in reply.data and b"cw-site-nav" in reply.data


def test_a_query_runs_the_command_with_the_query_after_double_dash(client, monkeypatch) -> None:
    seen = {}

    def fake_run(argv, **kwargs):
        seen["argv"], seen["kwargs"] = argv, kwargs
        return completed(json.dumps(DOC))

    monkeypatch.setattr(semantic_search.subprocess, "run", fake_run)
    reply = client.get("/api/search?q=--help&limit=5&source=mail&live_only=1")
    body = reply.get_json()
    argv = seen["argv"]
    assert reply.status_code == 200 and reply.headers["Cache-Control"] == "no-store"
    assert argv[1:4] == ["search", "--json", "--limit"] and argv[-2:] == ["--", "--help"]
    assert "--live-only" in argv and argv[argv.index("--source") + 1] == "mail"
    assert seen["kwargs"].get("shell") is None and seen["kwargs"]["timeout"] > 0
    assert body["results"][0]["gone"] is True and body["skipped"] == DOC["skipped"]
    assert "secret" not in body["results"][0] and "extra" not in body
    urls = [r["url"] for r in body["results"]]
    assert urls == ["https://mail.google.com/mail/u/0/#all/abc", "", ""]  # only https links pass


@pytest.mark.parametrize(
    "query",
    [
        "",
        "q=%20%20",
        "q=" + "x" * 301,
        "q=a&limit=0",
        "q=a&limit=51",
        "q=a&limit=x",
        "q=a&source=sql",
    ],
)
def test_bad_input_is_refused_before_anything_runs(client, monkeypatch, query) -> None:
    monkeypatch.setattr(
        semantic_search.subprocess, "run", lambda *a, **k: pytest.fail("must not run")
    )
    assert client.get("/api/search?" + (query if "=" in query else "q=" + query)).status_code == 400


def test_failures_become_a_plain_message(client, monkeypatch) -> None:
    monkeypatch.setattr(
        semantic_search.subprocess,
        "run",
        lambda *a, **k: completed(returncode=1, stderr="noise\nNothing embedded yet"),
    )
    reply = client.get("/api/search?q=milk")
    assert reply.status_code == 502 and reply.get_json() == {"error": "Nothing embedded yet"}
    monkeypatch.setattr(semantic_search.subprocess, "run", lambda *a, **k: completed("not json"))
    assert client.get("/api/search?q=milk").status_code == 502

    def timeout(*a, **k):
        raise subprocess.TimeoutExpired("intake", 1)

    monkeypatch.setattr(semantic_search.subprocess, "run", timeout)
    assert client.get("/api/search?q=milk").status_code == 504


def test_an_unset_command_says_so(monkeypatch) -> None:
    monkeypatch.delenv("CLOCKWORK_INTAKE_COMMAND", raising=False)
    monkeypatch.setattr(semantic_search.integrations, "_local_table", lambda: {})
    monkeypatch.setattr(semantic_search.shutil, "which", lambda name: None)
    reply = web_app.app.test_client().get("/api/search?q=milk")
    assert reply.status_code == 503 and "not set up" in reply.get_json()["error"]

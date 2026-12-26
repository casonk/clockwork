"""The /search page runs one read-only command and passes on only the fields it shows."""

from __future__ import annotations

import json
import subprocess
import sys
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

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


ITEM = {
    "source": "mail",
    "id": "123",
    "title": "Tuition reminder",
    "meta": [["From", "Ann <a@x.com>"], ["bad"], ["Date", "2026-02-01"]],
    "text": "the full body",
    "text_origin": "mailbox",
    "translation": "",
    "url": "javascript:alert(1)",
    "notes": ["a note"],
    "secret": "must not pass",
}


def test_a_record_opens_through_intake_show_with_only_the_viewer_fields(
    client, monkeypatch
) -> None:
    seen = {}

    def fake_run(argv, **kwargs):
        seen["argv"] = argv
        return completed(json.dumps(ITEM))

    monkeypatch.setattr(semantic_search.subprocess, "run", fake_run)
    reply = client.get("/api/search/item?source=mail&id=123")
    body = reply.get_json()
    assert reply.status_code == 200 and seen["argv"][1:] == ["show", "--json", "mail", "123"]
    assert body["meta"] == [["From", "Ann <a@x.com>"], ["Date", "2026-02-01"]]
    assert body["url"] == "" and "secret" not in body and body["text"] == "the full body"


@pytest.mark.parametrize(
    "query",
    [
        "source=mail&id=abc",
        "source=mail&id=1;rm",
        "source=mail&id=",
        "source=sql&id=1",
        "source=mail",
        "source=--help&id=1",
        "source=mail&id=" + "9" * 31,
    ],
)
def test_a_record_that_is_not_an_id_is_refused_before_anything_runs(
    client, monkeypatch, query
) -> None:
    monkeypatch.setattr(
        semantic_search.subprocess, "run", lambda *a, **k: pytest.fail("must not run")
    )
    assert client.get("/api/search/item?" + query).status_code == 400


def test_item_failures_become_a_plain_message(client, monkeypatch) -> None:
    monkeypatch.setattr(
        semantic_search.subprocess,
        "run",
        lambda *a, **k: completed(returncode=1, stderr="That message is not in the mail index"),
    )
    reply = client.get("/api/search/item?source=mail&id=5")
    assert reply.status_code == 502 and "not in the mail index" in reply.get_json()["error"]


def test_the_viewer_page_and_the_sort_control_render(client) -> None:
    assert b"Back to results" in client.get("/search/item?source=mail&id=1").data
    page = client.get("/search").data
    assert b'id="sort"' in page and b"Newest first" in page and b"Oldest first" in page


def test_the_viewer_names_a_locally_saved_body(client) -> None:
    assert b"Full message, saved locally" in client.get("/search/item?source=mail&id=1").data


def test_a_second_search_gives_up_while_one_holds_the_index(client, monkeypatch) -> None:
    class Held:
        def acquire(self, timeout):
            return False

    monkeypatch.setattr(semantic_search, "_ONE_AT_A_TIME", Held())
    monkeypatch.setattr(
        semantic_search.subprocess, "run", lambda *a, **k: pytest.fail("must not run")
    )
    reply = client.get("/api/search?q=milk")
    assert reply.status_code == 503 and "another search" in reply.get_json()["error"]


def test_a_command_that_cannot_start_is_reported_and_frees_the_lock(client, monkeypatch) -> None:
    def broken(*a, **k):
        raise PermissionError("no")

    monkeypatch.setattr(semantic_search.subprocess, "run", broken)
    # Twice: the second call would hang or answer 503 if the first had kept the lock.
    for _ in range(2):
        reply = client.get("/api/search?q=milk")
        assert reply.status_code == 502 and "could not be run" in reply.get_json()["error"]


@pytest.mark.parametrize("name", ["app.py", "semantic_search.py"])
def test_the_web_modules_import_when_run_from_the_web_directory(monkeypatch, name) -> None:
    """``python web/app.py`` (how the service starts) has no ``web`` package to import from."""
    web_dir = Path(web_app.__file__).parent
    monkeypatch.setitem(sys.modules, "web", None)
    monkeypatch.syspath_prepend(str(web_dir))
    monkeypatch.setenv("CLOCKWORK_WEB_AUTOGENERATE_CRON", "0")
    spec = spec_from_file_location(f"flat_{name.removesuffix('.py')}", web_dir / name)
    module = module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    found = module.semantic_search if name == "app.py" else module
    assert found.integrations.__name__ == "integrations"
    if name == "semantic_search.py":
        monkeypatch.setitem(
            sys.modules, "files_browser", type("Files", (), {"link": staticmethod(str)})()
        )
        assert found._view({"source": "files", "path": "/mnt/picture.jpg"}) == "/mnt/picture.jpg"

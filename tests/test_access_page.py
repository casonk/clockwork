"""The /access page shows the access watch state and warns when collection fails."""

import json
import logging
import os
import time

from web import access
from web import app as web_app

NAME = "Wiring Harness phone Client 0123456789abcdef"
STATE = {
    "known": {f"web|{NAME}|10.0.0.2": {"first": 1.0, "last": 2.0, "count": 3}},
    "alerts": [{"t": 1.0, "text": "<b>new</b> web connection"}],
    "recent_failures": [
        {"t": float(t), "source": "ssh", "address": "203.0.113.7", "who": "bob"} for t in (1, 2)
    ],
}


def use(tmp_path, monkeypatch, state=None, labels=None):
    path = tmp_path / "state.json"
    if state is not None:
        path.write_text(state if isinstance(state, str) else json.dumps(state))
    monkeypatch.setenv("CLOCKWORK_ACCESS_STATE", str(path))
    monkeypatch.setenv("CLOCKWORK_ACCESS_LABELS", str(tmp_path / "labels.json"))
    if labels:
        (tmp_path / "labels.json").write_text(json.dumps(labels))
    return path


def test_page_lists_identities_alerts_and_grouped_failures(tmp_path, monkeypatch):
    use(tmp_path, monkeypatch, STATE)
    response = web_app.app.test_client().get("/access")
    body = response.get_data(as_text=True)
    assert response.status_code == 200 and response.headers["Cache-Control"] == "no-store"
    assert ">phone<" in body and "203.0.113.7" in body and 'id="popup"' not in body
    assert "&lt;b&gt;new&lt;/b&gt;" in body  # alert text holds log data; it must stay escaped
    document, problems = access.load()
    assert document["failures"][0]["count"] == 2 and problems == []


def test_labels_replace_names(tmp_path, monkeypatch):
    use(tmp_path, monkeypatch, STATE, labels={"0123456789abcdef": "My phone"})
    assert access.load()[0]["identities"][0]["name"] == "My phone"


def test_default_state_path_uses_xdg_state_home(tmp_path, monkeypatch):
    monkeypatch.delenv("CLOCKWORK_ACCESS_STATE", raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    assert access.state_file() == tmp_path / "wiring-harness" / "access-watch" / "state.json"


def test_display_name_masks_wireguard_peers_and_handles_missing_names():
    assert access.display_name("wireguard", "0123456789abcdef", {}) == "Peer 01234567…"
    assert access.display_name("ssh", "", {}) == "(no name)"


def test_invalid_labels_object_is_ignored_and_logged(tmp_path, monkeypatch, caplog):
    use(tmp_path, monkeypatch, STATE)
    (tmp_path / "labels.json").write_text("[]")

    with caplog.at_level(logging.WARNING, logger=access.__name__):
        document, problems = access.load()

    assert document["identities"][0]["name"] == "phone"
    assert problems == []
    assert "cannot read access labels" in caplog.text


def test_stale_and_unreadable_sources_raise_the_popup(tmp_path, monkeypatch):
    path = use(tmp_path, monkeypatch, {**STATE, "broken": ["ssh"]})
    old = time.time() - 3600
    os.utime(path, (old, old))
    body = web_app.app.test_client().get("/access").get_data(as_text=True)
    assert (
        'id="popup"' in body
        and "Collection has stopped" in body
        and "The SSH log cannot be read." in body
    )


def test_missing_and_corrupt_state_fail_soft(tmp_path, monkeypatch):
    use(tmp_path, monkeypatch)
    assert access.load() == (None, ["Access watch has not run on this host."])
    use(tmp_path, monkeypatch, "{not json")
    assert web_app.app.test_client().get("/access").status_code == 200
    assert access.load() == (None, ["The access watch record could not be read."])

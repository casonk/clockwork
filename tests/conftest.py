"""Keep the suite off the network and out of live list history.

The To Code add form would ask a local decision model to sort an item with a blank group or
repository; tests that exercise that path inject a fake client. Every list action also appends to a
history log, which by default is the checkout's own ``config/``."""

import os
import sys
from pathlib import Path

os.environ.setdefault("CLOCKWORK_TRIAGE", "0")

# Git exports these to hooks, and the pre-push hook runs this suite. A test that builds its own
# repository would otherwise act on this one: `git init` sets core.bare and `git add` replaces the index.
for _name in (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_COMMON_DIR",
    "GIT_OBJECT_DIRECTORY",
    "GIT_NAMESPACE",
    "GIT_PREFIX",
):
    os.environ.pop(_name, None)


import pytest  # noqa: E402

_WEB_APP = Path(__file__).resolve().parent.parent / "web" / "app.py"


@pytest.fixture(autouse=True)
def _isolated_list_history(tmp_path_factory, monkeypatch):
    """Point every ``*_HISTORY_FILE`` of each loaded copy of the web app at a temp directory."""
    directory = tmp_path_factory.mktemp("list-history")
    for module in list(sys.modules.values()):
        source = getattr(module, "__file__", None)
        if not source or Path(source) != _WEB_APP:
            continue
        for name in [n for n in vars(module) if n.endswith("_HISTORY_FILE")]:
            monkeypatch.setattr(module, name, directory / f"{name.lower()}.jsonl")


@pytest.fixture(autouse=True)
def _isolated_upscale_lists(tmp_path_factory, monkeypatch):
    """Keep render requests and failures out of the checkout, for each loaded copy of the upscaler.

    A test's request left in the live list once stopped every background render.
    """
    directory = tmp_path_factory.mktemp("upscale-lists")
    upscaler = _WEB_APP.parent / "upscale.py"
    for module in list(sys.modules.values()):
        source = getattr(module, "__file__", None)
        if source and Path(source) == upscaler:
            monkeypatch.setattr(module, "PRIORITY_FILE", directory / "priority.json")
            monkeypatch.setattr(module, "FAILED_FILE", directory / "failed.json")
            monkeypatch.setattr(module, "RETRY_FILE", directory / "retries.json")
            monkeypatch.setattr(module, "STALL_FILE", directory / "stall.json", raising=False)
            # Installed interpolation weights add background renders; tests opt in.
            monkeypatch.setattr(module, "MODEL_DIR", directory / "models")
            # Queue tests plan every title; the default of leaving 4K out is tested itself.
            monkeypatch.setattr(module, "BACKGROUND_4K", True)
            monkeypatch.setattr(module, "OVERFLOW_DIR", None)
            # A test's playback must not pause or steer the live renderer.
            monkeypatch.setattr(module, "PLAYBACK_FILE", directory / "playback")


@pytest.fixture(autouse=True)
def _isolated_portfolio_site(tmp_path_factory, monkeypatch):
    """Resolve the portfolio site from an empty store, never this machine's real one."""
    monkeypatch.setenv("PORTFOLIO_STORE", str(tmp_path_factory.mktemp("portfolio-store")))
    monkeypatch.delenv("PORTFOLIO_SITE_DIR", raising=False)
    monkeypatch.delenv("PORTFOLIO_ALLOWED_HOSTS", raising=False)


@pytest.fixture(autouse=True)
def _isolated_site_chrome(tmp_path_factory, monkeypatch):
    """Never publish the top bar into the directory the live sites read."""
    directory = tmp_path_factory.mktemp("site-chrome") / "absent"
    for module in list(sys.modules.values()):
        source = getattr(module, "__file__", None)
        if source and Path(source) == _WEB_APP.parent / "site_chrome.py":
            monkeypatch.setattr(module, "DEFAULT_CHROME_DIR", directory)

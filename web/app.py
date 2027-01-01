"""Clockwork Configuration Web UI."""

from __future__ import annotations

import contextlib
import copy
import csv
import datetime
import importlib
import json
import math
import os
import platform
import plistlib
import re
import secrets
import shutil
import sqlite3
import ssl
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import uuid
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import tomlkit
from flask import (
    Flask,
    abort,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)

from clockwork.manifest import load_manifest
from clockwork.render import (
    _LAUNCHD_ENV_LOADER,
    render_launchd_plist,
    resolve_launchd_label,
)

try:
    from web import (
        access,
        book_catalog,
        code_age,
        code_triage,
        files_browser,
        finances,
        grandmaster,
        home_cards,
        integrations,
        list_lookup,
        media_library,
        placeholders,
        providers,
        read_sources,
        release_sources,
        semantic_search,
        site_chrome,
        spotify_api,
        system_units,
        themes_admin,
        tradility_orders,
        watch_log,
        youtube_api,
    )
    from web import personal_library as personal_media
    from web.library_pages import library_pages
    from web.personal_library import personal_library
    from web.portfolio import site as portfolio_site
    from web.security import same_origin_host, session_secret, validate_remote_bind
    from web.status_helpers import (
        build_cron_status,
        build_repo_next_run_candidate,
        build_unit_status,
        parse_show_properties,
        select_next_run,
    )
except ModuleNotFoundError:
    import access
    import book_catalog
    import code_age
    import code_triage
    import files_browser
    import finances
    import grandmaster
    import home_cards
    import integrations
    import list_lookup
    import media_library
    import personal_library as personal_media
    import placeholders
    import providers
    import read_sources
    import release_sources
    import semantic_search
    import site_chrome
    import spotify_api
    import system_units
    import themes_admin
    import tradility_orders
    import watch_log
    import youtube_api
    from library_pages import library_pages
    from personal_library import personal_library
    from portfolio import site as portfolio_site
    from security import same_origin_host, session_secret, validate_remote_bind
    from status_helpers import (
        build_cron_status,
        build_repo_next_run_candidate,
        build_unit_status,
        parse_show_properties,
        select_next_run,
    )

BASE_DIR = Path(__file__).parent.parent
EXAMPLES_DIR = BASE_DIR / "examples"
STATE_FILE = BASE_DIR / "config" / "web-state.json"
GROCERIES_FILE = Path(
    os.environ.get("CLOCKWORK_GROCERIES_FILE", BASE_DIR / "config" / "groceries.json")
)
WIRING_HARNESS_DIR = Path(
    os.environ.get("CLOCKWORK_WIRING_HARNESS_DIR", BASE_DIR.parent / "wiring-harness")
)
INTAKE_DB = Path(
    os.environ.get("CLOCKWORK_INTAKE_DB", BASE_DIR.parent / "intake" / "data" / "intake.db")
)
GROCERY_RULES_FILE = Path(
    os.environ.get("CLOCKWORK_GROCERY_RULES_FILE", BASE_DIR / "config" / "grocery-rules.json")
)
SHOPPING_FILE = Path(
    os.environ.get("CLOCKWORK_SHOPPING_FILE", BASE_DIR / "config" / "shopping.json")
)
SHOPPING_RULES_FILE = Path(
    os.environ.get("CLOCKWORK_SHOPPING_RULES_FILE", BASE_DIR / "config" / "shopping-rules.json")
)
# The real holdings pipeline lives in a private repository, so its path is set
# per-machine via CLOCKWORK_HOLDINGS_FILE rather than named here (this repo is
# public). The tracked default is a neutral placeholder; when the env var is
# unset the endpoint simply reports the file missing.
HOLDINGS_AGGREGATE_FILE = Path(
    os.environ.get(
        "CLOCKWORK_HOLDINGS_FILE",
        BASE_DIR.parent.parent
        / "holdings-source"
        / "exports"
        / "invest"
        / "holdings-aggregate.json",
    )
)
# Sector/industry per ticker (symbol, sector, industry columns). Defaults to the
# classification export beside the holdings export; override per machine.
INVEST_CLASSIFICATIONS_FILE = Path(
    os.environ.get(
        "CLOCKWORK_CLASSIFICATIONS_FILE",
        HOLDINGS_AGGREGATE_FILE.parents[2]
        / "scripts"
        / "invest"
        / "cs"
        / "security_classifications.local.csv",
    )
)
TRADILITY_ANALYSIS_FILE = Path(
    os.environ.get(
        "CLOCKWORK_TRADILITY_FILE",
        BASE_DIR.parent / "tradility" / "exports" / "tradility-analysis.json",
    )
)
TRADILITY_REFRESH_UNIT = os.environ.get(
    "CLOCKWORK_TRADILITY_REFRESH_UNIT", "tradility-refresh.service"
).strip()
TRADILITY_STALE_HOURS = max(1, int(os.environ.get("CLOCKWORK_TRADILITY_STALE_HOURS", "72")))
TRADILITY_WEB_URL = os.environ.get("CLOCKWORK_TRADILITY_WEB_URL", "").strip()
_OLLAMA_BASE = os.environ.get("CREW_CHIEF_URL", "http://localhost:11434")
_OLLAMA_MODEL = os.environ.get("CLOCKWORK_GROCERY_MODEL", "qwen2.5-coder:7b")
_SUGGEST_MODEL = os.environ.get("CLOCKWORK_SUGGEST_MODEL", _OLLAMA_MODEL)


def _default_lookup_region() -> str:
    """The configured store region; a typo falls back to the default, not a dead web UI."""
    try:
        return list_lookup.normalize_region(os.environ.get("CLOCKWORK_LOOKUP_REGION"))
    except ValueError as exc:
        print(f"clockwork: {exc}; using {list_lookup.DEFAULT_REGION}", file=sys.stderr)
        return list_lookup.DEFAULT_REGION


_LIST_LOOKUPS = list_lookup.AutomaticListLookup(
    region=_default_lookup_region(),
    network_enabled=os.environ.get("CLOCKWORK_LIST_LOOKUP_NETWORK", "1") != "0",
    cache_seconds=max(60, int(os.environ.get("CLOCKWORK_LIST_LOOKUP_CACHE_SECONDS", "21600"))),
)
WATCH_DIR = Path(os.environ.get("CLOCKWORK_WATCH_DIR", "/mnt/16tb-sata/watch"))
# Additional dirs to scan for library check (e.g. Magneto/Transmission download dir).
# Colon-separated. Defaults to the Magneto default download location.
_EXTRA_WATCH_DIRS: list[Path] = [
    Path(d)
    for d in os.environ.get("CLOCKWORK_TORRENT_DIRS", "/srv/snowbridge/share/torrents").split(":")
    if d.strip()
]
# Destinations for sort-downloads. All default to WATCH_DIR so the feature
# works out of the box; set env vars to route content types to separate dirs.
_MOVIE_DIR = Path(os.environ.get("CLOCKWORK_MOVIE_DIR", str(WATCH_DIR)))
_TV_DIR = Path(os.environ.get("CLOCKWORK_TV_DIR", str(WATCH_DIR)))
_ANIME_DIR = Path(os.environ.get("CLOCKWORK_ANIME_DIR", str(WATCH_DIR)))
MAGNETO_URL = os.environ.get("CLOCKWORK_MAGNETO_URL", "http://127.0.0.1:5400")
MAGNETO_HOSTS_FILE = os.environ.get("CLOCKWORK_MAGNETO_HOSTS_FILE", "").strip()
MAGNETO_MTLS_CA_FILE = os.environ.get("CLOCKWORK_MAGNETO_MTLS_CA_FILE", "").strip()
MAGNETO_MTLS_CLIENT_CERT = os.environ.get("CLOCKWORK_MAGNETO_MTLS_CLIENT_CERT", "").strip()
MAGNETO_MTLS_CLIENT_KEY = os.environ.get("CLOCKWORK_MAGNETO_MTLS_CLIENT_KEY", "").strip()
GROCERIES_HISTORY_FILE = Path(
    os.environ.get(
        "CLOCKWORK_GROCERIES_HISTORY_FILE",
        BASE_DIR / "config" / "groceries-history.jsonl",
    )
)
SHOPPING_HISTORY_FILE = Path(
    os.environ.get(
        "CLOCKWORK_SHOPPING_HISTORY_FILE",
        BASE_DIR / "config" / "shopping-history.jsonl",
    )
)
TODO_FILE = Path(os.environ.get("CLOCKWORK_TODO_FILE", BASE_DIR / "config" / "todo.json"))
TODO_HISTORY_FILE = Path(
    os.environ.get("CLOCKWORK_TODO_HISTORY_FILE", BASE_DIR / "config" / "todo-history.jsonl")
)
WATCH_LIST_FILE = Path(
    os.environ.get("CLOCKWORK_WATCH_LIST_FILE", BASE_DIR / "config" / "to-watch.json")
)
WATCH_LIST_HISTORY_FILE = Path(
    os.environ.get(
        "CLOCKWORK_WATCH_LIST_HISTORY_FILE",
        BASE_DIR / "config" / "to-watch-history.jsonl",
    )
)
READ_LIST_FILE = Path(
    os.environ.get("CLOCKWORK_READ_LIST_FILE", BASE_DIR / "config" / "to-read.json")
)
READ_LIST_HISTORY_FILE = Path(
    os.environ.get(
        "CLOCKWORK_READ_LIST_HISTORY_FILE",
        BASE_DIR / "config" / "to-read-history.jsonl",
    )
)
LISTEN_LIST_FILE = Path(
    os.environ.get("CLOCKWORK_LISTEN_LIST_FILE", BASE_DIR / "config" / "to-listen.json")
)
LISTEN_LIST_HISTORY_FILE = Path(
    os.environ.get(
        "CLOCKWORK_LISTEN_LIST_HISTORY_FILE",
        BASE_DIR / "config" / "to-listen-history.jsonl",
    )
)
EAT_LIST_FILE = Path(os.environ.get("CLOCKWORK_EAT_LIST_FILE", BASE_DIR / "config" / "to-eat.json"))
EAT_LIST_HISTORY_FILE = Path(
    os.environ.get("CLOCKWORK_EAT_LIST_HISTORY_FILE", BASE_DIR / "config" / "to-eat-history.jsonl")
)
INVEST_LIST_FILE = Path(
    os.environ.get("CLOCKWORK_INVEST_LIST_FILE", BASE_DIR / "config" / "to-invest.json")
)
INVEST_LIST_HISTORY_FILE = Path(
    os.environ.get(
        "CLOCKWORK_INVEST_LIST_HISTORY_FILE",
        BASE_DIR / "config" / "to-invest-history.jsonl",
    )
)
CODE_LIST_FILE = Path(
    os.environ.get("CLOCKWORK_CODE_LIST_FILE", BASE_DIR / "config" / "to-code.json")
)
CODE_LIST_HISTORY_FILE = Path(
    os.environ.get(
        "CLOCKWORK_CODE_LIST_HISTORY_FILE",
        BASE_DIR / "config" / "to-code-history.jsonl",
    )
)


def _resolve_manifest_path(canonical_rel: str) -> Path:
    """Return *.local.toml if it exists alongside the canonical *.toml, else the canonical."""
    canonical = EXAMPLES_DIR / canonical_rel
    local = canonical.with_name(canonical.stem + ".local.toml")
    return local if local.exists() else canonical


def _journal_timestamp(line: str) -> str:
    return line[:25].strip()


def _systemd_timestamp_value(value: str) -> str:
    text = str(value or "").strip()
    if not text or text in {"0", "n/a", "[not set]"} or text.startswith("0 "):
        return ""
    return text


def _first_systemd_timestamp(*values: str) -> str:
    for value in values:
        text = _systemd_timestamp_value(value)
        if text:
            return text
    return ""


def _is_zero_error_summary(line: str) -> bool:
    low = line.lower()
    return "done:" in low and "0 error(s)" in low


def _journal_line_level(line: str) -> str:
    low = line.lower()
    if "warning" in low or "non-fatal" in low:
        return "warn"
    if _is_zero_error_summary(line) or "finished" in low or "succeeded" in low:
        return "ok"
    if "failed" in low or "error" in low:
        return "fail"
    if "start" in low:
        return "ok"
    return ""


def _journal_line_counts_as_success(line: str) -> bool:
    low = line.lower()
    return _is_zero_error_summary(line) or "finished" in low or "succeeded" in low


def _request_host_candidates() -> set[str]:
    """Return hostnames that legitimately represent this request.

    Flask sees the backend host when the app is behind Caddy, while browsers
    send Origin/Referer for the public proxy host.
    """
    candidates = {request.host}
    for header in ("X-Forwarded-Host", "X-Original-Host"):
        value = request.headers.get(header, "")
        if not value:
            continue
        candidates.add(value.split(",", 1)[0].strip())
    return {host for host in candidates if host}


app = Flask(
    __name__,
    template_folder=str(Path(__file__).parent / "templates"),
    static_folder=str(Path(__file__).parent / "static"),
)
app.secret_key, _secret_warning = session_secret(os.environ.get("CLOCKWORK_WEB_SECRET", ""))
if _secret_warning:
    print(f"clockwork-web: {_secret_warning}", file=sys.stderr)
app.register_blueprint(library_pages)
app.register_blueprint(personal_library)
app.register_blueprint(tradility_orders.bp)
app.register_blueprint(finances.bp)
app.register_blueprint(semantic_search.bp)
app.register_blueprint(access.bp)
app.register_blueprint(files_browser.bp)
app.config["TRADILITY_HOLDINGS_FILE_FN"] = lambda: HOLDINGS_AGGREGATE_FILE


def _csrf_token() -> str:
    token = session.get("_csrf_token", "")
    if not token:
        token = secrets.token_urlsafe(32)
        session["_csrf_token"] = token
    return token


def _has_valid_csrf_token() -> bool:
    expected = session.get("_csrf_token", "")
    provided = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token", "")
    return bool(expected and provided and secrets.compare_digest(expected, provided))


# Changes on every start of the web service, so a page left open across a deploy can tell that
# its scripts are out of date (see templates/_build_watch.html).
BUILD_ID = secrets.token_hex(4)


@app.context_processor
def _inject_csrf_token() -> dict[str, object]:
    return {"csrf_token": _csrf_token(), "build_id": BUILD_ID}


@app.get("/api/build")
def api_build():
    response = jsonify({"build": BUILD_ID})
    response.headers["Cache-Control"] = "no-store"
    return response


@app.context_processor
def _inject_nav_categories() -> dict[str, object]:
    return {"nav_categories": _load_nav_categories()}


@app.context_processor
def _inject_site_navigation() -> dict[str, object]:
    service_groups = _site_service_groups(_load_portal_groups())
    return {
        "site_menus": site_chrome.site_menus(themes_admin.labels(), service_groups),
    }


def _return_path(default: str = "/home") -> str:
    value = request.form.get("next", "").strip()
    if value.startswith("/") and not value.startswith("//"):
        return value
    return default


def _portfolio_site():
    """This site's portfolio settings (resolved per request so a new link or store entry is seen)."""
    return portfolio_site.resolve(BASE_DIR, vendored=Path(__file__).parent / "portfolio")


@app.before_request
def _refuse_unexpected_host() -> None:
    """DNS-rebinding guard: Host must be loopback or a name this site is registered under.

    Runs first and for every method. A page on an attacker's hostname that resolves to this
    machine sends that hostname as both Host and Origin, so the same-origin check below (which
    trusts the request's own host) cannot tell it from a real request, and the CSRF token is
    fetchable once it counts as same-origin.
    """
    if not _portfolio_site().host_allowed(request.host):
        abort(403, description="Unexpected Host header.")


@app.before_request
def _protect_state_changing_requests() -> None:
    """Reject cross-origin state-changing requests."""
    if request.method not in {"POST", "PUT", "PATCH", "DELETE"}:
        return
    if _has_valid_csrf_token():
        return
    # Tradility's routes can move money. As in the standalone application, they need the token
    # itself; a same-origin Origin, Referer or fetch-metadata header is not enough.
    if request.path.startswith("/api/tradility-"):
        abort(403, description="Missing or invalid CSRF token.")
    source = request.headers.get("Origin") or request.headers.get("Referer")
    if source and any(same_origin_host(source, host) for host in _request_host_candidates()):
        return
    # Safari and plain HTML form posts can omit Origin, and our proxy currently
    # strips Referer with Referrer-Policy: no-referrer. Accept explicit browser
    # same-origin fetch metadata as the fallback signal for real same-site posts.
    if not source and request.headers.get("Sec-Fetch-Site") == "same-origin":
        return
    abort(403, description="Cross-origin state-changing request blocked.")


# ---------------------------------------------------------------------------
# State helpers
# ---------------------------------------------------------------------------


def load_state() -> dict:
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text())
    return {"repos": {}, "jobs": {}, "global_target": "systemd"}


def save_state(state: dict) -> None:
    STATE_FILE.write_text(json.dumps(state, indent=2))


def repo_enabled(state: dict, repo: str) -> bool:
    return state.get("repos", {}).get(repo, {}).get("enabled", True)


def job_enabled(state: dict, manifest_rel: str, job_name: str) -> bool:
    return state.get("jobs", {}).get(f"{manifest_rel}:{job_name}", {}).get("enabled", True)


def global_target(state: dict) -> str:
    return state.get("global_target", "systemd")


def job_target(state: dict, manifest_rel: str, job_name: str) -> str:
    """Return 'systemd' or 'cron' preference for this job."""
    return (
        state.get("jobs", {})
        .get(f"{manifest_rel}:{job_name}", {})
        .get("target", global_target(state))
    )


# ---------------------------------------------------------------------------
# Cron auto-generation helpers
# ---------------------------------------------------------------------------

_DOW = {
    "Mon": "1",
    "Tue": "2",
    "Wed": "3",
    "Thu": "4",
    "Fri": "5",
    "Sat": "6",
    "Sun": "0",
}


def _calendar_to_cron(on_calendar: str) -> tuple[str, str]:
    """Convert a systemd OnCalendar value to a 5-field cron expression.

    Returns (cron_expression, comment_hint).
    Handles: ``*-*-* HH:MM[:SS]`` and ``DOW *-*-* HH:MM[:SS]``.
    """
    s = on_calendar.strip()
    dow = "*"
    m = re.match(r"^(Mon|Tue|Wed|Thu|Fri|Sat|Sun)\s+", s, re.IGNORECASE)
    if m:
        dow = _DOW[m.group(1).capitalize()]
        s = s[m.end() :]
    m2 = re.match(r"^\*-\*-\*\s+(\d{1,2}):(\d{2})(?::\d{2})?$", s)
    if m2:
        hour, minute = int(m2.group(1)), int(m2.group(2))
        return f"{minute} {hour} * * {dow}", on_calendar.strip()
    raise ValueError(f"Unrecognised OnCalendar: {on_calendar!r}")


def _interval_to_cron(on_unit_active_sec: str) -> tuple[str, str]:
    """Convert a systemd interval duration to a cron expression (best effort)."""
    s = on_unit_active_sec.strip().lower()
    m = re.match(r"^(\d+)\s*([smhd])", s)
    if not m:
        raise ValueError(f"Cannot parse interval: {on_unit_active_sec!r}")
    val, unit = int(m.group(1)), m.group(2)
    if unit == "s":
        return "* * * * *", f"every {val}s (cron resolution: every minute)"
    if unit == "m":
        return ("* * * * *" if val == 1 else f"*/{val} * * * *"), f"every {val}m"
    if unit == "h":
        return ("0 * * * *" if val == 1 else f"0 */{val} * * *"), f"every {val}h"
    if unit == "d":
        return ("0 0 * * *" if val == 1 else f"0 0 */{val} * *"), f"every {val}d"
    return "* * * * *", f"interval {on_unit_active_sec}"


def ensure_cron_sections(examples_dir: Path) -> list[str]:
    """Write ``[jobs.cron]`` sections for any timer job that lacks one.

    Converts the systemd schedule to an equivalent cron expression and
    generates a wrapper command that redirects output to a per-job log file.
    Returns a list of manifest paths (relative to *examples_dir*) that were
    modified.  Safe to call repeatedly — skips jobs that already have cron.
    """
    modified: list[str] = []
    for toml_file in sorted(examples_dir.glob("**/*.toml")):
        doc = tomlkit.loads(toml_file.read_text())
        changed = False
        for job in doc.get("jobs", []):
            if job.get("cron") or not job.get("timer"):
                continue
            timer = job["timer"]
            kind = str(timer.get("kind", ""))
            name = str(job.get("name", "job"))
            working_dir = str(job.get("working_directory", "")).replace("%h", "$HOME")
            exec_start = str(job.get("exec_start", ""))
            scope = str(job.get("scope", "user"))

            try:
                if kind == "calendar":
                    expr, comment = _calendar_to_cron(str(timer.get("on_calendar", "")))
                elif kind == "interval":
                    expr, comment = _interval_to_cron(str(timer.get("on_unit_active_sec", "")))
                else:
                    continue
            except ValueError:
                continue

            log_dir = f"$HOME/.local/share/{name}/runs"
            log_path = f"{log_dir}/cron.log"

            cmd_parts = [f"mkdir -p {log_dir}"]
            if working_dir and working_dir not in ("$HOME", ""):
                cmd_parts.append(f"cd {working_dir}")
            then = _command_list(job.get("exec_start_then"))
            if then:  # a sequence: stop at the first failure, log them together
                exec_start = "( " + " && ".join([exec_start, *then]) + " )"
            cmd_parts.append(f"{exec_start} >> {log_path} 2>&1")
            cmd = " && ".join(cmd_parts)

            cron_table = tomlkit.table()
            cron_table.add("expression", expr)
            cron_table.add("command", cmd)
            comments: list[str] = [f"Auto-generated from systemd timer: {comment}"]
            if scope == "system":
                comments.append("NOTE: system-scope job — review user context and log path")
            cron_table.add("comments", comments)
            job.add("cron", cron_table)
            changed = True

        if changed:
            toml_file.write_text(tomlkit.dumps(doc))
            modified.append(str(toml_file.relative_to(examples_dir)))
    return modified


# ---------------------------------------------------------------------------
# Manifest scanning
# ---------------------------------------------------------------------------


def _coerce(val) -> str:
    return str(val) if val is not None else ""


def _coerce_list(values) -> list[str]:
    if not values:
        return []
    return [_coerce(item) for item in values]


def _command_list(value) -> list[str]:
    """``exec_start_then`` is one command or a list of them."""
    if isinstance(value, str):
        return [value] if value.strip() else []
    return _coerce_list(value)


def _coerce_mapping(values) -> dict[str, str]:
    if not values:
        return {}
    return {str(key): _coerce(value) for key, value in values.items()}


def _environment_key(environment: dict[str, str], suffix: str) -> str:
    matches = sorted(key for key in environment if key.endswith(suffix))
    return matches[0] if matches else ""


_manifest_cache: dict[str, tuple[tuple[int, int], list[dict]]] = {}
_manifest_cache_lock = threading.Lock()


def _manifest_jobs(toml_file: Path) -> list[dict]:
    """The parsed jobs of one manifest, re-read only when the file's mtime or size changes.

    tomlkit keeps formatting and costs ~18 ms a file; the index page parsed ~50 of them on every
    request.  Callers get the cached list and must copy it before changing it.
    """
    info = toml_file.stat()
    signature = (info.st_mtime_ns, info.st_size)
    key = str(toml_file)
    with _manifest_cache_lock:
        cached = _manifest_cache.get(key)
    if cached and cached[0] == signature:
        return cached[1]
    doc = tomlkit.loads(toml_file.read_text())
    jobs = []
    for job in doc.get("jobs", []):
        timer = job.get("timer")
        cron = job.get("cron")
        environment = _coerce_mapping(job.get("environment"))
        environment_files = _coerce_list(job.get("environment_files"))
        provider_env_key = _environment_key(environment, "_PROVIDER")
        model_env_key = _environment_key(environment, "_MODEL")
        jobs.append(
            {
                "name": _coerce(job.get("name")),
                "description": _coerce(job.get("description")),
                "scope": _coerce(job.get("scope")) or "user",
                "service_type": _coerce(job.get("service_type")) or "oneshot",
                "exec_start": _coerce(job.get("exec_start")),
                "exec_start_then": _command_list(job.get("exec_start_then")),
                "working_directory": _coerce(job.get("working_directory")),
                "environment": environment,
                "environment_files": environment_files,
                "provider_env_key": provider_env_key,
                "provider_value": environment.get(provider_env_key, ""),
                "model_env_key": model_env_key,
                "model_value": environment.get(model_env_key, ""),
                "timer_name": _coerce(job.get("timer_name")),
                "service_name": _coerce(job.get("service_name")),
                "launchd_label": _coerce(job.get("launchd_label")) or None,
                "poll_interval": _coerce(job.get("poll_interval")),
                "timer": ({k: _coerce(v) for k, v in timer.items()} if timer else None),
                "cron": {k: _coerce(v) for k, v in cron.items()} if cron else None,
                # dual_target = has both systemd timer and cron, user can choose
                "dual_target": bool(timer) and bool(cron),
            }
        )
    with _manifest_cache_lock:
        _manifest_cache[key] = (signature, jobs)
    return jobs


def scan_repos() -> dict[str, dict]:
    repos: dict[str, dict] = {}
    all_files = sorted(EXAMPLES_DIR.glob("**/*.toml"))
    local_files = {f for f in all_files if f.name.endswith(".local.toml")}
    # Base files that have a .local.toml sibling are shadowed — skip them
    shadowed = {f.parent / (f.name[: -len(".local.toml")] + ".toml") for f in local_files}
    for toml_file in all_files:
        if toml_file in shadowed:
            continue

        repo_name = toml_file.parent.name
        if repo_name not in repos:
            repos[repo_name] = {"name": repo_name, "manifests": []}

        # Canonical path always uses .toml (stable state key regardless of local/base)
        rel_obj = toml_file.relative_to(EXAMPLES_DIR)
        if toml_file.name.endswith(".local.toml"):
            rel_path = str(rel_obj.parent / (toml_file.name[: -len(".local.toml")] + ".toml"))
        else:
            rel_path = str(rel_obj)

        jobs = copy.deepcopy(_manifest_jobs(toml_file))

        repos[repo_name]["manifests"].append(
            {
                "path": rel_path,
                "name": toml_file.stem.removesuffix(".local"),
                "jobs": jobs,
            }
        )
    return repos


def primary_unit(job: dict) -> str:
    if _scheduler_backend() == "launchd" and job.get("scope", "user") == "user":
        return _launchd_label(job["name"], job.get("launchd_label"))
    if job.get("timer"):
        return job["timer_name"] or f"{job['name']}.timer"
    return job["service_name"] or f"{job['name']}.service"


# ---------------------------------------------------------------------------
# System interaction
# ---------------------------------------------------------------------------


def _run(*cmd: str, timeout: int = 30) -> tuple[int, str]:
    try:
        r = subprocess.run(list(cmd), capture_output=True, text=True, timeout=timeout)
        return r.returncode, (r.stdout + r.stderr).strip()
    except FileNotFoundError:
        return 127, f"command not found: {cmd[0]}"
    except subprocess.TimeoutExpired:
        return 124, f"timed out after {timeout}s"


_SYSTEMCTL_WRITE_CMDS = {
    "enable",
    "disable",
    "start",
    "stop",
    "restart",
    "daemon-reload",
}
_LAUNCHD_LABEL_PREFIX = "io.github.casonk.clockwork"
_LAUNCHD_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_LAUNCHD_LABEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,248}$", re.ASCII)
_LAUNCHD_ADAPTER_REQUIRED_ERRORS = (
    "cannot change identity",
    "systemd ordering dependencies",
    "uses start_limit_interval_sec",
    "unsupported service_install_wanted_by",
    "unsupported launchd restart policy",
    "unsupported StandardOutput mapping",
    "unsupported StandardError mapping",
    "schedules another unit",
    "unsupported timer install target",
    "uses accuracy_sec",
    "uses randomized_delay_sec",
    "uses on_boot_sec",
)


def _scheduler_backend() -> str:
    requested = os.environ.get("CLOCKWORK_SCHEDULER_BACKEND", "auto").strip().lower()
    if requested == "auto":
        return "launchd" if platform.system() == "Darwin" else "systemd"
    if requested not in {"systemd", "launchd"}:
        return "unsupported"
    return requested


def _launchd_label(job_name: str, explicit_label: str | None = None) -> str:
    return resolve_launchd_label(job_name, explicit_label)


def _launchd_domain() -> str:
    return f"gui/{os.getuid()}"


def _launchctl(*args: str, scope: str = "user") -> tuple[int, str]:
    if scope != "user":
        return 78, "launchd system-scope control is unsupported and was refused"
    return _run("launchctl", *args)


def _launchd_service(label: str) -> str:
    return f"{_launchd_domain()}/{label}"


def _launchd_plist_path(label: str) -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{label}.plist"


def _traction_runtime_arguments(arguments: list[str]) -> tuple[list[str] | None, str]:
    """Unwrap only Clockwork's exact environment loader shape for Traction jobs."""

    if arguments[:2] != ["/usr/bin/python3", "-c"]:
        return arguments, ""
    if len(arguments) != 4 or arguments[2] != _LAUNCHD_ENV_LOADER:
        return (
            None,
            "Traction Control adapter has a malformed Clockwork environment loader",
        )
    try:
        config = json.loads(arguments[-1])
    except (TypeError, json.JSONDecodeError) as exc:
        return None, f"Traction Control adapter has invalid loader JSON: {exc}"
    if not isinstance(config, dict) or set(config) != {"argv", "environment_files"}:
        return (
            None,
            "Traction Control adapter loader must contain only argv and environment_files",
        )
    if json.dumps(config, sort_keys=True, separators=(",", ":")) != arguments[-1]:
        return (
            None,
            "Traction Control adapter loader JSON is not canonical Clockwork output",
        )
    runtime_arguments = config.get("argv")
    environment_files = config.get("environment_files")
    if (
        not isinstance(runtime_arguments, list)
        or not runtime_arguments
        or not all(isinstance(argument, str) and argument for argument in runtime_arguments)
    ):
        return None, "Traction Control adapter loader argv is invalid"
    if (
        not isinstance(environment_files, list)
        or not environment_files
        or not all(isinstance(entry, str) and entry for entry in environment_files)
    ):
        return None, "Traction Control adapter loader environment_files is invalid"
    for entry in environment_files:
        path = entry[1:] if entry.startswith("-") else entry
        if not path or not Path(path).is_absolute():
            return (
                None,
                "Traction Control adapter loader environment file must be absolute",
            )
    return runtime_arguments, ""


def _validate_launchd_plist(path: Path, *, label: str, job_name: str) -> tuple[dict | None, str]:
    """Load one trusted, owner-only LaunchAgent and verify its scheduler identity."""

    try:
        expected_label = resolve_launchd_label(job_name, label)
    except ValueError as exc:
        return None, str(exc)
    if expected_label != label or path.name != f"{label}.plist":
        return None, "LaunchAgent path does not match the exact job label"
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        return None, f"required LaunchAgent is absent: {path}"
    except OSError as exc:
        return None, f"cannot inspect LaunchAgent {path}: {exc}"
    if not stat.S_ISREG(metadata.st_mode):
        return None, f"refusing non-regular LaunchAgent: {path}"
    if metadata.st_uid != os.getuid():
        return None, f"refusing LaunchAgent not owned by the current user: {path}"
    if stat.S_IMODE(metadata.st_mode) & 0o077:
        return None, f"refusing group/world-accessible LaunchAgent: {path}"
    if metadata.st_size > 1024 * 1024:
        return None, f"refusing oversized LaunchAgent: {path}"
    try:
        payload = plistlib.loads(path.read_bytes())
    except (OSError, plistlib.InvalidFileException, ValueError) as exc:
        return None, f"cannot parse LaunchAgent {path}: {exc}"
    if not isinstance(payload, dict) or payload.get("Label") != label:
        return None, f"LaunchAgent Label does not match {label}"
    arguments = payload.get("ProgramArguments")
    if (
        not isinstance(arguments, list)
        or not arguments
        or not all(isinstance(argument, str) and argument for argument in arguments)
        or not Path(arguments[0]).is_absolute()
    ):
        return (
            None,
            "LaunchAgent ProgramArguments must begin with an absolute executable",
        )
    for key, suffix in (
        ("StandardOutPath", "stdout"),
        ("StandardErrorPath", "stderr"),
    ):
        log_path = payload.get(key)
        if not isinstance(log_path, str) or not Path(log_path).is_absolute():
            return None, f"LaunchAgent {key} must be an absolute path"
        if Path(log_path).name != f"{job_name}.{suffix}.log":
            return None, f"LaunchAgent {key} does not match job {job_name!r}"

    if label.startswith("io.github.casonk.traction-control."):
        runtime_arguments, runtime_error = _traction_runtime_arguments(arguments)
        if runtime_arguments is None:
            return None, runtime_error
        if len(runtime_arguments) < 4 or runtime_arguments[0] != "/bin/bash":
            return (
                None,
                "Traction Control adapter must invoke its runtime wrapper with /bin/bash",
            )
        wrapper = Path(runtime_arguments[1])
        if (
            not wrapper.is_absolute()
            or ".." in wrapper.parts
            or wrapper.name != "run_traction_control_job.sh"
            or wrapper.parent.name != "scripts"
            or wrapper.parent.parent.name != "traction-control"
        ):
            return (
                None,
                "Traction Control adapter does not use its exact absolute runtime wrapper",
            )
        if runtime_arguments.count("--job") != 1:
            return (
                None,
                "Traction Control adapter must contain exactly one --job identity",
            )
        if runtime_arguments[2:4] != ["--job", job_name]:
            return (
                None,
                "Traction Control adapter --job identity does not match the manifest",
            )
    return payload, ""


def _launchd_render_plan(manifest_path: Path, job: dict) -> tuple[dict | None, bool, str]:
    """Return the desired plist, or identify a reviewed-adapter-only manifest."""

    try:
        manifest = load_manifest(manifest_path)
    except (OSError, ValueError) as exc:
        return None, False, f"cannot load manifest {manifest_path}: {exc}"
    matches = [candidate for candidate in manifest.jobs if candidate.name == job.get("name")]
    if len(matches) != 1:
        return (
            None,
            False,
            f"manifest must contain exactly one job named {job.get('name')!r}; found {len(matches)}",
        )
    candidate = matches[0]
    try:
        expected_label = resolve_launchd_label(candidate.name, candidate.launchd_label)
        if expected_label != primary_unit(job):
            return None, False, "manifest and UI launchd labels do not match"
        return (
            plistlib.loads(render_launchd_plist(candidate).encode("utf-8")),
            False,
            "",
        )
    except ValueError as exc:
        message = str(exc)
        adapter_required = bool(candidate.launchd_label) and any(
            marker in message for marker in _LAUNCHD_ADAPTER_REQUIRED_ERRORS
        )
        if adapter_required:
            return None, True, message
        return None, False, message


def _replace_launchd_plist(path: Path, content: bytes, mode: int = 0o600) -> None:
    """Atomically restore one plist without following an existing target."""

    if path.parent.is_symlink():
        raise OSError(f"refusing symlinked LaunchAgents directory: {path.parent}")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=path.parent, prefix=f".{path.name}.", delete=False
        ) as stream:
            temporary = Path(stream.name)
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.chmod(mode)
        os.replace(temporary, path)
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _rollback_launchd_plist(path: Path, previous: tuple[bytes, int] | None) -> tuple[str, int, str]:
    try:
        if previous is None:
            path.unlink(missing_ok=True)
        else:
            content, mode = previous
            _replace_launchd_plist(path, content, mode)
    except OSError as exc:
        return (f"restore LaunchAgent {path}", 1, str(exc))
    return (f"restore LaunchAgent {path}", 0, "restored previous inactive plist")


def _launchd_plist_changed(path: Path, previous: tuple[bytes, int] | None) -> bool:
    if previous is None:
        return path.exists() or path.is_symlink()
    try:
        return path.read_bytes() != previous[0]
    except OSError:
        return True


def _launchd_is_absent(rc: int, output: str) -> bool:
    if rc in {3, 113}:
        return True
    lowered = output.lower()
    return any(
        marker in lowered for marker in ("could not find service", "not found", "not loaded")
    )


def _systemctl(*args: str, scope: str = "user") -> tuple[int, str]:
    if scope == "user":
        return _run("systemctl", "--user", *args)
    # Read-only queries work without elevation; only writes need sudo -n.
    needs_sudo = bool(args) and args[0] in _SYSTEMCTL_WRITE_CMDS
    if needs_sudo:
        return _run("sudo", "-n", "systemctl", *args)
    return _run("systemctl", *args)


def _self_unit() -> str | None:
    """Return the systemd unit this process is running under, or None.

    Reads /proc/self/cgroup (cgroups v2) which contains a path like
    .../clockwork-web.service — the last .service component is our unit name.
    """
    if _scheduler_backend() == "launchd":
        label = os.environ.get("CLOCKWORK_LAUNCHD_LABEL", "").strip()
        return label or None
    try:
        text = Path("/proc/self/cgroup").read_text()
        for line in text.splitlines():
            path = line.partition(":")[2]
            for part in reversed(path.split("/")):
                if part.endswith(".service"):
                    return part
    except Exception:
        pass
    return None


def _journalctl(*args: str, scope: str = "user") -> tuple[int, str]:
    flags = ["--user"] if scope == "user" else []
    return _run("journalctl", *flags, *args, timeout=15)


def _launchd_log_lines(
    label: str, *, job_name: str | None, scope: str = "user", limit: int = 500
) -> tuple[int, str]:
    if scope != "user":
        return 78, "launchd system-scope logs are unsupported and were refused"
    if not _LAUNCHD_LABEL_RE.fullmatch(label) or "." not in label:
        return 78, "invalid Clockwork launchd label"
    if not job_name or not _LAUNCHD_NAME_RE.fullmatch(job_name):
        return 78, "missing or invalid manifest job name for launchd logs"
    try:
        if resolve_launchd_label(job_name, label) != label:
            return 78, "launchd label does not match the manifest job name"
    except ValueError as exc:
        return 78, str(exc)
    log_dir = Path.home() / "Library" / "Logs" / "Clockwork"
    lines: list[str] = []
    for suffix in ("stdout", "stderr"):
        path = log_dir / f"{job_name}.{suffix}.log"
        try:
            if path.is_symlink() or not path.is_file():
                continue
            lines.extend(path.read_text(encoding="utf-8", errors="replace").splitlines())
        except OSError as exc:
            return 1, f"cannot read {path}: {exc}"
    return 0, "\n".join(lines[-limit:])


def _log_units(unit: str) -> list[str]:
    """For a timer unit return both the timer and its service; otherwise just the unit."""
    if unit.endswith(".timer"):
        return [unit, unit[:-6] + ".service"]
    return [unit]


def unit_status(unit: str, scope: str = "user") -> dict:
    backend = _scheduler_backend()
    if backend == "launchd":
        if scope != "user":
            return {
                "active": None,
                "enabled": None,
                "active_state": "unsupported-system-scope",
                "enabled_state": "unsupported-system-scope",
                "next_run_text": "",
                "next_run_iso": "",
            }
        rc, out = _launchctl("print", _launchd_service(unit), scope=scope)
        state_match = re.search(r"(?m)^\s*state\s*=\s*([^\s]+)", out)
        state = state_match.group(1) if state_match else ("not-loaded" if rc else "loaded")
        return {
            "active": rc == 0 and state == "running",
            "enabled": rc == 0,
            "active_state": state,
            "enabled_state": "loaded" if rc == 0 else "not-loaded",
            "next_run_text": "",
            "next_run_iso": "",
        }
    if backend != "systemd":
        return {
            "active": None,
            "enabled": None,
            "active_state": "unsupported-backend",
            "enabled_state": "unsupported-backend",
            "next_run_text": "",
            "next_run_iso": "",
        }
    _, out = _systemctl(
        "show",
        unit,
        "--property=ActiveState,UnitFileState,NextElapseUSecRealtime",
        scope=scope,
    )
    props = parse_show_properties(out)
    if props:
        return build_unit_status(out)

    rc_a, out_a = _systemctl("is-active", unit, scope=scope)
    rc_e, out_e = _systemctl("is-enabled", unit, scope=scope)
    return {
        "active": rc_a == 0 and out_a.strip() == "active",
        "enabled": rc_e == 0 and out_e.strip() in ("enabled", "static", "alias"),
        "active_state": out_a.strip(),
        "enabled_state": out_e.strip(),
        "next_run_text": "",
        "next_run_iso": "",
    }


# Each unit is one `systemctl show` subprocess (~25 ms); with ~70 units the index page spent ~1.9 s
# running them one after another. They are independent reads, so run a few at a time.
_STATUS_WORKERS = 8
_STATUS_PROPERTIES = "--property=Id,ActiveState,UnitFileState,NextElapseUSecRealtime"


def _seconds_env(name: str, default: float) -> float:
    """A non-negative number of seconds from the environment; anything unusable falls back."""
    try:
        value = float(os.environ.get(name, ""))
    except ValueError:
        return default
    return value if value >= 0 else default


# How fresh the index page's unit statuses are.  Each is seconds, set in the service's unit file:
#   CLOCKWORK_STATUS_TTL        reuse an answer this long without refreshing it
#   CLOCKWORK_STATUS_MAX_STALE  serve an older answer up to this long while a refresh runs
#                               (0: never serve a cached answer; every load reads systemctl)
#   CLOCKWORK_STATUS_KEEPWARM   background refresh interval (0: off)
_STATUS_TTL_S = _seconds_env("CLOCKWORK_STATUS_TTL", 5.0)
_status_cache: dict[tuple, tuple[float, list[dict]]] = {}


def clear_status_cache() -> None:
    """Forget cached unit statuses; called after anything that can change them."""
    _status_cache.clear()


@app.after_request
def _drop_cached_statuses_after_writes(response):
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        clear_status_cache()
    return response


_STATUS_MAX_STALE_S = _seconds_env("CLOCKWORK_STATUS_MAX_STALE", 60.0)
_status_refreshing: set[tuple] = set()


def _refresh_statuses(key: tuple) -> None:
    try:
        results = _batch_unit_statuses_uncached(list(key))
        _status_cache.clear()  # keep one entry: the page asks for the same list each time
        _status_cache[key] = (time.monotonic(), results)
    finally:
        _status_refreshing.discard(key)


_STATUS_KEEPWARM_S = _seconds_env("CLOCKWORK_STATUS_KEEPWARM", 30.0)
_keepwarm_started = False


def _keep_statuses_warm() -> None:
    """Refresh the last-requested unit list every 30 s so a page load is never the one to wait.

    Statuses are therefore at most ~30 s old (the same bound the stale-while-revalidate path
    gives), and the thread idles until a first page load tells it which units to read.
    """
    while True:
        time.sleep(_STATUS_KEEPWARM_S)
        try:
            key = next(iter(list(_status_cache)), None)
        except RuntimeError:  # the cache was being replaced; try again next round
            continue
        if key is None or key in _status_refreshing:
            continue
        _status_refreshing.add(key)
        with contextlib.suppress(Exception):
            _refresh_statuses(key)
        _status_refreshing.discard(key)


def _start_keepwarm() -> None:
    global _keepwarm_started
    # With a max stale of 0 no cached answer is ever served, so there is nothing to keep warm.
    if _STATUS_KEEPWARM_S > 0 and _STATUS_MAX_STALE_S > 0 and not _keepwarm_started:
        _keepwarm_started = True
        threading.Thread(target=_keep_statuses_warm, name="status-keepwarm", daemon=True).start()


@app.get("/api/update-rate")
def api_update_rate():
    """The index page's effective update rate, for tachometer's latency page."""
    if _STATUS_MAX_STALE_S <= 0:
        summary = "statuses read on every load"
    else:
        summary = f"statuses ≤ {_STATUS_MAX_STALE_S:g} s old"
        if _STATUS_KEEPWARM_S > 0:
            summary += f" · refreshed every {_STATUS_KEEPWARM_S:g} s"
    response = jsonify(
        {
            "summary": summary,
            "settings": {
                "CLOCKWORK_STATUS_TTL": _STATUS_TTL_S,
                "CLOCKWORK_STATUS_MAX_STALE": _STATUS_MAX_STALE_S,
                "CLOCKWORK_STATUS_KEEPWARM": _STATUS_KEEPWARM_S,
            },
        }
    )
    response.headers["Cache-Control"] = "no-store"
    return response


def _batch_unit_statuses(units: list[tuple[str, str]]) -> list[dict]:
    """Like :func:`_batch_unit_statuses_uncached`, but a page load rarely waits for systemctl.

    Fresh answers (under ``CLOCKWORK_STATUS_TTL``, 5 s) are reused as they are.  Older ones, up to
    ``CLOCKWORK_STATUS_MAX_STALE`` (60 s), are served while a background thread refreshes them, so
    the next load is current; anything older, or anything after a write, is read inline.
    """
    key = tuple(units)
    cached = _status_cache.get(key)
    age = time.monotonic() - cached[0] if cached else None
    if cached and age is not None and age < _STATUS_MAX_STALE_S:
        if age >= _STATUS_TTL_S and key not in _status_refreshing:
            _status_refreshing.add(key)
            threading.Thread(target=_refresh_statuses, args=(key,), daemon=True).start()
        return copy.deepcopy(cached[1])
    results = _batch_unit_statuses_uncached(units)
    _status_cache.clear()
    _status_cache[key] = (time.monotonic(), copy.deepcopy(results))
    _start_keepwarm()
    return results


def _batch_unit_statuses_uncached(units: list[tuple[str, str]]) -> list[dict]:
    """Statuses for ``(unit, scope)`` pairs, in order.

    On systemd one ``systemctl show`` per scope answers for every unit (blocks separated by a
    blank line), which is one subprocess instead of ~70.  A unit missing from the answer, any
    other backend, and a failed call fall back to the one-at-a-time path.
    """
    results: list[dict | None] = [None] * len(units)
    if _scheduler_backend() == "systemd":
        scopes = sorted({scope for _, scope in units})

        def ask(scope: str) -> tuple[str, str]:
            names = sorted({unit for unit, unit_scope in units if unit_scope == scope})
            return scope, _systemctl("show", *names, _STATUS_PROPERTIES, scope=scope)[1]

        with ThreadPoolExecutor(max_workers=max(1, len(scopes))) as pool:
            answers = list(pool.map(ask, scopes))
        for scope, out in answers:
            blocks = {}
            for block in out.split("\n\n"):
                block_id = parse_show_properties(block).get("Id")
                if block_id:
                    blocks[block_id] = block
            for index, (unit, unit_scope) in enumerate(units):
                if unit_scope == scope and unit in blocks:
                    results[index] = build_unit_status(blocks[unit])
    missing = [i for i, result in enumerate(results) if result is None]
    if len(missing) > 1:
        with ThreadPoolExecutor(max_workers=_STATUS_WORKERS) as pool:
            filled = list(pool.map(lambda i: unit_status(units[i][0], scope=units[i][1]), missing))
    else:
        filled = [unit_status(units[i][0], scope=units[i][1]) for i in missing]
    for i, status in zip(missing, filled, strict=True):
        results[i] = status
    return [r or {} for r in results]


def fetch_all_statuses(repos: dict) -> dict[str, dict]:
    statuses: dict[str, dict] = {}
    pending: list[tuple[str, dict]] = []
    for repo in repos.values():
        for manifest in repo["manifests"]:
            for job in manifest["jobs"]:
                key = f"{manifest['path']}:{job['name']}"
                if job.get("cron") and job.get("target") == "cron":
                    statuses[key] = build_cron_status(job)
                elif not job.get("cron") or job.get("timer"):
                    statuses[key] = {}  # keeps the insertion order; filled below
                    pending.append((key, job))
                else:
                    statuses[key] = build_cron_status(job)

    results = _batch_unit_statuses(
        [(primary_unit(job), job.get("scope", "user")) for _, job in pending]
    )
    for (key, job), status in zip(pending, results, strict=True):
        if not status.get("next_run_iso") and job.get("cron"):
            cron_status = build_cron_status(job)
            status["next_run_text"] = cron_status.get("next_run_text", "")
            status["next_run_iso"] = cron_status.get("next_run_iso", "")
        statuses[key] = status
    return statuses


def _resolve_target(job: dict, pref: str) -> str:
    """Given a preference ('systemd'|'cron'), return the actual install target string."""
    has_timer = bool(job.get("timer"))
    has_cron = bool(job.get("cron"))
    native_target = f"systemd-{job.get('scope', 'user')}"
    if _scheduler_backend() == "launchd":
        native_target = "launchd-user" if job.get("scope", "user") == "user" else "launchd-system"
    if has_timer and has_cron:
        return "cron" if pref == "cron" else native_target
    if has_cron:
        return "cron"
    return native_target


def _do_enable_launchd(manifest_full_path: Path, job: dict) -> list[tuple[str, int, str]]:
    results: list[tuple[str, int, str]] = []
    label = primary_unit(job)
    job_name = job["name"]
    scope = job.get("scope", "user")
    service = _launchd_service(label)
    plist_path = _launchd_plist_path(label)
    desired_payload, adapter_required, plan_message = _launchd_render_plan(manifest_full_path, job)
    if desired_payload is None and not adapter_required:
        return [("launchd manifest preflight", 78, plan_message)]

    previous: tuple[bytes, int] | None = None
    installed_payload: dict | None = None
    if plist_path.exists() or plist_path.is_symlink():
        installed_payload, validation_error = _validate_launchd_plist(
            plist_path, label=label, job_name=job_name
        )
        if installed_payload is None:
            return [("validate installed LaunchAgent", 78, validation_error)]
        metadata = plist_path.lstat()
        previous = (plist_path.read_bytes(), stat.S_IMODE(metadata.st_mode))

    if adapter_required:
        if installed_payload is None:
            return [
                (
                    "reuse downstream LaunchAgent adapter",
                    78,
                    f"{plan_message}; install the reviewed adapter before enabling this job",
                )
            ]
        results.append(
            (
                "reuse downstream LaunchAgent adapter",
                0,
                f"validated existing {label}",
            )
        )

    rc_loaded, loaded_output = _launchctl("print", service, scope=scope)
    if rc_loaded != 0 and not _launchd_is_absent(rc_loaded, loaded_output):
        results.append((f"launchctl print {service}", rc_loaded, loaded_output))
        return results
    loaded = rc_loaded == 0
    installed_changed = False

    if loaded:
        results.append(
            (
                "refresh loaded LaunchAgent",
                78,
                "job is already loaded; disable it before enabling to refresh launchd state",
            )
        )
        return results

    if desired_payload is not None:
        python_executable = Path(sys.executable)
        if not python_executable.is_absolute() or not os.access(python_executable, os.X_OK):
            return [
                (
                    "clockwork install",
                    78,
                    "current Python interpreter is not an absolute executable; no action taken",
                )
            ]
        install_cmd = [
            str(python_executable),
            "-m",
            "clockwork.cli",
            "install",
            "--manifest",
            str(manifest_full_path),
            "--target",
            "launchd-user",
            "--job",
            job_name,
        ]
        rc, out = _run(*install_cmd, timeout=60)
        results.append(("clockwork install --target launchd-user", rc, out))
        if rc != 0:
            if _launchd_plist_changed(plist_path, previous):
                results.append(_rollback_launchd_plist(plist_path, previous))
            return results
        installed_changed = True
        installed_payload, validation_error = _validate_launchd_plist(
            plist_path, label=label, job_name=job_name
        )
        if installed_payload is None or installed_payload != desired_payload:
            detail = validation_error or "installed plist differs from the preflight render"
            results.append(("validate installed LaunchAgent", 78, detail))
            results.append(_rollback_launchd_plist(plist_path, previous))
            return results
        results.append(("validate installed LaunchAgent", 0, f"validated {label}"))

    rc_enable, enable_output = _launchctl("enable", service, scope=scope)
    results.append((f"launchctl enable {service}", rc_enable, enable_output))
    if rc_enable != 0:
        if installed_changed:
            results.append(_rollback_launchd_plist(plist_path, previous))
        return results

    if not loaded:
        rc_bootstrap, bootstrap_output = _launchctl(
            "bootstrap", _launchd_domain(), str(plist_path), scope=scope
        )
        results.append(
            (
                f"launchctl bootstrap {_launchd_domain()} {plist_path}",
                rc_bootstrap,
                bootstrap_output,
            )
        )
        if rc_bootstrap != 0:
            rc_check, _ = _launchctl("print", service, scope=scope)
            if rc_check == 0:
                rc_bootout, bootout_output = _launchctl("bootout", service, scope=scope)
                results.append(
                    (
                        f"rollback launchctl bootout {service}",
                        rc_bootout,
                        bootout_output,
                    )
                )
            rc_disable, disable_output = _launchctl("disable", service, scope=scope)
            results.append((f"rollback launchctl disable {service}", rc_disable, disable_output))
            if installed_changed:
                results.append(_rollback_launchd_plist(plist_path, previous))
    return results


def do_enable(
    manifest_full_path: Path, job: dict, target_pref: str = "systemd"
) -> list[tuple[str, int, str]]:
    scope = job.get("scope", "user")
    target = _resolve_target(job, target_pref)
    results: list[tuple[str, int, str]] = []

    if target == "launchd-system" or (
        _scheduler_backend() == "launchd" and scope != "user" and target != "cron"
    ):
        return [
            (
                "launchd install",
                78,
                "system-scope launchd jobs are unsupported and were refused",
            )
        ]
    if _scheduler_backend() not in {"systemd", "launchd"} and target != "cron":
        return [("scheduler install", 78, "unsupported scheduler backend; no action taken")]

    if target == "launchd-user":
        return _do_enable_launchd(manifest_full_path, job)
    if scope == "system":
        install_cmd = [
            "sudo",
            "-n",
            "/usr/local/bin/clockwork-system-install",
            "--manifest",
            str(manifest_full_path),
            "--target",
            target,
            "--job",
            job["name"],
        ]
    else:
        install_cmd = [
            "clockwork",
            "install",
            "--manifest",
            str(manifest_full_path),
            "--target",
            target,
            "--job",
            job["name"],
        ]
    rc, out = _run(*install_cmd, timeout=60)
    results.append((f"clockwork install --target {target}", rc, out))

    if target.startswith("systemd") and rc == 0:
        rc2, out2 = _systemctl("daemon-reload", scope=scope)
        results.append(("systemctl daemon-reload", rc2, out2))
        unit = primary_unit(job)
        rc3, out3 = _systemctl("enable", "--now", unit, scope=scope)
        results.append((f"systemctl enable --now {unit}", rc3, out3))

    return results


def do_disable(job: dict) -> list[tuple[str, int, str]]:
    scope = job.get("scope", "user")
    if job.get("cron") and not job.get("timer"):
        return [("(cron-only — remove from installed .crontab manually)", 0, "")]
    unit = primary_unit(job)
    if _scheduler_backend() == "launchd":
        if scope != "user":
            return [
                (
                    "launchctl bootout",
                    78,
                    "system-scope launchd jobs are unsupported and were refused",
                )
            ]
        service = _launchd_service(unit)
        rc_loaded, loaded_output = _launchctl("print", service, scope=scope)
        if rc_loaded != 0 and not _launchd_is_absent(rc_loaded, loaded_output):
            return [(f"launchctl print {service}", rc_loaded, loaded_output)]
        results: list[tuple[str, int, str]] = []
        loaded = rc_loaded == 0
        plist_path = _launchd_plist_path(unit)
        can_restore = False
        if loaded:
            payload, _ = _validate_launchd_plist(plist_path, label=unit, job_name=job["name"])
            can_restore = payload is not None
            rc, out = _launchctl("bootout", service, scope=scope)
            results.append((f"launchctl bootout {service}", rc, out))
            if rc != 0:
                return results
        rc2, out2 = _launchctl("disable", service, scope=scope)
        results.append((f"launchctl disable {service}", rc2, out2))
        if rc2 != 0 and loaded and can_restore:
            rc3, out3 = _launchctl("enable", service, scope=scope)
            results.append((f"rollback launchctl enable {service}", rc3, out3))
            if rc3 == 0:
                rc4, out4 = _launchctl("bootstrap", _launchd_domain(), str(plist_path), scope=scope)
                results.append(
                    (
                        f"rollback launchctl bootstrap {_launchd_domain()} {plist_path}",
                        rc4,
                        out4,
                    )
                )
        return results
    if _scheduler_backend() != "systemd":
        return [("scheduler disable", 78, "unsupported scheduler backend; no action taken")]
    rc, out = _systemctl("disable", "--now", unit, scope=scope)
    return [(f"systemctl disable --now {unit}", rc, out)]


def _flash_results(results: list[tuple[str, int, str]], prefix: str = "") -> None:
    for cmd, rc, out in results:
        cat = "success" if rc == 0 else "error"
        msg = (f"{prefix}{cmd}" + (f": {out}" if out else "")).strip()
        flash(msg, cat)


def _results_succeeded(results: list[tuple[str, int, str]]) -> bool:
    return bool(results) and all(rc == 0 for _, rc, _ in results)


# ---------------------------------------------------------------------------
# Routes — index
# ---------------------------------------------------------------------------


@app.get("/")
def index():
    state = load_state()
    repos = scan_repos()
    job_lookup: dict[str, dict] = {}

    for repo_name, repo in repos.items():
        repo["enabled"] = repo_enabled(state, repo_name)
        for manifest in repo["manifests"]:
            for job in manifest["jobs"]:
                job["enabled"] = job_enabled(state, manifest["path"], job["name"])
                job["target"] = job_target(state, manifest["path"], job["name"])
                job["scheduler_id"] = primary_unit(job)
                job_lookup[f"{manifest['path']}:{job['name']}"] = job

    sys_statuses = fetch_all_statuses(repos)
    for repo in repos.values():
        repo["next_run"] = select_next_run(
            [
                build_repo_next_run_candidate(
                    job, sys_statuses.get(f"{manifest['path']}:{job['name']}", {})
                )
                for manifest in repo["manifests"]
                for job in manifest["jobs"]
            ]
        )

    # Count how many jobs have both targets available
    dual_count = sum(1 for j in job_lookup.values() if j.get("dual_target"))

    return render_template(
        "index.html",
        repos=repos,
        sys_statuses=sys_statuses,
        job_data_json=json.dumps(job_lookup),
        global_target=global_target(state),
        dual_count=dual_count,
        native_scheduler_name=("launchd" if _scheduler_backend() == "launchd" else "systemd"),
    )


# ---------------------------------------------------------------------------
# Routes — global controls
# ---------------------------------------------------------------------------


@app.post("/toggle/all")
def toggle_all():
    state = load_state()
    repos = scan_repos()
    self_unit = _self_unit()  # don't let the UI disable itself

    # If any non-self job is enabled → disable all; otherwise enable all
    any_on = any(
        job_enabled(state, m["path"], j["name"])
        for repo in repos.values()
        for m in repo["manifests"]
        for j in m["jobs"]
        if not (self_unit and primary_unit(j) == self_unit)
    )
    new_enabled = not any_on
    global_target(state)

    for repo_name, repo in repos.items():
        toggled_any = False
        repo_succeeded = True
        for manifest in repo["manifests"]:
            full_path = _resolve_manifest_path(manifest["path"])
            for job in manifest["jobs"]:
                if self_unit and primary_unit(job) == self_unit:
                    continue  # never disable/enable the running web UI via toggle-all
                toggled_any = True
                key = f"{manifest['path']}:{job['name']}"
                tpref = job_target(state, manifest["path"], job["name"])
                results = do_enable(full_path, job, tpref) if new_enabled else do_disable(job)
                _flash_results(results, prefix=f"[{job['name']}] ")
                if _results_succeeded(results):
                    state.setdefault("jobs", {}).setdefault(key, {})["enabled"] = new_enabled
                else:
                    repo_succeeded = False
        # Always mark enabled on enable-all; skip marking disabled if no jobs were toggled
        # (avoids setting a self-unit-only repo to disabled during disable-all)
        if repo_succeeded and (new_enabled or toggled_any):
            state.setdefault("repos", {})[repo_name] = {"enabled": new_enabled}

    save_state(state)
    return redirect(url_for("index"))


@app.post("/toggle/target/global")
def toggle_target_global():
    state = load_state()
    requested = request.form.get("_t", "").strip()
    new = (
        requested
        if requested in ("systemd", "cron")
        else ("cron" if global_target(state) == "systemd" else "systemd")
    )
    state["global_target"] = new
    save_state(state)
    flash(f"Global target set to {new}.", "success")
    return redirect(url_for("index"))


# ---------------------------------------------------------------------------
# Routes — per-repo / per-job
# ---------------------------------------------------------------------------


@app.post("/toggle/repo/<repo_name>")
def toggle_repo(repo_name: str):
    state = load_state()
    currently_on = repo_enabled(state, repo_name)
    repos = scan_repos()
    repo = repos.get(repo_name, {})

    attempted = False
    repo_succeeded = True
    for manifest in repo.get("manifests", []):
        full_path = _resolve_manifest_path(manifest["path"])
        for job in manifest["jobs"]:
            attempted = True
            key = f"{manifest['path']}:{job['name']}"
            tpref = job_target(state, manifest["path"], job["name"])
            results = do_disable(job) if currently_on else do_enable(full_path, job, tpref)
            _flash_results(results, prefix=f"[{job['name']}] ")
            if _results_succeeded(results):
                state.setdefault("jobs", {}).setdefault(key, {})["enabled"] = not currently_on
            else:
                repo_succeeded = False

    if attempted and repo_succeeded:
        state.setdefault("repos", {})[repo_name] = {"enabled": not currently_on}
    elif not attempted:
        flash(f"No jobs found for repository {repo_name!r}; no state changed.", "error")
    save_state(state)
    return redirect(url_for("index"))


@app.post("/toggle/job")
def toggle_job():
    mpath = request.form["manifest_path"]
    jname = request.form["job_name"]
    state = load_state()
    currently_on = job_enabled(state, mpath, jname)

    repos = scan_repos()
    job_data = next(
        (
            j
            for repo in repos.values()
            for m in repo["manifests"]
            if m["path"] == mpath
            for j in m["jobs"]
            if j["name"] == jname
        ),
        None,
    )
    if job_data:
        full_path = _resolve_manifest_path(mpath)
        tpref = job_target(state, mpath, jname)
        results = do_disable(job_data) if currently_on else do_enable(full_path, job_data, tpref)
        _flash_results(results)
        if _results_succeeded(results):
            key = f"{mpath}:{jname}"
            state.setdefault("jobs", {}).setdefault(key, {})["enabled"] = not currently_on
    else:
        flash(f"Job {jname!r} was not found; no state changed.", "error")
    save_state(state)
    return redirect(url_for("index"))


def do_restart(job: dict) -> list[tuple[str, int, str]]:
    unit = primary_unit(job)
    scope = job.get("scope", "user")
    if _scheduler_backend() == "launchd":
        if scope != "user":
            return [
                (
                    "launchctl kickstart",
                    78,
                    "system-scope launchd jobs are unsupported and were refused",
                )
            ]
        service = _launchd_service(unit)
        rc, out = _launchctl("kickstart", "-k", service, scope=scope)
        return [(f"launchctl kickstart -k {service}", rc, out)]
    if _scheduler_backend() == "systemd":
        rc, out = _systemctl("restart", unit, scope=scope)
        return [(f"systemctl restart {unit}", rc, out)]
    return [("scheduler restart", 78, "unsupported scheduler backend; no action taken")]


def _find_job(mpath: str, jname: str) -> tuple[str, dict] | None:
    for repo_name, repo in scan_repos().items():
        for manifest in repo["manifests"]:
            if manifest["path"] != mpath:
                continue
            for job in manifest["jobs"]:
                if job["name"] == jname:
                    return repo_name, job
    return None


@app.post("/restart/job")
def restart_job():
    found = _find_job(request.form["manifest_path"], request.form["job_name"])
    if found:
        _flash_results(do_restart(found[1]))
    return redirect(url_for("index"))


@app.post("/toggle/target/job")
def toggle_target_job():
    """Switch a job between systemd and cron, re-installing if enabled."""
    mpath = request.form["manifest_path"]
    jname = request.form["job_name"]
    state = load_state()
    key = f"{mpath}:{jname}"
    current = job_target(state, mpath, jname)
    requested = request.form.get("_t", "").strip()
    new_target = (
        requested
        if requested in ("systemd", "cron")
        else ("cron" if current == "systemd" else "systemd")
    )
    # Validate the job actually supports the requested target
    repos = scan_repos()
    job_data = next(
        (
            j
            for repo in repos.values()
            for m in repo["manifests"]
            if m["path"] == mpath
            for j in m["jobs"]
            if j["name"] == jname
        ),
        None,
    )
    if (
        job_data
        and new_target == "systemd"
        and not job_data.get("timer")
        and job_data.get("service_type") == "oneshot"
    ):
        flash(
            f"{jname}: no [jobs.timer] section — add one to the manifest to use systemd timer.",
            "error",
        )
        return redirect(url_for("index"))

    if job_data is None:
        flash(f"Job {jname!r} was not found; target was not changed.", "error")
        return redirect(url_for("index"))
    if new_target == current:
        flash(f"{jname} already uses the {current} target.", "success")
        return redirect(url_for("index"))

    # If currently enabled, treat the scheduler swap as a small transaction.
    if job_enabled(state, mpath, jname):
        disable_results = do_disable(job_data)
        _flash_results(disable_results)
        if not _results_succeeded(disable_results):
            return redirect(url_for("index"))

        full_path = _resolve_manifest_path(mpath)
        enable_results = do_enable(full_path, job_data, new_target)
        _flash_results(enable_results)
        if not _results_succeeded(enable_results):
            rollback_results = do_enable(full_path, job_data, current)
            _flash_results(rollback_results, prefix="[rollback] ")
            if not _results_succeeded(rollback_results):
                job_state = state.setdefault("jobs", {}).setdefault(key, {})
                job_state["target"] = current
                job_state["enabled"] = False
                save_state(state)
            return redirect(url_for("index"))

    state.setdefault("jobs", {}).setdefault(key, {})["target"] = new_target
    save_state(state)
    return redirect(url_for("index"))


# ---------------------------------------------------------------------------
# Routes — edit
# ---------------------------------------------------------------------------


@app.post("/edit/job")
def edit_job():
    mpath = request.form["manifest_path"]
    jname = request.form["job_name"]

    full_path = _resolve_manifest_path(mpath)
    doc = tomlkit.loads(full_path.read_text())

    for job in doc.get("jobs", []):
        if str(job.get("name", "")) != jname:
            continue

        def _set(field: str, _job: dict = job) -> None:
            val = request.form.get(field, "").strip()
            if val:
                _job[field] = val

        _set("description")
        _set("exec_start")
        _set("working_directory")

        if job.get("timer"):
            timer = job["timer"]
            timer_kind = str(timer.get("kind", "")).strip()
            on_calendar = request.form.get("on_calendar", "").strip()
            on_boot_sec = request.form.get("on_boot_sec", "").strip()
            on_unit_active_sec = request.form.get("on_unit_active_sec", "").strip()
            if timer_kind == "calendar" and on_calendar:
                timer["on_calendar"] = on_calendar
            if timer_kind == "interval":
                if on_boot_sec:
                    timer["on_boot_sec"] = on_boot_sec
                if on_unit_active_sec:
                    timer["on_unit_active_sec"] = on_unit_active_sec
        if job.get("cron") and request.form.get("cron_expression", "").strip():
            job["cron"]["expression"] = request.form["cron_expression"].strip()

        provider_env_key = request.form.get("provider_env_key", "").strip()
        model_env_key = request.form.get("model_env_key", "").strip()
        if provider_env_key or model_env_key:
            if not job.get("environment"):
                job["environment"] = tomlkit.table()
            env_table = job["environment"]
            if provider_env_key:
                env_table[provider_env_key] = (
                    request.form.get("provider_value", "").strip() or "auto"
                )
            if model_env_key:
                env_table[model_env_key] = request.form.get("model_value", "").strip()
        break

    full_path.write_text(tomlkit.dumps(doc))
    flash(f"Saved changes to {jname}.", "success")
    return redirect(url_for("index"))


# ---------------------------------------------------------------------------
# Routes — job details API + log viewer
# ---------------------------------------------------------------------------


@app.get("/api/job-details")
def job_details():
    unit = request.args.get("unit", "").strip()
    job_name = request.args.get("job_name", "").strip()
    scope = request.args.get("scope", "user")
    if not unit:
        return jsonify({"error": "missing unit"}), 400

    if _scheduler_backend() == "launchd":
        if scope != "user":
            return (
                jsonify({"error": "launchd system scope is unsupported and was refused"}),
                400,
            )
        if not job_name:
            return jsonify({"error": "missing manifest job_name for launchd job"}), 400
        try:
            if resolve_launchd_label(job_name, unit) != unit:
                return (
                    jsonify({"error": "launchd label does not match manifest job_name"}),
                    400,
                )
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        rc, launchd_out = _launchctl("print", _launchd_service(unit), scope=scope)
        state_match = re.search(r"(?m)^\s*state\s*=\s*([^\s]+)", launchd_out)
        exit_match = re.search(r"(?m)^\s*last exit code\s*=\s*(-?\d+)", launchd_out)
        state = state_match.group(1) if state_match else ("not-loaded" if rc else "loaded")
        _, log_out = _launchd_log_lines(unit, job_name=job_name, scope=scope, limit=500)
        recent = [line for line in log_out.splitlines() if line.strip()]
        recent_entries = [
            {"text": line, "level": _journal_line_level(line)} for line in recent[-40:]
        ]
        last_success: str | None = None
        last_warning: str | None = None
        last_failure: str | None = None
        for line in recent:
            level = _journal_line_level(line)
            if _journal_line_counts_as_success(line):
                last_success = _journal_timestamp(line)
            elif level == "warn":
                last_warning = _journal_timestamp(line)
            elif level == "fail":
                last_failure = _journal_timestamp(line)
        return jsonify(
            {
                "unit": unit,
                "scope": scope,
                "result": state,
                "last_active": "",
                "last_inactive": "",
                "last_exit_code": exit_match.group(1) if exit_match else "",
                "n_restarts": "",
                "last_success": last_success,
                "last_warning": last_warning,
                "last_failure": last_failure,
                "recent_entries": recent_entries,
                "recent_lines": recent[-40:],
                "log_url": url_for("job_logs", unit=unit, scope=scope, job_name=job_name),
            }
        )

    props = [
        "Result",
        "ActiveEnterTimestamp",
        "InactiveEnterTimestamp",
        "InactiveExitTimestamp",
        "ExecMainStartTimestamp",
        "ExecMainStatus",
        "ExecMainExitTimestamp",
        "NRestarts",
    ]
    # Execution properties live on the service unit, not the timer
    show_unit = unit[:-6] + ".service" if unit.endswith(".timer") else unit
    rc, show_out = _systemctl("show", show_unit, f"--property={','.join(props)}", scope=scope)
    info = parse_show_properties(show_out)
    timer_info: dict[str, str] = {}
    if unit.endswith(".timer"):
        _, timer_out = _systemctl("show", unit, "--property=LastTriggerUSec", scope=scope)
        timer_info = parse_show_properties(timer_out)

    last_started = _first_systemd_timestamp(
        info.get("ActiveEnterTimestamp", ""),
        info.get("ExecMainStartTimestamp", ""),
        info.get("InactiveExitTimestamp", ""),
        timer_info.get("LastTriggerUSec", ""),
    )
    last_finished = _first_systemd_timestamp(
        info.get("InactiveEnterTimestamp", ""),
        info.get("ExecMainExitTimestamp", ""),
    )

    # Build journal args covering both timer and service units
    unit_flags: list[str] = []
    for u in _log_units(unit):
        unit_flags.extend(["-u", u])

    # Recent journal lines (last 40)
    _, log_out = _journalctl(*unit_flags, "-n", "40", "--no-pager", "-o", "short-iso", scope=scope)
    recent = [ln for ln in log_out.splitlines() if ln.strip()]
    recent_entries = [{"text": ln, "level": _journal_line_level(ln)} for ln in recent]

    # Scan journal for last success and last failure timestamps
    _, scan_out = _journalctl(
        *unit_flags, "-n", "500", "--no-pager", "-o", "short-iso", scope=scope
    )
    last_success: str | None = None
    last_warning: str | None = None
    last_failure: str | None = None
    for line in scan_out.splitlines():
        level = _journal_line_level(line)
        if _journal_line_counts_as_success(line):
            last_success = _journal_timestamp(line)
        elif level == "warn":
            last_warning = _journal_timestamp(line)
        elif level == "fail":
            last_failure = _journal_timestamp(line)

    return jsonify(
        {
            "unit": unit,
            "scope": scope,
            "result": info.get("Result", ""),
            "last_active": last_started,
            "last_inactive": last_finished,
            "last_exit_code": info.get("ExecMainStatus", ""),
            "n_restarts": info.get("NRestarts", ""),
            "last_success": last_success,
            "last_warning": last_warning,
            "last_failure": last_failure,
            "recent_entries": recent_entries,
            "recent_lines": recent,
            "log_url": f"/logs/{unit}?scope={scope}",
        }
    )


def _ecu_binary() -> str | None:
    """The `ecu` command: CLOCKWORK_ECU_BIN, else PATH, else the user bin directory."""
    configured = os.environ.get("CLOCKWORK_ECU_BIN", "").strip()
    for candidate in (
        configured,
        shutil.which("ecu") or "",
        str(Path.home() / ".local/bin/ecu"),
    ):
        if candidate and os.access(candidate, os.X_OK):
            return candidate
    return None


def _ecu_status() -> tuple[dict | None, str]:
    """`ecu status --json` as a document, or (None, why it is unavailable)."""
    binary = _ecu_binary()
    if binary is None:
        return None, "the ecu command was not found (set CLOCKWORK_ECU_BIN)"
    rc, out = _run(binary, "status", "--json", timeout=20)
    try:
        document = json.loads(out)
    except ValueError:
        document = None
    if rc != 0 or not isinstance(document, dict):
        return None, out.splitlines()[-1] if out else f"ecu status exited {rc}"
    return document, ""


@app.get("/api/ecu")
def api_ecu():
    document, error = _ecu_status()
    if document is None:
        return jsonify({"error": error}), 503
    return jsonify(document)


@app.get("/ecu")
def ecu_page():
    document, error = _ecu_status()
    return render_template("ecu.html", ecu=document, error=error)


LISTENING_FILE = integrations.configured_path(
    "listening_summary", "CLOCKWORK_LISTENING_FILE"
) or Path("listening-summary-not-configured.json")
LISTENING_DB_FILE = Path(
    os.environ.get("CLOCKWORK_LISTENING_DB_FILE", LISTENING_FILE.with_name("plays.sqlite"))
)
LISTENING_WINDOWS = (
    ("all", "All time"),
    ("730d", "Last 2 years"),
    ("365d", "Last year"),
    ("180d", "Last 6 months"),
    ("90d", "Last 90 days"),
    ("30d", "Last 30 days"),
    ("7d", "Last 7 days"),
)
_LISTENING_WINDOW_DAYS = {key: int(key[:-1]) for key, _label in LISTENING_WINDOWS if key != "all"}
_LISTENING_WINDOW_LABELS = dict(LISTENING_WINDOWS)
_WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def _listening_summary() -> tuple[dict | None, str]:
    """the listening tracker's summary.json as a document, or (None, why it is unavailable)."""
    try:
        document = json.loads(LISTENING_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return (
            None,
            "no summary yet: run the listening tracker's `poll --summary`",
        )
    except (OSError, ValueError) as exc:
        return None, f"the summary could not be read ({type(exc).__name__})"
    if not isinstance(document, dict) or "windows" not in document:
        return None, "the summary is not a listening-tracker summary"
    return document, ""


def _spotify_now_playing() -> dict | None:
    """Read Spotify's current playback using the listening tracker's owner-only fresh token."""
    token_file = integrations.configured_path("listening_token", "CLOCKWORK_LISTENING_TOKEN_FILE")
    if token_file is None:
        return None
    try:
        token = str(json.loads(token_file.read_text(encoding="utf-8")).get("access_token") or "")
        import urllib.request

        request = urllib.request.Request(
            "https://api.spotify.com/v1/me/player/currently-playing",
            headers={"Authorization": f"Bearer {token}"},
        )
        with urllib.request.urlopen(request, timeout=4) as response:  # noqa: S310
            payload = json.loads(response.read().decode("utf-8") or "{}")
    except Exception:
        return None
    item = payload.get("item") if isinstance(payload, dict) else None
    if not payload.get("is_playing") or not isinstance(item, dict):
        return None
    artists = item.get("artists") if isinstance(item.get("artists"), list) else []
    return {
        "name": str(item.get("name") or "Unknown track"),
        "artist": ", ".join(str(a.get("name") or "") for a in artists if isinstance(a, dict)),
        "url": str((item.get("external_urls") or {}).get("spotify") or ""),
    }


def _bars(values: list[tuple[str, int]]) -> list[dict]:
    """Labelled counts with their height as a percentage of the largest."""
    peak = max((v for _, v in values), default=0) or 1
    return [
        {"label": label, "value": value, "pct": round(100 * value / peak, 1)}
        for label, value in values
    ]


def _listening_timeline(
    document: dict,
    window: str,
    custom_start: datetime.date | None = None,
    custom_end: datetime.date | None = None,
) -> tuple[list[dict], str, str, list[dict]]:
    """Calendar-aligned listening counts for the selected range.

    New listening-tracker summaries include sparse local ``by_day`` counts.  Zero-fill the selected range so
    the line's spacing reflects time rather than only the days on which the user listened.  The
    month fallback keeps existing summaries readable until the next tracker refresh.
    """

    counts: dict[datetime.date, int] = {}
    for label, value in document.get("by_day", {}).items():
        try:
            counts[datetime.date.fromisoformat(label)] = int(value)
        except (TypeError, ValueError):
            continue
    if not counts:
        for label, value in document.get("by_month", {}).items():
            try:
                counts[datetime.date.fromisoformat(f"{label}-01")] = int(value)
            except (TypeError, ValueError):
                continue
    try:
        today = (
            datetime.datetime.fromisoformat(
                str(document.get("generated") or "").replace("Z", "+00:00")
            )
            .astimezone()
            .date()
        )
    except ValueError:
        today = datetime.datetime.now().astimezone().date()
    days = _LISTENING_WINDOW_DAYS.get(window)
    if custom_start:
        range_start = custom_start
    elif days:
        range_start = today - datetime.timedelta(days=days - 1)
    else:
        try:
            range_start = (
                datetime.datetime.fromisoformat(
                    str(document.get("first") or "").replace("Z", "+00:00")
                )
                .astimezone()
                .date()
            )
        except ValueError:
            range_start = min(counts, default=today)
    range_end = custom_end or today
    span_days = (range_end - range_start).days + 1
    if span_days >= 730:
        unit, title = "month", "Monthly plays"
    elif span_days >= 180:
        unit, title = "week", "Weekly plays"
    else:
        unit, title = "day", "Daily plays"

    def bucket(day: datetime.date) -> datetime.date:
        if unit == "month":
            return day.replace(day=1)
        if unit == "week":
            return day - datetime.timedelta(days=day.weekday())
        return day

    start, end = bucket(range_start), bucket(range_end)
    grouped: dict[datetime.date, int] = {}
    for day, value in counts.items():
        if range_start <= day <= range_end:
            key = bucket(day)
            grouped[key] = grouped.get(key, 0) + value
    values: list[tuple[str, int]] = []
    current = start
    while current <= end:
        values.append((current.isoformat(), grouped.get(current, 0)))
        if unit == "month":
            current = (current.replace(day=28) + datetime.timedelta(days=4)).replace(day=1)
        elif unit == "week":
            current += datetime.timedelta(days=7)
        else:
            current += datetime.timedelta(days=1)
    timeline = _bars(values)
    peak = max((point["value"] for point in timeline), default=0) or 1
    if len(timeline) == 1:
        points = f"50,{100 - 100 * timeline[0]['value'] / peak:.1f}"
    else:
        points = " ".join(
            f"{100 * index / (len(timeline) - 1):.2f},{100 - 100 * point['value'] / peak:.2f}"
            for index, point in enumerate(timeline)
        )
    tick_indices = sorted({0, len(timeline) // 2, len(timeline) - 1})
    tick_days = [datetime.date.fromisoformat(timeline[index]["label"]) for index in tick_indices]
    tick_labels = [
        str(day.year) if unit == "month" else f"{day.strftime('%b')} {day.day}" for day in tick_days
    ]
    if len(set(tick_labels)) != len(tick_labels):
        tick_labels = [day.strftime("%b %Y") for day in tick_days]
    ticks: list[dict] = []
    for index, _day, label in zip(tick_indices, tick_days, tick_labels, strict=True):
        x = 50 if len(timeline) == 1 else round(100 * index / (len(timeline) - 1), 2)
        ticks.append(
            {
                "label": label,
                "x": x,
                "edge": (
                    "start" if index == 0 else "end" if index == len(timeline) - 1 else "middle"
                ),
            }
        )
    return timeline, points, title, ticks


def _listening_custom_metrics(
    document: dict, start: datetime.date, end: datetime.date
) -> tuple[int, float]:
    """Count eligible plays and listened hours from the listening tracker's private daily aggregates."""

    plays = milliseconds = 0
    for label, value in document.get("by_day", {}).items():
        try:
            if start <= datetime.date.fromisoformat(label) <= end:
                plays += int(value)
        except (TypeError, ValueError):
            continue
    for label, value in document.get("by_day_ms", {}).items():
        try:
            if start <= datetime.date.fromisoformat(label) <= end:
                milliseconds += int(value)
        except (TypeError, ValueError):
            continue
    return plays, round(milliseconds / 3_600_000, 1)


def _listening_custom_stats(start: datetime.date, end: datetime.date, limit: int = 10) -> dict:
    """Compute a custom slice directly from the listening tracker's owner-only SQLite history, read-only."""
    start_at = datetime.datetime.combine(start, datetime.time.min).astimezone(datetime.UTC)
    end_at = datetime.datetime.combine(
        end + datetime.timedelta(days=1), datetime.time.min
    ).astimezone(datetime.UTC)
    uri = LISTENING_DB_FILE.resolve().as_uri() + "?mode=ro"
    with sqlite3.connect(uri, uri=True) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT played_at, uri, kind, name, artist, album, duration_ms, ms_played FROM plays "
            "WHERE played_at >= ? AND played_at < ? ORDER BY played_at",
            (start_at.strftime("%Y-%m-%dT%H:%M:%SZ"), end_at.strftime("%Y-%m-%dT%H:%M:%SZ")),
        ).fetchall()

    def lead(value: str) -> str:
        return value.split(", ")[0] if value else ""

    eligible = [row for row in rows if row["ms_played"] is None or row["ms_played"] >= 30_000]
    tracks = Counter(row["uri"] for row in eligible if row["kind"] == "track")
    names = {row["uri"]: (row["name"], lead(row["artist"])) for row in eligible}
    artists = Counter(
        lead(row["artist"]) for row in eligible if row["kind"] == "track" and row["artist"]
    )
    albums = Counter(
        (row["album"], lead(row["artist"]))
        for row in eligible
        if row["kind"] == "track" and row["album"]
    )
    local = [
        datetime.datetime.fromisoformat(row["played_at"].replace("Z", "+00:00")).astimezone()
        for row in eligible
    ]
    milliseconds = sum(
        (row["ms_played"] if row["ms_played"] is not None else row["duration_ms"]) or 0
        for row in rows
    )
    return {
        "plays": len(eligible),
        "hours": round(milliseconds / 3_600_000, 1),
        "tracks": [
            {"name": names[uri][0], "artist": names[uri][1], "uri": uri, "plays": plays}
            for uri, plays in tracks.most_common(limit)
        ],
        "artists": [{"name": name, "plays": plays} for name, plays in artists.most_common(limit)],
        "albums": [
            {"name": album, "artist": artist, "plays": plays}
            for (album, artist), plays in albums.most_common(limit)
        ],
        "by_hour": [sum(stamp.hour == hour for stamp in local) for hour in range(24)],
        "by_weekday": [sum(stamp.weekday() == day for stamp in local) for day in range(7)],
        "recent": [
            {
                "played_at": row["played_at"],
                "name": row["name"],
                "artist": lead(row["artist"]),
                "album": row["album"],
            }
            for row in reversed(rows[-25:])
        ],
    }


def _listening_view(
    document: dict,
    window: str,
    custom_start: datetime.date | None = None,
    custom_end: datetime.date | None = None,
) -> dict:
    chosen = document["windows"].get(window) or document["windows"]["all"]
    active_window = window if window in document["windows"] else "all"
    timeline, timeline_points, timeline_title, timeline_ticks = _listening_timeline(
        document, active_window, custom_start, custom_end
    )

    def ranked(rows: list[dict]) -> list[dict]:
        peak = max((r["plays"] for r in rows), default=0) or 1
        return [{**r, "pct": round(100 * r["plays"] / peak, 1)} for r in rows]

    custom = None
    plays, hours = chosen["plays"], chosen["hours"]
    if custom_start and custom_end:
        custom = _listening_custom_stats(custom_start, custom_end)
        plays, hours = custom["plays"], custom["hours"]
    tracks = ranked((custom or chosen)["tracks"])
    artists = ranked((custom or chosen)["artists"])
    for track in tracks:
        uri = str(track.get("uri") or "")
        match = re.fullmatch(r"spotify:track:([A-Za-z0-9]{22})", uri)
        query = f"{track['artist']} {track['name']}".strip()
        track["spotify_url"] = (
            f"https://open.spotify.com/track/{match.group(1)}"
            if match
            else "https://open.spotify.com/search/" + urllib.parse.quote(query)
        )
    for artist in artists:
        artist["spotify_url"] = "https://open.spotify.com/search/" + urllib.parse.quote(
            artist["name"]
        )
    albums = ranked((custom or chosen)["albums"])
    for album in albums:
        album["spotify_url"] = "https://open.spotify.com/search/" + urllib.parse.quote(
            f"{album['artist']} {album['name']}".strip()
        )
    return {
        "window": "custom" if custom_start else active_window,
        "summary_window": active_window,
        "plays": plays,
        "hours": hours,
        "tracks": tracks,
        "artists": artists,
        "albums": albums,
        "hours_of_day": _bars(
            [(str(h), n) for h, n in enumerate((custom or document).get("by_hour", []))]
        ),
        "weekdays": _bars(
            list(zip(_WEEKDAYS, (custom or document).get("by_weekday", []), strict=False))
        ),
        "timeline": timeline,
        "timeline_points": timeline_points,
        "timeline_title": timeline_title,
        "timeline_ticks": timeline_ticks,
        "window_label": _LISTENING_WINDOW_LABELS.get(active_window, "All time"),
        "custom_start": custom_start.isoformat() if custom_start else "",
        "custom_end": custom_end.isoformat() if custom_end else "",
        "metrics_label": (
            "Custom range"
            if custom_start
            else _LISTENING_WINDOW_LABELS.get(active_window, "All time")
        ),
        "hour_peak": max((custom or document).get("by_hour", []) or [0]),
        "weekday_peak": max((custom or document).get("by_weekday", []) or [0]),
        "timeline_peak": max((point["value"] for point in timeline), default=0),
        "recent": (custom or document).get("recent", [])[:15],
    }


@app.get("/api/listening")
def api_listening():
    document, error = _listening_summary()
    if document is None:
        return jsonify({"error": error}), 503
    return jsonify(document)


@app.get("/api/listening/top")
def api_listening_top():
    """One page of ranked local listening history for infinite-scroll panels."""
    kind = request.args.get("kind", "")
    if kind not in {"tracks", "artists", "albums"}:
        abort(400)
    offset = max(0, request.args.get("offset", 0, type=int) or 0)
    limit = min(50, max(1, request.args.get("limit", 20, type=int) or 20))
    start_value, end_value = request.args.get("start", ""), request.args.get("end", "")
    try:
        end = (
            datetime.date.fromisoformat(end_value) if end_value else datetime.datetime.now().date()
        )
        start = datetime.date.fromisoformat(start_value) if start_value else None
    except ValueError:
        abort(400)
    if start is None:
        days = _LISTENING_WINDOW_DAYS.get(request.args.get("window", "all"))
        start = end - datetime.timedelta(days=days - 1) if days else datetime.date(1970, 1, 1)
    stats = _listening_custom_stats(start, end, 100_000)
    rows = stats[kind]
    peak = max((row["plays"] for row in rows), default=1) or 1
    page = [
        {**row, "pct": round(100 * row["plays"] / peak, 1)} for row in rows[offset : offset + limit]
    ]
    return jsonify({"rows": page, "more": offset + limit < len(rows)})


@app.get("/listening")
def listening_page():
    document, error = _listening_summary()
    window = request.args.get("window", "all")
    range_error = ""
    custom_start = custom_end = None
    start_value, end_value = request.args.get("start", ""), request.args.get("end", "")
    if start_value or end_value:
        try:
            custom_start = datetime.date.fromisoformat(start_value)
            custom_end = datetime.date.fromisoformat(end_value)
            if custom_start > custom_end:
                raise ValueError
        except ValueError:
            range_error = "Enter both custom dates as a valid range (start on or before end)."
            custom_start = custom_end = None
    view = _listening_view(document, window, custom_start, custom_end) if document else None
    return render_template(
        "listening.html",
        summary=document,
        view=view,
        error=error,
        range_error=range_error,
        windows=LISTENING_WINDOWS,
        now_playing=_spotify_now_playing(),
    )


_SCHEDULE_UNIT_PROPS = ("Id", "ActiveState", "Result", "ExecMainStatus")


def _timer_rows(scope: str, now: float) -> list[dict]:
    """Every timer in one scope with the last outcome of the service it starts."""
    flags = ["--user"] if scope == "user" else []
    rc, out = _run("systemctl", *flags, "list-timers", "--all", "--output=json", timeout=20)
    try:
        timers = json.loads(out)
    except ValueError:
        return []
    if rc != 0 or not isinstance(timers, list):
        return []
    units = sorted({t.get("activates") for t in timers if t.get("activates")})
    props: dict[str, dict[str, str]] = {}
    if units:
        show = ["systemctl", *flags, "show", *units]
        for name in _SCHEDULE_UNIT_PROPS:
            show += ["-p", name]
        _, shown = _run(*show, timeout=20)
        for block in shown.split("\n\n"):
            fields = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
            if fields.get("Id"):
                props[fields["Id"]] = fields
    rows = []
    for timer in timers:
        unit = timer.get("activates") or ""
        fields = props.get(unit, {})
        next_us, last_us = timer.get("next") or 0, timer.get("last") or 0
        state, result = fields.get("ActiveState", ""), fields.get("Result", "")
        if state in {"active", "activating"}:
            status = "running"
        elif state == "failed" or result not in {"", "success"}:
            status = "failed"
        elif not last_us:
            status = "never run"
        else:
            status = "ok"
        rows.append(
            {
                "scope": scope,
                "timer": timer.get("unit", ""),
                "unit": unit,
                "next_epoch": next_us / 1e6 if next_us else None,
                "next_label": (
                    datetime.datetime.fromtimestamp(next_us / 1e6).strftime("%a %b %d %H:%M")
                    if next_us
                    else ""
                ),
                "in_seconds": round(next_us / 1e6 - now) if next_us else None,
                "last_epoch": last_us / 1e6 if last_us else None,
                "ago_seconds": round(now - last_us / 1e6) if last_us else None,
                "status": status,
                "result": result,
            }
        )
    return rows


def _schedule() -> list[dict]:
    """All timers, soonest first; timers with no next run go last."""
    now = time.time()
    rows = _timer_rows("user", now) + _timer_rows("system", now)
    return sorted(rows, key=lambda r: (r["next_epoch"] is None, r["next_epoch"] or 0, r["timer"]))


def _clockwork_origin(default: str) -> str:
    """Clockwork's own origin from the registry, so links from other sites are absolute."""
    for _, cards in _load_portal_groups():
        for card in cards:
            if card.get("name") == "clockwork-web" and str(card.get("url", "")).startswith("http"):
                return str(card["url"])
    return default


def _site_nav_document(default_origin: str) -> dict:
    groups = _site_service_groups(_load_portal_groups())
    return site_chrome.build_nav(_clockwork_origin(default_origin), groups, themes_admin.labels())


def _publish_site_chrome() -> bool:
    """Write the shared top bar's files for services outside Clockwork (when the
    directory the shared Caddy serves exists)."""
    with app.test_request_context("/", base_url="https://clockwork.invalid/"):
        return site_chrome.publish_everywhere(_site_nav_document("https://clockwork.invalid/"))


def _publish_site_chrome_quietly() -> None:
    try:
        _publish_site_chrome()
    except Exception as exc:  # the periodic publisher retries
        print(f"clockwork-web  could not publish the site top bar: {exc}", file=sys.stderr)


def _publish_site_chrome_forever(interval: float = 300.0) -> None:
    while True:
        try:
            _publish_site_chrome()
        except Exception as exc:  # keep the loop alive; the next pass retries
            print(
                f"clockwork-web  could not publish the site top bar: {exc}",
                file=sys.stderr,
            )
        time.sleep(interval)


@app.get("/api/site-nav")
def api_site_nav():
    return jsonify(_site_nav_document(request.host_url))


def _grandmaster_rows() -> list[dict]:
    state = load_state()
    self_unit = _self_unit()
    hidden = _home_hidden_services()
    card_names = {card["name"] for _, cards in _load_portal_groups() for card in cards}
    rows = []
    for repo_name, repo in scan_repos().items():
        for manifest in repo["manifests"]:
            for job in manifest["jobs"]:
                if not grandmaster.is_app(job):
                    continue
                job["scheduler_id"] = primary_unit(job)
                rows.append(
                    grandmaster.app_row(
                        repo_name,
                        manifest["path"],
                        job,
                        unit_status(job["scheduler_id"], scope=job.get("scope", "user")),
                        job_enabled(state, manifest["path"], job["name"]),
                        bool(self_unit and job["scheduler_id"] == self_unit),
                        home_card := grandmaster.home_card_name(job["name"], card_names),
                        home_card in hidden if home_card else False,
                    )
                )
    return rows


_GRANDMASTER_GATE = grandmaster.ActionGate()


def _grandmaster_actor() -> str:
    return request.headers.get("X-Forwarded-For", "").split(",")[0].strip() or (
        request.remote_addr or "unknown"
    )


def _grandmaster_audit(action: str, target: str, ok: bool, detail: str = "") -> None:
    grandmaster.audit(
        {
            "action": action,
            "target": target,
            "ok": ok,
            "detail": detail[:200],
            "from": _grandmaster_actor(),
        }
    )


def _grandmaster_apply(action: str, mpath: str, jname: str, confirm: object = "") -> dict:
    """Run one action on one app; returns {ok, steps, status}. Never touches the running UI."""
    found = _find_job(mpath, jname)
    if found is None or not grandmaster.is_app(found[1]):
        return {"ok": False, "name": jname, "steps": [["lookup", 404, "no such app"]]}
    job = found[1]
    unit = primary_unit(job)
    if _self_unit() and unit == _self_unit():
        return {
            "ok": False,
            "name": jname,
            "steps": [[action, 409, "this is the running web UI; change it from a terminal"]],
        }
    problem = grandmaster.confirmation_problem(action, jname, confirm, grandmaster.critical_apps())
    if problem:
        return {
            "ok": False,
            "name": jname,
            "steps": [[action, 409, problem]],
            "needs_confirm": True,
        }
    state = load_state()
    if action == "enable":
        results = do_enable(_resolve_manifest_path(mpath), job, job_target(state, mpath, jname))
    elif action == "disable":
        results = do_disable(job)
    else:
        results = do_restart(job)
    ok = _results_succeeded(results)
    if ok and action in ("enable", "disable"):
        state.setdefault("jobs", {}).setdefault(f"{mpath}:{jname}", {})["enabled"] = (
            action == "enable"
        )
        save_state(state)
    failure = next((out or cmd for cmd, rc, out in results if rc != 0), "")
    _grandmaster_audit(action, jname, ok, failure)
    return {"ok": ok, "name": jname, "steps": [list(step) for step in results]}


def _home_card_kind(card: dict) -> str:
    if card.get("placeholder"):
        return "placeholder"
    if card.get("link"):
        return "link"
    return "page" if str(card.get("url", "")).startswith("/") else "service"


def _grandmaster_home_cards() -> list[dict]:
    hidden = _home_hidden_services()
    rows = []
    for group, cards in _load_portal_groups():
        for card in cards:
            kind = _home_card_kind(card)
            rows.append(
                {
                    "group": group,
                    "name": card["name"],
                    "display": card.get("display", card["name"]),
                    "icon": card.get("icon", ""),
                    "url": card.get("url", ""),
                    "kind": kind,
                    "hidden": card["name"] in hidden,
                    "removable": kind in ("link", "placeholder"),
                    "pinned": card["name"] in home_cards.ALWAYS_SHOWN,
                }
            )
    return rows


def _home_cards_response(status: int = 200, **extra):
    return (
        jsonify({"ok": status < 400, "cards": _grandmaster_home_cards(), **extra}),
        status,
    )


@app.get("/api/grandmaster/home")
def api_grandmaster_home():
    return jsonify({"cards": _grandmaster_home_cards()})


@app.post("/api/grandmaster/home/hide")
def api_grandmaster_home_hide():
    """Body: {"name": card name, "hidden": bool}. Home only; the Services menu is unchanged."""
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or not isinstance(body.get("hidden"), bool):
        return _home_cards_response(400, error="send {name, hidden}")
    try:
        home_cards.set_hidden(
            str(body.get("name") or ""), body["hidden"], default=_home_hidden_default()
        )
    except home_cards.HomeCardError as exc:
        return _home_cards_response(400, error=str(exc))
    _grandmaster_audit("home-hide" if body["hidden"] else "home-show", str(body.get("name")), True)
    return _home_cards_response()


@app.post("/api/grandmaster/home/links")
def api_grandmaster_home_links_add():
    body = request.get_json(silent=True)
    try:
        taken = {card["name"] for _, cards in _load_portal_groups() for card in cards}
        card = home_cards.add_link(home_cards.prepare_link(body, taken))
    except home_cards.HomeCardError as exc:
        return _home_cards_response(400, error=str(exc))
    _grandmaster_audit("home-add-link", "link-" + card["id"], True, card["url"])
    return _home_cards_response(card=card)


@app.post("/api/grandmaster/home/remove")
def api_grandmaster_home_remove():
    """Body: {"name": card name}. Removes a link or placeholder card, never a real service."""
    body = request.get_json(silent=True)
    name = str(body.get("name") or "") if isinstance(body, dict) else ""
    try:
        if name.startswith("link-"):
            removed = home_cards.remove_link(name.removeprefix("link-"))
        elif name.startswith("placeholder-"):
            match = next(
                (
                    c
                    for c in placeholders.load(strict=True)
                    if "placeholder-" + c["id"].strip("/").replace("/", "-") == name
                ),
                None,
            )
            if match is None:
                raise home_cards.HomeCardError("no placeholder card with that name")
            removed = placeholders.remove(match["id"])
        else:
            raise home_cards.HomeCardError(
                "only link and placeholder cards can be removed; hide a service instead"
            )
    except (home_cards.HomeCardError, placeholders.PlaceholderError) as exc:
        return _home_cards_response(400, error=str(exc))
    _grandmaster_audit("home-remove", name, True)
    return _home_cards_response(card=removed)


@app.get("/api/grandmaster")
def api_grandmaster():
    return jsonify(
        {
            "generated_at": time.time(),
            "apps": _grandmaster_rows(),
            "system_units": _system_unit_rows(),
        }
    )


@app.get("/grandmaster")
def grandmaster_page():
    groups = grandmaster.group_by_repo(_grandmaster_rows())
    return render_template(
        "grandmaster.html",
        groups=groups,
        system_units=_system_unit_rows(),
        home_groups=_placeholder_groups(),
        deployable=sorted(
            {
                row["repo"]
                for _, rows in groups
                for row in rows
                if system_units.find_checkout(row["repo"])
            }
        ),
    )


@app.post("/api/grandmaster/<action>")
def api_grandmaster_action(action: str):
    """Body: {"manifest_path", "name", "confirm"?} for one app, or {"all": true, "repo"?, "dry_run"?}
    for every app (those in ``repo`` when given).

    Guardrails: the running UI is always skipped; critical apps need their name as ``confirm``
    to be disabled or restarted and are skipped by bulk changes; one change runs at a time;
    bulk changes are spaced apart; ``dry_run`` lists what a bulk change would touch; every
    change is written to the audit log."""
    if action not in grandmaster.ACTIONS:
        return jsonify({"error": f"unknown action {action!r}"}), 400
    body = request.get_json(silent=True) or {}
    if body.get("all"):
        critical = grandmaster.critical_apps()
        repo = body.get("repo")
        rows = _grandmaster_rows()
        candidates = [r for r in rows if (not repo or r["repo"] == repo) and not r["protected"]]
        if action == "restart":  # restart only what is running; do not start what was stopped
            candidates = [r for r in candidates if r["state"] == "running"]
        skipped = []
        if action in grandmaster.GUARDED_ACTIONS:
            skipped = [
                {"name": r["name"], "reason": "critical app: change it on its own row"}
                for r in candidates
                if r["name"] in critical
            ]
            candidates = [r for r in candidates if r["name"] not in critical]
        if body.get("dry_run"):
            return jsonify(
                {
                    "dry_run": True,
                    "targets": [r["name"] for r in candidates],
                    "skipped": skipped,
                }
            )
        entered, why = _GRANDMASTER_GATE.try_enter(bulk=True)
        if not entered:
            return jsonify({"ok": False, "error": why}), 429
        try:
            results = [
                _grandmaster_apply(action, r["manifest_path"], r["name"]) for r in candidates
            ]
        finally:
            _GRANDMASTER_GATE.leave()
        scope = f"all:{repo}" if repo else "all"
        _grandmaster_audit(
            f"bulk-{action}",
            scope,
            all(r["ok"] for r in results),
            f"{len(results)} app(s)",
        )
        return jsonify(
            {
                "ok": all(r["ok"] for r in results),
                "results": results,
                "skipped": skipped,
            }
        )
    mpath, name = body.get("manifest_path", ""), body.get("name", "")
    if not mpath or not name:
        return jsonify({"error": "manifest_path and name are required"}), 400
    entered, why = _GRANDMASTER_GATE.try_enter(bulk=False)
    if not entered:
        return jsonify({"ok": False, "name": name, "steps": [[action, 429, why]]}), 429
    try:
        result = _grandmaster_apply(action, mpath, name, body.get("confirm", ""))
    finally:
        _GRANDMASTER_GATE.leave()
    return jsonify(result), (200 if result["ok"] else 409 if result.get("needs_confirm") else 502)


def _system_unit_rows() -> list[dict]:
    rows = []
    for entry in system_units.load_units():
        status = unit_status(entry["unit"], scope="system")
        rows.append(
            {
                **entry,
                "active_state": status.get("active_state", ""),
                "state": grandmaster.state_label(status, True),
                "deployable": bool(entry["repo"] and system_units.find_checkout(entry["repo"])),
            }
        )
    return rows


@app.post("/api/grandmaster/system/restart")
def api_grandmaster_system_restart():
    """Body: {"name", "confirm"}. Restarts one allowlisted system unit through the sudoers rule.

    Only units listed in config/system-units.toml are accepted; a critical unit needs its name
    sent back as ``confirm``; one change runs at a time; the result is written to the audit log."""
    body = request.get_json(silent=True) or {}
    name = str(body.get("name", ""))
    entry = system_units.find_unit(system_units.load_units(), name)
    if entry is None:
        return (
            jsonify(
                {
                    "ok": False,
                    "name": name,
                    "steps": [["lookup", 404, "not an allowlisted system unit"]],
                }
            ),
            404,
        )
    if entry["critical"] and body.get("confirm") != name:
        problem = f"{name} is a critical unit: send its name as confirm to restart it"
        return (
            jsonify(
                {
                    "ok": False,
                    "name": name,
                    "needs_confirm": True,
                    "steps": [["restart", 409, problem]],
                }
            ),
            409,
        )
    entered, why = _GRANDMASTER_GATE.try_enter(bulk=False)
    if not entered:
        return jsonify({"ok": False, "name": name, "steps": [["restart", 429, why]]}), 429
    try:
        command = system_units.restart_command(entry["unit"])
        rc, out = _run(*command, timeout=60)
    finally:
        _GRANDMASTER_GATE.leave()
    ok = rc == 0
    _grandmaster_audit("system-restart", name, ok, "" if ok else out)
    return jsonify(
        {"ok": ok, "name": name, "steps": [[f"systemctl restart {entry['unit']}", rc, out]]}
    ), (200 if ok else 502)


@app.post("/api/grandmaster/deploy")
def api_grandmaster_deploy():
    """Body: {"repo"}. Fast-forwards the repo's checkout to origin/main, then restarts its user apps.

    Refuses unless the checkout is on main with a clean tree. System units and critical apps are
    never restarted here: the result lists them as ``restart_needed`` for their own button. The web
    UI itself is pulled but never restarted from its own page."""
    body = request.get_json(silent=True) or {}
    repo = str(body.get("repo", ""))
    checkout = system_units.find_checkout(repo)
    if checkout is None:
        return jsonify({"ok": False, "repo": repo, "detail": "no such checkout"}), 404
    entered, why = _GRANDMASTER_GATE.try_enter(bulk=False)
    if not entered:
        return jsonify({"ok": False, "repo": repo, "detail": why}), 429
    try:
        result = system_units.deploy(checkout)
        restarted: list[str] = []
        restart_needed = [u["name"] for u in system_units.load_units() if u["repo"] == repo]
        if result["ok"] and result["changed"]:
            critical, self_unit = grandmaster.critical_apps(), _self_unit()
            for row in _grandmaster_rows():
                if row["repo"] != repo or row["scope"] != "user":
                    continue
                if row["name"] in critical or (self_unit and row["unit"] == self_unit):
                    restart_needed.append(row["name"])
                    continue
                if row["state"] != "running":
                    continue
                found = _find_job(row["manifest_path"], row["name"])
                if found and _results_succeeded(do_restart(found[1])):
                    restarted.append(row["name"])
                else:
                    restart_needed.append(row["name"])
        elif not result["changed"]:
            restart_needed = []
    finally:
        _GRANDMASTER_GATE.leave()
    _grandmaster_audit(
        "deploy",
        repo,
        result["ok"],
        result["detail"] or f"{result['before']}..{result['after']} restarted {restarted}",
    )
    payload = {
        **result,
        "repo": repo,
        "restarted": restarted,
        "restart_needed": sorted(set(restart_needed)),
    }
    return jsonify(payload), (200 if result["ok"] else 409)


@app.get("/api/grandmaster/audit")
def api_grandmaster_audit():
    try:
        count = int(request.args.get("n", "50"))
    except ValueError:
        count = 50
    return jsonify({"entries": grandmaster.audit_tail(count)})


@app.get("/api/schedule")
def api_schedule():
    return jsonify({"generated_at": time.time(), "rows": _schedule()})


@app.get("/schedule")
def schedule_page():
    return render_template("schedule.html", rows=_schedule())


@app.get("/logs/<unit>")
def job_logs(unit: str):
    scope = request.args.get("scope", "user")
    job_name = request.args.get("job_name", "").strip()
    n = min(int(request.args.get("n", "500")), 2000)
    if _scheduler_backend() == "launchd":
        rc, out = _launchd_log_lines(unit, job_name=job_name, scope=scope, limit=n)
        lines = out.splitlines() if out else []
        if rc != 0 and out:
            lines = [out]
        return render_template("logs.html", unit=unit, scope=scope, lines=lines, n=n)
    unit_flags: list[str] = []
    for u in _log_units(unit):
        unit_flags.extend(["-u", u])
    _, out = _journalctl(*unit_flags, "-n", str(n), "--no-pager", "-o", "short-iso", scope=scope)
    lines = out.splitlines() if out else []
    return render_template("logs.html", unit=unit, scope=scope, lines=lines, n=n)


# ---------------------------------------------------------------------------
# Grocery — intake sync helpers
# ---------------------------------------------------------------------------

# Extra match tokens per grocery item name (lowercase).  Brand names, common
# OCR fragments, and singular/plural alternates that won't appear verbatim.
_GROCERY_ALIASES: dict[str, tuple[str, ...]] = {
    "beer": (
        "bud",
        "coors",
        "miller",
        "heineken",
        "corona",
        "modelo",
        "ale",
        "lager",
        "ipa",
        "stout",
        "pilsner",
        "busch",
        "natty",
        "michelob",
    ),
    "pop": (
        "cola",
        "pepsi",
        "coke",
        "sprite",
        "fanta",
        "soda",
        "7up",
        "canada dry",
        "mountain dew",
        "dr pepper",
        "ginger ale",
        "mt dew",
    ),
    "orange juice": ("tropicana", "simply orange", "minute maid", "oj"),
    "apple juice": ("motts", "mott"),
    "salmon": ("atlantic salmon", "sockeye", "pink salmon", "lox"),
    "shrimp": ("prawn",),
    "instant ramen": ("ramen", "maruchan", "nissin", "top ramen"),
    "avocado": ("hass", "avacado"),
    "potatoes": ("potato", "russet", "yukon"),
    "onions": ("onion",),
    "green beans": ("green bean", "string bean"),
    "salad": ("lettuce", "spinach", "romaine", "arugula", "mixed greens"),
    "bread": (
        "loaf",
        "sourdough",
        "ciabatta",
        "baguette",
        "wheat bread",
        "white bread",
    ),
    "bagels": ("bagel",),
    "chips": ("doritos", "lays", "pringles", "fritos", "cheetos", "tortilla chip"),
    "chocolate": ("choc", "cocoa", "hershey", "ghirardelli", "lindt", "dove"),
    "hot sauce": ("tabasco", "sriracha", "franks", "cholula"),
    "soy sauce": ("soy sauce",),
    "bbq sauce": ("bbq", "barbeque", "barbecue"),
    "caesar dressing": ("caesar",),
    "olive oil": ("evoo",),
    "cream cheese": ("philly", "philadelphia"),
    "coffee": ("folgers", "maxwell", "starbucks", "dunkin", "nescafe", "espresso"),
    "tea": ("lipton", "bigelow", "celestial", "chai"),
    "milk": (
        "dairy",
        "whole milk",
        "2 percent",
        "skim milk",
        "almond milk",
        "oat milk",
    ),
    "cheese": ("cheddar", "mozzarella", "gouda", "swiss", "parmesan", "brie", "feta"),
    "yogurt": ("greek yogurt", "chobani", "fage", "siggi"),
    "mushrooms": ("mushroom",),
    "peppers": ("bell pepper", "jalapeno", "habanero", "serrano"),
    "cherries": ("cherry",),
    "banana": ("bananas",),
    "apple": ("apples", "gala", "fuji", "granny smith", "honeycrisp"),
    "orange": ("oranges", "navel", "clementine", "mandarin"),
    "mango": ("mangos", "mangoes"),
    "kiwi": ("kiwis",),
    "chicken": (
        "poultry",
        "breast",
        "thigh",
        "drumstick",
        "tyson",
        "perdue",
        "rotisserie",
    ),
    "beef": ("ground beef", "steak", "sirloin", "ribeye", "chuck", "brisket", "angus"),
    "pork": ("bacon", "ham", "pork chop", "tenderloin", "ribs"),
    "sausage": ("bratwurst", "kielbasa", "chorizo", "andouille", "italian sausage"),
    "soup": ("broth", "bouillon", "ramen broth", "chowder", "bisque"),
    "rice": (
        "white rice",
        "brown rice",
        "basmati",
        "jasmine",
        "uncle bens",
        "uncle ben",
    ),
    "corn": (
        "sweet corn",
        "canned corn",
    ),
    "tomato": ("tomatoes", "roma", "cherry tomato", "beefsteak"),
    "garlic": ("minced garlic",),
    "jam": ("jelly", "preserves", "marmalade"),
    "eggs": ("egg",),
    "butter": ("margarine", "country crock", "land o lakes", "lurpak"),
    "mayo": ("mayonnaise", "hellmans", "best foods", "dukes"),
    "honey": ("raw honey",),
    "salt": ("sea salt", "kosher salt", "table salt"),
    "mustard": ("dijon",),
    "ketchup": ("heinz ketchup", "hunts ketchup"),
    "muffins": ("muffin",),
    "sake": ("sake",),
}

# ---------------------------------------------------------------------------
# Shopping — intake sync helpers
# ---------------------------------------------------------------------------

_SHOPPING_ALIASES: dict[str, tuple[str, ...]] = {
    "t-shirt": ("tee", "graphic tee"),
    "jeans": ("denim", "levi", "wrangler"),
    "shorts": ("board short", "gym short"),
    "jacket": ("coat", "parka", "windbreaker"),
    "hoodie": ("sweatshirt", "pullover"),
    "socks": ("sock",),
    "underwear": ("briefs", "boxers"),
    "shoes": ("shoe", "footwear"),
    "sneakers": ("nike", "adidas", "new balance", "jordan", "converse", "vans"),
    "boots": ("boot",),
    "hat": ("cap", "beanie"),
    "belt": ("leather belt",),
    "sweater": ("cardigan", "knit"),
    "pants": ("trousers", "slacks", "chinos"),
    "towels": ("towel",),
    "sheets": ("sheet set", "bed sheet"),
    "pillows": ("pillow",),
    "blanket": ("comforter", "throw"),
    "lamp": ("floor lamp", "table lamp"),
    "shelf": ("shelving", "bookcase"),
    "storage bins": ("storage box", "organizer"),
    "hangers": ("hanger",),
    "detergent": ("tide", "arm hammer", "persil", "gain"),
    "toilet paper": ("charmin", "cottonelle", "scott tissue"),
    "paper towels": ("bounty", "viva"),
    "trash bags": ("hefty", "glad bags"),
    "cleaning supplies": ("clorox", "lysol", "windex"),
    "lightbulbs": ("bulb", "led"),
    "batteries": ("duracell", "energizer"),
    "yoga mat": ("yoga mat",),
    "water bottle": ("hydro flask", "nalgene", "stanley"),
    "gym bag": ("duffel",),
    "backpack": ("rucksack",),
    "tent": ("camping tent",),
    "sleeping bag": ("sleep bag",),
    "sunscreen": ("sunblock", "spf"),
    "bug spray": ("insect repellent", "deet"),
    "bicycle": ("bike",),
    "helmet": ("bike helmet",),
}


def _norm_text(text: str) -> str:
    """Lowercase; keep only letters, digits, and spaces."""
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", " ", text.lower())).strip()


def _word_hits(grocery_word: str, desc_words: list[str]) -> bool:
    """Return True when grocery_word has an exact or stem match in desc_words."""
    gw = grocery_word.strip()
    if not gw or len(gw) < 3:
        return gw in desc_words
    for dw in desc_words:
        if gw == dw:
            return True
        # prefix overlap (handles 'potato'/'potatoes', 'mushroom'/'mushrooms')
        shorter, longer = (gw, dw) if len(gw) <= len(dw) else (dw, gw)
        if len(shorter) >= 4 and longer.startswith(shorter):
            return True
        # grocery word is a substring of a dense OCR token like "EGGS6CT"
        if len(gw) >= 4 and gw in dw:
            return True
    return False


def _item_matches_desc(
    item_name: str,
    description: str,
    aliases: dict[str, tuple[str, ...]] | None = None,
) -> bool:
    """Return True when *item_name* matches *description* (a receipt line).

    *aliases* defaults to _GROCERY_ALIASES when None.
    """
    desc_norm = _norm_text(description)
    desc_words = desc_norm.split()

    _aliases = _GROCERY_ALIASES if aliases is None else aliases
    item_lower = item_name.lower()
    candidates: list[str] = [item_lower, *_aliases.get(item_lower, ())]

    for candidate in candidates:
        cand_words = _norm_text(candidate).split()
        if not cand_words:
            continue
        if all(_word_hits(cw, desc_words) for cw in cand_words):
            return True
    return False


def _sync_from_intake(
    db_path: Path,
    data: dict,
    since: str | None = None,
) -> tuple[int, list[str]]:
    """Query intake for grocery receipts and mark matching items as stocked.

    Returns (items_marked, list_of_item_labels) so the caller can flash results.
    *since* is an ISO date string (YYYY-MM-DD); defaults to 30 days ago.

    Per-item receipt dedup: data["seen_receipts"] maps item_name_lower → list of
    receipt filenames already matched.  The same receipt can never re-trigger the
    same item, so manually unchecking an item is always respected — only a new
    receipt (different filename) will re-mark it.
    """
    import sqlite3
    from datetime import date, timedelta

    if not db_path.exists():
        return 0, []

    if since is None:
        since = (date.today() - timedelta(days=30)).isoformat()

    conn = sqlite3.connect(str(db_path))
    rows = conn.execute(
        """
        SELECT filename, items_json FROM receipts
        WHERE category LIKE 'grocery%'
          AND items_json IS NOT NULL
          AND items_json != '[]'
          AND scan_date >= ?
        ORDER BY scan_date DESC
        """,
        (since,),
    ).fetchall()
    conn.close()

    # Build per-receipt description lists
    receipt_descs: list[tuple[str, list[str]]] = []
    for filename, items_json in rows:
        descs: list[str] = []
        with contextlib.suppress(json.JSONDecodeError, TypeError):
            for entry in json.loads(items_json):
                desc = str(entry.get("description") or "").strip()
                if desc:
                    descs.append(desc)
        if descs:
            receipt_descs.append((filename, descs))

    # Merge AI-generated rules into a temporary alias table for this run
    ai_aliases: dict[str, tuple[str, ...]] = {}
    rules = load_grocery_rules()
    rejected = {
        (_norm_text(name), _norm_text(token))
        for name, tokens in rules.get("rejected_aliases", {}).items()
        for token in tokens
    }
    for item_name, tokens in rules.get("aliases", {}).items():
        if isinstance(tokens, list):
            ai_aliases[item_name.lower()] = tuple(
                str(token)
                for token in tokens
                if (_norm_text(item_name), _norm_text(str(token))) not in rejected
            )

    seen: dict[str, list[str]] = data.setdefault("seen_receipts", {})

    marked: list[str] = []
    for cat in data["categories"]:
        for item in cat["items"]:
            if item["stocked"]:
                continue
            name = item["name"]
            name_lower = name.lower()
            item_seen = set(seen.get(name_lower, []))

            prev = _GROCERY_ALIASES.get(name_lower)
            if name_lower in ai_aliases:
                _GROCERY_ALIASES[name_lower] = (*(prev or ()), *ai_aliases[name_lower])
            try:
                for filename, descs in receipt_descs:
                    if filename in item_seen:
                        continue
                    if any(_item_matches_desc(name, d) for d in descs):
                        item["stocked"] = True
                        item_seen.add(filename)
                        seen[name_lower] = list(item_seen)
                        marked.append(f"{cat['name']}: {name}")
                        break
            finally:
                if prev is None:
                    _GROCERY_ALIASES.pop(name_lower, None)
                elif name_lower in ai_aliases:
                    _GROCERY_ALIASES[name_lower] = prev

    return len(marked), marked


def _sync_shopping_from_intake(
    db_path: Path,
    data: dict,
    since: str | None = None,
) -> tuple[int, list[str]]:
    """Query intake for all receipts and mark matching shopping items as owned.

    Returns (items_marked, list_of_item_labels).
    *since* is an ISO date string (YYYY-MM-DD); defaults to 30 days ago.

    Per-item receipt dedup: data["seen_receipts"] maps item_name_lower → list of
    receipt filenames already matched.  The same receipt can never re-trigger the
    same item, so manually unchecking an item is always respected — only a new
    receipt (different filename) will re-mark it.
    """
    import sqlite3
    from datetime import date, timedelta

    if not db_path.exists():
        return 0, []

    if since is None:
        since = (date.today() - timedelta(days=30)).isoformat()

    conn = sqlite3.connect(str(db_path))
    rows = conn.execute(
        """
        SELECT filename, items_json FROM receipts
        WHERE items_json IS NOT NULL
          AND items_json != '[]'
          AND scan_date >= ?
        ORDER BY scan_date DESC
        """,
        (since,),
    ).fetchall()
    conn.close()

    # Build per-receipt description lists
    receipt_descs: list[tuple[str, list[str]]] = []
    for filename, items_json in rows:
        descs: list[str] = []
        with contextlib.suppress(json.JSONDecodeError, TypeError):
            for entry in json.loads(items_json):
                desc = str(entry.get("description") or "").strip()
                if desc:
                    descs.append(desc)
        if descs:
            receipt_descs.append((filename, descs))

    # Merge AI-generated rules into a temporary alias table for this run
    ai_aliases: dict[str, tuple[str, ...]] = {}
    rules = load_shopping_rules()
    for item_name, tokens in rules.get("aliases", {}).items():
        if isinstance(tokens, list):
            ai_aliases[item_name.lower()] = tuple(str(t) for t in tokens)

    seen: dict[str, list[str]] = data.setdefault("seen_receipts", {})

    marked: list[str] = []
    for cat in data["categories"]:
        for item in cat["items"]:
            if item.get("owned", False):
                continue
            name = item["name"]
            name_lower = name.lower()
            item_seen = set(seen.get(name_lower, []))

            prev = _SHOPPING_ALIASES.get(name_lower)
            if name_lower in ai_aliases:
                _SHOPPING_ALIASES[name_lower] = (*(prev or ()), *ai_aliases[name_lower])
            try:
                for filename, descs in receipt_descs:
                    if filename in item_seen:
                        continue
                    if any(_item_matches_desc(name, d, _SHOPPING_ALIASES) for d in descs):
                        item["owned"] = True
                        item_seen.add(filename)
                        seen[name_lower] = list(item_seen)
                        marked.append(f"{cat['name']}: {name}")
                        break
            finally:
                if prev is None:
                    _SHOPPING_ALIASES.pop(name_lower, None)
                elif name_lower in ai_aliases:
                    _SHOPPING_ALIASES[name_lower] = prev

    return len(marked), marked


# ---------------------------------------------------------------------------
# Grocery — AI helpers (Ollama via stdlib urllib)
# ---------------------------------------------------------------------------


def _ollama_available() -> bool:
    """Return True when the local Ollama service is reachable."""
    import urllib.request

    try:
        with urllib.request.urlopen(f"{_OLLAMA_BASE}/", timeout=3):
            return True
    except Exception:
        return False


def _ollama_generate(prompt: str, *, timeout: int = 180, schema: dict | None = None) -> str:
    """POST to Ollama /api/generate and return the response text.

    With *schema*, the reply is constrained to that JSON schema and sampled at temperature 0.
    """
    import urllib.request

    body: dict = {"model": _OLLAMA_MODEL, "prompt": prompt, "stream": False}
    if schema is not None:
        body["format"] = schema
        body["options"] = {"temperature": 0}
    payload = json.dumps(body).encode()
    req = urllib.request.Request(
        f"{_OLLAMA_BASE}/api/generate",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read()).get("response", "")


def _extract_json(text: str) -> object:
    """Return the first JSON object or array found in *text* (strips markdown fences)."""
    text = re.sub(r"```(?:json)?\s*", "", text).strip()
    for i, ch in enumerate(text):
        if ch in "{[":
            try:
                return json.loads(text[i:])
            except json.JSONDecodeError:
                pass
    return json.loads(text)


def load_grocery_rules() -> dict:
    if GROCERY_RULES_FILE.exists():
        try:
            return json.loads(GROCERY_RULES_FILE.read_text())
        except (json.JSONDecodeError, OSError):
            pass
    return {"aliases": {}, "types": {}}


def save_grocery_rules(rules: dict) -> None:
    GROCERY_RULES_FILE.write_text(json.dumps(rules, indent=2))


def load_shopping_rules() -> dict:
    if SHOPPING_RULES_FILE.exists():
        try:
            return json.loads(SHOPPING_RULES_FILE.read_text())
        except (json.JSONDecodeError, OSError):
            pass
    return {"aliases": {}, "types": {}}


def save_shopping_rules(rules: dict) -> None:
    SHOPPING_RULES_FILE.write_text(json.dumps(rules, indent=2))


def _needs_type(item: dict, category_name: str, type_options: tuple[str, ...]) -> bool:
    """Return True when an item has no real subcategory.

    A subcategory that only repeats the category name ("General" in General) counts as
    missing, unless that name is a standard subcategory ("Produce" in Produce).
    """
    label = str(item.get("type") or "").strip().casefold()
    standard = {name.casefold() for name in type_options}
    return not label or (label == category_name.casefold() and label not in standard)


def _categorize_request(
    data: dict,
    batch: list[tuple[dict, dict]],
    unsorted_ids: set[int],
    type_names: list[str],
    own_types: set[str],
    guidance: tuple[str, ...],
) -> tuple[str, dict]:
    """Return the (prompt, reply schema) asking for each item's category and subcategory."""
    category_names = [category["name"] for category in data["categories"]]
    category_lines = []
    type_examples: dict[str, list[str]] = {}
    for category in data["categories"]:
        examples = []
        for item in category["items"]:
            if id(item) in unsorted_ids:
                continue
            examples.append(item["name"])
            label = str(item.get("type") or "").strip().casefold()
            type_examples.setdefault(label, []).append(item["name"])
        listed = ", ".join(examples[:8]) or "(nothing sorted yet)"
        category_lines.append(f"- {category['name']}: {listed}")
    # Standard names explain themselves; the owner's own ones are explained by their items.
    own_lines = [
        f"- {name}: {', '.join(type_examples[name.casefold()][:6])}"
        for name in type_names
        if name.casefold() in own_types and name.casefold() in type_examples
    ]
    if own_lines:
        own_lines = ["The owner's own subcategories, with items already in them:", *own_lines]
    item_lines = []
    for category, item in batch:
        current = f"currently in {category['name']}"
        if id(item) not in unsorted_ids:
            current += f", subcategory {item['type']}"
        item_lines.append(f"- {item['name']} ({current})")
    prompt = "\n".join(
        [
            guidance[0],
            "",
            "List categories, with items already in each:",
            *category_lines,
            "",
            f"Subcategories: {', '.join(type_names)}",
            *own_lines,
            *guidance[1:],
            "",
            "Items:",
            *item_lines,
        ]
    )
    entry = {
        "type": "object",
        "properties": {
            "name": {
                "type": "string",
                "enum": list(dict.fromkeys(item["name"] for _, item in batch)),
            },
            "category": {"type": "string", "enum": category_names},
            "type": {"type": "string", "enum": type_names},
        },
        "required": ["name", "category", "type"],
    }
    schema = {
        "type": "object",
        "properties": {
            "items": {
                "type": "array",
                "minItems": len(batch),
                "maxItems": len(batch),
                "items": entry,
            }
        },
        "required": ["items"],
    }
    return prompt, schema


def _ai_categorize_list(
    data: dict,
    *,
    type_options: tuple[str, ...],
    guidance: tuple[str, ...],
    replace_existing: bool = False,
) -> tuple[list[dict], list[str], str]:
    """Ask the LLM to give items a category and a subcategory.

    By default only items without a real subcategory are asked about, and they may move to
    another existing category. With ``replace_existing`` every item is asked about, but an
    item that was already sorted only changes subcategory: its category was chosen before.
    Updates *data* in-place.
    Returns (changes, unresolved_item_names, model_used), where each change has
    ``item``, ``source``, ``previous_type``, ``category`` and ``type``.
    """
    entries = [(category, item) for category in data["categories"] for item in category["items"]]
    unsorted_ids = {
        id(item) for category, item in entries if _needs_type(item, category["name"], type_options)
    }
    pending = [entry for entry in entries if replace_existing or id(entry[1]) in unsorted_ids]
    if not pending:
        return [], [], _OLLAMA_MODEL

    category_names = {category["name"].casefold() for category in data["categories"]}
    types = {name.casefold(): name for name in type_options}
    for _, item in entries:
        label = str(item.get("type") or "").strip()
        if label and label.casefold() not in category_names:
            types.setdefault(label.casefold(), label)
    type_names = list(types.values())
    own_types = set(types) - {name.casefold() for name in type_options}

    changes: list[dict] = []
    unresolved: list[str] = []
    for offset in range(0, len(pending), _CATEGORIZE_BATCH):
        batch = pending[offset : offset + _CATEGORIZE_BATCH]
        prompt, schema = _categorize_request(
            data, batch, unsorted_ids, type_names, own_types, guidance
        )
        raw = _ollama_generate(prompt, schema=schema)
        parsed = _extract_json(raw)
        if not isinstance(parsed, dict) or not isinstance(parsed.get("items"), list):
            raise ValueError(f"Unexpected model output: {raw[:200]}")
        # Two lists can hold the same name, so prefer the answer naming the item's category.
        answers: dict[tuple[str, ...], dict] = {}
        for entry in parsed["items"]:
            if isinstance(entry, dict):
                name = str(entry.get("name", "")).casefold()
                answers.setdefault((name,), entry)
                answers.setdefault((name, str(entry.get("category", "")).casefold()), entry)
        for source, item in batch:
            name = item["name"].casefold()
            answer = answers.get((name, source["name"].casefold())) or answers.get((name,), {})
            type_name = types.get(str(answer.get("type", "")).casefold())
            if type_name is None:
                unresolved.append(item["name"])
                continue
            target = source
            if id(item) in unsorted_ids:
                wanted = str(answer.get("category", "")).casefold()
                target = next(
                    (c for c in data["categories"] if c["name"].casefold() == wanted), source
                )
            # Never create a duplicate name in the target; sort it where it is instead.
            if target is not source and any(
                entry["name"].casefold() == item["name"].casefold() for entry in target["items"]
            ):
                target = source
            previous_type = str(item.get("type") or "")
            changed, _ = _organize_list_item(
                data, source["name"], item["name"], target["name"], type_name
            )
            if changed:
                changes.append(
                    {
                        "item": item["name"],
                        "source": source["name"],
                        "previous_type": previous_type,
                        "category": target["name"],
                        "type": type_name,
                    }
                )
    return changes, unresolved, _OLLAMA_MODEL


def _ai_categorize(data: dict) -> tuple[list[dict], list[str], str]:
    """Categorize the unsorted grocery items; see ``_ai_categorize_list``."""
    return _ai_categorize_list(
        data,
        type_options=_GROCERY_TYPE_OPTIONS,
        guidance=(
            "You sort a household shopping list. For every item choose its list category "
            "and its subcategory.",
            "Household means cleaning, paper goods, batteries and other home supplies. "
            "Personal Care means toiletries and hygiene.",
            "Keep an item in its current category unless another category clearly fits it better.",
        ),
    )


def _ai_generate_rules(
    data: dict, db_path: Path, since: str | None = None
) -> tuple[int, str, dict[str, list[str]]]:
    """Ask the LLM to generate receipt-to-item alias rules from recent grocery receipts.

    Saves results to GROCERY_RULES_FILE. Returns (aliases_added, model_used, rejected_proposals).
    """
    import sqlite3
    from datetime import date, timedelta

    if since is None:
        since = (date.today() - timedelta(days=60)).isoformat()

    conn = sqlite3.connect(str(db_path))
    rows = conn.execute(
        """
        SELECT items_json FROM receipts
        WHERE category LIKE 'grocery%'
          AND items_json IS NOT NULL
          AND items_json != '[]'
          AND scan_date >= ?
        ORDER BY scan_date DESC
        LIMIT 200
        """,
        (since,),
    ).fetchall()
    conn.close()

    seen: set[str] = set()
    descriptions: list[str] = []
    for (items_json,) in rows:
        try:
            for item in json.loads(items_json):
                d = str(item.get("description") or "").strip()
                if d and d not in seen:
                    seen.add(d)
                    descriptions.append(d)
        except (json.JSONDecodeError, TypeError):
            pass

    if not descriptions:
        return 0, _OLLAMA_MODEL, {}

    all_item_names = [item["name"] for cat in data["categories"] for item in cat["items"]]
    items_csv = ", ".join(all_item_names)
    descs_sample = "\n".join(f"- {d}" for d in descriptions[:80])

    prompt = f"""\
You are a grocery receipt alias generator. Receipt OCR descriptions often contain brand
names, abbreviations, and product codes. Your job: given receipt descriptions and a
grocery item list, produce short keyword tokens that appear in the descriptions and
reliably identify each grocery item.

Receipt OCR descriptions (sample):
{descs_sample}

Grocery item list:
{items_csv}

Rules:
- Only create aliases for items where the descriptions contain useful, non-obvious tokens
- Tokens should be 1–3 words, lowercase
- Skip items whose name already appears verbatim in receipts
- Prefer brand fragments and abbreviations over generic words

Return ONLY a JSON object — no markdown, no explanation:
{{"aliases": {{"Beer": ["bud", "coors", "natty light"], "Cherries": ["blkchry", "cherry"]}}}}
"""
    raw = _ollama_generate(prompt)
    parsed = _extract_json(raw)
    if not isinstance(parsed, dict) or "aliases" not in parsed:
        raise ValueError(f"Unexpected model output: {raw[:200]}")

    new_aliases: dict[str, list[str]] = {}
    for item_name, tokens in parsed["aliases"].items():
        if isinstance(tokens, list) and tokens:
            new_aliases[str(item_name)] = [str(t).lower() for t in tokens if t]

    rules = load_grocery_rules()
    existing = rules.get("aliases", {})
    rejected = {
        (_norm_text(name), _norm_text(token))
        for name, tokens in rules.get("rejected_aliases", {}).items()
        for token in tokens
    }
    rejected_proposals: dict[str, list[str]] = {}
    added = 0
    for item_name, tokens in new_aliases.items():
        allowed = []
        for token in tokens:
            if (_norm_text(item_name), _norm_text(token)) in rejected:
                proposed = rejected_proposals.setdefault(item_name, [])
                if token not in proposed:
                    proposed.append(token)
            else:
                allowed.append(token)
        prev = existing.get(item_name, [])
        merged = list(dict.fromkeys([*prev, *allowed]))  # dedupe, preserve order
        if len(merged) > len(prev):
            added += len(merged) - len(prev)
        if merged:
            existing[item_name] = merged
    rules["aliases"] = existing
    rules["last_rejected_proposals"] = rejected_proposals
    rules["rules_generated_at"] = (
        __import__("datetime").datetime.now().isoformat(timespec="seconds")
    )
    save_grocery_rules(rules)
    return added, _OLLAMA_MODEL, rejected_proposals


def _ai_categorize_shopping(
    data: dict, *, replace_existing: bool = False
) -> tuple[list[dict], list[str], str]:
    """Categorize shopping items; see ``_ai_categorize_list``."""
    return _ai_categorize_list(
        data,
        type_options=_SHOPPING_TYPE_OPTIONS,
        replace_existing=replace_existing,
        guidance=(
            "You sort a list of things to buy. For every item choose its list category "
            "and its subcategory.",
            "Personal Care means toiletries, health and hygiene products. "
            "Sports covers sports equipment, including skiing.",
            "Categories are the owner's own lists, such as a place, an activity or a "
            "priority. Keep an item in its current category unless it plainly belongs to "
            "another one.",
        ),
    )


def _ai_generate_shopping_rules(
    data: dict, db_path: Path, since: str | None = None
) -> tuple[int, str]:
    """Ask the LLM to generate receipt-to-item alias rules from recent receipts.

    Saves results to SHOPPING_RULES_FILE.  Returns (new_aliases_added, model_used).
    """
    import sqlite3
    from datetime import date, timedelta

    if since is None:
        since = (date.today() - timedelta(days=60)).isoformat()

    conn = sqlite3.connect(str(db_path))
    rows = conn.execute(
        """
        SELECT items_json FROM receipts
        WHERE items_json IS NOT NULL
          AND items_json != '[]'
          AND scan_date >= ?
        ORDER BY scan_date DESC
        LIMIT 200
        """,
        (since,),
    ).fetchall()
    conn.close()

    seen: set[str] = set()
    descriptions: list[str] = []
    for (items_json,) in rows:
        try:
            for item in json.loads(items_json):
                d = str(item.get("description") or "").strip()
                if d and d not in seen:
                    seen.add(d)
                    descriptions.append(d)
        except (json.JSONDecodeError, TypeError):
            pass

    if not descriptions:
        return 0, _OLLAMA_MODEL

    all_item_names = [item["name"] for cat in data["categories"] for item in cat["items"]]
    items_csv = ", ".join(all_item_names)
    descs_sample = "\n".join(f"- {d}" for d in descriptions[:80])

    prompt = f"""\
You are a consumer receipt alias generator. Receipt OCR descriptions often contain brand
names, abbreviations, and product codes. Your job: given receipt descriptions and a
shopping item list, produce short keyword tokens that appear in the descriptions and
reliably identify each shopping item.

Receipt OCR descriptions (sample):
{descs_sample}

Shopping item list:
{items_csv}

Rules:
- Only create aliases for items where the descriptions contain useful, non-obvious tokens
- Tokens should be 1–3 words, lowercase
- Skip items whose name already appears verbatim in receipts
- Prefer brand fragments and abbreviations over generic words

Return ONLY a JSON object — no markdown, no explanation:
{{"aliases": {{"T-Shirt": ["tee", "graphic"], "Sneakers": ["nike", "adidas"]}}}}
"""
    raw = _ollama_generate(prompt)
    parsed = _extract_json(raw)
    if not isinstance(parsed, dict) or "aliases" not in parsed:
        raise ValueError(f"Unexpected model output: {raw[:200]}")

    new_aliases: dict[str, list[str]] = {}
    for item_name, tokens in parsed["aliases"].items():
        if isinstance(tokens, list) and tokens:
            new_aliases[str(item_name)] = [str(t).lower() for t in tokens if t]

    rules = load_shopping_rules()
    existing = rules.get("aliases", {})
    added = 0
    for item_name, tokens in new_aliases.items():
        prev = existing.get(item_name, [])
        merged = list(dict.fromkeys([*prev, *tokens]))
        if len(merged) > len(prev):
            added += len(merged) - len(prev)
        existing[item_name] = merged
    rules["aliases"] = existing
    rules["rules_generated_at"] = (
        __import__("datetime").datetime.now().isoformat(timespec="seconds")
    )
    save_shopping_rules(rules)
    return added, _OLLAMA_MODEL


# ---------------------------------------------------------------------------
# Routes — groceries
# ---------------------------------------------------------------------------


def _backup_slots(path: Path) -> tuple[Path, Path, Path]:
    """Return (hot, cold, archive) sibling paths for a data file."""
    stem = path.stem
    return (
        path.parent / f"{stem}.hot.json",
        path.parent / f"{stem}.cold.json",
        path.parent / f"{stem}.archive.json",
    )


def _rotate_backup(path: Path) -> None:
    """Rotate hot→cold→archive before a write."""
    hot, cold, archive = _backup_slots(path)
    if cold.exists():
        cold.replace(archive)
    if hot.exists():
        hot.replace(cold)
    if path.exists():
        shutil.copy2(path, hot)


def _log_event(
    history_file: Path,
    action: str,
    *,
    item: str | None = None,
    category: str | None = None,
    detail: str | None = None,
) -> None:
    """Append one JSON line to a history log."""
    entry: dict = {
        "ts": datetime.datetime.now().isoformat(timespec="seconds"),
        "action": action,
    }
    if category:
        entry["category"] = category
    if item:
        entry["item"] = item
    if detail:
        entry["detail"] = detail
    with history_file.open("a") as fh:
        fh.write(json.dumps(entry) + "\n")


def _read_history(history_file: Path) -> list[dict]:
    """Return history entries newest-first."""
    if not history_file.exists():
        return []
    entries = []
    for line in history_file.read_text().splitlines():
        line = line.strip()
        if line:
            with contextlib.suppress(json.JSONDecodeError):
                entries.append(json.loads(line))
    entries.reverse()
    return entries


def load_groceries() -> dict:
    if GROCERIES_FILE.exists():
        return json.loads(GROCERIES_FILE.read_text())
    return {"categories": []}


def save_groceries(data: dict) -> None:
    _rotate_backup(GROCERIES_FILE)
    GROCERIES_FILE.write_text(json.dumps(data, indent=2))


def _find_category(data: dict, name: str) -> dict | None:
    return next((c for c in data["categories"] if c["name"] == name), None)


def _list_category_views(data: dict, status_key: str) -> list[dict]:
    """Group each top-level list category into sorted item-type sublists for display."""
    views = []
    for category in data["categories"]:
        by_type: dict[str, dict] = {}
        for item in category["items"]:
            label = str(item.get("type") or "").strip() or "Uncategorized"
            group = by_type.setdefault(label.casefold(), {"name": label, "items": []})
            group["items"].append(item)
        groups = sorted(
            by_type.values(),
            key=lambda group: (
                group["name"] == "Uncategorized",
                group["name"].casefold(),
            ),
        )
        for group in groups:
            group["items"] = sorted(group["items"], key=lambda item: bool(item.get(status_key)))
            group["remaining"] = sum(not item.get(status_key) for item in group["items"])
        views.append({**category, "groups": groups})
    return views


_GROCERY_TYPE_OPTIONS = (
    "Meat",
    "Seafood",
    "Produce",
    "Dairy",
    "Bakery",
    "Beverages",
    "Spirits",
    "Spices",
    "Condiments",
    "Pantry",
    "Snacks",
    "Frozen",
    "Household",
    "Personal Care",
)
# Items per categorize request, so a long list stays within one reply.
_CATEGORIZE_BATCH = 30
_SHOPPING_TYPE_OPTIONS = (
    "Tops",
    "Bottoms",
    "Outerwear",
    "Footwear",
    "Accessories",
    "Underwear",
    "Bedding",
    "Bath",
    "Cleaning",
    "Lighting",
    "Storage",
    "Furniture",
    "Fitness",
    "Camping",
    "Sports",
    "Electronics",
    "Personal Care",
)


def _list_type_options(category_views: list[dict], suggestions: tuple[str, ...]) -> list[str]:
    names = {name.casefold(): name for name in suggestions}
    for category in category_views:
        for group in category["groups"]:
            if group["name"] != "Uncategorized":
                names[group["name"].casefold()] = group["name"]
    return sorted(names.values(), key=str.casefold)


def _visible_list_types(category_views: list[dict]) -> list[str]:
    return sorted(
        {group["name"] for category in category_views for group in category["groups"]},
        key=str.casefold,
    )


def _organize_list_item(
    data: dict, source_name: str, item_name: str, target_name: str, type_name: str
) -> tuple[bool, str]:
    """Move an item between broad categories and set its item-type subcategory."""
    if len(type_name) > 60 or any(ord(char) < 32 for char in type_name):
        raise ValueError("Subcategory must be at most 60 printable characters.")
    source = _find_category(data, source_name)
    target = _find_category(data, target_name)
    if source is None or target is None:
        raise ValueError("Category not found.")
    item = next((entry for entry in source["items"] if entry["name"] == item_name), None)
    if item is None:
        raise ValueError("Item not found in its current category.")
    if source is not target and any(
        entry["name"].casefold() == item_name.casefold() for entry in target["items"]
    ):
        raise ValueError(f'"{item_name}" already exists in {target_name}.')
    previous_type = str(item.get("type") or "")
    if source is target and previous_type == type_name:
        return False, previous_type
    if type_name:
        item["type"] = type_name
    else:
        item.pop("type", None)
    if source is not target:
        source["items"].remove(item)
        target["items"].append(item)
    return True, previous_type


def _requested_subcategory() -> str:
    selected = request.form.get("type", "").strip()
    if selected == "__new__":
        selected = request.form.get("new_type", "").strip()
        if not selected:
            raise ValueError("Enter a name for the new subcategory.")
    return selected


def _requested_target_category(data: dict) -> tuple[str, bool]:
    selected = request.form.get("target_category", "").strip()
    if selected != "__new__":
        return selected, False
    name = request.form.get("new_category", "").strip()
    if not name:
        raise ValueError("Enter a name for the new category.")
    if len(name) > 60 or any(ord(char) < 32 for char in name):
        raise ValueError("Category must be at most 60 printable characters.")
    if any(category["name"].casefold() == name.casefold() for category in data["categories"]):
        raise ValueError(f'Category "{name}" already exists; select it from the list.')
    data["categories"].append({"name": name, "items": []})
    return name, True


def _backup_slot_info(path: Path) -> tuple[list[bool], list[str]]:
    """Return (exists_list, mtime_list) for hot/cold/archive slots."""
    slots = _backup_slots(path)
    exists = [s.exists() for s in slots]
    mtimes = []
    for s, ex in zip(slots, exists, strict=False):
        if ex:
            ts = datetime.datetime.fromtimestamp(s.stat().st_mtime)
            mtimes.append(ts.strftime("%b %-d %H:%M"))
        else:
            mtimes.append("")
    return exists, mtimes


@app.get("/groceries")
def groceries():
    data = load_groceries()
    category_views = _list_category_views(data, "stocked")
    total = sum(len(c["items"]) for c in data["categories"])
    stocked = sum(1 for c in data["categories"] for i in c["items"] if i["stocked"])
    favorites = sum(1 for c in data["categories"] for i in c["items"] if i.get("favorite"))
    rules = load_grocery_rules()
    rule_aliases = sorted(
        (
            (name, tokens)
            for name, tokens in rules.get("aliases", {}).items()
            if isinstance(tokens, list)
        ),
        key=lambda entry: entry[0].casefold(),
    )
    rules_count = sum(len(tokens) for _, tokens in rule_aliases)
    rejected_aliases = sorted(
        rules.get("rejected_aliases", {}).items(), key=lambda entry: entry[0].casefold()
    )
    last_rejected_keys = {
        (name.lower(), token.lower())
        for name, tokens in rules.get("last_rejected_proposals", {}).items()
        for token in tokens
    }
    active_items = {item["name"].casefold() for cat in data["categories"] for item in cat["items"]}
    new_rule_tokens = {tuple(pair) for pair in session.pop("_new_grocery_rules", [])}
    backup_exists, backup_mtimes = _backup_slot_info(GROCERIES_FILE)
    return render_template(
        "groceries.html",
        data=data,
        category_views=category_views,
        type_options=_list_type_options(category_views, _GROCERY_TYPE_OPTIONS),
        visible_types=_visible_list_types(category_views),
        total=total,
        stocked=stocked,
        favorites=favorites,
        last_synced_at=data.get("last_synced_at"),
        intake_available=INTAKE_DB.exists(),
        ollama_available=_ollama_available(),
        rules_count=rules_count,
        rule_aliases=rule_aliases,
        rejected_aliases=rejected_aliases,
        last_rejected_keys=last_rejected_keys,
        active_items=active_items,
        new_rule_tokens=new_rule_tokens,
        rules_generated_at=rules.get("rules_generated_at"),
        backup_slots_exist=backup_exists,
        backup_slots_mtime=backup_mtimes,
    )


@app.post("/groceries/add-category")
def groceries_add_category():
    name = request.form.get("category", "").strip()
    if not name:
        flash("Category name cannot be empty.", "error")
        return redirect(url_for("groceries"))
    data = load_groceries()
    if _find_category(data, name):
        flash(f'Category "{name}" already exists.', "error")
        return redirect(url_for("groceries"))
    data["categories"].append({"name": name, "items": []})
    save_groceries(data)
    _log_event(GROCERIES_HISTORY_FILE, "add-category", category=name)
    return redirect(url_for("groceries"))


@app.post("/groceries/delete-category")
def groceries_delete_category():
    name = request.form.get("category", "").strip()
    data = load_groceries()
    data["categories"] = [c for c in data["categories"] if c["name"] != name]
    save_groceries(data)
    _log_event(GROCERIES_HISTORY_FILE, "delete-category", category=name)
    return redirect(url_for("groceries"))


@app.post("/groceries/add-item")
def groceries_add_item():
    category = request.form.get("category", "").strip()
    item_name = request.form.get("item", "").strip()
    if not item_name:
        return redirect(url_for("groceries"))
    data = load_groceries()
    cat = _find_category(data, category)
    if cat is None:
        flash(f'Category "{category}" not found.', "error")
        return redirect(url_for("groceries"))
    if any(i["name"].lower() == item_name.lower() for i in cat["items"]):
        flash(f'"{item_name}" is already in {category}.', "error")
        return redirect(url_for("groceries"))
    cat["items"].append({"name": item_name, "stocked": False, "favorite": False})
    save_groceries(data)
    _log_event(GROCERIES_HISTORY_FILE, "add", item=item_name, category=category)
    return redirect(url_for("groceries") + f"#{_slug(category)}")


@app.post("/groceries/toggle-item")
def groceries_toggle_item():
    category = request.form.get("category", "").strip()
    item_name = request.form.get("item", "").strip()
    data = load_groceries()
    cat = _find_category(data, category)
    new_state = None
    if cat:
        for item in cat["items"]:
            if item["name"] == item_name:
                item["stocked"] = not item["stocked"]
                new_state = item["stocked"]
                break
    save_groceries(data)
    if new_state is not None:
        _log_event(
            GROCERIES_HISTORY_FILE,
            "stocked" if new_state else "unstocked",
            item=item_name,
            category=category,
        )
    return redirect(url_for("groceries") + f"#{_slug(category)}")


@app.post("/groceries/toggle-favorite")
def groceries_toggle_favorite():
    category = request.form.get("category", "").strip()
    item_name = request.form.get("item", "").strip()
    data = load_groceries()
    cat = _find_category(data, category)
    item = (
        next((entry for entry in cat["items"] if entry["name"] == item_name), None) if cat else None
    )
    if item is None:
        flash("Grocery item not found.", "error")
        return redirect(url_for("groceries"))
    item["favorite"] = not item.get("favorite", False)
    save_groceries(data)
    _log_event(
        GROCERIES_HISTORY_FILE,
        "favorite" if item["favorite"] else "unfavorite",
        item=item_name,
        category=category,
    )
    return redirect(url_for("groceries") + f"#{_slug(category)}")


@app.post("/groceries/organize-item")
def groceries_organize_item():
    source = request.form.get("category", "").strip()
    name = request.form.get("item", "").strip()
    data = load_groceries()
    try:
        target, created_category = _requested_target_category(data)
        type_name = _requested_subcategory()
        changed, previous_type = _organize_list_item(data, source, name, target, type_name)
    except ValueError as exc:
        flash(str(exc), "error")
        return redirect(url_for("groceries"))
    if changed:
        save_groceries(data)
        if created_category:
            _log_event(GROCERIES_HISTORY_FILE, "add-category", category=target)
        _log_event(
            GROCERIES_HISTORY_FILE,
            "organize",
            item=name,
            category=target,
            detail=f"{source} / {previous_type or 'Uncategorized'} → {target} / {type_name or 'Uncategorized'}",
        )
    return redirect(url_for("groceries") + f"#{_slug(target)}")


@app.post("/groceries/delete-item")
def groceries_delete_item():
    category = request.form.get("category", "").strip()
    item_name = request.form.get("item", "").strip()
    data = load_groceries()
    cat = _find_category(data, category)
    if cat:
        cat["items"] = [i for i in cat["items"] if i["name"] != item_name]
    save_groceries(data)
    _log_event(GROCERIES_HISTORY_FILE, "remove", item=item_name, category=category)
    return redirect(url_for("groceries") + f"#{_slug(category)}")


@app.post("/groceries/reset")
def groceries_reset():
    data = load_groceries()
    for cat in data["categories"]:
        for item in cat["items"]:
            item["stocked"] = False
    save_groceries(data)
    _log_event(GROCERIES_HISTORY_FILE, "reset")
    flash("All items marked as not stocked.", "success")
    return redirect(url_for("groceries"))


@app.post("/groceries/sync-intake")
def groceries_sync_intake():
    since = request.form.get("since", "").strip() or None
    data = load_groceries()
    count, marked = _sync_from_intake(INTAKE_DB, data, since=since)
    if not INTAKE_DB.exists():
        flash("Intake DB not found — set CLOCKWORK_INTAKE_DB.", "error")
        return redirect(url_for("groceries"))
    if count == 0:
        flash("No new matches found in recent grocery receipts.", "success")
    else:
        data["last_synced_at"] = datetime.datetime.now().isoformat(timespec="seconds")
        save_groceries(data)
        _log_event(
            GROCERIES_HISTORY_FILE,
            "sync",
            detail=f"stocked {count}: {', '.join(marked)}",
        )
        flash(
            f"Marked {count} item{'s' if count != 1 else ''} as stocked: {', '.join(marked)}.",
            "success",
        )
    return redirect(url_for("groceries"))


def _finish_ai_categorize(
    data: dict,
    result: tuple[list[dict], list[str], str],
    *,
    save: Callable[[dict], None],
    history_file: Path,
    nothing_message: str,
) -> None:
    """Save, log and report the outcome of an AI categorize run."""
    changes, unresolved, model = result
    if changes:
        save(data)
        for change in changes:
            _log_event(
                history_file,
                "organize",
                item=change["item"],
                category=change["category"],
                detail=(
                    f"{change['source']} / {change['previous_type'] or 'Uncategorized'}"
                    f" → {change['category']} / {change['type']}"
                ),
            )
        summary = ", ".join(f"{c['item']} → {c['category']} / {c['type']}" for c in changes)
        flash(
            f"Categorized {len(changes)} item{'s' if len(changes) != 1 else ''} "
            f"via {model}: {summary}.",
            "success",
        )
    if unresolved:
        flash(f"{model} could not categorize: {', '.join(unresolved)}.", "error")
    if not changes and not unresolved:
        flash(nothing_message, "success")


@app.post("/groceries/ai-categorize")
def groceries_ai_categorize():
    if not _ollama_available():
        flash(
            "Ollama is not reachable — start crew-chief before using AI features.",
            "error",
        )
        return redirect(url_for("groceries"))
    data = load_groceries()
    try:
        result = _ai_categorize(data)
    except Exception as exc:
        flash(f"AI categorize failed: {exc}", "error")
        return redirect(url_for("groceries"))
    _finish_ai_categorize(
        data,
        result,
        save=save_groceries,
        history_file=GROCERIES_HISTORY_FILE,
        nothing_message="Every item already has a subcategory — nothing to categorize.",
    )
    return redirect(url_for("groceries"))


@app.post("/groceries/ai-rules")
def groceries_ai_rules():
    if not _ollama_available():
        flash(
            "Ollama is not reachable — start crew-chief before using AI features.",
            "error",
        )
        return redirect(url_for("groceries"))
    if not INTAKE_DB.exists():
        flash("Intake DB not found — set CLOCKWORK_INTAKE_DB.", "error")
        return redirect(url_for("groceries"))
    data = load_groceries()
    old_aliases = load_grocery_rules().get("aliases", {})
    try:
        added, model, rejected_proposals = _ai_generate_rules(data, INTAKE_DB)
    except Exception as exc:
        flash(f"AI rules generation failed: {exc}", "error")
        return redirect(url_for("groceries"))
    if added == 0:
        if rejected_proposals:
            flash(
                "No new alias tokens accepted; rejected suggestions were blocked.",
                "success",
            )
        else:
            flash(
                "No new alias tokens generated — try after more receipts are scanned.",
                "success",
            )
    else:
        new_aliases = load_grocery_rules().get("aliases", {})
        session["_new_grocery_rules"] = [
            [name, token]
            for name, tokens in new_aliases.items()
            for token in tokens
            if token not in old_aliases.get(name, [])
        ][:100]
        flash(
            f"Added {added} new alias token{'s' if added != 1 else ''} via {model}.",
            "success",
        )
    blocked_count = sum(len(tokens) for tokens in rejected_proposals.values())
    if blocked_count:
        flash(
            f"Blocked {blocked_count} previously rejected rule suggestion{'s' if blocked_count != 1 else ''}; review the flagged rules below.",
            "error",
        )
    return redirect(url_for("groceries", show_rules=1) + "#rules")


@app.post("/groceries/remove-rule")
def groceries_remove_rule():
    item_name = request.form.get("item", "")
    token = request.form.get("token", "")
    rules = load_grocery_rules()
    aliases = rules.get("aliases", {})
    tokens = aliases.get(item_name, [])
    if not isinstance(tokens, list) or token not in tokens:
        flash("Rule not found.", "error")
    else:
        aliases[item_name] = [existing for existing in tokens if existing != token]
        if not aliases[item_name]:
            del aliases[item_name]
        rejected = rules.setdefault("rejected_aliases", {})
        rejected.setdefault(item_name, [])
        if token not in rejected[item_name]:
            rejected[item_name].append(token)
        save_grocery_rules(rules)
        flash(f'Removed and rejected receipt rule "{token}" for {item_name}.', "success")
    return redirect(url_for("groceries", show_rules=1) + "#rules")


@app.post("/groceries/allow-rule")
def groceries_allow_rule():
    item_name = request.form.get("item", "")
    token = request.form.get("token", "")
    rules = load_grocery_rules()
    rejected = rules.get("rejected_aliases", {})
    tokens = rejected.get(item_name, [])
    if not isinstance(tokens, list) or token not in tokens:
        flash("Rejected rule not found.", "error")
    else:
        rejected[item_name] = [existing for existing in tokens if existing != token]
        if not rejected[item_name]:
            del rejected[item_name]
        save_grocery_rules(rules)
        flash(f'Allowed "{token}" for {item_name} in future suggestions.', "success")
    return redirect(url_for("groceries", show_rules=1) + "#rules")


@app.post("/groceries/restore")
def groceries_restore():
    slot = request.form.get("slot", "").strip()
    if slot not in ("hot", "cold", "archive"):
        flash("Invalid backup slot.", "error")
        return redirect(url_for("groceries"))
    hot, cold, archive = _backup_slots(GROCERIES_FILE)
    slot_file = {"hot": hot, "cold": cold, "archive": archive}[slot]
    if not slot_file.exists():
        flash(f"No {slot} backup found.", "error")
        return redirect(url_for("groceries"))
    _rotate_backup(GROCERIES_FILE)
    shutil.copy2(slot_file, GROCERIES_FILE)
    _log_event(GROCERIES_HISTORY_FILE, "restore", detail=f"from {slot}")
    flash(f"Restored groceries from {slot} backup.", "success")
    return redirect(url_for("groceries"))


@app.get("/groceries/history")
def groceries_history():
    entries = _read_history(GROCERIES_HISTORY_FILE)
    # Recurring item summary: count add+remove events per item name
    counts: dict[str, int] = {}
    for e in entries:
        if e.get("action") in ("add", "remove") and e.get("item"):
            counts[e["item"]] = counts.get(e["item"], 0) + 1
    recurring = sorted(counts.items(), key=lambda x: x[1], reverse=True)[:20]
    return render_template("groceries-history.html", entries=entries, recurring=recurring)


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


# ---------------------------------------------------------------------------
# Routes — shopping
# ---------------------------------------------------------------------------


def load_shopping() -> dict:
    if SHOPPING_FILE.exists():
        return json.loads(SHOPPING_FILE.read_text())
    return {"categories": []}


def save_shopping(data: dict) -> None:
    _rotate_backup(SHOPPING_FILE)
    SHOPPING_FILE.write_text(json.dumps(data, indent=2))


def _find_shopping_category(data: dict, name: str) -> dict | None:
    return next((c for c in data["categories"] if c["name"] == name), None)


@app.get("/api/list-lookup/<kind>")
def api_list_lookup(kind: str):
    """Return cached online candidates without changing a personal list."""
    query = request.args.get("q", "").strip()
    if len(query) > 200:
        return jsonify({"ok": False, "error": "Lookup query is too long."}), 400
    try:
        region = list_lookup.normalize_region(request.args.get("region"), _LIST_LOOKUPS.region)
        candidates, error, cached = _LIST_LOOKUPS.lookup(kind, query, region)
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    return jsonify(
        {
            "ok": True,
            "kind": kind,
            "query": query,
            "region": region,
            "default_region": _LIST_LOOKUPS.region,
            "candidates": candidates,
            "cached": cached,
            "error": error,
        }
    )


@app.get("/shopping")
def shopping():
    data = load_shopping()
    category_views = _list_category_views(data, "owned")
    total = sum(len(c["items"]) for c in data["categories"])
    owned_count = sum(1 for c in data["categories"] for i in c["items"] if i.get("owned"))
    rules = load_shopping_rules()
    rules_count = sum(len(v) for v in rules.get("aliases", {}).values())
    backup_exists, backup_mtimes = _backup_slot_info(SHOPPING_FILE)
    return render_template(
        "shopping.html",
        data=data,
        category_views=category_views,
        type_options=_list_type_options(category_views, _SHOPPING_TYPE_OPTIONS),
        visible_types=_visible_list_types(category_views),
        total=total,
        owned_count=owned_count,
        last_synced_at=data.get("last_synced_at"),
        intake_available=INTAKE_DB.exists(),
        ollama_available=_ollama_available(),
        rules_count=rules_count,
        rules_generated_at=rules.get("rules_generated_at"),
        backup_slots_exist=backup_exists,
        backup_slots_mtime=backup_mtimes,
    )


@app.post("/shopping/add-category")
def shopping_add_category():
    name = request.form.get("category", "").strip()
    if not name:
        flash("Category name cannot be empty.", "error")
        return redirect(url_for("shopping"))
    data = load_shopping()
    if _find_shopping_category(data, name):
        flash(f'Category "{name}" already exists.', "error")
        return redirect(url_for("shopping"))
    data["categories"].append({"name": name, "items": []})
    save_shopping(data)
    _log_event(SHOPPING_HISTORY_FILE, "add-category", category=name)
    return redirect(url_for("shopping"))


@app.post("/shopping/delete-category")
def shopping_delete_category():
    name = request.form.get("category", "").strip()
    data = load_shopping()
    data["categories"] = [c for c in data["categories"] if c["name"] != name]
    save_shopping(data)
    _log_event(SHOPPING_HISTORY_FILE, "delete-category", category=name)
    return redirect(url_for("shopping"))


@app.post("/shopping/add-item")
def shopping_add_item():
    category = request.form.get("category", "").strip()
    item_name = request.form.get("item", "").strip()
    if not item_name:
        return redirect(url_for("shopping"))
    data = load_shopping()
    cat = _find_shopping_category(data, category)
    if cat is None:
        flash(f'Category "{category}" not found.', "error")
        return redirect(url_for("shopping"))
    if any(i["name"].lower() == item_name.lower() for i in cat["items"]):
        flash(f'"{item_name}" is already in {category}.', "error")
        return redirect(url_for("shopping"))
    cat["items"].append({"name": item_name, "owned": False})
    save_shopping(data)
    _log_event(SHOPPING_HISTORY_FILE, "add", item=item_name, category=category)
    return redirect(url_for("shopping") + f"#{_slug(category)}")


@app.post("/shopping/toggle-item")
def shopping_toggle_item():
    category = request.form.get("category", "").strip()
    item_name = request.form.get("item", "").strip()
    data = load_shopping()
    cat = _find_shopping_category(data, category)
    new_state = None
    if cat:
        for item in cat["items"]:
            if item["name"] == item_name:
                item["owned"] = not item.get("owned", False)
                new_state = item["owned"]
                break
    save_shopping(data)
    if new_state is not None:
        _log_event(
            SHOPPING_HISTORY_FILE,
            "owned" if new_state else "wanted",
            item=item_name,
            category=category,
        )
    return redirect(url_for("shopping") + f"#{_slug(category)}")


@app.post("/shopping/organize-item")
def shopping_organize_item():
    source = request.form.get("category", "").strip()
    name = request.form.get("item", "").strip()
    data = load_shopping()
    try:
        target, created_category = _requested_target_category(data)
        type_name = _requested_subcategory()
        changed, previous_type = _organize_list_item(data, source, name, target, type_name)
    except ValueError as exc:
        flash(str(exc), "error")
        return redirect(url_for("shopping"))
    if changed:
        save_shopping(data)
        if created_category:
            _log_event(SHOPPING_HISTORY_FILE, "add-category", category=target)
        _log_event(
            SHOPPING_HISTORY_FILE,
            "organize",
            item=name,
            category=target,
            detail=f"{source} / {previous_type or 'Uncategorized'} → {target} / {type_name or 'Uncategorized'}",
        )
    return redirect(url_for("shopping") + f"#{_slug(target)}")


@app.post("/shopping/delete-item")
def shopping_delete_item():
    category = request.form.get("category", "").strip()
    item_name = request.form.get("item", "").strip()
    data = load_shopping()
    cat = _find_shopping_category(data, category)
    if cat:
        cat["items"] = [i for i in cat["items"] if i["name"] != item_name]
    save_shopping(data)
    _log_event(SHOPPING_HISTORY_FILE, "remove", item=item_name, category=category)
    return redirect(url_for("shopping") + f"#{_slug(category)}")


@app.post("/shopping/reset")
def shopping_reset():
    data = load_shopping()
    for cat in data["categories"]:
        for item in cat["items"]:
            item["owned"] = False
    save_shopping(data)
    _log_event(SHOPPING_HISTORY_FILE, "reset")
    flash("All items marked as wanted.", "success")
    return redirect(url_for("shopping"))


@app.post("/shopping/sync-intake")
def shopping_sync_intake():
    since = request.form.get("since", "").strip() or None
    data = load_shopping()
    count, marked = _sync_shopping_from_intake(INTAKE_DB, data, since=since)
    if not INTAKE_DB.exists():
        flash("Intake DB not found — set CLOCKWORK_INTAKE_DB.", "error")
        return redirect(url_for("shopping"))
    if count == 0:
        flash("No new matches found in recent receipts.", "success")
    else:
        data["last_synced_at"] = datetime.datetime.now().isoformat(timespec="seconds")
        save_shopping(data)
        _log_event(SHOPPING_HISTORY_FILE, "sync", detail=f"owned {count}: {', '.join(marked)}")
        flash(
            f"Marked {count} item{'s' if count != 1 else ''} as owned: {', '.join(marked)}.",
            "success",
        )
    return redirect(url_for("shopping"))


@app.post("/shopping/ai-categorize")
def shopping_ai_categorize():
    if not _ollama_available():
        flash(
            "Ollama is not reachable — start crew-chief before using AI features.",
            "error",
        )
        return redirect(url_for("shopping"))
    replace_existing = request.form.get("scope", "missing") == "all"
    data = load_shopping()
    try:
        result = _ai_categorize_shopping(data, replace_existing=replace_existing)
    except Exception as exc:
        flash(f"AI categorize failed: {exc}", "error")
        return redirect(url_for("shopping"))
    _finish_ai_categorize(
        data,
        result,
        save=save_shopping,
        history_file=SHOPPING_HISTORY_FILE,
        nothing_message=(
            "Every item already has the suggested subcategory — nothing to change."
            if replace_existing
            else "Every item already has a subcategory — nothing to categorize."
        ),
    )
    return redirect(url_for("shopping"))


@app.post("/shopping/ai-rules")
def shopping_ai_rules():
    if not _ollama_available():
        flash(
            "Ollama is not reachable — start crew-chief before using AI features.",
            "error",
        )
        return redirect(url_for("shopping"))
    if not INTAKE_DB.exists():
        flash("Intake DB not found — set CLOCKWORK_INTAKE_DB.", "error")
        return redirect(url_for("shopping"))
    data = load_shopping()
    try:
        added, model = _ai_generate_shopping_rules(data, INTAKE_DB)
    except Exception as exc:
        flash(f"AI rules generation failed: {exc}", "error")
        return redirect(url_for("shopping"))
    if added == 0:
        flash(
            "No new alias tokens generated — try after more receipts are scanned.",
            "success",
        )
    else:
        flash(
            f"Added {added} new alias token{'s' if added != 1 else ''} via {model}.",
            "success",
        )
    return redirect(url_for("shopping"))


@app.post("/shopping/restore")
def shopping_restore():
    slot = request.form.get("slot", "").strip()
    if slot not in ("hot", "cold", "archive"):
        flash("Invalid backup slot.", "error")
        return redirect(url_for("shopping"))
    hot, cold, archive = _backup_slots(SHOPPING_FILE)
    slot_file = {"hot": hot, "cold": cold, "archive": archive}[slot]
    if not slot_file.exists():
        flash(f"No {slot} backup found.", "error")
        return redirect(url_for("shopping"))
    _rotate_backup(SHOPPING_FILE)
    shutil.copy2(slot_file, SHOPPING_FILE)
    _log_event(SHOPPING_HISTORY_FILE, "restore", detail=f"from {slot}")
    flash(f"Restored shopping list from {slot} backup.", "success")
    return redirect(url_for("shopping"))


@app.get("/shopping/history")
def shopping_history():
    entries = _read_history(SHOPPING_HISTORY_FILE)
    counts: dict[str, int] = {}
    for e in entries:
        if e.get("action") in ("add", "remove") and e.get("item"):
            counts[e["item"]] = counts.get(e["item"], 0) + 1
    recurring = sorted(counts.items(), key=lambda x: x[1], reverse=True)[:20]
    return render_template("shopping-history.html", entries=entries, recurring=recurring)


# ---------------------------------------------------------------------------
# Routes — to-watch
# ---------------------------------------------------------------------------

# Quality/format tokens stripped before fuzzy-matching filenames.
_QUALITY_RE = re.compile(
    r"\b(?:1080p|720p|2160p|4k|uhd|blu.?ray|bdrip|brrip|webrip|web.?dl|web|hdtv"
    r"|dvdrip|dvdscr|hdrip|hevc|h\.?264|h\.?265|x\.?264|x\.?265|avc|aac|dts"
    r"|dd[p]?5|atmos|10bit|remux|remastered|extended|theatrical|criterion"
    r"|amzn|pmntp|heve|mpeg2|divx|xvid|hd|cam|ts|r5|scr|dsr|pdvd|hq"
    r"|dolby|s\d{2}e\d{2}|season\s*\d+|s\d{2}|bone|ethel|etrg|yts\.\w+|yify"
    r"|sartre|galax[a-z]+|handjob|syncup|byndr|kyogo|yt[a-z]+)\b",
    re.IGNORECASE,
)


# TV show indicators: S01E01, Season 1, S01-S05, or standalone S01 (season pack).
# "Season" must be followed by a digit to avoid matching titles like "Hunting Season".
_TV_RE = re.compile(
    r"s\d{2}e\d{2}"  # S01E01
    r"|season\s+\d+"  # Season 1
    r"|s\d{2}-s\d{2}"  # S01-S05 (season range)
    r"|\bs\d{2}\b",  # S01 (word-bounded season pack)
    re.IGNORECASE,
)
_SEASON_RANGE_RE = re.compile(
    r"\bS(\d{1,2})\s*-\s*S?(\d{1,2})\b|\bSeason\s*(\d{1,2})\s*[-–]\s*(\d{1,2})\b", re.I
)

# Anime release groups / patterns common on Nyaa
_ANIME_RE = re.compile(
    r"\b(subsplease|erai.raws|horriblesubs|nyaa|crunchyroll.rip)\b",
    re.IGNORECASE,
)

# File suffixes that indicate an in-progress download
_INCOMPLETE_SUFFIXES = frozenset({".part", ".!qb", ".ut!", ".crdownload"})


def _has_incomplete_files(path: Path) -> bool:
    """Return True if path or any file inside it is an incomplete download."""
    if path.is_file():
        return path.suffix.lower() in _INCOMPLETE_SUFFIXES
    if path.is_dir():
        return any(f.suffix.lower() in _INCOMPLETE_SUFFIXES for f in path.rglob("*") if f.is_file())
    return False


def _classify_media(name: str) -> str:
    """Return 'tv', 'anime', or 'movie' based on filename heuristics."""
    if _ANIME_RE.search(name):
        return "anime"
    if _TV_RE.search(name):
        return "tv"
    return "movie"


def _sort_downloads_to_library() -> dict:
    """Symlink completed downloads into their library destinations.

    Creates a symlink in the library dir pointing back to the original file/folder
    in the torrent dir so Transmission can continue seeding without interruption.

    Returns {"linked": [...], "skipped": [...], "errors": [...]}.
    """
    dest_map = {"movie": _MOVIE_DIR, "tv": _TV_DIR, "anime": _ANIME_DIR}

    # Source dirs: torrent dirs that are not already a library destination
    library_dirs = set(dest_map.values())
    src_dirs = [d for d in _EXTRA_WATCH_DIRS if d.exists() and d not in library_dirs]

    linked: list[dict] = []
    skipped: list[dict] = []
    errors: list[dict] = []

    for src_dir in src_dirs:
        try:
            entries = list(src_dir.iterdir())
        except OSError as exc:
            errors.append({"name": str(src_dir), "error": str(exc)})
            continue

        for entry in entries:
            if entry.name.startswith("."):
                continue

            if _has_incomplete_files(entry):
                skipped.append({"name": entry.name, "reason": "in progress"})
                continue

            media_type = _classify_media(entry.name)
            dest_dir = dest_map[media_type]
            link = dest_dir / entry.name

            if link.exists() or link.is_symlink():
                skipped.append({"name": entry.name, "reason": "already in library"})
                continue

            try:
                dest_dir.mkdir(parents=True, exist_ok=True)
                link.symlink_to(entry.resolve())
                linked.append({"name": entry.name, "type": media_type, "dest": str(dest_dir)})
            except OSError as exc:
                errors.append({"name": entry.name, "error": str(exc)})

    return {"linked": linked, "skipped": skipped, "errors": errors}


def _completed_local_torrents() -> list[dict]:
    """Read Magneto's local RPC view before filing seeding-safe episode links."""
    import urllib.request as _ur

    with _ur.urlopen(f"{MAGNETO_URL.rstrip('/')}/api/torrents", timeout=8) as response:
        payload = json.loads(response.read())
    if not payload.get("ok") or not isinstance(payload.get("torrents"), list):
        raise RuntimeError("Magneto could not provide Transmission torrent status.")
    return payload["torrents"]


def _disk_downloads(torrents: list[dict]) -> tuple[list[dict], list[str]]:
    """Torrent-shaped records for entries sitting in the torrent dirs.

    Transmission forgets a torrent once it is removed (Magneto's "Remove" keeps the files), so
    filing from its live list alone strands a finished download. Anything on disk that no live
    torrent names is treated as complete; ``_has_incomplete_files`` still rejects partials.
    Returns ``(records, errors)``; an unreadable directory is reported, not fatal.
    """
    tracked = {(str(t.get("downloadDir") or ""), str(t.get("name") or "")) for t in torrents}
    records: list[dict] = []
    errors: list[str] = []
    for src_dir in _EXTRA_WATCH_DIRS:
        try:
            entries = list(src_dir.iterdir())
        except OSError as exc:
            errors.append(f"{src_dir}: {exc.strerror or exc}")
            continue
        for entry in entries:
            if entry.name.startswith(".") or (str(src_dir), entry.name) in tracked:
                continue
            records.append(
                {
                    "name": entry.name,
                    "downloadDir": str(src_dir),
                    "percentDone": 1,
                    "untracked": True,
                }
            )
    return records, errors


def _with_disk_downloads(torrents: list[dict]) -> tuple[list[dict], list[str]]:
    extra, errors = _disk_downloads(torrents)
    return list(torrents) + extra, errors


# An untouched-for-this-long rule keeps the mover away from a file still being written or one
# Magneto is about to move itself.
_ORPHAN_SETTLE_SECONDS = 600


def _library_link_targets() -> list[Path]:
    """Where the library's symlinks point; moving one of those sources would break the link."""
    targets: list[Path] = []
    for folder, dirs, files in os.walk(WATCH_DIR):
        for name in (*dirs, *files):
            path = os.path.join(folder, name)
            if os.path.islink(path):
                targets.append(Path(os.path.realpath(path)))
    return targets


def _orphan_blocker(entry: Path, videos: list[Path], now: float) -> str | None:
    """Why an untracked download must stay where it is, or ``None`` if it can move."""
    if _has_incomplete_files(entry):
        return "in progress"
    files = [entry] if entry.is_file() else [path for path in entry.rglob("*") if not path.is_dir()]
    for path in files:
        info = path.lstat()
        if now - max(info.st_mtime, info.st_ctime) < _ORPHAN_SETTLE_SECONDS:
            return "changed too recently"
    # A torrent removed part way can leave full-length files with unwritten holes.
    if any(video.stat().st_blocks * 512 < video.stat().st_size for video in videos):
        return "has unwritten gaps"
    return None


def _move_orphaned_downloads(torrents: list[dict]) -> dict:
    """Move finished videos that Transmission no longer lists into the library root.

    Magneto moves a download into the library only while Transmission still lists it. One removed
    first (files kept) would otherwise sit in the torrent dir, invisible to the library, for good.
    The library organizer sorts whatever lands in the root. Call this only with a torrent list
    that was really read: an unknown torrent may still be downloading or seeding.
    """
    tracked = {str(t.get("name") or "") for t in torrents}
    result: dict = {"moved": [], "skipped": [], "errors": []}
    links: list[Path] | None = None
    now = time.time()
    for src_dir in _EXTRA_WATCH_DIRS:
        if src_dir.resolve().is_relative_to(WATCH_DIR.resolve()):
            continue
        try:
            entries = sorted(src_dir.iterdir())
        except OSError:
            continue  # _disk_downloads reports the unreadable directory
        for entry in entries:
            if entry.name.startswith(".") or entry.name in tracked or entry.is_symlink():
                continue
            try:
                videos = media_library._video_files(entry, include_extras=True)
                if not videos:
                    continue
                reason = _orphan_blocker(entry, videos, now)
                if reason is None:
                    if links is None:
                        links = _library_link_targets()
                    source = entry.resolve()
                    if any(target.is_relative_to(source) for target in links):
                        reason = "the library already links to it"
                destination = WATCH_DIR / entry.name
                if reason is None and os.path.lexists(destination):
                    reason = "the library root already has this name"
                if reason is not None:
                    result["skipped"].append(f"{entry.name}: {reason}")
                    continue
                os.rename(entry, destination)
                result["moved"].append(entry.name)
            except OSError as exc:
                result["errors"].append(f"{entry.name}: {exc.strerror or exc}")
    return result


def _show_folder_title(folder: str) -> tuple[str, int | None]:
    """Split a library folder like ``Joe Pickett (2021)`` into title and year."""
    match = re.match(r"^(.*?)\s*\((\d{4})\)$", folder)
    if match:
        return match.group(1), int(match.group(2))
    return folder, None


def auto_file_completed_downloads() -> dict:
    """File finished downloads that nothing else will pick up.

    Runs without a live torrent and without a button press, so a finished download is
    never stranded by removing it from Transmission. Videos Transmission no longer lists move
    into the library root. Episodes it still lists (or any, while Magneto is down) are linked
    into show folders that already exist.
    """
    try:
        torrents = _completed_local_torrents()
        status_error = ""
    except Exception as exc:  # Magneto down: linking is still valid, moving is not
        torrents = []
        status_error = str(exc)
    orphans: dict = {"moved": [], "skipped": [], "errors": []}
    if not status_error:
        orphans = _move_orphaned_downloads(torrents)
    torrents, disk_errors = _with_disk_downloads(torrents)
    result: dict = {
        "moved": orphans["moved"],
        "linked": [],
        "skipped": orphans["skipped"],
        "errors": [*disk_errors, *orphans["errors"]],
    }
    if status_error:
        result["errors"].append(f"magneto status unavailable: {status_error}")
    shows = WATCH_DIR / media_library.SHOWS
    try:
        folders = sorted(
            p.name for p in shows.iterdir() if p.is_dir() and not p.name.startswith(".")
        )
    except OSError as exc:
        result["errors"].append(f"{shows}: {exc.strerror or exc}")
        return result
    release_titles = {
        _normalize_media_title(media_library.parse_release_name(str(t.get("name") or "")).title)
        for t in torrents
    }
    for folder in folders:
        title, year = _show_folder_title(folder)
        if _normalize_media_title(title) not in release_titles:
            continue
        built = _build_series_library(title, year, torrents)
        for key in ("linked", "skipped", "errors"):
            result[key].extend(built[key])
    return result


def _build_series_library(title: str, year: int | None, torrents: list[dict]) -> dict:
    """Link completed episode files into one show/season tree without moving seeds."""
    normalized_title = _normalize_media_title(title)
    if not normalized_title:
        raise ValueError("A recognizable series title is required.")
    destination = WATCH_DIR / media_library.SHOWS / media_library.title_folder(title, year)
    linked: list[str] = []
    skipped: list[str] = []
    errors: list[str] = []
    indexed_seasons: dict[int, set[int]] = {}
    for torrent in torrents:
        if (
            float(torrent.get("percentDone") or 0) < 1
            or int(torrent.get("leftUntilDone") or 0)
            or int(torrent.get("error") or 0)
        ):
            continue
        name = str(torrent.get("name") or "")
        if not name or Path(name).name != name:
            continue
        download_dir = str(torrent.get("downloadDir") or "")
        source_dir = Path(download_dir)
        if not source_dir.is_absolute() or source_dir == Path("/"):
            continue
        entry = source_dir / name
        if entry.is_symlink() or not entry.exists() or _has_incomplete_files(entry):
            continue
        release = media_library.parse_release_name(name)
        if _normalize_media_title(release.title) != normalized_title:
            continue
        try:
            videos = media_library._video_files(entry)
        except OSError as exc:
            errors.append(f"{name}: {exc}")
            continue
        for video in videos:
            if video.is_symlink():
                skipped.append(f"{video.name}: symbolic-link source")
                continue
            episode = media_library.parse_release_name(video.name)
            if episode.episode is None or episode.season is None:
                skipped.append(f"{video.name}: no episode number")
                continue
            season_dir = destination / f"Season {episode.season:02d}"
            existing = indexed_seasons.get(episode.season)
            if existing is None:
                existing = set()
                if season_dir.is_dir():
                    for current in season_dir.iterdir():
                        if current.suffix.lower() not in media_library.VIDEO_EXTS:
                            continue
                        found = media_library.parse_release_name(current.name)
                        if found.episode is not None:
                            existing.update(
                                range(
                                    found.episode,
                                    (found.episode_end or found.episode) + 1,
                                )
                            )
                indexed_seasons[episode.season] = existing
            episode_numbers = set(
                range(episode.episode, (episode.episode_end or episode.episode) + 1)
            )
            if existing & episode_numbers:
                skipped.append(f"{video.name}: episode already filed")
                continue
            target = season_dir / video.name
            if target.exists() or target.is_symlink():
                skipped.append(f"{video.name}: already present")
                continue
            try:
                season_dir.mkdir(parents=True, exist_ok=True)
                target.symlink_to(video.resolve())
                existing.update(episode_numbers)
                linked.append(str(target.relative_to(WATCH_DIR)))
                for companion in video.parent.glob(f"{video.stem}.*"):
                    if (
                        companion.is_symlink()
                        or companion.suffix.lower() not in media_library.COMPANION_EXTS
                    ):
                        continue
                    companion_target = season_dir / companion.name
                    if not companion_target.exists() and not companion_target.is_symlink():
                        companion_target.symlink_to(companion.resolve())
            except OSError as exc:
                errors.append(f"{video.name}: {exc}")
    return {"linked": linked, "skipped": skipped, "errors": errors}


def _normalize_media_title(s: str) -> str:
    s = s.lower()
    # Release names commonly spell ``and`` as either ``&`` or a standalone
    # ``n`` (for example, "Ed, Edd n Eddy").  Canonicalize the conjunction
    # before punctuation is discarded so list titles compare consistently.
    s = s.replace("&", " and ")
    s = re.sub(r"[\._]", " ", s)  # dots/underscores → space
    s = re.sub(r"\[.*?\]", " ", s)  # [1080p], [YTS.MX], ...
    s = re.sub(r"\([^)]*\)", " ", s)  # (1999), (2008), (2007-2009)
    s = _QUALITY_RE.sub(" ", s)
    s = re.sub(r"\b\d{4}\b", " ", s)  # bare year tokens
    s = re.sub(r"\bwww\.\S+", " ", s)  # www.UIndex.org prefixes
    s = re.sub(r"[^a-z0-9 ]", " ", s)  # strip remaining punctuation
    s = re.sub(r"\bn\b", "and", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _same_media_title(norm_a: str, norm_b: str) -> bool:
    """Two normalized titles are equal across harmless spelling variants.

    Lookups canonicalize titles ("Spaceballs") while a watch-list entry keeps
    the spelling it was typed with ("space balls"), so exact equality misses.
    Articles and a simple plural are also ignored, allowing a typed
    ``House of dragons`` to resolve to ``House of the Dragon`` without using a
    broad fuzzy-title match.
    """
    if not norm_a or not norm_b:
        return False
    if norm_a.replace(" ", "") == norm_b.replace(" ", ""):
        return True

    def meaningful_words(value: str) -> tuple[str, ...]:
        words = []
        for word in value.split():
            if word in {"a", "an", "the", "of"}:
                continue
            if len(word) > 4 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
                word = word[:-1]
            words.append(word)
        return tuple(words)

    left, right = meaningful_words(norm_a), meaningful_words(norm_b)
    return bool(left) and left == right


def _titles_match(norm_title: str, norm_entry: str) -> bool:
    """Return True if every significant word in norm_title appears in norm_entry."""
    if _same_media_title(norm_title, norm_entry):
        return True
    title_words = norm_title.split()
    sig = {w for w in title_words if len(w) >= 3}
    if not sig:
        sig = set(title_words)
    entry_words = set(norm_entry.split())
    # A list title may have been entered with a harmless word boundary that a
    # release title does not use ("anchor man" / "Anchorman").  Permit one or
    # more adjacent pairs to be covered by their joined release token while
    # still requiring every other significant title word.
    covered = sig & entry_words
    for left, right in zip(title_words, title_words[1:], strict=False):
        if left + right in entry_words:
            covered.update({left, right} & sig)
    return bool(sig) and sig <= covered


# Common public announce trackers appended to every constructed magnet link.
_ANNOUNCE_TRACKERS = (
    "udp://tracker.opentrackr.org:1337/announce",
    "udp://open.tracker.cl:1337/announce",
    "udp://tracker.openbittorrent.com:6969/announce",
    "udp://tracker.torrent.eu.org:451/announce",
)


def _build_magnet(infohash: str, name: str) -> str:
    import urllib.parse as _up

    dn = _up.quote_plus(name)
    tr = "&".join(f"tr={_up.quote_plus(t)}" for t in _ANNOUNCE_TRACKERS)
    return f"magnet:?xt=urn:btih:{infohash}&dn={dn}&{tr}"


def _extract_quality(name: str) -> str:
    for q in ("2160p", "4K", "1080p", "720p", "480p"):
        if q.lower() in name.lower():
            return "4K" if q == "4K" else q
    return ""


def _series_release_details(name: str) -> dict:
    """Expose episode and season-pack labels for the to-watch search UI."""
    parsed = media_library.parse_release_name(name)
    season_range = _SEASON_RANGE_RE.search(name)
    if season_range:
        start = int(season_range.group(1) or season_range.group(3))
        end = int(season_range.group(2) or season_range.group(4))
        if end > start:
            return {
                "season": start,
                "season_end": end,
                "episode": None,
                "episode_end": None,
                "release_type": "series_pack",
            }
    if parsed.kind != media_library.SHOWS or parsed.season is None:
        return {
            "season": None,
            "season_end": None,
            "episode": None,
            "episode_end": None,
            "release_type": "other",
        }
    return {
        "season": parsed.season,
        "season_end": None,
        "episode": parsed.episode,
        "episode_end": parsed.episode_end,
        "release_type": "episode" if parsed.episode is not None else "season_pack",
    }


def _search_torrents_csv(query: str, limit: int = 20) -> list[dict]:
    """Search torrents-csv.com and return results sorted by seeders."""
    import urllib.parse as _up
    import urllib.request as _ur

    qs = _up.urlencode({"q": query, "size": min(limit, 100)})
    try:
        with _ur.urlopen(f"https://torrents-csv.com/service/search?{qs}", timeout=10) as resp:
            data = json.loads(resp.read())
    except Exception:
        return []
    results = []
    for t in data.get("torrents") or []:
        ih = str(t.get("infohash") or "").strip()
        name = str(t.get("name") or "").strip()
        if not ih or not name:
            continue
        results.append(
            {
                "name": name,
                "infohash": ih,
                "magnet": _build_magnet(ih, name),
                "seeders": int(t.get("seeders") or 0),
                "leechers": int(t.get("leechers") or 0),
                "size_bytes": int(t.get("size_bytes") or 0),
                "quality": _extract_quality(name),
                "source": "torrents-csv",
                **_series_release_details(name),
            }
        )
    return sorted(results, key=lambda r: r["seeders"], reverse=True)[:limit]


def _joined_title_query_variants(query: str, title: str) -> tuple[str, ...]:
    """Retry variants for a title accidentally split across a word boundary.

    Torrent search is deliberately exact and ``anchor man`` therefore misses
    releases filed as ``Anchorman``.  Keep the original query first, then join
    one title boundary at a time while preserving a year or episode suffix.
    This stays deterministic and much narrower than a fuzzy search.
    """
    if not title or query[: len(title)].casefold() != title.casefold():
        return ()
    suffix = query[len(title) :]
    if suffix and not suffix[0].isspace():
        return ()
    variants = []
    for boundary in re.finditer(r"\s+", title):
        variant = title[: boundary.start()] + title[boundary.end() :] + suffix
        if variant != query and variant not in variants:
            variants.append(variant)
    return tuple(variants)


def _omitted_title_query_variants(query: str, title: str) -> tuple[str, ...]:
    """Retry a long title with one likely-misspelled word omitted.

    The torrent index treats every word as required, so one typo can hide an
    otherwise exact result.  Only titles with at least four words qualify and
    only substantial words are omitted.  Longest words are tried first because
    they carry the most spelling risk while the remaining words keep the query
    specific.
    """
    if not title or query[: len(title)].casefold() != title.casefold():
        return ()
    suffix = query[len(title) :]
    if suffix and not suffix[0].isspace():
        return ()
    words = title.split()
    if len(words) < 4:
        return ()
    indices = sorted(range(len(words)), key=lambda index: (-len(words[index]), index))
    return tuple(
        " ".join(words[:index] + words[index + 1 :]) + suffix
        for index in indices
        if len(words[index]) >= 4
    )


def _similar_torrent_titles(results: list[dict], title: str) -> list[dict]:
    """Keep omission-fallback results that remain close to the full title."""
    wanted = _normalize_media_title(title)
    if not wanted:
        return []
    matches = []
    for result in results:
        parsed = media_library.parse_release_name(str(result.get("name") or ""))
        candidate = _normalize_media_title(parsed.title)
        if SequenceMatcher(None, wanted, candidate).ratio() >= 0.74:
            matches.append(result)
    return matches


def _search_torrents_csv_with_title_retry(query: str, title: str) -> list[dict]:
    """Search as entered, then retry conservative title typo variants."""
    results = _search_torrents_csv(query)
    if results:
        return results
    for variant in _omitted_title_query_variants(query, title):
        results = _similar_torrent_titles(_search_torrents_csv(variant), title)
        if results:
            return results
    for variant in _joined_title_query_variants(query, title):
        results = _search_torrents_csv(variant)
        if results:
            return results
    return []


def _merge_torrent_results(*groups: list[dict], limit: int = 40) -> list[dict]:
    """Merge providers by info hash, preserving source precedence for duplicates."""
    seen: set[str] = set()
    merged = []
    for group in groups:
        for result in group:
            magnet = str(result.get("magnet") or "")
            query = urllib.parse.parse_qs(magnet.partition("?")[2])
            key = str(result.get("infohash") or query.get("xt", [magnet])[0]).casefold()
            if key in seen:
                continue
            seen.add(key)
            merged.append(result)
    return sorted(merged, key=lambda item: item.get("seeders", 0), reverse=True)[:limit]


def _search_nyaa(query: str, limit: int = 20) -> list[dict]:
    """Search Nyaa.si RSS and return anime results sorted by seeders."""
    import urllib.parse as _up
    import urllib.request as _ur
    import xml.etree.ElementTree as _ET

    qs = _up.urlencode({"page": "rss", "q": query, "c": "1_0", "f": "0"})
    try:
        with _ur.urlopen(f"https://nyaa.si/?{qs}", timeout=10) as resp:
            raw = resp.read()
    except Exception:
        return []
    try:
        root = _ET.fromstring(raw)
    except _ET.ParseError:
        return []
    ns = {"nyaa": "https://nyaa.si/xmlns/nyaa"}
    channel = root.find("channel")
    if channel is None:
        return []
    results = []
    for item in channel.findall("item")[:limit]:
        title = str(item.findtext("title") or "").strip()
        infohash = str(item.findtext("nyaa:infoHash", "", ns)).strip()
        if not title or not infohash:
            continue
        results.append(
            {
                "name": title,
                "infohash": infohash,
                "magnet": _build_magnet(infohash, title),
                "seeders": int(item.findtext("nyaa:seeders", "0", ns) or 0),
                "leechers": int(item.findtext("nyaa:leechers", "0", ns) or 0),
                "size_bytes": 0,
                "size_str": str(item.findtext("nyaa:size", "", ns)),
                "quality": _extract_quality(title),
                "source": "nyaa",
                **_series_release_details(title),
            }
        )
    return sorted(results, key=lambda r: r["seeders"], reverse=True)


def _magneto_target_url(host_id: str | None) -> tuple[str | None, str]:
    """Resolve an explicit approved remote Magneto host, if one was selected."""
    if not host_id:
        return MAGNETO_URL.rstrip("/"), ""
    if not MAGNETO_HOSTS_FILE:
        return (
            None,
            "Torrent host selection is not configured on this Clockwork instance.",
        )
    try:
        raw = json.loads(Path(MAGNETO_HOSTS_FILE).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return None, f"Cannot read configured Magneto hosts: {exc}"
    hosts = raw.get("hosts") if isinstance(raw, dict) else None
    if not isinstance(hosts, list):
        return None, "Configured Magneto hosts must contain a hosts array."
    for host in hosts:
        if not isinstance(host, dict) or host.get("id") != host_id:
            continue
        url = host.get("url")
        if not isinstance(url, str):
            return None, "Configured Magneto host URL is invalid."
        parsed = urlsplit(url)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            return None, "Configured Magneto host URL is invalid."
        # This process talks to its own Magneto over loopback. Other targets
        # stay on their protected mesh URL and require the client identity below.
        if host.get("current") is True:
            return MAGNETO_URL.rstrip("/"), ""
        if parsed.scheme != "https":
            return None, "A remote Magneto host must use an HTTPS mTLS URL."
        return url.rstrip("/"), ""
    return None, f"Unknown torrent host: {host_id}"


def _magneto_opener(url: str, cookie_jar):
    """Create the narrowly-configured client used only for a Magneto target."""
    import urllib.request as _ur

    parsed = urlsplit(url)
    if parsed.scheme == "http":
        return _ur.build_opener(_ur.HTTPCookieProcessor(cookie_jar))
    if not (MAGNETO_MTLS_CA_FILE and MAGNETO_MTLS_CLIENT_CERT and MAGNETO_MTLS_CLIENT_KEY):
        raise RuntimeError(
            "mTLS certificate, key, and CA files are required for a remote Magneto host."
        )
    context = ssl.create_default_context(cafile=MAGNETO_MTLS_CA_FILE)
    context.load_cert_chain(MAGNETO_MTLS_CLIENT_CERT, MAGNETO_MTLS_CLIENT_KEY)
    return _ur.build_opener(_ur.HTTPCookieProcessor(cookie_jar), _ur.HTTPSHandler(context=context))


def _proxy_to_magneto(magnet: str, host_id: str | None = None) -> tuple[bool, str]:
    """Submit a magnet link to one explicit Magneto host via its web UI."""
    import http.cookiejar as _cj
    import urllib.parse as _up
    import urllib.request as _ur

    magneto_url, target_error = _magneto_target_url(host_id)
    if magneto_url is None:
        return False, target_error
    try:
        jar = _cj.CookieJar()
        opener = _magneto_opener(magneto_url, jar)
        resp = opener.open(f"{magneto_url}/", timeout=8)
        html = resp.read().decode("utf-8", errors="replace")
        m = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
        if not m:
            return False, "No CSRF token found in Magneto response."
        data = _up.urlencode({"magnet": magnet, "csrf_token": m.group(1)}).encode()
        req = _ur.Request(
            f"{magneto_url}/torrents",
            data=data,
            headers={"Referer": f"{magneto_url}/"},
        )
        opener.open(req, timeout=10)
        return True, ""
    except Exception as exc:
        return False, str(exc)


# ---------------------------------------------------------------------------
# Routes - server-backed personal lists
# ---------------------------------------------------------------------------

# Boolean triage flags on a To Code item, stored as "yes" when set. Items with
# none of them are ready for an unattended agent to work on.
CODE_FLAGS = ("in_person", "requires_human", "requires_sudo")

SIMPLE_LIST_CONFIGS = {
    "todo": {
        "page": "to-do",
        "file_var": "TODO_FILE",
        "history_var": "TODO_HISTORY_FILE",
        "title": "To Do",
        "icon": "✓",
        "home_icon": "🏠",
        "primary": "title",
        "status": "done",
        "default_category": "Tasks",
        "default_categories": ["Tasks", "Projects", "Errands", "Goals"],
        "done_label": "done",
        "todo_label": "to do",
        "reset_label": "not done",
        "item_placeholder": "Add task...",
        "category_placeholder": "New list...",
        "name_label": "List",
    },
    "watch": {
        "page": "to-watch",
        "file_var": "WATCH_LIST_FILE",
        "history_var": "WATCH_LIST_HISTORY_FILE",
        "title": "To Watch",
        "icon": "📺",
        "primary": "title",
        "status": "watched",
        "default_category": "Movies",
        "default_categories": ["Movies", "TV Shows", "Anime", "Documentaries"],
        "done_label": "watched",
        "todo_label": "to watch",
        "reset_label": "unwatched",
        "item_placeholder": "Add title or Title (Year)...",
        "category_placeholder": "New list (e.g. Live Shows)...",
        "name_label": "List",
        "extras": [
            "year",
            "youtube_video_id",
            "youtube_playlist_item_id",
            "youtube_url",
            "youtube_channel",
            "youtube_account",
            "apple_tv_kind",
            "apple_tv_id",
            "apple_tv_url",
            "release_title",
        ],
    },
    "read": {
        "page": "to-read",
        "file_var": "READ_LIST_FILE",
        "history_var": "READ_LIST_HISTORY_FILE",
        "title": "To Read",
        "icon": "📚",
        "primary": "title",
        "status": "watched",
        "default_category": "Books",
        "default_categories": ["Books", "Articles", "Papers", "Comics"],
        "done_label": "read",
        "todo_label": "to read",
        "reset_label": "unread",
        "item_placeholder": "Add title or Title (Year)...",
        "category_placeholder": "New list...",
        "name_label": "List",
        "extras": ["year"],
    },
    "listen": {
        "page": "to-listen",
        "file_var": "LISTEN_LIST_FILE",
        "history_var": "LISTEN_LIST_HISTORY_FILE",
        "title": "To Listen",
        "icon": "🎧",
        "primary": "title",
        "status": "watched",
        "default_category": "Albums",
        "default_categories": ["Albums", "Podcasts", "Audiobooks", "Radio"],
        "done_label": "listened",
        "todo_label": "to listen",
        "reset_label": "unlistened",
        "item_placeholder": "Add title, artist, or Title (Year)...",
        "category_placeholder": "New list...",
        "name_label": "List",
        "extras": [
            "year",
            "youtube_video_id",
            "youtube_playlist_item_id",
            "youtube_url",
            "youtube_channel",
            "youtube_account",
            "spotify_kind",
            "spotify_id",
            "spotify_uri",
            "spotify_url",
            "spotify_artist",
            "apple_music_kind",
            "apple_music_id",
            "apple_music_url",
        ],
        "ollama": True,
    },
    "eat": {
        "page": "to-eat",
        "file_var": "EAT_LIST_FILE",
        "history_var": "EAT_LIST_HISTORY_FILE",
        "title": "To Eat",
        "icon": "🍽️",
        "primary": "title",
        "status": "visited",
        "default_category": "Restaurants",
        "default_categories": ["Restaurants", "Cafes", "Bars", "Takeout"],
        "done_label": "been",
        "todo_label": "to try",
        "reset_label": "not yet",
        "item_placeholder": "Add restaurant...",
        "category_placeholder": "New list (e.g. Date night)...",
        "name_label": "List",
        "extras": ["cuisine", "place"],
    },
    "invest": {
        "page": "to-invest",
        "file_var": "INVEST_LIST_FILE",
        "history_var": "INVEST_LIST_HISTORY_FILE",
        "title": "To Invest",
        "icon": "📈",
        "primary": "ticker",
        "status": "holding",
        "default_category": "Stocks",
        "default_categories": ["Stocks", "ETFs", "Crypto", "Bonds", "REITs"],
        "done_label": "holding",
        "todo_label": "watching",
        "reset_label": "watching",
        "item_placeholder": "AAPL or AAPL Apple Inc",
        "category_placeholder": "New category...",
        "name_label": "Category",
        "extras": ["name", "allocation_pct", "target_pct"],
        "ollama": True,
        "holdings_sync": True,
    },
    "code": {
        "page": "to-code",
        "file_var": "CODE_LIST_FILE",
        "history_var": "CODE_LIST_HISTORY_FILE",
        "title": "To Code",
        "icon": "💻",
        "primary": "title",
        "status": "done",
        "default_category": "util",
        "default_categories": [
            "archive",
            "doc",
            "health",
            "research",
            "util",
            "sec",
            "dedicated",
        ],
        "done_label": "done",
        "todo_label": "to code",
        "reset_label": "not done",
        "item_placeholder": "Add backlog item...",
        "category_placeholder": "New repo group...",
        "name_label": "Repo group",
        "extras": ["repo", "priority", "added", *CODE_FLAGS],
    },
}

CODE_PRIORITIES = ("P1", "P2", "P3", "P4")
CODE_PRIORITY_LABELS = {
    "P1": "Urgent",
    "P2": "High",
    "P3": "Normal",
    "P4": "Low",
}


def _extra_code_repos() -> list[str]:
    """Repositories to suggest on the To Code add form beyond the discovered ones.

    Comes from ``CLOCKWORK_CODE_EXTRA_REPOS`` (comma-separated) so a repository
    that cannot be discovered, such as a private one, is named in the local
    service environment rather than in this public source.
    """
    raw = os.environ.get("CLOCKWORK_CODE_EXTRA_REPOS", "")
    return [name for name in (part.strip() for part in raw.split(",")) if name]


def _auto_sort_code_item(text: str, category: str, repo: str, data: dict):
    """Fill in a blank group and/or repository with a decision model (web/code_triage.py).

    Only called when one is blank. The group follows from the repository; a model that is
    unreachable or unsure leaves ``unknown``."""
    names = [str(i.get("repo") or "") for c in data["categories"] for i in c["items"]]
    canonical = code_triage.canonical_repos([*names, *_extra_code_repos()])
    env = os.environ
    return code_triage.classify(
        text,
        group=category,
        repo=canonical.get(repo.casefold(), repo) if repo else "",
        group_of_repo=code_triage.groups_by_repo(data),
        repos=code_triage.repo_catalog(
            BASE_DIR.parents[1], sorted(canonical.values(), key=str.casefold)
        ),
        client=code_triage.systemone_client(
            env.get("CLOCKWORK_TRIAGE_URL", code_triage.DEFAULT_URL)
        ),
        model=env.get("CLOCKWORK_TRIAGE_MODEL", code_triage.MODEL),
        threshold=float(env.get("CLOCKWORK_TRIAGE_THRESHOLD", code_triage.THRESHOLD)),
    )


def _clean_code_priority(value) -> str:
    """Return a canonical P1-P4 rating, or "" when unrated or unrecognised."""
    text = str(value or "").strip().upper()
    if text.isdigit():
        text = f"P{text}"
    return text if text in CODE_PRIORITIES else ""


def _clean_code_flag(value) -> str:
    """Return "yes" when a triage flag is set, else ""."""
    if isinstance(value, str):
        return "yes" if value.strip().lower() in ("1", "true", "yes", "on") else ""
    return "yes" if value else ""


def _format_invest_percentage(value: float) -> str:
    """Return a compact percentage string with enough precision for small positions."""

    return f"{value:.4f}".rstrip("0").rstrip(".") or "0"


def _clean_invest_target(value) -> str:
    """Validate and normalize an optional 0-100 investment target percentage."""

    text = str(value or "").strip()
    if not text:
        return ""
    try:
        number = float(text)
    except (TypeError, ValueError) as exc:
        raise ValueError("target must be a number from 0 to 100") from exc
    if not math.isfinite(number) or number < 0 or number > 100:
        raise ValueError("target must be a number from 0 to 100")
    return _format_invest_percentage(number)


def _apply_code_triage(item: dict, *, priority=None, **flags) -> None:
    """Set or clear the triage fields; ``None`` leaves a field unchanged."""
    if priority is not None:
        cleaned = _clean_code_priority(priority)
        if cleaned:
            item["priority"] = cleaned
        else:
            item.pop("priority", None)
    for flag in CODE_FLAGS:
        if flags.get(flag) is None:
            continue
        cleaned = _clean_code_flag(flags[flag])
        if cleaned:
            item[flag] = cleaned
        else:
            item.pop(flag, None)


def _code_triage_detail(item: dict) -> str:
    labels = {
        "in_person": "in person",
        "requires_human": "requires human",
        "requires_sudo": "requires sudo",
    }
    return ", ".join(
        [
            item.get("priority", "unrated"),
            *(labels[f] for f in CODE_FLAGS if item.get(f)),
        ]
    )


def _simple_list_config(key: str) -> dict:
    if key not in SIMPLE_LIST_CONFIGS:
        abort(404)
    cfg = dict(SIMPLE_LIST_CONFIGS[key])
    cfg["key"] = key
    cfg["file"] = globals()[cfg["file_var"]]
    cfg["history_file"] = globals()[cfg["history_var"]]
    return cfg


def _simple_list_key_from_page(page: str) -> str:
    for key, cfg in SIMPLE_LIST_CONFIGS.items():
        if cfg["page"] == page:
            return key
    abort(404)


def _simple_list_default_data(cfg: dict) -> dict:
    return {"categories": [{"name": name, "items": []} for name in cfg["default_categories"]]}


def _parse_simple_item(raw: str, cfg: dict) -> dict:
    raw = raw.strip()
    if cfg["primary"] == "ticker":
        parts = raw.split()
        ticker = parts[0].upper() if parts else ""
        item = {"ticker": ticker, cfg["status"]: False}
        name = " ".join(parts[1:]).strip()
        if name:
            item["name"] = name
        return item
    match = re.match(r"^(.+?)\s*\((\d{4})\)\s*$", raw)
    if match:
        return {
            "title": match.group(1).strip(),
            "year": match.group(2),
            cfg["status"]: False,
        }
    return {"title": raw, cfg["status"]: False}


def _normalize_simple_list_data(data: dict, cfg: dict) -> dict:
    categories = data.get("categories") if isinstance(data, dict) else None
    if not isinstance(categories, list):
        categories = []
    normalized = {"categories": []}
    primary = cfg["primary"]
    status = cfg["status"]
    for cat in categories:
        if not isinstance(cat, dict):
            continue
        name = str(cat.get("name") or "").strip()
        if not name:
            continue
        items = []
        for item in cat.get("items", []):
            if not isinstance(item, dict):
                continue
            raw_primary = item.get(primary) or item.get("title") or item.get("name")
            value = str(raw_primary or "").strip()
            if primary == "ticker":
                value = value.upper()
            if not value:
                continue
            normalized_item = {
                primary: value,
                status: bool(item.get(status, item.get("done", item.get("watched", False)))),
            }
            for field in cfg.get("extras", []):
                if field == "priority":
                    cleaned = _clean_code_priority(item.get(field))
                elif field in CODE_FLAGS:
                    cleaned = _clean_code_flag(item.get(field))
                elif field == "added":
                    day = code_age.parse_day(item.get(field))
                    cleaned = day.isoformat() if day else ""
                elif field == "target_pct":
                    try:
                        cleaned = _clean_invest_target(item.get(field))
                    except ValueError:
                        cleaned = ""
                elif field == "allocation_pct":
                    try:
                        allocation = float(item.get(field))
                    except (TypeError, ValueError):
                        cleaned = ""
                    else:
                        cleaned = (
                            _format_invest_percentage(allocation)
                            if math.isfinite(allocation)
                            else ""
                        )
                else:
                    cleaned = str(item.get(field) or "").strip()
                if cleaned:
                    normalized_item[field] = cleaned
            items.append(normalized_item)
        normalized_category = {"name": name, "items": items}
        if cfg.get("key") == "invest":
            target_mode = str(cat.get("target_mode") or "global").strip().lower()
            if target_mode == "basket":
                normalized_category["target_mode"] = "basket"
            try:
                basket_target = _clean_invest_target(cat.get("basket_target_pct"))
            except ValueError:
                basket_target = ""
            if basket_target:
                normalized_category["basket_target_pct"] = basket_target
        normalized["categories"].append(normalized_category)
    if not normalized["categories"]:
        return _simple_list_default_data(cfg)
    return normalized


def _simple_list_adapter(key: str):
    """Return the opt-in external list-store authority adapter, if configured.

    The adapter is supplied by a separate package, named only in local
    configuration via ``CLOCKWORK_LIST_STORE_MODULE`` so this public repository
    does not hard-code a private dependency. The module must expose
    ``ClockworkPersonalListAdapter``, ``PersonalListSpec``, and
    ``SQLiteResourceStore``.
    """

    database = os.environ.get("CLOCKWORK_LIST_STORE_DB", "").strip()
    if not database:
        return None
    origin = os.environ.get("CLOCKWORK_LIST_STORE_ORIGIN", "").strip()
    if not origin:
        raise RuntimeError(
            "CLOCKWORK_LIST_STORE_ORIGIN is required when CLOCKWORK_LIST_STORE_DB is set"
        )
    module_name = os.environ.get("CLOCKWORK_LIST_STORE_MODULE", "").strip()
    if not module_name:
        raise RuntimeError(
            "CLOCKWORK_LIST_STORE_MODULE is required when CLOCKWORK_LIST_STORE_DB is set; "
            "set it to the import path of the list-store adapter package"
        )
    try:
        adapter_module = importlib.import_module(module_name)
        adapter_cls = adapter_module.ClockworkPersonalListAdapter
        spec_cls = adapter_module.PersonalListSpec
        store_cls = adapter_module.SQLiteResourceStore
    except (ImportError, AttributeError) as exc:
        raise RuntimeError(
            f"list-store adapter module {module_name!r} is not importable or is missing "
            "ClockworkPersonalListAdapter / PersonalListSpec / SQLiteResourceStore"
        ) from exc
    cfg = _simple_list_config(key)
    return adapter_cls(
        store_cls(database),
        spec_cls(
            key,
            cfg["primary"],
            cfg["status"],
            tuple(cfg.get("extras", ())),
        ),
    )


def _simple_list_origin() -> str:
    origin = os.environ.get("CLOCKWORK_LIST_STORE_ORIGIN", "").strip()
    if not origin:
        raise RuntimeError(
            "CLOCKWORK_LIST_STORE_ORIGIN is required when CLOCKWORK_LIST_STORE_DB is set"
        )
    return origin


def load_simple_list(key: str) -> dict:
    cfg = _simple_list_config(key)
    adapter = _simple_list_adapter(key)
    if adapter is not None:
        data = adapter.export_legacy_json()
        return data if data["categories"] else _simple_list_default_data(cfg)
    path = cfg["file"]
    if path.exists():
        with contextlib.suppress(json.JSONDecodeError, OSError):
            return _normalize_simple_list_data(json.loads(path.read_text()), cfg)
    return _simple_list_default_data(cfg)


def save_simple_list(key: str, data: dict, *, operation_id: str | None = None) -> None:
    cfg = _simple_list_config(key)
    adapter = _simple_list_adapter(key)
    if adapter is not None:
        adapter.reconcile_legacy_json(
            data,
            origin_node=_simple_list_origin(),
            operation_id=operation_id or str(uuid.uuid4()),
            actor="clockwork-web",
        )
        return
    path = cfg["file"]
    path.parent.mkdir(parents=True, exist_ok=True)
    _rotate_backup(path)
    path.write_text(json.dumps(_normalize_simple_list_data(data, cfg), indent=2))


def _complete_watched_movie(event: dict) -> None:
    """Complete an equivalent movie row after the library records playback.

    Episodes deliberately do not complete their parent show. Movie matching is
    limited to deterministic title equivalence plus a compatible year.
    """
    if event.get("kind") != "movie":
        return
    event_title = str(event.get("title") or "").strip()
    event_norm = _normalize_media_title(event_title)
    event_year_match = re.search(r"\b((?:19|20)\d{2})\b", event_title)
    event_year = event_year_match.group(1) if event_year_match else ""
    if not event_norm:
        return

    cfg = _simple_list_config("watch")
    data = load_simple_list("watch")
    completed: list[tuple[str, str]] = []
    for category in data["categories"]:
        if re.search(r"tv|show|series|anime", str(category["name"]), re.I):
            continue
        for item in category["items"]:
            if item.get(cfg["status"]):
                continue
            item_year = str(item.get("year") or "").strip()
            if item_year and event_year and item_year != event_year:
                continue
            item_title = str(item.get("title") or "").strip()
            if not _same_media_title(_normalize_media_title(item_title), event_norm):
                continue
            item[cfg["status"]] = True
            completed.append((str(category["name"]), item_title))
    if not completed:
        return
    save_simple_list("watch", data)
    for category, item_title in completed:
        _log_event(
            cfg["history_file"],
            cfg["done_label"],
            item=item_title,
            category=category,
            detail="library playback",
        )


def _find_simple_category(data: dict, name: str) -> dict | None:
    return next((c for c in data["categories"] if c["name"].lower() == name.lower()), None)


def _simple_item_value(item: dict, cfg: dict) -> str:
    return str(item.get(cfg["primary"]) or "").strip()


def _find_simple_item(cat: dict, value: str, cfg: dict, *, repo: str | None = None) -> dict | None:
    wanted = value.strip().upper() if cfg["primary"] == "ticker" else value.strip().lower()
    for item in cat["items"]:
        current = _simple_item_value(item, cfg)
        current = current.upper() if cfg["primary"] == "ticker" else current.lower()
        if current == wanted and (
            cfg.get("key") != "code"
            or repo is None
            or str(item.get("repo") or "").casefold() == repo.strip().casefold()
        ):
            return item
    return None


INVEST_ASSET_CLASS_CATEGORIES = {
    "Stocks": "Stocks",
    "Mutual Funds": "ETFs",
    "ETFs": "ETFs",
    "Bonds": "Bonds",
    "Fixed Income": "Bonds",
    "REITs": "REITs",
    "Crypto": "Crypto",
}


def _load_invest_holdings_payload() -> dict:
    if not HOLDINGS_AGGREGATE_FILE.exists():
        raise FileNotFoundError(f"Holdings file not found: {HOLDINGS_AGGREGATE_FILE}")
    payload = json.loads(HOLDINGS_AGGREGATE_FILE.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or not isinstance(payload.get("holdings"), list):
        raise ValueError("Holdings file does not contain a holdings list")
    return payload


def _invest_market_value(holding: dict) -> float | None:
    try:
        value = float(holding.get("total_ending_value"))
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def _invest_kind(category_name: str) -> str:
    """What a To Invest row is: a coin (the Crypto category) or an asset (a stock, ETF or fund)."""

    return "crypto" if str(category_name).strip().casefold() == "crypto" else "asset"


def _invest_holding_rows(holdings: list) -> list[dict]:
    """Holdings as separate instruments: ``ticker``, ``kind``, ``value``, ``asset_class``, ``description``.

    The export gives every instrument its own record (``instrument_id`` is ``T`` for AT&T and
    ``crypto:T`` for the coin), so AT&T and the Threshold coin never share a row. An older export that
    merged a symbol across a stock and a coin is split here by each account's asset class.
    """

    rows: list[dict] = []
    for holding in holdings:
        if not isinstance(holding, dict):
            continue
        ticker = str(holding.get("ticker") or "").upper().strip()
        asset_class = str(holding.get("asset_class") or "").strip()
        description = str(holding.get("description") or "").strip()
        value = _invest_market_value(holding)
        if value is None or not ticker:
            continue
        instrument = str(holding.get("instrument_id") or "")
        accounts = holding.get("accounts") if isinstance(holding.get("accounts"), list) else []
        if instrument:
            kind = "crypto" if instrument.startswith("crypto:") else "asset"
            rows.append(_holding_row(ticker, kind, value, asset_class, description))
            continue
        coin = asset_class == "Crypto"
        coin_value = stock_value = 0.0
        stock_class = "" if coin else asset_class
        for account in accounts:
            try:
                account_value = float(account.get("ending_value"))
            except (AttributeError, TypeError, ValueError):
                continue
            if not math.isfinite(account_value):
                continue
            if str(account.get("asset_class") or "").strip() == "Crypto":
                coin_value += account_value
            else:
                stock_value += account_value
                stock_class = stock_class or str(account.get("asset_class") or "").strip()
        if coin_value and stock_value:  # legacy merged row: a coin and a stock or fund
            rows.append(_holding_row(ticker, "crypto", coin_value, "Crypto", description))
            rows.append(_holding_row(ticker, "asset", stock_value, stock_class, description))
        else:
            rows.append(
                _holding_row(
                    ticker,
                    "crypto" if coin else "asset",
                    value,
                    asset_class,
                    description,
                )
            )
    return rows


def _holding_row(ticker: str, kind: str, value: float, asset_class: str, description: str) -> dict:
    return {
        "ticker": ticker,
        "kind": kind,
        "value": value,
        "asset_class": asset_class,
        "description": description,
    }


# Categories computed from holdings and the classification export. Their
# cards share the page but not its totals, or every position would count twice.
INVEST_DERIVED_CATEGORIES = {"sectors": "sector", "industries": "industry"}
INVEST_UNCLASSIFIED = "UNCLASSIFIED"


def _is_invest_derived(category: dict) -> bool:
    return str(category.get("name", "")).strip().casefold() in INVEST_DERIVED_CATEGORIES


def _load_invest_classifications() -> dict[str, dict[str, str]]:
    """Read ticker -> {sector, industry}; a missing file means no classification."""

    if not INVEST_CLASSIFICATIONS_FILE.exists():
        return {}
    classes: dict[str, dict[str, str]] = {}
    with INVEST_CLASSIFICATIONS_FILE.open(encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            ticker = str(row.get("symbol") or "").upper().strip()
            if ticker and ticker not in classes:
                classes[ticker] = {
                    "sector": str(row.get("sector") or "").strip(),
                    "industry": str(row.get("industry") or "").strip(),
                }
    return classes


INVEST_CRYPTO_LABELS = ("FINANCIALS", "CRYPTO")  # (sector, industry): rolls up once


def _invest_industry_sectors(classes: dict[str, dict[str, str]]) -> dict[str, str]:
    """Pin each industry to one sector (its most common) so a ticker rolls up once."""

    votes: dict[str, dict[str, int]] = {}
    for row in classes.values():
        if row["industry"] and row["sector"]:
            tally = votes.setdefault(row["industry"].upper(), {})
            tally[row["sector"].upper()] = tally.get(row["sector"].upper(), 0) + 1
    result = {industry: max(t, key=lambda k: (t[k], k)) for industry, t in votes.items()}
    result[INVEST_CRYPTO_LABELS[1]] = INVEST_CRYPTO_LABELS[0]
    return result


def _invest_labels(
    ticker: str,
    classes: dict[str, dict[str, str]],
    industry_sectors: dict[str, str],
    is_coin: bool,
) -> tuple[str, str]:
    """Return the one (sector, industry) an instrument belongs to; a coin is its own industry."""

    if is_coin:
        return INVEST_CRYPTO_LABELS
    industry = (classes.get(ticker) or {}).get("industry", "").upper()
    sector = industry_sectors.get(industry, "")
    if industry and sector:
        return sector, industry
    return INVEST_UNCLASSIFIED, INVEST_UNCLASSIFIED


def _sync_invest_classifications(
    data: dict, holdings: list, classes: dict[str, dict[str, str]]
) -> int:
    """Rebuild the Sectors and Industries cards from the classification export.

    Each ticker belongs to exactly one industry and that industry to exactly one
    sector, so a position counts once at every level. A card's current
    percentage is the share of the whole portfolio held in its tickers. Existing
    targets and card order are kept; new cards start in order of current weight.
    """

    rows = _invest_holding_rows(holdings)
    portfolio_value = sum(r["value"] for r in rows)
    industry_sectors = _invest_industry_sectors(classes)
    changes = 0
    for name, level in (("Sectors", 0), ("Industries", 1)):
        wanted: dict[str, dict[str, float]] = {}
        for industry, sector in industry_sectors.items():
            wanted.setdefault((sector, industry)[level], {})
        for row in rows:
            label = _invest_labels(
                row["ticker"], classes, industry_sectors, row["kind"] == "crypto"
            )[level]
            shown = f"{row['ticker']}-USD" if row["kind"] == "crypto" else row["ticker"]
            bucket = wanted.setdefault(label, {})
            bucket[shown] = bucket.get(shown, 0.0) + row["value"]
        if not industry_sectors:
            continue
        category = _find_simple_category(data, name)
        if category is None:
            category = {"name": name, "items": []}
            data["categories"].append(category)
        category["target_mode"] = category.get("target_mode", "global")
        by_label = {str(i.get("ticker") or "").upper(): i for i in category["items"]}
        for label in sorted(wanted, key=lambda k: -sum(wanted[k].values())):
            members = wanted[label]
            total = sum(members.values())
            percent = (
                _format_invest_percentage(total / portfolio_value * 100)
                if portfolio_value > 0
                else "0"
            )
            top = sorted(members.items(), key=lambda kv: -kv[1])[:5]
            detail = ", ".join(
                f"{t} {_format_invest_percentage(v / portfolio_value * 100)}%"
                for t, v in top
                if portfolio_value > 0
            )
            item = by_label.get(label)
            if item is None:
                if label == INVEST_UNCLASSIFIED and not members:
                    continue
                item = {"ticker": label, "holding": False}
                category["items"].append(item)
                by_label[label] = item
                changes += 1
            held = total > 0
            for key, value in (
                ("allocation_pct", percent),
                ("name", detail),
                ("holding", held),
            ):
                if item.get(key) != value and (value or key in item):
                    item[key] = value
                    changes += 1
            if not detail:
                item.pop("name", None)
    return changes


def _rebalance_invest_targets(
    data: dict,
    edits: list[tuple[str, str, float | None]],
    classes: dict[str, dict[str, str]],
) -> list[str]:
    """Apply target edits so sectors, industries and tickers always agree.

    Every ticker target is a share of the whole portfolio and all of them sum to
    100%. An industry or sector target is the sum of the tickers under it, so a
    ticker edit rolls up; an industry or sector edit is spread over the tickers
    beneath it in proportion to their current targets (or current holdings when
    they have none) and everything else is scaled to keep the total at 100%.
    ``edits`` holds (category, label, percent). Every typed value is fixed: an
    edit nested under another typed card is fitted inside it, and cards nobody
    typed share what is left in proportion to their current targets. Typed
    values that cannot all hold (a ticker above its sector, siblings over 100%)
    are refused. Returns the
    problems found; on any problem nothing is changed.
    """

    industry_sectors = _invest_industry_sectors(classes)
    _summary, totals = _invest_allocation_summary(data)

    leaves: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for category in data["categories"]:
        if _is_invest_derived(category):
            continue
        info = totals.get(category["name"], {}).get("item_targets", {})
        for item in category["items"]:
            ticker = str(item.get("ticker") or "").upper().strip()
            # one leaf per row: a ticker may sit in two categories (BTC the ETF and BTC the coin)
            if not ticker or (category["name"].casefold(), ticker) in seen:
                continue
            seen.add((category["name"].casefold(), ticker))
            sector, industry = _invest_labels(
                ticker,
                classes,
                industry_sectors,
                _invest_kind(category["name"]) == "crypto",
            )
            try:
                current = float(item.get("allocation_pct") or 0)
            except (TypeError, ValueError):
                current = 0.0
            leaves.append(
                {
                    "item": item,
                    "category": category["name"].casefold(),
                    "ticker": ticker,
                    "sector": sector,
                    "industry": industry,
                    "had": "target_pct" in item,
                    "w": float((info.get(item["ticker"]) or {}).get("global", 0.0)),
                    "held": current,
                }
            )

    def total() -> float:
        return sum(leaf["w"] for leaf in leaves)

    if edits and total() <= 0:
        basis = sum(leaf["held"] for leaf in leaves)
        if basis > 0:
            for leaf in leaves:
                leaf["w"] = leaf["held"] * 100 / basis
    elif total() > 0:
        scale = 100 / total()
        for leaf in leaves:
            leaf["w"] *= scale

    cleared: set[int] = set()
    nodes: list[dict] = []
    for category, label, value in edits:
        key = category.strip().casefold()
        label = label.upper()
        if key == "sectors":
            level, members = 0, [leaf for leaf in leaves if leaf["sector"] == label]
        elif key == "industries":
            level, members = 1, [leaf for leaf in leaves if leaf["industry"] == label]
        else:
            level, members = (
                2,
                [
                    leaf
                    for leaf in leaves
                    if leaf["ticker"] == label and leaf["category"] == category.strip().casefold()
                ],
            )
        if not members:
            return [f"no listed tickers fall under {label.title()}"]
        if value is None:
            cleared.update(id(m) for m in members)
        nodes.append(
            {
                "level": level,
                "ids": frozenset(id(m) for m in members),
                "members": members,
                "value": value or 0.0,
                "label": label.title(),
            }
        )

    def distribute(members: list[dict], amount: float, inside: list[dict], name: str | None):
        """Split ``amount`` over ``members``, honouring every typed value inside.

        A typed node keeps exactly its value; edits nested under it are fitted
        within it. What no edit claims shares the remainder in proportion to its
        current targets, so unrelated edits never move a value you typed.
        """

        top = [
            n
            for n in inside
            if not any(
                o is not n and o["level"] < n["level"] and n["ids"] <= o["ids"] for o in inside
            )
        ]
        fixed = sum(n["value"] for n in top)
        where = f" under {name}" if name else ""
        if fixed > amount + 1e-6:
            raise ValueError(
                f"the targets typed{where} add up to {_format_invest_percentage(fixed)}%, "
                f"over the {_format_invest_percentage(amount)}% available"
            )
        taken: set[int] = set()
        for node in top:
            nested = [
                o
                for o in inside
                if o is not node and node["level"] < o["level"] and o["ids"] <= node["ids"]
            ]
            distribute(node["members"], node["value"], nested, node["label"])
            taken |= node["ids"]
        rest = [m for m in members if id(m) not in taken]
        left = amount - fixed
        if not rest:
            if left > 1e-6 and name:
                raise ValueError(
                    f"the targets typed under {name} add up to "
                    f"{_format_invest_percentage(fixed)}%, short of {_format_invest_percentage(amount)}%"
                )
            return
        basis = [m["w"] for m in rest]
        if sum(basis) <= 0:
            basis = [m["held"] for m in rest]
        if sum(basis) <= 0:
            basis = [1.0] * len(rest)
        for m, share in zip(rest, basis, strict=True):
            m["w"] = left * share / sum(basis)

    if nodes:
        try:
            distribute(leaves, 100.0, nodes, None)
        except ValueError as exc:
            return [str(exc)]

    if total() > 0:  # nothing outside an edit to absorb the change: rescale it all
        scale = 100 / total()
        for leaf in leaves:
            leaf["w"] *= scale
    rounded = {id(leaf): float(_format_invest_percentage(max(leaf["w"], 0.0))) for leaf in leaves}
    for category in data["categories"]:
        category.pop("basket_target_pct", None)
        category.pop("target_mode", None)
    for leaf in leaves:
        share = rounded[id(leaf)]
        if share > 0 or (leaf["had"] and id(leaf) not in cleared):
            leaf["item"]["target_pct"] = _format_invest_percentage(share)
        else:
            leaf["item"].pop("target_pct", None)

    sector_sums: dict[str, float] = {}
    industry_sums: dict[str, float] = {}
    for leaf in leaves:
        share = rounded[id(leaf)]
        sector_sums[leaf["sector"]] = sector_sums.get(leaf["sector"], 0.0) + share
        industry_sums[leaf["industry"]] = industry_sums.get(leaf["industry"], 0.0) + share
    for category in data["categories"]:
        sums = {"sectors": sector_sums, "industries": industry_sums}.get(
            str(category.get("name", "")).strip().casefold()
        )
        if sums is None:
            continue
        for item in category["items"]:
            amount = sums.get(str(item.get("ticker") or "").upper(), 0.0)
            if amount > 0 or "target_pct" in item:
                item["target_pct"] = _format_invest_percentage(amount)
    return []


def _merge_invest_holdings(data: dict, holdings: list) -> tuple[int, int, int, int, int]:
    """Mark current instruments held, add new ones, and refresh allocation percentages.

    An instrument is a stock or fund by its ticker, or a coin by its ticker in the Crypto category,
    so AT&T and the Threshold coin are different rows with their own allocations. The denominator
    includes every valued aggregate position, including Core Account cash that is intentionally
    omitted from the visible investment list, so each percentage is tied to the full portfolio.
    A true duplicate (the same instrument listed in two categories) shows its value on the first
    row only, so the page never counts a position twice.
    """

    homes: dict[tuple[str, str], list[dict]] = {}
    for category in data["categories"]:
        if _is_invest_derived(category):
            continue
        kind = _invest_kind(category["name"])
        for item in category["items"]:
            ticker = str(item.get("ticker") or "").upper().strip()
            if ticker:
                homes.setdefault((kind, ticker), []).append(item)

    rows = _invest_holding_rows(holdings)
    portfolio_value = sum(r["value"] for r in rows)
    values: dict[tuple[str, str], float] = {}
    for row in rows:
        key = (row["kind"], row["ticker"])
        values[key] = values.get(key, 0.0) + row["value"]

    def percent(key: tuple[str, str]) -> str:
        value = values.get(key, 0.0)
        if portfolio_value <= 0 or value <= 0:
            return ""
        return _format_invest_percentage(value / portfolio_value * 100)

    allocation_changes = 0
    for key, items in homes.items():
        for position, item in enumerate(items):
            desired = percent(key) if position == 0 else ""
            current = str(item.get("allocation_pct") or "")
            if desired:
                if current != desired:
                    item["allocation_pct"] = desired
                    allocation_changes += 1
            elif "allocation_pct" in item:
                item.pop("allocation_pct", None)
                allocation_changes += 1

    marked = added = named = skipped = 0
    for row in rows:
        ticker, kind, asset_class = row["ticker"], row["kind"], row["asset_class"]
        if asset_class == "Core Account":
            skipped += 1
            continue
        key = (kind, ticker)
        existing = homes.get(key)
        if existing:
            first = existing[0]
            if not first.get("holding", False):
                first["holding"] = True
                marked += 1
            if row["description"] and not first.get("name"):
                first["name"] = row["description"]
                named += 1
            continue
        category_name = (
            "Crypto"
            if kind == "crypto"
            else INVEST_ASSET_CLASS_CATEGORIES.get(asset_class, "Stocks")
        )
        category = _find_simple_category(data, category_name)
        if category is None:
            category = {"name": category_name, "items": []}
            data["categories"].append(category)
        item = {"ticker": ticker, "holding": True}
        if row["description"]:
            item["name"] = row["description"]
        desired = percent(key)
        if desired:
            item["allocation_pct"] = desired
            allocation_changes += 1
        category["items"].append(item)
        homes[key] = [item]
        added += 1

    return marked, added, named, skipped, allocation_changes


def _invest_row_anchors(
    data: dict,
) -> tuple[dict[str, str], dict[str, list[tuple[str, str]]], dict[str, list[tuple[str, str]]]]:
    """Page anchors for every To Invest row, and how rows that share a ticker relate.

    All three maps are keyed ``"<category>|<ticker>"``. The first row of a ticker keeps
    ``invest-item-TICKER`` (the link Tradility uses); a later row gets
    ``invest-item-TICKER--category``. ``duplicates`` lists the other rows of the *same instrument*
    (a stock or fund listed in two categories); ``shared`` lists rows of a *different* instrument
    that merely has the same symbol (AT&T and the Threshold coin), which are not duplicates.
    """
    rows: dict[str, list[tuple[str, str]]] = {}
    for category in data["categories"]:
        if _is_invest_derived(category):
            continue
        kind = _invest_kind(category["name"])
        for item in category["items"]:
            ticker = str(item.get("ticker") or "").upper().strip()
            if ticker:
                rows.setdefault(ticker, []).append((category["name"], kind))
    anchors: dict[str, str] = {}
    duplicates: dict[str, list[tuple[str, str]]] = {}
    shared: dict[str, list[tuple[str, str]]] = {}
    for ticker, listed in rows.items():
        for index, (name, _kind) in enumerate(listed):
            anchors[f"{name}|{ticker}"] = (
                f"invest-item-{ticker}" if index == 0 else f"invest-item-{ticker}--{_slug(name)}"
            )
        for name, kind in listed:
            same = [(n, anchors[f"{n}|{ticker}"]) for n, k in listed if n != name and k == kind]
            other = [(n, anchors[f"{n}|{ticker}"]) for n, k in listed if k != kind]
            if same:
                duplicates[f"{name}|{ticker}"] = same
            if other:
                shared[f"{name}|{ticker}"] = other
    return anchors, duplicates, shared


def _invest_card_links(data: dict, cards: frozenset[str]) -> dict[str, str]:
    """Which Tradility card each To Invest row opens, keyed ``"<category>|<ticker>"``.

    A stock or fund opens the card with its own symbol. A coin opens ``SYMBOL-USD`` (how Tradility
    names a coin whose symbol a stock or fund also uses) or, when nothing collides, the plain symbol.
    """
    assets = {
        str(i.get("ticker") or "").upper().strip()
        for c in data["categories"]
        if _invest_kind(c["name"]) == "asset" and not _is_invest_derived(c)
        for i in c["items"]
    }
    links: dict[str, str] = {}
    for category in data["categories"]:
        if _is_invest_derived(category):
            continue
        kind = _invest_kind(category["name"])
        for item in category["items"]:
            ticker = str(item.get("ticker") or "").upper().strip()
            if kind == "asset" and ticker in cards:
                links[f"{category['name']}|{ticker}"] = ticker
            elif kind == "crypto":
                if f"{ticker}-USD" in cards:
                    links[f"{category['name']}|{ticker}"] = f"{ticker}-USD"
                elif ticker in cards and ticker not in assets:
                    links[f"{category['name']}|{ticker}"] = ticker
    return links


def _invest_allocation_summary(data: dict) -> tuple[dict, dict[str, dict]]:
    """Build page and category totals without persisting derived display state."""

    current_total = target_total = 0.0
    category_totals: dict[str, dict] = {}
    has_current = False
    for category in data["categories"]:
        derived = _is_invest_derived(category)
        target_mode = "basket" if category.get("target_mode") == "basket" else "global"
        basket_target = 0.0
        with contextlib.suppress(TypeError, ValueError):
            basket_target = float(category.get("basket_target_pct") or 0)
        category_current = category_input_total = category_target = 0.0
        item_targets = {}
        for item in category["items"]:
            if "allocation_pct" in item:
                with contextlib.suppress(TypeError, ValueError):
                    category_current += float(item["allocation_pct"])
                    has_current = True
            if "target_pct" in item:
                with contextlib.suppress(TypeError, ValueError):
                    target_input = float(item["target_pct"])
                    global_target = (
                        basket_target * target_input / 100
                        if target_mode == "basket"
                        else target_input
                    )
                    category_input_total += target_input
                    category_target += global_target
                    item_targets[item["ticker"]] = {
                        "input": target_input,
                        "global": global_target,
                    }
        if not derived:
            current_total += category_current
            target_total += category_target
        category_totals[category["name"]] = {
            "current": category_current,
            "target": category_target,
            "mode": target_mode,
            "basket_target": basket_target,
            "input_total": category_input_total,
            "item_targets": item_targets,
        }
    return (
        {
            "has_current": has_current,
            "current": current_total,
            "target": target_total,
            "target_remaining": 100 - target_total,
        },
        category_totals,
    )


def load_todo() -> dict:
    return load_simple_list("todo")


def save_todo(data: dict) -> None:
    save_simple_list("todo", data)


def _normalize_todo_data(data: dict) -> dict:
    return _normalize_simple_list_data(data, _simple_list_config("todo"))


def _find_todo_category(data: dict, name: str) -> dict | None:
    return _find_simple_category(data, name)


def _find_todo_item(cat: dict, title: str) -> dict | None:
    return _find_simple_item(cat, title, _simple_list_config("todo"))


def _merge_youtube_playlist(
    data: dict, cfg: dict, videos: list[dict[str, str]], category_name: str
) -> tuple[int, int, int, int]:
    """Add new playlist videos without deleting, moving, or title-matching local rows.

    Returns ``(added, linked, conflicts, changed)``. An exact-title collision is
    left alone because titles are Clockwork's local item identity; guessing that
    it is the same video would attach provider state to the wrong row.
    """

    by_video_id: dict[str, dict] = {}
    local_titles: set[str] = set()
    for category in data["categories"]:
        for item in category["items"]:
            local_titles.add(_simple_item_value(item, cfg).casefold())
            video_id = str(item.get("youtube_video_id") or "").strip()
            if video_id:
                by_video_id.setdefault(video_id, item)

    target = _find_simple_category(data, category_name)
    added = linked = conflicts = changed = 0
    for video in videos:
        video_id = str(video.get("video_id") or "").strip()
        title = str(video.get("title") or "").strip()
        if not video_id or not title:
            continue
        metadata = {
            "youtube_video_id": video_id,
            "youtube_playlist_item_id": str(video.get("playlist_item_id") or "").strip(),
            "youtube_url": str(video.get("url") or "").strip(),
            "youtube_channel": str(video.get("channel") or "").strip(),
            "youtube_account": str(video.get("account") or "").strip(),
        }
        existing = by_video_id.get(video_id)
        if existing is not None:
            linked += 1
            for field, value in metadata.items():
                if value and existing.get(field) != value:
                    existing[field] = value
                    changed += 1
            continue
        if title.casefold() in local_titles:
            conflicts += 1
            continue
        if target is None:
            target = {"name": category_name, "items": []}
            data["categories"].append(target)
        item = {cfg["primary"]: title, cfg["status"]: False, **metadata}
        target["items"].append(item)
        by_video_id[video_id] = item
        local_titles.add(title.casefold())
        added += 1
        changed += 1
    return added, linked, conflicts, changed


def _youtube_link_fields(value: str) -> dict[str, str]:
    video_id = youtube_api.video_id_from_url(value)
    return {
        "youtube_video_id": video_id,
        "youtube_url": youtube_api.video_url(video_id),
    }


def _active_youtube_video_ids(data: dict, cfg: dict) -> list[str]:
    """Return distinct explicitly linked videos still active in the local queue."""

    video_ids: list[str] = []
    seen: set[str] = set()
    for category in data["categories"]:
        for item in category["items"]:
            video_id = str(item.get("youtube_video_id") or "").strip()
            if item.get(cfg["status"]) or not video_id or video_id in seen:
                continue
            seen.add(video_id)
            video_ids.append(video_id)
    return video_ids


def _spotify_link_fields(value: str) -> dict[str, str]:
    link = spotify_api.parse_link(value)
    return {k: v for k, v in link.items() if k != "spotify_artist"}


def _merge_spotify_playlist(
    data: dict, cfg: dict, tracks: list[dict[str, str]], category_name: str
) -> tuple[int, int, int, int]:
    """Add new playlist tracks/episodes without deleting, moving, or title-matching local rows.

    Same contract as ``_merge_youtube_playlist``: returns ``(added, linked, conflicts, changed)``
    and leaves an exact-title collision alone.
    """

    by_uri: dict[str, dict] = {}
    local_titles: set[str] = set()
    for category in data["categories"]:
        for item in category["items"]:
            local_titles.add(_simple_item_value(item, cfg).casefold())
            uri = str(item.get("spotify_uri") or "").strip()
            if uri:
                by_uri.setdefault(uri, item)

    target = _find_simple_category(data, category_name)
    added = linked = conflicts = changed = 0
    for track in tracks:
        uri = str(track.get("spotify_uri") or "").strip()
        title = str(track.get("title") or "").strip()
        if not uri or not title:
            continue
        metadata = {
            key: str(track.get(key) or "").strip()
            for key in (
                "spotify_kind",
                "spotify_id",
                "spotify_uri",
                "spotify_url",
                "spotify_artist",
            )
        }
        existing = by_uri.get(uri)
        if existing is not None:
            linked += 1
            for field, value in metadata.items():
                if value and existing.get(field) != value:
                    existing[field] = value
                    changed += 1
            continue
        if title.casefold() in local_titles:
            conflicts += 1
            continue
        if target is None:
            target = {"name": category_name, "items": []}
            data["categories"].append(target)
        item = {cfg["primary"]: title, cfg["status"]: False, **metadata}
        target["items"].append(item)
        by_uri[uri] = item
        local_titles.add(title.casefold())
        added += 1
        changed += 1
    return added, linked, conflicts, changed


def _active_spotify_uris(data: dict, cfg: dict) -> list[str]:
    """Distinct linked tracks/episodes still active locally (albums etc. cannot be playlist items)."""

    uris: list[str] = []
    for category in data["categories"]:
        for item in category["items"]:
            uri = str(item.get("spotify_uri") or "").strip()
            if (
                item.get(cfg["status"])
                or not uri
                or item.get("spotify_kind") not in spotify_api.PUSHABLE_KINDS
                or uri in uris
            ):
                continue
            uris.append(uri)
    return uris


def _render_simple_list(key: str):
    cfg = _simple_list_config(key)
    data = load_simple_list(key)
    if key == "code":
        category_views = []
        visible_repos = set()
        sort = request.args.get("sort", "")
        sort = sort if sort in code_age.SORTS else "priority"
        today = datetime.date.today()
        history = code_age.history_dates(_read_history(cfg["history_file"]))
        for category in data["categories"]:
            by_repo = {}
            for item in category["items"]:
                added = code_age.added_date(item, category["name"], history)
                item["added_on"] = added.isoformat() if added else ""
                item["age_days"] = code_age.age_days(added, today)
                item["age_label"] = code_age.label(item["age_days"])
                item["stale"] = code_age.is_stale(item["age_days"]) and not item.get(cfg["status"])
                repo = str(item.get("repo") or "Unassigned")
                group = by_repo.setdefault(repo.casefold(), {"name": repo, "items": []})
                group["items"].append(item)
                visible_repos.add(repo)
            groups = sorted(by_repo.values(), key=lambda group: group["name"].casefold())
            for group in groups:
                # Stable sort: open items first, then P1..P4 (unrated last), or by age.
                group["items"].sort(key=lambda item: code_age.sort_key(sort, item))
                group["remaining"] = sum(not item.get(cfg["status"]) for item in group["items"])
            category_views.append({**category, "groups": groups})
        total = sum(len(c["items"]) for c in data["categories"])
        done_count = sum(
            1 for c in data["categories"] for item in c["items"] if item.get(cfg["status"])
        )
        backup_exists, backup_mtimes = _backup_slot_info(cfg["file"])
        return render_template(
            "to-code.html",
            cfg=cfg,
            data=data,
            category_views=category_views,
            sort=sort,
            sorts=code_age.SORTS,
            stale_days=code_age.STALE_DAYS,
            stale_count=sum(
                1
                for view in category_views
                for group in view["groups"]
                for item in group["items"]
                if item["stale"]
            ),
            visible_repos=sorted(visible_repos, key=str.casefold),
            known_repos=_extra_code_repos(),
            priorities=CODE_PRIORITIES,
            priority_labels=CODE_PRIORITY_LABELS,
            flag_counts={
                flag: sum(
                    1
                    for c in data["categories"]
                    for item in c["items"]
                    if item.get(flag) and not item.get(cfg["status"])
                )
                for flag in CODE_FLAGS
            },
            ready_count=sum(
                1
                for c in data["categories"]
                for item in c["items"]
                if not item.get(cfg["status"]) and not any(item.get(f) for f in CODE_FLAGS)
            ),
            total=total,
            done_count=done_count,
            todo_count=total - done_count,
            backup_slots_exist=backup_exists,
            backup_slots_mtime=backup_mtimes,
        )
    total = sum(len(c["items"]) for c in data["categories"])
    done_count = sum(
        1 for c in data["categories"] for item in c["items"] if item.get(cfg["status"])
    )
    backup_exists, backup_mtimes = _backup_slot_info(cfg["file"])
    invest_summary, invest_category_totals = (
        _invest_allocation_summary(data) if key == "invest" else ({}, {})
    )
    watch_badges: dict[str, str] = {}
    if key == "watch":
        stats = watch_log.stats_by_title(watch_log.read())
        for category in data["categories"]:
            for item in category["items"]:
                row = watch_log.title_stats(stats, str(item.get("title", "")))
                if row:
                    watch_badges[str(item["title"])] = watch_log.badge(row)
    invest_order = ""
    if key == "invest":
        invest_order = request.args.get("order", "")
        invest_order = invest_order if invest_order in INVEST_ORDERS else ""
        if invest_order == "holding":
            for category in data["categories"]:
                category["items"] = sorted(
                    category["items"],
                    key=lambda i: -float(i.get("allocation_pct") or 0),
                )
    invest_rows = _invest_row_anchors(data) if key == "invest" else ({}, {}, {})
    youtube_accounts = youtube_api.settings_list_from_env() if key in {"watch", "listen"} else []
    youtube_state = youtube_api.public_status(youtube_accounts) if youtube_accounts else {}
    youtube_playlists = youtube_api.playlist_links(youtube_accounts, key)
    spotify_settings = spotify_api.settings_from_env() if key == "listen" else None
    return render_template(
        "to-list.html",
        cfg=cfg,
        data=data,
        invest_order=invest_order,
        watch_badges=watch_badges,
        total=total,
        done_count=done_count,
        todo_count=total - done_count,
        backup_slots_exist=backup_exists,
        backup_slots_mtime=backup_mtimes,
        invest_summary=invest_summary,
        invest_anchors=invest_rows[0],
        invest_duplicates=invest_rows[1],
        invest_shared=invest_rows[2],
        invest_card_links=(
            _invest_card_links(data, _tradility_card_tickers()) if key == "invest" else {}
        ),
        tradility_card_url=_tradility_card_url_template(),
        invest_category_totals=invest_category_totals,
        ollama_available=_ollama_available(),
        watch_available=WATCH_DIR.exists(),
        youtube_status=youtube_state.get(key, {}),
        youtube_account_count=youtube_state.get("account_count", 0),
        youtube_playlists=youtube_playlists,
        link_providers=[
            p for p in providers.for_page(key, providers.LINK) if p.id not in {"youtube", "spotify"}
        ],
        spotify_status=(spotify_api.public_status(spotify_settings) if spotify_settings else {}),
        spotify_playlist_url=(
            spotify_api.playlist_link(spotify_settings) if spotify_settings else ""
        ),
    )


@app.get("/to-do")
def to_do():
    return _render_simple_list("todo")


@app.get("/to-code")
def to_code():
    return _render_simple_list("code")


@app.get("/to-watch")
def to_watch():
    return _render_simple_list("watch")


@app.get("/library")
def library_page():
    return render_template("library.html")


def _int_arg(name: str) -> int | None:
    value = request.args.get(name, "").strip()
    return int(value) if value.isdigit() else None


@app.get("/api/library")
def library_search():
    """Search the media catalog built by ``web/media_library.py scan``.

    Query params: q, director, actor, genre, category (genre folder), kind (movies|shows), quality,
    codec, year_from, year_to, sort (title|year|added|size|rating).
    Response: {"available": bool, "count": int, "items": [...], "facets": {...}}
    """
    if not media_library.CATALOG_DB.exists():
        return jsonify({"available": False, "count": 0, "items": [], "facets": {}})
    conn = media_library.connect(media_library.CATALOG_DB)
    try:
        items = media_library.search_catalog(
            conn,
            q=request.args.get("q", "").strip(),
            director=request.args.get("director", "").strip(),
            actor=request.args.get("actor", "").strip(),
            genre=request.args.get("genre", "").strip(),
            kind=request.args.get("kind", "").strip(),
            category=request.args.get("category", "").strip(),
            quality=request.args.get("quality", "").strip(),
            codec=request.args.get("codec", "").strip(),
            year_from=_int_arg("year_from"),
            year_to=_int_arg("year_to"),
            sort=request.args.get("sort", "title"),
        )
        facets = media_library.catalog_facets(conn)
        suggestions = []
        query = request.args.get("q", "").strip()
        if query and not items:
            # Text search found nothing: offer near-miss titles to click. These are
            # separate from `items` and only ever fill the search box.
            catalog = [
                {"name": r["title"], "year": r["year"], "kind": r["kind"]}
                for r in conn.execute("SELECT title, year, kind FROM titles")
            ]
            suggestions = [
                {"title": c["name"], "year": c["year"], "kind": c["kind"]}
                for c in media_library.similar_titles(query, catalog, limit=5)
            ]
    finally:
        conn.close()
    root = media_library.LIBRARY_ROOT
    watch_stats = watch_log.stats_by_title(watch_log.read())
    for item in items:
        folder = Path(item.pop("folder"))
        item["folder_name"] = folder.name
        item["path"] = str(folder.relative_to(root)) if folder.is_relative_to(root) else None
        row = watch_log.title_stats(watch_stats, folder.name)
        item["watch"] = (
            {"badge": watch_log.badge(row), "ts": str(row["last"].get("ts", ""))} if row else None
        )
    if request.args.get("sort") == "watched":
        items.sort(key=lambda i: (i["watch"] or {}).get("ts", ""), reverse=True)
        items.sort(key=lambda i: i["watch"] is None)
    return jsonify(
        {
            "available": True,
            "count": len(items),
            "items": items,
            "facets": facets,
            "suggestions": suggestions,
        }
    )


@app.get("/to-read")
def to_read():
    return _render_simple_list("read")


@app.get("/to-listen")
def to_listen():
    return _render_simple_list("listen")


@app.get("/to-eat")
def to_eat():
    return _render_simple_list("eat")


@app.get("/api/youtube")
def youtube_status():
    """Report local integration readiness without reading or returning secrets."""

    return jsonify(
        {
            "ok": True,
            "youtube": youtube_api.public_status(youtube_api.settings_list_from_env()),
            "csrf_token": _csrf_token(),
        }
    )


@app.post("/<page>/sync-youtube")
def simple_list_sync_youtube(page):
    key = _simple_list_key_from_page(page)
    if key not in {"watch", "listen"}:
        abort(404)
    cfg = _simple_list_config(key)
    try:
        accounts = youtube_api.settings_list_from_env()
    except youtube_api.YouTubeError as exc:
        flash(f"YouTube sync failed: {exc}", "error")
        return redirect(url_for(_simple_list_endpoint(key)))
    configured = [account for account in accounts if account.playlist_id(key)]
    if not configured:
        flash(
            f"YouTube sync failed: no account has a To {key.title()} playlist configured",
            "error",
        )
        return redirect(url_for(_simple_list_endpoint(key)))
    data = load_simple_list(key)
    added = linked = conflicts = changed = playlist_total = pushed = 0
    failures: list[str] = []
    categories: list[str] = []
    remote_video_ids: dict[str, set[str]] = {}
    for account in configured:
        try:
            videos = youtube_api.playlist_videos(account, key)
        except (youtube_api.YouTubeError, OSError, RuntimeError) as exc:
            failures.append(f"{account.name}: {exc}")
            continue
        remote_video_ids[account.name] = {
            str(video.get("video_id") or "").strip()
            for video in videos
            if str(video.get("video_id") or "").strip()
        }
        result = _merge_youtube_playlist(data, cfg, videos, account.category(key))
        added += result[0]
        linked += result[1]
        conflicts += result[2]
        changed += result[3]
        playlist_total += len(videos)
        categories.append(account.category(key))
    if changed:
        save_simple_list(key, data)
    if not categories:
        flash(f"YouTube sync failed: {'; '.join(failures)}", "error")
        return redirect(url_for(_simple_list_endpoint(key)))

    local_video_ids = _active_youtube_video_ids(data, cfg)
    for account in configured:
        existing = remote_video_ids.get(account.name)
        if existing is None:
            continue
        for video_id in local_video_ids:
            if video_id in existing:
                continue
            try:
                youtube_api.add_video_to_playlist(account, key, video_id)
            except (youtube_api.YouTubeError, OSError, RuntimeError) as exc:
                failures.append(f"{account.name} / {video_id}: {exc}")
                continue
            existing.add(video_id)
            pushed += 1

    detail = (
        f"accounts={len(categories)}, added={added}, linked={linked}, conflicts={conflicts}, "
        f"playlist={playlist_total}, pushed={pushed}, failed={len(failures)}"
    )
    _log_event(cfg["history_file"], "sync-youtube", detail=detail)
    message = (
        f"YouTube sync checked {len(categories)} account(s), added {added}; "
        f"{linked} linked; {pushed} pushed."
    )
    if conflicts:
        message += f" {conflicts} exact-title conflict(s) were left unchanged."
    flash(message, "success")
    if failures:
        flash(f"Some YouTube accounts failed: {'; '.join(failures)}", "error")
    return redirect(url_for(_simple_list_endpoint(key)) + f"#{_slug(categories[0])}")


@app.post("/youtube/create-playlists")
def youtube_create_playlists():
    """Create only the missing private To Watch and To Listen playlists."""

    try:
        accounts = youtube_api.settings_list_from_env()
    except youtube_api.YouTubeError as exc:
        flash(f"YouTube playlist creation failed: {exc}", "error")
        return redirect(_return_path("/to-watch"))
    created = linked = 0
    failures: list[str] = []
    for account in accounts:
        for key, title in (("watch", "To Watch"), ("listen", "To Listen")):
            if account.playlist_id(key):
                continue
            try:
                playlist_id, was_created = youtube_api.ensure_private_playlist(account, title)
                youtube_api.set_playlist_id(account.name, key, playlist_id)
            except (youtube_api.YouTubeError, OSError, RuntimeError) as exc:
                failures.append(f"{account.name} / {title}: {exc}")
                continue
            created += int(was_created)
            linked += int(not was_created)
    if created or linked:
        flash(
            f"YouTube playlists ready: created {created}, linked {linked} existing.",
            "success",
        )
    if failures:
        flash(f"Some YouTube playlists were not created: {'; '.join(failures)}", "error")
    if not created and not linked and not failures:
        flash("All configured YouTube playlists are already ready.", "success")
    return redirect(_return_path("/to-watch"))


@app.get("/to-invest")
def to_invest():
    return _render_simple_list("invest")


@app.get("/to-tradility")
def to_tradility():
    if TRADILITY_WEB_URL:
        return redirect(TRADILITY_WEB_URL)
    return render_template("to-tradility.html", embedded=True)


@app.get("/theme-assets/<name>")
def theme_asset(name):
    """theme.css, theme.js or chrome.js: your rendered themes when there are any, else the vendored copy."""
    path = themes_admin.asset(name)
    if path is None:
        abort(404)
    response = send_file(path, mimetype=themes_admin.CONTENT_TYPES[name].split(";")[0])
    response.headers["Cache-Control"] = "no-cache"  # a saved theme shows on the next load
    return response


@app.get("/themes")
def themes_page():
    return render_template("themes.html", tool_found=themes_admin.tool() is not None)


@app.get("/api/themes")
def api_themes():
    try:
        return jsonify(
            {
                "ok": True,
                "state": themes_admin.state(),
                "catalog": _label_catalog(),
                "csrf_token": _csrf_token(),
            }
        )
    except themes_admin.ThemesError as exc:
        return (
            jsonify({"ok": False, "error": str(exc), "csrf_token": _csrf_token()}),
            503,
        )


def _themes_change(action):
    if not _has_valid_csrf_token():
        return jsonify({"ok": False, "error": "invalid csrf token"}), 403
    try:
        state = action()
    except themes_admin.ThemesError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    _publish_site_chrome()  # the Caddy copy follows the render
    return jsonify(
        {
            "ok": True,
            "state": state,
            "catalog": _label_catalog(),
            "csrf_token": _csrf_token(),
        }
    )


@app.post("/api/themes/apply")
def api_themes_apply():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"ok": False, "error": "send the themes as a JSON object"}), 400
    return _themes_change(lambda: themes_admin.apply(payload))


@app.post("/api/themes/reset")
def api_themes_reset():
    return _themes_change(themes_admin.reset)


def _code_repo_groups() -> list[str]:
    """To Code groups a placeholder may be filed under: the known families, plus any this list already has."""
    names = list(SIMPLE_LIST_CONFIGS["code"]["default_categories"])
    for category in load_simple_list("code").get("categories", []):
        name = str(category.get("name") or "").strip()
        if name and name not in names:
            names.append(name)
    return names


def _add_placeholder_backlog(card: dict) -> str:
    """File the work to build a placeholder. Returns ``added`` or ``already listed``."""
    title = f"Implement the {card['name']} placeholder card at {card['id']}"
    cfg = _simple_list_config("code")
    data = load_simple_list("code")
    category = _find_simple_category(data, card["repo_group"])
    if category is None:
        category = {"name": card["repo_group"], "items": []}
        data["categories"].append(category)
    if _find_simple_item(category, title, cfg, repo=card["repo"]):
        return "already listed"
    item = _parse_simple_item(title, cfg)
    item["repo"] = card["repo"]
    item["added"] = datetime.date.today().isoformat()
    category["items"].append(item)
    save_simple_list("code", data)
    _log_event(
        cfg["history_file"],
        "add",
        item=title,
        category=card["repo_group"],
        detail=card["repo"],
    )
    return "added"


def _placeholder_response(payload: dict):
    return jsonify(
        {
            "ok": True,
            "csrf_token": _csrf_token(),
            "cards": placeholders.load(),
            "groups": _placeholder_groups(),
            "repo_groups": _code_repo_groups(),
            **payload,
        }
    )


def _placeholder_groups() -> list[str]:
    names = [*_GROUP_ORDER, "Other"]
    for card in placeholders.load():
        if card["group"] not in names:
            names.append(card["group"])
    return names


@app.get("/api/placeholders")
def api_placeholders():
    try:
        cards = placeholders.load(strict=True)
    except placeholders.PlaceholderError as exc:
        return (
            jsonify({"ok": False, "error": str(exc), "csrf_token": _csrf_token()}),
            400,
        )
    return jsonify(
        {
            "ok": True,
            "cards": cards,
            "groups": _placeholder_groups(),
            "repo_groups": _code_repo_groups(),
            "csrf_token": _csrf_token(),
        }
    )


@app.post("/api/placeholders")
def api_placeholders_add():
    if not _has_valid_csrf_token():
        return jsonify({"ok": False, "error": "invalid csrf token"}), 403
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"ok": False, "error": "send the card as a JSON object"}), 400
    try:
        existing = placeholders.load(strict=True)
        if len(existing) >= placeholders.MAX_CARDS:
            raise placeholders.PlaceholderError(
                f"at most {placeholders.MAX_CARDS} placeholder cards"
            )
        taken = {item["id"] for item in _label_catalog()}
        card = placeholders.prepare(payload, taken, repo_groups=_code_repo_groups())
        code = _add_placeholder_backlog(card)
        placeholders.add(card)
    except placeholders.PlaceholderError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    return _placeholder_response({"card": card, "code": code})


@app.post("/api/placeholders/remove")
def api_placeholders_remove():
    if not _has_valid_csrf_token():
        return jsonify({"ok": False, "error": "invalid csrf token"}), 403
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"ok": False, "error": "send the card as a JSON object"}), 400
    try:
        removed = placeholders.remove(str(payload.get("id") or ""))
    except placeholders.PlaceholderError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    return _placeholder_response({"card": removed})


@app.get("/api/<list_key>")
def api_simple_list(list_key):
    key = list_key[3:] if list_key.startswith("to-") else list_key
    if key not in SIMPLE_LIST_CONFIGS:
        abort(404)
    return jsonify({"ok": True, "data": load_simple_list(key), "csrf_token": _csrf_token()})


@app.post("/<page>/add-category")
def simple_list_add_category(page):
    key = _simple_list_key_from_page(page)
    cfg = _simple_list_config(key)
    name = request.form.get("category", "").strip()
    if not name:
        flash(f"{cfg['name_label']} name cannot be empty.", "error")
        return redirect(url_for(_simple_list_endpoint(key)))
    data = load_simple_list(key)
    if _find_simple_category(data, name):
        flash(f'{cfg["name_label"]} "{name}" already exists.', "error")
        return redirect(url_for(_simple_list_endpoint(key)))
    data["categories"].append({"name": name, "items": []})
    save_simple_list(key, data)
    _log_event(cfg["history_file"], "add-category", category=name)
    return redirect(url_for(_simple_list_endpoint(key)))


@app.post("/<page>/delete-category")
def simple_list_delete_category(page):
    key = _simple_list_key_from_page(page)
    cfg = _simple_list_config(key)
    name = request.form.get("category", "").strip()
    data = load_simple_list(key)
    data["categories"] = [c for c in data["categories"] if c["name"] != name]
    save_simple_list(key, data)
    _log_event(cfg["history_file"], "delete-category", category=name)
    return redirect(url_for(_simple_list_endpoint(key)))


@app.post("/<page>/add-item")
def simple_list_add_item(page):
    key = _simple_list_key_from_page(page)
    cfg = _simple_list_config(key)
    category = request.form.get("category", "").strip()
    raw = request.form.get("item", request.form.get("title", "")).strip()
    if not raw:
        return redirect(url_for(_simple_list_endpoint(key)))
    data = load_simple_list(key)
    repo = request.form.get("repo", "").strip()
    if key == "code" and (not category or not repo) and code_triage.enabled():
        sorted_to = _auto_sort_code_item(raw, category, repo, data)
        category, repo = sorted_to.group, sorted_to.repo
        flash(sorted_to.describe(), "error" if sorted_to.error else "success")
        if _find_simple_category(data, category) is None:
            data["categories"].append({"name": category, "items": []})
    cat = _find_simple_category(data, category)
    if cat is None:
        flash(f'{cfg["name_label"]} "{category}" not found.', "error")
        return redirect(url_for(_simple_list_endpoint(key)))
    item = _parse_simple_item(raw, cfg)
    youtube_url = request.form.get("youtube_url", "").strip()
    if youtube_url and key in {"watch", "listen"}:
        try:
            item.update(_youtube_link_fields(youtube_url))
        except youtube_api.YouTubeError as exc:
            flash(str(exc), "error")
            return redirect(url_for(_simple_list_endpoint(key)) + f"#{_slug(category)}")
    spotify_url = request.form.get("spotify_url", "").strip()
    if spotify_url and key == "listen":
        try:
            item.update(_spotify_link_fields(spotify_url))
        except spotify_api.SpotifyError as exc:
            flash(str(exc), "error")
            return redirect(url_for(_simple_list_endpoint(key)) + f"#{_slug(category)}")
    if key == "code":
        if not repo:
            flash("Repository name cannot be empty.", "error")
            return redirect(url_for(_simple_list_endpoint(key)) + f"#{_slug(category)}")
        item["repo"] = repo
        item["added"] = datetime.date.today().isoformat()
        _apply_code_triage(
            item,
            priority=request.form.get("priority", ""),
            **{flag: request.form.get(flag, "") for flag in CODE_FLAGS},
        )
    value = _simple_item_value(item, cfg)
    if _find_simple_item(cat, value, cfg, repo=repo if key == "code" else None):
        flash(f'"{value}" is already in {repo or category}.', "error")
        return redirect(url_for(_simple_list_endpoint(key)))
    elsewhere = (
        [c["name"] for c in data["categories"] if c is not cat and _find_simple_item(c, value, cfg)]
        if key == "invest" and not _is_invest_derived(cat)
        else []
    )
    cat["items"].append(item)
    save_simple_list(key, data)
    _log_event(cfg["history_file"], "add", item=value, category=category, detail=repo)
    if elsewhere:
        flash(
            f'"{value}" is also in {", ".join(elsewhere)}: each row keeps its own target and '
            "its share of the holding.",
            "success",
        )
    return redirect(url_for(_simple_list_endpoint(key)) + f"#{_slug(category)}")


_PLAYLIST_CACHE: dict[str, tuple[float, object]] = {}
_PLAYLIST_CACHE_SECONDS = 60.0


def _playlist_cached(cache_key: str, refresh: bool, build):
    """``(value, error)``; fetches are cached briefly and a provider failure never raises."""
    now = time.monotonic()
    hit = _PLAYLIST_CACHE.get(cache_key)
    if hit and not refresh and now - hit[0] < _PLAYLIST_CACHE_SECONDS:
        return hit[1], ""
    try:
        value = build()
    except (
        youtube_api.YouTubeError,
        spotify_api.SpotifyError,
        OSError,
        RuntimeError,
    ) as exc:
        return None, str(exc)
    _PLAYLIST_CACHE[cache_key] = (now, value)
    return value, ""


def _playlist_providers(key: str) -> list[providers.Account]:
    """Connected accounts that can be browsed from a list page (see ``providers.py``)."""
    return providers.accounts_for(key, providers.BROWSE)


def _provider_playlists(account: providers.Account, key: str, refresh: bool):
    return _playlist_cached(
        f"pl:{account.id}", refresh, lambda: account.provider.playlists(account, key)
    )


def _provider_entries(account: providers.Account, key: str, playlist_id: str, refresh: bool):
    return _playlist_cached(
        f"it:{account.id}:{playlist_id}",
        refresh,
        lambda: account.provider.entries(account, key, playlist_id),
    )


def _youtube_matches(query: str, accounts: list[providers.Account], refresh: bool):
    """Read a few video candidates from the first healthy connected YouTube account."""

    failures: list[str] = []
    for account in accounts:
        if account.provider.id != "youtube":
            continue
        matches, error = _playlist_cached(
            f"youtube-match:{account.id}:{query}",
            refresh,
            lambda account=account: youtube_api.search_videos(account.settings, query),
        )
        if matches is not None:
            return matches, ""
        failures.append(f"{account.label}: {error}")
    return (
        [],
        "; ".join(failures) or "No connected YouTube account is available for search",
    )


@app.get("/<page>/playlist")
def simple_list_playlist(page):
    """Browse every playlist on the linked Spotify/YouTube accounts, beside local list state."""
    key = _simple_list_key_from_page(page)
    if key not in {"watch", "listen"}:
        abort(404)
    cfg = _simple_list_config(key)
    refresh = request.args.get("refresh") == "1"
    accounts = _playlist_providers(key)
    requested_source = request.args.get("source")
    chosen = next((a for a in accounts if a.id == requested_source), None)
    # ``source=youtube`` is a stable UI shortcut. Individual account ids include
    # a user-configured display name, so templates must not have to know them.
    if chosen is None and requested_source == "youtube":
        chosen = next((a for a in accounts if a.provider.id == "youtube"), None)
    if chosen is None:
        chosen = accounts[0] if accounts else None
    view: dict = {}
    if chosen is not None:
        playlists, list_error = _provider_playlists(chosen, key, refresh)
        playlists = playlists or []
        known = {row["id"] for row in playlists}
        # Only playlists the account itself lists can be opened (never an arbitrary id).
        wanted = request.args.get("playlist", "")
        if wanted not in known:
            wanted = chosen.queue if chosen.queue in known or not playlists else ""
            wanted = wanted or (playlists[0]["id"] if playlists else "")
        current = next((row for row in playlists if row["id"] == wanted), None)
        entries, entry_error = ([], "")
        if current is not None:
            entries, entry_error = _provider_entries(chosen, key, current["id"], refresh)
            entries = [dict(e) for e in entries or []]
            if chosen.provider.id == "spotify":
                requested_match = request.args.get("youtube_match", "")
                selected = next(
                    (entry for entry in entries if entry["match"][1] == requested_match),
                    None,
                )
                for entry in entries:
                    query = entry["title"]
                    entry["youtube_search_url"] = (
                        "https://www.youtube.com/results?"
                        + urllib.parse.urlencode({"search_query": query})
                    )
                    entry["youtube_match_url"] = (
                        f"{url_for('simple_list_playlist', page=cfg['page'])}?"
                        + urllib.parse.urlencode(
                            {
                                "source": chosen.id,
                                "playlist": current["id"],
                                "youtube_match": entry["match"][1],
                            }
                        )
                    )
                if selected is not None:
                    matches, match_error = _youtube_matches(selected["title"], accounts, refresh)
                    selected["youtube_matches"] = matches
                    selected["youtube_match_error"] = match_error
        data = load_simple_list(key)
        local: dict[tuple[str, str], dict] = {}
        for category in data["categories"]:
            for item in category["items"]:
                if item.get(chosen.field):
                    local.setdefault(
                        (chosen.field, str(item[chosen.field])),
                        {
                            "category": category["name"],
                            "done": bool(item.get(cfg["status"])),
                            "pushable": item.get("spotify_kind", "track")
                            in spotify_api.PUSHABLE_KINDS,
                        },
                    )
        remote = {e["match"] for e in entries}
        for entry in entries:
            entry["local"] = local.get(entry["match"])
        is_queue = current is not None and current["id"] == chosen.queue
        view = {
            "playlists": playlists,
            "owned_playlists": [p for p in playlists if p.get("ownership") == "owned"],
            "followed_playlists": [p for p in playlists if p.get("ownership") == "followed"],
            "list_error": list_error,
            "current": current,
            "entries": entries,
            "entry_error": entry_error,
            "is_queue": is_queue,
            "imported": sum(1 for e in entries if e["local"]),
            "unpushed": (
                sum(
                    1
                    for k, state in local.items()
                    if k not in remote and not state["done"] and state["pushable"]
                )
                if is_queue
                else 0
            ),
        }
    destinations: list[dict] = []
    if chosen is not None:
        for account in accounts:
            cross = account.field != chosen.field
            if not account.provider.can(providers.WRITE) or (
                cross and not account.provider.can(providers.SEARCH)
            ):
                continue
            lists, error = _provider_playlists(account, key, False)
            destinations.append(
                {"provider": account, "playlists": lists or [], "error": error, "cross": cross}
            )
        destinations.sort(key=lambda d: d["cross"])  # the same service stays first
    return render_template(
        "to-playlist.html",
        cfg=cfg,
        destinations=destinations,
        providers=accounts,
        chosen=chosen,
        view=view,
        done_label=cfg["done_label"],
    )


@app.post("/<page>/playlist/copy")
def simple_list_playlist_copy(page):
    """Copy chosen items, or a whole playlist, into another playlist (or a new one).

    Nothing is removed from the source. Items already in the destination are skipped, and only
    ids that the source playlist really contains can be copied. A copy to another service adds
    nothing here: it shows candidates found by name, for ``/copy/confirm``.
    """
    key = _simple_list_key_from_page(page)
    if key not in {"watch", "listen"}:
        abort(404)
    cfg = _simple_list_config(key)
    form = request.form
    here = url_for("simple_list_playlist", page=cfg["page"])

    def back(source: str = "", playlist: str = ""):
        query = urllib.parse.urlencode({"source": source, "playlist": playlist})
        return redirect(f"{here}?{query}")

    accounts = {a.id: a for a in _playlist_providers(key)}
    src = accounts.get(form.get("source", ""))
    dest_provider_id, _, dest_playlist = form.get("dest", "").partition("|")
    dst = accounts.get(dest_provider_id)
    cross = src is not None and dst is not None and src.field != dst.field
    if (
        src is None
        or dst is None
        or not dst.provider.can(providers.WRITE)
        or (cross and not dst.provider.can(providers.SEARCH))
    ):
        flash("Pick a destination from the list.", "error")
        return back(form.get("source", ""), form.get("playlist", ""))
    source_lists, error = _provider_playlists(src, key, False)
    source = next((p for p in source_lists or [] if p["id"] == form.get("playlist", "")), None)
    if source is None:
        flash(f"That playlist is not on {src.label}: {error or 'not found'}", "error")
        return back(src.id)
    entries, error = _provider_entries(src, key, source["id"], True)
    if error or entries is None:
        flash(f"Could not read {source['title']}: {error}", "error")
        return back(src.id, source["id"])
    if form.get("mode") == "selected":
        wanted = set(form.getlist("item"))
        entries = [e for e in entries if e["match"][1] in wanted]
    if not entries:
        flash("Nothing selected to copy.", "error")
        return back(src.id, source["id"])

    dest_name = ""
    if dest_playlist != "new":
        dest_lists, error = _provider_playlists(dst, key, False)
        target = next((p for p in dest_lists or [] if p["id"] == dest_playlist), None)
        if target is None:
            flash(f"That destination playlist is not on {dst.label}.", "error")
            return back(src.id, source["id"])
        if dst.id == src.id and dest_playlist == source["id"]:
            flash("Pick a different playlist than the one you are copying from.", "error")
            return back(src.id, source["id"])
        dest_name = target["title"]
    plan = {
        "key": key,
        "src": src.id,
        "playlist": source["id"],
        "dst": dst.id,
        "dest": dest_playlist,
        "dest_name": dest_name,
        "new_name": form.get("new_name", "").strip() or f"{source['title']} (copy)",
    }
    if cross:
        return _preview_cross_copy(plan, source, dst, entries)
    return _finish_playlist_copy(cfg, plan, src, dst, entries)


def _finish_playlist_copy(cfg, plan: dict, src, dst, entries: list[dict]):
    """Add ``entries`` (destination ids) to the planned playlist, creating it if asked."""
    key, dest_playlist = plan["key"], plan["dest"]
    here = url_for("simple_list_playlist", page=cfg["page"])

    def back(source: str, playlist: str):
        query = urllib.parse.urlencode({"source": source, "playlist": playlist})
        return redirect(f"{here}?{query}")

    created = False
    if dest_playlist == "new":
        title = plan["new_name"]
        try:
            dest_playlist = dst.provider.create_playlist(dst, key, title)
        except (OSError, RuntimeError) as exc:
            flash(f"Could not create the playlist: {exc}", "error")
            return back(src.id, plan["playlist"])
        created = True
        dest_name = title
    else:
        dest_name = plan["dest_name"]
        existing, error = _provider_entries(dst, key, dest_playlist, True)
        if error or existing is None:
            flash(f"Could not read {dest_name}: {error}", "error")
            return back(src.id, plan["playlist"])
        have = {e["match"] for e in existing}
        entries = [e for e in entries if e["match"] not in have]
    skipped_total = len(entries)
    added, problems = dst.provider.add(dst, key, dest_playlist, entries)
    _PLAYLIST_CACHE.clear()
    _log_event(
        cfg["history_file"],
        "copy-playlist",
        detail=(
            f"{src.id}:{plan['playlist']} -> {dst.id}:{dest_playlist}, added={added}, "
            f"created={created}, failed={len(problems)}"
        ),
    )
    verb = "Created" if created else "Added to"
    message = f"{verb} {dest_name}: {added} item{'' if added == 1 else 's'} copied."
    if not entries and not created:
        message = f"Nothing to copy: {dest_name} already has every selected item."
    if (
        dst.field == "youtube_video_id"
        and skipped_total > providers.YOUTUBE_COPY_LIMIT
        and not problems
    ):
        message += (
            f" YouTube caps this at {providers.YOUTUBE_COPY_LIMIT} per run (daily API quota): "
            "copy again for the rest."
        )
    flash(message, "success" if added or not problems else "error")
    if problems:
        flash(f"Stopped after {added} item(s): {'; '.join(problems)}", "error")
    return back(dst.id, dest_playlist)


CROSS_COPY_LIMIT = 20  # items searched per preview: a YouTube search costs 100 quota units
_CROSS_COPY_SECONDS = 1800.0
# Previews waiting for approval: token -> (made at, plan). Each is used once.
_CROSS_COPIES: dict[str, tuple[float, dict]] = {}


def _preview_cross_copy(plan: dict, source: dict, dst, entries: list[dict]):
    """Search the destination service for each item and show the candidates; adds nothing."""
    rows: list[dict] = []
    failure = ""
    for entry in entries[:CROSS_COPY_LIMIT]:
        query = providers.search_query(entry)
        matches: list[dict] = []
        if query and not failure:
            found, failure = _playlist_cached(
                f"search:{dst.id}:{query}",
                False,
                lambda query=query: dst.provider.search(dst, query),
            )
            matches = [dict(m, close=providers.is_close(query, m)) for m in found or []]
        rows.append({"entry": entry, "matches": matches, "searched": bool(query and not failure)})
    now = time.monotonic()
    for token, (made, _plan) in list(_CROSS_COPIES.items()):
        if now - made > _CROSS_COPY_SECONDS:
            _CROSS_COPIES.pop(token, None)
    token = secrets.token_urlsafe(16)
    offered = [[m["match"][1] for m in row["matches"]] for row in rows]
    _CROSS_COPIES[token] = (now, {**plan, "offered": offered})
    cfg = _simple_list_config(plan["key"])
    return render_template(
        "to-playlist-match.html",
        cfg=cfg,
        source=source,
        dst=dst,
        dest_name=plan["dest_name"] or plan["new_name"],
        is_new=plan["dest"] == "new",
        rows=rows,
        total=len(entries),
        failure=failure,
        preview=token,
        back_url=url_for("simple_list_playlist", page=cfg["page"])
        + "?"
        + urllib.parse.urlencode({"source": plan["src"], "playlist": plan["playlist"]}),
        csrf_token=_csrf_token(),
    )


@app.post("/<page>/playlist/copy/confirm")
def simple_list_playlist_copy_confirm(page):
    """Add only the candidates the user picked from a preview, each one that preview offered."""
    key = _simple_list_key_from_page(page)
    if key not in {"watch", "listen"}:
        abort(404)
    cfg = _simple_list_config(key)
    made, plan = _CROSS_COPIES.pop(request.form.get("preview", ""), (0.0, None))
    here = url_for("simple_list_playlist", page=cfg["page"])
    if plan is None or plan["key"] != key or time.monotonic() - made > _CROSS_COPY_SECONDS:
        flash("That preview has expired or was already used: start the copy again.", "error")
        return redirect(here)
    accounts = {a.id: a for a in _playlist_providers(key)}
    src, dst = accounts.get(plan["src"]), accounts.get(plan["dst"])
    if src is None or dst is None:
        flash("That account is no longer connected.", "error")
        return redirect(here)
    picked: dict[str, None] = {}  # ordered, and one of each
    for number, offered in enumerate(plan["offered"]):
        choice = request.form.get(f"pick_{number}", "")
        if choice in offered:
            picked[choice] = None
    if not picked:
        flash("Nothing selected to copy.", "error")
        query = urllib.parse.urlencode({"source": src.id, "playlist": plan["playlist"]})
        return redirect(f"{here}?{query}")
    entries = [{"match": (dst.field, choice)} for choice in picked]
    return _finish_playlist_copy(cfg, plan, src, dst, entries)


@app.post("/to-listen/sync-spotify")
def listen_sync_spotify():
    cfg = _simple_list_config("listen")
    back = url_for(_simple_list_endpoint("listen"))
    settings = spotify_api.settings_from_env()
    if not settings.ready():
        flash(
            "Spotify sync failed: authorize Spotify and create the playlist first",
            "error",
        )
        return redirect(back)
    data = load_simple_list("listen")
    failures: list[str] = []
    try:
        tracks = spotify_api.playlist_items(settings)
    except (spotify_api.SpotifyError, OSError, RuntimeError) as exc:
        flash(f"Spotify sync failed: {exc}", "error")
        return redirect(back)
    added, linked, conflicts, changed = _merge_spotify_playlist(
        data, cfg, tracks, settings.category
    )
    if changed:
        save_simple_list("listen", data)
    remote = {t["spotify_uri"] for t in tracks}
    pushed = 0
    to_push = [u for u in _active_spotify_uris(data, cfg) if u not in remote]
    if to_push:
        try:
            pushed = spotify_api.add_items(settings, to_push)
        except (spotify_api.SpotifyError, OSError, RuntimeError) as exc:
            failures.append(str(exc))
    _log_event(
        cfg["history_file"],
        "sync-spotify",
        detail=(
            f"added={added}, linked={linked}, conflicts={conflicts}, playlist={len(tracks)}, "
            f"pushed={pushed}, failed={len(failures)}"
        ),
    )
    message = f"Spotify sync added {added}; {linked} linked; {pushed} pushed."
    if conflicts:
        message += f" {conflicts} exact-title conflict(s) were left unchanged."
    flash(message, "success")
    if failures:
        flash(f"Spotify push failed: {'; '.join(failures)}", "error")
    return redirect(back + f"#{_slug(settings.category)}")


@app.post("/spotify/create-playlist")
def spotify_create_playlist():
    """Create (or adopt an existing private) To Listen playlist and remember its id."""

    settings = spotify_api.settings_from_env()
    try:
        playlist_id, created = spotify_api.ensure_playlist(settings)
    except (spotify_api.SpotifyError, OSError, RuntimeError) as exc:
        flash(f"Spotify playlist creation failed: {exc}", "error")
        return redirect(_return_path("/to-listen"))
    flash(
        (
            "Spotify To Listen playlist created."
            if created
            else "Linked your existing private Spotify To Listen playlist."
        ),
        "success",
    )
    return redirect(_return_path("/to-listen"))


@app.post("/to-listen/link-spotify")
def listen_link_spotify():
    cfg = _simple_list_config("listen")
    category = request.form.get("category", "").strip()
    value = request.form.get("item", "").strip()
    back = url_for(_simple_list_endpoint("listen")) + f"#{_slug(category)}"
    try:
        fields = _spotify_link_fields(request.form.get("spotify_url", ""))
    except spotify_api.SpotifyError as exc:
        flash(str(exc), "error")
        return redirect(back)
    data = load_simple_list("listen")
    cat = _find_simple_category(data, category)
    item = _find_simple_item(cat, value, cfg) if cat else None
    if item is None:
        flash(f'"{value}" was not found in {category}.', "error")
        return redirect(url_for(_simple_list_endpoint("listen")))
    if item.get("spotify_uri") != fields["spotify_uri"]:
        item.pop("spotify_artist", None)
    item.update(fields)
    save_simple_list("listen", data)
    _log_event(cfg["history_file"], "link-spotify", item=value, category=category)
    flash(f'Linked "{value}" to Spotify. Sync Spotify to push it.', "success")
    return redirect(back)


@app.post("/<page>/link-provider/<provider_id>")
def simple_list_link_provider(page, provider_id):
    """Attach a link from any registered provider that supports linking (see ``providers.py``)."""
    key = _simple_list_key_from_page(page)
    provider = providers.get(provider_id)
    if key not in {"watch", "listen"} or provider is None:
        abort(404)
    if key not in provider.pages or not provider.can(providers.LINK):
        abort(404)
    cfg = _simple_list_config(key)
    category = request.form.get("category", "").strip()
    value = request.form.get("item", "").strip()
    back = url_for(_simple_list_endpoint(key)) + f"#{_slug(category)}"
    try:
        fields = provider.parse_link(request.form.get("link", ""))
    except RuntimeError as exc:
        flash(str(exc), "error")
        return redirect(back)
    data = load_simple_list(key)
    cat = _find_simple_category(data, category)
    item = _find_simple_item(cat, value, cfg) if cat else None
    if item is None:
        flash(f'"{value}" was not found in {category}.', "error")
        return redirect(url_for(_simple_list_endpoint(key)))
    item.update(fields)
    save_simple_list(key, data)
    _log_event(cfg["history_file"], f"link-{provider.id}", item=value, category=category)
    flash(f'Linked "{value}" to {provider.label}.', "success")
    return redirect(back)


@app.post("/<page>/link-youtube")
def simple_list_link_youtube(page):
    key = _simple_list_key_from_page(page)
    if key not in {"watch", "listen"}:
        abort(404)
    cfg = _simple_list_config(key)
    category = request.form.get("category", "").strip()
    value = request.form.get("item", "").strip()
    try:
        fields = _youtube_link_fields(request.form.get("youtube_url", ""))
    except youtube_api.YouTubeError as exc:
        flash(str(exc), "error")
        return redirect(url_for(_simple_list_endpoint(key)) + f"#{_slug(category)}")
    data = load_simple_list(key)
    cat = _find_simple_category(data, category)
    item = _find_simple_item(cat, value, cfg) if cat else None
    if item is None:
        flash(f'"{value}" was not found in {category}.', "error")
        return redirect(url_for(_simple_list_endpoint(key)))
    if item.get("youtube_video_id") != fields["youtube_video_id"]:
        for field in ("youtube_playlist_item_id", "youtube_channel", "youtube_account"):
            item.pop(field, None)
    item.update(fields)
    save_simple_list(key, data)
    _log_event(cfg["history_file"], "link-youtube", item=value, category=category)
    flash(f'Linked "{value}" to YouTube. Sync YouTube to push it.', "success")
    return redirect(url_for(_simple_list_endpoint(key)) + f"#{_slug(category)}")


@app.post("/<page>/toggle-item")
def simple_list_toggle_item(page):
    key = _simple_list_key_from_page(page)
    cfg = _simple_list_config(key)
    category = request.form.get("category", "").strip()
    value = request.form.get("item", request.form.get("title", "")).strip()
    repo = request.form.get("repo", "").strip()
    data = load_simple_list(key)
    cat = _find_simple_category(data, category)
    new_state = None
    if cat:
        item = _find_simple_item(cat, value, cfg, repo=repo if key == "code" else None)
        if item:
            item[cfg["status"]] = not item.get(cfg["status"], False)
            new_state = item[cfg["status"]]
    save_simple_list(key, data)
    if new_state is not None:
        _log_event(
            cfg["history_file"],
            cfg["done_label"] if new_state else cfg["reset_label"],
            item=value,
            category=category,
        )
    return redirect(url_for(_simple_list_endpoint(key)) + f"#{_slug(category)}")


@app.post("/<page>/update-item")
def simple_list_update_item(page):
    key = _simple_list_key_from_page(page)
    if key != "code":
        abort(404)
    cfg = _simple_list_config(key)
    category = request.form.get("category", "").strip()
    value = request.form.get("item", request.form.get("title", "")).strip()
    repo = request.form.get("repo", "").strip()
    data = load_simple_list(key)
    cat = _find_simple_category(data, category)
    item = _find_simple_item(cat, value, cfg, repo=repo) if cat else None
    if item is None:
        flash(f'"{value}" not found in {category or "that group"}.', "error")
        return redirect(url_for(_simple_list_endpoint(key)))
    _apply_code_triage(
        item,
        priority=request.form.get("priority") if "priority" in request.form else None,
        **{flag: request.form.get(flag) if flag in request.form else None for flag in CODE_FLAGS},
    )
    save_simple_list(key, data)
    _log_event(
        cfg["history_file"],
        "triage",
        item=value,
        category=category,
        detail=_code_triage_detail(item),
    )
    return redirect(url_for(_simple_list_endpoint(key)) + f"#{_slug(category)}")


@app.post("/<page>/delete-item")
def simple_list_delete_item(page):
    key = _simple_list_key_from_page(page)
    cfg = _simple_list_config(key)
    category = request.form.get("category", "").strip()
    value = request.form.get("item", request.form.get("title", "")).strip()
    repo = request.form.get("repo", "").strip()
    data = load_simple_list(key)
    cat = _find_simple_category(data, category)
    if cat:
        cat["items"] = [
            item
            for item in cat["items"]
            if _simple_item_value(item, cfg).lower() != value.lower()
            or (key == "code" and str(item.get("repo") or "").casefold() != repo.casefold())
        ]
    save_simple_list(key, data)
    _log_event(cfg["history_file"], "remove", item=value, category=category)
    return redirect(url_for(_simple_list_endpoint(key)) + f"#{_slug(category)}")


@app.post("/<page>/reset")
def simple_list_reset(page):
    key = _simple_list_key_from_page(page)
    cfg = _simple_list_config(key)
    data = load_simple_list(key)
    for cat in data["categories"]:
        for item in cat["items"]:
            item[cfg["status"]] = False
    save_simple_list(key, data)
    _log_event(cfg["history_file"], "reset")
    flash(f"All items marked as {cfg['reset_label']}.", "success")
    return redirect(url_for(_simple_list_endpoint(key)))


@app.post("/to-invest/sync-holdings")
def sync_invest_holdings():
    cfg = _simple_list_config("invest")
    try:
        payload = _load_invest_holdings_payload()
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        flash(f"Holdings sync failed: {exc}", "error")
        return redirect(url_for("to_invest"))

    data = load_simple_list("invest")
    marked, added, named, skipped, allocations = _merge_invest_holdings(data, payload["holdings"])
    try:
        classes = _load_invest_classifications()
    except (OSError, csv.Error, UnicodeDecodeError) as exc:
        classes = {}
        flash(f"Classification file unreadable: {exc}", "error")
    grouped = _sync_invest_classifications(data, payload["holdings"], classes) if classes else 0
    if classes:
        _rebalance_invest_targets(data, [], classes)
    if marked or added or named or allocations or grouped:
        save_simple_list("invest", data)
    _log_event(
        cfg["history_file"],
        "sync-holdings",
        detail=(
            f"marked={marked}, added={added}, named={named}, skipped={skipped}, "
            f"allocations={allocations}, grouped={grouped}"
        ),
    )

    changes = []
    if marked:
        changes.append(f"{marked} marked as holding")
    if added:
        changes.append(f"{added} new tickers added")
    if named:
        changes.append(f"{named} names filled")
    if allocations:
        changes.append(f"{allocations} allocations refreshed")
    if grouped:
        changes.append(f"{grouped} sector and industry values refreshed")
    if skipped:
        changes.append(f"{skipped} cash or invalid positions skipped")
    flash(f"Synced: {', '.join(changes)}." if changes else "Holdings are already up to date.")
    return redirect(url_for("to_invest"))


def _invest_classes() -> dict[str, dict[str, str]]:
    """The classification table the target rebalance needs; empty when it is unavailable."""
    try:
        return _load_invest_classifications()
    except (OSError, csv.Error, UnicodeDecodeError):
        return {}


INVEST_ORDERS = {"holding", "rank"}


@app.post("/to-invest/move-item")
def move_invest_item():
    """Move one card a step up or down; list order is the target ranking."""

    cfg = _simple_list_config("invest")
    category = request.form.get("category", "").strip()
    value = request.form.get("item", "").strip()
    direction = request.form.get("direction", "")
    data = load_simple_list("invest")
    cat = _find_simple_category(data, category)
    item = _find_simple_item(cat, value, cfg) if cat else None
    if item is None or direction not in {"up", "down"}:
        flash("Could not move that card.", "error")
        return redirect(url_for("to_invest", order="rank"))
    items = cat["items"]
    index = items.index(item)
    swap = index - 1 if direction == "up" else index + 1
    if 0 <= swap < len(items):
        items[index], items[swap] = items[swap], items[index]
        save_simple_list("invest", data)
        _log_event(
            cfg["history_file"],
            f"rank-{direction}",
            item=value,
            category=cat["name"],
            detail=f"rank {index + 1} -> {swap + 1}",
        )
    return redirect(url_for("to_invest", order="rank") + f"#{_slug(cat['name'])}")


@app.post("/to-invest/update-targets")
def update_invest_targets():
    """Validate and save every target from the page as one transaction."""

    cfg = _simple_list_config("invest")
    try:
        payload = json.loads(request.form.get("targets_json", ""))
    except (TypeError, json.JSONDecodeError):
        payload = None
    if isinstance(payload, list):
        raw_categories = []
        raw_items = payload
    elif isinstance(payload, dict):
        raw_categories = payload.get("categories")
        raw_items = payload.get("items")
    else:
        raw_categories = raw_items = None
    if (
        not isinstance(raw_categories, list)
        or not isinstance(raw_items, list)
        or len(raw_categories) > 1000
        or len(raw_items) > 5000
    ):
        flash("Target batch is invalid.", "error")
        return redirect(url_for("to_invest"))

    category_updates: list[tuple[str, str, str]] = []
    seen_categories: set[str] = set()
    updates: list[tuple[str, str, str]] = []
    seen: set[tuple[str, str]] = set()
    try:
        for raw in raw_categories:
            if not isinstance(raw, dict):
                raise ValueError("target batch contains an invalid category")
            category = str(raw.get("category") or "").strip()
            target_mode = str(raw.get("target_mode") or "").strip().lower()
            if not category:
                raise ValueError("target batch contains a category without a name")
            category_key = category.casefold()
            if category_key in seen_categories:
                raise ValueError(f'target batch contains duplicate category "{category}"')
            if target_mode not in {"global", "basket"}:
                raise ValueError(f'target mode for "{category}" must be global or basket')
            seen_categories.add(category_key)
            basket_target = _clean_invest_target(raw.get("basket_target_pct", ""))
            if target_mode == "basket" and not basket_target:
                raise ValueError(f'basket target for "{category}" is required')
            category_updates.append((category, target_mode, basket_target))

        for raw in raw_items:
            if not isinstance(raw, dict):
                raise ValueError("target batch contains an invalid row")
            category = str(raw.get("category") or "").strip()
            ticker = str(raw.get("ticker") or "").strip().upper()
            if not category or not ticker:
                raise ValueError("target batch contains a row without a category or ticker")
            key = (category.casefold(), ticker)
            if key in seen:
                raise ValueError(f'target batch contains duplicate ticker "{ticker}"')
            seen.add(key)
            updates.append((category, ticker, _clean_invest_target(raw.get("target_pct", ""))))
    except ValueError as exc:
        message = str(exc)
        flash(message[:1].upper() + message[1:] + ".", "error")
        return redirect(url_for("to_invest"))

    data = load_simple_list("invest")
    resolved_categories: list[tuple[dict, str, str, str]] = []
    for category, target_mode, basket_target in category_updates:
        cat = _find_simple_category(data, category)
        if cat is None:
            flash(f'Category "{category}" not found. No targets were saved.', "error")
            return redirect(url_for("to_invest"))
        resolved_categories.append((cat, category, target_mode, basket_target))

    resolved: list[tuple[dict, str, str, str]] = []
    for category, ticker, target in updates:
        cat = _find_simple_category(data, category)
        item = _find_simple_item(cat, ticker, cfg) if cat else None
        if item is None:
            flash(f'"{ticker}" not found in {category}. No targets were saved.', "error")
            return redirect(url_for("to_invest"))
        resolved.append((item, category, ticker, target))

    # Targets are one tree now: every card is a global share and they sum to 100%,
    # so category basket modes no longer apply and are ignored.
    before = json.dumps(data, sort_keys=True)
    edits = []
    for item, category, ticker, target in resolved:
        if target != str(item.get("target_pct") or ""):
            edits.append((category, ticker, float(target) if target else None))
    problems = _rebalance_invest_targets(data, edits, _invest_classes())
    if problems:
        flash(
            problems[0][:1].upper() + problems[0][1:] + ". No targets were saved.",
            "error",
        )
        return redirect(url_for("to_invest"))
    changed = sum(
        1
        for cat in data["categories"]
        for item in cat["items"]
        if json.dumps(item, sort_keys=True) not in before
    )

    if changed:
        save_simple_list("invest", data)
    _log_event(
        cfg["history_file"],
        "targets",
        detail=(f"changed={changed}, submitted={len(resolved)}, edited={len(edits)}"),
    )
    if changed:
        flash(f"Saved {changed} target change{'s' if changed != 1 else ''}.", "success")
    else:
        flash("Targets are already up to date.", "success")
    return redirect(url_for("to_invest"))


def _invest_target_rows(data: dict) -> tuple[dict[str, dict], dict]:
    """Each To Invest ticker with its target and current allocation, keyed by ticker.

    ``target`` is the share of the whole portfolio (a basket category's input percentage times
    its basket target); ``current`` is the allocation the holdings sync last stored. Crypto is
    also keyed as ``BTC-USD`` because that is how Tradility names it."""
    summary, categories = _invest_allocation_summary(data)
    rows: dict[str, dict] = {}
    # Stocks and funds first, so a plain symbol that is also a coin's goes to the stock or fund;
    # the coin is always reachable as SYMBOL-USD.
    ordered = sorted(
        (c for c in data["categories"] if not _is_invest_derived(c)),
        key=lambda c: _invest_kind(c["name"]) == "crypto",
    )
    for category in ordered:
        info = categories.get(category["name"], {})
        for item in category["items"]:
            ticker = str(item.get("ticker", "")).upper()
            if not ticker:
                continue
            targets = info.get("item_targets", {}).get(item["ticker"])
            current = None
            with contextlib.suppress(TypeError, ValueError):
                current = float(item["allocation_pct"]) if "allocation_pct" in item else None
            row = {
                "ticker": ticker,
                "category": category["name"],
                "name": item.get("name", ""),
                "holding": bool(item.get("holding")),
                "mode": info.get("mode", "global"),
                "basket_pct": info.get("basket_target"),
                "target_input": targets["input"] if targets else None,
                "target": targets["global"] if targets else None,
                "current": current,
            }
            if row["target"] is not None and current is not None:
                row["gap"] = row["target"] - current  # positive: below target, room to buy
            rows.setdefault(ticker, row)
            if category["name"] == "Crypto":
                rows.setdefault(f"{ticker}-USD", row)
    return rows, summary


@app.get("/api/tradility-targets")
def api_tradility_targets():
    """To Invest targets and current allocations, for the Tradility cards and order preview."""
    data = load_simple_list("invest")
    rows, summary = _invest_target_rows(data)
    total = None
    with contextlib.suppress(Exception):
        payload = _load_invest_holdings_payload()
        total = sum(
            float(h.get("total_ending_value") or 0)
            for h in payload["holdings"]
            if isinstance(h, dict)
        )
    return jsonify(
        {
            "ok": True,
            "targets": rows,
            "categories": [c["name"] for c in data["categories"]],
            "portfolio_value": total,
            "target_total": summary["target"],
        }
    )


def _find_invest_instrument(data: dict, symbol: str, cfg: dict) -> dict | None:
    """The To Invest row for a Tradility symbol, telling a coin from a stock or fund of the same name.

    ``T-USD`` is the coin and only the Crypto category is searched for it. A plain symbol belongs to
    the stock or fund that owns it; only when none does, a coin of that name (Tradility shows a coin
    without a collision as its plain symbol)."""
    crypto = [c for c in data["categories"] if _invest_kind(c["name"]) == "crypto"]
    assets = [
        c
        for c in data["categories"]
        if _invest_kind(c["name"]) == "asset" and not _is_invest_derived(c)
    ]
    if symbol.endswith("-USD"):
        search = [(c, symbol.removesuffix("-USD")) for c in crypto]
    else:
        search = [(c, symbol) for c in assets] + [(c, symbol) for c in crypto]
    for category, wanted in search:
        found = _find_simple_item(category, wanted, cfg)
        if found:
            return found
    return None


@app.post("/api/tradility-targets/<path:ticker>")
def api_tradility_set_target(ticker: str):
    """Set (or clear) a ticker's To Invest target, adding the ticker to a category if needed."""
    cfg = _simple_list_config("invest")
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"ok": False, "error": "send a JSON object"}), 400
    symbol = ticker.strip().upper()
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9.^=-]{0,19}", symbol):
        abort(404)
    base = symbol.removesuffix("-USD")
    try:
        target = _clean_invest_target(payload.get("target_pct", ""))
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    data = load_simple_list("invest")
    found = _find_invest_instrument(data, symbol, cfg)
    placed_in = None
    if found is None:
        name = str(payload.get("category") or "").strip()
        category = _find_simple_category(data, name) if name else None
        if category is None:
            return (
                jsonify({"ok": False, "error": "choose a To Invest category to add it to"}),
                400,
            )
        found = _parse_simple_item(base if name == "Crypto" else symbol, cfg)
        category["items"].append(found)
        placed_in = name
    # The same rebalance as the To Invest page: targets are one tree that sums to 100%, so this
    # ticker's share rolls up to its industry and sector and the others rescale around it.
    owner = next(c for c in data["categories"] if any(i is found for i in c["items"]))
    problems = _rebalance_invest_targets(
        data,
        [(owner["name"], found["ticker"], float(target) if target else None)],
        _invest_classes(),
    )
    if problems:
        return (
            jsonify({"ok": False, "error": problems[0][:1].upper() + problems[0][1:]}),
            400,
        )
    if placed_in:
        _log_event(
            cfg["history_file"],
            "add",
            item=found["ticker"],
            category=placed_in,
            detail="tradility",
        )
    save_simple_list("invest", data)
    _log_event(
        cfg["history_file"],
        "targets",
        detail=f"tradility {found['ticker']}={target or 'cleared'}",
    )
    rows, _summary = _invest_target_rows(data)
    return jsonify({"ok": True, "target": rows.get(symbol) or rows.get(base)})


@app.post("/<page>/restore")
def simple_list_restore(page):
    key = _simple_list_key_from_page(page)
    cfg = _simple_list_config(key)
    slot = request.form.get("slot", "").strip()
    if slot not in ("hot", "cold", "archive"):
        flash("Invalid backup slot.", "error")
        return redirect(url_for(_simple_list_endpoint(key)))
    hot, cold, archive = _backup_slots(cfg["file"])
    slot_file = {"hot": hot, "cold": cold, "archive": archive}[slot]
    if not slot_file.exists():
        flash(f"No {slot} backup found.", "error")
        return redirect(url_for(_simple_list_endpoint(key)))
    _rotate_backup(cfg["file"])
    shutil.copy2(slot_file, cfg["file"])
    _log_event(cfg["history_file"], "restore", detail=f"from {slot}")
    flash(f"Restored {cfg['title']} from {slot} backup.", "success")
    return redirect(url_for(_simple_list_endpoint(key)))


@app.get("/<page>/history")
def simple_list_history(page):
    key = _simple_list_key_from_page(page)
    cfg = _simple_list_config(key)
    return jsonify({"entries": _read_history(cfg["history_file"])})


def _simple_list_endpoint(key: str) -> str:
    return {
        "todo": "to_do",
        "code": "to_code",
        "watch": "to_watch",
        "read": "to_read",
        "listen": "to_listen",
        "eat": "to_eat",
        "invest": "to_invest",
    }[key]


def _todo_payload() -> tuple[dict | None, tuple | None]:
    try:
        payload = request.get_json(force=True) or {}
    except Exception:
        return None, (jsonify({"ok": False, "error": "Invalid JSON"}), 400)
    return payload, None


def _api_simple_key(list_key: str) -> str:
    key = list_key[3:] if list_key.startswith("to-") else list_key
    if key not in SIMPLE_LIST_CONFIGS:
        abort(404)
    return key


@app.post("/api/<list_key>/add-category")
def api_simple_add_category(list_key):
    key = _api_simple_key(list_key)
    cfg = _simple_list_config(key)
    payload, error = _todo_payload()
    if error:
        return error
    name = str(payload.get("category") or payload.get("name") or "").strip()
    if not name:
        return jsonify({"ok": False, "error": "category required"}), 400
    data = load_simple_list(key)
    if _find_simple_category(data, name):
        return (
            jsonify({"ok": False, "error": f'{cfg["name_label"]} "{name}" already exists'}),
            409,
        )
    data["categories"].append({"name": name, "items": []})
    save_simple_list(key, data)
    _log_event(cfg["history_file"], "add-category", category=name)
    return jsonify({"ok": True, "data": data})


@app.post("/api/<list_key>/delete-category")
def api_simple_delete_category(list_key):
    key = _api_simple_key(list_key)
    cfg = _simple_list_config(key)
    payload, error = _todo_payload()
    if error:
        return error
    name = str(payload.get("category") or payload.get("name") or "").strip()
    data = load_simple_list(key)
    before = len(data["categories"])
    data["categories"] = [c for c in data["categories"] if c["name"].lower() != name.lower()]
    if len(data["categories"]) == before:
        return jsonify({"ok": False, "error": "category not found"}), 404
    save_simple_list(key, data)
    _log_event(cfg["history_file"], "delete-category", category=name)
    return jsonify({"ok": True, "data": data})


@app.post("/api/<list_key>/add-item")
def api_simple_add_item(list_key):
    key = _api_simple_key(list_key)
    cfg = _simple_list_config(key)
    payload, error = _todo_payload()
    if error:
        return error
    category = str(payload.get("category") or "").strip()
    raw = str(payload.get("item") or payload.get("title") or payload.get("ticker") or "").strip()
    if not raw:
        return jsonify({"ok": False, "error": "item/title/ticker required"}), 400
    data = load_simple_list(key)
    sorted_to = None
    if (
        key == "code"
        and (not category or not str(payload.get("repo") or "").strip())
        and code_triage.enabled()
    ):
        sorted_to = _auto_sort_code_item(
            raw, category, str(payload.get("repo") or "").strip(), data
        )
        category, payload["repo"] = sorted_to.group, sorted_to.repo
        if _find_simple_category(data, category) is None:
            data["categories"].append({"name": category, "items": []})
    category = category or cfg["default_category"]
    cat = _find_simple_category(data, category)
    if key != "code" and cat is None and bool(payload.get("create_category", True)):
        cat = {"name": category, "items": []}
        data["categories"].append(cat)
        _log_event(cfg["history_file"], "add-category", category=category)
    if cat is None:
        return (
            jsonify({"ok": False, "error": f'{cfg["name_label"]} "{category}" not found'}),
            404,
        )
    item = _parse_simple_item(raw, cfg)
    youtube_url = str(payload.get("youtube_url") or "").strip()
    if youtube_url and key in {"watch", "listen"}:
        try:
            item.update(_youtube_link_fields(youtube_url))
        except youtube_api.YouTubeError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
    repo = str(payload.get("repo") or "").strip()
    if key == "code":
        if not repo:
            return jsonify({"ok": False, "error": "repo required"}), 400
        item["repo"] = repo
        item["added"] = datetime.date.today().isoformat()
        _apply_code_triage(
            item,
            priority=payload.get("priority"),
            **{f: payload.get(f) for f in CODE_FLAGS},
        )
    if cfg["primary"] == "ticker" and payload.get("name"):
        item["name"] = str(payload["name"]).strip()
    for field in ("year", "cuisine", "place"):
        if payload.get(field) and field in cfg.get("extras", []):
            item[field] = str(payload[field]).strip()[:120]
    if cfg["status"] in payload:
        item[cfg["status"]] = bool(payload[cfg["status"]])
    elif "done" in payload:
        item[cfg["status"]] = bool(payload["done"])
    value = _simple_item_value(item, cfg)
    if _find_simple_item(cat, value, cfg, repo=repo if key == "code" else None):
        return (
            jsonify({"ok": False, "error": f'"{value}" already in {repo or category}'}),
            409,
        )
    cat["items"].append(item)
    save_simple_list(key, data)
    _log_event(cfg["history_file"], "add", item=value, category=category, detail=repo)
    return jsonify(
        {
            "ok": True,
            "data": data,
            **({"auto_sorted": sorted_to.describe()} if sorted_to else {}),
        }
    )


@app.post("/api/<list_key>/toggle-item")
def api_simple_toggle_item(list_key):
    key = _api_simple_key(list_key)
    cfg = _simple_list_config(key)
    payload, error = _todo_payload()
    if error:
        return error
    category = str(payload.get("category") or "").strip()
    value = str(payload.get("item") or payload.get("title") or payload.get("ticker") or "").strip()
    repo = str(payload.get("repo") or "").strip()
    if key == "code" and not repo:
        return jsonify({"ok": False, "error": "repo required"}), 400
    data = load_simple_list(key)
    cat = _find_simple_category(data, category)
    item = _find_simple_item(cat, value, cfg, repo=repo if key == "code" else None) if cat else None
    if item is None:
        return jsonify({"ok": False, "error": "item not found"}), 404
    if cfg["status"] in payload:
        item[cfg["status"]] = bool(payload[cfg["status"]])
    elif "done" in payload:
        item[cfg["status"]] = bool(payload["done"])
    else:
        item[cfg["status"]] = not item.get(cfg["status"], False)
    save_simple_list(key, data)
    _log_event(
        cfg["history_file"],
        cfg["done_label"] if item[cfg["status"]] else cfg["reset_label"],
        item=value,
        category=category,
    )
    return jsonify({"ok": True, "data": data})


@app.post("/api/<list_key>/update-item")
def api_simple_update_item(list_key):
    key = _api_simple_key(list_key)
    if key != "code":
        abort(404)
    cfg = _simple_list_config(key)
    payload, error = _todo_payload()
    if error:
        return error
    category = str(payload.get("category") or "").strip()
    value = str(payload.get("item") or payload.get("title") or "").strip()
    repo = str(payload.get("repo") or "").strip()
    if not repo:
        return jsonify({"ok": False, "error": "repo required"}), 400
    if (
        "priority" in payload
        and str(payload["priority"] or "").strip()
        and not (_clean_code_priority(payload["priority"]))
    ):
        return jsonify({"ok": False, "error": "priority must be P1-P4 or empty"}), 400
    data = load_simple_list(key)
    cat = _find_simple_category(data, category)
    item = _find_simple_item(cat, value, cfg, repo=repo) if cat else None
    if item is None:
        return jsonify({"ok": False, "error": "item not found"}), 404
    _apply_code_triage(
        item,
        priority=payload.get("priority"),
        **{f: payload.get(f) for f in CODE_FLAGS},
    )
    save_simple_list(key, data)
    _log_event(
        cfg["history_file"],
        "triage",
        item=value,
        category=category,
        detail=_code_triage_detail(item),
    )
    return jsonify({"ok": True, "data": data})


@app.post("/api/<list_key>/delete-item")
def api_simple_delete_item(list_key):
    key = _api_simple_key(list_key)
    cfg = _simple_list_config(key)
    payload, error = _todo_payload()
    if error:
        return error
    category = str(payload.get("category") or "").strip()
    value = str(payload.get("item") or payload.get("title") or payload.get("ticker") or "").strip()
    repo = str(payload.get("repo") or "").strip()
    if key == "code" and not repo:
        return jsonify({"ok": False, "error": "repo required"}), 400
    data = load_simple_list(key)
    cat = _find_simple_category(data, category)
    if cat is None:
        return jsonify({"ok": False, "error": "category not found"}), 404
    before = len(cat["items"])
    cat["items"] = [
        item
        for item in cat["items"]
        if _simple_item_value(item, cfg).lower() != value.lower()
        or (key == "code" and str(item.get("repo") or "").casefold() != repo.casefold())
    ]
    if len(cat["items"]) == before:
        return jsonify({"ok": False, "error": "item not found"}), 404
    save_simple_list(key, data)
    _log_event(cfg["history_file"], "remove", item=value, category=category)
    return jsonify({"ok": True, "data": data})


def _tradility_artifact_version() -> str | None:
    """Return a cheap, browser-safe version token for the generated artifact."""
    try:
        stat = TRADILITY_ANALYSIS_FILE.stat()
    except OSError:
        return None
    return f"{stat.st_mtime_ns}:{stat.st_size}"


def _tradility_refresh_active() -> bool:
    _active_rc, active_output = _systemctl("is-active", TRADILITY_REFRESH_UNIT, scope="user")
    # A running Type=oneshot unit is "activating", for which systemctl
    # intentionally exits 3 even though the workload is still in progress.
    return active_output.strip() in {"active", "activating"}


def _read_tradility_analysis() -> dict:
    """The analysis file with any bare NaN read as null: NaN is not JSON and Safari rejects it."""
    return json.loads(
        TRADILITY_ANALYSIS_FILE.read_text(encoding="utf-8"),
        parse_constant=lambda _name: None,
    )


_tradility_card_cache: dict = {"key": None, "tickers": frozenset()}


def _tradility_card_url_template() -> str:
    """Where a ticker's Tradility card lives; ``{ticker}`` is replaced (URL-encoded).

    Defaults to this app's own page; set CLOCKWORK_TRADILITY_CARD_URL to point at the standalone
    Tradility service once it is federated."""
    template = os.environ.get("CLOCKWORK_TRADILITY_CARD_URL", "").strip()
    return template if "{ticker}" in template else "/to-tradility?ticker={ticker}"


def _tradility_card_tickers() -> frozenset[str]:
    """Tickers that have a Tradility card with a detail view, for linking from other pages.

    Cached on the analysis file's modification time so a page render does not re-read it.
    """
    try:
        stat = TRADILITY_ANALYSIS_FILE.stat()
    except OSError:
        return frozenset()
    key = (str(TRADILITY_ANALYSIS_FILE), stat.st_mtime_ns, stat.st_size)
    if _tradility_card_cache["key"] != key:
        try:
            data = _read_tradility_analysis()
        except (OSError, ValueError):
            return frozenset()
        _tradility_card_cache.update(
            key=key,
            tickers=frozenset(
                str(t["ticker"]).strip().upper()
                for t in data.get("tickers", [])
                if isinstance(t, dict) and t.get("ticker") and t.get("price_history")
            ),
        )
    return _tradility_card_cache["tickers"]


def _tradility_held_quantities() -> dict[str, float]:
    """Total shares held per ticker from the holdings export (empty when it is unreadable)."""
    try:
        rows = _load_invest_holdings_payload()["holdings"]
    except (OSError, ValueError):
        return {}
    held: dict[str, float] = {}
    rows = [r for r in rows if isinstance(r, dict)]
    plain = {
        str(r.get("ticker", "")).strip().upper() for r in rows if r.get("asset_class") != "Crypto"
    }
    for row in rows:
        try:
            quantity = float(row.get("total_quantity") or 0)
        except (TypeError, ValueError):
            continue
        ticker = str(row.get("ticker", "")).strip().upper()
        if row.get("asset_class") == "Crypto" and ticker in plain:
            ticker = f"{ticker}-USD"  # a coin sharing a stock's symbol is T-USD in the analysis
        if ticker and quantity > 0:
            held[ticker] = held.get(ticker, 0.0) + quantity
    return held


@app.get("/api/tradility-analysis")
def api_tradility_analysis():
    """Return the latest tradility technical analysis JSON.

    Reads tradility/exports/tradility-analysis.json (or CLOCKWORK_TRADILITY_FILE).
    """
    if not TRADILITY_ANALYSIS_FILE.exists():
        return (
            jsonify(
                {
                    "ok": False,
                    "error": "Tradility analysis file not found",
                    "path": str(TRADILITY_ANALYSIS_FILE),
                }
            ),
            404,
        )
    try:
        data = _read_tradility_analysis()
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500
    held = _tradility_held_quantities()
    for ticker in data.get("tickers", []):
        if not isinstance(ticker, dict):
            continue
        ticker.pop("live_bars", None)  # input for live indicators; large and not for the browser
        history = ticker.pop("price_history", [])
        profile = ticker.pop("company_profile", {})
        ticker["detail_available"] = bool(history)
        ticker["profile_available"] = bool(isinstance(profile, dict) and profile.get("available"))
        if isinstance(profile, dict):
            # what the Sectors / Industries tabs and the benchmark indicator group by
            for key in ("sector", "industry", "category"):
                ticker[key] = str(profile.get(key) or "")
        quantity = held.get(str(ticker.get("ticker", "")).strip().upper())
        if quantity:
            ticker["held_quantity"] = quantity  # sizes the portfolio-weighted performance
    generated_at = str(data.get("generated_at", "")).strip()
    age_seconds = None
    if generated_at:
        try:
            generated = datetime.datetime.fromisoformat(generated_at.replace("Z", "+00:00"))
            if generated.tzinfo is None:
                generated = generated.replace(tzinfo=datetime.UTC)
            age_seconds = max(
                0,
                int((datetime.datetime.now(datetime.UTC) - generated).total_seconds()),
            )
        except ValueError:
            pass
    data["freshness"] = {
        "age_seconds": age_seconds,
        "stale": age_seconds is None or age_seconds > TRADILITY_STALE_HOURS * 3600,
        "stale_after_hours": TRADILITY_STALE_HOURS,
    }
    data["refresh"] = {
        "unit": TRADILITY_REFRESH_UNIT,
        "active": _tradility_refresh_active(),
    }
    data["artifact_version"] = _tradility_artifact_version()
    data["csrf_token"] = _csrf_token()
    data["ok"] = True
    return jsonify(data)


@app.get("/api/tradility-analysis/<path:ticker>")
def api_tradility_ticker_detail(ticker: str):
    """Return chart, rating, and profile detail without bloating the list response."""
    if not TRADILITY_ANALYSIS_FILE.exists():
        return jsonify({"ok": False, "error": "Tradility analysis file not found"}), 404
    try:
        data = _read_tradility_analysis()
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500
    normalized = ticker.strip().upper()
    record = next(
        (
            item
            for item in data.get("tickers", [])
            if isinstance(item, dict) and str(item.get("ticker", "")).strip().upper() == normalized
        ),
        None,
    )
    if record is None:
        return jsonify({"ok": False, "error": "Ticker not found"}), 404
    record = {k: v for k, v in record.items() if k != "live_bars"}
    return jsonify(
        {
            "ok": True,
            "generated_at": data.get("generated_at"),
            "history_period": data.get("history_period"),
            "ticker": record,
        }
    )


@app.post("/api/tradility-refresh")
def api_tradility_refresh():
    """Start the installed user-level Tradility refresh without blocking."""
    if not TRADILITY_REFRESH_UNIT:
        return (
            jsonify({"ok": False, "error": "Tradility refresh unit is not configured"}),
            503,
        )
    if _scheduler_backend() != "systemd":
        return (
            jsonify({"ok": False, "error": "Tradility refresh requires systemd"}),
            503,
        )
    rc, _output = _systemctl("start", "--no-block", TRADILITY_REFRESH_UNIT, scope="user")
    if rc != 0:
        return jsonify({"ok": False, "error": "Could not start Tradility refresh"}), 503
    return jsonify({"ok": True, "unit": TRADILITY_REFRESH_UNIT}), 202


@app.get("/api/tradility-refresh/status")
def api_tradility_refresh_status():
    """Return lightweight refresh state without rereading the full analysis JSON."""
    return jsonify(
        {
            "ok": True,
            "artifact_version": _tradility_artifact_version(),
            "refresh": {
                "unit": TRADILITY_REFRESH_UNIT,
                "active": _tradility_refresh_active(),
            },
        }
    )


def _watch_scan_dirs() -> list[Path]:
    # The organizer files titles under movies/<Genre>/ and shows/; new downloads land at the top.
    movies = WATCH_DIR / media_library.MOVIES
    genres = [movies / g for g in media_library.GENRE_FOLDERS if (movies / g).is_dir()]
    library = [WATCH_DIR, movies, *genres, WATCH_DIR / media_library.SHOWS]
    return library + [d for d in _EXTRA_WATCH_DIRS if d not in library]


def _watch_media_inventory(title: str, year: str, category: str) -> dict:
    """Find playable local media for one watch-list title without relying on a stale catalog."""
    wanted = _normalize_media_title(title)
    series = bool(re.search(r"tv|show|series|anime", category, re.I))
    inventory = {
        "has_video": False,
        "episodes": set(),
        "seasons": set(),
        "unknown": False,
        "url": None,
    }
    if not wanted:
        return inventory
    for scan_dir in _watch_scan_dirs():
        if not scan_dir.is_dir():
            continue
        with contextlib.suppress(OSError):
            for entry in scan_dir.iterdir():
                if entry.name.startswith(".") or entry.name in (
                    media_library.MOVIES,
                    media_library.SHOWS,
                ):
                    continue
                if (
                    scan_dir == WATCH_DIR / media_library.MOVIES
                    and entry.name in media_library.GENRE_FOLDERS
                ):
                    continue
                rel = entry.relative_to(WATCH_DIR) if entry.is_relative_to(WATCH_DIR) else None
                parts = rel.parts if rel else ()
                organized_kind = None
                if entry.is_dir() and parts:
                    if parts[0] == media_library.SHOWS and len(parts) == 2:
                        organized_kind = media_library.SHOWS
                    elif parts[0] == media_library.MOVIES and len(parts) in (2, 3):
                        organized_kind = media_library.MOVIES
                parsed = media_library.parse_release_name(entry.name)
                entry_title = entry.name if organized_kind else parsed.title
                if not _same_media_title(_normalize_media_title(entry_title), wanted):
                    continue
                entry_year = parsed.year
                if year and entry_year and str(entry_year) != year:
                    continue
                kind = organized_kind or parsed.kind
                if series and kind != media_library.SHOWS:
                    continue
                if not series and kind == media_library.SHOWS:
                    continue
                videos = media_library._video_files(entry)
                if not videos:
                    continue
                inventory["has_video"] = True
                if organized_kind and inventory["url"] is None:
                    inventory["url"] = url_for("library_pages.title_page", rel=str(rel))
                if series:
                    for video in videos:
                        release = media_library.parse_release_name(video.name)
                        season = release.season
                        if season is None:
                            parent = re.search(r"Season\s*(\d{1,2})", str(video.parent), re.I)
                            season = int(parent.group(1)) if parent else None
                        if season is None:
                            inventory["unknown"] = True
                            continue
                        inventory["seasons"].add(season)
                        if release.episode is None:
                            inventory["unknown"] = True
                        else:
                            inventory["episodes"].update(
                                (season, episode)
                                for episode in range(
                                    release.episode,
                                    (release.episode_end or release.episode) + 1,
                                )
                            )
    return inventory


def _watch_release_conflict(inventory: dict, category: str, release_name: str) -> str | None:
    """Explain when a torrent would duplicate playable media already on disk."""
    if not inventory["has_video"]:
        return None
    if not re.search(r"tv|show|series|anime", category, re.I):
        return "This title is already in the library."
    release = _series_release_details(release_name)
    season = release["season"]
    if season is None or inventory["unknown"]:
        return "This show is already in the library; episode overlap cannot be ruled out."
    if release["release_type"] == "episode":
        episodes = range(release["episode"], (release["episode_end"] or release["episode"]) + 1)
        if any((season, episode) in inventory["episodes"] for episode in episodes):
            return "One or more episodes in this release are already in the library."
    elif release["release_type"] in ("season_pack", "series_pack"):
        seasons = range(season, (release["season_end"] or season) + 1)
        if any(existing in inventory["seasons"] for existing in seasons):
            return "One or more seasons in this release are already in the library."
    return None


def _remember_watch_release(title: str, year: str, category: str, release_name: str) -> None:
    """Keep the selected release's parsed title as a deterministic library alias."""
    alias = media_library.parse_release_name(release_name).title.strip()
    if not alias or _same_media_title(_normalize_media_title(title), _normalize_media_title(alias)):
        return
    data = load_simple_list("watch")
    for cat in data["categories"]:
        if str(cat.get("name") or "").casefold() != category.casefold():
            continue
        for item in cat["items"]:
            if str(item.get("title") or "").casefold() != title.casefold():
                continue
            item_year = str(item.get("year") or "").strip()
            if year and item_year and item_year != year:
                continue
            item["release_title"] = alias
            save_simple_list("watch", data)
            return


@app.get("/api/watch-check")
def watch_check_status():
    """Describe the library check endpoint for tooling (the to-watch "Library API" link).

    Without this, a GET falls through to /api/<list_key> and 404s.
    Response: {"available": bool, "dirs": [{"path": str, "exists": bool}], "usage": str}
    """
    dirs = [{"path": str(d), "exists": d.exists()} for d in _watch_scan_dirs()]
    return jsonify(
        {
            "available": any(d["exists"] for d in dirs),
            "dirs": dirs,
            "usage": 'POST {"titles": [{"title": "...", "year": "..."|null, "category": "Movies"}, ...]}',
        }
    )


@app.post("/api/watch-check")
def watch_check():
    """Fuzzy-match a list of titles against entries in WATCH_DIR.

    Organized title matches include a URL for opening the library title page.
    """
    scan_dirs = _watch_scan_dirs()
    accessible = [d for d in scan_dirs if d.exists()]
    if not accessible:
        return jsonify({"available": False, "matches": {}})

    try:
        payload = request.get_json(force=True) or {}
        items = payload.get("titles", [])
    except Exception:
        return jsonify({"available": False, "matches": {}}), 400

    # Include kind and year so identically named films and shows resolve separately.
    entries: list[dict] = []
    for scan_dir in accessible:
        with contextlib.suppress(OSError):
            for entry in scan_dir.iterdir():
                if scan_dir == WATCH_DIR and entry.name in (
                    media_library.MOVIES,
                    media_library.SHOWS,
                ):
                    continue
                if (
                    scan_dir == WATCH_DIR / media_library.MOVIES
                    and entry.name in media_library.GENRE_FOLDERS
                ):
                    continue
                rel = entry.relative_to(WATCH_DIR) if entry.is_relative_to(WATCH_DIR) else None
                parts = rel.parts if rel else ()
                kind = None
                url = None
                if entry.is_dir() and parts:
                    if parts[0] == media_library.SHOWS and len(parts) == 2:
                        kind = media_library.SHOWS
                    elif parts[0] == media_library.MOVIES and len(parts) in (2, 3):
                        kind = media_library.MOVIES
                    if kind:
                        url = url_for("library_pages.title_page", rel=str(rel))
                elif (
                    entry.is_file()
                    and entry.suffix.lower() in media_library.VIDEO_EXTS
                    and rel is not None
                ):
                    # Completed movies remain at the watch root while Transmission
                    # seeds them. They are playable there even though the organizer
                    # must not move them into movies/<genre>/<title> yet.
                    kind = media_library.parse_release_name(entry.name).kind
                    url = url_for("library_pages.play_page", rel=str(rel))
                year_match = re.search(r"\((\d{4})\)$", entry.name)
                entries.append(
                    {
                        "name": entry.name,
                        "norm": _normalize_media_title(entry.name),
                        "year": int(year_match.group(1)) if year_match else None,
                        "kind": kind,
                        "url": url,
                    }
                )

    matches: dict[str, dict] = {}
    results: list[dict] = []
    for item in items:
        title = str(item.get("title", "")).strip()
        if not title:
            results.append({"found": False, "match": None, "url": None})
            continue
        norms = [_normalize_media_title(title)]
        release_title = str(item.get("release_title") or "").strip()
        if release_title:
            norms.append(_normalize_media_title(release_title))
        year = str(item.get("year") or "").strip()
        category = str(item.get("category") or "").lower()
        wanted_kind = (
            media_library.SHOWS if category in ("tv shows", "anime") else media_library.MOVIES
        )
        candidates = [
            entry
            for entry in entries
            if any(_titles_match(norm, entry["norm"]) for norm in norms)
            and (not year or entry["year"] is None or str(entry["year"]) == year)
        ]
        best = max(
            candidates,
            key=lambda entry: (
                entry["norm"] in norms,
                entry["kind"] == wanted_kind,
                entry["year"] is not None and str(entry["year"]) == year,
                bool(entry["url"]),
            ),
            default=None,
        )
        result = {
            "found": best is not None,
            "match": best["name"] if best else None,
            "url": best["url"] if best else None,
        }
        playable = [
            {"match": entry["name"], "url": entry["url"]}
            for entry in sorted(candidates, key=lambda candidate: candidate["name"].casefold())
            if entry["url"] and entry["kind"] in (None, wanted_kind)
        ]
        if len(playable) > 1:
            result["links"] = playable
        if best is None:
            # Near misses for a human to confirm. Never counted as a match and
            # never used by the duplicate-download check.
            suggestions = [
                {"match": s["name"], "url": s["url"], "score": s["score"]}
                for s in media_library.similar_titles(
                    title,
                    [e for e in entries if e["kind"] in (None, wanted_kind)],
                    year=int(year) if year.isdigit() else None,
                )
            ]
            if suggestions:
                result["suggestions"] = suggestions
        matches[title] = result
        results.append(result)

    return jsonify({"available": True, "matches": matches, "results": results})


@app.post("/api/sort-downloads")
def sort_downloads_api():
    """Move completed downloads from torrent dirs to the library.

    Response: {"moved": [...], "skipped": [...], "errors": [...]}
    Each moved entry: {"name": str, "type": "movie"|"tv"|"anime", "dest": str}
    Each skipped entry: {"name": str, "reason": str}
    Each error entry: {"name": str, "error": str}
    """
    result = _sort_downloads_to_library()
    return jsonify(result)


@app.post("/api/series-build")
def series_build_api():
    """File completed local episodes for one to-watch title into season folders."""
    payload = request.get_json(silent=True) or {}
    title = str(payload.get("title") or "").strip()
    year_raw = payload.get("year")
    if not title or len(title) > 200:
        return jsonify({"ok": False, "error": "A series title is required."}), 400
    if year_raw in (None, ""):
        year = None
    elif str(year_raw).isdigit() and 1900 <= int(year_raw) <= 2100:
        year = int(year_raw)
    else:
        return jsonify({"ok": False, "error": "Invalid series year."}), 400
    try:
        try:
            torrents = _completed_local_torrents()
        except Exception:  # Magneto down: the files on disk can still be filed
            torrents = []
        torrents, disk_errors = _with_disk_downloads(torrents)
        result = _build_series_library(title, year, torrents)
        result["errors"] = disk_errors + result["errors"]
    except (OSError, ValueError, RuntimeError) as exc:
        return jsonify({"ok": False, "error": str(exc)}), 503
    return jsonify({"ok": True, **result})


@app.post("/api/suggest-watch")
def suggest_watch():
    """Use Ollama to suggest titles based on the user's library and watch list.

    Request body:
        {
          "library": ["Title (Year)", ...],          # entries from WATCH_DIR
          "watchlist": [{"title": str, "year": str|null, "category": str}, ...],
          "categories": ["Movies", "TV Shows", ...]  # existing list names
        }
    Response:
        {"ok": bool, "suggestions": [{"title": str, "year": str|null, "category": str}, ...]}
    """
    if not _ollama_available():
        return jsonify({"ok": False, "error": "Ollama not reachable"}), 503

    try:
        payload = request.get_json(force=True) or {}
    except Exception:
        return jsonify({"ok": False, "error": "Invalid JSON"}), 400

    library: list[str] = payload.get("library", [])
    watchlist: list[dict] = payload.get("watchlist", [])
    categories: list[str] = payload.get("categories", ["Movies", "TV Shows", "Anime"])

    # Build a compact known-titles block to tell the model what to skip
    known: list[str] = list(library)
    for item in watchlist:
        year = item.get("year")
        known.append(f"{item['title']} ({year})" if year else item["title"])

    known_block = "\n".join(f"- {t}" for t in known[:120])  # cap to avoid context overflow
    cats_block = ", ".join(categories)

    prompt = f"""You are a film and television recommendation assistant.

The user already has the following titles in their library or watch list — do NOT suggest any of these:
{known_block}

Their watch list categories are: {cats_block}

Suggest exactly 10 titles they are likely to enjoy based on what they already watch.
Rules:
- Do not suggest any title already listed above.
- Pick diverse suggestions across the available categories.
- Assign each suggestion to the most appropriate category from the list above.
- Include the release year where you are confident; use null if unsure.

Respond with ONLY a JSON array, no explanation, no markdown fences. Format:
[{{"title": "Example", "year": "1999", "category": "Movies"}}, ...]"""

    import urllib.request as _ur

    try:
        body = json.dumps({"model": _SUGGEST_MODEL, "prompt": prompt, "stream": False}).encode()
        req = _ur.Request(
            f"{_OLLAMA_BASE}/api/generate",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with _ur.urlopen(req, timeout=120) as resp:
            raw = json.loads(resp.read()).get("response", "")
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500

    suggestions = _extract_json(raw)
    if not isinstance(suggestions, list):
        return (
            jsonify({"ok": False, "error": "Model returned unexpected format", "raw": raw}),
            500,
        )

    # Normalise fields and filter out anything already known
    known_norm = {_normalize_media_title(t) for t in known}
    clean: list[dict] = []
    for s in suggestions:
        if not isinstance(s, dict):
            continue
        title = str(s.get("title") or "").strip()
        if not title:
            continue
        if _normalize_media_title(title) in known_norm:
            continue
        clean.append(
            {
                "title": title,
                "year": str(s["year"]) if s.get("year") else None,
                "category": str(s.get("category") or categories[0]),
            }
        )

    return jsonify({"ok": True, "suggestions": clean})


def _ollama_item_suggest(
    existing_block: str,
    categories_block: str,
    domain: str,
    prompt_hint: str,
) -> list[dict]:
    """Shared Ollama call for item-style suggestions (groceries/shopping/audio).

    Returns a list of {"name": str, "category": str} dicts or raises on failure.
    """
    import urllib.request as _ur

    prompt = f"""You are a helpful {domain} assistant.

The user already has the following items — do NOT suggest any of these:
{existing_block}

Their categories are: {categories_block}

{prompt_hint}
Rules:
- Do not suggest any item already listed above.
- Pick diverse suggestions across the available categories.
- Assign each suggestion to the most appropriate category from the list above.

Respond with ONLY a JSON array, no explanation, no markdown fences. Format:
[{{"name": "Example Item", "category": "Category Name"}}, ...]"""

    body = json.dumps({"model": _SUGGEST_MODEL, "prompt": prompt, "stream": False}).encode()
    req = _ur.Request(
        f"{_OLLAMA_BASE}/api/generate",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with _ur.urlopen(req, timeout=120) as resp:
        raw = json.loads(resp.read()).get("response", "")

    parsed = _extract_json(raw)
    if not isinstance(parsed, list):
        raise ValueError(f"Unexpected model output: {raw[:200]}")
    return parsed


@app.post("/api/suggest-groceries")
def suggest_groceries():
    """Suggest grocery items not already in the list using Ollama."""
    if not _ollama_available():
        return jsonify({"ok": False, "error": "Ollama not reachable"}), 503

    data = load_groceries()
    categories = [c["name"] for c in data["categories"]]
    all_items: list[str] = [i["name"] for c in data["categories"] for i in c["items"]]
    existing_block = "\n".join(f"- {n}" for n in all_items[:120]) or "(none yet)"
    cats_block = ", ".join(categories) or "General"

    try:
        raw_suggestions = _ollama_item_suggest(
            existing_block,
            cats_block,
            domain="grocery shopping",
            prompt_hint="Suggest exactly 12 grocery items the user is likely to want based on typical household needs.",
        )
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500

    known_lower = {n.lower() for n in all_items}
    clean = []
    for s in raw_suggestions:
        if not isinstance(s, dict):
            continue
        name = str(s.get("name") or "").strip()
        if not name or name.lower() in known_lower:
            continue
        clean.append({"name": name, "category": str(s.get("category") or categories[0])})

    return jsonify({"ok": True, "suggestions": clean})


@app.post("/api/suggest-shopping")
def suggest_shopping():
    """Suggest shopping / wish-list items not already in the list using Ollama."""
    if not _ollama_available():
        return jsonify({"ok": False, "error": "Ollama not reachable"}), 503

    data = load_shopping()
    categories = [c["name"] for c in data["categories"]]
    all_items: list[str] = [i["name"] for c in data["categories"] for i in c["items"]]
    existing_block = "\n".join(f"- {n}" for n in all_items[:120]) or "(none yet)"
    cats_block = ", ".join(categories) or "General"

    try:
        raw_suggestions = _ollama_item_suggest(
            existing_block,
            cats_block,
            domain="personal shopping and wish-list curation",
            prompt_hint="Suggest exactly 12 items the user might want to buy or add to their wish list, based on what they are already tracking.",
        )
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500

    known_lower = {n.lower() for n in all_items}
    clean = []
    for s in raw_suggestions:
        if not isinstance(s, dict):
            continue
        name = str(s.get("name") or "").strip()
        if not name or name.lower() in known_lower:
            continue
        clean.append({"name": name, "category": str(s.get("category") or categories[0])})

    return jsonify({"ok": True, "suggestions": clean})


@app.post("/api/suggest-listen")
def suggest_listen():
    """Suggest audio content using Ollama.

    Request body:
        {"items": [{"title": str, "category": str}, ...], "categories": ["Albums", ...]}
    Response:
        {"ok": bool, "suggestions": [{"name": str, "category": str}, ...]}
    """
    if not _ollama_available():
        return jsonify({"ok": False, "error": "Ollama not reachable"}), 503

    try:
        payload = request.get_json(force=True) or {}
    except Exception:
        return jsonify({"ok": False, "error": "Invalid JSON"}), 400

    items: list[dict] = payload.get("items", [])
    categories: list[str] = payload.get("categories", ["Albums", "Podcasts", "Audiobooks", "Radio"])

    all_titles = [str(i.get("title") or "").strip() for i in items if i.get("title")]
    existing_block = "\n".join(f"- {t}" for t in all_titles[:120]) or "(none yet)"
    cats_block = ", ".join(categories) or "Albums"

    try:
        raw_suggestions = _ollama_item_suggest(
            existing_block,
            cats_block,
            domain="audio and music recommendation",
            prompt_hint="Suggest exactly 10 albums, podcasts, audiobooks, or radio shows the user is likely to enjoy, based on what they already listen to.",
        )
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500

    known_lower = {t.lower() for t in all_titles}
    clean = []
    for s in raw_suggestions:
        if not isinstance(s, dict):
            continue
        name = str(s.get("name") or "").strip()
        if not name or name.lower() in known_lower:
            continue
        clean.append({"name": name, "category": str(s.get("category") or categories[0])})

    return jsonify({"ok": True, "suggestions": clean})


@app.post("/api/suggest-invest")
def suggest_invest():
    """Suggest investment tickers using Ollama.

    Request body:
        {
          "holdings":  [{"ticker": str, "name": str|null, "category": str}, ...],
          "watchlist": [{"ticker": str, "name": str|null, "category": str}, ...],
          "categories": ["Stocks", "ETFs", ...]
        }
    Response:
        {"ok": bool, "suggestions": [{"ticker": str, "name": str|null, "category": str}, ...]}
    """
    if not _ollama_available():
        return jsonify({"ok": False, "error": "Ollama not reachable"}), 503

    try:
        payload = request.get_json(force=True) or {}
    except Exception:
        return jsonify({"ok": False, "error": "Invalid JSON"}), 400

    holdings: list[dict] = payload.get("holdings", [])
    watchlist: list[dict] = payload.get("watchlist", [])
    categories: list[str] = payload.get(
        "categories", ["Stocks", "ETFs", "Crypto", "Bonds", "REITs"]
    )

    all_known = holdings + watchlist
    known_tickers = {str(i.get("ticker") or "").upper() for i in all_known}

    def _fmt(item: dict) -> str:
        ticker = str(item.get("ticker") or "").upper()
        name = str(item.get("name") or "").strip()
        return f"{ticker} ({name})" if name else ticker

    holding_block = "\n".join(f"- {_fmt(i)}" for i in holdings) or "(none yet)"
    watching_block = "\n".join(f"- {_fmt(i)}" for i in watchlist) or "(none yet)"
    cats_block = ", ".join(categories)

    import urllib.request as _ur

    prompt = f"""You are a financial markets assistant helping a retail investor discover new securities to research.

Currently holding:
{holding_block}

Currently watching (want to buy):
{watching_block}

Available categories: {cats_block}

Suggest exactly 10 tickers the investor may want to research based on their existing portfolio and watchlist.
Rules:
- Do not suggest any ticker already listed above.
- Choose tickers that complement or diversify the existing holdings/watchlist.
- Assign each suggestion to the most appropriate category from the list above.
- Include the full company or fund name where you know it; use null if unsure.
- Suggestions are for research purposes only — not financial advice.

Respond with ONLY a JSON array, no explanation, no markdown fences. Format:
[{{"ticker": "NVDA", "name": "NVIDIA Corporation", "category": "Stocks"}}, ...]"""

    try:
        body = json.dumps({"model": _SUGGEST_MODEL, "prompt": prompt, "stream": False}).encode()
        req = _ur.Request(
            f"{_OLLAMA_BASE}/api/generate",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with _ur.urlopen(req, timeout=120) as resp:
            raw = json.loads(resp.read()).get("response", "")
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500

    parsed = _extract_json(raw)
    if not isinstance(parsed, list):
        return (
            jsonify({"ok": False, "error": "Model returned unexpected format", "raw": raw}),
            500,
        )

    clean: list[dict] = []
    for s in parsed:
        if not isinstance(s, dict):
            continue
        ticker = str(s.get("ticker") or "").upper().strip()
        if not ticker or ticker in known_tickers:
            continue
        clean.append(
            {
                "ticker": ticker,
                "name": str(s["name"]).strip() if s.get("name") else None,
                "category": str(s.get("category") or categories[0]),
            }
        )

    return jsonify({"ok": True, "suggestions": clean})


@app.get("/api/invest-holdings")
def api_invest_holdings():
    """Return aggregated holdings from the external investment pipeline.

    Reads exports/invest/holdings-aggregate.json (or CLOCKWORK_HOLDINGS_FILE).
    Response: the raw JSON payload written by aggregate_accounts.py, or
    {"ok": False, "error": ...} when the file is missing or unreadable.
    """
    try:
        data = _load_invest_holdings_payload()
    except FileNotFoundError:
        return (
            jsonify(
                {
                    "ok": False,
                    "error": "Holdings file not found",
                    "path": str(HOLDINGS_AGGREGATE_FILE),
                }
            ),
            404,
        )
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500
    data["ok"] = True
    return jsonify(data)


@app.get("/api/groceries")
def api_groceries():
    return jsonify({"ok": True, "data": load_groceries(), "csrf_token": _csrf_token()})


@app.get("/api/shopping")
def api_shopping():
    return jsonify({"ok": True, "data": load_shopping(), "csrf_token": _csrf_token()})


@app.post("/api/groceries/add-category")
def api_groceries_add_category():
    try:
        payload = request.get_json(force=True) or {}
    except Exception:
        return jsonify({"ok": False, "error": "Invalid JSON"}), 400
    name = str(payload.get("category") or payload.get("name") or "").strip()
    if not name:
        return jsonify({"ok": False, "error": "category required"}), 400
    data = load_groceries()
    if _find_category(data, name):
        return jsonify({"ok": False, "error": f'Category "{name}" already exists'}), 409
    data["categories"].append({"name": name, "items": []})
    save_groceries(data)
    _log_event(GROCERIES_HISTORY_FILE, "add-category", category=name)
    return jsonify({"ok": True, "data": data})


@app.post("/api/groceries/delete-category")
def api_groceries_delete_category():
    try:
        payload = request.get_json(force=True) or {}
    except Exception:
        return jsonify({"ok": False, "error": "Invalid JSON"}), 400
    name = str(payload.get("category") or payload.get("name") or "").strip()
    data = load_groceries()
    before = len(data["categories"])
    data["categories"] = [c for c in data["categories"] if c["name"].lower() != name.lower()]
    if len(data["categories"]) == before:
        return jsonify({"ok": False, "error": "category not found"}), 404
    save_groceries(data)
    _log_event(GROCERIES_HISTORY_FILE, "delete-category", category=name)
    return jsonify({"ok": True, "data": data})


@app.post("/api/groceries/add-item")
def api_groceries_add_item():
    """JSON endpoint to add a grocery item (for AJAX suggest panel)."""
    try:
        payload = request.get_json(force=True) or {}
    except Exception:
        return jsonify({"ok": False, "error": "Invalid JSON"}), 400
    category = str(payload.get("category") or "General").strip()
    item_name = str(payload.get("item") or "").strip()
    if not item_name:
        return jsonify({"ok": False, "error": "item required"}), 400
    data = load_groceries()
    cat = _find_category(data, category)
    if cat is None and bool(payload.get("create_category", True)):
        cat = {"name": category, "items": []}
        data["categories"].append(cat)
        _log_event(GROCERIES_HISTORY_FILE, "add-category", category=category)
    if cat is None:
        return jsonify({"ok": False, "error": f'Category "{category}" not found'}), 404
    if any(i["name"].lower() == item_name.lower() for i in cat["items"]):
        return (
            jsonify({"ok": False, "error": f'"{item_name}" already in {category}'}),
            409,
        )
    cat["items"].append({"name": item_name, "stocked": bool(payload.get("stocked", False))})
    save_groceries(data)
    _log_event(GROCERIES_HISTORY_FILE, "add", item=item_name, category=category)
    return jsonify({"ok": True, "data": data})


@app.post("/api/groceries/toggle-item")
def api_groceries_toggle_item():
    try:
        payload = request.get_json(force=True) or {}
    except Exception:
        return jsonify({"ok": False, "error": "Invalid JSON"}), 400
    category = str(payload.get("category") or "").strip()
    item_name = str(payload.get("item") or payload.get("name") or "").strip()
    data = load_groceries()
    cat = _find_category(data, category)
    item = (
        next((i for i in cat["items"] if i["name"].lower() == item_name.lower()), None)
        if cat
        else None
    )
    if item is None:
        return jsonify({"ok": False, "error": "item not found"}), 404
    item["stocked"] = (
        bool(payload["stocked"]) if "stocked" in payload else not item.get("stocked", False)
    )
    save_groceries(data)
    _log_event(
        GROCERIES_HISTORY_FILE,
        "stocked" if item["stocked"] else "unstocked",
        item=item_name,
        category=category,
    )
    return jsonify({"ok": True, "data": data})


@app.post("/api/groceries/toggle-favorite")
def api_groceries_toggle_favorite():
    try:
        payload = request.get_json(force=True) or {}
    except Exception:
        return jsonify({"ok": False, "error": "Invalid JSON"}), 400
    category = str(payload.get("category") or "").strip()
    item_name = str(payload.get("item") or payload.get("name") or "").strip()
    data = load_groceries()
    cat = _find_category(data, category)
    item = (
        next((i for i in cat["items"] if i["name"].lower() == item_name.lower()), None)
        if cat
        else None
    )
    if item is None:
        return jsonify({"ok": False, "error": "item not found"}), 404
    item["favorite"] = (
        bool(payload["favorite"]) if "favorite" in payload else not item.get("favorite", False)
    )
    save_groceries(data)
    _log_event(
        GROCERIES_HISTORY_FILE,
        "favorite" if item["favorite"] else "unfavorite",
        item=item_name,
        category=category,
    )
    return jsonify({"ok": True, "data": data})


@app.post("/api/benchmark/list-mutation")
def benchmark_list_mutation():
    """Safe synthetic canonical-state target for Tachometer; never touches owner lists."""
    payload = request.get_json(silent=True) or {}
    nonce = str(payload.get("nonce") or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{8,128}", nonce):
        return jsonify({"ok": False, "error": "valid nonce required"}), 400
    state = app.config.setdefault("LIST_MUTATION_BENCHMARK_STATE", {})
    state[nonce] = {"name": nonce, "done": True}
    while len(state) > 100:
        state.pop(next(iter(state)))
    return jsonify({"ok": True, "item": state[nonce]}), 202


@app.get("/api/benchmark/list-mutation/<nonce>")
def benchmark_list_mutation_state(nonce: str):
    item = app.config.setdefault("LIST_MUTATION_BENCHMARK_STATE", {}).get(nonce)
    if item is None:
        return jsonify({"ok": False, "error": "nonce not found"}), 404
    return jsonify({"ok": True, "item": item})


@app.post("/api/groceries/delete-item")
def api_groceries_delete_item():
    try:
        payload = request.get_json(force=True) or {}
    except Exception:
        return jsonify({"ok": False, "error": "Invalid JSON"}), 400
    category = str(payload.get("category") or "").strip()
    item_name = str(payload.get("item") or payload.get("name") or "").strip()
    data = load_groceries()
    cat = _find_category(data, category)
    if cat is None:
        return jsonify({"ok": False, "error": "category not found"}), 404
    before = len(cat["items"])
    cat["items"] = [i for i in cat["items"] if i["name"].lower() != item_name.lower()]
    if len(cat["items"]) == before:
        return jsonify({"ok": False, "error": "item not found"}), 404
    save_groceries(data)
    _log_event(GROCERIES_HISTORY_FILE, "remove", item=item_name, category=category)
    return jsonify({"ok": True, "data": data})


@app.post("/api/shopping/add-category")
def api_shopping_add_category():
    try:
        payload = request.get_json(force=True) or {}
    except Exception:
        return jsonify({"ok": False, "error": "Invalid JSON"}), 400
    name = str(payload.get("category") or payload.get("name") or "").strip()
    if not name:
        return jsonify({"ok": False, "error": "category required"}), 400
    data = load_shopping()
    if _find_shopping_category(data, name):
        return jsonify({"ok": False, "error": f'Category "{name}" already exists'}), 409
    data["categories"].append({"name": name, "items": []})
    save_shopping(data)
    _log_event(SHOPPING_HISTORY_FILE, "add-category", category=name)
    return jsonify({"ok": True, "data": data})


@app.post("/api/shopping/delete-category")
def api_shopping_delete_category():
    try:
        payload = request.get_json(force=True) or {}
    except Exception:
        return jsonify({"ok": False, "error": "Invalid JSON"}), 400
    name = str(payload.get("category") or payload.get("name") or "").strip()
    data = load_shopping()
    before = len(data["categories"])
    data["categories"] = [c for c in data["categories"] if c["name"].lower() != name.lower()]
    if len(data["categories"]) == before:
        return jsonify({"ok": False, "error": "category not found"}), 404
    save_shopping(data)
    _log_event(SHOPPING_HISTORY_FILE, "delete-category", category=name)
    return jsonify({"ok": True, "data": data})


@app.post("/api/shopping/add-item")
def api_shopping_add_item():
    """JSON endpoint to add a shopping item (for AJAX suggest panel)."""
    try:
        payload = request.get_json(force=True) or {}
    except Exception:
        return jsonify({"ok": False, "error": "Invalid JSON"}), 400
    category = str(payload.get("category") or "General").strip()
    item_name = str(payload.get("item") or "").strip()
    if not item_name:
        return jsonify({"ok": False, "error": "item required"}), 400
    data = load_shopping()
    cat = _find_shopping_category(data, category)
    if cat is None and bool(payload.get("create_category", True)):
        cat = {"name": category, "items": []}
        data["categories"].append(cat)
        _log_event(SHOPPING_HISTORY_FILE, "add-category", category=category)
    if cat is None:
        return jsonify({"ok": False, "error": f'Category "{category}" not found'}), 404
    if any(i["name"].lower() == item_name.lower() for i in cat["items"]):
        return (
            jsonify({"ok": False, "error": f'"{item_name}" already in {category}'}),
            409,
        )
    cat["items"].append({"name": item_name, "owned": bool(payload.get("owned", False))})
    save_shopping(data)
    _log_event(SHOPPING_HISTORY_FILE, "add", item=item_name, category=category)
    return jsonify({"ok": True, "data": data})


@app.post("/api/shopping/toggle-item")
def api_shopping_toggle_item():
    try:
        payload = request.get_json(force=True) or {}
    except Exception:
        return jsonify({"ok": False, "error": "Invalid JSON"}), 400
    category = str(payload.get("category") or "").strip()
    item_name = str(payload.get("item") or payload.get("name") or "").strip()
    data = load_shopping()
    cat = _find_shopping_category(data, category)
    item = (
        next((i for i in cat["items"] if i["name"].lower() == item_name.lower()), None)
        if cat
        else None
    )
    if item is None:
        return jsonify({"ok": False, "error": "item not found"}), 404
    item["owned"] = bool(payload["owned"]) if "owned" in payload else not item.get("owned", False)
    save_shopping(data)
    _log_event(
        SHOPPING_HISTORY_FILE,
        "owned" if item["owned"] else "wanted",
        item=item_name,
        category=category,
    )
    return jsonify({"ok": True, "data": data})


@app.post("/api/shopping/delete-item")
def api_shopping_delete_item():
    try:
        payload = request.get_json(force=True) or {}
    except Exception:
        return jsonify({"ok": False, "error": "Invalid JSON"}), 400
    category = str(payload.get("category") or "").strip()
    item_name = str(payload.get("item") or payload.get("name") or "").strip()
    data = load_shopping()
    cat = _find_shopping_category(data, category)
    if cat is None:
        return jsonify({"ok": False, "error": "category not found"}), 404
    before = len(cat["items"])
    cat["items"] = [i for i in cat["items"] if i["name"].lower() != item_name.lower()]
    if len(cat["items"]) == before:
        return jsonify({"ok": False, "error": "item not found"}), 404
    save_shopping(data)
    _log_event(SHOPPING_HISTORY_FILE, "remove", item=item_name, category=category)
    return jsonify({"ok": True, "data": data})


@app.get("/api/books/search")
def book_search():
    title = request.args.get("title", "").strip()
    year = request.args.get("year", "").strip()
    if not title:
        return jsonify({"results": []})
    if len(title) > 200 or (year and not re.fullmatch(r"\d{4}", year)):
        return jsonify({"error": "Invalid book title or year."}), 400
    return jsonify({"results": book_catalog.search_books(title, year)})


@app.get("/api/read-sources")
def read_source_search():
    title = request.args.get("title", "").strip()
    category = request.args.get("category", "").strip()
    year = request.args.get("year", "").strip()
    if not title:
        return jsonify({"results": []})
    if len(title) > 200 or len(category) > 100 or (year and not re.fullmatch(r"\d{4}", year)):
        return jsonify({"error": "Invalid reading title, category, or year."}), 400
    results = read_sources.search_read_sources(title, category)
    match = personal_media.match_title("read", title, year)
    for result in results:
        result["in_library"] = match["found"]
        result["library_url"] = match["url"]
    return jsonify({"results": results})


@app.get("/api/torrent-search")
def torrent_search():
    """Search for torrents matching a title.

    Query params: q (required), cat (optional category name)
    Response: {"results": [{name, infohash, magnet, seeders, leechers, size_bytes, quality, source}]}
    """
    q = request.args.get("q", "").strip()
    cat = request.args.get("cat", "").strip().lower()
    title = request.args.get("title", "").strip()
    year = request.args.get("year", "").strip()
    media_kind = request.args.get("media_kind", "").strip()
    if media_kind and media_kind not in ("read", "listen"):
        return jsonify({"error": "Unknown media library."}), 400
    if media_kind and not title:
        return jsonify({"error": "A list title is required for library checking."}), 400
    if media_kind and personal_media.root_for(media_kind) is None:
        return (
            jsonify({"error": "The read or listen library folder is not configured."}),
            503,
        )
    season_raw = request.args.get("season", "").strip()
    episode_raw = request.args.get("episode", "").strip()
    if episode_raw and not season_raw:
        return jsonify({"error": "An episode search also requires a season."}), 400
    if (season_raw and not season_raw.isdigit()) or (episode_raw and not episode_raw.isdigit()):
        return jsonify({"error": "Season and episode must be positive numbers."}), 400
    season = int(season_raw) if season_raw else None
    episode = int(episode_raw) if episode_raw else None
    if season is not None and (season < 1 or (episode is not None and episode < 1)):
        return jsonify({"error": "Season and episode must be positive numbers."}), 400
    if season is not None and not title:
        return jsonify({"error": "A season search requires a title."}), 400
    if not q:
        return jsonify({"results": []})
    if cat == "anime":
        results = _search_nyaa(q)
    else:
        results = _search_torrents_csv_with_title_retry(q, title)
        if cat == "tv shows":
            pirate_query = title if season is not None else q
            results = _merge_torrent_results(
                results,
                release_sources.search_piratebay(
                    pirate_query,
                    limit=100 if season is not None else 20,
                ),
                limit=120 if season is not None else 40,
            )
    if media_kind in ("read", "listen"):
        results = _merge_torrent_results(results, release_sources.search_prowlarr(q, media_kind))
    if season is not None:
        wanted = _normalize_media_title(title)
        selected = []
        for result in results:
            release = _series_release_details(result["name"])
            parsed = media_library.parse_release_name(result["name"])
            if _normalize_media_title(parsed.title) != wanted or release["season"] is None:
                continue
            start, end = release["season"], release["season_end"] or release["season"]
            if not start <= season <= end:
                continue
            if release["release_type"] == "episode":
                if episode is None:
                    continue
                if not (
                    release["episode"] <= episode <= (release["episode_end"] or release["episode"])
                ):
                    continue
            selected.append(result)
        results = selected
    if media_kind and title:
        match = personal_media.match_title(media_kind, title, year)
        for result in results:
            result["library_conflict"] = (
                "This title is already in the library." if match["found"] else None
            )
            result["library_url"] = match["url"]
    elif title:
        inventory = _watch_media_inventory(title, year, cat)
        for result in results:
            result["library_conflict"] = _watch_release_conflict(inventory, cat, result["name"])
            result["library_url"] = inventory["url"]
    return jsonify({"results": results})


@app.post("/api/torrent-add")
def torrent_add():
    """Proxy a magnet link to an explicit approved Magneto instance.

    Request body: {"magnet": "magnet:?....", "host": "air"}
    Omit host for the legacy local Magneto target. A non-local host must be
    present in CLOCKWORK_MAGNETO_HOSTS_FILE and uses mTLS.
    Response: {"ok": bool, "error": str}
    """
    try:
        payload = request.get_json(force=True) or {}
        magnet = str(payload.get("magnet") or "").strip()
        host = str(payload.get("host") or "").strip() or None
        title = str(payload.get("title") or "").strip()
        year = str(payload.get("year") or "").strip()
        category = str(payload.get("category") or "").strip()
        release_name = str(payload.get("name") or "").strip()
        media_kind = str(payload.get("media_kind") or "").strip()
    except Exception:
        return jsonify({"ok": False, "error": "Invalid request body."}), 400
    if not magnet.startswith("magnet:"):
        return jsonify({"ok": False, "error": "Not a valid magnet link."}), 400
    if media_kind:
        if media_kind not in ("read", "listen"):
            return jsonify({"ok": False, "error": "Unknown media library."}), 400
        if not title:
            return jsonify({"ok": False, "error": "A list title is required."}), 400
        if personal_media.root_for(media_kind) is None:
            return (
                jsonify({"ok": False, "error": "The library folder is not configured."}),
                503,
            )
        if title:
            match = personal_media.match_title(media_kind, title, year)
            if match["found"]:
                return (
                    jsonify(
                        {
                            "ok": False,
                            "error": "This title is already in the library.",
                            "library_url": match["url"],
                        }
                    ),
                    409,
                )
    elif title and release_name:
        inventory = _watch_media_inventory(title, year, category)
        conflict = _watch_release_conflict(inventory, category, release_name)
        if conflict:
            return (
                jsonify({"ok": False, "error": conflict, "library_url": inventory["url"]}),
                409,
            )
    ok, err = _proxy_to_magneto(magnet, host)
    if ok:
        if not media_kind and title and release_name and category:
            _remember_watch_release(title, year, category, release_name)
        return jsonify({"ok": True})
    return jsonify({"ok": False, "error": err}), 502


# ---------------------------------------------------------------------------
# Routes — home portal
# ---------------------------------------------------------------------------

_NAV_CATEGORY_GROUPS: tuple[str, ...] = (
    "Monitoring",
    "Pit Box",
    "Infrastructure",
    "AI",
)

_SERVICE_ICONS: dict[str, str] = {
    "clockwork-web": "⏰",
    "tachometer-dashboard": "📊",
    "intake-reports": "📬",
    "snowbridge-filebrowser": "📁",
    "pit-box-webterm": "💻",
    "pit-box-cockpit": "🔧",
    "pit-box-rdp": "🖥️",
    "pit-box-remote-desktop": "🖥️",
    "nordility-web": "🛡️",
    "magneto-web": "🧲",
    "auto-pass-web": "🔑",
    "session-control": "🤖",
}

_REPO_GROUP: dict[str, str] = {
    "./util-repos/clockwork": "Clockwork",
    "./util-repos/tachometer": "Monitoring",
    "./util-repos/crew-chief": "Monitoring",
    "./util-repos/intake": "Monitoring",
    "./util-repos/snowbridge": "Infrastructure",
    "./util-repos/pit-box": "Pit Box",
    "./util-repos/nordility": "Infrastructure",
    "./util-repos/magneto": "Infrastructure",
    "./util-repos/auto-pass": "Infrastructure",
    "./util-repos/session-control": "AI",
}

_GROUP_ORDER = ["Clockwork", "Monitoring", "Pit Box", "Infrastructure", "AI"]


def _request_uses_loopback() -> bool:
    """Whether this portal response is being viewed directly on its host."""
    hostname = (urlsplit("//" + request.host).hostname or "").lower()
    return hostname in {"127.0.0.1", "::1", "localhost"}


def _svc_url(
    svc: dict,
    *,
    air_wireguard_ip: str = "",
    local_air: bool = False,
) -> str:
    """Return the user-facing endpoint, including the reviewed Air edge path."""
    air_role = str(svc.get("macos_edge_role", ""))
    air_port = svc.get("macos_edge_listen_port")
    if air_role and isinstance(air_port, int) and 1 <= air_port <= 65535:
        if local_air:
            # Caddy provides Webterm Home on 7680; ttyd's 7681 is intentionally
            # not linked directly because it bypasses the terminal manager.
            local_port = 7680 if air_role == "webterm" else svc.get("port")
            if isinstance(local_port, int) and 1 <= local_port <= 65535:
                return f"http://127.0.0.1:{local_port}/"
        if air_wireguard_ip:
            return f"https://{air_wireguard_ip}:{air_port}/"

    scheme = str(svc.get("url_scheme", "https"))
    host = str(svc.get("hostname", ""))
    port = svc.get("port") or svc.get("port_default")
    mode = str(svc.get("access_mode", ""))
    if scheme == "rdp":
        return f"rdp://{host}:{port}"
    if mode in ("shared-mtls", "snowbridge-mtls"):
        return f"https://{host}"
    return f"https://{host}:{port}" if port and port not in (80, 443) else f"https://{host}"


def _group_anchor(name: str) -> str:
    return name.lower().replace(" ", "-")


_registry_cache: dict[str, tuple[tuple[int, int], Any]] = {}


def _registry_doc(path: Path) -> Any:
    """The parsed wiring-harness registry, re-read only when the file's mtime or size changes.

    Every page render needs it (nav menus, portal cards) and tomlkit takes ~60 ms for it, which
    was most of the index page's render time.  Callers only read it.
    """
    try:
        info = path.stat()
    except OSError:
        return {}
    signature = (info.st_mtime_ns, info.st_size)
    cached = _registry_cache.get(str(path))
    if cached and cached[0] == signature:
        return cached[1]
    doc = tomlkit.loads(path.read_text())
    _registry_cache[str(path)] = (signature, doc)
    return doc


def _load_nav_categories() -> list[dict]:
    """Return {label, href} for non-empty portal groups shown in the global nav."""
    local = WIRING_HARNESS_DIR / "services.local.toml"
    base = WIRING_HARNESS_DIR / "services.toml"
    path = local if local.exists() else base
    raw: list = list(_registry_doc(path).get("services", [])) if path.exists() else []
    populated = {_REPO_GROUP.get(str(s.get("owner_repo", ""))) for s in raw}
    return [
        {"label": g, "href": f"/home#{_group_anchor(g)}"}
        for g in _NAV_CATEGORY_GROUPS
        if g in populated
    ]


def _default_pins(groups: list[tuple[str, list[dict]]]) -> set[str]:
    """Cards with ``top_bar = true`` in the registry: the pins until you star or unstar one."""
    return {card["name"] for _, cards in groups for card in cards if card.get("top_bar")}


def _starred_names(groups: list[tuple[str, list[dict]]]) -> set[str]:
    """The pinned cards. Stars are saved in the ignored ``config/home-cards.json``, so names of
    private services stay out of this repository."""
    return home_cards.starred_names(_default_pins(groups))


def _site_service_groups(groups: list[tuple[str, list[dict]]]) -> list[dict]:
    """Starred cards as the Pins group first, then the other service links by group.

    Clockwork's own cards are already in the other menus, so they appear here only when starred.
    """
    starred = _starred_names(groups)
    pinned = []
    remaining = []
    for label, cards in groups:
        cards = [card for card in cards if not card.get("placeholder")]
        pinned.extend(card for card in cards if card["name"] in starred)
        unpinned = [card for card in cards if card["name"] not in starred]
        if unpinned and label != "Clockwork":
            remaining.append({"label": label, "services": unpinned})
    if pinned:
        remaining.insert(0, {"label": "Pinned", "services": pinned})
    return remaining


def _card_label_id(card: dict) -> str:
    """What a name/icon override is keyed by: a Clockwork page's path, else the service's name."""
    url = str(card.get("url", ""))
    return url if url.startswith("/") else str(card.get("name", ""))


def _label_catalog() -> list[dict]:
    """Everything whose name or icon you can change, with its defaults, for the Themes page."""
    items = [
        {"id": key, "group": "Top bar", "name": label, "icon": icon}
        for key, (label, icon) in site_chrome.FIXED_ITEMS.items()
    ]
    seen = set()
    for group, rows in (
        ("Lists menu", site_chrome.LISTS_MENU),
        ("Media menu", site_chrome.MEDIA_MENU),
        ("System menu", site_chrome.SYSTEM_MENU),
    ):
        for label, icon, path in rows:
            items.append({"id": path, "group": group, "name": label, "icon": icon})
            seen.add(path)
    for group, cards in _load_portal_groups(apply_labels=False):
        for card in cards:
            ident = _card_label_id(card)
            if ident and ident not in seen:
                seen.add(ident)
                item = {
                    "id": ident,
                    "group": group,
                    "name": str(card.get("display", ident)),
                    "icon": str(card.get("icon", "")),
                }
                if card.get("placeholder"):
                    item["placeholder"] = True
                items.append(item)
    return items


def _load_portal_groups(apply_labels: bool = True) -> list[tuple[str, list[dict]]]:
    local = WIRING_HARNESS_DIR / "services.local.toml"
    base = WIRING_HARNESS_DIR / "services.toml"
    path = local if local.exists() else base
    registry = _registry_doc(path) if path.exists() else {}
    raw: list = list(registry.get("services", []))
    air_wireguard_ip = str(registry.get("wg_ip", ""))
    local_air = _request_uses_loopback()

    # Pre-extract the native RDP URL so it can be merged into the Guacamole card.
    rdp_url = next(
        (
            _svc_url(s, air_wireguard_ip=air_wireguard_ip, local_air=local_air)
            for s in raw
            if str(s.get("name", "")) == "pit-box-rdp"
        ),
        "",
    )

    groups: dict[str, list[dict]] = {g: [] for g in _GROUP_ORDER}
    for svc in raw:
        name = str(svc.get("name", ""))
        if name == "pit-box-rdp":
            continue  # merged into pit-box-remote-desktop card
        group = _REPO_GROUP.get(str(svc.get("owner_repo", "")), "Other")
        card: dict = {
            "name": name,
            "display": str(svc.get("description", name)),
            "url": _svc_url(svc, air_wireguard_ip=air_wireguard_ip, local_air=local_air),
            "hostname": str(svc.get("hostname", "")),
            "access_mode": str(svc.get("access_mode", "")),
            # A registry entry may set its own icon; private services do so
            # because they are not named here.
            "icon": str(svc.get("icon") or _SERVICE_ICONS.get(name, "🔗")),
            "top_bar": bool(svc.get("top_bar", False)),
        }
        if name == "pit-box-remote-desktop":
            card["rdp_url"] = rdp_url
        groups.setdefault(group, []).append(card)

    groups["Clockwork"].append(
        {
            "name": "clockwork-groceries",
            "display": "Groceries",
            "url": "/groceries",
            "hostname": "",
            "access_mode": "shared-mtls",
            "icon": "🛒",
        }
    )
    groups["Clockwork"].append(
        {
            "name": "clockwork-shopping",
            "display": "Shopping",
            "url": "/shopping",
            "hostname": "",
            "access_mode": "shared-mtls",
            "icon": "🛍️",
        }
    )
    groups["Clockwork"].append(
        {
            "name": "clockwork-to-watch",
            "display": "To Watch",
            "url": "/to-watch",
            "hostname": "",
            "access_mode": "shared-mtls",
            "icon": "📺",
        }
    )
    groups["Clockwork"].append(
        {
            "name": "clockwork-library",
            "display": "Library",
            "url": "/library",
            "hostname": "",
            "access_mode": "shared-mtls",
            "icon": "🎬",
        }
    )
    groups["Clockwork"].append(
        {
            "name": "clockwork-to-read",
            "display": "To Read",
            "url": "/to-read",
            "hostname": "",
            "access_mode": "shared-mtls",
            "icon": "📚",
        }
    )
    groups["Clockwork"].append(
        {
            "name": "clockwork-listening",
            "display": "Listening",
            "url": "/listening",
            "hostname": "",
            "access_mode": "shared-mtls",
            "icon": "🎵",
        }
    )
    groups["Clockwork"].append(
        {
            "name": "clockwork-to-listen",
            "display": "To Listen",
            "url": "/to-listen",
            "hostname": "",
            "access_mode": "shared-mtls",
            "icon": "🎧",
        }
    )
    groups["Clockwork"].append(
        {
            "name": "clockwork-to-eat",
            "display": "To Eat",
            "url": "/to-eat",
            "hostname": "",
            "access_mode": "shared-mtls",
            "icon": "🍽️",
        }
    )
    groups["Clockwork"].append(
        {
            "name": "clockwork-to-do",
            "display": "To Do",
            "url": "/to-do",
            "hostname": "",
            "access_mode": "shared-mtls",
            "icon": "✅",
        }
    )
    groups["Clockwork"].append(
        {
            "name": "clockwork-schedule",
            "display": "Schedule",
            "url": "/schedule",
            "hostname": "",
            "access_mode": "shared-mtls",
            "icon": "🗓️",
        }
    )
    groups["Clockwork"].append(
        {
            "name": "clockwork-grandmaster",
            "display": "Grandmaster Clock",
            "url": "/grandmaster",
            "hostname": "",
            "access_mode": "shared-mtls",
            "icon": "🎛️",
        }
    )
    groups["Clockwork"].append(
        {
            "name": "clockwork-ecu",
            "display": "Machine load",
            "url": "/ecu",
            "hostname": "",
            "access_mode": "shared-mtls",
            "icon": "🖥️",
        }
    )
    groups["Clockwork"].append(
        {
            "name": "clockwork-to-code",
            "display": "To Code",
            "url": "/to-code",
            "hostname": "",
            "access_mode": "shared-mtls",
            "icon": "💻",
        }
    )
    groups["Clockwork"].append(
        {
            "name": "clockwork-to-invest",
            "display": "To Invest",
            "url": "/to-invest",
            "hostname": "",
            "access_mode": "shared-mtls",
            "icon": "📈",
        }
    )
    groups["Clockwork"].append(
        {
            "name": "clockwork-to-tradility",
            "display": "Tradility",
            "url": "/to-tradility",
            "hostname": "",
            "access_mode": "shared-mtls",
            "icon": "📊",
        }
    )
    groups["Clockwork"].append(
        {
            "name": "clockwork-finances",
            "display": "Finances",
            "url": "/finances",
            "hostname": "",
            "access_mode": "shared-mtls",
            "icon": "💰",
        }
    )
    groups["Clockwork"].append(
        {
            "name": "clockwork-search",
            "display": "Search",
            "url": "/search",
            "hostname": "",
            "access_mode": "shared-mtls",
            "icon": "🔎",
        }
    )
    groups["Clockwork"].append(
        {
            "name": "clockwork-access",
            "display": "Access",
            "url": "/access",
            "hostname": "",
            "access_mode": "shared-mtls",
            "icon": "🛡️",
        }
    )
    groups["Clockwork"].append(
        {
            "name": "clockwork-themes",
            "display": "Themes",
            "url": "/themes",
            "hostname": "",
            "access_mode": "shared-mtls",
            "icon": "🎨",
        }
    )

    for card in placeholders.load():
        groups.setdefault(card["group"], []).append(
            {
                "name": "placeholder-" + card["id"].strip("/").replace("/", "-"),
                "display": card["name"],
                "url": card["id"],
                "hostname": "",
                "access_mode": "placeholder",
                "icon": card["icon"],
                "placeholder": True,
            }
        )

    for link in home_cards.load()["links"]:
        groups.setdefault(link["group"], []).append(
            {
                "name": "link-" + link["id"],
                "display": link["name"],
                "url": link["url"],
                "hostname": urlsplit(link["url"]).hostname or "",
                "access_mode": "link",
                "icon": link["icon"],
                "link": True,
            }
        )

    mine = themes_admin.labels() if apply_labels else {}
    for cards in groups.values():
        for card in cards:
            override = mine.get(_card_label_id(card), {})
            if "name" in override:
                card["display"] = override["name"]
            if "icon" in override:
                card["icon"] = override["icon"]

    ordered = _GROUP_ORDER + sorted(set(groups) - set(_GROUP_ORDER))
    return [(g, cards) for g in ordered if (cards := groups.get(g))]


def _home_hidden_default() -> set[str]:
    raw = os.environ.get("CLOCKWORK_HOME_HIDE_SERVICES", "tradility-web")
    return {name.strip() for name in raw.split(",") if name.strip()}


def _home_hidden_services() -> set[str]:
    """Cards left off the Home page. The Grandmaster Clock saves the list in
    ``config/home-cards.json``; until it has, CLOCKWORK_HOME_HIDE_SERVICES (comma separated,
    default ``tradility-web``, which Clockwork's own Tradility card replaces) decides.
    Hidden cards stay in the Services menu."""
    return home_cards.hidden_names(_home_hidden_default())


def _home_groups(
    groups: list[tuple[str, list[dict]]], hidden: set[str]
) -> list[tuple[str, list[dict]]]:
    """The Home page's cards: the portal groups without the hidden services (and any group left empty)."""
    kept = [(group, [c for c in cards if c.get("name") not in hidden]) for group, cards in groups]
    return [(group, cards) for group, cards in kept if cards]


@app.get("/home")
def home():
    every = _load_portal_groups()
    groups = _home_groups(every, _home_hidden_services())
    return render_template("home.html", groups=groups, starred=_starred_names(every))


@app.post("/home/star")
def home_star():
    """Form: name, starred ("1" or "0"). Adds a card to the Pins menu, or takes it out."""
    name = request.form.get("name", "")
    groups = _load_portal_groups()
    wanted = request.form.get("starred")
    if wanted not in ("0", "1") or name not in {c["name"] for _, cards in groups for c in cards}:
        abort(400, description="Send a card name and starred=0 or 1.")
    try:
        home_cards.set_starred(name, wanted == "1", default=_default_pins(groups))
    except home_cards.HomeCardError as exc:
        flash(str(exc), "error")
    else:
        _publish_site_chrome_quietly()  # the bar on other sites follows at once
    return redirect("/home", code=303)


def _schedule_clockwork_web_refresh() -> tuple[bool, str]:
    if _scheduler_backend() != "systemd":
        return (
            False,
            "Site refresh is only wired for the systemd user service on this host.",
        )
    service = os.environ.get("CLOCKWORK_WEB_SERVICE", "clockwork-web.service").strip()
    if not re.fullmatch(r"[A-Za-z0-9@_.:-]+\.service", service):
        return False, f"Refusing invalid Clockwork web service name: {service!r}"
    code = (
        "import os, subprocess, sys, time; "
        "time.sleep(1); "
        "runtime = os.environ.get('XDG_RUNTIME_DIR') or f'/run/user/{os.getuid()}'; "
        "env = dict(os.environ); "
        "env.setdefault('XDG_RUNTIME_DIR', runtime); "
        "env.setdefault('DBUS_SESSION_BUS_ADDRESS', f'unix:path={runtime}/bus'); "
        "subprocess.run(['systemctl', '--user', 'daemon-reload'], env=env, check=False); "
        "subprocess.run(['systemctl', '--user', 'restart', sys.argv[1]], env=env, check=False)"
    )
    try:
        subprocess.Popen(
            [sys.executable, "-c", code, service],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
        )
    except OSError as exc:
        return False, f"Could not schedule Clockwork web refresh: {exc}"
    return True, "Refreshing Clockwork web now. Reload this page in a few seconds."


@app.post("/refresh/site")
def refresh_site():
    ok, message = _schedule_clockwork_web_refresh()
    flash(message, "success" if ok else "error")
    return redirect(_return_path())


@app.post("/rebuild/guacamole")
def rebuild_guacamole():
    rc, out = _run("sudo", "-n", "/usr/local/bin/pit-box-rebuild-guacamole", timeout=120)
    if rc == 0:
        flash("Guacamole rebuilt successfully.", "success")
    else:
        flash(f"Rebuild failed (exit {rc}): {out}", "error")
    return redirect(url_for("home"))


# ---------------------------------------------------------------------------
# SSL / entry point
# ---------------------------------------------------------------------------


def _make_ssl_context() -> ssl.SSLContext | None:
    cert = os.environ.get("CLOCKWORK_WEB_CERT", "")
    key = os.environ.get("CLOCKWORK_WEB_KEY", "")
    ca = os.environ.get("CLOCKWORK_WEB_CA", "")
    if not (cert and key):
        return None
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert, key)
    if ca:
        ctx.load_verify_locations(ca)
        ctx.verify_mode = ssl.CERT_REQUIRED
        ctx.check_hostname = False
    return ctx


# ---------------------------------------------------------------------------
# Startup: auto-generate missing cron sections
# ---------------------------------------------------------------------------


def _autogenerate_cron_enabled() -> bool:
    """Require an explicit opt-in before mutating example manifests at import."""

    return os.environ.get("CLOCKWORK_WEB_AUTOGENERATE_CRON", "0").lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


if _autogenerate_cron_enabled():
    _cron_modified = ensure_cron_sections(EXAMPLES_DIR)
    if _cron_modified:
        print(f"clockwork-web  auto-generated cron sections in: {', '.join(_cron_modified)}")


# Playback belongs to the library blueprint; personal-list persistence belongs
# to this app. Inject the synchronization hook at that boundary.
app.config["CLOCKWORK_WATCH_EVENT_HOOK"] = _complete_watched_movie


if __name__ == "__main__":
    host = os.environ.get("CLOCKWORK_WEB_HOST", "127.0.0.1")
    port = int(os.environ.get("CLOCKWORK_WEB_PORT", "5000"))
    ssl_context = _make_ssl_context()
    try:
        validate_remote_bind(host, ssl_context)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    scheme = "https" if ssl_context else "http"
    debug = os.environ.get("CLOCKWORK_WEB_DEBUG", "").lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    print(f"clockwork-web  {scheme}://{host}:{port}")
    if site_chrome.chrome_dirs():
        import threading

        threading.Thread(
            target=_publish_site_chrome_forever, daemon=True, name="site-chrome"
        ).start()
    if ssl_context:
        print("mTLS: clients must present a certificate signed by the configured CA.")
    app.run(
        debug=debug,
        use_reloader=debug,
        host=host,
        port=port,
        ssl_context=ssl_context,
    )

"""Tests for agent-modifiable Clockwork list APIs."""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import sys
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest

_WEB_DIR = Path(__file__).resolve().parent.parent / "web"
sys.path.insert(0, str(_WEB_DIR))
_APP_PATH = _WEB_DIR / "app.py"
_SPEC = spec_from_file_location("clockwork_web_app_lists", _APP_PATH)
assert _SPEC is not None and _SPEC.loader is not None
os.environ["CLOCKWORK_WEB_AUTOGENERATE_CRON"] = "0"
web_app = module_from_spec(_SPEC)
sys.modules["clockwork_web_app_lists"] = web_app
_SPEC.loader.exec_module(web_app)


@pytest.fixture()
def list_files(tmp_path, monkeypatch):
    paths = {
        "TODO_FILE": tmp_path / "todo.json",
        "TODO_HISTORY_FILE": tmp_path / "todo-history.jsonl",
        "WATCH_LIST_FILE": tmp_path / "to-watch.json",
        "WATCH_LIST_HISTORY_FILE": tmp_path / "to-watch-history.jsonl",
        "READ_LIST_FILE": tmp_path / "to-read.json",
        "READ_LIST_HISTORY_FILE": tmp_path / "to-read-history.jsonl",
        "EAT_LIST_FILE": tmp_path / "to-eat.json",
        "EAT_LIST_HISTORY_FILE": tmp_path / "to-eat-history.jsonl",
        "LISTEN_LIST_FILE": tmp_path / "to-listen.json",
        "LISTEN_LIST_HISTORY_FILE": tmp_path / "to-listen-history.jsonl",
        "INVEST_LIST_FILE": tmp_path / "to-invest.json",
        "INVEST_LIST_HISTORY_FILE": tmp_path / "to-invest-history.jsonl",
        "HOLDINGS_AGGREGATE_FILE": tmp_path / "holdings-aggregate.json",
        "INVEST_CLASSIFICATIONS_FILE": tmp_path / "classifications.csv",
        "CODE_LIST_FILE": tmp_path / "to-code.json",
        "CODE_LIST_HISTORY_FILE": tmp_path / "to-code-history.jsonl",
        "TRADILITY_ANALYSIS_FILE": tmp_path / "tradility-analysis.json",
        "GROCERIES_FILE": tmp_path / "groceries.json",
        "GROCERIES_HISTORY_FILE": tmp_path / "groceries-history.jsonl",
        "SHOPPING_FILE": tmp_path / "shopping.json",
        "SHOPPING_HISTORY_FILE": tmp_path / "shopping-history.jsonl",
        "GROCERY_RULES_FILE": tmp_path / "grocery-rules.json",
        "SHOPPING_RULES_FILE": tmp_path / "shopping-rules.json",
    }
    for attr, path in paths.items():
        monkeypatch.setattr(web_app, attr, path)
    paths["PLACEHOLDERS_FILE"] = tmp_path / "placeholders.json"
    monkeypatch.setattr(web_app.placeholders, "FILE", paths["PLACEHOLDERS_FILE"])
    paths["GROCERIES_FILE"].write_text(json.dumps({"categories": []}))
    paths["SHOPPING_FILE"].write_text(json.dumps({"categories": []}))
    return paths


@pytest.fixture()
def client(list_files, monkeypatch):
    monkeypatch.setattr(web_app, "_ollama_available", lambda: False)
    monkeypatch.setenv("CLOCKWORK_PIRATEBAY_SEARCH", "0")
    web_app.app.config["TESTING"] = True
    web_app.app.config["SECRET_KEY"] = "test-secret"
    return web_app.app.test_client()


def _csrf(client, path: str) -> str:
    resp = client.get(path)
    assert resp.status_code == 200
    return resp.get_json()["csrf_token"]


def test_youtube_status_exposes_readiness_without_credential_path(client, tmp_path, monkeypatch):
    settings = web_app.youtube_api.Settings(
        oauth_file=tmp_path / "youtube.json",
        watch_playlist_id="watch-playlist",
    )
    monkeypatch.setattr(web_app.youtube_api, "settings_list_from_env", lambda: [settings])

    payload = client.get("/api/youtube").get_json()

    assert payload["ok"] is True
    assert payload["youtube"]["watch"]["configured"] is False
    assert "oauth_file" not in json.dumps(payload)


def test_list_pages_use_one_playlist_browser_not_direct_playlist_links(
    client, tmp_path, monkeypatch
):
    accounts = [
        web_app.youtube_api.Settings(
            oauth_file=tmp_path / "a.json",
            name="One",
            watch_playlist_id="PLwatch1",
            listen_playlist_id="PLlisten1",
        ),
        web_app.youtube_api.Settings(
            oauth_file=tmp_path / "b.json", name="Two", watch_playlist_id="PLwatch2"
        ),
    ]
    monkeypatch.setattr(web_app.youtube_api, "settings_list_from_env", lambda: accounts)

    watch = client.get("/to-watch").get_data(as_text=True)
    listen = client.get("/to-listen").get_data(as_text=True)

    assert 'href="/to-watch/playlist"' in watch
    assert 'href="/to-listen/playlist"' in listen
    assert "PLwatch1" not in watch
    assert "PLwatch2" not in watch
    assert "PLlisten1" not in listen
    assert "PLwatch1" not in json.dumps(client.get("/api/youtube").get_json())


def test_playlist_links_skip_accounts_without_a_playlist(tmp_path):
    settings = web_app.youtube_api.Settings(oauth_file=tmp_path / "a.json", name="One")

    assert web_app.youtube_api.playlist_links([settings], "watch") == []


def test_youtube_metadata_is_scoped_to_watch_and_listen_lists():
    for key in ("watch", "listen"):
        extras = web_app._simple_list_config(key)["extras"]
        assert "youtube_video_id" in extras
        assert "youtube_url" in extras
    assert web_app._simple_list_config("read")["extras"] == ["year"]


def test_youtube_sync_imports_additively_and_is_idempotent(
    client, list_files, tmp_path, monkeypatch
):
    settings = web_app.youtube_api.Settings(
        oauth_file=tmp_path / "youtube.json",
        watch_playlist_id="watch-playlist",
        watch_category="YouTube",
    )
    videos = [
        {
            "video_id": "video-1",
            "playlist_item_id": "playlist-item-1",
            "title": "A useful talk",
            "channel": "Useful Channel",
            "account": "Personal",
            "url": "https://www.youtube.com/watch?v=video-1",
        }
    ]
    monkeypatch.setattr(web_app.youtube_api, "settings_list_from_env", lambda: [settings])
    monkeypatch.setattr(web_app.youtube_api, "playlist_videos", lambda *_args: videos)
    list_files["WATCH_LIST_FILE"].write_text(
        json.dumps(
            {
                "categories": [
                    {"name": "Movies", "items": [{"title": "Local movie", "watched": True}]}
                ]
            }
        )
    )
    token = _csrf(client, "/api/watch")

    first = client.post("/to-watch/sync-youtube", data={"csrf_token": token})
    second = client.post("/to-watch/sync-youtube", data={"csrf_token": token})

    assert first.status_code == 302
    assert second.status_code == 302
    saved = json.loads(list_files["WATCH_LIST_FILE"].read_text())
    assert saved["categories"][0]["items"] == [{"title": "Local movie", "watched": True}]
    imported = saved["categories"][-1]["items"]
    assert len(imported) == 1
    assert imported[0]["youtube_video_id"] == "video-1"
    assert imported[0]["youtube_channel"] == "Useful Channel"
    assert imported[0]["youtube_account"] == "Personal"
    assert imported[0]["watched"] is False
    history = list_files["WATCH_LIST_HISTORY_FILE"].read_text()
    assert '"action": "sync-youtube"' in history
    assert "added=1" in history
    assert "added=0" in history


def test_youtube_sync_pushes_explicit_active_links_to_each_account(
    client, list_files, tmp_path, monkeypatch
):
    accounts = [
        web_app.youtube_api.Settings(
            oauth_file=tmp_path / "main.json",
            name="Main",
            watch_playlist_id="watch-main",
        ),
        web_app.youtube_api.Settings(
            oauth_file=tmp_path / "other.json",
            name="Other",
            watch_playlist_id="watch-other",
        ),
    ]
    remote = {
        "Main": [
            {
                "video_id": "remote-1",
                "playlist_item_id": "item-remote",
                "title": "Remote video",
                "channel": "Creator",
                "account": "Main",
                "url": "https://www.youtube.com/watch?v=remote-1",
            }
        ],
        "Other": [
            {
                "video_id": "local-1",
                "playlist_item_id": "item-local",
                "title": "Local video",
                "channel": "Creator",
                "account": "Other",
                "url": "https://www.youtube.com/watch?v=local-1",
            }
        ],
    }
    monkeypatch.setattr(web_app.youtube_api, "settings_list_from_env", lambda: accounts)
    monkeypatch.setattr(
        web_app.youtube_api,
        "playlist_videos",
        lambda account, _key: remote[account.name],
    )
    pushed = []
    monkeypatch.setattr(
        web_app.youtube_api,
        "add_video_to_playlist",
        lambda account, key, video_id: (
            pushed.append((account.name, key, video_id)) or f"item-{video_id}"
        ),
    )
    list_files["WATCH_LIST_FILE"].write_text(
        json.dumps(
            {
                "categories": [
                    {
                        "name": "Movies",
                        "items": [
                            {
                                "title": "Local video",
                                "watched": False,
                                "youtube_video_id": "local-1",
                                "youtube_url": "https://www.youtube.com/watch?v=local-1",
                            },
                            {
                                "title": "Completed video",
                                "watched": True,
                                "youtube_video_id": "done-1",
                                "youtube_url": "https://www.youtube.com/watch?v=done-1",
                            },
                        ],
                    }
                ]
            }
        )
    )
    token = _csrf(client, "/api/watch")

    response = client.post(
        "/to-watch/sync-youtube", data={"csrf_token": token}, follow_redirects=True
    )

    assert response.status_code == 200
    assert set(pushed) == {
        ("Main", "watch", "local-1"),
        ("Other", "watch", "remote-1"),
    }
    assert "2 pushed" in response.get_data(as_text=True)
    history = list_files["WATCH_LIST_HISTORY_FILE"].read_text()
    assert "pushed=2" in history


def test_youtube_url_can_be_added_and_linked_without_guessing(client, list_files):
    token = _csrf(client, "/api/watch")
    response = client.post(
        "/to-watch/add-item",
        data={
            "csrf_token": token,
            "category": "Movies",
            "item": "Explicit video",
            "youtube_url": "https://youtu.be/abc_123-XYZ?t=30",
        },
    )
    assert response.status_code == 302
    saved = json.loads(list_files["WATCH_LIST_FILE"].read_text())
    item = saved["categories"][0]["items"][0]
    assert item["youtube_video_id"] == "abc_123-XYZ"
    assert item["youtube_url"] == "https://www.youtube.com/watch?v=abc_123-XYZ"

    response = client.post(
        "/to-watch/link-youtube",
        data={
            "csrf_token": token,
            "category": "Movies",
            "item": "Explicit video",
            "youtube_url": "https://youtube.com/shorts/xyz_789-ABC",
        },
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert "Sync YouTube to push it" in response.get_data(as_text=True)
    assert 'action="/to-watch/link-youtube"' in response.get_data(as_text=True)
    assert 'name="youtube_url"' in response.get_data(as_text=True)
    saved = json.loads(list_files["WATCH_LIST_FILE"].read_text())
    item = saved["categories"][0]["items"][0]
    assert item["youtube_video_id"] == "xyz_789-ABC"
    assert item["youtube_url"] == "https://www.youtube.com/watch?v=xyz_789-ABC"


def test_youtube_url_api_rejects_non_youtube_host(client):
    token = _csrf(client, "/api/listen")
    response = client.post(
        "/api/listen/add-item",
        json={
            "category": "Albums",
            "title": "Wrong host",
            "youtube_url": "https://youtube.example/watch?v=abc_123-XYZ",
        },
        headers={"X-CSRF-Token": token},
    )

    assert response.status_code == 400
    assert "valid youtube.com or youtu.be" in response.get_json()["error"]


def test_youtube_sync_leaves_exact_title_conflicts_unlinked(
    client, list_files, tmp_path, monkeypatch
):
    settings = web_app.youtube_api.Settings(
        oauth_file=tmp_path / "youtube.json",
        listen_playlist_id="listen-playlist",
    )
    monkeypatch.setattr(web_app.youtube_api, "settings_list_from_env", lambda: [settings])
    monkeypatch.setattr(
        web_app.youtube_api,
        "playlist_videos",
        lambda *_args: [
            {
                "video_id": "video-1",
                "playlist_item_id": "item-1",
                "title": "Existing album",
                "channel": "Artist",
                "url": "https://www.youtube.com/watch?v=video-1",
            }
        ],
    )
    list_files["LISTEN_LIST_FILE"].write_text(
        json.dumps(
            {
                "categories": [
                    {"name": "Albums", "items": [{"title": "Existing album", "watched": False}]}
                ]
            }
        )
    )
    token = _csrf(client, "/api/listen")

    response = client.post(
        "/to-listen/sync-youtube", data={"csrf_token": token}, follow_redirects=True
    )

    assert response.status_code == 200
    assert "1 exact-title conflict(s) were left unchanged" in response.get_data(as_text=True)
    saved = json.loads(list_files["LISTEN_LIST_FILE"].read_text())
    assert len(saved["categories"]) == 1
    assert "youtube_video_id" not in saved["categories"][0]["items"][0]


def test_youtube_sync_merges_accounts_and_isolates_one_account_failure(
    client, list_files, tmp_path, monkeypatch
):
    accounts = [
        web_app.youtube_api.Settings(
            oauth_file=tmp_path / "main.json",
            name="Main",
            watch_playlist_id="watch-main",
        ),
        web_app.youtube_api.Settings(
            oauth_file=tmp_path / "broken.json",
            name="Broken",
            watch_playlist_id="watch-broken",
        ),
    ]
    monkeypatch.setattr(web_app.youtube_api, "settings_list_from_env", lambda: accounts)

    def videos(account, _key):
        if account.name == "Broken":
            raise web_app.youtube_api.YouTubeError("grant expired")
        return [
            {
                "video_id": "video-main",
                "playlist_item_id": "item-main",
                "title": "From main",
                "channel": "Creator",
                "account": account.name,
                "url": "https://www.youtube.com/watch?v=video-main",
            }
        ]

    monkeypatch.setattr(web_app.youtube_api, "playlist_videos", videos)
    token = _csrf(client, "/api/watch")

    response = client.post(
        "/to-watch/sync-youtube", data={"csrf_token": token}, follow_redirects=True
    )

    html = response.get_data(as_text=True)
    assert response.status_code == 200
    assert "checked 1 account(s), added 1" in html
    assert "Broken: grant expired" in html
    saved = json.loads(list_files["WATCH_LIST_FILE"].read_text())
    imported = saved["categories"][-1]["items"][0]
    assert imported["youtube_account"] == "Main"


def test_youtube_create_playlists_creates_missing_and_records_ids(client, tmp_path, monkeypatch):
    accounts = [
        web_app.youtube_api.Settings(
            oauth_file=tmp_path / "main.json",
            name="Main",
            watch_playlist_id="existing-watch",
        ),
        web_app.youtube_api.Settings(
            oauth_file=tmp_path / "other.json",
            name="Other",
        ),
    ]
    monkeypatch.setattr(web_app.youtube_api, "settings_list_from_env", lambda: accounts)
    created = []
    recorded = []

    def ensure(account, title):
        created.append((account.name, title))
        return f"{account.name}-{title}", True

    monkeypatch.setattr(web_app.youtube_api, "ensure_private_playlist", ensure)
    monkeypatch.setattr(
        web_app.youtube_api,
        "set_playlist_id",
        lambda name, key, playlist_id: recorded.append((name, key, playlist_id)),
    )
    token = _csrf(client, "/api/watch")

    response = client.post(
        "/youtube/create-playlists",
        data={"csrf_token": token, "next": "/to-watch"},
        follow_redirects=True,
    )

    assert response.status_code == 200
    assert created == [
        ("Main", "To Listen"),
        ("Other", "To Watch"),
        ("Other", "To Listen"),
    ]
    assert [row[:2] for row in recorded] == [
        ("Main", "listen"),
        ("Other", "watch"),
        ("Other", "listen"),
    ]
    assert "created 3, linked 0 existing" in response.get_data(as_text=True)


def test_tradility_api_reports_stale_data_and_refreshes_via_systemd(
    client, list_files, monkeypatch
):
    list_files["TRADILITY_ANALYSIS_FILE"].write_text(
        json.dumps(
            {
                "generated_at": "2026-01-01T00:00:00Z",
                "history_period": "5y",
                "tickers": [],
            }
        )
    )
    calls = []
    service_state = ["inactive"]

    def fake_systemctl(*args, scope="user"):
        calls.append((args, scope))
        if args[0] == "is-active":
            return 3, service_state[0]
        return 0, ""

    monkeypatch.setattr(web_app, "_systemctl", fake_systemctl)
    monkeypatch.setattr(web_app, "_scheduler_backend", lambda: "systemd")

    analysis = client.get("/api/tradility-analysis")

    assert analysis.status_code == 200
    payload = analysis.get_json()
    assert payload["freshness"]["stale"] is True
    assert payload["freshness"]["age_seconds"] > 0
    assert payload["refresh"]["active"] is False
    assert payload["artifact_version"]
    assert payload["csrf_token"]

    waiting = client.get("/api/tradility-refresh/status")
    assert waiting.status_code == 200
    assert waiting.get_json()["artifact_version"] == payload["artifact_version"]
    assert waiting.get_json()["refresh"]["active"] is False

    started = client.post(
        "/api/tradility-refresh",
        headers={"X-CSRF-Token": payload["csrf_token"]},
    )

    assert started.status_code == 202
    assert started.get_json()["ok"] is True
    assert (("start", "--no-block", "tradility-refresh.service"), "user") in calls

    service_state[0] = "activating"
    running = client.get("/api/tradility-refresh/status").get_json()
    assert running["refresh"]["active"] is True


def test_tradility_refresh_status_does_not_parse_the_large_artifact(
    client, list_files, monkeypatch
):
    list_files["TRADILITY_ANALYSIS_FILE"].write_text("{not valid json")
    monkeypatch.setattr(web_app, "_systemctl", lambda *_args, **_kwargs: (3, "inactive"))

    status = client.get("/api/tradility-refresh/status")

    assert status.status_code == 200
    assert status.get_json()["artifact_version"]
    assert client.get("/api/tradility-analysis").status_code == 500


def test_tradility_page_uses_one_update_action_and_follows_completion(client):
    html = client.get("/to-tradility").get_data(as_text=True)

    assert "Update market data" in html
    assert 'id="reload-btn"' not in html
    assert "Run refresh" not in html
    assert "Trend 50/200" in html
    assert "async function runRefresh()" in html
    assert "function watchRefresh" in html
    assert "async function monitorRefresh" in html
    assert "'/api/tradility-refresh/status'" in html
    assert "status.artifact_version !== baselineVersion" in html
    assert "loadData({followActiveRefresh: false})" in html
    assert "REFRESH_TIMEOUT_MS = 15 * 60 * 1000" in html
    assert "Update finished, but no new market-data artifact was written" in html
    assert "Historical close" in html
    assert "Technical market rating" in html
    assert "async function openTickerDetail" in html
    assert "URLSearchParams(window.location.search)" in html
    assert "timeZone: 'UTC'" in html
    assert "detailRecord.returns[detailRange]" in html
    assert "Company overview" in html
    assert "Official mission / vision" in html
    assert "safeExternalUrl" in html
    assert 'rel="noopener noreferrer"' in html


def test_tradility_page_can_federate_to_the_standalone_application(client, monkeypatch):
    monkeypatch.setattr(web_app, "TRADILITY_WEB_URL", "https://tradility.example/")

    response = client.get("/to-tradility")

    assert response.status_code == 302
    assert response.headers["Location"] == "https://tradility.example/"


def test_tradility_list_omits_history_and_ticker_detail_returns_it(client, list_files, monkeypatch):
    list_files["TRADILITY_ANALYSIS_FILE"].write_text(
        json.dumps(
            {
                "generated_at": "2026-10-31T06:28:39Z",
                "history_period": "5y",
                "tickers": [
                    {
                        "ticker": "AAPL",
                        "last_price": 313.62,
                        "technical_rating": "buy",
                        "company_profile": {
                            "available": True,
                            "canonical_name": "Apple Inc.",
                            "description": "Designs consumer technology.",
                            "sector": "Technology",
                            "industry": "Consumer Electronics",
                            "website": "https://www.apple.com",
                            "vision_statement": None,
                            "source": "yfinance/yahoo-finance",
                            "retrieved_at": "2026-11-01T00:00:00Z",
                        },
                        "price_history": [
                            {"date": "2025-10-31", "close": 270.0},
                            {"date": "2026-10-30", "close": 313.62},
                        ],
                    }
                ],
            }
        )
    )
    monkeypatch.setattr(web_app, "_systemctl", lambda *_args, **_kwargs: (3, "inactive"))

    summary = client.get("/api/tradility-analysis").get_json()

    assert summary["tickers"][0]["detail_available"] is True
    assert summary["tickers"][0]["profile_available"] is True
    assert "price_history" not in summary["tickers"][0]
    assert "company_profile" not in summary["tickers"][0]

    detail = client.get("/api/tradility-analysis/aapl")

    assert detail.status_code == 200
    payload = detail.get_json()
    assert payload["history_period"] == "5y"
    assert payload["ticker"]["technical_rating"] == "buy"
    assert payload["ticker"]["company_profile"]["canonical_name"] == "Apple Inc."
    assert len(payload["ticker"]["price_history"]) == 2
    assert client.get("/api/tradility-analysis/MISSING").status_code == 404


@pytest.mark.parametrize(
    ("page", "api_path", "category", "payload", "status_key"),
    [
        ("to-watch", "/api/watch", "Movies", {"title": "Brazil", "year": 1985}, "watched"),
        ("to-read", "/api/read", "Books", {"title": "The Dispossessed"}, "watched"),
        ("to-listen", "/api/listen", "Albums", {"title": "Kind of Blue"}, "watched"),
        ("to-eat", "/api/eat", "Restaurants", {"title": "Pizzeria Bianco"}, "visited"),
        (
            "to-invest",
            "/api/invest",
            "Stocks",
            {"ticker": "AMD", "name": "Advanced Micro Devices"},
            "holding",
        ),
    ],
)
def test_to_list_api_add_toggle_delete_item(client, page, api_path, category, payload, status_key):
    csrf = _csrf(client, api_path)
    add_resp = client.post(
        f"{api_path}/add-item",
        json={"category": category, **payload},
        headers={"X-CSRF-Token": csrf},
    )
    assert add_resp.status_code == 200
    assert add_resp.get_json()["ok"] is True

    value = payload.get("ticker") or payload["title"]
    toggle_resp = client.post(
        f"{api_path}/toggle-item",
        json={"category": category, "item": value, status_key: True},
        headers={"X-CSRF-Token": csrf},
    )
    assert toggle_resp.status_code == 200
    data = toggle_resp.get_json()["data"]
    cat = next(c for c in data["categories"] if c["name"] == category)
    assert cat["items"][0][status_key] is True

    delete_resp = client.post(
        f"{api_path}/delete-item",
        json={"category": category, "item": value},
        headers={"X-CSRF-Token": csrf},
    )
    assert delete_resp.status_code == 200
    assert delete_resp.get_json()["data"]["categories"][0]["items"] == []

    page_resp = client.get(f"/{page}")
    assert page_resp.status_code == 200
    assert "localStorage" not in page_resp.get_data(as_text=True)


def test_to_invest_sync_updates_server_backed_list(client, list_files):
    list_files["INVEST_LIST_FILE"].write_text(
        json.dumps(
            {
                "categories": [
                    {
                        "name": "Stocks",
                        "items": [{"ticker": "AMD", "holding": False, "target_pct": "25"}],
                    },
                    {"name": "ETFs", "items": []},
                    {"name": "Crypto", "items": []},
                ]
            }
        )
    )
    list_files["HOLDINGS_AGGREGATE_FILE"].write_text(
        json.dumps(
            {
                "generated_at": "2026-10-29T00:24:23Z",
                "holdings": [
                    {
                        "ticker": "AMD",
                        "description": "Advanced Micro Devices",
                        "asset_class": "Stocks",
                        "total_ending_value": 30,
                    },
                    {
                        "ticker": "VTI",
                        "description": "Total Stock Market ETF",
                        "asset_class": "ETFs",
                        "total_ending_value": 40,
                    },
                    {
                        "ticker": "VTI",
                        "description": "Duplicate account position",
                        "asset_class": "ETFs",
                        "total_ending_value": 10,
                    },
                    {
                        "ticker": "BTC",
                        "description": "Bitcoin",
                        "asset_class": "Crypto",
                        "total_ending_value": 10,
                    },
                    {
                        "ticker": "CASH",
                        "description": "Cash sweep",
                        "asset_class": "Core Account",
                        "total_ending_value": 10,
                    },
                ],
            }
        )
    )

    page = client.get("/to-invest")
    html = page.get_data(as_text=True)
    assert 'action="/to-invest/sync-holdings"' in html
    assert "↻ Sync Holdings" in html
    assert 'href="/api/invest-holdings"' not in html

    csrf = _csrf(client, "/api/invest")
    response = client.post(
        "/to-invest/sync-holdings",
        data={"csrf_token": csrf},
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert "1 marked as holding" in response.get_data(as_text=True)
    assert "2 new tickers added" in response.get_data(as_text=True)
    assert "3 allocations refreshed" in response.get_data(as_text=True)

    data = client.get("/api/invest").get_json()["data"]
    by_category = {category["name"]: category["items"] for category in data["categories"]}
    amd = next(item for item in by_category["Stocks"] if item["ticker"] == "AMD")
    assert amd == {
        "ticker": "AMD",
        "name": "Advanced Micro Devices",
        "holding": True,
        "allocation_pct": "30",
        "target_pct": "25",
    }
    assert [item["ticker"] for item in by_category["ETFs"]] == ["VTI"]
    assert by_category["ETFs"][0]["allocation_pct"] == "50"
    assert by_category["Crypto"][0]["allocation_pct"] == "10"
    assert [item["ticker"] for item in by_category["Crypto"]] == ["BTC"]
    assert all(item["ticker"] != "CASH" for items in by_category.values() for item in items)

    page = client.get("/to-invest")
    html = page.get_data(as_text=True)
    assert "Listed now <strong>90.00%</strong>" in html
    assert "Targets assigned <strong>25.00%</strong>" in html
    assert "Current percentages use the latest aggregate market value" in html
    assert "30.000%" in html
    assert 'action="/to-invest/update-targets"' in html
    assert "Save all targets" in html
    assert "allocation-target-input" in html
    sticky_header = html.split("</header>", 1)[0]
    assert 'id="allocation-targets-form"' in sticky_header
    assert "Save all targets" in sticky_header


def test_to_invest_targets_are_saved_as_one_validated_batch(client, list_files):
    list_files["INVEST_LIST_FILE"].write_text(
        json.dumps(
            {
                "categories": [
                    {
                        "name": "Stocks",
                        "items": [
                            {"ticker": "AMD", "holding": True, "allocation_pct": "12.5"},
                            {"ticker": "NVDA", "holding": True, "allocation_pct": "8"},
                        ],
                    }
                ]
            }
        )
    )
    csrf = _csrf(client, "/api/invest")

    def post(rows):
        return client.post(
            "/to-invest/update-targets",
            data={"csrf_token": csrf, "targets_json": json.dumps(rows)},
            follow_redirects=True,
        )

    def targets():
        items = client.get("/api/invest").get_json()["data"]["categories"][0]["items"]
        return {i["ticker"]: i.get("target_pct") for i in items}

    html = post(
        [
            {"category": "Stocks", "ticker": "AMD", "target_pct": "15"},
            {"category": "Stocks", "ticker": "NVDA", "target_pct": "10"},
        ]
    ).get_data(as_text=True)
    assert "Saved 2 target changes." in html
    # Tickers are shares of the whole portfolio, so they are rescaled to add to 100%.
    assert targets() == {"AMD": "60", "NVDA": "40"}

    invalid = post(
        [
            {"category": "Stocks", "ticker": "AMD", "target_pct": "20"},
            {"category": "Stocks", "ticker": "NVDA", "target_pct": "101"},
        ]
    )
    assert "Target must be a number from 0 to 100." in invalid.get_data(as_text=True)
    assert targets() == {"AMD": "60", "NVDA": "40"}

    missing = post(
        [
            {"category": "Stocks", "ticker": "AMD", "target_pct": "20"},
            {"category": "Stocks", "ticker": "MISSING", "target_pct": "5"},
        ]
    )
    assert "No targets were saved." in missing.get_data(as_text=True)
    assert targets() == {"AMD": "60", "NVDA": "40"}

    # Raising one ticker shrinks the other so the total stays 100%.
    post(
        [
            {"category": "Stocks", "ticker": "AMD", "target_pct": "70"},
            {"category": "Stocks", "ticker": "NVDA", "target_pct": "40"},
        ]
    )
    assert targets() == {"AMD": "70", "NVDA": "30"}

    cleared = post(
        [
            {"category": "Stocks", "ticker": "AMD", "target_pct": ""},
            {"category": "Stocks", "ticker": "NVDA", "target_pct": "30"},
        ]
    )
    assert "Saved 2 target changes." in cleared.get_data(as_text=True)
    assert targets() == {"AMD": None, "NVDA": "100"}


def test_to_invest_basket_targets_fold_into_one_hundred_percent(client, list_files):
    list_files["INVEST_LIST_FILE"].write_text(
        json.dumps(
            {
                "categories": [
                    {
                        "name": "Stocks",
                        "target_mode": "basket",
                        "basket_target_pct": "25",
                        "items": [
                            {"ticker": "AMD", "holding": True, "target_pct": "60"},
                            {"ticker": "NVDA", "holding": True, "target_pct": "40"},
                        ],
                    },
                    {
                        "name": "Crypto",
                        "items": [{"ticker": "BTC", "holding": True, "target_pct": "25"}],
                    },
                ]
            }
        )
    )
    csrf = _csrf(client, "/api/invest")
    response = client.post(
        "/to-invest/update-targets",
        data={"csrf_token": csrf, "targets_json": json.dumps({"categories": [], "items": []})},
        follow_redirects=True,
    )
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "Basket total" not in html
    assert "Targets assigned <strong>100.00%</strong>" in html
    categories = client.get("/api/invest").get_json()["data"]["categories"]
    assert all("target_mode" not in c and "basket_target_pct" not in c for c in categories)
    by_ticker = {i["ticker"]: float(i["target_pct"]) for c in categories for i in c["items"]}
    # Basket Stocks counted as 25% x (60%, 40%) before: 15, 10, plus 25 crypto.
    assert by_ticker == {"AMD": 30, "NVDA": 20, "BTC": 50}


def test_to_invest_renders_delta_spectrum_and_enter_batch_submit(client, list_files):
    list_files["INVEST_LIST_FILE"].write_text(
        json.dumps(
            {
                "categories": [
                    {
                        "name": "Stocks",
                        "items": [
                            {
                                "ticker": "OVER",
                                "holding": True,
                                "allocation_pct": "10",
                                "target_pct": "5",
                            },
                            {
                                "ticker": "SLIGHT",
                                "holding": True,
                                "allocation_pct": "5.5",
                                "target_pct": "5",
                            },
                            {
                                "ticker": "UNDER",
                                "holding": True,
                                "allocation_pct": "1",
                                "target_pct": "5",
                            },
                            {
                                "ticker": "EVEN",
                                "holding": True,
                                "allocation_pct": "5.004",
                                "target_pct": "5",
                            },
                        ],
                    }
                ]
            }
        )
    )

    html = client.get("/to-invest").get_data(as_text=True)

    assert "allocation-delta over" in html
    assert 'data-delta="5.0000"' in html
    assert "--delta-tone:100.0%" in html
    assert 'data-delta="0.5000"' in html
    assert "--delta-tone:41.5%" in html
    assert "allocation-delta under" in html
    assert 'data-delta="-4.0000"' in html
    assert "--delta-tone:87.0%" in html
    assert "allocation-delta on-target" in html
    assert "Δ on target" in html
    assert "event.key !== 'Enter'" in html
    assert "form.requestSubmit(save)" in html
    assert "clockwork:to-invest:target-scroll" in html
    assert "document.elementFromPoint" in html
    assert "window.scrollBy" in html
    assert 'data-invest-anchor="item:Stocks:OVER"' in html
    assert 'aria-label="Stocks allocation summary"' in html
    assert "Now <strong>21.50%</strong>" in html
    assert "Global target <strong>20.00%</strong>" in html
    assert 'data-delta-scope="category" data-delta="1.5040"' in html
    assert "Δ +1.50% overweight" in html


def test_to_invest_sync_reports_missing_holdings_file_without_mutating_list(client, list_files):
    csrf = _csrf(client, "/api/invest")
    response = client.post(
        "/to-invest/sync-holdings",
        data={"csrf_token": csrf},
        follow_redirects=True,
    )

    assert response.status_code == 200
    assert "Holdings sync failed: Holdings file not found" in response.get_data(as_text=True)
    assert not list_files["INVEST_LIST_FILE"].exists()


def test_to_code_list_renders_grouped_repositories_and_accepts_backlog_items(client, list_files):
    page = client.get("/to-code")
    html = page.get_data(as_text=True)

    assert page.status_code == 200
    assert all(group in html for group in ("archive", "doc", "health", "util", "sec", "dedicated"))
    assert 'href="/to-code"' in html
    assert 'name="repo"' in html
    assert "Repository (blank: auto)" in html
    assert 'name="category" aria-label="Repo group">' in html
    assert "Group: auto" in html
    assert html.count('action="/to-code/add-item"') == 1

    csrf = _csrf(client, "/api/code")
    added = client.post(
        "/api/code/add-item",
        json={
            "category": "dedicated",
            "repo": "sample-app",
            "item": "Add reconciliation report",
        },
        headers={"X-CSRF-Token": csrf},
    )

    assert added.status_code == 200
    item = added.get_json()["data"]["categories"][-1]["items"][0]
    assert item == {
        "title": "Add reconciliation report",
        "done": False,
        "repo": "sample-app",
        "added": dt.date.today().isoformat(),
    }
    assert json.loads(list_files["CODE_LIST_FILE"].read_text()) == added.get_json()["data"]
    grouped_page = client.get("/to-code").get_data(as_text=True)
    assert "Add reconciliation report" in grouped_page
    assert 'data-type="sample-app"' in grouped_page

    form_add = client.post(
        "/to-code/add-item",
        data={
            "csrf_token": csrf,
            "category": "util",
            "repo": "clockwork",
            "item": "Document scheduler setup",
        },
        follow_redirects=True,
    )
    assert form_add.status_code == 200
    assert "Document scheduler setup" in form_add.get_data(as_text=True)
    saved_categories = json.loads(list_files["CODE_LIST_FILE"].read_text())["categories"]
    util_items = next(
        category["items"] for category in saved_categories if category["name"] == "util"
    )
    assert any(item["title"] == "Document scheduler setup" for item in util_items)

    invalid_group = client.post(
        "/api/code/add-item",
        json={"category": "archvie", "repo": "clockwork", "item": "Wrong group"},
        headers={"X-CSRF-Token": csrf},
    )
    assert invalid_group.status_code == 404
    assert "archvie" not in {
        category["name"]
        for category in json.loads(list_files["CODE_LIST_FILE"].read_text())["categories"]
    }


def test_to_code_list_offers_open_only_filter(client, list_files):
    for title in ("Still open", "Finished"):
        client.post(
            "/to-code/add-item",
            data={"category": "util", "repo": "clockwork", "item": title},
            headers={"Origin": "http://localhost"},
        )
    client.post(
        "/to-code/toggle-item",
        data={"category": "util", "repo": "clockwork", "item": "Finished"},
        headers={"Origin": "http://localhost"},
    )
    resp = client.get("/to-code")
    assert b"Open only (1)" in resp.data
    assert resp.data.count(b'data-needed="true"') == 1
    assert resp.data.count(b'data-needed="false"') == 1


def test_to_code_form_suggests_repositories_named_in_the_environment(client, monkeypatch):
    assert "extra-repo" not in client.get("/to-code").get_data(as_text=True)

    monkeypatch.setenv("CLOCKWORK_CODE_EXTRA_REPOS", " extra-repo, ,other-repo ")
    html = client.get("/to-code").get_data(as_text=True)

    assert '<option value="extra-repo">' in html and '<option value="other-repo">' in html


def test_to_code_list_distinguishes_same_item_across_repositories(client):
    csrf = _csrf(client, "/api/code")
    for repo in ("sample-app", "clockwork"):
        response = client.post(
            "/api/code/add-item",
            json={"category": "dedicated", "repo": repo, "item": "Improve docs"},
            headers={"X-CSRF-Token": csrf},
        )
        assert response.status_code == 200

    toggled = client.post(
        "/api/code/toggle-item",
        json={"category": "dedicated", "repo": "clockwork", "item": "Improve docs"},
        headers={"X-CSRF-Token": csrf},
    )

    items = toggled.get_json()["data"]["categories"][-1]["items"]
    assert [item["done"] for item in items] == [False, True]


def test_list_store_is_an_explicit_opt_in_bridge(list_files, monkeypatch):
    calls = []

    class FakeAdapter:
        def export_legacy_json(self):
            return {"categories": [{"name": "Movies", "items": []}]}

        def reconcile_legacy_json(self, data, **kwargs):
            calls.append((data, kwargs))
            return None

    monkeypatch.setenv(
        "CLOCKWORK_LIST_STORE_DB", str(list_files["TODO_FILE"].with_suffix(".sqlite3"))
    )
    monkeypatch.setenv("CLOCKWORK_LIST_STORE_ORIGIN", "air")
    monkeypatch.setattr(web_app, "_simple_list_adapter", lambda key: FakeAdapter())

    assert web_app.load_simple_list("watch") == {"categories": [{"name": "Movies", "items": []}]}
    web_app.save_simple_list(
        "watch", {"categories": [{"name": "Movies", "items": []}]}, operation_id="op"
    )

    assert calls == [
        (
            {"categories": [{"name": "Movies", "items": []}]},
            {"origin_node": "air", "operation_id": "op", "actor": "clockwork-web"},
        )
    ]


def test_list_store_module_is_resolved_from_config_not_hardcoded(list_files, monkeypatch):
    """The adapter package is named only via CLOCKWORK_LIST_STORE_MODULE.

    No private package name is hard-coded in this repository; the store module is
    imported dynamically from configuration. A stub module stands in here.
    """

    import types

    stub = types.ModuleType("stub_list_store_adapter")
    built = {}

    class SQLiteResourceStore:
        def __init__(self, database):
            built["database"] = database

    class PersonalListSpec:
        def __init__(self, key, primary, status, extras):
            built["spec"] = (key, primary, status, extras)

    class ClockworkPersonalListAdapter:
        def __init__(self, store, spec):
            built["store"] = store
            built["spec_obj"] = spec

    stub.SQLiteResourceStore = SQLiteResourceStore
    stub.PersonalListSpec = PersonalListSpec
    stub.ClockworkPersonalListAdapter = ClockworkPersonalListAdapter
    monkeypatch.setitem(sys.modules, "stub_list_store_adapter", stub)

    db = str(list_files["TODO_FILE"].with_suffix(".sqlite3"))
    monkeypatch.setenv("CLOCKWORK_LIST_STORE_DB", db)
    monkeypatch.setenv("CLOCKWORK_LIST_STORE_ORIGIN", "air")

    # Module unset -> explicit error, not a hard-coded fallback.
    monkeypatch.delenv("CLOCKWORK_LIST_STORE_MODULE", raising=False)
    with pytest.raises(RuntimeError, match="CLOCKWORK_LIST_STORE_MODULE is required"):
        web_app._simple_list_adapter("watch")

    # Module configured -> adapter built from the stub, no name in this repo.
    monkeypatch.setenv("CLOCKWORK_LIST_STORE_MODULE", "stub_list_store_adapter")
    adapter = web_app._simple_list_adapter("watch")
    assert isinstance(adapter, ClockworkPersonalListAdapter)
    assert built["database"] == db


@pytest.mark.parametrize(
    ("api_path", "category", "item", "status_key"),
    [
        ("/api/groceries", "Produce", "Spinach", "stocked"),
        ("/api/shopping", "Hardware", "GPU support bracket", "owned"),
    ],
)
def test_existing_list_api_add_toggle_delete_item(client, api_path, category, item, status_key):
    csrf = _csrf(client, api_path)
    add_resp = client.post(
        f"{api_path}/add-item",
        json={"category": category, "item": item},
        headers={"X-CSRF-Token": csrf},
    )
    assert add_resp.status_code == 200
    assert add_resp.get_json()["ok"] is True

    toggle_resp = client.post(
        f"{api_path}/toggle-item",
        json={"category": category, "item": item, status_key: True},
        headers={"X-CSRF-Token": csrf},
    )
    assert toggle_resp.status_code == 200
    data = toggle_resp.get_json()["data"]
    cat = next(c for c in data["categories"] if c["name"] == category)
    assert cat["items"][0][status_key] is True

    delete_resp = client.post(
        f"{api_path}/delete-item",
        json={"category": category, "item": item},
        headers={"X-CSRF-Token": csrf},
    )
    assert delete_resp.status_code == 200
    assert delete_resp.get_json()["ok"] is True


def test_grocery_api_toggles_favorite_and_returns_canonical_list(client):
    csrf = _csrf(client, "/api/groceries")
    added = client.post(
        "/api/groceries/add-item",
        json={"category": "Produce", "item": "Fennel"},
        headers={"X-CSRF-Token": csrf},
    )
    assert added.status_code == 200

    response = client.post(
        "/api/groceries/toggle-favorite",
        json={"category": "Produce", "item": "Fennel"},
        headers={"X-CSRF-Token": csrf},
    )

    assert response.status_code == 200
    category = next(
        item for item in response.get_json()["data"]["categories"] if item["name"] == "Produce"
    )
    assert next(item for item in category["items"] if item["name"] == "Fennel")["favorite"]


def test_list_mutation_benchmark_is_isolated_and_nonce_visible(client):
    headers = {"Origin": "http://localhost"}
    nonce = "clockwork-benchmark-12345678"

    response = client.post("/api/benchmark/list-mutation", json={"nonce": nonce}, headers=headers)

    assert response.status_code == 202
    assert response.get_json()["item"] == {"name": nonce, "done": True}
    visible = client.get(f"/api/benchmark/list-mutation/{nonce}")
    assert visible.status_code == 200
    assert visible.get_json()["item"]["name"] == nonce
    assert (
        client.post(
            "/api/benchmark/list-mutation", json={"nonce": "short"}, headers=headers
        ).status_code
        == 400
    )


def test_simple_list_pages_progressively_enhance_common_mutations(client):
    csrf = _csrf(client, "/api/watch")
    assert (
        client.post(
            "/api/watch/add-item",
            json={"category": "Movies", "title": "Latency Fixture"},
            headers={"X-CSRF-Token": csrf},
        ).status_code
        == 200
    )
    page = client.get("/to-watch").get_data(as_text=True)

    assert 'data-list-api="/api/watch"' in page
    assert 'data-list-mutation="toggle-item"' in page
    assert 'data-list-mutation="delete-item"' in page
    assert "list-mutations.js" in page


def test_watch_check_get_describes_endpoint(client, tmp_path, monkeypatch):
    monkeypatch.setattr(web_app, "WATCH_DIR", tmp_path)
    monkeypatch.setattr(web_app, "_EXTRA_WATCH_DIRS", [tmp_path / "missing"])

    resp = client.get("/api/watch-check")

    assert resp.status_code == 200
    body = resp.get_json()
    assert body["available"] is True
    assert body["dirs"] == [
        {"path": str(tmp_path), "exists": True},
        {"path": str(tmp_path / "movies"), "exists": False},
        {"path": str(tmp_path / "shows"), "exists": False},
        {"path": str(tmp_path / "missing"), "exists": False},
    ]
    assert body["usage"].startswith("POST")


def test_list_header_links_top_level_categories(client, list_files):
    list_files["WATCH_LIST_FILE"].write_text(
        json.dumps(
            {
                "categories": [
                    {"name": "Movies", "items": []},
                    {"name": "TV Shows", "items": []},
                ]
            }
        )
    )

    html = client.get("/to-watch").get_data(as_text=True)
    header = html.split("<header>", 1)[1].split("</header>", 1)[0]

    assert 'class="list-nav"' in header
    assert 'href="#movies"' in header
    assert 'href="#tv-shows"' in header
    assert 'title="Home"' not in header
    assert 'title="Clockwork"' not in header
    assert 'href="/"' not in header
    assert 'aria-label="Home"' in html


def test_to_watch_renders_torrent_and_library_controls(client, list_files):
    list_files["WATCH_LIST_FILE"].write_text(
        json.dumps(
            {
                "categories": [
                    {
                        "name": "Movies",
                        "items": [
                            {"title": "Napoleon Dynamite", "year": 2004, "watched": False},
                            {"title": "Brazil", "year": 1985, "watched": True},
                        ],
                    }
                ]
            }
        )
    )

    html = client.get("/to-watch").get_data(as_text=True)

    assert 'id="lib-check-btn"' in html
    assert 'href="/api/watch-check"' not in html
    assert 'data-query="Napoleon Dynamite 2004"' in html
    assert 'data-query="Brazil 1985"' in html  # watched items can still be searched
    assert html.count('class="search-panel') == 2
    assert "/api/torrent-add" in html
    assert "/api/series-build" in html
    assert "Add selected episodes" in html
    assert 'data-year="2004" data-category="Movies"' in html
    assert "checkLibrary(libBtn, false)" in html
    assert "link.href = available.url" in html
    assert 'data-lookup-kind="movies"' in html
    assert 'data-lookup-query="Napoleon Dynamite 2004"' in html
    assert html.count("list-lookups.js") == 1
    assert html.count("Waiting to look online…") == 1


def test_to_watch_page_renders_suggestions_as_unverified_hints(client, list_files):
    list_files["WATCH_LIST_FILE"].write_text(
        json.dumps({"categories": [{"name": "Movies", "items": [{"title": "Se7en"}]}]})
    )

    html = client.get("/to-watch").get_data(as_text=True)

    assert ".lib-suggest" in html  # styled apart from the real ".lib-link"
    assert "Possible match, please verify" in html
    # Only entries that were not found get a hint, and only the best one.
    assert "match.found ? null : (match.suggestions || [])[0]" in html
    # Found-ness and the dot still come solely from match.found.
    assert "if (match.found) found += 1;" in html
    assert "dot.className = `lib-dot ${match.found ? 'found' : 'missing'}`;" in html
    assert "suggestion.found" not in html and "suggestions.length" not in html


def test_torrent_search_labels_episodes_and_season_packs():
    episode = web_app._series_release_details("Breaking.Bad.S01E02.1080p.mkv")
    pack = web_app._series_release_details("Breaking.Bad.S01.1080p")
    series = web_app._series_release_details("Breaking.Bad.S01-S05.1080p")
    movie = web_app._series_release_details("Hunting.Season.2006.1080p.mkv")

    assert episode == {
        "season": 1,
        "season_end": None,
        "episode": 2,
        "episode_end": None,
        "release_type": "episode",
    }
    assert pack["season"] == 1 and pack["release_type"] == "season_pack"
    assert series["season_end"] == 5 and series["release_type"] == "series_pack"
    assert movie["release_type"] == "other"


def test_build_series_library_links_completed_episodes_without_moving(tmp_path, monkeypatch):
    downloads = tmp_path / "downloads"
    library = tmp_path / "watch"
    pack = downloads / "Breaking.Bad.S01.1080p"
    pack.mkdir(parents=True)
    first = pack / "Breaking.Bad.S01E01.mkv"
    second = pack / "Breaking.Bad.S01E02.mkv"
    subtitle = pack / "Breaking.Bad.S01E02.srt"
    for path in (first, second, subtitle):
        path.write_bytes(b"video")
    unfinished = downloads / "Breaking.Bad.S01E03.mkv"
    unfinished.write_bytes(b"partial")
    duplicate = downloads / "Breaking.Bad.S01E02.720p.mkv"
    duplicate.write_bytes(b"duplicate")
    filed = tmp_path / "magneto-library"
    filed.mkdir()
    moved_episode = filed / "Breaking.Bad.S02E01.mkv"
    moved_episode.write_bytes(b"moved")
    other = downloads / "Other.Show.S01E01.mkv"
    other.write_bytes(b"other")
    monkeypatch.setattr(web_app, "WATCH_DIR", library)
    monkeypatch.setattr(web_app, "_EXTRA_WATCH_DIRS", [downloads])
    torrents = [
        {"name": pack.name, "downloadDir": str(downloads), "percentDone": 1},
        {"name": unfinished.name, "downloadDir": str(downloads), "percentDone": 0.5},
        {"name": duplicate.name, "downloadDir": str(downloads), "percentDone": 1},
        {"name": moved_episode.name, "downloadDir": str(filed), "percentDone": 1},
        {"name": other.name, "downloadDir": str(downloads), "percentDone": 1},
    ]

    first_run = web_app._build_series_library("Breaking Bad", 2008, torrents)
    second_run = web_app._build_series_library("Breaking Bad", 2008, torrents)

    season = library / "shows" / "Breaking Bad (2008)" / "Season 01"
    assert len(first_run["linked"]) == 3
    assert (season / first.name).is_symlink()
    assert (season / second.name).resolve() == second
    assert (season / subtitle.name).resolve() == subtitle
    assert first.exists() and second.exists()
    assert not (season / unfinished.name).exists()
    assert not (season / duplicate.name).exists()
    assert (
        library / "shows" / "Breaking Bad (2008)" / "Season 02" / moved_episode.name
    ).resolve() == moved_episode
    assert any("episode already filed" in item for item in first_run["skipped"])
    assert not (library / "shows" / "Other Show").exists()
    assert second_run["linked"] == []
    media = web_app.media_library
    conn = media.connect(tmp_path / "catalog.sqlite")
    try:
        media.scan_library(
            library, conn, prober=lambda _path: media.StreamInfo(width=1920, height=1080)
        )
        assert conn.execute("SELECT COUNT(*) FROM titles WHERE kind = 'shows'").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM files WHERE season = 1").fetchone()[0] == 2
        assert conn.execute("SELECT COUNT(*) FROM files WHERE season = 2").fetchone()[0] == 1
    finally:
        conn.close()


def test_series_build_api_uses_completed_magneto_status(client, tmp_path, monkeypatch):
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    episode = downloads / "Example.Show.S02E03.mkv"
    episode.write_bytes(b"video")
    monkeypatch.setattr(web_app, "WATCH_DIR", tmp_path / "watch")
    monkeypatch.setattr(web_app, "_EXTRA_WATCH_DIRS", [downloads])
    monkeypatch.setattr(
        web_app,
        "_completed_local_torrents",
        lambda: [{"name": episode.name, "downloadDir": str(downloads), "percentDone": 1}],
    )

    response = client.post(
        "/api/series-build",
        json={"title": "Example Show", "year": 2020},
        headers={"X-CSRF-Token": _csrf(client, "/api/watch")},
    )

    assert response.status_code == 200
    assert response.get_json()["ok"] is True
    assert response.get_json()["linked"] == [
        "shows/Example Show (2020)/Season 02/Example.Show.S02E03.mkv"
    ]


def test_list_categories_offer_collapsible_open_and_completed_sections(client):
    csrf = _csrf(client, "/api/todo")
    for title, done in (("Open task", False), ("Finished task", True)):
        added = client.post(
            "/api/todo/add-item",
            json={"category": "Home", "item": title, "done": done},
            headers={"X-CSRF-Token": csrf},
        )
        assert added.status_code == 200

    html = client.get("/to-do").get_data(as_text=True)

    assert 'data-group-toggle="open"' in html and "Open (1)" in html
    assert 'data-group-toggle="done"' in html and "Completed (1)" in html
    assert 'data-group-toggle="open" aria-expanded="true"' in html
    assert 'data-group-toggle="done" aria-expanded="false"' in html
    assert html.count('class="item" data-group="open"') == 1
    assert html.count('class="item group-collapsed" data-group="done"') == 1
    assert 'remembered ? Boolean(saved[id]) : group === "done"' in html
    assert "saved[id] = collapsed" in html


def test_other_lists_do_not_render_torrent_controls(client):
    html = client.get("/to-do").get_data(as_text=True)

    assert "find-btn" not in html.split("</style>")[1]
    assert "lib-check-btn" not in html.split("</style>")[1]


def test_a_watched_item_keeps_its_torrent_search(client, list_files):
    list_files["WATCH_LIST_FILE"].write_text(
        json.dumps(
            {
                "categories": [
                    {
                        "name": "Films",
                        "items": [
                            {"title": "Seen Film", "watched": True},
                            {"title": "Unseen Film", "watched": False},
                        ],
                    }
                ]
            }
        )
    )
    html = client.get("/to-watch").get_data(as_text=True)

    assert html.count('title="Find torrent"') == 2
    assert html.count('class="search-panel') == 2


@pytest.mark.parametrize("page", ["to-read", "to-listen"])
def test_read_and_listen_render_library_controls(client, page):
    html = client.get(f"/{page}").get_data(as_text=True)

    assert 'id="media-check-btn"' in html
    assert "media-find-btn" in html
    assert "/api/media/" in html


def test_to_listen_renders_automatic_music_lookup(client, list_files):
    list_files["LISTEN_LIST_FILE"].write_text(
        json.dumps(
            {
                "categories": [
                    {
                        "name": "Albums",
                        "items": [
                            {"title": "Kind of Blue", "year": 1959, "watched": False},
                            {"title": "Blue Train", "watched": True},
                        ],
                    }
                ]
            }
        )
    )

    html = client.get("/to-listen").get_data(as_text=True)

    assert 'data-lookup-kind="music"' in html
    assert 'data-lookup-query="Kind of Blue 1959"' in html
    assert html.count("list-lookups.js") == 1
    assert html.count("Waiting to look online…") == 1


def test_watch_check_finds_titles_filed_under_movies(client, tmp_path, monkeypatch):
    (tmp_path / "movies" / "Napoleon Dynamite (2004)").mkdir(parents=True)
    (tmp_path / "shows").mkdir()
    monkeypatch.setattr(web_app, "WATCH_DIR", tmp_path)
    monkeypatch.setattr(web_app, "_EXTRA_WATCH_DIRS", [])

    resp = client.post(
        "/api/watch-check",
        json={"titles": [{"title": "Napoleon Dynamite"}, {"title": "Movies"}]},
        headers={"X-CSRF-Token": _csrf(client, "/api/watch")},
    )

    matches = resp.get_json()["matches"]
    assert matches["Napoleon Dynamite"] == {
        "found": True,
        "match": "Napoleon Dynamite (2004)",
        "url": "/library/title/movies/Napoleon%20Dynamite%20(2004)",
    }
    assert matches["Movies"]["found"] is False


def test_watch_check_links_every_matching_seeding_movie(client, tmp_path, monkeypatch):
    first = tmp_path / "Monty Python And The Holy Grail 1975 1080p.mkv"
    second = tmp_path / "Monty Python Life of Brian 1979 1080p.mkv"
    first.write_bytes(b"movie")
    second.write_bytes(b"movie")
    monkeypatch.setattr(web_app, "WATCH_DIR", tmp_path)
    monkeypatch.setattr(web_app, "_EXTRA_WATCH_DIRS", [])

    resp = client.post(
        "/api/watch-check",
        json={"titles": [{"title": "monty python", "category": "Movies"}]},
        headers={"X-CSRF-Token": _csrf(client, "/api/watch")},
    )

    result = resp.get_json()["results"][0]
    assert result["found"] is True
    assert result["url"].startswith("/library/play/Monty%20Python")
    assert result["links"] == [
        {
            "match": first.name,
            "url": "/library/play/Monty%20Python%20And%20The%20Holy%20Grail%201975%201080p.mkv",
        },
        {
            "match": second.name,
            "url": "/library/play/Monty%20Python%20Life%20of%20Brian%201979%201080p.mkv",
        },
    ]


def test_watch_check_matches_titles_regardless_of_word_spacing(client, tmp_path, monkeypatch):
    (tmp_path / "movies" / "Comedy" / "Spaceballs (1987)").mkdir(parents=True)
    (tmp_path / "movies" / "Comedy" / "Hot Rod (2007)").mkdir(parents=True)
    (tmp_path / "shows" / "House of the Dragon (2022)").mkdir(parents=True)
    monkeypatch.setattr(web_app, "WATCH_DIR", tmp_path)
    monkeypatch.setattr(web_app, "_EXTRA_WATCH_DIRS", [])

    resp = client.post(
        "/api/watch-check",
        json={
            "titles": [
                {"title": "space balls"},
                {"title": "Hotrod"},
                {"title": "House of dragons", "category": "TV Shows"},
                {"title": "Space"},
            ]
        },
        headers={"X-CSRF-Token": _csrf(client, "/api/watch")},
    )

    matches = resp.get_json()["matches"]
    assert matches["space balls"]["match"] == "Spaceballs (1987)"
    assert matches["Hotrod"]["match"] == "Hot Rod (2007)"
    assert matches["House of dragons"]["match"] == "House of the Dragon (2022)"
    assert matches["Space"]["found"] is False


def test_watch_check_matches_joined_words_and_release_conjunctions(client, tmp_path, monkeypatch):
    anchorman = tmp_path / "Anchorman.The.Legend.of.Ron.Burgundy.2004.1080p.mkv"
    anchorman.write_bytes(b"movie")
    ed_edd = tmp_path / "ED, EDD n EDDY (1999-2009) - Complete ANIMATED TV Series, S01-S06 - 1080p"
    ed_edd.mkdir()
    monkeypatch.setattr(web_app, "WATCH_DIR", tmp_path)
    monkeypatch.setattr(web_app, "_EXTRA_WATCH_DIRS", [])

    resp = client.post(
        "/api/watch-check",
        json={
            "titles": [
                {"title": "anchor man", "category": "Movies"},
                {"title": "ed edd and eddy", "category": "TV Shows"},
            ]
        },
        headers={"X-CSRF-Token": _csrf(client, "/api/watch")},
    )

    matches = resp.get_json()["matches"]
    assert matches["anchor man"]["found"] is True
    assert matches["anchor man"]["match"] == anchorman.name
    assert matches["ed edd and eddy"]["found"] is True
    assert matches["ed edd and eddy"]["match"] == ed_edd.name


def test_watch_check_uses_saved_release_title_for_alternate_spelling(client, tmp_path, monkeypatch):
    movie = tmp_path / "movies" / "War" / "Inglourious Basterds (2009)"
    movie.mkdir(parents=True)
    monkeypatch.setattr(web_app, "WATCH_DIR", tmp_path)
    monkeypatch.setattr(web_app, "_EXTRA_WATCH_DIRS", [])

    response = client.post(
        "/api/watch-check",
        json={
            "titles": [
                {
                    "title": "inglorious bastards",
                    "release_title": "Inglourious Basterds",
                    "category": "Movies",
                }
            ]
        },
        headers={"X-CSRF-Token": _csrf(client, "/api/watch")},
    )

    assert response.get_json()["results"][0] == {
        "found": True,
        "match": "Inglourious Basterds (2009)",
        "url": "/library/title/movies/War/Inglourious%20Basterds%20(2009)",
    }


def test_watch_check_suggests_near_misses_without_calling_them_found(client, tmp_path, monkeypatch):
    (tmp_path / "movies" / "Comedy" / "Napoleon Dynamite (2004)").mkdir(parents=True)
    (tmp_path / "movies" / "Thriller" / "Seven (1995)").mkdir(parents=True)
    (tmp_path / "shows" / "Napoleon Show (2004)").mkdir(parents=True)
    monkeypatch.setattr(web_app, "WATCH_DIR", tmp_path)
    monkeypatch.setattr(web_app, "_EXTRA_WATCH_DIRS", [])

    resp = client.post(
        "/api/watch-check",
        json={
            "titles": [
                {"title": "Napolean Dynamite"},
                {"title": "Se7en", "year": 1995},
                {"title": "Se7en", "year": 2010},
                {"title": "Seven"},
                {"title": "Unrelated Film"},
            ]
        },
        headers={"X-CSRF-Token": _csrf(client, "/api/watch")},
    )

    results = resp.get_json()["results"]
    typo, digit, wrong_year, exact, nothing = results
    assert typo["found"] is False and typo["match"] is None and typo["url"] is None
    assert [s["match"] for s in typo["suggestions"]] == ["Napoleon Dynamite (2004)"]
    assert digit["found"] is False
    assert [s["match"] for s in digit["suggestions"]] == ["Seven (1995)"]
    assert "suggestions" not in wrong_year
    assert exact["found"] is True and "suggestions" not in exact
    assert nothing == {"found": False, "match": None, "url": None}


def test_suggestions_never_feed_the_duplicate_download_check(tmp_path, monkeypatch):
    (tmp_path / "movies" / "Thriller" / "Seven (1995)").mkdir(parents=True)
    (tmp_path / "movies" / "Thriller" / "Seven (1995)" / "Seven.mkv").write_bytes(b"x")
    monkeypatch.setattr(web_app, "WATCH_DIR", tmp_path)
    monkeypatch.setattr(web_app, "_EXTRA_WATCH_DIRS", [])

    with web_app.app.test_request_context():
        assert web_app._watch_media_inventory("Se7en", "1995", "Movies")["has_video"] is False
        assert web_app._watch_media_inventory("Seven", "1995", "Movies")["has_video"] is True


def test_same_media_title_ignores_spacing_but_not_content():
    assert web_app._same_media_title("space balls", "spaceballs")
    assert web_app._same_media_title("spaceballs", "space balls")
    assert web_app._same_media_title("house of dragons", "house of the dragon")
    assert not web_app._same_media_title("", "")
    assert not web_app._same_media_title("space", "spaceballs")


def test_library_playback_completes_a_matching_movie_but_not_a_show(list_files):
    list_files["WATCH_LIST_FILE"].write_text(
        json.dumps(
            {
                "categories": [
                    {"name": "Movies", "items": [{"title": "space balls", "watched": False}]},
                    {
                        "name": "TV Shows",
                        "items": [{"title": "House of the Dragon", "watched": False}],
                    },
                ]
            }
        )
    )

    web_app._complete_watched_movie({"kind": "episode", "title": "House of the Dragon (2022)"})
    web_app._complete_watched_movie({"kind": "movie", "title": "Spaceballs (1987)"})

    saved = json.loads(list_files["WATCH_LIST_FILE"].read_text())
    assert saved["categories"][0]["items"][0]["watched"] is True
    assert saved["categories"][1]["items"][0]["watched"] is False
    history = list_files["WATCH_LIST_HISTORY_FILE"].read_text()
    assert '"detail": "library playback"' in history


def test_watch_check_links_same_named_movie_and_show_to_the_right_library_title(
    client, tmp_path, monkeypatch
):
    movie = tmp_path / "movies" / "Sci-Fi" / "Stargate (1994)"
    show = tmp_path / "shows" / "Stargate (1997)"
    movie.mkdir(parents=True)
    show.mkdir(parents=True)
    monkeypatch.setattr(web_app, "WATCH_DIR", tmp_path)
    monkeypatch.setattr(web_app, "_EXTRA_WATCH_DIRS", [])

    resp = client.post(
        "/api/watch-check",
        json={
            "titles": [
                {"title": "Stargate", "year": 1994, "category": "Movies"},
                {"title": "Stargate", "year": 1997, "category": "TV Shows"},
                {"title": "Stargate", "year": 2004, "category": "Movies"},
            ]
        },
        headers={"X-CSRF-Token": _csrf(client, "/api/watch")},
    )

    assert resp.status_code == 200
    movie_result, show_result, missing_result = resp.get_json()["results"]
    assert movie_result["url"] == "/library/title/movies/Sci-Fi/Stargate%20(1994)"
    assert show_result["url"] == "/library/title/shows/Stargate%20(1997)"
    assert missing_result == {"found": False, "match": None, "url": None}


def test_torrent_search_marks_library_duplicates_and_add_rechecks_before_magneto(
    client, tmp_path, monkeypatch
):
    movie = tmp_path / "movies" / "Sci-Fi" / "Stargate (1994)"
    show = tmp_path / "shows" / "Stargate (1997)" / "Season 01"
    movie.mkdir(parents=True)
    show.mkdir(parents=True)
    (movie / "Stargate.1994.mkv").write_bytes(b"video")
    (show / "Stargate.S01E01.mkv").write_bytes(b"video")
    monkeypatch.setattr(web_app, "WATCH_DIR", tmp_path)
    monkeypatch.setattr(web_app, "_EXTRA_WATCH_DIRS", [])
    sent = []
    monkeypatch.setattr(
        web_app, "_proxy_to_magneto", lambda magnet, host: (sent.append(magnet) or True, "")
    )

    def fake_search(query):
        return [
            {"name": "Stargate.S01E01.1080p", "magnet": "magnet:?xt=one"},
            {"name": "Stargate.S01E02.1080p", "magnet": "magnet:?xt=two"},
            {"name": "Stargate.S01.1080p", "magnet": "magnet:?xt=season"},
        ]

    monkeypatch.setattr(web_app, "_search_torrents_csv", fake_search)
    movie_results = client.get(
        "/api/torrent-search?q=Stargate&cat=Movies&title=Stargate&year=1994"
    ).get_json()["results"]
    assert all(result["library_conflict"] for result in movie_results)

    show_results = client.get(
        "/api/torrent-search?q=Stargate&cat=TV%20Shows&title=Stargate&year=1997"
    ).get_json()["results"]
    assert show_results[0]["library_conflict"]
    assert show_results[1]["library_conflict"] is None
    assert show_results[2]["library_conflict"]
    assert show_results[0]["library_url"] == "/library/title/shows/Stargate%20(1997)"

    headers = {"X-CSRF-Token": _csrf(client, "/api/watch")}
    movie_duplicate = client.post(
        "/api/torrent-add",
        json={
            "magnet": "magnet:?xt=movie",
            "name": "Stargate.1994.1080p",
            "title": "Stargate",
            "year": "1994",
            "category": "Movies",
        },
        headers=headers,
    )
    assert movie_duplicate.status_code == 409
    duplicate = client.post(
        "/api/torrent-add",
        json={
            "magnet": "magnet:?xt=one",
            "name": "Stargate.S01E01.1080p",
            "title": "Stargate",
            "year": "1997",
            "category": "TV Shows",
        },
        headers=headers,
    )
    assert duplicate.status_code == 409
    assert sent == []

    missing = client.post(
        "/api/torrent-add",
        json={
            "magnet": "magnet:?xt=two",
            "name": "Stargate.S01E02.1080p",
            "title": "Stargate",
            "year": "1997",
            "category": "TV Shows",
        },
        headers=headers,
    )
    assert missing.status_code == 200
    assert sent == ["magnet:?xt=two"]


def test_torrent_search_retries_a_joined_title_when_original_has_no_results(
    client, tmp_path, monkeypatch
):
    monkeypatch.setattr(web_app, "WATCH_DIR", tmp_path)
    monkeypatch.setattr(web_app, "_EXTRA_WATCH_DIRS", [])
    calls = []

    def fake_search(query):
        calls.append(query)
        if query != "anchor man 2004":
            return [
                {
                    "name": "Anchorman The Legend of Ron Burgundy 2004 1080p",
                    "magnet": "magnet:?xt=urn:btih:" + "A" * 40,
                    "seeders": 50,
                }
            ]
        return []

    monkeypatch.setattr(web_app, "_search_torrents_csv", fake_search)

    response = client.get(
        "/api/torrent-search?q=anchor%20man%202004&cat=Movies&title=anchor%20man&year=2004"
    )

    assert response.status_code == 200
    assert calls == ["anchor man 2004", "anchorman 2004"]
    assert response.get_json()["results"][0]["seeders"] == 50


def test_torrent_search_recovers_one_misspelled_title_word(client, tmp_path, monkeypatch):
    monkeypatch.setattr(web_app, "WATCH_DIR", tmp_path)
    monkeypatch.setattr(web_app, "_EXTRA_WATCH_DIRS", [])
    calls = []

    def fake_search(query):
        calls.append(query)
        if query != "fast times at high 1982":
            return []
        return [
            {
                "name": "Fast Times at Ridgemont High (1982) 1080p BluRay",
                "magnet": "magnet:?xt=urn:btih:" + "A" * 40,
                "seeders": 78,
            },
            {
                "name": "Various Artists High Times (1982) Soundtrack",
                "magnet": "magnet:?xt=urn:btih:" + "B" * 40,
                "seeders": 2,
            },
        ]

    monkeypatch.setattr(web_app, "_search_torrents_csv", fake_search)

    response = client.get(
        "/api/torrent-search?q=fast%20times%20at%20Richmond%20high%201982"
        "&cat=Movies&title=fast%20times%20at%20Richmond%20high&year=1982"
    )

    assert response.status_code == 200
    assert calls == ["fast times at Richmond high 1982", "fast times at high 1982"]
    assert [result["name"] for result in response.get_json()["results"]] == [
        "Fast Times at Ridgemont High (1982) 1080p BluRay"
    ]


def test_torrent_add_remembers_the_selected_release_title(
    client, list_files, tmp_path, monkeypatch
):
    list_files["WATCH_LIST_FILE"].write_text(
        json.dumps(
            {
                "categories": [
                    {
                        "name": "Movies",
                        "items": [{"title": "inglorious bastards", "watched": False}],
                    }
                ]
            }
        )
    )
    monkeypatch.setattr(web_app, "WATCH_DIR", tmp_path)
    monkeypatch.setattr(web_app, "_EXTRA_WATCH_DIRS", [])
    monkeypatch.setattr(web_app, "_proxy_to_magneto", lambda _magnet, _host: (True, ""))

    response = client.post(
        "/api/torrent-add",
        json={
            "magnet": "magnet:?xt=alternate-spelling",
            "name": "Inglourious.Basterds.2009.1080p.BluRay.mkv",
            "title": "inglorious bastards",
            "category": "Movies",
        },
        headers={"X-CSRF-Token": _csrf(client, "/api/watch")},
    )

    assert response.status_code == 200
    saved = json.loads(list_files["WATCH_LIST_FILE"].read_text())
    assert saved["categories"][0]["items"][0]["release_title"] == "Inglourious Basterds"
    assert 'data-release-title="Inglourious Basterds"' in client.get("/to-watch").get_data(
        as_text=True
    )


def test_torrent_search_does_not_retry_when_original_query_succeeds(client, tmp_path, monkeypatch):
    monkeypatch.setattr(web_app, "WATCH_DIR", tmp_path)
    monkeypatch.setattr(web_app, "_EXTRA_WATCH_DIRS", [])
    calls = []

    def fake_search(query):
        calls.append(query)
        return [{"name": "Hot Rod 2007", "magnet": "magnet:?xt=one", "seeders": 4}]

    monkeypatch.setattr(web_app, "_search_torrents_csv", fake_search)

    response = client.get(
        "/api/torrent-search?q=Hot%20Rod%202007&cat=Movies&title=Hot%20Rod&year=2007"
    )

    assert response.status_code == 200
    assert calls == ["Hot Rod 2007"]


def test_episode_search_returns_only_releases_covering_the_requested_episode(
    client, tmp_path, monkeypatch
):
    monkeypatch.setattr(web_app, "WATCH_DIR", tmp_path)
    monkeypatch.setattr(web_app, "_EXTRA_WATCH_DIRS", [])
    names = [
        "Stargate.S01E01.1080p",
        "Stargate.S01E02.1080p",
        "Stargate.S01.1080p",
        "Stargate.Atlantis.S01E02.1080p",
    ]
    monkeypatch.setattr(
        web_app,
        "_search_torrents_csv",
        lambda _query: [
            {"name": name, "magnet": f"magnet:?xt={index}"} for index, name in enumerate(names)
        ],
    )

    resp = client.get(
        "/api/torrent-search?q=Stargate%20S01E02&cat=TV%20Shows&title=Stargate&season=1&episode=2"
    )

    assert resp.status_code == 200
    assert [result["name"] for result in resp.get_json()["results"]] == names[1:3]
    assert client.get("/api/torrent-search?q=x&season=1").status_code == 400

    season = client.get(
        "/api/torrent-search?q=Stargate%20S01&cat=TV%20Shows&title=Stargate&season=1"
    )
    assert season.status_code == 200
    assert [result["name"] for result in season.get_json()["results"]] == [names[2]]
    assert client.get("/api/torrent-search?q=x&episode=1").status_code == 400


def test_scoped_tv_search_uses_base_title_for_piratebay(client, tmp_path, monkeypatch):
    monkeypatch.setattr(web_app, "WATCH_DIR", tmp_path)
    monkeypatch.setattr(web_app, "_EXTRA_WATCH_DIRS", [])
    monkeypatch.setattr(web_app, "_search_torrents_csv", lambda _query: [])
    calls = []

    def piratebay(query, limit=20):
        calls.append((query, limit))
        return [
            {
                "name": "Joe.Pickett.S02E01.1080p",
                "magnet": "magnet:?xt=urn:btih:" + "A" * 40,
                "seeders": 2,
            }
        ]

    monkeypatch.setattr(web_app.release_sources, "search_piratebay", piratebay)

    response = client.get(
        "/api/torrent-search?q=Joe%20Pickett%20S02E01&cat=TV%20Shows&title=Joe%20Pickett"
        "&year=2021&season=2&episode=1"
    )

    assert response.status_code == 200
    assert [item["name"] for item in response.get_json()["results"]] == ["Joe.Pickett.S02E01.1080p"]
    assert calls == [("Joe Pickett", 100)]


def test_library_page_and_search_api(client, tmp_path, monkeypatch):
    media = web_app.media_library
    db = tmp_path / "lib.sqlite"
    root = tmp_path / "watch"
    video = root / "movies" / "Seven (1995)" / "Seven (1995) [1080p].mkv"
    video.parent.mkdir(parents=True)
    video.write_bytes(b"x")

    class Provider:
        name = "fake"

        def search(self, title, year, kind):
            return media.Metadata(
                directors=["David Fincher"], genres=["thriller"], sources=["fake"]
            )

    conn = media.connect(db)
    media.scan_library(
        root,
        conn,
        providers=[Provider()],
        prober=lambda _p: media.StreamInfo(width=1920, height=800),
    )
    conn.close()
    monkeypatch.setattr(media, "CATALOG_DB", db)

    assert b"Library" in client.get("/library").data
    data = client.get("/api/library?director=fincher&year_from=1990").get_json()
    assert data["available"] is True
    assert data["count"] == 1
    item = data["items"][0]
    assert (item["title"], item["quality"], item["folder_name"]) == (
        "Seven",
        "1080p",
        "Seven (1995)",
    )
    assert "folder" not in item
    assert data["facets"]["directors"] == ["David Fincher"]
    assert client.get("/api/library?director=nolan").get_json()["count"] == 0


def test_library_search_reports_missing_catalog(client, tmp_path, monkeypatch):
    monkeypatch.setattr(web_app.media_library, "CATALOG_DB", tmp_path / "missing.sqlite")

    assert client.get("/api/library").get_json() == {
        "available": False,
        "count": 0,
        "items": [],
        "facets": {},
    }


def test_to_code_items_carry_priority_and_in_person_flags(client, list_files):
    csrf = _csrf(client, "/api/code")
    added = client.post(
        "/api/code/add-item",
        json={
            "category": "dedicated",
            "repo": "clockwork",
            "item": "Flash firmware",
            "priority": "2",
            "in_person": True,
            "requires_human": True,
            "requires_sudo": "yes",
        },
        headers={"X-CSRF-Token": csrf},
    )
    item = added.get_json()["data"]["categories"][-1]["items"][0]
    assert item["priority"] == "P2"
    assert item["in_person"] == "yes"
    assert item["requires_human"] == "yes"
    assert item["requires_sudo"] == "yes"

    updated = client.post(
        "/api/code/update-item",
        json={
            "category": "dedicated",
            "repo": "clockwork",
            "item": "Flash firmware",
            "priority": "p1",
            "in_person": False,
            "requires_human": False,
        },
        headers={"X-CSRF-Token": csrf},
    )
    item = updated.get_json()["data"]["categories"][-1]["items"][0]
    assert item["priority"] == "P1"
    assert "in_person" not in item
    assert "requires_human" not in item
    assert item["requires_sudo"] == "yes"  # untouched by a payload that omits it

    bad = client.post(
        "/api/code/update-item",
        json={
            "category": "dedicated",
            "repo": "clockwork",
            "item": "Flash firmware",
            "priority": "urgent",
        },
        headers={"X-CSRF-Token": csrf},
    )
    assert bad.status_code == 400

    form = client.post(
        "/to-code/update-item",
        data={
            "csrf_token": csrf,
            "category": "dedicated",
            "repo": "clockwork",
            "item": "Flash firmware",
            "in_person": "yes",
        },
    )
    assert form.status_code == 302
    saved = json.loads(list_files["CODE_LIST_FILE"].read_text())["categories"][-1]["items"][0]
    assert saved["priority"] == "P1"  # untouched by the in-person-only form
    assert saved["in_person"] == "yes"

    html = client.get("/to-code").get_data(as_text=True)
    assert 'data-priority="P1"' in html
    assert 'data-in-person="true"' in html
    assert 'data-ready="false"' in html
    assert client.post("/to-do/update-item", data={"csrf_token": csrf}).status_code == 404


def _seed_industries(client, list_files):
    list_files["INVEST_LIST_FILE"].write_text(
        json.dumps(
            {
                "categories": [
                    {"name": "Stocks", "items": [{"ticker": "AAA", "holding": True}]},
                    {
                        "name": "Sectors",
                        "items": [{"ticker": "ENERGY", "holding": False, "target_pct": "7"}],
                    },
                ]
            }
        )
    )
    list_files["HOLDINGS_AGGREGATE_FILE"].write_text(
        json.dumps(
            {
                "holdings": [
                    {"ticker": "AAA", "asset_class": "Stocks", "total_ending_value": 50},
                    {"ticker": "BBB", "asset_class": "Stocks", "total_ending_value": 30},
                    {"ticker": "XYZ", "asset_class": "Crypto", "total_ending_value": 20},
                ]
            }
        )
    )
    list_files["INVEST_CLASSIFICATIONS_FILE"].write_text(
        "symbol,cusip,sector,industry,sub_industry\n"
        "AAA,1,Technology,Semiconductors,\n"
        "BBB,2,Technology,Software,\n"
        "CCC,3,Energy,Oil & Gas,\n"
    )
    csrf = _csrf(client, "/api/invest")
    client.post("/to-invest/sync-holdings", data={"csrf_token": csrf})
    return csrf


def _cards(client, name):
    data = client.get("/api/invest").get_json()["data"]
    category = next(c for c in data["categories"] if c["name"] == name)
    return {i["ticker"]: i for i in category["items"]}, [i["ticker"] for i in category["items"]]


def test_sync_builds_sector_and_industry_cards_from_holdings(client, list_files):
    _seed_industries(client, list_files)
    sectors, order = _cards(client, "Sectors")
    assert sectors["TECHNOLOGY"]["allocation_pct"] == "80"
    assert sectors["TECHNOLOGY"]["holding"] is True
    assert sectors["TECHNOLOGY"]["name"] == "AAA 50%, BBB 30%"
    assert sectors["ENERGY"]["allocation_pct"] == "0"
    assert sectors["ENERGY"]["holding"] is False
    # Crypto is its own industry and rolls up once, into Financials.
    assert sectors["FINANCIALS"]["allocation_pct"] == "20"
    assert sectors["FINANCIALS"]["name"] == "XYZ-USD 20%"  # a coin is named as the coin
    assert "UNCLASSIFIED" not in sectors
    industries, _ = _cards(client, "Industries")
    assert industries["SEMICONDUCTORS"]["allocation_pct"] == "50"
    assert industries["SOFTWARE"]["allocation_pct"] == "30"
    assert industries["CRYPTO"]["allocation_pct"] == "20"
    assert "TECHNOLOGY" not in industries
    assert order[0] == "ENERGY"  # existing card keeps its place


def test_derived_cards_stay_out_of_page_totals(client, list_files):
    _seed_industries(client, list_files)
    html = client.get("/to-invest").get_data(as_text=True)
    # Every position is already listed once; sector cards would push this past 100%.
    assert "Listed now <strong>100.00%</strong>" in html
    assert "Targets assigned <strong>0.00%</strong>" in html


def test_cards_can_be_ordered_by_holding_percent(client, list_files):
    _seed_industries(client, list_files)
    html = client.get("/to-invest?order=holding").get_data(as_text=True)
    sectors = html[html.index('data-invest-anchor="category:Sectors"') :]
    assert sectors.index("TECHNOLOGY") < sectors.index("FINANCIALS") < sectors.index("ENERGY")
    assert '<button class="group-toggle"' not in html
    assert "/to-invest/move-item" not in html  # arrows belong to rank mode only


def test_target_rank_moves_a_card_up_and_down(client, list_files):
    csrf = _seed_industries(client, list_files)
    _, order = _cards(client, "Sectors")
    assert order == ["ENERGY", "TECHNOLOGY", "FINANCIALS"]
    html = client.get("/to-invest?order=rank").get_data(as_text=True)
    assert 'action="/to-invest/move-item"' in html and "#1" in html

    def move(item, direction):
        return client.post(
            "/to-invest/move-item",
            data={"csrf_token": csrf, "category": "Sectors", "item": item, "direction": direction},
        )

    assert "order=rank" in move("FINANCIALS", "up").headers["Location"]
    assert _cards(client, "Sectors")[1] == ["ENERGY", "FINANCIALS", "TECHNOLOGY"]
    move("ENERGY", "up")  # already first: unchanged
    assert _cards(client, "Sectors")[1] == ["ENERGY", "FINANCIALS", "TECHNOLOGY"]
    move("ENERGY", "down")
    assert _cards(client, "Sectors")[1] == ["FINANCIALS", "ENERGY", "TECHNOLOGY"]
    move("NOPE", "up")
    assert _cards(client, "Sectors")[1] == ["FINANCIALS", "ENERGY", "TECHNOLOGY"]


def _targets(client, name):
    cards, _ = _cards(client, name)
    return {k: float(v.get("target_pct") or 0) for k, v in cards.items()}


def _save(client, csrf, rows):
    return client.post(
        "/to-invest/update-targets",
        data={"csrf_token": csrf, "targets_json": json.dumps({"categories": [], "items": rows})},
        follow_redirects=True,
    )


def _seed_tree(client, list_files):
    """Three tickers: two semiconductor stocks and one software ETF, all Technology."""

    list_files["INVEST_LIST_FILE"].write_text(
        json.dumps(
            {
                "categories": [
                    {
                        "name": "Stocks",
                        "items": [
                            {"ticker": "AAA", "holding": True, "target_pct": "30"},
                            {"ticker": "BBB", "holding": True, "target_pct": "30"},
                            {"ticker": "DDD", "holding": True, "target_pct": "20"},
                        ],
                    },
                    {
                        "name": "ETFs",
                        "items": [{"ticker": "EEE", "holding": True, "target_pct": "20"}],
                    },
                    {"name": "Crypto", "items": [{"ticker": "BTC", "holding": True}]},
                ]
            }
        )
    )
    list_files["HOLDINGS_AGGREGATE_FILE"].write_text(
        json.dumps(
            {
                "holdings": [
                    {"ticker": t, "asset_class": c, "total_ending_value": 10}
                    for t, c in (
                        ("AAA", "Stocks"),
                        ("BBB", "Stocks"),
                        ("DDD", "Stocks"),
                        ("EEE", "ETFs"),
                        ("BTC", "Crypto"),
                    )
                ]
            }
        )
    )
    list_files["INVEST_CLASSIFICATIONS_FILE"].write_text(
        "symbol,cusip,sector,industry,sub_industry\n"
        "AAA,1,Technology,Semiconductors,\n"
        "BBB,2,Technology,Semiconductors,\n"
        "EEE,3,Technology,Software,\n"
        "DDD,4,Energy,Oil & Gas,\n"
        "BTC,5,Financials,Asset Management,\n"
    )
    csrf = _csrf(client, "/api/invest")
    client.post("/to-invest/sync-holdings", data={"csrf_token": csrf})
    return csrf


def test_sync_rolls_targets_up_and_counts_crypto_once(client, list_files):
    _seed_tree(client, list_files)
    sectors = _targets(client, "Sectors")
    industries = _targets(client, "Industries")
    assert sectors["TECHNOLOGY"] == 80 and sectors["ENERGY"] == 20
    assert industries["SEMICONDUCTORS"] == 60 and industries["SOFTWARE"] == 20
    # BTC sits in its own Crypto industry, under Financials, and nowhere else.
    assert "ASSET MANAGEMENT" not in {k for k, v in industries.items() if v}
    cards, _ = _cards(client, "Industries")
    assert cards["CRYPTO"]["allocation_pct"] == "20"
    assert cards["ASSET MANAGEMENT"]["allocation_pct"] == "0"
    assert (
        sum(float(v.get("allocation_pct") or 0) for v in _cards(client, "Sectors")[0].values())
        == 100
    )
    assert sum(sectors.values()) == sum(industries.values()) == 100


def test_editing_a_ticker_rolls_up_to_industry_and_sector(client, list_files):
    csrf = _seed_tree(client, list_files)
    _save(client, csrf, [{"category": "Stocks", "ticker": "AAA", "target_pct": "50"}])
    stocks = _targets(client, "Stocks")
    assert stocks["AAA"] == 50
    assert round(sum(stocks.values()) + _targets(client, "ETFs")["EEE"], 3) == 100
    assert _targets(client, "Industries")["SEMICONDUCTORS"] == round(
        stocks["AAA"] + stocks["BBB"], 4
    )
    assert round(_targets(client, "Sectors")["TECHNOLOGY"], 3) == round(
        stocks["AAA"] + stocks["BBB"] + _targets(client, "ETFs")["EEE"], 3
    )


def test_editing_an_industry_or_sector_cascades_down_and_rebalances(client, list_files):
    csrf = _seed_tree(client, list_files)
    _save(
        client, csrf, [{"category": "Industries", "ticker": "SEMICONDUCTORS", "target_pct": "30"}]
    )
    stocks = _targets(client, "Stocks")
    assert stocks["AAA"] == stocks["BBB"] == 15  # split in their old 1:1 ratio
    assert _targets(client, "Industries")["SEMICONDUCTORS"] == 30
    assert round(sum(_targets(client, "Sectors").values()), 3) == 100
    assert (
        round(
            stocks["DDD"] + _targets(client, "ETFs")["EEE"] + _targets(client, "Crypto")["BTC"], 3
        )
        == 70
    )

    _save(client, csrf, [{"category": "Sectors", "ticker": "ENERGY", "target_pct": "50"}])
    assert _targets(client, "Stocks")["DDD"] == 50
    assert _targets(client, "Sectors")["ENERGY"] == 50
    assert round(sum(_targets(client, "Sectors").values()), 3) == 100
    # Technology shrank in proportion: its industries keep their 30:35 ratio.
    industries = _targets(client, "Industries")
    assert round(industries["SEMICONDUCTORS"] / industries["SOFTWARE"], 3) == round(30 / 35, 3)


def test_an_edit_with_nothing_beneath_it_is_refused(client, list_files):
    csrf = _seed_tree(client, list_files)
    before = _targets(client, "Stocks")
    response = _save(
        client, csrf, [{"category": "Industries", "ticker": "BIOTECHNOLOGY", "target_pct": "10"}]
    )
    assert "No targets were saved." in response.get_data(as_text=True)
    assert _targets(client, "Stocks") == before


def test_typed_tiers_hold_and_nested_edits_fit_inside_them(client, list_files):
    csrf = _seed_tree(client, list_files)
    _save(
        client,
        csrf,
        [
            {"category": "Sectors", "ticker": "TECHNOLOGY", "target_pct": "50"},
            {"category": "Stocks", "ticker": "AAA", "target_pct": "10"},
        ],
    )
    stocks = _targets(client, "Stocks")
    assert stocks["AAA"] == 10 and stocks["DDD"] == 50
    assert _targets(client, "Sectors")["TECHNOLOGY"] == 50  # typed value kept
    # BBB and EEE fill the rest of Technology in their old 30:20 ratio.
    assert stocks["BBB"] == 24 and _targets(client, "ETFs")["EEE"] == 16


def test_an_unrelated_edit_does_not_move_a_typed_sector(client, list_files):
    csrf = _seed_tree(client, list_files)
    _save(
        client,
        csrf,
        [
            {"category": "Sectors", "ticker": "TECHNOLOGY", "target_pct": "30"},
            {"category": "Industries", "ticker": "OIL & GAS", "target_pct": "40"},
        ],
    )
    sectors = _targets(client, "Sectors")
    assert sectors["TECHNOLOGY"] == 30 and sectors["ENERGY"] == 40
    assert round(sum(sectors.values()), 3) == 100


def test_typed_targets_that_cannot_all_hold_are_refused(client, list_files):
    csrf = _seed_tree(client, list_files)
    before = _targets(client, "Stocks")
    too_big = _save(
        client,
        csrf,
        [
            {"category": "Sectors", "ticker": "TECHNOLOGY", "target_pct": "30"},
            {"category": "Stocks", "ticker": "AAA", "target_pct": "40"},
        ],
    )
    html = too_big.get_data(as_text=True)
    assert "No targets were saved." in html and "under Technology" in html
    over = _save(
        client,
        csrf,
        [
            {"category": "Sectors", "ticker": "TECHNOLOGY", "target_pct": "70"},
            {"category": "Sectors", "ticker": "ENERGY", "target_pct": "50"},
        ],
    )
    assert "No targets were saved." in over.get_data(as_text=True)
    assert _targets(client, "Stocks") == before


def test_tradility_analysis_with_bare_nan_is_served_as_strict_json_without_live_bars(
    client, list_files
):
    list_files["TRADILITY_ANALYSIS_FILE"].write_text(
        '{"generated_at": "2026-11-05T16:00:00Z", "tickers": [{"ticker": "AAPL", '
        '"price_history": [{"date": "2026-11-04", "close": 1}], '
        '"live_bars": {"high": [NaN, 2.0], "close": [1.0, 2.0]}, "rsi_14": NaN}]}'
    )

    def strict(text):
        return json.loads(text, parse_constant=lambda name: (_ for _ in ()).throw(ValueError(name)))

    listing = strict(client.get("/api/tradility-analysis").get_data(as_text=True))
    assert "live_bars" not in listing["tickers"][0] and listing["tickers"][0]["rsi_14"] is None
    detail = strict(client.get("/api/tradility-analysis/aapl").get_data(as_text=True))
    assert "live_bars" not in detail["ticker"]


def test_to_invest_links_each_ticker_with_a_tradility_card_and_only_those(client, list_files):
    list_files["TRADILITY_ANALYSIS_FILE"].write_text(
        json.dumps(
            {
                "generated_at": "2026-11-05T16:00:00Z",
                "tickers": [
                    {"ticker": "AAA", "price_history": [{"date": "2026-11-04", "close": 1}]},
                    {"ticker": "BBB", "price_history": []},  # analysed, but no detail view to open
                    {"ticker": "TECHNOLOGY", "price_history": [{"date": "2026-11-04", "close": 1}]},
                ],
            }
        )
    )
    list_files["INVEST_LIST_FILE"].write_text(
        json.dumps(
            {
                "categories": [
                    {
                        "name": "Stocks",
                        "items": [{"ticker": t, "holding": False} for t in ("AAA", "BBB", "CCC")],
                    },
                    {"name": "Crypto", "items": [{"ticker": "A/B", "holding": False}]},
                ]
            }
        )
    )
    html = client.get("/to-invest").get_data(as_text=True)
    assert 'href="/to-tradility?ticker=AAA"' in html
    assert 'aria-label="Open AAA in Tradility"' in html
    assert "ticker=BBB" not in html and "ticker=CCC" not in html  # no card, no link
    assert html.count("/to-tradility?ticker=") == 1


def test_to_invest_card_links_follow_a_configured_tradility_url(client, list_files, monkeypatch):
    list_files["TRADILITY_ANALYSIS_FILE"].write_text(
        json.dumps({"tickers": [{"ticker": "AAA", "price_history": [{"date": "d", "close": 1}]}]})
    )
    list_files["INVEST_LIST_FILE"].write_text(
        json.dumps(
            {"categories": [{"name": "Stocks", "items": [{"ticker": "AAA", "holding": False}]}]}
        )
    )
    monkeypatch.setenv("CLOCKWORK_TRADILITY_CARD_URL", "https://tradility.example/?ticker={ticker}")
    assert 'href="https://tradility.example/?ticker=AAA"' in client.get("/to-invest").get_data(
        as_text=True
    )
    monkeypatch.setenv("CLOCKWORK_TRADILITY_CARD_URL", "https://tradility.example/no-placeholder")
    assert 'href="/to-tradility?ticker=AAA"' in client.get("/to-invest").get_data(as_text=True)


def test_to_invest_rows_have_anchors_for_real_tickers_only_and_a_reveal_script(client, list_files):
    list_files["INVEST_LIST_FILE"].write_text(
        json.dumps(
            {
                "categories": [
                    {"name": "Stocks", "items": [{"ticker": "AAA", "holding": True}]},
                    {"name": "Sectors", "items": [{"ticker": "TECHNOLOGY", "holding": False}]},
                ]
            }
        )
    )
    html = client.get("/to-invest").get_data(as_text=True)
    assert 'id="invest-item-AAA"' in html
    assert "invest-item-TECHNOLOGY" not in html  # derived cards are not tickers
    assert "revealLinkedRow" in html and "hashchange" in html and "group-collapsed" in html
    assert "scroll-margin-top" in html and "setTimeout(revealLinkedRow, 60)" in html


def _seed_duplicate_btc(client, list_files):
    """BTC is a Schwab ETF and a Binance coin: one ticker, two rows, two categories."""
    list_files["INVEST_LIST_FILE"].write_text(
        json.dumps(
            {
                "categories": [
                    {
                        "name": "ETFs",
                        "items": [{"ticker": "BTC", "holding": False, "target_pct": "10"}],
                    },
                    {
                        "name": "Crypto",
                        "items": [
                            {"ticker": "BTC", "holding": False, "target_pct": "30"},
                            {"ticker": "ETH", "holding": False, "target_pct": "60"},
                        ],
                    },
                ]
            }
        )
    )
    list_files["HOLDINGS_AGGREGATE_FILE"].write_text(
        json.dumps(
            {
                "holdings": [
                    {
                        "ticker": "BTC",
                        "asset_class": "ETFs",  # the export labels a merged row by its first account
                        "total_ending_value": 1000,
                        "accounts": [
                            {"asset_class": "ETFs", "ending_value": 200},
                            {"asset_class": "Crypto", "ending_value": 800},
                        ],
                    },
                    {"ticker": "ETH", "asset_class": "Crypto", "total_ending_value": 1000},
                ]
            }
        )
    )
    csrf = _csrf(client, "/api/invest")
    client.post("/to-invest/sync-holdings", data={"csrf_token": csrf})
    return csrf


def test_a_ticker_in_two_categories_splits_its_holding_by_account_class(client, list_files):
    _seed_duplicate_btc(client, list_files)
    etfs, _ = _cards(client, "ETFs")
    crypto, _ = _cards(client, "Crypto")
    # portfolio 2000: BTC ETF $200 = 10%, BTC coin $800 = 40%, ETH $1000 = 50%
    assert etfs["BTC"]["allocation_pct"] == "10" and etfs["BTC"]["holding"] is True
    assert crypto["BTC"]["allocation_pct"] == "40"
    assert crypto["ETH"]["allocation_pct"] == "50"


def test_each_row_of_a_duplicated_ticker_keeps_its_own_target(client, list_files):
    csrf = _seed_duplicate_btc(client, list_files)
    before = {"etf": _targets(client, "ETFs")["BTC"], "coin": _targets(client, "Crypto")["BTC"]}
    assert round(before["etf"] + before["coin"] + _targets(client, "Crypto")["ETH"], 3) == 100
    _save(client, csrf, [{"category": "Crypto", "ticker": "BTC", "target_pct": "50"}])
    assert _targets(client, "Crypto")["BTC"] == 50  # the coin row moved
    assert _targets(client, "ETFs")["BTC"] < before["etf"]  # the ETF row only rescaled around it
    total = _targets(client, "ETFs")["BTC"] + sum(_targets(client, "Crypto").values())
    assert round(total, 3) == 100  # both BTC rows are counted once each


def test_a_duplicated_ticker_gets_one_anchor_not_two(client, list_files):
    _seed_duplicate_btc(client, list_files)
    html = client.get("/to-invest").get_data(as_text=True)
    assert html.count('id="invest-item-BTC"') == 1
    assert html.count('id="invest-item-ETH"') == 1


def test_a_symbol_shared_by_two_instruments_gets_a_neutral_tag_with_links_not_a_duplicate_badge(
    client, list_files
):
    _seed_duplicate_btc(client, list_files)  # BTC the Schwab ETF (ETFs) and BTC the coin (Crypto)
    html = client.get("/to-invest").get_data(as_text=True)
    assert 'class="dup-badge"' not in html  # different instruments are not duplicates
    assert html.count('class="sym-tag"') == 2
    assert 'href="#invest-item-BTC--crypto">Crypto</a>' in html
    assert 'href="#invest-item-BTC">ETFs</a>' in html
    assert 'id="invest-item-BTC"' in html and 'id="invest-item-BTC--crypto"' in html


def test_the_same_instrument_in_two_categories_is_a_marked_duplicate_counted_once(
    client, list_files
):
    list_files["INVEST_LIST_FILE"].write_text(
        json.dumps(
            {
                "categories": [
                    {"name": "Stocks", "items": [{"ticker": "VOO", "holding": True}]},
                    {"name": "ETFs", "items": [{"ticker": "VOO", "holding": True}]},
                ]
            }
        )
    )
    list_files["HOLDINGS_AGGREGATE_FILE"].write_text(
        json.dumps(
            {
                "holdings": [
                    {
                        "ticker": "VOO",
                        "instrument_id": "VOO",
                        "asset_class": "ETFs",
                        "total_ending_value": 500,
                    }
                ]
            }
        )
    )
    csrf = _csrf(client, "/api/invest")
    client.post("/to-invest/sync-holdings", data={"csrf_token": csrf})
    html = client.get("/to-invest").get_data(as_text=True)
    assert html.count('class="dup-badge"') == 2 and "duplicate · also in" in html
    assert 'class="sym-tag"' not in html
    stocks, _ = _cards(client, "Stocks")
    etfs, _ = _cards(client, "ETFs")
    assert stocks["VOO"]["allocation_pct"] == "100" and "allocation_pct" not in etfs["VOO"]


def test_a_single_ticker_has_no_duplicate_badge(client, list_files):
    list_files["INVEST_LIST_FILE"].write_text(
        json.dumps(
            {"categories": [{"name": "Stocks", "items": [{"ticker": "AAA", "holding": False}]}]}
        )
    )
    html = client.get("/to-invest").get_data(as_text=True)
    assert 'class="dup-badge"' not in html


def test_sync_adds_the_missing_row_when_a_holding_spans_two_categories(client, list_files):
    list_files["INVEST_LIST_FILE"].write_text(
        json.dumps(
            {
                "categories": [
                    {"name": "Crypto", "items": [{"ticker": "BTC", "holding": True}]},
                    {"name": "ETFs", "items": []},
                ]
            }
        )
    )
    list_files["HOLDINGS_AGGREGATE_FILE"].write_text(
        json.dumps(
            {
                "holdings": [
                    {
                        "ticker": "BTC",
                        "description": "Grayscale Bitcoin Mini Trust ETF",
                        "asset_class": "ETFs",
                        "total_ending_value": 1000,
                        "accounts": [
                            {"asset_class": "ETFs", "ending_value": 250},
                            {"asset_class": "Crypto", "ending_value": 750},
                        ],
                    },
                    # a ticker held in one class only never gets a second row
                    {
                        "ticker": "VOO",
                        "asset_class": "ETFs",
                        "total_ending_value": 1000,
                        "accounts": [{"asset_class": "ETFs", "ending_value": 1000}],
                    },
                ]
            }
        )
    )
    csrf = _csrf(client, "/api/invest")
    reply = client.post(
        "/to-invest/sync-holdings", data={"csrf_token": csrf}, follow_redirects=True
    )
    assert "2 new tickers added" in reply.get_data(as_text=True)  # the BTC ETF row and VOO
    etfs, _ = _cards(client, "ETFs")
    crypto, _ = _cards(client, "Crypto")
    assert set(etfs) == {"BTC", "VOO"} and set(crypto) == {"BTC"}
    assert etfs["BTC"]["allocation_pct"] == "12.5" and crypto["BTC"]["allocation_pct"] == "37.5"
    assert (
        etfs["BTC"]["name"] == "Grayscale Bitcoin Mini Trust ETF" and etfs["BTC"]["holding"] is True
    )
    again = client.post(
        "/to-invest/sync-holdings", data={"csrf_token": csrf}, follow_redirects=True
    )
    assert "new tickers added" not in again.get_data(as_text=True)  # a second sync adds nothing


def test_adding_a_ticker_to_a_second_category_says_it_is_a_duplicate(client, list_files):
    list_files["INVEST_LIST_FILE"].write_text(
        json.dumps(
            {
                "categories": [
                    {"name": "Stocks", "items": [{"ticker": "AAA", "holding": False}]},
                    {"name": "ETFs", "items": []},
                ]
            }
        )
    )
    csrf = _csrf(client, "/api/invest")
    reply = client.post(
        "/to-invest/add-item",
        data={"csrf_token": csrf, "category": "ETFs", "item": "AAA"},
        follow_redirects=True,
    )
    html = reply.get_data(as_text=True)
    assert "&#34;AAA&#34; is also in Stocks" in html or '"AAA" is also in Stocks' in html
    assert [i["ticker"] for i in _cards(client, "ETFs")[0].values()] == ["AAA"]


def _sync_holdings(client, list_files, categories, holdings):
    list_files["INVEST_LIST_FILE"].write_text(json.dumps({"categories": categories}))
    list_files["HOLDINGS_AGGREGATE_FILE"].write_text(json.dumps({"holdings": holdings}))
    csrf = _csrf(client, "/api/invest")
    return client.post(
        "/to-invest/sync-holdings", data={"csrf_token": csrf}, follow_redirects=True
    ).get_data(as_text=True)


def test_a_fund_labelled_differently_by_two_custodians_is_not_duplicated(client, list_files):
    # VOO is ETFs at Schwab and Stocks at Fidelity: one fund, so one row (the real-data regression).
    html = _sync_holdings(
        client,
        list_files,
        [
            {"name": "ETFs", "items": [{"ticker": "VOO", "holding": True}]},
            {"name": "Stocks", "items": []},
        ],
        [
            {
                "ticker": "VOO",
                "asset_class": "ETFs",
                "total_ending_value": 1000,
                "accounts": [
                    {"asset_class": "ETFs", "ending_value": 600},
                    {"asset_class": "Stocks", "ending_value": 400},
                ],
            }
        ],
    )
    assert "new tickers added" not in html
    assert _cards(client, "Stocks")[1] == [] and list(_cards(client, "ETFs")[0]) == ["VOO"]
    assert _cards(client, "ETFs")[0]["VOO"]["allocation_pct"] == "100"  # the whole holding, once


def test_the_same_symbol_as_a_stock_and_a_coin_gets_a_row_for_each(client, list_files):
    # T is AT&T at Schwab and a small Binance coin.
    html = _sync_holdings(
        client,
        list_files,
        [
            {"name": "Stocks", "items": [{"ticker": "T", "holding": True}]},
            {"name": "Crypto", "items": []},
        ],
        [
            {
                "ticker": "T",
                "asset_class": "Stocks",
                "total_ending_value": 1000,
                "accounts": [
                    {"asset_class": "Stocks", "ending_value": 990},
                    {"asset_class": "Crypto", "ending_value": 10},
                ],
            }
        ],
    )
    assert "1 new tickers added" in html
    assert _cards(client, "Crypto")[0]["T"]["allocation_pct"] == "1"
    assert _cards(client, "Stocks")[0]["T"]["allocation_pct"] == "99"


def test_another_custodians_label_goes_to_the_stock_or_fund_row_not_nowhere(client, list_files):
    # BTC the ETF is held at Schwab (ETFs) and Fidelity (Stocks); the coin is at Binance.
    _sync_holdings(
        client,
        list_files,
        [
            {"name": "ETFs", "items": [{"ticker": "BTC", "holding": True}]},
            {"name": "Crypto", "items": [{"ticker": "BTC", "holding": True}]},
        ],
        [
            {
                "ticker": "BTC",
                "asset_class": "ETFs",
                "total_ending_value": 1000,
                "accounts": [
                    {"asset_class": "ETFs", "ending_value": 100},
                    {"asset_class": "Stocks", "ending_value": 100},
                    {"asset_class": "Crypto", "ending_value": 800},
                ],
            }
        ],
    )
    assert _cards(client, "ETFs")[0]["BTC"]["allocation_pct"] == "20"
    assert _cards(client, "Crypto")[0]["BTC"]["allocation_pct"] == "80"


T_EXPORT = {
    "holdings": [
        {  # AT&T and the Threshold coin are separate instruments in the export
            "ticker": "T",
            "instrument_id": "T",
            "asset_class": "Stocks",
            "description": "AT&T INC",
            "total_ending_value": 990,
        },
        {
            "ticker": "T",
            "instrument_id": "crypto:T",
            "asset_class": "Crypto",
            "total_ending_value": 10,
        },
    ]
}


def test_att_and_the_threshold_coin_are_two_rows_and_not_duplicates(client, list_files):
    html = _sync_holdings(
        client,
        list_files,
        [
            {"name": "Stocks", "items": [{"ticker": "T", "holding": True}]},
            {"name": "Crypto", "items": []},
        ],
        T_EXPORT["holdings"],
    )
    assert "1 new tickers added" in html  # the coin gets its own row, the stock keeps its own
    assert _cards(client, "Stocks")[0]["T"]["allocation_pct"] == "99"
    assert _cards(client, "Crypto")[0]["T"]["allocation_pct"] == "1"
    page = client.get("/to-invest").get_data(as_text=True)
    assert 'class="dup-badge"' not in page and page.count('class="sym-tag"') == 2


def test_a_stock_is_not_labelled_as_crypto_because_a_coin_shares_its_symbol(client, list_files):
    list_files["INVEST_CLASSIFICATIONS_FILE"].write_text(
        "symbol,cusip,sector,industry,sub_industry\nT,1,Communication Services,Telecom Services,\n"
    )
    _sync_holdings(
        client,
        list_files,
        [
            {"name": "Stocks", "items": [{"ticker": "T", "holding": True}]},
            {"name": "Crypto", "items": []},
        ],
        T_EXPORT["holdings"],
    )
    sectors, _ = _cards(client, "Sectors")
    industries, _ = _cards(client, "Industries")
    assert sectors["COMMUNICATION SERVICES"]["allocation_pct"] == "99"  # AT&T
    assert sectors["FINANCIALS"]["allocation_pct"] == "1"  # only the coin
    assert industries["TELECOM SERVICES"]["name"] == "T 99%"
    assert industries["CRYPTO"]["name"] == "T-USD 1%"


def test_tradility_sets_the_stock_target_for_t_and_the_coin_target_for_t_usd(client, list_files):
    _sync_holdings(
        client,
        list_files,
        [
            {"name": "Stocks", "items": [{"ticker": "T", "holding": True, "target_pct": "50"}]},
            {"name": "Crypto", "items": [{"ticker": "T", "holding": True, "target_pct": "50"}]},
        ],
        T_EXPORT["holdings"],
    )
    with client.session_transaction() as session:
        session["_csrf_token"] = "tok"
    client.environ_base["HTTP_X_CSRF_TOKEN"] = "tok"
    assert client.post("/api/tradility-targets/T-USD", json={"target_pct": "20"}).status_code == 200
    assert _targets(client, "Crypto")["T"] == 20 and _targets(client, "Stocks")["T"] == 80
    assert client.post("/api/tradility-targets/T", json={"target_pct": "70"}).status_code == 200
    assert _targets(client, "Stocks")["T"] == 70 and _targets(client, "Crypto")["T"] == 30
    rows = client.get("/api/tradility-targets").get_json()["targets"]
    assert rows["T"]["category"] == "Stocks" and rows["T-USD"]["category"] == "Crypto"


def test_a_coin_row_links_to_its_usd_pair_card_when_a_stock_owns_the_symbol(client, list_files):
    list_files["TRADILITY_ANALYSIS_FILE"].write_text(
        json.dumps(
            {
                "tickers": [
                    {"ticker": "T", "price_history": [{"date": "d", "close": 1}]},
                    {"ticker": "T-USD", "price_history": [{"date": "d", "close": 1}]},
                    {"ticker": "ETH", "price_history": [{"date": "d", "close": 1}]},
                ]
            }
        )
    )
    list_files["INVEST_LIST_FILE"].write_text(
        json.dumps(
            {
                "categories": [
                    {"name": "Stocks", "items": [{"ticker": "T", "holding": True}]},
                    {
                        "name": "Crypto",
                        "items": [
                            {"ticker": "T", "holding": True},
                            {"ticker": "ETH", "holding": True},
                        ],
                    },
                ]
            }
        )
    )
    html = client.get("/to-invest").get_data(as_text=True)
    assert "/to-tradility?ticker=T-USD" in html  # the coin's own card
    assert "/to-tradility?ticker=ETH" in html  # a coin nothing collides with keeps its plain symbol
    assert html.count('/to-tradility?ticker=T"') == 1  # AT&T's link is the plain symbol, once


def _portal(*groups):
    return [
        (
            name,
            [
                {
                    "name": n,
                    "display": d,
                    "url": "/",
                    "hostname": h,
                    "access_mode": "shared-mtls",
                    "icon": "x",
                }
                for n, d, h in cards
            ],
        )
        for name, cards in groups
    ]


def test_the_home_page_shows_one_tradility_card_and_the_service_stays_in_the_menu(
    client, monkeypatch
):
    groups = _portal(
        ("Clockwork", [("clockwork-to-tradility", "Tradility", "")]),
        (
            "Tradility",
            [
                (
                    "tradility-web",
                    "Tradility technical analysis and trading dashboard",
                    "tradility.clockwork.internal",
                )
            ],
        ),
        ("Other", [("auto-pass", "Auto Pass", "auto-pass.internal")]),
    )
    monkeypatch.setattr(web_app, "_load_portal_groups", lambda apply_labels=True: groups)
    html = client.get("/home").get_data(as_text=True)
    cards = re.findall(r'<span class="card-name">([^<]*)</span>', html)
    assert cards.count("Tradility") == 1  # Clockwork's own page card stays
    assert not any("trading dashboard" in c for c in cards)  # the standalone service's card is gone
    assert "Auto Pass" in cards  # other services are untouched
    assert (
        "Tradility technical analysis and trading dashboard" in html
    )  # still in the Services menu
    # the Services menu is fed by the same groups, not by the Home filter
    pinned = web_app._default_pins([("Tradility", [{"name": "tradility-web", "top_bar": True}])])
    assert pinned == {"tradility-web"}


def test_home_groups_drop_hidden_services_and_empty_groups_and_can_be_switched_off(monkeypatch):
    groups = _portal(
        ("Tradility", [("tradility-web", "T", "h")]), ("Other", [("a", "A", "h"), ("b", "B", "h")])
    )
    assert [g for g, _ in web_app._home_groups(groups, {"tradility-web"})] == ["Other"]
    assert [c["name"] for _, cs in web_app._home_groups(groups, {"a"}) for c in cs] == [
        "tradility-web",
        "b",
    ]
    monkeypatch.setenv("CLOCKWORK_HOME_HIDE_SERVICES", "")
    assert web_app._home_hidden_services() == set()  # an empty setting shows every card
    monkeypatch.delenv("CLOCKWORK_HOME_HIDE_SERVICES")
    assert web_app._home_hidden_services() == {"tradility-web"}


def test_to_eat_keeps_cuisine_and_place_and_links_a_map(client, list_files):
    csrf = _csrf(client, "/api/eat")
    response = client.post(
        "/api/eat/add-item",
        json={
            "category": "Restaurants",
            "title": "Pizzeria Bianco",
            "cuisine": "Pizza",
            "place": "Phoenix, AZ",
        },
        headers={"X-CSRF-Token": csrf},
    )
    assert response.status_code == 200
    item = response.get_json()["data"]["categories"][0]["items"][0]
    assert item["cuisine"] == "Pizza" and item["place"] == "Phoenix, AZ"
    html = client.get("/to-eat").get_data(as_text=True)
    assert "To Eat" in html and "google.com/maps/search" in html
    assert "Pizza" in html and "Phoenix, AZ" in html


def test_series_build_files_untracked_downloads_left_on_disk(client, tmp_path, monkeypatch):
    """A finished torrent removed from Transmission (files kept) must still be filed."""
    downloads = tmp_path / "downloads"
    pack = downloads / "Example.Show.S02.1080p"
    pack.mkdir(parents=True)
    (pack / "Example.Show.S02E01.mkv").write_bytes(b"video")
    (pack / "Example.Show.S02E02.mkv.part").write_bytes(b"partial")
    monkeypatch.setattr(web_app, "WATCH_DIR", tmp_path / "watch")
    monkeypatch.setattr(web_app, "_EXTRA_WATCH_DIRS", [downloads])
    monkeypatch.setattr(web_app, "_completed_local_torrents", lambda: [])

    response = client.post(
        "/api/series-build",
        json={"title": "Example Show", "year": 2020},
        headers={"X-CSRF-Token": _csrf(client, "/api/watch")},
    )

    assert response.get_json()["linked"] == []  # partial download blocks the whole pack
    (pack / "Example.Show.S02E02.mkv.part").unlink()
    response = client.post(
        "/api/series-build",
        json={"title": "Example Show", "year": 2020},
        headers={"X-CSRF-Token": _csrf(client, "/api/watch")},
    )
    assert response.get_json()["linked"] == [
        "shows/Example Show (2020)/Season 02/Example.Show.S02E01.mkv"
    ]


def test_series_build_survives_magneto_down_and_unreadable_dir(client, tmp_path, monkeypatch):
    def boom():
        raise RuntimeError("magneto down")

    monkeypatch.setattr(web_app, "WATCH_DIR", tmp_path / "watch")
    monkeypatch.setattr(web_app, "_EXTRA_WATCH_DIRS", [tmp_path / "missing"])
    monkeypatch.setattr(web_app, "_completed_local_torrents", boom)

    response = client.post(
        "/api/series-build",
        json={"title": "Example Show", "year": 2020},
        headers={"X-CSRF-Token": _csrf(client, "/api/watch")},
    )

    body = response.get_json()
    assert response.status_code == 200 and body["ok"] is True
    assert body["linked"] == [] and len(body["errors"]) == 1


def test_auto_file_completed_series_fills_existing_show_folders_only(tmp_path, monkeypatch):
    downloads = tmp_path / "downloads"
    library = tmp_path / "watch"
    (library / "shows" / "Joe Pickett (2021)" / "Season 01").mkdir(parents=True)
    pack = downloads / "Joe.Pickett.S02.PROPER.1080p.WEBRip.x265[eztv.re]"
    pack.mkdir(parents=True)
    episode = pack / "Joe.Pickett.S02E01.1080p.WEBRip.x265[eztv.re].mp4"
    episode.write_bytes(b"video")
    stranger = downloads / "Brand.New.Show.S01E01.mkv"
    stranger.write_bytes(b"video")
    monkeypatch.setattr(web_app, "WATCH_DIR", library)
    monkeypatch.setattr(web_app, "_EXTRA_WATCH_DIRS", [downloads])

    def boom():
        raise RuntimeError("magneto down")

    monkeypatch.setattr(web_app, "_completed_local_torrents", boom)

    first = web_app.auto_file_completed_downloads()
    second = web_app.auto_file_completed_downloads()

    target = library / "shows" / "Joe Pickett (2021)" / "Season 02" / episode.name
    assert target.resolve() == episode
    assert first["linked"] == [f"shows/Joe Pickett (2021)/Season 02/{episode.name}"]
    assert second["linked"] == []
    assert not (library / "shows" / "Brand New Show").exists()
    assert any("magneto status unavailable" in e for e in first["errors"])


def _orphan_setup(tmp_path, monkeypatch, torrents):
    downloads = tmp_path / "downloads"
    library = tmp_path / "watch"
    downloads.mkdir()
    library.mkdir()
    (library / "shows").mkdir()
    monkeypatch.setattr(web_app, "WATCH_DIR", library)
    monkeypatch.setattr(web_app, "_EXTRA_WATCH_DIRS", [downloads])
    monkeypatch.setattr(web_app, "_completed_local_torrents", lambda: torrents)
    monkeypatch.setattr(web_app, "_ORPHAN_SETTLE_SECONDS", 0)
    return downloads, library


def test_removed_movie_download_moves_into_the_library(tmp_path, monkeypatch):
    downloads, library = _orphan_setup(tmp_path, monkeypatch, [])
    movie = downloads / "Django Unchained 2012 1080p BluRay.mkv"
    movie.write_bytes(b"video" * 2000)
    folder = downloads / "Kill Bill (2003)"
    folder.mkdir()
    (folder / "Kill.Bill.2003.mp4").write_bytes(b"video" * 2000)

    first = web_app.auto_file_completed_downloads()
    second = web_app.auto_file_completed_downloads()

    assert first["moved"] == [movie.name, folder.name]
    assert (library / movie.name).is_file() and not movie.exists()
    assert (library / folder.name / "Kill.Bill.2003.mp4").is_file()
    assert second["moved"] == [] and first["errors"] == []


def test_orphan_mover_leaves_unsafe_downloads_alone(tmp_path, monkeypatch):
    seeding = "Still.Seeding.2001.mkv"
    downloads, library = _orphan_setup(tmp_path, monkeypatch, [{"name": seeding}])
    (downloads / seeding).write_bytes(b"video" * 2000)
    partial = downloads / "Partial.2002"
    partial.mkdir()
    (partial / "Partial.2002.mkv").write_bytes(b"video" * 2000)
    (partial / "Extra.mkv.part").write_bytes(b"x")
    sparse = downloads / "Sparse.2003.mkv"
    with sparse.open("wb") as handle:
        handle.truncate(8 * 1024 * 1024)
    (downloads / "Taken.2004.mkv").write_bytes(b"video" * 2000)
    (library / "Taken.2004.mkv").write_bytes(b"other")
    linked = downloads / "Linked.Show.S01E01.mkv"
    linked.write_bytes(b"video" * 2000)
    (library / "shows" / "episode.mkv").symlink_to(linked)
    (downloads / "notes.txt").write_text("not a video")

    result = web_app.auto_file_completed_downloads()

    assert result["moved"] == []
    assert sorted(result["skipped"])[:4] == [
        "Linked.Show.S01E01.mkv: the library already links to it",
        "Partial.2002: in progress",
        "Sparse.2003.mkv: has unwritten gaps",
        "Taken.2004.mkv: the library root already has this name",
    ]
    assert (downloads / seeding).exists() and (downloads / "notes.txt").exists()
    assert (library / "Taken.2004.mkv").read_bytes() == b"other"


def test_orphan_mover_waits_for_a_file_to_settle(tmp_path, monkeypatch):
    downloads, library = _orphan_setup(tmp_path, monkeypatch, [])
    monkeypatch.setattr(web_app, "_ORPHAN_SETTLE_SECONDS", 600)
    movie = downloads / "Fresh.2005.mkv"
    movie.write_bytes(b"video" * 2000)

    result = web_app.auto_file_completed_downloads()

    assert result["skipped"] == ["Fresh.2005.mkv: changed too recently"]
    assert movie.exists() and not (library / movie.name).exists()


def test_orphan_mover_does_nothing_without_torrent_status(tmp_path, monkeypatch):
    downloads, library = _orphan_setup(tmp_path, monkeypatch, [])

    def boom():
        raise RuntimeError("magneto down")

    monkeypatch.setattr(web_app, "_completed_local_torrents", boom)
    movie = downloads / "Unknown.2006.mkv"
    movie.write_bytes(b"video" * 2000)

    result = web_app.auto_file_completed_downloads()

    assert result["moved"] == [] and movie.exists()


def test_orphan_mover_skips_bad_dirs_and_reports_a_failed_move(tmp_path, monkeypatch):
    downloads, library = _orphan_setup(tmp_path, monkeypatch, [])
    monkeypatch.setattr(web_app, "_EXTRA_WATCH_DIRS", [library, tmp_path / "missing", downloads])
    (library / "Already.Here.2007.mkv").write_bytes(b"video" * 2000)
    movie = downloads / "Stuck.2008.mkv"
    movie.write_bytes(b"video" * 2000)

    def refuse(source, destination):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(web_app.os, "rename", refuse)

    result = web_app.auto_file_completed_downloads()

    assert result["moved"] == [] and movie.exists()
    assert "Stuck.2008.mkv: Permission denied" in result["errors"]
    assert any("missing" in error for error in result["errors"])
    assert not any("Already.Here" in message for message in result["skipped"])


def test_show_folder_title_splits_year():
    assert web_app._show_folder_title("Joe Pickett (2021)") == ("Joe Pickett", 2021)
    assert web_app._show_folder_title("No Year") == ("No Year", None)


@pytest.mark.parametrize(
    "title",
    [
        "",  # nothing to match on
        "Arrival (2016)",  # already watched
        "Dune (2021)",  # the list names another year
        "Heat (1995)",  # not listed
    ],
)
def test_library_playback_leaves_the_list_alone_when_no_open_movie_matches(list_files, title):
    listed = {
        "categories": [
            {
                "name": "Movies",
                "items": [
                    {"title": "Arrival", "watched": True},
                    {"title": "Dune", "year": "1984", "watched": False},
                ],
            },
            # A series sharing a film's name is never completed by watching the film.
            {"name": "TV Shows", "items": [{"title": "Heat", "watched": False}]},
        ]
    }
    list_files["WATCH_LIST_FILE"].write_text(json.dumps(listed))

    web_app._complete_watched_movie({"kind": "movie", "title": title})

    assert json.loads(list_files["WATCH_LIST_FILE"].read_text()) == listed
    assert not list_files["WATCH_LIST_HISTORY_FILE"].exists()

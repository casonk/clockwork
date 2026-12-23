# ruff: noqa: F811
"""Every Tradility route the shared page calls is served here, with the standalone app's protections."""

import re

import pytest

from tests.test_tradility_orders import api  # noqa: F401
from tests.test_web_lists import client, list_files, web_app  # noqa: F401
from tests.tradility_page import PAGE
from web import order_templates as ot
from web import tradility_orders as t

MUTATIONS = ("POST", "PUT", "PATCH", "DELETE")


@pytest.fixture
def trader(monkeypatch):
    seen = []

    def fake(method, path, body=None):
        seen.append((method, path, body))
        return 200, {"ok": True}

    monkeypatch.setattr(t, "call_trader", fake)
    return seen


def test_every_api_path_the_page_names_has_a_route():
    named = set(re.findall(r"/api/(?:tradility|finances)[A-Za-z0-9_/-]*", PAGE.read_text("utf-8")))
    adapter = web_app.app.url_map.bind("localhost")
    missing = set()
    for path in named:
        url = f"{path}x" if path.endswith("/") else path  # a trailing slash precedes a variable
        if not any(adapter.test(url, method) for method in ("GET", *MUTATIONS)):
            missing.add(path)
    assert named and not missing


@pytest.mark.parametrize(
    ("url", "upstream"),
    [
        ("/api/tradility-trade/session-vwap/aapl", "/session-vwap/AAPL"),
        ("/api/tradility-trade/options/aapl", "/options/AAPL"),
        ("/api/tradility-trade/ladders", "/ladders"),
    ],
)
def test_the_reads_are_forwarded_to_the_trader(api, trader, url, upstream):
    http, _ = api
    assert http.get(url).get_json() == {"ok": True}
    assert trader == [("GET", upstream, None)]


def test_a_bad_ticker_never_reaches_the_trader(api, trader):
    http, _ = api
    for kind in ("session-vwap", "options"):
        assert http.get(f"/api/tradility-trade/{kind}/a%3Fb").status_code == 404
    assert trader == []


def test_cancelling_a_ladder_forwards_the_typed_phrase_and_passes_a_refusal_through(
    api, monkeypatch
):
    http, _ = api
    seen = []

    def fake(method, path, body=None):
        seen.append((method, path, body))
        return 422, {"ok": False, "error": "type the phrase"}

    monkeypatch.setattr(t, "call_trader", fake)
    body = {"ladder_id": "abc", "phrase": "CANCEL LADDER abc"}
    response = http.post("/api/tradility-trade/batch/cancel", json=body)
    assert response.status_code == 422 and response.get_json()["error"] == "type the phrase"
    assert seen == [("POST", "/batch/cancel", body)]


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Origin": "http://localhost"},
        {"Referer": "http://localhost/to-tradility"},
        {"Sec-Fetch-Site": "same-origin"},
        {"X-CSRF-Token": "wrong", "Origin": "http://localhost"},
    ],
)
def test_no_tradility_mutation_is_accepted_without_the_csrf_token(api, trader, headers):
    http, _ = api
    del http.environ_base["HTTP_X_CSRF_TOKEN"]
    checked = 0
    for rule in web_app.app.url_map.iter_rules():
        if not rule.rule.startswith("/api/tradility-"):
            continue
        url = re.sub(r"<[^>]+>", "x", rule.rule)
        for method in rule.methods.intersection(MUTATIONS):
            checked += 1
            response = http.open(url, method=method, json={}, headers=headers)
            assert response.status_code == 403, (method, url)
    assert checked >= 10 and trader == []


def test_a_dollar_sized_rung_is_kept_like_the_standalone_apps():
    template = {"name": "Dollars", "side": "buy", "rungs": [{"dollars": 100, "offset_pct": -1}]}
    assert ot.clean(template)["rungs"] == [{"dollars": 100.0, "offset_pct": -1.0}]
    template["rungs"][0]["quantity"] = 1
    with pytest.raises(ValueError, match="not both"):
        ot.clean(template)
    template["rungs"] = [{"dollars": 0, "offset_pct": -1}]
    with pytest.raises(ValueError, match="dollars must be positive"):
        ot.clean(template)

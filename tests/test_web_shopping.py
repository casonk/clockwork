"""Tests for shopping: matching helpers, intake sync, AI workflows, and HTTP routes."""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from datetime import date, timedelta
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest

# ---------------------------------------------------------------------------
# Load the web app module (unique name to avoid collision with grocery tests)
# ---------------------------------------------------------------------------

_WEB_DIR = Path(__file__).resolve().parent.parent / "web"
sys.path.insert(0, str(_WEB_DIR))
_APP_PATH = _WEB_DIR / "app.py"
_SPEC = spec_from_file_location("clockwork_web_app_shopping", _APP_PATH)
assert _SPEC is not None and _SPEC.loader is not None
os.environ["CLOCKWORK_WEB_AUTOGENERATE_CRON"] = "0"
web_app = module_from_spec(_SPEC)
# Register before exec so Flask can resolve the template directory via __file__
sys.modules["clockwork_web_app_shopping"] = web_app
_SPEC.loader.exec_module(web_app)

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def shopping_file(tmp_path, monkeypatch):
    """Redirect SHOPPING_FILE to a temp path and return it."""
    p = tmp_path / "shopping.json"
    monkeypatch.setattr(web_app, "SHOPPING_FILE", p)
    return p


@pytest.fixture()
def shopping_rules_file(tmp_path, monkeypatch):
    """Redirect SHOPPING_RULES_FILE to a temp path and return it."""
    p = tmp_path / "shopping-rules.json"
    monkeypatch.setattr(web_app, "SHOPPING_RULES_FILE", p)
    return p


@pytest.fixture()
def sample_shopping_data():
    """Minimal shopping data structure using 'owned' key."""
    return {
        "categories": [
            {
                "name": "Clothes",
                "items": [
                    {"name": "T-Shirt", "owned": False},
                    {"name": "Jeans", "owned": False},
                    {"name": "Jacket", "owned": True},
                ],
            },
            {
                "name": "Home",
                "items": [
                    {"name": "Toilet Paper", "owned": False},
                    {"name": "Detergent", "owned": False},
                ],
            },
            {
                "name": "Recreation",
                "items": [
                    {"name": "Water Bottle", "owned": False},
                    {"name": "Backpack", "owned": False},
                ],
            },
        ]
    }


@pytest.fixture()
def populated_shopping(shopping_file, sample_shopping_data):
    """Write sample_shopping_data to the redirected shopping file and return its path."""
    shopping_file.write_text(json.dumps(sample_shopping_data))
    return shopping_file


@pytest.fixture()
def shopping_intake_db(tmp_path):
    """Create a minimal intake SQLite DB with clothing/home/recreation receipts."""
    db_path = tmp_path / "shopping_intake.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("""
        CREATE TABLE receipts (
            filename TEXT PRIMARY KEY,
            scan_date TEXT,
            merchant TEXT,
            category TEXT,
            items_json TEXT
        )
    """)
    items = [
        {"description": "LEVI 501 JEANS", "amount": 59.99, "quantity": 1, "unit_price": None},
        {
            "description": "CHARMIN ULTRA TP 12PK",
            "amount": 9.99,
            "quantity": 1,
            "unit_price": None,
        },
        {"description": "HYDRO FLASK 32OZ", "amount": 44.95, "quantity": 1, "unit_price": None},
        {"description": "DUCT TAPE HEAVY DUTY", "amount": 4.99, "quantity": 1, "unit_price": None},
    ]
    # Dated relative to today so it always falls inside the rolling default
    # window used by the routes (_ai_generate_shopping_rules defaults to
    # today-60d). A fixed date silently ages out of that window and turns
    # these tests red on a calendar boundary rather than on a code change.
    recent = (date.today() - timedelta(days=5)).isoformat()
    conn.execute(
        "INSERT INTO receipts VALUES (?, ?, ?, ?, ?)",
        (
            f"{recent.replace('-', '')}_1200.jpg",
            recent,
            "target",
            "clothing/retail",
            json.dumps(items),
        ),
    )
    # Old receipt outside the default 30-day window
    old_items = [
        {"description": "ADIDAS SNEAKER", "amount": 89.99, "quantity": 1, "unit_price": None}
    ]
    conn.execute(
        "INSERT INTO receipts VALUES (?, ?, ?, ?, ?)",
        ("20260101_1200.jpg", "2026-01-01", "foot locker", "clothing/shoes", json.dumps(old_items)),
    )
    conn.commit()
    conn.close()
    return db_path


@pytest.fixture()
def client(populated_shopping, shopping_rules_file, monkeypatch):
    """Flask test client with shopping/rules files redirected to temp paths.

    Ollama availability is stubbed False so GET /shopping never makes a real
    network call; individual tests that exercise AI routes override this.
    """
    monkeypatch.setattr(web_app, "INTAKE_DB", Path("/nonexistent/intake.db"))
    monkeypatch.setattr(web_app, "_ollama_available", lambda: False)
    web_app.app.config["TESTING"] = True
    web_app.app.config["SECRET_KEY"] = "test-secret"
    return web_app.app.test_client()


# ---------------------------------------------------------------------------
# _item_matches_desc with _SHOPPING_ALIASES
# ---------------------------------------------------------------------------


def test_item_matches_desc_shopping_alias_brand():
    # "Jeans" should match via alias "levi"
    assert web_app._item_matches_desc("Jeans", "LEVI 501 JEANS", web_app._SHOPPING_ALIASES) is True


def test_item_matches_desc_shopping_water_bottle_alias():
    assert (
        web_app._item_matches_desc("Water Bottle", "HYDRO FLASK 32OZ", web_app._SHOPPING_ALIASES)
        is True
    )


def test_item_matches_desc_shopping_toilet_paper_alias():
    assert (
        web_app._item_matches_desc(
            "Toilet Paper", "CHARMIN ULTRA TP 12PK", web_app._SHOPPING_ALIASES
        )
        is True
    )


def test_item_matches_desc_shopping_sneakers_alias():
    assert (
        web_app._item_matches_desc("Sneakers", "ADIDAS ULTRABOOST", web_app._SHOPPING_ALIASES)
        is True
    )


def test_item_matches_desc_shopping_no_match():
    assert (
        web_app._item_matches_desc("T-Shirt", "DUCT TAPE HEAVY DUTY", web_app._SHOPPING_ALIASES)
        is False
    )


def test_item_matches_desc_default_aliases_unchanged():
    # Default None should still use grocery aliases
    assert web_app._item_matches_desc("Beer", "BUD LIGHT 18PK") is True
    assert web_app._item_matches_desc("Beer", "BUD LIGHT 18PK", None) is True


# ---------------------------------------------------------------------------
# load_shopping_rules / save_shopping_rules
# ---------------------------------------------------------------------------


def test_load_shopping_rules_returns_empty_when_missing(shopping_rules_file):
    assert not shopping_rules_file.exists()
    result = web_app.load_shopping_rules()
    assert result == {"aliases": {}, "types": {}}


def test_load_shopping_rules_reads_existing(shopping_rules_file):
    shopping_rules_file.write_text(json.dumps({"aliases": {"Jeans": ["levi"]}, "types": {}}))
    result = web_app.load_shopping_rules()
    assert result["aliases"]["Jeans"] == ["levi"]


def test_save_shopping_rules_writes_json(shopping_rules_file):
    web_app.save_shopping_rules({"aliases": {"Sneakers": ["nike"]}, "types": {}})
    saved = json.loads(shopping_rules_file.read_text())
    assert saved["aliases"]["Sneakers"] == ["nike"]


def test_load_shopping_rules_tolerates_corrupt_file(shopping_rules_file):
    shopping_rules_file.write_text("not json {{")
    result = web_app.load_shopping_rules()
    assert result == {"aliases": {}, "types": {}}


# ---------------------------------------------------------------------------
# _sync_shopping_from_intake
# ---------------------------------------------------------------------------


def test_sync_shopping_marks_matching_items_owned(sample_shopping_data, shopping_intake_db):
    count, marked = web_app._sync_shopping_from_intake(
        shopping_intake_db, sample_shopping_data, since="2026-05-01"
    )
    names = [m.split(": ", 1)[1] for m in marked]
    assert "Jeans" in names
    assert "Toilet Paper" in names
    assert "Water Bottle" in names
    # Jacket was already owned — should not appear
    assert "Jacket" not in names


def test_sync_shopping_skips_already_owned(sample_shopping_data, shopping_intake_db):
    web_app._sync_shopping_from_intake(shopping_intake_db, sample_shopping_data, since="2026-05-01")
    jacket = next(
        i for c in sample_shopping_data["categories"] for i in c["items"] if i["name"] == "Jacket"
    )
    assert jacket["owned"] is True


def test_sync_shopping_does_not_mark_unrelated_item(sample_shopping_data, shopping_intake_db):
    web_app._sync_shopping_from_intake(shopping_intake_db, sample_shopping_data, since="2026-05-01")
    backpack = next(
        i for c in sample_shopping_data["categories"] for i in c["items"] if i["name"] == "Backpack"
    )
    assert backpack["owned"] is False


def test_sync_shopping_returns_zero_when_db_missing(sample_shopping_data, tmp_path):
    absent = tmp_path / "no.db"
    count, marked = web_app._sync_shopping_from_intake(absent, sample_shopping_data)
    assert count == 0
    assert marked == []


def test_sync_shopping_respects_since_date(sample_shopping_data, shopping_intake_db):
    # "ADIDAS SNEAKER" receipt is from 2026-01-01; within a wide window it matches Sneakers
    # But our sample_shopping_data doesn't have Sneakers, so test against Jeans from recent receipt
    count_narrow, _ = web_app._sync_shopping_from_intake(
        shopping_intake_db, sample_shopping_data, since="2026-06-01"
    )
    assert count_narrow >= 1  # at least the recent receipt matched something


def test_sync_shopping_uses_ai_rules(sample_shopping_data, shopping_intake_db, shopping_rules_file):
    # Add an AI rule that maps "duct tape" → Backpack (artificial, just tests the plumbing)
    shopping_rules_file.write_text(
        json.dumps({"aliases": {"Backpack": ["duct tape"]}, "types": {}})
    )
    conn = sqlite3.connect(str(shopping_intake_db))
    conn.execute(
        "INSERT INTO receipts VALUES (?, ?, ?, ?, ?)",
        (
            "20260607_0000.jpg",
            "2026-06-07",
            "home depot",
            "home/hardware",
            json.dumps(
                [{"description": "DUCT TAPE 2PK", "amount": 8.0, "quantity": 1, "unit_price": None}]
            ),
        ),
    )
    conn.commit()
    conn.close()
    count, marked = web_app._sync_shopping_from_intake(
        shopping_intake_db, sample_shopping_data, since="2026-06-01"
    )
    names = [m.split(": ", 1)[1] for m in marked]
    assert "Backpack" in names


def test_get_shopping_offers_wanted_only_filter(client, shopping_file):
    items = [i for c in json.loads(shopping_file.read_text())["categories"] for i in c["items"]]
    wanted = sum(not i["owned"] for i in items)
    resp = client.get("/shopping")
    assert f"Wanted only ({wanted})".encode() in resp.data
    assert resp.data.count(b'data-needed="true"') == wanted
    assert resp.data.count(b'data-needed="false"') == len(items) - wanted


def test_list_history_stays_out_of_the_checkout():
    config = _WEB_DIR.parent / "config"
    names = [name for name in vars(web_app) if name.endswith("_HISTORY_FILE")]
    assert "SHOPPING_HISTORY_FILE" in names
    assert [n for n in names if getattr(web_app, n).is_relative_to(config)] == []


# ---------------------------------------------------------------------------
# _ai_categorize_shopping
# ---------------------------------------------------------------------------

_TYPES = {
    "T-Shirt": "Tops",
    "Jeans": "Bottoms",
    "Jacket": "Outerwear",
    "Toilet Paper": "Bath",
    "Detergent": "Cleaning",
    "Water Bottle": "Fitness",
    "Backpack": "Sports",
}


def _categorize_reply(data, types=_TYPES, moves=None):
    """A model reply that keeps each item where it is unless *moves* names a category."""
    return json.dumps(
        {
            "items": [
                {
                    "name": item["name"],
                    "category": (moves or {}).get(item["name"], category["name"]),
                    "type": types[item["name"]],
                }
                for category in data["categories"]
                for item in category["items"]
                if item["name"] in types
            ]
        }
    )


def _stub_model(monkeypatch, reply):
    monkeypatch.setattr(web_app, "_ollama_generate", lambda *a, **kw: reply)


def _items(data):
    return {i["name"]: (c["name"], i.get("type")) for c in data["categories"] for i in c["items"]}


def test_ai_categorize_shopping_applies_types(sample_shopping_data, monkeypatch):
    _stub_model(monkeypatch, _categorize_reply(sample_shopping_data))
    changes, unresolved, _ = web_app._ai_categorize_shopping(sample_shopping_data)
    items = _items(sample_shopping_data)
    assert items["T-Shirt"] == ("Clothes", "Tops")
    assert items["Toilet Paper"][1] == "Bath"
    assert (len(changes), unresolved) == (7, [])


def test_ai_categorize_shopping_moves_an_unsorted_item(sample_shopping_data, monkeypatch):
    reply = _categorize_reply(sample_shopping_data, moves={"Backpack": "Clothes"})
    _stub_model(monkeypatch, reply)
    web_app._ai_categorize_shopping(sample_shopping_data)
    assert _items(sample_shopping_data)["Backpack"] == ("Clothes", "Sports")


def test_ai_categorize_shopping_skips_already_typed(sample_shopping_data, monkeypatch):
    sample_shopping_data["categories"][0]["items"][0]["type"] = "Tops"
    reply = _categorize_reply(sample_shopping_data, {**_TYPES, "T-Shirt": "Electronics"})
    _stub_model(monkeypatch, reply)
    changes, _, _ = web_app._ai_categorize_shopping(sample_shopping_data)
    assert len(changes) == 6
    assert _items(sample_shopping_data)["T-Shirt"][1] == "Tops"


def test_ai_categorize_shopping_replace_retypes_without_moving(sample_shopping_data, monkeypatch):
    sample_shopping_data["categories"][0]["items"][0]["type"] = "commuting"
    reply = _categorize_reply(sample_shopping_data, moves={"T-Shirt": "Home"})
    _stub_model(monkeypatch, reply)

    changes, _, _ = web_app._ai_categorize_shopping(sample_shopping_data, replace_existing=True)

    assert len(changes) == 7
    assert _items(sample_shopping_data)["T-Shirt"] == ("Clothes", "Tops")


def test_ai_categorize_shopping_offers_the_owners_own_types(sample_shopping_data, monkeypatch):
    sample_shopping_data["categories"][0]["items"][0]["type"] = "commuting"
    offered = []

    def reply(prompt, **kw):
        offered.extend(kw["schema"]["properties"]["items"]["items"]["properties"]["type"]["enum"])
        return _categorize_reply(sample_shopping_data)

    monkeypatch.setattr(web_app, "_ollama_generate", reply)
    web_app._ai_categorize_shopping(sample_shopping_data)
    assert {"commuting", "Personal Care", "Sports"} <= set(offered)


def test_ai_categorize_shopping_answers_same_name_per_category(monkeypatch):
    data = {
        "categories": [
            {"name": "Skis", "items": [{"name": "Helmet", "owned": False}]},
            {"name": "Later", "items": [{"name": "Helmet", "owned": False, "type": "commuting"}]},
        ]
    }
    prompts = []

    def reply(prompt, **kw):
        prompts.append(prompt)
        return json.dumps(
            {
                "items": [
                    {"name": "Helmet", "category": "Skis", "type": "Sports"},
                    {"name": "Helmet", "category": "Later", "type": "commuting"},
                ]
            }
        )

    monkeypatch.setattr(web_app, "_ollama_generate", reply)
    web_app._ai_categorize_shopping(data, replace_existing=True)
    assert [c["items"][0]["type"] for c in data["categories"]] == ["Sports", "commuting"]
    assert "- Helmet (currently in Later, subcategory commuting)" in prompts[0]


def test_ai_categorize_shopping_returns_nothing_when_all_typed(sample_shopping_data, monkeypatch):
    for cat in sample_shopping_data["categories"]:
        for item in cat["items"]:
            item["type"] = "Tops"
    called = []
    monkeypatch.setattr(web_app, "_ollama_generate", lambda *a, **kw: called.append(1) or "{}")
    changes, unresolved, _ = web_app._ai_categorize_shopping(sample_shopping_data)
    assert (changes, unresolved, called) == ([], [], [])


def test_ai_categorize_shopping_raises_on_bad_json(sample_shopping_data, monkeypatch):
    _stub_model(monkeypatch, "not json at all")
    with pytest.raises((ValueError, json.JSONDecodeError)):
        web_app._ai_categorize_shopping(sample_shopping_data)


def test_ai_categorize_shopping_raises_on_missing_items_key(sample_shopping_data, monkeypatch):
    _stub_model(monkeypatch, '{"wrong_key": {}}')
    with pytest.raises(ValueError):
        web_app._ai_categorize_shopping(sample_shopping_data)


# ---------------------------------------------------------------------------
# _ai_generate_shopping_rules
# ---------------------------------------------------------------------------

_RULES_RESPONSE = json.dumps(
    {"aliases": {"Jeans": ["levi", "denim"], "Water Bottle": ["hydro flask"]}}
)


def test_ai_generate_shopping_rules_saves_aliases(
    sample_shopping_data, shopping_intake_db, shopping_rules_file, monkeypatch
):
    monkeypatch.setattr(web_app, "_ollama_generate", lambda *a, **kw: _RULES_RESPONSE)
    added, model = web_app._ai_generate_shopping_rules(
        sample_shopping_data, shopping_intake_db, since="2026-01-01"
    )
    assert added >= 2
    rules = web_app.load_shopping_rules()
    assert "levi" in rules["aliases"]["Jeans"]
    assert "hydro flask" in rules["aliases"]["Water Bottle"]


def test_ai_generate_shopping_rules_merges_with_existing(
    sample_shopping_data, shopping_intake_db, shopping_rules_file, monkeypatch
):
    shopping_rules_file.write_text(json.dumps({"aliases": {"Jeans": ["wrangler"]}, "types": {}}))
    monkeypatch.setattr(web_app, "_ollama_generate", lambda *a, **kw: _RULES_RESPONSE)
    web_app._ai_generate_shopping_rules(
        sample_shopping_data, shopping_intake_db, since="2026-01-01"
    )
    rules = web_app.load_shopping_rules()
    assert "wrangler" in rules["aliases"]["Jeans"]
    assert "levi" in rules["aliases"]["Jeans"]


def test_ai_generate_shopping_rules_deduplicates_tokens(
    sample_shopping_data, shopping_intake_db, shopping_rules_file, monkeypatch
):
    shopping_rules_file.write_text(
        json.dumps({"aliases": {"Jeans": ["levi", "denim"]}, "types": {}})
    )
    monkeypatch.setattr(web_app, "_ollama_generate", lambda *a, **kw: _RULES_RESPONSE)
    web_app._ai_generate_shopping_rules(
        sample_shopping_data, shopping_intake_db, since="2026-01-01"
    )
    rules = web_app.load_shopping_rules()
    assert rules["aliases"]["Jeans"].count("levi") == 1
    assert rules["aliases"]["Jeans"].count("denim") == 1


def test_ai_generate_shopping_rules_returns_zero_on_empty_db(
    sample_shopping_data, tmp_path, shopping_rules_file, monkeypatch
):
    db = tmp_path / "empty.db"
    conn = sqlite3.connect(str(db))
    conn.execute(
        "CREATE TABLE receipts (filename TEXT, scan_date TEXT, merchant TEXT, category TEXT, items_json TEXT)"
    )
    conn.commit()
    conn.close()
    called = []
    monkeypatch.setattr(web_app, "_ollama_generate", lambda *a, **kw: called.append(1) or "{}")
    added, _ = web_app._ai_generate_shopping_rules(sample_shopping_data, db, since="2026-01-01")
    assert added == 0
    assert called == []


def test_ai_generate_shopping_rules_raises_on_bad_response(
    sample_shopping_data, shopping_intake_db, shopping_rules_file, monkeypatch
):
    monkeypatch.setattr(web_app, "_ollama_generate", lambda *a, **kw: '{"no_aliases_key": {}}')
    with pytest.raises(ValueError):
        web_app._ai_generate_shopping_rules(
            sample_shopping_data, shopping_intake_db, since="2026-01-01"
        )


# ---------------------------------------------------------------------------
# HTTP routes — basic CRUD
# ---------------------------------------------------------------------------


def test_get_shopping_renders_ok(client):
    resp = client.get("/shopping")
    assert resp.status_code == 200
    assert b"Shopping" in resp.data


def test_get_shopping_shows_items(client):
    resp = client.get("/shopping")
    assert b"T-Shirt" in resp.data
    assert b"Toilet Paper" in resp.data
    assert b"Water Bottle" in resp.data
    assert b'data-list-groups="shopping"' in resp.data
    assert b'<details class="category"' in resp.data
    assert b'<details class="subcategory" data-type="Uncategorized"' in resp.data
    assert b"All categories" in resp.data
    assert b"All subcategories" in resp.data
    assert b'data-lookup-kind="shopping"' in resp.data
    assert b'data-lookup-query="T-Shirt"' in resp.data
    assert b"list-lookups.js" in resp.data
    assert b"list-mutations.js" in resp.data
    assert b'data-list-mutation="toggle-item"' in resp.data


def test_list_lookup_endpoint_returns_adapter_candidates(client, monkeypatch):
    class Lookups:
        region = "us"

        def lookup(self, kind, query, region):
            assert (kind, query, region) == ("shopping", "Desk lamp", "us")
            return (
                [
                    {
                        "title": "A useful lamp",
                        "url": "https://www.example.test/lamp",
                        "source": "Example",
                        "kind": "result",
                    }
                ],
                None,
                False,
            )

    monkeypatch.setattr(web_app, "_LIST_LOOKUPS", Lookups())
    response = client.get("/api/list-lookup/shopping?q=Desk+lamp")

    assert response.status_code == 200
    assert response.get_json() == {
        "ok": True,
        "kind": "shopping",
        "query": "Desk lamp",
        "region": "us",
        "default_region": "us",
        "candidates": [
            {
                "title": "A useful lamp",
                "url": "https://www.example.test/lamp",
                "source": "Example",
                "kind": "result",
            }
        ],
        "cached": False,
        "error": None,
    }


def test_list_lookup_endpoint_rejects_invalid_requests(client):
    assert client.get("/api/list-lookup/unknown?q=thing").status_code == 400
    assert client.get("/api/list-lookup/shopping").status_code == 400
    assert client.get(f"/api/list-lookup/shopping?q={'x' * 201}").status_code == 400
    assert client.get("/api/list-lookup/shopping?q=thing&region=mars").status_code == 400


def test_list_lookup_endpoint_accepts_a_region(client, monkeypatch):
    lookups = web_app.list_lookup.AutomaticListLookup(network_enabled=False)
    monkeypatch.setattr(web_app, "_LIST_LOOKUPS", lookups)

    payload = client.get("/api/list-lookup/shopping?q=lamp&region=jp").get_json()

    assert (payload["region"], payload["default_region"]) == ("jp", "us")
    assert payload["candidates"][0]["source"] == "Amazon.co.jp"


def test_shopping_category_views_group_by_type(sample_shopping_data):
    sample_shopping_data["categories"][0]["items"][0]["type"] = "Tops"
    sample_shopping_data["categories"][0]["items"][2]["type"] = "Tops"
    views = web_app._list_category_views(sample_shopping_data, "owned")
    assert [group["name"] for group in views[0]["groups"]] == ["Tops", "Uncategorized"]
    assert [item["name"] for item in views[0]["groups"][0]["items"]] == ["T-Shirt", "Jacket"]


def test_add_shopping_category(client, shopping_file):
    resp = client.post(
        "/shopping/add-category",
        data={"category": "Electronics"},
        headers={"Origin": "http://localhost"},
    )
    assert resp.status_code == 302
    data = json.loads(shopping_file.read_text())
    assert any(c["name"] == "Electronics" for c in data["categories"])


def test_add_shopping_category_duplicate_flashes_error(client):
    resp = client.post(
        "/shopping/add-category",
        data={"category": "Clothes"},
        headers={"Origin": "http://localhost"},
        follow_redirects=True,
    )
    assert b"already exists" in resp.data


def test_add_shopping_item(client, shopping_file):
    resp = client.post(
        "/shopping/add-item",
        data={"category": "Clothes", "item": "Boots"},
        headers={"Origin": "http://localhost"},
    )
    assert resp.status_code == 302
    data = json.loads(shopping_file.read_text())
    clothes = next(c for c in data["categories"] if c["name"] == "Clothes")
    assert any(i["name"] == "Boots" for i in clothes["items"])


def test_toggle_shopping_item_flips_owned(client, shopping_file):
    client.post(
        "/shopping/toggle-item",
        data={"category": "Clothes", "item": "T-Shirt"},
        headers={"Origin": "http://localhost"},
    )
    data = json.loads(shopping_file.read_text())
    clothes = next(c for c in data["categories"] if c["name"] == "Clothes")
    tshirt = next(i for i in clothes["items"] if i["name"] == "T-Shirt")
    assert tshirt["owned"] is True


def test_organize_shopping_item_moves_category_and_preserves_owned(
    client, shopping_file, tmp_path, monkeypatch
):
    history = tmp_path / "shopping-history.jsonl"
    monkeypatch.setattr(web_app, "SHOPPING_HISTORY_FILE", history)
    response = client.post(
        "/shopping/organize-item",
        data={
            "category": "Clothes",
            "item": "Jacket",
            "target_category": "Home",
            "type": "Outerwear",
        },
        headers={"Origin": "http://localhost"},
        follow_redirects=True,
    )
    updated = web_app.load_shopping()
    assert not any(item["name"] == "Jacket" for item in updated["categories"][0]["items"])
    moved = next(item for item in updated["categories"][1]["items"] if item["name"] == "Jacket")
    assert moved["owned"] is True
    assert moved["type"] == "Outerwear"
    assert b'data-type="Outerwear"' in response.data
    assert json.loads(history.read_text().splitlines()[-1])["action"] == "organize"


def test_organize_shopping_item_can_clear_subcategory(client, shopping_file, tmp_path, monkeypatch):
    monkeypatch.setattr(web_app, "SHOPPING_HISTORY_FILE", tmp_path / "history.jsonl")
    data = json.loads(shopping_file.read_text())
    data["categories"][0]["items"][0]["type"] = "Tops"
    shopping_file.write_text(json.dumps(data))
    client.post(
        "/shopping/organize-item",
        data={"category": "Clothes", "item": "T-Shirt", "target_category": "Clothes", "type": ""},
        headers={"Origin": "http://localhost"},
    )
    assert "type" not in web_app.load_shopping()["categories"][0]["items"][0]


def test_organize_shopping_item_creates_category_and_subcategory(
    client, shopping_file, tmp_path, monkeypatch
):
    monkeypatch.setattr(web_app, "SHOPPING_HISTORY_FILE", tmp_path / "history.jsonl")
    response = client.post(
        "/shopping/organize-item",
        data={
            "category": "Clothes",
            "item": "Jacket",
            "target_category": "__new__",
            "new_category": "Travel",
            "type": "__new__",
            "new_type": "Packing",
        },
        headers={"Origin": "http://localhost"},
        follow_redirects=True,
    )
    data = web_app.load_shopping()
    travel = next(category for category in data["categories"] if category["name"] == "Travel")
    assert travel["items"][0]["name"] == "Jacket"
    assert travel["items"][0]["owned"] is True
    assert travel["items"][0]["type"] == "Packing"
    assert b'data-type="Packing"' in response.data


def test_delete_shopping_item(client, shopping_file):
    client.post(
        "/shopping/delete-item",
        data={"category": "Clothes", "item": "T-Shirt"},
        headers={"Origin": "http://localhost"},
    )
    data = json.loads(shopping_file.read_text())
    clothes = next(c for c in data["categories"] if c["name"] == "Clothes")
    assert not any(i["name"] == "T-Shirt" for i in clothes["items"])


def test_delete_shopping_category(client, shopping_file):
    client.post(
        "/shopping/delete-category",
        data={"category": "Recreation"},
        headers={"Origin": "http://localhost"},
    )
    data = json.loads(shopping_file.read_text())
    assert not any(c["name"] == "Recreation" for c in data["categories"])


def test_reset_shopping_marks_all_not_owned(client, shopping_file):
    client.post(
        "/shopping/reset",
        headers={"Origin": "http://localhost"},
    )
    data = json.loads(shopping_file.read_text())
    all_items = [i for c in data["categories"] for i in c["items"]]
    assert all(not i.get("owned", False) for i in all_items)


# ---------------------------------------------------------------------------
# HTTP routes — sync-intake
# ---------------------------------------------------------------------------


def test_sync_shopping_intake_route_marks_items(
    client, shopping_file, shopping_intake_db, monkeypatch
):
    monkeypatch.setattr(web_app, "INTAKE_DB", shopping_intake_db)
    resp = client.post(
        "/shopping/sync-intake",
        data={"since": "2026-05-01"},
        headers={"Origin": "http://localhost"},
        follow_redirects=True,
    )
    assert resp.status_code == 200
    data = json.loads(shopping_file.read_text())
    clothes = next(c for c in data["categories"] if c["name"] == "Clothes")
    jeans = next(i for i in clothes["items"] if i["name"] == "Jeans")
    assert jeans["owned"] is True
    assert b"owned" in resp.data or b"Marked" in resp.data


def test_sync_shopping_intake_route_missing_db(client, monkeypatch, tmp_path):
    monkeypatch.setattr(web_app, "INTAKE_DB", tmp_path / "absent.db")
    resp = client.post(
        "/shopping/sync-intake",
        headers={"Origin": "http://localhost"},
        follow_redirects=True,
    )
    assert b"not found" in resp.data or b"error" in resp.data.lower()


def test_sync_shopping_intake_route_no_matches_flashes_info(
    client, shopping_file, monkeypatch, tmp_path
):
    db = tmp_path / "empty.db"
    conn = sqlite3.connect(str(db))
    conn.execute(
        "CREATE TABLE receipts (filename TEXT, scan_date TEXT, merchant TEXT, category TEXT, items_json TEXT)"
    )
    conn.execute(
        "INSERT INTO receipts VALUES (?, ?, ?, ?, ?)",
        (
            "x.jpg",
            "2026-06-01",
            "store",
            "misc",
            json.dumps([{"description": "MYSTERY ITEM XYZ", "amount": 5}]),
        ),
    )
    conn.commit()
    conn.close()
    monkeypatch.setattr(web_app, "INTAKE_DB", db)
    resp = client.post(
        "/shopping/sync-intake",
        data={"since": "2026-05-01"},
        headers={"Origin": "http://localhost"},
        follow_redirects=True,
    )
    assert b"No new matches" in resp.data


# ---------------------------------------------------------------------------
# HTTP routes — ai-categorize
# ---------------------------------------------------------------------------


def test_ai_categorize_shopping_route_applies_types(client, shopping_file, monkeypatch):
    monkeypatch.setattr(web_app, "_ollama_available", lambda: True)
    _stub_model(monkeypatch, _categorize_reply(json.loads(shopping_file.read_text())))
    resp = client.post(
        "/shopping/ai-categorize",
        headers={"Origin": "http://localhost"},
        follow_redirects=True,
    )
    assert resp.status_code == 200
    data = json.loads(shopping_file.read_text())
    clothes = next(c for c in data["categories"] if c["name"] == "Clothes")
    tshirt = next(i for i in clothes["items"] if i["name"] == "T-Shirt")
    assert tshirt.get("type") == "Tops"
    assert "T-Shirt → Clothes / Tops".encode() in resp.data
    assert web_app._read_history(web_app.SHOPPING_HISTORY_FILE)[0]["action"] == "organize"


def test_ai_categorize_shopping_route_can_replace_existing_types(
    client, shopping_file, monkeypatch
):
    data = json.loads(shopping_file.read_text())
    data["categories"][0]["items"][0]["type"] = "commuting"
    shopping_file.write_text(json.dumps(data))
    monkeypatch.setattr(web_app, "_ollama_available", lambda: True)
    _stub_model(monkeypatch, _categorize_reply(data))

    resp = client.post(
        "/shopping/ai-categorize",
        data={"scope": "all"},
        headers={"Origin": "http://localhost"},
        follow_redirects=True,
    )

    saved = json.loads(shopping_file.read_text())
    tshirt = next(i for i in saved["categories"][0]["items"] if i["name"] == "T-Shirt")
    assert tshirt["type"] == "Tops"
    assert b"Categorized 7 items" in resp.data


def test_ai_categorize_shopping_route_ollama_down(client, monkeypatch):
    monkeypatch.setattr(web_app, "_ollama_available", lambda: False)
    resp = client.post(
        "/shopping/ai-categorize",
        headers={"Origin": "http://localhost"},
        follow_redirects=True,
    )
    assert b"not reachable" in resp.data or b"Ollama" in resp.data


def test_ai_categorize_shopping_route_llm_error(client, monkeypatch):
    monkeypatch.setattr(web_app, "_ollama_available", lambda: True)
    monkeypatch.setattr(
        web_app,
        "_ollama_generate",
        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("timeout")),
    )
    resp = client.post(
        "/shopping/ai-categorize",
        headers={"Origin": "http://localhost"},
        follow_redirects=True,
    )
    assert b"failed" in resp.data or b"error" in resp.data.lower()


# ---------------------------------------------------------------------------
# HTTP routes — ai-rules
# ---------------------------------------------------------------------------


def test_ai_rules_shopping_route_saves_aliases(
    client, shopping_rules_file, shopping_intake_db, monkeypatch
):
    monkeypatch.setattr(web_app, "_ollama_available", lambda: True)
    monkeypatch.setattr(web_app, "INTAKE_DB", shopping_intake_db)
    monkeypatch.setattr(web_app, "_ollama_generate", lambda *a, **kw: _RULES_RESPONSE)
    resp = client.post(
        "/shopping/ai-rules",
        headers={"Origin": "http://localhost"},
        follow_redirects=True,
    )
    assert resp.status_code == 200
    rules = web_app.load_shopping_rules()
    assert "levi" in rules["aliases"].get("Jeans", [])
    assert b"token" in resp.data or b"alias" in resp.data.lower() or b"Added" in resp.data


def test_ai_rules_shopping_route_ollama_down(client, monkeypatch):
    monkeypatch.setattr(web_app, "_ollama_available", lambda: False)
    resp = client.post(
        "/shopping/ai-rules",
        headers={"Origin": "http://localhost"},
        follow_redirects=True,
    )
    assert b"Ollama" in resp.data or b"not reachable" in resp.data


def test_ai_rules_shopping_route_missing_db(client, monkeypatch, tmp_path):
    monkeypatch.setattr(web_app, "_ollama_available", lambda: True)
    monkeypatch.setattr(web_app, "INTAKE_DB", tmp_path / "absent.db")
    resp = client.post(
        "/shopping/ai-rules",
        headers={"Origin": "http://localhost"},
        follow_redirects=True,
    )
    assert b"not found" in resp.data or b"Intake" in resp.data


def test_ai_rules_shopping_route_llm_error(
    client, shopping_intake_db, shopping_rules_file, monkeypatch
):
    monkeypatch.setattr(web_app, "_ollama_available", lambda: True)
    monkeypatch.setattr(web_app, "INTAKE_DB", shopping_intake_db)
    monkeypatch.setattr(
        web_app,
        "_ollama_generate",
        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("model error")),
    )
    resp = client.post(
        "/shopping/ai-rules",
        headers={"Origin": "http://localhost"},
        follow_redirects=True,
    )
    assert b"failed" in resp.data or b"error" in resp.data.lower()


# ---------------------------------------------------------------------------
# GET /shopping template vars
# ---------------------------------------------------------------------------


def test_get_shopping_passes_rules_count(client, shopping_rules_file, monkeypatch):
    shopping_rules_file.write_text(
        json.dumps({"aliases": {"Jeans": ["levi", "denim"], "Sneakers": ["nike"]}, "types": {}})
    )
    monkeypatch.setattr(web_app, "_ollama_available", lambda: False)
    resp = client.get("/shopping")
    assert b"3 AI rules" in resp.data


def test_get_shopping_shows_type_badge_after_categorize(client, shopping_file, monkeypatch):
    data = json.loads(shopping_file.read_text())
    data["categories"][0]["items"][0]["type"] = "Tops"
    shopping_file.write_text(json.dumps(data))
    resp = client.get("/shopping")
    assert b"Tops" in resp.data
    assert b"type-Tops" in resp.data


def test_get_shopping_offers_missing_and_all_categorization_scopes(client, monkeypatch):
    monkeypatch.setattr(web_app, "_ollama_available", lambda: True)
    resp = client.get("/shopping")

    assert b'name="scope" value="missing"' in resp.data
    assert b"Categorize missing" in resp.data
    assert b'name="scope" value="all"' in resp.data
    assert b"Recategorize all" in resp.data
    assert b"Existing subcategories may be replaced" in resp.data


def test_get_shopping_shows_owned_count(client):
    resp = client.get("/shopping")
    # Jacket is owned=True in sample_shopping_data — "1 / 7 owned" or similar
    assert b"owned" in resp.data

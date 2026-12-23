"""The shared top bar's navigation document and its publication for other services."""

import json
import re
from pathlib import Path

from web import site_chrome, themes_admin

ROOT = Path(__file__).resolve().parents[1]


def template_links() -> dict[str, list[str]]:
    """The paths in each menu of the server-rendered top bar (web/templates/_site_nav.html), by group."""
    from web import app as web_app

    with web_app.app.test_request_context("/home"):
        html = web_app.render_template("_site_nav.html", **web_app._inject_site_navigation())
    out = {}
    for label, body in re.findall(
        r"<summary>[^<]*<span[^>]*>([^<]*)</span>.*?</summary>(.*?)</details>", html, re.S
    ):
        out[label] = re.findall(r'<a href="(/[^"]*)"', body)
    return out


def test_menus_match_the_server_rendered_navigation():
    links = template_links()
    assert [p for _, _, p in site_chrome.LISTS_MENU] == links["Lists"]
    assert [p for _, _, p in site_chrome.MEDIA_MENU] == links["Media"]
    system = [p for _, _, p in site_chrome.SYSTEM_MENU]
    assert system == links["System"][: len(system)]


def test_build_nav_makes_absolute_links_and_flags_services():
    groups = [
        {
            "label": "Pinned",
            "services": [
                {
                    "name": "sample",
                    "display": "Sample App",
                    "icon": "💼",
                    "url": "https://sample.example/",
                }
            ],
        },
        {
            "label": "Infrastructure",
            "services": [{"name": "x", "display": "Local", "icon": "", "url": "/local"}],
        },
        {
            "label": "Monitoring",
            "services": [{"name": "m", "display": "Metrics", "url": "https://metrics.example"}],
        },
    ]
    nav = site_chrome.build_nav("https://clock.example", groups)

    assert nav["home"]["url"] == "https://clock.example/home"
    assert [i["label"] for i in nav["items"]] == [
        "Lists",
        "Media",
        "Search",
        "System",
        "Operations",
        "Apps",
        "Pins",
    ]
    tab = next(i for i in nav["items"] if i["label"] == "Search")
    assert tab["url"].endswith("/search") and "menu" not in tab  # a direct link, not a menu
    lists = next(i for i in nav["items"] if i["label"] == "Lists")
    assert lists["menu"][0]["url"] == "https://clock.example/groceries"
    system = next(i for i in nav["items"] if i["label"] == "System")["menu"]
    assert system[0] == {"label": "Clockwork", "icon": "⏰", "url": "https://clock.example/"}
    apps = next(i for i in nav["items"] if i["label"] == "Apps")["menu"]
    assert {"section": "Infrastructure"} in apps
    pins = next(i for i in nav["items"] if i["label"] == "Pins")["menu"]
    assert {"section": "Pinned"} in pins
    sample = next(e for e in pins if e.get("label") == "Sample App")
    assert sample["service"] is True and sample["url"] == "https://sample.example/"
    local = next(e for e in apps if e.get("label") == "Local")
    assert local["url"] == "https://clock.example/local"
    operations = next(i for i in nav["items"] if i["label"] == "Operations")["menu"]
    assert {"section": "Monitoring"} in operations
    assert next(e for e in operations if e.get("label") == "Metrics")["service"] is True


def test_publish_writes_both_files_once_and_skips_a_missing_directory(tmp_path, monkeypatch):
    # publish() prefers the developer's own rendered themes; the test is about the vendored files.
    monkeypatch.setattr(themes_admin, "asset", lambda name: None)
    nav = site_chrome.build_nav("https://clock.example", [])
    assert site_chrome.publish(nav, tmp_path / "absent") is False

    assert site_chrome.publish(nav, tmp_path) is True
    assert json.loads((tmp_path / "nav.json").read_text())["home"]["label"] == "Home"
    assert (tmp_path / "chrome.js").read_text() == site_chrome.CHROME_SCRIPT.read_text()
    for name in ("theme.css", "theme.js"):
        assert (tmp_path / name).read_text() == site_chrome.PUBLISHED_FILES[name].read_text()
    assert site_chrome.publish(nav, tmp_path) is False  # unchanged


def test_api_site_nav_serves_the_document():
    from web import app as web_app

    response = web_app.app.test_client().get("/api/site-nav")
    body = response.get_json()

    assert response.status_code == 200
    assert body["home"]["url"].endswith("/home")
    assert [i["label"] for i in body["items"]] == [
        "Lists",
        "Media",
        "Search",
        "System",
        "Operations",
        "Apps",
        "Pins",
    ]


def test_vendored_chrome_script_matches_traction_control():
    source = ROOT.parent / "traction-control" / "themes" / "portfolio-chrome.js"
    if source.is_file():
        assert site_chrome.CHROME_SCRIPT.read_text() == source.read_text()


def test_publish_everywhere_writes_the_nav_to_the_store_and_the_files_only_to_the_caddy_dir(
    tmp_path, monkeypatch
):
    caddy = tmp_path / "caddy"
    caddy.mkdir()
    store = tmp_path / "store"
    (store / "_shared").mkdir(parents=True)
    monkeypatch.setattr(site_chrome, "DEFAULT_CHROME_DIR", caddy)
    monkeypatch.setenv("PORTFOLIO_STORE", str(store))
    nav = site_chrome.build_nav("https://clock.example", [])

    assert site_chrome.publish_everywhere(nav) is True
    assert (caddy / "chrome.js").is_file() and (caddy / "nav.json").is_file()
    assert (store / "_shared" / "nav.json").is_file()
    assert not (store / "_shared" / "chrome.js").exists()  # traction-control publishes those
    assert site_chrome.publish_everywhere(nav) is False


def test_publish_everywhere_does_nothing_when_no_target_exists(tmp_path, monkeypatch):
    monkeypatch.setattr(site_chrome, "DEFAULT_CHROME_DIR", tmp_path / "absent")
    monkeypatch.setenv("PORTFOLIO_STORE", str(tmp_path / "no-store"))
    assert site_chrome.chrome_dirs() == []
    assert site_chrome.publish_everywhere(site_chrome.build_nav("https://c.example", [])) is False


def test_every_list_and_media_page_in_the_nav_has_a_home_card():
    """A page added to the top bar's Lists or Media menu must also get a Home card (Tradility
    once had a nav entry but no card)."""
    from web import app as web_app

    with web_app.app.test_request_context("/home"):
        groups = dict(web_app._load_portal_groups())
    urls = {card["url"] for card in groups["Clockwork"]}
    for _, _, path in (*site_chrome.LISTS_MENU, *site_chrome.MEDIA_MENU):
        assert path in urls, f"{path} is in the top bar but has no Home card"


def test_the_search_tab_is_in_the_server_rendered_bar_and_marks_its_page():
    from web import app as web_app

    client = web_app.app.test_client()
    here = client.get("/search").get_data(as_text=True)
    assert 'class="cw-site-nav__direct" href="/search" aria-current="page"' in here
    elsewhere = client.get("/home").get_data(as_text=True)
    assert 'class="cw-site-nav__direct" href="/search" >' in elsewhere


def test_phone_bar_uses_short_names_unless_you_renamed_the_item():
    nav = site_chrome.build_nav("https://clock.example", [])
    short = {i["label"]: i.get("mobile", i["label"]) for i in nav["items"]}
    assert list(short.values()) == ["Lists", "Media", "Find", "Sys", "Ops", "Apps", "Pins"]
    renamed = site_chrome.site_menus({"nav:system": {"name": "Admin"}})
    assert "mobile" not in renamed["system"]

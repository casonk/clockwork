from __future__ import annotations

import io
import urllib.error
import urllib.parse

import pytest

from web import list_lookup


class _Response(io.BytesIO):
    pass


def test_duckduckgo_adapter_keeps_only_approved_provider_pages():
    html = """
    <a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fwww.walmart.com%2Fip%2F123">Useful Blender</a>
    <a class="result__a" href="https://example.test/blender">Wrong domain</a>
    """
    seen = []

    def open_request(request, timeout):
        seen.append((request, timeout))
        return _Response(html.encode())

    adapter = list_lookup.DuckDuckGoLookupAdapter(opener=open_request, min_interval=0)
    results = adapter.lookup("shopping", "blender")

    assert [(item.title, item.source) for item in results] == [("Useful Blender", "Walmart")]
    assert results[0].url == "https://www.walmart.com/ip/123"
    assert urllib.parse.parse_qs(seen[0][0].data.decode())["q"] == [
        "blender (site:amazon.com OR site:walmart.com OR site:target.com OR site:ebay.com OR site:bestbuy.com)"
    ]


def test_search_links_cover_each_initial_domain_without_network():
    lookup = list_lookup.AutomaticListLookup(network_enabled=False)

    results, error, cached = lookup.lookup("groceries", "green beans")

    assert not error
    assert not cached
    assert [item["source"] for item in results] == ["Walmart", "Kroger", "Instacart"]
    assert all(item["kind"] == "search" for item in results)
    assert "green+beans" in results[0]["url"]


@pytest.mark.parametrize(
    ("kind", "sources"),
    [
        ("shopping", ["Amazon", "Walmart", "Target"]),
        ("groceries", ["Walmart", "Kroger", "Instacart"]),
        ("movies", ["TMDB", "IMDb", "JustWatch"]),
        ("music", ["Spotify", "Apple Music", "Bandcamp"]),
    ],
)
def test_each_list_kind_has_provider_adapters(kind, sources):
    lookup = list_lookup.AutomaticListLookup(network_enabled=False)

    results, _, _ = lookup.lookup(kind, "Example title")

    assert [result["source"] for result in results] == sources


def test_lookup_caches_results_and_provider_failure():
    class Broken:
        calls = 0

        def lookup(self, kind, query):
            self.calls += 1
            raise OSError("provider blocked")

    broken = Broken()
    lookup = list_lookup.AutomaticListLookup(web_adapter=broken)

    first, error, first_cached = lookup.lookup("shopping", "desk lamp")
    second, second_error, second_cached = lookup.lookup("shopping", " Desk   Lamp ")

    assert broken.calls == 1
    assert first == second
    assert error == second_error == "provider blocked"
    assert not first_cached
    assert second_cached
    assert first[0]["title"] == "Search Amazon"


def test_throttled_web_adapter_pauses_later_queries(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(list_lookup.time, "monotonic", lambda: now[0])

    def throttled(request, timeout):
        raise urllib.error.HTTPError(
            request.full_url,
            429,
            "slow down",
            {"Retry-After": "120"},
            None,
        )

    adapter = list_lookup.DuckDuckGoLookupAdapter(opener=throttled, min_interval=0)
    with pytest.raises(urllib.error.HTTPError):
        adapter.lookup("shopping", "lamp")
    with pytest.raises(RuntimeError, match="temporarily paused"):
        adapter.lookup("shopping", "chair")

    now[0] += 121
    with pytest.raises(urllib.error.HTTPError):
        adapter.lookup("shopping", "chair")


def test_lookup_rejects_unknown_kind_and_empty_query():
    lookup = list_lookup.AutomaticListLookup(network_enabled=False)
    with pytest.raises(ValueError):
        lookup.lookup("unknown", "thing")
    with pytest.raises(ValueError):
        lookup.lookup("shopping", "  ")

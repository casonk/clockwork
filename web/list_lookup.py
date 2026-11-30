"""Automatic, read-only online lookup adapters for Clockwork lists."""

from __future__ import annotations

import html
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import asdict, dataclass
from html.parser import HTMLParser


@dataclass(frozen=True)
class LookupCandidate:
    title: str
    url: str
    source: str
    kind: str = "result"

    def as_dict(self) -> dict[str, str]:
        return asdict(self)


@dataclass(frozen=True)
class LookupDomain:
    name: str
    domain: str
    search_url: str
    # Parsed results must also start with this path, for sites that put the country there.
    path_prefix: str = ""


_DOMAINS: dict[str, tuple[LookupDomain, ...]] = {
    "shopping": (
        LookupDomain("Amazon", "amazon.com", "https://www.amazon.com/s?k={query}"),
        LookupDomain("Walmart", "walmart.com", "https://www.walmart.com/search?q={query}"),
        LookupDomain("Target", "target.com", "https://www.target.com/s?searchTerm={query}"),
        LookupDomain("eBay", "ebay.com", "https://www.ebay.com/sch/i.html?_nkw={query}"),
        LookupDomain(
            "Best Buy", "bestbuy.com", "https://www.bestbuy.com/site/searchpage.jsp?st={query}"
        ),
    ),
    "groceries": (
        LookupDomain("Walmart", "walmart.com", "https://www.walmart.com/search?q={query}"),
        LookupDomain("Kroger", "kroger.com", "https://www.kroger.com/search?query={query}"),
        LookupDomain("Instacart", "instacart.com", "https://www.instacart.com/store/s?k={query}"),
        LookupDomain("Target", "target.com", "https://www.target.com/s?searchTerm={query}"),
    ),
    "movies": (
        LookupDomain("TMDB", "themoviedb.org", "https://www.themoviedb.org/search?query={query}"),
        LookupDomain("IMDb", "imdb.com", "https://www.imdb.com/find/?q={query}"),
        LookupDomain("JustWatch", "justwatch.com", "https://www.justwatch.com/us/search?q={query}"),
    ),
    "music": (
        LookupDomain("Spotify", "open.spotify.com", "https://open.spotify.com/search/{path_query}"),
        LookupDomain(
            "Apple Music", "music.apple.com", "https://music.apple.com/us/search?term={query}"
        ),
        LookupDomain("Bandcamp", "bandcamp.com", "https://bandcamp.com/search?q={query}"),
        LookupDomain(
            "YouTube", "youtube.com", "https://www.youtube.com/results?search_query={query}"
        ),
    ),
}

_AMAZON_JP = "https://www.amazon.co.jp/s?k={query}"
_RAKUTEN = LookupDomain(
    "Rakuten", "rakuten.co.jp", "https://search.rakuten.co.jp/search/mall/{path_query}/"
)

_JP_DOMAINS: dict[str, tuple[LookupDomain, ...]] = {
    "shopping": (
        LookupDomain("Amazon.co.jp", "amazon.co.jp", _AMAZON_JP),
        _RAKUTEN,
        LookupDomain(
            "Yahoo! Shopping",
            "shopping.yahoo.co.jp",
            "https://shopping.yahoo.co.jp/search?p={query}",
        ),
        LookupDomain("Yodobashi", "yodobashi.com", "https://www.yodobashi.com/?word={query}"),
    ),
    "groceries": (
        LookupDomain("Amazon.co.jp", "amazon.co.jp", _AMAZON_JP + "&i=food-beverage"),
        LookupDomain("LOHACO", "lohaco.yahoo.co.jp", "https://lohaco.yahoo.co.jp/search?p={query}"),
        _RAKUTEN,
    ),
    "movies": (
        _DOMAINS["movies"][0],
        _DOMAINS["movies"][1],
        LookupDomain(
            "JustWatch",
            "justwatch.com",
            "https://www.justwatch.com/jp/%E6%A4%9C%E7%B4%A2?q={query}",
            path_prefix="/jp/",
        ),
    ),
    "music": (
        _DOMAINS["music"][0],
        LookupDomain(
            "Apple Music",
            "music.apple.com",
            "https://music.apple.com/jp/search?term={query}",
            path_prefix="/jp/",
        ),
        *_DOMAINS["music"][2:],
    ),
}

DEFAULT_REGION = "us"
_REGIONS: dict[str, dict[str, tuple[LookupDomain, ...]]] = {"us": _DOMAINS, "jp": _JP_DOMAINS}
# DuckDuckGo's result locale; the US request is left as it was.
_SEARCH_LOCALES = {"jp": "jp-jp"}


def supported_kinds() -> tuple[str, ...]:
    return tuple(_DOMAINS)


def supported_regions() -> tuple[str, ...]:
    return tuple(_REGIONS)


def normalize_region(region: str | None, default: str = DEFAULT_REGION) -> str:
    code = (region or "").strip().casefold() or default
    if code not in _REGIONS:
        raise ValueError(f"Unsupported lookup region: {code}")
    return code


def _host_matches(hostname: str, domain: str) -> bool:
    hostname = hostname.casefold().removeprefix("www.")
    domain = domain.casefold().removeprefix("www.")
    return hostname == domain or hostname.endswith(f".{domain}")


def _source_for_url(url: str, domains: tuple[LookupDomain, ...]) -> str | None:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return None
    for domain in domains:
        if _host_matches(parsed.hostname, domain.domain) and parsed.path.startswith(
            domain.path_prefix
        ):
            return domain.name
    return None


def _decode_result_url(href: str) -> str | None:
    href = html.unescape(href).strip()
    if href.startswith("//"):
        href = "https:" + href
    elif href.startswith("/"):
        href = urllib.parse.urljoin("https://html.duckduckgo.com/html/", href)
    parsed = urllib.parse.urlsplit(href)
    if parsed.hostname and parsed.hostname.endswith("duckduckgo.com"):
        target = urllib.parse.parse_qs(parsed.query).get("uddg", [None])[0]
        return urllib.parse.unquote(target) if target else None
    return href or None


class _DuckDuckGoResultsParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.results: list[tuple[str, str]] = []
        self._href: str | None = None
        self._text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "a":
            return
        values = dict(attrs)
        classes = set((values.get("class") or "").split())
        if "result__a" in classes and values.get("href"):
            self._href = values["href"]
            self._text = []

    def handle_data(self, data: str) -> None:
        if self._href:
            self._text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._href:
            title = " ".join("".join(self._text).split())
            if title:
                self.results.append((self._href, title))
            self._href = None
            self._text = []


class DuckDuckGoLookupAdapter:
    """Find domain-approved pages through one paced web-search request."""

    endpoint = "https://html.duckduckgo.com/html/"

    def __init__(
        self,
        *,
        opener: Callable[..., object] = urllib.request.urlopen,
        min_interval: float = 1.0,
        timeout: float = 10.0,
    ) -> None:
        self._opener = opener
        self._min_interval = min_interval
        self._timeout = timeout
        self._lock = threading.Lock()
        self._last_request = 0.0
        self._paused_until = 0.0

    def lookup(
        self, kind: str, query: str, limit: int = 4, region: str = DEFAULT_REGION
    ) -> list[LookupCandidate]:
        domains = _REGIONS[region][kind]
        site_scope = " OR ".join(f"site:{domain.domain}" for domain in domains)
        request_query = f"{query} ({site_scope})"
        form = {"q": request_query}
        if region in _SEARCH_LOCALES:
            form["kl"] = _SEARCH_LOCALES[region]
        request = urllib.request.Request(
            self.endpoint,
            data=urllib.parse.urlencode(form).encode(),
            headers={
                "User-Agent": "Mozilla/5.0 (compatible; Clockwork list lookup)",
                "Accept": "text/html",
            },
        )
        with self._lock:
            if time.monotonic() < self._paused_until:
                raise RuntimeError("Web lookup is temporarily paused after provider throttling.")
            remaining = self._min_interval - (time.monotonic() - self._last_request)
            if remaining > 0:
                time.sleep(remaining)
            try:
                with self._opener(request, timeout=self._timeout) as response:
                    raw = response.read()
            except urllib.error.HTTPError as exc:
                if exc.code in {429, 503}:
                    try:
                        retry_after = int(exc.headers.get("Retry-After", "300"))
                    except (TypeError, ValueError):
                        retry_after = 300
                    self._paused_until = time.monotonic() + min(max(retry_after, 60), 3600)
                raise
            finally:
                self._last_request = time.monotonic()

        parser = _DuckDuckGoResultsParser()
        parser.feed(raw.decode("utf-8", errors="replace"))
        candidates: list[LookupCandidate] = []
        seen: set[str] = set()
        for href, title in parser.results:
            url = _decode_result_url(href)
            if not url or url in seen:
                continue
            source = _source_for_url(url, domains)
            if not source:
                continue
            seen.add(url)
            candidates.append(LookupCandidate(title=title, url=url, source=source))
            if len(candidates) >= limit:
                break
        return candidates


class ProviderSearchLinkAdapter:
    """Stable provider searches used alongside or in place of parsed results."""

    def lookup(
        self, kind: str, query: str, limit: int = 3, region: str = DEFAULT_REGION
    ) -> list[LookupCandidate]:
        encoded = urllib.parse.quote_plus(query)
        path_encoded = urllib.parse.quote(query, safe="")
        return [
            LookupCandidate(
                title=f"Search {domain.name}",
                url=domain.search_url.format(query=encoded, path_query=path_encoded),
                source=domain.name,
                kind="search",
            )
            for domain in _REGIONS[region][kind][:limit]
        ]


class AutomaticListLookup:
    """Run lookup adapters behind a bounded in-memory TTL cache."""

    def __init__(
        self,
        *,
        network_enabled: bool = True,
        cache_seconds: float = 21_600,
        web_adapter: DuckDuckGoLookupAdapter | None = None,
        link_adapter: ProviderSearchLinkAdapter | None = None,
        region: str = DEFAULT_REGION,
    ) -> None:
        self.region = normalize_region(region)
        self.network_enabled = network_enabled
        self.cache_seconds = cache_seconds
        self.web_adapter = web_adapter or DuckDuckGoLookupAdapter()
        self.link_adapter = link_adapter or ProviderSearchLinkAdapter()
        self._cache: dict[tuple[str, str, str], tuple[float, list[dict[str, str]], str | None]] = {}
        self._lock = threading.Lock()

    def lookup(
        self, kind: str, query: str, region: str | None = None
    ) -> tuple[list[dict[str, str]], str | None, bool]:
        region = normalize_region(region, self.region)
        if kind not in _DOMAINS:
            raise ValueError(f"Unsupported lookup kind: {kind}")
        normalized = " ".join(query.split())
        if not normalized:
            raise ValueError("A lookup query is required")
        key = (region, kind, normalized.casefold())
        now = time.monotonic()
        with self._lock:
            cached = self._cache.get(key)
            cache_seconds = (
                min(self.cache_seconds, 300) if cached and cached[2] else self.cache_seconds
            )
            if cached and now - cached[0] < cache_seconds:
                return cached[1], cached[2], True

        error = None
        candidates: list[LookupCandidate] = []
        if self.network_enabled:
            try:
                candidates = self.web_adapter.lookup(kind, normalized, region=region)
            except Exception as exc:  # Provider failure must not remove stable searches.
                error = str(exc)
        candidates.extend(self.link_adapter.lookup(kind, normalized, region=region))
        payload = [candidate.as_dict() for candidate in candidates]
        with self._lock:
            self._cache[key] = (now, payload, error)
            if len(self._cache) > 512:
                oldest = min(self._cache, key=lambda candidate_key: self._cache[candidate_key][0])
                self._cache.pop(oldest, None)
        return payload, error, False

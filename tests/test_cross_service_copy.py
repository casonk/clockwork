"""Copying a playlist from one service to another: matched by name, approved before adding."""

# Fixtures are reused from test_web_lists and test_spotify.
# ruff: noqa: F811, F401

from __future__ import annotations

import re

import pytest

from tests.test_spotify import ALBUM, TRACK, _entry, _two_playlists, _youtube_account
from tests.test_web_lists import _csrf, client, list_files, web_app
from web import providers, spotify_api

SONG = "spotify:track:" + TRACK
OTHER = "spotify:track:" + ALBUM


def _video(video_id, title, channel="Band"):
    return {
        "video_id": video_id,
        "title": title,
        "channel": channel,
        "url": f"https://www.youtube.com/watch?v={video_id}",
    }


@pytest.fixture()
def services(client, list_files, tmp_path, monkeypatch):
    """A Spotify account with two songs and a YouTube account with an empty destination."""
    items = {ALBUM: [_entry("track", TRACK, "Band – Song"), _entry("track", ALBUM, "Band – Gone")]}
    _two_playlists(monkeypatch, tmp_path, items)
    youtube = _youtube_account(tmp_path, "Me")
    api = web_app.youtube_api
    monkeypatch.setattr(api, "settings_list_from_env", lambda: [youtube])
    monkeypatch.setattr(
        api,
        "owned_playlists",
        lambda _s: [{"id": "PLdestination", "title": "Mix", "privacy": "private"}],
    )
    there: list[dict] = []
    monkeypatch.setattr(api, "playlist_videos", lambda _s, _k: there)
    searched: list[str] = []

    def search(_settings, query, limit=3):
        searched.append(query)
        if "Gone" in query:
            return [_video("wrong000001", "Something else entirely", "Nobody")]
        return [_video("right000001", "Band - Song (Official Video)")]

    monkeypatch.setattr(api, "search_videos", search)
    added: list[tuple[str, str]] = []
    monkeypatch.setattr(
        api, "add_video_to_playlist_id", lambda _s, pid, vid: added.append((pid, vid))
    )
    web_app._CROSS_COPIES.clear()
    token = _csrf(client, "/api/listen")

    def preview(**form):
        data = {
            "csrf_token": token,
            "source": "spotify",
            "playlist": ALBUM,
            "mode": "all",
            "dest": "youtube-me|PLdestination",
            **form,
        }
        return client.post("/to-listen/playlist/copy", data=data)

    def confirm(page, **picks):
        found = re.search(r'name="preview" value="([^"]+)"', page)
        data = {"csrf_token": token, "preview": found.group(1) if found else "", **picks}
        return client.post("/to-listen/playlist/copy/confirm", data=data, follow_redirects=True)

    return type(
        "Services",
        (),
        {"preview": staticmethod(preview), "confirm": staticmethod(confirm),
         "searched": searched, "added": added, "there": there},
    )  # fmt: skip


def test_the_preview_offers_matches_and_adds_nothing(services):
    response = services.preview()

    page = response.get_data(as_text=True)
    assert response.status_code == 200
    assert services.searched == ["Band Song", "Band Gone"]
    assert "Band - Song (Official Video)" in page and "Something else entirely" in page
    assert page.count("close match") == 1
    # Nothing is chosen for the viewer: every row starts on "skip".
    assert len(re.findall(r'value="" checked', page)) == 2
    assert not re.search(r'value="(right|wrong)000001"[^>]*checked', page)
    assert services.added == []


def test_only_the_approved_matches_are_added(services, list_files):
    page = services.preview().get_data(as_text=True)

    result = services.confirm(page, pick_0="right000001", pick_1="").get_data(as_text=True)

    assert services.added == [("PLdestination", "right000001")]
    assert "1 item copied" in result
    assert "copy-playlist" in list_files["LISTEN_LIST_HISTORY_FILE"].read_text()


def test_an_id_the_preview_did_not_offer_is_never_added(services):
    page = services.preview().get_data(as_text=True)

    result = services.confirm(page, pick_0="wrong000001", pick_1="forged00001")

    assert services.added == []
    assert "Nothing selected" in result.get_data(as_text=True)


def test_a_preview_is_used_once(services):
    page = services.preview().get_data(as_text=True)
    services.confirm(page, pick_0="right000001")

    again = services.confirm(page, pick_0="right000001").get_data(as_text=True)

    assert len(services.added) == 1 and "expired" in again


def test_a_match_already_in_the_destination_is_skipped(services):
    services.there.append({"video_id": "right000001", "title": "t", "url": "u"})
    page = services.preview().get_data(as_text=True)

    result = services.confirm(page, pick_0="right000001").get_data(as_text=True)

    assert services.added == [] and "already has every selected item" in result


def test_a_new_destination_is_created_only_on_confirm(services, monkeypatch):
    made = []
    monkeypatch.setattr(
        web_app.youtube_api,
        "create_private_playlist",
        lambda _s, title, description="": made.append(title) or "PLnew",
    )
    page = services.preview(dest="youtube-me|new", new_name="From Spotify").get_data(as_text=True)
    assert made == []

    services.confirm(page, pick_0="right000001")

    assert made == ["From Spotify"] and services.added == [("PLnew", "right000001")]


def test_a_preview_searches_a_limited_number_of_items(services, monkeypatch):
    monkeypatch.setattr(web_app, "CROSS_COPY_LIMIT", 1)

    page = services.preview().get_data(as_text=True)

    assert services.searched == ["Band Song"]
    assert "only the first 1 of 2" in page


def test_a_search_failure_stops_the_searching_and_keeps_the_rows(services, monkeypatch):
    def refused(_settings, query, limit=3):
        services.searched.append(query)
        raise web_app.youtube_api.YouTubeError("quota exceeded")

    monkeypatch.setattr(web_app.youtube_api, "search_videos", refused)

    page = services.preview().get_data(as_text=True)

    assert services.searched == ["Band Song"]
    assert "quota exceeded" in page and "Band – Gone" in page


def test_youtube_videos_are_matched_to_spotify_tracks(client, list_files, tmp_path, monkeypatch):
    _two_playlists(monkeypatch, tmp_path, {ALBUM: [], TRACK: []})
    monkeypatch.setattr(
        web_app.youtube_api, "settings_list_from_env", lambda: [_youtube_account(tmp_path, "Me")]
    )
    monkeypatch.setattr(
        web_app.youtube_api,
        "owned_playlists",
        lambda _s: [{"id": "PLsource", "title": "Videos", "privacy": "private"}],
    )
    monkeypatch.setattr(
        web_app.youtube_api,
        "playlist_videos",
        lambda _s, _k: [
            {
                "video_id": "vid00000001",
                "title": "Song (Official Music Video) [4K]",
                "channel": "Band - Topic",
                "url": "u",
            }
        ],
    )
    searched, added = [], []
    monkeypatch.setattr(
        spotify_api,
        "search_tracks",
        lambda _s, query, limit=3: searched.append(query)
        or [{"spotify_uri": SONG, "title": "Band – Song", "spotify_url": "https://x"}],
    )
    monkeypatch.setattr(
        spotify_api,
        "add_items",
        lambda _s, uris, playlist_id="": added.append((playlist_id, uris)) or len(uris),
    )
    web_app._CROSS_COPIES.clear()
    token = _csrf(client, "/api/listen")
    page = client.post(
        "/to-listen/playlist/copy",
        data={
            "csrf_token": token,
            "source": "youtube-me",
            "playlist": "PLsource",
            "mode": "all",
            "dest": f"spotify|{TRACK}",
        },
    ).get_data(as_text=True)
    assert searched == ["Band Song"] and "close match" in page
    preview = re.search(r'name="preview" value="([^"]+)"', page).group(1)
    client.post(
        "/to-listen/playlist/copy/confirm",
        data={"csrf_token": token, "preview": preview, "pick_0": SONG},
    )
    assert added == [(TRACK, [SONG])]


def test_the_playlist_page_offers_the_other_service_as_a_destination(services, client):
    page = client.get("/to-listen/playlist").get_data(as_text=True)
    assert "match by name" in page and 'value="youtube-me|PLdestination"' in page


@pytest.mark.parametrize(
    ("title", "channel", "query"),
    [
        ("Band – Song", "track", "Band Song"),
        ("Band - Song (Official Video)", "Somebody", "Band Song"),
        ("Song | Lyrics", "Band - Topic", "Band Song"),
        ("Song (Live at Wembley)", "Band - Topic", "Band Song Live at Wembley"),
    ],
)
def test_the_search_words_drop_video_decoration(title, channel, query):
    assert providers.search_query({"title": title, "sub": channel}) == query


@pytest.mark.parametrize(
    ("candidate", "close"),
    [
        ({"title": "Band - Song (Official Video)", "sub": "x"}, True),
        ({"title": "Song", "sub": "Band - Topic"}, True),
        ({"title": "Band - Other Song", "sub": ""}, True),
        ({"title": "Band - Another", "sub": ""}, False),
        ({"title": "", "sub": ""}, False),
    ],
)
def test_a_close_match_holds_every_search_word(candidate, close):
    assert providers.is_close("Band Song", candidate) is close


def test_spotify_track_search_reads_the_tracks_it_is_given(tmp_path, monkeypatch):
    seen = {}

    def get(path, token, **params):
        seen.update(path=path, **params)
        track = {"type": "track", "id": TRACK, "name": "Song", "artists": [{"name": "Band"}]}
        return {"tracks": {"items": [track, {"id": None}, None]}}

    monkeypatch.setattr(spotify_api, "access_token", lambda _s: "t")
    monkeypatch.setattr(spotify_api, "_get", get)
    settings = spotify_api.Settings(oauth_file=tmp_path / "g.json", playlist_id="")

    (found,) = spotify_api.search_tracks(settings, "band song")

    assert (found["spotify_uri"], found["title"]) == (SONG, "Band – Song")
    assert seen == {"path": "search", "q": "band song", "type": "track", "limit": 3}
    with pytest.raises(spotify_api.SpotifyError, match="empty"):
        spotify_api.search_tracks(settings, "  ")


def test_a_service_that_cannot_be_searched_is_not_offered_as_a_destination(
    services, client, monkeypatch
):
    monkeypatch.setattr(
        providers.YouTubeProvider,
        "capabilities",
        providers.YouTubeProvider.capabilities - {providers.SEARCH},
    )

    page = client.get("/to-listen/playlist").get_data(as_text=True)

    assert 'value="youtube-me|PLdestination"' not in page
    with pytest.raises(providers.ProviderError, match="cannot be searched"):
        providers.Provider().search(None, "Band Song")


def test_a_destination_that_cannot_be_created_adds_nothing(services, monkeypatch):
    def refused(_settings, _title, description=""):
        raise web_app.youtube_api.YouTubeError("playlist limit reached")

    monkeypatch.setattr(web_app.youtube_api, "create_private_playlist", refused)
    page = services.preview(dest="youtube-me|new").get_data(as_text=True)

    result = services.confirm(page, pick_0="right000001").get_data(as_text=True)

    assert "Could not create the playlist: " in result and "playlist limit reached" in result
    assert services.added == []


def test_a_destination_that_cannot_be_read_on_confirm_adds_nothing(services, monkeypatch):
    page = services.preview().get_data(as_text=True)

    def refused(_settings, _key):
        raise web_app.youtube_api.YouTubeError("backend error")

    monkeypatch.setattr(web_app.youtube_api, "playlist_videos", refused)

    result = services.confirm(page, pick_0="right000001").get_data(as_text=True)

    assert "Could not read Mix: " in result and "backend error" in result
    assert services.added == []


def test_an_account_disconnected_after_the_preview_gets_nothing(services, monkeypatch):
    page = services.preview().get_data(as_text=True)
    monkeypatch.setattr(web_app.youtube_api, "settings_list_from_env", lambda: [])

    result = services.confirm(page, pick_0="right000001").get_data(as_text=True)

    assert "no longer connected" in result
    assert services.added == []


def test_an_abandoned_preview_is_dropped_by_the_next_one(services):
    old = web_app.time.monotonic() - web_app._CROSS_COPY_SECONDS - 1
    web_app._CROSS_COPIES["abandoned"] = (old, {})
    web_app._CROSS_COPIES["waiting"] = (web_app.time.monotonic(), {})

    services.preview()

    assert "abandoned" not in web_app._CROSS_COPIES
    assert "waiting" in web_app._CROSS_COPIES and len(web_app._CROSS_COPIES) == 2


def test_only_watch_and_listen_lists_confirm_a_copy(client, list_files):
    token = _csrf(client, "/api/listen")

    response = client.post("/to-eat/playlist/copy/confirm", data={"csrf_token": token})

    assert response.status_code == 404


def test_an_artist_already_in_the_title_is_not_repeated():
    entry = {"title": "Band Song", "sub": "Band - Topic"}
    assert providers.search_query(entry) == "Band Song"

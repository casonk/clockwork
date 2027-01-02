"""Tests for the library title, playback, browse and manage pages."""

from __future__ import annotations

import datetime
import json
import os
import subprocess
import sys
from dataclasses import replace
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest

_WEB_DIR = Path(__file__).resolve().parent.parent / "web"
sys.path.insert(0, str(_WEB_DIR))
_SPEC = spec_from_file_location("clockwork_web_app_library_pages", _WEB_DIR / "app.py")
assert _SPEC is not None and _SPEC.loader is not None
os.environ["CLOCKWORK_WEB_AUTOGENERATE_CRON"] = "0"
web_app = module_from_spec(_SPEC)
sys.modules["clockwork_web_app_library_pages"] = web_app
_SPEC.loader.exec_module(web_app)

ml = web_app.media_library
pages = sys.modules[web_app.library_pages.import_name]

HD = None


def _touch(path: Path, data: bytes = b"x" * 100) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


class Provider:
    name = "fake"

    def search(self, title, year, kind):
        if title == "Seven":
            return ml.Metadata(
                directors=["David Fincher"],
                cast=["Brad Pitt", "Morgan Freeman"],
                genres=["thriller"],
                imdb_id="tt0114369",
                sources=["fake"],
            )
        return None


@pytest.fixture()
def library(tmp_path, monkeypatch):
    root = tmp_path / "watch"
    movie = root / "movies" / "Thriller" / "Seven (1995)"
    _touch(movie / "Seven_1995_1080p_David_Fincher.mp4", bytes(range(256)) * 40)
    _touch(
        movie / "Seven_1995_1080p_David_Fincher.en.srt",
        b"1\r\n00:00:01,000 --> 00:00:02,500\r\nWhat's in the box?\r\n",
    )
    _touch(movie / ".release" / "RARBG.txt")
    season = root / "shows" / "Breaking Bad (2008)" / "Season 01"
    _touch(season / "Breaking_Bad_S01E01_1080p.mkv")
    _touch(season / "Breaking_Bad_S01E02_1080p.mkv")
    _touch(root / "Gran Torino (2008) [1080p]" / "Gran.Torino.mp4")
    db = tmp_path / "lib.sqlite"
    conn = ml.connect(db)
    ml.scan_library(
        root,
        conn,
        providers=[Provider()],
        prober=lambda _p: ml.StreamInfo(width=1920, height=800, video_codec="h264"),
    )
    conn.close()
    monkeypatch.setattr(ml, "LIBRARY_ROOT", root)
    monkeypatch.setattr(ml, "CATALOG_DB", db)
    monkeypatch.setattr(ml, "RENAME_JOURNAL", tmp_path / "journal.jsonl")
    monkeypatch.setattr(pages.upscale, "note_playback", lambda **_kwargs: None)
    monkeypatch.setattr(ml, "tracked_names", lambda _root: ({"Gran Torino (2008) [1080p]"}, None))
    return root


@pytest.fixture()
def client(library):
    web_app.app.config["TESTING"] = True
    web_app.app.config["SECRET_KEY"] = "test-secret"
    return web_app.app.test_client()


def _csrf(client) -> str:
    with client.session_transaction() as session:
        session["_csrf_token"] = "token"
    return "token"


def test_pages_share_the_media_library_module():
    assert pages.ml is ml


def test_title_page_shows_metadata_files_and_companions(client):
    resp = client.get("/library/title/movies/Thriller/Seven (1995)")

    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "David Fincher" in html and "Brad Pitt" in html
    assert "Seven_1995_1080p_David_Fincher.mp4" in html
    assert "💬 en" in html
    assert "/library/play/movies/Thriller/Seven" in html
    assert "/Seven_1995_1080p_David_Fincher.mp4" in html
    assert "RARBG" not in html
    assert 'option value="Thriller" selected' in html


def test_show_page_groups_episodes_by_season(client):
    html = client.get("/library/title/shows/Breaking Bad (2008)").get_data(as_text=True)

    assert "Season 1" in html and "2 episodes" in html
    assert "S01E02" in html
    assert "Episode guide" in html and "/api/library/episodes/shows/Breaking" in html
    assert "TVmaze" in html and "/api/torrent-search" in html
    assert "Find whole season" in html and "Search season packs" in html
    assert "Genre folder" not in html


def test_show_page_recovers_filed_watch_history_and_names_last_and_next(
    client, tmp_path, monkeypatch
):
    log = tmp_path / "watch-log.jsonl"
    log.write_text(
        "\n".join(
            json.dumps(
                {
                    "event": "watched",
                    "kind": "episode",
                    "title": "Breaking.Bad.Season.1.1080p",
                    "rel": f"downloads/Breaking.Bad.S01E0{episode}.mkv",
                    "season": 1,
                    "episode": episode,
                    "ts": f"2026-11-0{episode}T12:00:00",
                }
            )
            for episode in (1,)
        )
        + "\n"
    )
    monkeypatch.setenv("CLOCKWORK_WATCH_LOG_FILE", str(log))

    html = client.get("/library/title/shows/Breaking Bad (2008)").get_data(as_text=True)

    assert "Continue · S01E02" in html
    assert "Last watched S01E01" in html
    assert "Next up: S01E02" in html


def test_browse_title_folder_name_opens_the_history_aware_details_page(client):
    html = client.get("/library/browse/shows").get_data(as_text=True)

    assert 'href="/library/title/shows/Breaking%20Bad%20(2008)">Breaking Bad (2008)</a>' in html


def test_episode_guide_reports_owned_missing_new_and_upcoming(client, monkeypatch):
    today = datetime.date.today()
    show = {
        "id": 169,
        "name": "Breaking Bad",
        "premiered": "2008-01-20",
        "url": "https://www.tvmaze.com/shows/169/breaking-bad",
        "summary": "<p>A <b>teacher</b> changes course.</p>",
        "rating": {"average": 9.2},
    }
    episodes = [
        {"season": 1, "number": 1, "name": "Pilot", "airdate": "2008-01-20"},
        {"season": 1, "number": 2, "name": "Cat's in the Bag", "airdate": "2008-01-27"},
        {"season": 1, "number": 3, "name": "Old gap", "airdate": "2008-02-03"},
        {"season": 1, "number": 4, "name": "Just aired", "airdate": today.isoformat()},
        {
            "season": 1,
            "number": 5,
            "name": "Next week",
            "airdate": (today + datetime.timedelta(days=7)).isoformat(),
        },
    ]
    monkeypatch.setattr(
        pages.episode_guide,
        "_fetch_json",
        lambda path: [{"show": show}] if path.startswith("/search/shows?") else episodes,
    )

    resp = client.get("/api/library/episodes/shows/Breaking Bad (2008)")

    assert resp.status_code == 200
    data = resp.get_json()
    assert data["counts"] == {"owned": 2, "missing": 1, "new": 1, "upcoming": 1}
    assert [item["status"] for item in data["episodes"]] == [
        "owned",
        "owned",
        "missing",
        "new",
        "upcoming",
    ]
    assert data["show"]["summary"] == "A teacher changes course."
    assert data["show"]["rating"] == 9.2
    assert client.get("/api/library/episodes/movies/Thriller/Seven (1995)").status_code == 404


def test_episode_guide_refuses_ambiguous_show_match(monkeypatch):
    shows = [
        {"id": 1, "name": "Top Gear", "premiered": "1977-01-01"},
        {"id": 2, "name": "Top Gear", "premiered": "2002-01-01"},
    ]
    monkeypatch.setattr(
        pages.episode_guide, "_fetch_json", lambda _path: [{"show": show} for show in shows]
    )

    match = pages.episode_guide.find_show("Top Gear", None)

    assert match["ambiguous"] is True
    assert [candidate["year"] for candidate in match["candidates"]] == [1977, 2002]
    assert pages.episode_guide.find_show("Top Gear", None, show_id=2)["id"] == 2
    assert pages.episode_guide.find_show("Top Gear", 2020)["ambiguous"] is True
    assert pages.episode_guide.find_show("Top Gear", 2020, show_id=2)["id"] == 2


def test_show_summary_api_and_browse_fallback(client, monkeypatch):
    monkeypatch.setattr(
        pages.episode_guide,
        "find_show",
        lambda title, year: {
            "name": title,
            "rating": {"average": 9.2},
            "summary": "<p>A chemistry teacher changes course.</p>",
            "url": "https://www.tvmaze.com/shows/169/breaking-bad",
        },
    )

    data = client.get("/api/library/show-summary/shows/Breaking Bad (2008)").get_json()
    browse = client.get("/library/browse/shows").get_data(as_text=True)

    assert data["rating"] == 9.2
    assert data["description"] == "A chemistry teacher changes course."
    assert 'data-guide-api="/api/library/show-summary/shows/Breaking%20Bad%20(2008)"' in browse
    assert client.get("/api/library/show-summary/movies/Thriller/Seven (1995)").status_code == 404


def test_paths_outside_or_hidden_are_refused(client):
    assert client.get("/library/title/../../etc").status_code == 404
    assert (
        client.get("/library/media/movies/Thriller/Seven (1995)/.release/RARBG.txt").status_code
        == 404
    )
    assert client.get("/library/browse/nope").status_code == 404
    assert client.get("/library/media/movies").status_code == 404


def test_media_supports_range_requests_and_downloads(client):
    url = "/library/media/movies/Thriller/Seven (1995)/Seven_1995_1080p_David_Fincher.mp4"

    partial = client.get(url, headers={"Range": "bytes=0-9"})
    assert partial.status_code == 206
    assert partial.data == bytes(range(10))

    download = client.get(url + "?download=1")
    assert "attachment" in download.headers["Content-Disposition"]


def test_player_heartbeat_and_media_reads_pause_background_upscaling(client, monkeypatch):
    calls = []
    monkeypatch.setattr(pages.upscale, "note_playback", lambda **_kwargs: calls.append("active"))
    rel = "movies/Thriller/Seven (1995)/Seven_1995_1080p_David_Fincher.mp4"

    assert client.post(f"/library/play/{rel}/active").status_code == 403
    assert (
        client.post(
            f"/library/play/{rel}/active",
            headers={"X-CSRF-Token": _csrf(client)},
        ).status_code
        == 204
    )
    client.get(f"/library/media/{rel}", headers={"Range": "bytes=0-9"})
    client.get(f"/library/media/{rel}?download=1")

    assert calls == ["active", "active"]


def test_subtitles_are_served_as_webvtt(client):
    resp = client.get(
        "/library/subtitle/movies/Thriller/Seven (1995)/Seven_1995_1080p_David_Fincher.en.srt"
    )

    assert resp.mimetype == "text/vtt"
    assert resp.get_data(as_text=True) == (
        "WEBVTT\n\n1\n00:00:01.000 --> 00:00:02.500\nWhat's in the box?\n"
    )


@pytest.fixture()
def probed(monkeypatch):
    streaming = pages.streaming

    def probe(path):
        if path.suffix == ".mp4":
            return streaming.MediaInfo(5400.0, ".mp4", "h264", "yuv420p", "aac", height=800)
        return streaming.MediaInfo(
            13.0, ".mkv", "hevc", "yuv420p10le", "aac", ((0, "eng"),), height=1080
        )

    monkeypatch.setattr(streaming, "probe_media", probe)
    return streaming


def test_play_page_plays_mp4_directly_and_streams_mkv(client, probed):
    html = client.get(
        "/library/play/movies/Thriller/Seven (1995)/Seven_1995_1080p_David_Fincher.mp4"
    ).get_data(as_text=True)

    assert 'preload="auto"' in html.split('<video id="player"', 1)[1].split(">", 1)[0]
    assert "<video" in html and 'kind="subtitles"' in html
    assert 'data-direct="/library/media/movies/Thriller/Seven' in html
    assert 'value="original">Original (800p, direct)' in html
    assert 'value="720p">720p' in html and 'value="1080p"' not in html

    mkv = client.get(
        "/library/play/shows/Breaking Bad (2008)/Season 01/Breaking_Bad_S01E01_1080p.mkv"
    ).get_data(as_text=True)
    video_tag = mkv.split('<video id="player"', 1)[1].split(">", 1)[0]
    assert 'data-hls="/library/stream/shows/Breaking' in mkv
    assert "index.m3u8" in mkv and "hls.min.js" in mkv and 'integrity="sha384-' in mkv
    assert 'preload="auto"' in video_tag
    assert "hevc 10-bit → h264" in mkv and "data-direct" not in video_tag
    assert 'value="original">Original (1080p)' in mkv and 'value="720p">720p · ~4.2 Mb/s' in mkv
    assert "/sub/0.vtt" in mkv and "eng (embedded)" in mkv
    assert "Breaking Bad (2008)" in mkv
    assert 'replace(/\\/$/, "") + "/active"' in html
    assert "setInterval(reportPlaybackActive, 15000)" in html


def test_play_page_fullscreens_the_stage_so_next_controls_stay_reachable(client, probed):
    html = client.get(
        "/library/play/shows/Breaking Bad (2008)/Season 01/Breaking_Bad_S01E01_1080p.mkv"
    ).get_data(as_text=True)
    stage = html.split('id="stage"', 1)[1].split('id="stream-status"', 1)[0]
    assert 'id="player"' in stage and 'id="autoplay"' in stage and 'id="fullscreen"' in stage
    assert 'controlslist="nofullscreen"' in html and "stage.requestFullscreen" in html


def test_play_page_keeps_a_subtitle_menu_inside_the_fullscreen_stage(client, probed):
    html = client.get(
        "/library/play/shows/Breaking Bad (2008)/Season 01/Breaking_Bad_S01E01_1080p.mkv"
    ).get_data(as_text=True)
    stage = html.split('id="stage"', 1)[1].split('id="stream-status"', 1)[0]
    assert 'id="captions"' in stage and 'id="captions-list"' in stage


def test_play_page_groups_what_describes_the_file_for_autoplay_to_swap(client, probed):
    html = client.get(
        "/library/play/shows/Breaking Bad (2008)/Season 01/Breaking_Bad_S01E01_1080p.mkv"
    ).get_data(as_text=True)
    facts = html.split('id="file-facts"', 1)[1].split('id="versions"', 1)[0]
    assert "download=1" in facts and "Back to title" in facts
    assert 'getElementById("file-facts")' in html


def test_stream_routes_serve_playlist_segments_and_subtitles(client, probed, tmp_path, monkeypatch):
    segment_file = tmp_path / "seg_1.ts"
    segment_file.write_bytes(b"\x47" * 188)
    calls = []

    class FakeManager:
        def session(self, source, quality=None, fps=None):
            calls.append(("session", quality))
            return probed.Session("k", source, tmp_path, probed.probe_media(source))

        def segment(self, source, index, quality=None, fps=None):
            calls.append(("segment", index, quality))
            return segment_file if index == 1 else None

    monkeypatch.setattr(probed, "manager", lambda: FakeManager())
    monkeypatch.setattr(
        probed, "subtitle_vtt", lambda _source, index: f"WEBVTT\n\nstream {index}\n"
    )
    base = "/library/stream/shows/Breaking Bad (2008)/Season 01/Breaking_Bad_S01E01_1080p.mkv"

    playlist = client.get(base + "/index.m3u8?q=720p")
    assert playlist.mimetype == "application/vnd.apple.mpegurl"
    assert playlist.get_data(as_text=True).count("seg/") == 3
    assert "seg/0.ts?q=720p" in playlist.get_data(as_text=True)
    assert ("session", "720p") in calls
    assert client.get(base + "/index.m3u8?q=8k").status_code == 404

    segment = client.get(base + "/seg/1.ts")
    assert segment.status_code == 200 and segment.mimetype == "video/mp2t"
    assert client.get(base + "/seg/2.ts").status_code == 503

    assert client.get(base + "/sub/0.vtt").get_data(as_text=True) == "WEBVTT\n\nstream 0\n"
    assert client.get("/library/stream/../../etc/passwd/index.m3u8").status_code == 404
    assert ("segment", 1, "original") in calls
    client.get(base + "/seg/1.ts?q=480p")
    assert ("segment", 1, "480p") in calls


def test_browse_lists_folders_and_hides_release_clutter(client):
    top = client.get("/library/browse/").get_data(as_text=True)
    assert "movies" in top and "shows" in top and "Gran Torino" in top

    title = client.get("/library/browse/movies/Thriller/Seven (1995)").get_data(as_text=True)
    assert "Seven_1995_1080p_David_Fincher.mp4" in title
    assert ".release" not in title
    assert "Details" in title


def test_browse_season_marks_watched_and_unwatched_episodes(client, tmp_path, monkeypatch):
    log = tmp_path / "watch-log.jsonl"
    log.write_text(
        json.dumps(
            {
                "event": "watched",
                "kind": "episode",
                "title": "Breaking.Bad.Season.1.1080p",
                "rel": "downloads/Breaking.Bad.S01E01.mkv",
                "season": 1,
                "episode": 1,
                "ts": "2026-11-01T12:00:00",
            }
        )
        + "\n"
    )
    monkeypatch.setenv("CLOCKWORK_WATCH_LOG_FILE", str(log))

    html = client.get("/library/browse/shows/Breaking Bad (2008)/Season 01").get_data(as_text=True)

    assert html.count("✓ watched") == 1
    assert html.count("○ not watched") == 1
    assert "Breaking_Bad_S01E01_1080p.mkv" in html
    assert "Breaking_Bad_S01E02_1080p.mkv" in html


def test_browse_exposes_catalog_rating_and_description(client):
    conn = ml.connect(ml.CATALOG_DB)
    conn.execute(
        "UPDATE titles SET rating = ?, plot = ? WHERE title = ?",
        (8.6, "A detective pursues a serial killer.", "Seven"),
    )
    conn.commit()
    conn.close()

    genre = client.get("/library/browse/movies/Thriller").get_data(as_text=True)
    title = client.get("/library/browse/movies/Thriller/Seven (1995)").get_data(as_text=True)

    assert "★ 8.6" in genre and "A detective pursues a serial killer." in genre
    assert "★ 8.6" in title and "A detective pursues a serial killer." in title


def test_change_genre_moves_folder_and_keeps_catalog(client, library):
    resp = client.post(
        "/library/title/movies/Thriller/Seven (1995)/genre",
        data={"genre": "Crime", "csrf_token": _csrf(client)},
    )

    assert resp.status_code == 302
    assert "/library/title/movies/Crime/Seven" in resp.headers["Location"]
    assert (
        library / "movies" / "Crime" / "Seven (1995)" / "Seven_1995_1080p_David_Fincher.mp4"
    ).exists()
    assert not (library / "movies" / "Thriller").exists()
    conn = ml.connect(ml.CATALOG_DB)
    row = ml.search_catalog(conn, category="Crime")[0]
    assert row["directors"] == ["David Fincher"]
    files = conn.execute("SELECT path FROM files WHERE folder = ?", (row["folder"],)).fetchall()
    assert files[0]["path"].startswith(str(library / "movies" / "Crime"))
    assert ml.recent_batches(ml.RENAME_JOURNAL)[0]["count"] == 1

    bad = client.post(
        "/library/title/movies/Crime/Seven (1995)/genre",
        data={"genre": "Nope", "csrf_token": _csrf(client)},
    )
    assert bad.status_code == 302
    assert (library / "movies" / "Crime" / "Seven (1995)").exists()


def test_watch_library_double_click_controls_delete_a_file_and_a_title(client, library):
    title_url = "/library/title/movies/Thriller/Seven (1995)"
    html = client.get(title_url).get_data(as_text=True)
    assert "data-double-delete" in html
    assert "Delete title" in html
    assert "Click again to delete" in html

    episode_rel = "shows/Breaking Bad (2008)/Season 01/Breaking_Bad_S01E01_1080p.mkv"
    episode = library / episode_rel
    assert client.post(f"/library/delete/{episode_rel}").status_code == 403
    response = client.post(f"/library/delete/{episode_rel}", data={"csrf_token": _csrf(client)})
    assert response.status_code == 302
    assert not episode.exists()
    conn = ml.connect(ml.CATALOG_DB)
    assert conn.execute("SELECT 1 FROM files WHERE path = ?", (str(episode),)).fetchone() is None
    conn.close()

    folder = library / "movies" / "Thriller" / "Seven (1995)"
    response = client.post(
        "/library/delete/movies/Thriller/Seven (1995)",
        data={"csrf_token": _csrf(client)},
    )
    assert response.status_code == 302
    assert not folder.exists()
    conn = ml.connect(ml.CATALOG_DB)
    assert conn.execute("SELECT 1 FROM titles WHERE folder = ?", (str(folder),)).fetchone() is None
    conn.close()


def test_manage_page_lists_attention_and_starts_sync(client, monkeypatch):
    calls = []

    def fake_run(cmd, **_kwargs):
        calls.append(cmd)
        stdout = "ActiveState=inactive\nResult=success\n" if "show" in cmd else ""
        return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr="")

    monkeypatch.setattr(pages.subprocess, "run", fake_run)

    html = client.get("/library/manage").get_data(as_text=True)
    assert "still seeding" in html
    assert "Gran Torino" in html
    assert "Breaking Bad" in html  # no metadata from the fake provider

    resp = client.post("/library/manage/sync", data={"csrf_token": _csrf(client)})
    assert resp.status_code == 302
    assert [
        "systemctl",
        "--user",
        "start",
        "--no-block",
        "clockwork-media-library.service",
    ] in calls


def test_search_api_links_titles(client):
    data = client.get("/api/library?director=fincher").get_json()
    assert data["items"][0]["path"] == "movies/Thriller/Seven (1995)"
    assert data["facets"]["actors"] == ["Brad Pitt", "Morgan Freeman"]
    assert 'list="actor-list"' in client.get("/library").get_data(as_text=True)


def test_srt_to_vtt_strips_bom():
    assert pages.srt_to_vtt("﻿1\n00:00:01,000 --> 00:00:02,000\nHi\n").startswith(
        "WEBVTT\n\n1\n00:00:01.000"
    )


def test_ai_render_appears_in_quality_menu_and_streams(
    client, library, probed, tmp_path, monkeypatch
):
    upscale = pages.upscale
    source = (
        library / "shows" / "Breaking Bad (2008)" / "Season 01" / "Breaking_Bad_S01E01_1080p.mkv"
    )
    rel = "/shows/Breaking Bad (2008)/Season 01/Breaking_Bad_S01E01_1080p.mkv"

    html = client.get("/library/play" + rel).get_data(as_text=True)
    assert 'value="ai-4k"' not in html
    assert client.get("/library/stream" + rel + "/index.m3u8?v=ai-4k").status_code == 404

    _touch(upscale.output_path(library, source, 2160))
    html = client.get("/library/play" + rel).get_data(as_text=True)
    assert 'value="ai-4k">✨ AI 4K (experimental)' in html
    assert 'value="360p">360p' in html

    sources = []

    class FakeManager:
        def session(self, src, quality=None, fps=None):
            sources.append(src)
            return probed.Session("k", src, tmp_path, probed.probe_media(src))

    monkeypatch.setattr(probed, "manager", lambda: FakeManager())
    playlist = client.get("/library/stream" + rel + "/index.m3u8?q=original&v=ai-4k")
    assert "seg/0.ts?q=original&v=ai-4k" in playlist.get_data(as_text=True)
    assert sources[-1] == upscale.output_path(library, source, 2160)
    assert client.get("/library/stream" + rel + "/index.m3u8?v=ai-8k").status_code == 404


def test_manage_page_shows_ai_status_and_controls_the_service(client, monkeypatch, tmp_path):
    upscale = pages.upscale
    status = tmp_path / "upscale-status.json"
    upscale.write_status(
        {
            "state": "rendering",
            "title": "Futurama",
            "file": "Futurama_S03E01_SD.mp4",
            "target": "1080p",
            "model": "realesr-animevideov3",
            "frames": 500,
            "total_frames": 2000,
            "fps": 85.0,
            "eta_seconds": 1200,
            "queued": 436,
            "free_gb": 5700,
            "min_free_gb": 1000,
        },
        status,
    )
    monkeypatch.setattr(upscale, "STATUS_FILE", status)
    monkeypatch.setattr(upscale, "read_status", lambda path=status: json.loads(status.read_text()))
    calls = []

    def fake_run(cmd, **_kwargs):
        calls.append(cmd)
        out = "ActiveState=active\nLoadState=loaded\n" if "show" in cmd else ""
        return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")

    monkeypatch.setattr(pages.subprocess, "run", fake_run)

    html = client.get("/library/manage").get_data(as_text=True)
    assert "AI super-resolution" in html and "Futurama" in html
    assert "25.0%" in html and "85.0 fps" in html and "436 queued" in html
    assert "⏸ Stop" in html

    resp = client.post("/library/manage/upscale/stop", data={"csrf_token": _csrf(client)})
    assert resp.status_code == 302
    assert ["systemctl", "--user", "stop", "--no-block", "clockwork-upscale.service"] in calls
    assert (
        client.post("/library/manage/upscale/rm", data={"csrf_token": _csrf(client)}).status_code
        == 404
    )


def test_manage_page_explains_cooling(client, monkeypatch, tmp_path):
    upscale = pages.upscale
    monkeypatch.setattr(
        upscale,
        "read_status",
        lambda: {"state": "cooling", "title": "Futurama", "gpu_c": 73.0, "cpu_c": 61.0},
    )
    html = client.get("/library/manage").get_data(as_text=True)
    assert "Cooling down before continuing Futurama" in html
    assert "GPU 73 °C, CPU 61 °C" in html


@pytest.fixture()
def ai_files(tmp_path, monkeypatch):
    upscale = pages.upscale
    monkeypatch.setattr(upscale, "PRIORITY_FILE", tmp_path / "priority.json")
    monkeypatch.setattr(upscale, "FAILED_FILE", tmp_path / "failed.json")
    monkeypatch.setattr(upscale, "read_status", lambda path=None: {})
    monkeypatch.setattr(pages, "_systemctl_show", lambda unit, *props: {"ActiveState": "active"})
    return upscale


def test_player_lists_versions_and_queues_an_ai_render(client, library, probed, ai_files):
    rel = "/shows/Breaking Bad (2008)/Season 01/Breaking_Bad_S01E01_1080p.mkv"
    html = client.get("/library/play" + rel).get_data(as_text=True)
    assert "Versions" in html and "converted to H.264 live" in html
    assert "720p · 480p · 360p" in html and "not rendered yet" in html and "✨ Generate" in html

    resp = client.post("/library/play" + rel + "/upscale", data={"csrf_token": _csrf(client)})
    assert resp.status_code == 302
    source = str(library / rel.lstrip("/"))
    assert ai_files.load_priority(ai_files.PRIORITY_FILE) == [source]
    html = client.get("/library/play" + rel).get_data(as_text=True)
    assert "AI 4K queued next of other requests and background renders" in html
    assert "queued, next" in html


def test_player_links_previous_and_next_episode(client, probed, ai_files):
    first = client.get(
        "/library/play/shows/Breaking Bad (2008)/Season 01/Breaking_Bad_S01E01_1080p.mkv"
    ).get_data(as_text=True)
    video_tag = first.split("<video", 1)[1].split(">", 1)[0]
    assert 'data-next="/library/play/shows/Breaking' in first and "S01E02 ⏭" in first
    assert "data-previous" not in video_tag and 'id="autoplay"' in first and "Autoplay: on" in first
    assert 'new URLSearchParams(window.location.search).get("autoplay") === "1"' in first
    assert 'video.addEventListener("canplay"' in first
    assert 'video.addEventListener("dblclick"' in first
    assert "stage.requestFullscreen()" in first and "document.exitFullscreen()" in first
    assert 'video.addEventListener("volumechange", rememberVolume)' in first
    assert 'const volumeKey = "clockwork-library-volume"' in first
    assert "restoreVolume(volume, muted)" in first
    assert 'fetch(url, { headers: { Accept: "text/html" } })' in first
    assert "window.history.pushState" in first
    second = client.get(
        "/library/play/shows/Breaking Bad (2008)/Season 01/Breaking_Bad_S01E02_1080p.mkv"
    ).get_data(as_text=True)
    assert "⏮ S01E01" in second and "data-next=" not in second


def test_title_page_queues_ai_renders_for_every_episode(client, library, probed, ai_files):
    rel = "/library/title/shows/Breaking Bad (2008)"
    assert "Generate AI versions" in client.get(rel).get_data(as_text=True)
    ai_files.PRIORITY_FILE.write_text(json.dumps(["older-request.mkv"]))

    client.post(rel + "/upscale", data={"csrf_token": _csrf(client)})
    queued = ai_files.load_priority(ai_files.PRIORITY_FILE)
    assert [Path(p).name for p in queued] == [
        "Breaking_Bad_S01E01_1080p.mkv",
        "Breaking_Bad_S01E02_1080p.mkv",
        "older-request.mkv",
    ]
    html = client.get(rel).get_data(as_text=True)
    assert "✨ queued" in html and "Generate AI versions" not in html


def test_a_render_in_progress_can_be_watched(client, library, probed, ai_files, monkeypatch):
    from fractions import Fraction

    upscale = pages.upscale
    rel = "/shows/Breaking Bad (2008)/Season 01/Breaking_Bad_S01E01_1080p.mkv"
    source = library / rel.lstrip("/")
    directory = upscale.chunk_dir(upscale.output_path(library, source, 2160))
    directory.mkdir(parents=True)
    # 60 s at 23.976 fps ends on frame 1439 (60.018 s); the header keeps it at 60.
    chunk = {"file": "000000.mkv", "frames": 1439, "start_s": 0.0, "end_s": 60.0}
    manifest = {"source": str(source), "target": 2160, "chunks": [chunk]}
    upscale.concat_list(directory, manifest, Fraction(24000, 1001))

    html = client.get("/library/play" + rel).get_data(as_text=True)
    assert 'value="ai-4k">✨ AI 4K (cached to 1:00)' in html
    assert "first 1:00 rendered" in html and 'data-watch="ai-4k"' in html

    sources, segments = [], []
    segment_file = library / "seg.ts"
    segment_file.write_bytes(b"ts")
    full = replace(probed.probe_media(source), duration=600.0)
    monkeypatch.setattr(probed, "probe_media", lambda _path: full)

    class FakeManager:
        def session(self, src, quality=None, fps=None, fill=None):
            sources.append(src)
            partial = src.suffix == ".ffconcat"
            info = pages.streaming.probe_partial(src) if partial else full
            return pages.streaming.Session("k", src, library, info)

        def segment(self, src, index, quality=None, fps=None, fill=None):
            segments.append((src, index, fill))
            return segment_file

    monkeypatch.setattr(pages.streaming, "manager", lambda: FakeManager())
    playlist = client.get("/library/stream" + rel + "/index.m3u8?q=original&v=ai-4k")
    assert playlist.status_code == 200 and sources[-1] == directory / "chunks.ffconcat"
    # The whole video, not just the 60 s rendered; picking it asks for the rest.
    assert playlist.get_data(as_text=True).count("seg/") == 100
    assert upscale.load_priority() == [str(source)]

    for index in (9, 10):
        assert (
            client.get(f"/library/stream{rel}/seg/{index}.ts?q=original&v=ai-4k").status_code == 200
        )
    # Rendered segments come from the chunks, later ones from the original at the same size.
    assert segments == [(directory / "chunks.ffconcat", 9, None), (source, 10, 2160)]


@pytest.fixture
def interpolation_model(tmp_path, monkeypatch):
    models = tmp_path / "models"
    _touch(models / pages.upscale.interpolate.WEIGHTS)
    monkeypatch.setattr(pages.upscale, "MODEL_DIR", models)


def test_player_offers_15_fps_and_generates_higher_frame_rates(
    client, library, probed, ai_files, interpolation_model, tmp_path, monkeypatch
):
    upscale = pages.upscale
    rel = "/shows/Breaking Bad (2008)/Season 01/Breaking_Bad_S01E01_1080p.mkv"
    source = library / rel.lstrip("/")
    info = probed.probe_media(source)
    monkeypatch.setattr(probed, "probe_media", lambda _path: replace(info, frame_rate=23.976))
    monkeypatch.setattr(pages, "_start_upscale_service", lambda: "")

    html = client.get("/library/play" + rel).get_data(as_text=True)
    assert '<option value="15">15 fps</option>' in html
    assert "≋ 60 fps" in html and "≋ 120 fps" in html
    assert "render priority: " in html and "Recommendation:" in html
    assert 'value="60fps"' not in html

    assert (
        client.post(
            "/library/play" + rel + "/framerate/90", data={"csrf_token": _csrf(client)}
        ).status_code
        == 404
    )
    _touch(upscale.variant_path(library, source, "60fps"))
    html = client.get("/library/play" + rel).get_data(as_text=True)
    # Offered after Original: a smoothed version is never what plays unasked.
    assert html.index('value="original"') < html.index('value="60fps"')

    class FakeManager:
        def session(self, src, quality=None, fps=None):
            return probed.Session("k", src, tmp_path, probed.probe_media(src), fps=fps)

    monkeypatch.setattr(probed, "manager", lambda: FakeManager())
    playlist = client.get("/library/stream" + rel + "/index.m3u8?q=original&v=60fps&f=15")
    assert "seg/0.ts?q=original&v=60fps&f=15" in playlist.get_data(as_text=True)
    assert client.get("/library/stream" + rel + "/index.m3u8?f=12").status_code == 404
    response = client.post(
        "/library/play" + rel + "/framerate/120", data={"csrf_token": _csrf(client)}
    )
    assert response.status_code == 302
    assert upscale.load_priority() == [upscale.fps_key(source, 120)]


def test_play_page_resumes_from_the_saved_position(client, probed):
    html = client.get(
        "/library/play/movies/Thriller/Seven (1995)/Seven_1995_1080p_David_Fincher.mp4"
    ).get_data(as_text=True)

    assert "clockwork-library-position:" in html
    assert "video.currentTime = resumeTime" in html
    assert '"pagehide", function () { savePosition(true)' in html
    # Finishing clears it, and the pre-seek 0:00 never overwrites it.
    assert "localStorage.removeItem(positionKey())" in html
    assert "video.currentTime >= 10" in html


def test_library_search_suggests_near_misses_only_when_nothing_matches(client):
    missed = client.get("/api/library?q=Sevn").get_json()
    assert missed["count"] == 0 and missed["items"] == []
    assert [s["title"] for s in missed["suggestions"]] == ["Seven"]

    hit = client.get("/api/library?q=Seven").get_json()
    assert hit["count"] == 1 and hit["suggestions"] == []

    assert client.get("/api/library?q=Zzzzzz").get_json()["suggestions"] == []
    assert client.get("/api/library").get_json()["suggestions"] == []


def test_library_page_offers_did_you_mean_buttons_that_only_fill_the_search(client):
    html = client.get("/library").get_data(as_text=True)

    assert "Did you mean: " in html
    # Suggestions are shown only for an empty result set.
    assert "!data.count && data.suggestions && data.suggestions.length" in html
    # A click copies the title into the search box and searches; it does not navigate.
    assert "form.elements.q.value = s.title;" in html
    assert 'button.type = "button";' in html


EPISODE = "/shows/Breaking Bad (2008)/Season 01/Breaking_Bad_S01E01_1080p.mkv"


@pytest.mark.parametrize(
    ("rel", "fps", "source_rate", "state", "flashed"),
    [
        ("/shows/nope.mkv", 60, 24.0, None, None),
        (EPISODE, 60, 60.0, None, "no use for a 60 fps version"),
        (EPISODE, 60, 24.0, "ready", "already available in the quality menu"),
        (EPISODE, 60, 24.0, "rendering", "is rendering now"),
        (EPISODE, 60, 24.0, "none", "is not installed"),
    ],
)
def test_a_frame_rate_request_that_cannot_be_queued_says_why(
    client, library, probed, ai_files, tmp_path, monkeypatch, rel, fps, source_rate, state, flashed
):
    info = probed.probe_media(library / EPISODE.lstrip("/"))
    monkeypatch.setattr(probed, "probe_media", lambda _path: replace(info, frame_rate=source_rate))
    monkeypatch.setattr(pages.upscale, "MODEL_DIR", tmp_path / "no-models")
    monkeypatch.setattr(pages, "_start_upscale_service", lambda: pytest.fail("must not start"))
    if state:
        monkeypatch.setattr(
            pages.upscale,
            "frame_state",
            lambda *a, **k: {"fps": 60, "label": "60 fps", "variant": "60fps", "state": state},
        )

    response = client.post(
        f"/library/play{rel}/framerate/{fps}", data={"csrf_token": _csrf(client)}
    )

    assert pages.upscale.load_priority() == []
    if flashed is None:
        assert response.status_code == 404
        return
    assert response.status_code == 302
    with client.session_transaction() as session:
        assert flashed in session["_flashes"][-1][1]


def test_a_partial_frame_rate_render_shows_how_far_it_got_and_how_long_is_left(
    library, probed, tmp_path, monkeypatch
):
    upscale = pages.upscale
    source = library / EPISODE.lstrip("/")
    info = {"source": str(source), "height": 1080}
    media = replace(probed.probe_media(source), frame_rate=24.0)
    directory = upscale.chunk_dir(upscale.variant_path(library, source, "60fps"))
    _touch(directory / upscale.CONCAT_LIST)
    monkeypatch.setattr(pages, "_root", lambda: library)
    monkeypatch.setattr(
        upscale,
        "frame_state",
        lambda _root, _source, _height, fps, **_: (
            {"fps": fps, "variant": "60fps", "state": "rendering", "eta_seconds": 150}
            if fps == 60
            else None
        ),
    )
    monkeypatch.setattr(
        pages.streaming, "probe_partial", lambda _listing: replace(media, duration=75)
    )

    (state,) = pages._smooth_states(info, media, {})

    assert (state["partial_clock"], state["eta"]) == (pages._clock(75), "2 min")


def test_no_height_or_no_catalog_means_no_frame_rate_offer_or_advice(library, probed, monkeypatch):
    source = library / EPISODE.lstrip("/")
    media = replace(probed.probe_media(source), height=0)
    assert pages._smooth_states({"source": str(source), "height": None}, media, {}) == []
    monkeypatch.setattr(pages, "_catalog", lambda: None)
    assert pages._title_advice({"source": str(source)}) is None


def test_the_manage_page_reports_a_stalled_upscaler(client, ai_files, monkeypatch):
    assert "not making progress" not in client.get("/library/manage").get_data(as_text=True)
    monkeypatch.setattr(
        ai_files, "stall_note", lambda: {"attempts": 40, "since": 0.0, "title": "Seven"}
    )
    html = client.get("/library/manage").get_data(as_text=True)
    assert "not making progress" in html and "40 attempts" in html and "Seven" in html

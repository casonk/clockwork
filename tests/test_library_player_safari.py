"""The library player in Safari: the subtitle menu in and out of fullscreen.

Skipped unless ``CLOCKWORK_SAFARI_TARGET`` is set; run it with ``scripts/safari-test.sh``
(``docs/safari-testing.md``). A real app serves a two-episode library built in a temp directory.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time
from pathlib import Path
from urllib.parse import quote

import pytest
from werkzeug.serving import make_server

from tests.safari_support import WaitTimeout, open_page

TARGET = os.environ.get("CLOCKWORK_SAFARI_TARGET", "").strip()
pytestmark = pytest.mark.skipif(not TARGET, reason="set CLOCKWORK_SAFARI_TARGET to test in Safari")

SHOW = "shows/Demo Show (2020)/Season 01"
CLIP_SECONDS = 30
# Safari needs H.264 and AAC; which H.264 encoder ffmpeg has differs between systems.
H264_ENCODERS = ("libx264", "libopenh264", "h264_videotoolbox")

FULLSCREEN_ID = (
    "() => (document.fullscreenElement || document.webkitFullscreenElement || {}).id || ''"
)
MODES = "() => [...document.querySelectorAll('#player track')].map(t => t.track.mode)"
CUE = """() => [...document.querySelectorAll('#player track')]
  .filter(t => t.track.mode === 'showing')
  .flatMap(t => [...(t.track.activeCues || [])].map(c => c.text)).join('|')"""
MENU = """() => [...document.querySelectorAll('#captions-list button')].map(button => {
  const box = button.getBoundingClientRect();
  const hit = document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2);
  return {
    text: button.textContent.replace('✓ ', ''),
    onScreen: box.width > 0 && box.x >= 0 && box.y >= 0
      && box.right <= innerWidth && box.bottom <= innerHeight,
    clickable: hit === button,
  };
})"""
MENU_OPEN = "() => !document.getElementById('captions-list').hidden"
MENU_CLOSED = "() => document.getElementById('captions-list').hidden"


def _clip(path: Path) -> None:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.fail("ffmpeg is needed to make the test video")
    errors = []
    for encoder in H264_ENCODERS:
        result = subprocess.run(
            [ffmpeg, "-loglevel", "error", "-y"]
            + ["-f", "lavfi", "-i", "testsrc2=size=640x360:rate=24"]
            + ["-f", "lavfi", "-i", "sine=frequency=300"]
            + ["-t", str(CLIP_SECONDS), "-c:v", encoder, "-pix_fmt", "yuv420p", "-b:v", "300k"]
            + ["-c:a", "aac", "-movflags", "+faststart", str(path)],
            capture_output=True,
            text=True,
        )
        if result.returncode == 0:
            return
        errors.append(f"{encoder}: {result.stderr.strip()[-200:]}")
    pytest.fail("ffmpeg could not encode H.264:\n" + "\n".join(errors))


@pytest.fixture()
def player_url(tmp_path, monkeypatch):
    """The first episode's player page on a loopback server with nothing live behind it."""
    monkeypatch.setenv("CLOCKWORK_WEB_AUTOGENERATE_CRON", "0")
    monkeypatch.setenv("CLOCKWORK_WATCH_LOG_FILE", str(tmp_path / "watch-log.jsonl"))
    from web import app as web_app

    media = web_app.media_library
    pages = __import__("sys").modules[web_app.library_pages.import_name]
    root = tmp_path / "watch"
    season = root / SHOW
    season.mkdir(parents=True)
    first = season / "Demo_Show_S01E01_360p.mp4"
    _clip(first)
    shutil.copyfile(first, season / "Demo_Show_S01E02_360p.mp4")
    for episode in (1, 2):
        for language in ("en", "es"):
            (season / f"Demo_Show_S01E0{episode}_360p.{language}.srt").write_text(
                f"1\n00:00:00,000 --> 00:00:59,000\n{language} episode {episode}\n"
            )
    database = tmp_path / "library.sqlite"
    connection = media.connect(database)
    media.scan_library(
        root,
        connection,
        providers=[],
        prober=lambda _path: media.StreamInfo(width=640, height=360, video_codec="h264"),
    )
    connection.close()
    monkeypatch.setattr(media, "LIBRARY_ROOT", root)
    monkeypatch.setattr(media, "CATALOG_DB", database)
    monkeypatch.setattr(media, "RENAME_JOURNAL", tmp_path / "journal.jsonl")
    monkeypatch.setattr(pages.upscale, "note_playback", lambda **_kwargs: None)
    monkeypatch.setitem(web_app.app.config, "SECRET_KEY", "test-secret")
    server = make_server("127.0.0.1", 0, web_app.app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        path = quote(f"{SHOW}/{first.name}")
        yield f"http://127.0.0.1:{server.server_port}/library/play/{path}"
    finally:
        server.shutdown()
        thread.join(timeout=10)


@pytest.fixture()
def page(player_url):
    with open_page(TARGET) as browser:
        browser.open(player_url)
        browser.js("() => { localStorage.clear(); return true; }")
        browser.open(player_url)
        browser.wait("() => document.getElementById('player').readyState >= 1", timeout=60)
        yield browser


@pytest.fixture()
def shots(tmp_path):
    directory = Path(os.environ.get("CLOCKWORK_SAFARI_SHOTS") or tmp_path / "shots")
    directory.mkdir(parents=True, exist_ok=True)
    return lambda page, name: page.screenshot(directory / f"{TARGET}-{name}.png")


def _open_menu(page, shots, name):
    """Tap Subtitles. Tap once more only if the first tap never reached the page."""
    page.js(
        "() => { window.__clicks = []; if (!window.__recording) { window.__recording = true;"
        " document.addEventListener('click', e => window.__clicks.push("
        "(e.target.id || e.target.tagName) + ' @' + e.clientX + ',' + e.clientY), true); }"
        " return true; }"
    )
    for attempt in (1, 2):
        page.click("#captions")
        try:
            page.wait(MENU_OPEN, timeout=10)
            return
        except WaitTimeout:
            shots(page, f"{name}-menu-closed-{attempt}")
            clicks = page.js("() => window.__clicks")
            print(f"menu closed after tap {attempt}; clicks the page received: {clicks}")
            if clicks or attempt == 2:
                raise


def _check_menu(page, shots, name):
    _open_menu(page, shots, name)
    shots(page, name)
    items = page.js(MENU)
    assert [item["text"] for item in items] == ["Off", "en", "es"], items
    assert all(item["onScreen"] and item["clickable"] for item in items), items


def _pick(page, position):
    """Choose a menu row, counted from 1: Off, en, es."""
    page.click(f"#captions-list button:nth-child({position})")
    page.wait(MENU_CLOSED)


def _enter_fullscreen(page):
    page.click("#fullscreen")
    page.wait(f"() => ({FULLSCREEN_ID})() === 'stage'")
    time.sleep(1.5)  # let the system's transition finish before measuring positions


def _autoplay_into_next_episode(page):
    page.js("""() => {
          const video = document.getElementById('player');
          video.muted = true;
          video.play();
          return true;
        }""")
    page.wait("() => !document.getElementById('player').paused")
    page.js(
        "() => { const v = document.getElementById('player'); v.currentTime = v.duration - 1;"
        " return true; }"
    )
    # The player counts down before it swaps the next episode into the same page.
    page.wait(
        "() => location.pathname.includes('E02')"
        " && document.getElementById('player').readyState >= 1",
        timeout=60,
    )
    time.sleep(1)


def test_subtitle_menu_in_and_out_of_fullscreen(page, shots):
    _check_menu(page, shots, "window")
    page.click("#captions")
    page.wait(MENU_CLOSED)

    _enter_fullscreen(page)
    _check_menu(page, shots, "fullscreen")
    _pick(page, 3)
    assert page.js(MODES) == ["disabled", "showing"]
    page.wait(f"() => ({CUE})() === 'es episode 1'")

    _check_menu(page, shots, "fullscreen-spanish")
    _pick(page, 1)
    assert page.js(MODES) == ["disabled", "disabled"]
    assert page.js(FULLSCREEN_ID) == "stage"


def test_subtitle_menu_follows_autoplay_in_fullscreen(page, shots):
    _enter_fullscreen(page)
    _autoplay_into_next_episode(page)
    assert page.js(FULLSCREEN_ID) == "stage"

    _check_menu(page, shots, "next-episode")
    _pick(page, 3)
    assert page.js(MODES) == ["disabled", "showing"]
    page.wait(f"() => ({CUE})() === 'es episode 2'")


def test_fullscreen_button_still_works_after_autoplay(page):
    _enter_fullscreen(page)
    _autoplay_into_next_episode(page)
    page.click("#fullscreen")
    page.wait(f"() => ({FULLSCREEN_ID})() === ''")
    _enter_fullscreen(page)


@pytest.mark.parametrize(
    ("row", "modes"),
    [(1, ["disabled", "disabled"]), (3, ["disabled", "showing"])],
    ids=["off", "spanish"],
)
def test_subtitle_choice_carries_into_the_next_episode(page, row, modes):
    page.click("#captions")
    page.wait(MENU_OPEN)
    _pick(page, row)
    time.sleep(2)  # Safari may pick a track after the viewer has; the choice must stand
    assert page.js(MODES) == modes
    # Safari turns a `default` track back on when it selects again, so that mark follows too.
    defaults = "() => [...document.querySelectorAll('#player track')].map(t => t.default)"
    chosen = [mode == "showing" for mode in modes]
    assert page.js(defaults) == chosen
    # A timeline of what the browser does to the next episode's tracks, shown if this fails.
    page.js("""() => {
          const video = document.getElementById('player');
          window.__tracks = [];
          const note = event => window.__tracks.push([Math.round(performance.now()), event,
            video.readyState, [...video.querySelectorAll('track')]
              .map(t => (t.default ? '*' : '') + t.track.mode)].join(' '));
          video.textTracks.addEventListener('change', () => note('change'));
          ['loadstart', 'loadedmetadata', 'canplay', 'playing']
            .forEach(name => video.addEventListener(name, () => note(name)));
          return true;
        }""")
    _autoplay_into_next_episode(page)
    page.wait("() => document.getElementById('player').currentTime > 0.5")
    time.sleep(2)  # a browser that picks tracks late has done so by now
    assert page.js(MODES) == modes, "\n".join(page.js("() => window.__tracks"))
    assert page.js(defaults) == chosen


def test_file_links_name_the_next_episode_after_autoplay(page):
    link = """() => decodeURIComponent(
      document.querySelector('a[href*="download=1"]').getAttribute('href'))"""
    assert "S01E01" in page.js(link)
    _autoplay_into_next_episode(page)
    assert "S01E02" in page.js(link)


def _native_buttons(driver, words):
    """Buttons iPadOS shows whose label holds one of *words*, without the page's own button."""
    predicate = " OR ".join(f"label CONTAINS[c] '{word}'" for word in words)
    found = driver.find_elements(
        "-ios predicate string", f"type == 'XCUIElementTypeButton' AND ({predicate})"
    )
    return [item for item in found if "\U0001f4ac" not in (item.get_attribute("label") or "")]


@pytest.mark.skipif(TARGET != "ios-simulator", reason="needs the simulator's native controls")
@pytest.mark.parametrize("mode", ["window", "fullscreen"])
def test_record_safari_caption_menu(page, shots, mode):
    """Evidence, not a check: screenshot Safari's own caption menu, windowed and fullscreen.

    The menu is drawn by iPadOS, so the page cannot measure it. Compare the two screenshots, and
    tune the button search from the accessibility trees saved beside them. A step the system
    refuses skips the test.
    """
    from selenium.common.exceptions import WebDriverException

    if mode == "fullscreen":
        _enter_fullscreen(page)
    play = """() => {
      const video = document.getElementById('player');
      video.muted = true;
      video.play();
      return true;
    }"""
    page.js(play)
    page.wait("() => document.getElementById('player').currentTime > 0.3")
    driver = page.driver
    web_context = driver.current_context
    directory = Path(os.environ.get("CLOCKWORK_SAFARI_SHOTS") or ".")
    words = ("subtitle", "caption", "media selection")

    def record(name):
        shots(page, f"native-{mode}-{name}")
        tree = directory / f"native-{mode}-{name}.xml"
        tree.write_text(driver.page_source, encoding="utf-8")

    def summon_controls(name):
        """Tap the video off its centre button, screenshot at once, and look for the buttons."""
        driver.switch_to.context("NATIVE_APP")
        # Tap the screen itself. A web element tap on the video makes Appium calibrate with an
        # overlay in the document, which sits under a fullscreen element and never sees the tap.
        size = driver.get_window_size()
        driver.execute_script(
            "mobile: tap", {"x": size["width"] // 4, "y": size["height"] * 38 // 100}
        )
        time.sleep(0.5)
        record(name)
        return _native_buttons(driver, words) or _native_buttons(driver, ("more",))

    try:
        buttons = summon_controls("controls-playing")
        if not buttons:
            # Controls fade while playing; a paused video keeps them.
            driver.switch_to.context(web_context)
            page.js("() => { document.getElementById('player').pause(); return true; }")
            buttons = summon_controls("controls-paused")
        if not buttons:
            pytest.skip(f"no native caption button found; see native-{mode}-controls-*")
        buttons[-1].click()
        time.sleep(1.5)
        record("caption-menu")
    except WebDriverException as error:
        pytest.skip(f"the simulator refused a native step: {error.msg}")
    finally:
        driver.switch_to.context(web_context)

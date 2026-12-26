"""Web pages for the watch library: title details, playback, folder browsing, management.

The search page (/library) and its JSON API live in app.py; these pages build
on the same catalog (media_library.CATALOG_DB) and library root.
"""

from __future__ import annotations

import contextlib
import datetime
import json
import mimetypes
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

from flask import (
    Blueprint,
    Response,
    abort,
    current_app,
    flash,
    has_app_context,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    url_for,
)

try:
    from web import episode_guide, streaming, upscale, watch_log
    from web import media_library as ml
except ModuleNotFoundError:
    import episode_guide
    import media_library as ml
    import streaming
    import upscale
    import watch_log

library_pages = Blueprint("library_pages", __name__)

SYNC_UNIT = "clockwork-media-library"
# Containers and codecs most browsers play without transcoding.
_PLAYABLE_CONTAINERS = {".mp4", ".m4v", ".webm", ".mov"}
_PLAYABLE_CODECS = {"h264", "vp8", "vp9", "av1", None}
mimetypes.add_type("video/x-matroska", ".mkv")
mimetypes.add_type("text/vtt", ".vtt")


def _root() -> Path:
    return ml.LIBRARY_ROOT


def _resolve(rel: str) -> Path:
    """Map a library-relative path to disk, refusing anything outside or hidden."""
    rel = rel.strip("/")
    parts = Path(rel).parts
    if any(part in ("..", "") or part.startswith(".") for part in parts):
        abort(404)
    root = _root().resolve()
    path = (root / rel).resolve()
    if path != root and root not in path.parents:
        abort(404)
    if not path.exists():
        abort(404)
    return path


def _rel(path: Path) -> str:
    return str(path.resolve().relative_to(_root().resolve()))


def _delete_target(rel: str) -> Path:
    """Resolve a visible library entry without following a symlink on deletion."""
    rel = rel.strip("/")
    parts = Path(rel).parts
    if not parts or any(part in ("..", "") or part.startswith(".") for part in parts):
        abort(404)
    root = _root().resolve()
    path = root.joinpath(*parts)
    current = root
    for part in parts:
        current /= part
        if current.is_symlink():
            abort(404)
    if not path.exists() or path == root:
        abort(404)
    return path


def _catalog():
    if not ml.CATALOG_DB.exists():
        return None
    return ml.connect(ml.CATALOG_DB)


def _title_row(conn, folder: Path):
    if conn is None:
        return None
    for key in {str(_root() / _rel(folder)), str(folder)}:
        row = conn.execute("SELECT * FROM titles WHERE folder = ?", (key,)).fetchone()
        if row:
            return row
    return None


def _format_size(size: int | None) -> str:
    if not size:
        return ""
    gb = size / 1024**3
    return f"{gb:.1f} GB" if gb >= 1 else f"{size / 1024**2:.0f} MB"


def _companions(video: Path) -> list[dict[str, str]]:
    """Subtitles and audio tracks sharing the video's stem, with their language tag."""
    prefix = f"{video.stem}."
    found = []
    for sibling in sorted(video.parent.iterdir()):
        if (
            sibling.is_file()
            and sibling.name.startswith(prefix)
            and sibling.suffix.lower() in ml.COMPANION_EXTS
        ):
            tags = sibling.name[len(prefix) : -len(sibling.suffix)].split(".")
            label = ".".join(t for t in tags if t) or (
                "audio" if sibling.suffix.lower() in ml.AUDIO_EXTS else "subtitles"
            )
            found.append(
                {
                    "name": sibling.name,
                    "rel": _rel(sibling),
                    "label": label,
                    "kind": "audio" if sibling.suffix.lower() in ml.AUDIO_EXTS else "subtitle",
                }
            )
    return found


def _file_info(conn, video: Path) -> dict:
    row = None
    if conn is not None:
        for key in {str(_root() / _rel(video)), str(video)}:
            row = conn.execute("SELECT * FROM files WHERE path = ?", (key,)).fetchone()
            if row:
                break
    info = dict(row) if row else {}
    codec = info.get("video_codec")
    playable = video.suffix.lower() in _PLAYABLE_CONTAINERS and codec in _PLAYABLE_CODECS
    return {
        "name": video.name,
        "rel": _rel(video),
        # The path the catalog (and so the AI render queue) knows this file by.
        "source": info.get("path") or str(_root() / _rel(video)),
        "height": info.get("height"),
        "size": _format_size(video.stat().st_size),
        "quality": info.get("quality"),
        "video_codec": codec,
        "audio_codec": info.get("audio_codec"),
        "channels": info.get("channels"),
        "duration_min": round(info["duration_s"] / 60) if info.get("duration_s") else None,
        "season": info.get("season"),
        "episode": info.get("episode"),
        "playable": playable,
        "companions": _companions(video),
    }


def _title_dir(video: Path) -> Path:
    folder = video.parent
    while folder != _root().resolve() and (
        re.fullmatch(r"Season \d{2}", folder.name)
        or folder.name.lower() in ml.EXTRAS_DIRS
        or folder.name.lower().endswith(" extras")
    ):
        folder = folder.parent
    return folder


def _neighbours(video: Path) -> tuple[dict | None, dict | None]:
    """The previous and next video of the same title (episodes in order), if any."""
    title_dir = _title_dir(video)
    videos = ml._video_files(title_dir)
    if video not in videos:  # an extra: step through the other extras
        videos = [v for v in ml._video_files(title_dir, include_extras=True) if v not in videos]
    if video not in videos:
        return None, None
    index = videos.index(video)

    def entry(path: Path) -> dict:
        match = re.search(r"S(\d{2})E(\d{2,3})", path.name, re.IGNORECASE)
        label = f"S{match.group(1)}E{match.group(2)}" if match else path.stem
        return {"rel": _rel(path), "label": label, "name": path.name}

    previous = entry(videos[index - 1]) if index > 0 else None
    following = entry(videos[index + 1]) if index + 1 < len(videos) else None
    return previous, following


def _ai_snapshot() -> dict:
    """Render-queue state read once per page: worker status, requests, failures."""
    return {
        "status": upscale.read_status(),
        "priority": upscale.load_priority(),
        "failed": upscale.failure_notes(),
    }


def _clock(seconds: float) -> str:
    minutes, secs = divmod(int(seconds), 60)
    return (
        f"{minutes // 60}:{minutes % 60:02d}:{secs:02d}"
        if minutes >= 60
        else f"{minutes}:{secs:02d}"
    )


def _ai_state(info: dict, height: int | None, snapshot: dict) -> dict | None:
    state = upscale.render_state(_root(), Path(info["source"]), height, **snapshot)
    if state and state["state"] != "ready":
        partial = upscale.partial_render(_root(), Path(info["source"]), state["target"])
        if partial:
            # Chunks rendered so far can be watched while the rest renders.
            state["partial_seconds"] = partial[1]
            state["partial_clock"] = _clock(partial[1])
    if state and state.get("eta_seconds"):
        minutes = round(state["eta_seconds"] / 60)
        state["eta"] = (
            f"{minutes // 60} h {minutes % 60} min" if minutes >= 60 else f"{minutes} min"
        )
    return state


def _breadcrumbs(rel: str) -> list[dict[str, str]]:
    crumbs = [{"name": "watch", "rel": ""}]
    parts = Path(rel).parts if rel else ()
    for index, part in enumerate(parts):
        crumbs.append({"name": part, "rel": str(Path(*parts[: index + 1]))})
    return crumbs


# ---------------------------------------------------------------------------
# Title details
# ---------------------------------------------------------------------------


@library_pages.get("/api/library/episodes/<path:rel>")
def show_episodes(rel: str):
    """Compare the aired episode guide with videos already filed for one show."""
    parts = Path(rel).parts
    if len(parts) != 2 or parts[0] != ml.SHOWS:
        abort(404)
    folder = _resolve(rel)
    if not folder.is_dir():
        abort(404)
    match = re.match(r"^(?P<title>.+?)(?: \((?P<year>\d{4})\))?$", folder.name)
    assert match is not None
    show_id = request.args.get("show_id", "").strip()
    if show_id and not show_id.isdigit():
        return jsonify({"error": "Invalid show ID."}), 400
    try:
        result = episode_guide.episode_guide(
            folder,
            match.group("title"),
            int(match.group("year")) if match.group("year") else None,
            show_id=int(show_id) if show_id else None,
        )
    except episode_guide.GuideError as exc:
        return jsonify({"error": str(exc)}), 503
    response = jsonify(result)
    response.cache_control.max_age = 300
    return response


@library_pages.get("/api/library/show-summary/<path:rel>")
def show_summary(rel: str):
    """Lightweight show description for folder browsing when the catalog lacks one."""
    parts = Path(rel).parts
    if len(parts) != 2 or parts[0] != ml.SHOWS or not _resolve(rel).is_dir():
        abort(404)
    match = re.match(r"^(?P<title>.+?)(?: \((?P<year>\d{4})\))?$", parts[1])
    assert match is not None
    try:
        show = episode_guide.find_show(
            match.group("title"),
            int(match.group("year")) if match.group("year") else None,
        )
    except episode_guide.GuideError as exc:
        return jsonify({"error": str(exc)}), 503
    if show.get("ambiguous"):
        return jsonify({"ambiguous": True})
    rating = show.get("rating") or {}
    response = jsonify(
        {
            "rating": rating.get("average") if isinstance(rating, dict) else None,
            "description": episode_guide.plain_text(show.get("summary")),
            "source_url": show.get("url") or "",
        }
    )
    response.cache_control.max_age = 3600
    return response


@library_pages.get("/library/title/<path:rel>")
def title_page(rel: str):
    folder = _resolve(rel)
    if not folder.is_dir():
        abort(404)
    conn = _catalog()
    try:
        row = _title_row(conn, folder)
        meta = {}
        if row:
            meta = dict(row)
            for column in ("directors", "cast_members", "genres", "countries", "languages"):
                meta[column] = json.loads(meta.get(column) or "[]")
        files = [_file_info(conn, v) for v in ml._video_files(folder)]
    finally:
        if conn is not None:
            conn.close()
    match = re.match(r"^(?P<title>.+?)(?: \((?P<year>\d{4})\))?$", folder.name)
    title = meta.get("title") or (match.group("title") if match else folder.name)
    snapshot = _ai_snapshot()
    watched = watch_log.watched_for_title(watch_log.read(), title, files)
    for item in files:
        item["ai"] = _ai_state(item, item["height"], snapshot)
        seen = watched.get(item["rel"])
        item["watched"] = (
            {"views": seen["views"], "ago": watch_log.ago(seen["ts"])} if seen else None
        )
    kind = ml.SHOWS if _rel(folder).startswith(ml.SHOWS + "/") else ml.MOVIES
    seasons: dict[int, list[dict]] = {}
    if kind == ml.SHOWS:
        for item in files:
            seasons.setdefault(item["season"] or 0, []).append(item)
        for items in seasons.values():
            items.sort(key=lambda f: (f["episode"] or 0, f["name"]))
    resume = None
    if kind == ml.SHOWS:
        ordered = [e for _season, items in sorted(seasons.items()) for e in items]
        upcoming = watch_log.next_episode(ordered, watched)
        seen = [e for e in ordered if e["watched"]]
        last = max(seen, key=lambda e: watched[e["rel"]]["ts"]) if seen else None
        if upcoming and last:
            resume = {"label": "Continue", "item": upcoming, "last": last}
        elif last and ordered:
            resume = {
                "label": "All watched. Rewatch from the start",
                "item": ordered[0],
                "last": last,
            }
    elif files and files[0]["watched"]:
        resume = {"label": "Watched", "item": files[0]}
    extras = [
        {"name": v.name, "rel": _rel(v), "size": _format_size(v.stat().st_size)}
        for v in ml._video_files(folder, include_extras=True)
        if ml._in_extras(v, folder)
    ]
    genre = folder.parent.name if folder.parent.name in ml.GENRE_FOLDERS else None
    return render_template(
        "library-title.html",
        rel=_rel(folder),
        title=title,
        year=meta.get("year") or (match.group("year") if match else None),
        kind=kind,
        meta=meta,
        files=files,
        resume=resume,
        seasons=sorted(seasons.items()),
        extras=extras,
        genre=genre,
        genres=ml.GENRE_FOLDERS,
        ai_pending=sum(1 for f in files if f["ai"] and f["ai"]["state"] in ("none", "failed")),
        downloaded=(
            datetime.datetime.fromtimestamp(meta["downloaded_at"]).strftime("%Y-%m-%d")
            if meta.get("downloaded_at")
            else None
        ),
        breadcrumbs=_breadcrumbs(_rel(folder)),
    )


@library_pages.post("/library/delete/<path:rel>")
def delete(rel: str):
    path = _delete_target(rel)
    conn = _catalog()
    title_row = _title_row(conn, path) if path.is_dir() else None
    file_row = (
        conn.execute("SELECT folder FROM files WHERE path = ?", (str(path),)).fetchone()
        if conn is not None and path.is_file()
        else None
    )
    if path.is_dir():
        if title_row is None:
            if conn is not None:
                conn.close()
            abort(404)
        target_name = title_row["title"]
        parent_rel = _rel(path.parent)
        try:
            shutil.rmtree(path)
            if conn is not None:
                conn.execute("DELETE FROM titles WHERE folder = ?", (title_row["folder"],))
                conn.commit()
        finally:
            if conn is not None:
                conn.close()
        flash(f"Deleted {target_name}.", "success")
        return redirect(url_for("library_pages.browse", rel=parent_rel))
    if not path.is_file():
        if conn is not None:
            conn.close()
        abort(404)
    target_name = path.name
    try:
        path.unlink()
        if conn is not None:
            conn.execute("DELETE FROM files WHERE path = ?", (str(path),))
            if file_row:
                folder = Path(file_row["folder"])
                ml._summarize_title(conn, file_row["folder"], folder.name, time.time())
            conn.commit()
    finally:
        if conn is not None:
            conn.close()
    flash(f"Deleted {target_name}.", "success")
    if file_row:
        return redirect(url_for("library_pages.title_page", rel=_rel(Path(file_row["folder"]))))
    return redirect(url_for("library_pages.browse", rel=_rel(path.parent)))


@library_pages.post("/library/title/<path:rel>/genre")
def change_genre(rel: str):
    folder = _resolve(rel)
    genre = request.form.get("genre", "")
    conn = _catalog()
    try:
        target = ml.move_to_genre(_root(), _root() / _rel(folder), genre, conn)
    except (ValueError, FileExistsError, OSError) as exc:
        flash(f"Could not move: {exc}", "error")
        return redirect(url_for("library_pages.title_page", rel=rel))
    finally:
        if conn is not None:
            conn.close()
    flash(f"Moved to {genre}.", "success")
    return redirect(url_for("library_pages.title_page", rel=_rel(target)))


def _start_upscale_service() -> str:
    state = _systemctl_show(f"{upscale.SERVICE}.service", "ActiveState").get("ActiveState")
    if state == "active":
        return " AI upscaling is active."
    try:
        result = subprocess.run(
            ["systemctl", "--user", "start", "--no-block", f"{upscale.SERVICE}.service"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return f" Could not start AI upscaling: {exc}"
    if result.returncode:
        return f" Could not start AI upscaling: {result.stderr.strip()}"
    return " AI upscaling started."


@library_pages.post("/library/title/<path:rel>/upscale")
def request_title_upscale(rel: str):
    folder = _resolve(rel)
    if not folder.is_dir():
        abort(404)
    conn = _catalog()
    try:
        files = [_file_info(conn, v) for v in ml._video_files(folder)]
    finally:
        if conn is not None:
            conn.close()
    snapshot = _ai_snapshot()
    files.sort(key=lambda f: (f["season"] or 0, f["episode"] or 0, f["name"]))
    sources = []
    for item in files:
        state = _ai_state(item, item["height"], snapshot)
        if state and state["state"] in ("none", "failed"):
            sources.append(Path(item["source"]))
    queued = len(sources)
    if queued:
        upscale.request_renders(sources)
        start_note = _start_upscale_service()
        flash(
            f"Queued {queued} AI render{'s' if queued != 1 else ''} ahead of other requests and"
            " background library renders, in episode order." + start_note,
            "success",
        )
    else:
        flash("Nothing to render: every file is done, queued or already high resolution.")
    return redirect(url_for("library_pages.title_page", rel=_rel(folder)))


# ---------------------------------------------------------------------------
# Playback
# ---------------------------------------------------------------------------


@library_pages.get("/library/play/<path:rel>")
def play_page(rel: str):
    video = _resolve(rel)
    if not video.is_file() or video.suffix.lower() not in ml.VIDEO_EXTS:
        abort(404)
    conn = _catalog()
    try:
        info = _file_info(conn, video)
    finally:
        if conn is not None:
            conn.close()
    tracks = [
        c
        for c in info["companions"]
        if c["kind"] == "subtitle" and c["name"].lower().endswith((".srt", ".vtt"))
    ]
    media = streaming.probe_media(video)
    direct = streaming.plays_directly(media)
    embedded = [
        {"index": index, "label": f"{lang} (embedded)", "lang": lang}
        for index, lang in media.text_subtitles
    ]
    title_dir = _title_dir(video)
    qualities = [
        {
            "name": p.name,
            "label": (
                f"Original ({media.height}p{', direct' if direct else ''})"
                if p.height is None and media.height
                else p.label
            ),
            "kbps": p.maxrate_kbps + p.audio_kbps,
        }
        for p in (streaming.for_source(q, media) for q in streaming.available_profiles(media))
    ]
    # Experimental AI super-resolution renders, when the background job has made them.
    for label, _path in upscale.upscaled_versions(_root(), _root() / _rel(video)):
        variant = "ai-4k" if label == "AI 4K" else "ai-1080p"
        qualities.insert(0, {"name": variant, "label": f"✨ {label} (experimental)", "kbps": None})
    previous, following = _neighbours(video)
    snapshot = _ai_snapshot()
    ai = _ai_state(info, media.height or info["height"], snapshot)
    smooth = _smooth_states(info, media, snapshot)
    ready = [variant for variant, _path in upscale.frame_versions(_root(), _root() / _rel(video))]
    ready += [s["variant"] for s in smooth if s.get("partial_clock") and s["variant"] not in ready]
    # Listed after Original, so a smoothed version is never what plays unasked.
    after = next(i for i, q in enumerate(qualities) if q["name"] == "original") + 1
    for variant in reversed(ready):
        partial = next(
            (s for s in smooth if s["variant"] == variant and s["state"] != "ready"), None
        )
        note = f"cached to {partial['partial_clock']}" if partial else "experimental"
        label = f"≋ {upscale.variant_label(variant)} ({note})"
        qualities.insert(after, {"name": variant, "label": label, "kbps": None})
    if ai and ai.get("partial_seconds"):
        variant = "ai-4k" if ai["target"] == 2160 else "ai-1080p"
        ai["variant"] = variant
        qualities.insert(
            0,
            {
                "name": variant,
                "label": f"✨ {ai['label']} (cached to {ai['partial_clock']})",
                "kbps": None,
            },
        )
    return render_template(
        "library-play.html",
        info=info,
        tracks=tracks,
        embedded=embedded,
        direct=direct,
        media=media,
        qualities=qualities,
        title_rel=_rel(title_dir),
        title_name=title_dir.name,
        previous=previous,
        following=following,
        ai=ai,
        live=[q for q in qualities if q["name"] != "original" and q["name"] in streaming.PROFILES],
        smooth=smooth,
        advice=_title_advice(info),
        frame_rates=[rate for rate in streaming.FRAME_RATES if (media.frame_rate or 99) > rate],
    )


def _title_advice(info: dict):
    """The title's render priority and viewing recommendation, if it is catalogued."""
    conn = _catalog()
    if conn is None:
        return None
    try:
        row = conn.execute(
            "SELECT t.category, t.genres FROM files f JOIN titles t ON t.folder = f.folder"
            " WHERE f.path = ?",
            (info["source"],),
        ).fetchone()
    finally:
        conn.close()
    return upscale.title_priority(row) if row else None


def _smooth_states(info: dict, media, snapshot: dict) -> list[dict]:
    """The higher frame rate versions this video could have, and where each stands."""
    height = media.height or info["height"]
    if not height:
        return []
    source = Path(info["source"])
    states = []
    for fps in upscale.interpolate.TARGETS:
        if not upscale.interpolate.worth_interpolating(media.frame_rate or 0, fps):
            continue
        state = upscale.frame_state(_root(), source, height, fps, **snapshot)
        if state is None:
            continue
        if state["state"] != "ready":
            partial = upscale.variant_path(_root(), source, state["variant"])
            listing = upscale.chunk_dir(partial) / upscale.CONCAT_LIST
            if listing.is_file():
                state["partial_clock"] = _clock(streaming.probe_partial(listing).duration)
        if state.get("eta_seconds"):
            state["eta"] = f"{max(round(state['eta_seconds'] / 60), 1)} min"
        states.append(state)
    return states


@library_pages.post("/library/play/<path:rel>/framerate/<int:fps>")
def request_frame_rate(rel: str, fps: int):
    video = _resolve(rel)
    if not video.is_file() or video.suffix.lower() not in ml.VIDEO_EXTS:
        abort(404)
    if fps not in upscale.interpolate.TARGETS:
        abort(404)
    conn = _catalog()
    try:
        info = _file_info(conn, video)
    finally:
        if conn is not None:
            conn.close()
    media = streaming.probe_media(video)
    state = next((s for s in _smooth_states(info, media, _ai_snapshot()) if s["fps"] == fps), None)
    if state is None:
        flash(f"This video has no use for a {fps} fps version.")
    elif state["state"] == "ready":
        flash(f"{state['label']} is already available in the quality menu.", "success")
    elif state["state"] == "rendering":
        flash(f"{state['label']} is rendering now.", "success")
    elif not (upscale.MODEL_DIR / upscale.interpolate.WEIGHTS).is_file():
        flash(f"The interpolation model {upscale.interpolate.WEIGHTS} is not installed.", "error")
    else:
        key = upscale.fps_key(info["source"], fps)
        position = upscale.request_render(key)
        ahead = "next" if position == 0 else f"after {position} other request(s)"
        start_note = _start_upscale_service()
        flash(f"{state['label']} queued {ahead}." + start_note, "success")
    return redirect(url_for("library_pages.play_page", rel=_rel(video)))


def _log_view(video: Path, position: float, duration: float, source: str = "viewer"):
    conn = _catalog()
    try:
        info = _file_info(conn, video)
    finally:
        if conn is not None:
            conn.close()
    event = watch_log.record(
        watch_log.default_file(),
        rel=_rel(video),
        title=_title_dir(video).name,
        filename=video.name,
        position=position,
        duration=duration,
        season=info.get("season"),
        episode=info.get("episode"),
        source=source,
    )
    hook = current_app.config.get("CLOCKWORK_WATCH_EVENT_HOOK") if has_app_context() else None
    if event is not None and callable(hook):
        try:
            hook(event)
        except (OSError, RuntimeError, ValueError):
            current_app.logger.exception("could not synchronize watched movie to To Watch")
    return event


@library_pages.post("/library/play/<path:rel>/watched")
def log_watched(rel: str):
    """The viewer reports a (nearly) finished video; log it so the To Watch list can show it."""
    video = _resolve(rel)
    if not video.is_file() or video.suffix.lower() not in ml.VIDEO_EXTS:
        abort(404)
    payload = request.get_json(silent=True) or {}
    try:
        position, duration = float(payload.get("position", 0)), float(payload.get("duration", 0))
    except (TypeError, ValueError):
        abort(400)
    event = _log_view(video, position, duration)
    return jsonify({"logged": event is not None})


@library_pages.post("/library/play/<path:rel>/active")
def note_playback_active(rel: str):
    """A player heartbeat keeps background upscaling off the library disk."""
    video = _resolve(rel)
    if not video.is_file() or video.suffix.lower() not in ml.VIDEO_EXTS:
        abort(404)
    upscale.note_playback(video=_root() / _rel(video))
    return "", 204


@library_pages.post("/library/play/<path:rel>/upscale")
def request_upscale(rel: str):
    video = _resolve(rel)
    if not video.is_file() or video.suffix.lower() not in ml.VIDEO_EXTS:
        abort(404)
    conn = _catalog()
    try:
        info = _file_info(conn, video)
    finally:
        if conn is not None:
            conn.close()
    height = info["height"] or streaming.probe_media(video).height
    state = _ai_state(info, height, _ai_snapshot())
    if state is None:
        flash("This video is already high resolution; there is no AI version to make.")
    elif state["state"] == "ready":
        flash(f"{state['label']} is already available in the quality menu.", "success")
    elif state["state"] == "rendering":
        flash(f"{state['label']} is rendering now.", "success")
    else:
        position = upscale.request_render(Path(info["source"]))
        ahead = "next" if position == 0 else f"after {position} other request(s)"
        start_note = _start_upscale_service()
        flash(
            f"{state['label']} queued {ahead} of other requests and background renders; it starts"
            " once the current render yields." + start_note,
            "success",
        )
    return redirect(url_for("library_pages.play_page", rel=_rel(video)))


def _variant_arg() -> str:
    variant = request.args.get("v", "")
    if variant and not upscale.VARIANT.fullmatch(variant):
        abort(404)
    return variant


def _stream_source(rel: str) -> Path:
    """The library file, or its AI-upscaled render when ?v=ai-4k|ai-1080p asks for it."""
    video = _resolve(rel)
    if not video.is_file() or video.suffix.lower() not in ml.VIDEO_EXTS:
        abort(404)
    variant = _variant_arg()
    if variant:
        rendered = upscale.variant_path(_root(), _root() / _rel(video), variant)
        if rendered.is_file():
            return rendered
        # Still rendering: stream the chunks finished so far.
        listing = upscale.chunk_dir(rendered) / upscale.CONCAT_LIST
        if not listing.is_file() or streaming.probe_partial(listing).duration <= 0:
            abort(404)
        return listing
    return video


def _quality_arg() -> str:
    name = request.args.get("q", streaming.DEFAULT_PROFILE)
    if name not in streaming.PROFILES:
        abort(404)
    return name


def _fps_arg() -> int | None:
    value = request.args.get("f", "")
    if not value:
        return None
    if value not in map(str, streaming.FRAME_RATES):
        abort(404)
    return int(value)


def _playing(rel: str) -> Path:
    """Note that this video is playing and return its library path."""
    video = _root() / _rel(_resolve(rel))
    upscale.note_playback(video=video)
    return video


def _unrendered(source: Path, video: Path) -> tuple[float, float] | None:
    """(rendered, total) seconds when ``source`` is a render that stops short of the video."""
    if source.suffix != streaming.PARTIAL_SUFFIX:
        return None
    rendered = streaming.probe_partial(source).duration
    total = streaming.probe_media(video).duration
    return (rendered, total) if total > rendered + 1 else None


def _continue_render(video: Path, variant: str) -> None:
    """Picking a half-made version in the player asks for the rest of it."""
    rate = re.search(r"(\d+)fps$", variant)
    key = upscale.fps_key(video, int(rate.group(1))) if rate else str(video)
    if upscale.load_priority()[:1] != [key]:
        upscale.request_render(key if rate else video)


@library_pages.get("/library/stream/<path:rel>/index.m3u8")
def stream_playlist(rel: str):
    video = _playing(rel)
    quality = _quality_arg()
    variant = _variant_arg()
    fps = _fps_arg()
    source = _stream_source(rel)
    session = streaming.manager().session(source, quality, fps)
    duration = session.info.duration
    if source.suffix == streaming.PARTIAL_SUFFIX:
        _continue_render(video, variant)
        short = _unrendered(source, video)
        duration = short[1] if short else duration
    suffix = f"?q={quality}" + (f"&v={variant}" if variant else "") + (f"&f={fps}" if fps else "")
    playlist = streaming.vod_playlist(duration, lambda i: f"seg/{i}.ts{suffix}")
    return Response(
        playlist,
        mimetype="application/vnd.apple.mpegurl",
        headers={"Cache-Control": "no-store"},
    )


_SEGMENTS_SEEN: dict[str, set[int]] = {}
_SEGMENTS_LOCK = threading.Lock()
_FALLBACK_COVERAGE = (
    0.85  # share of the segments that must have streamed, so a seek to the end is not a view
)
_FALLBACK_TAIL = 2  # only the last segments trigger it, long after the viewer's own 90% report


def _note_segment(rel: str, index: int, duration: float) -> None:
    """Server-side fallback for the viewer's report: log a view once the stream has run to the end.

    The viewer reports at 90%; that report normally lands first and this one is then deduplicated
    by ``watch_log.record``. It only counts when a stale or closed tab never sent its own.
    """
    total = streaming.segment_count(duration)
    with _SEGMENTS_LOCK:
        seen = _SEGMENTS_SEEN.setdefault(rel, set())
        seen.add(index)
        if len(_SEGMENTS_SEEN) > 32:
            _SEGMENTS_SEEN.pop(next(iter(_SEGMENTS_SEEN)))
        covered = len(seen) >= _FALLBACK_COVERAGE * total
    if covered and index >= total - _FALLBACK_TAIL:
        with contextlib.suppress(OSError):
            _log_view(_resolve(rel), duration, duration, source="stream")


@library_pages.get("/library/stream/<path:rel>/seg/<int:index>.ts")
def stream_segment(rel: str, index: int):
    video = _playing(rel)
    source = _stream_source(rel)
    quality = _quality_arg()
    fps = _fps_arg()
    short = _unrendered(source, video)
    if short and (index + 1) * streaming.SEGMENT_SECONDS > short[0] + 0.5:
        # Past what is rendered so far: the original, scaled to match, until it catches up.
        header = streaming.partial_header(source)
        rate = re.search(r"(\d+)fps$", _variant_arg())
        picture = {"fps": fps or (int(rate.group(1)) if rate else None)}
        picture["fill"] = int(header["height"])
        source = video
    else:
        picture = {"fps": fps}
    segment = streaming.manager().segment(source, index, quality, **picture)
    if segment is None:
        abort(503, description="The segment could not be transcoded in time.")
    total = (
        short[1] if short else streaming.manager().session(source, quality, **picture).info.duration
    )
    _note_segment(rel, index, total)
    return send_file(segment, mimetype="video/mp2t", max_age=0 if short else 3600)


@library_pages.get("/library/stream/<path:rel>/sub/<int:index>.vtt")
def stream_subtitle(rel: str, index: int):
    vtt = streaming.subtitle_vtt(_stream_source(rel), index)
    if vtt is None:
        abort(503, description="The subtitles could not be extracted.")
    return Response(vtt, mimetype="text/vtt")


@library_pages.get("/library/media/<path:rel>")
def media_file(rel: str):
    path = _resolve(rel)
    if not path.is_file() or path.suffix.lower() not in ml.VIDEO_EXTS | ml.COMPANION_EXTS:
        abort(404)
    download = request.args.get("download") == "1"
    if not download and path.suffix.lower() in ml.VIDEO_EXTS:
        upscale.note_playback(video=_root() / _rel(path))
    # conditional=True answers Range requests, which seeking in <video> needs.
    return send_file(path, conditional=True, as_attachment=download, download_name=path.name)


def srt_to_vtt(text: str) -> str:
    body = text.lstrip("﻿").replace("\r\n", "\n")
    body = re.sub(r"(\d{2}:\d{2}:\d{2}),(\d{3})", r"\1.\2", body)
    return "WEBVTT\n\n" + body


@library_pages.get("/library/subtitle/<path:rel>")
def subtitle_vtt(rel: str):
    path = _resolve(rel)
    if not path.is_file() or path.suffix.lower() not in (".srt", ".vtt"):
        abort(404)
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("latin-1")
    if path.suffix.lower() == ".srt":
        text = srt_to_vtt(text)
    return Response(text, mimetype="text/vtt")


# ---------------------------------------------------------------------------
# Folder browser
# ---------------------------------------------------------------------------


@library_pages.get("/library/browse/")
@library_pages.get("/library/browse/<path:rel>")
def browse(rel: str = ""):
    path = _resolve(rel) if rel else _root()
    if not path.is_dir():
        abort(404)
    conn = _catalog()
    try:
        title_rows = (
            {
                row["folder"]: {
                    "title": row["title"],
                    "rating": row["rating"],
                    "description": row["plot"] or ", ".join(json.loads(row["genres"] or "[]")[:4]),
                    "has_plot": bool(row["plot"]),
                    "kind": row["kind"],
                }
                for row in conn.execute(
                    "SELECT folder, kind, title, rating, plot, genres FROM titles"
                )
            }
            if conn
            else {}
        )
    finally:
        if conn is not None:
            conn.close()
    dirs, files = [], []
    for child in sorted(path.iterdir(), key=lambda p: p.name.lower()):
        if child.name.startswith("."):
            continue
        child_rel = _rel(child)
        if child.is_dir():
            dirs.append(
                {
                    "name": child.name,
                    "rel": child_rel,
                    "is_title": str(_root() / child_rel) in title_rows,
                    "meta": title_rows.get(str(_root() / child_rel)),
                    "count": sum(1 for c in child.iterdir() if not c.name.startswith(".")),
                }
            )
        elif child.is_file():
            parsed = ml.parse_release_name(child.name)
            files.append(
                {
                    "name": child.name,
                    "rel": child_rel,
                    "size": _format_size(child.stat().st_size),
                    "video": child.suffix.lower() in ml.VIDEO_EXTS,
                    "season": parsed.season,
                    "episode": parsed.episode,
                }
            )
    title_meta = next(
        (
            meta
            for folder, meta in title_rows.items()
            if path == Path(folder).resolve() or Path(folder).resolve() in path.parents
        ),
        None,
    )
    if title_meta:
        watched = watch_log.watched_for_title(watch_log.read(), title_meta["title"], files)
        for item in files:
            seen = watched.get(item["rel"])
            item["watched"] = (
                {"views": seen["views"], "ago": watch_log.ago(seen["ts"])} if seen else None
            )
    current_meta = title_rows.get(str(_root() / rel)) if rel else None
    is_title = current_meta is not None
    return render_template(
        "library-browse.html",
        rel=rel,
        dirs=dirs,
        files=files,
        is_title=is_title,
        current_meta=current_meta,
        title_meta=title_meta,
        breadcrumbs=_breadcrumbs(rel),
    )


# ---------------------------------------------------------------------------
# Management
# ---------------------------------------------------------------------------


def _systemctl_show(unit: str, *props: str) -> dict[str, str]:
    try:
        result = subprocess.run(
            ["systemctl", "--user", "show", unit, *[f"-p{p}" for p in props]],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return {}
    return dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)


def _recent_log(lines: int = 8) -> list[str]:
    try:
        result = subprocess.run(
            [
                "journalctl",
                "--user",
                "-u",
                f"{SYNC_UNIT}.service",
                "-n",
                str(lines),
                "--no-pager",
                "-o",
                "short-iso",
            ],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    return [line for line in result.stdout.splitlines() if line and not line.startswith("--")]


@library_pages.get("/library/manage")
def manage_page():
    tracked, _error = ml.tracked_names(_root())
    conn = _catalog()
    try:
        attention = ml.needs_attention(_root(), conn, tracked)
        totals = (
            dict(
                conn.execute(
                    "SELECT COUNT(*) AS titles, COALESCE(SUM(file_count), 0) AS files,"
                    " COALESCE(SUM(size_bytes), 0) AS size FROM titles"
                ).fetchone()
            )
            if conn
            else {"titles": 0, "files": 0, "size": 0}
        )
    finally:
        if conn is not None:
            conn.close()
    service = _systemctl_show(
        f"{SYNC_UNIT}.service", "ActiveState", "Result", "ExecMainExitTimestamp"
    )
    timer = _systemctl_show(f"{SYNC_UNIT}.timer", "ActiveState", "NextElapseUSecRealtime")
    upscale_root = _root() / upscale.UPSCALED_DIR
    # Finished renders only: a render in progress keeps its chunks in *.chunks/.
    rendered = (
        [p for p in upscale_root.rglob("*.mkv") if not p.parent.name.endswith(".chunks")]
        if upscale_root.is_dir()
        else []
    )
    ai = {
        "status": upscale.read_status(),
        "service": _systemctl_show(f"{upscale.SERVICE}.service", "ActiveState", "LoadState"),
        "rendered": len(rendered),
        "rendered_size": _format_size(sum(p.stat().st_size for p in rendered)),
        "failed": len(upscale.load_failed()),
        "stall": upscale.stall_note(),
    }
    if ai["stall"]:
        since = datetime.datetime.fromtimestamp(ai["stall"]["since"])
        ai["stall"]["since_text"] = since.strftime("%a %d %b %H:%M")
    return render_template(
        "library-manage.html",
        attention=attention,
        totals={**totals, "size": _format_size(totals["size"])},
        service=service,
        timer=timer,
        log=_recent_log(),
        batches=ml.recent_batches(ml.RENAME_JOURNAL),
        ai=ai,
        journal=str(ml.RENAME_JOURNAL),
    )


@library_pages.post("/library/manage/sync")
def start_sync():
    try:
        result = subprocess.run(
            ["systemctl", "--user", "start", "--no-block", f"{SYNC_UNIT}.service"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        flash(f"Could not start the sync: {exc}", "error")
        return redirect(url_for("library_pages.manage_page"))
    if result.returncode:
        flash(f"Could not start the sync: {result.stderr.strip()}", "error")
    else:
        flash("Sync started; refresh in a minute to see the result.", "success")
    return redirect(url_for("library_pages.manage_page"))


@library_pages.post("/library/manage/upscale/<action>")
def control_upscale(action: str):
    if action not in ("start", "stop"):
        abort(404)
    try:
        result = subprocess.run(
            ["systemctl", "--user", action, "--no-block", f"{upscale.SERVICE}.service"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        flash(f"Could not {action} AI upscaling: {exc}", "error")
        return redirect(url_for("library_pages.manage_page"))
    if result.returncode:
        flash(f"Could not {action} AI upscaling: {result.stderr.strip()}", "error")
    else:
        flash(f"AI upscaling {'started' if action == 'start' else 'stopping'}.", "success")
    return redirect(url_for("library_pages.manage_page"))

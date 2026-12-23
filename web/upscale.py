"""Experimental AI super-resolution of library videos, rendered ahead of time.

A long-running worker walks the catalog by title priority (animation last), then
lowest resolution and newest download first, and renders an upscaled copy of every video:
sources up to 576 lines become 1080p, 720p and 1080p sources become 4K. Each
frame goes through a Real-ESRGAN compact network on the GPU at 4x, then is
resized to the exact target. Animation uses realesr-animevideov3, everything
else realesr-general-x4v3. Each video then gets a 60 fps version
(web/interpolate.py); 120 fps is made only on request.

Outputs are HEVC with the source audio as AAC, under a hidden
``<library>/.upscaled/`` tree that mirrors the library, so organizing and
naming are unaffected; the player streams them through web/streaming.py.

Rendering is chunked: one decoder streams the whole video, and the output is
encoded in chunks of whole 6-second streaming segments, sized for about a
minute of GPU work each, into ``<output>.chunks/`` with a manifest. Between
chunks the encoder is closed and the worker rests, so the GPU really idles
(an open NVENC session keeps it at ~120 W); a stop or restart loses at most
the chunk in progress, and the next run resumes from the manifest. The
finished chunks are joined and the audio encoded once from the source. The
worker stops starting new renders once free space on the library disk would
drop below CLOCKWORK_UPSCALE_MIN_FREE_GB, and checks again hourly.

The worker needs PyTorch, spandrel and the model weights, which live outside
the repo (see README). Everything except ``Renderer`` imports without them, so
the web app can read status and outputs.

    <venv>/bin/python web/upscale.py run      # render until done or disk floor
    python3 web/upscale.py queue               # show what would be rendered

Each render can instead run in a K3s pod: CLOCKWORK_UPSCALE_RENDERER names a
launcher that replaces the ``upscale.py render-one`` child (web/upscale_pod.py,
installed by deploy/deploy.sh --mode k3s up; see docs/deployment.md).
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import math
import os
import queue
import re
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict, dataclass, replace
from fractions import Fraction
from pathlib import Path
from typing import Any

try:
    from web import ecu, interpolate
    from web import media_library as ml
except ModuleNotFoundError:
    import ecu
    import interpolate
    import media_library as ml

UPSCALED_DIR = ".upscaled"
MODEL_DIR = Path(
    os.environ.get(
        "CLOCKWORK_UPSCALE_MODELS", Path.home() / ".cache" / "clockwork" / "upscale-models"
    )
)
STATUS_FILE = Path(
    os.environ.get(
        "CLOCKWORK_UPSCALE_STATUS",
        Path.home() / ".cache" / "clockwork" / "upscale-status.json",
    )
)
# Render attempts in a row that saved nothing; with enough of them over enough time the
# upscaler is reported as stalled. A single busy evening or one long pause is neither.
STALL_FILE = STATUS_FILE.with_name("upscale-stall.json")
STALL_ATTEMPTS = 5
STALL_SECONDS = 6 * 3600
PAUSE_FILE = Path(
    os.environ.get(
        "CLOCKWORK_UPSCALE_PAUSE_FILE",
        Path.home() / ".cache" / "clockwork" / "upscale-pause",
    )
).expanduser()
PAUSED_FILE = Path(
    os.environ.get(
        "CLOCKWORK_UPSCALE_PAUSED_FILE",
        Path.home() / ".cache" / "clockwork" / "upscale-paused",
    )
).expanduser()
FAILED_FILE = Path(
    os.environ.get(
        "CLOCKWORK_UPSCALE_FAILED", ml.BASE_DIR / "config" / "media-library-upscale-failed.json"
    )
)
# Failed renders waiting to be tried again, and how often each has been.
RETRY_FILE = Path(
    os.environ.get(
        "CLOCKWORK_UPSCALE_RETRIES", ml.BASE_DIR / "config" / "media-library-upscale-retries.json"
    )
)
# Minutes to wait before each automatic retry; after the last, a failed video waits to be
# asked for. Empty turns automatic retries off.
RETRY_DELAY_MAX_MIN = 525600.0  # a year; far larger values overflow the clock


def parse_retry_delays(text: str) -> tuple[float, ...]:
    """The delays in ``CLOCKWORK_UPSCALE_RETRY_DELAYS``; ValueError says what to fix."""
    delays = []
    for part in filter(None, (piece.strip() for piece in text.split(","))):
        try:
            minutes = float(part)
        except ValueError:
            minutes = math.nan
        if not 0 < minutes <= RETRY_DELAY_MAX_MIN:  # also false for nan
            raise ValueError(
                f"CLOCKWORK_UPSCALE_RETRY_DELAYS: {part!r} is not a number of minutes above 0 and "
                f"at most {RETRY_DELAY_MAX_MIN:.0f}; use a list such as 15,60,360,1440, "
                "or leave it empty to turn retries off"
            )
        delays.append(minutes)
    return tuple(delays)


# A bad value must not stop the web app from importing this module; the worker refuses to start.
RETRY_DELAYS_ERROR = ""
try:
    RETRY_DELAYS_MIN = parse_retry_delays(
        os.environ.get("CLOCKWORK_UPSCALE_RETRY_DELAYS", "15,60,360,1440")
    )
except ValueError as exc:
    RETRY_DELAYS_MIN, RETRY_DELAYS_ERROR = (), str(exc)
    print(RETRY_DELAYS_ERROR, file=sys.stderr)
# Videos someone asked for from the player, rendered before the rest of the queue.
PRIORITY_FILE = Path(
    os.environ.get(
        "CLOCKWORK_UPSCALE_PRIORITY",
        ml.BASE_DIR / "config" / "media-library-upscale-priority.json",
    )
)
WORK_DIR = Path(
    os.environ.get(
        "CLOCKWORK_UPSCALE_WORK_DIR", Path.home() / ".cache" / "clockwork" / "upscale-work"
    )
).expanduser()
WORK_MIN_FREE_GB = float(os.environ.get("CLOCKWORK_UPSCALE_WORK_MIN_FREE_GB", "100"))
PLAYBACK_FILE = Path(
    os.environ.get(
        "CLOCKWORK_LIBRARY_PLAYBACK_FILE",
        Path.home() / ".cache" / "clockwork" / "library-playback",
    )
).expanduser()
PLAYBACK_TIMEOUT_SECONDS = float(os.environ.get("CLOCKWORK_LIBRARY_PLAYBACK_TIMEOUT", "45"))
MIN_FREE_GB = float(os.environ.get("CLOCKWORK_UPSCALE_MIN_FREE_GB", "1000"))
# A folder on a second disk that takes new renders once the library disk is at its floor.
# Empty: no overflow. It must exist; nothing creates it, so an unmounted disk is not filled in.
OVERFLOW_DIR = (
    Path(os.environ["CLOCKWORK_UPSCALE_OVERFLOW_DIR"]).expanduser()
    if os.environ.get("CLOCKWORK_UPSCALE_OVERFLOW_DIR")
    else None
)
OVERFLOW_MIN_FREE_GB = float(os.environ.get("CLOCKWORK_UPSCALE_OVERFLOW_MIN_FREE_GB", "500"))
SERVICE = "clockwork-upscale"

ANIMATION_MODEL = "realesr-animevideov3.pth"
LIVE_ACTION_MODEL = "realesr-general-x4v3.pth"
# Weak-denoise twin of the live-action model. Blending the two keeps film grain
# and skin texture that the full-strength model smooths into a waxy look.
LIVE_ACTION_WEAK_DENOISE = "realesr-general-wdn-x4v3.pth"
DENOISE = float(os.environ.get("CLOCKWORK_UPSCALE_DENOISE", "0.5"))
# Chunks are whole streaming segments (web/streaming.py SEGMENT_SECONDS), sized
# so one takes about CHUNK_WORK_SECONDS of GPU work, between these bounds.
SEGMENT_SECONDS = 6
CHUNK_WORK_SECONDS = float(os.environ.get("CLOCKWORK_UPSCALE_CHUNK_WORK_SECONDS", "60"))
MIN_CHUNK_SECONDS, MAX_CHUNK_SECONDS, FIRST_CHUNK_SECONDS = 6, 120, 12
MANIFEST = "manifest.json"
# Resuming: seek this far before the next frame, then find it by the content of
# the frames before it. Timestamp seeking alone lands a frame early or late
# depending on the container.
RESUME_LOOKBACK_SECONDS = 20
TAIL_FRAMES = 4
# Output bitrate assumptions for the disk check, in megabits per second.
ESTIMATED_MBPS = {1080: 6.0, 2160: 20.0}
# Higher frame rates cost less than their frame count: the in-between frames compress well.
FPS_BITRATE_FACTOR = {60: 1.6, 120: 2.4}
# 120 fps stops at 1080p: 4K at 120 is beyond what the H.264 stream to browsers can carry.
MAX_120_HEIGHT = 1080
INTERPOLATION_MODEL = "rife-v4.25"


@dataclass(frozen=True)
class Job:
    source: Path
    output: Path
    source_height: int
    target_height: int
    model: str
    duration: float
    title: str
    # A frame-rate render: the target rate (60 or 120; 0 for super-resolution) and
    # the file its frames come from. Audio and timing still come from ``source``.
    fps: int = 0
    input: Path | None = None
    # A background render stops here: the read-ahead cache a viewer needs before the
    # rest can be rendered while they watch. 0 renders the whole video.
    head_s: float = 0.0
    # The overflow folder, when this render's new files go there (see ``place``).
    store: Path | None = None

    @property
    def key(self) -> str:
        """How the request and failure lists name this job."""
        return fps_key(self.source, self.fps) if self.fps else str(self.source)

    @property
    def frames_from(self) -> Path:
        return self.input or self.source

    @property
    def estimated_bytes(self) -> int:
        mbps = ESTIMATED_MBPS[2160 if self.target_height > 1200 else 1080]
        mbps *= FPS_BITRATE_FACTOR.get(self.fps, 1.0)
        return int(mbps * 1_000_000 / 8 * (self.head_s or self.duration))


def fps_key(source: Path | str, fps: int) -> str:
    return f"{source}#{fps}fps"


def parse_key(key: str) -> tuple[str, int]:
    """(source, target frame rate) of a request; 0 for a super-resolution one."""
    match = re.fullmatch(r"(.+)#(\d+)fps", key, re.DOTALL)
    if match and int(match.group(2)) in interpolate.TARGETS:
        return match.group(1), int(match.group(2))
    return key, 0


class YieldToRequest(Exception):
    """The background render saved its last chunk for an on-demand request."""


def target_height(source_height: int | None) -> int | None:
    """1080p for SD sources, 4K for 720p/1080p, nothing for sources already above."""
    if not source_height:
        return None
    if source_height <= 576:
        return 1080
    if source_height < 1200:
        return 2160
    return None


def output_path(root: Path, source: Path, height: int) -> Path:
    rel = source.relative_to(root)
    label = "4k" if height == 2160 else f"{height}p"
    return root / UPSCALED_DIR / rel.parent / f"{rel.stem}.ai-{label}.mkv"


# Names a render's ``?v=`` variant: also the part of its file name before ``.mkv``.
VARIANT = re.compile(r"ai-(?:4k|1080p)|(?:ai-(?:4k|1080p)-)?(?:60|120)fps")


def variant_path(root: Path, source: Path, variant: str) -> Path:
    if not VARIANT.fullmatch(variant):
        raise ValueError(f"unknown variant {variant!r}")
    rel = source.relative_to(root)
    return root / UPSCALED_DIR / rel.parent / f"{rel.stem}.{variant}.mkv"


def variant_label(variant: str) -> str:
    parts = []
    if variant.startswith("ai-"):
        parts.append("AI 4K" if variant.startswith("ai-4k") else "AI 1080p")
    if variant.endswith("fps"):
        parts.append(f"{variant.removesuffix('fps').rsplit('-', 1)[-1]} fps")
    return " · ".join(parts)


@dataclass(frozen=True)
class FramePlan:
    variant: str
    input: Path
    output: Path
    height: int


def frame_plan(root: Path, source: Path, source_height: int, fps: int) -> FramePlan:
    """What a ``fps`` render of ``source`` reads and writes.

    It starts from the finished AI version when there is one, else the original.
    A render already under way keeps the input it started with.
    """

    def plan(ai_height: int | None) -> FramePlan:
        height = ai_height or source_height
        if fps > 60:
            height = min(height, MAX_120_HEIGHT)
        prefix = ""
        if ai_height:
            prefix = "ai-4k-" if height == 2160 else "ai-1080p-"
        variant = f"{prefix}{fps}fps"
        origin = output_path(root, source, ai_height) if ai_height else source
        return FramePlan(variant, origin, variant_path(root, source, variant), height - height % 2)

    original = plan(None)
    target = target_height(source_height)
    if target is None or not output_path(root, source, target).is_file():
        return original
    upscaled = plan(target)
    if chunk_dir(original.output).is_dir() and not chunk_dir(upscaled.output).is_dir():
        return original
    return upscaled


def frame_versions(root: Path, source: Path) -> list[tuple[str, Path]]:
    """Finished higher frame rate versions as (variant, path), best first."""
    found = []
    for fps in sorted(interpolate.TARGETS):
        for prefix in ("ai-4k-", "ai-1080p-", ""):
            variant = f"{prefix}{fps}fps"
            path = variant_path(root, source, variant)
            if path.is_file():
                found.append((variant, path))
    return found


def chunk_dir(output: Path) -> Path:
    """Stable library-side pointer to a render's resumable chunks."""
    return output.with_name(output.name + ".chunks")


def scratch_chunk_dir(output: Path, work_root: Path = WORK_DIR) -> Path:
    """Private scratch directory for ``output``, unique across library roots."""
    digest = hashlib.sha256(str(output.resolve()).encode()).hexdigest()[:24]
    return work_root / digest


def _within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (OSError, ValueError):
        return False


def in_overflow(output: Path) -> bool:
    """Whether the chunks of ``output`` are kept on the overflow disk, mounted or not."""
    pointer = chunk_dir(output)
    if OVERFLOW_DIR is None or not pointer.is_symlink():
        return False
    return Path(os.readlink(pointer)).parent == OVERFLOW_DIR


def _move_chunks(directory: Path, target: Path) -> None:
    """Move library chunks to ``target`` and leave a link, so the library disk stops growing."""
    shutil.rmtree(target, ignore_errors=True)
    shutil.copytree(directory, target)
    old = directory.with_name(directory.name + ".moved")
    shutil.rmtree(old, ignore_errors=True)
    directory.rename(old)
    directory.symlink_to(target, target_is_directory=True)
    shutil.rmtree(old)


def prepare_chunk_dir(
    output: Path, work_root: Path = WORK_DIR, *, library: bool = False, store: Path | None = None
) -> Path:
    """Return the resumable chunk directory, placing new work on scratch storage.

    A library-side symlink lets the web process find partial renders without
    knowing the worker's scratch configuration. A real legacy ``*.chunks``
    directory remains usable until that interrupted render finishes. ``library``
    puts new chunks beside the output instead: read-ahead caches are kept for every
    video, far more than scratch storage holds. ``store`` puts them on the overflow disk.
    """
    pointer = chunk_dir(output)
    if pointer.is_symlink():
        if pointer.is_dir() and (_within(pointer.resolve(), work_root) or in_overflow(output)):
            return pointer
        pointer.unlink(missing_ok=True)
    elif pointer.is_dir():
        if store is not None:
            _move_chunks(pointer, scratch_chunk_dir(output, store))
        return pointer
    elif pointer.exists():
        pointer.unlink()

    if library and store is None:
        pointer.mkdir(parents=True, exist_ok=True)
        return pointer
    target = scratch_chunk_dir(output, store if library else work_root)
    target.mkdir(parents=True, exist_ok=True, mode=0o700)
    pointer.parent.mkdir(parents=True, exist_ok=True)
    pointer.symlink_to(target, target_is_directory=True)
    return pointer


def _empty_directory(directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    for child in directory.iterdir():
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child)
        else:
            child.unlink(missing_ok=True)


def remove_chunk_dir(directory: Path, work_root: Path = WORK_DIR) -> None:
    """Remove completed work without following an unexpected library symlink."""
    if directory.is_symlink():
        target = directory.resolve(strict=False)
        directory.unlink(missing_ok=True)
        if _within(target, work_root) or (OVERFLOW_DIR and _within(target, OVERFLOW_DIR)):
            shutil.rmtree(target, ignore_errors=True)
        return
    shutil.rmtree(directory, ignore_errors=True)


def saved_chunks(output: Path) -> int:
    """How many finished chunks a render of ``output`` has kept."""
    try:
        return len(json.loads((chunk_dir(output) / MANIFEST).read_text())["chunks"])
    except (OSError, ValueError, KeyError, TypeError):
        return 0


# Background renders cache only the start of each video; "0" renders whole videos.
READ_AHEAD = os.environ.get("CLOCKWORK_UPSCALE_READ_AHEAD", "1") != "0"
READ_AHEAD_MARGIN = float(os.environ.get("CLOCKWORK_UPSCALE_READ_AHEAD_MARGIN", "0.15"))
# 4K caches are nearly whole videos and need far more disk than the library has to
# spare, so none are made unless this is "1". A requested 4K render still runs.
BACKGROUND_4K = os.environ.get("CLOCKWORK_UPSCALE_BACKGROUND_4K", "0") == "1"
MIN_HEAD_SECONDS = float(os.environ.get("CLOCKWORK_UPSCALE_MIN_HEAD_SECONDS", "120"))
# The duty cycle of a render someone is watching; the temperature limits still apply.
WATCH_DUTY = float(os.environ.get("CLOCKWORK_UPSCALE_WATCH_DUTY", "0.5"))
# Share of its working speed a watched render keeps, with cooling pauses and the stream.
WATCH_EFFICIENCY = float(os.environ.get("CLOCKWORK_UPSCALE_WATCH_EFFICIENCY", "0.7"))
# Seconds of video rendered per second of work, until renders of a kind have been timed.
DEFAULT_SPEEDS = {
    "ai-sd": 0.7,
    "ai-hd": 0.35,
    "ai-4k": 0.11,
    "fps-sd": 1.1,
    "fps-hd": 0.4,
    "fps-4k": 0.11,
}
MIN_TIMED_SECONDS = 120.0  # video timed before a measurement replaces the default


def speed_class(fps: int, source_height: int, target: int) -> str:
    """Renders that run at about the same speed."""
    if target > 1200:
        size = "4k"
    elif fps:
        size = "sd" if source_height <= 576 else "hd"
    else:
        size = "sd" if source_height <= 480 else "hd"
    return f"{'fps' if fps else 'ai'}-{size}"


def read_manifest(directory: Path) -> dict[str, Any]:
    try:
        manifest = json.loads((directory / MANIFEST).read_text())
        return manifest if isinstance(manifest.get("chunks"), list) else {}
    except (OSError, ValueError, AttributeError):
        return {}


def covered_seconds(output: Path) -> float:
    """How far into the video the saved chunks of ``output`` reach."""
    chunks = read_manifest(chunk_dir(output)).get("chunks")
    try:
        return float(chunks[-1]["end_s"]) if chunks else 0.0
    except (KeyError, TypeError, ValueError):
        return 0.0


def measured_speeds(root: Path) -> dict[str, float]:
    """Seconds of video per second of work, by speed class, from the chunks on disk."""
    totals: dict[str, list[float]] = {}
    for directory, names, _files in os.walk(root / UPSCALED_DIR):
        for name in [n for n in names if n.endswith(".chunks")]:
            names.remove(name)
            manifest = read_manifest(Path(directory) / name)
            for chunk in manifest.get("chunks", []):
                if manifest.get("class") and chunk.get("work_s"):
                    total = totals.setdefault(manifest["class"], [0.0, 0.0])
                    total[0] += chunk["end_s"] - chunk["start_s"]
                    total[1] += chunk["work_s"]
    return {k: video / work for k, (video, work) in totals.items() if video >= MIN_TIMED_SECONDS}


def head_seconds(duration: float, speed: float) -> float:
    """The read-ahead cache for a video rendered at ``speed`` x playback while watched.

    Playing from a cache of ``h`` seconds, the renderer has ``duration`` seconds to
    make the remaining ``duration - h``, so ``h`` must be ``duration * (1 - speed)``.
    Returns 0 when that leaves nothing worth deferring: render the whole video.
    """
    need = duration * max(0.0, 1.0 - speed / (1.0 + READ_AHEAD_MARGIN))
    head = math.ceil(max(need, MIN_HEAD_SECONDS) / SEGMENT_SECONDS) * SEGMENT_SECONDS
    return 0.0 if head >= duration - SEGMENT_SECONDS else float(head)


def watch_speed(job_class: str, measured: Mapping[str, float]) -> float:
    return measured.get(job_class, DEFAULT_SPEEDS[job_class]) * WATCH_EFFICIENCY


def cleanup_scratch(work_root: Path = WORK_DIR, max_age_seconds: float = 7 * 86400) -> int:
    """Delete old unreferenced scratch directories; resumable renders stay."""
    try:
        entries = list(work_root.iterdir())
    except OSError:
        return 0
    removed = 0
    now = time.time()
    for directory in entries:
        if not directory.is_dir() or directory.is_symlink():
            continue
        try:
            manifest = json.loads((directory / MANIFEST).read_text())
            output = Path(manifest["output"])
            pointer = chunk_dir(output)
            referenced = pointer.is_symlink() and pointer.resolve() == directory.resolve()
            finished = output.is_file()
            age = now - directory.stat().st_mtime
        except (OSError, ValueError, KeyError, TypeError):
            referenced, finished = False, False
            try:
                age = now - directory.stat().st_mtime
            except OSError:
                continue
        if finished or (not referenced and age > max_age_seconds):
            if referenced:
                pointer.unlink(missing_ok=True)
            shutil.rmtree(directory, ignore_errors=True)
            removed += 1
    return removed


def sweep_overflow(conn, now: float | None = None, max_age_seconds: float = 7 * 86400) -> int:
    """Delete renders on the overflow disk that nothing in the library can play any more.

    Their titles were deleted or renamed, or the library link no longer points at
    them. One is only marked at first and deleted ``max_age_seconds`` later, so a
    move that is undone, or a catalog caught mid-update, loses nothing. Nothing is
    touched while the overflow disk or the catalog is unavailable.
    """
    if OVERFLOW_DIR is None or not OVERFLOW_DIR.is_dir():
        return 0
    catalogued = {row[0] for row in conn.execute("SELECT path FROM files")}
    if not catalogued:
        return 0
    now = time.time() if now is None else now
    removed = 0
    for entry in sorted(OVERFLOW_DIR.iterdir()):
        if entry.is_symlink():
            continue
        if entry.name.endswith(".mkv.part"):  # a join that never finished
            if now - entry.stat().st_mtime > max_age_seconds:
                entry.unlink(missing_ok=True)
                removed += 1
            continue
        if entry.is_dir():
            record, kind = entry / MANIFEST, "chunks"
        elif entry.suffix == ".mkv":
            record, kind = entry.with_suffix(".json"), "render"
        else:
            continue
        try:
            facts = json.loads(record.read_text())
            source, output = str(facts["source"]), Path(facts["output"])
        except (OSError, ValueError, KeyError, TypeError):
            continue  # nothing says what it is: leave it
        pointer = chunk_dir(output) if kind == "chunks" else output
        linked = pointer.is_symlink() and pointer.resolve() == entry.resolve()
        if linked and (source in catalogued or Path(source).is_file()):
            if facts.pop("orphaned_at", None) is not None:
                _write_json(record, facts)
            continue
        since = facts.get("orphaned_at")
        if since is None:
            _write_json(record, {**facts, "orphaned_at": now})
            continue
        if now - since <= max_age_seconds:
            continue
        if linked:
            pointer.unlink(missing_ok=True)
        if kind == "chunks":
            shutil.rmtree(entry, ignore_errors=True)
        else:
            entry.unlink(missing_ok=True)
            record.unlink(missing_ok=True)
        print(f"removed an orphaned render of {source} from the overflow disk")
        removed += 1
    return removed


def _write_json(path: Path, value: dict[str, Any]) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(value, indent=1))
    tmp.replace(path)


def note_playback(
    path: Path | None = None, now: float | None = None, video: Path | None = None
) -> None:
    """Refresh the heartbeat used to keep background disk work out of playback.

    ``video`` names what is playing, so its own render can run alongside.
    """
    path = path or PLAYBACK_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch(mode=0o600, exist_ok=True)
    if video is not None:
        path.write_text(str(video))
    if now is not None:
        os.utime(path, (now, now))


def playback_active(
    path: Path | None = None,
    *,
    now: float | None = None,
    timeout: float = PLAYBACK_TIMEOUT_SECONDS,
) -> bool:
    path = path or PLAYBACK_FILE
    try:
        active = (time.time() if now is None else now) - path.stat().st_mtime < timeout
    except OSError:
        return False
    if not active:
        path.unlink(missing_ok=True)
    return active


def companion(key: str, requests: list[str], path: Path | None = None) -> bool:
    """Whether the render of ``key`` was asked for and its video is playing now."""
    path = path or PLAYBACK_FILE
    if key not in requests or not playback_active(path):
        return False
    try:
        return path.read_text() == parse_key(key)[0]
    except OSError:
        return False


def job_class(job: Job) -> str:
    return speed_class(job.fps, job.source_height, job.target_height)


def load_manifest(directory: Path, job: Job, rate: Fraction) -> dict[str, Any]:
    """The finished chunks of an interrupted render, or a fresh manifest.

    Chunks made with another model, target or frame rate are thrown away.
    """
    fresh = {
        "version": 1,
        "source": str(job.source),
        "output": str(job.output),
        "target": job.target_height,
        "model": job.model,
        "rate": f"{rate.numerator}/{rate.denominator}",
        "class": job_class(job),
        "chunks": [],
    }
    if job.fps:
        fresh["input"] = str(job.frames_from)
    try:
        manifest = json.loads((directory / MANIFEST).read_text())
    except (OSError, ValueError):
        manifest = None
    identity = ("version", "source", "target", "model", "rate", "input")
    if manifest and all(manifest.get(k) == fresh.get(k) for k in identity):
        chunks = [c for c in manifest.get("chunks", []) if (directory / c["file"]).is_file()]
        if len(chunks) == len(manifest.get("chunks", [])):
            return {**manifest, "output": str(job.output), "class": job_class(job)}
    _empty_directory(directory)
    return fresh


def save_manifest(directory: Path, manifest: dict[str, Any]) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    tmp = directory / (MANIFEST + ".tmp")
    tmp.write_text(json.dumps(manifest, indent=1))
    tmp.replace(directory / MANIFEST)


def next_chunk_end(start_s: float, rate: Fraction, fps: float | None) -> float:
    """End (source seconds) of the next chunk: whole segments, ~CHUNK_WORK_SECONDS of work."""
    if fps:
        seconds = CHUNK_WORK_SECONDS * fps / float(rate)
        seconds = math.floor(seconds / SEGMENT_SECONDS) * SEGMENT_SECONDS
    else:
        seconds = FIRST_CHUNK_SECONDS
    return start_s + min(max(seconds, MIN_CHUNK_SECONDS), MAX_CHUNK_SECONDS)


def frame_index(seconds: float, rate: Fraction) -> int:
    return round(Fraction(seconds).limit_denominator(1000) * rate)


CONCAT_LIST = "chunks.ffconcat"


def concat_list(directory: Path, manifest: dict[str, Any], rate: Fraction) -> Path:
    """ffconcat list of the chunks with exact durations, so timestamps never drift.

    Rewritten after every chunk: the player streams a render in progress from
    it (web/streaming.py reads the clockwork-* comments for the audio source).
    """
    lines = [
        "ffconcat version 1.0",
        f"# clockwork-audio: {manifest['source']}",
        f"# clockwork-height: {manifest['target']}",
        f"# clockwork-fps: {float(rate):.3f}",
    ]
    if manifest["chunks"] and "end_s" in manifest["chunks"][-1]:
        # Chunks end on whole streaming segments; the summed frame durations can
        # be off by part of a frame, which would leave a tiny last segment.
        lines.append(f"# clockwork-seconds: {manifest['chunks'][-1]['end_s']:.6f}")
    for chunk in manifest["chunks"]:
        lines.append(f"file '{chunk['file']}'")
        lines.append(f"duration {chunk['frames'] / float(rate):.6f}")
    path = directory / CONCAT_LIST
    tmp = directory / (CONCAT_LIST + ".tmp")
    tmp.write_text("\n".join(lines) + "\n")
    tmp.replace(path)
    return path


def partial_render(root: Path, source: Path, height: int) -> tuple[Path, float] | None:
    """The concat list of a render in progress and how many seconds it covers."""
    try:
        directory = chunk_dir(output_path(root, source, height))
    except ValueError:
        return None
    listing = directory / CONCAT_LIST
    try:
        text = listing.read_text()
    except OSError:
        return None
    seconds = sum(
        float(line.split()[1]) for line in text.splitlines() if line.startswith("duration ")
    )
    for line in text.splitlines():
        if line.startswith("# clockwork-seconds: "):
            seconds = float(line.split(": ", 1)[1])
    return (listing, seconds) if seconds > 0 else None


def frame_hash(frame: bytes) -> str:
    return hashlib.blake2b(frame, digest_size=16).hexdigest()


def read_frames(stream, frame_bytes: int):
    """Raw frames from a decoder pipe, one bytes object each, until it ends."""
    while True:
        frame = stream.read(frame_bytes)
        if len(frame) < frame_bytes:
            return
        yield frame


def locate_resume(frames, tail: list[str], expected: int, slack: int) -> int | None:
    """How many frames to skip so the next one follows ``tail`` (hashes of the
    last frames already rendered), scanning up to ``expected + slack`` frames.

    None when the tail is not found exactly once (e.g. a still scene), so the
    caller falls back to counting frames from the start.
    """
    window: list[str] = []
    matches = []
    for index, frame in enumerate(frames):
        if index > expected + slack:
            break
        window = (window + [frame_hash(frame)])[-len(tail) :]
        if window == tail:
            matches.append(index + 1)
    return matches[0] if len(matches) == 1 else None


def upscaled_versions(root: Path, source: Path) -> list[tuple[str, Path]]:
    """Finished AI versions of a library video as (label, path), best first."""
    found = []
    for height in (2160, 1080):
        path = output_path(root, source, height)
        if path.is_file():
            found.append(("AI 4K" if height == 2160 else "AI 1080p", path))
    return found


def _is_animation(row: Any) -> bool:
    genres = " ".join(json.loads(row["genres"] or "[]")).lower()
    return row["category"] == "Animation" or "anim" in genres


# Genres where motion is fast enough for a higher frame rate to show most.
FAST_MOTION = ("action", "adventure", "sport", "martial arts", "nature")
# Every video gets this rate in the background; higher ones only on request.
BACKGROUND_FPS = 60


@dataclass(frozen=True)
class TitlePriority:
    rank: int  # lower renders first
    name: str
    advice: str


def title_priority(row: Any) -> TitlePriority:
    """Where a title stands in the background queue, and what to watch it at."""
    if _is_animation(row):
        return TitlePriority(
            2,
            "low",
            "Watch at the source rate. Animation holds drawings for several frames, so"
            " interpolation adds little and can distort lines.",
        )
    words = f"{row['category'] or ''} {' '.join(json.loads(row['genres'] or '[]'))}".lower()
    if any(genre in words for genre in FAST_MOTION):
        return TitlePriority(
            0, "high", "60 fps is recommended: fast motion is where it shows most."
        )
    return TitlePriority(
        1,
        "normal",
        "60 fps is optional: it smooths camera pans, but drama and comedy can look like"
        " home video. Keep the source rate for the film look.",
    )


def plan_jobs(
    root: Path,
    conn,
    failed: Iterable[str] = (),
    priority: Iterable[str] = (),
    *,
    interpolating: bool | None = None,
    read_ahead: bool | None = None,
) -> list[Job]:
    """Every render still to do: AI versions and 60 fps versions, best value first.

    Renders in ``priority`` (requested on demand) come first, in request order, then
    interrupted ones, then titles by ``title_priority`` (animation last). A video's
    60 fps render follows its AI version, whose frames it starts from; it starts
    from the original when there is no AI version to make or that render failed.
    120 fps is made only on request.

    With ``read_ahead``, a render nobody asked for stops at the cache a viewer needs
    (``Job.head_s``) and leaves the queue once it has that; a requested one renders
    the whole video.
    """
    read_ahead = READ_AHEAD if read_ahead is None else read_ahead
    measured = measured_speeds(root) if read_ahead else {}
    failed = set(failed)
    requested = {path: index for index, path in enumerate(priority)}
    if interpolating is None:
        # Without the weights every background 60 fps render would fail.
        interpolating = (MODEL_DIR / interpolate.WEIGHTS).is_file()
    rows = conn.execute("""SELECT f.path, f.height, f.duration_s, t.title, t.genres, t.category,
                  t.downloaded_at
           FROM files f JOIN titles t ON t.folder = f.folder
           WHERE f.height IS NOT NULL AND f.duration_s IS NOT NULL""").fetchall()
    jobs = []

    def add(row: Any, job: Job) -> bool:
        """Queue ``job``; False when there is nothing to do for it in the background."""
        if read_ahead and job.key not in requested:
            if job.target_height > 1200 and not BACKGROUND_4K:
                return False
            speed = watch_speed(job_class(job), measured)
            head = head_seconds(job.duration, speed)
            if head:
                if covered_seconds(job.output) >= head - 0.5:
                    return False
                job = replace(job, head_s=head)
        # A chunk folder alone is not progress: one yielded before its first chunk is empty.
        resuming = 0 if saved_chunks(job.output) else 1
        jobs.append(
            (
                requested.get(job.key, len(requested)),
                # 4K caches are nearly whole videos and many times the size of the rest:
                # every cheaper cache is made before the disk goes to them.
                bool(job.head_s) and job.target_height > 1200,
                # A render that was interrupted resumes before new ones start.
                resuming,
                title_priority(row).rank,
                row["height"],
                -(row["downloaded_at"] or 0),
                job.key,
                job,
            )
        )
        return True

    def add_frames(row: Any, source: Path, fps: int) -> None:
        if fps_key(source, fps) in failed:
            return
        try:
            plan = frame_plan(root, source, row["height"], fps)
        except ValueError:
            return  # outside the library root
        if not plan.output.exists():
            add(
                row,
                Job(
                    source, plan.output, row["height"], plan.height, INTERPOLATION_MODEL,
                    row["duration_s"], row["title"], fps, plan.input,
                ),
            )  # fmt: skip

    for row in rows:
        source = Path(row["path"])
        if not source.is_file():
            continue
        # Rates other than the background one exist only when asked for.
        for fps in interpolate.TARGETS:
            if fps != BACKGROUND_FPS and fps_key(source, fps) in requested:
                add_frames(row, source, fps)
        background = fps_key(source, BACKGROUND_FPS)
        target = target_height(row["height"])
        upscaling = False
        if target is not None and str(source) not in failed:
            try:
                output = output_path(root, source, target)
            except ValueError:
                continue  # outside the library root
            if not output.exists():
                upscaling = add(
                    row,
                    Job(
                        source,
                        output,
                        row["height"],
                        target,
                        ANIMATION_MODEL if _is_animation(row) else LIVE_ACTION_MODEL,
                        row["duration_s"],
                        row["title"],
                    ),
                )
        if background in requested or (interpolating and not upscaling):
            add_frames(row, source, BACKGROUND_FPS)
    return [job for *_key, job in sorted(jobs, key=lambda item: item[:6])]


def free_bytes(path: Path) -> int:
    return shutil.disk_usage(path).free


def existing_ancestor(path: Path) -> Path:
    while not path.exists() and path != path.parent:
        path = path.parent
    return path


def place(root: Path, job: Job, min_free_gb: float = MIN_FREE_GB, free=free_bytes) -> Job | None:
    """``job`` with the disk its new files go to, or None when neither disk has room.

    The library disk comes first, down to its floor; the overflow disk takes what
    no longer fits, down to its own. Chunks begun in the library follow it to the
    overflow disk; chunks already there stay there.
    """

    def room(disk: Path, floor_gb: float) -> bool:
        return free(disk) - job.estimated_bytes > floor_gb * 1024**3

    library = room(root, min_free_gb)
    overflow = (
        OVERFLOW_DIR is not None
        and OVERFLOW_DIR.is_dir()
        and room(OVERFLOW_DIR, OVERFLOW_MIN_FREE_GB)
    )
    if in_overflow(job.output):
        if not overflow:
            return None
        return replace(job, store=OVERFLOW_DIR if job.head_s or not library else None)
    if library:
        return replace(job, store=None)
    return replace(job, store=OVERFLOW_DIR) if overflow else None


def has_room(root: Path, job: Job, min_free_gb: float = MIN_FREE_GB, free=free_bytes) -> bool:
    return place(root, job, min_free_gb, free) is not None


def has_scratch_room(
    work_root: Path,
    job: Job,
    min_free_gb: float = WORK_MIN_FREE_GB,
    free=free_bytes,
    completed_bytes: int = 0,
) -> bool:
    remaining = max(job.estimated_bytes - completed_bytes, 0)
    return free(existing_ancestor(work_root)) - remaining > min_free_gb * 1024**3


def chunk_bytes(job: Job) -> int:
    directory = chunk_dir(job.output)
    if not directory.is_dir():
        return 0
    total = 0
    for path in directory.glob("*.mkv"):
        with contextlib.suppress(OSError):
            total += path.stat().st_size
    return total


def needs_scratch(job: Job) -> bool:
    """Real chunk directories finish in place and read-ahead caches stay in the library;
    other new work uses scratch."""
    directory = chunk_dir(job.output)
    if in_overflow(job.output) or (job.head_s and not directory.is_symlink()):
        return False
    return not (directory.is_dir() and not directory.is_symlink())


def read_status(path: Path = STATUS_FILE) -> dict[str, Any]:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def write_status(status: dict[str, Any], path: Path = STATUS_FILE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({**status, "updated_at": time.time()}))
    tmp.replace(path)


def _load_stall(path: Path) -> dict[str, Any]:
    try:
        entry = json.loads(path.read_text())
        return {
            "attempts": int(entry["attempts"]),
            "since": float(entry["since"]),
            "title": str(entry.get("title", "")),
            "reported": bool(entry.get("reported")),
        }
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return {}


def stall_note(now: float | None = None, path: Path | None = None) -> dict[str, Any] | None:
    """What to report when render attempts have saved nothing for too long, else None."""
    entry = _load_stall(path or STALL_FILE)
    now = time.time() if now is None else now
    if not entry or entry["attempts"] < STALL_ATTEMPTS or now - entry["since"] < STALL_SECONDS:
        return None
    return {key: entry[key] for key in ("attempts", "since", "title")}


def note_attempt(
    progressed: bool, title: str, now: float | None = None, path: Path | None = None
) -> None:
    """Count a render attempt that saved nothing; one that saved something clears the count."""
    path = path or STALL_FILE
    now = time.time() if now is None else now
    try:
        if progressed:
            path.unlink(missing_ok=True)
            return
        entry = _load_stall(path) or {"attempts": 0, "since": now, "reported": False}
        entry.update(attempts=entry["attempts"] + 1, title=title)
        stalled = entry["attempts"] >= STALL_ATTEMPTS and now - entry["since"] >= STALL_SECONDS
        if stalled and not entry["reported"]:
            entry["reported"] = True
            print(
                f"warning: no render has saved anything in {entry['attempts']} attempts over "
                f"{(now - entry['since']) / 3600:.0f} h (last: {title})",
                file=sys.stderr,
            )
        path.parent.mkdir(parents=True, exist_ok=True)
        _write_json(path, entry)
    except OSError as exc:
        print(f"could not record render progress: {exc}", file=sys.stderr)


def load_failed(path: Path | None = None) -> dict[str, str]:
    try:
        path = path or FAILED_FILE
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def record_failure(source: Path, reason: str, path: Path | None = None) -> None:
    path = path or FAILED_FILE
    failed = load_failed(path)
    failed[str(source)] = reason
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(failed, indent=2))


def load_retries(path: Path | None = None) -> dict[str, dict[str, Any]]:
    try:
        entries = json.loads((path or RETRY_FILE).read_text())
        return {str(key): dict(value) for key, value in entries.items()}
    except (OSError, ValueError, TypeError, AttributeError):
        return {}


def _save_retries(entries: dict[str, dict[str, Any]]) -> None:
    RETRY_FILE.parent.mkdir(parents=True, exist_ok=True)
    _write_json(RETRY_FILE, entries)


def note_outcome(key: str, *, requested: bool, progressed: bool) -> None:
    """Remember what a retry needs to know about the render of ``key`` that just ended.

    A failure after saving more of the video starts the count again, and one someone
    asked for goes back among the requests. A success forgets the video.
    """
    entries = load_retries()
    if key not in load_failed():
        if entries.pop(key, None) is not None:
            _save_retries(entries)
        return
    entry = entries.get(key, {})
    if progressed:
        entry["attempts"] = 0
    entry["requested"] = bool(requested or entry.get("requested"))
    entry.pop("retry_at", None)
    entries[key] = entry
    _save_retries(entries)


def retry_failures(now: float | None = None) -> float | None:
    """Schedule failed renders to be tried again and release those that are due.

    A released video leaves the failure list, so the queue picks it up in its usual
    place. Returns when the next one is due, or None when none is waiting.
    """
    now = time.time() if now is None else now
    failed, entries = load_failed(), load_retries()
    before = json.dumps(entries, sort_keys=True)
    # No longer failed while waiting: someone asked for it again, so start afresh.
    for key in [k for k, entry in entries.items() if "retry_at" in entry and k not in failed]:
        del entries[key]
    released = []
    for key in failed:
        entry = entries.setdefault(key, {})
        attempts = int(entry.get("attempts", 0))
        if attempts >= len(RETRY_DELAYS_MIN):
            entry.pop("retry_at", None)  # given up: it waits to be asked for
            continue
        due = entry.setdefault("retry_at", now + RETRY_DELAYS_MIN[attempts] * 60)
        if due <= now:
            entry["attempts"] = attempts + 1
            del entry["retry_at"]
            released.append(key)
    if released:
        latest = load_failed()  # the web service writes this list too
        for key in released:
            latest.pop(key, None)
        _write_json(FAILED_FILE, latest)
        wanted = [key for key in released if entries[key].get("requested")]
        if wanted:  # behind whatever has been asked for since
            items = load_priority()
            _save_priority(items + [key for key in wanted if key not in items], PRIORITY_FILE)
        for key in released:
            print(f"retrying a failed render (attempt {entries[key]['attempts']}): {key}")
    if json.dumps(entries, sort_keys=True) != before:
        _save_retries(entries)
    return min((e["retry_at"] for e in entries.values() if "retry_at" in e), default=None)


def failure_notes(failed: Mapping[str, str] | None = None) -> dict[str, str]:
    """The failure list with what happens next to each, for pages."""
    failed = load_failed() if failed is None else failed
    entries = load_retries()
    notes = {}
    for key, reason in failed.items():
        entry = entries.get(key, {})
        if "retry_at" in entry:
            when = time.strftime("%a %H:%M", time.localtime(entry["retry_at"]))
            reason = f"Retries automatically {when}. {reason}"
        elif RETRY_DELAYS_MIN and int(entry.get("attempts", 0)) >= len(RETRY_DELAYS_MIN):
            reason = f"Gave up after {entry['attempts']} retries. {reason}"
        notes[key] = reason
    return notes


# render-one exit status: the GPU itself is unusable (driver/library mismatch after an update,
# no device). It is the machine's fault, not the video's, so nothing is recorded against the file.
GPU_UNAVAILABLE = 76
# render-job exit status: this video failed to render; the reason is in the result file for the host to record.
RENDER_FAILED = 65
# A render-job whose launcher stops touching the heartbeat file for this long stops itself.
HEARTBEAT_TIMEOUT_S = 60.0
GPU_BACKOFF_MIN_S = 60.0
GPU_BACKOFF_MAX_S = 3600.0


def gpu_backoff(previous: float) -> float:
    """Next wait after a consecutive GPU failure: 1 min, doubling each time, capped at 1 hour."""
    return min(max(previous * 2, GPU_BACKOFF_MIN_S), GPU_BACKOFF_MAX_S)


_GPU_UNAVAILABLE_MARKERS = (
    "cudagetdevicecount",
    "driver/library version mismatch",
    "forward compatibility was attempted",
    "no cuda gpus are available",
    "cuda driver version is insufficient",
    "torch not compiled with cuda",
    "nvml",
)


def is_gpu_unavailable(reason: object) -> bool:
    """True when ``reason`` says CUDA cannot initialise (as opposed to a per-video failure)."""
    text = str(reason).lower()
    return any(marker in text for marker in _GPU_UNAVAILABLE_MARKERS)


def forgive_gpu_failures(path: Path | None = None) -> int:
    """Drop failures that were really an unusable GPU, so those videos are retried."""
    path = path or FAILED_FILE
    failed = load_failed(path)
    kept = {src: why for src, why in failed.items() if not is_gpu_unavailable(why)}
    if len(kept) != len(failed):
        path.write_text(json.dumps(kept, indent=2))
    return len(failed) - len(kept)


def load_priority(path: Path | None = None) -> list[str]:
    try:
        path = path or PRIORITY_FILE
        return [str(item) for item in json.loads(path.read_text())]
    except (OSError, ValueError, TypeError):
        return []


def _save_priority(items: list[str], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(items, indent=2))
    tmp.replace(path)


def request_render(source: Path, path: Path | None = None, failed_path: Path | None = None) -> int:
    """Move a video to the front of the render queue; returns its place (0 = next).

    A video that failed before is retried.
    """
    return request_renders([source], path, failed_path)[0]


def request_renders(
    sources: Iterable[Path], path: Path | None = None, failed_path: Path | None = None
) -> list[int]:
    """Promote requested videos ahead of older requests, preserving their input order."""
    path, failed_path = path or PRIORITY_FILE, failed_path or FAILED_FILE
    failed = load_failed(failed_path)
    requested = list(dict.fromkeys(map(str, sources)))
    failed_changed = False
    for source in requested:
        if failed.pop(source, None) is not None:
            failed_changed = True
    if failed_changed:
        failed_path.write_text(json.dumps(failed, indent=2))
    items = load_priority(path)
    promoted = requested + [item for item in items if item not in requested]
    if promoted != items:
        items = promoted
        _save_priority(items, path)
    return [items.index(source) for source in requested]


def drop_request(source: Path, path: Path | None = None) -> None:
    path = path or PRIORITY_FILE
    items = load_priority(path)
    if str(source) in items:
        items.remove(str(source))
        _save_priority(items, path)


def render_state(
    root: Path,
    source: Path,
    source_height: int | None,
    status: dict[str, Any] | None = None,
    priority: list[str] | None = None,
    failed: dict[str, str] | None = None,
) -> dict[str, Any] | None:
    """Where a video's AI version stands, for the player and title pages.

    ``state`` is ready, rendering, queued (with ``position`` among on-demand
    requests), failed or none; None when the source is already 1440p or above.
    """
    target = target_height(source_height)
    if target is None:
        return None
    label = "AI 4K" if target == 2160 else f"AI {target}p"
    state: dict[str, Any] = {"target": target, "label": label, "state": "none"}
    try:
        rendered = output_path(root, source, target)
    except ValueError:
        return None  # outside the library root
    if rendered.is_file():
        return {**state, "state": "ready"}
    status = read_status() if status is None else status
    if status.get("key", status.get("source")) == str(source) and status.get("state") in (
        "rendering",
        "cooling",
    ):
        total = status.get("total_frames") or 0
        return {
            **state,
            "state": "rendering",
            "percent": round(100 * status.get("frames", 0) / total, 1) if total else None,
            "eta_seconds": status.get("eta_seconds"),
            "cooling": status.get("state") == "cooling",
        }
    priority = load_priority() if priority is None else priority
    if str(source) in priority:
        return {**state, "state": "queued", "position": priority.index(str(source))}
    failed = load_failed() if failed is None else failed
    if str(source) in failed:
        return {**state, "state": "failed", "reason": failed[str(source)]}
    return state


def frame_state(
    root: Path,
    source: Path,
    source_height: int,
    fps: int,
    status: dict[str, Any],
    priority: list[str],
    failed: dict[str, str],
) -> dict[str, Any] | None:
    """Where a video's ``fps`` version stands, like ``render_state``."""
    try:
        plan = frame_plan(root, source, source_height, fps)
    except ValueError:
        return None
    key = fps_key(source, fps)
    state: dict[str, Any] = {
        "fps": fps,
        "variant": plan.variant,
        "label": variant_label(plan.variant),
        "state": "none",
    }
    if plan.output.is_file():
        return {**state, "state": "ready"}
    if status.get("key") == key and status.get("state") in ("rendering", "cooling"):
        total = status.get("total_frames") or 0
        return {
            **state,
            "state": "rendering",
            "percent": round(100 * status.get("frames", 0) / total, 1) if total else None,
            "eta_seconds": status.get("eta_seconds"),
            "cooling": status.get("state") == "cooling",
        }
    if key in priority:
        return {**state, "state": "queued", "position": priority.index(key)}
    if key in failed:
        return {**state, "state": "failed", "reason": failed[key]}
    return state


def probe_video(source: Path) -> tuple[int, int, Fraction, float]:
    """Width, height, frame rate and start time of the first video stream."""
    result = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height,avg_frame_rate,r_frame_rate,start_time",
            "-of",
            "json",
            str(source),
        ],  # fmt: skip
        capture_output=True,
        text=True,
        check=True,
    )
    stream = json.loads(result.stdout)["streams"][0]
    rate = stream.get("avg_frame_rate") or "0/1"
    if rate in ("0/0", "0/1"):
        rate = stream.get("r_frame_rate") or "24/1"
    try:
        start = float(stream.get("start_time") or 0)
    except ValueError:
        start = 0.0
    return int(stream["width"]), int(stream["height"]), Fraction(rate), start


def output_size(width: int, height: int, target: int) -> tuple[int, int]:
    out_w = round(width * target / height / 2) * 2
    return out_w, target


def decode_command(
    source: Path, seek: float = 0.0, size: tuple[int, int] | None = None
) -> list[str]:
    """Raw RGB frames; with ``seek``, from about that time (not frame-exact)."""
    return [
        # CPU decoding keeps up with the model and accepts streams NVDEC rejects.
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin",
        "-threads", str(THREADS), *(["-ss", f"{seek:.6f}"] if seek else []), "-i", str(source),
        "-map", "0:v:0", "-fps_mode", "passthrough",
        # Keep the source time base: rounded to the frame rate, passthrough
        # timestamps collide and ffmpeg logs an error for every few frames.
        "-enc_time_base:v", "demux",
        *(["-vf", f"scale={size[0]}:{size[1]}:flags=lanczos"] if size else []),
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
    ]  # fmt: skip


def chunk_command(output: Path, width: int, height: int, rate: Fraction) -> list[str]:
    """Encode one chunk of upscaled frames (video only) with its own NVENC session."""
    return [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{width}x{height}",
        "-framerate", f"{rate.numerator}/{rate.denominator}", "-i", "-",
        # HD output: convert and tag as BT.709, which players assume for HD anyway.
        "-vf", "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p",
        "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
        "-color_range", "tv",
        "-c:v", "hevc_nvenc", "-preset", "p5", "-cq", "22", "-tag:v", "hvc1",
        "-threads", str(THREADS), "-filter_threads", "1",
        "-f", "matroska", str(output),
    ]  # fmt: skip


def join_command(
    source: Path, chunks: Path, output: Path, start: float = 0.0, fps: int = 0
) -> list[str]:
    """Join the chunks (copied) and encode the source audio once."""
    return [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-nostdin",
        # Keep the source's video start so the audio stays in sync.
        "-itsoffset", f"{start:.6f}", "-f", "concat", "-safe", "0", "-i", str(chunks),
        "-i", str(source),
        "-map", "0:v:0", "-map", "1:a?", "-c:v", "copy",
        # Re-encoded rather than copied: copied packets keep edit-list offsets
        # (hidden pre-roll) that would shift the new video against the audio.
        # Encoded once for the whole film, not per chunk, so encoder padding
        # cannot add up to drift at chunk boundaries.
        "-c:a", "aac", "-b:a", "320k", "-map_metadata", "1",
        "-metadata:s:v:0",
        f"comment=Interpolated to {fps} fps (RIFE, clockwork experimental)" if fps
        else "comment=AI upscaled (Real-ESRGAN, clockwork experimental)",
        "-f", "matroska", str(output),
    ]  # fmt: skip


def run_join(
    command: list[str],
    should_stop: Callable[[], bool],
    should_yield: Callable[[], bool],
    *,
    popen: Callable[..., subprocess.Popen] = subprocess.Popen,
    sleep: Callable[[float], Any] = time.sleep,
) -> int:
    """Run the HDD-local final join, aborting if playback needs the disk."""
    process = popen(command)
    try:
        while process.poll() is None:
            if should_stop():
                raise InterruptedError("stopped")
            if should_yield():
                raise YieldToRequest
            sleep(1.0)
        return process.returncode
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


DUTY = float(os.environ.get("CLOCKWORK_UPSCALE_DUTY", "0.35"))
# The renderer never works more than this share of wall time, whatever duty is asked
# for (a watched render, a selftest), so the GPU averages at most this busy.
MAX_DUTY = min(max(float(os.environ.get("CLOCKWORK_UPSCALE_MAX_DUTY", "0.5")), 0.05), 1.0)
MAX_GPU_C = float(os.environ.get("CLOCKWORK_UPSCALE_MAX_GPU_C", "72"))
MAX_CPU_C = float(os.environ.get("CLOCKWORK_UPSCALE_MAX_CPU_C", "78"))
# Resume only once both have cooled this far below their limit. Idle here is
# about 60 C GPU / 65 C CPU, so a wider margin would rarely let it resume.
COOL_MARGIN_C = 6.0
# The renderer rests whenever the GPU's average utilization (every process on it, over the
# last UTIL_WINDOW_SECONDS) is above this percentage. 100 turns the limit off.
MAX_GPU_UTIL = float(os.environ.get("CLOCKWORK_UPSCALE_MAX_GPU_UTIL", "50"))
UTIL_WINDOW_SECONDS = 30.0
UTIL_MAX_WAIT_SECONDS = 120.0  # longest one batch waits for the average to fall
THREADS = int(os.environ.get("CLOCKWORK_UPSCALE_THREADS", "2"))


def gpu_temperature() -> float | None:
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=temperature.gpu", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        return max(float(line) for line in result.stdout.split())
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def cpu_temperature(hwmon: Path = Path("/sys/class/hwmon")) -> float | None:
    """CPU package temperature from the coretemp/k10temp hwmon driver."""
    for device in sorted(hwmon.glob("hwmon*")):
        try:
            if (device / "name").read_text().strip() in ("coretemp", "k10temp", "zenpower"):
                return int((device / "temp1_input").read_text()) / 1000
        except (OSError, ValueError):
            continue
    return None


def steady_cpu_temperature(
    samples: int = 6, interval: float = 0.5, read=cpu_temperature
) -> float | None:
    """Median over a few seconds: Intel package readings spike for a moment
    whenever a process wakes, including this check itself."""
    readings = []
    for index in range(samples):
        if index:
            time.sleep(interval)
        value = read()
        if value is not None:
            readings.append(value)
    if not readings:
        return None
    readings.sort()
    return readings[len(readings) // 2]


class GpuUtilization:
    """Rolling average of the GPU's utilization from one streaming ``nvidia-smi``."""

    def __init__(
        self,
        window: float = UTIL_WINDOW_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        command: tuple[str, ...] = (
            "nvidia-smi",
            "--query-gpu=utilization.gpu",
            "--format=csv,noheader,nounits",
            "-lms",
            "1000",
        ),
    ) -> None:
        self.window, self.clock, self.command = window, clock, command
        self.samples: list[tuple[float, float]] = []
        self.lock = threading.Lock()
        self.process: subprocess.Popen | None = None

    def add(self, value: float) -> None:
        now = self.clock()
        with self.lock:
            self.samples.append((now, value))
            self.samples = [(t, v) for t, v in self.samples if now - t <= self.window]

    def _read(self, stream) -> None:
        for line in stream:
            with contextlib.suppress(ValueError):
                self.add(max(float(x) for x in line.split()))

    def start(self) -> None:
        if self.process is not None:
            return
        try:
            self.process = subprocess.Popen(
                self.command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True
            )
        except OSError:
            return
        threading.Thread(target=self._read, args=(self.process.stdout,), daemon=True).start()

    def average(self) -> float | None:
        """Mean utilization over the window; None until a few samples are in."""
        self.start()
        now = self.clock()
        with self.lock:
            values = [v for t, v in self.samples if now - t <= self.window]
        return sum(values) / len(values) if len(values) >= 3 else None

    def stop(self) -> None:
        if self.process is not None:
            self.process.terminate()
            self.process = None


class Throttle:
    """Keeps the renderer cool and quiet: a duty cycle plus a temperature guard.

    After each batch it rests so that work takes only ``duty`` of wall time,
    and every ``check_every`` seconds it reads GPU and CPU temperatures; at or
    above a limit it pauses until both are COOL_MARGIN_C below their limits.
    """

    def __init__(
        self,
        duty: float = DUTY,
        max_gpu: float = MAX_GPU_C,
        max_cpu: float = MAX_CPU_C,
        *,
        gpu=gpu_temperature,
        cpu=steady_cpu_temperature,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        check_every: float = 10.0,
        stopped: Callable[[], bool] = lambda: False,
        util: Callable[[], float | None] | None = None,
        max_util: float = MAX_GPU_UTIL,
    ) -> None:
        self.util, self.max_util = util, max_util
        self.duty = duty
        self.max_gpu, self.max_cpu = max_gpu, max_cpu
        self.gpu, self.cpu = gpu, cpu
        self.sleep, self.clock = sleep, clock
        self.check_every = check_every
        self.stopped = stopped
        self.last_check = float("-inf")
        self.cooling = False
        self.cooled_s = 0.0  # all time spent paused for temperature
        self.temps: dict[str, float | None] = {}
        self.on_cooling: Callable[[dict[str, float | None]], None] = lambda _temps: None

    @property
    def duty(self) -> float:
        return self._duty

    @duty.setter
    def duty(self, value: float) -> None:
        self._duty = min(max(value, 0.05), MAX_DUTY)

    def _hot(self, margin: float) -> bool:
        gpu, cpu = self.gpu(), self.cpu()
        self.temps = {"gpu_c": gpu, "cpu_c": cpu}
        return (gpu is not None and gpu >= self.max_gpu - margin) or (
            cpu is not None and cpu >= self.max_cpu - margin
        )

    def rest(self, worked_seconds: float) -> None:
        """Rest so work takes only ``duty`` of wall time, then check temperatures."""
        if self.duty < 1:
            self.sleep(worked_seconds * (1 - self.duty) / self.duty)
        self.hold_util()
        self.guard()

    def hold_util(self) -> float:
        """Rest while the GPU's average utilization is above the limit; returns seconds spent."""
        if self.util is None or self.max_util >= 100:
            return 0.0
        began = self.clock()
        while not self.stopped() and self.clock() - began < UTIL_MAX_WAIT_SECONDS:
            average = self.util()
            if average is None or average <= self.max_util:
                break
            self.sleep(2)
        return self.clock() - began

    def guard(self) -> float:
        """Pause while too hot (checked every few seconds); returns seconds spent cooling."""
        if self.clock() - self.last_check < self.check_every:
            return 0.0
        self.last_check = self.clock()
        if not self._hot(0):
            return 0.0
        began = self.clock()
        self.cooling = True
        while not self.stopped() and self._hot(COOL_MARGIN_C):
            self.on_cooling(self.temps)
            self.sleep(30)
        self.cooling = False
        self.last_check = self.clock()
        self.cooled_s += self.clock() - began
        return self.clock() - began

    def after_batch(self, worked_seconds: float) -> None:
        self.rest(worked_seconds)


def finished_path(job: Job) -> Path:
    """Where the finished render is written: the library, or the overflow disk."""
    if job.store is None:
        return job.output
    return scratch_chunk_dir(job.output, job.store).with_suffix(".mkv")


def link_output(stored: Path, output: Path, source: Path) -> None:
    """Make a render kept on the overflow disk appear at its library path.

    A record beside it says whose it is, for ``sweep_overflow``.
    """
    _write_json(stored.with_suffix(".json"), {"source": str(source), "output": str(output)})
    output.parent.mkdir(parents=True, exist_ok=True)
    pointer = output.with_name(output.name + ".link")
    pointer.unlink(missing_ok=True)
    pointer.symlink_to(stored)
    pointer.replace(output)


# Finished frames that may wait for the encoder; a 4K frame is about 25 MB.
WRITE_AHEAD_FRAMES = 4


class FrameWriter:
    """Writes to the encoder from its own thread, so the next frame is made meanwhile."""

    def __init__(self, write: Callable[[Any], Any], depth: int = WRITE_AHEAD_FRAMES) -> None:
        self._write = write
        self._queue: queue.Queue = queue.Queue(maxsize=depth)
        self._error: BaseException | None = None
        self._thread = threading.Thread(target=self._drain, daemon=True)
        self._thread.start()

    def _drain(self) -> None:
        while (data := self._queue.get()) is not None:
            if self._error is not None:
                continue  # keep taking frames so the producer never blocks
            try:
                self._write(data)
            except BaseException as exc:  # noqa: BLE001 - raised again in the producer
                self._error = exc

    def _check(self) -> None:
        if self._error is not None:
            raise self._error

    def write(self, data: Any) -> None:
        """Queue ``data``; raises what an earlier write raised."""
        self._check()
        self._queue.put(data)

    def stop(self) -> None:
        """Let the thread finish what is queued and end."""
        if self._thread.is_alive():
            self._queue.put(None)
            self._thread.join()

    def close(self) -> None:
        """Wait until everything queued is written; raises if any of it could not be."""
        self.stop()
        self._check()


class Renderer:
    """Runs frames through a Real-ESRGAN model on the GPU. Needs torch and spandrel."""

    def __init__(self, model_dir: Path = MODEL_DIR, work_root: Path = WORK_DIR) -> None:
        import spandrel
        import torch

        self.torch = torch
        self.loader = spandrel.ModelLoader()
        self.model_dir = model_dir
        self.work_root = work_root
        self.models: dict[str, Any] = {}
        self.interpolators: dict[tuple[int, int], Any] = {}
        self.stop_event = threading.Event()
        self.yield_requested: Callable[[Job], bool] = lambda _job: False
        # Rests and cooling pauses end at once when the service is stopped.
        self.gpu_util = GpuUtilization()
        self.throttle = Throttle(
            sleep=self.stop_event.wait,
            stopped=self.stop_event.is_set,
            util=self.gpu_util.average,
        )
        torch.set_num_threads(THREADS)

    def model(self, name: str):
        if name not in self.models:
            if name == LIVE_ACTION_MODEL and DENOISE < 1:
                loaded = self.loader.load_from_state_dict(self._blend(DENOISE))
            else:
                loaded = self.loader.load_from_file(str(self.model_dir / name))
            self.models[name] = loaded.model.cuda().half().eval()
        return self.models[name]

    def _blend(self, strength: float) -> dict[str, Any]:
        """Real-ESRGAN's denoise-strength interpolation of the two general models."""
        torch = self.torch

        def params(name: str) -> dict[str, Any]:
            state = torch.load(self.model_dir / name, map_location="cpu", weights_only=True)
            return state.get("params", state)

        strong, weak = params(LIVE_ACTION_MODEL), params(LIVE_ACTION_WEAK_DENOISE)
        return {k: strength * strong[k] + (1 - strength) * weak[k] for k in strong}

    @property
    def stopping(self) -> bool:
        return self.stop_event.is_set()

    def stop(self) -> None:
        self.stop_event.set()

    def interpolator(self, height: int, width: int):
        if (height, width) not in self.interpolators:
            self.interpolators[height, width] = interpolate.Interpolator(
                self.torch, self.model_dir / interpolate.WEIGHTS, height, width
            )
        return self.interpolators[height, width]

    def render(self, job: Job, progress: Callable[[int, float], None]) -> None:
        width, height, source_rate, start = probe_video(job.frames_from)
        resize = None
        if job.fps:
            if not interpolate.worth_interpolating(source_rate, job.fps):
                raise RuntimeError(f"already runs at {float(source_rate):.0f} fps")
            # Interpolation works at the output size; ffmpeg scales while decoding.
            out_w, out_h = output_size(width, height, job.target_height)
            if (out_w, out_h) != (width, height):
                resize = width, height = out_w, out_h
            rate = interpolate.output_rate(source_rate, job.fps)
        else:
            out_w, out_h = output_size(width, height, job.target_height)
            rate = source_rate
        directory = prepare_chunk_dir(
            job.output, self.work_root, library=bool(job.head_s), store=job.store
        )
        # ``rate``, chunk frames and ``done`` count output frames.
        manifest = load_manifest(directory, job, rate)
        save_manifest(directory, manifest)
        chunk_start = manifest["chunks"][-1]["end_s"] if manifest["chunks"] else 0.0
        if job.head_s and chunk_start >= job.head_s - 0.5:
            return
        done = sum(chunk["frames"] for chunk in manifest["chunks"])
        resumed, started = done, time.time()
        cooled_before = getattr(self.throttle, "cooled_s", 0.0)
        frame_bytes = width * height * 3
        tail = manifest["chunks"][-1].get("tail") if manifest["chunks"] else None
        consumed = interpolate.position(done, source_rate, rate)[0] if job.fps else done
        decoder = self._open_decoder(
            job.frames_from, consumed, source_rate, frame_bytes, tail, resize
        )
        cursor = interpolate.FrameCursor(decoder.stdout, frame_bytes, consumed) if job.fps else None
        fps = None
        try:
            while True:
                if _within(directory.resolve(), self.work_root) and not has_scratch_room(
                    self.work_root, job, completed_bytes=chunk_bytes(job)
                ):
                    raise YieldToRequest
                chunk_end = next_chunk_end(chunk_start, rate, fps)
                if job.head_s:
                    chunk_end = min(chunk_end, max(job.head_s, chunk_start + MIN_CHUNK_SECONDS))
                want = frame_index(chunk_end, rate) - frame_index(chunk_start, rate)
                name = f"{len(manifest['chunks']):06d}.mkv"

                def report(count: int, before: int = done) -> None:
                    elapsed = max(time.time() - started, 1e-6)
                    progress(before + count, (before + count - resumed) / elapsed)

                if cursor is None:
                    got, worked, tail = self._render_chunk(
                        decoder, directory / name, (width, height), (out_w, out_h), rate, job,
                        want, report,
                    )  # fmt: skip
                else:
                    got, worked, tail = self._interpolate_chunk(
                        cursor, directory / name, (width, height), (source_rate, rate), done,
                        want, report,
                    )  # fmt: skip
                if got:
                    done += got
                    end_s = chunk_end if got == want else chunk_start + got / float(rate)
                    manifest["chunks"].append(
                        {
                            "file": name,
                            "start_s": chunk_start,
                            "end_s": end_s,
                            "frames": got,
                            "work_s": round(worked, 2),
                            "tail": tail,
                        }
                    )
                    save_manifest(directory, manifest)
                    concat_list(directory, manifest, rate)
                    fps = got / max(worked, 1e-6)
                if got < want:
                    break  # end of the video
                chunk_start = chunk_end
                if self.yield_requested(job):
                    raise YieldToRequest
                if job.head_s and chunk_start >= job.head_s - 0.5:
                    return  # the read-ahead cache is complete
                # The encoder is closed: the GPU drops to idle while resting.
                self.throttle.rest(worked)
                if self.stopping:
                    raise InterruptedError("stopped")
            if decoder.wait() != 0:
                raise RuntimeError("ffmpeg decode failed")
            if not manifest["chunks"]:
                raise RuntimeError("no frames decoded")
            if self.yield_requested(job):
                raise YieldToRequest
            final = finished_path(job)
            partial = final.with_name(final.name + ".part")
            try:
                joined = run_join(
                    join_command(
                        job.source, concat_list(directory, manifest, rate), partial, start, job.fps
                    ),
                    lambda: self.stopping,
                    lambda: self.yield_requested(job),
                    sleep=self.stop_event.wait,
                )
            except (InterruptedError, YieldToRequest):
                partial.unlink(missing_ok=True)
                raise
            if joined != 0:
                partial.unlink(missing_ok=True)
                raise RuntimeError("ffmpeg join failed")
            partial.replace(final)
            if final != job.output:
                link_output(final, job.output, job.source)
            remove_chunk_dir(directory, self.work_root)
        finally:
            if done > resumed:
                cooled = getattr(self.throttle, "cooled_s", 0.0) - cooled_before
                print(
                    f"{job.source.name}: {done - resumed} frames, cooling {cooled:.0f} s of "
                    f"{time.time() - started:.0f} s"
                )
            if decoder.poll() is None:
                decoder.kill()

    def _open_decoder(
        self,
        source: Path,
        done: int,
        rate: Fraction,
        frame_bytes: int,
        tail: list[str] | None,
        resize: tuple[int, int] | None = None,
    ) -> subprocess.Popen:
        """A decoder whose next frame is frame number ``done`` of the source, exactly."""

        def start(seek: float = 0.0) -> subprocess.Popen:
            return subprocess.Popen(decode_command(source, seek, resize), stdout=subprocess.PIPE)

        def skipped(decoder: subprocess.Popen, count: int) -> subprocess.Popen:
            for _ in zip(range(count), read_frames(decoder.stdout, frame_bytes), strict=False):
                pass
            return decoder

        resume_at = done / float(rate)
        if done and tail and resume_at > RESUME_LOOKBACK_SECONDS:
            seek = resume_at - RESUME_LOOKBACK_SECONDS
            scan = start(seek)
            try:
                skip = locate_resume(
                    read_frames(scan.stdout, frame_bytes),
                    tail,
                    expected=round(RESUME_LOOKBACK_SECONDS * float(rate)),
                    slack=round(2 * float(rate)) + 8,
                )
            finally:
                scan.kill()
                scan.wait()
            if skip is not None:
                # The same seek decodes the same frames, so skipping is exact.
                return skipped(start(seek), skip)
            print(f"resume point not found by content in {source}; counting from the start")
        return skipped(start(), done)

    def _render_chunk(self, decoder, path, size, out_size, rate, job, want, progress):
        """Upscale up to ``want`` frames into one chunk file.

        Returns (frames, work seconds, hashes of the last source frames).
        """
        torch = self.torch
        (width, height), (out_w, out_h) = size, out_size
        frame_bytes = width * height * 3
        batch = 8 if height <= 576 else 1
        net = self.model(job.model)
        tail: list[str] = []

        def feed(writer: FrameWriter) -> tuple[int, float]:
            got, worked = 0, 0.0
            with torch.inference_mode():
                while got < want and not self.stopping:
                    batch_started = time.time()
                    raw = decoder.stdout.read(frame_bytes * min(batch, want - got))
                    count = len(raw) // frame_bytes
                    if count == 0:
                        break
                    # Fingerprint the last frames of the chunk for an exact resume.
                    for index in range(count):
                        if got + index >= want - TAIL_FRAMES:
                            frame = raw[index * frame_bytes : (index + 1) * frame_bytes]
                            tail.append(frame_hash(frame))
                    frames = torch.frombuffer(
                        bytearray(raw[: count * frame_bytes]), dtype=torch.uint8
                    ).view(count, height, width, 3)
                    x = frames.cuda().permute(0, 3, 1, 2).half().div_(255)
                    y = net(x).clamp_(0, 1)
                    if y.shape[-2:] != (out_h, out_w):
                        y = torch.nn.functional.interpolate(
                            y.float(), size=(out_h, out_w), mode="bicubic", antialias=True
                        ).clamp_(0, 1)
                    out = y.mul(255).round_().to(torch.uint8).permute(0, 2, 3, 1).contiguous()
                    writer.write(out.cpu().numpy().tobytes())
                    got += count
                    progress(got)
                    cooled = self.throttle.guard()
                    worked += time.time() - batch_started - cooled
            return got, worked

        got, worked = self._encode_chunk(path, out_size, rate, feed)
        return got, worked, tail[-TAIL_FRAMES:]

    def _interpolate_chunk(self, cursor, path, size, rates, first, want, progress):
        """Make output frames ``first`` .. ``first + want - 1`` of a frame-rate render.

        Returns (frames, work seconds, hashes of the source frames before the next one).
        """
        torch = self.torch
        width, height = size
        source_rate, rate = rates
        net = self.interpolator(height, width)
        prepared: dict[int, tuple] = {}

        def prepare(index: int) -> tuple:
            if index not in prepared:
                frame = torch.frombuffer(bytearray(cursor.get(index)), dtype=torch.uint8)
                x = frame.view(1, height, width, 3).cuda().permute(0, 3, 1, 2).half().div_(255)
                prepared[index] = net.prepare(x)
                for old in [i for i in prepared if i < index - 1]:
                    del prepared[old]
            return prepared[index]

        def frame(index: int) -> bytes | memoryview | None:
            base, fraction = interpolate.position(index, source_rate, rate)
            before = cursor.get(base)
            if before is None or not fraction:
                return before
            after = cursor.get(base + 1)
            if after is None:
                return before  # past the last source frame: hold it
            pair = prepare(base), prepare(base + 1)
            if net.is_cut(*pair):
                return before if fraction < 0.5 else after
            out = net.between(*pair, fraction)
            out = out.mul(255).round_().to(torch.uint8).permute(0, 2, 3, 1).contiguous()
            return out.cpu().numpy().data  # written straight from the array, without a copy

        def feed(writer: FrameWriter) -> tuple[int, float]:
            got, worked = 0, 0.0
            with torch.inference_mode():
                while got < want and not self.stopping:
                    began = time.time()
                    data = frame(first + got)
                    if data is None:
                        break
                    writer.write(data)
                    got += 1
                    progress(got)
                    cooled = self.throttle.guard()
                    worked += time.time() - began - cooled
            return got, worked

        got, worked = self._encode_chunk(path, size, rate, feed)
        next_source = interpolate.position(first + got, source_rate, rate)[0]
        return got, worked, cursor.tail(next_source)

    def _encode_chunk(self, path, out_size, rate, feed) -> tuple[int, float]:
        """Run one chunk's encoder around ``feed``, which writes frames to it."""
        partial = path.with_name(path.name + ".part")
        encoder = subprocess.Popen(chunk_command(partial, *out_size, rate), stdin=subprocess.PIPE)
        writer = FrameWriter(encoder.stdin.write)
        try:
            got, worked = feed(writer)
            writer.close()
            encoder.stdin.close()
            if self.stopping:
                raise InterruptedError("stopped")
            if encoder.wait() != 0:
                raise RuntimeError("ffmpeg encode failed")
            if got:
                partial.replace(path)
            return got, worked
        finally:
            # Killing first releases a writer blocked on a full pipe.
            if encoder.poll() is None:
                encoder.kill()
            writer.stop()
            partial.unlink(missing_ok=True)


def progress_reporter(job: Job, base: dict[str, Any]) -> Callable[[int, float], None]:
    """Status-file writer for one render, at most every five seconds."""
    rate = probe_video(job.frames_from)[2]
    if job.fps:
        rate = interpolate.output_rate(rate, job.fps)
    expected = job.duration * float(rate)
    target = "4K" if job.target_height == 2160 else f"{job.target_height}p"
    if job.fps:
        target += f" {job.fps} fps"
    last = 0.0

    def progress(frames: int, fps: float) -> None:
        nonlocal last
        if time.time() - last < 5:
            return
        last = time.time()
        remaining = max(expected - frames, 0) / fps if fps else None
        write_status(
            {
                **base,
                "state": "rendering",
                "title": job.title,
                "file": job.source.name,
                "source": str(job.source),
                "key": job.key,
                "target": target,
                "model": job.model.removesuffix(".pth"),
                "frames": frames,
                "total_frames": round(expected),
                "fps": round(fps, 1),
                "eta_seconds": round(remaining) if remaining is not None else None,
            }
        )

    return progress


def wait_for_request(
    seconds: float,
    should_stop: Callable[[], bool],
    path: Path | None = None,
    *,
    pause_file: Path = PAUSE_FILE,
) -> None:
    """Sleep until a render or ECU pause is requested, or the delay expires."""
    path = path or PRIORITY_FILE

    def stamp() -> float:
        try:
            return path.stat().st_mtime
        except OSError:
            return 0.0

    before, deadline = stamp(), time.time() + seconds
    while time.time() < deadline and not should_stop():
        if pause_file.exists():
            return
        time.sleep(min(2.0, max(deadline - time.time(), 0.0)))
        if pause_file.exists() or stamp() != before:
            return


def pending_requests(root: Path, db: Path) -> Callable[[], list[str]]:
    """A reader of the requests the queue can act on, in request order.

    A render yields to a request for another video, so a request nothing would render
    (a deleted or finished video, a stray path) must not count: it would stop every
    render at its first check. The catalog is read only when the lists change.
    """
    seen: tuple[tuple[str, ...], tuple[str, ...]] | None = None
    pending: list[str] = []

    def read() -> list[str]:
        nonlocal seen, pending
        requests = load_priority()
        lists = (tuple(requests), tuple(sorted(load_failed())))
        if lists == seen:
            return pending
        planned: set[str] = set()
        if requests:
            try:
                conn = ml.connect(db)
                try:
                    planned = {job.key for job in plan_jobs(root, conn, lists[1], requests)}
                finally:
                    conn.close()
            except (sqlite3.Error, OSError) as exc:
                # Not the video's fault: keep the last answer and look again next time.
                print(f"could not check the render requests: {exc}", file=sys.stderr)
                return pending
        seen, pending = lists, [item for item in requests if item in planned]
        return pending

    return read


def render_one(root: Path, db: Path, min_free_gb: float, source: Path) -> int:
    """Render one selected source under its ECU lease; 75 means replan the queue."""
    conn = ml.connect(db)
    jobs = plan_jobs(root, conn, load_failed(), load_priority())
    conn.close()
    job = next((candidate for candidate in jobs if candidate.key == str(source)), None)
    if job is None:
        return 0
    if not has_room(root, job, min_free_gb):
        return ecu.REQUEUED
    job = place(root, job, min_free_gb) or job
    if needs_scratch(job) and not has_scratch_room(WORK_DIR, job, completed_bytes=chunk_bytes(job)):
        return ecu.REQUEUED

    return render_leased(
        job,
        len(jobs),
        lambda reason: record_failure(job.key, reason),
        requests=pending_requests(root, db),
    )


def render_leased(
    job: Job,
    queued: int,
    on_failure: Callable[[str], Any],
    *,
    failure_status: int = 0,
    heartbeat: Path | None = None,
    requests: Callable[[], list[str]] | None = None,
) -> int:
    """Render ``job`` with the status file, pause and playback yields; returns an exit status.

    ``on_failure`` receives the reason when the video itself fails, and the call
    then returns ``failure_status``. With ``heartbeat``, the render also stops
    when whoever launched it stops touching that file. ``requests`` lists the
    videos waiting to be rendered on demand; without it the request file is taken
    as it is (a pod is given a list its launcher has already checked).
    """
    requests = requests or load_priority
    renderer = Renderer()
    signal.signal(signal.SIGTERM, lambda _signum, _frame: renderer.stop())
    signal.signal(signal.SIGINT, lambda _signum, _frame: renderer.stop())
    if heartbeat is not None:
        threading.Thread(target=watch_heartbeat, args=(heartbeat, renderer), daemon=True).start()
    base = {"state": "idle", "queued": queued, "finished": 0}
    progress = progress_reporter(job, {**base, "duty": renderer.throttle.duty})

    def cooling(
        temps: dict[str, float | None], job: Job = job, base: dict[str, Any] = base
    ) -> None:
        write_status(
            {
                **base,
                "state": "cooling",
                "title": job.title,
                "source": str(job.source),
                "key": job.key,
                **temps,
            }
        )

    renderer.throttle.on_cooling = cooling

    def should_yield(current: Job) -> bool:
        waiting = requests()
        watched = companion(current.key, waiting)
        renderer.throttle.duty = WATCH_DUTY if watched else DUTY
        return bool(
            PAUSE_FILE.exists()
            # Playback of anything else gets the machine to itself.
            or (playback_active() and not watched)
            or (waiting and waiting[0] != current.key)
            # Asked for while caching its start: begin again as a requested render.
            or (current.head_s and current.key in waiting)
        )

    renderer.yield_requested = should_yield
    if companion(job.key, requests()):
        renderer.throttle.duty = WATCH_DUTY
    try:
        renderer.render(job, progress)
    except YieldToRequest:
        return ecu.REQUEUED
    except InterruptedError:
        return ecu.REQUEUED
    except Exception as exc:  # noqa: BLE001 - one bad file must not stop the queue
        print(f"upscale failed for {job.source}: {exc}", file=sys.stderr)
        if is_gpu_unavailable(exc):
            return GPU_UNAVAILABLE
        on_failure(str(exc))
        return failure_status
    return 0


def watch_heartbeat(
    path: Path,
    renderer: Any,
    *,
    timeout: float = HEARTBEAT_TIMEOUT_S,
    interval: float = 2.0,
    clock: Callable[[], float] = time.time,
) -> None:
    """Stop ``renderer`` once ``path`` goes stale: nobody is supervising this render any more."""
    while not renderer.stopping:
        try:
            age = clock() - path.stat().st_mtime
        except OSError:
            age = float("inf")
        if age > timeout:
            print(f"no heartbeat from the launcher in {timeout:g}s; stopping", file=sys.stderr)
            renderer.stop()
            return
        renderer.stop_event.wait(interval)


def job_to_spec(job: Job, queued: int) -> str:
    """A render job as JSON, so a renderer without the catalog can run it."""
    return json.dumps(
        {
            **asdict(job),
            "source": str(job.source),
            "output": str(job.output),
            "input": str(job.input) if job.input else None,
            "store": str(job.store) if job.store else None,
            "queued": queued,
        }
    )


def job_from_spec(text: str) -> tuple[Job, int]:
    spec = json.loads(text)
    queued = int(spec.pop("queued", 0))
    spec["source"], spec["output"] = Path(spec["source"]), Path(spec["output"])
    for name in ("input", "store"):
        if spec.get(name):
            spec[name] = Path(spec[name])
    return Job(**spec), queued


def render_job(environ: Mapping[str, str] | None = None) -> int:
    """Render the job in CLOCKWORK_UPSCALE_JOB (the entry point inside a render pod).

    Needs neither the catalog nor the failure list: a failed video is reported
    in the result file and exit status ``RENDER_FAILED``.
    """
    environ = os.environ if environ is None else environ
    job, queued = job_from_spec(environ["CLOCKWORK_UPSCALE_JOB"])
    result = Path(environ.get("CLOCKWORK_UPSCALE_RESULT_FILE", "/dev/termination-log"))
    heartbeat = environ.get("CLOCKWORK_UPSCALE_HEARTBEAT_FILE")
    return render_leased(
        job,
        queued,
        lambda reason: result.write_text(reason[:4000]),
        failure_status=RENDER_FAILED,
        heartbeat=Path(heartbeat) if heartbeat else None,
    )


def confinement_problems(
    environ: Mapping[str, str],
    connect: Callable[..., Any] = socket.create_connection,
) -> list[str]:
    """What a render pod can do that it should not, or cannot do that it must.

    Checks nothing unless CLOCKWORK_UPSCALE_SELFTEST_LIBRARY is set, which only
    the pod launcher does: on the host there is nothing to confine.
    """
    library = environ.get("CLOCKWORK_UPSCALE_SELFTEST_LIBRARY")
    if not library:
        return []
    root = Path(library)
    problems = []
    try:
        next(root.iterdir(), None)
    except OSError as exc:
        problems.append(f"the library cannot be read: {exc}")
    folders = [(root, False), (root / UPSCALED_DIR, True), (WORK_DIR, True)]
    if environ.get("CLOCKWORK_UPSCALE_OVERFLOW_DIR"):
        folders.append((Path(environ["CLOCKWORK_UPSCALE_OVERFLOW_DIR"]), True))
    for folder, writable in folders:
        probe = folder / f".selftest-{os.getpid()}"
        try:
            probe.touch(exist_ok=False)
        except OSError as exc:
            if writable:
                problems.append(f"{folder} is not writable: {exc}")
        else:
            probe.unlink()
            if not writable:
                problems.append(f"{folder} is writable; it must be mounted read-only")
    api = environ.get("KUBERNETES_SERVICE_HOST")
    if not api:
        problems.append("no in-cluster address to test the network policy against")
    else:
        try:
            connect((api, int(environ.get("KUBERNETES_SERVICE_PORT", "443"))), timeout=5).close()
        except OSError:
            pass
        else:
            problems.append("the pod can open a network connection; the policy is not applied")
    return problems


def selftest(work: Path) -> int:
    """Render a short generated clip end to end and check the sensors the throttle relies on.

    Proves the GPU, the model weights, the NVENC encoder and both temperature
    readings work wherever this runs, without touching the library.
    """
    problems = [
        name
        for name, value in (("GPU", gpu_temperature()), ("CPU", cpu_temperature()))
        if value is None
    ]
    if problems:
        print(f"FAIL no {' or '.join(problems)} temperature: the throttle would not protect it")
        return 1
    confinement = confinement_problems(os.environ)
    for problem in confinement:
        print(f"FAIL {problem}")
    if confinement:
        return 1
    source, output = work / "library" / "selftest.mp4", work / "library" / "selftest.out.mkv"
    source.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-nostdin",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=640x360:rate=24:duration=2",
            "-f",
            "lavfi",
            "-i",
            "sine=duration=2",
            "-c:v",
            "mpeg4",
            "-c:a",
            "aac",
            "-shortest",
            str(source),
        ],  # fmt: skip
        check=True,
    )
    for model in (LIVE_ACTION_MODEL, ANIMATION_MODEL):
        job = Job(source, output, 360, 1080, model, 2.0, "selftest")
        Renderer(work_root=work / "chunks").render(job, lambda _frames, _fps: None)
        height = probe_video(output)[1]
        if height != 1080:
            print(f"FAIL {model} rendered {height} lines, not 1080")
            return 1
        output.unlink()
        print(f"ok   rendered with {model} and encoded with NVENC")
    if (MODEL_DIR / interpolate.WEIGHTS).is_file():
        job = Job(source, output, 360, 360, INTERPOLATION_MODEL, 2.0, "selftest", 60)
        Renderer(work_root=work / "chunks").render(job, lambda _frames, _fps: None)
        rate = probe_video(output)[2]
        if round(rate) != 60:
            print(f"FAIL interpolation made {float(rate):.2f} fps, not 60")
            return 1
        output.unlink()
        print("ok   interpolated to 60 fps")
    else:
        print(f"skip interpolation: {interpolate.WEIGHTS} is not installed")
    return 0


def pause_after_requeue(base: dict[str, Any], job: Job, should_stop: Callable[[], bool]) -> None:
    """Sleep until the ECU will admit the next lease, waking for a render request."""
    answer = ecu.retry_after()
    delay = answer["retry_after_s"]
    if delay <= 0:
        return
    write_status(
        {
            **base,
            "state": "throttled",
            "next": job.title,
            "activity": answer.get("activity", ""),
            "retry_at": time.strftime("%H:%M", time.localtime(time.time() + delay)),
        }
    )
    wait_for_request(delay, should_stop)


def wait_while_paused(
    should_stop: Callable[[], bool],
    status: dict[str, Any],
    *,
    pause_file: Path = PAUSE_FILE,
    paused_file: Path = PAUSED_FILE,
    sleep: Callable[[float], None] = time.sleep,
) -> bool:
    """Acknowledge a lease pause after rendering has yielded and wait for resume."""
    if not pause_file.exists():
        return False
    try:
        requester_pid = int(pause_file.read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        requester_pid = 0
    if requester_pid > 0:
        try:
            os.kill(requester_pid, 0)
        except ProcessLookupError:
            pause_file.unlink(missing_ok=True)
            paused_file.unlink(missing_ok=True)
            return False
        except PermissionError:
            pass
    write_status({**status, "state": "paused"})
    paused_file.parent.mkdir(parents=True, exist_ok=True)
    paused_file.touch(mode=0o600, exist_ok=True)
    try:
        while pause_file.exists() and not should_stop():
            sleep(1.0)
    finally:
        paused_file.unlink(missing_ok=True)
    return not should_stop()


def wait_while_playing(
    should_stop: Callable[[], bool],
    status: dict[str, Any],
    *,
    active: Callable[[], bool] = playback_active,
    sleep: Callable[[float], None] = time.sleep,
    pause_file: Path = PAUSE_FILE,
    paused_file: Path = PAUSED_FILE,
) -> bool:
    """Keep background rendering idle while a browser playback heartbeat is fresh.

    A lease pause requested meanwhile is still acknowledged: nothing is rendering, and a
    requester that hears nothing gives up and fails its job."""
    if not active():
        return False
    write_status({**status, "state": "playback"})
    while active() and not should_stop():
        if pause_file.exists():
            wait_while_paused(
                should_stop, status, pause_file=pause_file, paused_file=paused_file, sleep=sleep
            )
            if active() and not should_stop():
                write_status({**status, "state": "playback"})
        sleep(2.0)
    return not should_stop()


def run(root: Path, db: Path, min_free_gb: float, *, once: bool = False) -> int:
    stopping = threading.Event()
    signal.signal(signal.SIGTERM, lambda _signum, _frame: stopping.set())
    signal.signal(signal.SIGINT, lambda _signum, _frame: stopping.set())
    finished = 0
    gpu_wait = 0.0  # seconds; grows on consecutive GPU failures, resets after a render succeeds
    forgiven = forgive_gpu_failures()
    if forgiven:
        print(f"forgave {forgiven} failure(s) caused by an unusable GPU", file=sys.stderr)
    cleanup_scratch()
    # Only with the library there to say what is still referenced.
    if OVERFLOW_DIR is not None and (root / UPSCALED_DIR).is_dir():
        cleanup_scratch(OVERFLOW_DIR)
    # When each render last started waiting without saving anything, for ECU escalation.
    waiting_since: dict[str, float] = {}
    swept = float("-inf")
    while not stopping.is_set():
        base = {"state": "idle", "finished": finished}
        if not wait_while_paused(stopping.is_set, base) and stopping.is_set():
            break
        if wait_while_playing(
            stopping.is_set,
            base,
            active=lambda: playback_active()
            and not any(companion(key, [key]) for key in load_priority()[:1]),
        ):
            continue
        if stopping.is_set():
            break
        conn = ml.connect(db)
        if time.monotonic() - swept >= 3600 and (root / UPSCALED_DIR).is_dir():
            swept = time.monotonic()
            try:
                sweep_overflow(conn)
            except (sqlite3.Error, OSError) as exc:
                print(f"could not sweep the overflow disk: {exc}", file=sys.stderr)
        try:
            next_retry = retry_failures()
        except OSError as exc:
            next_retry = None
            print(f"could not schedule retries: {exc}", file=sys.stderr)
        jobs = plan_jobs(root, conn, load_failed(), load_priority())
        conn.close()
        base = {"state": "idle", "queued": len(jobs), "finished": finished}
        base["free_gb"] = round(free_bytes(root) / 1024**3)
        base["min_free_gb"] = min_free_gb
        if OVERFLOW_DIR is not None and OVERFLOW_DIR.is_dir():
            base["overflow_free_gb"] = round(free_bytes(OVERFLOW_DIR) / 1024**3)
            base["overflow_min_free_gb"] = OVERFLOW_MIN_FREE_GB
        base["scratch_free_gb"] = round(free_bytes(existing_ancestor(WORK_DIR)) / 1024**3)
        base["scratch_min_free_gb"] = WORK_MIN_FREE_GB
        if not jobs:
            STALL_FILE.unlink(missing_ok=True)  # nothing waits, so nothing is stuck
            write_status({**base, "state": "done"})
            if once:
                return 0
            until = 3600 if next_retry is None else next_retry - time.time()
            wait_for_request(min(3600, max(10, until)), stopping.is_set)
            continue
        job = jobs[0]
        if not has_room(root, job, min_free_gb) and job.key not in load_priority():
            # One disk may be full for this one and still have a place for another.
            job = next((j for j in jobs if has_room(root, j, min_free_gb)), job)
        if not has_room(root, job, min_free_gb):
            write_status({**base, "state": "disk-floor", "next": job.title})
            if once:
                return 0
            wait_for_request(3600, stopping.is_set)
            continue
        if needs_scratch(job) and not has_scratch_room(
            WORK_DIR, job, completed_bytes=chunk_bytes(job)
        ):
            write_status({**base, "state": "scratch-floor", "next": job.title})
            if once:
                return 0
            wait_for_request(3600, stopping.is_set)
            continue
        watched = companion(job.key, load_priority())
        if playback_active() and not watched:
            # The request for what is playing was not first in line: leave the machine alone.
            wait_for_request(10, stopping.is_set)
            continue
        priority = "interactive" if job.key in load_priority() else "batch"
        try:
            kept = saved_chunks(job.output)
            waited = time.time() - waiting_since.setdefault(job.key, time.time())
            along = {"watched": True} if watched else {}
            result = ecu.run_render(priority, root, db, min_free_gb, job.key, waited, **along)
            saved = saved_chunks(job.output) > kept
            if result == 0 or saved:
                waiting_since.pop(job.key, None)
            # A finished render has no chunks left; its output is the progress.
            note_attempt(saved or job.output.exists(), job.title)
            if result == ecu.REQUEUED:
                if once:
                    break
                if wait_while_paused(stopping.is_set, base | {"next": job.title}):
                    continue
                pause_after_requeue(base, job, stopping.is_set)
                continue
            if result == GPU_UNAVAILABLE:
                gpu_wait = gpu_backoff(gpu_wait)
                write_status(
                    {
                        **base,
                        "state": "gpu-unavailable",
                        "next": job.title,
                        "reason": "the GPU renderer is unavailable (driver/library mismatch "
                        "or render pod problem; see the journal)",
                        "retry_at": time.strftime("%H:%M", time.localtime(time.time() + gpu_wait)),
                    }
                )
                if once:
                    return 0
                wait_for_request(gpu_wait, stopping.is_set)
                continue
            if result != 0:
                write_status({**base, "state": "ecu-error", "next": job.title})
                return result
            gpu_wait = 0.0
            if job.key not in load_failed():
                finished += 1
        except Exception as exc:  # noqa: BLE001 - a failed lease can be retried on restart
            print(f"ECU render lease failed for {job.source}: {exc}", file=sys.stderr)
            write_status({**base, "state": "ecu-error", "next": job.title})
            return 2
        if result == 0:
            note_outcome(
                job.key,
                requested=job.key in load_priority(),
                progressed=saved_chunks(job.output) > kept,
            )
        # A finished read-ahead cache served no request; one made meanwhile must stay.
        if not job.head_s or job.key in load_failed():
            drop_request(job.key)
        if once:
            break
    write_status({"state": "stopped", "finished": finished})
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=ml.LIBRARY_ROOT)
    parser.add_argument("--db", type=Path, default=ml.CATALOG_DB)
    parser.add_argument("--min-free-gb", type=float, default=MIN_FREE_GB)
    sub = parser.add_subparsers(dest="command", required=True)
    run_parser = sub.add_parser("run", help="render until the queue is empty or the disk floor")
    run_parser.add_argument("--once", action="store_true", help="render one video and exit")
    render_parser = sub.add_parser("render-one", help=argparse.SUPPRESS)
    render_parser.add_argument("source", type=Path)
    sub.add_parser("queue", help="list the render queue")
    sub.add_parser("render-job", help=argparse.SUPPRESS)
    selftest_parser = sub.add_parser("selftest", help="render a generated clip end to end")
    selftest_parser.add_argument("--work", type=Path, default=Path("/tmp/upscale-selftest"))
    args = parser.parse_args(argv)
    if args.command == "queue":
        conn = ml.connect(args.db)
        jobs = plan_jobs(args.root, conn, load_failed(), load_priority())
        hours = sum(j.head_s or j.duration for j in jobs) / 3600
        size = sum(j.estimated_bytes for j in jobs) / 1024**4
        print(f"{len(jobs)} videos, {hours:.0f} h of video, about {size:.1f} TiB of output")
        for job in jobs[:25]:
            rate = f" {job.fps} fps" if job.fps else ""
            cache = f"first {job.head_s / job.duration:.0%}" if job.head_s else "whole"
            print(
                f"  {job.source_height}p -> {job.target_height}p{rate}  {cache:9} "
                f"{job.model:28} {job.source.name}"
            )
        return 0
    if args.command == "render-job":
        return render_job()
    if args.command == "selftest":
        return selftest(args.work)
    if args.command == "render-one":
        return render_one(args.root, args.db, args.min_free_gb, args.source)
    if RETRY_DELAYS_ERROR:
        parser.error(RETRY_DELAYS_ERROR)
    return run(args.root, args.db, args.min_free_gb, once=args.once)


if __name__ == "__main__":
    raise SystemExit(main())

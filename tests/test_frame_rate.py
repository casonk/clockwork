"""Higher frame rate renders and the 15 fps stream (no GPU or torch needed)."""

from __future__ import annotations

import io
import json
import sys
from fractions import Fraction
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "web"))

import interpolate  # noqa: E402
import media_library as ml  # noqa: E402
import streaming  # noqa: E402
import upscale  # noqa: E402

FILM = Fraction(24000, 1001)


def _touch(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x")
    return path


@pytest.fixture
def library(tmp_path):
    root = tmp_path / "watch"
    source = _touch(root / "movies" / "Drama" / "Network (1976)" / "Network.mkv")
    conn = ml.connect(tmp_path / "lib.sqlite")
    folder = "movies/Drama/Network (1976)"
    conn.execute(
        "INSERT INTO titles (folder, title, kind, category, genres, downloaded_at)"
        " VALUES (?, 'Network', 'movie', 'Drama', '[]', 1)",
        (folder,),
    )
    conn.execute(
        "INSERT INTO files (path, folder, size_bytes, mtime, height, duration_s)"
        " VALUES (?, ?, 1, 1, 720, 600)",
        (str(source), folder),
    )
    conn.commit()
    yield root, source, conn
    conn.close()


def test_targets_keep_ntsc_sources_on_the_ntsc_clock():
    assert interpolate.output_rate(FILM, 60) == Fraction(60000, 1001)
    assert interpolate.output_rate(Fraction(25), 120) == 120
    assert interpolate.worth_interpolating(Fraction(30), 60)
    assert not interpolate.worth_interpolating(Fraction(60000, 1001), 60)
    assert interpolate.worth_interpolating(Fraction(60000, 1001), 120)
    assert not interpolate.worth_interpolating(0, 60)


def test_output_frames_fall_on_and_between_source_frames():
    rate = Fraction(60000, 1001)
    positions = [interpolate.position(i, FILM, rate) for i in range(6)]
    assert [base for base, _ in positions] == [0, 0, 0, 1, 1, 2]
    assert [round(t, 2) for _, t in positions] == [0.0, 0.4, 0.8, 0.2, 0.6, 0.0]


def test_cursor_reads_forward_and_remembers_the_frames_before_a_resume_point():
    cursor = interpolate.FrameCursor(io.BytesIO(b"".join(bytes([i]) * 4 for i in range(12))), 4)
    assert cursor.get(9) == bytes([9]) * 4
    assert cursor.tail(9) == [upscale.frame_hash(bytes([i]) * 4) for i in range(5, 9)]
    assert cursor.get(12) is None
    assert cursor.tail(3) == []  # no longer held


def test_request_keys_round_trip():
    key = upscale.fps_key("/watch/a#1.mkv", 60)
    assert upscale.parse_key(key) == ("/watch/a#1.mkv", 60)
    assert upscale.parse_key("/watch/a.mkv") == ("/watch/a.mkv", 0)
    assert upscale.parse_key("/watch/a.mkv#24fps") == ("/watch/a.mkv#24fps", 0)


def test_variant_names():
    assert upscale.variant_label("ai-4k-60fps") == "AI 4K · 60 fps"
    assert upscale.variant_label("120fps") == "120 fps"
    assert upscale.variant_label("ai-1080p") == "AI 1080p"
    assert not upscale.VARIANT.fullmatch("../60fps")
    with pytest.raises(ValueError):
        upscale.variant_path(Path("/w"), Path("/w/a.mkv"), "24fps")


def test_frame_plan_prefers_the_ai_render_and_caps_120_at_1080p(library):
    root, source, _conn = library
    assert upscale.frame_plan(root, source, 720, 60).variant == "60fps"
    ai = _touch(upscale.output_path(root, source, 2160))
    sixty = upscale.frame_plan(root, source, 720, 60)
    assert (sixty.variant, sixty.input, sixty.height) == ("ai-4k-60fps", ai, 2160)
    fast = upscale.frame_plan(root, source, 720, 120)
    assert (fast.variant, fast.input, fast.height) == ("ai-1080p-120fps", ai, 1080)


def test_a_started_render_keeps_its_input_when_the_ai_version_appears(library):
    root, source, _conn = library
    upscale.chunk_dir(upscale.variant_path(root, source, "60fps")).mkdir(parents=True)
    _touch(upscale.output_path(root, source, 2160))
    assert upscale.frame_plan(root, source, 720, 60).input == source


def test_every_video_gets_60_fps_after_its_ai_version(library):
    root, source, conn = library
    plan = lambda **kw: upscale.plan_jobs(root, conn, interpolating=True, **kw)  # noqa: E731
    assert [job.fps for job in plan()] == [0]  # the AI version comes first
    ai = plan()[0]
    _touch(ai.output)
    (sixty,) = plan()
    assert (sixty.fps, sixty.input, sixty.output.name) == (60, ai.output, "Network.ai-4k-60fps.mkv")
    _touch(sixty.output)
    assert plan() == []  # 120 fps is never made unasked
    assert [j.fps for j in plan(priority=[upscale.fps_key(source, 120)])] == [120]


def test_60_fps_starts_from_the_original_when_the_ai_render_failed(library):
    root, source, conn = library
    (job,) = upscale.plan_jobs(root, conn, failed=[str(source)], interpolating=True)
    assert (job.fps, job.input) == (60, source)
    key = upscale.fps_key(source, 60)
    assert upscale.plan_jobs(root, conn, failed=[str(source), key], interpolating=True) == []


def test_background_60_fps_needs_the_weights(library, tmp_path, monkeypatch):
    root, source, conn = library
    monkeypatch.setattr(upscale, "MODEL_DIR", tmp_path / "none")
    assert upscale.plan_jobs(root, conn, failed=[str(source)]) == []
    _touch(tmp_path / "none" / interpolate.WEIGHTS)
    assert [j.fps for j in upscale.plan_jobs(root, conn, failed=[str(source)])] == [60]


def test_requested_renders_come_first(library):
    root, source, conn = library
    key = upscale.fps_key(source, 60)
    first, second = upscale.plan_jobs(root, conn, priority=[key], interpolating=True)
    assert (first.key, first.fps, first.target_height) == (key, 60, 720)
    assert second.key == str(source)


@pytest.mark.parametrize(
    ("category", "genres", "rank", "name"),
    [
        ("Action", "[]", 0, "high"),
        ("Documentary", '["nature documentary"]', 0, "high"),
        ("Comedy", '["comedy"]', 1, "normal"),
        (None, "[]", 1, "normal"),
        ("Animation", '["action"]', 2, "low"),
        ("Comedy", '["adult animated television series"]', 2, "low"),
    ],
)
def test_title_priority_puts_animation_last(category, genres, rank, name):
    priority = upscale.title_priority({"category": category, "genres": genres})
    assert (priority.rank, priority.name) == (rank, name)
    assert priority.advice


def test_job_spec_and_commands_carry_the_frame_rate(library, tmp_path):
    root, source, conn = library
    job = upscale.plan_jobs(root, conn, priority=[upscale.fps_key(source, 120)])[0]
    assert upscale.job_from_spec(upscale.job_to_spec(job, 2)) == (job, 2)
    assert job.estimated_bytes > upscale.plan_jobs(root, conn)[0].estimated_bytes * 0.5
    assert "scale=1920:1080:flags=lanczos" in upscale.decode_command(source, size=(1920, 1080))
    assert "-vf" not in upscale.decode_command(source)
    assert any("120 fps" in part for part in upscale.join_command(source, source, source, fps=120))


def test_manifest_from_another_input_is_thrown_away(library, tmp_path):
    root, source, conn = library
    job = upscale.plan_jobs(root, conn, priority=[upscale.fps_key(source, 60)])[0]
    directory = tmp_path / "chunks"
    rate = Fraction(60000, 1001)
    manifest = upscale.load_manifest(directory, job, rate)
    _touch(directory / "000000.mkv")
    manifest["chunks"] = [{"file": "000000.mkv", "frames": 360, "end_s": 6.0}]
    upscale.save_manifest(directory, manifest)
    assert upscale.load_manifest(directory, job, rate)["chunks"]
    manifest["input"] = "/elsewhere.mkv"
    upscale.save_manifest(directory, manifest)
    assert upscale.load_manifest(directory, job, rate)["chunks"] == []


def test_frame_state_follows_its_own_key(library):
    root, source, _conn = library
    key = upscale.fps_key(source, 60)
    status = {
        "state": "rendering",
        "source": str(source),
        "key": key,
        "frames": 1,
        "total_frames": 4,
    }
    assert upscale.frame_state(root, source, 720, 60, status, [], {})["percent"] == 25.0
    # The AI version of the same video is not the thing being rendered.
    assert upscale.render_state(root, source, 720, status, [], {})["state"] == "none"
    assert upscale.frame_state(root, source, 720, 60, {}, [key], {})["state"] == "queued"
    assert upscale.frame_state(root, source, 720, 60, {}, [], {key: "x"})["state"] == "failed"
    _touch(upscale.variant_path(root, source, "60fps"))
    assert upscale.frame_state(root, source, 720, 60, {}, [], {})["state"] == "ready"
    assert [v for v, _ in upscale.frame_versions(root, source)] == ["60fps"]


def test_fifteen_fps_is_filtered_while_streaming(tmp_path):
    command = streaming.transcode_command(tmp_path / "a.mkv", tmp_path, 0, "libx264", fps=15)
    assert command[command.index("-vf") + 1] == "fps=15,format=yuv420p"
    plain = streaming.transcode_command(tmp_path / "a.mkv", tmp_path, 0, "libx264")
    assert plain[plain.index("-vf") + 1] == "format=yuv420p"


def test_high_frame_rates_get_more_bits_and_15_fps_does_not():
    info = streaming.MediaInfo(60, ".mkv", "hevc", "yuv420p", "aac", height=1080, frame_rate=59.94)
    base = streaming.PROFILES["original"]
    assert streaming.for_source(base, info).maxrate_kbps == base.maxrate_kbps * 1.5
    assert streaming.for_source(base, info, 15).maxrate_kbps == base.maxrate_kbps


def test_each_frame_rate_has_its_own_stream_session(tmp_path):
    source = _touch(tmp_path / "a.mkv")
    info = streaming.MediaInfo(60, ".mkv", "h264", "yuv420p", "aac", height=720, frame_rate=30.0)
    manager = streaming.StreamManager(tmp_path / "cache", probe=lambda _path: info)
    full, slow = manager.session(source), manager.session(source, fps=15)
    assert full.key != slow.key and slow.fps == 15


def test_probe_reads_the_frame_rate(tmp_path):
    class Done:
        stdout = json.dumps(
            {"streams": [{"codec_type": "video", "avg_frame_rate": "24000/1001"}], "format": {}}
        )

    info = streaming.probe_media(tmp_path / "a.mkv", runner=lambda *a, **k: Done())
    assert round(info.frame_rate, 3) == 23.976
    assert streaming._frame_rate("0/0") is None

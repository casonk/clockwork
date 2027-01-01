"""Tests for the experimental AI super-resolution queue (no GPU or torch needed)."""

from __future__ import annotations

import json
import os
import signal
import sqlite3
import subprocess
import sys
from dataclasses import replace
from fractions import Fraction
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "web"))

import ecu  # noqa: E402
import media_library as ml  # noqa: E402
import streaming  # noqa: E402
import upscale  # noqa: E402


def _touch(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x")
    return path


def test_targets_by_source_height():
    assert upscale.target_height(360) == 1080
    assert upscale.target_height(576) == 1080
    assert upscale.target_height(720) == 2160
    assert upscale.target_height(1080) == 2160
    assert upscale.target_height(2160) is None
    assert upscale.target_height(None) is None


def test_output_paths_mirror_the_library_under_a_hidden_folder(tmp_path):
    source = (
        tmp_path / "movies" / "Comedy" / "Hot Rod (2007)" / "Hot_Rod_2007_1080p_Akiva_Schaffer.mkv"
    )
    assert upscale.output_path(tmp_path, source, 2160) == (
        tmp_path / ".upscaled" / "movies" / "Comedy" / "Hot Rod (2007)"
        / "Hot_Rod_2007_1080p_Akiva_Schaffer.ai-4k.mkv"
    )  # fmt: skip
    assert upscale.output_path(tmp_path, source, 1080).name.endswith(".ai-1080p.mkv")
    assert upscale.upscaled_versions(tmp_path, source) == []
    _touch(upscale.output_path(tmp_path, source, 2160))
    assert upscale.upscaled_versions(tmp_path, source) == [
        ("AI 4K", upscale.output_path(tmp_path, source, 2160))
    ]


def _catalog(tmp_path):
    root = tmp_path / "watch"
    conn = ml.connect(tmp_path / "lib.sqlite")
    entries = [
        ("movies/Comedy/Hot Rod (2007)", "Hot Rod", "Comedy", '["comedy"]', 1080, 5280, 100),
        ("shows/Futurama (1999)", "Futurama", None, '["adult animated television series"]', 360, 1300, 50),
        ("movies/Drama/Network (1976)", "Network", "Drama", '["drama"]', 720, 7260, 300),
        ("movies/Drama/Old (1950)", "Old", "Drama", '["drama"]', 360, 6000, 10),
        ("movies/Sci-Fi/Big (2025)", "Big", "Sci-Fi", '["science fiction"]', 2160, 7000, 400),
    ]  # fmt: skip
    for rel, title, category, genres, height, duration, downloaded in entries:
        folder = root / rel
        video = _touch(folder / f"{title.replace(' ', '_')}.mkv")
        conn.execute(
            "INSERT INTO titles (folder, kind, title, genres, category, downloaded_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (str(folder), rel.split("/")[0], title, genres, category, downloaded),
        )
        conn.execute(
            "INSERT INTO files (path, folder, height, duration_s) VALUES (?, ?, ?, ?)",
            (str(video), str(folder), height, duration),
        )
    conn.commit()
    return root, conn


def test_queue_orders_lowest_resolution_then_newest_and_picks_models(tmp_path):
    root, conn = _catalog(tmp_path)

    jobs = upscale.plan_jobs(root, conn, read_ahead=False)

    # Animation is last, though it is the lowest resolution here.
    assert [j.title for j in jobs] == ["Old", "Network", "Hot Rod", "Futurama"]
    assert [j.target_height for j in jobs] == [1080, 2160, 2160, 1080]
    assert jobs[-1].model == upscale.ANIMATION_MODEL
    assert {j.model for j in jobs[:-1]} == {upscale.LIVE_ACTION_MODEL}


def test_queue_skips_rendered_and_failed_videos(tmp_path):
    root, conn = _catalog(tmp_path)
    first, second, *_ = upscale.plan_jobs(root, conn, read_ahead=False)
    _touch(first.output)

    remaining = upscale.plan_jobs(root, conn, failed=[str(second.source)], read_ahead=False)

    assert [j.title for j in remaining] == ["Hot Rod", "Futurama"]


def test_disk_floor_accounts_for_the_estimated_output(tmp_path):
    root, conn = _catalog(tmp_path)
    job = next(j for j in upscale.plan_jobs(root, conn) if j.title == "Hot Rod")  # 88 min to 4K
    gib = 1024**3
    estimate = job.estimated_bytes
    assert 10 * gib < estimate < 15 * gib
    assert upscale.has_room(root, job, 1000, free=lambda _p: 1100 * gib)
    assert not upscale.has_room(root, job, 1000, free=lambda _p: 1005 * gib)
    scratch = tmp_path / "nvme" / "upscale-work"
    assert upscale.has_scratch_room(scratch, job, 100, free=lambda _p: 200 * gib)
    assert not upscale.has_scratch_room(scratch, job, 100, free=lambda _p: 105 * gib)
    assert upscale.has_scratch_room(
        scratch,
        job,
        100,
        free=lambda _p: 105 * gib,
        completed_bytes=job.estimated_bytes,
    )


def test_output_sizes_keep_aspect_and_even_width():
    assert upscale.output_size(480, 360, 1080) == (1440, 1080)
    assert upscale.output_size(1920, 1040, 2160) == (3988, 2160)
    assert upscale.output_size(1920, 800, 2160) == (5184, 2160)


def test_chunks_are_video_only_and_the_join_encodes_audio_once(tmp_path):
    chunk = upscale.chunk_command(tmp_path / "000000.mkv.part", 1440, 1080, Fraction(30000, 1001))
    assert chunk[chunk.index("-framerate") + 1] == "30000/1001"
    assert chunk[chunk.index("-colorspace") + 1] == "bt709"
    assert chunk[chunk.index("-c:v") + 1] == "hevc_nvenc"
    assert "-c:a" not in chunk and "-map" not in chunk

    join = upscale.join_command(Path("/in.mp4"), tmp_path / "chunks.ffconcat", tmp_path / "o", 1.5)
    assert join[join.index("-itsoffset") + 1] == "1.500000"
    assert join[join.index("-f") + 1] == "concat"
    assert join[join.index("-c:v") + 1] == "copy" and join[join.index("-c:a") + 1] == "aac"
    assert "-hwaccel" not in upscale.decode_command(Path("/in.mp4"))


def test_final_join_yields_to_playback():
    class Process:
        returncode = None
        terminated = False

        def poll(self):
            return self.returncode

        def terminate(self):
            self.terminated = True
            self.returncode = -15

        def wait(self, timeout=None):
            return self.returncode

    process = Process()

    try:
        upscale.run_join(
            ["ffmpeg"],
            lambda: False,
            lambda: True,
            popen=lambda _command: process,
            sleep=lambda _seconds: None,
        )
    except upscale.YieldToRequest:
        pass
    else:
        raise AssertionError("the final HDD join did not yield to playback")

    assert process.terminated


def test_final_join_stops_normally_and_force_kills_after_a_timeout():
    class Process:
        returncode = None
        terminated = False
        killed = False
        timeout_once = False

        def poll(self):
            return self.returncode

        def terminate(self):
            self.terminated = True
            if not self.timeout_once:
                self.returncode = -15

        def wait(self, timeout=None):
            if timeout is not None and self.timeout_once:
                self.timeout_once = False
                raise subprocess.TimeoutExpired("ffmpeg", timeout)
            return self.returncode

        def kill(self):
            self.killed = True
            self.returncode = -9

    normal = Process()

    def finish(_seconds):
        normal.returncode = 0

    assert (
        upscale.run_join(
            ["ffmpeg"], lambda: False, lambda: False, popen=lambda _command: normal, sleep=finish
        )
        == 0
    )
    assert not normal.terminated

    stopped = Process()
    with pytest.raises(InterruptedError, match="stopped"):
        upscale.run_join(
            ["ffmpeg"],
            lambda: True,
            lambda: False,
            popen=lambda _command: stopped,
            sleep=lambda _seconds: None,
        )
    assert stopped.terminated

    stuck = Process()
    stuck.timeout_once = True
    with pytest.raises(InterruptedError, match="stopped"):
        upscale.run_join(
            ["ffmpeg"],
            lambda: True,
            lambda: False,
            popen=lambda _command: stuck,
            sleep=lambda _seconds: None,
        )
    assert stuck.terminated and stuck.killed and stuck.returncode == -9


def test_decoder_seeks_roughly_and_keeps_source_timestamps():
    command = upscale.decode_command(Path("/in.mkv"), 42.5)
    assert command[command.index("-ss") + 1] == "42.500000"
    assert command.index("-ss") < command.index("-i")
    assert command[command.index("-enc_time_base:v") + 1] == "demux"
    assert "-ss" not in upscale.decode_command(Path("/in.mkv"))


def test_resume_point_is_found_by_frame_content():
    frames = [bytes([n]) * 4 for n in range(100)]
    tail = [upscale.frame_hash(f) for f in frames[46:50]]  # frames 46-49 already rendered

    assert upscale.locate_resume(iter(frames), tail, expected=48, slack=10) == 50
    # Not within the scanned window, or not unique (a still scene): give up.
    assert upscale.locate_resume(iter(frames), tail, expected=20, slack=10) is None
    still = [b"\0" * 4] * 100
    still_tail = [upscale.frame_hash(still[0])] * 4
    assert upscale.locate_resume(iter(still), still_tail, expected=50, slack=10) is None

    stream = __import__("io").BytesIO(b"".join(frames[:3]) + b"xx")
    assert list(upscale.read_frames(stream, 4)) == frames[:3]  # partial frame dropped


def test_chunks_are_whole_segments_sized_for_about_a_minute_of_work():
    rate = Fraction(24000, 1001)
    assert upscale.next_chunk_end(0, rate, None) == 12  # first chunk: speed unknown
    assert upscale.next_chunk_end(12, rate, 18.0) == 12 + 42  # 45 s of video, whole segments
    assert upscale.next_chunk_end(0, rate, 1.5) == 6  # slow 4K renders: one segment
    assert upscale.next_chunk_end(0, rate, 500.0) == 120  # capped
    # Boundaries come from absolute times, so chunk frame counts never drift.
    assert upscale.frame_index(12, rate) == 288 and upscale.frame_index(54, rate) == 1295


def _job(tmp_path, model=upscale.LIVE_ACTION_MODEL):
    return upscale.Job(
        tmp_path / "in.mkv", tmp_path / "out.ai-4k.mkv", 1080, 2160, model, 60.0, "T"
    )


def test_manifest_resumes_matching_chunks_and_discards_others(tmp_path):
    rate = Fraction(24, 1)
    job = _job(tmp_path)
    directory = upscale.chunk_dir(job.output)
    assert directory.name == "out.ai-4k.mkv.chunks"

    manifest = upscale.load_manifest(directory, job, rate)
    assert manifest["chunks"] == [] and manifest["rate"] == "24/1"
    manifest["chunks"].append({"file": "000000.mkv", "start_s": 0, "end_s": 12, "frames": 288})
    upscale.save_manifest(directory, manifest)
    (directory / "000000.mkv").write_bytes(b"x")

    assert upscale.load_manifest(directory, job, rate)["chunks"][0]["frames"] == 288
    listing = upscale.concat_list(directory, manifest, rate).read_text()
    assert "file '000000.mkv'\nduration 12.000000" in listing

    other = _job(tmp_path, model=upscale.ANIMATION_MODEL)
    assert upscale.load_manifest(directory, other, rate)["chunks"] == []
    assert directory.is_dir() and not list(directory.iterdir())  # stale chunks removed

    upscale.save_manifest(directory, manifest)  # chunk file missing: start over
    assert upscale.load_manifest(directory, job, rate)["chunks"] == []


def test_new_chunks_live_in_scratch_behind_a_library_symlink(tmp_path):
    output = tmp_path / "watch" / ".upscaled" / "movie.ai-4k.mkv"
    work = tmp_path / "nvme" / "upscale-work"

    directory = upscale.prepare_chunk_dir(output, work)
    (directory / "chunk.mkv").write_bytes(b"video")

    assert directory == upscale.chunk_dir(output)
    assert directory.is_symlink()
    assert directory.resolve() == upscale.scratch_chunk_dir(output, work)
    assert (directory / "chunk.mkv").read_bytes() == b"video"

    upscale.remove_chunk_dir(directory, work)
    assert not directory.exists() and not directory.is_symlink()
    assert not upscale.scratch_chunk_dir(output, work).exists()


def test_chunk_staging_replaces_unsafe_entries_and_removes_legacy_work(tmp_path):
    work = tmp_path / "work"

    unsafe_output = tmp_path / "watch" / ".upscaled" / "unsafe.mkv"
    unsafe_pointer = upscale.chunk_dir(unsafe_output)
    unsafe_pointer.parent.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    unsafe_pointer.symlink_to(outside, target_is_directory=True)
    staged = upscale.prepare_chunk_dir(unsafe_output, work)
    assert staged.is_symlink() and upscale._within(staged.resolve(), work)
    assert outside.is_dir()

    file_output = tmp_path / "watch" / ".upscaled" / "file.mkv"
    file_pointer = upscale.chunk_dir(file_output)
    file_pointer.write_text("not a chunk directory")
    assert upscale.prepare_chunk_dir(file_output, work, library=True) == file_pointer
    assert file_pointer.is_dir()

    nested = file_pointer / "nested"
    nested.mkdir()
    (nested / "chunk").write_bytes(b"video")
    upscale._empty_directory(file_pointer)
    assert not list(file_pointer.iterdir())

    legacy_output = tmp_path / "watch" / ".upscaled" / "legacy.mkv"
    legacy = upscale.chunk_dir(legacy_output)
    legacy.mkdir()
    (legacy / "chunk.mkv").write_bytes(b"video")
    upscale.remove_chunk_dir(legacy, work)
    assert not legacy.exists()


def test_legacy_library_chunks_resume_without_being_moved(tmp_path):
    output = tmp_path / "watch" / ".upscaled" / "movie.ai-4k.mkv"
    legacy = upscale.chunk_dir(output)
    legacy.mkdir(parents=True)

    assert upscale.prepare_chunk_dir(output, tmp_path / "nvme") == legacy
    assert legacy.is_dir() and not legacy.is_symlink()


def test_scratch_cleanup_removes_finished_and_old_orphans(tmp_path):
    work = tmp_path / "work"
    finished = tmp_path / "watch" / ".upscaled" / "done.mkv"
    finished.parent.mkdir(parents=True)
    finished.write_bytes(b"done")
    finished_dir = upscale.prepare_chunk_dir(finished, work)
    upscale.save_manifest(
        finished_dir,
        {"output": str(finished), "source": "/source.mkv", "chunks": []},
    )
    orphan = work / "orphan"
    orphan.mkdir(parents=True)
    (orphan / "junk").write_text("x")
    os.utime(orphan, (1, 1))

    assert upscale.cleanup_scratch(work, max_age_seconds=1) == 2
    assert not finished_dir.exists() and not orphan.exists()


def test_scratch_cleanup_ignores_missing_and_non_directory_entries(tmp_path):
    assert upscale.cleanup_scratch(tmp_path / "missing") == 0

    work = tmp_path / "work"
    work.mkdir()
    regular = work / "keep.txt"
    regular.write_text("not render state")
    target = tmp_path / "target"
    target.mkdir()
    link = work / "keep-link"
    link.symlink_to(target, target_is_directory=True)

    assert upscale.cleanup_scratch(work, max_age_seconds=0) == 0
    assert regular.read_text() == "not render state"
    assert link.is_symlink() and target.is_dir()


def test_chunk_bytes_counts_finished_chunks_and_ignores_disappeared_entries(tmp_path):
    job = _job(tmp_path)
    directory = upscale.chunk_dir(job.output)
    directory.mkdir(parents=True)
    (directory / "one.mkv").write_bytes(b"123")
    (directory / "two.mkv").write_bytes(b"45")
    (directory / "gone.mkv").symlink_to(tmp_path / "already-removed")

    assert upscale.chunk_bytes(job) == 5


def test_interrupted_renders_resume_before_new_ones(tmp_path):
    root, conn = _catalog(tmp_path)
    jobs = upscale.plan_jobs(root, conn, read_ahead=False)
    hot_rod = next(j for j in jobs if j.title == "Hot Rod")
    directory = upscale.chunk_dir(hot_rod.output)
    directory.mkdir(parents=True)

    # Nothing saved yet: an empty chunk folder does not jump the queue.
    assert [j.title for j in upscale.plan_jobs(root, conn, read_ahead=False)] == [
        j.title for j in jobs
    ]
    upscale.save_manifest(directory, {"chunks": [{"file": "000000.mkv"}]})
    assert [j.title for j in upscale.plan_jobs(root, conn, read_ahead=False)][0] == "Hot Rod"
    requested = [str(jobs[1].source)]
    assert (
        upscale.plan_jobs(root, conn, priority=requested, read_ahead=False)[0].title
        == jobs[1].title
    )


def test_status_and_failures_round_trip(tmp_path, monkeypatch):
    status = tmp_path / "status.json"
    upscale.write_status({"state": "rendering", "frames": 10}, status)
    assert upscale.read_status(status)["frames"] == 10
    assert upscale.read_status(tmp_path / "missing.json") == {}

    failed = tmp_path / "failed.json"
    upscale.record_failure(Path("/a.mkv"), "ffmpeg failed", failed)
    assert upscale.load_failed(failed) == {"/a.mkv": "ffmpeg failed"}


def test_progress_reporter_writes_eta(tmp_path, monkeypatch):
    status = tmp_path / "status.json"
    monkeypatch.setattr(upscale, "STATUS_FILE", status)
    monkeypatch.setattr(
        upscale, "write_status", lambda data, path=status: path.write_text(json.dumps(data))
    )
    monkeypatch.setattr(upscale, "probe_video", lambda _p: (480, 360, Fraction(25), 0.0))
    job = upscale.Job(
        Path("/v.mkv"), Path("/o.mkv"), 360, 1080, upscale.ANIMATION_MODEL, 100.0, "V"
    )

    upscale.progress_reporter(job, {"queued": 3})(500, 50.0)

    data = json.loads(status.read_text())
    assert data["state"] == "rendering" and data["total_frames"] == 2500
    assert data["eta_seconds"] == 40 and data["target"] == "1080p" and data["queued"] == 3


class FakeClock:
    def __init__(self):
        self.now = 0.0
        self.slept = []

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds

    def clock(self):
        return self.now


def test_throttle_rests_while_the_gpu_average_is_above_the_limit():
    fake = FakeClock()
    averages = iter([80.0, 65.0, 51.0, 49.0])
    throttle = upscale.Throttle(
        0.5,
        gpu=lambda: 50.0,
        cpu=lambda: 50.0,
        sleep=fake.sleep,
        clock=fake.clock,
        util=lambda: next(averages),
        max_util=50,
    )

    throttle.after_batch(1.0)

    assert fake.slept == [1.0, 2, 2, 2]  # duty rest, then waits until 49 <= 50


def test_throttle_wait_for_utilization_is_bounded_and_ignores_missing_readings():
    fake = FakeClock()
    throttle = upscale.Throttle(
        1.0,
        gpu=lambda: 50.0,
        cpu=lambda: 50.0,
        sleep=fake.sleep,
        clock=fake.clock,
        util=lambda: 99.0,
        max_util=50,
    )
    assert throttle.hold_util() == upscale.UTIL_MAX_WAIT_SECONDS
    blind = upscale.Throttle(1.0, sleep=fake.sleep, clock=fake.clock, util=lambda: None)
    assert blind.hold_util() == 0.0


def test_gpu_utilization_averages_the_window():
    now = [0.0]
    util = upscale.GpuUtilization(window=10, clock=lambda: now[0], command=("true",))
    util.process = object()  # no streaming in the test
    assert util.average() is None
    for t, v in [(0, 100), (3, 40), (6, 30), (12, 20)]:
        now[0] = t
        util.add(v)
    now[0] = 12
    assert util.average() == (40 + 30 + 20) / 3  # the t=0 sample fell out of the window


def test_throttle_never_works_more_than_the_duty_ceiling():
    throttle = upscale.Throttle(duty=1.0)
    assert throttle.duty == upscale.MAX_DUTY == 0.5
    throttle.duty = 0.2
    assert throttle.duty == 0.2
    throttle.duty = 1.0
    assert throttle.duty == 0.5


def test_throttle_rests_to_keep_the_duty_cycle():
    fake = FakeClock()
    throttle = upscale.Throttle(
        0.25, gpu=lambda: 50.0, cpu=lambda: 50.0, sleep=fake.sleep, clock=fake.clock
    )

    throttle.after_batch(1.0)

    assert fake.slept == [3.0]  # 1 s of work, 3 s of rest: 25% duty


def test_throttle_pauses_when_hot_until_both_cool_below_the_margin():
    fake = FakeClock()
    gpu = iter([73.0, 70.0, 66.0, 65.0])
    events = []
    throttle = upscale.Throttle(
        0.5, 72, 78, gpu=lambda: next(gpu), cpu=lambda: 60.0, sleep=fake.sleep, clock=fake.clock
    )
    throttle.on_cooling = events.append

    throttle.after_batch(0.1)

    # 73 trips it; 70 and 66 are not yet 6 C below 72; 65 resumes.
    assert fake.slept == [0.1, 30, 30]  # 0.1 s of rest for 0.1 s of work, then two cooling waits
    assert [e["gpu_c"] for e in events] == [70.0, 66.0]
    assert not throttle.cooling


def test_throttle_only_checks_temperatures_every_few_seconds():
    fake = FakeClock()
    reads = []
    throttle = upscale.Throttle(
        1.0,
        gpu=lambda: reads.append("gpu") or 40.0,
        cpu=lambda: 40.0,
        sleep=fake.sleep,
        clock=fake.clock,
        check_every=10,
    )
    for _ in range(5):
        throttle.after_batch(0.5)
        fake.now += 1
    assert reads == ["gpu"]


def test_steady_cpu_temperature_ignores_spikes(monkeypatch):
    monkeypatch.setattr(upscale.time, "sleep", lambda _s: None)
    readings = iter([62.0, 79.0, 63.0, 61.0, 80.0, 62.0])
    assert upscale.steady_cpu_temperature(read=lambda: next(readings)) == 63.0
    assert upscale.steady_cpu_temperature(read=lambda: None) is None


def test_cpu_temperature_reads_the_package_sensor(tmp_path):
    (tmp_path / "hwmon0").mkdir()
    (tmp_path / "hwmon0" / "name").write_text("nvme\n")
    (tmp_path / "hwmon5").mkdir()
    (tmp_path / "hwmon5" / "name").write_text("coretemp\n")
    (tmp_path / "hwmon5" / "temp1_input").write_text("64000\n")
    assert upscale.cpu_temperature(tmp_path) == 64.0
    assert upscale.cpu_temperature(tmp_path / "missing") is None


def test_new_requests_move_ahead_of_older_requests_and_background_jobs(tmp_path):
    root, conn = _catalog(tmp_path)
    priority = tmp_path / "priority.json"
    failed = tmp_path / "failed.json"
    hot_rod = root / "movies/Comedy/Hot Rod (2007)/Hot_Rod.mkv"
    network = root / "movies/Drama/Network (1976)/Network.mkv"
    upscale.record_failure(network, "ffmpeg failed", failed)

    assert upscale.request_render(hot_rod, priority, failed) == 0
    assert upscale.request_render(network, priority, failed) == 0
    assert upscale.load_priority(priority) == [str(network), str(hot_rod)]
    assert upscale.request_render(hot_rod, priority, failed) == 0  # no duplicate
    assert upscale.load_priority(priority) == [str(hot_rod), str(network)]
    assert upscale.load_failed(failed) == {}  # a requested failure is retried

    jobs = upscale.plan_jobs(root, conn, priority=upscale.load_priority(priority))
    assert [j.title for j in jobs] == ["Hot Rod", "Network", "Old", "Futurama"]

    upscale.drop_request(hot_rod, priority)
    assert upscale.load_priority(priority) == [str(network)]


def test_only_requests_the_queue_can_render_count(tmp_path, monkeypatch):
    root, conn = _catalog(tmp_path)
    jobs = upscale.plan_jobs(root, conn)
    done, failed_job, waiting = jobs[0], jobs[1], jobs[2]
    _touch(done.output)
    priority, failed = tmp_path / "priority.json", tmp_path / "failed.json"
    monkeypatch.setattr(upscale, "PRIORITY_FILE", priority)
    monkeypatch.setattr(upscale, "FAILED_FILE", failed)
    failed.write_text(json.dumps({str(failed_job.source): "broken"}))
    stray = str(tmp_path / "gone" / "stray.mkv")
    priority.write_text(
        json.dumps([stray, str(done.source), str(failed_job.source), str(waiting.source)])
    )
    read = upscale.pending_requests(root, tmp_path / "lib.sqlite")

    assert read() == [str(waiting.source)]
    # A new request is picked up while a render is under way.
    upscale.request_render(failed_job.source)
    assert read() == [str(failed_job.source), str(waiting.source)]
    priority.write_text(json.dumps([stray]))
    assert read() == []


def test_the_catalog_is_read_only_when_the_lists_change(tmp_path, monkeypatch):
    root, conn = _catalog(tmp_path)
    video = upscale.plan_jobs(root, conn)[0].source
    upscale.request_render(video)
    plans = []
    real = upscale.plan_jobs
    monkeypatch.setattr(upscale, "plan_jobs", lambda *a: plans.append(1) or real(*a))
    read = upscale.pending_requests(root, tmp_path / "lib.sqlite")
    assert read() == read() == [str(video)]
    assert len(plans) == 1


def test_an_unreadable_catalog_keeps_the_last_answer(tmp_path, monkeypatch):
    root, conn = _catalog(tmp_path)
    first, second = (job.source for job in upscale.plan_jobs(root, conn)[:2])
    upscale.request_render(first)
    read = upscale.pending_requests(root, tmp_path / "lib.sqlite")
    assert read() == [str(first)]

    def locked(_db):
        raise sqlite3.OperationalError("database is locked")

    connect = upscale.ml.connect
    monkeypatch.setattr(upscale.ml, "connect", locked)
    upscale.request_render(second)
    assert read() == [str(first)]
    monkeypatch.setattr(upscale.ml, "connect", connect)
    assert read() == [str(second), str(first)]


@pytest.mark.parametrize("stray_only", [True, False])
def test_a_render_yields_to_a_waiting_request_but_not_to_a_stray_one(
    tmp_path, monkeypatch, stray_only
):
    root, conn = _catalog(tmp_path)
    current, other = upscale.plan_jobs(root, conn)[:2]
    priority = tmp_path / "priority.json"
    monkeypatch.setattr(upscale, "PRIORITY_FILE", priority)
    monkeypatch.setattr(upscale, "PAUSE_FILE", tmp_path / "pause")
    monkeypatch.setattr(upscale, "playback_active", lambda: False)
    monkeypatch.setattr(upscale, "write_status", lambda *_a, **_k: None)
    stray = str(tmp_path / "stray.mkv")
    priority.write_text(json.dumps([stray] if stray_only else [stray, str(other.source)]))
    asked = []

    class Renderer:
        def __init__(self):
            self.throttle = type("Throttle", (), {"duty": 1.0})()
            self.stop_event = None

        def stop(self):
            pass

        def render(self, job, _progress):
            asked.append(self.yield_requested(job))

    monkeypatch.setattr(upscale, "Renderer", Renderer)
    monkeypatch.setattr(upscale, "progress_reporter", lambda *_a: None)
    monkeypatch.setattr(upscale.signal, "signal", lambda *_a: None)
    monkeypatch.setattr(upscale, "has_scratch_room", lambda *_a, **_k: True)
    assert upscale.render_one(root, tmp_path / "lib.sqlite", 0, current.source) == 0
    assert asked == [not stray_only]


def test_batch_requests_preempt_old_requests_and_keep_input_order(tmp_path):
    priority = tmp_path / "priority.json"
    failed = tmp_path / "failed.json"
    older = tmp_path / "older.mkv"
    first_episode = tmp_path / "S01E01.mkv"
    second_episode = tmp_path / "S01E02.mkv"
    priority.write_text(json.dumps([str(older)]))

    positions = upscale.request_renders([first_episode, second_episode], priority, failed)

    assert positions == [0, 1]
    assert upscale.load_priority(priority) == [
        str(first_episode),
        str(second_episode),
        str(older),
    ]


def test_requested_render_uses_interactive_preemptible_ecu_lease(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(ecu, "_command", lambda: (["ecu"], {"TEST": "1"}))
    monkeypatch.setattr(
        ecu,
        "subprocess",
        type(
            "FakeSubprocess",
            (),
            {
                "run": staticmethod(
                    lambda command, **kwargs: (
                        calls.append((command, kwargs)) or subprocess.CompletedProcess(command, 0)
                    )
                )
            },
        ),
    )
    monkeypatch.setattr(ecu, "escalation_args", lambda *_args: ["--escalate-after", "2h"])
    source = tmp_path / "episode.mkv"

    result = ecu.run_render("interactive", tmp_path, tmp_path / "catalog.db", 100, source)

    assert result == 0
    assert calls[0][0][calls[0][0].index("--escalate-after") + 1] == "2h"
    command, options = calls[0]
    assert command[:4] == ["ecu", "run", "--gpu", "quiet"]
    assert command[command.index("--priority") + 1] == "interactive"
    assert command[command.index("--preemptible")] == "--preemptible"
    assert command[command.index("--cancel-before-start-file") + 1] == str(
        Path.home() / ".cache" / "clockwork" / "upscale-pause"
    )
    assert command[command.index("--max-wait") + 1] == "24h"
    assert command[command.index("--skip-consumer") + 1] == "clockwork-upscale"
    assert command[command.index("--wait") : command.index("--wait") + 2] == ["--wait", "--"]
    assert command[-2] == "render-one"
    assert command[-1] == str(source)
    assert options["env"] == {"TEST": "1"}


def test_render_state_reports_each_stage(tmp_path):
    root = tmp_path / "watch"
    source = _touch(root / "shows" / "Futurama (1999)" / "Futurama_S01E01_SD.mkv")

    def state(**kwargs):
        snapshot = {"status": {}, "priority": [], "failed": {}, **kwargs}
        return upscale.render_state(root, source, 480, **snapshot)

    assert upscale.render_state(root, source, 2160, {}, [], {}) is None
    assert state() == {"target": 1080, "label": "AI 1080p", "state": "none"}
    assert state(priority=["other", str(source)])["position"] == 1
    assert state(failed={str(source): "boom"})["reason"] == "boom"
    rendering = state(
        status={
            "state": "rendering",
            "source": str(source),
            "frames": 250,
            "total_frames": 1000,
            "eta_seconds": 4000,
        }
    )
    assert (rendering["state"], rendering["percent"]) == ("rendering", 25.0)
    _touch(upscale.output_path(root, source, 1080))
    assert state(priority=[str(source)])["state"] == "ready"


def test_idle_worker_wakes_when_a_render_is_requested(tmp_path, monkeypatch):
    priority = tmp_path / "priority.json"
    clock = [0.0]
    monkeypatch.setattr(upscale.time, "time", lambda: clock[0])

    def sleep(seconds):
        clock[0] += seconds
        if clock[0] >= 20:
            priority.write_text("[]")

    monkeypatch.setattr(upscale.time, "sleep", sleep)
    upscale.wait_for_request(3600, lambda: False, priority)
    assert clock[0] < 60


def test_waiting_worker_wakes_for_ecu_pause(tmp_path, monkeypatch):
    priority = tmp_path / "priority.json"
    pause = tmp_path / "pause"
    clock = [0.0]
    monkeypatch.setattr(upscale.time, "time", lambda: clock[0])

    def sleep(seconds):
        clock[0] += seconds
        if clock[0] >= 4:
            pause.write_text("12345\n")

    monkeypatch.setattr(upscale.time, "sleep", sleep)
    upscale.wait_for_request(3600, lambda: False, priority, pause_file=pause)
    assert 4 <= clock[0] < 10


def test_cooling_ends_at_once_when_the_service_stops():
    fake = FakeClock()
    stop = []
    throttle = upscale.Throttle(
        1.0, 72, 78, gpu=lambda: 80.0, cpu=lambda: 60.0, sleep=lambda s: stop.append(s),
        clock=fake.clock, stopped=lambda: bool(stop),
    )  # fmt: skip
    throttle.guard()
    assert stop == [30]  # one pause, then it notices the stop instead of waiting to cool


def _fake_ecu_subprocess(monkeypatch, run):
    monkeypatch.setattr(ecu, "_command", lambda: (["ecu"], {}))
    monkeypatch.setattr(
        ecu,
        "subprocess",
        type("FakeSubprocess", (), {**vars(subprocess), "run": staticmethod(run)}),
    )


def test_escalation_is_passed_only_to_an_ecu_that_has_it(monkeypatch):
    usage = ["--escalate-after DURATION"]

    def run(command, **kwargs):
        assert command == ["ecu", "run", "--help"]
        return subprocess.CompletedProcess(command, 0, usage[0], "")

    _fake_ecu_subprocess(monkeypatch, run)
    assert ecu.escalation_args(["ecu"], {}, 5400.4) == [
        "--escalate-after", "2h", "--escalate-to", "normal", "--waited", "5400s",
    ]  # fmt: skip
    usage[0] = "--wait"
    assert ecu.escalation_args(["ecu"], {}, 5400) == []
    monkeypatch.setattr(ecu, "ESCALATE_AFTER", "0")
    assert ecu.escalation_args(["ecu"], {}, 5400) == []


def test_retry_after_asks_central_ecu(monkeypatch):
    calls = []
    answer = {"retry_after_s": 95.0, "rate_per_hour": 30.0, "activity": "clockwork-stream"}

    def run(command, **kwargs):
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, json.dumps(answer), "")

    _fake_ecu_subprocess(monkeypatch, run)
    assert ecu.retry_after() == answer
    assert calls == [["ecu", "retry-after", "--json"]]


def test_retry_after_waits_rather_than_spins_when_ecu_cannot_answer(monkeypatch):
    _fake_ecu_subprocess(
        monkeypatch, lambda command, **kwargs: subprocess.CompletedProcess(command, 2, "", "boom")
    )
    assert ecu.retry_after() == {"retry_after_s": ecu.FALLBACK_RETRY_S}


def test_retry_after_without_ecu_goes_on_at_once(monkeypatch):
    monkeypatch.setattr(ecu, "_command", lambda: None)
    assert ecu.retry_after() == {"retry_after_s": 0.0}


def test_requeued_render_sleeps_on_the_ecu_answer(tmp_path, monkeypatch):
    statuses, waits = [], []
    monkeypatch.setattr(
        upscale.ecu, "retry_after", lambda: {"retry_after_s": 120.0, "activity": "clockwork-stream"}
    )
    monkeypatch.setattr(upscale, "write_status", statuses.append)
    monkeypatch.setattr(upscale, "wait_for_request", lambda s, stop: waits.append(s))
    job = upscale.Job(tmp_path / "a.mkv", tmp_path / "out.mkv", 360, 1080, "m", 60.0, "A Show")

    upscale.pause_after_requeue({"queued": 3}, job, lambda: False)

    assert waits == [120.0]
    assert statuses[0]["state"] == "throttled"
    assert statuses[0]["next"] == "A Show"
    assert statuses[0]["activity"] == "clockwork-stream"
    assert statuses[0]["queued"] == 3


def test_requeued_render_goes_on_when_ecu_admits_now(tmp_path, monkeypatch):
    statuses, waits = [], []
    monkeypatch.setattr(upscale.ecu, "retry_after", lambda: {"retry_after_s": 0.0})
    monkeypatch.setattr(upscale, "write_status", statuses.append)
    monkeypatch.setattr(upscale, "wait_for_request", lambda s, stop: waits.append(s))
    job = upscale.Job(tmp_path / "a.mkv", tmp_path / "out.mkv", 360, 1080, "m", 60.0, "A Show")

    upscale.pause_after_requeue({}, job, lambda: False)

    assert (statuses, waits) == ([], [])


def test_cooperative_pause_acknowledges_and_waits_for_resume(tmp_path, monkeypatch):
    pause_file = tmp_path / "pause"
    paused_file = tmp_path / "paused"
    pause_file.touch()
    statuses = []
    monkeypatch.setattr(upscale, "write_status", statuses.append)

    def resume(_seconds):
        assert paused_file.exists()
        pause_file.unlink()

    assert upscale.wait_while_paused(
        lambda: False,
        {"queued": 2},
        pause_file=pause_file,
        paused_file=paused_file,
        sleep=resume,
    )
    assert statuses == [{"queued": 2, "state": "paused"}]
    assert not paused_file.exists()


def test_cooperative_pause_clears_request_from_dead_lease(tmp_path, monkeypatch):
    pause_file = tmp_path / "pause"
    paused_file = tmp_path / "paused"
    pause_file.write_text("99999999\n")
    paused_file.touch()

    def dead_process(_pid, _signal):
        raise ProcessLookupError

    monkeypatch.setattr(upscale.os, "kill", dead_process)
    assert not upscale.wait_while_paused(
        lambda: False,
        {},
        pause_file=pause_file,
        paused_file=paused_file,
    )
    assert not pause_file.exists()
    assert not paused_file.exists()


def test_ecu_source_is_found_among_sibling_checkouts(tmp_path):
    (tmp_path / "clockwork").mkdir()
    package = tmp_path / "gpu-arbiter" / "src" / "central_ecu"
    package.mkdir(parents=True)
    (package / "__main__.py").write_text("")
    assert ecu._sibling_source(tmp_path) == tmp_path / "gpu-arbiter" / "src"
    assert ecu._sibling_source(tmp_path / "clockwork") is None


_GPU_ERROR = (
    "Unexpected error from cudaGetDeviceCount(). Did you run some cuda functions before calling "
    "NumCudaDevices() that might have already set an error? Error 804: forward compatibility "
    "was attempted on non supported HW"
)


def test_gpu_unavailable_is_told_apart_from_a_bad_video():
    assert upscale.is_gpu_unavailable(_GPU_ERROR)
    assert upscale.is_gpu_unavailable("Failed to initialize NVML: Driver/library version mismatch")
    assert not upscale.is_gpu_unavailable("[Errno 32] Broken pipe")
    assert not upscale.is_gpu_unavailable("CUDA out of memory. Tried to allocate 188.00 MiB")


def test_forgive_gpu_failures_keeps_real_failures(tmp_path):
    path = tmp_path / "failed.json"
    path.write_text(json.dumps({"/a.mp4": _GPU_ERROR, "/b.mp4": "[Errno 32] Broken pipe"}))

    assert upscale.forgive_gpu_failures(path) == 1
    assert json.loads(path.read_text()) == {"/b.mp4": "[Errno 32] Broken pipe"}
    assert upscale.forgive_gpu_failures(path) == 0


def test_render_one_does_not_blame_the_video_for_an_unusable_gpu(tmp_path, monkeypatch):
    root, conn = _catalog(tmp_path)
    job = upscale.plan_jobs(root, conn)[0]
    conn.close()
    failed = tmp_path / "failed.json"
    monkeypatch.setattr(upscale, "FAILED_FILE", failed)
    monkeypatch.setattr(upscale, "has_room", lambda *_args: True)
    monkeypatch.setattr(upscale, "has_scratch_room", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(upscale, "write_status", lambda *_args, **_kw: None)
    monkeypatch.setattr(upscale, "progress_reporter", lambda *_args, **_kw: None)

    class NoGpu:
        class throttle:  # noqa: N801 - mirrors Renderer.throttle
            duty = 1.0
            on_cooling = None

        yield_requested = None

        def stop(self):
            pass

        def render(self, *_args):
            raise RuntimeError(_GPU_ERROR)

    monkeypatch.setattr(upscale, "Renderer", NoGpu)

    status = upscale.render_one(root, tmp_path / "lib.sqlite", 0, job.source)

    assert status == upscale.GPU_UNAVAILABLE
    assert upscale.load_failed(failed) == {}


def test_gpu_backoff_doubles_from_a_minute_and_caps_at_an_hour():
    waits = []
    wait = 0.0
    for _ in range(9):
        wait = upscale.gpu_backoff(wait)
        waits.append(wait)

    assert waits[:4] == [60.0, 120.0, 240.0, 480.0]
    assert waits[-1] == 3600.0 and max(waits) == 3600.0
    assert upscale.gpu_backoff(3600.0) == 3600.0


def test_run_backs_off_while_the_gpu_is_down_and_resets_after_a_render(tmp_path, monkeypatch):
    root, conn = _catalog(tmp_path)
    conn.close()
    results = iter([upscale.GPU_UNAVAILABLE, upscale.GPU_UNAVAILABLE, 0, upscale.GPU_UNAVAILABLE])
    waits: list[float] = []
    statuses: list[dict] = []

    def fake_wait(seconds, should_stop, *_args, **_kw):
        waits.append(seconds)
        if len(waits) == 3:
            should_stop.__self__.set()  # the loop's own stop event

    monkeypatch.setattr(upscale, "FAILED_FILE", tmp_path / "failed.json")
    monkeypatch.setattr(upscale, "load_priority", lambda *_a, **_k: [])
    monkeypatch.setattr(upscale, "has_room", lambda *_args: True)
    monkeypatch.setattr(upscale, "has_scratch_room", lambda *_a, **_k: True)
    monkeypatch.setattr(upscale, "cleanup_scratch", lambda *_a, **_k: 0)
    monkeypatch.setattr(upscale, "drop_request", lambda *_args: None)
    monkeypatch.setattr(upscale, "wait_while_paused", lambda *_a, **_k: False)
    monkeypatch.setattr(upscale, "wait_while_playing", lambda *_a, **_k: False)
    monkeypatch.setattr(upscale, "wait_for_request", fake_wait)
    monkeypatch.setattr(upscale, "write_status", lambda status, *_a, **_k: statuses.append(status))
    monkeypatch.setattr(upscale.ecu, "run_render", lambda *_args: next(results))
    old_term, old_int = signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGINT)
    try:
        assert upscale.run(root, tmp_path / "lib.sqlite", 0) == 0
    finally:
        signal.signal(signal.SIGTERM, old_term)
        signal.signal(signal.SIGINT, old_int)

    # Two consecutive GPU failures double the wait; a render in between resets it to a minute.
    assert waits == [60.0, 120.0, 60.0]
    gpu_states = [s for s in statuses if s.get("state") == "gpu-unavailable"]
    assert len(gpu_states) == 3 and all("retry_at" in s for s in gpu_states)
    assert upscale.load_failed(tmp_path / "failed.json") == {}


def test_playback_heartbeat_expires_and_background_waits(tmp_path, monkeypatch):
    heartbeat = tmp_path / "playback"
    upscale.note_playback(heartbeat, now=100.0)
    assert upscale.playback_active(heartbeat, now=120.0, timeout=45)
    assert not upscale.playback_active(heartbeat, now=146.0, timeout=45)
    assert not heartbeat.exists()

    states = []
    active = iter([True, True, False])
    monkeypatch.setattr(upscale, "write_status", lambda state: states.append(state))
    assert upscale.wait_while_playing(
        lambda: False,
        {"queued": 2},
        active=lambda: next(active),
        sleep=lambda _seconds: None,
        pause_file=tmp_path / "pause",
        paused_file=tmp_path / "paused",
    )
    assert states == [{"queued": 2, "state": "playback"}]

    assert not upscale.wait_while_playing(
        lambda: False,
        {"queued": 2},
        active=lambda: False,
        pause_file=tmp_path / "pause",
        paused_file=tmp_path / "paused",
    )


def test_run_loop_rechecks_after_playback_and_stops_before_planning(tmp_path, monkeypatch):
    monkeypatch.setattr(upscale, "cleanup_scratch", lambda *_a, **_k: 0)
    monkeypatch.setattr(upscale, "forgive_gpu_failures", lambda: 0)
    monkeypatch.setattr(upscale, "wait_while_paused", lambda *_a, **_k: False)

    calls = []

    def playback(should_stop, _status, **_kwargs):
        calls.append("playback")
        signal.raise_signal(signal.SIGTERM)
        return True

    monkeypatch.setattr(upscale, "wait_while_playing", playback)
    monkeypatch.setattr(
        upscale.ml,
        "connect",
        lambda _db: pytest.fail("the stopped loop must not open the catalog"),
    )
    old_term, old_int = signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGINT)
    try:
        assert upscale.run(tmp_path, tmp_path / "lib.sqlite", 0) == 0
    finally:
        signal.signal(signal.SIGTERM, old_term)
        signal.signal(signal.SIGINT, old_int)
    assert calls == ["playback"]


def test_run_reports_the_scratch_floor_before_starting_a_render(tmp_path, monkeypatch):
    root, conn = _catalog(tmp_path)
    conn.close()
    statuses = []
    monkeypatch.setattr(upscale, "cleanup_scratch", lambda *_a, **_k: 0)
    monkeypatch.setattr(upscale, "forgive_gpu_failures", lambda: 0)
    monkeypatch.setattr(upscale, "wait_while_paused", lambda *_a, **_k: False)
    monkeypatch.setattr(upscale, "wait_while_playing", lambda *_a, **_k: False)
    monkeypatch.setattr(upscale, "retry_failures", lambda: None)
    monkeypatch.setattr(upscale, "has_room", lambda *_a, **_k: True)
    monkeypatch.setattr(upscale, "needs_scratch", lambda _job: True)
    monkeypatch.setattr(upscale, "has_scratch_room", lambda *_a, **_k: False)
    monkeypatch.setattr(upscale, "write_status", lambda status: statuses.append(status))

    old_term, old_int = signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGINT)
    try:
        assert upscale.run(root, tmp_path / "lib.sqlite", 0, once=True) == 0
    finally:
        signal.signal(signal.SIGTERM, old_term)
        signal.signal(signal.SIGINT, old_int)

    assert statuses[-1]["state"] == "scratch-floor"
    assert statuses[-1]["next"]


def test_a_lease_pause_is_acknowledged_during_playback(tmp_path, monkeypatch):
    pause, paused = tmp_path / "pause", tmp_path / "paused"
    pause.write_text(f"{os.getpid()}\n", encoding="ascii")
    states, acknowledged = [], []
    monkeypatch.setattr(upscale, "write_status", lambda state: states.append(state["state"]))

    def sleep(_seconds):
        if pause.exists():  # the requester sees the acknowledgement, then releases the pause
            acknowledged.append(paused.exists())
            pause.unlink()

    active = iter([True, True, True, False])
    assert upscale.wait_while_playing(
        lambda: False,
        {"queued": 2},
        active=lambda: next(active),
        sleep=sleep,
        pause_file=pause,
        paused_file=paused,
    )
    assert acknowledged == [True] and not paused.exists()
    assert states == ["playback", "paused", "playback"]


@pytest.mark.parametrize(("progress", "second_wait"), [(False, 7200.0), (True, 0.0)])
def test_a_render_keeps_its_age_for_escalation_until_it_saves_something(
    tmp_path, monkeypatch, progress, second_wait
):
    root, _conn = _catalog(tmp_path)
    clock, waited, kept = [1000.0], [], [0]
    monkeypatch.setattr(upscale.time, "time", lambda: clock[0])
    for name, value in (
        ("has_room", True), ("has_scratch_room", True), ("wait_while_playing", False),
        ("wait_while_paused", False), ("cleanup_scratch", 0),
    ):  # fmt: skip
        monkeypatch.setattr(upscale, name, lambda *_a, _v=value, **_k: _v)
    monkeypatch.setattr(upscale, "write_status", lambda *_a, **_k: None)
    monkeypatch.setattr(upscale, "saved_chunks", lambda _output: kept[0])

    def run_render(*args):
        waited.append(args[-1])
        if len(waited) == 2:
            signal.raise_signal(signal.SIGTERM)
        return ecu.REQUEUED

    # With progress, the chunk is saved during the first attempt.
    def first_then(*args):
        result = run_render(*args)
        if progress and len(waited) == 1:
            kept[0] += 1
        return result

    monkeypatch.setattr(upscale.ecu, "run_render", first_then)
    monkeypatch.setattr(
        upscale, "pause_after_requeue", lambda *a: clock.__setitem__(0, clock[0] + 7200)
    )
    old_term, old_int = signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGINT)
    try:
        assert upscale.run(root, tmp_path / "lib.sqlite", 0) == 0
    finally:
        signal.signal(signal.SIGTERM, old_term)
        signal.signal(signal.SIGINT, old_int)

    assert waited == [0.0, second_wait]


@pytest.mark.parametrize(
    ("duration", "speed", "head"),
    [
        (6000, 0.115, 5400),  # 1 - 0.115/1.15
        (6000, 0.575, 3000),
        (6000, 2.0, 120),  # faster than playback: only the starting buffer
        (100, 0.5, 0),  # too short to be worth splitting
        (6000, 0.0, 0),  # never catches up: render it all
    ],
)
def test_the_read_ahead_cache_covers_what_the_renderer_cannot_make_in_time(duration, speed, head):
    assert upscale.head_seconds(duration, speed) == head


def test_4k_is_left_for_requests_and_its_titles_still_cache_60_fps(tmp_path, monkeypatch):
    monkeypatch.setattr(upscale, "BACKGROUND_4K", False)
    root, conn = _catalog(tmp_path)
    jobs = upscale.plan_jobs(root, conn, read_ahead=True, interpolating=True)
    assert all(j.target_height <= 1200 for j in jobs)
    # With no 4K cache to wait for, those titles interpolate from the original.
    network = [j for j in jobs if j.title == "Network"]
    assert [(j.fps, j.target_height, j.input) for j in network] == [(60, 720, network[0].source)]

    key = str(network[0].source)
    requested = upscale.plan_jobs(root, conn, priority=[key], read_ahead=True)[0]
    assert (requested.key, requested.target_height, requested.head_s) == (key, 2160, 0)


def test_4k_caches_come_after_every_cheaper_one(tmp_path, monkeypatch):
    monkeypatch.setattr(upscale, "BACKGROUND_4K", True)
    root, conn = _catalog(tmp_path)
    titles = [j.title for j in upscale.plan_jobs(root, conn, read_ahead=True)]
    assert titles == ["Old", "Futurama", "Network", "Hot Rod"]


def test_background_renders_stop_at_the_cache_and_requests_render_everything(tmp_path):
    root, conn = _catalog(tmp_path)
    jobs = upscale.plan_jobs(root, conn)
    old = jobs[0]
    assert old.title == "Old" and 0 < old.head_s < old.duration
    assert old.estimated_bytes < replace(old, head_s=0).estimated_bytes
    assert not upscale.needs_scratch(old)  # caches live in the library, not on scratch

    requested = upscale.plan_jobs(root, conn, priority=[old.key])[0]
    assert requested.key == old.key and requested.head_s == 0

    directory = upscale.prepare_chunk_dir(old.output, tmp_path / "work", library=True)
    assert not directory.is_symlink()
    upscale.save_manifest(directory, {"chunks": [{"end_s": old.head_s / 2}]})
    assert upscale.plan_jobs(root, conn)[0].key == old.key  # a half-made cache resumes
    upscale.save_manifest(directory, {"chunks": [{"end_s": old.head_s}]})
    assert old.key not in [j.key for j in upscale.plan_jobs(root, conn)]
    assert upscale.plan_jobs(root, conn, priority=[old.key])[0].key == old.key


def test_the_cache_shrinks_as_measured_renders_prove_faster(tmp_path):
    root, conn = _catalog(tmp_path)
    before = {j.title: j.head_s for j in upscale.plan_jobs(root, conn)}
    timed = root / upscale.UPSCALED_DIR / "x.mkv.chunks"
    chunk = {"start_s": 0.0, "end_s": 600.0, "work_s": 600.0}
    upscale.save_manifest(timed, {"class": "ai-sd", "chunks": [chunk]})

    assert upscale.measured_speeds(root) == {"ai-sd": 1.0}
    assert upscale.plan_jobs(root, conn)[0].head_s < before["Old"]


def test_a_requested_render_of_the_video_being_watched_runs_beside_it(tmp_path, monkeypatch):
    beat = tmp_path / "playback"
    upscale.note_playback(beat, video=Path("/v/a.mkv"))

    assert upscale.companion("/v/a.mkv", ["/v/a.mkv"], beat)
    assert upscale.companion("/v/a.mkv#60fps", ["/v/a.mkv#60fps"], beat)
    assert not upscale.companion("/v/a.mkv", [], beat)  # not asked for
    assert not upscale.companion("/v/b.mkv", ["/v/b.mkv"], beat)  # not what is playing
    upscale.note_playback(beat)  # a bare heartbeat keeps what is playing
    assert upscale.companion("/v/a.mkv", ["/v/a.mkv"], beat)

    monkeypatch.setattr(ecu, "run_usage", lambda *_args: "--coexist ACTIVITY")
    assert ecu.coexist_args(["ecu"], {}) == ["--coexist", "clockwork-stream"]
    monkeypatch.setattr(ecu, "run_usage", lambda *_args: "--wait")
    assert ecu.coexist_args(["ecu"], {}) == []


def test_the_original_fills_in_at_the_render_size():
    command = streaming.transcode_command(Path("/v/a.mkv"), Path("/tmp/x"), 3, "libx264", fill=2160)
    assert "scale=-2:2160:flags=lanczos" in command[command.index("-vf") + 1]


@pytest.fixture
def disks(tmp_path, monkeypatch):
    """The catalog with an overflow folder, and a settable free space for each disk."""
    root, conn = _catalog(tmp_path)
    overflow = tmp_path / "overflow"
    overflow.mkdir()
    monkeypatch.setattr(upscale, "OVERFLOW_DIR", overflow)
    space = {root: 10_000.0, overflow: 10_000.0}

    def free(path):
        return int(space[path] * 1024**3)

    job = next(j for j in upscale.plan_jobs(root, conn, read_ahead=True) if j.title == "Old")
    return root, overflow, space, free, job


def test_renders_overflow_only_once_the_library_disk_is_at_its_floor(disks):
    root, overflow, space, free, job = disks
    assert upscale.place(root, job, 1000, free).store is None
    space[root] = 1000.0
    assert upscale.place(root, job, 1000, free).store == overflow
    space[overflow] = 500.0  # its own floor
    assert upscale.place(root, job, 1000, free) is None


def test_chunks_follow_a_full_library_to_the_overflow_disk_and_stay(disks, tmp_path):
    root, overflow, space, free, job = disks
    begun = upscale.prepare_chunk_dir(job.output, tmp_path / "work", library=True)
    upscale.save_manifest(begun, {"chunks": [{"end_s": 12.0}]})
    space[root] = 1000.0
    placed = upscale.place(root, job, 1000, free)
    assert placed.store == overflow

    moved = upscale.prepare_chunk_dir(job.output, tmp_path / "work", library=True, store=overflow)

    assert moved.is_symlink() and moved.resolve().parent == overflow
    assert upscale.covered_seconds(job.output) == 12.0
    assert [p.name for p in moved.parent.iterdir() if p.name.endswith(".moved")] == []
    assert upscale.in_overflow(job.output) and not upscale.needs_scratch(job)
    space[root] = 10_000.0
    assert upscale.place(root, job, 1000, free).store == overflow
    # A later run keeps those chunks where they are, whatever disk it was told.
    again = upscale.prepare_chunk_dir(job.output, tmp_path / "work", library=True)
    assert again.resolve() == moved.resolve()
    upscale.remove_chunk_dir(again, tmp_path / "work")
    assert list(overflow.iterdir()) == [] and not moved.exists()


def test_an_unmounted_overflow_disk_keeps_its_links(disks, tmp_path):
    root, overflow, _space, free, job = disks
    upscale.prepare_chunk_dir(job.output, tmp_path / "work", library=True, store=overflow)
    for child in overflow.iterdir():
        child.rmdir()
    overflow.rmdir()

    assert upscale.place(root, job, 1000, free) is None  # skipped, not restarted
    assert upscale.chunk_dir(job.output).is_symlink()


def test_a_finished_render_on_the_overflow_disk_appears_in_the_library(disks):
    root, overflow, space, free, job = disks
    space[root] = 1000.0
    whole = upscale.place(root, replace(job, head_s=0), 1000, free)
    stored = upscale.finished_path(whole)
    assert stored.parent == overflow and stored.suffix == ".mkv"
    stored.write_bytes(b"video")

    upscale.link_output(stored, whole.output, whole.source)

    assert whole.output.is_file() and whole.output.read_bytes() == b"video"
    spec, _queued = upscale.job_from_spec(upscale.job_to_spec(whole, 1))
    assert spec.store == overflow


DAY = 86400.0


def _stored_render(root, overflow, job, tmp_path):
    """A finished render and a cache of ``job``, both on the overflow disk."""
    whole = replace(job, head_s=0, store=overflow)
    stored = upscale.finished_path(whole)
    stored.write_bytes(b"video")
    upscale.link_output(stored, job.output, job.source)
    cache_output = upscale.variant_path(root, job.source, "60fps")
    cache = upscale.prepare_chunk_dir(cache_output, tmp_path / "work", library=True, store=overflow)
    upscale.save_manifest(cache, {"source": str(job.source), "output": str(cache_output)})
    return stored, cache


def test_the_overflow_sweep_removes_renders_of_deleted_titles_after_a_grace(disks, tmp_path):
    root, overflow, _space, _free, job = disks
    conn = ml.connect(tmp_path / "lib.sqlite")
    stored, cache = _stored_render(root, overflow, job, tmp_path)
    target = cache.resolve()
    unknown = overflow / "someone-elses.mkv"
    unknown.write_bytes(b"x")
    assert upscale.sweep_overflow(conn, now=0) == 0
    assert upscale.sweep_overflow(conn, now=30 * DAY) == 0  # live ones stay

    job.source.unlink()
    conn.execute("DELETE FROM files WHERE path = ?", (str(job.source),))
    assert upscale.sweep_overflow(conn, now=40 * DAY) == 0  # only marked
    assert upscale.sweep_overflow(conn, now=46 * DAY) == 0
    assert stored.exists() and target.exists()

    assert upscale.sweep_overflow(conn, now=48 * DAY) == 2
    assert not stored.exists() and not stored.with_suffix(".json").exists() and not target.exists()
    assert not job.output.is_symlink() and not cache.is_symlink()
    assert unknown.exists()  # nothing says what it is


def test_a_title_that_comes_back_is_unmarked(disks, tmp_path):
    root, overflow, _space, _free, job = disks
    conn = ml.connect(tmp_path / "lib.sqlite")
    stored, cache = _stored_render(root, overflow, job, tmp_path)
    away = job.source.with_name("away")
    job.source.rename(away)
    conn.execute("UPDATE files SET path = ? WHERE path = ?", (str(away), str(job.source)))
    upscale.sweep_overflow(conn, now=0)
    away.rename(job.source)

    assert upscale.sweep_overflow(conn, now=30 * DAY) == 0
    assert "orphaned_at" not in stored.with_suffix(".json").read_text()
    assert stored.exists() and cache.is_dir()


def test_the_overflow_sweep_does_nothing_without_its_disk_or_catalog(disks, tmp_path):
    root, overflow, _space, _free, job = disks
    conn = ml.connect(tmp_path / "lib.sqlite")
    stored, _cache = _stored_render(root, overflow, job, tmp_path)
    job.source.unlink()
    conn.execute("DELETE FROM files")
    for now in (0, 30 * DAY):
        assert upscale.sweep_overflow(conn, now=now) == 0  # an empty catalog proves nothing
    assert stored.exists() and job.output.is_symlink()
    overflow.rename(tmp_path / "unmounted")
    assert upscale.sweep_overflow(conn, now=60 * DAY) == 0
    assert job.output.is_symlink()


@pytest.fixture
def delays(monkeypatch):
    monkeypatch.setattr(upscale, "RETRY_DELAYS_MIN", (15.0, 60.0))


def _fail(key, **outcome):
    upscale.record_failure(Path(key), "CUDA out of memory")
    upscale.note_outcome(key, **{"requested": False, "progressed": False, **outcome})


def test_a_failed_render_is_retried_with_longer_waits_then_left_alone(delays):
    upscale.record_failure(Path("/v/a.mp4"), "broken pipe")  # failed before retries existed
    assert upscale.retry_failures(now=0) == 900
    assert "/v/a.mp4" in upscale.load_failed()
    assert upscale.failure_notes()["/v/a.mp4"].startswith("Retries automatically ")
    assert upscale.retry_failures(now=900) is None
    assert upscale.load_failed() == {} and upscale.load_priority() == []

    _fail("/v/a.mp4")
    assert upscale.retry_failures(now=1000) == 1000 + 3600
    upscale.retry_failures(now=1000 + 3600)
    _fail("/v/a.mp4")
    assert upscale.retry_failures(now=10**9) is None
    assert "/v/a.mp4" in upscale.load_failed()
    assert upscale.failure_notes()["/v/a.mp4"].startswith("Gave up after 2 retries.")


def test_progress_restarts_the_count_and_success_forgets_the_video(delays):
    _fail("/v/a.mp4")
    upscale.retry_failures(now=0)
    upscale.retry_failures(now=900)
    _fail("/v/a.mp4", progressed=True)
    assert upscale.retry_failures(now=1000) == 1900
    upscale.retry_failures(now=1900)
    upscale.note_outcome("/v/a.mp4", requested=False, progressed=True)
    assert upscale.load_retries() == {}


def test_a_requested_render_is_requested_again_behind_newer_requests(delays):
    _fail("/v/a.mp4", requested=True)
    upscale.retry_failures(now=0)
    upscale.request_render(Path("/v/b.mp4"))
    upscale.retry_failures(now=900)
    assert upscale.load_priority() == ["/v/b.mp4", "/v/a.mp4"]


def test_asking_for_a_waiting_video_starts_it_afresh(delays):
    _fail("/v/a.mp4")
    upscale.retry_failures(now=0)
    upscale.request_render(Path("/v/a.mp4"))
    upscale.retry_failures(now=1)
    assert upscale.load_retries() == {}


def test_retries_can_be_turned_off(monkeypatch):
    monkeypatch.setattr(upscale, "RETRY_DELAYS_MIN", ())
    _fail("/v/a.mp4")
    assert upscale.retry_failures(now=10**9) is None
    assert upscale.failure_notes() == {"/v/a.mp4": "CUDA out of memory"}


def test_the_run_loop_retries_a_render_that_failed(tmp_path, monkeypatch):
    root, _conn = _catalog(tmp_path)
    monkeypatch.setattr(upscale, "RETRY_DELAYS_MIN", (0.0,))
    for name, value in (
        ("has_room", True), ("has_scratch_room", True), ("wait_while_playing", False),
        ("wait_while_paused", False), ("cleanup_scratch", 0),
    ):  # fmt: skip
        monkeypatch.setattr(upscale, name, lambda *_a, _v=value, **_k: _v)
    monkeypatch.setattr(upscale, "write_status", lambda *_a, **_k: None)
    keys = []

    def run_render(_priority, _root, _db, _floor, key, *_args):
        keys.append(key)
        if len(keys) == 1:
            upscale.record_failure(Path(key), "broken pipe")
        else:
            signal.raise_signal(signal.SIGTERM)
        return 0

    monkeypatch.setattr(upscale.ecu, "run_render", run_render)
    old_term, old_int = signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGINT)
    try:
        assert upscale.run(root, tmp_path / "lib.sqlite", 0) == 0
    finally:
        signal.signal(signal.SIGTERM, old_term)
        signal.signal(signal.SIGINT, old_int)

    # With no wait, the next pass releases it and it renders again at once.
    assert keys[1] == keys[0]
    assert upscale.load_retries() == {}


def _start_worker_with_retry_delays(tmp_path, value):
    """Import the upscaler afresh with the setting and start a stubbed worker."""
    code = (
        "import sys; sys.path.insert(0, sys.argv[1]); import upscale\n"
        "upscale.run = lambda *a, **k: print('started', upscale.RETRY_DELAYS_MIN) or 0\n"
        "print('imported', flush=True)\n"
        "raise SystemExit(upscale.main(['run']))\n"
    )
    return subprocess.run(
        [sys.executable, "-c", code, str(Path(upscale.__file__).parent)],
        env={**os.environ, "HOME": str(tmp_path), "CLOCKWORK_UPSCALE_RETRY_DELAYS": value},
        capture_output=True,
        text=True,
        timeout=60,
    )


@pytest.mark.parametrize(
    "value", ["not-a-number", "nan", "inf", "0", "-1", "15,-1", "1e308", "15;60"]
)
def test_bad_retry_delays_stop_the_worker_but_not_the_import(tmp_path, value):
    result = _start_worker_with_retry_delays(tmp_path, value)
    assert "imported" in result.stdout, result.stderr
    assert "started" not in result.stdout
    assert result.returncode != 0
    assert "CLOCKWORK_UPSCALE_RETRY_DELAYS" in result.stderr
    assert "Traceback" not in result.stderr


@pytest.mark.parametrize(
    ("value", "delays"),
    [("", "()"), ("15, 60,", "(15.0, 60.0)"), ("0.5", "(0.5,)")],
)
def test_usable_retry_delays_start_the_worker(tmp_path, value, delays):
    result = _start_worker_with_retry_delays(tmp_path, value)
    assert result.returncode == 0, result.stderr
    assert f"started {delays}" in result.stdout


def test_a_stall_needs_both_repeated_attempts_and_time_without_a_new_chunk(tmp_path, capsys):
    path = tmp_path / "stall.json"
    for attempt in range(upscale.STALL_ATTEMPTS):
        upscale.note_attempt(False, "Seven", now=1000.0 + attempt, path=path)
    # Many quick attempts alone are a busy evening, not a stall.
    assert upscale.stall_note(now=1100.0, path=path) is None
    later = 1000.0 + upscale.STALL_SECONDS
    assert upscale.stall_note(now=later, path=path) == {
        "attempts": upscale.STALL_ATTEMPTS,
        "since": 1000.0,
        "title": "Seven",
    }

    upscale.note_attempt(False, "Heat", now=later, path=path)
    upscale.note_attempt(False, "Heat", now=later + 1, path=path)
    assert capsys.readouterr().err.count("no render has saved anything") == 1

    upscale.note_attempt(True, "Heat", now=later + 2, path=path)
    assert upscale.stall_note(now=later + upscale.STALL_SECONDS, path=path) is None


def test_one_long_wait_is_not_a_stall(tmp_path):
    path = tmp_path / "stall.json"
    upscale.note_attempt(False, "Seven", now=0.0, path=path)
    assert upscale.stall_note(now=upscale.STALL_SECONDS * 2, path=path) is None


@pytest.mark.parametrize("content", ["not json", "[]", '{"attempts": "x", "since": 1}'])
def test_an_unreadable_stall_record_is_no_stall(tmp_path, content):
    path = tmp_path / "stall.json"
    path.write_text(content)
    assert upscale.stall_note(now=1e12, path=path) is None
    upscale.note_attempt(False, "Seven", now=5.0, path=path)
    assert json.loads(path.read_text())["attempts"] == 1


@pytest.mark.parametrize(("saves", "attempts"), [(False, 2), (True, 0)])
def test_the_run_loop_counts_attempts_that_save_nothing(tmp_path, monkeypatch, saves, attempts):
    root, conn = _catalog(tmp_path)
    conn.close()
    kept, made = [0], []
    for name, value in (
        ("has_room", True), ("has_scratch_room", True), ("wait_while_playing", False),
        ("wait_while_paused", False), ("cleanup_scratch", 0),
    ):  # fmt: skip
        monkeypatch.setattr(upscale, name, lambda *_a, _v=value, **_k: _v)
    monkeypatch.setattr(upscale, "write_status", lambda *_a, **_k: None)
    monkeypatch.setattr(upscale, "saved_chunks", lambda _output: kept[0])
    monkeypatch.setattr(upscale, "pause_after_requeue", lambda *_a: None)

    def run_render(*_args):
        made.append(1)
        kept[0] += saves
        if len(made) == 2:
            signal.raise_signal(signal.SIGTERM)
        return ecu.REQUEUED

    monkeypatch.setattr(upscale.ecu, "run_render", run_render)
    old_term, old_int = signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGINT)
    try:
        assert upscale.run(root, tmp_path / "lib.sqlite", 0) == 0
    finally:
        signal.signal(signal.SIGTERM, old_term)
        signal.signal(signal.SIGINT, old_int)

    record = upscale.STALL_FILE
    assert (json.loads(record.read_text())["attempts"] if record.exists() else 0) == attempts


def test_the_time_spent_cooling_is_totalled():
    clock = FakeClock()
    heat = iter([90.0, 90.0, 50.0])
    throttle = upscale.Throttle(
        max_gpu=80,
        gpu=lambda: next(heat),
        cpu=lambda: None,
        sleep=clock.sleep,
        clock=clock.clock,
    )
    assert throttle.guard() == 30.0
    assert throttle.cooled_s == 30.0


def test_progress_that_cannot_be_recorded_only_warns(tmp_path, capsys):
    blocker = tmp_path / "file"
    blocker.write_text("")

    upscale.note_attempt(False, "Seven", now=0.0, path=blocker / "stall.json")

    assert "could not record render progress" in capsys.readouterr().err


def test_an_empty_queue_clears_the_stall_record(tmp_path, monkeypatch):
    monkeypatch.setattr(upscale, "cleanup_scratch", lambda *_a, **_k: 0)
    monkeypatch.setattr(upscale, "forgive_gpu_failures", lambda: 0)
    monkeypatch.setattr(upscale, "wait_while_paused", lambda *_a, **_k: False)
    monkeypatch.setattr(upscale, "wait_while_playing", lambda *_a, **_k: False)
    monkeypatch.setattr(upscale, "retry_failures", lambda: None)
    monkeypatch.setattr(upscale, "plan_jobs", lambda *_a, **_k: [])
    statuses = []
    monkeypatch.setattr(upscale, "write_status", statuses.append)
    upscale.note_attempt(False, "Seven", now=0.0)
    assert upscale.STALL_FILE.exists()

    old_term, old_int = signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGINT)
    try:
        assert upscale.run(tmp_path, tmp_path / "lib.sqlite", 0, once=True) == 0
    finally:
        signal.signal(signal.SIGTERM, old_term)
        signal.signal(signal.SIGINT, old_int)

    assert statuses[-1]["state"] == "done"
    assert not upscale.STALL_FILE.exists()

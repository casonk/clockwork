"""A frame-rate render end to end with fake torch and ffmpeg processes (no GPU needed)."""

from __future__ import annotations

import io
import json
import subprocess
import sys
import threading
import time
import types
from dataclasses import replace
from fractions import Fraction
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "web"))

import interpolate  # noqa: E402
import upscale  # noqa: E402

WIDTH, HEIGHT = 4, 2
FRAME = WIDTH * HEIGHT * 3


class Tensor:
    """Just enough of a tensor: every conversion keeps the frame's bytes."""

    def __init__(self, data: bytes):
        self.data = data

    def __getattr__(self, name):
        if name in {"view", "cuda", "permute", "half", "div_", "mul", "round_", "to", "contiguous"}:
            return lambda *a, **k: self
        raise AttributeError(name)

    shape = (1, 3, HEIGHT, WIDTH)

    def clamp_(self, *_bounds):
        return self

    def cpu(self):
        return self

    def numpy(self):
        return types.SimpleNamespace(data=self.data, tobytes=lambda: self.data)


class Mode:
    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


TORCH = types.SimpleNamespace(
    uint8="uint8",
    inference_mode=Mode,
    frombuffer=lambda data, dtype: Tensor(bytes(data)),
)


class Upscaler:
    """Stands in for a Real-ESRGAN model: the frame comes back unchanged."""

    def __call__(self, x):
        return x


class Net:
    """Stands in for ``Interpolator``: a generated frame is all ``~`` bytes."""

    def __init__(self, cut=False):
        self.cut = cut
        self.fractions: list[float] = []

    def prepare(self, x):
        return (x,)

    def is_cut(self, _first, _second):
        return self.cut

    def between(self, _first, _second, fraction):
        self.fractions.append(round(fraction, 2))
        return Tensor(b"~" * FRAME)


class Throttle:
    def guard(self):
        return 0.0

    def rest(self, _worked):
        pass


class Encoder:
    def __init__(self, partial: Path, frames: list[bytes]):
        self.stdin = types.SimpleNamespace(
            write=lambda data: frames.append(bytes(data)[:1]), close=lambda: None
        )
        partial.write_bytes(b"chunk")

    def wait(self):
        return 0

    def poll(self):
        return 0


class Decoder:
    def __init__(self, frames: int):
        self.stdout = io.BytesIO(b"".join(bytes([65 + i]) * FRAME for i in range(frames)))

    def wait(self):
        return 0

    def poll(self):
        return 0


@pytest.fixture()
def rig(tmp_path, monkeypatch):
    """A renderer whose decoder yields frames ``A``, ``B``, ``C`` at 30 fps."""
    written: list[bytes] = []
    commands: list[list[str]] = []

    def popen(command, stdout=None, stdin=None):
        commands.append(command)
        if stdout == subprocess.PIPE:
            return Decoder(3)
        return Encoder(Path(command[-1]), written)

    def join(command, *_args, **_kwargs):
        Path(command[-1]).write_bytes(b"joined")
        return 0

    monkeypatch.setattr(upscale.subprocess, "Popen", popen)
    monkeypatch.setattr(upscale, "run_join", join)
    monkeypatch.setattr(upscale, "has_scratch_room", lambda *a, **k: True)
    monkeypatch.setattr(upscale, "probe_video", lambda _p: (WIDTH, HEIGHT, Fraction(30), 0.0))

    renderer = upscale.Renderer.__new__(upscale.Renderer)
    renderer.torch = TORCH
    renderer.work_root = tmp_path / "scratch"
    renderer.model_dir = tmp_path / "models"
    renderer.stop_event = threading.Event()
    renderer.yield_requested = lambda _job: False
    renderer.throttle = Throttle()
    renderer.interpolators = {(HEIGHT, WIDTH): Net()}

    source = tmp_path / "library" / "film.mkv"
    source.parent.mkdir()
    source.write_bytes(b"x")
    job = upscale.Job(
        source,
        tmp_path / "library" / "film.60fps.mkv",
        HEIGHT,
        HEIGHT,
        upscale.INTERPOLATION_MODEL,
        0.1,
        "Film",
        60,
    )
    return types.SimpleNamespace(renderer=renderer, job=job, written=written, commands=commands)


def test_doubling_the_rate_writes_each_source_frame_and_one_between(rig):
    seen: list[int] = []

    rig.renderer.render(rig.job, lambda frames, _fps: seen.append(frames))

    # 30 to 60 fps: A, between, B, between, C, and C held past the last source frame.
    assert rig.written == [b"A", b"~", b"B", b"~", b"C", b"C"]
    assert rig.renderer.interpolators[HEIGHT, WIDTH].fractions == [0.5, 0.5]
    assert seen[-1] == 6
    assert rig.job.output.read_bytes() == b"joined"


def test_across_a_scene_cut_the_nearer_frame_is_repeated(rig):
    rig.renderer.interpolators[HEIGHT, WIDTH] = Net(cut=True)

    rig.renderer.render(rig.job, lambda _frames, _fps: None)

    assert rig.written == [b"A", b"B", b"B", b"C", b"C", b"C"]


def test_interpolation_scales_to_the_target_while_decoding(rig, monkeypatch):
    monkeypatch.setattr(
        upscale, "probe_video", lambda _p: (WIDTH * 2, HEIGHT * 2, Fraction(30), 0.0)
    )

    rig.renderer.render(rig.job, lambda _frames, _fps: None)

    assert f"scale={WIDTH}:{HEIGHT}:flags=lanczos" in rig.commands[0]
    assert len(rig.written) == 6


def test_a_video_already_at_the_target_rate_is_refused(rig, monkeypatch):
    monkeypatch.setattr(upscale, "probe_video", lambda _p: (WIDTH, HEIGHT, Fraction(60), 0.0))

    with pytest.raises(RuntimeError, match="already runs at 60 fps"):
        rig.renderer.render(rig.job, lambda _frames, _fps: None)


def test_an_ai_render_passes_every_frame_through_the_model(rig):
    rig.renderer.models = {"model.pth": Upscaler()}
    job = replace(rig.job, fps=0, model="model.pth")

    rig.renderer.render(job, lambda _frames, _fps: None)

    assert rig.written == [b"A"]  # one write for the whole batch of three
    assert rig.commands[-1][rig.commands[-1].index("-framerate") + 1] == "30/1"
    assert job.output.read_bytes() == b"joined"


def test_a_new_renderer_has_no_models_loaded(tmp_path, monkeypatch):
    from unittest.mock import MagicMock

    torch = MagicMock()
    monkeypatch.setitem(sys.modules, "torch", torch)
    monkeypatch.setitem(sys.modules, "spandrel", MagicMock())

    renderer = upscale.Renderer(tmp_path / "models", tmp_path / "scratch")

    assert (renderer.models, renderer.interpolators, renderer.stopping) == ({}, {}, False)
    torch.set_num_threads.assert_called_once_with(upscale.THREADS)


def test_the_interpolator_for_a_size_is_built_once(rig, monkeypatch):
    built = []
    monkeypatch.setattr(
        upscale.interpolate, "Interpolator", lambda *args: built.append(args) or Net()
    )

    first = rig.renderer.interpolator(8, 16)

    assert rig.renderer.interpolator(8, 16) is first
    assert built == [(TORCH, rig.renderer.model_dir / interpolate.WEIGHTS, 8, 16)]


def test_progress_of_a_frame_rate_render_counts_output_frames(rig, tmp_path, monkeypatch):
    status = tmp_path / "status.json"
    monkeypatch.setattr(upscale, "STATUS_FILE", status)
    monkeypatch.setattr(upscale, "write_status", lambda data: status.write_text(json.dumps(data)))

    upscale.progress_reporter(rig.job, {})(3, 1.0)

    written = json.loads(status.read_text())
    assert (written["target"], written["total_frames"]) == (f"{HEIGHT}p 60 fps", 6)


@pytest.mark.parametrize(
    ("made", "weights", "status"),
    [(Fraction(60), True, 0), (Fraction(30), True, 1), (Fraction(30), False, 0)],
)
def test_the_selftest_checks_the_interpolated_rate(tmp_path, monkeypatch, made, weights, status):
    rendered = []

    class Renderer:
        def __init__(self, work_root):
            pass

        def render(self, job, _progress):
            rendered.append(job)
            job.output.write_bytes(b"x")

    models = tmp_path / "models"
    models.mkdir()
    if weights:
        (models / interpolate.WEIGHTS).write_bytes(b"x")
    monkeypatch.setattr(upscale, "MODEL_DIR", models)
    monkeypatch.setattr(upscale, "Renderer", Renderer)
    monkeypatch.setattr(upscale, "gpu_temperature", lambda: 40.0)
    monkeypatch.setattr(upscale, "cpu_temperature", lambda: 40.0)
    monkeypatch.setattr(upscale, "confinement_problems", lambda _env: [])
    monkeypatch.setattr(upscale.subprocess, "run", lambda *a, **k: None)
    monkeypatch.setattr(upscale, "probe_video", lambda _p: (1920, 1080, made, 0.0))

    assert upscale.selftest(tmp_path / "work") == status
    assert rendered[-1].fps == (60 if weights else 0)


def test_the_queue_listing_names_the_frame_rate(rig, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(upscale, "plan_jobs", lambda *a, **k: [rig.job])
    monkeypatch.setattr(upscale, "load_failed", lambda: {})
    monkeypatch.setattr(upscale, "load_priority", lambda: [])

    assert upscale.main(["--db", str(tmp_path / "lib.sqlite"), "queue"]) == 0

    assert f"{HEIGHT}p -> {HEIGHT}p 60 fps" in capsys.readouterr().out


def test_a_video_outside_the_library_has_no_frame_rate_state(tmp_path):
    outside = tmp_path / "elsewhere.mkv"
    assert upscale.frame_state(tmp_path / "library", outside, 720, 60, {}, [], {}) is None


def test_queued_videos_outside_the_library_are_left_out(tmp_path, monkeypatch):
    monkeypatch.setattr(upscale, "MODEL_DIR", tmp_path / "models")
    outside = tmp_path / "elsewhere.mkv"
    outside.write_bytes(b"x")
    conn = upscale.ml.connect(tmp_path / "lib.sqlite")
    try:
        conn.execute(
            "INSERT INTO titles (folder, title, kind, genres, downloaded_at)"
            " VALUES ('f', 'F', 'movie', '[]', 1)"
        )
        conn.execute(
            "INSERT INTO files (path, folder, size_bytes, mtime, height, duration_s)"
            " VALUES (?, 'f', 1, 1, 720, 600)",
            (str(outside),),
        )
        conn.commit()
        jobs = upscale.plan_jobs(
            tmp_path / "library", conn, priority=[upscale.fps_key(outside, 120)], interpolating=True
        )
    finally:
        conn.close()
    assert jobs == []


class FakeIFNet:
    """Records how ``Interpolator`` sets the network up and calls it."""

    missing: list[str] = []

    def __init__(self, scale):
        self.scale = scale

    def load_state_dict(self, state, strict):
        self.state = state
        return types.SimpleNamespace(missing_keys=self.missing)

    def eval(self):
        return self

    cuda = half = eval


@pytest.fixture()
def torch_mock(monkeypatch):
    from unittest.mock import MagicMock

    for name in ("rife.ifnet_v4_25", "web.rife.ifnet_v4_25"):
        monkeypatch.setitem(sys.modules, name, types.SimpleNamespace(IFNet=FakeIFNet))
    torch = MagicMock()
    torch.load.return_value = {"module.block0.w": 1, "teacher.w": 2}
    return torch


def test_the_network_takes_the_module_weights_and_pads_to_its_modulo(torch_mock):
    built = interpolate.Interpolator(torch_mock, Path("w.pkl"), 1080, 1920)

    assert built.net.state == {"block0.w": 1}
    assert (built.net.scale, built.size, built.padding) == (1.0, (1088, 1920), (0, 0, 0, 8))
    # 4K estimates motion at half size, so it pads to twice the multiple.
    large = interpolate.Interpolator(torch_mock, Path("w.pkl"), 2160, 3840)
    assert (large.net.scale, large.size) == (0.5, (2176, 3840))


def test_weights_that_do_not_fit_the_network_are_refused(torch_mock, monkeypatch):
    monkeypatch.setattr(FakeIFNet, "missing", ["block4.w"])

    with pytest.raises(RuntimeError, match="w.pkl does not match"):
        interpolate.Interpolator(torch_mock, Path("w.pkl"), 1080, 1920)


@pytest.mark.parametrize(("difference", "cut"), [(0.5, True), (0.01, False)])
def test_a_cut_is_a_large_difference_between_thumbnails(torch_mock, difference, cut):
    from unittest.mock import MagicMock

    built = interpolate.Interpolator(torch_mock, Path("w.pkl"), 1080, 1920)
    thumb = MagicMock()
    thumb.__sub__.return_value.abs.return_value.mean.return_value = difference

    assert built.is_cut((None, None, thumb), (None, None, MagicMock())) is cut


def test_a_frame_between_two_is_cropped_back_to_the_video_size(torch_mock):
    from unittest.mock import MagicMock

    built = interpolate.Interpolator(torch_mock, Path("w.pkl"), 1080, 1920)
    built.net = MagicMock()
    first = built.prepare(MagicMock())

    out = built.between(first, first, 0.25)

    assert torch_mock.full.call_args.args == ((1, 1, 1088, 1920), 0.25)
    built.net.return_value.__getitem__.assert_called_once_with(
        (slice(None), slice(None), slice(None, 1080), slice(None, 1920))
    )
    assert out is built.net.return_value.__getitem__.return_value.clamp.return_value


def test_frames_are_written_while_the_next_one_is_made():
    release, written = threading.Event(), []

    def slow_write(data):
        assert release.wait(5), "the producer waited for the encoder"
        written.append(data)

    writer = upscale.FrameWriter(slow_write)
    writer.write(b"1")
    writer.write(b"2")  # returns although the encoder has not taken the first frame
    assert written == []
    release.set()
    writer.close()
    assert written == [b"1", b"2"]


def test_an_encoder_that_dies_stops_the_producer_instead_of_blocking_it():
    def broken(_data):
        raise BrokenPipeError("encoder gone")

    writer = upscale.FrameWriter(broken)
    with pytest.raises(BrokenPipeError):
        for _ in range(100):
            writer.write(b"x")
            time.sleep(0.01)
    with pytest.raises(BrokenPipeError):
        writer.close()


def test_frames_queued_behind_a_failed_write_are_not_written():
    release, seen = threading.Event(), []

    def broken(data):
        seen.append(data)
        assert release.wait(5)
        raise BrokenPipeError("encoder gone")

    writer = upscale.FrameWriter(broken)
    writer.write(b"1")
    writer.write(b"2")
    release.set()
    with pytest.raises(BrokenPipeError):
        writer.close()
    assert seen == [b"1"]


def test_a_render_stopped_before_its_first_frame_reports_no_timing(rig, capsys):
    rig.renderer.stop_event.set()

    with pytest.raises(InterruptedError):
        rig.renderer.render(rig.job, lambda _frames, _fps: None)

    assert "cooling" not in capsys.readouterr().out
    assert not rig.job.output.exists()


def test_the_end_of_a_render_says_how_much_of_it_was_cooling(rig, capsys):
    class Hot(Throttle):
        cooled_s = 0.0

        def guard(self):
            self.cooled_s += 2.0
            return 0.0

    rig.renderer.throttle = Hot()

    rig.renderer.render(rig.job, lambda _frames, _fps: None)

    assert "film.mkv: 6 frames, cooling 12 s of " in capsys.readouterr().out

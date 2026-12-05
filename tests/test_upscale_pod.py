"""Rendering in a pod: the host launcher, the job manifest and the pod entry point (no cluster, no GPU)."""

from __future__ import annotations

import json
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "web"))

import upscale_pod  # noqa: E402

# The modules the launcher itself imported: patching a second copy would patch nothing.
ecu, ml, upscale = upscale_pod.ecu, upscale_pod.ml, upscale_pod.upscale

LABEL = "system_u:object_r:container_file_t:s0:c1,c2"


def _settings(tmp_path: Path, **environ: str):
    cache = tmp_path / "cache"
    return upscale_pod.load_settings(
        tmp_path / "watch", {"CLOCKWORK_UPSCALE_CACHE_DIR": str(cache), **environ}
    )


@pytest.fixture(autouse=True)
def no_local_env_file(monkeypatch, tmp_path):
    """Tests must not read this machine's config/upscale.env.local."""
    monkeypatch.setattr(upscale_pod, "REPO", tmp_path / "repo")


def test_settings_merge_the_env_file_under_the_environment(tmp_path):
    env_file = tmp_path / "repo" / "config" / "upscale.env.local"
    env_file.parent.mkdir(parents=True)
    env_file.write_text('# comment\nCLOCKWORK_UPSCALE_DUTY="0.5"\nCLOCKWORK_UPSCALE_THREADS=3\n')
    settings = _settings(tmp_path, CLOCKWORK_UPSCALE_THREADS="4")
    assert dict(settings.forwarded) == {
        "CLOCKWORK_UPSCALE_DUTY": "0.5",
        "CLOCKWORK_UPSCALE_THREADS": "4",
    }
    assert settings.work == settings.cache / "upscale-work"


def test_a_folder_outside_the_mounted_cache_is_refused(tmp_path):
    with pytest.raises(upscale_pod.ConfigError, match="outside"):
        _settings(tmp_path, CLOCKWORK_UPSCALE_WORK_DIR=str(tmp_path / "elsewhere"))


def test_the_manifest_is_confined_and_mounts_the_library_read_only(tmp_path):
    settings = _settings(tmp_path)
    manifest = upscale_pod.job_manifest(
        "render-x", settings, ["render-job"], {"EXTRA": "1"}, level="s0:c1,c2", uid=1000, gid=1000
    )
    pod = manifest["spec"]["template"]["spec"]
    container = pod["containers"][0]
    assert pod["securityContext"]["runAsNonRoot"] is True
    assert pod["securityContext"]["seLinuxOptions"] == {"level": "s0:c1,c2"}
    assert "fsGroup" not in pod["securityContext"]
    assert pod["automountServiceAccountToken"] is False
    assert pod["runtimeClassName"] == "nvidia"
    assert container["securityContext"]["capabilities"] == {"drop": ["ALL"]}
    assert container["securityContext"]["readOnlyRootFilesystem"] is True
    assert manifest["spec"]["backoffLimit"] == 0
    assert not any("hostPath" in volume for volume in pod["volumes"])
    mounts = {m["name"]: m for m in container["volumeMounts"]}
    assert mounts["library"]["readOnly"] and mounts["models"]["readOnly"]
    assert not mounts["output"]["readOnly"] and not mounts["cache"]["readOnly"]
    # The same paths inside the pod, so the chunk symlinks resolve on both sides.
    assert mounts["library"]["mountPath"] == str(settings.root)
    assert mounts["output"]["mountPath"] == str(settings.root / ".upscaled")
    env = {item["name"]: item["value"] for item in container["env"]}
    assert env["EXTRA"] == "1" and env["NVIDIA_DRIVER_CAPABILITIES"] == "compute,video,utility"
    assert env["CLOCKWORK_UPSCALE_PRIORITY"] == str(settings.priority)


def test_the_volumes_retain_the_folders_and_name_the_node(tmp_path):
    items = upscale_pod.render_volumes(_settings(tmp_path), "node-a")["items"]
    volumes = [i for i in items if i["kind"] == "PersistentVolume"]
    claims = [i for i in items if i["kind"] == "PersistentVolumeClaim"]
    assert len(volumes) == len(claims) == 4
    assert {v["spec"]["persistentVolumeReclaimPolicy"] for v in volumes} == {"Retain"}
    assert "node-a" in json.dumps(volumes)


def test_an_overflow_folder_is_mounted_only_when_it_is_there(tmp_path):
    folder = tmp_path / "second-disk"
    settings = _settings(tmp_path, CLOCKWORK_UPSCALE_OVERFLOW_DIR=str(folder))
    assert len(upscale_pod.render_volumes(settings, "node-a")["items"]) == 8
    folder.mkdir()
    manifest = upscale_pod.job_manifest("r", settings, ["render-job"], {}, level="", uid=1, gid=1)
    container = manifest["spec"]["template"]["spec"]["containers"][0]
    mounts = {m["name"]: m for m in container["volumeMounts"]}
    assert mounts["overflow"]["mountPath"] == str(folder) and not mounts["overflow"]["readOnly"]
    env = {item["name"]: item["value"] for item in container["env"]}
    assert env["CLOCKWORK_UPSCALE_OVERFLOW_DIR"] == str(folder)
    assert len(upscale_pod.render_volumes(settings, "node-a")["items"]) == 10


def test_folder_problems_name_the_command_that_fixes_a_label(tmp_path):
    settings = _settings(tmp_path)
    for folder in (settings.output, settings.work, settings.models):
        folder.mkdir(parents=True)

    def context(path: Path) -> str:
        if path == settings.models:
            return "unconfined_u:object_r:cache_home_t:s0"
        return LABEL

    problems = upscale_pod.folder_problems(settings, context)
    assert len(problems) == 1
    assert f"chcon -R -t container_file_t -l s0:c1,c2 '{settings.models}'" in problems[0]
    assert upscale_pod.folder_problems(settings, lambda _path: LABEL) == []
    assert upscale_pod.folder_problems(settings, lambda _path: None) == []


@pytest.mark.parametrize(
    ("label", "usable"),
    [
        (LABEL, True),
        ("unconfined_u:object_r:container_file_t:s0", True),  # created by a host process
        ("system_u:object_r:container_file_t:s0:c3,c4", False),
        ("unconfined_u:object_r:user_home_t:s0", False),
    ],
)
def test_a_pod_uses_files_at_its_level_or_plain_s0(label, usable):
    assert upscale_pod.pod_can_use(label, "s0:c1,c2") is usable


class FakeKube:
    """Answers with the given pod states, one per poll; records what was done."""

    def __init__(self, *states, create=True, delete=True):
        self.states = list(states)
        self.create_ok, self.delete_ok = create, delete
        self.calls: list[str] = []
        self.manifest = None

    def create(self, manifest):
        self.calls.append("create")
        self.manifest = manifest
        return self.create_ok

    def delete(self, *selector, timeout=12):
        self.calls.append("delete " + " ".join(selector))
        return self.delete_ok

    def pod(self, job):
        state = self.states.pop(0) if len(self.states) > 1 else self.states[0]
        if state is None or state == {}:
            return state
        return {"metadata": {"name": "pod-1"}, "status": {"containerStatuses": [{"state": state}]}}

    def follow(self, pod):
        self.calls.append(f"follow {pod}")

        class Logs:
            def wait(self, timeout=None):
                return 0

        return Logs()


def _manifest():
    return {"metadata": {"name": "render-1"}}


def _clock(step: float):
    now = [0.0]

    def clock() -> float:
        now[0] += step
        return now[0]

    return clock


def test_a_finished_pod_reports_its_status_and_the_job_is_removed():
    kube = FakeKube(
        {},
        {"running": {}},
        {"terminated": {"exitCode": 65, "reason": "Error", "message": "bad stream"}},
    )
    beats: list[int] = []
    result = upscale_pod.run_job(
        kube, _manifest(), threading.Event(), lambda: beats.append(1), sleep=lambda _s: None
    )
    assert result == (65, "Error", "bad stream")
    assert kube.calls == ["create", "follow pod-1", "delete render-1"]
    assert len(beats) == 4


def test_a_pod_that_never_starts_is_given_up_and_removed():
    kube = FakeKube({"waiting": {"reason": "ImagePullBackOff"}})
    result = upscale_pod.run_job(
        kube, _manifest(), threading.Event(), sleep=lambda _s: None, clock=_clock(400)
    )
    assert result[0] is None and "ImagePullBackOff" in result[1]
    assert kube.calls[-1] == "delete render-1"


def test_an_unreachable_api_ends_the_wait():
    kube = FakeKube(None)
    result = upscale_pod.run_job(
        kube, _manifest(), threading.Event(), sleep=lambda _s: None, clock=_clock(40)
    )
    assert result == (None, "the cluster API stopped answering", "")


def test_a_stop_request_removes_the_job():
    stop = threading.Event()
    kube = FakeKube({"running": {}})
    result = upscale_pod.run_job(kube, _manifest(), stop, sleep=lambda _s: stop.set())
    assert result[1] == "stopped"
    assert kube.calls[-1] == "delete render-1"


def test_nothing_is_created_once_stopped():
    stop = threading.Event()
    stop.set()
    kube = FakeKube({"running": {}})
    assert upscale_pod.run_job(kube, _manifest(), stop)[1] == "stopped"
    assert kube.calls == []


@pytest.mark.parametrize(
    ("code", "reason", "expected", "recorded"),
    [
        (0, "Completed", 0, None),
        (75, "Error", ecu.REQUEUED, None),
        (65, "Error", 0, "boom"),
        (137, "OOMKilled", 0, "the render pod ran out of memory"),
        (76, "Error", upscale.GPU_UNAVAILABLE, None),
        (128, "StartError", upscale.GPU_UNAVAILABLE, None),
        (None, "the render pod did not start", upscale.GPU_UNAVAILABLE, None),
    ],
)
def test_only_a_failing_video_is_recorded(code, reason, expected, recorded):
    failures: list[str] = []
    assert upscale_pod.exit_status(code, reason, "boom", failures.append) == expected
    assert failures == ([recorded] if recorded else [])


def _library(tmp_path: Path, monkeypatch):
    root = tmp_path / "watch"
    video = root / "movies" / "Drama" / "Film (1970)" / "Film.mkv"
    video.parent.mkdir(parents=True)
    video.write_bytes(b"x")
    db = tmp_path / "lib.sqlite"
    conn = ml.connect(db)
    folder = str(video.parent)
    conn.execute(
        "INSERT INTO titles (folder, kind, title, genres) VALUES (?, 'movies', 'Film', '[]')",
        (folder,),
    )
    conn.execute(
        "INSERT INTO files (path, folder, height, duration_s) VALUES (?, ?, 720, 60)",
        (str(video), folder),
    )
    conn.commit()
    conn.close()
    failed = tmp_path / "failed.json"
    monkeypatch.setattr(upscale, "FAILED_FILE", failed)
    monkeypatch.setattr(upscale, "PRIORITY_FILE", tmp_path / "priority.json")
    settings = _settings(tmp_path)
    for folder_path in (settings.cache, settings.work, settings.models):
        folder_path.mkdir(parents=True, exist_ok=True)
    return root, db, video, settings


def _render(root, db, video, settings, kube, context=lambda _path: LABEL):
    return upscale_pod.render_one(
        root,
        db,
        0,
        video,
        settings=settings,
        kube=kube,
        stop=threading.Event(),
        context=context,
    )


def test_a_render_clears_old_jobs_then_sends_the_job_to_a_pod(tmp_path, monkeypatch):
    root, db, video, settings = _library(tmp_path, monkeypatch)
    monkeypatch.setattr(upscale, "has_scratch_room", lambda *_a, **_k: True)
    upscale.request_render(video)
    kube = FakeKube({"terminated": {"exitCode": 0, "reason": "Completed"}})
    assert _render(root, db, video, settings, kube) == 0
    assert kube.calls[:2] == ["delete -l app=clockwork-upscale,role=render", "create"]
    env = {
        e["name"]: e["value"]
        for e in kube.manifest["spec"]["template"]["spec"]["containers"][0]["env"]
    }
    job, queued = upscale.job_from_spec(env["CLOCKWORK_UPSCALE_JOB"])
    assert job.source == video and queued == 1
    assert json.loads(settings.priority.read_text()) == [str(video)]
    assert settings.heartbeat.exists()
    assert upscale.load_failed() == {}


def test_the_pod_is_not_given_a_request_nothing_would_render(tmp_path, monkeypatch):
    root, db, video, settings = _library(tmp_path, monkeypatch)
    monkeypatch.setattr(upscale, "has_scratch_room", lambda *_a, **_k: True)
    upscale.PRIORITY_FILE.write_text(json.dumps([str(tmp_path / "stray.mkv")]))
    kube = FakeKube({"terminated": {"exitCode": 0, "reason": "Completed"}})
    assert _render(root, db, video, settings, kube) == 0
    assert json.loads(settings.priority.read_text()) == []


def test_no_second_pod_is_started_while_an_old_one_cannot_be_removed(tmp_path, monkeypatch):
    root, db, video, settings = _library(tmp_path, monkeypatch)
    monkeypatch.setattr(upscale, "has_scratch_room", lambda *_a, **_k: True)
    kube = FakeKube({}, delete=False)
    assert _render(root, db, video, settings, kube) == upscale.GPU_UNAVAILABLE
    assert "create" not in kube.calls


def test_a_file_the_pod_cannot_read_is_reported_with_the_fix(tmp_path, monkeypatch):
    root, db, video, settings = _library(tmp_path, monkeypatch)
    monkeypatch.setattr(upscale, "has_scratch_room", lambda *_a, **_k: True)

    def context(path: Path) -> str:
        return "unconfined_u:object_r:user_home_t:s0" if path == video else LABEL

    kube = FakeKube({})
    assert _render(root, db, video, settings, kube, context) == 0
    assert "chcon -t container_file_t -l s0:c1,c2" in upscale.load_failed()[str(video)]
    assert kube.calls == []


def test_unlabelled_folders_do_not_blame_the_video(tmp_path, monkeypatch):
    root, db, video, settings = _library(tmp_path, monkeypatch)
    monkeypatch.setattr(upscale, "has_scratch_room", lambda *_a, **_k: True)
    kube = FakeKube({})
    wrong = lambda _path: "system_u:object_r:user_home_t:s0"  # noqa: E731
    assert _render(root, db, video, settings, kube, wrong) == upscale.GPU_UNAVAILABLE
    assert upscale.load_failed() == {} and kube.calls == []


def test_the_service_uses_the_configured_renderer(tmp_path, monkeypatch):
    seen: list[list[str]] = []

    def fake_run(command, **_kwargs):
        seen.append(command)

        class Done:
            returncode = 0

        return Done()

    monkeypatch.setattr(ecu, "_command", lambda: None)
    monkeypatch.setattr(ecu.subprocess, "run", fake_run)
    monkeypatch.setattr(ecu.shutil, "which", lambda _name: None)
    monkeypatch.setenv("CLOCKWORK_UPSCALE_RENDERER", "/usr/bin/env bash /repo/run-job.sh")
    ecu.run_render("batch", tmp_path, tmp_path / "db", 5, tmp_path / "v.mkv")
    assert seen[0][:3] == ["/usr/bin/env", "bash", "/repo/run-job.sh"]
    assert seen[0][-2:] == ["render-one", str(tmp_path / "v.mkv")]
    monkeypatch.delenv("CLOCKWORK_UPSCALE_RENDERER")
    ecu.run_render("batch", tmp_path, tmp_path / "db", 5, tmp_path / "v.mkv")
    assert seen[1][1].endswith("upscale.py")


def test_a_pod_render_reports_a_failed_video_in_the_result_file(tmp_path, monkeypatch):
    job = upscale.Job(tmp_path / "a.mkv", tmp_path / "b.mkv", 720, 2160, "m.pth", 60.0, "A")

    class Broken:
        def __init__(self):
            self.stop_event = threading.Event()
            self.throttle = type("T", (), {"duty": 1.0})()

        def render(self, _job, _progress):
            raise RuntimeError("ffmpeg decode failed")

    monkeypatch.setattr(upscale, "Renderer", Broken)
    monkeypatch.setattr(upscale, "progress_reporter", lambda *_a: None)
    monkeypatch.setattr(upscale.signal, "signal", lambda *_a: None)
    result = tmp_path / "result"
    status = upscale.render_job(
        {
            "CLOCKWORK_UPSCALE_JOB": upscale.job_to_spec(job, 3),
            "CLOCKWORK_UPSCALE_RESULT_FILE": str(result),
        }
    )
    assert status == upscale.RENDER_FAILED
    assert result.read_text() == "ffmpeg decode failed"


def test_a_render_without_a_live_launcher_stops_itself(tmp_path):
    class Renderer:
        def __init__(self):
            self.stop_event = threading.Event()

        @property
        def stopping(self):
            return self.stop_event.is_set()

        def stop(self):
            self.stop_event.set()

    heartbeat = tmp_path / "beat"
    heartbeat.touch()
    renderer = Renderer()
    now = [heartbeat.stat().st_mtime]

    def clock() -> float:
        now[0] += 25
        return now[0]

    upscale.watch_heartbeat(heartbeat, renderer, timeout=60, interval=0, clock=clock)
    assert renderer.stopping


def test_the_self_test_fails_a_pod_that_is_not_confined(tmp_path, monkeypatch):
    library = tmp_path / "watch"
    (library / ".upscaled").mkdir(parents=True)
    monkeypatch.setattr(upscale, "WORK_DIR", tmp_path)

    class Connected:
        def close(self):
            pass

    environ = {"CLOCKWORK_UPSCALE_SELFTEST_LIBRARY": str(library), "KUBERNETES_SERVICE_HOST": "x"}
    problems = upscale.confinement_problems(environ, connect=lambda *_a, **_k: Connected())
    assert any("read-only" in p for p in problems)
    assert any("policy is not applied" in p for p in problems)
    unchecked = upscale.confinement_problems({"CLOCKWORK_UPSCALE_SELFTEST_LIBRARY": str(library)})
    assert any("no in-cluster address" in p for p in unchecked)
    assert upscale.confinement_problems({}) == []

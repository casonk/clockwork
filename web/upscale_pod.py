"""Run upscaler renders in K3s: the host-side launcher for one render pod at a time.

The queue, the ECU lease and the web controls stay in the ``clockwork-upscale``
user service. In k3s mode CLOCKWORK_UPSCALE_RENDERER points it here instead of
at ``upscale.py render-one``; this takes the same arguments, creates one Job,
follows its log, and exits with the statuses the queue loop already knows.

The pod gets no catalog, failure list or request list. It gets the job as JSON,
a copy of the request order and a heartbeat file this process keeps touching,
and mounts the library (read-only apart from ``.upscaled/``), the model weights
(read-only) and the clockwork cache folder for status, pause files and chunks.
All host paths are the same inside the pod, so chunk symlinks resolve in both.

    python3 web/upscale_pod.py [--root R] [--db D] [--min-free-gb N] render-one SOURCE
    python3 web/upscale_pod.py check-folders      # the mounted folders and their labels
    python3 web/upscale_pod.py volumes NODE       # PersistentVolumes for kubectl apply
    python3 web/upscale_pod.py selftest [--image REF]   # render a test clip in a pod
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

try:
    from web import ecu, upscale
    from web import media_library as ml
except ModuleNotFoundError:
    import ecu
    import media_library as ml
    import upscale

REPO = Path(__file__).resolve().parents[1]
NAMESPACE = "clockwork-upscale"
APP = "clockwork-upscale"
IMAGE = "localhost:5000/clockwork-upscale:k3s"
RUNTIME_CLASS = "nvidia"
STORAGE_CLASS = "clockwork-upscale-local"
POD_CACHE_TYPE = "container_file_t"
# Settings the pod reads from its environment, passed through when the service sets them.
FORWARDED = tuple(
    f"CLOCKWORK_UPSCALE_{name}"
    for name in (
        "DUTY",
        "MAX_DUTY",
        "MAX_GPU_UTIL",
        "MAX_GPU_C",
        "MAX_CPU_C",
        "THREADS",
        "CHUNK_WORK_SECONDS",
        "DENOISE",
        "WORK_MIN_FREE_GB",
        "WATCH_DUTY",
        "MIN_FREE_GB",
        "OVERFLOW_MIN_FREE_GB",
    )
) + ("CLOCKWORK_LIBRARY_PLAYBACK_TIMEOUT",)
# The first pull of the image (several GiB) happens inside this window.
START_TIMEOUT_S = 900.0
# kubectl may fail briefly (an API restart) without the render being in trouble.
API_TIMEOUT_S = 60.0
# The ECU kills a preempted render 15 s after SIGTERM, so stopping must fit inside that.
POD_GRACE_S = 8
DELETE_TIMEOUT_S = 12


class ConfigError(ValueError):
    """The folders or settings cannot be handed to a pod as they are."""


@dataclass(frozen=True)
class Settings:
    """Host paths shared with the pod, resolved from the service's environment."""

    root: Path
    cache: Path
    work: Path
    models: Path
    status: Path
    pause: Path
    paused: Path
    playback: Path
    forwarded: tuple[tuple[str, str], ...] = ()
    overflow: Path | None = None

    @property
    def mounted_overflow(self) -> Path | None:
        """The overflow folder, when it is there to mount."""
        return self.overflow if self.overflow and self.overflow.is_dir() else None

    @property
    def output(self) -> Path:
        return self.root / upscale.UPSCALED_DIR

    @property
    def priority(self) -> Path:
        return self.cache / "upscale-priority.json"

    @property
    def heartbeat(self) -> Path:
        return self.cache / "upscale-pod-heartbeat"


def env_file_values(path: Path) -> dict[str, str]:
    """A systemd-style env file as a dict (quotes stripped, last assignment wins)."""
    values: dict[str, str] = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return values
    for line in lines:
        key, found, value = line.strip().partition("=")
        if not found or key.startswith("#"):
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key.strip()] = value
    return values


def load_settings(root: Path | None = None, environ: Mapping[str, str] | None = None) -> Settings:
    """Settings from the environment, falling back to config/upscale.env.local.

    The service loads that file itself; reading it here too gives the deploy
    scripts, run from a shell, the same folders the service will use.
    """
    environ = os.environ if environ is None else environ
    env = {**env_file_values(REPO / "config" / "upscale.env.local"), **environ}

    def path(name: str, default: Path) -> Path:
        return Path(env.get(name) or default).expanduser()

    cache = path("CLOCKWORK_UPSCALE_CACHE_DIR", Path.home() / ".cache" / "clockwork")
    settings = Settings(
        root=root or path("CLOCKWORK_WATCH_DIR", ml.LIBRARY_ROOT),
        cache=cache,
        work=path("CLOCKWORK_UPSCALE_WORK_DIR", cache / "upscale-work"),
        models=path("CLOCKWORK_UPSCALE_MODELS", cache / "upscale-models"),
        status=path("CLOCKWORK_UPSCALE_STATUS", cache / "upscale-status.json"),
        pause=path("CLOCKWORK_UPSCALE_PAUSE_FILE", cache / "upscale-pause"),
        paused=path("CLOCKWORK_UPSCALE_PAUSED_FILE", cache / "upscale-paused"),
        playback=path("CLOCKWORK_LIBRARY_PLAYBACK_FILE", cache / "library-playback"),
        forwarded=tuple((name, env[name]) for name in FORWARDED if env.get(name)),
        overflow=(
            Path(env["CLOCKWORK_UPSCALE_OVERFLOW_DIR"]).expanduser()
            if env.get("CLOCKWORK_UPSCALE_OVERFLOW_DIR")
            else None
        ),
    )
    for name in ("work", "models", "status", "pause", "paused", "playback"):
        value = getattr(settings, name)
        if not value.is_relative_to(settings.cache):
            raise ConfigError(
                f"the {name} path {value} is outside {settings.cache}, the only cache folder "
                "the render pod mounts"
            )
    return settings


def selinux_context(path: Path) -> str | None:
    """The SELinux context of ``path``, or None where there is none."""
    try:
        return os.getxattr(path, "security.selinux").decode().rstrip("\0")
    except (OSError, AttributeError):
        return None


def pod_level(settings: Settings, context: Callable[[Path], str | None] = selinux_context) -> str:
    """The SELinux level the pod must run at: the one the library's files carry."""
    label = context(settings.root)
    if label is None:
        return ""
    parts = label.split(":", 3)
    if len(parts) < 4 or parts[2] != POD_CACHE_TYPE:
        raise ConfigError(f"{settings.root} is labelled {label}; a pod needs {POD_CACHE_TYPE}")
    return parts[3]


def pod_can_use(label: str, level: str) -> bool:
    """Whether a pod at ``level`` may use a file labelled ``label``.

    SELinux lets it use container files at its own level and at plain ``s0``,
    which is what host processes create inside a shared folder.
    """
    parts = label.split(":", 3)
    return len(parts) == 4 and parts[2] == POD_CACHE_TYPE and parts[3] in (level, "s0")


def folder_problems(
    settings: Settings, context: Callable[[Path], str | None] = selinux_context
) -> list[str]:
    """What stops the pod using its folders, each with the command that fixes it."""
    try:
        level = pod_level(settings, context)
    except ConfigError as exc:
        return [str(exc)]
    problems = []
    folders = [settings.output, settings.cache, settings.work, settings.models]
    if settings.overflow:
        folders.append(settings.overflow)
    for folder in folders:
        if not folder.is_dir():
            problems.append(f"missing folder: {folder}")
            continue
        label = context(folder)
        if label is None:
            continue
        if not pod_can_use(label, level):
            problems.append(
                f"{folder} is labelled {label}; run: chcon -R -t {POD_CACHE_TYPE} "
                f"-l {level} '{folder}'"
            )
    return problems


def _volumes(settings: Settings) -> list[tuple[str, Path, bool]]:
    """(name, host folder, read only), parents before the folders mounted inside them."""
    volumes = [
        ("library", settings.root, True),
        ("output", settings.output, False),
        ("cache", settings.cache, False),
        ("models", settings.models, True),
    ]
    if settings.mounted_overflow:
        volumes.append(("overflow", settings.mounted_overflow, False))
    return volumes


def render_volumes(settings: Settings, node: str) -> dict[str, Any]:
    """Static local PersistentVolumes and their claims, as one kubectl-applyable list."""
    items: list[dict[str, Any]] = []
    for name, folder, _read_only in _volumes(settings):
        volume = f"{APP}-{name}"
        items.append(
            {
                "apiVersion": "v1",
                "kind": "PersistentVolume",
                "metadata": {"name": volume},
                "spec": {
                    "capacity": {"storage": "1Gi"},
                    "accessModes": ["ReadWriteOnce"],
                    "persistentVolumeReclaimPolicy": "Retain",
                    "storageClassName": STORAGE_CLASS,
                    "local": {"path": str(folder)},
                    "nodeAffinity": {
                        "required": {
                            "nodeSelectorTerms": [
                                {
                                    "matchExpressions": [
                                        {
                                            "key": "kubernetes.io/hostname",
                                            "operator": "In",
                                            "values": [node],
                                        }
                                    ]
                                }
                            ]
                        }
                    },
                },
            }
        )
        items.append(
            {
                "apiVersion": "v1",
                "kind": "PersistentVolumeClaim",
                "metadata": {"name": name, "namespace": NAMESPACE},
                "spec": {
                    "accessModes": ["ReadWriteOnce"],
                    "storageClassName": STORAGE_CLASS,
                    "volumeName": volume,
                    "resources": {"requests": {"storage": "1Gi"}},
                },
            }
        )
    return {"apiVersion": "v1", "kind": "List", "items": items}


def job_manifest(
    name: str,
    settings: Settings,
    args: list[str],
    env: Mapping[str, str],
    *,
    level: str,
    image: str = IMAGE,
    uid: int | None = None,
    gid: int | None = None,
    role: str = "render",
) -> dict[str, Any]:
    """One render Job. Runs as the owner (the folders are theirs), never with fsGroup."""
    variables = {
        "HOME": "/tmp",
        # The NVIDIA runtime injects the devices and driver libraries these ask for.
        "NVIDIA_VISIBLE_DEVICES": "all",
        "NVIDIA_DRIVER_CAPABILITIES": "compute,video,utility",
        "CLOCKWORK_UPSCALE_MODELS": str(settings.models),
        "CLOCKWORK_UPSCALE_WORK_DIR": str(settings.work),
        "CLOCKWORK_UPSCALE_STATUS": str(settings.status),
        "CLOCKWORK_UPSCALE_PAUSE_FILE": str(settings.pause),
        "CLOCKWORK_UPSCALE_PAUSED_FILE": str(settings.paused),
        "CLOCKWORK_LIBRARY_PLAYBACK_FILE": str(settings.playback),
        "CLOCKWORK_UPSCALE_PRIORITY": str(settings.priority),
        **dict(settings.forwarded),
        **(
            {"CLOCKWORK_UPSCALE_OVERFLOW_DIR": str(settings.mounted_overflow)}
            if settings.mounted_overflow
            else {}
        ),
        **env,
    }
    security: dict[str, Any] = {
        "runAsNonRoot": True,
        "runAsUser": os.getuid() if uid is None else uid,
        "runAsGroup": os.getgid() if gid is None else gid,
        "seccompProfile": {"type": "RuntimeDefault"},
    }
    if level:
        security["seLinuxOptions"] = {"level": level}
    volumes = _volumes(settings)
    return {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {"name": name, "namespace": NAMESPACE, "labels": {"app": APP, "role": role}},
        "spec": {
            "backoffLimit": 0,  # the queue loop decides what is retried
            "ttlSecondsAfterFinished": 3600,
            "template": {
                "metadata": {"labels": {"app": APP, "role": role}},
                "spec": {
                    "restartPolicy": "Never",
                    "runtimeClassName": RUNTIME_CLASS,
                    "automountServiceAccountToken": False,
                    "enableServiceLinks": False,
                    "terminationGracePeriodSeconds": POD_GRACE_S,
                    "securityContext": security,
                    "containers": [
                        {
                            "name": "render",
                            "image": image,
                            "imagePullPolicy": "Always",
                            "args": args,
                            "env": [{"name": k, "value": v} for k, v in variables.items()],
                            # A small CPU request keeps its scheduler weight below
                            # interactive work, as the batch lease did on the host.
                            # Memory: a 1080p to 4K render peaked at 2.8 GiB (2026-11-29).
                            "resources": {
                                "requests": {"cpu": "500m", "memory": "3Gi"},
                                "limits": {"cpu": "4", "memory": "8Gi"},
                            },
                            "securityContext": {
                                "allowPrivilegeEscalation": False,
                                "readOnlyRootFilesystem": True,
                                "capabilities": {"drop": ["ALL"]},
                            },
                            "volumeMounts": [
                                {"name": "tmp", "mountPath": "/tmp"},
                                *(
                                    {"name": n, "mountPath": str(folder), "readOnly": read_only}
                                    for n, folder, read_only in volumes
                                ),
                            ],
                        }
                    ],
                    "volumes": [
                        {"name": "tmp", "emptyDir": {"sizeLimit": "2Gi"}},
                        *(
                            {"name": n, "persistentVolumeClaim": {"claimName": n}}
                            for n, _folder, _read_only in volumes
                        ),
                    ],
                },
            },
        },
    }


class Kubectl:
    """The few kubectl calls the launcher makes, replaceable in tests."""

    def __init__(self, environ: Mapping[str, str] | None = None) -> None:
        self.env = dict(os.environ if environ is None else environ)
        self.env.setdefault("KUBECONFIG", str(Path.home() / ".kube" / "k3s.yaml"))
        self.command = [self.env.get("KUBECTL") or "kubectl", "-n", NAMESPACE]

    def _run(self, *args: str, text: str | None = None, timeout: float = 30) -> str | None:
        """Output of one call, or None when it failed (the error is printed)."""
        try:
            done = subprocess.run(
                [*self.command, *args],
                input=text,
                env=self.env,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            print(f"kubectl {args[0]} failed: {exc}", file=sys.stderr)
            return None
        if done.returncode != 0:
            print(f"kubectl {args[0]} failed: {done.stderr.strip()}", file=sys.stderr)
            return None
        return done.stdout

    def create(self, manifest: dict[str, Any]) -> bool:
        return self._run("create", "-f", "-", text=json.dumps(manifest)) is not None

    def delete(self, *selector: str, timeout: int = DELETE_TIMEOUT_S) -> bool:
        """Delete jobs and wait until their pods are gone."""
        return (
            self._run(
                "delete",
                "job",
                *selector,
                "--ignore-not-found",
                "--cascade=foreground",
                "--wait=true",
                f"--timeout={timeout}s",
                timeout=timeout + 5,
            )
            is not None
        )

    def pod(self, job: str) -> dict[str, Any] | None:
        """The job's pod, {} while there is none, or None when the API did not answer."""
        out = self._run("get", "pods", "-l", f"job-name={job}", "-o", "json")
        if out is None:
            return None
        try:
            items = json.loads(out)["items"]
        except (ValueError, KeyError):
            return None
        return items[0] if items else {}

    def follow(self, pod: str) -> subprocess.Popen:
        return subprocess.Popen([*self.command, "logs", "-f", pod], env=self.env)


def container_state(pod: Mapping[str, Any]) -> tuple[str, dict[str, Any]]:
    """(waiting | running | terminated, details) of a render pod."""
    status = pod.get("status") or {}
    for container in status.get("containerStatuses") or []:
        for state, details in (container.get("state") or {}).items():
            return state, details or {}
    if status.get("phase") == "Failed":  # evicted or rejected before the container started
        return "terminated", {"reason": status.get("reason", "Failed"), "exitCode": None}
    return "waiting", {"reason": status.get("reason") or status.get("phase", "")}


def mirror_priority(settings: Settings, load: Callable[[], list[str]]) -> None:
    """Give the pod the current request order, so a new request still preempts it."""
    items = load()
    try:
        if json.loads(settings.priority.read_text()) == items:
            return
    except (OSError, ValueError):
        pass
    tmp = settings.priority.with_suffix(".tmp")
    tmp.write_text(json.dumps(items))
    tmp.replace(settings.priority)


def beat(settings: Settings) -> None:
    settings.heartbeat.touch(mode=0o600, exist_ok=True)
    os.utime(settings.heartbeat)


def run_job(
    kube: Kubectl,
    manifest: dict[str, Any],
    stop: threading.Event,
    tick: Callable[[], None] = lambda: None,
    *,
    sleep: Callable[[float], Any] | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> tuple[int | None, str, str]:
    """Create the job and follow it: (exit status or None, reason, termination message).

    The status is None when the pod never produced one: it did not start, was
    evicted, or the launcher was told to stop.
    """
    sleep = sleep or stop.wait
    name = manifest["metadata"]["name"]
    logs: subprocess.Popen | None = None
    tick()
    if stop.is_set():
        return None, "stopped", ""
    if not kube.create(manifest):
        return None, "could not create the render job", ""
    began = answered = clock()
    started = False
    waiting = ""
    try:
        while not stop.is_set():
            tick()
            pod = kube.pod(name)
            if pod is None:
                if clock() - answered > API_TIMEOUT_S:
                    return None, "the cluster API stopped answering", ""
            else:
                answered = clock()
                state, details = container_state(pod)
                if pod and state != "waiting" and logs is None:
                    started = True
                    logs = kube.follow(pod["metadata"]["name"])
                if state == "terminated":
                    return (
                        details.get("exitCode"),
                        details.get("reason", ""),
                        details.get("message", ""),
                    )
                if state == "waiting":
                    waiting = details.get("reason", "")
                if not started and clock() - began > START_TIMEOUT_S:
                    return None, f"the render pod did not start ({waiting or 'no pod'})", ""
            sleep(2.0)
        return None, "stopped", ""
    finally:
        if logs is not None:
            try:
                logs.wait(timeout=0 if stop.is_set() else 5)
            except subprocess.TimeoutExpired:
                logs.kill()
        kube.delete(name)


def exit_status(code: int | None, reason: str, message: str, record: Callable[[str], Any]) -> int:
    """Translate a pod result into the status the queue loop expects from a render."""
    if reason == "OOMKilled":
        record("the render pod ran out of memory")
        return 0
    if code == 0:
        return 0
    if code == ecu.REQUEUED:
        return ecu.REQUEUED
    if code == upscale.RENDER_FAILED:
        record(message or "render failed in the pod")
        return 0
    # Anything else is the machine's or the cluster's fault, not the video's.
    print(f"render pod unavailable: {reason or 'no result'} (exit {code})", file=sys.stderr)
    return upscale.GPU_UNAVAILABLE


def render_one(
    root: Path,
    db: Path,
    min_free_gb: float,
    source: Path,
    *,
    settings: Settings | None = None,
    kube: Kubectl | None = None,
    stop: threading.Event | None = None,
    context: Callable[[Path], str | None] = selinux_context,
) -> int:
    """The pod counterpart of ``upscale.render_one``, with the same exit statuses."""
    conn = ml.connect(db)
    jobs = upscale.plan_jobs(root, conn, upscale.load_failed(), upscale.load_priority())
    conn.close()
    job = next((candidate for candidate in jobs if candidate.key == str(source)), None)
    if job is None:
        return 0
    settings = settings or load_settings(root)
    if not upscale.has_room(root, job, min_free_gb):
        return ecu.REQUEUED
    job = upscale.place(root, job, min_free_gb) or job
    if upscale.needs_scratch(job) and not upscale.has_scratch_room(
        settings.work, job, completed_bytes=upscale.chunk_bytes(job)
    ):
        return ecu.REQUEUED
    settings.work.mkdir(parents=True, exist_ok=True)
    settings.output.mkdir(parents=True, exist_ok=True)
    problems = folder_problems(settings, context)
    if problems:
        print("render pod cannot use its folders: " + "; ".join(problems), file=sys.stderr)
        return upscale.GPU_UNAVAILABLE
    level = pod_level(settings, context)
    for needed in dict.fromkeys((job.source, job.frames_from)):
        label = context(needed)
        if label is not None and not pod_can_use(label, level):
            upscale.record_failure(
                source,
                f"the render pod cannot read {needed.name} ({label}); run: "
                f"chcon -t {POD_CACHE_TYPE} -l {level} on it, then request it again",
            )
            return 0

    kube = kube or Kubectl()
    if stop is None:
        stop = threading.Event()
        signal.signal(signal.SIGTERM, lambda _signum, _frame: stop.set())
        signal.signal(signal.SIGINT, lambda _signum, _frame: stop.set())
    # One writer: a pod left by a launcher that was killed must be gone first.
    if not kube.delete("-l", f"app={APP},role=render", timeout=60):
        return upscale.GPU_UNAVAILABLE

    requests = upscale.pending_requests(root, db)

    def tick() -> None:
        beat(settings)
        mirror_priority(settings, requests)

    manifest = job_manifest(
        f"render-{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}",
        settings,
        ["render-job"],
        {
            "CLOCKWORK_UPSCALE_JOB": upscale.job_to_spec(job, len(jobs)),
            "CLOCKWORK_UPSCALE_HEARTBEAT_FILE": str(settings.heartbeat),
        },
        level=level,
    )
    result = run_job(kube, manifest, stop, tick)
    if stop.is_set():
        return ecu.REQUEUED
    return exit_status(*result, record=lambda why: upscale.record_failure(source, why))


def selftest(
    image: str,
    *,
    settings: Settings | None = None,
    kube: Kubectl | None = None,
    stop: threading.Event | None = None,
) -> int:
    """Run the end-to-end checks inside a pod built like a render pod."""
    settings = settings or load_settings()
    problems = folder_problems(settings)
    if problems:
        print("FAIL " + "; ".join(problems))
        return 1
    manifest = job_manifest(
        f"selftest-{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}",
        settings,
        ["selftest"],
        {
            "CLOCKWORK_UPSCALE_DUTY": "1",
            "CLOCKWORK_UPSCALE_SELFTEST_LIBRARY": str(settings.root),
        },
        level=pod_level(settings),
        image=image,
        role="selftest",  # a launcher clearing old renders must not remove a running test
    )
    code, reason, _message = run_job(kube or Kubectl(), manifest, stop or threading.Event())
    if code == 0:
        return 0
    print(f"FAIL the test render did not succeed: {reason or 'no result'} (exit {code})")
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path)
    parser.add_argument("--db", type=Path, default=ml.CATALOG_DB)
    parser.add_argument("--min-free-gb", type=float, default=upscale.MIN_FREE_GB)
    sub = parser.add_subparsers(dest="command", required=True)
    render = sub.add_parser("render-one", help="render one catalogued video in a pod")
    render.add_argument("source", type=Path)
    sub.add_parser("check-folders", help="check the folders the pod mounts")
    volumes = sub.add_parser("volumes", help="print the PersistentVolumes for a node")
    volumes.add_argument("node")
    test = sub.add_parser("selftest", help="render a generated clip in a pod")
    test.add_argument("--image", default=IMAGE)
    args = parser.parse_args(argv)
    try:
        if args.command == "render-one":
            root = args.root or load_settings().root
            return render_one(root, args.db, args.min_free_gb, args.source)
        settings = load_settings(args.root)
        if args.command == "check-folders":
            problems = folder_problems(settings)
            print("\n".join(problems) if problems else "host folders ready")
            return 1 if problems else 0
        if args.command == "volumes":
            print(json.dumps(render_volumes(settings, args.node), indent=2))
            return 0
        return selftest(args.image, settings=settings)
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return upscale.GPU_UNAVAILABLE if args.command == "render-one" else 1


if __name__ == "__main__":
    raise SystemExit(main())

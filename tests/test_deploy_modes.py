"""deploy/deploy.sh: one setting chooses how the AI upscaler runs, and only k3s may touch a cluster.

Started from traction-control's scaffold_deployment_modes.py and adapted: the upscaler is a long-running
service that keeps running its queue on the host, with each render handed to a pod. The scripts run against
stub commands that record every call, so nothing here needs systemd, podman or a cluster.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
DEPLOY = REPO / "deploy" / "deploy.sh"
UNIT = "clockwork-upscale.service"
K3S_STEPS = ["prepare-host.sh", "build-image.sh", "apply.sh", "verify.sh"]
EXTRA_STUBS = ["handover.sh"]
SOURCES = [
    "web/upscale.py",
    "web/ecu.py",
    "web/media_library.py",
    "web/interpolate.py",
    "web/rife",
]
PREFIX = "CLOCKWORK_UPSCALE"
STATE_NAME = "clockwork-upscale"


def _stub(path: Path, log: Path, name: str, body: str = "") -> None:
    path.write_text(f'#!/usr/bin/env bash\necho "{name} $*" >> "{log}"\n{body}\n')
    path.chmod(0o755)


@pytest.fixture
def sandbox(tmp_path):
    """A PATH of recording stubs, a stub k3s directory, and private state and unit folders."""
    bin_dir, k3s, log = tmp_path / "bin", tmp_path / "k3s", tmp_path / "calls.log"
    bin_dir.mkdir()
    k3s.mkdir()
    for name, body in {
        "kubectl": "exit 99",
        "podman": "exit 99",
        "curl": "exit 22",
        "systemctl": 'case "$*" in *is-active*) echo inactive; exit 3 ;; *is-enabled*) echo disabled; exit 1 ;; esac',
    }.items():
        _stub(bin_dir / name, log, name, body)
    for step in [*K3S_STEPS, *EXTRA_STUBS]:
        _stub(k3s / step, log, step)
    shutil.copy(REPO / "deploy" / "k3s" / "env_value.py", k3s / "env_value.py")
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        f"{PREFIX}_K3S_DIR": str(k3s),
        f"{PREFIX}_DEPLOY_CONFIG": str(tmp_path / "deploy.local.env"),
        "XDG_STATE_HOME": str(tmp_path / "state"),
        # dev mode reads the queue: keep it away from the real catalog and library.
        "CLOCKWORK_MEDIA_DB": str(tmp_path / "catalog.sqlite"),
        "CLOCKWORK_WATCH_DIR": str(tmp_path / "watch"),
    }
    env.pop(f"{PREFIX}_DEPLOY_MODE", None)
    return env, log, tmp_path


def run(env, *args):
    return subprocess.run(
        ["bash", str(DEPLOY), *args], env=env, capture_output=True, text=True, timeout=60
    )


def calls(log: Path) -> list[str]:
    return log.read_text().splitlines() if log.exists() else []


def names(log: Path) -> list[str]:
    return [c.split()[0] for c in calls(log)]


def cluster_ready(tmp_path):
    """The registry answers and kubectl succeeds."""
    log = tmp_path / "calls.log"
    _stub(tmp_path / "bin" / "curl", log, "curl")
    _stub(tmp_path / "bin" / "kubectl", log, "kubectl")


def marker(tmp_path, value="k3s"):
    folder = tmp_path / "state" / STATE_NAME
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "deploy-mode").write_text(value + "\n")
    return folder / "deploy-mode"


def marker_path(tmp_path) -> Path:
    return tmp_path / "state" / STATE_NAME / "deploy-mode"


# ---- the contract every implementation meets ---------------------------------------------------------------


def test_the_default_mode_is_dev_so_a_fresh_checkout_needs_no_cluster(sandbox):
    env, _, _ = sandbox
    done = run(env, "mode")
    assert done.returncode == 0 and done.stdout.strip() == "dev (from default)"


def test_the_mode_comes_from_flag_then_environment_then_config_then_default(sandbox):
    env, _, tmp = sandbox
    config = tmp / "deploy.local.env"
    config.write_text(f'{PREFIX}_DEPLOY_MODE="host"\n')
    from_config = run(env, "mode").stdout
    # the quoted config value is read the way systemd would read it
    assert from_config.startswith("host (from ")
    assert str(config) in from_config
    assert (
        run({**env, f"{PREFIX}_DEPLOY_MODE": "k3s"}, "mode").stdout.strip()
        == "k3s (from environment)"
    )
    flagged = run({**env, f"{PREFIX}_DEPLOY_MODE": "k3s"}, "--mode", "dev", "mode")
    assert flagged.stdout.strip() == "dev (from --mode)"


def test_an_unknown_mode_is_an_error_not_a_silent_fallback(sandbox):
    env, _, tmp = sandbox
    done = run(env, "--mode", "docker", "mode")
    assert done.returncode == 2 and "unknown deployment mode" in done.stderr
    (tmp / "deploy.local.env").write_text(f"{PREFIX}_DEPLOY_MODE=cloud\n")
    done = run(env, "mode")
    assert done.returncode == 2 and str(tmp / "deploy.local.env") in done.stderr


def test_a_config_file_that_cannot_be_read_is_an_error_not_a_quiet_default(sandbox):
    env, _, tmp = sandbox
    config = tmp / "deploy.local.env"
    config.write_text(f"{PREFIX}_DEPLOY_MODE=host\n")
    config.chmod(0)
    if os.access(config, os.R_OK):  # running as root: permissions do not apply
        pytest.skip("cannot make the file unreadable")
    done = run(env, "mode")
    assert done.returncode != 0
    assert "dev (from default)" not in done.stdout


def test_a_missing_command_is_a_usage_error(sandbox):
    env, _, _ = sandbox
    assert run(env).returncode == 2


@pytest.mark.parametrize("command", ["mode", "status", "verify", "down"])
def test_dev_never_touches_kubectl_podman_or_systemd(sandbox, command):
    env, log, _ = sandbox
    run(env, "--mode", "dev", command)
    assert [n for n in names(log) if n in {"kubectl", "podman", "systemctl"}] == []


def test_k3s_refuses_without_kubectl_and_says_dev_and_host_do_not_need_it(sandbox):
    env, log, _ = sandbox
    done = run({**env, "KUBECTL": "definitely-not-installed"}, "--mode", "k3s", "up")
    assert done.returncode == 1
    assert (
        "k3s mode needs kubectl" in done.stderr and "dev and host modes need neither" in done.stderr
    )
    assert [n for n in names(log) if n in {"podman", "systemctl"} or n.endswith(".sh")] == []


def test_k3s_refuses_without_the_registry_and_changes_nothing(sandbox):
    env, log, tmp = sandbox
    done = run(env, "--mode", "k3s", "up")  # kubectl and podman exist (stubs); the curl stub fails
    assert done.returncode == 1 and "in-cluster registry" in done.stderr
    assert [n for n in names(log) if n.endswith(".sh") or n == "systemctl"] == []
    assert not marker_path(tmp).exists()


def test_k3s_down_is_host_up(sandbox):
    env, log, tmp = sandbox
    cluster_ready(tmp)
    marker(tmp)
    done = run(env, "--mode", "k3s", "down")
    assert done.returncode == 0, done.stderr
    assert not marker_path(tmp).exists()


def test_the_image_build_refuses_uncommitted_source_unless_told_otherwise(tmp_path):
    repo = tmp_path / "repo"
    (repo / "deploy" / "k3s").mkdir(parents=True)
    shutil.copy(
        REPO / "deploy" / "k3s" / "build-image.sh", repo / "deploy" / "k3s" / "build-image.sh"
    )
    (repo / "deploy" / "k3s" / "Containerfile").write_text("FROM scratch\n")
    for source in SOURCES:
        target = repo / source
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("x = 1\n")
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-qm", "init"], check=True)
    (repo / SOURCES[0]).write_text("x = 2\n")

    log = tmp_path / "calls.log"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _stub(bin_dir / "podman", log, "podman")
    crew = tmp_path / "crew" / "deploy" / "k3s"
    crew.mkdir(parents=True)
    _stub(crew / "push-image.sh", log, "push-image.sh")
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "CREW_CHIEF_DIR": str(tmp_path / "crew"),
    }
    script = repo / "deploy" / "k3s" / "build-image.sh"

    refused = subprocess.run(["bash", str(script)], env=env, capture_output=True, text=True)
    assert refused.returncode == 1 and "uncommitted changes" in refused.stderr
    assert "podman" not in names(log)

    allowed = subprocess.run(
        ["bash", str(script)], env={**env, "ALLOW_DIRTY": "1"}, capture_output=True, text=True
    )
    assert allowed.returncode == 0, allowed.stderr
    assert "podman" in names(log)


NVIDIA_KEY = "C95B321B61E88C1809C4F759DDCAE044F796ECB0"  # public fingerprint: gitleaks:allow


def run_gpu_setup(tmp_path, *args, fingerprint=NVIDIA_KEY):
    """Run the root script with every system command replaced; return the result and the recorded calls."""
    bin_dir, log = tmp_path / "bin", tmp_path / "calls.log"
    bin_dir.mkdir()
    repo = "[nvidia-container-toolkit]\\ngpgcheck=0\\n[experimental]\\ngpgcheck=0\\n"
    stubs = {
        "id": "echo 0",
        "curl": f'case "$*" in *.repo*) printf "{repo}" >"${{@: -1}}" ;; *) echo key >"${{@: -1}}" ;; esac',
        "gpg": f'printf "pub:-:\\nfpr:::::::::{fingerprint}:\\nsub:-:\\nfpr:::::::::0000:\\n"',
        "install": f'cp "$3" "{tmp_path / "installed.repo"}"',
        "nvidia-smi": "",
        "rpm": "",
        "dnf": "",
        "setsebool": "",
        "systemctl": "",
        "sleep": "",
    }
    for name, body in stubs.items():
        _stub(bin_dir / name, log, name, body)
    done = subprocess.run(
        ["bash", str(REPO / "deploy" / "k3s" / "enable-gpu-runtime.sh"), *args],
        env={**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"},
        capture_output=True,
        text=True,
    )
    return done, [name for name in names(log) if name not in ("id", "sleep")]


def test_the_nvidia_repository_is_installed_with_package_signature_checks_on(tmp_path):
    done, called = run_gpu_setup(tmp_path, "--repo-only")
    assert done.returncode == 0, done.stderr
    installed = (tmp_path / "installed.repo").read_text()
    assert installed.count("gpgcheck=1") == 2 and "gpgcheck=0" not in installed
    assert called == ["curl", "curl", "gpg", "rpm", "install"]


def test_an_unexpected_signing_key_changes_nothing(tmp_path):
    done, called = run_gpu_setup(tmp_path, fingerprint="1111")
    assert done.returncode == 1 and "unexpected signing key" in done.stderr
    assert not {"rpm", "install", "dnf", "setsebool", "systemctl"} & set(called)


def test_the_key_and_signature_checks_are_in_place_before_the_package_is_installed(tmp_path):
    _, called = run_gpu_setup(tmp_path)
    assert called.index("rpm") < called.index("install") < called.index("dnf")


def test_host_scripts_use_only_python_flags_that_exist_on_the_oldest_supported_python():
    # `python3 -P` is Python 3.11+; -I (isolated) exists everywhere and keeps the script directory off sys.path.
    # A line that runs inside the pod (kubectl exec, an image that pins its Python) may use -P.
    for path in (REPO / "deploy").rglob("*.sh"):
        for line in path.read_text().splitlines():
            if "python3 -P" in line:
                assert " exec " in line, f"{path.name}: {line.strip()}"


def test_every_deploy_script_is_executable():
    # A script written by a tool that does not set the mode made `k3s up` stop at the verify step with
    # "Permission denied".
    scripts = sorted((REPO / "deploy").rglob("*.sh"))
    assert scripts
    not_executable = [str(p.relative_to(REPO)) for p in scripts if not os.access(p, os.X_OK)]
    assert not_executable == []


def test_the_restore_trap_fires_for_failures_inside_functions():
    # Without `set -E` bash does not inherit an ERR trap into functions, so a failure inside a function skipped
    # the restore and left a service pointed at something that never came up.
    assert "set -eEuo pipefail" in DEPLOY.read_text()


def test_the_local_config_is_gitignored_and_the_example_and_docs_cover_every_mode(sandbox):
    env, _, _ = sandbox
    assert "config/deploy.local.env" in (REPO / ".gitignore").read_text()
    example = REPO / "config" / "deploy.example.env"
    done = run({**env, f"{PREFIX}_DEPLOY_CONFIG": str(example)}, "mode")
    assert done.returncode == 0 and done.stdout.startswith("dev (from ")
    docs = (REPO / "docs" / "deployment.md").read_text()
    for needle in (
        "`dev`",
        "`host`",
        "`k3s`",
        "Switching",
        "only the `k3s` mode needs a",
        "deploy/deploy.sh",
    ):
        assert needle in docs, needle
    assert "docs/deployment.md" in (REPO / "README.md").read_text()


# ---- the service stays the queue; only the renderer moves into a pod ---------------------------------------


def unit_not_installed(tmp_path):
    body = 'case "$*" in *" cat "*) exit 1 ;; *is-active*) echo inactive; exit 3 ;; esac'
    _stub(tmp_path / "bin" / "systemctl", tmp_path / "calls.log", "systemctl", body)


def test_host_up_enables_the_service_and_never_touches_kubectl_or_podman(sandbox):
    env, log, _ = sandbox
    done = run(env, "--mode", "host", "up")
    assert done.returncode == 0, done.stderr
    assert f"systemctl --user enable --now {UNIT}" in calls(log)
    assert [n for n in names(log) if n in {"kubectl", "podman"}] == []


@pytest.mark.parametrize("mode", ["host", "k3s"])
def test_up_without_the_unit_says_how_to_install_it_and_changes_nothing(sandbox, mode):
    env, log, tmp = sandbox
    cluster_ready(tmp)
    unit_not_installed(tmp)
    done = run(env, "--mode", mode, "up")
    assert done.returncode == 1 and "not installed" in done.stderr
    assert f"systemctl --user enable --now {UNIT}" not in calls(log)
    assert [n for n in names(log) if n.endswith(".sh")] == []


def test_host_down_disables_the_service(sandbox):
    env, log, _ = sandbox
    run(env, "--mode", "host", "down")
    assert f"systemctl --user disable --now {UNIT}" in calls(log)
    assert [n for n in names(log) if n in {"kubectl", "podman"}] == []


def test_leaving_k3s_removes_the_pod_renderer_before_the_service_is_enabled(sandbox):
    env, log, tmp = sandbox
    cluster_ready(tmp)
    marker_file = marker(tmp)
    done = run(env, "--mode", "host", "up")
    assert done.returncode == 0, done.stderr
    seen = calls(log)
    assert seen.index("handover.sh pod-off") < seen.index(f"systemctl --user enable --now {UNIT}")
    assert not marker_file.exists()


def test_leaving_k3s_without_kubectl_refuses(sandbox):
    env, log, tmp = sandbox
    marker_file = marker(tmp)
    done = run({**env, "KUBECTL": "definitely-not-installed"}, "--mode", "host", "up")
    assert done.returncode == 1 and "drop-in" in done.stderr
    assert f"systemctl --user enable --now {UNIT}" not in calls(log)
    assert marker_file.exists()


def test_k3s_up_runs_the_steps_in_order_and_hands_over_only_after_verify(sandbox):
    env, log, tmp = sandbox
    cluster_ready(tmp)
    done = run(env, "--mode", "k3s", "up")
    assert done.returncode == 0, done.stderr
    assert [n for n in names(log) if n.endswith(".sh") and n != "handover.sh"] == K3S_STEPS
    seen = calls(log)
    assert seen.index("verify.sh ") < seen.index("handover.sh pod-on")
    assert f"systemctl --user disable --now {UNIT}" not in seen
    assert marker_path(tmp).read_text().strip() == "k3s"


@pytest.mark.parametrize("failing", K3S_STEPS)
def test_a_failed_step_leaves_renders_on_the_host(sandbox, failing):
    env, log, tmp = sandbox
    cluster_ready(tmp)
    _stub(tmp / "k3s" / failing, log, failing, "exit 1")
    done = run(env, "--mode", "k3s", "up")
    assert done.returncode != 0
    assert "handover.sh pod-on" not in calls(log)
    assert not marker_path(tmp).exists()


def test_the_dropin_changes_only_the_environment():
    text = (REPO / "deploy" / "k3s" / "systemd" / "zz-k3s-run.conf").read_text()
    body = [line for line in text.splitlines() if line and not line.startswith(("#", "["))]
    assert {line.split("=", 1)[0] for line in body} == {"Environment"}
    assert any("CLOCKWORK_UPSCALE_RENDERER=" in line for line in body)


def _handover(tmp_path, shown: str, action: str):
    log = tmp_path / "calls.log"
    (tmp_path / "bin").mkdir(exist_ok=True)
    _stub(tmp_path / "bin" / "kubectl", log, "kubectl")
    _stub(
        tmp_path / "bin" / "systemctl",
        log,
        "systemctl",
        f'case "$*" in *" show "*) echo "{shown}" ;; esac',
    )
    env = {
        **os.environ,
        "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}",
        "XDG_CONFIG_HOME": str(tmp_path / "cfg"),
    }
    env.pop("KUBECTL", None)
    done = subprocess.run(
        ["bash", str(REPO / "deploy" / "k3s" / "handover.sh"), action],
        env=env,
        capture_output=True,
        text=True,
    )
    dropin = tmp_path / "cfg" / "systemd" / "user" / f"{UNIT}.d" / "zz-k3s-run.conf"
    return done, dropin, calls(log)


def test_handover_installs_the_dropin_restarts_and_removes_it_again(tmp_path):
    shown = f"CLOCKWORK_UPSCALE_RENDERER=/usr/bin/env bash {REPO}/deploy/k3s/run-job.sh"
    done, dropin, seen = _handover(tmp_path, shown, "pod-on")
    assert done.returncode == 0, done.stderr
    text = dropin.read_text()
    assert str(REPO / "deploy" / "k3s" / "run-job.sh") in text and "__" not in text
    assert f"systemctl --user try-restart {UNIT}" in seen

    done, dropin, seen = _handover(tmp_path, shown, "pod-off")
    assert done.returncode == 0, done.stderr
    assert not dropin.exists()
    assert any("delete job -l app=clockwork-upscale" in call for call in seen)


def test_handover_undoes_the_dropin_when_the_unit_does_not_pick_it_up(tmp_path):
    done, dropin, seen = _handover(tmp_path, "CLOCKWORK_WATCH_DIR=/somewhere", "pod-on")
    assert done.returncode == 1 and "did not pick up" in done.stderr
    assert not dropin.exists()
    assert f"systemctl --user try-restart {UNIT}" not in seen


def test_verify_says_nothing_was_verified_without_the_namespace(tmp_path):
    kubectl = tmp_path / "kubectl"
    _stub(kubectl, tmp_path / "calls.log", "kubectl", "exit 1")
    done = subprocess.run(
        ["bash", str(REPO / "deploy" / "k3s" / "verify.sh")],
        env={**os.environ, "KUBECTL": str(kubectl)},
        capture_output=True,
        text=True,
    )
    assert done.returncode == 2 and "nothing was verified" in done.stderr


def test_the_image_holds_exactly_the_sources_the_dirty_check_guards():
    build = (REPO / "deploy" / "k3s" / "build-image.sh").read_text()
    assert f"SOURCES=({' '.join(SOURCES)})" in build


def test_the_pod_namespace_is_restricted_and_has_no_network():
    manifests = REPO / "deploy" / "k3s" / "manifests"
    assert "enforce: restricted" in (manifests / "00-namespace.yaml").read_text()
    policy = (manifests / "30-network-policy.yaml").read_text()
    assert "egressDeny" in policy and "ingressDeny" in policy


@pytest.mark.parametrize(
    ("process", "accepted"),
    [
        ("clockwork/upscale-venv/bin/python", True),
        ("/home/someone/.local/share/clockwork/upscale-venv/bin/python", False),
    ],
)
def test_the_arbiter_setting_must_match_the_process_in_the_pod(tmp_path, process, accepted):
    config = tmp_path / "ecu.toml"
    config.write_text(f'[[consumers]]\nname = "clockwork-upscale"\nprocess = "{process}"\n')
    done = subprocess.run(
        [sys.executable, "-I", str(REPO / "deploy" / "k3s" / "check_ecu_config.py"), str(config)],
        capture_output=True,
        text=True,
    )
    assert (done.returncode == 0) is accepted, done.stderr

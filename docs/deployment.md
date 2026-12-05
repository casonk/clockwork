# Deployment modes: the AI upscaler

The upscaler (`web/upscale.py`) runs three ways. You choose with one setting, and **only the `k3s` mode needs a
cluster**. This covers the upscaler only; the web app and the other jobs are installed with Clockwork.

| Mode | What it is | Needs |
|---|---|---|
| `dev` (default) | one video rendered in the foreground, no systemd, no cluster | the upscaler venv and an NVIDIA GPU |
| `host` | the `clockwork-upscale` user service renders in its own venv | systemd, the venv, the GPU |
| `k3s` | the same service runs the queue; each render runs in a GPU pod | K3s, podman, kubectl, the in-cluster registry, the NVIDIA container runtime |

## Choose a mode

```bash
deploy/deploy.sh mode                  # print the mode in effect and where it came from
deploy/deploy.sh up                    # run it in that mode
deploy/deploy.sh status | verify | down
```

The mode is read from, first match wins:

1. `--mode dev|host|k3s` on the command line
2. `CLOCKWORK_UPSCALE_DEPLOY_MODE` in the environment
3. `CLOCKWORK_UPSCALE_DEPLOY_MODE` in `config/deploy.local.env` (copy `config/deploy.example.env`; it is gitignored)
4. `dev`

An unknown value, or a config file that cannot be read, is an error, never a silent fallback.

## What stays on the host in `k3s` mode

The `clockwork-upscale` service is unchanged apart from one environment variable. It still plans the queue, takes
the ECU lease, honors the pause and playback files, and answers the web app's start and stop buttons. A drop-in
sets `CLOCKWORK_UPSCALE_RENDERER` to `deploy/k3s/run-job.sh`, so instead of a `render-one` child process the
service starts `web/upscale_pod.py`, which creates one Job per render, copies its log into the journal and returns
the same exit statuses.

| The pod gets | The pod does not get |
|---|---|
| the library, read-only except `.upscaled/` | the catalog, the repository, `config/` |
| the model weights, read-only | any network, in or out |
| the overflow folder, when `CLOCKWORK_UPSCALE_OVERFLOW_DIR` is set (nothing else on its disk) | |
| the clockwork cache folder (status, pause files, chunks) | a Kubernetes API token, any capability, any secret |
| the GPU, through the `nvidia` runtime class | |

The pod runs as the folder owner's uid at the library's SELinux level. All paths are the same inside and outside,
because the library points at chunk folders with symlinks. The launcher touches a heartbeat file; a pod whose
launcher disappeared stops itself within a minute, and the next launcher removes any old Job before starting one.

## First switch to `k3s`

1. Install the GPU runtime once (needs root; run it yourself with the full path):
   `sudo <repo>/deploy/k3s/enable-gpu-runtime.sh`. It installs NVIDIA's container toolkit, turns on the SELinux
   boolean `container_use_devices` (this applies to all containers) and restarts K3s. NVIDIA's repository file
   leaves package signature checks off; the script turns them on and accepts only NVIDIA's key by fingerprint.
   On a machine set up before that, `--repo-only` applies just this part.
2. In the ECU's `config.toml` (under `~/.config/` in the ECU's own directory), set the `clockwork-upscale`
   consumer's `process = "clockwork/upscale-venv/bin/python"`, which matches the host venv and the pod.
3. From the repository's main checkout (the drop-in records that path), with the changes committed:
   `deploy/deploy.sh --mode k3s up`.

`up` stops at the first failed step and leaves renders on the host. Its steps are `prepare-host.sh` (checks the
above; labels `~/.cache/clockwork` for containers, undo with `restorecon -RF ~/.cache/clockwork`),
`build-image.sh`, `apply.sh`, and `verify.sh`, which checks the namespace, policy and volumes and then renders a
generated clip in a pod. That test render also confirms that the library is read-only, the network is closed, NVENC
works and both temperature sensors are readable. Only then is the service switched.

The image is several GiB (PyTorch with CUDA). The in-cluster registry keeps old layers until it is garbage
collected.

## Switching

| From | To | Command |
|---|---|---|
| dev | host | `deploy/deploy.sh --mode host up` |
| host | k3s | `deploy/deploy.sh --mode k3s up` |
| k3s | host | `deploy/deploy.sh --mode host up` |

`--mode k3s down` is the same as `--mode host up`. Switching restarts the service if it is running; the render in
progress resumes from its saved chunks. A marker in `~/.local/state/clockwork-upscale/` records which mode last held
the work.

## Keeping the image current

traction-control's `k3s_image_refresh.py` rebuilds the image when the base image, a Debian package (ffmpeg, for
example) or a Python package (PyTorch) has a newer version. It tests the candidate with
`deploy/k3s/verify-image.sh` before promoting it. The host venv used by `dev` and `host` is still updated by hand.

## For contributors without K3s

- `pytest` needs no cluster: the deployment tests run the scripts against stub commands.
- Nothing under `deploy/k3s/` runs unless you select the `k3s` mode.
- The contract is traction-control's `docs/deployment-modes.md`; check with its
  `scripts/check_deployment_modes.py --repo .`.

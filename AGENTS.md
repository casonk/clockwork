# AGENTS.md — clockwork

## Purpose

`clockwork` is the shared scheduling repo for the portfolio. It owns the
declarative scheduler abstraction used to render or install:

- user-level `systemd` service + timer units
- system-level `systemd` service + timer units
- user-level macOS launchd LaunchAgent plists
- cron example snippets derived from the same job definitions

Keep the repository focused on scheduler description, rendering, and install
guidance. Workload logic stays in the downstream repo that actually runs the
job.

## Repository Layout

- `src/clockwork/manifest.py`: TOML manifest loading and validation
- `src/clockwork/model.py`: scheduler dataclasses and invariants
- `src/clockwork/render.py`: cron, `systemd`, and launchd rendering helpers
- `src/clockwork/cli.py`: CLI entry point for render/install flows
- `web/app.py`: Flask web UI for browsing, enabling, and disabling jobs
- `web/code_triage.py`: auto-sorts a To Code item with a blank group or repo: classifies the repository with a System One decision model and takes the group from it (stdlib client, thresholded, `unknown` when unsure)
- `web/watch_log.py`: the library viewer's watch log (`config/watch-log.jsonl`, gitignored) and the To Watch badges built from it
- `deploy/`: deployment modes for the AI upscaler only (`deploy/deploy.sh`, `docs/deployment.md`;
  contract in traction-control `docs/deployment-modes.md`). In `k3s` mode `web/upscale_pod.py`, run
  on the host by the unchanged service, creates one GPU Job per render
- `web/placeholders.py`: placeholder Home cards (`config/placeholders.json`, gitignored). The Themes
  page registers one and adds a To Code item. They are portal content, not theme-layer labels, and
  they stay out of the published services menu until the page exists.
- `web/access.py`: the read-only `/access` page over the state file of `../wiring-harness` access watch (`CLOCKWORK_ACCESS_STATE`); readable names can be set in `CLOCKWORK_ACCESS_LABELS` (JSON, identity substring to name)
- `web/semantic_search.py`: the `/search` page, `/search/item` viewer and `/api/search[/item]`; runs the read-only `intake search --json` command (`CLOCKWORK_INTAKE_COMMAND` or `[paths] intake_command`), keeps no data of its own
- `web/site_chrome.py`: builds and publishes `nav.json` and `chrome.js` for the shared top
  bar other services load from `/_portfolio/` (menus mirror `_site_nav.html`; a test checks
  the two agree)
- `web/templates/`: Jinja2 templates for the web UI. Pages include `_theme_head.html` and
  style only with the system theme tokens (`var(--surface)`, never a literal colour);
  `web/static/portfolio-theme.{css,js}` are vendored from traction-control
  (`themes/`, `docs/system-theme.md`) and refreshed with its
  `scripts/render_portfolio_theme.py --install web/static`. The top bar's rotator is
  `data-theme-cycle` in `_site_nav.html`.
- `examples/`: portable manifest templates using `%h/git/...` for systemd unit fields
  and `$HOME/git/...` for cron commands. `%h` is the systemd home-directory specifier
  and works natively in `WorkingDirectory`, `ExecStart`, and `Environment=` directives.
  If your portfolio is not at `~/git/`, copy the manifest to a sibling `*.local.toml`
  file and substitute the real paths. `*.local.toml` files are gitignored and never committed.
- `config/downstream-repos.toml`: known repos with scheduler patterns targeted
  for `clockwork` migration
- `config/sudoers/clockwork-web`: sudoers drop-in granting the web app least-privilege elevation for system-scope jobs
- `config/scripts/clockwork-system-install`: wrapper script used by sudo to invoke clockwork with the correct Python environment as root
- `tests/`: unit coverage for manifest loading, rendering, and install helpers

## Setup And Commands

Recommended repo-root workflow:

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -e .[dev]
pytest -q
```

Useful commands:

```bash
clockwork render --manifest examples/archility/archility-weekly.toml --target systemd-user
clockwork install --manifest examples/example-scheduler/monthly-controller.toml --target cron --output /tmp/example-scheduler.crontab
clockwork render --manifest examples/clockwork/clockwork-web.local.toml --target launchd-user
```

## Operating Rules

1. Keep scheduler output deterministic. Manifest input should fully explain the
   rendered unit or cron text.
2. Do not move repo-specific env bootstrapping, notification hooks, or domain
   workflow logic into `clockwork` unless they are truly shared scheduler
   concerns.
3. The CLI renders and writes files; the web UI manages live scheduler state via
   `systemctl` on Linux and the current GUI user's `launchctl` domain on macOS.
   macOS system-scope operations must fail closed.
4. When a downstream repo's scheduler pattern changes, update its example
   manifest or migration note here in the same change.
5. Run repo-appropriate validation after schema or renderer changes.
6. System-scope jobs require the sudoers drop-in and wrapper script to be
   installed.  See `config/sudoers/clockwork-web` and
   `config/scripts/clockwork-system-install`.
7. mTLS provisioning, Caddy config, and DNS setup live in `../wiring-harness`.
   Run `sudo python3 ../wiring-harness/scripts/setup_caddy.py --provision` after
   a fresh install to restore the full Caddy/mTLS stack.

## Portfolio References

Portfolio-wide standards live in `./util-repos/traction-control` from the
portfolio root.

Shared implementation repos available portfolio-wide are:

- `./util-repos/archility` for architecture toolchain bootstrap/rendering and
  architecture-documentation drift checks
- `./util-repos/auto-pass` for KeePassXC-backed password management
- `./util-repos/nordility` for VPN switching
- `./util-repos/shock-relay` for external messaging
- `./util-repos/short-circuit` for WireGuard VPN setup and configuration
- `./util-repos/snowbridge` for SMB-based file sharing
- `./util-repos/dyno-lab` for shared test fixtures and helpers
- `./util-repos/clockwork` for shared cron and `systemd` scheduling

When another repo needs portable scheduler rendering or install guidance,
prefer integrating with `clockwork` instead of adding another repo-local unit
template or cron snippet generator.

## Sudo Boundary

Agents will never be able to run `sudo` commands in this environment. If a task requires elevated system changes, make the repo edits and run the validation that can be done without `sudo`, then give the user the exact command(s) to run.

Always require the user to run those commands instead of retrying `sudo`; do not claim a sudo-backed live change was applied until the user shares the result.

## Working Tree Safety

This checkout often holds uncommitted work that is not yours. A Claude Code hook
(`.claude/settings.json` -> `scripts/guard_destructive_git.py`) blocks `git apply` without
`--cached`/`--check`, `reset --hard`, `checkout -- <path>`, `restore`, `clean -f` and `stash`
while the target repository has uncommitted changes. Build changes on a copy or in a
`git worktree` instead (see `LESSONSLEARNED.md`). Run `scripts/install-git-hooks.sh` once per
clone so commits and pushes run the same checks as CI.

## Local CI Verification

Run before every push:

```bash
pre-commit run --all-files
pytest -q
```

Do not push changes that have not passed all checks locally.

## Agent Memory

Use `./LESSONSLEARNED.md` as the tracked durable lessons file for this repo.
Use `./CHATHISTORY.md` as the local-only handoff file for this repo.

- `LESSONSLEARNED.md` is tracked and should capture reusable lessons only.
- `CHATHISTORY.md` is gitignored and must not be committed.
- Read `LESSONSLEARNED.md` and `CHATHISTORY.md` after `AGENTS.md` when resuming
  work.

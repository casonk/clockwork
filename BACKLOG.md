# BACKLOG.md

Portfolio backlog for this repository. Pending items are candidates for execution —
manually or via crew-chief. Entries sourced from archility audit are tagged
`[archility:YYYY-MM-DD]`; manual entries use `[manual:YYYY-MM-DD]`.

The archility weekly job populates this file automatically via `archility audit --write-backlog`.
To execute a backlog item with crew-chief: `crew-chief agent "Work on item: <item text>"`.
Mark items `[x]` when complete and move them to Done.

## Pending

- [ ] [manual:2026-12-05] **Cache 4K upscales again after the storage upgrade.** Background 4K renders are off:
  with read-ahead caching their caches were about 93% of each video, about 4.7 TiB for 703 titles, against about
  1.5 TiB free above the floor. Once there is room (or 4K renders much faster), set
  `CLOCKWORK_UPSCALE_BACKGROUND_4K=1` and re-measure the sizes. Blocked on new storage. Files: `web/upscale.py`,
  `config/upscale.env.local`. **Requires human:** buy and install more storage, then enable 4K caching.
- [ ] [manual:2026-12-04] **Speed up 1080p and 4K frame-rate renders.** A 40 s clip took 282 s to render at 1080p60
  at full duty (about 8.5 fps), against 55 in-between frames per second for the network alone. Frames are decoded,
  generated, copied back and encoded largely in turn, and the temperature guard pauses on top. Measure the cooling
  share, then try writing to the encoder from its own thread. File: `web/upscale.py`.
  Update 2026-12-23: frames are now written from their own thread, and each render logs its cooling time.
  Not yet timed on the GPU. **Requires human:** after deploying, render a 40 s clip at 1080p60 on the idle GPU and compare with 282 s.
- [x] [codecov:2026-11-18] **Raise patch coverage on PR #221: 94.1176% patched, 2 changed lines have no test coverage.** Files: web/media_library.py (2 missing, 91.66%). Add tests for the uncovered lines. (codecov-pr:221, https://github.com/casonk/clockwork/pull/221#issuecomment-6970009577) Done 2026-12-23: covered the invalid provider-year fallback while preserving the fuzzy title suggestion.
- [x] [codecov:2026-11-17] **Raise patch coverage on PR #218: 71.8391% patched, 49 changed lines have no test coverage.** Files: web/upscale.py (48 missing, 70.55%), web/library_pages.py (1 missing, 90.9%). Add tests for the uncovered lines. (codecov-pr:218, https://github.com/casonk/clockwork/pull/218#issuecomment-6931729597) Done 2026-12-23: added regressions for staging cleanup, scratch accounting, join interruption, and idle playback paths; later tests already cover the remaining live behavior.
- [ ] [manual:2026-11-11] **Apple Music playlist sync** — Apple Music is link-only today. A
  `MusicKit` adapter in `web/providers.py` (`accounts`/`playlists`/`entries` and
  `create_playlist`/`add` against `api.music.apple.com/v1/me/library`, then `BROWSE`/`WRITE` in
  its capabilities) needs an Apple Developer Program membership for the developer token and an
  Apple Music subscription for the user token, which is re-issued about every six months. Blocked
  until there is a subscription. Apple TV stays link-only (no public watchlist or Up Next API).
  **Requires human:** an Apple Developer Program membership and an Apple Music subscription (both paid).

- [ ] [manual:2026-11-04] **Complete Tradility UI federation** — after the
  standalone Tradility web service is installed and verified, set
  `CLOCKWORK_TRADILITY_WEB_URL` for the Clockwork service, preserve optional To
  Invest/finances provider contracts, and remove Clockwork's duplicated
  Tradility template and domain routes.
  Update 2026-11-05: until then the legacy `/to-tradility` page carries the Live
  control and live cards (#162) and `/api/tradility-quotes` forwards to the
  standalone app; To Invest links each ticker to its card, and
  `CLOCKWORK_TRADILITY_CARD_URL` (a `{ticker}` template) points those links at the
  standalone service once it is federated. Remove all of this with the template.
  Checked 2026-12-23: `tradility-web.service` is running. **Requires human:** set the URL on the live Clockwork
  service, verify the standalone app covers `/to-tradility`, and approve removing that page and its routes.
- [ ] [manual:2026-10-15] **Ask GitHub Support to purge pre-rewrite commits** — this
  repository's published history was rewritten (most recently on 2026-10-15,
  to remove per-commit AI attribution trailers). GitHub keeps serving the old
  commits to anyone with a hash, and through the read-only `refs/pull/*` refs
  of earlier pull requests, until Support garbage-collects them. The request
  is filed once for the whole portfolio from traction-control's backlog; mark
  this done when an old hash returns 404 here. Never push an old clone's
  history back.
  **Requires human:** file the request with GitHub Support from the owner's account.

- [ ] [manual:2026-11-11] **Re-sync every local clone after the 2026-11-11 history rewrite.** The
  attribution trailers were stripped from `main` and from all branches in this repository and in
  auto-pass, which changed commit hashes. Before pushing anything from an existing clone:
  1. Commit or stash uncommitted work (the Spotify provider work is in this state).
  2. `git fetch origin`, then rebase each local branch onto its `origin/` counterpart
     (`git rebase --onto origin/<branch> <old-tip> <branch>`), or for a branch with nothing local to
     keep, reset it to `origin/<branch>`. Local `main` can then fast-forward to `origin/main`.
  3. Do the same in worktrees, such as the one for `feat/instrument-identity`, and in auto-pass
     (its remote is SSH; fetch from your own shell).
  4. Never push an old clone's history back, since that restores the trailers.
  Mark this done when `git log --all` in each clone shows no assistant co-author or session lines.
  Checked 2026-12-23 on this machine: `main` matches `origin/main`, the listed worktree is gone and the auto-pass
  clone shows no such lines. Three Copilot co-author lines remain on `origin/main` itself (commits ee9f7bc,
  3092320 and 71f53a3), so no re-sync can clear them. **Requires human:** decide whether to rewrite history again
  to strip them (or accept them), and re-sync any clones on other machines.

## In Progress

## Done

- [x] [codecov:2026-12-24] **Raise patch coverage on PR #301: 93.2039% patched, 14 changed lines have no test coverage.** (codecov-pr:301, https://github.com/casonk/clockwork/pull/301#issuecomment-8001017290) Done 2026-12-24: cross-service copy, render writer and stall-record edge cases.
- [x] [codecov:2026-12-26] **Raise patch coverage on PR #314: 89.2857% patched, 9 changed lines have no test coverage.** Files: web/access.py (9 missing, 88.88%). Add tests for the uncovered lines. (codecov-pr:314, https://github.com/casonk/clockwork/pull/314#issuecomment-8095826735) Done 2026-12-26: covered state-path defaults, peer-name fallbacks, and malformed-label recovery; Codecov now reports every modified coverable line covered.
- [x] [codecov:2026-12-26] **Raise patch coverage on PR #316: 78.0645% patched, 34 changed lines have no test coverage.** Files: web/files_browser.py (27 missing, 80.14%), web/semantic_search.py (7 missing, 58.82%). Add tests for the uncovered lines. (codecov-pr:316, https://github.com/casonk/clockwork/pull/316#issuecomment-8096142352) Done 2026-12-26: covered sanitized folder listings and file links in the flat web-service import mode; Codecov had already improved to 98.06% with 3 lines missing before this repair.

- [x] [codecov:2026-12-23] **Raise patch coverage on PR #293: 86.5385% patched, 7 changed lines have no test coverage.** Files: web/app.py (4 missing, 86.66%), web/home_cards.py (3 missing, 85.71%). Add tests for the uncovered lines. (codecov-pr:293, https://github.com/casonk/clockwork/pull/293#issuecomment-7996230093) Done 2026-12-24: all 7 lines covered (refused and failed stars, failed top-bar publish).
- [x] [manual:2026-11-11] **Cross-service playlist copy with a preview** — copying is limited to
  one service (Spotify to Spotify, YouTube account to YouTube account). Copying between services
  needs title and artist matching, so build it as a preview the user approves before anything is
  added; never add a guessed match silently.
  Done 2026-12-23: the copy previews name matches and adds only picked ones. Not tried against the live services.

- [x] [manual:2026-12-01] **Cope with GitHub macOS runners that are never assigned.** On PR #263 an iPad
  Simulator job and both macOS install checks ended after about 15 minutes with "The job was not
  acquired by Runner of type hosted even after multiple attempts", without running a step; GitHub
  cited macOS arm64 capacity. Each needed a manual re-run, and other macOS jobs queued for several
  minutes. Options: re-run such jobs automatically, run the macOS jobs less often, or register a
  self-hosted Mac runner (weigh its risk first: this repository is public). Files:
  `.github/workflows/safari.yml`, `.github/workflows/ci.yml`, `docs/safari-testing.md`.
  Done 2026-12-23: `rerun-unassigned.yml` re-runs such jobs. It can first act once it is on `main`; it has not yet met a real unassigned job.

- [x] [manual:2026-11-29] **Notice when the AI upscaler stops making progress.** Renders gave up at their first check for about two weeks while the service stayed active and nothing alerted. Report when repeated renders save no new chunk, and show it on the library manage page. Done 2026-12-23: five or more attempts saving nothing over six hours warn in the journal and on Library → Manage.

- [x] [codecov:2026-11-19] **Raise patch coverage on PR #227: 96% patched, 2 changed lines have no test coverage.** Files: web/youtube_api.py (2 missing, 94.87%). Add tests for the uncovered lines. (codecov-pr:227, https://github.com/casonk/clockwork/pull/227#issuecomment-7014552715) Done 2026-12-23.

- [x] [codecov:2026-11-19] **Raise patch coverage on PR #226: 90.1409% patched, 7 changed lines have no test coverage.** Files: web/app.py (5 missing, 90.9%), web/library_pages.py (2 missing, 75%). Add tests for the uncovered lines. (codecov-pr:226, https://github.com/casonk/clockwork/pull/226#issuecomment-7014507269) Done 2026-12-23.

- [x] [codecov:2026-11-20] **Raise patch coverage on PR #234: 57.1429% patched, 3 changed lines have no test coverage.** Files: web/app.py (2 missing, 0%), web/status_helpers.py (1 missing, 66.66%). Add tests for the uncovered lines. (codecov-pr:234, https://github.com/casonk/clockwork/pull/234#issuecomment-7048929628) Done 2026-12-23.

- [x] [codecov:2026-11-25] **Raise patch coverage on PR #239: 88.4615% patched, 15 changed lines have no test coverage.** Files: web/system_units.py (9 missing, 86.76%), web/app.py (6 missing, 90.32%). Add tests for the uncovered lines. (codecov-pr:239, https://github.com/casonk/clockwork/pull/239#issuecomment-7152377709) Done 2026-12-23: only the Python 3.10 `tomli` fallback stays uncovered (3.11 is now the floor).

- [x] [codecov:2026-11-25] **Raise patch coverage on PR #243: 85% patched, 3 changed lines have no test coverage.** Files: web/app.py (3 missing, 85%). Add tests for the uncovered lines. (codecov-pr:243, https://github.com/casonk/clockwork/pull/243#issuecomment-7155560694) Done 2026-12-23.

- [x] [codecov:2026-12-05] **Raise patch coverage on PR #270: 55.3505% patched, 242 changed lines have no test coverage.** Files: web/upscale.py (100 missing, 60%), web/rife/ifnet_v4_25.py (91 missing, 0%), web/interpolate.py (32 missing, 57.89%), web/library_pages.py (10 missing, 88.37%), web/rife/warplayer.py (9 missing, 0%). Add tests for the uncovered lines. (codecov-pr:270, https://github.com/casonk/clockwork/pull/270#issuecomment-7428494074) Done 2026-12-23: the render, request and `Interpolator` paths are covered with fake torch and ffmpeg; the vendored RIFE files are tested where PyTorch is installed (3 passed on CPU) and left out of Codecov, as they already are from lint.

- [x] [codecov:2026-12-20] **Raise patch coverage on PR #281: 92.1053% patched, 6 changed lines have no test coverage.** Files: web/semantic_search.py (5 missing, 93.05%), web/app.py (1 missing, 66.66%). Add tests for the uncovered lines. (codecov-pr:281, https://github.com/casonk/clockwork/pull/281#issuecomment-7882204390) Done 2026-12-23: all 6 lines covered.

- [x] [manual:2026-12-23] **Upload build artifacts from CI.** The `build` job keeps the wheel and sdist for 14 days.
- [x] [manual:2026-12-23] **Run CI jobs only when relevant files change.** Jobs are skipped when a change cannot affect them (rules in `ci.yml`).
- [x] [manual:2026-11-11] **Strip AI-attribution trailers added after the 2026-10-15 rewrite** — closed
  2026-12-23: no such trailer on any branch of `origin`.

- [x] [manual:2026-11-05] **Fix the failing `tests/test_site_chrome.py` test** — fixed by #191, which
  keeps the developer's rendered themes out of the publish test.

- [x] [bug-sweep:2026-12-06] **Validate automatic upscaler retry delays.** Delays must be finite,
  above 0 and at most a year; otherwise the worker refuses to start and the web app still imports.

- [x] [bug-sweep:2026-12-05] **High — escape paths in trimmed ffconcat files used for late seeks.**
  `web/streaming.py:103-130` writes each absolute chunk path inside single quotes without
  escaping embedded apostrophes. A synthetic render under an `O'Brien` directory reproduced
  the failure: `ffprobe` parsed the generated path as `OBrien` and could not open the chunk,
  so late seeking into an in-progress render fails for affected library titles. Add a single
  ffconcat-path escaping helper and a regression test whose parent directory contains an
  apostrophe before relying on the trimmed-list optimization.
- [x] [bug-sweep:2026-12-05] **Medium — reconcile completed overflow renders when their
  library titles are deleted.** `web/upscale.py:471-499` cleans only manifest-bearing chunk
  directories, while `web/upscale.py:1362-1374` stores completed overflow outputs as sibling
  `.mkv` files and exposes them through library symlinks. Deleting a title therefore leaves
  its completed overflow file consuming the second disk indefinitely. Add a catalog-aware,
  symlink-safe orphan sweep plus a test proving that an unreferenced completed render is
  removed without touching live outputs or an unavailable overflow mount.
  Fixed 2026-12-05.

- [x] [manual:2026-11-30] **Keep episode links from dying when Magneto moves their source** —
  done 2026-11-30: each applied library sync removes dead links, then links or files the real
  episode.

- [x] [manual:2026-11-16] **Enable the series-filing job and torrent-dir access** — done
  2026-11-30: the job was scanning the unused default folder; its local manifest now sets
  `CLOCKWORK_TORRENT_DIRS` to Magneto's download folder, which needs no extra group.

- [x] [manual:2026-11-29] **Switch the AI upscaler to K3s on this machine.** Switched 2026-11-29. A render completed in a pod, and a pause lease, playback (simulated signal) and the stop command each ended a running render pod; `nvidia-smi` showed the pod's process under the venv path the ECU consumer matches.

- [x] [manual:2026-11-05] **Finances daily series** — a Month-end/Daily toggle on
  `/finances`; daily Schwab balances are rebuilt from order history and anchored to
  statements, with source, raw and adjustment per point. (#157)
- [x] [manual:2026-11-05] **To Invest industries and target ranking** — Sectors and
  Industries cards computed from holdings and the classification CSV (crypto is its own
  industry under Financials), a Grouped / Holding % / Target rank order, and up/down
  arrows to rank cards. (#158)
- [x] [manual:2026-11-05] **Cascading targets** — targets are one tree that sums to 100%;
  a ticker edit rolls up, an industry or sector edit rescales what is beneath it, and
  typed values hold across tiers (impossible combinations are refused). (#159, #160)
- [x] [manual:2026-11-05] **Live Tradility page and To Invest links** — live prices,
  indicators and detail cards on `/to-tradility`, and a link from each To Invest ticker
  to its Tradility card. (#162, #164)

- [x] [manual:2026-11-01] **Let shopping AI recategorize existing items** —
  preserve the safe missing-only action and add an explicit confirmed scope
  that can reconsider every item and replace an existing type label.

- [x] [manual:2026-11-01] **Unify Tradility's manual refresh flow** — replace
  Reload and Run refresh with one Update market data action that follows the
  systemd job, shows elapsed progress, detects the new artifact through a
  lightweight version endpoint, and reloads the view automatically.

- [x] [manual:2026-11-01] **Show qualitative Tradility profiles** — add sourced
  company/fund names, descriptions, classifications, headquarters, websites,
  exchange, employees, entity type, and freshness to exact-ticker details
  without bloating the stock-card collection response.

- [x] [manual:2026-10-31] **Add Tradility stock performance details** — make
  cards open on-demand multi-year charts, period returns, 52-week range,
  transparent technical ratings, indicators, and source/freshness context.

- [x] [manual:2026-10-26] **Add the To Code portfolio backlog list** — group
  items by repository family and repository, require explicit family selection,
  and link the local list from Home and the Lists menu.

- [x] [manual:2026-10-19] **AI upscaler: let the GPU really rest, and make renders resumable** — chunked rendering: chunks of whole 6 s streaming segments (~60 s of GPU work each) with the NVENC session closed between them, so rests reach P8 (~20 W) instead of P2 (~120 W). Manifest-based resume locates the next frame by content (timestamp seeks were off by ±1 frame depending on the container), the audio is encoded once at the join, and renders in progress stream from their finished chunks. ECU pause-file requests now stop cleanly after a saved chunk and resume after the lease.

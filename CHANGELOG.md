# Changelog

## Unreleased

- Long hostnames on Home cards wrap at the dots on narrow screens instead of running off the card, and the Remote
  Desktop buttons no longer cut off their labels.
- The Safari workflow no longer runs on pull requests; start it by hand. Hosted macOS runners were often never
  assigned.
- Pages are wider on desktop: one shared content width of 90rem (was 70rem), set in `web/static/site-nav.css`.
- `/access` shows who has connected to this host, recent alerts and recent failures, read from wiring-harness
  access watch.
- New `/files` page: browse this machine, choose which folders `/search` indexes (through `intake library`) and open
  photos, videos and documents, with thumbnails. In intake's writable folders it can upload, create folders, rename,
  move and trash (restorable, never a permanent delete). `/search` gains a Photos & files source.
- Web pages use the portfolio's one content width (70rem), so pages line up with each other on desktop.
- Subtitles taken from inside a video are kept after the first extraction, and the player asks again when
  they fail to load.
- Changing between converted qualities in the library player keeps what is already downloaded; the new
  quality starts where the read-ahead ends.
- The library player shows how far it has read ahead, the download speed against what the video needs and
  dropped frames, and names the cause when it is buffering. It now reads up to three minutes ahead.
- The machine load page lists queued and running `ecu submit` jobs with their priority.
- `/to-tradility` has Tradility's current page: the new indicators, session VWAP, the read-only option chain,
  replacing an open Schwab order, dollar-sized ladder rungs and cancelling a whole ladder. Clockwork forwards the
  new reads and `batch/cancel` to the trader service, which still enforces the policy and the typed phrase.
- Every state-changing `/api/tradility-*` request now needs the CSRF token, as in the standalone application; a
  same-origin header alone is refused.

- Playlists can be copied between Spotify and YouTube: matches are found by name and shown in a preview, and
  only the ones you pick are added.

- Upscale and frame-rate renders write to the encoder from a separate thread, and log the time spent cooling.
  The speed effect is not yet measured.

- CI re-runs, twice at most, a run whose only failures are jobs GitHub never assigned a runner.

- The AI upscaler reports a stall (journal warning and a notice on Library → Manage) when five or more render
  attempts in a row save nothing over six hours or longer.

- The phone top bar uses short names: Find for Search and Sys for System, beside Ops.
- CI uploads the wheel and sdist (kept 14 days) when the packaged files change.

- Home cards have a star. Starred cards are listed in a new **Pins** menu in the top bar, which replaces the
  "Pinned" section of the Apps menu. Registry `top_bar = true` entries are the pins until you change one; your
  stars are saved in the ignored `config/home-cards.json`.
### Changed
- CI: jobs are skipped when a change cannot affect them (rules in `ci.yml`).

- A bad `CLOCKWORK_UPSCALE_RETRY_DELAYS` (not a number, not finite, zero, negative or over a year) now stops the
  upscaler at start with a message naming the setting, instead of breaking the web app's import, stranding failed
  renders or retrying them at once.
- The top bar replaces the 29-row Services dropdown with three focused menus: System for Clockwork controls,
  Operations for monitoring and remote administration, and Apps for user-facing and infrastructure services such as
  Magneto. The shared bar injected into other services uses the same grouping, including a six-item mobile layout.
- Completed rows on list pages now start minimized. Expanding or collapsing either Completed or Open is remembered for
  the rest of the browser tab, including across action-triggered reloads.
- Checking an item on a grouped list moves it into Completed (or back to Open) immediately, and a list tab left in the
  background re-syncs item statuses when you return, so playback-completed To Watch items no longer look stale.
- The Search viewer labels a mail body saved locally as such (intake now keeps full mail bodies in its index, so a message opens quickly and stays readable in full after it leaves the mailbox).

- Search: sort results by best match, newest, oldest or source (kept in the address, so Back keeps it), and read a result without leaving the site. A result's title opens `/search/item`, which shows a scan's OCR text, translation and details, or a mail's headers and its full body read from the mailbox (read-only, never marks it read; mail that has left the mailbox shows its saved excerpt and says so). Text is shown as plain text only. Needs `intake show`.

- Removing a Watch, Read, or Listen item while its download search is expanded now removes the attached results panel
  too, instead of leaving results behind without their collapse control.
- Torrent search now recovers a long movie or show title with one misspelled word by trying a narrowly relaxed query
  and retaining only results whose parsed title remains strongly similar to the full title.
- Search results link to their source: mail opens its Gmail conversation, a scan opens in File Browser (https links only).
- Add a **Search** page (`/search`) with a tab of its own in the top bar, between Media and Services, and a card on Home: one query over indexed mail and OCR'd receipts, letters and documents by meaning, with a mail/scans filter, a hide-mail-that-left-the-mailbox switch and the stored text under each hit. Clockwork keeps no mail, scans or vectors: each query runs the read-only `intake search --json` command named by `CLOCKWORK_INTAKE_COMMAND` or `[paths] intake_command` in `config/integrations.local.toml` (a one-time setup; the page says when it is missing). The query is one argument after `--`, input is validated, queries run one at a time, and only the fields the page shows are passed on.

- Failed renders are retried automatically after 15 minutes, 1 hour, 6 hours and 24 hours; the player page says when.
- Renders in progress under folders with an apostrophe play again.
- Renders on the overflow disk whose title was deleted or renamed are removed after a week.
- The upscaler can overflow onto a second disk (`CLOCKWORK_UPSCALE_OVERFLOW_DIR`) once the library disk is at its free-space floor, with its own floor.
- Playing a render in progress no longer fails partway in: seeking starts at the right chunk instead of reading every chunk before it.
- Background upscaling caches only the start of each video, sized from how fast it can be rendered while watched. 4K renders are made only on request.
- Picking a half-made version in the player asks for the rest, which renders beside the stream (needs the GPU lease arbiter with `ecu run --coexist`). Playback runs the whole video: the original, scaled to match, stands in where the render has not caught up.
- The upscaler resumes only renders that saved something first: empty chunk folders no longer count as interrupted and no longer jump the queue.
- A render waiting for its GPU lease now escalates in the ECU's queue (one level per 2 hours, up to `normal`), with its age carried across requeues. Needs a the GPU lease arbiter with `ecu run --escalate-after`; older ones are used as before.
- The library player has a **Frame rate** menu that streams any version at 15 fps, and gets motion-interpolated (RIFE) versions from the AI upscaler's queue: 60 fps for every video in the background, 120 fps (up to 1080p) only when selected. The queue now runs by title priority, animation last, and the player page shows each title's priority and a viewing recommendation. **Upgrade note:** put `flownet_v4.25.pkl` beside the other model weights (see README); in K3s mode rebuild and apply the image.
- Grocery, shopping, and shared personal-list toggle/delete controls now reconcile the canonical JSON response in
  place instead of navigating and rebuilding the whole page; grocery favorites use the same path. A safe synthetic
  nonce endpoint lets Tachometer measure request-to-visible-state latency without touching owner lists.
- The watch-library organize/catalog timer runs every 2 minutes (was 5).
- Scan more often: the watch-library organize/catalog timer runs every 5 minutes (was 30) and the Magneto
  notify/filing timer every minute (was 5), so a finished download shows up in the library sooner.
- Adding or removing a Home placeholder in the Themes editor now reconciles the returned canonical placeholder list in
  place instead of delaying and reloading the entire page, preserving unsaved theme edits.
- Tradility's Sectors and Industries view lists dividend payments that still have no ticker and the tickers left out of actual performance. The page is synced from Tradility.
- The web UI refuses a placeholder or short (under 32 characters) `CLOCKWORK_WEB_SECRET` and signs sessions with a random key instead. **Upgrade note:** put a long random value in `~/.config/clockwork/clockwork-web.env` to keep sessions across restarts.
- Choosing **Off** in the library player's Subtitles menu now sticks in Safari, even before the video has started.
- When the library player moves to the next episode, **Download** and the file details now describe that episode, and your subtitle choice (including Off) carries over.
- The library player's **Fullscreen** button keeps working after autoplay moves to the next episode.
- The iPad Simulator Safari tests wait longer for Safari to connect, and the step that records the system caption menu (windowed and fullscreen) taps the screen directly and never fails the run.
- Automatic list lookups have a `jp` store region (Amazon.co.jp, Rakuten, Yahoo! Shopping, Yodobashi; LOHACO for groceries; Japanese JustWatch and Apple Music). `us` stays the default: set `CLOCKWORK_LOOKUP_REGION`, or use **Lookup region** on a list page for one browser.
- The library sync removes dead episode links, left behind when Magneto or the organizer moves a linked download, so the episode can be filed again.
- Safari tests for the library player: `scripts/safari-test.sh` runs them in emulated WebKit on Linux, and a `Safari` workflow runs them in desktop Safari and the iPad Simulator on macOS (`docs/safari-testing.md`).
- A finished movie removed from Transmission before Magneto moved it no longer stays out of the library. The `clockwork-series-filing` job now moves videos Transmission no longer lists from the torrent folder into the library root, and its manifest names that folder (without it the job scanned the unused default and always reported nothing to do).
- The library player has a **Subtitles** menu beside Fullscreen. Safari misplaces its own caption menu in that fullscreen view, leaving it unclickable.
- Wanted Shopping items, needed Groceries, unwatched movies and unlistened music now look online automatically as their rows approach the viewport. A paced, cached web-search adapter keeps only approved provider domains, and stable provider searches remain available when result parsing is blocked. Lookups are read-only and never mark, link or rewrite a list item.
- The AI upscaler ignores a render request that nothing would render (a deleted or finished video, a stray path). Such an entry at the front of the list made every background render give up at its first check. Tests no longer write to the checkout's request and failure lists.
- `deploy/k3s/enable-gpu-runtime.sh` turns on package signature checks for NVIDIA's repository, whose own file leaves them off, and trusts its key only by fingerprint. `--repo-only` fixes an existing install.
- The AI upscaler can run each render in a K3s GPU pod: `deploy/deploy.sh --mode k3s up` after a one-time root step for the NVIDIA runtime (`docs/deployment.md`). The queue, ECU lease, pause files and web start/stop stay on the host service. The pod has no network, a read-only library apart from `.upscaled/`, and is switched in only after a test render in a pod passes.
- The background upscaler acknowledges a GPU lease pause while playback is active. It used to ignore the request until playback ended, so a scheduled GPU job that started during a stream failed after 180 seconds.
- To Code is readable on a phone: each title gets its own line with larger controls below it, and the search box spans the width.
- Shopping has a **Wanted only** filter, and To Code an **Open only** filter.
- Shopping **Categorize missing** now gives each unsorted item both a category and a subcategory, offers your own subcategories plus `Personal Care`, and lists every change. **Recategorize all** changes only the subcategory of already sorted items.
- Groceries has a **Needed only** filter that hides everything already stocked, and it stays on while you tick items off.
- Groceries **Categorize** now gives each unsorted item both a category and a subcategory. A subcategory that only repeats the category name ("General" in General) counts as unsorted, `Household` and `Personal Care` are new subcategories, and the result message lists every change.
- `GET /api/update-rate` reports the index page's effective update rate (shown on tachometer's latency page). `CLOCKWORK_STATUS_MAX_STALE=0` no longer starts the keep-warm thread, which only refreshed a cache that was never served.
- The index page's status freshness is configurable per service: `CLOCKWORK_STATUS_TTL`, `CLOCKWORK_STATUS_MAX_STALE` and `CLOCKWORK_STATUS_KEEPWARM` (seconds, defaults 5 / 60 / 30, `0` allowed). See the README.
- Every page render re-parsed the wiring-harness registry (two `tomlkit` parses, ~50 ms) for the nav menus and portal cards; it is now re-read only when the registry file changes.
- A background thread keeps the index page's unit statuses at most ~30 s old, so a page load (and the latency probe) does not wait for `systemctl`. Idle until the first page load.
- The index page no longer re-parses every manifest or runs ~60 `systemctl show` calls per load: manifests are re-read only when their mtime or size changes, unit statuses come from one `systemctl show` per scope (read in parallel), and the answer is reused for 5 s and served stale for up to 60 s while a background thread refreshes it. Any write (POST) drops the cache so the page never shows the state from before your own click. Index load: ~0.9 s to ~15-30 ms warm, ~0.35 s cold.
- Add Restart buttons for system-scope units on the Grandmaster Clock page (`config/system-units.toml`: the PIN gate and Auto Pass web), through a sudoers rule that allows exactly `systemctl restart` for each listed unit; critical units need their name typed. Add a per-repo Deploy button that fast-forwards a checkout on a clean `main` to `origin/main` and restarts its running user apps, never the web UI itself. Both are audited. Re-install `config/sudoers/clockwork-web` to enable the restart rules.
- Read the unit statuses for the index page concurrently (eight at a time) instead of one `systemctl show` after another: with about 70 units the page took ~2.0 s and now takes ~0.3 s. Result order and per-unit behaviour are unchanged.
- Add the `tachometer-service-latency` example manifest: a five-minute timer that probes each service's connect and reply latency (see tachometer `service-latency`).
- The windshield Playwright rotation timer now runs daily (was weekly) so security patches and refreshed base images are picked up within a day; it only rebuilds when something changed.
- Watch, Read, and Listen libraries now offer Delete controls for visible media. Deletion requires two clicks within four seconds (the first changes the button to an explicit confirmation); Watch can remove individual files or a whole title, while Read/Listen can remove files or folders. Read/Listen refuse recursive deletion when a folder contains hidden, linked, special, or unsupported content that the page did not show.
- `/to-tradility` now serves Tradility's own page template with `embedded=True`, so the page is changed once, in the Tradility repository. `scripts/sync_tradility_template.py` copies it into `web/templates/to-tradility.html` (`--check` reports drift) and a test fails when the copy differs from a sibling Tradility checkout. The page gains Tradility's newer fixes it had missed.
- Pace arXiv and YouTube. arXiv reading-source lookups are three seconds apart whatever the title. YouTube calls are spaced 0.25 s apart per account, and an account that answers 429, 503 or a quota 403 is paused until its `Retry-After` (60 s by default, at most an hour) while the sync carries on with the next account.
- Pace TVmaze: calls are spaced 0.5 s apart, and after a 429 or 503 the host is left alone until its `Retry-After` (30 s by default, at most 5 min), so opening the shows folder no longer hammers the API into a run of blank cards.
- Add the `windshield-playwright-rotate` example manifest: a weekly timer that rotates new Playwright releases (and the Node LTS) into windshield's Playwright container after verifying them.
- Browser smoke tests can run in windshield's pinned Playwright container: set `WINDSHIELD_PLAYWRIGHT_WS` (use `WINDSHIELD_CONTAINER_NETWORK=host` for tests that serve pages on loopback). Without it nothing changes; the Tradility and Finances UI smoke tests share `tests/browser_support.py` for the choice.
- Add suggestion-only fuzzy title matching. To Watch shows a muted "≈ Title?" link beside entries that are not in the library but look like one that is (typos, `Se7en`/`Seven`), and an empty Library text search offers "Did you mean…" buttons. Suggestions never mark an entry as found, never count toward the library total, and never feed the already-in-library download check; a person has to open or click them to confirm.
- To Watch now matches library titles regardless of word spacing, so an entry typed as "space balls" is found as the library's "Spaceballs (1987)", and the already-in-library duplicate check sees it too.
- AI-upscale working chunks now live on NVMe scratch while canonical sources
  and finished renders remain on the HDD. Scratch has its own free-space floor
  and cleanup, and browser heartbeats pause background rendering during direct
  play as well as HLS playback.
- AI upscaling no longer blames videos for an unusable GPU. After an NVIDIA update left the
  userspace libraries newer than the loaded kernel module, every render failed instantly with a CUDA
  initialisation error and 510 videos were tagged "last attempt failed". That error now pauses the
  queue (status "gpu-unavailable", retried after 1 minute, doubling to at most 1 hour, reset by a successful render) and records nothing against the video;
  failures it caused earlier are forgiven when the job next starts.
- The library player now resumes where playback stopped. Each episode's position is saved in the
  browser every few seconds and on pause or page close, restored after a crash or reload ("Resuming
  at 12:34"), and cleared once the episode is 90% watched.
- Completed downloads are no longer stranded when their torrent leaves Transmission. **File
  completed episodes** now also reads the torrent directories on disk (not only Transmission's live
  list), and Magneto being down no longer blocks it. A new `scripts/file_completed_series.py` and
  `examples/clockwork/series-filing.toml` job (every 10 minutes) link finished episodes into show
  folders that already exist, never creating new ones.
- Listening now offers all time, 2-year, 1-year, 6-month, 90-day, 30-day and 7-day views. Its
  selected-window timeline is a calendar-aligned line graph (daily, weekly, or monthly as the range
  grows), zero-fills inactive periods, and uses the listening tracker's complete private daily history instead
  of the former 24-month display slice. Date inputs add a custom timeline range without requiring a
  new summary export; overlapping year ticks expand to month-and-year labels.
- Spotify's To Listen playlist browser now separates playlists you own from playlists you follow.
  Each Spotify track or episode has a direct YouTube search link plus an opt-in **Top YouTube
  matches** lookup. The lookup returns at most three read-only candidates from a connected YouTube
  account, is briefly cached, and never saves, links, copies, or queues a suggested video.
- TV library pages retain watched badges and resume position after episodes are
  filed into canonical show/season folders, show both the last watched and next
  episode, and expose watched state while browsing a season directory.
- Show organization now merges later seasons into an existing show instead of
  leaving duplicate top-level release folders. Missing-episode guides can search
  a whole season, and TV release search supplements torrents-csv with APIBay/The
  Pirate Bay while merging duplicate info hashes.
- Restore `examples/crew-chief/listener-service.toml` (it had been renamed `.retired`): the host listener is now one of crew-chief's three deployment modes (`dev`, `host`, `k3s`), not a retired service. Its header says how it relates to the K3s mode.
- Retire the host crew-chief listener manifest, now that the listener runs in the K3s cluster: `examples/crew-chief/listener-service.toml` becomes `listener-service.toml.retired`, which Clockwork does not read. The file's header lists the steps to restore it.
- Registry services owned by `./util-repos/crew-chief` (the cluster's Hubble UI) show in the Monitoring group on Home and in the top navigation instead of an unlisted Other group.
- `examples/crew-chief/prometheus-ui-service.toml`: keeps the K3s cluster's Prometheus reachable at `http://127.0.0.1:9190` as a user service (a localhost-only `kubectl port-forward` that restarts with the cluster). Port 9190 avoids Cockpit on 9090.
- `examples/crew-chief/hubble-ui-service.toml`: keeps the K3s cluster's Hubble UI reachable at `http://127.0.0.1:8195` as a user service (a localhost-only `kubectl port-forward` that restarts when the cluster or pod does). Port 8195 avoids Auto Pass (8081), Guacamole (8090, 8091) and Cockpit (9090).
- The library player notices a redeploy. The web service stamps each start with a build id (`GET /api/build`); the player checks it every five minutes and when the tab returns to the foreground, and shows a Reload banner when it is newer. It never reloads by itself, so playback is not interrupted, and the banner says to reload when the episode ends if one is playing. This closes the gap where an autoplay tab kept running the script it first loaded. The check is a shared partial (`_build_watch.html`) other long-lived pages can include.
- One-command Spotify setup. `scripts/setup_spotify.sh` authorizes, creates or adopts the private To Listen playlist, restarts the web service and checks it is up. With `SPOTIFY_APP_CONFIG` set it reuses that Spotify app (client ID and registered loopback redirect read from its config), so nothing needs registering or typing. The client secret is now optional: PKCE grants have none, and refresh then sends the client ID in the body instead of Basic auth.
- Apple TV links on To Watch. `tv.apple.com` movie, show, season and episode links are parsed and canonicalised (an episode keeps its `showId`), saved through the generic `POST /<page>/link-provider/apple-tv`, and shown as a 🍎 link on the item. Link-only: Apple publishes no watchlist or Up Next API, so nothing is synced.
- Provider framework (`web/providers.py`). Spotify and YouTube sit behind one `Provider` interface (`link`, `browse`, `write` capabilities) that the playlist browser and copy flow now use, and Apple Music is added as a link-only provider: `music.apple.com` album, song, playlist, artist, music video, station and podcast links are parsed and canonicalised, shown with a 🍎 link on To Listen items, and saved through the generic `POST /<page>/link-provider/<provider id>`. Apple Music playlist sync is left for a MusicKit adapter and Apple TV for later.
- To Listen links to Spotify. An item takes a track, album, artist, playlist, episode or show link (🎵, also on the add form), and **↔ Sync Spotify** keeps a private Spotify **To Listen** playlist in step: playlist tracks and episodes are imported by Spotify URI, and active linked tracks and episodes are pushed (albums and the rest are link-only). Additive both ways, no title guessing, nothing deleted. **＋ Spotify List** creates or adopts the playlist. `scripts/authorize_spotify.py --write` stores an owner-only grant; uses the February 2026 endpoints (`/me/playlists`, `/playlists/{id}/items`), and a refused write is reported rather than hidden.
- Watch history. The To Watch badge matches library folders and torrent names to list titles (release tags, years and a leading article are ignored), the library shows the badge on each card and sorts by *Recently watched*, and a title page marks watched episodes and offers *Continue*. The player now reports each autoplayed episode, and the stream route logs a view as a fallback when a stream runs to its end without a report (`source: stream`).
- Guardrails. Grandmaster Clock: critical apps (default `pit-box-guacd` and `pit-box-guacamole`, the remote-desktop path; `CLOCKWORK_GRANDMASTER_CRITICAL` changes the list) need their name typed to be disabled or restarted and are skipped by bulk changes; bulk changes show a dry-run list to confirm first, run one change at a time, and are spaced 10 seconds apart; every change, including Home card changes, is written to the owner-only `config/grandmaster-audit.jsonl` (capped, newest 15 shown on the page, `GET /api/grandmaster/audit`). Git hooks: `scripts/install-git-hooks.sh` installs the pre-commit hooks and a pre-push stage that repeats them on what is pushed and then runs `pytest`. Agent safety: `scripts/guard_destructive_git.py`, wired in `.claude/settings.json`, blocks git commands that rewrite a working tree holding uncommitted changes. `test_site_chrome` no longer depends on the developer's own rendered themes.
- To Eat (`/to-eat`, `/api/eat`): a list of restaurants to try, with Restaurants, Cafes, Bars and Takeout lists, a been/to-try toggle, optional cuisine and place notes, and a 📍 button that opens the name in a map search. Stored in the gitignored `config/to-eat.json` (`CLOCKWORK_EAT_LIST_FILE`). In the Lists menu and on Home.
- Grandmaster Clock also controls the Home page. A Home page cards section lists every Home card by group and can hide or show any of them (Home only; a hidden service stays in the Services menu and keeps running), remove link and placeholder cards, and add link cards (name, icon, group, and an `http(s)` address or a `/path`; `javascript:`, protocol-relative and credential-bearing URLs are refused). The choices are stored in the gitignored `config/home-cards.json` (`CLOCKWORK_HOME_CARDS_FILE`). Until a list has been saved the hidden set is still `CLOCKWORK_HOME_HIDE_SERVICES` (default `tradility-web`). New endpoints: `GET /api/grandmaster/home` and `POST /api/grandmaster/home/{hide,links,remove}`.
- Grandmaster Clock (`/grandmaster`, `/api/grandmaster`): one page to enable, disable and restart the portfolio's long-running apps (services with no timer or cron, not one-shots), grouped by repository with live running, failed, stopped and disabled states, per-app and per-repository buttons, and an activity log. It reuses the scheduler page's enable, disable and restart paths, so state and system-scope sudo behave the same. The running web UI is protected from disable and restart, bulk Restart only touches apps that are running, and bulk actions skip the web UI. In the Services menu and on Home.
- Public metadata lookups are paced: Wikidata stays about a second apart and TMDB about a third of a second apart, with a little jitter. A 429 or 503 pauses that provider for at least 15 minutes, or for the Retry-After it sent (up to six hours). The pause is stored in the catalog, the sync keeps filing, and the next run waits it out. A paused lookup is left unchecked so it is tried again after the pause.
- Finished show downloads are registered in the library while Transmission is still seeding them. The sync links episode files into `shows/Title (Year)/Season NN/` and leaves the torrent data where it is. `magneto-notify` and `clockwork-media-library` also re-arm after a user-manager restart or a skipped run (`OnStartupSec` and `OnUnitInactiveSec`), so a completed pack is moved into the watch folder instead of sitting in the download directory until the timer happens to be restarted.
- The To Watch, To Read, To Listen, and To Invest page header no longer repeats Home and Clockwork. That bar links to the list's own top-level categories.
- To Watch and To Listen can synchronize dedicated private YouTube playlists across multiple Google accounts through owner-only OAuth grants. Sync is additive in both directions: remote videos are imported by stable YouTube ID, and active local rows with an explicit YouTube URL are pushed to every healthy configured account without title guessing or duplicate insertion. Local categories and completion state remain authoritative, one failed account does not block the others, removals are never mirrored, exact-title collisions are left unresolved, and OAuth tokens and playlist IDs stay out of git. An explicit broader OAuth opt-in adds narrowly implemented exact-name private playlist lookup/creation and playlist-item insertion; Clockwork exposes no YouTube update or delete operation. Each list page also links to its private playlists with a ▶ Playlist button per account.
- Clockwork can federate its Tradility menu route to Tradility's own standalone web application with `CLOCKWORK_TRADILITY_WEB_URL`. With no URL configured, the existing in-process page remains as a migration fallback; Clockwork no longer needs to be the permanent owner of Tradility's domain UI.
- Tradility shows a broker order in Position and orders as soon as its confirmation succeeds, marked "awaiting broker sync" and de-duplicated by its broker order ID, instead of discarding the confirmation response and immediately replacing the view with the older scheduled order export. Indicator buttons now wrap within the controls when their weak/strong tags make the row wider, preventing horizontal page overflow on phones.
- Tradility Accounts panel lists bank accounts (checking, savings, money market) from the finance pipeline's bank statements: balance, statement date, and that period's money in, money out and interest, with a flag once a statement is over 45 days old, and their total in the panel heading. They are kept apart from the investment totals and order previews.
- Tradility indicator settings. A Settings panel next to the indicator buttons chooses what each indicator measures, kept in this browser: RSI period (7, 14, 21) and its oversold and overbought bands; VWAP window (10, 20, 50) and how far from VWAP counts as decisive; the Trend pair of averages (20/50 up to 200/300) and its decisive gap; and which groups of fundamental rules count (valuation, profitability, growth, balance sheet, short interest) and how many must agree. The buttons, legend, card labels and badges follow the chosen windows, and the weak/normal/strong strength still weights each one. Needs the `indicator_variants` windows the analysis now writes (Tradility #46).
- Auto Pass web example (`examples/auto-pass/web-service.toml`, loopback port 8081) and an Infrastructure card with a key icon for the `auto-pass-web` registry entry on Home.
- Tradility: indicators have a strength. Each indicator button (RSI, VWAP, Trend, Fundamentals) cycles off → weak → normal → strong → off (the last one on skips off) and shows it as a tag. Weak counts half in the joint buy probability; strong counts double and speaks only on a decisive reading (RSI at or past 30/70, price 3% from VWAP, a 5% gap between the 50- and 200-day averages, or fundamentals with at least half the rules agreeing); normal is unchanged. Cards list each indicator's strength beside its read.
- Tradility: a Fundamentals · Schwab card in each company's detail (the reported figures and the buy/neutral/sell rule behind each, with its threshold on hover), and a Fundamentals indicator button that joins RSI, VWAP and trend in the card colouring and the joint buy probability. Funds and ETFs show figures without rules.
- Tradility on a phone, the real cause: each stack of detail cards sized itself to its widest card (the orders table and order form), so everything above Technical market rating was wider than the screen and ran off it. The stack's column is now `minmax(0, 1fr)` and cards can shrink; the page no longer clips what overflows. Measured at 390px wide: a card was 527px before and is 360px now.
- Tradility on a phone: opening a card no longer zooms the page. The detail column could be stretched past the screen by the wide orders tables (the browser then zoomed out the layout), and form fields under 16px made iOS zoom in on focus. On narrow screens the column is `minmax(0, 1fr)`, tables scroll inside themselves, fields are 16px, buttons are taller to tap, and text size adjustment is pinned.

- A Fidelity ticket has a **Stage on Fidelity** button when the trading policy allows driving Fidelity's website (`[fidelity] automation`): the service fills in Fidelity's own ticket in its browser, presses Fidelity's Preview and checks what it shows (symbol, action, quantity, price, type, duration, account) against the order, listing each check. In `stage` mode that is all; in `submit` mode a **Place order at Fidelity** button then presses the final button once, after the usual confirmation (button or typed phrase). Routes `POST /api/tradility-trade/fidelity-stage` and `fidelity-submit`.
- Fidelity accounts are in the order form, assisted. Fidelity has no order API for individuals, so choosing a Fidelity account changes Preview into **Prepare Fidelity ticket**: the order is checked against your trading policy and Fidelity's own rules and laid out in Fidelity's fields (with the position impact from the latest statement and its date), with a Copy ticket button and a link to Fidelity's trade page. Nothing is sent from here: you submit it on Fidelity, then press "I placed it at Fidelity" to record it as an open order so it shows in your orders, impact and targets. `POST /api/tradility-trade/fidelity-ticket` forwards to the trader service.
- Fix an average entry that was far too low. A position held in several accounts divided the cost of the accounts that report one by every share, so a lot with no cost on record (a Schwab line in a statement) dragged the average down: VWO showed $36.16 instead of about $48.75. The average is now the cost of the lots whose cost is known over the shares in those lots, and when the trader service is running Schwab's own live quantity and average price replace the statement lot, which completes it. If some shares still have no cost on record the position says how many shares the average covers and the chart labels the line "(partial)".
- The Tradility stock detail view now fills the window below the top bar instead of a centred 980px card that covered it, so the bar and its theme, font and size controls stay available and keep the detail in step with the theme. The chart grows with the window. A new ⧉ button opens the detail in its own resizable browser window (the same page in a detail-only mode with the top bar, `?ticker=X&window=1`); the theme follows because windows of the site share it, and closing it closes the window. Also fixes the share bars, whose track needed `display: block` to have a height.
- Bars for the numbers. A horizontal share bar shows what you hold against the To Invest target: the filled bar is what you hold now, a lighter segment is the change an order makes (hatched when it shrinks the holding) and an ink tick marks the target, so a bar with a target reads as progress to it. They appear on each stock card, large on the target card (including the effect of all open orders), in the "If this fills" column for each open order, under the order preview's target line and in the share columns of the preview and the where-you-hold tables. They use theme colours only, carry the exact figures in a tooltip and an `aria-label`, and the text and tables remain.
- Each open order in the Position and orders card now shows what it would do to the holding: an "If this fills" column gives the share of the portfolio it would leave you at and how far that is below or above your To Invest target (for example "→ 0.52% · 0.88% below target 1.40%"), and a line under the table gives the result if every open order fills. It uses the same base as To Invest, so the numbers match the cards.
- Tradility is integrated with To Invest. Each stock card shows the ticker's target allocation next to what you hold now ("Target 0.70% · now 0.30%", blue when below target, red when above); a new sort puts the furthest-below-target holdings first. The detail view has a To Invest target card with the category, the target (and, for a basket category, its share of the basket), the current allocation, how far below or above you are and roughly what that is in dollars, with a box to set or clear the target or, for a ticker not on the list, to add it to a category. The order preview adds a line saying where the order moves the holding against its target. Backed by `GET /api/tradility-targets` and `POST /api/tradility-targets/<ticker>`.
- Fix the account list showing "$0 to trade": it now shows what each account can spend on new stock orders (Schwab's projected stock buying power) and the warning before a preview compares against that. The preview and the Position and orders card now show where a stock is held, account by account, with shares, value and share of each account (the chosen account before and after the order, plus any statement-only institution such as Fidelity with its date).
- The order form is clearer about money. The position impact names its rows: this account, all live accounts (Schwab and Binance.US, read now) and, when the holdings export has them, institutions known only from statements such as Fidelity, with the statement date. The Accounts panel lists those statement-only institutions with an "as of" date and the header total separates live from statement values. The account list shows what each account can spend, and a buy that costs more than the chosen account has available gets a warning before you preview it.
- The order preview shows how the order changes your position: shares, dollar value and share of the account and of everything you own (all Schwab accounts plus Binance.US), before and after, with the cash and buying power left. When the trading policy sets `confirmation = "button"` the preview has a Place order button that ships the previewed order instead of a typed phrase (the preview is still single-use and expires in two minutes); cancellations always keep their typed phrase.
- The generated cron commands in `bug-sweep-agentic`, `ci-repair-agentic` and `template-consolidation-agentic` used systemd's `%h`, but a `%` in a crontab line means newline, so the job would have run a truncated command. They use `$HOME`, and a test now fails if any example's cron command contains an unescaped `%`.
- The Tradility order form has template buttons: buy 1, 2, 4 and 8% under the live mark and sell 1, 2, 4 and 8% over it (or the ones your trading policy defines under `[[templates]]`, optionally with a duration and hours). A template sets the side, a limit order and the price from the mark and focuses the quantity; it never sends anything, so you still preview and type the confirmation.
- Manifests can now reproduce a unit that runs several commands or carries log metadata: `exec_start_then` (further `ExecStart=` lines for a oneshot service, refused by launchd and Task Scheduler until their override sets one command), `documentation` (`Documentation=` on the service and timer) and `syslog_identifier` (`SyslogIdentifier=`). `session-control-prune` now renders its two commands as the installed unit has them, not as one `sh -c`.
- Register the remaining public jobs that were installed but not listed: `github-ci-email-monitor`, `job-guard-notify`, `portfolio-purge`, `repository-description-sync-weekly`, `crew-chief-benchmark-weekly`, `intake-newsletter`, `session-control-prune`, `tachometer-bench`, `tachometer-host-sampler` and `weekly-blog-agentic`, so the Schedule page lists them. Each manifest was built from the installed unit; on a machine without `~/git`, keep a `*.local.toml` twin with the real paths, because Enable reinstalls the unit from the manifest. Their generated cron commands use `$HOME`, not `%h` (a `%` in a crontab line means newline); the older siblings still carry `%h`.
- The Tradility order form covers every Schwab duration (Day, GTC, Fill or kill, Immediate or cancel, End of week, End of month, Next end of month) and session (Regular, Extended, Pre-market only, After-hours only), so DAY, DAY EXT, GTC and GTC EXT are all there. Choices that Schwab would refuse are greyed out as you pick: a market order is regular hours and day, fill or kill or immediate or cancel; extended, pre-market and after-hours orders are limit orders that are day or GTC. The preview and confirmation show the duration and hours.
- The Tradility order form has Duration (GTC or Day) and Trading hours (Regular or Extended) for Schwab orders, starting from the policy's `[defaults] time_in_force` and `session`. Extended hours (Schwab's pre-market-through-after-hours session) take limit orders only, so choosing a market order switches back to regular hours. The preview shows both.
- Register traction-control's daily GitHub Actions check (`actions-switch-check`) as `examples/traction-control/actions-switch-check.toml`, so it appears in the Schedule page and can be enabled or disabled there. Like its siblings it carries `after=`, so it renders for systemd and cron but not launchd.
- The Accounts panel lists deposits, withdrawals and transfers over the past year (Schwab cash movements and Binance.US deposits and withdrawals, internal journals hidden unless you tick the box) with totals in and out, read through the trader service (`GET /api/tradility-transfers`). When Binance.US withdrawals are enabled in the trading policy the panel also offers a withdrawal form: choose one of the policy's destinations, enter an amount, preview, and type the exact phrase to send. Addresses are never typed in the page and are shown only by their last six characters. Schwab transfers are history only (its API has no money movement).
- A crypto ticker's order card says why there is no order form when Binance.US trading is not enabled (it needs a separate trade-enabled key and `binance = true` in the trading policy) instead of failing at preview.
- Tradility shows your account details. An Accounts panel above the grid lists each Schwab account (margin or cash, margin eligible, total value, cash, cash available to trade, buying power, available funds, day-trading buying power, margin balance, equity, positions, and flags for pattern day trader, closing only and margin call) and the Binance.US spot account valued in dollars, with a total across them, loaded live through the trader service (`GET /api/tradility-accounts`). A Binance.US API key that can withdraw is flagged. The order form shows the selected account's buying power and cash.
- Tradility order form defaults: a good-till-cancelled limit order 2.5% below the live mark for a buy and 2.5% above for a sell (the policy's `[defaults]`), refilled when you switch side or type and editable before you preview. Schwab orders must name one of the policy's allowed accounts, chosen from a list with no default; the preview and confirmation show the account. An allowlist of `*` is honoured. `GET /api/tradility-trade/quote/<ticker>` forwards the mark.
- Tradility can place orders from the detail view, through Tradility's local trader service (`CLOCKWORK_TRADILITY_TRADER_URL`, default `http://127.0.0.1:8768`), never with credentials of its own. The Position and orders card shows a form only when the service is running, trading is enabled in its policy and the ticker is allowlisted: enter a limit or market order, Preview (policy checks plus the broker's own validation, nothing placed), then type the exact phrase (for example `BUY AAPL`) to send it. Open broker orders get a Cancel at broker button that needs `CANCEL <order id>`. Routes: `GET /api/tradility-trade/status`, `POST /api/tradility-trade/{preview,confirm,cancel}`.
- The Tradility Position and orders card also lists the brokers' own orders (Schwab, Binance.US), read from Tradility's read-only export (`CLOCKWORK_TRADILITY_ORDERS_EXPORT`, default the sibling tradility checkout's `exports/tradility-orders.json`). They sit with your hand-entered orders, marked by source with a note on what was synced and when; they cannot be edited here and never feed the fallback average entry. Open broker orders are drawn as dashed lines on the chart.
- Tradility records your position and orders per ticker. The detail view has a Position and orders card: quantity, average entry (total cost basis over quantity from the holdings export, summed across accounts and only when every lot has a cost basis; otherwise the average of your recorded filled buys), and the gain against the last price, plus order history and open orders you add, mark filled, cancel or delete (`/api/tradility-orders/<ticker>`, stored owner-only in the gitignored `config/tradility-orders.json`, `CLOCKWORK_TRADILITY_ORDERS_FILE` moves it). The chart draws the average entry as a horizontal line and each open order as a dashed line; the price scale widens to include them. No broker export of orders exists yet, so orders are entered by hand.
- The Tradility detail chart range (1M to 5Y) is shared by every card: changing it on one chart applies to all of them, including when you step with previous and next, and the choice is remembered in this browser.
- The Tradility detail view links to the symbol's Yahoo Finance quote page as well as the company website. Both sit in one row under the company overview, and Yahoo shows for every symbol, including ones with no profile yet.
- The Tradility detail view has previous and next buttons (and the left and right arrow keys) that step through the cards in the order the grid is showing, with a position count; the buttons stop at the ends, and a slow load no longer overwrites the card you stepped on to.
- Tradility indicators are now selectable together. RSI 14, VWAP 20 and Trend 50/200 are toggles (at least one stays on); with several selected each card shows a joint buy probability (each indicator's read combined as independent evidence on an even prior, P = Πp / (Πp + Π(1−p)), each held off 0 and 1), the per-indicator reads, and how many signals were available. The colour, buy/sell/neutral counts, badge, sort and legend all follow the joint value. One indicator behaves as before.
- Remove the ← button from the Tradility header: it duplicated Home in the top bar and led to the Clockwork jobs page.
- Re-vendor the portfolio theme files: the top bar's theme menu has This site / Everywhere and "Follow the global theme" (the global theme is set through traction-control's theme writer; without it the choice stays per site).
- The Tradility page replaces the ambiguous Reload and Run refresh controls
  with one **Update market data** action. It starts or follows the systemd job,
  shows elapsed progress, polls a lightweight artifact-version endpoint, and
  automatically loads the completed analysis; startup, no-change, provider,
  and 15-minute timeout failures remain visible without discarding current
  cards.
- Tradility ticker details now include an on-demand company/fund overview with
  canonical name, sourced description, sector/industry or fund classification,
  headquarters, website, exchange, employees, entity type, and profile
  freshness. Missing official mission/vision text is labeled as unavailable,
  never generated from the description; verbose profiles stay out of the card
  collection response.
- The Themes page registers a placeholder Home card for a page that is not built yet. The card is stored in the gitignored `config/placeholders.json`, shown on Home as planned, and listed under Names and icons. It stays out of the services menu and the published `nav.json`. Registering it adds a To Code item for the repository group and repository you name.
- Clockwork no longer has its own top-bar icon: it is the first entry of the Services menu (⏰ Clockwork, the jobs page), and the published `nav.json` drops the top-level item. A name or icon you set for the old top-bar item (`nav:clockwork`) no longer applies; rename the Services entry (`/`) instead.
- The top bar has a font rotator and a size rotator, each like the theme rotator: the button steps to the next choice, and the menu beside it lists that choice only.
- Themes page: colours are named by what they are for (Success, Error, Warning, Highlight, Accent, Page and panels, Text) and grouped, each with a one-line note on where it is used. Every icon and colour opens a picker over the shared library (search, your own first, or type one), and both libraries can be browsed and added to your own. A new theme is made with an inline form (title plus a start-from theme) that derives a valid internal name, instead of a browser prompt; save and reset errors now show as "Could not save: ..." in a bar that stays in view.
- The shared size is a page scale: tiny, small, medium, or large (80%, 90%, 100%, 125%). It zooms the whole page, so text that sets its own pixel size scales with the headings. Medium is the current page. The Aa control and the Themes page use these names.
- Pages follow the shared font and base size (`var(--font)`, `var(--font-size)`, `var(--mono)`). The top bar's Aa control changes the font and size for this browser only. The Themes page edits the shared default (system, serif or mono, and 14, 16, 18 or 20).
- The Themes page also renames and re-icons things: a "Names and icons" section lists the top-bar items, the Lists, Media and Services menu entries and every Home card (including registry services) with their defaults, filterable, with a Default button per row and your saved emoji as suggestions. Overrides are stored in the same owner-only layer (traction-control `[labels]`, rendered to `labels.json`) and applied to the server-rendered top bar, the Home cards, the Services menu and the published `nav.json`, so other services' top bars follow. A page is identified by its path and a registry service by its name. The top-bar menus now come from one source: the template loops over `site_chrome.site_menus()` instead of repeating the entries by hand (the rendered bar is unchanged without overrides).
- List Themes in the Services menu, beside Schedule, as well as on the Home card. The Clockwork group is left out of that menu, so a Home card alone does not appear there.
- Add a Themes page (`/themes`, a Home card) for your own portfolio themes: rename and recolour any theme with a live preview, create themes of your own from a tracked one, choose which are offered and in what order, and keep named colour and emoji libraries to pick from. It edits an owner-only layer (`~/.config/traction-control/themes.local.toml`) through traction-control's `portfolio_themes.py`, which does the validation and renders the merged themes once; Clockwork never edits another repository's files. Clockwork's own pages load the rendered themes (`/theme-assets/theme.css`, `theme.js`, `chrome.js`, falling back to the vendored copies), and the Caddy-served `/srv/portfolio-chrome` gets a copy of them (Caddy cannot follow a link into an owner-only home). Set `CLOCKWORK_TRACTION_CONTROL_DIR` if traction-control is not the sibling checkout.
- Tradility chart labels format date-only market points in UTC so local time
  zones cannot shift them to the prior day, and range summaries use the
  producer's calendar-period return when available.
- Tradility stock cards now open a responsive historical-performance dialog
  with range-selectable price charts, period returns, 52-week range, technical
  rating components, indicators, and data-source provenance. The list API omits
  heavy chart history and a ticker-detail endpoint serves it on demand.
- To Watch keeps the torrent search button on items already marked watched, so a title can be found and downloaded after watching it elsewhere.
- To Code items now carry an entry date and a staleness rank. New items are stamped with `added`; older ones are dated at render time from the history log's `add` event or a `[manual:YYYY-MM-DD]` title prefix, without rewriting the backlog. Each item shows its age (stale after 30 days), the filter bar counts stale open items, and a Sort control orders each repository by priority (default), newest first or oldest first, with undated items last.
- To Code auto-sorting now classifies only the repository and takes the group from it. Checked on the real
  backlog (27 repositories, leave-one-out), no repository spans two groups, and asking a model for the group
  was right about 46% of the time against 73% for always answering the commonest group. It also uses one
  model for the one question (two different models made Ollama reload each on every add, 30 seconds),
  merges repository names that differ only in case before asking, offers only the given group's repositories
  when a group is given, and waits up to 60 seconds for a model that has to load. Settings:
  `CLOCKWORK_TRIAGE_MODEL` (default `clef`) replaces the two per-question models; the threshold stays 0.6.

- Treat systemd's `activating` state as an in-progress Tradility refresh even
  though `systemctl is-active` exits nonzero for a running oneshot service.

- To Code: the group and the repository are now optional. A blank one is filled in by a System One decision
  model (`web/code_triage.py`, `POST /to-code/add-item` and `POST /api/code/add-item`): `clef-flash` picks the
  repository (about 190 ms) and `clef` the group, each from a list of the allowed values with a description
  (repository descriptions come from each checkout's `.github/repository.toml`) plus `unknown`. Anything the
  model is unsure about (confidence under 0.6, `CLOCKWORK_TRIAGE_THRESHOLD`) or cannot be asked is filed as
  `unknown`, in an `unknown` group and repository, never guessed. A group or repo you give is never changed. The
  API reports the outcome as `auto_sorted`. Turn it off with `CLOCKWORK_TRIAGE=0`; the endpoint and models are
  `CLOCKWORK_TRIAGE_URL`, `CLOCKWORK_TRIAGE_GROUP_MODEL` and `CLOCKWORK_TRIAGE_REPO_MODEL`. The defaults come from
  crew-chief's synthetic `backlog-triage` benchmark; the group is the hard part (see its results).

- Log what is watched in the library viewer and show it on To Watch. The player reports a video once 90%
  of it has played (`POST /library/play/<path>/watched`, CSRF-protected); Clockwork appends it to
  `config/watch-log.jsonl` (gitignored personal data; `CLOCKWORK_WATCH_LOG_FILE` moves it) with the title,
  season and episode, ignoring clips and repeats within three hours. The To Watch page links the log to
  list items by title and shows a badge such as `▶ 3 episodes · last S01E03 · 2 days ago`.

- Add a weekday post-market user-systemd manifest for Tradility, report
  analysis age/staleness through its API and page, and make dashboard refresh
  start the non-blocking analysis service instead of merely rereading stale
  JSON. A separate Reload control remains available.

- Add the missing **Tradility** card to the Home page, and a test that every page in the top bar's Lists and Media menus has a Home card.

- Also publish the navigation into traction-control's portfolio site store (`~/.config/traction-control/sites/_shared`,
  `PORTFOLIO_STORE` to move it) when it exists, so pages served without a Caddy in front still get the top bar's menus.

- Refresh the vendored portfolio theme: adds the Hulk (purple and green) and Neon themes.

- Add the High contrast white and Liberty themes, rename High contrast to High contrast dark, and
  give the top bar's theme control a drop-down menu of every theme beside the rotator button. The
  bar shows the theme's stripe under it (Liberty has a red, white and blue one). The vendored theme
  and top bar files are refreshed from traction-control.

- Also publish `theme.css` and `theme.js` into the shared directory, so services can use the
  shared colour tokens and apply the saved theme before first paint.
- Refresh the vendored top bar script: it now isolates itself from host-page CSS and sits outside the page body.

- Publish the top bar for other services: Clockwork writes `nav.json` (Home, Clockwork,
  Lists, Media, Services from the wiring-harness registry) and `chrome.js` into the shared
  directory the Caddy serves at `/_portfolio/` (`CLOCKWORK_CHROME_DIR`, default
  `/srv/portfolio-chrome`), refreshed every five minutes while the web service runs.
  `GET /api/site-nav` returns the same document. Services load the bar with
  `<script src="/_portfolio/chrome.js" defer></script>`.

- Adopt the portfolio system themes on every page (Midnight, Daylight, Ember, High
  contrast). Pages use the shared colour tokens instead of per-page palettes, and the
  top bar has a rotator button that steps to the next theme on each click; the choice
  is saved in the browser and follows the system light/dark setting until chosen.
  Grocery and shopping category badges, the Tradility heat map and the nav menus
  adapt to the active theme. The theme files in `web/static/` are vendored from
  traction-control (`docs/system-theme.md`).

- Link **Machine load** from the Home page's Clockwork group.
- Add a **Schedule** page (`/schedule`, JSON at `/api/schedule`): all user and
  system timers in one list ordered by next run, with time until it fires, the
  last run and the last outcome of each job, plus a Home badge and nav link.
- Add a **Machine load** page (`/ecu`, JSON at `/api/ecu`) showing the held lease
  (command, priority, mode, GPU size), GPU memory and processes, and each
  timer job's run/defer verdict from `ecu status --json`. It degrades to an
  explanation when the `ecu` command is missing (`CLOCKWORK_ECU_BIN` overrides
  the lookup).
- Refer to the engine control unit generically in the upscaler README and
  `upscale.env.example` instead of naming its private repository.

- Stop naming a private repository in the To Code source: the add form's extra
  repository suggestions come from `CLOCKWORK_CODE_EXTRA_REPOS` (comma-separated,
  empty by default), and the placeholder and tests use synthetic names.

- Add `start_condition` and `time_limit` job fields, rendered as systemd
  `ExecCondition=` and `TimeoutStartSec=`/`RuntimeMaxSec=`, so a start guard and
  run limit travel with the rendered unit. launchd and Windows refuse them until
  a per-target override clears them.

- Add a P1-P4 priority rating and "in person", "needs a human" and "needs sudo"
  flags to To Code items. Items sort by priority within each repository, can be
  filtered by priority or flag, and are editable through `/to-code/update-item`
  and `/api/code/update-item`. A "Ready for an agent" filter shows items with
  none of the flags.

- Keep the To Code filters across the reload after any row action, and have its
  add form follow the active repo-group and repository filter, narrowing the
  repository suggestions.

- Add a To Code portfolio backlog list grouped by repository family and
  repository, with explicit family selection, local history, and a Home link.
- Cancel a waiting per-render ECU lease when an external pause request arrives,
  allowing the queue coordinator to acknowledge without waiting for admission.
- Wake the upscaler queue for ECU pause requests even while idle, throttled,
  or waiting for disk space, so a waiting lease receives acknowledgment.

- Cooperatively yield the AI upscaler to ECU leases after saving its current
  chunk, release the render subprocess's GPU memory, then resume when the lease
  ends.

- Pin registry services to the `/home` top bar with `top_bar = true` in their
  wiring-harness registry entry; an entry may also set its own `icon`. The
  link URL comes from the registry, and pins stay in the ignored local
  registry instead of this repository.

- Render stepped-minute calendars such as `*:0/5` for `launchd-user` (one
  `Minute` entry per step, no hour) and `windows-user` (a daily trigger that
  repeats every step). A five-minute sampler previously could not be
  installed on macOS at all.
- Add the shared `install-check` workflow to CI, so the package is installed
  from a clean runner on Linux, macOS and Windows and the `clockwork` console
  script is actually executed. `python-ci` imports the source tree on ubuntu
  only, which cannot catch an entry point that fails to resolve once installed.
  Pinned to Python 3.10 and 3.14 — the floor pulls the `tomli` dependency
  marker and the ceiling must not.
- Add a native `windows-user` target rendering Windows Task Scheduler XML, so
  the three desktop platforms are all first-class. Paths are judged with
  `ntpath` rather than the rendering host's rules, `%h` becomes `%USERPROFILE%`
  for Task Scheduler to expand at run time, and files are written as UTF-16
  because `schtasks /Create /XML` rejects UTF-8. `randomized_delay_sec` maps to
  `RandomDelay`, which launchd cannot express.
- Add `[jobs.windows]` overrides, the same mechanism as `[jobs.launchd]`.
- `--target` now detects Windows as well as macOS and Linux.

- Add `[jobs.launchd]` per-target overrides so one manifest can carry
  systemd-only settings and still install on macOS. Keys there replace the
  job's values when rendering `launchd-user` only; empty values clear a field.
  Previously a job declaring `after` or `randomized_delay_sec` could not render
  for launchd at all, so the settings had to be deleted for every platform.
- `--target` now defaults to the scheduler detected from the platform
  (`launchd-user` on macOS, `systemd-user` on Linux, `windows-user` on Windows)
  instead of being required. Platforms with no native target refuse to pick one
  and say so rather than falling back to systemd and writing units nothing will
  read. An explicit `--target` still works everywhere, which is how any host
  renders `cron` or systemd units for a container.
- Initial `clockwork` scaffold for declarative cron and systemd rendering.

# Safari testing

`tests/test_library_player_safari.py` drives the library player against a real app serving a
temporary two-episode library: the subtitle menu windowed and fullscreen, track selection, and
the swap to the next episode. The tests are skipped unless `CLOCKWORK_SAFARI_TARGET` is set, so
the normal suite is unaffected.

## Targets

| Target | Runs on | What it is | What it cannot show |
|---|---|---|---|
| `webkit` | Linux, container | Playwright's WebKit build with the Desktop Safari profile | Apple's video controls and menus; iPad fullscreen |
| `safari` | macOS | Desktop Safari through `safaridriver` | Safari's own caption menu (not scriptable) |
| `ios-simulator` | macOS with Xcode | Safari on a simulated iPad through Appium | Behaviour specific to physical hardware |

There is no Safari or iOS Simulator for Linux. A pass on `webkit` says the page works in Safari's
engine; it says nothing about Safari's native controls.

## On Linux

Needs Podman, ffmpeg, and the `playwright` Python package.

```bash
scripts/safari-test.sh webkit
```

The script builds `localhost/clockwork-webkit:v<playwright version>` from
`tests/safari/Containerfile` the first time, runs it on loopback port 3011
(`CLOCKWORK_WEBKIT_PORT`) and stops it afterwards. To use a server you already run, set
`CLOCKWORK_WEBKIT_WS`. Screenshots go to `safari-shots/` (`CLOCKWORK_SAFARI_SHOTS`).

## Real Safari and the iPad Simulator

`.github/workflows/safari.yml` runs both on a GitHub macOS runner, on pull requests that touch
the player or these tests, and on demand:

```bash
gh workflow run safari.yml --ref <branch>
```

Each job uploads its screenshots as an artifact. In fullscreen, desktop Safari's screenshots can
show the video without the page's controls; the assertions measure those in the page.

On a Mac of your own, install the extra
(`pip install -e ".[dev,safari]"`) and run `scripts/safari-test.sh safari` after
`safaridriver --enable`, or `scripts/safari-test.sh ios-simulator` with Appium and its
`xcuitest` driver running (see the workflow for versions).

On the simulator an extra step screenshots Safari's own caption menu, windowed and over the
fullscreen player (`ios-simulator-native-<mode>-caption-menu.png`, with the accessibility trees
beside them). It records evidence and asserts nothing, because the page cannot measure a menu the
system draws. It has not captured that menu yet: in the runs so far the iPad Simulator never showed
the video's control bar after a tap, so the step skips.

## When the simulator job fails

`safari-shots/appium.log`, in the job's artifact, carries timestamps. Appium waits for Safari to
announce itself to the web inspector; the tests raise that limit from Appium's 5 seconds
(`webviewConnectTimeout`) because a loaded runner can take longer (27 s and 5.3 s were measured).
A click that fails before the tap, as on a simulator that is still settling, is retried. The wait
for the simulator to finish booting is raised from 120 s (`simulatorStartupTimeout`). If the job was
never assigned a runner ("not acquired by Runner"), GitHub was short of macOS capacity.
`.github/workflows/rerun-unassigned.yml` then re-runs the failed jobs by itself, twice at most, for
`CI` and `Safari` runs whose only failures are of this kind; past that, re-run them by hand.

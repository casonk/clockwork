#!/usr/bin/env python3
"""File finished downloads from the torrent dirs into the watch library.

Videos Transmission no longer lists (left on disk after Magneto's "Remove") move into the
library root for the organizer. Episodes it still lists are symlinked into
``shows/<Title (Year)>/Season NN``, existing show folders only. Safe to run repeatedly.

    python3 scripts/file_completed_series.py
"""

from __future__ import annotations

import sys
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path


def _load_app():
    path = Path(__file__).resolve().parent.parent / "web" / "app.py"
    sys.path.insert(0, str(path.parent))
    spec = spec_from_file_location("clockwork_web_app", path)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main() -> int:
    app = _load_app()
    result = app.auto_file_completed_downloads()
    print(f"scanned {', '.join(str(path) for path in app._EXTRA_WATCH_DIRS)}")
    for name in result["moved"]:
        print(f"moved {name} into the library")
    for message in result["skipped"]:
        if not message.endswith(("already filed", "already present", "no episode number")):
            print(f"skipped {message}")
    for path in result["linked"]:
        print(f"linked {path}")
    for message in result["errors"]:
        print(f"error: {message}", file=sys.stderr)
    print(
        f"moved {len(result['moved'])} download(s), linked {len(result['linked'])} file(s); "
        f"{len(result['skipped'])} skipped"
    )
    return 1 if result["errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())

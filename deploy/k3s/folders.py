"""Print shell assignments for the folders the render pod mounts. Usage: folders.py REPO

Run with `python3 -I`: it adds only the repository's web/ folder to the import path.
"""

from __future__ import annotations

import shlex
import sys
from pathlib import Path

sys.path.insert(0, str(Path(sys.argv[1]) / "web"))

import upscale_pod  # noqa: E402

try:
    settings = upscale_pod.load_settings()
except upscale_pod.ConfigError as exc:
    print(f"error: {exc}", file=sys.stderr)
    print("false")  # makes the caller's eval fail
    raise SystemExit(1) from exc
for name, value in (
    ("LIBRARY", settings.root),
    ("OUTPUT", settings.output),
    ("CACHE", settings.cache),
    ("WORK", settings.work),
    ("MODELS", settings.models),
    ("OVERFLOW", settings.overflow or ""),
):
    print(f"{name}={shlex.quote(str(value))}")

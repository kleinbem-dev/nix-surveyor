"""Shared pieces of the generated documents."""

from __future__ import annotations

import contextlib
import os
import sys
from pathlib import Path

from .config import Config


def header(cfg: Config, doc: str) -> list[str]:
    return [
        f"> **Auto-generated** by `nix-surveyor docs {doc}`. Do not edit by hand.",
        ">",
        f"> Regenerate with `{cfg.regenerate_hint}`.",
    ]


def write_doc(cfg: Config, out: Path, text: str) -> bool:
    """Write through a temporary file and rename, so a failed write (disk
    full, read-only file) keeps the old document."""
    # Per process: two runs at once must not rename each other's file.
    tmp = out.with_name(f".{out.name}.{os.getpid()}.tmp")
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(out)
    except OSError as e:
        print(f"❌ {cfg.relpath(out)}: {e}", file=sys.stderr)
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)
        return False
    return True

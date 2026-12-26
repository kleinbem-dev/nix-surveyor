"""Shared pieces of the generated documents."""

from __future__ import annotations

import contextlib
import os
import stat
import sys
import tempfile
from pathlib import Path

from .config import Config


def header(cfg: Config, doc: str) -> list[str]:
    return [
        f"> **Auto-generated** by `nix-surveyor docs {doc}`. Do not edit by hand.",
        ">",
        f"> Regenerate with `{cfg.regenerate_hint}`.",
    ]


def write_doc(cfg: Config, out: Path, text: str) -> bool:
    """Write through a unique temporary file and rename, so a failed write
    (disk full, read-only file) keeps the old document and concurrent writers
    never collide."""
    tmp: Path | None = None
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        try:
            mode = stat.S_IMODE(out.stat().st_mode)
        except FileNotFoundError:
            mode = 0o644
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=out.parent,
            prefix=f".{out.name}.",
            suffix=".tmp",
            delete=False,
        ) as f:
            tmp = Path(f.name)
            os.fchmod(f.fileno(), mode)
            f.write(text)
        tmp.replace(out)
    except OSError as e:
        print(f"❌ {cfg.relpath(out)}: {e}", file=sys.stderr)
        if tmp is not None:
            with contextlib.suppress(OSError):
                tmp.unlink(missing_ok=True)
        return False
    return True

"""Shared pieces of the generated documents."""

from __future__ import annotations

import contextlib
import os
import secrets
import stat
import sys
from pathlib import Path

from .config import Config


def header(cfg: Config, doc: str) -> list[str]:
    return [
        f"> **Auto-generated** by `nix-surveyor docs {doc}`. Do not edit by hand.",
        ">",
        f"> Regenerate with `{cfg.regenerate_hint}`.",
    ]


def _open_unique_tmp(parent: Path, name: str) -> tuple[int, Path]:
    """Create a unique staging file exclusively using the process umask."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    for _ in range(32):
        tmp = parent / f".{name}.{secrets.token_hex(8)}.tmp"
        try:
            return os.open(tmp, flags, 0o666), tmp
        except FileExistsError:
            continue
    raise FileExistsError(f"could not allocate unique staging file in {parent}")


def write_doc(cfg: Config, out: Path, text: str) -> bool:
    """Write through a unique temporary file and rename, so a failed write
    (disk full, read-only file) keeps the old document and concurrent writers
    never collide."""
    tmp: Path | None = None
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        existing_mode: int | None
        try:
            existing_mode = stat.S_IMODE(out.stat().st_mode)
        except FileNotFoundError:
            existing_mode = None
        fd, tmp = _open_unique_tmp(out.parent, out.name)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            if existing_mode is not None:
                os.fchmod(f.fileno(), existing_mode)
            f.write(text)
        tmp.replace(out)
    except OSError as e:
        print(f"❌ {cfg.relpath(out)}: {e}", file=sys.stderr)
        if tmp is not None:
            with contextlib.suppress(OSError):
                tmp.unlink(missing_ok=True)
        return False
    return True

"""Shared pieces of the generated documents."""

from __future__ import annotations

from .config import Config


def header(cfg: Config, doc: str) -> list[str]:
    return [
        f"> **Auto-generated** by `nix-surveyor docs {doc}`. Do not edit by hand.",
        ">",
        f"> Regenerate with `{cfg.regenerate_hint}`.",
    ]

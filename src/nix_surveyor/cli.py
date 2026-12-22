"""Command line: `nix-surveyor [-C DIR] <docs|index|impact|lint|config> …`."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import __version__, impact, imports_index, index, lint, options_index, revdeps
from .config import ConfigError, find_config, load

DOCS = ("options", "imports", "revdeps", "index")
# These render from one shared evaluation of every host.
EVALUATED = {"options", "index"}


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="nix-surveyor", description=__doc__)
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    p.add_argument(
        "-C",
        "--dir",
        type=Path,
        default=Path.cwd(),
        help="look for nix-surveyor.toml here and in its parents (default: cwd)",
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser(
        "docs", help=f"write OPTIONS.md, IMPORTS.md, REVDEPS.md and {index.FILENAME}"
    )
    d.add_argument(
        "which",
        nargs="*",
        metavar="{" + ",".join(DOCS) + "}",
        help="documents to write (default: all); all but imports evaluate every host",
    )

    ix = sub.add_parser(
        "index", help=f"write only {index.FILENAME}, or print it: evaluated options and files"
    )
    ix.add_argument(
        "-o",
        "--output",
        metavar="FILE",
        help=f"write here instead of <output_dir>/{index.FILENAME}; - for stdout",
    )

    i = sub.add_parser("impact", help="blast radius of changed files")
    g = i.add_mutually_exclusive_group(required=True)
    g.add_argument("files", nargs="*", default=[], help=".nix files to check")
    g.add_argument(
        "--changed",
        "--git",
        action="store_true",
        help="changed files: jj since trunk, else git status (repo and siblings)",
    )

    lt = sub.add_parser("lint", help="check option declaration conventions")
    lt.add_argument("--strict", action="store_true", help="fail on warnings too")

    sub.add_parser("config", help="print the resolved configuration")
    return p


def main(argv: list[str] | None = None) -> int:
    p = parser()
    args = p.parse_args(argv)
    if args.cmd == "docs" and (unknown := set(args.which) - set(DOCS)):
        p.error(f"docs: unknown document(s): {', '.join(sorted(unknown))}")
    try:
        cfg = load(find_config(args.dir.resolve()))
    except ConfigError as e:
        print(f"nix-surveyor: {e}", file=sys.stderr)
        return 2

    if args.cmd == "docs":
        names = args.which or DOCS
        survey = index.collect(cfg) if EVALUATED & set(names) else None
        write = {
            "options": lambda: options_index.run(cfg, survey),
            "imports": lambda: imports_index.run(cfg),
            # Without a survey it evaluates the module graphs itself.
            "revdeps": lambda: revdeps.run(cfg, survey),
            "index": lambda: index.write(cfg, survey),
        }
        # Every document is attempted; one failing keeps its old file.
        return max(write[name]() for name in names)
    if args.cmd == "index":
        return index.run(cfg, args.output)
    if args.cmd == "impact":
        return impact.run(cfg, args.files, args.changed)
    if args.cmd == "lint":
        return lint.run(cfg, args.strict)
    for k, v in vars(cfg).items():
        print(f"{k} = {v}")
    return 0

"""surveyor-index.json: the evaluated index. For every option under the
indexed namespaces: where it is declared, which files set it for which hosts
and users, and where a boolean is true. For every module file: who loads it.

Read from each evaluated `nixosConfigurations.<host>` and its home-manager
users (`index.nix`), so options that a helper generates and definitions made
through `mkMerge` or a function are seen. Costs one evaluation per host.

Limits:
- A definition under a `mkIf` that is off doesn't count as setting an option.
  Inside a submodule option that only holds for a `mkIf` around the whole
  definition; one further in is not evaluated, so its file counts.
- Options of `attrsOf`/`listOf` submodule elements (`<name>`, `*`) are listed
  with their declaration only: `set_by` is null.
- A top-level definition whose value doesn't evaluate fails that host, and
  with it the run.
"""

from __future__ import annotations

import functools
import json
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import Any

from .config import Config
from .render import write_doc
from .revdeps import DISCOVER_ERRORS, Nix, discover, eval_hosts, locate

FILENAME = "surveyor-index.json"
SCHEMA = 1
EXPR = resources.files("nix_surveyor").joinpath("index.nix").read_text(encoding="utf-8")
UNKNOWN_FILE = "<unknown-file>"

_PLAIN = re.compile(r"[A-Za-z_][A-Za-z0-9_'-]*|<name>|\*")


def apply_expr(namespaces: tuple[str, ...]) -> str:
    """`index.nix` with its first argument filled in, for `nix eval --apply`."""
    paths = (" ".join(json.dumps(part) for part in ns.split(".")) for ns in namespaces)
    return f"({EXPR}) [ {' '.join(f'[ {p} ]' for p in paths)} ]"


def show_path(loc: list[str]) -> str:
    """`my.apps."foo.bar".enable`: parts that aren't identifiers are quoted."""
    return ".".join(p if _PLAIN.fullmatch(p) else json.dumps(p) for p in loc)


@dataclass
class Option:
    types: set[str] = field(default_factory=set)
    declared: set[tuple[str, int]] = field(default_factory=set)
    modules: set[str] = field(default_factory=set)
    # None until some consumer reports definitions: an element option never does.
    set_by: dict[str, set[str]] | None = None
    true_on: set[str] = field(default_factory=set)

    def to_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "type": "|".join(sorted(self.types)),
            "declared": [f"{f}:{line}" if line else f for f, line in sorted(self.declared)],
            "modules": sorted(self.modules),
            "set_by": None
            if self.set_by is None
            else {f: sorted(c) for f, c in sorted(self.set_by.items())},
        }
        if "bool" in self.types:
            out["true_on"] = sorted(self.true_on)
        return out


def labeller(cfg: Config, roots: dict[str, str]) -> Callable[[str], str | None]:
    """Store file → `<input>/<path>`, None for a skipped or unknown input.
    Anything outside the store (`<unknown-file>`) is kept as it is."""

    @functools.cache
    def label(file: str) -> str | None:
        loc = locate(cfg, file, roots)
        if loc is not None:
            return "/".join(loc)
        return None if file.startswith("/nix/store/") else file

    return label


def build(
    cfg: Config,
    hosts: list[str],
    results: dict[str, Any],
    roots: dict[str, str],
    owned: set[str],
) -> dict[str, Any]:
    """The index from every host's `index.nix` result."""
    label = labeller(cfg, roots)
    users: set[str] = set()
    inputs: dict[str, set[str]] = {}
    files: dict[str, dict[str, set[str]]] = {}
    options: dict[str, Option] = {}

    for host in hosts:
        res = results[host]
        surveys = [(host, res["nixos"])]
        for user, survey in sorted(res["hm"].items()):
            users.add(f"{user}@{host}")
            surveys.append((f"{user}@{host}", survey))
        for consumer, survey in surveys:
            for node in survey["files"]:
                loc = locate(cfg, node["file"], roots)
                if loc is None:
                    continue
                if not node["disabled"]:
                    inputs.setdefault(loc[0], set()).add(consumer)
                # Other people's inputs are indexed as a whole, as in REVDEPS.md.
                if loc[0] in owned:
                    entry = files.setdefault(
                        "/".join(loc), {"loaded_by": set(), "disabled_by": set()}
                    )
                    entry["disabled_by" if node["disabled"] else "loaded_by"].add(consumer)
            for o in survey["options"]:
                opt = options.setdefault(show_path(o["loc"]), Option())
                opt.types.add(o["type"])
                for pos in o["positions"]:
                    if f := label(pos["file"]):
                        opt.declared.add((f, pos["line"] or 0))
                for module in o["declarations"]:
                    if (f := label(module)) and f != UNKNOWN_FILE:
                        opt.modules.add(f)
                if o["files"] is not None:
                    if opt.set_by is None:
                        opt.set_by = {}
                    for file in o["files"]:
                        if f := label(file):
                            opt.set_by.setdefault(f, set()).add(consumer)
                if o["value"] is True:
                    opt.true_on.add(consumer)

    return {
        "version": SCHEMA,
        "namespaces": sorted(cfg.index_namespaces),
        "hosts": sorted(hosts),
        "users": sorted(users),
        "inputs": {k: sorted(v) for k, v in sorted(inputs.items())},
        "files": {
            k: {"loaded_by": sorted(v["loaded_by"]), "disabled_by": sorted(v["disabled_by"])}
            for k, v in sorted(files.items())
        },
        "options": {k: v.to_json() for k, v in sorted(options.items())},
    }


def dumps(value: Any, depth: int = 0) -> str:
    """JSON with one key per line and each list on one line: greppable, and a
    changed host list is a one-line diff."""
    if isinstance(value, dict) and value:
        pad = "  " * (depth + 1)
        body = ",\n".join(
            f"{pad}{json.dumps(k, ensure_ascii=False)}: {dumps(v, depth + 1)}"
            for k, v in value.items()
        )
        return f"{{\n{body}\n{'  ' * depth}}}"
    return json.dumps(value, ensure_ascii=False)


def run(cfg: Config, output: str | None = None) -> int:
    nix = Nix(cfg)
    try:
        hosts, roots, owned = discover(nix, cfg)
    except DISCOVER_ERRORS as e:
        print(f"❌ index: {e}", file=sys.stderr)
        return 1

    results = eval_hosts(nix, hosts, apply_expr(cfg.index_namespaces))
    failed = {h: str(r) for h, r in results.items() if isinstance(r, Exception)}
    # A partial index would read as "nothing else sets this"; keep the old one.
    if failed:
        for host, msg in sorted(failed.items()):
            print(f"❌ index: {host}: {msg}", file=sys.stderr)
        print(f"Some hosts failed to evaluate — refusing to overwrite {FILENAME}", file=sys.stderr)
        return 1

    index = build(cfg, hosts, results, roots, owned)
    if not index["options"]:
        names = ", ".join(f"{ns}.*" for ns in index["namespaces"])
        print(f"No {names} options evaluated — refusing to overwrite {FILENAME}", file=sys.stderr)
        return 1

    text = dumps(index) + "\n"
    if output == "-":
        sys.stdout.write(text)
        return 0
    out = Path(output).resolve() if output else cfg.output(FILENAME)
    if not write_doc(cfg, out, text):
        return 1
    print(
        f"✅ Wrote {cfg.relpath(out)} "
        f"({len(hosts)} hosts, {len(index['options'])} options, {len(index['files'])} files)"
    )
    return 0

"""Blast radius of changed files: which hosts, users and presets consume what
a file declares. Run before committing, to catch the edit to a module that two
other hosts also use.

With a written surveyor-index.json it reports from the evaluation: who loads
the file, who sets the features it declares and where they are enabled. The
text scan fills in what the index doesn't know yet (a new option, no index)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

from . import index as evaluated
from .config import Config
from .index import show_path, split_path
from .options_index import declared_in, features, usage
from .parse import (
    Declaration,
    consumer_paths_in_file,
    declarations_in_file,
    iter_nix_files,
)
from .revdeps import fmt_consumers


class ScanError(Exception):
    """A repo exists but listing its changes failed."""


def _changed_in_repo(r: Path) -> list[str] | None:
    """Changed paths relative to r, or None if r isn't a jj/git repo.
    jj first: workspaces have no .git, and jj shows everything since main."""
    jj_err = None
    if (r / ".jj").is_dir():
        try:
            out = subprocess.check_output(
                ["jj", "diff", "--name-only", "--from", "fork_point(trunk() | @)", "--to", "@"],
                cwd=r,
                text=True,
                stderr=subprocess.DEVNULL,
            )
            return out.splitlines()
        except (subprocess.CalledProcessError, FileNotFoundError) as e:
            jj_err = e
    if (r / ".git").exists():
        try:
            out = subprocess.check_output(
                ["git", "status", "--porcelain", "-z", "-uall"], cwd=r, text=True
            )
        except (subprocess.CalledProcessError, FileNotFoundError) as e:
            raise ScanError(f"git status failed: {e}") from e
        files: list[str] = []
        entries = out.split("\0")
        i = 0
        while i < len(entries):
            e = entries[i]
            i += 1
            if len(e) < 4:
                continue
            files.append(e[3:])
            # -z puts the rename source in the next entry; a worktree rename
            # (after `git add -N`) has the R in the second column.
            if set(e[:2]) & {"R", "C"}:
                i += 1
        return files
    if jj_err is not None:
        raise ScanError(f"jj diff failed: {jj_err}")
    return None


def changed_files(cfg: Config) -> tuple[list[Path], bool]:
    """Changed .nix files in the repo and its siblings, and whether every
    existing repo could be scanned."""
    paths: list[Path] = []
    ok = True
    for r in [cfg.root, *(cfg.workspace / n for n in cfg.siblings)]:
        try:
            names = _changed_in_repo(r)
        except ScanError as e:
            print(f"⚠️  {r}: {e}", file=sys.stderr)
            ok = False
            continue
        if names is None:
            if r == cfg.root:
                print(f"⚠️  {r}: neither a jj nor a git repo", file=sys.stderr)
                ok = False
            continue
        # Deleted files stay in: removing a module is a change too.
        paths += [p for name in names if (p := (r / name).resolve()).suffix == ".nix"]
    return paths, ok


def classify(cfg: Config, path: Path) -> str:
    """host, user, module, a sibling's kind, other or external."""
    path = path.resolve()
    rel = cfg.rel(path)
    if rel.is_absolute():
        return "external"
    top, *rest = rel.parts
    if top == cfg.name and rest:
        if owner := cfg.host_or_user(path):
            return owner[0]
        if any(path.is_relative_to(d) for d in cfg.module_dirs):
            return "module"
        return "other"
    return cfg.siblings.get(top, "other")


def consumers_of_namespaces(cfg: Config, namespaces: set[str]) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {ns: set() for ns in namespaces}
    for d in cfg.consumer_dirs:
        for f in iter_nix_files(d):
            paths = consumer_paths_in_file(f, cfg.namespace)
            if not paths:
                continue
            for ns in namespaces:
                if any(p == ns or p.startswith(ns + ".") for p in paths):
                    out[ns].add(cfg.consumer_label(f))
    return out


def _hosts_mentioning(cfg: Config, needle: str) -> list[str]:
    hits = set()
    for f in iter_nix_files(cfg.hosts_path):
        try:
            text = f.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if needle in text:
            hits.add(f.relative_to(cfg.hosts_path).parts[0])
    return sorted(hits)


def hosts_importing_preset(cfg: Config, path: Path) -> list[str]:
    """Heuristic: hosts that mention `nixosModules.<stem>`, the stem being the
    file name, or the directory name for a default.nix."""
    stem = path.parent.name if path.stem == "default" else path.stem
    return _hosts_mentioning(cfg, f"nixosModules.{stem}")


def evaluated_features(cfg: Config, index: dict[str, Any], label: str) -> dict[str, str]:
    """Feature → report line, for the features `label` declares an option of."""
    options = index["options"]
    rows: dict[str, str] = {}
    for group, feature in features(index).items():
        paths = feature.paths
        modules = {m for p in paths for m in options[p]["modules"]}
        if label not in modules and label not in declared_in(options, paths):
            continue
        setters, enabled = usage(cfg, index, group, paths)
        who = "(per element, not tracked)" if setters is None else ", ".join(setters)
        row = f"   ↳ `{show_path(list(group))}` → {who or '(not set anywhere)'}"
        if enabled is not None:
            row += f"; enabled on: {enabled or 'no host'}"
            # Those hosts were indexed without the booleans inside submodules.
            if unread := index.get("unread_values"):
                row += f" (not read on: {', '.join(unread)})"
        rows[show_path(list(group))] = row
    return rows


def evaluated_writes(index: dict[str, Any], label: str, declared: set[str]) -> list[str]:
    """The features of other files that `label` sets an option of."""
    options = index["options"]
    return sorted(
        name
        for group, feature in features(index).items()
        if (name := show_path(list(group))) not in declared
        and any(label in (options[p]["set_by"] or {}) for p in feature.paths)
    )


def known_paths(index: dict[str, Any]) -> set[str]:
    """Every indexed option path and every attribute set above one."""
    return {
        show_path(loc[:n])
        for loc in map(split_path, index["options"])
        for n in range(1, len(loc) + 1)
    }


def unindexed(known: set[str], decl: Declaration) -> list[str] | None:
    """What of a scanned declaration the index lacks: sub-option names, [] for
    all of it, None when the index has everything. The scan only reports plain
    attribute names, so they compare as written."""
    if not decl.sub_options:
        return None if decl.namespace in known else []
    missing = [s for s in decl.sub_options if f"{decl.namespace}.{s}" not in known]
    if not missing:
        return None
    return [] if len(missing) == len(decl.sub_options) else missing


def report_for_path(cfg: Config, path: Path, index: dict[str, Any] | None = None) -> list[str]:
    kind = classify(cfg, path)
    if not path.exists():
        return [
            f"📄 {cfg.relpath(path.resolve())}  ({kind}, deleted)",
            "   ↳ deleted — check what imported it (REVDEPS.md, IMPORTS.md)",
        ]
    label = cfg.relpath(path.resolve())
    lines = [f"📄 {label}  ({kind})"]
    owner = cfg.host_or_user(path.resolve())

    rows: dict[str, str] = {}
    loaded: list[str] = []
    if index is not None:
        loaded = index["files"].get(label, {}).get("loaded_by", [])
        if loaded:
            lines.append(f"   ↳ loaded by: {fmt_consumers(set(loaded), set(index['hosts']))}")
        if kind in ("module", "preset"):
            rows = evaluated_features(cfg, index, label)
            lines += [rows[name] for name in sorted(rows)]
            if writes := evaluated_writes(index, label, set(rows)):
                lines.append(f"   ↳ sets options of: {', '.join(f'`{w}`' for w in writes)}")

    if kind in ("module", "preset"):
        # What the scan finds and the index lacks (new since it was written),
        # marked as such; without an index, all of it.
        decls: dict[str, tuple[Declaration, str]] = {}
        known = known_paths(index) if index is not None else set()
        for d in declarations_in_file(path, cfg.namespace):
            if index is None:
                decls[d.namespace] = (d, "")
            elif (missing := unindexed(known, d)) is not None:
                what = ", ".join(f"`{m}`" for m in missing)
                decls[d.namespace] = (
                    d,
                    f"  (scanned: {what + ' ' if what else ''}not in the index)",
                )
        if decls:
            consumers = consumers_of_namespaces(cfg, set(decls))
            for d, scanned in (decls[ns] for ns in sorted(decls)):
                cs = sorted(consumers.get(d.namespace, set()))
                if cs:
                    lines.append(f"   ↳ `{d.namespace}` → {', '.join(cs)}{scanned}")
                elif d.default_enabled:
                    lines.append(
                        f"   ↳ `{d.namespace}` → default-enabled "
                        f"(active wherever this module is imported){scanned}"
                    )
                else:
                    lines.append(f"   ↳ `{d.namespace}` → (no opt-ins detected){scanned}")
        # Files without options can still be imported as nixosModules. A
        # guess from the hosts' text, so only without the evaluated answer.
        if kind == "preset" and not loaded:
            hosts = hosts_importing_preset(cfg, path)
            if hosts:
                lines.append(f"   ↳ imported as preset by hosts: {', '.join(hosts)}")
    elif kind == "host":
        if owner:
            lines.append(f"   ↳ affects host: {owner[1]}")
    elif kind == "user":
        if owner:
            user = owner[1]
            hosts = _hosts_mentioning(cfg, f"{cfg.users_dir}/{user}/")
            if hosts:
                lines.append(f"   ↳ user `{user}` imported by hosts: {', '.join(hosts)}")
            else:
                lines.append(f"   ↳ user `{user}` not currently imported by any host")
    elif loaded:
        pass
    elif kind == "hardware":
        lines.append("   ↳ check which host imports this hardware module")
    else:
        lines.append(f"   ↳ no automatic impact analysis for `{kind}` — review manually")
    return lines


def run(cfg: Config, files: list[str], changed: bool) -> int:
    # False when the root, a sibling or a named file couldn't be read.
    scan_ok = True
    if changed:
        paths, scan_ok = changed_files(cfg)
        if not paths:
            if not scan_ok:
                return 1
            print(f"No changed .nix files in {cfg.name} or its siblings.")
            return 0
    else:
        paths = []
        for a in files:
            p = Path(a).resolve()
            if not p.exists():
                print(f"⚠️  {a}: file not found", file=sys.stderr)
                scan_ok = False
                continue
            paths.append(p)
    if not paths:
        return 1

    index = evaluated.load(cfg)
    for i, p in enumerate(paths):
        if i:
            print()
        for line in report_for_path(cfg, p, index):
            print(line)
    return 0 if scan_ok else 1

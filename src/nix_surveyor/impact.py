"""Blast radius of changed files: which hosts, users and presets consume what
a file declares. Run before committing, to catch the edit to a module that two
other hosts also use."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from .config import Config
from .parse import consumer_paths_in_file, declarations_in_file, iter_nix_files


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


def report_for_path(cfg: Config, path: Path) -> list[str]:
    kind = classify(cfg, path)
    if not path.exists():
        return [
            f"📄 {cfg.relpath(path.resolve())}  ({kind}, deleted)",
            "   ↳ deleted — check what imported it (REVDEPS.md, IMPORTS.md)",
        ]
    lines = [f"📄 {cfg.relpath(path.resolve())}  ({kind})"]
    owner = cfg.host_or_user(path.resolve())

    if kind in ("module", "preset"):
        decls = declarations_in_file(path, cfg.namespace)
        if decls:
            consumers = consumers_of_namespaces(cfg, {d.namespace for d in decls})
            for d in sorted(decls, key=lambda x: x.namespace):
                cs = sorted(consumers.get(d.namespace, set()))
                if cs:
                    lines.append(f"   ↳ `{d.namespace}` → {', '.join(cs)}")
                elif d.default_enabled:
                    lines.append(
                        f"   ↳ `{d.namespace}` → default-enabled "
                        "(active wherever this module is imported)"
                    )
                else:
                    lines.append(f"   ↳ `{d.namespace}` → (no opt-ins detected)")
        # Files without options can still be imported as nixosModules.
        if kind == "preset":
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

    for i, p in enumerate(paths):
        if i:
            print()
        for line in report_for_path(cfg, p):
            print(line)
    return 0 if scan_ok else 1

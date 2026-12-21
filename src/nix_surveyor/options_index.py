"""OPTIONS.md: every option namespace, its declaration site, sub-options, and
the files that set it. A blast-radius lookup before changing a module."""

from __future__ import annotations

import sys
from collections import defaultdict
from pathlib import Path

from .config import Config
from .parse import (
    Declaration,
    consumer_paths_in_file,
    declarations_in_file,
    extract_imports_in_file,
    iter_nix_files,
)
from .render import header, write_doc


def module_to_hosts(cfg: Config) -> dict[Path, set[str]]:
    """Each file reachable from a host's default.nix through module and
    relative imports → the hosts that load it."""
    out: dict[Path, set[str]] = defaultdict(set)
    if not cfg.hosts_path.exists():
        return out
    for host_dir in sorted(p for p in cfg.hosts_path.iterdir() if p.is_dir()):
        entry = host_dir / "default.nix"
        if not entry.exists():
            continue
        seen: set[Path] = set()
        queue = [entry]
        while queue:
            cur = queue.pop()
            if cur in seen:
                continue
            seen.add(cur)
            for e in extract_imports_in_file(cur, cfg.input_kinds, cfg.users_dir):
                if e.kind == "module":
                    candidate = cfg.root / e.label
                elif e.kind == "local":
                    candidate = (cur.parent / e.label.removeprefix("./")).resolve()
                else:
                    continue
                if candidate.is_dir():
                    candidate /= "default.nix"
                elif e.kind == "local" and candidate.suffix != ".nix":
                    continue
                if candidate.exists():
                    out[candidate].add(host_dir.name)
                    queue.append(candidate)
    return out


def render(cfg: Config) -> str | None:
    ns = cfg.namespace
    decls: list[Declaration] = []
    for d in cfg.module_dirs:
        for f in iter_nix_files(d):
            decls.extend(declarations_in_file(f, ns))
    if not decls:
        return None

    file_to_paths: dict[Path, set[str]] = {}
    for d in cfg.consumer_dirs:
        for f in iter_nix_files(d):
            paths = consumer_paths_in_file(f, ns)
            if paths:
                file_to_paths[f] = paths

    namespace_consumers: dict[str, set[Path]] = defaultdict(set)
    for f, paths in file_to_paths.items():
        for decl in decls:
            if any(p == decl.namespace or p.startswith(decl.namespace + ".") for p in paths):
                namespace_consumers[decl.namespace].add(f)

    # A default-enabled option is active wherever its declaring file is loaded.
    loaded_by = module_to_hosts(cfg)

    by_top: dict[str, list[Declaration]] = defaultdict(list)
    for d in decls:
        top = d.namespace.removeprefix(f"{ns}.").split(".")[0]
        by_top[f"{ns}.{top}"].append(d)

    lines = [
        f"# `{ns}.*` Options Index",
        "",
        *header(cfg, "options"),
        "",
        (
            "Use this index to find (1) where an option is declared and (2) which "
            "hosts / users / presets set it (any value, `enable = false` included). "
            "Before editing a module, grep "
            "this file for the namespace to see the blast radius."
        ),
        "",
        f"**Declarations indexed:** {len(decls)}  ",
        f"**Consumer files scanned:** {len(file_to_paths)}",
        "",
        "---",
        "",
    ]

    for top in sorted(by_top):
        lines += [f"## `{top}`", ""]
        # Ties (two files extending one namespace) by file: rglob order isn't stable.
        for decl in sorted(by_top[top], key=lambda d: (d.namespace, cfg.relpath(d.file), d.line)):
            lines += [f"### `{decl.namespace}`", ""]
            lines.append(f"- **Declared:** `{cfg.relpath(decl.file)}:{decl.line}`")
            if decl.sub_options:
                opts = ", ".join(f"`{s}`" for s in decl.sub_options)
                lines.append(f"- **Sub-options:** {opts}")
            consumers = sorted(
                {cfg.consumer_label(f) for f in namespace_consumers.get(decl.namespace, set())}
            )
            if decl.default_enabled:
                hosts = sorted(loaded_by.get(decl.file, set()))
                if hosts:
                    host_labels = ", ".join(f"`host:{h}`" for h in hosts)
                    lines.append(f"- **Default-enabled.** Active on: {host_labels}")
                else:
                    lines.append("- **Default-enabled** (no hosts import the declaring file)")
                if consumers:
                    lines.append(
                        f"- **Explicit overrides:** {', '.join(f'`{c}`' for c in consumers)}"
                    )
            elif consumers:
                lines.append(f"- **Configured in:** {', '.join(f'`{c}`' for c in consumers)}")
            else:
                lines.append("- **Configured in:** _(not set anywhere)_")
            lines.append("")

    return "\n".join(lines) + "\n"


def run(cfg: Config) -> int:
    out = cfg.output("OPTIONS.md")
    text = render(cfg)
    if text is None:
        print(
            f"No {cfg.namespace}.* option declarations found — refusing to overwrite OPTIONS.md",
            file=sys.stderr,
        )
        return 1
    if not write_doc(cfg, out, text):
        return 1
    print(f"✅ Wrote {cfg.relpath(out)}")
    return 0

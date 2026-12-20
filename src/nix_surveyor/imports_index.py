"""IMPORTS.md: each host's top-level `imports = [ … ]`, sorted by kind, plus a
reverse index so "who imports X?" is one grep.

Complements OPTIONS.md: that covers opted-in options, this covers raw module
imports, including modules without options and inputs from other flakes.
"""

from __future__ import annotations

import sys
from collections import defaultdict

from .config import Config
from .parse import ImportEntry, extract_imports_in_file
from .render import header

# Render order of the kind buckets per host; stable for grep.
KIND_ORDER = ["module", "preset", "hardware", "user", "other", "local"]
KIND_LABEL = {
    "module": "Modules",
    "preset": "Presets",
    "hardware": "Hardware",
    "user": "Users",
    "local": "Local",
    "other": "Other inputs",
}


def collect_host_imports(cfg: Config) -> dict[str, list[ImportEntry]]:
    out: dict[str, list[ImportEntry]] = {}
    if not cfg.hosts_path.exists():
        return out
    for host_dir in sorted(p for p in cfg.hosts_path.iterdir() if p.is_dir()):
        entry_file = host_dir / "default.nix"
        if not entry_file.exists():
            # Hosts without a default.nix (nix-on-droid): first other file.
            candidates = sorted(p for p in host_dir.glob("*.nix") if p.name != "secrets.nix")
            if not candidates:
                continue
            entry_file = candidates[0]
        out[host_dir.name] = extract_imports_in_file(entry_file, cfg.input_kinds, cfg.users_dir)
    return out


def render(cfg: Config) -> str | None:
    host_imports = collect_host_imports(cfg)
    if not host_imports:
        return None

    reverse: dict[str, set[str]] = defaultdict(set)
    for host, entries in host_imports.items():
        for e in entries:
            reverse[e.label].add(host)

    # Custom kinds from input_kinds render after the built-in ones.
    extra_kinds = sorted({e.kind for es in host_imports.values() for e in es} - set(KIND_ORDER))

    lines = [
        "# Host Import Graph",
        "",
        *header(cfg, "imports"),
        "",
        (
            "Top-level imports per host, plus a reverse index. Use this alongside "
            f"`OPTIONS.md` — that one shows opted-in `{cfg.namespace}.*` options, this one "
            f"shows raw module imports (including modules with no `{cfg.namespace}.*` options)."
        ),
        "",
        f"**Hosts indexed:** {len(host_imports)}  ",
        f"**Distinct imports:** {len(reverse)}",
        "",
        "---",
        "",
        "## Per host",
        "",
    ]
    for host in sorted(host_imports):
        entries = host_imports[host]
        lines += [f"### `{host}`", ""]
        if not entries:
            lines += ["_(no imports detected — host may use a non-standard entry file)_", ""]
            continue
        by_kind: dict[str, list[str]] = defaultdict(list)
        for e in entries:
            by_kind[e.kind].append(e.label)
        for k in KIND_ORDER + extra_kinds:
            if k not in by_kind:
                continue
            items = sorted(set(by_kind[k]))
            label = KIND_LABEL.get(k, k.capitalize())
            lines.append(f"- **{label}:** {', '.join(f'`{x}`' for x in items)}")
        lines.append("")

    lines += ["## Reverse index — import → hosts", ""]
    for label in sorted(reverse):
        lines.append(f"- `{label}` ← {', '.join(sorted(reverse[label]))}")
    lines.append("")
    return "\n".join(lines)


def run(cfg: Config) -> int:
    out = cfg.output("IMPORTS.md")
    text = render(cfg)
    if text is None:
        print("No host imports found — refusing to overwrite IMPORTS.md", file=sys.stderr)
        return 1
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    print(f"✅ Wrote {cfg.relpath(out)}")
    return 0

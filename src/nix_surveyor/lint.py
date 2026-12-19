"""Switchboard conventions: hosts and users only set options, modules declare
them.

Errors (exit 2): a file under the hosts or users directory declares
`options.*`.

Warnings (exit 0, or 1 with --strict): a module declares options outside the
first-party namespaces and the known upstream ones. Deliberately lenient: it
surfaces drift without blocking legitimate patterns.
"""

from __future__ import annotations

import sys

from .config import Config
from .parse import any_options_decls_in_file, iter_nix_files


def check(cfg: Config) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    for label, root in (("host", cfg.hosts_path), ("user", cfg.users_path)):
        for f in iter_nix_files(root):
            for path, line in any_options_decls_in_file(f):
                errors.append(
                    f"{cfg.relpath(f)}:{line}: {label} file declares `options.{path}` "
                    "— move the declaration into a module"
                )
    allowed = cfg.first_party | cfg.upstream_namespaces
    first_party = ", ".join(f"`{n}.*`" for n in sorted(cfg.first_party))
    for root in cfg.module_dirs:
        for f in iter_nix_files(root):
            for path, line in any_options_decls_in_file(f):
                if path.split(".", 1)[0] in allowed:
                    continue
                warnings.append(
                    f"{cfg.relpath(f)}:{line}: declares `options.{path}` outside "
                    f"{first_party} or a known upstream namespace"
                )
    return errors, warnings


def run(cfg: Config, strict: bool) -> int:
    required = [cfg.hosts_path, cfg.users_path] + [
        d for d in cfg.module_dirs if d.is_relative_to(cfg.root)
    ]
    missing = [d for d in required if not d.is_dir()]
    if missing:
        for d in missing:
            print(f"❌ {d}: missing, nothing to lint", file=sys.stderr)
        return 2

    errors, warnings = check(cfg)
    if warnings:
        print(f"⚠️  {len(warnings)} warning(s):")
        for w in warnings:
            print(f"   {w}")
        print()
    if errors:
        print(f"❌ {len(errors)} error(s):")
        for e in errors:
            print(f"   {e}")
        return 2
    if strict and warnings:
        return 1
    if not warnings:
        print("✅ All Switchboard conventions satisfied.")
    else:
        print(
            f"✅ No hard errors. {len(warnings)} warning(s) to review "
            "(use --strict to fail on warnings)."
        )
    return 0

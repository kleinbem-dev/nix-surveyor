"""REVDEPS.md: which hosts and home-manager users load each module file.

Evaluated, not parsed: reads the module system's import graph (`graph` on each
nixosConfiguration and each home-manager user), so transitive imports through
other flakes and default.nix aggregators all count. Inputs whose owner is in
`revdeps.owners` are indexed per file, the rest per input.

Not covered: nixOnDroidConfigurations (no `graph`), flake-parts modules.
NIX_OVERRIDES (e.g. `--override-input secrets <dummy>`) is passed to every
nix call.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import shlex
import subprocess
import sys
from collections import defaultdict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Any

from .config import Config
from .render import header, write_doc

if TYPE_CHECKING:
    from .index import Survey

# Flattens a module graph to the files it loaded; anonymous modules share
# their file. A disabled module's imports aren't loaded through it, so the walk
# stops there. The home-manager user graphs sit behind the submodule's valueMeta.
APPLY = r"""
c: let
  flat =
    n:
    [ { inherit (n) file disabled; } ]
    ++ (if n.disabled then [ ] else builtins.concatMap flat n.imports);
  hm = c.options.home-manager.users.valueMeta.attrs or { };
in {
  nixos = builtins.concatMap flat c.graph;
  hm = builtins.mapAttrs (_: u: builtins.concatMap flat u.configuration.graph) hm;
}
"""

Loc = tuple[str, str]


class Nix:
    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self.overrides = shlex.split(os.environ.get("NIX_OVERRIDES", ""))

    def json(self, args: list[str], timeout: int = 600) -> Any:
        res = subprocess.run(
            # Determinate Nix's lazy trees give every call its own placeholder
            # store paths, so files from one couldn't be matched with inputs
            # from another. Upstream Nix only warns about the unknown setting.
            # no-link: lazy trees work as designed, nothing to fix upstream.
            ["nix", *args, *self.overrides, "--option", "lazy-trees", "false", "--json"],
            cwd=self.cfg.root,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        if res.returncode != 0:
            lines = [ln.strip() for ln in (res.stderr or "").strip().splitlines()]
            # The message sits above the source excerpt Nix prints last.
            errors = [ln for ln in lines if ln.startswith("error: ")]
            raise RuntimeError((errors or lines or [f"nix exited {res.returncode}"])[-1])
        return json.loads(res.stdout)


_BASE32 = "0123456789abcdfghijklmnpqrsvwxyz"


def store_path(nar_hash: str, name: str = "source") -> str:
    """Where Nix keeps a fetched tree with this NAR hash (`sha256-<base64>`).
    Computed here because `nix flake archive --dry-run`, which would print
    it, fails on a git checkout under Determinate Nix
    (upstream: DeterminateSystems/nix-src#879)."""
    algo, _, digest = nar_hash.partition("-")
    digest += "=" * (-len(digest) % 4)  # Nix also accepts it unpadded
    inner = f"source:{algo}:{base64.b64decode(digest).hex()}:/nix/store:{name}"
    folded = bytearray(20)
    for i, byte in enumerate(hashlib.sha256(inner.encode()).digest()):
        folded[i % 20] ^= byte
    n = int.from_bytes(folded, "little")
    return f"/nix/store/{''.join(_BASE32[(n >> (5 * i)) & 31] for i in reversed(range(32)))}-{name}"


def lock_tree(root: str, lock: dict) -> dict:
    """The `{path, inputs}` tree `nix flake archive` prints, from the root's
    store path and the lock. Like there, a `follows` is no entry of its own:
    its target is listed where it is locked."""

    def tree(node: str, parent: str, seen: frozenset[str]) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for name, child in sorted(lock["nodes"].get(node, {}).get("inputs", {}).items()):
            if not isinstance(child, str) or child in seen or child not in lock["nodes"]:
                continue
            locked = lock["nodes"][child].get("locked", {})
            # Without a NAR hash (a relative `path:` input) it lives in its
            # parent's tree; its own inputs are still fetched trees.
            path = (
                store_path(locked["narHash"], locked.get("name", "source"))
                if locked.get("narHash")
                else parent
            )
            out[name] = {"path": path, "inputs": tree(child, path, seen | {child})}
        return out

    return {"path": root, "inputs": tree(lock["root"], root, frozenset({lock["root"]}))}


def _lock_node(lock: dict, ref: str | list[str]) -> str | None:
    """The lock node an input refers to; a list is a `follows` path from the root."""
    if isinstance(ref, str):
        return ref
    node: str | None = lock["root"]
    for name in ref:
        step = lock["nodes"].get(node, {}).get("inputs", {}).get(name)
        node = None if step is None else _lock_node(lock, step)
    return node


def input_roots(cfg: Config, tree: dict, lock: dict) -> tuple[dict[str, str], set[str]]:
    """Store path → input label (the repo's name for itself), and the owned
    labels, nested inputs included. `tree` is `nix flake archive --dry-run --json`."""
    nodes = lock["nodes"]
    owned = {cfg.name}
    roots = {tree["path"]: cfg.name}
    # Breadth-first, so a followed input keeps its top-level name.
    queue: list[tuple[str, dict, str | None]] = [("", tree["inputs"], lock["root"])]
    while queue:
        prefix, inputs, node = queue.pop(0)
        node_inputs = nodes.get(node, {}).get("inputs", {})
        for name, sub in sorted(inputs.items()):
            label = f"{prefix}{name}"
            ref = node_inputs.get(name)
            child = None if ref is None else _lock_node(lock, ref)
            if roots.setdefault(sub["path"], label) == label and (
                nodes.get(child, {}).get("original", {}).get("owner") in cfg.owners
            ):
                owned.add(label)
            queue.append((f"{label}/", sub.get("inputs", {}), child))
    return roots, owned


def locate(cfg: Config, file: str, roots: dict[str, str]) -> Loc | None:
    """(input label, path inside it) for a store file, else None."""
    if not file.startswith("/nix/store/"):
        return None
    parts = file.split("/", 4)
    root = "/".join(parts[:4])
    if root not in roots or roots[root] in cfg.skip_inputs:
        return None
    path = parts[4] if len(parts) > 4 else ""
    # Modules declared inline in a flake output: "<file>, via option flake.x".
    if ", via option flake." in path:
        src, opt = path.split(", via option flake.", 1)
        path = f"{src}#{opt}"
    # A directory module. The flake's own tree is looked up in the checkout:
    # evaluating a git flake doesn't have to copy it to the store.
    # Only for the flake's root, the first one: an input may carry its name.
    elif os.path.isdir(file) or (root == next(iter(roots)) and (cfg.root / path).is_dir()):
        path = f"{path}/default.nix" if path else "default.nix"
    return roots[root], path


def _safe(fn: Callable[[str], Any], arg: str) -> Any:
    try:
        return fn(arg)
    except (RuntimeError, subprocess.SubprocessError, OSError) as e:
        return e


def fmt_consumers(consumers: set[str], all_hosts: set[str]) -> str:
    hosts = sorted(c for c in consumers if "@" not in c)
    users = sorted(consumers - set(hosts))
    parts = []
    if hosts:
        parts.append("all hosts" if set(hosts) == all_hosts else ", ".join(hosts))
    if users:
        parts.append("hm: " + ", ".join(users))
    return "; ".join(parts)


def discover(nix: Nix, cfg: Config) -> tuple[list[str], dict[str, str], set[str]]:
    """Host names, and input_roots() for the flake as locked."""
    hosts = nix.json(["eval", "--impure", ".#nixosConfigurations", "--apply", "builtins.attrNames"])
    # The lock as evaluated, so with NIX_OVERRIDES applied.
    meta = nix.json(["flake", "metadata"])
    lock = meta["locks"]
    return (hosts, *input_roots(cfg, lock_tree(meta["path"], lock), lock))


def eval_hosts(nix: Nix, hosts: list[str], apply: str) -> dict[str, Any]:
    """`apply` on each nixosConfiguration, four at a time; a host that fails
    maps to its exception."""

    def eval_host(host: str) -> Any:
        return nix.json(["eval", "--impure", f".#nixosConfigurations.{host}", "--apply", apply])

    with ThreadPoolExecutor(max_workers=4) as pool:
        return dict(zip(hosts, pool.map(lambda h: _safe(eval_host, h), hosts), strict=True))


DISCOVER_ERRORS = (RuntimeError, subprocess.SubprocessError, OSError, ValueError, KeyError)


def gather(
    cfg: Config,
) -> tuple[list[str], dict[Loc, set[str]], dict[Loc, set[str]], set[str]] | None:
    """Hosts, loaded and disabled files with their consumers, owned labels.
    None, with the reasons on stderr, when a host fails to evaluate."""
    nix = Nix(cfg)
    try:
        hosts, roots, owned = discover(nix, cfg)
    except DISCOVER_ERRORS as e:
        print(f"❌ revdeps: {e}", file=sys.stderr)
        return None

    files: dict[Loc, set[str]] = defaultdict(set)
    disabled: dict[Loc, set[str]] = defaultdict(set)
    failed: dict[str, str] = {}

    for host, res in eval_hosts(nix, hosts, APPLY).items():
        if isinstance(res, Exception):
            failed[host] = str(res)
            continue
        graphs = [(host, res["nixos"])] + [(f"{u}@{host}", g) for u, g in sorted(res["hm"].items())]
        for consumer, graph in graphs:
            for node in graph:
                loc = locate(cfg, node["file"], roots)
                if loc is None:
                    continue
                (disabled if node["disabled"] else files)[loc].add(consumer)

    for host, msg in sorted(failed.items()):
        print(f"❌ revdeps: {host}: {msg}", file=sys.stderr)
    return None if failed else (hosts, files, disabled, owned)


def run(cfg: Config, survey: Survey | None = None) -> int:
    """From `survey` when the caller evaluated one, else from the module
    graphs alone, which also works where the option walk fails."""
    if survey is not None:
        hosts, files, disabled, owned = survey.hosts, survey.files, survey.disabled, survey.owned
    else:
        found = gather(cfg)
        # A partial index would read as "nothing else loads this"; keep the old one.
        if found is None:
            print(
                "Some hosts failed to evaluate — refusing to overwrite REVDEPS.md", file=sys.stderr
            )
            return 1
        hosts, files, disabled, owned = found
    if not files:
        print("No module graphs evaluated — refusing to overwrite REVDEPS.md", file=sys.stderr)
        return 1

    out = cfg.output("REVDEPS.md")
    if not write_doc(cfg, out, render(cfg, hosts, files, disabled, owned)):
        return 1
    print(f"✅ Wrote {cfg.relpath(out)} ({len(hosts)} hosts, {len(files)} files)")
    return 0


def render(
    cfg: Config,
    hosts: list[str],
    files: dict[Loc, set[str]],
    disabled: dict[Loc, set[str]],
    owned: set[str],
) -> str:
    ok_hosts = set(hosts)
    by_input: dict[str, set[str]] = defaultdict(set)
    for (label, _), consumers in files.items():
        by_input[label] |= consumers

    lines = [
        "# Module Reverse Dependencies",
        "",
        *header(cfg, "revdeps"),
        "",
        (
            "Which hosts (and home-manager `user@host`s) load each module file, read from the "
            "evaluated module graph. Unlike `IMPORTS.md` this includes transitive imports. "
            "Grep a path to see who a change reaches. nix-on-droid hosts are not covered."
        ),
        "",
        f"**Hosts evaluated:** {len(hosts)}  ",
        f"**Files indexed:** {len({loc for loc in (*files, *disabled) if loc[0] in owned})}",
        "",
        "## Inputs → consumers",
        "",
    ]
    for label in sorted(by_input):
        if label in cfg.omit_inputs:
            continue
        lines.append(f"- `{label}` ← {fmt_consumers(by_input[label], ok_hosts)}")
    lines.append("")

    for label in sorted(owned):
        paths = sorted({p for (lbl, p) in [*files, *disabled] if lbl == label})
        if not paths:
            continue
        lines += [f"## `{label}`", ""]
        for path in paths:
            loaded_by = fmt_consumers(files.get((label, path), set()), ok_hosts)
            off = disabled.get((label, path))
            mark = f" _(disabledModules: {fmt_consumers(off, ok_hosts)})_" if off else ""
            lines.append(f"- `{path}` ← {loaded_by or '—'}{mark}")
        lines.append("")

    loaded = {p for (lbl, p) in files if lbl == cfg.name}
    unused = sorted(
        f.relative_to(cfg.root).as_posix()
        for d in cfg.unused_scan
        for f in (cfg.root / d).rglob("*.nix")
        if f.relative_to(cfg.root).as_posix() not in loaded
    )
    if unused:
        lines += [
            f"## Unused in {cfg.name}",
            "",
            (
                f"Files under {', '.join(f'`{d}/`' for d in cfg.unused_scan)} that no evaluated "
                "host or user loads: nix-on-droid or colmena-only modules, data files read with a "
                "plain `import`, or dead code."
            ),
            "",
        ]
        lines += [f"- `{p}`" for p in unused]
        lines.append("")

    return "\n".join(lines)

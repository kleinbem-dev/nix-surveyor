"""OPTIONS.md: the evaluated options by feature, where each is declared, who
sets it and where it is switched on. A blast-radius lookup before changing a
module; surveyor-index.json has the same per option."""

from __future__ import annotations

import sys
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from .config import Config
from .index import FILENAME, Survey, show_path, split_path
from .render import header, write_doc
from .revdeps import fmt_consumers


def namespace_of(loc: list[str], namespaces: list[list[str]]) -> list[str]:
    """The longest indexed namespace `loc` is under."""
    return max((ns for ns in namespaces if loc[: len(ns)] == ns), key=len, default=loc[:1])


def _evaluated(options: dict[str, Any], loc: list[str]) -> bool:
    """An option whose setters are known: not an element option."""
    return (options.get(show_path(loc)) or {}).get("set_by") is not None


def group_of(loc: list[str], root: int, options: dict[str, Any]) -> list[str]:
    """The feature an option belongs to: the outermost attribute set below the
    namespace that has an `enable` option. Without one, an element option
    (`sites.<name>.root`) goes with the option that holds it (`sites`), any
    other with the set it is in. An option right below the namespace is its
    own group. An element's own `enable` makes no feature: it was never
    evaluated."""
    for n in range(root + 1, len(loc)):
        if _evaluated(options, [*loc[:n], "enable"]):
            return loc[:n]
    if not _evaluated(options, loc):
        for n in range(len(loc) - 1, root, -1):
            if _evaluated(options, loc[:n]):
                return group_of(loc[:n], root, options)
    return loc[:-1] if len(loc) > root + 1 else loc


def consumer(cfg: Config, file: str) -> str:
    """`host:<name>`, `user:<name>` or `<kind>:<path>` for an indexed
    `<input>/<path>`, where the input is the repo or a sibling checkout."""
    name, _, path = file.partition("/")
    if name == cfg.name:
        return cfg.consumer_label(cfg.root / path)
    if name in cfg.siblings:
        return cfg.consumer_label(cfg.workspace / file)
    return file


@dataclass
class Feature:
    # Listed as sub-options.
    options: list[list[str]] = field(default_factory=list)
    # Submodule options holding them, read for declarations and setters only:
    # a function or an import that defines one is known at this level alone.
    containers: list[str] = field(default_factory=list)

    @property
    def paths(self) -> list[str]:
        return [*(show_path(loc) for loc in self.options), *self.containers]


def features(document: dict[str, Any]) -> dict[tuple[str, ...], Feature]:
    """Feature group → what is in it."""
    options: dict[str, Any] = document["options"]
    namespaces = [ns.split(".") for ns in document["namespaces"]]
    locs = {path: split_path(path) for path in options}
    parents = {show_path(loc[:n]) for loc in locs.values() for n in range(1, len(loc))}
    groups: dict[tuple[str, ...], Feature] = defaultdict(Feature)
    containers: list[list[str]] = []
    for path, loc in locs.items():
        # A submodule that only holds other options: they say all there is.
        if options[path]["type"] == "submodule" and path in parents:
            containers.append(loc)
            continue
        root = len(namespace_of(loc, namespaces))
        groups[tuple(group_of(loc, root, options))].options.append(loc)
    for loc in containers:
        # Only inside a feature with a switch, or as that feature itself: what
        # sets `my.apps` as a whole belongs to none of the apps.
        root = len(namespace_of(loc, namespaces))
        for n in range(root + 1, len(loc) + 1):
            if _evaluated(options, [*loc[:n], "enable"]) and tuple(loc[:n]) in groups:
                groups[tuple(loc[:n])].containers.append(show_path(loc))
                break
    return dict(groups)


def declared_in(options: dict[str, Any], paths: list[str]) -> dict[str, int]:
    """File → the first line where it declares one of `paths` (0: unknown)."""
    declared: dict[str, int] = {}
    for path in paths:
        for d in options[path]["declared"]:
            file, _, line = d.rpartition(":")
            if not line.isdigit():
                file, line = d, "0"
            declared[file] = min(declared.get(file, int(line)), int(line))
    return declared


def usage(
    cfg: Config, document: dict[str, Any], group: tuple[str, ...], paths: list[str]
) -> tuple[list[str] | None, str | None]:
    """Who sets an option of the group (None: only element options, nobody
    tracks those), and where its `enable` is true (None: no such switch)."""
    options: dict[str, Any] = document["options"]
    tracked = [options[p]["set_by"] for p in paths if options[p]["set_by"] is not None]
    setters = sorted({consumer(cfg, f) for by in tracked for f in by}) if tracked else None
    switch = options.get(show_path([*group, "enable"])) or options.get(show_path(list(group)), {})
    if switch.get("set_by") is None or "true_on" not in switch:
        return setters, None
    return setters, fmt_consumers(set(switch["true_on"]), set(document["hosts"]))


def render(cfg: Config, document: dict[str, Any]) -> str:
    options: dict[str, Any] = document["options"]
    namespaces = [ns.split(".") for ns in document["namespaces"]]
    hosts = set(document["hosts"])

    groups = features(document)
    tops: dict[tuple[str, ...], set[tuple[str, ...]]] = defaultdict(set)
    for group in groups:
        root = len(namespace_of(list(group), namespaces))
        tops[group[: root + 1]].add(group)

    title = ", ".join(f"`{ns}.*`" for ns in document["namespaces"])
    lines = [
        f"# {title} Options Index",
        "",
        *header(cfg, "options"),
        "",
        (
            "Use this index to find (1) where an option is declared, (2) which files set it "
            "(any value, `enable = false` included) and (3) where it is enabled. Before editing "
            "a module, grep this file for the namespace to see the blast radius. Read from the "
            f"evaluated hosts; `{cfg.relpath(cfg.output(FILENAME))}` has the same "
            "per option. An option that only a module no host loads declares is not listed."
        ),
        "",
        f"**Options indexed:** {len(options)} in {len(groups)} groups  ",
        f"**Hosts evaluated:** {len(hosts)}",
    ]
    if unread := document["unread_values"]:
        lines += [
            "",
            (
                f"**Incomplete:** on {', '.join(f'`{h}`' for h in unread)} a value didn't "
                "evaluate, so **Enabled on** lacks them for options inside submodules."
            ),
        ]
    lines += ["", "---", ""]

    for top in sorted(tops):
        lines += [f"## `{show_path(list(top))}`", ""]
        for group in sorted(tops[top]):
            name = show_path(list(group))
            feature = groups[group]
            lines += [f"### `{name}`", ""]

            declared = declared_in(options, feature.paths)
            sites = ", ".join(f"`{f}:{n}`" if n else f"`{f}`" for f, n in sorted(declared.items()))
            lines.append(f"- **Declared:** {sites or '_(unknown)_'}")

            subs = sorted(
                show_path(loc[len(group) :]) for loc in feature.options if tuple(loc) != group
            )
            if subs:
                lines.append(f"- **Sub-options:** {', '.join(f'`{s}`' for s in subs)}")

            setters, enabled = usage(cfg, document, group, feature.paths)
            if setters:
                lines.append(f"- **Configured in:** {', '.join(f'`{c}`' for c in setters)}")
            elif setters is None:
                lines.append("- **Configured in:** _(per element, not tracked)_")
            else:
                lines.append("- **Configured in:** _(not set anywhere)_")
            if enabled is not None:
                lines.append(f"- **Enabled on:** {enabled or '_(nowhere)_'}")
            lines.append("")

    return "\n".join(lines) + "\n"


def run(cfg: Config, survey: Survey | None) -> int:
    if survey is None:
        print("Evaluation failed — refusing to overwrite OPTIONS.md", file=sys.stderr)
        return 1
    out = cfg.output("OPTIONS.md")
    if not write_doc(cfg, out, render(cfg, survey.document)):
        return 1
    print(f"✅ Wrote {cfg.relpath(out)}")
    return 0

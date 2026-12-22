"""OPTIONS.md: the evaluated options by feature, where each is declared, who
sets it and where it is switched on. A blast-radius lookup before changing a
module; surveyor-index.json has the same per option."""

from __future__ import annotations

import sys
from collections import defaultdict
from typing import Any

from .config import Config
from .index import FILENAME, Survey, show_path, split_path
from .render import header, write_doc
from .revdeps import fmt_consumers


def namespace_of(loc: list[str], namespaces: list[list[str]]) -> list[str]:
    """The longest indexed namespace `loc` is under."""
    return max((ns for ns in namespaces if loc[: len(ns)] == ns), key=len, default=loc[:1])


def group_of(loc: list[str], root: int, options: dict[str, Any]) -> list[str]:
    """The feature an option belongs to: the outermost attribute set below the
    namespace that has an `enable` option. Without one, an element option
    (`sites.<name>.root`) goes with the option that holds it (`sites`), any
    other with the set it is in. An option right below the namespace is its
    own group."""
    for n in range(root + 1, len(loc)):
        if show_path([*loc[:n], "enable"]) in options:
            return loc[:n]
    if options[show_path(loc)]["set_by"] is None:
        for n in range(len(loc) - 1, root, -1):
            if (options.get(show_path(loc[:n])) or {}).get("set_by") is not None:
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


def render(cfg: Config, document: dict[str, Any]) -> str:
    options: dict[str, Any] = document["options"]
    namespaces = [ns.split(".") for ns in document["namespaces"]]
    hosts = set(document["hosts"])

    groups: dict[tuple[str, ...], list[list[str]]] = defaultdict(list)
    tops: dict[tuple[str, ...], set[tuple[str, ...]]] = defaultdict(set)
    locs = {path: split_path(path) for path in options}
    parents = {show_path(loc[:n]) for loc in locs.values() for n in range(1, len(loc))}
    for path, loc in locs.items():
        # A submodule that only holds other options: they say all there is.
        if options[path]["type"] == "submodule" and path in parents:
            continue
        root = len(namespace_of(loc, namespaces))
        group = tuple(group_of(loc, root, options))
        groups[group].append(loc)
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
            "per option."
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
            members = {show_path(loc): loc for loc in groups[group]}
            lines += [f"### `{name}`", ""]

            # One line per file: the first place it declares something here.
            declared: dict[str, int] = {}
            for path in members:
                for d in options[path]["declared"]:
                    file, _, line = d.rpartition(":")
                    if not line.isdigit():
                        file, line = d, "0"
                    declared[file] = min(declared.get(file, int(line)), int(line))
            sites = ", ".join(f"`{f}:{n}`" if n else f"`{f}`" for f, n in sorted(declared.items()))
            lines.append(f"- **Declared:** {sites or '_(unknown)_'}")

            subs = sorted(
                show_path(loc[len(group) :]) for loc in members.values() if tuple(loc) != group
            )
            if subs:
                lines.append(f"- **Sub-options:** {', '.join(f'`{s}`' for s in subs)}")

            setters = sorted(
                {consumer(cfg, f) for path in members for f in options[path]["set_by"] or {}}
            )
            if setters:
                lines.append(f"- **Configured in:** {', '.join(f'`{c}`' for c in setters)}")
            else:
                lines.append("- **Configured in:** _(not set anywhere)_")

            switch = options.get(show_path([*group, "enable"]), options.get(name, {}))
            if "true_on" in switch:
                on = fmt_consumers(set(switch["true_on"]), hosts)
                lines.append(f"- **Enabled on:** {on or '_(nowhere)_'}")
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

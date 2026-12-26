"""`nix-surveyor.toml`: where a flake keeps its modules, hosts and users.

Paths are relative to the directory holding the file. A path starting with
`../` names a sibling checkout: it resolves against the workspace, which is
the repo's parent, or the parent of `<repo>.ws/` when run from a jj workspace
at `<repo>.ws/<name>/`.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field, replace
from pathlib import Path

CONFIG_NAME = "nix-surveyor.toml"

# Namespaces of nixpkgs and common module sets that modules may extend.
DEFAULT_UPSTREAM_NAMESPACES = frozenset(
    {
        "services",
        "programs",
        "systemd",
        "security",
        "boot",
        "networking",
        "nix",
        "hardware",
        "environment",
        "virtualisation",
        "sops",
        "fileSystems",
        "swapDevices",
        "system",
        "users",
        "fonts",
        "time",
        "i18n",
        "console",
        "location",
        "sound",
        "xdg",
        "home",
        "wayland",
        "qt",
    }
)


class ConfigError(Exception):
    """The config file is missing or malformed."""


@dataclass(frozen=True)
class Config:
    root: Path
    name: str
    workspace: Path
    namespace: str = "my"
    first_party: frozenset[str] = frozenset({"my"})
    module_dirs: tuple[Path, ...] = ()
    consumer_dirs: tuple[Path, ...] = ()
    hosts_dir: str = "hosts"
    users_dir: str = "users"
    output_dir: Path = Path("docs")
    regenerate_hint: str = "nix-surveyor docs"
    # flake input name -> import kind ("preset", "hardware", ...)
    input_kinds: dict[str, str] = field(default_factory=dict)
    # sibling checkout name -> kind, for impact classification and scanning
    siblings: dict[str, str] = field(default_factory=dict)
    upstream_namespaces: frozenset[str] = DEFAULT_UPSTREAM_NAMESPACES
    owners: frozenset[str] = frozenset()
    omit_inputs: frozenset[str] = frozenset({"nixpkgs"})
    skip_inputs: frozenset[str] = frozenset()
    unused_scan: tuple[str, ...] = ()
    index_namespaces: tuple[str, ...] = ("my",)

    @property
    def hosts_path(self) -> Path:
        return self.root / self.hosts_dir

    @property
    def users_path(self) -> Path:
        return self.root / self.users_dir

    def output(self, filename: str) -> Path:
        return self.output_dir / filename

    def resolve(self, p: str) -> Path:
        if p.startswith("../"):
            return self.workspace / p[3:]
        return self.root / p

    def rel(self, path: Path) -> Path:
        """`<name>/…` inside the repo, workspace-relative for siblings,
        unchanged otherwise."""
        try:
            return Path(self.name) / path.relative_to(self.root)
        except ValueError:
            try:
                return path.relative_to(self.workspace)
            except ValueError:
                return path

    def relpath(self, path: Path) -> str:
        return self.rel(path).as_posix()

    def host_or_user(self, path: Path) -> tuple[str, str] | None:
        """("host" | "user", name) for a path under the hosts or users
        directory, which may be nested (`systems/x86_64-linux`)."""
        for kind, base in (("host", self.hosts_path), ("user", self.users_path)):
            if path != base and path.is_relative_to(base):
                return kind, path.relative_to(base).parts[0]
        return None

    def consumer_label(self, path: Path) -> str:
        """`host:<name>`, `user:<name>`, `<kind>:<path>` for a sibling."""
        if owner := self.host_or_user(path):
            return f"{owner[0]}:{owner[1]}"
        rel = self.rel(path)
        parts = rel.parts
        if parts and parts[0] in self.siblings:
            return f"{self.siblings[parts[0]]}:{rel.as_posix()}"
        return rel.as_posix()


def workspace_of(root: Path) -> Path:
    parent = root.parent
    return parent.parent if parent.name.endswith(".ws") else parent


def find_config(start: Path) -> Path:
    for d in (start, *start.parents):
        if (d / CONFIG_NAME).is_file():
            return d / CONFIG_NAME
    raise ConfigError(f"no {CONFIG_NAME} in {start} or its parents")


def _strs(data: dict, key: str, default: tuple[str, ...] = ()) -> tuple[str, ...]:
    v = data.get(key, list(default))
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise ConfigError(f"{key}: expected a list of strings")
    return tuple(v)


def _section(data: dict, key: str) -> dict:
    v = data.get(key, {})
    if not isinstance(v, dict):
        raise ConfigError(f"{key}: expected a table")
    return v


def _table(data: dict, key: str) -> dict[str, str]:
    v = data.get(key, {})
    if not isinstance(v, dict) or not all(isinstance(x, str) for x in v.values()):
        raise ConfigError(f"{key}: expected a table of strings")
    return dict(v)


def load(path: Path) -> Config:
    path = path.resolve()
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise ConfigError(f"{path}: {e}") from e

    root = path.parent
    namespace = data.get("namespace", "my")
    lint = _section(data, "lint")
    revdeps = _section(data, "revdeps")
    impact = _section(data, "impact")
    imports = _section(data, "imports")
    first_party = _strs(lint, "first_party", (namespace,))

    cfg = Config(
        root=root,
        name=data.get("name", root.name),
        workspace=workspace_of(root),
        namespace=namespace,
        hosts_dir=data.get("hosts_dir", "hosts"),
        users_dir=data.get("users_dir", "users"),
        regenerate_hint=data.get("regenerate_hint", "nix-surveyor docs"),
        input_kinds=_table(imports, "input_kinds"),
        siblings=_table(impact, "siblings"),
        owners=frozenset(_strs(revdeps, "owners")),
        omit_inputs=frozenset(_strs(revdeps, "omit_inputs", ("nixpkgs",))),
        skip_inputs=frozenset(_strs(revdeps, "skip_inputs")),
        unused_scan=_strs(revdeps, "unused_scan"),
        first_party=frozenset(first_party),
        index_namespaces=_strs(_section(data, "index"), "namespaces", first_party),
        upstream_namespaces=DEFAULT_UPSTREAM_NAMESPACES
        | frozenset(_strs(lint, "extra_namespaces")),
    )
    hosts_path = cfg.hosts_path.resolve()
    users_path = cfg.users_path.resolve()
    if hosts_path.is_relative_to(users_path) or users_path.is_relative_to(hosts_path):
        raise ConfigError(f"{path}: hosts_dir and users_dir must not overlap")
    return replace(
        cfg,
        module_dirs=tuple(cfg.resolve(p) for p in _strs(data, "module_dirs")),
        consumer_dirs=tuple(cfg.resolve(p) for p in _strs(data, "consumer_dirs")),
        output_dir=cfg.resolve(data.get("output_dir", "docs")),
    )

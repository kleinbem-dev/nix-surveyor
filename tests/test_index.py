"""`index`: the Nix expression against a real module evaluation (needs
`nix-instantiate` and nixpkgs' `lib`), and the merge of its per-host results."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from nix_surveyor import impact, index, options_index, revdeps
from nix_surveyor.cli import main
from nix_surveyor.config import ConfigError, load

# The package build sets this, so the evaluation tests can't be skipped there.
LIB_ENV = "NIX_SURVEYOR_TEST_LIB"

CONFIG = """
name = "fleet-config"
regenerate_hint = "just docs"

[impact.siblings]
presets = "preset"

[revdeps]
owners = ["acme"]
skip_inputs = ["secrets"]
"""


PRESETS_HASH = "sha256-ScVeacHJmdvly+PmtF2aEerHQc0kOCRNZB7sbpBW1aY="
LOCK = {
    "root": "root",
    "nodes": {
        "root": {"inputs": {"presets": "presets"}},
        "presets": {"original": {"owner": "acme"}, "locked": {"narHash": PRESETS_HASH}},
    },
}


def write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    """A repo root with a config and a lock that owns the `presets` input."""
    root = tmp_path / "fleet-config"
    write(root, {"nix-surveyor.toml": CONFIG})
    return root


MODULES = {
    "host.nix": """
{ config, lib, ... }:
{
  imports = [ ./modules/web.nix ./modules/apps.nix ./modules/off.nix ./extra.nix ];
  disabledModules = [ ./modules/off.nix ];

  options.home-manager.users = lib.mkOption {
    default = { };
    type = lib.types.attrsOf (lib.types.submoduleWith { modules = [ ./hm/shell.nix ]; });
  };

  config = {
    my.web.enable = true;
    my.sites.blog.root = "/srv";
    my.box.config.size = lib.mkForce 2;
    # Switched off, and its value doesn't evaluate.
    my.apps.runner = {
      enable = false;
      tokenFile = config.nope.missing;
    };
    home-manager.users.ann.modules.shell.enable = true;
  };
}
""",
    "extra.nix": """
{ config, lib, ... }:
{
  my.web.port = lib.mkIf false 8080;
  my.box.label = "b";
  my.apps = lib.mkMerge [
    (lib.mkIf config.my.web.enable { cache.enable = lib.mkDefault true; })
    (lib.mkIf false { runner.enable = true; })
    { runner.tokenFile = lib.mkIf false "/never"; }
  ];
}
""",
    "modules/web.nix": """
{ lib, ... }:
{
  options.my.web = {
    enable = lib.mkEnableOption "web";
    port = lib.mkOption {
      type = lib.types.port;
      default = 80;
    };
  };
  options.my.sites = lib.mkOption {
    default = { };
    type = lib.types.attrsOf (
      lib.types.submodule { options.root = lib.mkOption { type = lib.types.str; }; }
    );
  };
  options.my.pre = lib.mkOption {
    default = { level = 3; };
    type = lib.types.submodule {
      options.level = lib.mkOption { type = lib.types.int; default = 0; };
    };
  };
  options.my.box = lib.mkOption {
    default = { };
    type = lib.types.submoduleWith {
      modules = [
        {
          options.size = lib.mkOption { type = lib.types.int; default = 1; };
          options.label = lib.mkOption { type = lib.types.str; default = ""; };
        }
      ];
    };
  };
}
""",
    "modules/apps.nix": """
{ lib, ... }:
{
  options.my.apps = lib.mkOption {
    default = { };
    type = lib.types.submoduleWith {
      shorthandOnlyDefinesConfig = true;
      modules = [
        {
          options.runner = {
            enable = lib.mkEnableOption "runner";
            tokenFile = lib.mkOption { type = lib.types.str; default = ""; };
          };
          options.cache.enable = lib.mkEnableOption "cache";
        }
      ];
    };
  };
}
""",
    "modules/off.nix": "{ imports = [ ./never.nix ]; }\n",
    "modules/never.nix": "{ }\n",
    "hm/shell.nix": """
{ lib, ... }:
{
  options.modules.shell.enable = lib.mkEnableOption "shell";
}
""",
}


def nixpkgs_lib() -> str:
    """nixpkgs' `lib` directory, or skip. Never skips where the build asks for
    the test by setting LIB_ENV."""
    required = LIB_ENV in os.environ
    if shutil.which("nix-instantiate") is None:
        if required:
            pytest.fail("nix-instantiate not on PATH")
        pytest.skip("nix-instantiate not on PATH")
    if required:
        return os.environ[LIB_ENV]
    found = subprocess.run(
        ["nix-instantiate", "--find-file", "nixpkgs"], capture_output=True, text=True, check=False
    )
    if found.returncode != 0:
        pytest.skip(f"no nixpkgs on NIX_PATH and {LIB_ENV} unset")
    return found.stdout.strip() + "/lib"


def evaluate(
    tmp: Path,
    modules: dict[str, str],
    namespaces: tuple[str, ...],
    submodule_values: bool = True,
) -> subprocess.CompletedProcess[str]:
    """`index.nix` applied to `modules` evaluated with nixpkgs' `lib`."""
    lib = nixpkgs_lib()
    root = tmp / "cfg"
    write(root, modules)
    expr = (
        f"let lib = import {lib}; in "
        f"{index.apply_expr(namespaces, submodule_values)} "
        f"(lib.evalModules {{ modules = [ {root}/host.nix ]; }})"
    )
    # A private store and state dir: the build sandbox has no /nix/var.
    env = {
        **os.environ,
        "HOME": str(tmp),
        "NIX_STORE_DIR": str(tmp / "store"),
        "NIX_STATE_DIR": str(tmp / "state"),
        "NIX_LOG_DIR": str(tmp / "log"),
        "NIX_CONF_DIR": str(tmp / "etc"),
    }
    env.pop("NIX_REMOTE", None)
    res = subprocess.run(
        ["nix-instantiate", "--eval", "--strict", "--json", "--expr", expr],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    # File names relative to the fixture root.
    return subprocess.CompletedProcess(
        res.args, res.returncode, res.stdout.replace(f"{root}/", ""), res.stderr
    )


@pytest.fixture(scope="module")
def survey(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    res = evaluate(
        tmp_path_factory.mktemp("index"), MODULES, ("my.web", "my", "modules", "absent.x")
    )
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


def by_path(options: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {".".join(o["loc"]): o for o in options}


def test_expr_top_level_options(survey: dict[str, Any]):
    opts = by_path(survey["nixos"]["options"])
    enable = opts["my.web.enable"]
    assert enable["type"] == "bool"
    assert enable["value"] is True
    assert enable["files"] == ["host.nix"]
    assert enable["declarations"] == ["modules/web.nix"]
    assert enable["positions"] == [{"file": "modules/web.nix", "line": 5}]
    # Only the default applies: a switched-off mkIf is no setter, nor is the default.
    assert opts["my.web.port"]["files"] == []
    assert opts["my.web.port"]["value"] is None
    assert not any(p.startswith("absent") for p in opts)


def test_expr_submodule_setters_without_forcing_values(survey: dict[str, Any]):
    opts = by_path(survey["nixos"]["options"])
    # Raw lists: one entry per definition, the merge de-duplicates.
    assert set(opts["my.apps"]["files"]) == {"extra.nix", "host.nix"}
    # host.nix's value for tokenFile doesn't evaluate. extra.nix's mkIf false
    # around the attribute still counts as a write; the one around its whole
    # definition of my.apps doesn't.
    assert sorted(opts["my.apps.runner.tokenFile"]["files"]) == ["extra.nix", "host.nix"]
    assert opts["my.apps.runner.enable"]["files"] == ["host.nix"]
    assert opts["my.apps.runner.enable"]["value"] is False
    assert opts["my.apps.cache.enable"]["files"] == ["extra.nix"]
    assert opts["my.apps.cache.enable"]["value"] is True
    assert opts["my.apps.cache.enable"]["positions"][0]["file"] == "modules/apps.nix"


def test_expr_submodule_with_config_key(survey: dict[str, Any]):
    opts = by_path(survey["nixos"]["options"])
    assert opts["my.box.size"]["files"] == ["host.nix"]
    assert opts["my.box.label"]["files"] == ["extra.nix"]


def test_expr_submodule_default_is_no_setter(survey: dict[str, Any]):
    opts = by_path(survey["nixos"]["options"])
    assert opts["my.pre"]["files"] == []
    assert opts["my.pre.level"]["files"] == []


def test_expr_namespace_inside_a_submodule(tmp_path: Path):
    res = evaluate(tmp_path, MODULES, ("my.apps.runner", "my.apps.nope", "my.web.enable.x"))
    assert res.returncode == 0, res.stderr
    opts = by_path(json.loads(res.stdout)["nixos"]["options"])
    assert set(opts) == {"my.apps.runner.enable", "my.apps.runner.tokenFile"}
    assert opts["my.apps.runner.enable"]["files"] == ["host.nix"]


def test_expr_boolean_that_does_not_evaluate(tmp_path: Path):
    """It fails the evaluation, uncatchably; without submodule values the
    host is indexed all the same."""
    broken = {
        **MODULES,
        "host.nix": MODULES["host.nix"].replace("enable = false;", "enable = config.nope.missing;"),
    }
    assert broken != MODULES
    res = evaluate(tmp_path, broken, ("my",))
    assert res.returncode != 0
    assert "attribute 'nope' missing" in res.stderr
    res = evaluate(tmp_path, broken, ("my",), submodule_values=False)
    assert res.returncode == 0, res.stderr
    opts = by_path(json.loads(res.stdout)["nixos"]["options"])
    assert opts["my.apps.runner.enable"]["files"] == ["host.nix"]
    assert opts["my.apps.runner.enable"]["value"] is None
    assert opts["my.apps.cache.enable"]["value"] is None
    assert opts["my.web.enable"]["value"] is True


def test_expr_element_options_are_declared_only(survey: dict[str, Any]):
    opts = by_path(survey["nixos"]["options"])
    assert opts["my.sites"]["files"] == ["host.nix"]
    root = opts["my.sites.<name>.root"]
    assert root["files"] is None
    assert root["positions"][0]["file"] == "modules/web.nix"


def test_expr_module_files_and_users(survey: dict[str, Any]):
    files = {f["file"]: f["disabled"] for f in survey["nixos"]["files"]}
    assert files["modules/web.nix"] is False
    assert files["modules/off.nix"] is True
    # A disabled module's imports aren't loaded through it.
    assert "modules/never.nix" not in files
    ann = survey["hm"]["ann"]
    assert "hm/shell.nix" in {f["file"] for f in ann["files"]}
    shell = by_path(ann["options"])["modules.shell.enable"]
    assert shell["value"] is True
    assert shell["files"] == ["host.nix"]


ROOTS = {
    "/nix/store/aaa-source": "fleet-config",
    revdeps.store_path(PRESETS_HASH): "presets",
    "/nix/store/ccc-source": "nixpkgs",
    "/nix/store/ddd-source": "secrets",
}
A, P = "/nix/store/aaa-source", revdeps.store_path(PRESETS_HASH)


def option(path: str, **kw: Any) -> dict[str, Any]:
    return {
        "loc": path.split("."),
        "type": "bool",
        "declarations": [f"{A}/modules/web.nix"],
        "positions": [{"file": f"{A}/modules/web.nix", "line": 3}],
        "files": [],
        "value": None,
        **kw,
    }


def node(file: str, disabled: bool = False) -> dict[str, Any]:
    return {"file": file, "disabled": disabled}


def results() -> dict[str, Any]:
    return {
        "alpha": {
            "nixos": {
                "files": [
                    node(f"{A}/modules/web.nix"),
                    node(f"{P}/cache.nix", disabled=True),
                    node("/nix/store/ccc-source/nixos/x.nix"),
                    node("/nix/store/ddd-source/s.nix"),
                ],
                "options": [
                    option(
                        "my.web.enable",
                        files=[f"{A}/hosts/alpha/default.nix", "/nix/store/ddd-source/s.nix"],
                        value=True,
                    ),
                    option(
                        "my.cache.enable",
                        declarations=["<unknown-file>"],
                        positions=[
                            {"file": f"{P}/cache.nix", "line": 2},
                            {"file": f"{P}/lib.nix", "line": None},
                        ],
                        files=["<unknown-file>", f"{P}/flake.nix, via option flake.nixosModules.c"],
                    ),
                    option("my.sites.<name>.root", type="str", files=None),
                    option("my.sites.<name>.enable", files=None),
                    option(
                        "my.vault.enable",
                        positions=[{"file": "/nix/store/ddd-source/s.nix", "line": 1}],
                        value=True,
                    ),
                ],
            },
            "hm": {"ann": {"files": [node(f"{A}/users/ann/home.nix")], "options": []}},
        },
        "beta": {
            "nixos": {
                "files": [node(f"{A}/modules/web.nix")],
                "options": [
                    option("my.web.enable", files=[f"{A}/modules/web.nix"], value=False),
                    option("my.odd.a.b", loc=["my", "odd", "a.b"]),
                ],
            },
            "hm": {},
        },
    }


def test_build_merges_hosts(ws: Path):
    cfg = load(ws / "nix-surveyor.toml")
    survey = index.build(cfg, ["beta", "alpha"], results(), ROOTS, {"fleet-config", "presets"})
    out = survey.document
    assert survey.hosts == ["alpha", "beta"]
    # Every input's files, for REVDEPS.md; the document keeps the owned ones.
    assert survey.files[("nixpkgs", "nixos/x.nix")] == {"alpha"}
    assert survey.disabled == {("presets", "cache.nix"): {"alpha"}}

    assert out["version"] == index.SCHEMA
    assert out["hosts"] == ["alpha", "beta"]
    assert out["users"] == ["ann@alpha"]
    # Skipped inputs don't show up; a disabled module doesn't count as loaded.
    assert out["inputs"] == {
        "fleet-config": ["alpha", "ann@alpha", "beta"],
        "nixpkgs": ["alpha"],
    }
    assert out["files"] == {
        "fleet-config/modules/web.nix": {"loaded_by": ["alpha", "beta"], "disabled_by": []},
        "fleet-config/users/ann/home.nix": {"loaded_by": ["ann@alpha"], "disabled_by": []},
        "presets/cache.nix": {"loaded_by": [], "disabled_by": ["alpha"]},
    }
    assert out["options"]["my.web.enable"] == {
        "type": "bool",
        "declared": ["fleet-config/modules/web.nix:3"],
        "modules": ["fleet-config/modules/web.nix"],
        "set_by": {
            "fleet-config/hosts/alpha/default.nix": ["alpha"],
            "fleet-config/modules/web.nix": ["beta"],
        },
        "true_on": ["alpha"],
    }
    cache = out["options"]["my.cache.enable"]
    assert cache["declared"] == ["presets/cache.nix:2", "presets/lib.nix"]
    assert cache["modules"] == []
    assert cache["set_by"] == {
        "<unknown-file>": ["alpha"],
        "presets/flake.nix#nixosModules.c": ["alpha"],
    }
    assert out["options"]["my.sites.<name>.root"]["set_by"] is None
    assert "true_on" not in out["options"]["my.sites.<name>.root"]
    # A boolean element option was never evaluated: no empty true_on either.
    assert "true_on" not in out["options"]["my.sites.<name>.enable"]
    assert 'my.odd."a.b"' in out["options"]
    # Declared by a skipped input: not indexed at all.
    assert "my.vault.enable" not in out["options"]
    assert out["unread_values"] == []
    assert list(out["options"]) == sorted(out["options"])


def test_build_merges_files_that_share_a_key(ws: Path):
    """A nested input's file can spell the same `<input>/<path>` as its parent's."""
    cfg = load(ws / "nix-surveyor.toml")
    roots = {P: "presets", "/nix/store/eee-source": "presets/sub"}
    hosts = {
        "alpha": {"nixos": {"files": [node(f"{P}/sub/m.nix")], "options": []}, "hm": {}},
        "beta": {
            "nixos": {"files": [node("/nix/store/eee-source/m.nix", disabled=True)], "options": []},
            "hm": {},
        },
    }
    survey = index.build(cfg, ["alpha", "beta"], hosts, roots, {"presets", "presets/sub"})
    assert survey.document["files"] == {
        "presets/sub/m.nix": {"loaded_by": ["alpha"], "disabled_by": ["beta"]}
    }


def document(**options: dict[str, Any]) -> dict[str, Any]:
    return {
        "namespaces": ["my"],
        "hosts": ["alpha", "beta"],
        "unread_values": [],
        "options": {k.replace("__", ".").replace("STAR", "*"): v for k, v in options.items()},
    }


def opt(declared: str, set_by: dict[str, list[str]] | None = None, **kw: Any) -> dict[str, Any]:
    """An index entry; pass `element=True` for one whose setters are unknown."""
    element = kw.pop("element", False)
    return {
        "type": "str",
        "declared": [declared],
        "modules": [],
        "set_by": None if element else set_by or {},
        **kw,
    }


def test_options_doc_groups_by_feature(ws: Path):
    cfg = load(ws / "nix-surveyor.toml")
    text = options_index.render(
        cfg,
        {
            **document(),
            "options": {
                "my.web.enable": opt(
                    "fleet-config/modules/web.nix:5",
                    {"fleet-config/hosts/alpha/default.nix": ["alpha"]},
                    true_on=["alpha"],
                ),
                "my.web.tls.enable": opt("presets/lib/tls.nix:9", true_on=[]),
                "my.web.tls.port": opt(
                    "presets/lib/tls.nix:12", {"presets/cache.nix": ["alpha", "beta"]}
                ),
                "my.web.port": opt(
                    "fleet-config/modules/web.nix:3",
                    {"fleet-config/users/ann/home.nix": ["ann@alpha"], "other/x.nix": ["beta"]},
                ),
                "my.sites": opt("fleet-config/modules/web.nix:20"),
                "my.sites.<name>.root": opt("fleet-config/modules/web.nix:22", element=True),
                # Never evaluated: no feature of its own, and not "off".
                "my.sites.<name>.enable": opt("fleet-config/modules/web.nix:23", element=True),
                # A feature that is a submodule, with one nested in it: what
                # sets them as a whole (a function, an import) counts.
                "my.app": opt("fleet-config/modules/app.nix:1", {"x/fn.nix": ["alpha"]})
                | {"type": "submodule"},
                "my.app.enable": opt("fleet-config/modules/app.nix:2", true_on=[]),
                "my.app.settings": opt("fleet-config/modules/app.nix:3", {"x/imp.nix": ["beta"]})
                | {"type": "submodule"},
                "my.app.settings.level": opt("fleet-config/modules/app.nix:4"),
                "my.base.debug": opt("fleet-config/modules/base.nix", true_on=["alpha", "beta"]),
                "my.user": opt("fleet-config/modules/base.nix:2"),
                # A submodule holding options is no entry of its own.
                "my.svc": opt("fleet-config/modules/svc.nix:1", {"x/y.nix": ["alpha"]})
                | {"type": "submodule"},
                "my.svc.net.port": opt("fleet-config/modules/svc.nix:7"),
                "my.flag": opt("fleet-config/modules/base.nix:4", true_on=["alpha", "beta"]),
            },
        },
    )
    assert text.startswith("# `my.*` Options Index\n")
    assert "> Regenerate with `just docs`." in text
    assert "**Options indexed:** 16 in 7 groups  \n**Hosts evaluated:** 2" in text
    # tls has its own enable but belongs to the outermost feature, my.web.
    web = text[
        text.index("### `my.web`") : text.index("## `my.sites`")
        if "## `my.sites`" in text[text.index("### `my.web`") :]
        else None
    ]
    assert (
        "- **Declared:** `fleet-config/modules/web.nix:3`, `presets/lib/tls.nix:9`\n"
        "- **Sub-options:** `enable`, `port`, `tls.enable`, `tls.port`\n"
        "- **Configured in:** `host:alpha`, `other/x.nix`, `preset:presets/cache.nix`, `user:ann`\n"
        "- **Enabled on:** alpha\n"
    ) in web
    # No enable: grouped by the set holding the option, without an "Enabled on".
    sites = text[text.index("### `my.sites`") :].split("\n\n")[1]
    assert sites == (
        "- **Declared:** `fleet-config/modules/web.nix:20`\n"
        "- **Sub-options:** `<name>.enable`, `<name>.root`\n"
        "- **Configured in:** _(not set anywhere)_"
    )
    assert "### `my.sites.<name>`" not in text
    app = text[text.index("### `my.app`") :].split("\n\n")[1]
    assert app == (
        "- **Declared:** `fleet-config/modules/app.nix:1`\n"
        "- **Sub-options:** `enable`, `settings.level`\n"
        "- **Configured in:** `x/fn.nix`, `x/imp.nix`\n"
        "- **Enabled on:** _(nowhere)_"
    )
    base = text[text.index("### `my.base`") :].split("\n\n")[1]
    assert base.startswith(
        "- **Declared:** `fleet-config/modules/base.nix`\n- **Sub-options:** `debug`"
    )
    # Options right below the namespace are their own groups.
    assert (
        "## `my.user`\n\n### `my.user`\n\n- **Declared:** `fleet-config/modules/base.nix:2`\n- **Configured in:**"
        in text
    )
    assert "### `my.svc`\n" not in text
    assert (
        "## `my.svc`\n\n### `my.svc.net`\n\n- **Declared:** `fleet-config/modules/svc.nix:7`\n- **Sub-options:** `port`\n"
        in text
    )
    flag = text[text.index("### `my.flag`") :].split("\n\n")[1]
    assert flag.endswith("- **Enabled on:** all hosts")
    assert text.index("## `my.base`") < text.index("## `my.flag`") < text.index("## `my.web`")


def test_options_doc_namespaces_and_unread_values(ws: Path):
    cfg = load(ws / "nix-surveyor.toml")
    text = options_index.render(
        cfg,
        {
            "namespaces": ["modules", "services.acme"],
            "hosts": ["alpha"],
            "unread_values": ["alpha"],
            "options": {
                "modules.shell.enable": opt("fleet-config/hm/shell.nix:3", true_on=["ann@alpha"]),
                'services.acme.web."a.b"': opt("fleet-config/modules/a.nix:2"),
                "services.acme.web.enable": opt("fleet-config/modules/b.nix:2", true_on=[]),
            },
        },
    )
    assert text.startswith("# `modules.*`, `services.acme.*` Options Index\n")
    assert "**Incomplete:** on `alpha` a value didn't evaluate" in text
    assert "- **Enabled on:** hm: ann@alpha" in text
    # A dotted namespace: the top section is the attribute below it.
    assert "\n## `services.acme.web`\n\n### `services.acme.web`\n" in text
    assert "- **Declared:** `fleet-config/modules/a.nix:2`, `fleet-config/modules/b.nix:2`" in text
    assert '- **Sub-options:** `"a.b"`, `enable`' in text
    assert "- **Enabled on:** _(nowhere)_" in text


def test_options_doc_element_options_without_a_holder(ws: Path):
    """Only declarations are known: neither "not set" nor "off" is claimed."""
    text = options_index.render(
        load(ws / "nix-surveyor.toml"),
        document(my__rules__STAR__enable=opt("fleet-config/modules/r.nix:3", element=True)),
    )
    rules = text[text.index("### `my.rules.*`") :].split("\n\n")[1]
    assert rules == (
        "- **Declared:** `fleet-config/modules/r.nix:3`\n"
        "- **Sub-options:** `enable`\n"
        "- **Configured in:** _(per element, not tracked)_"
    )


def test_impact_reports_from_the_index(ws: Path, capsys):
    write(
        ws,
        {
            "modules/web.nix": '{ lib, ... }: {\n  options.my.web = { enable = lib.mkEnableOption "w"; extra = lib.mkOption { }; };\n  options.my.fresh = { enable = lib.mkEnableOption "f"; };\n}\n',
            "modules/glue.nix": "{ my.web.port = 1; }\n",
            "lib/tls.nix": "{ }\n",
        },
    )
    write(ws.parent / "presets", {"cache.nix": "{ }\n"})
    cfg = load(ws / "nix-surveyor.toml")
    cfg = type(cfg)(**{**vars(cfg), "module_dirs": (ws / "modules", ws / "lib")})
    doc = {
        "version": index.SCHEMA,
        "namespaces": ["my"],
        "hosts": ["alpha", "beta"],
        "unread_values": [],
        "files": {
            "fleet-config/modules/web.nix": {"loaded_by": ["alpha", "beta"], "disabled_by": []},
            "fleet-config/modules/glue.nix": {"loaded_by": ["beta"], "disabled_by": []},
            "presets/cache.nix": {"loaded_by": ["alpha"], "disabled_by": []},
        },
        "options": {
            "my.web.enable": opt(
                "fleet-config/modules/web.nix:2",
                {"fleet-config/hosts/alpha/default.nix": ["alpha"]},
                true_on=["alpha"],
            ),
            "my.web.port": opt(
                "fleet-config/lib/tls.nix:1", {"fleet-config/modules/glue.nix": ["beta"]}
            )
            | {"modules": ["fleet-config/modules/web.nix"]},
            "my.cache.size": opt("presets/cache.nix:1"),
        },
    }
    report = impact.report_for_path(cfg, ws / "modules" / "web.nix", doc)
    assert report == [
        "📄 fleet-config/modules/web.nix  (module)",
        "   ↳ loaded by: all hosts",
        "   ↳ `my.web` → fleet-config/modules/glue.nix, host:alpha; enabled on: alpha",
        # Declared in the working copy, not evaluated yet: a whole feature,
        # and one option next to indexed ones.
        "   ↳ `my.fresh` → (no opt-ins detected)  (scanned: not in the index)",
        "   ↳ `my.web` → (no opt-ins detected)  (scanned: `extra` not in the index)",
    ]
    # A host read without its submodule booleans: "enabled on" says so.
    partial = impact.report_for_path(
        cfg, ws / "modules" / "web.nix", {**doc, "unread_values": ["beta"]}
    )
    assert partial[2].endswith("; enabled on: alpha (not read on: beta)")
    # A helper that only holds the text of an option still reaches its feature.
    assert impact.report_for_path(cfg, ws / "lib" / "tls.nix", doc) == [
        "📄 fleet-config/lib/tls.nix  (module)",
        "   ↳ `my.web` → fleet-config/modules/glue.nix, host:alpha; enabled on: alpha",
    ]
    assert impact.report_for_path(cfg, ws / "modules" / "glue.nix", doc) == [
        "📄 fleet-config/modules/glue.nix  (module)",
        "   ↳ loaded by: beta",
        "   ↳ sets options of: `my.web`",
    ]
    assert impact.report_for_path(cfg, ws.parent / "presets" / "cache.nix", doc) == [
        "📄 presets/cache.nix  (preset)",
        "   ↳ loaded by: alpha",
        "   ↳ `my.cache` → (not set anywhere)",
    ]

    # The command reads the written index; one of another version is ignored.
    write(ws / "docs", {index.FILENAME: index.dumps(doc)})
    assert impact.run(cfg, [str(ws / "modules" / "glue.nix")], changed=False) == 0
    assert "sets options of: `my.web`" in capsys.readouterr().out
    write(ws / "docs", {index.FILENAME: index.dumps({**doc, "version": 0})})
    assert index.load(cfg) is None
    write(ws / "docs", {index.FILENAME: index.dumps({"version": index.SCHEMA, "options": {}})})
    assert index.load(cfg) is None
    write(ws / "docs", {index.FILENAME: index.dumps({**doc, "version": 0})})
    assert impact.run(cfg, [str(ws / "modules" / "glue.nix")], changed=False) == 0
    assert "sets options of" not in capsys.readouterr().out


def test_store_paths_from_the_lock():
    # A real pair: `nix flake metadata --json` of a flake, `.locked.narHash` and `.path`.
    assert revdeps.store_path(PRESETS_HASH) == "/nix/store/q0pahlwh22qwxzazkhjhf2553vdqz8bp-source"
    assert revdeps.store_path(PRESETS_HASH.rstrip("=")) == revdeps.store_path(PRESETS_HASH)
    assert revdeps.store_path(PRESETS_HASH, "presets").endswith("-presets")
    here = revdeps.store_path(PRESETS_HASH)
    lock = {
        "root": "root",
        "nodes": {
            "root": {"inputs": {"a": "a", "b": ["a", "c"], "gone": "nope", "local": "local"}},
            "a": {
                "locked": {"narHash": PRESETS_HASH},
                "inputs": {"c": "c", "back": "a", "alias": ["a"]},
            },
            "c": {"locked": {"narHash": PRESETS_HASH, "name": "named"}},
            # A relative path input: no hash of its own, but a hashed input.
            "local": {"locked": {"type": "path", "path": "./local"}, "inputs": {"dep": "c"}},
        },
    }
    named = {"path": revdeps.store_path(PRESETS_HASH, "named"), "inputs": {}}
    # As `nix flake archive` prints it: no entry for a follows (`b`, `alias`),
    # none for a missing node, and `back` would loop.
    assert revdeps.lock_tree("/nix/store/r-source", lock) == {
        "path": "/nix/store/r-source",
        "inputs": {
            "a": {"path": here, "inputs": {"c": named}},
            "local": {"path": "/nix/store/r-source", "inputs": {"dep": named}},
        },
    }


def test_dumps_is_line_oriented():
    text = index.dumps({"a": {"b": ["x", "y"], "c": {}}, "d": None})
    assert text == '{\n  "a": {\n    "b": ["x", "y"],\n    "c": {}\n  },\n  "d": null\n}'
    assert json.loads(text) == {"a": {"b": ["x", "y"], "c": {}}, "d": None}


def fake_nix(monkeypatch: pytest.MonkeyPatch, hosts: dict[str, Any]) -> list[str]:
    """Answer Nix.json from `hosts`; returns the --apply expressions it saw."""
    seen: list[str] = []

    def fake(self: revdeps.Nix, args: list[str], timeout: int = 600) -> Any:
        if args[:2] == ["flake", "metadata"]:
            return {"path": A, "locks": LOCK}
        if args[2] == ".#nixosConfigurations":
            return sorted(hosts)
        seen.append(args[-1])
        res = hosts[args[2].rsplit(".", 1)[1]]
        if isinstance(res, Exception):
            raise res
        if args[-1] == revdeps.APPLY:  # the module graphs alone
            return {
                "nixos": res["nixos"]["files"],
                "hm": {u: s["files"] for u, s in res["hm"].items()},
            }
        return res

    monkeypatch.setattr(revdeps.Nix, "json", fake)
    return seen


def test_cli_index_writes_file(ws: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    seen = fake_nix(monkeypatch, results())
    assert main(["-C", str(ws), "index"]) == 0
    out = ws / "docs" / index.FILENAME
    data = json.loads(out.read_text())
    assert data["options"]["my.web.enable"]["true_on"] == ["alpha"]
    assert "presets/cache.nix" in data["files"]
    assert seen[0].endswith('{ namespaces = [ [ "my" ] ]; submoduleValues = true; }')
    assert "2 hosts, 5 options" in capsys.readouterr().out

    # Deterministic: a second run writes the same bytes.
    before = out.read_bytes()
    assert main(["-C", str(ws), "index"]) == 0
    assert out.read_bytes() == before


def test_cli_index_stdout_and_output_path(ws: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    fake_nix(monkeypatch, results())
    assert main(["-C", str(ws), "index", "-o", "-"]) == 0
    assert json.loads(capsys.readouterr().out)["version"] == index.SCHEMA
    assert not (ws / "docs" / index.FILENAME).exists()
    target = ws / "out" / "i.json"
    assert main(["-C", str(ws), "index", "--output", str(target)]) == 0
    assert json.loads(target.read_text())["hosts"] == ["alpha", "beta"]


def test_cli_index_keeps_old_file_when_a_host_fails(
    ws: Path, monkeypatch: pytest.MonkeyPatch, capsys
):
    out = ws / "docs" / index.FILENAME
    out.parent.mkdir()
    out.write_text("old\n")
    fake_nix(monkeypatch, {**results(), "beta": RuntimeError("error: attribute 'x' missing")})
    assert main(["-C", str(ws), "index"]) == 1
    assert out.read_text() == "old\n"
    err = capsys.readouterr().err
    assert "beta: error: attribute 'x' missing" in err
    assert "refusing to overwrite" in err


def test_cli_index_retries_without_submodule_values(
    ws: Path, monkeypatch: pytest.MonkeyPatch, capsys
):
    hosts = results()
    seen: list[str] = []

    def fake(self: revdeps.Nix, args: list[str], timeout: int = 600) -> Any:
        if args[:2] == ["flake", "metadata"]:
            return {"path": A, "locks": LOCK}
        if args[2] == ".#nixosConfigurations":
            return sorted(hosts)
        host = args[2].rsplit(".", 1)[1]
        seen.append(f"{host}:{'submoduleValues = true' in args[-1]}")
        if host == "beta" and "submoduleValues = true" in args[-1]:
            raise RuntimeError("error: attribute 'x' missing")
        return hosts[host]

    monkeypatch.setattr(revdeps.Nix, "json", fake)
    assert main(["-C", str(ws), "index"]) == 0
    assert sorted(seen) == ["alpha:True", "beta:False", "beta:True"]
    data = json.loads((ws / "docs" / index.FILENAME).read_text())
    assert data["unread_values"] == ["beta"]
    assert data["hosts"] == ["alpha", "beta"]
    err = capsys.readouterr().err
    assert "beta: error: attribute 'x' missing" in err
    assert "without booleans inside submodules" in err


def test_cli_docs_evaluates_once_for_all_documents(
    ws: Path, monkeypatch: pytest.MonkeyPatch, capsys
):
    write(ws, {"hosts/alpha/default.nix": "{ imports = [ ./disk.nix ]; }\n"})
    seen = fake_nix(monkeypatch, results())
    assert main(["-C", str(ws), "docs"]) == 0
    docs = ws / "docs"
    assert sorted(p.name for p in docs.iterdir()) == [
        "IMPORTS.md",
        "OPTIONS.md",
        "REVDEPS.md",
        index.FILENAME,
    ]
    assert len(seen) == 2  # one evaluation per host, shared
    assert "- **Enabled on:** alpha" in (docs / "OPTIONS.md").read_text()
    revdeps_md = (docs / "REVDEPS.md").read_text()
    assert "- `modules/web.nix` ← all hosts" in revdeps_md
    assert "- `cache.nix` ← — _(disabledModules: alpha)_" in revdeps_md

    # revdeps alone reads the module graphs only, and writes the same.
    seen.clear()
    before = (docs / "REVDEPS.md").read_bytes()
    assert main(["-C", str(ws), "docs", "revdeps"]) == 0
    assert seen == [revdeps.APPLY, revdeps.APPLY]
    assert (docs / "REVDEPS.md").read_bytes() == before


def test_cli_docs_keeps_old_documents_when_a_host_fails(
    ws: Path, monkeypatch: pytest.MonkeyPatch, capsys
):
    write(ws, {"hosts/alpha/default.nix": "{ imports = [ ./disk.nix ]; }\n"})
    docs = ws / "docs"
    write(docs, {"OPTIONS.md": "old\n", "REVDEPS.md": "old\n", index.FILENAME: "old\n"})
    fake_nix(monkeypatch, {**results(), "beta": RuntimeError("error: boom")})
    assert main(["-C", str(ws), "docs"]) == 1
    for name in ("OPTIONS.md", "REVDEPS.md", index.FILENAME):
        assert (docs / name).read_text() == "old\n"
    # The document that needs no evaluation is still written.
    assert (docs / "IMPORTS.md").is_file()
    assert "refusing to overwrite OPTIONS.md" in capsys.readouterr().err


def test_cli_docs_continues_after_write_failure(ws: Path, monkeypatch: pytest.MonkeyPatch):
    (ws / "docs" / "OPTIONS.md").mkdir(parents=True)  # can't be replaced by a file
    fake_nix(monkeypatch, results())
    assert main(["-C", str(ws), "docs", "options", "index"]) == 1
    assert (ws / "docs" / index.FILENAME).is_file()
    assert sorted(p.name for p in (ws / "docs").iterdir()) == ["OPTIONS.md", index.FILENAME]


def test_cli_index_refuses_without_options(ws: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    empty = {"nixos": {"files": [node(f"{A}/modules/web.nix")], "options": []}, "hm": {}}
    fake_nix(monkeypatch, {"alpha": empty})
    assert main(["-C", str(ws), "index"]) == 1
    assert not (ws / "docs" / index.FILENAME).exists()
    assert "no my.* options evaluated" in capsys.readouterr().err


def test_index_namespaces_config(ws: Path, capsys):
    cfg_file = ws / "nix-surveyor.toml"
    assert load(cfg_file).index_namespaces == ("my",)
    base = cfg_file.read_text()
    cfg_file.write_text(base + '\n[lint]\nfirst_party = ["my", "modules"]\n')
    assert load(cfg_file).index_namespaces == ("my", "modules")
    cfg_file.write_text(base + '\n[index]\nnamespaces = ["cfg.sub"]\n')
    assert load(cfg_file).index_namespaces == ("cfg.sub",)
    cfg_file.write_text("index = 1\n" + base)
    with pytest.raises(ConfigError, match="index: expected a table"):
        load(cfg_file)

    # Not an attribute path: only `index` minds, the other commands still load.
    cfg_file.write_text(base + '\n[lint]\nfirst_party = ["a b"]\n')
    assert load(cfg_file).first_party == {"a b"}
    assert main(["-C", str(ws), "index"]) == 2
    assert "not an attribute path: a b" in capsys.readouterr().err


def test_nix_error_is_the_message_not_the_excerpt(ws: Path, monkeypatch: pytest.MonkeyPatch):
    stderr = (
        "error:\n       … while evaluating the option\n\n"
        "       error: attribute 'token' missing\n       at /nix/store/x.nix:3:5:\n"
        "            3|     a = b.token;\n             |         ^\n"
    )

    def fake_run(*_a: Any, **_k: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess([], 1, "", stderr)

    monkeypatch.setattr(subprocess, "run", fake_run)
    with pytest.raises(RuntimeError, match=r"^error: attribute 'token' missing$"):
        revdeps.Nix(load(ws / "nix-surveyor.toml")).json(["eval"])

"""The commands against a small workspace: a config repo plus a sibling
presets checkout. revdeps needs a real flake evaluation and is covered by its
pure helpers only."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from nix_surveyor import impact, imports_index, lint, options_index, render, revdeps
from nix_surveyor.cli import main
from nix_surveyor.config import ConfigError, find_config, load

CONFIG = """
name = "fleet-config"
module_dirs = ["modules", "../presets"]
consumer_dirs = ["hosts", "users", "../presets"]
regenerate_hint = "just docs"

[imports.input_kinds]
presets = "preset"

[impact.siblings]
presets = "preset"

[revdeps]
owners = ["acme"]
unused_scan = ["modules"]
"""


def write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    """Workspace with `fleet-config/` and `presets/`; returns the repo root."""
    root = tmp_path / "fleet-config"
    write(
        root,
        {
            "nix-surveyor.toml": CONFIG,
            "modules/base.nix": (
                "{ lib, ... }: {\n"
                "  options.my.base = {\n"
                "    enable = lib.mkOption { type = lib.types.bool; default = true; };\n"
                "  };\n"
                "}\n"
            ),
            "modules/web.nix": (
                "{ lib, ... }: {\n"
                '  options.my.web = { enable = lib.mkEnableOption "web"; port = lib.mkOption { }; };\n'
                "  options.weird.thing = lib.mkOption { };\n"
                "}\n"
            ),
            "hosts/alpha/default.nix": (
                "{ inputs, ... }: {\n"
                "  imports = [\n"
                '    "${self}/modules/base.nix"\n'
                '    "${self}/users/ann/nixos.nix"\n'
                "    inputs.presets.nixosModules.cache\n"
                "    ./disk.nix\n"
                "  ];\n"
                "  my.web.enable = true;\n"
                "}\n"
            ),
            "hosts/alpha/disk.nix": "{ }\n",
            "hosts/beta/default.nix": "{ imports = [ ./hw.nix ]; my = { base.enable = false; }; }\n",
            "hosts/beta/hw.nix": "{ }\n",
            "users/ann/nixos.nix": "{ }\n",
        },
    )
    write(
        tmp_path / "presets",
        {
            "cache.nix": '{ lib, ... }: {\n  options.my.cache = { enable = lib.mkEnableOption "c"; };\n}\n'
        },
    )
    return root


def test_config_resolves_siblings(ws: Path):
    cfg = load(find_config(ws / "hosts" / "alpha"))
    assert cfg.root == ws
    assert cfg.workspace == ws.parent
    assert cfg.module_dirs == (ws / "modules", ws.parent / "presets")
    assert cfg.output_dir == ws / "docs"
    assert cfg.consumer_label(ws / "hosts" / "alpha" / "default.nix") == "host:alpha"
    assert cfg.consumer_label(ws.parent / "presets" / "cache.nix") == "preset:presets/cache.nix"
    assert cfg.relpath(ws / "modules" / "web.nix") == "fleet-config/modules/web.nix"


def test_config_in_jj_workspace(ws: Path, tmp_path: Path):
    """A checkout at `<repo>.ws/<name>/` keeps its name and finds siblings
    next to `<repo>.ws/`."""
    wsdir = tmp_path / "fleet-config.ws" / "feature"
    wsdir.mkdir(parents=True)
    (wsdir / "nix-surveyor.toml").write_text(CONFIG)
    cfg = load(wsdir / "nix-surveyor.toml")
    assert cfg.workspace == tmp_path
    assert cfg.name == "fleet-config"
    assert cfg.relpath(wsdir / "hosts" / "x.nix") == "fleet-config/hosts/x.nix"


def test_missing_config(tmp_path: Path):
    with pytest.raises(ConfigError):
        find_config(tmp_path)


def test_bad_config(tmp_path: Path):
    (tmp_path / "nix-surveyor.toml").write_text('module_dirs = "modules"\n')
    with pytest.raises(ConfigError):
        load(tmp_path / "nix-surveyor.toml")


def test_options_index(ws: Path):
    text = options_index.render(load(ws / "nix-surveyor.toml"))
    assert text is not None
    assert "# `my.*` Options Index" in text
    assert "> Regenerate with `just docs`." in text
    assert "- **Declared:** `fleet-config/modules/web.nix:2`" in text
    assert "- **Sub-options:** `enable`, `port`" in text
    assert "- **Configured in:** `host:alpha`" in text
    # base defaults to on: active where loaded, beta's `false` is an override.
    assert "- **Default-enabled.** Active on: `host:alpha`" in text
    assert "- **Explicit overrides:** `host:beta`" in text
    assert "### `my.cache`" in text


def test_imports_index(ws: Path):
    text = imports_index.render(load(ws / "nix-surveyor.toml"))
    assert text is not None
    assert "- **Modules:** `modules/base.nix`" in text
    assert "- **Presets:** `presets:cache`" in text
    assert "- **Users:** `user:ann`" in text
    assert "- `./disk.nix` ← alpha" in text


def test_lint_warns_and_errors(ws: Path, capsys):
    cfg = load(ws / "nix-surveyor.toml")
    assert lint.run(cfg, strict=False) == 0
    assert "options.weird.thing" in capsys.readouterr().out
    assert lint.run(cfg, strict=True) == 1
    write(ws, {"hosts/beta/bad.nix": "{\n  options.my.x = { };\n}\n"})
    assert lint.run(cfg, strict=False) == 2


def test_impact_classify_and_report(ws: Path):
    cfg = load(ws / "nix-surveyor.toml")
    assert impact.classify(cfg, ws / "hosts" / "alpha" / "disk.nix") == "host"
    assert impact.classify(cfg, ws / "users" / "ann" / "nixos.nix") == "user"
    assert impact.classify(cfg, ws / "modules" / "web.nix") == "module"
    assert impact.classify(cfg, ws.parent / "presets" / "cache.nix") == "preset"
    assert impact.classify(cfg, ws / "flake.nix") == "other"

    report = impact.report_for_path(cfg, ws / "modules" / "web.nix")
    assert "   ↳ `my.web` → host:alpha" in report
    report = impact.report_for_path(cfg, ws.parent / "presets" / "cache.nix")
    assert "   ↳ imported as preset by hosts: alpha" in report
    report = impact.report_for_path(cfg, ws / "users" / "ann" / "nixos.nix")
    assert "   ↳ user `ann` imported by hosts: alpha" in report


def test_cli_docs_writes_static_documents(ws: Path):
    assert main(["-C", str(ws), "docs", "options", "imports"]) == 0
    assert (ws / "docs" / "OPTIONS.md").is_file()
    assert (ws / "docs" / "IMPORTS.md").is_file()


def test_cli_rejects_unknown_document(ws: Path):
    with pytest.raises(SystemExit):
        main(["-C", str(ws), "docs", "nope"])


def test_revdeps_helpers(ws: Path):
    cfg = load(ws / "nix-surveyor.toml")
    tree = {
        "path": "/nix/store/aaa-source",
        "inputs": {
            "presets": {"path": "/nix/store/bbb-source", "inputs": {}},
            "nixpkgs": {"path": "/nix/store/ccc-source", "inputs": {}},
        },
    }
    lock = {
        "root": "root",
        "nodes": {
            "root": {"inputs": {"presets": "presets", "nixpkgs": "nixpkgs"}},
            "presets": {"original": {"owner": "acme"}},
            "nixpkgs": {"original": {"owner": "NixOS"}},
        },
    }
    roots, owned = revdeps.input_roots(cfg, tree, lock)
    assert owned == {"fleet-config", "presets"}
    assert revdeps.locate(cfg, "/nix/store/bbb-source/cache.nix", roots) == (
        "presets",
        "cache.nix",
    )
    assert revdeps.locate(cfg, "/etc/x.nix", roots) is None
    assert revdeps.fmt_consumers({"a", "b", "ann@a"}, {"a", "b"}) == "all hosts; hm: ann@a"

    text = revdeps.render(
        cfg,
        ["alpha"],
        {("fleet-config", "modules/base.nix"): {"alpha"}},
        {},
        owned,
    )
    assert "- `modules/base.nix` ← all hosts" in text
    assert "## Unused in fleet-config" in text
    assert "- `modules/web.nix`" in text


def test_nested_hosts_and_users_dirs(tmp_path: Path):
    root = tmp_path / "flake"
    write(
        root,
        {
            "nix-surveyor.toml": (
                'hosts_dir = "systems/x86_64-linux"\nusers_dir = "people/users"\n'
                'module_dirs = ["modules"]\n'
            ),
            "systems/x86_64-linux/alpha/default.nix": "{ }\n",
            "people/users/ann/home.nix": "{ }\n",
        },
    )
    cfg = load(root / "nix-surveyor.toml")
    host = root / "systems/x86_64-linux/alpha/default.nix"
    user = root / "people/users/ann/home.nix"
    assert cfg.consumer_label(host) == "host:alpha"
    assert cfg.consumer_label(user) == "user:ann"
    assert impact.classify(cfg, host) == "host"
    assert impact.classify(cfg, user) == "user"
    assert "   ↳ affects host: alpha" in impact.report_for_path(cfg, host)
    assert "   ↳ user `ann` not currently imported by any host" in impact.report_for_path(cfg, user)


def test_impact_reports_deleted_files(ws: Path):
    cfg = load(ws / "nix-surveyor.toml")
    for args in (["init", "-q"], ["add", "."]):
        subprocess.run(["git", *args], cwd=ws, check=True, capture_output=True)
    (ws / "modules" / "web.nix").unlink()
    paths, ok = impact.changed_files(cfg)
    assert ok
    assert ws / "modules" / "web.nix" in paths
    report = impact.report_for_path(cfg, ws / "modules" / "web.nix")
    assert report[0] == "📄 fleet-config/modules/web.nix  (module, deleted)"


def test_impact_fails_without_vcs_or_with_missing_file(ws: Path):
    cfg = load(ws / "nix-surveyor.toml")
    assert impact.run(cfg, [], changed=True) == 1
    present = str(ws / "modules" / "web.nix")
    assert impact.run(cfg, [present], changed=False) == 0
    assert impact.run(cfg, [present, str(ws / "nope.nix")], changed=False) == 1


def test_imports_index_refuses_when_nothing_found(ws: Path):
    for host in ("alpha", "beta"):
        (ws / "hosts" / host / "default.nix").write_text("{ }\n")
    assert imports_index.render(load(ws / "nix-surveyor.toml")) is None


def test_cli_docs_continues_after_write_failure(ws: Path):
    (ws / "docs" / "OPTIONS.md").mkdir(parents=True)  # can't be replaced by a file
    assert main(["-C", str(ws), "docs", "options", "imports"]) == 1
    assert (ws / "docs" / "IMPORTS.md").is_file()
    assert sorted(p.name for p in (ws / "docs").iterdir()) == ["IMPORTS.md", "OPTIONS.md"]


def test_options_index_follows_directory_imports(ws: Path):
    write(
        ws,
        {
            "hosts/gamma/default.nix": '{ imports = [ ./common "${self}/modules/shared" ]; }\n',
            "hosts/gamma/common/default.nix": "{ }\n",
            "modules/shared/default.nix": "{ }\n",
        },
    )
    loaded = options_index.module_to_hosts(load(ws / "nix-surveyor.toml"))
    assert loaded[ws / "hosts" / "gamma" / "common" / "default.nix"] == {"gamma"}
    assert loaded[ws / "modules" / "shared" / "default.nix"] == {"gamma"}


def test_options_index_dotted_namespace_and_ties(tmp_path: Path):
    root = tmp_path / "flake"
    write(
        root,
        {
            "nix-surveyor.toml": 'namespace = "services.acme"\nmodule_dirs = ["modules"]\n',
            # Two files extending one namespace: listed by file, whatever rglob yields.
            "modules/b.nix": "{\n  options.services.acme.web = { port = 1; };\n}\n",
            "modules/a.nix": "{\n  options.services.acme.web = { enable = 1; };\n}\n",
        },
    )
    text = options_index.render(load(root / "nix-surveyor.toml"))
    assert text is not None
    assert "\n## `services.acme.web`\n" in text
    assert text.index("flake/modules/a.nix") < text.index("flake/modules/b.nix")


def test_revdeps_owns_nested_inputs(ws: Path):
    cfg = load(ws / "nix-surveyor.toml")
    tree = {
        "path": "/nix/store/aaa-source",
        "inputs": {
            "vendor": {
                "path": "/nix/store/bbb-source",
                "inputs": {
                    "presets": {"path": "/nix/store/ccc-source", "inputs": {}},
                    "hw": {"path": "/nix/store/ddd-source", "inputs": {}},
                },
            },
            "hw": {"path": "/nix/store/ddd-source", "inputs": {}},
        },
    }
    lock = {
        "root": "root",
        "nodes": {
            "root": {"inputs": {"vendor": "vendor", "hw": "hw"}},
            "vendor": {
                "inputs": {"presets": "presets", "hw": ["hw"]},
                "original": {"owner": "someone"},
            },
            "presets": {"original": {"owner": "acme"}},
            "hw": {"original": {"owner": "acme"}},
        },
    }
    roots, owned = revdeps.input_roots(cfg, tree, lock)
    assert owned == {"fleet-config", "hw", "vendor/presets"}
    assert roots["/nix/store/ddd-source"] == "hw"


def test_write_doc_failure_with_unremovable_temp(ws: Path):
    cfg = load(ws / "nix-surveyor.toml")
    (ws / "docs" / f".OPTIONS.md.{os.getpid()}.tmp").mkdir(parents=True)
    assert not render.write_doc(cfg, ws / "docs" / "OPTIONS.md", "x\n")
    assert main(["-C", str(ws), "docs", "options", "imports"]) == 1
    assert (ws / "docs" / "IMPORTS.md").is_file()


def test_options_index_follows_extensionless_module_files(ws: Path):
    write(
        ws,
        {
            "hosts/gamma/default.nix": '{ imports = [ "${self}/modules/bridge" ]; }\n',
            "modules/bridge": "{ imports = [ ./deep.nix ]; }\n",
            "modules/deep.nix": "{ }\n",
        },
    )
    loaded = options_index.module_to_hosts(load(ws / "nix-surveyor.toml"))
    assert loaded[ws / "modules" / "deep.nix"] == {"gamma"}

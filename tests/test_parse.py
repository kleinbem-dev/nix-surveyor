"""Unit tests for the Nix-source parser behind OPTIONS.md, IMPORTS.md and impact.

These cover the pure-function primitives in `nix_surveyor.parse`. File-touching
helpers (`consumer_paths_in_file`, `declarations_in_file`, `extract_imports_in_file`)
are exercised via `tmp_path` fixtures so each test stays isolated.
"""

from pathlib import Path

from nix_surveyor.parse import (
    ImportEntry,
    _classify_import,
    any_options_decls_in_file,
    consumer_paths_in_file,
    declarations_in_file,
    extract_imports_in_file,
    extract_paths_from_block,
    find_matching_brace,
    strip_comments_and_strings,
)

KINDS = {"nix-presets": "preset", "nix-hardware": "hardware"}


def classify(token: str, kinds=None, users_dir: str = "users") -> ImportEntry:
    e = _classify_import(token, kinds, users_dir)
    assert e is not None
    return e


# ---------------------------------------------------------------------------
# strip_comments_and_strings
# ---------------------------------------------------------------------------


def test_strip_replaces_line_comment_with_spaces():
    out = strip_comments_and_strings("a = 1; # hidden\n")
    assert "hidden" not in out
    assert "a = 1;" in out
    # The function preserves line breaks so subsequent line counts stay valid.
    assert out.endswith("\n")


def test_strip_preserves_line_count_across_block_comments():
    src = "x\n/* secret\nmulti-line\ncomment */\ny"
    out = strip_comments_and_strings(src)
    assert "secret" not in out
    assert out.count("\n") == src.count("\n")


def test_strip_removes_double_quoted_string_content():
    out = strip_comments_and_strings('x = "shh"; y = 2;')
    assert "shh" not in out
    # The structural punctuation around the string is preserved.
    assert "x =" in out and "y = 2;" in out


def test_strip_removes_indented_string_content():
    out = strip_comments_and_strings("a = '' password is hunter2 '';")
    assert "hunter2" not in out


def test_strip_escaped_interpolation_does_not_terminate_indented_string():
    out = strip_comments_and_strings("a = '' cred = ''${FOO:-bar} ''; after = 1;")
    assert "FOO" not in out
    assert "bar" not in out
    assert "after = 1;" in out


def test_strip_escaped_backslash_quote_does_not_terminate_indented_string():
    out = strip_comments_and_strings("a = ''a''\\''b''; my.demo.enable = true;")
    assert "my.demo.enable = true;" in out


def test_strip_escaped_quote_does_not_terminate_string_prematurely():
    out = strip_comments_and_strings(r'"esc \"quoted\" still in" after')
    # Content inside the string is gone; `after` (outside) survives.
    assert "after" in out
    assert "quoted" not in out


# ---------------------------------------------------------------------------
# find_matching_brace
# ---------------------------------------------------------------------------


def test_find_matching_brace_simple():
    # Caller passes the position *just past* an opening `{`.
    # Source: "abc}xyz"; position 0 means we're already inside one level of nesting.
    assert find_matching_brace("abc}xyz", 0) == 3


def test_find_matching_brace_handles_nesting():
    # `x{y}z}` — from pos 0 we're inside one level. The inner `{y}` is a fresh
    # depth, so the OUTER `}` at index 5 is what we want.
    assert find_matching_brace("x{y}z}", 0) == 5


def test_find_matching_brace_returns_neg1_when_unbalanced():
    assert find_matching_brace("abc", 0) == -1


# ---------------------------------------------------------------------------
# extract_paths_from_block
# ---------------------------------------------------------------------------


def test_extract_paths_from_block_flat():
    block = "enable = true; foo = false;"
    paths = extract_paths_from_block(block, "my.x")
    assert "my.x.enable" in paths
    assert "my.x.foo" in paths


def test_extract_paths_from_block_recurses_into_nested_attrset():
    block = "services = { ai = { enable = true; }; };"
    paths = extract_paths_from_block(block, "my")
    # We get both the parent and the leaf so callers can compute leaves later.
    assert "my.services.ai.enable" in paths


def test_extract_paths_from_block_handles_dotted_keys():
    block = "services.foo.enable = true;"
    paths = extract_paths_from_block(block, "my")
    assert "my.services.foo.enable" in paths


# ---------------------------------------------------------------------------
# _classify_import
# ---------------------------------------------------------------------------


def test_classify_import_module_path():
    e = classify('"${self}/modules/nixos/desktop.nix"')
    assert e.kind == "module"
    assert e.label == "modules/nixos/desktop.nix"


def test_classify_import_user_path():
    e = classify('"${self}/users/martin/nixos.nix"')
    assert e.kind == "user"
    assert e.label == "user:martin"


def test_classify_import_preset_attr_path():
    e = classify("inputs.nix-presets.nixosModules.attic", KINDS)
    assert e.kind == "preset"
    assert e.label == "nix-presets:attic"


def test_classify_import_hardware_attr_path():
    e = classify("inputs.nix-hardware.nixosModules.orin-nano", KINDS)
    assert e.kind == "hardware"
    assert e.label == "nix-hardware:orin-nano"


def test_classify_import_relative_path_is_local():
    e = classify("./disko.nix")
    assert e.kind == "local"
    assert e.label == "./disko.nix"


def test_classify_import_unknown_input_falls_back_to_other():
    e = classify("inputs.disko.nixosModules.disko")
    assert e.kind == "other"
    assert e.label == "disko:disko"


# ---------------------------------------------------------------------------
# consumer_paths_in_file (filesystem-touching, uses tmp_path)
# ---------------------------------------------------------------------------


def test_consumer_paths_detects_explicit_dotted_form(tmp_path: Path):
    f = tmp_path / "host.nix"
    f.write_text("{ my.desktop.enable = true; my.services.tang.enable = true; }")
    paths = consumer_paths_in_file(f)
    assert "my.desktop.enable" in paths
    assert "my.services.tang.enable" in paths


def test_consumer_paths_detects_grouped_form(tmp_path: Path):
    """`my = { X = …; }` grouped form must be parsed into individual paths."""
    f = tmp_path / "host.nix"
    f.write_text(
        """{
          my = {
            desktop.enable = true;
            services = {
              tang.enable = true;
              ai.enable = false;
            };
          };
        }"""
    )
    paths = consumer_paths_in_file(f)
    assert "my.desktop.enable" in paths
    assert "my.services.tang.enable" in paths
    assert "my.services.ai.enable" in paths


def test_consumer_paths_ignores_declarations(tmp_path: Path):
    """A module that DECLARES options shouldn't be counted as its own consumer."""
    f = tmp_path / "module.nix"
    f.write_text(
        """{
          options.my.containers.attic = {
            enable = lib.mkEnableOption "Attic";
            ip = lib.mkOption { type = str; };
          };
          config = lib.mkIf cfg.enable { };
        }"""
    )
    paths = consumer_paths_in_file(f)
    # The declaration block should be blanked out by the parser; no self-consumption.
    assert all(not p.startswith("my.containers.attic") for p in paths)


def test_consumer_paths_recurses_into_my_dot_block(tmp_path: Path):
    """`my.services = { tang.enable = …; timesync.enable = …; }` must yield both."""
    f = tmp_path / "host.nix"
    f.write_text(
        """{
          my.services = {
            tang.enable = true;
            timesync.enable = false;
          };
        }"""
    )
    paths = consumer_paths_in_file(f)
    assert "my.services.tang.enable" in paths
    assert "my.services.timesync.enable" in paths


# ---------------------------------------------------------------------------
# declarations_in_file
# ---------------------------------------------------------------------------


def test_declarations_finds_options_block(tmp_path: Path):
    f = tmp_path / "mod.nix"
    f.write_text(
        """{
          options.my.desktop = {
            enable = lib.mkEnableOption "Desktop";
            gnome.enable = lib.mkEnableOption "GNOME";
          };
        }"""
    )
    decls = declarations_in_file(f)
    assert len(decls) == 1
    assert decls[0].namespace == "my.desktop"
    # Sub-options become leaves; both `enable` and `gnome.enable` are leaves
    # because neither is a strict prefix of the other.
    assert "enable" in decls[0].sub_options
    assert "gnome.enable" in decls[0].sub_options


def test_declarations_detects_default_enabled(tmp_path: Path):
    """`enable = mkOption { default = true; }` should flag default_enabled."""
    f = tmp_path / "mod.nix"
    f.write_text(
        """{
          options.my.services.timesync = {
            enable = lib.mkOption {
              type = lib.types.bool;
              default = true;
              description = "Time sync via chrony.";
            };
          };
        }"""
    )
    decls = declarations_in_file(f)
    assert len(decls) == 1
    assert decls[0].default_enabled is True


def test_declarations_default_false_not_flagged(tmp_path: Path):
    """A normal mkEnableOption (default false) must NOT be flagged."""
    f = tmp_path / "mod.nix"
    f.write_text(
        """{
          options.my.containers.foo = {
            enable = lib.mkEnableOption "Foo";
          };
        }"""
    )
    decls = declarations_in_file(f)
    assert len(decls) == 1
    assert decls[0].default_enabled is False


# ---------------------------------------------------------------------------
# extract_imports_in_file (host-style import list parsing)
# ---------------------------------------------------------------------------


def test_extract_imports_classifies_mixed_list(tmp_path: Path):
    f = tmp_path / "host.nix"
    f.write_text(
        """{
          imports = [
            "${self}/modules/nixos/base.nix"
            "${self}/users/martin/nixos.nix"
            inputs.nix-presets.nixosModules.attic
            inputs.nix-hardware.nixosModules.orin-nano
            inputs.disko.nixosModules.disko
            ./secrets.nix
          ];
        }"""
    )
    entries = extract_imports_in_file(f, KINDS)
    labels = {(e.kind, e.label) for e in entries}
    assert ("module", "modules/nixos/base.nix") in labels
    assert ("user", "user:martin") in labels
    assert ("preset", "nix-presets:attic") in labels
    assert ("hardware", "nix-hardware:orin-nano") in labels
    assert ("other", "disko:disko") in labels
    assert ("local", "./secrets.nix") in labels


def test_extract_imports_ignores_inner_attrset_imports(tmp_path: Path):
    """Only the top-level `imports = [ … ]` should be parsed; nested
    `imports = [ … ]` inside container innerConfig blocks must not pollute."""
    f = tmp_path / "host.nix"
    f.write_text(
        """{
          imports = [ ./real.nix ];
          containers.foo.innerConfig = {
            imports = [ ./should-not-show.nix ];
          };
        }"""
    )
    entries = extract_imports_in_file(f)
    labels = [e.label for e in entries]
    assert "./real.nix" in labels
    assert "./should-not-show.nix" not in labels


# ---------------------------------------------------------------------------
# any_options_decls_in_file, namespace assignments
# ---------------------------------------------------------------------------


def test_any_options_decls_finds_mkoption_form(tmp_path: Path):
    f = tmp_path / "m.nix"
    f.write_text(
        "{ lib, ... }: {\n"
        "  options.systemd.coredump.settings = lib.mkOption { };\n"
        "  options.my.foo = { };\n"
        "}\n"
    )
    assert [p for p, _ in any_options_decls_in_file(f)] == [
        "systemd.coredump.settings",
        "my.foo",
    ]


def test_consumer_paths_ignores_comparisons(tmp_path: Path):
    f = tmp_path / "h.nix"
    f.write_text('{ x = if my.role == "server" then 1 else 2; my.a.enable = true; }\n')
    assert consumer_paths_in_file(f) == {"my.a.enable"}


def test_default_enabled_top_level_enable(tmp_path: Path):
    f = tmp_path / "mod.nix"
    f.write_text(
        """{ lib, ... }: {
          options.my.services.base = {
            enable = lib.mkOption { type = lib.types.bool; default = true; };
          };
        }"""
    )
    (decl,) = declarations_in_file(f)
    assert decl.default_enabled


def test_default_enabled_ignores_sub_option_enables(tmp_path: Path):
    """A sub-option like `minio.enable` defaulting to true doesn't enable the
    module (ente's `enable` is an mkEnableOption)."""
    f = tmp_path / "mod.nix"
    f.write_text(
        """{ lib, ... }: {
          options.my.containers.ente = {
            enable = lib.mkEnableOption "Ente";
            minio.enable = lib.mkOption { type = lib.types.bool; default = true; };
            garage = {
              enable = lib.mkOption { type = lib.types.bool; default = true; };
            };
          };
        }"""
    )
    (decl,) = declarations_in_file(f)
    assert not decl.default_enabled


def test_default_enabled_ignores_default_inside_example(tmp_path: Path):
    f = tmp_path / "mod.nix"
    f.write_text(
        """{ lib, ... }: {
          options.my.services.x = {
            enable = lib.mkOption {
              type = lib.types.bool;
              example = { default = true; };
              default = false;
            };
          };
        }"""
    )
    (decl,) = declarations_in_file(f)
    assert not decl.default_enabled


# ---------------------------------------------------------------------------
# configurable namespace, users dir and input kinds
# ---------------------------------------------------------------------------


def test_other_namespace(tmp_path: Path):
    f = tmp_path / "m.nix"
    f.write_text(
        "{ lib, ... }: {\n"
        '  options.acme.web = { enable = lib.mkEnableOption "web"; };\n'
        "  options.my.ignored = { };\n"
        "}\n"
    )
    assert [d.namespace for d in declarations_in_file(f, "acme")] == ["acme.web"]
    h = tmp_path / "h.nix"
    h.write_text("{ acme = { web.enable = true; }; my.x.enable = true; }\n")
    assert consumer_paths_in_file(h, "acme") == {"acme.web.enable"}


def test_unknown_input_is_other_without_kinds():
    assert classify("inputs.nix-presets.nixosModules.attic").kind == "other"


def test_custom_users_dir():
    e = classify('"${self}/people/ann/nixos.nix"', users_dir="people")
    assert (e.kind, e.label) == ("user", "user:ann")


def test_nested_users_dir():
    e = classify('"${self}/people/users/alice/home.nix"', users_dir="people/users")
    assert (e.kind, e.label) == ("user", "user:alice")


# ---------------------------------------------------------------------------
# strings inside interpolations, block comments, scoping
# ---------------------------------------------------------------------------


def test_strip_string_inside_interpolation(tmp_path: Path):
    """An inner `''` or `"` inside `${…}` doesn't end the outer string."""
    f = tmp_path / "m.nix"
    f.write_text(
        "{ lib, cfg, ... }:\n"
        "let\n"
        "  script = ''\n"
        "    ${lib.optionalString cfg.x ''\n"
        "      echo inner\n"
        "    ''}\n"
        "  '';\n"
        '  label = "${"my.fake.enable = true;"}";\n'
        "in\n"
        "{\n"
        '  options.my.demo = { enable = lib.mkEnableOption "demo"; };\n'
        "}\n"
    )
    assert [d.namespace for d in declarations_in_file(f)] == ["my.demo"]
    assert consumer_paths_in_file(f) == set()


def test_strip_dollar_dollar_is_literal():
    out = strip_comments_and_strings('a = "$${x}"; my.b.enable = true;')
    assert "my.b.enable = true;" in out


def test_extract_imports_skips_block_comments(tmp_path: Path):
    f = tmp_path / "host.nix"
    f.write_text("{\n  imports = [ /* [ */ ./real.nix /* ./old.nix */ ];\n}\n")
    assert [e.label for e in extract_imports_in_file(f)] == ["./real.nix"]


def test_extract_imports_takes_outermost_list(tmp_path: Path):
    """A nested container's list may come first; inline `{ imports = … }` counts."""
    f = tmp_path / "host.nix"
    f.write_text(
        "{\n"
        "  containers.demo.config = {\n"
        "    imports = [ ./inner.nix ];\n"
        "  };\n"
        "  imports = [ ./real.nix ];\n"
        "}\n"
    )
    assert [e.label for e in extract_imports_in_file(f)] == ["./real.nix"]
    g = tmp_path / "inline.nix"
    g.write_text("{ imports = [ ./hw.nix ]; }\n")
    assert [e.label for e in extract_imports_in_file(g)] == ["./hw.nix"]


def test_declarations_on_one_line(tmp_path: Path):
    f = tmp_path / "m.nix"
    f.write_text("{ options.my.a = { }; options.my.b = { }; options.weird.c = 1; }\n")
    assert [d.namespace for d in declarations_in_file(f)] == ["my.a", "my.b"]
    assert [p for p, _ in any_options_decls_in_file(f)] == ["my.a", "my.b", "weird.c"]


def test_consumer_paths_ignore_mkoption_declarations(tmp_path: Path):
    f = tmp_path / "preset.nix"
    f.write_text(
        "{ lib, ... }: {\n"
        '  options.my.demo.enable = lib.mkEnableOption "demo";\n'
        "  config.my.other.enable = true;\n"
        "}\n"
    )
    assert consumer_paths_in_file(f) == {"my.other.enable"}


def test_identifier_ending_in_quotes_is_no_string(tmp_path: Path):
    f = tmp_path / "m.nix"
    f.write_text(
        "{ pkgs, lib, ... }:\n"
        "let\n"
        "  foo'' = pkgs.hello;\n"
        "  bin = \"${foo''}/bin\";\n"
        "in\n"
        "{\n"
        '  options.my.demo = { enable = lib.mkEnableOption "demo"; };\n'
        "}\n"
    )
    assert [d.namespace for d in declarations_in_file(f)] == ["my.demo"]


def test_extract_imports_prefers_returned_module_over_let_helper(tmp_path: Path):
    f = tmp_path / "host.nix"
    f.write_text(
        "{ ... }:\n"
        "let\n"
        "  helper = { imports = [ ./inner.nix ]; };\n"
        "in\n"
        "{\n"
        "  imports = [ ./real.nix ];\n"
        "}\n"
    )
    assert [e.label for e in extract_imports_in_file(f)] == ["./real.nix"]


def test_extract_imports_ignores_let_helper_when_returned_module_has_none(tmp_path: Path):
    f = tmp_path / "host.nix"
    f.write_text("{ ... }:\nlet\n  helper = { imports = [ ./unused.nix ]; };\nin\n{ }\n")
    assert extract_imports_in_file(f) == []


def test_extract_imports_ignores_sole_nested_user_module_list(tmp_path: Path):
    f = tmp_path / "host.nix"
    f.write_text(
        "{ ... }:\n{\n  home-manager.users.alice = {\n    imports = [ ./hm.nix ];\n  };\n}\n"
    )
    assert extract_imports_in_file(f) == []


def test_extract_imports_handles_parenthesized_let_and_in_paths(tmp_path: Path):
    f = tmp_path / "paren.nix"
    f.write_text(
        "{ ... }: (\n"
        "  let\n"
        "    helper = { imports = [ ./unused.nix ]; };\n"
        "  in\n"
        "  { imports = [ ./real.nix ]; }\n"
        ")\n"
    )
    assert [e.label for e in extract_imports_in_file(f)] == ["./real.nix"]

    g = tmp_path / "path_in.nix"
    g.write_text("{ imports = [ ./real.nix ]; } // import ./in/extra.nix\n")
    assert [e.label for e in extract_imports_in_file(g)] == ["./real.nix"]

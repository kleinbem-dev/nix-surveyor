# nix-surveyor

Python CLI and library that indexes a NixOS configuration flake (OPTIONS.md,
IMPORTS.md, REVDEPS.md) and reports change impact and convention drift. The
README describes the commands and `nix-surveyor.toml`.

## Layout

| Path | What lives here |
|---|---|
| `src/nix_surveyor/parse.py` | Text-level Nix parser: declarations, set option paths, imports. No paths, no config. |
| `src/nix_surveyor/config.py` | `nix-surveyor.toml` loading and path labels (`<name>/…`, sibling resolution, jj `.ws` layout). |
| `src/nix_surveyor/{options_index,imports_index,revdeps,impact,lint}.py` | One command each. |
| `tests/` | pytest; `test_commands.py` builds a small fleet in `tmp_path`. |
| `package.nix` | buildPythonPackage; the build runs the tests. |

## Rules

- Nothing fleet-specific in this repo: no host names, repo names or org names
  as defaults. Consumers configure them in `nix-surveyor.toml`.
- Generated documents must stay deterministic (sorted, no timestamps): their
  consumers commit them and CI diffs them.
- A generator that finds nothing, or a revdeps run where any host fails to
  evaluate, exits non-zero without writing, so a broken run never replaces a
  good document.
- `parse.py` keeps offsets stable (`strip_comments_and_strings` blanks with
  spaces) because line numbers in OPTIONS.md come from it.
- `just test` and `just lint` before a PR; CI runs `nix flake check`.

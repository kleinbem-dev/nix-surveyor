# nix-surveyor

Python CLI and library that indexes a NixOS configuration flake (OPTIONS.md,
IMPORTS.md, REVDEPS.md, surveyor-index.json) and reports change impact and
convention drift. The
README describes the commands and `nix-surveyor.toml`.

## Layout

| Path | What lives here |
|---|---|
| `src/nix_surveyor/parse.py` | Text-level Nix parser: declarations, set option paths, imports. No paths, no config. Behind IMPORTS.md, `impact` and `lint`. |
| `src/nix_surveyor/config.py` | `nix-surveyor.toml` loading and path labels (`<name>/…`, sibling resolution, jj `.ws` layout). |
| `src/nix_surveyor/{options_index,imports_index,revdeps,index,impact,lint}.py` | One command each. |
| `src/nix_surveyor/index.py` | Also the shared evaluation (`collect` → `Survey`) that OPTIONS.md, REVDEPS.md and the index render from. |
| `src/nix_surveyor/index.nix` | What `index` applies to each evaluated host. Inside a submodule it forces booleans only: disabled entries hold values that don't evaluate. |
| `tests/` | pytest; `test_commands.py` builds a small fleet in `tmp_path`, `test_index.py` evaluates `index.nix` with `nix-instantiate`. |
| `tests/e2e/` | A fixture fleet and `run.sh`: `docs` and `impact` on a git checkout with the real `nix` (`just e2e`, a CI step). |
| `package.nix` | buildPythonPackage; the build runs the tests. |

## Rules

- Nothing fleet-specific in this repo: no host names, repo names or org names
  as defaults. Consumers configure them in `nix-surveyor.toml`.
- Generated documents must stay deterministic (sorted, no timestamps): their
  consumers commit them and CI diffs them.
- A generator that finds nothing, or an evaluated document when any host
  fails to evaluate, exits non-zero without writing, so a broken run never
  replaces a good document.
- `parse.py` keeps offsets stable (`strip_comments_and_strings` blanks with
  spaces): `lint` reports line numbers from it.
- `just test` and `just lint` before a PR; CI runs `nix flake check` and
  `just e2e`. After touching a `nix` call, let CI's e2e step pass before you
  trust it: CI runs Determinate Nix, which differs from upstream Nix (lazy
  trees with per-call placeholder store paths, no `flake archive --dry-run`
  on a git checkout, `flake metadata` without `path` while lazy).

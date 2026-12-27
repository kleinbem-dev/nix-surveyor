# Architecture

High-level module map, data flow, and design boundaries for `nix-surveyor`.

## System Overview

```mermaid
flowchart LR
  Config["nix-surveyor.toml (src/nix_surveyor/config.py)"] --> CLI["CLI (src/nix_surveyor/cli.py)"]
  CLI --> Eval["Evaluated Survey (src/nix_surveyor/index.py + src/nix_surveyor/index.nix)"]
  CLI --> Static["Text-Level Nix Parser (src/nix_surveyor/parse.py)"]
  Eval --> Opts["OPTIONS.md (src/nix_surveyor/options_index.py)"]
  Eval --> Rev["REVDEPS.md (src/nix_surveyor/revdeps.py)"]
  Eval --> Json["surveyor-index.json (src/nix_surveyor/index.py)"]
  Static --> Imp["IMPORTS.md (src/nix_surveyor/imports_index.py)"]
  Static --> Impact["Impact Analysis (src/nix_surveyor/impact.py)"]
  Static --> Lint["Convention Lint (src/nix_surveyor/lint.py)"]
  Opts & Rev & Imp --> Render["Atomic Writer (src/nix_surveyor/render.py)"]
```

## Layout & Key Entry Points

| Path | Role | Key Entry Points |
|---|---|---|
| `src/nix_surveyor/cli.py` | Argument parser and subcommand dispatch (`docs`, `options`, `imports`, `revdeps`, `index`, `impact`, `lint`). | `src/nix_surveyor/cli.py`, `src/nix_surveyor/__main__.py` |
| `src/nix_surveyor/config.py` | Loads `nix-surveyor.toml`, resolves sibling repos (including `jj` `.ws` layouts), and formats `<repo>/...` path labels. | `src/nix_surveyor/config.py` |
| `src/nix_surveyor/parse.py` | Pure, offset-preserving text-level Nix parser for option declarations, option assignments, and imports. | `src/nix_surveyor/parse.py` |
| `src/nix_surveyor/index.py`, `src/nix_surveyor/index.nix` | Runs `nix eval` across all configured hosts/users using `index.nix` and produces the shared `Survey` model and `surveyor-index.json`. | `src/nix_surveyor/index.py`, `src/nix_surveyor/index.nix` |
| `src/nix_surveyor/options_index.py`, `src/nix_surveyor/revdeps.py`, `src/nix_surveyor/imports_index.py` | Deterministic Markdown generators for `OPTIONS.md`, `REVDEPS.md`, and `IMPORTS.md`. | `src/nix_surveyor/options_index.py`, `src/nix_surveyor/revdeps.py`, `src/nix_surveyor/imports_index.py` |
| `src/nix_surveyor/impact.py`, `src/nix_surveyor/lint.py` | Change-impact lookup (reverse dependencies + affected hosts) and convention linting with line numbers. | `src/nix_surveyor/impact.py`, `src/nix_surveyor/lint.py` |
| `src/nix_surveyor/render.py` | Shared formatting and fail-closed file output helpers. | `src/nix_surveyor/render.py` |
| `tests/`, `tests/e2e/` | Hermetic `pytest` suite (`test_parse.py`, `test_index.py`, `test_commands.py`, `test_impact.py`) plus real-`nix` fixture fleet in `tests/e2e/run.sh`. | `tests/test_index.py`, `tests/e2e/run.sh` |
| `package.nix`, `flake.nix` | `buildPythonPackage` derivation (runs `pytest`), plus `ruff`, `pyright`, and Nix linter flake checks. | `package.nix`, `flake.nix` |

## Invariants

1. **Fleet-agnostic core:** No host names, repository names, or org names are hardcoded; consumers declare everything in `nix-surveyor.toml`.
2. **Deterministic outputs:** All generated Markdown and JSON files are sorted and timestamp-free so consumer CI can diff them cleanly.
3. **Fail-closed writes:** If any host fails to evaluate or a generator produces empty output, the command exits non-zero without overwriting existing docs.
4. **Offset-preserving lexer:** `src/nix_surveyor/parse.py` blanks comments and string contents with spaces so `src/nix_surveyor/lint.py` reports exact source line numbers.
5. **Safe submodule evaluation:** `src/nix_surveyor/index.nix` forces only boolean fields inside submodules so disabled modules with unset required options do not abort evaluation.

# Changelog

## 0.3.1

- The evaluated documents work under Determinate Nix, which is what CI runs.
  Every `nix` call switches lazy trees off (they give each call its own
  placeholder store paths), and input store paths come from
  `nix flake metadata` and the lock's NAR hashes instead of
  `nix flake archive --dry-run`, which fails there on a git checkout. The lock
  is now read as evaluated, so with `NIX_OVERRIDES` applied.
- A directory module of the flake itself (`imports = [ ./hosts/alpha ]`) is
  named `hosts/alpha/default.nix` also when its source isn't in the store.
- An end-to-end test on a fixture fleet runs in CI.

## 0.3.0

- `OPTIONS.md` is rendered from the evaluated index instead of a text scan. It
  groups options by feature (the outermost attribute set with an `enable`),
  lists every file that sets one of them, modules included, and replaces the
  guessed "Default-enabled / Active on" with **Enabled on**, read from the
  evaluated value. Home-manager namespaces are included. `docs options` now
  evaluates every host.
- `docs` evaluates once for `OPTIONS.md`, `REVDEPS.md` and the new
  `docs index` (`surveyor-index.json`).
- `impact` reports from the written index when there is one: who loads the
  file, who sets the features it declares and where they are enabled. The
  text scan covers what the index doesn't have yet.

## 0.2.0

- `nix-surveyor index` writes `surveyor-index.json`: every option under the
  indexed namespaces as the module system evaluates it (declaration, the files
  that set it per host and user, where a boolean is true), plus who loads each
  module file. It sees options that helpers generate and home-manager options,
  which the text scan behind `OPTIONS.md` misses. `[index] namespaces` selects
  the namespaces (default: `lint.first_party`).
- A failed `nix` call reports the error message, not the source excerpt below it.

## 0.1.0

First release, moved out of kleinbem/nix-config's `scripts/` (`_nix_options.py`,
`generate-{options,imports,revdeps}-index.py`, `impact.py`,
`lint-conventions.py`). Paths, namespace, input kinds and sibling repos now
come from `nix-surveyor.toml` instead of being hard-coded.

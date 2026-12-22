#!/usr/bin/env bash
# End to end, the way a consumer's CI runs it: `docs` and `impact` on a git
# checkout of a small fleet, with the real `nix`. The unit tests fake every
# nix call, so only this notices when one stops working on some Nix.
# Needs the network once, for the fleet's nixpkgs (the revision this repo locks).
# shellcheck disable=SC2016 # the backticks below are Markdown, matched literally
set -euo pipefail

# A caller's git environment (a hook, for one) must not redirect the fixture's
# commits into its repository.
unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE

here="$(cd "$(dirname "$0")" && pwd)"
repo="$(cd "$here/../.." && pwd)"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

cp -r "$here/fleet" "$work/fleet"
cd "$work/fleet"
git() { command git -c user.name=e2e -c user.email=e2e@invalid -c commit.gpgsign=false "$@"; }
git init -q
git add -A
git commit -qm fleet
# Through the environment: a path with a space can't be spliced into Nix source.
rev="$(LOCK="$repo/flake.lock" nix eval --raw --impure --expr \
  '(builtins.fromJSON (builtins.readFile (builtins.getEnv "LOCK"))).nodes.nixpkgs.locked.rev')"
nix flake lock --override-input nixpkgs "github:NixOS/nixpkgs/$rev"
git add flake.lock
git commit -qm lock

surveyor() { nix run "$repo" -- -C "$work/fleet" "$@"; }
expect() {
  grep -qF -- "$2" "$1" || {
    echo "❌ $1 lacks: $2" >&2
    cat "$1" >&2
    exit 1
  }
}

surveyor docs
expect docs/OPTIONS.md '### `my.web`'
expect docs/OPTIONS.md '- **Declared:** `fleet/modules/web.nix:4`'
expect docs/OPTIONS.md '- **Configured in:** `host:alpha`, `host:beta`'
expect docs/OPTIONS.md '- **Enabled on:** alpha'
# The flake's own files are only named when its store path was recognised.
expect docs/REVDEPS.md '- `modules/web.nix` ← all hosts'
expect docs/REVDEPS.md '- `fleet` ← all hosts'
expect docs/REVDEPS.md '- `hosts/alpha/default.nix` ← alpha'
expect docs/REVDEPS.md '- `modules/unused.nix`'
expect docs/surveyor-index.json '"fleet/hosts/alpha/default.nix": {'
expect docs/IMPORTS.md '## `alpha`'

surveyor impact modules/web.nix >impact.txt
expect impact.txt '↳ loaded by: all hosts'
expect impact.txt '↳ `my.web` → host:alpha, host:beta; enabled on: alpha'

echo "✅ end-to-end: docs and impact on a git checkout"

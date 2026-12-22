#!/usr/bin/env bash
# End to end, the way a consumer's CI runs it: `docs` and `impact` on a git
# checkout of a small fleet, with the real `nix`. The unit tests fake every
# nix call, so only this notices when one stops working on some Nix.
# Needs the network once, for the fleet's nixpkgs (the revision this repo locks).
set -euo pipefail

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
rev="$(nix eval --raw --impure --expr \
  "(builtins.fromJSON (builtins.readFile $repo/flake.lock)).nodes.nixpkgs.locked.rev")"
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

# DIAG (temporary)
nix --version
nix config show | grep -i lazy || true
L="--option lazy-trees false"
nix flake metadata --json $L | python3 -c 'import json,sys; m=json.load(sys.stdin); print("META", {k: v for k, v in m.items() if k != "locks"})'
echo "GETFLAKE1 $(nix eval --impure --raw $L --expr '(builtins.getFlake (toString ./.)).outPath')"
echo "GETFLAKE2 $(nix eval --impure --raw $L --expr '(builtins.getFlake (toString ./.)).outPath')"
for i in 1 2; do
  nix eval --impure --json $L .#nixosConfigurations.alpha --apply 'c: [ (builtins.head (builtins.filter (f: builtins.match ".*nixos/modules.*" f != null) (builtins.concatMap (n: map (i: i.file) n.imports) c.graph))) ] ++ builtins.filter (f: builtins.match ".*(web.nix|hosts/alpha).*" f != null) (map (n: n.file) c.graph)'
  echo
done
PYTHONPATH="$repo/src" python3 -c 'from nix_surveyor.revdeps import store_path; print("CALC", store_path("sha256-NxW4dvb9hbBje56jymYsBWiG0ychvcbDJknuLDnO7zE="))'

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

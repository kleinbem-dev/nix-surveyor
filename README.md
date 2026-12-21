# nix-surveyor

Maps a NixOS configuration flake so you (or an AI assistant) can see what a
change reaches before you make it:

| Command | Output |
|---|---|
| `nix-surveyor docs options` | `OPTIONS.md`: every option namespace you declare, where, its sub-options, and which hosts, users and presets set it |
| `nix-surveyor docs imports` | `IMPORTS.md`: each host's top-level imports by kind, plus a reverse index |
| `nix-surveyor docs revdeps` | `REVDEPS.md`: which hosts and home-manager users load each module file, transitive imports included (evaluates every host) |
| `nix-surveyor impact FILE…` / `--changed` | Blast radius of changed files, on the terminal |
| `nix-surveyor lint [--strict]` | Hosts and users only set options; modules declare them |

`docs` with no names writes all three. The generated files are plain Markdown
meant to be committed and grepped.

## How it works

`options`, `imports`, `impact` and `lint` read the Nix sources as text: they
blank comments and strings, then match `options.<ns>.… = {`, `<ns>.x.y = …`,
`<ns> = { … }` and `imports = [ … ]`. They are fast and never evaluate, but
only see what is written literally (an option set through `mkMerge` or a
generated attribute name is missed).

`revdeps` evaluates each `nixosConfigurations.<host>` and reads the module
system's `graph`, so it is exact, but takes as long as evaluating the fleet.
A host that fails to evaluate leaves the old `REVDEPS.md` in place.

It assumes the "switchboard" layout: modules declare options under one
namespace (`my.*` by default), hosts and users opt in by setting them.

## Setup

Add `nix-surveyor.toml` at the root of your configuration flake:

```toml
name = "nix-config"            # label in generated paths (default: directory name)
namespace = "my"               # option namespace your modules declare
module_dirs = ["modules/nixos", "modules/home-manager", "../nix-presets"]
consumer_dirs = ["hosts", "users", "../nix-presets"]
hosts_dir = "hosts"            # one directory per host, entry point default.nix
users_dir = "users"
output_dir = "docs"
regenerate_hint = "just docs"  # shown in the generated files' header

[imports.input_kinds]          # flake input -> kind, for IMPORTS.md
nix-presets = "preset"
nix-hardware = "hardware"

[impact.siblings]              # sibling checkouts --changed also scans
nix-presets = "preset"

[revdeps]
owners = ["your-github-owner"] # inputs from these owners are indexed per file
skip_inputs = ["secrets"]      # never indexed
unused_scan = ["modules/nixos", "modules/home-manager"]

[lint]
first_party = ["my", "modules"]
extra_namespaces = ["stylix"]  # third-party namespaces modules may extend
```

Paths are relative to the file. `../name` is a sibling checkout next to the
repo; from a jj workspace at `<repo>.ws/<name>/` it resolves next to
`<repo>.ws/` instead.

Run it from anywhere inside the repo:

```bash
nix run github:kleinbem-dev/nix-surveyor -- docs
nix run github:kleinbem-dev/nix-surveyor -- impact --changed
```

Or add it as a flake input and use `packages.<system>.default`. For your own
Python scripts that build on the parser, `overlays.default` adds
`python3Packages.nix-surveyor`:

```python
from pathlib import Path

from nix_surveyor.config import find_config, load
from nix_surveyor.parse import declarations_in_file

cfg = load(find_config(Path.cwd()))
```

`NIX_OVERRIDES` is passed to every `nix` call `revdeps` makes, for example
`--override-input secrets ./dummy-secrets` in CI.

## Development

```bash
nix develop
just test     # pytest
just lint     # ruff, pyright, nixfmt, statix, deadnix
just check    # nix flake check, as CI runs it
```

## License

MIT

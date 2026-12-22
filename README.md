# nix-surveyor

Maps a NixOS configuration flake so you (or an AI assistant) can see what a
change reaches before you make it:

| Command | Output |
|---|---|
| `nix-surveyor docs options` | `OPTIONS.md`: every option an evaluated host or user has under your namespaces, grouped by feature: where it is declared, its sub-options, which hosts, users and modules set it, and where it is enabled |
| `nix-surveyor docs imports` | `IMPORTS.md`: each host's top-level imports by kind, plus a reverse index |
| `nix-surveyor docs revdeps` | `REVDEPS.md`: which hosts and home-manager users load each module file, transitive imports included |
| `nix-surveyor docs index` | `surveyor-index.json`: the same as `OPTIONS.md` and `REVDEPS.md` per option and per file, for scripts and `jq` |
| `nix-surveyor index -o FILE` | The index alone, to a file or with `-o -` to stdout |
| `nix-surveyor impact FILE…` / `--changed` | Blast radius of changed files, on the terminal |
| `nix-surveyor lint [--strict]` | Hosts and users only set options; modules declare them |

`docs` with no names writes all four. The generated files are sorted and carry
no timestamps: they are meant to be committed and grepped.

## How it works

`docs options`, `docs revdeps` and `docs index` evaluate each
`nixosConfigurations.<host>` once, shared between them, and read the module
system's result: the options under your namespaces for the system and each
home-manager user, and the module `graph`. That is exact. It finds options a
helper function generates, options inside `types.submodule`, and definitions
made through `mkMerge` or another module. It takes as long as evaluating the
fleet, and a host that fails to evaluate leaves the old files in place.

`impact` reads the written `surveyor-index.json` when there is one: who loads
the file, who sets the features it declares (also through a helper file that
only holds the option's text), where they are enabled, and which other
features the file sets. It never evaluates, so it is as current as the last
`docs` run; what the index doesn't know yet (an option added since) comes from
the text scan and is marked `(scanned: not in the index)`.

`docs imports`, `lint` and `impact` without an index read the Nix sources as text: they blank
comments and strings, then match `options.<ns>.… = {`, `<ns>.x.y = …`,
`<ns> = { … }` and `imports = [ … ]`. They are fast and never evaluate, but
only see what is written literally.

`OPTIONS.md` groups options by feature: the outermost attribute set that has
an `enable` option (`my.containers.web` with `enable`, `port`, `tls.enable`
below it). **Configured in** lists the files that set any option of the
group, **Enabled on** where its `enable` is true.

One entry of `surveyor-index.json`:

```json
"my.web.enable": {
  "type": "bool",
  "declared": ["nix-config/modules/nixos/web.nix:12"],
  "modules": ["nix-config/modules/nixos/web.nix"],
  "set_by": {
    "nix-config/hosts/alpha/default.nix": ["alpha"]
  },
  "true_on": ["alpha"]
}
```

`declared` is where the option is written, `modules` the module files that
declare it (they differ when a helper builds the option). `set_by` maps each
file that defines the option to the hosts and `user@host`s it does so for; the
default alone is not listed. `true_on` exists for evaluated booleans. Next to `options`,
`files` lists who loads or disables each file of your own inputs, and `inputs`
who loads anything from each flake input.

Limits of the evaluated documents:

- Options of `attrsOf` and `listOf` submodule elements appear as
  `my.sites.<name>.root` and `my.rules.*.port` with their declaration only;
  `set_by` is `null` and there is no `true_on`. `OPTIONS.md` lists them with
  the option that holds them.
- A definition under a `mkIf` that is off doesn't count. Inside a
  `types.submodule` option this only holds for a `mkIf` around the whole
  definition: one further in is not evaluated (values there may not evaluate
  while the feature is off), so its file is listed.
- Definitions written as a function or pulled in through `imports` inside a
  submodule are not attributed to a file.
- A top-level definition whose value fails to evaluate fails its host.
  `docs revdeps` then still works when asked for on its own: it reads the
  module graph only.
- Inside a submodule only booleans are read. If one of them fails to evaluate,
  the host is read again without them, with a warning, and is listed under
  `unread_values`: `true_on` then lacks it for options inside submodules.
- Options declared only in a `revdeps.skip_inputs` input are left out.
- Only what an evaluated host or user loads is seen. An option declared in a
  module that none of them imports is not listed (`REVDEPS.md` names such
  files under "Unused").
- nix-on-droid hosts and flake-parts modules are not covered.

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

[index]
namespaces = ["my", "modules"] # option namespaces to index (default: lint.first_party)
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

`NIX_OVERRIDES` is passed to every `nix` call, for example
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

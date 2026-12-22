default:
    @just --list

# Run the test suite.
test *args:
    PYTHONPATH=src python3 -m pytest {{args}}

# ruff, pyright and the Nix linters, as CI runs them.
lint:
    ruff check .
    ruff format --check .
    pyright
    find . -name '*.nix' -not -path './.*' -print0 | xargs -0 nixfmt --check
    statix check .
    deadnix --fail .

# Format Python and Nix.
fmt:
    ruff format .
    ruff check --fix .
    find . -name '*.nix' -not -path './.*' -print0 | xargs -0 nixfmt

# Everything CI checks.
check:
    nix flake check -L

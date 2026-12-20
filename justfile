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
    nixfmt --check *.nix
    statix check .
    deadnix --fail .

# Format Python and Nix.
fmt:
    ruff format .
    ruff check --fix .
    nixfmt *.nix

# Everything CI checks.
check:
    nix flake check -L

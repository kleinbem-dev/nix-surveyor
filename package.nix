# A Python package, so callPackage it from a Python package set:
# `python3Packages.callPackage ./package.nix { }`. Nix code that wants the
# library next to its own scripts uses `python3.withPackages`.
{
  lib,
  buildPythonPackage,
  hatchling,
  pytestCheckHook,
  gitMinimal,
  nixVersions,
  # For the nixpkgs source: `path` alone is a Python package in this set.
  pkgs,
}:
let
  init = builtins.readFile ./src/nix_surveyor/__init__.py;
in
buildPythonPackage {
  pname = "nix-surveyor";
  version = builtins.head (builtins.match ''.*__version__ = "([^"]+)".*'' init);
  pyproject = true;

  src = lib.fileset.toSource {
    root = ./.;
    fileset = lib.fileset.unions [
      ./pyproject.toml
      ./README.md
      ./LICENSE
      ./src
      ./tests
    ];
  };

  build-system = [ hatchling ];

  # test_impact builds throwaway git repos; test_index evaluates index.nix
  # against nixpkgs' module system.
  nativeCheckInputs = [
    pytestCheckHook
    gitMinimal
    nixVersions.stable
  ];
  env.NIX_SURVEYOR_TEST_LIB = builtins.path {
    path = pkgs.path + "/lib";
    name = "nixpkgs-lib";
  };
  # index reads index.nix from the installed package.
  pythonImportsCheck = [
    "nix_surveyor"
    "nix_surveyor.index"
  ];

  meta = {
    description = "Survey a NixOS flake: option index, import map, reverse dependencies, change impact and convention lint";
    homepage = "https://github.com/kleinbem-dev/nix-surveyor";
    license = lib.licenses.mit;
    mainProgram = "nix-surveyor";
  };
}

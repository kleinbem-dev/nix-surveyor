# A Python package, so callPackage it from a Python package set:
# `python3Packages.callPackage ./package.nix { }`. Nix code that wants the
# library next to its own scripts uses `python3.withPackages`.
{
  lib,
  buildPythonPackage,
  hatchling,
  pytestCheckHook,
  gitMinimal,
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

  # test_impact builds throwaway git repos.
  nativeCheckInputs = [
    pytestCheckHook
    gitMinimal
  ];
  pythonImportsCheck = [ "nix_surveyor" ];

  meta = {
    description = "Survey a NixOS flake: option index, import map, reverse dependencies, change impact and convention lint";
    homepage = "https://github.com/kleinbem-dev/nix-surveyor";
    license = lib.licenses.mit;
    mainProgram = "nix-surveyor";
  };
}

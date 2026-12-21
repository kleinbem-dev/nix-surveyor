{
  description = "Survey a NixOS flake: option index, import map, reverse dependencies, change impact and convention lint";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";

  outputs =
    { nixpkgs, self, ... }:
    let
      inherit (nixpkgs) lib;
      systems = [
        "x86_64-linux"
        "aarch64-linux"
        "aarch64-darwin"
      ];
      forAllSystems =
        f:
        lib.genAttrs systems (
          system:
          f {
            inherit system;
            pkgs = nixpkgs.legacyPackages.${system};
          }
        );
    in
    {
      formatter = forAllSystems ({ pkgs, ... }: pkgs.nixfmt-tree);

      packages = forAllSystems (
        { pkgs, ... }:
        rec {
          nix-surveyor = pkgs.python3Packages.callPackage ./package.nix { };
          default = nix-surveyor;
        }
      );

      apps = forAllSystems (
        { system, ... }:
        {
          default = {
            type = "app";
            program = lib.getExe self.packages.${system}.nix-surveyor;
            meta.description = "Write a flake's option, import and revdeps indexes; impact and lint";
          };
        }
      );

      # Adds python3Packages.nix-surveyor, for `python3.withPackages`.
      overlays.default = _final: prev: {
        pythonPackagesExtensions = prev.pythonPackagesExtensions ++ [
          (pyFinal: _: { nix-surveyor = pyFinal.callPackage ./package.nix { }; })
        ];
      };

      checks = forAllSystems (
        { pkgs, system }:
        let
          src = lib.fileset.toSource {
            root = ./.;
            fileset = lib.fileset.unions [
              ./pyproject.toml
              ./src
              ./tests
              (lib.fileset.fileFilter (f: f.hasExt "nix") ./.)
            ];
          };
          pyEnv = pkgs.python3.withPackages (p: [ p.pytest ]);
        in
        {
          # Builds the package, which runs the test suite.
          package = self.packages.${system}.nix-surveyor;
          lint =
            pkgs.runCommandLocal "nix-surveyor-lint"
              {
                nativeBuildInputs = [
                  pkgs.ruff
                  pkgs.pyright
                  pkgs.nixfmt
                  pkgs.statix
                  pkgs.deadnix
                  pkgs.findutils
                ];
              }
              ''
                cp -r ${src} src
                chmod -R +w src
                cd src
                ruff check --no-cache .
                ruff format --no-cache --check .
                HOME=$TMPDIR pyright --pythonpath ${pyEnv}/bin/python3
                find . -name '*.nix' -print0 | xargs -0 nixfmt --check
                statix check .
                deadnix --fail .
                touch $out
              '';
        }
      );

      devShells = forAllSystems (
        { pkgs, ... }:
        {
          default = pkgs.mkShell {
            packages = [
              (pkgs.python3.withPackages (p: [ p.pytest ]))
              pkgs.ruff
              pkgs.pyright
              pkgs.nixfmt
              pkgs.statix
              pkgs.deadnix
              pkgs.just
              pkgs.gitMinimal # tests/test_impact.py
            ];
          };
        }
      );
    };
}

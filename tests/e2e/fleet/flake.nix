{
  description = "A two-host fleet for nix-surveyor's end-to-end test";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";

  outputs =
    { nixpkgs, ... }:
    {
      nixosConfigurations = nixpkgs.lib.genAttrs [ "alpha" "beta" ] (
        host:
        nixpkgs.lib.nixosSystem {
          modules = [
            ./modules/web.nix
            ./hosts/${host}
            { nixpkgs.hostPlatform = "x86_64-linux"; }
          ];
        }
      );
    };
}

{ lib, ... }:
{
  options.my.web = {
    enable = lib.mkEnableOption "the web server";
    port = lib.mkOption {
      type = lib.types.port;
      default = 80;
    };
  };
}

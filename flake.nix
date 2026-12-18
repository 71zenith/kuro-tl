{
  description = "Trails through Daybreak (Kuro 1) AI retranslation toolkit";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
  };

  outputs = {
    self,
    nixpkgs,
  }: let
    system = "x86_64-linux";
    pkgs = import nixpkgs {inherit system;};
  in {
    devShells.${system}.default = pkgs.mkShell {
      packages = with pkgs; [
        rclone
        git
        sqlite
        visidata
        uv
        python312
        rustc
        cargo
        pkg-config
      ];

      LD_LIBRARY_PATH = pkgs.lib.makeLibraryPath [
        pkgs.stdenv.cc.cc.lib
        pkgs.zlib
      ];

      shellHook = ''
        export PYTHONUTF8=1
        export PYTHONIOENCODING=utf-8
        export UV_PYTHON="${pkgs.python312}/bin/python3"
        export UV_PYTHON_PREFERENCE="only-system"
        export PATH="$PWD/tools/Ingert/target/release:$PATH"
      '';
    };
  };
}

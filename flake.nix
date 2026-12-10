{
  description = "Slack Web API CLI for people and coding agents";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.05";
    treefmt-nix = {
      url = "github:numtide/treefmt-nix";
      inputs.nixpkgs.follows = "nixpkgs";
    };
  };

  outputs =
    {
      self,
      nixpkgs,
      treefmt-nix,
    }:
    let
      systems = [
        "x86_64-linux"
        "aarch64-linux"
        "aarch64-darwin"
      ];
      forAllSystems = f: nixpkgs.lib.genAttrs systems (system: f nixpkgs.legacyPackages.${system});
      treefmt = forAllSystems (pkgs: treefmt-nix.lib.evalModule pkgs ./treefmt.nix);
    in
    {
      packages = forAllSystems (
        pkgs:
        let
          default = pkgs.callPackage ./package.nix { };
        in
        {
          inherit default;
          # The release assets: the wheel and source archive for PyPI, and the
          # wheel's files as one executable zipapp that needs only python3.
          dist =
            pkgs.runCommand "slack-cli-dist-${default.version}"
              { nativeBuildInputs = [ (pkgs.python3.withPackages (ps: [ ps.flit-core ])) ]; }
              ''
                mkdir -p $out app sdist
                cp ${default.dist}/*.whl $out/
                (cd ${default.src} && python3 -c 'import sys; from flit_core import buildapi; buildapi.build_sdist(sys.argv[1])' $out)
                tar -xzf $out/*.tar.gz -C sdist
                (cd sdist/* && python3 -c 'import sys; from flit_core import buildapi; buildapi.build_wheel(sys.argv[1])' $TMPDIR)
                python3 -m zipfile -e $out/*.whl app
                printf 'import sys\n\nfrom slack_cli.cli import main\n\nsys.exit(main())\n' > app/__main__.py
                python3 -m zipapp app -p '/usr/bin/env python3' -c -o $out/slack.pyz
                for python in python3 ${pkgs.python311}/bin/python3; do
                  test "$(HOME=$TMPDIR $python $out/slack.pyz --version)" = "slack-cli ${default.version}"
                  HOME=$TMPDIR $python $out/slack.pyz manifest bot >/dev/null
                done
              '';
        }
      );

      formatter = forAllSystems (pkgs: treefmt.${pkgs.stdenv.hostPlatform.system}.config.build.wrapper);

      checks = forAllSystems (
        pkgs:
        let
          inherit (pkgs.stdenv.hostPlatform) system;
        in
        {
          package = self.packages.${system}.default;
          formatting = treefmt.${system}.config.build.check self;
          inherit (self.packages.${system}) dist;
          python311 = self.packages.${system}.default.override { python3Packages = pkgs.python311Packages; };
        }
      );

      devShells = forAllSystems (pkgs: {
        default = pkgs.mkShellNoCC {
          packages = [
            pkgs.python311
            treefmt.${pkgs.stdenv.hostPlatform.system}.config.build.wrapper
          ];
          shellHook = ''
            export PYTHONPATH="$PWD/src"
          '';
        };
      });
    };
}

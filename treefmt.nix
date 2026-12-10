{
  projectRootFile = "flake.nix";
  programs = {
    nixfmt.enable = true;
    statix.enable = true;
    deadnix.enable = true;
    ruff-format.enable = true;
    ruff-check.enable = true;
    actionlint.enable = true;
  };
}

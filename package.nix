{
  lib,
  python3Packages,
  versionCheckHook,
  tokenFile ? null,
}:
let
  inherit (lib.importTOML ./pyproject.toml) project;
in
python3Packages.buildPythonApplication {
  pname = project.name;
  inherit (project) version;
  pyproject = true;

  src = lib.fileset.toSource {
    root = ./.;
    fileset = lib.fileset.unions [
      ./pyproject.toml
      ./README.md
      ./LICENSE
      ./src
      ./skills
      ./tests
    ];
  };

  build-system = [ python3Packages.flit-core ];

  makeWrapperArgs = lib.optionals (tokenFile != null) [
    "--set-default"
    "SLACK_TOKEN_FILE"
    tokenFile
  ];

  postInstall = ''
    install -Dm644 -t $out/share/slack-cli/skills/slack skills/slack/SKILL.md
  '';

  nativeCheckInputs = [ python3Packages.unittestCheckHook ];
  unittestFlags = [
    "-s"
    "tests"
    "-v"
  ];
  preCheck = ''
    export HOME=$TMPDIR
  '';

  nativeInstallCheckInputs = [ versionCheckHook ];
  pythonImportsCheck = [ "slack_cli" ];

  meta = {
    inherit (project) description;
    homepage = project.urls.Homepage;
    license = lib.licenses.mit;
    mainProgram = "slack";
    platforms = lib.platforms.unix;
  };
}

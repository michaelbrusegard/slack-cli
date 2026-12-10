{
  lib,
  stdenvNoCC,
  makeWrapper,
  python3,
  tokenFile ? null,
}:
stdenvNoCC.mkDerivation (finalAttrs: {
  pname = "slack-cli";
  version = "2.2.0";

  src = lib.fileset.toSource {
    root = ./.;
    fileset = lib.fileset.unions [
      ./slack.py
      ./manifests
      ./skills
    ];
  };

  nativeBuildInputs = [ makeWrapper ];

  dontConfigure = true;
  dontBuild = true;

  installPhase = ''
    runHook preInstall
    install -Dm644 slack.py $out/libexec/slack-cli/slack.py
    install -Dm644 -t $out/share/slack-cli/manifests manifests/*.json
    install -Dm644 -t $out/share/slack-cli/skills/slack skills/slack/SKILL.md
    makeWrapper ${python3.interpreter} $out/bin/slack \
      --add-flags "-I $out/libexec/slack-cli/slack.py" \
      --set SLACK_CLI_MANIFESTS $out/share/slack-cli/manifests \
      ${lib.optionalString (
        tokenFile != null
      ) "--set-default SLACK_TOKEN_FILE ${lib.escapeShellArg tokenFile}"}
    runHook postInstall
  '';

  doInstallCheck = true;
  installCheckPhase = ''
    runHook preInstallCheck
    export HOME=$TMPDIR
    $out/bin/slack help >/dev/null
    $out/bin/slack help send >/dev/null
    test "$($out/bin/slack --version)" = "slack-cli ${finalAttrs.version}"
    runHook postInstallCheck
  '';

  meta = {
    description = "Slack Web API CLI for people and coding agents";
    homepage = "https://github.com/michaelbrusegard/slack-cli";
    license = lib.licenses.mit;
    mainProgram = "slack";
    platforms = lib.platforms.unix;
  };
})

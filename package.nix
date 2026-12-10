{
  lib,
  stdenvNoCC,
  makeWrapper,
  python3,
  tokenFile ? null,
}:
stdenvNoCC.mkDerivation {
  pname = "slack-cli";
  version = "2.1.0";

  src = lib.fileset.toSource {
    root = ./.;
    fileset = lib.fileset.unions [
      ./slack.py
      ./manifests
    ];
  };

  nativeBuildInputs = [ makeWrapper ];

  dontConfigure = true;
  dontBuild = true;

  installPhase = ''
    runHook preInstall
    install -Dm644 slack.py $out/libexec/slack-cli/slack.py
    install -Dm644 -t $out/share/slack-cli/manifests manifests/*.json
    # -I ignores PYTHON* variables and user site-packages: the CLI is stdlib only.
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
    ${python3.interpreter} -c 'import ast, sys; ast.parse(open(sys.argv[1]).read())' slack.py
    $out/bin/slack help >/dev/null
    $out/bin/slack help send >/dev/null

    echo xoxb-0-0-installcheck > $TMPDIR/bot-token
    for command in "search x" "search-files x" unreads; do
      if $out/bin/slack --token-file $TMPDIR/bot-token $command 2>$TMPDIR/err; then
        echo "slack $command ran with a bot token" >&2
        exit 1
      fi
      grep -q 'needs a user token' $TMPDIR/err
    done
    runHook postInstallCheck
  '';

  meta = {
    description = "Slack Web API CLI for people and coding agents (user or bot token)";
    license = lib.licenses.mit;
    mainProgram = "slack";
    platforms = lib.platforms.unix;
  };
}

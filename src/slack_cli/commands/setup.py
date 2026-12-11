import getpass
import importlib.metadata
import importlib.resources
import json
import os
import sys
import tempfile

from slack_cli.client import Client, header_scopes, token_file_path
from slack_cli.core import TOKEN_ENV, SlackError, emit_json, out, warn
from slack_cli.registry import USER_ONLY, command


def manifest_text(kind):
    return (
        importlib.resources.files("slack_cli")
        .joinpath("manifests", f"{kind}.json")
        .read_text(encoding="utf-8")
    )


def manifest_scopes(kind):
    try:
        return json.loads(manifest_text(kind))["oauth_config"]["scopes"][kind]
    except (OSError, ValueError, KeyError):
        return None


def manifest_args(p):
    p.add_argument("kind", choices=["user", "bot"])


@command(
    "manifest",
    "print an example Slack app manifest for a user or bot token",
    """\
Usage: slack manifest <user|bot>

Prints a Slack app manifest with the scopes the CLI uses. Paste it into
https://api.slack.com/apps -> Create New App -> From a manifest, install the
app, and pass the token it shows to `slack login`. `user` issues a user token
(xoxp-) that acts as you; `bot` issues a bot token (xoxb-) that posts as the
bot and turns on Socket Mode.

Example:
  slack manifest user | pbcopy""",
    args=manifest_args,
)
def cmd_manifest(ctx, a):
    sys.stdout.write(manifest_text(a.kind))


@command(
    "login",
    "check a Slack token and save it for later commands",
    """\
Usage: slack login [--token-file PATH]

Prompts for a user (xoxp-) or bot (xoxb-) token, or reads one line from stdin,
checks it with auth.test, and saves it with mode 0600 to PATH, $SLACK_TOKEN_FILE,
or ~/.config/slack-cli/token. Refuses to replace a symlink, which another tool
manages. Get a token by creating a Slack app from an example manifest:
`slack manifest user` or `slack manifest bot`.

Example:
  slack login < token.txt""",
)
def cmd_login(ctx, a):
    target = token_file_path(ctx.token_file)
    if os.path.islink(target):
        raise SlackError(
            f"{target} is a symlink, so something else manages it; "
            "pass --token-file to save the token somewhere else"
        )
    if sys.stdin.isatty():
        token = getpass.getpass("Slack token (xoxp-... or xoxb-...): ")
    else:
        token = sys.stdin.readline()
    client = Client(token=token)
    kind = client.kind()
    r = client.call("auth.test")
    directory = os.path.dirname(target) or "."
    os.makedirs(directory, mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".token.")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(client.token() + "\n")
    os.replace(tmp, target)
    info = {
        "user": r.get("user"),
        "team": r.get("team"),
        "token_kind": kind,
        "token_file": target,
    }
    if ctx.json:
        emit_json(info)
    else:
        out(
            f"logged in as @{info['user']} on {info['team']} with a "
            f"{info['token_kind']} token; saved to {target}"
        )
    if os.environ.get(TOKEN_ENV, "").strip() and not ctx.token_file:
        warn(f"${TOKEN_ENV} is set and is used instead of {target}")


@command(
    "whoami",
    "show the authenticated user, team, and token scopes",
    """\
Usage: slack whoami

Calls auth.test. Shows whether the token is a user (xoxp-) or bot (xoxb-) token,
which file it came from, its scopes, and any scopes from the example manifest for
that kind of token that it lacks (those need an app reinstall).""",
)
def cmd_whoami(ctx, a):
    r = ctx.client.call("auth.test")
    scopes = header_scopes(ctx.client.last_headers)
    kind = ctx.client.kind()
    wanted = manifest_scopes(kind) if kind in ("user", "bot") else None
    missing = sorted(set(wanted) - set(scopes)) if wanted is not None and scopes else []
    info = {
        k: r.get(k)
        for k in (
            "user",
            "user_id",
            "bot_id",
            "team",
            "team_id",
            "url",
            "enterprise_id",
        )
    }
    info["token_kind"] = kind
    info["token_source"] = ctx.client.token_source
    info["scopes"] = scopes
    info["missing_manifest_scopes"] = missing
    if ctx.json:
        return emit_json(info)
    bot = f", bot {info['bot_id']}" if info.get("bot_id") else ""
    out(f"user:  @{info['user']} ({info['user_id']}{bot})")
    out(f"team:  {info['team']} ({info['team_id']})  {info['url']}")
    out(f"token: {kind} token from {info['token_source']}")
    if kind == "bot":
        out(f"       user-token-only commands: {', '.join(USER_ONLY)}")
    out(f"scopes: {', '.join(scopes) or '(unknown)'}")
    if missing:
        out(
            f"scopes in the example {kind} manifest this token lacks: {', '.join(missing)}"
        )
        out(
            f"  -> add them to the Slack app (see: slack manifest {kind}) and reinstall it"
        )

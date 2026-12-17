"""slack: a Slack Web API CLI for people and coding agents.

Standard library only. Auth is a Slack user (xoxp-) or bot
(xoxb-) token, or an app-level (xapp-) token for `slack listen`, from --token-file,
$SLACK_TOKEN, $SLACK_TOKEN_FILE, or the file `slack login` writes. The token is
never printed or logged.
"""

import argparse
import contextlib
import difflib
import os
import sys

from slack_cli.client import Client
from slack_cli.commands import COMMANDS
from slack_cli.context import Ctx
from slack_cli.core import VERSION, SlackError, UsageError, out
from slack_cli.registry import USER_ONLY

GLOBAL_HELP = """\
Global flags (any position):
  --json              normalized JSON on stdout (every read command; writes print the API response)
  --refresh           refetch cached users/channels/usergroups (cache: ~/.cache/slack-cli, 6-24h TTL)
  --long              multi-line message bodies instead of one line per message
  --token-file PATH   read the Slack token from PATH instead of $SLACK_TOKEN,
                      $SLACK_TOKEN_FILE, or ~/.config/slack-cli/token
  -h, --help          help for a command (same as: slack help <command>)"""


GROUPS = [
    (
        "Read",
        [
            "search",
            "search-files",
            "history",
            "thread",
            "unreads",
            "file",
            "canvas read",
            "list read",
            "reactions",
            "pins",
            "bookmarks",
            "scheduled",
            "permalink",
        ],
    ),
    ("Events", ["listen"]),
    ("Setup", ["login", "whoami", "manifest"]),
    (
        "People and conversations",
        [
            "users",
            "user",
            "channels",
            "conversations",
            "members",
            "usergroups",
            "emoji",
        ],
    ),
    (
        "Write (all support --dry-run)",
        [
            "send",
            "schedule",
            "unschedule",
            "edit",
            "delete",
            "react",
            "unreact",
            "upload",
            "create-channel",
            "open",
            "invite",
            "canvas create|edit|sections",
            "list create|add|update",
        ],
    ),
    ("Raw", ["api"]),
]


MAIN_HELP = """\
slack - Slack Web API from the command line, for people and coding agents.

Usage: slack <command> [args] [--json] [--refresh] [--token-file PATH]
       slack help <command>

{groups}

{global_help}

References:
  conversations  #name, name (fuzzy), C/G/D ID, permalink, or @user / email for a DM
  users          @handle, display or real name (case-insensitive, fuzzy), email, U ID, or <@U..>
  messages       a permalink (reply links with ?thread_ts= work), or: <channel> <ts>
  times          2d, 5h, 30m, 1w, today, yesterday, YYYY-MM-DD, YYYY-MM-DDTHH:MM, epoch ts

Text output: one message per line as
  [ts time] author: text [markers]  <permalink>
where ⏎ marks a line break, "» " marks the message a permalink pointed at, and bot
content from blocks, attachments, and files is included.

Auth: a Slack user token (xoxp-) or bot token (xoxb-), from the first of
--token-file, $SLACK_TOKEN, $SLACK_TOKEN_FILE, and ~/.config/slack-cli/token, which
`slack login` writes. A bot token works for every command except those marked
(user token); `slack listen` takes the app's app-level token (xapp-) instead.
`slack whoami` shows which kind is in use. Never read the token
yourself; use `slack api <method> key=value` for anything not covered here.

Out of scope (needs undocumented APIs or a browser xoxc token): native Slack drafts,
unread thread replies (Threads view), saved items / Later, huddles, and activity.
"""


def main_help(kind=None):
    hide = set(USER_ONLY) if kind == "bot" else set()
    groups = []
    for title, names in GROUPS:
        groups.append(title + ":")
        for n in names:
            key = n.split()[0]
            if key in hide:
                continue
            summary = COMMANDS[key]["summary"] if key in COMMANDS else ""
            if key in ("canvas", "list"):
                summary = {
                    "canvas read": "read a canvas as text",
                    "list read": "read the items of a Slack List",
                    "canvas create|edit|sections": "create or edit a canvas; find section IDs",
                    "list create|add|update": "create a List, add or update items",
                }[n]
            groups.append(f"  {n:<28} {summary}")
        groups.append("")
    if hide:
        groups.append(
            f"Hidden because the token is a bot token: {', '.join(USER_ONLY)} "
            "(they need a user token)"
        )
    return MAIN_HELP.format(groups="\n".join(groups).rstrip(), global_help=GLOBAL_HELP)


def local_token_kind(token_file):
    """The token's kind from its prefix, without calling Slack; None if unreadable."""
    try:
        return Client(token_file).kind()
    except SlackError:
        return None


def command_help(name):
    c = COMMANDS[name]
    real = c.get("alias_of", name)
    text = f"slack {real} - {c['summary']}\n\n{c['usage'].rstrip()}\n\n{GLOBAL_HELP}\n"
    if COMMANDS[real].get("aliases"):
        text += f"\nAliases: {', '.join(COMMANDS[real]['aliases'])}\n"
    return text


class Parser(argparse.ArgumentParser):
    def __init__(self, command_name, **kw):
        super().__init__(
            prog=f"slack {command_name}", add_help=False, allow_abbrev=False, **kw
        )
        self.command_name = command_name

    def error(self, message):
        raise UsageError(message, self.command_name)


def build_parser(name):
    p = Parser(name)
    args = COMMANDS[name].get("args")
    if args:
        args(p)
    return p


def preprocess(argv):
    """Pull global flags out of argv (stopping at --)."""
    flags = {
        "json": False,
        "refresh": False,
        "long": False,
        "help": False,
        "token_file": None,
    }
    rest = []
    passthrough = False
    args = iter(argv)
    for arg in args:
        if passthrough:
            rest.append(arg)
        elif arg == "--":
            passthrough = True
            rest.append(arg)
        elif arg == "--token-file":
            flags["token_file"] = next(args, None)
            if not flags["token_file"]:
                raise UsageError("--token-file needs a path")
        elif arg.startswith("--token-file="):
            flags["token_file"] = arg.partition("=")[2]
        elif arg in ("--json", "--refresh", "--long"):
            flags[arg[2:]] = True
        elif arg in ("-h", "--help"):
            flags["help"] = True
        else:
            rest.append(arg)
    return flags, rest


def run(argv):
    flags, args = preprocess(argv)
    if not args or args[0] == "help":
        topic = args[1] if len(args) > 1 else None
        if topic and topic not in COMMANDS:
            raise UsageError(f"unknown command: {topic}")
        sys.stdout.write(
            command_help(topic)
            if topic
            else main_help(local_token_kind(flags["token_file"]))
        )
        return 0
    if args[0] in ("--version", "version"):
        out(f"slack-cli {VERSION}")
        return 0
    name = args[0]
    if name not in COMMANDS:
        close = difflib.get_close_matches(name, list(COMMANDS), n=1)
        hint = f"; did you mean '{close[0]}'?" if close else ""
        raise UsageError(f"unknown command: {name}{hint}")
    if flags["help"]:
        sys.stdout.write(command_help(name))
        return 0
    real = COMMANDS[name].get("alias_of", name)
    parser = build_parser(real)
    try:
        a = (
            parser.parse_args(args[1:])
            if real == "api"
            else parser.parse_intermixed_args(args[1:])
        )
    except UsageError as e:
        e.command = e.command or real
        raise
    ctx = Ctx(
        json_out=flags["json"],
        refresh=flags["refresh"],
        long=flags["long"],
        token_file=flags["token_file"],
    )
    if real in USER_ONLY and ctx.client.kind() == "bot":
        raise SlackError(
            f"{real} needs a user token (xoxp-), but {ctx.client.token_source} "
            f"holds a bot token: {USER_ONLY[real]}"
        )
    try:
        COMMANDS[name]["fn"](ctx, a)
    except UsageError as e:
        e.command = e.command or real
        raise
    finally:
        ctx.close()
    return 0


def main():
    try:
        sys.stdout.reconfigure(errors="replace")
        sys.stderr.reconfigure(errors="replace")
    except AttributeError:
        pass
    try:
        code = run(sys.argv[1:])
        sys.stdout.flush()
        return code
    except UsageError as e:
        hint = f"slack help {e.command}" if e.command else "slack help"
        print(f"slack: usage error: {e} (see: {hint})", file=sys.stderr)
        return 2
    except SlackError as e:
        print(f"slack: error: {e}", file=sys.stderr)
        return 1
    except BrokenPipeError:
        with contextlib.suppress(OSError):
            sys.stdout = open(os.devnull, "w")  # noqa: SIM115
        return 0
    except KeyboardInterrupt:
        print("slack: interrupted", file=sys.stderr)
        return 130

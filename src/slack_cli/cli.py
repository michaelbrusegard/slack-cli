"""slack: a Slack Web API CLI for people and coding agents.

Standard library only. Auth is a Slack user (xoxp-) or bot
(xoxb-) token from --token-file, $SLACK_TOKEN, $SLACK_TOKEN_FILE, or the file
`slack login` writes. The token is never printed or logged.
"""

import argparse
import contextlib
import difflib
import os
import sys

from slack_cli.client import Client
from slack_cli.commands.api import cmd_api
from slack_cli.commands.canvas import cmd_canvas
from slack_cli.commands.directory import (
    cmd_channels,
    cmd_conversations,
    cmd_emoji,
    cmd_members,
    cmd_user,
    cmd_usergroups,
    cmd_users,
)
from slack_cli.commands.lists import cmd_list
from slack_cli.commands.read import (
    cmd_bookmarks,
    cmd_file,
    cmd_history,
    cmd_pins,
    cmd_reactions,
    cmd_thread,
    cmd_unreads,
)
from slack_cli.commands.search import cmd_search, cmd_search_files
from slack_cli.commands.setup import cmd_login, cmd_manifest, cmd_whoami
from slack_cli.commands.write import (
    cmd_create_channel,
    cmd_delete,
    cmd_edit,
    cmd_invite,
    cmd_open,
    cmd_permalink,
    cmd_react,
    cmd_schedule,
    cmd_scheduled,
    cmd_send,
    cmd_unschedule,
    cmd_upload,
)
from slack_cli.context import Ctx
from slack_cli.core import VERSION, SlackError, UsageError, out
from slack_cli.registry import COMMANDS, USER_ONLY, command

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
(user token); `slack whoami` shows which kind is in use. Never read the token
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


def add_dry(p):
    p.add_argument("--dry-run", action="store_true")


def add_send_opts(p):
    p.add_argument("dest", nargs="?")
    p.add_argument("text", nargs="*")
    p.add_argument("--file", "-f")
    p.add_argument("--thread", "-t")
    p.add_argument("--broadcast", action="store_true")
    p.add_argument("--allow-broadcast", action="store_true")
    p.add_argument("--no-unfurl", action="store_true")
    add_dry(p)


def build_parser(name):
    p = Parser(name)
    if name == "search":
        p.add_argument("query", nargs="+")
        p.add_argument("--count", "-n", type=int, default=20)
        p.add_argument("--cursor")
        p.add_argument("--page", type=int, default=1)
        p.add_argument("--sort", choices=["timestamp", "score"], default="timestamp")
        p.add_argument("--asc", action="store_true")
        p.add_argument("--public", action="store_true")
        p.add_argument("--context", action="store_true")
        p.add_argument("--keyword", action="store_true")
        p.add_argument("--legacy", action="store_true")
    elif name == "search-files":
        p.add_argument("query", nargs="+")
        p.add_argument("--count", "-n", type=int, default=20)
        p.add_argument("--page", type=int, default=1)
        p.add_argument("--sort", choices=["timestamp", "score"], default="timestamp")
        p.add_argument("--asc", action="store_true")
    elif name == "history":
        p.add_argument("channel")
        p.add_argument("--since")
        p.add_argument("--until")
        p.add_argument("--limit", "-n", type=int, default=50)
        p.add_argument("--all", action="store_true")
        p.add_argument("--cursor")
        p.add_argument("--replies", action="store_true")
    elif name == "thread":
        p.add_argument("ref", nargs="+")
        p.add_argument("--limit", "-n", type=int)
    elif name == "unreads":
        p.add_argument("--channel", "-c", action="append")
        p.add_argument("--types")
        p.add_argument("--limit", "-n", type=int, default=20)
        p.add_argument("--mark", action="store_true")
        add_dry(p)
    elif name == "users":
        p.add_argument("query", nargs="*")
        p.add_argument("--all", action="store_true")
        p.add_argument("--limit", "-n", type=int)
    elif name == "user":
        p.add_argument("user", nargs="+")
    elif name == "channels":
        p.add_argument("query", nargs="*")
        p.add_argument("--member", action="store_true")
        p.add_argument("--archived", action="store_true")
    elif name == "conversations":
        p.add_argument("--types")
        p.add_argument("--archived", action="store_true")
    elif name in ("members", "pins", "bookmarks"):
        p.add_argument("channel")
    elif name == "usergroups":
        p.add_argument("--all", action="store_true")
    elif name == "emoji":
        p.add_argument("query", nargs="?")
    elif name == "file":
        p.add_argument("ref")
        p.add_argument("outfile", nargs="?")
        p.add_argument("--out", "-o")
        p.add_argument("--info", action="store_true")
        p.add_argument("--save", action="store_true")
        p.add_argument("--html", action="store_true")
        p.add_argument("--ids", action="store_true")
    elif name == "canvas":
        p.add_argument("action", choices=["read", "sections", "create", "edit"])
        p.add_argument("canvas", nargs="?")
        p.add_argument("text", nargs="*")
        p.add_argument("--html", action="store_true")
        p.add_argument("--ids", action="store_true")
        p.add_argument("--type")
        p.add_argument("--contains")
        p.add_argument("--title")
        p.add_argument("--channel")
        p.add_argument("--file", "-f")
        p.add_argument(
            "--op",
            choices=[
                "insert_at_end",
                "insert_at_start",
                "insert_after",
                "insert_before",
                "replace",
                "delete",
                "rename",
            ],
            default="insert_at_end",
        )
        p.add_argument("--section")
        add_dry(p)
    elif name == "list":
        p.add_argument("action", choices=["read", "create", "add", "update"])
        p.add_argument("list", nargs="?")
        p.add_argument("--limit", "-n", type=int)
        p.add_argument("--archived", action="store_true")
        p.add_argument("--schema")
        p.add_argument("--todo", action="store_true")
        p.add_argument("--field", action="append")
        p.add_argument("--cells")
        p.add_argument("--row")
        p.add_argument("--parent")
        add_dry(p)
    elif name in ("send", "schedule"):
        add_send_opts(p)
        if name == "schedule":
            p.add_argument("--at", required=True)
    elif name == "scheduled":
        p.add_argument("channel", nargs="?")
    elif name == "unschedule":
        p.add_argument("channel")
        p.add_argument("id")
        add_dry(p)
    elif name == "edit":
        p.add_argument("ref", nargs="+")
        p.add_argument("--file", "-f")
        p.add_argument("--allow-broadcast", action="store_true")
        add_dry(p)
    elif name in ("delete", "permalink", "reactions"):
        p.add_argument("ref", nargs="+")
        if name == "delete":
            add_dry(p)
    elif name in ("react", "unreact"):
        p.add_argument("args", nargs="+")
        p.add_argument("--remove", action="store_true")
        add_dry(p)
    elif name == "create-channel":
        p.add_argument("name")
        p.add_argument("--private", action="store_true")
        add_dry(p)
    elif name == "open":
        p.add_argument("users", nargs="+")
        add_dry(p)
    elif name == "invite":
        p.add_argument("channel")
        p.add_argument("users", nargs="+")
        add_dry(p)
    elif name == "upload":
        p.add_argument("path")
        p.add_argument("--channel", "-c")
        p.add_argument("--thread", "-t")
        p.add_argument("--comment")
        p.add_argument("--comment-file")
        p.add_argument("--title")
        p.add_argument("--name")
        p.add_argument("--alt")
        p.add_argument("--allow-broadcast", action="store_true")
        add_dry(p)
    elif name == "manifest":
        p.add_argument("kind", choices=["user", "bot"])
    elif name == "api":
        p.add_argument("method")
        p.add_argument("params", nargs="*")
        p.add_argument("--json-body", action="store_true")
        add_dry(p)
    return p


command(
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
)(cmd_login)


command(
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
)(cmd_manifest)


command(
    "whoami",
    "show the authenticated user, team, and token scopes",
    """\
Usage: slack whoami

Calls auth.test. Shows whether the token is a user (xoxp-) or bot (xoxb-) token,
which file it came from, its scopes, and any scopes from the example manifest for
that kind of token that it lacks (those need an app reinstall).""",
)(cmd_whoami)


command(
    "search",
    "search messages (public, private, DMs; Slack search operators)",
    """\
Usage: slack search <query...> [--count N] [--cursor C] [--sort timestamp|score] [--asc]
                    [--public] [--context] [--keyword] [--legacy [--page N]]

Searches everything the user can see: public and private channels, DMs and group DMs.
Uses Slack's Real-time Search API (assistant.search.context). When the token lacks
the search:read.* scopes, it falls back to search.messages with a warning.
--sort score ranks by relevance, semantically on plans that support it (--keyword
turns that off); timestamp is keyword search, newest first.
--context also prints the messages around each hit. --public searches only public
channels. --legacy forces search.messages, whose --page paginates.
Operators: in:#channel  in:@user  from:@user  to:@user  before:YYYY-MM-DD  after:YYYY-MM-DD
           on:YYYY-MM-DD  during:month  has:link  has:pin  is:thread  "exact phrase"  -word
in:#name and from:@name are resolved fuzzily first (in:#deploy -> in:#team-deploys).
Defaults: --count 20 (max 100), newest first. Reply results show [in thread TS].

Examples:
  slack search 'in:#alerts after:2026-10-20 backup'
  slack search 'why did we switch databases' --sort score --context
  slack search 'from:@alice deploy' --count 50 --json""",
)(cmd_search)


command(
    "search-files",
    "search files, canvases, and lists by name/content",
    """\
Usage: slack search-files <query...> [--count N] [--page N] [--sort timestamp|score] [--asc]

Uses search.files. Filter by type with operators such as type:canvases, type:lists,
type:images, type:pdfs, type:snippets, plus in:#channel and from:@user.
Read a result with: slack file <ID>   (canvases: slack canvas read <ID>)""",
)(cmd_search_files)


command(
    "history",
    "read channel or DM history with reply counts",
    """\
Usage: slack history <conversation> [--since T] [--until T] [--limit N] [--all] [--cursor C] [--replies]

Oldest first. Default --limit 50 (the newest 50 in the window). --all paginates the
whole window. When more exists, the last line gives a --cursor for older messages.
--replies also fetches every thread in the window and prints replies indented (↳).
Threads show as [thread: N replies, last TIME]; open one with: slack thread <permalink>

Examples:
  slack history '#alerts' --since 1d
  slack history @alice --limit 20
  slack history C0123456789 --since 2026-10-01 --until 2026-10-08 --all --json""",
)(cmd_history)


command(
    "thread",
    "read a whole thread from a permalink (reply links included)",
    """\
Usage: slack thread <permalink> [--limit N]
       slack thread <conversation> <ts> [--limit N]

Always prints the whole thread, parent first. A reply permalink (?thread_ts=...)
or a reply ts opens its parent thread; "» " marks the message the link pointed at
(JSON: "linked": true). Full pagination unless --limit is given.""",
)(cmd_thread)


command(
    "unreads",
    "unread messages in your channels, DMs, and group DMs",
    """\
Usage: slack unreads [--channel C]... [--types public,private,dm,group] [--limit N] [--mark [--dry-run]]

Lists your conversations, reads last_read with conversations.info in parallel, then
fetches messages newer than last_read. Your own messages and join/leave notices are
skipped. --limit is per conversation (default 20) and keeps the OLDEST unread
messages; "N+" means more are unread (the last line says how to read the rest).
--mark marks each shown conversation read through the newest message shown
(conversations.mark), so unseen messages stay unread. --mark --dry-run shows
what it would mark.
Limit: unread thread replies (the Threads view) have no public API and are not shown.""",
)(cmd_unreads)


command(
    "users",
    "search or list users by name, handle, title, or email",
    """\
Usage: slack users [query...] [--all] [--limit N]

Case-insensitive fuzzy match over handle, display name, real name, email, and title.
Without a query, lists everyone (deactivated users only with --all). Slack Connect
users appear once they have been seen in a message or looked up by email/ID.""",
)(cmd_users)


command(
    "user",
    "show a user's profile (ID, mention, title, tz, status)",
    """\
Usage: slack user <@handle | name | email | U-ID>

Prints the mention syntax (<@U...>) to use in messages. Email needs users:read.email.""",
    aliases=("whois",),
)(cmd_user)


command(
    "channels",
    "find channels by name (fuzzy); all channels you can see",
    """\
Usage: slack channels [query...] [--member] [--archived]

Lists public and private channels (not DMs; see: slack conversations). Matches names,
previous names, topic, and purpose. Cached for 6h; --refresh refetches.""",
)(cmd_channels)


command(
    "conversations",
    "list your conversations, including DMs and group DMs",
    """\
Usage: slack conversations [--types public,private,dm,group] [--archived]

Uses users.conversations, so only conversations you are a member of.""",
)(cmd_conversations)


command(
    "members",
    "list a channel's members",
    """\
Usage: slack members <conversation>""",
)(cmd_members)


command(
    "usergroups",
    "list user groups (@team handles) and their members",
    """\
Usage: slack usergroups [--all]

Needs usergroups:read. Mention a group in a message with <!subteam^ID>.""",
)(cmd_usergroups)


command(
    "emoji",
    "list custom emoji",
    """\
Usage: slack emoji [substring]

Needs emoji:read.""",
)(cmd_emoji)


command(
    "file",
    "show or download a file; print text files directly",
    """\
Usage: slack file <F-ID | file permalink | url_private | message permalink> [outfile]
                  [--out PATH] [--info] [--save]

Runs files.info, then downloads url_private with the token.
- text-like files (text/*, JSON, code, snippets) print to stdout unless --out/--save
- other files save to --out, or to $TMPDIR/slack-cli-files/<ID>/<name>; the path is printed
- canvases print as text (same as: slack canvas read)
- --info prints metadata only
A message permalink picks that message's file (if it has several, they are listed).""",
)(cmd_file)


command(
    "canvas",
    "read, create, edit canvases; find section IDs",
    """\
Usage: slack canvas read <canvas-ID | permalink> [--ids] [--html]
       slack canvas sections <canvas> [--type h1,h2,any_header,...] [--contains TEXT]
       slack canvas create --title TITLE [MARKDOWN... | --file F | -] [--channel C] [--dry-run]
       slack canvas edit <canvas> [--op OP] [--section ID] [MARKDOWN... | --file F | -] [--dry-run]

read downloads the canvas and converts it to Markdown-ish text; --ids prefixes blocks
with their section ID ({temp:C:...}) where the canvas exposes one.
sections calls canvases.sections.lookup (default: all headers) and prints section IDs.
edit ops: insert_at_end (default), insert_at_start, insert_after/insert_before
(--section), replace (--section; without it the WHOLE canvas is replaced), delete
(--section), rename (text is the new title).
--channel on create adds the canvas as a channel tab.
Needs canvases:read / canvases:write.""",
)(cmd_canvas)


command(
    "list",
    "Slack Lists: read items, create a list, add or update items",
    """\
Usage: slack list read <list-ID | permalink> [--limit N] [--archived]
       slack list create <NAME> [--schema JSON|@file] [--todo] [--dry-run]
       slack list add <list> [--field COLUMN=VALUE]... [--cells JSON|@file] [--parent REC] [--dry-run]
       slack list update <list> --row REC [--field COLUMN=VALUE]... [--cells JSON|@file] [--dry-run]

COLUMN is the column name, key, or ID (see `list read` header). --field converts
values by column type: text, number, rating, select (option label or value;
comma-separated for multi), user (@names), channel, date (YYYY-MM-DD or 2d etc.),
checkbox (true/false), email, phone. For other types pass raw cells with --cells.
Needs lists:read / lists:write and a paid plan.

Note: `list create` takes the name as its argument:  slack list create 'Bug triage'""",
)(cmd_list)


command(
    "send",
    "send a message or thread reply",
    """\
Usage: slack send <conversation> <text... | - | --file F> [--thread TS|PERMALINK]
                  [--broadcast] [--allow-broadcast] [--no-unfurl] [--dry-run]
       slack send --thread <permalink> <text...>

- Text comes from the arguments (joined by spaces), '-' (stdin), or --file PATH / --file -.
  Prefer --file for multi-line text: no shell-quoting accidents.
- --thread takes a ts or any permalink; a reply permalink posts into its parent thread.
  With a permalink the destination can be omitted.
- --broadcast also posts the thread reply to the channel.
- @here/@channel/@everyone (<!here> etc.) are refused unless --allow-broadcast.
- --dry-run prints the destination, thread, resolved mentions, warnings, and the exact
  chat.postMessage payload, and sends nothing.
- Prints the permalink of the sent message.
Use Slack mrkdwn: *bold* _italic_ `code` > quote <url|label> <@U...> mentions.

Example:
  slack send --thread 'https://x.slack.com/archives/C1/p1700000000000100' --file /tmp/reply.txt --dry-run
""",
)(cmd_send)


command(
    "schedule",
    "schedule a message",
    """\
Usage: slack schedule <conversation> --at TIME <text... | - | --file F> [--thread TS|PERMALINK]
                      [--broadcast] [--allow-broadcast] [--dry-run]

TIME: +30m, +2h, 1d (from now), YYYY-MM-DDTHH:MM (local time), or epoch. Max 120 days.
Same safety checks as send. List with `slack scheduled`, delete with `slack unschedule`.""",
)(cmd_schedule)


command(
    "scheduled",
    "list scheduled messages",
    """\
Usage: slack scheduled [conversation]""",
)(cmd_scheduled)


command(
    "unschedule",
    "delete a scheduled message",
    """\
Usage: slack unschedule <conversation> <scheduled-message-ID> [--dry-run]""",
)(cmd_unschedule)


command(
    "edit",
    "edit one of your own messages",
    """\
Usage: slack edit <permalink | conversation ts> <new text... | - | --file F> [--dry-run]

Refuses messages that are not yours. --dry-run shows the old and new text.""",
)(cmd_edit)


command(
    "delete",
    "delete one of your own messages",
    """\
Usage: slack delete <permalink | conversation ts> [--dry-run]

Refuses messages that are not yours. Deletion cannot be undone.""",
)(cmd_delete)


command(
    "permalink",
    "get the permalink for a message",
    """\
Usage: slack permalink <conversation> <ts>""",
)(cmd_permalink)


command(
    "react",
    "add (or --remove) an emoji reaction",
    """\
Usage: slack react <permalink | conversation ts> <emoji-name> [--remove] [--dry-run]

The emoji name may include colons.""",
)(cmd_react)


command(
    "unreact",
    "remove your emoji reaction",
    """\
Usage: slack unreact <permalink | conversation ts> <emoji-name> [--dry-run]""",
)(lambda ctx, a: cmd_react(ctx, a, remove=True))


command(
    "reactions",
    "show who reacted to a message",
    """\
Usage: slack reactions <permalink | conversation ts>

Needs reactions:read.""",
)(cmd_reactions)


command(
    "pins",
    "list pinned items in a conversation",
    """\
Usage: slack pins <conversation>

Needs pins:read.""",
)(cmd_pins)


command(
    "bookmarks",
    "list a channel's bookmarks",
    """\
Usage: slack bookmarks <conversation>

Needs bookmarks:read.""",
)(cmd_bookmarks)


command(
    "create-channel",
    "create a channel",
    """\
Usage: slack create-channel <name> [--private] [--dry-run]""",
)(cmd_create_channel)


command(
    "open",
    "open (or find) a DM or group DM",
    """\
Usage: slack open <@user> [@user ...] [--dry-run]

Prints the conversation ID. One user opens a DM; 2-8 users a group DM.""",
    aliases=("dm",),
)(cmd_open)


command(
    "invite",
    "invite users to a channel",
    """\
Usage: slack invite <conversation> <@user> [@user ...] [--dry-run]""",
)(cmd_invite)


command(
    "upload",
    "upload a file, optionally to a channel or thread",
    """\
Usage: slack upload <path | -> [--channel C] [--thread TS|PERMALINK] [--comment TEXT | --comment-file F]
                    [--title T] [--name N] [--alt TEXT] [--dry-run]

Uses files.getUploadURLExternal -> upload -> files.completeUploadExternal.
Without --channel/--thread the file stays private to the token's owner. Needs files:write.""",
)(cmd_upload)


command(
    "api",
    "raw Web API call with JSON output (reads AND writes)",
    """\
Usage: slack api <method> [key=value ...] [key:=JSON ...] [--json-body] [--dry-run]

Calls any Web API method with the CLI's token and prints the JSON response; exits
non-zero when ok is false. key=@path reads the value from a file. key:=JSON sends
a JSON body (needed for nested arguments). This can write (chat.*, reactions.add,
conversations.mark, ...); --dry-run prints the request without sending it.

Examples:
  slack api conversations.info channel=C0123456789
  slack api conversations.replies channel=C0123456789 ts=1700000000.000100 limit=5""",
)(cmd_api)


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

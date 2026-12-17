import json
import sys
import time

from slack_cli.client import format_api_error
from slack_cli.core import SlackError, warn
from slack_cli.registry import command
from slack_cli.websocket import WebSocket


def listen_args(p):
    p.add_argument("--events", default="")


def connection_url(client):
    """A network failure raises ConnectionError, so the caller waits and tries
    again; an answer Slack refuses, such as a revoked token, ends the command."""
    try:
        r = client.call("apps.connections.open", allow_error=True)
    except SlackError as e:
        raise ConnectionError(str(e)) from None
    if not r.get("ok"):
        raise SlackError(format_api_error("apps.connections.open", r, client))
    return r["url"]


def forward(ws, wanted):
    """Acknowledge each envelope before anything else, since Socket Mode resends
    one not acknowledged within three seconds. Each line is Slack's whole event
    callback, so its event_id tells a resent event from a new one. Returns when
    Slack asks for a new connection or closes this one, and whether anything
    arrived first, since a connection closed at once is a failure to wait out."""
    arrived = False
    while (text := ws.receive()) is not None:
        arrived = True
        envelope = json.loads(text)
        if envelope.get("envelope_id"):
            ws.send_text(json.dumps({"envelope_id": envelope["envelope_id"]}))
        if envelope.get("type") == "disconnect":
            return arrived
        if envelope.get("type") == "events_api":
            callback = envelope.get("payload") or {}
            if not wanted or (callback.get("event") or {}).get("type") in wanted:
                sys.stdout.write(json.dumps(callback, ensure_ascii=False) + "\n")
                sys.stdout.flush()
    return arrived


@command(
    "listen",
    "print events as they happen, one JSON line each (app-level token)",
    """\
Usage: slack listen [--events TYPE,...] --token-file APP_TOKEN_FILE

Connects through Socket Mode and prints each event the app is subscribed to as one
line of JSON, as it happens, until stopped: Slack's event callback, with the event
under .event and an event_id that stays the same when Slack sends an event again.
--events keeps only those types, such as reaction_added or app_mention. The app's
manifest decides which events arrive; `slack manifest bot` subscribes to mentions,
messages and reactions.

Socket Mode takes the app's app-level token (xapp-), not its bot or user token. Make
one under Basic Information -> App-Level Tokens with the connections:write scope, and
pass it with --token-file or $SLACK_TOKEN_FILE. The CLI connects again whenever Slack
closes the connection, which Slack does every few hours, and waits and tries again
when the network is down; only a token Slack refuses ends it.

Example:
  slack listen --events reaction_added --token-file ~/.config/slack-cli/app-token |
    while read -r event; do printf '%s\\n' "$event" | jq -r .event.reaction; done""",
    args=listen_args,
)
def cmd_listen(ctx, a):
    kind = ctx.client.kind()
    if kind != "app":
        raise SlackError(
            f"listen needs an app-level token (xapp-), but {ctx.client.token_source} "
            f"holds a {kind} token; pass the app-level token with --token-file"
        )
    wanted = {name.strip() for name in a.events.split(",") if name.strip()}
    failures = 0
    while True:
        try:
            ws = WebSocket.connect(connection_url(ctx.client))
            try:
                arrived = forward(ws, wanted)
            finally:
                ws.close()
            if not arrived:
                raise ConnectionError("Slack closed the connection at once")
            failures = 0
        except (OSError, ValueError) as e:
            failures += 1
            wait = min(2**failures, 60)
            warn(f"lost the Socket Mode connection ({e}); connecting again in {wait}s")
            time.sleep(wait)

import os
import re

from slack_cli.client import format_api_error
from slack_cli.context import parse_json_arg
from slack_cli.core import READ_METHOD_RE, SlackError, UsageError, emit_json
from slack_cli.registry import add_dry, command


def parse_kv(pairs):
    params = {}
    json_body = False
    for p in pairs:
        m = re.match(r"^([\w.\-\[\]]+)(:=|=)(.*)$", p, re.DOTALL)
        if not m:
            raise UsageError(f"expected key=value or key:=json, got {p!r}", "api")
        key, op, val = m.groups()
        if val.startswith("@") and len(val) > 1 and os.path.exists(val[1:]):
            with open(val[1:], encoding="utf-8") as f:
                val = f.read()
        if op == ":=":
            params[key] = parse_json_arg(val, key)
            json_body = True
        else:
            params[key] = val
    return params, json_body


def api_args(p):
    p.add_argument("method")
    p.add_argument("params", nargs="*")
    p.add_argument("--json-body", action="store_true")
    add_dry(p)


@command(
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
    args=api_args,
)
def cmd_api(ctx, a):
    params, json_body = parse_kv(a.params)
    json_body = json_body or a.json_body
    write = not READ_METHOD_RE.search(a.method)
    if a.dry_run:
        report = {
            "dry_run": True,
            "method": a.method,
            "write": write,
            "content_type": "json" if json_body else "form",
            "payload": params,
        }
        return emit_json(report)
    r = ctx.client.call(a.method, params, json_body=json_body, allow_error=True)
    emit_json(r)
    if not r.get("ok"):
        raise SlackError(format_api_error(a.method, r, ctx.client))

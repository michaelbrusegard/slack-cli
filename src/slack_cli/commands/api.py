import os
import re

from slack_cli.client import format_api_error
from slack_cli.context import parse_json_arg
from slack_cli.core import READ_METHOD_RE, SlackError, UsageError, emit_json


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

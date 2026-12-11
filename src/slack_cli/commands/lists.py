import datetime as dt
import json
import re

from slack_cli.context import (
    file_id_from,
    iso,
    norm,
    parse_json_arg,
    parse_time,
    write_call,
)
from slack_cli.core import SlackError, UsageError, emit_json, out
from slack_cli.registry import add_dry, command
from slack_cli.render import Renderer


def list_schema(ctx, list_id):
    r = ctx.client.call(
        "slackLists.items.list", {"list_id": list_id, "limit": 1, "include_list": True}
    )
    lst = r.get("list") or {}
    meta = lst.get("list_metadata") or lst.get("metadata") or {}
    return lst, meta.get("schema") or lst.get("schema") or []


def list_cell_text(ctx, field, col):
    if field.get("text"):
        return field["text"]
    choices = {
        c.get("value"): c.get("label")
        for c in ((col or {}).get("options") or {}).get("choices") or []
    }
    for key in (
        "select",
        "user",
        "channel",
        "date",
        "number",
        "email",
        "phone",
        "rating",
        "timestamp",
        "link",
        "attachment",
        "message",
    ):
        vals = field.get(key)
        if vals is None:
            continue
        if not isinstance(vals, list):
            vals = [vals]
        if key == "select":
            return ", ".join(choices.get(v, v) for v in vals)
        if key == "user":
            return ", ".join("@" + ctx.user_name(v) for v in vals)
        if key == "channel":
            return ", ".join(ctx.conv_label(v) for v in vals)
        if key == "timestamp":
            return ", ".join(iso(v) for v in vals)
        return ", ".join(
            json.dumps(v) if isinstance(v, (dict, list)) else str(v) for v in vals
        )
    if "checkbox" in field:
        return "[x]" if field["checkbox"] else "[ ]"
    if field.get("rich_text"):
        return Renderer(ctx).blocks(field["rich_text"]).replace("\n", " ⏎ ")
    v = field.get("value")
    return "" if v is None else str(v)


def list_fields(ctx, list_id, specs, schema):
    """Convert COL=VALUE specs into typed Lists cell objects."""
    cols = {}
    for c in schema:
        for k in (c.get("id"), c.get("key"), norm(c.get("name") or "")):
            if k:
                cols[k] = c
    cells = []
    for spec in specs:
        name, sep, value = spec.partition("=")
        if not sep:
            raise UsageError(f"--field needs COLUMN=VALUE, got {spec!r}", "list")
        col = cols.get(name) or cols.get(norm(name))
        if not col:
            known = ", ".join(c.get("name") or c.get("key") for c in schema)
            raise SlackError(
                f"unknown column {name!r} in list {list_id} (columns: {known})"
            )
        t = col.get("type")
        cell = {"column_id": col["id"]}
        items = [v.strip() for v in value.split(",") if v.strip()]
        if t == "text":
            cell["rich_text"] = [
                {
                    "type": "rich_text",
                    "elements": [
                        {
                            "type": "rich_text_section",
                            "elements": [{"type": "text", "text": value}],
                        }
                    ],
                }
            ]
        elif t in ("number", "rating"):
            try:
                cell[t] = [float(value) if "." in value else int(value)]
            except ValueError:
                raise UsageError(f"{name}: {value!r} is not a number", "list") from None
        elif t == "select":
            choices = (col.get("options") or {}).get("choices") or []
            ids = []
            for v in items:
                hit = next(
                    (
                        c["value"]
                        for c in choices
                        if norm(c.get("value")) == norm(v)
                        or norm(c.get("label")) == norm(v)
                    ),
                    None,
                )
                if not hit:
                    opts = ", ".join(c.get("label") or c.get("value") for c in choices)
                    raise SlackError(f"{name}: no option {v!r} (options: {opts})")
                ids.append(hit)
            cell["select"] = ids
        elif t == "user":
            cell["user"] = [ctx.resolve_user(v) for v in items]
        elif t == "channel":
            cell["channel"] = [ctx.resolve_conv(v) for v in items]
        elif t == "date":
            cell["date"] = [
                dt.datetime.fromtimestamp(parse_time(v), dt.UTC)
                .astimezone()
                .strftime("%Y-%m-%d")
                if not re.match(r"^\d{4}-\d{2}-\d{2}$", v)
                else v
                for v in items
            ]
        elif t == "checkbox":
            cell["checkbox"] = value.strip().lower() in (
                "1",
                "true",
                "yes",
                "y",
                "x",
                "done",
                "on",
            )
        elif t in ("email", "phone"):
            cell[t] = items
        else:
            raise SlackError(
                f"{name}: column type {t!r} is not supported by --field; use --cells JSON"
            )
        cells.append(cell)
    return cells


def list_args(p):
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


@command(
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
    args=list_args,
)
def cmd_list(ctx, a):
    if a.action == "read":
        lid = file_id_from(a.list)
        params = {"list_id": lid, "include_list": True, "archived": a.archived or None}
        items = []
        lst = {}
        while True:
            params["limit"] = 100
            r = ctx.client.call("slackLists.items.list", params)
            lst = lst or r.get("list") or {}
            items.extend(r.get("items") or [])
            cur = (r.get("response_metadata") or {}).get("next_cursor")
            if not cur or (a.limit and len(items) >= a.limit):
                break
            params["cursor"] = cur
        if a.limit:
            items = items[: a.limit]
        meta = lst.get("list_metadata") or lst.get("metadata") or {}
        schema = meta.get("schema") or lst.get("schema") or []
        cols = {c.get("id"): c for c in schema}
        cols.update({c.get("key"): c for c in schema if c.get("key")})
        rows = []
        for it in items:
            cells = {}
            for fld in it.get("fields") or []:
                col = cols.get(fld.get("column_id")) or cols.get(fld.get("key"))
                cname = (
                    (col or {}).get("name") or fld.get("key") or fld.get("column_id")
                )
                cells[cname] = list_cell_text(ctx, fld, col)
            rows.append(
                {
                    "id": it.get("id"),
                    "parent": it.get("parent_record_id"),
                    "created": iso(it.get("date_created")),
                    "cells": cells,
                }
            )
        if ctx.json:
            return emit_json(
                {
                    "list_id": lid,
                    "title": lst.get("title") or lst.get("name"),
                    "columns": [
                        {
                            "id": c.get("id"),
                            "key": c.get("key"),
                            "name": c.get("name"),
                            "type": c.get("type"),
                        }
                        for c in schema
                    ],
                    "items": rows,
                }
            )
        out(
            f'== list {lid} "{lst.get("title") or lst.get("name") or ""}": {len(rows)} items =='
        )
        if schema:
            out(
                "columns: "
                + ", ".join(
                    f"{c.get('name')} [{c.get('type')}, {c.get('id')}]" for c in schema
                )
            )
        for row in rows:
            sub = f" (subtask of {row['parent']})" if row["parent"] else ""
            out(
                f"{row['id']}{sub}: "
                + " | ".join(f"{k}: {v}" for k, v in row["cells"].items() if v)
            )
        return None
    if not a.list:
        raise UsageError(
            f"list {a.action} needs a "
            + ("name" if a.action == "create" else "list ID"),
            "list",
        )
    if a.action == "create":
        params = {"name": a.list, "todo_mode": a.todo or None}
        if a.schema:
            params["schema"] = parse_json_arg(a.schema, "--schema")
        return write_call(
            ctx,
            a,
            "slackLists.create",
            params,
            json_body=True,
            describe=f"create list {a.list!r}",
            done=lambda r: f"created list {r.get('list_id')}",
        )
    if a.action in ("add", "update"):
        lid = file_id_from(a.list)
        if a.cells:
            cells = parse_json_arg(a.cells, "--cells")
        elif a.field:
            _, schema = list_schema(ctx, lid)
            cells = list_fields(ctx, lid, a.field, schema)
        else:
            cells = []
        if a.action == "add":
            params = {
                "list_id": lid,
                "initial_fields": cells or None,
                "parent_item_id": a.parent,
            }
            return write_call(
                ctx,
                a,
                "slackLists.items.create",
                params,
                json_body=True,
                describe=f"add item to list {lid}",
                done=lambda r: (
                    f"added item {(r.get('item') or {}).get('id')} to list {lid}"
                ),
            )
        if not a.row:
            raise UsageError("list update needs --row RECORD_ID", "list")
        if not cells:
            raise UsageError(
                "list update needs --field COL=VALUE or --cells JSON", "list"
            )
        for c in cells:
            c.setdefault("row_id", a.row)
        return write_call(
            ctx,
            a,
            "slackLists.items.update",
            {"list_id": lid, "cells": cells},
            json_body=True,
            describe=f"update row {a.row} in list {lid}",
            done=lambda r: f"updated row {a.row} in list {lid}",
        )
    raise UsageError(f"unknown list action {a.action}", "list")

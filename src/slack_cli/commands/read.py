import concurrent.futures
import os
import re
import sys
import tempfile
import time

from slack_cli.client import format_api_error
from slack_cli.commands.canvas import show_canvas
from slack_cli.context import (
    conv_summary,
    file_id_from,
    files_info,
    iso,
    message_ref,
    parse_time,
)
from slack_cli.core import (
    TEXT_FILETYPES,
    TEXT_MIME_RE,
    WORKERS,
    SlackError,
    UsageError,
    emit_json,
    out,
    warn,
)
from slack_cli.registry import add_dry, command
from slack_cli.render import Renderer


def fetch_history(
    ctx, cid, oldest=None, latest=None, limit=50, cursor=None, inclusive=False
):
    params = {"channel": cid, "oldest": oldest, "latest": latest}
    if inclusive:
        params["inclusive"] = True
    if cursor:
        params["cursor"] = cursor
    msgs = []
    next_cursor = None
    while True:
        want = 200 if limit is None else max(1, min(200, limit - len(msgs)))
        params["limit"] = want
        r = ctx.client.call("conversations.history", params)
        msgs.extend(r.get("messages") or [])
        next_cursor = (r.get("response_metadata") or {}).get("next_cursor") or None
        if not r.get("has_more") or not next_cursor:
            next_cursor = None
            break
        if limit is not None and len(msgs) >= limit:
            break
        params["cursor"] = next_cursor
    if limit is not None and len(msgs) > limit:
        msgs = msgs[:limit]
    return msgs, next_cursor


def fetch_replies(ctx, cid, ts, limit=None):
    msgs = list(
        ctx.client.paginate(
            "conversations.replies",
            {"channel": cid, "ts": ts},
            "messages",
            limit=limit,
            page_size=200,
        )
    )
    seen = set()
    uniq = []
    for m in msgs:
        if m.get("ts") not in seen:
            seen.add(m.get("ts"))
            uniq.append(m)
    return uniq


def latest_bound_keeping_newest_page():
    """Return a `latest` for history requests that only set `oldest`.

    With only `oldest`, Slack returns the oldest page of the window; pinning
    `latest` makes --limit keep the newest messages.
    """
    return f"{time.time() + 60:.6f}"


def history_args(p):
    p.add_argument("channel")
    p.add_argument("--since")
    p.add_argument("--until")
    p.add_argument("--limit", "-n", type=int, default=50)
    p.add_argument("--all", action="store_true")
    p.add_argument("--cursor")
    p.add_argument("--replies", action="store_true")


@command(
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
    args=history_args,
)
def cmd_history(ctx, a):
    cid = ctx.resolve_conv(a.channel)
    oldest = f"{parse_time(a.since):.6f}" if a.since else None
    latest = f"{parse_time(a.until):.6f}" if a.until else None
    if oldest and not latest:
        latest = latest_bound_keeping_newest_page()
    limit = None if a.all else a.limit
    msgs, cursor = fetch_history(ctx, cid, oldest, latest, limit, a.cursor)
    msgs.reverse()
    replies = {}
    if a.replies:
        parents = [m for m in msgs if m.get("reply_count")]
        with concurrent.futures.ThreadPoolExecutor(WORKERS) as ex:
            futs = {
                m["ts"]: ex.submit(fetch_replies, ctx, cid, m["ts"]) for m in parents
            }
            for ts, fut in futs.items():
                try:
                    replies[ts] = [r for r in fut.result() if r.get("ts") != ts]
                except SlackError as e:
                    warn(f"replies for {ts}: {e}")
    rend = Renderer(ctx)
    rend.prefetch(msgs + [r for rs in replies.values() for r in rs])
    rows = []
    for m in msgs:
        n = rend.message(m, cid)
        if m.get("ts") in replies:
            n["replies"] = [rend.message(r, cid) for r in replies[m["ts"]]]
        rows.append(n)
    label = ctx.conv_label(cid)
    if ctx.json:
        return emit_json(
            {
                "channel": cid,
                "channel_name": label,
                "messages": rows,
                "has_more": bool(cursor),
                "next_cursor": cursor,
            }
        )
    out(f"== {label} ({cid}): {len(rows)} messages ==")
    for n in rows:
        out(rend.line(n))
        for r in n.get("replies") or []:
            out(rend.line(r, indent="    ↳ "))
    if cursor:
        window = "".join(
            f" --{k} {v}" for k, v in (("since", a.since), ("until", a.until)) if v
        )
        out(
            f"-- more: older messages available; slack history {cid}{window} --cursor {cursor} (or --all) --"
        )


def thread_args(p):
    p.add_argument("ref", nargs="+")
    p.add_argument("--limit", "-n", type=int)


@command(
    "thread",
    "read a whole thread from a permalink (reply links included)",
    """\
Usage: slack thread <permalink> [--limit N]
       slack thread <conversation> <ts> [--limit N]

Always prints the whole thread, parent first. A reply permalink (?thread_ts=...)
or a reply ts opens its parent thread; "» " marks the message the link pointed at
(JSON: "linked": true). Full pagination unless --limit is given.""",
    args=thread_args,
)
def cmd_thread(ctx, a):
    cid, ts, thread_ts, rest = message_ref(ctx, a.ref, "thread")
    if rest:
        raise UsageError(f"unexpected arguments: {' '.join(rest)}")
    parent = thread_ts or ts
    msgs = fetch_replies(ctx, cid, parent, a.limit)
    if msgs and msgs[0].get("thread_ts") and msgs[0]["thread_ts"] != parent:
        parent = msgs[0]["thread_ts"]
        msgs = fetch_replies(ctx, cid, parent, a.limit)
    rend = Renderer(ctx)
    rend.prefetch(msgs)
    rows = [rend.message(m, cid, target_ts=ts) for m in msgs]
    label = ctx.conv_label(cid)
    parent_link = ctx.permalink(cid, parent)
    if ctx.json:
        return emit_json(
            {
                "channel": cid,
                "channel_name": label,
                "thread_ts": parent,
                "linked_ts": ts,
                "parent_permalink": parent_link,
                "messages": rows,
            }
        )
    replies = max(len(rows) - 1, 0)
    note = "" if ts == parent else f", » marks the linked reply {ts}"
    out(f"== thread in {label}: {replies} replies, parent <{parent_link}>{note} ==")
    for n in rows:
        out(rend.line(n, indent="" if n["ts"] == parent else "  "))
    if a.limit and len(rows) >= a.limit:
        out(
            f"-- output capped at {a.limit} messages; drop --limit for the whole thread --"
        )


def unreads_args(p):
    p.add_argument("--channel", "-c", action="append")
    p.add_argument("--types")
    p.add_argument("--limit", "-n", type=int, default=20)
    p.add_argument("--mark", action="store_true")
    add_dry(p)


@command(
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
    args=unreads_args,
)
def cmd_unreads(ctx, a):
    t0 = time.time()
    types = ctx.conv_types(a.types)
    if a.channel:
        wanted = [ctx.resolve_conv(c) for c in a.channel]
        convs = [{"id": c} for c in wanted]
    else:
        convs = list(
            ctx.client.paginate(
                "users.conversations",
                {"types": types, "exclude_archived": True},
                "channels",
                page_size=999,
            )
        )
    me = ctx.self_id()

    def check(c):
        cid = c["id"]
        if c.get("user") == "USLACKBOT":
            return None
        info = ctx.client.call("conversations.info", {"channel": cid}, allow_error=True)
        if not info.get("ok"):
            return {
                "id": cid,
                "error": format_api_error("conversations.info", info, ctx.client),
            }
        ch = info["channel"]
        last_read = str(ch.get("last_read") or "0")
        try:
            lr = float(last_read)
        except ValueError:
            lr = 0.0
        latest = (ch.get("latest") or {}).get("ts")
        if "unread_count_display" in ch and not ch.get("unread_count_display"):
            return None
        if latest and lr and float(latest) <= lr:
            return None
        params_oldest = last_read if lr > 0 else None
        try:
            msgs, more = fetch_history(ctx, cid, oldest=params_oldest, limit=a.limit)
        except SlackError as e:
            return {"id": cid, "error": str(e)}
        msgs = [
            m
            for m in msgs
            if m.get("user") != me
            and m.get("subtype") not in ("channel_join", "channel_leave")
        ]
        if not msgs:
            return None
        return {
            "id": cid,
            "info": conv_summary(ch),
            "last_read": last_read,
            "never_read": lr == 0,
            "messages": msgs,
            "truncated": bool(more),
            "unread_count": ch.get("unread_count_display"),
        }

    results = []
    errors = []
    with concurrent.futures.ThreadPoolExecutor(WORKERS) as ex:
        for res in ex.map(check, convs):
            if res is None:
                continue
            if "error" in res:
                errors.append(res)
            else:
                results.append(res)
    for res in results:
        with ctx._lock:
            ctx.convs()[res["id"]] = res["info"]
            ctx._convs_dirty = True
    results.sort(key=lambda r: -max(float(m["ts"]) for m in r["messages"]))
    rend = Renderer(ctx)
    rend.prefetch([m for r in results for m in r["messages"]])
    marked = []
    if a.mark:
        for r in results:
            newest = max(r["messages"], key=lambda m: float(m["ts"]))["ts"]
            if a.dry_run:
                marked.append({"channel": r["id"], "ts": newest, "dry_run": True})
                continue
            resp = ctx.client.call(
                "conversations.mark",
                {"channel": r["id"], "ts": newest},
                allow_error=True,
            )
            if resp.get("ok"):
                marked.append({"channel": r["id"], "ts": newest})
            else:
                errors.append(
                    {
                        "id": r["id"],
                        "error": format_api_error(
                            "conversations.mark", resp, ctx.client
                        ),
                    }
                )
    for e in errors:
        warn(f"{ctx.conv_label(e['id'])}: {e['error']}")
    if ctx.json:
        return emit_json(
            {
                "conversations": [
                    {
                        "id": r["id"],
                        "name": ctx.conv_label(r["id"]),
                        "last_read": r["last_read"],
                        "never_read": r["never_read"],
                        "truncated": r["truncated"],
                        "unread_count": r["unread_count"]
                        if r["unread_count"] is not None
                        else len(r["messages"]),
                        "messages": [
                            rend.message(m, r["id"]) for m in reversed(r["messages"])
                        ],
                    }
                    for r in results
                ],
                "marked": marked,
                "errors": errors,
                "checked": len(convs),
                "seconds": round(time.time() - t0, 2),
            }
        )
    if not results:
        out(
            f"No unread messages ({len(convs)} conversations checked in {time.time() - t0:.1f}s)."
        )
    for r in results:
        n = r["unread_count"] if r["unread_count"] is not None else len(r["messages"])
        more = "+" if r["truncated"] else ""
        note = ", never opened" if r["never_read"] else ""
        out(f"== {ctx.conv_label(r['id'])} ({r['id']}): {n}{more} unread{note} ==")
        for m in reversed(r["messages"]):
            out(rend.line(rend.message(m, r["id"])))
        if r["truncated"]:
            out(
                f"-- more unread: slack history {r['id']} --since {r['last_read']} --all --"
            )
    if results:
        out(
            f"-- {len(results)} conversations with unreads ({len(convs)} checked, "
            f"{time.time() - t0:.1f}s); thread-only replies are not included --"
        )
    for mk in marked:
        verb = "would mark" if mk.get("dry_run") else "marked"
        out(f"{verb} {ctx.conv_label(mk['channel'])} read through {mk['ts']}")
    if errors and not results and len(errors) == len(convs):
        raise SlackError("every conversation failed")


def pins_args(p):
    p.add_argument("channel")


@command(
    "pins",
    "list pinned items in a conversation",
    """\
Usage: slack pins <conversation>

Needs pins:read.""",
    args=pins_args,
)
def cmd_pins(ctx, a):
    cid = ctx.resolve_conv(a.channel)
    items = ctx.client.call("pins.list", {"channel": cid}).get("items") or []
    rend = Renderer(ctx)
    rend.prefetch([i.get("message") or {} for i in items])
    rows = []
    for i in items:
        if i.get("type") == "message" and i.get("message"):
            rows.append({"type": "message", "message": rend.message(i["message"], cid)})
        elif i.get("file"):
            rows.append({"type": "file", "file": Renderer.file_info(i["file"])})
        else:
            rows.append({"type": i.get("type")})
    if ctx.json:
        return emit_json({"channel": cid, "pins": rows})
    out(f"== {ctx.conv_label(cid)}: {len(rows)} pins ==")
    for r in rows:
        if r["type"] == "message":
            out(rend.line(r["message"]))
        elif r["type"] == "file":
            f = r["file"]
            out(f'[file {f["id"]} "{f["name"]}" {f["mimetype"]} {f["permalink"]}]')
        else:
            out(f"[{r['type']}]")


def bookmarks_args(p):
    p.add_argument("channel")


@command(
    "bookmarks",
    "list a channel's bookmarks",
    """\
Usage: slack bookmarks <conversation>

Needs bookmarks:read.""",
    args=bookmarks_args,
)
def cmd_bookmarks(ctx, a):
    cid = ctx.resolve_conv(a.channel)
    items = (
        ctx.client.call("bookmarks.list", {"channel_id": cid}).get("bookmarks") or []
    )
    if ctx.json:
        return emit_json({"channel": cid, "bookmarks": items})
    out(f"== {ctx.conv_label(cid)}: {len(items)} bookmarks ==")
    for b in items:
        emoji = f"{b['emoji']} " if b.get("emoji") else ""
        out(
            f"{b.get('id')}  {emoji}{b.get('title')}  {b.get('link') or ''}  ({b.get('type')})"
        )


def reactions_args(p):
    p.add_argument("ref", nargs="+")


@command(
    "reactions",
    "show who reacted to a message",
    """\
Usage: slack reactions <permalink | conversation ts>

Needs reactions:read.""",
    args=reactions_args,
)
def cmd_reactions(ctx, a):
    cid, ts, _thread, rest = message_ref(ctx, a.ref)
    if rest:
        raise UsageError(f"unexpected arguments: {' '.join(rest)}")
    r = ctx.client.call(
        "reactions.get", {"channel": cid, "timestamp": ts, "full": True}
    )
    msg = r.get("message") or {}
    reactions = msg.get("reactions") or []
    ctx.prefetch_users(u for x in reactions for u in x.get("users") or [])
    rows = [
        {
            "name": x.get("name"),
            "count": x.get("count"),
            "users": [
                {"id": u, "name": ctx.user_name(u)} for u in x.get("users") or []
            ],
        }
        for x in reactions
    ]
    if ctx.json:
        return emit_json(
            {
                "channel": cid,
                "ts": ts,
                "permalink": ctx.permalink(cid, ts),
                "reactions": rows,
            }
        )
    if not rows:
        out("no reactions")
    for x in rows:
        out(
            f":{x['name']}: x{x['count']}  "
            + ", ".join("@" + u["name"] for u in x["users"])
        )


def is_text_file(f):
    mime = (f.get("mimetype") or "").lower()
    ftype = (f.get("filetype") or "").lower()
    return (
        bool(TEXT_MIME_RE.match(mime))
        or ftype in TEXT_FILETYPES
        or f.get("mode") == "snippet"
    )


def safe_name(name):
    name = re.sub(r"[^\w.\-]+", "_", name or "file").strip("._") or "file"
    return name[:120]


def file_args(p):
    p.add_argument("ref")
    p.add_argument("outfile", nargs="?")
    p.add_argument("--out", "-o")
    p.add_argument("--info", action="store_true")
    p.add_argument("--save", action="store_true")
    p.add_argument("--html", action="store_true")
    p.add_argument("--ids", action="store_true")


@command(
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
    args=file_args,
)
def cmd_file(ctx, a):
    ref = a.ref
    out_path = a.out or a.outfile
    if "/archives/" in ref:
        cid, ts, thread, _ = message_ref(ctx, [ref])
        msgs = fetch_replies(ctx, cid, thread or ts)
        msg = next((m for m in msgs if m.get("ts") == ts), None)
        files = (msg or {}).get("files") or []
        if not files:
            raise SlackError("that message has no files")
        if len(files) > 1 and not a.info:
            rend = Renderer(ctx)
            for f in files:
                out(rend.file_line(f))
            raise SlackError("message has several files; pass one file ID")
        ref = files[0]["id"]
    fid = file_id_from(ref)
    f = files_info(ctx, fid)
    info = Renderer.file_info(f)
    info.update(
        user=f.get("user"), created=f.get("created"), time=iso(f.get("created"))
    )
    if a.info:
        if ctx.json:
            return emit_json(info)
        for k in (
            "id",
            "name",
            "title",
            "mimetype",
            "filetype",
            "size",
            "time",
            "url_private",
            "permalink",
        ):
            out(f"{k + ':':<12} {info[k]}")
        return None
    if info["is_canvas"]:
        return show_canvas(ctx, f, a, out_path)
    url = f.get("url_private_download") or f.get("url_private")
    if not url:
        raise SlackError(
            f"{fid} has no downloadable content (external or deleted file)"
        )
    ctype, body = ctx.client.download(url)
    if (
        "text/html" in ctype.lower()
        and "html" not in (info["mimetype"] + info["filetype"]).lower()
    ):
        raise SlackError(
            "Slack returned an HTML page instead of the file (no access, or a login page)"
        )
    if not out_path and is_text_file(f) and not a.save:
        text = body.decode("utf-8", "replace")
        if ctx.json:
            return emit_json({**info, "content": text})
        warn(f'{info["id"]} "{info["name"]}" {info["mimetype"]} {len(body)} bytes')
        sys.stdout.write(text if text.endswith("\n") else text + "\n")
        return None
    if not out_path:
        d = os.path.join(tempfile.gettempdir(), "slack-cli-files", fid)
        os.makedirs(d, exist_ok=True)
        out_path = os.path.join(d, safe_name(f.get("name") or fid))
    elif os.path.isdir(out_path):
        out_path = os.path.join(out_path, safe_name(f.get("name") or fid))
    with open(out_path, "wb") as fh:
        fh.write(body)
    if ctx.json:
        return emit_json({**info, "saved": out_path, "bytes": len(body)})
    out(f"saved {out_path} ({info['mimetype'] or info['filetype']}, {len(body)} bytes)")

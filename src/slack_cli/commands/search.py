import json
import re
import urllib.error
import urllib.parse
import urllib.request

from slack_cli.client import format_api_error
from slack_cli.context import iso
from slack_cli.core import SlackError, UsageError, emit_json, out, warn
from slack_cli.registry import command
from slack_cli.render import Renderer


def search_rewrite(ctx, query, ids=False):
    """Resolve in:#name, in:@user and from:@user operators to real names/IDs.

    Real-time Search only understands <#C…> and <@U…>, so ids=True always
    writes channel IDs instead of names.
    """

    def fix_in(m):
        ref = m.group(1)
        if ref.startswith("@"):
            try:
                return f"in:<@{ctx.resolve_user(ref)}>"
            except SlackError as e:
                warn(str(e))
                return m.group(0)
        try:
            cid = ctx.resolve_conv(ref)
        except SlackError as e:
            warn(str(e))
            return m.group(0)
        c = ctx.conv(cid)
        return f"in:#{c['name']}" if c and c["name"] and not ids else f"in:<#{cid}>"

    def fix_from(m):
        ref = m.group(1)
        try:
            return f"from:<@{ctx.resolve_user(ref)}>"
        except SlackError as e:
            warn(str(e))
            return m.group(0)

    query = re.sub(r"\bin:([#@]?[\w.\-]+)", fix_in, query)
    return re.sub(r"\bfrom:(@?[\w.\-]+(?:@[\w.\-]+)?)", fix_from, query)


RTS_FALLBACK_ERRORS = {
    "missing_scope",
    "not_allowed_token_type",
    "feature_not_enabled",
    "unknown_method",
}


def search_args(p):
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


@command(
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
    args=search_args,
)
def cmd_search(ctx, a):
    if not a.legacy and a.page == 1 and search_rts(ctx, a) is not None:
        return
    if a.cursor:
        raise UsageError(
            "--cursor needs Real-time Search; drop --legacy/--page", "search"
        )
    search_legacy(ctx, a)


def search_rts(ctx, a):
    """Search with assistant.search.context. Returns None to fall back to search.messages."""
    query = search_rewrite(ctx, " ".join(a.query), ids=True)
    channel_types = ["public_channel"]
    if not a.public:
        channel_types += ["private_channel", "mpim", "im"]
    params = {
        "query": query,
        "content_types": ["messages"],
        "channel_types": channel_types,
        "sort": a.sort,
        "sort_dir": "asc" if a.asc else "desc",
        "include_bots": True,
        "include_message_blocks": True,
        "include_context_messages": a.context,
        "disable_semantic_search": a.keyword or None,
        "cursor": a.cursor,
    }
    want = max(1, min(a.count, 100))
    hits = []
    cursor = None
    while len(hits) < want:
        params["limit"] = min(20, want - len(hits))
        r = ctx.client.call(
            "assistant.search.context", params, json_body=True, allow_error=True
        )
        if not r.get("ok"):
            err = r.get("error")
            if not hits and not a.cursor and err in RTS_FALLBACK_ERRORS:
                warn(f"Real-time Search unavailable ({err}); using search.messages")
                return None
            raise SlackError(
                format_api_error("assistant.search.context", r, ctx.client)
            )
        page = (r.get("results") or {}).get("messages") or []
        hits.extend(page)
        cursor = (r.get("response_metadata") or {}).get("next_cursor") or None
        if not cursor or not page:
            break
        params["cursor"] = cursor
    msgs = [rts_message(h) for h in hits]
    rend = Renderer(ctx)
    rend.prefetch(msgs)
    rows = []
    for h, m in zip(hits, msgs, strict=False):
        n = rend.message(m, h.get("channel_id"))
        thread = None
        if h.get("permalink"):
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(h["permalink"]).query)
            thread = (q.get("thread_ts") or [None])[0]
        n["thread_ts"] = thread
        n["is_reply"] = bool(thread and thread != n["ts"])
        n["channel_name"] = (
            ctx.conv_label(h["channel_id"]) if h.get("channel_id") else "?"
        )
        if a.context:
            around = h.get("context_messages") or {}
            n["context"] = {
                side: [
                    rend.message(rts_message(c), h.get("channel_id"))
                    for c in around.get(side) or []
                ]
                for side in ("before", "after")
            }
        rows.append(n)
    if ctx.json:
        emit_json(
            {
                "query": query,
                "backend": "assistant.search.context",
                "next_cursor": cursor,
                "matches": rows,
            }
        )
        return rows
    if query != " ".join(a.query):
        out(f"-- query: {query} --")
    out(f"-- {len(rows)} matches" + (" (public only)" if a.public else "") + " --")
    for n in rows:
        for c in (n.get("context") or {}).get("before") or []:
            out(rend.line(c, "    "))
        line = rend.line(n)
        head, sep, rest = line.partition("] ")
        out(f"{head}] {n['channel_name']} {rest}" if sep else line)
        for c in (n.get("context") or {}).get("after") or []:
            out(rend.line(c, "    "))
    if cursor:
        out(
            f"-- more: slack search {json.dumps(' '.join(a.query))} --cursor {cursor} --"
        )
    return rows


def rts_message(h):
    """Shape a Real-time Search hit like a conversations.history message."""
    m = {
        "ts": h.get("message_ts") or h.get("ts"),
        "user": h.get("author_user_id") or h.get("user_id"),
        "text": h.get("content") or h.get("text") or "",
        "blocks": h.get("blocks") or [],
        "permalink": h.get("permalink"),
    }
    if h.get("is_author_bot"):
        m["subtype"] = "bot_message"
        m["username"] = h.get("author_name")
    return m


def search_legacy(ctx, a):
    query = search_rewrite(ctx, " ".join(a.query))
    params = {
        "query": query,
        "count": min(a.count, 100),
        "page": a.page,
        "sort": a.sort,
        "sort_dir": "asc" if a.asc else "desc",
        "highlight": False,
    }
    r = ctx.client.call("search.messages", params)
    msgs = r.get("messages") or {}
    matches = msgs.get("matches") or []
    if a.public:
        matches = [
            m
            for m in matches
            if not any(
                (m.get("channel") or {}).get(k)
                for k in ("is_private", "is_im", "is_mpim", "is_group")
            )
        ]
    rend = Renderer(ctx)
    rend.prefetch(matches)
    rows = []
    for m in matches:
        chan = m.get("channel") or {}
        n = rend.message(m, chan.get("id"))
        thread = None
        if m.get("permalink"):
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(m["permalink"]).query)
            thread = (q.get("thread_ts") or [None])[0]
        n["thread_ts"] = thread or n.get("thread_ts")
        n["is_reply"] = bool(thread and thread != n["ts"])
        if chan.get("is_im"):
            n["channel_name"] = (
                "@" + ctx.user_name(chan.get("user")) if chan.get("user") else "dm"
            )
        elif chan.get("is_mpim"):
            n["channel_name"] = "group dm"
        else:
            n["channel_name"] = "#" + (chan.get("name") or chan.get("id") or "?")
        rows.append(n)
    paging = msgs.get("paging") or msgs.get("pagination") or {}
    total = msgs.get("total", 0)
    pages = paging.get("pages") or paging.get("page_count") or 1
    if ctx.json:
        return emit_json(
            {
                "query": query,
                "total": total,
                "page": a.page,
                "pages": pages,
                "matches": rows,
            }
        )
    if query != " ".join(a.query):
        out(f"-- query: {query} --")
    out(
        f"-- {total} total matches, page {a.page}/{pages}"
        + (" (public only)" if a.public else "")
        + " --"
    )
    for n in rows:
        line = rend.line(n)
        head, sep, rest = line.partition("] ")
        out(f"{head}] {n['channel_name']} {rest}" if sep else line)
    if a.page < pages:
        out(
            f"-- more: slack search {json.dumps(' '.join(a.query))} --legacy --page {a.page + 1} --"
        )


def search_files_args(p):
    p.add_argument("query", nargs="+")
    p.add_argument("--count", "-n", type=int, default=20)
    p.add_argument("--page", type=int, default=1)
    p.add_argument("--sort", choices=["timestamp", "score"], default="timestamp")
    p.add_argument("--asc", action="store_true")


@command(
    "search-files",
    "search files, canvases, and lists by name/content",
    """\
Usage: slack search-files <query...> [--count N] [--page N] [--sort timestamp|score] [--asc]

Uses search.files. Filter by type with operators such as type:canvases, type:lists,
type:images, type:pdfs, type:snippets, plus in:#channel and from:@user.
Read a result with: slack file <ID>   (canvases: slack canvas read <ID>)""",
    args=search_files_args,
)
def cmd_search_files(ctx, a):
    query = search_rewrite(ctx, " ".join(a.query))
    r = ctx.client.call(
        "search.files",
        {
            "query": query,
            "count": min(a.count, 100),
            "page": a.page,
            "sort": a.sort,
            "sort_dir": "asc" if a.asc else "desc",
            "highlight": False,
        },
    )
    files = r.get("files") or {}
    matches = files.get("matches") or []
    ctx.prefetch_users(f.get("user") for f in matches)
    rows = []
    for f in matches:
        i = Renderer.file_info(f)
        i.update(
            created=f.get("created"),
            time=iso(f.get("created")),
            user=f.get("user"),
            author=ctx.user_name(f.get("user")) if f.get("user") else "?",
        )
        rows.append(i)
    paging = files.get("paging") or {}
    pages = paging.get("pages") or 1
    if ctx.json:
        return emit_json(
            {
                "query": query,
                "total": files.get("total", 0),
                "page": a.page,
                "pages": pages,
                "files": rows,
            }
        )
    out(f"-- {files.get('total', 0)} files, page {a.page}/{pages} --")
    for i in rows:
        kind = (
            "canvas"
            if i["is_canvas"]
            else "list"
            if i["is_list"]
            else i["mimetype"] or i["filetype"]
        )
        out(
            f'[{i["time"]}] {i["id"]}  "{i["title"] or i["name"]}"  {kind}  by {i["author"]}  <{i["permalink"]}>'
        )

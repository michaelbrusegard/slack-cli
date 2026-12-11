import datetime as dt
import json
import os
import re
import sys
import time

from slack_cli.client import format_api_error
from slack_cli.context import (
    message_ref,
    norm,
    normalize_ts,
    parse_permalink,
    parse_time,
    read_text,
    write_call,
)
from slack_cli.core import (
    BROADCAST_RE,
    ID_CONV_RE,
    ID_USER_RE,
    SlackError,
    UsageError,
    emit_json,
    out,
    warn,
)
from slack_cli.registry import add_dry, add_send_opts, command
from slack_cli.render import Renderer


def text_checks(ctx, text, allow_broadcast):
    """Refuse broadcast mentions; return (mentions, warnings)."""
    m = BROADCAST_RE.search(text)
    if m and not allow_broadcast:
        raise SlackError(
            f"refusing to send a broadcast mention ({m.group(0)}); it notifies everyone. "
            "pass --allow-broadcast when that exact notification is intended"
        )
    mentions = []
    for uid in dict.fromkeys(re.findall(r"<@([UW][A-Z0-9]+)(?:\|[^>]*)?>", text)):
        u = ctx.user(uid)
        mentions.append(
            f"<@{uid}> = @{ctx.user_name(uid)}"
            + (f" ({u['real_name']})" if u and u.get("real_name") else "")
            if u
            else f"<@{uid}> = UNKNOWN USER"
        )
    mentions.extend(
        f"<#{cid}> = {ctx.conv_label(cid)}"
        for cid in dict.fromkeys(re.findall(r"<#([CG][A-Z0-9]+)(?:\|[^>]*)?>", text))
    )
    mentions.extend(
        f"<!subteam^{gid}> = @{ctx.group_handle(gid)} (notifies the whole group)"
        for gid in dict.fromkeys(
            re.findall(r"<!subteam\^([A-Z0-9]+)(?:\|[^>]*)?>", text)
        )
    )
    if m:
        mentions.append(f"{m.group(0)} = BROADCAST (allowed by --allow-broadcast)")
    warnings = []
    if "**" in text:
        warnings.append("'**' is not Slack bold; use *bold*")
    if re.search(r"^#{1,6} ", text, re.MULTILINE):
        warnings.append("Markdown headings do not render in Slack; use *bold* lines")
    if re.search(r"\[[^\]]+\]\(https?://[^)]+\)", text):
        warnings.append("Markdown links do not render; use <url|label>")
    names = {
        norm(u["name"]): uid
        for uid, u in ctx.users().items()
        if u and u.get("name") and not u.get("is_bot_id")
    }
    warnings.extend(
        f"plain @{word} does not notify; use <@{names[norm(word)]}>"
        for word in dict.fromkeys(re.findall(r"(?<![\w<`/])@([a-zA-Z][\w.\-]+)", text))
        if norm(word) in names and word.lower() not in ("here", "channel", "everyone")
    )
    return mentions, warnings


def resolve_thread(ctx, thread_arg, cid):
    """Return (channel, parent thread ts) for --thread TS|PERMALINK."""
    if not thread_arg:
        return cid, None
    if "/archives/" in thread_arg or "app.slack.com/client/" in thread_arg:
        tcid, ts, thread_ts = parse_permalink(thread_arg)
        if cid and cid != tcid and not ID_USER_RE.match(cid):
            raise SlackError(
                f"--thread permalink is in {tcid}, but the destination is {cid}"
            )
        cid = tcid
        parent = thread_ts or ts
    else:
        if not cid:
            raise UsageError(
                "--thread TS needs a destination channel (or pass a permalink)"
            )
        parent = normalize_ts(thread_arg)
    r = ctx.client.call(
        "conversations.replies",
        {"channel": cid, "ts": parent, "limit": 1},
        allow_error=True,
    )
    if not r.get("ok"):
        raise SlackError(
            format_api_error("conversations.replies", r, ctx.client)
            + f" (thread {parent})"
        )
    msgs = r.get("messages") or []
    if msgs and msgs[0].get("thread_ts") and msgs[0]["thread_ts"] != parent:
        parent = msgs[0]["thread_ts"]
    return cid, parent


def is_permalink(s):
    return bool(s) and ("/archives/" in s or "app.slack.com/client/" in s)


def split_dest(ctx, a):
    """With --thread PERMALINK the destination is optional, so argparse may have
    put the first word of the message into `dest`. Decide which it is."""
    if not (a.dest and is_permalink(a.thread)) or a.file or a.text == ["-"]:
        return
    d = a.dest
    explicit = (
        d.startswith(("#", "@", "<"))
        or ID_CONV_RE.match(d)
        or ID_USER_RE.match(d)
        or is_permalink(d)
    )
    if explicit:
        return
    tcid = parse_permalink(a.thread)[0]
    c = ctx.conv(tcid)
    if c and d in (c["name"], *c.get("previous_names", [])):
        return
    a.text = [d, *list(a.text)]
    a.dest = None


def message_plan(ctx, a, text, method_extra=None):
    """Resolve destination/thread and validate text for send/schedule."""
    dest = a.dest
    if is_permalink(dest) and not a.thread:
        raise UsageError(
            "the destination is a message permalink; to reply in its thread use "
            "--thread <permalink>, or give the channel to post top-level"
        )
    cid = ctx.resolve_conv(dest, for_write=True) if dest else None
    cid, parent = resolve_thread(ctx, a.thread, cid)
    if not cid:
        raise UsageError(
            "missing destination: give a channel/@user or --thread PERMALINK"
        )
    if a.broadcast and not parent:
        raise UsageError("--broadcast only applies to thread replies (--thread)")
    mentions, warnings = text_checks(ctx, text, a.allow_broadcast)
    params = {
        "channel": cid,
        "text": text,
        "thread_ts": parent,
        "reply_broadcast": True if a.broadcast else None,
    }
    if getattr(a, "no_unfurl", False):
        params["unfurl_links"] = False
        params["unfurl_media"] = False
    if method_extra:
        params.update(method_extra)
    label = (
        ctx.conv_label(cid)
        if not ID_USER_RE.match(cid)
        else f"DM with @{ctx.user_name(cid)} (opened on send)"
    )
    extra = {"destination": f"{label} ({cid})"}
    if parent:
        extra["thread"] = f"{parent} <{ctx.permalink(cid, parent)}>" + (
            " (reply also sent to channel)" if a.broadcast else ""
        )
    extra["mentions"] = mentions or "none"
    if warnings:
        extra["warnings"] = warnings
    for w in warnings:
        warn("warning: " + w)
    return cid, parent, params, extra


def print_text_block(text):
    out("--- message ---")
    out(text)
    out("--- end ---")


def send_args(p):
    add_send_opts(p)


@command(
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
    args=send_args,
)
def cmd_send(ctx, a):
    split_dest(ctx, a)
    text = read_text(a.text, a.file)
    cid, parent, params, extra = message_plan(ctx, a, text)
    if a.dry_run:
        write_call(
            ctx, a, "chat.postMessage", params, "send message", None, extra=extra
        )
        if not ctx.json:
            print_text_block(text)
        return None
    r = ctx.client.call("chat.postMessage", params)
    ch = r.get("channel") or cid
    link = ctx.permalink(ch, r.get("ts", ""), parent)
    if ctx.json:
        return emit_json(
            {
                "ok": True,
                "channel": ch,
                "ts": r.get("ts"),
                "thread_ts": parent,
                "permalink": link,
            }
        )
    out(f"sent <{link}>")


def schedule_args(p):
    add_send_opts(p)
    p.add_argument("--at", required=True)


@command(
    "schedule",
    "schedule a message",
    """\
Usage: slack schedule <conversation> --at TIME <text... | - | --file F> [--thread TS|PERMALINK]
                      [--broadcast] [--allow-broadcast] [--dry-run]

TIME: +30m, +2h, 1d (from now), YYYY-MM-DDTHH:MM (local time), or epoch. Max 120 days.
Same safety checks as send. List with `slack scheduled`, delete with `slack unschedule`.""",
    args=schedule_args,
)
def cmd_schedule(ctx, a):
    split_dest(ctx, a)
    text = read_text(a.text, a.file)
    post_at = int(parse_time(a.at, future=True))
    now = time.time()
    if post_at <= now + 10:
        raise UsageError(f"--at {a.at!r} is not in the future")
    if post_at > now + 120 * 86400:
        raise UsageError("Slack only schedules up to 120 days ahead")
    cid, _parent, params, extra = message_plan(ctx, a, text, {"post_at": post_at})
    if ID_USER_RE.match(cid):
        raise SlackError(
            "schedule needs an existing conversation; open the DM first with: slack open @user"
        )
    extra["post_at"] = (
        f"{post_at} ({dt.datetime.fromtimestamp(post_at, dt.UTC).astimezone().isoformat(timespec='minutes')})"
    )
    if a.dry_run:
        write_call(
            ctx,
            a,
            "chat.scheduleMessage",
            params,
            "schedule message",
            None,
            extra=extra,
        )
        if not ctx.json:
            print_text_block(text)
        return None
    r = ctx.client.call("chat.scheduleMessage", params)
    if ctx.json:
        return emit_json(r)
    out(
        f"scheduled {r.get('scheduled_message_id')} in {ctx.conv_label(cid)} for {extra['post_at']}"
    )


def scheduled_args(p):
    p.add_argument("channel", nargs="?")


@command(
    "scheduled",
    "list scheduled messages",
    """\
Usage: slack scheduled [conversation]""",
    args=scheduled_args,
)
def cmd_scheduled(ctx, a):
    params = {"channel": ctx.resolve_conv(a.channel) if a.channel else None}
    items = list(
        ctx.client.paginate(
            "chat.scheduledMessages.list", params, "scheduled_messages", page_size=100
        )
    )
    if ctx.json:
        return emit_json({"scheduled_messages": items})
    if not items:
        out("no scheduled messages")
    rend = Renderer(ctx)
    for s in items:
        when = (
            dt.datetime.fromtimestamp(s.get("post_at", 0), dt.UTC)
            .astimezone()
            .isoformat(timespec="minutes")
        )
        text = rend.mrkdwn(s.get("text") or "").replace("\n", " ⏎ ")
        out(
            f"{s.get('id')}  {ctx.conv_label(s.get('channel_id'))} ({s.get('channel_id')})  at {when}: {text}"
        )


def unschedule_args(p):
    p.add_argument("channel")
    p.add_argument("id")
    add_dry(p)


@command(
    "unschedule",
    "delete a scheduled message",
    """\
Usage: slack unschedule <conversation> <scheduled-message-ID> [--dry-run]""",
    args=unschedule_args,
)
def cmd_unschedule(ctx, a):
    cid = ctx.resolve_conv(a.channel)
    write_call(
        ctx,
        a,
        "chat.deleteScheduledMessage",
        {"channel": cid, "scheduled_message_id": a.id},
        describe=f"delete scheduled message {a.id} in {ctx.conv_label(cid)}",
        done=lambda r: f"deleted scheduled message {a.id}",
    )


def fetch_message(ctx, cid, ts):
    r = ctx.client.call(
        "conversations.replies",
        {"channel": cid, "ts": ts, "limit": 1},
        allow_error=True,
    )
    for m in (r.get("messages") or []) if r.get("ok") else []:
        if m.get("ts") == ts:
            return m
    r = ctx.client.call(
        "conversations.history",
        {"channel": cid, "latest": ts, "oldest": ts, "inclusive": True, "limit": 1},
    )
    for m in r.get("messages") or []:
        if m.get("ts") == ts:
            return m
    raise SlackError(f"no message {ts} in {cid}")


def own_message(ctx, cid, ts):
    m = fetch_message(ctx, cid, ts)
    bot_id = ctx.team().get("bot_id")
    if m.get("user") != ctx.self_id() and not (bot_id and m.get("bot_id") == bot_id):
        raise SlackError(
            f"message {ts} was posted by {Renderer(ctx).author(m)}, not you; refusing"
        )
    return m


def edit_args(p):
    p.add_argument("ref", nargs="+")
    p.add_argument("--file", "-f")
    p.add_argument("--allow-broadcast", action="store_true")
    add_dry(p)


@command(
    "edit",
    "edit one of your own messages",
    """\
Usage: slack edit <permalink | conversation ts> <new text... | - | --file F> [--dry-run]

Refuses messages that are not yours. --dry-run shows the old and new text.""",
    args=edit_args,
)
def cmd_edit(ctx, a):
    cid, ts, thread, rest = message_ref(ctx, a.ref)
    text = read_text(rest, a.file)
    old = own_message(ctx, cid, ts)
    mentions, warnings = text_checks(ctx, text, a.allow_broadcast)
    for w in warnings:
        warn("warning: " + w)
    extra = {
        "message": f"<{ctx.permalink(cid, ts, thread or old.get('thread_ts'))}>",
        "mentions": mentions or "none",
        "old_text": Renderer(ctx).mrkdwn(old.get("text") or ""),
    }
    r = write_call(
        ctx,
        a,
        "chat.update",
        {"channel": cid, "ts": ts, "text": text},
        describe="edit your message",
        extra=extra,
        done=lambda r: (
            f"edited <{ctx.permalink(cid, ts, thread or old.get('thread_ts'))}>"
        ),
    )
    if a.dry_run and not ctx.json:
        print_text_block(text)
    return r


def delete_args(p):
    p.add_argument("ref", nargs="+")
    add_dry(p)


@command(
    "delete",
    "delete one of your own messages",
    """\
Usage: slack delete <permalink | conversation ts> [--dry-run]

Refuses messages that are not yours. Deletion cannot be undone.""",
    args=delete_args,
)
def cmd_delete(ctx, a):
    cid, ts, thread, rest = message_ref(ctx, a.ref)
    if rest:
        raise UsageError(f"unexpected arguments: {' '.join(rest)}")
    old = own_message(ctx, cid, ts)
    extra = {
        "message": f"<{ctx.permalink(cid, ts, thread or old.get('thread_ts'))}>",
        "text": Renderer(ctx).mrkdwn(old.get("text") or ""),
    }
    write_call(
        ctx,
        a,
        "chat.delete",
        {"channel": cid, "ts": ts},
        describe="delete your message",
        extra=extra,
        done=lambda r: f"deleted message {ts} in {ctx.conv_label(cid)}",
    )


def permalink_args(p):
    p.add_argument("ref", nargs="+")


@command(
    "permalink",
    "get the permalink for a message",
    """\
Usage: slack permalink <conversation> <ts>""",
    args=permalink_args,
)
def cmd_permalink(ctx, a):
    cid, ts, _thread, rest = message_ref(ctx, a.ref)
    if rest:
        raise UsageError(f"unexpected arguments: {' '.join(rest)}")
    r = ctx.client.call("chat.getPermalink", {"channel": cid, "message_ts": ts})
    if ctx.json:
        return emit_json({"channel": cid, "ts": ts, "permalink": r.get("permalink")})
    out(r.get("permalink"))


def react_args(p):
    p.add_argument("args", nargs="+")
    p.add_argument("--remove", action="store_true")
    add_dry(p)


@command(
    "react",
    "add (or --remove) an emoji reaction",
    """\
Usage: slack react <permalink | conversation ts> <emoji-name> [--remove] [--dry-run]

The emoji name may include colons.""",
    args=react_args,
)
def cmd_react(ctx, a, remove=False):
    if len(a.args) < 2:
        raise UsageError(
            "expected: <permalink | channel ts> <emoji>",
            "unreact" if remove else "react",
        )
    emoji = a.args[-1].strip(":")
    cid, ts, _thread, rest = message_ref(ctx, a.args[:-1])
    if rest:
        raise UsageError(f"unexpected arguments: {' '.join(rest)}")
    remove = remove or a.remove
    method = "reactions.remove" if remove else "reactions.add"
    write_call(
        ctx,
        a,
        method,
        {"channel": cid, "timestamp": ts, "name": emoji},
        describe=f"{'remove' if remove else 'add'} :{emoji}: on {ctx.permalink(cid, ts)}",
        done=lambda r: (
            f"{'removed' if remove else 'reacted'} :{emoji}: <{ctx.permalink(cid, ts)}>"
        ),
    )


command(
    "unreact",
    "remove your emoji reaction",
    """\
Usage: slack unreact <permalink | conversation ts> <emoji-name> [--dry-run]""",
    args=react_args,
)(lambda ctx, a: cmd_react(ctx, a, remove=True))


def create_channel_args(p):
    p.add_argument("name")
    p.add_argument("--private", action="store_true")
    add_dry(p)


@command(
    "create-channel",
    "create a channel",
    """\
Usage: slack create-channel <name> [--private] [--dry-run]""",
    args=create_channel_args,
)
def cmd_create_channel(ctx, a):
    name = a.name.lstrip("#")
    if not re.match(r"^[a-z0-9][a-z0-9_\-]{0,79}$", name):
        raise UsageError(
            "channel names are lowercase letters, digits, - and _ (max 80)"
        )
    write_call(
        ctx,
        a,
        "conversations.create",
        {"name": name, "is_private": a.private},
        describe=f"create {'private' if a.private else 'public'} channel #{name}",
        done=lambda r: (
            f"created #{(r.get('channel') or {}).get('name')} ({(r.get('channel') or {}).get('id')})"
        ),
    )


def open_args(p):
    p.add_argument("users", nargs="+")
    add_dry(p)


@command(
    "open",
    "open (or find) a DM or group DM",
    """\
Usage: slack open <@user> [@user ...] [--dry-run]

Prints the conversation ID. One user opens a DM; 2-8 users a group DM.""",
    aliases=("dm",),
    args=open_args,
)
def cmd_open(ctx, a):
    uids = [ctx.resolve_user(u) for u in a.users]
    names = ", ".join("@" + ctx.user_name(u) for u in uids)
    write_call(
        ctx,
        a,
        "conversations.open",
        {"users": ",".join(uids)},
        describe=f"open {'DM' if len(uids) == 1 else 'group DM'} with {names}",
        done=lambda r: (
            f"{(r.get('channel') or {}).get('id')}  {'DM' if len(uids) == 1 else 'group DM'} with {names}"
        ),
    )


def invite_args(p):
    p.add_argument("channel")
    p.add_argument("users", nargs="+")
    add_dry(p)


@command(
    "invite",
    "invite users to a channel",
    """\
Usage: slack invite <conversation> <@user> [@user ...] [--dry-run]""",
    args=invite_args,
)
def cmd_invite(ctx, a):
    cid = ctx.resolve_conv(a.channel)
    uids = [ctx.resolve_user(u) for u in a.users]
    names = ", ".join("@" + ctx.user_name(u) for u in uids)
    write_call(
        ctx,
        a,
        "conversations.invite",
        {"channel": cid, "users": ",".join(uids)},
        describe=f"invite {names} to {ctx.conv_label(cid)}",
        done=lambda r: f"invited {names} to {ctx.conv_label(cid)}",
    )


def upload_args(p):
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


@command(
    "upload",
    "upload a file, optionally to a channel or thread",
    """\
Usage: slack upload <path | -> [--channel C] [--thread TS|PERMALINK] [--comment TEXT | --comment-file F]
                    [--title T] [--name N] [--alt TEXT] [--dry-run]

Uses files.getUploadURLExternal -> upload -> files.completeUploadExternal.
Without --channel/--thread the file stays private to the token's owner. Needs files:write.""",
    args=upload_args,
)
def cmd_upload(ctx, a):
    if a.path == "-":
        data = sys.stdin.buffer.read()
        name = a.name or "stdin.txt"
    else:
        try:
            with open(a.path, "rb") as f:
                data = f.read()
        except OSError as e:
            raise SlackError(f"cannot read {a.path}: {e.strerror}") from None
        name = a.name or os.path.basename(a.path)
    if not data:
        raise UsageError("refusing to upload an empty file")
    cid = ctx.resolve_conv(a.channel, for_write=True) if a.channel else None
    cid, parent = resolve_thread(ctx, a.thread, cid)
    if cid and ID_USER_RE.match(cid):
        raise SlackError(
            "upload needs an existing conversation; open the DM first with: slack open @user"
        )
    comment = None
    if a.comment or a.comment_file:
        comment = read_text([a.comment] if a.comment else [], a.comment_file, "comment")
    mentions, warnings = (
        text_checks(ctx, comment, a.allow_broadcast) if comment else ([], [])
    )
    for w in warnings:
        if not w.startswith("no provenance footer"):
            warn("warning: " + w)
    step1 = {
        k: v
        for k, v in {"filename": name, "length": len(data), "alt_txt": a.alt}.items()
        if v is not None
    }
    complete = {
        k: v
        for k, v in {
            "files": [{"id": "<file_id from step 1>", "title": a.title or name}],
            "channel_id": cid,
            "thread_ts": parent,
            "initial_comment": comment,
        }.items()
        if v is not None
    }
    if a.dry_run:
        report = {
            "dry_run": True,
            "action": "upload file",
            "file": {"path": a.path, "name": name, "bytes": len(data)},
            "destination": f"{ctx.conv_label(cid)} ({cid})"
            if cid
            else "none (private file, not shared)",
            "thread": f"{parent} <{ctx.permalink(cid, parent)}>" if parent else None,
            "mentions": mentions,
            "steps": [
                {"method": "files.getUploadURLExternal", "payload": step1},
                {"POST": "<upload_url>", "bytes": len(data)},
                {"method": "files.completeUploadExternal", "payload": complete},
            ],
        }
        if ctx.json:
            return emit_json(report)
        out("DRY RUN - nothing was uploaded")
        for k in ("destination", "thread"):
            if report[k]:
                out(f"{k + ':':<12} {report[k]}")
        out(f"{'file:':<12} {a.path} as {name!r} ({len(data)} bytes)")
        out("steps:")
        out(json.dumps(report["steps"], ensure_ascii=False, indent=2))
        return None
    r1 = ctx.client.call("files.getUploadURLExternal", step1)
    ctx.client.upload_bytes(r1["upload_url"], data)
    complete["files"][0]["id"] = r1["file_id"]
    r2 = ctx.client.call("files.completeUploadExternal", complete)
    f = (r2.get("files") or [{}])[0]
    if ctx.json:
        return emit_json(
            {
                "ok": True,
                "file": f.get("id"),
                "permalink": f.get("permalink"),
                "channel": cid,
                "thread_ts": parent,
            }
        )
    where = f" to {ctx.conv_label(cid)}" if cid else " (private, not shared)"
    out(f"uploaded {f.get('id')}{where} <{f.get('permalink')}>")

from slack_cli.context import conv_summary, fuzzy_rank, norm, user_summary
from slack_cli.core import SlackError, emit_json, out
from slack_cli.registry import command


def user_flags(u, team_id):
    flags = []
    if u.get("is_bot"):
        flags.append("bot")
    if u.get("deleted"):
        flags.append("deactivated")
    if u.get("team_id") and team_id and u["team_id"] != team_id:
        flags.append("external")
    if u.get("is_restricted"):
        flags.append("guest")
    return flags


def user_row(u, team_id):
    flags = user_flags(u, team_id)
    bits = [u["id"], "@" + (u["name"] or "?"), u["real_name"] or u["display_name"]]
    if u.get("display_name") and u["display_name"] != u["real_name"]:
        bits.append(f"display:{u['display_name']}")
    if u.get("title"):
        bits.append(u["title"])
    if u.get("email"):
        bits.append(u["email"])
    if flags:
        bits.append("(" + ", ".join(flags) + ")")
    return "  ".join(b for b in bits if b)


def users_args(p):
    p.add_argument("query", nargs="*")
    p.add_argument("--all", action="store_true")
    p.add_argument("--limit", "-n", type=int)


@command(
    "users",
    "search or list users by name, handle, title, or email",
    """\
Usage: slack users [query...] [--all] [--limit N]

Case-insensitive fuzzy match over handle, display name, real name, email, and title.
Without a query, lists everyone (deactivated users only with --all). Slack Connect
users appear once they have been seen in a message or looked up by email/ID.""",
    args=users_args,
)
def cmd_users(ctx, a):
    def people(force=False):
        found = [u for u in ctx.users(force).values() if u and not u.get("is_bot_id")]
        return found if a.all else [u for u in found if not u["deleted"]]

    def keys(u):
        return [u["name"], u["display_name"], u["real_name"], u["email"], u["title"]]

    users = people()
    if a.query:
        query = " ".join(a.query)
        ranked = fuzzy_rank(query, users, keys)
        if not ranked and not ctx._users_refreshed:
            ranked = fuzzy_rank(query, people(force=True), keys)
        users = [u for _, u in ranked]
    else:
        users.sort(key=lambda u: (u["is_bot"], norm(u["name"])))
    users = users[: a.limit] if a.limit else users
    if ctx.json:
        return emit_json({"users": users})
    team_id = ctx.team().get("team_id")
    for u in users:
        out(user_row(u, team_id))
    if not users:
        raise SlackError(
            "no matching users (Slack Connect users only appear after they are seen; try an email)"
        )


def user_args(p):
    p.add_argument("user", nargs="+")


@command(
    "user",
    "show a user's profile (ID, mention, title, tz, status)",
    """\
Usage: slack user <@handle | name | email | U-ID>

Prints the mention syntax (<@U...>) to use in messages. Email needs users:read.email.""",
    aliases=("whois",),
    args=user_args,
)
def cmd_user(ctx, a):
    uid = ctx.resolve_user(" ".join(a.user))
    u = ctx.client.call("users.info", {"user": uid})["user"]
    p = u.get("profile") or {}
    info = user_summary(u)
    info.update(
        {
            "status": " ".join(
                x for x in (p.get("status_emoji"), p.get("status_text")) if x
            ),
            "phone": p.get("phone") or "",
            "pronouns": p.get("pronouns") or "",
            "is_admin": bool(u.get("is_admin")),
            "is_owner": bool(u.get("is_owner")),
            "tz_label": u.get("tz_label") or "",
            "updated": u.get("updated"),
            "dm_mention": f"<@{uid}>",
        }
    )
    with ctx._lock:
        ctx.users()[uid] = user_summary(u)
        ctx._users_dirty = True
    if ctx.json:
        return emit_json(info)
    team_id = ctx.team().get("team_id")
    out(f"id:        {info['id']}   mention: <@{uid}>")
    out(f"handle:    @{info['name']}")
    out(
        f"name:      {info['real_name']}"
        + (f"  (display: {info['display_name']})" if info["display_name"] else "")
    )
    for key in ("title", "email", "phone", "pronouns", "status"):
        if info[key]:
            out(f"{key + ':':<10} {info[key]}")
    if info["tz"]:
        out(f"tz:        {info['tz']} ({info['tz_label']})")
    flags = user_flags(info, team_id) + [
        f for f in ("admin", "owner") if info["is_" + f]
    ]
    if flags:
        out(f"flags:     {', '.join(flags)}")
    if not info["email"]:
        out(
            "email:     (hidden; needs the users:read.email scope or the user hides it)"
        )


def conv_flags(c):
    flags = []
    if c["is_private"] and not c["is_mpim"]:
        flags.append("private")
    if c["is_member"]:
        flags.append("member")
    if c["is_ext_shared"]:
        flags.append("slack-connect")
    if c["is_archived"]:
        flags.append("archived")
    return flags


def channels_args(p):
    p.add_argument("query", nargs="*")
    p.add_argument("--member", action="store_true")
    p.add_argument("--archived", action="store_true")


@command(
    "channels",
    "find channels by name (fuzzy); all channels you can see",
    """\
Usage: slack channels [query...] [--member] [--archived]

Lists public and private channels (not DMs; see: slack conversations). Matches names,
previous names, topic, and purpose. Cached for 6h; --refresh refetches.""",
    args=channels_args,
)
def cmd_channels(ctx, a):
    convs = [
        c for c in ctx.convs().values() if c and not c["is_im"] and not c["is_mpim"]
    ]
    if not a.archived:
        convs = [c for c in convs if not c["is_archived"]]
    if a.member:
        convs = [c for c in convs if c["is_member"]]
    if a.query:
        ranked = fuzzy_rank(
            " ".join(a.query),
            convs,
            lambda c: [c["name"]] + c["previous_names"] + [c["topic"], c["purpose"]],
        )
        convs = [c for _, c in ranked]
    else:
        convs.sort(key=lambda c: c["name"])
    if ctx.json:
        return emit_json({"channels": convs})
    for c in convs:
        flags = conv_flags(c)
        members = (
            f"{c['num_members']} members" if c.get("num_members") is not None else ""
        )
        desc = (c["purpose"] or c["topic"]).replace("\n", " ")
        desc = desc[:80] + "…" if len(desc) > 80 else desc
        out(
            "  ".join(
                x
                for x in (
                    c["id"],
                    "#" + c["name"],
                    "(" + ", ".join(flags) + ")" if flags else "",
                    members,
                    desc,
                )
                if x
            )
        )
    if not convs:
        raise SlackError("no matching channels")


def conversations_args(p):
    p.add_argument("--types")
    p.add_argument("--archived", action="store_true")


@command(
    "conversations",
    "list your conversations, including DMs and group DMs",
    """\
Usage: slack conversations [--types public,private,dm,group] [--archived]

Uses users.conversations, so only conversations you are a member of.""",
    args=conversations_args,
)
def cmd_conversations(ctx, a):
    types = ctx.conv_types(a.types)
    items = list(
        ctx.client.paginate(
            "users.conversations",
            {"types": types, "exclude_archived": not a.archived},
            "channels",
            page_size=999,
        )
    )
    convs = ctx.convs()
    rows = []
    for c in items:
        s = conv_summary(c)
        s["is_member"] = True
        convs[s["id"]] = s
        rows.append(s)
    ctx._convs_dirty = True
    ctx.prefetch_users(c.get("user") for c in rows if c["is_im"])
    for r in rows:
        r["label"] = ctx.conv_label(r["id"])
    rows.sort(key=lambda r: (r["is_im"], r["is_mpim"], r["label"].lower()))
    if ctx.json:
        return emit_json({"conversations": rows})
    for r in rows:
        kind = (
            "dm"
            if r["is_im"]
            else "group-dm"
            if r["is_mpim"]
            else "private"
            if r["is_private"]
            else "public"
        )
        extra = ", slack-connect" if r["is_ext_shared"] else ""
        out(f"{r['id']}  {r['label']}  ({kind}{extra})")


def members_args(p):
    p.add_argument("channel")


@command(
    "members",
    "list a channel's members",
    """\
Usage: slack members <conversation>""",
    args=members_args,
)
def cmd_members(ctx, a):
    cid = ctx.resolve_conv(a.channel)
    ids = list(
        ctx.client.paginate(
            "conversations.members", {"channel": cid}, "members", page_size=500
        )
    )
    ctx.prefetch_users(ids)
    team_id = ctx.team().get("team_id")
    rows = [
        ctx.user(u) or {"id": u, "name": u, "real_name": "", "display_name": ""}
        for u in ids
    ]
    if ctx.json:
        return emit_json({"channel": cid, "members": rows})
    out(f"== {ctx.conv_label(cid)}: {len(rows)} members ==")
    for u in rows:
        out(
            user_row(
                {"title": "", "email": "", "is_bot": False, "deleted": False, **u},
                team_id,
            )
        )


def usergroups_args(p):
    p.add_argument("--all", action="store_true")


@command(
    "usergroups",
    "list user groups (@team handles) and their members",
    """\
Usage: slack usergroups [--all]

Needs usergroups:read. Mention a group in a message with <!subteam^ID>.""",
    args=usergroups_args,
)
def cmd_usergroups(ctx, a):
    r = ctx.client.call(
        "usergroups.list", {"include_users": True, "include_disabled": a.all}
    )
    groups = r.get("usergroups") or []
    if ctx.json:
        return emit_json({"usergroups": groups})
    for g in groups:
        users = ", ".join("@" + ctx.user_name(u) for u in g.get("users") or [])
        out(
            f"{g['id']}  @{g.get('handle')}  {g.get('name')}  <!subteam^{g['id']}>  [{users}]"
        )


def emoji_args(p):
    p.add_argument("query", nargs="?")


@command(
    "emoji",
    "list custom emoji",
    """\
Usage: slack emoji [substring]

Needs emoji:read.""",
    args=emoji_args,
)
def cmd_emoji(ctx, a):
    emoji = ctx.client.call("emoji.list").get("emoji") or {}
    names = sorted(emoji)
    if a.query:
        q = norm(a.query)
        names = [n for n in names if q in n.lower()]
    if ctx.json:
        return emit_json({"emoji": {n: emoji[n] for n in names}})
    for n in names:
        v = emoji[n]
        out(f":{n}:  " + (f"alias of :{v[6:]}:" if v.startswith("alias:") else v))

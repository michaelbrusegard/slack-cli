import concurrent.futures
import datetime as dt
import difflib
import hashlib
import json
import os
import re
import sys
import tempfile
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request

from slack_cli.client import Client, format_api_error, header_scopes
from slack_cli.core import (
    CACHE_DIR,
    ID_CONV_RE,
    ID_FILE_RE,
    ID_USER_RE,
    PTS_RE,
    TS_RE,
    TTL,
    WORKERS,
    SlackError,
    UsageError,
    emit_json,
    out,
    warn,
)


class Cache:
    def __init__(self, client, refresh=False):
        self.client = client
        self.refresh = refresh

    def dir(self):
        key = hashlib.sha256(self.client.token().encode()).hexdigest()[:16]
        return os.path.join(CACHE_DIR, key)

    def path(self, name):
        return os.path.join(self.dir(), f"{name}.v2.json")

    def load(self, name):
        if self.refresh:
            return None
        path = self.path(name)
        try:
            if time.time() - os.path.getmtime(path) > TTL[name]:
                return None
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return None

    def save(self, name, data):
        try:
            directory = self.dir()
            os.makedirs(directory, mode=0o700, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=directory, prefix=f".{name}.")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
            os.replace(tmp, self.path(name))
        except OSError as e:
            warn(f"could not write cache {name}: {e}")


def norm(s):
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode()
    return re.sub(r"\s+", " ", s.strip().lower().lstrip("@#"))


def fuzzy_rank(query, items, keys):
    """Rank items by how well any of keys(item) matches query. Higher is better."""
    q = norm(query)
    if not q:
        return [(1, it) for it in items]
    qtok = q.split()
    ranked = []
    for it in items:
        best = 0.0
        for key in keys(it):
            k = norm(key)
            if not k:
                continue
            ktok = re.split(r"[\s._\-@]+", k)
            if k == q:
                score = 100
            elif k.startswith(q):
                score = 80
            elif all(any(t.startswith(qt) for t in ktok) for qt in qtok):
                score = 70
            elif q in k:
                score = 60
            else:
                ratio = difflib.SequenceMatcher(None, q, k).ratio()
                score = ratio * 50 if ratio >= 0.75 else 0
            best = max(best, score)
        if best:
            ranked.append((best, it))
    ranked.sort(key=lambda x: -x[0])
    return ranked


def pick_unique(query, ranked, kind, label):
    if not ranked:
        raise SlackError(
            f"unknown {kind}: {query} (try: slack {kind}s {query!r} --refresh)"
        )
    top = ranked[0][0]
    best = [it for s, it in ranked if s == top]
    if len(best) == 1:
        return best[0]
    names = ", ".join(label(it) for it in best[:8])
    raise SlackError(f"ambiguous {kind} {query!r}: {names}")


def user_summary(u):
    p = u.get("profile") or {}
    return {
        "id": u.get("id"),
        "name": u.get("name") or "",
        "display_name": p.get("display_name") or "",
        "real_name": u.get("real_name") or p.get("real_name") or "",
        "email": p.get("email") or "",
        "title": p.get("title") or "",
        "tz": u.get("tz") or "",
        "team_id": u.get("team_id") or p.get("team") or "",
        "is_bot": bool(u.get("is_bot")),
        "deleted": bool(u.get("deleted")),
        "is_restricted": bool(u.get("is_restricted")),
    }


def conv_summary(c):
    return {
        "id": c.get("id"),
        "name": c.get("name") or "",
        "is_im": bool(c.get("is_im")),
        "is_mpim": bool(c.get("is_mpim")),
        "is_private": bool(c.get("is_private")),
        "is_member": bool(c.get("is_member")) or bool(c.get("is_im")),
        "is_archived": bool(c.get("is_archived")),
        "is_ext_shared": bool(c.get("is_ext_shared")),
        "user": c.get("user"),
        "num_members": c.get("num_members"),
        "previous_names": c.get("previous_names") or [],
        "topic": ((c.get("topic") or {}).get("value") or ""),
        "purpose": ((c.get("purpose") or {}).get("value") or ""),
    }


CONV_TYPE_SCOPES = {
    "public_channel": "channels:read",
    "private_channel": "groups:read",
    "mpim": "mpim:read",
    "im": "im:read",
}


CONV_TYPE_ALIASES = {
    "public": "public_channel",
    "private": "private_channel",
    "dm": "im",
    "group": "mpim",
}


class Ctx:
    def __init__(self, json_out=False, refresh=False, long=False, token_file=None):
        self.token_file = token_file
        self.client = Client(token_file)
        self.cache = Cache(self.client, refresh)
        self.json = json_out
        self.long = long
        self.refresh = refresh
        self._lock = threading.RLock()
        self._team = None
        self._users = None
        self._users_dirty = False
        self._users_refreshed = False
        self._convs = None
        self._convs_dirty = False
        self._convs_refreshed = False
        self._groups = None

    def team(self):
        if self._team is None:
            data = self.cache.load("team")
            if not data:
                r = self.client.call("auth.test")
                data = {
                    k: r.get(k)
                    for k in (
                        "url",
                        "team",
                        "team_id",
                        "user",
                        "user_id",
                        "bot_id",
                        "enterprise_id",
                    )
                }
                data["scopes"] = header_scopes(self.client.last_headers)
                self.cache.save("team", data)
            self._team = data
        return self._team

    def base_url(self):
        return (self.team().get("url") or "https://slack.com/").rstrip("/")

    def self_id(self):
        return self.team().get("user_id")

    def conv_types(self, wanted=None):
        """Slack conversation types for a --types value such as "public,dm".

        Without --types, drop the types the token has no read scope for:
        asking for one fails the whole call, and bot apps often skip mpim:read.
        """
        if wanted:
            return ",".join(
                CONV_TYPE_ALIASES.get(t.strip(), t.strip()) for t in wanted.split(",")
            )
        scopes = self.team().get("scopes")
        return ",".join(
            t for t in CONV_TYPE_SCOPES if not scopes or CONV_TYPE_SCOPES[t] in scopes
        )

    def users(self, force=False):
        with self._lock:
            if self._users is None or force:
                data = None if force else self.cache.load("users")
                if data is None:
                    data = {}
                    for u in self.client.paginate(
                        "users.list", {}, "members", page_size=500
                    ):
                        data[u["id"]] = user_summary(u)
                    old = self._users or {}
                    for uid, u in old.items():
                        data.setdefault(uid, u)
                    self._users_dirty = True
                    self._users_refreshed = True
                self._users = data
            return self._users

    def _save_users(self):
        if self._users_dirty and self._users is not None:
            self.cache.save("users", self._users)
            self._users_dirty = False

    def user(self, uid):
        """Return a cached summary for uid, fetching unknown users once."""
        if not uid:
            return None
        users = self.users()
        if uid in users:
            return users[uid]
        r = self.client.call("users.info", {"user": uid}, allow_error=True)
        if r.get("ok"):
            summary = user_summary(r["user"])
        elif r.get("error") in ("user_not_found", "users_not_found"):
            summary = None
        else:
            return None
        with self._lock:
            users[uid] = summary
            self._users_dirty = True
        return summary

    def prefetch_users(self, uids):
        users = self.users()
        missing = sorted({u for u in uids if u and u not in users})
        if not missing:
            return
        with concurrent.futures.ThreadPoolExecutor(WORKERS) as ex:
            list(
                ex.map(
                    lambda i: self.bot_name(i) if i.startswith("B") else self.user(i),
                    missing,
                )
            )

    def bot_name(self, bid):
        """Name of a bot ID (bots.info), cached alongside users."""
        if not bid:
            return None
        users = self.users()
        if bid in users:
            return (users[bid] or {}).get("name")
        r = self.client.call("bots.info", {"bot": bid}, allow_error=True)
        if r.get("ok"):
            entry = {
                "id": bid,
                "name": (r.get("bot") or {}).get("name") or bid,
                "is_bot_id": True,
            }
        elif r.get("error") == "bot_not_found":
            entry = None
        else:
            return None
        with self._lock:
            users[bid] = entry
            self._users_dirty = True
        return entry["name"] if entry else None

    def user_name(self, uid):
        u = self.user(uid)
        if not u:
            return uid or "?"
        return u.get("display_name") or u.get("real_name") or u.get("name") or uid

    def resolve_user(self, ref):
        ref = (ref or "").strip()
        if not ref:
            raise UsageError("empty user")
        m = re.match(r"^<@([UW][A-Z0-9]+)(\|[^>]*)?>$", ref)
        if m:
            return m.group(1)
        q = ref.lstrip("@")
        users = self.users()
        if ID_USER_RE.match(q) and (q in users or self.user(q)):
            return q
        if "@" in q and "." in q.split("@")[-1]:
            for uid, u in users.items():
                if u and u.get("email", "").lower() == q.lower():
                    return uid
            r = self.client.call("users.lookupByEmail", {"email": q}, allow_error=True)
            if r.get("ok"):
                summary = user_summary(r["user"])
                with self._lock:
                    users[summary["id"]] = summary
                    self._users_dirty = True
                return summary["id"]
            if r.get("error") == "missing_scope":
                raise SlackError(
                    format_api_error("users.lookupByEmail", r, self.client)
                )
            raise SlackError(f"no user with email {q}")
        cands = [u for u in users.values() if u and not u.get("is_bot_id")]

        def keys(u):
            return [
                u["name"],
                u["display_name"],
                u["real_name"],
                u["email"].split("@")[0],
            ]

        ranked = fuzzy_rank(q, cands, keys)
        if not ranked and not self._users_refreshed:
            self.users(force=True)
            ranked = fuzzy_rank(
                q,
                [u for u in self._users.values() if u and not u.get("is_bot_id")],
                keys,
            )
        if ranked:
            top = ranked[0][0]
            tied = [(s, u) for s, u in ranked if s == top]
            active = [(s, u) for s, u in tied if not u["deleted"] and not u["is_bot"]]
            if len(tied) > 1 and len(active) == 1:
                ranked = active
        return pick_unique(
            ref, ranked, "user", lambda u: f"@{u['name']} ({u['real_name']}, {u['id']})"
        )["id"]

    def convs(self, force=False):
        with self._lock:
            if self._convs is None or force:
                data = None if force else self.cache.load("conversations")
                if data is None:
                    data = {}
                    for c in self.client.paginate(
                        "conversations.list",
                        {
                            "types": self.conv_types(),
                            "exclude_archived": False,
                        },
                        "channels",
                        page_size=999,
                    ):
                        data[c["id"]] = conv_summary(c)
                    self._convs_dirty = True
                    self._convs_refreshed = True
                self._convs = data
            return self._convs

    def _save_convs(self):
        if self._convs_dirty and self._convs is not None:
            self.cache.save("conversations", self._convs)
            self._convs_dirty = False

    def conv(self, cid):
        convs = self.convs()
        if cid in convs:
            return convs[cid]
        r = self.client.call("conversations.info", {"channel": cid}, allow_error=True)
        if r.get("ok"):
            summary = conv_summary(r["channel"])
        elif r.get("error") == "channel_not_found":
            summary = None
        else:
            return None
        with self._lock:
            convs[cid] = summary
            self._convs_dirty = True
        return summary

    def conv_label(self, cid):
        c = self.conv(cid)
        if not c:
            return cid
        if c["is_im"]:
            return "@" + self.user_name(c.get("user")) + " (dm)"
        if c["is_mpim"]:
            name = c["name"]
            m = re.match(r"^mpdm-(.*)-\d+$", name)
            return "group dm: " + (m.group(1).replace("--", ", ") if m else name)
        return "#" + (c["name"] or cid)

    def resolve_conv(self, ref, for_write=False):
        """Resolve #name, name, ID, permalink, or @user (DM) to a conversation ID.

        For writes, a user with no existing DM resolves to the user ID, which
        chat.postMessage accepts as "post in the DM with this user".
        """
        ref = (ref or "").strip()
        if not ref:
            raise UsageError("empty conversation")
        if "/archives/" in ref or "app.slack.com/client/" in ref:
            return parse_permalink(ref)[0]
        m = re.match(r"^<#([CDG][A-Z0-9]+)(\|[^>]*)?>$", ref)
        if m:
            return m.group(1)
        convs = self.convs()
        bare = ref.lstrip("#")
        if ID_CONV_RE.match(bare):
            return bare
        if ref.startswith(("@", "<@")) or ID_USER_RE.match(ref):
            uid = self.resolve_user(ref)
            for c in convs.values():
                if c and c["is_im"] and c.get("user") == uid:
                    return c["id"]
            if not self._convs_refreshed:
                for c in self.convs(force=True).values():
                    if c and c["is_im"] and c.get("user") == uid:
                        return c["id"]
            if for_write:
                return uid
            raise SlackError(
                f"no DM with {ref} found (see: slack conversations --types im)"
            )
        cands = [c for c in convs.values() if c and not c["is_im"]]

        def keys(c):
            return [c["name"], *list(c.get("previous_names") or [])]

        ranked = fuzzy_rank(bare, cands, keys)
        if not ranked and not self._convs_refreshed:
            self.convs(force=True)
            ranked = fuzzy_rank(
                bare, [c for c in self._convs.values() if c and not c["is_im"]], keys
            )
        if ranked and ranked[0][0] < 100:
            top = ranked[0][0]
            tied = [(s, c) for s, c in ranked if s == top]
            member = [
                (s, c) for s, c in tied if c["is_member"] and not c["is_archived"]
            ]
            if len(tied) > 1 and len(member) == 1:
                ranked = member
            pick = pick_unique(
                ref, ranked, "channel", lambda c: f"#{c['name']} ({c['id']})"
            )
            warn(f"note: {ref!r} matched #{pick['name']} ({pick['id']})")
            return pick["id"]
        return pick_unique(
            ref, ranked, "channel", lambda c: f"#{c['name']} ({c['id']})"
        )["id"]

    def usergroups(self):
        with self._lock:
            if self._groups is None:
                data = self.cache.load("usergroups")
                if data is None:
                    r = self.client.call(
                        "usergroups.list", {"include_disabled": True}, allow_error=True
                    )
                    data = {}
                    if r.get("ok"):
                        for g in r.get("usergroups") or []:
                            data[g["id"]] = {
                                "handle": g.get("handle"),
                                "name": g.get("name"),
                            }
                    self.cache.save("usergroups", data)
                self._groups = data
            return self._groups

    def group_handle(self, gid):
        g = self.usergroups().get(gid)
        return g["handle"] if g and g.get("handle") else gid

    def permalink(self, channel, ts, thread_ts=None):
        url = f"{self.base_url()}/archives/{channel}/p{ts.replace('.', '')}"
        if thread_ts and thread_ts != ts:
            url += f"?thread_ts={thread_ts}&cid={channel}"
        return url

    def close(self):
        self._save_users()
        self._save_convs()


def parse_permalink(url):
    """Return (channel, ts, thread_ts or None) from a message permalink."""
    url = url.strip().strip("<>")
    parts = urllib.parse.urlsplit(url)
    qs = urllib.parse.parse_qs(parts.query)
    m = re.search(r"/archives/([A-Z0-9]+)/p(\d{10})(\d{6})", parts.path)
    if m:
        thread_ts = (qs.get("thread_ts") or [None])[0]
        return m.group(1), f"{m.group(2)}.{m.group(3)}", thread_ts
    m = re.search(
        r"/client/[A-Z0-9]+/([A-Z0-9]+)/thread/([A-Z0-9]+)-(\d{9,10}\.\d+)", parts.path
    )
    if m:
        return m.group(1), m.group(3), m.group(3)
    m = re.search(r"/archives/([A-Z0-9]+)/?$", parts.path)
    if m:
        raise SlackError(f"{url} is a channel link, not a message link")
    raise SlackError(f"cannot parse Slack message permalink: {url}")


def file_id_from(ref):
    ref = ref.strip().strip("<>")
    if ID_FILE_RE.match(ref):
        return ref
    m = re.search(r"/files-(?:pri|tmb)/T[A-Z0-9]+-(F[A-Z0-9]+)/", ref)
    if m:
        return m.group(1)
    m = re.search(
        r"/(?:files/[A-Z0-9]+|docs/[A-Z0-9]+|lists/[A-Z0-9]+)/(F[A-Z0-9]+)", ref
    )
    if m:
        return m.group(1)
    m = re.search(r"\b(F[A-Z0-9]{8,})\b", ref)
    if m:
        return m.group(1)
    raise SlackError(f"cannot find a file ID in {ref!r}")


def normalize_ts(ts):
    ts = ts.strip()
    m = PTS_RE.match(ts)
    if m:
        return f"{m.group(1)}.{m.group(2)}"
    if TS_RE.match(ts):
        return ts
    raise UsageError(f"not a Slack message ts: {ts}")


def message_ref(ctx, args, what="message"):
    """Parse [permalink] or [channel ts] from a list of positionals.

    Returns (channel, ts, thread_ts, remaining_args).
    """
    if not args:
        raise UsageError(f"expected a {what} permalink or: <channel> <ts>")
    if "/archives/" in args[0] or "app.slack.com/client/" in args[0]:
        ch, ts, thread = parse_permalink(args[0])
        return ch, ts, thread, list(args[1:])
    if len(args) < 2:
        raise UsageError(f"expected a {what} permalink or: <channel> <ts>")
    return ctx.resolve_conv(args[0]), normalize_ts(args[1]), None, list(args[2:])


UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}


def parse_time(spec, future=False):
    """Parse 2d / 5h / +30m / epoch / today / YYYY-MM-DD[THH:MM] into epoch."""
    s = spec.strip().lower()
    now = time.time()
    if re.match(r"^\d{9,10}(\.\d+)?$", s):
        return float(s)
    m = re.match(r"^(in\s+|\+)?(\d+)\s*([smhdw])$", s)
    if m:
        delta = int(m.group(2)) * UNITS[m.group(3)]
        return now + delta if (future or m.group(1)) else now - delta
    today = (
        dt.datetime.now()
        .astimezone()
        .replace(hour=0, minute=0, second=0, microsecond=0)
    )
    if s == "now":
        return now
    if s == "today":
        return today.timestamp()
    if s == "yesterday":
        return (today - dt.timedelta(days=1)).timestamp()
    if s == "tomorrow":
        return (today + dt.timedelta(days=1)).timestamp()
    try:
        d = dt.datetime.fromisoformat(spec.strip().replace("Z", "+00:00"))
    except ValueError:
        raise UsageError(
            f"bad time {spec!r} (use 2d, 5h, 30m, +2h, today, yesterday, YYYY-MM-DD, "
            "YYYY-MM-DDTHH:MM, or an epoch ts)"
        ) from None
    if d.tzinfo is None:
        d = d.astimezone()
    return d.timestamp()


def iso(ts):
    try:
        return dt.datetime.fromtimestamp(float(ts), dt.UTC).strftime("%Y-%m-%dT%H:%MZ")
    except (TypeError, ValueError, OverflowError):
        return ""


def read_text(words, file_opt, what="message"):
    """Message text from --file PATH, --file -, a lone '-', or the arguments."""
    if file_opt:
        if file_opt == "-":
            text = sys.stdin.read()
        else:
            try:
                with open(file_opt, encoding="utf-8") as f:
                    text = f.read()
            except OSError as e:
                raise SlackError(f"cannot read {file_opt}: {e.strerror}") from None
        if words:
            raise UsageError(
                f"give the {what} either as arguments or with --file, not both"
            )
    elif words == ["-"]:
        text = sys.stdin.read()
    else:
        text = " ".join(words)
    text = text.rstrip("\n")
    if not text.strip():
        raise UsageError(f"empty {what} (pass text, '-' for stdin, or --file PATH)")
    return text


def files_info(ctx, fid):
    return ctx.client.call("files.info", {"file": fid})["file"]


def parse_json_arg(value, what):
    if value.startswith("@"):
        try:
            with open(value[1:], encoding="utf-8") as f:
                value = f.read()
        except OSError as e:
            raise SlackError(f"cannot read {value[1:]}: {e.strerror}") from None
    try:
        return json.loads(value)
    except ValueError as e:
        raise UsageError(f"{what} is not valid JSON: {e}") from None


def write_call(ctx, a, method, params, describe, done, json_body=False, extra=None):
    """Run or dry-run one write call with a uniform report."""
    params = {k: v for k, v in params.items() if v is not None}
    if getattr(a, "dry_run", False):
        report = {
            "dry_run": True,
            "action": describe,
            "method": method,
            "payload": params,
        }
        if extra:
            report.update(extra)
        if ctx.json:
            return emit_json(report)
        out("DRY RUN - nothing was sent")
        out(f"action:  {describe}")
        out(f"method:  {method}")
        for k, v in (extra or {}).items():
            if isinstance(v, list):
                out(f"{k}:")
                for item in v:
                    out(f"  - {item}")
            else:
                out(
                    f"{k + ':':<8} {v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)}"
                )
        out("payload:")
        out(json.dumps(params, ensure_ascii=False, indent=2))
        return None
    r = ctx.client.call(method, params, json_body=json_body)
    if ctx.json:
        emit_json(r)
    else:
        out(done(r))
    return r

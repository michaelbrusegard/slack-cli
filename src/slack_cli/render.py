import html
import html.parser
import json
import re

from slack_cli.context import iso
from slack_cli.core import ID_USER_RE

TOKEN_RE = re.compile(r"<([^<>\n]+)>")


def link_text(label, url):
    """Render a link so both the label and the URL stay visible, without repeats."""
    if url.startswith("mailto:"):
        return label.removeprefix("mailto:") or url[7:]
    if url.startswith("tel:"):
        return label or url[4:]
    bare = re.sub(r"^https?://(www\.)?", "", url).rstrip("/")
    lab = re.sub(r"^https?://(www\.)?", "", label).rstrip("/")
    if not label or lab == bare:
        return url
    return f"{label} ({url})"


class Renderer:
    def __init__(self, ctx):
        self.ctx = ctx

    def mrkdwn(self, text):
        if not text:
            return ""
        out = []
        pos = 0
        for m in TOKEN_RE.finditer(text):
            out.append(html.unescape(text[pos : m.start()]))
            out.append(self._token(m.group(1)))
            pos = m.end()
        out.append(html.unescape(text[pos:]))
        return "".join(out)

    def _token(self, inner):
        target, _, label = inner.partition("|")
        label = html.unescape(label)
        if target.startswith("@"):
            uid = target[1:]
            return "@" + (
                self.ctx.user_name(uid) if ID_USER_RE.match(uid) else (label or uid)
            )
        if target.startswith("#"):
            cid = target[1:]
            if label:
                return "#" + label
            lab = self.ctx.conv_label(cid)
            return lab if lab.startswith("#") else "#" + cid
        if target.startswith("!"):
            cmd = target[1:]
            if cmd.startswith("subteam^"):
                gid = cmd.split("^", 1)[1]
                return (
                    label
                    if label.startswith("@")
                    else "@" + (label or self.ctx.group_handle(gid))
                )
            if cmd in ("here", "channel", "everyone"):
                return "@" + cmd
            if cmd.startswith("date^"):
                if label:
                    return label
                bits = cmd.split("^")
                return iso(bits[1]) if len(bits) > 1 else cmd
            return label or "@" + cmd
        return link_text(label, html.unescape(target))

    def _rt_inline(self, els):
        out = []
        for el in els or []:
            t = el.get("type")
            style = el.get("style") or {}
            if t == "text":
                s = el.get("text") or ""
                if style.get("code"):
                    s = f"`{s}`"
                else:
                    if style.get("bold") and s.strip():
                        s = f"*{s}*"
                    if style.get("italic") and s.strip():
                        s = f"_{s}_"
                    if style.get("strike") and s.strip():
                        s = f"~{s}~"
            elif t == "link":
                s = link_text(el.get("text") or "", el.get("url") or "")
            elif t == "user":
                s = "@" + self.ctx.user_name(el.get("user_id"))
            elif t == "usergroup":
                s = "@" + self.ctx.group_handle(el.get("usergroup_id"))
            elif t == "channel":
                lab = self.ctx.conv_label(el.get("channel_id"))
                s = lab if lab.startswith("#") else "#" + str(el.get("channel_id"))
            elif t == "emoji":
                s = f":{el.get('name')}:"
            elif t == "broadcast":
                s = "@" + str(el.get("range"))
            elif t == "date":
                s = el.get("fallback") or iso(el.get("timestamp"))
            elif t == "color":
                s = str(el.get("value") or "")
            elif t == "team":
                s = "@team:" + str(el.get("team_id"))
            else:
                s = str(el.get("text") or "")
            out.append(s)
        return "".join(out)

    def _rich_text(self, block):
        lines = []
        for el in block.get("elements") or []:
            t = el.get("type")
            if t == "rich_text_section":
                lines.append(self._rt_inline(el.get("elements")))
            elif t == "rich_text_list":
                indent = "  " * int(el.get("indent") or 0)
                ordered = el.get("style") == "ordered"
                start = int(el.get("offset") or 0)
                for i, item in enumerate(el.get("elements") or [], start + 1):
                    bullet = f"{i}. " if ordered else "- "
                    lines.append(
                        indent + bullet + self._rt_inline(item.get("elements"))
                    )
            elif t == "rich_text_preformatted":
                lines.append(
                    "```\n" + self._rt_inline(el.get("elements")).strip("\n") + "\n```"
                )
            elif t == "rich_text_quote":
                q = self._rt_inline(el.get("elements"))
                lines.append("\n".join("> " + ln for ln in q.split("\n")))
            else:
                lines.append(self._rt_inline(el.get("elements")))
        return "\n".join(ln.rstrip("\n") for ln in lines if ln is not None)

    def _text_obj(self, obj):
        if not obj:
            return ""
        if isinstance(obj, str):
            return obj
        if obj.get("type") == "mrkdwn":
            return self.mrkdwn(obj.get("text") or "")
        return obj.get("text") or ""

    def _element(self, el):
        t = el.get("type")
        if t == "button":
            label = self._text_obj(el.get("text"))
            url = el.get("url")
            return f"[button: {label}{' ' + url if url else ''}]"
        if t == "image":
            return f"[image: {el.get('alt_text') or ''}]".replace(": ]", "]")
        if t in ("mrkdwn", "plain_text"):
            return self._text_obj(el)
        if t in (
            "static_select",
            "overflow",
            "datepicker",
            "users_select",
            "conversations_select",
            "channels_select",
            "multi_static_select",
            "checkboxes",
            "radio_buttons",
            "external_select",
            "multi_users_select",
            "timepicker",
            "datetimepicker",
        ):
            opt = el.get("initial_option") or {}
            return f"[{self._text_obj(opt.get('text'))}]" if opt.get("text") else ""
        return self._collect(el)

    def _collect(self, obj):
        """Fallback: gather text from an unknown structure."""
        found = []

        def walk(o):
            if isinstance(o, dict):
                if o.get("type") in ("mrkdwn", "plain_text") and "text" in o:
                    found.append(self._text_obj(o))
                    return
                if isinstance(o.get("text"), str) and o.get("type") != "button":
                    found.append(self.mrkdwn(o["text"]))
                for k, v in o.items():
                    if k != "text":
                        walk(v)
            elif isinstance(o, list):
                for v in o:
                    walk(v)

        walk(obj)
        return " ".join(f for f in found if f)

    def blocks(self, blocks):
        lines = []
        for b in blocks or []:
            try:
                lines.append(self._block(b))
            except Exception:
                lines.append(self._collect(b))
        return "\n".join(ln for ln in lines if ln)

    def _block(self, b):
        t = b.get("type")
        if t == "rich_text":
            return self._rich_text(b)
        if t == "section":
            parts = []
            if b.get("text"):
                parts.append(self._text_obj(b["text"]))
            parts.extend(self._text_obj(f) for f in b.get("fields") or [])
            acc = b.get("accessory")
            if acc and acc.get("type") == "button":
                parts.append(self._element(acc))
            return "\n".join(p for p in parts if p)
        if t == "header":
            return self._text_obj(b.get("text"))
        if t == "context":
            items = [self._element(e) for e in b.get("elements") or []]
            return "  ".join(i for i in items if i and i != "[image]")
        if t == "actions":
            items = [self._element(e) for e in b.get("elements") or []]
            items = [i for i in items if i and i != "[button: ⋮]"]
            return " ".join(items)
        if t == "divider":
            return ""
        if t == "image":
            title = self._text_obj(b.get("title")) or b.get("alt_text") or ""
            url = b.get("image_url") or (b.get("slack_file") or {}).get("url") or ""
            return f"[image: {title} {url}]".replace("  ", " ")
        if t == "markdown":
            return b.get("text") or ""
        if t == "file":
            return f"[file: {b.get('external_id') or b.get('file_id') or ''}]"
        if t == "video":
            return (
                f"[video: {self._text_obj(b.get('title'))} {b.get('video_url') or ''}]"
            )
        if t == "input":
            return self._text_obj(b.get("label"))
        if t == "table":
            rows = []
            for row in b.get("rows") or []:
                cells = []
                for cell in row:
                    if cell.get("type") == "rich_text":
                        cells.append(self._rich_text(cell).replace("\n", " "))
                    else:
                        cells.append(str(cell.get("text") or ""))
                rows.append(" | ".join(cells))
            return "\n".join(rows)
        if t == "call":
            return "[call]"
        return self._collect(b)

    def attachment(self, a):
        lines = []
        if a.get("blocks"):
            lines.append(self.blocks(a["blocks"]))
        else:
            unfurl = (
                a.get("from_url")
                and not a.get("is_msg_unfurl")
                and not a.get("is_share")
            )
            if unfurl:
                title = a.get("title") or a.get("fallback") or ""
                svc = a.get("service_name") or ""
                return (
                    f"[link preview: {svc + ': ' if svc else ''}{title}]"
                    if title
                    else ""
                )
            if a.get("is_msg_unfurl") or a.get("is_share"):
                who = a.get("author_name") or a.get("author_subname") or ""
                lines.append(
                    f"[shared message{' from ' + who if who else ''}]"
                    + (f" {a['from_url']}" if a.get("from_url") else "")
                )
            elif a.get("author_name"):
                lines.append(a["author_name"])
            if a.get("pretext"):
                lines.append(self.mrkdwn(a["pretext"]))
            if a.get("title"):
                title = self.mrkdwn(a["title"])
                if a.get("title_link"):
                    title += f" ({a['title_link']})"
                lines.append(title)
            if a.get("text"):
                lines.append(self.mrkdwn(a["text"]))
            for f in a.get("fields") or []:
                ft = self.mrkdwn(f.get("title") or "")
                fv = self.mrkdwn(f.get("value") or "")
                lines.append(f"{ft}: {fv}" if ft else fv)
            if a.get("image_url"):
                lines.append(f"[image: {a['image_url']}]")
            for act in a.get("actions") or []:
                label = act.get("text") or act.get("name") or ""
                if label:
                    lines.append(
                        f"[button: {label}{' ' + act['url'] if act.get('url') else ''}]"
                    )
            if a.get("message_blocks"):
                lines.extend(
                    self.blocks((mb.get("message") or {}).get("blocks"))
                    for mb in a["message_blocks"]
                )
            if a.get("footer"):
                foot = self.mrkdwn(a["footer"])
                if a.get("ts"):
                    foot += f" ({iso(a['ts'])})"
                lines.append(foot)
            if not any(ln.strip() for ln in lines) and a.get("fallback"):
                lines.append(self.mrkdwn(a["fallback"]))
        lines.extend(self.file_line(f) for f in a.get("files") or [])
        return "\n".join(ln for ln in lines if ln)

    def _safe(self, fn, obj):
        try:
            return fn(obj)
        except Exception:
            return self._collect(obj)

    @staticmethod
    def file_info(f):
        return {
            "id": f.get("id"),
            "name": f.get("name") or f.get("title") or "",
            "title": f.get("title") or "",
            "mimetype": f.get("mimetype") or "",
            "filetype": f.get("filetype") or "",
            "size": f.get("size"),
            "url_private": f.get("url_private") or "",
            "permalink": f.get("permalink") or "",
            "is_canvas": f.get("filetype") == "quip"
            or f.get("pretty_type") == "Canvas",
            "is_list": f.get("filetype") == "list",
        }

    def file_line(self, f):
        if f.get("mode") == "tombstone" or f.get("file_access") == "file_not_found":
            return f"[file {f.get('id')} (deleted or inaccessible)]"
        i = self.file_info(f)
        kind = "canvas" if i["is_canvas"] else "list" if i["is_list"] else "file"
        url = i["permalink"] if kind != "file" else i["url_private"] or i["permalink"]
        return f'[{kind} {i["id"]} "{i["name"] or i["title"]}" {i["mimetype"] or i["filetype"]} {url}]'

    def author(self, m):
        bp = m.get("bot_profile") or {}
        username = m.get("username") or (m.get("user_profile") or {}).get(
            "display_name"
        )
        if m.get("bot_id") or m.get("subtype") == "bot_message":
            name = m.get("username") or bp.get("name")
            if not name and m.get("user"):
                name = self.ctx.user_name(m["user"])
            if m.get("username") and bp.get("name") and m["username"] != bp["name"]:
                name = f"{m['username']} ({bp['name']})"
            if not name and m.get("bot_id"):
                name = self.ctx.bot_name(m["bot_id"])
            return (name or m.get("bot_id") or "bot") + " [bot]"
        if m.get("user"):
            return self.ctx.user_name(m["user"])
        return username or "?"

    def message(self, m, channel=None, target_ts=None):
        """Normalize one Slack message dict. Never raises."""
        try:
            return self._message(m, channel, target_ts)
        except Exception as e:
            ts = str(m.get("ts") or "")
            return {
                "ts": ts,
                "time": iso(ts),
                "channel": channel,
                "author": "?",
                "text": f"[unrenderable message: {type(e).__name__}] "
                + str(m.get("text") or ""),
                "permalink": self.ctx.permalink(channel, ts) if channel and ts else "",
            }

    def _message(self, m, channel, target_ts):
        if not isinstance(m, dict):
            return {
                "ts": "",
                "time": "",
                "author": "?",
                "text": str(m),
                "permalink": "",
            }
        if channel:
            ch = channel
        elif isinstance(m.get("channel"), dict):
            ch = m["channel"].get("id")
        else:
            ch = m.get("channel")
        ts = str(m.get("ts") or "")
        blocks = m.get("blocks") or []
        textual = {"rich_text", "section", "header", "markdown", "context", "table"}
        text = self.mrkdwn(m.get("text") or "")
        if any(b.get("type") in textual for b in blocks if isinstance(b, dict)):
            body = self.blocks(blocks) or text
        elif blocks:
            body = "\n".join(p for p in (text, self.blocks(blocks)) if p)
        else:
            body = text
        att_lines = [
            self._safe(self.attachment, a)
            for a in m.get("attachments") or []
            if isinstance(a, dict)
        ]
        file_lines = [
            self.file_line(f) for f in m.get("files") or [] if isinstance(f, dict)
        ]
        parts = [p for p in [body, *att_lines, *file_lines] if p and p.strip()]
        full = "\n".join(parts)
        thread_ts = m.get("thread_ts")
        reactions = [
            {
                "name": r.get("name"),
                "count": r.get("count") or len(r.get("users") or []),
                "users": r.get("users") or [],
            }
            for r in m.get("reactions") or []
        ]
        permalink = m.get("permalink") or (
            self.ctx.permalink(ch, ts, thread_ts) if ch and ts else ""
        )
        out = {
            "ts": ts,
            "time": iso(ts),
            "channel": ch,
            "author": self.author(m),
            "user": m.get("user"),
            "bot_id": m.get("bot_id"),
            "app_id": m.get("app_id"),
            "subtype": m.get("subtype"),
            "text": full,
            "thread_ts": thread_ts,
            "is_reply": bool(thread_ts and thread_ts != ts),
            "reply_count": m.get("reply_count") or 0,
            "latest_reply": m.get("latest_reply"),
            "reactions": reactions,
            "files": [
                self.file_info(f) for f in m.get("files") or [] if isinstance(f, dict)
            ],
            "edited": bool(m.get("edited")),
            "permalink": permalink,
        }
        if target_ts is not None:
            out["linked"] = ts == target_ts
        return out

    def line(self, n, indent=""):
        markers = []
        sub = n.get("subtype")
        if sub == "thread_broadcast":
            markers.append("(reply also sent to channel)")
        elif sub and sub != "bot_message":
            markers.append(f"({sub})")
        if n.get("edited"):
            markers.append("(edited)")
        if n.get("reply_count"):
            last = f", last {iso(n['latest_reply'])}" if n.get("latest_reply") else ""
            markers.append(f"[thread: {n['reply_count']} replies{last}]")
        elif n.get("is_reply") and indent == "":
            markers.append(f"[in thread {n['thread_ts']}]")
        if n.get("reactions"):
            markers.append(
                "["
                + " ".join(f":{r['name']}:x{r['count']}" for r in n["reactions"])
                + "]"
            )
        mark = (" " + " ".join(markers)) if markers else ""
        prefix = "» " if n.get("linked") else ""
        head = f"{indent}{prefix}[{n['ts']} {n['time']}] {n['author']}:"
        if self.ctx.long:
            body = "\n".join(
                indent + "    " + ln for ln in (n["text"] or "").split("\n")
            )
            return f"{head}{mark}  <{n['permalink']}>\n{body}\n"
        body = (n["text"] or "").replace("\r", "").replace("\n", " ⏎ ")
        return f"{head} {body}{mark}  <{n['permalink']}>"

    def prefetch(self, messages):
        uids = set()
        for m in messages:
            if not isinstance(m, dict):
                continue
            uids.add(m.get("user"))
            if (
                m.get("bot_id")
                and not m.get("username")
                and not (m.get("bot_profile") or {}).get("name")
            ):
                uids.add(m["bot_id"])
            uids.update(m.get("reply_users") or [])
            for r in m.get("reactions") or []:
                uids.update(r.get("users") or [])
            blob = json.dumps(m.get("blocks") or []) + (m.get("text") or "")
            uids.update(re.findall(r"<@([UW][A-Z0-9]+)", blob))
            uids.update(re.findall(r'"user_id": "([UW][A-Z0-9]+)"', blob))
        self.ctx.prefetch_users(uids)

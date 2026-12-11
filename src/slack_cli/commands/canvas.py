import html
import html.parser
import re
from typing import ClassVar

from slack_cli.context import file_id_from, files_info, read_text, write_call
from slack_cli.core import UsageError, emit_json, out, warn
from slack_cli.registry import add_dry, command
from slack_cli.render import Renderer


class CanvasText(html.parser.HTMLParser):
    """Convert Slack canvas HTML into readable Markdown-ish text."""

    BLOCK: ClassVar[set[str]] = {
        "p",
        "div",
        "h1",
        "h2",
        "h3",
        "h4",
        "li",
        "tr",
        "blockquote",
        "pre",
        "ul",
        "ol",
        "table",
    }

    def __init__(self, show_ids=False):
        super().__init__(convert_charrefs=True)
        self.out = []
        self.line = []
        self.list_stack = []
        self.href = None
        self.show_ids = show_ids
        self.in_pre = False
        self.cells = None
        self.checklist = 0
        self.div_stack = []

    def _flush(self):
        text = "".join(self.line).rstrip()
        self.line = []
        if text.strip():
            self.out.append(text)

    def handle_starttag(self, tag, attrs):
        at = dict(attrs)
        if tag in self.BLOCK and tag not in ("ul", "ol", "table", "div"):
            self._flush()
        sid = at.get("id") or ""
        if (
            self.show_ids
            and tag in ("h1", "h2", "h3", "p", "li", "pre", "blockquote", "tr")
            and sid.startswith("temp:C:")
        ):
            self.line.append(f"{{{sid}}} ")
        if tag in ("h1", "h2", "h3", "h4"):
            self.line.append("#" * int(tag[1]) + " ")
        elif tag == "div":
            is_check = at.get("data-section-style") == "7"
            self.div_stack.append(is_check)
            self.checklist += is_check
        elif tag in ("ul", "ol"):
            self._flush()
            self.list_stack.append(tag)
        elif tag == "li":
            depth = max(len(self.list_stack) - 1, 0)
            kind = self.list_stack[-1] if self.list_stack else "ul"
            cls = at.get("class") or ""
            if self.checklist:
                bullet = "- [x] " if "checked" in cls else "- [ ] "
            else:
                bullet = "1. " if kind == "ol" else "- "
            self.line.append("  " * depth + bullet)
        elif tag == "br":
            if self.in_pre:
                self.line.append("\n")
            else:
                self._flush()
        elif tag in ("a", "lnk"):
            self.href = at.get("href")
            self._link_start = len(self.line)
        elif tag == "blockquote":
            self.line.append("> ")
        elif tag == "pre":
            self.in_pre = True
            self.line.append("```\n")
        elif tag == "code" and not self.in_pre:
            self.line.append("`")
        elif tag in ("b", "strong"):
            self.line.append("*")
        elif tag in ("i", "em"):
            self.line.append("_")
        elif tag == "tr":
            self.cells = []
        elif tag in ("td", "th"):
            if self.cells is not None:
                self.cells.append(len(self.line))
        elif tag == "img":
            self.line.append(f"[image: {at.get('alt') or ''} {at.get('src') or ''}]")
        elif tag == "hr":
            self._flush()
            self.out.append("---")

    def handle_endtag(self, tag):
        if tag in ("a", "lnk"):
            text = "".join(self.line[getattr(self, "_link_start", len(self.line)) :])
            if self.href and self.href not in text:
                self.line.append(f" ({self.href})")
            self.href = None
        elif tag == "code" and not self.in_pre:
            self.line.append("`")
        elif tag in ("b", "strong"):
            self.line.append("*")
        elif tag in ("i", "em"):
            self.line.append("_")
        elif tag == "pre":
            self.line.append("\n```")
            self.in_pre = False
            self._flush()
        elif tag in ("td", "th"):
            self.line.append(" | ")
        elif tag == "tr":
            self.cells = None
            self._flush()
        elif tag in ("ul", "ol"):
            self._flush()
            if self.list_stack:
                self.list_stack.pop()
        elif tag == "div":
            if self.div_stack and self.div_stack.pop():
                self.checklist -= 1
            self._flush()
        elif tag in self.BLOCK:
            self._flush()

    def handle_data(self, data):
        if not self.in_pre:
            data = re.sub(r"\s+", " ", data)
            if not self.line and not data.strip():
                return
        self.line.append(data)

    def text(self):
        self._flush()
        return "\n".join(self.out)


def canvas_to_text(raw, show_ids=False):
    p = CanvasText(show_ids)
    try:
        p.feed(raw)
        p.close()
        return p.text()
    except Exception:
        return html.unescape(re.sub(r"<[^>]+>", " ", raw))


def show_canvas(ctx, f, a, out_path=None):
    _ctype, body = ctx.client.download(f["url_private"])
    raw = body.decode("utf-8", "replace")
    if getattr(a, "html", False):
        text = raw
    else:
        text = canvas_to_text(raw, show_ids=getattr(a, "ids", False))
    title = f.get("title") or f.get("name")
    if out_path:
        with open(out_path, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
        out(f"saved {out_path}")
        return None
    if ctx.json:
        return emit_json({**Renderer.file_info(f), "title": title, "content": text})
    out(f'== canvas {f["id"]} "{title}" <{f.get("permalink")}> ==')
    out(text)


def canvas_args(p):
    p.add_argument("action", choices=["read", "sections", "create", "edit"])
    p.add_argument("canvas", nargs="?")
    p.add_argument("text", nargs="*")
    p.add_argument("--html", action="store_true")
    p.add_argument("--ids", action="store_true")
    p.add_argument("--type")
    p.add_argument("--contains")
    p.add_argument("--title")
    p.add_argument("--channel")
    p.add_argument("--file", "-f")
    p.add_argument(
        "--op",
        choices=[
            "insert_at_end",
            "insert_at_start",
            "insert_after",
            "insert_before",
            "replace",
            "delete",
            "rename",
        ],
        default="insert_at_end",
    )
    p.add_argument("--section")
    add_dry(p)


@command(
    "canvas",
    "read, create, edit canvases; find section IDs",
    """\
Usage: slack canvas read <canvas-ID | permalink> [--ids] [--html]
       slack canvas sections <canvas> [--type h1,h2,any_header,...] [--contains TEXT]
       slack canvas create --title TITLE [MARKDOWN... | --file F | -] [--channel C] [--dry-run]
       slack canvas edit <canvas> [--op OP] [--section ID] [MARKDOWN... | --file F | -] [--dry-run]

read downloads the canvas and converts it to Markdown-ish text; --ids prefixes blocks
with their section ID ({temp:C:...}) where the canvas exposes one.
sections calls canvases.sections.lookup (default: all headers) and prints section IDs.
edit ops: insert_at_end (default), insert_at_start, insert_after/insert_before
(--section), replace (--section; without it the WHOLE canvas is replaced), delete
(--section), rename (text is the new title).
--channel on create adds the canvas as a channel tab.
Needs canvases:read / canvases:write.""",
    args=canvas_args,
)
def cmd_canvas(ctx, a):
    if a.action == "create":
        a.text = ([a.canvas] if a.canvas else []) + list(a.text)
        a.canvas = None
    elif not a.canvas:
        raise UsageError(f"canvas {a.action} needs a canvas ID or permalink", "canvas")
    if a.action == "read":
        f = files_info(ctx, file_id_from(a.canvas))
        return show_canvas(ctx, f, a)
    if a.action == "sections":
        criteria = {}
        if a.type:
            criteria["section_types"] = [
                t.strip() for t in a.type.split(",") if t.strip()
            ]
        if a.contains:
            criteria["contains_text"] = a.contains
        if not criteria:
            criteria["section_types"] = ["any_header"]
        r = ctx.client.call(
            "canvases.sections.lookup",
            {"canvas_id": file_id_from(a.canvas), "criteria": criteria},
        )
        secs = r.get("sections") or []
        if ctx.json:
            return emit_json({"sections": secs})
        for s in secs:
            out(s.get("id"))
        if not secs:
            out("no matching sections")
        return None
    if a.action == "create":
        params = {"title": a.title}
        if a.text or a.file:
            params["document_content"] = {
                "type": "markdown",
                "markdown": read_text(a.text, a.file, "canvas content"),
            }
        if a.channel:
            params["channel_id"] = ctx.resolve_conv(a.channel)
        return write_call(
            ctx,
            a,
            "canvases.create",
            params,
            json_body=True,
            describe=f"create canvas {a.title!r}"
            + (
                f" as a tab in {ctx.conv_label(params['channel_id'])}"
                if a.channel
                else ""
            ),
            done=lambda r: (
                f"created canvas {r.get('canvas_id')} "
                f"<{ctx.base_url()}/docs/{ctx.team().get('team_id')}/{r.get('canvas_id')}>"
            ),
        )
    if a.action == "edit":
        cid = file_id_from(a.canvas)
        op = a.op
        change = {"operation": op}
        if op in ("insert_after", "insert_before", "delete") and not a.section:
            raise UsageError(
                f"--op {op} needs --section ID; find IDs with: slack canvas sections",
                "canvas",
            )
        if a.section:
            change["section_id"] = a.section
        if op == "rename":
            change["title_content"] = {
                "type": "markdown",
                "markdown": read_text(a.text, a.file, "title"),
            }
        elif op != "delete":
            change["document_content"] = {
                "type": "markdown",
                "markdown": read_text(a.text, a.file, "canvas content"),
            }
        if op == "replace" and not a.section:
            warn("warning: replace without --section replaces the WHOLE canvas")
        return write_call(
            ctx,
            a,
            "canvases.edit",
            {"canvas_id": cid, "changes": [change]},
            json_body=True,
            describe=f"edit canvas {cid}: {op}",
            done=lambda r: f"edited canvas {cid} ({op})",
        )
    raise UsageError(f"unknown canvas action {a.action}", "canvas")

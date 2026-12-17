import importlib.metadata
import importlib.resources
import json
import os
import re
import sys


def package_version():
    try:
        return importlib.metadata.version("slack-agent-cli")
    except importlib.metadata.PackageNotFoundError:
        return "0+unknown"


VERSION = package_version()


API_BASE = "https://slack.com/api/"


DEFAULT_TOKEN_FILE = os.path.join(
    os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"),
    "slack-cli",
    "token",
)


TOKEN_ENV = "SLACK_TOKEN"


TOKEN_FILE_ENV = "SLACK_TOKEN_FILE"


CACHE_DIR = os.path.join(
    os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"), "slack-cli"
)


DRY_ENV = "SLACK_CLI_DRY_RUN"


TTL = {
    "team": 7 * 86400,
    "users": 86400,
    "conversations": 6 * 3600,
    "usergroups": 86400,
}


WORKERS = 8


READ_METHOD_RE = re.compile(
    r"(^auth\.test$|^apps\.connections\.open$|^search\.|^assistant\.search\.|^users\.conversations$|^users\.profile\.get$"
    r"|^users\.lookupByEmail$|\.list$|\.info$|\.history$|\.replies$|\.members$"
    r"|\.get$|\.getPermalink$|\.lookup$)"
)


ID_CONV_RE = re.compile(r"^[CDG][A-Z0-9]{8,}$")


ID_USER_RE = re.compile(r"^[UW][A-Z0-9]{8,}$")


ID_FILE_RE = re.compile(r"^F[A-Z0-9]{8,}$")


TS_RE = re.compile(r"^\d{9,10}\.\d{1,6}$")


PTS_RE = re.compile(r"^p(\d{10})(\d{6})$")


BROADCAST_RE = re.compile(
    r"<!(here|channel|everyone)(\|[^>]*)?>|(?<![\w`/])@(here|channel|everyone)\b",
    re.IGNORECASE,
)


TEXT_MIME_RE = re.compile(
    r"^(text/|application/(json|xml|x-yaml|yaml|javascript|x-sh|x-python|toml|sql|csv|x-ndjson))"
)


TEXT_FILETYPES = {
    "text", "markdown", "md", "json", "yaml", "yml", "csv", "tsv", "xml", "html",
    "javascript", "typescript", "python", "shell", "bash", "go", "rust", "nix",
    "sql", "diff", "patch", "log", "toml", "ini", "c", "cpp", "java", "kotlin",
    "swift", "ruby", "php", "css", "scss", "dockerfile", "makefile", "post",
}  # fmt: skip


class SlackError(Exception):
    """A failure to report as a one-line error."""


class UsageError(Exception):
    """Bad command-line usage."""

    def __init__(self, msg, command=None):
        super().__init__(msg)
        self.command = command


def warn(msg):
    print(f"slack: {msg}", file=sys.stderr)


def emit_json(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False, indent=2) + "\n")


def out(line=""):
    sys.stdout.write(line + "\n")

import contextlib
import http.client
import json
import os
import socket
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

from slack_cli.core import (
    API_BASE,
    DEFAULT_TOKEN_FILE,
    DRY_ENV,
    READ_METHOD_RE,
    TOKEN_ENV,
    TOKEN_FILE_ENV,
    VERSION,
    SlackError,
    warn,
)


def slack_host(host):
    host = (host or "").lower()
    return host == "slack.com" or host.endswith(
        (".slack.com", ".slack-edge.com", ".slackb.com")
    )


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    """Follow redirects but never forward the token off Slack hosts."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and not slack_host(urllib.parse.urlsplit(newurl).hostname):
            new.remove_header("Authorization")
        return new


def _encode_value(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (list, dict)):
        return json.dumps(value, separators=(",", ":"))
    return str(value)


def _fake_response(method, params):
    """Plausible response for SLACK_CLI_DRY_RUN=1 so multi-step flows continue."""
    p = params or {}
    chan = p.get("channel") or p.get("channel_id") or "C0DRYRUN0"
    fake = {"ok": True, "dry_run": True}
    if method in ("chat.postMessage", "chat.update", "chat.scheduleMessage"):
        fake.update(
            channel=chan if not str(chan).startswith(("U", "W")) else "D0DRYRUN0",
            ts=p.get("ts") or "1000000000.000001",
            scheduled_message_id="Q0DRYRUN0",
            post_at=p.get("post_at"),
        )
    elif method == "files.getUploadURLExternal":
        fake.update(
            upload_url="https://files.slack.com/upload/v1/DRYRUN", file_id="F0DRYRUN0"
        )
    elif method == "files.completeUploadExternal":
        fake.update(files=[{"id": "F0DRYRUN0", "permalink": "(dry-run: no permalink)"}])
    elif method in (
        "conversations.open",
        "conversations.create",
        "conversations.invite",
    ):
        fake.update(
            channel={
                "id": "C0DRYRUN0" if method != "conversations.open" else "D0DRYRUN0",
                "name": p.get("name"),
            }
        )
    elif method == "canvases.create":
        fake.update(canvas_id="F0DRYRUN0")
    elif method == "slackLists.create":
        fake.update(list_id="F0DRYRUN0")
    elif method == "slackLists.items.create":
        fake.update(item={"id": "Rec0DRYRUN0"})
    return fake


def token_file_path(flag=None):
    """The file a token is read from, or saved to by login, ignoring $SLACK_TOKEN."""
    return os.path.expanduser(
        flag or os.environ.get(TOKEN_FILE_ENV) or DEFAULT_TOKEN_FILE
    )


def token_kind(token):
    prefix = token.removeprefix("xoxe.")[:5]
    return {"xoxp-": "user", "xoxb-": "bot", "xapp-": "app"}.get(prefix, "unknown")


class Client:
    def __init__(self, token_file=None, token=None):
        env_token = os.environ.get(TOKEN_ENV, "").strip()
        if token is not None:
            self.token_source, self._token = "the input", token.strip()
        elif env_token and not token_file:
            self.token_source, self._token = f"${TOKEN_ENV}", env_token
        else:
            self.token_source, self._token = token_file_path(token_file), None
        self.dry_env = os.environ.get(DRY_ENV) == "1"
        self.opener = urllib.request.build_opener(_SafeRedirect())
        self.last_headers = {}

    def token(self):
        if self._token is None:
            try:
                with open(self.token_source, encoding="utf-8") as f:
                    self._token = f.read().strip()
            except OSError:
                raise SlackError(
                    f"no Slack token at {self.token_source}; run `slack login`, set "
                    f"${TOKEN_ENV} or ${TOKEN_FILE_ENV}, or pass --token-file"
                ) from None
        if not self._token.startswith(("xox", "xapp-")):
            raise SlackError(f"{self.token_source} does not contain a Slack token")
        return self._token

    def kind(self):
        return token_kind(self.token())

    def _send(self, req, label, timeout, idempotent):
        attempt = 0
        limited = 0
        while True:
            try:
                resp = self.opener.open(req, timeout=timeout)
                return resp, resp.read()
            except urllib.error.HTTPError as e:
                if e.code == 429 and limited < 6:
                    limited += 1
                    try:
                        wait = float(e.headers.get("Retry-After") or 5)
                    except ValueError:
                        wait = 5.0
                    wait = min(max(wait, 1.0), 120.0)
                    warn(f"rate limited on {label}; retrying in {wait:.0f}s")
                    time.sleep(wait)
                    continue
                if 500 <= e.code < 600 and idempotent and attempt < 3:
                    attempt += 1
                    time.sleep(2**attempt / 2)
                    continue
                body = b""
                with contextlib.suppress(OSError):
                    body = e.read()
                return e, body
            except (
                urllib.error.URLError,
                TimeoutError,
                ConnectionError,
                http.client.HTTPException,
                ssl.SSLError,
            ) as e:
                reason = getattr(e, "reason", e)
                timed_out = isinstance(
                    reason, (socket.timeout, TimeoutError)
                ) or "timed out" in str(reason)
                if attempt < 3 and (idempotent or not timed_out):
                    attempt += 1
                    time.sleep(2**attempt / 2)
                    continue
                if timed_out and not idempotent:
                    raise SlackError(
                        f"timed out calling {label}; the write may or may not have happened, "
                        "check before retrying"
                    ) from None
                raise SlackError(f"network error calling {label}: {reason}") from None

    def call(self, method, params=None, json_body=False, allow_error=False, timeout=30):
        """Call a Web API method. Returns the decoded JSON response."""
        params = {k: v for k, v in (params or {}).items() if v is not None}
        write = not READ_METHOD_RE.search(method)
        if write and self.dry_env:
            print(
                f"[{DRY_ENV}] would call {method} "
                + json.dumps(params, ensure_ascii=False, sort_keys=True),
                file=sys.stderr,
            )
            return _fake_response(method, params)
        headers = {
            "Authorization": "Bearer " + self.token(),
            "User-Agent": f"slack-cli/{VERSION}",
        }
        if json_body:
            data = json.dumps(params).encode()
            headers["Content-Type"] = "application/json; charset=utf-8"
        else:
            data = urllib.parse.urlencode(
                {k: _encode_value(v) for k, v in params.items()}
            ).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        req = urllib.request.Request(
            API_BASE + method, data=data, headers=headers, method="POST"
        )
        resp, body = self._send(req, method, timeout, idempotent=not write)
        self.last_headers = dict(resp.headers.items()) if resp.headers else {}
        try:
            payload = json.loads(body.decode("utf-8", "replace"))
        except ValueError:
            status = getattr(resp, "status", None) or getattr(resp, "code", "?")
            raise SlackError(
                f"{method}: unexpected non-JSON response (HTTP {status})"
            ) from None
        if not payload.get("ok") and not allow_error:
            raise SlackError(format_api_error(method, payload, self))
        return payload

    def paginate(self, method, params, key, limit=None, page_size=200):
        """Yield items from a cursor-paginated method."""
        params = dict(params)
        count = 0
        while True:
            want = page_size if limit is None else max(1, min(page_size, limit - count))
            params["limit"] = want
            data = self.call(method, params)
            items = data.get(key) or []
            for item in items:
                yield item
                count += 1
                if limit is not None and count >= limit:
                    return
            cursor = (data.get("response_metadata") or {}).get("next_cursor")
            if not cursor or not items:
                return
            params["cursor"] = cursor

    def download(self, url, timeout=120):
        host = urllib.parse.urlsplit(url).hostname
        if not slack_host(host):
            raise SlackError(
                f"refusing to send the Slack token to non-Slack host {host!r}"
            )
        req = urllib.request.Request(
            url,
            headers={
                "Authorization": "Bearer " + self.token(),
                "User-Agent": f"slack-cli/{VERSION}",
            },
        )
        resp, body = self._send(req, "file download", timeout, idempotent=True)
        status = getattr(resp, "status", None) or getattr(resp, "code", 0)
        if status and status >= 400:
            raise SlackError(f"file download failed: HTTP {status}")
        return resp.headers.get("Content-Type", ""), body

    def upload_bytes(self, url, data, label="file upload"):
        if self.dry_env:
            print(
                f"[{DRY_ENV}] would POST {len(data)} bytes to the upload URL",
                file=sys.stderr,
            )
            return
        if not slack_host(urllib.parse.urlsplit(url).hostname):
            raise SlackError("upload URL is not a Slack host")
        req = urllib.request.Request(
            url,
            data=data,
            method="POST",
            headers={
                "Content-Type": "application/octet-stream",
                "User-Agent": f"slack-cli/{VERSION}",
            },
        )
        resp, _body = self._send(req, label, 300, idempotent=False)
        status = getattr(resp, "status", None) or getattr(resp, "code", 0)
        if status and status >= 300:
            raise SlackError(f"{label} failed: HTTP {status}")


def format_api_error(method, payload, client):
    err = payload.get("error") or "unknown_error"
    kind = client.kind()
    if err == "missing_scope":
        needed = payload.get("needed") or "an additional scope"
        return (
            f"{method}: missing_scope: the token lacks '{needed}'. Add it to the Slack "
            f"app's {kind} token scopes and reinstall the app"
        )
    hints = {
        "invalid_auth": f"token rejected; check {client.token_source}",
        "token_revoked": "token revoked; reinstall the Slack app and update "
        + client.token_source,
        "not_authed": "no token sent",
        "not_allowed_token_type": f"{method} does not accept a {kind} token",
        "channel_not_found": "unknown conversation or no access (try: slack channels --refresh)",
        "not_in_channel": "you are not a member of that conversation",
        "thread_not_found": "no thread at that ts",
        "message_not_found": "no message at that ts",
        "cant_update_message": "you can only edit your own messages",
        "cant_delete_message": "you can only delete your own messages",
        "missing_action_token": "a bot token needs an action_token from an event here",
        "already_reacted": "you already added that reaction",
        "no_reaction": "you have not added that reaction",
        "invalid_name": "unknown emoji name",
        "user_not_found": "unknown user",
        "users_not_found": "unknown user",
        "is_archived": "that conversation is archived",
        "ratelimited": "rate limited; try again later",
        "time_in_past": "the scheduled time is in the past",
        "time_too_far": "the scheduled time is more than 120 days away",
        "file_not_found": "unknown file or no access",
        "name_taken": "a channel with that name already exists",
        "invalid_ts_oldest": "invalid oldest timestamp",
        "paid_only": "this feature needs a paid Slack plan",
    }
    extra = hints.get(err, "")
    detail = payload.get("detail")
    msgs = (payload.get("response_metadata") or {}).get("messages")
    parts = [f"{method}: {err}"]
    if extra:
        parts.append(extra)
    if detail:
        parts.append(str(detail))
    if msgs:
        parts.append("; ".join(map(str, msgs)))
    return " - ".join(parts)


def header_scopes(headers):
    raw = headers.get("x-oauth-scopes") or headers.get("X-OAuth-Scopes") or ""
    return sorted(s for s in raw.split(",") if s)

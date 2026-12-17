import contextlib
import io
import json
import os
import pathlib
import re
import tempfile
import unittest
from unittest import mock

from slack_cli import cli, client, context, core, registry, websocket
from slack_cli.commands import listen

ROOT = pathlib.Path(__file__).resolve().parent.parent


def token_file(directory, token):
    path = os.path.join(directory, "token")
    with open(path, "w", encoding="utf-8") as f:
        f.write(token + "\n")
    return path


class TokenTests(unittest.TestCase):
    def test_kind_from_prefix(self):
        self.assertEqual(client.token_kind("xoxp-1-2"), "user")
        self.assertEqual(client.token_kind("xoxb-1-2"), "bot")
        self.assertEqual(client.token_kind("xoxe.xoxp-1-2"), "user")
        self.assertEqual(client.token_kind("xoxe.xoxb-1-2"), "bot")
        self.assertEqual(client.token_kind("xapp-1-2"), "app")
        self.assertEqual(client.token_kind("xyz-1-2"), "unknown")

    def test_source_precedence(self):
        env = {"SLACK_TOKEN": "xoxp-env", "SLACK_TOKEN_FILE": "/env/token"}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(client.Client("/flag/token").token_source, "/flag/token")
            self.assertEqual(client.Client().token_source, "$SLACK_TOKEN")
            self.assertEqual(client.Client().token(), "xoxp-env")
        with mock.patch.dict(
            os.environ, {"SLACK_TOKEN_FILE": "/env/token"}, clear=True
        ):
            self.assertEqual(client.Client().token_source, "/env/token")
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(client.Client().token_source, core.DEFAULT_TOKEN_FILE)

    def test_default_is_not_tool_specific(self):
        self.assertTrue(core.DEFAULT_TOKEN_FILE.endswith("slack-cli/token"))

    def test_missing_file_names_the_fix(self):
        c = client.Client("/nonexistent/token")
        with self.assertRaisesRegex(core.SlackError, "slack login"):
            c.token()

    def test_rejects_non_token(self):
        with tempfile.TemporaryDirectory() as d:
            c = client.Client(token_file(d, "hunter2"))
            with self.assertRaisesRegex(core.SlackError, "does not contain"):
                c.token()


class PreprocessTests(unittest.TestCase):
    def test_global_flags_anywhere(self):
        flags, rest = cli.preprocess(
            ["history", "--json", "#c", "--token-file", "/t", "--long"]
        )
        self.assertEqual(rest, ["history", "#c"])
        self.assertTrue(flags["json"])
        self.assertTrue(flags["long"])
        self.assertEqual(flags["token_file"], "/t")

    def test_token_file_equals_form(self):
        flags, _ = cli.preprocess(["whoami", "--token-file=/t"])
        self.assertEqual(flags["token_file"], "/t")

    def test_token_file_needs_a_path(self):
        with self.assertRaises(core.UsageError):
            cli.preprocess(["whoami", "--token-file"])

    def test_stops_at_double_dash(self):
        flags, rest = cli.preprocess(["api", "m", "--", "--json"])
        self.assertFalse(flags["json"])
        self.assertEqual(rest, ["api", "m", "--", "--json"])


class BotTokenTests(unittest.TestCase):
    def test_user_only_commands_refuse_bot_tokens(self):
        with tempfile.TemporaryDirectory() as d:
            path = token_file(d, "xoxb-1-2")
            for argv in (["search", "x"], ["search-files", "x"], ["unreads"]):
                with (
                    self.subTest(argv=argv),
                    self.assertRaisesRegex(core.SlackError, "needs a user token"),
                ):
                    cli.run(["--token-file", path, *argv])

    def test_help_marks_user_only_commands(self):
        for name in registry.USER_ONLY:
            self.assertIn("(user token)", registry.COMMANDS[name]["summary"])

    def listed(self, *argv):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cli.run(["help", *argv])
        return {
            line.split()[0]
            for line in buf.getvalue().splitlines()
            if line.startswith("  ") and line.strip()
        }

    def test_help_hides_user_only_commands_for_bot_tokens(self):
        with tempfile.TemporaryDirectory() as d:
            listed = self.listed("--token-file", token_file(d, "xoxb-1-2"))
        self.assertTrue(listed.isdisjoint(registry.USER_ONLY))
        self.assertIn("history", listed)

    def test_help_lists_everything_otherwise(self):
        with tempfile.TemporaryDirectory() as d:
            for args in (
                ("--token-file", token_file(d, "xoxp-1-2")),
                ("--token-file", os.path.join(d, "missing")),
            ):
                with self.subTest(args=args):
                    self.assertTrue(set(registry.USER_ONLY) <= self.listed(*args))

    def test_command_help_still_explains_hidden_commands(self):
        with tempfile.TemporaryDirectory() as d:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                cli.run(["help", "search", "--token-file", token_file(d, "xoxb-1")])
        self.assertIn("(user token)", buf.getvalue())


class LoginTests(unittest.TestCase):
    def login(self, target, stdin="xoxb-1-2\n"):
        auth = {"ok": True, "user": "bot", "team": "Team"}
        with (
            mock.patch.object(client.Client, "call", return_value=auth),
            mock.patch("sys.stdin", io.StringIO(stdin)),
            contextlib.redirect_stdout(io.StringIO()) as buf,
            mock.patch.dict(os.environ, {}, clear=True),
        ):
            cli.run(["login", "--token-file", target])
        return buf.getvalue()

    def test_saves_a_checked_token_privately(self):
        with tempfile.TemporaryDirectory() as d:
            target = os.path.join(d, "new", "token")
            output = self.login(target)
            with open(target, encoding="utf-8") as f:
                self.assertEqual(f.read(), "xoxb-1-2\n")
            self.assertEqual(os.stat(target).st_mode & 0o777, 0o600)
        self.assertIn("bot token", output)
        self.assertNotIn("xoxb-1-2", output)

    def test_refuses_to_replace_a_symlink(self):
        with tempfile.TemporaryDirectory() as d:
            target = os.path.join(d, "managed")
            os.symlink(token_file(d, "xoxp-managed"), target)
            with self.assertRaisesRegex(core.SlackError, "symlink"):
                self.login(target)

    def test_rejects_input_that_is_not_a_token(self):
        with tempfile.TemporaryDirectory() as d:
            target = os.path.join(d, "token")
            with self.assertRaisesRegex(core.SlackError, "not contain a Slack token"):
                self.login(target, stdin="hunter2\n")
            self.assertFalse(os.path.exists(target))


class ConvTypesTests(unittest.TestCase):
    def ctx(self, scopes):
        ctx = context.Ctx(token_file="/unused")
        ctx._team = {"scopes": scopes}
        return ctx

    def test_drops_types_without_read_scope(self):
        ctx = self.ctx(["channels:read", "groups:read", "im:read"])
        self.assertEqual(ctx.conv_types(), "public_channel,private_channel,im")

    def test_unknown_scopes_keep_every_type(self):
        self.assertEqual(
            self.ctx([]).conv_types(), "public_channel,private_channel,mpim,im"
        )

    def test_explicit_types_resolve_aliases(self):
        self.assertEqual(self.ctx([]).conv_types("public, dm"), "public_channel,im")


class ApiErrorTests(unittest.TestCase):
    def test_missing_scope_names_token_kind(self):
        c = client.Client("/unused")
        c._token = "xoxb-1-2"
        msg = client.format_api_error(
            "chat.postMessage",
            {"ok": False, "error": "missing_scope", "needed": "chat:write"},
            c,
        )
        self.assertIn("'chat:write'", msg)
        self.assertIn("bot token scopes", msg)


class PermalinkTests(unittest.TestCase):
    def test_reply_link(self):
        self.assertEqual(
            context.parse_permalink(
                "https://x.slack.com/archives/C0123456789/p1700000000000200"
                "?thread_ts=1700000000.000100&cid=C0123456789"
            ),
            ("C0123456789", "1700000000.000200", "1700000000.000100"),
        )


class FakeSocket:
    """Hands out the bytes and errors it was given, one recv at a time."""

    def __init__(self, *chunks):
        self.chunks = list(chunks)
        self.sent = b""

    def recv(self, _size):
        if not self.chunks:
            return b""
        chunk = self.chunks.pop(0)
        if isinstance(chunk, Exception):
            raise chunk
        return chunk

    def sendall(self, data):
        self.sent += data

    def close(self):
        pass


def server_frame(opcode, payload, final=True):
    frame = websocket.encode_frame(opcode, payload, b"")
    return frame if final else bytes([frame[0] & 0x7F]) + frame[1:]


def client_frames(data):
    ws = websocket.WebSocket(FakeSocket(data))
    frames = []
    while ws.buffer or ws.sock.chunks:
        frames.append(ws._frame()[1:])
    return frames


class WebSocketTests(unittest.TestCase):
    def test_accept_key_matches_the_rfc_example(self):
        self.assertEqual(
            websocket.accept_key("dGhlIHNhbXBsZSBub25jZQ=="),
            "s3pPLMBiTxaQ9kYGzzhZRbK+xOo=",
        )

    def test_reads_every_length_encoding(self):
        for size in (5, 300, 70000):
            payload = b"x" * size
            with self.subTest(size=size):
                ws = websocket.WebSocket(
                    FakeSocket(server_frame(websocket.TEXT, payload))
                )
                self.assertEqual(ws.receive(), payload.decode())

    def test_client_frames_are_masked_and_decode(self):
        frame = websocket.encode_frame(websocket.TEXT, b"hello", b"abcd")
        self.assertTrue(frame[1] & 0x80)
        self.assertEqual(client_frames(frame), [(websocket.TEXT, b"hello")])

    def test_joins_fragments_split_across_reads(self):
        data = server_frame(websocket.TEXT, b"hel", final=False) + server_frame(
            0x0, b"lo"
        )
        ws = websocket.WebSocket(FakeSocket(data[:3], data[3:9], data[9:]))
        self.assertEqual(ws.receive(), "hello")

    def test_answers_pings_and_ends_on_close(self):
        sock = FakeSocket(
            server_frame(websocket.PING, b"p"), server_frame(websocket.CLOSE, b"")
        )
        ws = websocket.WebSocket(sock)
        self.assertIsNone(ws.receive())
        self.assertEqual(
            client_frames(sock.sent),
            [(websocket.PONG, b"p"), (websocket.CLOSE, b"")],
        )

    def test_a_timeout_pings_and_keeps_the_partial_frame(self):
        frame = server_frame(websocket.TEXT, b"still here")
        sock = FakeSocket(frame[:4], TimeoutError(), frame[4:])
        ws = websocket.WebSocket(sock)
        self.assertEqual(ws.receive(), "still here")
        self.assertEqual(client_frames(sock.sent), [(websocket.PING, b"")])

    def test_two_timeouts_in_a_row_drop_the_connection(self):
        ws = websocket.WebSocket(FakeSocket(TimeoutError(), TimeoutError()))
        with self.assertRaisesRegex(ConnectionError, "stopped answering"):
            ws.receive()


class ListenTests(unittest.TestCase):
    def envelope(self, envelope_type, event=None, envelope_id=None):
        body = {"type": envelope_type}
        if envelope_id:
            body["envelope_id"] = envelope_id
        if event:
            body["payload"] = {"event": event}
        return server_frame(websocket.TEXT, json.dumps(body).encode())

    def test_acknowledges_every_envelope_and_prints_wanted_events(self):
        sock = FakeSocket(
            self.envelope("hello"),
            self.envelope(
                "events_api", {"type": "reaction_added", "reaction": "x"}, "1"
            ),
            self.envelope("events_api", {"type": "message", "text": "hi"}, "2"),
            self.envelope("disconnect", envelope_id=None),
            self.envelope("events_api", {"type": "reaction_added"}, "3"),
        )
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            arrived = listen.forward(websocket.WebSocket(sock), {"reaction_added"})
        self.assertTrue(arrived)
        self.assertEqual(
            [json.loads(line) for line in buf.getvalue().splitlines()],
            [{"event": {"type": "reaction_added", "reaction": "x"}}],
        )
        self.assertEqual(
            [json.loads(payload) for _, payload in client_frames(sock.sent)],
            [{"envelope_id": "1"}, {"envelope_id": "2"}],
        )

    def test_a_connection_closed_at_once_counts_as_nothing_arrived(self):
        sock = FakeSocket(server_frame(websocket.CLOSE, b""))
        self.assertFalse(listen.forward(websocket.WebSocket(sock), set()))

    def test_network_failures_are_retried_and_refusals_end_it(self):
        c = client.Client("/unused")
        c._token = "xapp-1-2"
        network = core.SlackError("network error calling apps.connections.open")
        with (
            mock.patch.object(client.Client, "call", side_effect=network),
            self.assertRaises(ConnectionError),
        ):
            listen.connection_url(c)
        refused = {"ok": False, "error": "invalid_auth"}
        with (
            mock.patch.object(client.Client, "call", return_value=refused),
            self.assertRaisesRegex(core.SlackError, "invalid_auth"),
        ):
            listen.connection_url(c)

    def test_opening_a_connection_is_not_a_write(self):
        self.assertTrue(core.READ_METHOD_RE.search("apps.connections.open"))

    def test_refuses_tokens_that_are_not_app_level(self):
        with (
            tempfile.TemporaryDirectory() as d,
            self.assertRaisesRegex(core.SlackError, "app-level token"),
        ):
            cli.run(["listen", "--token-file", token_file(d, "xoxb-1-2")])


if __name__ == "__main__":
    unittest.main()


class SkillTests(unittest.TestCase):
    def test_skill_names_real_commands_and_flags(self):
        text = (ROOT / "skills" / "slack" / "SKILL.md").read_text(encoding="utf-8")
        global_flags = {"--json", "--refresh", "--long", "--token-file", "--help"}
        options = {
            name: set(cli.build_parser(name)._option_string_actions)
            for name in registry.COMMANDS
        }
        mentioned = re.findall(r"\bslack ([a-z][a-z-]*)([^`\n]*)", text)
        self.assertTrue(mentioned)
        for name, rest in mentioned:
            if name == "help":
                continue
            self.assertIn(name, registry.COMMANDS, f"slack {name}")
            for flag in re.findall(r"(?<![\w-])--[a-z][a-z-]*", rest):
                self.assertIn(
                    flag, options[name] | global_flags, f"slack {name} {flag}"
                )
        every_flag = global_flags.union(*options.values())
        for flag in re.findall(r"(?<![\w-])--[a-z][a-z-]*", text):
            self.assertIn(flag, every_flag, flag)

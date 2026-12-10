import importlib.util
import os
import pathlib
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("slack", ROOT / "slack.py")
slack = importlib.util.module_from_spec(spec)
spec.loader.exec_module(slack)


def token_file(directory, token):
    path = os.path.join(directory, "token")
    with open(path, "w", encoding="utf-8") as f:
        f.write(token + "\n")
    return path


class TokenTests(unittest.TestCase):
    def test_kind_from_prefix(self):
        self.assertEqual(slack.token_kind("xoxp-1-2"), "user")
        self.assertEqual(slack.token_kind("xoxb-1-2"), "bot")
        self.assertEqual(slack.token_kind("xoxe.xoxp-1-2"), "user")
        self.assertEqual(slack.token_kind("xoxe.xoxb-1-2"), "bot")
        self.assertEqual(slack.token_kind("xapp-1-2"), "unknown")

    def test_file_precedence(self):
        with mock.patch.dict(os.environ, {"SLACK_TOKEN_FILE": "/env/token"}):
            self.assertEqual(slack.token_file_path("/flag/token"), "/flag/token")
            self.assertEqual(slack.token_file_path(), "/env/token")
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(slack.token_file_path(), slack.DEFAULT_TOKEN_FILE)

    def test_missing_file_names_the_fix(self):
        client = slack.Client("/nonexistent/token")
        with self.assertRaisesRegex(slack.SlackError, "SLACK_TOKEN_FILE"):
            client.token()

    def test_rejects_non_token(self):
        with tempfile.TemporaryDirectory() as d:
            client = slack.Client(token_file(d, "hunter2"))
            with self.assertRaisesRegex(slack.SlackError, "does not contain"):
                client.token()


class PreprocessTests(unittest.TestCase):
    def test_global_flags_anywhere(self):
        flags, rest = slack.preprocess(
            ["history", "--json", "#c", "--token-file", "/t", "--long"]
        )
        self.assertEqual(rest, ["history", "#c"])
        self.assertTrue(flags["json"])
        self.assertTrue(flags["long"])
        self.assertEqual(flags["token_file"], "/t")

    def test_token_file_equals_form(self):
        flags, _ = slack.preprocess(["whoami", "--token-file=/t"])
        self.assertEqual(flags["token_file"], "/t")

    def test_token_file_needs_a_path(self):
        with self.assertRaises(slack.UsageError):
            slack.preprocess(["whoami", "--token-file"])

    def test_stops_at_double_dash(self):
        flags, rest = slack.preprocess(["api", "m", "--", "--json"])
        self.assertFalse(flags["json"])
        self.assertEqual(rest, ["api", "m", "--", "--json"])


class BotTokenTests(unittest.TestCase):
    def test_user_only_commands_refuse_bot_tokens(self):
        with tempfile.TemporaryDirectory() as d:
            path = token_file(d, "xoxb-1-2")
            for argv in (["search", "x"], ["search-files", "x"], ["unreads"]):
                with (
                    self.subTest(argv=argv),
                    self.assertRaisesRegex(slack.SlackError, "needs a user token"),
                ):
                    slack.run(["--token-file", path, *argv])

    def test_help_marks_user_only_commands(self):
        for name in slack.USER_ONLY:
            self.assertIn("(user token)", slack.COMMANDS[name]["summary"])


class ConvTypesTests(unittest.TestCase):
    def ctx(self, scopes):
        ctx = slack.Ctx(token_file="/unused")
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
        client = slack.Client("/unused")
        client._token = "xoxb-1-2"
        msg = slack.format_api_error(
            "chat.postMessage",
            {"ok": False, "error": "missing_scope", "needed": "chat:write"},
            client,
        )
        self.assertIn("'chat:write'", msg)
        self.assertIn("bot token scopes", msg)


class PermalinkTests(unittest.TestCase):
    def test_reply_link(self):
        self.assertEqual(
            slack.parse_permalink(
                "https://x.slack.com/archives/C0123456789/p1700000000000200"
                "?thread_ts=1700000000.000100&cid=C0123456789"
            ),
            ("C0123456789", "1700000000.000200", "1700000000.000100"),
        )


if __name__ == "__main__":
    unittest.main()

import contextlib
import importlib.util
import io
import os
import pathlib
import re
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

    def test_source_precedence(self):
        env = {"SLACK_TOKEN": "xoxp-env", "SLACK_TOKEN_FILE": "/env/token"}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(slack.Client("/flag/token").token_source, "/flag/token")
            self.assertEqual(slack.Client().token_source, "$SLACK_TOKEN")
            self.assertEqual(slack.Client().token(), "xoxp-env")
        with mock.patch.dict(
            os.environ, {"SLACK_TOKEN_FILE": "/env/token"}, clear=True
        ):
            self.assertEqual(slack.Client().token_source, "/env/token")
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(slack.Client().token_source, slack.DEFAULT_TOKEN_FILE)

    def test_default_is_not_tool_specific(self):
        self.assertTrue(slack.DEFAULT_TOKEN_FILE.endswith("slack-cli/token"))

    def test_missing_file_names_the_fix(self):
        client = slack.Client("/nonexistent/token")
        with self.assertRaisesRegex(slack.SlackError, "slack login"):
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

    def listed(self, *argv):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            slack.run(["help", *argv])
        return {
            line.split()[0]
            for line in buf.getvalue().splitlines()
            if line.startswith("  ") and line.strip()
        }

    def test_help_hides_user_only_commands_for_bot_tokens(self):
        with tempfile.TemporaryDirectory() as d:
            listed = self.listed("--token-file", token_file(d, "xoxb-1-2"))
        self.assertTrue(listed.isdisjoint(slack.USER_ONLY))
        self.assertIn("history", listed)

    def test_help_lists_everything_otherwise(self):
        with tempfile.TemporaryDirectory() as d:
            for args in (
                ("--token-file", token_file(d, "xoxp-1-2")),
                ("--token-file", os.path.join(d, "missing")),
            ):
                with self.subTest(args=args):
                    self.assertTrue(set(slack.USER_ONLY) <= self.listed(*args))

    def test_command_help_still_explains_hidden_commands(self):
        with tempfile.TemporaryDirectory() as d:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                slack.run(["help", "search", "--token-file", token_file(d, "xoxb-1")])
        self.assertIn("(user token)", buf.getvalue())


class LoginTests(unittest.TestCase):
    def login(self, target, stdin="xoxb-1-2\n"):
        auth = {"ok": True, "user": "bot", "team": "Team"}
        with (
            mock.patch.object(slack.Client, "call", return_value=auth),
            mock.patch("sys.stdin", io.StringIO(stdin)),
            contextlib.redirect_stdout(io.StringIO()) as buf,
            mock.patch.dict(os.environ, {}, clear=True),
        ):
            slack.run(["login", "--token-file", target])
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
            with self.assertRaisesRegex(slack.SlackError, "symlink"):
                self.login(target)

    def test_rejects_input_that_is_not_a_token(self):
        with tempfile.TemporaryDirectory() as d:
            target = os.path.join(d, "token")
            with self.assertRaisesRegex(slack.SlackError, "not contain a Slack token"):
                self.login(target, stdin="hunter2\n")
            self.assertFalse(os.path.exists(target))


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


class SkillTests(unittest.TestCase):
    def test_skill_names_real_commands_and_flags(self):
        text = (ROOT / "skills" / "slack" / "SKILL.md").read_text(encoding="utf-8")
        global_flags = {"--json", "--refresh", "--long", "--token-file", "--help"}
        options = {
            name: set(slack.build_parser(name)._option_string_actions)
            for name in slack.COMMANDS
        }
        mentioned = re.findall(r"\bslack ([a-z][a-z-]*)([^`\n]*)", text)
        self.assertTrue(mentioned)
        for name, rest in mentioned:
            if name == "help":
                continue
            self.assertIn(name, slack.COMMANDS, f"slack {name}")
            for flag in re.findall(r"(?<![\w-])--[a-z][a-z-]*", rest):
                self.assertIn(
                    flag, options[name] | global_flags, f"slack {name} {flag}"
                )
        every_flag = global_flags.union(*options.values())
        for flag in re.findall(r"(?<![\w-])--[a-z][a-z-]*", text):
            self.assertIn(flag, every_flag, flag)

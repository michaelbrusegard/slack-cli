---
name: slack
description: Read, search, summarize, draft, and send Slack messages with the `slack` CLI. Use whenever the user mentions Slack or pastes a Slack permalink, or asks about a channel, thread, DM, group DM, unreads, alerts, a bot message, a file or screenshot, a canvas, a Slack List, a reaction, a mention, a past discussion or decision, or posting, replying, scheduling, editing, or uploading to Slack.
---

# Slack

The `slack` command is on `PATH` and already has a token. The commands below
cover most work as written. For any other command or flag, run
`slack help <command>` first rather than guessing.

When it matters whose account you act as, run `slack whoami`. It shows the
account and whether the token is a user token or a bot token. With a bot token
you post as the bot, see only conversations the bot is in, and `slack help`
leaves out the commands that need a user token.

Most used:

```text
slack thread <permalink>                 whole thread, even from a reply link
slack history <#chan|@user> --since 1d   oldest first; --limit N, --all, --replies, --until
slack search '<query>' [--count N]       newest first; in:#chan from:@user after:YYYY-MM-DD ...
slack search '<question>' --sort score --context   relevance ranking, with nearby messages
slack unreads [--channel C] [--limit N]
slack file <F-ID|permalink>              text prints; other files save to a path
slack user <name|email>                  prints the <@U...> mention to use
slack send <dest> --file F --dry-run     then the same without --dry-run
slack send --thread <permalink> --file F --dry-run   reply in that message's thread
slack react <permalink> <emoji-name>     --remove takes it back
```

## Reading

- Output is one message per line: `[ts time] author: text [markers]  <permalink>`.
  `⏎` is a line break. `--long` prints multi-line bodies.
- Add `--json` to any read command for normalized JSON (rendered `text`,
  `author`, `files`, `reactions`, `reply_count`, `permalink`). Prefer it over
  parsing text. The rows sit under a named key: `.messages` for `history` and
  `thread`, `.matches` for `search`, `.conversations` for `unreads`.
- Bot and alert content from blocks and attachments is already in `text`.
  Files show as `[file F… "name" mimetype url]`; fetch one with
  `slack file <F-ID>` and read the saved path for images. Canvases:
  `slack canvas read <ID>`. Lists: `slack list read <ID>`.
- A reply permalink (`?thread_ts=`) opens the whole thread, and `»` (JSON
  `"linked": true`) marks the message the link pointed at. Read the thread
  before you summarize a message that has replies.
- Names resolve fuzzily and case-insensitively. When a name is ambiguous, the
  CLI lists the candidates; pick one by ID.
- `slack unreads` omits unread thread replies, since Slack has no public API
  for them. `--mark` marks conversations read for the account.
- For anything without a command, use `slack api <method> key=value ...`. It
  prints the JSON response and can also write. Reach Slack only through the
  CLI: it holds the token, and you never need to read it.
- On `missing_scope`, report the scope the error names. The Slack app needs
  that scope added and the app reinstalled; there is no workaround from the
  CLI.

When summarizing:

1. Narrow the channel, people, and time window before broad searches.
2. Separate decisions, proposals, open questions, and your own inference.
3. Include permalinks for claims the user may want to check.
4. Leave out unrelated private messages and secrets.

## Writing

Writes are `send`, `schedule`, `edit`, `delete`, `react`, `upload`,
`create-channel`, `open`, `invite`, canvas and list writes, `unreads --mark`,
and write methods through `slack api`. Your own instructions decide when you
may write and how you sign or attribute a message; follow them. This skill
covers how to write well once you may.

- Use Slack mrkdwn: `*bold*`, `_italic_`, backticks, `> quote`,
  `<url|label>`. Markdown `**bold**`, headings and `[label](url)` do not
  render.
- To notify someone, use `<@USERID>` from `slack user <name>`; a plain
  `@name` notifies nobody. `@here`, `@channel`, `@everyone` and usergroup
  mentions notify many people; the CLI refuses the first three without
  `--allow-broadcast`.
- Reply in the thread when responding to an existing message:
  `--thread <permalink>`, where a reply link posts into its parent thread.
  `--broadcast` also posts the reply to the channel.
- Write multi-line messages to a file and pass `--file`, which avoids quoting
  accidents.
- Run the command with `--dry-run` first. It sends nothing and prints the
  destination, thread, resolved mentions, warnings, and the exact payload.
  When they are right, run the same command without `--dry-run`.
- After sending, report the permalink the CLI prints.
- If the destination, thread, or content is ambiguous, show the draft and
  resolve the ambiguity before sending.

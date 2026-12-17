# slack-cli

A command-line client for the Slack Web API, built for people and coding
agents. It reads channels, DMs, threads, files, canvases and Lists, searches,
and sends, schedules, edits and reacts. Every write supports `--dry-run`.

It needs Python 3.11 or newer and nothing beyond the standard library.

```text
slack thread <permalink>                  whole thread, even from a reply link
slack history '#general' --since 1d       oldest first; --all, --replies, --until
slack search 'from:@alice deploy'         Slack search operators (user token)
slack user alice                          profile and the <@U…> mention to use
slack send '#general' --file msg.txt --dry-run
```

Run `slack help` for every command and `slack help <command>` for its flags.
Add `--json` to any read command for structured output.

## Get started

1. Install it. See [Install](#install) for every option; the shortest are:

   ```sh
   uv tool install slack-agent-cli
   nix profile install github:michaelbrusegard/slack-cli
   ```

2. Create a Slack app: in [Slack's app settings](https://api.slack.com/apps),
   choose *Create New App → From a manifest* and paste the output of
   `slack manifest user` or `slack manifest bot`. Install the app to your
   workspace and copy the token it shows.
3. Run `slack login` and paste the token. It checks the token with Slack and
   saves it to `~/.config/slack-cli/token`, readable only by you.
4. Run `slack whoami`.

## Token

The CLI uses the first token it finds in:

1. `--token-file PATH`
2. `$SLACK_TOKEN`, the token itself, for CI and containers
3. `$SLACK_TOKEN_FILE`, a path, for secret managers that write a file
4. `$XDG_CONFIG_HOME/slack-cli/token` (`~/.config/slack-cli/token`), which
   `slack login` writes

`slack whoami` shows where the token came from, the account, whether it is a
user or bot token, its scopes, and the scopes from the matching example
manifest that it lacks.

## Install

The `slack` command needs Python 3.11 or newer. On PyPI the package is
`slack-agent-cli`, because `slack-cli` belongs to another project.

- **uv or pipx**: `uv tool install slack-agent-cli` or
  `pipx install slack-agent-cli`, and `uv tool upgrade slack-agent-cli` or
  `pipx upgrade slack-agent-cli` later. To try it without installing:
  `uvx --from slack-agent-cli slack help`.
- **One file**: every
  [release](https://github.com/michaelbrusegard/slack-cli/releases/latest) has
  `slack.pyz`, the whole CLI as one executable file:

  ```sh
  curl -Lo ~/.local/bin/slack https://github.com/michaelbrusegard/slack-cli/releases/latest/download/slack.pyz
  chmod +x ~/.local/bin/slack
  ```

- **Nix**: `nix run github:michaelbrusegard/slack-cli -- help` to try it,
  `nix profile install github:michaelbrusegard/slack-cli` to install it, or
  the flake input below.

Slack's own developer CLI and the Slack desktop app on Linux also install a
command named `slack`. If you have either, the first one on your `PATH` wins;
install this one to a directory earlier on `PATH`, or invoke it with
`python3 -m slack_cli`.

### Nix flake

Add the flake as an input:

```nix
inputs.slack-cli = {
  url = "github:michaelbrusegard/slack-cli";
  inputs.nixpkgs.follows = "nixpkgs";
};
```

and install `inputs.slack-cli.packages.${system}.default`. If a secret manager
such as sops-nix or agenix writes the token to a file, point the package at it.
The path is then the default for every program that runs `slack`, including
agents started outside your shell:

```nix
home.packages = [
  (inputs.slack-cli.packages.${pkgs.stdenv.hostPlatform.system}.default.override {
    tokenFile = config.sops.secrets.slack-token.path;
  })
];
```

## Agent skill

[`skills/slack/SKILL.md`](https://github.com/michaelbrusegard/slack-cli/blob/main/skills/slack/SKILL.md) teaches a coding agent to use
the CLI: which commands to reach for, how to read threads, files and canvases,
and how to write Slack mrkdwn with a dry run first. Copy or link the
`skills/slack` folder into your agent's skills folder, such as
`~/.claude/skills/slack` for Claude Code or `~/.agents/skills/slack` for Codex,
Pi and OpenCode. The Nix package ships it at `share/slack-cli/skills/slack`.

The skill leaves policy to you. Say in your agent's own instructions when it
may send, react or mark messages read, and how it should sign what it posts.

## User or bot token

Create a Slack app from one of the example manifests, which `slack manifest`
prints:

- `slack manifest user` issues a user token (`xoxp-`). The CLI acts
  as you, and every command works.
- `slack manifest bot` issues a bot token (`xoxb-`) and turns on
  Socket Mode. The CLI posts as the bot and sees the conversations the bot is
  in.

These commands need a user token. With a bot token, `slack help` leaves them
out, and running one says why:

| Command        | Reason                                                                                                   |
| -------------- | -------------------------------------------------------------------------------------------------------- |
| `search`       | `search.messages` takes user tokens only; `assistant.search.context` needs an event's `action_token` with a bot token |
| `search-files` | `search.files` takes user tokens only                                                                    |
| `unreads`      | a bot has no read state for Slack to track                                                               |

Every other command works with a bot token that has the scopes it needs. The
bot manifest covers reading public and private channels and DMs, posting,
reactions and user lookup. The other commands need more scopes:

| Command                | Bot scopes                            |
| ---------------------- | ------------------------------------- |
| `file`                 | `files:read`                          |
| `upload`               | `files:write`                         |
| `pins`                 | `pins:read`                           |
| `bookmarks`            | `bookmarks:read`                      |
| `emoji`                | `emoji:read`                          |
| `usergroups`           | `usergroups:read`                     |
| `canvas`               | `canvases:read`, `canvases:write`     |
| `list`                 | `lists:read`, `lists:write`           |
| group DMs              | `mpim:read`, `mpim:history`           |
| `create-channel`, `invite` | `channels:manage`, `groups:write` |

## Events

`slack listen` prints each event the app is subscribed to as one line of JSON,
as it happens, so a script can act on reactions, mentions or messages. Each line
is Slack's event callback: the event is under `.event`, and its `event_id` stays
the same when Slack sends an event again.

```sh
slack listen --events reaction_added --token-file ~/.config/slack-cli/app-token |
  while read -r event; do printf '%s\n' "$event" | jq -r .event.reaction; done
```

It connects through Socket Mode, which the bot manifest turns on, and that takes
the app's app-level token (`xapp-`) rather than its bot or user token. Make one
in the app's settings under *Basic Information → App-Level Tokens*, with the
`connections:write` scope, and pass it with `--token-file` or
`$SLACK_TOKEN_FILE`. The bot manifest subscribes to mentions, messages and
reactions; `--events` keeps only the types you name. The command connects again
whenever Slack closes the connection, which Slack does every few hours, and
waits and tries again while the network is down. Only a token Slack refuses
ends it.

## Development

```sh
nix develop                               # Python 3.11, the formatters, src/ on PYTHONPATH
python3 -m slack_cli help                 # run the CLI from the checkout
python3 -m unittest discover -s tests     # unit tests
nix flake check                           # package and tests on Python 3.11 and current, release assets, formatting, linters
nix fmt
```

Releases are automatic: every push to `main` that carries a `feat` or `fix`
commit publishes a new version to GitHub and PyPI. See [AGENTS.md](https://github.com/michaelbrusegard/slack-cli/blob/main/AGENTS.md).

## License

[MIT](https://github.com/michaelbrusegard/slack-cli/blob/main/LICENSE)

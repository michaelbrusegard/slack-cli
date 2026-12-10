# slack-cli

A command-line client for the Slack Web API, built for people and coding
agents. It reads channels, DMs, threads, files, canvases and Lists, searches,
and sends, schedules, edits and reacts. Every write supports `--dry-run`.

It is a single Python file with no dependencies beyond the standard library.

```text
slack thread <permalink>                  whole thread, even from a reply link
slack history '#general' --since 1d       oldest first; --all, --replies, --until
slack search 'from:@alice deploy'         Slack search operators (user token)
slack user alice                          profile and the <@U…> mention to use
slack send '#general' --file msg.txt --dry-run
```

Run `slack help` for every command and `slack help <command>` for its flags.
Add `--json` to any read command for structured output.

## Install

With Nix, add the flake as an input:

```nix
inputs.slack-cli = {
  url = "github:michaelbrusegard/slack-cli";
  inputs.nixpkgs.follows = "nixpkgs";
};
```

and install `inputs.slack-cli.packages.${system}.default`.

Without Nix, download `slack.py` from the
[latest release](https://github.com/michaelbrusegard/slack-cli/releases/latest)
and run it with `python3 -I slack.py` (Python 3.11 or newer).

## Token

The CLI reads a Slack token from the first of:

1. `--token-file PATH`
2. `$SLACK_TOKEN_FILE`
3. `$XDG_CONFIG_HOME/sops-nix/secrets/keys/slack-token`, which defaults to
   `~/.config/sops-nix/secrets/keys/slack-token`

Programs started outside your shell may not see `$SLACK_TOKEN_FILE`. The Nix
package can carry the path instead:

```nix
inputs.slack-cli.packages.${system}.default.override {
  tokenFile = config.sops.secrets.slack-token.path;
}
```

`slack whoami` shows the account, whether the token is a user or bot token, its
scopes, and the scopes from the matching example manifest that it lacks.

## User or bot token

Create a Slack app from one of the manifests in [`manifests/`](manifests):

- [`user.json`](manifests/user.json) issues a user token (`xoxp-`). The CLI acts
  as you, and every command works.
- [`bot.json`](manifests/bot.json) issues a bot token (`xoxb-`) and turns on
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

## Development

```sh
nix develop        # Python 3.11 and the formatters
nix flake check    # package, unit tests, formatting and linters
nix fmt
```

Releases are automatic: every push to `main` that carries a `feat` or `fix`
commit publishes a new version. See [AGENTS.md](AGENTS.md).

## License

[MIT](LICENSE)

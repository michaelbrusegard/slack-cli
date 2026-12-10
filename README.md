# slack-cli

A Slack Web API CLI for people and coding agents. One Python file, standard
library only. It reads, searches and summarizes conversations, threads, files,
canvases and Lists, and it sends, schedules, edits and reacts, with `--dry-run`
on every write.

```text
slack thread <permalink>                 whole thread, even from a reply link
slack history '#chan' --since 1d         oldest first; --all, --replies, --until
slack search '<query>'                   Slack search operators work (user token)
slack send '#chan' --file msg.txt --dry-run
```

`slack help` lists every command; `slack help <command>` shows its flags.

## Install

As a flake input:

```nix
inputs.slack-cli = {
  url = "github:michaelbrusegard/slack-cli";
  inputs.nixpkgs.follows = "nixpkgs";
};

# then
environment.systemPackages = [ inputs.slack-cli.packages.${system}.default ];
```

Without Nix, run `python3 -I slack.py` with Python 3.11 or newer.

## Token

The CLI reads a Slack token from the first of:

1. `--token-file PATH`
2. `$SLACK_TOKEN_FILE`
3. `~/.config/sops-nix/secrets/keys/slack-token` (under `$XDG_CONFIG_HOME`)

To bake a path into the package, for apps that do not inherit your shell's
environment:

```nix
inputs.slack-cli.packages.${system}.default.override {
  tokenFile = config.sops.secrets.slack-token.path;
}
```

`slack whoami` shows the account, whether the token is a user (`xoxp-`) or bot
(`xoxb-`) token, its scopes, and any scopes from the matching example manifest
the token lacks.

## User or bot token

Create a Slack app from one of the manifests in [`manifests/`](manifests):

- [`user.json`](manifests/user.json) gives a user token. The CLI acts as you
  and every command works.
- [`bot.json`](manifests/bot.json) gives a bot token with Socket Mode on. The CLI
  posts as the bot and sees only conversations the bot is in.

With a bot token, these commands refuse to run and say why:

| Command | Why |
| --- | --- |
| `search` | `search.messages` takes user tokens only; `assistant.search.context` needs an `action_token` from an event when called with a bot token |
| `search-files` | `search.files` takes user tokens only |
| `unreads` | a bot has no read state for Slack to track |

Every other command works with a bot token that has the scopes it needs. The
bot manifest covers reading channels, private channels and DMs, posting,
reactions and user lookup. Add scopes for the rest: `files:read` for `file`,
`files:write` for `upload`, `pins:read`, `bookmarks:read`, `emoji:read`,
`usergroups:read`, `canvases:read`/`canvases:write`, `lists:read`/`lists:write`,
and `mpim:read`/`mpim:history` for group DMs.

## Development

```sh
nix build          # builds and runs the smoke tests
nix flake check    # package plus formatting and ruff
nix fmt
```

## License

MIT

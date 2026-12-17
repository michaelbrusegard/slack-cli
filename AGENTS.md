# AGENTS.md

`slack` is a Slack Web API CLI used by people and coding agents: the Python
package `slack_cli` in `src/`, on the Python 3.11+ standard library. Users see
it through `slack help`, the README, and the example app manifests that
`slack manifest` prints. It installs from PyPI as `slack-agent-cli`, as the
`slack.pyz` zipapp attached to each release, or as a Nix package.

## Layout

Modules in `src/slack_cli/` import only from the ones listed before them:

- `core.py`: constants, `SlackError`, `UsageError`, output helpers.
- `client.py`: token sources, `Client` (HTTP, retries, dry-run), API errors.
- `websocket.py`: the WebSocket client `slack listen` uses for Socket Mode.
- `context.py`: `Ctx`, the cache, name resolution, time and permalink parsing,
  shared write and file helpers.
- `render.py`: turns messages into text and JSON.
- `registry.py`: the command table, `command()`, `USER_ONLY`, shared flags.
- `commands/`: one module per group of commands.
- `cli.py`: the `slack help` overview, global flags, `run` and `main`.

A command is a `cmd_<name>(ctx, a)` function in its `commands/` module,
decorated with `@command(name, summary, usage, args=<name>_args)`, where
`<name>_args(p)` adds its flags. Keep the three together, and add the command
to `GROUPS` in `cli.py` so `slack help` lists it.

The manifests live in `src/slack_cli/manifests/` and are read through
`importlib.resources`, so they work from a wheel and a zipapp. Tests live in
`tests/`.

## Constraints

- No runtime dependencies: the zipapp and `uv tool install` rely on Python
  alone.
- Write help text and messages for any user. Rules about when an agent may
  write to Slack, how it signs messages, or who it acts for belong in that
  agent's own instructions; the CLI enforces only what is true for every user,
  such as refusing `@here` without `--allow-broadcast`.
- Keep the token out of output, logs, caches and error messages. `slack login`
  writes it to one file with mode 0600, and requests carry it only to Slack
  hosts.
- Read tokens through the documented sources only (`--token-file`,
  `$SLACK_TOKEN`, `$SLACK_TOKEN_FILE`, `~/.config/slack-cli/token`), so the CLI
  works the same for every user and secret manager.
- Python has no comments; a docstring states a reason the code cannot show.
- `skills/slack/SKILL.md` is the agent skill that ships with the CLI. Update it
  when a command or flag it names changes; a unit test fails when it names one
  that does not exist. Like the help text, it leaves write policy to the
  agent's own instructions.

## User and bot tokens

The token is a user token (`xoxp-`) or a bot token (`xoxb-`); `slack listen` alone
takes the app's app-level token (`xapp-`), which Socket Mode needs. When a command
gains a Slack method, look up that method's accepted token types in Slack's
reference. If a bot token cannot do the command's job, add the command to
`USER_ONLY` with the reason and update the table in the README. The change is
done when every method the command calls is accounted for.

## Checks

```sh
nix flake check   # package and unit tests on current Python and 3.11, the release assets, formatting, ruff, actionlint
nix fmt           # fix formatting
```

In `nix develop`, `python3 -m slack_cli` runs the checkout and
`python3 -m unittest discover -s tests` runs the tests.

`nix flake check` must pass before work is done. Reading from Slack with a real
token is the only way to see a change against the live API; use read commands
and `--dry-run` for writes unless a human asked for the write.

## Releases

Pushing to `main` releases. `.github/workflows/release.yaml` runs CI, then
semantic-release reads the Conventional Commits since the last tag, sets
`version` in `pyproject.toml`, builds `.#dist` (the wheel and `slack.pyz`),
commits the version as `chore(release): X.Y.Z`, tags `vX.Y.Z`, and publishes a
GitHub release with those assets. A second job uploads the wheel and source
archive to PyPI as `slack-agent-cli` through PyPI trusted publishing; running
the Release workflow by hand retries that upload for the latest tag. The CLI and `package.nix` read the version
from the package metadata; leave it to the release.

Push only when asked.

## Commits

Conventional Commits; the type decides the release:

- `feat` → minor, `fix` and `perf` → patch, `!` or `BREAKING CHANGE:` → major.
- `refactor`, `test`, `docs`, `ci`, `build`, `chore` → no release.

Subject in the imperative, lowercase, no period. Add a body when the reason is
not obvious from the subject.

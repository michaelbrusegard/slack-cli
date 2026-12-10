# AGENTS.md

`slack` is a Slack Web API CLI used by people and coding agents. It is one
file, `slack.py`, on the Python 3.11+ standard library, packaged as a Nix
flake. Users see it through `slack help`, the README, and the example app
manifests in `manifests/`.

## Constraints

- Keep the CLI in `slack.py` with no third-party imports, runnable as
  `python3 -I slack.py` without Nix. Tests live in `tests/`.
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

The token is a user token (`xoxp-`) or a bot token (`xoxb-`). When a command
gains a Slack method, look up that method's accepted token types in Slack's
reference. If a bot token cannot do the command's job, add the command to
`USER_ONLY` with the reason and update the table in the README. The change is
done when every method the command calls is accounted for.

## Checks

```sh
nix flake check   # package with smoke tests, unit tests on Python 3.11, formatting, ruff, actionlint
nix fmt           # fix formatting
```

`nix flake check` must pass before work is done. Reading from Slack with a real
token is the only way to see a change against the live API; use read commands
and `--dry-run` for writes unless a human asked for the write.

## Releases

Pushing to `main` releases. `.github/workflows/release.yaml` runs CI, then
semantic-release reads the Conventional Commits since the last tag, sets
`VERSION` in `slack.py` and `version` in `package.nix`, commits that as
`chore(release): X.Y.Z`, tags `vX.Y.Z`, and publishes a GitHub release with
`slack.py` attached. Leave both version fields to the release.

Push only when asked.

## Commits

Conventional Commits; the type decides the release:

- `feat` → minor, `fix` and `perf` → patch, `!` or `BREAKING CHANGE:` → major.
- `refactor`, `test`, `docs`, `ci`, `build`, `chore` → no release.
- `chore(deps)` is Renovate's.

Subject in the imperative, lowercase, no period. Add a body when the reason is
not obvious from the subject.

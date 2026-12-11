USER_ONLY = {
    "search": "Slack's search.messages only accepts user tokens, and "
    "assistant.search.context needs an action_token from an event with a bot token",
    "search-files": "Slack's search.files only accepts user tokens",
    "unreads": "a bot has no read state for Slack to track",
}


COMMANDS = {}


def command(name, summary, usage, aliases=(), args=None):
    if name in USER_ONLY:
        summary += " (user token)"

    def deco(fn):
        COMMANDS[name] = {
            "fn": fn,
            "summary": summary,
            "usage": usage,
            "aliases": aliases,
            "args": args,
        }
        for al in aliases:
            COMMANDS[al] = {
                "fn": fn,
                "summary": summary,
                "usage": usage,
                "alias_of": name,
                "args": args,
            }
        return fn

    return deco


def add_dry(p):
    p.add_argument("--dry-run", action="store_true")


def add_send_opts(p):
    p.add_argument("dest", nargs="?")
    p.add_argument("text", nargs="*")
    p.add_argument("--file", "-f")
    p.add_argument("--thread", "-t")
    p.add_argument("--broadcast", action="store_true")
    p.add_argument("--allow-broadcast", action="store_true")
    p.add_argument("--no-unfurl", action="store_true")
    add_dry(p)

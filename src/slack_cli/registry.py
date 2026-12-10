USER_ONLY = {
    "search": "Slack's search.messages only accepts user tokens, and "
    "assistant.search.context needs an action_token from an event with a bot token",
    "search-files": "Slack's search.files only accepts user tokens",
    "unreads": "a bot has no read state for Slack to track",
}


COMMANDS = {}


def command(name, summary, usage, aliases=()):
    if name in USER_ONLY:
        summary += " (user token)"

    def deco(fn):
        COMMANDS[name] = {
            "fn": fn,
            "summary": summary,
            "usage": usage,
            "aliases": aliases,
        }
        for al in aliases:
            COMMANDS[al] = {
                "fn": fn,
                "summary": summary,
                "usage": usage,
                "alias_of": name,
            }
        return fn

    return deco

"""Summarize the AI-use preferences in a robots.txt file, one answer per class of use.

Like crawlers.py, this file is mirrored into geo-seo-site-verify. Edit the kit file, then run
``python scripts/sync_shared_modules.py``.

Sources, read on 2026-12-29:

- Content-Usage vocabulary: draft-ietf-aipref-vocab-09 (2026-12-14). Its data model is not yet
  working group consensus.
- Content-Usage in robots.txt: draft-ietf-aipref-attach-05 (2026-08-19).
- Content-Signal: https://developers.cloudflare.com/bots/additional-configurations/managed-robots-txt/
  That page shows no path form. A leading path is read here as it is for Content-Usage.
- The shared training token: the vendor pages listed for it in crawlers.py. A group that names a
  crawler takes priority over it for that crawler.

A preference says how content may be used after it was fetched. It does not block a crawler, and
these sources leave it to each vendor whether to follow it.
"""

from collections.abc import Callable
import re

from .crawlers import CRAWLER_REGISTRY, SHARED_TRAINING_TOKEN

# Class of use -> its label in (Content-Signal, Content-Usage).
AI_USES = {
    "search": ("search", "search"),
    "ai_use": ("ai-input", "ai-use"),
    "training": ("ai-train", "train-ai"),
}
SIGNAL_VALUES = {"yes": "allow", "no": "disallow"}
USAGE_VALUES = {"y": "allow", "n": "disallow"}
REGISTRY_TOKENS = {
    token.lower(): token
    for spec in CRAWLER_REGISTRY
    for token in (*spec.aliases, *spec.robots_tokens, spec.name)
    if token != SHARED_TRAINING_TOKEN
}

# RFC 9651 dictionary members, matched one at a time from a fixed position.
_KEY = r"[a-z*][a-z0-9_.*-]*"
_ITEM = (
    r"(?:[A-Za-z*][!#$%&'*+.^_`|~0-9A-Za-z:/-]*"
    r'|%?"(?:[^"\\]|\\["\\])*"'
    r"|@?-?[0-9]+(?:\.[0-9]+)?|:[A-Za-z0-9+/=]*:|\?[01]"
    r'|\((?:[^()"]|"(?:[^"\\]|\\["\\])*")*\))'
)
_MEMBER = re.compile(
    rf"(?P<key>{_KEY})(?:=(?P<value>{_ITEM}))?(?:;[ ]*{_KEY}(?:={_ITEM})?)*[ \t]*(?P<comma>,?)[ \t]*"
)

Statement = tuple[str, str, dict[str, str]]


def _usage_members(text: str) -> dict[str, str]:
    """Parse a Content-Usage value. A syntax error makes the whole value unknown."""
    members: dict[str, str] = {}
    pos = 0
    more = bool(text)
    while more:
        member = _MEMBER.match(text, pos)
        if not member:
            return {}
        members[member["key"]] = member["value"] or ""
        pos = member.end()
        more = bool(member["comma"])
        if not more and pos < len(text):
            return {}
    return members


def _signal_members(text: str) -> dict[str, str]:
    pairs = (part.partition("=") for part in text.lower().split(","))
    return {key.strip(): value.strip() for key, _, value in pairs}


def _preference(line: str, value: str) -> Statement:
    """Return (source, path pattern, {class of use: allow or disallow}) for one line."""
    path = "/"
    if value.startswith("/"):
        path, *rest = value.split(None, 1)
        value = "".join(rest)
    usage = line == "content-usage"
    members = _usage_members(value) if usage else _signal_members(value)
    values = USAGE_VALUES if usage else SIGNAL_VALUES
    found = {use: values.get(members.get(labels[usage], "")) for use, labels in AI_USES.items()}
    return line, path, {use: said for use, said in found.items() if said}


def read_robots_preferences(body: str) -> dict[str, list[list[Statement]]]:
    """Map every lower-case user agent in the file to the preference lines of each of its groups.

    Agents of one group share one list. Agents without preferences stay in the result, because a
    crawler that has its own group does not use the ``*`` group. Lines before the first group
    belong to nobody.
    """
    named: dict[str, list[list[Statement]]] = {}
    group: list[Statement] = []
    closed = True
    shared = False
    for raw in body.removeprefix("\ufeff").splitlines():
        line, sep, value = raw.partition("#")[0].partition(":")
        line, value = line.strip().lower(), value.strip()
        if not sep:
            continue
        if line == "user-agent" and value:
            if closed:
                group, closed, shared = [], False, False
            groups = named.setdefault(value.lower(), [])
            if not groups or groups[-1] is not group:
                groups.append(group)
            shared = shared or value.lower() == SHARED_TRAINING_TOKEN
        elif line in ("content-signal", "content-usage"):
            closed = True
            statement = _preference(line, value)
            if statement[2]:
                group.append(statement)
        elif line in ("allow", "disallow"):
            closed = True
            if value and shared:
                group.append((SHARED_TRAINING_TOKEN, value, {"training": line}))
    return named


def _strictest(said: set[str]) -> str:
    return "disallow" if "disallow" in said else "allow" if said else "unknown"


def _answers(
    groups: list[list[Statement]], rank: Callable[[str], int], sources: tuple[str, ...]
) -> dict[str, dict[str, str]]:
    """Return {class of use: {source: answer}} for one path."""
    result: dict[str, dict[str, str]] = {use: {} for use in AI_USES}
    for source in sources:
        matched = [
            (rank(path), uses) for group in groups for name, path, uses in group if name == source
        ]
        for use in AI_USES:
            # For Content-Usage the longest path decides alone, even when it leaves a use out. A
            # Content-Signal path only replaces the uses that it names.
            top = max(
                (length for length, uses in matched if source == "content-usage" or use in uses),
                default=-1,
            )
            said = {uses[use] for length, uses in matched if length == top >= 0 and use in uses}
            if said:
                # Allow wins a tie between Allow and Disallow; between preferences, disallow wins.
                tie = source == SHARED_TRAINING_TOKEN and "allow" in said
                result[use][source] = "allow" if tie else _strictest(said)
    return result


def summarize_ai_preferences(
    named: dict[str, list[list[Statement]]],
    rank: Callable[[str], int],
    crawlable: Callable[[str], bool],
) -> dict[str, dict]:
    """Give one answer per class of AI use for one path. Empty when the file states nothing.

    ``rank`` returns the encoded length of a path pattern that matches the path, else -1.
    ``crawlable`` tells whether robots.txt lets a user agent fetch the path. Preferences do not
    apply to a path that may not be fetched, so the answer is then ``not_crawlable``.
    ``default`` holds for crawlers without their own group. ``exceptions`` lists the registry
    crawlers whose own group gives another answer.
    """
    if not any(group for groups in named.values() for group in groups):
        return {}
    lines = ("content-signal", "content-usage")
    default = _answers(named.get("*", []), rank, lines)
    shared = _answers(named.get(SHARED_TRAINING_TOKEN, []), rank, (SHARED_TRAINING_TOKEN,))
    default["training"].update(shared["training"])
    open_by_default = crawlable("*")
    summary: dict[str, dict] = {
        use: {
            "default": _strictest(set(stated.values())) if open_by_default else "not_crawlable",
            "stated_by": stated,
            "exceptions": {},
        }
        for use, stated in default.items()
    }
    seen: dict[tuple[int, ...], dict[str, dict[str, str]]] = {}
    for agent, token in REGISTRY_TOKENS.items():
        if agent not in named:
            continue
        key = tuple(map(id, named[agent]))
        if key not in seen:
            seen[key] = _answers(named[agent], rank, lines)
        allowed = crawlable(token)
        for use, row in summary.items():
            answer = _strictest(set(seen[key][use].values())) if allowed else "not_crawlable"
            if answer != row["default"]:
                row["exceptions"][token] = answer
    return summary

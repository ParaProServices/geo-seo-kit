"""Shared stdlib HTML5 and JSON-LD extraction primitives for bounded MCP analyzers."""

from html.parser import HTMLParser
import json
import re

HTML_VOID_TAGS = frozenset(
    "area base br col embed hr img input link meta param source track wbr".split()
)

HTML_P_CLOSERS = frozenset(
    "address article aside blockquote details div dl dt dd fieldset figcaption figure footer form "
    "h1 h2 h3 h4 h5 h6 header hgroup hr li main menu nav ol p pre section table ul".split()
)

HTML_IMPLIED_CLOSERS: dict[str, tuple[frozenset[str], frozenset[str]]] = {
    "li": (frozenset({"li"}), frozenset({"ul", "ol", "menu", "template"})),
    "dt": (frozenset({"dt", "dd"}), frozenset({"dl", "template"})),
    "dd": (frozenset({"dt", "dd"}), frozenset({"dl", "template"})),
    "td": (frozenset({"td", "th"}), frozenset({"tr", "table", "template"})),
    "th": (frozenset({"td", "th"}), frozenset({"tr", "table", "template"})),
    "tr": (frozenset({"tr", "td", "th"}), frozenset({"table", "template"})),
    "option": (frozenset({"option"}), frozenset({"select", "optgroup", "template"})),
}

HTML_P_BOUNDARIES = frozenset({"table", "td", "th", "caption", "template", "svg"})
HTML_EXPLICIT_HIDDEN_RE = re.compile(
    r"display\s*:\s*none|visibility\s*:\s*hidden", re.I
)
SCHEMA_ORG_CONTEXT_URIS = frozenset({"https://schema.org", "http://schema.org"})


def is_explicitly_hidden(attrs: dict[str, str]) -> bool:
    """Return True when HTML attributes hide an element from visible rendering."""
    return (
        "hidden" in attrs
        or attrs.get("aria-hidden", "").lower() == "true"
        or bool(HTML_EXPLICIT_HIDDEN_RE.search(attrs.get("style", "")))
    )


def is_jsonld_script_type(raw_type: str | None) -> bool:
    """Return True for application/ld+json script types, ignoring media parameters."""
    media = (raw_type or "").split(";", 1)[0].strip().lower()
    return media == "application/ld+json"


def is_schema_org_context(ctx) -> bool:
    """Return True when a JSON-LD @context declares Schema.org (string, list, or @vocab)."""
    items = ctx if isinstance(ctx, list) else ([] if ctx is None else [ctx])
    return any(
        (isinstance(c, str) and c.strip().rstrip("/") in SCHEMA_ORG_CONTEXT_URIS)
        or (
            isinstance(c, dict)
            and str(c.get("@vocab", "")).strip().rstrip("/") in SCHEMA_ORG_CONTEXT_URIS
        )
        for c in items
    )


def _reject_jsonld_constant(_):
    raise ValueError("Invalid JSON number")


def _unique_jsonld_pairs(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Repeated JSON key")
    return obj


def decode_jsonld_strict(
    raw: str,
    *,
    object_pairs_hook=_unique_jsonld_pairs,
    parse_constant=_reject_jsonld_constant,
):
    """Parse JSON-LD strictly, rejecting duplicate object keys and NaN/Infinity."""
    return json.loads(
        raw,
        object_pairs_hook=object_pairs_hook,
        parse_constant=parse_constant,
    )


def find_implied_close_index(
    stack: list[tuple], targets: frozenset[str], boundaries: frozenset[str]
) -> int | None:
    """Locate the nearest open stack index closed implicitly by an incoming tag."""
    for i in range(len(stack) - 1, -1, -1):
        entry = stack[i]
        open_tag = entry[0]
        if open_tag in targets:
            return i
        if open_tag in boundaries:
            return None
        # Never pop across an element that introduces hidden state (e.g. <section hidden>).
        if len(entry) > 1 and bool(entry[1]) and (i == 0 or not bool(stack[i - 1][1])):
            return None
    return None


class JsonLdHtmlParser(HTMLParser):
    """Base stdlib HTMLParser with template-aware buffered JSON-LD extraction and implied closes."""

    def __init__(self):
        super().__init__()
        self.stack: list[tuple] = []
        self._jsonld_buf: list[str] | None = None

    def _in_template(self) -> bool:
        return any(entry[0] == "template" for entry in self.stack)

    def _apply_implied_closes(self, tag: str, on_close=None) -> None:
        rule = HTML_IMPLIED_CLOSERS.get(tag)
        if rule is not None:
            idx = find_implied_close_index(self.stack, rule[0], rule[1])
            if idx is not None:
                if on_close is not None:
                    on_close(self.stack[idx])
                del self.stack[idx:]
        if tag in HTML_P_CLOSERS:
            idx = find_implied_close_index(self.stack, frozenset({"p"}), HTML_P_BOUNDARIES)
            if idx is not None:
                if on_close is not None:
                    on_close(self.stack[idx])
                del self.stack[idx:]

    def _begin_jsonld_if_applicable(self, tag: str, attrs: dict[str, str]) -> bool:
        if tag == "script" and not self._in_template() and is_jsonld_script_type(attrs.get("type")):
            self._jsonld_buf = []
            return True
        return False

    def _append_jsonld_chunk(self, data: str) -> bool:
        if self._jsonld_buf is not None:
            self._jsonld_buf.append(data)
            return True
        return False

    def _flush_jsonld_buffer(self) -> str | None:
        if self._jsonld_buf is None:
            return None
        raw = "".join(self._jsonld_buf)
        self._jsonld_buf = None
        return raw

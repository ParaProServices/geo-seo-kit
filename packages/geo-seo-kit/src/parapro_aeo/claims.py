"""Compare HTML, JSON-LD or plain text with a canonical profile."""

import re
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit

from .common import (
    decode_json,
    emit,
    md,
    read_text,
    redact,
    report_options,
    require,
    restricted,
)
from .lint import schema_name
from .network import fetch
from .profile import load_profile


_PLAIN_STRUCTURAL_LINE = re.compile(
    r"^\s*(?:#{1,6}\s|[-*•]\s|\d+[.)]\s|>\s|canonical\s+url\s*:)",
    re.I,
)
_LEADING_GLOBAL_FLAGS = re.compile(r"^(\(\?[aiLmsux]+\))(.*)$", re.S)


def _compile_claim_pattern(raw_pattern):
    wrapped = r"(?:(?=\w)\b|(?!\w))(?:" + raw_pattern + r")(?:(?<=\w)\b|(?<!\w))"
    try:
        return re.compile(wrapped, re.I)
    except re.error:
        m = _LEADING_GLOBAL_FLAGS.match(raw_pattern)
        if m:
            flags_prefix, body = m.group(1), m.group(2)
            return re.compile(
                flags_prefix + r"(?:(?=\w)\b|(?!\w))(?:" + body + r")(?:(?<=\w)\b|(?<!\w))",
                re.I,
            )
        raise


def _join_plain_text_lines(text):
    parts = []
    buf = []
    start_line = 0

    def flush():
        if buf:
            parts.append((f"line {start_line}", clean(" ".join(buf))))
            buf.clear()

    for i, raw_line in enumerate(text.splitlines(), 1):
        stripped = raw_line.strip()
        if not stripped:
            flush()
            continue
        is_structural = bool(_PLAIN_STRUCTURAL_LINE.match(stripped))
        if is_structural:
            flush()
            parts.append((f"line {i}", clean(stripped)))
            continue
        if not buf:
            start_line = i
            buf.append(stripped)
        else:
            buf.append(stripped)
    flush()
    return parts


def clean(text):
    return " ".join(text.split())


def host(url):
    try:
        return (urlsplit(url).hostname or "").removeprefix("www.")
    except ValueError:
        return ""


def resolve_brand(value, data):
    for domain, brand in data["brands"].items():
        if value.lower() in (domain, brand["id"], brand["canonical_name"].lower()):
            return domain
    raise ValueError(
        "Supply --brand with a canonical name or domain for local or third-party input"
    )


class Surface(HTMLParser):
    """Keep inline words together, and claims separate from scripts and metadata."""

    breaks = set(
        "article aside body br button div footer h1 h2 h3 h4 head header li main nav p section summary title tr".split()
    )
    hidden = {"style", "template", "noscript", "svg", "script"}

    def __init__(self):
        super().__init__()
        self.parts, self.blocks, self.buffer = [], [], []
        self.skip = None
        self.skip_depth = 0
        self.ld = None
        self.label = "body"

    def flush(self):
        value = clean("".join(self.buffer))
        if value:
            self.parts.append((self.label, value))
        self.buffer.clear()

    def handle_starttag(self, tag, attrs):
        if self.skip:
            if tag == self.skip:
                self.skip_depth += 1
            return
        a = {k: v or "" for k, v in attrs}
        if tag in self.hidden:
            self.skip = tag
            self.skip_depth = 1
            if (
                tag == "script"
                and a.get("type", "").lower().split(";")[0].strip()
                == "application/ld+json"
            ):
                self.ld = []
        elif tag == "meta":
            key = (a.get("name") or a.get("property", "")).lower()
            if key in {
                "description",
                "author",
                "application-name",
                "og:site_name",
                "og:description",
                "og:title",
                "og:url",
                "twitter:title",
                "twitter:description",
            }:
                self.parts.append((key, a.get("content", "")))
        elif tag == "a" and a.get("href"):
            self.parts.append(("link", a["href"]))
        elif tag == "link" and "canonical" in a.get("rel", "").lower().split():
            self.parts.append(("canonical", a.get("href", "")))
        elif tag in self.breaks:
            self.flush()
            self.label = tag if tag in {"title", "h1"} else "body"
        if tag == "img" and a.get("alt"):
            self.parts.append(("alt", a["alt"]))

    def handle_endtag(self, tag):
        if self.skip:
            if self.skip == tag:
                self.skip_depth -= 1
                if self.skip_depth == 0:
                    if self.ld is not None:
                        self.blocks.append(decode_json("".join(self.ld).lstrip("\ufeff")))
                        self.ld = None
                    self.skip = None
        elif tag in self.breaks:
            self.flush()
            self.label = "body"

    def handle_data(self, data):
        if self.ld is not None:
            self.ld.append(data)
        elif not self.skip:
            self.buffer.append(data)


def parse(text, kind=""):
    text = text.lstrip("\ufeff \r\n\t")
    if kind in {
        ".json",
        ".jsonld",
        ".json-ld",
        "application/json",
        "application/ld+json",
    } or re.match(r"^(?:\{|\[\s*[{\[])", text):
        blocks = [decode_json(text)]
        parts = []
    elif kind in {".html", ".htm", "text/html", "application/xhtml+xml"} or re.search(
        r"(?i)<(?:!doctype|html|body|head|meta|script|title|h1|div|p|section|span|a|main|footer)\b",
        text,
    ):
        p = Surface()
        try:
            p.feed(text)
            p.close()
        except (AssertionError, RecursionError, ValueError) as exc:
            raise ValueError("Malformed or excessively nested markup") from exc
        p.flush()
        if p.ld is not None:
            raise ValueError("Unclosed JSON-LD script")
        parts, blocks = p.parts, p.blocks
    else:
        parts = _join_plain_text_lines(text)
        blocks = []
    if not any(t for prop, t in parts if prop != "link") and not any(blocks):
        raise ValueError("Empty claim surface")
    if any(not isinstance(b, (dict, list)) for b in blocks):
        raise ValueError("Expected JSON-LD object or array")
    return parts, blocks


# Match affirmative language at the clause level so that a disclaimer does
# not suppress another positive claim in the same paragraph.
NEGATIVE = re.compile(
    r"\b(?:no|not|never|without|cannot|can't|won't|doesn't|don't|isn't|aren't|neither|nor|unavailable|unaffiliated)"
    r"\b(?:[\s-]+[\w'-]+){0,7}[\s-]*$",
    re.I,
)
LAUNCH = (
    r"(?:now |currently |generally |publicly |widely |fully )?available(?: now| today| to (?:everyone|all|the public))?"
    r"|(?:is |now |already |platform |status[: ]+|are |^)(?:now )?(?:live|launched|open to (?:all|everyone|the public))"
    r"|(?:fully |publicly |officially )?launched|is (?:now )?open|publicly accessible|open to the public|now accepting (?:users|clients|cases)"
    r"|launched (?:today|publicly)|has launched|public launch complete|in production|instant access"
    r"|(?:get started|start (?:using|your free trial)|use it|sign up|register|join|subscribe|access it) (?:now|today)"
    r"|(?:full|public|general|early) access (?:is )?(?:open|enabled|live|granted)"
    r"|(?:registrations?|signups?|sign-ups?|enrollment) (?:are |is )?(?:open|enabled)"
    r"|open for (?:business|registration|signups?)|create (?:your |an )?account"
)
UPLOAD = (
    r"(?:you can|users can|can now|ready to) upload|upload (?:a |your )?(?:legal )?(?:documents?|files?|briefs?|filings?|PDFs?)|upload (?:now|here|(?:your|the|a|any|my) (?:draft )?(?:briefs?|files?|documents?|filings?|pdfs?))"
    r"|(?:accepts?|allows?|supports?|enables?) (?:\w+ ){0,2}(?:uploads?|documents?|files?|signups?|sign-ups?)"
    r"|(?:uploads?|waitlist) (?:is |are )?(?:open|enabled|live)|join (?:our |the )?waitlist|sign up"
)
FILING = re.compile(
    r"(?:\bSOS\b|secretary of state|entity filing|filing (?:number|no\.?))[\s:#\w.-]{0,40}?(?<!\d)(\d+)\b",
    re.I,
)
BY = re.compile(
    r"\b(?:operated by|published by|owned by|a product of|operator(?! identity)|publisher|legal entity)[:\s]+([^;|()\n]+)",
    re.I,
)


def many(value):
    return value if isinstance(value, list) else [value]


def _check_schema_identity(
    node,
    operator_role,
    name,
    filing,
    flag,
    path,
    operator,
    publisher,
    domain,
    identity,
    data,
    facts,
):
    types = {schema_name(t) for t in many(node.get("@type", [])) if isinstance(t, str)}
    org = "Organization" in types or operator_role
    product = types.intersection(
        {"Brand", "WebSite", "WebApplication", "SoftwareApplication", "Product"}
    )
    if (
        org
        and "name" in node
        and filing
        and not node.get("identifier")
        and "Organization" in types
    ):
        flag("filing_missing", path, "No operator identifier")
    if org or product:
        expected = operator if org else name
        if "name" in node and node["name"] != expected:
            flag("entity", path + ".name", node["name"])
        if publisher and org and "@id" in node and node["@id"] != publisher:
            flag("publisher", path + ".@id", node["@id"])
        if (
            product
            and isinstance(node.get("url"), str)
            and host(node["url"]) not in ("", domain)
        ):
            flag("entity", path + ".url", node["url"])
    if "legalName" in node and node["legalName"] != operator:
        flag("entity", path + ".legalName", node["legalName"])
    for prop in ("publisher", "provider", "operator"):
        for value in many(node.get(prop)):
            if isinstance(value, str) and value not in {publisher, operator}:
                flag("entity", path + "." + prop, value)
    for item in many(node.get("identifier", [])):
        if isinstance(item, dict):
            if not re.search(
                identity.get("identifier_pattern", "filing|registration"),
                str(item.get("propertyID", "")),
                re.I,
            ) and not (
                org
                and "propertyID" not in item
                and str(item.get("value", "")).isdigit()
            ):
                continue
            value = str(item.get("value", ""))
        elif org and str(item).isdigit():
            value = str(item)
        else:
            continue
        if filing and value != filing:
            flag("filing", path + ".identifier", value)
    for entry in many(node.get("sameAs", [])):
        link = str(
            entry.get("@id", entry.get("url", entry.get("name", "")))
            if isinstance(entry, dict)
            else entry
        )

        excluded = any(
            link in spec.get("excluded_identities", [])
            or any(
                host(link) == d or host(link).endswith("." + d)
                for d in spec.get("excluded_hosts", [])
            )
            or link.rstrip("/").split("/")[-1] in spec.get("excluded_ids", [])
            for spec in data["brands"].values()
        )
        if excluded or (
            host(link) in data["brands"] and (org or host(link) != domain)
        ):
            flag("identity", path + ".sameAs", link)
    for area in many(node.get("areaServed", [])):
        value = area.get("name") if isinstance(area, dict) else area
        if (
            value
            and "allowed_areas" in facts
            and value not in facts["allowed_areas"]
        ):
            flag("scope", path + ".areaServed", value)


def _claim_checker(
    facts,
    flag,
    domain,
    name,
    data,
    operator,
    identity,
    filing,
    status,
    parts,
    compiled_patterns,
):
    def claims(location, raw):
        t = clean(raw).replace("’", "'")
        if location == "link":
            review_links = {
                u.rstrip("/") for u in facts.get("operator_links_under_review", [])
            }
            if t.rstrip("/") in review_links:
                flag("operator_link", location, t)
            return
        if location in {"canonical", "og:url"}:
            if host(t) and host(t) != domain:
                flag("entity", location, t)
            return
        if location in {"application-name", "og:site_name"} and t != name:
            flag("entity", location, t)
        if t.startswith("# ") and location == "line 1":
            heading = re.split(r"\s+[|—–-]\s+", t[2:])[0]
            if heading != name and not heading.startswith(name + " "):
                flag("entity", location, heading)
        if location in {"title", "h1", "og:title", "twitter:title"}:
            label = re.split(r"\s+[|—–-]\s+", t)[0]
            others = {
                v["canonical_name"].lower()
                for d, v in data["brands"].items()
                if d != domain
            }
            if label.lower() in others or (
                label.lower() in data["brands"] and label.lower() != domain
            ):
                flag("entity", location, label)
            elif label != name and re.sub(r"\s", "", label).lower() == name.lower():
                flag("entity", location, label)
        for match in BY.finditer(t):
            value = match[1].strip().rstrip(".")
            value = re.sub(r"^is\s+", "", value, flags=re.I)
            if not re.match(re.escape(operator) + r"(?=$|[\s,.])", value):
                flag("entity", location, value[:80])
        for match in re.finditer(
            identity.get("name_pattern", re.escape(operator)), t, re.I
        ):
            if match[0] != operator:
                flag("entity", location, match[0])
        for match in FILING.finditer(t):
            if filing and match[1] != filing:
                flag("filing", location, match[0])
        if "," in operator and (
            operator.split(",")[0] == t or t.endswith(" " + operator.split(",")[0])
        ):
            flag("operator_short", location, t)
        if location.startswith("line "):
            canonical = re.search(r"Canonical URL:\s*(https?://\S+)", t, re.I)
            if canonical and host(canonical[1]) != domain:
                flag("entity", location, canonical[1])
        if status == "live" and re.search(
            r"^(?:(?:# |status[: ]+)?(?:"
            + re.escape(name)
            + r"|this platform|the service|we) (?:is |are )?|status: )?(?:coming soon|pre-?launch|not (?:yet )?(?:live|available)|in development)(?:[.!]|$)",
            t,
            re.I,
        ):
            if not (
                t.lower() == "coming soon" and location == "body" and len(parts) > 1
            ):
                flag("launch", location, t)
        for clause in re.split(
            r"(?<=[.!?;])\s+|\s+(?:but|however)\s+|,\s+(?=(?:we|it|this|[A-Z]\w+ (?:is|provides|offers))\b)",
            t,
            flags=re.I,
        ):
            for code, compiled_pat in compiled_patterns:
                for m in compiled_pat.finditer(clause):
                    before, after = clause[: m.start()], clause[m.end() :]
                    if re.search(r"\b(?:no|not|never|without)\b", m[0], re.I):
                        continue
                    # A coordinated negative list can span several commas, but a coordinated
                    # positive transition (subject, finite verb, adverb, or "no <NP> and") starts
                    # a fresh positive predicate.
                    context = re.split(
                        r"\band\s+(?:(?:we|it|they|this|that)\s+)?"
                        r"(?:(?:always|also|still|now|even|already|often|usually|\w+ly)\s+)*"
                        r"(?:is|are|has|have|does|do|offers?|provides?|gives?|accepts?|guarantees?)\b"
                        r"|\band\s+(?:(?:we|it|they|this|that)\s+)?"
                        r"(?:always|also|still|now|even|already|often|usually|\w+ly)\s+$",
                        before,
                        flags=re.I,
                    )[-1]
                    if re.search(r"\bno\s+[^,.;:]+?\band\s+$", context, re.I):
                        context = ""
                    if re.search(
                        r"\b(?:not|no|never|without)\b[^.;:]*,", context, re.I
                    ):
                        continue
                    if NEGATIVE.search(context) or re.match(
                        r" (?:is |are )?(?:unavailable|not |disabled|closed|prohibited|soon|next year|at launch|in development)",
                        after,
                        re.I,
                    ):
                        continue
                    if code == "launch":
                        if re.search(
                            r"(?:will be|will become|when|once|soon|become|until|may be|preview is|example is|sample is|explore our|once it is|when it is|as) $",
                            before,
                            re.I,
                        ):
                            continue
                    flag(
                        code,
                        location,
                        clause[: max(0, m.start())][-50:] + m[0] + after[:55],
                    )
    return claims


def check(text, brand, data, kind=""):
    domain = resolve_brand(brand, data)
    facts = data["brands"][domain]
    require(data.get("operator"), "Claims require an operator")
    identity = data["operator"]
    name, operator = facts["canonical_name"], identity["name"]
    filing = identity.get("filing_number")
    publisher = identity.get("publisher_id")
    status = facts.get("launch_status", "live")
    parts, blocks = parse(text, kind)
    hits = []
    patterns = [
        ("forbidden", re.escape(x))
        for x in facts.get("forbidden_mischaracterizations", [])
    ]
    patterns.extend(("forbidden", x) for x in facts.get("forbidden_patterns", []))
    if status != "live":
        patterns.append(("launch", LAUNCH))
    if status == "preview":
        patterns.append(("launch", UPLOAD))
    compiled_patterns = [(code, _compile_claim_pattern(raw_pat)) for code, raw_pat in patterns]

    def flag(code, location, evidence):
        row = dict(code=code, location=location, evidence=str(evidence))
        if row not in hits:
            hits.append(row)

    claims = _claim_checker(
        facts=facts,
        flag=flag,
        domain=domain,
        name=name,
        data=data,
        operator=operator,
        identity=identity,
        filing=filing,
        status=status,
        parts=parts,
        compiled_patterns=compiled_patterns,
    )

    def graph_items(items, path):
        # A shared mesh includes sibling sites. Only scope by node ID when
        # this graph also defines the queried site, so a lone wrong site fails.
        def origin(item):
            uri = item.get("@id") if isinstance(item, dict) else None
            return host(uri) if isinstance(uri, str) else ""

        def norm_types(node):
            return {schema_name(t) for t in many(node.get("@type", [])) if isinstance(t, str)}

        selected = any(
            origin(n) == domain
            and norm_types(n)
            & {"WebSite", "Brand", "SoftwareApplication", "WebApplication"}
            for n in items
            if isinstance(n, dict)
        )
        for i, item in enumerate(items):
            other = origin(item)
            if selected and other in data["brands"] and other != domain:
                if not isinstance(item, dict) or "Organization" not in norm_types(item):
                    continue
            walk(item, f"{path}[{i}]")

    def walk(node, path, *, operator_role=False):
        if isinstance(node, list):
            for i, item in enumerate(node):
                walk(item, f"{path}[{i}]", operator_role=operator_role)
            return
        if not isinstance(node, dict):
            return
        _check_schema_identity(
            node=node,
            operator_role=operator_role,
            name=name,
            filing=filing,
            flag=flag,
            path=path,
            operator=operator,
            publisher=publisher,
            domain=domain,
            identity=identity,
            data=data,
            facts=facts,
        )
        for prop, value in node.items():
            if prop in {
                "about",
                "mentions",
                "knowsAbout",
                "sameAs",
                "citation",
                "identifier",
                "@context",
            }:
                continue
            loc = path + "." + prop
            if prop == "@graph" and isinstance(value, list):
                graph_items(value, loc)
                continue
            if (
                prop == "launchStatus"
                and status != "live"
                and str(value).lower()
                in {"live", "launched", "active", "open", "public"}
            ):
                flag("launch", loc, value)
            if (
                prop == "availability"
                and status != "live"
                and re.search(
                    r"(?:^|/)(?:InStock|OnlineOnly|LimitedAvailability|Available)$",
                    str(value),
                    re.I,
                )
            ):
                flag("launch", loc, value)
            if isinstance(value, str) and prop in {
                "description",
                "text",
                "headline",
                "slogan",
                "name",
                "featureList",
                "launchStatus",
            }:
                claims(loc, value)
            elif isinstance(value, list) and prop == "featureList":
                for feature in value:
                    if isinstance(feature, str):
                        claims(loc, feature)
            elif isinstance(value, (list, dict)):
                walk(value, loc, operator_role=prop in {"publisher", "provider", "creator", "operator"})

    for location, value in parts:
        claims(location, value)
    for i, block in enumerate(blocks):
        walk(block, f"ld[{i}]")

    terms = data.get("restricted_terms", [])
    if terms and restricted(text, terms):
        flag("restricted", "document", "[redacted]")
    return redact(hits, terms)


def scan(source, brand, data):
    if re.match(r"^https?://", source, re.I):
        domain = resolve_brand(brand or host(source), data)

        result = fetch(source, data.get("restricted_terms", []))
        require(
            not result.error and result.status == 200,
            result.error or f"HTTP {result.status}",
        )
        final = result.url
        kind = (result.hops[-1]["content_type"] or "").partition(";")[0].lower()
        text = result.body
        hits = check(text, domain, data, kind)
        if host(source) == domain and host(final) != domain:
            hits.append(dict(code="entity", location="redirect", evidence=final))
        return dict(
            source=source, final=final, status=200, domain=domain, findings=hits
        )
    path = Path(source)
    domain = resolve_brand(brand or "", data)
    text = read_text(path)
    return dict(
        source=source,
        domain=domain,
        findings=check(text, domain, data, path.suffix.lower()),
    )


def configure(parser):
    parser.add_argument("--config", type=Path, required=True, help="Brand profile JSON")
    parser.add_argument(
        "--brand", help="Brand id, name or domain (required for local input)"
    )
    parser.add_argument("sources", nargs="+", help="Files or public HTTP(S) URLs")
    report_options(parser)


def run(args):
    data = load_profile(args.config)
    require(data.get("operator"), "Claims require an operator")
    results = []
    inputs = [args.config]
    rc = 0
    for source in args.sources:
        if not re.match("^https?://", source, re.I):
            inputs.append(Path(source))
        try:
            row = scan(source, args.brand, data)
            rc = max(rc, int(bool(row["findings"])))
        except (ValueError, OSError, TypeError, RecursionError) as exc:
            row = {"source": source, "error": str(exc)}
            rc = 2
        results.append(row)
    results = redact(results, data.get("restricted_terms", []))
    lines = ["# Claim consistency", ""]
    for row in results:
        lines.extend(["## " + md(row["source"]), ""])
        if "error" in row:
            lines.append("Error - " + md(row["error"]))
        else:
            lines.append(f"{len(row['findings'])} findings")
            for hit in row["findings"]:
                lines.append(
                    "- "
                    + " / ".join(md(hit[k]) for k in ("code", "location", "evidence"))
                )
        lines.append("")
    emit(args, results, "\n".join(lines), inputs=inputs)
    return rc

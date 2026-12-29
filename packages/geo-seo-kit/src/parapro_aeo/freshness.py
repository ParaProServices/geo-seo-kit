"""Compare public sources with a versioned, last-good ledger."""

import csv
import difflib
import hashlib
import http.client
import importlib.resources
import io
import ipaddress
import json
import re
import sys
import time
import zlib
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from .common import (
    decode_json,
    distinct,
    fields,
    md,
    pretty,
    publish,
    read_bytes,
    read_json,
    require,
    string,
    strings,
)
from .network import bounded_body, get, normalized, parse_url
from .semantic_audit import prescreen_html_markup

LIMIT = 12 * 1024 * 1024
MAX_HTML_PARSE_CHARS = LIMIT
DEFAULT_HTML_PARSE_TIMEOUT_SECONDS = 10.0
VERSION = 2  # Increment if digest semantics change.


class _ParseDeadlineExceeded(ValueError):
    """Raised when HTML parsing exceeds its wall-clock deadline."""

MAX_SNAPSHOT_LINES = 300
MAX_SNAPSHOT_LINE_CHARS = 240
MAX_SNAPSHOT_BYTES = 24_576
MAX_SNAPSHOT_PREFIXES = 2_000
MAX_CHANGELOG_DIFF_LINES = 120
MAX_CHANGELOG_PREFIX_ITEMS = 150

PRESETS = {
    "official-docs": "official_standards_sources.json",
}

MIME = {
    "main": "text/html",
    "pdf": "application/pdf",
    "zip_csv": "application/zip",
    "json": "application/json",
    "text": "text/plain",
}
ACCEPTED_MIMES = {
    "main": {"text/html", "application/xhtml+xml"},
    "pdf": {"application/pdf", "application/octet-stream"},
    "zip_csv": {
        "application/zip",
        "application/x-zip-compressed",
        "application/octet-stream",
    },
    "json": {
        "application/json",
        "application/schema+json",
        "application/octet-stream",
        "text/json",
        "text/plain",
    },
    "text": {
        "text/plain",
        "text/markdown",
        "text/html",
        "application/xhtml+xml",
    },
}
EXT = {"main": "html", "pdf": "pdf", "zip_csv": "zip", "json": "json", "text": "txt"}


def utc():
    return (
        datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    )


def sha(data):
    return hashlib.sha256(data).hexdigest()


def evidence_hash(excerpt):
    """Hash the case-sensitive UTF-8 excerpt after collapsing whitespace."""
    return sha(" ".join(string(excerpt, "fact excerpt").split()).encode("utf-8"))


def _fact_hashes(facts, *, ledger=False, lines=None):
    require(isinstance(facts, list), "Invalid fact list")
    hashes = {}
    for fact in facts:
        fields(fact, ["id"], optional=("evidence_hash", "excerpt", "marker"), label="fact")
        key = string(fact["id"], "fact id")
        require(key not in hashes, "Duplicate fact id")
        require(len(fact) == 2, "Invalid fact: supply one excerpt, marker or evidence_hash")
        if ledger or "evidence_hash" in fact:
            digest = fact.get("evidence_hash")
            require(isinstance(digest, str) and re.fullmatch("[0-9a-f]{64}", digest), "Invalid evidence_hash")
        elif "excerpt" in fact:
            digest = evidence_hash(fact["excerpt"])
        else:
            marker = string(fact["marker"], "fact marker")
            digest = None
            if lines is not None:
                matches = [line for line in lines if marker in line]
                require(len(matches) == 1, f"Expected exactly one line for fact {key}")
                digest = evidence_hash(matches[0])
        hashes[key] = digest
    return hashes


def _missing_evidence(facts, lines):
    """Excerpts may span lines. A bare hash must match a complete normalized line."""
    text = " ".join(" ".join(lines).split())
    line_hashes = {evidence_hash(line) for line in lines if line.strip()}
    return sorted(
        fact["id"] for fact in facts
        if ("excerpt" in fact and " ".join(fact["excerpt"].split()) not in text)
        or ("evidence_hash" in fact and fact["evidence_hash"] not in line_hashes)
    )


def _validate_sources(sources):
    require(isinstance(sources, list) and sources, "Empty or invalid registry")
    ids, urls = set(), set()
    for source in sources:
        require(
            isinstance(source, dict)
            and isinstance(source.get("scope"), str)
            and source["scope"] in MIME,
            "Unknown scope",
        )
        scope = source["scope"]
        extra = {
            "main": ["marker"],
            "pdf": [],
            "zip_csv": ["member", "headers", "row_pattern"],
            "json": [],
            "text": [],
        }[scope]
        optional = ("category", "marker") if scope == "text" else ("category",)
        fields(source, ["id", "url", "title", "scope", *extra], optional=(*optional, "facts"), label="source")
        if "facts" in source:
            _fact_hashes(source["facts"])
            if any("marker" in fact for fact in source["facts"]):
                require(scope in ("main", "text"), "Fact markers require main or text scope")
        key = source["id"]
        url = normalized(source["url"])
        parsed = parse_url(url)
        require(
            parsed.scheme == "https"
            and parsed.port is None
            and "#" not in source["url"],
            "Expected direct HTTPS URL",
        )
        require(
            re.fullmatch("[a-z0-9-]+", key) and key not in ids and url not in urls,
            "Invalid or duplicate source",
        )
        ids.add(key)
        urls.add(url)
        string(source["title"], "title")
        if "category" in source:
            string(source["category"], "category")
        if scope == "main":
            string(source["marker"], "marker")
        elif scope == "text" and "marker" in source:
            string(source["marker"], "marker")
        elif scope == "zip_csv":
            require(
                re.fullmatch(r"[\w.-]+\.csv", source["member"]),
                "Expected CSV file name",
            )
            require(strings(source["headers"], "headers"), "Missing CSV context")
            re.compile(string(source["row_pattern"], "row pattern").encode())
    return sources


def load_sources(path):
    return _validate_sources(read_json(path))


def load_preset_sources(preset: str):
    """Load an opt-in bundled source registry preset (never runs automatically)."""
    require(
        isinstance(preset, str) and preset in PRESETS,
        f"Unknown freshness preset {preset!r}; expected one of {sorted(PRESETS)}",
    )
    resource = importlib.resources.files("parapro_aeo") / "examples" / PRESETS[preset]
    raw = resource.read_text(encoding="utf-8")
    return _validate_sources(decode_json(raw, f"preset:{preset}"))


class MainContent(HTMLParser):
    """Keep ordered main text and destinations. Ignore template metadata and scripts."""

    def __init__(self, *, deadline: float | None = None):
        super().__init__()
        self.parts = []
        self.active = self.finished = False
        self.skip = None
        self.depth = 0
        self._deadline = deadline

    def _check_deadline(self):
        if self._deadline is not None and time.monotonic() > self._deadline:
            raise _ParseDeadlineExceeded("HTML parse deadline exceeded")

    def handle_starttag(self, tag, attrs):
        self._check_deadline()
        attrs = dict(attrs)
        if self.skip:
            self.depth += tag == self.skip
        elif tag in {"script", "style", "template", "noscript"}:
            self.skip, self.depth = tag, 1
        elif tag == "main":
            self.active, self.finished = True, False
        elif self.active:
            classes = (attrs.get("class") or "").split()
            if tag == "div" and "cmp-last-modified-date" in classes:
                self.skip, self.depth = tag, 1
            elif tag in {"a", "iframe"}:
                target = (attrs.get("href" if tag == "a" else "src") or "").strip()
                if target and not target.lower().startswith(("javascript:", "#")):
                    self.parts.append([tag, target])

    def handle_endtag(self, tag):
        if self.skip:
            if self.skip == tag:
                self.depth -= 1
                if not self.depth:
                    self.skip = None
        elif tag == "main" and self.active:
            self.active, self.finished = False, True

    def handle_data(self, data):
        self._check_deadline()
        if self.active and not self.skip and data.strip():
            self.parts.append(["text", " ".join(data.split())])


def selected_table(source, body):
    """Hash only the configured headings, one row and any linked /a footnote."""
    name = source["member"]
    with ZipFile(io.BytesIO(body)) as archive:
        require(
            archive.namelist().count(name) == 1
            and archive.getinfo(name).file_size <= LIMIT,
            "Missing, ambiguous or oversized CSV",
        )
        with archive.open(name) as stream:
            raw = stream.read(LIMIT + 1)
        require(len(raw) <= LIMIT, "Oversized CSV")
    lines = [
        line.rstrip(b"\r\n,") for line in raw.removeprefix(b"\xef\xbb\xbf").splitlines()
    ]
    headers = [value.encode() for value in source["headers"]]
    pattern = re.compile(source["row_pattern"].encode())
    selected = [
        line
        for line in lines
        if line.startswith(tuple(headers)) or pattern.fullmatch(line)
    ]
    require(
        all(any(line.startswith(h) for line in selected) for h in headers),
        "Missing CSV header",
    )
    rows = [line for line in selected if pattern.fullmatch(line)]
    require(len(rows) == 1, "Expected exactly one selected CSV row")
    row_text = rows[0].decode("utf-8", errors="replace")
    parsed_fields = next(csv.reader([row_text]), [])
    labels = []
    for cell in parsed_fields:
        m = re.search(r"/([a-z])\s*$", cell)
        if m:
            lbl = m.group(1).encode("ascii")
            if lbl not in labels:
                labels.append(lbl)
    for label in labels:
        notes = [line for line in lines if line.lstrip(b'"').startswith(label + b"/")]
        require(len(notes) == 1, "Missing or ambiguous footnote")
        selected.extend(notes)
    return b"\n".join(selected)


class _VisibleTextExtractor(HTMLParser):
    """Extract normalized visible text lines from HTML docs without scripts/styles."""

    def __init__(self, *, deadline: float | None = None):
        super().__init__(convert_charrefs=True)
        self.lines: list[str] = []
        self._skip: str | None = None
        self._depth = 0
        self._buf: list[str] = []
        self._deadline = deadline

    def _check_deadline(self):
        if self._deadline is not None and time.monotonic() > self._deadline:
            raise _ParseDeadlineExceeded("HTML parse deadline exceeded")

    def _flush(self):
        text = " ".join("".join(self._buf).split())
        self._buf.clear()
        if text:
            self.lines.append(text)

    def handle_starttag(self, tag, attrs):
        self._check_deadline()
        t = tag.lower()
        if self._skip:
            if t == self._skip:
                self._depth += 1
            return
        if t in {"script", "style", "template", "noscript", "svg"}:
            self._skip, self._depth = t, 1
            return
        if t in {
            "p", "div", "section", "article", "main", "li", "tr", "br",
            "h1", "h2", "h3", "h4", "h5", "h6", "pre", "blockquote", "dt", "dd",
        }:
            self._flush()

    def handle_endtag(self, tag):
        t = tag.lower()
        if self._skip:
            if t == self._skip:
                self._depth -= 1
                if self._depth <= 0:
                    self._skip = None
            return
        if t in {
            "p", "div", "section", "article", "main", "li", "tr",
            "h1", "h2", "h3", "h4", "h5", "h6", "pre", "blockquote", "dt", "dd",
        }:
            self._flush()

    def handle_data(self, data):
        self._check_deadline()
        if not self._skip and data:
            self._buf.append(data)

    def finish(self):
        self._flush()
        return self.lines


def _bound_snapshot_lines_with_flag(lines: list[str]) -> tuple[list[str], bool]:
    bounded: list[str] = []
    total_bytes = 0
    truncated = False
    for raw in lines:
        if len(bounded) >= MAX_SNAPSHOT_LINES:
            truncated = True
            break
        cleaned = re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]", "", str(raw))
        if len(cleaned) > MAX_SNAPSHOT_LINE_CHARS:
            truncated = True
        line = cleaned[:MAX_SNAPSHOT_LINE_CHARS]
        size = len(line.encode("utf-8")) + 1
        if total_bytes + size > MAX_SNAPSHOT_BYTES:
            truncated = True
            break
        bounded.append(line)
        total_bytes += size
    return bounded, truncated


_IP_PREFIX_DISALLOWED_RE = re.compile(r"[%\s\x00-\x1f\x7f-\x9f]")


def _validate_ip_prefix(candidate, *, require_cidr: bool = False) -> str | None:
    if not isinstance(candidate, str):
        return None
    if not candidate or len(candidate) > 64 or _IP_PREFIX_DISALLOWED_RE.search(candidate):
        return None
    if require_cidr and "/" not in candidate:
        return None
    try:
        ipaddress.ip_network(candidate, strict=False)
    except ValueError:
        return None
    return candidate


_PREFIX_COLLECTION_KEYS = ("prefixes", "ip_ranges", "ipRanges", "cidrs", "ranges", "ipv4", "ipv6")
_PREFIX_VALUE_KEYS = ("ipv4Prefix", "ipv6Prefix", "cidr", "prefix", "ip_prefix", "ipPrefix")


def _extract_json_prefixes_meta(obj) -> tuple[list[str] | None, bool]:
    """Extract sorted unique validated CIDR/IP prefixes, preserving [] for recognized empty collections."""
    found: set[str] = set()
    saw_prefix_collection = False
    truncated = False

    def _walk(node, depth: int = 0) -> None:
        nonlocal saw_prefix_collection, truncated
        if depth > 6:
            return
        if len(found) >= MAX_SNAPSHOT_PREFIXES:
            truncated = True
            return
        if isinstance(node, dict):
            for key in _PREFIX_VALUE_KEYS:
                val = node.get(key)
                valid = _validate_ip_prefix(val, require_cidr=False)
                if valid is not None:
                    if len(found) >= MAX_SNAPSHOT_PREFIXES:
                        truncated = True
                        return
                    found.add(valid)
            for key in _PREFIX_COLLECTION_KEYS:
                if key in node:
                    val = node[key]
                    if isinstance(val, list):
                        if len(val) == 0:
                            saw_prefix_collection = True
                        before_count = len(found)
                        _walk(val, depth + 1)
                        if len(found) > before_count:
                            saw_prefix_collection = True
                    elif isinstance(val, dict):
                        _walk(val, depth + 1)
            for k, v in node.items():
                if isinstance(v, (dict, list)) and k not in _PREFIX_COLLECTION_KEYS:
                    _walk(v, depth + 1)
        elif isinstance(node, list):
            for item in node:
                if isinstance(item, str):
                    valid = _validate_ip_prefix(item, require_cidr=True)
                    if valid is not None:
                        if len(found) >= MAX_SNAPSHOT_PREFIXES:
                            truncated = True
                            break
                        found.add(valid)
                elif isinstance(item, (dict, list)):
                    if len(found) >= MAX_SNAPSHOT_PREFIXES:
                        truncated = True
                        break
                    _walk(item, depth + 1)

    _walk(obj)
    if found:
        return sorted(found)[:MAX_SNAPSHOT_PREFIXES], truncated
    if saw_prefix_collection:
        return [], truncated
    return None, truncated


def _extract_json_prefixes(obj) -> list[str]:
    """Extract sorted unique CIDR/IP prefix entries from official crawler IP JSON feeds."""
    prefixes, _ = _extract_json_prefixes_meta(obj)
    return prefixes if prefixes is not None else []


def _extract_canonical_and_snapshot_meta(source, body, *, deadline: float | None = None):
    scope = source["scope"]
    if scope == "main":
        try:
            html_text = body.decode("utf-8-sig")
        except UnicodeError as exc:
            raise ValueError("invalid UTF-8 HTML payload") from exc
        prescreen_html_markup(html_text, max_chars=MAX_HTML_PARSE_CHARS)
        parse_deadline = deadline if deadline is not None else time.monotonic() + DEFAULT_HTML_PARSE_TIMEOUT_SECONDS
        parser = MainContent(deadline=parse_deadline)
        try:
            parser.feed(html_text)
            parser.close()
        except _ParseDeadlineExceeded:
            raise
        except (AssertionError, RecursionError, ValueError) as exc:
            raise ValueError("Malformed or excessively nested markup") from exc
        visible = " ".join(text for kind, text in parser.parts if kind == "text")
        if not parser.finished or source["marker"] not in visible:
            raise ValueError("incomplete or unexpected page")
        canonical = json.dumps(parser.parts, separators=(",", ":")).encode()
        snap_lines, snap_truncated = _bound_snapshot_lines_with_flag(
            [text for kind, text in parser.parts if kind == "text"]
        )
        return canonical, snap_lines, None, snap_truncated
    if scope == "pdf":
        if not body.startswith(b"%PDF-") or not body.rstrip().endswith(b"%%EOF"):
            raise ValueError("invalid or truncated PDF")
        return body, None, None, False
    if scope == "zip_csv":
        canonical = selected_table(source, body)
        snap_lines, snap_truncated = _bound_snapshot_lines_with_flag(
            canonical.decode("utf-8", errors="replace").splitlines()
        )
        return canonical, snap_lines, None, snap_truncated
    if scope == "json":
        try:
            text = body.decode("utf-8-sig")
            parsed = json.loads(
                text,
                parse_constant=lambda _: (_ for _ in ()).throw(ValueError("Nonstandard JSON number")),
            )
        except (UnicodeError, ValueError) as exc:
            raise ValueError("invalid UTF-8 or JSON payload") from exc
        canonical = json.dumps(parsed, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        pretty_lines = json.dumps(parsed, sort_keys=True, indent=2, ensure_ascii=False).splitlines()
        snap_lines, lines_truncated = _bound_snapshot_lines_with_flag(pretty_lines)
        prefixes, prefixes_truncated = _extract_json_prefixes_meta(parsed)
        return canonical, snap_lines, prefixes, (lines_truncated or prefixes_truncated)
    if scope == "text":
        try:
            text = body.decode("utf-8-sig")
        except UnicodeError as exc:
            raise ValueError("invalid UTF-8 text payload") from exc
        head_probe = text[:512].lower()
        if "<html" in head_probe or "<!doctype" in head_probe or "<body" in head_probe:
            prescreen_html_markup(text, max_chars=MAX_HTML_PARSE_CHARS)
            parse_deadline = (
                deadline if deadline is not None else time.monotonic() + DEFAULT_HTML_PARSE_TIMEOUT_SECONDS
            )
            extractor = _VisibleTextExtractor(deadline=parse_deadline)
            try:
                extractor.feed(text)
                extractor.close()
            except _ParseDeadlineExceeded:
                raise
            except (AssertionError, RecursionError, ValueError) as exc:
                raise ValueError("Malformed or excessively nested HTML") from exc
            norm_lines = extractor.finish()
        else:
            norm_lines = [
                " ".join(ln.split())
                for ln in text.splitlines()
                if ln.strip()
            ]
        joined = "\n".join(norm_lines)
        if not joined:
            raise ValueError("empty text document")
        marker = source.get("marker")
        if marker and marker not in joined:
            raise ValueError("incomplete or unexpected text page")
        canonical = joined.encode("utf-8")
        snap_lines, snap_truncated = _bound_snapshot_lines_with_flag(norm_lines)
        return canonical, snap_lines, None, snap_truncated
    raise ValueError(f"Unsupported scope: {scope!r}")


def _extract_canonical_and_snapshot(source, body):
    canonical, snap_lines, snap_prefixes, _ = _extract_canonical_and_snapshot_meta(source, body)
    return canonical, snap_lines, snap_prefixes


def digest(source, body):
    canonical, _, _ = _extract_canonical_and_snapshot(source, body)
    return sha(canonical)


def fixture(source, directory):
    path = directory / (source["id"] + "." + EXT[source["scope"]])
    require(
        path.resolve().parent == directory.resolve(),
        "Fixture outside offline directory",
    )
    return path


def fetch(source, directory=None, *, store_snapshot=False):
    row = {
        **source,
        "http_status": None,
        "etag": None,
        "last_modified": None,
        "content_type": None,
        "sha256": None,
    }
    facts = row.pop("facts", None)
    try:
        parse_deadline = None
        if directory:
            body = read_bytes(fixture(source, directory), LIMIT)
            row.update(content_type=MIME[source["scope"]], offline=True)
        else:
            deadline = time.monotonic() + 30.0
            parse_deadline = deadline
            with get(source["url"], timeout=30, deadline=deadline) as response:
                headers = response.headers
                row.update(
                    http_status=response.status,
                    etag=headers.get("ETag"),
                    last_modified=headers.get("Last-Modified"),
                    content_type=headers.get("Content-Type"),
                )
                if response.status != 200:
                    raise ValueError(f"expected direct 200, received {response.status}")
                received_type = headers.get_content_type()
                if received_type not in ACCEPTED_MIMES[source["scope"]]:
                    raise ValueError(f"unexpected Content-Type: {received_type}")

                require(
                    headers.get("Content-Encoding", "identity").strip().lower()
                    == "identity",
                    "Unexpected encoding",
                )
                body = bounded_body(response, LIMIT, deadline=deadline)
        canonical, snap_lines, snap_prefixes, snap_truncated = _extract_canonical_and_snapshot_meta(
            source, body, deadline=parse_deadline
        )
        row["sha256"] = sha(canonical)
        if facts is not None:
            if facts:
                require(snap_lines is not None and not snap_truncated, "Incomplete text for fact evidence")
            hashes = _fact_hashes(facts, lines=snap_lines)
            missing = _missing_evidence(facts, snap_lines) if facts else []
            if missing:
                row["excerpt_missing"] = missing
                for key in missing:
                    del hashes[key]
            row["facts"] = [{"id": key, "evidence_hash": digest} for key, digest in sorted(hashes.items())]
        if store_snapshot:
            if snap_lines is not None:
                row["snapshot_lines"] = snap_lines
                row["snapshot_truncated"] = snap_truncated
            elif snap_prefixes is not None:
                row["snapshot_truncated"] = snap_truncated
            if snap_prefixes is not None:
                row["snapshot_prefixes"] = snap_prefixes
    except (
        OSError,
        ValueError,
        http.client.HTTPException,
        BadZipFile,
        zlib.error,
        RuntimeError,
    ) as exc:
        row["error"] = str(exc)
    row["checked_at_utc"] = utc()
    return row


def _compute_source_diff(before, after):
    """Compute bounded unified text diff and JSON CIDR prefix additions/removals."""
    out = {}
    old_prefixes = before.get("snapshot_prefixes") if isinstance(before, dict) else None
    new_prefixes = after.get("snapshot_prefixes") if isinstance(after, dict) else None
    if isinstance(old_prefixes, list) and isinstance(new_prefixes, list):
        old_set = {str(x) for x in old_prefixes}
        new_set = {str(x) for x in new_prefixes}
        added = sorted(new_set - old_set)
        removed = sorted(old_set - new_set)
        if added or removed:
            out["prefixes_added"] = added[:MAX_CHANGELOG_PREFIX_ITEMS]
            out["prefixes_added_total"] = len(added)
            out["prefixes_removed"] = removed[:MAX_CHANGELOG_PREFIX_ITEMS]
            out["prefixes_removed_total"] = len(removed)

    old_lines = before.get("snapshot_lines") if isinstance(before, dict) else None
    new_lines = after.get("snapshot_lines") if isinstance(after, dict) else None
    if isinstance(old_lines, list) and isinstance(new_lines, list):
        raw_diff = list(
            difflib.unified_diff(
                [str(x) for x in old_lines],
                [str(x) for x in new_lines],
                fromfile=f"{after['id']} (previous)",
                tofile=f"{after['id']} (current)",
                lineterm="",
                n=2,
            )
        )
        if raw_diff:
            out["unified_diff_lines"] = raw_diff[:MAX_CHANGELOG_DIFF_LINES]
            out["unified_diff_truncated"] = len(raw_diff) > MAX_CHANGELOG_DIFF_LINES

    has_prior_snapshot = isinstance(old_lines, list) or isinstance(old_prefixes, list)
    has_current_snapshot = isinstance(new_lines, list) or isinstance(new_prefixes, list)
    either_truncated = bool(
        (isinstance(before, dict) and before.get("snapshot_truncated"))
        or (isinstance(after, dict) and after.get("snapshot_truncated"))
    )
    if (
        not out
        and has_prior_snapshot
        and has_current_snapshot
        and isinstance(before, dict)
        and isinstance(after, dict)
        and before.get("sha256") != after.get("sha256")
    ):
        out["change_outside_retained_snapshot"] = True
        if either_truncated:
            out["snapshot_truncated"] = True
    return out


def _change_reasons(state: str, before: dict | None, row: dict | None, drift: list[str]) -> list[str]:
    """Return ordered per-source reasons explaining why a ledger entry changed."""
    if state == "added":
        return ["new_source"]
    if state == "removed":
        return ["removed"]
    if state == "error":
        return ["status_changed"] if row and row.get("http_status") is not None else ["fetch_failed"]
    if before is None or row is None:
        return [state]
    reasons: list[str] = []
    if state == "reconfigured":
        reasons.append("reconfigured")
    if drift or (row.get("sha256") is not None and row["sha256"] != before.get("sha256")):
        reasons.append("hash_changed")
    if row.get("etag") != before.get("etag"):
        reasons.append("etag_changed")
    if row.get("last_modified") != before.get("last_modified"):
        reasons.append("last_modified_changed")
    if row.get("content_type") != before.get("content_type"):
        reasons.append("content_type_changed")
    if row.get("http_status") != before.get("http_status"):
        reasons.append("status_changed")
    return reasons or [state]


def capture(sources, previous, directory=None, *, ledger_path=None, store_snapshots=False):
    old = {}
    label = str(ledger_path) if ledger_path is not None else "previous ledger"
    if previous is not None:
        require(
            isinstance(previous, dict)
            and previous.get("result") in ("baseline", "comparison")
            and type(previous.get("version")) is int
            and isinstance(previous.get("sources"), list),
            f"Invalid previous capture in {label}",
        )
        if previous["version"] != VERSION:
            raise ValueError(
                f"{label} uses ledger version {previous['version']}, "
                f"this build writes {VERSION}; start a new baseline with a new --ledger"
            )
        if not previous["sources"]:
            raise ValueError(f"empty previous ledger in {label}")
        require(
            isinstance(previous.get("captured_at_utc"), str)
            and bool(previous["captured_at_utc"].strip()),
            f"missing or invalid captured_at_utc in {label}",
        )
        for row in previous["sources"]:
            if not isinstance(row, dict):
                raise ValueError(f"invalid previous source in {label}")
            if row.get("offline", False) != bool(directory):
                was = "offline" if row.get("offline") else "online"
                now = "offline" if directory else "online"
                raise ValueError(
                    f"{label} was captured {was}; this run is {now}. "
                    "Pass a different --ledger or move the old file."
                )
            for req_key in (
                "last_change_detected_at_utc",
                "etag",
                "last_modified",
                "content_type",
            ):
                if req_key not in row or (
                    row[req_key] is not None and not isinstance(row[req_key], str)
                ):
                    raise ValueError(
                        f"missing or invalid {req_key} for previous source in {label}"
                    )
            if (
                "error" in row
                or not isinstance(row.get("id"), str)
                or not re.fullmatch("[a-z0-9-]+", row["id"])
                or row["id"] in old
                or row.get("http_status") != (None if directory else 200)
                or not isinstance(row.get("sha256"), str)
                or not re.fullmatch("[0-9a-f]{64}", row["sha256"])
            ):
                raise ValueError(f"invalid previous source in {label}")
            verified = _fact_hashes(row.get("facts", []), ledger=True)
            if "excerpt_missing" in row:
                missing_ids = strings(row["excerpt_missing"], "missing evidence")
                require(verified.keys().isdisjoint(missing_ids), "Conflicting verified and missing evidence")
            old[row["id"]] = row

    rows: list[dict] = []
    changes = []
    for source in sources:
        if rows and directory is None:
            time.sleep(1.5)
        if store_snapshots:
            row = fetch(source, directory, store_snapshot=True)
        else:
            row = fetch(source, directory)
        rows.append(row)
        before = old.pop(row["id"], None)
        drift = []
        missing = row.get("excerpt_missing", [])
        if missing and before is None:
            row["error"] = "Missing fact evidence in initial snapshot"
        row["last_change_detected_at_utc"] = None
        if "error" in row:
            state = "error"
        elif previous is None:
            state = "baseline"
        elif before is None:
            state = "added"
        elif any(
            before.get(k) != row.get(k)
            for k in ("url", "scope", "marker", "member", "headers", "row_pattern")
        ):
            state = "reconfigured"
        else:
            row["last_change_detected_at_utc"] = before["last_change_detected_at_utc"]
            prior = _fact_hashes(before.get("facts", []), ledger=True)
            current = _fact_hashes(row.get("facts", []), ledger=True)
            prior_missing = set(before.get("excerpt_missing", []))
            changed = {key for key in prior.keys() & current.keys() if prior[key] != current[key]}
            restored = current.keys() & prior_missing
            drift = sorted(changed | restored | (set(missing) - prior_missing))
            if drift or row["sha256"] != before["sha256"]:
                state = "changed"
                row["last_change_detected_at_utc"] = row["checked_at_utc"]
            elif any(
                row[k] != before[k] for k in ("etag", "last_modified", "content_type")
            ):
                state = "headers_only"
            else:
                state = "unchanged"
        row["state"] = state
        if state not in {"baseline", "unchanged"}:
            change_entry = {
                "id": row["id"],
                "state": state,
                "previous": before,
                "change_reasons": _change_reasons(state, before, row, drift),
            }
            if state == "changed" and before is not None:
                diff_details = _compute_source_diff(before, row)
                if diff_details:
                    change_entry.update(diff_details)
            if drift:
                change_entry["evidence_hash_drift"] = drift
            if missing:
                change_entry["excerpt_missing"] = missing
            changes.append(change_entry)
    changes.extend(
        {
            "id": key,
            "state": "removed",
            "previous": row,
            "change_reasons": ["removed"],
        }
        for key, row in old.items()
    )
    failed = any(row["state"] == "error" for row in rows)
    return {
        "version": VERSION,
        "captured_at_utc": utc(),
        "previous_capture_utc": previous["captured_at_utc"] if previous else None,
        "result": "failed" if failed else "comparison" if previous else "baseline",
        "review_ids": []
        if failed
        else [r["id"] for r in rows if r["state"] == "changed"],
        "diff": changes,
        "sources": rows,
    }


def render_changelog(report, checksum=None):
    """Render a git-friendly Markdown diff/changelog for changed official standards & sources."""
    by_id = {row["id"]: row for row in report["sources"]}
    changed = [c for c in report["diff"] if c["state"] == "changed"]
    other_changes = [c for c in report["diff"] if c["state"] != "changed"]

    lines = [
        "# Source Freshness Changelog",
        "",
        f"- Captured: `{report['captured_at_utc']}`",
        f"- Previous capture: `{md(report['previous_capture_utc'] or 'none')}`",
        f"- Result: `{report['result']}`",
        f"- Sources checked: {len(report['sources'])}",
        f"- Content changes: {len(changed)}",
    ]
    if checksum:
        lines.append(f"- Ledger SHA-256: `{checksum}`")

    lines.extend(["", "## Content Changes", ""])
    if report["result"] == "baseline":
        lines.append(
            f"Baseline captured for {len(report['sources'])} source(s). "
            "Run again against this `--ledger` to generate diffs."
        )
    elif not changed:
        lines.append("No content changes detected.")
    else:
        for ch in changed:
            sid = ch["id"]
            cur = by_id.get(sid, {})
            prev = ch.get("previous") or {}
            title = cur.get("title") or sid
            url = cur.get("url") or ""
            lines.extend(
                [
                    f"### {md(title)} (`{md(sid)}`)",
                    "",
                    f"- URL: {md(url)}",
                    f"- Previous SHA-256: `{prev.get('sha256') or '-'}`",
                    f"- Current SHA-256: `{cur.get('sha256') or '-'}`",
                ]
            )
            for fact_id in ch.get("evidence_hash_drift", []):
                lines.append(f"- Changed fact evidence for {md(fact_id)}")
            for fact_id in ch.get("excerpt_missing", []):
                lines.append(f"- Missing fact evidence for {md(fact_id)}")
            added = ch.get("prefixes_added") or []
            removed = ch.get("prefixes_removed") or []
            if added or removed:
                lines.extend(["", "#### Prefix Changes", ""])
                if added:
                    total_a = ch.get("prefixes_added_total", len(added))
                    lines.append(f"- Added ({total_a}):")
                    for pfx in added:
                        lines.append(f"  - `+ {md(pfx)}`")
                    if total_a > len(added):
                        lines.append(f"  - `... and {total_a - len(added)} more added`")
                if removed:
                    total_r = ch.get("prefixes_removed_total", len(removed))
                    lines.append(f"- Removed ({total_r}):")
                    for pfx in removed:
                        lines.append(f"  - `- {md(pfx)}`")
                    if total_r > len(removed):
                        lines.append(f"  - `... and {total_r - len(removed)} more removed`")

            diff_lines = ch.get("unified_diff_lines") or []
            if diff_lines:
                lines.extend(["", "~~~~diff"])
                for dl in diff_lines:
                    lines.append(dl.replace("~~~~", "~ ~ ~ ~"))
                if ch.get("unified_diff_truncated"):
                    lines.append("... (unified diff truncated to bounded line limit)")
                lines.append("~~~~")
            elif not (added or removed):
                has_prev_snap = isinstance(prev.get("snapshot_lines"), list) or isinstance(
                    prev.get("snapshot_prefixes"), list
                )
                if ch.get("change_outside_retained_snapshot") or has_prev_snap:
                    lines.append(
                        "- Note: Change occurred outside retained snapshot window "
                        "(both prior and current bounded snapshots are present)."
                    )
                else:
                    lines.append(
                        "- Note: No prior text snapshot was stored in the baseline ledger; "
                        "current bounded snapshot is now recorded for future diffs."
                    )
            lines.append("")

    if other_changes:
        lines.extend(["", "## Other State Changes", ""])
        for ch in other_changes:
            prev = ch.get("previous")
            extra = f" (prior SHA-256 `{prev['sha256']}`)" if isinstance(prev, dict) and prev.get("sha256") else ""
            lines.append(f"- `{md(ch['id'])}` — `{ch['state']}`{extra}")

    return "\n".join(lines).rstrip() + "\n"


def render(report, checksum):
    lines = [
        "# Source freshness",
        "",
        f"Captured {report['captured_at_utc']}. Previous capture {md(report['previous_capture_utc'] or 'none')}.",
        "",
        f"JSON SHA-256 `{checksum}`",
        "",
        "## Changes",
        "",
        "Review changes against the underlying evidence. A capture time does not establish a publication date.",
        "",
    ]
    if not report["diff"]:
        lines.append(
            "No prior snapshot."
            if report["result"] == "baseline"
            else "No differences."
        )
    for change in report["diff"]:
        before = change["previous"]
        lines.append(
            f"- {md(change['id'])} - {change['state']}"
            + (f" (prior SHA-256 {before['sha256']})" if before else "")
        )
        for fact_id in change.get("evidence_hash_drift", []):
            lines.append(f"  - Changed fact evidence for {md(fact_id)}")
        for fact_id in change.get("excerpt_missing", []):
            lines.append(f"  - Missing fact evidence for {md(fact_id)}")
    for row in report["sources"]:
        lines.extend(
            [
                "",
                f"## {md(row['title'])}",
                "",
                md(row["url"]),
                "",
                f"- {row['state']} / "
                + ("offline" if row.get("offline") else f"HTTP {row['http_status']}")
                + f" / {row['checked_at_utc']}",
            ]
        )
        for key in ("content_type", "etag", "last_modified", "sha256"):
            lines.append(f"- {key} {md(row[key] or '-')}")
    return "\n".join(lines) + "\n"


def configure(parser):
    parser.add_argument(
        "--sources",
        type=Path,
        default=None,
        help="Source registry JSON (mutually exclusive with --preset)",
    )
    parser.add_argument(
        "--preset",
        choices=tuple(sorted(PRESETS)),
        default=None,
        help="Opt-in bundled source registry preset (e.g. official-docs); never runs automatically",
    )
    parser.add_argument(
        "--offline-dir",
        type=Path,
        help="Use local ID.html, ID.pdf, ID.zip, ID.json or ID.txt fixtures",
    )
    parser.add_argument("--check", action="store_true", help="Compare without writing")
    parser.add_argument(
        "--json-out",
        "--ledger",
        type=Path,
        default=Path("source_ledger.json"),
        help="Previous and next ledger",
    )
    parser.add_argument(
        "--md-out", type=Path, help="Markdown file (defaults to ledger with .md suffix)"
    )
    parser.add_argument(
        "--changelog-out",
        type=Path,
        default=None,
        help="Write a Markdown diff/changelog of changed sources (unified diff + JSON prefix deltas)",
    )


def run(args):
    preset = getattr(args, "preset", None)
    require(
        bool(args.sources) != bool(preset),
        "Specify exactly one of --sources <file> or --preset official-docs",
    )
    if preset:
        sources = load_preset_sources(preset)
    else:
        sources = load_sources(args.sources)
    path = args.json_out
    markdown = args.md_out or path.with_suffix(".md")
    changelog = getattr(args, "changelog_out", None)
    fixtures = (
        [fixture(s, args.offline_dir) for s in sources] if args.offline_dir else []
    )
    distinct(args.sources, path, markdown, changelog, *fixtures)
    previous = read_json(path) if path.exists() else None
    store_snapshots = bool(changelog or preset)
    report = capture(
        sources,
        previous,
        args.offline_dir,
        ledger_path=path,
        store_snapshots=store_snapshots,
    )
    if report["result"] == "failed":
        print(json.dumps(report, indent=2), file=sys.stderr)
        return 1
    if not args.check:
        data = pretty(report)
        require(len(data.encode()) <= 8 * 1024 * 1024, "Ledger exceeds size limit")
        checksum = sha(data.encode())
        outputs = {markdown: render(report, checksum), path: data}
        if changelog is not None:
            outputs[changelog] = render_changelog(report, checksum)
        publish(outputs)
    print(json.dumps(report, indent=2))
    return 0

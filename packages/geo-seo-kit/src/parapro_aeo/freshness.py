"""Compare public sources with a versioned, last-good ledger."""

import csv
import hashlib
import http.client
import io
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

LIMIT = 12 * 1024 * 1024
VERSION = 2  # Increment if digest semantics change.

MIME = {"main": "text/html", "pdf": "application/pdf", "zip_csv": "application/zip"}
ACCEPTED_MIMES = {
    "main": {"text/html", "application/xhtml+xml"},
    "pdf": {"application/pdf", "application/octet-stream"},
    "zip_csv": {
        "application/zip",
        "application/x-zip-compressed",
        "application/octet-stream",
    },
}
EXT = {"main": "html", "pdf": "pdf", "zip_csv": "zip"}


def utc():
    return (
        datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    )


def sha(data):
    return hashlib.sha256(data).hexdigest()


def load_sources(path):
    sources = read_json(path)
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
        }[scope]
        fields(source, ["id", "url", "title", "scope", *extra], label="source")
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
        if scope == "main":
            string(source["marker"], "marker")
        elif scope == "zip_csv":
            require(
                re.fullmatch(r"[\w.-]+\.csv", source["member"]),
                "Expected CSV file name",
            )
            require(strings(source["headers"], "headers"), "Missing CSV context")
            re.compile(string(source["row_pattern"], "row pattern").encode())
    return sources


class MainContent(HTMLParser):
    """Keep ordered main text and destinations. Ignore template metadata and scripts."""

    def __init__(self):
        super().__init__()
        self.parts = []
        self.active = self.finished = False
        self.skip = None
        self.depth = 0

    def handle_starttag(self, tag, attrs):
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


def digest(source, body):
    if source["scope"] == "main":
        parser = MainContent()
        try:
            parser.feed(body.decode("utf-8-sig"))
            parser.close()
        except (AssertionError, RecursionError, ValueError) as exc:
            raise ValueError("Malformed or excessively nested markup") from exc
        visible = " ".join(text for kind, text in parser.parts if kind == "text")
        if not parser.finished or source["marker"] not in visible:
            raise ValueError("incomplete or unexpected page")
        body = json.dumps(parser.parts, separators=(",", ":")).encode()
    elif source["scope"] == "pdf":
        if not body.startswith(b"%PDF-") or not body.rstrip().endswith(b"%%EOF"):
            raise ValueError("invalid or truncated PDF")
    else:
        body = selected_table(source, body)
    return sha(body)


def fixture(source, directory):
    path = directory / (source["id"] + "." + EXT[source["scope"]])
    require(
        path.resolve().parent == directory.resolve(),
        "Fixture outside offline directory",
    )
    return path


def fetch(source, directory=None):
    row = {
        **source,
        "http_status": None,
        "etag": None,
        "last_modified": None,
        "content_type": None,
        "sha256": None,
    }
    try:
        if directory:
            body = read_bytes(fixture(source, directory), LIMIT)
            row.update(content_type=MIME[source["scope"]], offline=True)
        else:
            deadline = time.monotonic() + 30.0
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
        row["sha256"] = digest(source, body)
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


def capture(sources, previous, directory=None, *, ledger_path=None):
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
            old[row["id"]] = row

    rows: list[dict] = []
    changes = []
    for source in sources:
        if rows and directory is None:
            time.sleep(1.5)
        row = fetch(source, directory)
        rows.append(row)
        before = old.pop(row["id"], None)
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
            if row["sha256"] != before["sha256"]:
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
            changes.append({"id": row["id"], "state": state, "previous": before})
    changes.extend(
        {"id": key, "state": "removed", "previous": row} for key, row in old.items()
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
        "--sources", type=Path, required=True, help="Source registry JSON"
    )
    parser.add_argument(
        "--offline-dir", type=Path, help="Use local ID.html, ID.pdf or ID.zip fixtures"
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


def run(args):
    sources = load_sources(args.sources)
    path = args.json_out
    markdown = args.md_out or path.with_suffix(".md")
    fixtures = (
        [fixture(s, args.offline_dir) for s in sources] if args.offline_dir else []
    )
    distinct(args.sources, path, markdown, *fixtures)
    previous = read_json(path) if path.exists() else None
    report = capture(sources, previous, args.offline_dir, ledger_path=path)
    if report["result"] == "failed":
        print(json.dumps(report, indent=2), file=sys.stderr)
        return 1
    if not args.check:
        data = pretty(report)
        require(len(data.encode()) <= 8 * 1024 * 1024, "Ledger exceeds size limit")
        publish({markdown: render(report, sha(data.encode())), path: data})
    print(json.dumps(report, indent=2))
    return 0

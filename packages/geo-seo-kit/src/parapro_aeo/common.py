"""Strict inputs and atomic publication shared by the six commands."""

import json
import math
import os
import re
import tempfile
from argparse import ArgumentParser
from pathlib import Path
from urllib.parse import unquote

MAX_BYTES = 8 * 1024 * 1024


def require(condition, message):
    if not condition:
        raise ValueError(message)


def fields(obj, required, optional=(), label="object"):
    require(isinstance(obj, dict), f"Expected {label} object")
    missing = set(required) - obj.keys()
    extra = obj.keys() - set(required) - set(optional)
    require(not missing, f"{label} missing {sorted(missing)}")
    require(not extra, f"{label} unknown fields {sorted(extra)}")


def string(value, label):
    require(isinstance(value, str) and value.strip(), f"Expected nonempty {label}")
    return value


def strings(values, label):
    require(isinstance(values, list), f"Expected array for {label}")
    for item in values:
        string(item, label)
    require(len(set(values)) == len(values), f"Duplicate values for {label}")
    return values


def read_bytes(path, limit=MAX_BYTES):
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    require(len(data) <= limit, f"{path} exceeds size limit")
    return data


def read_text(path):
    try:
        return read_bytes(path).decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError(
            f"{path} is not UTF-8. Re-save it as UTF-8 "
            "(PowerShell: `... | Out-File -Encoding utf8 FILE`)."
        ) from exc


def invalid_constant(value):
    raise ValueError("Nonstandard JSON number")


def finite_float(value):
    num = float(value)
    require(math.isfinite(num), "Nonstandard JSON number")
    return num


def decode_json(text, source="input"):
    def unique(pairs):
        obj = dict(pairs)
        require(len(obj) == len(pairs), f"{source} has repeated JSON key")
        return obj

    return json.loads(
        text,
        object_pairs_hook=unique,
        parse_constant=invalid_constant,
        parse_float=finite_float,
    )


def read_json(path):
    return decode_json(read_text(path), path)


def pretty(report):
    return json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n"


def distinct(*paths):
    resolved = [p.resolve() for p in paths if p is not None]
    require(
        len(resolved) == len(set(resolved)), "Choose distinct input and output paths"
    )


def stage(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        staged = Path(temp.name)
        try:
            temp.write(data)
            temp.flush()
            os.fsync(temp.fileno())
        except BaseException:
            temp.close()
            staged.unlink(missing_ok=True)
            raise
    return staged


def is_linked(path):
    return path.is_symlink() or getattr(path, "is_junction", lambda: False)()


def check_output_parents(root, path):
    """Reject linked directories below the chosen destination before creating files."""
    current = root
    for part in path.relative_to(root).parent.parts:
        current /= part
        require(not is_linked(current), f"Refusing linked output directory: {current}")


def publish(files):
    """Stage all outputs, commit in order, restore previous files on failure."""
    staged, backups, committed = {}, {}, []
    for path in files:
        require(not is_linked(path), f"Refusing linked output path: {path}")
        require(not path.is_dir(), f"Output path is a directory: {path}")
    try:
        for path, data in files.items():
            staged[path] = stage(path, data.encode("utf-8"))
            if path.exists():
                backups[path] = stage(path, path.read_bytes())
        for path, temp in staged.items():
            os.replace(temp, path)
            committed.append(path)
    except BaseException:
        for path in reversed(committed):
            if path in backups:
                os.replace(backups[path], path)
            else:
                path.unlink(missing_ok=True)
        raise
    finally:
        for temp in (*staged.values(), *backups.values()):
            temp.unlink(missing_ok=True)


def report_options(parser: ArgumentParser, csv=False):
    parser.add_argument("--json-out", type=Path, help="Write a JSON report")
    parser.add_argument("--md-out", type=Path, help="Write a Markdown report")
    if csv:
        parser.add_argument("--csv-out", type=Path, help="Write a CSV report")


def emit(args, report, markdown, csv=None, *, inputs=()):
    outputs = [
        (args.md_out, markdown),
        (getattr(args, "csv_out", None), csv),
        (args.json_out, pretty(report)),
    ]
    out_paths = [p for p, _ in outputs if p is not None]
    distinct(*out_paths)
    in_resolved = {p.resolve() for p in inputs if p is not None}
    require(
        all(p.resolve() not in in_resolved for p in out_paths),
        "Choose distinct input and output paths",
    )
    files = {p: content for p, content in outputs if p}
    if files:
        publish(files)
    else:
        print(json.dumps(report, indent=2, allow_nan=False))


def md(value):
    cleaned = re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]", "", str(value))
    value = (
        " ".join(cleaned.split())
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )
    return re.sub(r"([\\|*_\x60\[\]])", r"\\\1", value)


def restricted(value, terms):
    import unicodedata
    from html import unescape

    value = unicodedata.normalize("NFKC", unescape(unquote(value))).casefold()
    return any(unicodedata.normalize("NFKC", t).casefold() in value for t in terms)


def redact(value, terms):
    if not terms:
        return value
    if isinstance(value, str):
        return "[redacted]" if restricted(value, terms) else value
    if isinstance(value, dict):
        # Preserve schema keys even when a term happens to match a field name.
        return {
            (
                redact(k, terms)
                if k.lower().startswith(("https://", "http://"))
                else k
            ): redact(v, terms)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [redact(v, terms) for v in value]
    return value

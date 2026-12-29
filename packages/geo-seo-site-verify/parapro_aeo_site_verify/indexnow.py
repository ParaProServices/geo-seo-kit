"""Check IndexNow ownership evidence and preview a submission without sending it."""

import re
from urllib.parse import urlsplit


def validate(facade, url, key, location, dry_run, *, allow_private):
    """Validate the key and its origin before Site can issue even a robots request."""
    if type(dry_run) is not bool:
        raise facade.Refused("indexnow_dry_run must be a boolean")
    if key is not None and (not isinstance(key, str) or not re.fullmatch(facade.KEY, key)):
        raise facade.Refused("invalid IndexNow key format")
    if location is None:
        return None
    if not key:
        raise facade.Refused("IndexNow keyLocation requires an IndexNow key")
    origin = urlsplit(facade.clean_url(url, allow_private=allow_private))
    try:
        target = facade.clean_url(
            location, origin.netloc, allow_private=allow_private, expected_scheme=origin.scheme,
        )
        if "?" in location or "#" in location or target.endswith("/"):
            raise ValueError
    except ValueError:
        raise facade.Refused("expected an absolute same-origin IndexNow key file URL without query or fragment") from None
    return target


def check(facade, site, key, location, dry_run):
    """Report the key GET separately from hypothetical submission responses."""
    result = {"checked": False}
    if key:
        key_url = location or f"{site.root}/{key}.txt"
        directory = urlsplit(key_url).path.rpartition("/")[0] + "/"
        in_scope = facade.normalized(urlsplit(site.seed).path).startswith(facade.normalized(directory))
        response = site.fetch(key_url, redirects=0)
        matches = response.ok and response.body.removeprefix(b"\xef\xbb\xbf").strip() == key.encode("ascii")
        result.update(
            response.summary(), checked=True, option=2 if location else 1,
            matches=matches, in_scope=in_scope,
        )
    if dry_run:
        result["dry_run"] = {
            "submitted": False,
            "ready": bool(result.get("matches") and result.get("in_scope")),
            "method": "POST",
            "payload": {
                "host": site.host,
                "key": "[redacted]" if key else "[required]",
                **({"keyLocation": "[redacted]"} if location else {}),
                "urlList": [site.seed],
            },
            "status_codes": {
                "200": "Submission received. Indexing is not guaranteed.",
                "202": "Submission accepted. Key validation is pending.",
                "403": "Ownership check failed. Check for a missing file or a mismatched key.",
                "422": "Invalid URL host or key format. Check the host, key scope and protocol requirements.",
            },
        }
    return result

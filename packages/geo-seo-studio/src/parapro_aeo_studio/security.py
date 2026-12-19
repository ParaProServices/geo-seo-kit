"""Loopback HTTP policy shared by the CLI and request handlers."""

import hmac
import re
import secrets

MIN_TOKEN_LEN = 32
HOST = "127.0.0.1"
STATIC = {
    "/": ("index.html", "text/html"),
    "/static/app.js": ("app.js", "text/javascript"),
    "/static/app.css": ("app.css", "text/css"),
}
HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; "
        "img-src 'none'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


def generate_session_token():
    return secrets.token_urlsafe(32)


def validate_token(token):
    if (
        not isinstance(token, str)
        or len(token) < MIN_TOKEN_LEN
        or not re.fullmatch(r"[a-zA-Z0-9._~+/-]+=*", token)
    ):
        raise ValueError("A valid ASCII Bearer token of at least 32 characters is required")
    return token.encode("ascii")


def validate_origin(origin):
    match = re.fullmatch(r"http://(?:127\.0\.0\.1|localhost):([1-9][0-9]{0,4})", origin)
    if not match or int(match[1]) > 65535:
        raise ValueError("Expected a loopback HTTP origin with an explicit port")
    return origin


def authenticated(headers, token):
    values = headers.get_all("Authorization", [])
    if len(values) != 1 or "X-Geo-Seo-Token" in headers:
        return False
    value = values[0]
    if not value.startswith("Bearer ") or not value.isascii():
        return False
    return hmac.compare_digest(value[7:].encode("ascii"), token)


def validate_ttl(value):
    if type(value) not in (int, float) or not 5 <= value <= 3600:
        raise ValueError("proposal_ttl_seconds must be a number from 5 to 3600")
    return value

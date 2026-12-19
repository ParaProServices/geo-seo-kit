"""Late-bound network dependencies for the public HTTPS tools."""

from parapro_aeo.bounded import https
from parapro_aeo.bounded.https import (
    AI_CRAWLERS as AI_CRAWLERS,
    CALL_TIMEOUT,
    TIMEOUT,
    PinnedHTTPS,
    MAX_REDIRECTS as MAX_REDIRECTS,
    Response as Response,
    _DeadlineSocket as _DeadlineSocket,
    ai_crawler_status as ai_crawler_status,
    allowed as allowed,
    parse_url as parse_url,
    public_ip as public_ip,
    resolve as resolve,
)


def read_body(response, limit, deadline=None):
    return https.read_body(response, limit, deadline, timeout=TIMEOUT)


def request(parts, limit, deadline=None):
    return https.request(
        parts,
        limit,
        deadline,
        connection=PinnedHTTPS,
        call_timeout=CALL_TIMEOUT,
        timeout=TIMEOUT,
    )


def follow(url, policies=None):
    return https.follow(url, policies, send=request)


def fetch(url):
    return https.fetch(url, send=request, call_timeout=CALL_TIMEOUT)

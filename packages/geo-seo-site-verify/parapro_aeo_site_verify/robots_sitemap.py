"""Site verification robots sitemap."""

import re
import xml.etree.ElementTree as ET
from collections import Counter, deque
from dataclasses import dataclass, field
from datetime import timedelta, timezone
from urllib.parse import quote

from .ai_preferences import read_robots_preferences, summarize_ai_preferences
from . import BOT, DEFAULT_BUDGET_SECONDS, DEFAULT_MAX_SITEMAPS, DEFAULT_MAX_SITEMAP_URLS


def normalized(path):
    def decode(match):
        c = chr(int(match[1], 16))
        return c if c.isascii() and (c.isalnum() or c in "-._~") else match[0].upper()

    return re.sub(
        r"%([a-fA-F0-9]{2})", decode, quote(path, safe="/?%:@!$&'()*+,;=-._~")
    )


def matches(pattern, target):
    # Literal searches between stars avoid user-controlled regular expressions.
    end = pattern.endswith("$")
    chunks = pattern.removesuffix("$").split("*")
    if len(chunks) == 1:
        return target == chunks[0] if end else target.startswith(chunks[0])
    if not target.startswith(chunks[0]):
        return False
    offset = len(chunks[0])
    if end:
        suffix = chunks.pop()
        if not target.endswith(suffix):
            return False
        target = target[: len(target) - len(suffix)]
    for part in chunks[1:]:
        offset = target.find(part, offset)
        if offset < 0:
            return False
        offset += len(part)
    return offset <= len(target)


def _parse_policy_kv(raw):
    out = {}
    for part in (raw or "").split(","):
        if "=" not in part:
            continue
        k, _, v = part.partition("=")
        k_norm = k.strip().lower()
        v_norm = v.strip().lower()
        if k_norm and v_norm:
            out[k_norm] = v_norm
    return out


def _parse_policy_directive(facade, raw):
    text = (raw or "").strip()
    path_prefix = "/"
    if text.startswith("/"):
        parts = text.split(None, 1)
        if len(parts) == 2:
            path_prefix = facade.normalized(parts[0])
            text = parts[1]
    return path_prefix, facade._parse_policy_kv(text)


class Robots:
    def __init__(self, body, host=None, *, allow_private=False, expected_scheme=None):
        self.groups = []
        self._delays = []
        self._signal_entries = []
        self._usage_entries = []
        agents, rules = [], []
        # A preference line ends an agent list too, but only for the preferences themselves.
        preference_agents, preference_list_closed = [], False
        self.sitemaps = 0
        self.sitemap_urls = []
        self.sitemap_urls_truncated = False
        self.rejected_sitemap_declarations = 0
        for line in body.splitlines():
            key, sep, value = line.partition("#")[0].partition(":")
            key, value = key.strip().lower(), value.strip()
            if not sep:
                continue
            if key in ("allow", "disallow", "content-signal", "content-usage"):
                preference_list_closed = True
            if key == "user-agent" and value:
                # RFC 9309 §2.2.4: only allow/disallow rules terminate a group's agent list.
                if rules:
                    self.groups.append((agents, rules))
                    agents, rules = [], []
                agents.append(value.lower())
                if preference_list_closed:
                    preference_agents, preference_list_closed = [], False
                preference_agents.append(value.lower())
            elif key in ("allow", "disallow") and agents:
                rules.append((key, self.facade.normalized(value)))
            elif key == "crawl-delay" and agents:
                self._delays.append((agents, self.facade.normalized(value)))
            elif key == "content-signal" and value:
                prefix, kv = self.facade._parse_policy_directive(value)
                if kv:
                    self._signal_entries.append((preference_agents or ["*"], prefix, kv))
            elif key == "content-usage" and value:
                prefix, kv = self.facade._parse_policy_directive(value)
                if kv:
                    self._usage_entries.append((preference_agents or ["*"], prefix, kv))
            elif key == "sitemap" and value:
                self.sitemaps += 1
                if host is not None:
                    try:
                        cleaned = self.facade.clean_url(
                            value,
                            host,
                            allow_private=allow_private,
                            expected_scheme=expected_scheme,
                        )
                        if cleaned not in self.sitemap_urls:
                            if len(self.sitemap_urls) < 20:
                                self.sitemap_urls.append(cleaned)
                            else:
                                self.sitemap_urls_truncated = True
                    except self.facade.Refused:
                        self.rejected_sitemap_declarations += 1
        self.groups.append((agents, rules))
        self._preferences = read_robots_preferences(body)
        self.content_signals = self.signals_for("/", "*")
        self.content_usage = self.usage_for("/", "*")

    def rules(self, bot):
        name = bot.lower()
        if not any(name in agents for agents, _ in self.groups):
            name = "*"
        return [
            rule for agents, rules in self.groups if name in agents for rule in rules
        ]

    def _resolve_policy_entries(self, entries, path, bot):
        norm_path = self.facade.normalized(path or "/")
        name = bot.lower()
        # A crawler with its own group never uses the * group, even when its group has no signals.
        has_specific = any(name in agents for agents, _ in self.groups)
        target_agent = name if has_specific else "*"
        matched = [
            (prefix, kv)
            for agents, prefix, kv in entries
            if target_agent in agents and norm_path.startswith(prefix)
        ]
        # Longer path prefix overrides shorter prefix; later directive at same specificity wins.
        out = {}
        best_len = {}
        for prefix, kv in matched:
            plen = len(prefix)
            for k, v in kv.items():
                if plen >= best_len.get(k, -1):
                    out[k] = v
                    best_len[k] = plen
        return out

    def signals_for(self, path="/", bot="*"):
        return self._resolve_policy_entries(self._signal_entries, path, bot)

    def usage_for(self, path="/", bot="*"):
        return self._resolve_policy_entries(self._usage_entries, path, bot)

    def ai_preferences(self, path="/"):
        """One answer per class of AI use at this path, or {} when the file states none."""
        target = self.facade.normalized(path)

        def rank(pattern):
            encoded = self.facade.normalized(pattern)
            if encoded.startswith("*"):
                encoded = "/" + encoded
            return len(encoded) if self.facade.matches(encoded, target) else -1

        return summarize_ai_preferences(
            self._preferences, rank, lambda bot: self.allows(path, bot)
        )

    def allows(self, path, bot=BOT):
        path = self.facade.normalized(path)
        best = (-1, True)
        for key, pattern in self.rules(bot):
            if key not in ("allow", "disallow") or not pattern:
                continue
            match_pattern = "/" + pattern if pattern.startswith("*") else pattern
            if match_pattern.startswith("/") and self.facade.matches(match_pattern, path):
                best = max(best, (len(pattern), key == "allow"))
        return best[1]

    def delay(self, bot=BOT):
        name = bot.lower()
        has_group = any(name in agents for agents, _ in self.groups)
        target_agent = name if has_group else "*"
        return max(
            (
                float(s)
                for agents, s in self._delays
                if target_agent in agents and re.fullmatch(r"\d+(?:\.\d+)?", s)
            ),
            default=0,
        )


def _parse_sitemap_locs_detailed(facade,
    r, host, *, allow_private=False, expected_scheme=None, max_urls=DEFAULT_MAX_SITEMAP_URLS,
    max_children=None, known_sitemaps=(), lastmod_by_url=None,
):
    if not r.ok:
        return {
            "kind": None,
            "urls": [],
            "truncated": False,
            "entries": 0,
            "missing_locations": 0,
            "rejected_locations": 0,
            "error": r.error or f"HTTP {r.status}",
        }
    try:
        xml = r.body.decode("utf-8-sig")
        if re.search(r"<!\s*(?:DOCTYPE|ENTITY)\b", xml, re.I) or "\x00" in xml:
            return {
                "kind": None,
                "urls": [],
                "truncated": False,
                "entries": 0,
                "missing_locations": 0,
                "rejected_locations": 0,
                "error": "invalid or unsupported sitemap",
            }
        tree = ET.fromstring(xml)
        kind = tree.tag.split("}")[-1]
        if kind not in ("urlset", "sitemapindex"):
            return {
                "kind": None,
                "urls": [],
                "truncated": False,
                "entries": 0,
                "missing_locations": 0,
                "rejected_locations": 0,
                "error": "invalid or unsupported sitemap",
            }
        tag_name = "url" if kind == "urlset" else "sitemap"
        nodes = tree.findall("{*}" + tag_name)
        urls = []
        is_index = kind == "sitemapindex"
        limit = max_children if is_index and max_children is not None else max_urls
        seen = set(known_sitemaps) if is_index else set()
        truncated = False
        missing_locs = 0
        rejected_locs = 0
        for node in nodes:
            loc = (node.findtext("{*}loc") or "").strip()
            if not loc:
                missing_locs += 1
                continue
            try:
                cleaned = facade.clean_url(
                    loc,
                    host,
                    allow_private=allow_private,
                    expected_scheme=expected_scheme,
                )
            except facade.Refused:
                rejected_locs += 1
                continue
            if is_index:
                if cleaned == r.url:
                    rejected_locs += 1
                    continue
                if cleaned in seen:
                    continue
                seen.add(cleaned)
            if len(urls) >= limit:
                truncated = True
                break
            urls.append(cleaned)
            if not is_index and lastmod_by_url is not None:
                raw_date = (node.findtext("{*}lastmod") or "").strip()
                if raw_date and facade.valid_date(raw_date):
                    facade._merge_lastmod_maps(lastmod_by_url, {facade._norm_canonical_url(cleaned): raw_date})
        err = None
        if not nodes or missing_locs > 0:
            err = "missing sitemap entries or locations"
        elif rejected_locs > 0:
            err = f"rejected {rejected_locs} invalid or off-host sitemap location(s)"
        return {
            "kind": kind,
            "urls": urls,
            "truncated": truncated,
            "entries": len(nodes),
            "missing_locations": missing_locs,
            "rejected_locations": rejected_locs,
            "error": err,
        }
    except (ET.ParseError, ValueError, LookupError):
        return {
            "kind": None,
            "urls": [],
            "truncated": False,
            "entries": 0,
            "missing_locations": 0,
            "rejected_locations": 0,
            "error": "invalid or unsupported sitemap",
        }


def _parse_sitemap_locs(facade, r, host, *, allow_private=False, expected_scheme=None, max_urls=DEFAULT_MAX_SITEMAP_URLS):
    parsed = facade._parse_sitemap_locs_detailed(
        r,
        host,
        allow_private=allow_private,
        expected_scheme=expected_scheme,
        max_urls=max_urls,
    )
    return parsed["kind"], parsed["urls"], parsed["truncated"]


def _sitemap_same_host_urls(facade, r, host, *, allow_private=False, expected_scheme=None):
    kind, urls, _ = facade._parse_sitemap_locs(
        r, host, allow_private=allow_private, expected_scheme=expected_scheme
    )
    return urls if kind == "urlset" else []


def _merge_lastmod_maps(facade, target, incoming):
    for norm_url, raw_d in (incoming or {}).items():
        cal, dt = facade._parse_iso_calendar_date(raw_d)
        if cal is None:
            continue
        dt_rank = (
            dt.timestamp()
            if dt is not None and dt.tzinfo is not None
            else (dt.replace(tzinfo=timezone.utc).timestamp() if dt is not None else float("-inf"))
        )
        prev_raw = target.get(norm_url)
        if prev_raw is None:
            target[norm_url] = raw_d
            continue
        prev_cal, prev_dt = facade._parse_iso_calendar_date(prev_raw)
        if prev_cal is None:
            target[norm_url] = raw_d
            continue
        prev_rank = (
            prev_dt.timestamp()
            if prev_dt is not None and prev_dt.tzinfo is not None
            else (prev_dt.replace(tzinfo=timezone.utc).timestamp() if prev_dt is not None else float("-inf"))
        )
        if (cal, dt_rank, raw_d) > (prev_cal, prev_rank, prev_raw):
            target[norm_url] = raw_d


def _validate_sitemap_limits(facade, max_sitemaps, max_sitemap_urls):
    for name, value in (("max_sitemaps", max_sitemaps), ("max_sitemap_urls", max_sitemap_urls)):
        spec = facade.OPTIONS[name]
        if type(value) is not int or not spec["minimum"] <= value <= spec["maximum"]:
            raise facade.Refused(f"{name} must be {spec['minimum']} to {spec['maximum']}")


@dataclass
class _SitemapAudit:
    urls: list = field(default_factory=list)
    lastmod_by_url: dict = field(default_factory=dict)
    reports: list = field(default_factory=list)
    errors: list = field(default_factory=list)

    def record_error(self, url, error, *, missing=0, rejected=0):
        self.errors.append({
            "url": url, "error": error, "missing_locations": missing, "rejected_locations": rejected,
        })


def _expand_sitemap_urls(facade, site, *, max_sitemaps, max_sitemap_urls):
    """Read each declared file once, sharing a depth-one fan-out budget."""
    audit = _SitemapAudit()
    policy = site.policy
    roots = (policy and policy.sitemap_urls) or [site.root + "/sitemap.xml"]
    if policy and policy.sitemap_urls_truncated:
        audit.record_error(site.root + "/robots.txt", "robots.txt sitemap declaration limit reached")
    if policy and policy.rejected_sitemap_declarations:
        rejected = policy.rejected_sitemap_declarations
        audit.record_error(
            site.root + "/robots.txt",
            f"rejected {rejected} invalid or off-host Sitemap declaration(s) in robots.txt",
            rejected=rejected,
        )
    pending = deque((url, False) for url in roots)
    scheduled = set(roots)
    remaining_children = max_sitemaps
    while pending:
        url, is_child = pending.popleft()
        if site.stopped and audit.reports:
            audit.record_error(url, site.stopped)
            break
        if len(audit.urls) >= max_sitemap_urls:
            audit.record_error(url, "max_sitemap_urls reached")
            break
        response = site.fetch(url)
        audit.reports.append({**facade.sitemap(response), "url": url})
        parsed = facade._parse_sitemap_locs_detailed(
            response, site.host, allow_private=site.allow_private, expected_scheme=site.scheme,
            max_urls=max_sitemap_urls - len(audit.urls), max_children=remaining_children,
            known_sitemaps=scheduled, lastmod_by_url=audit.lastmod_by_url,
        )
        if parsed["error"]:
            audit.record_error(
                url, parsed["error"], missing=parsed["missing_locations"], rejected=parsed["rejected_locations"],
            )
        if parsed["kind"] == "urlset":
            audit.urls.extend(parsed["urls"])
            if parsed["truncated"]:
                audit.record_error(url, "max_sitemap_urls reached")
                break
        elif parsed["kind"] == "sitemapindex":
            if is_child:
                audit.record_error(url, "nested sitemap index exceeds the depth limit")
                continue
            if parsed["truncated"]:
                audit.record_error(url, "max_sitemaps reached")
            children = parsed["urls"]
            remaining_children -= len(children)
            scheduled.update(children)
            pending.extendleft((child, True) for child in reversed(children))
    return audit


def _probe_sitemap(
    facade,
    check_orphans,
    check_sitemap_urls,
    max_sitemaps,
    max_sitemap_urls,
    site,
    crawl_truncated,
    linked_targets,
    robots_skipped,
    status_by_url,
    error_by_url,
):
    orphan_sitemap_urls = []
    broken_sitemap_urls = []
    sitemap_robots_disallowed = []
    sitemap_complete = True
    listed_urls = set()
    sitemap_probes = []
    audit = _SitemapAudit()
    if (check_orphans or check_sitemap_urls) and not site.stopped:
        audit = facade._expand_sitemap_urls(
            site, max_sitemaps=max_sitemaps, max_sitemap_urls=max_sitemap_urls,
        )
        sitemap_complete = not audit.errors
        listed_urls.update(audit.urls)
        unique_sm = sorted(listed_urls)
        if check_orphans and not crawl_truncated:
            orphan_sitemap_urls = [u for u in unique_sm if u not in linked_targets][:200]
        probed = 0
        for sm_u in unique_sm:
            if site.policy is not None and not site.policy.allows(facade._url_path_query(sm_u)):
                sitemap_robots_disallowed.append(sm_u)
                robots_skipped.add(sm_u.partition("?")[0])
                continue
            if sm_u in status_by_url:
                st = status_by_url[sm_u]
                err = error_by_url.get(sm_u, "")
                if err == "robots denied":
                    sitemap_robots_disallowed.append(sm_u)
                    continue
                if (400 <= st < 600) or err:
                    broken_sitemap_urls.append(
                        {"url": sm_u, "status": st or None, **({"error": err} if err else {})}
                    )
                continue
            if not check_sitemap_urls or probed >= 50 or site.stopped:
                if check_sitemap_urls:
                    sitemap_complete = False
                continue
            probed += 1
            r_sm = site.fetch(sm_u)
            if r_sm.url == sm_u and r_sm.ok:
                probe, _ = facade.read_page(r_sm, allow_private=site.allow_private)
                sitemap_probes.append(probe)
            status_by_url[sm_u] = r_sm.status
            error_by_url[sm_u] = r_sm.error
            if r_sm.error == "robots denied":
                sitemap_robots_disallowed.append(sm_u)
                robots_skipped.add(r_sm.url.partition("?")[0])
                continue
            if (400 <= r_sm.status < 600) or r_sm.error:
                broken_sitemap_urls.append(
                    {"url": sm_u, "status": r_sm.status or None, "error": r_sm.error or None}
                )
    elif (check_orphans or check_sitemap_urls) and site.stopped:
        sitemap_complete = False
    return (
        audit, broken_sitemap_urls, listed_urls, orphan_sitemap_urls,
        sitemap_complete, sitemap_probes, sitemap_robots_disallowed,
    )


def _hreflang_links(page):
    """Only valid alternates participate in self and return-link checks."""
    for link in page.get("alternate", ()):
        if link.get("valid", True) and link.get("hreflang") and link.get("href"):
            yield link["href"], link["hreflang"]
    for link in page.get("discovery_links", ()):
        if (
            link.get("valid", True) and link.get("hreflang") and link.get("url")
            and "alternate" in link["rel"].lower().split()
        ):
            yield link["url"], link["hreflang"]


def _canonical_target(page):
    declarations = page.get("canonical_declarations") or ()
    if page.get("canonical_truncated") or any(not decl["valid"] for decl in declarations):
        return None
    targets = {decl["href"] for decl in declarations}
    # A conflict has its own finding. Don't choose an arbitrary branch to follow.
    return targets.pop() if len(targets) == 1 else None


def _canonical_paths(edges):
    """Walk chains from their roots first, then any isolated cycles."""
    chains, loops = [], []
    seen = set()
    cycles = set()
    destinations = set(edges.values())
    for start in sorted(edges, key=lambda url: url in destinations):
        if start in seen:
            continue
        path = []
        positions = {}
        current = start
        while current in edges and current not in positions:
            positions[current] = len(path)
            path.append(current)
            current = edges[current]
        seen.update(path)
        path.append(current)
        if current in positions:
            loop = path[positions[current]:]
            key = frozenset(loop)
            if key not in cycles:
                cycles.add(key)
                loops.append(loop)
            path = path[:positions[current] + 1]
        if len(path) >= 3:
            chains.append(path)
    return chains, loops


class _LinkedPages:
    """Share observed responses, including redirects, across bounded page checks."""

    def __init__(self, site):
        self.site = site
        self.facade = site.facade
        self.status = {}
        self.errors = {}
        self.robots_skipped = set()
        self.documents = {}
        self.aliases = {}
        self.incomplete = set()
        self.alternates = {}

    def record(self, response, info):
        final = response.url
        aliases = {final, response.requested_url or final}
        aliases.update(hop["from"] for hop in response.redirect_chain)
        for url in aliases:
            self.status[url] = response.status
            self.errors[url] = response.error
        if response.error == "robots denied":
            self.robots_skipped.add(final.partition("?")[0])
        if response.ok and not info.get("error"):
            self.documents[final] = info
            for url in aliases:
                self.aliases[url] = final

    def _same_site(self, url):
        try:
            return self.facade.clean_url(
                url, self.site.host, allow_private=self.site.allow_private,
                expected_scheme=self.site.scheme,
            )
        except self.facade.Refused:
            return None

    def _probe(self, target, pending):
        if target in self.status or self.site.stopped:
            return
        response = self.site.fetch(target)
        info, _ = self.facade.read_page(response, allow_private=self.site.allow_private)
        if response.ok and not info.get("error") and response.url not in self.documents:
            pending.append(info)
        self.record(response, info)

    def inspect(self, *, follow_canonicals):
        pending = deque(self.documents.values())
        canonical_probes = 0
        while pending:
            page = pending.popleft()
            source = page["url"]
            if page.get("alternate_truncated"):
                self.incomplete.add("hreflang_limit_reached")
            for href, lang in _hreflang_links(page):
                target = self._same_site(href)
                if not target or self.aliases.get(target, target) == source:
                    continue
                edge = (target, lang, source)
                if edge in self.alternates:
                    continue
                if len(self.alternates) >= 30:
                    self.incomplete.add("hreflang_limit_reached")
                    break
                self.alternates[edge] = None
                self._probe(target, pending)
            if not follow_canonicals:
                continue
            if page.get("canonical_truncated"):
                self.incomplete.add("canonical_limit_reached")
            href = _canonical_target(page)
            target = self._same_site(href) if href else None
            if target and target not in self.status and not self.site.stopped:
                if canonical_probes >= 30:
                    self.incomplete.add("canonical_limit_reached")
                    continue
                canonical_probes += 1
                self._probe(target, pending)
        # Evaluate after all probes so later redirects can resolve earlier aliases.
        report = self._hreflang_report()
        if follow_canonicals:
            report.update(self._canonical_report())
        return report

    def _has_unresolved_same_site_alternate(self, page):
        for url, _ in _hreflang_links(page):
            target = self._same_site(url)
            if target is None or target == page["url"] or target in self.aliases:
                continue
            # An unprobed, robots-denied, or transport-errored same-site URL could still be a redirect alias.
            if target not in self.status or self.errors.get(target):
                return True
        return False

    def _hreflang_report(self):
        declared = {}
        unresolved = {}
        missing_self, broken, missing_return = [], [], []
        for source, page in self.documents.items():
            if page.get("alternate_truncated"):
                continue
            targets = {self.aliases.get(url, url) for url, _ in _hreflang_links(page)}
            declared[source] = targets
            has_unresolved = self._has_unresolved_same_site_alternate(page)
            unresolved[source] = has_unresolved
            if targets and source not in targets:
                if has_unresolved:
                    self.incomplete.add("hreflang_target_unverified")
                else:
                    missing_self.append(source)
        for target, lang, source in self.alternates:
            status = self.status.get(target)
            error = self.errors.get(target)
            final = self.aliases.get(target, target)
            if error == "robots denied":
                continue
            if error:
                self.incomplete.add("hreflang_target_unverified")
            if error or (status is not None and status >= 400):
                broken.append({
                    "url": target, "hreflang": lang, "found_on": source,
                    "status": status or None, "error": error or None,
                })
            elif final not in declared:
                self.incomplete.add("hreflang_target_unverified")
            elif final != source and source not in declared[final]:
                if unresolved.get(final):
                    self.incomplete.add("hreflang_target_unverified")
                else:
                    missing_return.append({"source": source, "target": target, "hreflang": lang})
        return {
            "broken_hreflang_links": broken,
            "non_reciprocal_hreflang": missing_return,
            "hreflang_missing_self": missing_self,
        }

    def _canonical_report(self):
        edges, noindex = {}, []
        for source, page in self.documents.items():
            href = _canonical_target(page)
            target = self.aliases.get(href)
            if target is None:
                if href in self.status and self.errors.get(href) != "robots denied":
                    self.incomplete.add("canonical_target_unverified")
                continue
            if target == source:
                continue
            edges[source] = target
            if self.facade._google_noindex(self.documents[target]):
                noindex.append({"source": source, "target": target})
        chains, loops = _canonical_paths(edges)
        return {
            "canonical_chains": chains, "canonical_loops": loops, "canonical_to_noindex": noindex,
        }


def _check_setup_page(facade, site):
    response = site.fetch(site.seed)
    page, _ = facade.read_page(response, allow_private=site.allow_private)
    if not page.get("alternate_truncated") and not any(_hreflang_links(page)):
        return page, {}, []
    checks = _LinkedPages(site)
    checks.record(response, page)
    relations = checks.inspect(follow_canonicals=False)
    if checks.robots_skipped:
        relations["not_audited_robots_disallowed"] = sorted(checks.robots_skipped)
        checks.incomplete.add("robots_disallowed_paths")
    return page, relations, sorted(checks.incomplete)


def crawl(facade,
    url,
    max_pages=10,
    max_depth=2,
    delay=1.0,
    max_duration=DEFAULT_BUDGET_SECONDS,
    check_orphans=False,
    check_sitemap_urls=False,
    allow_private=False,
    *,
    max_sitemaps=DEFAULT_MAX_SITEMAPS,
    max_sitemap_urls=DEFAULT_MAX_SITEMAP_URLS,
):
    facade._validate_sitemap_limits(max_sitemaps, max_sitemap_urls)
    if type(max_pages) is not int or not 1 <= max_pages <= 100:
        raise facade.Refused("max_pages must be 1 to 100")
    if type(max_depth) is not int or not 0 <= max_depth <= 10:
        raise facade.Refused("max_depth must be 0 to 10")
    site = facade.Site(url, delay, max_duration=max_duration, allow_private=allow_private)
    queue = deque([(site.seed, 0, None)])
    seen = {site.seed}
    linked_targets = {site.seed}
    checks = _LinkedPages(site)
    robots_skipped = checks.robots_skipped
    pages = []
    broken_links = []
    ignored = 0
    skipped_by_limit = False
    links_truncated = False
    while queue and len(pages) < max_pages:
        current, depth, found_on = queue.popleft()
        response = site.fetch(current)
        info, page = facade.read_page(response, allow_private=site.allow_private)
        pages.append({"depth": depth, **info})
        final_url = response.url
        checks.record(response, info)
        seen.add(final_url)
        linked_targets.add(final_url)
        if 400 <= response.status < 600:
            broken_links.append(
                {
                    "url": final_url,
                    "status": response.status,
                    "found_on": found_on,
                }
            )
        if not page or site.stopped:
            continue
        if page.links_truncated:
            links_truncated = True
        page_outbound = []
        for href in page.links:
            try:
                link = facade.resolve_link(
                    page.base,
                    href,
                    site.host,
                    allow_private=site.allow_private,
                    expected_scheme=site.scheme,
                )
            except ValueError:
                if depth < max_depth:
                    ignored += 1
                continue
            page_outbound.append(link)
            linked_targets.add(link)
            if site.policy is not None and not site.policy.allows(facade._url_path_query(link)):
                robots_skipped.add(link.partition("?")[0])
                continue
            if depth >= max_depth:
                if link not in seen:
                    skipped_by_limit = True
                continue
            if len(queue) + len(pages) >= max_pages:
                if link not in seen:
                    skipped_by_limit = True
                continue
            if link not in seen:
                seen.add(link)
                queue.append((link, depth + 1, final_url))
        pages[-1]["outbound_links"] = sorted(set(page_outbound))
    crawl_truncated = bool(queue) or bool(site.stopped) or skipped_by_limit or links_truncated

    relations = checks.inspect(follow_canonicals=True)

    (
        sitemap_audit,
        broken_sitemap_urls,
        listed_urls,
        orphan_sitemap_urls,
        sitemap_complete,
        sitemap_probes,
        sitemap_robots_disallowed,
    ) = _probe_sitemap(
        facade=facade,
        check_orphans=check_orphans,
        check_sitemap_urls=check_sitemap_urls,
        max_sitemaps=max_sitemaps,
        max_sitemap_urls=max_sitemap_urls,
        site=site,
        crawl_truncated=crawl_truncated,
        linked_targets=linked_targets,
        robots_skipped=robots_skipped,
        status_by_url=checks.status,
        error_by_url=checks.errors,
    )

    not_audited = sorted(robots_skipped)[:200]
    incomplete_reasons = []
    if bool(queue) or skipped_by_limit:
        incomplete_reasons.append("crawl_limit_reached")
    if site.stopped:
        incomplete_reasons.append(f"crawl_stopped:{site.stopped}")
    if links_truncated:
        incomplete_reasons.append("internal_link_limit_reached")
    incomplete_reasons.extend(sorted(checks.incomplete))
    if not_audited:
        incomplete_reasons.append("robots_disallowed_paths")
    if not sitemap_complete:
        incomplete_reasons.append("sitemap_incomplete")
    sitemap_rejected_locations = sum(e.get("rejected_locations", 0) for e in sitemap_audit.errors)
    report = {
        "host": site.host,
        "robots": site.robot_report(),
        "pages": pages,
        "robots_skipped": not_audited,
        "not_audited_robots_disallowed": not_audited,
        "incomplete_reasons": incomplete_reasons,
        "audit_complete": not incomplete_reasons,
        "broken_links": broken_links,
        "broken_sitemap_urls": broken_sitemap_urls,
        "sitemap_robots_disallowed": sorted(set(sitemap_robots_disallowed))[:200],
        "sitemap_errors": sitemap_audit.errors,
        "sitemap_rejected_locations": sitemap_rejected_locations,
        "sitemaps_checked": [r["url"] for r in sitemap_audit.reports],
        "sitemap_urls_count": len(listed_urls),
        **relations,
        "orphan_sitemap_urls": orphan_sitemap_urls,
        "crawl_truncated": crawl_truncated,
        "http_requests": site.requests,
        "ignored_links": ignored,
        "ssr_review_count": sum(p.get("ssr", {}).get("review", False) for p in pages),
    }
    primary_sm_report = sitemap_audit.reports[0] if sitemap_audit.reports else None
    report["freshness_integrity"] = facade.audit_freshness_integrity(
        sitemap_report=primary_sm_report,
        pages=pages,
        sitemap_lastmod_by_url=sitemap_audit.lastmod_by_url or None,
    )
    # A linked page may already have satisfied a sitemap probe. Keep its
    # noindex evidence even when there was no need to request it a second time.
    crawled = {page["url"] for page in pages}
    sitemap_probes.extend(info for url, info in checks.documents.items() if url not in crawled)
    for info in pages + sitemap_probes:
        facade._indexing_context(info, site.policy, listed_urls)
        if site.policy is not None:
            preferences = site.policy.ai_preferences(facade._url_path_query(info["url"]))
            if preferences:
                info["ai_preferences"] = preferences
    report["findings"] = facade._crawl_findings(report)
    for probe in sitemap_probes:
        report["findings"].extend(facade._noindex_contradictions(probe))
    return report


def _safe_norm_url(facade, url):
    raw = str(url or "").strip()
    if not raw:
        return ""
    try:
        return facade._norm_canonical_url(raw)
    except ValueError:
        return raw


def sitemap_lastmod_map(facade, r, *, max_urls=None):
    """Return {normalized_url: raw_lastmod} for valid <urlset> entries in a sitemap Response."""
    if not r.ok:
        return {}
    try:
        xml = r.body.decode("utf-8-sig")
        if re.search(r"<!\s*(?:DOCTYPE|ENTITY)\b", xml, re.I) or "\x00" in xml:
            return {}
        tree = ET.fromstring(xml)
        if tree.tag.split("}")[-1] != "urlset":
            return {}
        mapping = {}
        best_rank = {}
        for node in tree.findall("{*}url"):
            if max_urls is not None and len(mapping) >= max_urls:
                break
            loc = (node.findtext("{*}loc") or "").strip()
            lastmod = (node.findtext("{*}lastmod") or "").strip()
            if loc and lastmod and facade.valid_date(lastmod):
                cal, dt = facade._parse_iso_calendar_date(lastmod)
                if cal is None:
                    continue
                try:
                    norm_loc = facade._norm_canonical_url(loc)
                except ValueError:
                    continue
                dt_rank = (
                    dt.timestamp()
                    if dt is not None and dt.tzinfo is not None
                    else (dt.replace(tzinfo=timezone.utc).timestamp() if dt is not None else float("-inf"))
                )
                rank = (cal, dt_rank, lastmod)
                if norm_loc not in best_rank or rank > best_rank[norm_loc]:
                    best_rank[norm_loc] = rank
                    mapping[norm_loc] = lastmod
        return mapping
    except (ET.ParseError, ValueError, LookupError):
        return {}


def sitemap(facade, r, *, reference_date=None):
    report = r.summary()
    if not r.ok:
        return report
    today_utc = facade._today_utc(reference_date)
    future_cutoff = today_utc + timedelta(days=1)
    try:
        xml = r.body.decode("utf-8-sig")
        if re.search(r"<!\s*(?:DOCTYPE|ENTITY)\b", xml, re.I) or "\x00" in xml:
            raise ValueError()
        tree = ET.fromstring(xml)
        kind = tree.tag.split("}")[-1]
        entry = {"urlset": "url", "sitemapindex": "sitemap"}.get(kind)
        if not entry:
            raise ValueError()
        nodes = tree.findall("{*}" + entry)
        dates = []
        valid_dates = []
        url_best_lastmod = {}
        anonymous_calendar_dates = []
        future_entries = []
        seen_future = set()
        locations = 0
        for n in nodes:
            loc = (n.findtext("{*}loc") or "").strip()
            if loc:
                locations += 1
            raw_d = (n.findtext("{*}lastmod") or "").strip()
            dates.append(raw_d)
            if raw_d and facade.valid_date(raw_d):
                valid_dates.append(raw_d)
                cal_date, dt = facade._parse_iso_calendar_date(raw_d)
                if cal_date is not None:
                    cal_str = cal_date.isoformat()
                    dt_rank = (
                        dt.timestamp()
                        if dt is not None and dt.tzinfo is not None
                        else (dt.replace(tzinfo=timezone.utc).timestamp() if dt is not None else float("-inf"))
                    )
                    if loc:
                        norm_loc = facade._safe_norm_url(loc)
                        prev = url_best_lastmod.get(norm_loc)
                        if prev is None or (cal_date, dt_rank, raw_d) > prev:
                            url_best_lastmod[norm_loc] = (cal_date, dt_rank, raw_d)
                    else:
                        anonymous_calendar_dates.append(cal_str)
                    if cal_date > future_cutoff:
                        sig = (facade._safe_norm_url(loc) if loc else "", raw_d)
                        if sig not in seen_future:
                            seen_future.add(sig)
                            future_entries.append(
                                {
                                    "url": loc or None,
                                    "lastmod": raw_d,
                                    "calendar_date": cal_str,
                                }
                            )
        calendar_dates = [item[0].isoformat() for item in url_best_lastmod.values()] + anonymous_calendar_dates
        uniform_lastmod = False
        uniform_date = None
        uniform_share_pct = None
        uniform_matching = 0
        if len(calendar_dates) >= 5:
            top_date, top_count = Counter(calendar_dates).most_common(1)[0]
            share = top_count / len(calendar_dates)
            uniform_share_pct = round(share * 100.0, 1)
            uniform_lastmod = share >= 0.8
            if uniform_lastmod:
                uniform_date = top_date
                uniform_matching = top_count
        report.update(
            kind=kind,
            entries=len(nodes),
            locations=locations,
            lastmod=sum(map(bool, dates)),
            valid_lastmod=len(valid_dates),
            distinct_lastmod_urls=len(calendar_dates),
            uniform_lastmod_suspected=uniform_lastmod,
            uniform_lastmod_date=uniform_date,
            uniform_lastmod_share_pct=uniform_share_pct,
            uniform_lastmod_matching=uniform_matching,
            future_lastmod_count=len(future_entries),
            future_lastmod_samples=future_entries[:20],
            future_lastmod_truncated=len(future_entries) > 20,
        )
        if not nodes or report["locations"] != len(nodes):
            report["error"] = "missing sitemap entries or locations"
    except (ET.ParseError, ValueError, LookupError):
        report["error"] = "invalid or unsupported sitemap"
    return report

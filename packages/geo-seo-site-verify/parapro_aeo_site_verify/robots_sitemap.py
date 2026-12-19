"""Site verification robots sitemap."""

import re
import xml.etree.ElementTree as ET
from collections import Counter, deque
from datetime import timedelta, timezone
from urllib.parse import quote

from . import BOT, DEFAULT_BUDGET_SECONDS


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
        self.sitemaps = 0
        self.sitemap_urls = []
        self.sitemap_urls_truncated = False
        self.rejected_sitemap_declarations = 0
        for line in body.splitlines():
            key, sep, value = line.partition("#")[0].partition(":")
            key, value = key.strip().lower(), value.strip()
            if not sep:
                continue
            if key == "user-agent" and value:
                # RFC 9309 §2.2.4: only allow/disallow rules terminate a group's agent list.
                if rules:
                    self.groups.append((agents, rules))
                    agents, rules = [], []
                agents.append(value.lower())
            elif key in ("allow", "disallow") and agents:
                rules.append((key, self.facade.normalized(value)))
            elif key == "crawl-delay" and agents:
                self._delays.append((agents, self.facade.normalized(value)))
            elif key == "content-signal" and value:
                prefix, kv = self.facade._parse_policy_directive(value)
                if kv:
                    self._signal_entries.append((agents if agents else ["*"], prefix, kv))
            elif key == "content-usage" and value:
                prefix, kv = self.facade._parse_policy_directive(value)
                if kv:
                    self._usage_entries.append((agents if agents else ["*"], prefix, kv))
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
        has_specific = any(name in agents for agents, _, _ in entries)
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
    r, host, *, allow_private=False, expected_scheme=None, max_urls=500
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
            if len(urls) >= max_urls:
                truncated = True
                break
            urls.append(cleaned)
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


def _parse_sitemap_locs(facade, r, host, *, allow_private=False, expected_scheme=None, max_urls=500):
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


def _expand_sitemap_urls(facade,
    site,
    sitemap_url,
    *,
    max_children=10,
    max_urls=500,
    lastmod_by_url=None,
    sitemap_reports=None,
    sitemap_errors=None,
    children_used=None,
):
    resp = site.fetch(sitemap_url)
    if sitemap_reports is not None:
        sm_rep = facade.sitemap(resp)
        sm_rep["url"] = sitemap_url
        sitemap_reports.append(sm_rep)
    parsed = facade._parse_sitemap_locs_detailed(
        resp,
        site.host,
        allow_private=site.allow_private,
        expected_scheme=site.scheme,
        max_urls=max_urls,
    )
    if sitemap_errors is not None and (parsed["error"] or parsed["rejected_locations"]):
        sitemap_errors.append(
            {
                "url": sitemap_url,
                "error": parsed["error"],
                "missing_locations": parsed["missing_locations"],
                "rejected_locations": parsed["rejected_locations"],
            }
        )
    kind = parsed["kind"]
    locs = parsed["urls"]
    truncated = parsed["truncated"]
    has_validation_issue = bool(parsed["error"] or parsed["rejected_locations"])
    if kind is None:
        return [], False
    if kind == "urlset":
        if lastmod_by_url is not None:
            facade._merge_lastmod_maps(lastmod_by_url, facade.sitemap_lastmod_map(resp))
        return locs, (not truncated) and (not has_validation_issue)
    # Bounded depth-1 expansion for <sitemapindex>
    urls = []
    used = children_used if children_used is not None else [0]
    remaining_children = max(0, max_children - used[0])
    complete = (not truncated) and (not has_validation_issue) and len(locs) <= remaining_children
    for child_url in locs[:remaining_children]:
        if site.stopped or len(urls) >= max_urls:
            complete = False
            break
        used[0] += 1
        child_resp = site.fetch(child_url)
        if sitemap_reports is not None:
            c_rep = facade.sitemap(child_resp)
            c_rep["url"] = child_url
            sitemap_reports.append(c_rep)
        cparsed = facade._parse_sitemap_locs_detailed(
            child_resp,
            site.host,
            allow_private=site.allow_private,
            expected_scheme=site.scheme,
            max_urls=max_urls - len(urls),
        )
        if sitemap_errors is not None and (cparsed["error"] or cparsed["rejected_locations"]):
            sitemap_errors.append(
                {
                    "url": child_url,
                    "error": cparsed["error"],
                    "missing_locations": cparsed["missing_locations"],
                    "rejected_locations": cparsed["rejected_locations"],
                }
            )
        if (
            cparsed["kind"] != "urlset"
            or cparsed["truncated"]
            or cparsed["error"]
            or cparsed["rejected_locations"]
        ):
            complete = False
        if cparsed["kind"] == "urlset":
            if lastmod_by_url is not None:
                facade._merge_lastmod_maps(lastmod_by_url, facade.sitemap_lastmod_map(child_resp))
            urls.extend(cparsed["urls"])
    return urls, complete


def _probe_sitemap(
    facade,
    check_orphans,
    check_sitemap_urls,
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
    sitemap_lastmod_by_url = {}
    sitemap_reports = []
    sitemap_errors = []
    if (check_orphans or check_sitemap_urls) and not site.stopped:
        declared_sitemaps = (
            list(site.policy.sitemap_urls)
            if site.policy and site.policy.sitemap_urls
            else [site.root + "/sitemap.xml"]
        )
        if site.policy and site.policy.sitemap_urls_truncated:
            sitemap_complete = False
            sitemap_errors.append(
                {
                    "url": site.root + "/robots.txt",
                    "error": "robots.txt declared more same-host sitemaps than the bounded audit limit",
                    "missing_locations": 0,
                    "rejected_locations": 0,
                }
            )
        if site.policy and site.policy.rejected_sitemap_declarations:
            sitemap_complete = False
            sitemap_errors.append(
                {
                    "url": site.root + "/robots.txt",
                    "error": f"rejected {site.policy.rejected_sitemap_declarations} invalid or off-host Sitemap declaration(s) in robots.txt",
                    "missing_locations": 0,
                    "rejected_locations": site.policy.rejected_sitemap_declarations,
                }
            )
        sm_urls = []
        children_used = [0]
        for sm_decl in declared_sitemaps:
            if site.stopped or len(sm_urls) >= 500:
                sitemap_complete = False
                sitemap_errors.append(
                    {
                        "url": sm_decl,
                        "error": "unprocessed sitemap declaration (shared crawl limit reached)",
                        "missing_locations": 0,
                        "rejected_locations": 0,
                    }
                )
                continue
            part_urls, part_ok = facade._expand_sitemap_urls(
                site,
                sm_decl,
                max_children=10,
                max_urls=500 - len(sm_urls),
                lastmod_by_url=sitemap_lastmod_by_url,
                sitemap_reports=sitemap_reports,
                sitemap_errors=sitemap_errors,
                children_used=children_used,
            )
            sm_urls.extend(part_urls)
            if not part_ok:
                sitemap_complete = False
        listed_urls.update(sm_urls)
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
    return broken_sitemap_urls, listed_urls, orphan_sitemap_urls, sitemap_complete, sitemap_errors, sitemap_lastmod_by_url, sitemap_probes, sitemap_reports, sitemap_robots_disallowed


def _check_hreflang(facade, pages, hreflang_targets, site, status_by_url, error_by_url, robots_skipped):
    broken_hreflang_links = []
    non_reciprocal_hreflang = []
    hreflang_declared_by_url = {}
    redirect_alias_by_norm = {}

    _extract_declared_hreflang_targets, _record_hreflang_aliases = _hreflang_handlers(
        facade,
        hreflang_declared_by_url,
        redirect_alias_by_norm,
    )

    for p_info in pages:
        p_url = p_info.get("url")
        if not p_url or p_info.get("status") != 200 or p_info.get("error"):
            continue
        _record_hreflang_aliases(
            p_url,
            _extract_declared_hreflang_targets(p_info),
            requested_u=p_info.get("requested_url"),
            chain=p_info.get("redirect_chain") or (),
        )

    checked_hreflang = set()
    hreflang_truncated = False
    for target, lang, found_on in hreflang_targets:
        try:
            cleaned = facade.clean_url(
                target,
                site.host,
                allow_private=site.allow_private,
                expected_scheme=site.scheme,
            )
        except facade.Refused:
            continue
        if (cleaned, lang, found_on) in checked_hreflang:
            continue
        if len(checked_hreflang) >= 30 or site.stopped:
            hreflang_truncated = True
            break
        checked_hreflang.add((cleaned, lang, found_on))
        if cleaned in status_by_url:
            st = status_by_url[cleaned]
            err = error_by_url.get(cleaned, "")
        else:
            if site.policy is not None and not site.policy.allows(facade._url_path_query(cleaned)):
                robots_skipped.add(cleaned.partition("?")[0])
                continue
            r_hl = site.fetch(cleaned)
            st = r_hl.status
            err = r_hl.error
            status_by_url[cleaned] = st
            error_by_url[cleaned] = err
            if r_hl.url:
                status_by_url[r_hl.url] = st
                error_by_url[r_hl.url] = err
            for hop in r_hl.redirect_chain or ():
                hop_from = hop.get("from") if isinstance(hop, dict) else None
                if hop_from:
                    status_by_url[hop_from] = st
                    error_by_url[hop_from] = err
            if err == "robots denied":
                robots_skipped.add(r_hl.url.partition("?")[0])
                continue
            if r_hl.ok:
                hl_info, _ = facade.read_page(r_hl, allow_private=site.allow_private)
                _record_hreflang_aliases(
                    r_hl.url or cleaned,
                    _extract_declared_hreflang_targets(hl_info),
                    requested_u=cleaned,
                    chain=r_hl.redirect_chain or (),
                )
        if (400 <= st < 600) or err:
            broken_hreflang_links.append(
                {
                    "url": cleaned,
                    "hreflang": lang,
                    "found_on": found_on,
                    "status": st or None,
                    "error": err or None,
                }
            )
        elif st == 200 and not err and found_on:
            try:
                norm_src = facade._norm_canonical_url(found_on)
                norm_tgt = facade._norm_canonical_url(cleaned)
            except ValueError:
                continue
            resolved_src = redirect_alias_by_norm.get(norm_src, norm_src)
            resolved_tgt = redirect_alias_by_norm.get(norm_tgt, norm_tgt)
            declared_on_tgt = (
                hreflang_declared_by_url[resolved_tgt]
                if resolved_tgt in hreflang_declared_by_url
                else hreflang_declared_by_url.get(norm_tgt)
            )
            if resolved_src != resolved_tgt and declared_on_tgt is not None:
                resolved_declared = {
                    redirect_alias_by_norm.get(u, u) for u in declared_on_tgt
                }
                if resolved_src not in resolved_declared and norm_src not in declared_on_tgt:
                    non_reciprocal_hreflang.append(
                        {
                            "source": found_on,
                            "target": cleaned,
                            "hreflang": lang,
                        }
                    )
    return broken_hreflang_links, hreflang_truncated, non_reciprocal_hreflang


def _hreflang_handlers(facade, hreflang_declared_by_url, redirect_alias_by_norm):
    def _extract_declared_hreflang_targets(page_info):
        alts = set()
        for alt in page_info.get("alternate") or ():
            if alt.get("hreflang") and alt.get("href") and alt.get("valid", True) is not False:
                try:
                    alts.add(facade._norm_canonical_url(alt["href"]))
                except ValueError:
                    pass
        for d in page_info.get("discovery_links") or ():
            if (
                "alternate" in d.get("rel", "").lower().split()
                and d.get("hreflang")
                and d.get("url")
                and d.get("valid", True) is not False
            ):
                try:
                    alts.add(facade._norm_canonical_url(d["url"]))
                except ValueError:
                    pass
        return alts

    def _record_hreflang_aliases(final_u, alts, *, requested_u=None, chain=()):
        try:
            norm_final = facade._norm_canonical_url(final_u)
        except ValueError:
            return
        hreflang_declared_by_url[norm_final] = alts
        alias_candidates = []
        if requested_u:
            alias_candidates.append(requested_u)
        for hop in chain or ():
            if isinstance(hop, dict):
                if hop.get("from"):
                    alias_candidates.append(hop["from"])
                if hop.get("to"):
                    alias_candidates.append(hop["to"])
        for alias_u in alias_candidates:
            try:
                norm_alias = facade._norm_canonical_url(alias_u)
            except ValueError:
                continue
            hreflang_declared_by_url[norm_alias] = alts
            if norm_alias != norm_final:
                redirect_alias_by_norm[norm_alias] = norm_final
    return _extract_declared_hreflang_targets, _record_hreflang_aliases


def crawl(facade,
    url,
    max_pages=10,
    max_depth=2,
    delay=1.0,
    max_duration=DEFAULT_BUDGET_SECONDS,
    check_orphans=False,
    check_sitemap_urls=False,
    allow_private=False,
):
    if type(max_pages) is not int or not 1 <= max_pages <= 100:
        raise facade.Refused("max_pages must be 1 to 100")
    if type(max_depth) is not int or not 0 <= max_depth <= 10:
        raise facade.Refused("max_depth must be 0 to 10")
    site = facade.Site(url, delay, max_duration=max_duration, allow_private=allow_private)
    queue = deque([(site.seed, 0, None)])
    seen = {site.seed}
    linked_targets = {site.seed}
    robots_skipped = set()
    pages = []
    broken_links = []
    status_by_url = {}
    error_by_url = {}
    hreflang_targets = []
    ignored = 0
    skipped_by_limit = False
    links_truncated = False
    while queue and len(pages) < max_pages:
        current, depth, found_on = queue.popleft()
        response = site.fetch(current)
        info, page = facade.read_page(response, allow_private=site.allow_private)
        pages.append({"depth": depth, **info})
        final_url = response.url
        req_url = response.requested_url or current
        status_by_url[final_url] = response.status
        status_by_url[req_url] = response.status
        error_by_url[final_url] = response.error
        error_by_url[req_url] = response.error
        for hop in response.redirect_chain or ():
            hop_from = hop.get("from") if isinstance(hop, dict) else None
            if hop_from:
                status_by_url[hop_from] = response.status
                error_by_url[hop_from] = response.error
        seen.add(final_url)
        linked_targets.add(final_url)
        if response.error == "robots denied":
            robots_skipped.add(final_url.partition("?")[0])
        if 400 <= response.status < 600:
            broken_links.append(
                {
                    "url": final_url,
                    "status": response.status,
                    "found_on": found_on,
                }
            )
        if page:
            for alt in page.alternate:
                if alt.get("hreflang") and alt.get("href"):
                    hreflang_targets.append((alt["href"], alt["hreflang"], final_url))
        for d in info.get("discovery_links") or ():
            if (
                "alternate" in d.get("rel", "").lower().split()
                and d.get("hreflang")
                and d.get("url")
            ):
                hreflang_targets.append((d["url"], d["hreflang"], final_url))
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

    # Verify unique same-host hreflang targets for broken (4xx/5xx) responses and reciprocity (#21 #4)
    broken_hreflang_links, hreflang_truncated, non_reciprocal_hreflang = _check_hreflang(
        facade,
        pages,
        hreflang_targets,
        site,
        status_by_url,
        error_by_url,
        robots_skipped,
    )

    (
        broken_sitemap_urls,
        listed_urls,
        orphan_sitemap_urls,
        sitemap_complete,
        sitemap_errors,
        sitemap_lastmod_by_url,
        sitemap_probes,
        sitemap_reports,
        sitemap_robots_disallowed,
    ) = _probe_sitemap(
        facade=facade,
        check_orphans=check_orphans,
        check_sitemap_urls=check_sitemap_urls,
        site=site,
        crawl_truncated=crawl_truncated,
        linked_targets=linked_targets,
        robots_skipped=robots_skipped,
        status_by_url=status_by_url,
        error_by_url=error_by_url,
    )

    not_audited = sorted(robots_skipped)[:200]
    incomplete_reasons = []
    if bool(queue) or skipped_by_limit:
        incomplete_reasons.append("crawl_limit_reached")
    if site.stopped:
        incomplete_reasons.append(f"crawl_stopped:{site.stopped}")
    if links_truncated:
        incomplete_reasons.append("internal_link_limit_reached")
    if hreflang_truncated:
        incomplete_reasons.append("hreflang_limit_reached")
    if not_audited:
        incomplete_reasons.append("robots_disallowed_paths")
    if not sitemap_complete:
        incomplete_reasons.append("sitemap_incomplete")
    sitemap_rejected_locations = sum(e.get("rejected_locations", 0) for e in sitemap_errors)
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
        "sitemap_errors": sitemap_errors,
        "sitemap_rejected_locations": sitemap_rejected_locations,
        "sitemaps_checked": [r.get("url") for r in sitemap_reports if r.get("url")],
        "broken_hreflang_links": broken_hreflang_links,
        "non_reciprocal_hreflang": non_reciprocal_hreflang,
        "orphan_sitemap_urls": orphan_sitemap_urls,
        "crawl_truncated": crawl_truncated,
        "http_requests": site.requests,
        "ignored_links": ignored,
        "ssr_review_count": sum(p.get("ssr", {}).get("review", False) for p in pages),
    }
    primary_sm_report = sitemap_reports[0] if sitemap_reports else None
    report["freshness_integrity"] = facade.audit_freshness_integrity(
        sitemap_report=primary_sm_report,
        pages=pages,
        sitemap_lastmod_by_url=sitemap_lastmod_by_url or None,
    )
    for info in pages + sitemap_probes:
        facade._indexing_context(info, site.policy, listed_urls)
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

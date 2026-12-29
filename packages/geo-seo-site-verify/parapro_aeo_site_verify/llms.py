"""Bounded discovery and verification for llms.txt and llms-full.txt."""

from urllib.parse import urlsplit


_ROOT_FILES = ("llms.txt", "llms-full.txt")


def _discovered_urls(facade, site, page):
    candidates = list(page.get("describedby", ()))
    candidates.extend(
        link["url"] for link in page.get("discovery_links", ())
        if link.get("valid", True) and "describedby" in link["rel"].lower().split()
    )
    urls = []
    roots = {site.root + "/" + name for name in _ROOT_FILES}
    for candidate in candidates:
        try:
            url = facade.clean_url(
                candidate, site.host, allow_private=site.allow_private, expected_scheme=site.scheme,
            )
        except facade.Refused:
            continue
        if url in roots or url in urls or urlsplit(url).path.rsplit("/", 1)[-1] not in _ROOT_FILES:
            continue
        urls.append(url)
    return urls


def _markdown_entry(facade, site, url):
    response = site.fetch(url)
    headers = response.x_robots_headers or (response.x_robots_tag,)
    noindex = facade._has_noindex(headers, is_header=True)
    if response.ok and response.mime in ("text/html", "application/xhtml+xml"):
        page, _ = facade.read_page(response, allow_private=site.allow_private)
        noindex = noindex or bool(facade._google_noindex(page))
    links = facade.parse_rfc8288_links(response.url, response.link_headers, allow_private=site.allow_private)
    canonical = next((
        link["url"] for link in links
        if facade._is_html_compatible_canonical_link(link, source_url=response.url)
    ), None)
    return {
        "url": url,
        "status": response.status or None,
        "ok": response.ok,
        "noindex": noindex,
        **({"canonical_html_link": canonical} if canonical else {}),
        **({"intentional_md_noindex": True} if noindex and canonical else {}),
        **({"error": response.error} if response.error else {}),
    }


def _check_links(facade, site, file_url, structure, cache):
    """Share a single cache and request limit across all the advertised files."""
    checked, broken, noindex = set(), [], []
    denied = 0
    truncated = False
    base = structure.get("base_url", file_url)
    for href in structure["md_links"]:
        # An invalid base must not silently retarget a relative link to the site root.
        if not base and not href.lower().startswith(("https://", "http://")):
            continue
        try:
            url = facade.resolve_link(
                base or file_url, href, site.host,
                allow_private=site.allow_private, expected_scheme=site.scheme,
            )
        except ValueError:
            continue
        if url in checked:
            continue
        if site.policy and not site.policy.allows(facade._url_path_query(url)):
            denied += 1
            continue
        if url not in cache:
            if len(cache) >= facade.MAX_LLMS_MD_LINKS or site.stopped:
                truncated = True
                break
            cache[url] = _markdown_entry(facade, site, url)
        entry = cache[url]
        if entry.get("error") == "robots denied":
            denied += 1
            continue
        checked.add(url)
        if not entry["ok"]:
            broken.append(entry)
        elif entry["noindex"] and not entry.get("intentional_md_noindex"):
            noindex.append(entry)
    return {
        "checked": len(checked),
        "ok_count": len(checked) - len(broken) - len(noindex),
        "broken_links": broken,
        "noindex_links": noindex,
        "truncated": truncated,
        **({"robots_disallowed": denied} if denied else {}),
    }


def _scope_length(file_url, page_path):
    directory = urlsplit(file_url).path.rpartition("/")[0] + "/"
    if page_path.startswith(directory) or (directory != "/" and page_path == directory.rstrip("/")):
        return len(directory)
    return 0


def inspect_files(facade, site, page):
    files = {}
    discovered = []
    pending = []
    seen = set()
    incomplete = set()
    roots = [site.root + "/" + name for name in _ROOT_FILES]
    for url in roots + _discovered_urls(facade, site, page):
        if url not in roots:
            if url in seen:
                continue
            if len(discovered) >= facade.MAX_LLMS_DISCOVERED or site.stopped:
                incomplete.add("llms_discovery_incomplete")
                break
        response = site.fetch(url)
        seen.update((url, response.url))
        doc = facade.text_file(
            response, check_structure=True, check_brand_steering=True, allow_private=site.allow_private,
        )
        if url in roots:
            files[url.rsplit("/", 1)[-1]] = doc
        else:
            doc["url"] = url
            discovered.append(doc)
        if response.error == "robots denied":
            incomplete.add("llms_file_robots_disallowed")
        if response.redirect_hops:
            doc["resolved_url"] = response.url
        structure = doc.get("structure")
        if structure and structure["md_links"]:
            pending.append((response.url, doc))
    if discovered:
        files["llms_discovered"] = discovered
    # Give the file covering the most specific directory first use of the budget.
    page_path = urlsplit(page["url"]).path
    pending.sort(key=lambda item: _scope_length(item[0], page_path), reverse=True)
    cache = {}
    for file_url, doc in pending:
        check = _check_links(facade, site, file_url, doc["structure"], cache)
        doc["md_links_check"] = check
        if check["truncated"]:
            incomplete.add("llms_markdown_incomplete")
        if check.get("robots_disallowed"):
            incomplete.add("llms_markdown_robots_disallowed")
    return files, sorted(incomplete)


def _structure_findings(name, url, doc):
    prefix = "llms_full_txt" if name.endswith("llms-full.txt") else "llms_txt"
    structure = doc.get("structure") or {}
    if structure.get("base_url_valid") is False:
        yield {
            "code": prefix + "_base_url_invalid", "severity": "medium", "file": name, "url": url,
            "message": f"/{name} has an invalid, repeated or misplaced Base URL directive.",
            "fix": "Use one standalone Base URL line before the first H2 with an absolute same-origin directory URL.",
        }
    if structure.get("has_h1") is False or structure.get("invalid_list_count"):
        yield {
            "code": prefix + "_structure_invalid", "severity": "low", "file": name, "url": url,
            "message": (
                f"/{name} structure incomplete (has_h1={structure.get('has_h1')}, "
                f"list_link_count={structure.get('list_link_count', 0)})."
            ),
            "fix": "Start with a Markdown H1 and use a Markdown file list in each H2 section.",
        }
    check = doc.get("md_links_check") or {}
    for entry in check.get("broken_links", ()):
        yield {
            "code": prefix + "_broken_md_link", "severity": "medium", "file": name, "url": entry["url"],
            "message": (
                f"/{name} links to {entry['url']} which returned "
                f"status={entry['status']} error={entry.get('error')}."
            ),
            "fix": "Restore the linked Markdown document with HTTP 200 or update the link.",
        }
    for entry in check.get("noindex_links", ()):
        yield {
            "code": prefix + "_noindex_md_link", "severity": "medium", "file": name, "url": entry["url"],
            "message": f"/{name} links to {entry['url']} which sends a noindex directive.",
            "fix": "Remove unintended noindex directives or omit the link to the private document.",
        }


def _covers_page(doc, path):
    url = doc.get("resolved_url") or doc["url"]
    return (
        urlsplit(url).path.endswith("/llms.txt") and _scope_length(url, path)
        and doc.get("status") == 200 and not doc.get("error")
    )


def file_findings(report):
    page = urlsplit(report.get("page", {}).get("url", ""))
    root = f"{page.scheme}://{page.netloc}" if page.netloc else ""
    discovered = report.get("llms_discovered", [])
    docs = [(root + "/" + name, report.get(name, {})) for name in _ROOT_FILES]
    docs.extend((doc["url"], doc) for doc in discovered)
    for url, doc in docs:
        name = urlsplit(url).path.lstrip("/")
        if doc.get("error") or doc.get("status") != 200:
            if doc.get("status") == 200 and "structure" in doc:
                yield from _structure_findings(name, url, doc)
                continue
            # An inaccessible file is not evidence that it is missing.
            if doc.get("error") == "robots denied" or url == root + "/llms-full.txt":
                continue
            if url == root + "/llms.txt" and any(_covers_page(d, page.path) for d in discovered):
                continue
            yield {
                "code": "llms_txt_missing", "severity": "low", "file": name, "url": url,
                "message": f"/{name} returned status={doc.get('status')} error={doc.get('error')}.",
                "fix": "Publish the advertised Markdown file at an accessible same-host URL.",
            }
            continue
        yield from _structure_findings(name, url, doc)
        steering = doc.get("brand_steering") or {}
        if steering.get("detected"):
            triggered = steering.get("rules_triggered") or []
            yield {
                "code": "llms_txt_brand_steering", "severity": "medium", "url": url, "file": name,
                "rules_triggered": triggered,
                "matches": [m.get("excerpt", "") for m in (steering.get("matches") or [])[:5] if isinstance(m, dict)],
                "message": (
                    f"/{name} contains self-promotional AI brand-steering directives "
                    f"({', '.join(triggered[:3])}) that risk model distrust and user-visible prompt exposure."
                ),
                "fix": (
                    f"Remove instructional or self-promotional AI steering directives from /{name} "
                    "and keep only neutral, verifiable entity facts, canonical URLs, and factual citation guidance."
                ),
            }

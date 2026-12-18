"""Validate a site profile without importing brand-specific defaults."""

import re

from .common import fields, read_json, require, string, strings
from .network import hostname, parse_url


def pattern(value, *, wrapped=False):
    raw = string(value, "pattern")
    try:
        compiled = re.compile(raw, re.I)
        if wrapped:
            re.compile(
                r"(?:(?=\w)\b|(?!\w))(?:" + raw + r")(?:(?<=\w)\b|(?<!\w))",
                re.I,
            )
    except re.error as exc:
        raise ValueError(f"Invalid pattern: {exc}") from exc
    require(not compiled.search(""), "Patterns must not match the empty string")
    return compiled


def load_profile(path):
    data = read_json(path)
    fields(
        data,
        ["brands"],
        ["operator", "engines", "restricted_terms", "lint_rules", "language_pair"],
        "profile",
    )
    brands = data["brands"]
    require(isinstance(brands, dict) and brands, "Expected a nonempty brands object")
    operator = data.get("operator")
    if operator is not None:
        fields(
            operator,
            ["name"],
            ["filing_number", "publisher_id", "identifier_pattern", "name_pattern"],
            "operator",
        )
        string(operator["name"], "operator name")
        if "filing_number" in operator:
            string(operator["filing_number"], "filing number")
        if "publisher_id" in operator:
            parse_url(operator["publisher_id"])
        for key in ("identifier_pattern", "name_pattern"):
            if key in operator:
                pattern(operator[key])
    engines = strings(data.get("engines", []), "engines")
    require(
        all(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", e) for e in engines),
        "Invalid engine id",
    )
    strings(data.get("restricted_terms", []), "restricted_terms")
    if "language_pair" in data:
        pair = strings(data["language_pair"], "language_pair")
        require(
            len(pair) == 2 and all(re.fullmatch("[a-z]{2,3}", lang) for lang in pair),
            "Expected two distinct lowercase language codes",
        )
    ids = set()
    labels = set()
    lists = (
        "forbidden_mischaracterizations",
        "forbidden_patterns",
        "operator_links_under_review",
        "allowed_areas",
        "excluded_identities",
        "excluded_hosts",
        "excluded_ids",
    )
    for domain, spec in brands.items():
        hostname(domain)
        require(
            not any(domain.endswith("." + d) for d in brands),
            "Overlapping brand domains",
        )
        fields(
            spec,
            ["id", "canonical_name"],
            [*lists, "launch_status", "domain", "operator_entity"],
            domain,
        )
        key = spec["id"]
        require(
            re.fullmatch(r"[a-z][a-z0-9_]*", string(key, "brand id"))
            and key not in ids,
            "Invalid or duplicate brand id",
        )
        ids.add(key)
        name = string(spec["canonical_name"], "canonical name")
        for label in {name.casefold(), domain, key}:
            require(label not in labels, "Ambiguous brand name, domain or id")
            labels.add(label)
        require(spec.get("domain", domain) == domain, "Conflicting domain")
        if operator:
            require(
                spec.get("operator_entity", operator["name"]) == operator["name"],
                "Conflicting operator",
            )
        require(
            spec.get("launch_status", "live")
            in ("live", "preview", "prelaunch", "prelaunch_pilot"),
            "Invalid launch status",
        )
        for prop in lists:
            strings(spec.get(prop, []), prop)
        for regex in spec.get("forbidden_patterns", []):
            pattern(regex, wrapped=True)
        for url in spec.get("operator_links_under_review", []):
            parse_url(url)
        for host in spec.get("excluded_hosts", []):
            hostname(host)
    rules = data.get("lint_rules", [])
    require(isinstance(rules, list), "Expected lint_rules array")
    for rule in rules:
        fields(
            rule,
            ["code", "pattern"],
            ["brand", "allow_comparison", "scope_pattern"],
            "lint rule",
        )
        require(
            re.fullmatch(r"[\w.-]+", string(rule["code"], "rule code")), "Invalid code"
        )
        pattern(rule["pattern"])
        if "scope_pattern" in rule:
            pattern(rule["scope_pattern"])
        if "brand" in rule:
            require(rule["brand"] in ids, "Unknown rule brand")
        require(
            type(rule.get("allow_comparison", False)) is bool,
            "Invalid comparison setting",
        )
    return data

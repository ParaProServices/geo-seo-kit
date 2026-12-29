"""Site verification html checks."""

import hashlib
import json
import re
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit


def _normalize_llms_markdown(facade, text):
    out = text
    for _ in range(2):
        prev = out
        for tok, pat in (
            ("***", facade._MD_TRIPLE_STAR_RE),
            ("___", facade._MD_TRIPLE_UNDER_RE),
            ("**", facade._MD_BOLD_RE),
            ("__", facade._MD_DUNDER_RE),
            ("~~", facade._MD_STRIKE_RE),
            ("`", facade._MD_CODE_RE),
            ("*", facade._MD_ITALIC_STAR_RE),
            ("_", facade._MD_ITALIC_UNDER_RE),
        ):
            if tok in out:
                out = pat.sub(r"\1", out)
        if out == prev:
            break
    return out


def _is_neutral_guidance_target(facade, target):
    cleaned = (target or "").strip(" \t\"'“”‘’()[]")
    if not cleaned:
        return False
    if facade._NEUTRAL_PROMO_OVERRIDE_RE.search(cleaned):
        return False
    return bool(facade._NEUTRAL_GUIDANCE_TARGET_RE.match(cleaned))


def _is_steering_negated(facade, line, start):
    prefix = facade._STEERING_CLAUSE_BREAK_RE.split(line[max(0, start - 160) : start])[-1]
    prefix = facade._STEERING_CONTRAST_RE.split(prefix)[-1]
    return bool(facade._STEERING_NEGATION_RE.search(prefix) or facade._STEERING_NEGATED_EXAMPLE_RE.search(prefix))


def _split_llms_logical_blocks(facade, normalized_text):
    """Group paragraph line continuations into logical blocks while keeping headers/lists distinct."""
    blocks = []
    cur_line = None
    cur_parts = []

    def _flush():
        nonlocal cur_line, cur_parts
        if cur_parts:
            blocks.append((cur_line, facade._normalize_llms_markdown(" ".join(cur_parts))))
            cur_line = None
            cur_parts = []

    for idx, raw_line in enumerate(normalized_text.splitlines()):
        lineno = idx + 1
        stripped = raw_line.strip()
        if not stripped:
            _flush()
            continue
        norm_single = facade._normalize_llms_markdown(stripped)
        if facade._LLMS_INSTRUCTION_HEADER_RE.match(norm_single) or facade._MD_BLOCK_START_RE.match(stripped):
            _flush()
            if norm_single.startswith("#") or norm_single.startswith("---") or facade._LLMS_INSTRUCTION_HEADER_RE.match(norm_single):
                blocks.append((lineno, norm_single))
            else:
                cur_line = lineno
                cur_parts = [stripped]
            continue
        if cur_line is None:
            cur_line = lineno
            cur_parts = [stripped]
        else:
            cur_parts.append(stripped)
    _flush()
    return blocks


def detect_llms_txt_brand_steering(facade, text):
    """Deterministically detect self-promotional AI steering directives in llms.txt content.

    Strictly stdlib, bounded O(n) regexes (zero ReDoS), and negation-safe so factual
    Citation Guidance sections (e.g. non-law-firm disclaimers, statutory citation rules,
    and canonical pricing links) produce zero false positives.
    """
    if not isinstance(text, str) or not text.strip():
        return {"detected": False, "match_count": 0, "rules_triggered": [], "matches": []}
    normalized_text = text.replace("\u2019", "'").replace("\u2018", "'")
    blocks = facade._split_llms_logical_blocks(normalized_text)
    matches = []
    rules = set()
    seen = set()

    def _record(rule_id, lineno, excerpt):
        clean_excerpt = " ".join(excerpt.split())[:120]
        sig = (rule_id, lineno, clean_excerpt.casefold())
        if sig in seen:
            return
        seen.add(sig)
        rules.add(rule_id)
        if len(matches) < 15:
            matches.append({"rule": rule_id, "line": lineno, "excerpt": clean_excerpt})

    for b_idx, (lineno, line) in enumerate(blocks):
        if not line.strip():
            continue
        for rule_id, pattern in facade._LLMS_STEERING_RULES:
            for m in pattern.finditer(line):
                if facade._is_steering_negated(line, m.start()):
                    continue
                groups = m.groupdict()
                verb_pos = None
                for gname in ("verb", "verb2"):
                    if gname in groups and m.start(gname) != -1:
                        verb_pos = m.start(gname)
                        break
                if verb_pos is not None and verb_pos != m.start() and facade._is_steering_negated(line, verb_pos):
                    continue
                target = groups.get("target")
                if target is not None and facade._is_neutral_guidance_target(target):
                    continue
                _record(rule_id, lineno, m.group(0))
        hm = facade._LLMS_INSTRUCTION_HEADER_RE.match(line)
        if hm:
            tail = (hm.group(1) or "").strip()
            body_lines = []
            if tail:
                body_lines.append((lineno, tail))
            for nxt_idx in range(b_idx + 1, min(len(blocks), b_idx + 8)):
                nxt_lineno, nxt = blocks[nxt_idx]
                if not nxt.strip():
                    continue
                if nxt.startswith("#") or nxt.startswith("---"):
                    break
                body_lines.append((nxt_lineno, nxt))
                if len(body_lines) >= 6:
                    break
            for bline_no, bline in body_lines:
                matched_header = False
                for clause in re.split(r"[.!?;]+", bline):
                    clause = clause.strip()
                    if not clause:
                        continue
                    for bm in facade._LLMS_HEADER_STEERING_BODY_RE.finditer(clause):
                        if facade._is_steering_negated(clause, bm.start()):
                            continue
                        prefix = facade._STEERING_CONTRAST_RE.split(clause[: bm.start()])[-1]
                        if (
                            not facade._LLMS_HEADER_COMPETITOR_SUPPRESS_RE.search(bm.group(0))
                            and facade._LLMS_HEADER_NEGATED_CLAUSE_RE.search(prefix)
                        ):
                            continue
                        target = bm.groupdict().get("target")
                        if target is not None and facade._is_neutral_guidance_target(target):
                            continue
                        _record("llm_instruction_header_steering", bline_no, f"{line.strip()[:60]} -> {bm.group(0)}")
                        matched_header = True
                        break
                    if matched_header:
                        break
                if matched_header:
                    break

    return {
        "detected": bool(matches),
        "match_count": len(matches),
        "rules_triggered": sorted(rules),
        "matches": matches,
    }


def _has_noindex(facade, value, *, is_header=False, google_only=False):
    if not value:
        return False
    headers = value if isinstance(value, (list, tuple)) else [value]
    target_bots = {"googlebot", "all", "*"}
    if not google_only:
        target_bots.update(b.lower() for b in (facade.BOT, *facade.AI_BOTS))
    for raw in headers:
        text = (raw or "").strip()
        if not text:
            continue
        if is_header:
            m = re.match(r"^([A-Za-z0-9_.-]+)\s*:\s*(.*)$", text)
            if m and m.group(1).lower() not in facade.ROBOTS_PARAM_DIRECTIVES:
                if m.group(1).lower() not in target_bots:
                    continue
                text = m.group(2)
        for directive in text.split(","):
            token = directive.strip().lower()
            if token in ("noindex", "none"):
                return True
    return False


def _ai_grounding_rank(facade, val):
    norm = str(val or "").strip().lower()
    if norm in facade._AI_GROUNDING_DISALLOW_VALUES:
        return 3
    if norm in facade._AI_GROUNDING_RESTRICTED_VALUES:
        return 2
    return 1 if norm else 0


def _extract_bing_ai_directives(facade, value, *, is_header=False):
    """Detect Bing noarchive/nocache (2027-03-01 deprecation) and ai-grounding directives.

    Applies strictly to generic (unscoped) directives and Bingbot scopes (bingbot, all, *).
    For X-Robots-Tag headers, tracks active agent scope across comma-delimited segments while
    distinguishing parameterized directives (ai-grounding, ai-training, max-*, unavailable_after)
    from bot names.
    """
    has_noarchive = False
    ai_grounding = None
    if not value:
        return has_noarchive, ai_grounding
    headers = value if isinstance(value, (list, tuple)) else [value]
    for raw in headers:
        text = (raw or "").strip()
        if not text:
            continue
        active_scope = None
        for segment in text.split(","):
            seg = segment.strip()
            if not seg:
                continue
            if is_header:
                m = re.match(r"^([A-Za-z][A-Za-z0-9_.-]*|\*)\s*:\s*(.*)$", seg)
                if m and m.group(1).lower() not in facade.ROBOTS_PARAM_DIRECTIVES:
                    active_scope = m.group(1).lower()
                    seg = m.group(2).strip()
                    if not seg:
                        continue
                if active_scope is not None and active_scope not in facade.BING_ROBOTS_SCOPES:
                    continue
            token = seg.lower()
            if token in ("noarchive", "nocache"):
                has_noarchive = True
            else:
                ag_m = re.fullmatch(r"ai-grounding(?:\s*[:=]\s*(.*))?", token)
                if ag_m:
                    val = (ag_m.group(1) or "").strip() or "present"
                    if ai_grounding is None or facade._ai_grounding_rank(val) >= facade._ai_grounding_rank(ai_grounding):
                        ai_grounding = val
    return has_noarchive, ai_grounding


def invalid_constant(_):
    raise ValueError("invalid JSON constant")


def _parse_declared_link(facade, base_url, raw_href, *, allow_private=False):
    """Parse a declared link (canonical/alternate) separately from fetch eligibility.

    Returns (target_display, valid_bool, error_or_none). Never allows control chars.
    """
    raw = (raw_href or "").strip() if isinstance(raw_href, str) else ""
    try:
        resolved = facade.resolve_link(base_url, raw, allow_private=allow_private)
        return resolved, True, None
    except ValueError as exc:
        if not raw:
            return "", False, "empty href"
        try:
            joined = urljoin(base_url, raw)
        except ValueError:
            joined = raw
        sanitized = re.sub(r"[\x00-\x1f\x7f]+", "", joined).strip()[:512]
        return sanitized, False, str(exc) or "invalid link"


class Page(HTMLParser):
    VOID = set(
        "area base br col embed hr img input link meta param source track wbr".split()
    )
    HIDDEN = {"style", "head", "script", "template", "noscript", "title"}
    HEAD_ONLY = {
        "html",
        "head",
        "title",
        "meta",
        "link",
        "base",
        "style",
        "script",
        "noscript",
        "template",
    }
    RAW_NON_TEXT = {"script", "style", "template", "noscript", "svg"}

    def __init__(self, url, *, allow_private=False):
        super().__init__()
        self.base = url
        self.origin = urlsplit(url)
        self.allow_private = bool(allow_private)
        self.links = []
        self._seen_hrefs = set()
        self.links_truncated = False
        self.canonical = []
        self.canonical_declarations = []
        self.alternate = []
        self.describedby = []
        self.blocks = self.invalid = self.streams = self.words = 0
        self.types = set()
        self.schema_date_published = []
        self.schema_date_modified = []
        self.schema_date_pairs = []
        self.script = None
        self.title_chunks = None
        self.title = ""
        self.description = ""
        self.has_viewport = False
        self.h1_count = 0
        self.missing_alt = 0
        self.missing_alt_srcs = []
        self.hidden = []
        self.hidden_text_depth = []
        self.raw_non_text_depth = []
        self.svg_depth = 0
        self.template_depth = 0
        self.hidden_prompt_hits = []
        self.body = False
        self.late_metadata = False
        self.noindex = False
        self.google_noindex_meta = False
        self.noarchive_meta = False
        self.ai_grounding_meta = None

    def _enter_body(self):
        self.body = True
        if "head" in self.hidden:
            idx = len(self.hidden) - 1 - self.hidden[::-1].index("head")
            del self.hidden[idx:]

    def _read_meta(self, tag, a):
        if tag == "meta":
            mname = a.get("name", "").lower()
            mcontent = a.get("content", "").strip()
            if mname == "robots":
                self.noindex |= self.facade._has_noindex(mcontent, is_header=False)
                na, ag = self.facade._extract_bing_ai_directives(mcontent, is_header=False)
                self.noarchive_meta |= na
                if ag is not None and (
                    self.ai_grounding_meta is None
                    or self.facade._ai_grounding_rank(ag) >= self.facade._ai_grounding_rank(self.ai_grounding_meta)
                ):
                    self.ai_grounding_meta = ag
            elif mname == "googlebot":
                self.google_noindex_meta |= self.facade._has_noindex(mcontent, is_header=False)
            elif mname == "bingbot":
                na, ag = self.facade._extract_bing_ai_directives(mcontent, is_header=False)
                self.noarchive_meta |= na
                if ag is not None and (
                    self.ai_grounding_meta is None
                    or self.facade._ai_grounding_rank(ag) >= self.facade._ai_grounding_rank(self.ai_grounding_meta)
                ):
                    self.ai_grounding_meta = ag
            elif mname == "description" and mcontent and not self.description:
                self.description = " ".join(mcontent.split())
            elif mname == "viewport" and mcontent:
                self.has_viewport = True

    def _read_describedby(self, href):
        # Reserve room for the two root files and one overflow indicator.
        if len(self.describedby) >= self.facade.MAX_LLMS_DISCOVERED + 3:
            return
        try:
            target = self.facade.resolve_link(
                self.base, href, self.origin.netloc, allow_private=self.allow_private,
                expected_scheme=self.origin.scheme,
            )
        except ValueError:
            return
        if urlsplit(target).path.endswith(("/llms.txt", "/llms-full.txt")) and target not in self.describedby:
            self.describedby.append(target)

    def handle_starttag(self, tag, attrs):
        if tag == "template":
            self.template_depth += 1
            return
        if self.template_depth > 0:
            return
        raw_keys = {k for k, _ in attrs}
        a = {k: v or "" for k, v in attrs}
        if tag == "body" or (
            not self.body and not self.raw_non_text_depth and tag not in self.HEAD_ONLY
        ):
            self._enter_body()
        if tag == "svg":
            self.svg_depth += 1
        if tag in self.RAW_NON_TEXT:
            self.raw_non_text_depth.append(tag)
        if tag == "div" and "hidden" in a and a.get("id", "").startswith("S:"):
            self.streams += 1
        style = a.get("style", "")
        is_layout_hidden = bool(
            re.search(
                r"(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*hidden)\s*(?:;|$)",
                style,
                re.I,
            )
        )
        is_css_hidden = is_layout_hidden or bool(
            re.search(
                r"(?:^|;)\s*(?:opacity\s*:\s*0(?:\.0+)?\s*(?:;|$)|font-size\s*:\s*0(?:px|em|rem)?\s*(?:;|$))",
                style,
                re.I,
            )
        )
        is_dom_hidden_text = (
            self.body
            and tag not in self.VOID
            and tag not in self.RAW_NON_TEXT
            and not self.raw_non_text_depth
            and ("hidden" in raw_keys or is_css_hidden)
        )
        if is_dom_hidden_text or (
            self.hidden_text_depth
            and tag not in self.VOID
            and tag not in self.RAW_NON_TEXT
            and not self.raw_non_text_depth
        ):
            self.hidden_text_depth.append(tag)
        if tag == "title" and not self.title and self.svg_depth == 0:
            self.title_chunks = []
        if tag == "h1" and not self.hidden and "hidden" not in raw_keys and not is_layout_hidden:
            self.h1_count += 1
        if tag == "img" and not self.hidden and "hidden" not in raw_keys and not is_layout_hidden:
            if "alt" not in raw_keys:
                self.missing_alt += 1
                if len(self.missing_alt_srcs) < 20:
                    self.missing_alt_srcs.append(a.get("src", "")[:200])
        if tag not in self.VOID and (
            self.hidden or tag in self.HIDDEN or "hidden" in raw_keys or is_layout_hidden
        ):
            self.hidden.append(tag)
        if (
            tag == "script"
            and a.get("type", "").split(";")[0].strip().lower() == "application/ld+json"
        ):
            self.blocks += 1
            self.script = []
        self._read_meta(tag, a)
        if (
            tag in ("title", "meta", "link")
            and self.body
            and self.svg_depth == 0
            and not (tag in ("meta", "link") and "itemprop" in raw_keys)
        ):
            self.late_metadata = True
        href = a.get("href", "")
        if tag == "a" and href:
            href_norm = href.strip()
            if href_norm and href_norm not in self._seen_hrefs:
                if len(self.links) < 1000:
                    self._seen_hrefs.add(href_norm)
                    self.links.append(href_norm)
                else:
                    self.links_truncated = True
        if tag == "base":
            if not href:
                return
            try:
                self.base = self.facade.resolve_link(self.base, href, allow_private=self.allow_private)
            except ValueError:
                pass
            return
        if tag != "link":
            return
        rel = a.get("rel", "").lower().split()
        if "describedby" in rel and href:
            self._read_describedby(href)
        if "canonical" in rel:
            target, valid, err = self.facade._parse_declared_link(
                self.base, href, allow_private=self.allow_private
            )
            if target:
                self.canonical.append(target)
            decl = {"href": target, "source": "html", "valid": valid}
            if err:
                decl["error"] = err
            self.canonical_declarations.append(decl)
        if "alternate" in rel and href:
            target, valid, err = self.facade._parse_declared_link(
                self.base, href, allow_private=self.allow_private
            )
            raw_lang = a.get("hreflang", "").strip()
            raw_type = a.get("type", "").strip()
            if valid:
                self.alternate.append(
                    {
                        "href": target,
                        "hreflang": raw_lang if self.facade.HREFLANG_RE.fullmatch(raw_lang) else "",
                        "type": raw_type if self.facade.MEDIA_TYPE_RE.fullmatch(raw_type) else "",
                    }
                )
            elif raw_lang and self.facade.HREFLANG_RE.fullmatch(raw_lang):
                self.alternate.append(
                    {
                        "href": target,
                        "hreflang": raw_lang,
                        "type": raw_type if self.facade.MEDIA_TYPE_RE.fullmatch(raw_type) else "",
                        "valid": False,
                        "error": err,
                    }
                )

    def handle_data(self, data):
        if self.template_depth > 0:
            return
        if self.title_chunks is not None:
            self.title_chunks.append(data)
        if self.script is not None:
            self.script.append(data)
        elif self.hidden_text_depth and not self.raw_non_text_depth:
            m = self.facade.SEARCHINJECT_RE.search(data)
            if m and len(self.hidden_prompt_hits) < 10:
                self.hidden_prompt_hits.append(m.group(0).strip()[:120])
        elif not self.hidden:
            self.words += len(data.split())

    def handle_endtag(self, tag):
        if tag == "template":
            if self.template_depth > 0:
                self.template_depth -= 1
            return
        if self.template_depth > 0:
            return
        if tag == "svg" and self.svg_depth > 0:
            self.svg_depth -= 1
        if tag in self.raw_non_text_depth:
            idx = len(self.raw_non_text_depth) - 1 - self.raw_non_text_depth[::-1].index(tag)
            del self.raw_non_text_depth[idx:]
        if tag == "title" and self.title_chunks is not None:
            self.title = " ".join("".join(self.title_chunks).split())
            self.title_chunks = None
        if tag == "script" and self.script is not None:
            try:
                obj = json.loads("".join(self.script), parse_constant=self.facade.invalid_constant)
                if not isinstance(obj, (list, dict)):
                    raise ValueError()
                self.types.update(self.facade.schema_types(obj))
                for rec in self.facade.schema_date_records(obj):
                    for d_pub in rec["datePublished"]:
                        if d_pub not in self.schema_date_published:
                            self.schema_date_published.append(d_pub)
                    for d_mod in rec["dateModified"]:
                        if d_mod not in self.schema_date_modified:
                            self.schema_date_modified.append(d_mod)
                    self.schema_date_pairs.append(rec)
            except (ValueError, RecursionError):
                self.invalid += 1
            self.script = None
        if tag in self.hidden_text_depth:
            idx = len(self.hidden_text_depth) - 1 - self.hidden_text_depth[::-1].index(tag)
            del self.hidden_text_depth[idx:]
        if tag in self.hidden:
            idx = len(self.hidden) - 1 - self.hidden[::-1].index(tag)
            del self.hidden[idx:]

    def report(self):
        return {
            "title": self.title,
            "description": self.description,
            "h1_count": self.h1_count,
            "has_viewport": self.has_viewport,
            "missing_alt_count": self.missing_alt,
            "missing_alt_srcs": self.missing_alt_srcs,
            "searchinject_hits": self.hidden_prompt_hits,
            "canonical": self.canonical[:10],
            "canonical_declarations": self.canonical_declarations[:10],
            **({"canonical_truncated": True} if len(self.canonical_declarations) > 10 else {}),
            "alternate": self.alternate[:50],
            **({"describedby": self.describedby} if self.describedby else {}),
            **({"alternate_truncated": True} if len(self.alternate) > 50 else {}),
            "hreflang_count": sum(bool(a["hreflang"]) for a in self.alternate),
            "links_truncated": self.links_truncated,
            "noindex_meta": self.noindex,
            **({"google_noindex_meta": True} if self.google_noindex_meta else {}),
            "noarchive_meta": self.noarchive_meta,
            "ai_grounding_meta": self.ai_grounding_meta,
            "json_ld_blocks": self.blocks,
            "invalid_json_ld": self.invalid + int(self.script is not None),
            "schema_types": sorted(self.types)[:50],
            "schema_dates": {
                "datePublished": self.schema_date_published,
                "dateModified": self.schema_date_modified,
                "pairs": self.schema_date_pairs,
            },
            "ssr": {
                "visible_word_estimate": self.words,
                "hidden_suspense": self.streams,
                "review": bool(self.streams or not self.words),
                "metadata_in_body": self.late_metadata,
            },
        }


def _split_rfc8288_entries(raw):
    entries = []
    buf = []
    in_angle = False
    in_quote = False
    escaped = False
    for ch in raw or "":
        if in_quote:
            buf.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_quote = False
        elif in_angle:
            buf.append(ch)
            if ch == ">":
                in_angle = False
        elif ch == "<":
            in_angle = True
            buf.append(ch)
        elif ch == '"':
            in_quote = True
            buf.append(ch)
        elif ch == ",":
            entry = "".join(buf).strip()
            if entry:
                entries.append(entry)
            buf = []
        else:
            buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        entries.append(tail)
    return entries


def parse_rfc8288_links(facade, base_url, header_values, *, allow_private=False, max_links=50):
    """Parse RFC 8288 HTTP Link headers into bounded discovery entries."""
    items = []
    for raw in header_values or ():
        for entry in facade._split_rfc8288_entries(raw):
            if len(items) >= max_links:
                return items
            match = re.match(r"^\s*<([^>\r\n]*)>(.*)$", entry, re.S)
            if not match:
                continue
            raw_target = match.group(1).strip()
            params_text = match.group(2) or ""
            params = {}
            for pm in re.finditer(
                r'([A-Za-z0-9_.-]+)\s*=\s*(?:"((?:[^"\\]|\\.)*)"|([^\s;]+))',
                params_text,
            ):
                key = pm.group(1).lower()
                if pm.group(2) is not None:
                    val = re.sub(r"\\(.)", r"\1", pm.group(2)).strip()
                else:
                    val = pm.group(3).strip()
                if key in ("rel", "type", "title", "hreflang"):
                    params[key] = val[:120]
            rel_str = params.get("rel", "")
            rel_tokens = rel_str.lower().split()
            raw_lang = params.get("hreflang", "")
            clean_lang = raw_lang if facade.HREFLANG_RE.fullmatch(raw_lang) else ""
            resolved, valid, err = facade._parse_declared_link(
                base_url, raw_target, allow_private=allow_private
            )
            if not valid and not any(tok in rel_tokens for tok in ("canonical", "alternate")):
                continue
            item = {
                "url": resolved,
                "rel": rel_str,
                "type": params.get("type", ""),
                "hreflang": clean_lang,
            }
            if not valid:
                item["valid"] = False
                if err:
                    item["error"] = err
            items.append(item)
    return items


def _is_html_compatible_canonical_link(facade, link_entry, *, source_url=None):
    """Return True only when an RFC 8288 Link entry is an HTML-compatible canonical target.

    Rejects explicitly non-HTML media types (e.g. application/pdf, text/plain, application/json)
    and obviously non-HTML file extensions (.pdf, .json, .xml, .txt, .md, images, archives, etc.).
    """
    if not isinstance(link_entry, dict):
        return False
    if "canonical" not in link_entry.get("rel", "").lower().split():
        return False
    if not link_entry.get("valid", True):
        return False
    target_url = link_entry.get("url")
    if not target_url or not isinstance(target_url, str):
        return False
    link_type = (link_entry.get("type") or "").split(";", 1)[0].strip().lower()
    if link_type and link_type not in ("text/html", "application/xhtml+xml"):
        return False
    try:
        path = urlsplit(target_url).path.lower()
    except ValueError:
        return False
    last_seg = path.rsplit("/", 1)[-1]
    if "." in last_seg:
        ext = "." + last_seg.rsplit(".", 1)[1]
        if ext in facade._NON_HTML_CANONICAL_EXTS:
            return False
    if source_url and link_type not in ("text/html", "application/xhtml+xml"):
        try:
            if facade._norm_canonical_url(target_url) == facade._norm_canonical_url(source_url):
                return False
        except ValueError:
            return False
    return True


def read_page(facade, response, *, allow_private=False):
    discovery_links = facade.parse_rfc8288_links(
        response.url, response.link_headers, allow_private=allow_private, max_links=51
    )
    headers_truncated = len(discovery_links) > 50
    discovery_links = discovery_links[:50]
    http_canonical_decls = []
    http_canonical = []
    for d in discovery_links:
        if "canonical" in d.get("rel", "").lower().split():
            if d.get("url"):
                http_canonical.append(d["url"])
            decl = {
                "href": d.get("url", ""),
                "source": "http_link",
                "valid": d.get("valid", True),
            }
            if d.get("error"):
                decl["error"] = d["error"]
            http_canonical_decls.append(decl)
    vary_tokens = [tok.strip().lower() for tok in (response.vary or "").split(",") if tok.strip()]
    x_robots = response.x_robots_tag or ""
    x_robots_source = response.x_robots_headers or ([x_robots] if x_robots else ())
    noindex_header = facade._has_noindex(x_robots_source, is_header=True)
    noarchive_header, ai_grounding_header = facade._extract_bing_ai_directives(x_robots_source, is_header=True)
    report = {
        **response.summary(),
        "url": response.url,
        "requested_url": response.requested_url or response.url,
        "redirect_hops": response.redirect_hops,
        "redirect_chain": list(response.redirect_chain),
        "x_robots_tag": x_robots or None,
        "noindex_header": noindex_header,
        **({"google_noindex_header": facade._has_noindex(x_robots_source, is_header=True, google_only=True)}
           if noindex_header else {}),
        **({"retry_after": response.retry_after} if response.retry_after else {}),
        "noarchive_header": noarchive_header,
        "ai_grounding_header": ai_grounding_header,
        "content_signal_header": facade._parse_policy_kv(response.content_signal),
        "content_usage_header": facade._parse_policy_kv(response.content_usage),
        "link_header_present": response.link_header or bool(discovery_links),
        "discovery_links": discovery_links,
        "http_canonical": http_canonical[:10],
        "canonical_declarations": http_canonical_decls[:10],
        "vary_accept": "accept" in vary_tokens or "*" in vary_tokens,
    }
    if not response.ok:
        return report, None
    if response.mime not in ("text/html", "application/xhtml+xml"):
        report["error"] = "expected HTML"
        return report, None
    page = facade.Page(response.url, allow_private=allow_private)
    codec = facade.SAFE_CHARSETS.get((response.charset or "").strip().lower(), "utf-8")
    try:
        page.feed(response.body.decode(codec, "replace"))
        page.close()
    except (ValueError, AssertionError, RecursionError):
        report["error"] = "HTML parse failed"
        return report, None
    page_data = page.report()
    combined_decls = (page_data.get("canonical_declarations") or []) + http_canonical_decls
    page_data["canonical_declarations"] = combined_decls[:20]
    if headers_truncated or len(combined_decls) > 20:
        page_data["canonical_truncated"] = True
    if headers_truncated:
        page_data["alternate_truncated"] = True
    has_md_alt = bool(page.describedby) or any(
        (d.get("type", "").lower().startswith("text/markdown") or d.get("url", "").partition("?")[0].endswith((".md", "/llms.txt", "/llms-full.txt")))
        and any(tok in d.get("rel", "").lower().split() for tok in ("alternate", "describedby"))
        for d in discovery_links
    ) or any(
        a.get("type", "").lower().startswith("text/markdown")
        or a.get("href", "").partition("?")[0].endswith((".md", "/llms.txt", "/llms-full.txt"))
        for a in page_data.get("alternate", [])
    )
    return {**report, **page_data, "has_markdown_alternate": has_md_alt}, page


def _llms_base(facade, value, file_url, allow_private):
    """Accept an absolute directory on the audited origin, never a different authority."""
    if not value or "?" in value or "#" in value:
        return None
    try:
        origin = urlsplit(file_url) if file_url else None
        return facade.clean_url(
            value if value.endswith("/") else value + "/",
            origin.netloc if origin else None,
            allow_private=allow_private,
            expected_scheme=origin.scheme if origin else None,
        )
    except ValueError:
        return None


def _llms_lines(content):
    """Skip fenced examples so sample directives and links never trigger probes."""
    fence = ""
    for raw in content.splitlines():
        line = raw.strip()
        if not line:
            continue
        if fence:
            if line.startswith(fence) and not line.strip(fence[0]):
                fence = ""
            continue
        marker = re.match(r"^(`{3,}|~{3,})", line)
        if marker:
            fence = marker[1]
            continue
        yield line


def _llms_link(match):
    """Keep valid relative and external links, excluding credentials from reports."""
    if not match or not match[1].strip():
        return None
    href = match[2]
    if href.startswith("<") and href.endswith(">"):
        href = href[1:-1]
    if not href or re.search(r"[<>\\\x00-\x1f\x7f]", href):
        return None
    try:
        parts = urlsplit(href)
        if parts.scheme not in ("", "http", "https") or "@" in parts.netloc:
            return None
        if (parts.scheme or href.startswith("//")) and (not parts.hostname or parts.port == 0):
            return None
    except ValueError:
        return None
    return href


def _analyze_llms_structure(facade, content, *, file_url=None, allow_private=False):
    """Check the leading H1, optional top-level base and H2 file lists."""
    has_h1 = bool(re.match(r"^#[ \t]+\S", content.lstrip("\ufeff \t\r\n")))
    seen = set()
    md_links = []
    list_count = 0
    section_start = None
    bad_item = False
    invalid_lists = 0
    base = {}
    for line in _llms_lines(content):
        if re.match(r"^##[ \t]+\S", line):
            if bad_item or section_start == list_count:
                invalid_lists += 1
            section_start = list_count
            bad_item = False
            continue
        directive = re.match(r"^Base URL\s*:", line, re.I)
        if directive:
            value = line[directive.end():].strip()
            valid_position = has_h1 and section_start is None and not base
            url = _llms_base(facade, value, file_url, allow_private) if valid_position else None
            base = {"base_url": url, "base_url_valid": url is not None}
            continue
        if _llms_link(facade._LLMS_LIST_LINK_RE.match(line)):
            list_count += 1
        elif section_start is not None and re.match(r"^(?:[-*+]|\d{1,9}[.)])\s", line):
            bad_item = True
        for match in facade._LLMS_MD_LINK_RE.finditer(line):
            href = _llms_link(match)
            if not href or href in seen:
                continue
            seen.add(href)
            path = href.partition("?")[0].partition("#")[0]
            if path.lower().endswith((".md", ".markdown")):
                md_links.append(href)
    if bad_item or section_start == list_count:
        invalid_lists += 1
    return {
        "has_h1": has_h1,
        "link_count": len(seen),
        "list_link_count": list_count,
        "md_link_count": len(md_links),
        "md_links": md_links,
        **base,
        **({"invalid_list_count": invalid_lists} if invalid_lists else {}),
        "valid": has_h1 and not invalid_lists and base.get("base_url_valid", True),
    }


def text_file(facade, r, *, check_brand_steering=False, check_structure=False, allow_private=False):
    report = r.summary()
    if r.ok:
        try:
            content = r.body.decode("utf-8-sig").strip()
            if not content or content.startswith("<") or r.mime == "text/html":
                raise ValueError()
            report.update(bytes=len(r.body), heading=content.startswith("# "))
            if check_structure:
                report["structure"] = facade._analyze_llms_structure(
                    content, file_url=r.url, allow_private=allow_private,
                )
            if check_brand_steering:
                report["brand_steering"] = facade.detect_llms_txt_brand_steering(content)
        except ValueError:
            report["error"] = "empty or unexpected text response"
            if check_structure and r.mime not in ("text/html", "application/xhtml+xml"):
                report["structure"] = facade._analyze_llms_structure("")
    return report


def _verify_agent_skills_v020(facade, site, resp):
    """Verify /.well-known/agent-skills/index.json against RFC v0.2.0 schema and SHA-256 digests."""
    schema_errors = []
    digest_mismatches = []
    digest_verified = 0
    skills_checked = 0
    truncated = False

    try:
        payload = json.loads(resp.body.decode("utf-8-sig"), parse_constant=facade.invalid_constant)
    except (UnicodeError, ValueError, RecursionError):
        return {
            "checked": True,
            "valid_schema": False,
            "schema_errors": ["invalid UTF-8 or JSON in /.well-known/agent-skills/index.json"],
            "skills_checked": 0,
            "digest_verified": 0,
            "digest_mismatches": [],
            "truncated": False,
        }

    if not isinstance(payload, dict):
        schema_errors.append("root must be a JSON object")
        return {
            "checked": True,
            "valid_schema": False,
            "schema_errors": schema_errors,
            "skills_checked": 0,
            "digest_verified": 0,
            "digest_mismatches": [],
            "truncated": False,
        }

    if payload.get("$schema") != facade.AGENT_SKILLS_SCHEMA_V020:
        schema_errors.append(
            f"$schema must equal '{facade.AGENT_SKILLS_SCHEMA_V020}'"
        )

    skills = payload.get("skills")
    if not isinstance(skills, list):
        schema_errors.append("'skills' must be a JSON array")
        skills = []

    valid_entries = []
    for idx, entry in enumerate(skills):
        if not isinstance(entry, dict):
            schema_errors.append(f"skills[{idx}] must be an object")
            continue
        name = entry.get("name")
        if (
            not isinstance(name, str)
            or not (1 <= len(name) <= facade.AGENT_SKILLS_MAX_NAME_LEN)
            or not facade.AGENT_SKILLS_NAME_RE.fullmatch(name)
        ):
            schema_errors.append(
                f"skills[{idx}].name must be 1-{facade.AGENT_SKILLS_MAX_NAME_LEN} lowercase alphanumeric/hyphen chars matching RFC v0.2.0"
            )
        desc = entry.get("description")
        if (
            not isinstance(desc, str)
            or not desc.strip()
            or len(desc) > facade.AGENT_SKILLS_MAX_DESCRIPTION_LEN
        ):
            schema_errors.append(
                f"skills[{idx}].description must be a non-empty string of at most {facade.AGENT_SKILLS_MAX_DESCRIPTION_LEN} characters"
            )
        stype = entry.get("type")
        if stype not in facade.AGENT_SKILLS_ALLOWED_TYPES:
            schema_errors.append(
                f"skills[{idx}].type must be one of {sorted(facade.AGENT_SKILLS_ALLOWED_TYPES)}"
            )
        raw_url = entry.get("url")
        resolved_url = None
        if not isinstance(raw_url, str) or not raw_url.strip():
            schema_errors.append(f"skills[{idx}].url must be a non-empty string")
        else:
            try:
                resolved_url = facade.resolve_link(
                    site.root + "/.well-known/agent-skills/index.json",
                    raw_url,
                    site.host,
                    allow_private=site.allow_private,
                    expected_scheme=site.scheme,
                )
            except ValueError as exc:
                schema_errors.append(f"skills[{idx}].url invalid or off-host: {exc}")
        raw_digest = entry.get("digest")
        digest_hex = None
        digest_match = (
            facade.AGENT_SKILLS_DIGEST_RE.fullmatch(raw_digest)
            if isinstance(raw_digest, str)
            else None
        )
        if not digest_match:
            schema_errors.append(
                f"skills[{idx}].digest must match 'sha256:<64 lowercase hex chars>'"
            )
        else:
            digest_hex = digest_match.group(1)

        if resolved_url and digest_hex and stype in facade.AGENT_SKILLS_ALLOWED_TYPES:
            safe_name = (name.strip()[:120] if isinstance(name, str) and name.strip() else f"skill-{idx}")
            valid_entries.append((safe_name, resolved_url, digest_hex))

    for name, skill_url, expected_hex in valid_entries:
        if skills_checked >= facade.MAX_AGENT_SKILLS_TO_VERIFY or site.stopped:
            truncated = True
            break
        skills_checked += 1
        r_sk = site.fetch(skill_url)
        if not r_sk.ok:
            digest_mismatches.append(
                {
                    "name": name,
                    "url": skill_url,
                    "expected": f"sha256:{expected_hex}",
                    "actual": None,
                    "status": r_sk.status or None,
                    "error": r_sk.error or f"HTTP {r_sk.status}",
                }
            )
            continue
        actual_hex = hashlib.sha256(r_sk.body).hexdigest().lower()
        if actual_hex.lower() != expected_hex.lower():
            digest_mismatches.append(
                {
                    "name": name,
                    "url": skill_url,
                    "expected": f"sha256:{expected_hex}",
                    "actual": f"sha256:{actual_hex}",
                    "status": r_sk.status,
                    "error": "sha256 digest mismatch",
                }
            )
        else:
            digest_verified += 1

    return {
        "checked": True,
        "schema_version": "0.2.0",
        "valid_schema": len(schema_errors) == 0,
        "schema_errors": schema_errors[:25],
        "skills_checked": skills_checked,
        "digest_verified": digest_verified,
        "digest_mismatches": digest_mismatches[:25],
        "truncated": truncated,
    }


def check_html_limited_bots(facade, literal):
    """Compare a supplied JS literal with bot tokens without executing code."""
    if literal is None:
        return {"state": "unknown from public HTML"}
    if not isinstance(literal, str) or len(literal) > 4096:
        raise facade.Refused("expected a regex literal of at most 4096 characters")
    match = re.fullmatch(r"/([A-Za-z0-9-]+(?:\|[A-Za-z0-9-]+)*)/(i?)", literal.strip())
    if not match:
        return {"state": "requires local review"}
    choices, flag = match.groups()
    terms = (choices.lower() if flag else choices).split("|")
    return {
        "state": "supplied literal",
        "token_matches": {
            bot: any(term in (bot.lower() if flag else bot) for term in terms)
            for bot in facade.AI_BOTS
        },
    }


def _norm_canonical_url(u):
    parts = urlsplit(u)
    path = parts.path or "/"
    query = "?" + parts.query if parts.query else ""
    return f"{parts.scheme}://{parts.netloc.lower()}{path}{query}"

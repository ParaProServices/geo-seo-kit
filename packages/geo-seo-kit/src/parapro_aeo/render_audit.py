"""Offline evidence for answers behind interaction gates and inconsistent prices."""

from __future__ import annotations

from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
import re
from typing import NamedTuple

from .bounded.html_extract import HTML_VOID_TAGS, JsonLdHtmlParser
from .common import (
    DEFAULT_DEADLINE_S,
    MAX_DEADLINE_S,
    MIN_DEADLINE_S,
    DeadlineBudget,
    emit,
    md,
    read_text,
    report_options,
    require,
    string,
    validate_no_linked_ancestors,
)
from .cro_audit import _is_hidden_element
from .render_pricing import compare_pricing
from .semantic_audit import prescreen_html_markup

RENDER_AUDIT_SCHEMA = "geo-seo-kit.render-audit.v1"
MAX_CHARS = 1_000_000
_MAX_FINDINGS = 200
_INPUTS = {
    "html": "Raw server HTML of the homepage or a single page to inspect.",
    "pricing_html": "Raw server HTML of /pricing.",
    "pricing_md": "Saved /pricing.md text.",
    "llms_txt": "Saved /llms.txt text.",
    "jsonld": "Optional standalone Product or Offer JSON-LD text.",
}
MCP_AUDIT_RENDER_INPUT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["html"],
    "properties": {
        **{
            name: {
                "type": "string",
                "description": description,
                "minLength": 1,
                "maxLength": MAX_CHARS,
                "pattern": r"\S",
            }
            for name, description in _INPUTS.items()
        },
        "timeout_seconds": {"type": "number", "minimum": MIN_DEADLINE_S, "maximum": MAX_DEADLINE_S},
    },
}

_BLOCKS = set(
    "article aside br div dl dt dd footer header h1 h2 h3 h4 h5 h6 li main p section table tr noscript".split()
)
_IGNORE = set("script style title svg canvas nav button select textarea del s".split())
_CONTROL_IGNORE = _IGNORE - {"button"}
_GENERIC_MIN_WORDS = 3
_LOADING = re.compile(r"(?:loading|please wait|loading (?:content|data))[\s.…!]*", re.I)


@dataclass
class _Gate:
    line: int
    reason: str
    panel: str = ""
    content: dict[tuple[str, str], list[str]] = field(default_factory=dict)
    explicit: set[tuple[str, str]] = field(default_factory=set)


class _Frame(NamedTuple):
    # The base parser's implied-close rules use the first two entries.
    tag: str
    gate: _Gate | None = None
    widget: str = ""
    kind: str = ""
    ignore: bool = False
    button: bool = False


def _widget(tag, attrs, hint):
    if attrs.get("id", "").startswith("S:") and "hidden" in attrs:
        return "suspense"
    if "suspense" in hint or "data-suspense" in attrs:
        return "suspense"
    if (
        tag == "dialog"
        or attrs.get("aria-modal", "").lower() == "true"
        or re.search(r"\b(modal|dialog|alertdialog)\b", hint)
    ):
        return "modal"
    if re.search(r"\b(tabpanel|tab-pane|tab-panel|tab-content)\b", hint) or "data-tab-panel" in attrs:
        return "tab"
    if re.search(r"\b(accordion|collapse|faq)\b", hint) or "data-accordion" in attrs:
        return "accordion"
    return ""


def _kind(tag, attrs, hint, parent):
    if tag == "table" or attrs.get("role", "").lower() in {"grid", "table"} or "comparison-table" in hint:
        return "comparison_table"
    if parent == "comparison_table":
        return parent
    if (
        "faq" in hint
        or "acceptedanswer" in hint
        or "suggestedanswer" in hint
        or "schema.org/answer" in hint
        or "data-faq-answer" in attrs
    ):
        return "faq_body"
    if parent == "faq_body":
        return parent
    if "answer" in hint or "data-primary-answer" in attrs or "data-answer" in attrs or "bluf" in hint:
        return "primary_answer"
    return parent


def _hidden_reason(tag, attrs, widget, controlled):
    classes = set(attrs.get("class", "").lower().split())
    aria_hidden = attrs.get("aria-hidden", "").lower()
    aria_expanded = attrs.get("aria-expanded", "").lower()
    data_state = attrs.get("data-state", "").lower()
    if _is_hidden_element(attrs):
        if "hidden" in attrs:
            return "hidden"
        if aria_hidden == "true":
            return "aria-hidden"
        return "inline style"
    if tag == "template":
        return "inert template"
    if tag == "dialog" and "open" not in attrs:
        return "closed dialog"
    if classes & {"hidden", "is-hidden", "d-none"}:
        return "hidden class"
    if widget and data_state in {"closed", "inactive", "collapsed"}:
        return "data-state"
    if widget and tag != "details" and aria_expanded == "false":
        return "collapsed control"
    if (
        "open" in attrs
        or classes & {"active", "show", "open", "in"}
        or data_state in {"open", "active"}
        or aria_hidden == "false"
    ):
        return ""
    if classes & {"tab-pane", "collapse", "modal"}:
        return "inactive panel class"
    if controlled:
        return "collapsed control"
    return ""


def _control_kind(attrs):
    if attrs.get("role", "").lower() == "tab" and attrs.get("aria-selected", "").lower() == "false":
        return "tab"
    if attrs.get("aria-expanded", "").lower() == "false":
        return "modal" if attrs.get("aria-haspopup", "").lower() == "dialog" else "accordion"
    return ""


def _shell(tag, attrs, hint):
    data_suspense = attrs["data-suspense"].lower() if "data-suspense" in attrs else None
    if (tag == "template" and attrs.get("id", "").startswith("B:")) or (
        data_suspense in {"", "pending", "loading", "fallback"} or "suspense-fallback" in hint
    ):
        return "suspense"
    if (
        tag == "client-only"
        or attrs.get("data-ssr", "").lower() == "false"
        or "client-only" in hint
        or ("data-client-only" in attrs and attrs["data-client-only"].lower() != "false")
        or attrs.get("data-dgst") == "BAILOUT_TO_CLIENT_SIDE_RENDERING"
    ):
        return "client-only"
    return ""


def _normalized(text):
    return " ".join(text.casefold().split())


class _ControlCollector(HTMLParser):
    def __init__(self, budget: DeadlineBudget):
        super().__init__()
        self.budget = budget
        self.controls: dict[str, tuple[str, int]] = {}
        self.ignore_stack: list[str] = []

    def handle_starttag(self, tag, attrs):
        self.budget.check("Scanning HTML controls")
        if self.ignore_stack or tag in _CONTROL_IGNORE:
            if tag not in HTML_VOID_TAGS:
                self.ignore_stack.append(tag)
            return
        a = {k: (v or "").strip() for k, v in attrs}
        control = _control_kind(a)
        if control:
            line = self.getpos()[0]
            for target in a.get("aria-controls", "").split():
                self.controls[target] = (control, line)

    def handle_endtag(self, tag):
        for index in range(len(self.ignore_stack) - 1, -1, -1):
            if self.ignore_stack[index] == tag:
                del self.ignore_stack[index:]
                break


def _collect_controls(html: str, budget: DeadlineBudget) -> dict[str, tuple[str, int]]:
    collector = _ControlCollector(budget)
    try:
        collector.feed(html)
        collector.close()
    except (AssertionError, RecursionError) as exc:
        raise ValueError("Malformed HTML in render audit") from exc
    return collector.controls


class _Document(JsonLdHtmlParser):
    def __init__(self, html: str, budget: DeadlineBudget):
        super().__init__()
        self.budget = budget
        self.visible: list[str] = []
        self.pricing_extras: list[str] = []
        self.gates: list[_Gate] = []
        self.shells: list[tuple[int, str]] = []
        self.pending_template = False
        self.targets: set[str] = set()
        self.scripts: list[str] = []
        prescreen_html_markup(html, max_chars=MAX_CHARS)
        self.controls: dict[str, tuple[str, int]] = _collect_controls(html, budget)
        try:
            self.feed(html)
            self.close()
        except (AssertionError, RecursionError) as exc:
            raise ValueError("Malformed HTML in render audit") from exc
        if self._flush_jsonld_buffer() is not None:
            self.scripts.append("")  # Unterminated script, record as unreadable.

    def handle_comment(self, data):
        # A completed <!--$--> boundary has server content. Only pending or
        # client-rendered boundaries need review, even when no body was sent.
        if data.strip() in {"$?", "$!"} and not (self.stack and self.stack[-1].ignore):
            self.shells.append((self.getpos()[0], "suspense"))
            self.pending_template = True

    def handle_starttag(self, tag, attrs):
        self.budget.check("Parsing server HTML")
        self._apply_implied_closes(tag)
        parent = self.stack[-1] if self.stack else _Frame("")
        a = {k: (v or "").strip() for k, v in attrs}
        line = self.getpos()[0]
        self._begin_jsonld_if_applicable(tag, a)
        if tag in _BLOCKS or tag in {"td", "th"}:
            self.handle_data("\n" if tag in _BLOCKS else " ")
        if not parent.ignore and a.get("id"):
            self.targets.add(a["id"])
        if tag in HTML_VOID_TAGS:
            return
        require(len(self.stack) < 256, "Excessively nested server HTML")
        if parent.ignore or tag in _IGNORE:
            visible_button = (
                (tag == "button" and not parent.ignore and not parent.gate and not _is_hidden_element(a))
                or (parent.button and tag not in _IGNORE and not _is_hidden_element(a))
            )
            if visible_button and (tag == "button" or tag in _BLOCKS):
                self.pricing_extras.append("\n")
            self.stack.append(_Frame(tag, parent.gate, ignore=True, button=visible_button))
            return
        hint = " ".join(a.get(key, "") for key in ("class", "id", "role", "itemprop", "itemtype")).lower()
        shell = _shell(tag, a, hint)
        if shell and not (self.pending_template and tag == "template"):
            self.shells.append((line, shell))
        self.pending_template = False
        controlled = self.controls.get(a.get("id"))
        widget = _widget(tag, a, hint) or (controlled[0] if controlled else parent.widget)
        kind = _kind(tag, a, hint, parent.kind)
        gate = parent.gate
        reason = _hidden_reason(tag, a, widget, controlled)
        if reason and not gate:
            panel = widget if controlled or a.get("role", "").lower() == "tabpanel" else ""
            gate = _Gate(line, reason, panel)
            self.gates.append(gate)
        if gate and not kind and widget == "accordion":
            kind = "faq_body"
        if gate and not kind and tag in {"p", "article", "main", "blockquote"}:
            kind = "primary_answer"
        self.stack.append(_Frame(tag, gate, widget, kind))

    def handle_endtag(self, tag):
        if tag in _BLOCKS:
            self.handle_data("\n")
        if tag == "button" and self.stack and self.stack[-1].button:
            self.pricing_extras.append("\n")
        if tag == "script":
            raw = self._flush_jsonld_buffer()
            if raw is not None:
                self.scripts.append(raw)
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                break

    def handle_data(self, data):
        if self._append_jsonld_chunk(data):
            return
        frame = self.stack[-1] if self.stack else _Frame("")
        if frame.ignore:
            if frame.button:
                self.pricing_extras.append(data)
            return
        if not frame.gate:
            self.visible.append(data)
        else:
            key = (frame.widget or "hidden", frame.kind or "primary_answer")
            if frame.kind or frame.widget:
                frame.gate.explicit.add(key)
            frame.gate.content.setdefault(key, []).append(data)

    def findings(self, path, text):
        visible = {_normalized(line) for line in text.splitlines() if line.strip()}
        for gate in self.gates:
            self.budget.check("Checking hidden answers")
            has_body = False
            for (widget, kind), parts in gate.content.items():
                lines = [_normalized(line) for line in "".join(parts).splitlines() if line.strip()]
                body = " ".join(lines)
                if not body or _LOADING.fullmatch(body):
                    continue
                words = len(body.split())
                if (widget, kind) not in gate.explicit and words < _GENERIC_MIN_WORDS:
                    continue
                has_body = True
                if all(line in visible for line in lines):
                    continue
                inferred = gate.reason in {
                    "collapsed control",
                    "inactive panel class",
                    "hidden class",
                    "data-state",
                }
                yield {
                    "code": f"hidden_{kind}",
                    "severity": "medium" if inferred else "high",
                    "source": path,
                    "line": gate.line,
                    "component": widget,
                    "reason": gate.reason,
                    "words": words,
                    "message": f"Check the {kind.replace('_', ' ')} in the {widget} container ({gate.reason}).",
                    "fix": "Render the answer in visible server HTML or provide an equivalent no-script fallback.",
                }
            if gate.panel and not has_body:
                yield {
                    "code": "empty_interactive_panel",
                    "severity": "medium",
                    "source": path,
                    "line": gate.line,
                    "component": gate.panel,
                    "message": "The interaction panel has no server-rendered answer text.",
                    "fix": "Supply a useful initial answer before the client loads.",
                }
        for line, component in self.shells:
            yield {
                "code": "client_only_shell",
                "severity": "medium",
                "source": path,
                "line": line,
                "component": component,
                "message": "A client-rendered or pending boundary may omit content without JavaScript.",
                "fix": "Verify the fallback contains the primary answer and comparison data.",
            }
        for target, (component, line) in self.controls.items():
            if target not in self.targets:
                yield {
                    "code": "missing_controlled_panel",
                    "severity": "medium",
                    "source": path,
                    "line": line,
                    "component": component,
                    "message": "A collapsed control references a panel absent from the server HTML.",
                    "fix": "Check the control target and include its content in the initial response.",
                }


def audit_render(
    *,
    html: str,
    pricing_html: str | None = None,
    pricing_md: str | None = None,
    llms_txt: str | None = None,
    jsonld: str | None = None,
    timeout_seconds: float = DEFAULT_DEADLINE_S,
) -> dict:
    """Audit supplied strings only. Never resolve URLs, load files or execute page code."""
    budget = DeadlineBudget.from_seconds(timeout_seconds)
    inputs = dict(
        html=html, pricing_html=pricing_html, pricing_md=pricing_md, llms_txt=llms_txt, jsonld=jsonld
    )
    for name, value in inputs.items():
        if value is not None or name == "html":
            checked = string(value, name)
            require("\x00" not in checked, f"{name} contains NUL byte")
            require(len(checked) <= MAX_CHARS, f"{name} exceeds {MAX_CHARS} characters")
    texts, scripts, pages = {}, {}, {}
    findings = []
    summary = {"high": 0, "medium": 0, "total_findings": 0}

    def record(finding):
        summary[finding["severity"]] += 1
        summary["total_findings"] += 1
        if len(findings) < _MAX_FINDINGS:
            findings.append(finding)

    for path, raw in (("/", html), ("/pricing", pricing_html)):
        if raw is None:
            continue
        doc = _Document(raw, budget)
        text = "".join(doc.visible)
        texts[path] = text + ("\n" + "".join(doc.pricing_extras) if doc.pricing_extras else "")
        scripts[path + "#jsonld"] = doc.scripts
        pages[path] = {"visible_words": len(text.split()), "jsonld_blocks": len(doc.scripts)}
        for finding in doc.findings(path, text):
            record(finding)
    if pricing_md is not None:
        texts["/pricing.md"] = pricing_md
    if llms_txt is not None:
        texts["/llms.txt"] = llms_txt
    if jsonld is not None:
        scripts["jsonld"] = [jsonld]
    pricing, drift = compare_pricing(texts, scripts, budget)
    for finding in drift:
        record(finding)
    budget.check("Rendering audit results")
    return {
        "schema": RENDER_AUDIT_SCHEMA,
        "ok": not summary["high"],
        "offline": True,
        "retrieval_model": "No JavaScript or external CSS. Review risks against the deployed response.",
        "bots": ["OAI-SearchBot", "PerplexityBot", "ClaudeBot"],
        "pages": pages,
        "pricing": pricing,
        "summary": summary,
        "findings": findings,
        "omitted_findings": summary["total_findings"] - len(findings),
    }


def _markdown(report):
    pricing = report["pricing"]
    lines = ["# Render audit", "", report["retrieval_model"], "", "## Pricing", "", pricing["status"]]
    for path, evidence in pricing["sources"].items():
        labels = [
            " ".join(filter(None, (p["currency"], p["amount"], p["period"]))) for p in evidence["prices"]
        ]
        if evidence["placeholder"]:
            labels.append("placeholder")
        lines.append(f"- {md(path)} — {', '.join(labels) or 'no explicit price'}")
    lines.extend(["", "## Findings", "", f"{report['summary']['total_findings']} findings"])
    for finding in report["findings"]:
        where = md(finding["source"])
        if "line" in finding:
            where += f" line {finding['line']}"
        lines.append(
            f"- [{finding['severity']}] {finding['code']} ({where}) — {finding['message']} {finding['fix']}"
        )
    if report["omitted_findings"]:
        lines.append(f"{report['omitted_findings']} additional findings omitted.")
    return "\n".join(lines) + "\n"


def configure(parser):
    parser.add_argument(
        "--html-file", "--homepage-html", dest="html", required=True, type=Path, help=_INPUTS["html"]
    )
    parser.add_argument("--pricing-html", type=Path, help=_INPUTS["pricing_html"])
    parser.add_argument("--pricing-md", type=Path, help=_INPUTS["pricing_md"])
    parser.add_argument("--llms-txt", type=Path, help=_INPUTS["llms_txt"])
    parser.add_argument("--jsonld-file", dest="jsonld", type=Path, help=_INPUTS["jsonld"])
    parser.add_argument("--fail-on-error", action="store_true", help="Exit 1 on high-severity findings")
    report_options(parser)


def run(args):
    files = {
        name: validate_no_linked_ancestors(getattr(args, name), role="input")
        for name in _INPUTS
        if getattr(args, name) is not None
    }
    for out_attr in ("json_out", "md_out"):
        out_path = getattr(args, out_attr, None)
        if out_path is not None:
            validate_no_linked_ancestors(out_path, role="output")
    report = audit_render(**{name: read_text(path) for name, path in files.items()})
    emit(args, report, _markdown(report), inputs=files.values())
    return int(args.fail_on_error and not report["ok"])

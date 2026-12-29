"""One ordered set of pure checks, shared by the local and LangGraph runners."""

import hashlib
import json
from collections import defaultdict
from typing import Any, Protocol, TypedDict, cast

from .state import STAGE_COUNT, AeoAuditState, Share, Status, share

try:
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.graph import END, START, StateGraph
    from langgraph.types import interrupt
    from langsmith import tracing_context
except (ModuleNotFoundError, ImportError) as exc:
    missing = getattr(exc, "name", "") or ""
    if missing and not missing.startswith(("langgraph", "langsmith")):
        raise
    HAS_LANGGRAPH = False
else:
    HAS_LANGGRAPH = True


class Update(TypedDict, total=False):
    fingerprints: dict[str, str]
    freshness_diff: dict[str, list[str]]
    lint_findings: list[str]
    audit_findings: dict[str, list[str]]
    claim_conflicts: list[str]
    accuracy_findings: list[str]
    sov_summary: Share
    budget_steps_used: int
    cost_micros_used: int
    budget_exhausted: bool
    status: Status
    pending_approvals: list[str]
    regressions: list[str]


class Check(Protocol):
    def __call__(self, state: AeoAuditState) -> Update: ...


def freshness(state: AeoAuditState) -> Update:
    current = {
        page["url"]: hashlib.sha256(
            json.dumps(page, sort_keys=True).encode()
        ).hexdigest()
        for page in state["pages"]
    }
    before = state["previous"]
    diff = {}
    if before is not None:
        old = before["fingerprints"]
        common = current.keys() & old.keys()
        diff = {
            "added": sorted(current.keys() - old.keys()),
            "removed": sorted(old.keys() - current.keys()),
            "changed": sorted(url for url in common if current[url] != old[url]),
            "unchanged": sorted(url for url in common if current[url] == old[url]),
        }
    return {"fingerprints": current, "freshness_diff": diff}


def lint(state: AeoAuditState) -> Update:
    # Imported evidence is evaluated at this metered stage. Keep it out of
    # the page fingerprint so a new rule alone cannot imply a content edit.
    source_findings = state["source_findings"]
    imported = set(source_findings.get("lint", []))
    findings = []
    for page in state["pages"]:
        # Native lint skips HTML inspection on these HTTP failures. Empty
        # placeholders in that case are not evidence of missing content.
        if not (page["title"] or page["description"] or page["text"]) and any(
            f"{page['url']} {code}" in imported
            for code in ("V02.fetch", "V02.status", "V02.content_type")
        ):
            continue
        for field, value in (
            ("title", page["title"]),
            ("description", page["description"]),
            ("text", page["text"]),
        ):
            if not value.strip():
                findings.append(f"{page['url']} missing {field}")
    findings.extend(sorted(imported))
    audit_findings = {k: v for k, v in source_findings.items() if k != "lint"}
    return {"lint_findings": findings, "audit_findings": audit_findings}


def conflicts(state: AeoAuditState) -> Update:
    values: dict[str, set[str]] = defaultdict(set)
    for page in state["pages"]:
        for key, value in page["claims"].items():
            values[key].add(value)
    return {
        "claim_conflicts": sorted(
            k for k, observed in values.items() if len(observed) > 1
        )
    }


def accuracy(state: AeoAuditState) -> Update:
    return {
        "accuracy_findings": [
            f"{page['url']} {'mismatch' if key in page['claims'] else 'missing'} {key}"
            for page in state["pages"]
            for key, expected in sorted(state["expected_claims"].items())
            if page["claims"].get(key) != expected
        ]
    }


def voice(state: AeoAuditState) -> Update:
    return {"sov_summary": share(state["mentions"], state["total_mentions"])}


def metered(check: Check) -> Check:
    def step(state: AeoAuditState) -> Update:
        cost = state["cost_micros_used"] + state["step_cost_micros"]
        if (
            state["budget_exhausted"]
            or state["budget_steps_used"] >= state["max_steps"]
            or cost > state["max_cost_micros"]
        ):
            return {"budget_exhausted": True, "status": "BUDGET_EXHAUSTED"}
        return {
            **check(state),
            "budget_steps_used": state["budget_steps_used"] + 1,
            "cost_micros_used": cost,
        }

    return step


STAGES = [
    (fn.__name__, metered(fn)) for fn in (freshness, lint, conflicts, accuracy, voice)
]
if len(STAGES) != STAGE_COUNT:
    raise RuntimeError(f"STAGE_COUNT mismatch: expected {STAGE_COUNT}, got {len(STAGES)}")


def _regressions(state: AeoAuditState) -> list[str]:
    prior = state["previous"]
    if prior is None or state["budget_exhausted"]:
        return []
    new = [f"Page removed: {url}" for url in state["freshness_diff"]["removed"]]
    categories = [
        ("Lint", state["lint_findings"], prior["lint_findings"]),
        ("Conflict", state["claim_conflicts"], prior["claim_conflicts"]),
        ("Accuracy", state["accuracy_findings"], prior["accuracy_findings"]),
    ]
    for source, items in state["audit_findings"].items():
        categories.append((source, items, prior["audit_findings"].get(source, [])))
    for category, current, previous in categories:
        new.extend(
            f"{category}: {item}" for item in sorted(set(current) - set(previous))
        )
    old, now = prior["sov_summary"], state["sov_summary"]
    if old["total_mentions"] and not now["total_mentions"]:
        new.append("Share of voice sample missing")
    elif (
        now["mentions"] * old["total_mentions"]
        < old["mentions"] * now["total_mentions"]
    ):
        new.append("Share of voice declined")
    return new


def prepare_review(state: AeoAuditState) -> Update:
    # Commit the status before interrupt(), which suspends without committing its node.
    pending = list(state["proposed_actions"])
    status: Status = "BUDGET_EXHAUSTED" if state["budget_exhausted"] else "COMPLETED"
    if pending:
        status = "AWAITING_HUMAN_APPROVAL"
    return {
        "pending_approvals": pending,
        "status": status,
        "regressions": _regressions(state),
    }


def outbound_action_gate(state: AeoAuditState) -> dict[str, Any]:
    if state["pending_approvals"]:
        interrupt(
            {
                "run_id": state["run_id"],
                "actions": state["pending_approvals"],
                "status": state["status"],
            }
        )
    # Even an explicit resume cannot dispatch anything from this package.
    return {}


class LocalStateRunner:
    """Return the same checkpoint-visible audit fields, with no framework metadata."""

    def invoke(
        self, state: AeoAuditState, config: dict[str, Any] | None = None
    ) -> AeoAuditState:
        del config
        result = state.copy()
        for _, step in STAGES:
            result.update(step(result))
            if result["budget_exhausted"]:
                break
        result.update(prepare_review(result))
        return result


def _route(state: AeoAuditState) -> str:
    return "stop" if state["budget_exhausted"] else "continue"


def build_graph(*, checkpointer: Any = None) -> Any:
    """Return a native compiled graph when available, or the sequential runner."""
    if not HAS_LANGGRAPH:
        if checkpointer is not None:
            raise RuntimeError("a checkpointer requires the langgraph extra")
        return LocalStateRunner()

    graph = StateGraph(AeoAuditState)
    graph.add_edge(START, STAGES[0][0])
    for index, (name, step) in enumerate(STAGES):
        graph.add_node(name, step)
        if index + 1 < len(STAGES):
            graph.add_conditional_edges(
                name,
                _route,
                {
                    "stop": "prepare_review",
                    "continue": STAGES[index + 1][0],
                },
            )
        else:
            graph.add_edge(name, "prepare_review")
    graph.add_node("prepare_review", prepare_review)
    graph.add_node("outbound_action_gate", outbound_action_gate)
    graph.add_edge("prepare_review", "outbound_action_gate")
    graph.add_edge("outbound_action_gate", END)
    return graph.compile(
        checkpointer=InMemorySaver() if checkpointer is None else checkpointer
    )


def run_audit(state: AeoAuditState) -> AeoAuditState:
    """Offline entry point. Keep checkpoint IDs and interrupt metadata out of reports."""
    if not HAS_LANGGRAPH:
        return LocalStateRunner().invoke(state)
    with tracing_context(enabled=False):
        result = build_graph().invoke(
            state, {"configurable": {"thread_id": state["run_id"]}}
        )
    return cast(
        AeoAuditState, {key: result[key] for key in AeoAuditState.__annotations__}
    )

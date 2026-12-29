# Choosing the AEO execution model

**Use a frontier model for interactive judgment. Use a bounded weekly job for repeatable measurements.** A scheduled job can run with the standard library alone. Add LangGraph when you need the native graph, checkpoint inspection, or a resumable human review boundary.

## Decision matrix

| Work | Owner and interface | Why | Human control |
| --- | --- | --- | --- |
| Initial setup and choosing target pages | Operator with Claude Code, Grok CLI, Codex, Antigravity, or Cursor | The operator explains the goal and the model uses thin CLI or MCP tools to inspect the current configuration. | Confirm scope and reviewed facts. |
| Dashboard navigation and changed web UIs | Interactive frontier model following an adaptive `SKILL.md` | Read the current screen, identify controls by meaning, and verify each result. Reinspect the UI when labels or layout change. | Stop when evidence is ambiguous or a write would be required. |
| Investigating a regression and fixing code | Frontier model with repository tools, tests, and local diffs | Explain the evidence, prepare a local patch, and rerun checks in context. | Review the diff before a separate PR or release decision. |
| Weekly audit from a fresh export | Scheduler invoking `geo-seo-cron-run` | Fixed checks, stable history, explicit ceilings, and reproducible reports. | Choose budgets and the collection scope in advance. |
| Weekly regression alerts and queued actions | Optional LangGraph with an injected saver | Inspect per-stage state and pause at a real interrupt. The scheduler can distinguish a regression from an incomplete audit. | Review the local digest. Any outbound action needs separate explicit authorization. |

### Keep the interactive tools thin

Give the model a skill describing the outcome, evidence to read, deterministic commands, success checks, and stop conditions. For example, inspect the current dashboard, locate the relevant measurement period, compare it with the local snapshot, and show the discrepancy before proposing a change. Prefer current labels and observed results over recorded coordinates. If the model cannot establish what a control does, it should stop.

One interactive model does the reasoning. CLI and MCP tools return data or run checks without invoking another model. That avoids a second inference bill. Switching to a better frontier model can improve the interactive workflow immediately without changing the audit engine. UI adaptation still depends on the evidence and tools available to the operator. The package ships the monitoring CLI. The interactive clients, MCP servers, and skills are integration choices.

## Weekly execution

A scheduler starts a single run after a collector has produced the week's local JSON. Collection, credentials, and scheduling belong to the host. The runner never visits a URL or infers a fact from prose.

```text
validated input + previous ISO week's JSON, if present
    |
    v
freshness -> lint -> conflicts -> accuracy -> voice
    |           |         |           |         |
    +-----------+---------+-----------+---------+
           completion or first budget stop
                        |
                        v
                 prepare_review
                        |
                        v
               outbound_action_gate
                  /             \
           no proposals       any proposal
                |                  |
               END           interrupt / local halt
```

Both engines share the same checks, budget guard, and review preparation. The CLI renders the returned state locally, including when paused.

| Stage | Evidence and decision |
| --- | --- |
| Freshness | SHA-256 of each normalized page record with sorted keys. Compare exact URLs to identify added, removed, changed, and unchanged pages. A change alone says nothing about accuracy. |
| Lint | Flag missing or blank title, description, and text. Include normalized kit lint codes and any brand, schema, Markdown parity, or CWV findings supplied by the collector. These labels are separate from the page fingerprints. |
| Conflicts | Flag a claim name when pages supply different string values for it. |
| Accuracy | Report missing or unequal values against the supplied reviewed expectations. The result depends on those expectations. |
| Voice | Divide brand mentions by all mentions. Display whole basis points rounded down. A zero denominator means no sample. Compare ratios by integer cross multiplication before display rounding. |

New lint, audit, conflict, or accuracy findings, removed pages, lost share of voice, and a missing previously available sample count as regressions. Each optional audit is compared only with labels from the same source. Earlier version 1 digests without `audit_findings` supply an empty set. The scheduler receives a local exit signal. The job never sends an alert itself. Use the [exit-code table](README.md#interpret-the-results) to route the result to an operator.

### Fail closed

Before each check, compare the next step and its configured cost with both ceilings. Equality is allowed. A failed check of either ceiling skips all remaining analysis. Input validation, budget checks, review control, and local reporting are unmetered so a zero budget still surfaces pending actions. The caps bound audit stages and their configured costs. They do not limit input size, elapsed time, or the upstream collector's spend.

Every proposed action goes through review. This includes email drafts and sends, form submissions, DNS changes, PR creation, publishing, and unknown writes. There is no action allowlist, automatic approval option, or outbound executor. `prepare_review` commits the pending list and waiting status before `outbound_action_gate` calls [LangGraph interrupt](https://docs.langchain.com/oss/python/langgraph/interrupts). This separate checkpoint ensures a suspended node cannot hide the waiting status. The sequential runner returns that same state immediately. Even a native resume ends without dispatching anything. Approval and execution belong to a separate human-controlled workflow.

## Two kinds of state

**Between weeks**, the stable JSON digest is the baseline. One directory represents one monitor. Rerunning week W reads `W-1.json` when present; if `W-1.json` is absent (for example after a skipped or budget-exhausted week), it falls back to the latest completed snapshot earlier than W and records `"baseline_gap": true` in the digest and Markdown warning so regressions are never silently dropped. No clock, random checkpoint ID, or raw interruption object enters the report. Missing history establishes a first observation. Partial files are excluded.

**Within one run**, the optional graph uses a [LangGraph checkpointer](https://docs.langchain.com/oss/python/langgraph/persistence). The CLI uses a fresh in-memory saver. Its process ends after rendering the reports, so the digest persists and the live interrupt does not. For inspection across restarts, embed the graph in a host with a durable, access-controlled local saver. Use a distinct thread ID per audit and the same ID when inspecting that audit.

```python
from langsmith import tracing_context
from parapro_aeo_langgraph.graph import build_graph
from parapro_aeo_langgraph.state import initial_state

def inspect_run(config, saver):
    state = initial_state(config)
    thread = {"configurable": {"thread_id": state["run_id"]}}
    with tracing_context(enabled=False):
        app = build_graph(checkpointer=saver)
        app.invoke(state, thread)
        return app.get_state(thread)
```

This example inspects a single run without weekly history. For weekly comparisons the CLI loads `read_baseline` into `state["previous"]` before invocation. A host can inject any saver that implements the synchronous LangGraph checkpointer interface (for example an encrypted, access-controlled local saver). Tests exercise injection and graph reconstruction using the native in-memory saver. Checkpoints contain the full input, so restrict access and retention.

The compiled graph supports the host's LangSmith integration. The offline entry point uses [tracing controls](https://docs.langchain.com/langsmith/trace-without-env-vars) to disable export. Keep remote tracing and external savers outside this unattended workflow. Any future external export requires separate human approval before it occurs.

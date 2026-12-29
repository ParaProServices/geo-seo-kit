# ParaPro AEO weekly monitor

Run a weekly answer engine optimization audit from local evidence. Prepare saved reports with `geo-seo`, convert them with `geo-seo-cron-collect`, and run `geo-seo-cron-run` to compare weekly ISO snapshots. The runner writes a Markdown briefing and JSON snapshot and signals regressions or pending review through its exit code. It makes no model calls and has no outbound action executor.

See [the architecture guide](ARCHITECTURE.md) for the interactive workflow, scheduler boundary, and approval model.

## Try it

Use Python 3.11 or newer. From `packages/geo-seo-cron` in the repository, the standard-library runner needs no installation. In PowerShell, run

```powershell
$env:PYTHONPATH = "src"
python -m parapro_aeo_langgraph.cli --config examples/run_config.json --out-dir digests
python -m unittest discover -s tests -v
```

On a POSIX shell, the test command is `PYTHONPATH=src python -m unittest discover -s tests -v`.

To install the console command in your environment, choose one package variant.

| Variant | Install command | Execution |
| --- | --- | --- |
| Base | `python -m pip install .` | Installs the matching geo-seo-kit release. Uses the sequential runner when LangGraph is absent. |
| Optional graph | `python -m pip install ".[langgraph]"` | Uses a compiled LangGraph state graph with checkpointed interrupts. |

```text
geo-seo-cron-run --config examples/run_config.json --out-dir digests
geo-seo-cron-run --config examples/run_config.json --out-dir digests --max-budget-usd 0.50 --dry-run --json
geo-seo-cron-run --version
geo-seo-cron-collect --version
```

The [example](examples/run_config.json) is synthetic. Expect `2026-W50 COMPLETED regressions=0`, a 40.00% share of voice, and two files, `digests/2026-W50.md` and `digests/2026-W50.json`. Its URL is a label and is never fetched.

`--dry-run` evaluates the same history and budget without writing files. Add `--json` for a single object on stdout. With no earlier snapshots the example prints

```json
{"baseline_gap": false, "baseline_week": null, "estimated_cost_micros": 0, "exit_code": 0, "would_regress": false}
```

`estimated_cost_micros` counts the stages the current budget permits. `would_regress` stays true when review takes precedence over a regression. Exit 4 means comparison was incomplete even when `would_regress` is false. The process returns the reported exit code. Input and I/O failures go to stderr. Using `--json` without `--dry-run` exits 2.

## Where the input comes from (`geo-seo-cron-collect`)

Use `geo-seo-cron-collect` to turn local `geo-seo` outputs into a validated `run_config.json` without hand-typing page records.

```sh
# 1. Capture extractability lint JSON with geo-seo (from saved HTML or approved URL)
geo-seo lint --html-file saved/home.html --url https://example.com/ --json-out lint-home.json

# 2. Build run_config.json (optionally reading mentions/total_mentions from geo-seo tracker state.json)
geo-seo-cron-collect \
  --monitor-id example-site \
  --week 2026-W50 \
  --lint-json lint-home.json \
  --tracker-state tracker/state.json \
  --brand example \
  --max-budget-usd 1.00 \
  --out run_config.json

# Note: native `geo-seo lint` JSON does not extract structured claims. Only pass
# `--expected-claims expected_claims.json` when your `--lint-json` input consists of
# page objects that include a `"claims": {"<key>": "<value>"}` mapping.

# 3. Run the weekly monitor (add --dry-run to evaluate without writing files)
geo-seo-cron-run --config run_config.json --out-dir digests/example-site
```

The collector preserves page and language-pair finding codes, including `V02.noindex` and `V02.canonical`. It also checks saved HTTP evidence for fetch errors (`V02.fetch`) and non-200 responses (`V02.status`). When a fetch, status or content-type error prevents HTML inspection, the runner skips missing-content alerts for that empty page. Native lint supplies `metrics.description` and `metrics.first_200` for inspected pages. The collector never infers claims from that text.

Add any of these repeatable options to the collect step alongside `--lint-json`. Use the same sources each week.

| Option | Local evidence | Weekly labels |
| --- | --- | --- |
| `--brand-audit-json brand.json` | `geo-seo brand-audit score`, `diff`, `trend` or `compare-surfaces` JSON | Drift and divergence categories with stable hashed references, or adverse verdicts (`REGRESSED`, `MIXED`, `INSUFFICIENT_DATA`). |
| `--schema-audit-json schema.json` | `geo-seo schema-audit --html-file saved/home.html --url https://example.com/ --json-out schema.json` | Target and finding code. |
| `--md-parity-json parity.json` | `geo-seo md-parity --html-file saved/home.html --md-file saved/home.md --url https://example.com/ --json-out parity.json` | Target and finding code. |
| `--cwv-json cwv.json` | `geo-seo cwv mobile.json --template home > cwv.json` | Target, template and each metric failure. CWV exit 1 still emits a report. Exit 2 indicates invalid input. |

Keep the original reports privately for investigation. The collector drops raw diagnostic messages, claim details from brand reports, and prompts. It deduplicates identical labels within each source. New labels count as regressions against a completed baseline, including when a source is added for the first time. Omitting an optional report leaves that source unmeasured for the week.

## Feed the weekly job

Have the upstream collector export a fresh UTF-8 JSON file each week. Schedule **one invocation per monitor per week** after that export succeeds. Use a stable, private local directory per monitor (the runner verifies directory-wide `monitor_id` ownership and takes an exclusive `.aeo-cron.lock` lockfile to prevent concurrent overlap). Keep the same run ID and input for retries. The executable runs once and does not install a scheduler.

The lock records `pid`, `hostname`, and `created_utc` as JSON. Contention exits 1 immediately by default. Set `--lock-timeout 30` to wait up to 30 seconds (finite range 0–3600). After a process is killed, retry with `--force-stale-lock` to recover a valid local lock only when the OS confirms its PID is gone. Time alone never permits takeover. Live, foreign, future-dated, malformed, linked, and legacy PID-only locks require investigation. Dry runs never acquire or recover locks.

| Field | Contract |
| --- | --- |
| `monitor_id`, `run_id` | Required nonempty single-line strings. Keep the monitor stable and use a unique run ID per audit. |
| `week` | Required ISO week such as `2026-W50`. Determines the report names and the exact preceding week. |
| `pages` | Required nonempty array. Each object has a unique absolute HTTP(S) `url` and optional strings `title`, `description`, `text`, plus optional `claims` mapping names to string values. Missing text fields become empty strings. |
| `source_findings` | Optional collector-generated mapping from `lint`, `brand-audit`, `schema-audit`, `md-parity` or `cwv` to arrays of single-line labels. The lint stage merges lint labels into `lint_findings` and reports other sources under `audit_findings`. |
| `expected_claims` | Optional string mapping of reviewed facts that every page should contain. Defaults to an empty mapping. Scope each monitor to pages that share those expectations. |
| `mentions`, `total_mentions` | Nonnegative integer counts of brand mentions and all sampled mentions. Both default to zero. Brand mentions cannot exceed the total. |
| `max_steps` | Nonnegative integer, default 5. Each audit stage consumes one step. |
| `step_cost_micros`, `max_cost_micros` | Nonnegative integer cost per stage and run ceiling in millionths of one budget unit. Both default to zero. These are configured accounting amounts. No provider is billed by the runner. |
| `proposed_actions` | Optional list of nonempty action labels. Every entry requires review, including unknown labels. Supply no credentials, addresses, or draft bodies. |

Unknown configuration fields, duplicate JSON keys, and inputs or serialized JSON snapshots exceeding 8 MiB fail validation (exit 2). Keep secrets and personal data out of URLs, claims, and proposals. Raw pages and expected values are excluded from the digests. The files retain URLs, hashes, finding labels, and pending proposals.

## Interpret the results

The JSON file doubles as the next week's baseline. The monitor compares against the same monitor's immediately preceding ISO week (`W-1.json`); if `W-1.json` is absent (for example after a skipped or budget-exhausted week), it falls back to the latest completed snapshot earlier than `W` and sets `"baseline_gap": true` in the digest and Markdown warning so regressions are never silently disabled. An invalid or cross-monitor snapshot fails closed (exit 2). Completed reruns automatically remove superseded `W.partial.*` files. Unchanged inputs and history produce byte-identical files. Each file is replaced atomically with `fsync`, JSON written last.

| Exit | Meaning | Operator response |
| --- | --- | --- |
| 0 | Completed without a new regression | Review any existing findings in the digest. |
| 1 | I/O or runtime failure | Check the input, local storage, and runtime before retrying. |
| 2 | Invalid arguments, input, or history | Correct the data or directory selection. |
| 3 | Human review required | Read `pending_approvals`. Review any regressions in the same digest. |
| 4 | Budget exhausted | Inspect `*.partial.md` and `*.partial.json`. These never replace a completed snapshot. |
| 5 | Regression detected | Inspect `regressions` and compare the affected evidence. |

Budget exhaustion takes precedence over review in the exit code. A pending action still sets `AWAITING_HUMAN_APPROVAL`. Completed analysis with pending proposals can serve as a baseline. Partial reports cannot. Review takes precedence over a regression alert. No exit code authorizes a write.

To exercise the comparison, run the example first. In a copy, change the week to `2026-W51`, use a new run ID, and reduce `mentions` to 2. Run with the same output directory. The new report shows a decline to 20.00% and exits 5. Adding `"proposed_actions": ["draft_email"]` produces exit 3 and preserves the regression.

## Scheduling examples

Choose one scheduler per monitor. Both examples run `/opt/geo-seo-cron/bin/geo-seo-cron-run` with a ten-minute limit, a 30-second lock wait and dead-owner recovery. Install the package into that virtual environment. Keep the executable and the weekly export at `/etc/geo-seo-cron/run_config.json` read-only for the runner. Publish the fresh export atomically before the scheduled time. Retain `/var/lib/geo-seo-cron` across runs as private, writable history for one monitor.

Both templates treat 0, 3 (review) and 5 (regression) as completed audits. Exit 4 (budget exhausted) and unexpected nonzero exits fail the job. Check the local digest after each alert. Installed examples are under `share/geo-seo-cron/examples` in the virtual environment.

### systemd

Create a dedicated `geo-seo-cron` system user and group with read access to the configuration. Copy the [service](examples/geo-seo-cron.service) and [timer](examples/geo-seo-cron.timer) to `/etc/systemd/system/`. The service creates the private state directory and runs with network isolation and a read-only system filesystem. The timer fires Mondays at 07:00 UTC with up to five minutes of jitter and catches up after downtime.

```sh
sudo systemctl daemon-reload
sudo systemctl enable --now geo-seo-cron.timer
systemctl list-timers geo-seo-cron.timer
journalctl -u geo-seo-cron.service
```

### GitHub Actions

Copy the [weekly workflow](examples/geo-seo-cron.yml) into `.github/workflows/` in a trusted repository. Restrict the `geo-seo-cron` runner group to that workflow and a single persistent Linux runner. Give its account private access to the history directory. Keep untrusted pull requests off this host. The job runs Mondays at 07:07 UTC or on manual dispatch from the default branch. It uses the preinstalled CLI, skips checkout, and leaves digests on the host. The step records `audit_exit` and emits warnings for review or regression.

[MIT license](LICENSE)

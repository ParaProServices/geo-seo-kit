# Playbook: Recursive Buyer-Panel AEO & Competitor Reverse-Engineering Loop

This playbook operationalizes a **repo-stored, recursive AEO loop** using `geo-seo buyer-panel` (`geo-seo-kit` v1.2.0+) and `aeo_audit_buyer_panel` (MCP). Methodology acknowledges MIT-licensed [`wespreadjam/openaeo`](https://github.com/wespreadjam/openaeo) alongside `geo-seo-kit`'s multi-run noise-floor and z-test rigor.

## 1. Build & Freeze a Dual-Cohort Prompt Panel

Create `aeo/panel.json` from real product capabilities (not raw keyword tools):

- **`category` cohort:** Buyer questions using category language (`best`, `persona`, `price`, `alternatives`, `vs`, `howto`).
- **`job` cohort:** Buyer questions phrased strictly in the customer's problem language with all category vocabulary and vendor names listed in `banned_job_words`.
- **`branded` cohort:** Diagnostic accuracy prompts kept completely out of visibility scores.
- **Commercial multi-sampling:** Set `"samples": 3` on high-intent commercial prompts (`best`, `alternatives`, `vs`, `price`) because single web-grounded runs flip `#1` picks at high rates.

Validate before collecting:

```sh
geo-seo buyer-panel validate --panel aeo/panel.json --prior-panel aeo/panel-prev.json --out aeo/validation.json
```

## 2. Collect Uncontaminated Multi-Engine Answers

Generate your consumer-app paste pack and clean-folder Claude probe commands:

```sh
geo-seo buyer-panel paste-pack --panel aeo/panel.json --claude-model claude-opus-5-6 --out aeo/paste-pack.md
```

- Run consumer-app prompts in **Temporary Chat / incognito** sessions so personal memory does not bias answers.
- Run automated coding-agent probes from an **empty temporary directory** (`mktemp -d`) so local `CLAUDE.md` files never leak the brand.
- Save raw answer text and cited URLs verbatim—never summarize raw answers before scoring.

## 3. Score, Reverse-Engineer Wins & Build Evidence-Gated Action Cards

```sh
geo-seo buyer-panel score --panel aeo/panel.json --answers aeo/answers-2026-12-22.json --json-out aeo/results-2026-12-22.json --md-out aeo/report-2026-12-22.md
```

Review the split outputs in order:

1. **Category vs. Job Words Gap (`by_cohort`):** If category visibility is high and job visibility is near zero, buyers who do not know your category name never see you.
2. **5-Label Loss Taxonomy (`summary.loss_taxonomy`):**
   - `wrong_facts` → fix your own pages first, then draft source corrections.
   - `cited_not_picked` → add a positioning opener, explicit pricing, and comparison table to the page AI already reads.
   - `open_ground` → publish concise, direct buyer-question answer pages where no vendor owns the prompt.
   - `named_not_picked` → publish sourced comparison/proof pages addressing the specific objection.
   - `not_in_running` → target independent third-party lists, benchmarks, Reddit threads, and YouTube videos that win citations (`top_independent_domains`).
3. **Untracked Competitors (`untracked_discovery`):** Add recurring rivals recommended in `>=2` answers to `panel.json` and rescan the saved raw answers (zero recollection cost).
4. **Evidence-Gated Action Cards (`action_cards`):** Prioritize strictly by weighted high-intent purchasing prompts movable. Every card must cite prompt IDs and URLs; outreach stays **drafts only** until human approval.

5. **Repeated Runs (`sampling`):** Read the mean citation share with its 95% interval, and how often runs of one prompt agree. More runs steady each prompt's share; only more prompts narrow the interval. `ci_status: single_run` means there is no interval yet.
6. **Brand Seats (`brand_seats`):** Count the distinct brands an engine offers in each query cluster. Add an optional `"cluster"` label to prompts to group them; otherwise the cohort is used. The [design note](../../packages/geo-seo-kit/docs/buyer-panel-sampling.md) defines both sections.

## 4. Make It Recursive (Weekly Diff + Shipped Log)

After shipping fixes (allow 2–4 weeks for recrawl), rerun the **exact same frozen prompt IDs** on the same engines and diff:

```sh
geo-seo buyer-panel diff --baseline aeo/results-baseline.json --current aeo/results-rerun.json --shipped aeo/shipped.json --out aeo/diff-rerun.json
```

Only claim lift when movement clears both the multi-run noise floor and the two-proportion z-test (`p < 0.05`), and report movement at the exact level supported: `retrieval` → `mention` → `recommendation` → `first_place`.

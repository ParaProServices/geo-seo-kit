# Design note: repeated runs and brand seats in `buyer-panel score`

An answer engine can give a different answer each time it receives the same prompt. This note fixes how `geo-seo buyer-panel score` turns repeated runs into a share, an interval and stability figures, and what it counts as a brand seat.

Both features only add fields. `sampling` and `brand_seats` are new top-level keys of the `mode: "score"` report. Every earlier key keeps its name, value and order, and the schema identifier stays `geo-seo-kit.buyer-panel.v1`.

## Terms

| Term | Meaning |
| --- | --- |
| Run | One valid answer to one prompt on one engine and surface. `sample_index` numbers the runs. Collection errors are not runs. |
| Cell | All runs of one prompt on one engine and surface. |
| Citation share | The share of runs in which the target's own site is cited (`own_site_cited`). |
| Group | A set of cells: the whole discovery panel, one engine and surface, or one query cluster. Branded prompts are excluded, as in the headline figures. |

## Share and interval for one cell

For `x` citing runs out of `n`, the share is `p = x / n`. The interval is the two-sided 95% Wilson score interval with `z = 1.959964`:

```text
centre = (p + z² / 2n) / (1 + z² / n)
half   = z / (1 + z² / n) * sqrt(p (1 - p) / n + z² / 4n²)
```

The formula is in the [NIST/SEMATECH e-Handbook, section 7.2.4.1](https://www.itl.nist.gov/div898/handbook/prc/section2/prc241.htm).

The usual textbook interval, `p ± z sqrt(p (1 - p) / n)`, does not fit this data. It has zero width when a site is cited in none or all of the runs, and its limits can fall outside 0 to 100%. The Wilson limits stay inside that range and keep a width at 0% and 100%. Brown, Cai and DasGupta compared the alternatives and recommend the Wilson interval (or the Jeffreys interval) for small `n`: [Interval Estimation for a Binomial Proportion, Statistical Science 16(2), 2001](https://doi.org/10.1214/ss/1009213286).

Few runs give wide intervals. Three citing runs out of three give 43.9% to 100%.

## Share and interval for a group

Runs of one prompt are not independent prompts. Ten prompts run three times are not thirty prompts, so a group is not pooled into one large `x / n`.

1. Each prompt gets one share: the mean of its cell shares, so an engine with more runs does not weigh more.
2. The group mean is the mean of the `m` prompt shares. Each prompt counts once.
3. The interval is the Wilson formula with `p` = group mean and `n = m`, the number of distinct prompts.

Using `m` is the cautious end of the usual correction for clustered samples. [Kish's design effect](https://en.wikipedia.org/wiki/Design_effect) is `1 + (r - 1) ρ` for `r` runs per prompt with intraclass correlation `ρ`. At `ρ = 1`, repeated runs add nothing and the effective sample size is `m`. It cannot understate the sampling variance for independent prompts: a value between 0 and 1 with mean `p` has a variance of at most `p (1 - p)`. More runs per prompt therefore make each prompt share more reliable but do not narrow the group interval. More prompts do.

A Student-t interval over the runs (one panel share for each run number) or an interval built only from the variance within prompts is not reported. Both describe the same fixed prompts again, not other prompts buyers may ask. Both also shrink to zero width when all runs agree, which with two or three runs happens easily and proves little.

The group mean can differ from the existing `citation_rate_pct`, which pools answers. They agree when every prompt has the same number of runs on every engine.

## When there is no interval

The interval fields are `null`, never equal limits, and `ci_status` gives the reason:

| `ci_status` | Condition |
| --- | --- |
| `ok` | Interval reported. |
| `no_answers` | No valid run. The share is `null` too. |
| `single_run` | One run in the cell, or no cell in the group has more than one run. |
| `single_prompt` | The group holds one prompt. Read the interval of its cells instead. |

A panel run once still reports its share. It says nothing about variation between runs, so variance and stability are also `null`.

## Stability of a model

These figures use only cells with at least two runs:

- `within_prompt_variance` is the mean of the unbiased cell variances `n / (n - 1) * p (1 - p)`. It is 0 when every cell repeats itself and at most 0.5 (two runs that disagree).
- `citation_agreement_pct` is the chance that two different runs of the same cell agree on whether the site is cited, averaged over cells.
- `brand_seat_overlap_pct` is the mean Jaccard overlap of the brand seats of two runs of the same cell, averaged over cells. Two runs without any brand agree fully.
- `prompts_with_mixed_results` counts prompts with a cell in which some runs cite the site and others do not.

They describe an engine and surface at the time of collection. The kit does not label an engine "stable" or "unstable", because no threshold for that has a source.

## Brand seats

A **brand seat** is one distinct brand that at least one valid discovery answer in a query cluster puts in front of the buyer. A brand takes a seat in an answer in one or more of three ways, which are also counted separately:

- `recommended`: the answer recommends it (labeled in `recommended`, or inferred by the existing rules);
- `named`: a tracked brand is named in the prose;
- `site_cited`: a tracked brand's own domain is cited.

One brand is one seat however often it appears in an answer, across runs or across engines. A cited third-party domain that belongs to no tracked brand is not a seat. Capitalized words in the prose that match no tracked brand are not seats either: that list (`recurring_prose_entities`) is a guess, not a count.

A **query cluster** is the optional `cluster` label of a prompt. Prompts without one fall into a cluster named after their cohort (`category` or `job`). `cluster_source` keeps a declared label apart from a cohort with the same name.

Up to 50 seats are listed for each cluster; the counts always cover all of them.

Distinct seats can only grow as runs are added. Compare the counts of two clusters only when they have a similar number of answers, which is reported next to them.

### Name normalization

Names are compared in this form:

1. remove `™`, `®`, `©` and invisible format characters;
2. apply Unicode NFKC and case folding;
3. collapse white space and strip punctuation at both ends;
4. drop trailing legal forms (`Inc`, `Incorporated`, `LLC`, `LLP`, `Ltd`, `Limited`, `Corp`, `Corporation`, `GmbH`, `PLC`, with or without dots) if something else remains.

The result is looked up among the tracked names, aliases and domains, normalized in the same way. If two tracked brands become equal, the exact spelling decides and they stay apart. An untracked name forms its own seat.

There is no fuzzy matching. `RivalCo` and `Rival Co` are two seats unless one is listed as an alias of a tracked brand. `Co` and `Company` are kept, because they are often part of the name. Two unrelated untracked firms that differ only in legal form count as one.

## Known limits

- The interval covers sampling variation only. It does not cover a biased choice of prompts, personalization, or an engine that changes between runs.
- Prompts are treated as independent of each other. Close rewordings of one question are not, and make the interval too narrow.
- `buyer-panel diff` is unchanged. Its tests pool answers, so with repeated runs its p-values are too small. Treat a result near the threshold as unproven.

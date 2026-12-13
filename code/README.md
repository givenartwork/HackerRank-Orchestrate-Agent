# Are the Campaigns Working? — campaign allocation agent

A deterministic, evidence-first agent that decides which ads to fund, where,
and for how much, for each request in `dataset/marketing_requests.csv`, plus an
independent evaluator that audits every plan.

## Setup

Python 3.10+ and the standard library only (no third-party packages).

```bash
git clone https://github.com/interviewstreet/hackerrank-orchestrate-december26.git
cd hackerrank-orchestrate-december26
# copy this code/ folder into the checkout (or unzip code.zip into code/)
```

## Reproduce `output.csv` (one command)

```bash
python3 code/main.py
```

Writes `output.csv` at the repository root (500 rows) and per-case agent traces
to `code/traces/output_traces.jsonl`.

## Reproduce the evaluation

```bash
python3 code/evaluation/main.py
```

Writes `code/evaluation/evaluation.md` (one verdict per scored `case_id`).
To check against the worked samples:

```bash
python3 code/main.py --requests dataset/sample_marketing_requests.csv --out sample_run.csv
python3 code/evaluation/compare_samples.py dataset/sample_output.csv sample_run.csv
python3 code/evaluation/main.py --requests dataset/sample_marketing_requests.csv --output sample_run.csv --traces code/traces/sample_run_traces.jsonl --gold dataset/sample_output.csv --report sample_eval.md
```

Current results: 37/37 sample plans match the worked allocations and
unallocated budgets exactly, and all 270 worked decision-metric rows match.

## How the agent works

`agent/tools.py` exposes cutoff-aware tools bound to one request. Each call is
logged to the trace: `get_brief`, `get_case_scopes`, `get_deliveries`,
`get_outcome`, `get_funnel`, `get_secondary`, `get_ad_limit`, `get_ad`,
`get_peer_ads`, `get_ab_tests` and `get_segments`.

`agent/planner.py`:

1. **Evidence at the cutoff.** Only deliveries dated on or before `as_of` and
   reports with `reported_on <= as_of` are used. For each delivery the latest
   visible snapshot wins (a signed reconciliation replaces a cumulative one).
   Snapshots with a `settles_on` and no count are **pending**. Operational
   dashboard exports never replace the signed qualifying count.
2. **Cells.** Deliveries are pooled per (ad, scope). Primary metric: cost per
   outcome (spend / outcomes), confirmed outcomes, or net value
   (outcomes × contribution − spend). Contribution comes from signed finance
   terms in the ad limit in force, from per-ad terms in the request, or from
   `outcome_value_usd − incentive_cost_usd`. Secondary rate = numerator /
   denominator, checked with the request operator (`<=` or `>=`, boundary
   inclusive).
3. **Fundable.** A cell is fundable only if its scope is eligible, the primary
   result has settled, the secondary limit is established as met, the scope and
   ad limit caps are above $0, and any minimum-outcome rule in the request is met.
4. **Ad limits.** The limit in force is the latest one effective and reported by
   the cutoff. Future windows, next-cycle revisions and superseded quotes drop
   out. Indivisible block quotes are all-or-nothing.
5. **Allocation.** Greedy by objective efficiency across all cells. Each step
   takes min(scope room, ad limit, remaining budget). Scope room is shared by
   ads in the same scope, so an ad-specific cap can leave room for the next ad.
   Requests framed as mutually exclusive alternatives ("at most one",
   "full-budget alternatives", "just one block") fund only the best projected
   booking. Unsupported money stays in `unallocated_budget_usd`.

### How comparisons are used

`agent/creative.py` reads every completed A/B comparison that touches the
case's deliveries and was reported by the cutoff. For each arm it pools the
arm's deliveries and reports spend, qualifying outcomes, cost per outcome,
secondary rate, and whether the arm meets the limit. It credits a single
element only when the recorded design holds the other factors fixed and one
element changed. Otherwise it credits the full ad.

When the request asks for a test, an edit or a timestamp, the agent:

- inspects video segment metrics for the base ad, and proposes opening with the
  segment that has the highest CTA clicks per 100 playbacks (with the timestamp
  window); or
- proposes a copy-line test that quotes the current line.

The proposal includes arms, varied, held fixed and a decision rule on the
primary and secondary metrics. When prices are given in the request or in
signed quotes, it adds `estimated_cost_usd` (both arms plus one-time fees),
`available_for_test_usd` (the budget left after rollout), `fits_budget`, sample
size, the result date (delivery days plus review days) and `fits_deadline`.

## How the evaluator reviews decisions

`evaluation/main.py` does not import the agent. It recomputes everything from
raw SQLite with its own queries and reviews each case on three axes:

- **Evidence:** cited IDs exist, belong to the case and are dated by `as_of`,
  and the trace shows the brief, scope and report retrievals.
- **Reasoning:** decision metrics match an independent recomputation, analysed
  comparisons use the recorded arms, and proposed tests are complete and priced
  against the post-rollout balance.
- **Decision:** every funded placement is an eligible scope of this case with
  settled, passing evidence; amounts respect scope caps, ad limits and the
  budget; and allocations plus unallocated budget reconcile.

Each case gets PASS, WARN or FAIL with reasons and the relevant steps.

## Reproducibility and cost

The run is fully deterministic: no randomness, no model calls, no network.
`evaluation/usage_report.md` reports 0 model calls and $0 cost.

Known limitations:

- Request text is parsed with rules, not a language model.
- Placement-specific creative requirements written in prose (for example
  "artwork must show the exact trim") are not checked against the image
  pixels.
- Rationales are templated from the computed evidence.

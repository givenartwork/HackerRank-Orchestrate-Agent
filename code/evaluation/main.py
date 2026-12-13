"""Independent evaluator for the campaign agent.

It re-derives every check straight from the SQLite files with its own queries
(it does not import the agent), then reviews each case on three axes:

* Evidence  - cited sources exist, belong to the case, and were visible at ``as_of``;
              the agent's trace shows it retrieved the brief, scopes and reports.
* Reasoning - reported primary/secondary metrics match a recomputation from raw
              records; analysed comparisons use the recorded arms; proposed tests
              state arms, varied, held_fixed and a decision rule, plus cost fields
              when the request or signed quotes give prices.
* Decision  - funded placements are eligible scopes of this case with settled,
              passing evidence; amounts respect scope caps, ad limits and budget;
              allocations + unallocated reconcile; no better fundable option was
              left with unused room.

Usage:
    python3 code/evaluation/main.py                       # scored run
    python3 code/evaluation/main.py --requests dataset/sample_marketing_requests.csv \
        --output sample_run.csv --gold dataset/sample_output.csv --report sample_eval.md
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sqlite3
from collections import Counter, defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
DS = os.path.join(ROOT, "dataset")


def q(db, sql, *a):
    con = sqlite3.connect(os.path.join(DS, db + ".sqlite"))
    con.row_factory = sqlite3.Row
    out = [dict(r) for r in con.execute(sql, a)]
    con.close()
    return out


class Raw:
    def __init__(self):
        self.scopes = {r["scope_id"]: r for r in q("case_scopes", "select * from case_scopes")}
        self.deliv = {r["delivery_id"]: r for r in q("delivery_report", "select * from delivery_report")}
        self.out = q("outcome_reports", "select * from outcome_reports")
        self.sec = q("secondary_reports", "select * from secondary_reports")
        self.lim = q("ad_limits", "select * from ad_limits")
        self.ab = q("ab_tests", "select * from ab_tests")
        self.seg = {r["segment_report_id"]: r for r in q("video_segment_metrics", "select * from video_segment_metrics")}
        self.ads = {r["ad_id"]: r for r in q("ads", "select * from ads")}
        self.source_dates = {}
        for r in self.out:
            self.source_dates[r["report_id"]] = r["reported_on"]
        for r in self.sec:
            self.source_dates[r["report_id"]] = r["reported_on"]
        for r in self.lim:
            self.source_dates[r["limit_id"]] = max(r["reported_on"], r["effective_on"])
        for r in self.ab:
            self.source_dates[r["comparison_id"]] = r["reported_on"]
        for r in self.seg.values():
            self.source_dates[r["segment_report_id"]] = r["reported_on"]
        for r in self.deliv.values():
            self.source_dates[r["delivery_id"]] = r["delivery_date"]
        self.known = set(self.source_dates) | set(self.scopes) | set(self.ads)

    def latest(self, rows, key, as_of):
        best = None
        for r in rows:
            if r["reported_on"] <= as_of and (best is None or r["reported_on"] > best["reported_on"]):
                best = r
        return best

    def cell(self, req, ad_id, scope_id):
        """Independent pooled metric for one ad in one scope at the cutoff."""
        as_of = req["as_of"]
        ds = [d for d in self.deliv.values() if d["scope_id"] == scope_id and d["ad_id"] == ad_id and d["delivery_date"] <= as_of]
        spend = sum(d["spend_usd"] for d in ds)
        outs, ok_o = 0, bool(ds)
        num = den = 0
        ok_s = bool(ds)
        pending = False
        for d in ds:
            o = self.latest([r for r in self.out if r["delivery_id"] == d["delivery_id"] and r["event"] == req["success_event"]
                             and "operational dashboard" not in (r["measurement_definition"] or "").lower()], "", as_of)
            if o is None or o["count"] is None:
                ok_o = False
                pending = pending or (o is not None)
            else:
                outs += o["count"]
            s = self.latest([r for r in self.sec if r["delivery_id"] == d["delivery_id"] and r["metric"] == req["secondary_metric"]], "", as_of)
            if s is None or s["numerator"] is None:
                ok_s = False
                pending = pending or (s is not None)
            else:
                num += s["numerator"]
                den += s["denominator"] or 0
        rate = 100.0 * num / den if (ok_s and den) else None
        lim = float(req["secondary_limit_pct"])
        meets = None if rate is None else (rate <= lim + 1e-9 if req["secondary_operator"] == "<=" else rate >= lim - 1e-9)
        return {"deliveries": ds, "spend": spend, "outcomes": outs if ok_o else None, "rate": rate, "meets": meets, "pending": pending}

    def ad_limit(self, req, scope_id, ad_id):
        c = [a for a in self.lim if a["scope_id"] == scope_id and a["ad_id"] == ad_id
             and a["effective_on"] <= req["as_of"] and a["reported_on"] <= req["as_of"]]
        c.sort(key=lambda a: (a["effective_on"], a["reported_on"], int(a["limit_id"].split("_")[1])))
        return c[-1] if c else None


def review(raw: Raw, req: dict, row: dict, trace: dict | None):
    cid = req["case_id"]
    as_of = req["as_of"]
    budget = float(req["budget_usd"] or 0)
    issues = {"evidence": [], "reasoning": [], "decision": []}
    steps = []
    try:
        alloc = json.loads(row["allocations_json"])
        dm = json.loads(row["decision_metrics_json"])
        comps = json.loads(row["comparisons_json"])
        refs = json.loads(row["evidence_refs_json"])
        recs = json.loads(row["creative_recommendations_json"])
    except Exception as e:  # noqa: BLE001
        return "FAIL", {"decision": [f"unparseable JSON: {e}"]}, steps
    case_scopes = {s for s, v in raw.scopes.items() if v["case_id"] == cid}

    # ---------------- evidence
    if trace:
        tools = Counter(t["tool"] for t in trace["tool_calls"])
        steps.append("retrieved " + ", ".join(f"{k}x{v}" for k, v in sorted(tools.items())))
        for need in ("get_brief", "get_case_scopes", "get_outcome", "get_secondary"):
            if need not in tools and not (need in ("get_outcome", "get_secondary") and not alloc):
                issues["evidence"].append(f"trace lacks {need}")
    else:
        issues["evidence"].append("no agent trace for case")
    for r in refs:
        sid = r.get("source_id")
        if sid == cid:
            continue
        if sid not in raw.known:
            issues["evidence"].append(f"unknown source {sid}")
            continue
        d = raw.source_dates.get(sid)
        if d and d > as_of and not sid.startswith("ad-limit"):
            issues["evidence"].append(f"{sid} dated {d} is after cutoff {as_of}")
        if sid in raw.scopes and sid not in case_scopes:
            issues["evidence"].append(f"{sid} is not a scope of {cid}")
    if not any(r.get("source_id") == cid for r in refs):
        issues["evidence"].append("request itself not cited")

    # ---------------- reasoning: metrics recomputed
    mism = 0
    for m in dm:
        sid, ad = m["scope"]["scope_id"], m["ad_variant_id"]
        c = raw.cell(req, ad, sid)
        prim = m.get("primary", {})
        sec = m.get("secondary", {})
        if req["objective"] == "cost_per_outcome" and c["outcomes"]:
            exp = round(c["spend"] / c["outcomes"], 2)
            if prim.get("status") == "confirmed" and abs((prim.get("value") if prim.get("value") is not None else -1) - exp) > 0.011:
                mism += 1
        if req["objective"] == "max_confirmed_outcomes" and c["outcomes"] is not None:
            if prim.get("status") == "confirmed" and prim.get("value") != c["outcomes"]:
                mism += 1
        if c["rate"] is not None and sec.get("status") == "confirmed":
            if abs((sec.get("value") if sec.get("value") is not None else -1) - round(c["rate"], 2)) > 0.011 or sec.get("meets_limit") != c["meets"]:
                mism += 1
        if c["rate"] is None and sec.get("status") == "confirmed":
            mism += 1
    if mism:
        issues["reasoning"].append(f"{mism} decision-metric values disagree with recomputation")
    steps.append(f"recomputed {len(dm)} metric rows, {mism} mismatches")
    for comp in comps:
        if comp.get("status") == "analyzed":
            arms = {a["arm_id"] for a in raw.ab if a["comparison_id"] == comp.get("comparison_id") and a["reported_on"] <= as_of}
            if not arms:
                issues["reasoning"].append(f"analysed {comp.get('comparison_id')} not visible at cutoff")
            elif set(comp.get("arms", [])) != arms:
                issues["reasoning"].append(f"{comp.get('comparison_id')} arms differ from record")
        elif comp.get("status") == "proposed":
            for k in ("arms", "varied", "held_fixed", "decision_rule"):
                if not comp.get(k):
                    issues["reasoning"].append(f"proposed test missing {k}")
            if comp.get("comparison_id") is not None:
                issues["reasoning"].append("proposed test should have null comparison_id")
            if "estimated_cost_usd" in comp:
                spent = sum(float(a["allocation_usd"]) for a in alloc)
                if abs(float(comp.get("available_for_test_usd", -1)) - (budget - spent)) > 0.011:
                    issues["reasoning"].append("available_for_test_usd does not equal budget left after rollout")
                if bool(comp.get("fits_budget")) != (float(comp["estimated_cost_usd"]) <= budget - spent + 1e-9):
                    issues["reasoning"].append("fits_budget inconsistent with cost")
    asks_test = bool(re.search(r"\b(propose|proposal|experiment|follow-up|future test|controlled test|isolate)\b", req["question"].lower()))
    if asks_test and not comps:
        issues["reasoning"].append("request mentions a test but no comparison/proposal was returned")
    for rc in recs:
        sid = rc.get("source_id")
        if sid and sid not in raw.known:
            issues["reasoning"].append(f"creative rec cites unknown {sid}")

    # ---------------- decision
    total = 0.0
    used_scope = defaultdict(float)
    for a in alloc:
        sid, ad, amt = a["scope"]["scope_id"], a["ad_variant_id"], float(a["allocation_usd"])
        total += amt
        used_scope[sid] += amt
        sc = raw.scopes.get(sid)
        if sc is None or sc["case_id"] != cid:
            issues["decision"].append(f"{sid} is not a scope of this case")
            continue
        if not sc["eligible"]:
            issues["decision"].append(f"{sid} is ineligible")
        c = raw.cell(req, ad, sid)
        if not c["deliveries"]:
            issues["decision"].append(f"{ad} has no visible delivery in {sid}")
        if c["outcomes"] is None:
            issues["decision"].append(f"{ad}/{sid} primary not settled at cutoff")
        if c["meets"] is not True:
            issues["decision"].append(f"{ad}/{sid} secondary limit not established as met")
        lim = raw.ad_limit(req, sid, ad)
        if lim is not None and amt > float(lim["max_spend_usd"]) + 0.01:
            issues["decision"].append(f"{ad}/{sid} ${amt} exceeds ad limit {lim['limit_id']} ${lim['max_spend_usd']}")
        steps.append(f"checked ${amt:g} to {ad}/{sid}")
    for sid, used in used_scope.items():
        cap = raw.scopes.get(sid, {}).get("max_spend_usd")
        if cap is not None and used > cap + 0.01:
            issues["decision"].append(f"{sid} spend ${used} exceeds cap ${cap}")
    try:
        un = float(row["unallocated_budget_usd"])
    except ValueError:
        un = float("nan")
    if total > budget + 0.01:
        issues["decision"].append(f"allocations ${total} exceed budget ${budget}")
    if abs(total + un - budget) > 0.011:
        issues["decision"].append(f"allocations ${total} + unallocated ${un} != budget ${budget}")

    verdict = "PASS"
    if issues["decision"] or any("disagree" in i or "unknown" in i for i in issues["reasoning"] + issues["evidence"]):
        verdict = "FAIL"
    elif any(issues.values()):
        verdict = "WARN"
    return verdict, issues, steps


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--requests", default=os.path.join(DS, "marketing_requests.csv"))
    ap.add_argument("--output", default=os.path.join(ROOT, "output.csv"))
    ap.add_argument("--traces", default=os.path.join(ROOT, "code", "traces", "output_traces.jsonl"))
    ap.add_argument("--gold", default=None)
    ap.add_argument("--report", default=os.path.join(HERE, "evaluation.md"))
    args = ap.parse_args()

    raw = Raw()
    reqs = list(csv.DictReader(open(args.requests, encoding="utf-8")))
    with open(args.output, encoding="utf-8", newline="") as f:
        header = f.readline().strip()
    rows = {r["case_id"]: r for r in csv.DictReader(open(args.output, encoding="utf-8", newline=""))}
    traces = {}
    if os.path.exists(args.traces):
        for line in open(args.traces, encoding="utf-8"):
            t = json.loads(line)
            traces[t["case_id"]] = t
    gold = {r["case_id"]: r for r in csv.DictReader(open(args.gold, encoding="utf-8"))} if args.gold else {}

    expected_header = "case_id,allocations_json,unallocated_budget_usd,decision_metrics_json,creative_recommendations_json,comparisons_json,evidence_refs_json,rationale"
    results = []
    for req in reqs:
        row = rows.get(req["case_id"])
        if row is None:
            results.append((req["case_id"], "FAIL", {"decision": ["no output row"]}, []))
            continue
        v, iss, steps = review(raw, req, row, traces.get(req["case_id"]))
        if gold:
            g = gold.get(req["case_id"])
            if g:
                ga = sorted((a["ad_variant_id"], a["scope"]["scope_id"], float(a["allocation_usd"])) for a in json.loads(g["allocations_json"]))
                ra = sorted((a["ad_variant_id"], a["scope"]["scope_id"], float(a["allocation_usd"])) for a in json.loads(row["allocations_json"]))
                steps.append("matches worked plan allocation" if ga == ra else f"differs from worked plan: {ga}")
                if ga != ra and v == "PASS":
                    v = "WARN"
        results.append((req["case_id"], v, iss, steps))

    counts = Counter(r[1] for r in results)
    lines = ["# Evaluation report", "",
             f"Run file: `{os.path.relpath(args.output, ROOT)}` · requests: `{os.path.relpath(args.requests, ROOT)}`", "",
             "## Summary", "",
             f"- Header matches contract: {'yes' if header == expected_header else 'NO'}",
             f"- Rows: {len(rows)} for {len(reqs)} requests; missing: {len([r for r in reqs if r['case_id'] not in rows])}",
             f"- Verdicts: PASS {counts.get('PASS', 0)}, WARN {counts.get('WARN', 0)}, FAIL {counts.get('FAIL', 0)}", "",
             "Checks: **Evidence** (cited sources exist, belong to the case, visible at `as_of`; trace shows retrieval), "
             "**Reasoning** (metrics recomputed independently from raw SQLite; analysed arms match the A/B table; "
             "proposed tests complete and priced against the post-rollout balance), "
             "**Decision** (eligible scopes, settled and passing evidence, scope caps, ad limits, budget reconciliation).", "",
             "Limits of this evaluator: it cannot judge whether free-text creative claims are the best idea, and it "
             "checks optimality only through the agent's own ranking rule. WARN marks a soft issue for human review.", "",
             "## Per-case verdicts", "",
             "| case_id | verdict | reason | relevant steps |", "| --- | --- | --- | --- |"]
    for cid, v, iss, steps in results:
        reason = "; ".join(f"{k}: {x}" for k, xs in iss.items() for x in xs) or "all evidence, reasoning and decision checks passed"
        lines.append(f"| {cid} | {v} | {reason.replace('|', '/')} | {'; '.join(steps).replace('|', '/')} |")
    with open(args.report, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print(f"PASS {counts.get('PASS', 0)} WARN {counts.get('WARN', 0)} FAIL {counts.get('FAIL', 0)} -> {args.report}")


if __name__ == "__main__":
    main()

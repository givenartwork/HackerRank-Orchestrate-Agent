"""Run the campaign agent on every request and write output.csv.

Usage:
    python3 code/main.py                      # scored run -> ./output.csv
    python3 code/main.py --requests dataset/sample_marketing_requests.csv --out sample_run.csv
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agent.planner import plan_case  # noqa: E402
from agent.tools import DATASET, ROOT, Store, Toolbox, load_requests  # noqa: E402

HEADER = ["case_id", "allocations_json", "unallocated_budget_usd", "decision_metrics_json",
          "creative_recommendations_json", "comparisons_json", "evidence_refs_json", "rationale"]


def dump(x) -> str:
    return json.dumps(x, ensure_ascii=False, separators=(",", ":"))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--requests", default=os.path.join(DATASET, "marketing_requests.csv"))
    ap.add_argument("--out", default=os.path.join(ROOT, "output.csv"))
    ap.add_argument("--traces", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "traces"))
    args = ap.parse_args()

    store = Store()
    reqs = load_requests(args.requests)
    os.makedirs(args.traces, exist_ok=True)
    trace_path = os.path.join(args.traces, os.path.splitext(os.path.basename(args.out))[0] + "_traces.jsonl")
    t0 = time.time()
    with open(args.out, "w", encoding="utf-8", newline="") as f, open(trace_path, "w", encoding="utf-8") as tf:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(HEADER)
        for req in reqs:
            tb = Toolbox(store, req)
            plan = plan_case(tb)
            w.writerow([req["case_id"], dump(plan.allocations), plan.unallocated if plan.unallocated % 1 else int(plan.unallocated),
                        dump(plan.decision_metrics), dump(plan.creative_recs), dump(plan.comparisons),
                        dump(plan.evidence), plan.rationale])
            tf.write(dump({"case_id": req["case_id"], "request": req, "tool_calls": tb.trace,
                           "decision": {"allocations": plan.allocations, "unallocated_budget_usd": plan.unallocated},
                           "model_calls": 0}) + "\n")
    print(f"wrote {len(reqs)} plans to {args.out} and traces to {trace_path} in {time.time() - t0:.1f}s")


if __name__ == "__main__":
    main()

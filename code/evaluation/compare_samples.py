"""Compare a sample run with the worked sample plans (allocation-level agreement)."""
from __future__ import annotations

import csv
import json
import sys


def load(path):
    with open(path, encoding="utf-8", newline="") as f:
        return {r["case_id"]: r for r in csv.DictReader(f)}


def alloc_set(row):
    return sorted((a["ad_variant_id"], a["scope"]["scope_id"], round(float(a["allocation_usd"]), 2))
                  for a in json.loads(row["allocations_json"]))


def main(gold_path, run_path, verbose=True):
    gold, run = load(gold_path), load(run_path)
    exact = 0
    pairs_ok = 0
    unalloc_ok = 0
    bad = []
    for cid, g in gold.items():
        r = run.get(cid)
        if r is None:
            bad.append((cid, "missing"))
            continue
        ga, ra = alloc_set(g), alloc_set(r)
        if ga == ra:
            exact += 1
        if [x[:2] for x in ga] == [x[:2] for x in ra]:
            pairs_ok += 1
        if abs(float(g["unallocated_budget_usd"]) - float(r["unallocated_budget_usd"])) < 0.01:
            unalloc_ok += 1
        if ga != ra:
            bad.append((cid, f"gold={ga} run={ra} U gold={g['unallocated_budget_usd']} run={r['unallocated_budget_usd']}"))
    n = len(gold)
    print(f"exact allocations {exact}/{n}; ad+scope match {pairs_ok}/{n}; unallocated match {unalloc_ok}/{n}")
    if verbose:
        for b in bad:
            print(" ", *b)
    return exact, n


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])

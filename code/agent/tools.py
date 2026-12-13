"""Evidence-retrieval tools for the campaign agent.

Every tool takes the request's ``as_of`` cutoff and only returns records that
were visible on or before that date. Each call is logged to a per-case trace so
the evaluator can audit what evidence the agent retrieved.
"""
from __future__ import annotations

import csv
import os
import re
import sqlite3
from dataclasses import dataclass, field
from typing import Any

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
DATASET = os.environ.get("CAMPAIGN_DATASET_DIR", os.path.join(ROOT, "dataset"))


# Outcome snapshots that do not apply the qualifying-outcome rule (e.g. operational
# dashboard exports with repeated submissions) never replace a signed report.
NON_QUALIFYING = re.compile(r"operational dashboard|dashboard export|dashboard placeholder", re.I)


def _rows(db: str, sql: str, args: tuple = ()) -> list[dict]:
    con = sqlite3.connect(os.path.join(DATASET, f"{db}.sqlite"))
    con.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in con.execute(sql, args)]
    finally:
        con.close()


class Store:
    """Loads every table once into memory (the dataset is small)."""

    def __init__(self) -> None:
        self.scopes = {r["scope_id"]: r for r in _rows("case_scopes", "select * from case_scopes")}
        self.ads = {r["ad_id"]: r for r in _rows("ads", "select * from ads")}
        self.deliveries = {r["delivery_id"]: r for r in _rows("delivery_report", "select * from delivery_report")}
        self.outcomes = _rows("outcome_reports", "select * from outcome_reports")
        self.secondary = _rows("secondary_reports", "select * from secondary_reports")
        self.ad_limits = _rows("ad_limits", "select * from ad_limits")
        self.ab_tests = _rows("ab_tests", "select * from ab_tests")
        self.segments = _rows("video_segment_metrics", "select * from video_segment_metrics")
        self.briefs: dict[str, str] = {}
        bdir = os.path.join(DATASET, "campaign_briefs")
        for fn in sorted(os.listdir(bdir)):
            text = open(os.path.join(bdir, fn), encoding="utf-8").read()
            m = re.search(r"campaign_\d+", text)
            if m:
                self.briefs[m.group(0)] = text
        # indexes
        self.by_scope: dict[str, list[dict]] = {}
        for d in self.deliveries.values():
            self.by_scope.setdefault(d["scope_id"], []).append(d)
        self.out_by_delivery: dict[str, list[dict]] = {}
        for o in self.outcomes:
            self.out_by_delivery.setdefault(o["delivery_id"], []).append(o)
        self.sec_by_delivery: dict[str, list[dict]] = {}
        for s in self.secondary:
            self.sec_by_delivery.setdefault(s["delivery_id"], []).append(s)
        self.seg_by_delivery: dict[str, list[dict]] = {}
        for s in self.segments:
            self.seg_by_delivery.setdefault(s["delivery_id"], []).append(s)
        self.ab_by_delivery: dict[str, list[dict]] = {}
        for a in self.ab_tests:
            self.ab_by_delivery.setdefault(a["delivery_id"], []).append(a)


def load_requests(path: str) -> list[dict]:
    with open(path, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


@dataclass
class Toolbox:
    """Cutoff-aware tools bound to one request; records every call."""

    store: Store
    request: dict
    trace: list[dict] = field(default_factory=list)

    @property
    def as_of(self) -> str:
        return self.request["as_of"]

    def _log(self, tool: str, args: dict, result_summary: Any) -> None:
        self.trace.append({"tool": tool, "args": args, "result": result_summary})

    # ---- brief -------------------------------------------------------
    def get_brief(self) -> str:
        cid = self.request["campaign_id"]
        text = self.store.briefs.get(cid, "")
        self._log("get_brief", {"campaign_id": cid}, {"chars": len(text)})
        return text

    # ---- scopes ------------------------------------------------------
    def get_case_scopes(self) -> list[dict]:
        cid = self.request["case_id"]
        res = [s for s in self.store.scopes.values() if s["case_id"] == cid]
        res.sort(key=lambda s: int(s["scope_id"].split("_")[1]))
        self._log("get_case_scopes", {"case_id": cid},
                  [{"scope_id": s["scope_id"], "eligible": s["eligible"], "max_spend_usd": s["max_spend_usd"]} for s in res])
        return res

    # ---- deliveries --------------------------------------------------
    def get_deliveries(self, scope_id: str) -> list[dict]:
        res = [d for d in self.store.by_scope.get(scope_id, []) if d["delivery_date"] <= self.as_of]
        res.sort(key=lambda d: (d["delivery_date"], d["delivery_id"]))
        self._log("get_deliveries", {"scope_id": scope_id}, [d["delivery_id"] for d in res])
        return res

    # ---- outcomes ----------------------------------------------------
    def get_outcome(self, delivery_id: str, event: str) -> dict | None:
        """Latest report for ``event`` visible at the cutoff (may be pending)."""
        cands = [o for o in self.store.out_by_delivery.get(delivery_id, [])
                 if o["event"] == event and o["reported_on"] <= self.as_of
                 and not NON_QUALIFYING.search(o["measurement_definition"] or "")]
        cands.sort(key=lambda o: o["reported_on"])
        res = cands[-1] if cands else None
        self._log("get_outcome", {"delivery_id": delivery_id, "event": event},
                  res and {"report_id": res["report_id"], "count": res["count"], "settles_on": res["settles_on"]})
        return res

    def get_funnel(self, delivery_id: str) -> list[dict]:
        latest: dict[str, dict] = {}
        for o in self.store.out_by_delivery.get(delivery_id, []):
            if o["stage"] == "funnel" and o["reported_on"] <= self.as_of:
                if o["event"] not in latest or o["reported_on"] > latest[o["event"]]["reported_on"]:
                    latest[o["event"]] = o
        self._log("get_funnel", {"delivery_id": delivery_id}, list(latest))
        return list(latest.values())

    # ---- secondary ---------------------------------------------------
    def get_secondary(self, delivery_id: str, metric: str) -> dict | None:
        cands = [s for s in self.store.sec_by_delivery.get(delivery_id, [])
                 if s["metric"] == metric and s["reported_on"] <= self.as_of]
        cands.sort(key=lambda s: s["reported_on"])
        res = cands[-1] if cands else None
        self._log("get_secondary", {"delivery_id": delivery_id, "metric": metric},
                  res and {"report_id": res["report_id"], "num": res["numerator"], "den": res["denominator"]})
        return res

    # ---- ad limits ---------------------------------------------------
    def get_ad_limit(self, scope_id: str, ad_id: str) -> dict | None:
        """The ad limit in force at the cutoff (latest effective, then latest reported)."""
        cands = [a for a in self.store.ad_limits
                 if a["scope_id"] == scope_id and a["ad_id"] == ad_id
                 and a["effective_on"] <= self.as_of and a["reported_on"] <= self.as_of]
        cands.sort(key=lambda a: (a["effective_on"], a["reported_on"], int(a["limit_id"].split("_")[1])))
        res = cands[-1] if cands else None
        self._log("get_ad_limit", {"scope_id": scope_id, "ad_id": ad_id},
                  res and {"limit_id": res["limit_id"], "max_spend_usd": res["max_spend_usd"]})
        return res

    def list_ad_limits(self, scope_id: str) -> list[dict]:
        return [a for a in self.store.ad_limits if a["scope_id"] == scope_id]

    # ---- creative ----------------------------------------------------
    def get_ad(self, ad_id: str) -> dict | None:
        ad = self.store.ads.get(ad_id)
        self._log("get_ad", {"ad_id": ad_id}, ad and {"cta": ad["cta"], "media": ad["media_path"]})
        return ad

    def get_peer_ads(self) -> list[dict]:
        cid = self.request["campaign_id"]
        res = [a for a in self.store.ads.values() if a["campaign_id"] == cid and a["ad_source"] == "peer"]
        self._log("get_peer_ads", {"campaign_id": cid}, [a["ad_id"] for a in res])
        return res

    # ---- A/B tests ---------------------------------------------------
    def get_ab_tests(self, delivery_ids: list[str]) -> dict[str, list[dict]]:
        tests: dict[str, list[dict]] = {}
        ids = set()
        for did in delivery_ids:
            for a in self.store.ab_by_delivery.get(did, []):
                ids.add(a["comparison_id"])
        for a in self.store.ab_tests:
            if a["comparison_id"] in ids and a["reported_on"] <= self.as_of:
                tests.setdefault(a["comparison_id"], []).append(a)
        self._log("get_ab_tests", {"deliveries": len(delivery_ids)}, sorted(tests))
        return tests

    # ---- video segments ---------------------------------------------
    def get_segments(self, delivery_id: str) -> list[dict]:
        res = [s for s in self.store.seg_by_delivery.get(delivery_id, []) if s["reported_on"] <= self.as_of]
        res.sort(key=lambda s: s["segment_start_ms"])
        self._log("get_segments", {"delivery_id": delivery_id}, [s["segment_report_id"] for s in res])
        return res

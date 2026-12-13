"""Deterministic campaign planner.

Turns cutoff-filtered evidence into an allocation plan:

1. Retrieve the brief, the case scopes and every delivery visible at ``as_of``.
2. Score every (ad, scope) pair on the client's primary metric and secondary limit.
3. Fund only eligible scopes, settled primary results and passing secondary
   checks, ranked by the objective, within scope caps, ad limits and budget.
4. Analyse completed A/B comparisons and video segments, and propose a test
   when the request asks for one.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from .tools import Toolbox

# ---------------------------------------------------------------------------
# helpers


from .planner_utils import fmt_date, humanize, money, ms_ts, r2  # noqa: E402


# ---------------------------------------------------------------------------
# request parsing (deterministic NLU over the request text)


@dataclass
class RequestRules:
    min_outcomes: int | None = None
    contribution_by_ad: dict[str, float] = field(default_factory=dict)
    test_cost_per_arm: float | None = None
    test_fixed_fee: float = 0.0
    wants_test: bool = False
    wants_creative: bool = False
    wants_comparison: bool = False
    hold_all: bool = False
    exclusive: bool = False


def parse_rules(question: str) -> RequestRules:
    q = question
    ql = q.lower()
    rules = RequestRules()
    m = re.search(r"at least (\d+) confirmed outcomes", ql)
    if m:
        rules.min_outcomes = int(m.group(1))
    for m in re.finditer(r"\$(\d+(?:\.\d+)?) per qualifying unit for (ad_\d+)", q):
        rules.contribution_by_ad[m.group(2)] = float(m.group(1))
    for m in re.finditer(r"(?:and )?\$(\d+(?:\.\d+)?) for (ad_\d+)", q):
        rules.contribution_by_ad.setdefault(m.group(2), float(m.group(1)))
    m = re.search(r"\$(\d+(?:\.\d+)?)(?: of media)? (?:for each|per|each) arm", ql) or \
        re.search(r"\$(\d+(?:\.\d+)?)-per-arm", ql)
    if m:
        rules.test_cost_per_arm = float(m.group(1))
    m = re.search(r"\$(\d+(?:\.\d+)?) (?:one-time|setup|readout)[a-z\s-]*fee", ql) or \
        re.search(r"(?:one-time|setup|readout) fee of \$(\d+(?:\.\d+)?)", ql)
    if m:
        rules.test_fixed_fee = float(m.group(1))
    rules.exclusive = bool(re.search(r"at most one|book just one|just one (?:activation )?block|full-budget alternatives|only one (?:block|booking|reservation)", ql))
    rules.wants_test = bool(re.search(r"\b(test|experiment|follow-up|isolate)\b", ql))
    rules.wants_creative = bool(re.search(r"\b(opening|timestamp|creative|copy|sentence|edit|still|cut|headline|caption|wording|message|brief)\b", ql))
    rules.wants_comparison = bool(re.search(r"\b(finished test|completed .*comparison|a/b|test showed|the test)\b", ql))
    return rules


# ---------------------------------------------------------------------------
# metric computation


@dataclass
class Cell:
    """Pooled evidence for one ad in one scope."""
    ad_id: str
    scope: dict
    deliveries: list[dict] = field(default_factory=list)
    spend: float = 0.0
    outcomes: int | None = 0
    outcome_status: str = "confirmed"
    outcome_reports: list[dict] = field(default_factory=list)
    sec_num: int | None = 0
    sec_den: int | None = 0
    sec_status: str = "confirmed"
    sec_reports: list[dict] = field(default_factory=list)
    sec_settles: str | None = None
    out_settles: str | None = None
    ad_limit: dict | None = None
    primary_value: float | None = None
    primary_status: str = "unavailable"
    sec_value: float | None = None
    meets_limit: bool | None = None
    efficiency: float | None = None  # higher is better; used for ranking
    value_per_outcome: float | None = None

    @property
    def scope_id(self) -> str:
        return self.scope["scope_id"]


def compute_cell(tb: Toolbox, cell: Cell, req: dict, rules: RequestRules) -> Cell:
    event = req["success_event"]
    metric = req["secondary_metric"]
    for d in cell.deliveries:
        cell.spend += float(d["spend_usd"])
        o = tb.get_outcome(d["delivery_id"], event)
        if o is None:
            cell.outcome_status = "unavailable"
            cell.outcomes = None
        else:
            cell.outcome_reports.append(o)
            if o["count"] is None:
                if cell.outcome_status != "unavailable":
                    cell.outcome_status = "pending"
                cell.out_settles = o["settles_on"]
                cell.outcomes = None if cell.outcome_status != "confirmed" else cell.outcomes
            elif cell.outcome_status == "confirmed" and cell.outcomes is not None:
                cell.outcomes += int(o["count"])
        s = tb.get_secondary(d["delivery_id"], metric)
        if s is None:
            cell.sec_status = "unavailable"
            cell.sec_num = cell.sec_den = None
        else:
            cell.sec_reports.append(s)
            if s["numerator"] is None:
                if cell.sec_status != "unavailable":
                    cell.sec_status = "pending"
                cell.sec_settles = s["settles_on"]
                cell.sec_num = None
            elif cell.sec_status == "confirmed":
                cell.sec_num += int(s["numerator"])
                cell.sec_den += int(s["denominator"] or 0)
    if cell.outcome_status != "confirmed":
        cell.outcomes = None

    obj = req["objective"]
    value = None
    signed = None
    if cell.ad_limit is not None:
        m = re.search(r"Contribution is \$(\d+(?:\.\d+)?) per qualifying", cell.ad_limit.get("reason") or "")
        if m:
            signed = float(m.group(1))
    if obj == "net_value":
        if signed is not None:
            value = round(signed - float(req.get("incentive_cost_usd") or 0), 4)
        elif cell.ad_id in rules.contribution_by_ad:
            value = rules.contribution_by_ad[cell.ad_id]
        elif req.get("outcome_value_usd"):
            value = float(req["outcome_value_usd"]) - float(req.get("incentive_cost_usd") or 0)
        cell.value_per_outcome = value

    if cell.outcomes is not None and cell.outcome_status == "confirmed":
        if obj == "cost_per_outcome":
            if cell.outcomes > 0:
                cell.primary_value = r2(cell.spend / cell.outcomes)
                cell.primary_status = "confirmed"
                cell.efficiency = cell.outcomes / cell.spend if cell.spend else None
            else:
                cell.primary_value = None
                cell.primary_status = "unavailable"
        elif obj == "max_confirmed_outcomes":
            cell.primary_value = cell.outcomes
            cell.primary_status = "confirmed"
            cell.efficiency = (cell.outcomes / cell.spend) if cell.spend else None
        elif obj == "net_value":
            if value is not None:
                net = cell.outcomes * value - cell.spend
                cell.primary_value = r2(net)
                cell.primary_status = "confirmed"
                cell.efficiency = net / cell.spend if cell.spend else None
    else:
        cell.primary_status = cell.outcome_status if cell.outcome_status != "confirmed" else "unavailable"

    if cell.sec_status == "confirmed":
        if cell.sec_den:
            cell.sec_value = r2(100.0 * cell.sec_num / cell.sec_den)
            lim = float(req["secondary_limit_pct"])
            op = req["secondary_operator"]
            v = 100.0 * cell.sec_num / cell.sec_den
            cell.meets_limit = (v <= lim + 1e-9) if op == "<=" else (v >= lim - 1e-9)
        else:
            cell.sec_status = "unavailable"
            cell.sec_value = None
            cell.meets_limit = None
    return cell


# ---------------------------------------------------------------------------
# planner


@dataclass
class Plan:
    allocations: list[dict]
    unallocated: float
    decision_metrics: list[dict]
    creative_recs: list[dict]
    comparisons: list[dict]
    evidence: list[dict]
    rationale: str
    notes: list[str]


def scope_label(scope: dict) -> str:
    return scope.get("region") or scope.get("country") or scope["scope_id"]


def plan_case(tb: Toolbox) -> Plan:
    req = tb.request
    rules = parse_rules(req["question"])
    budget = float(req["budget_usd"] or 0)
    notes: list[str] = []
    evidence: list[dict] = []

    brief = tb.get_brief()
    obj = req["objective"]
    op = req["secondary_operator"]
    lim = float(req["secondary_limit_pct"])
    evidence.append({"source_id": req["case_id"],
                     "detail": f"Objective {obj.replace('_', ' ')} for {humanize(req['success_event'])}; budget ${money(budget)}; "
                               f"{humanize(req['secondary_metric'])} {op} {money(lim)}%; evidence cutoff {fmt_date(req['as_of'])}."})

    scopes = tb.get_case_scopes()
    cells: list[Cell] = []
    for sc in scopes:
        ds = tb.get_deliveries(sc["scope_id"])
        by_ad: dict[str, list[dict]] = {}
        for d in ds:
            by_ad.setdefault(d["ad_id"], []).append(d)
        for ad_id, dl in by_ad.items():
            cell = Cell(ad_id=ad_id, scope=sc, deliveries=dl)
            cell.ad_limit = tb.get_ad_limit(sc["scope_id"], ad_id)
            compute_cell(tb, cell, req, rules)
            cells.append(cell)

    # ---- candidate filtering -----------------------------------------
    def fundable(c: Cell) -> tuple[bool, str]:
        if not c.scope["eligible"]:
            return False, "scope not eligible"
        if c.primary_status != "confirmed" or c.efficiency is None:
            return False, f"primary {c.primary_status}"
        if c.meets_limit is not True:
            return False, f"secondary {c.sec_status if c.meets_limit is None else 'fails limit'}"
        if obj == "cost_per_outcome" and (c.outcomes or 0) <= 0:
            return False, "no outcomes"
        if obj == "net_value" and (c.primary_value is None or c.primary_value <= 0):
            return False, "non-positive net value"
        if rules.min_outcomes and (c.outcomes or 0) < rules.min_outcomes:
            return False, f"fewer than {rules.min_outcomes} confirmed outcomes"
        if c.ad_limit is not None and (c.ad_limit["max_spend_usd"] or 0) <= 0:
            return False, f"ad limit {c.ad_limit['limit_id']} is $0"
        sc_cap = c.scope["max_spend_usd"]
        if sc_cap is not None and sc_cap <= 0:
            return False, "scope cap is $0"
        return True, "ok"

    cands = []
    for c in cells:
        ok, why = fundable(c)
        c.reason = why  # type: ignore[attr-defined]
        if ok:
            cands.append(c)

    def rank_key(c: Cell):
        if obj == "cost_per_outcome":
            return (c.spend / c.outcomes, -(c.outcomes or 0))
        if obj == "max_confirmed_outcomes":
            return (-(c.efficiency or 0), -(c.outcomes or 0))
        return (-(c.efficiency or 0), -(c.primary_value or 0))

    cands.sort(key=rank_key)

    def booking_amount(c: Cell) -> float:
        cap = scope_cap(c)
        if c.ad_limit is not None:
            cap = min(cap, float(c.ad_limit["max_spend_usd"]))
        return min(cap, budget)

    def scope_cap(c: Cell) -> float:
        v = c.scope["max_spend_usd"]
        return float("inf") if v is None else float(v)

    if rules.exclusive and cands:
        def projected(c: Cell) -> float:
            amt = booking_amount(c)
            if obj == "max_confirmed_outcomes":
                return (c.efficiency or 0) * amt
            if obj == "net_value":
                return (c.efficiency or 0) * amt
            return -(c.spend / c.outcomes)
        cands = [max(cands, key=projected)]
        notes.append("exclusive alternatives: funded at most one booking")

    # ---- greedy allocation -----------------------------------------
    scope_room: dict[str, float] = {}
    for sc in scopes:
        cap = sc["max_spend_usd"]
        scope_room[sc["scope_id"]] = float("inf") if cap is None else float(cap)
    remaining = budget
    allocations: list[dict] = []
    funded: list[Cell] = []
    for c in cands:
        if remaining <= 0:
            break
        room = scope_room[c.scope_id]
        cap = room
        indivisible = False
        if c.ad_limit is not None:
            cap = min(cap, float(c.ad_limit["max_spend_usd"]))
            reason = (c.ad_limit.get("reason") or "").lower()
            indivisible = "indivisible" in reason or "no partial" in reason
        amt = min(cap, remaining)
        if indivisible and amt < float(c.ad_limit["max_spend_usd"]):
            continue
        if amt <= 0:
            continue
        amt = round(amt, 2)
        allocations.append({"ad_variant_id": c.ad_id, "scope": {"scope_id": c.scope_id}, "allocation_usd": money(amt)})
        funded.append(c)
        scope_room[c.scope_id] = room - amt
        remaining = round(remaining - amt, 2)

    unallocated = money(max(remaining, 0))

    # ---- decision metrics ------------------------------------------
    unit = {"cost_per_outcome": "USD", "max_confirmed_outcomes": "count", "net_value": "USD"}[obj]
    dm = []
    relevant = [c for c in cells if c.scope["eligible"]]
    for c in relevant:
        entry: dict[str, Any] = {
            "ad_variant_id": c.ad_id,
            "scope": {"scope_id": c.scope_id},
            "spend_usd": r2(c.spend),
            "qualifying_outcomes": c.outcomes,
            "primary": {"name": obj, "value": c.primary_value, "unit": unit, "status": c.primary_status},
            "secondary": {"name": req["secondary_metric"], "value": c.sec_value, "unit": "percent",
                          "status": c.sec_status, "operator": op, "limit": money(lim), "meets_limit": c.meets_limit},
        }
        if obj == "net_value" and c.value_per_outcome is not None:
            entry["value_per_outcome_usd"] = c.value_per_outcome
        if c.sec_status == "confirmed":
            entry["secondary"]["numerator"] = c.sec_num
            entry["secondary"]["denominator"] = c.sec_den
        dm.append(entry)

    # ---- evidence refs ---------------------------------------------
    for sc in scopes:
        if sc["eligible"]:
            cap = sc["max_spend_usd"]
            evidence.append({"source_id": sc["scope_id"],
                             "detail": f"Eligible placement in {scope_label(sc)} ({sc['audience']}, {sc['channel']}). "
                                       + (f"Spend cap ${money(cap)}." if cap is not None else "No scope spend cap.")})
        else:
            if any(c.scope_id == sc["scope_id"] for c in cells):
                evidence.append({"source_id": sc["scope_id"],
                                 "detail": f"{scope_label(sc)} audience '{sc['audience']}' is not eligible for this booking."})
    for c in relevant:
        for o in c.outcome_reports:
            evidence.append({"source_id": o["report_id"],
                             "detail": (f"{scope_label(c.scope)} {c.ad_id}: {o['count']} {humanize(o['event'])} reported {fmt_date(o['reported_on'])}"
                                        if o["count"] is not None else
                                        f"{scope_label(c.scope)} {c.ad_id}: outcome pending, settles {fmt_date(o['settles_on'])}")})
        for s in c.sec_reports:
            evidence.append({"source_id": s["report_id"],
                             "detail": (f"{humanize(s['metric']).capitalize()} {s['numerator']} of {s['denominator']} over {s['window_days']} days."
                                        if s["numerator"] is not None else
                                        f"{humanize(s['metric']).capitalize()} pending. Expected {fmt_date(s['settles_on'])}.")})
        if c.ad_limit is not None:
            evidence.append({"source_id": c.ad_limit["limit_id"],
                             "detail": f"{c.ad_id} in {scope_label(c.scope)} limited to ${money(c.ad_limit['max_spend_usd'])}: {c.ad_limit['reason'][:160]}"})
    for c in funded:
        for d in c.deliveries:
            evidence.append({"source_id": d["delivery_id"],
                             "detail": f"{c.ad_id} ran in {scope_label(c.scope)} on {fmt_date(d['delivery_date'])}. "
                                       f"${money(d['spend_usd'])} spent, {d['impressions']:,} impressions, {d['clicks']:,} clicks."})

    # ---- comparisons & creative ------------------------------------
    from .creative import analyse_comparisons, creative_and_tests
    all_dids = [d["delivery_id"] for c in cells for d in c.deliveries]
    comparisons, comp_ev = analyse_comparisons(tb, req, all_dids)
    evidence.extend(comp_ev)
    recs, proposed, rec_ev = creative_and_tests(tb, req, rules, cells, funded, budget, float(unallocated))
    comparisons.extend(proposed)
    evidence.extend(rec_ev)

    # dedupe evidence by source id
    seen = set()
    ev2 = []
    for e in evidence:
        if e["source_id"] in seen:
            continue
        seen.add(e["source_id"])
        ev2.append(e)

    rationale = build_rationale(req, cells, funded, allocations, unallocated, comparisons)
    return Plan(allocations, float(unallocated), dm, recs, comparisons, ev2, rationale, notes)


def build_rationale(req, cells, funded, allocations, unallocated, comparisons) -> str:
    obj = req["objective"]
    op = req["secondary_operator"]
    lim = money(float(req["secondary_limit_pct"]))
    met = humanize(req["secondary_metric"])
    parts = []
    if not funded:
        parts.append("Hold the spend: no eligible placement has a settled primary result that also passes the "
                     f"{met} limit ({op} {lim}%) at the cutoff.")
    for c in funded:
        if obj == "cost_per_outcome":
            m = f"${c.primary_value} per {humanize(req['success_event'])}"
        elif obj == "max_confirmed_outcomes":
            m = f"{c.outcomes} confirmed outcomes on ${money(c.spend)}"
        else:
            m = f"${c.primary_value} net value on ${money(c.spend)} of spend"
        parts.append(f"Fund {c.ad_id} in {scope_label(c.scope)}: {m}, {met} {c.sec_value}% ({c.sec_num} of {c.sec_den}) passes {op} {lim}%.")
    # strongest rejected alternative
    rejected = [c for c in cells if c not in funded and c.scope["eligible"]]
    fails = [c for c in rejected if c.meets_limit is False and c.primary_status == "confirmed"]
    pend = [c for c in rejected if c.sec_status == "pending" or c.primary_status == "pending"]
    if fails:
        best = min(fails, key=lambda c: (c.spend / c.outcomes) if (obj == "cost_per_outcome" and c.outcomes) else -(c.efficiency or 0))
        parts.append(f"{best.ad_id} in {scope_label(best.scope)} is excluded because {met} is {best.sec_value}%, outside the limit.")
    if pend:
        p = pend[0]
        when = p.sec_settles or p.out_settles
        parts.append(f"{p.ad_id} in {scope_label(p.scope)} is pending" + (f" until {fmt_date(when)}" if when else "") + " and cannot be funded today.")
    if unallocated:
        parts.append(f"${unallocated} stays unallocated because caps or the evidence do not support more spend.")
    if any(c.get("status") == "proposed" for c in comparisons):
        parts.append("A follow-up test is proposed; it does not change today's allocation.")
    return " ".join(parts)

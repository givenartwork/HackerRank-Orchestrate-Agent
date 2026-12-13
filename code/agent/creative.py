"""A/B comparison analysis, video-segment inspection and test proposals."""
from __future__ import annotations

import re

from .planner_utils import fmt_date, humanize, money, ms_ts, r2


def _arm_metrics(tb, req, delivery_ids):
    spend = 0.0
    outs = 0
    out_status = "confirmed"
    num = den = 0
    sec_status = "confirmed"
    refs = []
    for did in delivery_ids:
        d = tb.store.deliveries.get(did)
        if d is None:
            continue
        spend += float(d["spend_usd"])
        o = tb.get_outcome(did, req["success_event"])
        if o is None:
            out_status = "unavailable"
        elif o["count"] is None:
            out_status = "pending" if out_status == "confirmed" else out_status
            refs.append(o["report_id"])
        else:
            outs += int(o["count"])
            refs.append(o["report_id"])
        s = tb.get_secondary(did, req["secondary_metric"])
        if s is None:
            sec_status = "unavailable"
        elif s["numerator"] is None:
            sec_status = "pending" if sec_status == "confirmed" else sec_status
            refs.append(s["report_id"])
        else:
            num += int(s["numerator"])
            den += int(s["denominator"] or 0)
            refs.append(s["report_id"])
    rate = r2(100.0 * num / den) if (sec_status == "confirmed" and den) else None
    cpo = r2(spend / outs) if (out_status == "confirmed" and outs) else None
    lim = float(req["secondary_limit_pct"])
    meets = None
    if rate is not None:
        meets = rate <= lim + 1e-9 if req["secondary_operator"] == "<=" else rate >= lim - 1e-9
    return {"spend": spend, "outcomes": outs if out_status == "confirmed" else None, "out_status": out_status,
            "rate": rate, "num": num if sec_status == "confirmed" else None, "den": den, "sec_status": sec_status,
            "cpo": cpo, "meets": meets, "refs": refs}


def _short_change(text: str) -> str:
    m = re.search(r"The ([^.]*?) changed ([^.]*)\.", text)
    if m:
        return f"{m.group(1)} changed {m.group(2)}".strip()
    m = re.search(r"Arm B contains the change\. ([^.]*)\.", text)
    return m.group(1) if m else text[:120]


def _held(text: str) -> list[str]:
    m = re.search(r"Both arms shared ([^.]*)\.", text)
    if not m:
        return []
    items = re.split(r",\s*(?:and\s+)?|\s+and\s+", m.group(1))
    return [i.strip() for i in items if i.strip()]


def analyse_comparisons(tb, req, delivery_ids):
    tests = tb.get_ab_tests(delivery_ids)
    comps, ev = [], []
    for cid in sorted(tests, key=lambda x: int(x.split("_")[1])):
        rows = tests[cid]
        arms: dict[str, list[str]] = {}
        for r in rows:
            arms.setdefault(r["arm_id"], []).append(r["delivery_id"])
        arm_ids = sorted(arms)
        metrics = {a: _arm_metrics(tb, req, arms[a]) for a in arm_ids}
        first = rows[0]
        change = _short_change(first["changed_element"])
        held = _held(first["held_fixed"])
        unit_name = humanize(req["success_event"])
        bits = []
        for a in arm_ids:
            m = metrics[a]
            ads = sorted({tb.store.deliveries[d]["ad_id"] for d in arms[a] if d in tb.store.deliveries})
            p = (f"${m['cpo']} per outcome ({m['outcomes']} on ${money(m['spend'])})" if m["cpo"] is not None
                 else f"primary {m['out_status']}")
            s = (f"{m['rate']}% {humanize(req['secondary_metric'])} ({m['num']} of {m['den']}), "
                 f"{'meets' if m['meets'] else 'misses'} the {money(float(req['secondary_limit_pct']))}% limit"
                 if m["rate"] is not None else f"secondary {m['sec_status']}")
            bits.append(f"{a} ({'/'.join(ads)}; {'+'.join(arms[a])}): {p}; {s}.")
        isolates = len(held) >= 3 and " and " not in change and "both" not in change.lower()
        finding = " ".join(bits) + (" The design isolates the changed element." if isolates else
                                    " Several elements changed, so credit the full ad rather than one element.")
        comps.append({"status": "analyzed", "comparison_id": cid, "arms": arm_ids, "varied": [change],
                      "held_fixed": held, "finding": finding,
                      "arm_results": [{"arm_id": a, "delivery_ids": arms[a], "spend_usd": r2(metrics[a]["spend"]),
                                       "qualifying_outcomes": metrics[a]["outcomes"],
                                       "primary_value": metrics[a]["cpo"], "primary_status": metrics[a]["out_status"],
                                       "secondary_value": metrics[a]["rate"], "secondary_status": metrics[a]["sec_status"],
                                       "meets_limit": metrics[a]["meets"]} for a in arm_ids]})
        ev.append({"source_id": cid, "detail": f"Completed comparison reported {fmt_date(first['reported_on'])}: {change}."})
    return comps, ev


def creative_and_tests(tb, req, rules, cells, funded, budget, unallocated):
    recs, proposed, ev = [], [], []
    ql = req["question"].lower()
    asks_test = bool(re.search(r"\b(propose|test|experiment|follow-up|isolate|sketch|draft a controlled)\b", ql))
    asks_creative = bool(re.search(r"\b(opening|timestamp|edit|cut|sentence|copy|wording|still|creative brief|new creative|line)\b", ql))
    if not (asks_test or asks_creative):
        return recs, proposed, ev

    # choose the base ad: first funded, else best eligible cell
    base = funded[0] if funded else next((c for c in cells if c.scope["eligible"] and c.primary_status == "confirmed"), None)
    if base is None and cells:
        base = cells[0]
    if base is None:
        return recs, proposed, ev
    ad = tb.get_ad(base.ad_id) or {}

    # video segments: strongest CTA segment after the opening
    best_seg = None
    opening = None
    for c in cells:
        if c.ad_id != base.ad_id:
            continue
        for d in c.deliveries:
            for s in tb.get_segments(d["delivery_id"]):
                if s["playbacks_at_start"] and s["cta_clicks"] is not None:
                    rate = 100.0 * s["cta_clicks"] / s["playbacks_at_start"]
                    if s["segment_start_ms"] == 0:
                        opening = (s, rate)
                    elif best_seg is None or rate > best_seg[1]:
                        best_seg = (s, rate)
    met = humanize(req["secondary_metric"])
    op = req["secondary_operator"]
    lim = money(float(req["secondary_limit_pct"]))
    ou = humanize(req["success_event"])
    word = "lowers cost per " + ou if req["objective"] == "cost_per_outcome" else "raises " + req["objective"].replace("_", " ")
    if best_seg and (opening is None or best_seg[1] > opening[1]):
        s, rate = best_seg
        ref = f"{ms_ts(s['segment_start_ms'])}–{ms_ts(s['segment_end_ms'])}"
        reason = (f"The segment drew {s['cta_clicks']} CTA clicks from {s['playbacks_at_start']} playbacks "
                  f"({rate:.2f} per 100)")
        if opening:
            reason += f", versus {opening[1]:.2f} per 100 in the opening"
        recs.append({"ad_variant_id": base.ad_id, "element": "video opening", "reference": ref,
                     "proposed_change": f"Open with the scene shown at {ref}.", "reason": reason + ".",
                     "source_id": s["segment_report_id"]})
        ev.append({"source_id": s["segment_report_id"], "detail": reason + f" at {ref}."})
        proposed.append({"status": "proposed", "comparison_id": None,
                         "arms": [f"{base.ad_id} current opening", f"{base.ad_id} opening with {ref} scene"],
                         "varied": ["opening scene"],
                         "held_fixed": ["audience", "copy", "CTA", "offer", "placement", "spend per arm"],
                         "decision_rule": f"Switch if the new opening {word} and {met} stays {op} {lim}% after both arms settle."})
    elif asks_test or asks_creative:
        copy = (ad.get("ad_copy") or "").strip()
        first_sentence = re.split(r"(?<=[.!?])\s+", copy)[0] if copy else ""
        if copy:
            recs.append({"ad_variant_id": base.ad_id, "element": "primary copy", "reference": first_sentence[:200],
                         "proposed_change": "Test a variant of this line that states the qualifying action "
                                            f"({ou}) explicitly; keep the media and CTA unchanged.",
                         "source_id": base.ad_id})
            ev.append({"source_id": base.ad_id, "detail": f"Current copy: “{first_sentence[:160]}” CTA: {ad.get('cta')}."})
        proposed.append({"status": "proposed", "comparison_id": None,
                         "arms": [f"{base.ad_id} current copy", f"{base.ad_id} with revised line"],
                         "varied": ["copy line"],
                         "held_fixed": ["media", "CTA", "audience", "placement", "offer", "spend per arm"],
                         "decision_rule": f"Switch if the revised line {word} and {met} stays {op} {lim}% after both arms settle."})

    terms = parse_test_terms(tb, req) if proposed else None
    if terms and terms["options"]:
        for p in proposed:
            apply_test_terms(p, terms, unallocated)
        for sid in terms["sources"]:
            ev.append({"source_id": sid, "detail": "Signed test quote: price, sample size and reporting time for the proposed test."})
    return recs, proposed, ev


# ---------------------------------------------------------------------------
# test pricing and timing feasibility

import datetime as _dt
import math as _math

_MONTHS = {m: i + 1 for i, m in enumerate(["january", "february", "march", "april", "may", "june", "july",
                                           "august", "september", "october", "november", "december"])}
_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}


def _date_from(text: str, year: int) -> _dt.date | None:
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", text)
    if m:
        return _dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    m = re.search(r"(january|february|march|april|may|june|july|august|september|october|november|december)\s+(\d{1,2})", text.lower())
    if m:
        return _dt.date(year, _MONTHS[m.group(1)], int(m.group(2)))
    return None


def _num(tok: str) -> int:
    return _WORDS.get(tok.lower(), None) or int(tok)


def parse_test_terms(tb, req) -> dict | None:
    """Collect test price/timing terms from the request and the signed ad limits in force."""
    year = int(req["as_of"][:4])
    texts = []
    for sc in tb.store.scopes.values():
        if sc["case_id"] != req["case_id"]:
            continue
        for a in tb.store.ad_limits:
            if a["scope_id"] == sc["scope_id"] and a["effective_on"] <= req["as_of"] and a["reported_on"] <= req["as_of"]:
                if re.search(r"per arm|each arm|Standard costs", a["reason"]):
                    texts.append((a["limit_id"], a["reason"]))
    q = req["question"]
    terms: dict = {"sources": [t[0] for t in texts]}
    blob = " ".join(t[1] for t in texts)
    options = []
    if "Standard costs" in blob:
        m = re.search(r"Start (\w+ \d{1,2})", blob)
        start = _date_from(m.group(1), year) if m else None
        rev = re.search(r"allow (\w+) more days", blob.lower())
        review = _num(rev.group(1)) if rev else 0
        for name in ("Standard", "Accelerated"):
            mm = re.search(name + r" costs \$(\d+(?:\.\d+)?) total, needs (\d+)[a-z ]*per arm, (?:has (\d+) available per arm in total, and delivers (\d+) per arm per day|can deliver (\d+) per arm per day, and has (\d+) approved)", blob)
            if mm:
                need = int(mm.group(2))
                avail = int(mm.group(3) or mm.group(6))
                rate = int(mm.group(4) or mm.group(5))
                options.append({"name": name.lower(), "cost": float(mm.group(1)), "need": need, "avail": avail,
                                "rate": rate, "start": start, "review": review})
    else:
        m = re.search(r"\$(\d+(?:\.\d+)?) for each arm|Media is \$(\d+(?:\.\d+)?) per arm", blob)
        per_arm = float(m.group(1) or m.group(2)) if m else None
        if per_arm is None:
            m = re.search(r"\$(\d+(?:\.\d+)?)(?: of media)? (?:for each|per|each) arm|\$(\d+(?:\.\d+)?)-per-arm", q)
            per_arm = float(m.group(1) or m.group(2)) if m else None
        if per_arm is None:
            return None
        fee_m = re.search(r"setup is \$(\d+(?:\.\d+)?) once", blob)
        fee = float(fee_m.group(1)) if fee_m else 0.0
        need = avail = rate = None
        mm = re.search(r"book (\d+) distinct eligible recipients, with (\d+) available per arm in total and (\d+) assigned per arm per day", blob) or \
            re.search(r"takes (\d+) unique eligible people per arm, with (\d+) available per arm and room to assign (\d+) per arm each day", blob)
        if mm:
            need, avail, rate = int(mm.group(1)), int(mm.group(2)), int(mm.group(3))
        sm = re.search(r"test slot is (\w+ \d{1,2})", blob) or re.search(r"begins (\d{4}-\d{2}-\d{2})", blob)
        start = _date_from(sm.group(1), year) if sm else None
        rev = re.search(r"allow (\w+) days after delivery", blob.lower())
        review = _num(rev.group(1)) if rev else 0
        options.append({"name": "signed", "cost": 2 * per_arm + fee, "per_arm": per_arm, "fee": fee, "need": need,
                        "avail": avail, "rate": rate, "start": start, "review": review})
    dm = re.search(r"by ((?:january|february|march|april|may|june|july|august|september|october|november|december) \d{1,2})", q.lower()) or \
        re.search(r"((?:january|february|march|april|may|june|july|august|september|october|november|december) \d{1,2}) result deadline", q.lower())
    deadline = _date_from(dm.group(1), year) if dm else None
    for o in options:
        if o.get("need") and o.get("rate") and o.get("start"):
            days = _math.ceil(o["need"] / o["rate"])
            o["delivery_days"] = days
            o["result_date"] = o["start"] + _dt.timedelta(days=days + (o.get("review") or 0))
        o["sample_ok"] = (o["avail"] >= o["need"]) if (o.get("avail") is not None and o.get("need") is not None) else None
        o["fits_deadline"] = (o["result_date"] <= deadline) if (deadline and o.get("result_date")) else None
    terms["options"] = options
    terms["deadline"] = deadline
    return terms


def apply_test_terms(p: dict, terms: dict, available: float) -> None:
    opts = terms["options"]
    feasible = [o for o in opts if o["sample_ok"] is not False and o["fits_deadline"] is not False]
    pick = min(feasible or opts, key=lambda o: o["cost"])
    p["estimated_cost_usd"] = money(pick["cost"])
    p["available_for_test_usd"] = money(available)
    p["fits_budget"] = pick["cost"] <= available + 1e-9
    if pick.get("need") is not None:
        p["sample_size_per_arm"] = pick["need"]
        p["available_per_arm"] = pick["avail"]
    if pick.get("result_date"):
        p["result_date"] = pick["result_date"].isoformat()
    if terms.get("deadline") is not None:
        p["fits_deadline"] = pick["fits_deadline"]
    if len(opts) > 1:
        p["quote_option"] = pick["name"]
        p["options_considered"] = [{"option": o["name"], "cost_usd": money(o["cost"]), "sample_ok": o["sample_ok"],
                                    "result_date": o["result_date"].isoformat() if o.get("result_date") else None,
                                    "fits_deadline": o["fits_deadline"]} for o in opts]

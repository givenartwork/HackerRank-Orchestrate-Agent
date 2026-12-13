"""Formatting helpers shared by planner modules."""
from __future__ import annotations


def r2(x: float | None) -> float | None:
    return None if x is None else round(float(x) + 0.0, 2)


def money(x: float) -> float | int:
    x = round(float(x), 2)
    return int(x) if abs(x - int(x)) < 1e-9 else x


def fmt_date(d: str | None) -> str:
    if not d:
        return "unknown date"
    months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    y, m, dd = d.split("-")
    return f"{months[int(m) - 1]} {int(dd)}"


def ms_ts(ms: int) -> str:
    s = ms / 1000.0
    mm = int(s // 60)
    rest = s - mm * 60
    if abs(rest - round(rest)) < 1e-9:
        return f"{mm:02d}:{int(round(rest)):02d}"
    return f"{mm:02d}:{rest:04.1f}"


def humanize(metric: str) -> str:
    return metric.replace("_", " ")



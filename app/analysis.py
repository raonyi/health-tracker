"""Analyses: food vs bowel movements, food vs symptoms and per-day evolution.

All functions are pure: they take plain entry dicts ({"id", "module", "ts",
"data"}) so they can be tested without a database.
"""

from collections import Counter
from datetime import date, datetime, timedelta

from .validation import parse_ts

FOOD = "food"
BOWEL = "bowel"
TAGS = "tags"
SYMPTOMS = "symptoms"
BRISTOL = "bristol"
URGENCY = "urgency"

WINDOWS = {"6-24": (6, 24), "12-48": (12, 48), "24-72": (24, 72)}
DEFAULT_WINDOW = "12-48"
LOW_DATA_THRESHOLD = 5
MAX_DAYS = 3650


def is_abnormal(bristol):
    return bristol <= 2 or bristol >= 6


def _mean(values):
    values = [v for v in values if v is not None]
    return round(sum(values) / len(values), 2) if values else None


def _pct(part, total):
    return round(100 * part / total, 1) if total else None


def _diff(value, base):
    return round(value - base, 2) if value is not None and base is not None else None


def bowel_stats(bowels):
    bristols = [b["data"].get(BRISTOL) for b in bowels if b["data"].get(BRISTOL) is not None]
    return {
        "count": len(bowels),
        "bristol_avg": _mean(bristols),
        "abnormal_pct": _pct(sum(1 for v in bristols if is_abnormal(v)), len(bristols)),
        "urgency_avg": _mean([b["data"].get(URGENCY) for b in bowels]),
    }


def food_vs_bowel(foods, bowels, window=DEFAULT_WINDOW, baseline_bowels=None):
    """For each food tag, describe bowel movements within the time window after eating it.

    baseline_bowels: movements that define "your average" (defaults to all bowels).
    """
    start_h, end_h = WINDOWS[window]
    bowel_times = sorted(((parse_ts(b["ts"]), b) for b in bowels), key=lambda x: x[0])
    baseline = bowel_stats(bowels if baseline_bowels is None else baseline_bowels)

    by_tag = {}
    for food in foods:
        eaten = parse_ts(food["ts"])
        lo, hi = eaten + timedelta(hours=start_h), eaten + timedelta(hours=end_h)
        matches = [b for t, b in bowel_times if lo <= t <= hi]
        for tag in food["data"].get(TAGS, []):
            slot = by_tag.setdefault(tag, {"meals": 0, "bowels": {}})
            slot["meals"] += 1
            for b in matches:
                slot["bowels"][b["id"]] = b

    rows = []
    for tag, slot in by_tag.items():
        stats = bowel_stats(list(slot["bowels"].values()))
        rows.append({
            "tag": tag,
            "meals": slot["meals"],
            "bowels": stats["count"],
            "bristol_avg": stats["bristol_avg"],
            "abnormal_pct": stats["abnormal_pct"],
            "urgency_avg": stats["urgency_avg"],
            "bristol_diff": _diff(stats["bristol_avg"], baseline["bristol_avg"]),
            "abnormal_diff": _diff(stats["abnormal_pct"], baseline["abnormal_pct"]),
            "low_data": slot["meals"] < LOW_DATA_THRESHOLD,
        })
    rows.sort(key=lambda r: (
        r["low_data"],
        -(r["abnormal_diff"] if r["abnormal_diff"] is not None else float("-inf")),
        -abs(r["bristol_diff"] or 0),
        r["tag"].lower(),
    ))
    return {"window": window, "baseline": baseline, "rows": rows}


def food_vs_symptoms(foods):
    """For each food tag, the share of meals that came with symptoms."""
    def has_symptoms(food):
        return bool(food["data"].get(SYMPTOMS))

    baseline = {
        "meals": len(foods),
        "with_symptoms_pct": _pct(sum(1 for f in foods if has_symptoms(f)), len(foods)),
    }
    by_tag = {}
    for food in foods:
        for tag in food["data"].get(TAGS, []):
            slot = by_tag.setdefault(tag, {"meals": 0, "with": 0, "symptoms": Counter()})
            slot["meals"] += 1
            if has_symptoms(food):
                slot["with"] += 1
                slot["symptoms"].update(food["data"][SYMPTOMS])

    rows = []
    for tag, slot in by_tag.items():
        pct = _pct(slot["with"], slot["meals"])
        rows.append({
            "tag": tag,
            "meals": slot["meals"],
            "with_symptoms": slot["with"],
            "with_symptoms_pct": pct,
            "diff": _diff(pct, baseline["with_symptoms_pct"]),
            "top_symptoms": [{"symptom": s, "count": c} for s, c in slot["symptoms"].most_common(3)],
            "low_data": slot["meals"] < LOW_DATA_THRESHOLD,
        })
    rows.sort(key=lambda r: (r["low_data"], -(r["diff"] or 0), r["tag"].lower()))
    return {"baseline": baseline, "rows": rows}


def _aggregate(values, how):
    if how == "count":
        return len(values)
    numbers = [v for _, v in values if v is not None]
    if not numbers:
        return None
    if how == "avg":
        return round(sum(numbers) / len(numbers), 2)
    if how == "sum":
        return round(sum(numbers), 2)
    if how == "min":
        return min(numbers)
    if how == "max":
        return max(numbers)
    if how == "last":
        return max(((ts, v) for ts, v in values if v is not None), key=lambda x: x[0])[1]
    return None


def _moving_average(values, size):
    out = []
    for i in range(len(values)):
        window = [v for v in values[max(0, i - size + 1): i + 1] if v is not None]
        out.append(round(sum(window) / len(window), 2) if window else None)
    return out


def day_range(start, end):
    days = (end - start).days
    return [start + timedelta(days=i) for i in range(min(days, MAX_DAYS - 1) + 1)]


def evolution(modules, entries_by_module, start, end):
    """Per-day series for every chart declared by the given modules."""
    days = day_range(start, end)
    keys = [d.isoformat() for d in days]
    charts = []
    for module in modules:
        per_day = {k: [] for k in keys}
        for entry in entries_by_module.get(module["id"], []):
            key = entry["ts"][:10]
            if key in per_day:
                per_day[key].append(entry)
        for chart in module["charts"]:
            values = []
            for key in keys:
                points = [(e["ts"], e["data"].get(chart.get("field"))) for e in per_day[key]]
                values.append(_aggregate(points, chart["aggregate"]))
            charts.append({
                "module": module["id"],
                "icon": module["icon"],
                "label": chart["label"] or module["label"],
                "type": chart["type"],
                "aggregate": chart["aggregate"],
                "unit": chart.get("unit", ""),
                "values": values,
                "moving_average": (
                    _moving_average(values, chart["moving_average"]) if chart["moving_average"] else None
                ),
                "moving_average_days": chart["moving_average"] or None,
                "has_data": any(v not in (None, 0) for v in values),
            })
    return {"days": keys, "charts": charts}


def period_start(period_days, today, earliest=None):
    """First day of the analysed period. period_days=0 means since the first entry."""
    if period_days and period_days > 0:
        return today - timedelta(days=period_days - 1)
    if earliest:
        first = earliest if isinstance(earliest, date) else parse_ts(earliest).date()
        return max(first, today - timedelta(days=MAX_DAYS - 1))
    return today


def today_local():
    return datetime.now().date()

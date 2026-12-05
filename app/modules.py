"""Loading and validation of module definitions (JSON files).

Built-in modules live in app/modules/. User modules live in <DATA_DIR>/modules/
and replace a built-in one when they share its id. An invalid file is skipped
and reported, so one typo never takes the whole app down.
"""

import json
import logging
import re
from pathlib import Path

log = logging.getLogger(__name__)

FIELD_TYPES = {
    "text", "longtext", "number", "scale", "select",
    "multiselect", "boolean", "datetime", "computed",
}
NUMERIC_TYPES = {"number", "scale", "computed"}
FREQUENCIES = {"event", "daily"}
COMPUTED_FORMULAS = {"sum", "hours_between"}
CHART_AGGREGATES = {"avg", "sum", "count", "last", "min", "max"}
CHART_TYPES = {"line", "bar"}
RESERVED_FIELD_IDS = {"ts", "note", "id", "module"}
ID_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")


class ModuleError(ValueError):
    pass


def _require(cond, msg):
    if not cond:
        raise ModuleError(msg)


def _str_list(value, what):
    _require(isinstance(value, list), f"{what} must be a list")
    _require(all(isinstance(v, str) and v.strip() for v in value), f"{what} must contain non-empty strings")
    return [v.strip() for v in value]


def _validate_field(raw, field_ids):
    _require(isinstance(raw, dict), "each field must be an object")
    fid = raw.get("id")
    _require(isinstance(fid, str) and ID_RE.match(fid), f"invalid field id: {fid!r}")
    _require(fid not in RESERVED_FIELD_IDS, f"field id {fid!r} is reserved")
    _require(fid not in field_ids, f"duplicate field id {fid!r}")
    ftype = raw.get("type")
    _require(ftype in FIELD_TYPES, f"field {fid!r}: unknown type {ftype!r}")
    label = raw.get("label")
    _require(isinstance(label, str) and label.strip(), f"field {fid!r}: label is required")

    field = {
        "id": fid,
        "type": ftype,
        "label": label.strip(),
        "required": bool(raw.get("required", False)),
    }
    if "default" in raw:
        field["default"] = raw["default"]

    if ftype == "text":
        field["autocomplete"] = bool(raw.get("autocomplete", False))
    elif ftype == "number":
        for key in ("min", "max", "step"):
            if key in raw:
                _require(isinstance(raw[key], (int, float)), f"field {fid!r}: {key} must be a number")
                field[key] = raw[key]
        field.setdefault("step", 1)
        _require(field["step"] > 0, f"field {fid!r}: step must be positive")
        if "unit" in raw:
            field["unit"] = str(raw["unit"])
    elif ftype == "scale":
        _require(isinstance(raw.get("min"), int) and isinstance(raw.get("max"), int),
                 f"field {fid!r}: scale needs integer min and max")
        _require(raw["min"] < raw["max"] and raw["max"] - raw["min"] <= 20,
                 f"field {fid!r}: invalid scale range")
        field["min"], field["max"] = raw["min"], raw["max"]
        if "labels" in raw:
            labels = _str_list(raw["labels"], f"field {fid!r}: labels")
            _require(len(labels) == raw["max"] - raw["min"] + 1,
                     f"field {fid!r}: labels must have one entry per value")
            field["labels"] = labels
    elif ftype in ("select", "multiselect"):
        field["editable"] = bool(raw.get("editable", False))
        options = _str_list(raw.get("options", []), f"field {fid!r}: options")
        _require(options or field["editable"], f"field {fid!r}: options are required")
        field["options"] = options
        if ftype == "select" and "default_by_hour" in raw:
            rules = raw["default_by_hour"]
            _require(isinstance(rules, list) and all(
                isinstance(r, list) and len(r) == 2 and isinstance(r[0], int) and isinstance(r[1], str)
                for r in rules), f"field {fid!r}: default_by_hour must be [[hour, value], ...]")
            field["default_by_hour"] = sorted(rules)
    elif ftype == "computed":
        _require(raw.get("formula") in COMPUTED_FORMULAS, f"field {fid!r}: unknown formula")
        field["formula"] = raw["formula"]
        field["args"] = _str_list(raw.get("args", []), f"field {fid!r}: args")
        _require(all(a in field_ids for a in field["args"]),
                 f"field {fid!r}: args must name fields declared before it")
        field["required"] = False
        if "unit" in raw:
            field["unit"] = str(raw["unit"])
    return field


def _validate_chart(raw, fields_by_id):
    _require(isinstance(raw, dict), "each chart must be an object")
    aggregate = raw.get("aggregate", "avg")
    _require(aggregate in CHART_AGGREGATES, f"chart: unknown aggregate {aggregate!r}")
    chart = {
        "aggregate": aggregate,
        "type": raw.get("type", "line"),
        "label": str(raw.get("label", "")).strip(),
        "moving_average": int(raw.get("moving_average", 0) or 0),
    }
    _require(chart["type"] in CHART_TYPES, f"chart: unknown type {chart['type']!r}")
    _require(0 <= chart["moving_average"] <= 90, "chart: moving_average must be 0-90")
    if aggregate != "count":
        fid = raw.get("field")
        _require(fid in fields_by_id, f"chart: unknown field {fid!r}")
        _require(fields_by_id[fid]["type"] in NUMERIC_TYPES, f"chart: field {fid!r} is not numeric")
        chart["field"] = fid
        chart["unit"] = fields_by_id[fid].get("unit", "")
        chart["label"] = chart["label"] or fields_by_id[fid]["label"]
    return chart


def validate_module(raw):
    """Return a normalized module definition or raise ModuleError."""
    _require(isinstance(raw, dict), "module must be a JSON object")
    mid = raw.get("id")
    _require(isinstance(mid, str) and ID_RE.match(mid), f"invalid module id: {mid!r}")
    label = raw.get("label")
    _require(isinstance(label, str) and label.strip(), "label is required")
    frequency = raw.get("frequency", "event")
    _require(frequency in FREQUENCIES, f"frequency must be one of {sorted(FREQUENCIES)}")
    raw_fields = raw.get("fields")
    _require(isinstance(raw_fields, list) and raw_fields, "fields must be a non-empty list")

    fields, ids = [], []
    for raw_field in raw_fields:
        field = _validate_field(raw_field, ids)
        fields.append(field)
        ids.append(field["id"])
    fields_by_id = {f["id"]: f for f in fields}

    raw_charts = raw.get("charts", raw.get("chart", []))
    if isinstance(raw_charts, dict):
        raw_charts = [raw_charts]
    _require(isinstance(raw_charts, list), "charts must be a list")

    return {
        "id": mid,
        "label": label.strip(),
        "icon": str(raw.get("icon", "📝")),
        "frequency": frequency,
        "order": int(raw.get("order", 100)),
        "note": bool(raw.get("note", True)),
        "favorites": bool(raw.get("favorites", False)),
        # Optional guidance for the voice endpoint's LLM (e.g. which day a daily entry belongs to).
        "hint": str(raw.get("hint", "")).strip(),
        "fields": fields,
        "charts": [_validate_chart(c, fields_by_id) for c in raw_charts],
    }


def _read_dir(directory, source):
    modules, errors = {}, []
    if not directory or not Path(directory).is_dir():
        return modules, errors
    for path in sorted(Path(directory).glob("*.json")):
        try:
            with open(path, encoding="utf-8") as fh:
                module = validate_module(json.load(fh))
            module["source"] = source
            modules[module["id"]] = module
        except (OSError, json.JSONDecodeError, ModuleError, TypeError, ValueError) as exc:
            log.error("Skipping module file %s: %s", path, exc)
            errors.append({"file": path.name, "source": source, "error": str(exc)})
    return modules, errors


def load_modules(builtin_dir, user_dir):
    """Return (modules ordered by 'order', list of load errors)."""
    modules, errors = _read_dir(builtin_dir, "builtin")
    user_modules, user_errors = _read_dir(user_dir, "user")
    modules.update(user_modules)
    errors.extend(user_errors)
    ordered = dict(sorted(modules.items(), key=lambda kv: (kv[1]["order"], kv[0])))
    return ordered, errors


def editable_fields(modules):
    """Yield (module_id, field) for every select/multiselect with editable options."""
    for module in modules.values():
        for field in module["fields"]:
            if field["type"] in ("select", "multiselect") and field.get("editable"):
                yield module["id"], field


def seed_options(conn, modules):
    """Copy default options of editable fields into the DB the first time they are seen."""
    for module_id, field in editable_fields(modules):
        exists = conn.execute(
            "SELECT 1 FROM options WHERE module = ? AND field = ? LIMIT 1",
            (module_id, field["id"]),
        ).fetchone()
        if exists:
            continue
        conn.executemany(
            "INSERT OR IGNORE INTO options (module, field, value, sort) VALUES (?, ?, ?, ?)",
            [(module_id, field["id"], value, i) for i, value in enumerate(field["options"])],
        )
    conn.commit()


def _event_module_ids(modules):
    return [m["id"] for m in modules.values() if m["frequency"] == "event"]


def count_dateless_events(conn, modules):
    """Entries of event modules stored with a date only (e.g. a module that used to be daily)."""
    ids = _event_module_ids(modules)
    if not ids:
        return 0
    return conn.execute(
        f"SELECT COUNT(*) FROM entries WHERE module IN ({','.join('?' * len(ids))}) AND length(ts) = 10",
        ids,
    ).fetchone()[0]


def add_time_to_dateless_events(conn, modules, fallback_time="12:00"):
    """Give a time to event entries stored with a date only.

    When a module changes from daily to event (like the journal did), its old
    entries have 'YYYY-MM-DD'. They get the time they were created when that
    was on the same day, otherwise a fixed fallback time. Returns rows updated.
    """
    ids = _event_module_ids(modules)
    if not ids:
        return 0
    rows = conn.execute(
        f"SELECT id, ts, created_at FROM entries WHERE module IN ({','.join('?' * len(ids))}) AND length(ts) = 10",
        ids,
    ).fetchall()
    for row in rows:
        created = row["created_at"] or ""
        time = created[11:16] if created[:10] == row["ts"] and len(created) >= 16 else fallback_time
        conn.execute("UPDATE entries SET ts = ? WHERE id = ?", (f"{row['ts']}T{time}", row["id"]))
    conn.commit()
    if rows:
        log.info("Added a time to %d date-only entries of event modules", len(rows))
    return len(rows)

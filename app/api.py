"""Internal JSON routes used by the web UI."""

import json
from datetime import date, datetime, timedelta

from flask import Blueprint, Response, abort, current_app, jsonify, request

from . import analysis, export
from .db import SCHEMA_VERSION, entry_to_dict, get_db, get_meta, set_meta
from .modules import editable_fields
from .validation import ValidationError, clean_data, validate_ts

bp = Blueprint("api", __name__, url_prefix="/api")

MAX_LIMIT = 1000


# ---------------------------------------------------------------- helpers

def now_iso():
    return datetime.now().isoformat(timespec="seconds")


def modules():
    return current_app.config["MODULES"]


def disabled_modules(conn):
    return set(get_meta(conn, "disabled_modules", []))


def get_module(module_id):
    module = modules().get(module_id)
    if module is None:
        abort(404, description="unknown_module")
    return module


def body():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        abort(400, description="invalid_json")
    return payload


def bad_request(errors):
    return jsonify({"error": "validation", "fields": errors}), 400


def parse_date_arg(name):
    value = request.args.get(name)
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        abort(400, description=f"invalid_{name}")


def int_arg(name, default, lo, hi):
    try:
        value = int(request.args.get(name, default))
    except ValueError:
        abort(400, description=f"invalid_{name}")
    return max(lo, min(hi, value))


def options_for(conn, module_id, field_id, active_only=True):
    sql = "SELECT id, value, sort, active FROM options WHERE module = ? AND field = ?"
    if active_only:
        sql += " AND active = 1"
    sql += " ORDER BY sort, value COLLATE NOCASE"
    return [dict(r) for r in conn.execute(sql, (module_id, field_id))]


def find_daily(conn, module_id, day, exclude_id=None):
    row = conn.execute(
        "SELECT id FROM entries WHERE module = ? AND ts = ? AND id != ?",
        (module_id, day, exclude_id or -1),
    ).fetchone()
    return row["id"] if row else None


def fetch_entries(conn, module_ids, start=None, end=None):
    """Entries of the given modules, oldest first, with ts within [start, end] (dates)."""
    if not module_ids:
        return []
    sql = f"SELECT * FROM entries WHERE module IN ({','.join('?' * len(module_ids))})"
    params = list(module_ids)
    if start:
        sql += " AND ts >= ?"
        params.append(start.isoformat())
    if end:
        sql += " AND ts < ?"
        params.append((end + timedelta(days=1)).isoformat())
    sql += " ORDER BY ts, id"
    return [entry_to_dict(r) for r in conn.execute(sql, params)]


@bp.errorhandler(400)
@bp.errorhandler(404)
@bp.errorhandler(409)
def json_error(err):
    return jsonify({"error": err.description}), err.code


# ---------------------------------------------------------------- config

@bp.get("/health")
def health():
    get_db().execute("SELECT 1")
    return jsonify({"status": "ok", "version": current_app.config["VERSION"]})


def modules_with_live_options(conn):
    """Copies of every module with an 'enabled' flag and editable options read from the DB."""
    disabled = disabled_modules(conn)
    out = []
    for module in modules().values():
        module = json.loads(json.dumps(module))  # deep copy; we add live options
        module["enabled"] = module["id"] not in disabled
        for field in module["fields"]:
            if field["type"] in ("select", "multiselect") and field.get("editable"):
                field["options"] = [o["value"] for o in options_for(conn, module["id"], field["id"])]
        out.append(module)
    return out


@bp.get("/config")
def config():
    """Module definitions with the current editable options, plus app settings."""
    return jsonify({
        "version": current_app.config["VERSION"],
        "modules": modules_with_live_options(get_db()),
        "module_errors": current_app.config["MODULE_ERRORS"],
        "data_dir": current_app.config["DATA_DIR"],
    })


@bp.put("/settings/modules/<module_id>")
def set_module_enabled(module_id):
    get_module(module_id)
    enabled = body().get("enabled")
    if not isinstance(enabled, bool):
        abort(400, description="invalid_enabled")
    conn = get_db()
    disabled = disabled_modules(conn)
    disabled.discard(module_id) if enabled else disabled.add(module_id)
    set_meta(conn, "disabled_modules", sorted(disabled))
    conn.commit()
    return jsonify({"id": module_id, "enabled": enabled})


# ---------------------------------------------------------------- entries

@bp.get("/entries")
def list_entries():
    conn = get_db()
    module_ids = [m for m in request.args.get("module", "").split(",") if m]
    start, end = parse_date_arg("from"), parse_date_arg("to")
    limit = int_arg("limit", 200, 1, MAX_LIMIT)
    offset = int_arg("offset", 0, 0, 10**9)

    sql, params = "SELECT * FROM entries WHERE 1 = 1", []
    if module_ids:
        sql += f" AND module IN ({','.join('?' * len(module_ids))})"
        params += module_ids
    if start:
        sql += " AND ts >= ?"
        params.append(start.isoformat())
    if end:
        sql += " AND ts < ?"
        params.append((end + timedelta(days=1)).isoformat())
    sql += " ORDER BY ts DESC, id DESC LIMIT ? OFFSET ?"
    params += [limit + 1, offset]
    rows = conn.execute(sql, params).fetchall()
    return jsonify({
        "entries": [entry_to_dict(r) for r in rows[:limit]],
        "has_more": len(rows) > limit,
    })


@bp.get("/entries/<int:entry_id>")
def get_entry(entry_id):
    row = get_db().execute("SELECT * FROM entries WHERE id = ?", (entry_id,)).fetchone()
    if row is None:
        abort(404, description="not_found")
    return jsonify(entry_to_dict(row))


def _validated(module, payload):
    ts = payload.get("ts")
    ts_error = validate_ts(module, ts)
    try:
        data = clean_data(module, payload.get("data", {}), payload.get("note"))
    except ValidationError as exc:
        errors = exc.errors
        if ts_error:
            errors["ts"] = ts_error
        return None, None, errors
    if ts_error:
        return None, None, {"ts": ts_error}
    return ts, data, None


@bp.post("/entries")
def create_entry():
    payload = body()
    module = get_module(payload.get("module"))
    ts, data, errors = _validated(module, payload)
    if errors:
        return bad_request(errors)
    conn = get_db()
    if module["frequency"] == "daily":
        existing = find_daily(conn, module["id"], ts)
        if existing:
            return jsonify({"error": "exists", "id": existing}), 409
    entry_id = insert_entry(conn, module["id"], ts, data)
    conn.commit()
    return jsonify(_load(conn, entry_id)), 201


def insert_entry(conn, module_id, ts, data):
    """Insert an already validated entry without committing. Returns its id."""
    stamp = now_iso()
    cur = conn.execute(
        "INSERT INTO entries (module, ts, data, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
        (module_id, ts, json.dumps(data, ensure_ascii=False), stamp, stamp),
    )
    return cur.lastrowid


def _load(conn, entry_id):
    return entry_to_dict(conn.execute("SELECT * FROM entries WHERE id = ?", (entry_id,)).fetchone())


@bp.put("/entries/<int:entry_id>")
def update_entry(entry_id):
    conn = get_db()
    row = conn.execute("SELECT * FROM entries WHERE id = ?", (entry_id,)).fetchone()
    if row is None:
        abort(404, description="not_found")
    module = get_module(row["module"])
    ts, data, errors = _validated(module, body())
    if errors:
        return bad_request(errors)
    if module["frequency"] == "daily":
        existing = find_daily(conn, module["id"], ts, exclude_id=entry_id)
        if existing:
            return jsonify({"error": "exists", "id": existing}), 409
    conn.execute(
        "UPDATE entries SET ts = ?, data = ?, updated_at = ? WHERE id = ?",
        (ts, json.dumps(data, ensure_ascii=False), now_iso(), entry_id),
    )
    conn.commit()
    return jsonify(_load(conn, entry_id))


@bp.delete("/entries/<int:entry_id>")
def delete_entry(entry_id):
    conn = get_db()
    row = conn.execute("SELECT * FROM entries WHERE id = ?", (entry_id,)).fetchone()
    if row is None:
        abort(404, description="not_found")
    conn.execute("DELETE FROM entries WHERE id = ?", (entry_id,))
    conn.commit()
    return jsonify(entry_to_dict(row))


@bp.get("/recent")
def recent():
    """Most recent distinct values of a text field, with the data of their last entry."""
    module = get_module(request.args.get("module"))
    field_id = request.args.get("field", "")
    if field_id not in {f["id"] for f in module["fields"] if f["type"] == "text"}:
        abort(400, description="invalid_field")
    limit = int_arg("limit", 8, 1, 50)
    seen, out = set(), []
    for row in get_db().execute(
        "SELECT data FROM entries WHERE module = ? ORDER BY ts DESC, id DESC LIMIT 500", (module["id"],)
    ):
        data = json.loads(row["data"])
        value = data.get(field_id)
        if not value or value.lower() in seen:
            continue
        seen.add(value.lower())
        data.pop("note", None)
        out.append({"value": value, "data": data})
        if len(out) >= limit:
            break
    return jsonify(out)


@bp.get("/values")
def values():
    """Distinct values of a text field, most used first (for autocomplete)."""
    module = get_module(request.args.get("module"))
    field_id = request.args.get("field", "")
    if field_id not in {f["id"] for f in module["fields"] if f["type"] == "text"}:
        abort(400, description="invalid_field")
    rows = get_db().execute(
        "SELECT json_extract(data, '$.' || ?) AS v, COUNT(*) AS n FROM entries "
        "WHERE module = ? AND json_extract(data, '$.' || ?) IS NOT NULL "
        "GROUP BY v ORDER BY n DESC, v LIMIT 300",
        (field_id, module["id"], field_id),
    )
    return jsonify([r["v"] for r in rows])


# ---------------------------------------------------------------- favorites

@bp.get("/favorites")
def list_favorites():
    module_id = request.args.get("module")
    sql, params = "SELECT * FROM favorites", []
    if module_id:
        sql += " WHERE module = ?"
        params.append(module_id)
    sql += " ORDER BY uses DESC, name COLLATE NOCASE"
    return jsonify([
        {**dict(r), "data": json.loads(r["data"])} for r in get_db().execute(sql, params)
    ])


@bp.post("/favorites")
def create_favorite():
    payload = body()
    module = get_module(payload.get("module"))
    if not module["favorites"]:
        abort(400, description="favorites_disabled")
    name = str(payload.get("name", "")).strip()
    if not name or len(name) > 80:
        return bad_request({"name": "required"})
    try:
        data = clean_data(module, payload.get("data", {}), require=False)
    except ValidationError as exc:
        return bad_request(exc.errors)
    conn = get_db()
    cur = conn.execute(
        "INSERT INTO favorites (module, name, data, created_at) VALUES (?, ?, ?, ?)",
        (module["id"], name, json.dumps(data, ensure_ascii=False), now_iso()),
    )
    conn.commit()
    row = conn.execute("SELECT * FROM favorites WHERE id = ?", (cur.lastrowid,)).fetchone()
    return jsonify({**dict(row), "data": json.loads(row["data"])}), 201


@bp.post("/favorites/<int:fav_id>/use")
def use_favorite(fav_id):
    conn = get_db()
    cur = conn.execute("UPDATE favorites SET uses = uses + 1 WHERE id = ?", (fav_id,))
    conn.commit()
    if cur.rowcount == 0:
        abort(404, description="not_found")
    return jsonify({"id": fav_id})


@bp.delete("/favorites/<int:fav_id>")
def delete_favorite(fav_id):
    conn = get_db()
    cur = conn.execute("DELETE FROM favorites WHERE id = ?", (fav_id,))
    conn.commit()
    if cur.rowcount == 0:
        abort(404, description="not_found")
    return jsonify({"id": fav_id})


# ---------------------------------------------------------------- options

def _editable_field(module_id, field_id):
    for mid, field in editable_fields(modules()):
        if mid == module_id and field["id"] == field_id:
            return field
    abort(400, description="field_not_editable")


@bp.get("/options")
def list_options():
    module_id, field_id = request.args.get("module", ""), request.args.get("field", "")
    _editable_field(module_id, field_id)
    return jsonify(options_for(get_db(), module_id, field_id, active_only=False))


@bp.post("/options")
def create_option():
    payload = body()
    module_id, field_id = payload.get("module", ""), payload.get("field", "")
    _editable_field(module_id, field_id)
    value = str(payload.get("value", "")).strip()
    if not value or len(value) > 60:
        return bad_request({"value": "required"})
    conn = get_db()
    existing = conn.execute(
        "SELECT id FROM options WHERE module = ? AND field = ? AND value = ? COLLATE NOCASE",
        (module_id, field_id, value),
    ).fetchone()
    if existing:
        conn.execute("UPDATE options SET active = 1 WHERE id = ?", (existing["id"],))
        option_id = existing["id"]
    else:
        next_sort = conn.execute(
            "SELECT COALESCE(MAX(sort), -1) + 1 FROM options WHERE module = ? AND field = ?",
            (module_id, field_id),
        ).fetchone()[0]
        option_id = conn.execute(
            "INSERT INTO options (module, field, value, sort) VALUES (?, ?, ?, ?)",
            (module_id, field_id, value, next_sort),
        ).lastrowid
    conn.commit()
    return jsonify(dict(conn.execute("SELECT * FROM options WHERE id = ?", (option_id,)).fetchone())), 201


def _rename_in_data(data, field, old, new):
    value = data.get(field["id"])
    if field["type"] == "multiselect" and isinstance(value, list) and old in value:
        data[field["id"]] = list(dict.fromkeys(new if v == old else v for v in value))
        return True
    if field["type"] == "select" and value == old:
        data[field["id"]] = new
        return True
    return False


@bp.put("/options/<int:option_id>")
def update_option(option_id):
    """Rename (also in existing entries and favorites) and/or (de)activate an option."""
    conn = get_db()
    row = conn.execute("SELECT * FROM options WHERE id = ?", (option_id,)).fetchone()
    if row is None:
        abort(404, description="not_found")
    field = _editable_field(row["module"], row["field"])
    payload = body()

    if "active" in payload:
        if not isinstance(payload["active"], bool):
            return bad_request({"active": "not_boolean"})
        conn.execute("UPDATE options SET active = ? WHERE id = ?", (int(payload["active"]), option_id))

    if "value" in payload:
        new = str(payload["value"]).strip()
        if not new or len(new) > 60:
            return bad_request({"value": "required"})
        old = row["value"]
        if new != old:
            clash = conn.execute(
                "SELECT id FROM options WHERE module = ? AND field = ? AND value = ? AND id != ?",
                (row["module"], row["field"], new, option_id),
            ).fetchone()
            if clash:
                return bad_request({"value": "duplicate"})
            conn.execute("UPDATE options SET value = ? WHERE id = ?", (new, option_id))
            for table in ("entries", "favorites"):
                for item in conn.execute(f"SELECT id, data FROM {table} WHERE module = ?", (row["module"],)).fetchall():
                    data = json.loads(item["data"])
                    if _rename_in_data(data, field, old, new):
                        conn.execute(
                            f"UPDATE {table} SET data = ? WHERE id = ?",
                            (json.dumps(data, ensure_ascii=False), item["id"]),
                        )
    conn.commit()
    return jsonify(dict(conn.execute("SELECT * FROM options WHERE id = ?", (option_id,)).fetchone()))


# ---------------------------------------------------------------- analysis

def _period():
    return int_arg("period", 30, 0, analysis.MAX_DAYS)


def _start_end(conn, module_ids):
    today = analysis.today_local()
    period = _period()
    earliest = None
    if period == 0 and module_ids:
        row = conn.execute(
            f"SELECT MIN(ts) FROM entries WHERE module IN ({','.join('?' * len(module_ids))})", module_ids
        ).fetchone()
        earliest = row[0]
    return analysis.period_start(period, today, earliest), today


def _require_modules(*ids):
    missing = [m for m in ids if m not in modules()]
    if missing:
        abort(400, description="analysis_unavailable")


@bp.get("/analysis/food-bowel")
def analysis_food_bowel():
    _require_modules(analysis.FOOD, analysis.BOWEL)
    window = request.args.get("window", analysis.DEFAULT_WINDOW)
    if window not in analysis.WINDOWS:
        abort(400, description="invalid_window")
    conn = get_db()
    start, end = _start_end(conn, [analysis.FOOD])
    foods = fetch_entries(conn, [analysis.FOOD], start, end)
    # Bowel movements can fall after the period end within the window: include them.
    bowels = fetch_entries(conn, [analysis.BOWEL], start, end + timedelta(days=4))
    in_period = [b for b in bowels if b["ts"][:10] <= end.isoformat()]
    result = analysis.food_vs_bowel(foods, bowels, window, baseline_bowels=in_period)
    result.update({"from": start.isoformat(), "to": end.isoformat()})
    return jsonify(result)


@bp.get("/analysis/food-symptoms")
def analysis_food_symptoms():
    _require_modules(analysis.FOOD)
    conn = get_db()
    start, end = _start_end(conn, [analysis.FOOD])
    result = analysis.food_vs_symptoms(fetch_entries(conn, [analysis.FOOD], start, end))
    result.update({"from": start.isoformat(), "to": end.isoformat()})
    return jsonify(result)


@bp.get("/analysis/evolution")
def analysis_evolution():
    conn = get_db()
    disabled = disabled_modules(conn)
    charted = [m for m in modules().values() if m["charts"] and m["id"] not in disabled]
    ids = [m["id"] for m in charted]
    start, end = _start_end(conn, ids)
    by_module = {}
    for entry in fetch_entries(conn, ids, start, end):
        by_module.setdefault(entry["module"], []).append(entry)
    result = analysis.evolution(charted, by_module, start, end)
    result.update({"from": start.isoformat(), "to": end.isoformat()})
    return jsonify(result)


# ---------------------------------------------------------------- export

@bp.get("/export/<module_id>.csv")
def export_csv(module_id):
    module = get_module(module_id)
    entries = fetch_entries(get_db(), [module_id])
    content = export.module_csv(module, entries, current_app.config["TEXTS"])
    filename = f"{module_id}-{date.today().isoformat()}.csv"
    return Response(
        content,
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@bp.get("/export.json")
def export_json():
    conn = get_db()
    entries = [entry_to_dict(r) for r in conn.execute("SELECT * FROM entries ORDER BY ts, id")]
    options = [dict(r) for r in conn.execute("SELECT * FROM options ORDER BY module, field, sort")]
    favorites = [
        {**dict(r), "data": json.loads(r["data"])} for r in conn.execute("SELECT * FROM favorites ORDER BY id")
    ]
    payload = export.full_json(modules(), entries, options, favorites, SCHEMA_VERSION)
    filename = f"health-tracker-{date.today().isoformat()}.json"
    return Response(
        json.dumps(payload, ensure_ascii=False, indent=2),
        mimetype="application/json",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )

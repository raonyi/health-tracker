"""POST /api/voice: turn a natural-language sentence into entries with an LLM.

The prompt and the JSON schema are built from the enabled modules (with the
editable options stored in the DB), so adding or changing a module needs no
change here. The LLM only returns what the sentence says; this code fills the
time and the module defaults, then validates with the same rules as
POST /api/entries. Either every entry is saved or none is.
"""

import hmac
import json
import logging
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from flask import Blueprint, current_app, jsonify, request

from .api import _load, _validated, find_daily, insert_entry, modules_with_live_options
from .db import get_db
from .llm import LLMBadResponse, LLMError, LLMTimeout
from .validation import DATE_RE

log = logging.getLogger(__name__)

bp = Blueprint("voice", __name__, url_prefix="/api")

MAX_TEXT = 1000
NOT_UNDERSTOOD = "not_understood"
# Accepts "2026-12-03T21:30", "2026-12-03 21:30:00", "2026-12-03T21:30:00+01:00"...
DATETIME_LOOSE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?$")


# ---------------------------------------------------------------- helpers

def t(key, **params):
    text = current_app.config["TEXTS"].get(key, key)
    for name, value in params.items():
        text = text.replace("{" + name + "}", str(value))
    return text


def error(status, code, message, **extra):
    return jsonify({"error": code, "message": message, **extra}), status


def now_local():
    """Current local time (minute precision, naive) in the configured time zone."""
    clock = current_app.config.get("CLOCK")
    if clock:
        return clock()
    tz = ZoneInfo(current_app.config["APP_TIMEZONE"])
    return datetime.now(tz).replace(tzinfo=None, second=0, microsecond=0)


def token_ok():
    expected = current_app.config.get("VOICE_TOKEN")
    if not expected:
        return True
    provided = request.headers.get("X-Voice-Token", "")
    auth = request.headers.get("Authorization", "")
    if not provided and auth.lower().startswith("bearer "):
        provided = auth[7:].strip()
    return bool(provided) and hmac.compare_digest(provided.encode(), expected.encode())


def read_text():
    payload = request.get_json(silent=True)
    if isinstance(payload, dict):
        text = payload.get("text")
    elif request.mimetype == "text/plain":
        text = request.get_data(as_text=True)
    else:
        text = None
    return text.strip() if isinstance(text, str) else None


def fmt_number(value):
    return f"{value:g}".replace(".", ",") if isinstance(value, float) else str(value)


def short_label(field):
    return re.sub(r"\s*\(.*\)\s*$", "", field["label"])


# ---------------------------------------------------------------- prompt and schema

def field_schema(field):
    """JSON schema for one field. Every value may be null: 'not mentioned'."""
    ftype = field["type"]
    desc = [field["label"]]
    if field.get("unit"):
        desc.append(f"unit: {field['unit']}")
    if field.get("required"):
        desc.append("required for the entry to be saved")

    if ftype in ("text", "longtext", "datetime"):
        schema = {"type": ["string", "null"]}
        if ftype == "datetime":
            desc.append("format YYYY-MM-DDTHH:MM")
    elif ftype == "number":
        schema = {"type": ["number", "null"]}
        if "min" in field and "max" in field:
            desc.append(f"between {field['min']} and {field['max']}")
    elif ftype == "scale":
        schema = {"type": ["integer", "null"]}
        desc.append(f"integer from {field['min']} to {field['max']}")
        if field.get("labels"):
            desc.append("; ".join(f"{field['min'] + i} = {label}" for i, label in enumerate(field["labels"])))
    elif ftype == "select":
        schema = {"type": ["string", "null"]}
        if field["options"]:
            schema["enum"] = field["options"] + [None]
    elif ftype == "multiselect":
        items = {"type": "string"}
        if field["options"]:
            items["enum"] = field["options"]
        schema = {"type": "array", "items": items}
        desc.append("empty list if none applies")
    elif ftype == "boolean":
        schema = {"type": ["boolean", "null"]}
    else:  # computed: calculated by the app
        return None
    schema["description"] = ". ".join(desc)
    return schema


def entry_schema(module):
    if module["frequency"] == "daily":
        ts_desc = "Date YYYY-MM-DD, or null for today"
    else:
        ts_desc = "Local date and time YYYY-MM-DDTHH:MM, or null for right now"
    properties = {"ts": {"type": ["string", "null"], "description": ts_desc}}
    for field in module["fields"]:
        schema = field_schema(field)
        if schema:
            properties[field["id"]] = schema
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


def build_schema(modules):
    properties = {
        m["id"]: {
            "type": "array",
            "description": f"Entries for '{m['label']}' (empty list if none)",
            "items": entry_schema(m),
        }
        for m in modules
    }
    properties[NOT_UNDERSTOOD] = {
        "type": ["string", "null"],
        "description": "Null when the sentence was understood; otherwise a short reason in Spanish",
    }
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


def build_prompt(modules, now, tz_name):
    catalog = []
    for m in modules:
        kind = "one entry per day" if m["frequency"] == "daily" else "any number of entries, each with a time"
        line = f"- {m['id']} ({m['label']}): {kind}."
        if m.get("hint"):
            line += f" Note: {m['hint']}"
        fields = []
        for f in m["fields"]:
            schema = field_schema(f)
            if schema is None:
                continue
            # The same description the schema carries, so providers that do not
            # show the schema to the model still get units, ranges and labels.
            details = [f["type"], *schema["description"].split(". ")[1:]]
            if f["type"] in ("select", "multiselect") and f["options"]:
                details.append("options: " + ", ".join(f["options"]))
            fields.append(f"{f['id']} ({f['label']}: {'; '.join(details)})")
        line += " Fields: " + " | ".join(fields)
        catalog.append(line)

    return f"""You turn one short sentence, dictated in Spanish by the user of a personal health log, into log entries.

Current local date and time: {now:%Y-%m-%dT%H:%M} ({now:%A}), time zone {tz_name}.

Modules you can log to:
{chr(10).join(catalog)}

Rules:
- Create entries only for what the sentence reports. One sentence can produce several entries, in one or more modules.
- Infer values that are obvious from the words (a coffee is a drink and has the tag "Café"; pizza contains gluten and dairy). Leave everything else null, or an empty list: never invent values. The app fills in defaults.
- "ts": null means right now (event modules) or today (daily modules). Otherwise resolve relative expressions ("hace una hora", "esta mañana", "anoche", "ayer a mediodía") against the current date and time. When only a part of the day is given use: mañana 09:00, mediodía 14:00, tarde 18:00, noche 21:30.
- Numbers use a dot as decimal separator ("78,2" is 78.2; "seis horas y media" is 6.5).
- Use only the listed option values: the closest one for a single choice, every one that applies for a list.
- If nothing in the sentence can be logged, return empty lists and give a short reason in Spanish in "{NOT_UNDERSTOOD}". Otherwise "{NOT_UNDERSTOOD}" must be null."""


# ---------------------------------------------------------------- turning the answer into entries

def normalize_ts(module, ts, now):
    daily = module["frequency"] == "daily"
    if ts is None or (isinstance(ts, str) and not ts.strip()):
        return now.date().isoformat() if daily else now.strftime("%Y-%m-%dT%H:%M")
    if not isinstance(ts, str):
        return ts  # rejected by validation
    ts = ts.strip()
    match = DATETIME_LOOSE_RE.match(ts)
    if match:
        return match.group(1) if daily else f"{match.group(1)}T{match.group(2)}"
    if DATE_RE.match(ts) and not daily:
        # A date without time: now if it is today, midday otherwise.
        return f"{ts}T{now:%H:%M}" if ts == now.date().isoformat() else f"{ts}T12:00"
    return ts


def apply_defaults(module, data, ts):
    """Fill fields the sentence did not mention, like the web form does."""
    for field in module["fields"]:
        if field["id"] in data:
            continue
        value = field.get("default")
        if field.get("default_by_hour") and "T" in str(ts):
            hour = int(ts[11:13])
            for from_hour, option in field["default_by_hour"]:
                if hour >= from_hour:
                    value = option
        if value is not None:
            data[field["id"]] = json.loads(json.dumps(value))


def extract_items(result, modules_by_id):
    """List of (module, raw entry) from the LLM answer, in module order."""
    items = []
    for module_id, module in modules_by_id.items():
        raw_list = result.get(module_id) or []
        if not isinstance(raw_list, list) or not all(isinstance(r, dict) for r in raw_list):
            raise LLMBadResponse("bad_shape")
        items.extend((module, raw) for raw in raw_list)
    reason = result.get(NOT_UNDERSTOOD)
    reason = reason.strip() if isinstance(reason, str) and reason.strip() else None
    return items, reason


def describe_problem(module, errors):
    labels = {f["id"]: f["label"] for f in module["fields"]}
    labels["ts"] = t("form.when")
    parts = []
    for field_id, code in errors.items():
        message = current_app.config["TEXTS"].get(f"errors.{code}", t("errors.invalid_value"))
        parts.append(t("voice.problem", module=module["label"], field=labels.get(field_id, field_id),
                       error=message[:1].lower() + message[1:]))
    return "; ".join(parts)


def day_text(day, now):
    if day == now.date():
        return t("voice.today")
    if day == now.date() - timedelta(days=1):
        return t("voice.yesterday")
    months = t("voice.months").split()
    return f"{day.day} {months[day.month - 1]}"


def describe_entry(module, entry, now):
    data = entry["data"]
    fields = [f for f in module["fields"] if data.get(f["id"]) not in (None, "", [])]
    text_field = next((f for f in fields if f["type"] == "text"), None)
    if text_field:
        what = data[text_field["id"]]
        select = next((f for f in fields if f["type"] == "select"), None)
        if select:
            what += f" ({data[select['id']]})"
    else:
        main = next((f for f in fields if f.get("required")), fields[0] if fields else None)
        value = data.get(main["id"]) if main else None
        if main is None:
            shown = ""
        elif main["type"] in ("number", "computed"):
            shown = fmt_number(value) + (f" {main['unit']}" if main.get("unit") else "")
        elif main["type"] == "scale":
            shown = f"{short_label(main).lower()} {value}"
            if main.get("labels"):
                shown += f" ({main['labels'][value - main['min']]})"
        elif main["type"] == "multiselect":
            shown = ", ".join(value)
        elif main["type"] == "longtext":
            shown = f"«{value[:40]}{'…' if len(value) > 40 else ''}»"
        else:
            shown = str(value)
        what = f"{module['label'].lower()}: {shown}" if shown else module["label"].lower()

    if module["frequency"] == "daily":
        return t("voice.item_day", what=what, day=day_text(datetime.fromisoformat(entry["ts"]).date(), now))
    when = datetime.fromisoformat(entry["ts"])
    if when.date() == now.date():
        return t("voice.item_time", what=what, time=f"{when:%H:%M}")
    return t("voice.item_day_time", what=what, day=day_text(when.date(), now), time=f"{when:%H:%M}")


# ---------------------------------------------------------------- route

@bp.post("/voice")
def voice():
    if not token_ok():
        return error(401, "unauthorized", t("voice.unauthorized"))
    text = read_text()
    if not text:
        return error(400, "invalid_text", t("voice.empty"))
    if len(text) > MAX_TEXT:
        return error(400, "invalid_text", t("voice.too_long", max=MAX_TEXT))
    client = current_app.config.get("LLM_CLIENT")
    if client is None:
        return error(503, "not_configured", t("voice.not_configured"))

    conn = get_db()
    modules = [m for m in modules_with_live_options(conn) if m["enabled"]]
    modules_by_id = {m["id"]: m for m in modules}
    now = now_local()

    try:
        result = client.complete_json(
            build_prompt(modules, now, current_app.config["APP_TIMEZONE"]),
            text,
            build_schema(modules),
            schema_name="health_log_entries",
        )
        items, reason = extract_items(result, modules_by_id)
    except LLMTimeout:
        return error(504, "llm_timeout", t("voice.llm_timeout"))
    except LLMBadResponse:
        return error(502, "llm_bad_response", t("voice.llm_bad_response"))
    except LLMError:
        return error(502, "llm_error", t("voice.llm_error"))

    if reason or not items:
        message = t("voice.not_understood_reason", reason=reason) if reason else t("voice.not_understood")
        return error(422, NOT_UNDERSTOOD, message)

    # Validate everything before writing anything.
    valid, problems, seen_daily = [], [], {}
    for index, (module, raw) in enumerate(items):
        ts = normalize_ts(module, raw.get("ts"), now)
        data = {k: v for k, v in raw.items() if k != "ts" and v not in (None, "", [])}
        apply_defaults(module, data, ts)
        ts, data, errors = _validated(module, {"ts": ts, "data": data, "note": None})
        if errors:
            problems.append({"index": index, "module": module["id"], "fields": errors,
                             "message": describe_problem(module, errors)})
            continue
        if module["frequency"] == "daily":
            existing = find_daily(conn, module["id"], ts) or seen_daily.get((module["id"], ts))
            if existing:
                day = day_text(datetime.fromisoformat(ts).date(), now)
                return error(409, "exists", t("voice.exists", module=module["label"], day=day),
                             module=module["id"], date=ts, id=existing if existing != -1 else None)
            seen_daily[(module["id"], ts)] = -1
        valid.append((module, ts, data))

    if problems:
        message = t("voice.invalid", details="; ".join(p["message"] for p in problems))
        return error(422, "invalid", message, problems=problems)

    try:
        ids = [insert_entry(conn, module["id"], ts, data) for module, ts, data in valid]
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    entries = [_load(conn, entry_id) for entry_id in ids]
    log.info("Voice entry: %d entries saved (%s)", len(entries), ", ".join(e["module"] for e in entries))
    summary = "; ".join(describe_entry(modules_by_id[e["module"]], e, now) for e in entries)
    return jsonify({"entries": entries, "message": t("voice.saved", items=summary)}), 201

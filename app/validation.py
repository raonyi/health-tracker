"""Validation of entry payloads against a module definition."""

import math
import re
from datetime import datetime

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
DATETIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$")
MAX_TEXT = 2000
MAX_LONGTEXT = 20000


class ValidationError(ValueError):
    def __init__(self, errors):
        super().__init__("; ".join(f"{k}: {v}" for k, v in errors.items()))
        self.errors = errors


def parse_ts(ts):
    """Parse a stored timestamp ('YYYY-MM-DD' or 'YYYY-MM-DDTHH:MM')."""
    return datetime.fromisoformat(ts)


def validate_ts(module, ts):
    pattern = DATE_RE if module["frequency"] == "daily" else DATETIME_RE
    if not isinstance(ts, str) or not pattern.match(ts):
        return "invalid_format"
    try:
        parse_ts(ts)
    except ValueError:
        return "invalid_value"
    return None


def _is_empty(value):
    return value is None or value == "" or value == []


def _clean_value(field, value):
    """Return the cleaned value or raise ValueError with an error code."""
    ftype = field["type"]
    if ftype in ("text", "longtext"):
        if not isinstance(value, str):
            raise ValueError("not_text")
        value = value.strip()
        if len(value) > (MAX_TEXT if ftype == "text" else MAX_LONGTEXT):
            raise ValueError("too_long")
        return value
    if ftype == "number":
        if isinstance(value, bool):
            raise ValueError("not_number")
        try:
            number = float(str(value).replace(",", "."))
        except ValueError:
            raise ValueError("not_number") from None
        if not math.isfinite(number):
            raise ValueError("not_number")
        if "min" in field and number < field["min"]:
            raise ValueError("below_min")
        if "max" in field and number > field["max"]:
            raise ValueError("above_max")
        step_text = repr(float(field.get("step", 1))).rstrip("0").rstrip(".")
        decimals = len(step_text.split(".")[1]) if "." in step_text else 0
        number = round(number, decimals)
        return int(number) if decimals == 0 else number
    if ftype == "scale":
        if isinstance(value, bool) or not isinstance(value, (int, float, str)):
            raise ValueError("not_number")
        try:
            number = int(value)
        except ValueError:
            raise ValueError("not_number") from None
        if not field["min"] <= number <= field["max"]:
            raise ValueError("out_of_range")
        return number
    if ftype == "select":
        if not isinstance(value, str):
            raise ValueError("not_text")
        value = value.strip()
        if not field.get("editable") and value not in field["options"]:
            raise ValueError("unknown_option")
        return value
    if ftype == "multiselect":
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise ValueError("not_list")
        cleaned = []
        for item in (v.strip() for v in value):
            if item and item not in cleaned:
                cleaned.append(item)
        if not field.get("editable") and any(v not in field["options"] for v in cleaned):
            raise ValueError("unknown_option")
        return cleaned
    if ftype == "boolean":
        if not isinstance(value, bool):
            raise ValueError("not_boolean")
        return value
    if ftype == "datetime":
        if not isinstance(value, str) or not DATETIME_RE.match(value):
            raise ValueError("invalid_format")
        parse_ts(value)
        return value
    raise ValueError("not_writable")


def _compute(field, data):
    values = [data.get(a) for a in field["args"]]
    if any(v is None for v in values):
        return None
    if field["formula"] == "sum":
        return round(sum(values), 2)
    if field["formula"] == "hours_between" and len(values) == 2:
        delta = parse_ts(values[1]) - parse_ts(values[0])
        return round(delta.total_seconds() / 3600, 2)
    return None


def clean_data(module, data, note=None, require=True):
    """Validate user data for a module and return the dict to store.

    Unknown keys are dropped, empty values are omitted and computed fields are
    recalculated. With require=False, missing required fields are allowed
    (used for favorites, which hold partial entries).
    """
    if not isinstance(data, dict):
        raise ValidationError({"data": "not_object"})
    errors, cleaned = {}, {}
    for field in module["fields"]:
        if field["type"] == "computed":
            continue
        value = data.get(field["id"])
        if _is_empty(value):
            if require and field["required"]:
                errors[field["id"]] = "required"
            continue
        try:
            value = _clean_value(field, value)
        except ValueError as exc:
            errors[field["id"]] = str(exc)
            continue
        if _is_empty(value):
            if require and field["required"]:
                errors[field["id"]] = "required"
            continue
        cleaned[field["id"]] = value
    for field in module["fields"]:
        if field["type"] == "computed":
            result = _compute(field, cleaned)
            if result is not None:
                cleaned[field["id"]] = result
    if module["note"] and note is not None:
        if not isinstance(note, str):
            errors["note"] = "not_text"
        elif len(note) > MAX_LONGTEXT:
            errors["note"] = "too_long"
        elif note.strip():
            cleaned["note"] = note.strip()
    if errors:
        raise ValidationError(errors)
    return cleaned

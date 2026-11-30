"""CSV and JSON exports."""

import csv
import io
from datetime import datetime

CSV_DELIMITER = ";"
LIST_JOINER = "; "


def _format_value(field, value, texts):
    if value is None:
        return ""
    if field["type"] == "multiselect":
        return LIST_JOINER.join(value)
    if field["type"] == "boolean":
        return texts["export.yes"] if value else texts["export.no"]
    if isinstance(value, float):
        # Spanish spreadsheets expect a decimal comma.
        return f"{value:g}".replace(".", ",")
    return str(value)


def module_csv(module, entries, texts):
    """CSV for one module: UTF-8 with BOM and ';' so Excel in Spanish opens it cleanly."""
    buffer = io.StringIO()
    buffer.write("﻿")
    writer = csv.writer(buffer, delimiter=CSV_DELIMITER, lineterminator="\r\n")
    header = [texts["export.id"], texts["export.ts"]] + [f["label"] for f in module["fields"]]
    if module["note"]:
        header.append(texts["export.note"])
    writer.writerow(header)
    for entry in entries:
        row = [entry["id"], entry["ts"].replace("T", " ")]
        row += [_format_value(f, entry["data"].get(f["id"]), texts) for f in module["fields"]]
        if module["note"]:
            row.append(entry["data"].get("note", ""))
        writer.writerow(row)
    return buffer.getvalue()


def full_json(modules, entries, options, favorites, schema_version):
    return {
        "exported_at": datetime.now().isoformat(timespec="seconds"),
        "schema_version": schema_version,
        "modules": list(modules.values()),
        "entries": entries,
        "options": options,
        "favorites": favorites,
    }

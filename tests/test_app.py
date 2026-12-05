import json
from datetime import date, timedelta

import pytest

from app import create_app
from app.analysis import food_vs_bowel, food_vs_symptoms
from app.backup import make_backup
from app.modules import ModuleError, validate_module


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("BACKUPS_ENABLED", "0")
    return create_app()


@pytest.fixture
def client(app):
    return app.test_client()


def post(client, **payload):
    return client.post("/api/entries", json=payload)


# ------------------------------------------------------------ modules

def test_builtin_modules_load(client):
    cfg = client.get("/api/config").get_json()
    assert [m["id"] for m in cfg["modules"]] == ["food", "bowel", "weight", "sleep", "journal"]
    assert cfg["module_errors"] == []
    food = cfg["modules"][0]
    tags = next(f for f in food["fields"] if f["id"] == "tags")
    assert "Lácteos" in tags["options"]


def test_user_module_added_and_invalid_reported(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("BACKUPS_ENABLED", "0")
    (tmp_path / "modules").mkdir()
    (tmp_path / "modules" / "water.json").write_text(json.dumps({
        "id": "water", "label": "Agua", "frequency": "daily",
        "fields": [{"id": "glasses", "type": "number", "label": "Vasos", "min": 0, "max": 30}],
        "chart": {"field": "glasses", "aggregate": "sum"},
    }))
    (tmp_path / "modules" / "broken.json").write_text("{ not json")
    cfg = create_app().test_client().get("/api/config").get_json()
    assert "water" in [m["id"] for m in cfg["modules"]]
    assert cfg["module_errors"][0]["file"] == "broken.json"


def test_validate_module_rejects_bad_field():
    with pytest.raises(ModuleError):
        validate_module({"id": "x", "label": "X", "fields": [{"id": "ts", "type": "text", "label": "T"}]})


# ------------------------------------------------------------ entries

def test_create_food_entry_and_validation(client):
    r = post(client, module="food", ts="2026-11-30T14:05",
             data={"description": " Pizza ", "tags": ["Gluten", "Lácteos", "Gluten"], "symptoms": [], "x": 1},
             note="cena tarde")
    assert r.status_code == 201
    entry = r.get_json()
    assert entry["data"] == {"description": "Pizza", "tags": ["Gluten", "Lácteos"], "note": "cena tarde"}

    r = post(client, module="food", ts="2026-11-30T14:05", data={"tags": ["Gluten"]})
    assert r.status_code == 400
    assert r.get_json()["fields"] == {"description": "required"}

    r = post(client, module="food", ts="30/11/2026", data={"description": "x"})
    assert r.get_json()["fields"] == {"ts": "invalid_format"}


def test_bowel_scale_and_number_rounding(client):
    assert post(client, module="bowel", ts="2026-11-30T09:00", data={"bristol": 8}).get_json()["fields"] == {
        "bristol": "out_of_range"}
    r = post(client, module="weight", ts="2026-11-30T08:00", data={"kg": "72,46"})
    assert r.get_json()["data"]["kg"] == 72.5


def test_weight_body_composition_is_optional(client):
    # An entry made before the new fields existed keeps working unchanged.
    old = post(client, module="weight", ts="2026-11-29T08:00", data={"kg": 72.4}).get_json()
    assert client.get(f"/api/entries/{old['id']}").get_json()["data"] == {"kg": 72.4}
    full = post(client, module="weight", ts="2026-11-30T08:00", data={
        "kg": 72.1, "bmi": 23.14, "body_fat": 21.3, "muscle": "54,2", "bmr": 1620.4, "visceral_fat": 7.5})
    assert full.status_code == 201
    assert full.get_json()["data"] == {"kg": 72.1, "bmi": 23.1, "body_fat": 21.3, "muscle": 54.2,
                                       "bmr": 1620, "visceral_fat": 7.5}
    bad = post(client, module="weight", ts="2026-11-30T09:00", data={"kg": 72, "body_fat": 90})
    assert bad.get_json()["fields"] == {"body_fat": "above_max"}
    csv = client.get("/api/export/weight.csv").get_data(as_text=True)
    assert "IMC;Grasa corporal;Masa muscular;Metabolismo basal;Grasa visceral" in csv


def test_daily_module_one_per_day(client):
    first = post(client, module="sleep", ts="2026-11-30", data={"hours": 7.5})
    assert first.status_code == 201
    again = post(client, module="sleep", ts="2026-11-30", data={"hours": 6})
    assert again.status_code == 409 and again.get_json()["id"] == first.get_json()["id"]
    bad = post(client, module="sleep", ts="2026-11-30T08:00", data={"hours": 6})
    assert bad.status_code == 400


def test_update_delete_and_list(client):
    eid = post(client, module="food", ts="2026-11-29T13:00", data={"description": "Lentejas"}).get_json()["id"]
    post(client, module="food", ts="2026-11-30T13:00", data={"description": "Arroz"})
    r = client.put(f"/api/entries/{eid}", json={"ts": "2026-11-29T13:30", "data": {"description": "Lentejas con chorizo"}})
    assert r.get_json()["data"]["description"] == "Lentejas con chorizo"
    listed = client.get("/api/entries?from=2026-11-29&to=2026-11-29").get_json()
    assert [e["id"] for e in listed["entries"]] == [eid]
    assert client.delete(f"/api/entries/{eid}").status_code == 200
    assert client.get(f"/api/entries/{eid}").status_code == 404


def test_recent_and_values(client):
    for i, d in enumerate(["Pizza", "Tostadas", "pizza", "Pizza"]):
        post(client, module="food", ts=f"2026-11-2{i}T10:00", data={"description": d, "tags": ["Gluten"]})
    recent = client.get("/api/recent?module=food&field=description").get_json()
    assert [r["value"] for r in recent] == ["Pizza", "Tostadas"]
    assert recent[0]["data"]["tags"] == ["Gluten"]
    assert client.get("/api/values?module=food&field=description").get_json()[0] == "Pizza"


# ------------------------------------------------------------ options and favorites

def test_option_rename_updates_entries(client):
    eid = post(client, module="food", ts="2026-11-30T10:00", data={"description": "Café con leche",
                                                                    "tags": ["Lácteos", "Café"]}).get_json()["id"]
    options = client.get("/api/options?module=food&field=tags").get_json()
    lacteos = next(o for o in options if o["value"] == "Lácteos")
    r = client.put(f"/api/options/{lacteos['id']}", json={"value": "Lácteos con lactosa", "active": False})
    assert r.status_code == 200 and r.get_json()["active"] == 0
    assert client.get(f"/api/entries/{eid}").get_json()["data"]["tags"] == ["Lácteos con lactosa", "Café"]
    cfg = client.get("/api/config").get_json()
    tags = next(f for f in cfg["modules"][0]["fields"] if f["id"] == "tags")
    assert "Lácteos con lactosa" not in tags["options"]
    created = client.post("/api/options", json={"module": "food", "field": "tags", "value": "FODMAP"})
    assert created.status_code == 201
    assert client.post("/api/options", json={"module": "bowel", "field": "bristol", "value": "x"}).status_code == 400


def test_favorites(client):
    r = client.post("/api/favorites", json={"module": "food", "name": "Desayuno",
                                             "data": {"description": "Tostadas", "tags": ["Gluten"]}})
    fav = r.get_json()
    assert r.status_code == 201
    client.post(f"/api/favorites/{fav['id']}/use")
    listed = client.get("/api/favorites?module=food").get_json()
    assert listed[0]["uses"] == 1
    assert client.post("/api/favorites", json={"module": "bowel", "name": "x", "data": {}}).status_code == 400


def test_disable_module(client):
    client.put("/api/settings/modules/journal", json={"enabled": False})
    cfg = client.get("/api/config").get_json()
    assert next(m for m in cfg["modules"] if m["id"] == "journal")["enabled"] is False


# ------------------------------------------------------------ analysis

def _entry(i, module, ts, **data):
    return {"id": i, "module": module, "ts": ts, "data": data}


def test_food_vs_bowel_windows_and_baseline():
    foods = [
        _entry(1, "food", "2026-11-01T13:00", tags=["Lácteos"]),
        _entry(2, "food", "2026-11-02T13:00", tags=["Lácteos", "Gluten"]),
        _entry(3, "food", "2026-11-03T13:00", tags=["Gluten"]),
    ]
    bowels = [
        _entry(10, "bowel", "2026-11-02T09:00", bristol=6, urgency=3),  # 20h after meal 1
        _entry(11, "bowel", "2026-11-03T09:00", bristol=7, urgency=2),  # 20h after meal 2, 44h after meal 1
        _entry(12, "bowel", "2026-11-04T20:00", bristol=4, urgency=0),  # 31h after meal 3
    ]
    result = food_vs_bowel(foods, bowels, "12-48")
    rows = {r["tag"]: r for r in result["rows"]}
    assert result["baseline"]["count"] == 3
    assert result["baseline"]["abnormal_pct"] == pytest.approx(66.7)
    assert rows["Lácteos"]["meals"] == 2 and rows["Lácteos"]["bowels"] == 2
    assert rows["Lácteos"]["bristol_avg"] == 6.5 and rows["Lácteos"]["abnormal_pct"] == 100
    assert rows["Gluten"]["bowels"] == 2 and rows["Gluten"]["abnormal_pct"] == 50
    assert result["rows"][0]["tag"] == "Lácteos"
    assert all(r["low_data"] for r in result["rows"])


def test_food_vs_symptoms():
    foods = [
        _entry(1, "food", "2026-11-01T13:00", tags=["Lácteos"], symptoms=["Gases"]),
        _entry(2, "food", "2026-11-02T13:00", tags=["Lácteos"], symptoms=["Gases", "Hinchazón"]),
        _entry(3, "food", "2026-11-03T13:00", tags=["Gluten"]),
        _entry(4, "food", "2026-11-04T13:00"),
    ]
    result = food_vs_symptoms(foods)
    assert result["baseline"]["with_symptoms_pct"] == 50
    lact = result["rows"][0]
    assert lact["tag"] == "Lácteos" and lact["with_symptoms_pct"] == 100 and lact["diff"] == 50
    assert lact["top_symptoms"][0] == {"symptom": "Gases", "count": 2}


def test_analysis_endpoints(client):
    today = date.today()
    for i in range(3):
        d = today - timedelta(days=i)
        post(client, module="food", ts=f"{d}T13:00", data={"description": "Pizza", "tags": ["Gluten"]})
        post(client, module="bowel", ts=f"{d}T09:00", data={"bristol": 4 + i})
        post(client, module="weight", ts=f"{d}T08:00", data={"kg": 70 + i})
        post(client, module="sleep", ts=f"{d}", data={"hours": 7})
    evo = client.get("/api/analysis/evolution?period=7").get_json()
    assert len(evo["days"]) == 7
    charts = [c for c in evo["charts"] if c["has_data"]]
    assert [c["label"] for c in charts] == ["Bristol medio diario", "Deposiciones por día", "Peso", "Horas de sueño"]
    weight = charts[2]
    assert weight["values"][-1] == 70 and weight["moving_average"][-1] == 71
    count = charts[1]
    assert count["values"][-3:] == [1, 1, 1] and count["values"][0] == 0
    fb = client.get("/api/analysis/food-bowel?period=30&window=12-48").get_json()
    assert fb["rows"][0]["tag"] == "Gluten" and fb["rows"][0]["bowels"] == 2
    assert client.get("/api/analysis/food-bowel?window=1-2").status_code == 400
    fs = client.get("/api/analysis/food-symptoms?period=0").get_json()
    assert fs["baseline"]["meals"] == 3


# ------------------------------------------------------------ export and backup

def test_csv_export(client):
    post(client, module="food", ts="2026-11-30T14:05", data={"description": "Pizza", "tags": ["Gluten", "Lácteos"]})
    post(client, module="weight", ts="2026-11-30T08:00", data={"kg": 72.5})
    text = client.get("/api/export/food.csv").get_data(as_text=True)
    assert text.startswith("﻿ID;Fecha;Toma;Descripción")
    assert '"Gluten; Lácteos"' in text and "2026-11-30 14:05" in text
    weight = client.get("/api/export/weight.csv").get_data(as_text=True)
    assert ";72,5;" in weight
    full = client.get("/api/export.json").get_json()
    assert len(full["entries"]) == 2 and full["schema_version"] == 1


def test_backup_rotation(app, tmp_path):
    backup_dir = tmp_path / "backups"
    start = date(2026, 11, 1)
    for i in range(16):
        make_backup(app.config["DB_PATH"], backup_dir, keep=14, today=start + timedelta(days=i))
    files = sorted(p.name for p in backup_dir.glob("*.db"))
    assert len(files) == 14 and files[0] == "health-2026-11-03.db"


def test_index_served(client):
    r = client.get("/")
    assert r.status_code == 200 and b"Health Tracker" in r.data
    assert client.get("/manifest.webmanifest").status_code == 200


# ------------------------------------------------------------ journal: several notes per day

def test_journal_allows_several_timed_notes_per_day(client):
    for ts in ("2026-12-05T09:15", "2026-12-05T21:40"):
        r = post(client, module="journal", ts=ts, data={"text": f"nota {ts}"})
        assert r.status_code == 201, r.get_json()
    assert post(client, module="journal", ts="2026-12-05", data={"text": "sin hora"}).status_code == 400
    listed = client.get("/api/entries?module=journal&from=2026-12-05&to=2026-12-05").get_json()["entries"]
    assert [e["ts"] for e in listed] == ["2026-12-05T21:40", "2026-12-05T09:15"]


def test_old_daily_journal_entries_get_a_time(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("BACKUPS_ENABLED", "0")
    create_app()  # creates the schema
    import sqlite3
    conn = sqlite3.connect(tmp_path / "health.db")
    rows = [
        # written the same day -> keeps the time it was written
        ("journal", "2026-11-30", '{"text": "día tranquilo"}', "2026-11-30T22:15:03", "2026-11-30T22:15:03"),
        # written a later day -> fallback time
        ("journal", "2026-11-29", '{"text": "olvidé anotarlo"}', "2026-11-30T08:00:00", "2026-11-30T08:00:00"),
        # daily modules keep their date-only timestamps
        ("sleep", "2026-11-30", '{"hours": 7}', "2026-11-30T08:00:00", "2026-11-30T08:00:00"),
    ]
    conn.executemany("INSERT INTO entries (module, ts, data, created_at, updated_at) VALUES (?, ?, ?, ?, ?)", rows)
    conn.commit()
    conn.close()

    client = create_app().test_client()
    entries = {e["data"].get("text", e["module"]): e for e in client.get("/api/entries").get_json()["entries"]}
    assert entries["día tranquilo"]["ts"] == "2026-11-30T22:15"
    assert entries["olvidé anotarlo"]["ts"] == "2026-11-29T12:00"
    assert entries["sleep"]["ts"] == "2026-11-30"
    backups = list((tmp_path / "backups").glob("pre-migration-*.db"))
    assert len(backups) == 1
    # The migrated entry can be edited and a second note added the same day.
    e = entries["día tranquilo"]
    assert client.put(f"/api/entries/{e['id']}", json={"ts": e["ts"], "data": {"text": "editado"}}).status_code == 200
    assert post(client, module="journal", ts="2026-11-30T23:00", data={"text": "otra"}).status_code == 201
    # Restarting does nothing more: no new backup.
    create_app()
    assert len(list((tmp_path / "backups").glob("pre-migration-*.db"))) == 1

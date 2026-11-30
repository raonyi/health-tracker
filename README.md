# Health tracker

A small self-hosted web app to log what you eat, your bowel movements, sleep,
weight and daily notes, and to look for relations between them. It runs as a
single Docker container on a Raspberry Pi and is meant for one person on the
home network. The UI is in Spanish; code and docs are in English.

## Features

- **Quick logging** from the phone browser: big buttons, time filled in
  automatically, favorites and recent meals for one-tap entries.
- **Built-in modules**: food (with tags and optional symptoms), bowel movements
  (Bristol scale), weight, sleep hours and a free-text daily journal.
- **Analysis**: food tags vs. bowel movements in the following 6–24 h, 12–48 h
  or 24–72 h; food tags vs. symptoms; daily evolution charts.
- **Your data**: one SQLite file, daily backups (last 14 kept), CSV and JSON export.
- **Extensible**: add a module by dropping a JSON file in `data/modules/`.

## Run it

Requirements: Docker with the Compose plugin.

```sh
git clone https://github.com/raonyi/health-tracker.git
cd health-tracker
docker compose up -d --build
```

Open `http://<raspberry-pi-ip>:8765` on your phone and use "Add to home screen"
for an app-like shortcut. The first build on a Raspberry Pi 3 takes a few minutes.

To change the port, edit `ports` in `docker-compose.yml` (`"<host port>:8000"`).

## Update

```sh
git pull
docker compose up -d --build
```

Updates never touch your data: everything lives in `./data`, outside the image.

## Data, backups and restore

```
data/
├── health.db          # the database
├── backups/           # health-YYYY-MM-DD.db, one per day, last 14 kept
└── modules/           # your own module definitions (optional)
```

To restore a backup:

```sh
docker compose stop
cp data/backups/health-2026-11-30.db data/health.db
rm -f data/health.db-wal data/health.db-shm
docker compose start
```

Exports (CSV per module, full JSON) are in the app under **Ajustes → Exportar**.
CSV files use `;` as separator, decimal commas and UTF-8 with BOM so they open
cleanly in a Spanish Excel or LibreOffice.

## Modules

Each module is a JSON file. Built-in ones live in `app/modules/`. Files in
`data/modules/` are loaded on start and **replace** a built-in module with the
same `id`, so you can customize one without touching the code:

```sh
cp app/modules/food.json data/modules/food.json
# edit data/modules/food.json, e.g. add a field
docker compose restart
```

Old entries keep working when you add fields; they simply don't have the new
value. Invalid files are skipped and listed under **Ajustes → Módulos con errores**.

Example:

```json
{
  "id": "weight",
  "label": "Peso",
  "icon": "⚖️",
  "frequency": "event",
  "order": 3,
  "fields": [
    {"id": "kg", "type": "number", "label": "Peso", "unit": "kg",
     "min": 30, "max": 250, "step": 0.1, "required": true},
    {"id": "condition", "type": "select", "label": "Condiciones",
     "options": ["En ayunas tras ir al baño", "Otro momento"]}
  ],
  "charts": [{"field": "kg", "aggregate": "last", "label": "Peso", "moving_average": 7}]
}
```

Module keys:

| Key | Meaning |
| --- | --- |
| `id` | Lowercase identifier (`[a-z][a-z0-9_]*`). Never change it once you have data. |
| `label`, `icon` | What the UI shows. |
| `frequency` | `event` (any number per day, with time) or `daily` (one per date). |
| `order` | Position on the home screen. |
| `note` | Adds an optional free-text note (default `true`). |
| `favorites` | Allows saving entries as favorites (default `false`). |
| `fields` | List of fields (below). |
| `charts` | Optional daily charts: `field`, `aggregate` (`avg`, `sum`, `count`, `last`, `min`, `max`), `label`, `type` (`line`/`bar`), `moving_average` (days). |

Field types:

| Type | Use | Options |
| --- | --- | --- |
| `text` | One line | `autocomplete` |
| `longtext` | Several lines | |
| `number` | Quantity | `min`, `max`, `step`, `unit`, `default` |
| `scale` | Buttons from `min` to `max` | `labels` (one per value) |
| `select` | Pick one | `options`, `editable`, `default`, `default_by_hour` |
| `multiselect` | Pick several (tags) | `options`, `editable` |
| `boolean` | Yes / no | |
| `datetime` | Extra date and time | |
| `computed` | Derived value | `formula` (`sum`, `hours_between`), `args` |

Every field also accepts `label` and `required`. With `"editable": true` the
options are managed from **Ajustes** (rename, hide, add) instead of the file.

The analyses rely on the built-in ids: module `food` with fields `tags` and
`symptoms`, and module `bowel` with fields `bristol` and `urgency`.

## Development

```sh
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
pytest
DATA_DIR=./data flask --app app:create_app run --debug
```

Layout:

```
app/
├── __init__.py      # app factory
├── api.py           # internal JSON routes used by the UI
├── analysis.py      # food/bowel/symptom analyses and daily series
├── modules.py       # module loading and validation
├── validation.py    # entry validation
├── export.py        # CSV and JSON export
├── backup.py        # daily SQLite backups
├── db.py            # schema and connections
├── modules/         # built-in module definitions
├── templates/       # index.html
└── static/          # app.js, app.css, i18n/es.json, vendored Chart.js
```

All UI texts are in `app/static/i18n/es.json`.

Chart.js 4.6.2 is vendored under `app/static/vendor/` (MIT license) so the app
works without internet access.

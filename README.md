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
- **Voice entry** (optional): send a sentence such as "cené pasta y peso 78,2"
  to `POST /api/voice` and an LLM turns it into entries.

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

## Voice entry (`POST /api/voice`)

Send a sentence in natural language (for example from a dictation shortcut on
your phone) and the app asks an LLM to turn it into entries:

- "me acabo de tomar un café" → a food entry now.
- "anoche dormí 6 horas y media" → today's sleep entry.
- "cené pasta y peso 78,2" → a food entry and a weight entry.

The LLM only fills in what the sentence says; the app adds the time and each
module's defaults, then validates every entry with the same rules as the web
form. **Either all entries are saved or none is.** The prompt and the JSON schema
are built from the enabled modules and their current options, so new or changed
modules work without touching the code.

### Configure it

```sh
cp env.example .env
nano .env                  # set LLM_API_KEY (and VOICE_TOKEN if you want one)
docker compose up -d       # recreates the container with the new settings
```

`.env` lives next to `docker-compose.yml` and is ignored by git. Without
`LLM_API_KEY` the endpoint answers `503` and the rest of the app works as usual.

| Variable | Default | Meaning |
| --- | --- | --- |
| `LLM_BASE_URL` | `https://api.eu.mistral.ai/v1` | Any OpenAI-compatible API. The default is Mistral's EU endpoint. |
| `LLM_API_KEY` | (empty) | Provider key. Empty disables voice entry. |
| `LLM_MODEL` | `mistral-small-latest` | Model name. |
| `LLM_TIMEOUT` | `20` | Seconds to wait for the LLM (max 25). |
| `VOICE_TOKEN` | (empty) | If set, requests must send it in `X-Voice-Token` (or `Authorization: Bearer …`). If empty, the endpoint is open like the rest of the app. |
| `APP_TIMEZONE` | `Europe/Madrid` | Used to resolve "now", "anoche", "hace una hora"… |

The app has no login, so without `VOICE_TOKEN` anyone on your network can use
your LLM credit through this endpoint.

### Try it

```sh
curl -s http://<raspberry-pi-ip>:8765/api/voice \
  -H 'Content-Type: application/json' \
  -H 'X-Voice-Token: <your token, if you set one>' \
  -d '{"text": "cené pasta y peso 78,2"}'
```

```json
{
  "entries": [
    {"id": 41, "module": "food", "ts": "2026-12-03T21:30", "data": {"meal": "Cena", "description": "pasta", "tags": ["Gluten"], "amount": "Normal", "place": "Casa"}, "...": "..."},
    {"id": 42, "module": "weight", "ts": "2026-12-03T22:49", "data": {"kg": 78.2, "condition": "En ayunas tras ir al baño"}, "...": "..."}
  ],
  "message": "Anotado: pasta (Cena) a las 21:30; peso: 78,2 kg a las 22:49"
}
```

A plain-text body (`Content-Type: text/plain`) is accepted too. Show `message`
on the phone: it is a short summary on success and a readable reason on error.

| Status | `error` | When |
| --- | --- | --- |
| 201 | | Entries saved. |
| 400 | `invalid_text` | Empty text or longer than 1000 characters. |
| 401 | `unauthorized` | `VOICE_TOKEN` is set and the request did not send it. |
| 409 | `exists` | A daily module (sleep, journal) already has an entry for that day. Nothing saved. |
| 422 | `not_understood` | Nothing to log in the sentence. |
| 422 | `invalid` | An entry failed validation (`problems` lists which). Nothing saved. |
| 502 | `llm_error`, `llm_bad_response` | Provider error or unusable answer. |
| 503 | `not_configured` | No `LLM_API_KEY`. |
| 504 | `llm_timeout` | The provider took longer than `LLM_TIMEOUT`. |

### Other providers

The client speaks the OpenAI chat completions API and asks for structured
output with `response_format: {"type": "json_schema", ..., "strict": true}`;
the answer is validated anyway. Change provider with `.env` only.

**Ollama** (on another computer of your network; a Raspberry Pi 3 is too small
to run a useful model). Ollama must listen on the network
(`OLLAMA_HOST=0.0.0.0`) and the model must be pulled (`ollama pull qwen2.5:7b`):

```sh
LLM_BASE_URL=http://192.168.1.50:11434/v1
LLM_API_KEY=ollama        # ignored by Ollama, but must not be empty
LLM_MODEL=qwen2.5:7b
LLM_TIMEOUT=25
```

**Anthropic** offers an OpenAI-compatible endpoint
(`LLM_BASE_URL=https://api.anthropic.com/v1/`), but its support for
`response_format` is limited, so check a few sentences before relying on it.

### Module hints

A module can carry a `"hint"` that is passed to the LLM. The built-in sleep
module uses it to say that a night belongs to the day you wake up:

```json
"hint": "La fecha es el día en que te levantas: «anoche dormí 7 horas» se anota en la fecha de hoy."
```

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
value. If you change a module from `daily` to `event`, its old date-only entries
get a time on the next start (the time they were written when that was the same
day, 12:00 otherwise), after a one-off copy of the database is saved as
`data/backups/pre-migration-*.db`. Invalid files are skipped and listed under **Ajustes → Módulos con errores**.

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
| `hint` | Optional extra instruction for voice entry. |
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
├── voice.py         # POST /api/voice: prompt, schema and saving
├── llm.py           # OpenAI-compatible LLM client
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

"""Health tracker: a small self-hosted web app to log food, bowel movements,
sleep, weight and daily notes, and look for relations between them."""

import json
import logging
import os
from pathlib import Path

from flask import Flask, render_template

from . import db
from .backup import make_pre_migration_backup, start_backup_thread
from .llm import LLMClient
from .modules import add_time_to_dateless_events, count_dateless_events, load_modules, seed_options

VERSION = "1.0.0"
APP_DIR = Path(__file__).resolve().parent


def create_app(config=None):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    app = Flask(__name__, static_folder="static", template_folder="templates")

    data_dir = Path(os.environ.get("DATA_DIR", APP_DIR.parent / "data"))
    app.config.update(
        VERSION=VERSION,
        DATA_DIR=str(data_dir),
        DB_PATH=str(data_dir / "health.db"),
        USER_MODULES_DIR=str(data_dir / "modules"),
        BACKUP_DIR=str(data_dir / "backups"),
        BACKUP_KEEP=int(os.environ.get("BACKUP_KEEP", 14)),
        BACKUPS_ENABLED=os.environ.get("BACKUPS_ENABLED", "1") == "1",
        JSON_AS_ASCII=False,
        APP_TIMEZONE=os.environ.get("APP_TIMEZONE") or "Europe/Madrid",
        # Voice entry (POST /api/voice). Empty values count as unset.
        VOICE_TOKEN=os.environ.get("VOICE_TOKEN") or None,
        LLM_CLIENT=LLMClient.from_settings(
            base_url=os.environ.get("LLM_BASE_URL"),
            api_key=os.environ.get("LLM_API_KEY"),
            model=os.environ.get("LLM_MODEL"),
            timeout=os.environ.get("LLM_TIMEOUT"),
        ),
    )
    if config:
        app.config.update(config)
    app.json.ensure_ascii = False

    Path(app.config["DATA_DIR"]).mkdir(parents=True, exist_ok=True)
    Path(app.config["USER_MODULES_DIR"]).mkdir(parents=True, exist_ok=True)

    with open(APP_DIR / "static" / "i18n" / "es.json", encoding="utf-8") as fh:
        app.config["TEXTS"] = json.load(fh)

    modules, errors = load_modules(APP_DIR / "modules", app.config["USER_MODULES_DIR"])
    app.config["MODULES"] = modules
    app.config["MODULE_ERRORS"] = errors

    db.init_db(app.config["DB_PATH"])
    conn = db.connect(app.config["DB_PATH"])
    try:
        seed_options(conn, modules)
        if count_dateless_events(conn, modules):
            # Keep an untouched copy before changing stored timestamps.
            make_pre_migration_backup(app.config["DB_PATH"], app.config["BACKUP_DIR"])
            add_time_to_dateless_events(conn, modules)
    finally:
        conn.close()

    app.teardown_appcontext(db.close_db)

    from .api import bp as api_bp
    from .voice import bp as voice_bp
    app.register_blueprint(api_bp)
    app.register_blueprint(voice_bp)
    if app.config["LLM_CLIENT"]:
        client = app.config["LLM_CLIENT"]
        logging.getLogger(__name__).info("Voice entry enabled: %s at %s", client.model, client.base_url)

    @app.get("/")
    def index():
        return render_template("index.html", version=VERSION)

    @app.get("/manifest.webmanifest")
    def manifest():
        return app.send_static_file("manifest.webmanifest"), 200, {"Content-Type": "application/manifest+json"}

    if app.config["BACKUPS_ENABLED"]:
        start_backup_thread(app.config["DB_PATH"], app.config["BACKUP_DIR"], app.config["BACKUP_KEEP"])

    return app

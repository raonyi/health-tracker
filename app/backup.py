"""Daily hot copies of the SQLite database."""

import logging
import sqlite3
import threading
import time
from datetime import date, datetime
from pathlib import Path

log = logging.getLogger(__name__)

PREFIX = "health-"
CHECK_INTERVAL_SECONDS = 3600


def make_backup(db_path, backup_dir, keep=14, today=None):
    """Create today's backup if missing and prune old ones. Returns the backup path."""
    today = today or date.today()
    backup_dir = Path(backup_dir)
    backup_dir.mkdir(parents=True, exist_ok=True)
    target = backup_dir / f"{PREFIX}{today.isoformat()}.db"
    if not target.exists():
        tmp = target.with_suffix(".db.tmp")
        src = sqlite3.connect(db_path)
        dst = sqlite3.connect(tmp)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
        tmp.replace(target)
        log.info("Backup written to %s", target)
    backups = sorted(backup_dir.glob(f"{PREFIX}*.db"))
    for old in backups[:-keep] if keep > 0 else []:
        old.unlink(missing_ok=True)
    return target


def start_backup_thread(db_path, backup_dir, keep=14):
    """Back up on start and then check every hour (one file per day)."""
    def loop():
        while True:
            try:
                make_backup(db_path, backup_dir, keep)
            except Exception:  # keep the thread alive whatever happens
                log.exception("Backup failed")
            time.sleep(CHECK_INTERVAL_SECONDS)

    thread = threading.Thread(target=loop, name="backup", daemon=True)
    thread.start()
    return thread


def make_pre_migration_backup(db_path, backup_dir):
    """One-off copy taken before a data migration. Never pruned by the daily rotation."""
    backup_dir = Path(backup_dir)
    backup_dir.mkdir(parents=True, exist_ok=True)
    target = backup_dir / f"pre-migration-{datetime.now():%Y-%m-%d-%H%M%S}.db"
    src = sqlite3.connect(db_path)
    dst = sqlite3.connect(target)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    log.info("Pre-migration backup written to %s", target)
    return target

"""SQLite helpers. Run `python -m tailorbird.db` to create the database."""

import logging
import re
import sqlite3
from datetime import datetime
from pathlib import Path

from tailorbird.config import DATA_DIR
from tailorbird import targets

DEFAULT_DB_PATH = DATA_DIR / "tailorbird.db"
SCHEMA_PATH = Path(__file__).with_name("schema.sql")
SCHEMA_VERSION = 1
KEEP_BACKUPS = 14

log = logging.getLogger(__name__)


def backup_dir(db_path: Path | str = DEFAULT_DB_PATH) -> Path:
    return Path(db_path).parent / "backups"


def backup_db(reason: str, db_path: Path | str = DEFAULT_DB_PATH, keep: int = KEEP_BACKUPS) -> Path | None:
    """Copy the database to data/backups/ (a consistent copy, even mid-write) and keep only the newest `keep`.
    Returns the backup path, or None when there is no database yet."""
    db_path = Path(db_path)
    if not db_path.exists() or db_path.stat().st_size == 0:
        return None
    out_dir = backup_dir(db_path)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = targets.now().strftime("%Y%m%d-%H%M%S-%f")
    out = out_dir / f"{db_path.stem}_{stamp}_{re.sub(r'[^a-z0-9]+', '-', reason.lower()).strip('-')}.db"
    src, dst = sqlite3.connect(db_path), sqlite3.connect(out)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    for old in sorted(out_dir.glob(f"{db_path.stem}_*.db"))[:-keep]:
        old.unlink()
    log.info("Database backup: %s", out)
    return out


def connect(db_path: Path | str = DEFAULT_DB_PATH) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(db_path: Path | str = DEFAULT_DB_PATH) -> sqlite3.Connection:
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = connect(db_path)
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    has_jobs = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='jobs'").fetchone()
    if has_jobs and version > SCHEMA_VERSION:
        raise RuntimeError(f"Database schema v{version} is newer than this code (v{SCHEMA_VERSION}).")
    conn.executescript(SCHEMA_PATH.read_text())
    conn.commit()
    return conn


if __name__ == "__main__":
    init_db().close()
    print(f"Database ready at {DEFAULT_DB_PATH}")

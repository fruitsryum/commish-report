"""A copy of the database before each publish, so a bad week can be undone. Only the last few are kept."""

from __future__ import annotations

import logging
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

log = logging.getLogger(__name__)


def backup_database(db_path: Path, *, keep: int = 7, stamp: str | None = None) -> Path:
    """Copy `db_path` into a sibling `backups` folder using SQLite's own backup API (safe under WAL),
    then prune to the newest `keep` copies. Returns the new copy's path."""
    folder = db_path.parent / "backups"
    folder.mkdir(parents=True, exist_ok=True)
    stamp = stamp or datetime.now(UTC).strftime("%Y-%m-%dT%H-%M-%S")
    target = folder / f"{db_path.stem}-{stamp}.db"
    src, dst = sqlite3.connect(db_path), sqlite3.connect(target)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    copies = sorted(folder.glob(f"{db_path.stem}-*.db"))
    for old in copies[:-keep] if keep > 0 else []:
        old.unlink(missing_ok=True)
    log.info("database backed up to %s (%d kept)", target.name, min(len(copies), keep))
    return target

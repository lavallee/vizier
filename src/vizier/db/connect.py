"""SQLite connection helper. Applies schema on first open."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from urllib.parse import quote

from ..storage import db_path
from .schema import SCHEMA_SQL, SCHEMA_VERSION

# Resolved once at import, as it always has been. `storage.db_path()` is the
# live accessor; this constant stays because callers (and tests) reference it.
DB_PATH = db_path()


def connect(path: Path | None = None) -> sqlite3.Connection:
    """Open (or create) the vizier corpus DB. Applies schema idempotently."""
    target = path or DB_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target))
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        _ensure_schema(conn)
    except BaseException:
        conn.close()
        raise
    return conn


def _open_readonly(target: Path, *, immutable: bool = False) -> sqlite3.Connection:
    query = "mode=ro&immutable=1" if immutable else "mode=ro"
    uri = f"file:{quote(str(target), safe='/')}?{query}"
    conn = sqlite3.connect(uri, uri=True)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only = ON")
        conn.execute("PRAGMA foreign_keys = ON")
        # Force SQLite to read the schema header now so WAL-on-readonly-dir
        # errors surface here (triggering the immutable=1 fallback) and corrupt
        # DBs fail before returning a connection handle.
        conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
    except BaseException:
        conn.close()
        raise
    return conn


def connect_readonly(path: Path | None = None) -> sqlite3.Connection:
    """Open an existing corpus DB read-only without applying schema or writes.

    Tries `mode=ro` with `PRAGMA query_only = ON` first, then falls back to
    `mode=ro&immutable=1` on `sqlite3.OperationalError` (for example, a
    WAL-mode DB on a read-only directory or filesystem where SQLite cannot
    create `-shm` sidecar files).
    """
    target = (path or DB_PATH).expanduser().resolve()
    try:
        return _open_readonly(target, immutable=False)
    except sqlite3.OperationalError:
        if not target.is_file():
            raise
        return _open_readonly(target, immutable=True)


def _ensure_schema(conn: sqlite3.Connection) -> None:
    cur = conn.cursor()
    cur.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
    cur.execute("SELECT value FROM meta WHERE key='schema_version'")
    row = cur.fetchone()
    if row and int(row[0]) == SCHEMA_VERSION:
        return
    cur.executescript(SCHEMA_SQL)
    cur.execute(
        "INSERT OR REPLACE INTO meta (key, value) VALUES ('schema_version', ?)",
        (str(SCHEMA_VERSION),),
    )
    conn.commit()

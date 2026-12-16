"""Regression tests for read-only corpus DB safety and connection hygiene.

Covers WAL-mode `.vizier.db` files sitting in read-only directories (`0o555`)
with read-only file permissions (`0o444`), stale read-only indexes degrading
cleanly, `PRAGMA query_only = ON` enforcement, and zero leaked
`sqlite3.Connection` handles when opening corrupt DB files.
"""

from __future__ import annotations

import gc
import importlib
import os
import sqlite3
import warnings
from pathlib import Path

import pytest

from vizier import preflight
from vizier.analyze import forms as F
from vizier.analyze import guidance as G
from vizier.db import build as B
from vizier.db import query as Q

_SKIP_ROOT = pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0,
    reason="root bypasses POSIX read-only directory/file permissions",
)


def _point_db(monkeypatch: pytest.MonkeyPatch, db: Path) -> None:
    connect_mod = importlib.import_module("vizier.db.connect")
    monkeypatch.setenv("VIZIER_DB_PATH", str(db))
    monkeypatch.setenv("VIZIER_AUTO_PRIVATE", "0")
    monkeypatch.setattr(connect_mod, "DB_PATH", db)
    monkeypatch.setattr(Q, "DB_PATH", db)
    monkeypatch.setattr(Q, "_auto_build_attempted", False)


def _build_wal_corpus_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    ro_dir = tmp_path / "ro_corpus"
    ro_dir.mkdir()
    db = ro_dir / ".vizier.db"
    _point_db(monkeypatch, db)
    B.populate(embed=False)

    conn = sqlite3.connect(db)
    try:
        journal_mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
    finally:
        conn.close()
    assert str(journal_mode).lower() == "wal"
    return ro_dir, db


@_SKIP_ROOT
def test_readonly_wal_db_supports_doctor_recommend_guide_and_search(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ro_dir, db = _build_wal_corpus_db(tmp_path, monkeypatch)

    os.chmod(db, 0o444)
    os.chmod(ro_dir, 0o555)
    try:
        monkeypatch.setattr(Q, "_auto_build_attempted", False)
        report = preflight.doctor()
        assert report.ok, report.problems
        assert report.problems == []
        assert report.items > 0

        monkeypatch.setattr(Q, "_auto_build_attempted", False)
        hits = Q.search("stacked bar", k=5, include_extensions=False)
        assert hits, "search() returned empty results on read-only DB"
        assert any(h.key == "chart-forms/stacked-bar" for h in hits)

        monkeypatch.setattr(Q, "_auto_build_attempted", False)
        rec = F.recommend_form("part to whole over time", n_series=4, k=3)
        form_ids = [f["id"] for f in rec["forms"]]
        assert form_ids, "recommend_form() returned no forms on read-only DB"
        assert "stacked-bar" in form_ids or "stacked-area" in form_ids

        monkeypatch.setattr(Q, "_auto_build_attempted", False)
        guide = G.implementation_guide(
            "part to whole over time",
            n_series=4,
            k_forms=3,
            k_prior=0,
        )
        guide_form_ids = [f["id"] for f in guide["forms"]]
        assert guide_form_ids, "implementation_guide() returned no forms on read-only DB"
        assert "stacked-bar" in guide_form_ids or "stacked-area" in guide_form_ids

        # No WAL/SHM sidecar files could or should have been created.
        assert not (ro_dir / ".vizier.db-shm").exists()
    finally:
        os.chmod(ro_dir, 0o755)
        os.chmod(db, 0o644)


@_SKIP_ROOT
def test_stale_readonly_wal_db_degrades_to_existing_index(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ro_dir, db = _build_wal_corpus_db(tmp_path, monkeypatch)

    # Mark the index stale so ensure_index() wants to refresh it.
    conn = sqlite3.connect(db)
    try:
        conn.execute(
            "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
            (B.BUILD_VERSION_KEY, "0.0.1-stale"),
        )
        conn.commit()
    finally:
        conn.close()

    os.chmod(db, 0o444)
    os.chmod(ro_dir, 0o555)
    try:
        monkeypatch.setattr(Q, "_auto_build_attempted", False)
        hits = Q.search("stacked bar", k=3, include_extensions=False)
        assert hits
        assert any(h.key == "chart-forms/stacked-bar" for h in hits)

        rec = F.recommend_form("part to whole over time", n_series=4, k=3)
        assert rec["forms"]
    finally:
        os.chmod(ro_dir, 0o755)
        os.chmod(db, 0o644)


@_SKIP_ROOT
def test_connect_readonly_enforces_query_only_and_immutable_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connect_mod = importlib.import_module("vizier.db.connect")
    ro_dir, db = _build_wal_corpus_db(tmp_path, monkeypatch)

    # Writable directory: mode=ro + PRAGMA query_only = ON
    conn = connect_mod.connect_readonly(db)
    try:
        assert conn.execute("PRAGMA query_only").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM items").fetchone()[0] > 0
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("CREATE TABLE should_fail (x INT)")
    finally:
        conn.close()

    # Read-only directory + file: falls back to mode=ro&immutable=1
    os.chmod(db, 0o444)
    os.chmod(ro_dir, 0o555)
    try:
        conn = connect_mod.connect_readonly(db)
        try:
            assert conn.execute("PRAGMA query_only").fetchone()[0] == 1
            assert conn.execute("SELECT COUNT(*) FROM items").fetchone()[0] > 0
            with pytest.raises(sqlite3.OperationalError):
                conn.execute("CREATE TABLE should_fail (x INT)")
        finally:
            conn.close()
    finally:
        os.chmod(ro_dir, 0o755)
        os.chmod(db, 0o644)


def test_corrupt_db_raises_without_leaking_connection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connect_mod = importlib.import_module("vizier.db.connect")
    corrupt = tmp_path / "corrupt.db"
    corrupt.write_bytes(b"not a valid sqlite3 database file" * 16)

    opened: list[sqlite3.Connection] = []
    real_connect = sqlite3.connect

    def tracking_connect(*args, **kwargs):
        conn = real_connect(*args, **kwargs)
        opened.append(conn)
        return conn

    monkeypatch.setattr(connect_mod.sqlite3, "connect", tracking_connect)

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", ResourceWarning)

        with pytest.raises(sqlite3.DatabaseError):
            connect_mod.connect_readonly(corrupt)

        with pytest.raises(sqlite3.DatabaseError):
            connect_mod.connect(corrupt)

        assert opened, "expected sqlite3.connect to be called"
        for conn in opened:
            with pytest.raises(sqlite3.ProgrammingError, match="closed"):
                conn.execute("SELECT 1")

        opened.clear()
        gc.collect()

    resource_warnings = [w for w in caught if issubclass(w.category, ResourceWarning)]
    assert resource_warnings == [], f"leaked sqlite3 connections: {resource_warnings}"

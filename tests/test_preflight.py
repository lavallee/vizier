"""Preflight checks for the key-bearing paths.

The contract these lock in: a missing extra or a missing key produces a
message naming the command that fixes it, and never a traceback. The
computable core stays reachable either way.
"""

from __future__ import annotations

import pytest

from vizier import preflight


def _no_keys(monkeypatch):
    monkeypatch.setattr(preflight, "_env_loaded", True)  # don't read a real .env
    for name, _ in preflight.PROVIDER_KEYS:
        monkeypatch.delenv(name, raising=False)


def test_missing_critique_extra_names_the_install_command(monkeypatch):
    monkeypatch.setattr(preflight, "has_module", lambda name: name != "somm")
    with pytest.raises(preflight.CritiqueUnavailable) as exc:
        preflight.require_critique()
    assert "datavizier[critique]" in str(exc.value)


def test_missing_provider_key_names_the_keys_it_accepts(monkeypatch):
    monkeypatch.setattr(preflight, "has_module", lambda name: True)
    _no_keys(monkeypatch)
    with pytest.raises(preflight.CritiqueUnavailable) as exc:
        preflight.require_critique()
    message = str(exc.value)
    assert "GEMINI_API_KEY" in message
    assert ".env" in message


def test_vision_backend_key_is_checked_separately(monkeypatch):
    """A text key alone isn't enough — something has to read the image."""
    monkeypatch.setattr(preflight, "has_module", lambda name: True)
    _no_keys(monkeypatch)
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    with pytest.raises(preflight.CritiqueUnavailable) as exc:
        preflight.require_critique(vision_backend="minimax_mcp")
    assert "MINIMAX_API_KEY" in str(exc.value)


def test_local_vision_backend_needs_no_key(monkeypatch):
    monkeypatch.setattr(preflight, "has_module", lambda name: True)
    _no_keys(monkeypatch)
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    preflight.require_critique(vision_backend="ollama")


def test_doctor_reports_a_healthy_core_install():
    r = preflight.doctor()
    assert r.items > 0, "the repo corpus index should be populated"
    assert r.problems == []
    assert r.ok


def test_doctor_flags_an_empty_index(monkeypatch, tmp_path):
    """The failure mode that made a fresh pip install useless."""
    from vizier.db import query as Q

    monkeypatch.setattr(Q, "stats", lambda **_: {"items": 0, "embeddings": 0})
    r = preflight.doctor()
    assert not r.ok
    assert any("vizier db build" in p for p in r.problems)


def test_doctor_never_creates_missing_db(monkeypatch, tmp_path):
    """`vizier doctor` is strictly read-only and must not auto-build a missing DB."""
    import importlib

    from vizier.db import query as Q

    connect_mod = importlib.import_module("vizier.db.connect")
    missing = tmp_path / "does-not-exist" / ".vizier.db"
    monkeypatch.setenv("VIZIER_DB_PATH", str(missing))
    monkeypatch.setattr(connect_mod, "DB_PATH", missing)
    monkeypatch.setattr(Q, "DB_PATH", missing)
    monkeypatch.setattr(Q, "_auto_build_attempted", False)

    def _forbid_rw(*args, **kwargs):
        raise AssertionError("doctor() must not open a read-write DB connection")

    monkeypatch.setattr(Q, "connect", _forbid_rw)

    r = preflight.doctor()
    assert not r.ok
    assert not missing.exists()
    assert any("vizier db build" in p for p in r.problems)


def test_doctor_reads_readonly_corpus_db_without_writing(monkeypatch, tmp_path):
    """`vizier doctor` succeeds on a read-only WAL DB without attempting writes."""
    import importlib
    import os

    if hasattr(os, "geteuid") and os.geteuid() == 0:
        pytest.skip("root bypasses POSIX read-only directory/file permissions")

    from vizier.db import build as B
    from vizier.db import query as Q

    connect_mod = importlib.import_module("vizier.db.connect")
    ro_dir = tmp_path / "ro_corpus"
    ro_dir.mkdir()
    db = ro_dir / ".vizier.db"
    monkeypatch.setenv("VIZIER_DB_PATH", str(db))
    monkeypatch.setenv("VIZIER_AUTO_PRIVATE", "0")
    monkeypatch.setattr(connect_mod, "DB_PATH", db)
    monkeypatch.setattr(Q, "DB_PATH", db)
    B.populate(embed=False)

    def _forbid_rw(*args, **kwargs):
        raise AssertionError("doctor() must not open a read-write DB connection")

    monkeypatch.setattr(Q, "connect", _forbid_rw)
    monkeypatch.setattr(Q, "_auto_build_attempted", False)

    os.chmod(db, 0o444)
    os.chmod(ro_dir, 0o555)
    try:
        r = preflight.doctor()
        assert r.ok, r.problems
        assert r.items > 0
        assert r.problems == []
    finally:
        os.chmod(ro_dir, 0o755)
        os.chmod(db, 0o644)

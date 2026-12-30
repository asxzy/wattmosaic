"""Focused tests for migration 38 (drop redundant residual index, dev.50)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from wattmosaic_engine.storage.database import Database
from wattmosaic_engine.storage.migrations import LATEST_VERSION, apply_migrations
from wattmosaic_engine.storage.migrations.v038_drop_redundant_residual_index import (
    INDEX,
    MIGRATION,
    TIERS,
)


def _indexes(conn: sqlite3.Connection) -> set[str]:
    return {
        str(row[0])
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index' "
            "AND tbl_name='reader_residual_series'"
        )
    }


def test_v038_declares_version_and_tiers() -> None:
    assert LATEST_VERSION >= 38
    assert MIGRATION.version == 38
    assert MIGRATION.name == "v038_drop_redundant_residual_index"
    assert TIERS == {}
    assert INDEX == "idx_reader_residual_at"


def test_v038_drops_duplicate_index_and_keeps_pk_and_time_index(tmp_path: Path) -> None:
    db = Database(tmp_path / "v38.db")
    try:
        conn = db._conn
        assert "idx_reader_residual_at" not in _indexes(conn)
        # The useful indexes remain: the PK auto-index and migration 34's
        # (at, reader_id) index used by residual_history/retention.
        assert "sqlite_autoindex_reader_residual_series_1" in _indexes(conn)
        assert "idx_reader_residual_series_at" in _indexes(conn)
        # Re-applying is a no-op and no row is touched.
        conn.execute(
            "INSERT INTO reader_residual_series(reader_id, at, residual_w, "
            "topology_version_id, basis) VALUES('r1','2026-01-01T00:00:00+00:00',1.5,'t1','unknown')"
        )
        conn.commit()
        MIGRATION.apply(conn)  # noqa: SLF001
        assert conn.execute("SELECT COUNT(*) FROM reader_residual_series").fetchone()[0] == 1
        assert apply_migrations(conn) == LATEST_VERSION
    finally:
        db.close()


def test_v038_drops_index_when_present(tmp_path: Path) -> None:
    conn = sqlite3.connect(tmp_path / "v38-old.db")
    try:
        conn.execute(
            "CREATE TABLE reader_residual_series(reader_id TEXT NOT NULL, at TEXT NOT NULL, "
            "PRIMARY KEY(reader_id, at))"
        )
        conn.execute(
            "CREATE INDEX idx_reader_residual_at ON reader_residual_series(reader_id, at)"
        )
        conn.execute(
            "CREATE INDEX idx_reader_residual_series_at ON reader_residual_series(at, reader_id)"
        )
        assert "idx_reader_residual_at" in _indexes(conn)
        MIGRATION.apply(conn)  # noqa: SLF001
        assert "idx_reader_residual_at" not in _indexes(conn)
        assert "idx_reader_residual_series_at" in _indexes(conn)
        # Idempotent second run.
        MIGRATION.apply(conn)  # noqa: SLF001
        assert "idx_reader_residual_at" not in _indexes(conn)
    finally:
        conn.close()


def test_v038_keeps_useful_query_plans(tmp_path: Path) -> None:
    """Per-reader series/latest use the PK auto-index; history uses the at index."""
    conn = sqlite3.connect(tmp_path / "v38-plan.db")
    try:
        conn.execute(
            "CREATE TABLE reader_residual_series(reader_id TEXT NOT NULL, at TEXT NOT NULL, "
            "residual_w REAL, PRIMARY KEY(reader_id, at))"
        )
        conn.execute(
            "CREATE INDEX idx_reader_residual_at ON reader_residual_series(reader_id, at)"
        )
        conn.execute(
            "CREATE INDEX idx_reader_residual_series_at ON reader_residual_series(at, reader_id)"
        )
        MIGRATION.apply(conn)  # noqa: SLF001
        series_plan = " ".join(
            str(r[3])
            for r in conn.execute(
                "EXPLAIN QUERY PLAN SELECT * FROM reader_residual_series "
                "WHERE reader_id = 'r1' AND at >= 'a' AND at <= 'b' ORDER BY at ASC"
            )
        )
        latest_plan = " ".join(
            str(r[3])
            for r in conn.execute(
                "EXPLAIN QUERY PLAN SELECT * FROM reader_residual_series "
                "WHERE reader_id = 'r1' ORDER BY at DESC LIMIT 1"
            )
        )
        history_plan = " ".join(
            str(r[3])
            for r in conn.execute(
                "EXPLAIN QUERY PLAN SELECT * FROM reader_residual_series "
                "WHERE at >= 'a' ORDER BY at DESC, reader_id LIMIT 5000"
            )
        )
        assert "sqlite_autoindex_reader_residual_series_1" in series_plan
        assert "sqlite_autoindex_reader_residual_series_1" in latest_plan
        assert "idx_reader_residual_series_at" in history_plan
    finally:
        conn.close()


def test_v038_no_op_without_table() -> None:
    conn = sqlite3.connect(":memory:")
    try:
        MIGRATION.apply(conn)  # noqa: SLF001
        assert _indexes(conn) == set()
    finally:
        conn.close()

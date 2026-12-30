"""Focused tests for migration 37 (``idx_cell_versions_cell_id``, dev.49)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from wattmosaic_engine.storage.database import Database
from wattmosaic_engine.storage.migrations import (
    LATEST_VERSION,
    MIGRATIONS,
    apply_migrations,
)
from wattmosaic_engine.storage.migrations.v037_matrix_cell_versions_cell_index import (
    INDEX,
    MIGRATION,
    TIERS,
)


def test_migration_is_discovered_and_index_only() -> None:
    assert LATEST_VERSION == 37
    assert MIGRATION.version == 37
    assert TIERS == {}
    assert "idx_cell_versions_cell_id" in INDEX


def test_v037_adds_index_idempotently(tmp_path: Path) -> None:
    conn = sqlite3.connect(tmp_path / "v37.db")
    conn.row_factory = sqlite3.Row
    try:
        for migration in MIGRATIONS:
            if migration.version > 36:
                break
            for statement in migration.statements:
                conn.execute(statement)
            if migration.apply is not None:
                migration.apply(conn)
        conn.execute("PRAGMA user_version = 36")
        conn.commit()
        before = {
            str(row[0])
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index' "
                "AND tbl_name='matrix_cell_versions'"
            )
        }
        assert "idx_cell_versions_cell_id" not in before

        assert apply_migrations(conn) == LATEST_VERSION == 37
        after = {
            str(row[0])
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index' "
                "AND tbl_name='matrix_cell_versions'"
            )
        }
        assert "idx_cell_versions_cell_id" in after
        assert {"idx_cell_versions_cell", "idx_cell_versions_version"} <= after
        MIGRATION.apply(conn)  # noqa: SLF001 - idempotent
        assert after == {
            str(row[0])
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index' "
                "AND tbl_name='matrix_cell_versions'"
            )
        }
    finally:
        conn.close()


def test_v037_no_op_without_table() -> None:
    conn = sqlite3.connect(":memory:")
    try:
        MIGRATION.apply(conn)  # noqa: SLF001
        assert (
            conn.execute(
                "SELECT name FROM sqlite_master WHERE name='idx_cell_versions_cell_id'"
            ).fetchone()
            is None
        )
    finally:
        conn.close()


def test_fresh_database_has_index(tmp_path: Path) -> None:
    db = Database(tmp_path / "fresh.db")
    try:
        assert db.schema_version == LATEST_VERSION == 37
        assert db._conn.execute(  # noqa: SLF001
            "SELECT name FROM sqlite_master WHERE type='index' "
            "AND name='idx_cell_versions_cell_id'"
        ).fetchone() is not None
    finally:
        db.close()

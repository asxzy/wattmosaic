"""Focused tests for migration 34 (derived retention indexes).

The derived-retention pass scanned ``event_groups``, ``event_inference_records``
and the candidate timestamp columns without usable indexes, holding the writer
lock for 20-30 s every minute on a real database.  v034 adds five indexes; the
migration is DDL-only, so it must be idempotent, add no row and leave any
pre-existing table alone if a table is absent.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from wattmosaic_engine.storage.migrations import (
    LATEST_VERSION,
    MIGRATIONS,
    apply_migrations,
)
from wattmosaic_engine.storage.migrations.v034_derived_retention_indexes import (
    INDEX_NAMES,
    MIGRATION,
    TIERS,
)

_PRE_V034 = 32


def _db_at_v32(path: Path) -> sqlite3.Connection:
    """A real database at schema v32, before v034 adds the indexes."""
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    for migration in MIGRATIONS:
        if migration.version > _PRE_V034:
            break
        for statement in migration.statements:
            conn.execute(statement)
        if migration.apply is not None:
            migration.apply(conn)
    conn.execute(f"PRAGMA user_version = {_PRE_V034}")
    conn.commit()
    return conn


def _indexes(conn: sqlite3.Connection) -> set[str]:
    return {
        str(row[0])
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name IN "
            "('event_groups','event_inference_records','inference_snapshots',"
            "'ha_events_v3','reader_residual_series')"
        )
    }


def test_v034_declares_version_and_tiers() -> None:
    assert MIGRATION.version == 34
    assert MIGRATION.name == "v034_derived_retention_indexes"
    assert TIERS == {}
    assert LATEST_VERSION >= 34
    assert len(INDEX_NAMES) == 5


def test_v034_adds_the_derived_retention_indexes_idempotently(tmp_path: Path) -> None:
    conn = _db_at_v32(tmp_path / "v034.db")
    try:
        before = _indexes(conn)
        assert not set(INDEX_NAMES) & before

        assert apply_migrations(conn) == LATEST_VERSION
        after = _indexes(conn)
        assert set(INDEX_NAMES) <= after
        # Pre-existing indexes on these tables survive.
        assert {
            "idx_event_groups_opened",
            "idx_event_groups_status",
            "idx_event_records_created",
            "idx_inference_snapshots_time",
            "idx_ha_events_v3_entity_time",
        } <= after
        # Migration 38 later drops the redundant (reader_id, at) duplicate of
        # the primary-key auto-index.
        assert "idx_reader_residual_at" not in after
        assert "idx_reader_residual_series_at" in after

        # A second application is a no-op (IF NOT EXISTS).
        assert apply_migrations(conn) == LATEST_VERSION
        assert _indexes(conn) == after

        # Direct re-run of the apply hook is idempotent too.
        MIGRATION.apply(conn)  # noqa: SLF001
        assert _indexes(conn) == after
    finally:
        conn.close()


def test_v034_leaves_rows_untouched(tmp_path: Path) -> None:
    conn = _db_at_v32(tmp_path / "v034-rows.db")
    try:
        conn.execute(
            "INSERT INTO event_groups(group_id, revision, status, opened_at, versions_json) "
            "VALUES('grp-live', 1, 'detected', '2026-01-01T00:00:00+00:00', '{}')"
        )
        conn.commit()
        before = [tuple(r) for r in conn.execute("SELECT * FROM event_groups")]
        MIGRATION.apply(conn)  # noqa: SLF001
        after = [tuple(r) for r in conn.execute("SELECT * FROM event_groups")]
        assert after == before
    finally:
        conn.close()


def test_v034_is_a_no_op_without_the_tables() -> None:
    conn = sqlite3.connect(":memory:")
    try:
        MIGRATION.apply(conn)  # noqa: SLF001
        assert _indexes(conn) == set()
    finally:
        conn.close()

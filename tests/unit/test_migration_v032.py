"""Focused tests for migration 32 (observed-at indexes on ``ct_samples``).

``ct_samples`` had indexes on ``received_at`` and ``(ct_id, received_at)`` only.
The Debug trace view's sample read orders by ``observed_at DESC, sequence DESC``
and supports one reader plus an observed-at window, so every call re-sorted the
whole capture horizon.  v032 adds two indexes; the migration is DDL-only, so it
must be idempotent, add no row and leave any pre-existing table alone if the
table is absent.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from wattmosaic_engine.storage.migrations import (
    LATEST_VERSION,
    MIGRATIONS,
    apply_migrations,
)
from wattmosaic_engine.storage.migrations.v032_sample_time_indexes import (
    INDEXES,
    MIGRATION,
    TIERS,
)

_PRE_V032 = 31


def _db_at_v31(path: Path) -> sqlite3.Connection:
    """A real database at schema v31, before v032 adds the indexes."""
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    for migration in MIGRATIONS:
        if migration.version > _PRE_V032:
            break
        for statement in migration.statements:
            conn.execute(statement)
        if migration.apply is not None:
            migration.apply(conn)
    conn.execute(f"PRAGMA user_version = {_PRE_V032}")
    conn.commit()
    return conn


def _indexes(conn: sqlite3.Connection) -> set[str]:
    return {
        str(row[0])
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='ct_samples'"
        )
    }


def test_v032_declares_version_and_tiers() -> None:
    assert MIGRATION.version == 32
    assert MIGRATION.name == "v032_sample_time_indexes"
    assert TIERS == {}
    assert LATEST_VERSION >= 32
    assert len(INDEXES) == 2


def test_v032_adds_the_observed_at_indexes_idempotently(tmp_path: Path) -> None:
    conn = _db_at_v31(tmp_path / "v032.db")
    try:
        before = _indexes(conn)
        assert "idx_ct_samples_observed" not in before
        assert "idx_ct_samples_ct_observed" not in before

        assert apply_migrations(conn) == LATEST_VERSION
        after = _indexes(conn)
        assert {"idx_ct_samples_observed", "idx_ct_samples_ct_observed"} <= after
        # The pre-existing indexes survive.
        assert {"idx_ct_samples_time", "idx_ct_samples_ct_time"} <= after

        # A second application is a no-op (IF NOT EXISTS).
        assert apply_migrations(conn) == LATEST_VERSION
        assert _indexes(conn) == after

        # Direct re-run of the apply hook is idempotent too.
        MIGRATION.apply(conn)  # noqa: SLF001
        assert _indexes(conn) == after
    finally:
        conn.close()


def test_v032_leaves_rows_untouched(tmp_path: Path) -> None:
    conn = _db_at_v31(tmp_path / "v032-rows.db")
    try:
        conn.execute(
            "INSERT INTO ct_samples(ct_id, entity_id, value_w, raw_value, unit, "
            "state_timestamp, received_at, quality, observed_at) "
            "VALUES('ct_a', 'sensor.ct_a', 12.5, 12.5, 'W', ?, ?, 'good', ?)",
            (
                "2026-01-01T00:00:00+00:00",
                "2026-01-01T00:00:01+00:00",
                "2026-01-01T00:00:00+00:00",
            ),
        )
        conn.commit()
        before = conn.execute("SELECT * FROM ct_samples").fetchall()
        MIGRATION.apply(conn)  # noqa: SLF001
        after = conn.execute("SELECT * FROM ct_samples").fetchall()
        assert [tuple(r) for r in after] == [tuple(r) for r in before]
    finally:
        conn.close()


def test_v032_is_a_no_op_without_the_table() -> None:
    conn = sqlite3.connect(":memory:")
    try:
        MIGRATION.apply(conn)  # noqa: SLF001
        assert _indexes(conn) == set()
    finally:
        conn.close()

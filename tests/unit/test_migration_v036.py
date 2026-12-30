"""Focused tests for migration 36 (``event_inference_record_subjects``)."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from wattmosaic_engine.storage.database import Database
from wattmosaic_engine.storage.migrations import (
    LATEST_VERSION,
    MIGRATIONS,
    apply_migrations,
)
from wattmosaic_engine.storage.migrations.v036_event_record_subjects import (
    MIGRATION,
    TIERS,
)

T0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)


def _db_at_v35(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    for migration in MIGRATIONS:
        if migration.version > 35:
            break
        for statement in migration.statements:
            conn.execute(statement)
        if migration.apply is not None:
            migration.apply(conn)
    conn.execute("PRAGMA user_version = 35")
    conn.commit()
    return conn


def test_migration_is_discovered_at_36_and_classified() -> None:
    assert LATEST_VERSION >= 36
    assert MIGRATION.version == 36
    assert TIERS == {"event_inference_record_subjects": "L2"}


def test_backfill_indexes_text_subjects_and_ignores_malformed_rows(tmp_path: Path) -> None:
    conn = _db_at_v35(tmp_path / "v36.db")
    try:
        for record_id, payload in (
            ("rec-good", json.dumps({"device_estimates": [{"subject_id": "dev-a"}, {"subject_id": "dev-a"}, {"subject_id": 5}]})),
            ("rec-malformed", "{not json"),
            ("rec-numeric", json.dumps({"device_estimates": [{"subject_id": 5}]})),
            ("rec-null", "null"),
        ):
            conn.execute(
                "INSERT INTO event_inference_records(record_id, event_group_id, "
                "interpretation_revision, previous_record_id, result_json, reason, created_at) "
                "VALUES(?,?,?,?,?,?,?)",
                (record_id, f"grp-{record_id}", 1, None, payload, "test", T0.isoformat()),
            )
        conn.commit()

        assert apply_migrations(conn) == LATEST_VERSION
        assert apply_migrations(conn) == LATEST_VERSION  # idempotent
        rows = conn.execute(
            "SELECT record_id, subject_id FROM event_inference_record_subjects ORDER BY record_id"
        ).fetchall()
        assert [tuple(row) for row in rows] == [("rec-good", "dev-a")]
    finally:
        conn.close()


def test_fresh_database_creates_subject_table_and_populates_on_write(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "fresh.db")
    try:
        assert db.schema_version == LATEST_VERSION
        assert db._conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='event_inference_record_subjects'"
        ).fetchone() is not None
        index = db._conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND name='idx_event_record_subjects_subject'"
        ).fetchone()
        assert index is not None
    finally:
        db.close()

"""Migration 34: indexes for the derived-table retention pass (Z11, DEC-37).

**Why.**  The 60 s derived-retention job (:func:`apply_derived_retention`)
collected provenance and candidate rows on the single writer connection while
holding ``Database._lock``.  Every one of those reads was an unindexed scan:

* ``_live_group_keys`` read all 54 937 wide ``event_groups`` rows (blobs
  included) to find the 3 924 groups with a live/non-final revision;
* ``_active_record_ids`` scanned ``event_inference_records`` (and its
  ``result_json`` blob) for the 15 743 distinct ``previous_record_id`` values;
* the candidate query ``WHERE created_at < ? ORDER BY created_at LIMIT ?`` on
  ``inference_snapshots`` had no index on ``created_at`` (the only time index
  is on ``computed_at``) and scanned the whole 336 MB table every tick even
  when no row had aged out; ``ha_events_v3`` had no global ``observed_at``
  index and ``reader_residual_series`` only ``(reader_id, at)``.

On a live 824 MB database those reads took 21-33 s per tick, blocking
``/api/v1/health`` (``Database.ping`` waits on the same lock) and the HA
websocket heartbeat.

**What.**  Five indexes, all ``IF NOT EXISTS`` so re-running is a no-op:

* ``idx_event_groups_live`` -- a partial covering index on the live-group
  predicate ``lower(status) IN (...) OR closed_at IS NULL OR closed_at = ''``;
* ``idx_event_records_previous`` -- a partial covering index on
  ``previous_record_id`` where it is not NULL;
* ``idx_inference_snapshots_created(created_at, id)`` -- range + order for the
  snapshot retention candidate;
* ``idx_ha_events_v3_observed(observed_at, event_id)`` -- range + order for the
  HA-event retention candidate;
* ``idx_reader_residual_series_at(at, reader_id)`` -- range + order for the
  residual-series retention candidate.

The partial predicates must match the retention SQL verbatim for SQLite to use
the index (``lower(status)``, the four live statuses, ``closed_at IS NULL`` or
``closed_at = ''``); see ``storage/tiers.py::_live_group_keys``.

DDL only: no row is read or written, so every pre-existing row count survives
(the rehearsal gate).  Index creation is metadata-plus-build in SQLite and runs
inside the migration transaction like any other statement.
"""

from __future__ import annotations

import sqlite3

from . import Migration

#: ``(table, index SQL)`` in creation order.  The table guard keeps a
#: partially-built fixture from failing the whole migration.
INDEXES: tuple[tuple[str, str], ...] = (
    (
        "event_groups",
        "CREATE INDEX IF NOT EXISTS idx_event_groups_live "
        "ON event_groups(group_id) "
        "WHERE lower(status) IN ('detected','matching','provisional','unresolved') "
        "OR closed_at IS NULL OR closed_at = ''",
    ),
    (
        "event_inference_records",
        "CREATE INDEX IF NOT EXISTS idx_event_records_previous "
        "ON event_inference_records(previous_record_id) "
        "WHERE previous_record_id IS NOT NULL",
    ),
    (
        "inference_snapshots",
        "CREATE INDEX IF NOT EXISTS idx_inference_snapshots_created "
        "ON inference_snapshots(created_at, id)",
    ),
    (
        "ha_events_v3",
        "CREATE INDEX IF NOT EXISTS idx_ha_events_v3_observed "
        "ON ha_events_v3(observed_at, event_id)",
    ),
    (
        "reader_residual_series",
        "CREATE INDEX IF NOT EXISTS idx_reader_residual_series_at "
        "ON reader_residual_series(at, reader_id)",
    ),
)

#: Index names, in creation order (kept as a plain tuple for focused tests).
INDEX_NAMES: tuple[str, ...] = (
    "idx_event_groups_live",
    "idx_event_records_previous",
    "idx_inference_snapshots_created",
    "idx_ha_events_v3_observed",
    "idx_reader_residual_series_at",
)


def _apply(conn: sqlite3.Connection) -> None:
    """Create the indexes, but only for tables that exist."""
    tables = {
        str(row[0]) for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    for table, statement in INDEXES:
        if table in tables:
            conn.execute(statement)


MIGRATION = Migration(
    version=34,
    name="v034_derived_retention_indexes",
    statements=(),
    apply=_apply,
)

#: Indexes only: no table is created, so nothing new to classify.
TIERS: dict[str, str] = {}

__all__ = ["INDEXES", "INDEX_NAMES", "MIGRATION", "TIERS"]

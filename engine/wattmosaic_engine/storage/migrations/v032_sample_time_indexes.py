"""Migration 32: observed-at indexes on ``ct_samples`` (Debug trace read).

**Why.**  ``ct_samples`` was created (schema v1) with indexes on ``received_at``
and ``(ct_id, received_at)`` only; the ``observed_at`` column arrived later
(migration 16) and never got one.  The Debug view's sample read
(:meth:`SamplesRepository.readings_window`) is ordered by
``observed_at DESC, sequence DESC``, so every call was a full table scan plus a
temporary B-tree sort: on an install with raw capture on (ADR-0042) that is the
whole capture horizon re-sorted to return at most 500 rows.  ``readings_between``
and ``recent_readings`` seek ``(ct_id, received_at)`` and then filter
``observed_at`` row by row, so they paid the same scan for a bounded window.

**What.**  Two indexes, both ``IF NOT EXISTS`` so re-running is a no-op:

* ``idx_ct_samples_observed(observed_at, sequence)`` -- answers the
  all-reader, no-window read by walking the index backwards and stopping at
  ``LIMIT`` (no sort, no scan of the horizon).
* ``idx_ct_samples_ct_observed(ct_id, observed_at, sequence)`` -- answers one
  reader's window: equality on ``ct_id`` plus the ``observed_at`` range, already
  in the requested order.

``sequence`` is in the key because it is the order's second term; ``id`` is not,
because a row's ``id`` is unique and appending it to the index would cost a write
per sample for one tie-break that only matters inside a single ``observed_at``
instant.

DDL only: no row is read or written, so every pre-existing row count survives
(rehearsal gate).  Index creation is metadata-plus-build in SQLite and runs
inside the migration transaction like any other statement.  The capture write
path pays one extra index per sample, which is the deliberate trade: raw capture
is off by default and, when it is on, it is a debug capture whose reads are the
reason it exists.
"""

from __future__ import annotations

import sqlite3

from . import Migration

#: The indexes this migration creates, in creation order.
INDEXES: tuple[str, ...] = (
    "CREATE INDEX IF NOT EXISTS idx_ct_samples_observed "
    "ON ct_samples(observed_at, sequence)",
    "CREATE INDEX IF NOT EXISTS idx_ct_samples_ct_observed "
    "ON ct_samples(ct_id, observed_at, sequence)",
)


def _apply(conn: sqlite3.Connection) -> None:
    """Create the indexes, but only when the table exists.

    ``ct_samples`` is a v1 table, so it is always present on a migrated
    database; the guard keeps a partially-built fixture (or a database whose
    capture table was dropped by hand) from failing the whole migration.
    """
    tables = {
        str(row[0]) for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    if "ct_samples" not in tables:
        return
    for statement in INDEXES:
        conn.execute(statement)


MIGRATION = Migration(
    version=32,
    name="v032_sample_time_indexes",
    statements=(),
    apply=_apply,
)

#: Indexes only: no table is created, so nothing new to classify.
TIERS: dict[str, str] = {}

__all__ = ["INDEXES", "MIGRATION", "TIERS"]

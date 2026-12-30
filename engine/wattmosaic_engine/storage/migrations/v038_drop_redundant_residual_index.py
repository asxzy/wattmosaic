"""Migration 38: drop the redundant residual-series index (dev.50).

**Why.**  ``reader_residual_series`` has ``PRIMARY KEY (reader_id, at)``, so
SQLite already maintains the unique auto-index
``sqlite_autoindex_reader_residual_series_1`` on exactly ``(reader_id, at)``.
Migration 19 *also* created ``idx_reader_residual_at`` on ``(reader_id, at)``:
an identical B-tree that every residual insert updates and that reads never
choose over the PK auto-index.  On the live database it is 61 MB of pure write
amplification (and the table is written on every publication).

**What.**  Drop ``idx_reader_residual_at`` when the table and index exist.  The
needed time-ordered index ``idx_reader_residual_series_at(at, reader_id)`` from
migration 34 is kept; the per-reader queries (``series``, ``latest``) and the
retention candidate all use their own indexes, and ``series``/``latest`` are
covered by the primary-key auto-index.  DDL only: no table is rebuilt and no
``VACUUM`` is run, so re-running is a no-op and no row is touched.
"""

from __future__ import annotations

import sqlite3

from . import Migration

TABLE = "reader_residual_series"
INDEX = "idx_reader_residual_at"


def _apply(conn: sqlite3.Connection) -> None:
    tables = {
        str(row[0])
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    if TABLE not in tables:
        return
    indexes = {
        str(row[0])
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name = ?",
            (TABLE,),
        )
    }
    if INDEX in indexes:
        conn.execute(f"DROP INDEX IF EXISTS {INDEX}")


MIGRATION = Migration(
    version=38,
    name="v038_drop_redundant_residual_index",
    statements=(),
    apply=_apply,
    # DDL only: dropping an index cannot lose data or rows, so upgrading does
    # not copy a multi-GB database for a rollback point that is mere DDL.
    requires_backup=False,
)

#: Index only: no table is created, so nothing new to classify.
TIERS: dict[str, str] = {}

__all__ = ["INDEX", "MIGRATION", "TABLE", "TIERS"]

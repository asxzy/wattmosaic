"""Migration 37: an append-order index for per-cell history reads (dev.49).

**Why.**  ``GET /matrix/cells/{row}/{reader}`` read and decoded the whole
append-only ``matrix_cell_versions`` history of one cell (8k+ rows) to keep the
newest 50 and to count/scan status contradictions.  ``idx_cell_versions_cell``
is ``(row_kind, row_id, reader_id, valid_from)``, which cannot serve a newest-
first append-order tail or a contradiction count without reading the full
history of the cell.

**What.**  One index, ``IF NOT EXISTS`` so re-running is a no-op:
``idx_cell_versions_cell_id`` on
``(row_kind, row_id, reader_id, cell_version_id)``.  It serves the bounded
tail (``ORDER BY cell_version_id DESC LIMIT N``), the full count (covered
index), and narrows the contradiction scan/count to the cell's own rows.
Index only: no table is created or altered and no data is rewritten; a
database without the index still works, it is simply slower.
"""

from __future__ import annotations

import sqlite3

from . import Migration

INDEX = (
    "CREATE INDEX IF NOT EXISTS idx_cell_versions_cell_id "
    "ON matrix_cell_versions(row_kind, row_id, reader_id, cell_version_id)"
)


def _apply(conn: sqlite3.Connection) -> None:
    tables = {
        str(row[0])
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    if "matrix_cell_versions" in tables:
        conn.execute(INDEX)


MIGRATION = Migration(
    version=37,
    name="v037_matrix_cell_versions_cell_index",
    statements=(),
    apply=_apply,
)

#: Index only: no table is created, so nothing new to classify.
TIERS: dict[str, str] = {}

__all__ = ["INDEX", "MIGRATION", "TIERS"]

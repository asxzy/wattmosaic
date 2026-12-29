"""Migration 36: indexed subject lookup for ``event_inference_records``.

**Why.**  ``device_records_from_v3`` found one device's interpretation chain by
running a JSON1 predicate over the whole ``event_inference_records`` table
through ``idx_event_records_created``.  On the live 86k-row / 2.9 GB table a
subject with no matching row scanned every row (~3.5 s) and ``/devices`` did
that once per placed subject on the asyncio loop, blocking ``/health``.

**What.**  A narrow join table ``event_inference_record_subjects(record_id,
subject_id, created_at)`` -- one row per text ``subject_id`` in the record's
``device_estimates`` array -- with the primary key ``(record_id, subject_id)``
and an index ``idx_event_record_subjects_subject(subject_id, created_at DESC)``.
The migration creates the table, indexes and backfills existing records idempotently
with ``INSERT OR IGNORE``, guarding malformed JSON with ``json_valid`` /
``json_type`` exactly as the read predicate did (numeric subject ids never
match).  New rows are maintained by ``EvidenceRepository.put_record`` and pruned
with their parent record in :func:`apply_derived_retention`.
"""

from __future__ import annotations

import sqlite3

from . import Migration

_TABLES: tuple[str, ...] = (
    "event_inference_record_subjects",
)

CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS event_inference_record_subjects (
    record_id TEXT NOT NULL,
    subject_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (record_id, subject_id)
)
"""

CREATE_INDEX = (
    "CREATE INDEX IF NOT EXISTS idx_event_record_subjects_subject "
    "ON event_inference_record_subjects(subject_id, created_at DESC)"
)

BACKFILL = """
INSERT OR IGNORE INTO event_inference_record_subjects(record_id, subject_id, created_at)
SELECT r.record_id, json_extract(de.value, '$.subject_id'), r.created_at
FROM event_inference_records r,
     json_each(r.result_json, '$.device_estimates') de
WHERE json_valid(r.result_json)
  AND json_type(r.result_json) = 'object'
  AND json_type(r.result_json, '$.device_estimates') = 'array'
  AND de.type = 'object'
  AND json_type(de.value, '$.subject_id') = 'text'
  AND json_extract(de.value, '$.subject_id') <> ''
"""


def _apply(conn: sqlite3.Connection) -> None:
    tables = {
        str(row[0])
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    if "event_inference_records" not in tables:
        return
    conn.execute(CREATE_TABLE)
    conn.execute(CREATE_INDEX)
    try:
        conn.execute("SELECT json_valid('{}')").fetchone()
    except sqlite3.OperationalError:
        return
    try:
        conn.execute(BACKFILL)
    except sqlite3.OperationalError:
        # Malformed rows inside a large table can abort one statement; the
        # JSON guards above already exclude them, so a failure here means the
        # bundled SQLite lacks JSON1 and the read path falls back.
        return


MIGRATION = Migration(
    version=36,
    name="v036_event_record_subjects",
    statements=(),
    apply=_apply,
)

#: One row per (record, text subject id); derived from the immutable record, so
#: it lives in the same L2 evidence tier and is pruned with its parent.
TIERS: dict[str, str] = {
    table: "L2" for table in _TABLES
}

__all__ = ["MIGRATION", "TIERS"]

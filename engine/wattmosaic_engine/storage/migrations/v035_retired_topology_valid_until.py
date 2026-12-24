"""Migration 35: close RETIRED topology edges stored without ``valid_until``.

**Why.**  :class:`TopologyEdgeV3` requires every RETIRED edge to carry the end
of its validity interval (``contracts/topology.py::_retired_edges_carry_an_end``).
The T5 ledger's declared-pair/declared-alias stage in
``electrical/topology_inference.py::_settle`` moved an inferred CONTAINS edge to
REJECTED or RETIRED with only ``lifecycle`` in the update, so the row was
persisted with ``valid_until IS NULL``.  Seven such RETIRED rows existed on the
live install (``declared_by='inference'``), and rebuilding the contract on read
made ``GET /api/v1/topology/v3`` answer HTTP 400 for the whole install.

**What.**  Data-only, append-only (no row inserted or deleted, no other column
touched): every ``lifecycle='retired'`` row whose ``valid_until`` is NULL is
closed at the latest evidence timestamp (``last_support_at`` /
``last_conflict_at``) strictly after its ``valid_from``, or at
``valid_from + 1 us`` when no evidence timestamp is strictly later.  Both
timestamps come from the stored record; nothing is invented.  Already-closed
RETIRED rows and every non-RETIRED lifecycle (CANDIDATE, PROVISIONAL,
STRUCTURAL, CONFLICTED, REJECTED) are untouched.  Re-running is a no-op because
the predicate requires ``valid_until IS NULL``, and a partial fixture without
the table or columns is a no-op.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from datetime import UTC, datetime, timedelta
from typing import Any

from . import Migration

_LOGGER = logging.getLogger(__name__)

_MIN_INTERVAL = timedelta(microseconds=1)


def _parse(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _iso(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat()


def _evidence_times(evidence_json: Any) -> list[datetime]:
    if isinstance(evidence_json, str):
        try:
            payload = json.loads(evidence_json or "{}")
        except (TypeError, ValueError):
            return []
    elif isinstance(evidence_json, dict):
        payload = evidence_json
    else:
        return []
    if not isinstance(payload, dict):
        return []
    stamps: list[datetime] = []
    for key in ("last_support_at", "last_conflict_at"):
        raw = payload.get(key)
        if raw is None:
            continue
        try:
            stamps.append(_parse(raw))
        except (TypeError, ValueError):
            continue
    return stamps


def _closing_time(evidence_json: Any, valid_from: Any) -> datetime:
    start = _parse(valid_from)
    later = [stamp for stamp in _evidence_times(evidence_json) if stamp > start]
    return max(later) if later else start + _MIN_INTERVAL


def _apply(conn: sqlite3.Connection) -> None:
    tables = {
        str(row[0])
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    if "topology_edges" not in tables:
        return
    columns = {
        str(row[1]) for row in conn.execute("PRAGMA table_info(topology_edges)").fetchall()
    }
    if not {"edge_id", "lifecycle", "evidence_json", "valid_from", "valid_until"} <= columns:
        return
    rows = conn.execute(
        "SELECT edge_id, evidence_json, valid_from FROM topology_edges "
        "WHERE lower(lifecycle) = 'retired' AND valid_until IS NULL"
    ).fetchall()
    closed = 0
    for edge_id, evidence_json, valid_from in rows:
        try:
            stamp = _closing_time(evidence_json, valid_from)
        except (TypeError, ValueError):
            # A row with an unparseable valid_from cannot be closed honestly;
            # a tolerant edge reader still refuses to let it take the API down.
            continue
        conn.execute(
            "UPDATE topology_edges SET valid_until = ? "
            "WHERE edge_id = ? AND lower(lifecycle) = 'retired' AND valid_until IS NULL",
            (_iso(stamp), edge_id),
        )
        closed += 1
    if closed:
        _LOGGER.info(
            "migration v035 closed %d RETIRED topology edges without valid_until",
            closed,
        )


MIGRATION = Migration(
    version=35,
    name="v035_retired_topology_valid_until",
    statements=(),
    apply=_apply,
)

#: Data-only: no table is created, so nothing new to classify.
TIERS: dict[str, str] = {}

__all__ = ["MIGRATION", "TIERS"]

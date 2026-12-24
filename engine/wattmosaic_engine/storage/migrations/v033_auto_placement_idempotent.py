"""Migration 33: heal auto-placement and discovery-link state from non-idempotent applies.

**Why.**  Before discovery apply was idempotent (ADR-0049), every
``POST /api/v1/discover/placements`` with ``apply=true``:

* proposed a new mapping version referencing the new auto edges but dropped the
  previous run's ``auto_placement`` edges only from the version's id list,
  leaving those edge rows in force (``valid_until IS NULL``) -- live installs
  accumulated 13 orphan in-force auto edges, and three subjects ended up with
  two in-force edges (one subject whose user-confirmed edge coexisted with the
  auto candidate, and two subjects with an old and a new auto edge);
* inserted ``load_state`` discovery links with a fresh ``valid_from`` on every
  run, producing duplicate open links for the same
  ``(entity_id, target_kind, target_id, role)`` (12 pairs live);
* used ``INSERT OR REPLACE`` for mapping edges, rewriting the canonical row in
  place.

The validator (:func:`tools/dev/repair_live_attribution.validate`) rejects all
three states, so the engine's own structural checks fail on an otherwise healthy
database.  Startup repair (this migration) heals those rows without requiring
the operator to run the repair tool.

**What.**  Data-only, ``UPDATE``-only, and append-only (no row is inserted into
or deleted from any pre-existing table; the active mapping version, its digest
and all historical versions are untouched):

1. **Retire orphan auto edges** -- in-force ``auto_placement`` edges not listed
   in the active mapping version's ``mapping_edge_ids_json``.  Removed from the
   active edge set by the old apply code, they are no longer current.
2. **Retire auto edges that duplicate another in-force edge for the same
   subject** -- a non-auto (user/inference) edge wins, and between two auto
   edges the one in the active version (and, within one version, the newest
   ``valid_from``) wins.
3. **Close duplicate open discovery links** -- among open
   ``declared_by='discovery'`` ``load_state`` device links sharing
   ``(entity_id, target_kind, target_id, role)``, keep the newest ``valid_from``
   and close the older rows at the newer row's ``valid_from`` (clamped strictly
   past their own ``valid_from``).  Non-discovery links and discovery
   ``power_measurement`` links are never touched.

Every retired mapping edge gets ``lifecycle='retired'`` and a ``valid_until``
clamped strictly after its ``valid_from``; every closed link keeps its role and
owner.  The counts of changed rows are logged at INFO; nothing is written to
``engine_state`` or any audit table (the rehearsal gate requires pre-existing
row counts to survive).  Re-running is a no-op because every predicate requires
``valid_until IS NULL`` / an in-force lifecycle.  A partial fixture without the
tables is a no-op.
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


def _tables(conn: sqlite3.Connection) -> set[str]:
    return {
        str(row[0])
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }


def _parse(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _iso(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat()


def _retire_edges(conn: sqlite3.Connection) -> tuple[int, int]:
    """Retire orphan and duplicate in-force auto edges.  Returns (orphans, duplicates)."""
    try:
        row = conn.execute(
            "SELECT mapping_edge_ids_json FROM mapping_versions WHERE status='active' "
            "ORDER BY number DESC LIMIT 1"
        ).fetchone()
    except sqlite3.Error:
        row = None
    try:
        active_ids = {
            str(item) for item in json.loads((row[0] if row is not None else "[]") or "[]")
        }
    except (TypeError, ValueError):
        active_ids = set()

    columns = {
        str(item[1]) for item in conn.execute("PRAGMA table_info(mapping_edges)").fetchall()
    }
    if not {"mapping_edge_id", "subject_kind", "subject_id", "valid_from"} <= columns:
        return (0, 0)
    rows = [
        dict(item)
        for item in conn.execute(
            "SELECT mapping_edge_id, subject_kind, subject_id, endpoint_id, lifecycle, "
            "declared_by, valid_from, valid_until FROM mapping_edges "
            "WHERE valid_until IS NULL AND declared_by='auto_placement' "
            "AND lifecycle NOT IN ('rejected', 'retired')"
        ).fetchall()
    ]
    if not rows:
        return (0, 0)

    # 1. Orphans: not referenced by the active mapping version.
    orphans = [item for item in rows if str(item["mapping_edge_id"]) not in active_ids]
    orphan_ids = {str(item["mapping_edge_id"]) for item in orphans}

    # 2. Duplicates per subject.  Prefer any non-auto in-force edge; else prefer
    # an edge present in the active version; else the newest valid_from.
    auto_by_subject: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for item in rows:
        if str(item["mapping_edge_id"]) in orphan_ids:
            continue
        auto_by_subject.setdefault(
            (str(item["subject_kind"]), str(item["subject_id"])), []
        ).append(item)
    duplicates: list[tuple[dict[str, Any], datetime | None]] = []
    for (subject_kind, subject_id), group in auto_by_subject.items():
        non_auto = conn.execute(
            "SELECT valid_from FROM mapping_edges WHERE subject_kind=? AND subject_id=? "
            "AND valid_until IS NULL AND lifecycle NOT IN ('rejected', 'retired') "
            "AND declared_by != 'auto_placement' ORDER BY valid_from DESC LIMIT 1",
            (subject_kind, subject_id),
        ).fetchone()
        if len(group) <= 1 and non_auto is None:
            continue
        if non_auto is not None:
            # A user/inference declaration wins: every auto edge for the subject
            # is the losing duplicate, superseded when the declaration began.
            winner_start = _parse(non_auto[0]) if non_auto[0] is not None else None
            duplicates.extend((item, winner_start) for item in group)
            continue
        ranked = sorted(
            group,
            key=lambda item: (
                str(item["mapping_edge_id"]) in active_ids,
                _parse(item["valid_from"]),
                str(item["mapping_edge_id"]),
            ),
            reverse=True,
        )
        winner_start = _parse(ranked[0]["valid_from"])
        duplicates.extend((item, winner_start) for item in ranked[1:])

    for item in [*orphans, *duplicates]:
        edge, winner_start = item if isinstance(item, tuple) else (item, None)
        start = _parse(edge["valid_from"])
        reference = winner_start if winner_start is not None else start
        stamp = max(reference, start + _MIN_INTERVAL)
        conn.execute(
            "UPDATE mapping_edges SET lifecycle='retired', valid_until=? "
            "WHERE mapping_edge_id=? AND valid_until IS NULL",
            (_iso(stamp), str(edge["mapping_edge_id"])),
        )
    return (len(orphans), len(duplicates))


def _close_duplicate_links(conn: sqlite3.Connection) -> int:
    """Close older duplicate open discovery load_state links.  Returns count."""
    columns = {
        str(item[1]) for item in conn.execute("PRAGMA table_info(ha_entity_links)").fetchall()
    }
    required = {
        "entity_id",
        "target_kind",
        "target_id",
        "role",
        "valid_from",
        "valid_until",
        "declared_by",
    }
    if not required <= columns:
        return 0
    rows = [
        dict(item)
        for item in conn.execute(
            "SELECT entity_id, target_kind, target_id, role, valid_from, valid_until, "
            "declared_by FROM ha_entity_links WHERE valid_until IS NULL "
            "AND declared_by='discovery' AND role='load_state' AND target_kind='device' "
            "ORDER BY entity_id, target_kind, target_id, valid_from"
        ).fetchall()
    ]
    groups: dict[tuple[str, str, str, str], list[dict[str, Any]]] = {}
    for item in rows:
        key = (
            str(item["entity_id"]),
            str(item["target_kind"]),
            str(item["target_id"]),
            str(item["role"]),
        )
        groups.setdefault(key, []).append(item)
    closed = 0
    for group in groups.values():
        if len(group) <= 1:
            continue
        ordered = sorted(group, key=lambda item: _parse(item["valid_from"]))
        newest_start = _parse(ordered[-1]["valid_from"])
        for item in ordered[:-1]:
            start = _parse(item["valid_from"])
            stamp = max(newest_start, start + _MIN_INTERVAL)
            conn.execute(
                "UPDATE ha_entity_links SET valid_until=? "
                "WHERE entity_id=? AND target_kind=? AND target_id=? AND valid_from=? "
                "AND valid_until IS NULL",
                (
                    _iso(stamp),
                    str(item["entity_id"]),
                    str(item["target_kind"]),
                    str(item["target_id"]),
                    str(item["valid_from"]),
                ),
            )
            closed += 1
    return closed


def _apply(conn: sqlite3.Connection) -> None:
    introduced = _tables(conn)
    if "mapping_edges" in introduced:
        orphans, duplicates = _retire_edges(conn)
        if orphans or duplicates:
            _LOGGER.info(
                "migration v033 retired %d orphan and %d duplicate auto-placement mapping edges",
                orphans,
                duplicates,
            )
    if "ha_entity_links" in introduced:
        closed = _close_duplicate_links(conn)
        if closed:
            _LOGGER.info(
                "migration v033 closed %d duplicate discovery load_state entity links",
                closed,
            )


MIGRATION = Migration(
    version=33,
    name="v033_auto_placement_idempotent",
    statements=(),
    apply=_apply,
)

#: Data-only: no table is created, so nothing new to classify.
TIERS: dict[str, str] = {}

__all__ = ["MIGRATION", "TIERS"]

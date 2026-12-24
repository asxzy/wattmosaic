"""Focused tests for migration 35 (close RETIRED topology edges).

**Why.**  ``TopologyEdgeV3`` requires a RETIRED edge to carry ``valid_until``
(``contracts/topology.py``).  The T5 ledger's declared-pair/alias stage retired
an inferred CONTAINS edge with ``model_copy(update={"lifecycle": RETIRED})`` and
never set ``valid_until``.  Seven such rows existed on the live install and
``GET /api/v1/topology/v3`` answered HTTP 400 when it rebuilt the contract from
the stored rows.

v035 is data-only and append-only: it backfills ``valid_until`` on every
RETIRED row whose ``valid_until`` is NULL, using the latest evidence timestamp
or ``valid_from + 1 us`` when that is the only bound.  Every non-RETIRED row and
every already-closed RETIRED row is untouched, no row is inserted or deleted,
re-running is a no-op, and a partial fixture without the table or its columns is
a no-op.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

from wattmosaic_engine.contracts import TopologyEdgeV3
from wattmosaic_engine.core.topology_api import _edge_row
from wattmosaic_engine.storage.migrations import (
    LATEST_VERSION,
    MIGRATIONS,
    apply_migrations,
)
from wattmosaic_engine.storage.migrations.v035_retired_topology_valid_until import (
    MIGRATION,
    TIERS,
)

_PRE_V035 = 34

VALID_FROM = "2026-12-15T18:04:19.912569+00:00"
LAST_SUPPORT = "2026-12-18 00:26:54.199089+00:00"
LAST_CONFLICT = "2026-12-18 00:37:04.182474+00:00"
ALREADY_CLOSED = "2026-12-19T10:00:00+00:00"


def _db_at_v34(path: Path) -> sqlite3.Connection:
    """A real database at schema v34, before v035 backfills RETIRED rows."""
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    for migration in MIGRATIONS:
        if migration.version > _PRE_V035:
            break
        for statement in migration.statements:
            conn.execute(statement)
        if migration.apply is not None:
            migration.apply(conn)
    conn.execute(f"PRAGMA user_version = {_PRE_V035}")
    conn.commit()
    return conn


def _insert_edge(
    conn: sqlite3.Connection,
    edge_id: str,
    *,
    lifecycle: str = "retired",
    valid_from: str = VALID_FROM,
    valid_until: str | None = None,
    evidence: dict[str, object] | str | None = None,
) -> None:
    evidence_json = (
        evidence
        if isinstance(evidence, str)
        else json.dumps(
            evidence
            if evidence is not None
            else {
                "support": 9,
                "conflict": 677,
                "parent_only": 0,
                "independent_causes": 686,
                "last_support_at": LAST_SUPPORT,
                "last_conflict_at": LAST_CONFLICT,
                "support_w": 0.0,
                "conflict_w": 19.9,
            }
        )
    )
    conn.execute(
        "INSERT INTO topology_edges(edge_id, relation, source_endpoint_id, "
        "target_endpoint_id, lifecycle, declared_by, beta, beta_basis, evidence_json, "
        "valid_from, valid_until, pinned) VALUES(?,?,?,?,?,?,?,?,?,?,?,0)",
        (
            edge_id,
            "contains",
            "parent",
            f"child-{edge_id}",
            lifecycle,
            "inference",
            1.0,
            "unity",
            evidence_json,
            valid_from,
            valid_until,
        ),
    )


def _parse(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _rows(conn: sqlite3.Connection) -> dict[str, dict[str, object]]:
    return {
        str(row["edge_id"]): dict(row)
        for row in conn.execute("SELECT * FROM topology_edges ORDER BY edge_id").fetchall()
    }


def test_v035_declares_version_and_tiers() -> None:
    assert MIGRATION.version == 35
    assert MIGRATION.name == "v035_retired_topology_valid_until"
    assert MIGRATION.statements == ()
    assert TIERS == {}
    assert LATEST_VERSION >= 35


def test_v035_closes_only_retired_null_rows(tmp_path: Path) -> None:
    conn = _db_at_v34(tmp_path / "v035.db")
    try:
        # Live shape: RETIRED NULL with evidence after valid_from (space
        # separator, as real recorder evidence stores), plus rows that must not
        # move.
        _insert_edge(conn, "retired-evidence")
        _insert_edge(
            conn,
            "retired-no-evidence",
            evidence={"support": 2, "conflict": 1},
        )
        _insert_edge(
            conn,
            "retired-stale-evidence",
            evidence={"last_conflict_at": "2026-12-01 00:00:00+00:00"},
        )
        _insert_edge(conn, "retired-bad-json", evidence="{not json")
        _insert_edge(
            conn,
            "retired-already-closed",
            valid_until=ALREADY_CLOSED,
        )
        for lifecycle in ("candidate", "provisional", "structural", "conflicted", "rejected"):
            _insert_edge(conn, f"open-{lifecycle}", lifecycle=lifecycle)
        conn.commit()
        before = _rows(conn)
        before_counts = {
            table: int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            for table in ("topology_edges", "topology_versions_v3", "configuration_events")
        }

        assert apply_migrations(conn) == LATEST_VERSION
        after = _rows(conn)

        # Append-only: no row inserted or deleted anywhere.
        assert set(after) == set(before)
        after_counts = {
            table: int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            for table in ("topology_edges", "topology_versions_v3", "configuration_events")
        }
        assert after_counts == before_counts

        expected = {
            "retired-evidence": _parse(LAST_CONFLICT),
            "retired-no-evidence": _parse(VALID_FROM) + timedelta(microseconds=1),
            "retired-stale-evidence": _parse(VALID_FROM) + timedelta(microseconds=1),
            "retired-bad-json": _parse(VALID_FROM) + timedelta(microseconds=1),
        }
        for edge_id, row in after.items():
            old = before[edge_id]
            if edge_id in expected:
                assert row["valid_until"] is not None, edge_id
                assert _parse(str(row["valid_until"])) == expected[edge_id], edge_id
                assert str(row["valid_until"]) > str(row["valid_from"]), edge_id
                # Only valid_until changed.
                assert {k: v for k, v in row.items() if k != "valid_until"} == {
                    k: v for k, v in old.items() if k != "valid_until"
                }, edge_id
            else:
                assert row == old, f"{edge_id} must be untouched"

        # Every row now rebuilds as a contract model.
        for row in after.values():
            assert TopologyEdgeV3(**_edge_row(row)).edge_id == row["edge_id"]

        # Idempotent at the entry point and on a direct hook re-run.
        snapshot = _rows(conn)
        assert apply_migrations(conn) == LATEST_VERSION
        assert _rows(conn) == snapshot
        MIGRATION.apply(conn)  # noqa: SLF001
        assert _rows(conn) == snapshot
    finally:
        conn.close()


def test_v035_clamps_until_strictly_after_valid_from(tmp_path: Path) -> None:
    """Evidence at the same instant as ``valid_from`` still closes after it."""
    conn = _db_at_v34(tmp_path / "v035-clamp.db")
    try:
        _insert_edge(
            conn,
            "retired-same-instant",
            evidence={"last_support_at": VALID_FROM, "last_conflict_at": VALID_FROM},
        )
        conn.commit()

        assert apply_migrations(conn) == LATEST_VERSION
        until = str(_rows(conn)["retired-same-instant"]["valid_until"])
        assert _parse(until) == _parse(VALID_FROM) + timedelta(microseconds=1)
    finally:
        conn.close()


def test_v035_is_a_no_op_without_the_table_or_columns(tmp_path: Path) -> None:
    conn = sqlite3.connect(sqlite3_path := tmp_path / "empty.db")
    try:
        MIGRATION.apply(conn)  # noqa: SLF001
        assert conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall() == []

        conn.execute("CREATE TABLE topology_edges (edge_id TEXT PRIMARY KEY)")
        conn.execute("INSERT INTO topology_edges(edge_id) VALUES ('x')")
        conn.commit()
        MIGRATION.apply(conn)  # noqa: SLF001
        assert conn.execute("SELECT * FROM topology_edges").fetchall() == [("x",)]
    finally:
        conn.close()
        assert sqlite3_path.exists()

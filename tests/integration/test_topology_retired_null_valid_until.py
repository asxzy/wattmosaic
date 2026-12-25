"""Regression: a RETIRED row stored without ``valid_until`` must not 400 /topology/v3.

Live evidence: seven RETIRED inferred CONTAINS rows carried ``valid_until IS
NULL`` (``_settle`` used to move an edge to RETIRED/REJECTED without closing
it).  ``TopologyEdgeV3`` rejects RETIRED+NULL, so the whole read -- active
edges, stored inference suggestions, discovery summary and placement overlay --
raised ``ValidationError`` and ``GET /api/v1/topology/v3`` answered HTTP 400.

Two layers are pinned here:

* before any migration can run (e.g. a row written by an older process, or a
  database mid-upgrade), the stored-row readers close such a row tolerantly
  from its own evidence so the read still answers 200;
* migration v035 backfills the same closing stamp into the row itself
  (covered by ``tests/unit/test_migration_v035.py``).

Acceptance and inference semantics are unchanged: the row stays RETIRED and is
still outside every in-force edge set.
"""

from __future__ import annotations

import asyncio
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import aiohttp
from wattmosaic_engine.config.settings import EngineConfig
from wattmosaic_engine.contracts import TopologyEdgeState, TopologyEdgeV3
from wattmosaic_engine.main import EngineCore
from wattmosaic_engine.storage.database import Database

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_engine_core_panel_routes import (  # noqa: E402
    ENDPOINT_IDS,  # noqa: F401 - imported fixture data
    _contains,
    _promote,
    _seed_endpoints,
    _tree_ids,
    _with_server,
)


def _topology_row(edge_id: str, evidence_json: str) -> dict[str, object]:
    """A raw S14 row as ``topology_v3.edges()`` returns it."""
    return {
        "edge_id": edge_id,
        "relation": "contains",
        "source_endpoint_id": "parent",
        "target_endpoint_id": edge_id,
        "lifecycle": "structural",
        "declared_by": "migration",
        "beta": 1.0,
        "beta_basis": "unity",
        "evidence_json": evidence_json,
        "valid_from": VALID_FROM,
        "valid_until": None,
        "pinned": 0,
    }

VALID_FROM = "2026-12-15T18:04:19.912569+00:00"
LAST_SUPPORT = "2026-12-23 22:54:18.654488+00:00"
EDGE_ID = "te-inf::vec::parent"


def _core(tmp_path: Path) -> EngineCore:
    db_path = tmp_path / "retired-null.db"
    db = Database(db_path)
    _seed_endpoints(db)
    config = EngineConfig(database_path=str(db_path), ha_token="not-used")
    core = EngineCore(config, db, clock=lambda: datetime(2026, 1, 1, tzinfo=UTC))
    _promote(
        core,
        [_contains("e-feed", "ct_feed", "ct_sub", TopologyEdgeState.STRUCTURAL)],
    )
    # Store a RETIRED edge with NULL valid_until exactly as the old writer did.
    with core.db.repos.topology_v3._lock:
        core.db.repos.topology_v3._conn.execute(
            "INSERT INTO topology_edges(edge_id, relation, source_endpoint_id, "
            "target_endpoint_id, lifecycle, declared_by, beta, beta_basis, "
            "evidence_json, valid_from, valid_until, pinned) "
            "VALUES(?, 'contains', 'ct_sub', 'ct_oven', 'retired', 'inference', "
            "1.0, 'unity', ?, ?, NULL, 0)",
            (
                EDGE_ID,
                json.dumps(
                    {
                        "support": 3,
                        "conflict": 1,
                        "last_support_at": LAST_SUPPORT,
                        "last_conflict_at": "2026-12-18 00:26:54.199089+00:00",
                    }
                ),
                VALID_FROM,
            ),
        )
    return core


def test_topology_v3_answers_200_with_a_retired_null_until_row(tmp_path: Path) -> None:
    core = _core(tmp_path)

    async def fn(session: aiohttp.ClientSession, base: str) -> None:
        async with session.get(f"{base}/topology/v3") as resp:
            body = await resp.json(content_type=None)
            assert resp.status == 200, body
            by_id = {edge["edge_id"]: edge for edge in body["edges"]}
            assert set(by_id) == {"e-feed"}
            # A RETIRED row is history, not an inference suggestion: it is never
            # listed in edges or counted among the discovery lifecycles, but the
            # read used to 400 while rebuilding it for the summary.
            assert body["discovery"]["counts"]["provisional"] == 0
            assert isinstance(body["primary_display_tree"], list)
            tree = body["primary_display_tree"]
            # ct_oven is unassigned: the RETIRED row is history, not containment.
            assert {"ct_oven"} <= _tree_ids(
                [n for n in tree if n.get("kind") == "unassigned"]
            )

    asyncio.run(_with_server(core, fn))


def test_stored_row_readers_close_retired_null_rows() -> None:
    """Every shared stored-row reader tolerates the legacy shape."""
    from wattmosaic_engine.core.mapping_api import MappingApiMixin
    from wattmosaic_engine.core.topology_api import _edge_row
    from wattmosaic_engine.versioning.service import edge_valid_until, topo_edge_contract

    raw = _topology_row(
        EDGE_ID,
        json.dumps({"support": 3, "last_support_at": LAST_SUPPORT, "last_conflict_at": None}),
    )
    raw.update({"lifecycle": "retired", "valid_from": VALID_FROM, "valid_until": None})

    expected = datetime(2026, 12, 23, 22, 54, 18, 654488, tzinfo=UTC)
    for build in (lambda r: TopologyEdgeV3(**_edge_row(r)), topo_edge_contract):
        edge = build(dict(raw))
        assert edge.lifecycle == TopologyEdgeState.RETIRED
        assert edge.valid_until == expected

    # An already-closed row and a non-RETIRED open row keep their own value.
    closed = dict(raw, valid_until="2026-12-20T00:00:00+00:00")
    assert edge_valid_until(closed) == "2026-12-20T00:00:00+00:00"
    for lifecycle in ("candidate", "provisional", "structural", "conflicted", "rejected"):
        assert edge_valid_until(dict(raw, lifecycle=lifecycle)) is None

    # A mapping-style row with the retired shape also closes (no 400 on /matrix).
    matrix = MappingApiMixin._matrix_edge_row(dict(raw))
    assert matrix["valid_until"] == expected

    # A row with NO evidence still gets a closing stamp strictly after valid_from.
    bare = dict(raw)
    bare["evidence_json"] = "{}"
    edge = TopologyEdgeV3(**_edge_row(bare))
    assert edge.valid_until == datetime.fromisoformat(VALID_FROM) + timedelta(microseconds=1)

    # evidence supplied as a space-separated UTC string with an offset parses too.
    spaced = dict(raw, evidence_json='{"last_support_at": "2026-12-24 00:00:00+00:00"}')
    assert TopologyEdgeV3(**_edge_row(spaced)).valid_until == datetime(
        2026, 12, 24, tzinfo=UTC
    )

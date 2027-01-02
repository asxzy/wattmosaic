"""GET /topology/v3 edges carry the same top-level strength/conflict_ratio as /health.

The panel's edge cards read ``e.strength`` and ``e.conflict_ratio`` from each
``/topology/v3`` edge row (falling back to ``evidence.conflict_ratio || 0``).
On the 2026-12-21 live recon every row lacked those two top-level keys, so the
panel rendered ``strength 0.0`` for all 90 edges while ``/health`` reported the
real decaying weights.  Both reads must use one decoding rule: weights first,
lifetime counters only when no weights exist, absent/corrupt evidence is
0/0.0.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from wattmosaic_engine.config.settings import EngineConfig
from wattmosaic_engine.contracts import (
    EdgeEvidence,
    EndpointKind,
    EndpointScope,
    MeasurementEndpoint,
    RelationType,
    ScopeStatus,
    TopologyEdgeState,
    TopologyEdgeV3,
)
from wattmosaic_engine.main import EngineCore
from wattmosaic_engine.storage.database import Database

T0 = datetime(2026, 12, 21, 22, 50, 22, tzinfo=UTC)


def _endpoint(endpoint_id: str) -> MeasurementEndpoint:
    return MeasurementEndpoint(
        endpoint_id=endpoint_id,
        kind=EndpointKind.CT,
        entity_id=None,
        scope=EndpointScope.CIRCUIT,
        scope_status=ScopeStatus.CONFIRMED,
        enabled=True,
        created_at=T0,
    )


@pytest.fixture()
def core(tmp_path: Path):
    db = Database(tmp_path / "strength.db")
    engine = EngineCore(
        EngineConfig(database_path=str(tmp_path / "strength.db"), ha_token="x"),
        db,
        clock=lambda: T0,
    )
    db.repos.entities.upsert_endpoint(_endpoint("feed"))
    db.repos.entities.upsert_endpoint(_endpoint("load"))
    try:
        yield engine
    finally:
        db.close()


def _edge(
    edge_id: str,
    *,
    lifecycle: TopologyEdgeState = TopologyEdgeState.STRUCTURAL,
    relation: RelationType = RelationType.CONTAINS,
    evidence: EdgeEvidence | None = None,
) -> TopologyEdgeV3:
    return TopologyEdgeV3(
        edge_id=edge_id,
        relation=relation,
        source_endpoint_id="feed",
        target_endpoint_id="load" if edge_id != "dup" else "copy",
        lifecycle=lifecycle,
        declared_by="inference",
        beta=1.0,
        beta_basis="unity",
        evidence=evidence or EdgeEvidence(),
        valid_from=T0,
        pinned=False,
    )


def _promote(core: EngineCore, edges: list[TopologyEdgeV3]) -> None:
    repo = core.db.repos.topology_v3
    for edge in edges:
        repo.upsert_edge(edge)
    versions = core._v3_topology_service().versions  # noqa: SLF001
    vid = versions.propose_topology(edges, None)
    versions.promote_topology(vid, "seed")


def _write_raw_evidence(core: EngineCore, edge_id: str, raw: str) -> None:
    with core.db._lock:  # noqa: SLF001 - simulate a legacy raw row
        core.db._conn.execute(  # noqa: SLF001
            "UPDATE topology_edges SET evidence_json = ? WHERE edge_id = ?",
            (raw, edge_id),
        )
        # A raw legacy/corrupt blob predates dev.69 pinning: the version that
        # references it carries the legacy ``[]`` metadata (unpinned) and is
        # read live, which is what this sanitisation path serves.  A pinned
        # version owns the evidence it was created with (item 460).
        core.db._conn.execute(  # noqa: SLF001
            "UPDATE topology_versions_v3 SET metadata_json = '[]' WHERE status = 'active'"
        )


def _v3_rows(core: EngineCore, *, lifecycles: tuple[str, ...] | None = None) -> dict[str, dict]:
    return {row["edge_id"]: row for row in core.topology_v3(lifecycles=lifecycles)["edges"]}


def _health_rows(core: EngineCore) -> dict[str, dict]:
    return {
        row["edge_id"]: row for row in core._topology_health()["edge_states"]  # noqa: SLF001
    }


def test_topology_v3_reports_the_same_strength_and_ratio_as_health(core: EngineCore) -> None:
    weighted = _edge(
        "weighted",
        evidence=EdgeEvidence(
            support=54,
            conflict=5,
            independent_causes=59,
            support_w=17.53227809514288,
            conflict_w=1.4978313998686414,
        ),
    )
    legacy = _edge("legacy", evidence=EdgeEvidence(support=9, conflict=1))
    empty = _edge("empty")
    _promote(core, [weighted, legacy, empty])

    v3 = _v3_rows(core)
    health = _health_rows(core)
    for edge_id in ("weighted", "legacy", "empty"):
        assert v3[edge_id]["strength"] == pytest.approx(health[edge_id]["strength"]), edge_id
        assert v3[edge_id]["conflict_ratio"] == pytest.approx(
            health[edge_id]["conflict_ratio"]
        ), edge_id

    assert v3["weighted"]["strength"] == pytest.approx(17.53227809514288)
    assert v3["weighted"]["conflict_ratio"] == pytest.approx(
        1.4978313998686414 / (17.53227809514288 + 1.4978313998686414)
    )
    assert v3["legacy"]["strength"] == pytest.approx(9.0)
    assert v3["legacy"]["conflict_ratio"] == pytest.approx(0.1)
    assert v3["empty"]["strength"] == 0.0
    assert v3["empty"]["conflict_ratio"] == 0.0


def test_topology_v3_sanitises_legacy_and_corrupt_evidence_like_health(
    core: EngineCore,
) -> None:
    legacy = _edge("legacy", lifecycle=TopologyEdgeState.PROVISIONAL)
    corrupt = _edge("corrupt", lifecycle=TopologyEdgeState.PROVISIONAL)
    _promote(core, [legacy, corrupt])
    _write_raw_evidence(
        core,
        "legacy",
        json.dumps(
            {
                "source": "ct_channels.parent_ct_id",
                "support": 4,
                "conflict": 1,
                "support_w": 0.0,
                "conflict_w": 0.0,
            }
        ),
    )
    _write_raw_evidence(core, "corrupt", "{not json")

    v3 = _v3_rows(core)
    health = _health_rows(core)
    assert v3["legacy"]["strength"] == pytest.approx(4.0)
    assert v3["legacy"]["conflict_ratio"] == pytest.approx(0.2)
    assert v3["legacy"]["strength"] == pytest.approx(health["legacy"]["strength"])
    assert v3["corrupt"]["strength"] == 0.0
    assert v3["corrupt"]["conflict_ratio"] == 0.0
    assert v3["corrupt"]["strength"] == pytest.approx(health["corrupt"]["strength"])


def test_inferred_duplicate_suggestion_carries_its_fit_and_ratio(core: EngineCore) -> None:
    # A SAME_CONDUCTOR suggestion outside the active version: it is returned as
    # a soft suggestion and its evidence ratio/strength must be populated too.
    dup = _edge(
        "dup",
        relation=RelationType.SAME_CONDUCTOR,
        lifecycle=TopologyEdgeState.CANDIDATE,
        evidence=EdgeEvidence(support=3, conflict=1, support_w=2.5, conflict_w=0.5),
    )
    core.db.repos.topology_v3.upsert_edge(dup)

    row = _v3_rows(core, lifecycles=("candidate",))["dup"]
    assert row["in_version"] is False
    assert row["strength"] == pytest.approx(2.5)
    assert row["conflict_ratio"] == pytest.approx(0.5 / 3.0)

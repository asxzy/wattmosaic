"""Regression: GET /health topology edge_states carried zero strength/ratio.

``TopologyApiMixin._topology_health`` read ``edge["evidence"]`` from the raw
``repos.topology_v3.edges()`` rows, which key the blob as ``evidence_json``.
Every edge therefore fell through to the zero defaults: on the 2026-12-21 live
recon all five STRUCTURAL edges (support_w 7.3-17.9) reported
``strength=0.0, conflict_ratio=0.0``.  This is the first field the panel and
the HA integration show for an edge's recent support.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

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


def _endpoint(endpoint_id: str, *, kind: EndpointKind = EndpointKind.CT) -> MeasurementEndpoint:
    return MeasurementEndpoint(
        endpoint_id=endpoint_id,
        kind=kind,
        entity_id=None,
        scope=EndpointScope.CIRCUIT if kind == EndpointKind.CT else EndpointScope.SINGLE_SUBJECT,
        scope_status=ScopeStatus.CONFIRMED,
        scope_subject_id="subject" if kind != EndpointKind.CT else None,
        enabled=True,
        created_at=T0,
    )


@pytest.fixture()
def core(tmp_path: Path):
    db = Database(tmp_path / "health.db")
    engine = EngineCore(
        EngineConfig(database_path=str(tmp_path / "health.db"), ha_token="x"),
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
    parent: str,
    child: str,
    *,
    lifecycle: TopologyEdgeState = TopologyEdgeState.STRUCTURAL,
    relation: RelationType = RelationType.CONTAINS,
    evidence: EdgeEvidence | None = None,
    pinned: bool = False,
) -> TopologyEdgeV3:
    return TopologyEdgeV3(
        edge_id=edge_id,
        relation=relation,
        source_endpoint_id=parent,
        target_endpoint_id=child,
        lifecycle=lifecycle,
        declared_by="inference",
        beta=1.0,
        beta_basis="unity",
        evidence=evidence or EdgeEvidence(),
        valid_from=T0,
        pinned=pinned,
    )


def _promote(core: EngineCore, edges: list[TopologyEdgeV3]) -> str:
    repo = core.db.repos.topology_v3
    for edge in edges:
        repo.upsert_edge(edge)
    versions = core._v3_topology_service().versions  # noqa: SLF001
    vid = versions.propose_topology(edges, None)
    versions.promote_topology(vid, "seed")
    return vid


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


def _health_edges(core: EngineCore) -> dict[str, dict]:
    payload = core._topology_health()  # noqa: SLF001 - health must remain callable
    return {row["edge_id"]: row for row in payload["edge_states"]}


def test_health_edge_states_report_weights_not_zero(core: EngineCore) -> None:
    edge = _edge(
        "te-inf::feed::load",
        "feed",
        "load",
        evidence=EdgeEvidence(
            support=54,
            conflict=5,
            independent_causes=59,
            support_w=17.53227809514288,
            conflict_w=1.4978313998686414,
        ),
    )
    _promote(core, [edge])

    row = _health_edges(core)["te-inf::feed::load"]
    assert row["state"] == "structural"
    assert row["strength"] == pytest.approx(17.53227809514288)
    assert row["conflict_ratio"] == pytest.approx(
        1.4978313998686414 / (17.53227809514288 + 1.4978313998686414)
    )
    payload = core._topology_health()  # noqa: SLF001
    assert payload["structural_edges"] == 1
    assert payload["state"] == "structural"


def test_health_edge_states_fall_back_to_lifetime_counts_for_legacy_rows(
    core: EngineCore,
) -> None:
    edge = _edge(
        "te-inf::feed::load",
        "feed",
        "load",
        evidence=EdgeEvidence(support=9, conflict=1),
    )
    _promote(core, [edge])
    # Migration 29 seeds weights, but an older row (or a direct caller) has
    # only the integer counters.  Strength falls back to support, not 0.0.
    row = _health_edges(core)["te-inf::feed::load"]
    assert row["strength"] == pytest.approx(9.0)
    assert row["conflict_ratio"] == pytest.approx(0.1)


def test_health_edge_states_sanitise_legacy_and_malformed_evidence(core: EngineCore) -> None:
    legacy = _edge("legacy", "feed", "load", lifecycle=TopologyEdgeState.PROVISIONAL)
    corrupt = _edge("corrupt", "feed", "load", lifecycle=TopologyEdgeState.PROVISIONAL)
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

    rows = _health_edges(core)
    assert rows["legacy"]["strength"] == pytest.approx(4.0)
    assert rows["legacy"]["conflict_ratio"] == pytest.approx(0.2)
    assert rows["corrupt"]["strength"] == 0.0
    assert rows["corrupt"]["conflict_ratio"] == 0.0


def test_health_edge_states_report_pinned_edges_and_their_conflict(core: EngineCore) -> None:
    edge = _edge(
        "pinned",
        "feed",
        "load",
        lifecycle=TopologyEdgeState.CONFLICTED,
        evidence=EdgeEvidence(support=2, conflict=8, support_w=3.0, conflict_w=7.0),
        pinned=True,
    )
    _promote(core, [edge])

    row = _health_edges(core)["pinned"]
    assert row["pinned"] is True
    assert row["state"] == "conflicted"
    assert row["strength"] == pytest.approx(3.0)
    assert row["conflict_ratio"] == pytest.approx(0.7)
    payload = core._topology_health()  # noqa: SLF001
    assert payload["state"] == "structural"
    assert payload["structural_edges"] == 1


def test_health_edge_states_carry_leg_unidentified_and_evidence_detail(core: EngineCore) -> None:
    detail = {"lift": 1.4, "match": 0.9, "mirror": 0.8, "containment_violations": 1, "kcl": 0.02}

    class _Pairs:
        def edge_details(self, pairs):
            assert ("feed", "load") in pairs
            return {("feed", "load"): dict(detail)}

        def with_kcl_details(self, details):
            details[("feed", "load")]["kcl"] = 0.02

    pairs = _Pairs()
    ledger = SimpleNamespace(
        leg_unidentified=frozenset({"load"}),
        pairs=pairs,
        leg_report=None,
        current_report=None,
    )
    core.topology_inference = ledger  # type: ignore[assignment]
    edge = _edge(
        "te-inf::feed::load",
        "feed",
        "load",
        evidence=EdgeEvidence(support=8, support_w=7.0),
    )
    duplicate = _edge(
        "te-inf-same::copy::feed",
        "copy",
        "feed",
        lifecycle=TopologyEdgeState.PROVISIONAL,
        relation=RelationType.SAME_CONDUCTOR,
        evidence=EdgeEvidence(support=3, support_w=2.5),
    )
    _promote(core, [edge, duplicate])
    core._t5_inferred_duplicate_details = {  # noqa: SLF001
        ("copy", "feed"): {"slope": 0.95, "offset": 100.0, "correlation": 0.992}
    }

    rows = _health_edges(core)
    assert rows["te-inf::feed::load"]["leg_unidentified"] is True
    assert rows["te-inf::feed::load"]["evidence_detail"] == detail
    assert rows["te-inf-same::copy::feed"]["evidence_detail"] == {
        "slope": 0.95,
        "offset": 100.0,
        "correlation": 0.992,
    }
    assert rows["te-inf-same::copy::feed"]["strength"] == pytest.approx(2.5)


def test_health_with_endpoints_but_no_edges_is_candidate(core: EngineCore) -> None:
    payload = core._topology_health()  # noqa: SLF001
    assert payload["configured"] is True
    assert payload["state"] == "candidate"
    assert payload["structural_edges"] == 0
    assert payload["version"] == "topo-1"
    assert payload["endpoints"] == 2
    assert payload["edge_states"] == []

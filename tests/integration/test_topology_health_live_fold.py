"""Regression: the persisted health book never saw a live fold, and live
promotions did not start the rolling window.

On the 2026-12-21 live recon ``engine_state`` had no ``t5_edge_health`` entry
and every STRUCTURAL edge showed an empty window, because:

* ``observe_group`` only started recording health for an edge that was already
  STRUCTURAL before the fold (fixed in the view tests);
* a replay merge (``merge_evidence``) promoted edges to STRUCTURAL without
  recording the verdicts that promoted them, so the next live fold began with
  an edge the book had never seen and a promotion outside the idempotent
  replay was never reflected in the persisted book.

These tests drive the real ``EngineCore`` fold path.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from wattmosaic_engine.config.settings import EngineConfig
from wattmosaic_engine.contracts import (
    EdgeEvidence,
    EventGroup,
    EventGroupStatus,
    EvidenceRef,
    ReaderDelta,
    RelationType,
    TopologyEdgeState,
    TopologyEdgeV3,
    VersionTriple,
)
from wattmosaic_engine.electrical.topology_inference import TopologyInferenceView
from wattmosaic_engine.main import EngineCore
from wattmosaic_engine.storage.database import Database

T0 = datetime(2026, 12, 21, 22, 50, 22, tzinfo=UTC)


def _core(tmp_path: Path, clock=lambda: T0) -> EngineCore:
    db = Database(tmp_path / "health.db")
    core = EngineCore(
        EngineConfig(database_path=str(tmp_path / "health.db"), ha_token="x"),
        db,
        clock=clock,
    )
    core._wire_v3_services()  # noqa: SLF001 - the production start path
    # The live fold reads the aligned series the runtime samples every 30 s;
    # a unit test seeds a steady, high-power house so containment identifies
    # direction (parent level always >= child level).
    end = clock().timestamp()
    start = end - 2 * 3600
    levels = {"root": 900.0, "feed": 600.0, "load": 300.0}
    at = start
    while at <= end:
        for reader, value in levels.items():
            core._t5_memory.record(reader, at, value)  # noqa: SLF001
        at += 30.0
    return core


def _delta(reader: str, watts: float) -> ReaderDelta:
    return ReaderDelta(
        reader_id=reader,
        delta_w=watts,
        sigma_w=1.0,
        completeness="complete",
        evidence_ref=EvidenceRef(kind="event_evidence", id=f"evd-{reader}"),
    )


def _group(group_id: str, *, at: datetime, deltas: list[ReaderDelta]) -> EventGroup:
    return EventGroup(
        group_id=group_id,
        revision=1,
        status=EventGroupStatus.CONFIRMED,
        opened_at=at,
        closed_at=at + timedelta(seconds=30),
        reader_deltas=deltas,
        versions=VersionTriple(
            topology_version_id="topo-1", mapping_version_id="map-1", model_set_id="mset-1"
        ),
    )


def _edge(
    lifecycle: TopologyEdgeState = TopologyEdgeState.PROVISIONAL,
    *,
    support: int = 2,
    support_w: float = 2.2,
    causes: int = 2,
) -> TopologyEdgeV3:
    return TopologyEdgeV3(
        edge_id="te-inf::feed::load",
        relation=RelationType.CONTAINS,
        source_endpoint_id="feed",
        target_endpoint_id="load",
        lifecycle=lifecycle,
        declared_by="inference",
        beta=1.0,
        beta_basis="unity",
        evidence=EdgeEvidence(
            support=support,
            independent_causes=causes,
            support_w=support_w,
        ),
        valid_from=T0,
        pinned=False,
    )


def _seed(core: EngineCore, edge: TopologyEdgeV3) -> None:
    repo = core.db.repos.topology_v3
    repo.upsert_edge(edge)
    versions = core._v3_topology_service().versions  # noqa: SLF001
    if edge.lifecycle is TopologyEdgeState.STRUCTURAL:
        version = edge
    else:
        # A soft edge outside the version (the live suggestion shape).
        # A structural edge above the pair under test (root -> feed), so the
        # ledger holds a real active version while the pair starts soft.
        version = _edge(
            TopologyEdgeState.STRUCTURAL,
            support=20,
            support_w=18.0,
            causes=3,
        ).model_copy(
            update={
                "edge_id": "declared::root::feed",
                "source_endpoint_id": "root",
                "target_endpoint_id": "feed",
            }
        )
        repo.upsert_edge(version)
    vid = versions.propose_topology([version], None)
    versions.promote_topology(vid, "seed")
    view = core.topology_inference
    core.topology_inference = TopologyInferenceView(
        edges=(*view.edges, version, edge)
        if edge.edge_id != version.edge_id
        else (*view.edges, edge),
        clock=lambda: T0,
        versions=versions,
        require_direction=True,
        causes_by_edge={
            ("feed", "load", "contains"): frozenset({"a", "b"}),
            ("root", "feed", "contains"): frozenset({"a", "b", "c"}),
        },
        health=view.health,
    )


def _lifecycle(core: EngineCore) -> str:
    edge = core.topology_inference.edge("feed", "load")
    assert edge is not None
    return str(getattr(edge.lifecycle, "value", edge.lifecycle))


def test_a_live_fold_starts_health_and_persists_it(tmp_path: Path) -> None:
    now = [T0]
    core = _core(tmp_path, lambda: now[0])
    _seed(core, _edge())
    core._fold_group_ledger(  # noqa: SLF001
        _group("g1", at=T0, deltas=[_delta("feed", 300.0), _delta("load", 300.0)])
    )
    assert _lifecycle(core) == "structural"
    assert core.topology_inference.health.get("feed", "load").recent == ("s",)
    # The first fold writes the health book at once (no prior save interval).
    assert core.db.get_state("t5_edge_health") is not None

    # A restarted core restores the window.
    restarted = _core(tmp_path, lambda: now[0])
    assert restarted.topology_inference.health.get("feed", "load").recent == ("s",)


def test_a_replay_promotion_starts_health_on_the_next_live_fold(
    tmp_path: Path,
) -> None:
    core = _core(tmp_path)
    _seed(core, _edge())
    # A replayed ledger that counted enough support to reach STRUCTURAL.  The
    # replay's aggregated evidence is not a live decisive verdict, so the merge
    # itself does not invent health entries; the first live verdict after the
    # replay starts the rolling window of the now-structural edge.
    learned_edge = _edge(TopologyEdgeState.CANDIDATE, support=12, support_w=9.0, causes=3)
    learned = TopologyInferenceView(
        edges=(learned_edge,),
        causes_by_edge={("feed", "load", "contains"): frozenset({"a", "b", "c"})},
        at=T0,
    )
    merged = core.topology_inference.merge_evidence(
        learned, levels={"feed": 500.0, "load": 300.0}
    )
    merged_edge = merged.edge("feed", "load")
    assert merged_edge is not None
    assert str(getattr(merged_edge.lifecycle, "value", merged_edge.lifecycle)) == "structural"
    assert ("feed", "load") not in merged.health.entries
    core.topology_inference = merged
    core._fold_group_ledger(  # noqa: SLF001
        _group("g1", at=T0, deltas=[_delta("feed", 300.0), _delta("load", 300.0)])
    )
    assert _lifecycle(core) == "structural"
    assert core.topology_inference.health.get("feed", "load").recent == ("s",)


def test_a_fold_that_only_promotes_completed_edges_persists_health(tmp_path: Path) -> None:
    now = [T0]
    core = _core(tmp_path, lambda: now[0])
    _seed(core, _edge())
    # Two folds: the first starts the window, the second is past the 30 s
    # throttle boundary so the saved state reflects the second verdict.
    for i in range(2):
        now[0] = T0 + timedelta(seconds=40 * i)
        core._fold_group_ledger(  # noqa: SLF001
            _group(f"g{i}", at=now[0], deltas=[_delta("feed", 300.0), _delta("load", 300.0)])
        )
    assert core.topology_inference.health.get("feed", "load").recent == ("s", "s")
    assert core.db.get_state("t5_edge_health") is not None

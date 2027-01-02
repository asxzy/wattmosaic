"""dev.69 item 460: /topology/v3, /topology/tree and placements are pinned per version.

Live dev.67 -> dev.68 showed the same stored topology version (``topo-1891``)
serving two different placement trees and two different edge evidence payloads:

* placements were recomputed at read time from the live inference ledger's
  current pair analysis (warm ``wlift`` vs cold ``pairs=None`` -> 5-10x score
  moves and ``high`` -> ``low`` band changes);
* in-version edges were read from the mutable ``topology_edges`` rows that the
  live fold overwrites in place (evidence/strength/conflict/health changed and a
  conflicted edge could disappear from the version's own row set).

These tests reproduce that shape: a warm ledger captures high placements, then
the process goes cold and the stored rows are rewritten.  Reads under the SAME
version must still agree; a NEW version must pick up the new evidence.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from wattmosaic_engine.config.settings import EngineConfig
from wattmosaic_engine.contracts import (
    EdgeEvidence,
    EndpointConfigRevision,
    MeasurementEndpoint,
    RelationType,
    TopologyEdgeState,
    TopologyEdgeV3,
)
from wattmosaic_engine.electrical.topology_health import HealthBook
from wattmosaic_engine.electrical.topology_inference import TopologyInferenceView
from wattmosaic_engine.main import EngineCore
from wattmosaic_engine.storage.database import Database

T0 = datetime(2027, 1, 1, 3, 49, 8, tzinfo=UTC)


def _endpoint(endpoint_id: str, *, scope: str = "circuit") -> MeasurementEndpoint:
    return MeasurementEndpoint(
        endpoint_id=endpoint_id,
        kind="ct",
        entity_id=f"sensor.{endpoint_id}_power",
        display_name=endpoint_id,
        scope=scope,
        scope_status="candidate",
        enabled=True,
        created_at=T0,
    )


def _seed_endpoints(db: Database, ids: tuple[str, ...] = ("feed", "sub", "other")) -> None:
    for endpoint_id in ids:
        endpoint = _endpoint(endpoint_id, scope="panel_feed" if endpoint_id == "feed" else "circuit")
        row = endpoint.model_dump(mode="json")
        row["metadata"] = {"source": "ha_discovery"}
        db.repos.entities.upsert_endpoint(row)
        db.repos.entities.append_endpoint_revision(
            EndpointConfigRevision(
                endpoint_id=endpoint_id,
                revision=1,
                valid_from=T0,
                phase="unknown",
                polarity="normal",
                multiplier=1.0,
                calibration_version="discovery",
                measurement_type="instantaneous",
                declared_by="discovery",
            )
        )


def _core(tmp_path: Path) -> EngineCore:
    path = tmp_path / "pin.db"
    db = Database(path)
    config = EngineConfig(database_path=str(path), ha_token="x", learning_enabled=False)
    core = EngineCore(config, db, clock=lambda: T0)
    _seed_endpoints(db)
    return core


def _edge(
    parent: str,
    child: str,
    *,
    edge_id: str | None = None,
    lifecycle: TopologyEdgeState = TopologyEdgeState.PROVISIONAL,
    support: int = 9,
    conflict: int = 0,
    support_w: float = 8.5,
    conflict_w: float = 0.0,
    declared_by: str = "inference",
) -> TopologyEdgeV3:
    return TopologyEdgeV3(
        edge_id=edge_id or f"te-inf::{parent}::{child}",
        relation=RelationType.CONTAINS,
        source_endpoint_id=parent,
        target_endpoint_id=child,
        lifecycle=lifecycle,
        declared_by=declared_by,
        beta=1.0,
        beta_basis="unity",
        evidence=EdgeEvidence(
            support=support,
            conflict=conflict,
            support_w=support_w,
            conflict_w=conflict_w,
            independent_causes=2,
        ),
        valid_from=T0,
        pinned=False,
    )


class _WarmPairs:
    """Just enough of PairAnalysis for placement scoring (warm cache)."""

    def __init__(self, n: int = 50, wlift: float = 0.5) -> None:
        self._stats = SimpleNamespace(n=n, wlift=wlift)

    def stats_for(self, parent: str, child: str) -> Any:
        return self._stats

    def edge_details(self, pairs: Any) -> dict[tuple[str, str], dict[str, Any]]:
        return {
            (str(p), str(c)): {
                "lift": 1.4,
                "wlift": 0.5,
                "match": 0.9,
                "mirror": 0.8,
                "n": 50,
                "containment_violations": 0,
                "kcl": 0.02,
            }
            for p, c in pairs
        }

    def with_kcl_details(self, details: dict[tuple[str, str], dict[str, Any]]) -> None:
        for detail in details.values():
            detail["kcl"] = 0.02


def _warm_ledger(edges: tuple[TopologyEdgeV3, ...], *, leg_unidentified: frozenset[str] = frozenset()) -> Any:
    pairs = _WarmPairs()
    view = TopologyInferenceView(
        edges=edges,
        clock=lambda: T0,
        at=T0,
        leg_unidentified=leg_unidentified,
        health=HealthBook().record("feed", "sub", "support", T0),
    )
    return replace(
        view,
        pairs=pairs,
        _placement_inputs=(frozenset(), {}, pairs, frozenset()),
    )


def _cold_ledger(edges: tuple[TopologyEdgeV3, ...]) -> TopologyInferenceView:
    return TopologyInferenceView(edges=edges, clock=lambda: T0, at=T0)


def _promote(core: EngineCore, edges: list[TopologyEdgeV3]) -> str:
    repo = core.db.repos.topology_v3
    for edge in edges:
        repo.upsert_edge(edge)
    versions = core._v3_topology_service().versions  # noqa: SLF001
    vid = versions.propose_topology(edges, None)
    versions.promote_topology(vid, "test")
    return vid


def _in_version(version_payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        row["edge_id"]: row
        for row in version_payload["edges"]
        if row.get("in_version")
    }


def _stable_edge_row(row: dict[str, Any]) -> dict[str, Any]:
    """The fields a pinned version owns (no live-only suggestion diagnostics)."""
    return {
        key: row.get(key)
        for key in (
            "edge_id",
            "relation",
            "source_endpoint_id",
            "target_endpoint_id",
            "lifecycle",
            "declared_by",
            "beta",
            "beta_basis",
            "evidence",
            "strength",
            "conflict_ratio",
            "valid_from",
            "valid_until",
            "pinned",
            "in_version",
            "leg_unidentified",
            "evidence_detail",
            "health",
        )
    }


def _assert_panel_agrees(core: EngineCore, version_payload: dict[str, Any]) -> dict[str, Any]:
    tree = core.panel_tree()
    assert tree["topology_version"] == version_payload["version_id"]
    assert tree["stats"]["circuits"] >= 1
    assert tree["placements"] == version_payload["placements"]
    return tree


def test_two_reads_under_one_version_survive_warm_to_cold_and_evidence_drift(
    tmp_path: Path,
) -> None:
    core = _core(tmp_path)
    try:
        edge = _edge("feed", "sub", support=9, conflict=0)
        core.topology_inference = _warm_ledger((edge,), leg_unidentified=frozenset({"sub"}))
        vid = _promote(core, [edge])

        warm = core.topology_v3()
        warm_tree = _assert_panel_agrees(core, warm)
        assert warm["version_id"] == vid
        warm_edges = _in_version(warm)
        assert set(warm_edges) == {edge.edge_id}
        # Warm pair analysis gives a high-confidence placement (dev.67 shape).
        assert warm["placements"]["sub"]["parent"] == "feed"
        assert warm["placements"]["sub"]["band"] == "high"
        assert warm["placements"]["sub"]["score"] > 0.15
        assert warm_edges[edge.edge_id]["evidence_detail"]["lift"] == 1.4
        assert warm_edges[edge.edge_id]["leg_unidentified"] is True
        assert warm_edges[edge.edge_id]["health"]["recent"] == ["s"]

        # The process restarts cold (no pair analysis) and a live fold rewrites
        # the stored row with conflicting evidence + a CONFLICTED lifecycle.
        core.topology_inference = _cold_ledger((edge,))
        repo = core.db.repos.topology_v3
        repo.upsert_edge(
            edge.model_copy(
                update={
                    "lifecycle": TopologyEdgeState.CONFLICTED,
                    "evidence": EdgeEvidence(
                        support=9, conflict=90, support_w=0.2, conflict_w=9.8
                    ),
                }
            )
        )
        core._t5_inferred_duplicate_details = {}  # noqa: SLF001

        cold = core.topology_v3()
        cold_tree = _assert_panel_agrees(core, cold)
        assert cold["version_id"] == vid
        assert _in_version(cold) == warm_edges
        assert _stable_edge_row(_in_version(cold)[edge.edge_id]) == _stable_edge_row(
            warm_edges[edge.edge_id]
        )
        assert cold["placements"] == warm["placements"]
        # The panel tree is pinned too: same placements, roots and stats.
        assert cold_tree["placements"] == warm_tree["placements"]
        assert cold_tree["roots"] == warm_tree["roots"]
        assert cold_tree["stats"] == warm_tree["stats"]
        assert cold_tree["structural_links"] == warm_tree["structural_links"]
        assert cold["placements"]["sub"]["band"] == "high"

        # A third read still agrees (nothing was lazily pinned/written).
        assert _in_version(core.topology_v3()) == warm_edges
    finally:
        core.db.close()


def test_conflicting_recompute_cannot_remove_an_edge_from_a_pinned_version(
    tmp_path: Path,
) -> None:
    core = _core(tmp_path)
    try:
        edge = _edge("feed", "sub", lifecycle=TopologyEdgeState.STRUCTURAL, support=20, conflict=1)
        core.topology_inference = _warm_ledger((edge,))
        vid = _promote(core, [edge])

        first = core.topology_v3()
        assert edge.edge_id in _in_version(first)
        assert first["placements"]["sub"]["parent"] == "feed"

        # A later recompute marks the pair CONFLICTED in place; the live ledger
        # no longer holds it either.
        core.topology_inference = _cold_ledger(())
        core.db.repos.topology_v3.upsert_edge(
            edge.model_copy(
                update={
                    "lifecycle": TopologyEdgeState.CONFLICTED,
                    "evidence": EdgeEvidence(support=1, conflict=9, conflict_w=9.0),
                }
            )
        )

        second = core.topology_v3()
        assert second["version_id"] == vid
        assert edge.edge_id in _in_version(second)
        assert _in_version(second)[edge.edge_id]["lifecycle"] == "structural"
        assert second["placements"] == first["placements"]
        assert second["placements"]["sub"]["parent"] == "feed"
        assert second["placements"]["sub"]["band"] == "high"
        _assert_panel_agrees(core, second)
    finally:
        core.db.close()


def test_new_version_reflects_new_evidence_and_placement_scores(tmp_path: Path) -> None:
    core = _core(tmp_path)
    try:
        old = _edge("feed", "sub", lifecycle=TopologyEdgeState.PROVISIONAL, support=2)
        core.topology_inference = _warm_ledger((old,))
        v1 = _promote(core, [old])
        first = core.topology_v3()
        assert first["version_id"] == v1
        assert first["placements"]["sub"]["band"] == "high"
        old_score = first["placements"]["sub"]["score"]

        # New evidence: the edge became STRUCTURAL with stronger support.  The
        # next version is pinned from the creation-time evidence, not the read.
        new = old.model_copy(
            update={
                "lifecycle": TopologyEdgeState.STRUCTURAL,
                "evidence": EdgeEvidence(support=40, conflict=0, support_w=38.0, conflict_w=0.0),
            }
        )
        core.topology_inference = _cold_ledger((new,))
        v2 = _promote(core, [new])
        assert v2 != v1
        second = core.topology_v3()
        assert second["version_id"] == v2
        row = _in_version(second)[new.edge_id]
        assert row["lifecycle"] == "structural"
        assert row["evidence"]["support"] == 40
        assert row["strength"] == 38.0
        assert second["placements"]["sub"]["reason"] == "structural"
        assert second["placements"]["sub"]["score"] != old_score
        _assert_panel_agrees(core, second)
    finally:
        core.db.close()


def test_cold_and_warm_cache_paths_return_the_same_pinned_answer(tmp_path: Path) -> None:
    core = _core(tmp_path)
    try:
        edge = _edge("feed", "sub", support=9)
        core.topology_inference = _warm_ledger((edge,))
        vid = _promote(core, [edge])
        warm = core.topology_v3()
        warm_edges = _in_version(warm)

        # A brand-new process on the same database starts with a cold ledger.
        restarted_db = Database(tmp_path / "pin.db")
        restarted = EngineCore(
            EngineConfig(database_path=str(tmp_path / "pin.db"), ha_token="x", learning_enabled=False),
            restarted_db,
            clock=lambda: T0,
        )
        restarted.topology_inference = _cold_ledger((edge,))
        try:
            cold = restarted.topology_v3()
            assert cold["version_id"] == vid
            assert _in_version(cold) == warm_edges
            assert cold["placements"] == warm["placements"]
            _assert_panel_agrees(restarted, cold)
        finally:
            restarted_db.close()
    finally:
        core.db.close()


def test_legacy_unpinned_version_stays_readable_and_is_labelled_live(tmp_path: Path) -> None:
    core = _core(tmp_path)
    try:
        edge = _edge("feed", "sub", lifecycle=TopologyEdgeState.STRUCTURAL, support=9)
        core.topology_inference = _cold_ledger((edge,))
        vid = _promote(core, [edge])
        # Simulate a pre-dev.69 stored row: metadata_json is the legacy [].
        with core.db._lock:  # noqa: SLF001 - test fixture simulating an old row
            core.db._conn.execute(  # noqa: SLF001
                "UPDATE topology_versions_v3 SET metadata_json = '[]' WHERE version_id = ?",
                (vid,),
            )
        payload = core.topology_v3()
        assert payload["version_id"] == vid
        assert edge.edge_id in _in_version(payload)
        assert payload["live_diagnostics"] is True
        assert payload["placements"]["sub"]["parent"] == "feed"
    finally:
        core.db.close()

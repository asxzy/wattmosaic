"""dev.71 item 469: legacy/unpinned topology versions are labelled on /topology/tree too.

Live dev.70: ``/topology/v3`` carried ``live_diagnostics: true`` for the legacy
unpinned version ``topo-1891`` (metadata ``[]``), but ``/topology/tree`` — the
payload the Topology view actually draws — had no such field, so the panel
showed no cue that placements and edge evidence were being recomputed live.
A pinned version owns its snapshot and must not be labelled live.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from wattmosaic_engine.config.settings import EngineConfig
from wattmosaic_engine.contracts import (
    EdgeEvidence,
    EndpointConfigRevision,
    MeasurementEndpoint,
    RelationType,
    TopologyEdgeState,
    TopologyEdgeV3,
)
from wattmosaic_engine.main import EngineCore
from wattmosaic_engine.storage.database import Database

T0 = datetime(2027, 1, 1, 3, 49, 8, tzinfo=UTC)


def _seed_endpoints(db: Database) -> None:
    for endpoint_id, scope in (("feed", "panel_feed"), ("sub", "circuit")):
        db.repos.entities.upsert_endpoint(
            MeasurementEndpoint(
                endpoint_id=endpoint_id,
                kind="ct",
                entity_id=f"sensor.{endpoint_id}_power",
                display_name=endpoint_id,
                scope=scope,
                scope_status="candidate",
                enabled=True,
                created_at=T0,
            )
        )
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
    path = tmp_path / "dev71.db"
    db = Database(path)
    core = EngineCore(
        EngineConfig(database_path=str(path), ha_token="x", learning_enabled=False),
        db,
        clock=lambda: T0,
    )
    _seed_endpoints(db)
    return core


def _promote(core: EngineCore) -> str:
    edge = TopologyEdgeV3(
        edge_id="te-inf::feed::sub",
        relation=RelationType.CONTAINS,
        source_endpoint_id="feed",
        target_endpoint_id="sub",
        lifecycle=TopologyEdgeState.STRUCTURAL,
        declared_by="inference",
        beta=1.0,
        beta_basis="unity",
        evidence=EdgeEvidence(support=9, conflict=0, support_w=8.5, independent_causes=2),
        valid_from=T0,
        pinned=False,
    )
    repo = core.db.repos.topology_v3
    repo.upsert_edge(edge)
    versions = core._v3_topology_service().versions  # noqa: SLF001
    vid = versions.propose_topology([edge], None)
    versions.promote_topology(vid, "test")
    return vid


def test_pinned_version_tree_is_not_labelled_live(tmp_path: Path) -> None:
    core = _core(tmp_path)
    try:
        vid = _promote(core)
        v3 = core.topology_v3()
        tree = core.panel_tree()
        assert v3["version_id"] == vid
        assert v3.get("live_diagnostics") is not True
        assert tree["topology_version"] == vid
        assert tree.get("live_diagnostics") is False
    finally:
        core.db.close()


def test_legacy_unpinned_version_tree_is_labelled_live(tmp_path: Path) -> None:
    core = _core(tmp_path)
    try:
        vid = _promote(core)
        # Simulate a pre-dev.69 stored row: metadata_json is the legacy [].
        with core.db._lock:  # noqa: SLF001 - test fixture simulating an old row
            core.db._conn.execute(  # noqa: SLF001
                "UPDATE topology_versions_v3 SET metadata_json = '[]' WHERE version_id = ?",
                (vid,),
            )
        v3 = core.topology_v3()
        tree = core.panel_tree()
        assert v3["live_diagnostics"] is True
        assert tree["topology_version"] == vid
        assert tree.get("live_diagnostics") is True
    finally:
        core.db.close()


def test_topology_versions_rows_label_unpinned_rows(tmp_path: Path) -> None:
    core = _core(tmp_path)
    try:
        vid = _promote(core)
        pinned_row = next(r for r in core.topology_versions() if r["version_id"] == vid)
        assert pinned_row.get("live_diagnostics") is False
        with core.db._lock:  # noqa: SLF001
            core.db._conn.execute(  # noqa: SLF001
                "UPDATE topology_versions_v3 SET metadata_json = '[]' WHERE version_id = ?",
                (vid,),
            )
        legacy_row = next(r for r in core.topology_versions() if r["version_id"] == vid)
        assert legacy_row.get("live_diagnostics") is True
    finally:
        core.db.close()

"""Regression: ``GET /topology/tree`` stats described the legacy tree, not the placement tree.

``EngineCore.panel_tree`` replaces ``roots`` with the E6 placement tree when
the live ledger has a placement report, but it left ``stats`` as
``build_display_tree_v3`` computed them.  On the 2026-12-21 live recon the
rendered tree had 3 roots (2 circuits + "Unplaced measurements" with 28
readers, max depth 4) and 3 declared panels, while ``stats`` reported
``panels: 0, unplaced_circuits: 0, max_depth: 3``.  The panel prints these
numbers verbatim.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from wattmosaic_engine.config.settings import EngineConfig
from wattmosaic_engine.contracts import (
    EdgeEvidence,
    EdgeLifecycleV3,
    EndpointConfigRevision,
    MappingEdge,
    MeasurementEndpoint,
    Observability,
    PhysicalDevice,
    RelationType,
    TopologyEdgeState,
    TopologyEdgeV3,
)
from wattmosaic_engine.electrical.topology_inference import TopologyInferenceView
from wattmosaic_engine.main import EngineCore
from wattmosaic_engine.storage.database import Database

T0 = datetime(2026, 12, 21, 22, 50, 22, tzinfo=UTC)


def _endpoint(
    endpoint_id: str,
    *,
    scope: str = "circuit",
    panel_id: str | None = None,
    enabled: bool = True,
) -> MeasurementEndpoint:
    return MeasurementEndpoint(
        endpoint_id=endpoint_id,
        kind="ct",
        entity_id=f"sensor.{endpoint_id}_power",
        display_name=endpoint_id,
        scope=scope,
        scope_status="candidate",
        enabled=enabled,
        panel_id=panel_id,
        created_at=T0,
    )


def _contains(
    edge_id: str,
    parent: str,
    child: str,
    lifecycle: TopologyEdgeState,
    *,
    declared_by: str = "inference",
    support: int = 4,
    pinned: bool = False,
) -> TopologyEdgeV3:
    return TopologyEdgeV3(
        edge_id=edge_id,
        relation=RelationType.CONTAINS,
        source_endpoint_id=parent,
        target_endpoint_id=child,
        lifecycle=lifecycle,
        declared_by=declared_by,  # type: ignore[arg-type]
        beta=1.0,
        beta_basis="unity",
        evidence=EdgeEvidence(support=support, support_w=float(support)),
        valid_from=T0,
        pinned=pinned,
    )


def _same_conductor(edge_id: str, a: str, b: str) -> TopologyEdgeV3:
    return TopologyEdgeV3(
        edge_id=edge_id,
        relation=RelationType.SAME_CONDUCTOR,
        source_endpoint_id=a,
        target_endpoint_id=b,
        lifecycle=TopologyEdgeState.CANDIDATE,
        declared_by="inference",
        beta=1.0,
        beta_basis="unity",
        evidence=EdgeEvidence(),
        valid_from=T0,
        pinned=False,
    )


def _mapping_edge(edge_id: str, subject: str, endpoint: str) -> MappingEdge:
    return MappingEdge(
        mapping_edge_id=edge_id,
        subject_kind="device",
        subject_id=subject,
        endpoint_id=endpoint,
        observability=Observability.DIRECT,
        lifecycle=EdgeLifecycleV3.CONFIRMED,
        declared_by="user",
        evidence=EdgeEvidence(),
        valid_from=T0,
    )


def _core(tmp_path: Path, *, disabled: tuple[str, ...] = ()) -> EngineCore:
    path = tmp_path / "tree.db"
    db = Database(path)
    config = EngineConfig(
        database_path=str(path),
        ha_token="x",
        learning_enabled=False,
        disabled_sensors=disabled,
    )
    core = EngineCore(config, db, clock=lambda: T0)
    core._wire_v3_services()  # noqa: SLF001 - the production start path
    return core


def _seed(
    core: EngineCore,
    endpoints: list[MeasurementEndpoint],
    edges: list[TopologyEdgeV3],
    mapping: list[MappingEdge] | None = None,
    devices: list[PhysicalDevice] | None = None,
) -> None:
    entities = core.db.repos.entities
    for endpoint in endpoints:
        row = endpoint.model_dump(mode="json")
        row["metadata"] = {"source": "ha_discovery"}
        entities.upsert_endpoint(row)
        entities.append_endpoint_revision(
            EndpointConfigRevision(
                endpoint_id=endpoint.endpoint_id,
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
    for device in devices or ():
        entities.upsert_device(device)
    versions = core._v3_topology_service().versions  # noqa: SLF001
    repo = core.db.repos.topology_v3
    for edge in edges:
        repo.upsert_edge(edge)
    vid = versions.propose_topology(edges, None)
    versions.promote_topology(vid, "seed")
    if mapping:
        mvid = versions.propose_mapping(mapping, None)
        versions.promote_mapping(mvid, "seed")


def _attach_ledger(
    core: EngineCore,
    edges: list[TopologyEdgeV3],
    *,
    leg_unidentified: frozenset[str] = frozenset(),
) -> None:
    core.topology_inference = TopologyInferenceView(
        edges=tuple(edges),
        clock=lambda: T0,
        at=T0,
        leg_unidentified=leg_unidentified,
    )


def _walk(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    stack = list(nodes)
    while stack:
        node = stack.pop()
        out.append(node)
        stack.extend(node.get("children") or [])
    return out


def _stats(core: EngineCore) -> dict[str, int]:
    return core.panel_tree()["stats"]


def test_stats_follow_the_placement_tree_not_the_legacy_projection(tmp_path: Path) -> None:
    core = _core(tmp_path)
    try:
        endpoints = [
            _endpoint("feed_a", scope="panel_feed", panel_id="panel_a"),
            _endpoint("sub_a", panel_id="panel_a"),
            _endpoint("lonely", panel_id="panel_b"),
        ]
        edges = [
            _contains("e-sub", "feed_a", "sub_a", TopologyEdgeState.STRUCTURAL),
        ]
        _seed(core, endpoints, edges)
        _attach_ledger(core, edges)

        tree = core.panel_tree()
        stats = tree["stats"]

        assert stats["panels"] == 2
        assert stats["circuits"] == 3
        assert stats["channels"] == 3
        assert stats["feed_circuits"] == 1
        assert stats["max_depth"] == 2
        # `lonely` is a root with no children -> drawn under Unplaced measurements.
        assert stats["unplaced_circuits"] == 1
        assert stats["devices"] == 0
        assert stats["unplaced_devices"] == 0
        assert stats["duplicate_feeds"] == 0
        # Sanity: the tree really is the placement tree.
        assert any(
            node.get("id") == "group:Unplaced measurements:1" for node in tree["roots"]
        )
    finally:
        core.db.close()


def test_unplaced_devices_and_devices_are_counted_once(tmp_path: Path) -> None:
    core = _core(tmp_path)
    try:
        endpoints = [
            _endpoint("feed_a", scope="panel_feed", panel_id="panel_a"),
            _endpoint("sub_a", panel_id="panel_a"),
        ]
        edges = [_contains("e-sub", "feed_a", "sub_a", TopologyEdgeState.STRUCTURAL)]
        devices = [
            PhysicalDevice(device_id="dev_oven", name="Oven", origin="user", created_at=T0),
            PhysicalDevice(device_id="dev_ghost", name="Ghost", origin="user", created_at=T0),
        ]
        mapping = [
            _mapping_edge("m-oven", "dev_oven", "sub_a"),
            _mapping_edge("m-ghost", "dev_ghost", "not_an_endpoint"),
        ]
        _seed(core, endpoints, edges, mapping=mapping, devices=devices)
        _attach_ledger(core, edges)

        tree = core.panel_tree()
        stats = tree["stats"]
        assert stats["devices"] == 2
        assert stats["unplaced_devices"] == 1
        kinds = {node.get("id"): node.get("kind") for node in _walk(tree["roots"])}
        assert kinds["device:dev_oven@sub_a"] == "device"
        assert kinds["device:dev_ghost@not_an_endpoint"] == "device"
    finally:
        core.db.close()


def test_both_legs_child_is_drawn_once_and_counted_once(tmp_path: Path) -> None:
    core = _core(tmp_path)
    try:
        endpoints = [
            _endpoint("meter_l1", scope="panel_feed", panel_id="panel_m"),
            _endpoint("meter_l2", scope="panel_feed", panel_id="panel_m"),
            _endpoint("dryer"),
        ]
        edges = [
            _contains("e-l1", "meter_l1", "dryer", TopologyEdgeState.PROVISIONAL),
            _contains("e-l2", "meter_l2", "dryer", TopologyEdgeState.PROVISIONAL),
        ]
        _seed(core, endpoints, edges)
        _attach_ledger(core, edges, leg_unidentified=frozenset({"dryer"}))

        tree = core.panel_tree()
        stats = tree["stats"]
        dryer_nodes = [
            node
            for node in _walk(tree["roots"])
            if node.get("reader_id") == "dryer"
        ]
        # Dev.41 F2: a both_legs child is drawn once under one deterministic
        # primary leg (sorted first here: meter_l1) with a chip naming both,
        # not twice with @parent ids.  It still nests (placement_nests) and is
        # counted once.
        assert len(dryer_nodes) == 1, "both_legs child is drawn once, not under both parents"
        assert dryer_nodes[0]["id"] == "reader:dryer"
        assert "leg not identifiable" in dryer_nodes[0]["chips"][0]["text"]
        assert stats["circuits"] == 3
        assert stats["channels"] == 3
        assert stats["feed_circuits"] == 2
        assert stats["max_depth"] == 2
    finally:
        core.db.close()


def test_user_root_is_not_an_unplaced_circuit(tmp_path: Path) -> None:
    core = _core(tmp_path)
    try:
        endpoints = [
            _endpoint("feed_a", scope="panel_feed", panel_id="panel_a"),
            _endpoint("sub_a", panel_id="panel_a"),
        ]
        edges = [_contains("e-sub", "feed_a", "sub_a", TopologyEdgeState.STRUCTURAL)]
        # A persisted user reject makes sub_a a top-level decision; the ledger
        # adopts it as user_root through apply_user_placements.
        rejected = _contains(
            "u-reject", "feed_a", "sub_a", TopologyEdgeState.REJECTED,
            declared_by="user", pinned=False,
        )
        _seed(core, endpoints, [*edges, rejected])
        _attach_ledger(core, [*edges, rejected])

        tree = core.panel_tree()
        stats = tree["stats"]
        assert tree["placements"]["sub_a"]["reason"] == "user_root"
        # sub_a is a top-level circuit, never listed in the unplaced group; only
        # feed_a (now childless) is unplaced.
        top = [n.get("reader_id") for n in tree["roots"] if n["kind"] == "circuit"]
        assert top == ["sub_a"]
        group = next(n for n in tree["roots"] if n.get("id") == "group:Unplaced measurements:1")
        assert [c.get("reader_id") for c in group["children"]] == ["feed_a"]
        assert stats["unplaced_circuits"] == 1
        assert stats["max_depth"] == 2
    finally:
        core.db.close()


def test_disabled_sensor_leaves_the_stats(tmp_path: Path) -> None:
    core = _core(tmp_path, disabled=("sub_*",))
    try:
        endpoints = [
            _endpoint("feed_a", scope="panel_feed", panel_id="panel_a"),
            _endpoint("sub_a", panel_id="panel_a"),
        ]
        edges = [_contains("e-sub", "feed_a", "sub_a", TopologyEdgeState.STRUCTURAL)]
        _seed(core, endpoints, edges)
        _attach_ledger(core, edges)
        core._apply_disabled_sensors()  # noqa: SLF001

        tree = core.panel_tree()
        stats = tree["stats"]
        assert "sub_a" not in {node.get("reader_id") for node in _walk(tree["roots"])}
        assert stats["circuits"] == 1
        assert stats["channels"] == 1
        assert stats["panels"] == 1
        # feed_a lost its only child and is drawn under the unplaced group.
        assert stats["unplaced_circuits"] == 1
        assert stats["max_depth"] == 2
    finally:
        core.db.close()


def test_same_conductor_feed_pair_counts_as_duplicate_feeds(tmp_path: Path) -> None:
    core = _core(tmp_path)
    try:
        endpoints = [
            _endpoint("feed_a", scope="panel_feed", panel_id="panel_a"),
            _endpoint("feed_b", scope="panel_feed", panel_id="panel_b"),
            _endpoint("load_x", panel_id="panel_a"),
        ]
        edges = [
            _same_conductor("e-dup", "feed_a", "feed_b"),
            _same_conductor("e-load", "feed_a", "load_x"),
        ]
        _seed(core, endpoints, edges)
        _attach_ledger(core, edges)

        stats = _stats(core)
        assert stats["duplicate_feeds"] == 1
        assert stats["feed_circuits"] == 2
        assert stats["circuits"] == 3
        assert stats["panels"] == 2
    finally:
        core.db.close()


def test_never_started_core_keeps_legacy_stats_consistent_with_roots(tmp_path: Path) -> None:
    """Without a live ledger the legacy builder's tree and stats are served unchanged."""
    core = _core(tmp_path)
    try:
        endpoints = [_endpoint("feed_a", scope="panel_feed", panel_id="panel_a")]
        _seed(core, endpoints, [])
        core.topology_inference = None  # never started / no ledger wired
        tree = core.panel_tree()
        assert "placements" not in tree
        stats = tree["stats"]
        assert stats["circuits"] == 1
        assert stats["channels"] == 1
        assert stats["feed_circuits"] == 1
        assert stats["panels"] == 0  # legacy builder never populated panels
    finally:
        core.db.close()


def test_wired_core_without_edges_builds_a_stats_consistent_placement_tree(
    tmp_path: Path,
) -> None:
    """A wired ledger with no edges still renders the placement tree; stats match it."""
    core = _core(tmp_path)
    try:
        endpoints = [_endpoint("feed_a", scope="panel_feed", panel_id="panel_a")]
        _seed(core, endpoints, [])
        tree = core.panel_tree()
        assert "placements" in tree
        stats = tree["stats"]
        assert stats["panels"] == 1
        assert stats["circuits"] == 1
        assert stats["channels"] == 1
        assert stats["feed_circuits"] == 1
        assert stats["unplaced_circuits"] == 1
        assert stats["max_depth"] == 2
    finally:
        core.db.close()

"""dev.40 item 221 slice B: clean single-toggle candidate placement.

A linked but unmapped light that toggles cleanly and moves a unique branch CT
gets a CANDIDATE ``auto_placement`` mapping edge on that branch reader at
runtime, without requiring the manual discover/apply switch.  The existing
clean-single-candidate inference path then publishes a numeric estimate.

The invariants are the ones placement has always had: never a main/panel_feed
row, never a confirmed/user edge, and never an edge or numeric point for an
ambiguous shared/multi-light step.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from wattmosaic_engine.config.settings import EngineConfig
from wattmosaic_engine.contracts import (
    DataQualityReport,
    EdgeEvidence,
    EdgeLifecycleV3,
    EndpointConfigRevision,
    HAEvent,
    InferenceSnapshot,
    MappingEdge,
    MeasurementEndpoint,
    MeasurementType,
    Observability,
    PhysicalDevice,
    ReaderMeasurement,
    ReconciliationV3,
    RelationType,
    TopologyEdgeState,
    TopologyEdgeV3,
)
from wattmosaic_engine.main import EngineCore
from wattmosaic_engine.storage.database import Database

T0 = datetime(2026, 12, 29, 6, 0, 0, tzinfo=UTC)
L2 = "refoss_main_panel_l2"
LIGHTS_CT2 = "refoss_main_panel_lights_ct2"
LIGHTS_CT1 = "refoss_main_panel_lights_ct1"
SUB_L1 = "refoss_sub_panel_l1"

GREAT_ROOM = "light.great_room_living_room_pot_lights"
GREAT_ROOM_DEV = "dev_great_room_pot_lights"
GYM = "light.gym_gym_pot_lights"
GYM_DEV = "dev_gym_pot_lights"
OTHER = "light.hallway_strip_light"
OTHER_DEV = "dev_hallway_strip_light"
CONFIRMED = "switch.kitchen_oven"
CONFIRMED_DEV = "dev_kitchen_oven"


def _endpoint(
    db: Database, endpoint_id: str, *, scope: str, name: str
) -> None:
    entities = db.repos.entities
    entities.upsert_endpoint(
        MeasurementEndpoint(
            endpoint_id=endpoint_id,
            kind="ct",
            entity_id=f"sensor.{endpoint_id}_power",
            display_name=name,
            scope=scope,
            scope_status="candidate",
            enabled=True,
            created_at=T0,
        ).model_dump(mode="json")
    )
    entities.append_endpoint_revision(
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


def _topology_edge(parent: str, child: str) -> TopologyEdgeV3:
    return TopologyEdgeV3(
        edge_id=f"{parent}->{child}",
        relation=RelationType.CONTAINS,
        source_endpoint_id=parent,
        target_endpoint_id=child,
        lifecycle=TopologyEdgeState.STRUCTURAL,
        declared_by="user",
        evidence=EdgeEvidence(),
        valid_from=T0,
        valid_until=None,
        pinned=False,
    )


def _core(tmp_path: Path, *, confirmed: bool = False) -> tuple[EngineCore, list[datetime], Database]:
    path = tmp_path / "auto_place.db"
    db = Database(path)
    now = [T0]
    core = EngineCore(
        EngineConfig(
            database_path=str(path),
            ha_token="x",
            learning_enabled=False,
            # Dev.44: runtime auto-placement is opt-in (F2); these fixtures pin
            # the opt-in clean-single-toggle path.
            auto_placement=True,
        ),
        db,
        clock=lambda: now[0],
    )
    core._wire_v3_services()  # noqa: SLF001 - production start path
    _endpoint(db, L2, scope="panel_feed", name="Main panel L2")
    _endpoint(db, LIGHTS_CT2, scope="circuit", name="Main panel lights CT2")
    _endpoint(db, LIGHTS_CT1, scope="circuit", name="Main panel lights CT1")
    _endpoint(db, SUB_L1, scope="panel_feed", name="Sub panel L1")
    entities = db.repos.entities
    for device_id, name in (
        (GREAT_ROOM_DEV, "Great Room Pot Lights"),
        (GYM_DEV, "Gym Pot Lights"),
        (OTHER_DEV, "Hallway Strip Light"),
        (CONFIRMED_DEV, "Kitchen Oven"),
    ):
        entities.upsert_device(
            PhysicalDevice(
                device_id=device_id, name=name, origin="ha_device", created_at=T0
            )
        )
    for entity_id, device_id in (
        (GREAT_ROOM, GREAT_ROOM_DEV),
        (GYM, GYM_DEV),
        (OTHER, OTHER_DEV),
        (CONFIRMED, CONFIRMED_DEV),
    ):
        assert entities.add_entity_link(
            {
                "entity_id": entity_id,
                "target_kind": "device",
                "target_id": device_id,
                "role": "load_state",
                "valid_from": T0 - timedelta(days=1),
                "declared_by": "user",
            }
        )
    svc = core._v3_topology_service()  # noqa: SLF001
    topo = svc.versions.propose_topology(
        [
            _topology_edge(L2, LIGHTS_CT2),
            _topology_edge(L2, LIGHTS_CT1),
        ],
        None,
    )
    svc.versions.promote_topology(topo, "seed")
    edges = []
    if confirmed:
        edges.append(
            MappingEdge(
                mapping_edge_id=f"me::{CONFIRMED_DEV}->{LIGHTS_CT1}",
                subject_kind="device",
                subject_id=CONFIRMED_DEV,
                endpoint_id=LIGHTS_CT1,
                observability=Observability.DIRECT,
                lifecycle=EdgeLifecycleV3.CONFIRMED,
                declared_by="user",
                evidence=EdgeEvidence(support=4, independent_causes=2),
                valid_from=T0 - timedelta(days=1),
            )
        )
    mvid = svc.versions.propose_mapping(edges, None)
    svc.versions.promote_mapping(mvid, "seed")
    core.snapshot_assembler.restore(
        InferenceSnapshot(
            snapshot_id="snap-1",
            observed_at=T0,
            computed_at=T0,
            versions=svc.versions.current(),
            reader_measurements=[],
            device_estimates=[],
            group_estimates=[],
            residual_estimates=[],
            reconciliation=ReconciliationV3(main_w=0.0),
            system_quality=DataQualityReport(
                timestamp=T0, overall_score=0.9, channels={}, issues=[]
            ),
            stale_sources=[],
            unresolved_events=[],
        )
    )
    return core, now, db


def _reading(reader: str, value: float, at: datetime, seq: int) -> ReaderMeasurement:
    return ReaderMeasurement(
        reader_id=reader,
        observed_at=at,
        received_at=at,
        active_power_w=value,
        phase="l1",
        leg=None,
        voltage_reference_v=None,
        measurement_type=MeasurementType.INSTANTANEOUS,
        measurement_window_ms=1000,
        calibration_version="t@1",
        measurement_basis="instantaneous",
        quality_flags=[],
        sequence=seq,
    )


def _toggle(
    core: EngineCore,
    now: list[datetime],
    *,
    onset: datetime,
    toggles: list[tuple[str, str, str, str | None]],
    readers: dict[str, tuple[float, float]],
) -> None:
    seq = 0
    for tick in range(1, 70):
        for reader, (base, _step) in readers.items():
            seq += 1
            at = onset - timedelta(seconds=15 * (70 - tick))
            now[0] = at
            asyncio.run(core.on_reading(_reading(reader, base, at, seq)))
    now[0] = onset
    for entity_id, from_state, to_state, context_id in toggles:
        event = HAEvent.make(
            entity_id=entity_id,
            observed_at=onset,
            received_at=onset,
            from_state=from_state,
            to_state=to_state,
            context_id=context_id,
            linked=True,
        )
        asyncio.run(core.on_ha_event(event))
    for tick in range(0, 20):
        for reader, (base, step) in readers.items():
            seq += 1
            at = onset + timedelta(seconds=15 * tick)
            now[0] = at
            asyncio.run(core.on_reading(_reading(reader, base + step, at, seq)))


def _drain(core: EngineCore) -> list[Any]:
    published = []
    while True:
        group = core.groups_ready.get_nowait()
        if group is None:
            break
        bundle = core._build_input_bundle(group)  # noqa: SLF001
        if bundle is None:
            continue
        result = core._run_infer_group(bundle)  # noqa: SLF001
        core._publish_group_result(bundle["group"], result, bundle)  # noqa: SLF001
        published.append(result)
    return published


def _active_edges(core: EngineCore) -> list[Any]:
    triple = core.version_service.current()
    return list(core.version_service.mapping_view(triple.mapping_version_id).edges())


def _in_force_for(edges: list[Any], subject_id: str) -> list[Any]:
    hidden = {"retired", "rejected"}
    return [
        edge
        for edge in edges
        if edge.subject_id == subject_id
        and edge.valid_until is None
        and str(getattr(edge.lifecycle, "value", edge.lifecycle)) not in hidden
    ]


def _estimates(published: list[Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for result in published:
        for estimate in result.device_estimates:
            out[estimate.subject_id] = estimate
    return out


def test_great_room_clean_toggle_creates_candidate_edge_and_numeric_point(tmp_path: Path) -> None:
    core, now, db = _core(tmp_path)
    try:
        onset = T0 + timedelta(minutes=30)
        _toggle(
            core,
            now,
            onset=onset,
            toggles=[(GREAT_ROOM, "off", "on", "ctx-gr")],
            readers={
                L2: (1800.0, 114.063),
                LIGHTS_CT2: (240.0, 123.184),
            },
        )
        edges = _active_edges(core)
        great = _in_force_for(edges, GREAT_ROOM_DEV)
        assert [(e.endpoint_id, str(getattr(e.lifecycle, "value", e.lifecycle)), e.declared_by) for e in great] == [
            (LIGHTS_CT2, "candidate", "auto_placement")
        ], f"edges={[(e.mapping_edge_id, e.endpoint_id, e.lifecycle, e.declared_by) for e in edges]}"
        # Never placed on the panel feed main row.
        assert all(e.endpoint_id != L2 for e in edges if e.subject_id == GREAT_ROOM_DEV)

        published = _drain(core)
        estimates = _estimates(published)
        assert GREAT_ROOM_DEV in estimates, published
        estimate = estimates[GREAT_ROOM_DEV]
        assert estimate.point_w is not None
        assert estimate.point_w > 0
        assert estimate.unavailable_reason != "shared_ct_mapping_unconfirmed"
    finally:
        db.close()


def test_gym_panel_feed_only_step_stays_unplaced_with_reason(tmp_path: Path) -> None:
    core, now, db = _core(tmp_path)
    try:
        onset = T0 + timedelta(minutes=30)
        _toggle(
            core,
            now,
            onset=onset,
            toggles=[(GYM, "off", "on", "ctx-gym")],
            readers={SUB_L1: (900.0, 83.549)},
        )
        edges = _active_edges(core)
        assert _in_force_for(edges, GYM_DEV) == []
        published = _drain(core)
        assert GYM_DEV not in _estimates(published)
        tree = core.panel_tree()
        nodes = list(tree["roots"])
        kids: list[dict[str, Any]] = []
        while nodes:
            node = nodes.pop()
            kids.append(node)
            nodes.extend(node.get("children") or [])
        gym = next(n for n in kids if n.get("device_id") == GYM_DEV)
        assert gym["unavailable_reason"] == "unplaced_no_mapping_edge"
    finally:
        db.close()


def test_multi_light_scene_creates_no_edge_and_no_numeric_point(tmp_path: Path) -> None:
    core, now, db = _core(tmp_path)
    try:
        onset = T0 + timedelta(minutes=30)
        _toggle(
            core,
            now,
            onset=onset,
            toggles=[
                (GREAT_ROOM, "on", "off", "ctx-scene"),
                (OTHER, "on", "off", "ctx-scene"),
            ],
            readers={LIGHTS_CT2: (500.0, -170.408)},
        )
        edges = _active_edges(core)
        assert _in_force_for(edges, GREAT_ROOM_DEV) == []
        assert _in_force_for(edges, OTHER_DEV) == []
        published = _drain(core)
        for device_id in (GREAT_ROOM_DEV, OTHER_DEV):
            estimate = _estimates(published).get(device_id)
            if estimate is not None:
                assert estimate.point_w is None
    finally:
        db.close()


def test_confirmed_user_edge_is_never_overwritten_or_duplicated(tmp_path: Path) -> None:
    core, now, db = _core(tmp_path, confirmed=True)
    try:
        before = _in_force_for(_active_edges(core), CONFIRMED_DEV)
        assert len(before) == 1
        onset = T0 + timedelta(minutes=30)
        _toggle(
            core,
            now,
            onset=onset,
            toggles=[(CONFIRMED, "off", "on", "ctx-oven")],
            readers={
                L2: (1800.0, 150.0),
                LIGHTS_CT1: (200.0, 150.0),
            },
        )
        after = _in_force_for(_active_edges(core), CONFIRMED_DEV)
        assert len(after) == 1
        assert after[0].mapping_edge_id == before[0].mapping_edge_id
        assert after[0].declared_by == "user"
        assert str(getattr(after[0].lifecycle, "value", after[0].lifecycle)) == "confirmed"
        assert after[0].endpoint_id == LIGHTS_CT1
        _drain(core)
    finally:
        db.close()

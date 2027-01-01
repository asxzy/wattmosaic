"""dev.63 item 406: implausible CT class contradictions are withheld and repaired.

Live dev.62 defect: the shower fixture
``dev_auto_master_ensuite_bathroom_master_ensuite_bathroom_shower_lights``
(linked to ``light.*``) was placed on ``refoss_sub_panel_bar_fridge_1`` whose
declared label is ``"bar fridge 1"`` -- a class contradiction.  The engine
published ``21.644 W`` on ``/devices``, ``/devices/{id}`` and ``/snapshot``,
counted it in reconciliation, showed a numeric provisional cell on ``/matrix``,
and the runtime auto-placement guard would place a new light fixture on a
declared non-lighting circuit.

Required behaviour pinned here:

1. One shared pure predicate owns the class rule: ``light.*`` fixture mapped to
   a reader whose declared non-blank label lacks ``light``/``lamp``/``lighting``
   is a contradiction; absent/blank labels, missing metadata and non-light
   fixtures are never classified.  The existing planner refusal wording is
   preserved verbatim.
2. The runtime clean-single-toggle placement guard refuses a light on a
   declared non-lighting reader before any edge/version write (no mapping bump,
   no adopted group); compatible lighting labels and non-light fixtures still
   place.
3. Read-layer withholding: ``/devices``, ``/devices/{id}`` and ``/snapshot``
   publish honest UNKNOWN rows (``point_w: null``, ``status: unknown``,
   ``identifiability: insufficient_evidence``, ``method: none``, empty
   confidence, ``unavailable_reason: "implausible_ct_mapping"``), the reason
   wins over record/snapshot reasons, and ``/snapshot`` reconciliation excludes
   the withheld watts (honest ``unknown_w`` remains null, so ``balance_error_w``
   stays null rather than fabricating a 0.0 unknown term).
4. ``/matrix`` grid, cell detail and reader detail neutralise the contradicted
   cell (no numeric power, unknown measurement status, insufficient
   evidence, non-confirmed mapping status, empty confidence), add the
   uncertainty reason naming the declared label, and exclude withheld watts
   from reader totals/residual.  Stored history and ``at=`` views stay raw.
5. Repair: an in-force ``auto_placement`` edge violating the class rule is
   retired append-only and a new mapping version proposed/promoted; user
   declared edges are never touched; only contradicting auto edges retire; a
   repeated repair is a no-op with no version churn.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from wattmosaic_engine.config.settings import EngineConfig
from wattmosaic_engine.contracts import (
    Bounds,
    CellEvents,
    CellVisual,
    ConfidenceVectorV3,
    DeviceEstimate,
    EdgeEvidence,
    EdgeLifecycleV3,
    EndpointConfigRevision,
    EstimateStatus,
    EventGroupStatus,
    EvidenceRef,
    IdentifiabilityStatus,
    InferenceMethod,
    InferenceSnapshot,
    MappingCell,
    MappingEdge,
    MappingStatus,
    MeasurementEndpoint,
    Observability,
    PhysicalDevice,
    ReaderMeasurement,
    ReconciliationV3,
)
from wattmosaic_engine.disaggregation.auto_placement import (
    LIGHT_FIXTURE_DOMAIN,
    LIGHTING_READER_MARKERS,
    _non_lighting_refusal,
    plan_placements,
    reader_roles,
)
from wattmosaic_engine.electrical.ct_class import (
    IMPLAUSIBLE_CT_REASON,
    class_contradiction,
    is_light_fixture,
    is_non_lighting_declared_label,
    uncertainty_reason,
)
from wattmosaic_engine.ingestion.correlation import CorrelationReport, SwitchMatch
from wattmosaic_engine.main import EngineCore
from wattmosaic_engine.mapping.service import MatrixService
from wattmosaic_engine.storage.database import Database

from tests.unit.test_devices_inventory_dev41 import (
    LIGHTS,
    MAIN,
    MAPPED,
    _mapped_estimate,
)
from tests.unit.test_estimate_visibility_dev44 import (
    PLUG,
    PLUG_READER,
    SHOWER,
    SHOWER_GROUP,
    SHOWER_READER,
    VT,
    _snapshot,
)
from tests.unit.test_estimate_visibility_dev45 import (
    _put,
)
from tests.unit.test_matrix_numeric_dev46 import (
    _cell,
    _Source,
)
from tests.unit.test_matrix_numeric_dev46 import (
    _estimate as _matrix_estimate,
)
from tests.unit.test_matrix_numeric_dev46 import (
    _snapshot as _matrix_snapshot,
)
from tests.unit.test_off_transition_identified_dev39 import (
    _estimate as _record_estimate,
)
from tests.unit.test_off_transition_identified_dev39 import (
    _group,
    _record,
)
from tests.unit.test_unmapped_auto_placement_dev40 import (
    GREAT_ROOM,
    GREAT_ROOM_DEV,
    LIGHTS_CT1,
    LIGHTS_CT2,
    SUB_L1,
    _active_edges,
    _drain,
    _estimates,
    _in_force_for,
    _toggle,
)

T0 = datetime(2026, 12, 29, 6, 12, 29, tzinfo=UTC)
BAR_FRIDGE = SHOWER_READER
BAR_FRIDGE_LABEL = "bar fridge 1"


# --------------------------------------------------------------------------- #
# Shared pure predicate
# --------------------------------------------------------------------------- #


def test_shared_predicate_classifies_light_on_declared_non_lighting_reader() -> None:
    labels = {BAR_FRIDGE: BAR_FRIDGE_LABEL, LIGHTS: "lights", "blank": "   "}
    assert is_light_fixture("light.shower_pot_lights") is True
    assert is_light_fixture("switch.kitchen_oven") is False
    assert class_contradiction("light.shower_pot_lights", BAR_FRIDGE, labels) == BAR_FRIDGE_LABEL
    assert class_contradiction("light.shower_pot_lights", LIGHTS, labels) is None
    assert class_contradiction("light.shower_pot_lights", "blank", labels) is None
    assert class_contradiction("light.shower_pot_lights", "missing", labels) is None
    assert class_contradiction("switch.kitchen_oven", BAR_FRIDGE, labels) is None
    # Absent/blank labels are never classified.
    assert class_contradiction("light.shower_pot_lights", BAR_FRIDGE, None) is None
    assert class_contradiction("light.shower_pot_lights", BAR_FRIDGE, {BAR_FRIDGE: None}) is None
    assert class_contradiction("light.shower_pot_lights", BAR_FRIDGE, {BAR_FRIDGE: " "}) is None
    # Lighting markers allow the placement, case-insensitive.
    for label in ("Master Lights", "LAMP circuit", "Lighting", "lamp"):
        assert class_contradiction("light.shower_pot_lights", "r", {"r": label}) is None
    assert is_non_lighting_declared_label(BAR_FRIDGE_LABEL) is True
    assert is_non_lighting_declared_label("  ") is False
    assert is_non_lighting_declared_label("lights") is False


def test_shared_predicate_constants_match_planner_and_preserve_refusal_wording() -> None:
    assert LIGHT_FIXTURE_DOMAIN == "light"
    assert LIGHTING_READER_MARKERS == ("light", "lamp", "lighting")
    refusal = _non_lighting_refusal(
        "light.shower_pot_lights", BAR_FRIDGE, {BAR_FRIDGE: BAR_FRIDGE_LABEL}
    )
    assert refusal == (
        "CT row 'refoss_sub_panel_bar_fridge_1' is declared 'bar fridge 1', "
        "which is not a lighting circuit; a light fixture cannot be placed there automatically"
    )
    assert _non_lighting_refusal(
        "light.shower_pot_lights", LIGHTS, {LIGHTS: "lights"}
    ) is None
    assert _non_lighting_refusal(
        "switch.kitchen_oven", BAR_FRIDGE, {BAR_FRIDGE: BAR_FRIDGE_LABEL}
    ) is None
    assert _non_lighting_refusal(
        "light.shower_pot_lights", BAR_FRIDGE, {BAR_FRIDGE: None}
    ) is None
    assert _non_lighting_refusal(
        "light.shower_pot_lights", BAR_FRIDGE, {BAR_FRIDGE: "  "}
    ) is None


def test_planner_still_refuses_light_on_bar_fridge_label() -> None:
    match = SwitchMatch(
        entity_id="light.master_ensuite_bathroom_master_ensuite_bathroom_shower_pot_lights",
        ct_id=BAR_FRIDGE,
        confidence=0.9,
        response_rate=0.95,
        agreement=0.95,
        typical_w=21.644,
        strength=0.8,
        specificity=0.9,
        symmetry=0.9,
        corroboration=0.65,
    )
    plan = plan_placements(
        report=CorrelationReport(matches=(match,)),
        readers=reader_roles([{"endpoint_id": BAR_FRIDGE, "kind": "ct", "scope": "circuit"}]),
        reader_labels={BAR_FRIDGE: BAR_FRIDGE_LABEL},
    )
    assert plan.accepted == ()
    assert "not a lighting circuit" in plan.refused[match.entity_id]


# --------------------------------------------------------------------------- #
# Fixtures for the engine read layer
# --------------------------------------------------------------------------- #


def _endpoint(
    db: Database,
    endpoint_id: str,
    *,
    scope: str,
    display_name: str | None,
) -> None:
    entities = db.repos.entities
    entities.upsert_endpoint(
        MeasurementEndpoint(
            endpoint_id=endpoint_id,
            kind="ct",
            entity_id=f"sensor.{endpoint_id}_power",
            display_name=display_name,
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


def _mapping_edge(
    subject: str,
    reader: str,
    *,
    lifecycle: EdgeLifecycleV3 = EdgeLifecycleV3.CANDIDATE,
    declared_by: str = "auto_placement",
    kind: str = "device",
) -> MappingEdge:
    return MappingEdge(
        mapping_edge_id=f"m::{subject}->{reader}",
        subject_kind=kind,
        subject_id=subject,
        endpoint_id=reader,
        observability=Observability.INFERRED,
        lifecycle=lifecycle,
        declared_by=declared_by,
        evidence=EdgeEvidence(support=2),
        valid_from=T0 - timedelta(days=1),
    )


def _implausible_snapshot(
    estimates: list[DeviceEstimate],
    *,
    main_w: float = 100.0,
    identified_w: float | None = None,
    residual_w: float | None = None,
) -> InferenceSnapshot:
    snap = _snapshot(estimates)
    if identified_w is None:
        identified_w = sum(
            float(e.point_w)
            for e in estimates
            if e.point_w is not None
            and e.status in (EstimateStatus.ESTIMATED, EstimateStatus.MEASURED)
        )
    if residual_w is None:
        residual_w = main_w - identified_w
    return snap.model_copy(
        update={
            "reconciliation": ReconciliationV3(
                main_w=main_w,
                identified_w=identified_w,
                group_w=0.0,
                unknown_w=None,
                residual_w=residual_w,
            )
        }
    )


def _implausible_core(
    tmp_path: Path,
    *,
    bar_fridge_label: str | None = BAR_FRIDGE_LABEL,
    shower_edge: MappingEdge | None = None,
    snapshot: InferenceSnapshot | None = None,
    shower_entity: str | None = "light.master_ensuite_bathroom_master_ensuite_bathroom_shower_pot_lights",
) -> tuple[EngineCore, Database]:
    """Core with MAIN/LIGHTS plus BAR_FRIDGE (declared label) and the shower."""
    path = tmp_path / "implausible.db"
    db = Database(path)
    core = EngineCore(
        EngineConfig(database_path=str(path), ha_token="x", learning_enabled=False),
        db,
        clock=lambda: T0,
    )
    core._wire_v3_services()  # noqa: SLF001 - production start path
    for endpoint_id, scope, label in (
        (MAIN, "panel_feed", "Main Panel L1"),
        (LIGHTS, "circuit", "Main Panel Lights CT"),
        (BAR_FRIDGE, "circuit", bar_fridge_label),
        (PLUG_READER, "circuit", "Measured Plug"),
    ):
        _endpoint(db, endpoint_id, scope=scope, display_name=label)
    entities = db.repos.entities
    for device_id, name in (
        (SHOWER, "Master Ensuite Shower Pot Lights"),
        (PLUG, "Measured Plug"),
        (MAPPED, "Kitchen Oven"),
    ):
        entities.upsert_device(
            PhysicalDevice(
                device_id=device_id, name=name, origin="ha_device", created_at=T0
            )
        )
    links = [
        ("switch.kitchen_oven", MAPPED),
        ("switch.measured_plug", PLUG),
    ]
    if shower_entity is not None:
        links.append((shower_entity, SHOWER))
    for entity_id, target in links:
        assert entities.add_entity_link(
            {
                "entity_id": entity_id,
                "target_kind": "device",
                "target_id": target,
                "role": "load_state",
                "valid_from": T0 - timedelta(days=1),
                "declared_by": "user",
            }
        )
    versions = core._v3_topology_service().versions  # noqa: SLF001
    edges = [
        _mapping_edge(MAPPED, LIGHTS, lifecycle=EdgeLifecycleV3.CONFIRMED, declared_by="user"),
        _mapping_edge(PLUG, PLUG_READER, lifecycle=EdgeLifecycleV3.CONFIRMED, declared_by="user"),
    ]
    if shower_edge is not None:
        edges.append(shower_edge)
    else:
        edges.append(
            _mapping_edge(SHOWER, BAR_FRIDGE, lifecycle=EdgeLifecycleV3.CANDIDATE)
        )
    mid = versions.propose_mapping(edges, None)
    versions.promote_mapping(mid, "seed")
    if snapshot is None:
        snapshot = _implausible_snapshot(
            [_mapped_estimate(), _shower_numeric_estimate()]
        )
    core.snapshot_assembler.restore(snapshot)
    return core, db


def _shower_numeric_estimate(*, point_w: float = 21.644) -> DeviceEstimate:
    estimate = _record_estimate(
        SHOWER,
        point_w=point_w,
        readers=[BAR_FRIDGE],
        refs=[
            EvidenceRef(kind="observation", id=BAR_FRIDGE),
            EvidenceRef(kind="ha_event", id="hae-shower"),
        ],
    )
    return estimate.model_copy(
        update={
            "status": EstimateStatus.ESTIMATED,
            "method": InferenceMethod.JOINT_DELTA,
            "identifiability": IdentifiabilityStatus.IDENTIFIABLE,
            "bounds": Bounds._point(point_w, "posterior"),
            "confidence": ConfidenceVectorV3(measurement_quality=0.9, identifiability=1.0),
            "display_name": "Master Ensuite Shower Pot Lights",
            "versions": VT,
            "updated_at": T0,
            "unavailable_reason": None,
        }
    )


def _assert_withheld(row: DeviceEstimate) -> None:
    assert row.point_w is None
    assert row.status == EstimateStatus.UNKNOWN
    assert row.identifiability == IdentifiabilityStatus.INSUFFICIENT_EVIDENCE
    assert row.method == InferenceMethod.NONE
    assert row.confidence == ConfidenceVectorV3()
    assert row.unavailable_reason == IMPLAUSIBLE_CT_REASON
    assert row.bounds.lower_w == 0.0 and row.bounds.upper_w is None
    assert row.source_reader_ids == []


# --------------------------------------------------------------------------- #
# Read-layer withholding: /devices, /devices/{id}, /snapshot
# --------------------------------------------------------------------------- #


def test_devices_withholds_shower_row_and_reason_wins_over_record_reason(
    tmp_path: Path,
) -> None:
    snapshot = _implausible_snapshot([
        _mapped_estimate(),
        _shower_numeric_estimate(),
    ])
    core, db = _implausible_core(tmp_path, snapshot=snapshot)
    try:
        # A newer stored placeholder reason must not override the class reason.
        _put(
            db,
            1,
            [
                _shower_numeric_estimate().model_copy(
                    update={
                        "point_w": None,
                        "bounds": Bounds(lower_w=0.0, upper_w=None, basis="non_negativity"),
                        "status": EstimateStatus.UNKNOWN,
                        "identifiability": IdentifiabilityStatus.INSUFFICIENT_EVIDENCE,
                        "method": InferenceMethod.NONE,
                        "confidence": ConfidenceVectorV3(),
                        "unavailable_reason": "shared_ct_mapping_unconfirmed",
                    }
                )
            ],
            group_id=SHOWER_GROUP,
        )
        rows = {row.subject_id: row for row in core.devices_v3()}
        shower = rows[SHOWER]
        _assert_withheld(shower)
        assert core.device_v3(SHOWER) == shower
        # Other rows are unchanged.
        assert rows[MAPPED].point_w == pytest.approx(50.0)
        assert rows[PLUG].unavailable_reason != IMPLAUSIBLE_CT_REASON
    finally:
        db.close()


def test_devices_withholds_confirmed_stored_numeric_shower_record(tmp_path: Path) -> None:
    """Dev.44 E2 hydration must not resurrect a contradicted stored numeric row."""
    core, db = _implausible_core(
        tmp_path,
        snapshot=_implausible_snapshot([_mapped_estimate()]),
    )
    try:
        repo = db.repos.evidence
        repo.put_group_revision(_group(SHOWER_GROUP, 8, EventGroupStatus.CONFIRMED))
        repo.put_record(
            _record(
                8,
                group_id=SHOWER_GROUP,
                estimates=[
                    _mapped_estimate(),
                ],
                created_at=T0,
            )
        )
        # Seed a confirmed numeric shower record through the dev.45 helper shape.
        _put(db, 9, [_shower_numeric_estimate()], group_id="grp-shower-9")
        rows = {row.subject_id: row for row in core.devices_v3()}
        shower = rows[SHOWER]
        _assert_withheld(shower)
        snap = core.snapshot_v3()
        by_id = {e.subject_id: e for e in snap.device_estimates}
        _assert_withheld(by_id[SHOWER])
    finally:
        db.close()


def test_snapshot_withholds_shower_and_reconciles_without_its_watts(tmp_path: Path) -> None:
    snapshot = _implausible_snapshot(
        [_mapped_estimate(), _shower_numeric_estimate()],
        main_w=100.0,
    )
    core, db = _implausible_core(tmp_path, snapshot=snapshot)
    try:
        view = core.snapshot_v3()
        by_id = {e.subject_id: e for e in view.device_estimates}
        _assert_withheld(by_id[SHOWER])
        assert by_id[MAPPED].point_w == pytest.approx(50.0)
        recon = view.reconciliation
        assert recon.identified_w == pytest.approx(50.0)
        assert recon.residual_w == pytest.approx(50.0)
        # Dev.48/51/contract: with no constrained unknown term published,
        # unknown_w stays null and balance_error_w stays null (never a
        # fabricated 0.0); the arithmetic still closes against mains.
        assert recon.unknown_w is None
        assert recon.balance_error_w is None
        assert recon.main_w == pytest.approx(
            recon.identified_w + (recon.group_w or 0.0) + recon.residual_w
        )
        # Persisted snapshot row is untouched.
        assert core.snapshot_assembler.current is snapshot
        assert any(
            e.subject_id == SHOWER and e.point_w == pytest.approx(21.644)
            for e in snapshot.device_estimates
        )
    finally:
        db.close()


def test_non_contradiction_light_on_lighting_label_keeps_numeric_point(
    tmp_path: Path,
) -> None:
    snapshot = _implausible_snapshot(
        [_mapped_estimate(), _shower_numeric_estimate()],
        main_w=100.0,
    )
    core, db = _implausible_core(
        tmp_path,
        bar_fridge_label="Bar Fridge Lights",  # not the live non-lighting label
        snapshot=snapshot,
    )
    try:
        rows = {row.subject_id: row for row in core.devices_v3()}
        assert rows[SHOWER].point_w == pytest.approx(21.644)
        assert rows[SHOWER].unavailable_reason is None
        by_id = {e.subject_id: e for e in core.snapshot_v3().device_estimates}
        assert by_id[SHOWER].point_w == pytest.approx(21.644)
    finally:
        db.close()


def test_blank_or_missing_label_and_non_light_entity_never_withheld(tmp_path: Path) -> None:
    snapshot = _implausible_snapshot(
        [_mapped_estimate(), _shower_numeric_estimate()],
        main_w=100.0,
    )
    core, db = _implausible_core(
        tmp_path,
        bar_fridge_label="   ",
        snapshot=snapshot,
    )
    try:
        rows = {row.subject_id: row for row in core.devices_v3()}
        assert rows[SHOWER].point_w == pytest.approx(21.644)
        assert rows[SHOWER].unavailable_reason is None
    finally:
        db.close()

    # Non-light fixture on the same non-lighting reader: unchanged.
    path = tmp_path / "nonlight.db"
    db2 = Database(path)
    core2 = EngineCore(
        EngineConfig(database_path=str(path), ha_token="x", learning_enabled=False),
        db2,
        clock=lambda: T0,
    )
    core2._wire_v3_services()  # noqa: SLF001
    for endpoint_id, scope, label in (
        (MAIN, "panel_feed", "Main Panel L1"),
        (BAR_FRIDGE, "circuit", BAR_FRIDGE_LABEL),
    ):
        _endpoint(db2, endpoint_id, scope=scope, display_name=label)
    entities = db2.repos.entities
    entities.upsert_device(
        PhysicalDevice(device_id=SHOWER, name="Shower Switch", origin="ha_device", created_at=T0)
    )
    assert entities.add_entity_link(
        {
            "entity_id": "switch.shower_heater",
            "target_kind": "device",
            "target_id": SHOWER,
            "role": "load_state",
            "valid_from": T0 - timedelta(days=1),
            "declared_by": "user",
        }
    )
    versions = core2._v3_topology_service().versions  # noqa: SLF001
    mid = versions.propose_mapping(
        [_mapping_edge(SHOWER, BAR_FRIDGE, lifecycle=EdgeLifecycleV3.CONFIRMED, declared_by="user")],
        None,
    )
    versions.promote_mapping(mid, "seed")
    core2.snapshot_assembler.restore(_implausible_snapshot([_shower_numeric_estimate()]))
    try:
        rows = {row.subject_id: row for row in core2.devices_v3()}
        assert rows[SHOWER].point_w == pytest.approx(21.644)
        assert rows[SHOWER].unavailable_reason is None
    finally:
        db2.close()


# --------------------------------------------------------------------------- #
# Runtime auto-placement guard
# --------------------------------------------------------------------------- #


def _runtime_core(
    tmp_path: Path,
    *,
    bar_fridge_label: str | None = "bar fridge 1",
    entity_id: str = GREAT_ROOM,
    device_id: str = GREAT_ROOM_DEV,
    include_lighting_reader: bool = True,
) -> tuple[EngineCore, list[datetime], Database]:
    path = tmp_path / "auto_implausible.db"
    db = Database(path)
    now = [T0]
    core = EngineCore(
        EngineConfig(
            database_path=str(path),
            ha_token="x",
            learning_enabled=False,
            auto_placement=True,
        ),
        db,
        clock=lambda: now[0],
    )
    core._wire_v3_services()  # noqa: SLF001
    _endpoint(db, MAIN, scope="panel_feed", display_name="Main panel L1")
    _endpoint(db, LIGHTS_CT2, scope="circuit", display_name="Main panel lights CT2")
    _endpoint(db, LIGHTS_CT1, scope="circuit", display_name="Main panel lights CT1")
    _endpoint(db, SUB_L1, scope="panel_feed", display_name="Sub panel L1")
    _endpoint(db, BAR_FRIDGE, scope="circuit", display_name=bar_fridge_label)
    entities = db.repos.entities
    for dev_id, name in (
        (device_id, "Great Room Pot Lights"),
        ("dev_other_light", "Other Light"),
    ):
        entities.upsert_device(
            PhysicalDevice(device_id=dev_id, name=name, origin="ha_device", created_at=T0)
        )
    for ent, dev in ((entity_id, device_id), ("light.other", "dev_other_light")):
        assert entities.add_entity_link(
            {
                "entity_id": ent,
                "target_kind": "device",
                "target_id": dev,
                "role": "load_state",
                "valid_from": T0 - timedelta(days=1),
                "declared_by": "user",
            }
        )
    svc = core._v3_topology_service()  # noqa: SLF001
    from tests.unit.test_unmapped_auto_placement_dev40 import _topology_edge

    topo = svc.versions.propose_topology(
        [_topology_edge(MAIN, LIGHTS_CT2), _topology_edge(MAIN, LIGHTS_CT1)], None
    )
    svc.versions.promote_topology(topo, "seed")
    mvid = svc.versions.propose_mapping([], None)
    svc.versions.promote_mapping(mvid, "seed")
    core.snapshot_assembler.restore(
        _implausible_snapshot([_mapped_estimate()], main_w=0.0, identified_w=0.0, residual_w=0.0)
    )
    return core, now, db


def test_runtime_guard_refuses_light_on_declared_non_lighting_reader(tmp_path: Path) -> None:
    core, now, db = _runtime_core(tmp_path, bar_fridge_label="bar fridge 1")
    try:
        before = core.version_service.current().mapping_version_id
        onset = T0 + timedelta(minutes=30)
        _toggle(
            core,
            now,
            onset=onset,
            toggles=[(GREAT_ROOM, "off", "on", "ctx-barfridge")],
            readers={BAR_FRIDGE: (240.0, 21.644)},
        )
        assert _in_force_for(_active_edges(core), GREAT_ROOM_DEV) == []
        assert core.version_service.current().mapping_version_id == before
        _drain(core)
        edges = [e for e in _active_edges(core) if e.endpoint_id == BAR_FRIDGE]
        assert edges == []
    finally:
        db.close()


def test_runtime_guard_allows_lighting_label_and_non_light_entity(tmp_path: Path) -> None:
    # Lighting-compatible label keeps the placement.
    core, now, db = _runtime_core(tmp_path, bar_fridge_label="Bar Fridge Lights")
    try:
        onset = T0 + timedelta(minutes=30)
        _toggle(
            core,
            now,
            onset=onset,
            toggles=[(GREAT_ROOM, "off", "on", "ctx-lights")],
            readers={BAR_FRIDGE: (240.0, 21.644)},
        )
        edges = _in_force_for(_active_edges(core), GREAT_ROOM_DEV)
        assert [(e.endpoint_id, str(getattr(e.lifecycle, "value", e.lifecycle))) for e in edges] == [
            (BAR_FRIDGE, "candidate")
        ]
        published = _drain(core)
        assert GREAT_ROOM_DEV in _estimates(published)
    finally:
        db.close()

    # Blank declared label leaves the old behaviour (no classification).
    core2, now2, db2 = _runtime_core(
        tmp_path / "blank", bar_fridge_label="  "
    )
    try:
        onset = T0 + timedelta(minutes=30)
        _toggle(
            core2,
            now2,
            onset=onset,
            toggles=[(GREAT_ROOM, "off", "on", "ctx-blank")],
            readers={BAR_FRIDGE: (240.0, 21.644)},
        )
        edges = _in_force_for(_active_edges(core2), GREAT_ROOM_DEV)
        assert [e.endpoint_id for e in edges] == [BAR_FRIDGE]
    finally:
        db2.close()

    # A switch (non-light domain) on a non-lighting reader still places.
    core3, now3, db3 = _runtime_core(
        tmp_path / "switch",
        bar_fridge_label="bar fridge 1",
        entity_id="switch.kettle",
        device_id="dev_kettle",
    )
    try:
        onset = T0 + timedelta(minutes=30)
        _toggle(
            core3,
            now3,
            onset=onset,
            toggles=[("switch.kettle", "off", "on", "ctx-kettle")],
            readers={BAR_FRIDGE: (240.0, 21.644)},
        )
        edges = _in_force_for(_active_edges(core3), "dev_kettle")
        assert [e.endpoint_id for e in edges] == [BAR_FRIDGE]
    finally:
        db3.close()


# --------------------------------------------------------------------------- #
# /matrix grid, cell detail, reader detail
# --------------------------------------------------------------------------- #


def _shower_matrix_cell() -> MappingCell:
    """Stored CONFIRMED numeric shower cell on the declared non-lighting CT."""
    base = _cell(
        SHOWER,
        BAR_FRIDGE,
        power_w=21.644,
        mapping_status=MappingStatus.CONFIRMED,
        observability=Observability.DIRECT,
        visual=CellVisual.CONFIRMED_INFERRED,
        status=EstimateStatus.MEASURED,
        ident=IdentifiabilityStatus.IDENTIFIABLE,
        versions=VT,
    )
    return base.model_copy(
        update={
            "event_association": CellEvents(
                matched_event_count=4, confirmed_match_count=2
            ),
            "confidence": ConfidenceVectorV3(
                measurement_quality=0.9, freshness=0.5
            ),
        }
    )


def test_matrix_grid_cell_and_reader_neutralise_contradicted_cell(tmp_path: Path) -> None:
    core, db = _implausible_core(
        tmp_path,
        snapshot=_implausible_snapshot(
            [_mapped_estimate(), _shower_numeric_estimate()],
            main_w=200.0,
        ),
    )
    try:
        db.repos.mapping.upsert_cells(
            [_shower_matrix_cell()], mapping_version_id=VT.mapping_version_id, at=T0
        )
        payload = core.matrix_payload()
        by_row = {cell.row_id: cell for cell in payload.cells}
        shower = by_row[SHOWER]
        assert shower.power.estimated_power_w is None
        assert shower.power.measurement_status == EstimateStatus.UNKNOWN
        assert shower.identifiability == IdentifiabilityStatus.INSUFFICIENT_EVIDENCE
        assert shower.mapping.mapping_status != MappingStatus.CONFIRMED
        assert shower.mapping.mapping_status == MappingStatus.UNKNOWN
        assert shower.confidence == ConfidenceVectorV3()
        # Other cells keep their numeric point.
        assert by_row[MAPPED].power.estimated_power_w == pytest.approx(50.0)

        detail = core.matrix_cell_detail(SHOWER, BAR_FRIDGE)
        assert detail.cell == shower
        assert any(
            BAR_FRIDGE_LABEL in reason and "non-lighting" in reason and "implausible" in reason
            for reason in detail.uncertainty_reasons
        )
        expected_reason = (
            "mapped to declared non-lighting circuit 'bar fridge 1' while the load "
            "is a light fixture — estimate withheld as implausible"
        )
        assert expected_reason in detail.uncertainty_reasons
        assert expected_reason == uncertainty_reason(BAR_FRIDGE_LABEL)

        reader = core.matrix_reader_detail(BAR_FRIDGE)
        assert reader.known_contrib_w is None
        assert reader.known_contributions == []
        # Stored current row + history are untouched.
        raw = db.repos.mapping.cells_as_of(T0 + timedelta(seconds=1))
        stored = [c for c in raw if c["row_id"] == SHOWER and c["reader_id"] == BAR_FRIDGE]
        assert stored and stored[0]["power_json"]["estimated_power_w"] == pytest.approx(21.644)
    finally:
        db.close()


def test_matrix_reader_totals_exclude_withheld_watts_and_residual_reconciles(
    tmp_path: Path,
) -> None:
    snap = _implausible_snapshot(
        [_mapped_estimate(), _shower_numeric_estimate()], main_w=200.0
    )
    snap = snap.model_copy(
        update={
            "reader_measurements": [
                ReaderMeasurement(
                    reader_id=BAR_FRIDGE,
                    observed_at=T0,
                    received_at=T0,
                    active_power_w=100.0,
                    phase="unknown",
                    measurement_type="instantaneous",
                    calibration_version="dev63",
                    measurement_basis="monitor_reported",
                    sequence=1,
                )
            ],
            "residual_estimates": [],
        }
    )
    core, db = _implausible_core(tmp_path, snapshot=snap)
    try:
        db.repos.mapping.upsert_cells(
            [_shower_matrix_cell()], mapping_version_id=VT.mapping_version_id, at=T0
        )
        payload = core.matrix_payload()
        column = payload.reader_totals[BAR_FRIDGE]
        assert column.known_contrib_w is None
        assert column.known_contributions == []
        assert column.residual_w == pytest.approx(100.0)
        detail = core.matrix_reader_detail(BAR_FRIDGE)
        assert detail.known_contrib_w is None
        assert detail.residual_w == pytest.approx(100.0)
        assert detail.known_contributions == []
    finally:
        db.close()


def test_matrix_contradicted_cell_stored_numeric_cannot_resurrect_overlay() -> None:
    """Stored numeric cell with no snapshot estimate still neutralises."""
    cell = _shower_matrix_cell()
    service = MatrixService(
        _Source([cell]),
        versions=VT,
        placed_device_ids=frozenset({SHOWER}),
        implausible_ct={("device", SHOWER, BAR_FRIDGE): BAR_FRIDGE_LABEL},
    )
    snap = _matrix_snapshot(
        [_matrix_estimate(SHOWER, 21.644, reader=BAR_FRIDGE, versions=VT)],
        readings={BAR_FRIDGE: 100.0},
    )
    payload = service.payload(snapshot=snap)
    view = next(c for c in payload.cells if c.row_id == SHOWER)
    assert view.power.estimated_power_w is None
    assert view.mapping.mapping_status == MappingStatus.UNKNOWN
    assert payload.reader_totals[BAR_FRIDGE].known_contrib_w is None
    # Historical at= view stays raw stored evidence.
    from wattmosaic_engine.mapping.service import MatrixFilters

    historical = service.payload(
        MatrixFilters(at=T0 + timedelta(seconds=1)), snapshot=snap
    )
    assert historical.cells[0].power.estimated_power_w == pytest.approx(21.644)


# --------------------------------------------------------------------------- #
# Repair: retire in-force auto_placement edges violating the class rule
# --------------------------------------------------------------------------- #


def _set_mapping(
    core: EngineCore,
    edges: list[MappingEdge],
) -> str:
    versions = core._v3_topology_service().versions  # noqa: SLF001
    mid = versions.propose_mapping(edges, None)
    versions.promote_mapping(mid, "seed-edges")
    return mid


def test_startup_retires_contradicting_auto_edge_and_keeps_user_edge(
    tmp_path: Path,
) -> None:
    from tests.unit.test_topology_bootstrap import _StubSource

    core, db = _implausible_core(
        tmp_path,
        shower_edge=_mapping_edge(
            SHOWER, BAR_FRIDGE, lifecycle=EdgeLifecycleV3.CANDIDATE, declared_by="auto_placement"
        ),
    )
    try:
        # A user-declared edge on the same non-lighting reader for a non-light
        # device must stay untouched.
        user_edge = MappingEdge(
            mapping_edge_id="m::user-kitchen->barfridge",
            subject_kind="device",
            subject_id="dev_user_kitchen",
            endpoint_id=BAR_FRIDGE,
            observability=Observability.DIRECT,
            lifecycle=EdgeLifecycleV3.CONFIRMED,
            declared_by="user",
            evidence=EdgeEvidence(support=2),
            valid_from=T0 - timedelta(days=1),
        )
        db.repos.entities.upsert_device(
            PhysicalDevice(device_id="dev_user_kitchen", name="Kitchen Plug", origin="user", created_at=T0)
        )
        assert db.repos.entities.add_entity_link(
            {
                "entity_id": "switch.user_kitchen",
                "target_kind": "device",
                "target_id": "dev_user_kitchen",
                "role": "load_state",
                "valid_from": T0 - timedelta(days=1),
                "declared_by": "user",
            }
        )
        versions = core._v3_topology_service().versions  # noqa: SLF001
        current = versions.current()
        edges = list(versions.mapping_view(current.mapping_version_id).edges())
        edges.append(user_edge)
        _set_mapping(core, edges)
        before_number = versions.current().mapping_version_id

        core.hasource = _StubSource([], {})  # type: ignore[assignment]
        asyncio.run(core.start(start_loops=False))

        now_versions = core._v3_topology_service().versions  # noqa: SLF001
        current_id = now_versions.current().mapping_version_id
        assert current_id != before_number
        active_edges = list(now_versions.mapping_view(current_id).edges())
        shower_edges = [
            e
            for e in active_edges
            if e.subject_id == SHOWER and e.endpoint_id == BAR_FRIDGE
        ]
        assert shower_edges == []
        kept = [e for e in active_edges if e.subject_id == "dev_user_kitchen"]
        assert len(kept) == 1 and kept[0].mapping_edge_id == "m::user-kitchen->barfridge"
        # The auto edge row is retired append-only (not deleted).
        db_edges = db.repos.mapping.mapping_edges(current_id)
        retired = [
            row
            for row in db.repos.mapping.mapping_edges(before_number)
            if row["subject_id"] == SHOWER
        ]
        assert retired and all(
            str(row["lifecycle"]) == "retired" and row.get("valid_until")
            for row in retired
        )
        # Repeated repair is a no-op: no version churn.
        assert core.retire_implausible_auto_placement_edges(
            at=T0 + timedelta(minutes=5)
        ) is None
        assert now_versions.current().mapping_version_id == current_id
        assert db_edges == db.repos.mapping.mapping_edges(current_id)
    finally:
        db.close()


def test_repair_with_no_contradicting_auto_edges_is_noop(tmp_path: Path) -> None:
    core, db = _implausible_core(
        tmp_path,
        shower_edge=_mapping_edge(
            SHOWER, LIGHTS, lifecycle=EdgeLifecycleV3.CANDIDATE, declared_by="auto_placement"
        ),
    )
    try:
        versions = core._v3_topology_service().versions  # noqa: SLF001
        before = versions.current().mapping_version_id
        assert core.retire_implausible_auto_placement_edges(at=T0) is None
        assert versions.current().mapping_version_id == before
    finally:
        db.close()

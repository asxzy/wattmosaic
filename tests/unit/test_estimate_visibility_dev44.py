"""dev.44 E2/E3/E5: estimate visibility and auto-placement authority.

Failing-first pins for three findings from the dev.43 review:

* E2 (estimate visibility): a confirmed positive stored interpretation record
  (using the live shower shape: rev 8, confirmed, 21.644 W point-width
  posterior bounds, ``joint_delta``, ``identifiable``, no unavailable reason)
  must be visible on ``/devices`` + ``/devices/{id}``, in
  ``/snapshot.device_estimates`` and survive an engine restart/first publish.
  A zero-watt ``measured`` plug record must not show ``not_yet_estimated``.
  Missing records and a failing evidence repository keep the generic
  ``not_yet_estimated`` fallback.
* E3 (matrix consistency): a cell with no point estimate must never publish
  stale point-only bounds or ``identifiable`` alongside ``unknown``/null —
  the shower cell, row detail and cell detail must agree.
* E5 (auto-placement authority): stored ``config.auto_placement: false`` must
  prevent runtime placement (no edge, no mapping version).  With ``true`` a
  clean single toggle still places, while a noisy multi-reader/automation
  group is rejected even when placement is enabled.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from wattmosaic_engine.config.settings import EngineConfig
from wattmosaic_engine.contracts import (
    Bounds,
    CellEvents,
    CellMapping,
    CellProvenance,
    CellTimestamps,
    ConfidenceVectorV3,
    DataQualityReport,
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
    MappingStatus,
    MeasurementEndpoint,
    Observability,
    PhysicalDevice,
    ReconciliationV3,
    VersionTriple,
)
from wattmosaic_engine.main import EngineCore
from wattmosaic_engine.mapping.projection import _cell_power
from wattmosaic_engine.mapping.service import MatrixService
from wattmosaic_engine.storage.database import Database

from tests.unit.test_devices_inventory_dev41 import (
    LIGHTS,
    MAIN,
    MAPPED,
    _mapped_estimate,
)
from tests.unit.test_off_transition_identified_dev39 import (
    _estimate,
    _group,
    _record,
)
from tests.unit.test_unmapped_auto_placement_dev40 import (
    GREAT_ROOM,
    GREAT_ROOM_DEV,
    LIGHTS_CT1,
    LIGHTS_CT2,
    _active_edges,
    _core,
    _drain,
    _estimates,
    _in_force_for,
    _toggle,
)

T0 = datetime(2026, 12, 29, 6, 12, 29, tzinfo=UTC)
SHOWER = "dev_auto_master_ensuite_bathroom_master_ensuite_bathroom_shower_lights"
SHOWER_READER = "refoss_sub_panel_bar_fridge_1"
SHOWER_GROUP = "grp-821e751103c3e54f"
PLUG = "dev_auto_plug_measured"
PLUG_READER = "plug_8ccaa2b1f8ee3875fe3a48c3ff222030"
PLUG_ENTITY = "switch.measured_plug"
VT = VersionTriple(
    topology_version_id="topo-44", mapping_version_id="map-44", model_set_id="mset-44"
)


def _snapshot(estimates: list[Any] | None = None) -> InferenceSnapshot:
    return InferenceSnapshot(
        snapshot_id="snap-44",
        observed_at=T0,
        computed_at=T0,
        versions=VT,
        reader_measurements=[],
        device_estimates=list(estimates or []),
        group_estimates=[],
        residual_estimates=[],
        reconciliation=ReconciliationV3(main_w=100.0),
        system_quality=DataQualityReport(
            timestamp=T0, overall_score=0.9, channels={}, issues=[]
        ),
        stale_sources=[],
        unresolved_events=[],
    )


def _endpoint(
    db: Database, endpoint_id: str, *, scope: str, display_name: str | None = None
) -> None:
    entities = db.repos.entities
    entities.upsert_endpoint(
        MeasurementEndpoint(
            endpoint_id=endpoint_id,
            kind="ct",
            entity_id=f"sensor.{endpoint_id}_power",
            display_name=endpoint_id if display_name is None else display_name,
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


def _inventory_core(
    tmp_path: Path,
    *,
    snapshot: InferenceSnapshot | None = None,
    with_stored: bool = False,
) -> tuple[EngineCore, Database]:
    """Core with MAIN/LIGHTS placed and SHOWER linked to SHOWER_READER."""
    path = tmp_path / "visibility.db"
    db = Database(path)
    core = EngineCore(
        EngineConfig(database_path=str(path), ha_token="x", learning_enabled=False),
        db,
        clock=lambda: T0,
    )
    core._wire_v3_services()  # noqa: SLF001 - production start path
    entities = db.repos.entities
    for endpoint_id, scope in (
        (MAIN, "panel_feed"),
        (LIGHTS, "circuit"),
        (SHOWER_READER, "circuit"),
        (PLUG_READER, "circuit"),
    ):
        # dev.63: SHOWER_READER is the live bar-fridge row id; the fixture's
        # light placement is a legitimate lighting placement here, so declare
        # the row as a lighting circuit (the live label "bar fridge 1" is
        # pinned by test_implausible_ct_dev63).
        _endpoint(db, endpoint_id, scope=scope, display_name=(
            "Master Ensuite Shower Lights" if endpoint_id == SHOWER_READER else endpoint_id
        ))
    entities.upsert_device(
        PhysicalDevice(device_id=SHOWER, name="Master Ensuite Shower Pot Lights", origin="ha_device", created_at=T0)
    )
    entities.upsert_device(
        PhysicalDevice(device_id=PLUG, name="Measured Plug", origin="ha_device", created_at=T0)
    )
    entities.upsert_device(
        PhysicalDevice(device_id=MAPPED, name="Kitchen Oven", origin="user", created_at=T0)
    )
    links = [
        ("light.shower_pot_lights", SHOWER),
        (PLUG_ENTITY, PLUG),
        ("switch.kitchen_oven", MAPPED),
    ]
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
    from wattmosaic_engine.contracts import MappingEdge

    def edge(subject: str, reader: str, lifecycle: EdgeLifecycleV3 = EdgeLifecycleV3.CONFIRMED) -> MappingEdge:
        return MappingEdge(
            mapping_edge_id=f"m::{subject}->{reader}",
            subject_kind="device",
            subject_id=subject,
            endpoint_id=reader,
            observability=Observability.DIRECT if reader == PLUG_READER else Observability.INFERRED,
            lifecycle=lifecycle,
            declared_by="user",
            evidence=EdgeEvidence(support=2),
            valid_from=T0 - timedelta(days=1),
        )

    mapping_edges = [
        edge(MAPPED, LIGHTS),
        edge(SHOWER, SHOWER_READER, EdgeLifecycleV3.CANDIDATE),
        edge(PLUG, PLUG_READER),
    ]
    mvid = versions.propose_mapping(mapping_edges, None)
    versions.promote_mapping(mvid, "seed")
    core.snapshot_assembler.restore(
        snapshot if snapshot is not None else _snapshot([])
    )
    if with_stored:
        _seed_records(db)
    return core, db


def _shower_estimate() -> Any:
    estimate = _estimate(
        SHOWER,
        point_w=21.644,
        readers=[SHOWER_READER],
        refs=[
            EvidenceRef(kind="observation", id=SHOWER_READER),
            EvidenceRef(kind="ha_event", id="hae-shower"),
        ],
    )
    return estimate.model_copy(
        update={"bounds": Bounds._point(21.644, "posterior")}
    )


def _measured_plug_estimate() -> Any:
    estimate = _estimate(
        PLUG,
        point_w=0.0,
        status=EstimateStatus.MEASURED,
        method=InferenceMethod.DIRECT_READING,
        readers=[PLUG_READER],
        refs=[EvidenceRef(kind="observation", id=PLUG_READER)],
    )
    return estimate.model_copy(
        update={
            "status": EstimateStatus.MEASURED,
            "method": InferenceMethod.DIRECT_READING,
            "bounds": Bounds._point(0.0, "posterior"),
            "source_reader_ids": [PLUG_READER],
            "evidence_refs": [EvidenceRef(kind="observation", id=PLUG_READER)],
        }
    )


def _unknown_plug_estimate() -> Any:
    from wattmosaic_engine.contracts import DeviceEstimate

    return DeviceEstimate(
        subject_kind="device",
        subject_id=PLUG,
        point_w=None,
        bounds=Bounds(lower_w=0.0, upper_w=None, basis="non_negativity"),
        status=EstimateStatus.UNKNOWN,
        identifiability=IdentifiabilityStatus.INSUFFICIENT_EVIDENCE,
        method=InferenceMethod.NONE,
        confidence=ConfidenceVectorV3(),
        source_reader_ids=[],
        evidence_refs=[],
        versions=VT,
        updated_at=T0,
    )


def _seed_records(db: Database) -> None:
    repo = db.repos.evidence
    repo.put_group_revision(_group(SHOWER_GROUP, 8, EventGroupStatus.CONFIRMED))
    repo.put_record(
        _record(
            8,
            group_id=SHOWER_GROUP,
            estimates=[_shower_estimate()],
            created_at=T0,
        )
    )
    repo.put_group_revision(_group("grp-plug", 3, EventGroupStatus.CONFIRMED))
    measured = _measured_plug_estimate()
    repo.put_record(
        _record(
            3,
            group_id="grp-plug",
            estimates=[measured],
            created_at=T0 + timedelta(seconds=10),
        )
    )


def _rows_by_id(core: EngineCore) -> dict[str, Any]:
    return {row.subject_id: row for row in core.devices_v3()}


# --------------------------------------------------------------------------- #
# E2: confirmed positive record is visible everywhere.
# --------------------------------------------------------------------------- #


def test_confirmed_positive_stored_record_surfaces_on_devices_detail_and_snapshot(
    tmp_path: Path,
) -> None:
    core, db = _inventory_core(tmp_path, snapshot=_snapshot([_mapped_estimate()]))
    try:
        _seed_records(db)
        rows = _rows_by_id(core)
        shower = rows[SHOWER]
        assert shower.point_w == pytest.approx(21.644)
        assert shower.status == EstimateStatus.ESTIMATED
        assert shower.identifiability == IdentifiabilityStatus.IDENTIFIABLE
        assert shower.method == InferenceMethod.JOINT_DELTA
        assert shower.bounds.lower_w == pytest.approx(21.644)
        assert shower.bounds.upper_w == pytest.approx(21.644)
        assert shower.bounds.basis == "posterior"
        assert shower.unavailable_reason is None
        # /devices/{id} agrees with the list row.
        assert core.device_v3(SHOWER) == shower
        # Snapshot read view includes the confirmed shower estimate and keeps
        # the published MAPPED estimate.
        snap = core.snapshot_v3()
        by_id = {e.subject_id: e for e in snap.device_estimates}
        assert SHOWER in by_id, [e.subject_id for e in snap.device_estimates]
        assert by_id[SHOWER].point_w == pytest.approx(21.644)
        assert by_id[SHOWER].status == EstimateStatus.ESTIMATED
        assert MAPPED in by_id
        # Stored snapshot row itself is untouched by the read overlay.
        assert [e.subject_id for e in core.snapshot_assembler.current.device_estimates] == [MAPPED]
    finally:
        db.close()


def test_zero_watt_measured_plug_is_not_not_yet_estimated(tmp_path: Path) -> None:
    core, db = _inventory_core(tmp_path)
    try:
        _seed_records(db)
        plug = _rows_by_id(core)[PLUG]
        assert plug.point_w == pytest.approx(0.0)
        assert plug.status == EstimateStatus.MEASURED
        assert plug.identifiability == IdentifiabilityStatus.IDENTIFIABLE
        assert plug.method == InferenceMethod.DIRECT_READING
        assert plug.unavailable_reason != "not_yet_estimated"
        assert plug.unavailable_reason is None
        assert plug.bounds.lower_w == pytest.approx(0.0)
        assert plug.bounds.upper_w == pytest.approx(0.0)
    finally:
        db.close()


def test_newest_provisional_unknown_plug_falls_back_to_confirmed_measured_record(
    tmp_path: Path,
) -> None:
    """Live dev.44 plug shape: newest record provisional/unknown, older measured."""
    core, db = _inventory_core(tmp_path)
    try:
        repo = db.repos.evidence
        measured = _measured_plug_estimate()
        repo.put_group_revision(_group("grp-plug", 1, EventGroupStatus.CONFIRMED))
        repo.put_record(_record(1, group_id="grp-plug", estimates=[measured], created_at=T0))
        unknown = _unknown_plug_estimate()
        repo.put_group_revision(_group("grp-plug-u", 2, EventGroupStatus.PROVISIONAL))
        repo.put_record(
            _record(
                2,
                group_id="grp-plug-u",
                status=EventGroupStatus.PROVISIONAL,
                estimates=[unknown],
                created_at=T0 + timedelta(seconds=10),
            )
        )
        plug = _rows_by_id(core)[PLUG]
        assert plug.point_w == pytest.approx(0.0)
        assert plug.status == EstimateStatus.MEASURED
        assert plug.unavailable_reason is None
    finally:
        db.close()


def test_missing_records_and_repo_errors_keep_not_yet_estimated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    core, db = _inventory_core(tmp_path)
    try:
        for subject in (SHOWER, PLUG):
            row = _rows_by_id(core)[subject]
            assert row.point_w is None
            assert row.unavailable_reason == "not_yet_estimated"

        def _boom(*_a: Any, **_k: Any) -> Any:
            raise RuntimeError("corrupt evidence read")

        monkeypatch.setattr(db.repos.evidence, "device_records_from_v3", _boom)
        row = _rows_by_id(core)[SHOWER]
        assert row.point_w is None
        assert row.unavailable_reason == "not_yet_estimated"
    finally:
        db.close()


def _publish_other_result(core: EngineCore) -> Any:
    """Publish one unrelated confirmed result through the real assembler."""
    from wattmosaic_engine.contracts import JointInferenceResult

    result = JointInferenceResult(
        result_id="",
        status=EventGroupStatus.CONFIRMED,
        device_estimates=[],
        group_estimates=[],
        unknown_estimates=[],
        candidates=[],
        matches={},
        residual_w_by_reader={},
        versions=core.version_service.current(),
        computed_at=T0 + timedelta(seconds=5),
    )
    return core.snapshot_assembler.on_result(result)


def test_restart_first_publish_keeps_confirmed_estimate(tmp_path: Path) -> None:
    core, db = _inventory_core(tmp_path)
    try:
        _seed_records(db)
        # Publish once so S17 holds the snapshot carrying the shower point.
        published = _publish_other_result(core)
        assert any(e.subject_id == SHOWER for e in published.device_estimates)
        # Restart: a fresh EngineCore on the same DB starts the assembler with
        # ``_current=None`` until wired.
        restarted = EngineCore(core.config, db, clock=lambda: T0 + timedelta(seconds=30))
        restarted._wire_v3_services()  # noqa: SLF001
        assert restarted.snapshot_assembler.current is not None
        # The very first publish after restart must not drop the estimate.
        first = _publish_other_result(restarted)
        by_id = {e.subject_id: e for e in first.device_estimates}
        assert SHOWER in by_id, [e.subject_id for e in first.device_estimates]
        assert by_id[SHOWER].point_w == pytest.approx(21.644)
        assert restarted.device_v3(SHOWER).point_w == pytest.approx(21.644)
    finally:
        db.close()


def test_restart_first_publish_without_persisted_snapshot_carries_stored_record(
    tmp_path: Path,
) -> None:
    """Even with no prior S17 snapshot, a confirmed S16 record survives publish."""
    core, db = _inventory_core(tmp_path)
    try:
        _seed_records(db)
        restarted = EngineCore(core.config, db, clock=lambda: T0 + timedelta(seconds=30))
        restarted._wire_v3_services()  # noqa: SLF001
        assert restarted.snapshot_assembler.current is None
        first = _publish_other_result(restarted)
        by_id = {e.subject_id: e for e in first.device_estimates}
        assert SHOWER in by_id, [e.subject_id for e in first.device_estimates]
        assert by_id[SHOWER].point_w == pytest.approx(21.644)
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# E3: matrix cell/detail consistency for a no-point cell.
# --------------------------------------------------------------------------- #


class _Source:
    def __init__(self, cells: list[MappingCell]) -> None:
        self._cells = list(cells)

    def fingerprint(self) -> str:
        return "fp-44"

    def page(self, filters: Any, *, page: int, page_size: int) -> list[MappingCell]:
        out = list(self._cells)
        for key, value in filters.items():
            if value is None:
                continue
            if key == "row_id":
                out = [c for c in out if c.row_id == str(value)]
            elif key == "reader_id":
                out = [c for c in out if c.reader_id == str(value)]
            elif key == "row_kind":
                out = [c for c in out if str(c.row_kind) == str(value)]
        start = (max(1, page) - 1) * page_size
        return out[start : start + page_size]

    def cells_as_of(self, at: datetime) -> list[MappingCell]:
        return list(self._cells)

    def history(self, row_id: str, reader_id: str, row_kind: str | None = None) -> list[MappingCell]:
        return [c for c in self._cells if c.row_id == row_id and c.reader_id == reader_id]


def _stale_shower_cell() -> MappingCell:
    """Stored shape of the live shower cell: candidate mapping, null point,
    but stale point-only bounds + identifiability."""
    return MappingCell(
        row_kind="device",
        row_id=SHOWER,
        reader_id=SHOWER_READER,
        mapping=CellMapping(
            observability=Observability.UNKNOWN,
            relation_type=None,
            mapping_status=MappingStatus.PROVISIONAL,
            valid_from=T0,
        ),
        power=_cell_power(
            measurement_status=EstimateStatus.UNKNOWN,
            estimated_power_w=None,
            bounds=Bounds._point(21.644, "posterior"),
        ),
        identifiability=IdentifiabilityStatus.IDENTIFIABLE,
        event_association=CellEvents(matched_event_count=8, confirmed_match_count=1),
        confidence=ConfidenceVectorV3(measurement_quality=0.98, identifiability=1.0),
        provenance=CellProvenance(
            sources_used=[],
            evidence_refs=[EvidenceRef(kind="observation", id=SHOWER_READER)],
            topology_version_id=VT.topology_version_id,
            mapping_version_id=VT.mapping_version_id,
            model_version_id=VT.model_set_id,
        ),
        timestamps=CellTimestamps(
            first_observed_at=T0, last_observed_at=T0, updated_at=T0
        ),
        visual="provisional",
    )


def _snap_stub() -> SimpleNamespace:
    return SimpleNamespace(
        versions=VT,
        stale_sources=[],
        system_quality=SimpleNamespace(channels={}),
    )


def test_matrix_cell_and_details_clear_stale_bounds_and_identifiability() -> None:
    cell = _stale_shower_cell()
    service = MatrixService(
        _Source([cell]),
        versions=VT,
        placed_device_ids=frozenset({SHOWER}),
    )
    payload = service.payload(snapshot=_snap_stub())
    by_row = {c.row_id: c for c in payload.cells}
    view = by_row[SHOWER]
    assert view.power.estimated_power_w is None
    assert view.power.measurement_status == EstimateStatus.UNKNOWN
    assert view.power.bounds is None
    assert view.identifiability == IdentifiabilityStatus.INSUFFICIENT_EVIDENCE
    # Cell detail agrees with the payload cell.
    detail = service.cell_detail(SHOWER, SHOWER_READER, snapshot=_snap_stub())
    assert detail.cell.power.estimated_power_w is None
    assert detail.cell.power.bounds is None
    assert detail.cell.identifiability == IdentifiabilityStatus.INSUFFICIENT_EVIDENCE
    # Row detail agrees too.
    row = service.row_detail(SHOWER, snapshot=_snap_stub())
    assert row.cells[0].power.estimated_power_w is None
    assert row.cells[0].power.bounds is None
    assert row.cells[0].identifiability == IdentifiabilityStatus.INSUFFICIENT_EVIDENCE


def test_matrix_historical_at_view_keeps_stored_raw_cell() -> None:
    cell = _stale_shower_cell()
    service = MatrixService(
        _Source([cell]),
        versions=VT,
        placed_device_ids=frozenset({SHOWER}),
    )
    payload = service.payload(
        MatrixFilters_from_at(T0 + timedelta(seconds=1)), snapshot=_snap_stub()
    )
    # Historical at= view is raw stored evidence; current-view neutralisation
    # must not rewrite history.
    view = payload.cells[0]
    assert view.power.bounds is not None


def MatrixFilters_from_at(at: datetime) -> Any:
    from wattmosaic_engine.mapping.service import MatrixFilters

    return MatrixFilters(at=at)


# --------------------------------------------------------------------------- #
# E5: auto_placement authority + noisy group rejection.
# --------------------------------------------------------------------------- #


def test_auto_placement_false_blocks_runtime_placement(tmp_path: Path) -> None:
    path = tmp_path / "off.db"
    db = Database(path)
    core = EngineCore(
        EngineConfig(database_path=str(path), ha_token="x", learning_enabled=False),
        db,
        clock=lambda: T0,
    )
    try:
        # Default config has auto_placement=False; verify the runtime creates
        # no candidate edge and no new mapping version on a clean single toggle.
        core._wire_v3_services()  # noqa: SLF001
        assert core.config.auto_placement is False
        versions_before = core.version_service.current()
        now = [T0]
        # Reuse the dev40 fixture setup pieces on this DB.
        from wattmosaic_engine.contracts import (
            DataQualityReport as _DQR,
        )
        from wattmosaic_engine.contracts import InferenceSnapshot
        from wattmosaic_engine.contracts import (
            ReconciliationV3 as _Recon,
        )

        from tests.unit.test_unmapped_auto_placement_dev40 import (
            CONFIRMED,
            CONFIRMED_DEV,
            GYM,
            GYM_DEV,
            L2,
            OTHER,
            OTHER_DEV,
            SUB_L1,
            _topology_edge,
        )
        from tests.unit.test_unmapped_auto_placement_dev40 import (
            _endpoint as _ep,
        )

        _ep(db, L2, scope="panel_feed", name="Main panel L2")
        _ep(db, LIGHTS_CT2, scope="circuit", name="Main panel lights CT2")
        _ep(db, LIGHTS_CT1, scope="circuit", name="Main panel lights CT1")
        _ep(db, SUB_L1, scope="panel_feed", name="Sub panel L1")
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
            entities.add_entity_link(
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
            [_topology_edge(L2, LIGHTS_CT2), _topology_edge(L2, LIGHTS_CT1)], None
        )
        svc.versions.promote_topology(topo, "seed")
        mvid = svc.versions.propose_mapping([], None)
        svc.versions.promote_mapping(mvid, "seed")
        core.snapshot_assembler.restore(
            InferenceSnapshot(
                snapshot_id="snap-off",
                observed_at=T0,
                computed_at=T0,
                versions=svc.versions.current(),
                reader_measurements=[],
                device_estimates=[],
                group_estimates=[],
                residual_estimates=[],
                reconciliation=_Recon(main_w=0.0),
                system_quality=_DQR(
                    timestamp=T0, overall_score=0.9, channels={}, issues=[]
                ),
                stale_sources=[],
                unresolved_events=[],
            )
        )
        versions_before = core.version_service.current()
        onset = T0 + timedelta(minutes=30)
        _toggle(
            core,
            now,
            onset=onset,
            toggles=[(GREAT_ROOM, "off", "on", "ctx-gr-off")],
            readers={L2: (1800.0, 114.063), LIGHTS_CT2: (240.0, 123.184)},
        )
        assert _in_force_for(_active_edges(core), GREAT_ROOM_DEV) == []
        assert core.version_service.current().mapping_version_id == versions_before.mapping_version_id
        _drain(core)
    finally:
        db.close()


def test_auto_placement_true_rejects_noisy_multi_reader_automation_group(
    tmp_path: Path,
) -> None:
    core, now, db = _core(tmp_path)
    try:
        # Add a second branch reader and an extra linked load; the noisy
        # trigger shape is one real toggle + two attribute/automation events
        # and two branch readers stepping together (the live map-364 group
        # had six reader deltas and two automation attribute events).
        from wattmosaic_engine.contracts import (
            HAEvent,
            MappingEdge,
        )
        from wattmosaic_engine.contracts import (
            Observability as _Obs,
        )

        entities = db.repos.entities
        other_dev = "dev_noisy_other_load"
        other_entity = "light.noisy_other_load"
        entities.upsert_device(
            PhysicalDevice(
                device_id=other_dev,
                name="Noisy Other Load",
                origin="ha_device",
                created_at=T0,
            )
        )
        entities.upsert_device(
            PhysicalDevice(
                device_id="dev_automation_x",
                name="Automation X",
                origin="ha_device",
                created_at=T0,
            )
        )
        entities.add_entity_link(
            {
                "entity_id": other_entity,
                "target_kind": "device",
                "target_id": other_dev,
                "role": "load_state",
                "valid_from": T0 - timedelta(days=1),
                "declared_by": "user",
            }
        )
        svc = core._v3_topology_service()  # noqa: SLF001
        current = svc.versions.current()
        # Place the other load on LIGHTS_CT1 so two branch readers step.
        edges = [
            MappingEdge(
                mapping_edge_id=f"m::{other_dev}->{LIGHTS_CT1}",
                subject_kind="device",
                subject_id=other_dev,
                endpoint_id=LIGHTS_CT1,
                observability=_Obs.INFERRED,
                lifecycle=EdgeLifecycleV3.CANDIDATE,
                declared_by="auto_placement",
                evidence=EdgeEvidence(support=1),
                valid_from=T0 - timedelta(days=1),
            ),
        ]
        mvid = svc.versions.propose_mapping(
            [*svc.versions.mapping_view(current.mapping_version_id).edges(), *edges],
            current.mapping_version_id,
        )
        svc.versions.promote_mapping(mvid, "seed-other")
        onset = T0 + timedelta(minutes=30)
        # One real toggle plus two automation attribute/state companion events
        # sharing its context, and two branch CTs stepping together.
        seq = 0
        for tick in range(1, 70):
            for reader, base in ((LIGHTS_CT2, 240.0), (LIGHTS_CT1, 200.0)):
                seq += 1
                at = onset - timedelta(seconds=15 * (70 - tick))
                now[0] = at
                import asyncio

                from tests.unit.test_unmapped_auto_placement_dev40 import _reading

                asyncio.run(core.on_reading(_reading(reader, base, at, seq)))
        now[0] = onset
        import asyncio

        events = [
            HAEvent.make(
                entity_id=GREAT_ROOM,
                observed_at=onset,
                received_at=onset,
                from_state="off",
                to_state="on",
                context_id="ctx-noisy",
                linked=True,
            ),
            HAEvent.make(
                entity_id="automation.hallway",
                observed_at=onset,
                received_at=onset,
                from_state="on",
                to_state="on",
                context_id="ctx-noisy",
                linked=False,
            ),
            HAEvent.make(
                entity_id="automation.kitchen",
                observed_at=onset,
                received_at=onset,
                from_state="on",
                to_state="on",
                context_id="ctx-noisy",
                linked=False,
            ),
        ]
        for event in events:
            asyncio.run(core.on_ha_event(event))
        for tick in range(0, 20):
            for reader, base, step in (
                (LIGHTS_CT2, 240.0, 123.184),
                (LIGHTS_CT1, 200.0, 9.342),
            ):
                seq += 1
                at = onset + timedelta(seconds=15 * tick)
                now[0] = at
                asyncio.run(core.on_reading(_reading(reader, base + step, at, seq)))
        assert _in_force_for(_active_edges(core), GREAT_ROOM_DEV) == []
        _drain(core)
    finally:
        db.close()


def test_clean_single_toggle_still_places_when_true(tmp_path: Path) -> None:
    """With auto_placement=true the existing clean single-toggle path works."""
    core, now, db = _core(tmp_path)
    try:
        onset = T0 + timedelta(minutes=30)
        _toggle(
            core,
            now,
            onset=onset,
            toggles=[(GREAT_ROOM, "off", "on", "ctx-ok")],
            readers={LIGHTS_CT2: (240.0, 123.184)},
        )
        edges = _in_force_for(_active_edges(core), GREAT_ROOM_DEV)
        assert [(e.endpoint_id, str(getattr(e.lifecycle, "value", e.lifecycle))) for e in edges] == [
            (LIGHTS_CT2, "candidate")
        ]
        published = _drain(core)
        estimates = _estimates(published)
        assert GREAT_ROOM_DEV in estimates
        assert estimates[GREAT_ROOM_DEV].point_w is not None
    finally:
        db.close()

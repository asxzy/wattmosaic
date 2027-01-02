"""dev.72 item 478: CT class classification only from load-circuit readers.

Live defect: the light-linked ``Upstairs Hallway Strip Lights`` row carried a
multi-light scene placeholder citing both the main-panel feed leg
(``refoss_main_panel_l2``, scope ``panel_feed``, label ``"l2"``) and the lights
circuit (``refoss_main_panel_lights_ct2``, scope ``circuit``, label
``"lights"``).  The dev.64 carried-estimate rule classified the light through
the panel feed leg's non-lighting label and withheld the row as
``implausible_ct_mapping`` on ``/devices``, ``/snapshot`` and device detail --
overriding the stored ``multi_light_scene`` reason -- while the grid cell on
the lights circuit stayed ``confirmed / direct`` with unknown power.

Required behaviour pinned here:

* only readers that are actual load circuits may classify a light subject via
  ``source_reader_ids``: endpoint scopes ``panel_feed`` and ``single_subject``
  never do; ``circuit``, ``unknown`` and absent/legacy scope metadata keep the
  dev.64 behaviour;
* the strip row keeps ``multi_light_scene`` on ``/devices``, ``/snapshot`` and
  ``device_v3``; its grid cell on the lights circuit is not neutralised by the
  implausible rule and the cell drill carries no implausible uncertainty text;
  no numeric watts are invented;
* a carried bar-fridge contradiction (scope ``circuit``) stays withheld
  exactly as today, as do legacy carried rows whose endpoint scope metadata is
  absent or ``unknown``; stored rows and history are never mutated.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from wattmosaic_engine.config.settings import EngineConfig
from wattmosaic_engine.contracts import (
    Bounds,
    CellVisual,
    ConfidenceVectorV3,
    DeviceEstimate,
    EdgeLifecycleV3,
    EstimateStatus,
    IdentifiabilityStatus,
    InferenceMethod,
    MappingStatus,
    Observability,
    PhysicalDevice,
    VersionTriple,
)
from wattmosaic_engine.electrical.ct_class import (
    IMPLAUSIBLE_CT_REASON,
    source_reader_contradiction_map,
)
from wattmosaic_engine.main import EngineCore
from wattmosaic_engine.storage.database import Database

from tests.unit.test_devices_inventory_dev41 import LIGHTS, MAIN, _mapped_estimate
from tests.unit.test_estimate_visibility_dev44 import PLUG, PLUG_READER, SHOWER, VT
from tests.unit.test_estimate_visibility_dev45 import _put
from tests.unit.test_implausible_carried_dev64 import (
    _carried_shower_estimate,
    _repaired_core,
)
from tests.unit.test_implausible_ct_dev63 import (
    BAR_FRIDGE,
    BAR_FRIDGE_LABEL,
    T0,
    _endpoint,
    _implausible_snapshot,
    _mapping_edge,
)
from tests.unit.test_matrix_numeric_dev46 import _cell

STRIP = "dev_auto_upstairs_hallway_upstairs_hallway_strip_light"
STRIP_LABEL = "Upstairs Hallway Strip Lights"
STRIP_ENTITY = "light.upstairs_hallway_strip_lights"
L2 = "refoss_main_panel_l2"
SCENE = "multi_light_scene"
PLUG_LABEL = "Measured Plug"
LIGHT_LABEL = "Fixed Ceiling Light"


def _endpoint_with_scope(
    db: Database, endpoint_id: str, *, scope: str, display_name: str | None
) -> None:
    """Endpoint row allowing single_subject/unknown scopes with full metadata."""
    from wattmosaic_engine.contracts import (
        EndpointConfigRevision,
        MeasurementEndpoint,
    )

    extra: dict[str, object] = {
        "kind": "ct",
        "scope_status": "candidate",
        "enabled": True,
    }
    if scope == "single_subject":
        extra = {
            "kind": "smart_plug",
            "scope_status": "confirmed",
            "scope_subject_id": PLUG,
            "enabled": True,
        }
    db.repos.entities.upsert_endpoint(
        MeasurementEndpoint(
            endpoint_id=endpoint_id,
            entity_id=f"sensor.{endpoint_id}_power",
            display_name=display_name,
            scope=scope,
            created_at=T0,
            **extra,
        ).model_dump(mode="json")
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
            declared_by="user" if scope == "single_subject" else "discovery",
        )
    )


def _scope_core(
    tmp_path: Path,
    *,
    l2_scope: str = "panel_feed",
    l2_label: str | None = "l2",
    strip_entity: str = STRIP_ENTITY,
    extra_reader: tuple[str, str, str | None] | None = None,
    bar_fridge_scope: str = "circuit",
) -> tuple[EngineCore, Database]:
    """Core with panel feeds MAIN/L2, circuit LIGHTS (label "lights") + BAR_FRIDGE."""
    path = tmp_path / "scope.db"
    db = Database(path)
    core = EngineCore(
        EngineConfig(database_path=str(path), ha_token="x", learning_enabled=False),
        db,
        clock=lambda: T0,
    )
    core._wire_v3_services()  # noqa: SLF001 - production start path
    endpoints: list[tuple[str, str, str | None]] = [
        (MAIN, "panel_feed", "Main Panel L1"),
        (L2, l2_scope, l2_label),
        (LIGHTS, "circuit", "lights"),
        (BAR_FRIDGE, bar_fridge_scope, BAR_FRIDGE_LABEL),
    ]
    if extra_reader is not None:
        endpoints.append(extra_reader)
    for endpoint_id, scope, label in endpoints:
        if scope in ("single_subject", "unknown"):
            _endpoint_with_scope(db, endpoint_id, scope=scope, display_name=label)
        else:
            _endpoint(db, endpoint_id, scope=scope, display_name=label)
    entities = db.repos.entities
    for device_id, name in (
        (STRIP, STRIP_LABEL),
        (SHOWER, "Shower Pot Lights"),
        (PLUG, PLUG_LABEL),
    ):
        entities.upsert_device(
            PhysicalDevice(device_id=device_id, name=name, origin="ha_device", created_at=T0)
        )
    for entity_id, target in (("switch.measured_plug", PLUG), (strip_entity, STRIP)):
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
    mid = versions.propose_mapping(
        [
            _mapping_edge(STRIP, LIGHTS, lifecycle=EdgeLifecycleV3.CONFIRMED, declared_by="user"),
            _mapping_edge(PLUG, PLUG_READER, lifecycle=EdgeLifecycleV3.CONFIRMED, declared_by="user"),
        ],
        None,
    )
    versions.promote_mapping(mid, "seed")
    return core, db


def _scene_strip_row() -> DeviceEstimate:
    """The live strip snapshot row: scene placeholder citing feed leg + lights."""
    return DeviceEstimate(
        subject_kind="device",
        subject_id=STRIP,
        display_name=STRIP_LABEL,
        point_w=None,
        bounds=Bounds(lower_w=0.0, upper_w=None, basis="non_negativity"),
        status=EstimateStatus.UNKNOWN,
        identifiability=IdentifiabilityStatus.INSUFFICIENT_EVIDENCE,
        method=InferenceMethod.NONE,
        confidence=ConfidenceVectorV3(),
        source_reader_ids=[L2, LIGHTS],
        evidence_refs=[],
        versions=VT,
        updated_at=T0,
        unavailable_reason=SCENE,
    )


def _active_vt(core: EngineCore) -> VersionTriple:
    versions = core._matrix_versions()  # noqa: SLF001
    return VersionTriple(
        topology_version_id=str(versions["topology_version_id"]),
        mapping_version_id=str(versions["mapping_version_id"]),
        model_set_id=str(versions["model_set_id"]),
    )


def _stored_strip_cell(core: EngineCore) -> Any:
    return _cell(
        STRIP,
        LIGHTS,
        power_w=None,
        mapping_status=MappingStatus.CONFIRMED,
        observability=Observability.DIRECT,
        visual=CellVisual.UNKNOWN,
        status=EstimateStatus.UNKNOWN,
        ident=IdentifiabilityStatus.INSUFFICIENT_EVIDENCE,
        versions=_active_vt(core),
    )


def _seed_strip_state(core: EngineCore, db: Database) -> None:
    active_vt = _active_vt(core)
    row = _scene_strip_row().model_copy(update={"versions": active_vt})
    snapshot = _implausible_snapshot([_mapped_estimate().model_copy(update={"versions": active_vt}), row])
    core.snapshot_assembler.restore(
        snapshot.model_copy(update={"versions": active_vt})
    )
    db.repos.mapping.upsert_cells(
        [_stored_strip_cell(core)], mapping_version_id=active_vt.mapping_version_id, at=T0
    )


def _assert_strip_not_implausible(core: EngineCore) -> None:
    rows = {row.subject_id: row for row in core.devices_v3()}
    strip = rows[STRIP]
    assert strip.unavailable_reason == SCENE
    assert strip.unavailable_reason != IMPLAUSIBLE_CT_REASON
    assert strip.point_w is None
    assert strip.status == EstimateStatus.UNKNOWN
    assert strip.source_reader_ids == [L2, LIGHTS]
    snap = {e.subject_id: e for e in core.snapshot_v3().device_estimates}
    assert snap[STRIP].unavailable_reason == SCENE
    assert snap[STRIP].point_w is None
    detail = core.device_v3(STRIP)
    assert detail.unavailable_reason == SCENE
    assert detail.point_w is None
    # Nothing invents a numeric point for the strip.
    assert not any(
        e.subject_id == STRIP and e.point_w is not None
        for e in core.snapshot_v3().device_estimates
    )


# --------------------------------------------------------------------------- #
# Pure predicate
# --------------------------------------------------------------------------- #


def test_reader_scope_can_classify_predicate() -> None:
    from wattmosaic_engine.electrical.ct_class import (
        NON_LOAD_READER_SCOPES,
        reader_scope_can_classify,
    )

    assert frozenset({"panel_feed", "single_subject"}) == NON_LOAD_READER_SCOPES
    assert reader_scope_can_classify("panel_feed") is False
    assert reader_scope_can_classify("single_subject") is False
    assert reader_scope_can_classify("PANEL_FEED") is False
    assert reader_scope_can_classify("circuit") is True
    assert reader_scope_can_classify("unknown") is True
    assert reader_scope_can_classify("") is True
    assert reader_scope_can_classify(None) is True
    # Missing scope metadata stays conservative.
    assert reader_scope_can_classify("anything_legacy") is True


def test_source_reader_map_without_scopes_keeps_dev64_behaviour() -> None:
    links = [{"entity_id": STRIP_ENTITY, "target_kind": "device", "target_id": STRIP, "role": "load_state"}]
    row = _scene_strip_row()
    labels = {L2: "l2", LIGHTS: "lights"}
    assert source_reader_contradiction_map([row], labels, links) == {
        ("device", STRIP, L2): "l2"
    }
    assert source_reader_contradiction_map(
        [row], labels, links, reader_scopes={}
    ) == {("device", STRIP, L2): "l2"}


def test_source_reader_map_skips_non_load_reader_scopes() -> None:
    links = [{"entity_id": STRIP_ENTITY, "target_kind": "device", "target_id": STRIP, "role": "load_state"}]
    row = _scene_strip_row()
    labels = {L2: "l2", LIGHTS: "lights", BAR_FRIDGE: BAR_FRIDGE_LABEL, PLUG_READER: PLUG_LABEL}
    scopes = {
        L2: "panel_feed",
        LIGHTS: "circuit",
        BAR_FRIDGE: "circuit",
        PLUG_READER: "single_subject",
    }
    # Panel feed leg skipped, lights compatible: no contradiction.
    assert (
        source_reader_contradiction_map([row], labels, links, reader_scopes=scopes)
        == {}
    )
    # A circuit reader still classifies.
    bar_row = row.model_copy(update={"source_reader_ids": [L2, BAR_FRIDGE]})
    assert source_reader_contradiction_map(
        [bar_row], labels, links, reader_scopes=scopes
    ) == {("device", STRIP, BAR_FRIDGE): BAR_FRIDGE_LABEL}
    # A single_subject plug reader never classifies a light subject.
    plug_row = row.model_copy(update={"source_reader_ids": [PLUG_READER]})
    assert (
        source_reader_contradiction_map(
            [plug_row], labels, links, reader_scopes=scopes
        )
        == {}
    )
    # Unknown/legacy scope metadata stays conservative.
    unknown_row = row.model_copy(update={"source_reader_ids": [BAR_FRIDGE]})
    assert source_reader_contradiction_map(
        [unknown_row], labels, links, reader_scopes={BAR_FRIDGE: "unknown"}
    ) == {("device", STRIP, BAR_FRIDGE): BAR_FRIDGE_LABEL}
    assert source_reader_contradiction_map(
        [unknown_row], labels, links, reader_scopes={}
    ) == {("device", STRIP, BAR_FRIDGE): BAR_FRIDGE_LABEL}
    # Only cited reader is a panel feed leg: never classified.
    feed_only = row.model_copy(update={"source_reader_ids": [L2]})
    assert (
        source_reader_contradiction_map(
            [feed_only], labels, links, reader_scopes=scopes
        )
        == {}
    )


# --------------------------------------------------------------------------- #
# Live-shaped strip fixture
# --------------------------------------------------------------------------- #


def test_strip_row_keeps_scene_reason_on_devices_snapshot_and_detail(tmp_path: Path) -> None:
    core, db = _scope_core(tmp_path)
    try:
        _seed_strip_state(core, db)
        _assert_strip_not_implausible(core)
    finally:
        db.close()


def test_strip_cell_on_lights_not_neutralised_by_implausible_rule(tmp_path: Path) -> None:
    # Carried light row citing both the panel feed leg and the lights circuit:
    # before the fix the feed leg classified it and neutralised the cell.
    core, db = _scope_core(tmp_path)
    try:
        active_vt = _active_vt(core)
        numeric = _scene_strip_row().model_copy(
            update={
                "versions": active_vt,
                "point_w": 0.0,
                "status": EstimateStatus.ESTIMATED,
                "identifiability": IdentifiabilityStatus.IDENTIFIABLE,
                "method": InferenceMethod.JOINT_DELTA,
                "confidence": ConfidenceVectorV3(measurement_quality=0.8),
                "bounds": Bounds(lower_w=0.0, upper_w=100.0, basis="non_negativity"),
                "unavailable_reason": None,
            }
        )
        snapshot = _implausible_snapshot(
            [_mapped_estimate().model_copy(update={"versions": active_vt}), numeric]
        ).model_copy(update={"versions": active_vt})
        core.snapshot_assembler.restore(snapshot)
        cell = _stored_strip_cell(core).model_copy(
            update={
                "mapping": _stored_strip_cell(core).mapping.model_copy(
                    update={"mapping_status": MappingStatus.CONFIRMED}
                )
            }
        )
        db.repos.mapping.upsert_cells(
            [cell], mapping_version_id=active_vt.mapping_version_id, at=T0
        )
        payload = core.matrix_payload()
        cells = [c for c in payload.cells if c.row_id == STRIP and c.reader_id == LIGHTS]
        assert cells
        grid = cells[0]
        # The stored confirmed/direct mapping is not neutralised by the
        # implausible rule; the point is whatever the snapshot carries (0.0
        # from the carried row), never invented by the matrix.
        assert grid.mapping.mapping_status == MappingStatus.CONFIRMED
        assert grid.mapping.observability == Observability.DIRECT
        assert not [
            key
            for key in core._matrix_implausible_ct()  # noqa: SLF001
            if key[1] == STRIP
        ]
        detail = core.matrix_cell_detail(STRIP, LIGHTS)
        assert detail.cell == grid
        assert not any("implausible" in r for r in detail.uncertainty_reasons)
        assert not any("non-lighting" in r for r in detail.uncertainty_reasons)
        # Historical view and stored grid cell stay raw.
        historical = core.matrix_payload({"at": T0.isoformat()})
        hist = {(c.row_id, c.reader_id): c for c in historical.cells}[(STRIP, LIGHTS)]
        assert hist.mapping.mapping_status == MappingStatus.CONFIRMED
        raw = db.repos.mapping.cells_as_of(T0 + timedelta(seconds=1))
        stored = [c for c in raw if c["row_id"] == STRIP and c["reader_id"] == LIGHTS]
        assert stored and stored[0]["mapping_json"]["mapping_status"] == "confirmed"
    finally:
        db.close()


def test_scene_strip_cell_drill_has_no_implausible_text(tmp_path: Path) -> None:
    # The exact live-shaped scene placeholder: the stored cell is untouched
    # and no surface names the class contradiction (dev.65 demotion may still
    # neutralise the current cell for the newer concrete scene record).
    core, db = _scope_core(tmp_path)
    try:
        _seed_strip_state(core, db)
        payload = core.matrix_payload()
        cells = [c for c in payload.cells if c.row_id == STRIP and c.reader_id == LIGHTS]
        assert cells
        assert cells[0].power.estimated_power_w is None
        detail = core.matrix_cell_detail(STRIP, LIGHTS)
        assert not any("implausible" in r for r in detail.uncertainty_reasons)
        assert not any("non-lighting" in r for r in detail.uncertainty_reasons)
        assert detail.cell.power.estimated_power_w is None
        raw = db.repos.mapping.cells_as_of(T0 + timedelta(seconds=1))
        stored = [c for c in raw if c["row_id"] == STRIP and c["reader_id"] == LIGHTS]
        assert stored and stored[0]["mapping_json"]["mapping_status"] == "confirmed"
    finally:
        db.close()


def test_strip_only_cited_panel_feed_never_classified(tmp_path: Path) -> None:
    core, db = _scope_core(tmp_path)
    try:
        active_vt = _active_vt(core)
        row = _scene_strip_row().model_copy(
            update={"versions": active_vt, "source_reader_ids": [L2]}
        )
        snapshot = _implausible_snapshot([_mapped_estimate().model_copy(update={"versions": active_vt}), row])
        core.snapshot_assembler.restore(snapshot.model_copy(update={"versions": active_vt}))
        _put(db, 1, [row], group_id="grp-dev72-feedonly")
        rows = {r.subject_id: r for r in core.devices_v3()}
        assert rows[STRIP].unavailable_reason == SCENE
        by_id = {e.subject_id: e for e in core.snapshot_v3().device_estimates}
        assert by_id[STRIP].unavailable_reason == SCENE
    finally:
        db.close()


def test_single_subject_plug_reader_never_classifies_light(tmp_path: Path) -> None:
    core, db = _scope_core(
        tmp_path,
        extra_reader=(PLUG_READER, "single_subject", PLUG_LABEL),
    )
    try:
        active_vt = _active_vt(core)
        row = _scene_strip_row().model_copy(
            update={"versions": active_vt, "source_reader_ids": [PLUG_READER]}
        )
        snapshot = _implausible_snapshot([_mapped_estimate().model_copy(update={"versions": active_vt}), row])
        core.snapshot_assembler.restore(snapshot.model_copy(update={"versions": active_vt}))
        _put(db, 1, [row], group_id="grp-dev72-plug")
        rows = {r.subject_id: r for r in core.devices_v3()}
        assert rows[STRIP].unavailable_reason == SCENE
        assert rows[STRIP].unavailable_reason != IMPLAUSIBLE_CT_REASON
        by_id = {e.subject_id: e for e in core.snapshot_v3().device_estimates}
        assert by_id[STRIP].unavailable_reason == SCENE
        assert core.device_v3(STRIP).unavailable_reason == SCENE
    finally:
        db.close()


def test_absent_or_unknown_endpoint_scope_keeps_legacy_classification(tmp_path: Path) -> None:
    # A carried bar-fridge row whose endpoint scope is ``unknown`` (legacy /
    # absent scope metadata) is still classified through its source reader.
    core, db = _scope_core(tmp_path, bar_fridge_scope="unknown")
    try:
        assert db.repos.entities.add_entity_link(
            {
                "entity_id": "light.master_ensuite_bathroom_master_ensuite_bathroom_shower_pot_lights",
                "target_kind": "device",
                "target_id": SHOWER,
                "role": "load_state",
                "valid_from": T0 - timedelta(days=1),
                "declared_by": "user",
            }
        )
        active_vt = _active_vt(core)
        carried = _carried_shower_estimate().model_copy(update={"versions": active_vt})
        snapshot = _implausible_snapshot(
            [_mapped_estimate().model_copy(update={"versions": active_vt}), carried]
        ).model_copy(update={"versions": active_vt})
        core.snapshot_assembler.restore(snapshot)
        _put(db, 1, [carried], group_id="grp-dev72-legacy")
        rows = {r.subject_id: r for r in core.devices_v3()}
        assert rows[SHOWER].unavailable_reason == IMPLAUSIBLE_CT_REASON
        assert rows[SHOWER].point_w is None
        by_id = {e.subject_id: e for e in core.snapshot_v3().device_estimates}
        assert by_id[SHOWER].unavailable_reason == IMPLAUSIBLE_CT_REASON
        assert core.device_v3(SHOWER).unavailable_reason == IMPLAUSIBLE_CT_REASON
    finally:
        db.close()


def test_carried_bar_fridge_circuit_after_repair_still_withheld(tmp_path: Path) -> None:
    core, db = _repaired_core(
        tmp_path,
        snapshot=_implausible_snapshot(
            [_mapped_estimate(), _carried_shower_estimate()]
        ),
    )
    try:
        rows = {r.subject_id: r for r in core.devices_v3()}
        assert rows[SHOWER].unavailable_reason == IMPLAUSIBLE_CT_REASON
        assert rows[SHOWER].point_w is None
        assert rows[SHOWER].status == EstimateStatus.UNKNOWN
        assert core.device_v3(SHOWER).unavailable_reason == IMPLAUSIBLE_CT_REASON
        by_id = {e.subject_id: e for e in core.snapshot_v3().device_estimates}
        assert by_id[SHOWER].unavailable_reason == IMPLAUSIBLE_CT_REASON
        # Stored snapshot row stays raw.
        stored = next(
            e
            for e in core.snapshot_assembler.current.device_estimates
            if e.subject_id == SHOWER
        )
        assert stored.point_w == pytest.approx(21.644)
    finally:
        db.close()


def test_matrix_cell_for_carried_contradiction_still_neutralised(tmp_path: Path) -> None:
    # Guard the dev.63/64 matrix pin under the scope change: a circuit-scope
    # bar-fridge row must still withhold numeric cells.
    from tests.unit.test_implausible_ct_dev63 import _implausible_core, _shower_matrix_cell  # noqa: PLC0415

    core, db = _implausible_core(
        tmp_path,
        snapshot=_implausible_snapshot(
            [_mapped_estimate(), _carried_shower_estimate()], main_w=200.0
        ),
    )
    try:
        db.repos.mapping.upsert_cells(
            [_shower_matrix_cell()], mapping_version_id=VT.mapping_version_id, at=T0
        )
        payload = core.matrix_payload()
        shower = next(c for c in payload.cells if c.row_id == SHOWER)
        assert shower.power.estimated_power_w is None
        assert shower.mapping.mapping_status == MappingStatus.UNKNOWN
        detail = core.matrix_cell_detail(SHOWER, BAR_FRIDGE)
        assert any("implausible" in reason for reason in detail.uncertainty_reasons)
    finally:
        db.close()

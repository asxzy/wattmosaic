"""dev.65 item 420: newest stored interpretation record is truth.

Failing-first pins for the dev.65 engine read-layer fix (three rules):

* **Rule A -- newest record is truth.**  When a subject's NEWEST stored
  interpretation record is a concrete placeholder (a concrete
  ``unavailable_reason`` in ``CONCRETE_RECORD_REASONS`` or a flat
  ``is_scene_estimate`` row with no numeric point), an OLDER confirmed numeric
  stored record must never surface.  This holds across ``/devices``,
  ``/devices/{id}``, ``/snapshot`` (including a published numeric row older
  than the newest concrete record: F4 demotion), the matrix current view
  (``/matrix`` cell neutralised, historical ``?at=`` stays raw) and the
  assembler carry-forward.  A generic newer row (no reason / provisional /
  non-identifiable / negative / ``not_yet_estimated``) still falls back to the
  older confirmed numeric estimate (dev.45 pins).  A measured zero-watt plug
  still surfaces behind generic newer rows.
* **Rule B -- unplaced implausible-CT reason.**  A known linked device with no
  active mapping edge whose carried estimate is classified as an implausible
  CT mapping keeps ``implausible_ct_mapping`` in ``_unplaced_devices``, on the
  ``/devices`` known-unplaced row and on the panel tree unplaced node; the
  other 15 unplaced loads keep ``unplaced_no_mapping_edge`` and
  ``stats.unplaced_devices`` stays 16.
* **Rule C -- scene + concrete shared reason.**  A newest stored record that
  is a multi-light scene AND carries ``shared_ct_mapping_unconfirmed`` (or no
  reason) publishes ``multi_light_scene`` on the read layer; a scene
  ``negative_estimate`` keeps ``negative_estimate``; a non-scene shared record
  keeps ``shared_ct_mapping_unconfirmed``.

Also pinned: ``/snapshot`` reconciliation after demotion closes exactly
(live main 15383.948, remaining measured plug 0.1 -> residual 15383.848,
unknown null, balance error null), and failure degradation keeps returning an
honest placeholder.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from wattmosaic_engine.config.settings import EngineConfig
from wattmosaic_engine.contracts import (
    Bounds,
    ConfidenceVectorV3,
    DeviceEstimate,
    EstimateStatus,
    EventGroupStatus,
    EvidenceRef,
    IdentifiabilityStatus,
    InferenceMethod,
    InferenceSnapshot,
    JointInferenceResult,
    MappingCell,
    MappingEdge,
    MappingStatus,
    Observability,
    PhysicalDevice,
    ReaderMeasurement,
    ReconciliationV3,
    VersionTriple,
)
from wattmosaic_engine.electrical.ct_class import IMPLAUSIBLE_CT_REASON
from wattmosaic_engine.main import EngineCore
from wattmosaic_engine.mapping.service import MatrixFilters, MatrixService
from wattmosaic_engine.storage.database import Database

from tests.unit.test_devices_inventory_dev41 import MAPPED, _mapped_estimate
from tests.unit.test_estimate_visibility_dev44 import (
    PLUG,
    PLUG_READER,
    _measured_plug_estimate,
    _shower_estimate,
    _snapshot,
)
from tests.unit.test_estimate_visibility_dev45 import (
    SHARED_REASON,
    THEATER,
    NOT_ESTIMATED,
    _core,
    _confirmed_estimate,
    _rows,
    _unknown,
)
from tests.unit.test_implausible_carried_dev64 import (
    _carried_shower_estimate,
    _reader_measured_snapshot,
    _repaired_core,
)
from tests.unit.test_implausible_ct_dev63 import (
    T0,
    _assert_withheld,
    _implausible_snapshot,
    _shower_numeric_estimate,
)
from tests.unit.test_estimate_visibility_dev45 import _put
from tests.unit.test_matrix_numeric_dev46 import (
    _Source,
    _cell,
    _estimate as _matrix_estimate,
    _snapshot as _matrix_snapshot,
)

SCENE_MULTI = "multi_light_scene"
NEGATIVE = "negative_estimate"
SHOWER = "dev_auto_master_ensuite_bathroom_master_ensuite_bathroom_shower_lights"
SHOWER_NODE_ID = f"device:{SHOWER}@unplaced"


# --------------------------------------------------------------------------- #
# Rule A: newest concrete placeholder blocks older confirmed numeric.
# --------------------------------------------------------------------------- #


def test_newest_concrete_placeholder_blocks_older_confirmed_numeric(
    tmp_path: Path,
) -> None:
    """Older confirmed 21.644 W must not surface behind a newer concrete row."""
    core, db = _core(
        tmp_path,
        subjects={SHOWER: "Master Ensuite Shower Pot Lights"},
        snapshot_estimates=[],
    )
    try:
        _put(db, 1, [_shower_estimate()], created_at=T0)
        _put(
            db,
            2,
            [_unknown(SHOWER, reason=SHARED_REASON)],
            group_id="grp-newer-shared",
            created_at=T0 + timedelta(minutes=5),
        )
        row = _rows(core)[SHOWER]
        assert row.point_w is None
        assert row.status == EstimateStatus.UNKNOWN
        assert row.unavailable_reason == SHARED_REASON
        snap = {e.subject_id: e for e in core.snapshot_v3().device_estimates}
        if SHOWER in snap:
            assert snap[SHOWER].point_w is None
    finally:
        db.close()


def test_generic_newer_rows_still_fall_back_to_older_confirmed_numeric(
    tmp_path: Path,
) -> None:
    """dev.45 rule kept: generic newer rows never hide the real numeric point."""
    core, db = _core(
        tmp_path,
        subjects={SHOWER: "Shower"},
        snapshot_estimates=[],
    )
    try:
        _put(db, 1, [_shower_estimate()], created_at=T0)
        for index in range(4):
            _put(
                db,
                2 + index,
                [
                    _unknown(
                        SHOWER,
                        reason=None,
                        status=EstimateStatus.PROVISIONAL
                        if index % 2
                        else EstimateStatus.UNKNOWN,
                        provisional=bool(index % 2),
                    )
                ],
                group_id=f"grp-generic-{index}",
                status=EventGroupStatus.PROVISIONAL,
                created_at=T0 + timedelta(minutes=10 + index),
            )
        row = _rows(core)[SHOWER]
        assert row.point_w == pytest.approx(21.644)
        assert row.status == EstimateStatus.ESTIMATED
        assert row.unavailable_reason is None
    finally:
        db.close()


def test_published_numeric_older_than_newest_concrete_record_is_demoted(
    tmp_path: Path,
) -> None:
    """F4: a published snapshot numeric row older than a concrete record is demoted."""
    snapshot = _snapshot(
        [
            _mapped_estimate(),
            _measured_plug_estimate().model_copy(
                update={"updated_at": T0}
            ),
        ]
    )
    core, db = _core(
        tmp_path,
        subjects={PLUG: "Measured Plug"},
        snapshot_estimates=[],
    )
    try:
        core.snapshot_assembler.restore(snapshot)
        _put(
            db,
            1,
            [_unknown(PLUG, reason=SHARED_REASON)],
            created_at=T0 + timedelta(minutes=5),
        )
        snap = {e.subject_id: e for e in core.snapshot_v3().device_estimates}
        plug = snap[PLUG]
        assert plug.point_w is None
        assert plug.status == EstimateStatus.UNKNOWN
        assert plug.unavailable_reason == SHARED_REASON
        assert plug.bounds.lower_w == 0.0 and plug.bounds.upper_w is None
        assert plug.identifiability == IdentifiabilityStatus.INSUFFICIENT_EVIDENCE
        assert plug.method == InferenceMethod.NONE
        assert plug.confidence == ConfidenceVectorV3()
        assert plug.source_reader_ids == []
        assert plug.evidence_refs == []
        assert plug.display_name == "Measured Plug"
        # /devices agrees.
        row = _rows(core)[PLUG]
        assert row.point_w is None
        assert row.status == EstimateStatus.UNKNOWN
        assert row.unavailable_reason == SHARED_REASON
        # The published snapshot object is never mutated.
        assert any(
            e.subject_id == PLUG and e.point_w == pytest.approx(0.0)
            for e in core.snapshot_assembler.current.device_estimates
        )
    finally:
        db.close()


def test_older_concrete_record_does_not_demote_newer_published_numeric(
    tmp_path: Path,
) -> None:
    """F4 boundary: only a concrete record STRICTLY NEWER than the row demotes it."""
    snapshot = _snapshot(
        [
            _mapped_estimate(),
            _measured_plug_estimate().model_copy(
                update={"updated_at": T0 + timedelta(minutes=30)}
            ),
        ]
    )
    core, db = _core(
        tmp_path,
        subjects={PLUG: "Measured Plug"},
        snapshot_estimates=[],
    )
    try:
        core.snapshot_assembler.restore(snapshot)
        _put(
            db,
            1,
            [_unknown(PLUG, reason=SHARED_REASON)],
            created_at=T0 + timedelta(minutes=5),
        )
        snap = {e.subject_id: e for e in core.snapshot_v3().device_estimates}
        assert snap[PLUG].point_w == pytest.approx(0.0)
        assert snap[PLUG].status == EstimateStatus.MEASURED
    finally:
        db.close()


def test_measured_zero_watt_plug_behind_generic_unknown_still_surfaces(
    tmp_path: Path,
) -> None:
    core, db = _core(tmp_path, subjects={PLUG: "Measured Plug"})
    try:
        from tests.unit.test_estimate_visibility_dev44 import _seed_records

        _seed_records(db)
        reference = db.repos.evidence.device_records_from_v3(PLUG, limit=1)
        assert reference
        base = datetime.fromisoformat(reference[-1]["created_at"])
        for index in range(5):
            _put(
                db,
                10 + index,
                [_unknown(PLUG, reason=None)],
                group_id=f"grp-unknown-{index}",
                status=EventGroupStatus.PROVISIONAL,
                created_at=base + timedelta(seconds=index + 1),
            )
        plug = _rows(core)[PLUG]
        assert plug.point_w == pytest.approx(0.0)
        assert plug.status == EstimateStatus.MEASURED
        assert plug.method == InferenceMethod.DIRECT_READING
    finally:
        db.close()


def test_measured_zero_watt_plug_behind_concrete_newer_record_is_blocked(
    tmp_path: Path,
) -> None:
    core, db = _core(tmp_path, subjects={PLUG: "Measured Plug"})
    try:
        from tests.unit.test_estimate_visibility_dev44 import _seed_records

        _seed_records(db)
        reference = db.repos.evidence.device_records_from_v3(PLUG, limit=1)
        assert reference
        base = datetime.fromisoformat(reference[-1]["created_at"])
        _put(
            db,
            20,
            [_unknown(PLUG, reason=SHARED_REASON)],
            group_id="grp-concrete",
            created_at=base + timedelta(minutes=1),
        )
        plug = _rows(core)[PLUG]
        assert plug.point_w is None
        assert plug.status == EstimateStatus.UNKNOWN
        assert plug.unavailable_reason == SHARED_REASON
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# Assembler carry-forward: concrete placeholder in base is never overwritten.
# --------------------------------------------------------------------------- #


def test_assembler_carry_forward_does_not_replace_concrete_placeholder_in_base(
    tmp_path: Path,
) -> None:
    core, db = _core(
        tmp_path,
        subjects={SHOWER: "Shower"},
        snapshot_estimates=[_unknown(SHOWER, reason=SHARED_REASON)],
    )
    try:
        _put(db, 1, [_shower_estimate()], created_at=T0)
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
        published = core.snapshot_assembler.on_result(result)
        matching = [e for e in published.device_estimates if e.subject_id == SHOWER]
        assert len(matching) == 1
        assert matching[0].point_w is None
        assert matching[0].status == EstimateStatus.UNKNOWN
        assert matching[0].unavailable_reason == SHARED_REASON
    finally:
        db.close()


def test_assembler_carry_forward_still_replaces_generic_placeholder_in_base(
    tmp_path: Path,
) -> None:
    core, db = _core(
        tmp_path,
        subjects={SHOWER: "Shower"},
        snapshot_estimates=[_unknown(SHOWER, reason=NOT_ESTIMATED)],
    )
    try:
        _put(db, 1, [_shower_estimate()], created_at=T0)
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
        published = core.snapshot_assembler.on_result(result)
        matching = [e for e in published.device_estimates if e.subject_id == SHOWER]
        assert len(matching) == 1
        assert matching[0].point_w == pytest.approx(21.644)
        assert matching[0].unavailable_reason is None
    finally:
        db.close()


def test_override_placeholder_is_pure_unit(
    tmp_path: Path,
) -> None:
    """Pure-unit: concrete placeholder is refused, generic placeholder replaced."""
    core, db = _core(tmp_path, subjects={SHOWER: "Shower"})
    try:
        confirmed = [_shower_estimate()]
        for reason, replaced in (
            (SHARED_REASON, False),
            (NEGATIVE, False),
            (SCENE_MULTI, False),
            ("off_transition_identified", False),
            (NOT_ESTIMATED, True),
            (None, False),
            ("reader_stale", False),
        ):
            row = _unknown(SHOWER, reason=reason)
            out = core._override_placeholder([row], confirmed)  # noqa: SLF001
            if replaced:
                assert out[0].point_w == pytest.approx(21.644), reason
            else:
                assert out[0].point_w is None, reason
                assert out[0].unavailable_reason == reason, reason
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# Rule B: unplaced implausible-CT reason.
# --------------------------------------------------------------------------- #


def _unplaced_like_core(
    tmp_path: Path,
    *,
    retired_edge: bool = True,
) -> tuple[EngineCore, Database]:
    """Repaired core whose unplaced shower keeps its contradicted carried row."""
    snapshot = _implausible_snapshot(
        [_mapped_estimate(), _carried_shower_estimate()]
    )
    core, db = _repaired_core(tmp_path, snapshot=snapshot)
    # A batch of other unplaced linked devices: they stay unplaced_no_mapping_edge.
    entities = db.repos.entities
    for index in range(15):
        device_id = f"dev_auto_unplaced_load_{index:02d}"
        entities.upsert_device(
            PhysicalDevice(
                device_id=device_id,
                name=f"Unplaced Load {index}",
                origin="ha_device",
                created_at=T0,
            )
        )
        entities.add_entity_link(
            {
                "entity_id": f"switch.unplaced_load_{index}",
                "target_kind": "device",
                "target_id": device_id,
                "role": "load_state",
                "valid_from": T0 - timedelta(days=1),
                "declared_by": "user",
            }
        )
    return core, db


def test_unplaced_implausible_shower_keeps_its_reason_in_tree_and_devices(
    tmp_path: Path,
) -> None:
    core, db = _unplaced_like_core(tmp_path)
    try:
        rows = {row.subject_id: row for row in core.devices_v3()}
        _assert_withheld(rows[SHOWER])
        assert rows[SHOWER].unavailable_reason == IMPLAUSIBLE_CT_REASON
        unplaced = {row["device_id"]: row for row in core._unplaced_devices()}  # noqa: SLF001
        assert unplaced[SHOWER]["reason"] == IMPLAUSIBLE_CT_REASON
        for device_id, row in unplaced.items():
            if device_id != SHOWER:
                assert row["reason"] == "unplaced_no_mapping_edge", device_id

        tree = core.panel_tree()
        nodes = _walk(tree.get("roots") or [])
        shower_node = nodes[SHOWER_NODE_ID]
        assert shower_node["reader_id"] == "unplaced"
        assert shower_node["unavailable_reason"] == IMPLAUSIBLE_CT_REASON
        for node_id, node in nodes.items():
            if node_id.startswith("device:") and node_id.endswith("@unplaced"):
                if node_id != SHOWER_NODE_ID:
                    assert node["unavailable_reason"] == "unplaced_no_mapping_edge"
        stats = tree.get("stats") or {}
        assert stats.get("unplaced_devices") == 16
        assert stats.get("devices") is not None
        # /devices counts unchanged: 16 unplaced rows.
        unplaced_rows = [
            row
            for row in core.devices_v3()
            if row.unavailable_reason
            in ("unplaced_no_mapping_edge", IMPLAUSIBLE_CT_REASON)
        ]
        assert len(unplaced_rows) == 16
        reasons = {row.unavailable_reason for row in unplaced_rows}
        assert reasons == {"unplaced_no_mapping_edge", IMPLAUSIBLE_CT_REASON}
    finally:
        db.close()


def _walk(roots: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    stack = list(roots)
    while stack:
        node = stack.pop()
        if not isinstance(node, dict):
            continue
        node_id = str(node.get("id") or "")
        if node_id:
            out[node_id] = node
        stack.extend(node.get("children") or ())
    return out


# --------------------------------------------------------------------------- #
# Rule C: newest record scene semantics.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("reason", "expected"),
    [
        (SHARED_REASON, SCENE_MULTI),
        (None, SCENE_MULTI),
        (NEGATIVE, NEGATIVE),
        ("off_transition_identified", "off_transition_identified"),
    ],
)
def test_newest_scene_record_normalises_reason(
    tmp_path: Path, reason: str | None, expected: str
) -> None:
    from tests.unit.test_scene_off_transition_dev40 import _scene_estimates

    core, db = _core(
        tmp_path,
        subjects={
            THEATER: "Theater Lights",
            SHOWER: "Other Light",
        },
    )
    try:
        strip, *members = _scene_estimates()
        # Put the two placed subjects into the scene row.
        estimates = [strip.model_copy(update={"subject_id": THEATER})]
        estimates.append(_scene_member(SHOWER, reason))
        _put(db, 1, estimates, group_id="grp-dev65-scene", created_at=T0)
        row = _rows(core)[SHOWER]
        assert row.unavailable_reason == expected
        assert row.point_w is None
    finally:
        db.close()


def _scene_member(subject: str, reason: str | None) -> DeviceEstimate:
    from tests.unit.test_scene_off_transition_dev40 import _unknown_member

    return _unknown_member(subject, reason=reason)


def test_non_scene_shared_record_keeps_shared_ct_mapping_unconfirmed(
    tmp_path: Path,
) -> None:
    core, db = _core(tmp_path, subjects={SHOWER: "Shower"})
    try:
        _put(
            db,
            1,
            [_unknown(SHOWER, reason=SHARED_REASON)],
            group_id="grp-non-scene",
            created_at=T0,
        )
        row = _rows(core)[SHOWER]
        assert row.unavailable_reason == SHARED_REASON
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# /matrix current view neutralises older numeric cell; ?at= stays raw.
# --------------------------------------------------------------------------- #


def test_matrix_current_view_neutralises_older_numeric_cell_for_concrete_record(
    tmp_path: Path,
) -> None:
    snapshot = _snapshot(
        [
            _mapped_estimate(),
            _measured_plug_estimate().model_copy(
                update={
                    "subject_id": PLUG,
                    "source_reader_ids": [BAR_FRIDGE],
                    "evidence_refs": [
                        EvidenceRef(kind="observation", id=BAR_FRIDGE)
                    ],
                    "updated_at": T0,
                }
            ),
        ]
    )
    core, db = _core(
        tmp_path,
        subjects={PLUG: "Measured Plug"},
        snapshot_estimates=[],
    )
    try:
        core.snapshot_assembler.restore(snapshot)
        # The stored plug cell is numeric on its old reader.
        plug_cell = _cell(
            PLUG,
            PLUG_READER,
            power_w=0.0,
            mapping_status=MappingStatus.CONFIRMED,
            observability=Observability.DIRECT,
            status=EstimateStatus.MEASURED,
            ident=IdentifiabilityStatus.IDENTIFIABLE,
        )
        db.repos.mapping.upsert_cells(
            [plug_cell], mapping_version_id=core._matrix_version_id(), at=T0  # noqa: SLF001
        )
        _put(
            db,
            1,
            [_unknown(PLUG, reason=SHARED_REASON)],
            created_at=T0 + timedelta(minutes=5),
        )
        payload = core.matrix_payload()
        cells = [c for c in payload.cells if c.row_id == PLUG]
        assert cells
        assert all(c.power.estimated_power_w is None for c in cells)
        current = core.matrix_payload()
        detail_payload = current
        assert all(c.power.estimated_power_w is None for c in detail_payload.cells)
        # Historical at= stays raw stored evidence.
        historical = core.matrix_payload({"at": (T0 + timedelta(seconds=1)).isoformat()})
        hist_cells = [c for c in historical.cells if c.row_id == PLUG]
        assert hist_cells
        assert any(c.power.estimated_power_w == pytest.approx(0.0) for c in hist_cells)
    finally:
        db.close()


def test_matrix_service_pure_unit_neutralises_demoted_subject_cell() -> None:
    cell = _cell(
        PLUG,
        PLUG_READER,
        power_w=0.0,
        mapping_status=MappingStatus.CONFIRMED,
        observability=Observability.DIRECT,
        status=EstimateStatus.MEASURED,
        ident=IdentifiabilityStatus.IDENTIFIABLE,
    )
    service = MatrixService(
        _Source([cell]),
        versions=VersionTriple(
            topology_version_id="topo-65",
            mapping_version_id="map-65",
            model_set_id="mset-65",
        ),
        placed_device_ids=frozenset({PLUG}),
        demoted_subjects=frozenset({PLUG}),
    )
    snap = _matrix_snapshot(
        [_matrix_estimate(PLUG, 0.0, reader=PLUG_READER)]
    )
    payload = service.payload(snapshot=snap)
    view = next(c for c in payload.cells if c.row_id == PLUG)
    assert view.power.estimated_power_w is None
    assert view.power.measurement_status == EstimateStatus.UNKNOWN
    assert view.identifiability == IdentifiabilityStatus.INSUFFICIENT_EVIDENCE
    assert view.power.bounds is None
    assert view.confidence == ConfidenceVectorV3()
    # Historical at= view stays raw.
    historical = service.payload(
        MatrixFilters(at=T0 + timedelta(seconds=1)), snapshot=snap
    )
    assert historical.cells[0].power.estimated_power_w == pytest.approx(0.0)


# --------------------------------------------------------------------------- #
# Live-shape reconciliation after demotion.
# --------------------------------------------------------------------------- #


def test_snapshot_reconciliation_closes_after_demoting_older_numeric_rows(
    tmp_path: Path,
) -> None:
    """Live dev.64 shape: main 15383.948, only the measured plug 0.1 stays numeric."""
    main_w = 15383.948
    plug = _measured_plug_estimate().model_copy(
        update={
            "point_w": 0.1,
            "bounds": Bounds._point(0.1, "posterior"),
            "updated_at": T0,
        }
    )
    older = _shower_estimate().model_copy(
        update={
            "subject_id": "dev_auto_basement_bathroom_basement_bathroom_toilet_pot_lights",
            "point_w": 9.743,
            "bounds": Bounds._point(9.743, "posterior"),
            "updated_at": T0 - timedelta(hours=4),
        }
    )
    snap = _snapshot([plug, older]).model_copy(
        update={
            "reconciliation": ReconciliationV3(
                main_w=main_w,
                identified_w=0.1 + 9.743,
                group_w=0.0,
                unknown_w=None,
                residual_w=main_w - 0.1 - 9.743,
            )
        }
    )
    core, db = _core(
        tmp_path,
        subjects={PLUG: "Measured Plug"},
        snapshot_estimates=[],
    )
    try:
        core.snapshot_assembler.restore(snap)
        _put(
            db,
            1,
            [
                _unknown(
                    older.subject_id,
                    reason=SCENE_MULTI,
                )
            ],
            created_at=T0 + timedelta(minutes=5),
        )
        view = core.snapshot_v3()
        by_id = {e.subject_id: e for e in view.device_estimates}
        assert by_id[PLUG].point_w == pytest.approx(0.1)
        assert by_id[older.subject_id].point_w is None
        recon = view.reconciliation
        assert recon.main_w == pytest.approx(main_w)
        assert recon.identified_w == pytest.approx(0.1)
        assert recon.residual_w == pytest.approx(main_w - 0.1)
        assert recon.unknown_w is None
        assert recon.balance_error_w is None
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# Failure degradation keeps an honest placeholder.
# --------------------------------------------------------------------------- #


def test_failing_evidence_repo_degrades_to_generic_placeholder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    core, db = _core(tmp_path, subjects={SHOWER: "Shower"})
    try:
        _put(db, 1, [_shower_estimate()], created_at=T0)

        def _boom(*_args: Any, **_kwargs: Any) -> Any:
            raise RuntimeError("corrupt evidence read")

        monkeypatch.setattr(db.repos.evidence, "device_records_from_v3", _boom)
        row = _rows(core)[SHOWER]
        assert row.point_w is None
        assert row.unavailable_reason == NOT_ESTIMATED
    finally:
        db.close()

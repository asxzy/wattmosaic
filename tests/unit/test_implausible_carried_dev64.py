"""dev.64 item 410: withheld carried stored estimates after CT repair.

Live dev.63 defect: the startup repair retired the contradicting
``auto_placement`` edge (``lifecycle=retired, valid_until`` set) and promoted a
mapping version with no such edge.  The read-layer withholding (dev.63) only
classified pairs named by *in-force active mapping edges*, so the carried /
persisted stored estimate -- which still cites
``source_reader_ids: ["refoss_sub_panel_bar_fridge_1"]`` from the old mapping
version -- was published with 21.644 W on ``/devices``, ``/devices/{id}`` and
``/snapshot`` and counted in ``reconciliation.identified_w``.

Required behaviour pinned here:

* classification also uses each estimate row's OWN ``source_reader_ids`` (a
  reader declared non-lighting, with a non-blank label, for a subject with an
  open linked ``light.*`` entity), regardless of whether an in-force mapping
  edge still names the pair;
* withheld rows keep the exact dev.63 shape (null point, unknown status,
  insufficient evidence, method none, empty confidence, empty sources, bounds
  ``[0, null]``, reason ``implausible_ct_mapping``) while preserving
  ``display_name``, ``subject_id`` and ``versions``;
* ``/snapshot`` reconciliation excludes the withheld watts (100 -> identified
  50, residual 50, unknown null, balance error null), and ``/devices`` and
  ``/devices/{id}`` agree;
* ``/matrix`` never publishes the numeric cell or counts the withheld watts in
  reader totals;
* non-light loads, blank/absent labels, absent links, lighting-declared rows
  and legacy carried rows with empty ``source_reader_ids`` are never
  over-classified; raw stored rows and the assembled snapshot stay untouched.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest
from wattmosaic_engine.contracts import (
    Bounds,
    ConfidenceVectorV3,
    EdgeLifecycleV3,
    EstimateStatus,
    EvidenceRef,
    IdentifiabilityStatus,
    InferenceMethod,
    ReaderMeasurement,
    VersionTriple,
)
from wattmosaic_engine.electrical.ct_class import IMPLAUSIBLE_CT_REASON

from tests.unit.test_devices_inventory_dev41 import MAPPED, _mapped_estimate
from tests.unit.test_estimate_visibility_dev44 import PLUG, SHOWER, VT
from tests.unit.test_estimate_visibility_dev45 import _put
from tests.unit.test_implausible_ct_dev63 import (
    BAR_FRIDGE,
    BAR_FRIDGE_LABEL,
    LIGHTS,
    T0,
    _assert_withheld,
    _endpoint,
    _implausible_core,
    _implausible_snapshot,
    _mapping_edge,
    _shower_matrix_cell,
    _shower_numeric_estimate,
)
from tests.unit.test_off_transition_identified_dev39 import _estimate as _record_estimate
from tests.unit.test_unmapped_auto_placement_dev40 import SUB_L1

LIVE_VERSIONS = VersionTriple(
    topology_version_id="topo-1878",
    mapping_version_id="map-364",
    model_set_id="mset-live",
)
LIVE_CONFIDENCE = ConfidenceVectorV3(
    measurement_quality=0.98,
    topology_consistency=0.3,
    identifiability=1.0,
    freshness=0.0,
)


# --------------------------------------------------------------------------- #
# Helpers: the live dev.63 repaired state
# --------------------------------------------------------------------------- #


def _carried_shower_estimate(
    *,
    source_reader_ids: list[str] | None = None,
) -> object:
    estimate = _shower_numeric_estimate()
    updates: dict[str, object] = {
        "versions": LIVE_VERSIONS,
        "confidence": LIVE_CONFIDENCE,
    }
    if source_reader_ids is not None:
        updates["source_reader_ids"] = list(source_reader_ids)
    return estimate.model_copy(update=updates)


def _nonlight_bar_fridge_estimate(*, point_w: float = 30.0) -> object:
    estimate = _record_estimate(
        PLUG,
        point_w=point_w,
        readers=[BAR_FRIDGE],
        refs=[EvidenceRef(kind="observation", id=BAR_FRIDGE)],
    )
    return estimate.model_copy(
        update={
            "status": EstimateStatus.ESTIMATED,
            "method": InferenceMethod.JOINT_DELTA,
            "identifiability": IdentifiabilityStatus.IDENTIFIABLE,
            "bounds": Bounds._point(point_w, "posterior"),
            "confidence": ConfidenceVectorV3(
                measurement_quality=0.9, identifiability=1.0
            ),
            "display_name": "Measured Plug",
            "versions": LIVE_VERSIONS,
            "updated_at": T0,
            "unavailable_reason": None,
        }
    )


def _drop_shower_edge(core) -> str:
    versions = core._v3_topology_service().versions  # noqa: SLF001
    current_id = versions.current().mapping_version_id
    kept = [
        edge
        for edge in versions.mapping_view(current_id).edges()
        if not (edge.subject_id == SHOWER and edge.endpoint_id == BAR_FRIDGE)
    ]
    mid = versions.propose_mapping(kept, None)
    versions.promote_mapping(mid, "test drop shower edge")
    return mid


def _repaired_core(
    tmp_path: Path,
    *,
    snapshot,
    bar_fridge_label: str | None = BAR_FRIDGE_LABEL,
    shower_entity: str | None = (
        "light.master_ensuite_bathroom_master_ensuite_bathroom_shower_pot_lights"
    ),
    retire: bool = True,
):
    """Core with MAIN/LIGHTS/PLUG plus a retired bar-fridge shower edge."""
    core, db = _implausible_core(
        tmp_path,
        bar_fridge_label=bar_fridge_label,
        shower_edge=_mapping_edge(
            SHOWER, BAR_FRIDGE, lifecycle=EdgeLifecycleV3.CANDIDATE
        ),
        snapshot=snapshot,
        shower_entity=shower_entity,
    )
    if retire:
        before = core._v3_topology_service().versions.current().mapping_version_id  # noqa: SLF001
        new_id = core.retire_implausible_auto_placement_edges(
            at=T0 + timedelta(minutes=1)
        )
        assert new_id is not None and new_id != before
        active = db.repos.mapping.mapping_edges(new_id)
        assert not [
            row
            for row in active
            if row["subject_id"] == SHOWER and row["endpoint_id"] == BAR_FRIDGE
        ]
        old_rows = [
            row
            for row in db.repos.mapping.mapping_edges(before)
            if row["subject_id"] == SHOWER and row["endpoint_id"] == BAR_FRIDGE
        ]
        assert old_rows
        assert all(
            str(row["lifecycle"]) == "retired" and row.get("valid_until")
            for row in old_rows
        )
    else:
        _drop_shower_edge(core)
    return core, db


def _live_snapshot(*, estimates=None, main_w: float = 100.0):
    if estimates is None:
        estimates = [_mapped_estimate(), _carried_shower_estimate()]
    return _implausible_snapshot(estimates, main_w=main_w)


# --------------------------------------------------------------------------- #
# /devices and /devices/{id}
# --------------------------------------------------------------------------- #


def test_devices_withholds_carried_shower_row_after_repair(tmp_path: Path) -> None:
    snapshot = _live_snapshot()
    core, db = _repaired_core(tmp_path, snapshot=snapshot)
    try:
        rows = {row.subject_id: row for row in core.devices_v3()}
        shower = rows[SHOWER]
        _assert_withheld(shower)
        assert shower.display_name == "Master Ensuite Shower Pot Lights"
        assert shower.subject_id == SHOWER
        assert shower.versions == LIVE_VERSIONS
        assert shower.unavailable_reason == IMPLAUSIBLE_CT_REASON
        assert core.device_v3(SHOWER) == shower
        # No over-classification and no regression on other rows.
        assert rows[MAPPED].point_w == pytest.approx(50.0)
        assert rows[MAPPED].unavailable_reason is None
        # Stored snapshot row and estimate history stay raw.
        stored = next(
            e
            for e in core.snapshot_assembler.current.device_estimates
            if e.subject_id == SHOWER
        )
        assert stored.point_w == pytest.approx(21.644)
        assert stored.source_reader_ids == [BAR_FRIDGE]
    finally:
        db.close()


def test_devices_active_edge_regression_still_withholds(tmp_path: Path) -> None:
    snapshot = _live_snapshot()
    core, db = _implausible_core(tmp_path, snapshot=snapshot)
    try:
        rows = {row.subject_id: row for row in core.devices_v3()}
        _assert_withheld(rows[SHOWER])
        _assert_withheld(core.device_v3(SHOWER))
        by_id = {e.subject_id: e for e in core.snapshot_v3().device_estimates}
        _assert_withheld(by_id[SHOWER])
    finally:
        db.close()


def test_devices_withhold_confirmed_stored_record_after_repair(
    tmp_path: Path,
) -> None:
    snapshot = _live_snapshot()
    core, db = _repaired_core(tmp_path, snapshot=snapshot)
    try:
        _put(
            db,
            9,
            [_carried_shower_estimate()],
            group_id="grp-shower-dev64",
        )
        rows = {row.subject_id: row for row in core.devices_v3()}
        _assert_withheld(rows[SHOWER])
        snap = core.snapshot_v3()
        by_id = {e.subject_id: e for e in snap.device_estimates}
        _assert_withheld(by_id[SHOWER])
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# /snapshot
# --------------------------------------------------------------------------- #


def test_snapshot_withholds_carried_row_and_reconciles_after_repair(
    tmp_path: Path,
) -> None:
    snapshot = _live_snapshot()
    # The carried snapshot counted the shower before the read-layer fix.
    assert snapshot.reconciliation.identified_w == pytest.approx(71.644)
    assert snapshot.reconciliation.residual_w == pytest.approx(28.356)
    core, db = _repaired_core(tmp_path, snapshot=snapshot)
    try:
        view = core.snapshot_v3()
        by_id = {e.subject_id: e for e in view.device_estimates}
        shower = by_id[SHOWER]
        _assert_withheld(shower)
        assert shower.display_name == "Master Ensuite Shower Pot Lights"
        assert shower.versions == LIVE_VERSIONS
        assert by_id[MAPPED].point_w == pytest.approx(50.0)
        recon = view.reconciliation
        assert recon.identified_w == pytest.approx(50.0)
        assert recon.residual_w == pytest.approx(50.0)
        assert recon.unknown_w is None
        assert recon.balance_error_w is None
        assert recon.main_w == pytest.approx(
            recon.identified_w + (recon.group_w or 0.0) + recon.residual_w
        )
        # No mutation of the published snapshot.
        assert core.snapshot_assembler.current is snapshot
        assert any(
            e.subject_id == SHOWER and e.point_w == pytest.approx(21.644)
            for e in snapshot.device_estimates
        )
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# No over-classification
# --------------------------------------------------------------------------- #


def test_non_light_load_on_bar_fridge_reader_stays_numeric(tmp_path: Path) -> None:
    snapshot = _live_snapshot(
        estimates=[_mapped_estimate(), _nonlight_bar_fridge_estimate()]
    )
    core, db = _repaired_core(tmp_path, snapshot=snapshot)
    try:
        rows = {row.subject_id: row for row in core.devices_v3()}
        assert rows[PLUG].point_w == pytest.approx(30.0)
        assert rows[PLUG].unavailable_reason is None
        by_id = {e.subject_id: e for e in core.snapshot_v3().device_estimates}
        assert by_id[PLUG].point_w == pytest.approx(30.0)
        assert by_id[PLUG].unavailable_reason is None
    finally:
        db.close()


@pytest.mark.parametrize("label", ["   ", None])
def test_blank_or_absent_endpoint_label_stays_numeric(
    tmp_path: Path, label: str | None
) -> None:
    snapshot = _live_snapshot()
    core, db = _repaired_core(
        tmp_path, snapshot=snapshot, bar_fridge_label=label, retire=False
    )
    try:
        rows = {row.subject_id: row for row in core.devices_v3()}
        assert rows[SHOWER].point_w == pytest.approx(21.644)
        assert rows[SHOWER].unavailable_reason is None
        by_id = {e.subject_id: e for e in core.snapshot_v3().device_estimates}
        assert by_id[SHOWER].point_w == pytest.approx(21.644)
    finally:
        db.close()


def test_absent_light_link_stays_numeric(tmp_path: Path) -> None:
    snapshot = _live_snapshot()
    core, db = _repaired_core(
        tmp_path, snapshot=snapshot, shower_entity=None, retire=False
    )
    try:
        rows = {row.subject_id: row for row in core.devices_v3()}
        assert rows[SHOWER].point_w == pytest.approx(21.644)
        assert rows[SHOWER].unavailable_reason is None
        by_id = {e.subject_id: e for e in core.snapshot_v3().device_estimates}
        assert by_id[SHOWER].point_w == pytest.approx(21.644)
    finally:
        db.close()


def test_light_on_lighting_declared_readers_stays_numeric(tmp_path: Path) -> None:
    # A reader whose declared label names lighting ("lights"/"Lights L1").
    snapshot = _live_snapshot(
        estimates=[
            _mapped_estimate(),
            _carried_shower_estimate(source_reader_ids=[LIGHTS]),
        ]
    )
    core, db = _repaired_core(tmp_path, snapshot=snapshot, retire=False)
    try:
        rows = {row.subject_id: row for row in core.devices_v3()}
        assert rows[SHOWER].point_w == pytest.approx(21.644)
        assert rows[SHOWER].unavailable_reason is None
        by_id = {e.subject_id: e for e in core.snapshot_v3().device_estimates}
        assert by_id[SHOWER].point_w == pytest.approx(21.644)
    finally:
        db.close()

    snapshot2 = _live_snapshot(
        estimates=[
            _mapped_estimate(),
            _carried_shower_estimate(source_reader_ids=[SUB_L1]),
        ]
    )
    core2, db2 = _repaired_core(tmp_path / "l1", snapshot=snapshot2, retire=False)
    try:
        _endpoint(db2, SUB_L1, scope="panel_feed", display_name="Lights L1")
        rows = {row.subject_id: row for row in core2.devices_v3()}
        assert rows[SHOWER].point_w == pytest.approx(21.644)
        assert rows[SHOWER].unavailable_reason is None
        by_id = {e.subject_id: e for e in core2.snapshot_v3().device_estimates}
        assert by_id[SHOWER].point_w == pytest.approx(21.644)
    finally:
        db2.close()


def test_legacy_carried_row_without_source_readers_stays_as_today(
    tmp_path: Path,
) -> None:
    snapshot = _live_snapshot(
        estimates=[
            _mapped_estimate(),
            _carried_shower_estimate(source_reader_ids=[]),
        ]
    )
    core, db = _repaired_core(tmp_path, snapshot=snapshot)
    try:
        rows = {row.subject_id: row for row in core.devices_v3()}
        assert rows[SHOWER].point_w == pytest.approx(21.644)
        assert rows[SHOWER].unavailable_reason is None
        assert rows[SHOWER].source_reader_ids == []
        by_id = {e.subject_id: e for e in core.snapshot_v3().device_estimates}
        assert by_id[SHOWER].point_w == pytest.approx(21.644)
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# /matrix
# --------------------------------------------------------------------------- #


def _reader_measured_snapshot():
    snap = _live_snapshot()
    return snap.model_copy(
        update={
            "reader_measurements": [
                ReaderMeasurement(
                    reader_id=BAR_FRIDGE,
                    observed_at=T0,
                    received_at=T0,
                    active_power_w=100.0,
                    phase="unknown",
                    measurement_type="instantaneous",
                    calibration_version="dev64",
                    measurement_basis="monitor_reported",
                    sequence=1,
                )
            ],
            "residual_estimates": [],
        }
    )


def test_matrix_after_repair_has_no_carried_bar_fridge_numeric_cell(
    tmp_path: Path,
) -> None:
    snapshot = _reader_measured_snapshot()
    core, db = _repaired_core(tmp_path, snapshot=snapshot)
    try:
        # The stored cell is left in the current sparse view under the ACTIVE
        # (post-repair) mapping version: its neutralisation therefore relies on
        # the carried estimate's own source readers, not on stale provenance.
        active_versions = core._matrix_versions()  # noqa: SLF001
        active = str(active_versions["mapping_version_id"])
        assert active not in (VT.mapping_version_id, LIVE_VERSIONS.mapping_version_id)
        stored_cell = _shower_matrix_cell().model_copy(
            update={
                "provenance": _shower_matrix_cell().provenance.model_copy(
                    update={
                        "topology_version_id": active_versions["topology_version_id"],
                        "mapping_version_id": active,
                        "model_version_id": active_versions["model_set_id"],
                    }
                )
            }
        )
        db.repos.mapping.upsert_cells([stored_cell], mapping_version_id=active, at=T0)
        payload = core.matrix_payload()
        barrier = [
            cell
            for cell in payload.cells
            if cell.row_id == SHOWER and cell.reader_id == BAR_FRIDGE
        ]
        assert all(cell.power.estimated_power_w is None for cell in barrier)
        assert not any(
            cell.power.estimated_power_w == pytest.approx(21.644)
            for cell in payload.cells
        )
        column = payload.reader_totals[BAR_FRIDGE]
        assert column.known_contrib_w is None
        assert column.known_contributions == []
        assert column.residual_w == pytest.approx(100.0)
        detail = core.matrix_reader_detail(BAR_FRIDGE)
        assert detail.known_contrib_w is None
        assert detail.known_contributions == []
        assert detail.residual_w == pytest.approx(100.0)
        # Stored history stays raw.
        raw = db.repos.mapping.cells_as_of(T0 + timedelta(seconds=1))
        stored = [
            c
            for c in raw
            if c["row_id"] == SHOWER and c["reader_id"] == BAR_FRIDGE
        ]
        assert stored and stored[0]["power_json"]["estimated_power_w"] == pytest.approx(
            21.644
        )
    finally:
        db.close()


def test_matrix_after_repair_without_stored_cell_does_not_synthesize_carried_cell(
    tmp_path: Path,
) -> None:
    snapshot = _reader_measured_snapshot()
    core, db = _repaired_core(tmp_path, snapshot=snapshot)
    try:
        payload = core.matrix_payload()
        assert not [
            cell
            for cell in payload.cells
            if cell.row_id == SHOWER and cell.reader_id == BAR_FRIDGE
        ]
        assert not any(
            cell.power.estimated_power_w == pytest.approx(21.644)
            for cell in payload.cells
        )
    finally:
        db.close()


def test_matrix_active_edge_regression_still_withholds(tmp_path: Path) -> None:
    snapshot = _reader_measured_snapshot()
    core, db = _implausible_core(tmp_path, snapshot=snapshot)
    try:
        db.repos.mapping.upsert_cells(
            [_shower_matrix_cell()], mapping_version_id=VT.mapping_version_id, at=T0
        )
        payload = core.matrix_payload()
        shower = next(
            cell
            for cell in payload.cells
            if cell.row_id == SHOWER and cell.reader_id == BAR_FRIDGE
        )
        assert shower.power.estimated_power_w is None
        column = payload.reader_totals[BAR_FRIDGE]
        assert column.known_contrib_w is None
        assert column.residual_w == pytest.approx(100.0)
    finally:
        db.close()

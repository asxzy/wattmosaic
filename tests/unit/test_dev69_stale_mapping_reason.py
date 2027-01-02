"""dev.69 item 463: stale readers hide mapping and say why on every read view.

Failing-first pins for the live dev.68 finding:

* A stale-reader cell in the current matrix view kept ``mapping_status
  confirmed`` / ``observability direct`` beside an em-dash estimate.  Stale
  cells must be neutralised exactly like demoted cells (mapping unknown/
  unknown/null/null, visual unknown, power unknown/null, insufficient
  evidence, empty confidence) on the grid and every pinned current-view drill;
  ``mapping_history``, ``at=`` and stored rows stay raw.
* Three of four stale plugs published ``status unknown``, ``point_w null`` and
  ``unavailable_reason null`` on ``/snapshot``, ``/devices`` and
  ``/devices/{id}``.  Any device whose source reader is stale carries
  ``unavailable_reason: stale_reader_measurement`` unless it already has a
  stronger explicit stored reason (e.g. ``negative_estimate``).
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from wattmosaic_engine.contracts import (
    Bounds,
    CellVisual,
    ConfidenceVectorV3,
    EstimateStatus,
    IdentifiabilityStatus,
    MappingStatus,
    Observability,
)
from wattmosaic_engine.mapping.service import MatrixFilters

from tests.unit.test_estimate_visibility_dev45 import T0 as T0_45
from tests.unit.test_estimate_visibility_dev45 import _unknown
from tests.unit.test_identified_balance_dev46 import (
    FRESH_PLUG,
    FRESH_PLUG_READER,
    STALE_PLUG,
    STALE_PLUG_READER,
    STALE_ZERO,
    STALE_ZERO_2,
    STALE_ZERO_2_READER,
    STALE_ZERO_3,
    STALE_ZERO_3_READER,
    STALE_ZERO_READER,
    _live_core,
)
from tests.unit.test_matrix_stale_cells_dev36 import (
    AT,
    _cell,
    _Facade,
    _service,
    _snapshot,
    _Source,
)

STALE_READER = "plug_8ccaa2b1f8ee3875fe3a48c3ff222030"
FRESH_READER = "plug_2b1a8126a74b6d8e4baab1d4ac93c8bf"
STALE_REASON = "stale_reader_measurement"


def _stale_snapshot() -> SimpleNamespace:
    return _snapshot(
        snapshot_id="snap-dev69",
        stale_sources=[f"{STALE_READER}: missing_sample (no sample in window)"],
        system_quality=SimpleNamespace(
            channels={
                FRESH_READER: {"status": "good", "fresh": True},
                STALE_READER: {"status": "good", "fresh": True},
            }
        ),
    )


def _stale_stored_cell():
    return _cell(
        "pd_from_ha_8ccaa2b1f8ee3875fe3a48c3ff222030",
        STALE_READER,
        power_w=None,
        mapping_status=MappingStatus.CONFIRMED,
        observability=Observability.DIRECT,
        visual=CellVisual.CONFIRMED_INFERRED,
        status=EstimateStatus.UNKNOWN,
        identifiability=IdentifiabilityStatus.INSUFFICIENT_EVIDENCE,
    )


def _fresh_stored_cell():
    return _cell(
        "pd_from_ha_2b1a8126a74b6d8e4baab1d4ac93c8bf",
        FRESH_READER,
        power_w=0.0,
        mapping_status=MappingStatus.CONFIRMED,
        observability=Observability.DIRECT,
        visual=CellVisual.CONFIRMED_INFERRED,
        status=EstimateStatus.MEASURED,
    )


def _assert_stale_mapping_neutral(cell) -> None:
    assert cell.mapping.mapping_status == MappingStatus.UNKNOWN
    assert cell.mapping.observability == Observability.UNKNOWN
    assert cell.mapping.relation_type is None
    assert cell.mapping.mapping_confidence is None
    assert cell.visual == CellVisual.UNKNOWN
    assert cell.power.measurement_status == EstimateStatus.UNKNOWN
    assert cell.power.estimated_power_w is None
    assert cell.power.bounds is None
    assert cell.identifiability == IdentifiabilityStatus.INSUFFICIENT_EVIDENCE
    assert cell.confidence == ConfidenceVectorV3()


def test_stale_reader_current_view_cell_neutralises_mapping_but_keeps_raw_history() -> None:
    fresh = _fresh_stored_cell()
    stale = _stale_stored_cell()
    source = _Source([fresh, stale])
    service = _service([fresh, stale])
    snapshot = _stale_snapshot()

    payload = service.payload(snapshot=snapshot)
    by_row = {c.row_id: c for c in payload.cells}
    assert by_row[fresh.row_id].mapping.mapping_status == MappingStatus.CONFIRMED
    assert by_row[fresh.row_id].mapping.observability == Observability.DIRECT
    assert by_row[fresh.row_id].visual == CellVisual.CONFIRMED_INFERRED
    assert by_row[fresh.row_id].power.estimated_power_w == pytest.approx(0.0)
    assert by_row[fresh.row_id].power.measurement_status == EstimateStatus.MEASURED
    stale_grid = by_row[stale.row_id]
    _assert_stale_mapping_neutral(stale_grid)

    # Cell drill, row drill and reader drill render the same neutralised cell.
    detail = service.cell_detail(stale.row_id, STALE_READER, snapshot=snapshot)
    assert detail.cell == stale_grid
    # Stored mapping history stays raw.
    assert detail.mapping_history
    assert detail.mapping_history[-1].mapping.mapping_status == MappingStatus.CONFIRMED
    assert detail.mapping_history[-1].mapping.observability == Observability.DIRECT
    assert detail.mapping_history[-1].visual == CellVisual.CONFIRMED_INFERRED

    row = service.row_detail(stale.row_id, snapshot=snapshot)
    assert [c for c in row.cells if c.row_id == stale.row_id] == [stale_grid]
    assert row.mapping_history[-1]["mapping_status"] == "confirmed"
    assert row.mapping_history[-1]["estimated_power_w"] is None

    reader = service.reader_detail(STALE_READER, snapshot=snapshot)
    assert reader.known_contributions == []
    assert reader.known_contrib_w is None

    # Historical at= view and stored rows stay raw evidence.
    historical = service.payload(MatrixFilters(at=AT), snapshot=snapshot)
    hist_cell = next(c for c in historical.cells if c.row_id == stale.row_id)
    assert hist_cell.mapping.mapping_status == MappingStatus.CONFIRMED
    assert hist_cell.mapping.observability == Observability.DIRECT
    assert hist_cell.visual == CellVisual.CONFIRMED_INFERRED
    stored = next(c for c in source.page({}, page=1, page_size=10) if c.row_id == stale.row_id)
    assert stored.mapping.mapping_status == MappingStatus.CONFIRMED
    assert stored.visual == CellVisual.CONFIRMED_INFERRED


def test_pinned_current_view_drills_neutralise_stale_reader_mapping() -> None:
    fresh = _fresh_stored_cell()
    stale = _stale_stored_cell()
    service = _service([fresh, stale])
    snapshot = _stale_snapshot()
    facade = _Facade(service, snapshot)

    grid = facade.matrix_payload()
    assert grid.snapshot_id == "snap-dev69"
    grid_stale = next(c for c in grid.cells if c.row_id == stale.row_id)
    _assert_stale_mapping_neutral(grid_stale)
    neutralised = _Facade(service, snapshot)  # fresh facade, no cached view
    pinned_cell = neutralised.matrix_cell_detail(
        stale.row_id, STALE_READER, snapshot_id="snap-dev69", row_kind="device"
    ).cell
    assert pinned_cell == grid_stale
    pinned_row = neutralised.matrix_row_detail(
        stale.row_id, snapshot_id="snap-dev69"
    )
    row_cell = next(c for c in pinned_row.cells if c.row_id == stale.row_id)
    assert row_cell == grid_stale
    # mapping_history in the row drill stays raw stored mapping.
    assert pinned_row.mapping_history[-1]["mapping_status"] == "confirmed"
    pinned_reader = neutralised.matrix_reader_detail(
        STALE_READER, snapshot_id="snap-dev69"
    )
    assert pinned_reader.known_contributions == []
    assert pinned_reader.known_contrib_w is None
    # The fresh measured plug stays confirmed/direct/measured 0.0 W.
    fresh_cell = next(c for c in grid.cells if c.row_id == fresh.row_id)
    assert fresh_cell.mapping.mapping_status == MappingStatus.CONFIRMED
    assert fresh_cell.mapping.observability == Observability.DIRECT
    assert fresh_cell.power.estimated_power_w == pytest.approx(0.0)
    assert fresh_cell.power.measurement_status == EstimateStatus.MEASURED


def _reader_ceiling_unknown(subject: str, reader: str, reason: str | None):
    row = _unknown(subject, reason=reason, readers=[reader])
    return row.model_copy(
        update={
            "bounds": Bounds(
                lower_w=None, upper_w=None, basis="reader_ceiling"
            ),
            "updated_at": T0_45,
        }
    )


def _restore_snapshot_with(core, rows):
    base = core._v3_snapshot()  # noqa: SLF001
    assert base is not None
    assert base.stale_sources
    core.snapshot_assembler.restore(base.model_copy(update={"device_estimates": rows}))


def test_stale_reader_unknown_rows_carry_stale_reason_on_all_views(
    tmp_path: Path,
) -> None:
    core, db = _live_core(tmp_path)
    try:
        rows = [
            _reader_ceiling_unknown(STALE_PLUG, STALE_PLUG_READER, None),
            _reader_ceiling_unknown(STALE_ZERO, STALE_ZERO_READER, None),
            _reader_ceiling_unknown(STALE_ZERO_2, STALE_ZERO_2_READER, None),
            _reader_ceiling_unknown(STALE_ZERO_3, STALE_ZERO_3_READER, None),
            _reader_ceiling_unknown(FRESH_PLUG, FRESH_PLUG_READER, None),
        ]
        _restore_snapshot_with(core, rows)

        snapshot_rows = {
            e.subject_id: e for e in core.snapshot_v3().device_estimates
        }
        device_rows = {e.subject_id: e for e in core.devices_v3()}
        for subject in (STALE_PLUG, STALE_ZERO, STALE_ZERO_2, STALE_ZERO_3):
            for view, row in (
                ("snapshot", snapshot_rows[subject]),
                ("devices", device_rows[subject]),
                ("detail", core.device_v3(subject)),
            ):
                assert row.point_w is None, (subject, view)
                assert row.status == EstimateStatus.UNKNOWN, (subject, view)
                assert row.unavailable_reason == STALE_REASON, (subject, view)
        # A fresh reader with no reason stays None on every view.
        assert snapshot_rows[FRESH_PLUG].unavailable_reason is None
        assert device_rows[FRESH_PLUG].unavailable_reason is None
        assert core.device_v3(FRESH_PLUG).unavailable_reason is None

        # The persisted snapshot row is never mutated.
        stored = {
            e.subject_id: e for e in core._v3_snapshot().device_estimates  # noqa: SLF001
        }
        assert stored[STALE_PLUG].unavailable_reason is None
        assert stored[STALE_ZERO].unavailable_reason is None
    finally:
        db.close()


def test_stronger_explicit_reason_on_stale_reader_stays(tmp_path: Path) -> None:
    core, db = _live_core(tmp_path)
    try:
        _restore_snapshot_with(
            core,
            [
                _reader_ceiling_unknown(
                    STALE_PLUG, STALE_PLUG_READER, "negative_estimate"
                ),
            ],
        )
        snapshot_rows = {
            e.subject_id: e for e in core.snapshot_v3().device_estimates
        }
        device_rows = {e.subject_id: e for e in core.devices_v3()}
        for row in (
            snapshot_rows[STALE_PLUG],
            device_rows[STALE_PLUG],
            core.device_v3(STALE_PLUG),
        ):
            assert row.unavailable_reason == "negative_estimate"
            assert row.status == EstimateStatus.UNKNOWN
            assert row.point_w is None
    finally:
        db.close()


def _older_stored_cell(row_id: str, reader_id: str):
    return _cell(
        row_id,
        reader_id,
        power_w=0.0,
        topo="topo-1883",
        mapping="map-365",
        model="mset-old",
        mapping_status=MappingStatus.CONFIRMED,
        observability=Observability.DIRECT,
        visual=CellVisual.CONFIRMED_INFERRED,
        status=EstimateStatus.MEASURED,
    )


def test_older_version_stale_reader_cell_is_demoted_but_older_fresh_keeps_mapping() -> None:
    """dev.69 follow-up: stale-reader neutralisation wins over the older branch.

    The live dev.69 stale plugs had stored cells whose provenance topology
    ``topo-1883`` was older than active ``topo-1891`` AND whose reader was
    stale.  The stale branch must be checked before ``older`` so those cells
    render demoted/unknown mapping; an older-version cell on a fresh reader
    still keeps its mapping/visual per the dev.36 pin.
    """
    stale_older = _older_stored_cell("plug_stale_older", STALE_READER)
    fresh_older = _older_stored_cell("plug_fresh_older", FRESH_READER)
    service = _service([stale_older, fresh_older])
    snapshot = _stale_snapshot()

    payload = service.payload(snapshot=snapshot)
    by_row = {c.row_id: c for c in payload.cells}
    stale_grid = by_row[stale_older.row_id]
    _assert_stale_mapping_neutral(stale_grid)
    fresh_grid = by_row[fresh_older.row_id]
    assert fresh_grid.power.estimated_power_w is None
    assert fresh_grid.mapping.mapping_status == MappingStatus.CONFIRMED
    assert fresh_grid.mapping.observability == Observability.DIRECT
    assert fresh_grid.visual == CellVisual.CONFIRMED_INFERRED

    facade = _Facade(service, snapshot)
    grid = facade.matrix_payload()
    assert next(c for c in grid.cells if c.row_id == stale_older.row_id) == stale_grid
    pinned_cell = facade.matrix_cell_detail(
        stale_older.row_id,
        STALE_READER,
        snapshot_id="snap-dev69",
        row_kind="device",
    ).cell
    assert pinned_cell == stale_grid
    # Stored mapping history stays raw.
    detail = service.cell_detail(stale_older.row_id, STALE_READER, snapshot=snapshot)
    assert detail.mapping_history[-1].mapping.mapping_status == MappingStatus.CONFIRMED
    assert detail.mapping_history[-1].visual == CellVisual.CONFIRMED_INFERRED

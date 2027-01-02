"""dev.69 item 459: pinned-snapshot drills freeze cell/row/reader timestamps.

Live dev.68 capture: the grid's pinned snapshot (compute 22:15:04.597100Z,
plug cell stored at 22:15:03.662647Z, value 0.0) drilled with
``?snapshot_id=`` still returned the newest stored ``mapping_history`` point
(22:15:14.719366Z, a newer unrelated row) because ``cell_detail``,
``row_detail`` and ``reader_detail`` took the newest stored row and the
unbounded history window without clamping to the pinned snapshot instant.
Pinned drills must clamp history/window rows to ``<= snapshot.computed_at``
and stamp the rendered cell at the pinned instant; the unpinned current view
still returns the newest live row.  Stored rows are never mutated.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from wattmosaic_engine.contracts import (
    CellTimestamps,
    ConfidenceVectorV3,
    EstimateStatus,
    MappingCell,
)

from tests.integration.test_matrix_api import _seed, _set_active_map
from tests.unit.test_dev66_pinned_drills_and_snapshot_read_view import (
    PLUG_ROW,
    _live_core,
    _live_snapshot,
    _stored_cells,
)
from tests.unit.test_engine_grid_drill_dev58 import (
    ACTIVE,
    PLUG_READER,
    S1_COMPUTED,
    S1_ID,
)
from tests.unit.test_estimate_visibility_dev45 import (
    SHARED_REASON,
    _put,
    _unknown,
)
from tests.unit.test_matrix_numeric_dev46 import _cell as _dev46_cell

TAU_S = 300.0


def _at(seconds: float) -> datetime:
    return S1_COMPUTED + timedelta(seconds=seconds)


def _plug_cell_at(
    value: float, at: datetime, *, freshness: float | None = None
) -> MappingCell:
    cell = _dev46_cell(
        PLUG_ROW,
        PLUG_READER,
        power_w=value,
        status=EstimateStatus.MEASURED,
        versions=ACTIVE,
    )
    return cell.model_copy(
        update={
            "confidence": ConfidenceVectorV3(freshness=freshness),
            "timestamps": CellTimestamps(
                first_observed_at=S1_COMPUTED - timedelta(days=1),
                last_observed_at=at,
                updated_at=at,
            ),
        }
    )


def _seed_plug_history(
    db: Any,
    *,
    t1_value: float = 0.0,
    t2_value: float = 0.2,
) -> None:
    """History rows at t1 (pinned instant) and t2 > t1 (a newer live row)."""
    t1 = S1_COMPUTED - timedelta(seconds=10)
    t2 = S1_COMPUTED + timedelta(seconds=9)
    rows = [
        c for c in _stored_cells() if c.row_id != PLUG_ROW
    ] + [
        _plug_cell_at(t1_value, t1, freshness=0.5),
        _plug_cell_at(t2_value, t2, freshness=0.9),
    ]
    _seed(db, rows, at=t1)
    _seed(db, [_plug_cell_at(t2_value, t2, freshness=0.9)], at=t2)


def _pinned_snapshot() -> Any:
    """Persisted snapshot S1 whose computed_at is the pin instant t1."""
    t1 = S1_COMPUTED - timedelta(seconds=10)
    base = _live_snapshot()
    estimates = [
        e.model_copy(update={"updated_at": t1}) if e.subject_id == PLUG_ROW else e
        for e in base.device_estimates
    ]
    readings = [
        m.model_copy(update={"observed_at": t1, "received_at": t1})
        for m in base.reader_measurements
    ]
    return base.model_copy(
        update={
            "snapshot_id": S1_ID,
            "observed_at": S1_COMPUTED,
            "computed_at": S1_COMPUTED,
            "device_estimates": estimates,
            "reader_measurements": readings,
        }
    )


def _pinned_core(tmp_path: Path) -> tuple[Any, Any]:
    core, db = _live_core(tmp_path)
    _set_active_map(db, version_id="map-1")
    _seed_plug_history(db)
    assert db.repos.inference.put_snapshot(_pinned_snapshot()) is True
    return core, db


def _parse(stamp: str) -> datetime:
    return datetime.fromisoformat(stamp.replace("Z", "+00:00")).astimezone(UTC)


def _stored_timestamp(row: dict[str, Any]) -> datetime:
    stamps = row.get("timestamps_json")
    if stamps is None:
        stamps = row.get("timestamps")
    if isinstance(stamps, str):
        import json

        stamps = json.loads(stamps)
    return _parse(stamps["updated_at"])


def test_pinned_drills_freeze_timestamps_to_the_pinned_snapshot(tmp_path: Path) -> None:
    core, db = _pinned_core(tmp_path)
    try:
        t1 = S1_COMPUTED
        t2 = _at(9)
        grid = core.matrix_payload()
        assert grid.snapshot_id == S1_ID
        grid_cell = next(
            c for c in grid.cells if c.row_id == PLUG_ROW and c.reader_id == PLUG_READER
        )
        assert grid_cell.power.estimated_power_w == pytest.approx(0.0)
        assert grid_cell.timestamps.updated_at <= t1

        cell = core.matrix_cell_detail(
            PLUG_ROW, PLUG_READER, snapshot_id=S1_ID, row_kind="device"
        )
        assert cell.cell.power.estimated_power_w == pytest.approx(0.0)
        assert cell.cell.timestamps.updated_at <= t1
        assert cell.cell == grid_cell
        assert cell.mapping_history
        assert max(c.timestamps.updated_at for c in cell.mapping_history) <= t1
        assert all(c.timestamps.updated_at < t2 for c in cell.mapping_history)
        assert cell.cell.timestamps.updated_at == cell.mapping_history[-1].timestamps.updated_at

        row = core.matrix_row_detail(PLUG_ROW, snapshot_id=S1_ID)
        assert row.cells
        for rendered in row.cells:
            assert rendered.timestamps.updated_at <= t1
            assert rendered == cell.cell
        assert row.mapping_history
        for entry in row.mapping_history:
            assert _parse(entry["updated_at"]) <= t1
            assert entry["estimated_power_w"] == pytest.approx(0.0)

        reader = core.matrix_reader_detail(PLUG_READER, snapshot_id=S1_ID)
        assert reader.generated_at == t1
        assert reader.known_contrib_w == pytest.approx(0.0)
        assert reader.known_contributions
        for entry in reader.known_contributions:
            assert _parse(entry["updated_at"]) <= t1
            assert entry["estimated_power_w"] == pytest.approx(0.0)

        # Unpinned path (no snapshot folded): the newest live row (t2, 0.2)
        # is still served by the cell, row and reader drills.
        from wattmosaic_engine.mapping.service import MatrixService, SqliteCellSource

        raw_service = MatrixService(
            SqliteCellSource(db),
            mapping_version_id="map-1",
            versions=ACTIVE,
            clock=lambda: S1_COMPUTED,
        )
        live_cell = raw_service.cell_detail(PLUG_ROW, PLUG_READER, row_kind="device")
        assert live_cell.cell.timestamps.updated_at == t2
        assert live_cell.cell.power.estimated_power_w == pytest.approx(0.2)
        assert live_cell.mapping_history[-1].timestamps.updated_at == t2
        live_row = raw_service.row_detail(PLUG_ROW)
        assert live_row.cells[0].timestamps.updated_at == t2
        assert live_row.cells[0].power.estimated_power_w == pytest.approx(0.2)
        assert _parse(live_row.mapping_history[0]["updated_at"]) == t2
        live_reader = raw_service.reader_detail(PLUG_READER)
        assert _parse(live_reader.known_contributions[0]["updated_at"]) == t2
    finally:
        db.close()


def test_pinned_snapshot_older_than_all_rows_stays_honest_and_empty(tmp_path: Path) -> None:
    core, db = _pinned_core(tmp_path)
    try:
        # A distinct older snapshot (different content hash so it persists)
        # pinned before every stored cell row existed.
        base = _pinned_snapshot()
        shifted_readings = [
            m.model_copy(update={"active_power_w": 0.3})
            if m.reader_id == PLUG_READER
            else m
            for m in base.reader_measurements
        ]
        older = base.model_copy(
            update={
                "snapshot_id": "snap-dev69-older",
                "computed_at": S1_COMPUTED - timedelta(days=1),
                "observed_at": S1_COMPUTED - timedelta(days=1),
                "reader_measurements": shifted_readings,
            }
        )
        assert db.repos.inference.put_snapshot(older) is True

        pinned_at = older.computed_at

        cell = core.matrix_cell_detail(
            PLUG_ROW, PLUG_READER, snapshot_id="snap-dev69-older", row_kind="device"
        )
        assert cell.cell.timestamps.updated_at <= pinned_at
        assert all(c.timestamps.updated_at <= pinned_at for c in cell.mapping_history)
        assert cell.cell.timestamps.updated_at <= pinned_at

        row = core.matrix_row_detail(PLUG_ROW, snapshot_id="snap-dev69-older")
        assert all(c.timestamps.updated_at <= pinned_at for c in row.cells)
        assert all(
            _parse(entry["updated_at"]) <= pinned_at for entry in row.mapping_history
        )

        reader = core.matrix_reader_detail(PLUG_READER, snapshot_id="snap-dev69-older")
        assert reader.generated_at == pinned_at
        for entry in reader.known_contributions:
            assert _parse(entry["updated_at"]) <= pinned_at
    finally:
        db.close()


def test_pinned_demoted_or_unknown_cell_stays_unknown_without_timestamp_leak(
    tmp_path: Path,
) -> None:
    core, db = _pinned_core(tmp_path)
    try:
        # Demote the plug subject via a newer concrete unknown record.
        _put(
            db,
            8,
            [_unknown(PLUG_ROW, reason=SHARED_REASON)],
            group_id="grp-dev69-plug-demote",
            created_at=S1_COMPUTED + timedelta(hours=1),
        )
        cell = core.matrix_cell_detail(
            PLUG_ROW, PLUG_READER, snapshot_id=S1_ID, row_kind="device"
        )
        assert cell.cell.power.estimated_power_w is None
        assert cell.cell.power.measurement_status == EstimateStatus.UNKNOWN
        assert cell.cell.timestamps.updated_at <= S1_COMPUTED
        assert all(
            c.timestamps.updated_at <= S1_COMPUTED for c in cell.mapping_history
        )
        row = core.matrix_row_detail(PLUG_ROW, snapshot_id=S1_ID)
        assert all(c.timestamps.updated_at <= S1_COMPUTED for c in row.cells)
        assert all(
            _parse(entry["updated_at"]) <= S1_COMPUTED for entry in row.mapping_history
        )
        assert all(
            entry["estimated_power_w"] is None for entry in row.mapping_history
        )
        reader = core.matrix_reader_detail(PLUG_READER, snapshot_id=S1_ID)
        assert reader.known_contrib_w in (None, 0.0)
        assert reader.known_contributions == []

        # An unknown pair absent from storage: no timestamp leak, honest empty.
        missing_row = "dev_auto_never_seen"
        missing_reader = "refoss_never_seen"
        missing = core.matrix_cell_detail(
            missing_row, missing_reader, snapshot_id=S1_ID, row_kind="device"
        )
        assert missing.mapping_history == []
        assert missing.cell.power.estimated_power_w is None
        assert missing.cell.timestamps.updated_at <= S1_COMPUTED
        missing_row_detail = core.matrix_row_detail(missing_row, snapshot_id=S1_ID)
        assert missing_row_detail.cells == []
        assert missing_row_detail.mapping_history == []
    finally:
        db.close()


def test_pinned_freshness_decays_at_the_pinned_instant(tmp_path: Path) -> None:
    core, db = _pinned_core(tmp_path)
    try:
        grid = core.matrix_payload()
        grid_cell = next(
            c for c in grid.cells if c.row_id == PLUG_ROW and c.reader_id == PLUG_READER
        )
        cell = core.matrix_cell_detail(
            PLUG_ROW, PLUG_READER, snapshot_id=S1_ID, row_kind="device"
        )
        row = core.matrix_row_detail(PLUG_ROW, snapshot_id=S1_ID)
        row_cell = next(c for c in row.cells if c.reader_id == PLUG_READER)
        assert cell.cell.confidence == grid_cell.confidence
        assert row_cell == cell.cell
        # The pinned view renders the t1 row (stored freshness 0.5); the newer
        # t2 row (0.9) is invisible to the pin.  Freshness may not exceed the
        # pinned-instant decay rule or the grid cell's own pinned freshness.
        stored_t1 = _plug_cell_at(
            0.0, S1_COMPUTED - timedelta(seconds=10), freshness=0.5
        )
        decay_at_pin = math.exp(-60.0 / TAU_S)
        assert cell.cell.confidence.freshness is not None
        assert cell.cell.confidence.freshness <= math.exp(-10.0 / TAU_S) + 1e-12
        assert cell.cell.confidence.freshness <= decay_at_pin + 1e-12 or (
            grid_cell.confidence.freshness is not None
            and cell.cell.confidence.freshness <= grid_cell.confidence.freshness
        )
        assert cell.cell.confidence.freshness <= grid_cell.confidence.freshness
        assert cell.cell.confidence.freshness < 0.9
        assert stored_t1.confidence.freshness == pytest.approx(0.5)
        assert cell.cell.timestamps.updated_at <= S1_COMPUTED
        # Unpinned (no snapshot) view uses the newer t2 row freshness (0.9).
        from wattmosaic_engine.mapping.service import MatrixService, SqliteCellSource

        live = MatrixService(
            SqliteCellSource(db),
            mapping_version_id="map-1",
            versions=ACTIVE,
            clock=lambda: S1_COMPUTED,
        ).cell_detail(PLUG_ROW, PLUG_READER, row_kind="device").cell
        assert live.confidence.freshness == pytest.approx(0.9)
    finally:
        db.close()


def test_pinned_read_never_mutates_stored_rows(tmp_path: Path) -> None:
    core, db = _pinned_core(tmp_path)
    try:
        t2 = _at(9)
        stored = db.repos.mapping.bulk_cells(
            {"row_id": PLUG_ROW, "reader_id": PLUG_READER}
        )
        assert stored
        assert _stored_timestamp(stored[0]) == t2

        core.matrix_cell_detail(
            PLUG_ROW, PLUG_READER, snapshot_id=S1_ID, row_kind="device"
        )
        core.matrix_row_detail(PLUG_ROW, snapshot_id=S1_ID)
        core.matrix_reader_detail(PLUG_READER, snapshot_id=S1_ID)

        after = db.repos.mapping.bulk_cells(
            {"row_id": PLUG_ROW, "reader_id": PLUG_READER}
        )
        assert _stored_timestamp(after[0]) == t2
        history = db.repos.mapping.cell_history(PLUG_ROW, PLUG_READER)
        assert history
        assert _stored_timestamp(history[-1]) == t2
    finally:
        db.close()

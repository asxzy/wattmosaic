"""dev.53: synthesized cell honesty — real age/freshness and retired-cell detail.

Two dev.52 findings:

1. A synthesized matrix cell (a confirmed numeric estimate with no stored
   current cell) was stamped with the snapshot instant and copied the stored
   estimate confidence verbatim.  The live humidifier estimate was 36 h old
   (updated 2026-12-28T22:03:06Z) yet the grid and cell drill showed it as a
   39 s-old cell with ``confidence.freshness == 0.9897``.  The synthesized
   cell must carry the estimate's own timestamp and a freshness derived from
   its real age against the snapshot instant; a fresh estimate stays fresh.
   The stale watts stay visible and are counted in the reader's known
   contributions / reconciliation (known > measured keeps an honest null
   residual, never a fabricated 0), matching the published snapshot.

2. ``GET /matrix/cells/{row}/{reader}`` returned the newest stored history row
   (the retired humidifier cell) as the current ``cell`` instead of the same
   read-time synthesized cell the grid/row/reader drills show, and reported
   thousands of historical status transitions as current contradictions.  In
   the current view a RETIRED stored history row is not a current cell: the
   detail synthesizes the read-time cell (equal to the grid cell), keeps the
   raw history, and does not list stored history transitions as current
   contradictions.
"""

from __future__ import annotations

import math
from datetime import timedelta
from typing import Any

import pytest
from wattmosaic_engine.contracts import (
    CellEvents,
    CellMapping,
    CellPower,
    CellProvenance,
    CellTimestamps,
    CellVisual,
    ConfidenceVectorV3,
    EstimateStatus,
    IdentifiabilityStatus,
    MappingCell,
    MappingStatus,
    Observability,
    ReconciliationV3,
)
from wattmosaic_engine.mapping.service import MatrixService

from tests.unit.test_matrix_numeric_dev46 import (
    ACTIVE,
    NOW,
    OLD,
    _Source,
    _cell,
    _estimate,
    _snapshot,
)

HUMIDIFIER = "dev_auto_main_floor_humidifier_running"
HUMIDIFIER_READER = "refoss_sub_panel_main_floor_humidifier"
OTHER_READER = "refoss_main_panel_lights_ct1"
OTHER_DEVICE = "dev_auto_other_lights"
HUMIDIFIER_W = 116.67149999999992
OTHER_W = 80.93153257852441
TAU_S = 300.0


def _humidifier_estimate(*, updated_at: Any, confidence: ConfidenceVectorV3) -> Any:
    est = _estimate(HUMIDIFIER, HUMIDIFIER_W, reader=HUMIDIFIER_READER, versions=OLD)
    return est.model_copy(update={"updated_at": updated_at, "confidence": confidence})


def _snapshot_with(
    estimates: list[Any],
    *,
    readings: dict[str, float] | None = None,
) -> Any:
    snap = _snapshot(
        estimates,
        readings=readings or {HUMIDIFIER_READER: 4.297},
        snapshot_id="snap-dev53",
        computed_at=NOW,
    )
    identified = sum(
        float(e.point_w)
        for e in estimates
        if getattr(e, "point_w", None) is not None
    )
    snap.reconciliation = ReconciliationV3(
        main_w=1379.448,
        identified_w=identified,
        group_w=0.0,
        unknown_w=None,
        residual_w=1379.448 - identified,
    )
    return snap


class _HistorySource(_Source):
    """Current sparse view separate from the append-only history rows."""

    def __init__(self, current: list[MappingCell], history: list[MappingCell]) -> None:
        super().__init__(current)
        self._history = list(history)

    def history(
        self, row_id: str, reader_id: str, row_kind: str | None = None
    ) -> list[MappingCell]:
        return [
            c
            for c in self._history
            if c.row_id == row_id
            and c.reader_id == reader_id
            and (row_kind is None or str(c.row_kind) == row_kind)
        ]


def test_fresh_synthesized_cell_timestamps_and_freshness_follow_the_estimate() -> None:
    estimate_at = NOW - timedelta(seconds=60)
    estimate = _humidifier_estimate(
        updated_at=estimate_at,
        confidence=ConfidenceVectorV3(
            measurement_quality=0.98,
            topology_consistency=0.3,
            identifiability=1.0,
            freshness=0.9897,
        ),
    )
    snapshot = _snapshot_with([estimate])
    service = MatrixService(_Source([]), versions=ACTIVE, clock=lambda: NOW)
    payload = service.payload(snapshot=snapshot)
    cell = next(
        c
        for c in payload.cells
        if c.row_id == HUMIDIFIER and c.reader_id == HUMIDIFIER_READER
    )
    # The synthesized cell carries the estimate's own observation instant, not
    # the snapshot computed_at.
    assert cell.timestamps.updated_at == estimate_at
    assert cell.timestamps.first_observed_at == estimate_at
    assert cell.timestamps.last_observed_at == estimate_at
    # Freshness is the real age decay (60 s old -> exp(-60/300)).
    assert cell.confidence.freshness == pytest.approx(math.exp(-60.0 / TAU_S))
    # The other published confidence components are preserved.
    assert cell.confidence.measurement_quality == pytest.approx(0.98)
    assert cell.confidence.topology_consistency == pytest.approx(0.3)
    assert cell.confidence.identifiability == pytest.approx(1.0)
    # The synthesized mapping stays provisional/inferred.
    assert cell.mapping.mapping_status == MappingStatus.PROVISIONAL
    assert cell.mapping.observability == Observability.INFERRED
    assert cell.visual == CellVisual.PROVISIONAL
    # Fresh estimate still counts as a reader known contribution.
    reader = payload.reader_totals[HUMIDIFIER_READER]
    assert reader.measured_w == pytest.approx(4.297)
    assert reader.known_contrib_w == pytest.approx(HUMIDIFIER_W)


def test_old_stored_estimate_is_not_fresh_and_reader_contribution_stays_honest() -> None:
    # Live shape: estimate stored 36 h before the snapshot instant.
    stored_at = NOW - timedelta(hours=36)
    estimate = _humidifier_estimate(
        updated_at=stored_at,
        confidence=ConfidenceVectorV3(
            measurement_quality=0.98,
            topology_consistency=0.3,
            identifiability=1.0,
            freshness=0.9897,
        ),
    )
    snapshot = _snapshot_with([estimate])
    service = MatrixService(_Source([]), versions=ACTIVE, clock=lambda: NOW)
    payload = service.payload(snapshot=snapshot)
    cell = next(
        c
        for c in payload.cells
        if c.row_id == HUMIDIFIER and c.reader_id == HUMIDIFIER_READER
    )
    # Real age: the cell is stamped with the stored estimate's own timestamp.
    assert cell.timestamps.updated_at == stored_at
    assert cell.timestamps.last_observed_at == stored_at
    assert (NOW - cell.timestamps.updated_at) == timedelta(hours=36)
    # Not fresh: freshness decays with the real age, never the stale 0.9897.
    assert cell.confidence.freshness is not None
    assert cell.confidence.freshness < 1e-6
    assert cell.confidence.freshness == pytest.approx(math.exp(-(36 * 3600) / TAU_S))
    assert cell.confidence.freshness != pytest.approx(0.9897)
    # Stale watts stay visible and counted honestly against the snapshot.
    assert cell.power.estimated_power_w == pytest.approx(HUMIDIFIER_W)
    reader = payload.reader_totals[HUMIDIFIER_READER]
    assert reader.measured_w == pytest.approx(4.297)
    assert reader.known_contrib_w == pytest.approx(HUMIDIFIER_W)
    assert reader.residual_w is None  # measured < known: honest null, never 0
    assert payload.physical_total.identified_w == pytest.approx(
        snapshot.reconciliation.identified_w
    )

    # Cell drill agrees with the grid cell (same estimate age/freshness).
    detail = service.cell_detail(HUMIDIFIER, HUMIDIFIER_READER, snapshot=snapshot)
    assert detail.cell == cell
    assert detail.cell.timestamps.updated_at == stored_at
    assert detail.cell.confidence.freshness == pytest.approx(
        math.exp(-(36 * 3600) / TAU_S)
    )


def _history_rows() -> list[MappingCell]:
    rows = [
        _cell(
            HUMIDIFIER,
            HUMIDIFIER_READER,
            power_w=HUMIDIFIER_W,
            mapping_status=MappingStatus.PROVISIONAL,
            observability=Observability.INFERRED,
            visual=CellVisual.PROVISIONAL,
            versions=ACTIVE,
        )
        for _ in range(49)
    ]
    retired = _cell(
        HUMIDIFIER,
        HUMIDIFIER_READER,
        power_w=HUMIDIFIER_W,
        mapping_status=MappingStatus.RETIRED,
        observability=Observability.INFERRED,
        visual=CellVisual.RETIRED,
        versions=ACTIVE,
    ).model_copy(
        update={
            "event_association": CellEvents(
                matched_event_count=13, confirmed_match_count=1
            ),
            "confidence": ConfidenceVectorV3(event_association=0.2),
        }
    )
    rows.append(retired)
    return rows


def test_cell_detail_current_cell_equals_grid_cell_for_retired_history_pair() -> None:
    current = [_cell(OTHER_DEVICE, OTHER_READER, power_w=OTHER_W, versions=ACTIVE)]
    history = _history_rows()
    source = _HistorySource(current, history)
    snapshot = _snapshot_with(
        [
            _estimate(
                HUMIDIFIER, HUMIDIFIER_W, reader=HUMIDIFIER_READER, versions=ACTIVE
            )
        ],
        readings={HUMIDIFIER_READER: 4.297, OTHER_READER: 59.155},
    )
    service = MatrixService(source, versions=ACTIVE, clock=lambda: NOW)
    grid = service.payload(snapshot=snapshot)
    grid_cell = next(
        c
        for c in grid.cells
        if c.row_id == HUMIDIFIER and c.reader_id == HUMIDIFIER_READER
    )
    detail = service.cell_detail(HUMIDIFIER, HUMIDIFIER_READER, snapshot=snapshot)

    # The current cell is the synthesized read-time cell, not the retired row.
    assert detail.cell == grid_cell
    assert detail.cell.mapping.mapping_status == MappingStatus.PROVISIONAL
    assert detail.cell.mapping.observability == Observability.INFERRED
    assert detail.cell.visual == CellVisual.PROVISIONAL
    assert detail.cell.mapping.mapping_status != MappingStatus.RETIRED
    # No stored event association leaks onto the synthesized current cell.
    assert detail.cell.event_association.matched_event_count == 0
    assert detail.event_groups == []

    # Raw history is untouched: the retired row is still the newest history row.
    assert len(detail.mapping_history) == 50
    assert detail.mapping_history_total == 50
    newest_history = detail.mapping_history[-1]
    assert newest_history.mapping.mapping_status == MappingStatus.RETIRED
    assert newest_history.power.estimated_power_w == pytest.approx(HUMIDIFIER_W)
    assert newest_history.event_association.matched_event_count == 13
    # Historical retired rows are not reported as current contradictions.
    assert detail.contradictions == []
    assert detail.contradictions_total == 0

    # Reader/row drills agree with the grid cell and totals.
    reader = service.reader_detail(HUMIDIFIER_READER, snapshot=snapshot)
    grid_reader = grid.reader_totals[HUMIDIFIER_READER]
    assert reader.measured_w == grid_reader.measured_w
    assert reader.known_contrib_w == grid_reader.known_contrib_w
    assert reader.residual_w == grid_reader.residual_w
    row = service.row_detail(HUMIDIFIER, snapshot=snapshot)
    row_cell = next(
        c
        for c in row.cells
        if c.row_id == HUMIDIFIER and c.reader_id == HUMIDIFIER_READER
    )
    assert row_cell == grid_cell


def test_retired_stored_history_without_estimate_is_not_a_current_cell() -> None:
    current = [_cell(OTHER_DEVICE, OTHER_READER, power_w=OTHER_W, versions=ACTIVE)]
    history = _history_rows()
    snapshot = _snapshot_with(
        [_estimate(OTHER_DEVICE, OTHER_W, reader=OTHER_READER, versions=ACTIVE)],
        readings={HUMIDIFIER_READER: 4.297, OTHER_READER: 59.155},
    )
    service = MatrixService(_HistorySource(current, history), versions=ACTIVE, clock=lambda: NOW)
    grid = service.payload(snapshot=snapshot)
    assert not any(
        c.row_id == HUMIDIFIER and c.reader_id == HUMIDIFIER_READER
        for c in grid.cells
    )
    detail = service.cell_detail(HUMIDIFIER, HUMIDIFIER_READER, snapshot=snapshot)
    # The retired stored row is history, not the current cell.
    assert detail.cell.mapping.mapping_status != MappingStatus.RETIRED
    assert detail.cell.visual != CellVisual.RETIRED
    assert detail.cell.power.estimated_power_w is None
    assert detail.mapping_history_total == 50
    assert detail.mapping_history[-1].mapping.mapping_status == MappingStatus.RETIRED
    assert detail.contradictions == []
    assert detail.contradictions_total == 0


def test_retired_cell_history_still_raw_without_snapshot() -> None:
    current = [_cell(OTHER_DEVICE, OTHER_READER, power_w=OTHER_W, versions=ACTIVE)]
    history = _history_rows()
    service = MatrixService(_HistorySource(current, history), versions=ACTIVE, clock=lambda: NOW)
    detail = service.cell_detail(HUMIDIFIER, HUMIDIFIER_READER)
    assert detail.cell.mapping.mapping_status == MappingStatus.RETIRED
    assert detail.cell.power.estimated_power_w == pytest.approx(HUMIDIFIER_W)
    assert detail.mapping_history_total == 50

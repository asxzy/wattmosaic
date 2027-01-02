"""dev.55 Chloe residual: per-reader detail ``known_contributions`` carry
``updated_at`` in the same 5-key shape as the matrix projection / grid totals.

Live dev.54 evidence: all 9 ``known_contributions`` entries in
``GET /matrix/readers/{id}`` omitted ``updated_at`` while the grid totals
(``reader_totals.<id>.known_contributions``) included it, so the reader drill
could not say when a stored contribution was last observed.
"""

from __future__ import annotations

from datetime import UTC, datetime

from wattmosaic_engine.contracts import EstimateStatus, VersionTriple
from wattmosaic_engine.mapping.projection import reader_totals_from_cells
from wattmosaic_engine.mapping.service import MatrixService

from tests.unit.test_humidifier_cell_consistency_dev52 import (
    HUMIDIFIER,
    HUMIDIFIER_READER,
    _live_snapshot,
    _service,
)
from tests.unit.test_matrix_numeric_dev46 import (
    ACTIVE,
    NOW,
    _cell,
    _snapshot,
    _Source,
)

HUMIDIFIER_W = 116.67149999999992
STAMPED = datetime(2026, 12, 28, 22, 3, 6, tzinfo=UTC)
OLD_MAP = VersionTriple(
    topology_version_id="topo-1778",
    mapping_version_id="map-77",
    model_set_id="mset-8bd7f0514944",
)
ENTRY_KEYS = {
    "row_kind",
    "row_id",
    "estimated_power_w",
    "measurement_status",
    "updated_at",
}


def test_reader_detail_contributions_carry_updated_at_matching_grid_totals() -> None:
    snapshot = _live_snapshot()
    for estimate in snapshot.device_estimates:
        if estimate.subject_id == HUMIDIFIER:
            estimate.updated_at = STAMPED
    service = _service()
    payload = service.payload(snapshot=snapshot)
    grid = payload.reader_totals[HUMIDIFIER_READER]
    detail = service.reader_detail(HUMIDIFIER_READER, snapshot=snapshot)
    assert len(detail.known_contributions) == 1
    entry = detail.known_contributions[0]
    assert set(entry) == ENTRY_KEYS
    assert entry == grid.known_contributions[0]
    assert entry["updated_at"] == "2026-12-28T22:03:06Z"
    assert entry["estimated_power_w"] == HUMIDIFIER_W
    assert entry["measurement_status"] == "estimated"
    assert detail.known_contrib_w == grid.known_contrib_w
    assert detail.residual_w is None


def test_reader_detail_updated_at_for_a_stored_cell_carries_the_cell_stamp() -> None:
    reader = "refoss_main_panel_lights_ct1"
    cell = _cell(
        "dev_measured_plug",
        reader,
        power_w=0.1,
        status=EstimateStatus.MEASURED,
        versions=ACTIVE,
    )
    at = datetime(2026, 12, 30, 18, 7, 2, 752626, tzinfo=UTC)
    cell = cell.model_copy(
        update={
            "timestamps": cell.timestamps.model_copy(
                update={
                    "first_observed_at": at,
                    "last_observed_at": at,
                    "updated_at": at,
                }
            )
        }
    )
    # Dev.68: a measured-only reader's reading is the single truth for its
    # measured load (no column/cell split), so the live reading agrees with
    # the stored measured cell; this pin is about the stored cell's updated_at
    # stamp surviving onto the contribution, not about a stale reading.
    # Dev.69 item 459: a cell stamped after the pinned snapshot is clamped to
    # the pin by design, so pin the snapshot at the cell's own instant.
    snapshot = _snapshot([], readings={reader: 0.1}, computed_at=at)
    service = MatrixService(_Source([cell]), versions=ACTIVE, clock=lambda: NOW)
    detail = service.reader_detail(reader, snapshot=snapshot)
    assert detail.known_contributions == [
        {
            "row_kind": "device",
            "row_id": "dev_measured_plug",
            "estimated_power_w": 0.1,
            "measurement_status": "measured",
            "updated_at": "2026-12-30T18:07:02.752626Z",
        }
    ]
    grid = reader_totals_from_cells([cell], None)[reader]
    assert grid.known_contributions == detail.known_contributions


def test_reader_detail_entries_match_grid_totals_for_a_humidifier_estimate() -> None:
    snapshot = _live_snapshot()
    detail = _service().reader_detail(HUMIDIFIER_READER, snapshot=snapshot)
    entry = detail.known_contributions[0]
    assert set(entry) == ENTRY_KEYS
    assert entry["row_id"] == HUMIDIFIER
    assert entry["updated_at"] is not None
    # The live estimate is stamped at NOW by the fixture; the grid agrees.
    grid = _service().payload(snapshot=snapshot).reader_totals[HUMIDIFIER_READER]
    assert grid.known_contributions == detail.known_contributions
    assert grid.known_contributions_estimated is True

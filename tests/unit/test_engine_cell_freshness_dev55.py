"""dev.55: stale stored matrix cells must not serve unaged freshness.

Live dev.54 evidence: 20 of 47 matrix cells are older-version / stale stored
rows (map-19/29/30/78, updated 137-188 h before the matrix ``generated_at``)
yet served their stored ``confidence.freshness`` 0.775-0.9986.  The read
layer must decay any current-view cell's freshness against its own
``timestamps.updated_at`` and the matrix ``generated_at`` using
``exp(-age_s / 300.0)`` capped by the stored value, never rewriting stored
rows; historical ``at=`` views stay raw.  Active fresh cells keep their real
age; absent freshness/timestamps stay absent (None / unchanged).
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta

import pytest
from wattmosaic_engine.contracts import (
    CellVisual,
    EstimateStatus,
    MappingStatus,
    Observability,
    VersionTriple,
)
from wattmosaic_engine.mapping.service import MatrixFilters, MatrixService

from tests.unit.test_matrix_numeric_dev46 import (
    ACTIVE,
    NOW,
    _cell,
    _estimate,
    _snapshot,
    _Source,
)

OLD_MAP = VersionTriple(
    topology_version_id="topo-1780",
    mapping_version_id="map-19",
    model_set_id="mset-8bd7f0514944",
)
TAU_S = 300.0
STORED = 0.9986


def _aged_cell(
    *,
    updated_at: datetime,
    freshness: float | None = STORED,
    versions: VersionTriple = ACTIVE,
    reader: str = "refoss_main_panel_lights_ct1",
    row: str = "dev_old_version_lights",
    power_w: float | None = 40.0,
    status: EstimateStatus = EstimateStatus.ESTIMATED,
):
    cell = _cell(
        row,
        reader,
        power_w=power_w,
        versions=versions,
        status=status,
        mapping_status=MappingStatus.CONFIRMED,
        observability=Observability.INFERRED,
        visual=CellVisual.CONFIRMED_INFERRED,
    )
    confidence = cell.confidence.model_copy(update={"freshness": freshness})
    timestamps = cell.timestamps.model_copy(
        update={
            "first_observed_at": updated_at,
            "last_observed_at": updated_at,
            "updated_at": updated_at,
        }
    )
    return cell.model_copy(update={"confidence": confidence, "timestamps": timestamps})


def test_older_version_cell_freshness_decays_against_matrix_generated_at() -> None:
    old_at = NOW - timedelta(hours=150)
    stored = _aged_cell(updated_at=old_at, versions=OLD_MAP)
    service = MatrixService(_Source([stored]), versions=ACTIVE, clock=lambda: NOW)
    payload = service.payload()
    cell = next(c for c in payload.cells if c.row_id == stored.row_id)
    assert payload.generated_at == NOW
    expected = math.exp(-(150 * 3600) / TAU_S)
    assert expected < 1e-100
    # Stored freshness is not served as current.
    assert cell.confidence.freshness == pytest.approx(expected)
    assert cell.confidence.freshness != pytest.approx(STORED)
    # The stored cell object/row is never mutated.
    assert stored.confidence.freshness == pytest.approx(STORED)
    # Other confidence components / watts stay intact.
    assert cell.confidence.measurement_quality == stored.confidence.measurement_quality
    assert cell.power.estimated_power_w == stored.power.estimated_power_w
    assert cell.timestamps.updated_at == old_at


def test_active_fresh_cell_keeps_its_real_age_freshness() -> None:
    recent = _aged_cell(
        updated_at=NOW - timedelta(seconds=30),
        freshness=0.99,
        row="dev_fresh_lights",
    )
    service = MatrixService(_Source([recent]), versions=ACTIVE, clock=lambda: NOW)
    cell = service.payload().cells[0]
    assert cell.confidence.freshness == pytest.approx(math.exp(-30.0 / TAU_S))
    assert cell.confidence.freshness < 0.99


def test_fresh_cell_never_increases_a_lower_stored_freshness() -> None:
    recent = _aged_cell(
        updated_at=NOW - timedelta(seconds=30),
        freshness=0.1,
        row="dev_low_stored",
    )
    service = MatrixService(_Source([recent]), versions=ACTIVE, clock=lambda: NOW)
    cell = service.payload().cells[0]
    assert cell.confidence.freshness == pytest.approx(0.1)


def test_cell_with_absent_freshness_stays_none_even_when_old() -> None:
    old_no_fresh = _aged_cell(
        updated_at=NOW - timedelta(hours=150),
        freshness=None,
        row="dev_no_freshness",
    )
    service = MatrixService(_Source([old_no_fresh]), versions=ACTIVE, clock=lambda: NOW)
    cell = service.payload().cells[0]
    assert cell.confidence.freshness is None
    assert cell.timestamps.updated_at == NOW - timedelta(hours=150)


def test_cell_with_absent_timestamps_is_left_untouched() -> None:
    # A duck cell double with no usable timestamp cannot be aged: the helper
    # returns it unchanged and never fabricates a freshness.
    from types import SimpleNamespace

    from wattmosaic_engine.mapping.service import _decay_cell_freshness

    confidence = SimpleNamespace(freshness=0.9)
    duck = SimpleNamespace(confidence=confidence, timestamps=None)
    assert _decay_cell_freshness(duck, NOW) is duck

    no_updated = SimpleNamespace(
        confidence=SimpleNamespace(freshness=0.9),
        timestamps=SimpleNamespace(
            first_observed_at=None,
            last_observed_at=None,
            last_validated_at=None,
            updated_at=None,
        ),
    )
    assert _decay_cell_freshness(no_updated, NOW) is no_updated


def test_historical_at_view_stays_raw_stored_freshness() -> None:
    old_at = NOW - timedelta(hours=150)
    stored = _aged_cell(updated_at=old_at, versions=OLD_MAP)
    service = MatrixService(_Source([stored]), versions=ACTIVE, clock=lambda: NOW)
    payload = service.payload(MatrixFilters(at=NOW))
    cell = next(c for c in payload.cells if c.row_id == stored.row_id)
    assert cell.confidence.freshness == pytest.approx(STORED)


def test_current_view_decay_applies_to_cell_reader_and_row_drills() -> None:
    old_at = NOW - timedelta(hours=150)
    stored = _aged_cell(updated_at=old_at, versions=OLD_MAP)
    snapshot = _snapshot(
        [],
        readings={stored.reader_id: 59.155},
        snapshot_id="snap-dev55-old",
        computed_at=NOW,
    )
    service = MatrixService(_Source([stored]), versions=ACTIVE, clock=lambda: NOW)

    # Dev.60 F1: the older-version cell is neutralised to a non-numeric UNKNOWN
    # cell, so the current view publishes no freshness for it (decay cannot be
    # observed on a cell that publishes no confidence at all).  Stored rows and
    # history stay raw with the aged stored freshness.
    grid = service.payload(snapshot=snapshot)
    grid_cell = next(c for c in grid.cells if c.row_id == stored.row_id)
    assert grid_cell.power.estimated_power_w is None
    assert str(grid_cell.power.measurement_status) == "unknown"
    assert grid_cell.confidence.freshness is None

    detail = service.cell_detail(stored.row_id, stored.reader_id, snapshot=snapshot)
    assert detail.cell.confidence.freshness is None
    assert detail.confidence_components == detail.cell.confidence
    # History slices stay raw stored evidence.
    assert detail.mapping_history[-1].confidence.freshness == pytest.approx(STORED)

    reader = service.reader_detail(stored.reader_id, snapshot=snapshot)
    # The neutralised cell publishes no numeric contribution, so the reader
    # drill lists no known contribution for it.
    assert reader.known_contributions == []

    row = service.row_detail(stored.row_id, snapshot=snapshot)
    assert row.cells[0].confidence.freshness is None


def test_fresh_direct_measured_cell_is_not_over_decayed() -> None:
    """A freshly measured plug keeps its own fresh reading, not estimate age."""
    reader = "plug_fresh_measured"
    subject = "dev_auto_fresh_plug"
    cell = _cell(
        subject,
        reader,
        power_w=0.1,
        status=EstimateStatus.MEASURED,
        versions=ACTIVE,
        mapping_status=MappingStatus.CONFIRMED,
        observability=Observability.DIRECT,
        visual=CellVisual.DIRECTLY_MEASURED,
    )
    # Stored freshness is fresh (0.999) while even a slightly older updated_at
    # must not decay a genuinely live direct reading.
    confidence = cell.confidence.model_copy(update={"freshness": 0.99897})
    timestamps = cell.timestamps.model_copy(
        update={
            "first_observed_at": NOW - timedelta(hours=1),
            "last_observed_at": NOW - timedelta(seconds=248),
            "updated_at": NOW - timedelta(seconds=248),
        }
    )
    cell = cell.model_copy(update={"confidence": confidence, "timestamps": timestamps})
    snapshot = _snapshot(
        [_estimate(subject, 0.1, reader=reader, status=EstimateStatus.MEASURED)],
        readings={reader: 0.1},
        snapshot_id="snap-dev55-plug",
        computed_at=NOW,
    )
    service = MatrixService(_Source([cell]), versions=ACTIVE, clock=lambda: NOW)
    payload = service.payload(snapshot=snapshot)
    served = next(c for c in payload.cells if c.row_id == subject)
    assert served.confidence.freshness == pytest.approx(0.99897)
    assert served.confidence.freshness > 0.99

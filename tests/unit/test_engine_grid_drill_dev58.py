"""dev.58 engine grid vs drill consistency, and numeric estimated cell freshness.

Failing-first regressions for two live dev.55 findings:

A. ``/matrix`` captured snapshot S1, but a reader/row/cell drill requested a
   moment later folded a newer snapshot S2, so 29/45 reader columns disagreed
   with their drills (both measured watts and residuals, including the plug
   case where the grid reported null residual while the drill reported 0.0 W)
   and ``generated_at`` differed.  A frozen current-view identity
   (``MatrixPayload.snapshot_id``, additive) lets the panel request the exact
   snapshot the grid rendered; unknown/absent ids fall back to current.
   The negative-residual note's measured-contribution branch must be dated
   like the estimated branch.

B. A numeric estimated cell overlaid onto a stored/non-numeric cell served
   ``confidence.freshness`` None (6 of 7 numeric estimated cells live, including
   the basement bathroom toilet pot lights).  Overlay must carry the estimate's
   own freshness decayed by its real age against the snapshot instant, never
   increased, and never double-decaying synthesized cells.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from wattmosaic_engine.contracts import (
    CellVisual,
    ConfidenceVectorV3,
    EstimateStatus,
    IdentifiabilityStatus,
    MappingStatus,
    MatrixPayload,
    Observability,
)

from tests.unit.test_matrix_numeric_dev46 import (
    ACTIVE,
    NOW,
    _cell,
    _estimate,
    _snapshot,
    _Source,
)

# Live dev.55 shape (UTC).
S1_COMPUTED = datetime(2026, 12, 31, 4, 47, 40, 447813, tzinfo=UTC)
S1_OBSERVED = datetime(2026, 12, 31, 4, 47, 40, 376202, tzinfo=UTC)
S2_COMPUTED = S1_COMPUTED + timedelta(seconds=10)
S1_ID = "snap-25df8f6f413dd2db"
S2_ID = "snap-dev58-newer"

TOILET_ROW = "dev_auto_basement_bathroom_basement_bathroom_toilet_pot_lights"
LIGHTS_READER = "refoss_main_panel_lights_ct1"
PLUG_READER = "plug_2b1a8126a74b6d8e4baab1d4ac93c8bf"
MAIN_READER = "refoss_main_panel_l1"
TOILET_EST_UPDATED = datetime(2026, 12, 29, 12, 23, 30, 440676, tzinfo=UTC)
TOILET_EST_FRESHNESS = 2.7513659526413256e-211
TAU_S = 300.0


class _Facade:
    """Minimal facade exposing MappingApiMixin over a mutable published snapshot."""

    from wattmosaic_engine.core.mapping_api import MappingApiMixin

    def __init__(self, cells: list[Any], *, clock: Any = None) -> None:
        self.source = _Source(cells)
        self.versions = ACTIVE
        self._clock = clock or (lambda: S1_COMPUTED)
        self._clock_fn = self._clock
        self._snapshot: Any = None
        self._history: dict[str, Any] = {}
        self._stored_by_id: dict[str, Any] = {}

    def _matrix_service(self, *, columns: Any = None, rows: Any = None) -> Any:
        from wattmosaic_engine.mapping.service import MatrixService

        return MatrixService(self.source, versions=self.versions, clock=self._clock_fn)

    def _matrix_versions(self) -> dict[str, Any]:
        return {
            "topology_version_id": self.versions.topology_version_id,
            "mapping_version_id": self.versions.mapping_version_id,
            "model_set_id": self.versions.model_set_id,
        }

    def _matrix_version_id(self) -> str:
        return self.versions.mapping_version_id

    def _v3_snapshot(self) -> Any:
        return self._snapshot

    def _snapshot_by_id(self, snapshot_id: str) -> Any:
        return self._stored_by_id.get(snapshot_id)

    def _root_readers(self, versions: Any) -> tuple[str, ...]:
        return (MAIN_READER,)


class _MappingFacade(_Facade, _Facade.MappingApiMixin):
    pass


def _toilet_estimate(*, freshness: float | None, updated_at: datetime) -> Any:
    est = _estimate(
        TOILET_ROW,
        6.887500000000003,
        reader=LIGHTS_READER,
        versions=ACTIVE,
    )
    return est.model_copy(
        update={
            "updated_at": updated_at,
            "confidence": ConfidenceVectorV3(freshness=freshness),
        }
    )


FRESH_EST_UPDATED = S1_COMPUTED - timedelta(seconds=100)


def _toilet_stored_cell(*, freshness: float | None = None) -> Any:
    cell = _cell(
        TOILET_ROW,
        LIGHTS_READER,
        power_w=None,
        status=EstimateStatus.UNKNOWN,
        ident=IdentifiabilityStatus.INSUFFICIENT_EVIDENCE,
        mapping_status=MappingStatus.PROVISIONAL,
        observability=Observability.UNKNOWN,
        visual=CellVisual.PROVISIONAL,
        versions=ACTIVE,
    )
    conf = cell.confidence.model_copy(update={"freshness": freshness})
    stamps = cell.timestamps.model_copy(
        update={
            "first_observed_at": S1_OBSERVED - timedelta(hours=1),
            "last_observed_at": S1_OBSERVED - timedelta(seconds=100),
            "updated_at": S1_OBSERVED - timedelta(seconds=100),
        }
    )
    return cell.model_copy(update={"confidence": conf, "timestamps": stamps})


def _snapshot_pair() -> tuple[Any, Any]:
    est1 = _toilet_estimate(
        freshness=TOILET_EST_FRESHNESS, updated_at=TOILET_EST_UPDATED
    )
    est2 = _toilet_estimate(freshness=0.95, updated_at=S2_COMPUTED - timedelta(seconds=10))
    s1 = _snapshot(
        [est1],
        readings={LIGHTS_READER: 204.409, PLUG_READER: 0.0, MAIN_READER: 8469.978},
        snapshot_id=S1_ID,
        computed_at=S1_COMPUTED,
    )
    s2 = _snapshot(
        [est2],
        readings={LIGHTS_READER: 204.256, PLUG_READER: 0.1, MAIN_READER: 8422.507},
        snapshot_id=S2_ID,
        computed_at=S2_COMPUTED,
    )
    return s1, s2


# --------------------------------------------------------------------------- #
# A — frozen snapshot identity and grid/drill parity.
# --------------------------------------------------------------------------- #


def test_matrix_payload_carries_additive_snapshot_id() -> None:
    assert MatrixPayload.model_fields["snapshot_id"].default is None
    old = {
        "mapping_version_id": "map-1",
        "versions": ACTIVE.model_dump(mode="json"),
        "generated_at": NOW.isoformat(),
        "columns": [],
        "rows": [],
        "cells": [],
        "reader_totals": {},
        "physical_total": {},
    }
    payload = MatrixPayload.model_validate(old)
    assert payload.snapshot_id is None
    assert "snapshot_id" in payload.model_dump(mode="json")


def test_grid_snapshot_id_pins_reader_row_and_cell_drills_after_new_publish() -> None:
    s1, s2 = _snapshot_pair()
    plug_cell = _cell(
        "pd_from_ha_2b1a8126a74b6d8e4baab1d4ac93c8bf",
        PLUG_READER,
        power_w=0.1,
        status=EstimateStatus.MEASURED,
        versions=ACTIVE,
    )
    facade = _MappingFacade([_toilet_stored_cell(), plug_cell])
    facade._snapshot = s1
    facade._stored_by_id = {S1_ID: s1, S2_ID: s2}

    grid = facade.matrix_payload()
    assert grid.snapshot_id == S1_ID
    assert grid.generated_at == S1_COMPUTED
    grid_plug = grid.reader_totals[PLUG_READER]
    assert grid_plug.measured_w == pytest.approx(0.0)
    # dev.67 E1: a measured-only reader's known total is bounded by its own
    # live reading (stored measured cell 0.1 vs reading 0.0 -> known 0.0,
    # residual 0.0, never "known exceeds measured").
    assert grid_plug.known_contrib_w == pytest.approx(0.0)
    assert grid_plug.residual_w == pytest.approx(0.0)

    # S2 is published before the drills are requested.
    facade._snapshot = s2
    current = facade.matrix_payload()
    assert current.snapshot_id == S2_ID

    reader = facade.matrix_reader_detail(PLUG_READER, snapshot_id=S1_ID)
    assert reader.generated_at == grid.generated_at
    assert reader.versions == grid.versions
    for field in (
        "measured_w",
        "known_contrib_w",
        "residual_w",
        "unknown_w",
        "known_contributions",
    ):
        assert getattr(reader, field) == getattr(grid_plug, field), field

    row = facade.matrix_row_detail(TOILET_ROW, snapshot_id=S1_ID)
    assert row.generated_at == grid.generated_at
    assert row.versions == grid.versions
    grid_toilet = next(c for c in grid.cells if c.row_id == TOILET_ROW)
    drill_toilet = next(c for c in row.cells if c.row_id == TOILET_ROW)
    assert drill_toilet == grid_toilet

    cell = facade.matrix_cell_detail(TOILET_ROW, LIGHTS_READER, snapshot_id=S1_ID)
    assert cell.cell == grid_toilet

    # No snapshot_id follows the current publication; bogus ids fall back.
    reader_now = facade.matrix_reader_detail(PLUG_READER)
    assert reader_now.measured_w == pytest.approx(0.1)
    assert reader_now.residual_w == pytest.approx(0.0)
    reader_bogus = facade.matrix_reader_detail(PLUG_READER, snapshot_id="snap-bogus")
    assert reader_bogus.generated_at == current.generated_at
    assert reader_bogus.measured_w == reader_now.measured_w
    assert facade.matrix_row_detail(TOILET_ROW, snapshot_id="snap-bogus").generated_at == (
        current.generated_at
    )
    assert facade.matrix_cell_detail(
        TOILET_ROW, LIGHTS_READER, snapshot_id="snap-bogus"
    ).cell.power.estimated_power_w == pytest.approx(6.887500000000003)


def test_all_reader_totals_match_drills_under_the_grid_snapshot_id() -> None:
    s1, s2 = _snapshot_pair()
    readers = [LIGHTS_READER, PLUG_READER, MAIN_READER, "refoss_sub_panel_l1"]
    cells = [
        _toilet_stored_cell(),
        _cell(
            "pd_from_ha_2b1a8126a74b6d8e4baab1d4ac93c8bf",
            PLUG_READER,
            power_w=0.1,
            status=EstimateStatus.MEASURED,
            versions=ACTIVE,
        ),
    ]
    facade = _MappingFacade(cells)
    facade._snapshot = s1
    facade._stored_by_id = {S1_ID: s1, S2_ID: s2}
    grid = facade.matrix_payload()
    facade._snapshot = s2
    assert grid.snapshot_id == S1_ID

    for reader_id in readers:
        total = grid.reader_totals.get(reader_id)
        detail = facade.matrix_reader_detail(reader_id, snapshot_id=S1_ID)
        if total is None:
            assert detail.measured_w is None
            continue
        assert detail.generated_at == grid.generated_at
        assert detail.versions == grid.versions
        assert detail.measured_w == total.measured_w, reader_id
        assert detail.known_contrib_w == total.known_contrib_w, reader_id
        assert detail.residual_w == total.residual_w, reader_id
        assert detail.unknown_w == total.unknown_w, reader_id
        assert detail.known_contributions == total.known_contributions, reader_id


def test_grid_cells_equal_row_and_reader_drill_cells_under_snapshot_id() -> None:
    s1, s2 = _snapshot_pair()
    facade = _MappingFacade([_toilet_stored_cell()])
    facade._snapshot = s1
    facade._stored_by_id = {S1_ID: s1, S2_ID: s2}
    grid = facade.matrix_payload()
    facade._snapshot = s2

    reader = facade.matrix_reader_detail(LIGHTS_READER, snapshot_id=S1_ID)
    row = facade.matrix_row_detail(TOILET_ROW, snapshot_id=S1_ID)
    grid_toilet = next(c for c in grid.cells if c.row_id == TOILET_ROW)
    assert grid_toilet == next(c for c in row.cells if c.row_id == TOILET_ROW)
    # ReaderDetail does not carry its own cells; its contributions come from the
    # exact same rendered cells that the grid and row drill publish.
    assert reader.known_contrib_w == pytest.approx(6.887500000000003)
    assert facade.matrix_cell_detail(
        TOILET_ROW, LIGHTS_READER, snapshot_id=S1_ID
    ).cell == grid_toilet


# --------------------------------------------------------------------------- #
# B — decayed freshness on overlaid numeric estimated cells.
# --------------------------------------------------------------------------- #


def _expected_toilet_freshness() -> float:
    age_s = (S1_COMPUTED - TOILET_EST_UPDATED).total_seconds()
    return min(TOILET_EST_FRESHNESS, math.exp(-age_s / TAU_S))


def test_overlaid_estimated_cell_carries_decayed_estimate_freshness_everywhere() -> None:
    s1, _ = _snapshot_pair()
    facade = _MappingFacade([_toilet_stored_cell()])
    facade._snapshot = s1
    grid = facade.matrix_payload()
    expected = _expected_toilet_freshness()
    assert 0.0 < expected < 1e-100
    grid_cell = next(c for c in grid.cells if c.row_id == TOILET_ROW)
    assert grid_cell.power.estimated_power_w == pytest.approx(6.887500000000003)
    assert grid_cell.confidence.freshness == pytest.approx(expected, rel=1e-9)

    cell = facade.matrix_cell_detail(TOILET_ROW, LIGHTS_READER)
    assert cell.cell.confidence.freshness == pytest.approx(expected, rel=1e-9)
    assert cell.confidence_components.freshness == pytest.approx(expected, rel=1e-9)
    row = facade.matrix_row_detail(TOILET_ROW)
    assert next(c for c in row.cells if c.row_id == TOILET_ROW).confidence.freshness == (
        pytest.approx(expected, rel=1e-9)
    )


def test_overlaid_estimate_freshness_is_capped_and_never_increased() -> None:
    fresh_est = _toilet_estimate(freshness=0.98, updated_at=FRESH_EST_UPDATED)
    s1 = _snapshot([fresh_est], readings={LIGHTS_READER: 204.409}, computed_at=S1_COMPUTED)
    facade = _MappingFacade([_toilet_stored_cell()])
    facade._snapshot = s1
    cell = next(c for c in facade.matrix_payload().cells if c.row_id == TOILET_ROW)
    # Decay uses estimate.updated_at, not the stored cell's older timestamp.
    assert cell.confidence.freshness == pytest.approx(math.exp(-100.0 / TAU_S))
    assert cell.confidence.freshness < 0.98


def test_stored_freshness_lower_than_decayed_estimate_stays_lower() -> None:
    # A stored cell with freshness 0.1 beats a deeply decayed estimate
    # (2.75e-211): the read view never raises freshness (dev.55 item 1).
    s1, _ = _snapshot_pair()
    stored = _toilet_stored_cell(freshness=0.1)
    facade = _MappingFacade([stored])
    facade._snapshot = s1
    cell = next(c for c in facade.matrix_payload().cells if c.row_id == TOILET_ROW)
    assert cell.confidence.freshness == pytest.approx(0.1)


def test_overlaid_estimated_cell_without_estimate_freshness_stays_null() -> None:
    est = _toilet_estimate(freshness=None, updated_at=TOILET_EST_UPDATED)
    s1 = _snapshot([est], readings={LIGHTS_READER: 204.409}, computed_at=S1_COMPUTED)
    facade = _MappingFacade([_toilet_stored_cell()])
    facade._snapshot = s1
    cell = next(c for c in facade.matrix_payload().cells if c.row_id == TOILET_ROW)
    assert cell.confidence.freshness is None


def test_synthesized_cell_is_not_double_decayed() -> None:
    est = _toilet_estimate(freshness=0.98, updated_at=FRESH_EST_UPDATED)
    s1 = _snapshot([est], readings={LIGHTS_READER: 204.409}, computed_at=S1_COMPUTED)
    facade = _MappingFacade([])  # no stored cell -> synthesized
    facade._snapshot = s1
    expected = math.exp(-100.0 / TAU_S)
    cell = next(c for c in facade.matrix_payload().cells if c.row_id == TOILET_ROW)
    assert cell.confidence.freshness == pytest.approx(expected)
    assert cell.confidence.freshness > math.exp(-2 * 100.0 / TAU_S)
    # The same cell in every drill is identical (never decayed twice on a drill).
    assert facade.matrix_cell_detail(TOILET_ROW, LIGHTS_READER).cell == cell
    row = facade.matrix_row_detail(TOILET_ROW)
    assert next(c for c in row.cells if c.row_id == TOILET_ROW) == cell


def test_measured_direct_cell_freshness_is_unchanged() -> None:
    plug = _cell(
        "pd_from_ha_2b1a8126a74b6d8e4baab1d4ac93c8bf",
        PLUG_READER,
        power_w=0.1,
        status=EstimateStatus.MEASURED,
        versions=ACTIVE,
    )
    conf = plug.confidence.model_copy(update={"freshness": 0.9998805604668024})
    stamps = plug.timestamps.model_copy(
        update={"updated_at": S1_COMPUTED - timedelta(seconds=36)}
    )
    plug = plug.model_copy(update={"confidence": conf, "timestamps": stamps})
    s1 = _snapshot(
        [],
        readings={PLUG_READER: 0.0},
        computed_at=S1_COMPUTED,
    )
    facade = _MappingFacade([plug])
    facade._snapshot = s1
    cell = next(c for c in facade.matrix_payload().cells if c.row_id == plug.row_id)
    assert cell.confidence.freshness == pytest.approx(0.9998805604668024)

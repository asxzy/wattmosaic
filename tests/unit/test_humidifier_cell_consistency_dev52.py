"""dev.52 item 2: confirmed numeric estimate missing its matrix cell.

Live shape: ``/snapshot`` publishes the placed humidifier
``dev_auto_main_floor_humidifier_running`` at 116.6715 W on reader
``refoss_sub_panel_main_floor_humidifier`` and counts it in
``reconciliation.identified_w`` (449.7407202028047), yet ``/matrix`` has no
cell for that row on that reader (the 48 stored cells sum to 333.0692202028048)
and the reader/row drills show no contribution.

Rule pinned here: in the current view (snapshot present, no ``at=``), a placed
device/component with a confirmed numeric snapshot estimate on one live mapped
source reader, and no stored cell for that pair, gets a synthesized cell shared
by the grid and every drill-down.  The mapping stays honest PROVISIONAL /
INFERRED / visual provisional, bounds are the estimate's justified bounds,
provenance carries the active versions, and no duplicate ``(row, reader)`` cell
is ever emitted.  Stored cells and mapping history stay raw; stale readers,
off-tree rows, historical views and missing estimates never synthesize.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from wattmosaic_engine.contracts import (
    CellVisual,
    EstimateStatus,
    IdentifiabilityStatus,
    MappingStatus,
    Observability,
    ReconciliationV3,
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

HUMIDIFIER = "dev_auto_main_floor_humidifier_running"
HUMIDIFIER_READER = "refoss_sub_panel_main_floor_humidifier"
OTHER_READER = "refoss_main_panel_lights_ct1"
OTHER_DEVICE = "dev_auto_other_lights"
OLD = VersionTriple(
    topology_version_id="topo-1780",
    mapping_version_id="map-361",
    model_set_id="mset-8bd7f0514944",
)
HUMIDIFIER_W = 116.67149999999992
OTHER_W = 80.93153257852441


def _stored_cells() -> list[Any]:
    """Live-shaped stored matrix: existing cells only on other rows/readers."""
    return [
        _cell(OTHER_DEVICE, OTHER_READER, power_w=OTHER_W, versions=ACTIVE),
        _cell(
            "dev_auto_hrv_upper_socket_1",
            HUMIDIFIER_READER,
            power_w=None,
            mapping_status=MappingStatus.PROVISIONAL,
            observability=Observability.UNKNOWN,
            visual=CellVisual.PROVISIONAL,
            status=EstimateStatus.UNKNOWN,
            ident=IdentifiabilityStatus.INSUFFICIENT_EVIDENCE,
            versions=ACTIVE,
        ),
    ]


def _live_snapshot(
    *,
    stale: list[str] | None = None,
    with_humidifier: bool = True,
) -> Any:
    estimates = [
        _estimate(OTHER_DEVICE, OTHER_W, reader=OTHER_READER),
    ]
    if with_humidifier:
        # The live estimate carried an older version triple than the active one;
        # the synthesized cell still carries the active provenance.
        estimates.append(
            _estimate(HUMIDIFIER, HUMIDIFIER_W, reader=HUMIDIFIER_READER, versions=OLD)
        )
    snap = _snapshot(
        estimates,
        readings={HUMIDIFIER_READER: 4.282, OTHER_READER: 59.155},
        stale=stale,
        snapshot_id="snap-dev52-humidifier",
        computed_at=NOW,
    )
    identified = OTHER_W + (HUMIDIFIER_W if with_humidifier else 0.0)
    snap.reconciliation = ReconciliationV3(
        main_w=1379.448,
        identified_w=identified,
        group_w=0.0,
        unknown_w=None,
        residual_w=1379.448 - identified,
    )
    return snap


def _service(cells: list[Any] | None = None, **kwargs: Any) -> MatrixService:
    return MatrixService(
        _Source(_stored_cells() if cells is None else cells),
        versions=ACTIVE,
        clock=lambda: NOW,
        **kwargs,
    )


def test_grid_synthesizes_missing_confirmed_numeric_cell_and_totals_agree() -> None:
    snapshot = _live_snapshot()
    payload = _service().payload(snapshot=snapshot)
    pairs = [(c.row_id, c.reader_id) for c in payload.cells]
    assert len(pairs) == len(set(pairs)), pairs
    humidifier = next(
        c
        for c in payload.cells
        if c.row_id == HUMIDIFIER and c.reader_id == HUMIDIFIER_READER
    )
    assert humidifier.power.estimated_power_w == pytest.approx(HUMIDIFIER_W)
    assert humidifier.power.measurement_status == EstimateStatus.ESTIMATED
    assert humidifier.power.bounds is not None
    assert humidifier.power.bounds.lower_w == pytest.approx(HUMIDIFIER_W)
    assert humidifier.power.bounds.upper_w == pytest.approx(HUMIDIFIER_W)
    assert humidifier.identifiability == IdentifiabilityStatus.IDENTIFIABLE
    # Mapping stays honest: never CONFIRMED / DIRECT for a missing stored cell.
    assert humidifier.mapping.mapping_status == MappingStatus.PROVISIONAL
    assert humidifier.mapping.observability == Observability.INFERRED
    assert humidifier.mapping.relation_type is None
    assert humidifier.visual == CellVisual.PROVISIONAL
    # Active version provenance, not the older estimate triple.
    assert humidifier.provenance.topology_version_id == ACTIVE.topology_version_id
    assert humidifier.provenance.mapping_version_id == ACTIVE.mapping_version_id
    assert humidifier.provenance.model_version_id == ACTIVE.model_set_id
    assert humidifier.timestamps.updated_at == NOW

    # Grid reader totals count the synthesized contribution.
    reader = payload.reader_totals[HUMIDIFIER_READER]
    assert reader.measured_w == pytest.approx(4.282)
    assert reader.known_contrib_w == pytest.approx(HUMIDIFIER_W)
    assert reader.residual_w is None  # measured < known: never negative
    # Reconciliation stays authoritative and includes the same watts once.
    assert payload.physical_total.identified_w == pytest.approx(
        snapshot.reconciliation.identified_w
    )
    assert payload.physical_total.total_w == pytest.approx(1379.448)

    # Stored cells remain raw and the existing pair is not duplicated.
    assert sum(1 for c in payload.cells if c.row_id == OTHER_DEVICE) == 1


def test_cell_reader_and_row_drills_share_the_synthesized_cell() -> None:
    snapshot = _live_snapshot()
    service = _service()
    grid = service.payload(snapshot=snapshot)
    grid_cell = next(
        c
        for c in grid.cells
        if c.row_id == HUMIDIFIER and c.reader_id == HUMIDIFIER_READER
    )

    cell = service.cell_detail(HUMIDIFIER, HUMIDIFIER_READER, snapshot=snapshot)
    assert cell.cell.power.estimated_power_w == pytest.approx(HUMIDIFIER_W)
    assert cell.cell.power.estimated_power_w == grid_cell.power.estimated_power_w
    assert cell.cell.mapping == grid_cell.mapping
    assert cell.cell.visual == grid_cell.visual
    assert cell.cell.provenance == grid_cell.provenance
    # History stays raw/empty: the synthesized cell was never stored.
    assert cell.mapping_history == []
    assert cell.mapping_history_total == 0

    reader = service.reader_detail(HUMIDIFIER_READER, snapshot=snapshot)
    assert reader.known_contrib_w == pytest.approx(HUMIDIFIER_W)
    # dev.55: the reader detail now carries the same 5-key entry (including
    # ``updated_at``) as the grid totals.
    assert reader.known_contributions == [
        {
            "row_kind": "device",
            "row_id": HUMIDIFIER,
            "estimated_power_w": pytest.approx(HUMIDIFIER_W),
            "measurement_status": "estimated",
            "updated_at": NOW.strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
    ]
    assert reader.measured_w == pytest.approx(4.282)
    assert reader.residual_w is None

    row = service.row_detail(HUMIDIFIER, snapshot=snapshot)
    assert [(c.row_id, c.reader_id) for c in row.cells] == [
        (HUMIDIFIER, HUMIDIFIER_READER)
    ]
    assert row.cells[0].power.estimated_power_w == pytest.approx(HUMIDIFIER_W)
    assert row.cells[0].mapping == grid_cell.mapping
    assert row.observed_readers == [HUMIDIFIER_READER]
    assert row.mapping_history == []


def test_stale_reader_never_synthesizes_a_cell() -> None:
    snapshot = _live_snapshot(stale=[f"{HUMIDIFIER_READER}: age_high"])
    payload = _service().payload(snapshot=snapshot)
    assert not any(
        c.row_id == HUMIDIFIER and c.reader_id == HUMIDIFIER_READER
        for c in payload.cells
    )
    detail = _service().cell_detail(HUMIDIFIER, HUMIDIFIER_READER, snapshot=snapshot)
    assert detail.cell.power.estimated_power_w is None
    assert detail.cell.visual == CellVisual.NOT_OBSERVABLE
    reader = _service().reader_detail(HUMIDIFIER_READER, snapshot=snapshot)
    assert reader.known_contrib_w is None
    assert reader.known_contributions == []
    row = _service().row_detail(HUMIDIFIER, snapshot=snapshot)
    assert row.cells == []
    assert row.observed_readers == []


def test_historical_view_and_no_estimate_never_synthesize() -> None:
    snapshot = _live_snapshot()
    service = _service()
    historical = service.payload(MatrixFilters(at=NOW), snapshot=snapshot)
    assert not any(
        c.row_id == HUMIDIFIER and c.reader_id == HUMIDIFIER_READER
        for c in historical.cells
    )
    missing = _live_snapshot(with_humidifier=False)
    payload = service.payload(snapshot=missing)
    assert not any(c.row_id == HUMIDIFIER for c in payload.cells)


def test_placed_off_tree_row_and_component_kind_rules() -> None:
    snapshot = _live_snapshot()
    off_tree = _service(placed_device_ids=frozenset({OTHER_DEVICE}))
    payload = off_tree.payload(snapshot=snapshot)
    assert not any(c.row_id == HUMIDIFIER for c in payload.cells)
    detail = off_tree.cell_detail(HUMIDIFIER, HUMIDIFIER_READER, snapshot=snapshot)
    assert detail.cell.power.estimated_power_w is None

    placed = _service(placed_device_ids=frozenset({HUMIDIFIER, OTHER_DEVICE}))
    assert any(
        c.row_id == HUMIDIFIER and c.reader_id == HUMIDIFIER_READER
        for c in placed.payload(snapshot=snapshot).cells
    )


def test_component_estimate_synthesizes_a_component_row_cell() -> None:
    component = "lc_compressor"
    component_est = SimpleNamespace(
        subject_kind="component",
        subject_id=component,
        point_w=42.5,
        bounds=SimpleNamespace(lower_w=42.5, upper_w=42.5, basis="posterior"),
        status="estimated",
        identifiability="identifiable",
        method="joint_delta",
        source_reader_ids=[OTHER_READER],
        evidence_refs=[],
        versions=ACTIVE,
        updated_at=NOW,
        provisional=False,
        unavailable_reason=None,
        group_id=None,
        confidence=None,
    )
    snap = _live_snapshot()
    snap.device_estimates = list(snap.device_estimates) + [component_est]
    payload = _service(cells=[]).payload(snapshot=snap)
    cell = next(c for c in payload.cells if c.row_id == component)
    assert str(cell.row_kind) == "component"
    assert cell.power.estimated_power_w == pytest.approx(42.5)
    assert cell.mapping.mapping_status == MappingStatus.PROVISIONAL
    assert cell.mapping.observability == Observability.INFERRED

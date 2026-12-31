"""dev.60 F1: non-numeric UNKNOWN matrix cells must not publish stale confidence.

Live dev.59 shape: 21/33 ``measurement_status == "unknown"`` cells carried a
non-empty ``confidence`` vector (for example an old-provenance cell with
``measurement_quality 0.98, event_association 0.8, identifiability 0.5,
freshness 0.0`` and a current-provenance cell with ``event_association 1.0``
only).  A cell that publishes no point and says ``unknown`` has nothing to be
confident about (HB §18 "absent is None", DEC-19), so every current read view
(``/matrix`` payload, row drill, cell drill) must publish the empty
``ConfidenceVectorV3()``.  The dev.58 guard is reused verbatim:
``power.estimated_power_w is None and str(power.measurement_status) == "unknown"``.

Stored rows, history slices, persisted DB rows, historical ``at=`` views and
the snapshot object are never mutated.  Numeric ESTIMATED / MEASURED cells
(including overlaid and synthesized confirmed numeric cells) keep their
confidence and freshness.  An already-honest all-null UNKNOWN cell preserves
object identity, and an inconsistent stored row that does not match the dev.58
guard (for example UNKNOWN status with a numeric point, or ESTIMATED status
with a null point on a cell the read view does not normalise) is left alone.
"""

from __future__ import annotations

import asyncio
import copy
import json
import math
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import aiohttp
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
    RowKind,
    VersionTriple,
)
from wattmosaic_engine.mapping.service import (
    MatrixFilters,
    MatrixService,
    SqliteCellSource,
)

from tests.integration.test_matrix_api import (
    HEADERS,
    MatrixFacade,
    _make_cell,
    _seed,
    _set_active_map,
    _with_server,
)
from tests.unit.test_matrix_numeric_dev46 import (
    NOW,
    _cell,
    _estimate,
    _snapshot,
    _Source,
)

READER = "refoss_main_panel_lights_ct1"
PLUG_READER = "plug_2b1a8126a74b6d8e4baab1d4ac93c8bf"
PLUG_ROW = "pd_from_ha_2b1a8126a74b6d8e4baab1d4ac93c8bf"
TOILET_ROW = "dev_auto_basement_bathroom_basement_bathroom_toilet_pot_lights"
SYNTH_ROW = "dev_auto_synthesized_lights"
OLD_UNKNOWN_ROW = "dev_auto_exterior_soffit_east"
CURRENT_UNKNOWN_ROW = "dev_auto_basement_laundry_basement_dock_mop_drying"
ALL_DIMS_ROW = "dev_auto_all_confidence_dims"
OFF_TREE_ROW = "dev_auto_off_tree_light"
OLD_NUMERIC_ROW = "dev_auto_old_numeric_lights"
GROUP_UNKNOWN_ROW = "grp-dev60-unknown"
GROUP_NUMERIC_ROW = "grp-dev60-numeric"

# Live dev.59 active triple (mapping map-366 / model mset-bb7f02d2bfbe).  The
# old-provenance live cell came from map-29 / topo-173 / mset-e3b0c44298fc.
ACTIVE = VersionTriple(
    topology_version_id="topo-1880",
    mapping_version_id="map-366",
    model_set_id="mset-bb7f02d2bfbe",
)
OLD = VersionTriple(
    topology_version_id="topo-173",
    mapping_version_id="map-29",
    model_set_id="mset-e3b0c44298fc",
)

CONFIDENCE_FIELDS = tuple(ConfidenceVectorV3.model_fields)
EMPTY = ConfidenceVectorV3()
FULL_OLD_CONFIDENCE = ConfidenceVectorV3(
    measurement_quality=0.98,
    event_association=0.8,
    identifiability=0.5000000000000001,
    freshness=0.0,
)
FULL_CONFIDENCE = ConfidenceVectorV3(
    measurement_quality=0.98,
    event_association=0.8,
    model_fit=0.41,
    topology_consistency=0.3,
    identifiability=0.5,
    sample_coverage=0.66,
    freshness=0.7,
)
TOILET_STORED_CONFIDENCE = ConfidenceVectorV3(event_association=0.4)
PLUG_CONFIDENCE = ConfidenceVectorV3(
    measurement_quality=1.0, identifiability=1.0, freshness=0.98
)
GROUP_NUMERIC_CONFIDENCE = ConfidenceVectorV3(
    measurement_quality=0.7, freshness=0.5
)


def _assert_empty(confidence: ConfidenceVectorV3, context: str = "") -> None:
    assert confidence == EMPTY, (context, confidence)
    for name in CONFIDENCE_FIELDS:
        assert getattr(confidence, name) is None, (context, name)


def _unknown_cell(
    row_id: str,
    reader_id: str = READER,
    *,
    versions: VersionTriple = ACTIVE,
    confidence: ConfidenceVectorV3 | None = None,
    mapping_status: MappingStatus = MappingStatus.UNKNOWN,
    observability: Observability = Observability.UNKNOWN,
    visual: CellVisual = CellVisual.UNKNOWN,
    ident: IdentifiabilityStatus = IdentifiabilityStatus.INSUFFICIENT_EVIDENCE,
    row_kind: RowKind = RowKind.DEVICE,
    group_id: str | None = None,
    power_w: float | None = None,
    status: EstimateStatus = EstimateStatus.UNKNOWN,
    matched: int = 3,
    confirmed: int = 2,
) -> MappingCell:
    cell = _cell(
        row_id,
        reader_id,
        power_w=power_w,
        mapping_status=mapping_status,
        observability=observability,
        visual=visual,
        status=status,
        ident=ident,
        versions=versions,
        group_id=group_id,
        row_kind=row_kind,
    )
    return cell.model_copy(
        update={
            "confidence": confidence if confidence is not None else ConfidenceVectorV3(),
            "event_association": CellEvents(
                matched_event_count=matched, confirmed_match_count=confirmed
            ),
        }
    )


def _numeric_cell(
    row_id: str,
    reader_id: str,
    power_w: float,
    *,
    versions: VersionTriple = ACTIVE,
    status: EstimateStatus = EstimateStatus.ESTIMATED,
    confidence: ConfidenceVectorV3 | None = None,
    mapping_status: MappingStatus = MappingStatus.CONFIRMED,
    observability: Observability = Observability.DIRECT,
    visual: CellVisual = CellVisual.CONFIRMED_INFERRED,
    ident: IdentifiabilityStatus = IdentifiabilityStatus.IDENTIFIABLE,
    row_kind: RowKind = RowKind.DEVICE,
    group_id: str | None = None,
) -> MappingCell:
    cell = _cell(
        row_id,
        reader_id,
        power_w=power_w,
        mapping_status=mapping_status,
        observability=observability,
        visual=visual,
        status=status,
        ident=ident,
        versions=versions,
        group_id=group_id,
        row_kind=row_kind,
    )
    return cell.model_copy(
        update={"confidence": confidence if confidence is not None else ConfidenceVectorV3()}
    )


def _toilet_estimate() -> Any:
    est = _estimate(TOILET_ROW, 6.8875, reader=READER, versions=ACTIVE)
    return est.model_copy(
        update={
            "updated_at": NOW - timedelta(seconds=60),
            "confidence": ConfidenceVectorV3(event_association=0.4, freshness=0.5),
        }
    )


def _synth_estimate() -> Any:
    est = _estimate(SYNTH_ROW, 55.0, reader=READER, versions=ACTIVE)
    return est.model_copy(
        update={
            "updated_at": NOW - timedelta(seconds=10),
            "confidence": ConfidenceVectorV3(
                measurement_quality=0.9, event_association=0.7, freshness=0.9
            ),
        }
    )


def _live_snapshot(estimates: list[Any], *, readings: dict[str, float] | None = None) -> Any:
    snap = _snapshot(
        estimates,
        readings=readings or {READER: 300.0, PLUG_READER: 0.1},
        snapshot_id="snap-dev60",
        computed_at=NOW,
    )
    snap.versions = ACTIVE
    return snap


def _toilet_stored_cell() -> MappingCell:
    return _unknown_cell(
        TOILET_ROW,
        READER,
        versions=ACTIVE,
        confidence=TOILET_STORED_CONFIDENCE,
        mapping_status=MappingStatus.PROVISIONAL,
        observability=Observability.UNKNOWN,
        visual=CellVisual.PROVISIONAL,
    )


def _live_stored_cells() -> tuple[list[MappingCell], dict[str, MappingCell]]:
    old_unknown = _unknown_cell(
        OLD_UNKNOWN_ROW,
        versions=OLD,
        confidence=FULL_OLD_CONFIDENCE,
        mapping_status=MappingStatus.UNKNOWN,
        observability=Observability.UNKNOWN,
        visual=CellVisual.UNKNOWN,
    )
    current_unknown = _unknown_cell(
        CURRENT_UNKNOWN_ROW,
        versions=ACTIVE,
        confidence=ConfidenceVectorV3(event_association=1.0),
        mapping_status=MappingStatus.PROVISIONAL,
        observability=Observability.UNKNOWN,
        visual=CellVisual.PROVISIONAL,
        matched=38,
        confirmed=9,
    )
    all_dims = _unknown_cell(
        ALL_DIMS_ROW,
        versions=ACTIVE,
        confidence=FULL_CONFIDENCE,
        mapping_status=MappingStatus.PROVISIONAL,
        observability=Observability.UNKNOWN,
        visual=CellVisual.PROVISIONAL,
    )
    off_tree = _unknown_cell(
        OFF_TREE_ROW,
        versions=ACTIVE,
        confidence=FULL_CONFIDENCE,
        mapping_status=MappingStatus.PROVISIONAL,
        observability=Observability.UNKNOWN,
        visual=CellVisual.PROVISIONAL,
    )
    old_numeric = _numeric_cell(
        OLD_NUMERIC_ROW,
        READER,
        227.0,
        versions=OLD,
        confidence=FULL_CONFIDENCE,
    )
    group_unknown = _unknown_cell(
        GROUP_UNKNOWN_ROW,
        row_kind=RowKind.GROUP,
        versions=ACTIVE,
        confidence=FULL_CONFIDENCE,
        mapping_status=MappingStatus.PROVISIONAL,
        observability=Observability.UNKNOWN,
        visual=CellVisual.GROUP_ONLY,
    )
    toilet = _toilet_stored_cell()
    plug = _numeric_cell(
        PLUG_ROW,
        PLUG_READER,
        0.1,
        status=EstimateStatus.MEASURED,
        confidence=PLUG_CONFIDENCE,
        mapping_status=MappingStatus.CONFIRMED,
        observability=Observability.DIRECT,
        visual=CellVisual.DIRECTLY_MEASURED,
    )
    group_numeric = _numeric_cell(
        GROUP_NUMERIC_ROW,
        READER,
        30.0,
        confidence=GROUP_NUMERIC_CONFIDENCE,
        mapping_status=MappingStatus.CONFIRMED,
        observability=Observability.INFERRED,
        visual=CellVisual.CONFIRMED_INFERRED,
        ident=IdentifiabilityStatus.GROUP_IDENTIFIABLE,
        row_kind=RowKind.GROUP,
    )
    cells = [
        old_unknown,
        current_unknown,
        all_dims,
        off_tree,
        old_numeric,
        group_unknown,
        toilet,
        plug,
        group_numeric,
    ]
    by_row = {
        c.row_id: c
        for c in (old_unknown, current_unknown, all_dims, off_tree, old_numeric, group_unknown)
    }
    return cells, by_row


# --------------------------------------------------------------------------- #
# 1. Payload current view clears every live UNKNOWN shape; numeric kept.
# --------------------------------------------------------------------------- #


def test_payload_current_view_clears_unknown_confidence_all_live_shapes() -> None:
    stored, originals = _live_stored_cells()
    placed = frozenset(
        {
            OLD_UNKNOWN_ROW,
            CURRENT_UNKNOWN_ROW,
            ALL_DIMS_ROW,
            OLD_NUMERIC_ROW,
            TOILET_ROW,
            PLUG_ROW,
            SYNTH_ROW,
            GROUP_NUMERIC_ROW,
        }
    )
    snapshot = _live_snapshot([_toilet_estimate(), _synth_estimate()])
    service = MatrixService(
        _Source(stored),
        versions=ACTIVE,
        clock=lambda: NOW,
        placed_device_ids=placed,
    )
    payload = service.payload(snapshot=snapshot)
    by_row = {cell.row_id: cell for cell in payload.cells}

    # Every UNKNOWN cell with no point publishes no confidence, all 7 dims None.
    for row_id in (
        OLD_UNKNOWN_ROW,
        CURRENT_UNKNOWN_ROW,
        ALL_DIMS_ROW,
        OFF_TREE_ROW,
        OLD_NUMERIC_ROW,
        GROUP_UNKNOWN_ROW,
    ):
        cell = by_row[row_id]
        assert cell.power.estimated_power_w is None, row_id
        assert str(cell.power.measurement_status) == "unknown", row_id
        _assert_empty(cell.confidence, row_id)
    for cell in payload.cells:
        if (
            cell.power.estimated_power_w is None
            and str(cell.power.measurement_status) == "unknown"
        ):
            _assert_empty(cell.confidence, cell.row_id)

    # (a) Old-provenance full-vector live cell: neutralised, provenance kept.
    old_unknown = by_row[OLD_UNKNOWN_ROW]
    assert old_unknown.mapping.mapping_status == MappingStatus.UNKNOWN
    assert old_unknown.mapping.observability == Observability.UNKNOWN
    assert old_unknown.visual == CellVisual.UNKNOWN
    assert old_unknown.provenance.mapping_version_id == OLD.mapping_version_id
    assert old_unknown.provenance.topology_version_id == OLD.topology_version_id
    assert old_unknown.timestamps == originals[OLD_UNKNOWN_ROW].timestamps

    # (b) Current-provenance event_association-only cell: only confidence cleared.
    current_unknown = by_row[CURRENT_UNKNOWN_ROW]
    stored_current = originals[CURRENT_UNKNOWN_ROW]
    assert (
        current_unknown.model_dump(exclude={"confidence"})
        == stored_current.model_dump(exclude={"confidence"})
    )
    assert current_unknown.mapping.mapping_status == MappingStatus.PROVISIONAL
    assert current_unknown.visual == CellVisual.PROVISIONAL
    assert current_unknown.event_association.matched_event_count == 38
    assert current_unknown.event_association.confirmed_match_count == 9
    assert current_unknown.identifiability == IdentifiabilityStatus.INSUFFICIENT_EVIDENCE

    # (c) Off-tree device: mapping/visual/power neutralised, confidence cleared.
    off_tree = by_row[OFF_TREE_ROW]
    assert off_tree.mapping.mapping_status == MappingStatus.UNKNOWN
    assert off_tree.mapping.observability == Observability.UNKNOWN
    assert off_tree.visual == CellVisual.UNKNOWN
    assert off_tree.power.bounds is None

    # (d) Neutralised old-version numeric cell: no watts/bounds, no confidence.
    old_numeric = by_row[OLD_NUMERIC_ROW]
    assert old_numeric.power.estimated_power_w is None
    assert old_numeric.power.bounds is None
    assert old_numeric.identifiability == IdentifiabilityStatus.INSUFFICIENT_EVIDENCE
    assert old_numeric.mapping.mapping_status == MappingStatus.CONFIRMED
    assert old_numeric.provenance.mapping_version_id == OLD.mapping_version_id

    # (e) Group-row UNKNOWN cell is cleared too; non-device row fields stay.
    group_unknown = by_row[GROUP_UNKNOWN_ROW]
    assert group_unknown.row_kind == RowKind.GROUP
    assert group_unknown.mapping.mapping_status == MappingStatus.PROVISIONAL
    assert group_unknown.visual == CellVisual.GROUP_ONLY

    # Numeric ESTIMATED / MEASURED cells keep confidence and freshness.
    toilet = by_row[TOILET_ROW]
    assert toilet.power.estimated_power_w == pytest.approx(6.8875)
    assert str(toilet.power.measurement_status) == "estimated"
    assert toilet.confidence.event_association == pytest.approx(0.4)
    assert toilet.confidence.freshness == pytest.approx(0.5)

    plug = by_row[PLUG_ROW]
    assert plug.power.estimated_power_w == pytest.approx(0.1)
    assert str(plug.power.measurement_status) == "measured"
    assert plug.confidence == PLUG_CONFIDENCE

    group_numeric = by_row[GROUP_NUMERIC_ROW]
    assert group_numeric.power.estimated_power_w == pytest.approx(30.0)
    assert group_numeric.confidence == GROUP_NUMERIC_CONFIDENCE

    synth = by_row[SYNTH_ROW]
    assert synth.power.estimated_power_w == pytest.approx(55.0)
    assert str(synth.power.measurement_status) == "estimated"
    assert synth.confidence.measurement_quality == pytest.approx(0.9)
    assert synth.confidence.event_association == pytest.approx(0.7)
    assert synth.confidence.freshness == pytest.approx(math.exp(-10.0 / 300.0))

    # Stored source objects are never mutated.
    for cell in stored:
        assert cell == originals[cell.row_id]


def test_payload_without_snapshot_also_clears_unknown_confidence() -> None:
    current_unknown = _unknown_cell(
        CURRENT_UNKNOWN_ROW,
        versions=ACTIVE,
        confidence=ConfidenceVectorV3(event_association=1.0),
        mapping_status=MappingStatus.PROVISIONAL,
        observability=Observability.UNKNOWN,
        visual=CellVisual.PROVISIONAL,
    )
    group_unknown = _unknown_cell(
        GROUP_UNKNOWN_ROW,
        row_kind=RowKind.GROUP,
        confidence=FULL_CONFIDENCE,
        mapping_status=MappingStatus.PROVISIONAL,
        observability=Observability.UNKNOWN,
        visual=CellVisual.GROUP_ONLY,
    )
    numeric = _numeric_cell(
        PLUG_ROW,
        PLUG_READER,
        0.1,
        status=EstimateStatus.MEASURED,
        confidence=PLUG_CONFIDENCE,
        visual=CellVisual.DIRECTLY_MEASURED,
    )
    service = MatrixService(
        _Source([current_unknown, group_unknown, numeric]),
        versions=ACTIVE,
        clock=lambda: NOW,
    )
    payload = service.payload()
    by_row = {cell.row_id: cell for cell in payload.cells}
    _assert_empty(by_row[CURRENT_UNKNOWN_ROW].confidence, CURRENT_UNKNOWN_ROW)
    _assert_empty(by_row[GROUP_UNKNOWN_ROW].confidence, GROUP_UNKNOWN_ROW)
    assert by_row[PLUG_ROW].confidence == PLUG_CONFIDENCE


# --------------------------------------------------------------------------- #
# 2. min_confidence sees the cleared vector (unknown dropped, numeric kept).
# --------------------------------------------------------------------------- #


def test_min_confidence_filter_drops_cleared_unknown_cells_and_keeps_numeric() -> None:
    unknown = _unknown_cell(
        CURRENT_UNKNOWN_ROW,
        versions=ACTIVE,
        confidence=ConfidenceVectorV3(event_association=1.0),
        mapping_status=MappingStatus.PROVISIONAL,
        observability=Observability.UNKNOWN,
        visual=CellVisual.PROVISIONAL,
    )
    numeric = _numeric_cell(
        TOILET_ROW,
        READER,
        6.8875,
        confidence=ConfidenceVectorV3(event_association=0.4, freshness=0.5),
        mapping_status=MappingStatus.PROVISIONAL,
        observability=Observability.INFERRED,
        visual=CellVisual.PROVISIONAL,
    )
    service = MatrixService(_Source([unknown, numeric]), versions=ACTIVE, clock=lambda: NOW)

    unfiltered = service.payload()
    assert {c.row_id for c in unfiltered.cells} == {CURRENT_UNKNOWN_ROW, TOILET_ROW}

    filtered = service.payload(MatrixFilters(min_confidence=0.5))
    assert [c.row_id for c in filtered.cells] == [TOILET_ROW]
    assert filtered.cells[0].confidence.event_association == pytest.approx(0.4)


# --------------------------------------------------------------------------- #
# 3. Grid, row drill and cell drill agree; history stays raw.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("with_snapshot", [False, True])
def test_payload_row_and_cell_details_clear_unknown_confidence(
    with_snapshot: bool,
) -> None:
    unknown = _unknown_cell(
        CURRENT_UNKNOWN_ROW,
        versions=ACTIVE,
        confidence=FULL_OLD_CONFIDENCE,
        mapping_status=MappingStatus.PROVISIONAL,
        observability=Observability.UNKNOWN,
        visual=CellVisual.PROVISIONAL,
        matched=38,
        confirmed=9,
    )
    plug = _numeric_cell(
        PLUG_ROW,
        PLUG_READER,
        0.1,
        status=EstimateStatus.MEASURED,
        confidence=PLUG_CONFIDENCE,
        visual=CellVisual.DIRECTLY_MEASURED,
    )
    toilet = _toilet_stored_cell()
    snapshot = (
        _live_snapshot([_toilet_estimate()], readings={READER: 300.0, PLUG_READER: 0.1})
        if with_snapshot
        else None
    )
    service = MatrixService(
        _Source([unknown, plug, toilet]),
        versions=ACTIVE,
        clock=lambda: NOW,
        placed_device_ids=frozenset({CURRENT_UNKNOWN_ROW, PLUG_ROW, TOILET_ROW}),
    )

    grid = service.payload(snapshot=snapshot)
    grid_unknown = next(c for c in grid.cells if c.row_id == CURRENT_UNKNOWN_ROW)
    _assert_empty(grid_unknown.confidence, "grid")
    assert grid_unknown.model_dump(exclude={"confidence"}) == unknown.model_dump(
        exclude={"confidence"}
    )

    row = service.row_detail(CURRENT_UNKNOWN_ROW, snapshot=snapshot)
    row_unknown = next(c for c in row.cells if c.row_id == CURRENT_UNKNOWN_ROW)
    _assert_empty(row_unknown.confidence, "row")
    assert row_unknown == grid_unknown

    detail = service.cell_detail(CURRENT_UNKNOWN_ROW, READER, snapshot=snapshot)
    _assert_empty(detail.cell.confidence, "cell")
    assert detail.cell == grid_unknown
    assert detail.confidence_components is not None
    _assert_empty(detail.confidence_components, "confidence_components")
    assert "no point estimate (absent, not zero)" in detail.uncertainty_reasons
    assert "no justified bounds" in detail.uncertainty_reasons
    assert detail.mapping_history
    assert detail.mapping_history[-1].confidence == FULL_OLD_CONFIDENCE
    assert detail.mapping_history[-1] == unknown

    # Numeric cells keep confidence in every drill.
    row_plug = service.row_detail(PLUG_ROW, snapshot=snapshot)
    plug_cell = next(c for c in row_plug.cells if c.row_id == PLUG_ROW)
    assert plug_cell.confidence == PLUG_CONFIDENCE
    plug_detail = service.cell_detail(PLUG_ROW, PLUG_READER, snapshot=snapshot)
    assert plug_detail.cell.confidence == PLUG_CONFIDENCE
    assert plug_detail.confidence_components == PLUG_CONFIDENCE
    assert "no point estimate (absent, not zero)" not in plug_detail.uncertainty_reasons

    if with_snapshot:
        toilet_detail = service.cell_detail(TOILET_ROW, READER, snapshot=snapshot)
        assert toilet_detail.cell.power.estimated_power_w == pytest.approx(6.8875)
        assert toilet_detail.cell.confidence.event_association == pytest.approx(0.4)
        assert toilet_detail.cell.confidence.freshness == pytest.approx(0.5)
        assert toilet_detail.cell == next(c for c in grid.cells if c.row_id == TOILET_ROW)
        assert toilet_detail.confidence_components == toilet_detail.cell.confidence

    # Reader drill contributions use the same rendered cells: the unknown row
    # never becomes a known contribution; numeric overlay (when published) does.
    reader = service.reader_detail(READER, snapshot=snapshot)
    assert CURRENT_UNKNOWN_ROW not in {
        c["row_id"] for c in reader.known_contributions
    }
    if with_snapshot:
        assert {c["row_id"] for c in reader.known_contributions} == {TOILET_ROW}
        assert reader.known_contrib_w == pytest.approx(6.8875)
    else:
        assert reader.known_contributions == []
        assert reader.known_contrib_w is None


# --------------------------------------------------------------------------- #
# 4. Honest all-null cells keep identity; repeated reads deterministic.
# --------------------------------------------------------------------------- #


def test_already_honest_unknown_cell_preserves_identity() -> None:
    honest = _unknown_cell(
        CURRENT_UNKNOWN_ROW,
        versions=ACTIVE,
        confidence=ConfidenceVectorV3(),
        mapping_status=MappingStatus.PROVISIONAL,
        observability=Observability.UNKNOWN,
        visual=CellVisual.PROVISIONAL,
    )
    service = MatrixService(
        _Source([honest]),
        versions=ACTIVE,
        clock=lambda: NOW,
        placed_device_ids=frozenset({CURRENT_UNKNOWN_ROW}),
    )
    snapshot = _live_snapshot([], readings={READER: 300.0})
    assert service.payload().cells[0] is honest
    assert service.payload(snapshot=snapshot).cells[0] is honest
    assert service.row_detail(CURRENT_UNKNOWN_ROW, snapshot=snapshot).cells[0] is honest
    assert service.cell_detail(CURRENT_UNKNOWN_ROW, READER, snapshot=snapshot).cell is honest


def test_repeated_reads_are_deterministic_and_snapshot_is_not_mutated() -> None:
    stored, _ = _live_stored_cells()
    snapshot = _live_snapshot([_toilet_estimate(), _synth_estimate()])
    before = copy.deepcopy(snapshot)
    service = MatrixService(
        _Source(stored),
        versions=ACTIVE,
        clock=lambda: NOW,
        placed_device_ids=frozenset(
            {
                OLD_UNKNOWN_ROW,
                CURRENT_UNKNOWN_ROW,
                ALL_DIMS_ROW,
                OLD_NUMERIC_ROW,
                TOILET_ROW,
                PLUG_ROW,
                SYNTH_ROW,
                GROUP_NUMERIC_ROW,
            }
        ),
    )
    first = service.payload(snapshot=snapshot)
    second = service.payload(snapshot=snapshot)
    assert first.model_dump() == second.model_dump()
    first_detail = service.cell_detail(CURRENT_UNKNOWN_ROW, READER, snapshot=snapshot)
    second_detail = service.cell_detail(CURRENT_UNKNOWN_ROW, READER, snapshot=snapshot)
    assert first_detail == second_detail
    # The published snapshot object itself is never mutated.
    assert snapshot.computed_at == before.computed_at
    assert snapshot.versions == before.versions
    assert snapshot.device_estimates == before.device_estimates
    assert snapshot.reader_measurements == before.reader_measurements
    assert snapshot.device_estimates[0].confidence.measurement_quality is None
    assert snapshot.device_estimates[0].confidence.event_association == pytest.approx(0.4)


# --------------------------------------------------------------------------- #
# 5. Persisted DB rows, stored source and filters.at= historical stay raw.
# --------------------------------------------------------------------------- #


def test_persisted_db_rows_and_historical_at_view_stay_raw(tmp_path: Path) -> None:
    old_unknown = _unknown_cell(
        OLD_UNKNOWN_ROW,
        versions=OLD,
        confidence=FULL_OLD_CONFIDENCE,
        mapping_status=MappingStatus.UNKNOWN,
        observability=Observability.UNKNOWN,
        visual=CellVisual.UNKNOWN,
    )
    current_unknown = _unknown_cell(
        CURRENT_UNKNOWN_ROW,
        versions=ACTIVE,
        confidence=FULL_OLD_CONFIDENCE,
        mapping_status=MappingStatus.PROVISIONAL,
        observability=Observability.UNKNOWN,
        visual=CellVisual.PROVISIONAL,
        matched=38,
        confirmed=9,
    )
    plug = _numeric_cell(
        PLUG_ROW,
        PLUG_READER,
        0.1,
        status=EstimateStatus.MEASURED,
        confidence=PLUG_CONFIDENCE,
        visual=CellVisual.DIRECTLY_MEASURED,
    )
    db = __import__("wattmosaic_engine.storage.database", fromlist=["Database"]).Database(
        tmp_path / "dev60_unknown_confidence.db"
    )
    try:
        db.repos.mapping.upsert_cells(
            [old_unknown, current_unknown, plug],
            mapping_version_id=ACTIVE.mapping_version_id,
            at=NOW,
        )
        source = SqliteCellSource(db)
        snapshot = _live_snapshot([], readings={READER: 300.0, PLUG_READER: 0.1})
        service = MatrixService(
            source,
            versions=ACTIVE,
            clock=lambda: NOW,
            placed_device_ids=frozenset(
                {OLD_UNKNOWN_ROW, CURRENT_UNKNOWN_ROW, PLUG_ROW}
            ),
        )

        payload = service.payload(snapshot=snapshot)
        by_row = {cell.row_id: cell for cell in payload.cells}
        _assert_empty(by_row[OLD_UNKNOWN_ROW].confidence, "old db cell")
        _assert_empty(by_row[CURRENT_UNKNOWN_ROW].confidence, "current db cell")
        assert by_row[PLUG_ROW].confidence == PLUG_CONFIDENCE

        row = service.row_detail(CURRENT_UNKNOWN_ROW, snapshot=snapshot)
        _assert_empty(row.cells[0].confidence, "db row drill")
        detail = service.cell_detail(CURRENT_UNKNOWN_ROW, READER, snapshot=snapshot)
        _assert_empty(detail.cell.confidence, "db cell drill")
        assert detail.mapping_history[-1].confidence == FULL_OLD_CONFIDENCE

        # Direct source reads stay raw.
        raw_cells = source.page({}, page=1, page_size=10)
        raw_by_row = {c.row_id: c for c in raw_cells}
        assert raw_by_row[OLD_UNKNOWN_ROW].confidence == FULL_OLD_CONFIDENCE
        assert raw_by_row[CURRENT_UNKNOWN_ROW].confidence == FULL_OLD_CONFIDENCE
        assert raw_by_row[PLUG_ROW].confidence == PLUG_CONFIDENCE
        raw_history = source.history(CURRENT_UNKNOWN_ROW, READER, "device")
        assert raw_history[-1].confidence == FULL_OLD_CONFIDENCE

        # Historical at= view stays raw stored evidence (with and without snapshot).
        at = NOW + timedelta(seconds=1)
        historical = service.payload(MatrixFilters(at=at), snapshot=snapshot)
        hist_by_row = {cell.row_id: cell for cell in historical.cells}
        assert hist_by_row[OLD_UNKNOWN_ROW].confidence == FULL_OLD_CONFIDENCE
        assert hist_by_row[CURRENT_UNKNOWN_ROW].confidence == FULL_OLD_CONFIDENCE
        assert hist_by_row[PLUG_ROW].confidence == PLUG_CONFIDENCE
        assert service.payload(MatrixFilters(at=at)).cells

        # Persisted DB rows were never rewritten by any read.
        with db._reader() as conn:
            for table in ("matrix_cells", "matrix_cell_versions"):
                rows = conn.execute(
                    f"SELECT row_id, confidence_json FROM {table}"
                ).fetchall()
                by_id = {row["row_id"]: json.loads(row["confidence_json"]) for row in rows}
                assert by_id[OLD_UNKNOWN_ROW]["measurement_quality"] == pytest.approx(0.98)
                assert by_id[CURRENT_UNKNOWN_ROW]["event_association"] == pytest.approx(0.8)
                assert by_id[PLUG_ROW]["measurement_quality"] == pytest.approx(1.0)
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# 6. dev.58 guard: inconsistent stored rows do not match and are not cleared.
# --------------------------------------------------------------------------- #


def test_inconsistent_unknown_status_with_numeric_point_is_not_cleared() -> None:
    # UNKNOWN measurement_status with a numeric point does not match the guard
    # (estimated_power_w is not None), so its confidence is left alone.
    inconsistent = _unknown_cell(
        "dev_inconsistent_point",
        versions=ACTIVE,
        confidence=FULL_OLD_CONFIDENCE,
        power_w=5.0,
        status=EstimateStatus.UNKNOWN,
        mapping_status=MappingStatus.CONFIRMED,
        observability=Observability.DIRECT,
        visual=CellVisual.CONFIRMED_INFERRED,
        ident=IdentifiabilityStatus.IDENTIFIABLE,
    )
    service = MatrixService(
        _Source([inconsistent]), versions=ACTIVE, clock=lambda: NOW
    )
    snapshot = _live_snapshot([], readings={READER: 5.0})
    for payload in (service.payload(), service.payload(snapshot=snapshot)):
        cell = payload.cells[0]
        assert cell.power.estimated_power_w == pytest.approx(5.0)
        assert str(cell.power.measurement_status) == "unknown"
        assert cell.confidence == FULL_OLD_CONFIDENCE
    detail = service.cell_detail("dev_inconsistent_point", READER, snapshot=snapshot)
    assert detail.cell.confidence == FULL_OLD_CONFIDENCE


def test_inconsistent_estimated_status_with_null_point_is_not_cleared() -> None:
    # ESTIMATED status with a null point on a group member (which the E3
    # nonpoint-claim pass leaves alone) does not match the dev.58 guard
    # (measurement_status is not unknown), so its confidence is not cleared.
    inconsistent = _unknown_cell(
        "dev_group_member_inconsistent",
        versions=ACTIVE,
        confidence=ConfidenceVectorV3(measurement_quality=0.8),
        status=EstimateStatus.ESTIMATED,
        mapping_status=MappingStatus.PROVISIONAL,
        observability=Observability.INFERRED,
        visual=CellVisual.GROUP_ONLY,
        group_id=GROUP_NUMERIC_ROW,
    )
    service = MatrixService(
        _Source([inconsistent]), versions=ACTIVE, clock=lambda: NOW
    )
    snapshot = _live_snapshot([], readings={READER: 10.0})
    for payload in (service.payload(), service.payload(snapshot=snapshot)):
        cell = payload.cells[0]
        assert cell.power.estimated_power_w is None
        assert str(cell.power.measurement_status) == "estimated"
        assert cell.confidence == ConfidenceVectorV3(measurement_quality=0.8)
    detail = service.cell_detail(
        "dev_group_member_inconsistent", READER, snapshot=snapshot
    )
    assert detail.cell.confidence == ConfidenceVectorV3(measurement_quality=0.8)


# --------------------------------------------------------------------------- #
# 7. HTTP: /matrix, /matrix/rows and /matrix/cells agree over APIServer.
# --------------------------------------------------------------------------- #


def test_http_matrix_and_drills_clear_unknown_cell_confidence(tmp_path: Path) -> None:
    unknown = _make_cell(
        CURRENT_UNKNOWN_ROW,
        READER,
        power_w=None,
        at=NOW,
        status=EstimateStatus.UNKNOWN,
    ).model_copy(
        update={
            "mapping": CellMapping(
                observability=Observability.UNKNOWN,
                relation_type=None,
                mapping_status=MappingStatus.PROVISIONAL,
                valid_from=NOW,
            ),
            "identifiability": IdentifiabilityStatus.INSUFFICIENT_EVIDENCE,
            "confidence": FULL_OLD_CONFIDENCE,
            "visual": CellVisual.PROVISIONAL,
        }
    )
    unknown = unknown.model_copy(
        update={
            "timestamps": CellTimestamps(
                first_observed_at=NOW, last_observed_at=NOW, updated_at=NOW
            )
        }
    )
    numeric = _make_cell(PLUG_ROW, READER, power_w=12.0, at=NOW).model_copy(
        update={
            "timestamps": CellTimestamps(
                first_observed_at=NOW, last_observed_at=NOW, updated_at=NOW
            )
        }
    )
    facade = MatrixFacade(tmp_path / "dev60_http.db", clock=lambda: NOW)
    db = facade.db
    try:
        _set_active_map(db)
        _seed(db, [unknown, numeric], at=NOW)

        async def fn(session: aiohttp.ClientSession, base: str) -> dict[str, Any]:
            params_at = (NOW + timedelta(seconds=1)).isoformat()
            async with session.get(f"{base}/matrix", headers=HEADERS) as resp:
                assert resp.status == 200
                grid = await resp.json()
            async with session.get(
                f"{base}/matrix/cells/{CURRENT_UNKNOWN_ROW}/{READER}",
                headers=HEADERS,
            ) as resp:
                assert resp.status == 200
                cell = await resp.json()
            async with session.get(
                f"{base}/matrix/rows/{CURRENT_UNKNOWN_ROW}", headers=HEADERS
            ) as resp:
                assert resp.status == 200
                row = await resp.json()
            async with session.get(
                f"{base}/matrix/readers/{READER}", headers=HEADERS
            ) as resp:
                assert resp.status == 200
                reader = await resp.json()
            async with session.get(
                f"{base}/matrix",
                headers=HEADERS,
                params={"at": params_at},
            ) as resp:
                assert resp.status == 200
                historical = await resp.json()
            return {
                "grid": grid,
                "cell": cell,
                "row": row,
                "reader": reader,
                "historical": historical,
            }

        out = asyncio.run(_with_server(facade, fn))
        grid_cells = {c["row_id"]: c for c in out["grid"]["cells"]}
        assert set(grid_cells) == {CURRENT_UNKNOWN_ROW, PLUG_ROW}
        for row_id in (CURRENT_UNKNOWN_ROW,):
            conf = grid_cells[row_id]["confidence"]
            assert set(conf) == set(CONFIDENCE_FIELDS)
            assert all(value is None for value in conf.values()), conf
        assert grid_cells[PLUG_ROW]["confidence"]["measurement_quality"] == pytest.approx(0.9)
        assert grid_cells[PLUG_ROW]["confidence"]["event_association"] == pytest.approx(0.8)

        detail_conf = out["cell"]["cell"]["confidence"]
        assert all(value is None for value in detail_conf.values())
        components = out["cell"]["confidence_components"]
        assert all(value is None for value in components.values())
        assert "no point estimate (absent, not zero)" in out["cell"]["uncertainty_reasons"]
        assert "no justified bounds" in out["cell"]["uncertainty_reasons"]
        assert out["cell"]["cell"]["row_id"] == CURRENT_UNKNOWN_ROW

        row_cells = {c["row_id"]: c for c in out["row"]["cells"]}
        assert set(row_cells) == {CURRENT_UNKNOWN_ROW}
        assert all(
            value is None for value in row_cells[CURRENT_UNKNOWN_ROW]["confidence"].values()
        )
        assert out["row"]["cells"] == [out["cell"]["cell"]]

        assert {
            c["row_id"] for c in out["reader"]["known_contributions"]
        } == {PLUG_ROW}
        assert out["reader"]["known_contrib_w"] == pytest.approx(12.0)

        # Historical at= stays raw stored confidence.
        hist_cells = {c["row_id"]: c for c in out["historical"]["cells"]}
        assert hist_cells[CURRENT_UNKNOWN_ROW]["confidence"]["measurement_quality"] == pytest.approx(
            0.98
        )
        assert hist_cells[CURRENT_UNKNOWN_ROW]["confidence"]["event_association"] == pytest.approx(
            0.8
        )
    finally:
        db.close()

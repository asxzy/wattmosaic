"""dev.37 item 190: off-tree matrix cells must not look confirmed.

A matrix cell whose device/component row is not in the active topology tree
(or whose provenance is not the active triple) must not be presented as
``confirmed`` / ``confirmed_inferred`` in the current matrix view.  The
neutralisation happens at read time only: stored rows and history stay raw.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

from wattmosaic_engine.contracts import (
    Bounds,
    CellEvents,
    CellMapping,
    CellProvenance,
    CellTimestamps,
    CellVisual,
    ColumnNode,
    ConfidenceVectorV3,
    EstimateStatus,
    EvidenceRef,
    IdentifiabilityStatus,
    MappingCell,
    MappingStatus,
    Observability,
    RowKind,
    VersionTriple,
)
from wattmosaic_engine.mapping.projection import _cell_power
from wattmosaic_engine.mapping.service import MatrixFilters, MatrixService

AT = datetime(2026, 12, 27, 23, 10, tzinfo=UTC)
ACTIVE = VersionTriple(
    topology_version_id="topo-1386",
    mapping_version_id="map-292",
    model_set_id="mset-8bd7f0514944",
)


class _Source:
    def __init__(self, cells: list[MappingCell]) -> None:
        self._cells = list(cells)

    def fingerprint(self) -> str:
        return "fp"

    def page(self, filters: Any, *, page: int, page_size: int) -> list[MappingCell]:
        out = list(self._cells)
        for key, value in filters.items():
            if value is None:
                continue
            out = [c for c in out if _field(c, key) == str(value)]
        start = (max(1, page) - 1) * page_size
        return out[start : start + page_size]

    def cells_as_of(self, at: datetime) -> list[MappingCell]:
        return list(self._cells)

    def history(self, row_id: str, reader_id: str, row_kind: str | None = None) -> list[MappingCell]:
        return [c for c in self._cells if c.row_id == row_id and c.reader_id == reader_id]


def _field(cell: MappingCell, key: str) -> str:
    if key == "row_id":
        return cell.row_id
    if key == "reader_id":
        return cell.reader_id
    if key == "row_kind":
        return str(cell.row_kind)
    return ""


def _cell(
    row_id: str,
    reader_id: str,
    *,
    power_w: float | None = 120.0,
    topo: str = "topo-1386",
    mapping: str = "map-292",
    model: str = "mset-8bd7f0514944",
    row_kind: RowKind = RowKind.DEVICE,
    visual: CellVisual = CellVisual.CONFIRMED_INFERRED,
    mapping_status: MappingStatus = MappingStatus.CONFIRMED,
    observability: Observability = Observability.DIRECT,
    identifiability: IdentifiabilityStatus = IdentifiabilityStatus.IDENTIFIABLE,
    status: EstimateStatus = EstimateStatus.ESTIMATED,
    derived: bool = False,
) -> MappingCell:
    bounds = Bounds._point(float(power_w), "posterior") if power_w is not None else None
    return MappingCell(
        row_kind=row_kind,
        row_id=row_id,
        reader_id=reader_id,
        mapping=CellMapping(
            observability=observability,
            relation_type="direct_endpoint",
            mapping_status=mapping_status,
            valid_from=AT,
        ),
        power=_cell_power(
            measurement_status=status,
            estimated_power_w=power_w,
            bounds=bounds,
            standby_power_w=1.0,
        ),
        identifiability=identifiability,
        event_association=CellEvents(matched_event_count=3, confirmed_match_count=2),
        confidence=ConfidenceVectorV3(measurement_quality=0.9, event_association=0.8),
        provenance=CellProvenance(
            sources_used=["reader_measurement"],
            evidence_refs=[EvidenceRef(kind="observation", id=reader_id)],
            topology_version_id=topo,
            mapping_version_id=mapping,
            model_version_id=model,
        ),
        timestamps=CellTimestamps(first_observed_at=AT, last_observed_at=AT, updated_at=AT),
        visual=visual,
        derived=derived,
    )


def _snapshot(**overrides: Any) -> SimpleNamespace:
    data: dict[str, Any] = {
        "versions": ACTIVE,
        "stale_sources": [],
        "system_quality": SimpleNamespace(channels={}),
    }
    data.update(overrides)
    return SimpleNamespace(**data)


def _service(cells: list[MappingCell], placed: set[str], **kwargs: Any) -> MatrixService:
    return MatrixService(
        _Source(cells),
        versions=ACTIVE,
        placed_device_ids=frozenset(placed),
        **kwargs,
    )


def test_offtree_device_cell_is_not_confirmed_and_placed_cell_is_untouched() -> None:
    placed = _cell("dev_x", "r1", power_w=42.0)
    off_active = _cell("dev_y", "r1", power_w=77.0)
    off_old = _cell(
        "dev_z",
        "r1",
        power_w=88.0,
        topo="topo-220",
        mapping="map-30",
        visual=CellVisual.DIRECTLY_MEASURED,
        status=EstimateStatus.MEASURED,
        observability=Observability.DIRECT,
    )
    source = _Source([placed, off_active, off_old])
    service = MatrixService(source, versions=ACTIVE, placed_device_ids=frozenset({"dev_x"}))

    payload = service.payload(snapshot=_snapshot())
    by_row = {c.row_id: c for c in payload.cells}

    keep = by_row["dev_x"]
    assert keep.power.estimated_power_w == 42.0
    assert keep.power.bounds is not None
    assert keep.mapping.mapping_status == MappingStatus.CONFIRMED
    assert keep.mapping.observability == Observability.DIRECT
    assert keep.visual == CellVisual.CONFIRMED_INFERRED
    assert keep.identifiability == IdentifiabilityStatus.IDENTIFIABLE

    for row in ("dev_y", "dev_z"):
        cell = by_row[row]
        assert cell.mapping.mapping_status == MappingStatus.UNKNOWN, row
        assert cell.mapping.observability == Observability.UNKNOWN, row
        assert cell.visual == CellVisual.UNKNOWN, row
        assert cell.power.estimated_power_w is None, row
        assert cell.power.bounds is None, row
        assert str(cell.power.measurement_status) == "unknown", row
        assert cell.identifiability == IdentifiabilityStatus.INSUFFICIENT_EVIDENCE, row
        # Provenance is kept for audit, not displayed as current confirmation.
        assert cell.provenance.topology_version_id == (
            "topo-1386" if row == "dev_y" else "topo-220"
        )
        MappingCell.model_validate(cell.model_dump())

    # Stored rows are untouched: the source still holds confirmed raw cells.
    stored = {c.row_id: c for c in source.page({}, page=1, page_size=10)}
    assert stored["dev_y"].mapping.mapping_status == MappingStatus.CONFIRMED
    assert stored["dev_y"].power.estimated_power_w == 77.0
    assert stored["dev_z"].mapping.mapping_status == MappingStatus.CONFIRMED
    assert stored["dev_z"].power.estimated_power_w == 88.0

    # Without a placed set the off-tree neutralisation is not applied.
    untouched = _service([placed, off_active], set()).payload(snapshot=_snapshot())
    assert {c.row_id: c for c in untouched.cells}["dev_y"].mapping.mapping_status == MappingStatus.CONFIRMED


def test_offtree_neutralisation_skips_non_load_row_kinds() -> None:
    group = _cell("grp_1", "r1", power_w=None, row_kind=RowKind.GROUP, status=EstimateStatus.UNKNOWN,
                  mapping_status=MappingStatus.PROVISIONAL,
                  visual=CellVisual.GROUP_ONLY, identifiability=IdentifiabilityStatus.GROUP_IDENTIFIABLE)
    summary = _cell("summary", "r1", row_kind=RowKind.SUMMARY, derived=True)
    profile = _cell("unknown_1", "r1", row_kind=RowKind.UNKNOWN_PROFILE)
    residual = _cell("resid_r1", "r1", row_kind=RowKind.READER_RESIDUAL)
    off = _cell("dev_off", "r1")
    payload = _service([group, summary, profile, residual, off], {"dev_x"}).payload(snapshot=_snapshot())
    by_row = {c.row_id: c for c in payload.cells}
    assert by_row["grp_1"].mapping.mapping_status == MappingStatus.PROVISIONAL
    assert by_row["summary"].power.estimated_power_w == 120.0
    assert by_row["unknown_1"].power.estimated_power_w == 120.0
    assert by_row["resid_r1"].power.estimated_power_w == 120.0
    assert by_row["dev_off"].power.estimated_power_w is None


def test_offtree_drilldowns_neutralise_current_cell_and_keep_raw_history() -> None:
    old = _cell("dev_off", "r1", power_w=50.0, topo="topo-220", mapping="map-30")
    cur = _cell("dev_off", "r1", power_w=60.0)
    service = _service([old, cur], {"dev_x"})
    detail = service.cell_detail("dev_off", "r1", snapshot=_snapshot())
    assert detail.cell.power.estimated_power_w is None
    assert detail.cell.mapping.mapping_status == MappingStatus.UNKNOWN
    assert detail.cell.visual == CellVisual.UNKNOWN
    # History remains raw stored evidence.
    assert [h.power.estimated_power_w for h in detail.mapping_history] == [50.0, 60.0]

    row = service.row_detail("dev_off", snapshot=_snapshot())
    assert all(c.power.estimated_power_w is None for c in row.cells)
    assert all(c.mapping.mapping_status == MappingStatus.UNKNOWN for c in row.cells)

    reader = service.reader_detail("r1", snapshot=_snapshot())
    assert reader.known_contrib_w is None
    assert reader.known_contributions == []


def test_offtree_neutralised_without_snapshot_and_historical_at_is_raw() -> None:
    off = _cell("dev_off", "r1", power_w=60.0)
    service = _service([off], {"dev_x"})
    payload = service.payload()
    assert payload.cells[0].power.estimated_power_w is None
    assert payload.cells[0].mapping.mapping_status == MappingStatus.UNKNOWN
    historical = service.payload(MatrixFilters(at=AT))
    assert historical.cells[0].power.estimated_power_w == 60.0
    assert historical.cells[0].mapping.mapping_status == MappingStatus.CONFIRMED


def _columns() -> list[ColumnNode]:
    return [
    ]


def test_reader_totals_include_every_column_leaf_including_vec_readers() -> None:
    placed = _cell("dev_x", "r1", power_w=42.0)
    columns = [
        ColumnNode(node_id="r1", level="L4", kind="reader", label="Reader 1", reader_id="r1"),
        ColumnNode(node_id="vec_1_l1", level="L4", kind="reader", label="vec 1 l1", reader_id="vec_1_l1"),
        ColumnNode(node_id="vec_1_l2", level="L4", kind="reader", label="vec 1 l2", reader_id="vec_1_l2"),
    ]
    service = _service([placed], {"dev_x"}, columns=columns)
    payload = service.payload()
    assert set(payload.reader_totals) == {"r1", "vec_1_l1", "vec_1_l2"}
    for vec in ("vec_1_l1", "vec_1_l2"):
        summary = payload.reader_totals[vec]
        assert summary.measured_w is None
        assert summary.known_contrib_w is None
        assert summary.residual_w is None
        assert summary.unknown_w is None
    snap = _snapshot(
        versions=ACTIVE,
        reader_measurements=[],
        residual_estimates=[],
    )
    snap_payload = service.payload(snapshot=snap)
    assert {"r1", "vec_1_l1", "vec_1_l2"} <= set(snap_payload.reader_totals)
    assert snap_payload.reader_totals["vec_1_l1"].measured_w is None

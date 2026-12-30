"""dev.48 Engine B: cell drill payload is bounded and reports additive totals.

Live dev.47 ``GET /matrix/cells/{row}/{reader}`` serialized every stored
history row (dock_mop: 8,267 rows, 12.75 MB, 2.84 s) and every status-change
contradiction (1,801 entries).  The serialized ``CellDetail`` is now bounded:
``mapping_history`` keeps the newest 50 rows in chronological order and
``contradictions`` keeps the newest 200 entries, with additive
``mapping_history_total`` / ``contradictions_total`` counts of the full
history (contract 4.5.0).  Small histories and the raw store history stay
unchanged.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from wattmosaic_engine import contracts
from wattmosaic_engine.contracts import (
    CellDetail,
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
    VersionTriple,
)
from wattmosaic_engine.mapping.service import (
    CONTRADICTIONS_LIMIT,
    MAPPING_HISTORY_LIMIT,
    MatrixService,
)

T0 = datetime(2026, 12, 29, 18, 0, tzinfo=UTC)
ACTIVE = VersionTriple(
    topology_version_id="topo-1",
    mapping_version_id="map-1",
    model_set_id="mset-1",
)


class _Source:
    def __init__(self, cells: list[MappingCell]) -> None:
        self._cells = list(cells)
        self.history_calls = 0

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

    def history(
        self, row_id: str, reader_id: str, row_kind: str | None = None
    ) -> list[MappingCell]:
        self.history_calls += 1
        return [
            c
            for c in self._cells
            if c.row_id == row_id
            and c.reader_id == reader_id
            and (row_kind is None or str(c.row_kind) == row_kind)
        ]


def _field(cell: MappingCell, key: str) -> str:
    if key == "row_id":
        return cell.row_id
    if key == "reader_id":
        return cell.reader_id
    if key == "row_kind":
        return str(cell.row_kind)
    return ""


def _cell(
    index: int,
    *,
    status: MappingStatus = MappingStatus.CONFIRMED,
    at: datetime | None = None,
) -> MappingCell:
    stamp = at or (T0 + timedelta(seconds=index))
    return MappingCell(
        row_kind="device",
        row_id="dev_dock",
        reader_id="main",
        mapping=CellMapping(
            observability=Observability.DIRECT,
            relation_type=None,
            mapping_status=status,
            valid_from=T0,
        ),
        power=CellPower(
            measurement_status=EstimateStatus.ESTIMATED,
            estimated_power_w=float(index),
        ),
        identifiability=IdentifiabilityStatus.IDENTIFIABLE,
        event_association=CellEvents(matched_event_count=1, confirmed_match_count=1),
        confidence=ConfidenceVectorV3(measurement_quality=0.9),
        provenance=CellProvenance(
            topology_version_id="topo-1",
            mapping_version_id="map-1",
            model_version_id="mset-1",
        ),
        timestamps=CellTimestamps(
            first_observed_at=stamp, last_observed_at=stamp, updated_at=stamp
        ),
        visual=CellVisual.CONFIRMED_INFERRED,
    )


def test_contract_4_5_0_exposes_additive_cell_detail_totals() -> None:
    assert contracts.CONTRACT_VERSION == "4.5.0"
    # Defaults keep explicit old-style construction valid and mean "unknown".
    detail = CellDetail(cell=_cell(0))
    assert detail.mapping_history_total == 0
    assert detail.contradictions_total == 0
    assert MAPPING_HISTORY_LIMIT == 50
    assert CONTRADICTIONS_LIMIT == 200


def test_small_history_is_unchanged_with_additive_totals() -> None:
    first = _cell(0, at=T0)
    second = _cell(1, status=MappingStatus.PROVISIONAL, at=T0 + timedelta(minutes=5))
    service = MatrixService(_Source([first, second]), versions=ACTIVE)

    detail = service.cell_detail("dev_dock", "main")
    assert [c.power.estimated_power_w for c in detail.mapping_history] == [0.0, 1.0]
    assert detail.mapping_history[0] == first
    assert detail.mapping_history[1] == second
    assert detail.mapping_history_total == 2
    assert detail.contradictions == [
        {
            "at": first.timestamps.updated_at.isoformat(),
            "from": "confirmed",
            "to": "provisional",
        }
    ]
    assert detail.contradictions_total == 1
    # Additive keys are serialized and small payloads keep their shape.
    dumped = detail.model_dump(mode="json")
    assert dumped["mapping_history_total"] == 2
    assert dumped["contradictions_total"] == 1


def test_large_history_is_bounded_to_newest_rows_with_totals() -> None:
    rows = 600
    cells = [_cell(i) for i in range(rows - 1)]
    cells.append(_cell(rows - 1, status=MappingStatus.PROVISIONAL))
    service = MatrixService(_Source(cells), versions=ACTIVE)

    detail = service.cell_detail("dev_dock", "main")
    assert len(detail.mapping_history) == MAPPING_HISTORY_LIMIT == 50
    assert detail.mapping_history_total == rows
    # Chronological order of the newest N rows: oldest of the slice first.
    assert [c.power.estimated_power_w for c in detail.mapping_history] == [
        float(i) for i in range(rows - 50, rows)
    ]
    assert detail.cell.power.estimated_power_w == float(rows - 1)
    # 599 previous CONFIRMED rows differ from the current PROVISIONAL cell.
    assert detail.contradictions_total == rows - 1
    assert len(detail.contradictions) == CONTRADICTIONS_LIMIT == 200
    assert detail.contradictions[0]["at"] == cells[
        rows - 1 - CONTRADICTIONS_LIMIT
    ].timestamps.updated_at.isoformat()
    # Newest entries of the contradiction scan are kept in order.
    assert detail.contradictions[-1]["at"] == cells[rows - 2].timestamps.updated_at.isoformat()
    assert all(c["to"] == "provisional" for c in detail.contradictions)


def test_empty_store_returns_honest_empty_detail_with_zero_totals() -> None:
    service = MatrixService(_Source([]), versions=ACTIVE)
    detail = service.cell_detail("dev_dock", "main")
    assert detail.cell.power.estimated_power_w is None
    assert detail.mapping_history == []
    assert detail.mapping_history_total == 0
    assert detail.contradictions == []
    assert detail.contradictions_total == 0
    assert detail.uncertainty_reasons

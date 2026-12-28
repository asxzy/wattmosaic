"""dev.36 stale matrix cells: current-view cells must not show stale numbers.

A cell whose provenance differs from the active topology/mapping/model
versions, or whose reader is stale/missing right now, is evidence from an
older view.  The current matrix view neutralises it (no watts, no bounds,
``unknown`` + ``insufficient_evidence``) while preserving its mapping status,
lifecycle, visual and provenance, and while leaving stored history untouched.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from wattmosaic_engine.contracts import (
    Bounds,
    CellEvents,
    CellMapping,
    CellProvenance,
    CellTimestamps,
    CellVisual,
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
from wattmosaic_engine.core.mapping_api import MappingApiMixin
from wattmosaic_engine.mapping.projection import _cell_power
from wattmosaic_engine.mapping.service import (
    MatrixFilters,
    MatrixService,
    decode_cell,
)

AT = datetime(2026, 12, 27, 23, 10, tzinfo=UTC)
ACTIVE = VersionTriple(
    topology_version_id="topo-1386",
    mapping_version_id="map-292",
    model_set_id="mset-8bd7f0514944",
)
REPO_ROOT = Path(__file__).resolve().parents[2]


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

    def history(self, row_id: str, reader_id: str, row_kind: str | None = None) -> list[MappingCell]:
        self.history_calls += 1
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
    power_w: float | None,
    topo: str = "topo-1386",
    mapping: str = "map-292",
    model: str | None = "mset-8bd7f0514944",
    row_kind: RowKind = RowKind.DEVICE,
    visual: CellVisual = CellVisual.CONFIRMED_INFERRED,
    mapping_status: MappingStatus = MappingStatus.CONFIRMED,
    observability: Observability = Observability.DIRECT,
    identifiability: IdentifiabilityStatus = IdentifiabilityStatus.IDENTIFIABLE,
    status: EstimateStatus = EstimateStatus.ESTIMATED,
    derived: bool = False,
) -> MappingCell:
    bounds = None
    if power_w is not None:
        bounds = Bounds._point(float(power_w), "posterior")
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
            uncertainty_w=0.5,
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


def _service(cells: list[MappingCell], *, versions: Any = ACTIVE) -> MatrixService:
    return MatrixService(_Source(cells), versions=versions)


def test_older_version_cell_is_neutralised_current_cell_unchanged() -> None:
    current = _cell("dev_current", "r1", power_w=10.0)
    old_topo = _cell("dev_old_topo", "r1", power_w=227.0, topo="topo-220")
    old_map = _cell("dev_old_map", "r2", power_w=0.0, mapping="map-30")
    old_model = _cell("dev_old_model", "r3", power_w=5.0, model="mset-e3b0c44298fc")
    payload = _service([current, old_topo, old_map, old_model]).payload(snapshot=_snapshot())
    by_row = {c.row_id: c for c in payload.cells}

    keep = by_row["dev_current"]
    assert keep.power.estimated_power_w == 10.0
    assert keep.power.bounds is not None
    assert keep.identifiability == IdentifiabilityStatus.IDENTIFIABLE

    for row in ("dev_old_topo", "dev_old_map", "dev_old_model"):
        cell = by_row[row]
        assert cell.power.estimated_power_w is None, row
        assert cell.power.bounds is None, row
        assert cell.power.measurement_status == EstimateStatus.UNKNOWN, row
        assert cell.identifiability == IdentifiabilityStatus.INSUFFICIENT_EVIDENCE, row
        # Mapping/visual/lifecycle/provenance are preserved for audit.
        assert cell.mapping.mapping_status == MappingStatus.CONFIRMED, row
        assert cell.mapping.observability == Observability.DIRECT, row
        assert cell.visual == CellVisual.CONFIRMED_INFERRED, row
        assert cell.provenance.topology_version_id == (
            "topo-220" if row == "dev_old_topo" else "topo-1386"
        ), row
        assert cell.event_association.matched_event_count == 3, row
        assert cell.power.standby_power_w == 1.0, row


def test_stale_or_missing_reader_cell_is_neutralised_even_when_versions_current() -> None:
    fresh = _cell("dev_fresh", "fresh", power_w=12.0)
    stale = _cell("dev_stale", "stale_r", power_w=227.0)
    missing = _cell("dev_missing", "missing_r", power_w=0.0)
    snapshot = _snapshot(
        stale_sources=["stale_r: missing_sample"],
        system_quality=SimpleNamespace(
            channels={
                "fresh": {"status": "good"},
                "stale_r": {"status": "good"},
                "missing_r": {"status": "missing"},
            }
        ),
    )
    payload = _service([fresh, stale, missing]).payload(snapshot=snapshot)
    by_row = {c.row_id: c for c in payload.cells}

    assert by_row["dev_fresh"].power.estimated_power_w == 12.0
    assert by_row["dev_fresh"].power.bounds is not None
    for row in ("dev_stale", "dev_missing"):
        cell = by_row[row]
        assert cell.power.estimated_power_w is None, row
        assert cell.power.bounds is None, row
        assert cell.power.measurement_status == EstimateStatus.UNKNOWN, row
        assert cell.identifiability == IdentifiabilityStatus.INSUFFICIENT_EVIDENCE, row


def test_payload_with_snapshot_emits_active_model_set_and_stale_sources() -> None:
    payload = _service([_cell("dev_a", "r1", power_w=10.0)]).payload(
        snapshot=_snapshot(stale_sources=["r9: missing_sample"])
    )
    assert payload.versions.model_set_id == "mset-8bd7f0514944"
    assert payload.versions.model_set_id != "mset-unknown"
    assert payload.versions.topology_version_id == "topo-1386"
    assert payload.versions.mapping_version_id == "map-292"
    assert payload.stale_sources == ["r9: missing_sample"]


def test_historical_at_view_and_stored_history_remain_untouched() -> None:
    old = _cell("dev_old", "r1", power_w=227.0, topo="topo-220", mapping="map-30")
    source = _Source([old])
    service = MatrixService(source, versions=ACTIVE)
    payload = service.payload(MatrixFilters(at=AT), snapshot=_snapshot())
    assert payload.cells[0].power.estimated_power_w == 227.0
    assert payload.cells[0].power.bounds is not None
    assert payload.cells[0].identifiability == IdentifiabilityStatus.IDENTIFIABLE
    # The stored cells are never rewritten by a current-view read.
    assert source.page({}, page=1, page_size=10)[0].power.estimated_power_w == 227.0


def test_drilldown_neutralises_current_cell_but_keeps_raw_history() -> None:
    old = _cell("dev_old", "r1", power_w=227.0, topo="topo-220", mapping="map-30")
    source = _Source([old])
    service = MatrixService(source, versions=ACTIVE)

    raw_detail = service.cell_detail("dev_old", "r1")
    assert raw_detail.cell.power.estimated_power_w == 227.0

    detail = service.cell_detail("dev_old", "r1", snapshot=_snapshot())
    assert detail.cell.power.estimated_power_w is None
    assert detail.cell.power.bounds is None
    assert detail.cell.identifiability == IdentifiabilityStatus.INSUFFICIENT_EVIDENCE
    # mapping_history is stored history: never rewritten.
    assert detail.mapping_history[0].power.estimated_power_w == 227.0

    row = service.row_detail("dev_old", snapshot=_snapshot())
    assert all(c.power.estimated_power_w is None for c in row.cells)

    reader = service.reader_detail("r1", snapshot=_snapshot())
    assert reader.known_contributions == []
    assert reader.known_contrib_w is None


def test_summary_and_group_only_cells_stay_valid_when_neutralised() -> None:
    summary = _cell(
        "summary",
        "r1",
        power_w=50.0,
        row_kind=RowKind.SUMMARY,
        topo="topo-220",
        mapping="map-30",
        derived=True,
    )
    group = _cell(
        "dev_group",
        "r1",
        power_w=20.0,
        topo="topo-220",
        mapping="map-30",
        identifiability=IdentifiabilityStatus.GROUP_IDENTIFIABLE,
    )
    not_obs = _cell(
        "dev_no",
        "r2",
        power_w=None,
        topo="topo-220",
        mapping="map-30",
        observability=Observability.NOT_OBSERVABLE,
        identifiability=IdentifiabilityStatus.INSUFFICIENT_EVIDENCE,
        status=EstimateStatus.UNKNOWN,
    )
    payload = _service([summary, group, not_obs]).payload(snapshot=_snapshot())
    by_row = {c.row_id: c for c in payload.cells}
    assert by_row["summary"].derived is True
    assert by_row["summary"].power.estimated_power_w is None
    assert by_row["summary"].power.bounds is None
    for row in ("summary", "dev_group", "dev_no"):
        cell = by_row[row]
        assert cell.power.estimated_power_w is None, row
        assert cell.power.bounds is None, row
        assert cell.identifiability == IdentifiabilityStatus.INSUFFICIENT_EVIDENCE, row
        # Revalidating proves the contract accepts the neutralised shape.
        MappingCell.model_validate(cell.model_dump())


class _Facade(MappingApiMixin):
    def __init__(self, service: MatrixService, snapshot: Any) -> None:
        self._service = service
        self._snapshot = snapshot

    def _matrix_service(self, *, columns: Any = None, rows: Any = None) -> MatrixService:
        return self._service

    def _v3_snapshot(self) -> Any:
        return self._snapshot

    def _matrix_version_id(self) -> str:
        return "map-292"

    def _matrix_versions(self) -> dict[str, Any]:
        return MappingApiMixin._matrix_versions(self)


def test_mixin_matrix_versions_uses_active_model_set_not_unknown() -> None:
    facade = _Facade(
        MatrixService(_Source([]), versions=ACTIVE),
        _snapshot(),
    )
    facade.version_service = SimpleNamespace(current=lambda: ACTIVE)
    versions = facade._matrix_versions()
    assert versions["model_set_id"] == "mset-8bd7f0514944"
    assert versions["model_set_id"] != "mset-unknown"

    # Without any service context it still prefers a registry if present.
    facade2 = _Facade(MatrixService(_Source([]), versions=ACTIVE), _snapshot())
    facade2.model_registry_v3 = SimpleNamespace(model_set_id="mset-8bd7f0514944")
    assert facade2._matrix_versions()["model_set_id"] == "mset-8bd7f0514944"


def test_mixin_current_view_matches_direct_service_and_panel_payload() -> None:
    old = _cell(
        "dev_auto_upper_laundry_upper_laundry_pot_lights",
        "refoss_sub_panel_main_floor_bidet",
        power_w=226.97900000000004,
        topo="topo-220",
        mapping="map-30",
    )
    fresh = _cell("dev_fresh", "fresh_r", power_w=10.0)
    snapshot = _snapshot(stale_sources=["other: missing_sample"])
    service = MatrixService(_Source([old, fresh]), versions=ACTIVE)
    facade = _Facade(service, snapshot)
    payload = facade.matrix_payload()
    by_row = {c.row_id: c for c in payload.cells}
    assert by_row["dev_auto_upper_laundry_upper_laundry_pot_lights"].power.estimated_power_w is None
    assert by_row["dev_auto_upper_laundry_upper_laundry_pot_lights"].power.bounds is None
    assert by_row["dev_fresh"].power.estimated_power_w == 10.0
    assert payload.versions.model_set_id == "mset-8bd7f0514944"
    assert payload.stale_sources == ["other: missing_sample"]

    # The facade's current cell drill neutralises the stale cell, while the
    # explicit historical drill remains raw.
    detail = facade.matrix_cell_detail(
        "dev_auto_upper_laundry_upper_laundry_pot_lights",
        "refoss_sub_panel_main_floor_bidet",
    )
    assert detail.cell.power.estimated_power_w is None
    assert detail.mapping_history[0].power.estimated_power_w == 226.97900000000004


def test_dev30_fixture_rules_neutralise_all_numeric_and_stale_cells() -> None:
    matrix = json.loads(
        (REPO_ROOT / "tests/fixtures/v3_live_dev30_2026-12-27/matrix.json").read_text()
    )
    snapshot = json.loads(
        (REPO_ROOT / "tests/fixtures/v3_live_dev30_2026-12-27/snapshot.json").read_text()
    )
    cells = [decode_cell(c) for c in matrix["cells"]]
    snap = SimpleNamespace(
        versions=VersionTriple.model_validate(snapshot["versions"]),
        stale_sources=snapshot["stale_sources"],
        system_quality=SimpleNamespace(channels=snapshot["system_quality"]["channels"]),
    )
    payload = MatrixService(_Source(cells), versions=ACTIVE).payload(snapshot=snap)
    assert payload.versions.model_set_id == "mset-8bd7f0514944"
    assert all(c.power.estimated_power_w is None for c in payload.cells)
    assert all(c.power.bounds is None for c in payload.cells)
    assert all(str(c.power.measurement_status) == "unknown" for c in payload.cells)
    assert all(str(c.identifiability) == "insufficient_evidence" for c in payload.cells)
    assert all(c.provenance.mapping_version_id for c in payload.cells)
    # No raw history rows are touched (same objects still carry the raw watts).
    assert any(c.power.estimated_power_w is not None for c in cells)

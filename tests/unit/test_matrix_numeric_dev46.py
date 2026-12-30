"""dev.46 A2: matrix cells carry confirmed numeric estimates; drills share one view.

Live 0.3.0-dev.45 shape: `/snapshot` publishes 7 confirmed numeric estimated
lights and measured plugs, yet `/matrix` cells for those devices were null
because `materialise_cells` suppressed any point on an unconfirmed mapping and
the read layer neutralised cells written under older versions.  The grid's
"Now" column therefore showed watts beside null cells.

Rule pinned here: a *confirmed numeric* ``DeviceEstimate`` (point present,
status ESTIMATED/MEASURED, identifiability IDENTIFIABLE, no unavailable reason,
not provisional) gets the point on its cell(s).  The mapping block stays
honest: an unconfirmed mapping remains PROVISIONAL/UNKNOWN with non-direct
observability (INFERRED) and a non-unknown visual; it is never fabricated as
CONFIRMED.  Placeholder and group-member rows never carry a point.  Dev.44 E3
stays: a non-numeric cell has no stale point-only bounds/identifiability.

Grid, cell/reader/row drills are generated from one cached current view keyed
by snapshot identity + active versions + cell-write fingerprint/reset
generation.  Drills under the same snapshot never re-read changed held
readings; a new snapshot updates both.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from wattmosaic_engine.contracts import (
    Bounds,
    CellEvents,
    CellMapping,
    CellPower,
    CellProvenance,
    CellTimestamps,
    CellVisual,
    ConfidenceVectorV3,
    DeviceEstimate,
    EdgeEvidence,
    EdgeLifecycleV3,
    EstimateStatus,
    EventGroupStatus,
    IdentifiabilityStatus,
    InferenceMethod,
    JointInferenceResult,
    MappingCell,
    MappingEdge,
    MappingStatus,
    Observability,
    RowKind,
    VersionTriple,
)
from wattmosaic_engine.contracts.foundation import _BOUNDS_ALLOW_POINT
from wattmosaic_engine.core.mapping_api import MappingApiMixin
from wattmosaic_engine.electrical.operator import (
    build_observation_operator,
    clear_operator_cache,
)
from wattmosaic_engine.mapping.projection import materialise_cells
from wattmosaic_engine.mapping.service import MatrixService

from tests.support.fakes import FakeTopology

NOW = datetime(2026, 12, 29, 22, 55, 47, tzinfo=UTC)
ACTIVE = VersionTriple(
    topology_version_id="topo-1880",
    mapping_version_id="map-366",
    model_set_id="mset-bb7f02d2bfbe",
)
OLD = VersionTriple(
    topology_version_id="topo-1878",
    mapping_version_id="map-365",
    model_set_id="mset-8bd7f0514944",
)
READERS = ["refoss_main_panel_l1", "refoss_main_panel_lights_ct1", "refoss_main_panel_lights_ct2", "plug_2b1a8126a74b6d8e4baab1d4ac93c8bf"]


@contextmanager
def _allow_point() -> Iterator[None]:
    token = _BOUNDS_ALLOW_POINT.set(True)
    try:
        yield
    finally:
        _BOUNDS_ALLOW_POINT.reset(token)


def _point_bounds(value: float) -> Bounds:
    return Bounds._point(float(value), "posterior")


def _edge(subject: str, reader: str, lifecycle: EdgeLifecycleV3) -> MappingEdge:
    return MappingEdge(
        mapping_edge_id=f"m::{subject}->{reader}",
        subject_kind="device",
        subject_id=subject,
        endpoint_id=reader,
        observability=Observability.DIRECT,
        lifecycle=lifecycle,
        declared_by="user",
        evidence=EdgeEvidence(),
        valid_from=NOW,
    )


class _View:
    def __init__(self, edges: list[MappingEdge]) -> None:
        self._edges = tuple(edges)
        self._pairs = {
            (e.subject_kind, e.subject_id): e.endpoint_id
            for e in self._edges
            if str(getattr(e.lifecycle, "value", e.lifecycle)) not in ("retired", "rejected")
        }

    def edges(self) -> tuple[MappingEdge, ...]:
        return self._edges

    def most_specific_reader(self, subject: tuple[str, str]) -> str | None:
        return self._pairs.get(subject)

    def edge_lifecycle(self, subject: tuple[str, str]) -> Any:
        for edge in self._edges:
            if (edge.subject_kind, edge.subject_id) == subject:
                return edge.lifecycle
        return None

    def subjects_on(self, reader: str) -> tuple[tuple[str, str], ...]:
        return tuple(sorted(s for s, r in self._pairs.items() if r == reader))


def _estimate(
    subject_id: str,
    point_w: float | None,
    *,
    status: EstimateStatus = EstimateStatus.ESTIMATED,
    ident: IdentifiabilityStatus = IdentifiabilityStatus.IDENTIFIABLE,
    group_id: str | None = None,
    reader: str = "refoss_main_panel_lights_ct1",
    provisional: bool = False,
    unavailable_reason: str | None = None,
    versions: VersionTriple = ACTIVE,
) -> DeviceEstimate:
    with _allow_point():
        bounds = (
            _point_bounds(point_w)
            if point_w is not None
            else Bounds(lower_w=0.0, upper_w=None, basis="posterior")
        )
        return DeviceEstimate(
            subject_kind="device",
            subject_id=subject_id,
            point_w=point_w,
            bounds=bounds,
            status=status,
            identifiability=ident,
            group_id=group_id,
            method=(
                InferenceMethod.DIRECT_READING
                if status is EstimateStatus.MEASURED
                else InferenceMethod.JOINT_DELTA
            ),
            confidence=ConfidenceVectorV3(),
            source_reader_ids=[reader],
            evidence_refs=[],
            versions=versions,
            updated_at=NOW,
            provisional=provisional,
            unavailable_reason=unavailable_reason,
        )


def _result(estimates: list[DeviceEstimate]) -> JointInferenceResult:
    return JointInferenceResult(
        result_id="dev46",
        status=EventGroupStatus.CONFIRMED,
        device_estimates=estimates,
        group_estimates=[],
        unknown_estimates=[],
        candidates=[],
        matches={},
        residual_w_by_reader={},
        versions=ACTIVE,
        computed_at=NOW,
    )


def _operator_for(subject: str, lifecycle: EdgeLifecycleV3) -> tuple[Any, _View]:
    clear_operator_cache()
    topology = FakeTopology.from_tree(
        {"refoss_main_panel_l1": {"refoss_main_panel_lights_ct1": {}}}
    )
    view = _View([_edge(subject, "refoss_main_panel_lights_ct1", lifecycle)])
    operator = build_observation_operator(
        topology,
        view,
        None,
        ["refoss_main_panel_l1", "refoss_main_panel_lights_ct1"],
        [("device", subject)],
        NOW,
    )
    return operator, view


def _project(
    subject: str,
    estimate: DeviceEstimate,
    lifecycle: EdgeLifecycleV3,
) -> list[MappingCell]:
    operator, view = _operator_for(subject, lifecycle)
    cells, _, _ = materialise_cells(operator, _result([estimate]), view, {}, None)
    return [c for c in cells if c.row_id == subject]


def _project_duck(
    subject: str,
    estimate: Any,
    lifecycle: EdgeLifecycleV3,
) -> list[MappingCell]:
    operator, view = _operator_for(subject, lifecycle)
    result = SimpleNamespace(
        device_estimates=[estimate],
        group_estimates=[],
        unknown_estimates=[],
        versions=ACTIVE,
    )
    cells, _, _ = materialise_cells(operator, result, view, {}, None)
    return [c for c in cells if c.row_id == subject]


# --------------------------------------------------------------------------- #
# Fix 1 — projection rule.
# --------------------------------------------------------------------------- #


def test_confirmed_numeric_estimate_on_provisional_mapping_emits_point() -> None:
    est = _estimate(
        "shower",
        21.644,
        reader="refoss_main_panel_lights_ct1",
    )
    cells = _project(
        "shower", est, EdgeLifecycleV3.PROVISIONAL
    )
    assert cells, "subject must have a cell on the mapped reader"
    source = next(c for c in cells if c.reader_id == "refoss_main_panel_lights_ct1")
    assert source.power.estimated_power_w == pytest.approx(21.644)
    assert source.power.measurement_status == EstimateStatus.ESTIMATED
    assert source.power.bounds is not None
    assert source.power.bounds.lower_w == pytest.approx(21.644)
    assert source.identifiability == IdentifiabilityStatus.IDENTIFIABLE
    # Mapping stays honest: not fabricated CONFIRMED/DIRECT.
    assert source.mapping.mapping_status == MappingStatus.PROVISIONAL
    assert source.mapping.observability != Observability.DIRECT
    assert source.mapping.observability != Observability.UNKNOWN
    assert source.visual != CellVisual.UNKNOWN
    # Ancestor reader propagation stays only for the confirmed-cell rule.
    for ancestor in (c for c in cells if c.reader_id != "refoss_main_panel_lights_ct1"):
        assert ancestor.power.estimated_power_w is None


def test_confirmed_mapping_confirmed_numeric_keeps_direct_visual() -> None:
    est = _estimate("vanity", 80.9315)
    cells = _project("vanity", est, EdgeLifecycleV3.CONFIRMED)
    direct = next(c for c in cells if c.reader_id == "refoss_main_panel_lights_ct1")
    assert direct.mapping.mapping_status == MappingStatus.CONFIRMED
    assert direct.mapping.observability == Observability.DIRECT
    assert direct.visual == CellVisual.CONFIRMED_INFERRED
    assert direct.power.estimated_power_w == pytest.approx(80.9315)


def test_placeholder_estimate_stays_null_without_stale_point_claims() -> None:
    est = _estimate(
        "placeholder",
        None,
        status=EstimateStatus.UNKNOWN,
        ident=IdentifiabilityStatus.INSUFFICIENT_EVIDENCE,
        unavailable_reason="shared_ct_mapping_unconfirmed",
    )
    cells = _project("placeholder", est, EdgeLifecycleV3.PROVISIONAL)
    assert cells
    for cell in cells:
        assert cell.power.estimated_power_w is None
        assert cell.power.bounds is None
        assert cell.power.measurement_status == EstimateStatus.UNKNOWN
        assert cell.identifiability == IdentifiabilityStatus.INSUFFICIENT_EVIDENCE


def test_provisional_or_reasoned_numeric_never_surfaces() -> None:
    for est in (
        _estimate("prov", 90.0, provisional=True),
        _estimate(
            "reasoned",
            90.0,
            unavailable_reason="scene_estimate",
        ),
    ):
        cells = _project(est.subject_id, est, EdgeLifecycleV3.PROVISIONAL)
        if cells:
            assert all(c.power.estimated_power_w is None for c in cells), est.subject_id
    # A duck estimate claiming NON_IDENTIFIABLE despite a point (the contract
    # forbids constructing this) must still be suppressed by the projection.
    duck = SimpleNamespace(
        subject_id="nonident",
        subject_kind="device",
        point_w=90.0,
        bounds={"lower_w": 0.0, "upper_w": 90.0, "basis": "posterior"},
        status="estimated",
        identifiability="non_identifiable",
        group_id=None,
        method="joint_delta",
        provisional=False,
        unavailable_reason=None,
        source_reader_ids=["refoss_main_panel_lights_ct1"],
        evidence_refs=[],
        versions=ACTIVE,
        updated_at=NOW,
    )
    cells = _project_duck("nonident", duck, EdgeLifecycleV3.PROVISIONAL)
    assert cells
    assert all(c.power.estimated_power_w is None for c in cells)


def test_group_member_never_carries_a_point_even_with_a_duck_value() -> None:
    est = _estimate("member", 90.0, group_id="grp-1")
    cells = _project("member", est, EdgeLifecycleV3.CONFIRMED)
    assert cells
    for cell in cells:
        assert cell.power.estimated_power_w is None
        assert cell.group_id == "grp-1"


# --------------------------------------------------------------------------- #
# Fix 1 read layer — live-shaped old/neutralised cells get confirmed numeric.
# --------------------------------------------------------------------------- #


def _cell(
    row_id: str,
    reader_id: str,
    *,
    power_w: float | None,
    mapping_status: MappingStatus = MappingStatus.CONFIRMED,
    observability: Observability = Observability.DIRECT,
    visual: CellVisual = CellVisual.CONFIRMED_INFERRED,
    status: EstimateStatus = EstimateStatus.ESTIMATED,
    ident: IdentifiabilityStatus = IdentifiabilityStatus.IDENTIFIABLE,
    versions: VersionTriple = ACTIVE,
    group_id: str | None = None,
    row_kind: RowKind = RowKind.DEVICE,
) -> MappingCell:
    with _allow_point():
        return _build_cell(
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


def _build_cell(
    row_id: str,
    reader_id: str,
    *,
    power_w: float | None,
    mapping_status: MappingStatus,
    observability: Observability,
    visual: CellVisual,
    status: EstimateStatus,
    ident: IdentifiabilityStatus,
    versions: VersionTriple,
    group_id: str | None,
    row_kind: RowKind,
) -> MappingCell:
    bounds = _point_bounds(power_w) if power_w is not None else None
    power = CellPower(
        measurement_status=status,
        estimated_power_w=power_w,
        bounds=bounds,
    )
    return MappingCell(
        row_kind=row_kind,
        row_id=row_id,
        reader_id=reader_id,
        mapping=CellMapping(
            observability=observability,
            relation_type="direct_endpoint" if observability is Observability.DIRECT else None,
            mapping_status=mapping_status,
            valid_from=NOW,
        ),
        power=power,
        identifiability=ident,
        group_id=group_id,
        event_association=CellEvents(),
        confidence=ConfidenceVectorV3(),
        provenance=CellProvenance(
            topology_version_id=versions.topology_version_id,
            mapping_version_id=versions.mapping_version_id,
            model_version_id=versions.model_set_id,
        ),
        timestamps=CellTimestamps(first_observed_at=NOW, last_observed_at=NOW, updated_at=NOW),
        visual=visual,
    )


class _Source:
    def __init__(self, cells: list[MappingCell]) -> None:
        self._cells = list(cells)

    def fingerprint(self) -> str:
        return "fp-dev46"

    def page(self, filters: Any, *, page: int, page_size: int) -> list[MappingCell]:
        out = list(self._cells)
        for key, value in filters.items():
            if value is None:
                continue
            if key == "row_id":
                out = [c for c in out if c.row_id == str(value)]
            elif key == "reader_id":
                out = [c for c in out if c.reader_id == str(value)]
            elif key == "row_kind":
                out = [c for c in out if str(c.row_kind) == str(value)]
        start = (max(1, page) - 1) * page_size
        return out[start : start + page_size]

    def cells_as_of(self, at: datetime) -> list[MappingCell]:
        return list(self._cells)

    def history(self, row_id: str, reader_id: str, row_kind: str | None = None) -> list[MappingCell]:
        return [c for c in self._cells if c.row_id == row_id and c.reader_id == reader_id]


def _snapshot(
    estimates: list[DeviceEstimate],
    *,
    readings: dict[str, float] | None = None,
    stale: list[str] | None = None,
    snapshot_id: str = "snap-dev46",
    computed_at: datetime = NOW,
) -> SimpleNamespace:
    return SimpleNamespace(
        snapshot_id=snapshot_id,
        versions=ACTIVE,
        computed_at=computed_at,
        reader_measurements=[
            SimpleNamespace(reader_id=r, active_power_w=w)
            for r, w in (readings or {}).items()
        ],
        residual_estimates=[
            SimpleNamespace(reader_id=r, residual_w=w)
            for r, w in (readings or {}).items()
        ],
        device_estimates=estimates,
        group_estimates=[],
        reconciliation=None,
        stale_sources=list(stale or []),
        system_quality=SimpleNamespace(channels={}),
    )


def test_current_view_overlays_confirmed_numeric_on_old_neutralised_cells() -> None:
    # Live shape: vanity stored confirmed/direct null under an old version;
    # toilet stored provisional null under an old version; shower provisional
    # null on its source reader; placeholder stays null.  Stored rows keep their
    # old provenance (audit rule); the header carries active versions.
    stored = [
        _cell(
            "vanity",
            "refoss_main_panel_lights_ct1",
            power_w=None,
            mapping_status=MappingStatus.CONFIRMED,
            observability=Observability.DIRECT,
            visual=CellVisual.UNKNOWN,
            status=EstimateStatus.UNKNOWN,
            ident=IdentifiabilityStatus.INSUFFICIENT_EVIDENCE,
            versions=OLD,
        ),
        _cell(
            "toilet",
            "refoss_main_panel_lights_ct1",
            power_w=None,
            mapping_status=MappingStatus.PROVISIONAL,
            observability=Observability.UNKNOWN,
            visual=CellVisual.PROVISIONAL,
            status=EstimateStatus.UNKNOWN,
            ident=IdentifiabilityStatus.INSUFFICIENT_EVIDENCE,
            versions=OLD,
        ),
        _cell(
            "shower",
            "refoss_main_panel_lights_ct1",
            power_w=None,
            mapping_status=MappingStatus.PROVISIONAL,
            observability=Observability.UNKNOWN,
            visual=CellVisual.UNKNOWN,
            status=EstimateStatus.UNKNOWN,
            ident=IdentifiabilityStatus.INSUFFICIENT_EVIDENCE,
            versions=ACTIVE,
        ),
        _cell(
            "placeholder",
            "refoss_main_panel_lights_ct1",
            power_w=None,
            mapping_status=MappingStatus.PROVISIONAL,
            observability=Observability.UNKNOWN,
            visual=CellVisual.PROVISIONAL,
            status=EstimateStatus.UNKNOWN,
            ident=IdentifiabilityStatus.INSUFFICIENT_EVIDENCE,
            versions=ACTIVE,
        ),
    ]
    snapshot = _snapshot(
        [
            _estimate("vanity", 80.9315, versions=OLD),
            _estimate("toilet", 6.8875, versions=OLD),
            _estimate("shower", 21.644, reader="refoss_main_panel_lights_ct1", versions=OLD),
            _estimate(
                "placeholder",
                None,
                status=EstimateStatus.UNKNOWN,
                ident=IdentifiabilityStatus.INSUFFICIENT_EVIDENCE,
                unavailable_reason="shared_ct_mapping_unconfirmed",
            ),
        ],
        readings={"refoss_main_panel_lights_ct1": 300.0},
    )
    service = MatrixService(_Source(stored), versions=ACTIVE, clock=lambda: NOW)
    payload = service.payload(snapshot=snapshot)
    by_row = {c.row_id: c for c in payload.cells}
    assert payload.versions == ACTIVE

    assert by_row["vanity"].power.estimated_power_w == pytest.approx(80.9315)
    assert by_row["vanity"].mapping.mapping_status == MappingStatus.CONFIRMED
    assert by_row["vanity"].mapping.observability == Observability.DIRECT
    assert by_row["vanity"].visual == CellVisual.CONFIRMED_INFERRED

    for row, point in (("toilet", 6.8875), ("shower", 21.644)):
        cell = by_row[row]
        assert cell.power.estimated_power_w == pytest.approx(point), row
        assert cell.power.measurement_status == EstimateStatus.ESTIMATED
        assert cell.identifiability == IdentifiabilityStatus.IDENTIFIABLE
        assert cell.mapping.mapping_status == MappingStatus.PROVISIONAL
        assert cell.mapping.observability == Observability.INFERRED
        assert cell.mapping.relation_type is None
        assert cell.visual == CellVisual.PROVISIONAL
        # Provenance decision: the cell keeps its own stored provenance.
        assert cell.provenance.mapping_version_id in {
            OLD.mapping_version_id,
            ACTIVE.mapping_version_id,
        }

    placeholder = by_row["placeholder"]
    assert placeholder.power.estimated_power_w is None
    assert placeholder.power.bounds is None
    assert placeholder.identifiability == IdentifiabilityStatus.INSUFFICIENT_EVIDENCE

    # Totals are self-consistent with emitted cell points.
    totals = payload.reader_totals["refoss_main_panel_lights_ct1"]
    assert totals.measured_w == pytest.approx(300.0)
    assert totals.known_contrib_w == pytest.approx(80.9315 + 6.8875 + 21.644)
    assert payload.physical_total.identified_w == pytest.approx(
        80.9315 + 6.8875 + 21.644
    )
    # Stored rows are untouched by the read.
    assert all(c.power.estimated_power_w is None for c in stored)
    # Historical at= view is raw stored evidence, not the overlay.
    historical = service.payload(
        __import__("wattmosaic_engine.mapping.service", fromlist=["MatrixFilters"]).MatrixFilters(at=NOW)
    )
    assert all(c.power.estimated_power_w is None for c in historical.cells)


def test_measured_stale_reader_never_resurrects_as_numeric_cell() -> None:
    stored = [
        _cell(
            "plug_stale",
            "plug_2b1a8126a74b6d8e4baab1d4ac93c8bf",
            power_w=None,
            status=EstimateStatus.UNKNOWN,
            ident=IdentifiabilityStatus.INSUFFICIENT_EVIDENCE,
            versions=OLD,
        ),
        _cell(
            "plug_fresh",
            "plug_2b1a8126a74b6d8e4baab1d4ac93c8bf",
            power_w=None,
            status=EstimateStatus.UNKNOWN,
            ident=IdentifiabilityStatus.INSUFFICIENT_EVIDENCE,
            versions=ACTIVE,
        ),
    ]
    snapshot = _snapshot(
        [
            _estimate(
                "plug_stale",
                0.6,
                status=EstimateStatus.MEASURED,
                reader="plug_2b1a8126a74b6d8e4baab1d4ac93c8bf",
            ),
            _estimate(
                "plug_fresh",
                0.1,
                status=EstimateStatus.MEASURED,
                reader="plug_2b1a8126a74b6d8e4baab1d4ac93c8bf",
            ),
        ],
        stale=["plug_2b1a8126a74b6d8e4baab1d4ac93c8bf: missing_sample"],
    )
    service = MatrixService(_Source(stored), versions=ACTIVE, clock=lambda: NOW)
    payload = service.payload(snapshot=snapshot)
    by_row = {c.row_id: c for c in payload.cells}
    assert by_row["plug_stale"].power.estimated_power_w is None
    assert by_row["plug_stale"].power.bounds is None
    assert by_row["plug_fresh"].power.estimated_power_w is None


# --------------------------------------------------------------------------- #
# Fix 2 — grid and drills share one cached current view.
# --------------------------------------------------------------------------- #


class _Facade(MappingApiMixin):
    def __init__(self, cells: list[MappingCell], *, clock: Any) -> None:
        self.source = _Source(cells)
        self.versions = ACTIVE
        self._clock_fn = clock
        self._snapshot: Any = None

    def _matrix_service(self, *, columns: Any = None, rows: Any = None) -> MatrixService:
        return MatrixService(
            self.source,
            versions=self.versions,
            clock=self._clock_fn,
        )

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

    def _root_readers(self, versions: Any) -> tuple[str, ...]:
        return ("refoss_main_panel_l1",)


def test_grid_and_reader_drill_share_one_snapshot_generation() -> None:
    ticks = iter(
        [
            NOW,
            NOW + timedelta(seconds=1),
            NOW + timedelta(seconds=2),
            NOW + timedelta(seconds=3),
            NOW + timedelta(seconds=4),
        ]
    )
    facade = _Facade(
        [_cell("dev", "refoss_main_panel_l1", power_w=80.0, versions=ACTIVE)],
        clock=lambda: next(ticks),
    )
    snap1 = _snapshot(
        [_estimate("dev", 80.0, reader="refoss_main_panel_l1")],
        readings={"refoss_main_panel_l1": 2820.772},
        snapshot_id="snap-1",
    )
    facade._snapshot = snap1

    grid = facade.matrix_payload()
    assert grid.generated_at == NOW
    assert grid.reader_totals["refoss_main_panel_l1"].measured_w == pytest.approx(2820.772)

    # A different live/held reading under the same published snapshot must not
    # change the drill numbers or its timestamp.
    snap1.reader_measurements = [
        SimpleNamespace(reader_id="refoss_main_panel_l1", active_power_w=3454.303)
    ]
    snap1.residual_estimates = [
        SimpleNamespace(reader_id="refoss_main_panel_l1", residual_w=3454.303)
    ]
    drill = facade.matrix_reader_detail("refoss_main_panel_l1")
    assert drill.measured_w == pytest.approx(2820.772)
    # dev.48: the reader has a measured value and a local known contribution
    # (the 80 W cell), so displayed residual = measured - known.
    assert drill.known_contrib_w == pytest.approx(80.0)
    assert drill.residual_w == pytest.approx(2820.772 - 80.0)
    assert drill.generated_at == grid.generated_at

    # A new snapshot publish updates both grid and drill together.  Dev.51:
    # generated_at is the snapshot's computed_at, so the newer publish carries
    # a newer computed_at (the request clock no longer drives the stamp).
    snap2 = _snapshot(
        [_estimate("dev", 80.0, reader="refoss_main_panel_l1")],
        readings={"refoss_main_panel_l1": 3454.303},
        snapshot_id="snap-2",
        computed_at=NOW + timedelta(seconds=10),
    )
    facade._snapshot = snap2
    grid2 = facade.matrix_payload()
    drill2 = facade.matrix_reader_detail("refoss_main_panel_l1")
    assert grid2.reader_totals["refoss_main_panel_l1"].measured_w == pytest.approx(3454.303)
    assert drill2.measured_w == pytest.approx(3454.303)
    assert drill2.residual_w == pytest.approx(3454.303 - 80.0)
    assert drill2.generated_at == grid2.generated_at
    assert grid2.generated_at == NOW + timedelta(seconds=10)
    assert grid2.generated_at > grid.generated_at


def test_cell_drill_matches_grid_numeric_cell() -> None:
    facade = _Facade(
        [
            _cell(
                "toilet",
                "refoss_main_panel_lights_ct1",
                power_w=None,
                mapping_status=MappingStatus.PROVISIONAL,
                observability=Observability.UNKNOWN,
                visual=CellVisual.PROVISIONAL,
                status=EstimateStatus.UNKNOWN,
                ident=IdentifiabilityStatus.INSUFFICIENT_EVIDENCE,
                versions=OLD,
            )
        ],
        clock=lambda: NOW,
    )
    facade._snapshot = _snapshot(
        [_estimate("toilet", 6.8875, versions=OLD)],
        readings={"refoss_main_panel_lights_ct1": 10.0},
    )
    grid = facade.matrix_payload()
    cell_grid = grid.cells[0]
    detail = facade.matrix_cell_detail("toilet", "refoss_main_panel_lights_ct1")
    assert detail.cell.power.estimated_power_w == pytest.approx(6.8875)
    assert detail.cell.power.estimated_power_w == cell_grid.power.estimated_power_w
    assert detail.cell.mapping.observability == cell_grid.mapping.observability
    # History remains raw stored evidence.
    assert detail.mapping_history[0].power.estimated_power_w is None

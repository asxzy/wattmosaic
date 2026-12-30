"""Item 30: matrix projection lifecycle filtering (failing-first pins).

Only a CONFIRMED mapping edge may produce a CONFIRMED matrix cell.  An
auto-placed, inferred or candidate edge is displayed as a PROVISIONAL/UNKNOWN
cell (never a fabricated number); retired/rejected edges are absent from the
mapping view's pairs and from the operator.  A lifecycle change refreshes the
affected subject's cells through ``MatrixUpdater``.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from wattmosaic_engine.contracts import (
    Bounds,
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
    MappingEdge,
    MappingStatus,
    Observability,
    VersionTriple,
)
from wattmosaic_engine.electrical.operator import (
    build_observation_operator,
    clear_operator_cache,
)
from wattmosaic_engine.mapping import (
    MatrixStore,
    MatrixUpdater,
    materialise_cells,
)
from wattmosaic_engine.storage.database import Database
from wattmosaic_engine.versioning.service import VersionService

from tests.support.fakes import FakeTopology

T0 = datetime(2026, 1, 1, tzinfo=UTC)
VT = VersionTriple(
    topology_version_id="topo-1", mapping_version_id="map-1", model_set_id="mset-1"
)


def _topology() -> FakeTopology:
    return FakeTopology.from_tree(
        {
            "main_panel": {
                "lights_ct1": {},
                "lights_ct2": {},
            }
        }
    )


def _edge(
    subject: str,
    reader: str,
    lifecycle: EdgeLifecycleV3 = EdgeLifecycleV3.CONFIRMED,
    *,
    declared_by: str = "user",
    observability: Observability = Observability.DIRECT,
    edge_id: str | None = None,
) -> MappingEdge:
    return MappingEdge(
        mapping_edge_id=edge_id or f"m::{subject}->{reader}-{lifecycle.value}",
        subject_kind="device",
        subject_id=subject,
        endpoint_id=reader,
        observability=observability,
        lifecycle=lifecycle,
        declared_by=declared_by,
        evidence=EdgeEvidence(),
        valid_from=T0,
    )


_HIDDEN_LIFECYCLES = {"retired", "rejected"}


def _life(edge: MappingEdge) -> str:
    value = getattr(edge.lifecycle, "value", edge.lifecycle)
    return str(value)


class _View:
    """Minimal mapping view shaped like ``_FrozenMappingView``.

    Retired/rejected edges are not observable pairs, but the full edge listing
    keeps them (the configuration workflow reads ``edges()``).
    """

    def __init__(self, edges: list[MappingEdge]) -> None:
        self._edges = tuple(edges)
        self._pairs = {
            (edge.subject_kind, edge.subject_id): edge.endpoint_id
            for edge in self._edges
            if _life(edge) not in _HIDDEN_LIFECYCLES
        }

    def edges(self) -> tuple[MappingEdge, ...]:
        return self._edges

    def most_specific_reader(self, subject: tuple[str, str]) -> str | None:
        return self._pairs.get((subject[0], subject[1]))

    def subjects_on(self, reader_id: str) -> tuple[tuple[str, str], ...]:
        return tuple(
            sorted(subject for subject, reader in self._pairs.items() if reader == reader_id)
        )

    def edge_lifecycle(self, subject: tuple[str, str]) -> EdgeLifecycleV3 | None:
        for edge in self._edges:
            if (edge.subject_kind, edge.subject_id) == subject:
                return EdgeLifecycleV3(_life(edge))
        return None


def _estimate(subject_id: str, point_w: float | None = 45.0) -> DeviceEstimate:
    return DeviceEstimate(
        subject_kind="device",
        subject_id=subject_id,
        point_w=point_w,
        bounds=Bounds(lower_w=None if point_w is None else 0.0, upper_w=None),
        status=EstimateStatus.ESTIMATED if point_w is not None else EstimateStatus.UNKNOWN,
        identifiability=(
            IdentifiabilityStatus.IDENTIFIABLE
            if point_w is not None
            else IdentifiabilityStatus.INSUFFICIENT_EVIDENCE
        ),
        method=InferenceMethod.JOINT_DELTA if point_w is not None else InferenceMethod.NONE,
        confidence=ConfidenceVectorV3(),
        source_reader_ids=["lights_ct1"],
        evidence_refs=[],
        versions=VT,
        updated_at=T0,
    )


def _result(estimates: list[DeviceEstimate]) -> JointInferenceResult:
    return JointInferenceResult(
        result_id="test-result",
        status=EventGroupStatus.CONFIRMED,
        device_estimates=estimates,
        group_estimates=[],
        unknown_estimates=[],
        candidates=[],
        matches={},
        residual_w_by_reader={},
        versions=VT,
        computed_at=T0,
    )


def _operator(edges: list[MappingEdge]) -> Any:
    clear_operator_cache()
    view = _View(edges)
    return build_observation_operator(
        _topology(),
        view,
        None,
        ["main_panel", "lights_ct1", "lights_ct2"],
        [("device", edge.subject_id) for edge in edges],
        T0,
    )


# --------------------------------------------------------------------------- #
# Operator + projection lifecycle.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "lifecycle",
    [
        EdgeLifecycleV3.CANDIDATE,
        EdgeLifecycleV3.PROVISIONAL,
        EdgeLifecycleV3.RETIRED,
        EdgeLifecycleV3.REJECTED,
    ],
)
def test_non_confirmed_mapping_never_yields_a_confirmed_cell(
    lifecycle: EdgeLifecycleV3,
) -> None:
    edges = [_edge("lamp-a", "lights_ct1", lifecycle)]
    view = _View(edges)
    if lifecycle in (EdgeLifecycleV3.RETIRED, EdgeLifecycleV3.REJECTED):
        # Retired/rejected edges are not observable pairs at all.
        assert view.most_specific_reader(("device", "lamp-a")) is None
        assert view.subjects_on("lights_ct1") == ()
        assert ("device", "lamp-a") not in _operator(edges).subjects
        return

    operator = _operator(edges)
    entry = operator.entries[(operator.rows.index(next(
        row for row in operator.rows if row.reader_id == "lights_ct1"
    )), 0)]
    assert entry.observability is not Observability.DIRECT
    cells, _, _ = materialise_cells(
        operator, _result([_estimate("lamp-a")]), view, {}, None
    )
    cell = next(c for c in cells if c.row_id == "lamp-a" and c.reader_id == "lights_ct1")
    assert cell.mapping.mapping_status != MappingStatus.CONFIRMED
    assert cell.mapping.observability != Observability.DIRECT
    # dev.46: a confirmed numeric estimate is published on its source-reader cell
    # even under a provisional/candidate mapping (mapping stays honest/provisional).
    assert cell.power.estimated_power_w == 45.0
    assert cell.visual in (CellVisual.PROVISIONAL, CellVisual.UNKNOWN)


def test_confirmed_mapping_still_yields_confirmed_direct_cell() -> None:
    edges = [_edge("lamp-a", "lights_ct1", EdgeLifecycleV3.CONFIRMED)]
    view = _View(edges)
    operator = _operator(edges)
    cells, _, _ = materialise_cells(
        operator, _result([_estimate("lamp-a")]), view, {}, None
    )
    direct = next(c for c in cells if c.row_id == "lamp-a" and c.reader_id == "lights_ct1")
    assert direct.mapping.mapping_status == MappingStatus.CONFIRMED
    assert direct.mapping.observability == Observability.DIRECT
    assert direct.mapping.relation_type == "direct_endpoint"
    assert direct.power.estimated_power_w == 45.0


def test_candidate_inferred_edge_is_not_direct_even_if_observability_says_direct() -> None:
    edge = _edge(
        "lamp-a",
        "lights_ct1",
        EdgeLifecycleV3.CANDIDATE,
        declared_by="auto_placement",
        observability=Observability.DIRECT,
    )
    operator = _operator([edge])
    view = _View([edge])
    cells, _, _ = materialise_cells(
        operator, _result([_estimate("lamp-a")]), view, {}, None
    )
    direct = next(c for c in cells if c.row_id == "lamp-a" and c.reader_id == "lights_ct1")
    assert direct.mapping.mapping_status != MappingStatus.CONFIRMED
    assert direct.visual != CellVisual.CONFIRMED_INFERRED


def test_retired_row_with_only_retired_edges_has_no_cells() -> None:
    edge = _edge("lamp-a", "lights_ct1", EdgeLifecycleV3.RETIRED)
    operator = _operator([edge])
    cells, _, _ = materialise_cells(
        operator, _result([_estimate("lamp-a")]), _View([edge]), {}, None
    )
    assert not any(c.row_id == "lamp-a" for c in cells)


# --------------------------------------------------------------------------- #
# Frozen mapping view + repository lifecycle filtering.
# --------------------------------------------------------------------------- #


def _service(tmp_path: Any) -> VersionService:
    db = Database(tmp_path / "lifecycle.db")
    return VersionService(
        topology_repo=db.repos.topology_v3,
        mapping_repo=db.repos.mapping,
        clock=lambda: T0,
        model_set_id="mset-1",
    )


def test_frozen_view_hides_retired_and_rejected_edges_from_pairs(tmp_path: Any) -> None:
    svc = _service(tmp_path)
    edges = [
        _edge("lamp-confirmed", "lights_ct1", EdgeLifecycleV3.CONFIRMED),
        _edge("lamp-candidate", "lights_ct1", EdgeLifecycleV3.CANDIDATE),
        _edge("lamp-retired", "lights_ct1", EdgeLifecycleV3.RETIRED),
        _edge("lamp-rejected", "lights_ct1", EdgeLifecycleV3.REJECTED),
    ]
    vid = svc.propose_mapping(edges, None)
    svc.promote_mapping(vid, "seed")
    view = svc.mapping_view(vid)
    subjects = {subject for subject in view.subjects_on("lights_ct1")}
    assert ("device", "lamp-confirmed") in subjects
    assert ("device", "lamp-candidate") in subjects
    assert ("device", "lamp-retired") not in subjects
    assert ("device", "lamp-rejected") not in subjects
    assert view.most_specific_reader(("device", "lamp-retired")) is None
    assert view.most_specific_reader(("device", "lamp-rejected")) is None
    # Candidate lifecycle is reported for the projection, while the full edge
    # listing still carries candidates for configuration workflow.
    assert view.edge_lifecycle(("device", "lamp-candidate")) == EdgeLifecycleV3.CANDIDATE
    assert view.edge_lifecycle(("device", "lamp-confirmed")) == EdgeLifecycleV3.CONFIRMED
    assert view.most_specific_reader(("device", "lamp-candidate")) == "lights_ct1"
    assert any(e.subject_id == "lamp-candidate" for e in view.edges())


# --------------------------------------------------------------------------- #
# Incremental refresh on lifecycle change.
# --------------------------------------------------------------------------- #


def test_updater_refreshes_cell_when_candidate_becomes_confirmed() -> None:
    candidate_edges = [_edge("lamp-a", "lights_ct1", EdgeLifecycleV3.CANDIDATE)]
    store = MatrixStore()
    updater = MatrixUpdater(store)
    updater.apply(_result([_estimate("lamp-a")]), _operator(candidate_edges))
    key = ("device", "lamp-a", "lights_ct1")
    first = store.cell(key)
    assert first.mapping.mapping_status != MappingStatus.CONFIRMED
    assert first.power.estimated_power_w == 45.0

    confirmed_edges = [_edge("lamp-a", "lights_ct1", EdgeLifecycleV3.CONFIRMED)]
    updater.apply(_result([_estimate("lamp-a")]), _operator(confirmed_edges))
    second = store.cell(key)
    assert second.mapping.mapping_status == MappingStatus.CONFIRMED
    assert second.power.estimated_power_w == 45.0


def test_updater_refreshes_cell_when_confirmed_becomes_retired() -> None:
    confirmed_edges = [_edge("lamp-a", "lights_ct1", EdgeLifecycleV3.CONFIRMED)]
    store = MatrixStore()
    updater = MatrixUpdater(store)
    updater.apply(_result([_estimate("lamp-a")]), _operator(confirmed_edges))
    key = ("device", "lamp-a", "lights_ct1")
    assert store.cell(key).mapping.mapping_status == MappingStatus.CONFIRMED

    retired_edges = [_edge("lamp-a", "lights_ct1", EdgeLifecycleV3.RETIRED)]
    updater.apply(_result([_estimate("lamp-a")]), _operator(retired_edges))
    assert key not in store._cells or (
        store.cell(key).mapping.mapping_status != MappingStatus.CONFIRMED
    )

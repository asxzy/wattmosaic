"""Item 222 (dev.40): low-confidence/candidate placements must not nest a root.

On the dev.39 live install a stale ``candidate`` CONTAINS edge from a kitchen
plug CT to the second mains panel (L2) produced a ``low`` / ``low_confidence``
placement (score 0.0) of L2 under the kitchen plug.  ``placed_child_readers``
trusted any non-null parent, so L2 silently vanished from ``main_w`` and the
whole-home total became L1 only (9784.784 W instead of L1 + L2 = 17995.743 W).
The fix: one shared confidence rule decides whether a placement may nest a
structural root.  Structural, high band, medium band with score >= 0.05, and
``both_legs`` are confident; ``low`` / ``low_confidence`` is not.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from wattmosaic_engine.contracts import (
    DataQualityReport,
    EdgeEvidence,
    EventGroupStatus,
    JointInferenceResult,
    MeasurementBasis,
    ReaderResidualPoint,
    RelationType,
    TopologyEdgeState,
    TopologyEdgeV3,
    VersionTriple,
)
from wattmosaic_engine.core.runtime import RuntimeMixin
from wattmosaic_engine.core.snapshot import AssembleInputs, SnapshotAssembler, SnapshotMixin
from wattmosaic_engine.electrical.topology_placement import (
    BAND_HIGH,
    BAND_LOW,
    BAND_MEDIUM,
    SCORE_MEDIUM,
    Placement,
    PlacementReport,
    compute_placements,
    placed_child_readers,
    root_readers_with_placements,
)
from wattmosaic_engine.mapping.projection import physical_total_from_cells
from wattmosaic_engine.runtime.interfaces import HeldReading

from tests.support.fakes import FakeTopology

T0 = datetime(2026, 12, 29, tzinfo=UTC)
VT = VersionTriple(
    topology_version_id="topo-222",
    mapping_version_id="map-222",
    model_set_id="mset-222",
)

MAIN_L1 = "main_panel_l1"
MAIN_L2 = "main_panel_l2"
KITCHEN = "kitchen_plug_ct2"
LOAD_A = "load_alpha"
LOAD_B = "load_beta"
NESTED = "nested_reader"
PARENT = "parent_reader"


def _contains(
    source: str,
    target: str,
    lifecycle: TopologyEdgeState = TopologyEdgeState.STRUCTURAL,
    *,
    support: int = 1,
    conflict: int = 0,
    support_w: float | None = None,
    conflict_w: float = 0.0,
) -> TopologyEdgeV3:
    return TopologyEdgeV3(
        edge_id=f"i222::{lifecycle.value}::{source}->{target}",
        relation=RelationType.CONTAINS,
        source_endpoint_id=source,
        target_endpoint_id=target,
        lifecycle=lifecycle,
        declared_by="inference",
        evidence=EdgeEvidence(
            support=support,
            conflict=conflict,
            support_w=float(support if support_w is None else support_w),
            conflict_w=conflict_w,
        ),
        valid_from=T0,
        pinned=False,
    )


def _live_topology() -> FakeTopology:
    """Structural roots L1 and L2; kitchen plug is a child of L1."""
    return FakeTopology.from_edges(
        [
            _contains(MAIN_L1, KITCHEN, support=20),
            _contains(MAIN_L2, LOAD_B, support=20),
        ]
    )


def _live_report() -> PlacementReport:
    """The dev.39 live placement shape (L2 low under kitchen, kitchen medium under L1)."""
    return PlacementReport(
        by_child={
            MAIN_L1: Placement(child=MAIN_L1),
            MAIN_L2: Placement(
                child=MAIN_L2,
                parent=KITCHEN,
                band=BAND_LOW,
                score=0.0,
                reason="low_confidence",
            ),
            KITCHEN: Placement(
                child=KITCHEN,
                parent=MAIN_L1,
                band=BAND_MEDIUM,
                score=0.1393,
                reason=None,
            ),
            LOAD_B: Placement(
                child=LOAD_B,
                parent=MAIN_L2,
                band=BAND_HIGH,
                score=0.3,
                reason="structural",
            ),
        }
    )


class _Core(RuntimeMixin):
    pass


def _core(topology: FakeTopology, report: PlacementReport) -> _Core:
    core = object.__new__(_Core)
    core.version_service = SimpleNamespace(topology_view=lambda _vid: topology)
    core.db = None
    core.topology_inference = SimpleNamespace(placements=report)
    core.disabled_sensors = SimpleNamespace(endpoint_ids=frozenset())
    return core


def _held(**values: float) -> dict[str, HeldReading]:
    return {
        reader: HeldReading(
            value=float(value), held_since=T0, last_confirmed_at=T0, state="held"
        )
        for reader, value in values.items()
    }


def _residual(reader: str, value: float) -> ReaderResidualPoint:
    return ReaderResidualPoint(
        reader_id=reader,
        at=T0,
        residual_w=value,
        topology_version_id=VT.topology_version_id,
        basis=MeasurementBasis.CT_MEASURED,
    )


def _assemble(
    roots: tuple[str, ...], readings: dict[str, float], residuals: list[ReaderResidualPoint]
) -> Any:
    result = JointInferenceResult(
        status=EventGroupStatus.CONFIRMED,
        device_estimates=[],
        group_estimates=[],
        unknown_estimates=[],
        candidates=[],
        matches={},
        residual_w_by_reader={},
        versions=VT,
        computed_at=T0,
    )
    assembler = SnapshotAssembler(SimpleNamespace(put_snapshot=lambda _s: True), lambda: T0)
    return assembler.on_result(
        result,
        inputs=AssembleInputs(
            result=result,
            held_readings=_held(**readings),
            quality=DataQualityReport(timestamp=T0),
            residual_points=residuals,
            root_reader_ids=roots,
        ),
    )


# --------------------------------------------------------------------------- #
# 1. Live shape: low-confidence L2 placement must not nest L2 out of mains.
# --------------------------------------------------------------------------- #


def test_live_shape_low_confidence_l2_stays_in_roots_mains_and_matrix() -> None:
    topology = _live_topology()
    report = _live_report()
    roots = root_readers_with_placements(topology, report)
    assert roots == (MAIN_L1, MAIN_L2)
    assert _core(topology, report)._root_readers(VT) == (MAIN_L1, MAIN_L2)

    readings = {MAIN_L1: 9784.784, MAIN_L2: 8210.959}
    residuals = [_residual(MAIN_L1, 9784.784), _residual(MAIN_L2, 8210.959)]
    snapshot = _assemble(roots, readings, residuals)
    assert snapshot.reconciliation.main_w == pytest.approx(17995.743)
    assert snapshot.reconciliation.residual_w == pytest.approx(17995.743)

    total = physical_total_from_cells(
        [], [], [], {MAIN_L1: 9784.784, MAIN_L2: 8210.959}, root_reader_ids=roots
    )
    assert total.residual_w == pytest.approx(17995.743)
    assert total.total_w == pytest.approx(17995.743)


def test_live_shape_placement_roots_draw_low_confidence_structural_root_at_top() -> None:
    graph = SimpleNamespace(
        endpoints=[
            SimpleNamespace(endpoint_id=reader, display_name=reader)
            for reader in (MAIN_L1, MAIN_L2, KITCHEN, LOAD_B)
        ]
    )
    report = _live_report()
    roots = SnapshotMixin._placement_roots(
        None,
        graph,
        report,
        [(MAIN_L1, KITCHEN), (MAIN_L2, LOAD_B)],
        {},
    )
    def walk(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for node in nodes:
            out.append(node)
            out.extend(walk(node.get("children") or []))
        return out

    top = {node.get("reader_id") for node in roots if node.get("kind") == "circuit"}
    assert MAIN_L2 in top
    # L2 is top-level, not drawn under the kitchen plug.
    kitchen = next(node for node in walk(roots) if node.get("reader_id") == KITCHEN)
    assert all(child.get("reader_id") != MAIN_L2 for child in kitchen.get("children", []))


# --------------------------------------------------------------------------- #
# 2. Confidence boundary of the shared rule.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("placement", "nests"),
    [
        (
            Placement(
                child=NESTED,
                parent=PARENT,
                band=BAND_LOW,
                score=SCORE_MEDIUM - 0.001,
                reason="low_confidence",
            ),
            False,
        ),
        (
            Placement(child=NESTED, parent=PARENT, band=BAND_LOW, score=0.0, reason="low_confidence"),
            False,
        ),
        (
            Placement(child=NESTED, parent=PARENT, band=BAND_MEDIUM, score=SCORE_MEDIUM, reason=None),
            True,
        ),
        (
            Placement(child=NESTED, parent=PARENT, band=BAND_HIGH, score=0.2, reason=None),
            True,
        ),
        (
            Placement(child=NESTED, parent=PARENT, band=BAND_HIGH, score=0.0, reason="structural"),
            True,
        ),
        (
            Placement(
                child=NESTED,
                parent=None,
                band=BAND_MEDIUM,
                score=0.0,
                reason="leg_unidentified",
                both_legs=(PARENT, MAIN_L1),
            ),
            True,
        ),
    ],
)
def test_placed_child_confidence_boundary(placement: Placement, nests: bool) -> None:
    report = PlacementReport(by_child={NESTED: placement})
    placed = placed_child_readers(report)
    assert (NESTED in placed) is nests


# --------------------------------------------------------------------------- #
# 3. Candidate lifecycles never remove L2 from roots; conflicted gives same.
# --------------------------------------------------------------------------- #


def test_candidate_edge_never_removes_root_and_conflicted_matches() -> None:
    topology = _live_topology()
    candidate_edges = [
        _contains(MAIN_L1, KITCHEN, support=20),
        _contains(
            KITCHEN,
            MAIN_L2,
            TopologyEdgeState.CANDIDATE,
            support=1,
            conflict=4,
            support_w=0.81,
            conflict_w=3.71,
        ),
    ]
    conflicted_edges = [
        _contains(MAIN_L1, KITCHEN, support=20),
        _contains(
            KITCHEN,
            MAIN_L2,
            TopologyEdgeState.CONFLICTED,
            support=1,
            conflict=4,
            support_w=0.81,
            conflict_w=3.71,
        ),
    ]
    readers = [MAIN_L1, MAIN_L2, KITCHEN]
    report_candidate = compute_placements(
        candidate_edges, readers=readers, n_by_child={MAIN_L2: 5}
    )
    report_conflicted = compute_placements(
        conflicted_edges, readers=readers, n_by_child={MAIN_L2: 5}
    )
    assert report_candidate.by_child[MAIN_L2].band == BAND_LOW
    assert report_candidate.by_child[MAIN_L2].reason == "low_confidence"

    roots_candidate = root_readers_with_placements(topology, report_candidate)
    roots_conflicted = root_readers_with_placements(topology, report_conflicted)
    assert roots_candidate == roots_conflicted == (MAIN_L1, MAIN_L2)

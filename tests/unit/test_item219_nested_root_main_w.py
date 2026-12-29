"""Item 219 (dev.39): a placed child reader is never counted again in mains.

One shared root definition (``root_readers_with_placements``) starts from the
structural topology roots and drops any reader the active placement tree draws
under another reader (``parent`` or ``both_legs``).  A nested reader in a
lived-shaped topology must not be added to ``main_w`` or ``residual_w``, while
genuinely separate root readers and topologies with no placement report keep
the old behaviour.  Absent root values remain ``None`` (HB §18), never 0 W.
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
    ReconciliationV3,
    RelationType,
    TopologyEdgeState,
    TopologyEdgeV3,
    VersionTriple,
)
from wattmosaic_engine.core.runtime import RuntimeMixin
from wattmosaic_engine.core.snapshot import AssembleInputs, SnapshotAssembler
from wattmosaic_engine.electrical.topology_inference import TopologyInferenceView
from wattmosaic_engine.electrical.topology_placement import (
    Placement,
    PlacementReport,
    placed_child_readers,
    root_readers_with_placements,
)
from wattmosaic_engine.mapping.projection import (
    physical_total_from_cells,
    totals_from_snapshot,
)
from wattmosaic_engine.runtime.interfaces import HeldReading

from tests.support.fakes import FakeTopology

T0 = datetime(2026, 12, 29, tzinfo=UTC)
VT = VersionTriple(
    topology_version_id="topo-219",
    mapping_version_id="map-219",
    model_set_id="mset-219",
)

ROOT_A = "root_alpha"
ROOT_B = "root_beta"
SEPARATE = "root_separate"
NESTED = "nested_gamma"
LOAD_A = "load_alpha"
LOAD_B = "load_beta"
LOAD_C = "load_gamma"
LOAD_D = "load_delta"


def _contains(
    source: str,
    target: str,
    lifecycle: TopologyEdgeState = TopologyEdgeState.STRUCTURAL,
    *,
    support: int = 10,
    conflict: int = 0,
) -> TopologyEdgeV3:
    return TopologyEdgeV3(
        edge_id=f"i219::{lifecycle.value}::{source}->{target}",
        relation=RelationType.CONTAINS,
        source_endpoint_id=source,
        target_endpoint_id=target,
        lifecycle=lifecycle,
        declared_by="inference",
        evidence=EdgeEvidence(support=support, conflict=conflict),
        valid_from=T0,
        pinned=False,
    )


def _lived_edges(*, include_separate: bool = False) -> tuple[TopologyEdgeV3, ...]:
    """Lived shape: ROOT_A/ROOT_B structural; NESTED is only soft under ROOT_B."""
    edges = [
        _contains(ROOT_A, LOAD_A, support=22),
        _contains(ROOT_B, LOAD_B, support=425),
        _contains(NESTED, LOAD_C, support=18),
        # PROVISIONAL parent link: placement draws NESTED under ROOT_B, while
        # the structural topology (H) still sees NESTED as a root.
        _contains(ROOT_B, NESTED, TopologyEdgeState.PROVISIONAL, support=5701),
    ]
    if include_separate:
        edges.append(_contains(SEPARATE, LOAD_D, support=40))
    return tuple(edges)


def _lived_topology(*, include_separate: bool = False) -> FakeTopology:
    return FakeTopology.from_edges(_lived_edges(include_separate=include_separate))


def _report(child: str, parent: str | None = None, both_legs: tuple[str, ...] = ()) -> PlacementReport:
    report = PlacementReport()
    for reader in (ROOT_A, ROOT_B, SEPARATE, NESTED):
        report.by_child[reader] = Placement(child=reader)
    report.by_child[SEPARATE] = Placement(child=SEPARATE)
    report.by_child[child] = Placement(
        child=child,
        parent=parent,
        band="high" if parent else "medium",
        score=0.55,
        reason="structural" if parent else "leg_unidentified",
        both_legs=both_legs,
    )
    return report


class _Core(RuntimeMixin):
    pass


def _core(
    topology: FakeTopology,
    *,
    ledger: Any = None,
    disabled: frozenset[str] = frozenset(),
) -> _Core:
    core = object.__new__(_Core)
    core.version_service = SimpleNamespace(topology_view=lambda _vid: topology)
    core.db = None
    core.topology_inference = ledger
    core.disabled_sensors = SimpleNamespace(endpoint_ids=disabled)
    return core


def _held(**values: Any) -> dict[str, HeldReading]:
    out: dict[str, HeldReading] = {}
    for reader, value in values.items():
        if isinstance(value, str):
            out[reader] = HeldReading(value=None, held_since=T0, last_confirmed_at=T0, state=value)
        else:
            out[reader] = HeldReading(
                value=float(value), held_since=T0, last_confirmed_at=T0, state="held"
            )
    return out


def _residual(reader: str, value: float | None) -> ReaderResidualPoint:
    return ReaderResidualPoint(
        reader_id=reader,
        at=T0,
        residual_w=value,
        topology_version_id=VT.topology_version_id,
        basis=MeasurementBasis.CT_MEASURED,
    )


def _empty_result() -> JointInferenceResult:
    return JointInferenceResult(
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


def _assemble(
    roots: tuple[str, ...],
    readings: dict[str, Any],
    residuals: list[ReaderResidualPoint],
) -> Any:
    result = _empty_result()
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
# 1. Pure shared root definition.
# --------------------------------------------------------------------------- #


def test_placed_child_readers_excludes_parent_and_both_legs_children() -> None:
    report = PlacementReport(
        by_child={
            ROOT_A: Placement(child=ROOT_A),
            NESTED: Placement(child=NESTED, parent=ROOT_B, band="high", score=0.55),
            SEPARATE: Placement(
                child=SEPARATE,
                parent=None,
                band="medium",
                score=0.0,
                both_legs=(ROOT_A, ROOT_B),
            ),
        }
    )
    assert placed_child_readers(report) == frozenset({NESTED, SEPARATE})
    assert placed_child_readers(None) == frozenset()


def test_nested_placed_reader_is_dropped_from_mains_roots() -> None:
    topology = _lived_topology(include_separate=True)
    report = _report(NESTED, ROOT_B)
    roots = root_readers_with_placements(topology, report)
    # Genuinely separate root SEPARATE is included; NESTED is not counted twice.
    assert roots == (ROOT_A, ROOT_B, SEPARATE)


def test_no_placement_report_keeps_all_structural_roots() -> None:
    topology = _lived_topology(include_separate=True)
    assert root_readers_with_placements(topology, None) == (
        NESTED,
        ROOT_A,
        ROOT_B,
        SEPARATE,
    )


def test_both_legs_child_is_excluded_from_mains_roots() -> None:
    topology = _lived_topology()
    report = _report(NESTED, both_legs=(ROOT_A, ROOT_B))
    assert root_readers_with_placements(topology, report) == (ROOT_A, ROOT_B)


def test_child_of_child_is_excluded_from_mains_roots() -> None:
    topology = FakeTopology.from_edges(
        [
            _contains(ROOT_A, LOAD_A),
            # MID and LEAF are structural roots because their parent links are
            # only soft in the ledger.
            _contains("mid_child", LOAD_B, TopologyEdgeState.PROVISIONAL),
            _contains("leaf_child", LOAD_C, TopologyEdgeState.PROVISIONAL),
            _contains(ROOT_A, "mid_child", TopologyEdgeState.PROVISIONAL, support=500),
            _contains("mid_child", "leaf_child", TopologyEdgeState.PROVISIONAL, support=450),
        ]
    )
    report = PlacementReport(
        by_child={
            ROOT_A: Placement(child=ROOT_A),
            "mid_child": Placement(child="mid_child", parent=ROOT_A, band="high", score=0.8),
            "leaf_child": Placement(child="leaf_child", parent="mid_child", band="high", score=0.7),
        }
    )
    assert root_readers_with_placements(topology, report) == (ROOT_A,)


def test_placement_parent_that_is_not_a_structural_root_is_never_added() -> None:
    topology = _lived_topology()
    report = _report(NESTED, parent="parent_only_nonroot")
    assert root_readers_with_placements(topology, report) == (ROOT_A, ROOT_B)


def test_low_confidence_placement_does_not_nest_a_root() -> None:
    """Item 222: a low/low_confidence placement must never drop a root."""
    topology = _lived_topology(include_separate=True)
    report = _report(NESTED, ROOT_B)
    report.by_child[NESTED] = Placement(
        child=NESTED,
        parent=ROOT_B,
        band="low",
        score=0.0,
        reason="low_confidence",
    )
    assert root_readers_with_placements(topology, report) == (
        NESTED,
        ROOT_A,
        ROOT_B,
        SEPARATE,
    )


def test_disabled_root_is_excluded() -> None:
    topology = _lived_topology(include_separate=True)
    report = _report(NESTED, ROOT_B)
    assert root_readers_with_placements(topology, report, disabled=frozenset({ROOT_B})) == (
        ROOT_A,
        SEPARATE,
    )


# --------------------------------------------------------------------------- #
# 2. Runtime + placement ledger use the same root definition.
# --------------------------------------------------------------------------- #


def test_runtime_uses_ledger_placements_to_drop_nested_root() -> None:
    topology = _lived_topology(include_separate=True)
    ledger = TopologyInferenceView(edges=_lived_edges(include_separate=True))
    assert ledger.placements.by_child[NESTED].parent == ROOT_B
    core = _core(topology, ledger=ledger)
    assert core._root_readers(VT) == (ROOT_A, ROOT_B, SEPARATE)


def test_runtime_without_a_ledger_keeps_all_structural_roots() -> None:
    topology = _lived_topology(include_separate=True)
    core = _core(topology, ledger=None)
    assert core._root_readers(VT) == (NESTED, ROOT_A, ROOT_B, SEPARATE)


def test_runtime_excludes_disabled_root() -> None:
    topology = _lived_topology()
    ledger = TopologyInferenceView(edges=_lived_edges())
    core = _core(topology, ledger=ledger, disabled=frozenset({ROOT_A}))
    assert core._root_readers(VT) == (ROOT_B,)


# --------------------------------------------------------------------------- #
# 3. Snapshot reconciliation: lived-shaped numbers and None semantics.
# --------------------------------------------------------------------------- #


def test_lived_shaped_nested_reader_is_not_added_to_main_or_residual() -> None:
    ledger = TopologyInferenceView(edges=_lived_edges())
    roots = _core(_lived_topology(), ledger=ledger)._root_readers(VT)
    assert roots == (ROOT_A, ROOT_B)
    snapshot = _assemble(
        roots,
        {
            ROOT_A: 7051.948,
            ROOT_B: 6556.979,
            NESTED: 268.595,
        },
        [
            _residual(ROOT_A, 7051.948),
            _residual(ROOT_B, 6376.955),
            _residual(NESTED, 268.595),
        ],
    )
    assert snapshot.reconciliation.main_w == pytest.approx(13608.927)
    assert snapshot.reconciliation.residual_w == pytest.approx(13428.903)
    # The old structural-roots-only rule double-counted the nested reader.
    old = _assemble(
        (ROOT_A, ROOT_B, NESTED),
        {
            ROOT_A: 7051.948,
            ROOT_B: 6556.979,
            NESTED: 268.595,
        },
        [
            _residual(ROOT_A, 7051.948),
            _residual(ROOT_B, 6376.955),
            _residual(NESTED, 268.595),
        ],
    )
    assert old.reconciliation.main_w == pytest.approx(13877.522)
    assert old.reconciliation.residual_w == pytest.approx(13697.498)


def test_stale_or_missing_root_value_stays_none_never_zero() -> None:
    roots = (ROOT_A, ROOT_B)
    stale_reading = _assemble(
        roots,
        {ROOT_A: 7051.948, ROOT_B: "stale"},
        [_residual(ROOT_A, 7051.948), _residual(ROOT_B, 6376.955)],
    )
    assert stale_reading.reconciliation.main_w is None
    assert stale_reading.reconciliation.residual_w == pytest.approx(13428.903)

    missing_residual = _assemble(
        roots,
        {ROOT_A: 7051.948, ROOT_B: 6556.979},
        [_residual(ROOT_A, 7051.948), _residual(ROOT_B, None)],
    )
    assert missing_residual.reconciliation.main_w == pytest.approx(13608.927)
    assert missing_residual.reconciliation.residual_w is None


# --------------------------------------------------------------------------- #
# 4. Matrix physical total and item 191 reconciliation consistency.
# --------------------------------------------------------------------------- #


def test_matrix_physical_total_uses_the_same_filtered_root_residual() -> None:
    ledger = TopologyInferenceView(edges=_lived_edges())
    roots = _core(_lived_topology(), ledger=ledger)._root_readers(VT)
    residuals = {
        ROOT_A: 7051.948,
        ROOT_B: 6376.955,
        NESTED: 268.595,
    }
    total = physical_total_from_cells(
        [], [], [], residuals, root_reader_ids=roots
    )
    assert total.residual_w == pytest.approx(13428.903)
    assert total.total_w == pytest.approx(13428.903)
    old = physical_total_from_cells(
        [], [], [], residuals, root_reader_ids=(ROOT_A, ROOT_B, NESTED)
    )
    assert old.residual_w == pytest.approx(13697.498)


def test_matrix_totals_from_snapshot_match_reconciliation_after_fix() -> None:
    ledger = TopologyInferenceView(edges=_lived_edges())
    roots = _core(_lived_topology(), ledger=ledger)._root_readers(VT)
    snapshot = SimpleNamespace(
        reader_measurements=[
            SimpleNamespace(reader_id=ROOT_A, active_power_w=7051.948),
            SimpleNamespace(reader_id=ROOT_B, active_power_w=6556.979),
            SimpleNamespace(reader_id=NESTED, active_power_w=268.595),
        ],
        residual_estimates=[
            SimpleNamespace(reader_id=ROOT_A, residual_w=7051.948),
            SimpleNamespace(reader_id=ROOT_B, residual_w=6376.955),
            SimpleNamespace(reader_id=NESTED, residual_w=268.595),
        ],
        device_estimates=[],
        group_estimates=[],
        reconciliation=ReconciliationV3(
            main_w=13608.927,
            identified_w=0.1,
            group_w=0.0,
            unknown_w=4.929969187692576,
            residual_w=13428.903,
        ),
        stale_sources=[],
    )
    totals, total = totals_from_snapshot([], snapshot, root_reader_ids=roots)
    # /matrix header agrees with the snapshot reconciliation.
    assert total.residual_w == pytest.approx(13428.903)
    assert total.identified_w == pytest.approx(0.1)
    assert total.total_w == pytest.approx(13433.932969187691)
    # Per-reader rows still report every reader separately, including nested.
    assert totals[NESTED].measured_w == pytest.approx(268.595)
    assert totals[NESTED].residual_w == pytest.approx(268.595)

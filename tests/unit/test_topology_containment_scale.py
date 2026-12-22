"""E3 §1: only CONTAINS children are scaled by a monitor factor.

The containment series feeds the level gate and the structural pass.  A monitor
factor is applied to the *child* of a containment edge: the parent's series is
used as-is.  Scaling every reader with a factor divided a transformed parent too,
and dropping the AlignedSeries grid metadata broke the structural pass's 30 s
grid.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from wattmosaic_engine.config.settings import EngineConfig
from wattmosaic_engine.contracts import MeasurementFactor, RelationType, TopologyEdgeState, TopologyEdgeV3
from wattmosaic_engine.electrical.topology_inference import TopologyEvidence, TopologyInferenceView
from wattmosaic_engine.electrical.topology_resolve import AlignedSeries
from wattmosaic_engine.main import EngineCore
from wattmosaic_engine.storage.database import Database

T0 = datetime(2026, 1, 1, tzinfo=UTC)


def _core(tmp_path: Path) -> EngineCore:
    path = str(tmp_path / "containment_scale.db")
    db = Database(path)
    core = EngineCore(
        EngineConfig(database_path=path, ha_token="x", api_token="x", learning_enabled=False),
        db,
        clock=lambda: T0,
    )
    core._wire_v3_services()  # noqa: SLF001 - production composition seam
    return core


def _factor(ct_id: str, multiplier: float = 2.0, *, start: datetime = T0, end: datetime | None = None) -> MeasurementFactor:
    return MeasurementFactor(
        ct_id=ct_id,
        multiplier=multiplier,
        effective_from=start,
        effective_to=end,
        applied_by="monitor",
    )


def _contains(parent: str, child: str, lifecycle: TopologyEdgeState = TopologyEdgeState.CANDIDATE) -> TopologyEdgeV3:
    return TopologyEdgeV3(
        edge_id=f"te-inf::{parent}::{child}",
        relation=RelationType.CONTAINS,
        source_endpoint_id=parent,
        target_endpoint_id=child,
        lifecycle=lifecycle,
        declared_by="inference",
        beta=1.0,
        beta_basis="unity",
        evidence=TopologyEvidence(),
        valid_from=T0,
        pinned=False,
    )


def _series(**values: list[float]) -> AlignedSeries:
    return AlignedSeries(
        {reader: list(samples) for reader, samples in values.items()},
        step_s=30.0,
        start_ts=T0.timestamp(),
    )


def _with_edges(core: EngineCore, *edges: TopologyEdgeV3) -> None:
    core.topology_inference = TopologyInferenceView(
        edges=tuple(edges), clock=lambda: T0, at=T0
    )


def test_parent_factor_is_not_scaled_while_child_factor_is(tmp_path: Path) -> None:
    core = _core(tmp_path)
    try:
        core.db.repos.factors.insert_measurement_factor(_factor("parent", 2.0))
        core.db.repos.factors.insert_measurement_factor(_factor("child", 2.0))
        _with_edges(core, _contains("parent", "child"))
        aligned = _series(parent=[1000.0, 1000.0], child=[400.0, 400.0])

        absolute = core._t5_containment_series(aligned, ["parent", "child"])  # noqa: SLF001

        assert absolute is not None
        assert absolute["parent"][0] == 1000.0
        assert absolute["child"][0] == 200.0
    finally:
        if core.background_executor is not None:
            core.background_executor.shutdown(wait=False)
        core.db.close()


def test_a_reader_without_a_contains_edge_is_not_scaled(tmp_path: Path) -> None:
    core = _core(tmp_path)
    try:
        core.db.repos.factors.insert_measurement_factor(_factor("unrelated", 2.0))
        aligned = _series(unrelated=[500.0, 500.0])
        absolute = core._t5_containment_series(aligned, ["unrelated"])  # noqa: SLF001
        assert absolute is not None
        assert absolute["unrelated"][0] == 500.0
    finally:
        if core.background_executor is not None:
            core.background_executor.shutdown(wait=False)
        core.db.close()


def test_containment_cache_invalidates_when_a_contains_edge_appears(tmp_path: Path) -> None:
    core = _core(tmp_path)
    try:
        core.db.repos.factors.insert_measurement_factor(_factor("child", 2.0))
        aligned = _series(parent=[1000.0, 1000.0], child=[400.0, 400.0])
        _with_edges(core)  # no CONTAINS edge yet: the reader is not a child

        before = core._t5_containment_series(aligned, ["parent", "child"])  # noqa: SLF001
        assert before is not None
        assert before["child"][0] == 400.0

        _with_edges(core, _contains("parent", "child"))
        after = core._t5_containment_series(aligned, ["parent", "child"])  # noqa: SLF001
        assert after is not None
        assert after["child"][0] == 200.0
    finally:
        if core.background_executor is not None:
            core.background_executor.shutdown(wait=False)
        core.db.close()


def test_scaled_series_keeps_the_grid_metadata(tmp_path: Path) -> None:
    core = _core(tmp_path)
    try:
        core.db.repos.factors.insert_measurement_factor(_factor("child", 2.0))
        _with_edges(core, _contains("parent", "child"))
        aligned = _series(parent=[1000.0], child=[400.0])
        absolute = core._t5_containment_series(aligned, ["parent", "child"])  # noqa: SLF001
        assert isinstance(absolute, AlignedSeries)
        assert absolute.step_s == 30.0
        assert absolute.start_ts == T0.timestamp()
    finally:
        if core.background_executor is not None:
            core.background_executor.shutdown(wait=False)
        core.db.close()


def test_factor_changes_are_resolved_as_of_each_bucket(tmp_path: Path) -> None:
    core = _core(tmp_path)
    try:
        core.db.repos.factors.insert_measurement_factor(
            _factor("child", 2.0, start=T0, end=T0 + timedelta(minutes=5))
        )
        core.db.repos.factors.insert_measurement_factor(
            _factor("child", 4.0, start=T0 + timedelta(minutes=5))
        )
        _with_edges(core, _contains("parent", "child"))
        aligned = _series(
            parent=[1000.0] * 20,
            child=[400.0] * 20,
        )
        absolute = core._t5_containment_series(aligned, ["parent", "child"])  # noqa: SLF001
        assert absolute is not None
        assert absolute["child"][0] == 200.0
        assert absolute["child"][9] == 200.0
        assert absolute["child"][10] == 100.0
        assert absolute["child"][19] == 100.0
    finally:
        if core.background_executor is not None:
            core.background_executor.shutdown(wait=False)
        core.db.close()


def test_pair_analysis_cache_tracks_the_live_contains_ledger(tmp_path: Path) -> None:
    core = _core(tmp_path)
    try:
        aligned = _series(parent=[1000.0, 1000.0], child=[400.0, 400.0])
        absolute = core._t5_containment_series(aligned, ["parent", "child"])  # noqa: SLF001
        assert absolute is not None
        _with_edges(core)
        first = core._t5_pair_analysis(absolute, ["parent", "child"])  # noqa: SLF001
        assert first is not None
        assert first.structural_children == {}
        assert "parent" in first.leaf_parents

        # A new STRUCTURAL edge arrives while the aligned series object persists.
        _with_edges(core, _contains("parent", "child", TopologyEdgeState.STRUCTURAL))
        second = core._t5_pair_analysis(absolute, ["parent", "child"])  # noqa: SLF001
        assert second is not None
        assert second is not first
        assert second.structural_children == {"parent": frozenset({"child"})}
        assert "parent" not in second.leaf_parents

        # Unchanged ledger and series still reuse the very same object.
        assert core._t5_pair_analysis(absolute, ["parent", "child"]) is second  # noqa: SLF001
    finally:
        if core.background_executor is not None:
            core.background_executor.shutdown(wait=False)
        core.db.close()


def test_pair_analysis_uses_the_fold_merged_view(tmp_path: Path) -> None:
    core = _core(tmp_path)
    try:
        aligned = _series(parent=[1000.0, 1000.0], child=[400.0, 400.0])
        absolute = core._t5_containment_series(aligned, ["parent", "child"])  # noqa: SLF001
        assert absolute is not None
        stale = TopologyInferenceView(clock=lambda: T0, at=T0)
        merged = TopologyInferenceView(
            clock=lambda: T0,
            at=T0,
            edges=(_contains("parent", "child", TopologyEdgeState.STRUCTURAL),),
        )
        core.topology_inference = stale
        analysis = core._t5_pair_analysis(absolute, ["parent", "child"], view=merged)  # noqa: SLF001
        assert analysis is not None
        assert analysis.structural_children == {"parent": frozenset({"child"})}
        assert core._t5_pair_analysis(absolute, ["parent", "child"]) is not analysis  # noqa: SLF001
    finally:
        if core.background_executor is not None:
            core.background_executor.shutdown(wait=False)
        core.db.close()

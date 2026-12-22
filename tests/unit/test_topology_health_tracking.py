"""Edge health must start on the verdict that makes an edge STRUCTURAL.

Regression: ``TopologyInferenceView.observe_group`` only recorded health when
the edge was already STRUCTURAL before ``_settle`` (``confirmed_now``) or
already had a health entry.  An edge promoted to STRUCTURAL by the very verdict
being folded never got that verdict, so its rolling window stayed empty and
``/health`` / ``/topology/v3`` showed ``status: unknown, recent: []``.

The synchronous E6 §6 paths (``sync_changes`` and ``pulse_evidence``) folded
edge evidence but never called the health tracker at all, so co-sampled verdicts
were missing from the window too.
"""

from __future__ import annotations

from datetime import UTC, datetime

from wattmosaic_engine.contracts import (
    EdgeEvidence,
    RelationType,
    TopologyEdgeState,
    TopologyEdgeV3,
)
from wattmosaic_engine.electrical.topology_health import HealthStatus
from wattmosaic_engine.electrical.topology_inference import (
    DeltaObservation,
    TopologyInferenceView,
)

T0 = datetime(2026, 11, 20, 7, 0, 0, tzinfo=UTC)


def _life(view: TopologyInferenceView) -> str:
    edge = view.edge("p", "c")
    assert edge is not None
    return str(getattr(edge.lifecycle, "value", edge.lifecycle))


def _edge(
    *,
    lifecycle: TopologyEdgeState = TopologyEdgeState.PROVISIONAL,
    support: int = 7,
    conflict: int = 0,
    support_w: float = 7.5,
    conflict_w: float = 0.0,
    causes: int = 3,
) -> TopologyEdgeV3:
    return TopologyEdgeV3(
        edge_id="te-inf::p::c",
        relation=RelationType.CONTAINS,
        source_endpoint_id="p",
        target_endpoint_id="c",
        lifecycle=lifecycle,
        declared_by="inference",
        beta=1.0,
        beta_basis="unity",
        evidence=EdgeEvidence(
            support=support,
            conflict=conflict,
            independent_causes=causes,
            support_w=support_w,
            conflict_w=conflict_w,
        ),
        valid_from=T0,
        pinned=False,
    )


def _view(edge: TopologyEdgeV3) -> TopologyInferenceView:
    return TopologyInferenceView(
        edges=(edge,),
        causes_by_edge={("p", "c", "contains"): frozenset({"a", "b", "c"})},
        at=T0,
    )


def test_the_promoting_verdict_starts_the_health_window() -> None:
    view = _view(_edge())
    view = view.observe_group(
        DeltaObservation(
            group_id="g1",
            deltas={"p": (100.0, 2.0), "c": (100.0, 2.0)},
            at=T0,
            cause_id="x",
        )
    )
    assert _life(view) == "structural"
    health = view.health.get("p", "c")
    assert health.recent == ("s",)
    assert health.checked == 1
    assert health.status is HealthStatus.UNKNOWN


def test_a_verdict_that_does_not_promote_is_not_health_evidence() -> None:
    # 1.9 + 2.0 = 2.9 below the structural support_w floor; the edge stays soft.
    view = _view(_edge(support_w=1.9, support=2))
    view = view.observe_group(
        DeltaObservation(
            group_id="g1",
            deltas={"p": (100.0, 2.0), "c": (100.0, 2.0)},
            at=T0,
            cause_id="x",
        )
    )
    assert _life(view) != "structural"
    assert view.health.entries == {}


def test_the_window_continues_across_folds_after_promotion() -> None:
    view = _view(_edge())
    view = view.observe_group(
        DeltaObservation(
            group_id="g1",
            deltas={"p": (100.0, 2.0), "c": (100.0, 2.0)},
            at=T0,
            cause_id="x",
        )
    )
    view = view.observe_group(
        DeltaObservation(
            group_id="g2",
            deltas={"c": (100.0, 2.0)},
            at=T0,
            cause_id="y",
        ),
        observed={"p": (2.0, 0.0)},
    )
    assert _life(view) == "structural"
    assert view.health.get("p", "c").recent == ("s", "c")


def test_the_observed_parent_path_records_the_promoting_verdict() -> None:
    # The parent did not step in P3 (it is only observed), but its level across
    # the child's window moved by the child's delta: support.
    view = _view(_edge())
    view = view.observe_group(
        DeltaObservation(
            group_id="g1",
            deltas={"c": (100.0, 2.0)},
            at=T0,
            cause_id="x",
        ),
        observed={"p": (2.0, 100.0)},
    )
    assert _life(view) == "structural"
    assert view.health.get("p", "c").recent == ("s",)


def test_a_synchronous_verdict_records_health_for_a_structural_edge() -> None:
    edge = _edge(lifecycle=TopologyEdgeState.STRUCTURAL, support=12, support_w=12.0)
    view = _view(edge)
    view = view.observe_group(
        DeltaObservation(
            group_id="g1",
            deltas={"c": (100.0, 2.0)},
            at=T0,
            cause_id="x",
        ),
        cosampled=frozenset({frozenset(("p", "c"))}),
        sync_changes={"c": {"p": 100.0}},
    )
    assert _life(view) == "structural"
    assert view.health.get("p", "c").recent == ("s",)


def test_a_synchronous_verdict_promoting_an_edge_records_its_health() -> None:
    view = _view(_edge())
    view = view.observe_group(
        DeltaObservation(
            group_id="g1",
            deltas={"c": (100.0, 2.0)},
            at=T0,
            cause_id="x",
        ),
        cosampled=frozenset({frozenset(("p", "c"))}),
        sync_changes={"c": {"p": 100.0}},
    )
    assert _life(view) == "structural"
    assert view.health.get("p", "c").recent == ("s",)


def test_pulse_verdicts_both_record_health() -> None:
    edge = _edge(lifecycle=TopologyEdgeState.STRUCTURAL, support=12, support_w=12.0)
    view = _view(edge)
    view = view.observe_group(
        DeltaObservation(
            group_id="g1",
            deltas={"c": (100.0, 2.0)},
            at=T0,
            cause_id="x",
        ),
        pulse_evidence={"c": {"p": [("support", 100.0, 100.0), ("conflict", 0.0, 100.0)]}},
    )
    health = view.health.get("p", "c")
    assert health.recent == ("s", "c")
    assert health.checked == 2


def test_a_synchronous_conflict_on_a_structural_edge_is_tracked_toward_demotion() -> None:
    edge = _edge(lifecycle=TopologyEdgeState.STRUCTURAL, support=12, support_w=12.0)
    view = _view(edge)
    for i in range(11):
        view = view.observe_group(
            DeltaObservation(
                group_id=f"g{i}",
                deltas={"c": (100.0, 2.0)},
                at=T0,
                cause_id=f"x{i}",
            ),
            cosampled=frozenset({frozenset(("p", "c"))}),
            sync_changes={"c": {"p": 0.0}},
        )
    health = view.health.get("p", "c")
    assert health.recent.count("c") == 11
    assert health.status is HealthStatus.BROKEN
    assert _life(view) != "structural"

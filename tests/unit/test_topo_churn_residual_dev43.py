"""dev.43 item 224: residual topology churn after dev.40/41.

Two residual shapes from the live 1874..1878 history (no configuration event
and no mapping change):

* 1876 dropped an inferred child's STRUCTURAL parent; the very next fold put
  it back, but it fell inside the 900 s version debounce.  The coalesced
  transition was discarded instead of published when the window opened, so
  the active version stayed missing a live STRUCTURAL ledger edge until an
  unrelated transition four hours later (1877) published a catch-up addition;
* 1878 re-added an inferred STRUCTURAL edge that had been PROVISIONAL /
  CONFLICTED for ~1100 versions.  Its ledger row recovered clean evidence
  (ratio 0.095, healthy rolling window); that is a real promotion once, not a
  per-fold flip, and an unchanged fold on the 1878 shape publishes nothing.

Pure unit tests with neutral ids and live-shaped evidence only.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

from wattmosaic_engine.contracts import (
    EdgeEvidence,
    RelationType,
    TopologyEdgeState,
    TopologyEdgeV3,
)
from wattmosaic_engine.electrical.topology_inference import (
    TOPOLOGY_VERSION_DEBOUNCE_S,
    DeltaObservation,
    TopologyInferenceView,
)

T0 = datetime(2026, 12, 29, 10, 32, tzinfo=UTC)
STRUCTURAL = TopologyEdgeState.STRUCTURAL
PROVISIONAL = TopologyEdgeState.PROVISIONAL
CONFLICTED = TopologyEdgeState.CONFLICTED

MAIN_A = "main_a"
MAIN_B = "main_b"
SUB_A = "sub_a"
SUB_B = "sub_b"
CHILD = "garage"
OTHER = "other"


def _edge(
    parent: str,
    child: str,
    lifecycle: TopologyEdgeState,
    *,
    support: int = 160,
    conflict: int = 15,
    support_w: float = 19.1,
    conflict_w: float = 0.9,
) -> TopologyEdgeV3:
    return TopologyEdgeV3(
        edge_id=f"te-inf::{parent}::{child}",
        relation=RelationType.CONTAINS,
        source_endpoint_id=parent,
        target_endpoint_id=child,
        lifecycle=lifecycle,
        declared_by="inference",
        beta=1.0,
        beta_basis="unity",
        evidence=EdgeEvidence(
            support=support,
            conflict=conflict,
            support_w=support_w,
            conflict_w=conflict_w,
            independent_causes=4,
        ),
        valid_from=T0,
        pinned=False,
    )


class _Versions:
    def __init__(self, active: list[TopologyEdgeV3]) -> None:
        self.proposed: list[tuple[list[str], str | None]] = []
        self.active = list(active)

    def current(self):
        return type("T", (), {"topology_version_id": f"topo-{len(self.proposed)}"})()

    def topology_view(self, _version_id: str):
        active = list(self.active)
        return type("V", (), {"edges": lambda self: active})()

    def propose_topology(self, edges, change_event_id):
        self.proposed.append((sorted(e.edge_id for e in edges), change_event_id))
        self.active = list(edges)
        return f"topo-{len(self.proposed)}"

    def promote_topology(self, version_id, reason):
        return None


def _causes(edges: list[TopologyEdgeV3]):
    return {
        (e.source_endpoint_id, e.target_endpoint_id, "contains"): frozenset(
            {"c1", "c2", "c3"}
        )
        for e in edges
    }


def _live_shape() -> list[TopologyEdgeV3]:
    """Live 1878-shaped ledger: both sub-panel feeds plus garage rivals."""
    return [
        _edge(MAIN_A, SUB_B, STRUCTURAL, support_w=18.47, conflict_w=1.53),
        _edge(MAIN_A, CHILD, STRUCTURAL, support_w=19.10, conflict_w=0.90),
        _edge(MAIN_B, SUB_A, STRUCTURAL, support_w=18.09, conflict_w=1.91),
        _edge(SUB_B, CHILD, PROVISIONAL, support_w=18.41, conflict_w=1.59),
        _edge(SUB_A, CHILD, CONFLICTED, support=117, conflict=61, support_w=9.61, conflict_w=10.39),
        _edge(MAIN_A, OTHER, STRUCTURAL),
    ]


def _view(edges, versions, *, clock=None, last_version_at=None):
    return TopologyInferenceView(
        edges=tuple(edges),
        causes_by_edge=_causes(edges),
        versions=versions,
        at=T0,
        clock=clock or (lambda: T0),
        last_version_at=last_version_at,
    )


def _fold(view: TopologyInferenceView, at: datetime, group: str):
    return view.observe_group(
        DeltaObservation(group_id=group, deltas={"elsewhere": (40.0, 2.0)}, at=at, cause_id=group)
    )


def _ids(edges) -> set[str]:
    return {e.edge_id for e in edges}


def _life(edges, parent: str, child: str) -> str:
    for edge in edges:
        if edge.source_endpoint_id == parent and edge.target_endpoint_id == child:
            return str(getattr(edge.lifecycle, "value", edge.lifecycle))
    return "absent"


def test_deferred_structural_transition_publishes_when_debounce_window_opens() -> None:
    """1876 -> 1877: a re-promotion inside the debounce must not be lost.

    A version was published at T0 while the child's established STRUCTURAL
    parent was temporarily absent from the active set.  At T0+600 s the fold
    re-promotes the live ledger edge; the debounce suppresses a second version
    (correct).  After the 900 s window the next unchanged fold must publish
    the coalesced transition once; an identical fold after that publishes
    nothing.
    """
    edges = _live_shape()
    active = [
        e
        for e in edges
        if e.lifecycle == STRUCTURAL and e.edge_id != f"te-inf::{MAIN_A}::{CHILD}"
    ]
    versions = _Versions(active)
    now = [T0]
    view = _view(edges, versions, clock=lambda: now[0], last_version_at=T0)
    # Inside the debounce: the re-promoted STRUCTURAL edge is coalesced.
    now[0] = T0 + timedelta(seconds=600)
    view = view._propose_version([f"te-inf::{MAIN_A}::{CHILD}: provisional -> structural"])  # noqa: SLF001
    assert versions.proposed == [], "debounce must suppress a second version inside 900 s"

    # After the window an unchanged fold carries the coalesced proposal.
    now[0] = T0 + timedelta(seconds=TOPOLOGY_VERSION_DEBOUNCE_S + 1)
    view = _fold(view, now[0], "g-after-window")
    assert len(versions.proposed) == 1, "coalesced transition must publish when the window opens"
    assert f"te-inf::{MAIN_A}::{CHILD}" in versions.proposed[0][0]
    assert versions.proposed[0][1] is None
    assert _life(view.edges, MAIN_A, CHILD) == "structural"

    # No churn: a further unchanged fold publishes nothing and has no pending.
    later = now[0] + timedelta(seconds=TOPOLOGY_VERSION_DEBOUNCE_S + 60)
    view = _view(
        list(view.edges),
        versions,
        clock=lambda: later,
        last_version_at=view.last_version_at,
    )
    view = _fold(view, later, "g-again")
    assert len(versions.proposed) == 1


def test_deferred_transition_that_reverts_before_window_publishes_nothing() -> None:
    """A suppressed flip that returns to the active set within 900 s is no churn."""
    # Keep only the child's structural parent among its edges: the test is the
    # debounce revert, with no rival promotion to mask it.
    edges = [
        e for e in _live_shape() if e.target_endpoint_id != CHILD or e.source_endpoint_id == MAIN_A
    ]
    # Active version does not hold the child's STRUCTURAL parent; a fold inside
    # the debounce would re-add it (coalesced, not published).
    active = [
        e
        for e in edges
        if e.lifecycle == STRUCTURAL and e.edge_id != f"te-inf::{MAIN_A}::{CHILD}"
    ]
    versions = _Versions(active)
    now = [T0 + timedelta(seconds=600)]
    view = _view(edges, versions, clock=lambda: now[0], last_version_at=T0)
    view = view._propose_version([f"te-inf::{MAIN_A}::{CHILD}: provisional -> structural"])  # noqa: SLF001
    assert versions.proposed == []
    assert view.pending_transitions
    # Reverted before the window opens: the ledger edge dropped back out, so
    # the resolved STRUCTURAL set equals the active version again.
    reverted = [e for e in view.edges if e.edge_id != f"te-inf::{MAIN_A}::{CHILD}"]
    view = replace(view, edges=tuple(reverted))
    now[0] = T0 + timedelta(seconds=TOPOLOGY_VERSION_DEBOUNCE_S + 1)
    view = _fold(view, now[0], "g-revert")
    assert versions.proposed == []
    assert view.pending_transitions == ()


def test_unchanged_live_1878_shape_is_idempotent_across_three_folds() -> None:
    """Replaying the 1878-shaped ledger with drifting clocks publishes nothing."""
    edges = _live_shape()
    versions = _Versions([e for e in edges if e.lifecycle == STRUCTURAL])
    now = [T0]
    view = _view(edges, versions, clock=lambda: now[0])
    for i, drift in enumerate((0, 37, 301)):
        now[0] = T0 + timedelta(seconds=drift)
        view = _fold(view, now[0], f"g-{i}")
        assert _life(view.edges, MAIN_A, CHILD) == "structural"
        assert _life(view.edges, SUB_B, CHILD) == "provisional"
        assert _life(view.edges, MAIN_B, SUB_A) == "structural"
    assert versions.proposed == [], "unchanged evidence/config/mapping must publish no version"

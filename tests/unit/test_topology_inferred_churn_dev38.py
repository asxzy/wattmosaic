"""dev.38: inferred-edge topology-version churn (hangover/pendulum fixes).

Live dev.38 (2026-12-29): a handful of inferred CONTAINS edges flip between two
candidate parents every 3-5 minutes (and twice within 4 s) although no
configuration change happened.  Two independent causes made the churn cheap:

* ``_disagreement`` un-confirmed a decided parent as soon as a rival's
  structurally fitted r exceeded its own by any amount (``STRUCTURAL_UNCONFIRM_MARGIN
  == 0.0``), while confirmation requires a 0.1 margin -- so a 0.001 fluctuation
  demoted an edge and the next window re-confirmed it;
* ``_propose_version`` published every ``structural -> provisional`` removal
  immediately, bypassing the 900 s debounce that only gated promotions.  Every
  flip is a removal + promotion, so a version was written per fold and two
  within 4 s.

These tests are pure and use neutral reader ids: no scenario knowledge.
"""

from __future__ import annotations

import random
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

from wattmosaic_engine.contracts import (
    EdgeEvidence,
    RelationType,
    TopologyEdgeState,
    TopologyEdgeV3,
)
from wattmosaic_engine.electrical import topology_resolve as tr
from wattmosaic_engine.electrical.topology_inference import (
    TOPOLOGY_VERSION_DEBOUNCE_S,
    DeltaObservation,
    TopologyInferenceView,
)
from wattmosaic_engine.electrical.topology_regression import RegressionFit

T0 = datetime(2026, 12, 29, 3, 0, tzinfo=UTC)
STRUCTURAL = TopologyEdgeState.STRUCTURAL
PROVISIONAL = TopologyEdgeState.PROVISIONAL


def _edge(parent: str, child: str, lifecycle: TopologyEdgeState, *, support: int = 30,
          conflict: int = 0) -> TopologyEdgeV3:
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
            support_w=float(support),
            conflict_w=float(conflict),
            independent_causes=3,
        ),
        valid_from=T0,
        pinned=False,
    )


def _life(edges: Any, parent: str, child: str) -> str:
    rows = edges.edges if hasattr(edges, "edges") else edges
    for edge in rows:
        if edge.source_endpoint_id == parent and edge.target_endpoint_id == child:
            return str(getattr(edge.lifecycle, "value", edge.lifecycle))
    return "absent"


def _steps(rng: random.Random, n: int, levels: list[float], p_change: float) -> list[float]:
    value = rng.choice(levels)
    out = []
    for _ in range(n):
        if rng.random() < p_change:
            value = rng.choice(levels)
        out.append(value)
    return out


def _noise(rng: random.Random, series: list[float], sigma: float = 5.0) -> list[float]:
    return [v + rng.gauss(0.0, sigma) for v in series]


def _two_parents_one_child(n: int = 1500, seed: int = 3) -> dict[str, list[float | None]]:
    """Two sibling roots and one leaf that steps.

    The leaf's real parent is ``root_a``; ``root_b`` is a noisy sibling.  The
    fits are supplied explicitly per test, so the raw series only needs to give
    the structural pass adequate data and passing capacity.
    """
    rng = random.Random(seed)
    child = _steps(rng, n, [100.0, 500.0, 900.0, 1300.0], 0.06)
    base_a = _steps(rng, n, [500.0, 900.0, 1400.0, 2000.0], 0.08)
    base_b = _steps(rng, n, [600.0, 1000.0, 1500.0, 2100.0], 0.08)
    return {
        "root_a": _noise(rng, [b + c for b, c in zip(base_a, child, strict=True)], 15.0),
        "root_b": _noise(rng, base_b, 15.0),
        "leaf": _noise(rng, child),
    }


def _fitted(series: dict[str, list[float | None]],
            fits: dict[tuple[str, str], RegressionFit]) -> tr.StructureAnalysis:
    analysis = tr.analyse(series)
    analysis.sfits.update(fits)
    return analysis


class _Versions:
    """A version double whose active version is readable, like D1."""

    def __init__(self) -> None:
        self.proposed: list[tuple[list[str], Any]] = []
        self.active: set[str] = set()

    def current(self) -> Any:
        return type("T", (), {"topology_version_id": f"topo-{len(self.proposed)}"})()

    def topology_view(self, _version_id: str) -> Any:
        active = set(self.active)

        class _View:
            def edges(self) -> list[Any]:
                return [type("E", (), {"edge_id": edge_id})() for edge_id in active]

        return _View()

    def propose_topology(self, edges: list[TopologyEdgeV3], change_event_id: Any) -> str:
        self.proposed.append((sorted(e.edge_id for e in edges), change_event_id))
        self.active = {e.edge_id for e in edges}
        return f"topo-{len(self.proposed)}"

    def promote_topology(self, version_id: str, reason: str) -> None:
        return None


# --------------------------------------------------------------------------- #
# 1. Replay the live flip sequence: alternating near-equal fits for one child.
# --------------------------------------------------------------------------- #


def test_replayed_flip_sequence_does_not_publish_a_version_per_fold() -> None:
    """Two parents alternate tiny r leads; the decided parent must not churn.

    Live: ``te-inf::l2::plug`` structural while ``te-inf::l1::plug`` provisional,
    then the two fits swap by ~0.01 and the edges swap STRUCTURAL/PROVISIONAL on
    consecutive folds (twice within 4 s).  A decided STRUCTURAL parent held only
    while ``r >= 0.2`` and no rival exceeded it by even 0.001 is not hysteresis.

    Asserts the *behaviour*, not an internal constant: with alternating fits
    that differ by less than the confirmation margin (0.1), the previously
    decided parent stays STRUCTURAL and no rapid double flip is produced.
    """
    series = _two_parents_one_child()
    edges = [
        _edge("root_a", "leaf", STRUCTURAL, support=30),
        _edge("root_b", "leaf", PROVISIONAL, support=30),
    ]
    decided = {"leaf": "root_a"}
    sticky = {("root_a", "leaf")}

    # The fitted r values alternate around each other by ~0.01: the first fold
    # gives root_b a tiny lead, the next gives root_a a tiny lead, and so on.
    # (Both stay comfortably above STRUCTURAL_UNCONFIRM_R = 0.2.)
    swings = [(0.30, 0.31), (0.31, 0.30), (0.30, 0.31), (0.31, 0.30)]
    for own, rival in swings:
        analysis = _fitted(series, {
            ("root_a", "leaf"): RegressionFit(slope=0.8, r=own, n=100),
            ("root_b", "leaf"): RegressionFit(slope=0.8, r=rival, n=100),
        })
        result = tr.resolve(edges, series, analysis=analysis, decided=decided, sticky=sticky)
        # Within the confirmation margin (0.1) the decided parent is not
        # un-confirmed; the structure pass only demotes on a *clear* rival lead.
        assert _life(result.edges, "root_a", "leaf") == "structural", (own, rival, result.transitions)
        assert result.decided.get("leaf") == "root_a"
        edges = result.edges


def test_a_clear_rival_lead_still_unconfirms_a_decided_parent() -> None:
    """Hysteresis must not make a wrong parent sticky forever."""
    series = _two_parents_one_child()
    edges = [
        _edge("root_a", "leaf", STRUCTURAL, support=30),
        _edge("root_b", "leaf", PROVISIONAL, support=30),
    ]
    decided = {"leaf": "root_a"}
    sticky = {("root_a", "leaf")}
    analysis = _fitted(series, {
        ("root_a", "leaf"): RegressionFit(slope=0.8, r=0.25, n=100),
        ("root_b", "leaf"): RegressionFit(slope=0.8, r=0.55, n=100),
    })
    result = tr.resolve(edges, series, analysis=analysis, decided=decided, sticky=sticky)
    assert _life(result.edges, "root_a", "leaf") == "provisional"


# --------------------------------------------------------------------------- #
# 2. A stable inferred edge with a clear winner still yields a version once.
# --------------------------------------------------------------------------- #


def test_stable_inferred_edge_with_clear_margin_still_publishes_once() -> None:
    series = _two_parents_one_child()
    versions = _Versions()
    now = [T0]
    causes = {
        ("root_a", "leaf", "contains"): frozenset({"c1", "c2", "c3"}),
        ("root_b", "leaf", "contains"): frozenset({"c1", "c2", "c3"}),
    }
    # Clear, asymmetric support on root_a (less than half on the rival breaks
    # E3 §2 ambiguity) and a clear regression lead.
    edges = (
        _edge("root_a", "leaf", PROVISIONAL, support=40),
        _edge("root_b", "leaf", PROVISIONAL, support=6),
    )
    analysis = _fitted(series, {
        ("root_a", "leaf"): RegressionFit(slope=0.8, r=0.85, n=100),
        ("root_b", "leaf"): RegressionFit(slope=0.8, r=0.10, n=100),
    })
    view = TopologyInferenceView(
        edges=edges,
        clock=lambda: now[0],
        at=T0,
        versions=versions,
        causes_by_edge=causes,
        require_direction=True,
        structure_cache=type(
            "Cache",
            (),
            {"get": lambda self, s, _a=analysis: _a},
        )(),
    )
    view = view.observe_group(
        DeltaObservation(group_id="g0", deltas={"elsewhere": (40.0, 2.0)}, at=now[0], cause_id="x"),
        aligned=series,
    )
    assert _life(view, "root_a", "leaf") == "structural"
    assert len(versions.proposed) == 1
    assert "te-inf::root_a::leaf" in versions.proposed[0][0]
    # A second fold with the same structure publishes nothing more.
    now[0] = now[0] + timedelta(seconds=60)
    view = view.observe_group(
        DeltaObservation(group_id="g1", deltas={"elsewhere": (40.0, 2.0)}, at=now[0], cause_id="x"),
        aligned=series,
    )
    assert len(versions.proposed) == 1


# --------------------------------------------------------------------------- #
# 3. Debounce applies to inferred-edge removals too (unless a real change).
# --------------------------------------------------------------------------- #


def test_inferred_removal_within_the_debounce_window_is_coalesced() -> None:
    """A removal inside 900 s of the last inferred version is not published.

    ADR-0043 §5's "unless a removal happens" existed so a real plug move is
    reflected in H immediately.  But the runtime's lifecycle already demoted the
    edge before ``_propose_version`` is called, and an inferred removal that is
    re-confirmed by the very next fold (live: 4 s flips) is churn, not a move.
    A genuine configuration change does not come through this path (it carries
    ``change_event_id`` via ``ConfigurationWorkflow``); so the inferred-version
    debounce applies to removals as well.  This amends ADR-0043 §5.
    """
    service = _Versions()
    edge = _edge("root_a", "leaf", STRUCTURAL, support=30)
    demoted = edge.model_copy(update={"lifecycle": PROVISIONAL})
    service.active = {edge.edge_id}
    # First publication is allowed (no last_version_at yet).
    view = TopologyInferenceView(
        edges=(demoted,), clock=lambda: T0, at=T0, versions=service
    )._propose_version([f"{edge.edge_id}: structural -> provisional"])  # noqa: SLF001
    assert len(service.proposed) == 1
    assert service.proposed[0][1] is None  # no change_event_id: inferred
    # A second removal 4 s later (the live double flip) is inside the window:
    # not published, and it does not re-arm the window.
    service.active = {edge.edge_id}  # pretend churn re-added it
    later_4s = T0 + timedelta(seconds=4)
    view = replace(
        view, edges=(demoted,), clock=lambda: later_4s, at=T0
    )._propose_version([f"{edge.edge_id}: structural -> provisional"])  # noqa: SLF001
    assert len(service.proposed) == 1
    # Once the 900 s window from the first publication has passed, the removal
    # is published (a real move is reflected in H at the end of the debounce).
    later = T0 + timedelta(seconds=TOPOLOGY_VERSION_DEBOUNCE_S + 1)
    view = replace(
        view, edges=(demoted,), clock=lambda: later, at=T0
    )._propose_version([f"{edge.edge_id}: structural -> provisional"])  # noqa: SLF001
    assert len(service.proposed) == 2
    assert view.version_id == "topo-2"


# --------------------------------------------------------------------------- #
# 4. Existing semantics: a real config change still versions with change_event_id.
# --------------------------------------------------------------------------- #


def test_real_configuration_change_still_creates_version_with_event_id() -> None:
    from wattmosaic_engine.contracts import (
        ChangeDetection,
        ChangeStatus,
        ConfigurationEvent,
        VersionTriple,
    )
    from wattmosaic_engine.versioning.workflow import ConfigurationWorkflow

    class Service:
        def __init__(self) -> None:
            self.triple = VersionTriple(
                topology_version_id="topo-1",
                mapping_version_id="map-1",
                model_set_id="mset-1",
            )
            self.proposed: list[tuple[list[Any], Any]] = []
            self.promoted: list[tuple[str, str]] = []

        def current(self) -> Any:
            return self.triple

        def as_of(self, at: Any) -> Any:
            return self.triple

        def topology_view(self, version_id: str) -> Any:
            return None

        def mapping_view(self, version_id: str) -> Any:
            return None

        def record_configuration_event(self, ev: Any) -> str:
            return ev.event_id

        def mark_suspected(self, cid: str, edge_ids: Any, mapping_edge_ids: Any) -> None:
            return None

        def propose_topology(self, edges: Any, change_event_id: Any) -> str:
            self.proposed.append((list(edges), change_event_id))
            return f"topo-{len(self.proposed) + 1}"

        def promote_topology(self, version_id: str, reason: str) -> None:
            self.promoted.append((version_id, reason))
            self.triple = VersionTriple(
                topology_version_id=version_id,
                mapping_version_id=self.triple.mapping_version_id,
                model_set_id=self.triple.model_set_id,
            )

        def propose_mapping(self, edges: Any, change_event_id: Any) -> str:
            return "map-2"

        def promote_mapping(self, version_id: str, reason: str) -> None:
            return None

        def rollback(self, kind: str, to_version_id: str) -> str:
            return f"{kind}-rollback"

    from wattmosaic_engine.versioning.workflow import CONFIRMED_EVENTS

    svc = Service()
    workflow = ConfigurationWorkflow(svc, clock=lambda: T0)
    event = ConfigurationEvent(
        event_id="evt-config-1",
        kind="ct_direction_change",
        detection=ChangeDetection.DECLARED,
        status=ChangeStatus.SUSPECTED,
        affected_endpoint_ids=["reader_x"],
        created_at=T0,
    )
    record = workflow.record(event)
    workflow.begin(record.event_id, edge_ids=["e1"], mapping_edge_ids=["m1"])
    for i in range(CONFIRMED_EVENTS):
        result = workflow.observe_confirming_event(record.event_id, source=f"src-{i}")
    assert result.status == "confirmed"
    # The version created for a real configuration change carries the event id.
    assert svc.proposed
    assert svc.proposed[-1][1] == record.event_id
    assert svc.current().topology_version_id != "topo-1"

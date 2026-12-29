"""dev.39 item 216 (197 residual): inferred-edge churn with zero config events.

Live dev.38 still wrote topology versions without any configuration event:

* 1863 -> 1864 -> 1865 flipped one inferred child between its direct sub-panel
  parent (strong mirror ``0.60``, KCL ``0.9999``) and the grandparent main leg
  (mirror ``0.0047``, KCL ``0.4899``): both edges have nearly equal decaying
  support, so a tiny regression-r fluctuation was enough for the structural
  pass to drop the direct parent and let the grandparent win on score;
* 1866 promoted ``sub_panel_l1 -> ensuite_bidet`` to STRUCTURAL even though its
  recent conflict ratio was ``0.33`` (way above the 0.10 structural bound) and
  its rolling health was degraded.

Pure unit tests with neutral ids and live-shaped evidence only.
"""

from __future__ import annotations

import random
from datetime import UTC, datetime

from wattmosaic_engine.contracts import (
    EdgeEvidence,
    RelationType,
    TopologyEdgeState,
    TopologyEdgeV3,
)
from wattmosaic_engine.electrical import topology_resolve as tr
from wattmosaic_engine.electrical.topology_health import HealthBook
from wattmosaic_engine.electrical.topology_regression import RegressionFit

T0 = datetime(2026, 12, 29, 5, 0, tzinfo=UTC)
STRUCTURAL = TopologyEdgeState.STRUCTURAL
PROVISIONAL = TopologyEdgeState.PROVISIONAL


def _edge(
    parent: str,
    child: str,
    lifecycle: TopologyEdgeState,
    *,
    support: int,
    conflict: int = 0,
    support_w: float | None = None,
    conflict_w: float | None = None,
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
            support_w=float(support if support_w is None else support_w),
            conflict_w=float(conflict if conflict_w is None else conflict_w),
            independent_causes=3,
        ),
        valid_from=T0,
        pinned=False,
    )


def _life(edges, parent: str, child: str) -> str:
    rows = edges.edges if hasattr(edges, "edges") else edges
    for edge in rows:
        if edge.source_endpoint_id == parent and edge.target_endpoint_id == child:
            return str(getattr(edge.lifecycle, "value", edge.lifecycle))
    return "absent"


def _leaf_feed_series(seed: int = 3, n: int = 1500) -> dict[str, list[float | None]]:
    """A child load that steps, its direct sub-panel and the grandparent main."""
    rng = random.Random(seed)
    child = [100.0 if rng.random() < 0.5 else 150.0 for _ in range(n)]
    sub = [child[i] + (300.0 if (i // 40) % 2 else 500.0) for i in range(n)]
    main = [sub[i] + 400.0 + (200.0 if (i // 25) % 2 else 0.0) for i in range(n)]
    return {
        "sub_l2": [v + rng.gauss(0.0, 2.0) for v in sub],
        "main_l1": [v + rng.gauss(0.0, 15.0) for v in main],
        "garage": [v + rng.gauss(0.0, 2.0) for v in child],
    }


def _fitted(series, fits: dict[tuple[str, str], RegressionFit]) -> tr.StructureAnalysis:
    analysis = tr.analyse(series)
    analysis.sfits.update(fits)
    return analysis


class _Pairs:
    """Live-shaped E4 pair analysis double (mirror and KCL only)."""

    def __init__(self, mirrors: dict[tuple[str, str], float | None], kcl_ok: bool = True) -> None:
        self._mirrors = mirrors
        self._kcl_ok = kcl_ok

    def mirror(self, parent: str, child: str) -> float | None:
        return self._mirrors.get((parent, child))

    def fits_kcl(self, parent: str, children) -> bool:
        return self._kcl_ok


def test_live_garage_flip_sequence_keeps_the_direct_parent_under_r_fluctuation() -> None:
    """1863 -> 1864 -> 1865: alternating near-equal fits must not flip the child.

    Live-shaped: the grandparent has ~equal support and conflict and a tiny r
    lead (or the direct parent's r dips), but the direct sub-panel mirrors the
    child (0.60) while the grandparent does not (0.005).  The mirror asymmetry
    is decisive evidence that the direct parent is the right one.
    """
    series = _leaf_feed_series()
    # Live 1865 ledger: sub_l2 structural sw 19.2/cw 0.8; main_l1 promoted by
    # the evidence rule every fold (sw 19.1/cw 0.9, ratio 0.047) and then
    # demoted by the structural pass unless it wins the assignment.
    base_edges = [
        _edge("sub_l2", "garage", STRUCTURAL, support=322, conflict=15, support_w=19.1966, conflict_w=0.8034),
        _edge("main_l1", "garage", STRUCTURAL, support=166, conflict=65, support_w=19.0519, conflict_w=0.9480),
    ]
    pairs = _Pairs({("sub_l2", "garage"): 0.5977, ("main_l1", "garage"): 0.0047})
    # The live flip folds: main_l1's r (or sub_l2's own r) fluctuates around the
    # hysteresis band; the 1864 version had main_l1 on top and 1865 restored
    # sub_l2.
    folds = [(0.55, 0.62), (0.50, 0.58), (0.47, 0.55), (0.62, 0.53)]
    edges = base_edges
    decided = {"garage": "sub_l2"}
    for sub_r, main_r in folds:
        analysis = _fitted(
            series,
            {
                ("sub_l2", "garage"): RegressionFit(slope=0.8, r=sub_r, n=200),
                ("main_l1", "garage"): RegressionFit(slope=0.8, r=main_r, n=200),
                ("garage", "sub_l2"): RegressionFit(slope=0.8, r=0.05, n=200),
                ("garage", "main_l1"): RegressionFit(slope=0.8, r=0.05, n=200),
            },
        )
        result = tr.resolve(
            edges,
            series,
            analysis=analysis,
            decided=decided,
            previous={e.edge_id: str(getattr(e.lifecycle, "value", e.lifecycle)) for e in edges},
            pairs_analysis=pairs,
        )
        edges = result.edges
        decided = result.decided
        assert _life(edges, "sub_l2", "garage") == "structural", (sub_r, main_r, result.transitions)
        assert _life(edges, "main_l1", "garage") == "provisional", (sub_r, main_r, result.transitions)
        assert result.decided.get("garage") == "sub_l2"


def test_degraded_high_conflict_bidet_edge_is_not_confirmed_structurally() -> None:
    """1866 added ``sub_l1::ensuite_bidet`` despite conflict ratio 0.33.

    The structural pass confirmed it on regression r alone; the ledger's
    structural conflict bound (0.10) and degraded health must stop a weak,
    contradicted edge from becoming STRUCTURAL (and publishing a version).
    """
    series = _leaf_feed_series()
    edges = [
        _edge(
            "sub_l1",
            "bidet",
            PROVISIONAL,
            support=13,
            conflict=7,
            support_w=13.4,
            conflict_w=6.6,
        )
    ]
    analysis = _fitted(
        series,
        {
            ("sub_l1", "bidet"): RegressionFit(slope=0.8, r=0.80, n=200),
            ("bidet", "sub_l1"): RegressionFit(slope=0.8, r=0.05, n=200),
        },
    )
    result = tr.resolve(
        edges,
        series,
        analysis=analysis,
        previous={e.edge_id: "provisional" for e in edges},
    )
    assert _life(result.edges, "sub_l1", "bidet") == "provisional", result.transitions
    assert not any("-> structural" in text for text in result.transitions), result.transitions


def test_degraded_health_stops_confirmation_even_with_clean_conflict_ratio() -> None:
    """Rolling health can be degraded while cumulative conflict ratio looks clean."""
    series = _leaf_feed_series()
    edges = [
        _edge("sub_l1", "bidet", PROVISIONAL, support=13, conflict=1, support_w=13.0, conflict_w=0.2)
    ]
    book = HealthBook()
    for i in range(10):
        book = book.record("sub_l1", "bidet", "conflict" if i % 2 == 0 else "support", T0)
    assert str(book.status("sub_l1", "bidet").value) == "degraded"
    analysis = _fitted(
        series,
        {
            ("sub_l1", "bidet"): RegressionFit(slope=0.8, r=0.80, n=200),
            ("bidet", "sub_l1"): RegressionFit(slope=0.8, r=0.05, n=200),
        },
    )
    result = tr.resolve(
        edges,
        series,
        analysis=analysis,
        previous={e.edge_id: "provisional" for e in edges},
        health=book,
    )
    assert _life(result.edges, "sub_l1", "bidet") == "provisional", result.transitions


def test_clean_edge_with_clear_margin_still_confirms_structurally() -> None:
    """The stronger gate must not stop a clean inferred edge from promoting."""
    series = _leaf_feed_series()
    edges = [
        _edge("sub_l2", "garage", PROVISIONAL, support=322, conflict=15, support_w=19.2, conflict_w=0.8),
        _edge("main_l1", "garage", PROVISIONAL, support=40, conflict=0, support_w=4.0, conflict_w=0.0),
    ]
    pairs = _Pairs({("sub_l2", "garage"): 0.60, ("main_l1", "garage"): 0.005})
    analysis = _fitted(
        series,
        {
            ("sub_l2", "garage"): RegressionFit(slope=0.8, r=0.85, n=200),
            ("main_l1", "garage"): RegressionFit(slope=0.8, r=0.10, n=200),
            ("garage", "sub_l2"): RegressionFit(slope=0.8, r=0.05, n=200),
            ("garage", "main_l1"): RegressionFit(slope=0.8, r=0.05, n=200),
        },
    )
    result = tr.resolve(
        edges,
        series,
        analysis=analysis,
        previous={e.edge_id: "provisional" for e in edges},
        pairs_analysis=pairs,
    )
    assert _life(result.edges, "sub_l2", "garage") == "structural", result.transitions
    assert _life(result.edges, "main_l1", "garage") == "provisional", result.transitions

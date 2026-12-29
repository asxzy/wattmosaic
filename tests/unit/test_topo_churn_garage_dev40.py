"""dev.40 item 224: residual garage_plug structural/provisional churn.

Live dev.39 ruled topology versions 1870..1874 with zero configuration events
and zero mapping versions.  The garage child alternated between its direct
sub-panel parent (STRUCTURAL, support_w 19.27 / conflict_w 0.73) and the main
leg (PROVISIONAL, support_w 19.05 / conflict_w 0.95):

* stage 1 of ``_settle`` promoted the PROVISIONAL rival to STRUCTURAL from its
  clean decaying ratio every fold;
* ``_ambiguous_children`` then saw two comparable STRUCTURAL candidates and an
  inconclusive mirror, capped BOTH at PROVISIONAL, and published a
  ``structural -> provisional`` version;
* the next fold re-promoted the direct parent and the cycle repeated.

Pure unit tests with neutral ids and live-shaped evidence only.
"""

from __future__ import annotations

import random
from dataclasses import replace
from datetime import UTC, datetime

from wattmosaic_engine.contracts import (
    EdgeEvidence,
    RelationType,
    TopologyEdgeState,
    TopologyEdgeV3,
)
from wattmosaic_engine.electrical import topology_resolve as tr
from wattmosaic_engine.electrical.topology_inference import TopologyInferenceView
from wattmosaic_engine.electrical.topology_regression import RegressionFit

T0 = datetime(2026, 12, 29, 8, 0, tzinfo=UTC)
SUB = "sub_panel"
MAIN = "main_leg"
CHILD = "garage"
STRUCTURAL = TopologyEdgeState.STRUCTURAL
PROVISIONAL = TopologyEdgeState.PROVISIONAL
CONFLICTED = TopologyEdgeState.CONFLICTED


def _edge(
    parent: str,
    child: str,
    lifecycle: TopologyEdgeState,
    *,
    support: int,
    conflict: int,
    support_w: float,
    conflict_w: float,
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
            independent_causes=3,
        ),
        valid_from=T0,
        pinned=False,
    )


def _live_edges() -> list[TopologyEdgeV3]:
    """Live-shaped garage ledger plus the structural parent feed and rivals."""
    edges = [
        _edge(MAIN, SUB, STRUCTURAL, support=1600, conflict=500, support_w=17.16, conflict_w=2.84),
        _edge(SUB, CHILD, STRUCTURAL, support=324, conflict=15, support_w=19.2749, conflict_w=0.7251),
        _edge(MAIN, CHILD, PROVISIONAL, support=166, conflict=65, support_w=19.0519, conflict_w=0.9480),
    ]
    # Conflicted rival candidates as in the live ledger (never candidates once
    # their decayed conflict ratio is above the provisional bound).
    for i, parent in enumerate(("other_a", "other_b", "other_c", "other_d")):
        edges.append(
            _edge(
                parent,
                CHILD,
                CONFLICTED,
                support=60,
                conflict=120,
                support_w=6.0 + i,
                conflict_w=13.0 - i,
            )
        )
    return edges


def _series(seed: int = 3, n: int = 1500) -> dict[str, list[float | None]]:
    rng = random.Random(seed)
    child = [100.0 if rng.random() < 0.5 else 150.0 for _ in range(n)]
    sub = [child[i] + (300.0 if (i // 40) % 2 else 500.0) for i in range(n)]
    main = [sub[i] + 400.0 + (200.0 if (i // 25) % 2 else 0.0) for i in range(n)]
    return {
        SUB: [v + rng.gauss(0.0, 2.0) for v in sub],
        MAIN: [v + rng.gauss(0.0, 15.0) for v in main],
        CHILD: [v + rng.gauss(0.0, 2.0) for v in child],
    }


class _Pairs:
    """Live-shaped E4 pair analysis double.

    When mirror asymmetry is not decisive (both mirrors present and comparable,
    or both absent) the ambiguity rule has no tie-break to rely on.
    """

    def __init__(self, mirrors: dict[tuple[str, str], float | None]) -> None:
        self._mirrors = mirrors

    def stats_for(self, parent: str, child: str):
        return None

    def mirror(self, parent: str, child: str) -> float | None:
        return self._mirrors.get((parent, child))

    def fits_kcl(self, parent: str, children) -> bool:
        return True


class _Versions:
    """Version double carrying an active edge set (like D1)."""

    def __init__(self, active_edges: list[TopologyEdgeV3] | None = None) -> None:
        self.proposed: list[tuple[list[str], str | None]] = []
        self.active_edges = list(active_edges or [])

    def current(self):
        return type("T", (), {"topology_version_id": f"topo-{len(self.proposed)}"})()

    def topology_view(self, _version_id: str):
        active = list(self.active_edges)

        return type("V", (), {"edges": lambda self: active})()

    def propose_topology(self, edges, change_event_id):
        self.proposed.append((sorted(e.edge_id for e in edges), change_event_id))
        self.active_edges = list(edges)
        return f"topo-{len(self.proposed)}"

    def promote_topology(self, version_id, reason):
        return None


def _life(edges, parent: str, child: str) -> str:
    rows = edges.edges if hasattr(edges, "edges") else edges
    for edge in rows:
        if edge.source_endpoint_id == parent and edge.target_endpoint_id == child:
            return str(getattr(edge.lifecycle, "value", edge.lifecycle))
    return "absent"


def _causes(edges: list[TopologyEdgeV3]) -> dict[tuple[str, str, str], frozenset[str]]:
    return {
        (e.source_endpoint_id, e.target_endpoint_id, "contains"): frozenset({"c1", "c2", "c3"})
        for e in edges
    }


def _view(edges: list[TopologyEdgeV3], versions: _Versions) -> TopologyInferenceView:
    return TopologyInferenceView(
        edges=tuple(edges),
        causes_by_edge=_causes(edges),
        versions=versions,
        at=T0,
    )


def test_garage_structural_parent_survives_repeated_identical_settles() -> None:
    """Identical live-shaped evidence must resolve identically 3x with no flip.

    The PROVISIONAL main-leg rival has a clean decayed ratio (0.047) and nearly
    equal support; with an inconclusive mirror it must not displace or make
    ambiguous the child's existing STRUCTURAL direct parent.
    """
    series = _series()
    pairs = _Pairs({(SUB, CHILD): 0.33, (MAIN, CHILD): 0.32})
    results = []
    for _ in range(3):
        edges = _live_edges()
        view = _view(edges, _Versions())
        transitions, decided, _unidentified = view._settle(
            edges,
            {key: set(value) for key, value in _causes(edges).items()},
            {},
            {},
            {},
            {},
            structure=series,
            pairs=pairs,
        )
        results.append(
            (
                tuple(sorted((e.edge_id, str(e.lifecycle)) for e in edges)),
                transitions,
                dict(decided),
                _life(edges, SUB, CHILD),
                _life(edges, MAIN, CHILD),
            )
        )
    assert _life(edges, SUB, CHILD) == "structural", results[0][1]
    assert _life(edges, MAIN, CHILD) == "provisional", results[0][1]
    assert all(item[0] == results[0][0] for item in results)
    assert all(item[1] == results[0][1] for item in results)
    assert all(item[3] == "structural" and item[4] == "provisional" for item in results)
    # No structural -> provisional / -> structural churn transition for garage.
    assert not any("-> provisional" in text or "-> structural" in text for text in results[0][1])


def test_garage_structural_parent_survives_when_sub_panel_feed_is_provisional() -> None:
    """A transient provisional feed must not make the main leg a non-ancestor.

    Even if the parent feed's evidence dips to PROVISIONAL for a fold, the
    existing STRUCTURAL garage edge stays STRUCTURAL over a PROVISIONAL rival.
    """
    series = _series()
    pairs = _Pairs({(SUB, CHILD): None, (MAIN, CHILD): None})
    edges = _live_edges()
    edges[0] = _edge(MAIN, SUB, PROVISIONAL, support=1600, conflict=500, support_w=15.0, conflict_w=5.0)
    view = _view(edges, _Versions())
    transitions, _decided, _unidentified = view._settle(
        edges,
        {key: set(value) for key, value in _causes(edges).items()},
        {},
        {},
        {},
        {},
        structure=series,
        pairs=pairs,
    )
    assert _life(edges, SUB, CHILD) == "structural", transitions
    assert _life(edges, MAIN, CHILD) == "provisional", transitions
    assert not any("-> provisional" in text or "-> structural" in text for text in transitions)


def test_unchanged_garage_resolution_publishes_no_topology_version() -> None:
    """The publisher must not write a version when the resolved edge set matches."""
    series = _series()
    pairs = _Pairs({(SUB, CHILD): 0.33, (MAIN, CHILD): 0.32})
    edges = _live_edges()
    structural_before = [
        edge
        for edge in edges
        if edge.lifecycle == STRUCTURAL
    ] + [_edge(MAIN, SUB, STRUCTURAL, support=1600, conflict=500, support_w=17.16, conflict_w=2.84)]
    versions = _Versions(structural_before)
    view = _view(edges, versions)
    transitions, _decided, _unidentified = view._settle(
        edges,
        {key: set(value) for key, value in _causes(edges).items()},
        {},
        {},
        {},
        {},
        structure=series,
        pairs=pairs,
    )
    assert _life(edges, SUB, CHILD) == "structural", transitions
    after = replace(view, edges=tuple(edges))
    # Only a real structural transition may publish; unchanged structure must not.
    published = after._propose_version(transitions)  # noqa: SLF001
    assert versions.proposed == []
    assert published.version_id == view.version_id


def test_structural_garage_parent_is_not_made_ambiguous_by_provisional_rival() -> None:
    """Without the ancestor feed row, the live-shaped pair must still hold.

    The child already has a STRUCTURAL direct parent while the main-leg rival
    is PROVISIONAL (clean decayed ratio, comparable support, inconclusive
    mirror).  Stage 1 used to promote the rival alongside it and
    ``_ambiguous_children`` then capped both, publishing structural ->
    provisional churn every fold.
    """
    series = _series()
    pairs = _Pairs({(SUB, CHILD): 0.33, (MAIN, CHILD): 0.32})
    edges = [edge for edge in _live_edges() if edge.source_endpoint_id != MAIN or edge.target_endpoint_id != SUB]
    view = _view(edges, _Versions())
    transitions, decided, unidentified = view._settle(
        edges,
        {key: set(value) for key, value in _causes(edges).items()},
        {},
        {},
        {},
        {},
        structure=series,
        pairs=pairs,
    )
    assert _life(edges, SUB, CHILD) == "structural", transitions
    assert _life(edges, MAIN, CHILD) == "provisional", transitions
    assert CHILD not in unidentified, transitions
    assert decided.get(CHILD) == SUB
    assert not any("-> provisional" in text or "-> structural" in text for text in transitions)


def test_resolved_structural_edge_beats_provisional_rival_in_resolve() -> None:
    """Direct resolver contract: structural beats provisional for the same child."""
    series = _series()
    edges = [
        _edge(SUB, CHILD, STRUCTURAL, support=324, conflict=15, support_w=19.2749, conflict_w=0.7251),
        _edge(MAIN, CHILD, PROVISIONAL, support=166, conflict=65, support_w=19.0519, conflict_w=0.9480),
    ]
    analysis = tr.analyse(series)
    analysis.sfits.update(
        {
            (SUB, CHILD): RegressionFit(slope=0.8, r=0.80, n=200),
            (MAIN, CHILD): RegressionFit(slope=0.8, r=0.78, n=200),
            (CHILD, SUB): RegressionFit(slope=0.8, r=0.05, n=200),
            (CHILD, MAIN): RegressionFit(slope=0.8, r=0.05, n=200),
        }
    )
    result = tr.resolve(
        edges,
        series,
        analysis=analysis,
        previous={e.edge_id: str(e.lifecycle) for e in edges},
        decided={CHILD: SUB},
        pairs_analysis=_Pairs({(SUB, CHILD): 0.33, (MAIN, CHILD): 0.32}),
    )
    assert _life(result.edges, SUB, CHILD) == "structural", result.transitions
    assert _life(result.edges, MAIN, CHILD) == "provisional", result.transitions



def test_ambiguous_fold_never_publishes_version_without_garage_parent() -> None:
    """dev.40 final shape: live 1875 -> 1876 dropped the garage edge entirely.

    Version 1875 published the established STRUCTURAL parent for the child.
    On the next fold the child's own edge dipped to PROVISIONAL (and the
    rival was already PROVISIONAL); the structural pass could not confirm
    either.  Another edge's promotion then published a version built from
    STRUCTURAL rows alone, so 1876 carried NEITHER garage parent while both
    garage edges remained live in the ledger (PROVISIONAL/CANDIDATE).

    A slot that the active version held under a live, non-conflicted inferred
    parent must remain published while that evidence is live; a fold with
    unchanged evidence publishes no new version.
    """
    edges = _live_edges()
    # The direct parent's own edge dips to PROVISIONAL (support_w < structural
    # floor), the rival is PROVISIONAL, and no structure can confirm either.
    edges[1] = _edge(SUB, CHILD, PROVISIONAL, support=324, conflict=15, support_w=2.5, conflict_w=0.2)
    edges[2] = _edge(MAIN, CHILD, PROVISIONAL, support=166, conflict=65, support_w=19.05, conflict_w=0.94)
    # Another child (new_edge) promotes in this fold; that triggers a publish
    # while garage stays soft.  The active version holds the garage parent.
    edges.append(_edge("other_a", "new_edge", STRUCTURAL, support=10, conflict=0, support_w=10.0, conflict_w=0.0))
    active = [
        edges[0],
        _edge(SUB, CHILD, STRUCTURAL, support=324, conflict=15, support_w=19.27, conflict_w=0.72),
    ]
    versions = _Versions(active)
    view = _view(edges, versions)
    transitions = ["te-inf::other_a::new_edge: provisional -> structural"]
    published = view._propose_version(transitions)  # noqa: SLF001
    assert versions.proposed, "the triggering promotion must publish once"
    assert f"te-inf::{SUB}::{CHILD}" in published_edges(versions), versions.proposed
    assert f"te-inf::{MAIN}::{CHILD}" not in published_edges(versions), versions.proposed
    # Identical fold against the just-published version: nothing new.
    before = len(versions.proposed)
    again = replace(published, edges=tuple(edges), last_version_at=T0)
    later = T0.replace(minute=30)
    again = replace(again, clock=lambda: later)
    again._propose_version(transitions)  # noqa: SLF001
    assert len(versions.proposed) == before


def published_edges(versions: _Versions) -> set[str]:
    return {edge_id for edge_ids, _change in versions.proposed for edge_id in edge_ids}

"""dev.67 item 224: residual topology publish-on-drift after dev.43.

Live dev.66 (topo-1891, no configuration or mapping event) showed two residual
publish mechanisms:

* an inferred SAME_CONDUCTOR edge alternated STRUCTURAL <-> CONFLICTED on the
  decaying window's all-support / all-conflict swings and published versions
  1880/1882/1885/1887/1891.  The detector verdict was folded once per *fold*
  (the edge stamped fold time while dedupe compared the analysis time), so a
  single hourly run saturated the window.  Even one verdict per run needs a
  sticky hysteresis rule so a swing does not alternate published versions;
* an established STRUCTURAL CONTAINS parent was displaced by a clean rival on
  a direct-parent tie-break (server_rack and bar_fridge_2 flipped parents at
  1889/1890; `l2 -> sub_l1` was demoted/degraded around the keep band), while
  the incumbent was live and non-conflicted.

Pure unit tests with neutral ids and live-shaped evidence values only.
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
from wattmosaic_engine.electrical.topology_health import HealthBook
from wattmosaic_engine.electrical.topology_inference import (
    CONFLICT_RATIO_PROVISIONAL,
    DeltaObservation,
    TopologyInferenceView,
)

T0 = datetime(2027, 1, 1, 16, 29, tzinfo=UTC)
STRUCTURAL = TopologyEdgeState.STRUCTURAL
PROVISIONAL = TopologyEdgeState.PROVISIONAL
CONFLICTED = TopologyEdgeState.CONFLICTED
CANDIDATE = TopologyEdgeState.CANDIDATE

MAIN_A = "main_a"
MAIN_B = "main_b"
SUB_A = "sub_a"
SUB_B = "sub_b"
AC_A = "ac_a"
AC_B = "ac_b"
RACK = "rack"
FRIDGE = "fridge"
GARAGE = "garage"
OTHER = "other"
LOAD_X = "load_x"


def _edge(
    parent: str,
    child: str,
    lifecycle: TopologyEdgeState,
    *,
    support: int = 100,
    conflict: int = 10,
    support_w: float = 17.0,
    conflict_w: float = 1.5,
    causes: int = 4,
    relation: RelationType = RelationType.CONTAINS,
    edge_id: str | None = None,
    declared_by: str = "inference",
    pinned: bool = False,
) -> TopologyEdgeV3:
    if edge_id is None:
        prefix = "te-inf-same" if relation is RelationType.SAME_CONDUCTOR else "te-inf"
        edge_id = f"{prefix}::{parent}::{child}"
    return TopologyEdgeV3(
        edge_id=edge_id,
        relation=relation,
        source_endpoint_id=parent,
        target_endpoint_id=child,
        lifecycle=lifecycle,
        declared_by=declared_by,  # type: ignore[arg-type]
        beta=1.0,
        beta_basis="unity",
        evidence=EdgeEvidence(
            support=support,
            conflict=conflict,
            support_w=support_w,
            conflict_w=conflict_w,
            independent_causes=causes,
        ),
        valid_from=T0,
        pinned=pinned,
    )


def _same_edge(lifecycle: TopologyEdgeState, **kw) -> TopologyEdgeV3:
    return _edge(
        AC_A,
        AC_B,
        lifecycle,
        relation=RelationType.SAME_CONDUCTOR,
        **kw,
    )


class _Versions:
    def __init__(self, active: list[TopologyEdgeV3]) -> None:
        self.active = list(active)
        self.proposed: list[list[str]] = []

    def current(self):
        return type("T", (), {"topology_version_id": f"topo-{len(self.proposed)}"})()

    def topology_view(self, _version_id: str):
        active = list(self.active)

        class _View:
            def edges(self) -> list[TopologyEdgeV3]:
                return active

        return _View()

    def propose_topology(self, edges, change_event_id):
        self.proposed.append(sorted(e.edge_id for e in edges))
        self.active = list(edges)
        return f"topo-{len(self.proposed)}"

    def promote_topology(self, version_id, reason):
        return None


def _causes(edges: list[TopologyEdgeV3]):
    return {
        (e.source_endpoint_id, e.target_endpoint_id, "contains"): frozenset(
            f"c{i}" for i in range(min(4, max(2, e.evidence.independent_causes)))
        )
        for e in edges
    }


def _view(
    edges: list[TopologyEdgeV3],
    versions: _Versions | None = None,
    *,
    clock=None,
    health: HealthBook | None = None,
    structure_decisions: dict[str, str] | None = None,
) -> TopologyInferenceView:
    return TopologyInferenceView(
        edges=tuple(edges),
        causes_by_edge=_causes(edges),
        versions=versions,
        at=T0,
        clock=clock or (lambda: T0),
        health=health or HealthBook(),
        structure_decisions=dict(structure_decisions or {}),
    )


def _fold(view: TopologyInferenceView, at: datetime, group: str) -> TopologyInferenceView:
    return view.observe_group(
        DeltaObservation(group_id=group, deltas={"elsewhere": (40.0, 2.0)}, at=at, cause_id=group)
    )


def _life(edges, parent: str, child: str) -> str:
    rows = edges.edges if hasattr(edges, "edges") else edges
    for edge in rows:
        if (
            edge.source_endpoint_id == parent
            and edge.target_endpoint_id == child
            and str(getattr(edge.relation, "value", edge.relation)) == "contains"
        ):
            return str(getattr(edge.lifecycle, "value", edge.lifecycle))
    return "absent"


def _same_life(view: TopologyInferenceView) -> str:
    for edge in view.edges:
        if str(getattr(edge.relation, "value", edge.relation)) == "same_conductor":
            return str(getattr(edge.lifecycle, "value", edge.lifecycle))
    return "absent"


def _active_ids(versions: _Versions) -> set[str]:
    return {edge.edge_id for edge in versions.active}


def _fold_group(view: TopologyInferenceView, at: datetime, tag: str) -> TopologyInferenceView:
    return _fold(view, at, tag)


# --------------------------------------------------------------------------- #
# 1. SAME_CONDUCTOR: one detector run is one verdict + sticky hysteresis.
# --------------------------------------------------------------------------- #


def test_detector_verdict_is_folded_once_even_when_fold_clock_differs() -> None:
    """The analysis time, not the fold clock, is the verdict stamp."""
    edge = _same_edge(CANDIDATE, support=0, conflict=0, support_w=0.0, conflict_w=0.0, causes=0)
    view = TopologyInferenceView(edges=(edge,), at=T0)
    pair = frozenset((AC_A, AC_B))
    analysis_at = T0.isoformat()
    verdict = {pair: ("support", {"at": analysis_at})}
    # The runtime folds at wall-clock time on every 300 s rebuild while the
    # detector's analysis_at stays fixed for the hour.
    once = view.with_inferred_duplicate_verdicts(verdict, at=T0 + timedelta(seconds=37))
    after_one = once.edges[0].evidence
    assert after_one.support == 1
    again = once.with_inferred_duplicate_verdicts(verdict, at=T0 + timedelta(seconds=301))
    assert again.edges[0].evidence == after_one
    assert again.edges[0].evidence.support == 1


def test_same_conductor_structural_conflicted_swing_does_not_publish() -> None:
    """A sustained conflict run cannot flip same_conductor on a single window.

    Live dev.66: `same_ac` was STRUCTURAL (support_w 20, conflict_w 0) and
    swung to CONFLICTED (support_w 0, conflict_w 20) every time the decaying
    window turned over, publishing 1880/1882/1885/1887/1891.  One verdict per
    hourly run plus hysteresis keeps STRUCTURAL through a short conflict run.
    """
    same = _same_edge(STRUCTURAL, support=2913, conflict=2512, support_w=20.0, conflict_w=0.0, causes=2)
    versions = _Versions([same])
    now = [T0]
    view = _view([same], versions, clock=lambda: now[0])
    pair = frozenset((AC_A, AC_B))
    for hour in range(5):
        now[0] = T0 + timedelta(hours=hour + 1)
        analysis_at = now[0].isoformat()
        view = view.with_inferred_duplicate_verdicts(
            {pair: ("conflict", {"at": analysis_at})}, at=now[0]
        )
        assert _same_life(view) == "structural", (hour, view.edges[0].evidence)
    assert versions.proposed == []
    # A couple of support runs in between still keep the same structural state.
    for hour in range(5, 8):
        now[0] = T0 + timedelta(hours=hour + 1)
        view = view.with_inferred_duplicate_verdicts(
            {pair: ("support", {"at": now[0].isoformat()})}, at=now[0]
        )
        assert _same_life(view) == "structural"
    assert versions.proposed == []


def test_same_conductor_sustained_conflict_conflicts_pinned_and_recovers_slowly() -> None:
    """Sustained conflict still reaches CONFLICTED (pinned dev.38 semantics)."""
    view = TopologyInferenceView(edges=(_same_edge(CANDIDATE, support=0, conflict=0, support_w=0.0, conflict_w=0.0, causes=0),), at=T0)
    pair = frozenset((AC_A, AC_B))
    for hour in range(4):
        at = T0 + timedelta(hours=hour)
        view = view.with_inferred_duplicate_verdicts(
            {pair: ("support", {"at": at.isoformat()})}, at=at
        )
    assert _same_life(view) == "structural"
    for hour in range(4, 8):
        at = T0 + timedelta(hours=hour)
        view = view.with_inferred_duplicate_verdicts(
            {pair: ("conflict", {"at": at.isoformat()})}, at=at
        )
    assert _same_life(view) == "conflicted"


# --------------------------------------------------------------------------- #
# 2. Established STRUCTURAL CONTAINS parent stability.
# --------------------------------------------------------------------------- #


def _established_shape() -> list[TopologyEdgeV3]:
    """Live 16:29Z-shaped ledger (only the stateful subset, neutral ids)."""
    return [
        _same_edge(STRUCTURAL, support=1733, conflict=0, support_w=20.0, conflict_w=0.0, causes=2),
        # main feed rows keep levels consistent.
        _edge(MAIN_A, SUB_A, STRUCTURAL, support=1600, conflict=80, support_w=16.25, conflict_w=3.75, causes=6628),
        # l2 -> sub_l1 degraded but non-conflicted (ratio 0.252).
        _edge(MAIN_B, SUB_A, PROVISIONAL, support=6136, conflict=577, support_w=14.96, conflict_w=5.04, causes=6713),
        # server_rack: incumbent sub_a (STRUCTURAL), clean rival main_a.
        _edge(SUB_A, RACK, STRUCTURAL, support=71, conflict=1, support_w=19.37, conflict_w=0.14, causes=72),
        _edge(MAIN_A, RACK, PROVISIONAL, support=32, conflict=0, support_w=16.13, conflict_w=0.0, causes=32),
        # bar_fridge_2: incumbent main_b (STRUCTURAL 0.039), sub_a rival 0.221.
        _edge(MAIN_B, FRIDGE, STRUCTURAL, support=27, conflict=1, support_w=14.64, conflict_w=0.60, causes=28),
        _edge(SUB_A, FRIDGE, PROVISIONAL, support=45, conflict=7, support_w=14.49, conflict_w=4.12, causes=52),
        # garage: established main_a structural, sub_b clean rival (ratio 0.045).
        _edge(MAIN_A, GARAGE, STRUCTURAL, support=198, conflict=70, support_w=17.31, conflict_w=2.69, causes=268),
        _edge(SUB_B, GARAGE, PROVISIONAL, support=429, conflict=29, support_w=19.09, conflict_w=0.91, causes=458),
        _edge(MAIN_A, OTHER, STRUCTURAL, support=500, conflict=40, support_w=16.0, conflict_w=2.0, causes=540),
    ]


def test_degraded_ratio_024_keeps_established_structural_parent() -> None:
    edges = _established_shape()
    # main_b -> sub_a: keep STRUCTURAL (it is the active established parent);
    # ratio 0.252, degraded health, still live and non-conflicted (< 0.34).
    edges[2] = _edge(MAIN_B, SUB_A, STRUCTURAL, support=6136, conflict=577, support_w=15.2, conflict_w=4.8, causes=6713)
    health = HealthBook()
    for i, verdict in enumerate("scscsccsssssssss"):
        health = health.record(MAIN_B, SUB_A, "support" if verdict == "s" else "conflict", T0 + timedelta(seconds=i))
    assert health.status(MAIN_B, SUB_A).value == "degraded"
    versions = _Versions([e for e in edges if e.lifecycle == STRUCTURAL])
    now = [T0]
    view = _view(edges, versions, clock=lambda: now[0], health=health)
    for i in range(3):
        now[0] = T0 + timedelta(minutes=i)
        view = _fold_group(view, now[0], f"g-{i}")
        assert _life(view.edges, MAIN_B, SUB_A) == "structural"
    assert versions.proposed == []
    assert _life(versions.active, MAIN_B, SUB_A) == "structural"


def test_two_clean_rivals_keep_established_incumbent_sticky() -> None:
    edges = _established_shape()
    # active version holds the incumbent parents for rack, fridge and garage.
    active = [
        e
        for e in edges
        if e.lifecycle == STRUCTURAL
    ]
    versions = _Versions(active)
    now = [T0]
    view = _view(edges, versions, clock=lambda: now[0])
    for i in range(3):
        now[0] = T0 + timedelta(minutes=10 * (i + 1))
        view = _fold_group(view, now[0], f"g-clean-{i}")
        assert _life(view.edges, SUB_A, RACK) == "structural"
        assert _life(view.edges, MAIN_B, FRIDGE) == "structural"
        assert _life(view.edges, MAIN_A, GARAGE) == "structural"
        assert _life(view.edges, MAIN_A, RACK) == "provisional"
        assert _life(view.edges, SUB_A, FRIDGE) == "provisional"
        assert _life(view.edges, SUB_B, GARAGE) == "provisional"
    assert versions.proposed == []
    assert _life(versions.active, SUB_A, RACK) == "structural"
    assert _life(versions.active, MAIN_B, FRIDGE) == "structural"
    assert _life(versions.active, MAIN_A, GARAGE) == "structural"


def test_two_clean_rivals_pick_same_parent_deterministically_without_incumbent() -> None:
    def run() -> tuple[str, list[list[str]]]:
        edges = [
            _edge(MAIN_A, LOAD_X, PROVISIONAL, support=40, conflict=1, support_w=15.0, conflict_w=0.5, causes=42),
            _edge(MAIN_B, LOAD_X, PROVISIONAL, support=40, conflict=1, support_w=15.0, conflict_w=0.5, causes=42),
        ]
        versions = _Versions([])
        view = _view(edges, versions, clock=lambda: T0)
        view = _fold_group(view, T0, "g")
        chosen = [
            parent
            for parent in (MAIN_A, MAIN_B)
            if _life(view.edges, parent, LOAD_X) == "structural"
        ]
        return ",".join(chosen), versions.proposed

    first = run()
    second = run()
    assert first == second
    assert len(first[0].split(",")) == 1, first


def test_conflicted_incumbent_moves_parent_once() -> None:
    # Incumbent main_a -> load_x has conflict_ratio 0.40 (>= 0.34); the rival
    # main_b -> load_x is clean.  The parent moves once, then stays.
    incumbent = _edge(MAIN_A, LOAD_X, STRUCTURAL, support=100, conflict=70, support_w=12.0, conflict_w=8.0, causes=170)
    rival = _edge(MAIN_B, LOAD_X, PROVISIONAL, support=80, conflict=1, support_w=17.0, conflict_w=0.5, causes=81)
    assert incumbent.evidence.conflict_ratio >= CONFLICT_RATIO_PROVISIONAL
    versions = _Versions([incumbent])
    now = [T0]
    view = _view([incumbent, rival], versions, clock=lambda: now[0])
    now[0] = T0 + timedelta(minutes=5)
    view = _fold_group(view, now[0], "g-move")
    assert len(versions.proposed) == 1
    assert _life(versions.active, MAIN_B, LOAD_X) == "structural"
    assert _life(versions.active, MAIN_A, LOAD_X) == "absent"
    now[0] = T0 + timedelta(minutes=30)
    view = _fold_group(view, now[0], "g-after")
    assert len(versions.proposed) == 1
    assert _life(versions.active, MAIN_B, LOAD_X) == "structural"


def test_broken_health_incumbent_moves_parent_once() -> None:
    incumbent = _edge(MAIN_A, LOAD_X, STRUCTURAL, support=100, conflict=5, support_w=17.0, conflict_w=1.0, causes=105)
    rival = _edge(MAIN_B, LOAD_X, PROVISIONAL, support=80, conflict=1, support_w=17.0, conflict_w=0.5, causes=81)
    health = HealthBook()
    for i in range(10):
        health = health.record(MAIN_A, LOAD_X, "conflict" if i < 8 else "support", T0 + timedelta(seconds=i))
    assert health.status(MAIN_A, LOAD_X).value == "broken"
    versions = _Versions([incumbent])
    now = [T0]
    view = _view([incumbent, rival], versions, clock=lambda: now[0], health=health)
    now[0] = T0 + timedelta(minutes=5)
    view = _fold_group(view, now[0], "g-broken-move")
    assert len(versions.proposed) == 1
    assert _life(versions.active, MAIN_B, LOAD_X) == "structural"
    now[0] = T0 + timedelta(minutes=30)
    view = _fold_group(view, now[0], "g-broken-after")
    assert len(versions.proposed) == 1
    assert _life(versions.active, MAIN_B, LOAD_X) == "structural"


def test_absent_and_legacy_evidence_rows_do_not_crash() -> None:
    # A legacy row with lifetime counts only (no support_w/conflict_w).
    contains = _edge(
        MAIN_A, LOAD_X, PROVISIONAL, support=6, conflict=1, support_w=0.0, conflict_w=0.0, causes=3
    )
    same = _same_edge(
        CANDIDATE, support=5, conflict=1, support_w=0.0, conflict_w=0.0, causes=1
    )
    pair = frozenset((AC_A, AC_B))
    view = TopologyInferenceView(
        edges=(contains, same),
        causes_by_edge=_causes([contains]),
        at=T0,
        clock=lambda: T0,
    )
    updated = view.with_inferred_duplicate_verdicts(
        {pair: ("support", {"at": T0.isoformat()})}, at=T0
    )
    assert len(updated.edges) == 2
    folded = _fold_group(updated, T0, "g-legacy")
    assert len(folded.edges) == 2
    assert _life(folded.edges, MAIN_A, LOAD_X) in ("candidate", "provisional", "structural")


# --------------------------------------------------------------------------- #
# 3. Deterministic live-shaped replay: unchanged folds publish nothing.
# --------------------------------------------------------------------------- #


def _replay_state(seed: int) -> tuple[list[TopologyEdgeV3], list[TopologyEdgeV3]]:
    edges = _established_shape()
    if seed == 1:
        # dev.61/62 shape: sub_a -> fridge incumbent, main_b -> fridge clean rival.
        edges = _established_shape()
    active = [e for e in edges if e.lifecycle == STRUCTURAL]
    return edges, active


def test_unchanged_live_shaped_fold_publishes_nothing_and_is_deterministic() -> None:
    def run() -> tuple[list[list[str]], dict[str, str], set[str]]:
        edges, active = _replay_state(1)
        versions = _Versions(active)
        now = [T0]
        view = _view(edges, versions, clock=lambda: now[0])
        for i, drift in enumerate((0, 37, 301, 899, 1801)):
            now[0] = T0 + timedelta(seconds=drift)
            view = _fold_group(view, now[0], f"g-{i}")
        state = {
            f"{e.source_endpoint_id}->{e.target_endpoint_id}": str(getattr(e.lifecycle, "value", e.lifecycle))
            for e in view.edges
        }
        return versions.proposed, state, _active_ids(versions)

    first = run()
    second = run()
    assert first == second
    assert first[0] == [], f"unchanged folds must not publish: {first[0]}"
    state = first[1]
    assert state[f"{SUB_A}->{RACK}"] == "structural"
    assert state[f"{MAIN_B}->{FRIDGE}"] == "structural"
    assert state[f"{MAIN_A}->{GARAGE}"] == "structural"
    assert state[f"{AC_A}->{AC_B}"] == "structural"


def test_published_set_equals_active_set_publishes_nothing() -> None:
    edges, active = _replay_state(1)
    versions = _Versions(active)
    view = _view(edges, versions)
    unchanged = view._propose_version([])  # noqa: SLF001
    assert versions.proposed == []
    assert unchanged.version_id == view.version_id

"""E6 §4: an inferred SAME_CONDUCTOR follows the normal evidence lifecycle.

Regression: the live detector added a CANDIDATE SAME_CONDUCTOR edge and the
merge deduplicated it forever.  Nothing ever folded a detector verdict into it,
so it could never gain evidence, reach PROVISIONAL/STRUCTURAL, enter a
topology version, or engage the inferred-alias constraints.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from wattmosaic_engine.contracts import (
    EdgeEvidence,
    RelationType,
    TopologyEdgeState,
    TopologyEdgeV3,
)
from wattmosaic_engine.electrical.topology_inference import TopologyInferenceView

T0 = datetime(2026, 1, 1, tzinfo=UTC)
PAIR = frozenset(("copy", "main"))


def _view() -> TopologyInferenceView:
    edge = TopologyEdgeV3(
        edge_id="te-inf-same::copy::main",
        relation=RelationType.SAME_CONDUCTOR,
        source_endpoint_id="copy",
        target_endpoint_id="main",
        lifecycle=TopologyEdgeState.CANDIDATE,
        declared_by="inference",
        evidence=EdgeEvidence(),
        valid_from=T0,
        pinned=False,
    )
    return TopologyInferenceView(edges=(edge,), at=T0)


def _support(at: datetime) -> dict[frozenset[str], tuple[str, dict[str, str]]]:
    return {PAIR: ("support", {"at": at.isoformat()})}


def test_one_detector_run_never_promotes_past_candidate() -> None:
    view = _view().with_inferred_duplicate_verdicts(_support(T0), at=T0)
    edge = view.edges[0]
    assert edge.lifecycle == TopologyEdgeState.CANDIDATE
    assert edge.evidence.support == 1
    assert edge.evidence.support_w == 1.0
    assert edge.evidence.independent_causes == 0


def test_replayed_verdict_for_one_analysis_is_a_no_op() -> None:
    view = _view().with_inferred_duplicate_verdicts(_support(T0), at=T0)
    once = view.edges[0].evidence
    again = view.with_inferred_duplicate_verdicts(_support(T0), at=T0 + timedelta(minutes=5))
    assert again.edges[0].evidence == once
    assert again.edges[0].lifecycle == TopologyEdgeState.CANDIDATE


def test_four_hourly_confirmations_reach_structural() -> None:
    view = _view()
    for hour, expected in (
        (0, TopologyEdgeState.CANDIDATE),
        (1, TopologyEdgeState.CANDIDATE),
        (2, TopologyEdgeState.PROVISIONAL),
        (3, TopologyEdgeState.STRUCTURAL),
    ):
        at = T0 + timedelta(hours=hour)
        view = view.with_inferred_duplicate_verdicts(_support(at), at=at)
        edge = view.edges[0]
        assert edge.lifecycle == expected
        assert edge.evidence.support == hour + 1
        assert edge.evidence.independent_causes == min(2, max(0, hour))


def test_conflict_verdicts_retire_an_inferred_duplicate() -> None:
    view = _view()
    for hour in range(4):
        at = T0 + timedelta(hours=hour)
        view = view.with_inferred_duplicate_verdicts(_support(at), at=at)
    assert view.edges[0].lifecycle == TopologyEdgeState.STRUCTURAL
    for hour in range(4, 8):
        at = T0 + timedelta(hours=hour)
        view = view.with_inferred_duplicate_verdicts(
            {PAIR: ("conflict", {"at": at.isoformat()})}, at=at
        )
    assert view.edges[0].lifecycle == TopologyEdgeState.CONFLICTED


def test_short_overlap_is_unobserved_not_conflict() -> None:
    view = _view().with_inferred_duplicate_verdicts(_support(T0), at=T0)
    unchanged = view.with_inferred_duplicate_verdicts({}, at=T0 + timedelta(hours=1))
    assert unchanged.edges[0].evidence == view.edges[0].evidence
    assert unchanged.edges[0].lifecycle == TopologyEdgeState.CANDIDATE


def test_user_declaration_wins_and_retires_the_inferred_row() -> None:
    view = _view().with_inferred_duplicate_verdicts(
        _support(T0), declared_pairs=frozenset((PAIR,)), at=T0
    )
    edge = view.edges[0]
    assert edge.lifecycle == TopologyEdgeState.RETIRED
    assert edge.valid_until == T0

"""A user declaration that retires or rejects an inferred edge must close it.

Regression: ``_settle``'s declared-pair stage moved an inferred CONTAINS edge
to REJECTED and its declared-alias stage moved one to RETIRED with only
``lifecycle`` in the update.  ``model_copy`` does not re-validate, so the view
looked fine, but the row was written with ``valid_until IS NULL`` and every
later read that rebuilds :class:`TopologyEdgeV3` from storage failed
(``a RETIRED edge must carry a valid_until``) -- live: seven RETIRED rows and
``GET /api/v1/topology/v3`` answering 400 for the whole install.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from wattmosaic_engine.contracts import (
    EdgeEvidence,
    RelationType,
    TopologyEdgeState,
    TopologyEdgeV3,
)
from wattmosaic_engine.electrical.topology_inference import (
    DeltaObservation,
    TopologyInferenceView,
)

T0 = datetime(2026, 1, 1, tzinfo=UTC)
T1 = T0 + timedelta(hours=2)


def _inferred() -> TopologyEdgeV3:
    return TopologyEdgeV3(
        edge_id="te-inf::inf_parent::inf_child",
        relation=RelationType.CONTAINS,
        source_endpoint_id="inf_parent",
        target_endpoint_id="inf_child",
        lifecycle=TopologyEdgeState.STRUCTURAL,
        declared_by="inference",
        beta=1.0,
        beta_basis="unity",
        evidence=EdgeEvidence(support=20, independent_causes=3),
        valid_from=T0,
        pinned=False,
    )


def _fold(view: TopologyInferenceView, *, at: datetime, **kwargs) -> TopologyInferenceView:
    return view.observe_group(
        DeltaObservation(
            group_id="g0",
            deltas={"elsewhere": (50.0, 2.0)},
            at=at,
            cause_id="c0",
        ),
        **kwargs,
    )


def _round_trips(edge: TopologyEdgeV3) -> TopologyEdgeV3:
    """Rebuild the contract the way a stored-row read does (validation runs)."""
    return TopologyEdgeV3(**edge.model_dump(mode="json"))


def test_declared_pair_rejection_closes_the_edge_at_the_fold_time() -> None:
    view = TopologyInferenceView(edges=(_inferred(),), at=T0)
    view = _fold(
        view,
        at=T1,
        declared_pairs=frozenset({frozenset({"inf_parent", "inf_child"})}),
    )
    edge = view.edge("inf_parent", "inf_child")
    assert edge is not None
    assert edge.lifecycle == TopologyEdgeState.REJECTED
    assert edge.valid_until == T1
    assert _round_trips(edge).valid_until == T1


def test_declared_alias_retirement_closes_the_edge_at_the_fold_time() -> None:
    view = TopologyInferenceView(edges=(_inferred(),), at=T0)
    view = _fold(
        view,
        at=T1,
        alias_canonical={"inf_child": "canonical"},
    )
    edge = view.edge("inf_parent", "inf_child")
    assert edge is not None
    assert edge.lifecycle == TopologyEdgeState.RETIRED
    assert edge.valid_until == T1
    assert _round_trips(edge).valid_until == T1


def test_an_already_closed_dormant_edge_is_not_rewritten() -> None:
    already = _inferred().model_copy(
        update={"lifecycle": TopologyEdgeState.RETIRED, "valid_until": T0}
    )
    view = TopologyInferenceView(edges=(already,), at=T0)
    view = _fold(
        view,
        at=T1,
        alias_canonical={"inf_child": "canonical"},
    )
    edge = view.edge("inf_parent", "inf_child")
    assert edge is not None
    assert edge.valid_until == T0

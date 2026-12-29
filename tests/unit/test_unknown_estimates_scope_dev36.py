"""Item 162 (dev.36): unknown estimates must not be split across nested scopes.

A published :class:`UnknownEstimate` carries a numeric ``delta_w`` only for a
scope whose **own** reader row is a measured delta in the group and active in
the solve.  A scope that merely shares ancestor rows with a stepped reader
stays ``delta_w=None`` (absent, never 0) and a single reader's measured step
is never split into several numeric unknown rows.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from wattmosaic_engine.contracts import (
    EventGroup,
    EventGroupStatus,
    EvidenceRef,
    ReaderDelta,
    SubEvent,
    SubEventKind,
    VersionTriple,
)
from wattmosaic_engine.electrical.operator import (
    build_observation_operator,
    clear_operator_cache,
)
from wattmosaic_engine.inference.orchestrator import infer_group
from wattmosaic_engine.runtime.interfaces import UnknownPrior

from tests.support.fakes import (
    FakeMapping,
    FakeModelSet,
    FakeResidual,
    FakeTopology,
    InMemoryHistory,
    InMemoryMatchStore,
)

T0 = datetime(2026, 12, 28, 12, 0, 0, tzinfo=UTC)
VT = VersionTriple(
    topology_version_id="topo-1",
    mapping_version_id="map-1",
    model_set_id="mset-1",
)


def _reader_delta(
    reader: str, delta_w: float | None, sigma_w: float | None = 1.0
) -> ReaderDelta:
    return ReaderDelta(
        reader_id=reader,
        delta_w=delta_w,
        sigma_w=None if delta_w is None else sigma_w,
        completeness="missing" if delta_w is None else "complete",
        evidence_ref=(
            None
            if delta_w is None
            else EvidenceRef(kind="observation", id=reader)
        ),
    )


def _group(deltas: list[ReaderDelta], group_id: str = "grp-dev36") -> EventGroup:
    return EventGroup(
        group_id=group_id,
        revision=1,
        status=EventGroupStatus.CONFIRMED,
        opened_at=T0,
        closed_at=T0,
        sub_events=[
            SubEvent(
                sub_event_id="se-reader",
                kind=SubEventKind.READER_STEP,
                ref=EvidenceRef(kind="event_evidence", id="evd-dev36"),
                observed_at=T0,
                timestamp_uncertainty_s=0.0,
            )
        ],
        reader_deltas=deltas,
        versions=VT,
    )


def _operator(tree: dict[str, Any], readers: tuple[str, ...]) -> Any:
    clear_operator_cache()
    return build_observation_operator(
        FakeTopology.from_tree(tree),
        FakeMapping.from_pairs({}),
        None,
        readers,
        (),
        T0,
    )


def _unknown_by_scope(result: Any) -> dict[str, float | None]:
    return {u.scope_reader_id: u.delta_w for u in result.unknown_estimates}


def _infer(group: EventGroup, operator: Any) -> Any:
    return infer_group(
        group,
        operator,
        FakeModelSet.fixed({}),
        FakeResidual(
            UnknownPrior(scope_reader_id="x", mu_w=0.0, sigma_w=50.0, lambda_u=0.25)
        ),
        InMemoryHistory(),
        InMemoryMatchStore(),
        VT,
        lambda: T0,
    )


def test_nested_reader_delta_publishes_numeric_only_for_stepped_scope() -> None:
    readers = ("Main", "l2", "child")
    operator = _operator({"Main": {"l2": {"child": {}}}}, readers)
    result = _infer(_group([_reader_delta("l2", 180.883)]), operator)
    by_scope = _unknown_by_scope(result)
    assert by_scope["l2"] is not None
    assert 0.0 < by_scope["l2"] <= 180.883 + 1e-6
    # The child shares the l2 row and the parent shares the ancestor chain,
    # but neither has its own measured step: absent, never a split or a zero.
    assert by_scope["child"] is None
    assert by_scope["Main"] is None
    numeric = {scope for scope, value in by_scope.items() if value is not None}
    assert numeric == {"l2"}


def test_two_sibling_readers_stepping_each_get_their_own_numeric_row() -> None:
    readers = ("Main", "sib1", "sib2")
    operator = _operator({"Main": {"sib1": {}, "sib2": {}}}, readers)
    result = _infer(
        _group([_reader_delta("sib1", 40.0), _reader_delta("sib2", 10.0)]),
        operator,
    )
    by_scope = _unknown_by_scope(result)
    assert by_scope["sib1"] == pytest.approx(40.0, abs=0.01)
    assert by_scope["sib2"] == pytest.approx(10.0, abs=0.01)
    assert by_scope["Main"] is None
    numeric = {scope for scope, value in by_scope.items() if value is not None}
    assert numeric == {"sib1", "sib2"}


def test_missing_delta_row_stays_none_never_zero() -> None:
    readers = ("Main", "l2", "child")
    operator = _operator({"Main": {"l2": {"child": {}}}}, readers)
    result = _infer(
        _group(
            [
                _reader_delta("l2", 50.0),
                _reader_delta("child", None),
                _reader_delta("Main", None),
            ]
        ),
        operator,
    )
    by_scope = _unknown_by_scope(result)
    assert by_scope["l2"] is not None
    assert 0.0 < by_scope["l2"] <= 50.0 + 1e-6
    assert by_scope["child"] is None
    assert by_scope["Main"] is None


def test_scope_with_own_real_zero_step_reports_zero() -> None:
    readers = ("Main", "child")
    operator = _operator({"Main": {"child": {}}}, readers)
    result = _infer(_group([_reader_delta("child", 0.0)]), operator)
    by_scope = _unknown_by_scope(result)
    assert by_scope["child"] is not None
    assert by_scope["child"] == pytest.approx(0.0)
    assert by_scope["Main"] is None


def test_replay_shape_of_grp_01fcc213e52a8b6c_has_no_lights_ct2_split() -> None:
    # The live bundle builds the operator from the delta readers only; the
    # unstepped child lights_ct2 is a missing-child scope on l2's row.
    readers = ("refoss_main_panel_l2", "main_floor_furnace")
    operator = _operator(
        {
            "main": {
                "refoss_main_panel_l2": {"refoss_main_panel_lights_ct2": {}},
                "main_floor_furnace": {},
            }
        },
        readers,
    )
    result = _infer(
        _group(
            [
                _reader_delta("refoss_main_panel_l2", 180.883),
                _reader_delta("main_floor_furnace", 3.609),
            ],
            group_id="grp-01fcc213e52a8b6c",
        ),
        operator,
    )
    by_scope = _unknown_by_scope(result)
    # lights_ct2 had no step and no published row, even though it shares l2.
    assert "refoss_main_panel_lights_ct2" not in by_scope
    assert by_scope["refoss_main_panel_l2"] is not None
    assert by_scope["main_floor_furnace"] is not None
    numeric = {scope for scope, value in by_scope.items() if value is not None}
    assert numeric == {"refoss_main_panel_l2", "main_floor_furnace"}
    # The l2 scope's numeric delta never exceeds the measured l2 step.
    assert 0.0 < by_scope["refoss_main_panel_l2"] <= 180.883 + 1e-6
    assert by_scope["main_floor_furnace"] == pytest.approx(3.609, abs=0.01)


def test_nested_parent_and_child_both_stepping_do_not_exceed_each_step() -> None:
    readers = ("Main", "l2", "child")
    operator = _operator({"Main": {"l2": {"child": {}}}}, readers)
    result = _infer(
        _group([_reader_delta("l2", 100.0), _reader_delta("child", 40.0)]),
        operator,
    )
    by_scope = _unknown_by_scope(result)
    assert by_scope["l2"] is not None
    assert by_scope["child"] is not None
    assert by_scope["Main"] is None
    assert by_scope["child"] == pytest.approx(40.0, abs=0.01)
    # Dev.38 item 205: l2's own measured delta is 100.0, so its unknown is
    # reconciled to the measurement rather than the solver's 60 W split.
    assert by_scope["l2"] == pytest.approx(100.0, abs=1e-6)
    assert by_scope["l2"] <= 100.0 + 1e-6


def test_all_unconstrained_scopes_stay_none() -> None:
    readers = ("Main", "l2", "child")
    operator = _operator({"Main": {"l2": {"child": {}}}}, readers)
    result = _infer(
        _group(
            [
                _reader_delta("l2", None),
                _reader_delta("child", None),
                _reader_delta("Main", None),
            ]
        ),
        operator,
    )
    assert all(value is None for value in _unknown_by_scope(result).values())

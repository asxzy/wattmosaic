"""Item 205 (dev.38): unknown delta reconciles to its own reader's measured delta.

For every scope whose own reader row has a numeric delta in the group, the
published ``UnknownEstimate.delta_w`` must equal that numeric reader delta
(item 185 rule), even when the ridge solver's ``u`` differs slightly or is
aliased by nested rows.  Scopes without an own numeric delta keep the existing
``None`` / constrained behaviour; synthetic missing-child scopes are never
published, and the steady path is unaffected.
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
from wattmosaic_engine.inference.orchestrator import infer_group, infer_steady
from wattmosaic_engine.runtime.interfaces import HeldReading, UnknownPrior

from tests.support.fakes import (
    FakeMapping,
    FakeModelSet,
    FakeResidual,
    FakeTopology,
    InMemoryHistory,
    InMemoryMatchStore,
)

T0 = datetime(2026, 12, 29, 3, 7, 0, tzinfo=UTC)
VT = VersionTriple(
    topology_version_id="topo-1", mapping_version_id="map-1", model_set_id="mset-1"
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
            None if delta_w is None else EvidenceRef(kind="observation", id=reader)
        ),
    )


def _group(deltas: list[ReaderDelta], group_id: str = "grp-dev38") -> EventGroup:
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
                ref=EvidenceRef(kind="event_evidence", id="evd-dev38"),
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


def _infer(group: EventGroup, operator: Any) -> Any:
    return infer_group(
        group,
        operator,
        FakeModelSet.fixed({}),
        FakeResidual(
            UnknownPrior(scope_reader_id="x", mu_w=0.0, sigma_w=200.0, lambda_u=0.25)
        ),
        InMemoryHistory(),
        InMemoryMatchStore(),
        VT,
        lambda: T0,
    )


def _unknown_by_scope(result: Any) -> dict[str, float | None]:
    return {u.scope_reader_id: u.delta_w for u in result.unknown_estimates}


TREE = {
    "refoss_main_panel_l1": {
        "refoss_main_panel_ensuite_in_floor_heating": {},
        "refoss_sub_panel_l2": {
            "refoss_sub_panel_bar_fridge_1": {},
            "refoss_sub_panel_boiler": {},
            "refoss_sub_panel_upper_floor_hrv": {},
            "garage_plug": {},
            "phantom": {},
        },
    }
}


def test_own_reader_numeric_delta_matches_unknown_delta() -> None:
    operator = _operator(TREE, ("refoss_main_panel_l1",))
    result = _infer(
        _group([_reader_delta("refoss_main_panel_l1", 105.188, 19.093717185605847)]),
        operator,
    )
    by_scope = _unknown_by_scope(result)
    assert set(by_scope) == {"refoss_main_panel_l1"}
    assert by_scope["refoss_main_panel_l1"] == pytest.approx(105.188, abs=1e-6)


def test_own_reader_missing_delta_stays_null() -> None:
    operator = _operator(TREE, ("refoss_main_panel_l1",))
    result = _infer(
        _group([_reader_delta("refoss_main_panel_l1", None, None)]),
        operator,
    )
    by_scope = _unknown_by_scope(result)
    assert set(by_scope) == {"refoss_main_panel_l1"}
    assert by_scope["refoss_main_panel_l1"] is None


def test_synthetic_missing_child_scope_is_not_published() -> None:
    operator = _operator(TREE, ("refoss_main_panel_l1",))
    result = _infer(
        _group([_reader_delta("refoss_main_panel_l1", 105.188)]),
        operator,
    )
    scopes = {u.scope_reader_id for u in result.unknown_estimates}
    assert "garage_plug" not in scopes
    assert "phantom" not in scopes
    assert "refoss_main_panel_ensuite_in_floor_heating" not in scopes


def test_multi_reader_group_all_own_reader_unknowns_match_measured() -> None:
    readers = (
        "refoss_sub_panel_bar_fridge_1",
        "refoss_sub_panel_upper_floor_hrv",
        "refoss_main_panel_l1",
        "refoss_sub_panel_l2",
        "refoss_sub_panel_boiler",
    )
    measured = {
        "refoss_sub_panel_bar_fridge_1": -21.756,
        "refoss_sub_panel_upper_floor_hrv": -141.56,
        "refoss_main_panel_l1": -167.906,
        "refoss_sub_panel_l2": -159.8325,
        "refoss_sub_panel_boiler": -10.181,
    }
    operator = _operator(TREE, readers)
    result = _infer(
        _group([_reader_delta(reader, measured[reader]) for reader in readers]),
        operator,
    )
    by_scope = _unknown_by_scope(result)
    assert set(by_scope) == set(readers)
    for reader in readers:
        assert by_scope[reader] == pytest.approx(measured[reader], abs=1e-6), reader


def test_steady_path_unknown_estimates_unaffected() -> None:
    """The steady call passes no reader_deltas and keeps solver/None behaviour."""
    operator = _operator({"Main": {"Circuit A": {}}}, ("Main", "Circuit A"))
    readings = {
        "Main": HeldReading(value=100.0, held_since=T0, last_confirmed_at=T0, state="held"),
        "Circuit A": HeldReading(
            value=100.0, held_since=T0, last_confirmed_at=T0, state="held"
        ),
    }
    class _Established:
        def identities(self) -> dict[tuple[str, str], float]:
            return {}

        def groups(self) -> dict[str, tuple[str, ...]]:
            return {}

    result = infer_steady(
        readings,
        operator,
        FakeModelSet.fixed({}),
        FakeResidual(
            UnknownPrior(scope_reader_id="Main", mu_w=0.0, sigma_w=50.0, lambda_u=0.25)
        ),
        _Established(),  # type: ignore[arg-type]
        VT,
        lambda: T0,
    )
    # Smoke-check the steady result publishes unknown rows without crashing.
    assert isinstance(result.unknown_estimates, list)
    for estimate in result.unknown_estimates:
        assert estimate.scope_reader_id in {"Main", "Circuit A"}

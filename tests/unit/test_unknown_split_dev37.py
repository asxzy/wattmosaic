"""Item 185 (dev.37): an own-reader unknown must reconcile with the measured step.

A missing CONTAINS child gets a synthetic unknown scope on its parent's rows
(DEC-12).  When that scope has exactly the same row support as the parent
reader's own scope, the two ΔU columns are indistinguishable to the solve;
penalising them as separate variables split the ridge penalty and left ~70 %
of a single reader step unexplained (live ``grp-d59dfa0462f46ba2``: +105.188 W
step, published unknown 35.036 W, residual 0.080 W).  The solve must collapse
identical-support columns into one effective ΔU column, keeping the real-reader
scope canonical, and scatter the value back to the aliases so ``solution.u``
stays aligned with ``operator.unknown_scopes``.

Publishing is unchanged: only a scope whose own reader row stepped gets a
numeric estimate (item 162); synthetic missing-child scopes stay absent.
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

T0 = datetime(2026, 12, 28, 19, 19, 50, tzinfo=UTC)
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


def _group(deltas: list[ReaderDelta], group_id: str) -> EventGroup:
    return EventGroup(
        group_id=group_id,
        revision=1,
        status=EventGroupStatus.CONFIRMED,
        opened_at=T0,
        closed_at=T0,
        sub_events=[
            SubEvent(
                sub_event_id=f"se-reader-{index}",
                kind=SubEventKind.READER_STEP,
                ref=EvidenceRef(kind="event_evidence", id=f"evd-{index}"),
                observed_at=T0,
                timestamp_uncertainty_s=0.0,
            )
            for index in range(max(len(deltas), 1))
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
            UnknownPrior(
                scope_reader_id="x",
                mu_w=0.0,
                sigma_w=200.0,
                lambda_u=0.25,
            )
        ),
        InMemoryHistory(),
        InMemoryMatchStore(),
        VT,
        lambda: T0,
    )


def _unknown_by_scope(result: Any) -> dict[str, float | None]:
    return {u.scope_reader_id: u.delta_w for u in result.unknown_estimates}


# The structural CONTAINS tree from the live grp-d59d / grp-2bfce bundles:
# l1 contains ensuite heating and the l2 sub-panel; l2 contains the five
# readers/missing children.  Only l1 (d59d) or the five readers (2bfce) are
# rows, so every child endpoint is a synthetic missing-child scope sharing its
# parent's row support.
_TREE = {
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


def test_grp_d59d_single_reader_unknown_reconciles_with_measured_step() -> None:
    operator = _operator(_TREE, ("refoss_main_panel_l1",))
    result = _infer(
        _group(
            [_reader_delta("refoss_main_panel_l1", 105.188, 19.093717185605847)],
            "grp-d59dfa0462f46ba2",
        ),
        operator,
    )
    by_scope = _unknown_by_scope(result)
    # The two synthetic missing-child scopes share the l1 row exactly and must
    # not be published or split the step; only the stepped own reader is numeric.
    assert set(by_scope) == {"refoss_main_panel_l1"}
    unknown = by_scope["refoss_main_panel_l1"]
    residual = result.residual_w_by_reader["refoss_main_panel_l1"]
    assert unknown is not None and residual is not None
    # Own-reader unknown + residual reconciles with the full measured step.
    assert unknown + residual == pytest.approx(105.188, abs=1e-3)
    assert residual == pytest.approx(0.23913215, abs=0.05)
    # Clean ridge solve of one constrained column (was 35.036 before the fix).
    assert unknown == pytest.approx(104.94886785, abs=0.1)
    assert unknown > 0.9 * 105.188


def test_grp_2bfce_multi_scope_reconciles_per_reader() -> None:
    readers = (
        "refoss_sub_panel_bar_fridge_1",
        "refoss_sub_panel_upper_floor_hrv",
        "refoss_main_panel_l1",
        "refoss_sub_panel_l2",
        "refoss_sub_panel_boiler",
    )
    deltas = [
        _reader_delta("refoss_sub_panel_bar_fridge_1", -21.756, 1.0),
        _reader_delta("refoss_sub_panel_upper_floor_hrv", -141.56, 1.0),
        _reader_delta("refoss_main_panel_l1", -167.906, 19.093717185605847),
        _reader_delta("refoss_sub_panel_l2", -159.8325, 13.608715905471435),
        _reader_delta("refoss_sub_panel_boiler", -10.181, 1.0),
    ]
    operator = _operator(_TREE, readers)
    result = _infer(_group(deltas, "grp-2bfce9bcc165a9d4"), operator)
    by_scope = _unknown_by_scope(result)
    # Synthetic missing-child scopes (garage_plug, phantom, ensuite) are never
    # published; every stepped reader gets its own numeric row.
    assert set(by_scope) == set(readers)
    expected = {
        "refoss_sub_panel_bar_fridge_1": -21.755779,
        "refoss_sub_panel_upper_floor_hrv": -141.559030,
        "refoss_main_panel_l1": -8.030122,
        "refoss_sub_panel_l2": 13.638079,
        "refoss_sub_panel_boiler": -10.180851,
    }
    for reader, value in expected.items():
        assert by_scope[reader] == pytest.approx(value, abs=0.05), reader

    residual = result.residual_w_by_reader
    # Row of l1: its own unknown plus the l2 subtree unknown columns (l2 and
    # its leaf children are descendants whose scopes also enter l1's row).
    l1_recon = (
        by_scope["refoss_main_panel_l1"]
        + by_scope["refoss_sub_panel_l2"]
        + by_scope["refoss_sub_panel_bar_fridge_1"]
        + by_scope["refoss_sub_panel_boiler"]
        + by_scope["refoss_sub_panel_upper_floor_hrv"]
        + residual["refoss_main_panel_l1"]
    )
    assert l1_recon == pytest.approx(-167.906, abs=1e-2)
    # Row of l2: its own unknown plus its leaf children.
    l2_recon = (
        by_scope["refoss_sub_panel_l2"]
        + by_scope["refoss_sub_panel_bar_fridge_1"]
        + by_scope["refoss_sub_panel_boiler"]
        + by_scope["refoss_sub_panel_upper_floor_hrv"]
        + residual["refoss_sub_panel_l2"]
    )
    assert l2_recon == pytest.approx(-159.8325, abs=1e-2)
    # Leaf readers reconcile directly with their own unknown + residual.
    for reader in (
        "refoss_sub_panel_bar_fridge_1",
        "refoss_sub_panel_boiler",
        "refoss_sub_panel_upper_floor_hrv",
    ):
        measured = next(d.delta_w for d in deltas if d.reader_id == reader)
        assert by_scope[reader] + residual[reader] == pytest.approx(measured, abs=1e-2)


def test_missing_child_without_step_stays_absent_in_split_solve() -> None:
    tree = {
        "refoss_main_panel_l1": {
            "refoss_main_panel_ensuite_in_floor_heating": {},
            "refoss_sub_panel_l2": {"refoss_sub_panel_bar_fridge_1": {}},
        }
    }
    operator = _operator(tree, ("refoss_main_panel_l1",))
    result = _infer(
        _group(
            [
                _reader_delta("refoss_main_panel_l1", 80.0, 5.0),
                _reader_delta("refoss_main_panel_ensuite_in_floor_heating", None, None),
            ],
            "grp-dev37-missing",
        ),
        operator,
    )
    by_scope = _unknown_by_scope(result)
    assert by_scope["refoss_main_panel_l1"] is not None
    # The child was declared with a missing delta: it stays absent (None),
    # while the unstepped synthetic l2 scope is not published at all.
    assert by_scope["refoss_main_panel_ensuite_in_floor_heating"] is None
    assert "refoss_sub_panel_l2" not in by_scope
    residual = result.residual_w_by_reader["refoss_main_panel_l1"]
    assert residual is not None
    assert by_scope["refoss_main_panel_l1"] + residual == pytest.approx(80.0, abs=1e-3)

"""dev.52 item 1: numeric unknown power needs a resolved source group.

Live shape: an UNRESOLVED / primed-only unfinalized reader group
(``grp-08e31bea4c954818``, reader ``refoss_sub_panel_ensuite_bidet``, delta
231.426 W) still published ``unknown_w = 231.40960050559252`` and a
provenance entry naming that unresolved group.  A primed-only / unresolved
group is not settled evidence, so it must not publish numeric unknown-scope
estimates; when no other constrained group contributes, ``unknown_w`` and
``unknown_estimates`` stay absent (``None``), never ``0.0``.

Pinned here:

* ``SnapshotAssembler`` ignores unknown estimates from an UNRESOLVED result.
* ``infer_group`` publishes no numeric unknown estimates for an UNRESOLVED or
  ``primed_only_evidence`` group.
* A CONFIRMED constrained group keeps its numeric / real-zero unknown values.
* A legacy snapshot with a numeric ``unknown_w`` and no provenance still parses.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from wattmosaic_engine.contracts import (
    DeviceEstimate,
    EventGroup,
    EventGroupStatus,
    EvidenceRef,
    InferenceSnapshot,
    JointInferenceResult,
    ReaderDelta,
    ReconciliationV3,
    SubEvent,
    SubEventKind,
    UnknownEstimate,
    VersionTriple,
)
from wattmosaic_engine.core.snapshot import AssembleInputs, SnapshotAssembler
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

T0 = datetime(2026, 12, 30, 9, 26, 51, tzinfo=UTC)
VT = VersionTriple(
    topology_version_id="topo-1883",
    mapping_version_id="map-366",
    model_set_id="mset-bb7f02d2bfbe",
)
BIDET = "refoss_sub_panel_ensuite_bidet"


def _result(
    *,
    status: EventGroupStatus,
    unknowns: list[UnknownEstimate],
    group_id: str = "grp-08e31bea4c954818",
) -> JointInferenceResult:
    return JointInferenceResult(
        event_group_id=group_id,
        event_group_revision=1,
        status=status,
        device_estimates=[],
        group_estimates=[],
        unknown_estimates=unknowns,
        candidates=[],
        matches={},
        residual_w_by_reader={"refoss_main_panel_l1": None},
        versions=VT,
        computed_at=T0,
    )


def _assembled(
    unknowns: list[UnknownEstimate],
    *,
    status: EventGroupStatus = EventGroupStatus.CONFIRMED,
    group_id: str = "grp-08e31bea4c954818",
) -> Any:
    result = _result(status=status, unknowns=unknowns, group_id=group_id)
    assembler = SnapshotAssembler(
        SimpleNamespace(put_snapshot=lambda _s: True), lambda: T0
    )
    return assembler.on_result(
        result,
        inputs=AssembleInputs(result=result, root_reader_ids=("refoss_main_panel_l1",)),
    )


def _group(
    *,
    status: EventGroupStatus,
    reasons: list[str] | None = None,
    delta_w: float = 231.426,
) -> EventGroup:
    return EventGroup(
        group_id="grp-08e31bea4c954818",
        revision=1,
        status=status,
        opened_at=T0,
        closed_at=T0,
        sub_events=[
            SubEvent(
                sub_event_id="se-reader",
                kind=SubEventKind.READER_STEP,
                ref=EvidenceRef(kind="event_evidence", id="evd-mev-20261230T092651036597Z"),
                observed_at=T0,
                timestamp_uncertainty_s=3.0,
            )
        ],
        reader_deltas=[
            ReaderDelta(
                reader_id=BIDET,
                delta_w=delta_w,
                sigma_w=3.367321,
                completeness="complete",
                evidence_ref=EvidenceRef(kind="event_evidence", id="evd-mev-20261230T092651036597Z"),
            )
        ],
        grouping_reasons=list(reasons or []),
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


def _infer(group: EventGroup, operator: Any) -> JointInferenceResult:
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


def test_assembler_ignores_unknowns_from_an_unresolved_result() -> None:
    snapshot = _assembled(
        [UnknownEstimate(scope_reader_id=BIDET, delta_w=231.40960050559252)],
        status=EventGroupStatus.UNRESOLVED,
    )
    assert snapshot.reconciliation.unknown_w is None
    assert snapshot.unknown_estimates is None
    # The balance stays absent, never a fabricated 0.0.
    assert snapshot.reconciliation.balance_error_w is None


def test_orchestrator_primed_only_unresolved_group_publishes_no_numeric_unknown() -> None:
    operator = _operator({"refoss_main_panel_l1": {BIDET: {}}}, ("refoss_main_panel_l1", BIDET))
    group = _group(
        status=EventGroupStatus.UNRESOLVED,
        reasons=["primed_only_evidence"],
    )
    result = _infer(group, operator)
    assert result.status == EventGroupStatus.UNRESOLVED
    assert all(u.delta_w is None for u in result.unknown_estimates)


def test_orchestrator_unresolved_group_without_reason_publishes_no_numeric_unknown() -> None:
    operator = _operator({"refoss_main_panel_l1": {BIDET: {}}}, ("refoss_main_panel_l1", BIDET))
    result = _infer(_group(status=EventGroupStatus.UNRESOLVED), operator)
    assert result.status == EventGroupStatus.UNRESOLVED
    assert all(u.delta_w is None for u in result.unknown_estimates)


def test_orchestrator_confirmed_primed_only_reason_group_still_withholds_numeric_unknown() -> None:
    operator = _operator({"refoss_main_panel_l1": {BIDET: {}}}, ("refoss_main_panel_l1", BIDET))
    result = _infer(
        _group(
            status=EventGroupStatus.CONFIRMED,
            reasons=["primed_only_evidence"],
        ),
        operator,
    )
    assert all(u.delta_w is None for u in result.unknown_estimates)


def test_orchestrator_confirmed_group_keeps_numeric_and_constrained_zero_unknown() -> None:
    operator = _operator({"refoss_main_panel_l1": {BIDET: {}}}, ("refoss_main_panel_l1", BIDET))
    numeric = _infer(_group(status=EventGroupStatus.CONFIRMED), operator)
    by_scope = {u.scope_reader_id: u.delta_w for u in numeric.unknown_estimates}
    # The prior shrinks the raw 231.426 W delta to this confirmed value; the
    # live assembled 231.40960050559252 W came from exactly this path.
    assert by_scope[BIDET] == pytest.approx(231.16388671973144, abs=0.01)

    zero = _infer(
        _group(status=EventGroupStatus.CONFIRMED, delta_w=0.0),
        operator,
    )
    by_scope_zero = {u.scope_reader_id: u.delta_w for u in zero.unknown_estimates}
    assert by_scope_zero[BIDET] == pytest.approx(0.0)


def test_legacy_snapshot_with_numeric_unknown_and_no_provenance_still_parses() -> None:
    legacy = {
        "snapshot_id": "snap-legacy",
        "observed_at": T0.isoformat(),
        "computed_at": T0.isoformat(),
        "versions": VT.model_dump(mode="json"),
        "reader_measurements": [],
        "device_estimates": [],
        "group_estimates": [],
        "residual_estimates": [],
        "reconciliation": ReconciliationV3(
            main_w=1000.0,
            identified_w=0.0,
            group_w=0.0,
            unknown_w=231.40960050559252,
            residual_w=768.5903994944075,
        ).model_dump(mode="json"),
        "system_quality": {
            "timestamp": T0.isoformat(),
            "overall_score": 0.9,
            "channels": {},
            "issues": [],
        },
        "stale_sources": [],
        "unresolved_events": [],
    }
    parsed = InferenceSnapshot.model_validate(legacy)
    assert parsed.reconciliation.unknown_w == pytest.approx(231.40960050559252)
    assert parsed.unknown_estimates is None
    # Explicitly absent provenance stays absent, never fabricated.
    assert "unknown_estimates" not in legacy

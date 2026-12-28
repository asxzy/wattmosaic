"""dev.35: a clean single-light HA toggle with a measured step on its mapped CT.

Design note
-----------
Owner rule (dev.35): when exactly one light's HA state changes and a real
static-to-static CT step appears on the CT that candidate mapping assigns to
that light, the light is admitted to the solve like a confirmed direct mapping
even while its mapping edge is still CANDIDATE.  It gets a numeric point
(the signed CT delta), bounds and a confidence vector; the whole CT delta is
consumed by that light, no other (untouched modeled/unmodeled/variable) load
gets any watts, and the learning observation is emitted (the existing learning
gate still decides trainability/promotability).

The blanket item-30 / HB §18 block on candidate mappings stays for every case
that is not clean: multi-light scenes, no step on the mapped CT (or a step on
an unrelated reader only), concurrent independent behavioural HA change,
unlinked HA event, sign conflict (ON with a negative CT step, OFF with a
positive one), zero/zero-width/missing delta.  Those keep `point_w=None` and
`unavailable_reason="shared_ct_mapping_unconfirmed"`.

These tests are the failing-first pins for the minimal orchestrator change.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from wattmosaic_engine.contracts import (
    DeltaPrior,
    EdgeEvidence,
    EdgeLifecycleV3,
    EstimateStatus,
    EventGroup,
    EventGroupStatus,
    EvidenceRef,
    HAEvent,
    IdentifiabilityStatus,
    MappingEdge,
    Observability,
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
from wattmosaic_engine.learning.observations import build_observations
from wattmosaic_engine.learning.promotion import (
    MIN_INDEPENDENT_EVENTS,
    independent_event_count,
)
from wattmosaic_engine.learning.sample_filter import GateInputs, evaluate_gate
from wattmosaic_engine.runtime.interfaces import UnknownPrior

from tests.support.fakes import (
    FakeModelSet,
    FakeResidual,
    FakeTopology,
    InMemoryHistory,
    InMemoryMatchStore,
)

T0 = datetime(2026, 12, 28, 7, 56, 7, 604865, tzinfo=UTC)
VT = VersionTriple(
    topology_version_id="topo-1700",
    mapping_version_id="map-336",
    model_set_id="mset-8bd7f0514944",
)
CT1 = "refoss_main_panel_lights_ct1"
CT2 = "refoss_main_panel_lights_ct2"
L2 = "refoss_main_panel_l2"
MAIN = "refoss_main_panel_l1"
TOILET = "dev_auto_basement_bathroom_basement_bathroom_toilet_pot_lights"
THEATER = "dev_auto_media_room_basement_theater_pot_lights"
ENS = "dev_auto_master_ensuite_upstairs_hallway_strip_light"
HRV = "dev_auto_upper_floor_hrv_running"


class _View:
    def __init__(self, edges: list[MappingEdge]) -> None:
        self._edges = tuple(edges)
        hidden = {EdgeLifecycleV3.RETIRED.value, EdgeLifecycleV3.REJECTED.value}
        self._pairs = {
            (e.subject_kind, e.subject_id): e.endpoint_id
            for e in self._edges
            if str(getattr(e.lifecycle, "value", e.lifecycle)) not in hidden
        }

    def edges(self) -> tuple[MappingEdge, ...]:
        return self._edges

    def edge_lifecycle(self, subject: tuple[str, str]) -> EdgeLifecycleV3 | None:
        for edge in self._edges:
            if (edge.subject_kind, edge.subject_id) != subject:
                continue
            value = str(getattr(edge.lifecycle, "value", edge.lifecycle))
            if value in {EdgeLifecycleV3.RETIRED.value, EdgeLifecycleV3.REJECTED.value}:
                continue
            return EdgeLifecycleV3(value)
        return None

    def most_specific_reader(self, subject: tuple[str, str]) -> str | None:
        return self._pairs.get((subject[0], subject[1]))

    def subjects_on(self, reader_id: str) -> tuple[tuple[str, str], ...]:
        return tuple(sorted(s for s, r in self._pairs.items() if r == reader_id))


def _edge(
    subject: str,
    reader: str,
    lifecycle: EdgeLifecycleV3,
    *,
    declared_by: str = "user",
    observability: Observability = Observability.DIRECT,
) -> MappingEdge:
    return MappingEdge(
        mapping_edge_id=f"m::{subject}->{reader}-{lifecycle.value}",
        subject_kind="device",
        subject_id=subject,
        endpoint_id=reader,
        observability=observability,
        lifecycle=lifecycle,
        declared_by=declared_by,  # type: ignore[arg-type]
        evidence=EdgeEvidence(),
        valid_from=T0 - timedelta(days=1),
    )


def _operator(
    edges: list[MappingEdge],
    subjects: tuple[tuple[str, str], ...],
    readers: tuple[str, ...] = (MAIN, CT1),
    topology: FakeTopology | None = None,
) -> Any:
    clear_operator_cache()
    tree = topology or FakeTopology.from_tree({MAIN: {CT1: {}}})
    return build_observation_operator(tree, _View(edges), None, readers, subjects, T0)


def _ha(
    entity: str,
    *,
    to_state: str = "on",
    at: datetime = T0,
) -> HAEvent:
    return HAEvent.make(
        entity_id=entity,
        observed_at=at,
        received_at=at,
        from_state="off" if to_state == "on" else "on",
        to_state=to_state,
        linked=True,
    )


def _ha_sub(event: HAEvent, sub_id: str | None = None) -> SubEvent:
    return SubEvent(
        sub_event_id=sub_id or f"sub-ha-{event.event_id}",
        kind=SubEventKind.HA_STATE,
        ref=EvidenceRef(kind="ha_event", id=event.event_id),
        observed_at=event.observed_at,
        timestamp_uncertainty_s=0.0,
    )


def _reader_sub(reader: str, sub_id: str | None = None) -> SubEvent:
    return SubEvent(
        sub_event_id=sub_id or f"sub-step-{reader}",
        kind=SubEventKind.READER_STEP,
        ref=EvidenceRef(kind="event_evidence", id=f"evd-{reader}"),
        observed_at=T0,
        timestamp_uncertainty_s=15.0,
    )


def _delta(
    reader: str,
    delta_w: float | None,
    *,
    sigma_w: float | None = 1.0,
) -> ReaderDelta:
    if delta_w is None:
        return ReaderDelta(
            reader_id=reader,
            delta_w=None,
            sigma_w=None,
            completeness="missing",
        )
    return ReaderDelta(
        reader_id=reader,
        delta_w=delta_w,
        sigma_w=sigma_w,
        completeness="complete",
        evidence_ref=EvidenceRef(kind="event_evidence", id=f"evd-{reader}"),
    )


def _group(
    *,
    group_id: str = "grp-2d39da522f0f022d",
    deltas: list[ReaderDelta] | None = None,
    sub_events: list[SubEvent] | None = None,
    status: EventGroupStatus = EventGroupStatus.CONFIRMED,
) -> EventGroup:
    return EventGroup(
        group_id=group_id,
        revision=2,
        status=status,
        opened_at=T0,
        closed_at=T0 + timedelta(seconds=73) if status != EventGroupStatus.DETECTED else None,
        sub_events=list(sub_events or []),
        reader_deltas=list(deltas or []),
        versions=VT,
    )


def _residual(*scopes: str) -> FakeResidual:
    return FakeResidual(
        UnknownPrior(
            scope_reader_id=scopes[0] if scopes else CT1,
            mu_w=0.0,
            sigma_w=50.0,
            lambda_u=0.25,
        )
    )


def _models(priors: dict[str, float] | None = None) -> FakeModelSet:
    values = priors or {}
    return FakeModelSet.fixed(
        {
            subject: DeltaPrior(
                mean_w=mean,
                sigma_w=5.0,
                sign="pos",
                model_version_id=f"mdl-{subject}",
            )
            for subject, mean in values.items()
        }
    )


def _infer(
    group: EventGroup,
    operator: Any,
    *,
    models: FakeModelSet | None = None,
    residual: FakeResidual | None = None,
    ha_events: dict[str, HAEvent] | None = None,
    ha_subjects: dict[str, tuple[tuple[str, str], ...]] | None = None,
) -> Any:
    return infer_group(
        group,
        operator,
        models or _models(),
        residual or _residual(CT1, CT2, MAIN),
        InMemoryHistory(),
        InMemoryMatchStore(),
        VT,
        lambda: T0,
        ha_subjects={} if ha_subjects is None else ha_subjects,
        ha_events={} if ha_events is None else ha_events,
    )


def _estimate(result: Any, subject_id: str) -> Any:
    return next(
        (e for e in result.device_estimates if e.subject_id == subject_id), None
    )


def _live_edges() -> list[MappingEdge]:
    return [
        _edge(THEATER, CT1, EdgeLifecycleV3.CONFIRMED),
        _edge(
            TOILET,
            CT1,
            EdgeLifecycleV3.CANDIDATE,
            declared_by="auto_placement",
            observability=Observability.INFERRED,
        ),
    ]


def _toilet_event(to_state: str = "on") -> HAEvent:
    return _ha(
        "light.basement_bathroom_basement_bathroom_toilet_pot_lights",
        to_state=to_state,
    )


def _toilet_operator(edges: list[MappingEdge] | None = None) -> Any:
    return _operator(
        edges or _live_edges(),
        (("device", TOILET), ("device", THEATER)),
    )


# --------------------------------------------------------------------------- #
# A. Clean single-light candidate mapping -> numeric watts + confidence.
# --------------------------------------------------------------------------- #


def test_clean_single_candidate_light_on_is_numeric_with_confidence() -> None:
    event = _toilet_event("on")
    operator = _toilet_operator()
    group = _group(
        deltas=[_delta(CT1, 9.8995)],
        sub_events=[_ha_sub(event), _reader_sub(CT1)],
    )
    result = _infer(
        group,
        operator,
        models=_models({THEATER: 91.746}),
        ha_events={event.event_id: event},
        ha_subjects={event.event_id: (("device", TOILET),)},
    )

    toilet = _estimate(result, TOILET)
    assert toilet is not None
    assert toilet.point_w == pytest.approx(9.8995, abs=1e-6)
    assert toilet.status == EstimateStatus.ESTIMATED
    assert toilet.identifiability == IdentifiabilityStatus.IDENTIFIABLE
    assert toilet.method.value == "joint_delta"
    assert toilet.unavailable_reason is None
    assert toilet.source_reader_ids == [CT1]
    assert toilet.confidence.identifiability == pytest.approx(1.0, abs=1e-6)
    assert toilet.confidence.topology_consistency is not None
    assert 0.0 < toilet.confidence.topology_consistency < 1.0
    assert any(
        value is not None and value > 0.0
        for value in toilet.confidence.model_dump().values()
    )

    # Untouched modeled theater gets no watts (dev.29 guard preserved).
    theater = _estimate(result, THEATER)
    if theater is not None:
        assert theater.point_w is None
        assert theater.status == EstimateStatus.UNKNOWN
    assert not any(
        isinstance(e.point_w, (int, float)) for e in result.device_estimates
        if e.subject_id == THEATER
    )


def test_clean_single_candidate_light_off_is_signed_numeric_and_consumes_ct() -> None:
    event = _toilet_event("off")
    operator = _toilet_operator()
    group = _group(
        group_id="grp-2d39da522f0f022d",
        deltas=[_delta(CT1, -6.937)],
        sub_events=[_ha_sub(event), _reader_sub(CT1)],
        status=EventGroupStatus.UNRESOLVED,
    )
    result = _infer(
        group,
        operator,
        models=_models({THEATER: 91.746}),
        ha_events={event.event_id: event},
        ha_subjects={event.event_id: (("device", TOILET),)},
    )

    toilet = _estimate(result, TOILET)
    assert toilet is not None
    assert toilet.point_w == pytest.approx(-6.937, abs=1e-6)
    assert toilet.status == EstimateStatus.ESTIMATED
    assert toilet.identifiability == IdentifiabilityStatus.IDENTIFIABLE
    assert toilet.source_reader_ids == [CT1]
    assert toilet.unavailable_reason is None
    assert result.status == EventGroupStatus.UNRESOLVED
    assert result.residual_w_by_reader.get(CT1) == pytest.approx(0.0, abs=1e-6)
    # No unknown share is fabricated for the consumed CT step.
    assert all(u.delta_w is None for u in result.unknown_estimates)


def test_clean_light_does_not_leak_to_variable_loads_on_other_readers() -> None:
    event = _toilet_event("on")
    topology = FakeTopology.from_tree({MAIN: {CT1: {}, L2: {}}})
    edges = _live_edges() + [
        _edge(HRV, L2, EdgeLifecycleV3.CONFIRMED, declared_by="user"),
    ]
    operator = _operator(
        edges,
        (("device", TOILET), ("device", THEATER), ("device", HRV)),
        readers=(MAIN, CT1, L2),
        topology=topology,
    )
    group = _group(
        group_id="grp-dcc04b2f9fb8715b",
        deltas=[_delta(CT1, 9.8995), _delta(L2, 1416.754, sigma_w=74.132958)],
        sub_events=[_ha_sub(event), _reader_sub(CT1), _reader_sub(L2)],
    )
    result = _infer(
        group,
        operator,
        models=_models({THEATER: 91.746, HRV: 1416.0}),
        residual=_residual(CT1, L2, MAIN),
        ha_events={event.event_id: event},
        ha_subjects={event.event_id: (("device", TOILET),)},
    )

    toilet = _estimate(result, TOILET)
    assert toilet is not None
    assert toilet.point_w == pytest.approx(9.8995, abs=1e-6)
    assert toilet.source_reader_ids == [CT1]
    # The variable-load reader delta is left separate: no untouched load gets it.
    for other in (THEATER, HRV):
        estimate = _estimate(result, other)
        if estimate is not None:
            assert estimate.point_w is None
            assert estimate.status == EstimateStatus.UNKNOWN
    assert result.residual_w_by_reader.get(L2) is None
    assert all(u.delta_w is None for u in result.unknown_estimates)


def test_single_candidate_light_among_other_candidates_wins_only_for_itself() -> None:
    edges = [
        _edge(
            f"lamp-{i}",
            CT1,
            EdgeLifecycleV3.CANDIDATE,
            declared_by="auto_placement",
            observability=Observability.INFERRED,
        )
        for i in range(3)
    ]
    operator = _operator(edges, tuple(("device", f"lamp-{i}") for i in range(3)))
    event = _ha("light.lamp-0")
    group = _group(
        deltas=[_delta(CT1, 45.0)],
        sub_events=[_ha_sub(event), _reader_sub(CT1)],
    )
    result = _infer(
        group,
        operator,
        ha_events={event.event_id: event},
        ha_subjects={event.event_id: (("device", "lamp-0"),)},
    )
    lamp0 = _estimate(result, "lamp-0")
    assert lamp0 is not None and lamp0.point_w == pytest.approx(45.0, abs=1e-6)
    for other in ("lamp-1", "lamp-2"):
        estimate = _estimate(result, other)
        assert estimate is not None
        assert estimate.point_w is None
        assert estimate.unavailable_reason == "shared_ct_mapping_unconfirmed"


# --------------------------------------------------------------------------- #
# C. Learning observation emitted; the gate still applies.
# --------------------------------------------------------------------------- #


def test_clean_light_emits_learning_observation_and_gate_accepts() -> None:
    event = _toilet_event("on")
    operator = _toilet_operator()
    group = _group(
        group_id="grp-0999999999999999",
        deltas=[_delta(CT1, 9.8995)],
        sub_events=[_ha_sub(event), _reader_sub(CT1)],
        status=EventGroupStatus.CONFIRMED,
    )
    result = _infer(
        group,
        operator,
        models=_models({THEATER: 91.746}),
        ha_events={event.event_id: event},
        ha_subjects={event.event_id: (("device", TOILET),)},
    )
    observations = build_observations(result, group, VT, clock=lambda: T0)
    assert len(observations) == 1
    obs = observations[0]
    assert obs.subject_id == TOILET
    assert obs.endpoint_id == CT1
    assert obs.delta_w == pytest.approx(9.8995, abs=1e-6)
    assert obs.identifiability == IdentifiabilityStatus.IDENTIFIABLE

    decision = evaluate_gate(
        obs,
        GateInputs(
            group_status=EventGroupStatus.CONFIRMED,
            measurement_quality_ok=True,
            unknown_share=None,
            independent_event=True,
        ),
        clock=lambda: T0,
    )
    assert decision.accepted is True
    stamped = decision.apply(obs)
    assert stamped.status == "confirmed"
    # The gate still rejects a non-CONFIRMED live group (UNRESOLVED shape).
    rejected = evaluate_gate(
        obs,
        GateInputs(group_status=EventGroupStatus.UNRESOLVED, independent_event=True),
        clock=lambda: T0,
    )
    assert rejected.accepted is False
    assert rejected.rejection_reason is not None
    assert rejected.rejection_reason.value == "group_not_confirmed"

    # Five independent confirmed events clear the promotion event floor.
    assert MIN_INDEPENDENT_EVENTS == 5
    batch = [
        stamped.model_copy(
            update={
                "observation_id": f"obs-{i}",
                "event_group_ref": EvidenceRef(kind="event_group", id=f"grp-{i}"),
            }
        )
        for i in range(5)
    ]
    assert independent_event_count(batch) == 5


# --------------------------------------------------------------------------- #
# D. Honesty cases: still UNKNOWN with an explicit reason.
# --------------------------------------------------------------------------- #


def _assert_unknown_strip(result: Any, subject_id: str) -> Any:
    estimate = _estimate(result, subject_id)
    assert estimate is not None
    assert estimate.point_w is None
    assert estimate.status == EstimateStatus.UNKNOWN
    assert estimate.unavailable_reason == "shared_ct_mapping_unconfirmed"
    return estimate


def test_multi_light_scene_stays_unknown_with_reason() -> None:
    edges = [
        _edge(
            f"lamp-{i}",
            CT1,
            EdgeLifecycleV3.CANDIDATE,
            declared_by="auto_placement",
            observability=Observability.INFERRED,
        )
        for i in range(2)
    ]
    operator = _operator(edges, (("device", "lamp-0"), ("device", "lamp-1")))
    a = _ha("light.lamp-0")
    b = _ha("light.lamp-1")
    group = _group(
        deltas=[_delta(CT1, 45.0)],
        sub_events=[_ha_sub(a), _ha_sub(b, "sub-ha-2"), _reader_sub(CT1)],
    )
    result = _infer(
        group,
        operator,
        ha_events={a.event_id: a, b.event_id: b},
        ha_subjects={
            a.event_id: (("device", "lamp-0"),),
            b.event_id: (("device", "lamp-1"),),
        },
    )
    _assert_unknown_strip(result, "lamp-0")
    _assert_unknown_strip(result, "lamp-1")


def test_no_ct_step_on_mapped_ct_stays_unknown() -> None:
    event = _toilet_event("on")
    group = _group(
        group_id="grp-1615c76e7bc7e7e9",
        deltas=[_delta(CT1, None)],
        sub_events=[_ha_sub(event), _reader_sub(CT1)],
        status=EventGroupStatus.UNRESOLVED,
    )
    result = _infer(
        group,
        _toilet_operator(),
        models=_models({THEATER: 91.746}),
        ha_events={event.event_id: event},
        ha_subjects={event.event_id: (("device", TOILET),)},
    )
    _assert_unknown_strip(result, TOILET)


def test_unrelated_reader_step_only_stays_unknown_no_leak() -> None:
    toilet = _edge(
        TOILET,
        CT2,
        EdgeLifecycleV3.CANDIDATE,
        declared_by="auto_placement",
        observability=Observability.INFERRED,
    )
    operator = _operator(
        [toilet],
        (("device", TOILET),),
        readers=(MAIN, CT2),
        topology=FakeTopology.from_tree({MAIN: {CT2: {}}}),
    )
    event = _ha("light.master_ensuite_ensuite_strip")
    group = _group(
        group_id="grp-9321b79d01fe894a",
        deltas=[_delta(CT2, None), _delta(L2, 1416.754, sigma_w=74.132958)],
        sub_events=[_ha_sub(event), _reader_sub(L2)],
        status=EventGroupStatus.UNRESOLVED,
    )
    result = _infer(
        group,
        operator,
        residual=_residual(CT2, L2, MAIN),
        ha_events={event.event_id: event},
        ha_subjects={event.event_id: (("device", TOILET),)},
    )
    _assert_unknown_strip(result, TOILET)
    assert all(e.point_w is None for e in result.device_estimates)
    assert all(u.delta_w is None for u in result.unknown_estimates)


def test_concurrent_independent_behavioural_change_stays_unknown() -> None:
    event = _toilet_event("on")
    sensor = HAEvent.make(
        entity_id="binary_sensor.motion",
        observed_at=T0,
        received_at=T0,
        from_state="off",
        to_state="on",
        linked=False,
    )
    group = _group(
        deltas=[_delta(CT1, 9.8995)],
        sub_events=[_ha_sub(event), _ha_sub(sensor, "sub-ha-sensor"), _reader_sub(CT1)],
    )
    result = _infer(
        group,
        _toilet_operator(),
        models=_models({THEATER: 91.746}),
        ha_events={event.event_id: event, sensor.event_id: sensor},
        ha_subjects={event.event_id: (("device", TOILET),)},
    )
    _assert_unknown_strip(result, TOILET)


def test_unlinked_ha_event_stays_unknown() -> None:
    event = _toilet_event("on")
    group = _group(
        deltas=[_delta(CT1, 9.8995)],
        sub_events=[_ha_sub(event), _reader_sub(CT1)],
    )
    result = _infer(
        group,
        _toilet_operator(),
        models=_models({THEATER: 91.746}),
        ha_events={event.event_id: event},
        ha_subjects={},
    )
    _assert_unknown_strip(result, TOILET)


@pytest.mark.parametrize(
    ("to_state", "delta_w"),
    [("on", -9.8995), ("off", 9.8995)],
    ids=["on-with-falling-ct", "off-with-rising-ct"],
)
def test_conflicting_sign_stays_unknown(to_state: str, delta_w: float) -> None:
    event = _toilet_event(to_state)
    group = _group(
        deltas=[_delta(CT1, delta_w)],
        sub_events=[_ha_sub(event), _reader_sub(CT1)],
    )
    result = _infer(
        group,
        _toilet_operator(),
        models=_models({THEATER: 91.746}),
        ha_events={event.event_id: event},
        ha_subjects={event.event_id: (("device", TOILET),)},
    )
    _assert_unknown_strip(result, TOILET)


@pytest.mark.parametrize(
    ("delta_w", "sigma_w"),
    [(0.0, 1.0), (9.8995, 0.0)],
    ids=["zero-delta", "zero-width-sigma"],
)
def test_zero_delta_or_zero_width_sigma_stays_unknown(
    delta_w: float, sigma_w: float
) -> None:
    event = _toilet_event("on")
    group = _group(
        deltas=[_delta(CT1, delta_w, sigma_w=sigma_w)],
        sub_events=[_ha_sub(event), _reader_sub(CT1)],
    )
    result = _infer(
        group,
        _toilet_operator(),
        models=_models({THEATER: 91.746}),
        ha_events={event.event_id: event},
        ha_subjects={event.event_id: (("device", TOILET),)},
    )
    estimate = _estimate(result, TOILET)
    assert estimate is not None
    assert estimate.point_w is None
    assert estimate.status == EstimateStatus.UNKNOWN
    assert estimate.unavailable_reason == "shared_ct_mapping_unconfirmed"


def test_missing_delta_stays_unknown_with_reason() -> None:
    event = _toilet_event("on")
    group = _group(
        deltas=[_delta(CT1, None)],
        sub_events=[_ha_sub(event), _reader_sub(CT1)],
    )
    result = _infer(
        group,
        _toilet_operator(),
        models=_models({THEATER: 91.746}),
        ha_events={event.event_id: event},
        ha_subjects={event.event_id: (("device", TOILET),)},
    )
    _assert_unknown_strip(result, TOILET)

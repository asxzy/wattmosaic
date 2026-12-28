"""Item 104 / dev.29 fix B: an untouched learned device must not absorb a
shared-CT step that belongs to another subject with HA event evidence.

Live dev.28 shape (``data/raw/live-dev28-toggle-2026-12-27/SUMMARY.md``): a
candidate-mapped light (toilet pot lights) was toggled ON/OFF and its HA event
and the shared ``refoss_main_panel_lights_ct1`` reader step landed in the same
group.  The toilet mapping is *candidate* (unconfirmed), so the toilet honestly
gets ``point_w=None`` / ``shared_ct_mapping_unconfirmed``.  The **untouched**
theater pot lights (confirmed mapping, active learned power model, no HA event
in the group) entered the solve only through ``_has_model_support`` and
absorbed the ct1 step as ``joint_delta`` watts (and then trained a bogus delta
prior from it).

Rule pinned here (no entity-name special case):

* a device candidate with no event evidence is not admitted to the solve on
  model support alone when the group already has event evidence for a subject
  (an HA state/attribute/plug event for some device, including an unconfirmed
  mapping that is never attributed watts);
* model support still admits a learned device when the group has no event
  evidence for any subject at all (no-HA level-report / reader-step shape), and
  for a group-level CONFIRMED bundle with no sub-events (L7 replay shape);
* the dev.18 no-fabricated-zero rule is preserved (untouched device with no
  model support also gets no numeric estimate, never ``0.0 W``).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from wattmosaic_engine.contracts import (
    CandidateHypothesis,
    CandidateSource,
    DeltaPrior,
    DeviceEstimate,
    EdgeEvidence,
    EdgeLifecycleV3,
    EstimateStatus,
    EventGroup,
    EventGroupStatus,
    EvidenceRef,
    HAEvent,
    IdentifiabilityStatus,
    MappingEdge,
    MatchState,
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
from wattmosaic_engine.inference.orchestrator import (
    _has_event_evidence,
    _has_model_support,
    infer_group,
)
from wattmosaic_engine.runtime.interfaces import UnknownPrior

from tests.support.fakes import (
    FakeModelSet,
    FakeResidual,
    FakeTopology,
    InMemoryHistory,
    InMemoryMatchStore,
)

T0 = datetime(2026, 12, 27, 17, 48, 56, 681749, tzinfo=UTC)
VT = VersionTriple(
    topology_version_id="topo-1268",
    mapping_version_id="map-267",
    model_set_id="mset-114e6a351a81",
)
TOILET = "dev_auto_basement_bathroom_basement_bathroom_toilet_pot_lights"
THEATER = "dev_auto_media_room_basement_theater_pot_lights"
VANITY = "dev_auto_master_ensuite_bathroom_master_ensuite_bathroom_vanity_lights"
CT1 = "refoss_main_panel_lights_ct1"
MAIN = "refoss_main_panel_l1"


class _View:
    """Mapping view exposing the edge lifecycle (needed for item-30 checks)."""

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
        mapping_edge_id=f"me::{subject}->{reader}-{lifecycle.value}",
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
) -> Any:
    clear_operator_cache()
    topology = FakeTopology.from_tree({MAIN: {CT1: {}}})
    return build_observation_operator(
        topology, _View(edges), None, readers, subjects, T0
    )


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


def _ha_sub(event: HAEvent, sub_id: str = "se-ha") -> SubEvent:
    return SubEvent(
        sub_event_id=sub_id,
        kind=SubEventKind.HA_STATE,
        ref=EvidenceRef(kind="ha_event", id=event.event_id),
        observed_at=event.observed_at,
        timestamp_uncertainty_s=0.0,
    )


def _reader_sub(reader: str, sub_id: str = "se-reader") -> SubEvent:
    return SubEvent(
        sub_event_id=sub_id,
        kind=SubEventKind.READER_STEP,
        ref=EvidenceRef(kind="event_evidence", id=f"evd-{reader}"),
        observed_at=T0,
        timestamp_uncertainty_s=0.0,
    )


def _group(
    *,
    group_id: str = "grp-a185edda074e8376",
    delta_w: float = 9.8995,
    sub_events: list[SubEvent] | None = None,
    status: EventGroupStatus = EventGroupStatus.CONFIRMED,
    reader: str = CT1,
) -> EventGroup:
    return EventGroup(
        group_id=group_id,
        revision=2,
        status=status,
        opened_at=T0,
        closed_at=T0 + timedelta(seconds=20),
        sub_events=list(sub_events or []),
        reader_deltas=[
            ReaderDelta(
                reader_id=reader,
                delta_w=delta_w,
                sigma_w=1.0,
                completeness="complete",
                evidence_ref=EvidenceRef(kind="observation", id=reader),
            )
        ],
        versions=VT,
    )


def _residual() -> FakeResidual:
    return FakeResidual(
        UnknownPrior(scope_reader_id=CT1, mu_w=0.0, sigma_w=50.0, lambda_u=0.25)
    )


def _models(
    subjects: list[str], *, mean_w: float = 91.746
) -> FakeModelSet:
    return FakeModelSet.fixed(
        {
            subject: DeltaPrior(
                mean_w=mean_w,
                sigma_w=2.0,
                sign="pos",
                model_version_id=f"mdl-{subject}-4",
            )
            for subject in subjects
        }
    )


def _infer(
    group: EventGroup,
    operator: Any,
    models: FakeModelSet,
    *,
    ha_events: dict[str, HAEvent] | None = None,
    ha_subjects: dict[str, tuple[tuple[str, str], ...]] | None = None,
    declared_single_subject: tuple[tuple[str, str], ...] = (),
) -> Any:
    return infer_group(
        group,
        operator,
        models,
        _residual(),
        InMemoryHistory(),
        InMemoryMatchStore(),
        VT,
        lambda: T0,
        ha_subjects=ha_subjects if ha_subjects is not None else {},
        ha_events=ha_events if ha_events is not None else {},
        declared_single_subject=declared_single_subject,
    )


def _estimate(result: Any, subject_id: str) -> DeviceEstimate | None:
    return next(
        (e for e in result.device_estimates if e.subject_id == subject_id), None
    )


def _assert_no_numeric_estimate(result: Any, subject_id: str) -> None:
    estimate = _estimate(result, subject_id)
    if estimate is not None:
        assert estimate.point_w is None
        assert estimate.status == EstimateStatus.UNKNOWN
        assert estimate.status != EstimateStatus.ESTIMATED
    assert not any(
        subject_id in group.member_ids
        for group in result.group_estimates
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


# --------------------------------------------------------------------------- #
# Live dev.28 shape: untouched theater must not absorb the toilet's ct1 step.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("delta_w", "to_state"),
    [(9.8995, "on"), (-9.914, "off")],
    ids=["on-group", "off-group"],
)
def test_untouched_modeled_theater_gets_no_watts_on_unconfirmed_toilet_event(
    delta_w: float, to_state: str
) -> None:
    operator = _operator(_live_edges(), (("device", TOILET), ("device", THEATER)))
    event = _ha(
        "light.basement_bathroom_basement_bathroom_toilet_pot_lights",
        to_state=to_state,
    )
    group = _group(
        delta_w=delta_w,
        sub_events=[_ha_sub(event), _reader_sub(CT1)],
    )
    result = _infer(
        group,
        operator,
        _models([THEATER]),
        ha_events={event.event_id: event},
        ha_subjects={event.event_id: (("device", TOILET),)},
    )

    # The untouched learned theater has no numeric estimate (not ESTIMATED).
    _assert_no_numeric_estimate(result, THEATER)
    assert _estimate(result, THEATER) is None
    assert not any(
        isinstance(e.point_w, (int, float))
        for e in result.device_estimates
        if e.subject_id == THEATER
    )
    theater_candidate = next(
        (c for c in result.candidates if c.subject_id == THEATER), None
    )
    assert theater_candidate is not None, "HB §7.1 candidates stay visible"
    match = result.matches.get(theater_candidate.candidate_id)
    assert match not in {MatchState.PROPOSED, MatchState.PROVISIONAL, MatchState.CONFIRMED}

    # dev.35: the clean single-light candidate toggle resolves its CT step.
    toilet = _estimate(result, TOILET)
    assert toilet is not None
    assert toilet.point_w == pytest.approx(delta_w, abs=1e-6)
    assert toilet.status == EstimateStatus.ESTIMATED
    assert toilet.identifiability == IdentifiabilityStatus.IDENTIFIABLE
    assert toilet.source_reader_ids == [CT1]
    assert toilet.unavailable_reason is None

    # No filler / residual is invented for the gated-out untouched subject.
    # (The clean toilet estimate keeps the signed CT step: ON positive, OFF
    # negative — HB §2.3.)
    assert all(
        not isinstance(e.point_w, (int, float))
        for e in result.device_estimates
        if e.subject_id != TOILET
    )


def test_untouched_modeled_device_gets_no_watts_when_event_device_is_confirmed() -> None:
    """The event belongs to confirmed vanity; untouched modeled theater stays out."""
    edges = [
        _edge(VANITY, CT1, EdgeLifecycleV3.CONFIRMED),
        _edge(THEATER, CT1, EdgeLifecycleV3.CONFIRMED),
    ]
    operator = _operator(edges, (("device", VANITY), ("device", THEATER)))
    event = _ha("light.master_ensuite_bathroom_master_ensuite_bathroom_vanity_lights")
    group = _group(
        group_id="grp-vanity-shared",
        delta_w=45.0,
        sub_events=[_ha_sub(event), _reader_sub(CT1)],
    )
    result = _infer(
        group,
        operator,
        _models([VANITY, THEATER], mean_w=45.0),
        ha_events={event.event_id: event},
        ha_subjects={event.event_id: (("device", VANITY),)},
    )

    _assert_no_numeric_estimate(result, THEATER)
    assert _estimate(result, THEATER) is None

    # The subject the event concerns is still solved as today.
    vanity = _estimate(result, VANITY)
    assert vanity is not None
    assert vanity.status == EstimateStatus.ESTIMATED
    assert vanity.point_w == pytest.approx(45.0, abs=1.0)
    assert vanity.unavailable_reason is None


def test_untouched_no_model_device_still_gets_no_watts_dev18_regression() -> None:
    operator = _operator(_live_edges(), (("device", TOILET), ("device", THEATER)))
    event = _ha("light.basement_bathroom_basement_bathroom_toilet_pot_lights")
    group = _group(sub_events=[_ha_sub(event), _reader_sub(CT1)])
    result = _infer(
        group,
        operator,
        FakeModelSet.fixed({}),
        ha_events={event.event_id: event},
        ha_subjects={event.event_id: (("device", TOILET),)},
    )
    _assert_no_numeric_estimate(result, THEATER)
    assert _estimate(result, THEATER) is None
    assert all(
        e.point_w is None or e.point_w > 0.0 for e in result.device_estimates
    )
    toilet = _estimate(result, TOILET)
    assert toilet is not None
    assert toilet.point_w == pytest.approx(9.8995, abs=1e-6)
    assert toilet.status == EstimateStatus.ESTIMATED
    assert toilet.unavailable_reason is None


# --------------------------------------------------------------------------- #
# Preserved model-support paths.
# --------------------------------------------------------------------------- #


def test_group_level_confirmed_no_sub_events_still_uses_model_support() -> None:
    """L7 replay / group-level CONFIRMED bundle keeps model-supported solving."""
    operator = _operator(
        [_edge(THEATER, CT1, EdgeLifecycleV3.CONFIRMED)],
        (("device", THEATER),),
    )
    group = _group(
        group_id="grp-replay-confirmed",
        delta_w=45.0,
        sub_events=[],
        status=EventGroupStatus.CONFIRMED,
    )
    result = _infer(group, operator, _models([THEATER]))
    theater = _estimate(result, THEATER)
    assert theater is not None
    assert theater.status == EstimateStatus.ESTIMATED
    assert theater.point_w == pytest.approx(45.0, abs=1.0)


def test_no_ha_reader_step_group_still_uses_model_support() -> None:
    """No event evidence for any subject: model support remains legitimate."""
    operator = _operator(
        [_edge(THEATER, CT1, EdgeLifecycleV3.CONFIRMED)],
        (("device", THEATER),),
    )
    group = _group(
        group_id="grp-no-ha-reader-step",
        delta_w=45.0,
        sub_events=[_reader_sub(CT1)],
        status=EventGroupStatus.PROVISIONAL,
    )
    result = _infer(group, operator, _models([THEATER]))
    theater = _estimate(result, THEATER)
    assert theater is not None
    assert theater.status == EstimateStatus.ESTIMATED
    assert theater.point_w == pytest.approx(45.0, abs=1.0)


def test_no_ha_declared_level_report_still_measured() -> None:
    """No-HA level report on a declared endpoint stays MEASURED (HB §17 step 8)."""
    operator = _operator(
        [_edge(THEATER, CT1, EdgeLifecycleV3.CONFIRMED)],
        (("device", THEATER),),
        readers=(MAIN, CT1),
    )
    group = _group(
        group_id="grp-level-report",
        delta_w=3.0,
        sub_events=[],
        status=EventGroupStatus.PROVISIONAL,
    )
    result = _infer(
        group,
        operator,
        _models([THEATER]),
        declared_single_subject=((CT1, THEATER),),
    )
    theater = _estimate(result, THEATER)
    assert theater is not None
    assert theater.status == EstimateStatus.MEASURED
    assert theater.point_w == pytest.approx(3.0)


# --------------------------------------------------------------------------- #
# Direct unit tests for the evidence predicate and model-support probe.
# --------------------------------------------------------------------------- #


def _candidate(*sources: CandidateSource) -> CandidateHypothesis:
    return CandidateHypothesis(
        candidate_id="cand::x",
        subject_kind="device",
        subject_id="dev",
        sources=list(sources),
        transition=None,
        evidence_terms={},
    )


@pytest.mark.parametrize(
    ("sources", "expected"),
    [
        ((CandidateSource.PRIOR_MAPPING, CandidateSource.TOPOLOGY_VISIBLE), False),
        ((CandidateSource.HA_STATE,), True),
        ((CandidateSource.HA_ATTRIBUTE,), True),
        ((CandidateSource.PLUG,), True),
        ((CandidateSource.LEARNED_PROFILE,), True),
        ((CandidateSource.PRIOR_MAPPING, CandidateSource.HA_STATE), True),
    ],
)
def test_has_event_evidence_sources(
    sources: tuple[CandidateSource, ...], expected: bool
) -> None:
    assert _has_event_evidence(_candidate(*sources)) is expected


def test_has_model_support_probes_predict_only_never_transition_prior() -> None:
    calls: list[str] = []

    class _Models(FakeModelSet):
        def predict(self, subject_id, ctx):  # type: ignore[override]
            calls.append("predict")
            return super().predict(subject_id, ctx)

        def transition_prior(self, subject_id, transition, attrs):  # type: ignore[override]
            calls.append("transition_prior")
            return super().transition_prior(subject_id, transition, attrs)

    models = _Models(
        {"dev": DeltaPrior(mean_w=10.0, sigma_w=1.0, sign="pos", model_version_id="m")},
        {},
    )
    cache: dict[str, bool] = {}
    assert _has_model_support(models, "dev", T0, cache) is True
    assert _has_model_support(models, "unknown", T0, cache) is False
    assert "predict" in calls
    assert "transition_prior" not in calls
    assert cache == {"dev": True, "unknown": False}

"""dev.55: isolate one HA light's clean CT step amid concurrent reader noise.

Live dev.54 shape (``grp-a7befe11ace1c816``): one approved light ON
(``light.basement_bathroom_master_ensuite_bathroom_toilet_pot_lights``) with a
clean, complete, finalized step on its candidate-mapped reader
``refoss_main_panel_lights_ct1`` (+6.954 W, sigma 1.0) arrived together with six
unrelated reader steps (furnace +148.571, l1 +109.781, l2 -97.641, sub_l1
-83.943, sub_l2 +55.4325, garage plug +52.439).

I1 produced the toilet candidate with an ``ha_state`` source, but I2
hard-rejected it as ``sign_disagreement_confirmed_consumer_on`` because an
*unconfirmed* (CANDIDATE) mapping was treated as a confirmed consumer and an
ancestor sub-panel had a clearly negative delta.  The rejected candidate was then
dropped before the clean single-behavioural path, so every device stayed
UNKNOWN/ambiguous and no learning observation was emitted.

Pinned here:

* the exact 7-delta replay resolves the toilet to +6.954 W with confidence,
  leaves the five other candidates and unrelated/modeled loads with no numeric
  watts and all-empty unknown deltas, emits one confirmed learning observation,
  is not ambiguous, and its finalized confirmed_basis shows the finalized basis
  readers with no no-estimate reason;
* honesty guards remain: two lights on the same CT together, no mapped-CT step,
  unrelated-only step, unfinalized/missing step evidence, sign mismatch,
  zero-width step, and an existing shared-CT / unconfirmed-mapping regression.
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
    EventEvidence,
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
from wattmosaic_engine.core.debug_api import _confirmed_basis
from wattmosaic_engine.electrical.operator import (
    build_observation_operator,
    clear_operator_cache,
)
from wattmosaic_engine.inference.candidates import generate_candidates
from wattmosaic_engine.inference.evidence import EvidenceInputs, score_and_record
from wattmosaic_engine.inference.orchestrator import (
    _OperatorMapping,
    _unconfirmed_mapping_subjects,
    infer_group,
)
from wattmosaic_engine.learning.observations import build_observations
from wattmosaic_engine.learning.sample_filter import GateInputs, evaluate_gate
from wattmosaic_engine.runtime.interfaces import UnknownPrior

from tests.support.fakes import (
    FakeModelSet,
    FakeResidual,
    FakeTopology,
    InMemoryHistory,
    InMemoryMatchStore,
)

T0 = datetime(2026, 12, 30, 19, 17, 47, 505152, tzinfo=UTC)
VT = VersionTriple(
    topology_version_id="topo-1885",
    mapping_version_id="map-366",
    model_set_id="mset-bb7f02d2bfbe",
)
CT1 = "refoss_main_panel_lights_ct1"
CT2 = "refoss_main_panel_lights_ct2"
FURN = "refoss_main_panel_upper_floor_furance"
MAIN = "refoss_main_panel_l1"
SUB = "refoss_sub_panel_l1"
L2 = "refoss_main_panel_l2"
SUBL2 = "refoss_sub_panel_l2"
GAR = "refoss_sub_panel_garage_plug"
TOILET = "dev_auto_basement_bathroom_basement_bathroom_toilet_pot_lights"
TOILET_ENTITY = "light.basement_bathroom_master_ensuite_bathroom_toilet_pot_lights"
OTHER_CANDIDATES = (
    "dev_auto_master_bedroom_closet_master_bedroom_closet_main_lights",
    "dev_auto_master_ensuite_bathroom_master_ensuite_bathroom_vanity_lights",
    "dev_auto_media_room_basement_theater_pot_lights",
    "dev_auto_stairs_stairs_lower_pot_lights",
    "dev_auto_upper_floor_air_handler_running",
)
CANDIDATE_MAPPING = {
    TOILET: CT1,
    OTHER_CANDIDATES[0]: L2,
    OTHER_CANDIDATES[1]: CT1,
    OTHER_CANDIDATES[2]: CT1,
    OTHER_CANDIDATES[3]: CT1,
    OTHER_CANDIDATES[4]: FURN,
}
# Exact live 7 reader deltas/sigmas (toggle_detail.out / SUMMARY.md).
LIVE_READER_DELTAS = (
    (CT1, 6.9539999999999935, 1.0),
    (FURN, 148.571, 1.492335497376037),
    (MAIN, 109.78099999999995, 11.582242764320595),
    (L2, -97.64100000000008, 21.78327582172683),
    (SUB, -83.94300000000004, 19.537696169194763),
    (SUBL2, 55.43250000000006, 14.531793815860906),
    (GAR, 52.43900000000001, 1.0),
)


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
    lifecycle: EdgeLifecycleV3 = EdgeLifecycleV3.CANDIDATE,
    *,
    observability: Observability = Observability.DIRECT,
) -> MappingEdge:
    return MappingEdge(
        mapping_edge_id=f"m::{subject}->{reader}",
        subject_kind="device",
        subject_id=subject,
        endpoint_id=reader,
        observability=observability,
        lifecycle=lifecycle,
        declared_by="auto_placement",
        evidence=EdgeEvidence(),
        valid_from=T0 - timedelta(days=1),
    )


def _live_topology() -> FakeTopology:
    return FakeTopology.from_tree({SUB: {MAIN: {CT1: {}, L2: {SUBL2: {GAR: {}}}, FURN: {}}}})


def _operator(
    mapping: dict[str, str] | None = None,
    *,
    readers: tuple[str, ...] | None = None,
    lifecycle: EdgeLifecycleV3 = EdgeLifecycleV3.CANDIDATE,
) -> Any:
    clear_operator_cache()
    pairs = mapping or CANDIDATE_MAPPING
    edges = [_edge(subject, reader, lifecycle) for subject, reader in pairs.items()]
    rows = readers or tuple(r for r, _, _ in LIVE_READER_DELTAS)
    subjects = tuple(("device", subject) for subject in pairs)
    return build_observation_operator(
        _live_topology(), _View(edges), None, rows, subjects, T0
    )


def _ha(
    entity: str = TOILET_ENTITY,
    *,
    to_state: str = "on",
    at: datetime = T0,
    linked: bool = True,
) -> HAEvent:
    return HAEvent.make(
        entity_id=entity,
        observed_at=at,
        received_at=at,
        from_state="off" if to_state == "on" else "on",
        to_state=to_state,
        linked=linked,
    )


def _delta(
    reader: str,
    delta_w: float | None,
    *,
    sigma_w: float | None = 1.0,
    completeness: str | None = None,
) -> ReaderDelta:
    if delta_w is None:
        return ReaderDelta(
            reader_id=reader,
            delta_w=None,
            sigma_w=None,
            completeness=completeness or "missing",
        )
    return ReaderDelta(
        reader_id=reader,
        delta_w=delta_w,
        sigma_w=sigma_w,
        completeness=completeness or "complete",
        evidence_ref=EvidenceRef(kind="event_evidence", id=f"evd-{reader}"),
    )


def _sub_ha(event: HAEvent) -> SubEvent:
    return SubEvent(
        sub_event_id=f"sub-ha-{event.event_id}",
        kind=SubEventKind.HA_STATE,
        ref=EvidenceRef(kind="ha_event", id=event.event_id),
        observed_at=event.observed_at,
        timestamp_uncertainty_s=0.0,
    )


def _sub_step(reader: str, *, observed_at: datetime | None = None) -> SubEvent:
    return SubEvent(
        sub_event_id=f"sub-step-{reader}",
        kind=SubEventKind.READER_STEP,
        ref=EvidenceRef(kind="event_evidence", id=f"evd-{reader}"),
        observed_at=observed_at or T0,
        timestamp_uncertainty_s=15.0,
    )


def _group(
    deltas: list[ReaderDelta],
    sub_events: list[SubEvent],
    *,
    status: EventGroupStatus = EventGroupStatus.CONFIRMED,
    grouping_reasons: list[str] | None = None,
    group_id: str = "grp-a7befe11ace1c816",
) -> EventGroup:
    return EventGroup(
        group_id=group_id,
        revision=10,
        status=status,
        opened_at=T0,
        closed_at=T0 + timedelta(seconds=156),
        sub_events=list(sub_events),
        reader_deltas=list(deltas),
        grouping_reasons=list(grouping_reasons or ["ambiguous_step", "cadence_lag", "temporal_overlap"]),
        versions=VT,
    )


def _live_group_and_subs() -> tuple[EventGroup, list[SubEvent]]:
    event = _ha()
    subs = [_sub_ha(event)]
    deltas = []
    for reader, delta_w, sigma_w in LIVE_READER_DELTAS:
        subs.append(_sub_step(reader))
        deltas.append(_delta(reader, delta_w, sigma_w=sigma_w))
    return _group(deltas, subs), subs


def _infer(
    group: EventGroup,
    operator: Any,
    *,
    ha_events: dict[str, HAEvent],
    ha_subjects: dict[str, tuple[tuple[str, str], ...]],
    models: FakeModelSet | None = None,
) -> Any:
    return infer_group(
        group,
        operator,
        models or FakeModelSet.fixed({}),
        FakeResidual(
            UnknownPrior(
                scope_reader_id=CT1,
                mu_w=0.0,
                sigma_w=50.0,
                lambda_u=0.25,
            )
        ),
        InMemoryHistory(),
        InMemoryMatchStore(),
        VT,
        lambda: T0,
        ha_subjects=ha_subjects,
        ha_events=ha_events,
    )


def _estimate(result: Any, subject_id: str) -> Any:
    return next(
        (e for e in result.device_estimates if e.subject_id == subject_id), None
    )


def _live_ha() -> tuple[HAEvent, dict[str, HAEvent], dict[str, tuple[tuple[str, str], ...]]]:
    event = _ha()
    return event, {event.event_id: event}, {event.event_id: (("device", TOILET),)}


# --------------------------------------------------------------------------- #
# A. Exact live 7-delta replay.
# --------------------------------------------------------------------------- #


def test_exact_live_single_light_step_wins_over_unrelated_reader_noise() -> None:
    event, ha_events, ha_subjects = _live_ha()
    operator = _operator()
    group, _ = _live_group_and_subs()
    result = _infer(
        group,
        operator,
        ha_events=ha_events,
        ha_subjects=ha_subjects,
        models=FakeModelSet.fixed(
            {
                OTHER_CANDIDATES[4]: DeltaPrior(
                    mean_w=148.571,
                    sigma_w=5.0,
                    sign="pos",
                    model_version_id="mdl-air-handler",
                )
            }
        ),
    )

    # 1. The light gets its mapped CT step with confidence, not a model prior.
    toilet = _estimate(result, TOILET)
    assert toilet is not None
    assert toilet.point_w == pytest.approx(6.954, abs=1e-6)
    assert toilet.status == EstimateStatus.ESTIMATED
    assert toilet.identifiability == IdentifiabilityStatus.IDENTIFIABLE
    assert toilet.unavailable_reason is None
    assert toilet.method == "joint_delta"
    assert toilet.source_reader_ids == [CT1]
    assert 0.0 < toilet.confidence.identifiability <= 1.0
    assert any(
        value is not None and value > 0.0
        for value in toilet.confidence.model_dump().values()
    )

    # 2. No other candidate or untouched load gets a numeric estimate.
    for subject in OTHER_CANDIDATES:
        other = _estimate(result, subject)
        if other is not None:
            assert other.point_w is None, subject
            assert other.status == EstimateStatus.UNKNOWN, subject
    assert not any(
        isinstance(estimate.point_w, (int, float))
        and estimate.subject_id != TOILET
        for estimate in result.device_estimates
    )
    assert all(unknown.delta_w is None for unknown in result.unknown_estimates)
    assert result.residual_w_by_reader.get(CT1) == pytest.approx(0.0, abs=1e-6)
    other_numeric_residuals = {
        reader: value
        for reader, value in result.residual_w_by_reader.items()
        if reader != CT1 and value is not None
    }
    assert other_numeric_residuals == {}

    # The clean subject is attributed, not ambiguous; untouched candidates stay
    # honest ambiguous/unknown because they carry no event evidence.
    matches = {
        candidate.subject_id: result.matches.get(candidate.candidate_id)
        for candidate in result.candidates
    }
    assert TOILET in matches
    assert matches[TOILET] != MatchState.AMBIGUOUS
    assert matches[TOILET] == MatchState.PROVISIONAL, matches
    for subject in OTHER_CANDIDATES:
        if subject in matches:
            assert matches[subject] == MatchState.AMBIGUOUS, (subject, matches[subject])

    # 3. One confirmed learning observation for the light, gate accepts.
    observations = build_observations(result, group, VT, clock=lambda: T0)
    assert len(observations) == 1
    obs = observations[0]
    assert obs.subject_id == TOILET
    assert obs.endpoint_id == CT1
    assert obs.delta_w == pytest.approx(6.954, abs=1e-6)
    assert obs.status == "confirmed"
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
    assert decision.apply(obs).status == "confirmed"


def test_exact_live_replay_does_not_hard_reject_unconfirmed_candidate() -> None:
    event, ha_events, ha_subjects = _live_ha()
    operator = _operator()
    group, _ = _live_group_and_subs()
    candidates = generate_candidates(
        group,
        operator,
        FakeModelSet.fixed({}),
        _OperatorMapping(operator),
        ha_subjects=ha_subjects,
        ha_events=ha_events,
    ).candidates
    scored, evidence = score_and_record(
        list(candidates),
        EvidenceInputs(
            group=group,
            operator=operator,
            models=FakeModelSet.fixed({}),
            ha_events=ha_events,
            attrs_by_subject={},
        ),
    )
    toilet_candidate = next(c for c in scored if c.subject_id == TOILET)
    assert "ha_state" in {str(s) for s in toilet_candidate.sources}
    toilet_evidence = evidence[toilet_candidate.candidate_id]
    assert toilet_evidence.rejected is False
    assert toilet_evidence.rejection_reason is None
    # The negative ancestor deltas still contribute to the penalty score, never a
    # hard rejection; B is not forced to the clip floor by the hard reject.
    assert toilet_evidence.terms["B"] > -10.0
    assert _unconfirmed_mapping_subjects(operator).issuperset({TOILET})


def test_exact_live_confirmed_basis_is_finalized_without_no_estimate_reason() -> None:
    event, ha_events, ha_subjects = _live_ha()
    operator = _operator()
    group, _ = _live_group_and_subs()
    result = _infer(group, operator, ha_events=ha_events, ha_subjects=ha_subjects)
    result_dict = result.model_dump(mode="json")
    finalized_rows = {
        f"evd-{reader}": EventEvidence(
            evidence_id=f"evd-{reader}",
            reader_id=reader,
            measurement_event_id=f"mev-{reader}",
            window_start=T0,
            window_end=T0 + timedelta(seconds=156),
            samples=[],
            baseline_w=0.0,
            sigma_w=sigma_w,
            delta_w=delta_w,
            topology_version_id=VT.topology_version_id,
            finalized=True,
        )
        for reader, delta_w, sigma_w in LIVE_READER_DELTAS
    }
    basis = _confirmed_basis(group, finalized_rows.get, result_dict)
    assert basis is not None
    assert basis["finalized"] is True
    assert {r["reader_id"] for r in basis["readers"]} == {
        reader for reader, _, _ in LIVE_READER_DELTAS
    }
    assert all(r["finalized"] for r in basis["readers"] if r["delta_w"] is not None)
    assert basis["step_w"] == pytest.approx(
        sum(delta for _, delta, _ in LIVE_READER_DELTAS), abs=1e-6
    )
    cis = {c["subject_id"]: c for c in basis["candidate_devices"]}
    assert cis[TOILET]["match"] != "ambiguous"
    # Numeric attribution has no "no numeric estimate" reason; finalized basis
    # readers and the non-ambiguous light match are the attribution facts.
    assert basis["reason"] is None, basis["reason"]
    # Without finalized evidence rows the basis honestly reports unfinalized.
    unmaterialized = _confirmed_basis(group, lambda _eid: None, result_dict)
    assert unmaterialized is not None
    assert unmaterialized["finalized"] is False
    assert unmaterialized["reason"] is None


# --------------------------------------------------------------------------- #
# B. Edge cases: honesty guards stay honest under noise.
# --------------------------------------------------------------------------- #


def _assert_unknown(result: Any, subject_id: str) -> Any:
    estimate = _estimate(result, subject_id)
    assert estimate is not None, subject_id
    assert estimate.point_w is None, subject_id
    assert estimate.status == EstimateStatus.UNKNOWN, subject_id
    assert estimate.unavailable_reason == "shared_ct_mapping_unconfirmed"
    return estimate


def test_two_lights_on_same_ct_with_noise_stay_ambiguous() -> None:
    event_a = _ha("light.lamp_a")
    event_b = _ha("light.lamp_b", at=T0 + timedelta(milliseconds=20))
    mapping = {"lamp_a": CT1, "lamp_b": CT1}
    operator = _operator(mapping, readers=(SUB, MAIN, CT1, FURN))
    group = _group(
        [
            _delta(CT1, 8.0),
            _delta(FURN, 148.571, sigma_w=1.49),
        ],
        [_sub_ha(event_a), _sub_ha(event_b), _sub_step(CT1), _sub_step(FURN)],
    )
    result = _infer(
        group,
        operator,
        ha_events={event_a.event_id: event_a, event_b.event_id: event_b},
        ha_subjects={
            event_a.event_id: (("device", "lamp_a"),),
            event_b.event_id: (("device", "lamp_b"),),
        },
    )
    _assert_unknown(result, "lamp_a")
    _assert_unknown(result, "lamp_b")
    assert all(estimate.point_w is None for estimate in result.device_estimates)
    assert all(unknown.delta_w is None for unknown in result.unknown_estimates)
    assert build_observations(result, group, VT, clock=lambda: T0) == []


def test_no_step_on_mapped_ct_amid_noise_stays_unknown() -> None:
    event, ha_events, ha_subjects = _live_ha()
    operator = _operator({TOILET: CT1})
    group = _group(
        [
            _delta(CT1, None),
            _delta(FURN, 148.571, sigma_w=1.49),
            _delta(SUB, -83.943, sigma_w=19.5),
        ],
        [_sub_ha(event), _sub_step(CT1), _sub_step(FURN), _sub_step(SUB)],
    )
    result = _infer(group, operator, ha_events=ha_events, ha_subjects=ha_subjects)
    _assert_unknown(result, TOILET)
    assert all(unknown.delta_w is None for unknown in result.unknown_estimates)


def test_unrelated_step_only_does_not_false_attribute_to_light() -> None:
    event, ha_events, ha_subjects = _live_ha()
    operator = _operator({TOILET: CT1})
    group = _group(
        [
            _delta(CT1, None),
            _delta(FURN, 148.571, sigma_w=1.49),
            _delta(GAR, 52.439, sigma_w=1.0),
        ],
        [_sub_ha(event), _sub_step(CT1), _sub_step(FURN), _sub_step(GAR)],
    )
    result = _infer(group, operator, ha_events=ha_events, ha_subjects=ha_subjects)
    _assert_unknown(result, TOILET)
    assert all(e.point_w is None for e in result.device_estimates)
    assert all(unknown.delta_w is None for unknown in result.unknown_estimates)


@pytest.mark.parametrize(
    ("status", "reason"),
    [
        (EventGroupStatus.UNRESOLVED, "primed_only_evidence"),
        (EventGroupStatus.PROVISIONAL, "evidence_not_finalized"),
    ],
    ids=["primed-only", "evidence-not-finalized"],
)
def test_unsettled_evidence_group_stays_unknown_no_numeric(
    status: EventGroupStatus, reason: str
) -> None:
    event, ha_events, ha_subjects = _live_ha()
    operator = _operator({TOILET: CT1})
    group = _group(
        [_delta(CT1, 6.954)],
        [_sub_ha(event), _sub_step(CT1)],
        status=status,
        grouping_reasons=[reason],
    )
    result = _infer(group, operator, ha_events=ha_events, ha_subjects=ha_subjects)
    assert result.status == status
    _assert_unknown(result, TOILET)
    assert all(unknown.delta_w is None for unknown in result.unknown_estimates)
    observations = build_observations(result, group, VT, clock=lambda: T0)
    decision = (
        evaluate_gate(
            observations[0],
            GateInputs(
                group_status=status,
                measurement_quality_ok=True,
                unknown_share=None,
                independent_event=True,
            ),
            clock=lambda: T0,
        )
        if observations
        else None
    )
    assert observations == [] or (decision is not None and not decision.accepted)


@pytest.mark.parametrize(
    ("completeness", "delta_w"),
    [
        ("pre_missing", 6.954),
        ("post_pending", 6.954),
    ],
    ids=["pre-missing", "post-pending"],
)
def test_missing_or_unfinalized_step_completeness_stays_unknown(
    completeness: str, delta_w: float
) -> None:
    event, ha_events, ha_subjects = _live_ha()
    operator = _operator({TOILET: CT1})
    group = _group(
        [_delta(CT1, delta_w, completeness=completeness)],
        [_sub_ha(event), _sub_step(CT1)],
    )
    result = _infer(group, operator, ha_events=ha_events, ha_subjects=ha_subjects)
    _assert_unknown(result, TOILET)


def test_missing_step_delta_stays_unknown() -> None:
    event, ha_events, ha_subjects = _live_ha()
    operator = _operator({TOILET: CT1})
    group = _group(
        [_delta(CT1, None)],
        [_sub_ha(event), _sub_step(CT1)],
    )
    result = _infer(group, operator, ha_events=ha_events, ha_subjects=ha_subjects)
    _assert_unknown(result, TOILET)


@pytest.mark.parametrize(
    ("to_state", "delta_w"),
    [("on", -6.954), ("off", 6.954)],
    ids=["on-with-negative", "off-with-positive"],
)
def test_sign_mismatch_stays_unknown_under_noise(to_state: str, delta_w: float) -> None:
    event = _ha(to_state=to_state)
    operator = _operator({TOILET: CT1})
    group = _group(
        [
            _delta(CT1, delta_w),
            _delta(FURN, 148.571, sigma_w=1.49),
        ],
        [_sub_ha(event), _sub_step(CT1), _sub_step(FURN)],
    )
    result = _infer(
        group,
        operator,
        ha_events={event.event_id: event},
        ha_subjects={event.event_id: (("device", TOILET),)},
    )
    _assert_unknown(result, TOILET)


def test_zero_width_sigma_stays_unknown_under_noise() -> None:
    event, ha_events, ha_subjects = _live_ha()
    operator = _operator({TOILET: CT1})
    group = _group(
        [
            _delta(CT1, 6.954, sigma_w=0.0),
            _delta(FURN, 148.571, sigma_w=1.49),
        ],
        [_sub_ha(event), _sub_step(CT1), _sub_step(FURN)],
    )
    result = _infer(group, operator, ha_events=ha_events, ha_subjects=ha_subjects)
    _assert_unknown(result, TOILET)


def test_shared_ct_honesty_regression_untouched_confirmed_load_not_absorbed() -> None:
    """Existing shared-CT honesty case preserved: an untouched load gets no watts."""
    event, ha_events, ha_subjects = _live_ha()
    theater = "dev_auto_media_room_basement_theater_pot_lights"
    clear_operator_cache()
    edges = [
        _edge(TOILET, CT1, EdgeLifecycleV3.CANDIDATE),
        _edge(theater, CT1, EdgeLifecycleV3.CONFIRMED),
    ]
    operator = build_observation_operator(
        _live_topology(),
        _View(edges),
        None,
        (SUB, MAIN, CT1, FURN),
        (("device", TOILET), ("device", theater)),
        T0,
    )
    models = FakeModelSet.fixed(
        {
            theater: DeltaPrior(
                mean_w=91.746,
                sigma_w=5.0,
                sign="pos",
                model_version_id="mdl-theater",
            )
        }
    )
    group = _group(
        [_delta(CT1, 6.954), _delta(FURN, 148.571, sigma_w=1.49)],
        [_sub_ha(event), _sub_step(CT1), _sub_step(FURN)],
    )
    result = _infer(group, operator, ha_events=ha_events, ha_subjects=ha_subjects, models=models)
    toilet = _estimate(result, TOILET)
    assert toilet is not None and toilet.point_w == pytest.approx(6.954, abs=1e-6)
    other = _estimate(result, theater)
    if other is not None:
        assert other.point_w is None
        assert other.status == EstimateStatus.UNKNOWN
    assert all(unknown.delta_w is None for unknown in result.unknown_estimates)


def test_noise_delta_on_ancestor_does_not_leak_negative_sign_into_attribution() -> None:
    """A negative ancestor delta is a penalty, not a hard reject for a candidate.

    The live group had sub_l1 -83.943 and l2 -97.641; the toilet ON must still
    win on its own positive mapped-CT step.
    """
    event, ha_events, ha_subjects = _live_ha()
    operator = _operator({TOILET: CT1})
    group = _group(
        [
            _delta(CT1, 6.954),
            _delta(SUB, -83.943, sigma_w=19.53),
            _delta(L2, -97.641, sigma_w=21.78),
        ],
        [_sub_ha(event), _sub_step(CT1), _sub_step(SUB), _sub_step(L2)],
    )
    result = _infer(group, operator, ha_events=ha_events, ha_subjects=ha_subjects)
    toilet = _estimate(result, TOILET)
    assert toilet is not None
    assert toilet.point_w == pytest.approx(6.954, abs=1e-6)
    assert toilet.status == EstimateStatus.ESTIMATED
    assert all(unknown.delta_w is None for unknown in result.unknown_estimates)

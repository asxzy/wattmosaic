"""dev.56: exact live-shape dev.55 replay with stale-link reconciliation.

Builds the real live groups (ON ``grp-9c3846ad3e5fb721``, OFF
``grp-1fc0bc195d9ae9ee``, primed-only ``grp-b451e8210a817972``) with the
stale ``load_state`` link still on the old entity id and the live events
unlinked.  The reconciliation pass is applied before inference: the renamed
entity's event becomes linked and resolves to the toilet device, its candidate
gains the ``ha_state`` source and the dev.55 clean single-candidate path
produces the toilet estimate.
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
from wattmosaic_engine.electrical.operator import build_observation_operator, clear_operator_cache
from wattmosaic_engine.inference.candidates import generate_candidates
from wattmosaic_engine.inference.orchestrator import (
    _clean_transition_direction,
    _is_behavioural_ha_change,
    _OperatorMapping,
    infer_group,
)
from wattmosaic_engine.ingestion.link_reconcile import reconcile_load_state_links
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

T0 = datetime(2026, 12, 31, 4, 56, 10, 760106, tzinfo=UTC)
VT = VersionTriple(
    topology_version_id="topo-1886",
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
OLD_ENTITY = "light.basement_bathroom_basement_bathroom_toilet_pot_lights"
NEW_ENTITY = "light.basement_bathroom_master_ensuite_bathroom_toilet_pot_lights"
OTHER_CANDIDATES = (
    "dev_auto_master_bedroom_closet_master_bedroom_closet_main_lights",
    "dev_auto_master_ensuite_bathroom_master_ensuite_bathroom_vanity_lights",
    "dev_auto_media_room_basement_theater_pot_lights",
    "dev_auto_stairs_stairs_lower_pot_lights",
    "dev_auto_upper_floor_air_handler_running",
)
# Live candidate mappings (SUMMARY.md: six ambiguous candidates on CT1/L2).
CANDIDATE_MAPPING = {
    TOILET: CT1,
    OTHER_CANDIDATES[0]: L2,
    OTHER_CANDIDATES[1]: CT1,
    OTHER_CANDIDATES[2]: CT1,
    OTHER_CANDIDATES[3]: CT1,
    OTHER_CANDIDATES[4]: FURN,
}
# Exact live reader deltas/sigmas from the ON and OFF group JSON.
ON_READER_DELTAS = (
    ("refoss_main_panel_ev_charger", 67.89199999999983, 14.959523273486449),
    (MAIN, 994.5074999999997, 24.974473049694737),
    (L2, 142.85499999999956, 39.45751828766461),
    (CT1, 9.614000000000004, 1.0),
    (CT2, 4.150499999999965, 1.0),
    (SUBL2, -124.24299999999994, 20.686694908305512),
    ("refoss_sub_panel_upper_floor_humidifier", -130.663, 24.29251713747669),
)
OFF_READER_DELTAS = (
    (L2, -214.77199999999993, 33.971992829272196),
    (CT1, -9.932000000000016, 1.0),
    (CT2, -2.2229999999999563, 1.0),
    ("refoss_sub_panel_ensuite_bidet", -225.231, 1.0),
    (SUB, -232.14350000000002, 22.823245483403905),
    ("refoss_sub_panel_main_floor_plug", -9.034500000000001, 1.0),
    ("refoss_sub_panel_upper_floor_hrv", -7.125, 1.0),
)
PRIMED_GROUP_DELTAS = (
    ("refoss_main_panel_ev_charger", -75.0064999999995, 14.959523273486449),
    ("refoss_sub_panel_main_floor_plug", -6.484000000000002, 1.0),
    ("refoss_sub_panel_upper_floor_humidifier", 49.845000000000255, 24.29251713747669),
)
AUTOMATIONS = (
    "automation.main_floor_hrv_socket_sync",
    "automation.upper_floor_hrv_socket_sync",
    "automation.main_floor_fan_socket_sync",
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


def _edge(subject: str, reader: str) -> MappingEdge:
    return MappingEdge(
        mapping_edge_id=f"m::{subject}->{reader}",
        subject_kind="device",
        subject_id=subject,
        endpoint_id=reader,
        observability=Observability.DIRECT,
        lifecycle=EdgeLifecycleV3.CANDIDATE,
        declared_by="auto_placement",
        evidence=EdgeEvidence(),
        valid_from=T0 - timedelta(days=1),
    )


def _topology() -> FakeTopology:
    return FakeTopology.from_tree(
        {SUB: {MAIN: {CT1: {}, L2: {SUBL2: {GAR: {}}}, FURN: {}}}}
    )


def _operator() -> Any:
    clear_operator_cache()
    edges = [_edge(subject, reader) for subject, reader in CANDIDATE_MAPPING.items()]
    rows = tuple({r for r, _, _ in ON_READER_DELTAS + OFF_READER_DELTAS})
    subjects = tuple(("device", subject) for subject in CANDIDATE_MAPPING)
    return build_observation_operator(_topology(), _View(edges), None, rows, subjects, T0)


def _ha_event(
    entity: str,
    *,
    from_state: str | None,
    to_state: str | None,
    at: datetime,
    linked: bool,
    attributes_delta: dict[str, Any] | None = None,
    event_id: str | None = None,
) -> HAEvent:
    event = HAEvent.make(
        entity_id=entity,
        observed_at=at,
        received_at=at,
        from_state=from_state,
        to_state=to_state,
        attributes_delta=attributes_delta,
        linked=linked,
    )
    if event_id is not None:
        event = event.model_copy(update={"event_id": event_id})
    return event


def _delta(reader: str, delta_w: float, *, sigma_w: float) -> ReaderDelta:
    return ReaderDelta(
        reader_id=reader,
        delta_w=delta_w,
        sigma_w=sigma_w,
        completeness="complete",
        evidence_ref=EvidenceRef(kind="event_evidence", id=f"evd-{reader}"),
    )


def _sub_ha(event: HAEvent, *, kind: SubEventKind = SubEventKind.HA_STATE) -> SubEvent:
    return SubEvent(
        sub_event_id=f"sub-ha-{event.event_id}",
        kind=kind,
        ref=EvidenceRef(kind="ha_event", id=event.event_id),
        observed_at=event.observed_at,
        timestamp_uncertainty_s=0.0,
    )


def _sub_step(reader: str) -> SubEvent:
    return SubEvent(
        sub_event_id=f"sub-step-{reader}",
        kind=SubEventKind.READER_STEP,
        ref=EvidenceRef(kind="event_evidence", id=f"evd-{reader}"),
        observed_at=T0,
        timestamp_uncertainty_s=15.0,
    )


def _group(
    group_id: str,
    deltas: tuple[tuple[str, float, float], ...],
    ha_events: list[HAEvent],
    *,
    reasons: list[str],
    status: EventGroupStatus = EventGroupStatus.CONFIRMED,
    opened_at: datetime = T0,
    attribute_automations: bool = False,
) -> tuple[EventGroup, list[SubEvent]]:
    subs: list[SubEvent] = []
    for event in ha_events:
        is_automation = event.entity_id.startswith("automation.")
        kind = (
            SubEventKind.HA_ATTRIBUTE
            if attribute_automations and is_automation
            else SubEventKind.HA_STATE
        )
        subs.append(_sub_ha(event, kind=kind))
    reader_deltas: list[ReaderDelta] = []
    for reader, delta_w, sigma_w in deltas:
        subs.append(_sub_step(reader))
        reader_deltas.append(_delta(reader, delta_w, sigma_w=sigma_w))
    group = EventGroup(
        group_id=group_id,
        revision=8,
        status=status,
        opened_at=opened_at,
        closed_at=opened_at + timedelta(seconds=156),
        sub_events=subs,
        reader_deltas=reader_deltas,
        grouping_reasons=list(reasons),
        versions=VT,
    )
    return group, subs


def _reconcile_links() -> Any:
    """Run the dev.56 link pass against the live rename fixture."""
    open_links = [
        {
            "entity_id": OLD_ENTITY,
            "target_kind": "device",
            "target_id": TOILET,
            "role": "load_state",
            "valid_from": "2026-12-23T23:18:25.726993+00:00",
            "valid_until": None,
            "declared_by": "discovery",
        }
    ]
    registry = {
        "entities": [
            {
                "entity_id": NEW_ENTITY,
                "unique_id": "100673398",
                "platform": "lutron_caseta",
                "device_id": "5ad78d7485a23af7f4cce424cce8c5b3",
            },
            {
                "entity_id": "light.basement_bathroom_upper_jack_and_jill_toilet_pot_lights",
                "unique_id": "100673402",
                "platform": "lutron_caseta",
                "device_id": "c57d02c48114cecf103e113fdd818fba",
            },
        ],
        "devices": [
            {"id": "5ad78d7485a23af7f4cce424cce8c5b3", "name": "Master Ensuite Bathroom Toilet Pot Lights"},
            {"id": "c57d02c48114cecf103e113fdd818fba", "name": "Upper Jack and Jill Toilet Pot Lights"},
        ],
    }
    return reconcile_load_state_links(
        open_links,
        [{"entity_id": NEW_ENTITY, "state": "on"}],
        registry,
        linked_entity_ids=set(),
        unlinked_event_entities={NEW_ENTITY},
        now=T0,
    )


def _links_after_reconcile() -> dict[tuple[str, str], str]:
    result = _reconcile_links()
    assert len(result.rebindings) == 1
    item = result.rebindings[0]
    assert (item.old_entity_id, item.new_entity_id) == (OLD_ENTITY, NEW_ENTITY)
    return {(item.new_entity_id, "device"): item.target_id}


def _linked_event(event: HAEvent, links: dict[tuple[str, str], str]) -> tuple[HAEvent, tuple[tuple[str, str], ...]]:
    """Reflect what ingestion/_ha_subjects see once the link is repointed."""
    subjects = tuple(
        (kind, target_id)
        for (entity_id, kind), target_id in links.items()
        if entity_id == event.entity_id
    )
    linked = event.model_copy(update={"linked": bool(subjects)})
    return linked, subjects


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
        FakeResidual(UnknownPrior(scope_reader_id=CT1, mu_w=0.0, sigma_w=50.0, lambda_u=0.25)),
        InMemoryHistory(),
        InMemoryMatchStore(),
        VT,
        lambda: T0,
        ha_subjects=ha_subjects,
        ha_events=ha_events,
    )


def _estimate(result: Any, subject_id: str) -> Any:
    return next((e for e in result.device_estimates if e.subject_id == subject_id), None)


def _on_group_and_events() -> tuple[EventGroup, dict[str, HAEvent], dict[str, tuple[tuple[str, str], ...]]]:
    event = _ha_event(
        NEW_ENTITY,
        from_state="off",
        to_state="on",
        at=T0,
        linked=False,
        attributes_delta={"color_mode": "brightness", "brightness": 255},
        event_id="hae-39698746da53dffd",
    )
    group, _ = _group(
        "grp-9c3846ad3e5fb721",
        ON_READER_DELTAS,
        [event],
        reasons=["ambiguous_step", "temporal_overlap"],
    )
    return group, {event.event_id: event}, {}


def _off_group_and_events() -> tuple[EventGroup, dict[str, HAEvent], dict[str, tuple[tuple[str, str], ...]]]:
    start = datetime(2026, 12, 31, 5, 9, 59, 923986, tzinfo=UTC)
    toilet = _ha_event(
        NEW_ENTITY,
        from_state="on",
        to_state="off",
        at=start,
        linked=False,
        attributes_delta={"color_mode": None, "brightness": None},
        event_id="hae-2ac8dc61b2e06996",
    )
    automations = [
        _ha_event(
            entity,
            from_state="on",
            to_state="on",
            at=start + timedelta(milliseconds=200 + i * 100),
            linked=False,
            attributes_delta={"current": i % 2},
        )
        for i, entity in enumerate(AUTOMATIONS)
    ] * 2
    # Six automation on->on events, matching the live group.
    automations = automations[:6]
    group, _ = _group(
        "grp-1fc0bc195d9ae9ee",
        OFF_READER_DELTAS,
        [toilet, *automations],
        reasons=["ambiguous_step", "cadence_lag", "context_id", "temporal_overlap"],
        opened_at=start,
        attribute_automations=True,
    )
    events = {event.event_id: event for event in [toilet, *automations]}
    return group, events, {}


def _resolve_live(
    group: EventGroup,
    events: dict[str, HAEvent],
    links: dict[tuple[str, str], str],
) -> tuple[dict[str, HAEvent], dict[str, tuple[tuple[str, str], ...]]]:
    ha_events: dict[str, HAEvent] = {}
    ha_subjects: dict[str, tuple[tuple[str, str], ...]] = {}
    for event_id, event in events.items():
        linked, subjects = _linked_event(event, links)
        ha_events[event_id] = linked
        ha_subjects[event_id] = subjects
    return ha_events, ha_subjects


# --------------------------------------------------------------------------- #
# A. Live shapes with reconciliation applied: clean path fires.
# --------------------------------------------------------------------------- #


def test_on_group_with_reconciled_link_identifies_toilet_at_plus_9_614() -> None:
    links = _links_after_reconcile()
    group, raw_events, _ = _on_group_and_events()
    ha_events, ha_subjects = _resolve_live(group, raw_events, links)
    assert ha_events["hae-39698746da53dffd"].linked is True
    assert ha_subjects["hae-39698746da53dffd"] == (("device", TOILET),)

    operator = _operator()
    result = _infer(group, operator, ha_events=ha_events, ha_subjects=ha_subjects)

    toilet = _estimate(result, TOILET)
    assert toilet is not None
    assert toilet.point_w == pytest.approx(9.614, abs=1e-6)
    assert toilet.status == EstimateStatus.ESTIMATED
    assert toilet.identifiability == IdentifiabilityStatus.IDENTIFIABLE
    assert toilet.unavailable_reason is None
    assert toilet.method == "joint_delta"
    assert toilet.source_reader_ids == [CT1]
    assert any(v is not None and v > 0.0 for v in toilet.confidence.model_dump().values())

    for subject in OTHER_CANDIDATES:
        other = _estimate(result, subject)
        if other is not None:
            assert other.point_w is None, subject
            assert other.status == EstimateStatus.UNKNOWN, subject
    assert not any(
        isinstance(estimate.point_w, (int, float)) and estimate.subject_id != TOILET
        for estimate in result.device_estimates
    )
    assert all(unknown.delta_w is None for unknown in result.unknown_estimates)

    matches = {
        candidate.subject_id: result.matches.get(candidate.candidate_id)
        for candidate in result.candidates
    }
    assert matches[TOILET] != MatchState.AMBIGUOUS
    assert matches[TOILET] == MatchState.PROVISIONAL
    for subject in OTHER_CANDIDATES:
        if subject in matches:
            assert matches[subject] == MatchState.AMBIGUOUS, (subject, matches[subject])

    observations = build_observations(result, group, VT, clock=lambda: T0)
    assert len(observations) == 1
    obs = observations[0]
    assert obs.subject_id == TOILET
    assert obs.endpoint_id == CT1
    assert obs.delta_w == pytest.approx(9.614, abs=1e-6)
    assert obs.status == "confirmed"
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

    # Candidate sources carry ha_state when the event resolves to the subject.
    candidates = generate_candidates(
        group,
        operator,
        FakeModelSet.fixed({}),
        _OperatorMapping(operator),
        ha_subjects=ha_subjects,
        ha_events=ha_events,
    ).candidates
    toilet_candidate = next(c for c in candidates if c.subject_id == TOILET)
    assert "ha_state" in {str(s) for s in toilet_candidate.sources}


def test_off_group_with_six_automation_on_on_events_identifies_toilet_at_minus_9_932() -> None:
    links = _links_after_reconcile()
    group, raw_events, _ = _off_group_and_events()
    # The six automation.* on->on events are non-behavioural (on->on).
    behavioural = [e for e in raw_events.values() if _is_behavioural_ha_change(e)]
    assert len(behavioural) == 1
    assert behavioural[0].entity_id == NEW_ENTITY
    assert _clean_transition_direction(behavioural[0]) == -1
    assert all(_clean_transition_direction(e) is None for e in raw_events.values() if e.entity_id.startswith("automation."))

    ha_events, ha_subjects = _resolve_live(group, raw_events, links)
    assert ha_events["hae-2ac8dc61b2e06996"].linked is True
    assert ha_subjects["hae-2ac8dc61b2e06996"] == (("device", TOILET),)
    assert all(subjects == () for eid, subjects in ha_subjects.items() if eid != "hae-2ac8dc61b2e06996")

    operator = _operator()
    result = _infer(group, operator, ha_events=ha_events, ha_subjects=ha_subjects)
    toilet = _estimate(result, TOILET)
    assert toilet is not None
    assert toilet.point_w == pytest.approx(-9.932, abs=1e-6)
    assert toilet.status == EstimateStatus.ESTIMATED
    assert toilet.identifiability == IdentifiabilityStatus.IDENTIFIABLE
    assert toilet.unavailable_reason is None
    assert toilet.method == "joint_delta"
    assert toilet.source_reader_ids == [CT1]
    assert any(v is not None and v > 0.0 for v in toilet.confidence.model_dump().values())
    for subject in OTHER_CANDIDATES:
        other = _estimate(result, subject)
        if other is not None:
            assert other.point_w is None, subject
            assert other.status == EstimateStatus.UNKNOWN, subject
    assert not any(
        isinstance(estimate.point_w, (int, float)) and estimate.subject_id != TOILET
        for estimate in result.device_estimates
    )
    assert all(unknown.delta_w is None for unknown in result.unknown_estimates)
    observations = build_observations(result, group, VT, clock=lambda: T0)
    assert len(observations) == 1
    assert observations[0].subject_id == TOILET
    assert observations[0].delta_w == pytest.approx(-9.932, abs=1e-6)


# --------------------------------------------------------------------------- #
# B. Honesty guards: without a deterministic link nothing changes.
# --------------------------------------------------------------------------- #


def test_stale_link_with_no_successor_stays_linked_false_and_clean_path_returns_none() -> None:
    rows = [
        {
            "entity_id": OLD_ENTITY,
            "target_kind": "device",
            "target_id": TOILET,
            "role": "load_state",
            "valid_from": "2026-12-23T23:18:25.726993+00:00",
            "valid_until": None,
            "declared_by": "discovery",
        },
        {
            "entity_id": "binary_sensor.boiler_burner_flame",
            "target_kind": "device",
            "target_id": "dev_auto_boiler_burner_flame",
            "role": "load_state",
            "valid_from": "2026-12-23T23:18:25.726993+00:00",
            "valid_until": None,
            "declared_by": "discovery",
        },
    ]
    registry = {
        "entities": [
            # Only a genuinely unrelated light exists.
            {"entity_id": "light.hallway_hallway_lights", "device_id": "d-hall"},
        ],
        "devices": [{"id": "d-hall", "name": "Hallway Lights"}],
    }
    result = reconcile_load_state_links(
        rows,
        [{"entity_id": "light.hallway_hallway_lights"}],
        registry,
        linked_entity_ids={"light.hallway_hallway_lights"},
        now=T0,
    )
    assert result.rebindings == ()
    assert {u.reason for u in result.unresolved} == {"no_candidate"}

    group, raw_events, _ = _on_group_and_events()
    ha_events, ha_subjects = _resolve_live(group, raw_events, {})
    assert ha_events["hae-39698746da53dffd"].linked is False
    assert ha_subjects["hae-39698746da53dffd"] == ()
    result_infer = _infer(group, _operator(), ha_events=ha_events, ha_subjects=ha_subjects)
    toilet = _estimate(result_infer, TOILET)
    assert toilet is not None
    assert toilet.point_w is None
    assert toilet.status == EstimateStatus.UNKNOWN
    assert all(e.point_w is None for e in result_infer.device_estimates)
    assert all(unknown.delta_w is None for unknown in result_infer.unknown_estimates)
    assert build_observations(result_infer, group, VT, clock=lambda: T0) == []


def test_multi_behavioural_scene_still_blocked_with_reconciled_link() -> None:
    links = _links_after_reconcile()
    group, raw_events, _ = _on_group_and_events()
    second = _ha_event(
        "light.upstairs_hallway_upstairs_hallway_strip_lights",
        from_state="off",
        to_state="on",
        at=T0 + timedelta(milliseconds=50),
        linked=False,
    )
    raw_events[second.event_id] = second
    group = group.model_copy(
        update={
            "sub_events": [*group.sub_events, _sub_ha(second)],
        }
    )
    ha_events, ha_subjects = _resolve_live(group, raw_events, links)
    ha_subjects[second.event_id] = (("device", OTHER_CANDIDATES[3]),)
    result = _infer(group, _operator(), ha_events=ha_events, ha_subjects=ha_subjects)
    assert all(e.point_w is None for e in result.device_estimates)
    assert all(unknown.delta_w is None for unknown in result.unknown_estimates)
    assert build_observations(result, group, VT, clock=lambda: T0) == []


def test_same_ct_two_lights_still_ambiguous_with_reconciled_link() -> None:
    links = _links_after_reconcile()
    group, raw_events, _ = _on_group_and_events()
    second = _ha_event(
        "light.master_ensuite_bathroom_master_ensuite_bathroom_vanity_lights",
        from_state="off",
        to_state="on",
        at=T0 + timedelta(milliseconds=20),
        linked=False,
    )
    raw_events[second.event_id] = second
    group = group.model_copy(update={"sub_events": [*group.sub_events, _sub_ha(second)]})
    ha_events, ha_subjects = _resolve_live(group, raw_events, links)
    ha_subjects[second.event_id] = (("device", OTHER_CANDIDATES[1]),)
    result = _infer(group, _operator(), ha_events=ha_events, ha_subjects=ha_subjects)
    assert all(e.point_w is None for e in result.device_estimates)
    assert all(unknown.delta_w is None for unknown in result.unknown_estimates)
    assert build_observations(result, group, VT, clock=lambda: T0) == []


def test_primed_only_group_stays_unresolved_no_numeric_after_link_fix() -> None:
    links = _links_after_reconcile()
    start = datetime(2026, 12, 31, 4, 52, 3, 995494, tzinfo=UTC)
    event = _ha_event(
        NEW_ENTITY,
        from_state="on",
        to_state="off",
        at=start,
        linked=False,
        event_id="hae-3cb3b38ea18bc409",
    )
    group, _ = _group(
        "grp-b451e8210a817972",
        PRIMED_GROUP_DELTAS,
        [event],
        reasons=["cadence_lag", "primed_only_evidence", "temporal_overlap"],
        status=EventGroupStatus.UNRESOLVED,
        opened_at=start,
    )
    ha_events, ha_subjects = _resolve_live(group, {event.event_id: event}, links)
    assert ha_events[event.event_id].linked is True
    result = _infer(group, _operator(), ha_events=ha_events, ha_subjects=ha_subjects)
    assert result.status == EventGroupStatus.UNRESOLVED
    toilet = _estimate(result, TOILET)
    assert toilet is not None
    assert toilet.point_w is None
    assert toilet.status == EstimateStatus.UNKNOWN
    assert all(e.point_w is None for e in result.device_estimates)
    assert all(unknown.delta_w is None for unknown in result.unknown_estimates)
    assert build_observations(result, group, VT, clock=lambda: T0) == []


def test_on_group_with_model_prior_on_air_handler_still_isolates_toilet() -> None:
    links = _links_after_reconcile()
    group, raw_events, _ = _on_group_and_events()
    ha_events, ha_subjects = _resolve_live(group, raw_events, links)
    models = FakeModelSet.fixed(
        {
            OTHER_CANDIDATES[4]: DeltaPrior(
                mean_w=148.571,
                sigma_w=5.0,
                sign="pos",
                model_version_id="mdl-air-handler",
            )
        }
    )
    result = _infer(
        group, _operator(), ha_events=ha_events, ha_subjects=ha_subjects, models=models
    )
    toilet = _estimate(result, TOILET)
    assert toilet is not None and toilet.point_w == pytest.approx(9.614, abs=1e-6)
    assert all(unknown.delta_w is None for unknown in result.unknown_estimates)
    assert not any(
        isinstance(e.point_w, (int, float)) and e.subject_id != TOILET
        for e in result.device_estimates
    )


def test_on_group_confirmed_basis_is_finalized_without_no_estimate_reason() -> None:
    links = _links_after_reconcile()
    group, raw_events, _ = _on_group_and_events()
    ha_events, ha_subjects = _resolve_live(group, raw_events, links)
    result = _infer(group, _operator(), ha_events=ha_events, ha_subjects=ha_subjects)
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
        for reader, delta_w, sigma_w in ON_READER_DELTAS
    }
    basis = _confirmed_basis(group, finalized_rows.get, result_dict)
    assert basis is not None
    assert basis["finalized"] is True
    assert basis["reason"] is None, basis["reason"]
    cis = {c["subject_id"]: c for c in basis["candidate_devices"]}
    assert cis[TOILET]["match"] != "ambiguous"
    toilet_candidate = next(c for c in result.candidates if c.subject_id == TOILET)
    assert "ha_state" in {str(s) for s in toilet_candidate.sources}

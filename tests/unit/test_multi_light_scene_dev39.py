"""dev.39 (item 212): a multi-light scene must not attribute a shared-CT step
to one toggled light.

The live 7-light scene (``grp-0ebd1258be9d4513``, 2026-12-29 06:18:34-35Z)
toggled seven lights off together.  One of them (the upstairs hallway strip)
has a CONFIRMED direct mapping to ``refoss_main_panel_lights_ct2``; the other
six are candidate-mapped on other readers (or have no active mapping edge).
Because only the confirmed light entered the solve, the orchestrator built a
one-column experiment from the shared/affected reader rows and published that
light as an IDENTIFIABLE ``joint_delta`` of ``-170.408 W`` -- the whole CT2
drop, when six other lights switched in the same group.  The physical truth is
that a multi-light scene on a shared circuit does not identify which of the
simultaneously toggled lights consumed the measured step.

Owner rule (dev.39 item 212): when a group carries two or more distinct
behavioural HA state changes (a multi-light / multi-device scene), no single
toggled device may receive a numeric identifiable point for a shared-CT step
based merely on its mapping edge.  The run either publishes an honest UNKNOWN
with a clear ``unavailable_reason`` (or, when the measurements unambiguously
separate every toggled device on distinct circuits, keeps the per-device
numbers only if no device shares its measured reader with another toggled
device), and never a fabricated number for a light that merely shares a CT.

These are the failing-first pins: on main 6dc8f187 the 7-light shape attributes
``-170.408 W`` to the confirmed hallway strip.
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
    InferenceMethod,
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
from wattmosaic_engine.runtime.interfaces import UnknownPrior

from tests.support.fakes import (
    FakeModelSet,
    FakeResidual,
    FakeTopology,
    InMemoryHistory,
    InMemoryMatchStore,
)

T0 = datetime(2026, 12, 29, 6, 18, 34, 321000, tzinfo=UTC)
VT = VersionTriple(
    topology_version_id="topo-1865",
    mapping_version_id="map-361",
    model_set_id="mset-c72fd195a740",
)
MAIN_L1 = "refoss_main_panel_l1"
MAIN_L2 = "refoss_main_panel_l2"
LIGHTS_CT1 = "refoss_main_panel_lights_ct1"
LIGHTS_CT2 = "refoss_main_panel_lights_ct2"
LIGHTS_CT3 = "refoss_main_panel_lights_ct3"
KITCHEN_CT1 = "refoss_main_panel_kitchen_plug_ct1"
KITCHEN_CT2 = "refoss_main_panel_kitchen_plug_ct2"
SUB_L1 = "refoss_sub_panel_l1"
GARAGE_PLUG = "refoss_sub_panel_garage_plug"
BIDET = "refoss_sub_panel_ensuite_bidet"

# The seven lights of the live scene, with the device ids the live mapping
# assigns to the ones that have an active edge.
HALLWAY_STRIP = "dev_auto_upstairs_hallway_upstairs_hallway_strip_light"
MASTER_BEDROOM = "dev_auto_master_bedroom_master_bedroom_main_lights"
ENSUITE_STRIP = "dev_auto_master_ensuite_bathroom_master_ensuite_bathroom_strip_lights"
NORTH_WEST = "dev_auto_north_west_bedroom_north_west_bedroom_main_lights"
UPPER_OFFICE_POT = "dev_auto_upper_office_upper_office_pot_lights"
LIVING_STRIP = "dev_auto_great_room_great_room_living_room_strip_light"
KITCHEN_BAR = "dev_auto_kitchen_kitchen_bar_strip_light"

ALL_READERS = (
    MAIN_L1,
    MAIN_L2,
    LIGHTS_CT1,
    LIGHTS_CT2,
    LIGHTS_CT3,
    KITCHEN_CT1,
    KITCHEN_CT2,
    SUB_L1,
    GARAGE_PLUG,
    BIDET,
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


def _candidate_edge(subject: str, reader: str) -> MappingEdge:
    return _edge(
        subject,
        reader,
        EdgeLifecycleV3.CANDIDATE,
        declared_by="auto_placement",
        observability=Observability.INFERRED,
    )


def _topology() -> FakeTopology:
    return FakeTopology.from_tree(
        {
            MAIN_L2: {
                MAIN_L1: {KITCHEN_CT1: {}, KITCHEN_CT2: {}},
                LIGHTS_CT1: {},
                LIGHTS_CT2: {},
                LIGHTS_CT3: {},
            },
            SUB_L1: {GARAGE_PLUG: {}, BIDET: {}},
        }
    )


def _operator(
    edges: list[MappingEdge],
    subjects: tuple[tuple[str, str], ...],
    readers: tuple[str, ...] = ALL_READERS,
) -> Any:
    clear_operator_cache()
    return build_observation_operator(
        _topology(), _View(edges), None, readers, subjects, T0
    )


def _ha(
    entity: str,
    *,
    to_state: str = "off",
    at: datetime = T0,
) -> HAEvent:
    return HAEvent.make(
        entity_id=entity,
        observed_at=at,
        received_at=at,
        from_state="on" if to_state == "off" else "off",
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
    group_id: str = "grp-0ebd1258be9d4513",
    deltas: list[ReaderDelta] | None = None,
    sub_events: list[SubEvent] | None = None,
    status: EventGroupStatus = EventGroupStatus.CONFIRMED,
) -> EventGroup:
    return EventGroup(
        group_id=group_id,
        revision=10,
        status=status,
        opened_at=T0,
        closed_at=T0 + timedelta(minutes=4, seconds=47),
        sub_events=list(sub_events or []),
        reader_deltas=list(deltas or []),
        versions=VT,
    )


def _residual(*scopes: str) -> FakeResidual:
    return FakeResidual(
        UnknownPrior(
            scope_reader_id=scopes[0] if scopes else LIGHTS_CT2,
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
        residual or _residual(LIGHTS_CT1, LIGHTS_CT2, LIGHTS_CT3, MAIN_L1, MAIN_L2),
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


# --------------------------------------------------------------------------- #
# The live 7-light scene shape.
# --------------------------------------------------------------------------- #

#: mapping edge for each light in the scene, from the live map-361 facts:
#: hallway strip is confirmed direct on lights_ct2; the other mapped lights
#: are candidate/inferred on their readers; living strip, living pot, kitchen
#: bar and kitchen cabinet have no active mapping edge in this fixture.
LIVE_LIGHTS: tuple[tuple[str, str, MappingEdge | None], ...] = (
    (
        "light.great_room_living_room_strip_light",
        LIVING_STRIP,
        None,
    ),
    (
        "light.great_room_living_room_pot_lights",
        "dev_auto_great_room_great_room_living_room_pot_lights",
        None,
    ),
    (
        "light.kitchen_kitchen_bar_strip_light",
        KITCHEN_BAR,
        None,
    ),
    (
        "light.upstairs_hallway_upstairs_hallway_strip_light",
        HALLWAY_STRIP,
        _edge(HALLWAY_STRIP, LIGHTS_CT2, EdgeLifecycleV3.CONFIRMED),
    ),
    (
        "light.kitchen_kitchen_cabinet_strip_light",
        "dev_auto_kitchen_kitchen_cabinet_strip_light",
        None,
    ),
    (
        "light.master_ensuite_bathroom_master_ensuite_bathroom_strip_lights",
        ENSUITE_STRIP,
        _candidate_edge(ENSUITE_STRIP, LIGHTS_CT1),
    ),
    (
        "light.master_bedroom_master_bedroom_main_lights",
        MASTER_BEDROOM,
        _candidate_edge(MASTER_BEDROOM, LIGHTS_CT3),
    ),
)


def _live_scene() -> tuple[Any, EventGroup, dict[str, HAEvent], dict[str, Any]]:
    edges = [edge for _entity, _subject, edge in LIVE_LIGHTS if edge is not None]
    subjects = tuple(
        ("device", subject) for _entity, subject, _edge_row in LIVE_LIGHTS
    )
    operator = _operator(edges, subjects)
    events: dict[str, HAEvent] = {}
    subs: list[SubEvent] = []
    ha_subjects: dict[str, tuple[tuple[str, str], ...]] = {}
    for index, (entity, subject, _edge_row) in enumerate(LIVE_LIGHTS):
        event = _ha(entity, to_state="off", at=T0 + timedelta(milliseconds=20 * index))
        events[event.event_id] = event
        subs.append(_ha_sub(event, f"sub-ha-{index}"))
        ha_subjects[event.event_id] = (("device", subject),)
    readers = (
        MAIN_L2,
        LIGHTS_CT1,
        LIGHTS_CT2,
        LIGHTS_CT3,
        KITCHEN_CT2,
        GARAGE_PLUG,
        SUB_L1,
        BIDET,
    )
    subs.extend(_reader_sub(reader, f"sub-r-{i}") for i, reader in enumerate(readers))
    deltas = [
        _delta(MAIN_L2, 32.489),
        _delta(LIGHTS_CT1, -29.804),
        _delta(LIGHTS_CT2, -170.408),
        _delta(LIGHTS_CT3, -39.417),
        _delta(KITCHEN_CT2, None),
        _delta(GARAGE_PLUG, -3.557),
        _delta(SUB_L1, -93.55),
        _delta(BIDET, -3.102),
    ]
    group = _group(deltas=deltas, sub_events=subs)
    return operator, group, events, ha_subjects


def _assert_no_numeric_point(result: Any) -> None:
    for estimate in result.device_estimates:
        assert estimate.point_w is None, (
            f"{estimate.subject_id} was attributed {estimate.point_w} in a "
            "multi-light scene"
        )
    assert result.group_estimates == []


def _assert_unknown_with_reason(estimate: Any) -> None:
    assert estimate is not None
    assert estimate.point_w is None
    assert estimate.status == EstimateStatus.UNKNOWN
    assert estimate.identifiability != IdentifiabilityStatus.IDENTIFIABLE
    assert estimate.method == InferenceMethod.NONE
    assert estimate.unavailable_reason


def test_live_seven_light_scene_does_not_attribute_ct2_step_to_hallway_strip() -> None:
    operator, group, events, ha_subjects = _live_scene()
    result = _infer(
        group,
        operator,
        ha_events=events,
        ha_subjects=ha_subjects,
    )

    _assert_no_numeric_point(result)

    hallway = _estimate(result, HALLWAY_STRIP)
    _assert_unknown_with_reason(hallway)
    assert hallway.unavailable_reason
    # The stored record must not carry the fabricated -170.408 W point.
    assert hallway.point_w is None
    assert not (
        isinstance(hallway.point_w, (int, float)) and hallway.point_w < 0.0
    )

    # Every mapped toggled light is honest UNKNOWN with a clear reason; the
    # unmapped scene lights still get no fabricated watts either.
    for _entity, subject, edge_row in LIVE_LIGHTS:
        estimate = _estimate(result, subject)
        if edge_row is None:
            assert estimate is None or estimate.point_w is None
            continue
        _assert_unknown_with_reason(estimate)

    # No learning observation is manufactured from an unknown scene.
    assert build_observations(result, group, VT, clock=lambda: T0) == []

    # Untouched devices on the affected readers stay untouched (dev.29).
    for estimate in result.device_estimates:
        assert estimate.subject_id in {
            subject for _entity, subject, _edge_row in LIVE_LIGHTS
        }


def test_live_seven_light_scene_leaves_no_negative_published_point() -> None:
    operator, group, events, ha_subjects = _live_scene()
    result = _infer(group, operator, ha_events=events, ha_subjects=ha_subjects)
    for estimate in result.device_estimates:
        assert estimate.point_w is None or float(estimate.point_w) >= 0.0
    for estimate in result.device_estimates:
        if estimate.point_w is None:
            assert estimate.unavailable_reason is not None


# --------------------------------------------------------------------------- #
# Reduced shapes: 2 lights on the same CT, 2 lights on different CTs,
# a single light unchanged.
# --------------------------------------------------------------------------- #


def _two_lights_setup(
    edges: list[MappingEdge],
    *,
    readers: tuple[str, ...],
    topology: FakeTopology,
    entities: tuple[str, str],
    subjects: tuple[str, str],
    deltas: list[ReaderDelta],
    to_state: str = "off",
) -> tuple[Any, EventGroup, dict[str, HAEvent], dict[str, Any]]:
    operator = _operator(edges, tuple(("device", s) for s in subjects), readers=readers)
    # Allow a custom topology for the different-reader case.
    clear_operator_cache()
    operator = build_observation_operator(
        topology, _View(edges), None, readers, tuple(("device", s) for s in subjects), T0
    )
    a = _ha(entities[0], to_state=to_state, at=T0)
    b = _ha(entities[1], to_state=to_state, at=T0 + timedelta(milliseconds=30))
    subs = [_ha_sub(a, "sub-ha-a"), _ha_sub(b, "sub-ha-b")]
    subs.extend(_reader_sub(rd.reader_id, f"sub-r-{i}") for i, rd in enumerate(deltas))
    group = _group(group_id="grp-two-lights", deltas=deltas, sub_events=subs)
    events = {a.event_id: a, b.event_id: b}
    ha_subjects = {
        a.event_id: (("device", subjects[0]),),
        b.event_id: (("device", subjects[1]),),
    }
    return operator, group, events, ha_subjects


def test_two_lights_same_ct_confirmed_plus_candidate_stays_unknown() -> None:
    """One confirmed + one candidate light toggled together on one CT."""
    edges = [
        _edge("lamp-a", LIGHTS_CT1, EdgeLifecycleV3.CONFIRMED),
        _candidate_edge("lamp-b", LIGHTS_CT1),
    ]
    deltas = [_delta(LIGHTS_CT1, -45.0)]
    operator, group, events, ha_subjects = _two_lights_setup(
        edges,
        readers=(MAIN_L1, LIGHTS_CT1),
        topology=FakeTopology.from_tree({MAIN_L1: {LIGHTS_CT1: {}}}),
        entities=("light.lamp-a", "light.lamp-b"),
        subjects=("lamp-a", "lamp-b"),
        deltas=deltas,
    )
    result = _infer(group, operator, ha_events=events, ha_subjects=ha_subjects)

    _assert_no_numeric_point(result)
    _assert_unknown_with_reason(_estimate(result, "lamp-a"))
    _assert_unknown_with_reason(_estimate(result, "lamp-b"))
    assert build_observations(result, group, VT, clock=lambda: T0) == []


def test_two_lights_same_ct_both_confirmed_stays_unknown() -> None:
    """Two confirmed lights toggled together on one shared CT."""
    edges = [
        _edge("lamp-a", LIGHTS_CT1, EdgeLifecycleV3.CONFIRMED),
        _edge("lamp-b", LIGHTS_CT1, EdgeLifecycleV3.CONFIRMED),
    ]
    deltas = [_delta(LIGHTS_CT1, -45.0)]
    operator, group, events, ha_subjects = _two_lights_setup(
        edges,
        readers=(MAIN_L1, LIGHTS_CT1),
        topology=FakeTopology.from_tree({MAIN_L1: {LIGHTS_CT1: {}}}),
        entities=("light.lamp-a", "light.lamp-b"),
        subjects=("lamp-a", "lamp-b"),
        deltas=deltas,
    )
    result = _infer(group, operator, ha_events=events, ha_subjects=ha_subjects)

    _assert_no_numeric_point(result)
    for subject in ("lamp-a", "lamp-b"):
        estimate = _estimate(result, subject)
        assert estimate is not None
        assert estimate.point_w is None
        assert estimate.status == EstimateStatus.UNKNOWN
        assert estimate.unavailable_reason
    assert build_observations(result, group, VT, clock=lambda: T0) == []


def test_two_lights_on_distinct_circuits_keep_their_separate_numbers() -> None:
    """Unambiguous separation: each toggled light owns a different CT."""
    edges = [
        _edge("lamp-a", LIGHTS_CT1, EdgeLifecycleV3.CONFIRMED),
        _edge("lamp-b", LIGHTS_CT2, EdgeLifecycleV3.CONFIRMED),
    ]
    deltas = [_delta(LIGHTS_CT1, -10.0), _delta(LIGHTS_CT2, -20.0)]
    operator, group, events, ha_subjects = _two_lights_setup(
        edges,
        readers=(MAIN_L1, LIGHTS_CT1, LIGHTS_CT2),
        topology=FakeTopology.from_tree(
            {MAIN_L1: {LIGHTS_CT1: {}, LIGHTS_CT2: {}}}
        ),
        entities=("light.lamp-a", "light.lamp-b"),
        subjects=("lamp-a", "lamp-b"),
        deltas=deltas,
    )
    result = _infer(group, operator, ha_events=events, ha_subjects=ha_subjects)

    a = _estimate(result, "lamp-a")
    b = _estimate(result, "lamp-b")
    assert a is not None and a.point_w == pytest.approx(-10.0, abs=1e-6)
    assert b is not None and b.point_w == pytest.approx(-20.0, abs=1e-6)
    assert a.status == EstimateStatus.ESTIMATED
    assert b.status == EstimateStatus.ESTIMATED


def test_single_light_clean_toggle_stays_numeric() -> None:
    """Control: a single light toggled alone on its CT stays numeric."""
    edges = [
        _edge(HALLWAY_STRIP, LIGHTS_CT2, EdgeLifecycleV3.CONFIRMED),
    ]
    operator = _operator(
        edges,
        (("device", HALLWAY_STRIP),),
        readers=(MAIN_L1, LIGHTS_CT2),
    )
    event = _ha(
        "light.upstairs_hallway_upstairs_hallway_strip_light",
        to_state="on",
        at=T0,
    )
    group = _group(
        group_id="grp-single-light",
        deltas=[_delta(LIGHTS_CT2, 45.0)],
        sub_events=[_ha_sub(event), _reader_sub(LIGHTS_CT2)],
    )
    result = _infer(
        group,
        operator,
        ha_events={event.event_id: event},
        ha_subjects={event.event_id: (("device", HALLWAY_STRIP),)},
    )
    strip = _estimate(result, HALLWAY_STRIP)
    assert strip is not None
    assert strip.point_w == pytest.approx(45.0, abs=1e-6)
    assert strip.status == EstimateStatus.ESTIMATED
    assert strip.identifiability == IdentifiabilityStatus.IDENTIFIABLE
    assert strip.unavailable_reason is None

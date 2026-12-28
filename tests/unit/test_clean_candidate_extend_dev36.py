"""dev.36 (items 170, 171): clean candidate devices and confirmed clean groups.

Item 170 extends the dev.35 clean single-candidate rule to every behavioural HA
domain already recognised by ``_CLEAN_BEHAVIOURAL_DOMAINS`` (a humidifier or
switch is treated exactly like a light): one genuine behavioural state change,
linked to one candidate-mapped device, with a complete sign-consistent measured
step on that device's direct mapped reader yields a signed numeric point, no
leak to another device, and a learning observation.  Every ambiguous shape
stays UNKNOWN ``shared_ct_mapping_unconfirmed``.

Item 171 fixes the live group shape ``grp-2d39da522f0f022d``: a clean HA toggle
(Wrapped by a measured CT step) became PROVISIONAL via P4's first post-sample
and was then closed by a version-promotion rebind, which only confirmed
MATCHING/REVISED and wrongly forced PROVISIONAL-with-watts to UNRESOLVED.  The
grouping rebind now gives the same lifecycle as ``tick``: a quiet/open group with
reader evidence and PROVISIONAL/MATCHING/REVISED becomes CONFIRMED; HA-only
groups stay UNRESOLVED and their observations stay rejected.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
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
    LearningObservation,
    MappingEdge,
    MeasurementEvent,
    Observability,
    ReaderDelta,
    StepClass,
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
from wattmosaic_engine.learning.sample_filter import (
    GateInputs,
    GateRejection,
    evaluate_gate,
)
from wattmosaic_engine.realtime.grouping import (
    DEFAULT_QUIET_S,
    GroupingEngine,
)
from wattmosaic_engine.runtime.interfaces import UnknownPrior
from wattmosaic_engine.storage.database import Database
from wattmosaic_engine.storage.repositories.evidence import EvidenceRepository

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
NEW_VT = VersionTriple(
    topology_version_id="topo-1701",
    mapping_version_id="map-336",
    model_set_id="mset-8bd7f0514944",
)
CT1 = "refoss_main_panel_lights_ct1"
HUM_CT = "refoss_sub_panel_main_floor_humidifier"
MAIN = "refoss_main_panel_l1"
TOILET = "dev_auto_basement_bathroom_basement_bathroom_toilet_pot_lights"
THEATER = "dev_auto_media_room_basement_theater_pot_lights"
HUMIDIFIER = "dev_auto_main_floor_humidifier_running"
SWITCH = "dev_auto_garage_dehumidifier_switch"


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
    group_id: str = "grp-dev36clean000001",
    deltas: list[ReaderDelta] | None = None,
    sub_events: list[SubEvent] | None = None,
    status: EventGroupStatus = EventGroupStatus.CONFIRMED,
    opened_at: datetime = T0,
    revision: int = 2,
) -> EventGroup:
    return EventGroup(
        group_id=group_id,
        revision=revision,
        status=status,
        opened_at=opened_at,
        closed_at=opened_at + timedelta(seconds=73)
        if status not in (EventGroupStatus.DETECTED, EventGroupStatus.MATCHING, EventGroupStatus.PROVISIONAL)
        else None,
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
        residual or _residual(CT1, MAIN),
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


def _candidate_edge(subject: str, reader: str) -> MappingEdge:
    return _edge(
        subject,
        reader,
        EdgeLifecycleV3.CANDIDATE,
        declared_by="auto_placement",
        observability=Observability.INFERRED,
    )


def _step(
    reader: str,
    at: datetime,
    delta_w: float = -6.937,
    *,
    sigma_w: float = 1.0,
    event_id: str | None = None,
) -> MeasurementEvent:
    return MeasurementEvent(
        event_id=event_id or f"mev-{reader}-{at.strftime('%H%M%S%f')}",
        reader_id=reader,
        delta_w=delta_w,
        sigma_w=sigma_w,
        z_score=-6.0 if delta_w < 0 else 6.0,
        step_class=StepClass.SUSTAINED,
        onset_lo=at - timedelta(seconds=2),
        onset_hi=at + timedelta(seconds=15),
        pre_level_w=100.0,
        post_level_w=100.0 + delta_w,
        quality_score=0.9,
        detected_at=at + timedelta(seconds=1),
    )


def _toilet_edges() -> list[MappingEdge]:
    return [
        _edge(THEATER, CT1, EdgeLifecycleV3.CONFIRMED),
        _candidate_edge(TOILET, CT1),
    ]


def _toilet_operator() -> Any:
    return _operator(
        _toilet_edges(),
        (("device", TOILET), ("device", THEATER)),
    )


def _toilet_event(to_state: str = "off") -> HAEvent:
    return _ha(
        "light.basement_bathroom_basement_bathroom_toilet_pot_lights",
        to_state=to_state,
    )


# --------------------------------------------------------------------------- #
# A. Item 170: clean non-light candidate devices (humidifier / switch).
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("device", "reader", "entity", "to_state", "delta_w"),
    [
        (
            HUMIDIFIER,
            HUM_CT,
            "humidifier.main_floor_humidifier",
            "on",
            210.067,
        ),
        (
            SWITCH,
            HUM_CT,
            "switch.garage_dehumidifier",
            "off",
            -139.0,
        ),
    ],
    ids=["humidifier-on", "switch-off"],
)
def test_clean_single_behavioural_device_is_numeric_and_emits_observation(
    device: str,
    reader: str,
    entity: str,
    to_state: str,
    delta_w: float,
) -> None:
    event = _ha(entity, to_state=to_state)
    operator = _operator(
        [
            _edge(THEATER, reader, EdgeLifecycleV3.CONFIRMED),
            _candidate_edge(device, reader),
        ],
        (("device", device), ("device", THEATER)),
        readers=(MAIN, reader),
        topology=FakeTopology.from_tree({MAIN: {reader: {}}}),
    )
    group = _group(
        group_id="grp-883bb6747aa41527",
        deltas=[_delta(reader, delta_w)],
        sub_events=[_ha_sub(event), _reader_sub(reader)],
    )
    result = _infer(
        group,
        operator,
        models=_models({THEATER: 91.746}),
        residual=_residual(reader, MAIN),
        ha_events={event.event_id: event},
        ha_subjects={event.event_id: (("device", device),)},
    )

    estimate = _estimate(result, device)
    assert estimate is not None
    assert estimate.point_w == pytest.approx(delta_w, abs=1e-6)
    assert estimate.status == EstimateStatus.ESTIMATED
    assert estimate.identifiability == IdentifiabilityStatus.IDENTIFIABLE
    assert estimate.method == "joint_delta"
    assert estimate.unavailable_reason is None
    assert estimate.source_reader_ids == [reader]
    assert estimate.confidence.identifiability == pytest.approx(1.0, abs=1e-6)
    assert estimate.confidence.topology_consistency is not None
    assert 0.0 < estimate.confidence.topology_consistency < 1.0
    assert result.residual_w_by_reader.get(reader) == pytest.approx(0.0, abs=1e-6)
    assert all(u.delta_w is None for u in result.unknown_estimates)

    # No leak to the untouched modeled load on the same reader.
    other = _estimate(result, THEATER)
    if other is not None:
        assert other.point_w is None
        assert other.status == EstimateStatus.UNKNOWN

    observations = build_observations(result, group, VT, clock=lambda: T0)
    assert len(observations) == 1
    obs = observations[0]
    assert obs.subject_id == device
    assert obs.endpoint_id == reader
    assert obs.delta_w == pytest.approx(delta_w, abs=1e-6)
    assert obs.identifiability == IdentifiabilityStatus.IDENTIFIABLE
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
    assert decision.apply(obs).status == "confirmed"


def test_clean_humidifier_does_not_leak_to_other_candidate_or_reader() -> None:
    event = _ha("humidifier.main_floor_humidifier", to_state="on")
    other_reader = "refoss_main_panel_l2"
    edges = [
        _candidate_edge(HUMIDIFIER, HUM_CT),
        _candidate_edge(SWITCH, HUM_CT),
        _edge(THEATER, other_reader, EdgeLifecycleV3.CONFIRMED),
    ]
    operator = _operator(
        edges,
        (
            ("device", HUMIDIFIER),
            ("device", SWITCH),
            ("device", THEATER),
        ),
        readers=(MAIN, HUM_CT, other_reader),
        topology=FakeTopology.from_tree(
            {MAIN: {HUM_CT: {}, other_reader: {}}}
        ),
    )
    group = _group(
        group_id="grp-8b1c4533c10c1cc6",
        deltas=[
            _delta(HUM_CT, 193.106),
            _delta(other_reader, 1416.754, sigma_w=74.132958),
        ],
        sub_events=[
            _ha_sub(event),
            _reader_sub(HUM_CT),
            _reader_sub(other_reader),
        ],
    )
    result = _infer(
        group,
        operator,
        models=_models({THEATER: 1416.0}),
        residual=_residual(HUM_CT, other_reader, MAIN),
        ha_events={event.event_id: event},
        ha_subjects={event.event_id: (("device", HUMIDIFIER),)},
    )

    humidifier = _estimate(result, HUMIDIFIER)
    assert humidifier is not None
    assert humidifier.point_w == pytest.approx(193.106, abs=1e-6)
    assert humidifier.source_reader_ids == [HUM_CT]

    # The other candidate-mapped device keeps the honest item-30 UNKNOWN.
    other_candidate = _estimate(result, SWITCH)
    assert other_candidate is not None
    assert other_candidate.point_w is None
    assert other_candidate.status == EstimateStatus.UNKNOWN
    assert other_candidate.unavailable_reason == "shared_ct_mapping_unconfirmed"

    # Neither the untouched variable load nor the unrelated reader is absorbed.
    theater = _estimate(result, THEATER)
    if theater is not None:
        assert theater.point_w is None
        assert theater.status == EstimateStatus.UNKNOWN
    assert result.residual_w_by_reader.get(other_reader) is None
    assert all(u.delta_w is None for u in result.unknown_estimates)


def _assert_unknown_strip(result: Any, subject_id: str) -> Any:
    estimate = _estimate(result, subject_id)
    assert estimate is not None
    assert estimate.point_w is None
    assert estimate.status == EstimateStatus.UNKNOWN
    assert estimate.unavailable_reason == "shared_ct_mapping_unconfirmed"
    return estimate


def test_multi_device_scene_stays_unknown_with_reason() -> None:
    a = _ha("humidifier.main_floor_humidifier", to_state="on")
    b = _ha("switch.garage_dehumidifier", to_state="off", at=T0 + timedelta(milliseconds=20))
    operator = _operator(
        [_candidate_edge(HUMIDIFIER, HUM_CT), _candidate_edge(SWITCH, HUM_CT)],
        (("device", HUMIDIFIER), ("device", SWITCH)),
        readers=(MAIN, HUM_CT),
        topology=FakeTopology.from_tree({MAIN: {HUM_CT: {}}}),
    )
    group = _group(
        group_id="grp-dev36scene000001",
        deltas=[_delta(HUM_CT, 210.067)],
        sub_events=[_ha_sub(a), _ha_sub(b, "sub-ha-switch"), _reader_sub(HUM_CT)],
        status=EventGroupStatus.UNRESOLVED,
    )
    result = _infer(
        group,
        operator,
        ha_events={a.event_id: a, b.event_id: b},
        ha_subjects={
            a.event_id: (("device", HUMIDIFIER),),
            b.event_id: (("device", SWITCH),),
        },
    )
    _assert_unknown_strip(result, HUMIDIFIER)
    _assert_unknown_strip(result, SWITCH)
    assert all(e.point_w is None for e in result.device_estimates)
    assert all(u.delta_w is None for u in result.unknown_estimates)
    assert build_observations(result, group, VT, clock=lambda: T0) == []


def test_humidifier_missing_delta_stays_unknown_with_reason() -> None:
    event = _ha("humidifier.main_floor_humidifier", to_state="on")
    operator = _operator(
        [
            _edge(THEATER, HUM_CT, EdgeLifecycleV3.CONFIRMED),
            _candidate_edge(HUMIDIFIER, HUM_CT),
        ],
        (("device", HUMIDIFIER), ("device", THEATER)),
        readers=(MAIN, HUM_CT),
        topology=FakeTopology.from_tree({MAIN: {HUM_CT: {}}}),
    )
    group = _group(
        group_id="grp-dev36missing00001",
        deltas=[_delta(HUM_CT, None)],
        sub_events=[_ha_sub(event), _reader_sub(HUM_CT)],
        status=EventGroupStatus.UNRESOLVED,
    )
    result = _infer(
        group,
        operator,
        models=_models({THEATER: 91.746}),
        residual=_residual(HUM_CT, MAIN),
        ha_events={event.event_id: event},
        ha_subjects={event.event_id: (("device", HUMIDIFIER),)},
    )
    _assert_unknown_strip(result, HUMIDIFIER)
    assert all(e.point_w is None for e in result.device_estimates)
    assert build_observations(result, group, VT, clock=lambda: T0) == []


@pytest.mark.parametrize(
    ("to_state", "delta_w"),
    [("on", -210.067), ("off", 210.067)],
    ids=["on-with-falling-ct", "off-with-rising-ct"],
)
def test_humidifier_sign_conflict_stays_unknown(to_state: str, delta_w: float) -> None:
    event = _ha("humidifier.main_floor_humidifier", to_state=to_state)
    operator = _operator(
        [_candidate_edge(HUMIDIFIER, HUM_CT)],
        (("device", HUMIDIFIER),),
        readers=(MAIN, HUM_CT),
        topology=FakeTopology.from_tree({MAIN: {HUM_CT: {}}}),
    )
    group = _group(
        group_id="grp-dev36sign000001",
        deltas=[_delta(HUM_CT, delta_w)],
        sub_events=[_ha_sub(event), _reader_sub(HUM_CT)],
        status=EventGroupStatus.UNRESOLVED,
    )
    result = _infer(
        group,
        operator,
        residual=_residual(HUM_CT, MAIN),
        ha_events={event.event_id: event},
        ha_subjects={event.event_id: (("device", HUMIDIFIER),)},
    )
    _assert_unknown_strip(result, HUMIDIFIER)
    assert build_observations(result, group, VT, clock=lambda: T0) == []


def test_concurrent_behavioural_change_stays_unknown() -> None:
    humidifier = _ha("humidifier.main_floor_humidifier", to_state="on")
    light = _ha(
        "light.hallway",
        to_state="on",
        at=T0 + timedelta(milliseconds=30),
        linked=False,
    )
    operator = _operator(
        [_candidate_edge(HUMIDIFIER, HUM_CT)],
        (("device", HUMIDIFIER),),
        readers=(MAIN, HUM_CT),
        topology=FakeTopology.from_tree({MAIN: {HUM_CT: {}}}),
    )
    group = _group(
        group_id="grp-dev36concurrent01",
        deltas=[_delta(HUM_CT, 210.067)],
        sub_events=[_ha_sub(humidifier), _ha_sub(light, "sub-ha-light"), _reader_sub(HUM_CT)],
        status=EventGroupStatus.UNRESOLVED,
    )
    result = _infer(
        group,
        operator,
        residual=_residual(HUM_CT, MAIN),
        ha_events={humidifier.event_id: humidifier, light.event_id: light},
        ha_subjects={humidifier.event_id: (("device", HUMIDIFIER),)},
    )
    _assert_unknown_strip(result, HUMIDIFIER)
    assert all(e.point_w is None for e in result.device_estimates)
    assert build_observations(result, group, VT, clock=lambda: T0) == []


# --------------------------------------------------------------------------- #
# B. Item 171: provisional clean reader group must CONFIRM on promotion rebind.
# --------------------------------------------------------------------------- #


def _clean_toilet_group_engine(
    repo: EvidenceRepository,
    *,
    event: HAEvent | None = None,
) -> tuple[GroupingEngine, EventGroup, HAEvent]:
    event = event or _toilet_event("off")
    engine = GroupingEngine(versions=VT, repository=repo)
    engine.on_ha_event(event, now=event.observed_at)
    group = engine.on_reader_step(
        _step(CT1, event.observed_at, -6.937, event_id="mev-clean-toilet"),
        now=event.observed_at + timedelta(seconds=2),
        evidence_id="evd-clean-toilet",
    )
    assert group.status == EventGroupStatus.MATCHING
    provisional = engine.on_provisional(
        SimpleNamespace(evidence_id="evd-clean-toilet")  # type: ignore[arg-type]
    )
    assert provisional is not None
    assert provisional.status == EventGroupStatus.PROVISIONAL
    return engine, provisional, event


def test_provisional_clean_group_with_watts_rebinds_to_confirmed(
    tmp_path: Path,
) -> None:
    repo = EvidenceRepository(Database(tmp_path / "rebind.db"))
    engine, provisional, _ = _clean_toilet_group_engine(repo)
    assert provisional.reader_deltas
    assert provisional.reader_deltas[0].delta_w == pytest.approx(-6.937, abs=1e-6)
    assert provisional.reader_deltas[0].completeness == "complete"

    topology = FakeTopology.from_tree({MAIN: {CT1: {}}})
    promoted_at = provisional.opened_at + timedelta(seconds=73)
    closed = engine.rebind(NEW_VT, topology, now=promoted_at)

    assert [g.group_id for g in closed] == [provisional.group_id]
    final = engine.current(provisional.group_id)
    assert final is not None
    # Finalized under its own triple, same revision, never UNRESOLVED.
    assert final.status == EventGroupStatus.CONFIRMED
    assert final.closed_at == promoted_at
    assert final.versions == VT
    assert final.revision == provisional.revision
    assert final.sub_events == provisional.sub_events
    stored = repo.group_revision(provisional.group_id, provisional.revision)
    assert stored is not None
    assert stored.status == EventGroupStatus.CONFIRMED
    assert stored.versions == VT
    assert stored.reader_deltas[0].delta_w == pytest.approx(-6.937, abs=1e-6)


def test_provisional_group_without_watts_still_rebinds_unresolved(
    tmp_path: Path,
) -> None:
    repo = EvidenceRepository(Database(tmp_path / "nowatts.db"))
    engine = GroupingEngine(versions=VT, repository=repo)
    group = engine.on_ha_event(_toilet_event("off"), now=T0)
    assert group.status == EventGroupStatus.DETECTED
    # P4 makes an HA-only group PROVISIONAL too; with no numeric delta it must
    # still close UNRESOLVED rather than confirming silence.
    engine.on_provisional(SimpleNamespace(evidence_id="evd-none") )  # type: ignore[arg-type]
    engine.rebind(
        NEW_VT,
        FakeTopology.from_tree({MAIN: {CT1: {}}}),
        now=T0 + timedelta(seconds=20),
    )
    final = engine.current(group.group_id)
    assert final is not None
    assert final.status == EventGroupStatus.UNRESOLVED
    assert not final.reader_deltas
    stored = repo.latest_group(group.group_id)
    assert stored is not None
    assert stored.status == EventGroupStatus.UNRESOLVED


def test_ha_only_group_stays_unresolved_and_is_not_reopened(
    tmp_path: Path,
) -> None:
    repo = EvidenceRepository(Database(tmp_path / "haonly.db"))
    engine = GroupingEngine(versions=VT, repository=repo)
    event = _toilet_event("off")
    old = engine.on_ha_event(event, now=event.observed_at)
    engine.rebind(
        NEW_VT,
        FakeTopology.from_tree({MAIN: {CT1: {}}}),
        now=T0 + timedelta(seconds=20),
    )
    final = engine.current(old.group_id)
    assert final is not None
    assert final.status == EventGroupStatus.UNRESOLVED
    assert not final.reader_deltas
    stored = repo.latest_group(old.group_id)
    assert stored is not None
    assert stored.status == EventGroupStatus.UNRESOLVED
    # A later reader step forms a new group under the promoted triple; the
    # closed HA-only group is never re-opened with watts.
    step = engine.on_reader_step(
        _step(CT1, event.observed_at, -6.937, event_id="mev-after-rebind"),
        now=T0 + timedelta(seconds=21),
        evidence_id="evd-after-rebind",
    )
    assert step.group_id != old.group_id
    assert step.versions == NEW_VT
    assert engine.current(old.group_id).status == EventGroupStatus.UNRESOLVED  # type: ignore[union-attr]


def test_clean_light_change_reaches_confirmed_observation_and_readiness(
    tmp_path: Path,
) -> None:
    repo = EvidenceRepository(Database(tmp_path / "clean.db"))
    engine, provisional, event = _clean_toilet_group_engine(repo)
    promoted_at = provisional.opened_at + timedelta(seconds=73)
    engine.rebind(
        NEW_VT,
        FakeTopology.from_tree({MAIN: {CT1: {}}}),
        now=promoted_at,
    )
    confirmed = engine.current(provisional.group_id)
    assert confirmed is not None
    assert confirmed.status == EventGroupStatus.CONFIRMED

    result = _infer(
        confirmed,
        _toilet_operator(),
        models=_models({THEATER: 91.746}),
        ha_events={event.event_id: event},
        ha_subjects={event.event_id: (("device", TOILET),)},
    )
    assert result.status == EventGroupStatus.CONFIRMED
    toilet = _estimate(result, TOILET)
    assert toilet is not None
    assert toilet.point_w == pytest.approx(-6.937, abs=1e-6)
    assert toilet.status == EstimateStatus.ESTIMATED
    assert toilet.source_reader_ids == [CT1]
    assert toilet.unavailable_reason is None

    observations = build_observations(result, confirmed, VT, clock=lambda: T0)
    assert len(observations) == 1
    obs = observations[0]
    assert obs.subject_id == TOILET
    assert obs.delta_w == pytest.approx(-6.937, abs=1e-6)
    decision = evaluate_gate(
        obs,
        GateInputs(
            group_status=confirmed.status,
            measurement_quality_ok=True,
            unknown_share=None,
            independent_event=True,
        ),
        clock=lambda: T0,
    )
    assert decision.accepted is True
    stamped = decision.apply(obs)
    assert stamped.status == "confirmed"
    assert stamped.rejection_reason is None

    db = Database(tmp_path / "readiness.db")
    try:
        learning_repo = db.repos.learning
        before = learning_repo.promotion_readiness(required_events=MIN_INDEPENDENT_EVENTS)
        assert before is not None
        assert before["subjects"] == []
        assert before["awaiting_count"] == 0
        assert before["ready_count"] == 0

        assert learning_repo.put_observation(stamped) is True
        after = learning_repo.promotion_readiness(required_events=MIN_INDEPENDENT_EVENTS)
        assert after is not None
        entry = next(s for s in after["subjects"] if s["subject_id"] == TOILET)
        assert entry["confirmed_observations"] == 1
        assert entry["independent_events"] == 1
        assert entry["required_events"] == 5
        assert entry["remaining_events"] == 4
        assert entry["ready"] is False
        assert after["awaiting_count"] == 1
        assert after["ready_count"] == 0

        # Four further independent clean toggles clear the five-event floor.
        extra = [
            stamped.model_copy(
                update={
                    "observation_id": f"obs-dev36-{i}",
                    "event_group_ref": EvidenceRef(
                        kind="event_group", id=f"grp-dev36-{i}"
                    ),
                }
            )
            for i in range(1, MIN_INDEPENDENT_EVENTS)
        ]
        for row in extra:
            assert learning_repo.put_observation(row) is True
        ready = learning_repo.promotion_readiness(required_events=MIN_INDEPENDENT_EVENTS)
        assert ready is not None
        ready_entry = next(s for s in ready["subjects"] if s["subject_id"] == TOILET)
        assert ready_entry["independent_events"] == MIN_INDEPENDENT_EVENTS
        assert ready_entry["remaining_events"] == 0
        assert ready_entry["ready"] is True
        assert ready["ready_count"] == 1
        assert independent_event_count([stamped, *extra]) == MIN_INDEPENDENT_EVENTS
    finally:
        db.close()


def test_clean_confirmed_group_stays_clean_when_a_late_step_revises_it(
    tmp_path: Path,
) -> None:
    # Revision-after-delta (item 171 done_means): once the clean group is
    # CONFIRMED, a late reader step appends revision+1 as REVISED; the clean
    # estimate, confirmed observation and learning gate acceptance survive the
    # revision, and the prior CONFIRMED revision stays byte-identical on disk.
    repo = EvidenceRepository(Database(tmp_path / "revision-after-delta.db"))
    engine, provisional, event = _clean_toilet_group_engine(repo)
    promoted_at = provisional.opened_at + timedelta(seconds=73)
    engine.rebind(
        NEW_VT,
        FakeTopology.from_tree({MAIN: {CT1: {}}}),
        now=promoted_at,
    )
    confirmed = engine.current(provisional.group_id)
    assert confirmed is not None
    assert confirmed.status == EventGroupStatus.CONFIRMED
    confirmed_bytes = confirmed.model_dump_json()
    assert repo.group_revision(confirmed.group_id, confirmed.revision).model_dump_json() == confirmed_bytes

    late = _step(MAIN, event.observed_at, 4.0, event_id="mev-late-main")
    revised = engine.on_late_reader_step(
        late,
        now=promoted_at + timedelta(seconds=7),
        target_group_id=confirmed.group_id,
    )
    assert revised is not None
    assert revised.group_id == confirmed.group_id
    assert revised.revision == confirmed.revision + 1
    assert revised.status == EventGroupStatus.REVISED
    # The prior revision is immutable; the new row is appended on disk.
    assert confirmed.model_dump_json() == confirmed_bytes
    assert repo.group_revision(confirmed.group_id, confirmed.revision).model_dump_json() == confirmed_bytes
    assert repo.latest_group(confirmed.group_id).model_dump_json() == revised.model_dump_json()
    deltas = {d.reader_id: d.delta_w for d in revised.reader_deltas}
    assert deltas[CT1] == pytest.approx(-6.937, abs=1e-6)
    assert deltas[MAIN] == pytest.approx(4.0, abs=1e-6)

    result = _infer(
        revised,
        _toilet_operator(),
        models=_models({THEATER: 91.746}),
        ha_events={event.event_id: event},
        ha_subjects={event.event_id: (("device", TOILET),)},
    )
    assert result.status == EventGroupStatus.REVISED
    toilet = _estimate(result, TOILET)
    assert toilet is not None
    assert toilet.point_w == pytest.approx(-6.937, abs=1e-6)
    assert toilet.status == EstimateStatus.ESTIMATED
    assert toilet.source_reader_ids == [CT1]

    observations = build_observations(result, revised, VT, clock=lambda: T0)
    assert len(observations) == 1
    obs = observations[0]
    assert obs.subject_id == TOILET
    assert obs.delta_w == pytest.approx(-6.937, abs=1e-6)
    assert obs.status == "confirmed"
    decision = evaluate_gate(
        obs,
        GateInputs(
            group_status=revised.status,
            measurement_quality_ok=True,
            unknown_share=None,
            independent_event=True,
        ),
        clock=lambda: T0,
    )
    assert decision.accepted is True
    assert decision.apply(obs).status == "confirmed"
    assert decision.rejection_reason is None


def test_ha_only_unresolved_group_observation_is_rejected() -> None:
    # An HA-only group closes UNRESOLVED with no reader delta and no observation.
    assert EventGroupStatus.UNRESOLVED.value not in {
        "confirmed",
        "revised",
    }
    obs = LearningObservation(
        observation_id="obs-ha-only-dev36",
        subject_kind="device",
        subject_id=TOILET,
        endpoint_id=CT1,
        event_group_ref=EvidenceRef(kind="event_group", id="grp-ha-only"),
        transition="off",
        attributes={},
        delta_w=-6.937,
        level_w=None,
        status="confirmed",
        rejection_reason=None,
        identifiability=IdentifiabilityStatus.IDENTIFIABLE,
        basis="DELTA",
        created_at=T0,
    )
    decision = evaluate_gate(
        obs,
        GateInputs(
            group_status=EventGroupStatus.UNRESOLVED,
            measurement_quality_ok=True,
            unknown_share=None,
            independent_event=True,
        ),
        clock=lambda: T0,
    )
    assert decision.accepted is False
    assert decision.rejection_reason is GateRejection.GROUP_NOT_CONFIRMED
    assert decision.apply(obs).status != "confirmed"


def test_clean_path_does_not_confirm_ha_only_group_on_tick(tmp_path: Path) -> None:
    repo = EvidenceRepository(Database(tmp_path / "haonly-tick.db"))
    engine = GroupingEngine(versions=VT, repository=repo)
    event = _toilet_event("off")
    group = engine.on_ha_event(event, now=event.observed_at)
    changed = engine.tick(T0 + timedelta(seconds=DEFAULT_QUIET_S + 1))
    assert [g.status for g in changed] == [EventGroupStatus.UNRESOLVED]
    assert engine.current(group.group_id).status == EventGroupStatus.UNRESOLVED  # type: ignore[union-attr]
    stored = repo.latest_group(group.group_id)
    assert stored is not None
    assert stored.status == EventGroupStatus.UNRESOLVED
    assert not stored.reader_deltas

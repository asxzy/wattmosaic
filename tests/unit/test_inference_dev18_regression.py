"""Item 72: dev.18 inference regression on live-shaped light-toggle groups.

The live dev.20 install stopped producing numeric non-direct device estimates
after dev.18 even though confirmed-mapped lights toggled on their own CT and
the group carried a positive delta on that CT.  The final revisions of
``grp-3c60bc2e634a9afc`` (vanity lights) and ``grp-a85ec3da0623775c`` (closet
lights) had no ``ha_state`` candidate at all: I2's sign-disagreement hard
reject scanned *every* reader delta in the group, so an unrelated negative
reader (an HRV, a sub-panel, a plug) rejected a confirmed-mapped light whose
own mapped CT agreed with the ON transition.

These tests pin the scoped rule:

* a confirmed-mapped light ON transition is hard-rejected only by a clearly
  negative delta on a reader that actually observes that candidate (its own
  mapped reader / operator support), never by an unrelated reader;
* the own-reader negative case remains hard-rejected (I2 step 4);
* retired-mapping lights and untouched mapping-only devices still get no
  fabricated watts, not even 0.0 W (Item 63 / HB §18);
* missing delta/sigma never manufactures a number.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from wattmosaic_engine.contracts import (
    CandidateHypothesis,
    CandidateSource,
    DeltaPrior,
    EdgeEvidence,
    EdgeLifecycleV3,
    EstimateStatus,
    EventGroup,
    EventGroupStatus,
    EvidenceRef,
    HAEvent,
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
from wattmosaic_engine.inference.evidence import EvidenceInputs, score_candidate
from wattmosaic_engine.inference.orchestrator import infer_group
from wattmosaic_engine.runtime.interfaces import UnknownPrior

from tests.support.fakes import (
    FakeMapping,
    FakeModelSet,
    FakeResidual,
    FakeTopology,
    InMemoryHistory,
    InMemoryMatchStore,
    fake_operator,
)

T0 = datetime(2026, 12, 26, 16, 16, 49, 496567, tzinfo=UTC)
VT = VersionTriple(
    topology_version_id="topo-713",
    mapping_version_id="map-181",
    model_set_id="mset-e3b0c44298fc",
)

VANITY = "dev_auto_master_ensuite_bathroom_master_ensuite_bathroom_vanity_lights"
CLOSET = "dev_auto_master_bedroom_closet_master_bedroom_closet_main_lights"
TOILET = "dev_auto_basement_bathroom_basement_bathroom_toilet_pot_lights"
THEATER = "dev_auto_media_room_basement_theater_pot_lights"
STAIRS = "dev_auto_stairs_stairs_lower_pot_lights"
OFFICE = "dev_auto_office_office_pot_lights"
STRIP = "dev_auto_upstairs_hallway_upstairs_hallway_strip_light"
DOCK = "dev_auto_basement_laundry_basement_dock_mop_drying"

MAIN_L1 = "refoss_main_panel_l1"
MAIN_L2 = "refoss_main_panel_l2"
LIGHTS_CT1 = "refoss_main_panel_lights_ct1"
LIGHTS_CT2 = "refoss_main_panel_lights_ct2"
SUB_L1 = "refoss_sub_panel_l1"
SUB_L2 = "refoss_sub_panel_l2"
HRV = "refoss_sub_panel_upper_floor_hrv"
GARAGE_PLUG = "refoss_sub_panel_garage_plug"
FLOOR_PLUG = "refoss_sub_panel_main_floor_plug"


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


class _View:
    """Mapping view over recorded edges, ignoring retired/rejected lifecycles."""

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


def _topology() -> FakeTopology:
    return FakeTopology.from_tree(
        {
            MAIN_L1: {LIGHTS_CT1: {}},
            MAIN_L2: {},
            SUB_L1: {},
            SUB_L2: {},
            HRV: {},
            GARAGE_PLUG: {},
            FLOOR_PLUG: {},
        }
    )


def _operator(
    edges: list[MappingEdge],
    subjects: tuple[tuple[str, str], ...],
    readers: tuple[str, ...],
) -> Any:
    clear_operator_cache()
    return build_observation_operator(
        _topology(), _View(edges), None, readers, subjects, T0
    )


def _residual(scope: str = GARAGE_PLUG) -> FakeResidual:
    return FakeResidual(
        UnknownPrior(scope_reader_id=scope, mu_w=0.0, sigma_w=50.0, lambda_u=0.25)
    )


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


def _ha_sub(event: HAEvent, sub_id: str = "se-ha") -> SubEvent:
    return SubEvent(
        sub_event_id=sub_id,
        kind=SubEventKind.HA_STATE,
        ref=EvidenceRef(kind="ha_event", id=event.event_id),
        observed_at=event.observed_at,
        timestamp_uncertainty_s=0.0,
    )


def _delta(
    reader: str, delta_w: float | None, sigma_w: float | None = 1.0
) -> ReaderDelta:
    return ReaderDelta(
        reader_id=reader,
        delta_w=delta_w,
        sigma_w=sigma_w,
        completeness="complete" if delta_w is not None else "missing",
    )


def _group(
    group_id: str,
    deltas: list[ReaderDelta],
    sub_events: list[SubEvent],
    *,
    revision: int = 5,
    status: EventGroupStatus = EventGroupStatus.CONFIRMED,
) -> EventGroup:
    return EventGroup(
        group_id=group_id,
        revision=revision,
        status=status,
        opened_at=T0,
        closed_at=None,
        sub_events=sub_events,
        reader_deltas=deltas,
        versions=VT,
    )


def _infer(
    group: EventGroup,
    operator: Any,
    *,
    ha_events: dict[str, HAEvent] | None = None,
    ha_subjects: dict[str, tuple[tuple[str, str], ...]] | None = None,
    models: FakeModelSet | None = None,
) -> Any:
    return infer_group(
        group,
        operator,
        models or FakeModelSet.fixed({}),
        _residual(),
        InMemoryHistory(),
        InMemoryMatchStore(),
        VT,
        lambda: T0,
        ha_subjects=ha_subjects if ha_subjects is not None else {},
        ha_events=ha_events if ha_events is not None else {},
    )


def _estimate(result: Any, subject_id: str) -> Any:
    return next(
        (e for e in result.device_estimates if e.subject_id == subject_id), None
    )


# --------------------------------------------------------------------------- #
# I2 term B — unrelated reader negatives must not hard-reject a confirmed
# mapped light whose own reader agrees with the ON transition.
# --------------------------------------------------------------------------- #


def test_unrelated_negative_reader_does_not_reject_confirmed_mapped_light() -> None:
    reader_a = "refoss_main_panel_lights_ct1"
    reader_b = "refoss_sub_panel_upper_floor_hrv"
    lamp = ("device", VANITY)
    operator = fake_operator(
        FakeTopology.from_tree({reader_a: {}, reader_b: {}}),
        FakeMapping.from_pairs({lamp: reader_a}),
        [reader_a, reader_b],
        [lamp],
    )
    group = _group(
        "grp-vanity-term-b",
        [
            _delta(reader_a, 52.3625, 1.0),
            _delta(reader_b, -133.713, 1.0),
        ],
        [],
    )
    candidate = CandidateHypothesis(
        candidate_id="cand::vanity",
        subject_kind="device",
        subject_id=VANITY,
        sources=[CandidateSource.PRIOR_MAPPING, CandidateSource.HA_STATE],
        transition="on",
        evidence_terms={},
    )
    result = score_candidate(
        candidate,
        EvidenceInputs(group=group, operator=operator, models=FakeModelSet.fixed({})),
    )
    assert not result.rejected, (
        "an unrelated reader's negative delta hard-rejected the confirmed-mapped "
        f"light (reason={result.rejection_reason})"
    )
    assert result.terms["B"] > 0.0


def test_own_reader_negative_delta_still_hard_rejects_confirmed_light_on() -> None:
    lamp = ("device", VANITY)
    operator = fake_operator(
        FakeTopology.from_tree({LIGHTS_CT1: {}}),
        FakeMapping.from_pairs({lamp: LIGHTS_CT1}),
        [LIGHTS_CT1],
        [lamp],
    )
    group = _group(
        "grp-own-negative",
        [_delta(LIGHTS_CT1, -51.891, 1.0)],
        [],
    )
    candidate = CandidateHypothesis(
        candidate_id="cand::vanity",
        subject_kind="device",
        subject_id=VANITY,
        sources=[CandidateSource.PRIOR_MAPPING, CandidateSource.HA_STATE],
        transition="on",
        evidence_terms={},
    )
    result = score_candidate(
        candidate,
        EvidenceInputs(group=group, operator=operator, models=FakeModelSet.fixed({})),
    )
    assert result.rejected
    assert result.rejection_reason == "sign_disagreement_confirmed_consumer_on"


# --------------------------------------------------------------------------- #
# Live shape: vanity lights grp-3c60bc2e634a9afc rev5.
# --------------------------------------------------------------------------- #


def test_vanity_live_rev5_with_unrelated_negatives_gets_numeric_estimate() -> None:
    edges = [
        _edge(VANITY, LIGHTS_CT1, EdgeLifecycleV3.CONFIRMED),
        _edge(CLOSET, LIGHTS_CT1, EdgeLifecycleV3.CONFIRMED),
        _edge(
            TOILET,
            LIGHTS_CT1,
            EdgeLifecycleV3.CANDIDATE,
            declared_by="auto_placement",
            observability=Observability.INFERRED,
        ),
        _edge(
            THEATER,
            LIGHTS_CT1,
            EdgeLifecycleV3.CANDIDATE,
            declared_by="auto_placement",
            observability=Observability.INFERRED,
        ),
        _edge(
            STAIRS,
            LIGHTS_CT1,
            EdgeLifecycleV3.CANDIDATE,
            declared_by="auto_placement",
            observability=Observability.INFERRED,
        ),
    ]
    subjects = tuple(("device", s) for s in [VANITY, CLOSET, THEATER, STAIRS, TOILET])
    readers = (SUB_L1, MAIN_L2, MAIN_L1, LIGHTS_CT1, SUB_L2, HRV)
    operator = _operator(edges, subjects, readers)
    event = _ha("light.master_ensuite_bathroom_master_ensuite_bathroom_vanity_lights")
    group = _group(
        "grp-3c60bc2e634a9afc",
        [
            _delta(SUB_L1, -100.447, 1.0),
            _delta(MAIN_L2, -106.403, 1.0),
            _delta(MAIN_L1, 51.0775, 5.0),
            _delta(LIGHTS_CT1, 52.3625, 1.0),
            _delta(SUB_L2, -137.375, 1.0),
            _delta(HRV, -133.713, 1.0),
        ],
        [_ha_sub(event)],
    )
    result = _infer(
        group,
        operator,
        ha_events={event.event_id: event},
        ha_subjects={event.event_id: (("device", VANITY),)},
    )
    candidate = next((c for c in result.candidates if c.subject_id == VANITY), None)
    assert candidate is not None, (
        "the HA-linked confirmed-mapped vanity light vanished from candidates"
    )
    assert CandidateSource.HA_STATE in candidate.sources
    vanity = _estimate(result, VANITY)
    assert vanity is not None
    assert vanity.status == EstimateStatus.ESTIMATED
    assert vanity.point_w == pytest.approx(52.3625, abs=1.5)
    assert vanity.unavailable_reason is None


# --------------------------------------------------------------------------- #
# Live shape: closet lights grp-a85ec3da0623775c rev5.
# --------------------------------------------------------------------------- #


def test_closet_live_rev5_first_on_with_negative_own_ct_stays_unattributed() -> None:
    edges = [
        _edge(CLOSET, LIGHTS_CT1, EdgeLifecycleV3.CONFIRMED),
        _edge(VANITY, LIGHTS_CT1, EdgeLifecycleV3.CONFIRMED),
        _edge(
            TOILET,
            LIGHTS_CT1,
            EdgeLifecycleV3.CANDIDATE,
            declared_by="auto_placement",
            observability=Observability.INFERRED,
        ),
        _edge(
            THEATER,
            LIGHTS_CT1,
            EdgeLifecycleV3.CANDIDATE,
            declared_by="auto_placement",
            observability=Observability.INFERRED,
        ),
        _edge(
            STAIRS,
            LIGHTS_CT1,
            EdgeLifecycleV3.CANDIDATE,
            declared_by="auto_placement",
            observability=Observability.INFERRED,
        ),
    ]
    subjects = tuple(("device", s) for s in [VANITY, CLOSET, THEATER, STAIRS, TOILET])
    readers = (MAIN_L1, SUB_L1, MAIN_L2, LIGHTS_CT1)
    operator = _operator(edges, subjects, readers)
    on = _ha(
        "light.master_bedroom_closet_master_bedroom_closet_main_lights",
        to_state="on",
        at=T0,
    )
    off = _ha(
        "light.master_bedroom_closet_master_bedroom_closet_main_lights",
        to_state="off",
        at=T0 + timedelta(seconds=9.094841),
    )
    group = _group(
        "grp-a85ec3da0623775c",
        [
            _delta(MAIN_L1, None, None),
            _delta(SUB_L1, 72.905, 1.0),
            _delta(MAIN_L2, 98.65, 1.0),
            _delta(LIGHTS_CT1, -51.891, 1.0),
        ],
        [_ha_sub(on, "se-on"), _ha_sub(off, "se-off")],
    )
    result = _infer(
        group,
        operator,
        ha_events={on.event_id: on, off.event_id: off},
        ha_subjects={
            on.event_id: (("device", CLOSET),),
            off.event_id: (("device", CLOSET),),
        },
    )
    # The first transition is ON while the mapped CT itself is clearly
    # negative, so I2 step 4 still hard-rejects rather than fabricating watts.
    closet = _estimate(result, CLOSET)
    assert closet is None or closet.point_w is None
    assert not any(
        isinstance(e.point_w, (int, float)) and e.point_w <= 0.0
        for e in result.device_estimates
    )


# --------------------------------------------------------------------------- #
# Live shape: grp-62fc48ab23af2e3b retired office mapping + unrelated plug.
# --------------------------------------------------------------------------- #


def test_retired_mapping_office_pot_with_negative_plug_is_honest_unknown() -> None:
    operator = _operator([], (), (GARAGE_PLUG,))
    event = _ha("light.office_office_pot_lights")
    group = _group(
        "grp-62fc48ab23af2e3b",
        [_delta(GARAGE_PLUG, -2.282, 1.0)],
        [_ha_sub(event)],
        revision=2,
    )
    result = _infer(
        group,
        operator,
        ha_events={event.event_id: event},
        ha_subjects={event.event_id: (("device", OFFICE),)},
    )
    candidate = next((c for c in result.candidates if c.subject_id == OFFICE), None)
    assert candidate is not None
    assert [str(getattr(s, "value", s)) for s in candidate.sources] == ["ha_state"]
    assert candidate.transition == "on"
    assert _estimate(result, OFFICE) is None
    assert result.device_estimates == []
    assert not any(
        isinstance(e.point_w, (int, float)) for e in result.device_estimates
    )
    unknown = next(
        u for u in result.unknown_estimates if u.scope_reader_id == GARAGE_PLUG
    )
    assert unknown.delta_w == pytest.approx(-2.282, abs=0.01)
    assert unknown.point_w is None


# --------------------------------------------------------------------------- #
# Live shape: grp-8531f4bf256e22db hallway strip with only unlinked TV event.
# --------------------------------------------------------------------------- #


def test_unlinked_tv_event_and_mapping_only_group_gets_no_watts() -> None:
    edges = [
        _edge(STRIP, LIGHTS_CT2, EdgeLifecycleV3.CONFIRMED),
        _edge(
            DOCK,
            FLOOR_PLUG,
            EdgeLifecycleV3.CANDIDATE,
            declared_by="auto_placement",
            observability=Observability.INFERRED,
        ),
    ]
    subjects = (("device", DOCK), ("device", STRIP))
    operator = _operator(edges, subjects, (LIGHTS_CT2, FLOOR_PLUG))
    tv = _ha("media_player.media_room_tv", to_state="off", linked=False)
    group = _group(
        "grp-8531f4bf256e22db",
        [_delta(LIGHTS_CT2, None, None), _delta(FLOOR_PLUG, None, None)],
        [_ha_sub(tv)],
        revision=6,
        status=EventGroupStatus.UNRESOLVED,
    )
    result = _infer(
        group,
        operator,
        ha_events={tv.event_id: tv},
        ha_subjects={tv.event_id: ()},
    )
    # Mapping-only candidates stay visible (HB §7.1) but never get watts.
    candidate_ids = {c.subject_id for c in result.candidates}
    assert STRIP in candidate_ids
    assert DOCK in candidate_ids
    for estimate in result.device_estimates:
        assert estimate.point_w is None
    dock = _estimate(result, DOCK)
    assert dock is not None
    assert dock.status == EstimateStatus.UNKNOWN
    assert dock.unavailable_reason == "shared_ct_mapping_unconfirmed"
    assert all(u.point_w is None and u.delta_w is None for u in result.unknown_estimates)
    assert all(value is None for value in result.residual_w_by_reader.values())


# --------------------------------------------------------------------------- #
# Absent delta/sigma never manufactures a number.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "delta",
    [
        _delta(LIGHTS_CT1, None, 1.0),
        _delta(LIGHTS_CT1, 52.3625, None),
    ],
    ids=["missing-delta", "missing-sigma"],
)
def test_missing_delta_or_sigma_never_manufactures_a_numeric_estimate(
    delta: ReaderDelta,
) -> None:
    edges = [_edge(VANITY, LIGHTS_CT1, EdgeLifecycleV3.CONFIRMED)]
    operator = _operator(edges, (("device", VANITY),), (LIGHTS_CT1,))
    event = _ha("light.master_ensuite_bathroom_master_ensuite_bathroom_vanity_lights")
    group = _group("grp-missing", [delta], [_ha_sub(event)])
    result = _infer(
        group,
        operator,
        ha_events={event.event_id: event},
        ha_subjects={event.event_id: (("device", VANITY),)},
    )
    vanity = _estimate(result, VANITY)
    assert vanity is None or (
        vanity.point_w is None and vanity.status == EstimateStatus.UNKNOWN
    )
    assert not any(
        isinstance(e.point_w, (int, float)) and e.point_w == 0.0
        for e in result.device_estimates
    )


# --------------------------------------------------------------------------- #
# Genuine single confirmed light on its own CT still yields numeric watts.
# --------------------------------------------------------------------------- #


def test_genuine_single_confirmed_light_toggle_yields_numeric_estimate() -> None:
    edges = [
        _edge(VANITY, LIGHTS_CT1, EdgeLifecycleV3.CONFIRMED),
        _edge(CLOSET, LIGHTS_CT1, EdgeLifecycleV3.CONFIRMED),
    ]
    operator = _operator(
        edges,
        (("device", VANITY), ("device", CLOSET)),
        (LIGHTS_CT1,),
    )
    event = _ha("light.master_ensuite_bathroom_master_ensuite_bathroom_vanity_lights")
    group = _group("grp-single", [_delta(LIGHTS_CT1, 52.3625, 1.0)], [_ha_sub(event)])
    result = _infer(
        group,
        operator,
        ha_events={event.event_id: event},
        ha_subjects={event.event_id: (("device", VANITY),)},
    )
    vanity = _estimate(result, VANITY)
    assert vanity is not None
    assert vanity.status == EstimateStatus.ESTIMATED
    assert vanity.point_w == pytest.approx(52.3625, abs=1.0)
    # The untouched closet mapping-only device stays gated out (Item 63).
    closet = _estimate(result, CLOSET)
    assert closet is None or closet.point_w is None


def test_untouched_mapping_only_shared_ct_device_still_gets_no_watts() -> None:
    edges = [
        _edge(VANITY, LIGHTS_CT1, EdgeLifecycleV3.CONFIRMED),
        _edge(CLOSET, LIGHTS_CT1, EdgeLifecycleV3.CONFIRMED),
    ]
    operator = _operator(
        edges,
        (("device", VANITY), ("device", CLOSET)),
        (LIGHTS_CT1,),
    )
    group = _group(
        "grp-untouched",
        [_delta(LIGHTS_CT1, 45.0, 1.0)],
        [
            SubEvent(
                sub_event_id="se-reader",
                kind=SubEventKind.READER_STEP,
                ref=EvidenceRef(kind="event_evidence", id="evd-1"),
                observed_at=T0,
                timestamp_uncertainty_s=0.0,
            )
        ],
    )
    result = _infer(group, operator)
    assert not any(
        isinstance(e.point_w, (int, float)) for e in result.device_estimates
    )
    assert all(value is None for value in result.residual_w_by_reader.values())

"""Item 63: untouched devices never receive invented watts on a shared CT.

Owner light-off run 2026-12-25 04:27Z (sanitised fixture only, no raw data):
the upstairs hallway strip is never toggled by the owner (it is absent from
all 16 HA light events and has no HA link change in the run), but its
confirmed DIRECT mapping edge shares ``refoss_main_panel_lights_ct2`` with a
candidate-mapped device and a real -516.244 W / -708.1935 W CT step.

The untouched strip was published with numeric ``joint_delta`` watts
(``-516.244``, ``-708.1935``) and, worse, ``0.0 W`` on zero/shifted groups,
because mapping-only / topology-visible candidates entered the joint solve
without any genuine evidence for this event.

No-fabricated-zero rule: a device with no genuine evidence for the event
(a non-mapping candidate source or model support) receives no numeric
estimate at all, not even ``0.0 W``; absent is ``None`` (HB §18).  A zero
estimate is only legitimate when it is genuinely measured/estimated from
evidence, never as a filler for an untouched device.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from wattmosaic_engine.contracts import (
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
from wattmosaic_engine.inference.orchestrator import infer_group
from wattmosaic_engine.runtime.interfaces import UnknownPrior

from tests.support.fakes import (
    FakeModelSet,
    FakeResidual,
    FakeTopology,
    InMemoryHistory,
    InMemoryMatchStore,
)

T0 = datetime(2026, 12, 25, 4, 27, 0, 115456, tzinfo=UTC)
VT = VersionTriple(
    topology_version_id="topo-332",
    mapping_version_id="map-92",
    model_set_id="mset-e3b0c44298fc",
)
STRIP = "dev_auto_upstairs_hallway_upstairs_hallway_strip_light"
DOCK = "dev_auto_basement_laundry_basement_dock_mop_drying"
LIGHTS_CT2 = "refoss_main_panel_lights_ct2"
MAIN_L2 = "refoss_main_panel_l2"
FLOOR_PLUG = "refoss_sub_panel_main_floor_plug"
READERS = (MAIN_L2, LIGHTS_CT2, FLOOR_PLUG)


def _fixture() -> dict[str, Any]:
    path = (
        Path(__file__).resolve().parents[1]
        / "fixtures"
        / "owner_light_off_2026_12_25"
        / "owner_light_off.json"
    )
    return json.loads(path.read_text())


def _fixture_edges() -> list[MappingEdge]:
    data = _fixture()
    edges: list[MappingEdge] = []
    for raw in data["mapping_edges"]:
        valid_until = raw.get("valid_until")
        edges.append(
            MappingEdge(
                mapping_edge_id=raw["mapping_edge_id"],
                subject_kind=raw["subject_kind"],
                subject_id=raw["subject_id"],
                endpoint_id=raw["endpoint_id"],
                observability=Observability(raw["observability"]),
                lifecycle=EdgeLifecycleV3(raw["lifecycle"]),
                declared_by=raw["declared_by"],
                evidence=EdgeEvidence(),
                valid_from=datetime.fromisoformat(raw["valid_from"]),
                valid_until=datetime.fromisoformat(valid_until) if valid_until else None,
            )
        )
    return edges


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
        valid_from=T0,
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
            MAIN_L2: {LIGHTS_CT2: {}},
            FLOOR_PLUG: {},
        }
    )


def _operator(
    edges: list[MappingEdge],
    *,
    subjects: tuple[tuple[str, str], ...] = (("device", DOCK), ("device", STRIP)),
    readers: tuple[str, ...] = READERS,
) -> Any:
    clear_operator_cache()
    return build_observation_operator(
        _topology(), _View(edges), None, readers, subjects, T0
    )


def _owner_operator() -> Any:
    return _operator(_fixture_edges())


def _owner_group(delta_w: float | None) -> EventGroup:
    deltas = [
        ReaderDelta(
            reader_id=FLOOR_PLUG,
            delta_w=None,
            sigma_w=None,
            completeness="missing",
        )
    ]
    if delta_w is None:
        deltas.append(
            ReaderDelta(
                reader_id=LIGHTS_CT2,
                delta_w=None,
                sigma_w=None,
                completeness="missing",
            )
        )
    else:
        deltas.append(
            ReaderDelta(
                reader_id=LIGHTS_CT2,
                delta_w=delta_w,
                sigma_w=1.0,
                completeness="complete",
                evidence_ref=EvidenceRef(kind="observation", id=LIGHTS_CT2),
            )
        )
    sub_events = [
        SubEvent(
            sub_event_id="se-floor-plug",
            kind=SubEventKind.READER_STEP,
            ref=EvidenceRef(
                kind="event_evidence",
                id="evd-mev-1d9ff85cb882c1f3-20261225T042451599014Z",
            ),
            observed_at=datetime(2026, 12, 25, 4, 25, 20, 293958, tzinfo=UTC),
            timestamp_uncertainty_s=62.205857,
        ),
        SubEvent(
            sub_event_id="se-lights-ct2",
            kind=SubEventKind.READER_STEP,
            ref=EvidenceRef(
                kind="event_evidence",
                id="evd-mev-84c72c06b4e48a7f-20261225T042622469660Z",
            ),
            observed_at=datetime(2026, 12, 25, 4, 26, 50, 308120, tzinfo=UTC),
            timestamp_uncertainty_s=63.093009,
        ),
    ]
    return EventGroup(
        group_id="grp-94815bbdf1f3b99d",
        revision=11,
        status=EventGroupStatus.PROVISIONAL,
        opened_at=T0,
        closed_at=None,
        sub_events=sub_events,
        reader_deltas=deltas,
        versions=VT,
    )


def _residual() -> FakeResidual:
    return FakeResidual(
        UnknownPrior(
            scope_reader_id=LIGHTS_CT2, mu_w=0.0, sigma_w=50.0, lambda_u=0.25
        )
    )


def _infer(
    group: EventGroup,
    operator: Any,
    models: FakeModelSet | None = None,
    *,
    ha_subjects: dict[str, tuple[tuple[str, str], ...]] | None = None,
    ha_events: dict[str, HAEvent] | None = None,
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
        ha_subjects={} if ha_subjects is None else ha_subjects,
        ha_events={} if ha_events is None else ha_events,
    )


def _estimate(result: Any, subject_id: str) -> Any:
    return next(
        (e for e in result.device_estimates if e.subject_id == subject_id), None
    )


def _ha(entity: str, *, to_state: str = "on") -> HAEvent:
    return HAEvent.make(
        entity_id=entity,
        observed_at=T0,
        received_at=T0,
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


# --------------------------------------------------------------------------- #
# Owner replay: the untouched strip never gets a numeric (or 0.0) estimate.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("delta_w", [-516.244, -708.1935, 0.0])
def test_untouched_owner_strip_gets_no_numeric_or_zero_estimate(
    delta_w: float,
) -> None:
    """Exact owner rev11 shape: strip mapped, dock candidate, CT step numeric."""
    result = _infer(_owner_group(delta_w), _owner_operator())

    strip = _estimate(result, STRIP)
    if strip is not None:
        assert strip.point_w is None
        assert strip.status == EstimateStatus.UNKNOWN
        assert not (
            isinstance(strip.point_w, (int, float)) and strip.point_w <= 0.0
        )

    # No device at all may publish a fabricated zero/negative wattage here.
    for estimate in result.device_estimates:
        assert estimate.point_w is None or estimate.point_w > 0.0

    # The unconfirmed dock mop keeps its item-30 honest UNKNOWN reason.
    dock = _estimate(result, DOCK)
    assert dock is not None
    assert dock.point_w is None
    assert dock.status == EstimateStatus.UNKNOWN
    assert dock.unavailable_reason == "shared_ct_mapping_unconfirmed"

    # No unknown split or residual is invented for the gated-out candidates.
    assert all(
        u.delta_w is None and u.point_w is None for u in result.unknown_estimates
    )
    assert all(value is None for value in result.residual_w_by_reader.values())

    # HB §7.1: candidates stay visible even when they are not attributed.
    candidate_ids = {c.subject_id for c in result.candidates}
    assert STRIP in candidate_ids
    assert DOCK in candidate_ids


def test_owner_strip_only_operator_gets_no_estimate_without_genuine_evidence() -> None:
    """A confirmed mapping alone does not make an untouched device attributable."""
    operator = _operator(
        _fixture_edges(), subjects=(("device", STRIP),)
    )
    result = _infer(_owner_group(-516.244), operator)
    strip = _estimate(result, STRIP)
    assert strip is None or (
        strip.point_w is None and strip.status == EstimateStatus.UNKNOWN
    )
    assert not any(
        isinstance(e.point_w, (int, float)) and e.point_w <= 0.0
        for e in result.device_estimates
    )
    assert all(u.delta_w is None for u in result.unknown_estimates)


# --------------------------------------------------------------------------- #
# Linked + toggled device on the same CT: honest number or honest unknown.
# --------------------------------------------------------------------------- #


def test_linked_toggled_device_on_shared_ct_gets_honest_estimate() -> None:
    event = _ha("light.upstairs_hallway_upstairs_hallway_strip_light")
    operator = _operator(_fixture_edges(), subjects=(("device", STRIP),))
    group = _owner_group(45.0).model_copy(update={"sub_events": [_ha_sub(event)]})
    result = _infer(
        group,
        operator,
        ha_subjects={event.event_id: (("device", STRIP),)},
        ha_events={event.event_id: event},
    )
    strip = _estimate(result, STRIP)
    assert strip is not None
    if strip.point_w is not None:
        assert strip.point_w == pytest.approx(45.0, abs=5.0)
        assert strip.status == EstimateStatus.ESTIMATED
    else:
        assert strip.status == EstimateStatus.UNKNOWN
        assert (
            "insufficient_evidence" in str(strip.identifiability)
            or strip.unavailable_reason is not None
        )


def test_linked_toggled_unconfirmed_mapping_resolves_clean_single_light() -> None:
    edges = [
        _edge(
            STRIP,
            LIGHTS_CT2,
            EdgeLifecycleV3.CANDIDATE,
            declared_by="auto_placement",
            observability=Observability.INFERRED,
        )
    ]
    event = _ha("light.upstairs_hallway_upstairs_hallway_strip_light")
    group = _owner_group(45.0).model_copy(update={"sub_events": [_ha_sub(event)]})
    result = _infer(
        group,
        _operator(edges, subjects=(("device", STRIP),)),
        ha_subjects={event.event_id: (("device", STRIP),)},
        ha_events={event.event_id: event},
    )
    # dev.35: one clean light toggle on its candidate-mapped CT resolves.
    strip = _estimate(result, STRIP)
    assert strip is not None
    assert strip.point_w == pytest.approx(45.0, abs=1e-6)
    assert strip.status == EstimateStatus.ESTIMATED
    assert strip.source_reader_ids == [LIGHTS_CT2]
    assert strip.unavailable_reason is None


# --------------------------------------------------------------------------- #
# Absent mapping edge and retired edge: no attribution, not a candidate.
# --------------------------------------------------------------------------- #


def test_absent_mapping_edge_never_attributes_the_device() -> None:
    operator = _operator([], subjects=(("device", STRIP),))
    result = _infer(_owner_group(-516.244), operator)
    assert _estimate(result, STRIP) is None
    assert not any(
        isinstance(e.point_w, (int, float)) for e in result.device_estimates
    )


def test_retired_mapping_edge_is_not_an_attributable_candidate() -> None:
    edges = [
        _edge(
            STRIP,
            LIGHTS_CT2,
            EdgeLifecycleV3.RETIRED,
            declared_by="auto_placement",
            observability=Observability.INFERRED,
        )
    ]
    operator = _operator(edges, subjects=(("device", STRIP),))
    result = _infer(_owner_group(-516.244), operator)
    assert _estimate(result, STRIP) is None
    assert all(c.subject_id != STRIP for c in result.candidates)


# --------------------------------------------------------------------------- #
# Unknown-scope-only group still solves the unknown load.
# --------------------------------------------------------------------------- #


def test_unknown_scope_only_group_still_solves_unknown_load() -> None:
    operator = _operator([], subjects=())
    group = EventGroup(
        group_id="grp-unknown-only",
        revision=1,
        status=EventGroupStatus.CONFIRMED,
        opened_at=T0,
        closed_at=T0,
        sub_events=[
            SubEvent(
                sub_event_id="se-reader",
                kind=SubEventKind.READER_STEP,
                ref=EvidenceRef(kind="event_evidence", id="evd-unknown"),
                observed_at=T0,
                timestamp_uncertainty_s=0.0,
            )
        ],
        reader_deltas=[
            ReaderDelta(
                reader_id=LIGHTS_CT2,
                delta_w=45.0,
                sigma_w=1.0,
                completeness="complete",
                evidence_ref=EvidenceRef(kind="observation", id=LIGHTS_CT2),
            )
        ],
        versions=VT,
    )
    result = _infer(group, operator)
    assert result.device_estimates == []
    unknown = next(
        u for u in result.unknown_estimates if u.scope_reader_id == LIGHTS_CT2
    )
    assert unknown.delta_w is not None
    assert unknown.delta_w == pytest.approx(45.0, abs=0.5)

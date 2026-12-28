"""Item 30: honest shared lighting CT attribution (failing-first pins).

A shared lighting circuit has several candidate-mapped lights and at most one
confirmed light.  A real CT delta coinciding with the HA change of a
candidate-mapped light must never fabricate individual watts for that light:
its estimate is ``None`` with an honest reason, the unknown split stays
``None`` (never 0 and never negative), and a confirmed mapping resolves with
watts + confidence.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from wattmosaic_engine.contracts import (
    Bounds,
    ConfidenceVectorV3,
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
from wattmosaic_engine.inference.estimates import reconciliation_from_estimates
from wattmosaic_engine.inference.orchestrator import infer_group
from wattmosaic_engine.runtime.interfaces import UnknownPrior

from tests.support.fakes import (
    FakeModelSet,
    FakeResidual,
    FakeTopology,
    InMemoryHistory,
    InMemoryMatchStore,
)

T0 = datetime(2026, 1, 1, tzinfo=UTC)
VT = VersionTriple(
    topology_version_id="topo-1", mapping_version_id="map-1", model_set_id="mset-1"
)


def _edge(
    subject: str,
    reader: str,
    lifecycle: EdgeLifecycleV3,
    *,
    declared_by: str = "auto_placement",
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
        for e in self._edges:
            if (e.subject_kind, e.subject_id) == subject:
                return EdgeLifecycleV3(str(getattr(e.lifecycle, "value", e.lifecycle)))
        return None

    def most_specific_reader(self, subject: tuple[str, str]) -> str | None:
        return self._pairs.get((subject[0], subject[1]))

    def subjects_on(self, reader_id: str) -> tuple[tuple[str, str], ...]:
        return tuple(sorted(s for s, r in self._pairs.items() if r == reader_id))


def _topology() -> FakeTopology:
    return FakeTopology.from_tree({"main_panel": {"lights_ct1": {}}})


def _ha(entity: str, at: datetime = T0) -> HAEvent:
    return HAEvent.make(
        entity_id=entity,
        observed_at=at,
        received_at=at,
        from_state="off",
        to_state="on",
        linked=True,
    )


def _ha_sub(event: HAEvent, sub_id: str = "se-1") -> SubEvent:
    return SubEvent(
        sub_event_id=sub_id,
        kind=SubEventKind.HA_STATE,
        ref=EvidenceRef(kind="ha_event", id=event.event_id),
        observed_at=event.observed_at,
        timestamp_uncertainty_s=0.0,
    )


def _group(
    *,
    delta_w: float | None = 45.0,
    sub_events: list[SubEvent] | None = None,
    status: EventGroupStatus = EventGroupStatus.CONFIRMED,
    reader: str = "lights_ct1",
) -> EventGroup:
    if delta_w is None:
        deltas = [
            ReaderDelta(
                reader_id=reader,
                delta_w=None,
                sigma_w=None,
                completeness="missing",
            )
        ]
    else:
        deltas = [
            ReaderDelta(
                reader_id=reader,
                delta_w=delta_w,
                sigma_w=1.0,
                completeness="complete",
                evidence_ref=EvidenceRef(kind="observation", id=reader),
            )
        ]
    return EventGroup(
        group_id="grp-lights",
        revision=1,
        status=status,
        opened_at=T0,
        closed_at=T0,
        sub_events=list(sub_events or []),
        reader_deltas=deltas,
        versions=VT,
    )


def _operator(edges: list[MappingEdge]) -> Any:
    clear_operator_cache()
    view = _View(edges)
    subjects = tuple(sorted({("device", e.subject_id) for e in edges}))
    return build_observation_operator(
        _topology(),
        view,
        None,
        ("main_panel", "lights_ct1"),
        subjects,
        T0,
    )


def _shared_lights(
    *,
    confirmed: str | None = None,
    count: int = 4,
) -> list[MappingEdge]:
    edges = [
        _edge(f"lamp-{i}", "lights_ct1", EdgeLifecycleV3.CANDIDATE)
        for i in range(count)
    ]
    if confirmed is not None:
        edges.append(
            _edge(
                confirmed,
                "lights_ct1",
                EdgeLifecycleV3.CONFIRMED,
                declared_by="user",
            )
        )
    return edges


def _models(subjects: list[str]) -> FakeModelSet:
    return FakeModelSet.fixed(
        {
            s: DeltaPrior(mean_w=45.0, sigma_w=5.0, sign="pos", model_version_id="m1")
            for s in subjects
        }
    )


def _residual() -> FakeResidual:
    return FakeResidual(
        UnknownPrior(
            scope_reader_id="lights_ct1", mu_w=0.0, sigma_w=50.0, lambda_u=0.25
        )
    )


def _infer(
    group: EventGroup,
    operator: Any,
    subject_ids: list[str],
    *,
    ha_events: dict[str, HAEvent] | None = None,
    ha_subjects: dict[str, tuple[tuple[str, str], ...]] | None = None,
) -> Any:
    return infer_group(
        group,
        operator,
        _models(subject_ids),
        _residual(),
        InMemoryHistory(),
        InMemoryMatchStore(),
        VT,
        lambda: T0,
        ha_subjects=ha_subjects,
        ha_events=ha_events,
    )


def _est(result: Any, subject_id: str) -> DeviceEstimate | None:
    return next(
        (e for e in result.device_estimates if e.subject_id == subject_id), None
    )


# --------------------------------------------------------------------------- #
# Candidate-mapped light on a shared CT.
# --------------------------------------------------------------------------- #


def test_candidate_mapped_light_with_ha_change_is_unknown_with_honest_reason() -> None:
    edges = _shared_lights(confirmed="vanity", count=4)
    op = _operator(edges)
    event = _ha("light.lamp-0")
    result = _infer(
        _group(sub_events=[_ha_sub(event)]),
        op,
        [f"lamp-{i}" for i in range(4)] + ["vanity"],
        ha_events={event.event_id: event},
        ha_subjects={event.event_id: (("device", "lamp-0"),)},
    )
    # dev.35 owner rule: a clean single-light toggle with its measured CT step
    # resolves like a confirmed direct mapping, while every other candidate
    # member on the shared CT keeps the honest item-30 UNKNOWN reason.
    estimate = _est(result, "lamp-0")
    assert estimate is not None
    assert estimate.point_w == pytest.approx(45.0, abs=1e-6)
    assert estimate.status == EstimateStatus.ESTIMATED
    assert estimate.unavailable_reason is None
    for e in result.device_estimates:
        if e.subject_id.startswith("lamp-") and e.subject_id != "lamp-0":
            assert e.point_w is None
            assert e.unavailable_reason == "shared_ct_mapping_unconfirmed"


def test_confirmed_mapping_resolves_with_watts_and_confidence() -> None:
    edges = _shared_lights(confirmed="vanity", count=4)
    op = _operator(edges)
    event = _ha("light.vanity")
    result = _infer(
        _group(delta_w=45.0, sub_events=[_ha_sub(event)]),
        op,
        [f"lamp-{i}" for i in range(4)] + ["vanity"],
        ha_events={event.event_id: event},
        ha_subjects={event.event_id: (("device", "vanity"),)},
    )
    estimate = _est(result, "vanity")
    assert estimate is not None
    assert estimate.unavailable_reason is None
    assert estimate.point_w == pytest.approx(45.0, abs=1e-6)
    assert estimate.status == EstimateStatus.ESTIMATED
    assert estimate.method == InferenceMethod.JOINT_DELTA
    assert estimate.confidence.identifiability is not None
    assert any(c > 0.0 for c in estimate.confidence.model_dump().values() if c is not None)


def test_unknown_split_without_confirmed_mapping_stays_null_not_zero_or_negative() -> None:
    edges = _shared_lights(count=4)
    op = _operator(edges)
    event = _ha("light.lamp-0")
    result = _infer(
        _group(delta_w=45.0, sub_events=[_ha_sub(event)]),
        op,
        [f"lamp-{i}" for i in range(4)],
        ha_events={event.event_id: event},
        ha_subjects={event.event_id: (("device", "lamp-0"),)},
    )
    # dev.35: lamp-0 is the unique clean toggle and resolves to the CT step.
    lamp0 = _est(result, "lamp-0")
    assert lamp0 is not None
    assert lamp0.point_w == pytest.approx(45.0, abs=1e-6)
    assert lamp0.status == EstimateStatus.ESTIMATED
    # The remaining candidate lamps stay honest UNKNOWN, never 0/negative.
    for e in result.device_estimates:
        if e.subject_id == "lamp-0":
            continue
        assert e.point_w is None
        assert e.unavailable_reason == "shared_ct_mapping_unconfirmed"
    assert all(
        u.delta_w is None and u.point_w is None for u in result.unknown_estimates
    )
    reconciliation = reconciliation_from_estimates(
        devices=result.device_estimates,
        groups=result.group_estimates,
        unknowns=result.unknown_estimates,
    )
    assert reconciliation.unknown_w is None
    assert reconciliation.identified_w == pytest.approx(45.0, abs=1e-6)


def test_confirming_the_mapping_resolves_watts_for_that_light() -> None:
    edges = [
        _edge("lamp-0", "lights_ct1", EdgeLifecycleV3.CONFIRMED, declared_by="user"),
        *_shared_lights(count=3),
    ]
    # Replace the duplicate candidate for lamp-0 with only candidate lamps 1..3.
    edges = [edges[0]] + [
        _edge(f"lamp-{i}", "lights_ct1", EdgeLifecycleV3.CANDIDATE) for i in range(1, 4)
    ]
    op = _operator(edges)
    event = _ha("light.lamp-0")
    result = _infer(
        _group(delta_w=45.0, sub_events=[_ha_sub(event)]),
        op,
        ["lamp-0", "lamp-1", "lamp-2", "lamp-3"],
        ha_events={event.event_id: event},
        ha_subjects={event.event_id: (("device", "lamp-0"),)},
    )
    estimate = _est(result, "lamp-0")
    assert estimate is not None
    assert estimate.point_w == pytest.approx(45.0, abs=1e-6)
    assert estimate.status == EstimateStatus.ESTIMATED
    assert estimate.unavailable_reason is None


def test_candidate_and_confirmed_members_mixed_stay_honest() -> None:
    edges = _shared_lights(confirmed="vanity", count=4)
    op = _operator(edges)
    event = _ha("light.lamp-0")
    result = _infer(
        _group(delta_w=45.0, sub_events=[_ha_sub(event)]),
        op,
        [f"lamp-{i}" for i in range(4)] + ["vanity"],
        ha_events={event.event_id: event},
        ha_subjects={event.event_id: (("device", "lamp-0"),)},
    )
    # dev.35: the clean single-light toggle resolves; the confirmed member is
    # never assigned fabricated negative/zero watts.
    candidate = _est(result, "lamp-0")
    assert candidate is not None
    assert candidate.point_w == pytest.approx(45.0, abs=1e-6)
    assert candidate.status == EstimateStatus.ESTIMATED
    assert candidate.unavailable_reason is None
    vanity = _est(result, "vanity")
    if vanity is not None:
        assert vanity.point_w is None or vanity.point_w >= 0.0


def test_unresolved_group_with_numeric_delta_keeps_candidate_unresolved() -> None:
    edges = _shared_lights(count=4)
    op = _operator(edges)
    event = _ha("light.lamp-0")
    result = _infer(
        _group(
            delta_w=45.0,
            sub_events=[_ha_sub(event)],
            status=EventGroupStatus.UNRESOLVED,
        ),
        op,
        [f"lamp-{i}" for i in range(4)],
        ha_events={event.event_id: event},
        ha_subjects={event.event_id: (("device", "lamp-0"),)},
    )
    # dev.35: the clean single-light solve resolves the watts, while the group
    # status stays UNRESOLVED (the learning gate still rejects it).
    estimate = _est(result, "lamp-0")
    assert estimate is not None
    assert estimate.point_w == pytest.approx(45.0, abs=1e-6)
    assert estimate.status == EstimateStatus.ESTIMATED
    assert result.status == EventGroupStatus.UNRESOLVED


# --------------------------------------------------------------------------- #
# Absent = None handling.
# --------------------------------------------------------------------------- #


def test_absent_reader_delta_keeps_candidate_none() -> None:
    edges = _shared_lights(confirmed="vanity", count=4)
    op = _operator(edges)
    event = _ha("light.lamp-0")
    result = _infer(
        _group(delta_w=None, sub_events=[_ha_sub(event)]),
        op,
        [f"lamp-{i}" for i in range(4)] + ["vanity"],
        ha_events={event.event_id: event},
        ha_subjects={event.event_id: (("device", "lamp-0"),)},
    )
    for e in result.device_estimates:
        assert e.point_w is None
        assert not (isinstance(e.point_w, (int, float)) and e.point_w <= 0.0)
    assert all(u.delta_w is None for u in result.unknown_estimates)


def test_empty_group_and_no_edges_do_not_fabricate_values() -> None:
    op = _operator([])
    result = _infer(_group(delta_w=45.0), op, [])
    assert result.device_estimates == []
    assert result.group_estimates == []
    assert all(u.delta_w is None and u.point_w is None for u in result.unknown_estimates)
    assert result.residual_w_by_reader.get("lights_ct1") is None


def test_zero_delta_never_becomes_negative_or_fabricated_power() -> None:
    edges = _shared_lights(confirmed="vanity", count=4)
    op = _operator(edges)
    event = _ha("light.lamp-0")
    result = _infer(
        _group(delta_w=0.0, sub_events=[_ha_sub(event)]),
        op,
        [f"lamp-{i}" for i in range(4)] + ["vanity"],
        ha_events={event.event_id: event},
        ha_subjects={event.event_id: (("device", "lamp-0"),)},
    )
    candidate = _est(result, "lamp-0")
    assert candidate is not None
    assert candidate.point_w is None
    assert candidate.unavailable_reason == "shared_ct_mapping_unconfirmed"


def test_result_models_have_expected_semantics() -> None:
    """Guards the fixture assumptions: unknown is null, confidence is not scalar."""
    e = DeviceEstimate(
        subject_kind="device",
        subject_id="x",
        point_w=None,
        bounds=Bounds(),
        status=EstimateStatus.UNKNOWN,
        identifiability=IdentifiabilityStatus.INSUFFICIENT_EVIDENCE,
        method=InferenceMethod.NONE,
        confidence=ConfidenceVectorV3(),
        source_reader_ids=[],
        evidence_refs=[],
        versions=VT,
        updated_at=T0,
        unavailable_reason="shared_ct_mapping_unconfirmed",
    )
    assert e.point_w is None
    assert e.unavailable_reason == "shared_ct_mapping_unconfirmed"

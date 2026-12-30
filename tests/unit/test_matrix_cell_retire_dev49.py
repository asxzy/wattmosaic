"""dev.49 item 1: ``MatrixUpdater.apply`` only retires cells in its update scope.

Live dev.48: a group-scoped update on one reader (e.g. a lights event on
``lights_ct3``) retired a stored cell whose reader was not a row of the
group's observation operator (the humidifier cell on
``refoss_sub_panel_main_floor_humidifier`` disappeared from ``/matrix``).  A
cell may only be retired when its reader is a row of this update's operator
and the current projection no longer produces it; genuine mapping lifecycle
retirement (retired/rejected edge) keeps working.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import numpy as np
from wattmosaic_engine.contracts import (
    Bounds,
    CandidateHypothesis,
    CandidateSource,
    ConfidenceVectorV3,
    DeviceEstimate,
    DeviceGroupEstimate,
    EdgeLifecycleV3,
    EstimateStatus,
    EventGroupStatus,
    IdentifiabilityStatus,
    InferenceMethod,
    JointInferenceResult,
    MappingStatus,
    Observability,
    VersionTriple,
)
from wattmosaic_engine.mapping import MatrixStore, MatrixUpdater
from wattmosaic_engine.mapping.service import StoreCellSource

from tests.support.fakes import FakeMapping, FakeTopology, fake_operator
from tests.unit.test_mapping_projection_lifecycle import (
    T0,
    _edge,
    _estimate,
    _operator,
    _result,
)

VT = VersionTriple(
    topology_version_id="topo-1", mapping_version_id="map-1", model_set_id="mset-1"
)
HUMIDIFIER = "dev_humidifier"
HUMIDIFIER_READER = "main_floor_humidifier"
LIGHTS_READER = "lights_ct3"
LIGHTS_DEVICE = "master_bedroom_lights"


def _estimate_on(
    subject_id: str, reader: str, point_w: float | None = 45.0
) -> DeviceEstimate:
    return DeviceEstimate(
        subject_kind="device",
        subject_id=subject_id,
        point_w=point_w,
        bounds=Bounds(lower_w=None if point_w is None else 0.0, upper_w=None),
        status=EstimateStatus.ESTIMATED if point_w is not None else EstimateStatus.UNKNOWN,
        identifiability=(
            IdentifiabilityStatus.IDENTIFIABLE
            if point_w is not None
            else IdentifiabilityStatus.INSUFFICIENT_EVIDENCE
        ),
        method=InferenceMethod.JOINT_DELTA if point_w is not None else InferenceMethod.NONE,
        confidence=ConfidenceVectorV3(),
        source_reader_ids=[reader],
        evidence_refs=[],
        versions=VT,
        updated_at=T0,
    )


def _candidate(
    subject_id: str, *sources: CandidateSource, kind: str = "device"
) -> CandidateHypothesis:
    return CandidateHypothesis(
        candidate_id=f"cand-{subject_id}",
        subject_kind=kind,
        subject_id=subject_id,
        sources=list(sources),
        evidence_terms={},
    )


def _result_with(
    *,
    estimates: list[DeviceEstimate] | None = None,
    candidates: list[CandidateHypothesis] | None = None,
    groups: list[DeviceGroupEstimate] | None = None,
    at: datetime = T0,
) -> JointInferenceResult:
    return JointInferenceResult(
        result_id="res-dev49",
        status=EventGroupStatus.CONFIRMED,
        device_estimates=estimates or [],
        group_estimates=groups or [],
        unknown_estimates=[],
        candidates=candidates or [],
        matches={},
        residual_w_by_reader={},
        versions=VT,
        computed_at=at,
    )


def _operator_for(
    pairs: dict[tuple[str, str], str],
    readers: list[str],
    subjects: list[tuple[str, str]],
    *,
    topology: Any | None = None,
) -> Any:
    mapping = FakeMapping.from_pairs(pairs)
    topo = topology or FakeTopology.from_tree({reader: {} for reader in readers})
    return fake_operator(topo, mapping, readers, subjects)


def _seed_humidifier(store: MatrixStore, updater: MatrixUpdater) -> tuple[str, str, str]:
    """Seed the humidifier cell on its own dedicated reader."""
    operator = _operator_for(
        {("device", HUMIDIFIER): HUMIDIFIER_READER},
        [HUMIDIFIER_READER],
        [("device", HUMIDIFIER)],
    )
    updater.apply(
        _result_with(
            estimates=[_estimate_on(HUMIDIFIER, HUMIDIFIER_READER, 116.6715)],
            candidates=[_candidate(HUMIDIFIER, CandidateSource.HA_STATE)],
        ),
        operator,
    )
    key = ("device", HUMIDIFIER, HUMIDIFIER_READER)
    assert key in store._cells
    return key


def _humidifier_event_operator() -> Any:
    """Master-bedroom lights event: only ``lights_ct3`` is an operator row."""
    return _operator_for(
        {("device", LIGHTS_DEVICE): LIGHTS_READER},
        [LIGHTS_READER],
        [("device", LIGHTS_DEVICE), ("device", HUMIDIFIER)],
    )


def test_group_scoped_update_does_not_retire_cell_on_reader_outside_operator() -> None:
    store = MatrixStore(clock=lambda: T0)
    updater = MatrixUpdater(store, clock=lambda: T0)
    humid_key = _seed_humidifier(store, updater)

    # A lights event on another reader still *mentions* the humidifier (the
    # inference result names it as a candidate/estimate), but the operator is
    # group-scoped to lights_ct3 and does not cover its reader.
    result = _result_with(
        estimates=[
            _estimate_on(LIGHTS_DEVICE, LIGHTS_READER, 21.0),
            _estimate_on(HUMIDIFIER, HUMIDIFIER_READER, 116.6715),
        ],
        candidates=[
            _candidate(LIGHTS_DEVICE, CandidateSource.HA_STATE),
            _candidate(HUMIDIFIER, CandidateSource.PRIOR_MAPPING),
        ],
    )
    delta = updater.apply(result, _humidifier_event_operator())

    assert delta.retired == ()
    assert humid_key in store._cells
    humid = store.cell(humid_key)
    assert humid.power.estimated_power_w == 116.6715
    assert humid.mapping.mapping_status != MappingStatus.RETIRED
    # It still appears in the store's current view (what /matrix serves).
    visible = {store.key(c): c for c in store.cells()}
    assert humid_key in visible
    assert visible[humid_key].power.estimated_power_w == 116.6715


def test_operator_covered_cell_is_retired_when_edge_is_retired() -> None:
    store = MatrixStore()
    updater = MatrixUpdater(store)
    key = ("device", "lamp-a", "lights_ct1")
    confirmed = [_edge("lamp-a", "lights_ct1", EdgeLifecycleV3.CONFIRMED)]
    updater.apply(_result([_estimate("lamp-a")]), _operator(confirmed))
    assert store.cell(key).mapping.mapping_status == MappingStatus.CONFIRMED

    # The operator covers lights_ct1 (it is one of its rows) and the current
    # projection no longer produces a cell for lamp-a on it (item 30).
    retired = [_edge("lamp-a", "lights_ct1", EdgeLifecycleV3.RETIRED)]
    delta = updater.apply(_result([_estimate("lamp-a")]), _operator(retired))
    assert key in delta.retired
    assert key not in store._cells
    assert store.cell(key).mapping.mapping_status == MappingStatus.RETIRED
    # The ancestor cell on main_panel is also covered by the operator and no
    # longer produced by the retired mapping, so it is retired too.
    assert ("device", "lamp-a", "main_panel") in delta.retired
    assert ("device", "lamp-a", "main_panel") not in store._cells


def test_humidifier_cell_survives_unrelated_event_candidate_and_estimate() -> None:
    store = MatrixStore(clock=lambda: T0)
    updater = MatrixUpdater(store, clock=lambda: T0)
    humid_key = _seed_humidifier(store, updater)
    before = store.cell(humid_key)

    # The master-bedroom lights event: operator rows = lights_ct3 only; the
    # result mentions the humidifier as both candidate and estimate.
    result = _result_with(
        estimates=[
            _estimate_on(LIGHTS_DEVICE, LIGHTS_READER, 42.0),
            _estimate_on(HUMIDIFIER, HUMIDIFIER_READER, 116.6715),
        ],
        candidates=[
            _candidate(LIGHTS_DEVICE, CandidateSource.HA_STATE),
            _candidate(HUMIDIFIER, CandidateSource.PRIOR_MAPPING),
        ],
        at=T0.replace(hour=2),
    )
    delta = updater.apply(result, _humidifier_event_operator())

    assert delta.retired == ()
    humid = store.cell(humid_key)
    assert humid.power.estimated_power_w == 116.6715
    assert str(humid.mapping.mapping_status) == str(before.mapping.mapping_status)
    assert str(humid.mapping.observability) == str(before.mapping.observability)
    assert humid.mapping.relation_type == before.mapping.relation_type
    assert humid.mapping.valid_from == before.mapping.valid_from
    # /matrix-shaped view over the store still carries it.
    cells = StoreCellSource(store).page(
        {"row_id": HUMIDIFIER, "reader_id": HUMIDIFIER_READER, "row_kind": "device"},
        page=1,
        page_size=10,
    )
    assert [c.power.estimated_power_w for c in cells] == [116.6715]


def test_update_without_result_mention_of_humidifier_leaves_it_untouched() -> None:
    store = MatrixStore(clock=lambda: T0)
    updater = MatrixUpdater(store, clock=lambda: T0)
    humid_key = _seed_humidifier(store, updater)
    before = store.cell(humid_key)

    delta = updater.apply(
        _result_with(estimates=[_estimate_on(LIGHTS_DEVICE, LIGHTS_READER, 21.0)]),
        _humidifier_event_operator(),
    )
    assert delta.retired == ()
    assert humid_key in store._cells
    assert store.cell(humid_key).power.estimated_power_w == before.power.estimated_power_w


def test_group_component_ancestor_and_unrelated_cells_are_unchanged() -> None:
    topology = FakeTopology.from_tree(
        {
            "panel": {
                "lights_ct3": {},
                HUMIDIFIER_READER: {},
                "spare_reader": {},
            }
        }
    )
    store = MatrixStore(clock=lambda: T0)
    updater = MatrixUpdater(store, clock=lambda: T0)

    # Unrelated subject cell on a reader that will not be in the operator.
    unrelated_operator = _operator_for(
        {("device", "unrelated_device"): "spare_reader"},
        ["spare_reader"],
        [("device", "unrelated_device")],
        topology=topology,
    )
    updater.apply(
        _result_with(
            estimates=[_estimate_on("unrelated_device", "spare_reader", 9.0)],
        ),
        unrelated_operator,
    )
    unrelated_key = ("device", "unrelated_device", "spare_reader")
    unrelated_before = store.cell(unrelated_key)

    # Ancestor cell: lamp mapped on lights_ct3 enters panel too (EXPECTED).
    lamp_operator = _operator_for(
        {("device", LIGHTS_DEVICE): LIGHTS_READER},
        ["panel", LIGHTS_READER],
        [("device", LIGHTS_DEVICE)],
        topology=topology,
    )
    updater.apply(
        _result_with(estimates=[_estimate_on(LIGHTS_DEVICE, LIGHTS_READER, 21.0)]),
        lamp_operator,
    )
    ancestor_key = ("device", LIGHTS_DEVICE, "panel")
    assert ancestor_key in store._cells
    ancestor_before = store.cell(ancestor_key)

    # Component cell + group cell on their own reader.
    member = "group_member"
    component_operator = _operator_for(
        {("component", "comp_load"): HUMIDIFIER_READER, ("device", member): HUMIDIFIER_READER},
        [HUMIDIFIER_READER],
        [("component", "comp_load"), ("device", member)],
        topology=topology,
    )
    group = DeviceGroupEstimate(
        group_id="grp-1",
        member_ids=[member],
        point_w=30.0,
        bounds=Bounds(lower_w=20.0, upper_w=40.0), 
        identifiability=IdentifiabilityStatus.GROUP_IDENTIFIABLE,
        source_reader_ids=[HUMIDIFIER_READER],
        evidence_refs=[],
        versions=VT,
        updated_at=T0,
    )
    updater.apply(
        _result_with(
            estimates=[_estimate_on(member, HUMIDIFIER_READER, 30.0)],
            candidates=[
                _candidate("comp_load", CandidateSource.PRIOR_MAPPING, kind="component")
            ],
            groups=[group],
        ),
        component_operator,
    )
    component_key = ("component", "comp_load", HUMIDIFIER_READER)
    group_key = ("group", "grp-1", HUMIDIFIER_READER)
    assert component_key in store._cells
    assert group_key in store._cells
    component_before = store.cell(component_key)

    # Now a lights-only group-scoped update whose result mentions every
    # subject: only cells on the operator's row (lights_ct3) are affected.
    # None of the stored cells above is on lights_ct3, so none may be retired.
    result = _result_with(
        estimates=[
            _estimate_on(LIGHTS_DEVICE, LIGHTS_READER, 50.0),
            _estimate_on("unrelated_device", "spare_reader", 9.0),
            _estimate_on(member, HUMIDIFIER_READER, 30.0),
        ],
        candidates=[
            _candidate("comp_load", CandidateSource.PRIOR_MAPPING, kind="component"),
            _candidate(member, CandidateSource.PRIOR_MAPPING),
        ],
    )
    delta = updater.apply(result, _humidifier_event_operator())

    assert delta.retired == ()
    assert store.cell(unrelated_key) == unrelated_before
    assert store.cell(ancestor_key).power.estimated_power_w == ancestor_before.power.estimated_power_w
    assert component_key in store._cells
    assert store.cell(component_key) == component_before
    assert group_key in store._cells
    assert store.cell(group_key).power.estimated_power_w == 30.0

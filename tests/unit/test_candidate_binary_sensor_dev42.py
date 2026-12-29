"""dev.42 (item 239): no numeric watts for a binary_sensor clean toggle on a candidate edge.

Live dev.42 shape: a ``binary_sensor.*_running`` state change on a candidate
``auto_placement`` mapping edge (support 1, inferred) published 123.698 W for
the air handler and earned confirmed records.  A ``binary_sensor`` is a
device running-state sensor, not a switching load: it must never enter the
clean single-candidate numeric path, and runtime auto-placement must never
create a candidate edge from a lone binary_sensor toggle.

The dev.35/dev.36 clean single LIGHT/switch/humidifier candidate numeric path
stays intact (item 221 slice B), and a concurrent binary_sensor still blocks
that path by the existing behavioural count rule.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

from wattmosaic_engine.contracts import (
    EdgeLifecycleV3,
    EstimateStatus,
    EventGroupStatus,
    MappingEdge,
    Observability,
    PhysicalDevice,
)
from wattmosaic_engine.inference.orchestrator import infer_group

from tests.support.fakes import (
    FakeModelSet,
    FakeResidual,
    InMemoryHistory,
    InMemoryMatchStore,
)
from tests.unit.test_single_light_candidate_dev35 import (
    CT1,
    MAIN,
    THEATER,
    T0,
    TOILET,
    VT,
    _assert_unknown_strip,
    _delta,
    _edge,
    _estimate,
    _group,
    _ha,
    _ha_sub,
    _infer,
    _models,
    _operator,
    _reader_sub,
    _residual,
)
from tests.unit.test_unmapped_auto_placement_dev40 import (
    L2,
    LIGHTS_CT2,
    T0 as CORE_T0,
    _active_edges,
    _core,
    _drain,
    _in_force_for,
    _toggle,
)

FURANCE = "refoss_main_panel_upper_floor_furance"
AIR = "dev_auto_upper_floor_air_handler_running"
AIR_SENSOR = "binary_sensor.upper_floor_air_handler_running"


def _air_operator() -> Any:
    return _operator(
        [
            _edge(
                AIR,
                FURANCE,
                EdgeLifecycleV3.CANDIDATE,
                declared_by="auto_placement",
                observability=Observability.INFERRED,
            ),
            _edge(THEATER, CT1, EdgeLifecycleV3.CONFIRMED, declared_by="user"),
        ],
        (("device", AIR), ("device", THEATER)),
        readers=(MAIN, FURANCE, CT1),
    )


def _air_event(to_state: str = "on") -> Any:
    return _ha(AIR_SENSOR, to_state=to_state)


def test_binary_sensor_candidate_edge_stays_unknown_with_reason() -> None:
    event = _air_event("on")
    group = _group(
        group_id="grp-0e79423d3c56ad5b",
        deltas=[
            _delta("refoss_main_panel_l1", 127.157),
            _delta(FURANCE, 123.698),
            _delta("refoss_sub_panel_l1", None),
        ],
        sub_events=[_ha_sub(event), _reader_sub(FURANCE), _reader_sub(MAIN)],
        status=EventGroupStatus.CONFIRMED,
    )
    result = _infer(
        group,
        _air_operator(),
        models=_models({THEATER: 91.746}),
        residual=_residual(FURANCE, MAIN),
        ha_events={event.event_id: event},
        ha_subjects={event.event_id: (("device", AIR),)},
    )
    air = _assert_unknown_strip(result, AIR)
    assert air.point_w is None
    assert air.status == EstimateStatus.UNKNOWN
    # No numeric point for the air handler anywhere in the result.
    assert not any(
        isinstance(e.point_w, (int, float))
        for e in result.device_estimates
        if e.subject_id == AIR
    )
    from wattmosaic_engine.learning.observations import build_observations

    assert build_observations(result, group, VT, clock=lambda: T0) == []


def test_binary_sensor_off_candidate_edge_stays_unknown_with_reason() -> None:
    event = _air_event("off")
    group = _group(
        group_id="grp-949ef0b477d82bec",
        deltas=[_delta(FURANCE, -51.99)],
        sub_events=[_ha_sub(event), _reader_sub(FURANCE)],
        status=EventGroupStatus.UNRESOLVED,
    )
    result = _infer(
        group,
        _air_operator(),
        models=_models({THEATER: 91.746}),
        residual=_residual(FURANCE, MAIN),
        ha_events={event.event_id: event},
        ha_subjects={event.event_id: (("device", AIR),)},
    )
    air = _assert_unknown_strip(result, AIR)
    assert air.point_w is None


def test_clean_candidate_light_still_numeric_and_observed() -> None:
    """221 slice B guard: a clean light candidate toggle remains numeric."""
    event = _ha(
        "light.basement_bathroom_basement_bathroom_toilet_pot_lights",
        to_state="on",
    )
    operator = _operator(
        [
            _edge(THEATER, CT1, EdgeLifecycleV3.CONFIRMED),
            _edge(
                TOILET,
                CT1,
                EdgeLifecycleV3.CANDIDATE,
                declared_by="auto_placement",
                observability=Observability.INFERRED,
            ),
        ],
        (("device", TOILET), ("device", THEATER)),
    )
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
    assert toilet.point_w == 9.8995
    assert toilet.status == EstimateStatus.ESTIMATED
    assert toilet.unavailable_reason is None
    from wattmosaic_engine.learning.observations import build_observations

    observations = build_observations(result, group, VT, clock=lambda: T0)
    assert len(observations) == 1
    assert observations[0].delta_w == 9.8995


def test_linked_binary_sensor_toggle_never_creates_candidate_edge(tmp_path: Path) -> None:
    core, now, db = _core(tmp_path)
    try:
        entities = db.repos.entities
        entities.upsert_device(
            PhysicalDevice(
                device_id=AIR,
                name="Upper Floor Air Handler Running",
                origin="ha_device",
                created_at=CORE_T0,
            )
        )
        assert entities.add_entity_link(
            {
                "entity_id": AIR_SENSOR,
                "target_kind": "device",
                "target_id": AIR,
                "role": "load_state",
                "valid_from": CORE_T0 - timedelta(days=1),
                "declared_by": "user",
            }
        )
        onset = CORE_T0 + timedelta(minutes=30)
        _toggle(
            core,
            now,
            onset=onset,
            toggles=[(AIR_SENSOR, "off", "on", "ctx-air")],
            readers={LIGHTS_CT2: (240.0, 123.698)},
        )
        edges = _active_edges(core)
        assert _in_force_for(edges, AIR) == [], (
            f"binary_sensor toggle created candidate edge: "
            f"{[(e.mapping_edge_id, e.endpoint_id, e.lifecycle, e.declared_by) for e in edges]}"
        )
        published = _drain(core)
        for result in published:
            for estimate in result.device_estimates:
                if estimate.subject_id == AIR:
                    assert estimate.point_w is None
    finally:
        db.close()

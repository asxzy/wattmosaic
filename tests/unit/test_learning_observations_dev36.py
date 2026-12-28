"""dev.36 (item 163): confirmed single-subject events reach L4 learning.

The live dev.30 install persisted 508 learning observations but only 21 were
confirmed: 485 were rejected ``not_independent`` and candidate/provisional
mapped lights never produced an observation at all (their estimate stayed
UNKNOWN with ``shared_ct_mapping_unconfirmed``).  These failing-first runtime
tests pin the two fixes together:

* a clean single behavioural HA change on a CANDIDATE-mapped device with a
  complete sign-consistent measured CT step resolves to a numeric point and
  persists a learning observation that reaches the gate (never
  ``not_independent``), even beside attribute-only HA churn;
* churn-only / HA-only groups never create a confirmed observation or a
  rejected reason;
* a genuine concurrent unexplained sibling change still blocks with
  ``not_independent``;
* a missing reader delta creates no observation.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from wattmosaic_engine.contracts import (
    EdgeEvidence,
    EdgeLifecycleV3,
    EventGroupStatus,
    HAEvent,
    MappingEdge,
    Observability,
)
from wattmosaic_engine.learning.worker import InlineExecutor, LearningWorker
from wattmosaic_engine.realtime.grouping import GroupingEngine

from tests.unit.test_placement_learning_live_path import (
    _drain,
    _shutdown,
)
from tests.unit.test_v1b_runtime_regressions import T0, _hb17_core, _link, _step

#: Gate reasons that are an explicit threshold/policy rejection (everything
#: except the churn bug's ``not_independent``).
_EXPLICIT_REASONS = frozenset(
    {
        "measurement_quality",
        "group_not_confirmed",
        "non_identifiable",
        "unknown_alternative_share",
        "relationship_suspected_change",
        "model_inconsistent",
    }
)


def _candidate_core() -> tuple[Any, list[datetime], LearningWorker]:
    """A real core with a real worker and a CANDIDATE-mapped ``lamp``."""
    core, now = _hb17_core({"tv": "ct_a", "lamp": "ct_a"})
    service = core.version_service
    edges = [
        MappingEdge(
            mapping_edge_id="me::lamp->ct_a",
            subject_kind="device",
            subject_id="lamp",
            endpoint_id="ct_a",
            observability=Observability.DIRECT,
            lifecycle=EdgeLifecycleV3.CANDIDATE,
            declared_by="auto_placement",
            evidence=EdgeEvidence(),
            valid_from=T0,
        ),
        MappingEdge(
            mapping_edge_id="me::tv->ct_a",
            subject_kind="device",
            subject_id="tv",
            endpoint_id="ct_a",
            observability=Observability.DIRECT,
            lifecycle=EdgeLifecycleV3.CONFIRMED,
            declared_by="user",
            evidence=EdgeEvidence(),
            valid_from=T0,
        ),
    ]
    version_id = service.propose_mapping(edges, None)
    service.promote_mapping(version_id, "dev36 candidate mapping")
    triple = service.current()
    core.grouping_engine = GroupingEngine(
        versions=triple,
        repository=core.db.repos.evidence,
        topology=service.topology_view(triple.topology_version_id),
        mapping=service.mapping_view(triple.mapping_version_id),
        ring=core.candidate_ring,
        persist_ha_event=core._persist_ha_event,
        on_ready=core.on_group_ready,
        on_revised=core.on_group_ready,
        on_ha_group=core.on_ha_group,
    )
    worker = LearningWorker(
        core.db.repos.learning,
        registry=core.model_registry_v3,
        executor=InlineExecutor(),
        clock=lambda: now[0],
    )
    core.learning_worker = worker
    core.learning_active = True
    return core, now, worker


def _confirmed_core() -> tuple[Any, list[datetime], LearningWorker]:
    """A real core with a real worker and a CONFIRMED-mapped ``lamp``."""
    core, now = _hb17_core({"lamp": "ct_a"})
    worker = LearningWorker(
        core.db.repos.learning,
        registry=core.model_registry_v3,
        executor=InlineExecutor(),
        clock=lambda: now[0],
    )
    core.learning_worker = worker
    core.learning_active = True
    return core, now, worker


def _event(
    entity: str,
    *,
    from_state: str,
    to_state: str,
    attrs: dict[str, Any] | None = None,
    linked: bool = False,
) -> HAEvent:
    return HAEvent.make(
        entity_id=entity,
        observed_at=T0,
        received_at=T0,
        from_state=from_state,
        to_state=to_state,
        attributes_delta=attrs or {},
        linked=linked,
    )


def _publish(
    core: Any,
    now: list[datetime],
    events: list[HAEvent],
    *,
    delta_w: float | None = 45.0,
) -> list[Any]:
    for event in events:
        core.grouping_engine.on_ha_event(event, now=T0)
    if delta_w is not None:
        core.grouping_engine.on_reader_step(
            _step("ct_a", T0 - timedelta(seconds=10), delta_w), now=T0
        )
    _drain(core)
    now[0] = T0 + timedelta(minutes=5)
    core.tick_groups(now[0])
    return _drain(core)


def test_candidate_mapped_clean_light_with_attribute_churn_persists_observation() -> None:
    core, now, _worker = _candidate_core()
    try:
        _link(core, "light.lamp", "lamp")
        published = _publish(
            core,
            now,
            [
                _event(
                    "light.lamp",
                    from_state="off",
                    to_state="on",
                    attrs={"brightness": 255},
                    linked=True,
                ),
                _event(
                    "automation.upper_floor_hrv_socket_sync",
                    from_state="on",
                    to_state="on",
                    attrs={"last_triggered": "x"},
                ),
            ],
            delta_w=45.0,
        )
        assert published and published[-1][0].status == EventGroupStatus.CONFIRMED
        lamp = next(e for e in published[-1][0].device_estimates if e.subject_id == "lamp")
        assert lamp.point_w is not None
        assert float(lamp.point_w) == 45.0
        assert lamp.unavailable_reason != "shared_ct_mapping_unconfirmed"

        rows = core.db.repos.learning.observations("lamp")
        assert len(rows) == 1, f"clean candidate toggle produced no learning row: {rows}"
        row = rows[0]
        assert row["delta_w"] == 45.0
        assert row["rejection_reason"] != "not_independent"
        # Accepted, or rejected only for an explicit threshold/policy reason.
        assert row["status"] == "confirmed" or row["rejection_reason"] in _EXPLICIT_REASONS
    finally:
        _shutdown(core)


def test_churn_only_group_creates_no_observation_or_rejection() -> None:
    core, now, _worker = _confirmed_core()
    try:
        _link(core, "light.lamp", "lamp")
        _publish(
            core,
            now,
            [
                _event(
                    "light.lamp",
                    from_state="on",
                    to_state="on",
                    attrs={"brightness": 100},
                    linked=True,
                ),
                _event(
                    "climate.main_garage",
                    from_state="heat",
                    to_state="heat",
                    attrs={"current_temperature": 15.0},
                ),
            ],
            delta_w=45.0,
        )
        rows = core.db.repos.learning.observations("lamp")
        assert rows == [], f"churn-only group persisted learning evidence: {rows}"
    finally:
        _shutdown(core)


def test_ha_only_group_without_delta_creates_no_observation() -> None:
    core, now, _worker = _confirmed_core()
    try:
        _link(core, "light.lamp", "lamp")
        _publish(
            core,
            now,
            [_event("light.lamp", from_state="off", to_state="on", linked=True)],
            delta_w=None,
        )
        rows = core.db.repos.learning.observations("lamp")
        assert rows == [], f"HA-only group persisted learning evidence: {rows}"
    finally:
        _shutdown(core)


def test_concurrent_genuine_sibling_change_still_blocks_not_independent() -> None:
    core, now, _worker = _confirmed_core()
    try:
        _link(core, "light.lamp", "lamp")
        published = _publish(
            core,
            now,
            [
                _event("light.lamp", from_state="off", to_state="on", linked=True),
                _event("switch.other_load", from_state="on", to_state="off"),
            ],
            delta_w=45.0,
        )
        assert published and published[-1][0].status == EventGroupStatus.CONFIRMED
        rows = core.db.repos.learning.observations("lamp")
        assert len(rows) == 1
        assert rows[0]["status"] == "rejected"
        assert rows[0]["rejection_reason"] == "not_independent"
    finally:
        _shutdown(core)


def test_missing_reader_delta_creates_no_observation() -> None:
    core, now, _worker = _candidate_core()
    try:
        _link(core, "light.lamp", "lamp")
        _publish(
            core,
            now,
            [_event("light.lamp", from_state="off", to_state="on", linked=True)],
            delta_w=None,
        )
        rows = core.db.repos.learning.observations("lamp")
        assert rows == [], f"missing-delta group persisted learning evidence: {rows}"
    finally:
        _shutdown(core)

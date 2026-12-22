"""The confirmed event path feeds learning, and learning can actually train.

The placement promise continues past the published estimate: a CONFIRMED
device-attributed event is L4 evidence, so it has to reach S18
(``learning_observations``) with the transition the device really made.  The
runtime used to call ``LearningWorker.submit_observations`` with observations it
had built inline and never persisted, so the worker's dirty set was populated
but ``_train_subject`` re-read S18, found nothing, and reported
``no_confirmed_observations`` forever.  The inline observation also hardcoded
``transition="on"`` and ``attributes={}``, which folds an OFF step into the
ACTIVE level and loses the ``off`` transition the fixed fitter learns.

These tests drive a real ``EngineCore`` over a real database with a real
``LearningWorker`` (inline executor) so both halves are pinned: the persisted
row (transition, signed delta, provenance) and the worker consuming it.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from wattmosaic_engine.contracts import (
    Bounds,
    ConfidenceVectorV3,
    DeviceEstimate,
    EstimateStatus,
    EventGroupStatus,
    HAEvent,
    IdentifiabilityStatus,
    InferenceMethod,
    JointInferenceResult,
    PowerLevelV3,
)
from wattmosaic_engine.learning.worker import InlineExecutor, LearningWorker

from tests.unit.test_v1b_runtime_regressions import T0, _hb17_core, _link, _step


def _drain(core: Any) -> list[Any]:
    """Publish every ready group; return the results in delivery order."""
    published = []
    while (group := core.groups_ready.get_nowait()) is not None:
        bundle = core._build_input_bundle(group)  # noqa: SLF001 - the audited path
        if bundle is None:
            continue
        result = core._run_infer_group(bundle)  # noqa: SLF001
        core._publish_group_result(bundle["group"], result, bundle)  # noqa: SLF001
        published.append((result, bundle))
    return published


def _learning_core(devices: dict[str, str]) -> tuple[Any, list[Any], LearningWorker]:
    """A real core with a real worker that reads S18 and trains inline."""
    core, now = _hb17_core(devices)
    worker = LearningWorker(
        core.db.repos.learning,
        registry=core.model_registry_v3,
        executor=InlineExecutor(),
        clock=lambda: now[0],
    )
    core.learning_worker = worker
    core.learning_active = True
    return core, now, worker


def _confirmed_toggle(
    core: Any,
    now: list[Any],
    *,
    entity: str,
    from_state: str,
    to_state: str,
    delta_w: float,
    attributes: dict[str, Any] | None = None,
) -> list[Any]:
    """Drive one HA toggle plus its reader step to a CONFIRMED publish."""
    _link(core, entity, "lamp")
    event = HAEvent.make(
        entity_id=entity,
        observed_at=T0,
        received_at=T0,
        from_state=from_state,
        to_state=to_state,
        attributes_delta=attributes or {},
        linked=True,
    )
    core.grouping_engine.on_ha_event(event, now=T0)
    core.grouping_engine.on_reader_step(
        _step("ct_a", T0 - timedelta(seconds=10), delta_w), now=T0
    )
    # P5 delivers the open group immediately: publish the provisional view.
    _drain(core)
    now[0] = T0 + timedelta(minutes=5)
    core.tick_groups(now[0])
    published = _drain(core)
    assert published, "the toggled light produced no confirmed publish"
    assert published[-1][0].status == EventGroupStatus.CONFIRMED
    return published


def _shutdown(core: Any) -> None:
    background = getattr(core, "background_executor", None)
    if background is not None:
        background.shutdown(wait=True)
    inference = getattr(core, "inference_executor", None)
    if inference is not None:
        inference.shutdown(wait=True)
    core.db.close()


def test_confirmed_on_toggle_persists_an_observation_the_worker_trains_on() -> None:
    core, now, worker = _learning_core({"lamp": "ct_a"})
    try:
        published = _confirmed_toggle(
            core,
            now,
            entity="light.lamp",
            from_state="off",
            to_state="on",
            delta_w=45.0,
            attributes={"brightness": 255},
        )
        result = published[-1][0]
        group_id = result.event_group_id
        versions = result.versions
        rows = core.db.repos.learning.observations("lamp")
        assert len(rows) == 1, "a confirmed event must persist exactly one S18 row"

        row = rows[0]
        assert row["status"] == "confirmed"
        assert row["transition"] == "on"
        assert row["delta_w"] == pytest.approx(45.0)
        assert row["identifiability"] == "identifiable"
        assert row["endpoint_id"] == "ct_a"
        assert row["event_group_ref"]["id"] == group_id
        assert row["attributes"]["event_group_status"] == "confirmed"
        assert row["attributes"]["topology_version_id"] == versions.topology_version_id
        assert row["attributes"]["brightness"] == 255

        report = worker.flush(timeout=5.0)
        stats = next(s for s in report.trained if s.subject_id == "lamp")
        assert stats.observations_used == 1
        assert stats.reason != "no_confirmed_observations"
    finally:
        _shutdown(core)


def test_confirmed_off_toggle_keeps_the_off_transition_and_signed_delta() -> None:
    core, now, worker = _learning_core({"lamp": "ct_a"})
    try:
        published = _confirmed_toggle(
            core,
            now,
            entity="light.lamp",
            from_state="on",
            to_state="off",
            delta_w=-45.0,
            attributes={"brightness": 0},
        )
        candidate = next(
            c for c in published[-1][0].candidates if c.subject_id == "lamp"
        )
        assert candidate.transition == "off", "the HA change must reach the candidate"

        rows = core.db.repos.learning.observations("lamp")
        assert len(rows) == 1
        row = rows[0]
        assert row["transition"] == "off", (
            "hardcoding transition='on' folds an OFF step into the ACTIVE level"
        )
        assert row["delta_w"] == pytest.approx(-45.0)
        assert row["attributes"]["brightness"] == 0

        report = worker.flush(timeout=5.0)
        stats = next(s for s in report.trained if s.subject_id == "lamp")
        assert stats.observations_used == 1
    finally:
        _shutdown(core)


def test_replaying_a_confirmed_event_is_idempotent_and_training_sees_both_events() -> None:
    core, now, worker = _learning_core({"lamp": "ct_a"})
    try:
        on = _confirmed_toggle(
            core,
            now,
            entity="light.lamp",
            from_state="off",
            to_state="on",
            delta_w=45.0,
        )
        worker.flush(timeout=5.0)
        on_result, on_bundle = on[-1]
        # Replaying the same immutable result must not duplicate evidence.
        core._publish_group_result(  # noqa: SLF001
            on_bundle["group"], on_result, on_bundle
        )
        assert len(core.db.repos.learning.observations("lamp")) == 1

        off = _confirmed_toggle(
            core,
            now,
            entity="light.lamp",
            from_state="on",
            to_state="off",
            delta_w=-45.0,
        )
        assert off[-1][0].event_group_id != on_result.event_group_id
        assert len(core.db.repos.learning.observations("lamp")) == 2
        report = worker.flush(timeout=5.0)
        stats = next(s for s in report.trained if s.subject_id == "lamp")
        assert stats.observations_used == 2
    finally:
        _shutdown(core)


def test_steady_publish_never_creates_an_event_observation() -> None:
    """A steady (absolute) result has no event group and no event evidence."""
    core, now, worker = _learning_core({"lamp": "ct_a"})
    try:
        versions = core.version_service.current()
        estimate = DeviceEstimate(
            subject_kind="device",
            subject_id="tv",
            point_w=3.2,
            bounds=Bounds(basis="posterior"),
            status=EstimateStatus.MEASURED,
            identifiability=IdentifiabilityStatus.IDENTIFIABLE,
            level=PowerLevelV3.STANDBY,
            method=InferenceMethod.DIRECT_READING,
            confidence=ConfidenceVectorV3(),
            source_reader_ids=["ct_plug"],
            evidence_refs=[],
            versions=versions,
            updated_at=now[0],
        )
        result = JointInferenceResult(
            event_group_id=None,
            event_group_revision=None,
            status=EventGroupStatus.CONFIRMED,
            device_estimates=[estimate],
            group_estimates=[],
            unknown_estimates=[],
            candidates=[],
            matches={},
            residual_w_by_reader={},
            versions=versions,
            computed_at=now[0],
        )
        from wattmosaic_engine.core.runtime import _steady_group

        core._publish_group_result(  # noqa: SLF001
            _steady_group(result, now[0]), result, {"operator": None}
        )
        assert core.db.repos.learning.observations("tv") == [], (
            "a steady absolute level is not an L4 event observation"
        )
    finally:
        _shutdown(core)

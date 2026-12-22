"""The automatic device→CT placement path as the runtime actually runs it.

Auto placement's whole promise is that a light toggled on/off is attributed to
its circuit *with watts and confidence*.  The runtime therefore has to hand the
pure inference stack the evidence it scored against: the P4 event-window samples
(pre and post), the HA change itself (transition and attribute delta), and the
reader quality/freshness the confidence vector names.

This file drives the real fast loop (``on_reading`` / ``on_ha_event``) over a
real ``EngineCore`` and inspects the bundle the event loop builds.  It exists
because the pure tests pass explicit samples and HA events, which hid the fact
that the runtime bundle carried neither: candidates had no transition, no
temporal response and no context term, and every confidence component was
absent on a published estimate.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from wattmosaic_engine.config.settings import EngineConfig
from wattmosaic_engine.contracts import (
    FixedSpec,
    HAEvent,
    LevelStat,
    MeasurementType,
    ModelBasis,
    ModelClass,
    PowerLevelV3,
    PowerModelVersion,
    ReaderMeasurement,
)
from wattmosaic_engine.main import EngineCore
from wattmosaic_engine.realtime.grouping import GroupingEngine
from wattmosaic_engine.storage.database import Database

from tests.support.hb17_seed import hb17_seed
from tools.simulator import build_hb17

T0 = datetime(2026, 1, 1, tzinfo=UTC)


def _reading(reader: str, value: float, at: datetime, seq: int) -> ReaderMeasurement:
    return ReaderMeasurement(
        reader_id=reader,
        observed_at=at,
        received_at=at,
        active_power_w=value,
        phase="l1",
        leg=None,
        voltage_reference_v=None,
        measurement_type=MeasurementType.INSTANTANEOUS,
        measurement_window_ms=1000,
        calibration_version="t@1",
        measurement_basis="instantaneous",
        quality_flags=[],
        sequence=seq,
    )


def _core(devices: dict[str, str] | None = None) -> tuple[EngineCore, list[datetime], Database]:
    observation = build_hb17(17, minutes=2).observation_view()
    now = [T0]
    db = Database(":memory:")
    core = EngineCore(EngineConfig(database_path=":memory:", ha_token="x"), db, clock=lambda: now[0])
    core._wire_v3_services()
    core.rebind_version_service(hb17_seed(observation, devices=devices)(core))
    triple = core.version_service.current()
    core.grouping_engine = GroupingEngine(
        versions=triple,
        repository=db.repos.evidence,
        topology=core.version_service.topology_view(triple.topology_version_id),
        ring=core.candidate_ring,
        persist_ha_event=core._persist_ha_event,
        on_ready=core.on_group_ready,
        on_revised=core.on_group_ready,
    )
    return core, now, db


def _link(core: EngineCore, entity: str, target: str) -> None:
    core.db.repos.entities.add_entity_link(
        {
            "entity_id": entity,
            "target_kind": "device",
            "target_id": target,
            "role": "state",
            "valid_from": T0 - timedelta(days=1),
            "declared_by": "user",
        }
    )


def _declare_lamp_model(core: EngineCore) -> None:
    """A learned model for ``lamp``: a 45 W ON step, so a prior exists."""
    version = PowerModelVersion(
        version_id="mdl-lamp-1",
        subject_kind="device",
        subject_id="lamp",
        number=1,
        model_class=ModelClass.FIXED,
        basis=ModelBasis.DELTA,
        spec=FixedSpec(
            levels={PowerLevelV3.ACTIVE: LevelStat(median_w=45.0, n=5)},
            transition_delta={
                "on": LevelStat(median_w=45.0, mad_w=2.0, n=5),
                "off": LevelStat(median_w=-45.0, mad_w=2.0, n=5),
            },
        ),
        trainer_version="test",
        created_at=T0,
    )
    core.model_registry_v3.propose(version, reason="declared")
    core.model_registry_v3.activate(version.version_id, reason="test")


def _toggle_on_at_step(
    core: EngineCore,
    now: list[datetime],
    *,
    onset: datetime,
    baseline_w: float = 100.0,
    step_w: float = 45.0,
) -> None:
    """Stream a stable baseline, toggle the linked light, then stream the step."""
    seq = 0
    for tick in range(1, 70):
        seq += 1
        at = onset - timedelta(seconds=15 * (70 - tick))
        now[0] = at
        asyncio.run(core.on_reading(_reading("ct_a", baseline_w, at, seq)))
    now[0] = onset
    event = HAEvent.make(
        entity_id="light.lamp",
        observed_at=onset,
        received_at=onset,
        from_state="off",
        to_state="on",
        attributes_delta={"brightness": 255},
        linked=True,
    )
    asyncio.run(core.on_ha_event(event))
    for tick in range(0, 20):
        seq += 1
        at = onset + timedelta(seconds=15 * tick)
        now[0] = at
        asyncio.run(core.on_reading(_reading("ct_a", baseline_w + step_w, at, seq)))


def _ready_group(core: EngineCore) -> Any:
    group = core.groups_ready.get_nowait()
    assert group is not None, "the toggled light produced no ready event group"
    return group


# --------------------------------------------------------------------------- #
# Bundle: the runtime hands inference the evidence it scored against.
# --------------------------------------------------------------------------- #


def test_bundle_carries_event_window_samples_and_the_ha_change() -> None:
    core, now, db = _core({"lamp": "ct_a"})
    try:
        _declare_lamp_model(core)
        _link(core, "light.lamp", "lamp")
        onset = T0 + timedelta(minutes=30)
        _toggle_on_at_step(core, now, onset=onset)
        core._evaluate_quality()
        group = _ready_group(core)
        bundle = core._build_input_bundle(group)
        assert bundle is not None

        # P4's window is the only source of the temporal evidence term: it holds
        # the pre-event baseline and the post-onset samples of this reader.
        samples = (bundle.get("samples_by_reader") or {}).get("ct_a")
        assert samples, "the bundle carried no event-window samples for ct_a"
        pre = [sample for sample in samples if sample[0] < bundle["group"].opened_at]
        post = [sample for sample in samples if sample[0] >= bundle["group"].opened_at]
        assert pre, "the pre-event baseline samples were dropped"
        assert post, "the post-onset samples were dropped"
        assert len(samples) == len({at for at, _ in samples}), "duplicate window samples"

        # The HA change itself: transition and attribute delta live on the event,
        # never on the opaque sub-event reference.
        events = bundle.get("ha_events") or {}
        assert events, "the bundle carried no HA event for the group's ha_state sub-event"
        event = next(iter(events.values()))
        assert event.entity_id == "light.lamp"
        assert event.to_state == "on"
        assert event.attributes_delta.get("brightness") == 255
    finally:
        db.close()


def test_toggled_light_is_attributed_with_watts_and_confidence() -> None:
    core, now, db = _core({"lamp": "ct_a"})
    try:
        _declare_lamp_model(core)
        _link(core, "light.lamp", "lamp")
        onset = T0 + timedelta(minutes=30)
        _toggle_on_at_step(core, now, onset=onset)
        core._evaluate_quality()
        group = _ready_group(core)
        bundle = core._build_input_bundle(group)
        assert bundle is not None
        result = core._run_infer_group(bundle)

        candidate = next(
            candidate
            for candidate in result.candidates
            if candidate.subject_id == "lamp"
        )
        assert candidate.transition == "on", (
            "the HA state change did not reach I1: the candidate has no transition, "
            "so no temporal response can be predicted"
        )
        assert candidate.evidence_terms.get("temporal_fit", 0.0) > 0.0, (
            "the event-window samples did not reach I2: temporal_fit is 0"
        )

        estimate = next(
            estimate
            for estimate in result.device_estimates
            if estimate.subject_id == "lamp"
        )
        assert estimate.point_w == pytest.approx(45.0, abs=10.0)
        assert str(getattr(estimate.status, "value", estimate.status)) in {
            "estimated",
            "measured",
        }
        # Confidence is not a probability, but the components whose inputs exist
        # must be populated: quality came from the runtime's quality report and
        # freshness from the newest sample.
        assert estimate.confidence.measurement_quality is not None
        assert estimate.confidence.freshness is not None
        assert estimate.confidence.identifiability is not None
        # Provenance: the HA change that justified the placement is cited.
        refs = {(ref.kind, ref.id) for ref in estimate.evidence_refs}
        assert any(kind == "ha_event" for kind, _ in refs)
        assert any(kind == "observation" and identifier == "ct_a" for kind, identifier in refs)
    finally:
        db.close()

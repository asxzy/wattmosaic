"""Item 96: live dev.25 honesty defects, encoded as pure fixtures.

The dev.25 light toggle exposed three independent defects:

* the promoted pot-lights model learned ``transition_delta.off`` from three
  near-identical deltas, so its MAD (the prior sigma) is ``0.0``; gate check 7
  multiplied that zero width by ``model_consistency_sigma`` and rejected the
  model's own fresh ``-91.152 W`` OFF observation (0.595 W from the learned
  ``-91.747 W`` mean) as ``model_inconsistent``;
* ``inference.last_run_at`` stayed null and ``cycles`` stayed 0 in
  ``/api/v1/status`` even after the runtime ran inference and published
  records;
* a published estimate's ``model_version_id`` stayed null even when the
  orchestrator consulted that subject's active model prior.

The fixtures below keep the learned zero-MAD prior shape and do not read the
live database.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from wattmosaic_engine.contracts import (
    DeltaPrior,
    EventGroup,
    EventGroupStatus,
    EvidenceRef,
    HAEvent,
    IdentifiabilityStatus,
    LearningObservation,
    ModelBasis,
    ReaderDelta,
    SubEvent,
    SubEventKind,
    VersionTriple,
)
from wattmosaic_engine.inference.orchestrator import infer_group, infer_steady
from wattmosaic_engine.learning.sample_filter import (
    GateInputs,
    GateRejection,
    evaluate_gate,
)
from wattmosaic_engine.learning.thresholds import LearningThresholds
from wattmosaic_engine.residual.reader_residual import UnknownPrior
from wattmosaic_engine.runtime.interfaces import HeldReading

from tests.support.fakes import (
    FakeMapping,
    FakeModelSet,
    FakeResidual,
    FakeTopology,
    InMemoryHistory,
    InMemoryMatchStore,
    fake_operator,
)

T0 = datetime(2026, 12, 27, 6, 7, 20, tzinfo=UTC)
VT = VersionTriple(
    topology_version_id="topo-965",
    mapping_version_id="map-222",
    model_set_id="mset-76d7ae035e93",
)
SUBJECT = "dev_auto_media_room_basement_theater_pot_lights"
MODEL_ID = "mdl-dev_auto_media_room_basement_theater_pot_lights-1"
OFF_MEAN = -91.74699732083236
OFF_FRESH = -91.152


def _observation(delta_w: float | None = -91.152, transition: str = "off") -> LearningObservation:
    return LearningObservation(
        observation_id="obs-theater-off-fresh",
        subject_kind="device",
        subject_id=SUBJECT,
        endpoint_id="refoss_main_panel_lights_ct1",
        event_group_ref=EvidenceRef(kind="event_group", id="grp-6feb3a22aba4cc02"),
        transition=transition,
        attributes={},
        delta_w=delta_w,
        level_w=None,
        status="confirmed",
        rejection_reason=None,
        identifiability=IdentifiabilityStatus.IDENTIFIABLE,
        basis=ModelBasis.DELTA,
        created_at=T0,
    )


def _inputs(**overrides: Any) -> GateInputs:
    data: dict[str, Any] = {
        "group_status": EventGroupStatus.CONFIRMED,
        "measurement_quality_ok": True,
        "unknown_share": 0.0,
        "relationship_suspected": False,
        "independent_event": True,
        "model_consistent": True,
    }
    data.update(overrides)
    return GateInputs(**data)


# --------------------------------------------------------------------------- #
# 1. Zero-width transition prior vs. real-world jitter.
# --------------------------------------------------------------------------- #


def test_zero_sigma_prior_accepts_the_models_own_fresh_off_observation() -> None:
    error_w = abs(OFF_FRESH - OFF_MEAN)
    assert error_w == pytest.approx(0.595, abs=0.001)
    decision = evaluate_gate(
        _observation(),
        _inputs(model_abs_error_w=error_w, model_sigma_w=0.0),
        clock=lambda: T0,
        thresholds=LearningThresholds(
            model_consistency_sigma=4.0, model_consistency_min_sigma_w=3.0
        ),
    )
    assert decision.accepted is True
    assert decision.rejection_reason is None


def test_zero_sigma_prior_accepts_tiny_jitter_but_rejects_real_mismatch() -> None:
    thresholds = LearningThresholds(
        model_consistency_sigma=4.0, model_consistency_min_sigma_w=3.0
    )
    jitter = evaluate_gate(
        _observation(),
        _inputs(model_abs_error_w=2.0, model_sigma_w=0.0),
        clock=lambda: T0,
        thresholds=thresholds,
    )
    assert jitter.accepted is True

    # A 30 W deviation from the learned OFF mean is a behaviour change.
    mismatch = evaluate_gate(
        _observation(delta_w=-61.7),
        _inputs(model_abs_error_w=30.0, model_sigma_w=0.0),
        clock=lambda: T0,
        thresholds=thresholds,
    )
    assert mismatch.rejection_reason == GateRejection.MODEL_INCONSISTENT

    # A +92 W step on an OFF transition is the wrong direction, not jitter.
    wrong_direction = evaluate_gate(
        _observation(delta_w=92.0),
        _inputs(model_abs_error_w=abs(92.0 - OFF_MEAN), model_sigma_w=0.0),
        clock=lambda: T0,
        thresholds=thresholds,
    )
    assert wrong_direction.rejection_reason == GateRejection.MODEL_INCONSISTENT


def test_observed_sigma_above_the_floor_keeps_its_own_width() -> None:
    thresholds = LearningThresholds(
        model_consistency_sigma=4.0, model_consistency_min_sigma_w=3.0
    )
    within = evaluate_gate(
        _observation(),
        _inputs(model_abs_error_w=35.0, model_sigma_w=10.0),
        clock=lambda: T0,
        thresholds=thresholds,
    )
    assert within.accepted is True
    beyond = evaluate_gate(
        _observation(),
        _inputs(model_abs_error_w=45.0, model_sigma_w=10.0),
        clock=lambda: T0,
        thresholds=thresholds,
    )
    assert beyond.rejection_reason == GateRejection.MODEL_INCONSISTENT


def test_zero_obs_and_no_model_are_not_treated_as_zero_width() -> None:
    thresholds = LearningThresholds()
    # No model / no prior consulted: model fields absent, never 0.0.
    no_model = evaluate_gate(
        _observation(),
        _inputs(model_abs_error_w=None, model_sigma_w=None),
        clock=lambda: T0,
        thresholds=thresholds,
    )
    assert no_model.accepted is True
    # Missing observation delta is still measurement_quality, not consistent.
    missing = evaluate_gate(
        _observation(delta_w=None),
        _inputs(model_abs_error_w=None, model_sigma_w=None),
        clock=lambda: T0,
        thresholds=thresholds,
    )
    assert missing.rejection_reason == GateRejection.MEASUREMENT_QUALITY


# --------------------------------------------------------------------------- #
# 2. Inference status counters actually advance.
# --------------------------------------------------------------------------- #


def test_status_inference_counters_start_null_zero_and_advance_after_inference() -> None:
    from tests.unit.test_placement_learning_live_path import (
        _confirmed_toggle,
        _learning_core,
        _shutdown,
    )

    core, now, _worker = _learning_core({"lamp": "ct_a"})
    try:
        assert core.health().inference_last_run_at is None
        initial = core.status()["inference"]
        assert initial["last_run_at"] is None
        assert initial["cycles"] == 0

        published = _confirmed_toggle(
            core, now, entity="light.lamp", from_state="off", to_state="on", delta_w=45.0
        )
        result = published[-1][0]
        status = core.status()["inference"]
        assert status["cycles"] == core.infer_group_calls
        assert status["cycles"] >= 1
        assert status["last_run_at"] is not None
        assert status["last_run_at"] == result.computed_at
        assert core.health().inference_last_run_at == result.computed_at
        assert core.runtime_stats()["cycles"] == status["cycles"]
    finally:
        _shutdown(core)


# --------------------------------------------------------------------------- #
# 3. Estimate model attribution when the active prior was consulted.
# --------------------------------------------------------------------------- #


def _operator() -> Any:
    topology = FakeTopology.from_tree({"Main": {"Circuit A": {}}})
    mapping = FakeMapping.from_pairs({("device", "tv"): "Circuit A"})
    return fake_operator(
        topology, mapping, ("Main", "Circuit A"), (("device", "tv"),), at=T0
    )


def _group(sub_events: list[SubEvent]) -> EventGroup:
    return EventGroup(
        group_id="grp-6feb3a22aba4cc02",
        revision=1,
        status=EventGroupStatus.CONFIRMED,
        opened_at=T0,
        closed_at=T0,
        sub_events=sub_events,
        reader_deltas=[
            ReaderDelta(
                reader_id="Circuit A",
                delta_w=100.0,
                sigma_w=1.0,
                completeness="complete",
                evidence_ref=EvidenceRef(kind="observation", id="Circuit A"),
            )
        ],
        versions=VT,
    )


def _event_group(*, from_state: str = "off", to_state: str = "on") -> tuple[EventGroup, dict, dict]:
    event = HAEvent.make(
        entity_id="light.tv",
        observed_at=T0,
        received_at=T0,
        from_state=from_state,
        to_state=to_state,
        attributes_delta={"brightness": 100},
        linked=True,
    )
    sub = SubEvent(
        sub_event_id="se-1",
        kind=SubEventKind.HA_STATE,
        ref=EvidenceRef(kind="ha_event", id=event.event_id),
        observed_at=T0,
        timestamp_uncertainty_s=0.0,
    )
    return (
        _group([sub]),
        {event.event_id: (("device", "tv"),)},
        {event.event_id: event},
    )


def _residual() -> FakeResidual:
    return FakeResidual(
        UnknownPrior(scope_reader_id="Main", mu_w=0.0, sigma_w=50.0, lambda_u=0.25)
    )


def test_event_estimate_carries_model_version_id_when_prior_consulted() -> None:
    group, ha_subjects, ha_events = _event_group()
    models = FakeModelSet.fixed(
        {"tv": DeltaPrior(mean_w=100.0, sigma_w=5.0, sign="pos", model_version_id=MODEL_ID)}
    )
    result = infer_group(
        group,
        _operator(),
        models,
        _residual(),
        InMemoryHistory(),
        InMemoryMatchStore(),
        VT,
        lambda: T0,
        ha_subjects=ha_subjects,
        ha_events=ha_events,
    )
    estimate = next(e for e in result.device_estimates if e.subject_id == "tv")
    assert estimate.model_version_id == MODEL_ID


def test_event_estimate_model_version_id_is_null_without_a_consulted_prior() -> None:
    group, ha_subjects, ha_events = _event_group()
    empty = infer_group(
        group,
        _operator(),
        FakeModelSet.fixed({}),
        _residual(),
        InMemoryHistory(),
        InMemoryMatchStore(),
        VT,
        lambda: T0,
        ha_subjects=ha_subjects,
        ha_events=ha_events,
    )
    assert next(e for e in empty.device_estimates if e.subject_id == "tv").model_version_id is None

    # An attribute-only HA update has no transition: no transition prior is
    # consulted, so even a subject with an active model is not stamped.
    attr_event = HAEvent.make(
        entity_id="light.tv",
        observed_at=T0,
        received_at=T0,
        from_state="on",
        to_state="on",
        attributes_delta={"brightness": 50},
        linked=True,
    )
    attr_sub = SubEvent(
        sub_event_id="se-attr",
        kind=SubEventKind.HA_ATTRIBUTE,
        ref=EvidenceRef(kind="ha_event", id=attr_event.event_id),
        observed_at=T0,
        timestamp_uncertainty_s=0.0,
    )
    models = FakeModelSet.fixed(
        {"tv": DeltaPrior(mean_w=100.0, sigma_w=5.0, sign="pos", model_version_id=MODEL_ID)}
    )
    attr = infer_group(
        _group([attr_sub]),
        _operator(),
        models,
        _residual(),
        InMemoryHistory(),
        InMemoryMatchStore(),
        VT,
        lambda: T0,
        ha_subjects={attr_event.event_id: (("device", "tv"),)},
        ha_events={attr_event.event_id: attr_event},
    )
    assert next(e for e in attr.device_estimates if e.subject_id == "tv").model_version_id is None


def test_steady_estimate_carries_model_version_id_when_level_prior_consulted() -> None:
    class _Established:
        def identities(self):
            return {}

        def groups(self):
            return {}

    readings = {
        "Main": HeldReading(value=100.0, held_since=T0, last_confirmed_at=T0, state="held"),
        "Circuit A": HeldReading(value=100.0, held_since=T0, last_confirmed_at=T0, state="held"),
    }
    models = FakeModelSet.fixed(
        {"tv": DeltaPrior(mean_w=100.0, sigma_w=5.0, sign="pos", model_version_id=MODEL_ID)}
    )
    result = infer_steady(
        readings, _operator(), models, _residual(), _Established(), VT, lambda: T0
    )
    assert next(e for e in result.device_estimates if e.subject_id == "tv").model_version_id == MODEL_ID


def test_inference_status_persists_and_restores_on_restart() -> None:
    from wattmosaic_engine.config import EngineConfig
    from wattmosaic_engine.main import EngineCore

    from tests.unit.test_placement_learning_live_path import (
        _confirmed_toggle,
        _learning_core,
        _shutdown,
    )

    core, now, _worker = _learning_core({"lamp": "ct_a"})
    try:
        published = _confirmed_toggle(
            core, now, entity="light.lamp", from_state="off", to_state="on", delta_w=45.0
        )
        result = published[-1][0]
        assert core.db.get_state("inference_status") == {
            "last_run_at": result.computed_at.isoformat(),
            "cycles": core.cycles,
        }
        fresh = EngineCore(
            EngineConfig(database_path=":memory:", ha_token="x"),
            core.db,
            clock=lambda: now[0],
        )
        fresh._load_inference_status()
        assert fresh.inference_last_run_at == result.computed_at
        assert fresh.cycles == core.cycles
    finally:
        _shutdown(core)

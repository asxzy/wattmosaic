"""Item 99: missing reader evidence must never become a learned 0.0 W delta.

Live dev.27 shape (sanitised fixture, no live DB read): a CONFIRMED event group
opened by an unrelated toilet-light HA event, with the theater's only mapped
reader ``refoss_main_panel_lights_ct1`` reporting a *missing* delta
(``delta_w=None, completeness="missing"``).  The theater was untouched and had
no HA event in the group.

Inference nevertheless admitted the untouched theater because its model had a
finite prediction (``_has_model_support``), solved an unconstrained column to
its lower-bound filler ``0.0 W`` and published it as identifiable/proposed.
The gate accepted the synthetic observation, the worker fitted
``transition_delta.delta {median 0.0, mad 0.0, n 1}`` and promoted it into
theater model v4.

These failing-first tests pin:

* the untouched theater gets no numeric estimate, never ``0.0 W``, and no
  ``proposed`` match when its reader delta is missing;
* an observation whose contributing reader delta is missing is not built and
  is rejected by the gate as ``measurement_quality`` (never confirmed);
* a genuinely measured ``0.0 W`` delta on complete reader evidence still
  infers, builds, passes the gate and remains learnable;
* fitting/promoting real theater observations plus a legacy synthetic zero
  row does not emit a ``transition_delta.delta`` prior;
* an existing v4 spec's degenerate zero-mean/zero-MAD ``delta`` prior is
  neutralised while real ON/OFF priors remain usable.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from wattmosaic_engine.contracts import (
    DeltaPrior,
    DeviceEstimate,
    EstimateStatus,
    EventGroup,
    EventGroupStatus,
    EvidenceRef,
    FixedSpec,
    HAEvent,
    IdentifiabilityStatus,
    InferenceMethod,
    JointInferenceResult,
    LearningObservation,
    LevelStat,
    ModelBasis,
    ModelClass,
    PowerLevelV3,
    PowerModelVersion,
    ReaderDelta,
    SubEvent,
    SubEventKind,
    VersionTriple,
)
from wattmosaic_engine.inference.orchestrator import infer_group
from wattmosaic_engine.learning.incremental import fit_batch, fit_incremental
from wattmosaic_engine.learning.observations import build_observations
from wattmosaic_engine.learning.sample_filter import GateInputs, evaluate_gate
from wattmosaic_engine.learning.worker import InlineExecutor, LearningWorker
from wattmosaic_engine.models.prediction import transition_prior_for_spec
from wattmosaic_engine.models.registry import DatabaseModelRepository, Registry
from wattmosaic_engine.residual.reader_residual import UnknownPrior
from wattmosaic_engine.storage.database import Database

from tests.support.fakes import (
    FakeMapping,
    FakeModelSet,
    FakeResidual,
    FakeTopology,
    InMemoryHistory,
    InMemoryMatchStore,
    fake_operator,
)

T0 = datetime(2026, 12, 27, 9, 37, 19, tzinfo=UTC)
VT = VersionTriple(
    topology_version_id="topo-1066",
    mapping_version_id="map-243",
    model_set_id="mset-f56826f4fce2",
)
THEATER = "dev_auto_media_room_basement_theater_pot_lights"
TOILET = "dev_basement_bathroom_toilet_light"
CT1 = "refoss_main_panel_lights_ct1"
L1 = "refoss_main_panel_l1"
FURNACE = "refoss_furnace"
BIDET = "refoss_bidet"


def _ha_sub(event: HAEvent, sub_id: str = "se-ha") -> SubEvent:
    return SubEvent(
        sub_event_id=sub_id,
        kind=SubEventKind.HA_STATE,
        ref=EvidenceRef(kind="ha_event", id=event.event_id),
        observed_at=event.observed_at,
        timestamp_uncertainty_s=0.0,
    )


def _reader_sub(reader: str, at: datetime = T0) -> SubEvent:
    return SubEvent(
        sub_event_id=f"se-{reader}",
        kind=SubEventKind.READER_STEP,
        ref=EvidenceRef(kind="event_evidence", id=f"evd-{reader}"),
        observed_at=at,
        timestamp_uncertainty_s=2.0,
    )


def _live_shape() -> tuple[
    EventGroup, Any, FakeModelSet, FakeResidual, dict[str, Any], dict[str, Any]
]:
    topology = FakeTopology.from_tree({L1: {}, CT1: {}, FURNACE: {}, BIDET: {}})
    mapping = FakeMapping.from_pairs({("device", THEATER): CT1})
    readers = (L1, CT1, FURNACE, BIDET)
    subjects = (("device", THEATER),)
    operator = fake_operator(topology, mapping, readers, subjects, at=T0)

    event = HAEvent.make(
        entity_id="light.basement_bathroom_basement_bathroom_toilet_pot_lights",
        observed_at=T0,
        received_at=T0,
        from_state="off",
        to_state="on",
        linked=True,
    )
    group = EventGroup(
        group_id="grp-6835237631546cf3",
        revision=4,
        status=EventGroupStatus.CONFIRMED,
        opened_at=T0,
        closed_at=T0 + timedelta(seconds=20),
        sub_events=[
            _ha_sub(event),
            _reader_sub(FURNACE),
            _reader_sub(L1),
            _reader_sub(BIDET),
        ],
        reader_deltas=[
            ReaderDelta(
                reader_id=CT1,
                delta_w=None,
                sigma_w=None,
                completeness="missing",
                evidence_ref=None,
            ),
            ReaderDelta(
                reader_id=L1,
                delta_w=76.844,
                sigma_w=2.0,
                completeness="complete",
                evidence_ref=EvidenceRef(kind="observation", id=L1),
            ),
            ReaderDelta(
                reader_id=FURNACE,
                delta_w=-342.661,
                sigma_w=5.0,
                completeness="complete",
                evidence_ref=EvidenceRef(kind="observation", id=FURNACE),
            ),
            ReaderDelta(
                reader_id=BIDET,
                delta_w=-4.039,
                sigma_w=0.5,
                completeness="complete",
                evidence_ref=EvidenceRef(kind="observation", id=BIDET),
            ),
        ],
        versions=VT,
    )
    models = FakeModelSet.fixed(
        {
            THEATER: DeltaPrior(
                mean_w=91.746,
                sigma_w=0.262,
                sign="pos",
                model_version_id="mdl-theater-4",
            )
        }
    )
    residual = FakeResidual(
        UnknownPrior(scope_reader_id=L1, mu_w=0.0, sigma_w=50.0, lambda_u=0.25)
    )
    ha_events = {event.event_id: event}
    # The unrelated toilet-light HA event is not linked to any operator subject.
    ha_subjects: dict[str, Any] = {}
    return group, operator, models, residual, ha_events, ha_subjects


# --------------------------------------------------------------------------- #
# Inference: untouched theater must not get lower-bound filler 0.0 W.
# --------------------------------------------------------------------------- #


def test_live_shape_untouched_theater_never_gets_fabricated_zero() -> None:
    group, operator, models, residual, ha_events, ha_subjects = _live_shape()
    result = infer_group(
        group,
        operator,
        models,
        residual,
        InMemoryHistory(),
        InMemoryMatchStore(),
        VT,
        lambda: T0,
        ha_subjects=ha_subjects,
        ha_events=ha_events,
    )

    theater = next(
        (e for e in result.device_estimates if e.subject_id == THEATER), None
    )
    if theater is not None:
        assert theater.point_w is None
        assert theater.status == EstimateStatus.UNKNOWN
        assert theater.identifiability != IdentifiabilityStatus.IDENTIFIABLE

    # No device at all gets a fabricated zero/non-positive point here.
    for estimate in result.device_estimates:
        assert estimate.point_w is None or estimate.point_w > 0.0

    # HB §7.1: the candidate stays visible, but never as a proposed match.
    candidate = next(
        (c for c in result.candidates if c.subject_id == THEATER), None
    )
    assert candidate is not None
    match = result.matches.get(candidate.candidate_id)
    assert str(getattr(match, "value", match)) not in {
        "proposed",
        "provisional",
        "confirmed",
    }


def test_event_driven_candidate_on_missing_reader_is_not_identifiable() -> None:
    """Even with HA event evidence, an unmeasured reader column publishes None."""
    topology = FakeTopology.from_tree({L1: {}, CT1: {}, FURNACE: {}, BIDET: {}})
    mapping = FakeMapping.from_pairs({("device", THEATER): CT1})
    operator = fake_operator(
        topology,
        mapping,
        (L1, CT1, FURNACE, BIDET),
        (("device", THEATER),),
        at=T0,
    )
    event = HAEvent.make(
        entity_id="light.basement_theater",
        observed_at=T0,
        received_at=T0,
        from_state="off",
        to_state="on",
        linked=True,
    )
    group = EventGroup(
        group_id="grp-missing-reader-event",
        revision=1,
        status=EventGroupStatus.CONFIRMED,
        opened_at=T0,
        closed_at=T0,
        sub_events=[_ha_sub(event), _reader_sub(L1)],
        reader_deltas=[
            ReaderDelta(
                reader_id=CT1,
                delta_w=None,
                sigma_w=None,
                completeness="missing",
            ),
            ReaderDelta(
                reader_id=L1,
                delta_w=12.0,
                sigma_w=1.0,
                completeness="complete",
                evidence_ref=EvidenceRef(kind="observation", id=L1),
            ),
        ],
        versions=VT,
    )
    result = infer_group(
        group,
        operator,
        FakeModelSet.fixed({}),
        FakeResidual(
            UnknownPrior(scope_reader_id=L1, mu_w=0.0, sigma_w=50.0, lambda_u=0.25)
        ),
        InMemoryHistory(),
        InMemoryMatchStore(),
        VT,
        lambda: T0,
        ha_subjects={event.event_id: (("device", THEATER),)},
        ha_events={event.event_id: event},
    )
    theater = next(
        (e for e in result.device_estimates if e.subject_id == THEATER), None
    )
    assert theater is None or (
        theater.point_w is None
        and theater.status == EstimateStatus.UNKNOWN
        and theater.identifiability != IdentifiabilityStatus.IDENTIFIABLE
    )


# --------------------------------------------------------------------------- #
# Learning observations and gate: missing reader evidence is not a zero delta.
# --------------------------------------------------------------------------- #


def _live_learning_result_and_group() -> tuple[JointInferenceResult, EventGroup]:
    group, operator, models, residual, ha_events, ha_subjects = _live_shape()
    result = infer_group(
        group,
        operator,
        models,
        residual,
        InMemoryHistory(),
        InMemoryMatchStore(),
        VT,
        lambda: T0,
        ha_subjects=ha_subjects,
        ha_events=ha_events,
    )
    return result, group


def test_missing_reader_evidence_produces_no_learnable_observation() -> None:
    result, group = _live_learning_result_and_group()
    observations = build_observations(result, group, VT, clock=lambda: T0)
    assert observations == []


def test_runtime_gate_rejects_legacy_synthetic_zero_row_as_measurement_quality() -> None:
    from tests.unit.test_placement_learning_live_path import (
        _learning_core,
        _shutdown,
    )

    core, _now, worker = _learning_core({"lamp": "ct_a"})
    try:
        versions = core.version_service.current()
        group = EventGroup(
            group_id="grp-legacy-synthetic-zero",
            revision=4,
            status=EventGroupStatus.CONFIRMED,
            opened_at=T0,
            closed_at=T0,
            sub_events=[],
            reader_deltas=[
                ReaderDelta(
                    reader_id="ct_a",
                    delta_w=None,
                    sigma_w=None,
                    completeness="missing",
                )
            ],
            versions=versions,
        )
        synthetic = LearningObservation(
            observation_id="obs-legacy-synthetic-zero",
            subject_kind="device",
            subject_id="lamp",
            endpoint_id="ct_a",
            event_group_ref=EvidenceRef(
                kind="event_group", id=group.group_id
            ),
            transition="delta",
            attributes={
                "event_group_status": "confirmed",
                "method": "joint_delta",
                "model_set_id": versions.model_set_id,
                "revision": 4,
                "topology_version_id": versions.topology_version_id,
            },
            delta_w=0.0,
            level_w=None,
            status="confirmed",
            rejection_reason=None,
            identifiability=IdentifiabilityStatus.IDENTIFIABLE,
            basis=ModelBasis.DELTA,
            created_at=T0,
        )
        estimate = DeviceEstimate(
            subject_kind="device",
            subject_id="lamp",
            point_w=0.0,
            bounds={},
            status=EstimateStatus.ESTIMATED,
            identifiability=IdentifiabilityStatus.IDENTIFIABLE,
            method=InferenceMethod.JOINT_DELTA,
            confidence={},
            source_reader_ids=["ct_a"],
            evidence_refs=[],
            versions=versions,
            updated_at=T0,
        )
        result = JointInferenceResult(
            event_group_id=group.group_id,
            event_group_revision=4,
            status=EventGroupStatus.CONFIRMED,
            device_estimates=[estimate],
            group_estimates=[],
            unknown_estimates=[],
            candidates=[],
            matches={},
            residual_w_by_reader={},
            versions=versions,
            computed_at=T0,
        )
        accepted = core._record_learning_observations(  # noqa: SLF001
            [synthetic],
            group=group,
            result=result,
            bundle={},
        )
        assert accepted == []
        rows = core.db.repos.learning.observations("lamp")
        assert len(rows) == 1
        assert rows[0]["status"] == "rejected"
        assert rows[0]["rejection_reason"] == "measurement_quality"
        assert worker.dirty_subjects == ()
    finally:
        _shutdown(core)


def test_genuinely_measured_zero_delta_still_infers_and_learns() -> None:
    topology = FakeTopology.from_tree({"main": {"ct": {}}})
    mapping = FakeMapping.from_pairs({("device", "lamp"): "ct"})
    operator = fake_operator(
        topology, mapping, ("main", "ct"), (("device", "lamp"),), at=T0
    )
    event = HAEvent.make(
        entity_id="light.lamp",
        observed_at=T0,
        received_at=T0,
        from_state="off",
        to_state="on",
        linked=True,
    )
    group = EventGroup(
        group_id="grp-real-zero",
        revision=1,
        status=EventGroupStatus.CONFIRMED,
        opened_at=T0,
        closed_at=T0,
        sub_events=[_ha_sub(event)],
        reader_deltas=[
            ReaderDelta(
                reader_id="ct",
                delta_w=0.0,
                sigma_w=1.0,
                completeness="complete",
                evidence_ref=EvidenceRef(kind="observation", id="ct"),
            )
        ],
        versions=VT,
    )
    result = infer_group(
        group,
        operator,
        FakeModelSet.fixed({}),
        FakeResidual(
            UnknownPrior(scope_reader_id="main", mu_w=0.0, sigma_w=50.0, lambda_u=0.25)
        ),
        InMemoryHistory(),
        InMemoryMatchStore(),
        VT,
        lambda: T0,
        ha_subjects={event.event_id: (("device", "lamp"),)},
        ha_events={event.event_id: event},
    )
    estimate = next(e for e in result.device_estimates if e.subject_id == "lamp")
    assert estimate.point_w == pytest.approx(0.0)
    assert estimate.status == EstimateStatus.ESTIMATED
    assert estimate.identifiability == IdentifiabilityStatus.IDENTIFIABLE

    observations = build_observations(result, group, VT, clock=lambda: T0)
    assert observations
    assert all(o.delta_w == pytest.approx(0.0) for o in observations)
    decision = evaluate_gate(
        observations[0],
        GateInputs(
            group_status=EventGroupStatus.CONFIRMED,
            measurement_quality_ok=True,
        ),
        clock=lambda: T0,
    )
    assert decision.accepted is True

    # A genuinely measured zero stays learnable for the FIXED fitter.
    spec = fit_batch(observations, ModelClass.FIXED)
    assert "delta" in spec.transition_delta
    assert spec.transition_delta["delta"].median_w == pytest.approx(0.0)


# --------------------------------------------------------------------------- #
# Promotion: legacy synthetic zero row must not enter the learned spec.
# --------------------------------------------------------------------------- #


def _theater_real_observations() -> list[LearningObservation]:
    rows = [
        ("grp-real-1", "on", 91.746),
        ("grp-real-2", "off", -91.011),
        ("grp-real-3", "on", 91.500),
        ("grp-real-4", "off", -91.200),
        ("grp-real-5", "on", 91.800),
        ("grp-real-6", "off", -91.011),
        ("grp-real-7", "on", 91.746),
        ("grp-real-8", "off", -91.300),
        ("grp-real-9", "on", 92.008),
    ]
    out: list[LearningObservation] = []
    for index, (group_id, transition, delta_w) in enumerate(rows):
        out.append(
            LearningObservation(
                observation_id=f"obs-theater-real-{index:02d}",
                subject_kind="device",
                subject_id=THEATER,
                endpoint_id=CT1,
                event_group_ref=EvidenceRef(kind="event_group", id=group_id),
                transition=transition,
                attributes={},
                delta_w=delta_w,
                level_w=None,
                status="confirmed",
                rejection_reason=None,
                identifiability=IdentifiabilityStatus.IDENTIFIABLE,
                basis=ModelBasis.DELTA,
                created_at=T0 + timedelta(minutes=index),
            )
        )
    return out


def _legacy_synthetic_zero_observation() -> LearningObservation:
    return LearningObservation(
        observation_id="obs-legacy-synthetic-zero",
        subject_kind="device",
        subject_id=THEATER,
        endpoint_id=CT1,
        event_group_ref=EvidenceRef(
            kind="event_group", id="grp-legacy-synthetic-zero"
        ),
        transition="delta",
        attributes={
            "event_group_status": "confirmed",
            "gate_note": "gate:confirmed",
            "method": "joint_delta",
            "model_set_id": VT.model_set_id,
            "revision": 4,
            "topology_version_id": VT.topology_version_id,
        },
        delta_w=0.0,
        level_w=None,
        status="confirmed",
        rejection_reason=None,
        identifiability=IdentifiabilityStatus.IDENTIFIABLE,
        basis=ModelBasis.DELTA,
        created_at=T0 + timedelta(hours=2),
    )


def test_fitters_ignore_legacy_synthetic_zero_delta_row() -> None:
    mixed = [*_theater_real_observations(), _legacy_synthetic_zero_observation()]
    batch = fit_batch(mixed, ModelClass.FIXED)
    incremental_obs = [
        o.model_copy(update={"attributes": {**o.attributes}})
        for o in mixed
    ]
    incremental = fit_incremental(incremental_obs, ModelClass.FIXED)
    for spec in (batch, incremental):
        assert "delta" not in spec.transition_delta
        assert spec.transition_delta["on"].median_w == pytest.approx(91.746, abs=0.5)
        assert spec.transition_delta["off"].median_w == pytest.approx(-91.011, abs=0.5)


def test_worker_promotes_clean_theater_model_without_synthetic_delta_prior(
    tmp_path: Any,
) -> None:
    db = Database(tmp_path / "theater-clean.db")
    try:
        repo = db.repos.learning
        for obs in [
            *_theater_real_observations(),
            _legacy_synthetic_zero_observation(),
        ]:
            assert repo.put_observation(obs) is True
        registry = Registry(DatabaseModelRepository(db), clock=lambda: T0)
        registry.refresh()
        worker = LearningWorker(
            repo,
            registry=registry,
            executor=InlineExecutor(),
            clock=lambda: T0,
        )
        ids = [
            row["observation_id"]
            for row in repo.observations(THEATER, status="confirmed")
        ]
        assert worker.submit(ids) == 1
        report = worker.drain()
        stats = report.trained[0]
        assert stats.promoted is True, stats.reason
        version = registry.active_version(THEATER)
        assert version is not None
        assert isinstance(version.spec, FixedSpec)
        assert "delta" not in version.spec.transition_delta
        assert version.spec.transition_delta["on"].median_w == pytest.approx(
            91.746, abs=0.5
        )
        assert version.spec.transition_delta["off"].median_w == pytest.approx(
            -91.011, abs=0.5
        )
        assert stats.observations_used == len(_theater_real_observations())
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# Existing v4 degenerate prior is neutralised; real ON/OFF priors survive.
# --------------------------------------------------------------------------- #


def _theater_v4_version() -> PowerModelVersion:
    return PowerModelVersion(
        version_id="mdl-dev_auto_media_room_basement_theater_pot_lights-4",
        subject_kind="device",
        subject_id=THEATER,
        number=4,
        model_class=ModelClass.FIXED,
        basis=ModelBasis.DELTA,
        spec=FixedSpec(
            levels={
                PowerLevelV3.ACTIVE: LevelStat(
                    median_w=91.746, mad_w=0.262, n=5
                ),
                PowerLevelV3.OFF: LevelStat(
                    median_w=-91.667, mad_w=0.080, n=4
                ),
            },
            transition_delta={
                "delta": LevelStat(median_w=0.0, mad_w=0.0, n=1),
                "on": LevelStat(median_w=91.746, mad_w=0.262, n=5),
                "off": LevelStat(median_w=-91.667, mad_w=0.080, n=4),
            },
        ),
        evidence_refs=[
            EvidenceRef(kind="observation", id=f"obs-{i:02d}") for i in range(10)
        ],
        trainer_version="l6-worker",
        created_at=T0,
    )


def test_degenerate_zero_width_delta_prior_is_neutralised() -> None:
    version = _theater_v4_version()
    assert transition_prior_for_spec(version, "delta", {}) is None
    on_prior = transition_prior_for_spec(version, "on", {})
    off_prior = transition_prior_for_spec(version, "off", {})
    assert on_prior is not None
    assert on_prior.mean_w == pytest.approx(91.746)
    assert off_prior is not None
    assert off_prior.mean_w == pytest.approx(-91.667)

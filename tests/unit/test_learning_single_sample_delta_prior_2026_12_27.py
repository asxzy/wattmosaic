"""Item 103 (dev.29 fix C): a single-observation transition prior must not reject
a valid opposite-direction step.

Live dev.28 shape (sanitised fixture, no live DB read): the theater light was
trained from ONE confirmed ``transition=delta`` observation with
``delta_w = +9.8995``.  The fitter emitted
``transition_delta.delta {median_w 9.8995, mad_w 0.0, n 1}``, and
``transition_prior`` returned a ``DeltaPrior(9.8995, sigma 0.0)``.  The next
opposite-direction step (``delta_w = -9.914``, still ``transition=delta``) was
then rejected ``model_inconsistent``: the gate width floored at 3 W, tolerance
= 4 x 3 = 12 W, error ``|-9.914 - 9.8995| = 19.81 W > 12 W``.

A single observation carries no width and no evidence of repeatability, so it
must never become a hard model-consistency prior (for ``delta`` OR ``on``/
``off``).  Real learned on/off priors with enough samples stay consultable and
still reject genuinely inconsistent steps; the legacy synthetic zero prior
``{0, 0, n}`` stays neutralised for every count.

These failing-first tests pin:

* fitting from a single confirmed ``delta_w = +9.8995`` produces no usable
  transition prior (raw stat emission is unchanged; consumption is guarded);
* an existing v5-shaped row's one-sample delta no longer rejects the valid
  ``delta_w = -9.914`` observation through the real runtime gate, while its
  real on/off priors remain usable;
* a legitimate model with real on/off priors still rejects out-of-tolerance
  and wrong-direction steps as ``model_inconsistent``;
* ``n == 1`` on/off transition priors are NOT hard priors, while ``n == 2``
  becomes usable;
* legacy zero-delta ``{0, 0, n}`` stays neutralised, and a real zero-MAD
  nonzero prior with enough samples stays usable;
* a degenerate one-sample prior is safe at prediction time (registry lookup,
  ``expected_response`` and replay's stored-model view).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import numpy as np
import pytest
from wattmosaic_engine.contracts import (
    DeviceEstimate,
    EstimateStatus,
    EventGroup,
    EventGroupStatus,
    EvidenceRef,
    FixedSpec,
    IdentifiabilityStatus,
    InferenceMethod,
    JointInferenceResult,
    LearningObservation,
    LevelStat,
    ModelBasis,
    ModelClass,
    PowerLevelV3,
    PowerModelVersion,
    PredictionStatus,
    ReaderDelta,
    VersionTriple,
)
from wattmosaic_engine.inference.temporal import expected_response
from wattmosaic_engine.learning.incremental import fit_batch, fit_incremental
from wattmosaic_engine.models.fixed import FixedPowerModel
from wattmosaic_engine.models.numeric import is_usable_transition_prior
from wattmosaic_engine.models.prediction import transition_prior_for_spec
from wattmosaic_engine.models.registry import DatabaseModelRepository, Registry
from wattmosaic_engine.runtime.interfaces import PredictionContext
from wattmosaic_engine.storage.database import Database

T0 = datetime(2026, 12, 27, 17, 48, 56, tzinfo=UTC)
SUBJECT = "dev_auto_media_room_basement_theater_pot_lights"
CT1 = "refoss_main_panel_lights_ct1"


def _obs(
    *,
    transition: str = "delta",
    delta_w: float = 9.8995,
    subject: str = SUBJECT,
    index: int = 0,
    attrs: dict[str, Any] | None = None,
) -> LearningObservation:
    return LearningObservation(
        observation_id=f"obs-{subject[-8:]}-{index:02d}",
        subject_kind="device",
        subject_id=subject,
        endpoint_id=CT1,
        event_group_ref=EvidenceRef(kind="event_group", id=f"grp-{subject[-8:]}-{index:02d}"),
        transition=transition,
        attributes=dict(attrs or {}),
        delta_w=delta_w,
        level_w=None,
        status="confirmed",
        rejection_reason=None,
        identifiability=IdentifiabilityStatus.IDENTIFIABLE,
        basis=ModelBasis.DELTA,
        created_at=T0 + timedelta(minutes=index),
    )


def _version(spec: FixedSpec, *, subject_id: str = SUBJECT, version_id: str = "mdl-test-1") -> PowerModelVersion:
    return PowerModelVersion(
        version_id=version_id,
        subject_kind="device",
        subject_id=subject_id,
        number=1,
        model_class=ModelClass.FIXED,
        basis=ModelBasis.DELTA,
        spec=spec,
        evidence_refs=[EvidenceRef(kind="observation", id="obs-test")],
        trainer_version="test",
        created_at=T0,
    )


def _theater_v5_version() -> PowerModelVersion:
    """The live v5 shape: real on/off priors plus one-sample ``delta``."""
    return PowerModelVersion(
        version_id="mdl-dev_auto_media_room_basement_theater_pot_lights-5",
        subject_kind="device",
        subject_id=SUBJECT,
        number=5,
        model_class=ModelClass.FIXED,
        basis=ModelBasis.DELTA,
        spec=FixedSpec(
            levels={
                PowerLevelV3.ACTIVE: LevelStat(median_w=91.746, mad_w=0.262, n=5),
            },
            transition_delta={
                "delta": LevelStat(median_w=9.8995, mad_w=0.0, n=1),
                "on": LevelStat(median_w=91.746, mad_w=0.262, n=5),
                "off": LevelStat(median_w=-91.667, mad_w=0.080, n=4),
            },
        ),
        evidence_refs=[
            EvidenceRef(kind="observation", id=f"obs-v5-{i:02d}") for i in range(11)
        ],
        trainer_version="l6-worker",
        created_at=T0,
    )


def _tick_registry(db: Database) -> Registry:
    now = [T0]

    def tick() -> datetime:
        now[0] += timedelta(seconds=1)
        return now[0]

    return Registry(DatabaseModelRepository(db), clock=tick)


# --------------------------------------------------------------------------- #
# 1. A single confirmed delta observation yields no usable transition prior.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("fitter", ["batch", "incremental", "fixed"])
def test_single_confirmed_delta_fit_has_no_usable_transition_prior(fitter: str) -> None:
    obs = _obs(transition="delta", delta_w=9.8995, attrs={"reader_delta_complete": True})
    if fitter == "batch":
        spec = fit_batch([obs], ModelClass.FIXED)
    elif fitter == "incremental":
        spec = fit_incremental([obs], ModelClass.FIXED)
    else:
        spec = FixedPowerModel().fit([obs]).spec
    assert isinstance(spec, FixedSpec)

    # Raw emission is preserved (the observation really was measured) ...
    raw = spec.transition_delta["delta"]
    assert raw.median_w == pytest.approx(9.8995)
    assert raw.mad_w == pytest.approx(0.0)
    assert raw.n == 1
    # ... but a one-sample zero-width statistic is never a consistency prior.
    assert is_usable_transition_prior(raw) is False
    version = _version(spec)
    assert transition_prior_for_spec(version, "delta", {}) is None
    assert FixedPowerModel(spec).transition_prior("delta") is None


# --------------------------------------------------------------------------- #
# 2. Live v5 shape: degenerate delta ignored, real on/off priors preserved.
# --------------------------------------------------------------------------- #


def test_v5_single_sample_delta_is_unusable_while_real_on_off_priors_stay() -> None:
    version = _theater_v5_version()
    assert transition_prior_for_spec(version, "delta", {}) is None
    assert FixedPowerModel(version.spec).transition_prior("delta") is None

    for transition, mean_w, sigma_w in (
        ("on", 91.746, 0.262),
        ("off", -91.667, 0.080),
    ):
        prior = transition_prior_for_spec(version, transition, {})
        assert prior is not None
        assert prior.mean_w == pytest.approx(mean_w)
        assert prior.sigma_w == pytest.approx(sigma_w)
        direct = FixedPowerModel(version.spec).transition_prior(transition)
        assert direct is not None
        assert direct.mean_w == pytest.approx(mean_w)
        assert direct.sigma_w == pytest.approx(sigma_w)


def _record_gate_observation(
    core: Any,
    *,
    transition: str,
    delta_w: float,
    observation_id: str,
) -> list[Any]:
    """Run one observation through the real runtime gate (incl. check 7)."""
    versions = core.version_service.current()
    group = EventGroup(
        group_id=f"grp-{observation_id}",
        revision=1,
        status=EventGroupStatus.CONFIRMED,
        opened_at=T0,
        closed_at=T0,
        sub_events=[],
        reader_deltas=[
            ReaderDelta(
                reader_id="ct_a",
                delta_w=delta_w,
                sigma_w=1.0,
                completeness="complete",
                evidence_ref=EvidenceRef(kind="observation", id="ct_a"),
            )
        ],
        versions=versions,
    )
    observation = LearningObservation(
        observation_id=observation_id,
        subject_kind="device",
        subject_id="lamp",
        endpoint_id="ct_a",
        event_group_ref=EvidenceRef(kind="event_group", id=group.group_id),
        transition=transition,
        attributes={
            "event_group_status": "confirmed",
            "method": "joint_delta",
            "model_set_id": versions.model_set_id,
            "revision": 1,
            "topology_version_id": versions.topology_version_id,
            "reader_delta_complete": True,
        },
        delta_w=delta_w,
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
        point_w=delta_w,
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
        event_group_revision=1,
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
    return core._record_learning_observations(  # noqa: SLF001 - audited publish path
        [observation], group=group, result=result, bundle={}
    )


def _activate_v5_shape(core: Any, *, subject_id: str = "lamp") -> PowerModelVersion:
    version = _theater_v5_version().model_copy(
        update={"subject_id": subject_id, "version_id": f"mdl-{subject_id}-5"}
    )
    core.model_registry_v3.propose(version, reason="dev.28 v5 shape")
    core.model_registry_v3.activate(version.version_id, reason="test")
    return version


def test_v5_single_sample_delta_does_not_reject_opposite_direction_step() -> None:
    from tests.unit.test_placement_learning_live_path import _learning_core, _shutdown

    core, _now, _worker = _learning_core({"lamp": "ct_a"})
    try:
        _activate_v5_shape(core)
        # The v5 one-sample delta prior must not be consulted; its real on/off
        # priors remain available.
        assert core.model_registry_v3.transition_prior("lamp", "delta", {}) is None
        assert core.model_registry_v3.transition_prior("lamp", "on", {}) is not None
        assert core.model_registry_v3.transition_prior("lamp", "off", {}) is not None

        accepted = _record_gate_observation(
            core,
            transition="delta",
            delta_w=-9.914,
            observation_id="obs-off-opposite",
        )
        assert len(accepted) == 1
        rows = core.db.repos.learning.observations("lamp")
        assert len(rows) == 1
        assert rows[0]["status"] == "confirmed"
        assert rows[0]["rejection_reason"] is None
        assert rows[0]["delta_w"] == pytest.approx(-9.914)
    finally:
        _shutdown(core)


# --------------------------------------------------------------------------- #
# 3. Real learned on/off priors still reject genuinely inconsistent steps.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("transition", "delta_w"),
    [
        ("on", 60.0),  # 31.75 W from the 91.746 W ON mean (> 4 x 3 W floor)
        ("off", 92.0),  # wrong direction for the -91.667 W OFF prior
    ],
)
def test_real_learned_on_off_priors_still_reject_inconsistent_steps(
    transition: str, delta_w: float
) -> None:
    from tests.unit.test_placement_learning_live_path import _learning_core, _shutdown

    core, _now, _worker = _learning_core({"lamp": "ct_a"})
    try:
        _activate_v5_shape(core)
        accepted = _record_gate_observation(
            core,
            transition=transition,
            delta_w=delta_w,
            observation_id=f"obs-bad-{transition}",
        )
        assert accepted == []
        rows = core.db.repos.learning.observations("lamp")
        assert len(rows) == 1
        assert rows[0]["status"] == "rejected"
        assert rows[0]["rejection_reason"] == "model_inconsistent"
    finally:
        _shutdown(core)


# --------------------------------------------------------------------------- #
# 4. n == 1 on/off priors are covered by the same minimum-sample rule.
# --------------------------------------------------------------------------- #


def test_single_on_observation_on_prior_is_not_a_hard_consistency_prior() -> None:
    one = [_obs(transition="on", delta_w=45.0, index=0)]
    specs_one = [
        fit_batch(one, ModelClass.FIXED),
        fit_incremental(one, ModelClass.FIXED),
        FixedPowerModel().fit(one).spec,
    ]
    for spec in specs_one:
        stat = spec.transition_delta["on"]
        assert stat.n == 1
        assert is_usable_transition_prior(stat) is False
        version = _version(spec)
        assert transition_prior_for_spec(version, "on", {}) is None
        assert FixedPowerModel(spec).transition_prior("on") is None

    # A second independent observation makes the prior usable (the raw MAD is
    # positive here; zero-MAD real priors with n >= 2 stay usable too).
    two = [
        _obs(transition="on", delta_w=45.0, index=0),
        _obs(transition="on", delta_w=46.0, index=1),
    ]
    specs_two = [
        fit_batch(two, ModelClass.FIXED),
        fit_incremental(two, ModelClass.FIXED),
        FixedPowerModel().fit(two).spec,
    ]
    for spec in specs_two:
        stat = spec.transition_delta["on"]
        assert stat.n == 2
        assert is_usable_transition_prior(stat) is True
        version = _version(spec)
        prior = transition_prior_for_spec(version, "on", {})
        assert prior is not None
        assert prior.mean_w == pytest.approx(45.5)
        assert prior.sigma_w == pytest.approx(stat.mad_w)
        direct = FixedPowerModel(spec).transition_prior("on")
        assert direct is not None
        assert direct.mean_w == pytest.approx(45.5)
        assert direct.sigma_w == pytest.approx(stat.mad_w)


# --------------------------------------------------------------------------- #
# 5. Legacy synthetic zero-delta stays neutralised for any count.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("n", [1, 5])
def test_legacy_zero_delta_prior_stays_neutralised_while_real_zero_mad_off_stays(
    n: int,
) -> None:
    spec = FixedSpec(
        levels={PowerLevelV3.ACTIVE: LevelStat(median_w=91.746, mad_w=0.262, n=5)},
        transition_delta={
            "delta": LevelStat(median_w=0.0, mad_w=0.0, n=n),
            "on": LevelStat(median_w=91.746, mad_w=0.262, n=5),
            "off": LevelStat(median_w=-91.667, mad_w=0.0, n=4),
        },
    )
    version = _version(spec)
    assert transition_prior_for_spec(version, "delta", {}) is None
    assert FixedPowerModel(spec).transition_prior("delta") is None

    # A real learned zero-MAD prior from enough observations stays consultable:
    # the dev.25 gate width floor handles its jitter tolerance.
    off = transition_prior_for_spec(version, "off", {})
    assert off is not None
    assert off.mean_w == pytest.approx(-91.667)
    assert off.sigma_w == pytest.approx(0.0)
    direct = FixedPowerModel(spec).transition_prior("off")
    assert direct is not None
    assert direct.mean_w == pytest.approx(-91.667)


# --------------------------------------------------------------------------- #
# 6. Prediction-time use of a degenerate prior stays safe.
# --------------------------------------------------------------------------- #


def test_degenerate_single_sample_prior_is_safe_at_prediction_time(tmp_path: Any) -> None:
    db_path = tmp_path / "v5-prediction.db"
    db = Database(db_path)
    try:
        registry = _tick_registry(db)
        version = _theater_v5_version()
        registry.propose(version, reason="v5 shape")
        registry.activate(version.version_id, reason="test")
        registry.refresh()

        # Reload from the persisted row too: the stored v5 JSON is unchanged
        # and the code-side guard neutralises its one-sample delta.
        reloaded = _tick_registry(db)
        reloaded.refresh()
        assert reloaded.active_version(SUBJECT) is not None
        assert reloaded.transition_prior(SUBJECT, "delta", {}) is None

        # The learned ACTIVE level is still predictable; only the one-sample
        # transition prior is withheld.
        prediction = registry.predict(
            SUBJECT, PredictionContext(at=T0, level=PowerLevelV3.ACTIVE)
        )
        assert prediction.mean_w == pytest.approx(91.746)
        window = expected_response(
            SUBJECT, "delta", {}, np.array([0.0, 1.0, 2.0]), models=registry
        )
        assert window.source == "unknown"
        assert window.mean_w is None
        assert window.sigma_w is None
    finally:
        db.close()


def test_replay_view_skips_degenerate_single_sample_transition_prior(
    tmp_path: Any,
) -> None:
    from wattmosaic_engine.replay import _model_set_from_db, _open_ro

    db_path = tmp_path / "replay-v5.db"
    db = Database(db_path)
    try:
        registry = _tick_registry(db)
        degenerate = _theater_v5_version().model_copy(
            update={
                "subject_id": "degenerate",
                "version_id": "mdl-degenerate-5",
                "spec": FixedSpec(
                    transition_delta={
                        "delta": LevelStat(median_w=9.8995, mad_w=0.0, n=1),
                    }
                ),
            }
        )
        real = _theater_v5_version().model_copy(
            update={
                "subject_id": "real",
                "version_id": "mdl-real-5",
                "spec": FixedSpec(
                    transition_delta={
                        "on": LevelStat(median_w=91.746, mad_w=0.262, n=5),
                    }
                ),
            }
        )
        registry.propose(degenerate, reason="v5 degenerate")
        registry.activate(degenerate.version_id, reason="test")
        registry.propose(real, reason="real")
        registry.activate(real.version_id, reason="test")
        triple = VersionTriple(
            topology_version_id="topo-1",
            mapping_version_id="map-1",
            model_set_id=str(registry.model_set_id),
        )
    finally:
        db.close()

    conn = _open_ro(db_path)
    try:
        models = _model_set_from_db(conn, triple)
    finally:
        conn.close()
    assert models.transition_prior("degenerate", "delta", {}) is None
    view = models.predict(
        "degenerate", PredictionContext(at=T0, level=PowerLevelV3.ACTIVE)
    )
    assert view.status == PredictionStatus.UNKNOWN
    assert view.mean_w is None
    real_prior = models.transition_prior("real", "on", {})
    assert real_prior is not None
    assert real_prior.mean_w == pytest.approx(91.746)
    assert real_prior.sigma_w == pytest.approx(0.262)

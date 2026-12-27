"""Item 94: one wrong-watt outlier observation must not block a clean FIXED model.

Live dev.24 fixture (sanitised; no live DB read): the basement theater pot
lights has a confirmed direct mapping to ``refoss_main_panel_lights_ct1`` and
seven confirmed observations across five independent event groups:

* ``-91.747`` W x2 (``grp-0106c41e0708a1ff``, off, 2026-12-26T20:18Z)
* ``+91.484`` W x2 (``grp-99efcabcced18125``, on, 2026-12-27T00:58Z)
* ``+208.124`` W x1 (``grp-cc50faabc12b69a1``, on, 2026-12-27T02:52Z) -- the
  coincident-load outlier: the group's CT step was a combined multi-light step
  (~+92 W light + ~+116 W sibling light on the same circuit), not this light's
  own ~92 W step.
* ``+92.008`` W x1 (``grp-6f2681c23d32baa7``, on, 2026-12-27T03:47Z)
* ``-91.587`` W x1 (``grp-d6b4ee3271f3f983``, off, 2026-12-27T03:49Z)

The FIXED fitter is already robust (median/MAD) and learns ``active = 91.746 W``
and ``off = -91.747 W``.  The six clean rows match within ~0.26 W; the one
outlier is predicted 91.746 W (error 116.38 W), which drags the *mean* relative
MAE to 0.1547 -- just over the 0.15 design criterion -- and blocks promotion
with ``per_class_criterion_failed:fixed_relative_mae:0.155>0.15``.

The fix is a bounded-fraction robust FIXED validation criterion, not a uniform
threshold loosening: a candidate is accepted when at least 75 % of its frozen
observations are inliers within the existing 15 % relative tolerance (and the
overall relative MAE is not absurd), so one wrong-watt row among at least four
clean rows cannot block a clean model, while genuinely scattered evidence,
two-or-more wrong rows, or 50 % wrong evidence still fail.  The mean metrics
(``relative_mae``, ``max_error``, ``mae``, ``rmse``) stay honest and reported
unchanged.

These tests use pure in-memory fixtures only: no live DB, no live HA.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from wattmosaic_engine.backend import WattMosaicBackend
from wattmosaic_engine.contracts import (
    EvidenceRef,
    IdentifiabilityStatus,
    LearningObservation,
    ModelBasis,
    ModelClass,
)
from wattmosaic_engine.learning.incremental import IncrementalAccumulator
from wattmosaic_engine.learning.promotion import candidate_promotability
from wattmosaic_engine.learning.validation import (
    ClassCriteria,
    evaluate_frozen,
    per_class_accepts,
)
from wattmosaic_engine.learning.worker import InlineExecutor, LearningWorker
from wattmosaic_engine.models.registry import DatabaseModelRepository, Registry
from wattmosaic_engine.storage.database import Database

T0 = datetime(2026, 12, 26, 20, 18, 4, tzinfo=UTC)
POT_LIGHTS = "dev_auto_media_room_basement_theater_pot_lights"
POT_LIGHTS_ENDPOINT = "refoss_main_panel_lights_ct1"

#: Exact live 5-group / 7-row fixture.  (group, transition, delta_w, offset)
DEV24_ROWS: tuple[tuple[str, str, float, timedelta], ...] = (
    ("grp-0106c41e0708a1ff", "off", -91.74699732083236, timedelta(0)),
    ("grp-0106c41e0708a1ff", "off", -91.74699732083236, timedelta(seconds=30)),
    ("grp-99efcabcced18125", "on", 91.48400000000004, timedelta(hours=4, minutes=40)),
    ("grp-99efcabcced18125", "on", 91.48400000000004, timedelta(hours=4, minutes=40, seconds=30)),
    ("grp-cc50faabc12b69a1", "on", 208.12350000000012, timedelta(hours=6, minutes=34)),
    ("grp-6f2681c23d32baa7", "on", 92.00800000000004, timedelta(hours=7, minutes=29)),
    ("grp-d6b4ee3271f3f983", "off", -91.587, timedelta(hours=7, minutes=31)),
)


def _obs(
    index: int,
    *,
    group: str,
    transition: str,
    delta_w: float | None,
    subject: str = POT_LIGHTS,
    endpoint: str = POT_LIGHTS_ENDPOINT,
    at: datetime | None = None,
) -> LearningObservation:
    return LearningObservation(
        observation_id=f"obs-{subject[-8:]}-{index:04d}",
        subject_kind="device",
        subject_id=subject,
        endpoint_id=endpoint,
        event_group_ref=EvidenceRef(kind="event_group", id=group),
        transition=transition,
        attributes={},
        delta_w=delta_w,
        level_w=None,
        status="confirmed",
        rejection_reason=None,
        identifiability=IdentifiabilityStatus.IDENTIFIABLE,
        basis=ModelBasis.DELTA,
        created_at=at or (T0 + timedelta(minutes=index)),
    )


def _theater_dev24_observations() -> list[LearningObservation]:
    return [
        _obs(
            index,
            group=group,
            transition=transition,
            delta_w=delta,
            at=T0 + offset,
        )
        for index, (group, transition, delta, offset) in enumerate(DEV24_ROWS)
    ]


def _clean_observations(count: int = 7, delta: float = 92.0) -> list[LearningObservation]:
    # Row 0 and 1 share one group; the rest are separate events -> 6 groups for 7 rows.
    groups = ["grp-clean-0", "grp-clean-0"] + [f"grp-clean-{i}" for i in range(2, count)]
    return [
        _obs(i, group=groups[i], transition="on", delta_w=delta + (i % 2) * 0.1)
        for i in range(count)
    ]


def _scattered_observations() -> list[LearningObservation]:
    deltas = [10.0, 100.0, 190.0, 300.0, 500.0]
    return [
        _obs(i, group=f"grp-noisy-{i}", transition="on", delta_w=delta)
        for i, delta in enumerate(deltas)
    ]


def _worker_and_registry(db: Database) -> tuple[LearningWorker, Registry]:
    registry = Registry(DatabaseModelRepository(db), clock=lambda: T0)
    registry.refresh()
    worker = LearningWorker(
        db.repos.learning,
        registry=registry,
        executor=InlineExecutor(),
        clock=lambda: T0,
    )
    return worker, registry


def _backend(db: Database | None, worker: LearningWorker | None = None) -> WattMosaicBackend:
    backend = WattMosaicBackend(database=db, learning_enabled=True)
    backend.attach_learning_worker(worker or LearningWorker(db, executor=InlineExecutor()))
    return backend


def _fixed_metrics(spec, observations):
    return evaluate_frozen(spec, observations, ModelClass.FIXED)


# --------------------------------------------------------------------------- #
# The exact live dev.24 fixture promotes; its honesty is preserved.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("permutation", [
    list(range(7)),
    [6, 5, 4, 3, 2, 1, 0],
    [4, 0, 6, 2, 5, 1, 3],
])
def test_dev24_theater_pot_lights_fixture_promotes_a_model(
    tmp_path: Path,
    permutation: list[int],
) -> None:
    rows = _theater_dev24_observations()
    shuffled = [rows[i] for i in permutation]
    db = Database(tmp_path / f"dev24-{permutation[0]}.db")
    try:
        repo = db.repos.learning
        for observation in shuffled:
            assert repo.put_observation(observation) is True

        readiness = repo.promotion_readiness(required_events=5)
        assert readiness is not None
        entry = readiness["subjects"][0]
        assert entry["subject_id"] == POT_LIGHTS
        assert entry["confirmed_observations"] == 7
        assert entry["independent_events"] == 5
        assert entry["ready"] is True

        worker, registry = _worker_and_registry(db)
        ids = [row["observation_id"] for row in repo.observations(POT_LIGHTS, status="confirmed")]
        assert worker.submit(ids) == 1
        report = worker.drain()

        stats = report.trained[0]
        assert stats.subject_id == POT_LIGHTS
        assert stats.observations_used == 7
        assert stats.promoted is True, stats.reason
        assert stats.reason == "promoted"
        assert stats.version_id is not None
        assert stats.model_set_id is not None
        assert stats.model_set_id != "mset-e3b0c44298fc"

        versions = registry.versions(POT_LIGHTS)
        assert len(versions) == 1
        candidate = versions[0]
        assert str(getattr(candidate.model_class, "value", candidate.model_class)) == "FIXED"
        assert candidate.spec.levels[next(iter(candidate.spec.levels))].median_w == pytest.approx(
            91.746, abs=0.5
        )
        off = candidate.spec.transition_delta.get("off")
        assert off is not None and off.median_w == pytest.approx(-91.747, abs=0.5)

        status = worker.status()
        assert status["active_models"] == 1
        assert status["model_set_id"] != "mset-e3b0c44298fc"
        assert status["last_report"]["trained"][0]["promoted"] is True
        assert status["last_report"]["trained"][0]["reason"] == "promoted"

        learning = _backend(db, worker).learning_status()
        readiness_after = learning["promotion_readiness"]
        assert readiness_after["ready_count"] == 0
        assert readiness_after["awaiting_count"] == 0
        assert readiness_after["subjects"][0]["has_active_model"] is True
        assert readiness_after["subjects"][0]["reason"] == "active_model"
    finally:
        db.close()


def test_dev24_fixture_metrics_stay_honest_about_the_outlier() -> None:
    rows = _theater_dev24_observations()
    accumulator = IncrementalAccumulator(ModelClass.FIXED)
    for observation in rows:
        accumulator.update(observation)
    evaluation = _fixed_metrics(accumulator.spec(), rows)

    # Mean metrics are not hidden: the single wrong-watt row is reported.
    assert evaluation.metrics["n"] == 7.0
    assert evaluation.metrics["relative_mae"] == pytest.approx(0.1547, abs=0.001)
    assert evaluation.metrics["max_error"] == pytest.approx(116.3775, abs=0.05)
    assert evaluation.metrics["outlier_count"] == 1.0
    assert evaluation.metrics["inlier_fraction"] == pytest.approx(6 / 7)
    assert evaluation.metrics["robust_relative_mae"] == pytest.approx(0.0014, abs=0.001)
    assert evaluation.metrics["level_ci_width_ratio"] < 0.20

    accepts, reason = per_class_accepts(ModelClass.FIXED, evaluation.metrics)
    assert accepts is True, reason
    assert reason == "fixed_criteria_met"


# --------------------------------------------------------------------------- #
# Genuinely bad evidence stays blocked; bounded fraction is not a loophole.
# --------------------------------------------------------------------------- #


def test_scattered_observations_stay_blocked() -> None:
    rows = _scattered_observations()
    accumulator = IncrementalAccumulator(ModelClass.FIXED)
    for observation in rows:
        accumulator.update(observation)
    spec = accumulator.spec()
    evaluation = _fixed_metrics(spec, rows)
    accepts, reason = per_class_accepts(ModelClass.FIXED, evaluation.metrics)
    assert accepts is False
    assert reason.startswith("fixed_")
    ok, why = candidate_promotability(rows)
    assert ok is False
    assert why.startswith("per_class_criterion_failed:")


def test_two_outliers_among_seven_stay_blocked() -> None:
    rows = _clean_observations(7)
    # Two are wildly wrong (grid scale); 5/7 clean is only 71 % < 75 %.
    rows[0] = rows[0].model_copy(update={"delta_w": 420.0})
    rows[1] = rows[1].model_copy(update={"delta_w": 380.0})
    accumulator = IncrementalAccumulator(ModelClass.FIXED)
    for observation in rows:
        accumulator.update(observation)
    evaluation = _fixed_metrics(accumulator.spec(), rows)
    accepts, reason = per_class_accepts(ModelClass.FIXED, evaluation.metrics)
    assert accepts is False, reason


def test_half_outliers_stay_blocked() -> None:
    rows = _clean_observations(6)
    for i in range(3):
        rows[i] = rows[i].model_copy(update={"delta_w": 300.0 + i * 25.0})
    accumulator = IncrementalAccumulator(ModelClass.FIXED)
    for observation in rows:
        accumulator.update(observation)
    evaluation = _fixed_metrics(accumulator.spec(), rows)
    accepts, _ = per_class_accepts(ModelClass.FIXED, evaluation.metrics)
    assert accepts is False


def test_all_wrong_observations_stay_blocked() -> None:
    rows = [
        _obs(i, group=f"grp-bad-{i}", transition="on", delta_w=value)
        for i, value in enumerate([15.0, 215.0, 415.0, 615.0, 815.0])
    ]
    accumulator = IncrementalAccumulator(ModelClass.FIXED)
    for observation in rows:
        accumulator.update(observation)
    evaluation = _fixed_metrics(accumulator.spec(), rows)
    accepts, _ = per_class_accepts(ModelClass.FIXED, evaluation.metrics)
    assert accepts is False


def test_one_close_but_wrong_observation_still_blocks_at_15_percent() -> None:
    """A uniform ~17 % error on every scoreable row is not rescued by trimming."""
    rows = [
        _obs(i, group=f"grp-high-{i // 2}", transition="on", delta_w=100.0)
        for i in range(7)
    ]
    accumulator = IncrementalAccumulator(ModelClass.FIXED)
    for observation in rows:
        accumulator.update(observation)
    # Force the learned level 20 % low: like a mis-fitted model, every row is wrong.
    from wattmosaic_engine.contracts import FixedSpec, LevelStat, PowerLevelV3

    wrong = FixedSpec(
        levels={PowerLevelV3.ACTIVE: LevelStat(median_w=80.0, mad_w=0.1, n=7)},
        transition_delta={"on": LevelStat(median_w=80.0, mad_w=0.1, n=7)},
    )
    evaluation = _fixed_metrics(wrong, rows)
    accepts, reason = per_class_accepts(ModelClass.FIXED, evaluation.metrics)
    assert accepts is False, reason
    assert "fixed" in reason


def test_dev23_off_level_bug_still_fails_after_the_robust_rule() -> None:
    """Keep the dev.23 fixture: scoring OFF against ACTIVE (0.857) must still fail."""
    from wattmosaic_engine.contracts import FixedSpec, LevelStat, PowerLevelV3

    rows = [
        _obs(0, group="g-on", transition="on", delta_w=92.1),
        _obs(1, group="g-on2", transition="on", delta_w=92.1),
        _obs(2, group="g-on3", transition="on", delta_w=92.1),
        _obs(3, group="g-off", transition="off", delta_w=-91.587),
        _obs(4, group="g-off2", transition="off", delta_w=-91.587),
        _obs(5, group="g-off3", transition="off", delta_w=-91.587),
    ]
    buggy = FixedSpec(
        levels={PowerLevelV3.ACTIVE: LevelStat(median_w=92.0, mad_w=0.1, n=3)},
    )
    evaluation = _fixed_metrics(buggy, rows)
    accepts, reason = per_class_accepts(ModelClass.FIXED, evaluation.metrics)
    assert accepts is False
    assert "fixed_" in reason


def test_dev23_fixed_fixture_still_promotes() -> None:
    rows = [
        _obs(0, group="g-on", transition="on", delta_w=92.1),
        _obs(1, group="g-on2", transition="on", delta_w=92.1),
        _obs(2, group="g-on3", transition="on", delta_w=92.1),
        _obs(3, group="g-off", transition="off", delta_w=-91.587),
        _obs(4, group="g-off2", transition="off", delta_w=-91.587),
        _obs(5, group="g-off3", transition="off", delta_w=-91.587),
    ]
    ok, why = candidate_promotability(rows)
    assert ok is True, why


def test_majority_clean_with_one_severe_outlier_promotes() -> None:
    rows = _clean_observations(7)
    rows[3] = rows[3].model_copy(update={"delta_w": 333.0})
    ok, why = candidate_promotability(rows)
    assert ok is True, why


def test_robust_rule_is_order_independent() -> None:
    rows = _theater_dev24_observations()
    acc_a = IncrementalAccumulator(ModelClass.FIXED)
    for observation in rows:
        acc_a.update(observation)
    acc_b = IncrementalAccumulator(ModelClass.FIXED)
    for observation in reversed(rows):
        acc_b.update(observation)
    metrics_a = _fixed_metrics(acc_a.spec(), rows).metrics
    metrics_b = _fixed_metrics(acc_b.spec(), reversed(rows)).metrics
    assert metrics_a["relative_mae"] == pytest.approx(metrics_b["relative_mae"])
    assert metrics_a["outlier_count"] == metrics_b["outlier_count"] == 1.0
    assert metrics_a["robust_relative_mae"] == pytest.approx(metrics_b["robust_relative_mae"])
    assert per_class_accepts(ModelClass.FIXED, metrics_a)[0] is True
    assert per_class_accepts(ModelClass.FIXED, metrics_b)[0] is True


def test_fixed_robust_criteria_are_explicit_and_not_a_threshold_loosening() -> None:
    criteria = ClassCriteria()
    assert criteria.fixed_max_relative_mae == 0.15
    assert criteria.fixed_max_outlier_fraction < 0.5
    assert criteria.fixed_max_outlier_fraction == pytest.approx(0.25)
    # The inlier fit is still held to the original 15 % relative criterion and
    # the bit-for-bit threshold is untouched (no uniform loosening).
    assert criteria.fixed_max_relative_mae == 0.15


def test_absent_and_empty_evidence_is_unavailable_not_fabricated() -> None:
    evaluation = evaluate_frozen(None, [], ModelClass.FIXED)
    assert evaluation.metrics["n"] == 0.0
    assert "no_scorable_evidence" in evaluation.notes
    assert "relative_mae" not in evaluation.metrics
    assert candidate_promotability([]) == (False, "insufficient_independent_events:0<5")
    learning = _backend(None).learning_status()
    readiness = learning["promotion_readiness"]
    assert readiness["available"] is False
    assert readiness["awaiting_count"] is None
    assert readiness["ready_count"] is None
    assert readiness["blocked_count"] is None
    assert "No model version yet" not in learning["summary"]


def test_blocked_scattered_readiness_summary_and_diagnostics_are_truthful(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "blocked-scattered.db")
    try:
        repo = db.repos.learning
        for observation in _scattered_observations():
            assert repo.put_observation(observation) is True
        worker, registry = _worker_and_registry(db)
        ids = [row["observation_id"] for row in repo.observations(POT_LIGHTS)]
        assert worker.submit(ids) == 1
        report = worker.drain()
        stats = report.trained[0]
        assert stats.promoted is False
        assert stats.reason.startswith("per_class_criterion_failed:fixed_")
        assert registry.versions(POT_LIGHTS) == []

        learning = _backend(db, worker).learning_status()
        readiness = learning["promotion_readiness"]
        assert readiness["blocked_count"] == 1
        assert readiness["ready_count"] == 0
        entry = readiness["subjects"][0]
        assert entry["blocked_by_validation"] is True
        assert entry["reason"].startswith("per_class_criterion_failed:fixed_")
        assert "failed validation" in learning["summary"]
        assert "per_class_criterion_failed:fixed_" in learning["summary"]
    finally:
        db.close()

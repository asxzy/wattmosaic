"""Item 95: expose validation metrics in the worker's last_report.trained entries.

The promotion validator already computes honest frozen-evidence metrics
(``relative_mae``, ``outlier_count``, ``robust_relative_mae``, ...), but the
worker report dropped them on the floor, so the live API could not show that a
promoted model tolerated a bounded outlier or how well it validated.  These
tests assert the worker carries those computed metrics into ``last_report``
(finite values only), for both a promoted and a validation-blocked candidate,
and that a job stopped before validation carries no metrics (None, not {}).
"""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from wattmosaic_engine.contracts import (
    EvidenceRef,
    IdentifiabilityStatus,
    LearningObservation,
    ModelBasis,
    ModelClass,
)
from wattmosaic_engine.learning.incremental import IncrementalAccumulator
from wattmosaic_engine.learning.promotion import evaluate_promotion_v2
from wattmosaic_engine.learning.worker import InlineExecutor, LearningWorker
from wattmosaic_engine.models.registry import DatabaseModelRepository, Registry
from wattmosaic_engine.storage.database import Database

T0 = datetime(2026, 12, 26, 20, 18, 4, tzinfo=UTC)
POT_LIGHTS = "dev_auto_media_room_basement_theater_pot_lights"
POT_LIGHTS_ENDPOINT = "refoss_main_panel_lights_ct1"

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
    at: datetime | None = None,
) -> LearningObservation:
    return LearningObservation(
        observation_id=f"obs-{POT_LIGHTS[-8:]}-{index:04d}",
        subject_kind="device",
        subject_id=POT_LIGHTS,
        endpoint_id=POT_LIGHTS_ENDPOINT,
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


def _theater_rows() -> list[LearningObservation]:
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


def _worker(db: Database) -> tuple[LearningWorker, Registry]:
    registry = Registry(DatabaseModelRepository(db))
    registry.refresh()
    worker = LearningWorker(
        db.repos.learning,
        registry=registry,
        executor=InlineExecutor(),
        clock=lambda: T0,
    )
    return worker, registry


def test_promoted_worker_report_exposes_validation_metrics(tmp_path: Path) -> None:
    db = Database(tmp_path / "metrics-promoted.db")
    try:
        repo = db.repos.learning
        for observation in _theater_rows():
            assert repo.put_observation(observation) is True
        worker, _registry = _worker(db)
        ids = [row["observation_id"] for row in repo.observations(POT_LIGHTS, status="confirmed")]
        assert worker.submit(ids) == 1
        report = worker.drain()

        stats = report.trained[0]
        assert stats.promoted is True, stats.reason
        assert stats.validation_metrics is not None
        assert stats.validation_metrics["outlier_count"] == pytest.approx(1.0)
        assert stats.validation_metrics["relative_mae"] == pytest.approx(0.1547, abs=0.001)
        assert stats.validation_metrics["robust_relative_mae"] == pytest.approx(0.0017, abs=0.001)
        assert stats.validation_metrics["n"] == pytest.approx(7.0)

        status = worker.status()
        entry = status["last_report"]["trained"][0]
        assert entry["subject_id"] == POT_LIGHTS
        assert entry["promoted"] is True
        metrics = entry["validation_metrics"]
        assert isinstance(metrics, dict)
        assert metrics["outlier_count"] == pytest.approx(1.0)
        assert metrics["relative_mae"] == pytest.approx(0.1547, abs=0.001)
        # API report values are finite numbers only (no NaN/Infinity).
        assert all(
            isinstance(v, float) and math.isfinite(v) for v in metrics.values()
        ), metrics
    finally:
        db.close()


def test_validation_blocked_worker_report_exposes_validation_metrics(tmp_path: Path) -> None:
    db = Database(tmp_path / "metrics-blocked.db")
    try:
        repo = db.repos.learning
        for index, delta in enumerate([10.0, 100.0, 190.0, 300.0, 500.0]):
            assert repo.put_observation(
                _obs(index, group=f"grp-noisy-{index}", transition="on", delta_w=delta)
            ) is True
        worker, _registry = _worker(db)
        ids = [row["observation_id"] for row in repo.observations(POT_LIGHTS)]
        assert worker.submit(ids) == 1
        report = worker.drain()

        stats = report.trained[0]
        assert stats.promoted is False
        assert stats.reason.startswith("per_class_criterion_failed:")
        assert stats.validation_metrics is not None
        assert stats.validation_metrics["n"] == pytest.approx(5.0)
        status = worker.status()
        metrics = status["last_report"]["trained"][0]["validation_metrics"]
        assert metrics is not None
        assert metrics["n"] == pytest.approx(5.0)
        assert all(
            isinstance(v, float) and math.isfinite(v) for v in metrics.values()
        ), metrics
    finally:
        db.close()


def test_report_without_validation_carries_no_metrics(tmp_path: Path) -> None:
    db = Database(tmp_path / "metrics-none.db")
    try:
        repo = db.repos.learning
        assert repo.put_observation(
            _obs(0, group="grp-single", transition="on", delta_w=92.0)
        ) is True
        worker, _registry = _worker(db)
        ids = [row["observation_id"] for row in repo.observations(POT_LIGHTS)]
        assert worker.submit(ids) == 1
        worker.drain()

        stats = worker.drain().trained
        assert stats == ()
        status = worker.status()
        entry = status["last_report"]["trained"][0]
        assert entry["reason"] == "insufficient_independent_events:1<5"
        assert entry["validation_metrics"] is None
    finally:
        db.close()


def test_promotion_decision_carries_metrics() -> None:
    rows = _theater_rows()
    accumulator = IncrementalAccumulator(ModelClass.FIXED)
    for row in rows:
        accumulator.update(row)
    from wattmosaic_engine.contracts import PowerModelVersion

    candidate = PowerModelVersion(
        version_id=f"mdl-{POT_LIGHTS}-1",
        subject_kind="device",
        subject_id=POT_LIGHTS,
        number=1,
        model_class=ModelClass.FIXED,
        basis=ModelBasis.DELTA,
        spec=accumulator.spec(),
        trainer_version="l6-worker",
        created_at=T0,
    )
    decision = evaluate_promotion_v2(candidate, None, rows, frozen=False, clock=lambda: T0)
    assert decision.promoted is True
    assert decision.metrics["outlier_count"] == pytest.approx(1.0)
    assert decision.metrics["relative_mae"] == pytest.approx(0.1547, abs=0.001)

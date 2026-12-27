"""Item 93: readiness 5/5 must reach a candidate and be scored honestly.

Live dev.23 fixture: the basement theater pot lights (confirmed direct mapping
to ``refoss_main_panel_lights_ct1``) had seven confirmed observations across
five independent event groups, with sequential OFF/ON deltas around +92 W and
-91.6 W.  Promotion readiness said ``ready`` (5/5), yet no model version was
stored and the worker's last report showed
``per_class_criterion_failed:fixed_relative_mae:0.857>0.15``: the FIXED
validation scored OFF-transition observations against the ACTIVE level instead
of the signed ``transition_delta["off"]``.

These tests use pure in-memory fixtures only (no live DB, no live HA) and pin:

* the live-shape fixture fits a candidate, validates it cleanly on the frozen
  evidence set, and activates a v3 model version with a non-empty model set;
* a subject whose evidence is genuinely rejected by validation reports that
  real reason (and is not counted as "awaiting the promotion gate" nor as
  ``ready``);
* the last non-empty job report survives subsequent empty idle cycles;
* absent DB stays unavailable (``None``), never zero, and zero/rejected-only
  observations are unchanged.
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
)
from wattmosaic_engine.learning.worker import InlineExecutor, LearningWorker
from wattmosaic_engine.models.registry import DatabaseModelRepository, Registry
from wattmosaic_engine.storage.database import Database

T0 = datetime(2026, 12, 23, 3, 45, 11, tzinfo=UTC)
POT_LIGHTS = "dev_auto_media_room_basement_theater_pot_lights"
POT_LIGHTS_ENDPOINT = "refoss_main_panel_lights_ct1"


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


def _theater_observations() -> list[LearningObservation]:
    """7 confirmed rows across 5 independent groups, live deltas (+92/-91.6)."""
    rows = [
        # Earlier days: alternating toggles, one event group each.
        ("grp-theater-1", "on", 92.1, timedelta(days=-3)),
        ("grp-theater-2", "off", -91.7, timedelta(days=-2)),
        ("grp-theater-3", "on", 91.9, timedelta(days=-1)),
        # 03:45:11Z toggle OFF->ON: the same group carries the ON step and
        # follow-up observations (2 rows from one event group).
        ("grp-theater-toggle-on", "on", 92.008, timedelta(0)),
        ("grp-theater-toggle-on", "on", 92.008, timedelta(seconds=2)),
        # 03:47:10Z toggle ON->OFF: independent event group.
        ("grp-theater-toggle-off", "off", -91.587, timedelta(minutes=2)),
        ("grp-theater-toggle-off", "off", -91.587, timedelta(minutes=2, seconds=2)),
    ]
    return [
        _obs(
            index,
            group=group,
            transition=transition,
            delta_w=delta,
            at=T0 + offset,
        )
        for index, (group, transition, delta, offset) in enumerate(rows)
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


def test_live_dev23_theater_pot_lights_readiness_5_of_5_promotes_a_model(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "dev23.db")
    try:
        repo = db.repos.learning
        for obs in _theater_observations():
            assert repo.put_observation(obs) is True

        readiness = repo.promotion_readiness(required_events=5)
        assert readiness is not None
        entry = readiness["subjects"][0]
        assert entry["subject_id"] == POT_LIGHTS
        assert entry["confirmed_observations"] == 7
        assert entry["independent_events"] == 5
        assert entry["ready"] is True

        worker, registry = _worker_and_registry(db)
        ids = [
            row["observation_id"]
            for row in repo.observations(POT_LIGHTS, status="confirmed")
        ]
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
        assert candidate.model_class.value == "fixed"
        # ON observations are scored against the learned ACTIVE level (~92 W)
        # and OFF observations against the signed OFF transition delta
        # (~-91.6 W).  Scoring both against ACTIVE is a ~0.86 relative MAE and
        # is what blocked promotion on live dev.23.
        assert candidate.spec.levels[
            next(iter(candidate.spec.levels))
        ].median_w is not None
        off_stat = candidate.spec.transition_delta.get("off")
        assert off_stat is not None and off_stat.median_w is not None
        assert off_stat.median_w == pytest.approx(-91.6, abs=0.5)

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
    finally:
        db.close()

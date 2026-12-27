"""Live dev.22 learning diagnosis: confirmed evidence trains but promotion is gated.

The live install had confirmed ``learning_observations`` (two endpoint rows from
one event group per subject) and a working worker (``jobs_run`` 5,
``observations_consumed`` 9), but zero ``power_model_versions_v3``.  The worker
did run and fit a candidate; the DEC-32 promotion gate requires at least five
*independent confirmed events* per subject (counted by event group) and each
live subject has only 1-2.  The defect is that status said "9 trainable confirmed
observations" with no model and no reason, which implies training is imminent.

These tests pin the honest observability fix (the >= 5 gate is deliberately NOT
weakened):

* confirmed observations are consumed and the worker exposes its last report
  reason (``insufficient_independent_events:1<5``);
* learning status exposes per-subject readiness (independent event groups vs
  required 5), with the summary naming the promotion blocker when no model
  version exists yet;
* diagnostics/panel copy carries the same readiness reason;
* rejected-only, zero observations and DB errors stay honest (no fabricated
  model, counts or zeros).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from wattmosaic_engine.backend import WattMosaicBackend
from wattmosaic_engine.config.settings import EngineConfig
from wattmosaic_engine.contracts import (
    EvidenceRef,
    IdentifiabilityStatus,
    LearningObservation,
    ModelBasis,
)
from wattmosaic_engine.diagnostics.report import collect_diagnostics
from wattmosaic_engine.learning.worker import InlineExecutor, LearningWorker
from wattmosaic_engine.main import EngineCore
from wattmosaic_engine.models.registry import DatabaseModelRepository, Registry
from wattmosaic_engine.storage.database import Database

T0 = datetime(2026, 12, 26, 20, 18, 4, tzinfo=UTC)

# Names from the live diagnosis are used only as opaque subject ids in fixtures;
# no engine code reads them.
POT_LIGHTS = "dev_auto_media_room_basement_theater_pot_lights"
MOP_DRYING = "dev_auto_basement_laundry_basement_dock_mop_drying"


def _obs(
    index: int,
    *,
    subject: str = POT_LIGHTS,
    group: str = "grp-0106c41e0708a1ff",
    endpoint: str = "refoss_main_panel_lights_ct1",
    delta_w: float | None = -91.747,
    transition: str = "off",
    status: str = "confirmed",
    reason: str | None = None,
    at: datetime | None = None,
) -> LearningObservation:
    return LearningObservation(
        observation_id=f"obs-{subject[-6:]}-{status}-{index:04d}",
        subject_kind="device",
        subject_id=subject,
        endpoint_id=endpoint,
        event_group_ref=EvidenceRef(kind="event_group", id=group),
        transition=transition,
        attributes={},
        delta_w=delta_w,
        level_w=None,
        status=status,  # type: ignore[arg-type]
        rejection_reason=reason,
        identifiability=IdentifiabilityStatus.IDENTIFIABLE,
        basis=ModelBasis.DELTA,
        created_at=at or (T0 + timedelta(seconds=index)),
    )


def _backend(db: Database | None, worker: Any | None = None) -> WattMosaicBackend:
    backend = WattMosaicBackend(database=db, learning_enabled=True)
    backend.attach_learning_worker(worker or LearningWorker(db, executor=InlineExecutor()))
    return backend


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


def test_confirmed_observations_are_consumed_but_blocked_at_one_of_five(tmp_path: Path) -> None:
    db = Database(tmp_path / "dev22.db")
    try:
        repo = db.repos.learning
        # Two endpoint rows from one event group are one independent event.
        assert repo.put_observation(_obs(0, endpoint="refoss_main_panel_l1"))
        assert repo.put_observation(_obs(1))
        worker, registry = _worker_and_registry(db)

        ids = [row["observation_id"] for row in repo.observations(POT_LIGHTS, status="confirmed")]
        assert worker.submit(ids) == 1
        report = worker.drain()

        assert worker.jobs_run == 1
        assert worker.observations_consumed == 2
        assert worker.dirty_subjects == ()
        stats = report.trained[0]
        assert stats.subject_id == POT_LIGHTS
        assert stats.observations_used == 2
        assert stats.promoted is False
        assert stats.reason == "insufficient_independent_events:1<5"
        assert registry.versions(POT_LIGHTS) == []
        assert db.repos.learning.persisted_summary()["trainable_confirmed"] == 2

        # The worker status carries the actual last-cycle reason, not just counters.
        status = worker.status()
        assert status["model_set_id"] is None
        assert status["last_report"]["trained"] == [
            {
                "subject_id": POT_LIGHTS,
                "observations_used": 2,
                "promoted": False,
                "version_id": None,
                "model_set_id": None,
                "reason": "insufficient_independent_events:1<5",
                "validation_metrics": None,
            }
        ]

        backend = _backend(db, worker)
        learning = backend.learning_status()
        readiness = learning["promotion_readiness"]
        assert readiness["available"] is True
        assert readiness["required_events"] == 5
        assert readiness["awaiting_count"] == 1
        assert readiness["ready_count"] == 0
        entry = readiness["subjects"][0]
        assert entry["subject_id"] == POT_LIGHTS
        assert entry["confirmed_observations"] == 2
        assert entry["independent_events"] == 1
        assert entry["required_events"] == 5
        assert entry["remaining_events"] == 4
        assert entry["ready"] is False
        assert entry["reason"] == "insufficient_independent_events:1<5"

        # The summary states why there is no model yet instead of only counting
        # observations as "trainable".
        summary = learning["summary"]
        assert "No model version yet" in summary, summary
        assert "5 independent confirmed events" in summary, summary
        assert f"{POT_LIGHTS} 1/5" in summary, summary
    finally:
        db.close()


def test_readiness_counts_distinct_event_groups_not_rows(tmp_path: Path) -> None:
    db = Database(tmp_path / "readiness.db")
    try:
        repo = db.repos.learning
        # Two rows, one group -> 1 independent event.
        repo.put_observation(_obs(0, subject=POT_LIGHTS, group="grp-one", endpoint="ep-a"))
        repo.put_observation(_obs(1, subject=POT_LIGHTS, group="grp-one", endpoint="ep-b"))
        # Two rows in two groups -> 2.
        repo.put_observation(_obs(2, subject=MOP_DRYING, group="grp-a", endpoint="ep"))
        repo.put_observation(_obs(3, subject=MOP_DRYING, group="grp-b", endpoint="ep"))
        # Five distinct groups -> ready.
        for i in range(5):
            repo.put_observation(
                _obs(10 + i, subject="dev-ready", group=f"grp-{i}", endpoint="ep")
            )

        readiness = repo.promotion_readiness(required_events=5)
        assert readiness is not None
        assert readiness["required_events"] == 5
        by_id = {s["subject_id"]: s for s in readiness["subjects"]}
        assert by_id[POT_LIGHTS]["independent_events"] == 1
        assert by_id[POT_LIGHTS]["confirmed_observations"] == 2
        assert by_id[MOP_DRYING]["independent_events"] == 2
        assert by_id[MOP_DRYING]["remaining_events"] == 3
        assert by_id["dev-ready"]["independent_events"] == 5
        assert by_id["dev-ready"]["remaining_events"] == 0
        assert by_id["dev-ready"]["ready"] is True
        assert by_id["dev-ready"]["reason"] == "ready"
        assert readiness["ready_count"] == 1
        assert readiness["awaiting_count"] == 2
        # Highest readiness first so the summary names the most likely subject.
        assert readiness["subjects"][0]["subject_id"] == "dev-ready"
    finally:
        db.close()


def test_rejected_only_and_zero_observations_create_no_model_and_no_false_blocker(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "rejected.db")
    try:
        repo = db.repos.learning
        worker, registry = _worker_and_registry(db)

        # Zero observations: honest empty readiness, no model, no invented blocker.
        empty = _backend(db, worker).learning_status()
        assert empty["promotion_readiness"]["available"] is True
        assert empty["promotion_readiness"]["awaiting_count"] == 0
        assert empty["promotion_readiness"]["subjects"] == []
        assert "no sample has been offered yet" in empty["summary"].lower()
        assert "No model version yet" not in empty["summary"]

        # Rejected-only evidence is never queued or promoted.
        for i in range(3):
            repo.put_observation(
                _obs(i, status="rejected", reason="not_independent", delta_w=10.0)
            )
        assert repo.promotion_readiness(required_events=5)["subjects"] == []
        assert worker.submit_observations(repo.observations(POT_LIGHTS)) == 0
        worker.drain()
        assert worker.jobs_run == 0
        assert registry.versions(POT_LIGHTS) == []
        rejected = _backend(db, worker).learning_status()
        assert rejected["effective_state"] == "blocked"
        assert rejected["promotion_readiness"]["awaiting_count"] == 0
        assert "No model version yet" not in rejected["summary"]
    finally:
        db.close()


def test_promotion_readiness_is_absent_not_zero_when_database_or_table_unavailable(
    tmp_path: Path,
) -> None:
    # No database at all.
    no_db = _backend(None).learning_status()
    missing = no_db["promotion_readiness"]
    assert missing["available"] is False
    assert missing["reason"]
    assert missing["subjects"] is None
    assert missing["awaiting_count"] is None
    assert missing["ready_count"] is None
    assert "No model version yet" not in no_db["summary"]
    assert "0 subject" not in no_db["summary"]

    db = Database(tmp_path / "missing-table.db")
    try:
        db._conn.execute("DROP TABLE learning_observations")  # noqa: SLF001
        db._conn.commit()  # noqa: SLF001
        status = _backend(db).learning_status()
        absent = status["promotion_readiness"]
        assert absent["available"] is False
        assert absent["reason"]
        assert absent["subjects"] is None
        assert absent["awaiting_count"] is None
        assert "0 subject" not in status["summary"]
        assert "No model version yet" not in status["summary"]
    finally:
        db.close()


def test_diagnostics_models_surfaces_the_promotion_blocker_when_empty(tmp_path: Path) -> None:
    db = Database(tmp_path / "diagnostics.db")
    try:
        repo = db.repos.learning
        repo.put_observation(_obs(0, endpoint="ep-a"))
        repo.put_observation(_obs(1, endpoint="ep-b"))
        config = EngineConfig(
            database_path=str(tmp_path / "diagnostics.db"),
            ha_token="not-used",
        )
        core = EngineCore(config, db, clock=lambda: T0)
        report = collect_diagnostics(config=config, database=db, core=core, now=T0)

        models = report["models"]
        assert models["available"] is True
        assert models["count"] == 0
        assert models["model_set_id"] == "mset-e3b0c44298fc"
        readiness = models["promotion_readiness"]
        assert readiness["available"] is True
        assert readiness["awaiting_count"] == 1
        assert readiness["subjects"][0]["independent_events"] == 1
        reason = models["no_models_reason"]
        assert "5 independent confirmed events" in reason
        assert f"{POT_LIGHTS} 1/5" in reason
    finally:
        db.close()

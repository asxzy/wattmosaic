"""dev.39 (item 214): one learning observation per (event group, subject).

Revisions/confirmations of one event group must not append a second row for the
same subject.  An identical replay is a no-op; a later revision that genuinely
changes the observation replaces the prior row.  The same subject in a
different event group remains a separate observation.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from wattmosaic_engine.contracts import (
    EvidenceRef,
    IdentifiabilityStatus,
    LearningObservation,
    ModelBasis,
)
from wattmosaic_engine.learning.worker import InlineExecutor, LearningWorker
from wattmosaic_engine.models.registry import DatabaseModelRepository, Registry
from wattmosaic_engine.storage.database import Database

T0 = datetime(2026, 12, 29, 5, 31, 45, tzinfo=UTC)
SUBJECT = "toilet"
ENDPOINT = "ct1"


def _obs(
    obs_id: str,
    *,
    group: str = "grp-092c",
    subject: str = SUBJECT,
    endpoint: str = ENDPOINT,
    delta_w: float = -7.404,
    status: str = "confirmed",
    reason: str | None = None,
    transition: str = "off",
    at: datetime = T0,
) -> LearningObservation:
    return LearningObservation(
        observation_id=obs_id,
        subject_kind="device",
        subject_id=subject,
        endpoint_id=endpoint,
        event_group_ref=EvidenceRef(kind="event_group", id=group),
        transition=transition,
        attributes={"event_group_status": "confirmed"},
        delta_w=delta_w,
        level_w=None,
        status=status,  # type: ignore[arg-type]
        rejection_reason=reason,
        identifiability=IdentifiabilityStatus.IDENTIFIABLE,
        basis=ModelBasis.DELTA,
        created_at=at,
    )


def test_duplicate_group_subject_confirmation_reuses_existing_row(tmp_path: Path) -> None:
    db = Database(tmp_path / "dedupe.db")
    try:
        repo = db.repos.learning
        first = _obs("bc14968b05ea6b79", at=T0)
        later = _obs("69dfd28828423dc1", at=T0 + timedelta(minutes=18))
        assert repo.put_observation(first) is True
        assert repo.put_observation(later) is False
        # No second physical toggle row is appended.
        rows = repo.observations(SUBJECT)
        assert [r["observation_id"] for r in rows] == ["bc14968b05ea6b79"]
        readiness = repo.promotion_readiness(required_events=5)
        assert readiness is not None
        entry = readiness["subjects"][0]
        assert entry["confirmed_observations"] == 1
        assert entry["independent_events"] == 1
        assert repo.persisted_summary()["trainable_confirmed"] == 1
    finally:
        db.close()


def test_changed_revision_replaces_row_but_different_group_adds_one(tmp_path: Path) -> None:
    db = Database(tmp_path / "changed.db")
    try:
        repo = db.repos.learning
        assert repo.put_observation(_obs("obs-rev4", delta_w=-7.404)) is True
        # A genuinely changed revision for the same group/subject supersedes.
        assert repo.put_observation(
            _obs("obs-rev6", delta_w=-9.9945, at=T0 + timedelta(minutes=18))
        ) is True
        rows = repo.observations(SUBJECT)
        assert len(rows) == 1
        assert rows[0]["observation_id"] == "obs-rev6"
        assert rows[0]["delta_w"] == -9.9945
        # Same subject in a different event group is a separate observation.
        assert repo.put_observation(_obs("obs-other-group", group="grp-other")) is True
        assert len(repo.observations(SUBJECT)) == 2
    finally:
        db.close()


def test_rejected_duplicate_recorded_once_with_reason(tmp_path: Path) -> None:
    db = Database(tmp_path / "rejected.db")
    try:
        repo = db.repos.learning
        first = _obs(
            "rej-1", status="rejected", reason="not_independent", delta_w=-170.408
        )
        second = _obs(
            "rej-2", status="rejected", reason="not_independent", delta_w=-170.408
        )
        assert repo.put_observation(first) is True
        repo.put_observation(second)
        rows = repo.observations(SUBJECT)
        assert len(rows) == 1
        assert rows[0]["rejection_reason"] == "not_independent"
    finally:
        db.close()


def test_runtime_revision_redelivery_counts_once_and_does_not_requeue() -> None:
    from tests.unit.test_placement_learning_live_path import (
        _confirmed_toggle,
        _learning_core,
        _shutdown,
    )

    core, now, _worker = _learning_core({"lamp": "ct_a"})
    try:
        published = _confirmed_toggle(
            core,
            now,
            entity="light.lamp",
            from_state="on",
            to_state="off",
            delta_w=-7.404,
        )
        result, bundle = published[-1]
        group = bundle["group"]
        assert len(core.db.repos.learning.observations("lamp")) == 1
        seen_before = core.learning_accounting.seen

        # Same group/subject re-confirmed on a later revision with the same
        # delta: deterministic id would normally change, but it is one event.
        revised_group = group.model_copy(update={"revision": group.revision + 1})
        revised_result = result.model_copy(
            update={"event_group_revision": group.revision + 1}
        )
        observations = core._learning_observations(  # noqa: SLF001
            revised_result, revised_group, bundle
        )
        assert observations
        accepted = core._record_learning_observations(  # noqa: SLF001
            observations, group=revised_group, result=revised_result, bundle=bundle
        )
        assert accepted == []
        assert len(core.db.repos.learning.observations("lamp")) == 1
        assert core.learning_accounting.seen == seen_before
        assert core.db.repos.learning.persisted_summary()["trainable_confirmed"] == 1
    finally:
        _shutdown(core)


def test_duplicate_rows_do_not_train_twice_or_promote_again(tmp_path: Path) -> None:
    db = Database(tmp_path / "train.db")
    try:
        repo = db.repos.learning
        for index, group in enumerate([f"grp-{i}" for i in range(5)]):
            assert repo.put_observation(
                _obs(f"obs-{index}", group=group, delta_w=-7.404)
            ) is True
        # Duplicate confirmation of the first group under a new revision/id.
        repo.put_observation(_obs("obs-dup", group="grp-0", delta_w=-7.404, at=T0 + timedelta(minutes=5)))
        registry = Registry(DatabaseModelRepository(db), clock=lambda: T0)
        registry.refresh()
        worker = LearningWorker(repo, registry=registry, executor=InlineExecutor(), clock=lambda: T0)
        ids = [r["observation_id"] for r in repo.observations(SUBJECT, status="confirmed")]
        worker.submit(ids)
        report = worker.drain()
        assert report.trained[0].observations_used == 5
        assert len(registry.versions(SUBJECT)) == 1
    finally:
        db.close()

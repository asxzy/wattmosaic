"""Group-only evidence (AT-07 learning side) is never a trainable subject.

``build_group_observations`` marks a non-separable group's identified sum
``attributes["group_only"] = True`` with the group id as ``subject_id``.  The
learning worker's dirty set and restart re-derivation must ignore it: a group
id is not a device model, and training on it would fit a power model keyed by
the synthetic group id.  These tests pin the worker and the S18 repository seam.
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
from wattmosaic_engine.storage.database import Database

T0 = datetime(2026, 1, 1, tzinfo=UTC)


def _group_observation(at: datetime = T0) -> LearningObservation:
    return LearningObservation(
        observation_id="grp-obs-0001",
        subject_kind="device",
        subject_id="group-l1-l2",
        endpoint_id="group-l1-l2",
        event_group_ref=EvidenceRef(kind="event_group", id="grp-1"),
        transition="group_sum",
        attributes={"group_only": True, "member_ids": ["l1", "l2"]},
        delta_w=250.0,
        level_w=None,
        status="confirmed",
        identifiability=IdentifiabilityStatus.GROUP_IDENTIFIABLE,
        basis=ModelBasis.DELTA,
        created_at=at,
    )


def _device_observation(at: datetime = T0) -> LearningObservation:
    return LearningObservation(
        observation_id="dev-obs-0001",
        subject_kind="device",
        subject_id="dev-a",
        endpoint_id="ct_a",
        event_group_ref=EvidenceRef(kind="event_group", id="grp-2"),
        transition="on",
        attributes={},
        delta_w=45.0,
        level_w=None,
        status="confirmed",
        identifiability=IdentifiabilityStatus.IDENTIFIABLE,
        basis=ModelBasis.DELTA,
        created_at=at,
    )


def test_worker_submit_observations_ignores_group_only_rows() -> None:
    class _Source:
        def dirty_subjects(self) -> list[tuple[str, str]]:
            return []

    worker = LearningWorker(_Source(), executor=InlineExecutor(), clock=lambda: T0)
    assert worker.submit_observations([_group_observation()]) == 0
    assert worker.dirty_subjects == ()

    assert worker.submit_observations([_device_observation()]) == 1
    assert worker.dirty_subjects == (("device", "dev-a"),)


def test_worker_training_and_restart_ignore_group_only_rows(tmp_path: Path) -> None:
    db = Database(tmp_path / "group_only.db")
    try:
        repo = db.repos.learning
        assert repo.put_observation(_group_observation()) is True
        # Repository-derived dirty subjects exclude the group-only row.
        assert repo.dirty_subjects() == []

        worker = LearningWorker(repo, executor=InlineExecutor(), clock=lambda: T0)
        worker.start()
        assert worker.dirty_subjects == ()

        # A device subject on the same repository is still derived and trained.
        assert repo.put_observation(_device_observation(T0 + timedelta(seconds=1))) is True
        worker.start()
        assert worker.dirty_subjects == (("device", "dev-a"),)

        # Even if a group id were queued locally, its rows are not trainable.
        assert worker._observations_for("group-l1-l2", "device") == []  # noqa: SLF001
        report = worker.drain()
        stats = next(s for s in report.trained if s.subject_id == "dev-a")
        assert stats.observations_used == 1
        assert all(s.subject_id != "group-l1-l2" for s in report.trained)
    finally:
        db.close()

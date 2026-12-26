"""Item 74: learning status reflects persisted learning_observations.

``LearningAccounting`` is in-memory and resets on every engine restart.  A live
installation with 488 persisted observations (5 confirmed, 483 rejected) was
reported as "no sample has been offered yet" because the status only read the
since-start counters.  These tests pin the honest reporting contract:

* persisted totals by outcome, rejection reasons, newest observation time;
* absent/unavailable DB or missing table -> ``None`` + reason, never a
  fabricated zero;
* rejected-only persisted rows say how many were rejected and the dominant
  reason, and never say "no sample has been offered yet";
* in-memory counters stay available, clearly labelled ``since_start``;
* empty DB may still say no sample yet.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from wattmosaic_engine.backend import WattMosaicBackend
from wattmosaic_engine.contracts import (
    EvidenceRef,
    IdentifiabilityStatus,
    LearningObservation,
    ModelBasis,
)
from wattmosaic_engine.learning.reporting import LearningAccounting
from wattmosaic_engine.storage.database import Database

T0 = datetime(2026, 12, 26, 7, 0, 0, tzinfo=UTC)


def _obs(
    index: int,
    *,
    status: str = "rejected",
    reason: str | None = "not_independent",
    at: datetime | None = None,
    subject: str = "dev-a",
    group_only: bool = False,
) -> LearningObservation:
    return LearningObservation(
        observation_id=f"persist-{status}-{index:04d}",
        subject_kind="device",
        subject_id=subject,
        endpoint_id="ct_a",
        event_group_ref=EvidenceRef(kind="event_group", id=f"grp-{index}"),
        transition="on",
        attributes={"group_only": True} if group_only else {},
        delta_w=42.0,
        level_w=None,
        status=status,  # type: ignore[arg-type]
        rejection_reason=reason,
        identifiability=IdentifiabilityStatus.IDENTIFIABLE,
        basis=ModelBasis.DELTA,
        created_at=at or (T0 + timedelta(seconds=index)),
    )


def _backend(db: Database | None, accounting: LearningAccounting | None = None) -> WattMosaicBackend:
    backend = WattMosaicBackend(database=db, learning_enabled=True)
    backend.attach_learning_worker(SimpleNamespace(status=lambda: {"dirty_subjects": []}))
    backend.learning_accounting = accounting or LearningAccounting()
    return backend


def _db(tmp_path: Path) -> Database:
    return Database(tmp_path / "learning-persisted.db")


def test_persisted_summary_empty_db_reports_zero_not_unavailable(tmp_path: Path) -> None:
    db = _db(tmp_path)
    try:
        summary = db.repos.learning.persisted_summary()
        assert summary is not None
        assert summary["available"] is True
        assert summary["total"] == 0
        assert summary["confirmed"] == 0
        assert summary["rejected"] == 0
        assert summary["provisional"] == 0
        assert summary["group_only"] == 0
        assert summary["trainable_confirmed"] == 0
        assert summary["rejection_reasons"] == {}
        assert summary["dominant_rejection_reason"] is None
        assert summary["dominant_rejection_count"] == 0
        assert summary["newest_observation_at"] is None
    finally:
        db.close()


def test_persisted_summary_rejected_only_counts_and_dominant_reason(tmp_path: Path) -> None:
    db = _db(tmp_path)
    try:
        repo = db.repos.learning
        for i in range(3):
            assert repo.put_observation(_obs(i, reason="not_independent")) is True
        assert repo.put_observation(
            _obs(3, reason="measurement_quality", at=T0 + timedelta(minutes=30))
        ) is True
        summary = repo.persisted_summary()
        assert summary is not None
        assert summary["total"] == 4
        assert summary["confirmed"] == 0
        assert summary["rejected"] == 4
        assert summary["provisional"] == 0
        assert summary["rejection_reasons"] == {
            "not_independent": 3,
            "measurement_quality": 1,
        }
        assert summary["dominant_rejection_reason"] == "not_independent"
        assert summary["dominant_rejection_count"] == 3
        assert summary["newest_observation_at"] == (T0 + timedelta(minutes=30)).isoformat()
    finally:
        db.close()


def test_persisted_summary_mixed_outcomes_and_group_only(tmp_path: Path) -> None:
    db = _db(tmp_path)
    try:
        repo = db.repos.learning
        assert repo.put_observation(_obs(1, status="confirmed", reason=None)) is True
        assert repo.put_observation(
            _obs(2, status="confirmed", reason=None, subject="dev-b")
        ) is True
        assert repo.put_observation(_obs(3, status="provisional", reason="group_not_confirmed")) is True
        assert repo.put_observation(_obs(4, reason="not_independent")) is True
        assert repo.put_observation(
            _obs(5, status="confirmed", reason=None, subject="group-l1", group_only=True)
        ) is True
        summary = repo.persisted_summary()
        assert summary is not None
        assert summary["total"] == 5
        assert summary["confirmed"] == 3
        assert summary["trainable_confirmed"] == 2
        assert summary["rejected"] == 1
        assert summary["provisional"] == 1
        assert summary["group_only"] == 1
        assert summary["newest_observation_at"] == (T0 + timedelta(seconds=5)).isoformat()
    finally:
        db.close()


def test_persisted_summary_missing_table_is_none_not_zero(tmp_path: Path) -> None:
    db = _db(tmp_path)
    try:
        db._conn.execute("DROP TABLE learning_observations")  # noqa: SLF001
        db._conn.commit()  # noqa: SLF001
        assert db.repos.learning.persisted_summary() is None
    finally:
        db.close()


def test_learning_status_reports_persisted_rejected_only_honestly(tmp_path: Path) -> None:
    db = _db(tmp_path)
    try:
        repo = db.repos.learning
        for i in range(3):
            repo.put_observation(_obs(i, reason="not_independent"))
        backend = _backend(db)
        status = backend.learning_status()

        # Existing since-start keys stay and are explicitly labelled.
        assert status["samples_seen"] == 0
        assert status["samples_accepted"] == 0
        assert status["samples_rejected"] == 0
        assert status["counters_scope"] == "since_start"

        persisted = status["persisted"]
        assert persisted["available"] is True
        assert persisted["total"] == 3
        assert persisted["confirmed"] == 0
        assert persisted["rejected"] == 3
        assert persisted["dominant_rejection_reason"] == "not_independent"
        assert persisted["dominant_rejection_count"] == 3

        assert status["effective_state"] == "blocked"
        assert status["blocked_by"] == "observed_rejections"
        low = status["summary"].lower()
        assert "3" in low and "rejected" in low and "not_independent" in low, status["summary"]
        assert "no sample has been offered yet" not in low
    finally:
        db.close()


def test_learning_status_mixed_persisted_with_zero_in_memory_is_not_blocked(tmp_path: Path) -> None:
    db = _db(tmp_path)
    try:
        repo = db.repos.learning
        for i in range(5):
            repo.put_observation(_obs(i, status="confirmed", reason=None))
        for i in range(10):
            repo.put_observation(_obs(100 + i, reason="not_independent"))
        backend = _backend(db)
        status = backend.learning_status()
        assert status["samples_seen"] == 0
        assert status["persisted"]["total"] == 15
        assert status["persisted"]["confirmed"] == 5
        assert status["persisted"]["rejected"] == 10
        assert status["effective_state"] == "learning"
        low = status["summary"].lower()
        assert "15" in low and "5" in low and "confirmed" in low
        assert "no sample has been offered yet" not in low
    finally:
        db.close()


def test_learning_status_in_memory_counters_stay_labelled_when_persisted_exist(tmp_path: Path) -> None:
    db = _db(tmp_path)
    try:
        repo = db.repos.learning
        for i in range(12):
            repo.put_observation(_obs(i, reason="not_independent"))
        accounting = LearningAccounting()
        accounting.record(False, "measurement_quality")
        backend = _backend(db, accounting)
        status = backend.learning_status()
        assert status["samples_seen"] == 1
        assert status["samples_rejected"] == 1
        assert status["rejection_reasons"] == {"measurement_quality": 1}
        assert status["counters_scope"] == "since_start"
        assert status["effective_state"] == "blocked"
        assert status["blocked_by"] == "observed_rejections"
        assert status["persisted"]["total"] == 12
        assert status["persisted"]["dominant_rejection_reason"] == "not_independent"
    finally:
        db.close()


def test_learning_status_empty_db_may_say_none_yet(tmp_path: Path) -> None:
    db = _db(tmp_path)
    try:
        status = _backend(db).learning_status()
        assert status["persisted"]["available"] is True
        assert status["persisted"]["total"] == 0
        assert status["effective_state"] == "learning"
        assert "no sample has been offered yet" in status["summary"].lower()
    finally:
        db.close()


def test_learning_status_without_database_reports_unavailable_not_zero() -> None:
    status = _backend(None).learning_status()
    persisted = status["persisted"]
    assert persisted["available"] is False
    assert persisted["reason"]
    assert persisted["total"] is None
    assert persisted["confirmed"] is None
    assert persisted["rejected"] is None
    assert persisted["provisional"] is None
    assert "no sample has been offered yet" not in status["summary"].lower()


def test_learning_status_missing_table_reports_unavailable_not_zero(tmp_path: Path) -> None:
    db = _db(tmp_path)
    try:
        db._conn.execute("DROP TABLE learning_observations")  # noqa: SLF001
        db._conn.commit()  # noqa: SLF001
        status = _backend(db).learning_status()
        persisted = status["persisted"]
        assert persisted["available"] is False
        assert persisted["reason"]
        assert persisted["total"] is None
        assert persisted["confirmed"] is None
        assert persisted["rejected"] is None
        assert "no sample has been offered yet" not in status["summary"].lower()
    finally:
        db.close()


def test_backend_status_and_summary_expose_persisted_block(tmp_path: Path) -> None:
    db = _db(tmp_path)
    try:
        db.repos.learning.put_observation(_obs(1, reason="not_independent"))
        backend = _backend(db)
        payload = backend.status()
        assert payload["learning_status"]["persisted"]["total"] == 1
        assert payload["learning_status"]["persisted"]["rejected"] == 1
        assert payload["learning_effective_state"] == "blocked"
    finally:
        db.close()


def _observation_row(summary: dict[str, Any]) -> None:  # pragma: no cover - typing helper
    _ = summary

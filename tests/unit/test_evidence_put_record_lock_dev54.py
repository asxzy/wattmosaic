"""dev.54 gate pin: EvidenceRepository.put_record must hold the shared DB lock.

``put_record`` runs ``BEGIN IMMEDIATE ... COMMIT`` on the same sqlite
connection every other repository shares.  Without ``with self._lock:`` a
concurrent user of that connection can have a transaction open when
``put_record`` issues its ``BEGIN IMMEDIATE``, yielding
``cannot start a transaction within a transaction`` (or the
``sqlite3.DatabaseError: no more rows available`` seen in the dev.54 gate run).

The race is reproduced deterministically: thread B holds ``db._lock`` with an
open ``BEGIN IMMEDIATE`` transaction until thread A is inside ``put_record``;
before the fix A raises immediately, after the fix A waits for the lock and
the record lands.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from datetime import UTC, datetime

import pytest
from wattmosaic_engine.contracts import (
    EventGroupStatus,
    EventInferenceRecord,
    JointInferenceResult,
    VersionTriple,
)
from wattmosaic_engine.storage.database import Database
from wattmosaic_engine.storage.repositories.evidence import EvidenceRepository

T0 = datetime(2026, 12, 30, 9, 0, 0, tzinfo=UTC)
VT = VersionTriple(
    topology_version_id="topo-1",
    mapping_version_id="map-1",
    model_set_id="mset-1",
)


def _record(record_id: str = "rec-lock-1", group: str = "grp-lock") -> EventInferenceRecord:
    result = JointInferenceResult(
        event_group_id=group,
        event_group_revision=1,
        status=EventGroupStatus.CONFIRMED,
        device_estimates=[],
        group_estimates=[],
        unknown_estimates=[],
        candidates=[],
        matches={},
        residual_w_by_reader={},
        versions=VT,
        computed_at=T0,
    )
    return EventInferenceRecord(
        record_id=record_id,
        event_group_id=group,
        interpretation_revision=1,
        previous_record_id=None,
        result=result,
        reason="initial",
        created_at=T0,
    )


def test_put_record_waits_for_concurrent_transaction_on_shared_connection(tmp_path) -> None:
    db = Database(tmp_path / "lock.db")
    evidence = EvidenceRepository(db)
    try:
        in_transaction = threading.Event()
        release = threading.Event()

        def holder() -> None:
            with db._lock:
                db._conn.execute("BEGIN IMMEDIATE")
                in_transaction.set()
                assert release.wait(timeout=5.0)
                db._conn.execute("COMMIT")

        thread = threading.Thread(target=holder, daemon=True)
        thread.start()
        assert in_transaction.wait(timeout=5.0)

        error: list[BaseException] = []

        def writer() -> None:
            try:
                evidence.put_record(_record())
            except BaseException as exc:  # noqa: BLE001 - surfaced to the test
                error.append(exc)

        writer_thread = threading.Thread(target=writer, daemon=True)
        writer_thread.start()
        # Give the writer time to reach put_record while the transaction is open.
        time.sleep(0.25)
        release.set()
        thread.join(timeout=5.0)
        writer_thread.join(timeout=5.0)

        assert not thread.is_alive()
        assert not writer_thread.is_alive()
        assert error == [], f"put_record raised during concurrent transaction: {error!r}"
        rows = db._conn.execute(
            "SELECT record_id FROM event_inference_records WHERE record_id=?",
            ("rec-lock-1",),
        ).fetchall()
        assert [row[0] for row in rows] == ["rec-lock-1"]
        assert not db._conn.in_transaction
    finally:
        db.close()


def test_put_record_duplicate_rolls_back_cleanly_and_next_write_succeeds(tmp_path) -> None:
    db = Database(tmp_path / "dup.db")
    evidence = EvidenceRepository(db)
    try:
        evidence.put_record(_record("rec-dup-1", "grp-dup"))
        with pytest.raises(sqlite3.IntegrityError):
            evidence.put_record(_record("rec-dup-1", "grp-dup"))
        assert not db._conn.in_transaction, "failed put_record left a transaction open"
        evidence.put_record(_record("rec-dup-2", "grp-dup-2"))
        rows = db._conn.execute(
            "SELECT record_id FROM event_inference_records ORDER BY record_id",
        ).fetchall()
        assert [row[0] for row in rows] == ["rec-dup-1", "rec-dup-2"]
        assert not db._conn.in_transaction
    finally:
        db.close()

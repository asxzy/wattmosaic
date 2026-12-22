"""Compressed payloads at rest for the two dominant growth columns.

``inference_snapshots.payload_json`` and ``event_evidence.samples_json`` are
the largest derived payloads the engine writes (~100 MB/day and ~30 MB/day on
the synthetic 40-reader/500-entity run).  The ``Z1:`` codec in
``storage/payload.py`` already exists (REQ-STORAGE-008) but no production
writer called it, so both columns stored raw JSON text.

These tests pin:

* a written snapshot / evidence row is compressed when compression pays;
* every reader (repository, snapshot assembler decode, retention thinning,
  retention provenance lookup) reads both an encoded row and a legacy
  plain-JSON row -- no historical row is rewritten by the codec;
* the on-disk ``payload_json`` / ``samples_json`` shrink for a realistic row.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from wattmosaic_engine.contracts import (
    Bounds,
    ConfidenceVectorV3,
    DataQualityReport,
    DeviceEstimate,
    EstimateStatus,
    EventEvidence,
    EvidenceRef,
    IdentifiabilityStatus,
    InferenceMethod,
    InferenceSnapshot,
    JointInferenceResult,
    ReconciliationV3,
    VersionTriple,
)
from wattmosaic_engine.core.snapshot import SnapshotAssembler
from wattmosaic_engine.storage.database import Database
from wattmosaic_engine.storage.payload import (
    decode_payload,
    encode_payload,
    payload_is_encoded,
)
from wattmosaic_engine.storage.repositories.evidence import EvidenceRepository
from wattmosaic_engine.storage.tiers import _snapshot_referenced_ids, apply_evidence_retention

NOW = datetime(2026, 11, 1, tzinfo=UTC)


def _versions() -> VersionTriple:
    return VersionTriple(
        topology_version_id="topo-1", mapping_version_id="map-1", model_set_id="mset-1"
    )


def _estimate(subject: str = "dev-1", point_w: float = 60.0) -> DeviceEstimate:
    return DeviceEstimate(
        subject_kind="device",
        subject_id=subject,
        point_w=point_w,
        bounds=Bounds(lower_w=0.0, upper_w=100.0, basis="non_negativity"),
        status=EstimateStatus.ESTIMATED,
        identifiability=IdentifiabilityStatus.IDENTIFIABLE,
        method=InferenceMethod.JOINT_DELTA,
        confidence=ConfidenceVectorV3(identifiability=0.8),
        source_reader_ids=["ct_000"],
        evidence_refs=[EvidenceRef(kind="sample", id="sample-1")],
        versions=_versions(),
        updated_at=NOW,
        provisional=False,
    )


def _snapshot(*estimates: DeviceEstimate, snapshot_id: str = "snap-1") -> InferenceSnapshot:
    return InferenceSnapshot(
        snapshot_id=snapshot_id,
        observed_at=NOW,
        computed_at=NOW,
        versions=_versions(),
        reader_measurements=[],
        device_estimates=list(estimates),
        group_estimates=[],
        residual_estimates=[],
        reconciliation=ReconciliationV3(main_w=100.0),
        system_quality=DataQualityReport(),
        stale_sources=[],
        unresolved_events=[],
    )


def _result(*estimates: DeviceEstimate) -> JointInferenceResult:
    return JointInferenceResult(
        event_group_id="group-1",
        event_group_revision=1,
        status="confirmed",
        device_estimates=list(estimates),
        group_estimates=[],
        unknown_estimates=[],
        candidates=[],
        matches={},
        residual_w_by_reader={},
        versions=_versions(),
        computed_at=NOW,
    )


def _evidence(evidence_id: str, *, n_samples: int, at: datetime = NOW) -> EventEvidence:
    return EventEvidence(
        evidence_id=evidence_id,
        reader_id="ct_000",
        measurement_event_id="mev-1",
        window_start=at,
        window_end=at + timedelta(seconds=n_samples * 3),
        samples=[(at + timedelta(seconds=3 * i), 100.0 + i * 0.5) for i in range(n_samples)],
        baseline_w=100.0,
        sigma_w=1.0,
        delta_w=12.0,
        quality_flags=[],
        topology_version_id="topo-1",
        finalized=True,
    )


# --------------------------------------------------------------------------- #
# Writers store the Z1: form when compression pays
# --------------------------------------------------------------------------- #


def test_snapshot_payload_is_compressed_and_round_trips(tmp_path: Path) -> None:
    db = Database(tmp_path / "snapshot_payload.db")
    try:
        snapshot = _snapshot(*[_estimate(f"dev-{i}") for i in range(20)])
        assert db.repos.inference.put_snapshot(snapshot) is True

        stored = db._conn.execute(
            "SELECT payload_json FROM inference_snapshots WHERE snapshot_id=?",
            (snapshot.snapshot_id,),
        ).fetchone()["payload_json"]
        assert payload_is_encoded(stored), "a large snapshot must be stored compressed"
        assert len(stored) < len(json.dumps(snapshot.model_dump(mode="json")))

        latest = db.repos.inference.latest_snapshot()
        assert latest is not None and latest["payload"]["snapshot_id"] == snapshot.snapshot_id
        as_of = db.repos.inference.snapshot_as_of(NOW + timedelta(seconds=1))
        assert as_of is not None and as_of["payload"]["snapshot_id"] == snapshot.snapshot_id
    finally:
        db.close()


def test_snapshot_assembler_loads_a_compressed_row_after_restart(tmp_path: Path) -> None:
    db = Database(tmp_path / "snapshot_restart.db")
    try:
        assembler = SnapshotAssembler(db.repos.inference, lambda: NOW)
        built = assembler.on_result(_result(*[_estimate(f"dev-{i}") for i in range(20)]))
        assert built is not None
        stored = db._conn.execute(
            "SELECT payload_json FROM inference_snapshots ORDER BY id DESC LIMIT 1"
        ).fetchone()["payload_json"]
        assert payload_is_encoded(stored)

        restarted = SnapshotAssembler(db.repos.inference, lambda: NOW)
        loaded = restarted.load_latest()
        assert loaded is not None and loaded.snapshot_id == built.snapshot_id
    finally:
        db.close()


def test_evidence_samples_are_compressed_and_round_trip(tmp_path: Path) -> None:
    db = Database(tmp_path / "evidence_payload.db")
    try:
        repo = EvidenceRepository(db)
        evidence = _evidence("evd-big", n_samples=120)
        repo.put_evidence(evidence)

        stored = db._conn.execute(
            "SELECT samples_json FROM event_evidence WHERE evidence_id='evd-big'"
        ).fetchone()["samples_json"]
        assert payload_is_encoded(stored), "large evidence samples must be stored compressed"
        raw = json.dumps([[at.isoformat(), value] for at, value in evidence.samples], default=str)
        assert len(stored) < len(raw)

        loaded = repo.evidence("evd-big")
        assert loaded is not None and len(loaded.samples) == len(evidence.samples)
        assert loaded.samples[0][1] == evidence.samples[0][1]
        assert loaded.samples[-1][1] == evidence.samples[-1][1]

        # Upsert (revise-in-place) rewrites the compressed form too.
        revised = evidence.model_copy(update={"samples": [*evidence.samples, (NOW + timedelta(seconds=400), 150.0)]})
        repo.upsert_evidence(revised)
        stored_after = db._conn.execute(
            "SELECT samples_json FROM event_evidence WHERE evidence_id='evd-big'"
        ).fetchone()["samples_json"]
        assert payload_is_encoded(stored_after)
        assert repo.evidence("evd-big").samples[-1][1] == 150.0
    finally:
        db.close()


def test_retention_thins_a_compressed_evidence_row_in_place(tmp_path: Path) -> None:
    db = Database(tmp_path / "evidence_thin.db")
    try:
        repo = EvidenceRepository(db)
        old = NOW - timedelta(days=60)
        repo.put_evidence(_evidence("evd-old", n_samples=120, at=old))
        counts = apply_evidence_retention(db._conn, now=NOW, evidence_days=400, sample_days=30)
        assert counts["rows_thinned"] == 1
        stored = db._conn.execute(
            "SELECT samples_json FROM event_evidence WHERE evidence_id='evd-old'"
        ).fetchone()["samples_json"]
        thinned = repo.evidence("evd-old")
        assert thinned is not None and 0 < len(thinned.samples) <= 4
        assert thinned.delta_w == 12.0  # summary preserved
        # Thinned to a summary the payload is tiny, so the codec keeps plain
        # JSON (``encode_if_worthwhile`` never stores a larger value); either
        # form must read back.
        if payload_is_encoded(stored):
            assert decode_payload(stored) == [
                [at.isoformat(), value] for at, value in thinned.samples
            ]
        else:
            assert json.loads(stored) == [
                [at.isoformat(), value] for at, value in thinned.samples
            ]
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# Readers accept both the encoded form and legacy plain JSON
# --------------------------------------------------------------------------- #


def test_legacy_plain_snapshot_row_still_reads(tmp_path: Path) -> None:
    db = Database(tmp_path / "snapshot_legacy.db")
    try:
        payload = _snapshot(_estimate()).model_dump(mode="json")
        with db._lock:
            db._conn.execute(
                """INSERT INTO inference_snapshots(
                    snapshot_id, observed_at, computed_at, topology_version_id,
                    mapping_version_id, model_set_id, content_hash, payload_json, created_at
                ) VALUES(?,?,?,?,?,?,?,?,?)""",
                (
                    "snap-legacy", NOW.isoformat(), NOW.isoformat(), "topo-1", "map-1",
                    "mset-1", "hash-l", json.dumps(payload), NOW.isoformat(),
                ),
            )
        latest = db.repos.inference.latest_snapshot()
        assert latest is not None and latest["payload"]["snapshot_id"] == "snap-1"
        assert latest["payload"]["device_estimates"][0]["subject_id"] == "dev-1"
        assert SnapshotAssembler._decode(latest).snapshot_id == "snap-1"
    finally:
        db.close()


def test_legacy_plain_samples_row_still_reads_and_corrupt_is_absent(tmp_path: Path) -> None:
    db = Database(tmp_path / "evidence_legacy.db")
    try:
        repo = EvidenceRepository(db)
        legacy = json.dumps(
            [[NOW.isoformat(), 100.0], [(NOW + timedelta(seconds=15)).isoformat(), 101.0]]
        )
        with db._lock:
            db._conn.execute(
                """INSERT INTO event_evidence(evidence_id, reader_id, measurement_event_id,
                window_start, window_end, samples_json, baseline_w, sigma_w, delta_w,
                quality_flags_json, topology_version_id, finalized)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    "evd-legacy", "ct_000", "mev-1", NOW.isoformat(), NOW.isoformat(),
                    legacy, 100.0, 1.0, 1.0, "[]", "topo-1", 1,
                ),
            )
        loaded = repo.evidence("evd-legacy")
        assert loaded is not None and len(loaded.samples) == 2

        with db._lock:
            db._conn.execute(
                "UPDATE event_evidence SET samples_json='Z1:!!!' WHERE evidence_id='evd-legacy'"
            )
        corrupt = repo.evidence("evd-legacy")
        assert corrupt is not None and corrupt.samples == []
    finally:
        db.close()


def test_retention_provenance_reads_an_encoded_snapshot(tmp_path: Path) -> None:
    db = Database(tmp_path / "snapshot_provenance.db")
    try:
        payload = _snapshot(_estimate()).model_dump(mode="json")
        payload["group_estimates"] = [
            {
                "group_id": "grp-live",
                "evidence_refs": [
                    {"kind": "event_evidence", "id": "evd-old"},
                    {"kind": "ha_event", "id": "evt-old"},
                ],
            }
        ]
        payload["unresolved_events"] = ["evt-unresolved"]
        stored = encode_payload(json.dumps(payload))
        assert payload_is_encoded(stored)
        with db._lock:
            db._conn.execute(
                """INSERT INTO inference_snapshots(
                    snapshot_id, observed_at, computed_at, topology_version_id,
                    mapping_version_id, model_set_id, content_hash, payload_json, created_at
                ) VALUES(?,?,?,?,?,?,?,?,?)""",
                (
                    "snap-encoded", NOW.isoformat(), NOW.isoformat(), "topo-1", "map-1",
                    "mset-1", "hash-e", stored, NOW.isoformat(),
                ),
            )
        ids = _snapshot_referenced_ids(db._conn)
        assert "evd-old" in ids["evidence"]
        assert "grp-live" in ids["groups"]
        assert "evt-old" in ids["ha_events"]
        assert "evt-unresolved" in ids["ha_events"]
    finally:
        db.close()

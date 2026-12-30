"""dev.50: bound the write amplification of the live crash (SIGBUS, dev.49).

1. The 2.8 GB written in 18.7 min was the full-file pre-migration backup on
   every release that adds a migration (pre-v037 copy = 3.05 GB).  A DDL-only
   migration that cannot lose data must not force that copy: ``requires_backup``
   defaults to True for existing migrations and v038 opts out.
2. A steady-state snapshot publish only differs in timestamps/cadence fields;
   the content hash must treat those as unchanged and keep one row.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

from wattmosaic_engine.contracts import (
    DataQualityReport,
    EstimateStatus,
    IdentifiabilityStatus,
    InferenceSnapshot,
    ReaderMeasurement,
    ReaderResidualPoint,
    ReconciliationV3,
    VersionTriple,
)
from wattmosaic_engine.storage.database import BACKUP_FROM_VERSION, Database
from wattmosaic_engine.storage.migrations import LATEST_VERSION, MIGRATIONS, Migration
from wattmosaic_engine.storage.migrations.v038_drop_redundant_residual_index import (
    MIGRATION as V038,
)

NOW = datetime(2026, 12, 30, 6, 0, tzinfo=UTC)
VT = VersionTriple(
    topology_version_id="topo-1", mapping_version_id="map-1", model_set_id="mset-1"
)


def _measurement(at: datetime, *, power: float = 10.0, sequence: int = 0) -> ReaderMeasurement:
    return ReaderMeasurement(
        reader_id="ct_a",
        observed_at=at,
        received_at=at,
        active_power_w=power,
        phase="unknown",
        measurement_type="instantaneous",
        calibration_version="v1",
        measurement_basis="ct_measured",
        sequence=sequence,
    )


def _snapshot(at: datetime, *, power: float = 10.0, sequence: int = 0) -> InferenceSnapshot:
    return InferenceSnapshot(
        snapshot_id=f"snap-{at.isoformat()}",
        observed_at=at,
        computed_at=at,
        versions=VT,
        reader_measurements=[_measurement(at, power=power, sequence=sequence)],
        device_estimates=[],
        group_estimates=[],
        residual_estimates=[
            ReaderResidualPoint(
                reader_id="ct_a",
                at=at,
                residual_w=1.0,
                baseline_w=9.0,
                dynamic_w=0.0,
                noise_sigma_w=1.0,
                topology_version_id="topo-1",
                basis="unknown",
            )
        ],
        reconciliation=ReconciliationV3(main_w=power),
        system_quality=DataQualityReport(
            timestamp=at,
            overall_score=0.9,
            channels={
                "ct_a": {
                    "domain": "power",
                    "age_seconds": 1.0,
                    "fresh": True,
                    "interval_median_s": 5.0,
                    "interval_p95_s": 5.2,
                    "state_timestamp": at.isoformat(),
                    "quality": "good",
                }
            },
        ),
        stale_sources=[],
        unresolved_events=[],
    )


def test_v038_is_discovered_and_needs_no_backup() -> None:
    assert V038.version == 38
    assert V038.requires_backup is False
    # Backward compatibility: every pre-existing migration still backs up.
    assert all(m.requires_backup for m in MIGRATIONS if m.version != 38)
    assert Migration(version=99, name="probe").requires_backup is True
    assert BACKUP_FROM_VERSION == 13


def _db_at_v37(path: Path) -> Path:
    conn = sqlite3.connect(path)
    try:
        for migration in MIGRATIONS:
            if migration.version > 37:
                break
            for statement in migration.statements:
                conn.execute(statement)
            if migration.apply is not None:
                migration.apply(conn)
        conn.execute("PRAGMA user_version = 37")
        conn.commit()
    finally:
        conn.close()
    return path


def test_upgrading_37_to_38_does_not_copy_the_database(tmp_path: Path) -> None:
    path = _db_at_v37(tmp_path / "wattmosaic.db")
    db = Database(path)
    try:
        assert db.schema_version == LATEST_VERSION >= 38
        assert db.backup_path is None
    finally:
        db.close()
    assert list(tmp_path.glob("*.bak")) == []


def test_steady_state_snapshots_dedupe_despite_volatile_fields(tmp_path: Path) -> None:
    db = Database(tmp_path / "snap.db")
    try:
        first = _snapshot(NOW, power=10.0, sequence=1)
        later = _snapshot(NOW + timedelta(seconds=5), power=10.0, sequence=2)
        assert db.repos.inference.put_snapshot(first) is True
        assert db.repos.inference.put_snapshot(later) is False
        count = db._conn.execute("SELECT COUNT(*) FROM inference_snapshots").fetchone()[0]
        assert count == 1
        # A real reading change still writes a new snapshot row.
        changed = _snapshot(NOW + timedelta(seconds=10), power=11.0, sequence=3)
        assert db.repos.inference.put_snapshot(changed) is True
        assert db._conn.execute("SELECT COUNT(*) FROM inference_snapshots").fetchone()[0] == 2
    finally:
        db.close()

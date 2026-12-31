"""dev.55 item 2: a fresh directly-measured plug is not over-decayed.

Live dev.54 evidence: ``pd_from_ha_2b1a...`` is a ``status measured`` /
``method direct_reading`` plug whose reader observed ``0.1 W`` 0.166 s before
the snapshot, quality ``good`` / fresh true.  Its matrix cell kept
``freshness 0.99897`` while ``/snapshot``, ``/devices`` and ``/devices/{id}``
decayed it to ``0.43669`` against the estimate row's own ``updated_at``.
A genuinely fresh direct measured reading must keep its stored freshness; a
stale/missing reader's measured reading still decays / neutralises, and every
stored model estimate (humidifier) still decays to ~0.
"""

from __future__ import annotations

import math
from datetime import timedelta
from pathlib import Path

import pytest
from wattmosaic_engine.contracts import (
    DataQualityReport,
    EstimateStatus,
    InferenceMethod,
)

from tests.unit.test_engine_stale_freshness_dev54 import (
    HUMIDIFIER,
    HUMIDIFIER_READER,
    PLUG,
    PLUG_READER,
    STORED_FRESH,
    TAU_S,
    _closed_snapshot,
    _core_with_snapshot,
    _estimate,
)
from tests.unit.test_estimate_visibility_dev45 import T0 as NOW


def _with_readers(snapshot, *, readers: dict[str, float | None], stale=(), quality=None):
    """Attach live reader measurements and channel quality to a snapshot."""
    channels = {}
    for reader in readers:
        channels[reader] = {
            "status": "bad" if reader in stale else "good",
            "fresh": reader not in stale,
            "value_w": readers[reader],
        }
    quality_report = DataQualityReport(
        timestamp=NOW, overall_score=0.95, channels=channels, issues=[]
    )
    measurements = [
        {
            "reader_id": reader,
            "observed_at": NOW - timedelta(seconds=0.2),
            "received_at": NOW - timedelta(seconds=0.2),
            "active_power_w": value,
            "phase": "unknown",
            "measurement_type": "instantaneous",
            "calibration_version": "dev55",
            "measurement_basis": "monitor_reported",
            "sequence": 0,
        }
        for reader, value in readers.items()
    ]
    data = snapshot.model_dump()
    data["reader_measurements"] = measurements
    data["system_quality"] = quality_report.model_dump()
    data["stale_sources"] = list(stale)
    return type(snapshot).model_validate(data)


def _plug(updated_at) -> object:
    return _estimate(
        PLUG,
        0.1,
        PLUG_READER,
        updated_at=updated_at,
        freshness=0.9989725615100691,
        status=EstimateStatus.MEASURED,
    )


def _reads(core) -> dict[str, object]:
    view = core.snapshot_v3()
    snap_row = next(e for e in view.device_estimates if e.subject_id == PLUG)
    devices = {e.subject_id: e for e in core.devices_v3()}
    detail = core.device_v3(PLUG)
    return {"snapshot": snap_row, "devices": devices[PLUG], "detail": detail}


def test_fresh_direct_measured_plug_keeps_stored_freshness_on_all_device_reads(
    tmp_path: Path,
) -> None:
    plug = _plug(NOW - timedelta(seconds=248))
    snap = _closed_snapshot([plug], main_w=100.0)
    snap = _with_readers(snap, readers={PLUG_READER: 0.1})
    core, db = _core_with_snapshot(tmp_path, snap)
    try:
        rows = _reads(core)
        for key, row in rows.items():
            assert row.confidence.freshness == pytest.approx(
                0.9989725615100691
            ), (key, row.confidence.freshness)
            assert row.point_w == pytest.approx(0.1), key
            assert row.status == EstimateStatus.MEASURED, key
            assert row.method == InferenceMethod.DIRECT_READING, key
            assert row.updated_at == NOW - timedelta(seconds=248), key
        # The persisted/restored snapshot row stays raw too.
        raw = next(e for e in snap.device_estimates if e.subject_id == PLUG)
        assert raw.confidence.freshness == pytest.approx(0.9989725615100691)
    finally:
        db.close()


def test_stored_model_estimate_still_decays_beside_fresh_measured_plug(
    tmp_path: Path,
) -> None:
    humidifier = _estimate(
        HUMIDIFIER, 116.6715, HUMIDIFIER_READER, updated_at=NOW - timedelta(hours=36)
    )
    plug = _plug(NOW - timedelta(seconds=248))
    snap = _closed_snapshot([humidifier, plug], main_w=500.0)
    snap = _with_readers(snap, readers={HUMIDIFIER_READER: 120.0, PLUG_READER: 0.1})
    core, db = _core_with_snapshot(tmp_path, snap)
    try:
        rows = _reads(core)
        expected_humid = math.exp(-(36 * 3600) / TAU_S)
        for key in rows:
            view = core.snapshot_v3() if key == "snapshot" else None
            humid = next(
                e for e in (view.device_estimates if view is not None else core.devices_v3())
                if e.subject_id == HUMIDIFIER
            )
            assert humid.confidence.freshness == pytest.approx(expected_humid), key
            assert rows[key].confidence.freshness == pytest.approx(
                0.9989725615100691
            ), key
            assert rows[key].updated_at == NOW - timedelta(seconds=248), key
            assert humid.updated_at == NOW - timedelta(hours=36), key
            # Absurd age (36 h) decays to ~0, never a fresh value.
            assert humid.confidence.freshness < 1e-100
    finally:
        db.close()


def test_measured_direct_reading_from_stale_reader_decays_and_neutralises(
    tmp_path: Path,
) -> None:
    plug = _plug(NOW - timedelta(seconds=248))
    snap = _closed_snapshot([plug], main_w=100.0)
    snap = _with_readers(snap, readers={PLUG_READER: 0.1}, stale=[PLUG_READER])
    core, db = _core_with_snapshot(tmp_path, snap)
    try:
        rows = _reads(core)
        for key, row in rows.items():
            # A stale reader is never current evidence: neutralised, no point.
            assert row.point_w is None, key
            assert row.status == EstimateStatus.UNKNOWN, key
            assert row.unavailable_reason == "stale_reader_measurement", key
    finally:
        db.close()


def test_measured_direct_reading_from_missing_reader_still_decays(
    tmp_path: Path,
) -> None:
    plug = _plug(NOW - timedelta(hours=1))
    snap = _closed_snapshot([plug], main_w=100.0)
    snap = _with_readers(snap, readers={PLUG_READER: None})
    core, db = _core_with_snapshot(tmp_path, snap)
    try:
        expected = math.exp(-3600 / TAU_S)
        rows = _reads(core)
        for key, row in rows.items():
            # No finite live reading: the stored direct value decays honestly.
            assert row.confidence.freshness == pytest.approx(expected), key
            assert row.confidence.freshness < 1e-5, key
    finally:
        db.close()


def test_low_stored_measured_without_snapshot_measurements_stays_capped(
    tmp_path: Path,
) -> None:
    """Dev.54 pin kept: a closed snapshot with no reader_measurements cannot
    prove the reading is live, so a lower stored freshness is never raised."""
    plug = _estimate(
        PLUG,
        12.0,
        PLUG_READER,
        updated_at=NOW - timedelta(seconds=30),
        freshness=0.1,
        status=EstimateStatus.MEASURED,
    )
    snap = _closed_snapshot([plug], main_w=100.0)
    # Explicitly no reader measurements (the dev.44 snapshot baseline shape).
    assert snap.reader_measurements == []
    core, db = _core_with_snapshot(tmp_path, snap)
    try:
        rows = _reads(core)
        for key, row in rows.items():
            assert row.confidence.freshness == pytest.approx(0.1), key
    finally:
        db.close()


def test_fresh_estimated_record_is_still_decayed_vs_measured(
    tmp_path: Path,
) -> None:
    # A short 20 s old estimate decays; a measured plug updated 248 s ago does
    # not.  This guards against skipping decay for non-measured estimates.
    estimated = _estimate(
        HUMIDIFIER, 50.0, HUMIDIFIER_READER, updated_at=NOW - timedelta(seconds=20)
    )
    plug = _plug(NOW - timedelta(seconds=248))
    snap = _closed_snapshot([estimated, plug], main_w=200.0)
    snap = _with_readers(snap, readers={HUMIDIFIER_READER: 50.0, PLUG_READER: 0.1})
    core, db = _core_with_snapshot(tmp_path, snap)
    try:
        view = core.snapshot_v3()
        by_subject = {e.subject_id: e for e in view.device_estimates}
        assert by_subject[HUMIDIFIER].confidence.freshness == pytest.approx(
            math.exp(-20.0 / TAU_S)
        )
        assert by_subject[HUMIDIFIER].confidence.freshness < STORED_FRESH
        assert by_subject[PLUG].confidence.freshness == pytest.approx(
            0.9989725615100691
        )
    finally:
        db.close()

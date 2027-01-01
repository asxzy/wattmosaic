"""dev.54 F1: the engine read layer decays stale estimate freshness honestly.

Live dev.53 evidence: the humidifier estimate was last updated 39 h before the
snapshot instant (``updated_at=2026-12-28T22:03:06Z``, snapshot ``computed_at``
2026-12-30T13:38:37Z) yet ``/snapshot``, ``/devices`` and ``/devices/{id}``
served the stored ``confidence.freshness == 0.9897`` while the matrix cell
already decayed to ~4.6e-207.  The presentation read views must decay freshness
by the estimate's real age against the snapshot instant using
``exp(-age_s / 300.0)`` (never increase a stored value), while the persisted /
assembled snapshot row and the stored-estimate cache stay raw.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from wattmosaic_engine.contracts import (
    ConfidenceVectorV3,
    EstimateStatus,
    InferenceMethod,
    ReconciliationV3,
)

from tests.unit.test_estimate_visibility_dev44 import _snapshot
from tests.unit.test_estimate_visibility_dev45 import T0 as NOW
from tests.unit.test_estimate_visibility_dev45 import (
    _confirmed_estimate,
    _core,
    _edge,
    _put,
)
from tests.unit.test_identified_balance_dev46 import MAIN_L2

HUMIDIFIER = "dev_auto_humidifier"
HUMIDIFIER_READER = "refoss_sub_panel_main_floor_humidifier"
PLUG = "dev_auto_fresh_plug"
PLUG_READER = "plug_fresh_measurement"
TAU_S = 300.0
STORED_FRESH = 0.9897


def _estimate(
    subject: str,
    point_w: float,
    reader: str,
    *,
    updated_at: datetime,
    freshness: float | None = STORED_FRESH,
    status: EstimateStatus = EstimateStatus.ESTIMATED,
) -> object:
    confidence = ConfidenceVectorV3(
        measurement_quality=0.98,
        topology_consistency=0.3,
        identifiability=1.0,
        freshness=freshness,
    )
    est = _confirmed_estimate(subject, point_w, status=status)
    update = {
        "source_reader_ids": [reader],
        "updated_at": updated_at,
        "confidence": confidence,
        "model_version_id": "mset-live",
    }
    if status is EstimateStatus.MEASURED:
        update["method"] = InferenceMethod.DIRECT_READING
    return est.model_copy(update=update)


def _closed_snapshot(estimates: list[object], *, main_w: float) -> object:
    """A snapshot whose persisted reconciliation is already closed (dev.46)."""
    identified = sum(float(e.point_w) for e in estimates)  # type: ignore[attr-defined]
    snap = _snapshot(estimates)
    return snap.model_copy(
        update={
            "reconciliation": ReconciliationV3(
                main_w=main_w,
                identified_w=identified,
                group_w=0.0,
                unknown_w=None,
                residual_w=main_w - identified,
            )
        }
    )


def _core_with_snapshot(tmp_path: Path, snapshot: object) -> tuple[object, object]:
    core, db = _core(
        tmp_path,
        subjects={HUMIDIFIER: "Humidifier", PLUG: "Fresh Plug"},
        edges=[_edge(HUMIDIFIER, MAIN_L2), _edge(PLUG, MAIN_L2)],
        snapshot_estimates=[],
    )
    core.snapshot_assembler.restore(snapshot)
    return core, db


def test_stale_snapshot_estimate_freshness_decays_on_all_device_reads(
    tmp_path: Path,
) -> None:
    old_at = NOW - timedelta(hours=36)
    estimate = _estimate(HUMIDIFIER, 116.6715, HUMIDIFIER_READER, updated_at=old_at)
    snap = _closed_snapshot([estimate], main_w=500.0)
    core, db = _core_with_snapshot(tmp_path, snap)
    try:
        expected = math.exp(-(36 * 3600) / TAU_S)
        assert expected < 1e-6

        view = core.snapshot_v3()
        row = next(e for e in view.device_estimates if e.subject_id == HUMIDIFIER)
        assert row.confidence.freshness == pytest.approx(expected)
        assert row.confidence.freshness != pytest.approx(STORED_FRESH)
        # Presentation metadata only: watts, bounds, updated_at, model version
        # and the other confidence components stay exactly as stored.
        assert row.point_w == pytest.approx(116.6715)
        assert row.updated_at == old_at
        assert row.model_version_id == "mset-live"
        assert row.confidence.measurement_quality == pytest.approx(0.98)
        assert row.confidence.topology_consistency == pytest.approx(0.3)
        assert row.confidence.identifiability == pytest.approx(1.0)

        # /devices and /devices/{id} agree with /snapshot.
        devices = {e.subject_id: e for e in core.devices_v3()}
        assert devices[HUMIDIFIER].confidence.freshness == pytest.approx(expected)
        assert core.device_v3(HUMIDIFIER).confidence.freshness == pytest.approx(
            expected
        )
        assert devices[HUMIDIFIER].updated_at == old_at

        # The persisted/restored snapshot object is never mutated.
        raw_row = next(
            e for e in snap.device_estimates if e.subject_id == HUMIDIFIER
        )
        assert raw_row.confidence.freshness == pytest.approx(STORED_FRESH)
        assert core._v3_snapshot().device_estimates[0].confidence.freshness == pytest.approx(  # noqa: SLF001
            STORED_FRESH
        )
    finally:
        db.close()


def test_hydrated_stored_estimate_decays_against_snapshot_instant(
    tmp_path: Path,
) -> None:
    old_at = NOW - timedelta(hours=39, minutes=36)
    estimate = _estimate(HUMIDIFIER, 116.6715, HUMIDIFIER_READER, updated_at=old_at)
    core, db = _core(
        tmp_path,
        subjects={HUMIDIFIER: "Humidifier"},
        edges=[_edge(HUMIDIFIER, MAIN_L2)],
        snapshot_estimates=[],
    )
    try:
        _put(db, 1, [estimate], group_id="grp-hum-dev54", created_at=old_at)
        expected = math.exp(-(39 * 3600 + 36 * 60) / TAU_S)
        assert expected < 1e-60

        view = core.snapshot_v3()
        row = next(e for e in view.device_estimates if e.subject_id == HUMIDIFIER)
        assert row.confidence.freshness == pytest.approx(expected)
        assert row.updated_at == old_at

        rows = {e.subject_id: e for e in core.devices_v3()}
        assert rows[HUMIDIFIER].confidence.freshness == pytest.approx(expected)
        assert core.device_v3(HUMIDIFIER).confidence.freshness == pytest.approx(
            expected
        )
        # A second read is identical: the raw estimate cache was not mutated.
        again = core.snapshot_v3()
        row_again = next(
            e for e in again.device_estimates if e.subject_id == HUMIDIFIER
        )
        assert row_again.confidence.freshness == pytest.approx(expected)
        cached = core._estimate_read_maps()[0][HUMIDIFIER]  # noqa: SLF001
        assert cached.confidence.freshness == pytest.approx(STORED_FRESH)
    finally:
        db.close()


def test_fresh_estimate_uses_real_age_and_never_increases_stored_freshness(
    tmp_path: Path,
) -> None:
    half_minute = _estimate(
        HUMIDIFIER,
        116.6715,
        HUMIDIFIER_READER,
        updated_at=NOW - timedelta(seconds=30),
    )
    low_stored = _estimate(
        PLUG,
        12.0,
        PLUG_READER,
        updated_at=NOW - timedelta(seconds=30),
        freshness=0.1,
        status=EstimateStatus.MEASURED,
    )
    snap = _closed_snapshot([half_minute, low_stored], main_w=500.0)
    core, db = _core_with_snapshot(tmp_path, snap)
    try:
        view = core.snapshot_v3()
        by_subject = {e.subject_id: e for e in view.device_estimates}
        assert by_subject[HUMIDIFIER].confidence.freshness == pytest.approx(
            math.exp(-30.0 / TAU_S)
        )
        assert by_subject[HUMIDIFIER].confidence.freshness < STORED_FRESH
        # A lower stored freshness is never raised by the decay cap.
        assert by_subject[PLUG].confidence.freshness == pytest.approx(0.1)
        devices = {e.subject_id: e for e in core.devices_v3()}
        assert devices[HUMIDIFIER].confidence.freshness == pytest.approx(
            math.exp(-30.0 / TAU_S)
        )
        assert devices[PLUG].confidence.freshness == pytest.approx(0.1)
    finally:
        db.close()


def test_age_zero_estimate_keeps_object_and_missing_freshness_stays_none(
    tmp_path: Path,
) -> None:
    current = _estimate(
        HUMIDIFIER,
        116.6715,
        HUMIDIFIER_READER,
        updated_at=NOW,
        freshness=STORED_FRESH,
    ).model_copy(update={"display_name": "Humidifier"})
    snap = _closed_snapshot([current], main_w=500.0)
    core, db = _core_with_snapshot(tmp_path, snap)
    try:
        # No decay is needed and the display name is already attached: the
        # read view is the original snapshot object (dev.66 E3: an unnamed row
        # would be lifted onto a copy carrying the label).
        view = core.snapshot_v3()
        assert view is snap
        assert view.device_estimates[0] is snap.device_estimates[0]
    finally:
        db.close()

    unknown = _estimate(
        HUMIDIFIER,
        116.6715,
        HUMIDIFIER_READER,
        updated_at=NOW - timedelta(hours=36),
        freshness=None,
    )
    snap_none = _closed_snapshot([unknown], main_w=500.0)
    core2, db2 = _core_with_snapshot(tmp_path / "none", snap_none)
    try:
        view2 = core2.snapshot_v3()
        row = next(e for e in view2.device_estimates if e.subject_id == HUMIDIFIER)
        assert row.confidence.freshness is None
        rows = {e.subject_id: e for e in core2.devices_v3()}
        assert rows[HUMIDIFIER].confidence.freshness is None
    finally:
        db2.close()

"""dev.71 item 470: device detail and records can be pinned to a snapshot.

Live dev.70: ``/snapshot`` (snap-6334...) and ``/devices`` showed the measured
plug at 0.1 W (``updated_at`` 04:22:28Z), while ``GET /devices/{id}`` — called
~6 s later — returned 0.0 W at 04:22:34Z because ``device_v3`` read the *live*
``devices_v3()`` view (newest stored records).  ``GET /devices/{id}/records``
was raw live too, so a page pinned to the grid's snapshot showed a newer number
than the grid.

Rules pinned here:

* ``device_v3(device_id, snapshot_id=<snap>)`` resolves the row from THAT
  persisted snapshot (decoded through the same validated path as pinned matrix
  drills), applies only snapshot-scoped read-layer honesty (stale neutralisation,
  unknown-confidence clear, freshness decay against the pin), never consults
  newer live stored rows, and keeps ``updated_at <= snapshot.computed_at``.
* Unpinned ``device_v3`` behaves exactly as today (live).
* An unknown snapshot id falls back to the live behaviour (the matrix drill
  convention), never a 500.
* ``inference_records(device_id, snapshot_id=<snap>)`` clamps the chain to
  records created at/before the pin; unpinned stays raw live history; stored
  rows are never mutated.
* Routes pass ``?snapshot_id=`` through (and call the one-argument form when
  absent so older facades keep working).
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from wattmosaic_engine.api.server import API_PREFIX, FACADE_KEY
from wattmosaic_engine.contracts import (
    DataQualityReport,
    EstimateStatus,
    IdentifiabilityStatus,
    InferenceMethod,
    InferenceSnapshot,
    ReaderMeasurement,
    ReconciliationV3,
)

from tests.unit.test_estimate_visibility_dev44 import _measured_plug_estimate
from tests.unit.test_estimate_visibility_dev45 import (
    T0,
    VT,
    _core,
    _put,
)

PLUG = "pd_from_ha_2b1a8126a74b6d8e4baab1d4ac93c8bf"
PLUG_READER = "plug_2b1a8126a74b6d8e4baab1d4ac93c8bf"
STALE_PLUG = "pd_from_ha_8ccaa2b1f8ee3875fe3a48c3ff222030"
STALE_READER = "plug_8ccaa2b1f8ee3875fe3a48c3ff222030"
T1 = T0 + timedelta(hours=1)
T2 = T1 + timedelta(seconds=6)
S1 = "snap-71-t1"
S2 = "snap-71-t2"
S_STALE = "snap-71-stale"
S_OLD = "snap-71-old"


def _measured(subject: str, watts: float, reader: str, at: datetime) -> Any:
    base = _measured_plug_estimate()
    return base.model_copy(
        update={
            "subject_id": subject,
            "point_w": watts,
            "bounds": base.bounds.model_copy() if base.bounds else base.bounds,
            "source_reader_ids": [reader],
            "updated_at": at,
        }
    )


def _snapshot(
    snapshot_id: str,
    at: datetime,
    estimates: list[Any],
    *,
    stale: list[str] | None = None,
) -> InferenceSnapshot:
    readings = [
        ReaderMeasurement(
            reader_id=PLUG_READER,
            observed_at=at,
            received_at=at,
            active_power_w=0.1,
            phase="unknown",
            measurement_type="instantaneous",
            calibration_version="cal-1",
            measurement_basis="net",
            sequence=1,
        )
    ]
    return InferenceSnapshot(
        snapshot_id=snapshot_id,
        observed_at=at,
        computed_at=at,
        versions=VT,
        reader_measurements=readings,
        device_estimates=list(estimates),
        group_estimates=[],
        residual_estimates=[],
        reconciliation=ReconciliationV3(main_w=0.1, identified_w=0.1, residual_w=0.0),
        system_quality=DataQualityReport(
            timestamp=at, overall_score=0.9, channels={}, issues=[]
        ),
        stale_sources=list(stale or []),
        unresolved_events=[],
    )


def _plug_core(tmp_path: Path) -> tuple[Any, Any]:
    """Snapshot S1 at T1 (plug 0.1 W), live S2 at T2 (plug 0.0 W)."""
    core, db = _core(tmp_path, subjects={PLUG: "Measured Plug"})
    s1 = _snapshot(S1, T1, [_measured(PLUG, 0.1, PLUG_READER, T1)])
    s2 = _snapshot(S2, T2, [_measured(PLUG, 0.0, PLUG_READER, T2)])
    assert db.repos.inference.put_snapshot(s1) is True
    assert db.repos.inference.put_snapshot(s2) is True
    # Stored interpretation records: 0.1 W at T1, then 0.0 W at T2.
    _put(db, 1, [_measured(PLUG, 0.1, PLUG_READER, T1)], group_id="grp-71-a", created_at=T1)
    _put(db, 2, [_measured(PLUG, 0.0, PLUG_READER, T2)], group_id="grp-71-b", created_at=T2)
    # Live view is the latest published snapshot S2.
    core.snapshot_assembler.restore(s2)
    return core, db


# --------------------------------------------------------------------------- #
# 1. Pinned device detail returns the snapshot's row, never the live one.
# --------------------------------------------------------------------------- #


def test_pinned_device_detail_returns_snapshot_row_not_newer_live_row(
    tmp_path: Path,
) -> None:
    core, db = _plug_core(tmp_path)
    try:
        live = core.device_v3(PLUG)
        assert live.point_w == pytest.approx(0.0)
        assert live.updated_at == T2

        pinned = core.device_v3(PLUG, snapshot_id=S1)
        assert pinned.subject_id == PLUG
        assert pinned.point_w == pytest.approx(0.1)
        assert pinned.status == EstimateStatus.MEASURED
        assert pinned.updated_at <= T1
        assert pinned.updated_at == T1
        # Unpinned still live.
        assert core.device_v3(PLUG).point_w == pytest.approx(0.0)
    finally:
        db.close()


def test_pinned_device_detail_older_snapshot_keeps_its_own_numbers(
    tmp_path: Path,
) -> None:
    core, db = _core(tmp_path, subjects={PLUG: "Measured Plug"})
    try:
        d0 = T0 + timedelta(hours=1)
        d1 = d0 + timedelta(hours=1)
        old = _snapshot(S_OLD, d0, [_measured(PLUG, 0.2, PLUG_READER, d0)])
        new = _snapshot(S1, d1, [_measured(PLUG, 0.1, PLUG_READER, d1)])
        assert db.repos.inference.put_snapshot(old) is True
        assert db.repos.inference.put_snapshot(new) is True
        core.snapshot_assembler.restore(new)
        _put(db, 1, [_measured(PLUG, 0.2, PLUG_READER, d0)], group_id="g-old", created_at=d0)
        _put(db, 2, [_measured(PLUG, 0.1, PLUG_READER, d1)], group_id="g-new", created_at=d1)
        assert core.device_v3(PLUG, snapshot_id=S_OLD).point_w == pytest.approx(0.2)
        assert core.device_v3(PLUG, snapshot_id=S_OLD).updated_at == d0
        assert core.device_v3(PLUG, snapshot_id=S1).point_w == pytest.approx(0.1)
        assert core.device_v3(PLUG).point_w == pytest.approx(0.1)
    finally:
        db.close()


def test_unknown_snapshot_id_falls_back_to_live_behaviour(tmp_path: Path) -> None:
    core, db = _plug_core(tmp_path)
    try:
        fallback = core.device_v3(PLUG, snapshot_id="snap-does-not-exist")
        live = core.device_v3(PLUG)
        assert fallback.point_w == pytest.approx(0.0)
        assert fallback.point_w == live.point_w
        assert fallback.updated_at == live.updated_at
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# 2. Stale reader honesty is kept at the pin (matches /snapshot at that pin).
# --------------------------------------------------------------------------- #


def test_pinned_stale_plug_keeps_stale_reason_and_neutralised_numbers(
    tmp_path: Path,
) -> None:
    core, db = _core(
        tmp_path,
        subjects={PLUG: "Measured Plug", STALE_PLUG: "Stale Plug"},
    )
    try:
        stale_row = _measured(STALE_PLUG, 0.6, STALE_READER, T1)
        fresh_row = _measured(PLUG, 0.1, PLUG_READER, T1)
        snap = _snapshot(
            S_STALE,
            T1,
            [stale_row, fresh_row],
            stale=[f"{STALE_READER}: missing_sample (no sample in window)"],
        )
        assert db.repos.inference.put_snapshot(snap) is True
        core.snapshot_assembler.restore(snap)

        # /snapshot at this pin (reference).
        at_pin = {
            e.subject_id: e for e in core.snapshot_v3().device_estimates
        }[STALE_PLUG]

        pinned = core.device_v3(STALE_PLUG, snapshot_id=S_STALE)
        assert pinned.point_w is None
        assert pinned.status == EstimateStatus.UNKNOWN
        assert pinned.identifiability == IdentifiabilityStatus.INSUFFICIENT_EVIDENCE
        assert pinned.method == InferenceMethod.NONE
        assert pinned.unavailable_reason == "stale_reader_measurement"
        assert pinned.bounds == at_pin.bounds
        assert pinned.unavailable_reason == at_pin.unavailable_reason
        assert pinned.status == at_pin.status
        # The fresh plug at the same pin stays measured.
        assert core.device_v3(PLUG, snapshot_id=S_STALE).point_w == pytest.approx(0.1)
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# 3. Pinned records clamp to the pin; unpinned stays raw live; no mutation.
# --------------------------------------------------------------------------- #


def _stored_record_rows(db: Any) -> list[tuple[str, str]]:
    with db._lock:  # noqa: SLF001 - test reads raw stored rows
        rows = db._conn.execute(  # noqa: SLF001
            "SELECT record_id, result_json FROM event_inference_records ORDER BY rowid"
        ).fetchall()
    return [(str(r[0]), str(r[1])) for r in rows]


def test_pinned_records_clamp_to_snapshot_and_unpinned_stays_live(
    tmp_path: Path,
) -> None:
    core, db = _plug_core(tmp_path)
    try:
        before = _stored_record_rows(db)
        live = core.inference_records(PLUG)
        assert [r["point_w"] for r in live] == [pytest.approx(0.1), pytest.approx(0.0)]
        assert len(live) == 2

        pinned = core.inference_records(PLUG, snapshot_id=S1)
        assert [r["point_w"] for r in pinned] == [pytest.approx(0.1)]
        assert all(
            datetime.fromisoformat(str(r["created_at"]).replace("Z", "+00:00")) <= T1
            for r in pinned
        )
        assert all(r["record_id"] != live[-1]["record_id"] for r in pinned)
        # Unpinned still returns the newest live record.
        live_again = core.inference_records(PLUG)
        assert live_again[-1]["point_w"] == pytest.approx(0.0)
        assert live_again[-1]["record_id"] == live[-1]["record_id"]
        # Unknown snapshot id -> live (documented fallback).
        fallback = core.inference_records(PLUG, snapshot_id="snap-missing")
        assert [r["record_id"] for r in fallback] == [r["record_id"] for r in live]
        # Stored rows untouched.
        assert _stored_record_rows(db) == before
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# 4. Routes thread ?snapshot_id= and keep the one-arg call when absent.
# --------------------------------------------------------------------------- #


def _app(core: Any) -> web.Application:
    app = web.Application()
    app[FACADE_KEY] = core
    return app


def _request(
    app: web.Application, path: str, *, query: str = "", **match: str
) -> web.Request:
    target = f"{API_PREFIX}{path}" + (f"?{query}" if query else "")
    return make_mocked_request("GET", target, app=app, match_info=match)


def test_device_route_passes_snapshot_id_and_keeps_plain_call(tmp_path: Path) -> None:
    core, db = _plug_core(tmp_path)
    try:
        from wattmosaic_engine.api.routes import devices as routes

        app = _app(core)
        pinned = asyncio.run(
            routes.device(
                _request(
                    app,
                    f"/devices/{PLUG}",
                    query=f"snapshot_id={S1}",
                    device_id=PLUG,
                )
            )
        )
        assert pinned.status == 200
        assert '"point_w":0.1' in pinned.text.replace(" ", "")

        plain = asyncio.run(
            routes.device(_request(app, f"/devices/{PLUG}", device_id=PLUG))
        )
        assert plain.status == 200
        assert '"point_w":0.0' in plain.text.replace(" ", "")
    finally:
        db.close()


def test_records_route_passes_snapshot_id_and_keeps_plain_call(tmp_path: Path) -> None:
    core, db = _plug_core(tmp_path)
    try:
        from wattmosaic_engine.api.routes import devices as routes

        app = _app(core)
        pinned = asyncio.run(
            routes.inference_records(
                _request(
                    app,
                    f"/devices/{PLUG}/records",
                    query=f"snapshot_id={S1}",
                    device_id=PLUG,
                )
            )
        )
        assert pinned.status == 200
        body = pinned.text
        assert "0.1" in body
        assert '"point_w": 0.0' not in body and '"point_w":0.0' not in body

        plain = asyncio.run(
            routes.inference_records(
                _request(app, f"/devices/{PLUG}/records", device_id=PLUG)
            )
        )
        assert plain.status == 200
        assert "0.0" in plain.text
    finally:
        db.close()


def test_route_keeps_one_arg_device_call_for_old_facades() -> None:
    from wattmosaic_engine.api.routes import devices as routes

    class OldFacade:
        def device_v3(self, device_id: str) -> dict[str, Any]:
            return {"subject_id": device_id, "snapshot_id": "ignored"}

        def inference_records(self, device_id: str, *, limit: int = 200) -> list[Any]:
            return []

    app = web.Application()
    app[FACADE_KEY] = OldFacade()
    resp = asyncio.run(
        routes.device(_request(app, "/devices/plug", device_id="plug"))
    )
    assert resp.status == 200
    rec = asyncio.run(
        routes.inference_records(_request(app, "/devices/plug/records", device_id="plug"))
    )
    assert rec.status == 200


def test_device_route_unknown_device_still_404(tmp_path: Path) -> None:
    core, db = _plug_core(tmp_path)
    try:
        from wattmosaic_engine.api.routes import devices as routes

        app = _app(core)
        with pytest.raises(Exception) as excinfo:
            asyncio.run(
                routes.device(
                    _request(app, "/devices/nope", query=f"snapshot_id={S1}", device_id="nope")
                )
            )
        assert getattr(excinfo.value, "status", 404) == 404
    finally:
        db.close()

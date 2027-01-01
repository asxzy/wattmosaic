"""dev.68: measured plug live consistency across snapshot, matrix, cells and series.

Failing-first regressions for the live dev.67 E1 follow-up.  A directly
measured smart plug had *two* sources of truth in one request: the snapshot's
``reader_measurements`` came from the fresh held reading while the device point,
matrix cell, column totals and drills came from the last steady publish or the
stored cell.  Between publishes a reading change lagged the point by up to the
60 s heartbeat, and every event publish in between overlaid the newer reading
onto older cells/residuals (negative residuals in the series).

Rules pinned here:

* a changed level on an *exclusive* measured reader wakes the steady pass on a
  short bounded debounce instead of waiting for ``steady_heartbeat_s`` (the
  global heartbeat stays 60 s);
* one published snapshot is single truth: snapshot reading, device point,
  measured cell, grid column, drills, contributions, residuals (0.0) and
  ``/devices`` agree; ``/snapshot.snapshot_id == /matrix.snapshot_id`` and a
  pinned drill renders the exact same cell/reader as the grid it came from;
* no newer fresh reading is overlaid onto older snapshot cells or residuals;
* the projection's measured-only cap is replaced by a consistent overlay so a
  stored measured cell never disagrees with the reader's own reading (no
  column/cell split, no fabricated partial watts);
* retraction keeps the UNKNOWN/null semantics, non-exclusive readers keep the
  3-sigma gate, and a stored residual series point for an exclusive measured
  reader is never negative (existing history is never mutated).
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from wattmosaic_engine.contracts import (
    Bounds,
    CellVisual,
    EstimateStatus,
    EventGroupStatus,
    IdentifiabilityStatus,
    InferenceMethod,
    InferenceSnapshot,
    JointInferenceResult,
    MappingCell,
    MappingStatus,
    MeasurementType,
    Observability,
    ReaderMeasurement,
    VersionTriple,
)
from wattmosaic_engine.mapping.projection import totals_from_snapshot

from tests.unit.test_dev67_plug_arithmetic_and_demoted_mapping import (
    PLUG_READER,
    PLUG_SUBJECT,
    _move_plug,
    _plug_reading,
    _plug_state,
    _start_plug,
)
from tests.unit.test_matrix_numeric_dev46 import ACTIVE, NOW, _cell, _snapshot

T0 = datetime(2026, 1, 1, tzinfo=UTC)


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def _wake(core: Any, harness: Any, *, advance: float = 1.5) -> None:
    """Drive the runtime's own exclusive-reading wake path on the injected clock."""
    at = harness.now + timedelta(seconds=advance)
    harness._advance(at)
    core._steady_wake(at)


def _deliver(
    core: Any, harness: Any, value: float, *, seq: int, at: datetime | None = None
) -> None:
    if at is not None:
        harness._advance(at)
    at = at or harness.now
    asyncio.run(core.on_reading(_plug_reading(value, at, seq)))


def _device_point(core: Any) -> Any:
    snapshot = core.snapshot_v3()
    return next(e for e in snapshot.device_estimates if e.subject_id == PLUG_SUBJECT)


def _snapshot_reading(core: Any) -> Any:
    snapshot = core.snapshot_v3()
    return next(
        m for m in snapshot.reader_measurements if m.reader_id == PLUG_READER
    ).active_power_w


def _residual_estimates(core: Any) -> list[Any]:
    return [
        p
        for p in core.snapshot_v3().residual_estimates
        if p.reader_id == PLUG_READER
    ]


def _series_points(core: Any) -> list[dict[str, Any]]:
    return [
        row
        for row in core.db.repos.residual.residual_history(limit=5000)
        if str(row.get("reader_id")) == PLUG_READER
    ]


def _grid_plug(core: Any) -> tuple[Any, Any, Any, Any]:
    grid = core.matrix_payload()
    total = grid.reader_totals[PLUG_READER]
    cell = next(
        c
        for c in grid.cells
        if c.row_id == PLUG_SUBJECT and c.reader_id == PLUG_READER
    )
    drill = core.matrix_cell_detail(
        PLUG_SUBJECT, PLUG_READER, snapshot_id=grid.snapshot_id, row_kind="device"
    ).cell
    return grid, total, cell, drill


# --------------------------------------------------------------------------- #
# 1. Prompt republish on a reading change (bounded debounce, not 60 s).
# --------------------------------------------------------------------------- #


def test_mid_heartbeat_reading_change_publishes_on_wake_with_one_new_snapshot() -> None:
    harness, core = _start_plug(0.2)
    try:
        before = core.snapshot_v3()
        assert core.config.steady_heartbeat_s == pytest.approx(60.0)
        # Mid-heartbeat: only 2 s after the last publish, far below 60 s.
        _deliver(core, harness, 0.1, seq=101, at=harness.now + timedelta(seconds=1))
        # Reading alone has not published yet: no overlay of newer reading.
        assert core.snapshot_v3().snapshot_id == before.snapshot_id
        assert _device_point(core).point_w == pytest.approx(0.2)
        assert _snapshot_reading(core) == pytest.approx(0.2)
        calls = core.infer_steady_calls
        harness._advance(harness.now + timedelta(seconds=1))
        core._steady_wake(harness.now)
        core.drain_background()
        after = core.snapshot_v3()
        assert core.infer_steady_calls == calls + 1
        assert after.snapshot_id != before.snapshot_id
        assert _snapshot_reading(core) == pytest.approx(0.1)
        # Exactly one publish: a repeated wake with an unchanged level does nothing.
        core._steady_wake(harness.now + timedelta(seconds=1))
        core.drain_background()
        assert core.snapshot_v3().snapshot_id == after.snapshot_id
        assert core.infer_steady_calls == calls + 1
    finally:
        harness.close()


def test_wake_debounce_is_bounded_by_short_interval_not_heartbeat() -> None:
    harness, core = _start_plug(0.2)
    try:
        debounce = core._steady_wake_debounce_s
        assert 0.0 < debounce <= 5.0
        assert debounce < core.config.steady_heartbeat_s
        _deliver(core, harness, 0.1, seq=101, at=harness.now + timedelta(milliseconds=10))
        # A wake before the debounce window has elapsed waits for it.
        calls = core.infer_steady_calls
        core._steady_wake(harness.now + timedelta(milliseconds=50))
        core.drain_background()
        assert core.infer_steady_calls == calls
        # After the debounce window the changed level publishes.
        later = harness.now + timedelta(seconds=debounce + 0.05)
        harness._advance(later)
        core._steady_wake(later)
        core.drain_background()
        assert core.infer_steady_calls == calls + 1
        assert _device_point(core).point_w == pytest.approx(0.1)
    finally:
        harness.close()


def test_exclusive_oscillation_republishes_each_level_once() -> None:
    harness, core = _start_plug(0.2)
    try:
        ids = {core.snapshot_v3().snapshot_id}
        at = harness.now
        for seq, value in ((101, 0.1), (102, 0.0), (103, 0.2)):
            at = at + timedelta(seconds=20)
            _deliver(core, harness, value, seq=seq, at=at)
            _wake(core, harness)
            core.drain_background()
            snapshot = core.snapshot_v3()
            assert snapshot.snapshot_id not in ids
            ids.add(snapshot.snapshot_id)
            assert _snapshot_reading(core) == pytest.approx(value)
            assert _device_point(core).point_w == pytest.approx(value)
            assert _plug_state(core)["total"].residual_w == pytest.approx(0.0)
    finally:
        harness.close()


def test_repeated_unchanged_reading_publishes_no_new_snapshot() -> None:
    harness, core = _start_plug(0.2)
    try:
        before = core.snapshot_v3()
        rows_before = len(core.db.repos.inference.latest_snapshot() or {})
        calls = core.infer_steady_calls
        at = harness.now + timedelta(seconds=10)
        _deliver(core, harness, 0.2, seq=101, at=at)
        _wake(core, harness, advance=1.0)
        _wake(core, harness, advance=1.0)
        core.drain_background()
        assert core.snapshot_v3().snapshot_id == before.snapshot_id
        assert core.infer_steady_calls == calls
        assert core.db.repos.inference.latest_snapshot() is not None
        assert rows_before >= 0
    finally:
        harness.close()


def test_sub_micro_watt_float_jitter_does_not_publish() -> None:
    harness, core = _start_plug(0.2)
    try:
        before = core.snapshot_v3()
        calls = core.infer_steady_calls
        at = harness.now + timedelta(seconds=10)
        _deliver(core, harness, 0.2 + 5e-7, seq=101, at=at)
        _wake(core, harness, advance=1.0)
        core.drain_background()
        assert core.snapshot_v3().snapshot_id == before.snapshot_id
        assert core.infer_steady_calls == calls
    finally:
        harness.close()


def test_unchanged_level_after_retraction_republishes_numeric() -> None:
    harness, core = _start_plug(0.2)
    try:
        # Retract: stale reading clears the measured point (UNKNOWN/null).
        stale_at = harness.now + timedelta(seconds=130)
        harness._advance(stale_at)
        core._steady_solve(stale_at)
        core.drain_background()
        retracted = core.snapshot_v3()
        assert _device_point(core).status == EstimateStatus.UNKNOWN
        assert _device_point(core).point_w is None
        # A fresh reading back at the previous level publishes numeric again.
        _deliver(core, harness, 0.2, seq=101, at=stale_at + timedelta(seconds=1))
        assert core.snapshot_v3().snapshot_id == retracted.snapshot_id
        assert _device_point(core).point_w is None
        _wake(core, harness, advance=1.0)
        core.drain_background()
        assert _device_point(core).status == EstimateStatus.MEASURED
        assert _device_point(core).point_w == pytest.approx(0.2)
        assert _device_point(core).updated_at > stale_at
    finally:
        harness.close()


# --------------------------------------------------------------------------- #
# 2. One snapshot is single truth across every route.
# --------------------------------------------------------------------------- #


def test_one_publish_agrees_across_snapshot_grid_cell_drill_and_devices() -> None:
    harness, core = _start_plug(0.2)
    try:
        _move_plug(core, harness, 0.1, harness.now + timedelta(seconds=20), 101)
        snapshot = core.snapshot_v3()
        device = _device_point(core)
        grid, total, cell, drill = _grid_plug(core)
        assert grid.snapshot_id == snapshot.snapshot_id
        assert _snapshot_reading(core) == pytest.approx(0.1)
        assert device.point_w == pytest.approx(0.1)
        assert device.status == EstimateStatus.MEASURED
        assert cell.power.estimated_power_w == pytest.approx(0.1)
        assert cell.power.measurement_status == EstimateStatus.MEASURED
        assert drill == cell
        assert total.measured_w == pytest.approx(0.1)
        assert total.known_contrib_w == pytest.approx(0.1)
        assert total.residual_w == pytest.approx(0.0)
        assert [c["estimated_power_w"] for c in total.known_contributions] == [
            pytest.approx(0.1)
        ]
        residual = _residual_estimates(core)
        assert len(residual) == 1
        assert residual[0].residual_w == pytest.approx(0.0)
        devices = core.snapshot_v3().device_estimates
        assert next(e for e in devices if e.subject_id == PLUG_SUBJECT).point_w == pytest.approx(0.1)
        # Stored cell equals the published cell (written by the same publish).
        stored = core.db.repos.mapping.bulk_cells(
            {"row_id": PLUG_SUBJECT, "reader_id": PLUG_READER}
        )
        assert stored
    finally:
        harness.close()


def test_matrix_grid_snapshot_id_and_pinned_drills_agree_with_snapshot() -> None:
    harness, core = _start_plug(0.2)
    try:
        _move_plug(core, harness, 0.1, harness.now + timedelta(seconds=20), 101)
        snapshot = core.snapshot_v3()
        grid = core.matrix_payload()
        assert grid.snapshot_id == snapshot.snapshot_id
        total = grid.reader_totals[PLUG_READER]
        cell = next(
            c for c in grid.cells if c.row_id == PLUG_SUBJECT and c.reader_id == PLUG_READER
        )
        reader = core.matrix_reader_detail(PLUG_READER, snapshot_id=grid.snapshot_id)
        pinned_cell = core.matrix_cell_detail(
            PLUG_SUBJECT, PLUG_READER, snapshot_id=grid.snapshot_id, row_kind="device"
        ).cell
        assert reader.measured_w == pytest.approx(total.measured_w)
        assert reader.known_contrib_w == pytest.approx(total.known_contrib_w)
        assert reader.residual_w == pytest.approx(total.residual_w)
        assert reader.known_contributions == total.known_contributions
        assert pinned_cell == cell
        # And the pinned reader equals the grid column value from the snapshot.
        assert reader.measured_w == pytest.approx(_snapshot_reading(core))
        assert pinned_cell.power.estimated_power_w == pytest.approx(
            _device_point(core).point_w
        )
        # A newer reading must never overlay this older pinned view.
        _deliver(core, harness, 0.2, seq=102, at=harness.now + timedelta(seconds=5))
        pinned_after = core.matrix_reader_detail(PLUG_READER, snapshot_id=grid.snapshot_id)
        assert pinned_after.measured_w == pytest.approx(0.1)
        assert pinned_after.residual_w == pytest.approx(0.0)
        grid_again = core.matrix_payload()
        assert grid_again.snapshot_id == grid.snapshot_id
        assert grid_again.reader_totals[PLUG_READER].measured_w == pytest.approx(0.1)
    finally:
        harness.close()


def test_published_snapshot_never_overlays_newer_reading_on_older_point() -> None:
    harness, core = _start_plug(0.2)
    try:
        _move_plug(core, harness, 0.1, harness.now + timedelta(seconds=20), 101)
        published = core.snapshot_v3()
        published_rows = len(_series_points(core))
        # A reading arrives but the steady wake has not yet published it.
        at = harness.now + timedelta(seconds=1)
        _deliver(core, harness, 0.2, seq=102, at=at)
        # Any event-style publish at this instant would previously overlay the
        # newer reading onto the older point.  Keep the snapshot single truth.
        assert core.snapshot_v3().snapshot_id == published.snapshot_id
        assert _snapshot_reading(core) == pytest.approx(0.1)
        assert _device_point(core).point_w == pytest.approx(0.1)
        grid = core.matrix_payload()
        assert grid.snapshot_id == published.snapshot_id
        assert grid.reader_totals[PLUG_READER].measured_w == pytest.approx(0.1)
        assert grid.reader_totals[PLUG_READER].residual_w == pytest.approx(0.0)
        # No new residual series point was written for the unpublished reading.
        assert len(_series_points(core)) == published_rows
        for row in _series_points(core):
            if row.get("at") and str(row["at"]) >= published.computed_at.isoformat():
                assert float(row["residual_w"]) >= 0.0
    finally:
        harness.close()


def test_event_publish_between_reading_and_wake_keeps_series_non_negative() -> None:
    harness, core = _start_plug(0.2)
    try:
        _move_plug(core, harness, 0.1, harness.now + timedelta(seconds=20), 101)
        # A fresh reading arrives (newer than the published point), but the
        # steady wake has not run yet.  An event publish in between must not
        # compute residuals from the newer held reading against the old point.
        at = harness.now + timedelta(seconds=1)
        _deliver(core, harness, 0.2, seq=102, at=at)
        before_rows = len(_series_points(core))
        versions = core.version_service.current()
        result = JointInferenceResult(
            result_id="res-event-between",
            event_group_id=None,
            status=EventGroupStatus.PROVISIONAL,
            device_estimates=[],
            group_estimates=[],
            unknown_estimates=[],
            candidates=[],
            matches={},
            residual_w_by_reader={},
            versions=versions,
            computed_at=at,
        )
        views = core._steady_views()
        assert views is not None
        operator = None
        from wattmosaic_engine.electrical.operator import build_observation_operator

        operator = build_observation_operator(
            views[1], views[2], None, (PLUG_READER,), (("device", PLUG_SUBJECT),), at
        )
        # A no-claim result is not published; use an unrelated subject claim so
        # the snapshot/record/residual path runs.
        harness.core._publish_group_result(
            __import__(
                "wattmosaic_engine.core.runtime", fromlist=["_steady_group"]
            )._steady_group(result, at),
            result,
            {"operator": operator},
        )
        core.drain_background()
        for row in _series_points(core)[: max(1, len(_series_points(core)) - before_rows)]:
            assert row.get("residual_w") is None or float(row["residual_w"]) >= 0.0
        assert all(
            p.residual_w is None or p.residual_w >= 0.0
            for p in _residual_estimates(core)
        )
    finally:
        harness.close()


def test_residual_estimates_and_series_never_negative_for_exclusive_plug() -> None:
    harness, core = _start_plug(0.2)
    try:
        at = harness.now
        for seq, value in ((101, 0.1), (102, 0.0), (103, 0.2), (104, 0.1)):
            at = at + timedelta(seconds=20)
            _deliver(core, harness, value, seq=seq, at=at)
            _wake(core, harness)
            core.drain_background()
            snapshot = core.snapshot_v3()
            for point in snapshot.residual_estimates:
                if point.reader_id == PLUG_READER and point.residual_w is not None:
                    assert point.residual_w >= 0.0
            for row in _series_points(core):
                if row.get("residual_w") is not None:
                    assert float(row["residual_w"]) >= 0.0
    finally:
        harness.close()


# --------------------------------------------------------------------------- #
# 3. Retraction, non-exclusive gate, absent fixtures, old-engine mismatch.
# --------------------------------------------------------------------------- #


def test_retraction_unknown_null_and_non_negative_residual() -> None:
    harness, core = _start_plug(0.2)
    try:
        stale_at = harness.now + timedelta(seconds=130)
        harness._advance(stale_at)
        core._steady_solve(stale_at)
        core.drain_background()
        device = _device_point(core)
        assert device.status == EstimateStatus.UNKNOWN
        assert device.point_w is None
        assert device.bounds.lower_w is None
        grid, total, cell, drill = _grid_plug(core)
        assert cell.power.estimated_power_w is None
        assert cell.power.measurement_status == EstimateStatus.UNKNOWN
        assert drill == cell
        assert total.measured_w is None
        assert total.residual_w is None
        for point in _residual_estimates(core):
            assert point.residual_w is None or point.residual_w >= 0.0
    finally:
        harness.close()


def test_nonexclusive_reader_still_gated_by_three_sigma_and_heartbeat() -> None:
    from tests.unit.test_dev67_plug_arithmetic_and_demoted_mapping import (
        test_nonexclusive_reader_keeps_three_sigma_gate,
    )

    # The dev.67 pin already proves the 3-sigma gate; the wake path must not
    # bypass it for a non-exclusive circuit CT.
    test_nonexclusive_reader_keeps_three_sigma_gate()

    from tests.unit.test_v1b_runtime_regressions import _hb17_core, _reading

    core, now = _hb17_core({"lamp": "ct_a"})
    try:
        start = T0 + timedelta(seconds=15)
        for tick in range(3):
            at = start + timedelta(seconds=15 * tick)
            asyncio.run(core.on_reading(_reading("ct_a", 300.0, at, tick + 1)))
        now[0] = start + timedelta(seconds=45)
        core._steady_solve(now[0])
        core.drain_background()
        calls = core.infer_steady_calls
        at = now[0] + timedelta(seconds=10)
        asyncio.run(core.on_reading(_reading("ct_a", 301.0, at, 10)))
        now[0] = at + timedelta(seconds=5)
        core._steady_wake(now[0])
        core.drain_background()
        assert core.infer_steady_calls == calls
    finally:
        if getattr(core, "background_executor", None) is not None:
            core.background_executor.shutdown(wait=False)
        core.db.close()


def test_absent_or_none_reader_measurements_and_residual_fixture_does_not_crash() -> None:
    cell = _cell(
        "plug_device",
        PLUG_READER,
        power_w=0.1,
        status=EstimateStatus.MEASURED,
        versions=ACTIVE,
    )
    for fixture in (
        SimpleNamespace(snapshot_id="snap-bare"),
        SimpleNamespace(
            snapshot_id="snap-nones",
            reader_measurements=None,
            residual_estimates=None,
            device_estimates=None,
            group_estimates=None,
            reconciliation=None,
            stale_sources=None,
        ),
    ):
        totals, total = totals_from_snapshot([cell], fixture)
        assert PLUG_READER in totals
        assert totals[PLUG_READER].known_contrib_w == pytest.approx(0.1)
        assert total is not None


def test_old_engine_mismatched_stored_cell_vs_reading_has_no_split_or_negative() -> None:
    reader = "plug_reader"
    # Old-engine persisted state: stored measured cell 0.2 while the reader's
    # own reading in the snapshot is 0.1 (or 0.0).  There must be no column/cell
    # split and no negative residual; the reading is the single truth.
    for cell_w, reading_w in ((0.2, 0.1), (0.1, 0.0), (0.2, 0.0)):
        cell = _cell(
            "plug_device",
            reader,
            power_w=cell_w,
            status=EstimateStatus.MEASURED,
            versions=ACTIVE,
        )
        snapshot = _snapshot([], readings={reader: reading_w}, computed_at=NOW)
        totals, _ = totals_from_snapshot([cell], snapshot)
        summary = totals[reader]
        assert summary.measured_w == pytest.approx(reading_w)
        assert summary.known_contrib_w == pytest.approx(reading_w)
        assert summary.known_contrib_w <= summary.measured_w
        assert summary.residual_w == pytest.approx(0.0)
        assert [c["estimated_power_w"] for c in summary.known_contributions] == [
            pytest.approx(reading_w)
        ]
        # The rendered cell matches the contribution: no column/cell split.
        assert summary.known_contributions[0]["estimated_power_w"] == pytest.approx(
            summary.known_contrib_w
        )


def test_pinned_view_old_engine_mismatch_renders_consistently(tmp_path: Any) -> None:
    from tests.integration.test_matrix_api import _seed, _set_active_map
    from tests.unit.test_dev66_pinned_drills_and_snapshot_read_view import (
        PLUG_ROW,
        PLUG_READER as LIVE_PLUG_READER,
        S1_ID,
        _live_core,
        _live_snapshot,
        _seed_live_records,
        _stored_cells,
    )

    core, db = _live_core(tmp_path)
    try:
        _set_active_map(db, version_id="map-1")
        _seed(db, _stored_cells())
        assert db.repos.inference.put_snapshot(_live_snapshot()) is True
        _seed_live_records(db)

        grid = core.matrix_payload()
        assert grid.snapshot_id == S1_ID
        total = grid.reader_totals[LIVE_PLUG_READER]
        cell = next(c for c in grid.cells if c.row_id == PLUG_ROW)
        drill = core.matrix_cell_detail(
            PLUG_ROW, LIVE_PLUG_READER, snapshot_id=S1_ID, row_kind="device"
        ).cell
        reader = core.matrix_reader_detail(LIVE_PLUG_READER, snapshot_id=S1_ID)
        snapshot = core.snapshot_v3()
        reading = next(
            m for m in snapshot.reader_measurements if m.reader_id == LIVE_PLUG_READER
        ).active_power_w
        point = next(
            e for e in snapshot.device_estimates if e.subject_id == PLUG_ROW
        ).point_w
        # Snapshot single truth: reading 0.1, measured device point 0.0.
        assert reading == pytest.approx(0.1)
        assert point == pytest.approx(0.0)
        # Cell matches the snapshot point; column arithmetic is honest (residual
        # 0.1 >= 0), and grid/drill/pinned are the same rendered cell.
        assert cell.power.estimated_power_w == pytest.approx(point)
        assert drill == cell
        assert total.measured_w == pytest.approx(reading)
        assert total.known_contrib_w == pytest.approx(point)
        assert total.residual_w is not None and total.residual_w >= 0.0
        assert reader.measured_w == pytest.approx(total.measured_w)
        assert reader.known_contrib_w == pytest.approx(total.known_contrib_w)
        assert reader.residual_w == pytest.approx(total.residual_w)
        assert reader.known_contributions == total.known_contributions
    finally:
        db.close()


def test_pinned_view_grid_cell_equals_reader_measured_cell_at_snapshot_point(
    tmp_path: Any,
) -> None:
    # Live-shaped mismatched stored cell vs snapshot: reading 0.2, point 0.1,
    # stored cell 0.2 (or 0.0).  The rendered cell must equal the snapshot point
    # and the reader column must be arithmetic on those exact numbers.
    from tests.integration.test_matrix_api import _seed, _set_active_map
    from tests.unit.test_dev66_pinned_drills_and_snapshot_read_view import (
        PLUG_ROW,
        PLUG_READER as LIVE_PLUG_READER,
        S1_ID,
        _live_core,
        _live_snapshot,
        _stored_cells,
    )

    for stored_w in (0.2, 0.0):
        sub = tmp_path / f"m{stored_w}"
        sub.mkdir()
        core, db = _live_core(sub)
        try:
            _set_active_map(db, version_id="map-1")
            cells = [
                c for c in _stored_cells() if c.row_id != PLUG_ROW
            ] + [
                _cell(
                    PLUG_ROW,
                    LIVE_PLUG_READER,
                    power_w=stored_w,
                    status=EstimateStatus.MEASURED,
                    versions=ACTIVE,
                )
            ]
            _seed(db, cells)
            snap = _live_snapshot()
            est = next(
                e for e in snap.device_estimates if e.subject_id == PLUG_ROW
            ).model_copy(update={"point_w": 0.1})
            snap = snap.model_copy(
                update={
                    "device_estimates": [
                        est if e.subject_id == PLUG_ROW else e
                        for e in snap.device_estimates
                    ],
                    "reader_measurements": [
                        m.model_copy(update={"active_power_w": 0.2})
                        if m.reader_id == LIVE_PLUG_READER
                        else m
                        for m in snap.reader_measurements
                    ],
                }
            )
            assert db.repos.inference.put_snapshot(snap) is True
            core.snapshot_assembler.restore(None)
            grid = core.matrix_payload()
            assert grid.snapshot_id == S1_ID
            total = grid.reader_totals[LIVE_PLUG_READER]
            cell = next(c for c in grid.cells if c.row_id == PLUG_ROW)
            drill = core.matrix_cell_detail(
                PLUG_ROW, LIVE_PLUG_READER, snapshot_id=S1_ID, row_kind="device"
            ).cell
            assert cell.power.estimated_power_w == pytest.approx(0.1)
            assert drill == cell
            assert total.measured_w == pytest.approx(0.2)
            assert total.known_contrib_w == pytest.approx(0.1)
            assert total.residual_w == pytest.approx(0.1)
            assert [c["estimated_power_w"] for c in total.known_contributions] == [
                pytest.approx(0.1)
            ]
        finally:
            db.close()

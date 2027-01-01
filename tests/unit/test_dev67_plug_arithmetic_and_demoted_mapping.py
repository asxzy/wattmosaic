"""dev.67: measured-plug arithmetic consistency and demoted-cell mapping honesty.

Two live dev.66 review findings:

* **E1 -- the measured plug contradicts itself across routes.**  The steady
  publish gate compared an exclusive reader's level against its last published
  value with a ``3 * sigma`` tolerance (sigma floor 1.0 W), so a smart plug
  moving 0.2 -> 0.1 W (or 0.0 -> 0.2 -> 0.1 W) was never re-published.  The
  device/snapshot kept the stale 0.2 W, the matrix cell stayed 0.2 W while the
  reader's own reading was 0.1 W, ``reader_totals`` showed ``measured 0.1`` and
  ``known 0.2`` with a null residual, and the panel printed an "exceeds the
  measured reading" warning on the only directly measured load.  An exclusive
  reader must re-publish every changed level (it measures its subject); only
  non-exclusive readers keep the 3-sigma steady gate.  The matrix projection
  also refuses to publish ``known_contrib_w > measured_w`` for a reader whose
  known contributions are all MEASURED cells: the measured-only known total is
  bounded by the reader's own reading (residual 0, never negative/exceeds).
* **E2 -- demoted current-view cells still say Mapping status Confirmed.**
  ``_demoted_cell`` neutralised power, bounds, measurement status,
  identifiability and confidence but left the stored mapping block intact, so
  the grid and pinned cell drills rendered ``Mapping status Confirmed`` beside
  an em-dash estimate on demoted rows (vanity, theater, strip L2, strip ct2).
  A demoted current-view cell must neutralise the mapping block too
  (status/observability/relation/confidence + visual unknown), while history
  (``mapping_history``) and the ``at=`` historical view stay raw, a measured
  plug cell stays CONFIRMED/MEASURED, and a non-demoted provisional cell keeps
  its provisional mapping.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from wattmosaic_engine.contracts import (
    CellVisual,
    EstimateStatus,
    IdentifiabilityStatus,
    MappingStatus,
    MeasurementType,
    Observability,
    ReaderMeasurement,
)
from wattmosaic_engine.mapping.projection import totals_from_snapshot
from wattmosaic_engine.mapping.service import MatrixService

from tests.integration.test_matrix_api import _seed
from tests.unit.test_direct_measured_plug_item189 import _harness as _plug_harness
from tests.unit.test_matrix_numeric_dev46 import (
    ACTIVE,
    NOW,
    _cell,
    _snapshot,
    _Source,
)
from tests.unit.test_v1b_runtime_regressions import _hb17_core, _reading

T0 = datetime(2026, 1, 1, tzinfo=UTC)
PLUG_READER = "ct_plug"
PLUG_SUBJECT = "tv"


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def _plug_reading(value: float, at: datetime, seq: int) -> ReaderMeasurement:
    return ReaderMeasurement(
        reader_id=PLUG_READER,
        observed_at=at,
        received_at=at,
        active_power_w=value,
        phase="l1",
        leg=None,
        voltage_reference_v=None,
        measurement_type=MeasurementType.INSTANTANEOUS,
        measurement_window_ms=1000,
        calibration_version="t@1",
        measurement_basis="instantaneous",
        quality_flags=[],
        sequence=seq,
    )


def _start_plug(value: float):
    harness, observation = _plug_harness(plug_value=value)
    harness.run(observation)
    core = harness.core
    core._steady_solve(harness.now)
    core.drain_background()
    return harness, core


def _move_plug(core: Any, harness: Any, value: float, at: datetime, seq: int) -> None:
    """Deliver one new plug reading at ``at`` and run the steady solve."""
    asyncio.run(core.on_reading(_plug_reading(value, at, seq)))
    harness._advance(at + timedelta(seconds=5))
    core._steady_solve(harness.now)
    core.drain_background()


def _plug_state(core: Any) -> dict[str, Any]:
    snapshot = core.snapshot_v3()
    device = next(
        e for e in snapshot.device_estimates if e.subject_id == PLUG_SUBJECT
    )
    reading = next(
        m for m in snapshot.reader_measurements if m.reader_id == PLUG_READER
    )
    residual = next(
        (
            p
            for p in snapshot.residual_estimates
            if p.reader_id == PLUG_READER
        ),
        None,
    )
    payload = core.matrix_payload()
    total = payload.reader_totals[PLUG_READER]
    cells = [c for c in payload.cells if c.reader_id == PLUG_READER]
    cell = next(c for c in cells if c.row_id == PLUG_SUBJECT)
    return {
        "device": device,
        "reading": reading.active_power_w,
        "snapshot_residual": None if residual is None else residual.residual_w,
        "total": total,
        "cell": cell,
    }


# --------------------------------------------------------------------------- #
# E1 — exclusive reader re-publishes every changed measured level.
# --------------------------------------------------------------------------- #


def test_exclusive_reader_move_republishes_consistent_measured_point() -> None:
    harness, core = _start_plug(0.2)
    try:
        before = _plug_state(core)
        assert before["device"].status == EstimateStatus.MEASURED
        assert before["device"].point_w == pytest.approx(0.2)
        assert before["cell"].power.estimated_power_w == pytest.approx(0.2)

        _move_plug(core, harness, 0.1, harness.now + timedelta(seconds=20), 101)
        state = _plug_state(core)
        device = state["device"]
        total = state["total"]
        assert device.status == EstimateStatus.MEASURED
        assert device.point_w == pytest.approx(0.1)
        assert state["reading"] == pytest.approx(0.1)
        assert state["cell"].power.measurement_status == EstimateStatus.MEASURED
        assert state["cell"].power.estimated_power_w == pytest.approx(0.1)
        # Point == cell == measured == known contribution; residual 0, no
        # "known exceeds measured" condition anywhere.
        assert total.measured_w == pytest.approx(0.1)
        assert total.known_contrib_w == pytest.approx(0.1)
        assert total.known_contrib_w <= total.measured_w
        assert total.residual_w == pytest.approx(0.0)
        assert total.residual_w is not None
        assert [c["estimated_power_w"] for c in total.known_contributions] == [
            pytest.approx(0.1)
        ]
        assert state["snapshot_residual"] == pytest.approx(0.0)
        assert device.bounds.lower_w == pytest.approx(0.1)
        assert device.bounds.upper_w == pytest.approx(0.1)
    finally:
        harness.close()


def test_exclusive_reader_zero_to_point_two_to_point_one_republishes_each_move() -> None:
    harness, core = _start_plug(0.0)
    try:
        assert _plug_state(core)["device"].point_w == pytest.approx(0.0)
        at = harness.now
        for seq, value in ((101, 0.2), (102, 0.1)):
            at = at + timedelta(seconds=20)
            _move_plug(core, harness, value, at, seq)
            state = _plug_state(core)
            assert state["device"].status == EstimateStatus.MEASURED
            assert state["device"].point_w == pytest.approx(value)
            assert state["reading"] == pytest.approx(value)
            assert state["cell"].power.estimated_power_w == pytest.approx(value)
            assert state["total"].measured_w == pytest.approx(value)
            assert state["total"].known_contrib_w == pytest.approx(value)
            assert state["total"].residual_w == pytest.approx(0.0)
            assert state["total"].known_contrib_w <= state["total"].measured_w
    finally:
        harness.close()


def test_exclusive_reader_sub_three_sigma_move_republishes() -> None:
    harness, core = _start_plug(0.2)
    try:
        calls = core.infer_steady_calls
        # 0.05 W is far inside 3 * sigma (sigma floor 1.0 W): a non-exclusive
        # reader would skip it, an exclusive measured plug must re-publish.
        _move_plug(core, harness, 0.15, harness.now + timedelta(seconds=20), 101)
        assert core.infer_steady_calls == calls + 1
        state = _plug_state(core)
        assert state["device"].point_w == pytest.approx(0.15)
        assert state["total"].measured_w == pytest.approx(0.15)
        assert state["total"].known_contrib_w == pytest.approx(0.15)
        assert state["total"].residual_w == pytest.approx(0.0)
    finally:
        harness.close()


def test_exclusive_reader_unchanged_level_is_not_republished() -> None:
    harness, core = _start_plug(0.2)
    try:
        calls = core.infer_steady_calls
        core._steady_solve(harness.now)
        core.drain_background()
        assert core.infer_steady_calls == calls
        assert _plug_state(core)["device"].point_w == pytest.approx(0.2)
    finally:
        harness.close()


def test_exclusive_reader_missing_and_stale_retraction_stays_unknown_null() -> None:
    harness, core = _start_plug(0.2)
    try:
        at = harness.now + timedelta(seconds=130)
        harness._advance(at)
        core._steady_solve(at)
        core.drain_background()
        stale_device = _plug_state(core)["device"]
        assert stale_device.status == EstimateStatus.UNKNOWN
        assert stale_device.point_w is None
        assert stale_device.bounds.lower_w is None

        # A fresh reading re-publishes (the retraction cleared the old gate).
        _move_plug(core, harness, 0.2, at + timedelta(seconds=5), 101)
        assert _plug_state(core)["device"].status == EstimateStatus.MEASURED
        assert _plug_state(core)["device"].point_w == pytest.approx(0.2)

        missing_at = harness.now + timedelta(seconds=601)
        harness._advance(missing_at)
        core._steady_solve(missing_at)
        core.drain_background()
        missing_device = _plug_state(core)["device"]
        assert missing_device.status == EstimateStatus.UNKNOWN
        assert missing_device.point_w is None
        assert missing_device.bounds.lower_w is None
    finally:
        harness.close()


def test_nonexclusive_reader_keeps_three_sigma_gate() -> None:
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

        # Small shift (< 3 sigma) stays gated for a non-exclusive circuit CT.
        at = now[0] + timedelta(seconds=120)
        asyncio.run(core.on_reading(_reading("ct_a", 301.0, at, 10)))
        now[0] = at + timedelta(seconds=5)
        core._steady_solve(now[0])
        core.drain_background()
        assert core.infer_steady_calls == calls

        # A >3 sigma move publishes.
        at = now[0] + timedelta(seconds=120)
        asyncio.run(core.on_reading(_reading("ct_a", 312.0, at, 11)))
        now[0] = at + timedelta(seconds=5)
        core._steady_solve(now[0])
        core.drain_background()
        assert core.infer_steady_calls == calls + 1
    finally:
        if getattr(core, "background_executor", None) is not None:
            core.background_executor.shutdown(wait=False)
        core.db.close()


# --------------------------------------------------------------------------- #
# E1 — projection guard: measured-only known contributions never exceed the
# reader's own reading.
# --------------------------------------------------------------------------- #


def test_totals_from_snapshot_measured_only_reader_never_exceeds_measured() -> None:
    reader = "plug_reader"
    cell = _cell(
        "plug_device",
        reader,
        power_w=0.2,
        status=EstimateStatus.MEASURED,
        versions=ACTIVE,
    )
    snapshot = _snapshot([], readings={reader: 0.1}, computed_at=NOW)
    totals, _ = totals_from_snapshot([cell], snapshot)
    summary = totals[reader]
    assert summary.measured_w == pytest.approx(0.1)
    assert summary.known_contrib_w == pytest.approx(0.1)
    assert summary.known_contrib_w <= summary.measured_w
    assert summary.residual_w == pytest.approx(0.0)
    assert [c["estimated_power_w"] for c in summary.known_contributions] == [
        pytest.approx(0.1)
    ]
    assert summary.known_contributions_estimated is False

    # Stored measured cell 0.1 vs reading 0.0: known 0.0, residual 0.0.
    zero_cell = _cell(
        "plug_device",
        reader,
        power_w=0.1,
        status=EstimateStatus.MEASURED,
        versions=ACTIVE,
    )
    zero_snapshot = _snapshot([], readings={reader: 0.0}, computed_at=NOW)
    zero_totals, _ = totals_from_snapshot([zero_cell], zero_snapshot)
    zero = zero_totals[reader]
    assert zero.measured_w == pytest.approx(0.0)
    assert zero.known_contrib_w == pytest.approx(0.0)
    assert zero.residual_w == pytest.approx(0.0)


def test_totals_from_snapshot_mixed_and_estimated_known_keeps_honest_null() -> None:
    reader = "mixed_reader"
    measured = _cell(
        "measured_plug",
        reader,
        power_w=0.1,
        status=EstimateStatus.MEASURED,
        versions=ACTIVE,
    )
    estimated = _cell(
        "estimated_lights",
        reader,
        power_w=80.0,
        status=EstimateStatus.ESTIMATED,
        versions=ACTIVE,
    )
    snapshot = _snapshot([], readings={reader: 4.297}, computed_at=NOW)
    totals, _ = totals_from_snapshot([measured, estimated], snapshot)
    summary = totals[reader]
    # Mixed measured + estimated: never clamped; honest null residual.
    assert summary.known_contrib_w == pytest.approx(80.1)
    assert summary.residual_w is None
    assert summary.known_contributions_estimated is False

    # Estimated-only contributions are never clamped either (dev.54/dev.55).
    est_reader = "est_reader"
    est_snapshot = _snapshot([], readings={est_reader: 4.297}, computed_at=NOW)
    est_totals, _ = totals_from_snapshot([estimated], est_snapshot)
    assert est_totals[reader].known_contrib_w == pytest.approx(80.0)
    assert est_totals[reader].residual_w is None


def test_totals_from_snapshot_tolerates_absent_or_none_snapshot_fields() -> None:
    reader = "plug_reader"
    cell = _cell(
        "plug_device",
        reader,
        power_w=0.1,
        status=EstimateStatus.MEASURED,
        versions=ACTIVE,
    )
    bare = SimpleNamespace(
        snapshot_id="snap-bare",
        reader_measurements=None,
        residual_estimates=None,
        device_estimates=None,
        group_estimates=None,
        reconciliation=None,
        stale_sources=None,
    )
    totals, total = totals_from_snapshot([cell], bare)
    assert totals[reader].measured_w is None
    assert totals[reader].known_contrib_w == pytest.approx(0.1)
    assert total.total_w is None
    empty = SimpleNamespace(snapshot_id="snap-empty")
    totals2, _ = totals_from_snapshot([], empty)
    assert totals2 == {}


# --------------------------------------------------------------------------- #
# E2 — demoted current-view cells never publish a confirmed mapping.
# --------------------------------------------------------------------------- #


def test_demoted_current_view_cells_do_not_publish_confirmed_mapping(
    tmp_path: Any,
) -> None:
    from tests.integration.test_matrix_api import _set_active_map
    from tests.unit.test_dev66_pinned_drills_and_snapshot_read_view import (
        CT1,
        CT2,
        PLUG_ROW,
        S1_ID,
        STAIRS,
        STRIP,
        THEATER,
        TOILET,
        VANITY,
        _live_core,
        _live_snapshot,
        _seed_live_records,
        _stored_cells,
    )
    from tests.unit.test_dev66_pinned_drills_and_snapshot_read_view import (
        PLUG_READER as LIVE_PLUG_READER,
    )

    core, db = _live_core(tmp_path)
    try:
        _set_active_map(db, version_id="map-1")
        cells = _stored_cells()
        cells.append(
            _cell(
                STAIRS,
                CT1,
                power_w=None,
                mapping_status=MappingStatus.PROVISIONAL,
                observability=Observability.UNKNOWN,
                visual=CellVisual.PROVISIONAL,
                status=EstimateStatus.UNKNOWN,
                ident=IdentifiabilityStatus.INSUFFICIENT_EVIDENCE,
                versions=ACTIVE,
            )
        )
        _seed(db, cells)
        assert db.repos.inference.put_snapshot(_live_snapshot()) is True
        _seed_live_records(db)

        grid = core.matrix_payload()
        by_key = {(c.row_id, c.reader_id): c for c in grid.cells}
        for subject, reader_id in (
            (TOILET, CT1),
            (VANITY, CT1),
            (THEATER, CT1),
            (STRIP, CT2),
        ):
            cell = by_key[(subject, reader_id)]
            assert cell.mapping.mapping_status == MappingStatus.UNKNOWN, subject
            assert cell.mapping.mapping_status != MappingStatus.CONFIRMED, subject
            assert cell.mapping.observability == Observability.UNKNOWN, subject
            assert cell.mapping.relation_type is None, subject
            assert cell.mapping.mapping_confidence is None, subject
            assert cell.visual == CellVisual.UNKNOWN, subject
            detail = core.matrix_cell_detail(subject, reader_id, snapshot_id=S1_ID).cell
            assert detail.mapping.mapping_status == MappingStatus.UNKNOWN, subject
            assert detail.mapping.observability == Observability.UNKNOWN, subject
            assert detail.visual == CellVisual.UNKNOWN, subject
            row = core.matrix_row_detail(subject, snapshot_id=S1_ID)
            row_cell = next(c for c in row.cells if c.row_id == subject)
            assert row_cell.mapping.mapping_status == MappingStatus.UNKNOWN, subject
            assert row_cell.visual == CellVisual.UNKNOWN, subject

        # The measured plug keeps its confirmed/direct measured cell.
        plug = by_key[(PLUG_ROW, LIVE_PLUG_READER)]
        assert plug.mapping.mapping_status == MappingStatus.CONFIRMED
        assert plug.mapping.observability == Observability.DIRECT
        assert plug.power.measurement_status == EstimateStatus.MEASURED
        assert plug.power.estimated_power_w == pytest.approx(0.0)
        plug_detail = core.matrix_cell_detail(
            PLUG_ROW, LIVE_PLUG_READER, snapshot_id=S1_ID, row_kind="device"
        ).cell
        assert plug_detail.mapping.mapping_status == MappingStatus.CONFIRMED
        assert plug_detail.power.estimated_power_w == pytest.approx(0.0)

        # A non-demoted provisional cell stays provisional (never rewritten).
        provisional = by_key[(STAIRS, CT1)]
        assert provisional.mapping.mapping_status == MappingStatus.PROVISIONAL
        assert provisional.mapping.observability == Observability.UNKNOWN
        assert provisional.visual == CellVisual.PROVISIONAL
        prov_detail = core.matrix_cell_detail(STAIRS, CT1, snapshot_id=S1_ID).cell
        assert prov_detail.mapping.mapping_status == MappingStatus.PROVISIONAL
    finally:
        db.close()


def test_demoted_mapping_history_and_at_view_stay_raw(tmp_path: Any) -> None:
    from tests.integration.test_matrix_api import _set_active_map
    from tests.unit.test_dev66_pinned_drills_and_snapshot_read_view import (
        CT1,
        PLUG_ROW,
        S1_ID,
        TOILET,
        _live_core,
        _live_snapshot,
        _seed_live_records,
        _stored_cells,
    )
    from tests.unit.test_dev66_pinned_drills_and_snapshot_read_view import (
        PLUG_READER as LIVE_PLUG_READER,
    )

    core, db = _live_core(tmp_path)
    try:
        _set_active_map(db, version_id="map-1")
        _seed(db, _stored_cells())
        assert db.repos.inference.put_snapshot(_live_snapshot()) is True
        _seed_live_records(db)

        row = core.matrix_row_detail(TOILET, snapshot_id=S1_ID)
        assert row.mapping_history
        assert all(
            entry["mapping_status"] == "confirmed" for entry in row.mapping_history
        )
        detail = core.matrix_cell_detail(TOILET, CT1, snapshot_id=S1_ID)
        assert detail.mapping_history
        assert [
            e.mapping.mapping_status for e in detail.mapping_history
        ] == [MappingStatus.CONFIRMED]
        assert [e.power.estimated_power_w for e in detail.mapping_history] == [
            pytest.approx(9.743)
        ]

        historical = core.matrix_payload({"at": T0.isoformat()})
        hist_cells = {(c.row_id, c.reader_id): c for c in historical.cells}
        assert hist_cells[(TOILET, CT1)].mapping.mapping_status == MappingStatus.CONFIRMED
        assert hist_cells[(PLUG_ROW, LIVE_PLUG_READER)].mapping.mapping_status == (
            MappingStatus.CONFIRMED
        )
    finally:
        db.close()


def test_matrix_service_pure_unit_demotes_mapping_keeps_provisional() -> None:
    demoted = _cell(
        "demoted",
        "r1",
        power_w=80.932,
        mapping_status=MappingStatus.CONFIRMED,
        observability=Observability.DIRECT,
        visual=CellVisual.CONFIRMED_INFERRED,
        status=EstimateStatus.ESTIMATED,
        ident=IdentifiabilityStatus.IDENTIFIABLE,
        versions=ACTIVE,
    )
    provisional = _cell(
        "provisional",
        "r1",
        power_w=None,
        mapping_status=MappingStatus.PROVISIONAL,
        observability=Observability.UNKNOWN,
        visual=CellVisual.PROVISIONAL,
        status=EstimateStatus.UNKNOWN,
        ident=IdentifiabilityStatus.INSUFFICIENT_EVIDENCE,
        versions=ACTIVE,
    )
    service = MatrixService(
        _Source([demoted, provisional]),
        versions=ACTIVE,
        clock=lambda: NOW,
        placed_device_ids=frozenset({"demoted", "provisional"}),
        demoted_subjects=frozenset({"demoted"}),
    )
    payload = service.payload()
    by_id = {c.row_id: c for c in payload.cells}
    view = by_id["demoted"]
    assert view.mapping.mapping_status == MappingStatus.UNKNOWN
    assert view.mapping.observability == Observability.UNKNOWN
    assert view.mapping.relation_type is None
    assert view.mapping.mapping_confidence is None
    assert view.visual == CellVisual.UNKNOWN
    assert view.power.estimated_power_w is None
    keep = by_id["provisional"]
    assert keep.mapping.mapping_status == MappingStatus.PROVISIONAL
    assert keep.mapping.observability == Observability.UNKNOWN
    assert keep.visual == CellVisual.PROVISIONAL

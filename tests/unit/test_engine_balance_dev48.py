"""dev.48 Engine A: balance honesty — unknown_w, matrix fold, reader residuals.

Failing-first pins from the dev.47 live payload:

1. ``/snapshot`` fabricated ``reconciliation.unknown_w = 0.0`` even though no
   unknown-load model existed (persisted snapshot had ``null``).  The read view
   must never fabricate a zero: ``unknown_w`` stays ``null`` and the read-view
   residual still closes ``main_w - identified_w - group_w`` (the unmodelled
   gap lives in the residual); when real unknown estimates exist they stay
   published and are subtracted.
2. ``/matrix`` ``physical_total`` folded the persisted snapshot instead of the
   ``/snapshot`` read view, so residual/total disagreed with reconciliation.
3. A reader's displayed residual ignored its local known contributions (and
   could publish a negative load).  Rule: when the reader has a measured
   value and at least one of known/unknown contributions, displayed residual is
   ``measured - known - unknown`` (absent terms as 0 for this derivation only),
   and a negative result is ``null``.  A reader with no local contributions
   (pass-through parent) or no measurement keeps its snapshot residual point.
   Grid, reader drill and cell drill use the same helpers.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from wattmosaic_engine.contracts import (
    ReconciliationV3,
)
from wattmosaic_engine.mapping.projection import totals_from_snapshot
from wattmosaic_engine.mapping.service import MatrixService

from tests.unit.test_identified_balance_dev46 import (
    EXPECTED_IDENTIFIED,
    _live_core,
    _seed_live_records,
)
from tests.unit.test_matrix_numeric_dev46 import (
    ACTIVE,
    NOW,
    _cell,
    _Source,
)

T0 = datetime(2026, 12, 29, 22, 55, 47, tzinfo=UTC)
FURNACE = "refoss_main_panel_upper_floor_furance"
HUMIDIFIER_READER = "refoss_sub_panel_main_floor_humidifier"
FRIDGE = "refoss_sub_panel_bar_fridge_1"
LIGHTS_CT1 = "refoss_main_panel_lights_ct1"
L2 = "refoss_main_panel_l2"
PLUG = "plug_2b1a8126a74b6d8e4baab1d4ac93c8bf"
EV_CHARGER = "refoss_main_panel_ev_charger"


# --------------------------------------------------------------------------- #
# 1. Read view never fabricates unknown_w = 0.0.
# --------------------------------------------------------------------------- #


def _persisted_no_unknown() -> ReconciliationV3:
    """Persisted reconciliation: root residual only, unknown_w absent (null)."""
    return ReconciliationV3(
        main_w=5173.716,
        identified_w=0.0,
        group_w=0.0,
        unknown_w=None,
        residual_w=4822.085,
    )


def test_read_view_keeps_unknown_w_null_and_closes_residual_against_mains(
    tmp_path: Path,
) -> None:
    """Persisted snapshot with no unknown estimates -> read view stays null."""
    core, db = _live_core(tmp_path, reconciliation=_persisted_no_unknown())
    try:
        _seed_live_records(db)
        snapshot = core.snapshot_v3()
        rec = snapshot.reconciliation

        # No unknown-load model exists: unknown_w is absent, never 0.0.
        assert rec.unknown_w is None
        assert rec.main_w == pytest.approx(5173.716)
        assert rec.identified_w == pytest.approx(EXPECTED_IDENTIFIED)
        assert rec.group_w == pytest.approx(0.0)
        # The unmodelled gap still lives in the residual.
        assert rec.residual_w == pytest.approx(
            5173.716 - EXPECTED_IDENTIFIED - 0.0
        )
        # balance_error_w stays honest: null while a term (unknown) is absent.
        assert rec.balance_error_w is None

        # The raw per-reader residual points are untouched by the read-view close.
        assert snapshot.residual_estimates == core._v3_snapshot().residual_estimates  # noqa: SLF001
    finally:
        db.close()


def test_read_view_subtracts_a_real_unknown_estimate(
    tmp_path: Path,
) -> None:
    core, db = _live_core(
        tmp_path,
        reconciliation=ReconciliationV3(
            main_w=1000.0,
            identified_w=0.0,
            group_w=0.0,
            unknown_w=150.0,
            residual_w=400.0,
        ),
    )
    try:
        rec = core.snapshot_v3().reconciliation
        assert rec.unknown_w == pytest.approx(150.0)
        assert rec.residual_w == pytest.approx(1000.0 - 0.0 - 0.0 - 150.0)
        assert rec.balance_error_w == pytest.approx(0.0)
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# 2. Matrix physical_total folds the same read view as /snapshot.
# --------------------------------------------------------------------------- #


def test_matrix_physical_total_agrees_with_snapshot_read_view_live_shape(
    tmp_path: Path,
) -> None:
    core, db = _live_core(tmp_path, reconciliation=_persisted_no_unknown())
    try:
        _seed_live_records(db)
        snapshot = core.snapshot_v3()
        payload = core.matrix_payload()
        total = payload.physical_total
        rec = snapshot.reconciliation

        assert rec.unknown_w is None
        assert total.unknown_w is None
        assert total.group_w == pytest.approx(rec.group_w)
        assert total.residual_w == pytest.approx(rec.residual_w)
        assert total.total_w == pytest.approx(rec.main_w)
        # measured + identified == reconciliation.identified_w (no double count)
        assert (total.measured_w or 0.0) + (total.identified_w or 0.0) == pytest.approx(
            rec.identified_w
        )
    finally:
        db.close()


def test_totals_from_snapshot_live_numbers_close_to_main() -> None:
    """The exact dev.47 live numbers: residual 3073.369967, total 3446.645."""
    estimates = [
        SimpleNamespace(
            subject_id=f"dev_{i}", point_w=w, status="estimated", identifiability="identifiable"
        )
        for i, w in enumerate(
            [
                116.67149999999992,
                137.141,
                6.8875,
                80.93153257852441,
                9.899500000000005,
                0.0,
                21.544,
            ]
        )
    ]
    estimates.append(
        SimpleNamespace(
            subject_id="plug_fresh", point_w=0.1, status="measured", identifiability="identifiable"
        )
    )
    snapshot = SimpleNamespace(
        versions=ACTIVE,
        reader_measurements=[],  # no per-reader readings needed for the head total
        residual_estimates=[],
        device_estimates=estimates,
        group_estimates=[],
        reconciliation=ReconciliationV3(
            main_w=3446.645,
            identified_w=373.27503257852436,
            group_w=0.0,
            unknown_w=None,
            residual_w=3073.369967421476,
        ),
        stale_sources=[],
    )
    _, total = totals_from_snapshot([], snapshot, root_reader_ids=())
    assert total.measured_w == pytest.approx(0.1)
    assert total.identified_w == pytest.approx(373.17503257852434)
    assert total.group_w == pytest.approx(0.0)
    assert total.unknown_w is None
    assert total.residual_w == pytest.approx(3073.369967421476)
    assert total.total_w == pytest.approx(3446.645)


# --------------------------------------------------------------------------- #
# 3. Reader totals arithmetic: measured − known − unknown, never negative.
# --------------------------------------------------------------------------- #


def _reader_snapshot() -> Any:
    readings = {
        FURNACE: 6.738,
        HUMIDIFIER_READER: 4.149,
        FRIDGE: 2.777,
        LIGHTS_CT1: 58.134,
        L2: 1783.764,
        PLUG: 0.0,
        EV_CHARGER: 4.136,
        "positive_reader": 40.0,
        "stale_reader": 50.0,
    }
    raw_residuals = {
        FURNACE: 6.738,
        HUMIDIFIER_READER: 4.149,
        FRIDGE: 2.777,
        LIGHTS_CT1: -32.697032578524414,
        L2: 1187.9959999999999,
        PLUG: -0.1,
        EV_CHARGER: 4.136,
        "positive_reader": 2.777,
        "stale_reader": 50.0,
    }
    return SimpleNamespace(
        versions=ACTIVE,
        reader_measurements=[
            SimpleNamespace(reader_id=r, active_power_w=w) for r, w in readings.items()
        ],
        residual_estimates=[
            SimpleNamespace(reader_id=r, residual_w=w) for r, w in raw_residuals.items()
        ],
        device_estimates=[],
        group_estimates=[],
        reconciliation=None,
        stale_sources=["stale_reader: missing_sample"],
    )


def _reader_cells() -> list[Any]:
    return [
        _cell("dev_furnace", FURNACE, power_w=137.141),
        _cell("dev_humidifier", HUMIDIFIER_READER, power_w=116.67149999999992),
        _cell("dev_fridge", FRIDGE, power_w=21.644),
        _cell("dev_lights", LIGHTS_CT1, power_w=97.71853257852442),
        _cell("dev_plug", PLUG, power_w=0.1),
        _cell("dev_positive", "positive_reader", power_w=21.644),
    ]


def test_reader_totals_rule_live_shapes() -> None:
    snapshot = _reader_snapshot()
    cells = _reader_cells()
    totals, _ = totals_from_snapshot(cells, snapshot)

    # measured < known: the known watts stay visible, residual is honest null.
    for reader, known in (
        (FURNACE, 137.141),
        (HUMIDIFIER_READER, 116.67149999999992),
        (FRIDGE, 21.644),
        (LIGHTS_CT1, 97.71853257852442),
        (PLUG, 0.1),
    ):
        assert totals[reader].measured_w is not None, reader
        assert totals[reader].known_contrib_w == pytest.approx(known), reader
        assert totals[reader].residual_w is None, reader

    # No local known/unknown contributions: pass-through parent keeps the
    # residual engine's net residual point.
    assert totals[L2].measured_w == pytest.approx(1783.764)
    assert totals[L2].known_contrib_w is None
    assert totals[L2].unknown_w is None
    assert totals[L2].residual_w == pytest.approx(1187.996)
    assert totals[EV_CHARGER].residual_w == pytest.approx(4.136)

    # measured > known: residual = measured - known (raw point overridden).
    assert totals["positive_reader"].measured_w == pytest.approx(40.0)
    assert totals["positive_reader"].known_contrib_w == pytest.approx(21.644)
    assert totals["positive_reader"].residual_w == pytest.approx(18.356)

    # Stale reader: measured and residual stay null with its reason.
    assert totals["stale_reader"].measured_w is None
    assert totals["stale_reader"].residual_w is None


def test_grid_reader_drill_and_cell_drill_use_the_same_reader_totals() -> None:
    snapshot = _reader_snapshot()
    cells = _reader_cells()
    service = MatrixService(_Source(cells), versions=ACTIVE, clock=lambda: NOW)

    grid = service.payload(snapshot=snapshot)
    direct, _ = totals_from_snapshot(cells, snapshot)
    for reader, expected in direct.items():
        got = grid.reader_totals[reader]
        assert got.measured_w == expected.measured_w
        assert got.known_contrib_w == expected.known_contrib_w
        assert got.unknown_w == expected.unknown_w
        assert got.residual_w == expected.residual_w

    for reader, expected in direct.items():
        detail = service.reader_detail(reader, snapshot=snapshot)
        assert detail.measured_w == expected.measured_w, reader
        assert detail.known_contrib_w == expected.known_contrib_w, reader
        assert detail.unknown_w == expected.unknown_w, reader
        assert detail.residual_w == expected.residual_w, reader
        assert detail.residual_w is None or detail.residual_w >= 0.0, reader

    # Cell detail shares the same current view/overlay cells as the grid.
    detail_cell = service.cell_detail("dev_furnace", FURNACE, snapshot=snapshot)
    assert detail_cell.cell.power.estimated_power_w == pytest.approx(137.141)
    grid_cell = next(
        c for c in grid.cells if c.row_id == "dev_furnace" and c.reader_id == FURNACE
    )
    assert detail_cell.cell.power.estimated_power_w == grid_cell.power.estimated_power_w

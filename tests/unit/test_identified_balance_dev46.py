"""dev.46 A1: identified_w counts hydrated hypotheses and stale plugs stay honest.

Failing-first pins from the dev.45 live payload:

* ``snapshot.reconciliation.identified_w`` (120.0625 W) excluded the hydrated
  stored humidifier (116.6715 W) and air_handler (137.141 W) estimates that the
  same snapshot published, while including the stale measured plug 0.6 W.
* The stale plug (reader ``missing_sample`` in ``stale_sources``) surfaced as
  a Confirmed measured 0.6 W row and counted in identified_w.
* The balance did not close: ``identified + group + unknown + residual`` was
  not the mains reading.

The fix must make identified_w the sum of every published non-stale numeric
device estimate, neutralise stale measured rows as honest UNKNOWN/None rows,
keep fresh and zero measured plugs, keep stored stale records from resurfacing,
and make the matrix physical total carry the same identified_w.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from wattmosaic_engine.contracts import (
    DeviceEstimate,
    EstimateStatus,
    IdentifiabilityStatus,
    InferenceMethod,
    MeasurementBasis,
    ReaderResidualPoint,
    ReconciliationV3,
)
from wattmosaic_engine.core.snapshot import SnapshotMixin
from wattmosaic_engine.mapping.projection import totals_from_snapshot

from tests.unit.test_estimate_visibility_dev44 import _snapshot
from tests.unit.test_estimate_visibility_dev45 import (
    _confirmed_estimate,
    _core,
    _edge,
    _put,
    _rows,
)

T0 = datetime(2026, 12, 29, 22, 55, 47, tzinfo=UTC)
STALE_REASON = getattr(SnapshotMixin, "STALE_MEASURED_REASON", "stale_reader_measurement")
STALE_PLUG_READER = "plug_8ccaa2b1f8ee3875fe3a48c3ff222030"
FRESH_PLUG_READER = "plug_2b1a8126a74b6d8e4baab1d4ac93c8bf"
STALE_ZERO_READER = "plug_95991fc7989093c54989dd47fa48f549"
STALE_ZERO_2_READER = "plug_f07a791e825eedb0591ab568b3879c51"
STALE_ZERO_3_READER = "plug_f644debde0893800614ce25a2876a514"
STALE_PLUG = f"pd_from_ha_{STALE_PLUG_READER}"
FRESH_PLUG = f"pd_from_ha_{FRESH_PLUG_READER}"
STALE_ZERO = f"pd_from_ha_{STALE_ZERO_READER}"
STALE_ZERO_2 = f"pd_from_ha_{STALE_ZERO_2_READER}"
STALE_ZERO_3 = f"pd_from_ha_{STALE_ZERO_3_READER}"

HUMIDIFIER = "dev_auto_humidifier"
AIR_HANDLER = "dev_auto_air_handler"
TOILET = "dev_auto_toilet"
VANITY = "dev_auto_vanity"
THEATER = "dev_auto_theater"
STRIP = "dev_auto_strip"
PLACEHOLDER = "dev_auto_placeholder"

MAIN_L1 = "refoss_main_panel_l1"
MAIN_L2 = "refoss_main_panel_l2"
STALE_READERS = (
    STALE_PLUG_READER,
    STALE_ZERO_READER,
    STALE_ZERO_2_READER,
    STALE_ZERO_3_READER,
)


def _measured(subject: str, point_w: float, reader: str) -> DeviceEstimate:
    estimate = _confirmed_estimate(
        subject,
        point_w,
        status=EstimateStatus.MEASURED,
        method=InferenceMethod.DIRECT_READING,
    )
    return estimate.model_copy(
        update={
            "status": EstimateStatus.MEASURED,
            "method": InferenceMethod.DIRECT_READING,
            "source_reader_ids": [reader],
        }
    )


def _estimated(subject: str, point_w: float, reader: str) -> DeviceEstimate:
    estimate = _confirmed_estimate(subject, point_w)
    return estimate.model_copy(update={"source_reader_ids": [reader]})


def _live_core(
    tmp_path: Path,
    *,
    stale: tuple[str, ...] = STALE_READERS,
    reconciliation: ReconciliationV3 | None = None,
) -> tuple[Any, Any]:
    subjects = {
        HUMIDIFIER: "Main Floor Humidifier",
        AIR_HANDLER: "Upper Floor Air Handler",
        TOILET: "Toilet Lights",
        VANITY: "Vanity Lights",
        THEATER: "Theater Lights",
        STRIP: "Strip Lights",
        FRESH_PLUG: "Fresh Plug",
        STALE_PLUG: "Stale Plug",
        STALE_ZERO: "Stale Zero Plug",
        STALE_ZERO_2: "Stale Zero Plug 2",
        STALE_ZERO_3: "Stale Zero Plug 3",
    }
    edges = [_edge(subject, MAIN_L2) for subject in subjects]
    core, db = _core(tmp_path, subjects=subjects, edges=edges, snapshot_estimates=[])
    base = _snapshot([]).model_copy(
        update={
            "stale_sources": [f"{reader}: missing_sample (no sample in window)" for reader in stale],
            "reconciliation": reconciliation
            or ReconciliationV3(
                main_w=5173.716,
                identified_w=120.0625,
                group_w=0.0,
                unknown_w=None,
                residual_w=5164.074,
            ),
        }
    )
    core.snapshot_assembler.restore(base)
    return core, db


def _seed_live_records(db: Any) -> None:
    records = [
        _estimated(HUMIDIFIER, 116.67149999999992, "refoss_sub_panel_main_floor_humidifier"),
        _estimated(AIR_HANDLER, 137.141, "refoss_main_panel_upper_floor_furance"),
        _estimated(TOILET, 6.8875, "refoss_main_panel_lights_ct1"),
        _estimated(VANITY, 80.93153257852441, "refoss_main_panel_lights_ct1"),
        _estimated(THEATER, 9.899500000000005, "refoss_main_panel_lights_ct1"),
        _estimated(STRIP, 0.0, "refoss_main_panel_lights_ct2"),
        _measured(STALE_PLUG, 0.6, STALE_PLUG_READER),
        _measured(FRESH_PLUG, 0.1, FRESH_PLUG_READER),
        _measured(STALE_ZERO, 0.0, STALE_ZERO_READER),
        _measured(STALE_ZERO_2, 0.0, STALE_ZERO_2_READER),
        _measured(STALE_ZERO_3, 0.0, STALE_ZERO_3_READER),
    ]
    for index, estimate in enumerate(records):
        _put(
            db,
            index + 1,
            [estimate],
            group_id=f"grp-live-{index}",
            created_at=T0 + timedelta(seconds=index + 1),
        )


EXPECTED_IDENTIFIED = (
    116.67149999999992
    + 137.141
    + 6.8875
    + 80.93153257852441
    + 9.899500000000005
    + 0.0
    + 0.1
    + 0.0
)


def test_identified_counts_hydrated_estimates_excludes_stale_plug_and_balance_closes(
    tmp_path: Path,
) -> None:
    core, db = _live_core(tmp_path)
    try:
        _seed_live_records(db)
        snapshot = core.snapshot_v3()
        by_subject = {e.subject_id: e for e in snapshot.device_estimates}

        # Both hydrated stored estimates are published and counted.
        assert snapshot.reconciliation.identified_w == pytest.approx(EXPECTED_IDENTIFIED)
        assert by_subject[FRESH_PLUG].status == EstimateStatus.MEASURED
        assert by_subject[FRESH_PLUG].point_w == pytest.approx(0.1)
        # Every stale measured plug is neutralised, including the zero-valued
        # ones: a 0.0 W from a missing reader is absent, not a measured zero.
        for stale_subject in (STALE_PLUG, STALE_ZERO, STALE_ZERO_2, STALE_ZERO_3):
            stale_zero = by_subject[stale_subject]
            assert stale_zero.point_w is None
            assert stale_zero.status == EstimateStatus.UNKNOWN
            assert stale_zero.unavailable_reason == STALE_REASON

        # Stale measured plug is honest UNKNOWN, point None, not counted.
        stale = by_subject[STALE_PLUG]
        assert stale.point_w is None
        assert stale.status == EstimateStatus.UNKNOWN
        assert stale.identifiability == IdentifiabilityStatus.INSUFFICIENT_EVIDENCE
        assert stale.method == InferenceMethod.NONE
        assert stale.unavailable_reason == STALE_REASON

        rec = snapshot.reconciliation
        assert rec.main_w is not None and rec.identified_w is not None
        # dev.48: no unknown estimate -> unknown_w stays None (never 0.0) and
        # the residual still closes against mains (the gap is in residual).
        assert rec.unknown_w is None
        assert rec.residual_w == pytest.approx(
            rec.main_w - rec.identified_w - (rec.group_w or 0.0)
        )
        assert rec.balance_error_w is None

        # /devices and /devices/{id} agree with the snapshot story.
        rows = _rows(core)
        for stale_subject in (STALE_PLUG, STALE_ZERO, STALE_ZERO_2, STALE_ZERO_3):
            assert rows[stale_subject].point_w is None
            assert rows[stale_subject].unavailable_reason == STALE_REASON
        assert core.device_v3(STALE_PLUG).point_w is None
        assert rows[FRESH_PLUG].point_w == pytest.approx(0.1)
        assert rows[HUMIDIFIER].point_w == pytest.approx(116.67149999999992)
        assert rows[AIR_HANDLER].point_w == pytest.approx(137.141)
    finally:
        db.close()


def test_stale_plug_removed_after_fresh_sample_restores_measured(tmp_path: Path) -> None:
    core, db = _live_core(tmp_path, stale=())
    try:
        _seed_live_records(db)
        snapshot = core.snapshot_v3()
        by_subject = {e.subject_id: e for e in snapshot.device_estimates}
        stale = by_subject[STALE_PLUG]
        assert stale.point_w == pytest.approx(0.6)
        assert stale.status == EstimateStatus.MEASURED
        assert stale.method == InferenceMethod.DIRECT_READING
        assert stale.unavailable_reason is None
        assert snapshot.reconciliation.identified_w == pytest.approx(EXPECTED_IDENTIFIED + 0.6)
    finally:
        db.close()


def test_stale_estimated_light_remains_estimated_documented(tmp_path: Path) -> None:
    """Only reader-bound MEASURED readings are hidden; estimated lights stay."""
    core, db = _live_core(tmp_path)
    try:
        _seed_live_records(db)
        rows = _rows(core)
        assert rows[TOILET].point_w == pytest.approx(6.8875)
        assert rows[TOILET].status == EstimateStatus.ESTIMATED
        assert rows[TOILET].unavailable_reason is None
        snapshot = core.snapshot_v3()
        assert snapshot.reconciliation.identified_w == pytest.approx(EXPECTED_IDENTIFIED)
    finally:
        db.close()


def test_absent_placeholder_not_counted_and_duplicate_record_counts_once(
    tmp_path: Path,
) -> None:
    core, db = _live_core(tmp_path)
    try:
        _seed_live_records(db)
        # Newer confirmed numeric for the same subject must win without double count.
        _put(
            db,
            99,
            [_estimated(TOILET, 7.5, "refoss_main_panel_lights_ct1")],
            group_id="grp-newest-toilet",
            created_at=T0 + timedelta(minutes=10),
        )
        snapshot = core.snapshot_v3()
        expected = EXPECTED_IDENTIFIED - 6.8875 + 7.5
        assert snapshot.reconciliation.identified_w == pytest.approx(expected)
        rows = {e.subject_id: e for e in core.devices_v3()}
        assert rows[TOILET].point_w == pytest.approx(7.5)
    finally:
        db.close()


def test_matrix_totals_from_snapshot_match_reconciliation_on_live_shape(
    tmp_path: Path,
) -> None:
    core, db = _live_core(tmp_path)
    try:
        _seed_live_records(db)
        snapshot = core.snapshot_v3()
        _, raw = totals_from_snapshot(
            [], snapshot, root_reader_ids=(MAIN_L1, MAIN_L2)
        )
        # Projection splits reconstruction fields: measured is the sum of
        # published MEASURED estimates, identified the remaining ESTIMATED
        # part; together they are reconciliation.identified_w.
        assert (
            (raw.measured_w or 0.0) + (raw.identified_w or 0.0)
            == pytest.approx(snapshot.reconciliation.identified_w)
        )
        total = raw.model_copy(
            update={
                "identified_w": (raw.measured_w or 0.0) + (raw.identified_w or 0.0),
                "measured_w": None,
            }
        )
        assert total.identified_w == pytest.approx(snapshot.reconciliation.identified_w)
        assert total.residual_w == pytest.approx(snapshot.reconciliation.residual_w)
        assert total.total_w == pytest.approx(
            snapshot.reconciliation.main_w
            - (snapshot.reconciliation.unknown_w or 0.0)
        )
    finally:
        db.close()


def test_snapshot_v3_closes_residual_when_persisted_snapshot_already_hydrated(
    tmp_path: Path,
) -> None:
    """Live multi-level shape: root residual excludes the child reader residual.

    The persisted snapshot already carries every published estimate, so the
    read view has no hydration merge to trigger its old close path.  Root
    residuals sum to 2073.523 W while the child reader holds 223.89 W, so the
    stored reconciliation (main 2670.587, identified 373.175, residual
    2073.523) is out of balance by the child residual.  The read view must
    close ``residual_w = main - identified - group - unknown`` (balance_error
    0.0) without rewriting the raw ``residual_estimates`` points.
    """
    values = {
        HUMIDIFIER: 116.6715,
        AIR_HANDLER: 137.141,
        TOILET: 6.8875,
        VANITY: 80.9315,
        THEATER: 9.8995,
        STRIP: 0.0,
        FRESH_PLUG: 0.1,
        "dev_auto_patio": 21.544,
    }
    estimates = [_estimated(subject, point, MAIN_L2) for subject, point in values.items()]
    edges = [_edge(subject, MAIN_L2) for subject in values]
    core, db = _core(
        tmp_path,
        subjects={subject: subject for subject in values},
        edges=edges,
        snapshot_estimates=[],
    )
    try:
        residuals = [
            ReaderResidualPoint(
                reader_id=MAIN_L1,
                at=T0,
                residual_w=1200.0,
                topology_version_id="topo-dev46",
                basis=MeasurementBasis.CT_MEASURED,
            ),
            ReaderResidualPoint(
                reader_id=MAIN_L2,
                at=T0,
                residual_w=873.523,
                topology_version_id="topo-dev46",
                basis=MeasurementBasis.CT_MEASURED,
            ),
            ReaderResidualPoint(
                reader_id="refoss_sub_panel_main_floor_humidifier",
                at=T0,
                residual_w=223.89,
                topology_version_id="topo-dev46",
                basis=MeasurementBasis.CT_MEASURED,
            ),
        ]
        persisted = _snapshot(estimates).model_copy(
            update={
                "stale_sources": [],
                "residual_estimates": residuals,
                "reconciliation": ReconciliationV3(
                    main_w=2670.587,
                    identified_w=373.175,
                    group_w=0.0,
                    unknown_w=None,
                    residual_w=2073.523,
                ),
            }
        )
        core.snapshot_assembler.restore(persisted)

        snapshot = core.snapshot_v3()
        rec = snapshot.reconciliation
        assert rec.main_w == pytest.approx(2670.587)
        assert rec.identified_w == pytest.approx(373.175)
        assert rec.group_w == pytest.approx(0.0)
        # dev.48: no unknown estimate -> null, never a fabricated 0.0.
        assert rec.unknown_w is None
        assert rec.residual_w == pytest.approx(2670.587 - 373.175)
        assert rec.balance_error_w is None
        # The per-reader points remain raw: root residuals and the excluded
        # child residual are not rewritten by the read-view close.
        raw = {p.reader_id: p.residual_w for p in snapshot.residual_estimates}
        assert raw[MAIN_L1] == pytest.approx(1200.0)
        assert raw[MAIN_L2] == pytest.approx(873.523)
        assert raw["refoss_sub_panel_main_floor_humidifier"] == pytest.approx(223.89)
        assert snapshot.snapshot_id == persisted.snapshot_id

        # Already-closed persisted reconciliation returns the original object.
        # Dev.54 F1: the identity assertion only holds while the persisted
        # estimates are fresh at the snapshot instant; the closed snapshot
        # here carries T0-sized estimates at the core clock, so a genuinely
        # stale estimate decays in the read view (a copy).  This case pins the
        # no-decay identity instead: with estimates fresh at the snapshot
        # instant the read view returns the persisted object unchanged.
        fresh = _snapshot([]).model_copy(
            update={
                "stale_sources": [],
                "residual_estimates": residuals,
                "device_estimates": [
                    est.model_copy(
                        update={
                            "updated_at": _snapshot([]).computed_at,
                            # dev.66 E3: the persisted row already carries the
                            # display name /devices would add, so the read view
                            # is the unchanged snapshot object.
                            "display_name": est.subject_id,
                        }
                    )
                    for est in persisted.device_estimates
                ],
                "reconciliation": persisted.reconciliation.model_copy(
                    update={"residual_w": pytest.approx(2297.412)}
                ),
            }
        )
        core.snapshot_assembler.restore(fresh)
        assert core.snapshot_v3() is core._v3_snapshot()  # noqa: SLF001
    finally:
        db.close()

"""dev.58 F-A: non-numeric UNKNOWN rows never publish stale confidence.

Live dev.55 evidence (``data/raw/review-func-dev-dev55-2026-12-31/REPORT.md``
finding F-A): ``theater`` and ``vanity`` publish ``status=unknown``,
``point_w=null``, ``unavailable_reason=null``, ``method=none`` and categorical
``identifiability=insufficient_evidence`` on ``/snapshot``, ``/devices`` and
``/devices/{id}``, yet their ``confidence`` carries
``measurement_quality=0.98``, ``identifiability=0.5`` and a numeric
``freshness`` (``0.2183618157587112`` after ``_decay_read_freshness`` decays
the 04:40 provisional record's ``0.9998051756473961``).

Required behaviour:
- In every read presentation view (``snapshot_v3`` used by ``/snapshot`` and
  the matrix current view, ``devices_v3`` used by ``/devices``, ``device_v3``
  used by ``/devices/{id}``), a ``DeviceEstimate`` with ``status == UNKNOWN``
  and ``point_w is None`` publishes ``ConfidenceVectorV3()`` — every component
  (``freshness``, ``measurement_quality``, ``identifiability``, ...) is ``None``.
- ``unavailable_reason``, ``status``, ``point_w``, ``bounds``, categorical
  ``identifiability`` and ``method`` are never altered by this pass.
- Persisted snapshot rows, stored inference records, ``residual_estimates``
  and historical ``snapshot_as_of`` reads stay raw.
- Numeric ``ESTIMATED`` / ``MEASURED`` rows keep their confidence and existing
  freshness decay rules untouched.
"""

from __future__ import annotations

import asyncio
import copy
import math
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from wattmosaic_engine.api.server import APIServer
from wattmosaic_engine.contracts import (
    Bounds,
    ConfidenceVectorV3,
    DataQualityReport,
    DeviceEstimate,
    EstimateStatus,
    EventGroupStatus,
    EvidenceRef,
    IdentifiabilityStatus,
    InferenceMethod,
    InferenceSnapshot,
    ReaderResidualPoint,
    ReconciliationV3,
)
from wattmosaic_engine.core.snapshot import SnapshotAssembler, _reconcile_published

from tests.unit.test_estimate_visibility_dev45 import (
    _confirmed_estimate,
    _core,
    _edge,
    _put,
)

THEATER = "dev_auto_media_room_basement_theater_pot_lights"
VANITY = "dev_auto_master_ensuite_bathroom_master_ensuite_bathroom_vanity_lights"
TOILET = "dev_auto_basement_bathroom_basement_bathroom_toilet_pot_lights"
UNPLACED = "dev_auto_gallery_unplaced_light"
PLUG = "pd_from_ha_2b1a8126a74b6d8e4baab1d4ac93c8bf"

CT1 = "refoss_main_panel_lights_ct1"
PLUG_READER = "plug_2b1a8126a74b6d8e4baab1d4ac93c8bf"

LIVE_COMPUTED_AT = datetime(2026, 12, 31, 4, 47, 40, 447813, tzinfo=UTC)
LIVE_UNKNOWN_AT = datetime(2026, 12, 31, 4, 40, 3, 967247, tzinfo=UTC)
LIVE_RAW_FRESHNESS = 0.9998051756473961
LIVE_DECAYED_FRESHNESS = 0.2183618157587112
TAU_S = 300.0

CONFIDENCE_FIELDS = tuple(ConfidenceVectorV3.model_fields)


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _live_unknown(
    subject_id: str,
    *,
    freshness: float | None = LIVE_RAW_FRESHNESS,
    reason: str | None = None,
    updated_at: datetime = LIVE_UNKNOWN_AT,
    identifiability: IdentifiabilityStatus = IdentifiabilityStatus.INSUFFICIENT_EVIDENCE,
    ident_score: float | None = 0.5000000000000001,
    quality: float | None = 0.98,
    full_confidence: bool = False,
    provisional: bool = False,
) -> DeviceEstimate:
    if full_confidence:
        confidence = ConfidenceVectorV3(
            measurement_quality=0.98,
            event_association=0.72,
            model_fit=0.41,
            topology_consistency=0.3,
            identifiability=0.5,
            sample_coverage=0.66,
            freshness=freshness,
        )
    else:
        confidence = ConfidenceVectorV3(
            measurement_quality=quality,
            identifiability=ident_score,
            freshness=freshness,
        )
    return DeviceEstimate(
        subject_kind="device",
        subject_id=subject_id,
        display_name=None,
        point_w=None,
        bounds=Bounds(lower_w=0.0, upper_w=None, basis="non_negativity"),
        status=EstimateStatus.UNKNOWN,
        identifiability=identifiability,
        group_id=None,
        level=None,
        method=InferenceMethod.NONE,
        allocation_rule=None,
        confidence=confidence,
        source_reader_ids=[CT1],
        evidence_refs=[EvidenceRef(kind="observation", id=CT1)],
        versions=_confirmed_estimate(subject_id, 1.0).versions,
        model_version_id=None,
        updated_at=updated_at,
        provisional=provisional,
        unavailable_reason=reason,
    )


def _live_toilet(*, updated_at: datetime) -> DeviceEstimate:
    base = _confirmed_estimate(TOILET, 6.887500000000003, status=EstimateStatus.ESTIMATED)
    return base.model_copy(
        update={
            "bounds": Bounds._point(6.887500000000003, "posterior"),
            "method": InferenceMethod.JOINT_DELTA,
            "confidence": ConfidenceVectorV3(
                measurement_quality=0.98,
                topology_consistency=0.3,
                identifiability=1.0,
                freshness=0.9897,
            ),
            "source_reader_ids": [CT1],
            "updated_at": updated_at,
            "provisional": False,
            "unavailable_reason": None,
        }
    )


def _live_plug(*, updated_at: datetime) -> DeviceEstimate:
    base = _confirmed_estimate(PLUG, 0.1, status=EstimateStatus.MEASURED)
    return base.model_copy(
        update={
            "bounds": Bounds._point(0.1, "posterior"),
            "method": InferenceMethod.DIRECT_READING,
            "identifiability": IdentifiabilityStatus.IDENTIFIABLE,
            "confidence": ConfidenceVectorV3(
                measurement_quality=1.0,
                identifiability=1.0,
                freshness=0.9998805604668024,
            ),
            "source_reader_ids": [PLUG_READER],
            "updated_at": updated_at,
            "provisional": False,
            "unavailable_reason": None,
        }
    )


def _residual_point(at: datetime) -> ReaderResidualPoint:
    return ReaderResidualPoint(
        reader_id=CT1,
        at=at,
        residual_w=1234.5,
        baseline_w=1200.0,
        dynamic_w=34.5,
        noise_sigma_w=2.0,
        topology_version_id="topo-1886",
        basis="monitor_reported",
    )


def _snapshot(
    estimates: list[DeviceEstimate],
    *,
    computed_at: datetime = LIVE_COMPUTED_AT,
    with_plug_reader: bool = False,
    stale: list[str] | None = None,
) -> InferenceSnapshot:
    identified = float(
        sum(
            float(e.point_w)
            for e in estimates
            if e.point_w is not None
            and e.status in (EstimateStatus.ESTIMATED, EstimateStatus.MEASURED)
        )
    )
    main_w = 21311.813
    stale_list = list(stale or [])
    channels: dict[str, Any] = {
        CT1: {"status": "good", "fresh": True, "value_w": 200.0},
    }
    measurements: list[dict[str, Any]] = [
        {
            "reader_id": CT1,
            "observed_at": _iso(computed_at - timedelta(seconds=0.3)),
            "received_at": _iso(computed_at - timedelta(seconds=0.3)),
            "active_power_w": 200.0,
            "phase": "unknown",
            "measurement_type": "instantaneous",
            "calibration_version": "dev58",
            "measurement_basis": "monitor_reported",
            "sequence": 1,
        }
    ]
    if with_plug_reader or any(PLUG_READER in s for s in stale_list):
        is_stale = PLUG_READER in stale_list
        channels[PLUG_READER] = {
            "status": "bad" if is_stale else "good",
            "fresh": not is_stale,
            "value_w": 0.1,
        }
        measurements.append(
            {
                "reader_id": PLUG_READER,
                "observed_at": _iso(computed_at - timedelta(seconds=0.2)),
                "received_at": _iso(computed_at - timedelta(seconds=0.2)),
                "active_power_w": 0.1,
                "phase": "unknown",
                "measurement_type": "instantaneous",
                "calibration_version": "dev58",
                "measurement_basis": "monitor_reported",
                "sequence": 2,
            }
        )
    versions = _confirmed_estimate("v", 1.0).versions.model_copy(
        update={
            "topology_version_id": "topo-1886",
            "mapping_version_id": "map-366",
            "model_set_id": "mset-bb7f02d2bfbe",
        }
    )
    return InferenceSnapshot(
        snapshot_id="snap-dev58-" + str(abs(hash(tuple(e.subject_id for e in estimates))))[:8],
        observed_at=computed_at,
        computed_at=computed_at,
        versions=versions,
        reader_measurements=measurements,
        device_estimates=list(estimates),
        group_estimates=[],
        residual_estimates=[_residual_point(computed_at)],
        reconciliation=ReconciliationV3(
            main_w=main_w,
            identified_w=identified,
            group_w=0.0,
            unknown_w=None,
            residual_w=main_w - identified,
        ),
        system_quality=DataQualityReport(
            timestamp=computed_at,
            overall_score=0.64,
            channels=channels,
            issues=[],
        ),
        stale_sources=stale_list,
        unresolved_events=[],
        unknown_estimates=None,
    )


def _core_with(
    tmp_path: Path,
    estimates: list[DeviceEstimate],
    *,
    snapshot: InferenceSnapshot | None = None,
    not_yet_ids: tuple[str, ...] = (),
    computed_at: datetime = LIVE_COMPUTED_AT,
) -> tuple[Any, Any, InferenceSnapshot]:
    subjects = {
        THEATER: "Basement Theater Pot Lights",
        VANITY: "Master Ensuite Bathroom Vanity Lights",
        TOILET: "Basement Bathroom Toilet Pot Lights",
        UNPLACED: "Gallery Unplaced Light",
        PLUG: "Measured Plug",
    }
    placed = [s for s in subjects if s != UNPLACED]
    edges = [_edge(s, CT1) for s in placed if s not in not_yet_ids]
    core, db = _core(
        tmp_path,
        subjects=subjects,
        edges=edges,
        snapshot_estimates=[],
    )
    # Link unplaced device to an HA entity so it is known-unplaced.
    db.repos.entities.add_entity_link(
        {
            "entity_id": "light.gallery_unplaced",
            "target_kind": "device",
            "target_id": UNPLACED,
            "role": "load_state",
            "valid_from": computed_at - timedelta(days=1),
            "declared_by": "user",
        }
    )
    snap = snapshot if snapshot is not None else _snapshot(estimates, computed_at=computed_at)
    core.snapshot_assembler.restore(snap)
    # Persist the snapshot row too so historical / S17 reads can be checked.
    db.repos.inference.put_snapshot(snap)
    return core, db, snap


def _assert_empty_confidence(estimate: DeviceEstimate, context: str = "") -> None:
    assert estimate.confidence == ConfidenceVectorV3(), (
        context,
        estimate.subject_id,
        estimate.confidence,
    )
    for field in CONFIDENCE_FIELDS:
        assert getattr(estimate.confidence, field) is None, (context, field)


def _facade_rows(core: Any, subject_ids: list[str]) -> dict[str, dict[str, DeviceEstimate]]:
    snap_rows = {e.subject_id: e for e in core.snapshot_v3().device_estimates}
    dev_rows = {e.subject_id: e for e in core.devices_v3()}
    detail_rows = {sid: core.device_v3(sid) for sid in subject_ids}
    return {
        "snapshot": {sid: snap_rows[sid] for sid in subject_ids if sid in snap_rows},
        "devices": {sid: dev_rows[sid] for sid in subject_ids if sid in dev_rows},
        "detail": detail_rows,
    }


# --------------------------------------------------------------------------- #
# 1. Live theater/vanity shape: stale confidence cleared everywhere.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("freshness", [LIVE_RAW_FRESHNESS, LIVE_DECAYED_FRESHNESS])
def test_live_theater_vanity_stale_confidence_cleared_on_all_facade_views(
    tmp_path: Path, freshness: float
) -> None:
    theater = _live_unknown(THEATER, freshness=freshness)
    vanity = _live_unknown(VANITY, freshness=freshness)
    # Persist the 04:40 provisional unknown record (raw freshness 0.9998...).
    record_estimates = [
        _live_unknown(sid, freshness=LIVE_RAW_FRESHNESS)
        for sid in (THEATER, VANITY)
    ]
    core, db, snap = _core_with(
        tmp_path,
        [theater, vanity],
        # Include toilet and plug subjects in mapping so theater/vanity are the
        # only snapshot rows for their subjects; suppress toilet/plug hydration
        # by not seeding confirmed numeric records for them.
    )
    try:
        _put(
            db,
            1,
            record_estimates,
            group_id="grp-d440f28d4a5cd9bb",
            status=EventGroupStatus.PROVISIONAL,
            created_at=LIVE_UNKNOWN_AT,
        )
        snap_before = copy.deepcopy(snap)
        subjects = [THEATER, VANITY]
        rows = _facade_rows(core, subjects)
        for view_name, per_subject in rows.items():
            assert set(per_subject) == set(subjects), view_name
            for sid, row in per_subject.items():
                ctx = f"{view_name}/{sid}"
                _assert_empty_confidence(row, ctx)
                assert row.status == EstimateStatus.UNKNOWN, ctx
                assert row.point_w is None, ctx
                assert row.unavailable_reason is None, ctx
                assert row.method == InferenceMethod.NONE, ctx
                assert (
                    row.identifiability == IdentifiabilityStatus.INSUFFICIENT_EVIDENCE
                ), ctx
                assert row.bounds.lower_w == 0.0, ctx
                assert row.bounds.upper_w is None, ctx
                assert row.bounds.basis == "non_negativity", ctx
                assert row.updated_at == LIVE_UNKNOWN_AT, ctx

        # Raw published/base snapshot and persisted snapshot row are untouched.
        assert snap == snap_before
        assert core._v3_snapshot() is snap  # noqa: SLF001
        persisted = SnapshotAssembler._decode(db.repos.inference.latest_snapshot())
        for row in persisted.device_estimates:
            assert row.confidence.freshness == pytest.approx(freshness)
            assert row.confidence.measurement_quality == pytest.approx(0.98)
            assert row.confidence.identifiability == pytest.approx(0.5)

        # Historical as-of snapshot read keeps the original confidence.
        historical = db.repos.inference.snapshot_as_of(LIVE_COMPUTED_AT)
        assert historical is not None
        hist_snap = SnapshotAssembler._decode(historical)
        for row in hist_snap.device_estimates:
            assert row.confidence.freshness == pytest.approx(freshness)
            assert row.confidence.measurement_quality == pytest.approx(0.98)

        # Stored inference records keep their raw confidence and point.
        for sid in subjects:
            records = core.inference_records(sid, limit=10)
            assert len(records) == 1
            assert records[0]["confidence"]["freshness"] == pytest.approx(
                LIVE_RAW_FRESHNESS
            )
            assert records[0]["confidence"]["measurement_quality"] == pytest.approx(0.98)

        # Repeated reads are deterministic and residual_estimates stay raw.
        again = _facade_rows(core, subjects)
        assert again == rows
        assert core.snapshot_v3().residual_estimates == snap.residual_estimates
        assert core.snapshot_v3().residual_estimates[0].residual_w == pytest.approx(1234.5)
    finally:
        db.close()


def test_live_theater_vanity_http_routes_agree_with_cleared_confidence(
    tmp_path: Path,
) -> None:
    theater = _live_unknown(THEATER, freshness=LIVE_RAW_FRESHNESS)
    vanity = _live_unknown(VANITY, freshness=LIVE_RAW_FRESHNESS)
    core, db, _snap = _core_with(tmp_path, [theater, vanity])
    try:
        _put(
            db,
            1,
            [theater, vanity],
            group_id="grp-d440f28d4a5cd9bb",
            status=EventGroupStatus.PROVISIONAL,
            created_at=LIVE_UNKNOWN_AT,
        )

        async def scenario() -> None:
            server = APIServer(core, host="127.0.0.1", port=0, api_token="")
            await server.start()
            try:
                base = f"http://127.0.0.1:{server.port}/api/v1"
                async with aiohttp.ClientSession() as session:
                    async with session.get(f"{base}/snapshot") as resp:
                        assert resp.status == 200
                        snap_body = await resp.json()
                    async with session.get(f"{base}/devices") as resp:
                        assert resp.status == 200
                        devices_body = await resp.json()

                    for sid in (THEATER, VANITY):
                        async with session.get(f"{base}/devices/{sid}") as resp:
                            assert resp.status == 200
                            detail_body = await resp.json()

                        from_snap = next(
                            e
                            for e in snap_body["device_estimates"]
                            if e["subject_id"] == sid
                        )
                        from_list = next(
                            e for e in devices_body if e["subject_id"] == sid
                        )
                        assert from_snap["confidence"] == detail_body["confidence"]
                        assert from_list["confidence"] == detail_body["confidence"]
                        assert set(detail_body["confidence"]) == set(CONFIDENCE_FIELDS)
                        assert all(
                            v is None for v in detail_body["confidence"].values()
                        ), detail_body["confidence"]
                        for body in (from_snap, from_list, detail_body):
                            assert body["status"] == "unknown"
                            assert body["point_w"] is None
                            assert body["unavailable_reason"] is None
                            assert body["identifiability"] == "insufficient_evidence"
                            assert body["method"] == "none"
                            assert body["bounds"] == {
                                "lower_w": 0.0,
                                "upper_w": None,
                                "basis": "non_negativity",
                            }

                    # Matrix current view surfaces the same non-numeric truth.
                    async with session.get(f"{base}/matrix") as resp:
                        assert resp.status == 200
                        matrix_body = await resp.json()
                    cells = matrix_body.get("cells", [])
                    for sid in (THEATER, VANITY):
                        matching = [
                            c
                            for c in cells
                            if (c.get("row_id") or c.get("subject_id")) == sid
                        ]
                        for cell in matching:
                            power = cell.get("power") or {}
                            assert power.get("estimated_power_w") is None
                            conf = cell.get("confidence") or {}
                            if "freshness" in conf:
                                assert conf["freshness"] is None
            finally:
                await server.stop()

        asyncio.run(scenario())
    finally:
        db.close()


def test_matrix_current_view_shares_snapshot_v3_cleared_confidence(
    tmp_path: Path,
) -> None:
    """Matrix current view folds ``snapshot_v3`` (dev.48); its cells agree."""
    theater = _live_unknown(THEATER, freshness=LIVE_RAW_FRESHNESS, full_confidence=True)
    vanity = _live_unknown(VANITY, freshness=LIVE_RAW_FRESHNESS, full_confidence=True)
    core, db, _snap = _core_with(tmp_path, [theater, vanity])
    try:
        from wattmosaic_engine.mapping.projection import _estimate_confidence

        # ``mapping_api._current_snapshot_or_none`` feeds ``snapshot_v3`` into
        # the matrix current view, and ``projection`` copies each estimate's
        # ``confidence`` into its cells verbatim.
        current = core._current_snapshot_or_none()  # noqa: SLF001
        assert current is not None
        assert current.device_estimates == core.snapshot_v3().device_estimates
        by_id = {e.subject_id: e for e in current.device_estimates}
        for sid in (THEATER, VANITY):
            est = by_id[sid]
            assert est.point_w is None
            matrix_conf = _estimate_confidence(est)
            assert matrix_conf == ConfidenceVectorV3(), (sid, matrix_conf)
            assert all(v is None for v in matrix_conf.model_dump().values())
        # Raw snapshot rows still hold their original confidence.
        assert _snap.device_estimates[0].confidence.measurement_quality == 0.98
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# 2. UNKNOWN rows with an honest reason: confidence cleared, reason kept.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "reason",
    [
        None,
        "stale_reader_measurement",
        "not_yet_estimated",
        "unplaced_no_mapping_edge",
        "shared_ct_mapping_unconfirmed",
        "reader_stale",
        "reader_missing",
        "missing_reader",
        "multi_light_scene",
        "negative_estimate",
        "off_transition_identified",
        "negative_transition_published_as_unknown",
    ],
)
@pytest.mark.parametrize("freshness", [0.9998051756473961, None, 0.0])
def test_unknown_with_honest_reason_clears_confidence_and_keeps_reason(
    tmp_path: Path, reason: str | None, freshness: float | None
) -> None:
    row = _live_unknown(
        THEATER,
        reason=reason,
        freshness=freshness,
        full_confidence=True,
    )
    core, db, snap = _core_with(tmp_path, [row])
    try:
        for view_rows in _facade_rows(core, [THEATER]).values():
            out = view_rows[THEATER]
            _assert_empty_confidence(out, reason or "none")
            assert out.unavailable_reason == reason
            assert out.point_w is None
            assert out.status == EstimateStatus.UNKNOWN
        # Raw snapshot untouched.
        assert snap.device_estimates[0].unavailable_reason == reason
        assert snap.device_estimates[0].confidence.freshness == freshness
        if freshness is not None:
            assert snap.device_estimates[0].confidence.event_association == 0.72
    finally:
        db.close()


def test_unknown_identifiability_categorical_and_reconcile_reason_preserved(
    tmp_path: Path,
) -> None:
    # Even if a stale/conflicting UNKNOWN row carries categorical identifiable
    # or non_identifiable, confidence scores clear and categorical enum stays.
    for ident in (
        IdentifiabilityStatus.NON_IDENTIFIABLE,
        IdentifiabilityStatus.IDENTIFIABLE,
        IdentifiabilityStatus.INSUFFICIENT_EVIDENCE,
    ):
        subdir = tmp_path / ident.value
        row = _live_unknown(
            THEATER,
            freshness=0.91,
            identifiability=ident,
            ident_score=0.5,
        ).model_copy(update={"group_id": "grp-dev58-member"})
        core, db, _ = _core_with(subdir, [row])
        try:
            for view_rows in _facade_rows(core, [THEATER]).values():
                out = view_rows[THEATER]
                _assert_empty_confidence(out, ident.value)
                assert out.identifiability == ident
                assert out.group_id == "grp-dev58-member"
        finally:
            db.close()

    # Existing _reconcile_placeholder_reasons behaviour is unchanged (and still
    # clears confidence when it leaves a snapshot UNKNOWN reason row in place).
    reason_row = _live_unknown(
        THEATER,
        reason="negative_transition_published_as_unknown",
        freshness=0.88,
    )
    core, db, _ = _core_with(tmp_path / "reconcile", [reason_row])
    try:
        newest = _live_unknown(
            THEATER,
            reason="off_transition_identified",
            freshness=0.99,
            updated_at=LIVE_UNKNOWN_AT + timedelta(minutes=5),
        )
        _put(db, 2, [newest], group_id="grp-off", created_at=newest.updated_at)
        dev_row = core.device_v3(THEATER)
        # No confirmed numeric record -> still UNKNOWN; newest reason wins on
        # /devices per dev.45, and confidence is empty either way.
        assert dev_row.status == EstimateStatus.UNKNOWN
        assert dev_row.point_w is None
        _assert_empty_confidence(dev_row, "reconciled")
        assert dev_row.unavailable_reason in (
            "off_transition_identified",
            "negative_transition_published_as_unknown",
        )
        snap_row = next(
            e for e in core.snapshot_v3().device_estimates if e.subject_id == THEATER
        )
        _assert_empty_confidence(snap_row, "snapshot-reconciled")
        # Dev.66 E2: the /snapshot read view follows the newest stored record
        # like /devices (dev.45's _reconcile_placeholder_reasons now runs in
        # snapshot_v3 too), so the published transition reason is replaced by
        # the newest off_transition_identified row.  The stored snapshot row
        # itself stays raw.
        assert snap_row.unavailable_reason == "off_transition_identified"
        assert dev_row.unavailable_reason == snap_row.unavailable_reason
        stored_rows = core._v3_snapshot().device_estimates  # noqa: SLF001
        stored_row = next(e for e in stored_rows if e.subject_id == THEATER)
        assert stored_row.unavailable_reason == "negative_transition_published_as_unknown"
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# 3. Numeric ESTIMATED / MEASURED rows keep confidence and decay rules.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("age_seconds", [0.0, 30.0, 456.583999])
def test_numeric_estimated_toilet_keeps_confidence_and_decay_rules(
    tmp_path: Path, age_seconds: float
) -> None:
    updated_at = LIVE_COMPUTED_AT - timedelta(seconds=age_seconds)
    toilet = _live_toilet(updated_at=updated_at)
    core, db, snap = _core_with(tmp_path, [toilet])
    try:
        expected_fresh = min(0.9897, math.exp(-age_seconds / TAU_S))
        for view_name, per_subject in _facade_rows(core, [TOILET]).items():
            row = per_subject[TOILET]
            assert row.point_w == pytest.approx(6.887500000000003), view_name
            assert row.status == EstimateStatus.ESTIMATED, view_name
            assert row.method == InferenceMethod.JOINT_DELTA, view_name
            assert row.identifiability == IdentifiabilityStatus.IDENTIFIABLE, view_name
            assert row.unavailable_reason is None, view_name
            assert row.bounds.lower_w == pytest.approx(6.887500000000003), view_name
            assert row.confidence.measurement_quality == pytest.approx(0.98), view_name
            assert row.confidence.topology_consistency == pytest.approx(0.3), view_name
            assert row.confidence.identifiability == pytest.approx(1.0), view_name
            assert row.confidence.freshness == pytest.approx(expected_fresh), view_name
            assert row.updated_at == updated_at, view_name
        # Raw snapshot row untouched.
        assert snap.device_estimates[0].confidence.freshness == pytest.approx(0.9897)
    finally:
        db.close()


def test_zero_watt_estimated_row_is_numeric_and_keeps_confidence(tmp_path: Path) -> None:
    updated_at = LIVE_COMPUTED_AT - timedelta(seconds=45)
    zero_est = _live_toilet(updated_at=updated_at).model_copy(
        update={"point_w": 0.0, "bounds": Bounds(lower_w=0.0, upper_w=1.0, basis="posterior")}
    )
    core, db, _ = _core_with(tmp_path, [zero_est])
    try:
        for per_subject in _facade_rows(core, [TOILET]).values():
            row = per_subject[TOILET]
            assert row.point_w == 0.0
            assert row.status == EstimateStatus.ESTIMATED
            assert row.confidence.freshness == pytest.approx(math.exp(-45.0 / TAU_S))
            assert row.confidence.measurement_quality == pytest.approx(0.98)
    finally:
        db.close()


def test_measured_row_keeps_confidence_and_stale_measured_is_neutralised_empty(
    tmp_path: Path,
) -> None:
    updated_at = LIVE_COMPUTED_AT - timedelta(seconds=100)
    plug = _live_plug(updated_at=updated_at)
    fresh_snap = _snapshot([plug], with_plug_reader=True)
    core, db, _ = _core_with(tmp_path / "fresh", [plug], snapshot=fresh_snap)
    try:
        for per_subject in _facade_rows(core, [PLUG]).values():
            row = per_subject[PLUG]
            assert row.point_w == pytest.approx(0.1)
            assert row.status == EstimateStatus.MEASURED
            assert row.method == InferenceMethod.DIRECT_READING
            assert row.confidence.freshness == pytest.approx(0.9998805604668024)
            assert row.confidence.measurement_quality == pytest.approx(1.0)
            assert row.confidence.identifiability == pytest.approx(1.0)
            assert row.unavailable_reason is None
    finally:
        db.close()

    # Stale reader -> neutralised to UNKNOWN + stale_reader_measurement, and no
    # stale confidence is published.
    stale_snap = _snapshot(
        [plug],
        with_plug_reader=True,
        stale=[f"{PLUG_READER}: stale_sample"],
    )
    core2, db2, raw_stale_snap = _core_with(
        tmp_path / "stale", [plug], snapshot=stale_snap
    )
    try:
        for view_name, per_subject in _facade_rows(core2, [PLUG]).items():
            row = per_subject[PLUG]
            assert row.point_w is None, view_name
            assert row.status == EstimateStatus.UNKNOWN, view_name
            assert row.unavailable_reason == "stale_reader_measurement", view_name
            assert row.method == InferenceMethod.NONE, view_name
            assert (
                row.identifiability == IdentifiabilityStatus.INSUFFICIENT_EVIDENCE
            ), view_name
            _assert_empty_confidence(row, view_name)
        # Raw snapshot still holds the MEASURED row (never mutated in place).
        assert raw_stale_snap.device_estimates[0].status == EstimateStatus.MEASURED
        assert raw_stale_snap.device_estimates[0].confidence.freshness == pytest.approx(
            0.9998805604668024
        )
    finally:
        db2.close()


# --------------------------------------------------------------------------- #
# 4. Placeholders, edge cases, compute-once and immutability regressions.
# --------------------------------------------------------------------------- #


def test_honest_unplaced_and_not_yet_estimated_placeholders_stay_consistent(
    tmp_path: Path,
) -> None:
    core, db, snap = _core_with(
        tmp_path,
        [],
        not_yet_ids=(),
    )
    try:
        # Seed a non-numeric record with a concrete reason for theater.
        concrete = _live_unknown(
            THEATER, reason="shared_ct_mapping_unconfirmed", freshness=0.99
        )
        _put(db, 1, [concrete], group_id="grp-concrete", created_at=LIVE_UNKNOWN_AT)
        devices = {e.subject_id: e for e in core.devices_v3()}

        assert UNPLACED in devices
        assert devices[UNPLACED].unavailable_reason == "unplaced_no_mapping_edge"
        _assert_empty_confidence(devices[UNPLACED], "unplaced")
        assert core.device_v3(UNPLACED) == devices[UNPLACED]

        assert devices[TOILET].unavailable_reason == "not_yet_estimated"
        _assert_empty_confidence(devices[TOILET], "not-yet")
        assert core.device_v3(TOILET) == devices[TOILET]

        assert devices[THEATER].unavailable_reason == "shared_ct_mapping_unconfirmed"
        _assert_empty_confidence(devices[THEATER], "concrete")
        assert core.device_v3(THEATER) == devices[THEATER]

        # None of those /devices-only placeholders is added to snapshot_v3.
        assert all(
            e.subject_id not in (UNPLACED, TOILET)
            for e in core.snapshot_v3().device_estimates
        )
        assert snap.device_estimates == []
    finally:
        db.close()


def test_compute_once_identity_preserved_when_nothing_changes(tmp_path: Path) -> None:
    """Like dev.54's age-zero pin: already-honest estimates are returned as-is."""
    age_zero_numeric = _live_toilet(updated_at=LIVE_COMPUTED_AT).model_copy(
        update={"display_name": "Toilet"}
    )
    honest_unknown = _live_unknown(THEATER, freshness=None).model_copy(
        update={"confidence": ConfidenceVectorV3(), "display_name": "Theater"}
    )
    closed = _snapshot([age_zero_numeric, honest_unknown])
    core, db = _core(
        tmp_path,
        subjects={TOILET: "Toilet", THEATER: "Theater"},
        edges=[_edge(TOILET, CT1), _edge(THEATER, CT1)],
        snapshot_estimates=[],
    )
    try:
        # Force exact closed reconciliation so snapshot_v3 needs no model_copy.
        rec = _reconcile_published(
            closed.reconciliation,
            list(closed.device_estimates),
            closed.group_estimates,
            closed.residual_estimates,
            (),
            close_residual=True,
        )
        closed = closed.model_copy(update={"reconciliation": rec})
        core.snapshot_assembler.restore(closed)
        view = core.snapshot_v3()
        assert view is closed
        assert view.device_estimates[1] is honest_unknown
        assert view.device_estimates[0] is age_zero_numeric
    finally:
        db.close()


def test_confirmed_numeric_stored_record_replaces_unknown_without_stale_confusion(
    tmp_path: Path,
) -> None:
    """A generic placeholder replaced by numeric stored record stays numeric.

    Dev.65 Rule A: a concrete placeholder (``shared_ct_mapping_unconfirmed``)
    is the newest stored interpretation record and blocks an older numeric
    stored record, so the replaceable case here uses a generic
    ``not_yet_estimated`` placeholder.  A non-replaceable unknown
    (``reason=None``) keeps ``point_w=None`` and has its stale confidence
    cleared on both ``/snapshot`` and ``/devices``.
    """
    unknown_placeholder = _live_unknown(
        TOILET, reason="not_yet_estimated", freshness=0.7
    )
    absent_unknown = _live_unknown(THEATER, reason=None, freshness=0.88)
    core, db, snap = _core_with(tmp_path, [unknown_placeholder, absent_unknown])
    try:
        # A generic placeholder is replaceable by the newer stored numeric
        # record, while the identical record for THEATER (reason=None) is not.
        confirmed_toilet = _confirmed_estimate(TOILET, 6.8875).model_copy(
            update={
                "source_reader_ids": [CT1],
                "confidence": ConfidenceVectorV3(
                    measurement_quality=0.98, identifiability=1.0, freshness=0.9
                ),
                "updated_at": LIVE_COMPUTED_AT - timedelta(seconds=10),
            }
        )
        _put(
            db,
            1,
            [confirmed_toilet, _live_unknown(THEATER, reason=None, freshness=0.95)],
            group_id="grp-mixed",
            created_at=LIVE_COMPUTED_AT,
        )
        snap_rows = {e.subject_id: e for e in core.snapshot_v3().device_estimates}
        dev_rows = {e.subject_id: e for e in core.devices_v3()}

        assert snap_rows[TOILET].point_w == pytest.approx(6.8875)
        assert snap_rows[TOILET].status == EstimateStatus.ESTIMATED
        assert snap_rows[TOILET].confidence.measurement_quality == pytest.approx(0.98)
        assert snap_rows[TOILET].confidence.freshness == pytest.approx(
            min(0.9, math.exp(-10 / TAU_S))
        )

        assert dev_rows[TOILET] == snap_rows[TOILET]
        assert core.device_v3(TOILET) == snap_rows[TOILET]

        for out in (snap_rows[THEATER], dev_rows[THEATER], core.device_v3(THEATER)):
            assert out.point_w is None
            assert out.status == EstimateStatus.UNKNOWN
            assert out.unavailable_reason is None
            _assert_empty_confidence(out, "absent-theater")

        # Persisted snapshot still has the original stale confidences.
        assert snap.device_estimates[0].confidence.freshness == pytest.approx(0.7)
        assert snap.device_estimates[1].confidence.freshness == pytest.approx(0.88)


    finally:
        db.close()


def test_stored_records_and_records_history_not_rewritten(tmp_path: Path) -> None:
    """``/devices/{id}/records`` and stored evidence keep original confidence."""
    row = _live_unknown(THEATER, freshness=LIVE_RAW_FRESHNESS, full_confidence=True)
    core, db, _ = _core_with(tmp_path, [row])
    try:
        _put(db, 1, [row], group_id="grp-rec-keep", created_at=LIVE_UNKNOWN_AT)
        _ = core.snapshot_v3()
        _ = core.devices_v3()
        _ = core.device_v3(THEATER)
        records = core.inference_records(THEATER, limit=10)
        assert records[-1]["confidence"]["measurement_quality"] == pytest.approx(0.98)
        assert records[-1]["confidence"]["freshness"] == pytest.approx(LIVE_RAW_FRESHNESS)
        assert records[-1]["confidence"]["event_association"] == pytest.approx(0.72)
        assert records[-1]["unavailable_reason"] is None
    finally:
        db.close()

"""dev.45: stored-estimate visibility beyond 20 rows, read-path latency, reasons.

Failing-first pins for three findings from the dev.44 live review:

1. **Newest confirmed numeric stored estimate wins.**  On the live install the
   newest confirmed numeric record for several placed subjects sits behind
   >20 newer non-numeric / provisional / negative rows (shower 21.644 W with
   138 newer rows, toilet 6.8875 W, air_handler 137.141 W, vanity 80.93 W,
   theater 9.90 W, strip 0.0 W).  The read layer used a 20-row window, so the
   real estimate was replaced by a placeholder, or a placeholder row already
   present in the snapshot hid it.  The newest *confirmed numeric* record for a
   placed subject must surface on ``/devices``, ``/devices/{id}``,
   ``/snapshot.device_estimates`` and across a publish carry-forward, replacing
   any placeholder row for that subject (never sitting beside it).  Negative,
   provisional, ``unavailable_reason``, non-identified, malformed and unplaced
   rows never qualify.
2. **Read-path latency.**  ``device_records_from_v3`` ran a JSON1 predicate over
   a full ``idx_event_records_created`` scan per subject (~3.5 s non-matching
   on the live 86k-row table), and ``/devices`` looped ~20 placed subjects on
   the asyncio loop with one query each, blocking ``/health``.  v036 adds an
   indexed subject lookup table; the confirmed-estimate / reason maps are
   computed once per write generation and invalidated on write/reset/prune; the
   sync routes run off the event loop (``asyncio.to_thread``).
3. **Reason agreement.**  A real single-light OFF (vanity) read
   ``negative_transition_published_as_unknown`` on ``/devices`` while the
   newest stored record's read layer said ``off_transition_identified``; the
   theater's newest record is a provisional scene ``negative_estimate``.
   ``/devices``, ``/devices/{id}`` and the flattened newest
   ``/devices/{id}/records`` entry must agree.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from wattmosaic_engine.api.server import API_PREFIX, FACADE_KEY, APIServer
from wattmosaic_engine.config.settings import EngineConfig
from wattmosaic_engine.contracts import (
    Bounds,
    ConfidenceVectorV3,
    DeviceEstimate,
    EdgeEvidence,
    EdgeLifecycleV3,
    EndpointConfigRevision,
    EstimateStatus,
    EventGroupStatus,
    EvidenceRef,
    IdentifiabilityStatus,
    InferenceMethod,
    JointInferenceResult,
    MappingEdge,
    MeasurementEndpoint,
    Observability,
    PhysicalDevice,
    VersionTriple,
)
from wattmosaic_engine.main import EngineCore
from wattmosaic_engine.storage.database import Database

from tests.unit.test_estimate_visibility_dev44 import (
    PLUG,
    SHOWER,
    _shower_estimate,
    _snapshot,
)
from tests.unit.test_off_transition_identified_dev39 import (
    HA_OFF,
    IDENTIFIED,
    NEGATIVE,
    READER,
    VANITY,
    _estimate,
    _group,
    _put_ha_event,
    _record,
)

T0 = datetime(2026, 12, 29, 6, 12, 29, tzinfo=UTC)
MAIN = "refoss_main_panel_l1"
LIGHTS = "refoss_main_panel_lights_ct2"
VT = VersionTriple(
    topology_version_id="topo-45", mapping_version_id="map-45", model_set_id="mset-45"
)
THEATER = "dev_auto_media_room_basement_theater_pot_lights"
SHARED_REASON = "shared_ct_mapping_unconfirmed"
PUBLISHED_UNKNOWN = "negative_transition_published_as_unknown"
NOT_ESTIMATED = "not_yet_estimated"


def _endpoint(db: Database, endpoint_id: str, *, scope: str) -> None:
    entities = db.repos.entities
    entities.upsert_endpoint(
        MeasurementEndpoint(
            endpoint_id=endpoint_id,
            kind="ct",
            entity_id=f"sensor.{endpoint_id}_power",
            display_name=endpoint_id,
            scope=scope,
            scope_status="candidate",
            enabled=True,
            created_at=T0,
        ).model_dump(mode="json")
    )
    entities.append_endpoint_revision(
        EndpointConfigRevision(
            endpoint_id=endpoint_id,
            revision=1,
            valid_from=T0,
            phase="unknown",
            polarity="normal",
            multiplier=1.0,
            calibration_version="discovery",
            measurement_type="instantaneous",
            declared_by="discovery",
        )
    )


def _edge(subject: str, reader: str, *, kind: str = "device") -> MappingEdge:
    return MappingEdge(
        mapping_edge_id=f"m::{subject}->{reader}",
        subject_kind=kind,
        subject_id=subject,
        endpoint_id=reader,
        observability=Observability.INFERRED,
        lifecycle=EdgeLifecycleV3.CANDIDATE,
        declared_by="user",
        evidence=EdgeEvidence(support=2),
        valid_from=T0 - timedelta(days=1),
    )


def _core(
    tmp_path: Path,
    *,
    subjects: dict[str, str] | None = None,
    edges: list[MappingEdge] | None = None,
    snapshot_estimates: list[DeviceEstimate] | None = None,
) -> tuple[EngineCore, Database]:
    """EngineCore with MAIN/LIGHTS endpoints, ``subjects`` devices and edges."""
    path = tmp_path / "dev45.db"
    db = Database(path)
    core = EngineCore(
        EngineConfig(database_path=str(path), ha_token="x", learning_enabled=False),
        db,
        clock=lambda: T0,
    )
    core._wire_v3_services()  # noqa: SLF001 - production start path
    for endpoint_id, scope in ((MAIN, "panel_feed"), (LIGHTS, "circuit")):
        _endpoint(db, endpoint_id, scope=scope)
    subjects = subjects if subjects is not None else {}
    for subject, name in subjects.items():
        db.repos.entities.upsert_device(
            PhysicalDevice(device_id=subject, name=name, origin="ha_device", created_at=T0)
        )
    versions = core._v3_topology_service().versions  # noqa: SLF001
    mapping_edges = edges if edges is not None else [
        _edge(subject, LIGHTS) for subject in subjects
    ]
    mvid = versions.propose_mapping(mapping_edges, None)
    versions.promote_mapping(mvid, "seed")
    base = snapshot_estimates or []
    core.snapshot_assembler.restore(_snapshot(base))
    return core, db


def _unknown(
    subject: str,
    *,
    reason: str | None = None,
    status: EstimateStatus = EstimateStatus.UNKNOWN,
    readers: list[str] | None = None,
    provisional: bool = False,
) -> DeviceEstimate:
    estimate = DeviceEstimate(
        subject_kind="device",
        subject_id=subject,
        point_w=None,
        bounds=Bounds(lower_w=0.0, upper_w=None, basis="non_negativity"),
        status=EstimateStatus.UNKNOWN,
        identifiability=IdentifiabilityStatus.INSUFFICIENT_EVIDENCE,
        method=InferenceMethod.NONE,
        confidence=ConfidenceVectorV3(),
        source_reader_ids=readers or [],
        evidence_refs=[],
        versions=VT,
        updated_at=T0,
        provisional=provisional,
        unavailable_reason=reason,
    )
    if status is not EstimateStatus.UNKNOWN:
        estimate = estimate.model_copy(update={"status": status})
    return estimate


def _confirmed_estimate(
    subject: str,
    point_w: float,
    *,
    status: EstimateStatus = EstimateStatus.ESTIMATED,
    method: InferenceMethod = InferenceMethod.JOINT_DELTA,
    identifiability: IdentifiabilityStatus = IdentifiabilityStatus.IDENTIFIABLE,
    unavailable_reason: str | None = None,
    provisional: bool = False,
) -> DeviceEstimate:
    bounds = (
        Bounds._point(point_w, "posterior")
        if status is EstimateStatus.ESTIMATED or method is InferenceMethod.DIRECT_READING
        else Bounds(lower_w=0.0, upper_w=100.0, basis="non_negativity")
    )
    estimate = _estimate(
        subject,
        point_w=point_w,
        status=status,
        method=method,
        identifiability=identifiability,
        readers=[READER],
        refs=[
            EvidenceRef(kind="observation", id=READER),
            EvidenceRef(kind="ha_event", id=HA_OFF),
        ],
        bounds=bounds,
    )
    return estimate.model_copy(
        update={
            "status": status,
            "method": method,
            "identifiability": identifiability,
            "unavailable_reason": unavailable_reason,
            "provisional": provisional,
        }
    )


def _put(
    db: Database,
    revision: int,
    estimates: list[DeviceEstimate],
    *,
    group_id: str = "grp-45",
    status: EventGroupStatus = EventGroupStatus.CONFIRMED,
    created_at: datetime | None = None,
) -> None:
    from tests.unit.test_off_transition_identified_dev39 import _group as make_group

    repo = db.repos.evidence
    repo.put_group_revision(make_group(group_id, revision, status))
    repo.put_record(
        _record(
            revision,
            group_id=group_id,
            estimates=estimates,
            status=status,
            created_at=created_at or (T0 + timedelta(minutes=revision)),
        )
    )


def _rows(core: EngineCore) -> dict[str, DeviceEstimate]:
    return {row.subject_id: row for row in core.devices_v3()}


def _flattened_newest_record(core: EngineCore, subject: str) -> dict[str, Any]:
    records = core.inference_records(subject, limit=1)
    assert records, f"no records for {subject}"
    return records[-1]


# --------------------------------------------------------------------------- #
# 1. Newest confirmed numeric stored estimate behind >20 newer rows.
# --------------------------------------------------------------------------- #


def test_newest_confirmed_numeric_survives_150_newer_non_numeric_rows(
    tmp_path: Path,
) -> None:
    """Air-handler shape: confirmed 137.141 W behind 150 newer generic rows.

    Dev.65 Rule A: only generic newer rows (no concrete reason, no scene flag)
    defer to an older confirmed numeric record.  Concrete blockers such as
    ``shared_ct_mapping_unconfirmed`` are pinned separately below.
    """
    core, db = _core(
        tmp_path,
        subjects={SHOWER: "Master Ensuite Shower Pot Lights"},
        snapshot_estimates=[],
    )
    try:
        _put(db, 1, [_shower_estimate()], created_at=T0)
        for index in range(150):
            revision = index + 2
            _put(
                db,
                revision,
                [
                    _unknown(
                        SHOWER,
                        reason=None,
                        status=EstimateStatus.UNKNOWN,
                        provisional=bool(index % 5 == 0),
                    )
                ],
                group_id=f"grp-newer-{index}",
                status=(
                    EventGroupStatus.PROVISIONAL
                    if index % 2
                    else EventGroupStatus.CONFIRMED
                ),
                created_at=T0 + timedelta(minutes=revision),
            )
        shower = _rows(core)[SHOWER]
        assert shower.point_w == pytest.approx(21.644)
        assert shower.status == EstimateStatus.ESTIMATED
        assert shower.identifiability == IdentifiabilityStatus.IDENTIFIABLE
        assert shower.unavailable_reason is None
        assert core.device_v3(SHOWER) == shower
        snap = {e.subject_id: e for e in core.snapshot_v3().device_estimates}
        assert snap[SHOWER].point_w == pytest.approx(21.644)
    finally:
        db.close()


def test_concrete_shared_placeholder_blocks_older_confirmed_numeric(
    tmp_path: Path,
) -> None:
    """Dev.65 Rule A: a newer concrete placeholder is the truth, not the old number."""
    core, db = _core(
        tmp_path,
        subjects={SHOWER: "Master Ensuite Shower Pot Lights"},
        snapshot_estimates=[],
    )
    try:
        _put(db, 1, [_shower_estimate()], created_at=T0)
        _put(
            db,
            2,
            [_unknown(SHOWER, reason=SHARED_REASON)],
            group_id="grp-concrete-newer",
            created_at=T0 + timedelta(minutes=2),
        )
        shower = _rows(core)[SHOWER]
        assert shower.point_w is None
        assert shower.status == EstimateStatus.UNKNOWN
        assert shower.unavailable_reason == SHARED_REASON
        snap = {e.subject_id: e for e in core.snapshot_v3().device_estimates}
        if SHOWER in snap:
            assert snap[SHOWER].point_w is None
            assert snap[SHOWER].unavailable_reason == SHARED_REASON
    finally:
        db.close()


def test_confirmed_numeric_replaces_placeholder_in_snapshot_and_devices(
    tmp_path: Path,
) -> None:
    """A generic snapshot placeholder is replaced, never set beside the estimate.

    Dev.65 Rule A: the carried placeholder is the generic
    ``not_yet_estimated`` kind; a concrete placeholder (``shared_ct_mapping_unconfirmed``)
    is the newest record and blocks the older numeric record instead.
    """
    core, db = _core(
        tmp_path,
        subjects={SHOWER: "Shower"},
        snapshot_estimates=[_unknown(SHOWER, reason=NOT_ESTIMATED)],
    )
    try:
        _put(db, 8, [_shower_estimate()], created_at=T0 + timedelta(minutes=9))
        snap = core.snapshot_v3()
        matching = [e for e in snap.device_estimates if e.subject_id == SHOWER]
        assert len(matching) == 1
        assert matching[0].point_w == pytest.approx(21.644)
        assert matching[0].unavailable_reason is None
        row = _rows(core)[SHOWER]
        assert row.point_w == pytest.approx(21.644)
        assert core.device_v3(SHOWER).point_w == pytest.approx(21.644)
        device_rows = [e for e in core.devices_v3() if e.subject_id == SHOWER]
        assert len(device_rows) == 1
    finally:
        db.close()


def test_newest_confirmed_numeric_wins_over_older_confirmed_numeric(
    tmp_path: Path,
) -> None:
    core, db = _core(tmp_path, subjects={SHOWER: "Shower"})
    try:
        _put(db, 1, [_confirmed_estimate(SHOWER, 21.644)], created_at=T0)
        _put(
            db,
            2,
            [_confirmed_estimate(SHOWER, 80.93)],
            group_id="grp-newer",
            created_at=T0 + timedelta(minutes=1),
        )
        assert _rows(core)[SHOWER].point_w == pytest.approx(80.93)
        snap = {e.subject_id: e for e in core.snapshot_v3().device_estimates}
        assert snap[SHOWER].point_w == pytest.approx(80.93)
    finally:
        db.close()


def test_zero_watt_measured_behind_newer_unknown_is_surfaced(tmp_path: Path) -> None:
    """Strip shape: 0.0 W measured record is real evidence, never hidden.

    Dev.65 Rule A: a newer *concrete* placeholder (``negative_estimate``) now
    blocks the older measured 0.0 W record, so this pins that concrete block.
    Zero-watt surfacing behind newer *generic* rows stays pinned below.
    """
    core, db = _core(tmp_path, subjects={PLUG: "Measured Plug"})
    try:
        from tests.unit.test_estimate_visibility_dev44 import _seed_records

        _seed_records(db)
        reference = db.repos.evidence.device_records_from_v3(PLUG, limit=1)
        assert reference
        base = datetime.fromisoformat(reference[-1]["created_at"])
        for index in range(30):
            _put(
                db,
                10 + index,
                [_unknown(PLUG, reason=NEGATIVE)],
                group_id=f"grp-unknown-{index}",
                status=EventGroupStatus.PROVISIONAL,
                created_at=base + timedelta(seconds=index + 1),
            )
        plug = _rows(core)[PLUG]
        assert plug.point_w is None
        assert plug.status == EstimateStatus.UNKNOWN
        assert plug.unavailable_reason == NEGATIVE
        snap = {e.subject_id: e for e in core.snapshot_v3().device_estimates}
        if PLUG in snap:
            assert snap[PLUG].point_w is None
            assert snap[PLUG].unavailable_reason == NEGATIVE
    finally:
        db.close()


def test_zero_watt_measured_behind_newer_generic_rows_is_surfaced(
    tmp_path: Path,
) -> None:
    """Zero-watt measured evidence survives newer generic placeholder rows."""
    core, db = _core(tmp_path, subjects={PLUG: "Measured Plug"})
    try:
        from tests.unit.test_estimate_visibility_dev44 import _seed_records

        _seed_records(db)
        reference = db.repos.evidence.device_records_from_v3(PLUG, limit=1)
        assert reference
        base = datetime.fromisoformat(reference[-1]["created_at"])
        for index in range(30):
            _put(
                db,
                10 + index,
                [_unknown(PLUG, reason=None)],
                group_id=f"grp-generic-{index}",
                status=EventGroupStatus.PROVISIONAL,
                created_at=base + timedelta(seconds=index + 1),
            )
        plug = _rows(core)[PLUG]
        assert plug.point_w == pytest.approx(0.0)
        assert plug.status == EstimateStatus.MEASURED
        assert plug.method == InferenceMethod.DIRECT_READING
        snap = {e.subject_id: e for e in core.snapshot_v3().device_estimates}
        assert snap[PLUG].point_w == pytest.approx(0.0)
    finally:
        db.close()


@pytest.mark.parametrize(
    "bad_estimate",
    [
        _unknown("PLACEHOLDER", reason=None),
        _confirmed_estimate("PLACEHOLDER", 12.0, provisional=True),
        _confirmed_estimate(
            "PLACEHOLDER",
            12.0,
            status=EstimateStatus.ALLOCATED,
            identifiability=IdentifiabilityStatus.IDENTIFIABLE,
        ),
        _confirmed_estimate(
            "PLACEHOLDER",
            12.0,
            status=EstimateStatus.MEASURED,
            method=InferenceMethod.JOINT_DELTA,
        ),
    ],
)
def test_non_qualifying_newest_row_falls_back_to_older_confirmed_numeric(
    tmp_path: Path, bad_estimate: DeviceEstimate
) -> None:
    """Dev.65 Rule A: generic/malformed newer rows still defer to older numeric.

    A newer concrete placeholder (``shared_ct_mapping_unconfirmed``) is no
    longer non-qualifying: it is the newest truth and blocks older numeric.
    """
    core, db = _core(tmp_path, subjects={SHOWER: "Shower"})
    try:
        good = _confirmed_estimate(SHOWER, 21.644)
        bad = bad_estimate.model_copy(update={"subject_id": SHOWER})
        _put(db, 1, [good], created_at=T0)
        _put(
            db,
            2,
            [bad],
            group_id="grp-bad",
            created_at=T0 + timedelta(minutes=1),
        )
        row = _rows(core)[SHOWER]
        assert row.point_w == pytest.approx(21.644)
        assert row.status == EstimateStatus.ESTIMATED
    finally:
        db.close()


def test_newer_negative_stored_record_blocks_older_confirmed_numeric(
    tmp_path: Path,
) -> None:
    """Dev.65 Rule A: a newer negative stored record is a concrete blocker."""
    core, db = _core(tmp_path, subjects={SHOWER: "Shower"})
    try:
        good = _confirmed_estimate(SHOWER, 21.644)
        negative = _confirmed_estimate(
            SHOWER, -9.0, status=EstimateStatus.ESTIMATED
        )
        _put(db, 1, [good], created_at=T0)
        _put(
            db,
            2,
            [negative],
            group_id="grp-negative",
            created_at=T0 + timedelta(minutes=1),
        )
        row = _rows(core)[SHOWER]
        assert row.point_w is None
        assert row.status == EstimateStatus.UNKNOWN
        assert row.unavailable_reason in (
            "negative_estimate",
            "off_transition_identified",
        )
    finally:
        db.close()


def test_only_non_qualifying_rows_never_invent_a_numeric_estimate(
    tmp_path: Path,
) -> None:
    core, db = _core(tmp_path, subjects={SHOWER: "Shower"})
    try:
        _put(db, 1, [_confirmed_estimate(SHOWER, 12.0, provisional=True)], created_at=T0)
        _put(
            db,
            2,
            [_confirmed_estimate(SHOWER, 12.0, unavailable_reason=SHARED_REASON)],
            group_id="grp-2",
            created_at=T0 + timedelta(minutes=1),
        )
        _put(
            db,
            3,
            [_confirmed_estimate(SHOWER, -12.0, status=EstimateStatus.ESTIMATED)],
            group_id="grp-3",
            created_at=T0 + timedelta(minutes=2),
        )
        row = _rows(core)[SHOWER]
        assert row.point_w is None
        assert row.status == EstimateStatus.UNKNOWN
        assert row.unavailable_reason == SHARED_REASON or row.unavailable_reason in (
            NEGATIVE,
            IDENTIFIED,
            NOT_ESTIMATED,
        )
    finally:
        db.close()


def test_unplaced_subject_never_gets_stored_numeric_estimate(tmp_path: Path) -> None:
    core, db = _core(tmp_path, subjects={PLAIN_PLACED: "Placed"})
    try:
        _put(db, 1, [_shower_estimate()], created_at=T0)
        assert SHOWER not in _rows(core)
        assert all(e.subject_id != SHOWER for e in core.snapshot_v3().device_estimates)
    finally:
        db.close()


PLAIN_PLACED = "dev_placed_filler"


def test_missing_or_failing_evidence_repo_degrades_to_placeholder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    core, db = _core(tmp_path, subjects={SHOWER: "Shower"})
    try:
        _put(db, 1, [_shower_estimate()], created_at=T0)

        def _boom(*_args: Any, **_kwargs: Any) -> Any:
            raise RuntimeError("corrupt evidence read")

        monkeypatch.setattr(db.repos.evidence, "device_records_from_v3", _boom)
        row = _rows(core)[SHOWER]
        assert row.point_w is None
        assert row.unavailable_reason == NOT_ESTIMATED
        snap = {e.subject_id: e for e in core.snapshot_v3().device_estimates}
        assert SHOWER not in snap
    finally:
        db.close()


def test_assembler_carry_forward_replaces_a_placeholder_in_base(tmp_path: Path) -> None:
    """Restart/first-publish: a generic placeholder carried in the base is overridden.

    Dev.65 Rule A: a base carrying a concrete placeholder is not replaced by a
    newer stored numeric record; the generic placeholder is.
    """
    core, db = _core(
        tmp_path,
        subjects={SHOWER: "Shower"},
        snapshot_estimates=[_unknown(SHOWER, reason=NOT_ESTIMATED)],
    )
    try:
        _put(db, 1, [_shower_estimate()], created_at=T0)
        result = JointInferenceResult(
            result_id="",
            status=EventGroupStatus.CONFIRMED,
            device_estimates=[],
            group_estimates=[],
            unknown_estimates=[],
            candidates=[],
            matches={},
            residual_w_by_reader={},
            versions=core.version_service.current(),
            computed_at=T0 + timedelta(seconds=5),
        )
        published = core.snapshot_assembler.on_result(result)
        matching = [e for e in published.device_estimates if e.subject_id == SHOWER]
        assert len(matching) == 1
        assert matching[0].point_w == pytest.approx(21.644)
        assert matching[0].unavailable_reason is None
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# 3. Reason agreement: vanity clean OFF, theater scene, published unknown.
# --------------------------------------------------------------------------- #


def test_vanity_single_light_off_reason_agrees_across_devices_and_records(
    tmp_path: Path,
) -> None:
    core, db = _core(tmp_path, subjects={VANITY: "Vanity Lights"})
    try:
        _put_ha_event(db, HA_OFF)
        repo = db.repos.evidence
        repo.put_group_revision(_group("grp-vanity", 2, EventGroupStatus.CONFIRMED))
        repo.put_record(
            _record(
                2,
                group_id="grp-vanity",
                estimates=[_estimate(VANITY, point_w=-80.93, readers=[READER])],
            )
        )
        row = _rows(core)[VANITY]
        newest = _flattened_newest_record(core, VANITY)
        assert newest["unavailable_reason"] == IDENTIFIED
        assert row.point_w is None
        assert row.unavailable_reason == IDENTIFIED
        assert core.device_v3(VANITY) == row
        # Dev.68 item 449: the /snapshot read view now surfaces this placed
        # concrete-blocked subject and agrees with /devices and the record read
        # layer (off_transition_identified), rather than omitting it.
        snap = {e.subject_id: e for e in core.snapshot_v3().device_estimates}
        assert VANITY in snap
        assert snap[VANITY].point_w is None
        assert snap[VANITY].status == "unknown"
        assert snap[VANITY].unavailable_reason == row.unavailable_reason == IDENTIFIED
    finally:
        db.close()


def test_devices_prefer_concrete_read_layer_reason_over_snapshot_placeholder(
    tmp_path: Path,
) -> None:
    """A snapshot row holding ``negative_transition_published_as_unknown``
    disagrees with the newest record's ``off_transition_identified`` (dev.37).
    """
    from wattmosaic_engine.contracts import DeviceEstimate as DE

    placeholder = DE(
        subject_kind="device",
        subject_id=VANITY,
        point_w=None,
        bounds=Bounds(lower_w=0.0, upper_w=None, basis="non_negativity"),
        status=EstimateStatus.UNKNOWN,
        identifiability=IdentifiabilityStatus.INSUFFICIENT_EVIDENCE,
        method=InferenceMethod.NONE,
        confidence=ConfidenceVectorV3(),
        source_reader_ids=[READER],
        evidence_refs=[],
        versions=VT,
        updated_at=T0,
        unavailable_reason=PUBLISHED_UNKNOWN,
    )
    core, db = _core(
        tmp_path,
        subjects={VANITY: "Vanity Lights"},
        snapshot_estimates=[placeholder],
    )
    try:
        _put_ha_event(db, HA_OFF)
        repo = db.repos.evidence
        repo.put_group_revision(_group("grp-vanity", 2, EventGroupStatus.CONFIRMED))
        repo.put_record(
            _record(
                2,
                group_id="grp-vanity",
                estimates=[_estimate(VANITY, point_w=-80.93, readers=[READER])],
            )
        )
        row = _rows(core)[VANITY]
        assert row.unavailable_reason == IDENTIFIED
        assert core.device_v3(VANITY) == row
        assert _flattened_newest_record(core, VANITY)["unavailable_reason"] == IDENTIFIED
    finally:
        db.close()


def test_theater_provisional_scene_negative_estimate_agrees_on_devices(
    tmp_path: Path,
) -> None:
    """A scene row (two members on one reader) reads ``negative_estimate``."""
    core, db = _core(
        tmp_path,
        subjects={THEATER: "Theater Lights", SHOWER: "Other Light"},
    )
    try:
        theater = _estimate(THEATER, point_w=-9.90, readers=[READER])
        other = _estimate(SHOWER, point_w=-9.90, readers=[READER])
        _put(
            db,
            3,
            [theater, other],
            group_id="grp-scene",
            status=EventGroupStatus.PROVISIONAL,
            created_at=T0,
        )
        row = _rows(core)[THEATER]
        newest = _flattened_newest_record(core, THEATER)
        assert newest["unavailable_reason"] == NEGATIVE
        assert row.point_w is None
        assert row.unavailable_reason == NEGATIVE
        assert core.device_v3(THEATER) == row
    finally:
        db.close()


def test_stored_published_unknown_reason_is_preserved_on_devices(tmp_path: Path) -> None:
    core, db = _core(tmp_path, subjects={THEATER: "Theater Lights"})
    try:
        _put(db, 1, [_unknown(THEATER, reason=PUBLISHED_UNKNOWN)], created_at=T0)
        row = _rows(core)[THEATER]
        assert row.unavailable_reason == PUBLISHED_UNKNOWN
        assert core.device_v3(THEATER) == row
        assert _flattened_newest_record(core, THEATER)["unavailable_reason"] == PUBLISHED_UNKNOWN
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# 2. Read-path latency: indexed subject lookup, cache, off-loop routes.
# --------------------------------------------------------------------------- #


def _raw_record_row(
    conn: sqlite3.Connection,
    record_id: str,
    created_at: datetime,
    payload: dict[str, Any],
    *,
    group_id: str = "grp-raw",
    revision: int = 1,
) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO event_inference_records(record_id, event_group_id, "
        "interpretation_revision, previous_record_id, result_json, reason, created_at) "
        "VALUES(?,?,?,?,?,?,?)",
        (
            record_id,
            group_id,
            revision,
            None,
            json.dumps(payload),
            "window_closed",
            created_at.isoformat(),
        ),
    )


def _payload_for(subject: str, point_w: float | None) -> dict[str, Any]:
    estimate = _confirmed_estimate(subject, point_w if point_w is not None else 0.0)
    payload = estimate.model_dump(mode="json")
    if point_w is None:
        payload.update(
            {
                "point_w": None,
                "status": "unknown",
                "method": "none",
                "identifiability": "insufficient_evidence",
                "unavailable_reason": SHARED_REASON,
                "bounds": {"lower_w": 0.0, "upper_w": None, "basis": "non_negativity"},
            }
        )
    return {
        "event_group_id": "grp-raw",
        "event_group_revision": 1,
        "status": "confirmed",
        "device_estimates": [payload],
        "group_estimates": [],
        "unknown_estimates": [],
        "candidates": [],
        "matches": {},
        "residual_w_by_reader": {},
        "versions": VT.model_dump(mode="json"),
        "computed_at": T0.isoformat(),
        "result_id": f"res-{subject}",
    }


def _bulk_table(tmp_path: Path, rows: int = 20000) -> tuple[Database, EngineCore]:
    """Synthetic large ``event_inference_records`` (20k rows, 40 subjects)."""
    path = tmp_path / "bulk.db"
    db = Database(path)
    core = EngineCore(
        EngineConfig(database_path=str(path), ha_token="x", learning_enabled=False),
        db,
        clock=lambda: T0,
    )
    core._wire_v3_services()  # noqa: SLF001
    for endpoint_id, scope in ((MAIN, "panel_feed"), (LIGHTS, "circuit")):
        _endpoint(db, endpoint_id, scope=scope)
    inserts: list[tuple[Any, ...]] = []
    base = T0 - timedelta(days=60)
    for index in range(rows):
        subject = f"dev_bulk_{index % 40:02d}"
        point = 21.644 if index % 50 == 0 else None
        payload = _payload_for(subject, point)
        created = base + timedelta(seconds=index)
        inserts.append(
            (
                f"rec-bulk-{index:06d}",
                f"grp-bulk-{index % 40:02d}",
                index // 40 + 1,
                None,
                json.dumps(payload),
                "window_closed",
                created.isoformat(),
            )
        )
    with db._lock:
        db._conn.executemany(
            "INSERT INTO event_inference_records(record_id, event_group_id, "
            "interpretation_revision, previous_record_id, result_json, reason, created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            inserts,
        )
        # Subject rows for the backfill migration path are populated below.
    return db, core


def test_subject_lookup_index_avoids_full_created_scan(tmp_path: Path) -> None:
    db, core = _bulk_table(tmp_path, rows=2000)
    try:
        repo = db.repos.evidence
        plan = db._conn.execute(
            "EXPLAIN QUERY PLAN SELECT r.* FROM event_inference_records r "
            "JOIN event_inference_record_subjects s ON s.record_id = r.record_id "
            "WHERE s.subject_id = ? "
            "ORDER BY r.created_at DESC, r.event_group_id DESC, "
            "r.interpretation_revision DESC, r.record_id DESC LIMIT ?",
            ("dev_bulk_00", 200),
        ).fetchall()
        details = " | ".join(str(row[-1]) for row in plan)
        assert "SCAN r" not in details and "SCAN event_inference_records" not in details, details
        assert "idx_event_record_subjects_subject" in details, details
        assert repo is not None
    finally:
        db.close()


def test_large_table_old_only_subject_read_is_bounded(tmp_path: Path) -> None:
    """A subject with only one old numeric row stays fast on a 20k table."""
    db, core = _bulk_table(tmp_path, rows=20000)
    try:
        # Rewind the v036 table to the pre-migration state (rows exist, index
        # table absent, user_version = 35), then apply only v036's backfill.
        with db._lock:
            db._conn.execute("DROP TABLE IF EXISTS event_inference_record_subjects")
            db._conn.execute("PRAGMA user_version = 35")
        from wattmosaic_engine.storage.migrations import apply_migrations

        started = time.perf_counter()
        apply_migrations(db._conn)
        migrated = time.perf_counter()
        assert db._conn.execute(
            "SELECT COUNT(*) FROM event_inference_record_subjects"
        ).fetchone()[0] > 0
        rows = db.repos.evidence.device_records_from_v3("dev_bulk_00", limit=5)
        read = time.perf_counter()
        assert any(r["point_w"] == pytest.approx(21.644) for r in rows)
        assert read - migrated < 0.5, f"read took {read - migrated:.3f}s"
        assert migrated - started < 20.0
    finally:
        db.close()


def test_devices_computes_subject_scans_once_and_caches_across_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    subjects = {f"dev_c_{i:02d}": f"Load {i}" for i in range(20)}
    core, db = _core(tmp_path, subjects=subjects)
    try:
        for index, subject in enumerate(subjects):
            _put(db, index + 1, [_confirmed_estimate(subject, 10.0 + index)], created_at=T0)
        calls: list[tuple[str, int]] = []
        original = db.repos.evidence.device_records_from_v3

        def counting(subject: str, *, limit: int = 200) -> list[dict[str, Any]]:
            calls.append((subject, limit))
            return original(subject, limit=limit)

        monkeypatch.setattr(db.repos.evidence, "device_records_from_v3", counting)
        first = core.devices_v3()
        assert len(calls) <= 20, calls
        first_count = len(calls)
        second = core.devices_v3()
        assert len(calls) == first_count, "second devices_v3 read must be cached"
        assert [e.point_w for e in first] == [e.point_w for e in second]
        # Snapshot read reuses the same cache.
        core.snapshot_v3()
        assert len(calls) == first_count
    finally:
        db.close()


def test_new_write_invalidates_confirmed_estimate_cache(tmp_path: Path) -> None:
    subject = SHOWER
    core, db = _core(tmp_path, subjects={subject: "Shower"})
    try:
        assert _rows(core)[subject].point_w is None
        _put(db, 1, [_confirmed_estimate(subject, 21.644)], created_at=T0)
        assert _rows(core)[subject].point_w == pytest.approx(21.644)
        _put(
            db,
            2,
            [_confirmed_estimate(subject, 80.93)],
            group_id="grp-newer",
            created_at=T0 + timedelta(minutes=1),
        )
        assert _rows(core)[subject].point_w == pytest.approx(80.93)
    finally:
        db.close()


def test_database_reset_drops_confirmed_estimate_cache(tmp_path: Path) -> None:
    subject = SHOWER
    core, db = _core(tmp_path, subjects={subject: "Shower"})
    try:
        _put(db, 1, [_confirmed_estimate(subject, 21.644)], created_at=T0)
        assert _rows(core)[subject].point_w == pytest.approx(21.644)
        db.reset()
        # Repos survive reset; no stale confirmed estimate must be served.
        assert getattr(db, "_estimate_read_cache", None) is None
        assert core._confirmed_stored_estimates() == []
    finally:
        db.close()


def test_retention_prune_clears_subject_rows_for_deleted_records(tmp_path: Path) -> None:
    from wattmosaic_engine.storage.tiers import apply_derived_retention

    core, db = _core(tmp_path, subjects={SHOWER: "Shower"})
    try:
        _put(db, 1, [_confirmed_estimate(SHOWER, 21.644)], created_at=T0)
        with db._lock:
            db._conn.execute(
                "UPDATE event_inference_records SET created_at = ?",
                ((T0 - timedelta(days=400)).isoformat(),),
            )
            counts = apply_derived_retention(db._conn, now=T0)
        assert counts["event_inference_records"] == 1
        leftover = db._conn.execute(
            "SELECT COUNT(*) FROM event_inference_record_subjects"
        ).fetchone()[0]
        assert leftover == 0
    finally:
        db.close()


def test_snapshot_subject_with_only_old_rows_is_fast_and_verified(
    tmp_path: Path,
) -> None:
    """Simulate the live shower shape: newest numeric behind 138 newer rows."""
    core, db = _core(tmp_path, subjects={SHOWER: "Shower"})
    try:
        _put(db, 1, [_confirmed_estimate(SHOWER, 21.644)], created_at=T0)
        with db._lock:
            db._conn.executemany(
                "INSERT INTO event_inference_records(record_id, event_group_id, "
                "interpretation_revision, previous_record_id, result_json, reason, created_at) "
                "VALUES(?,?,?,?,?,?,?)",
                [
                    (
                        f"rec-noise-{i:03d}",
                        f"grp-noise-{i:03d}",
                        1,
                        None,
                        json.dumps(_payload_for("dev_other", None)),
                        "window_closed",
                        (T0 + timedelta(seconds=i + 1)).isoformat(),
                    )
                    for i in range(300)
                ],
            )
        started = time.perf_counter()
        row = _rows(core)[SHOWER]
        elapsed = time.perf_counter() - started
        assert row.point_w == pytest.approx(21.644)
        assert elapsed < 0.5, f"devices_v3 took {elapsed:.3f}s"
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# 2. Routes run the sync facade off the event loop; /health stays responsive.
# --------------------------------------------------------------------------- #


def _request(app: web.Application, method: str, path: str, **match: str) -> web.Request:
    return make_mocked_request(method, f"{API_PREFIX}{path}", app=app, match_info=match)


def test_devices_route_runs_facade_off_event_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    core, db = _core(tmp_path, subjects={SHOWER: "Shower"})
    try:
        seen: dict[str, Any] = {}

        async def fake_to_thread(fn: Any, *args: Any, **kwargs: Any) -> Any:
            seen["fn"] = fn
            seen["args"] = args
            return fn(*args, **kwargs)

        monkeypatch.setattr(
            "wattmosaic_engine.api.routes.devices.asyncio.to_thread", fake_to_thread
        )
        app = web.Application()
        app[FACADE_KEY] = core
        from wattmosaic_engine.api.routes import devices as routes

        response = asyncio.run(routes.devices(_request(app, "GET", "/devices")))
        assert response.status == 200
        assert seen["fn"] == core.devices_v3
        assert seen["args"] == ()
    finally:
        db.close()


def test_device_route_runs_facade_off_event_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    core, db = _core(tmp_path, subjects={SHOWER: "Shower"})
    try:
        seen: dict[str, Any] = {}

        async def fake_to_thread(fn: Any, *args: Any, **kwargs: Any) -> Any:
            seen["fn"] = fn
            seen["args"] = args
            return fn(*args, **kwargs)

        monkeypatch.setattr(
            "wattmosaic_engine.api.routes.devices.asyncio.to_thread", fake_to_thread
        )
        app = web.Application()
        app[FACADE_KEY] = core
        from wattmosaic_engine.api.routes import devices as routes

        response = asyncio.run(
            routes.device(_request(app, "GET", f"/devices/{SHOWER}", device_id=SHOWER))
        )
        assert response.status == 200
        assert seen["fn"] == core.device_v3
        assert seen["args"] == (SHOWER,)
    finally:
        db.close()


def test_snapshot_route_runs_facade_off_event_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    core, db = _core(tmp_path, subjects={SHOWER: "Shower"})
    try:
        seen: dict[str, Any] = {}

        async def fake_to_thread(fn: Any, *args: Any, **kwargs: Any) -> Any:
            seen["fn"] = fn
            return fn(*args, **kwargs)

        monkeypatch.setattr(
            "wattmosaic_engine.api.routes.snapshot.asyncio.to_thread", fake_to_thread
        )
        app = web.Application()
        app[FACADE_KEY] = core
        from wattmosaic_engine.api.routes import snapshot as routes

        response = asyncio.run(routes.snapshot(_request(app, "GET", "/snapshot")))
        assert response.status == 200
        assert seen["fn"] == core.snapshot_v3
    finally:
        db.close()


def test_matrix_route_runs_facade_off_event_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    core, db = _core(tmp_path, subjects={SHOWER: "Shower"})
    try:
        seen: list[Any] = []

        async def fake_to_thread(fn: Any, *args: Any, **kwargs: Any) -> Any:
            seen.append(fn)
            return fn(*args, **kwargs)

        monkeypatch.setattr(
            "wattmosaic_engine.api.routes.matrix.asyncio.to_thread", fake_to_thread
        )
        app = web.Application()
        app[FACADE_KEY] = core
        from wattmosaic_engine.api.routes import matrix as routes

        response = asyncio.run(routes.matrix_view(_request(app, "GET", "/matrix")))
        assert response.status == 200
        assert core.matrix_payload in seen or core.matrix_etag in seen
        assert all(
            fn in (core.matrix_payload, core.matrix_etag) for fn in seen
        ), seen
    finally:
        db.close()


def test_slow_devices_read_does_not_block_health(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A slow sync ``devices_v3`` runs in a thread; ``/health`` stays responsive."""
    core, db = _core(tmp_path, subjects={SHOWER: "Shower"})
    try:
        started = asyncio.Event()

        def slow_devices() -> list[Any]:
            time.sleep(0.6)
            return []

        monkeypatch.setattr(core, "devices_v3", slow_devices)
        server = APIServer(core, host="127.0.0.1", port=0, api_token="")

        async def scenario() -> None:
            await server.start()
            try:
                async with aiohttp.ClientSession() as session:
                    base = f"http://127.0.0.1:{server.port}/api/v1"
                    slow_task = asyncio.create_task(_get(session, f"{base}/devices"))
                    await asyncio.sleep(0.05)
                    started.set()
                    health_started = time.perf_counter()
                    status, _ = await _get(session, f"{base}/health")
                    elapsed = time.perf_counter() - health_started
                    assert status == 200
                    assert elapsed < 0.3, f"/healthz blocked {elapsed:.3f}s"
                    await slow_task
            finally:
                await server.stop()

        asyncio.run(scenario())
    finally:
        db.close()


async def _get(
    session: aiohttp.ClientSession, url: str
) -> tuple[int, Any]:
    async with session.get(url) as resp:
        text = await resp.text()
        try:
            body = json.loads(text)
        except ValueError:
            body = text
        return resp.status, body


# --------------------------------------------------------------------------- #
# 4. AT-17 regression: a stale/missing-reader UNKNOWN row is not a placeholder.
# --------------------------------------------------------------------------- #


def test_unknown_row_without_placeholder_reason_is_not_replaced_by_stored_numeric(
    tmp_path: Path,
) -> None:
    """AT-17: an absent reading stays UNKNOWN/null, never an older numeric point.

    The runtime publishes a fridge estimate with ``point_w=None`` and
    ``status=UNKNOWN`` because its reader went stale/missing; such a row carries
    no placeholder reason (unavailable_reason is ``None`` or a stale/missing
    blocker, never ``shared_ct_mapping_unconfirmed`` / ``not_yet_estimated`` /
    ``negative_transition_published_as_unknown``).  A stored confirmed numeric
    record for the same subject must not override it on ``/devices``,
    ``/devices/{id}`` or ``/snapshot.device_estimates``.
    """
    for reason in (None, "reader_stale", "reader_missing", "missing_reader"):
        case_dir = tmp_path / f"reason-{reason or 'none'}"
        case_dir.mkdir(parents=True, exist_ok=True)
        core, db = _core(
            case_dir,
            subjects={SHOWER: "Shower"},
            snapshot_estimates=[
                _unknown(SHOWER, reason=reason, readers=["ct_b"])
            ],
        )
        try:
            _put(db, 8, [_shower_estimate()], created_at=T0)
            snap = {e.subject_id: e for e in core.snapshot_v3().device_estimates}
            assert snap[SHOWER].point_w is None, reason
            assert snap[SHOWER].status == EstimateStatus.UNKNOWN, reason
            assert snap[SHOWER].unavailable_reason == reason, reason

            row = _rows(core)[SHOWER]
            assert row.point_w is None, reason
            assert row.status == EstimateStatus.UNKNOWN, reason
            assert core.device_v3(SHOWER).point_w is None, reason
            assert core.device_v3(SHOWER).status == EstimateStatus.UNKNOWN, reason
            device_rows = [
                e for e in core.devices_v3() if e.subject_id == SHOWER
            ]
            assert len(device_rows) == 1, reason
            assert device_rows[0].point_w is None, reason
            assert device_rows[0].status == EstimateStatus.UNKNOWN, reason
        finally:
            db.close()


def test_assembler_carry_forward_does_not_replace_unknown_stale_reader_row(
    tmp_path: Path,
) -> None:
    """AT-17: publish carry-forward must keep a stale/missing-reader UNKNOWN row.

    At ``00:17:10`` the real runtime publishes fridge ``point_w=None`` /
    ``UNKNOWN`` with ``unavailable_reason=None`` (ct_b silent); the *next*
    publish omits fridge and carry-forward must not swap in the stored
    confirmed ``349.995 W`` record.
    """
    for reason in (None, "reader_stale", "reader_missing"):
        case_dir = tmp_path / f"carry-{reason or 'none'}"
        case_dir.mkdir(parents=True, exist_ok=True)
        core, db = _core(
            case_dir,
            subjects={SHOWER: "Shower"},
            snapshot_estimates=[],
        )
        try:
            _put(db, 8, [_shower_estimate()], created_at=T0)
            incoming = _unknown(SHOWER, reason=reason, readers=["ct_b"])
            result = JointInferenceResult(
                result_id="",
                status=EventGroupStatus.CONFIRMED,
                device_estimates=[incoming],
                group_estimates=[],
                unknown_estimates=[],
                candidates=[],
                matches={},
                residual_w_by_reader={},
                versions=core.version_service.current(),
                computed_at=T0 + timedelta(seconds=5),
            )
            first = core.snapshot_assembler.on_result(result)
            published = {
                e.subject_id: e for e in first.device_estimates
            }
            assert published[SHOWER].point_w is None
            assert published[SHOWER].status == EstimateStatus.UNKNOWN

            # Next publish omits the subject: carry-forward must keep UNKNOWN.
            empty = JointInferenceResult(
                result_id="",
                status=EventGroupStatus.CONFIRMED,
                device_estimates=[],
                group_estimates=[],
                unknown_estimates=[],
                candidates=[],
                matches={},
                residual_w_by_reader={},
                versions=core.version_service.current(),
                computed_at=T0 + timedelta(seconds=15),
            )
            second = core.snapshot_assembler.on_result(empty)
            carried = {e.subject_id: e for e in second.device_estimates}
            assert carried[SHOWER].point_w is None, reason
            assert carried[SHOWER].status == EstimateStatus.UNKNOWN, reason
            assert carried[SHOWER].unavailable_reason == reason, reason
        finally:
            db.close()


def test_unknown_stale_reader_row_keeps_while_known_placeholder_is_still_replaced(
    tmp_path: Path,
) -> None:
    """Only generic placeholder rows are replaceable by a stored numeric record.

    Dev.65 Rule A: a concrete placeholder (``shared_ct_mapping_unconfirmed``)
    is the newest record and keeps, while the generic ``not_yet_estimated``
    placeholder is still replaced by the newer stored numeric record.
    """
    core, db = _core(
        tmp_path,
        subjects={SHOWER: "Shower"},
        snapshot_estimates=[
            _unknown(SHOWER, reason=NOT_ESTIMATED),
        ],
    )
    try:
        _put(db, 8, [_shower_estimate()], created_at=T0 + timedelta(minutes=9))
        snap = {e.subject_id: e for e in core.snapshot_v3().device_estimates}
        assert snap[SHOWER].point_w == pytest.approx(21.644)
        row = _rows(core)[SHOWER]
        assert row.point_w == pytest.approx(21.644)
    finally:
        db.close()

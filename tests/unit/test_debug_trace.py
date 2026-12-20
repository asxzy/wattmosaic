"""Debug trace reads: event groups, their full evidence chain and raw samples.

The panel's ``#/debug`` view reads ``GET /events``, ``GET /events/{group_id}``
and ``GET /samples``.  These tests pin the storage additions, the facade read
methods on a real :class:`EngineCore` and the thin HTTP routes:

* latest-revision-only group listing with ``status``/``since`` filters;
* the full trace payload (HA events, revisions/sub-events, evidence windows,
  inference records oldest-first, members) without fabricating absent rows;
* sample-window filtering, newest-N bounded reads returned oldest-first, null
  power preserved, and the raw-capture state mirrored from configuration;
* route validation (bad timestamps/limits, unknown group 404) and the
  no-backend fallback on :class:`NullFacade`.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import aiohttp
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from wattmosaic_engine.api.routes import samples as sample_routes
from wattmosaic_engine.api.server import API_PREFIX, FACADE_KEY, APIServer, NullFacade
from wattmosaic_engine.config.settings import EngineConfig
from wattmosaic_engine.contracts import (
    Bounds,
    ConfidenceVectorV3,
    DeviceEstimate,
    DeviceGroupEstimate,
    EstimateStatus,
    EventEvidence,
    EventGroup,
    EventGroupStatus,
    EventInferenceRecord,
    EvidenceRef,
    HAEvent,
    IdentifiabilityStatus,
    InferenceMethod,
    JointInferenceResult,
    MeasurementBasis,
    MeasurementType,
    QualityFlag,
    ReaderDelta,
    ReaderMeasurement,
    SubEvent,
    SubEventKind,
    VersionTriple,
)
from wattmosaic_engine.main import EngineCore
from wattmosaic_engine.storage.database import Database

H0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
VT = VersionTriple(
    topology_version_id="topo-1", mapping_version_id="map-1", model_set_id="mset-1"
)
TOKEN = "debug-test-token"
HEADERS = {"X-API-Token": TOKEN}


def _core(tmp_path: Path, *, raw_capture_days: int = 0) -> tuple[EngineCore, Database]:
    db = Database(tmp_path / "debug.db")
    config = EngineConfig(
        database_path=str(tmp_path / "debug.db"),
        ha_token="not-used",
        raw_capture_days=raw_capture_days,
    )
    return EngineCore(config, db, clock=lambda: H0), db


def _evidence(
    evidence_id: str = "evd-1",
    *,
    reader_id: str = "ct_a",
    delta_w: float = 45.0,
    samples: list[tuple[datetime, float | None]] | None = None,
) -> EventEvidence:
    return EventEvidence(
        evidence_id=evidence_id,
        reader_id=reader_id,
        measurement_event_id="mev-1",
        window_start=H0 - timedelta(seconds=10),
        window_end=H0 + timedelta(seconds=10),
        samples=samples
        if samples is not None
        else [(H0 - timedelta(seconds=5), 100.0), (H0 + timedelta(seconds=5), 145.0)],
        baseline_w=100.0,
        sigma_w=1.5,
        delta_w=delta_w,
        quality_flags=[QualityFlag.PRIMED],
        topology_version_id="topo-1",
        finalized=True,
    )


def _ha_event(
    *,
    entity_id: str = "light.lamp",
    observed_at: datetime = H0,
) -> HAEvent:
    return HAEvent.make(
        entity_id=entity_id,
        observed_at=observed_at,
        received_at=observed_at,
        from_state="off",
        to_state="on",
        linked=True,
        context_id="ctx-1",
    )


def _group(
    group_id: str = "grp-1",
    *,
    revision: int = 1,
    status: EventGroupStatus = EventGroupStatus.CONFIRMED,
    opened_at: datetime = H0,
    closed_at: datetime | None = None,
    ha_event_id: str = "ha-1",
    evidence_id: str | None = "evd-1",
    extra_missing_delta: bool = False,
) -> EventGroup:
    sub_events = [
        SubEvent(
            sub_event_id="sub-ha",
            kind=SubEventKind.HA_STATE,
            ref=EvidenceRef(kind="ha_event", id=ha_event_id),
            observed_at=opened_at,
            timestamp_uncertainty_s=0.5,
        )
    ]
    deltas = [
        ReaderDelta(
            reader_id="ct_a",
            delta_w=45.0,
            sigma_w=1.5,
            completeness="complete",
            evidence_ref=EvidenceRef(kind="event_evidence", id=evidence_id)
            if evidence_id is not None
            else None,
        )
    ]
    if extra_missing_delta:
        deltas.append(
            ReaderDelta(
                reader_id="ct_b",
                delta_w=None,
                sigma_w=None,
                completeness="missing",
                evidence_ref=None,
            )
        )
    return EventGroup(
        group_id=group_id,
        revision=revision,
        status=status,
        opened_at=opened_at,
        closed_at=closed_at,
        sub_events=sub_events,
        reader_deltas=deltas,
        grouping_reasons=["temporal_overlap"],
        versions=VT,
    )


def _device_estimate(
    subject_id: str = "lamp",
    *,
    point_w: float | None = 45.0,
    identifiability: IdentifiabilityStatus = IdentifiabilityStatus.IDENTIFIABLE,
    status: EstimateStatus = EstimateStatus.ESTIMATED,
    group_id: str | None = None,
) -> DeviceEstimate:
    if point_w is None:
        status = EstimateStatus.UNKNOWN
    return DeviceEstimate(
        subject_kind="device",
        subject_id=subject_id,
        point_w=point_w,
        bounds=Bounds(lower_w=0.0, upper_w=100.0, basis="non_negativity")
        if point_w is not None
        else Bounds(lower_w=None, upper_w=100.0, basis="non_negativity"),
        status=status,
        identifiability=identifiability,
        group_id=group_id,
        method=InferenceMethod.JOINT_DELTA if point_w is not None else InferenceMethod.NONE,
        confidence=ConfidenceVectorV3(measurement_quality=0.9),
        source_reader_ids=["ct_a"],
        evidence_refs=[EvidenceRef(kind="event_evidence", id="evd-1")],
        versions=VT,
        updated_at=H0,
    )


def _group_estimate(
    group_id: str = "grp-shared",
    *,
    point_w: float | None = 120.0,
    identifiability: IdentifiabilityStatus = IdentifiabilityStatus.GROUP_IDENTIFIABLE,
) -> DeviceGroupEstimate:
    return DeviceGroupEstimate(
        group_id=group_id,
        member_ids=["lamp", "tv"],
        point_w=point_w,
        bounds=Bounds(lower_w=0.0, upper_w=200.0, basis="group_sum"),
        identifiability=identifiability,
        source_reader_ids=["ct_a"],
        evidence_refs=[EvidenceRef(kind="event_evidence", id="evd-1")],
        versions=VT,
        updated_at=H0,
    )


def _record(
    group_id: str = "grp-1",
    *,
    revision: int = 1,
    previous: str | None = None,
    device_estimates: list[DeviceEstimate] | None = None,
    group_estimates: list[DeviceGroupEstimate] | None = None,
    reason: str = "initial",
) -> EventInferenceRecord:
    result = JointInferenceResult(
        event_group_id=group_id,
        event_group_revision=revision,
        status=EventGroupStatus.CONFIRMED,
        device_estimates=device_estimates if device_estimates is not None else [_device_estimate()],
        group_estimates=group_estimates if group_estimates is not None else [],
        unknown_estimates=[],
        candidates=[],
        matches={},
        residual_w_by_reader={"ct_a": 0.0},
        versions=VT,
        computed_at=H0 + timedelta(minutes=revision),
    )
    return EventInferenceRecord(
        record_id=f"rec-{revision}",
        event_group_id=group_id,
        interpretation_revision=revision,
        previous_record_id=previous,
        result=result,
        reason=reason,
        created_at=H0 + timedelta(minutes=revision),
    )


def _reading(
    reader_id: str,
    power: float | None,
    at: datetime,
    seq: int,
) -> ReaderMeasurement:
    return ReaderMeasurement(
        reader_id=reader_id,
        observed_at=at,
        received_at=at,
        active_power_w=power,
        phase="l1",
        measurement_type=MeasurementType.INSTANTANEOUS,
        measurement_window_ms=1000,
        calibration_version="cal-1",
        measurement_basis=MeasurementBasis.CT_MEASURED,
        quality_flags=[],
        sequence=seq,
    )


# --------------------------------------------------------------------------- #
# Repository additions
# --------------------------------------------------------------------------- #


def test_group_revisions_returns_every_revision_oldest_first(tmp_path: Path) -> None:
    db = Database(tmp_path / "revs.db")
    try:
        repo = db.repos.evidence
        repo.put_group_revision(_group(revision=1, status=EventGroupStatus.MATCHING))
        repo.put_group_revision(_group(revision=2, status=EventGroupStatus.CONFIRMED))
        revisions = repo.group_revisions("grp-1")
        assert [g.revision for g in revisions] == [1, 2]
        assert [g.status for g in revisions] == [
            EventGroupStatus.MATCHING,
            EventGroupStatus.CONFIRMED,
        ]
        assert repo.group_revisions("unknown") == []
    finally:
        db.close()


def test_members_for_group_includes_reader_and_subject_rows_sorted(tmp_path: Path) -> None:
    db = Database(tmp_path / "members.db")
    try:
        repo = db.repos.evidence
        repo.put_group_revision(
            _group(revision=1, evidence_id="evd-1", extra_missing_delta=True)
        )
        repo.put_group_subjects(
            "grp-1", 1, [("device", "lamp", 45.0, 1.5, "ct_a")]
        )
        members = repo.members_for_group("grp-1", 1)
        # First the subject row, then the reader rows ordered by subject_id.
        assert members[0] == {
            "subject_kind": "device",
            "subject_id": "lamp",
            "delta_w": 45.0,
            "sigma_w": 1.5,
            "reader_id": "ct_a",
        }
        readers = [m for m in members if m["subject_kind"] == "reader"]
        assert [(m["subject_id"], m["reader_id"], m["delta_w"]) for m in readers] == [
            ("ct_b", "ct_b", None),
            ("evd-1", "ct_a", 45.0),
        ]
        assert repo.members_for_group("grp-1", 2) == []
    finally:
        db.close()


def test_latest_groups_returns_one_row_per_group_beyond_a_row_limit(
    tmp_path: Path,
) -> None:
    """The per-group read must not lose groups behind a row-based cap.

    600 groups x 2 revisions is 1200 stored rows: ``groups(limit=1000)`` can only
    ever see 1000 of them, and the Debug view then silently listed 500 groups.
    """
    db = Database(tmp_path / "latest_groups.db")
    try:
        repo = db.repos.evidence
        for index in range(600):
            opened = H0 + timedelta(seconds=index)
            repo.put_group_revision(
                _group(f"grp-{index:04d}", revision=1, status=EventGroupStatus.MATCHING,
                       opened_at=opened)
            )
            repo.put_group_revision(
                _group(f"grp-{index:04d}", revision=2, status=EventGroupStatus.CONFIRMED,
                       opened_at=opened)
            )

        # The old read is row-bounded and therefore truncates the group list.
        assert len({g.group_id for g in repo.groups(limit=1000)}) == 500

        # The per-group read counts groups: newest first, latest revision only.
        latest = repo.latest_groups(limit=200)
        assert len(latest) == 200
        assert len({g.group_id for g in latest}) == 200
        assert [g.group_id for g in latest[:3]] == ["grp-0599", "grp-0598", "grp-0597"]
        assert {g.revision for g in latest} == {2}
        # No limit: every group, still one row each.
        assert len(repo.latest_groups(limit=None)) == 600
    finally:
        db.close()


def test_latest_groups_filters_before_the_limit(tmp_path: Path) -> None:
    """A status/since filter must reach older groups, not only recent revisions.

    ``grp-new-*`` are all CONFIRMED and opened last, so a filter applied to a
    truncated newest-first row window would never reach ``grp-old-*``.
    """
    db = Database(tmp_path / "latest_groups_filter.db")
    try:
        repo = db.repos.evidence
        for index in range(150):
            opened = H0 - timedelta(hours=1) + timedelta(seconds=index)
            repo.put_group_revision(
                _group(f"grp-old-{index:03d}", status=EventGroupStatus.UNRESOLVED,
                       opened_at=opened)
            )
        for index in range(150):
            opened = H0 + timedelta(seconds=index)
            repo.put_group_revision(
                _group(f"grp-new-{index:03d}", revision=1,
                       status=EventGroupStatus.MATCHING, opened_at=opened)
            )
            repo.put_group_revision(
                _group(f"grp-new-{index:03d}", revision=2,
                       status=EventGroupStatus.CONFIRMED, opened_at=opened)
            )

        # grp-new-* superseded a MATCHING revision; only the live one may match.
        matching = repo.latest_groups(status=EventGroupStatus.MATCHING, limit=200)
        assert matching == []

        unresolved = repo.latest_groups(status="unresolved", limit=200)
        assert len(unresolved) == 150
        assert {g.group_id for g in unresolved} == {f"grp-old-{i:03d}" for i in range(150)}

        confirmed = repo.latest_groups(status=EventGroupStatus.CONFIRMED, limit=200)
        assert len(confirmed) == 150
        assert all(g.revision == 2 for g in confirmed)

        since = repo.latest_groups(since=H0, limit=None)
        assert len(since) == 150
        assert all(g.group_id.startswith("grp-new-") for g in since)
    finally:
        db.close()

    db = Database(tmp_path / "samples.db")
    try:
        repo = db.repos.samples
        t0 = H0
        rows = [
            _reading("ct_a", 10.0, t0, 1),
            _reading("ct_a", None, t0 + timedelta(seconds=1), 2),
            _reading("ct_b", 30.0, t0 + timedelta(seconds=2), 3),
            _reading("ct_a", 40.0, t0 + timedelta(seconds=3), 4),
        ]
        assert repo.insert_readings(rows) == 4

        # No filters: newest two rows, returned oldest first.
        newest = repo.readings_window(limit=2)
        assert [(r.sequence, r.active_power_w) for r in newest] == [(3, 30.0), (4, 40.0)]

        # Reader filter keeps a null active power (never 0) and the window bounds.
        ct_a = repo.readings_window("ct_a", limit=10)
        assert [r.sequence for r in ct_a] == [1, 2, 4]
        assert ct_a[1].active_power_w is None

        windowed = repo.readings_window(
            "ct_a",
            start=t0 + timedelta(seconds=1),
            end=t0 + timedelta(seconds=3),
            limit=10,
        )
        assert [r.sequence for r in windowed] == [2, 4]
        assert repo.readings_window("unknown", limit=10) == []
        # Limit is clamped to 1..500.
        assert len(repo.readings_window(limit=0)) == 1
    finally:
        db.close()


def test_readings_window_seeks_an_observed_at_index(tmp_path: Path) -> None:
    """Every shape of the read must use an index, never scan and sort the table.

    ``ct_samples`` originally carried only ``received_at`` indexes, so the
    observed-at ordered read re-sorted the whole capture horizon for at most 500
    rows (migration 32 adds the two indexes this pins).
    """
    db = Database(tmp_path / "samples-plan.db")
    try:
        sql = (
            "SELECT * FROM ct_samples WHERE 1=1{extra} "
            "ORDER BY observed_at DESC, sequence DESC, id DESC LIMIT ?"
        )
        cases = {
            "all readers": ("", (200,)),
            "one reader": (" AND ct_id = ?", ("ct_a", 200)),
            "window": (" AND observed_at >= ? AND observed_at <= ?", ("a", "b", 200)),
            "reader and window": (
                " AND ct_id = ? AND observed_at >= ? AND observed_at <= ?",
                ("ct_a", "a", "b", 200),
            ),
        }
        for label, (extra, params) in cases.items():
            details = [
                str(row[3])
                for row in db._conn.execute(
                    "EXPLAIN QUERY PLAN " + sql.format(extra=extra), params
                ).fetchall()
            ]
            # An index walk, not a table scan: the all-reader read walks
            # ``idx_ct_samples_observed`` in reverse (SQLite reports an
            # index-order walk as SCAN ... USING INDEX), and the bounded reads
            # SEARCH their index.  Neither builds a temp sort.
            assert any(
                "USING INDEX idx_ct_samples_observed" in detail
                or "USING INDEX idx_ct_samples_ct_observed" in detail
                for detail in details
            ), (label, details)
            assert not any(
                detail.strip() == "SCAN ct_samples" for detail in details
            ), (label, details)
            assert not any("TEMP B-TREE" in detail for detail in details), (label, details)

        indexes = {
            str(row[0])
            for row in db._conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='ct_samples'"
            )
        }
        assert {"idx_ct_samples_observed", "idx_ct_samples_ct_observed"} <= indexes
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# Facade reads on a real EngineCore
# --------------------------------------------------------------------------- #


def test_v3_events_returns_latest_revision_once_with_filters(tmp_path: Path) -> None:
    core, db = _core(tmp_path)
    try:
        repo = db.repos.evidence
        # grp-a is stored twice; only the latest (CONFIRMED) revision may list.
        repo.put_group_revision(
            _group("grp-a", revision=1, status=EventGroupStatus.MATCHING, opened_at=H0)
        )
        repo.put_group_revision(
            _group("grp-a", revision=2, status=EventGroupStatus.CONFIRMED, opened_at=H0)
        )
        repo.put_group_revision(
            _group(
                "grp-b",
                status=EventGroupStatus.MATCHING,
                opened_at=H0 + timedelta(hours=1),
            )
        )
        repo.put_group_revision(
            _group(
                "grp-c",
                status=EventGroupStatus.CONFIRMED,
                opened_at=H0 - timedelta(hours=1),
            )
        )

        all_rows = core.v3_events()
        assert [row["group_id"] for row in all_rows] == ["grp-b", "grp-a", "grp-c"]
        assert {row["group_id"]: row["revision"] for row in all_rows}["grp-a"] == 2

        confirmed = core.v3_events(status=EventGroupStatus.CONFIRMED)
        assert [row["group_id"] for row in confirmed] == ["grp-a", "grp-c"]
        # A string status is accepted and normalised too.
        assert [row["group_id"] for row in core.v3_events(status=" CONFIRMED ")] == [
            "grp-a",
            "grp-c",
        ]
        # Revision 1 of grp-a was MATCHING, but the live revision is CONFIRMED:
        # the status filter must not resurrect the superseded revision.
        assert [row["group_id"] for row in core.v3_events(status=EventGroupStatus.MATCHING)] == [
            "grp-b"
        ]

        since = core.v3_events(since=(H0 - timedelta(minutes=30)).isoformat())
        assert [row["group_id"] for row in since] == ["grp-b", "grp-a"]
        assert core.v3_events(since="not-a-date") == all_rows
    finally:
        db.close()


def test_v3_events_caps_the_listing_at_200(tmp_path: Path) -> None:
    core, db = _core(tmp_path)
    try:
        repo = db.repos.evidence
        for index in range(205):
            repo.put_group_revision(
                _group(f"grp-{index:03d}", opened_at=H0 + timedelta(seconds=index))
            )
        rows = core.v3_events()
        assert len(rows) == 200
        assert rows[0]["group_id"] == "grp-204"
    finally:
        db.close()


def test_v3_events_filter_reaches_past_the_200_newest_groups(tmp_path: Path) -> None:
    """A status filter must scan by group, not hide behind the 200-row bound.

    300 newer CONFIRMED groups are followed in storage order by 5 older
    UNRESOLVED groups.  The unfiltered list is capped at the 200 newest groups;
    asking for UNRESOLVED must still return the 5 older ones.
    """
    core, db = _core(tmp_path)
    try:
        repo = db.repos.evidence
        for index in range(300):
            opened = H0 + timedelta(seconds=index)
            repo.put_group_revision(
                _group(f"grp-new-{index:03d}", revision=1,
                       status=EventGroupStatus.MATCHING, opened_at=opened)
            )
            repo.put_group_revision(
                _group(f"grp-new-{index:03d}", revision=2,
                       status=EventGroupStatus.CONFIRMED, opened_at=opened)
            )
        for index in range(5):
            repo.put_group_revision(
                _group(
                    f"grp-old-{index:03d}",
                    status=EventGroupStatus.UNRESOLVED,
                    opened_at=H0 - timedelta(hours=1) + timedelta(seconds=index),
                )
            )

        newest = core.v3_events()
        assert len(newest) == 200
        assert {row["group_id"] for row in newest} == {"grp-new-299"} | {
            f"grp-new-{i:03d}" for i in range(100, 300)
        }

        old = core.v3_events(status=EventGroupStatus.UNRESOLVED)
        assert [row["group_id"] for row in old] == [f"grp-old-{i:03d}" for i in range(4, -1, -1)]
        # The superseded MATCHING revision of a CONFIRMED group is not live.
        assert core.v3_events(status=EventGroupStatus.MATCHING) == []
        assert core.v3_events(status="confirmed")[0]["group_id"] == "grp-new-299"
    finally:
        db.close()


def test_v3_event_returns_the_full_trace_chain(tmp_path: Path) -> None:
    core, db = _core(tmp_path)
    try:
        repo = db.repos.evidence
        repo.put_evidence(_evidence("evd-1"))
        ha = _ha_event()
        core._persist_ha_events([ha])
        repo.put_group_revision(
            _group(
                "grp-1",
                revision=1,
                status=EventGroupStatus.MATCHING,
                closed_at=None,
                ha_event_id=ha.event_id,
            )
        )
        repo.put_group_revision(
            _group(
                "grp-1",
                revision=2,
                status=EventGroupStatus.CONFIRMED,
                closed_at=H0 + timedelta(seconds=30),
                ha_event_id=ha.event_id,
            )
        )
        repo.put_group_subjects(
            "grp-1", 2, [("device", "lamp", 45.0, 1.5, "ct_a")]
        )
        first = _record(
            "grp-1",
            revision=1,
            device_estimates=[
                _device_estimate("lamp", point_w=40.0),
                _device_estimate(
                    "tv",
                    point_w=None,
                    identifiability=IdentifiabilityStatus.NON_IDENTIFIABLE,
                    group_id="grp-shared",
                ),
            ],
            group_estimates=[_group_estimate()],
        )
        second = _record(
            "grp-1",
            revision=2,
            previous="rec-1",
            reason="window_closed",
            device_estimates=[
                _device_estimate("lamp", point_w=45.0),
                _device_estimate(
                    "tv",
                    point_w=None,
                    identifiability=IdentifiabilityStatus.NON_IDENTIFIABLE,
                    group_id="grp-shared",
                ),
            ],
            group_estimates=[_group_estimate(point_w=125.0)],
        )
        repo.put_record(first)
        repo.put_record(second)

        payload = core.v3_event("grp-1")
        assert payload is not None
        assert payload["group_id"] == "grp-1"
        assert payload["group_revision"] == 2
        assert payload["status"] == "confirmed"
        assert payload["versions"] == VT.model_dump(mode="json")
        assert payload["latest_group"]["revision"] == 2
        assert payload["latest_group"]["sub_events"][0]["ref"]["kind"] == "ha_event"

        assert [row["revision"] for row in payload["revisions"]] == [1, 2]
        assert [row["interpretation_revision"] for row in payload["records"]] == [1, 2]
        assert payload["records"][1]["previous_record_id"] == "rec-1"
        tv = payload["records"][1]["result"]["device_estimates"][1]
        assert tv["subject_id"] == "tv"
        assert tv["point_w"] is None  # absent stays None, never 0
        assert tv["bounds"]["lower_w"] is None

        assert [row["evidence_id"] for row in payload["event_evidence"]] == ["evd-1"]
        assert payload["event_evidence"][0]["delta_w"] == 45.0
        assert payload["event_evidence"][0]["samples"][0][1] == 100.0

        assert [row["entity_id"] for row in payload["ha_events"]] == ["light.lamp"]
        assert payload["ha_events"][0]["event_id"] == ha.event_id
        assert payload["members"][0]["subject_kind"] == "device"
        assert payload["members"][0]["subject_id"] == "lamp"
        assert any(m["subject_kind"] == "reader" for m in payload["members"])
    finally:
        db.close()


def test_v3_event_unknown_or_blank_returns_none_and_omits_unresolved_refs(
    tmp_path: Path,
) -> None:
    core, db = _core(tmp_path)
    try:
        assert core.v3_event("missing") is None
        assert core.v3_event("") is None
        assert core.v3_event("   ") is None

        # A group whose evidence/HA references were never stored still renders
        # honestly: empty resolved lists, never fabricated rows.
        db.repos.evidence.put_group_revision(
            _group("grp-bare", evidence_id="evd-missing", ha_event_id="ha-missing")
        )
        payload = core.v3_event("grp-bare")
        assert payload is not None
        assert payload["records"] == []
        assert payload["event_evidence"] == []
        assert payload["ha_events"] == []
        assert payload["members"] == [
            {
                "subject_kind": "reader",
                "subject_id": "evd-missing",
                "delta_w": 45.0,
                "sigma_w": 1.5,
                "reader_id": "ct_a",
            }
        ]
    finally:
        db.close()


def test_v3_event_collects_only_resolvable_ref_kinds(tmp_path: Path) -> None:
    """Estimate refs of other kinds are ignored, not half-tracked, and duplicates
    of resolvable kinds resolve to one stored row."""
    core, db = _core(tmp_path)
    try:
        repo = db.repos.evidence
        repo.put_evidence(_evidence("evd-1"))
        repo.put_group_revision(_group("grp-1"))
        estimate = _device_estimate("lamp")
        estimate.evidence_refs.extend(
            [
                EvidenceRef(kind="sample", id="ct_a@2026-01-01T12:00:00+00:00"),
                EvidenceRef(kind="edge", id="edge-1"),
                EvidenceRef(kind="event_evidence", id="evd-1"),
            ]
        )
        repo.put_record(_record("grp-1", device_estimates=[estimate]))

        payload = core.v3_event("grp-1")
        assert payload is not None
        # The one event_evidence id appears once even though the group revision
        # and the record both reference it; the sample/edge refs are left to
        # /provenance and never surface as evidence or HA rows.
        assert [row["evidence_id"] for row in payload["event_evidence"]] == ["evd-1"]
        assert payload["ha_events"] == []
    finally:
        db.close()


def test_v3_samples_window_order_null_power_and_raw_capture_state(tmp_path: Path) -> None:
    core, db = _core(tmp_path, raw_capture_days=0)
    try:
        rows = [
            _reading("ct_a", 10.0, H0, 1),
            _reading("ct_a", None, H0 + timedelta(seconds=1), 2),
            _reading("ct_b", 30.0, H0 + timedelta(seconds=2), 3),
        ]
        assert db.repos.samples.insert_readings(rows) == 3

        payload = core.v3_samples(limit=2)
        assert payload["count"] == 2
        assert payload["limit"] == 2
        assert payload["reader_id"] is None
        assert payload["raw_capture"] == {"days": 0, "enabled": False}
        assert [row["sequence"] for row in payload["samples"]] == [2, 3]
        assert payload["samples"][0]["active_power_w"] is None

        filtered = core.v3_samples(
            "ct_a", H0, H0 + timedelta(seconds=1), 10
        )
        assert [row["sequence"] for row in filtered["samples"]] == [1, 2]
        assert filtered["reader_id"] == "ct_a"
        assert filtered["since"] == H0.isoformat()
        assert filtered["until"] == (H0 + timedelta(seconds=1)).isoformat()

        empty = core.v3_samples("unknown")
        assert empty["count"] == 0 and empty["samples"] == []
        assert core.v3_samples(limit=9999)["limit"] == 500
        assert core.v3_samples(limit=0)["limit"] == 1
    finally:
        db.close()


def test_v3_samples_reports_raw_capture_enabled(tmp_path: Path) -> None:
    core, db = _core(tmp_path, raw_capture_days=3)
    try:
        payload = core.v3_samples()
        assert payload["raw_capture"] == {"days": 3, "enabled": True}
        assert payload["samples"] == []
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# HTTP routes on a real core (and the NullFacade fallback)
# --------------------------------------------------------------------------- #


async def _with_server(core: EngineCore, fn: Any) -> Any:
    server = APIServer(core, host="127.0.0.1", port=0, api_token=TOKEN)
    await server.start()
    try:
        async with aiohttp.ClientSession(headers=HEADERS) as session:
            return await fn(session, f"http://127.0.0.1:{server.port}{API_PREFIX}")
    finally:
        await server.stop()


async def _get(session: aiohttp.ClientSession, url: str) -> tuple[int, Any]:
    async with session.get(url) as resp:
        return resp.status, await resp.json(content_type=None)


def test_http_events_and_event_detail_routes(tmp_path: Path) -> None:
    core, db = _core(tmp_path)
    try:
        repo = db.repos.evidence
        repo.put_evidence(_evidence("evd-1"))
        repo.put_group_revision(_group("grp-1", revision=1, status=EventGroupStatus.MATCHING))
        repo.put_group_revision(_group("grp-1", revision=2, status=EventGroupStatus.CONFIRMED))
        repo.put_group_revision(
            _group(
                "grp-2",
                status=EventGroupStatus.MATCHING,
                opened_at=H0 + timedelta(minutes=5),
            )
        )

        async def fn(session: aiohttp.ClientSession, base: str) -> None:
            status, body = await _get(session, f"{base}/events")
            assert status == 200
            assert [row["group_id"] for row in body] == ["grp-2", "grp-1"]

            status, body = await _get(session, f"{base}/events?status=confirmed")
            assert status == 200
            assert [row["group_id"] for row in body] == ["grp-1"]
            assert body[0]["revision"] == 2

            status, body = await _get(session, f"{base}/events?status=bogus")
            assert status == 400

            status, body = await _get(session, f"{base}/events/grp-1")
            assert status == 200
            assert body["group_id"] == "grp-1"
            assert [r["revision"] for r in body["revisions"]] == [1, 2]
            assert {row["evidence_id"] for row in body["event_evidence"]} == {"evd-1"}

            status, body = await _get(session, f"{base}/events/unknown")
            assert status == 404

        asyncio.run(_with_server(core, fn))
    finally:
        db.close()


def test_http_samples_route_validation_and_state(tmp_path: Path) -> None:
    core, db = _core(tmp_path, raw_capture_days=2)
    try:
        db.repos.samples.insert_readings(
            [
                _reading("ct_a", 10.0, H0, 1),
                _reading("ct_a", None, H0 + timedelta(seconds=1), 2),
                _reading("ct_b", 30.0, H0 + timedelta(seconds=2), 3),
            ]
        )

        async def fn(session: aiohttp.ClientSession, base: str) -> None:
            status, body = await _get(session, f"{base}/samples?limit=2")
            assert status == 200
            assert body["count"] == 2
            assert body["limit"] == 2
            assert body["raw_capture"] == {"days": 2, "enabled": True}
            assert [row["sequence"] for row in body["samples"]] == [2, 3]

            since = (H0 + timedelta(seconds=1)).isoformat().replace("+00:00", "Z")
            status, body = await _get(
                session,
                f"{base}/samples?reader_id=ct_a&since={since}&limit=9999",
            )
            assert status == 200
            assert body["limit"] == 500
            assert body["reader_id"] == "ct_a"
            assert body["since"] is not None
            assert [row["sequence"] for row in body["samples"]] == [2]

            status, body = await _get(session, f"{base}/samples?reader_id=unknown")
            assert status == 200
            assert body["samples"] == [] and body["count"] == 0

            for bad in (
                "/samples?since=not-a-time",
                "/samples?until=not-a-time",
                "/samples?limit=abc",
                f"/samples?since={H0.isoformat()}&until={(H0 - timedelta(seconds=1)).isoformat()}",
            ):
                status, body = await _get(session, f"{base}{bad}")
                assert status == 400, (bad, body)

        asyncio.run(_with_server(core, fn))
    finally:
        db.close()


def test_samples_route_falls_back_to_empty_without_a_backend() -> None:
    app = web.Application()
    app[FACADE_KEY] = NullFacade()
    request = make_mocked_request("GET", "/api/v1/samples?limit=50", app=app)
    response = asyncio.run(sample_routes.samples(request))
    assert response.status == 200
    body = json.loads(response.text)
    assert body == {
        "samples": [],
        "count": 0,
        "reader_id": None,
        "since": None,
        "until": None,
        "limit": 50,
        "raw_capture": None,
    }

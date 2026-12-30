"""dev.53 engine-events read-layer honesty fixes.

* E3: a legacy stored CONFIRMED group with HA sub-events whose every numeric
  reader delta cites a ``primed`` evidence row is presented as UNRESOLVED with
  ``primed_only_evidence`` (not cleanly confirmed/finalized).  Mixed
  primed/non-primed, HA-only and unresolvable-reference groups keep their
  stored status.  Stored rows and records are never rewritten.
* E4: ``GET /events`` list ``confirmed_basis`` agrees with
  ``GET /events/{id}`` by using the latest stored record's result; without a
  stored record the unknown ``reason`` / ``candidate_devices`` are omitted
  rather than asserting ``no_mapped_candidate``.
* E5: ``confirmed_basis`` is attached only to the newest stored record's
  result when that result itself is confirmed; earlier detected/provisional
  records keep their own revision's result untouched.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from wattmosaic_engine.config.settings import EngineConfig
from wattmosaic_engine.contracts import (
    CandidateHypothesis,
    EventEvidence,
    EventGroup,
    EventGroupStatus,
    EventInferenceRecord,
    EvidenceRef,
    HAEvent,
    JointInferenceResult,
    MatchState,
    QualityFlag,
    ReaderDelta,
    SubEvent,
    SubEventKind,
    VersionTriple,
)
from wattmosaic_engine.main import EngineCore
from wattmosaic_engine.realtime.grouping import PRIMED_ONLY_REASON
from wattmosaic_engine.storage.database import Database

T0 = datetime(2026, 12, 30, 11, 35, 0, tzinfo=UTC)
VT = VersionTriple(
    topology_version_id="topo-1883",
    mapping_version_id="map-366",
    model_set_id="mset-bb7f02d2bfbe",
)
L1 = "refoss_main_panel_l1"
L2 = "refoss_main_panel_l2"


def _core(tmp_path: Path) -> tuple[EngineCore, Database]:
    db = Database(tmp_path / "dev53-events.db")
    config = EngineConfig(database_path=str(tmp_path / "dev53-events.db"), ha_token="not-used")
    return EngineCore(config, db, clock=lambda: T0), db


def _evidence(
    eid: str,
    reader: str,
    delta: float,
    *,
    finalized: bool = True,
    flags: list[QualityFlag] | None = None,
) -> EventEvidence:
    return EventEvidence(
        evidence_id=eid,
        reader_id=reader,
        measurement_event_id=f"mev-{eid}",
        window_start=T0,
        window_end=T0 + timedelta(seconds=165),
        samples=[(T0 + timedelta(seconds=30), 100.0)],
        baseline_w=0.0,
        sigma_w=3.367,
        delta_w=delta,
        quality_flags=list(flags or []),
        topology_version_id=VT.topology_version_id,
        finalized=finalized,
    )


def _delta(reader: str, delta: float | None, eid: str | None) -> ReaderDelta:
    return ReaderDelta(
        reader_id=reader,
        delta_w=delta,
        sigma_w=3.367 if delta is not None else None,
        completeness="complete" if delta is not None else "missing",
        evidence_ref=(
            EvidenceRef(kind="event_evidence", id=eid) if eid is not None else None
        ),
    )


def _ha_event(entity: str = "light.lamp") -> HAEvent:
    return HAEvent.make(
        entity_id=entity,
        observed_at=T0,
        received_at=T0,
        from_state="off",
        to_state="on",
        linked=True,
        context_id="ctx-dev53",
    )


def _group(
    group_id: str,
    *,
    revision: int = 1,
    status: EventGroupStatus = EventGroupStatus.CONFIRMED,
    deltas: list[ReaderDelta] | None = None,
    evidence_ids: list[str] | None = None,
    ha_event_id: str | None = None,
    reasons: list[str] | None = None,
) -> EventGroup:
    sub_events = [
        SubEvent(
            sub_event_id=f"sub-evd-{eid}",
            kind=SubEventKind.READER_STEP,
            ref=EvidenceRef(kind="event_evidence", id=eid),
            observed_at=T0,
            timestamp_uncertainty_s=15.0,
        )
        for eid in (evidence_ids or [])
    ]
    if ha_event_id is not None:
        sub_events.append(
            SubEvent(
                sub_event_id="sub-ha",
                kind=SubEventKind.HA_STATE,
                ref=EvidenceRef(kind="ha_event", id=ha_event_id),
                observed_at=T0,
                timestamp_uncertainty_s=0.5,
            )
        )
    return EventGroup(
        group_id=group_id,
        revision=revision,
        status=status,
        opened_at=T0,
        closed_at=T0 + timedelta(seconds=175),
        sub_events=sub_events,
        reader_deltas=list(deltas or []),
        grouping_reasons=list(reasons or []),
        versions=VT,
    )


def _result(
    group_id: str,
    *,
    revision: int,
    status: EventGroupStatus,
    candidates: list[CandidateHypothesis] | None = None,
    matches: dict[str, MatchState] | None = None,
    computed_at: datetime | None = None,
) -> JointInferenceResult:
    return JointInferenceResult(
        result_id=f"res-{group_id}-{revision}",
        event_group_id=group_id,
        event_group_revision=revision,
        status=status,
        device_estimates=[],
        group_estimates=[],
        unknown_estimates=[],
        candidates=list(candidates or []),
        matches=dict(matches or {}),
        residual_w_by_reader={L1: 0.0},
        versions=VT,
        computed_at=computed_at or (T0 + timedelta(seconds=170 + revision)),
    )


def _record(
    group_id: str,
    *,
    revision: int,
    previous: str | None,
    result: JointInferenceResult,
    reason: str,
) -> EventInferenceRecord:
    return EventInferenceRecord(
        record_id=f"rec-{group_id}-{revision}",
        event_group_id=group_id,
        interpretation_revision=revision,
        previous_record_id=previous,
        result=result,
        reason=reason,
        created_at=T0 + timedelta(seconds=170 + revision),
    )


# --------------------------------------------------------------------------- #
# E3: legacy HA + primed numeric groups read unresolved, not cleanly confirmed
# --------------------------------------------------------------------------- #


def test_ha_plus_primed_numeric_group_reads_unresolved(tmp_path: Path) -> None:
    core, db = _core(tmp_path)
    try:
        repo = db.repos.evidence
        ha = _ha_event()
        core._persist_ha_events([ha])  # noqa: SLF001 - production persistence path
        eid = "evd-ha-primed-l1"
        repo.put_evidence(_evidence(eid, L1, 45.0, flags=[QualityFlag.PRIMED]))
        repo.put_group_revision(
            _group(
                "grp-ha-primed",
                deltas=[_delta(L1, 45.0, eid)],
                evidence_ids=[eid],
                ha_event_id=ha.event_id,
            )
        )

        detail = core.v3_event("grp-ha-primed")
        assert detail is not None
        assert detail["status"] == "unresolved"
        assert PRIMED_ONLY_REASON in detail["latest_group"]["grouping_reasons"]
        assert detail["confirmed_basis"] is None
        assert detail["confirmation_state"] is None

        listed = next(g for g in core.v3_events() if g["group_id"] == "grp-ha-primed")
        assert listed["status"] == "unresolved"
        assert PRIMED_ONLY_REASON in listed["grouping_reasons"]
        assert "confirmed_basis" not in listed
        assert "confirmation_state" not in listed
        assert core.v3_events(status="confirmed") == []

        # Read-only: the stored group keeps its CONFIRMED status and reasons.
        stored = repo.latest_group("grp-ha-primed")
        assert stored is not None
        assert stored.status == EventGroupStatus.CONFIRMED
        assert PRIMED_ONLY_REASON not in stored.grouping_reasons
    finally:
        db.close()


def test_ha_group_with_mixed_primed_and_unprimed_numeric_deltas_stays_confirmed(
    tmp_path: Path,
) -> None:
    core, db = _core(tmp_path)
    try:
        repo = db.repos.evidence
        ha = _ha_event()
        core._persist_ha_events([ha])  # noqa: SLF001
        e1 = "evd-mixed-primed"
        e2 = "evd-mixed-unprimed"
        repo.put_evidence(_evidence(e1, L1, 131.469, flags=[QualityFlag.PRIMED]))
        repo.put_evidence(_evidence(e2, L2, 44.633))
        repo.put_group_revision(
            _group(
                "grp-ha-mixed",
                deltas=[_delta(L1, 131.469, e1), _delta(L2, 44.633, e2)],
                evidence_ids=[e1, e2],
                ha_event_id=ha.event_id,
            )
        )

        detail = core.v3_event("grp-ha-mixed")
        assert detail is not None
        assert detail["status"] == "confirmed"
        assert PRIMED_ONLY_REASON not in detail["latest_group"]["grouping_reasons"]
        assert detail["confirmation_state"] == "confirmed"
        basis = detail["confirmed_basis"]
        assert basis is not None and basis["finalized"] is True
        assert {r["reader_id"]: r["finalized"] for r in basis["readers"]} == {
            L1: True,
            L2: True,
        }
        listed = next(g for g in core.v3_events() if g["group_id"] == "grp-ha-mixed")
        assert listed["status"] == "confirmed"
        assert listed["confirmation_state"] == "confirmed"
        assert listed["confirmed_basis"] == basis
    finally:
        db.close()


def test_ha_group_with_unprimed_numeric_delta_stays_confirmed(tmp_path: Path) -> None:
    core, db = _core(tmp_path)
    try:
        repo = db.repos.evidence
        ha = _ha_event()
        core._persist_ha_events([ha])  # noqa: SLF001
        eid = "evd-final-l1"
        repo.put_evidence(_evidence(eid, L1, 45.0))
        repo.put_group_revision(
            _group(
                "grp-ha-final",
                deltas=[_delta(L1, 45.0, eid)],
                evidence_ids=[eid],
                ha_event_id=ha.event_id,
            )
        )
        detail = core.v3_event("grp-ha-final")
        assert detail is not None
        assert detail["status"] == "confirmed"
        assert PRIMED_ONLY_REASON not in detail["latest_group"]["grouping_reasons"]
        assert detail["confirmation_state"] == "confirmed"
        assert detail["confirmed_basis"]["finalized"] is True
    finally:
        db.close()


def test_ha_group_with_missing_numeric_evidence_ref_stays_confirmed(tmp_path: Path) -> None:
    core, db = _core(tmp_path)
    try:
        repo = db.repos.evidence
        ha = _ha_event()
        core._persist_ha_events([ha])  # noqa: SLF001
        repo.put_group_revision(
            _group(
                "grp-ha-no-ref",
                deltas=[_delta(L1, 45.0, None)],
                ha_event_id=ha.event_id,
            )
        )
        detail = core.v3_event("grp-ha-no-ref")
        assert detail is not None
        assert detail["status"] == "confirmed"
        assert PRIMED_ONLY_REASON not in detail["latest_group"]["grouping_reasons"]
    finally:
        db.close()


def test_ha_only_group_without_numeric_delta_is_unaffected(tmp_path: Path) -> None:
    core, db = _core(tmp_path)
    try:
        repo = db.repos.evidence
        ha = _ha_event()
        core._persist_ha_events([ha])  # noqa: SLF001
        repo.put_group_revision(
            _group(
                "grp-ha-only",
                deltas=[_delta(L1, None, None)],
                ha_event_id=ha.event_id,
            )
        )
        detail = core.v3_event("grp-ha-only")
        assert detail is not None
        assert detail["status"] == "confirmed"
        assert PRIMED_ONLY_REASON not in detail["latest_group"]["grouping_reasons"]
        assert detail["confirmed_basis"] is not None
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# E4: list confirmed_basis agrees with detail (latest stored result)
# --------------------------------------------------------------------------- #


def _ambiguous_result(group_id: str, *, revision: int, status: EventGroupStatus) -> JointInferenceResult:
    candidate = CandidateHypothesis(
        candidate_id=f"cand-{group_id}-1",
        subject_kind="device",
        subject_id="dev_auto_lamp",
        sources=["ha_state"],
        evidence_terms={"A": 1.0},
    )
    return _result(
        group_id,
        revision=revision,
        status=status,
        candidates=[candidate],
        matches={candidate.candidate_id: MatchState.AMBIGUOUS},
    )


def test_events_list_basis_matches_detail_from_latest_stored_record(tmp_path: Path) -> None:
    core, db = _core(tmp_path)
    try:
        repo = db.repos.evidence
        eid = "evd-list-detail"
        repo.put_evidence(_evidence(eid, L1, 45.0))
        repo.put_group_revision(
            _group(
                "grp-list-detail",
                revision=2,
                deltas=[_delta(L1, 45.0, eid)],
                evidence_ids=[eid],
            )
        )
        first = _record(
            "grp-list-detail",
            revision=1,
            previous=None,
            result=_result("grp-list-detail", revision=1, status=EventGroupStatus.PROVISIONAL),
            reason="initial",
        )
        second = _record(
            "grp-list-detail",
            revision=2,
            previous=first.record_id,
            result=_ambiguous_result(
                "grp-list-detail", revision=2, status=EventGroupStatus.CONFIRMED
            ),
            reason="window_closed",
        )
        repo.put_record(first)
        repo.put_record(second)

        detail = core.v3_event("grp-list-detail")
        listed = next(g for g in core.v3_events() if g["group_id"] == "grp-list-detail")
        assert detail is not None
        detail_basis = detail["confirmed_basis"]
        list_basis = listed["confirmed_basis"]
        assert detail_basis["reason"] == "ambiguous_candidate"
        assert [c["subject_id"] for c in detail_basis["candidate_devices"]] == ["dev_auto_lamp"]
        assert detail_basis["candidate_devices"][0]["match"] == "ambiguous"
        assert list_basis == detail_basis
        assert list_basis["reason"] == "ambiguous_candidate"
        assert [c["subject_id"] for c in list_basis["candidate_devices"]] == ["dev_auto_lamp"]
    finally:
        db.close()


def test_events_basis_omits_unknown_reason_and_candidates_without_record(tmp_path: Path) -> None:
    core, db = _core(tmp_path)
    try:
        repo = db.repos.evidence
        eid = "evd-no-record"
        repo.put_evidence(_evidence(eid, L1, 45.0))
        repo.put_group_revision(
            _group(
                "grp-no-record",
                deltas=[_delta(L1, 45.0, eid)],
                evidence_ids=[eid],
            )
        )
        detail = core.v3_event("grp-no-record")
        listed = next(g for g in core.v3_events() if g["group_id"] == "grp-no-record")
        assert detail is not None
        for basis in (detail["confirmed_basis"], listed["confirmed_basis"]):
            assert basis is not None
            assert "reason" not in basis
            assert "candidate_devices" not in basis
            assert basis["step_w"] == 45.0
            assert basis["finalized"] is True
        assert listed["confirmed_basis"] == detail["confirmed_basis"]
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# E5: confirmed_basis on the newest confirmed record only
# --------------------------------------------------------------------------- #


def test_confirmed_basis_only_on_latest_confirmed_record(tmp_path: Path) -> None:
    core, db = _core(tmp_path)
    try:
        repo = db.repos.evidence
        eid = "evd-history"
        repo.put_evidence(_evidence(eid, L1, 45.0))
        repo.put_group_revision(
            _group(
                "grp-history",
                revision=3,
                deltas=[_delta(L1, 45.0, eid)],
                evidence_ids=[eid],
            )
        )
        first = _record(
            "grp-history",
            revision=1,
            previous=None,
            result=_result("grp-history", revision=1, status=EventGroupStatus.DETECTED),
            reason="initial",
        )
        second = _record(
            "grp-history",
            revision=2,
            previous=first.record_id,
            result=_result("grp-history", revision=2, status=EventGroupStatus.PROVISIONAL),
            reason="late_data",
        )
        third = _record(
            "grp-history",
            revision=3,
            previous=second.record_id,
            result=_result("grp-history", revision=3, status=EventGroupStatus.CONFIRMED),
            reason="window_closed",
        )
        repo.put_record(first)
        repo.put_record(second)
        repo.put_record(third)

        detail = core.v3_event("grp-history")
        assert detail is not None
        assert [r["interpretation_revision"] for r in detail["records"]] == [1, 2, 3]
        assert "confirmed_basis" not in detail["records"][0]["result"]
        assert "confirmed_basis" not in detail["records"][1]["result"]
        assert detail["records"][2]["result"]["confirmed_basis"] == detail["confirmed_basis"]
        assert detail["confirmed_basis"]["reason"] == "no_mapped_candidate"
    finally:
        db.close()


def test_confirmed_basis_not_stamped_on_latest_non_confirmed_record(tmp_path: Path) -> None:
    core, db = _core(tmp_path)
    try:
        repo = db.repos.evidence
        eid = "evd-nonconf-record"
        repo.put_evidence(_evidence(eid, L1, 45.0))
        repo.put_group_revision(
            _group(
                "grp-nonconf-record",
                revision=1,
                deltas=[_delta(L1, 45.0, eid)],
                evidence_ids=[eid],
            )
        )
        record = _record(
            "grp-nonconf-record",
            revision=1,
            previous=None,
            result=_result(
                "grp-nonconf-record", revision=1, status=EventGroupStatus.PROVISIONAL
            ),
            reason="initial",
        )
        repo.put_record(record)

        detail = core.v3_event("grp-nonconf-record")
        assert detail is not None
        assert detail["status"] == "confirmed"
        assert detail["confirmed_basis"] is not None
        assert "confirmed_basis" not in detail["records"][-1]["result"]
    finally:
        db.close()

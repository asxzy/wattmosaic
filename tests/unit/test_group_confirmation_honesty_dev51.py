"""Dev.51 F5/F1: primed-only groups are never CONFIRMED, and a confirmed group
states what it is confirmed on.

F5 live shape (``grp-8e704d2b5479e104``): one reader-only group, 0 HA events,
single l2 step +137.076 with the journal's quality flags ``["primed"]`` and an
unfinalized evidence row; it closed CONFIRMED rev 1.  A primed reading seeds
state after a restart and is not proof of a real load change, so the group must
not confirm and a stored legacy CONFIRMED row of that shape reads UNRESOLVED.

F1 live shape (``grp-deee9e05c5e0b5c9``): CONFIRMED rev 3 with l1 +131.469
(sigma 18.05, finalized) and l2 +44.633 (sigma 23.466, finalized), no HA
subject links, empty device/group estimates and only ``unknown_scope``
candidates.  The engine must not invent watts; the detail/result carries an
additive ``confirmed_basis`` naming the stepped readers with their finalized
deltas, candidate devices considered (none) and the reason
``no_mapped_candidate``.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from wattmosaic_engine.config.settings import EngineConfig
from wattmosaic_engine.contracts import (
    Bounds,
    CandidateHypothesis,
    ConfidenceVectorV3,
    DeviceEstimate,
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
    MatchState,
    MeasurementEvent,
    QualityFlag,
    ReaderDelta,
    StepClass,
    SubEvent,
    SubEventKind,
    UnknownEstimate,
    VersionTriple,
)
from wattmosaic_engine.main import EngineCore
from wattmosaic_engine.realtime.grouping import (
    DEFAULT_QUIET_S,
    PRIMED_ONLY_REASON,
    GroupConfig,
    GroupingEngine,
)
from wattmosaic_engine.realtime.step_journal import StepEntry, StepJournal
from wattmosaic_engine.storage.database import Database
from wattmosaic_engine.storage.repositories.evidence import EvidenceRepository

T0 = datetime(2026, 12, 30, 6, 22, 51, tzinfo=UTC)
VT = VersionTriple(
    topology_version_id="topo-1882",
    mapping_version_id="map-366",
    model_set_id="mset-bb7f02d2bfbe",
)
L1 = "refoss_main_panel_l1"
L2 = "refoss_main_panel_l2"


def _core(tmp_path: Path) -> tuple[EngineCore, Database]:
    db = Database(tmp_path / "dev51-honesty.db")
    config = EngineConfig(database_path=str(tmp_path / "dev51-honesty.db"), ha_token="not-used")
    return EngineCore(config, db, clock=lambda: T0), db


def _repo(tmp_path: Path) -> EvidenceRepository:
    return EvidenceRepository(Database(tmp_path / "grouping.db"))


def _step(*, primed: bool = True) -> MeasurementEvent:
    return MeasurementEvent(
        event_id="mev-c5c3be1bc93e1577",
        reader_id=L2,
        delta_w=137.076,
        sigma_w=23.465888026355145,
        z_score=8.0,
        step_class=StepClass.SUSTAINED,
        onset_lo=T0,
        onset_hi=T0 + timedelta(seconds=15),
        pre_level_w=1893.9,
        post_level_w=2030.9,
        quality_score=0.9,
        detected_at=T0 + timedelta(seconds=70),
    )


def _engine(repo: EvidenceRepository) -> GroupingEngine:
    journal = StepJournal(max_age_s=3600.0)
    matcher = None
    from wattmosaic_engine.realtime.step_matching import StepMatcher
    from wattmosaic_engine.synchronization.aligner import (
        CADENCE_SOURCE_OBSERVED,
        ResolvedCadence,
    )

    matcher = StepMatcher(
        journal,
        cadence=lambda reader: ResolvedCadence(15.9, CADENCE_SOURCE_OBSERVED, 5),
        confirm_s=20.0,
        confirm_samples=2,
        default_cadence_s=15.9,
    )
    return GroupingEngine(
        versions=VT,
        repository=repo,
        step_matcher=matcher,
        config=GroupConfig(),
    )


def test_primed_only_reader_step_is_not_confirmed(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    engine = _engine(repo)
    step = _step(primed=True)
    journal = engine.step_matcher.journal
    journal.append(
        StepEntry(
            reader_id=L2,
            onset_lo=step.onset_lo,
            onset_hi=step.onset_hi,
            delta_w=step.delta_w,
            sigma_w=step.sigma_w,
            evidence_id="evd-primed-only",
            event_id=step.event_id,
            quality_flags=(QualityFlag.PRIMED,),
            event=step,
        )
    )
    group = engine.on_reader_step(step, now=T0 + timedelta(seconds=70), evidence_id="evd-primed-only")
    assert not group.sub_events or all(
        s.ref.kind != "ha_event" for s in group.sub_events
    )
    changed = engine.tick(T0 + timedelta(seconds=70 + DEFAULT_QUIET_S + 1))
    live = engine.current(group.group_id)
    assert live is not None
    assert live.status != EventGroupStatus.CONFIRMED
    assert live.status == EventGroupStatus.UNRESOLVED
    assert PRIMED_ONLY_REASON in live.grouping_reasons
    assert changed and all(g.status != EventGroupStatus.CONFIRMED for g in changed)
    stored = repo.latest_group(group.group_id)
    assert stored is not None and stored.status == EventGroupStatus.UNRESOLVED


def test_unprimed_reader_only_group_still_confirms(tmp_path: Path) -> None:
    """Guard is narrow: a normal unflagged reader-only step still confirms."""
    repo = _repo(tmp_path)
    engine = _engine(repo)
    step = _step(primed=False)
    engine.step_matcher.journal.append(
        StepEntry(
            reader_id=L2,
            onset_lo=step.onset_lo,
            onset_hi=step.onset_hi,
            delta_w=step.delta_w,
            sigma_w=step.sigma_w,
            evidence_id="evd-unflagged",
            event_id=step.event_id,
            quality_flags=(),
            event=step,
        )
    )
    group = engine.on_reader_step(step, now=T0 + timedelta(seconds=70), evidence_id="evd-unflagged")
    engine.tick(T0 + timedelta(seconds=70 + DEFAULT_QUIET_S + 1))
    live = engine.current(group.group_id)
    assert live is not None
    assert live.status == EventGroupStatus.CONFIRMED


def _evidence(
    eid: str,
    reader: str,
    delta: float,
    *,
    sigma: float = 23.465888026355145,
    finalized: bool = True,
    flags: list[QualityFlag] | None = None,
) -> EventEvidence:
    return EventEvidence(
        evidence_id=eid,
        reader_id=reader,
        measurement_event_id=f"mev-{eid}",
        window_start=T0,
        window_end=T0 + timedelta(seconds=190),
        samples=[(T0 + timedelta(seconds=30), 2000.0 + delta)],
        baseline_w=2000.0,
        sigma_w=sigma,
        delta_w=delta,
        quality_flags=list(flags or []),
        topology_version_id=VT.topology_version_id,
        finalized=finalized,
    )


def _reader_group(
    group_id: str,
    *,
    reader: str,
    delta: float,
    evidence_id: str,
    status: EventGroupStatus = EventGroupStatus.CONFIRMED,
    flags: list[QualityFlag] | None = None,
) -> EventGroup:
    return EventGroup(
        group_id=group_id,
        revision=1,
        status=status,
        opened_at=T0,
        closed_at=T0 + timedelta(seconds=190),
        sub_events=[
            SubEvent(
                sub_event_id=f"sub-evd-{evidence_id}",
                kind=SubEventKind.READER_STEP,
                ref=EvidenceRef(kind="event_evidence", id=evidence_id),
                observed_at=T0,
                timestamp_uncertainty_s=15.6,
            )
        ],
        reader_deltas=[
            ReaderDelta(
                reader_id=reader,
                delta_w=delta,
                sigma_w=23.465,
                completeness="complete",
                evidence_ref=EvidenceRef(kind="event_evidence", id=evidence_id),
            )
        ],
        grouping_reasons=[],
        versions=VT,
    )


def test_legacy_confirmed_primed_only_row_reads_unresolved(tmp_path: Path) -> None:
    core, db = _core(tmp_path)
    try:
        repo = db.repos.evidence
        eid = "evd-mev-c5c3be1bc93e1577-20261230T062251873980Z"
        repo.put_evidence(_evidence(eid, L2, 137.076, finalized=False, flags=[QualityFlag.PRIMED]))
        repo.put_group_revision(
            _reader_group(
                "grp-8e704d2b5479e104",
                reader=L2,
                delta=137.076,
                evidence_id=eid,
                flags=[QualityFlag.PRIMED],
            )
        )
        detail = core.v3_event("grp-8e704d2b5479e104")
        assert detail is not None
        assert detail["status"] == "unresolved"
        assert detail["latest_group"]["status"] == "unresolved"
        assert PRIMED_ONLY_REASON in detail["latest_group"]["grouping_reasons"]
        listed = next(g for g in core.v3_events() if g["group_id"] == "grp-8e704d2b5479e104")
        assert listed["status"] == "unresolved"
        assert core.v3_events(status="confirmed") == []
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# F1: confirmed group states its basis
# --------------------------------------------------------------------------- #


def _confirmed_result(group_id: str) -> JointInferenceResult:
    return JointInferenceResult(
        result_id="res-grp-deee-confirmed",
        event_group_id=group_id,
        event_group_revision=3,
        status=EventGroupStatus.CONFIRMED,
        device_estimates=[],
        group_estimates=[],
        unknown_estimates=[
            UnknownEstimate(scope_reader_id=L1, delta_w=131.20182040876443),
            UnknownEstimate(scope_reader_id=L2, delta_w=44.4799201583387),
        ],
        candidates=[
            CandidateHypothesis(
                candidate_id=f"cand::{group_id}:unknown_scope::{reader}",
                subject_kind="unknown_scope",
                subject_id=reader,
                sources=["unknown_scope"],
            )
            for reader in (L1, L2)
        ],
        matches={
            f"cand::{group_id}:unknown_scope::{L1}": MatchState.AMBIGUOUS,
            f"cand::{group_id}:unknown_scope::{L2}": MatchState.AMBIGUOUS,
        },
        residual_w_by_reader={L1: 0.267, L2: 0.153},
        versions=VT,
        computed_at=T0 + timedelta(seconds=170),
    )


def test_confirmed_group_with_no_estimate_states_its_basis(tmp_path: Path) -> None:
    core, db = _core(tmp_path)
    try:
        repo = db.repos.evidence
        group_id = "grp-deee9e05c5e0b5c9"
        e1 = "evd-mev-60895fde3a6ad78b-20261230T062834598966Z"
        e2 = "evd-mev-1d587def7c849f53-20261230T062834599890Z"
        repo.put_evidence(_evidence(e1, L1, 131.469, sigma=18.050602454387544))
        repo.put_evidence(_evidence(e2, L2, 44.633, sigma=23.465888026355145))
        repo.put_group_revision(
            EventGroup(
                group_id=group_id,
                revision=3,
                status=EventGroupStatus.CONFIRMED,
                opened_at=T0,
                closed_at=T0 + timedelta(seconds=170),
                sub_events=[
                    SubEvent(
                        sub_event_id="sub-evd-l1",
                        kind=SubEventKind.READER_STEP,
                        ref=EvidenceRef(kind="event_evidence", id=e1),
                        observed_at=T0,
                        timestamp_uncertainty_s=16.3,
                    ),
                    SubEvent(
                        sub_event_id="sub-evd-l2",
                        kind=SubEventKind.READER_STEP,
                        ref=EvidenceRef(kind="event_evidence", id=e2),
                        observed_at=T0,
                        timestamp_uncertainty_s=16.3,
                    ),
                ],
                reader_deltas=[
                    ReaderDelta(
                        reader_id=L1,
                        delta_w=131.469,
                        sigma_w=18.050602454387544,
                        completeness="complete",
                        evidence_ref=EvidenceRef(kind="event_evidence", id=e1),
                    ),
                    ReaderDelta(
                        reader_id=L2,
                        delta_w=44.633,
                        sigma_w=23.465888026355145,
                        completeness="complete",
                        evidence_ref=EvidenceRef(kind="event_evidence", id=e2),
                    ),
                ],
                grouping_reasons=["cadence_lag"],
                versions=VT,
            )
        )
        result = _confirmed_result(group_id)
        repo.put_record(
            EventInferenceRecord(
                record_id="rec-deee-3",
                event_group_id=group_id,
                interpretation_revision=1,
                previous_record_id=None,
                result=result,
                reason="window_closed",
                created_at=T0 + timedelta(seconds=170),
            )
        )

        detail = core.v3_event(group_id)
        assert detail is not None
        basis = detail["confirmed_basis"]
        assert basis["reason"] == "no_mapped_candidate"
        assert basis["step_w"] == pytest.approx(131.469 + 44.633)
        assert basis["candidate_devices"] == []
        assert [
            (r["reader_id"], r["delta_w"], r["finalized"], r["evidence_ref"]["id"])
            for r in basis["readers"]
        ] == [
            (L1, pytest.approx(131.469), True, e1),
            (L2, pytest.approx(44.633), True, e2),
        ]
        # The record result carries the same additive summary, read-only.
        rec = detail["records"][-1]["result"]
        assert rec["confirmed_basis"] == basis
        # No watts invented: estimates stay empty.
        assert rec["device_estimates"] == []
        assert rec["group_estimates"] == []
    finally:
        db.close()

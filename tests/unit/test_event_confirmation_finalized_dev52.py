"""dev.52 engine honesty fixes: primed-only never persisted CONFIRMED, a group
confirms only on finalized numeric evidence, every evidence row's window_end is
clamped to its closed group's closed_at, and the read layer states confirmed
groups with unfinalized basis honestly.

Live dev.51 shapes:
* ``grp-08e31bea4c954818`` / ``grp-aa5f15a57abfe071``: primed-only reader
  groups stored with ``[provisional, confirmed]`` records because the journal
  was empty after a restart and ``_step_primed`` returned False.
* ``grp-c16119c57b9867c4``: CONFIRMED with only unfinalized basis evidence and
  ``window_end`` past ``closed_at``.
* ``grp-54fb9c7fbeb3cf4f``: still-open PROVISIONAL group whose evidence was
  finalized early by ``window_collector.tick``.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from wattmosaic_engine.config.settings import EngineConfig
from wattmosaic_engine.contracts import (
    EventEvidence,
    EventGroup,
    EventGroupStatus,
    EvidenceRef,
    MeasurementEvent,
    QualityFlag,
    ReaderDelta,
    ReaderMeasurement,
    StepClass,
    SubEvent,
    SubEventKind,
    VersionTriple,
)
from wattmosaic_engine.main import EngineCore
from wattmosaic_engine.realtime.grouping import (
    DEFAULT_QUIET_S,
    EVIDENCE_NOT_FINALIZED_REASON,
    PRIMED_ONLY_REASON,
    GroupConfig,
    GroupingEngine,
)
from wattmosaic_engine.realtime.step_journal import StepJournal
from wattmosaic_engine.realtime.step_matching import StepMatcher
from wattmosaic_engine.storage.database import Database
from wattmosaic_engine.storage.repositories.evidence import EvidenceRepository
from wattmosaic_engine.synchronization.aligner import (
    CADENCE_SOURCE_OBSERVED,
    ResolvedCadence,
)

T0 = datetime(2026, 12, 30, 9, 27, 19, tzinfo=UTC)
VT = VersionTriple(
    topology_version_id="topo-1883",
    mapping_version_id="map-366",
    model_set_id="mset-bb7f02d2bfbe",
)
L1 = "refoss_main_panel_l1"
L2 = "refoss_main_panel_l2"
BIDET = "refoss_sub_panel_ensuite_bidet"


def _core(tmp_path: Path) -> tuple[EngineCore, Database]:
    db = Database(tmp_path / "dev52.db")
    config = EngineConfig(database_path=str(tmp_path / "dev52.db"), ha_token="not-used")
    return EngineCore(config, db, clock=lambda: T0), db


def _repo(tmp_path: Path) -> EvidenceRepository:
    return EvidenceRepository(Database(tmp_path / "dev52-grouping.db"))


def _matcher() -> StepMatcher:
    return StepMatcher(
        StepJournal(max_age_s=3600.0),
        cadence=lambda reader: ResolvedCadence(15.9, CADENCE_SOURCE_OBSERVED, 5),
        confirm_s=20.0,
        confirm_samples=2,
        default_cadence_s=15.9,
    )


def _step(
    reader: str = BIDET,
    *,
    delta: float = 231.426,
    at: datetime = T0,
    event_id: str = "mev-e45c34771d70997f",
) -> MeasurementEvent:
    return MeasurementEvent(
        event_id=event_id,
        reader_id=reader,
        delta_w=delta,
        sigma_w=3.367,
        z_score=8.0,
        step_class=StepClass.SUSTAINED,
        onset_lo=at,
        onset_hi=at + timedelta(seconds=15),
        pre_level_w=0.0,
        post_level_w=delta,
        quality_score=0.9,
        detected_at=at + timedelta(seconds=70),
    )


def _evidence(
    eid: str,
    reader: str,
    delta: float,
    *,
    finalized: bool = False,
    flags: list[QualityFlag] | None = None,
    window_start: datetime = T0,
    window_end: datetime | None = None,
    sigma: float = 3.367,
) -> EventEvidence:
    return EventEvidence(
        evidence_id=eid,
        reader_id=reader,
        measurement_event_id=f"mev-{eid}",
        window_start=window_start,
        window_end=window_end or (window_start + timedelta(seconds=165)),
        samples=[(window_start + timedelta(seconds=30), 100.0)],
        baseline_w=0.0,
        sigma_w=sigma,
        delta_w=delta,
        quality_flags=list(flags or []),
        topology_version_id=VT.topology_version_id,
        finalized=finalized,
    )


def _group(
    group_id: str,
    *,
    revision: int = 1,
    status: EventGroupStatus = EventGroupStatus.CONFIRMED,
    deltas: list[ReaderDelta] | None = None,
    evidence_ids: list[str] | None = None,
    closed_at: datetime | None = None,
    reasons: list[str] | None = None,
) -> EventGroup:
    eids = evidence_ids or []
    return EventGroup(
        group_id=group_id,
        revision=revision,
        status=status,
        opened_at=T0,
        closed_at=closed_at or (T0 + timedelta(seconds=175)),
        sub_events=[
            SubEvent(
                sub_event_id=f"sub-evd-{eid}",
                kind=SubEventKind.READER_STEP,
                ref=EvidenceRef(kind="event_evidence", id=eid),
                observed_at=T0,
                timestamp_uncertainty_s=15.0,
            )
            for eid in eids
        ],
        reader_deltas=list(deltas or []),
        grouping_reasons=list(reasons or []),
        versions=VT,
    )


def _delta(reader: str, delta: float, eid: str) -> ReaderDelta:
    return ReaderDelta(
        reader_id=reader,
        delta_w=delta,
        sigma_w=3.367,
        completeness="complete",
        evidence_ref=EvidenceRef(kind="event_evidence", id=eid),
    )


# --------------------------------------------------------------------------- #
# F1: primed-only group with no journal entry (restart shape) never confirms
# --------------------------------------------------------------------------- #


def test_primed_step_without_journal_entry_does_not_persist_confirmed(
    tmp_path: Path,
) -> None:
    """The journal is empty after a restart; the primed flag is on the
    evidence row.  A reader-only primed group must not close CONFIRMED."""
    repo = _repo(tmp_path)
    engine = GroupingEngine(
        versions=VT,
        repository=repo,
        step_matcher=_matcher(),  # fresh journal: find_entry -> None
        config=GroupConfig(),
    )
    eid = "evd-mev-e45c34771d70997f-20261230T092651036597Z"
    repo.put_evidence(
        _evidence(eid, BIDET, 231.426, finalized=False, flags=[QualityFlag.PRIMED])
    )
    step = _step(BIDET, at=T0, event_id="mev-e45c34771d70997f")
    group = engine.on_reader_step(step, now=T0 + timedelta(seconds=70), evidence_id=eid)
    changed = engine.tick(T0 + timedelta(seconds=70 + DEFAULT_QUIET_S + 5))
    live = engine.current(group.group_id)
    assert live is not None
    assert live.status == EventGroupStatus.UNRESOLVED
    assert PRIMED_ONLY_REASON in live.grouping_reasons
    assert changed and all(g.status != EventGroupStatus.CONFIRMED for g in changed)
    stored = repo.latest_group(group.group_id)
    assert stored is not None and stored.status == EventGroupStatus.UNRESOLVED


# --------------------------------------------------------------------------- #
# F2: confirmation requires finalized numeric evidence; promotes when finalized
# --------------------------------------------------------------------------- #


def test_unfinalized_numeric_evidence_stays_provisional_then_promotes(
    tmp_path: Path,
) -> None:
    repo = _repo(tmp_path)
    engine = GroupingEngine(
        versions=VT,
        repository=repo,
        step_matcher=_matcher(),
        config=GroupConfig(),
    )
    eid = "evd-mev-b3ab4ab2a9968049"
    repo.put_evidence(_evidence(eid, L2, 97.105, finalized=False))
    step = _step(L2, delta=97.105, at=T0, event_id="mev-b3ab4ab2a9968049")
    group = engine.on_reader_step(step, now=T0 + timedelta(seconds=60), evidence_id=eid)
    # Quiet enough to close, but the cited evidence is not finalized.
    changed = engine.tick(T0 + timedelta(seconds=60 + DEFAULT_QUIET_S + 5))
    live = engine.current(group.group_id)
    assert live is not None
    assert live.status in (EventGroupStatus.PROVISIONAL, EventGroupStatus.MATCHING)
    assert live.status != EventGroupStatus.CONFIRMED
    assert EVIDENCE_NOT_FINALIZED_REASON in live.grouping_reasons
    assert changed == []
    stored = repo.latest_group(group.group_id)
    assert stored is not None and stored.status != EventGroupStatus.CONFIRMED

    # Finalize the evidence row; the next tick promotes the group.
    row = repo.evidence(eid)
    assert row is not None
    repo.finalize_evidence(row.model_copy(update={"finalized": True}))
    changed = engine.tick(T0 + timedelta(seconds=60 + DEFAULT_QUIET_S + 10))
    live = engine.current(group.group_id)
    assert live is not None
    assert live.status == EventGroupStatus.CONFIRMED
    assert [g.status for g in changed] == [EventGroupStatus.CONFIRMED]
    stored = repo.latest_group(group.group_id)
    assert stored is not None and stored.status == EventGroupStatus.CONFIRMED


# --------------------------------------------------------------------------- #
# ben F5: open provisional group's evidence is not finalized early
# --------------------------------------------------------------------------- #


def test_open_provisional_group_evidence_not_finalized_by_tick_groups(
    tmp_path: Path,
) -> None:
    core, db = _core(tmp_path)
    core._wire_v3_services()  # noqa: SLF001 - production start path
    try:
        reader = L2
        # A window opens at T0 (window close_at = T0 + 120 s).
        for i, at in enumerate((T0 - timedelta(seconds=30), T0 - timedelta(seconds=1))):
            core.reader_state.add(
                ReaderMeasurement(
                    reader_id=reader,
                    observed_at=at,
                    received_at=at,
                    active_power_w=100.0,
                    phase="l1",
                    measurement_type="instantaneous",
                    measurement_window_ms=None,
                    calibration_version="cal-1",
                    measurement_basis="instantaneous",
                    quality_flags=[],
                    sequence=i,
                )
            )
        step = _step(reader, delta=97.105, at=T0, event_id="mev-open-provisional")
        window = core.window_collector.on_detected(step, at=T0)
        assert window is not None
        eid = window.evidence.evidence_id
        core.reader_state.add(
            ReaderMeasurement(
                reader_id=reader,
                observed_at=T0 + timedelta(seconds=30),
                received_at=T0 + timedelta(seconds=30),
                active_power_w=197.105,
                phase="l1",
                measurement_type="instantaneous",
                measurement_window_ms=None,
                calibration_version="cal-1",
                measurement_basis="instantaneous",
                quality_flags=[],
                sequence=2,
            )
        )
        evidence = core.window_collector.on_sample(reader, T0 + timedelta(seconds=30), 197.105)
        assert evidence is not None
        assert core.grouping_engine is not None
        # Group formed at T0 + 80 s: quiet until T0 + 140 s.
        group = core.grouping_engine.on_reader_step(
            step, now=T0 + timedelta(seconds=80), evidence_id=eid
        )
        core.grouping_engine.on_provisional(evidence)
        # T0 + 121 s: past the window's close_at, but the group is still open.
        core.tick_groups(T0 + timedelta(seconds=121))
        row = db.repos.evidence.evidence(eid)
        assert row is not None and row.finalized is False
        live = core.grouping_engine.current(group.group_id)
        assert live is not None and live.status == EventGroupStatus.PROVISIONAL

        # T0 + 150 s: group quiet and closes CONFIRMED; evidence is finalized
        # at (or before) the group's closed_at.
        core.tick_groups(T0 + timedelta(seconds=150))
        live = core.grouping_engine.current(group.group_id)
        assert live is not None and live.status == EventGroupStatus.CONFIRMED
        row = db.repos.evidence.evidence(eid)
        assert row is not None and row.finalized is True
        assert live.closed_at is not None
        assert row.window_end <= live.closed_at
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# F3: window_end clamp on every write path + read serialization
# --------------------------------------------------------------------------- #


def test_unfinalized_evidence_upsert_clamps_window_end_to_closed_group(
    tmp_path: Path,
) -> None:
    repo = _repo(tmp_path)
    eid = "evd-mev-e45c34771d70997f-20261230T092651036597Z"
    closed_at = T0 + timedelta(seconds=121)
    # The group closes first (stored closed revision), then a late unfinalized
    # revise writes the onset-derived window_end past closed_at.
    repo.put_group_revision(
        _group(
            "grp-08e31bea4c954818",
            status=EventGroupStatus.UNRESOLVED,
            deltas=[_delta(BIDET, 231.426, eid)],
            evidence_ids=[eid],
            closed_at=closed_at,
            reasons=[PRIMED_ONLY_REASON],
        )
    )
    repo.upsert_evidence(
        _evidence(
            eid,
            BIDET,
            231.426,
            finalized=False,
            flags=[QualityFlag.PRIMED],
            window_end=T0 + timedelta(seconds=165),
        )
    )
    stored = repo.evidence(eid)
    assert stored is not None
    assert stored.finalized is False
    assert stored.window_end <= closed_at


def test_legacy_window_end_past_closed_at_is_clamped_and_flagged_on_read(
    tmp_path: Path,
) -> None:
    core, db = _core(tmp_path)
    try:
        repo = db.repos.evidence
        eid = "evd-mev-83e58e8e376594c3-20261230T091834593937Z"
        closed_at = T0 + timedelta(seconds=175)
        repo.put_evidence(
            _evidence(
                eid,
                "refoss_sub_panel_upper_floor_hrv",
                -3.736,
                finalized=False,
                window_end=closed_at + timedelta(seconds=50),
            )
        )
        repo.put_group_revision(
            _group(
                "grp-c16119c57b9867c4",
                deltas=[_delta("refoss_sub_panel_upper_floor_hrv", -3.736, eid)],
                evidence_ids=[eid],
                closed_at=closed_at,
            )
        )
        detail = core.v3_event("grp-c16119c57b9867c4")
        assert detail is not None
        row = detail["event_evidence"][0]
        assert datetime.fromisoformat(row["window_end"].replace("Z", "+00:00")) == closed_at
        assert row["window_end_clamped"] is True
        assert detail["window_end_clamped"] is True
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# Read-layer honesty: confirmed + unfinalized basis / primed finalized rows
# --------------------------------------------------------------------------- #


def test_confirmed_group_with_unfinalized_basis_reads_honest_state(
    tmp_path: Path,
) -> None:
    core, db = _core(tmp_path)
    try:
        repo = db.repos.evidence
        eid = "evd-mev-c16119c57b9867c4"
        repo.put_evidence(_evidence(eid, L2, -96.458, finalized=False))
        repo.put_group_revision(
            _group(
                "grp-d1592cd3086e1422",
                deltas=[_delta(L2, -96.458, eid)],
                evidence_ids=[eid],
            )
        )
        detail = core.v3_event("grp-d1592cd3086e1422")
        assert detail is not None
        assert detail["status"] == "confirmed"
        assert detail["confirmation_state"] == "confirmed_unfinalized"
        basis = detail["confirmed_basis"]
        assert basis is not None and basis["finalized"] is False
        assert basis["readers"][0]["finalized"] is False
        listed = next(g for g in core.v3_events() if g["group_id"] == "grp-d1592cd3086e1422")
        assert listed["confirmation_state"] == "confirmed_unfinalized"
        assert listed["confirmed_basis"]["finalized"] is False
    finally:
        db.close()


def test_confirmed_group_with_mixed_basis_keeps_per_reader_finalized(
    tmp_path: Path,
) -> None:
    core, db = _core(tmp_path)
    try:
        repo = db.repos.evidence
        e1 = "evd-final-l1"
        e2 = "evd-unfinal-l2"
        repo.put_evidence(_evidence(e1, L1, 131.469, finalized=True))
        repo.put_evidence(_evidence(e2, L2, -3.736, finalized=False))
        repo.put_group_revision(
            _group(
                "grp-mixed-basis",
                deltas=[_delta(L1, 131.469, e1), _delta(L2, -3.736, e2)],
                evidence_ids=[e1, e2],
            )
        )
        detail = core.v3_event("grp-mixed-basis")
        assert detail is not None
        basis = detail["confirmed_basis"]
        assert basis is not None and basis["finalized"] is False
        flags = {r["reader_id"]: r["finalized"] for r in basis["readers"]}
        assert flags == {L1: True, L2: False}
        assert detail["confirmation_state"] == "confirmed_unfinalized"
    finally:
        db.close()


def test_confirmed_group_with_all_finalized_basis_reads_confirmed(
    tmp_path: Path,
) -> None:
    core, db = _core(tmp_path)
    try:
        repo = db.repos.evidence
        e1 = "evd-final-l1-ok"
        e2 = "evd-final-l2-ok"
        repo.put_evidence(_evidence(e1, L1, -94.704, finalized=True))
        repo.put_evidence(_evidence(e2, L2, -92.757, finalized=True))
        repo.put_group_revision(
            _group(
                "grp-all-final",
                deltas=[_delta(L1, -94.704, e1), _delta(L2, -92.757, e2)],
                evidence_ids=[e1, e2],
            )
        )
        detail = core.v3_event("grp-all-final")
        assert detail is not None
        assert detail["confirmation_state"] == "confirmed"
        assert detail["confirmed_basis"]["finalized"] is True
        listed = next(g for g in core.v3_events() if g["group_id"] == "grp-all-final")
        assert listed["confirmation_state"] == "confirmed"
    finally:
        db.close()


def test_legacy_confirmed_with_finalized_primed_rows_reads_unresolved(
    tmp_path: Path,
) -> None:
    core, db = _core(tmp_path)
    try:
        repo = db.repos.evidence
        eid = "evd-primed-final"
        repo.put_evidence(
            _evidence(eid, L2, 96.643, finalized=True, flags=[QualityFlag.PRIMED])
        )
        repo.put_group_revision(
            _group(
                "grp-f9a7784799a524a9",
                deltas=[_delta(L2, 96.643, eid)],
                evidence_ids=[eid],
            )
        )
        detail = core.v3_event("grp-f9a7784799a524a9")
        assert detail is not None
        assert detail["status"] == "unresolved"
        assert PRIMED_ONLY_REASON in detail["latest_group"]["grouping_reasons"]
        assert detail["confirmed_basis"] is None
    finally:
        db.close()

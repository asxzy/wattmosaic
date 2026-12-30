"""dev.54 F4 (write path): a primed-only reader group never stores CONFIRMED
or a numeric unknown-scope delta.

Live dev.53 shape (amara Round 11 F3): ``grp-d45940ce6e93b219`` and
``grp-a7176729a946782d`` carried one ``primed`` evidence row (finalized) and
no HA sub-event.  The step journal entry disagreed with the evidence row (the
window propagates the ``primed`` flag from a pre-window sample, while P3's
journal reads only the sample at ``onset_hi``), so ``_step_primed`` returned
False and the group closed CONFIRMED with a numeric ``unknown_estimates``
delta; its newest record was ``window_closed``/``confirmed``.

Pinned here:

* a primed evidence row with an unflagged journal entry closes UNRESOLVED,
  carries ``primed_only_evidence``, stores no CONFIRMED record and publishes
  no numeric unknown delta;
* a real non-primed step still confirms;
* a primed seed + later real non-primed step confirms;
* a primed numeric step beside a behavioural HA change stays UNRESOLVED;
* the learning gate never advances on a primed-only group.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from wattmosaic_engine.config.settings import EngineConfig
from wattmosaic_engine.contracts import (
    EventEvidence,
    EventGroupStatus,
    HAEvent,
    MeasurementEvent,
    QualityFlag,
    StepClass,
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
from wattmosaic_engine.realtime.step_matching import StepMatcher
from wattmosaic_engine.storage.database import Database
from wattmosaic_engine.synchronization.aligner import (
    CADENCE_SOURCE_OBSERVED,
    ResolvedCadence,
)

T0 = datetime(2026, 12, 30, 8, 0, 0, tzinfo=UTC)
VT = VersionTriple(
    topology_version_id="topo-1883",
    mapping_version_id="map-366",
    model_set_id="mset-bb7f02d2bfbe",
)
HUMID = "refoss_sub_panel_upper_floor_humidifier"


def _matcher() -> StepMatcher:
    return StepMatcher(
        StepJournal(max_age_s=3600.0),
        cadence=lambda reader: ResolvedCadence(15.9, CADENCE_SOURCE_OBSERVED, 5),
        confirm_s=20.0,
        confirm_samples=2,
        default_cadence_s=15.9,
    )


def _step(
    reader: str = HUMID,
    *,
    delta: float = 153.044,
    at: datetime = T0,
    event_id: str = "mev-d459-primed",
) -> MeasurementEvent:
    return MeasurementEvent(
        event_id=event_id,
        reader_id=reader,
        delta_w=delta,
        sigma_w=3.0,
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
    flags: list[QualityFlag] | None = None,
    finalized: bool = True,
) -> EventEvidence:
    return EventEvidence(
        evidence_id=eid,
        reader_id=reader,
        measurement_event_id=f"mev-{eid}",
        window_start=T0,
        window_end=T0 + timedelta(seconds=165),
        samples=[(T0 + timedelta(seconds=30), delta)],
        baseline_w=0.0,
        sigma_w=3.0,
        delta_w=delta,
        quality_flags=list(flags or []),
        topology_version_id=VT.topology_version_id,
        finalized=finalized,
    )


def _entry(step: MeasurementEvent, *, flags: tuple[QualityFlag, ...], eid: str) -> StepEntry:
    return StepEntry(
        reader_id=step.reader_id,
        onset_lo=step.onset_lo,
        onset_hi=step.onset_hi,
        delta_w=step.delta_w,
        sigma_w=step.sigma_w,
        evidence_id=eid,
        event_id=step.event_id,
        quality_flags=flags,
        event=step,
    )


def _runtime(path: Path) -> tuple[EngineCore, Database]:
    db = Database(path)
    core = EngineCore(
        EngineConfig(database_path=str(path), ha_token="not-used"),
        db,
        clock=lambda: T0,
    )
    core._wire_v3_services()  # noqa: SLF001 - production start path
    matcher = _matcher()
    triple = core.version_service.current()
    core.grouping_engine = GroupingEngine(
        versions=triple,
        repository=db.repos.evidence,
        step_matcher=matcher,
        config=GroupConfig(),
        on_ready=core.on_group_ready,
        on_revised=core.on_group_ready,
        on_ha_group=core.on_ha_group,
    )
    core.step_journal = matcher.journal
    return core, db


def _drain(core: EngineCore) -> list[Any]:
    published = []
    while True:
        group = core.groups_ready.get_nowait()
        if group is None:
            break
        bundle = core._build_input_bundle(group)  # noqa: SLF001
        if bundle is None:
            continue
        result = core._run_infer_group(bundle)  # noqa: SLF001
        core._publish_group_result(bundle["group"], result, bundle)  # noqa: SLF001
        published.append(result)
    return published


def _primed_group_in_runtime(core: EngineCore, db: Database) -> Any:
    """One primed evidence row, unflagged journal step, open then closed."""
    step = _step()
    eid = "evd-mev-d459-primed"
    # Journal entry exists but has no PRIMED flag (sample at onset_hi was not
    # the primed seed); the persisted evidence row carries the primed flag.
    core.step_journal.append(_entry(step, flags=(), eid=eid))
    db.repos.evidence.put_evidence(
        _evidence(eid, HUMID, 153.044, flags=[QualityFlag.PRIMED], finalized=False)
    )
    group = core.grouping_engine.on_reader_step(
        step, now=T0 + timedelta(seconds=70), evidence_id=eid
    )
    _drain(core)  # open revision
    # Finalize the cited evidence (window closed) as the live store did.
    row = db.repos.evidence.evidence(eid)
    assert row is not None
    db.repos.evidence.finalize_evidence(row.model_copy(update={"finalized": True}))
    core.tick_groups(T0 + timedelta(seconds=70 + DEFAULT_QUIET_S + 5))
    _drain(core)
    return group


def test_primed_evidence_row_with_unflagged_journal_closes_unresolved_not_confirmed(
    tmp_path: Path,
) -> None:
    core, db = _runtime(tmp_path / "primed.db")
    try:
        group = _primed_group_in_runtime(core, db)
        stored = db.repos.evidence.latest_group(group.group_id)
        assert stored is not None
        assert stored.status == EventGroupStatus.UNRESOLVED
        assert PRIMED_ONLY_REASON in stored.grouping_reasons

        records = db.repos.evidence.records_for_group(group.group_id)
        assert records, "expected an interpretation record"
        assert all(r.result.status != EventGroupStatus.CONFIRMED for r in records)
        assert records[-1].result.status == EventGroupStatus.UNRESOLVED
        for record in records:
            for unknown in record.result.unknown_estimates:
                assert unknown.delta_w is None, (
                    f"primed-only group stored numeric unknown delta {unknown.delta_w}"
                )
        # Read layer still presents it unresolved and the primed-only reason.
        detail = core.v3_event(group.group_id)
        assert detail is not None
        assert detail["status"] == "unresolved"
        assert PRIMED_ONLY_REASON in detail["latest_group"]["grouping_reasons"]
    finally:
        db.close()


def test_real_non_primed_reader_step_still_confirms(tmp_path: Path) -> None:
    core, db = _runtime(tmp_path / "real.db")
    try:
        step = _step(delta=97.105, event_id="mev-real-step")
        eid = "evd-mev-real-step"
        core.step_journal.append(_entry(step, flags=(), eid=eid))
        db.repos.evidence.put_evidence(
            _evidence(eid, HUMID, 97.105, flags=[], finalized=True)
        )
        group = core.grouping_engine.on_reader_step(
            step, now=T0 + timedelta(seconds=70), evidence_id=eid
        )
        core.tick_groups(T0 + timedelta(seconds=70 + DEFAULT_QUIET_S + 5))
        _drain(core)
        stored = db.repos.evidence.latest_group(group.group_id)
        assert stored is not None
        assert stored.status == EventGroupStatus.CONFIRMED
        assert PRIMED_ONLY_REASON not in stored.grouping_reasons
        records = db.repos.evidence.records_for_group(group.group_id)
        assert records[-1].result.status == EventGroupStatus.CONFIRMED
    finally:
        db.close()


def test_primed_seed_then_later_real_non_primed_step_confirms(tmp_path: Path) -> None:
    core, db = _runtime(tmp_path / "seed-then-real.db")
    try:
        seed_at = T0
        real_at = T0 + timedelta(seconds=180)
        seed = _step(delta=153.044, at=seed_at, event_id="mev-seed")
        real = _step(delta=153.044, at=real_at, event_id="mev-real")
        seed_eid = "evd-mev-seed"
        real_eid = "evd-mev-real"
        core.step_journal.append(_entry(seed, flags=(QualityFlag.PRIMED,), eid=seed_eid))
        core.step_journal.append(_entry(real, flags=(), eid=real_eid))
        db.repos.evidence.put_evidence(
            _evidence(seed_eid, HUMID, 153.044, flags=[QualityFlag.PRIMED], finalized=True)
        )
        db.repos.evidence.put_evidence(
            _evidence(
                real_eid,
                HUMID,
                153.044,
                flags=[],
                finalized=True,
            )
        )
        group = core.grouping_engine.on_reader_step(
            seed, now=seed_at + timedelta(seconds=70), evidence_id=seed_eid
        )
        # The later real step supersedes the primed seed in the same group.
        group = core.grouping_engine.on_reader_step(
            real, now=real_at + timedelta(seconds=70), evidence_id=real_eid
        )
        core.tick_groups(real_at + timedelta(seconds=70 + DEFAULT_QUIET_S + 5))
        _drain(core)
        stored = db.repos.evidence.latest_group(group.group_id)
        assert stored is not None
        assert stored.status == EventGroupStatus.CONFIRMED
        assert PRIMED_ONLY_REASON not in stored.grouping_reasons
    finally:
        db.close()


def test_ha_plus_primed_numeric_group_closes_unresolved(tmp_path: Path) -> None:
    core, db = _runtime(tmp_path / "ha-primed.db")
    try:
        at = T0 - timedelta(seconds=30)
        ha = HAEvent.make(
            entity_id="light.kitchen",
            observed_at=at,
            received_at=at,
            from_state="off",
            to_state="on",
            linked=False,
        )
        group = core.grouping_engine.on_ha_event(ha, now=at)
        assert group is not None
        step = _step(at=T0, event_id="mev-ha-primed")
        eid = "evd-mev-ha-primed"
        core.step_journal.append(_entry(step, flags=(QualityFlag.PRIMED,), eid=eid))
        db.repos.evidence.put_evidence(
            _evidence(eid, HUMID, 153.044, flags=[QualityFlag.PRIMED], finalized=True)
        )
        closed = core.grouping_engine.on_reader_step(
            step, now=T0 + timedelta(seconds=70), evidence_id=eid
        )
        assert closed.group_id == group.group_id
        core.tick_groups(T0 + timedelta(seconds=70 + DEFAULT_QUIET_S + 5))
        _drain(core)
        stored = db.repos.evidence.latest_group(group.group_id)
        assert stored is not None
        assert stored.status == EventGroupStatus.UNRESOLVED
        assert PRIMED_ONLY_REASON in stored.grouping_reasons
        records = db.repos.evidence.records_for_group(group.group_id)
        assert all(r.result.status != EventGroupStatus.CONFIRMED for r in records)
        for record in records:
            for unknown in record.result.unknown_estimates:
                assert unknown.delta_w is None
    finally:
        db.close()


def test_learning_gate_does_not_advance_on_primed_only_group(tmp_path: Path) -> None:
    core, db = _runtime(tmp_path / "learning.db")
    try:
        group = _primed_group_in_runtime(core, db)
        stored = db.repos.evidence.latest_group(group.group_id)
        assert stored is not None
        # Direct runtime call on the closed primed group yields no learning
        # observations at all (runtime backstop), and no accepted observation
        # was persisted during publish.
        records = db.repos.evidence.records_for_group(group.group_id)
        result = records[-1].result
        bundle = core._build_input_bundle(stored)  # noqa: SLF001
        assert core._learning_observations(result, stored, bundle) == []  # noqa: SLF001
        summary = db.repos.learning.persisted_summary() or {}
        assert not summary.get("confirmed"), summary
    finally:
        db.close()

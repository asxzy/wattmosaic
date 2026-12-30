"""dev.52 gate fix (item 316): window supersede finalize, harness finalize hook,
and rebind never confirming unfinalized evidence.

Three defects left 7 tests failing after dev.52 merged:

* ``WindowCollector.open`` silently overwrote an open window for the same
  reader when a new step arrived before the old window's post-window expired.
  The old evidence row stayed ``finalized:false`` forever and its group stayed
  PROVISIONAL with ``evidence_not_finalized``.
* ``EngineHarness.start`` built ``GroupingEngine`` without the runtime's
  ``finalize_evidence`` hook, so harness-built groups never finalized evidence.
* ``GroupingEngine.rebind`` closed an open group CONFIRMED without checking
  that its cited numeric evidence was finalized, so a promotion could publish
  a stale result after a declaration.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from wattmosaic_engine.contracts import (
    EventEvidence,
    EventGroup,
    EventGroupStatus,
    EvidenceRef,
    HAEvent,
    MeasurementBasis,
    MeasurementEvent,
    MeasurementType,
    ReaderDelta,
    ReaderMeasurement,
    StepClass,
    SubEvent,
    SubEventKind,
    VersionTriple,
)
from wattmosaic_engine.electrical.operator import (
    build_observation_operator,
    clear_operator_cache,
)
from wattmosaic_engine.inference.orchestrator import infer_group
from wattmosaic_engine.realtime.grouping import (
    EVIDENCE_NOT_FINALIZED_REASON,
    GroupingEngine,
)
from wattmosaic_engine.realtime.harness import EngineHarness
from wattmosaic_engine.realtime.reader_state import ReaderStateStore
from wattmosaic_engine.realtime.windows import (
    OP_FINALIZE,
    OP_SUPERSEDE,
    EvidenceBatch,
    WindowCollector,
)
from wattmosaic_engine.runtime.interfaces import UnknownPrior
from wattmosaic_engine.storage.database import Database
from wattmosaic_engine.storage.repositories.evidence import EvidenceRepository

from tests.support.fakes import (
    FakeMapping,
    FakeModelSet,
    FakeResidual,
    FakeTopology,
    InMemoryHistory,
    InMemoryMatchStore,
)

T0 = datetime(2026, 12, 30, 9, 0, 0, tzinfo=UTC)
CADENCE_S = 15.7
VT = VersionTriple(
    topology_version_id="topo-1",
    mapping_version_id="map-1",
    model_set_id="mset-1",
)
NEW = VT.model_copy(update={"mapping_version_id": "map-2"})


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


class _Sink:
    """Batch sink mirroring the runtime's ``_persist_evidence_batch`` dispatch."""

    def __init__(self, repo: EvidenceRepository) -> None:
        self.repo = repo
        self.metadata: dict[str, dict[str, Any]] = {}

    def put(self, batch: Sequence[EvidenceBatch]) -> None:
        for item in batch:
            op = item.op
            if op == OP_FINALIZE:
                self.repo.finalize_evidence(item.evidence)
            elif op == OP_SUPERSEDE:
                self.repo.put_evidence(
                    item.evidence, supersedes_evidence_id=item.supersedes
                )
                clear_id = item.metadata.get("clear_samples_of")
                if clear_id is not None:
                    self.repo.clear_evidence_samples(clear_id)
            else:
                self.repo.upsert_evidence(item.evidence)
            self.metadata[item.evidence.evidence_id] = dict(item.metadata)


def _measurement(reader: str, at: datetime, power: float, seq: int) -> ReaderMeasurement:
    return ReaderMeasurement(
        reader_id=reader,
        observed_at=at,
        received_at=at,
        active_power_w=power,
        phase="l1",
        measurement_type=MeasurementType.INSTANTANEOUS,
        measurement_window_ms=None,
        calibration_version="cal-1",
        measurement_basis=MeasurementBasis.CT_MEASURED.value,
        quality_flags=[],
        sequence=seq,
    )


def _event(
    event_id: str,
    reader: str,
    onset: datetime,
    delta_w: float = 150.0,
) -> MeasurementEvent:
    return MeasurementEvent(
        event_id=event_id,
        reader_id=reader,
        delta_w=delta_w,
        sigma_w=1.0,
        z_score=8.0,
        step_class=StepClass.SUSTAINED,
        onset_lo=onset,
        onset_hi=onset + timedelta(seconds=CADENCE_S),
        pre_level_w=100.0,
        post_level_w=100.0 + delta_w,
        quality_score=0.9,
        detected_at=onset + timedelta(seconds=2 * CADENCE_S),
    )


def _repo(tmp_path: Path, name: str = "dev52-gate.db") -> EvidenceRepository:
    return EvidenceRepository(Database(tmp_path / name))


def _evidence(
    eid: str,
    reader: str,
    delta: float,
    *,
    finalized: bool = False,
    event_id: str | None = None,
) -> EventEvidence:
    return EventEvidence(
        evidence_id=eid,
        reader_id=reader,
        measurement_event_id=event_id or f"mev-{eid}",
        window_start=T0,
        window_end=T0 + timedelta(seconds=165),
        samples=[(T0 + timedelta(seconds=30), 100.0)],
        baseline_w=0.0,
        sigma_w=1.0,
        delta_w=delta,
        quality_flags=[],
        topology_version_id=VT.topology_version_id,
        finalized=finalized,
    )


def _step(
    reader: str,
    at: datetime,
    delta: float,
    event_id: str,
) -> MeasurementEvent:
    return MeasurementEvent(
        event_id=event_id,
        reader_id=reader,
        delta_w=delta,
        sigma_w=1.0,
        z_score=8.0,
        step_class=StepClass.SUSTAINED,
        onset_lo=at,
        onset_hi=at + timedelta(seconds=CADENCE_S),
        pre_level_w=0.0,
        post_level_w=delta,
        quality_score=0.9,
        detected_at=at + timedelta(seconds=2 * CADENCE_S),
    )


def _behavioural(entity: str, at: datetime) -> HAEvent:
    return HAEvent.make(
        entity_id=entity,
        observed_at=at,
        received_at=at,
        from_state="off",
        to_state="on",
        attributes_delta={},
        linked=True,
    )


# --------------------------------------------------------------------------- #
# (a) WindowCollector supersede finalizes the previous open window
# --------------------------------------------------------------------------- #


def test_superseding_step_finalizes_previous_window_and_keeps_both_rows(
    tmp_path: Path,
) -> None:
    repo = _repo(tmp_path, "supersede.db")
    sink = _Sink(repo)
    store = ReaderStateStore()
    collector = WindowCollector(store, sink=sink.put)
    store.add(_measurement("Main", T0 - timedelta(seconds=CADENCE_S), 100.0, 0))
    store.add(_measurement("Main", T0, 100.0, 1))

    first_at = T0 + timedelta(seconds=10)
    first = collector.open(_event("mev-1", "Main", T0), at=first_at)
    assert first is not None
    first_id = first.evidence.evidence_id
    old_close_at = first.close_at
    first_sample_at = first_at + timedelta(seconds=5)
    assert collector.on_sample("Main", first_sample_at, 250.0) is not None
    assert repo.evidence(first_id) is not None
    assert repo.evidence(first_id).finalized is False

    # A second step for the same reader before the first window's post-window
    # expires: the first window is finalized at the new step time (clamped <=
    # its own close_at), never left unfinalized or overwritten.
    second_at = first_at + timedelta(seconds=20)
    assert second_at < old_close_at
    second = collector.open(_event("mev-2", "Main", second_at), at=second_at)
    assert second is not None
    second_id = second.evidence.evidence_id
    assert second_id != first_id
    assert collector.windows["Main"].evidence.evidence_id == second_id

    old_row = repo.evidence(first_id)
    assert old_row is not None
    assert old_row.finalized is True
    assert old_row.window_end <= min(old_close_at, second_at)
    assert old_row.window_end == second_at
    assert sink.metadata[first_id]["op"] == OP_FINALIZE
    assert old_row.delta_w == 150.0  # the old evidence is still its own event
    assert old_row.measurement_event_id == "mev-1"

    # The new window is the live one and gets its own row on its first sample.
    new_sample_at = second_at + timedelta(seconds=5)
    assert collector.on_sample("Main", new_sample_at, 400.0) is not None
    new_row = repo.evidence(second_id)
    assert new_row is not None
    assert new_row.finalized is False
    assert new_row.measurement_event_id == "mev-2"
    assert {r.reader_id for r in repo.evidence_for_event("mev-1")} == {"Main"}
    assert {r.reader_id for r in repo.evidence_for_event("mev-2")} == {"Main"}
    assert len(repo.evidence_for_event("mev-1")) == 1
    assert len(repo.evidence_for_event("mev-2")) == 1

    # Closing finalizes the second window; the first row stays finalized too.
    final = collector.close("Main", close_at=second_at + timedelta(seconds=30))
    assert final is not None and final.evidence_id == second_id
    assert final.finalized is True
    new_row = repo.evidence(second_id)
    assert new_row is not None and new_row.finalized is True
    old_row = repo.evidence(first_id)
    assert old_row is not None and old_row.finalized is True


def test_supersede_clamps_old_window_end_to_old_close_at_when_step_is_later(
    tmp_path: Path,
) -> None:
    """The finalized old window_end never claims past its own close_at."""
    repo = _repo(tmp_path, "supersede-clamp.db")
    sink = _Sink(repo)
    store = ReaderStateStore()
    collector = WindowCollector(store, sink=sink.put)
    store.add(_measurement("Main", T0 - timedelta(seconds=CADENCE_S), 100.0, 0))
    store.add(_measurement("Main", T0, 100.0, 1))
    first = collector.open(_event("mev-1", "Main", T0), at=T0)
    assert first is not None
    first_id = first.evidence.evidence_id
    collector.on_sample("Main", T0 + timedelta(seconds=5), 250.0)

    # New step arrives after old.close_at: old window_end is clamped to close_at.
    second_at = first.close_at + timedelta(seconds=10)
    collector.open(_event("mev-2", "Main", second_at), at=second_at)
    old_row = repo.evidence(first_id)
    assert old_row is not None
    assert old_row.finalized is True
    assert old_row.window_end == first.close_at


def test_supersede_preserves_idempotent_replay_and_data_gap() -> None:
    store = ReaderStateStore()
    collector = WindowCollector(store)
    store.add(_measurement("Main", T0 - timedelta(seconds=CADENCE_S), 100.0, 0))
    store.add(_measurement("Main", T0, 100.0, 1))
    event1 = _event("mev-1", "Main", T0)
    first = collector.open(event1, at=T0 + timedelta(seconds=5))
    assert first is not None
    assert collector.open(event1, at=T0 + timedelta(seconds=6)) is first

    second = collector.open(
        _event("mev-2", "Main", T0 + timedelta(seconds=20)),
        at=T0 + timedelta(seconds=25),
    )
    assert second is not None
    # Replaying the superseded event is idempotent: no new window, no
    # re-finalize, and the live window for mev-2 is untouched.
    old_evidence = collector.closed["Main"].evidence
    replay = collector.open(event1, at=T0 + timedelta(seconds=30))
    assert replay is None
    assert collector.closed["Main"].evidence.evidence_id == old_evidence.evidence_id
    assert collector.windows["Main"].evidence.evidence_id == second.evidence.evidence_id

    gap = _event("mev-gap", "Main", T0 + timedelta(seconds=40))
    gap = gap.model_copy(
        update={"step_class": StepClass.DATA_GAP, "delta_w": None, "z_score": None}
    )
    assert collector.open(gap, at=T0 + timedelta(seconds=45)) is None
    # The live window for mev-2 was not disturbed by the gap or replay.
    assert collector.windows["Main"].evidence.evidence_id == second.evidence.evidence_id


def test_late_sample_is_not_applied_to_a_superseded_old_window(tmp_path: Path) -> None:
    repo = _repo(tmp_path, "late-supersede.db")
    sink = _Sink(repo)
    store = ReaderStateStore()
    collector = WindowCollector(store, sink=sink.put)
    store.add(_measurement("Main", T0 - timedelta(seconds=CADENCE_S), 100.0, 0))
    store.add(_measurement("Main", T0, 100.0, 1))
    first = collector.open(_event("mev-1", "Main", T0), at=T0 + timedelta(seconds=10))
    assert first is not None
    collector.on_sample("Main", T0 + timedelta(seconds=15), 250.0)
    second_at = T0 + timedelta(seconds=30)
    second = collector.open(_event("mev-2", "Main", second_at), at=second_at)
    assert second is not None
    old_bytes = repo.evidence(first.evidence.evidence_id).model_dump_json()

    # A sample observed after the old window's finalized end belongs to the new
    # window, never as a late revision of the superseded old record.
    late = collector.on_late_sample("Main", second_at + timedelta(seconds=5), 400.0)
    assert late is None
    assert repo.evidence(first.evidence.evidence_id).model_dump_json() == old_bytes
    assert not list(sink.metadata) or all(
        meta.get("op") != OP_SUPERSEDE for meta in sink.metadata.values()
    )


def test_late_sample_for_single_window_still_revises_after_close(
    tmp_path: Path,
) -> None:
    repo = _repo(tmp_path, "late-single.db")
    sink = _Sink(repo)
    store = ReaderStateStore()
    collector = WindowCollector(store, sink=sink.put)
    store.add(_measurement("Main", T0 - timedelta(seconds=CADENCE_S), 100.0, 0))
    store.add(_measurement("Main", T0, 100.0, 1))
    collector.open(_event("mev-1", "Main", T0), at=T0 + timedelta(seconds=10))
    collector.on_sample("Main", T0 + timedelta(seconds=15), 250.0)
    final = collector.close("Main")
    assert final is not None and final.finalized is True
    late = collector.on_late_sample(
        "Main", final.window_start + timedelta(seconds=5 * CADENCE_S), 260.0
    )
    assert late is not None
    assert late.evidence_id != final.evidence_id
    assert sink.metadata[late.evidence_id]["op"] == OP_SUPERSEDE
    assert sink.metadata[late.evidence_id]["supersedes"] == final.evidence_id


# --------------------------------------------------------------------------- #
# (b) rebind never confirms unfinalized numeric evidence
# --------------------------------------------------------------------------- #


def _rebind_engine(
    repo: EvidenceRepository,
    closed_ha: list[Any] | None = None,
) -> GroupingEngine:
    return GroupingEngine(
        versions=VT,
        repository=repo,
        config=None,
        on_ha_group=(closed_ha.append if closed_ha is not None else None),
    )


def _form_group(
    engine: GroupingEngine,
    reader: str,
    delta: float,
    eid: str,
    *,
    with_ha: bool = True,
) -> Any:
    if with_ha:
        engine.on_ha_event(_behavioural("light.lamp", T0), now=T0)
    return engine.on_reader_step(
        _step(reader, T0 - timedelta(seconds=10), delta, eid), now=T0, evidence_id=eid
    )


def test_rebind_unfinalized_evidence_closes_unresolved_with_reason(
    tmp_path: Path,
) -> None:
    repo = _repo(tmp_path, "rebind-unfinalized.db")
    ha_groups: list[Any] = []
    engine = _rebind_engine(repo, ha_groups)
    eid = "evd-unfinalized"
    repo.put_evidence(_evidence(eid, "ct_a", 120.0, finalized=False))
    opened = _form_group(engine, "ct_a", 120.0, eid)
    assert opened.status == EventGroupStatus.MATCHING
    ha_groups.clear()

    closed = engine.rebind(NEW, None, now=T0 + timedelta(seconds=60))
    assert [g.group_id for g in closed] == [opened.group_id]
    group = closed[0]
    assert group.status == EventGroupStatus.UNRESOLVED
    assert group.status != EventGroupStatus.CONFIRMED
    assert EVIDENCE_NOT_FINALIZED_REASON in group.grouping_reasons
    assert [g.group_id for g in ha_groups] == [opened.group_id]
    assert ha_groups[0].status == EventGroupStatus.UNRESOLVED
    stored = repo.latest_group(opened.group_id)
    assert stored is not None and stored.status == EventGroupStatus.UNRESOLVED


def test_rebind_one_of_many_unfinalized_closes_unresolved(tmp_path: Path) -> None:
    repo = _repo(tmp_path, "rebind-mixed.db")
    engine = _rebind_engine(repo)
    e1, e2 = "evd-final", "evd-unfinal"
    repo.put_evidence(_evidence(e1, "ct_a", 120.0, finalized=True))
    repo.put_evidence(_evidence(e2, "ct_main", 120.0, finalized=False))
    engine.on_ha_event(_behavioural("light.lamp", T0), now=T0)
    opened = engine.on_reader_step(
        _step("ct_a", T0 - timedelta(seconds=10), 120.0, e1), now=T0, evidence_id=e1
    )
    engine.on_reader_step(
        _step("ct_main", T0 - timedelta(seconds=9), 120.0, e2), now=T0, evidence_id=e2
    )
    closed = engine.rebind(NEW, None, now=T0 + timedelta(seconds=60))
    assert len(closed) == 1
    group = closed[0]
    assert group.group_id == opened.group_id
    assert group.status == EventGroupStatus.UNRESOLVED
    assert EVIDENCE_NOT_FINALIZED_REASON in group.grouping_reasons


def test_rebind_finalized_evidence_still_closes_confirmed(tmp_path: Path) -> None:
    repo = _repo(tmp_path, "rebind-finalized.db")
    ha_groups: list[Any] = []
    engine = _rebind_engine(repo, ha_groups)
    eid = "evd-final"
    repo.put_evidence(_evidence(eid, "ct_a", 120.0, finalized=True))
    opened = _form_group(engine, "ct_a", 120.0, eid)
    ha_groups.clear()
    closed = engine.rebind(NEW, None, now=T0 + timedelta(seconds=60))
    assert [g.group_id for g in closed] == [opened.group_id]
    assert closed[0].status == EventGroupStatus.CONFIRMED
    assert EVIDENCE_NOT_FINALIZED_REASON not in closed[0].grouping_reasons
    assert ha_groups == []
    stored = repo.latest_group(opened.group_id)
    assert stored is not None and stored.status == EventGroupStatus.CONFIRMED


def test_rebind_churn_only_unfinalized_keeps_behavioural_reason(
    tmp_path: Path,
) -> None:
    """Existing UNRESOLVED behaviour (churn -> no_behavioural_change) stays."""
    repo = _repo(tmp_path, "rebind-churn.db")
    engine = _rebind_engine(repo)
    eid = "evd-churn"
    repo.put_evidence(_evidence(eid, "ct_a", 20.0, finalized=False))
    engine.on_ha_event(
        HAEvent.make(
            entity_id="climate.garage",
            observed_at=T0,
            received_at=T0,
            from_state="heat",
            to_state="heat",
            attributes_delta={"current_temperature": 15.0},
            linked=False,
        ),
        now=T0,
    )
    opened = engine.on_reader_step(
        _step("ct_a", T0 - timedelta(seconds=10), 20.0, eid), now=T0, evidence_id=eid
    )
    closed = engine.rebind(NEW, None, now=T0 + timedelta(seconds=30))
    assert [g.group_id for g in closed] == [opened.group_id]
    assert closed[0].status == EventGroupStatus.UNRESOLVED
    assert "no_behavioural_state_change" in closed[0].grouping_reasons


# --------------------------------------------------------------------------- #
# (c) EngineHarness wires the finalize hook
# --------------------------------------------------------------------------- #


def test_harness_grouping_engine_has_finalize_evidence_hook() -> None:
    harness = EngineHarness.start(
        [],
        start_time=T0,
    )
    try:
        engine = harness.core.grouping_engine
        assert engine is not None
        assert engine._finalize_evidence == harness.core._finalize_group_evidence
        assert engine._finalize_evidence is not None
    finally:
        harness.close()


def test_harness_numeric_group_finalizes_evidence_and_confirms_after_tick(
    tmp_path: Path,
) -> None:
    """A numeric group under the harness finalizes its window and confirms."""
    harness = EngineHarness.start([], start_time=T0)
    try:
        core = harness.core
        store = core.reader_state
        store.add(_measurement("Main", T0 - timedelta(seconds=CADENCE_S), 100.0, 0))
        store.add(_measurement("Main", T0, 100.0, 1))
        event = _event("mev-harness", "Main", T0)
        # The window's post-window runs to T0+280, while the group's sub-event
        # interval closes at T0+150 and quiet ends at T0+140: the group is
        # close-eligible at T0+175 BEFORE the window's own post-window expires.
        window = core.window_collector.on_detected(event, at=T0 + timedelta(seconds=160))
        assert window is not None
        eid = window.evidence.evidence_id
        # One post-sample makes the live row provisional.
        evidence = core.window_collector.on_sample(
            "Main", T0 + timedelta(seconds=165), 250.0
        )
        assert evidence is not None
        row = core.db.repos.evidence.evidence(eid)
        assert row is not None and row.finalized is False
        engine = core.grouping_engine
        assert engine is not None
        group = engine.on_reader_step(event, now=T0 + timedelta(seconds=60), evidence_id=eid)
        engine.on_provisional(evidence)
        # Not quiet yet (last activity T0+60, quiet_s 60): the group stays open
        # and the window is not finalized.
        core.tick_groups(T0 + timedelta(seconds=119))
        row = core.db.repos.evidence.evidence(eid)
        assert row is not None and row.finalized is False
        assert engine.current(group.group_id).status == EventGroupStatus.PROVISIONAL
        # Quiet and closed while the window itself is still open (close_at
        # T0+280): the harness wired hook finalizes it and the group confirms.
        closed = core.tick_groups(T0 + timedelta(seconds=175))
        live = engine.current(group.group_id)
        assert live is not None and live.status == EventGroupStatus.CONFIRMED
        row = core.db.repos.evidence.evidence(eid)
        assert row is not None and row.finalized is True
        assert row.window_end <= live.closed_at
        assert any(g.group_id == group.group_id for g in closed)
    finally:
        harness.close()


# --------------------------------------------------------------------------- #
# (d) Numeric unknown_w only from a CONFIRMED group
# --------------------------------------------------------------------------- #


def test_provisional_numeric_group_publishes_no_numeric_unknown() -> None:
    """The accuracy_v3 gate floor rests on this: a PROVISIONAL group is not
    settled evidence, so its unknown scopes stay absent (delta_w None), while
    the same CONFIRMED group keeps its numeric estimate."""
    eid = "evd-mev-fridge-provisional"
    reader = "ct_b"

    def group(status: EventGroupStatus) -> EventGroup:
        return EventGroup(
            group_id="grp-fridge-provisional",
            revision=1,
            status=status,
            opened_at=T0,
            closed_at=T0,
            sub_events=[
                SubEvent(
                    sub_event_id="se-fridge",
                    kind=SubEventKind.READER_STEP,
                    ref=EvidenceRef(kind="event_evidence", id=eid),
                    observed_at=T0,
                    timestamp_uncertainty_s=3.0,
                )
            ],
            reader_deltas=[
                ReaderDelta(
                    reader_id=reader,
                    delta_w=150.0,
                    sigma_w=1.0,
                    completeness="complete",
                    evidence_ref=EvidenceRef(kind="event_evidence", id=eid),
                )
            ],
            grouping_reasons=["reader_comovement"],
            versions=VT,
        )

    clear_operator_cache()
    operator = build_observation_operator(
        FakeTopology.from_tree({"ct_main": {reader: {}}}),
        FakeMapping.from_pairs({}),
        None,
        ("ct_main", reader),
        (),
        T0,
    )

    def infer(status: EventGroupStatus) -> Any:
        return infer_group(
            group(status),
            operator,
            FakeModelSet.fixed({}),
            FakeResidual(
                UnknownPrior(scope_reader_id=reader, mu_w=0.0, sigma_w=50.0, lambda_u=0.25)
            ),
            InMemoryHistory(),
            InMemoryMatchStore(),
            VT,
            lambda: T0,
        )

    provisional = infer(EventGroupStatus.PROVISIONAL)
    assert provisional.status == EventGroupStatus.PROVISIONAL
    assert all(u.delta_w is None for u in provisional.unknown_estimates)

    confirmed = infer(EventGroupStatus.CONFIRMED)
    by_scope = {u.scope_reader_id: u.delta_w for u in confirmed.unknown_estimates}
    assert by_scope[reader] == pytest.approx(149.985, abs=0.01)

"""P5 cadence-aware step matching: groups, ambiguity and late data.

A CT sample arrives every ~10-15 s, P3 confirms a step only after ``confirm_s``
plus confirm samples, and a monitor may stamp that sample with a skewed clock.
Matching an HA change to the reader step it caused therefore cannot use a fixed
5 s overlap: a slow reader's confirmed step lands far outside it, and a fixed
overlap silently starts a second group for one physical event.

The rules these tests pin down:

* a single clean step within the cadence-aware window joins the HA group as a
  normal :class:`ReaderDelta` (so I1–I3 consume it exactly as any other delta);
* two candidate steps for one reader are **ambiguous**: no silent nearest pick,
  the reader's delta is ``None``/``missing`` (never 0) and the group says so;
* two competing HA events are ambiguous too -- not first-come;
* a parent and its child both attach, as separate deltas;
* one step is consumed by at most one group;
* re-offering the same event is idempotent;
* a step arriving after the group closed is a new immutable ``revision + 1``
  with ``reason="late_data"`` and the prior revision untouched;
* matching never promotes a topology edge.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from wattmosaic_engine.contracts import (
    EventGroupStatus,
    HAEvent,
    MeasurementEvent,
    QualityFlag,
    StepClass,
    VersionTriple,
)
from wattmosaic_engine.realtime.grouping import DEFAULT_QUIET_S, GroupingEngine
from wattmosaic_engine.realtime.step_journal import (
    LagWindowConfig,
    StepJournal,
    cadence_aware_window,
)
from wattmosaic_engine.realtime.step_matching import StepMatcher
from wattmosaic_engine.storage.database import Database
from wattmosaic_engine.storage.repositories.evidence import EvidenceRepository
from wattmosaic_engine.synchronization.aligner import (
    CADENCE_SOURCE_DEFAULT,
    CADENCE_SOURCE_OBSERVED,
    ResolvedCadence,
)

from tests.support.fakes import FakeTopology

T0 = datetime(2026, 12, 16, 12, 0, 0, tzinfo=UTC)
VERSIONS = VersionTriple(
    topology_version_id="topo-1", mapping_version_id="map-1", model_set_id="mset-x"
)
TREE = {"feed": {"branch": {}}}

#: A tight window with no skew allowance, so a test states its own bounds.
TIGHT = LagWindowConfig(
    floor_s=5.0, cadence_factor=1.0, skew_budget_s=0.0, max_half_window_s=900.0
)


def _ha(entity: str, at: datetime, *, ctx: str | None = None) -> HAEvent:
    return HAEvent.make(
        entity_id=entity,
        observed_at=at,
        received_at=at,
        from_state="off",
        to_state="on",
        context_id=ctx,
        linked=True,
    )


def _event(
    reader: str,
    at: datetime,
    delta_w: float = 220.0,
    *,
    width_s: float = 5.0,
    flags: tuple[QualityFlag, ...] = (),
) -> MeasurementEvent:
    return MeasurementEvent(
        event_id=f"mev-{reader}-{at.strftime('%H%M%S')}-{int(delta_w)}",
        reader_id=reader,
        delta_w=delta_w,
        sigma_w=2.0,
        z_score=9.0,
        step_class=StepClass.SUSTAINED,
        onset_lo=at,
        onset_hi=at + timedelta(seconds=width_s),
        pre_level_w=100.0,
        post_level_w=100.0 + delta_w,
        quality_score=0.9,
        detected_at=at + timedelta(seconds=width_s + 20),
    )


def _matcher(
    journal: StepJournal,
    *,
    cadence_s: float | None = 15.7,
    response_delay_s: float = 0.0,
    config: LagWindowConfig = TIGHT,
) -> StepMatcher:
    return StepMatcher(
        journal,
        cadence=(
            None
            if cadence_s is None
            else (lambda reader: ResolvedCadence(cadence_s, CADENCE_SOURCE_OBSERVED, 5))
        ),
        config=config,
        confirm_s=20.0,
        confirm_samples=2,
        response_delay_s=response_delay_s,
        default_cadence_s=15.7,
    )


@pytest.fixture()
def repo(tmp_path: Any) -> EvidenceRepository:
    return EvidenceRepository(Database(tmp_path / "match.db"))


def _engine(
    repo: EvidenceRepository,
    matcher: StepMatcher | None,
    *,
    topology: Any | None = None,
    ready: list[Any] | None = None,
    revised: list[Any] | None = None,
) -> GroupingEngine:
    return GroupingEngine(
        versions=VERSIONS,
        repository=repo,
        topology=topology,
        step_matcher=matcher,
        on_ready=ready.append if ready is not None else None,
        on_revised=revised.append if revised is not None else None,
    )


def _record(journal: StepJournal, event: MeasurementEvent, **kwargs: Any) -> None:
    journal.record(
        reader_id=event.reader_id,
        onset_lo=event.onset_lo,
        onset_hi=event.onset_hi,
        delta_w=event.delta_w,
        sigma_w=event.sigma_w,
        evidence_id=f"evd-{event.event_id}",
        event=event,
        **kwargs,
    )


# --------------------------------------------------------------------------- #
# A single clean step
# --------------------------------------------------------------------------- #


def test_an_ha_change_joins_the_step_group_beyond_the_fixed_tolerance(
    repo: EvidenceRepository,
) -> None:
    """25 s after the step: outside ``tolerance_s`` (5), inside the window."""
    journal = StepJournal()
    matcher = _matcher(journal)
    engine = _engine(repo, matcher)
    step = _event("branch", T0)
    _record(journal, step)

    engine.on_reader_step(step, now=T0, evidence_id="evd-branch")
    assert len(engine.groups()) == 1
    assert matcher.owner("evd-branch") is not None

    at = T0 + timedelta(seconds=25)
    engine.on_ha_event(_ha("switch.dishwasher", at), now=at)

    groups = engine.groups()
    assert len(groups) == 1, "the HA change must not start a second group"
    group = groups[0]
    assert "cadence_lag" in group.grouping_reasons
    assert [d.reader_id for d in group.reader_deltas] == ["branch"]
    assert group.reader_deltas[0].delta_w == pytest.approx(220.0)
    assert group.reader_deltas[0].completeness == "complete"


def test_a_reader_step_reaches_an_open_ha_group_beyond_the_fixed_tolerance(
    repo: EvidenceRepository,
) -> None:
    """The reverse order: HA change first, the slow reader's step 40 s later."""
    journal = StepJournal()
    matcher = _matcher(journal, cadence_s=30.0)
    engine = _engine(repo, matcher)
    engine.on_ha_event(_ha("switch.oven", T0), now=T0)

    step = _event("branch", T0 + timedelta(seconds=40))
    _record(journal, step, received_at=T0 + timedelta(seconds=60))
    group = engine.on_reader_step(step, now=T0 + timedelta(seconds=60), evidence_id="evd-oven")

    assert len(engine.groups()) == 1
    assert group.group_id == engine.groups()[0].group_id
    assert [d.reader_id for d in group.reader_deltas] == ["branch"]
    assert "cadence_lag" in group.grouping_reasons


# --------------------------------------------------------------------------- #
# Ambiguity: never the nearest single step
# --------------------------------------------------------------------------- #


def test_two_candidate_steps_for_one_reader_are_ambiguous(repo: EvidenceRepository) -> None:
    journal = StepJournal()
    matcher = _matcher(journal, cadence_s=30.0)
    engine = _engine(repo, matcher)
    first = _event("branch", T0 - timedelta(seconds=10), 180.0)
    second = _event("branch", T0 + timedelta(seconds=10), 420.0)
    _record(journal, first)
    _record(journal, second)

    engine.on_ha_event(_ha("switch.kettle", T0), now=T0)
    (group,) = engine.groups()

    assert "ambiguous_step" in group.grouping_reasons
    ambiguous = [d for d in group.reader_deltas if d.reader_id == "branch"]
    assert len(ambiguous) == 1
    # Absent is None, never 0 (HB §18): neither candidate is silently chosen.
    assert ambiguous[0].delta_w is None
    assert ambiguous[0].completeness == "missing"
    assert all(d.delta_w != 0.0 for d in group.reader_deltas)
    # Both candidates are recorded as sub-events, so the envelope is visible.
    refs = {sub.ref.id for sub in group.sub_events if sub.ref.kind == "event_evidence"}
    assert refs == {f"evd-{first.event_id}", f"evd-{second.event_id}"}


def test_competing_ha_events_are_ambiguous_not_first_come(repo: EvidenceRepository) -> None:
    journal = StepJournal()
    matcher = _matcher(journal, cadence_s=60.0)
    engine = _engine(repo, matcher)
    step = _event("branch", T0, 300.0)
    _record(journal, step)

    # Two unrelated HA changes, 80 s apart: different groups (no context, far
    # outside the grouping tolerance) but both inside the step's window.
    early = T0 - timedelta(seconds=40)
    late = T0 + timedelta(seconds=40)
    first = engine.on_ha_event(_ha("switch.a", early), now=early)
    second = engine.on_ha_event(_ha("switch.b", late), now=late)
    assert first.group_id != second.group_id

    for group in engine.groups():
        assert "ambiguous_step" in group.grouping_reasons
        deltas = [d for d in group.reader_deltas if d.reader_id == "branch"]
        assert len(deltas) == 1
        assert deltas[0].delta_w is None
        assert deltas[0].completeness == "missing"
    # Nothing anywhere attributes the step's watts to one of the two.
    assert all(
        delta.delta_w is None
        for group in engine.groups()
        for delta in group.reader_deltas
        if delta.reader_id == "branch"
    )


def test_an_ambiguous_step_is_not_attributed_to_a_later_event_either(
    repo: EvidenceRepository,
) -> None:
    journal = StepJournal()
    matcher = _matcher(journal, cadence_s=60.0)
    engine = _engine(repo, matcher)
    _record(journal, _event("branch", T0, 300.0))
    engine.on_ha_event(_ha("switch.a", T0 - timedelta(seconds=30)), now=T0 - timedelta(seconds=30))
    engine.on_ha_event(_ha("switch.b", T0 + timedelta(seconds=30)), now=T0 + timedelta(seconds=30))

    third = T0 + timedelta(seconds=90)
    engine.on_ha_event(_ha("switch.c", third), now=third)
    for group in engine.groups():
        for delta in group.reader_deltas:
            if delta.reader_id == "branch":
                assert delta.delta_w is None


# --------------------------------------------------------------------------- #
# One step, one group; separate deltas for a parent and its child
# --------------------------------------------------------------------------- #


def test_a_step_is_consumed_by_at_most_one_group(repo: EvidenceRepository) -> None:
    journal = StepJournal()
    matcher = _matcher(journal)
    engine = _engine(repo, matcher)
    _record(journal, _event("branch", T0, 250.0))

    first = engine.on_ha_event(_ha("switch.a", T0), now=T0)
    assert [d.reader_id for d in first.reader_deltas] == ["branch"]
    assert matcher.owner("evd-mev-branch-120000-250") == first.group_id

    # A later, unrelated change outside the window gets no delta at all.
    far = T0 + timedelta(seconds=400)
    other = engine.on_ha_event(_ha("switch.b", far), now=far)
    assert other.group_id != first.group_id
    assert other.reader_deltas == []
    assert [d.reader_id for d in first.reader_deltas] == ["branch"]


def test_a_parent_and_its_child_both_attach_as_separate_deltas(
    repo: EvidenceRepository,
) -> None:
    journal = StepJournal()
    matcher = _matcher(journal, cadence_s=30.0)
    topology = FakeTopology.from_tree(TREE)
    engine = _engine(repo, matcher, topology=topology)
    parent = _event("feed", T0, 500.0)
    child = _event("branch", T0 + timedelta(seconds=5), 480.0)
    _record(journal, parent)
    _record(journal, child)

    at = T0 + timedelta(seconds=20)
    group = engine.on_ha_event(_ha("switch.dishwasher", at), now=at)

    deltas = {d.reader_id: d.delta_w for d in group.reader_deltas}
    assert deltas == {"feed": pytest.approx(500.0), "branch": pytest.approx(480.0)}
    # Matching never merges them into one load and never drops either.
    assert len(group.reader_deltas) == 2


def test_re_offering_the_same_change_is_idempotent(repo: EvidenceRepository) -> None:
    journal = StepJournal()
    matcher = _matcher(journal)
    engine = _engine(repo, matcher)
    step = _event("branch", T0)
    _record(journal, step)
    event = _ha("switch.tv", T0 + timedelta(seconds=10))

    first = engine.on_ha_event(event, now=event.observed_at)
    second = engine.on_ha_event(event, now=event.observed_at)

    assert first.group_id == second.group_id
    assert len(second.reader_deltas) == 1
    assert len(second.sub_events) == 2  # one HA change + one reader step
    # The journal entry is never applied twice.
    assert len(engine.current(first.group_id).sub_events) == 2  # type: ignore[union-attr]


# --------------------------------------------------------------------------- #
# Late data: a new immutable revision
# --------------------------------------------------------------------------- #


def test_a_late_step_reopens_a_closed_ha_group_as_a_new_revision(
    repo: EvidenceRepository,
) -> None:
    journal = StepJournal()
    matcher = _matcher(journal, cadence_s=45.0)
    revised: list[Any] = []
    engine = _engine(repo, matcher, revised=revised)

    group = engine.on_ha_event(_ha("switch.dryer", T0), now=T0)
    assert group.status == EventGroupStatus.DETECTED
    # A slow reader (45 s cadence, confirm_s 20 s, two samples) confirms its
    # step well after the 60 s quiet period, so the HA-only group closes first.
    engine.tick(T0 + timedelta(seconds=DEFAULT_QUIET_S + 1))
    assert engine.current(group.group_id).status == EventGroupStatus.UNRESOLVED  # type: ignore[union-attr]
    stored_v1 = repo.latest_group(group.group_id)
    assert stored_v1 is not None and stored_v1.reader_deltas == []

    at = T0 + timedelta(seconds=110)
    step = _event("branch", T0 + timedelta(seconds=30))
    _record(journal, step, received_at=at)
    engine.on_reader_step(step, now=at, evidence_id="evd-late")

    live = engine.current(group.group_id)
    assert live is not None
    assert live.revision == stored_v1.revision + 1
    assert "late_data" in live.grouping_reasons
    assert [d.reader_id for d in live.reader_deltas] == ["branch"]
    assert live.reader_deltas[0].delta_w == pytest.approx(220.0)
    assert [g.group_id for g in revised] == [group.group_id]
    # The prior revision is immutable and still holds no watts.
    prior = repo.group_revision(group.group_id, stored_v1.revision)
    assert prior is not None
    assert prior.reader_deltas == []
    assert prior.model_dump_json() == stored_v1.model_dump_json()
    # And the new revision is what the store now serves.
    assert repo.latest_group(group.group_id).model_dump_json() == live.model_dump_json()


def test_a_late_step_is_not_applied_twice(repo: EvidenceRepository) -> None:
    journal = StepJournal()
    matcher = _matcher(journal, cadence_s=45.0)
    engine = _engine(repo, matcher)
    group = engine.on_ha_event(_ha("switch.pump", T0), now=T0)
    engine.tick(T0 + timedelta(seconds=DEFAULT_QUIET_S + 1))

    step = _event("branch", T0 + timedelta(seconds=30))
    _record(journal, step, received_at=T0 + timedelta(seconds=100))
    at = T0 + timedelta(seconds=110)
    first = engine.on_reader_step(step, now=at, evidence_id="evd-once")
    second = engine.on_reader_step(step, now=at, evidence_id="evd-once")

    assert first.revision == second.revision
    assert len(second.reader_deltas) == 1
    assert len([s for s in second.sub_events if s.ref.kind == "event_evidence"]) == 1
    assert engine.current(group.group_id).revision == first.revision  # type: ignore[union-attr]


# --------------------------------------------------------------------------- #
# Skew, response delay and the topology rule
# --------------------------------------------------------------------------- #


def test_a_skewed_step_is_matched_where_it_happened(repo: EvidenceRepository) -> None:
    journal = StepJournal()
    matcher = _matcher(journal)
    engine = _engine(repo, matcher)
    # Stamped [T0, T0+5] but the monitor's clock is 12 s ahead: the change
    # physically happened at T0-12.
    step = _event("branch", T0, flags=(QualityFlag.CLOCK_SKEW_FUTURE,))
    _record(journal, step, skew_s=12.0, received_at=T0)

    at = T0 - timedelta(seconds=11)
    group = engine.on_ha_event(_ha("switch.fan", at), now=at)
    assert [d.reader_id for d in group.reader_deltas] == ["branch"]
    assert group.reader_deltas[0].delta_w == pytest.approx(220.0)


def test_a_declared_response_delay_extends_the_late_side_only(repo: EvidenceRepository) -> None:
    journal = StepJournal()
    plain = _matcher(journal, cadence_s=15.0)
    delayed = _matcher(journal, cadence_s=15.0, response_delay_s=180.0)
    step = _event("branch", T0 + timedelta(seconds=120))
    _record(journal, step)

    # Plain: the step is outside the pre-event side of the window.
    assert plain.window_for("branch", T0).contains(step.onset_lo, step.onset_hi) is False
    assert delayed.window_for("branch", T0).contains(step.onset_lo, step.onset_hi) is True

    engine = _engine(repo, delayed)
    group = engine.on_ha_event(_ha("switch.heater", T0), now=T0)
    assert [d.reader_id for d in group.reader_deltas] == ["branch"]


def test_matching_never_promotes_a_topology_edge(repo: EvidenceRepository) -> None:
    journal = StepJournal()
    matcher = _matcher(journal, cadence_s=30.0)
    topology = FakeTopology.from_tree(TREE)
    before = topology.edges()
    engine = _engine(repo, matcher, topology=topology)
    _record(journal, _event("feed", T0, 500.0))
    _record(journal, _event("branch", T0 + timedelta(seconds=3), 480.0))

    at = T0 + timedelta(seconds=15)
    group = engine.on_ha_event(_ha("switch.kettle", at), now=at)
    assert topology.edges() == before
    assert not any(reason.startswith("topology") for reason in group.grouping_reasons)
    # The topology view is the only topology dependency: no promotion path.
    assert not hasattr(engine, "promote")


def test_a_reader_without_observed_cadence_uses_the_configured_default(
    repo: EvidenceRepository,
) -> None:
    journal = StepJournal()
    matcher = _matcher(journal, cadence_s=None)
    engine = _engine(repo, matcher)
    step = _event("branch", T0)
    _record(journal, step)

    window = matcher.window_for("branch", T0)
    assert window.cadence_source == CADENCE_SOURCE_DEFAULT
    assert window.cadence_s == pytest.approx(15.7)
    assert window.pre_s > 0.0

    at = T0 + timedelta(seconds=20)
    group = engine.on_ha_event(_ha("switch.lamp", at), now=at)
    assert [d.reader_id for d in group.reader_deltas] == ["branch"]


def test_the_window_grows_with_the_observed_cadence() -> None:
    """The matcher's window is the cadence-aware one, not a fixed constant."""
    journal = StepJournal()
    fast = _matcher(journal, cadence_s=10.0)
    slow = _matcher(journal, cadence_s=45.0)
    fast_window = fast.window_for("branch", T0)
    slow_window = slow.window_for("branch", T0)
    assert slow_window.pre_s > fast_window.pre_s
    assert slow_window.pre_s > 5.0
    # The fixed grouping tolerance is not the whole story any more.
    assert fast_window.pre_s != pytest.approx(5.0)


def test_the_window_is_the_documented_cadence_formula() -> None:
    journal = StepJournal()
    matcher = _matcher(journal, cadence_s=15.0)
    window = matcher.window_for("branch", T0)
    expected = cadence_aware_window(
        T0,
        cadence=ResolvedCadence(15.0, CADENCE_SOURCE_OBSERVED, 5),
        confirm_s=20.0,
        confirm_samples=2,
        config=TIGHT,
    )
    assert (window.pre_s, window.post_s) == (expected.pre_s, expected.post_s)


# --------------------------------------------------------------------------- #
# An ambiguity correction must reach inference
# --------------------------------------------------------------------------- #


def test_competing_event_turns_the_first_groups_attribution_into_a_revision_delivered_to_inference(
    repo: EvidenceRepository,
) -> None:
    """A first-come numeric attribution corrected to ambiguous is a revision.

    Group A was handed to inference with the step's watts.  When group B
    appears and the step is ambiguous, A's content changes (``delta_w`` becomes
    ``None``, ``missing``) and the stored revision is bumped.  Inference must be
    told: otherwise the published result for A keeps the watts forever, which
    is exactly the first-come attribution the ambiguity rule forbids.
    """
    journal = StepJournal()
    matcher = _matcher(journal, cadence_s=60.0)
    revised: list[Any] = []
    engine = _engine(repo, matcher, revised=revised)
    _record(journal, _event("branch", T0, 300.0))

    early = T0 - timedelta(seconds=40)
    first = engine.on_ha_event(_ha("switch.a", early), now=early)
    assert first.reader_deltas[0].delta_w == pytest.approx(300.0)

    late = T0 + timedelta(seconds=40)
    engine.on_ha_event(_ha("switch.b", late), now=late)

    corrected = [g for g in revised if g.group_id == first.group_id]
    assert corrected, "the corrected first group was never re-delivered"
    assert corrected[-1].revision > first.revision
    delta = next(d for d in corrected[-1].reader_deltas if d.reader_id == "branch")
    assert delta.delta_w is None
    assert delta.completeness == "missing"
    assert "ambiguous_step" in corrected[-1].grouping_reasons


def test_a_second_step_for_the_same_reader_in_the_window_is_ambiguous_too(
    repo: EvidenceRepository,
) -> None:
    """Sequential arrival must reach the same verdict as both-at-once.

    The journal normally learns about a second physical step *after* the group
    already holds the first one.  Attaching it as a second complete delta would
    silently attribute two steps of one reader to one group; the ambiguity rule
    says one reader contributes one justified absence (never a pick).
    """
    journal = StepJournal()
    matcher = _matcher(journal, cadence_s=60.0)
    engine = _engine(repo, matcher)

    first = _event("branch", T0, 180.0)
    _record(journal, first)
    group = engine.on_ha_event(_ha("switch.kettle", T0), now=T0)
    assert [d.delta_w for d in group.reader_deltas if d.reader_id == "branch"] == [pytest.approx(180.0)]

    second = _event("branch", T0 + timedelta(seconds=30), 420.0)
    _record(journal, second, received_at=T0 + timedelta(seconds=60))
    revised = engine.on_reader_step(
        second, now=T0 + timedelta(seconds=60), evidence_id="evd-second"
    )

    assert "ambiguous_step" in revised.grouping_reasons
    branch = [d for d in revised.reader_deltas if d.reader_id == "branch"]
    assert len(branch) == 1
    assert branch[0].delta_w is None
    assert branch[0].completeness == "missing"
    assert all(d.delta_w != 0.0 for d in revised.reader_deltas)
    # Both steps stay visible as sub-events (the widened envelope).
    refs = {s.ref.id for s in revised.sub_events if s.ref.kind == "event_evidence"}
    assert refs == {f"evd-{first.event_id}", "evd-second"}

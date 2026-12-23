"""Item 23 regressions: numeric reader deltas must survive ambiguity scoping.

The live install showed event groups whose ``reader_step`` sub-events cite
``event_evidence`` rows with measured watts while the group's
``reader_deltas`` were all ``missing``.  The ambiguity machinery was global and
sticky: one contended step poisoned every later use of it, a reader marked
ambiguous never got another numeric step, and closed groups were rewritten when
an unrelated later event contested an old step.

These tests pin the scoped rules:

* a clean single step + HA change keeps its numeric delta, sigma and
  evidence_ref through persistence;
* a journal-matched step carries the journal's numeric delta;
* a multi-step reader is one justified ``None`` (never 0, never a pick) and an
  ambiguity-only group is never CONFIRMED;
* contention is scoped to the step/reader pair; unrelated readers in the same
  group keep numeric deltas;
* a closed group is immutable to later contention (no new revision, no revert);
* a late revision still carries numeric data and turns ambiguous when a second
  step of the same reader joins its window;
* the stored ``reader_deltas_json`` round-trips sigma_w and evidence_ref.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from wattmosaic_engine.contracts import (
    EventGroupStatus,
    HAEvent,
    MeasurementEvent,
    StepClass,
    VersionTriple,
)
from wattmosaic_engine.realtime.grouping import (
    DEFAULT_QUIET_S,
    GroupConfig,
    GroupingEngine,
)
from wattmosaic_engine.realtime.step_journal import (
    LagWindowConfig,
    StepJournal,
)
from wattmosaic_engine.realtime.step_matching import StepMatcher
from wattmosaic_engine.storage.database import Database
from wattmosaic_engine.storage.repositories.evidence import EvidenceRepository
from wattmosaic_engine.synchronization.aligner import (
    CADENCE_SOURCE_OBSERVED,
    ResolvedCadence,
)

T0 = datetime(2026, 12, 22, 12, 0, 0, tzinfo=UTC)
VERSIONS = VersionTriple(
    topology_version_id="topo-1", mapping_version_id="map-1", model_set_id="mset-x"
)
TIGHT = LagWindowConfig(
    floor_s=5.0, cadence_factor=1.0, skew_budget_s=0.0, max_half_window_s=900.0
)


def _ha(entity: str, at: datetime) -> HAEvent:
    return HAEvent.make(
        entity_id=entity,
        observed_at=at,
        received_at=at,
        from_state="off",
        to_state="on",
        linked=True,
    )


def _step(
    reader: str,
    at: datetime,
    delta_w: float = 220.0,
    *,
    sigma_w: float = 2.5,
    width_s: float = 5.0,
    event_id: str | None = None,
) -> MeasurementEvent:
    return MeasurementEvent(
        event_id=event_id or f"mev-{reader}-{at.strftime('%H%M%S')}-{int(delta_w)}",
        reader_id=reader,
        delta_w=delta_w,
        sigma_w=sigma_w,
        z_score=9.0,
        step_class=StepClass.SUSTAINED,
        onset_lo=at,
        onset_hi=at + timedelta(seconds=width_s),
        pre_level_w=100.0,
        post_level_w=100.0 + delta_w,
        quality_score=0.9,
        detected_at=at + timedelta(seconds=width_s + 20),
    )


def _matcher(journal: StepJournal, *, cadence_s: float = 30.0) -> StepMatcher:
    return StepMatcher(
        journal,
        cadence=(lambda reader: ResolvedCadence(cadence_s, CADENCE_SOURCE_OBSERVED, 5)),
        config=TIGHT,
        confirm_s=20.0,
        confirm_samples=2,
        default_cadence_s=cadence_s,
    )


def _record(journal: StepJournal, event: MeasurementEvent, evidence_id: str | None = None) -> None:
    journal.record(
        reader_id=event.reader_id,
        onset_lo=event.onset_lo,
        onset_hi=event.onset_hi,
        delta_w=event.delta_w,
        sigma_w=event.sigma_w,
        evidence_id=evidence_id or f"evd-{event.event_id}",
        event=event,
        received_at=event.onset_lo,
    )


@pytest.fixture()
def repo(tmp_path: Any) -> EvidenceRepository:
    return EvidenceRepository(Database(tmp_path / "deltas.db"))


def _engine(
    repo: EvidenceRepository,
    matcher: StepMatcher | None,
    *,
    ready: list[Any] | None = None,
    revised: list[Any] | None = None,
    config: GroupConfig | None = None,
) -> GroupingEngine:
    return GroupingEngine(
        versions=VERSIONS,
        repository=repo,
        step_matcher=matcher,
        on_ready=ready.append if ready is not None else None,
        on_revised=revised.append if revised is not None else None,
        config=config,
    )


# --------------------------------------------------------------------------- #
# Clean numeric paths
# --------------------------------------------------------------------------- #


def test_reader_step_then_ha_event_keeps_numeric_delta_through_persistence(
    repo: EvidenceRepository,
) -> None:
    journal = StepJournal()
    matcher = _matcher(journal)
    ready: list[Any] = []
    engine = _engine(repo, matcher, ready=ready)
    step = _step("lights_ct1", T0, 42.5, sigma_w=1.75)
    _record(journal, step, evidence_id="evd-lights-1")

    engine.on_reader_step(step, now=T0, evidence_id="evd-lights-1")
    group = engine.on_ha_event(_ha("light.pot_lights", T0 + timedelta(seconds=20)), now=T0 + timedelta(seconds=20))

    deltas = [d for d in group.reader_deltas if d.reader_id == "lights_ct1"]
    assert len(deltas) == 1
    assert deltas[0].delta_w == pytest.approx(42.5)
    assert deltas[0].sigma_w == pytest.approx(1.75)
    assert deltas[0].completeness == "complete"
    assert deltas[0].evidence_ref is not None
    assert deltas[0].evidence_ref.id == "evd-lights-1"
    assert ready, "a group with numeric reader evidence must be delivered for inference"
    assert ready[-1].reader_deltas[0].delta_w == pytest.approx(42.5)

    stored = repo.latest_group(group.group_id)
    assert stored is not None
    assert [(d.reader_id, d.delta_w, d.sigma_w, d.evidence_ref.id) for d in stored.reader_deltas] == [
        ("lights_ct1", pytest.approx(42.5), pytest.approx(1.75), "evd-lights-1")
    ]


def test_journal_matched_step_attaches_its_numeric_delta(repo: EvidenceRepository) -> None:
    journal = StepJournal()
    matcher = _matcher(journal)
    engine = _engine(repo, matcher)
    # HA change first, then the reader's step arrives from the journal.
    group = engine.on_ha_event(_ha("light.pot_lights", T0), now=T0)
    step = _step("lights_ct1", T0 + timedelta(seconds=25), -12.25, sigma_w=0.9)
    _record(journal, step, evidence_id="evd-lights-journal")

    joined = engine.on_reader_step(
        step, now=T0 + timedelta(seconds=60), evidence_id="evd-lights-journal"
    )

    assert joined.group_id == group.group_id
    (delta,) = [d for d in joined.reader_deltas if d.reader_id == "lights_ct1"]
    assert delta.delta_w == pytest.approx(-12.25)
    assert delta.sigma_w == pytest.approx(0.9)
    assert delta.completeness == "complete"
    assert delta.evidence_ref is not None and delta.evidence_ref.id == "evd-lights-journal"


def test_reader_deltas_json_round_trips_sigma_and_evidence_ref(
    repo: EvidenceRepository,
) -> None:
    journal = StepJournal()
    matcher = _matcher(journal)
    engine = _engine(repo, matcher)
    step = _step("lights_ct1", T0, 33.0, sigma_w=3.25)
    _record(journal, step, evidence_id="evd-round-trip")
    engine.on_reader_step(step, now=T0, evidence_id="evd-round-trip")
    group = engine.on_ha_event(_ha("light.pot_lights", T0 + timedelta(seconds=10)), now=T0 + timedelta(seconds=10))

    ticked = engine.tick(T0 + timedelta(seconds=DEFAULT_QUIET_S + 30))
    assert group.group_id in {g.group_id for g in ticked}
    stored = repo.latest_group(group.group_id)
    assert stored is not None
    assert stored.status == EventGroupStatus.CONFIRMED

    with repo._conn:  # noqa: SLF001 - verify the actual stored JSON columns
        row = repo._conn.execute(  # noqa: SLF001
            "SELECT reader_deltas_json FROM event_groups WHERE group_id=? AND revision=?",
            (group.group_id, stored.revision),
        ).fetchone()
    assert row is not None
    raw = json.loads(row[0])
    assert raw[0]["delta_w"] == pytest.approx(33.0)
    assert raw[0]["sigma_w"] == pytest.approx(3.25)
    assert raw[0]["evidence_ref"] == {"kind": "event_evidence", "id": "evd-round-trip"}
    assert stored.reader_deltas[0].sigma_w == pytest.approx(3.25)
    assert stored.reader_deltas[0].evidence_ref is not None
    assert stored.reader_deltas[0].evidence_ref.id == "evd-round-trip"


# --------------------------------------------------------------------------- #
# Ambiguity stays honest and scoped
# --------------------------------------------------------------------------- #


def test_ambiguous_multi_step_reader_is_one_justified_null_and_never_confirmed(
    repo: EvidenceRepository,
) -> None:
    journal = StepJournal()
    matcher = _matcher(journal)
    ready: list[Any] = []
    engine = _engine(repo, matcher, ready=ready)
    first = _step("lights_ct1", T0 - timedelta(seconds=10), 20.0)
    second = _step("lights_ct1", T0 + timedelta(seconds=10), 80.0)
    _record(journal, first)
    _record(journal, second)

    group = engine.on_ha_event(_ha("light.pot_lights", T0), now=T0)
    assert "ambiguous_step" in group.grouping_reasons
    branch = [d for d in group.reader_deltas if d.reader_id == "lights_ct1"]
    assert len(branch) == 1
    assert branch[0].delta_w is None
    assert branch[0].completeness == "missing"
    assert branch[0].sigma_w is None
    assert not ready, "an ambiguity-only group has no numeric solve to deliver"
    refs = {s.ref.id for s in group.sub_events if s.ref.kind == "event_evidence"}
    assert refs == {f"evd-{first.event_id}", f"evd-{second.event_id}"}

    changed = engine.tick(T0 + timedelta(seconds=DEFAULT_QUIET_S + 30))
    live = engine.current(group.group_id)
    assert live is not None
    assert live.status == EventGroupStatus.UNRESOLVED
    assert changed and changed[0].status == EventGroupStatus.UNRESOLVED
    stored = repo.latest_group(group.group_id)
    assert stored is not None and stored.status == EventGroupStatus.UNRESOLVED
    assert all(d.delta_w is None for d in stored.reader_deltas)


def test_ambiguity_on_one_reader_does_not_suppress_another_readers_numeric_delta(
    repo: EvidenceRepository,
) -> None:
    journal = StepJournal()
    matcher = _matcher(journal)
    engine = _engine(repo, matcher)
    _record(journal, _step("lights_ct1", T0 - timedelta(seconds=10), 20.0))
    _record(journal, _step("lights_ct1", T0 + timedelta(seconds=10), 80.0))
    other = _step("lights_ct2", T0, -29.5, sigma_w=1.0)
    _record(journal, other, evidence_id="evd-lights-2")

    group = engine.on_ha_event(_ha("light.pot_lights", T0), now=T0)
    by_reader = {}
    for delta in group.reader_deltas:
        by_reader.setdefault(delta.reader_id, []).append(delta)
    assert [d.delta_w for d in by_reader["lights_ct1"]] == [None]
    assert [d.delta_w for d in by_reader["lights_ct2"]] == [pytest.approx(-29.5)]
    assert by_reader["lights_ct2"][0].evidence_ref is not None
    assert by_reader["lights_ct2"][0].evidence_ref.id == "evd-lights-2"


def test_closed_group_is_not_rewritten_by_later_contention(
    repo: EvidenceRepository,
) -> None:
    journal = StepJournal()
    matcher = _matcher(journal)
    engine = _engine(repo, matcher)
    step = _step("lights_ct1", T0, 300.0, sigma_w=1.0)
    _record(journal, step, evidence_id="evd-closed")

    first = engine.on_ha_event(_ha("light.a", T0), now=T0)
    assert [d.delta_w for d in first.reader_deltas if d.reader_id == "lights_ct1"] == [pytest.approx(300.0)]
    engine.tick(T0 + timedelta(seconds=DEFAULT_QUIET_S + 1))
    closed = repo.latest_group(first.group_id)
    assert closed is not None and closed.status == EventGroupStatus.CONFIRMED
    before = closed.model_dump_json()

    # A later unrelated change inside the cadence window contends for the step.
    later = T0 + timedelta(seconds=120)
    engine.on_ha_event(_ha("light.b", later), now=later)

    after = repo.latest_group(first.group_id)
    assert after is not None
    assert after.revision == closed.revision
    assert after.model_dump_json() == before
    assert [d.delta_w for d in after.reader_deltas if d.reader_id == "lights_ct1"] == [pytest.approx(300.0)]


def test_late_step_revision_keeps_numeric_values_and_becomes_ambiguous_on_a_second_step(
    repo: EvidenceRepository,
) -> None:
    journal = StepJournal()
    matcher = _matcher(journal)
    revised: list[Any] = []
    engine = _engine(repo, matcher, revised=revised)
    group = engine.on_ha_event(_ha("light.pot_lights", T0), now=T0)
    engine.tick(T0 + timedelta(seconds=DEFAULT_QUIET_S + 1))

    first = _step("lights_ct1", T0 + timedelta(seconds=20), 55.0, sigma_w=1.5)
    _record(journal, first, evidence_id="evd-late-1")
    live = engine.on_reader_step(
        first, now=T0 + timedelta(seconds=110), evidence_id="evd-late-1"
    )
    # The closed group was reopened as a revision with numeric values.
    assert live.group_id == group.group_id
    (delta,) = [d for d in live.reader_deltas if d.reader_id == "lights_ct1"]
    assert delta.delta_w == pytest.approx(55.0)
    assert delta.sigma_w == pytest.approx(1.5)
    assert delta.evidence_ref is not None and delta.evidence_ref.id == "evd-late-1"

    # A second step of the same reader still inside its window is ambiguous,
    # even on the late/revision path.
    second = _step("lights_ct1", T0 + timedelta(seconds=25), 95.0, sigma_w=1.5)
    _record(journal, second, evidence_id="evd-late-2")
    latest = engine.on_late_reader_step(
        second,
        now=T0 + timedelta(seconds=130),
        target_group_id=group.group_id,
        evidence_id="evd-late-2",
    )
    assert latest is not None
    assert "ambiguous_step" in latest.grouping_reasons
    deltas = [d for d in latest.reader_deltas if d.reader_id == "lights_ct1"]
    assert len(deltas) == 1
    assert deltas[0].delta_w is None
    assert deltas[0].completeness == "missing"
    assert all(d.delta_w != 0.0 for d in latest.reader_deltas)
    refs = {s.ref.id for s in latest.sub_events if s.ref.kind == "event_evidence"}
    assert refs == {"evd-late-1", "evd-late-2"}


def test_competing_ha_groups_both_become_ambiguous_and_neither_picks(repo: EvidenceRepository) -> None:
    journal = StepJournal()
    matcher = _matcher(journal, cadence_s=60.0)
    revised: list[Any] = []
    engine = _engine(repo, matcher, revised=revised)
    step = _step("lights_ct1", T0, 300.0, sigma_w=1.0)
    _record(journal, step, evidence_id="evd-competing")

    early = T0 - timedelta(seconds=40)
    first = engine.on_ha_event(_ha("switch.a", early), now=early)
    assert [d.delta_w for d in first.reader_deltas if d.reader_id == "lights_ct1"] == [pytest.approx(300.0)]

    late = T0 + timedelta(seconds=40)
    second = engine.on_ha_event(_ha("switch.b", late), now=late)
    assert second.group_id != first.group_id
    for group in (engine.current(first.group_id), second):
        assert group is not None
        delta = next(d for d in group.reader_deltas if d.reader_id == "lights_ct1")
        assert delta.delta_w is None
        assert delta.completeness == "missing"
        assert "ambiguous_step" in group.grouping_reasons
    corrected = [g for g in revised if g.group_id == first.group_id]
    assert corrected and corrected[-1].revision > first.revision
    assert [d.delta_w for d in corrected[-1].reader_deltas if d.reader_id == "lights_ct1"] == [None]


def test_an_ambiguous_step_is_not_attributed_to_a_later_unrelated_group_either(
    repo: EvidenceRepository,
) -> None:
    journal = StepJournal()
    matcher = _matcher(journal, cadence_s=60.0)
    engine = _engine(repo, matcher)
    _record(journal, _step("lights_ct1", T0, 300.0, sigma_w=1.0))
    engine.on_ha_event(_ha("switch.a", T0 - timedelta(seconds=30)), now=T0 - timedelta(seconds=30))
    engine.on_ha_event(_ha("switch.b", T0 + timedelta(seconds=30)), now=T0 + timedelta(seconds=30))

    third = engine.on_ha_event(_ha("switch.c", T0 + timedelta(seconds=90)), now=T0 + timedelta(seconds=90))
    for delta in third.reader_deltas:
        if delta.reader_id == "lights_ct1":
            assert delta.delta_w is None


def test_evicting_a_closed_group_releases_its_step_claims(repo: EvidenceRepository) -> None:
    journal = StepJournal()
    matcher = _matcher(journal, cadence_s=30.0)
    engine = _engine(
        repo,
        matcher,
        config=GroupConfig(quiet_s=0.0, retain_closed_s=10.0),
    )
    step = _step("lights_ct1", T0, 50.0, sigma_w=1.0)
    _record(journal, step, evidence_id="evd-evict")
    group = engine.on_ha_event(_ha("light.a", T0), now=T0)
    assert matcher.owner("evd-evict") == group.group_id
    engine.tick(T0 + timedelta(seconds=5))
    engine.tick(T0 + timedelta(seconds=10))
    assert engine.current(group.group_id) is not None
    assert engine.current(group.group_id).status == EventGroupStatus.CONFIRMED
    engine.tick(T0 + timedelta(seconds=25))
    assert engine.current(group.group_id) is None
    assert matcher.owner("evd-evict") is None


def test_content_key_ignores_incidental_ordering() -> None:
    from wattmosaic_engine.contracts import EventGroup, ReaderDelta
    from wattmosaic_engine.realtime.grouping import build_ha_sub_event

    sub_a = build_ha_sub_event(_ha("light.a", T0))
    sub_b = build_ha_sub_event(_ha("light.b", T0 + timedelta(seconds=1)))
    delta_a = ReaderDelta(reader_id="ct_a", delta_w=10.0, sigma_w=1.0, completeness="complete")
    delta_b = ReaderDelta(reader_id="ct_b", delta_w=-5.0, sigma_w=2.0, completeness="complete")
    g1 = EventGroup(
        group_id="grp-x", revision=1, status=EventGroupStatus.MATCHING, opened_at=T0,
        sub_events=[sub_a, sub_b], reader_deltas=[delta_a, delta_b], versions=VERSIONS,
    )
    g2 = g1.model_copy(update={"sub_events": [sub_b, sub_a], "reader_deltas": [delta_b, delta_a]})
    assert GroupingEngine._content_key(g1) == GroupingEngine._content_key(g2)  # noqa: SLF001

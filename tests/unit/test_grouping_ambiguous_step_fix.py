"""Item 23: ambiguity must stay scoped and must not wipe real numeric deltas.

Failing-first regressions for the 2026-12-25 owner light-off run:

* (i) rev11->12: a group holding one numeric unique reader step must not have
  that delta wiped to ``None``/``missing`` by a later unrelated group offering
  the same step/candidate (identical sub-events, no new evidence);
* (ii) ``StepMatcher.is_ambiguous`` is group-scoped: group A's ambiguity mark
  does not poison group B's step;
* (iii) distinct reader-only targets around one HA event (different readers'
  separate steps) are not all marked ``ambiguous_step``;
* (iv) relevance filter: an unrelated reader step is neither claimed nor
  poisoned; a linked reader (device -> mapping -> own reader + structural
  ancestors) attaches its numeric delta;
* the shared lighting CT keeps the real ``event_evidence`` numeric delta
  (owner fixture: ``lights_ct2 -516.244 W``, sigma 1.0, complete, with its
  evidence ref) while absent links / retired-only edges are never treated as
  an active scope and never invent a number.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from wattmosaic_engine.contracts import (
    EventGroupStatus,
    HAEvent,
    MeasurementEvent,
    StepClass,
    VersionTriple,
)
from wattmosaic_engine.realtime.grouping import DEFAULT_QUIET_S, GroupingEngine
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

from tests.support.fakes import FakeMapping, FakeTopology

T0 = datetime(2026, 12, 25, 4, 27, 0, tzinfo=UTC)
VERSIONS = VersionTriple(
    topology_version_id="topo-1", mapping_version_id="map-1", model_set_id="mset-1"
)
TIGHT = LagWindowConfig(
    floor_s=5.0, cadence_factor=1.0, skew_budget_s=0.0, max_half_window_s=900.0
)
TREE = {"main_panel": {"lights_ct1": {}, "lights_ct2": {}, "other_ct": {}}}


def _ha(entity: str, at: datetime, *, linked: bool = True) -> HAEvent:
    return HAEvent.make(
        entity_id=entity,
        observed_at=at,
        received_at=at,
        from_state="on",
        to_state="off",
        linked=linked,
    )


def _step(
    reader: str,
    at: datetime,
    delta_w: float = 220.0,
    *,
    sigma_w: float = 2.0,
    width_s: float = 3.0,
    evidence_id: str | None = None,
) -> tuple[MeasurementEvent, str]:
    event = MeasurementEvent(
        event_id=f"mev-{reader}-{at.strftime('%H%M%S%f')}-{int(delta_w)}",
        reader_id=reader,
        delta_w=delta_w,
        sigma_w=sigma_w,
        z_score=9.0,
        step_class=StepClass.SUSTAINED,
        onset_lo=at,
        onset_hi=at + timedelta(seconds=width_s),
        pre_level_w=500.0,
        post_level_w=500.0 + delta_w,
        quality_score=0.9,
        detected_at=at + timedelta(seconds=width_s + 20),
    )
    return event, evidence_id or f"evd-{event.event_id}"


def _matcher(journal: StepJournal, *, cadence_s: float = 60.0) -> StepMatcher:
    return StepMatcher(
        journal,
        cadence=lambda reader: ResolvedCadence(cadence_s, CADENCE_SOURCE_OBSERVED, 5),
        config=TIGHT,
        confirm_s=20.0,
        confirm_samples=2,
        default_cadence_s=cadence_s,
    )


def _record(
    journal: StepJournal,
    event: MeasurementEvent,
    evidence_id: str,
    *,
    received_at: datetime | None = None,
) -> None:
    journal.record(
        reader_id=event.reader_id,
        onset_lo=event.onset_lo,
        onset_hi=event.onset_hi,
        delta_w=event.delta_w,
        sigma_w=event.sigma_w,
        evidence_id=evidence_id,
        event=event,
        received_at=received_at or event.onset_lo,
    )


@pytest.fixture()
def repo(tmp_path: Any) -> EvidenceRepository:
    return EvidenceRepository(Database(tmp_path / "item23.db"))


def _engine(
    repo: EvidenceRepository,
    matcher: StepMatcher | None,
    *,
    topology: Any | None = None,
    mapping: Any | None = None,
    links: dict[str, tuple[tuple[str, str], ...]] | None = None,
    ready: list[Any] | None = None,
    revised: list[Any] | None = None,
) -> GroupingEngine:
    def resolve(entity_id: str, at: datetime) -> tuple[tuple[str, str], ...]:
        return (links or {}).get(entity_id, ())

    kwargs: dict[str, Any] = {
        "versions": VERSIONS,
        "repository": repo,
        "topology": topology,
        "step_matcher": matcher,
        "on_ready": ready.append if ready is not None else None,
        "on_revised": revised.append if revised is not None else None,
    }
    if mapping is not None:
        kwargs["mapping"] = mapping
        kwargs["link_resolver"] = resolve
    return GroupingEngine(**kwargs)


def _relevance() -> tuple[FakeTopology, FakeMapping, dict[str, tuple[tuple[str, str], ...]]]:
    topology = FakeTopology.from_tree(TREE)
    mapping = FakeMapping.from_pairs(
        {
            ("device", "theater_pot"): "lights_ct1",
            ("device", "strip_lights"): "lights_ct2",
            ("device", "unrelated_plug"): "other_ct",
        }
    )
    links = {
        "light.theater_pot": (("device", "theater_pot"),),
        "light.strip_lights": (("device", "strip_lights"),),
        "switch.unrelated_plug": (("device", "unrelated_plug"),),
    }
    return topology, mapping, links


# --------------------------------------------------------------------------- #
# (i) rev11 -> rev12: no numeric wipe without new evidence
# --------------------------------------------------------------------------- #


def test_later_unrelated_group_does_not_wipe_existing_numeric_delta(
    repo: EvidenceRepository,
) -> None:
    journal = StepJournal()
    matcher = _matcher(journal)
    topology, mapping, links = _relevance()
    ready: list[Any] = []
    revised: list[Any] = []
    engine = _engine(
        repo, matcher, topology=topology, mapping=mapping, links=links,
        ready=ready, revised=revised,
    )
    step, evd = _step("lights_ct2", T0 - timedelta(seconds=30), -516.244, sigma_w=1.0)
    _record(journal, step, evd)

    # Group A (strip lights -> lights_ct2): one unique numeric step.
    group_a = engine.on_ha_event(_ha("light.strip_lights", T0), now=T0)
    (delta_a,) = [d for d in group_a.reader_deltas if d.reader_id == "lights_ct2"]
    assert delta_a.delta_w == pytest.approx(-516.244)
    assert delta_a.sigma_w == pytest.approx(1.0)
    assert delta_a.completeness == "complete"
    assert delta_a.evidence_ref is not None and delta_a.evidence_ref.id == evd
    revision_before = engine.current(group_a.group_id).revision
    subs_before = [s.model_dump() for s in engine.current(group_a.group_id).sub_events]

    # A later unrelated group (unrelated plug -> other_ct) changes near the same
    # cadence window.  It must not contest or rewrite A's lights_ct2 delta.
    later = T0 + timedelta(seconds=20)
    group_b = engine.on_ha_event(_ha("switch.unrelated_plug", later), now=later)
    assert group_b.group_id != group_a.group_id

    live_a = engine.current(group_a.group_id)
    assert live_a is not None
    assert "ambiguous_step" not in live_a.grouping_reasons
    (delta_a2,) = [d for d in live_a.reader_deltas if d.reader_id == "lights_ct2"]
    assert delta_a2.delta_w == pytest.approx(-516.244)
    assert delta_a2.sigma_w == pytest.approx(1.0)
    assert delta_a2.completeness == "complete"
    assert delta_a2.evidence_ref is not None and delta_a2.evidence_ref.id == evd
    assert [s.model_dump() for s in live_a.sub_events] == subs_before
    assert live_a.revision == revision_before
    assert not any(g.group_id == group_a.group_id for g in revised)
    # B never claims the unrelated reader step.
    assert matcher.owner(evd) == group_a.group_id
    assert all(d.reader_id != "lights_ct2" for d in group_b.reader_deltas)


# --------------------------------------------------------------------------- #
# (ii) group-scoped is_ambiguous
# --------------------------------------------------------------------------- #


def test_is_ambiguous_is_group_scoped(repo: EvidenceRepository) -> None:
    journal = StepJournal()
    matcher = _matcher(journal)
    step, evd = _step("lights_ct2", T0, -50.0)
    _record(journal, step, evd)
    matcher.mark_ambiguous([evd], "grp-a")

    assert matcher.is_ambiguous(evd, "grp-a") is True
    assert matcher.is_ambiguous(evd, "grp-b") is False
    # The legacy single-argument call still reports that *some* group marked it.
    assert matcher.is_ambiguous(evd) is True

    # Group B can still attach the step numerically; group A's mark is not a
    # global poison.
    engine = _engine(repo, matcher)
    group_b = engine.on_ha_event(_ha("light.strip_lights", T0), now=T0)
    deltas = [d for d in group_b.reader_deltas if d.reader_id == "lights_ct2"]
    assert len(deltas) == 1
    assert deltas[0].delta_w == pytest.approx(-50.0)
    assert deltas[0].completeness == "complete"


def test_ambiguity_marked_for_one_group_does_not_poison_another_groups_step(
    repo: EvidenceRepository,
) -> None:
    journal = StepJournal()
    matcher = _matcher(journal)
    topology, mapping, links = _relevance()
    engine = _engine(repo, matcher, topology=topology, mapping=mapping, links=links)
    # Group A is genuinely ambiguous: two steps of its own reader in one window.
    first, evd1 = _step("lights_ct1", T0 - timedelta(seconds=10), 20.0)
    second, evd2 = _step("lights_ct1", T0 + timedelta(seconds=10), 80.0)
    _record(journal, first, evd1)
    _record(journal, second, evd2)
    group_a = engine.on_ha_event(_ha("light.theater_pot", T0), now=T0)
    assert "ambiguous_step" in group_a.grouping_reasons
    assert matcher.is_ambiguous(evd1, group_a.group_id) is True

    # Group B's separate reader step (same cadence window, different reader)
    # stays numeric.
    other, evd_other = _step("lights_ct2", T0 + timedelta(seconds=5), -12.5)
    _record(journal, other, evd_other)
    group_b = engine.on_ha_event(
        _ha("light.strip_lights", T0 + timedelta(seconds=30)),
        now=T0 + timedelta(seconds=30),
    )
    assert "ambiguous_step" not in group_b.grouping_reasons
    deltas_b = [d for d in group_b.reader_deltas if d.reader_id == "lights_ct2"]
    assert [d.delta_w for d in deltas_b] == [pytest.approx(-12.5)]
    assert deltas_b[0].completeness == "complete"
    assert deltas_b[0].evidence_ref is not None and deltas_b[0].evidence_ref.id == evd_other


# --------------------------------------------------------------------------- #
# (iii) distinct reader-only targets around one HA event
# --------------------------------------------------------------------------- #


def test_distinct_reader_only_targets_are_not_all_ambiguous(repo: EvidenceRepository) -> None:
    journal = StepJournal()
    matcher = _matcher(journal)
    engine = _engine(repo, matcher)
    step_a, evd_a = _step("lights_ct1", T0 - timedelta(seconds=1.5), 40.0, sigma_w=1.5)
    step_b, evd_b = _step("lights_ct2", T0 + timedelta(seconds=1.5), -25.0, sigma_w=1.0)
    _record(journal, step_a, evd_a, received_at=T0)
    _record(journal, step_b, evd_b, received_at=T0)
    # Deliberately explicit evidence ids that the journal does not know, so
    # each reader-only group holds its own distinct reader's step.
    engine.on_reader_step(step_a, now=T0, evidence_id="evd-only-ct1-not-journal")
    engine.on_reader_step(step_b, now=T0, evidence_id="evd-only-ct2-not-journal")
    reader_only = [g for g in engine.groups() if not any(
        s.ref.kind == "ha_event" for s in g.sub_events
    )]
    assert len(reader_only) == 2

    # The HA change is near both reader-only steps (different readers' own
    # separate steps): it must not mark both groups ambiguous.  It joins the
    # closest one; the other keeps its own numeric delta untouched.
    at = T0 + timedelta(seconds=0.1)
    joined = engine.on_ha_event(_ha("light.both_strips", at, linked=False), now=at)

    for group in engine.groups():
        assert "ambiguous_step" not in group.grouping_reasons
        for delta in group.reader_deltas:
            assert delta.delta_w is not None
            assert delta.completeness == "complete"
    deltas = {
        d.reader_id: d.delta_w
        for g in engine.groups()
        for d in g.reader_deltas
    }
    assert deltas["lights_ct1"] == pytest.approx(40.0)
    assert deltas["lights_ct2"] == pytest.approx(-25.0)
    assert joined.group_id in {g.group_id for g in engine.groups()}
    assert any(s.ref.kind == "ha_event" for s in joined.sub_events)


# --------------------------------------------------------------------------- #
# (iv) relevance filter
# --------------------------------------------------------------------------- #


def test_unrelated_reader_step_is_not_claimed_or_poisoned_by_a_linked_ha_change(
    repo: EvidenceRepository,
) -> None:
    journal = StepJournal()
    matcher = _matcher(journal)
    topology, mapping, links = _relevance()
    engine = _engine(repo, matcher, topology=topology, mapping=mapping, links=links)
    related, evd_related = _step("lights_ct1", T0, -22.5, sigma_w=1.25)
    unrelated, evd_unrelated = _step("other_ct", T0 + timedelta(seconds=2), 999.0)
    _record(journal, related, evd_related)
    _record(journal, unrelated, evd_unrelated)

    group = engine.on_ha_event(_ha("light.theater_pot", T0 + timedelta(seconds=15)), now=T0 + timedelta(seconds=15))

    assert "ambiguous_step" not in group.grouping_reasons
    by_reader = {d.reader_id: d for d in group.reader_deltas}
    assert set(by_reader) == {"lights_ct1"}
    assert by_reader["lights_ct1"].delta_w == pytest.approx(-22.5)
    assert by_reader["lights_ct1"].sigma_w == pytest.approx(1.25)
    assert by_reader["lights_ct1"].completeness == "complete"
    assert by_reader["lights_ct1"].evidence_ref is not None
    assert by_reader["lights_ct1"].evidence_ref.id == evd_related
    # The unrelated step was neither claimed nor marked ambiguous.
    assert matcher.owner(evd_unrelated) is None
    assert matcher.is_ambiguous(evd_unrelated, group.group_id) is False
    assert matcher.is_ambiguous(evd_unrelated) is False
    refs = {s.ref.id for s in group.sub_events if s.ref.kind == "event_evidence"}
    assert refs == {evd_related}


def test_unlinked_ha_event_still_groups_persists_and_evidences_without_view(
    repo: EvidenceRepository,
) -> None:
    journal = StepJournal()
    matcher = _matcher(journal)
    engine = _engine(repo, matcher)
    step, evd = _step("lights_ct2", T0, -10.0)
    _record(journal, step, evd)
    group = engine.on_ha_event(_ha("light.no_link", T0 + timedelta(seconds=10), linked=False), now=T0 + timedelta(seconds=10))
    assert group.reader_deltas[0].delta_w == pytest.approx(-10.0)
    stored = repo.latest_group(group.group_id)
    assert stored is not None
    assert any(s.ref.kind == "ha_event" for s in stored.sub_events)
    assert any(s.ref.kind == "event_evidence" and s.ref.id == evd for s in stored.sub_events)


def test_retired_only_mapping_is_not_an_active_scope(
    repo: EvidenceRepository,
) -> None:
    """A retired-only subject maps to no reader; only the active subject does."""

    class _RetiredAwareMapping:
        def __init__(self) -> None:
            self._pairs = {("device", "theater_pot"): "lights_ct1"}

        def subjects_on(self, reader_id: str) -> tuple[tuple[str, str], ...]:
            return tuple(s for s, r in self._pairs.items() if r == reader_id)

        def most_specific_reader(self, subject: tuple[str, str]) -> str | None:
            return self._pairs.get(subject)

        def edge_lifecycle(self, subject: tuple[str, str]) -> Any:
            return None

    mapping = _RetiredAwareMapping()
    links = {
        "light.retired_link": (("device", "retired_device"),),
        "light.theater_pot": (("device", "theater_pot"),),
    }
    journal = StepJournal()
    matcher = _matcher(journal)
    topology = FakeTopology.from_tree(TREE)
    engine = _engine(repo, matcher, topology=topology, mapping=mapping, links=links)
    related, evd_related = _step("lights_ct1", T0, -30.0)
    unrelated, evd_unrelated = _step("lights_ct2", T0 + timedelta(seconds=1), -99.0)
    _record(journal, related, evd_related)
    _record(journal, unrelated, evd_unrelated)

    group = engine.on_ha_event(
        _ha("light.retired_link", T0 + timedelta(seconds=8)), now=T0 + timedelta(seconds=8)
    )
    # No active mapping edge for the linked subject -> no readable scope: the
    # unrelated active reader step is neither claimed nor turned into invented
    # watts.
    assert group.group_id
    assert group.reader_deltas == []
    assert matcher.owner(evd_related) is None
    assert matcher.owner(evd_unrelated) is None

    # With a genuinely linked subject, only lights_ct1 (and its ancestors) is
    # in scope; lights_ct2 is filtered out.
    group2 = engine.on_ha_event(
        _ha("light.theater_pot", T0 + timedelta(seconds=12)), now=T0 + timedelta(seconds=12)
    )
    by_reader = {d.reader_id: d for d in group2.reader_deltas}
    assert "lights_ct2" not in by_reader
    assert by_reader["lights_ct1"].delta_w == pytest.approx(-30.0)
    assert by_reader["lights_ct1"].completeness == "complete"


# --------------------------------------------------------------------------- #
# Expected fixed delta on the shared lighting CT (owner fixture)
# --------------------------------------------------------------------------- #


def test_shared_lighting_ct_keeps_fixture_numeric_delta(repo: EvidenceRepository) -> None:
    fixture = Path(__file__).resolve().parents[1] / "fixtures" / "owner_light_off_2026_12_25" / "owner_light_off.json"
    data = json.loads(fixture.read_text())
    row = next(
        r
        for r in data["reader_steps"]
        if r["evidence_id"] == "evd-mev-84c72c06b4e48a7f-20261225T042622469660Z"
    )
    assert row["reader_id"] == "refoss_main_panel_lights_ct2"
    assert row["delta_w"] == pytest.approx(-516.244)
    assert row["sigma_w"] == pytest.approx(1.0)
    onset = datetime.fromisoformat(row["window_start"])
    end = datetime.fromisoformat(row["window_end"])
    event = MeasurementEvent(
        event_id="mev-fixture-lights-ct2",
        reader_id=row["reader_id"],
        delta_w=row["delta_w"],
        sigma_w=row["sigma_w"],
        z_score=9.0,
        step_class=StepClass.SUSTAINED,
        onset_lo=onset,
        onset_hi=end,
        pre_level_w=665.988,
        post_level_w=665.988 + row["delta_w"],
        quality_score=0.9,
        detected_at=end + timedelta(seconds=20),
    )
    journal = StepJournal(max_age_s=3600.0)
    matcher = StepMatcher(
        journal,
        cadence=lambda reader: None,
        config=TIGHT,
        confirm_s=20.0,
        confirm_samples=2,
        default_cadence_s=15.7,
    )
    evd = row["evidence_id"]
    journal.record(
        reader_id=event.reader_id,
        onset_lo=event.onset_lo,
        onset_hi=event.onset_hi,
        delta_w=event.delta_w,
        sigma_w=event.sigma_w,
        evidence_id=evd,
        event=event,
        received_at=end,
    )
    # Links exist but only retired mapping edges: no active scope, so the step
    # is still matched for the HA group (old candidate set).
    from wattmosaic_engine.contracts import (
        EdgeEvidence,
        EdgeLifecycleV3,
        MappingEdge,
        Observability,
    )

    class _RetiredMapping:
        def subjects_on(self, reader_id: str) -> tuple[tuple[str, str], ...]:
            return ()

        def most_specific_reader(self, subject: tuple[str, str]) -> str | None:
            return None

        def edge_lifecycle(self, subject: tuple[str, str]) -> Any:
            return EdgeLifecycleV3.RETIRED

        def edges(self) -> tuple[MappingEdge, ...]:
            return (
                MappingEdge(
                    mapping_edge_id="m::retired",
                    subject_kind="device",
                    subject_id="retired_device",
                    endpoint_id="refoss_main_panel_lights_ct2",
                    observability=Observability.INFERRED,
                    lifecycle=EdgeLifecycleV3.RETIRED,
                    declared_by="auto_placement",
                    evidence=EdgeEvidence(),
                    valid_from=onset - timedelta(hours=1),
                ),
            )

    engine = GroupingEngine(
        versions=VERSIONS,
        repository=repo,
        topology=FakeTopology.from_tree(
            {"main_panel": {"lights_ct1": {}, "lights_ct2": {}}}
        ),
        mapping=_RetiredMapping(),
        link_resolver=lambda entity_id, at: (("device", "retired_device"),),
        step_matcher=matcher,
    )
    # The reader step forms its own group first (reader-only), then the HA
    # toggle joins it through the cadence window, exactly as rev11 did.
    engine.on_reader_step(event, now=end + timedelta(seconds=30), evidence_id=evd)
    ha_at = datetime(2026, 12, 25, 4, 27, 0, 115456, tzinfo=UTC)
    group = engine.on_ha_event(_ha("light.owner_toggle", ha_at, linked=True), now=ha_at)
    (delta,) = [d for d in group.reader_deltas if d.reader_id == "refoss_main_panel_lights_ct2"]
    assert delta.delta_w == pytest.approx(-516.244)
    assert delta.sigma_w == pytest.approx(1.0)
    assert delta.completeness == "complete"
    assert delta.evidence_ref is not None
    assert delta.evidence_ref.id == evd
    stored = repo.latest_group(group.group_id)
    assert stored is not None
    (stored_delta,) = [
        d for d in stored.reader_deltas if d.reader_id == "refoss_main_panel_lights_ct2"
    ]
    assert stored_delta.delta_w == pytest.approx(-516.244)
    assert stored_delta.evidence_ref is not None and stored_delta.evidence_ref.id == evd


# --------------------------------------------------------------------------- #
# Edge cases: already ambiguous reader stays absent; closed group immutable
# --------------------------------------------------------------------------- #


def test_already_ambiguous_reader_is_not_silently_unmarked_by_a_later_step(
    repo: EvidenceRepository,
) -> None:
    journal = StepJournal()
    matcher = _matcher(journal)
    engine = _engine(repo, matcher)
    first, evd1 = _step("lights_ct1", T0 - timedelta(seconds=10), 20.0)
    second, evd2 = _step("lights_ct1", T0 + timedelta(seconds=10), 80.0)
    _record(journal, first, evd1)
    _record(journal, second, evd2)
    group = engine.on_ha_event(_ha("light.pot", T0), now=T0)
    assert "ambiguous_step" in group.grouping_reasons
    assert [d.delta_w for d in group.reader_deltas if d.reader_id == "lights_ct1"] == [None]

    third, evd3 = _step("lights_ct1", T0 + timedelta(seconds=25), 30.0)
    _record(journal, third, evd3)
    live = engine.on_reader_step(third, now=T0 + timedelta(seconds=60), evidence_id=evd3)
    assert [d.delta_w for d in live.reader_deltas if d.reader_id == "lights_ct1"] == [None]
    assert all(d.delta_w != 0.0 for d in live.reader_deltas)


def test_closed_group_is_immutable_to_a_later_unrelated_group(repo: EvidenceRepository) -> None:
    journal = StepJournal()
    matcher = _matcher(journal)
    topology, mapping, links = _relevance()
    engine = _engine(repo, matcher, topology=topology, mapping=mapping, links=links)
    step, evd = _step("lights_ct2", T0, -516.244, sigma_w=1.0)
    _record(journal, step, evd)
    group = engine.on_ha_event(_ha("light.strip_lights", T0), now=T0)
    engine.tick(T0 + timedelta(seconds=DEFAULT_QUIET_S + 1))
    closed = repo.latest_group(group.group_id)
    assert closed is not None and closed.status == EventGroupStatus.CONFIRMED
    before = closed.model_dump_json()

    later = T0 + timedelta(seconds=40)
    engine.on_ha_event(_ha("switch.unrelated_plug", later), now=later)
    after = repo.latest_group(group.group_id)
    assert after is not None
    assert after.revision == closed.revision
    assert after.model_dump_json() == before

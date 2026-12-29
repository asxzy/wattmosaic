"""dev.38 live shape: single-light toggles must keep numeric deltas.

Live dev.37 (2026-12-29 UTC), ``light.basement_bathroom_basement_bathroom_toilet_pot_lights``
candidate-mapped to ``refoss_main_panel_lights_ct1``, toggled four times ~26-60 s
apart.  Each P3 step's physical onset envelope ``[onset_lo, onset_hi]`` brackets
its HA change (onset_lo 8-15 s before the HA instant), and the reader cadence
window is ~±72 s, so one HA instant sees several earlier steps.

Step closeness used to be computed against ``onset_lo`` alone (±2 s), so a
sequential OFF toggle 8.4 s after the OFF step's onset_lo found no coincident
step, marked the new group ambiguous, and contended the still-open ON group's
step, wiping its already-published +9.736 W delta to ``None``.

The rule: "step is near / coincides with HA instant ``at``" means ``at`` lies
inside the P3 onset envelope widened by ``step_coincidence_s``:
``onset_lo - co <= at <= onset_hi + co``.  Genuine ambiguity (one step bracketing
two HA instants, two steps bracketing one instant) is preserved.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from wattmosaic_engine.contracts import (
    HAEvent,
    MeasurementEvent,
    StepClass,
    VersionTriple,
)
from wattmosaic_engine.realtime.grouping import GroupingEngine
from wattmosaic_engine.realtime.step_journal import (
    LagWindowConfig,
    StepEntry,
    StepJournal,
)
from wattmosaic_engine.realtime.step_matching import StepMatcher
from wattmosaic_engine.storage.database import Database
from wattmosaic_engine.storage.repositories.evidence import EvidenceRepository

from tests.support.fakes import FakeMapping, FakeTopology

VERSIONS = VersionTriple(
    topology_version_id="topo-0", mapping_version_id="map-0", model_set_id="mset-0"
)
TIGHT = LagWindowConfig(
    floor_s=5.0, cadence_factor=1.0, skew_budget_s=0.0, max_half_window_s=900.0
)
CADENCE_S = 15.9

LIGHT_ENTITY = "light.basement_bathroom_basement_bathroom_toilet_pot_lights"
CT1 = "refoss_main_panel_lights_ct1"


def _dt(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def _engine(
    tmp_path: Any, *, wired: bool = True
) -> tuple[GroupingEngine, StepJournal, StepMatcher]:
    repo = EvidenceRepository(Database(tmp_path / "dev38_envelope.db"))
    journal = StepJournal(max_age_s=3600.0)
    matcher = StepMatcher(
        journal,
        cadence=lambda reader: None,
        config=TIGHT,
        confirm_s=20.0,
        confirm_samples=2,
        default_cadence_s=CADENCE_S,
    )
    topology = FakeTopology.from_tree({"refoss_main_panel_l1": {CT1: {}}})
    mapping = FakeMapping.from_pairs({("device", "toilet_pot"): CT1})
    links = {LIGHT_ENTITY: (("device", "toilet_pot"),)}
    engine = GroupingEngine(
        versions=VERSIONS,
        repository=repo,
        topology=topology if wired else None,
        step_matcher=matcher,
        mapping=mapping if wired else None,
        link_resolver=(lambda entity_id, at: links.get(entity_id, ())) if wired else None,
    )
    return engine, journal, matcher


def _ha(
    entity: str,
    at: datetime,
    from_state: str,
    to_state: str,
    ctx: str,
) -> HAEvent:
    return HAEvent.make(
        entity_id=entity,
        observed_at=at,
        received_at=at,
        from_state=from_state,
        to_state=to_state,
        context_id=ctx,
        linked=True,
    )


def _step(
    event_id: str,
    reader: str,
    delta: float,
    onset_lo: datetime,
    onset_hi: datetime,
) -> MeasurementEvent:
    return MeasurementEvent(
        event_id=event_id,
        reader_id=reader,
        delta_w=delta,
        sigma_w=1.0,
        z_score=9.7,
        step_class=StepClass.SUSTAINED,
        onset_lo=onset_lo,
        onset_hi=onset_hi,
        pre_level_w=57.8,
        post_level_w=57.8 + delta,
        quality_score=0.95,
        detected_at=onset_hi + timedelta(seconds=15),
    )


def _journal_entry(journal: StepJournal, step: MeasurementEvent, *, at: datetime) -> str:
    eid = f"evd-{step.event_id}"
    if not any(e.evidence_id == eid for e in journal.entries(step.reader_id)):
        journal.append(
            StepEntry(
                reader_id=step.reader_id,
                onset_lo=step.onset_lo,
                onset_hi=step.onset_hi,
                delta_w=step.delta_w,
                sigma_w=step.sigma_w,
                evidence_id=eid,
                event_id=step.event_id,
                received_at=at,
                event=step,
            )
        )
    return eid


def _deliver(
    engine: GroupingEngine,
    journal: StepJournal,
    step: MeasurementEvent,
    *,
    at: datetime,
) -> str:
    eid = _journal_entry(journal, step, at=at)
    engine.on_reader_step(step, now=at, evidence_id=eid)
    return eid


def _group_with_ha(groups: list[Any], at: datetime) -> Any:
    for group in groups:
        if any(sub.observed_at == at for sub in group.sub_events):
            return group
    raise AssertionError(f"group for HA event at {at} not formed")


def _ct1_delta(group: Any) -> Any:
    deltas = [d for d in group.reader_deltas if d.reader_id == CT1]
    return deltas[0] if deltas else None


# --------------------------------------------------------------------------- #
# 1. Live dev.38 numbers: 02:56:30 ON / 02:57:30 OFF, 60 s apart
# --------------------------------------------------------------------------- #


def test_live_two_toggles_60s_apart_keep_both_numeric_deltas(tmp_path: Any) -> None:
    """The exact live dev.38 shape: ON +9.736 stays, OFF gets -9.675."""
    engine, journal, _ = _engine(tmp_path)
    on_at = _dt("2026-12-29T02:56:30.642845Z")
    off_at = _dt("2026-12-29T02:57:30.786346Z")

    on_step = _step(
        "mev-a2ed332f7448db3d",
        CT1,
        9.736,
        _dt("2026-12-29T02:56:19.819710Z"),
        _dt("2026-12-29T02:56:19.819710Z") + timedelta(seconds=15.944927),
    )
    off_step = _step(
        "mev-83960c6c66c225a3",
        CT1,
        -9.675,
        _dt("2026-12-29T02:57:22.398938Z"),
        _dt("2026-12-29T02:57:22.398938Z") + timedelta(seconds=14.737039),
    )
    # The journal knows both ct1 steps by the time the OFF HA arrives, while
    # the ON step was already attached to the ON group (live rev 2).
    _journal_entry(journal, on_step, at=_dt("2026-12-29T02:57:06.140Z"))
    _journal_entry(journal, off_step, at=_dt("2026-12-29T02:58:05.428Z"))

    engine.on_ha_event(_ha(LIGHT_ENTITY, on_at, "off", "on", "ctx-on"), now=on_at)
    engine.on_reader_step(
        on_step, now=_dt("2026-12-29T02:57:06.140Z"), evidence_id=f"evd-{on_step.event_id}"
    )
    on_group_before = _group_with_ha(engine.groups(), on_at)
    assert _ct1_delta(on_group_before).delta_w == 9.736

    # OFF HA arrives 60 s later; the ON step's envelope does not bracket it and
    # the OFF step's envelope does.
    engine.on_ha_event(_ha(LIGHT_ENTITY, off_at, "on", "off", "ctx-off"), now=off_at)
    # The OFF step is offered too (idempotent if already attached).
    engine.on_reader_step(
        off_step, now=_dt("2026-12-29T02:58:05.428Z"), evidence_id=f"evd-{off_step.event_id}"
    )

    groups = engine.groups()
    on_group = _group_with_ha(groups, on_at)
    off_group = _group_with_ha(groups, off_at)
    assert on_group.group_id != off_group.group_id

    on_delta = _ct1_delta(on_group)
    assert on_delta is not None
    assert on_delta.delta_w == 9.736
    assert on_delta.completeness == "complete"
    assert "ambiguous_step" not in on_group.grouping_reasons

    off_delta = _ct1_delta(off_group)
    assert off_delta is not None
    assert off_delta.delta_w == -9.675
    assert off_delta.completeness == "complete"
    assert "ambiguous_step" not in off_group.grouping_reasons


# --------------------------------------------------------------------------- #
# 2. Two toggles 26 s apart: ON 02:58:30 / OFF 02:58:56
# --------------------------------------------------------------------------- #


def test_two_toggles_26s_apart_both_stay_numeric(tmp_path: Any) -> None:
    engine, journal, _ = _engine(tmp_path)
    on_at = _dt("2026-12-29T02:58:30.863109Z")
    off_at = _dt("2026-12-29T02:58:56.178262Z")

    on_step = _step(
        "mev-45fedc1ae2f59824",
        CT1,
        9.459,
        _dt("2026-12-29T02:58:22.299297Z"),
        _dt("2026-12-29T02:58:22.299297Z") + timedelta(seconds=15.642399),
    )
    off_step = _step(
        "mev-54e837941696",
        CT1,
        -9.717,
        _dt("2026-12-29T02:58:43.000000Z"),
        _dt("2026-12-29T02:58:43.000000Z") + timedelta(seconds=16.0),
    )
    _journal_entry(journal, on_step, at=_dt("2026-12-29T02:59:05.000Z"))
    _journal_entry(journal, off_step, at=_dt("2026-12-29T02:59:20.000Z"))

    engine.on_ha_event(_ha(LIGHT_ENTITY, on_at, "off", "on", "ctx-on2"), now=on_at)
    engine.on_reader_step(
        on_step, now=_dt("2026-12-29T02:59:05.000Z"), evidence_id=f"evd-{on_step.event_id}"
    )
    engine.on_ha_event(_ha(LIGHT_ENTITY, off_at, "on", "off", "ctx-off2"), now=off_at)
    engine.on_reader_step(
        off_step, now=_dt("2026-12-29T02:59:20.000Z"), evidence_id=f"evd-{off_step.event_id}"
    )

    groups = engine.groups()
    on_group = _group_with_ha(groups, on_at)
    off_group = _group_with_ha(groups, off_at)
    assert _ct1_delta(on_group).delta_w == 9.459
    assert _ct1_delta(off_group).delta_w == -9.717
    for group in (on_group, off_group):
        assert "ambiguous_step" not in group.grouping_reasons


# --------------------------------------------------------------------------- #
# 3. One step bracketing two HA events -> both ambiguous (honesty preserved)
# --------------------------------------------------------------------------- #


def test_step_bracketing_two_ha_events_marks_both_ambiguous(tmp_path: Any) -> None:
    engine, journal, _ = _engine(tmp_path, wired=False)
    base = _dt("2026-12-29T10:00:00Z")
    # Envelope [base-3, base+5] widened by co=2 is [base-5, base+7]: it brackets
    # both HA instants (base and base+5, 5 s apart -> two separate open groups).
    # The step is journaled by the time both HA changes arrive: its envelope
    # [base-3, base+5] widened by co=2 brackets both HA instants (base, base+5).
    step = _step(
        "mev-two-ha",
        CT1,
        50.0,
        base - timedelta(seconds=3),
        base + timedelta(seconds=5),
    )
    _journal_entry(journal, step, at=base)

    first_at = base
    second_at = base + timedelta(seconds=5)
    engine.on_ha_event(_ha("light.one", first_at, "off", "on", "ctx-1"), now=first_at)
    engine.on_ha_event(_ha("light.two", second_at, "off", "on", "ctx-2"), now=second_at)

    groups = engine.groups()
    assert len(groups) == 2
    for group in groups:
        assert "ambiguous_step" in group.grouping_reasons
        delta = _ct1_delta(group)
        assert delta is not None
        assert delta.delta_w is None
        assert delta.completeness == "missing"


# --------------------------------------------------------------------------- #
# 4. Two steps bracketing one HA instant -> ambiguous None
# --------------------------------------------------------------------------- #


def test_two_steps_bracketing_one_ha_are_ambiguous(tmp_path: Any) -> None:
    engine, journal, _ = _engine(tmp_path, wired=False)
    base = _dt("2026-12-29T10:00:00Z")
    # Both envelopes contain base; only step1's onset_lo is within 2 s of it.
    step1 = _step(
        "mev-near-lo",
        CT1,
        20.0,
        base - timedelta(seconds=1),
        base + timedelta(seconds=3),
    )
    step2 = _step(
        "mev-far-lo",
        CT1,
        40.0,
        base - timedelta(seconds=4),
        base + timedelta(seconds=5),
    )
    _journal_entry(journal, step1, at=base)
    _journal_entry(journal, step2, at=base)

    engine.on_ha_event(_ha("light.one", base, "off", "on", "ctx-1"), now=base)

    (group,) = engine.groups()
    assert "ambiguous_step" in group.grouping_reasons
    delta = _ct1_delta(group)
    assert delta is not None
    assert delta.delta_w is None
    assert delta.completeness == "missing"


# --------------------------------------------------------------------------- #
# 5. Regression: far-onset_lo step still attaches via cadence_lag
# --------------------------------------------------------------------------- #


def test_far_onset_step_still_attaches_via_cadence_lag(tmp_path: Any) -> None:
    engine, journal, _ = _engine(tmp_path, wired=False)
    base = _dt("2026-12-29T10:00:00Z")
    engine.on_ha_event(_ha("light.one", base, "off", "on", "ctx-1"), now=base)

    step = _step(
        "mev-lag",
        CT1,
        30.0,
        base - timedelta(seconds=40),
        base - timedelta(seconds=35),
    )
    _deliver(engine, journal, step, at=base + timedelta(seconds=20))

    (group,) = engine.groups()
    assert "ambiguous_step" not in group.grouping_reasons
    assert "cadence_lag" in group.grouping_reasons
    assert _ct1_delta(group).delta_w == 30.0


# --------------------------------------------------------------------------- #
# 6. Reader-only step whose envelope brackets a later HA joins that group
# --------------------------------------------------------------------------- #


def test_reader_only_step_envelope_brackets_later_ha(tmp_path: Any) -> None:
    engine, journal, _ = _engine(tmp_path)
    base = _dt("2026-12-29T10:00:00Z")
    reader_a = CT1
    reader_b = "refoss_main_panel_l2"

    # Reader A's envelope brackets ``base``; reader B is only inside the broad
    # cadence window.  Both are delivered before the HA change (reader-only).
    step_b = _step(
        "mev-b",
        reader_b,
        5.0,
        base - timedelta(seconds=60),
        base - timedelta(seconds=45),
    )
    step_a = _step(
        "mev-a",
        reader_a,
        12.0,
        base - timedelta(seconds=10),
        base + timedelta(seconds=5),
    )
    _deliver(engine, journal, step_b, at=base - timedelta(seconds=30))
    _deliver(engine, journal, step_a, at=base - timedelta(seconds=5))
    assert len(engine.groups()) == 2

    engine.on_ha_event(_ha(LIGHT_ENTITY, base, "off", "on", "ctx-a"), now=base)

    groups = engine.groups()
    with_ha = _group_with_ha(groups, base)
    delta = _ct1_delta(with_ha)
    assert delta is not None
    assert delta.delta_w == 12.0
    assert "ambiguous_step" not in with_ha.grouping_reasons
    other = next(g for g in groups if g.group_id != with_ha.group_id)
    assert any(d.reader_id == reader_b and d.delta_w == 5.0 for d in other.reader_deltas)
    assert "ambiguous_step" not in other.grouping_reasons


# --------------------------------------------------------------------------- #
# 7. Unrelated open group only inside the broad cadence window is untouched
# --------------------------------------------------------------------------- #


def test_unrelated_open_group_in_broad_window_is_not_made_ambiguous(tmp_path: Any) -> None:
    engine, journal, _ = _engine(tmp_path, wired=False)
    base = _dt("2026-12-29T10:00:00Z")
    unrelated_at = base - timedelta(seconds=40)
    engine.on_ha_event(
        _ha("light.unrelated", unrelated_at, "off", "on", "ctx-u"), now=unrelated_at
    )

    step = _step(
        "mev-true",
        CT1,
        25.0,
        base - timedelta(seconds=5),
        base + timedelta(seconds=10),
    )
    _journal_entry(journal, step, at=base)
    engine.on_ha_event(_ha("light.true", base, "off", "on", "ctx-t"), now=base)

    groups = engine.groups()
    unrelated = _group_with_ha(groups, unrelated_at)
    true_group = _group_with_ha(groups, base)
    assert unrelated.group_id != true_group.group_id
    assert _ct1_delta(unrelated) is None
    assert "ambiguous_step" not in unrelated.grouping_reasons
    assert _ct1_delta(true_group).delta_w == 25.0
    assert "ambiguous_step" not in true_group.grouping_reasons


# --------------------------------------------------------------------------- #
# 8. Single toggle and far-apart sequential toggles stay green
# --------------------------------------------------------------------------- #


def test_single_toggle_and_far_apart_sequential_toggles_stay_numeric(tmp_path: Any) -> None:
    engine, journal, _ = _engine(tmp_path)
    first_at = _dt("2026-12-29T10:00:00Z")
    second_at = first_at + timedelta(minutes=10)

    engine.on_ha_event(_ha(LIGHT_ENTITY, first_at, "off", "on", "ctx-1"), now=first_at)
    step1 = _step(
        "mev-1",
        CT1,
        9.5,
        first_at - timedelta(seconds=10),
        first_at + timedelta(seconds=5),
    )
    _deliver(engine, journal, step1, at=first_at + timedelta(seconds=20))

    engine.on_ha_event(_ha(LIGHT_ENTITY, second_at, "on", "off", "ctx-2"), now=second_at)
    step2 = _step(
        "mev-2",
        CT1,
        -9.5,
        second_at - timedelta(seconds=9),
        second_at + timedelta(seconds=6),
    )
    _deliver(engine, journal, step2, at=second_at + timedelta(seconds=20))

    groups = engine.groups()
    assert len(groups) == 2
    g1 = _group_with_ha(groups, first_at)
    g2 = _group_with_ha(groups, second_at)
    assert _ct1_delta(g1).delta_w == 9.5
    assert _ct1_delta(g2).delta_w == -9.5
    for group in (g1, g2):
        assert "ambiguous_step" not in group.grouping_reasons

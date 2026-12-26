"""Owner light-off 2026-12-25 replay: narrow envelopes must not contend across a wide window.

Item 68.  The P3 detector now emits a one-cadence-wide onset envelope
(``[last_pre, trigger]``: ~15.7 s at the reference install; dev.19).  But
:meth:`GroupingEngine._open_step_targets` still asks the *cadence-aware
matcher window* (``floor + cadence + confirm_s + confirm_samples * cadence``:
~72 s half-window at 15.7 s cadence) which open groups one step can explain.
During a sequential light-off (toggles 3.7-8 s apart) every open HA-only group
inside that 72 s window is collected, so a clean, narrow-envelope reader step
marks a dozen groups ``ambiguous_step`` and wipes their numeric deltas.

This file pins the two halves of the contract:

* a step whose own physical onset envelope is narrow (<= 2 cadences) targets
  the open group(s) its envelope actually overlaps, never every group inside
  the wide confirmation window; sequential toggles 3+ s apart keep their own
  groups and deltas;
* a genuinely uncertain/late step (wide envelope, e.g. the old-padded
  confirmation envelope or a long gap, or no envelope at all) keeps the
  cadence-aware matcher-window behaviour, and genuine same-reader contention
  (two steps of one reader whose narrow envelopes both overlap one group's HA
  change) still yields ``ambiguous_step``.

Envelopes are derived from the fixture fields only (``window_end`` is the
window open time + 120 s post window; ``window_start`` is the first pre-window
sample), so the test replays the recorded run without any external raw path.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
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

FIXTURE = (
    Path(__file__).resolve().parents[1]
    / "fixtures"
    / "owner_light_off_2026_12_25"
    / "owner_light_off.json"
)
VERSIONS = VersionTriple(
    topology_version_id="topo-0", mapping_version_id="map-0", model_set_id="mset-0"
)
TIGHT = LagWindowConfig(
    floor_s=5.0, cadence_factor=1.0, skew_budget_s=0.0, max_half_window_s=900.0
)
CADENCE_S = 15.7
POST_S = 120.0


def _dt(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def _engine(tmp_path: Any, *, max_age_s: float = 3600.0) -> tuple[GroupingEngine, StepJournal]:
    repo = EvidenceRepository(Database(tmp_path / "owner_replay.db"))
    journal = StepJournal(max_age_s=max_age_s)
    matcher = StepMatcher(
        journal,
        cadence=lambda reader: None,
        config=TIGHT,
        confirm_s=20.0,
        confirm_samples=2,
        default_cadence_s=CADENCE_S,
    )
    return GroupingEngine(versions=VERSIONS, repository=repo, step_matcher=matcher), journal


def _ha_from_fixture(row: dict[str, Any]) -> HAEvent:
    at = _dt(row["observed_at"])
    return HAEvent.make(
        entity_id=row["entity_id"],
        observed_at=at,
        received_at=at,
        from_state=row["from_state"],
        to_state=row["to_state"],
        context_id="ctx-" + str(row["context_suffix"]),
        context_parent_id=row.get("context_parent_id"),
        linked=bool(row.get("linked")),
    )


def _narrow_envelope(row: dict[str, Any]) -> tuple[datetime, datetime]:
    """One-cadence step envelope bracketing the detector's trigger sample.

    ``window_end`` is the window open (trigger) time + 120 s post window, so
    ``window_end - 120 s`` is the trigger sample.  Confirmation takes two more
    samples (``confirm_samples=2``), so the trigger is two cadences before the
    window open; the narrow envelope is the one cadence before the trigger:
    ``[trigger - cadence, trigger]`` (the first changed sample is at
    ``trigger``).  Both endpoints use only fixture fields + the documented
    fixture/interval invariants.
    """
    opened_at = _dt(row["window_end"]) - timedelta(seconds=POST_S)
    onset_hi = opened_at - timedelta(seconds=2.0 * CADENCE_S)
    onset_lo = onset_hi - timedelta(seconds=CADENCE_S)
    return onset_lo, onset_hi


def _wrapped_step(
    row: dict[str, Any], *, onset_lo: datetime, onset_hi: datetime, index: int
) -> MeasurementEvent:
    opened_at = _dt(row["window_end"]) - timedelta(seconds=POST_S)
    return MeasurementEvent(
        event_id=f"mev-replay-{index}",
        reader_id=row["reader_id"],
        delta_w=row["delta_w"],
        sigma_w=row["sigma_w"],
        z_score=8.0,
        step_class=StepClass.SUSTAINED,
        onset_lo=onset_lo,
        onset_hi=onset_hi,
        pre_level_w=row["baseline_w"],
        post_level_w=(
            None
            if row["delta_w"] is None
            else row["baseline_w"] + row["delta_w"]
        ),
        quality_score=0.9,
        detected_at=opened_at,
    )


def _deliver(
    engine: GroupingEngine,
    journal: StepJournal,
    step: MeasurementEvent,
    *,
    at: datetime,
    evidence_id: str | None = None,
) -> None:
    eid = evidence_id or f"evd-{step.event_id}"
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
    engine.on_reader_step(step, now=at, evidence_id=eid)


def _replay_owner_fixture(
    tmp_path: Any, *, narrow: bool
) -> tuple[list[Any], GroupingEngine]:
    data = json.loads(FIXTURE.read_text())
    engine, journal = _engine(tmp_path)
    events: list[tuple[datetime, int, str, Any, int | None]] = []
    for row in data["owner_toggles"]:
        at = _dt(row["observed_at"])
        events.append((at, 1, "ha", _ha_from_fixture(row), None))
    for index, row in enumerate(data["reader_steps"]):
        opened_at = _dt(row["window_end"]) - timedelta(seconds=POST_S)
        if narrow:
            onset_lo, onset_hi = _narrow_envelope(row)
        else:
            # Wide (old-padded) confirmation envelope: last_pre - 30 s to the
            # sample after the trigger (60-100 s wide), the live dev.14 shape.
            onset_hi = opened_at - timedelta(seconds=CADENCE_S)
            onset_lo = opened_at - timedelta(seconds=3.0 * CADENCE_S) - timedelta(seconds=30.0)
        step = _wrapped_step(row, onset_lo=onset_lo, onset_hi=onset_hi, index=index)
        events.append((opened_at, 0, "step", step, index))
    events.sort(key=lambda item: (item[0], item[1]))
    for at, _, kind, payload, _ in events:
        if kind == "ha":
            engine.on_ha_event(payload, now=at)
        else:
            _deliver(engine, journal, payload, at=at)
    return sorted(engine.groups(), key=lambda g: g.opened_at), engine


def test_owner_replay_narrow_envelopes_have_no_matcher_window_ambiguity(
    tmp_path: Any,
) -> None:
    """Owner replay: sequential toggles 3+ s apart must not wipe each other's deltas."""
    groups, engine = _replay_owner_fixture(tmp_path / "narrow", narrow=True)
    ambiguous = [g for g in groups if "ambiguous_step" in g.grouping_reasons]
    # The recorded run has 16 toggles (one 0.19 s cluster of 5 lights) and 36
    # reader steps.  With narrow one-cadence envelopes no sequential toggle is
    # ambiguous because of the wide cadence-aware matcher window.
    assert ambiguous == [], [
        (g.opened_at.isoformat(), g.grouping_reasons) for g in ambiguous
    ]
    # Sequential toggles stay distinct groups: the 16 recorded toggles form 12
    # HA-bearing groups because only the 0.19 s five-light cluster merges into
    # one group.  (Reader steps that are outside every HA envelope form their
    # own reader-only groups, so the total group count includes those.)
    ha_groups = [
        group
        for group in groups
        if any(str(sub.kind) == "ha_state" for sub in group.sub_events)
    ]
    assert len(ha_groups) == 12
    assert sum(
        1
        for group in groups
        for sub in group.sub_events
        if str(sub.kind) == "ha_state"
    ) == 16
    with_numeric = [g for g in groups if any(d.delta_w is not None for d in g.reader_deltas)]
    assert with_numeric, "the clean recorded steps must keep their numeric deltas"
    # The clean owner-window steps keep their numeric values (never nulled by a
    # sequential toggle's step).
    numeric_values = {
        d.reader_id: d.delta_w
        for g in groups
        for d in g.reader_deltas
        if d.delta_w is not None
    }
    assert numeric_values.get("refoss_main_panel_lights_ct2") == -516.244


def test_owner_replay_old_wide_envelopes_would_contend(tmp_path: Any) -> None:
    """Sanity: the same fixture with wide (old-padded) envelopes does contend.

    Pins that the replay itself exercises the defect path: with the pre-dev.19
    wide confirmation envelope the recorded steps fall inside the 72 s matcher
    window of many sequential toggles and mark them ``ambiguous_step``.  The
    narrow-envelope fix is what removes that matcher-window contention; the
    wide/uncertain path itself is not weakened.
    """
    groups, _ = _replay_owner_fixture(tmp_path / "wide", narrow=False)
    ambiguous = [g for g in groups if "ambiguous_step" in g.grouping_reasons]
    assert ambiguous, "wide envelopes should still be able to contend"
    reasons = {r for g in ambiguous for r in g.grouping_reasons}
    assert "ambiguous_step" in reasons


def test_sequential_toggles_3s_cadence_narrow_envelopes_keep_own_deltas(
    tmp_path: Any,
) -> None:
    """Synthetic 3 s cadence: two toggles/steps 3 s apart are not ambiguous."""
    engine, journal = _engine(tmp_path)
    base = datetime(2026, 12, 25, 10, 0, 0, tzinfo=UTC)
    reader = "refoss_sub_panel_l1"
    first = HAEvent.make(
        entity_id="light.first",
        observed_at=base,
        received_at=base,
        from_state="on",
        to_state="off",
        context_id="ctx-1",
        linked=False,
    )
    engine.on_ha_event(first, now=base)
    # First step: clean narrow one-cadence envelope containing the toggle.
    first_step = MeasurementEvent(
        event_id="mev-1",
        reader_id=reader,
        delta_w=-100.0,
        sigma_w=1.0,
        z_score=10.0,
        step_class=StepClass.SUSTAINED,
        onset_lo=base + timedelta(seconds=0.5),
        onset_hi=base + timedelta(seconds=3.0),
        pre_level_w=500.0,
        post_level_w=400.0,
        quality_score=0.9,
        detected_at=base + timedelta(seconds=8.0),
    )
    _deliver(engine, journal, first_step, at=base + timedelta(seconds=8.0))
    # Second toggle 5 s later with its own clean narrow step.
    second_at = base + timedelta(seconds=5.0)
    second = HAEvent.make(
        entity_id="light.second",
        observed_at=second_at,
        received_at=second_at,
        from_state="on",
        to_state="off",
        context_id="ctx-2",
        linked=False,
    )
    engine.on_ha_event(second, now=second_at)
    second_step = MeasurementEvent(
        event_id="mev-2",
        reader_id=reader,
        delta_w=-50.0,
        sigma_w=1.0,
        z_score=8.0,
        step_class=StepClass.SUSTAINED,
        onset_lo=second_at + timedelta(seconds=0.5),
        onset_hi=second_at + timedelta(seconds=3.0),
        pre_level_w=400.0,
        post_level_w=350.0,
        quality_score=0.9,
        detected_at=second_at + timedelta(seconds=8.0),
    )
    _deliver(engine, journal, second_step, at=second_at + timedelta(seconds=8.0))

    groups = sorted(engine.groups(), key=lambda g: g.opened_at)
    assert len(groups) == 2
    for group in groups:
        assert "ambiguous_step" not in group.grouping_reasons
    flat = [d.delta_w for g in groups for d in g.reader_deltas]
    # Both clean numeric deltas survive on their own groups.
    assert sorted(v for v in flat if v is not None) == [-100.0, -50.0]


def test_genuine_same_reader_contention_stays_ambiguous(tmp_path: Any) -> None:
    """Two narrow steps on one reader overlapping one HA change stay ambiguous."""
    engine, journal = _engine(tmp_path)
    base = datetime(2026, 12, 25, 10, 0, 0, tzinfo=UTC)
    reader = "refoss_main_panel_l2"
    ha = HAEvent.make(
        entity_id="light.one",
        observed_at=base,
        received_at=base,
        from_state="on",
        to_state="off",
        context_id="ctx-1",
        linked=False,
    )
    engine.on_ha_event(ha, now=base)
    # Two steps of the same reader whose narrow envelopes both bracket base.
    for index, delta in enumerate((-20.0, -80.0)):
        lo = base - timedelta(seconds=1.0 + index * 0.2)
        hi = base + timedelta(seconds=1.5)
        step = MeasurementEvent(
            event_id=f"mev-c{index}",
            reader_id=reader,
            delta_w=delta,
            sigma_w=1.0,
            z_score=8.0,
            step_class=StepClass.SUSTAINED,
            onset_lo=lo,
            onset_hi=hi,
            pre_level_w=500.0,
            post_level_w=500.0 + delta,
            quality_score=0.9,
            detected_at=base + timedelta(seconds=8.0),
        )
        _deliver(engine, journal, step, at=base + timedelta(seconds=8.0))

    groups = engine.groups()
    assert len(groups) == 1
    group = groups[0]
    assert "ambiguous_step" in group.grouping_reasons
    deltas = [d for d in group.reader_deltas if d.reader_id == reader]
    assert len(deltas) == 1
    assert deltas[0].delta_w is None
    assert deltas[0].completeness == "missing"


def test_simultaneous_cluster_merges_without_ambiguity(tmp_path: Any) -> None:
    """The 0.19 s five-light cluster is one group and keeps its clean steps."""
    engine, journal = _engine(tmp_path)
    base = datetime(2026, 12, 25, 4, 27, 40, 535022, tzinfo=UTC)
    for index in range(5):
        at = base + timedelta(seconds=0.047 * index)
        ha = HAEvent.make(
            entity_id=f"light.soffit_cluster_{index}",
            observed_at=at,
            received_at=at,
            from_state="on",
            to_state="off",
            context_id=f"ctx-cluster-{index}",
            linked=False,
        )
        engine.on_ha_event(ha, now=at)
    step = MeasurementEvent(
        event_id="mev-cluster",
        reader_id="refoss_sub_panel_soffit_plug",
        delta_w=-117.702,
        sigma_w=2.0,
        z_score=10.0,
        step_class=StepClass.SUSTAINED,
        onset_lo=base - timedelta(seconds=15.0),
        onset_hi=base,
        pre_level_w=500.0,
        post_level_w=382.298,
        quality_score=0.9,
        detected_at=base + timedelta(seconds=8.0),
    )
    _deliver(engine, journal, step, at=base + timedelta(seconds=8.0))
    groups = engine.groups()
    assert len(groups) == 1
    group = groups[0]
    assert "ambiguous_step" not in group.grouping_reasons
    assert [(d.reader_id, d.delta_w) for d in group.reader_deltas] == [
        ("refoss_sub_panel_soffit_plug", -117.702)
    ]


def test_late_uncertain_step_with_wide_envelope_keeps_matcher_window_behaviour(
    tmp_path: Any,
) -> None:
    """A wide/late step still matches through the cadence-aware window."""
    engine, journal = _engine(tmp_path)
    base = datetime(2026, 12, 25, 10, 0, 0, tzinfo=UTC)
    ha = HAEvent.make(
        entity_id="light.late",
        observed_at=base,
        received_at=base,
        from_state="on",
        to_state="off",
        context_id="ctx-1",
        linked=False,
    )
    engine.on_ha_event(ha, now=base)
    # A step delivered well beyond the 5 s tolerance, with a wide (uncertain)
    # envelope; the cadence-aware matcher window is what reaches the HA change.
    step_at = base + timedelta(seconds=9.0)
    step = MeasurementEvent(
        event_id="mev-wide",
        reader_id="refoss_main_panel_l1",
        delta_w=-27.909,
        sigma_w=5.0,
        z_score=8.0,
        step_class=StepClass.SUSTAINED,
        onset_lo=base - timedelta(seconds=25.0),
        onset_hi=base + timedelta(seconds=5.0),
        pre_level_w=500.0,
        post_level_w=472.091,
        quality_score=0.9,
        detected_at=step_at,
    )
    _deliver(engine, journal, step, at=step_at)
    groups = engine.groups()
    # The HA-only group is reopened and receives the wide step (no ambiguity
    # because it is the only step of this reader).
    assert len(groups) == 1
    group = groups[0]
    assert "ambiguous_step" not in group.grouping_reasons
    assert any(d.delta_w == -27.909 for d in group.reader_deltas)


def test_absent_onset_hi_falls_back_to_current_matcher_window_path(
    tmp_path: Any,
) -> None:
    """A journal-less / missing-envelope step still uses the matcher window."""
    engine, _ = _engine(tmp_path)
    base = datetime(2026, 12, 25, 10, 0, 0, tzinfo=UTC)
    ha = HAEvent.make(
        entity_id="light.absent",
        observed_at=base,
        received_at=base,
        from_state="on",
        to_state="off",
        context_id="ctx-1",
        linked=False,
    )
    engine.on_ha_event(ha, now=base)
    # No journal entry: on_reader_step falls back to the step's own bounds and
    # the cadence-aware matcher window (the pre-fix path).
    step = MeasurementEvent(
        event_id="mev-absent",
        reader_id="refoss_sub_panel_l1",
        delta_w=-12.0,
        sigma_w=1.0,
        z_score=8.0,
        step_class=StepClass.SUSTAINED,
        onset_lo=base - timedelta(seconds=5.0),
        onset_hi=base + timedelta(seconds=2.0),
        pre_level_w=300.0,
        post_level_w=288.0,
        quality_score=0.9,
        detected_at=base + timedelta(seconds=8.0),
    )
    engine.on_reader_step(step, now=base + timedelta(seconds=8.0))
    groups = engine.groups()
    assert len(groups) == 1
    group = groups[0]
    assert "ambiguous_step" not in group.grouping_reasons
    assert any(d.delta_w == -12.0 for d in group.reader_deltas)

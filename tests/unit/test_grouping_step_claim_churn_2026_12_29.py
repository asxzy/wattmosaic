"""Item 193: a step must not be consumed by an unrelated churn-only open group.

Live dev.36 (2026-12-29 UTC), single-light toggle
``light.basement_bathroom_basement_bathroom_toilet_pot_lights`` mapped to
``refoss_main_panel_lights_ct1``:

* ON: automation attribute churn (``on -> on`` on
  ``automation.main_floor_hrv_socket_sync`` / ``...upper_floor_hrv...``) opened
  a group at 01:07:00.100; the ct1 step (+9.739 W, onset 01:07:18.743) arrived
  at 01:07:34.76 -- BEFORE the light's ``off -> on`` HA change at 01:07:41.921.
  The churn group claimed the step through the cadence-aware window (it can
  never confirm, dev.36), and the later behavioural light group saw nothing.
* OFF: no unrelated group was open at 01:13:06.5..01:13:23.5; the step stayed
  offerable and the light group at 01:13:36.118 picked it up (-9.745 W).

The rule: an open/closed group whose HA sub-events are all non-behavioural
churn and whose entities do not resolve to the reader through the wired
mapping relevance scope may not claim a reader step. The step stays unclaimed
(or reader-only) until the behavioural group that explains it arrives.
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


def _engine(tmp_path: Any, *, wired: bool = True) -> tuple[GroupingEngine, StepJournal]:
    repo = EvidenceRepository(Database(tmp_path / "step_claim_churn.db"))
    journal = StepJournal(max_age_s=3600.0)
    matcher = StepMatcher(
        journal,
        cadence=lambda reader: None,
        config=TIGHT,
        confirm_s=20.0,
        confirm_samples=2,
        default_cadence_s=CADENCE_S,
    )
    topology = FakeTopology.from_tree(
        {
            "refoss_main_panel_l1": {CT1: {}},
        }
    )
    mapping = FakeMapping.from_pairs({("device", "toilet_pot"): CT1})
    links = {LIGHT_ENTITY: (("device", "toilet_pot"),)}
    return (
        GroupingEngine(
            versions=VERSIONS,
            repository=repo,
            topology=topology,
            step_matcher=matcher,
            mapping=mapping if wired else None,
            link_resolver=(lambda entity_id, at: links.get(entity_id, ())) if wired else None,
        ),
        journal,
    )


def _ha(
    entity: str,
    at: datetime,
    from_state: str,
    to_state: str,
    ctx: str,
    *,
    attrs: dict[str, Any] | None = None,
) -> HAEvent:
    event = HAEvent.make(
        entity_id=entity,
        observed_at=at,
        received_at=at,
        from_state=from_state,
        to_state=to_state,
        context_id=ctx,
        linked=True,
    )
    if attrs is not None:
        event = event.model_copy(update={"attributes_delta": attrs})
    return event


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
        pre_level_w=100.0,
        post_level_w=100.0 + delta,
        quality_score=0.95,
        detected_at=onset_hi + timedelta(seconds=15),
    )


def _deliver(
    engine: GroupingEngine,
    journal: StepJournal,
    step: MeasurementEvent,
    *,
    at: datetime,
) -> None:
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
    engine.on_reader_step(step, now=at, evidence_id=eid)


def _group_with_ha(groups: list[Any], at: datetime) -> Any:
    for group in groups:
        if any(sub.observed_at == at for sub in group.sub_events):
            return group
    raise AssertionError(f"group for HA event at {at} not formed")


def _open_churn_group(engine: GroupingEngine) -> None:
    first = _dt("2026-12-29T01:07:00.100000Z")
    engine.on_ha_event(
        _ha(
            "automation.main_floor_hrv_socket_sync",
            first,
            "on",
            "on",
            "ctx-main-hrv",
            attrs={"last_triggered": "x"},
        ),
        now=first,
    )
    second = first + timedelta(milliseconds=1)
    engine.on_ha_event(
        _ha(
            "automation.upper_floor_hrv_socket_sync",
            second,
            "on",
            "on",
            "ctx-upper-hrv",
            attrs={"last_triggered": "x"},
        ),
        now=second,
    )


def _ct1_on_step() -> MeasurementEvent:
    return _step(
        "mev-ceaa0429df1f0249",
        CT1,
        9.739,
        _dt("2026-12-29T01:07:18.743162Z"),
        _dt("2026-12-29T01:07:45.000000Z"),
    )


def test_step_before_ha_change_is_not_claimed_by_unrelated_churn_group(
    tmp_path: Any,
) -> None:
    """Live ON shape: churn group open, ct1 step arrives 7 s before the toggle."""
    engine, journal = _engine(tmp_path)
    _open_churn_group(engine)

    step = _ct1_on_step()
    _deliver(engine, journal, step, at=_dt("2026-12-29T01:07:34.760000Z"))

    light_at = _dt("2026-12-29T01:07:41.921000Z")
    engine.on_ha_event(
        _ha(LIGHT_ENTITY, light_at, "off", "on", "ctx-toilet-on"), now=light_at
    )

    groups = engine.groups()
    churn_at = _dt("2026-12-29T01:07:00.100000Z")
    churn = _group_with_ha(groups, churn_at)
    assert all(d.reader_id != CT1 for d in churn.reader_deltas)
    light = _group_with_ha(groups, light_at)
    ct1 = [d for d in light.reader_deltas if d.reader_id == CT1]
    assert [(d.delta_w, d.completeness) for d in ct1] == [(9.739, "complete")]
    assert "ambiguous_step" not in light.grouping_reasons
    assert "ambiguous_step" not in churn.grouping_reasons


def test_step_before_behavioural_ha_event_binds_to_later_group(
    tmp_path: Any,
) -> None:
    """Journal step onset before the event, cadence window contains it."""
    engine, journal = _engine(tmp_path)
    step = _ct1_on_step()
    _deliver(engine, journal, step, at=_dt("2026-12-29T01:07:34.760000Z"))

    light_at = _dt("2026-12-29T01:07:41.921000Z")
    engine.on_ha_event(
        _ha(LIGHT_ENTITY, light_at, "off", "on", "ctx-toilet-on"), now=light_at
    )

    groups = engine.groups()
    assert len(groups) == 1
    group = groups[0]
    assert any(sub.observed_at == light_at for sub in group.sub_events)
    ct1 = [d for d in group.reader_deltas if d.reader_id == CT1]
    assert [(d.delta_w, d.completeness) for d in ct1] == [(9.739, "complete")]


def test_live_off_pattern_no_churn_group_still_matches_step(tmp_path: Any) -> None:
    """Regression: no open unrelated group; step before HA event still matches."""
    engine, journal = _engine(tmp_path)
    step = _step(
        "mev-off-live",
        CT1,
        -9.745,
        _dt("2026-12-29T01:13:06.500000Z"),
        _dt("2026-12-29T01:13:23.500000Z"),
    )
    _deliver(engine, journal, step, at=_dt("2026-12-29T01:13:30.000000Z"))

    light_at = _dt("2026-12-29T01:13:36.118000Z")
    engine.on_ha_event(
        _ha(LIGHT_ENTITY, light_at, "on", "off", "ctx-toilet-off"), now=light_at
    )

    groups = engine.groups()
    assert len(groups) == 1
    ct1 = [d for d in groups[0].reader_deltas if d.reader_id == CT1]
    assert [(d.delta_w, d.completeness) for d in ct1] == [(-9.745, "complete")]
    assert "ambiguous_step" not in groups[0].grouping_reasons


def test_behavioural_unrelated_overlap_keeps_existing_attribution_rules(
    tmp_path: Any,
) -> None:
    """Without a relevance view, an overlapping behavioural change still claims."""
    engine, journal = _engine(tmp_path, wired=False)
    ha_at = _dt("2026-12-29T02:00:00.000000Z")
    engine.on_ha_event(
        _ha("switch.unrelated_load", ha_at, "off", "on", "ctx-other"), now=ha_at
    )
    step = _step(
        "mev-overlap",
        CT1,
        45.0,
        ha_at + timedelta(seconds=1),
        ha_at + timedelta(seconds=10),
    )
    _deliver(engine, journal, step, at=ha_at + timedelta(seconds=30))

    groups = engine.groups()
    assert len(groups) == 1
    ct1 = [d for d in groups[0].reader_deltas if d.reader_id == CT1]
    assert [(d.delta_w, d.completeness) for d in ct1] == [(45.0, "complete")]
    assert "ambiguous_step" not in groups[0].grouping_reasons

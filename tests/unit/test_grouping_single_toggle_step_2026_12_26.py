"""Single-touch light toggle 2026-12-26: step must attach to the toggle group.

Live dev.22 shape (evidence ``live-dev22-toggle-2026-12-26``, pure numbers):

* an open HRV automation group (``grp-9348e2eb5474e4a6``) holds HA attribute
  sub-events at 20:12:00.096 and its own reader steps at ~20:12:03;
* the light toggle ``light.media_room_basement_theater_pot_lights`` OFF->ON at
  20:12:48.281 opens its own HA-only group;
* the reader step caused by the toggle (``mev-0ab774a90e1d7265``) has a
  one-cadence onset envelope 20:12:34.913809 .. 20:12:50.8566 (+91.859 W on
  ``refoss_main_panel_lights_ct1``), which *brackets* the toggle;
* the same physical switch also produced sibling-reader steps with the same
  envelope (``refoss_main_panel_l1`` etc.) and the HRV group claimed those via
  the broad cadence window / related-reader co-movement rule first.

The step must attach to the toggle group (the only open group whose HA change
lies inside the step's own envelope); the HRV group must not receive the light
delta and nothing may be marked ``ambiguous_step``.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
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

VERSIONS = VersionTriple(
    topology_version_id="topo-0", mapping_version_id="map-0", model_set_id="mset-0"
)
TIGHT = LagWindowConfig(
    floor_s=5.0, cadence_factor=1.0, skew_budget_s=0.0, max_half_window_s=900.0
)
CADENCE_S = 15.94


def _dt(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def _engine(tmp_path: Any) -> tuple[GroupingEngine, StepJournal]:
    repo = EvidenceRepository(Database(tmp_path / "single_toggle.db"))
    journal = StepJournal(max_age_s=3600.0)
    matcher = StepMatcher(
        journal,
        cadence=lambda reader: None,
        config=TIGHT,
        confirm_s=20.0,
        confirm_samples=2,
        default_cadence_s=CADENCE_S,
    )
    return GroupingEngine(versions=VERSIONS, repository=repo, step_matcher=matcher), journal


def _ha(entity: str, at: datetime, from_state: str, to_state: str, ctx: str) -> HAEvent:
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
        z_score=100.0,
        step_class=StepClass.SUSTAINED,
        onset_lo=onset_lo,
        onset_hi=onset_hi,
        pre_level_w=8.9,
        post_level_w=8.9 + delta,
        quality_score=0.95,
        detected_at=onset_hi,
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


def _light_group(groups: list[Any]) -> Any:
    for group in groups:
        if any(
            str(sub.kind) == "ha_state"
            and sub.observed_at == _dt("2026-12-26T20:12:48.281188Z")
            for sub in group.sub_events
        ):
            return group
    raise AssertionError("toggle group not formed")


def test_off_to_on_step_bracketing_toggle_attaches_to_toggle_group(
    tmp_path: Any,
) -> None:
    """Live OFF->ON shape: +91.859 W step lands on the toggle, not HRV."""
    engine, journal = _engine(tmp_path)
    hrv_at = _dt("2026-12-26T20:12:00.096504Z")
    hrv = HAEvent.make(
        entity_id="automation.upper_floor_hrv_socket_sync",
        observed_at=hrv_at,
        received_at=hrv_at,
        from_state="on",
        to_state="on",
        context_id="ctx-hrv",
        linked=False,
    )
    # Attribute change: same-state event with an attribute delta.
    hrv = hrv.model_copy(update={"attributes_delta": {"last_triggered": "x"}})
    engine.on_ha_event(hrv, now=hrv_at)
    hrv_step = _step(
        "mev-a89c4fd1bdc91a2d",
        "refoss_sub_panel_upper_floor_hrv",
        -1.708,
        _dt("2026-12-26T20:12:03.130852Z"),
        _dt("2026-12-26T20:12:17.912790Z"),
    )
    _deliver(engine, journal, hrv_step, at=_dt("2026-12-26T20:12:40Z"))

    toggle_at = _dt("2026-12-26T20:12:48.281188Z")
    engine.on_ha_event(
        _ha(
            "light.media_room_basement_theater_pot_lights",
            toggle_at,
            "off",
            "on",
            "ctx-toggle",
        ),
        now=toggle_at,
    )

    onset_lo = _dt("2026-12-26T20:12:34.913809Z")
    onset_hi = _dt("2026-12-26T20:12:50.856603Z")
    confirmed_at = _dt("2026-12-26T20:13:20Z")
    # Sibling reader steps from the same physical switch (same envelope).
    l1_step = _step("mev-0855bd06365aada1", "refoss_main_panel_l1", 140.1585, onset_lo, onset_hi)
    lights_step = _step("mev-0ab774a90e1d7265", "refoss_main_panel_lights_ct1", 91.859, onset_lo, onset_hi)
    _deliver(engine, journal, l1_step, at=confirmed_at)
    _deliver(engine, journal, lights_step, at=confirmed_at + timedelta(milliseconds=1))

    groups = engine.groups()
    light = _light_group(groups)
    assert "ambiguous_step" not in light.grouping_reasons
    light_deltas = [d for d in light.reader_deltas if d.reader_id == "refoss_main_panel_lights_ct1"]
    assert [(d.delta_w, d.completeness) for d in light_deltas] == [(91.859, "complete")]

    for group in groups:
        if group.group_id == light.group_id:
            continue
        assert not any(
            d.reader_id == "refoss_main_panel_lights_ct1" for d in group.reader_deltas
        ), "HRV group must not receive the light delta"
        assert not any(d.reader_id == "refoss_main_panel_l1" for d in group.reader_deltas)

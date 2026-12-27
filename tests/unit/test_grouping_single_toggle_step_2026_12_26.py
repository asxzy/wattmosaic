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
    # Live dev.22 topology (active CONTAINS edges): main_panel_l1 contains both
    # lights_ct1 and the upper-floor HRV reader (provisional).
    topology = FakeTopology.from_tree(
        {
            "refoss_main_panel_l1": {
                "refoss_main_panel_lights_ct1": {},
            },
            "refoss_sub_panel_l2": {
                "refoss_sub_panel_upper_floor_hrv": {},
            },
        }
    )
    mapping = FakeMapping.from_pairs(
        {
            ("device", "theater_pot"): "refoss_main_panel_lights_ct1",
            ("device", "hrv"): "refoss_sub_panel_upper_floor_hrv",
        }
    )
    links = {
        "light.media_room_basement_theater_pot_lights": (("device", "theater_pot"),),
        "automation.upper_floor_hrv_socket_sync": (("device", "hrv"),),
    }
    engine = GroupingEngine(
        versions=VERSIONS,
        repository=repo,
        topology=topology,
        step_matcher=matcher,
        mapping=mapping,
        link_resolver=lambda entity_id, at: links.get(entity_id, ()),
    )
    return engine, journal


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
        sigma_w=None if delta is None else 1.0,
        z_score=None if delta is None else 100.0,
        step_class=StepClass.DATA_GAP if delta is None else StepClass.SUSTAINED,
        onset_lo=onset_lo,
        onset_hi=onset_hi,
        pre_level_w=8.9,
        post_level_w=None if delta is None else 8.9 + delta,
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
        linked=True,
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
    # Sibling reader steps from the same physical switch.  The refoss_sub_panel_l2
    # step lands first and is topology-related to the HRV step (l2 contains
    # upper_floor_hrv): pre-fix that made the HRV group claim it, and its 2 s
    # coincidence window then swallowed the l1 and lights_ct1 steps too.
    l2_step = _step(
        "mev-5ac70e9e25f64205",
        "refoss_sub_panel_l2",
        8.0335,
        _dt("2026-12-26T20:12:36.019171Z"),
        _dt("2026-12-26T20:12:50.570150Z"),
    )
    l1_step = _step("mev-0855bd06365aada1", "refoss_main_panel_l1", 140.1585, onset_lo, onset_hi)
    lights_step = _step("mev-0ab774a90e1d7265", "refoss_main_panel_lights_ct1", 91.859, onset_lo, onset_hi)
    _deliver(engine, journal, l2_step, at=confirmed_at)
    _deliver(engine, journal, l1_step, at=confirmed_at + timedelta(milliseconds=1))
    _deliver(engine, journal, lights_step, at=confirmed_at + timedelta(milliseconds=2))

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


def test_hrv_group_keeps_its_own_delta_and_gets_no_light_delta(tmp_path: Any) -> None:
    """The competing HRV group keeps its HRV step and never receives the light delta."""
    engine, journal = _engine(tmp_path)
    hrv_at = _dt("2026-12-26T20:12:00.096504Z")
    hrv = HAEvent.make(
        entity_id="automation.upper_floor_hrv_socket_sync",
        observed_at=hrv_at,
        received_at=hrv_at,
        from_state="on",
        to_state="on",
        context_id="ctx-hrv",
        linked=True,
    ).model_copy(update={"attributes_delta": {"last_triggered": "x"}})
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
        _ha("light.media_room_basement_theater_pot_lights", toggle_at, "off", "on", "ctx-toggle"),
        now=toggle_at,
    )
    lo = _dt("2026-12-26T20:12:34.913809Z")
    hi = _dt("2026-12-26T20:12:50.856603Z")
    lights = _step("mev-0ab774a90e1d7265", "refoss_main_panel_lights_ct1", 91.859, lo, hi)
    _deliver(engine, journal, lights, at=_dt("2026-12-26T20:13:20Z"))
    groups = engine.groups()
    assert len(groups) == 2
    light = _light_group(groups)
    hrv_group = next(g for g in groups if g.group_id != light.group_id)
    assert [(d.reader_id, d.delta_w) for d in hrv_group.reader_deltas] == [
        ("refoss_sub_panel_upper_floor_hrv", -1.708)
    ]
    assert all(d.reader_id != "refoss_main_panel_lights_ct1" for d in hrv_group.reader_deltas)
    assert "ambiguous_step" not in hrv_group.grouping_reasons


def test_two_light_toggles_in_a_run_resolved_groups_stay_separate(tmp_path: Any) -> None:
    """Two sequential light toggles keep their own groups and deltas (no chaining)."""
    engine, journal = _engine(tmp_path)
    first_ha = _dt("2026-12-26T20:12:48.281188Z")
    engine.on_ha_event(
        _ha("light.media_room_basement_theater_pot_lights", first_ha, "off", "on", "ctx-1"),
        now=first_ha,
    )
    # ON step bracketing the first toggle.
    lo1 = _dt("2026-12-26T20:12:34.913809Z")
    hi1 = _dt("2026-12-26T20:12:50.856603Z")
    on_step = _step("mev-on", "refoss_main_panel_lights_ct1", 91.859, lo1, hi1)
    _deliver(engine, journal, on_step, at=_dt("2026-12-26T20:13:20Z"))

    second_ha = _dt("2026-12-26T20:15:26.391083Z")
    engine.on_ha_event(
        _ha("light.media_room_basement_theater_pot_lights", second_ha, "on", "off", "ctx-2"),
        now=second_ha,
    )
    lo2 = _dt("2026-12-26T20:15:20.800241Z")
    hi2 = _dt("2026-12-26T20:15:36.592864Z")
    off_step = _step("mev-off", "refoss_main_panel_lights_ct1", -91.747, lo2, hi2)
    _deliver(engine, journal, off_step, at=_dt("2026-12-26T20:18:04Z"))

    groups = engine.groups()
    assert len(groups) == 2
    by_open = sorted(groups, key=lambda g: g.opened_at)
    for group in by_open:
        assert "ambiguous_step" not in group.grouping_reasons
        deltas = [d for d in group.reader_deltas if d.reader_id == "refoss_main_panel_lights_ct1"]
        assert len(deltas) == 1 and deltas[0].delta_w is not None
    assert by_open[0].reader_deltas[0].delta_w == 91.859
    assert by_open[1].reader_deltas[0].delta_w == -91.747


def test_two_non_coincident_open_groups_inside_window_stay_ambiguous(tmp_path: Any) -> None:
    """Two open groups that are NOT inside the step envelope stay ambiguous.

    A narrow step envelope [20:12:34.9, 20:12:50.9] falls between two open HA
    groups (20:12:05 and 20:13:15) that are only inside the broad cadence
    window.  Neither is the coincidence: both get one justified None/missing
    delta, never the nearest pick (HB §18).
    """
    engine, journal = _engine(tmp_path)
    a = _dt("2026-12-26T20:12:05.000000Z")
    b = _dt("2026-12-26T20:13:15.000000Z")
    engine.on_ha_event(_ha("light.a", a, "off", "on", "ctx-a"), now=a)
    engine.on_ha_event(_ha("light.b", b, "off", "on", "ctx-b"), now=b)
    lo = _dt("2026-12-26T20:12:34.913809Z")
    hi = _dt("2026-12-26T20:12:50.856603Z")
    step = _step("mev-wide", "refoss_main_panel_lights_ct1", 200.0, lo, hi)
    _deliver(engine, journal, step, at=_dt("2026-12-26T20:13:20Z"))
    groups = engine.groups()
    assert len(groups) == 2
    for group in groups:
        assert "ambiguous_step" in group.grouping_reasons
        deltas = [
            d for d in group.reader_deltas if d.reader_id == "refoss_main_panel_lights_ct1"
        ]
        assert len(deltas) == 1
        assert deltas[0].delta_w is None
        assert deltas[0].completeness == "missing"


def test_reader_step_with_no_ha_toggle_forms_reader_only_group(tmp_path: Any) -> None:
    """A step with no HA change still forms its own reader-only group, numeric."""
    engine, journal = _engine(tmp_path)
    lo = _dt("2026-12-26T20:12:34.913809Z")
    hi = _dt("2026-12-26T20:12:50.856603Z")
    step = _step("mev-alone", "refoss_main_panel_lights_ct1", 50.0, lo, hi)
    _deliver(engine, journal, step, at=_dt("2026-12-26T20:13:20Z"))
    (group,) = engine.groups()
    assert any(d.reader_id == "refoss_main_panel_lights_ct1" and d.delta_w == 50.0 for d in group.reader_deltas)
    assert "ambiguous_step" not in group.grouping_reasons


def test_cadence_lag_step_attaches_to_toggle_when_envelope_contains_it(tmp_path: Any) -> None:
    """Late step whose envelope overlaps the toggle attaches via coincidence."""
    engine, journal = _engine(tmp_path)
    toggle_at = _dt("2026-12-26T20:12:48.281188Z")
    engine.on_ha_event(
        _ha("light.media_room_basement_theater_pot_lights", toggle_at, "off", "on", "ctx-toggle"),
        now=toggle_at,
    )
    # Envelope one cadence wide starting 1s before the toggle.
    lo = toggle_at - timedelta(seconds=1.0)
    hi = lo + timedelta(seconds=CADENCE_S)
    step = _step("mev-late", "refoss_main_panel_lights_ct1", 91.859, lo, hi)
    _deliver(engine, journal, step, at=toggle_at + timedelta(seconds=75))
    (group,) = engine.groups()
    assert "ambiguous_step" not in group.grouping_reasons
    assert any(d.delta_w == 91.859 for d in group.reader_deltas)


def test_absent_step_delta_is_none_never_zero(tmp_path: Any) -> None:
    """A matched step with no delta (data gap) stays None/missing."""
    engine, journal = _engine(tmp_path)
    toggle_at = _dt("2026-12-26T20:12:48.281188Z")
    engine.on_ha_event(
        _ha("light.media_room_basement_theater_pot_lights", toggle_at, "off", "on", "ctx-toggle"),
        now=toggle_at,
    )
    lo = _dt("2026-12-26T20:12:34.913809Z")
    hi = _dt("2026-12-26T20:12:50.856603Z")
    step = _step("mev-gap", "refoss_main_panel_lights_ct1", None, lo, hi)  # type: ignore[arg-type]
    _deliver(engine, journal, step, at=_dt("2026-12-26T20:13:20Z"))
    (group,) = engine.groups()
    deltas = [d for d in group.reader_deltas if d.reader_id == "refoss_main_panel_lights_ct1"]
    assert [(d.delta_w, d.completeness) for d in deltas] == [(None, "missing")]


def test_replay_live_numbers_off_to_on_and_on_to_off(tmp_path: Any) -> None:
    """Replay-style check with the live dev.22 numbers: both directions get deltas."""
    engine, journal = _engine(tmp_path)
    # HRV group opens first with its own HA and HRV step.
    hrv_at = _dt("2026-12-26T20:12:00.096504Z")
    hrv = HAEvent.make(
        entity_id="automation.upper_floor_hrv_socket_sync",
        observed_at=hrv_at,
        received_at=hrv_at,
        from_state="on",
        to_state="on",
        context_id="ctx-hrv",
        linked=True,
    ).model_copy(update={"attributes_delta": {"last_triggered": "x"}})
    engine.on_ha_event(hrv, now=hrv_at)
    _deliver(
        engine,
        journal,
        _step(
            "mev-a89c4fd1bdc91a2d",
            "refoss_sub_panel_upper_floor_hrv",
            -1.708,
            _dt("2026-12-26T20:12:03.130852Z"),
            _dt("2026-12-26T20:12:17.912790Z"),
        ),
        at=_dt("2026-12-26T20:12:40Z"),
    )
    # Toggle 1 OFF->ON.
    on_at = _dt("2026-12-26T20:12:48.281188Z")
    engine.on_ha_event(
        _ha("light.media_room_basement_theater_pot_lights", on_at, "off", "on", "ctx-on"),
        now=on_at,
    )
    _deliver(
        engine,
        journal,
        _step(
            "mev-l1-on",
            "refoss_main_panel_l1",
            140.1585,
            _dt("2026-12-26T20:12:34.913809Z"),
            _dt("2026-12-26T20:12:50.856603Z"),
        ),
        at=_dt("2026-12-26T20:13:20Z"),
    )
    _deliver(
        engine,
        journal,
        _step(
            "mev-0ab774a90e1d7265",
            "refoss_main_panel_lights_ct1",
            91.859,
            _dt("2026-12-26T20:12:34.913809Z"),
            _dt("2026-12-26T20:12:50.856603Z"),
        ),
        at=_dt("2026-12-26T20:13:20.001Z"),
    )
    # Toggle 2 ON->OFF.
    off_at = _dt("2026-12-26T20:15:26.391083Z")
    engine.on_ha_event(
        _ha("light.media_room_basement_theater_pot_lights", off_at, "on", "off", "ctx-off"),
        now=off_at,
    )
    _deliver(
        engine,
        journal,
        _step(
            "mev-759f0e566e94ed4f",
            "refoss_main_panel_lights_ct1",
            -91.747,
            _dt("2026-12-26T20:14:51.811736Z"),
            _dt("2026-12-26T20:15:07.805387Z"),
        ),
        at=_dt("2026-12-26T20:16:40Z"),
    )
    groups = engine.groups()
    # Three groups: HRV, OFF->ON light, ON->OFF light.
    assert len(groups) == 3
    for group in groups:
        assert "ambiguous_step" not in group.grouping_reasons
    on_group = next(
        g for g in groups if any(sub.observed_at == on_at for sub in g.sub_events)
    )
    off_group = next(
        g for g in groups if any(sub.observed_at == off_at for sub in g.sub_events)
    )
    on_delta = [d for d in on_group.reader_deltas if d.reader_id == "refoss_main_panel_lights_ct1"]
    off_delta = [d for d in off_group.reader_deltas if d.reader_id == "refoss_main_panel_lights_ct1"]
    assert [(d.delta_w, d.completeness) for d in on_delta] == [(91.859, "complete")]
    assert [(d.delta_w, d.completeness) for d in off_delta] == [(-91.747, "complete")]
    hrv_group = next(
        g for g in groups if g.group_id not in (on_group.group_id, off_group.group_id)
    )
    assert all(
        d.reader_id != "refoss_main_panel_lights_ct1" for d in hrv_group.reader_deltas
    )

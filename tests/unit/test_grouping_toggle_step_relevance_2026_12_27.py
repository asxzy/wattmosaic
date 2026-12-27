"""dev.26 live shape: reader step must join its linked toggle, not an unrelated HA group.

Live dev.26 (2026-12-27) evidence, encoded as pure fixtures:

* the theater pot lights toggle ``light.media_room_basement_theater_pot_lights``
  is linked/mapped to ``refoss_main_panel_lights_ct1``;
* the ON toggle at 07:10:48.55 opens its own HA-only group, but the ct1 step's
  own P3 onset envelope is ``[07:10:51.219851, 07:11:02.760946]`` (the first
  sample after the toggle was still at baseline, so the envelope starts 2.67 s
  AFTER the HA change).  An unrelated dense HA group (garage door entities
  going unavailable at 07:10:53.24) falls inside that envelope and captured the
  ct1 step; the toggle group instead captured the unrelated sibling
  ``refoss_main_panel_l2`` step (+208.7935), leaving the theater candidate with
  ``transition: null`` and no ON observation;
* the OFF toggle at 07:13:24.82 likewise lost its ct1 step (-91.4135) to an
  unrelated climate/HRV attribute group opened at 07:13:59.22 (cadence window),
  and again captured l2 (-89.191).

Root cause: ``on_reader_step`` target selection (the unique-envelope-bracket
pass and ``_open_step_targets`` / closed cadence targets) did not apply the
mapping/topology relevance scope already used by ``_attach_candidates``, so an
unlinked HA group could claim a reader step outside its scope.

The fix keeps every genuine ambiguity rule intact; these tests pin that the
linked toggle group receives its mapped ct1 delta in both directions and that
unrelated groups neither claim nor poison it.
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

TOGGLE_ENTITY = "light.media_room_basement_theater_pot_lights"
CT1 = "refoss_main_panel_lights_ct1"
L2 = "refoss_main_panel_l2"


def _dt(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def _engine(tmp_path: Any) -> tuple[GroupingEngine, StepJournal]:
    repo = EvidenceRepository(Database(tmp_path / "toggle_relevance.db"))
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
            L2: {},
        }
    )
    mapping = FakeMapping.from_pairs(
        {
            ("device", "theater_pot"): CT1,
        }
    )
    links = {
        TOGGLE_ENTITY: (("device", "theater_pot"),),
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
        z_score=100.0,
        step_class=StepClass.SUSTAINED,
        onset_lo=onset_lo,
        onset_hi=onset_hi,
        pre_level_w=100.0,
        post_level_w=100.0 + delta,
        quality_score=0.98,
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


def test_dev26_on_toggle_gets_mapped_ct1_step_not_unrelated_garage_group(
    tmp_path: Any,
) -> None:
    """ON: ct1 envelope starts 2.67 s after the toggle; garage group must not win."""
    engine, journal = _engine(tmp_path)
    earlier = _dt("2026-12-27T07:10:40.586000Z")
    engine.on_ha_event(
        _ha("binary_sensor.garage_door_two", earlier, "off", "on", "ctx-early"),
        now=earlier,
    )

    toggle_at = _dt("2026-12-27T07:10:48.549977Z")
    engine.on_ha_event(
        _ha(TOGGLE_ENTITY, toggle_at, "off", "on", "ctx-toggle-on"), now=toggle_at
    )

    # Unrelated dense HA group (garage entities going unavailable) opens inside
    # the ct1 envelope, 4.69 s after the toggle.
    garage_at = _dt("2026-12-27T07:10:53.235723Z")
    engine.on_ha_event(
        _ha(
            "binary_sensor.triple_garage_single_garage_door_opener_dry_contact_light",
            garage_at,
            "off",
            "unavailable",
            "ctx-garage-door",
        ),
        now=garage_at,
    )
    for i in range(5):
        extra = garage_at + timedelta(milliseconds=10 * (i + 1))
        engine.on_ha_event(
            _ha(
                f"binary_sensor.triple_garage_door_{i}",
                extra,
                "off",
                "unavailable",
                f"ctx-garage-door-{i}",
            ),
            now=extra,
        )

    l2_step = _step(
        "mev-dev26-l2-on",
        L2,
        208.7935,
        _dt("2026-12-27T07:10:35.309543Z"),
        _dt("2026-12-27T07:10:51.220121Z"),
    )
    _deliver(engine, journal, l2_step, at=_dt("2026-12-27T07:11:18.2Z"))

    ct1_step = _step(
        "mev-dev26-ct1-on",
        CT1,
        91.8705,
        _dt("2026-12-27T07:10:51.219851Z"),
        _dt("2026-12-27T07:11:02.760946Z"),
    )
    _deliver(engine, journal, ct1_step, at=_dt("2026-12-27T07:11:18.4Z"))

    groups = engine.groups()
    toggle = _group_with_ha(groups, toggle_at)
    ct1_deltas = [d for d in toggle.reader_deltas if d.reader_id == CT1]
    assert [(d.delta_w, d.completeness) for d in ct1_deltas] == [
        (91.8705, "complete")
    ]
    assert "ambiguous_step" not in toggle.grouping_reasons
    assert any(
        str(sub.kind) == "ha_state" and sub.observed_at == toggle_at
        for sub in toggle.sub_events
    )
    garage = _group_with_ha(groups, garage_at)
    assert all(d.reader_id != CT1 for d in garage.reader_deltas)
    assert "ambiguous_step" not in garage.grouping_reasons
    for group in groups:
        if group.group_id == toggle.group_id:
            continue
        assert not any(d.reader_id == CT1 for d in group.reader_deltas)
        assert "ambiguous_step" not in group.grouping_reasons


def test_dev26_off_toggle_gets_mapped_ct1_step_not_climate_hrv_group(
    tmp_path: Any,
) -> None:
    """OFF: ct1 envelope starts 9.6 s after the toggle; climate/HRV group must not win."""
    engine, journal = _engine(tmp_path)
    toggle_at = _dt("2026-12-27T07:13:24.823997Z")
    engine.on_ha_event(
        _ha(TOGGLE_ENTITY, toggle_at, "on", "off", "ctx-toggle-off"), now=toggle_at
    )

    l2_step = _step(
        "mev-dev26-l2-off",
        L2,
        -89.191,
        _dt("2026-12-27T07:13:03.166660Z"),
        _dt("2026-12-27T07:13:18.620476Z"),
    )
    _deliver(engine, journal, l2_step, at=_dt("2026-12-27T07:13:34.527Z"))

    # Unrelated open groups: an unlinked HA-only group at 07:13:31.189, then
    # the climate/HRV attribute group opened at 07:13:59.221.
    stray = _dt("2026-12-27T07:13:31.189000Z")
    engine.on_ha_event(
        _ha("binary_sensor.hall_motion", stray, "off", "on", "ctx-stray"), now=stray
    )
    climate_at = _dt("2026-12-27T07:13:59.221246Z")
    engine.on_ha_event(
        _ha(
            "climate.basement_master_bedroom_basement_bedrooms",
            climate_at,
            "off",
            "off",
            "ctx-climate",
            attrs={"temperature": 20.0},
        ),
        now=climate_at,
    )
    for i, at in enumerate(
        (
            _dt("2026-12-27T07:14:00.096864Z"),
            _dt("2026-12-27T07:14:00.097860Z"),
            _dt("2026-12-27T07:14:00.468167Z"),
            _dt("2026-12-27T07:14:00.469618Z"),
        )
    ):
        entity = (
            "automation.upper_floor_hrv_socket_sync"
            if i % 2 == 0
            else "automation.main_floor_hrv_socket_sync"
        )
        engine.on_ha_event(
            _ha(entity, at, "on", "on", f"ctx-hrv-{i}", attrs={"last_triggered": "x"}),
            now=at,
        )

    ct1_step = _step(
        "mev-dev26-ct1-off",
        CT1,
        -91.4135,
        _dt("2026-12-27T07:13:34.456647Z"),
        _dt("2026-12-27T07:13:49.667265Z"),
    )
    _deliver(engine, journal, ct1_step, at=_dt("2026-12-27T07:14:18.0Z"))

    groups = engine.groups()
    toggle = _group_with_ha(groups, toggle_at)
    ct1_deltas = [d for d in toggle.reader_deltas if d.reader_id == CT1]
    assert [(d.delta_w, d.completeness) for d in ct1_deltas] == [
        (-91.4135, "complete")
    ]
    assert "ambiguous_step" not in toggle.grouping_reasons
    assert any(
        str(sub.kind) == "ha_state" and sub.observed_at == toggle_at
        for sub in toggle.sub_events
    )
    climate = _group_with_ha(groups, climate_at)
    assert all(d.reader_id != CT1 for d in climate.reader_deltas)
    assert "ambiguous_step" not in climate.grouping_reasons
    for group in groups:
        if group.group_id == toggle.group_id:
            continue
        assert not any(d.reader_id == CT1 for d in group.reader_deltas)
        assert "ambiguous_step" not in group.grouping_reasons


def test_two_relevant_groups_inside_one_envelope_stay_contestable(
    tmp_path: Any,
) -> None:
    """Relevance only excludes unrelated groups; same-scope contention stays ambiguous."""
    repo = EvidenceRepository(Database(tmp_path / "contest.db"))
    journal = StepJournal(max_age_s=3600.0)
    matcher = StepMatcher(
        journal,
        cadence=lambda reader: None,
        config=TIGHT,
        confirm_s=20.0,
        confirm_samples=2,
        default_cadence_s=CADENCE_S,
    )
    topology = FakeTopology.from_tree({"refoss_main_panel_l1": {CT1: {}}, L2: {}})
    mapping = FakeMapping.from_pairs(
        {
            ("device", "theater_pot"): CT1,
            ("device", "strip_lights"): CT1,
        }
    )
    links = {
        TOGGLE_ENTITY: (("device", "theater_pot"),),
        "light.media_room_basement_strip_lights": (("device", "strip_lights"),),
    }
    engine = GroupingEngine(
        versions=VERSIONS,
        repository=repo,
        topology=topology,
        step_matcher=matcher,
        mapping=mapping,
        link_resolver=lambda entity_id, at: links.get(entity_id, ()),
    )
    lo = _dt("2026-12-27T07:10:51.219851Z")
    hi = _dt("2026-12-27T07:11:02.760946Z")
    a = _dt("2026-12-27T07:10:30.000000Z")
    b = _dt("2026-12-27T07:11:22.000000Z")
    engine.on_ha_event(_ha(TOGGLE_ENTITY, a, "off", "on", "ctx-a"), now=a)
    engine.on_ha_event(
        _ha("light.media_room_basement_strip_lights", b, "off", "on", "ctx-b"), now=b
    )
    step = _step("mev-contested", CT1, 50.0, lo, hi)
    _deliver(engine, journal, step, at=_dt("2026-12-27T07:11:18.4Z"))
    groups = engine.groups()
    assert len(groups) == 2
    for group in groups:
        ct1 = [d for d in group.reader_deltas if d.reader_id == CT1]
        assert ct1 and ct1[0].delta_w is None
        assert "ambiguous_step" in group.grouping_reasons

"""dev.36 — no-op / attribute-only / availability-only HA churn must not CONFIRM.

Recorded live payload ``ui-live-dev35-2026-12-28`` (engine 0.3.0-dev.34):

* ``grp-bf536dd3e31826de`` confirmed rev 3 with only ``climate.* off -> off``
  / ``heat -> heat`` attribute events plus ``refoss_main_panel_l1 +80.19 W``;
* ``grp-883bb6747aa41527`` confirmed rev 3 with only
  ``button.upper_deck_hot_tub_my_spa_reconnect unavailable -> unavailable``
  churn plus ``refoss_sub_panel_main_floor_humidifier +210.067 W``;
* ``grp-01fcc213e52a8b6c`` confirmed rev 4 with only six
  ``automation.*_sync on -> on`` attribute events plus L2/furnace steps;
* ``grp-2366af78a025d5a4`` confirmed rev 4 with no-op climate attributes and
  six ``button.triple_garage... unknown -> unavailable`` transitions.

A group CONFIRMS on a numeric reader delta only when the same group also
carries a genuine behavioural load state change (or no HA sub-event at all,
the reader-only step group).  Attribute-only / availability-only churn beside
an unrelated reader step stays UNRESOLVED — the delta has no candidate.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from wattmosaic_engine.contracts import (
    EventGroup,
    EventGroupStatus,
    HAEvent,
    MeasurementEvent,
    StepClass,
    VersionTriple,
)
from wattmosaic_engine.realtime.grouping import (
    DEFAULT_QUIET_S,
    NO_BEHAVIOURAL_CHANGE_REASON,
    GroupingEngine,
)
from wattmosaic_engine.storage.database import Database
from wattmosaic_engine.storage.repositories.evidence import EvidenceRepository

from tests.unit.test_not_independent_gate_dev29 import (
    _event,
    _fake_group,
    _FakeCore,
    _obs,
    _result,
)
from tests.unit.test_placement_learning_live_path import (
    _drain,
    _learning_core,
    _shutdown,
)
from tests.unit.test_v1b_runtime_regressions import T0 as RUNTIME_T0
from tests.unit.test_v1b_runtime_regressions import _link
from tests.unit.test_v1b_runtime_regressions import _step as _runtime_step

T0 = datetime(2026, 12, 28, 16, 51, 34, tzinfo=UTC)
VERSIONS = VersionTriple(
    topology_version_id="topo-1700",
    mapping_version_id="map-336",
    model_set_id="mset-8bd7f0514944",
)


@pytest.fixture()
def repo(tmp_path: Any) -> EvidenceRepository:
    return EvidenceRepository(Database(tmp_path / "churn.db"))


def _ha(
    entity: str,
    at: datetime,
    *,
    from_state: str,
    to_state: str,
    attrs: dict[str, Any] | None = None,
    ctx: str | None = None,
) -> HAEvent:
    return HAEvent.make(
        entity_id=entity,
        observed_at=at,
        received_at=at,
        from_state=from_state,
        to_state=to_state,
        attributes_delta=attrs or {},
        context_id=ctx,
        linked=False,
    )


def _step(reader: str, at: datetime, delta_w: float = 80.19) -> MeasurementEvent:
    return MeasurementEvent(
        event_id=f"mev-{reader}-{at.strftime('%H%M%S%f')}",
        reader_id=reader,
        delta_w=delta_w,
        sigma_w=6.4,
        z_score=12.0,
        step_class=StepClass.SUSTAINED,
        onset_lo=at,
        onset_hi=at + timedelta(seconds=15.0),
        pre_level_w=500.0,
        post_level_w=500.0 + delta_w,
        quality_score=0.95,
        detected_at=at + timedelta(seconds=20.0),
    )


def _close_groups(engine: GroupingEngine) -> list[EventGroup]:
    engine.tick(T0 + timedelta(seconds=DEFAULT_QUIET_S + 30))
    return engine.groups()


def _close_group(engine: GroupingEngine) -> EventGroup:
    groups = _close_groups(engine)
    assert len(groups) == 1
    return groups[0]


# --------------------------------------------------------------------------- #
# Grouping: churn beside an unrelated reader delta never CONFIRMS.
# --------------------------------------------------------------------------- #


def test_climate_same_state_attribute_pair_plus_delta_is_not_confirmed(
    repo: EvidenceRepository,
) -> None:
    """grp-bf536dd3e31826de: off->off / heat->heat climate attributes + l1 +80.19 W."""
    engine = GroupingEngine(versions=VERSIONS, repository=repo)
    engine.on_ha_event(
        _ha(
            "climate.basement_master_bedroom_basement_bedrooms",
            T0,
            from_state="off",
            to_state="off",
            attrs={"current_temperature": 19.5},
        ),
        now=T0,
    )
    second = T0 + timedelta(milliseconds=1)
    engine.on_ha_event(
        _ha(
            "climate.main_garage",
            second,
            from_state="heat",
            to_state="heat",
            attrs={"current_temperature": 15.0},
        ),
        now=second,
    )
    engine.on_reader_step(
        _step("refoss_main_panel_l1", T0 + timedelta(seconds=1), 80.19),
        now=T0 + timedelta(seconds=1),
    )
    before = engine.groups()[0]
    assert any(sub.kind == "ha_attribute" for sub in before.sub_events)
    # The delta is kept visible as evidence, never hidden; the lifecycle stays
    # unresolved because there is no behavioural load state change.
    group = _close_group(engine)
    assert group.status == EventGroupStatus.UNRESOLVED
    assert [d.delta_w for d in group.reader_deltas] == [pytest.approx(80.19)]
    assert NO_BEHAVIOURAL_CHANGE_REASON in group.grouping_reasons


def test_availability_only_button_churn_plus_delta_is_not_confirmed(
    repo: EvidenceRepository,
) -> None:
    """grp-883bb6747aa41527: button unavailable->unavailable + humidifier step."""
    engine = GroupingEngine(versions=VERSIONS, repository=repo)
    engine.on_ha_event(
        _ha(
            "button.upper_deck_hot_tub_my_spa_reconnect",
            T0,
            from_state="unavailable",
            to_state="unavailable",
        ),
        now=T0,
    )
    engine.on_reader_step(
        _step("refoss_sub_panel_main_floor_humidifier", T0 + timedelta(seconds=1), 210.067),
        now=T0 + timedelta(seconds=1),
    )
    group = _close_group(engine)
    assert group.status == EventGroupStatus.UNRESOLVED
    assert NO_BEHAVIOURAL_CHANGE_REASON in group.grouping_reasons


def test_automation_sync_on_to_on_plus_delta_is_not_confirmed(
    repo: EvidenceRepository,
) -> None:
    """grp-01fcc213e52a8b6c: automation.*_sync on->on attributes + L2/furnace."""
    engine = GroupingEngine(versions=VERSIONS, repository=repo)
    at = T0
    for i, entity in enumerate(
        (
            "automation.main_floor_fan_socket_sync",
            "automation.main_floor_hrv_socket_sync",
            "automation.upper_floor_hrv_socket_sync",
        )
    ):
        stamp = at + timedelta(milliseconds=50 * i)
        engine.on_ha_event(
            _ha(
                entity,
                stamp,
                from_state="on",
                to_state="on",
                attrs={"last_triggered": "x"},
            ),
            now=stamp,
        )
    engine.on_reader_step(
        _step("refoss_main_panel_l2", T0 + timedelta(seconds=1), 180.883),
        now=T0 + timedelta(seconds=1),
    )
    engine.on_reader_step(
        _step("refoss_main_panel_main_floor_furnace", T0 + timedelta(seconds=1), 3.609),
        now=T0 + timedelta(seconds=1),
    )
    group = _close_group(engine)
    assert group.status == EventGroupStatus.UNRESOLVED
    assert NO_BEHAVIOURAL_CHANGE_REASON in group.grouping_reasons


def test_unknown_to_unavailable_button_churn_plus_delta_is_not_confirmed(
    repo: EvidenceRepository,
) -> None:
    """grp-2366af78a025d5a4: unknown->unavailable buttons + large reader steps."""
    engine = GroupingEngine(versions=VERSIONS, repository=repo)
    for i in range(6):
        stamp = T0 + timedelta(milliseconds=10 * i)
        engine.on_ha_event(
            _ha(
                f"button.triple_garage_door_{i}",
                stamp,
                from_state="unknown",
                to_state="unavailable",
            ),
            now=stamp,
        )
    engine.on_reader_step(
        _step("refoss_sub_panel_l2", T0 + timedelta(seconds=1), -1436.224),
        now=T0 + timedelta(seconds=1),
    )
    group = _close_group(engine)
    assert group.status == EventGroupStatus.UNRESOLVED
    assert NO_BEHAVIOURAL_CHANGE_REASON in group.grouping_reasons


def test_genuine_light_toggle_with_step_still_confirms(repo: EvidenceRepository) -> None:
    engine = GroupingEngine(versions=VERSIONS, repository=repo)
    engine.on_ha_event(
        _ha("light.lamp", T0, from_state="off", to_state="on"),
        now=T0,
    )
    engine.on_reader_step(
        _step("ct_a", T0 + timedelta(seconds=1), 45.0),
        now=T0 + timedelta(seconds=1),
    )
    group = _close_group(engine)
    assert group.status == EventGroupStatus.CONFIRMED
    assert NO_BEHAVIOURAL_CHANGE_REASON not in group.grouping_reasons


def test_reader_only_step_group_with_no_ha_sub_events_still_confirms(
    repo: EvidenceRepository,
) -> None:
    engine = GroupingEngine(versions=VERSIONS, repository=repo)
    engine.on_reader_step(_step("ct_a", T0, 45.0), now=T0)
    group = _close_group(engine)
    assert group.status == EventGroupStatus.CONFIRMED


def test_initial_state_report_with_no_prior_state_is_a_state_change(
    repo: EvidenceRepository,
) -> None:
    """A first HA state report (no prior state) is a real state change.

    The HB §17 replay stream (and HA's first state_changed for an entity) has
    no previous state, so ``from_state`` is ``None`` and ``to_state`` is a
    present behavioural state.  Only an absent/unavailable ``to_state`` or a
    transition *out of* ``unknown``/``unavailable`` is availability churn.
    """
    engine = GroupingEngine(versions=VERSIONS, repository=repo)
    engine.on_ha_event(
        _ha("light.lamp", T0, from_state=None, to_state="on"),
        now=T0,
    )
    engine.on_reader_step(
        _step("ct_a", T0 + timedelta(seconds=1), 45.0),
        now=T0 + timedelta(seconds=1),
    )
    group = _close_group(engine)
    assert group.status == EventGroupStatus.CONFIRMED
    assert NO_BEHAVIOURAL_CHANGE_REASON not in group.grouping_reasons


def test_transition_to_unavailable_is_availability_churn_not_a_state_change(
    repo: EvidenceRepository,
) -> None:
    engine = GroupingEngine(versions=VERSIONS, repository=repo)
    engine.on_ha_event(
        _ha("switch.lamp", T0, from_state="on", to_state="unavailable"),
        now=T0,
    )
    engine.on_reader_step(
        _step("ct_a", T0 + timedelta(seconds=1), 45.0),
        now=T0 + timedelta(seconds=1),
    )
    group = _close_group(engine)
    assert group.status == EventGroupStatus.UNRESOLVED
    assert NO_BEHAVIOURAL_CHANGE_REASON in group.grouping_reasons


def test_own_wattmosaic_output_is_not_a_behavioural_state_change(
    repo: EvidenceRepository,
) -> None:
    engine = GroupingEngine(versions=VERSIONS, repository=repo)
    engine.on_ha_event(
        _ha(
            "binary_sensor.dev_auto_lamp_running",
            T0,
            from_state="off",
            to_state="on",
        ),
        now=T0,
    )
    engine.on_reader_step(
        _step("ct_a", T0 + timedelta(seconds=1), 45.0),
        now=T0 + timedelta(seconds=1),
    )
    group = _close_group(engine)
    assert group.status == EventGroupStatus.UNRESOLVED
    assert NO_BEHAVIOURAL_CHANGE_REASON in group.grouping_reasons


def test_non_behavioural_sensor_domain_is_not_a_behavioural_state_change(
    repo: EvidenceRepository,
) -> None:
    engine = GroupingEngine(versions=VERSIONS, repository=repo)
    engine.on_ha_event(
        _ha("sensor.kettle_plug_power", T0, from_state="0", to_state="1800"),
        now=T0,
    )
    engine.on_reader_step(
        _step("ct_a", T0 + timedelta(seconds=1), 45.0),
        now=T0 + timedelta(seconds=1),
    )
    group = _close_group(engine)
    assert group.status == EventGroupStatus.UNRESOLVED
    assert NO_BEHAVIOURAL_CHANGE_REASON in group.grouping_reasons


def test_attribute_churn_only_without_delta_stays_unresolved(repo: EvidenceRepository) -> None:
    engine = GroupingEngine(versions=VERSIONS, repository=repo)
    engine.on_ha_event(
        _ha(
            "automation.upper_floor_hrv_socket_sync",
            T0,
            from_state="on",
            to_state="on",
            attrs={"last_triggered": "x"},
        ),
        now=T0,
    )
    group = _close_group(engine)
    assert group.status == EventGroupStatus.UNRESOLVED


# --------------------------------------------------------------------------- #
# Learning: churn-only groups never create a confirmed observation; the
# independence gate does not treat churn as an unexplained sibling.
# --------------------------------------------------------------------------- #


def test_climate_attribute_churn_plus_delta_creates_no_confirmed_learning_observation() -> None:
    core, now, _worker = _learning_core({"lamp": "ct_a"})
    try:
        _link(core, "light.lamp", "lamp")
        for i, (entity, from_state, to_state, attrs) in enumerate(
            (
                (
                    "climate.basement_master_bedroom_basement_bedrooms",
                    "off",
                    "off",
                    {"current_temperature": 19.5},
                ),
                ("climate.main_garage", "heat", "heat", {"current_temperature": 15.0}),
            )
        ):
            stamp = RUNTIME_T0 + timedelta(milliseconds=10 * i)
            event = HAEvent.make(
                entity_id=entity,
                observed_at=stamp,
                received_at=stamp,
                from_state=from_state,
                to_state=to_state,
                attributes_delta=attrs,
                linked=False,
            )
            core.grouping_engine.on_ha_event(event, now=stamp)
        core.grouping_engine.on_reader_step(
            _runtime_step("ct_a", RUNTIME_T0 - timedelta(seconds=10), 45.0),
            now=RUNTIME_T0,
        )
        _drain(core)
        now[0] = RUNTIME_T0 + timedelta(minutes=5)
        core.tick_groups(now[0])
        published = _drain(core)
        rows = core.db.repos.learning.observations("lamp")
        # The churn-only group must not publish a CONFIRMED observation (the
        # live shape confirmed it and rejected it as not_independent).
        assert all(
            not (row["status"] == "confirmed" and row["rejection_reason"] is None)
            for row in rows
        ), f"churn-only group was confirmed for learning: {rows}"
        assert not any(
            getattr(result, "status", None) == EventGroupStatus.CONFIRMED
            for result, _bundle in published
        )
    finally:
        _shutdown(core)


def test_gate_ignores_climate_same_state_and_automation_sync_churn() -> None:
    """grp-bf536dd3e31826de / automation sync shape: churn is not a sibling."""
    core, now, _worker = _learning_core({"lamp": "ct_a"})
    try:
        _link(core, "light.lamp", "lamp")
        lamp_event = HAEvent.make(
            entity_id="light.lamp",
            observed_at=RUNTIME_T0,
            received_at=RUNTIME_T0,
            from_state="off",
            to_state="on",
            linked=True,
        )
        core.grouping_engine.on_ha_event(lamp_event, now=RUNTIME_T0)
        for i, entity in enumerate(
            (
                "climate.main_garage",
                "automation.upper_floor_hrv_socket_sync",
                "button.upper_deck_hot_tub_my_spa_reconnect",
            )
        ):
            from_state, to_state = (
                ("unavailable", "unavailable")
                if entity.startswith("button")
                else ("on", "on")
            )
            stamp = RUNTIME_T0 + timedelta(milliseconds=10 * i)
            event = HAEvent.make(
                entity_id=entity,
                observed_at=stamp,
                received_at=stamp,
                from_state=from_state,
                to_state=to_state,
                attributes_delta={} if entity.startswith("button") else {"last_triggered": "x"},
                linked=False,
            )
            core.grouping_engine.on_ha_event(event, now=stamp)
        core.grouping_engine.on_reader_step(
            _runtime_step("ct_a", RUNTIME_T0 - timedelta(seconds=10), 45.0),
            now=RUNTIME_T0,
        )
        _drain(core)
        now[0] = RUNTIME_T0 + timedelta(minutes=5)
        core.tick_groups(now[0])
        published = _drain(core)
        assert published and published[-1][0].status == EventGroupStatus.CONFIRMED
        group = published[-1][1]["group"]
        result = published[-1][0]
        observations = core._learning_observations(  # noqa: SLF001
            result, group, published[-1][1]
        )
        verdict = core._independent_subjects(  # noqa: SLF001
            group, result, published[-1][1], observations
        )
        assert verdict and all(verdict.values())
        rows = core.db.repos.learning.observations("lamp")
        assert len(rows) == 1
        assert rows[0]["status"] == "confirmed"
        assert rows[0]["rejection_reason"] is None
    finally:
        _shutdown(core)


def test_direct_gate_mixed_behavioural_toggle_and_churn_is_independent() -> None:
    toggle = _event("light.lamp", "off", "on")
    climate = _event("climate.main_garage", "heat", "heat")
    climate = climate.model_copy(update={"attributes_delta": {"current_temperature": 15.0}})
    automation = _event("automation.upper_floor_hrv_socket_sync", "on", "on")
    automation = automation.model_copy(update={"attributes_delta": {"last_triggered": "x"}})
    button = _event("button.upper_deck_hot_tub_my_spa_reconnect", "unavailable", "unavailable")
    group = _fake_group(
        [
            (toggle, "ha_state"),
            (climate, "ha_attribute"),
            (automation, "ha_attribute"),
            (button, "ha_state"),
        ]
    )
    events = {
        toggle.event_id: toggle,
        climate.event_id: climate,
        automation.event_id: automation,
        button.event_id: button,
    }
    core = _FakeCore(events)
    bundle = {
        "ha_events": events,
        "ha_subjects": {toggle.event_id: (("device", "lamp"),)},
    }
    result = _result("lamp")
    assert core._independent_subjects(group, result, bundle, [_obs("lamp")]) == {"lamp": True}  # noqa: SLF001


def test_direct_gate_churn_only_is_not_an_unexplained_sibling() -> None:
    """Attribute/availability-only churn is noise, not a concurrent load change."""
    attr = _event("light.lamp", "on", "on").model_copy(
        update={"attributes_delta": {"brightness": 100}}
    )
    climate = _event("climate.main_garage", "heat", "heat").model_copy(
        update={"attributes_delta": {"current_temperature": 15.0}}
    )
    button = _event(
        "button.upper_deck_hot_tub_my_spa_reconnect", "unavailable", "unavailable"
    )
    group = _fake_group(
        [
            (attr, "ha_attribute"),
            (climate, "ha_attribute"),
            (button, "ha_state"),
        ]
    )
    events = {attr.event_id: attr, climate.event_id: climate, button.event_id: button}
    core = _FakeCore(events)
    bundle = {
        "ha_events": events,
        "ha_subjects": {attr.event_id: (("device", "lamp"),)},
    }
    result = _result("lamp")
    assert core._independent_subjects(group, result, bundle, [_obs("lamp")]) == {"lamp": True}  # noqa: SLF001

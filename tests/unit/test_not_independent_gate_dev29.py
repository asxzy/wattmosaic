"""Dev.29 fix A: the `not_independent` learning gate ignores HA noise.

Live learning was starved: 485 of 508 persisted observations were rejected
`gate_rejected:not_independent`.  ``_independent_subjects`` in
``core/runtime.py`` counted *every* HA sub-event in a group whose entity was not
linked to a subject the solver explained as an unexplained sibling.  Live groups
are full of HA traffic that is not a load switching:

* attribute-only updates (``HA_ATTRIBUTE``: same state, only attributes
  changed, e.g. ``automation.*_sync`` ``last_triggered``);
* availability flaps (``unavailable``/``unknown`` <-> state);
* WattMosaic's own output entities (``sensor.dev_auto_*``,
  ``binary_sensor.dev_auto_*``, ``sensor.wattmosaic_*`` ...) that leaked in
  before the own-entity filter hardened;
* non-behavioural telemetry domains (numeric ``sensor`` / ``select``).

Genuine behavioural state changes of another unlinked device (a boiler flame
``binary_sensor``, a ``switch.*``, another ``light.*``) must stay blocking: the
independence rule exists so a shared step is not attributed to a device when an
unexplained sibling also changed.
"""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from wattmosaic_engine.contracts import (
    EventGroup,
    EventGroupStatus,
    EvidenceRef,
    HAEvent,
    SubEvent,
    SubEventKind,
    VersionTriple,
)
from wattmosaic_engine.core.runtime import RuntimeMixin
from wattmosaic_engine.ingestion.normalize import is_own_entity

from tests.unit.test_placement_learning_live_path import (
    _drain,
    _learning_core,
    _shutdown,
)
from tests.unit.test_v1b_runtime_regressions import T0, _link, _step

VT = VersionTriple(
    topology_version_id="topo-1",
    mapping_version_id="map-1",
    model_set_id="mset-1",
)


def _publish(
    *,
    events: list[tuple[str, str, str, dict[str, Any]]] | None = None,
    links: list[tuple[str, str]] | None = None,
    delta_w: float = 45.0,
    with_step: bool = True,
) -> tuple[list[Any], list[dict[str, Any]]]:
    """Drive a real core through one publish; return (published, observations)."""
    core, now, _worker = _learning_core({"lamp": "ct_a"})
    try:
        for entity, target in links or []:
            _link(core, entity, target)
        for entity, from_state, to_state, attrs in events or []:
            event = HAEvent.make(
                entity_id=entity,
                observed_at=T0,
                received_at=T0,
                from_state=from_state,
                to_state=to_state,
                attributes_delta=attrs,
                linked=any(entity == link_entity for link_entity, _ in (links or [])),
            )
            core.grouping_engine.on_ha_event(event, now=T0)
        if with_step:
            core.grouping_engine.on_reader_step(
                _step("ct_a", T0 - timedelta(seconds=10), delta_w), now=T0
            )
        _drain(core)
        now[0] = T0 + timedelta(minutes=5)
        core.tick_groups(now[0])
        published = _drain(core)
        rows = core.db.repos.learning.observations("lamp")
        return published, rows
    finally:
        _shutdown(core)


def _lamp_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [row for row in rows if row["subject_id"] == "lamp"]


# --------------------------------------------------------------------------- #
# Noise categories that must no longer block a confirmed observation.
# --------------------------------------------------------------------------- #


def test_attribute_only_unlinked_noise_does_not_block_learning() -> None:
    published, rows = _publish(
        events=[
            ("light.lamp", "off", "on", {"brightness": 255}),
            ("automation.upper_floor_hrv_socket_sync", "on", "on", {"last_triggered": "x"}),
        ],
        links=[("light.lamp", "lamp")],
    )
    assert published and published[-1][0].status == EventGroupStatus.CONFIRMED
    lamp_rows = _lamp_rows(rows)
    assert len(lamp_rows) == 1
    assert lamp_rows[0]["status"] == "confirmed"
    assert lamp_rows[0]["rejection_reason"] is None


@pytest.mark.parametrize(
    ("from_state", "to_state"),
    [("unavailable", "off"), ("off", "unavailable"), ("unknown", "on"), ("on", "unknown")],
)
def test_availability_flap_of_another_entity_does_not_block_learning(
    from_state: str, to_state: str
) -> None:
    published, rows = _publish(
        events=[
            ("light.lamp", "off", "on", {}),
            ("binary_sensor.garage_door", from_state, to_state, {}),
        ],
        links=[("light.lamp", "lamp")],
    )
    assert published and published[-1][0].status == EventGroupStatus.CONFIRMED
    lamp_rows = _lamp_rows(rows)
    assert len(lamp_rows) == 1
    assert lamp_rows[0]["status"] == "confirmed"
    assert lamp_rows[0]["rejection_reason"] is None


@pytest.mark.parametrize(
    ("entity", "from_state", "to_state"),
    [
        ("sensor.dev_auto_lamp_data_quality", "good", "degraded"),
        ("binary_sensor.dev_auto_lamp_running", "off", "on"),
        ("sensor.pd_from_ha_plug_confidence", "high", "low"),
        ("binary_sensor.pd_from_ha_plug_running", "off", "on"),
        ("sensor.wattmosaic_integration_engine_status", "ok", "degraded"),
        ("binary_sensor.wattmosaic_integration_active_learning", "off", "on"),
        ("binary_sensor.wattmosaic_engine_active_learning_2", "off", "on"),
    ],
)
def test_own_output_state_changes_without_platform_metadata_do_not_block_learning(
    entity: str, from_state: str, to_state: str
) -> None:
    published, rows = _publish(
        events=[
            ("light.lamp", "off", "on", {}),
            (entity, from_state, to_state, {}),
        ],
        links=[("light.lamp", "lamp")],
    )
    assert published and published[-1][0].status == EventGroupStatus.CONFIRMED
    lamp_rows = _lamp_rows(rows)
    assert len(lamp_rows) == 1
    assert lamp_rows[0]["status"] == "confirmed"
    assert lamp_rows[0]["rejection_reason"] is None


@pytest.mark.parametrize(
    ("entity", "from_state", "to_state"),
    [
        ("sensor.kettle_plug_power", "0", "1800"),
        ("sensor.hall_temperature", "20.5", "21.0"),
        ("select.dishwasher_program", "eco", "intensive"),
        ("input_select.house_mode", "home", "away"),
        ("update.wattmosaic_engine", "on", "off"),
        ("number.boiler_setpoint", "20", "21"),
        ("automation.hall_motion", "on", "off"),
    ],
)
def test_non_behavioural_telemetry_domains_do_not_block_learning(
    entity: str, from_state: str, to_state: str
) -> None:
    published, rows = _publish(
        events=[
            ("light.lamp", "off", "on", {}),
            (entity, from_state, to_state, {}),
        ],
        links=[("light.lamp", "lamp")],
    )
    assert published and published[-1][0].status == EventGroupStatus.CONFIRMED
    lamp_rows = _lamp_rows(rows)
    assert len(lamp_rows) == 1
    assert lamp_rows[0]["status"] == "confirmed"
    assert lamp_rows[0]["rejection_reason"] is None


# --------------------------------------------------------------------------- #
# Genuine unexplained concurrent load changes stay blocking.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("entity", "from_state", "to_state"),
    [
        ("binary_sensor.boiler_burner_flame", "on", "off"),
        ("switch.other_load", "on", "off"),
        ("light.other_lamp", "off", "on"),
    ],
)
def test_genuine_unlinked_concurrent_load_change_still_blocks_learning(
    entity: str, from_state: str, to_state: str
) -> None:
    _published, rows = _publish(
        events=[
            ("light.lamp", "off", "on", {}),
            (entity, from_state, to_state, {}),
        ],
        links=[("light.lamp", "lamp")],
    )
    lamp_rows = _lamp_rows(rows)
    assert len(lamp_rows) == 1
    assert lamp_rows[0]["status"] == "rejected"
    assert lamp_rows[0]["rejection_reason"] == "not_independent"


def test_genuine_concurrent_change_linked_to_an_explained_subject_is_independent() -> None:
    published, rows = _publish(
        events=[
            ("light.lamp", "off", "on", {}),
            ("switch.fan", "off", "on", {}),
        ],
        links=[("light.lamp", "lamp"), ("switch.fan", "lamp")],
    )
    assert published and published[-1][0].status == EventGroupStatus.CONFIRMED
    lamp_rows = _lamp_rows(rows)
    assert len(lamp_rows) == 1
    assert lamp_rows[0]["status"] == "confirmed"
    assert lamp_rows[0]["rejection_reason"] is None


# --------------------------------------------------------------------------- #
# Attribute-only-only groups must not become an accidental confirmation.
# --------------------------------------------------------------------------- #


def test_attribute_only_only_group_is_not_confirmed_by_the_noise_filter() -> None:
    """An attribute update never proves a load switched (candidates.py rule).

    The group's only HA sub-event is an attribute-only change linked to the
    lamp: it carries no state transition, so the learning gate must not confirm
    it as a state-change observation.
    """
    _published, rows = _publish(
        events=[("light.lamp", "on", "on", {"brightness": 100})],
        links=[("light.lamp", "lamp")],
    )
    lamp_rows = _lamp_rows(rows)
    assert all(
        not (row["status"] == "confirmed" and row["rejection_reason"] is None)
        for row in lamp_rows
    ), f"an attribute-only group was confirmed: {lamp_rows}"


def test_no_ha_sub_events_remains_independent() -> None:
    core, now, _worker = _learning_core({"lamp": "ct_a"})
    try:
        core.grouping_engine.on_reader_step(
            _step("ct_a", T0 - timedelta(seconds=10), 45.0), now=T0
        )
        _drain(core)
        now[0] = T0 + timedelta(minutes=5)
        core.tick_groups(now[0])
        published = _drain(core)

        group = published[-1][1]["group"]
        result = published[-1][0]
        observations = core._learning_observations(result, group, published[-1][1])  # noqa: SLF001
        # No observation is built for a group without HA evidence (the candidate
        # has no transition and the pure builder still yields one only for an
        # identifiable estimate); the independence check itself defaults to True.
        assert core._independent_subjects(group, result, published[-1][1], observations) in (
            {},
            {str(o.subject_id): True for o in observations},
        )
    finally:
        _shutdown(core)


# --------------------------------------------------------------------------- #
# is_own_entity prefix hardening (no platform metadata).
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "entity",
    [
        "sensor.dev_auto_lamp_data_quality",
        "binary_sensor.dev_auto_lamp_running",
        "sensor.pd_from_ha_plug_confidence",
        "binary_sensor.pd_from_ha_plug_running",
        "sensor.wattmosaic_engine_total_incoming_power",
        "binary_sensor.wattmosaic_engine_active_learning",
        "sensor.wattmosaic_integration_engine_status",
        "binary_sensor.wattmosaic_integration_active_learning",
    ],
)
def test_is_own_entity_recognises_wattmosaic_output_without_platform(entity: str) -> None:
    assert is_own_entity(entity) is True
    assert is_own_entity(entity, None) is True


@pytest.mark.parametrize(
    "entity",
    [
        "light.lamp",
        "switch.other_load",
        "binary_sensor.boiler_burner_flame",
        "sensor.kettle_plug_power",
    ],
)
def test_is_own_entity_keeps_real_ha_entities_eligible(entity: str) -> None:
    assert is_own_entity(entity) is False
    assert is_own_entity(entity, "matter") is False


# --------------------------------------------------------------------------- #
# Direct _independent_subjects unit tests with a fake group/bundle.
# --------------------------------------------------------------------------- #


class _FakeCore(RuntimeMixin):
    """Bare runtime mixin with the two event lookups the gate may consult."""

    def __init__(
        self,
        events: dict[str, HAEvent],
        *,
        stored: dict[str, HAEvent] | None = None,
    ) -> None:
        self._events = events
        self._stored = stored or {}

    def _bundle_ha_events(self, group: EventGroup) -> dict[str, HAEvent]:
        # Mirrors RuntimeMixin._bundle_ha_events: live events first, then the
        # persisted ha_event_record fallback.
        loaded = dict(self._events)
        for sub_event in getattr(group, "sub_events", ()):
            ref = getattr(sub_event, "ref", None)
            if getattr(ref, "kind", None) != "ha_event":
                continue
            event_id = str(ref.id)
            if event_id not in loaded and event_id in self._stored:
                loaded[event_id] = self._stored[event_id]
        return loaded

    def ha_event_record(self, event_id: str) -> HAEvent | None:
        return self._stored.get(event_id)


def _fake_group(
    events: list[tuple[HAEvent, SubEventKind | None]],
    *,
    with_step: bool = True,
) -> EventGroup:
    subs: list[SubEvent] = []
    for event, kind in events:
        if kind is not None:
            subs.append(
                SubEvent(
                    sub_event_id=f"sub-{event.event_id}",
                    kind=kind,
                    ref=EvidenceRef(kind="ha_event", id=event.event_id),
                    observed_at=T0,
                    timestamp_uncertainty_s=0.0,
                )
            )
        else:
            # A malformed/legacy sub-event whose kind is missing entirely.
            subs.append(
                SimpleNamespace(  # type: ignore[arg-type]
                    sub_event_id=f"sub-{event.event_id}",
                    ref=EvidenceRef(kind="ha_event", id=event.event_id),
                    observed_at=T0,
                )
            )
    if with_step:
        subs.append(
            SubEvent(
                sub_event_id="sub-step",
                kind=SubEventKind.READER_STEP,
                ref=EvidenceRef(kind="event_evidence", id="evd-1"),
                observed_at=T0,
                timestamp_uncertainty_s=1.0,
            )
        )
    return EventGroup(
        group_id="grp-fake",
        revision=1,
        status=EventGroupStatus.CONFIRMED,
        opened_at=T0,
        closed_at=T0 + timedelta(seconds=10),
        sub_events=subs,
        versions=VT,
    )


def _result(*subjects: str) -> Any:
    return SimpleNamespace(
        candidates=[
            SimpleNamespace(subject_id=subject, subject_kind="device") for subject in subjects
        ],
        group_estimates=[],
    )


def _obs(subject: str) -> Any:
    return SimpleNamespace(subject_id=subject)


def _event(entity: str, from_state: str, to_state: str) -> HAEvent:
    return HAEvent.make(
        entity_id=entity,
        observed_at=T0,
        received_at=T0,
        from_state=from_state,
        to_state=to_state,
        linked=True,
    )


def test_direct_gate_ignores_attribute_and_availability_noise() -> None:
    toggle = _event("light.lamp", "off", "on")
    attr = _event("automation.sync", "on", "on")
    attr = attr.model_copy(update={"attributes_delta": {"last_triggered": "x"}})
    avail = _event("binary_sensor.garage_door", "unavailable", "off")
    group = _fake_group(
        [
            (toggle, SubEventKind.HA_STATE),
            (attr, SubEventKind.HA_ATTRIBUTE),
            (avail, SubEventKind.HA_STATE),
        ]
    )
    core = _FakeCore({toggle.event_id: toggle, attr.event_id: attr, avail.event_id: avail})
    bundle = {
        "ha_events": {toggle.event_id: toggle, attr.event_id: attr, avail.event_id: avail},
        "ha_subjects": {toggle.event_id: (("device", "lamp"),), attr.event_id: (), avail.event_id: ()},
    }
    result = _result("lamp")
    verdict = core._independent_subjects(group, result, bundle, [_obs("lamp")])  # noqa: SLF001
    assert verdict == {"lamp": True}


def test_direct_gate_ignores_own_output_and_telemetry_but_not_genuine_sibling() -> None:
    toggle = _event("light.lamp", "off", "on")
    own = _event("binary_sensor.dev_auto_lamp_running", "off", "on")
    telemetry = _event("sensor.kettle_plug_power", "0", "1800")
    group = _fake_group(
        [
            (toggle, SubEventKind.HA_STATE),
            (own, SubEventKind.HA_STATE),
            (telemetry, SubEventKind.HA_STATE),
        ]
    )
    events = {toggle.event_id: toggle, own.event_id: own, telemetry.event_id: telemetry}
    core = _FakeCore(events)
    bundle = {
        "ha_events": events,
        "ha_subjects": {toggle.event_id: (("device", "lamp"),), own.event_id: (), telemetry.event_id: ()},
    }
    result = _result("lamp")
    assert core._independent_subjects(group, result, bundle, [_obs("lamp")]) == {"lamp": True}  # noqa: SLF001

    sibling = _event("switch.other_load", "on", "off")
    group2 = _fake_group([(toggle, SubEventKind.HA_STATE), (sibling, SubEventKind.HA_STATE)])
    events2 = {toggle.event_id: toggle, sibling.event_id: sibling}
    bundle2 = {
        "ha_events": events2,
        "ha_subjects": {toggle.event_id: (("device", "lamp"),), sibling.event_id: ()},
    }
    assert core._independent_subjects(group2, result, bundle2, [_obs("lamp")]) == {"lamp": False}  # noqa: SLF001


def test_direct_gate_falls_back_to_bundle_lookups_when_bundle_has_no_events() -> None:
    """A stored/evicted group carries only event ids; the gate loads them."""
    toggle = _event("light.lamp", "off", "on")
    noise = _event("sensor.dev_auto_lamp_data_quality", "good", "degraded")
    group = _fake_group(
        [(toggle, SubEventKind.HA_STATE), (noise, SubEventKind.HA_STATE)]
    )
    stored = {toggle.event_id: toggle, noise.event_id: noise}
    core = _FakeCore({}, stored=stored)
    bundle = {
        "ha_events": {},
        "ha_subjects": {
            toggle.event_id: (("device", "lamp"),),
            noise.event_id: (),
        },
    }
    result = _result("lamp")
    assert core._independent_subjects(group, result, bundle, [_obs("lamp")]) == {"lamp": True}  # noqa: SLF001

    # The same fallback must still see a genuine behavioural sibling.
    sibling = _event("binary_sensor.boiler_burner_flame", "on", "off")
    group2 = _fake_group([(toggle, SubEventKind.HA_STATE), (sibling, SubEventKind.HA_STATE)])
    stored2 = {toggle.event_id: toggle, sibling.event_id: sibling}
    core2 = _FakeCore({}, stored=stored2)
    bundle2 = {
        "ha_events": {},
        "ha_subjects": {toggle.event_id: (("device", "lamp"),), sibling.event_id: ()},
    }
    assert core2._independent_subjects(group2, result, bundle2, [_obs("lamp")]) == {"lamp": False}  # noqa: SLF001


def test_direct_gate_attribute_only_group_with_linked_entity_is_independent() -> None:
    """An attribute-only group is churn, not an unexplained concurrent sibling.

    Superseded by dev.36: grouping now refuses to close an attribute-only /
    availability-only group CONFIRMED at all, so the learning gate never sees
    one as a confirmed sample; if it is called directly on such a group the
    churn is no longer reported as ``not_independent`` (which was the live
    485-rejection symptom).
    """
    attr = _event("light.lamp", "on", "on")
    attr = attr.model_copy(update={"attributes_delta": {"brightness": 100}})
    group = _fake_group([(attr, SubEventKind.HA_ATTRIBUTE)])
    core = _FakeCore({attr.event_id: attr})
    bundle = {
        "ha_events": {attr.event_id: attr},
        "ha_subjects": {attr.event_id: (("device", "lamp"),)},
    }
    result = _result("lamp")
    verdict = core._independent_subjects(group, result, bundle, [_obs("lamp")])  # noqa: SLF001
    assert verdict == {"lamp": True}

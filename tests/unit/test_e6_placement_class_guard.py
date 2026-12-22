"""Class contradictions and sub-floor solo steps are refused, not placed.

A light fixture was placed on clearly non-lighting rows because correlation
only sees co-movement: a fixture toggled with something on a kitchen plug,
bidet or in-floor heating circuit and the row moved, so the ranking scored it
high enough to place.  Likewise a fixture whose only unmixed transition moved
the row by ~0.1 W was accepted as its own "measured solo step" even though a
0.1 W flicker is not a load.

The rule pinned here is deliberately conservative and driven only by declared
endpoint metadata (``MeasurementEndpoint.display_name``, passed as
``reader_labels``):

* for ``light.*`` fixtures, a non-empty declared label must include a lighting
  marker (``light``, ``lamp`` or ``lighting``, case-insensitive substring on
  the label or endpoint id, so the live label ``lights`` matches);
* every other fixture domain is not class-checked, so a switch controlling a
  lamp or plug still places on the row the correlation identified;
* absent display-name metadata (``None``, missing or blank) preserves the
  previous behaviour and never infers a class from the endpoint id;
* the guard runs in both the normal ranked branch and the solo-step branch;
* a refused class contradiction is ``refused`` and remains in ``ranked`` -- it
  is not ``unresolved``, because the ranking did identify the row;
* a solo step below ``MIN_RESPONSE_W`` (1.0 W) is refused with the floor named;
* both guards are additive and conservative: absent metadata and non-light
  fixtures keep the pre-existing placement behaviour.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from wattmosaic_engine.disaggregation.auto_placement import (
    plan_placements,
    reader_roles,
)
from wattmosaic_engine.ingestion.correlation import (
    MIN_RESPONSE_W,
    CorrelationReport,
    SwitchMatch,
    correlate,
    estimate_row_noise,
    observations_from_history,
    parse_history_payload,
)

# The live endpoint ids and declared labels from the 2026-12-22 discovery run.
PHANTOM_SCREEN = "refoss_sub_panel_phantom_screen"
KITCHEN_PLUG = "refoss_main_panel_kitchen_plug_ct2"
BIDET = "refoss_sub_panel_main_floor_bidet"
FLOOR_HEATING = "refoss_main_panel_ensuite_in_floor_heating"
HUMIDIFIER = "refoss_sub_panel_upper_floor_humidifier"
LIGHTS_1 = "refoss_main_panel_lights_ct1"
LIGHTS_2 = "refoss_main_panel_lights_ct2"
LIGHTS_3 = "refoss_main_panel_lights_ct3"
LIVE_READER_LABELS = {
    PHANTOM_SCREEN: "phantom screen",
    KITCHEN_PLUG: "kitchen plug",
    BIDET: "main floor bidet",
    FLOOR_HEATING: "ensuite in floor heating",
    HUMIDIFIER: "upper floor humidifier",
    LIGHTS_1: "lights",
    LIGHTS_2: "lights",
    LIGHTS_3: "lights",
}


def _match(
    entity_id: str,
    ct_id: str,
    *,
    confidence: float = 0.9,
    typical_w: float = 40.0,
) -> SwitchMatch:
    return SwitchMatch(
        entity_id=entity_id,
        ct_id=ct_id,
        confidence=confidence,
        response_rate=0.95,
        agreement=0.95,
        typical_w=typical_w,
        strength=0.8,
        specificity=0.9,
        symmetry=0.9,
        corroboration=0.65,
    )


def _branch_rows(*row_ids: str) -> dict[str, str]:
    return reader_roles(
        [
            {"endpoint_id": row_id, "kind": "ct", "scope": "branch"}
            for row_id in row_ids
        ]
    )


def _plan(
    matches: tuple[SwitchMatch, ...],
    *,
    row_ids: tuple[str, ...],
    reader_labels: dict[str, str | None] | None = None,
):
    return plan_placements(
        report=CorrelationReport(matches=matches),
        readers=_branch_rows(*row_ids),
        reader_labels=reader_labels,
    )


# --------------------------------------------------------------------------- #
# Class contradictions in the normal ranked branch
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("entity_id", "row_id", "label", "watts", "confidence"),
    [
        (
            "light.office_office_pot_lights",
            KITCHEN_PLUG,
            "kitchen plug",
            36.288,
            0.834454251472851,
        ),
        (
            "light.upper_laundry_upper_laundry_pot_lights",
            BIDET,
            "main floor bidet",
            209.474,
            0.834454251472851,
        ),
        (
            "light.master_ensuite_bathroom_master_ensuite_bathroom_strip_lights",
            FLOOR_HEATING,
            "ensuite in floor heating",
            14.168,
            0.8206115519808433,
        ),
    ],
)
def test_a_light_on_a_declared_non_lighting_row_is_refused(
    entity_id: str,
    row_id: str,
    label: str,
    watts: float,
    confidence: float,
) -> None:
    """A light fixture cannot be auto-placed on a clearly non-lighting circuit."""
    match = _match(entity_id, row_id, confidence=confidence, typical_w=watts)

    plan = _plan((match,), row_ids=(row_id,), reader_labels={row_id: label})

    assert plan.accepted == ()
    reason = plan.refused[entity_id]
    assert row_id in reason, reason
    assert label in reason, reason
    assert "not a lighting circuit" in reason, reason
    assert "light fixture cannot be placed" in reason, reason
    # Ranked and refused, never unresolved: the ranking did identify the row.
    assert plan.ranked[entity_id].ct_id == row_id
    assert entity_id not in plan.unresolved


@pytest.mark.parametrize(
    ("entity_id", "row_id", "label", "watts", "confidence"),
    [
        (
            "light.exterior_soffit_east",
            LIGHTS_2,
            "lights",
            786.426,
            0.8593373214947884,
        ),
        (
            "light.gym_gym_pot_lights",
            LIGHTS_1,
            "lights",
            72.086,
            0.8344493829306276,
        ),
        (
            "light.master_bedroom_master_bedroom_main_lights",
            LIGHTS_3,
            "lights",
            132.273,
            0.8312353975076783,
        ),
        (
            "light.office_office_main_lights",
            LIGHTS_2,
            "lights",
            1053.873,
            0.9043084682115429,
        ),
    ],
)
def test_a_light_on_the_live_lights_rows_is_still_placed(
    entity_id: str,
    row_id: str,
    label: str,
    watts: float,
    confidence: float,
) -> None:
    """The live legitimate placements must keep placing unchanged."""
    match = _match(entity_id, row_id, confidence=confidence, typical_w=watts)

    plan = _plan((match,), row_ids=(row_id,), reader_labels={row_id: label})

    assert [p.entity_id for p in plan.accepted] == [entity_id]
    assert plan.accepted[0].reader_id == row_id
    assert plan.accepted[0].on_w == pytest.approx(watts)
    assert entity_id not in plan.refused


@pytest.mark.parametrize(
    ("entity_id", "watts", "confidence"),
    [
        ("switch.fan_socket_1", 7.9215, 0.9390988959723078),
        ("binary_sensor.boiler_zone_1_heating", 31.783, 0.834454251472851),
        # A switch whose name says "light": the domain is switch, not a lamp.
        ("switch.ceiling_light_controller", 20.0, 0.9),
    ],
)
def test_non_light_fixtures_are_not_class_checked(
    entity_id: str, watts: float, confidence: float
) -> None:
    """A switch controlling a lamp or plug still places on a non-lighting row."""
    match = _match(entity_id, KITCHEN_PLUG, confidence=confidence, typical_w=watts)

    plan = _plan(
        (match,),
        row_ids=(KITCHEN_PLUG,),
        reader_labels={KITCHEN_PLUG: "kitchen plug"},
    )

    assert [p.entity_id for p in plan.accepted] == [entity_id]
    assert plan.accepted[0].reader_id == KITCHEN_PLUG


@pytest.mark.parametrize(
    "reader_labels",
    [None, {}, {KITCHEN_PLUG: None}, {KITCHEN_PLUG: ""}],
)
def test_absent_reader_metadata_does_not_trigger_the_class_guard(
    reader_labels: dict[str, str | None] | None,
) -> None:
    """Without a declared label, do not overfit to the endpoint id's words."""
    match = _match("light.study", KITCHEN_PLUG, confidence=0.9, typical_w=40.0)

    plan = _plan((match,), row_ids=(KITCHEN_PLUG,), reader_labels=reader_labels)

    assert [p.entity_id for p in plan.accepted] == ["light.study"]


def test_a_light_on_a_smart_plug_keeps_the_existing_role_refusal() -> None:
    """Smart plugs are still not branch rows; class metadata does not change that."""
    row_id = "plug_abc"
    readers = reader_roles(
        [{"endpoint_id": row_id, "kind": "smart_plug", "scope": "single_subject"}]
    )
    match = _match("light.lamp_on_plug", row_id, confidence=0.95, typical_w=12.0)

    plan = plan_placements(
        report=CorrelationReport(matches=(match,)),
        readers=readers,
        owned_readers={row_id: "pd_from_ha_abc"},
        reader_labels={row_id: "Plug"},
    )

    assert plan.accepted == ()
    reason = plan.refused["light.lamp_on_plug"]
    assert "not a load row" in reason, reason
    assert "not a lighting circuit" not in reason, reason


# --------------------------------------------------------------------------- #
# Through the real recorder path: solo branch and the tiny-step floor
# --------------------------------------------------------------------------- #


T0 = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
CADENCE = timedelta(seconds=15)
BASE_W = 120.0

SCENE_1 = (T0 + MINUTE * 20, T0 + MINUTE * 30)
SCENE_2 = (T0 + MINUTE * 50, T0 + MINUTE * 60)
SOLO_1 = (T0 + MINUTE * 80, T0 + MINUTE * 90)
SOLO_2 = (T0 + MINUTE * 110, T0 + MINUTE * 120)
SCENE_W = 100.0


def _ct_payload(
    row: str,
    intervals: list[tuple[datetime, datetime, float]],
    *,
    minutes: int = 180,
) -> dict[str, list[dict[str, object]]]:
    rows: list[dict[str, object]] = []
    at = T0
    while at <= T0 + timedelta(minutes=minutes):
        watts = BASE_W + sum(w for on, off, w in intervals if on <= at < off)
        rows.append({"s": f"{watts}", "lu": at.isoformat()})
        at += CADENCE
    rows.sort(key=lambda row_data: str(row_data["lu"]))
    return {row: rows}


def _entity_payload(
    intervals: list[tuple[datetime, datetime]],
) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for on_at, off_at in intervals:
        rows.append({"s": "off", "lu": (on_at - MINUTE * 10).isoformat(), "a": {}})
        rows.append({"s": "on", "lu": on_at.isoformat(), "a": {}})
        rows.append({"s": "off", "lu": off_at.isoformat(), "a": {}})
    rows.sort(key=lambda row_data: str(row_data["lu"]))
    collapsed: list[dict[str, object]] = []
    for row_data in rows:
        if collapsed and collapsed[-1]["s"] == row_data["s"]:
            continue
        collapsed.append(row_data)
    return collapsed


def _discover_solo(
    *,
    row: str,
    entity_id: str,
    mate: str,
    solo_w: float,
    reader_labels: dict[str, str | None],
):
    """Real path with a scene (entity + mate) and entity's own solo steps."""
    intervals = [
        (SCENE_1[0], SCENE_1[1], SCENE_W),
        (SCENE_2[0], SCENE_2[1], SCENE_W),
        (SOLO_1[0], SOLO_1[1], solo_w),
        (SOLO_2[0], SOLO_2[1], solo_w),
    ]
    payload: dict[str, object] = _ct_payload(f"sensor.{row}_power", intervals)
    payload[entity_id] = _entity_payload([SCENE_1, SCENE_2, SOLO_1, SOLO_2])
    payload[mate] = _entity_payload([SCENE_1, SCENE_2])
    states, readings, levels = parse_history_payload(payload)
    row_readings = {row: readings[f"sensor.{row}_power"]}
    observations = observations_from_history(
        entity_states={entity: states[entity] for entity in (entity_id, mate)},
        row_readings=row_readings,
        entity_levels={
            entity: levels[entity]
            for entity in (entity_id, mate)
            if levels.get(entity)
        },
    )
    noise = estimate_row_noise(row_readings)
    report = correlate(
        observations,
        now=T0 + timedelta(minutes=185),
        row_noise_w=noise,
    )
    plan = plan_placements(
        report=report,
        readers=_branch_rows(row),
        reader_labels=reader_labels,
        observations=observations,
    )
    return report, plan


def test_a_solo_light_on_a_declared_non_lighting_row_is_refused() -> None:
    """The live ``light.soffit_south`` shape: solo evidence cannot bypass class."""
    entity_id = "light.soffit_south"
    report, plan = _discover_solo(
        row=PHANTOM_SCREEN,
        entity_id=entity_id,
        mate="light.unknown_model_40a6a7",
        solo_w=63.4075,
        reader_labels=LIVE_READER_LABELS,
    )

    assert any(match.entity_id == entity_id for match in report.matches)
    assert entity_id not in {placement.entity_id for placement in plan.accepted}
    reason = plan.refused[entity_id]
    assert PHANTOM_SCREEN in reason, reason
    assert "phantom screen" in reason, reason
    assert "not a lighting circuit" in reason, reason
    assert entity_id in plan.ranked
    assert entity_id not in plan.unresolved


def test_a_solo_light_on_a_lights_row_is_still_placed() -> None:
    """The same solo evidence places when the declared row is lighting."""
    entity_id = "light.soffit_south"
    _, plan = _discover_solo(
        row=LIGHTS_2,
        entity_id=entity_id,
        mate="light.unknown_model_40a6a7",
        solo_w=63.4075,
        reader_labels=LIVE_READER_LABELS,
    )

    placements = {placement.entity_id: placement for placement in plan.accepted}
    assert entity_id in placements, (
        f"a solo light on a lights row must still place; placed={placements!r} "
        f"refused={dict(plan.refused)!r}"
    )
    assert placements[entity_id].reader_id == LIGHTS_2
    assert placements[entity_id].on_w == pytest.approx(63.4075, rel=0.1)


@pytest.mark.parametrize(
    ("entity_id", "solo_w"),
    [
        ("binary_sensor.main_floor_ventilator_call", 0.095),
        ("switch.hrv_lower_socket_1", 0.1005),
        ("switch.hrv_upper_socket_1", 0.165),
        ("binary_sensor.upper_floor_ventilator_call", 0.0775),
    ],
)
def test_a_sub_floor_solo_step_is_refused(entity_id: str, solo_w: float) -> None:
    """The live ~0.1 W solo placements on the humidifier row are not loads."""
    report, plan = _discover_solo(
        row=HUMIDIFIER,
        entity_id=entity_id,
        mate="switch.upper_floor_scene_mate",
        solo_w=solo_w,
        reader_labels=LIVE_READER_LABELS,
    )

    assert any(match.entity_id == entity_id for match in report.matches), (
        "the fixture must still be ranked; the solo-step floor refuses the write"
    )
    assert entity_id not in {placement.entity_id for placement in plan.accepted}
    reason = plan.refused[entity_id]
    assert "solo step" in reason, reason
    assert "below" in reason and "floor" in reason, reason
    assert entity_id in plan.ranked
    assert entity_id not in plan.unresolved


def test_a_solo_non_light_fixture_above_the_floor_is_placed_on_a_non_lighting_row() -> None:
    """A non-light fixture clears the class guard and the tiny-step floor."""
    entity_id = "switch.hrv_lower_socket_1"
    _, plan = _discover_solo(
        row=HUMIDIFIER,
        entity_id=entity_id,
        mate="switch.upper_floor_scene_mate",
        solo_w=2.0,
        reader_labels=LIVE_READER_LABELS,
    )

    placements = {placement.entity_id: placement for placement in plan.accepted}
    assert entity_id in placements, (
        f"a 2.0 W solo switch on a non-lighting row must still place; "
        f"placed={placements!r} refused={dict(plan.refused)!r}"
    )
    assert placements[entity_id].reader_id == HUMIDIFIER
    assert placements[entity_id].on_w == pytest.approx(2.0, rel=0.1)
    assert pytest.approx(1.0) == MIN_RESPONSE_W

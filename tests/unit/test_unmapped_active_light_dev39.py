"""dev.39 item 215: unmapped active pot lights.

These pin the placement rules the live evidence already supports so the
behaviour cannot regress: the great-room pot lights are placed on the lighting
branch row (``lights_ct2``), never on the panel feed ``l2`` that contains it,
and a gym toggle whose only step is the panel feed ``sub_l1`` is refused
honestly rather than placed on a main row.

The live records lost their active edges when an earlier non-idempotent apply
orphaned them and a later version retired the orphans; a new clean observation
produces the same candidate placement again.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from wattmosaic_engine.disaggregation.auto_placement import plan_placements, reader_roles
from wattmosaic_engine.ingestion.correlation import EntityObservation, correlate

GREAT_ROOM = "light.great_room_living_room_pot_lights"
GYM = "light.gym_gym_pot_lights"
L2 = "refoss_main_panel_l2"
LIGHTS_CT2 = "refoss_main_panel_lights_ct2"
SUB_L1 = "refoss_sub_panel_l1"
LIGHTS_CT1 = "refoss_sub_panel_lights_ct1"

T0 = datetime(2026, 12, 29, 6, 12, 29, tzinfo=UTC)
NOW = T0 + timedelta(hours=1)
HALF = timedelta(seconds=45)


def _cycles(
    entity_id: str,
    steps: dict[str, float],
    *,
    base: dict[str, float],
    count: int = 1,
) -> list[EntityObservation]:
    observations: list[EntityObservation] = []
    for index in range(count):
        start = T0 + index * timedelta(minutes=5)
        before = dict(base)
        after = {ct_id: base[ct_id] + step for ct_id, step in steps.items()}
        for ct_id, watts in base.items():
            after.setdefault(ct_id, watts)
        observations.append(
            EntityObservation(entity_id=entity_id, at=start, was_on=True, before_w=before, after_w=after)
        )
        observations.append(
            EntityObservation(
                entity_id=entity_id,
                at=start + HALF,
                was_on=False,
                before_w=after,
                after_w=before,
            )
        )
    return observations


def _roles() -> dict[str, str]:
    return reader_roles(
        [
            {"endpoint_id": L2, "kind": "ct", "scope": "panel_feed"},
            {"endpoint_id": LIGHTS_CT2, "kind": "ct", "scope": "circuit"},
            {"endpoint_id": SUB_L1, "kind": "ct", "scope": "panel_feed"},
            {"endpoint_id": LIGHTS_CT1, "kind": "ct", "scope": "circuit"},
        ]
    )


def _labels() -> dict[str, str]:
    return {L2: "l2", LIGHTS_CT2: "lights", SUB_L1: "l1", LIGHTS_CT1: "lights"}


def test_great_room_clean_toggle_places_on_lights_ct2_not_the_l2_feed() -> None:
    observations = _cycles(
        GREAT_ROOM,
        {L2: 114.063, LIGHTS_CT2: 123.184},
        base={L2: 1800.0, LIGHTS_CT2: 240.0},
    )
    report = correlate(
        observations,
        now=NOW,
        row_noise_w={L2: 22.66, LIGHTS_CT2: 1.0},
    )
    plan = plan_placements(
        report=report,
        readers=_roles(),
        observations=observations,
        labels={GREAT_ROOM: "Great Room Living Room Pot Lights"},
        reader_labels=_labels(),
        child_of={LIGHTS_CT2: L2},
    )

    assert [placement.reader_id for placement in plan.accepted] == [LIGHTS_CT2], (
        f"accepted={[(p.reader_id, p.on_w) for p in plan.accepted]!r} "
        f"refused={dict(plan.refused)!r} unresolved={dict(plan.unresolved)!r}"
    )
    placement = plan.accepted[0]
    assert placement.entity_id == GREAT_ROOM
    assert placement.on_w == pytest.approx(123.184)
    assert L2 not in {p.reader_id for p in plan.accepted}


def test_gym_sub_l1_only_step_is_refused_as_a_main_row() -> None:
    observations = _cycles(
        GYM,
        {SUB_L1: 83.549},
        base={SUB_L1: 900.0},
    )
    report = correlate(observations, now=NOW, row_noise_w={SUB_L1: 13.44})
    plan = plan_placements(
        report=report,
        readers=_roles(),
        observations=observations,
        labels={GYM: "Gym Pot Lights"},
        reader_labels=_labels(),
    )

    assert plan.accepted == ()
    reason = plan.refused[GYM]
    assert "measures the whole installation" in reason
    assert "main row" in reason


def test_gym_tied_sub_l1_and_lights_ct1_places_never_on_sub_l1() -> None:
    observations = _cycles(
        GYM,
        {SUB_L1: 83.549, LIGHTS_CT1: 83.549},
        base={SUB_L1: 900.0, LIGHTS_CT1: 150.0},
    )
    report = correlate(observations, now=NOW, row_noise_w={SUB_L1: 13.44, LIGHTS_CT1: 1.0})
    plan = plan_placements(
        report=report,
        readers=_roles(),
        observations=observations,
        labels={GYM: "Gym Pot Lights"},
        reader_labels=_labels(),
    )

    assert [placement.reader_id for placement in plan.accepted] == [LIGHTS_CT1], (
        f"accepted={[(p.reader_id, p.on_w) for p in plan.accepted]!r} "
        f"refused={dict(plan.refused)!r} unresolved={dict(plan.unresolved)!r}"
    )
    assert SUB_L1 not in {p.reader_id for p in plan.accepted}

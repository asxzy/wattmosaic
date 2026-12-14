"""A member's own measured step outranks the group it happens to co-toggle with.

The user's third case, stated in their own words::

    Same rules applies to scene operation -- if a scene operates a list of
    devices for many occurrences, if any individual devices been operated
    independently, we should still prioritize the individual device's
    disaggregation over a group of devices.  In another word, accurately present
    watts for individual device is the ending goal.  a group of device is an
    intermediate result, which helps increase the confidence of the final
    results.

That is the missing half of the group contract pinned by
``tests/unit/test_e7_group_on_one_ct.py``.  A group exists because one physical
event moved the row once by the members' **sum**, and nothing at those instants
can split it.  But grouping is decided from *timing alone*, so a scene member that
also switches on its own is grouped with its scene-mates -- and the transition
that moved the row by **that fixture alone** is then thrown away.  Measured on the
real recorder path before this contract::

    a + b together 100 W at t=20 and t=50; a alone 40 W at t=80 and t=110
        groups  = [(('light.a', 'light.b'), 100.0 W)]
        placed  = []
        refused = both members, "the row moved once by their total of 100.0 W"

``light.a``'s own 40 W was measured twice and reported as unknowable.  The
individual device is the ending goal, so its own step must win, and the group is
the intermediate result that keeps the rest honest.

What this contract pins
-----------------------
1. A member with **its own** transitions (no co-member within
   ``CO_TOGGLE_S``) that moved the row by a finite positive step in the
   expected direction is placed at the **median of those solo steps**.  Its own
   wattage, not the group's.
2. It leaves the group entirely: not a member, not ``refused``, not
   ``grouped_with`` -- the same fixture may not be in two answers.
3. One solo on/off pair is enough.  The ranked path must be able to use the
   member's own step; no global threshold is weakened to make it so.
4. The remaining members are still one intermediate result, at the **residual**
   ``shared_total - sum(placed members' own measured watts)``.  A group total of
   100 W next to ``light.a``'s 40 W would be 140 W claimed from a 100 W step --
   the double count this repository forbids.
5. A non-positive residual is never guessed: the remainder is refused with the
   missing measurement named (HB §18, DEC-19).
6. Solo *transitions* are not solo *evidence*.  If the row did not move (or was
   not measured) at them, nothing is placed from them.
7. A pure scene and a one-off coincidence keep the existing group answer
   unchanged, and the separable single-device case is still a placement, never a
   group.

The recorder path is the real one: ``parse_history_payload`` ->
``observations_from_history`` -> ``estimate_row_noise`` -> ``correlate`` ->
``plan_placements``.  Nothing here re-derives a step from raw watts.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from wattmosaic_engine.disaggregation.auto_placement import (
    plan_placements,
    reader_roles,
)
from wattmosaic_engine.ingestion.correlation import (
    correlate,
    estimate_row_noise,
    observations_from_history,
    parse_history_payload,
)

CT_ROW = "sensor.ct_living"
CT_ID = "ct_living"
BASE_W = 120.0
T0 = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)
CADENCE = timedelta(seconds=15)
MINUTE = timedelta(minutes=1)

SCENE_W = 100.0
SOLO_A_W = 40.0
SOLO_B_W = 60.0


def _stamp(at: datetime) -> str:
    return at.isoformat()


def _ct_payload(
    intervals: list[tuple[datetime, datetime, float]],
    *,
    minutes: int = 240,
) -> list[dict[str, object]]:
    """One CT row: ``BASE_W`` plus whichever ``(on, off, watts)`` intervals are live."""
    rows: list[dict[str, object]] = []
    at = T0
    while at <= T0 + timedelta(minutes=minutes):
        watts = BASE_W + sum(w for on, off, w in intervals if on <= at < off)
        rows.append({"s": f"{watts}", "lu": _stamp(at)})
        at += CADENCE
    return sorted(rows, key=lambda row: str(row["lu"]))


def _light_payload(intervals: list[tuple[datetime, datetime]]) -> list[dict[str, object]]:
    """One fixture's state history for every ``(on_at, off_at)`` interval it had.

    Consecutive duplicate states are collapsed, exactly as the recorder returns
    them: an ``on`` that is already ``on`` is not a second transition.
    """
    rows: list[dict[str, object]] = []
    for on_at, off_at in intervals:
        rows.append({"s": "off", "lu": _stamp(on_at - MINUTE * 10), "a": {}})
        rows.append({"s": "on", "lu": _stamp(on_at), "a": {}})
        rows.append({"s": "off", "lu": _stamp(off_at), "a": {}})
    rows.sort(key=lambda row: str(row["lu"]))
    collapsed: list[dict[str, object]] = []
    for row in rows:
        if collapsed and collapsed[-1]["s"] == row["s"]:
            continue
        collapsed.append(row)
    return collapsed


def _discover(
    entities: dict[str, list[tuple[datetime, datetime]]],
    intervals: list[tuple[datetime, datetime, float]],
    *,
    minutes: int = 240,
):
    """Walk the real discovery path: payload -> observations -> correlate -> plan."""
    payload: dict[str, object] = {CT_ROW: _ct_payload(intervals, minutes=minutes)}
    for entity_id, entity_intervals in entities.items():
        payload[entity_id] = _light_payload(entity_intervals)
    states, readings, levels = parse_history_payload(payload)
    row_readings = {CT_ID: readings[CT_ROW]}
    observations = observations_from_history(
        entity_states={entity: states[entity] for entity in entities},
        row_readings=row_readings,
        entity_levels={
            entity: levels[entity] for entity in entities if levels.get(entity)
        },
    )
    noise = estimate_row_noise(row_readings)
    report = correlate(
        observations,
        now=T0 + timedelta(minutes=minutes + 5),
        row_noise_w=noise,
    )
    plan = plan_placements(
        report=report,
        readers=reader_roles([{"endpoint_id": CT_ID, "kind": "ct", "scope": "branch"}]),
        observations=observations,
    )
    return observations, report, plan


def _placed(plan) -> dict[str, float]:
    return {placement.entity_id: placement.on_w for placement in plan.accepted}


def _groups(plan) -> list[tuple[tuple[str, ...], float]]:
    return [(group.member_entity_ids, group.total_w) for group in plan.groups]


def _credited(plan) -> float:
    """Every watt the plan attributes to the row: placements plus group totals."""
    return sum(placement.on_w for placement in plan.accepted) + sum(
        group.total_w for group in plan.groups
    )


# --------------------------------------------------------------------------
# The scene instants used below: two shared events, then the solo ones.
# --------------------------------------------------------------------------

SCENE_1 = (T0 + MINUTE * 20, T0 + MINUTE * 30)
SCENE_2 = (T0 + MINUTE * 50, T0 + MINUTE * 60)
SCENE_3 = (T0 + MINUTE * 185, T0 + MINUTE * 195)
SOLO_1 = (T0 + MINUTE * 80, T0 + MINUTE * 90)
SOLO_2 = (T0 + MINUTE * 110, T0 + MINUTE * 120)
SOLO_B_1 = (T0 + MINUTE * 140, T0 + MINUTE * 150)
SOLO_B_2 = (T0 + MINUTE * 165, T0 + MINUTE * 175)

SCENE_INTERVALS = [
    (SCENE_1[0], SCENE_1[1], SCENE_W),
    (SCENE_2[0], SCENE_2[1], SCENE_W),
]


def _solo_interval(interval: tuple[datetime, datetime], watts: float):
    return (interval[0], interval[1], watts)


# --------------------------------------------------------------------------
# (a) The defect itself: a scene member with two of its own measured steps.
# --------------------------------------------------------------------------


def test_scene_plus_solo_member_is_placed_at_its_own_watts() -> None:
    """``light.a`` switched alone by 40 W twice; that is its wattage.

    Grouping is decided from timing, so ``light.a`` and ``light.b`` are one
    component -- ``light.b`` never switches except with ``light.a``.  But
    ``light.a`` also has two transitions nobody shared, and at those the row moved
    by 40 W.  The individual device is the ending goal, so 40 W is reported for
    ``light.a`` and it is not part of the group any more.
    """
    _, report, plan = _discover(
        {
            "light.a": [SCENE_1, SCENE_2, SOLO_1, SOLO_2],
            "light.b": [SCENE_1, SCENE_2],
        },
        SCENE_INTERVALS
        + [
            _solo_interval(SOLO_1, SOLO_A_W),
            _solo_interval(SOLO_2, SOLO_A_W),
        ],
    )

    placed = _placed(plan)
    assert "light.a" in placed, (
        "light.a's own 40 W step was measured twice and must not be discarded "
        f"because light.b happens to be on the same row; placed={placed!r} "
        f"groups={_groups(plan)!r} refused={dict(plan.refused)!r} "
        f"matches={[(m.entity_id, m.ct_id, round(m.confidence, 3)) for m in report.matches]!r}"
    )
    assert SOLO_A_W * 0.8 <= placed["light.a"] <= SOLO_A_W * 1.2, (
        f"light.a must be placed at its own measured solo step ({SOLO_A_W} W), "
        f"never at the scene total; got {placed['light.a']!r}"
    )
    for group in plan.groups:
        assert "light.a" not in group.member_entity_ids, (
            "a fixture placed from its own measurement cannot also be a group "
            f"member; groups={_groups(plan)!r}"
        )
    assert "light.a" not in plan.refused, (
        f"light.a was placed, so it is not refused; refused={dict(plan.refused)!r}"
    )


# --------------------------------------------------------------------------
# (b) One solo on/off pair is enough -- the ranked path must use it.
# --------------------------------------------------------------------------


def test_scene_plus_one_solo_occurrence_still_places_a() -> None:
    """A single unshared on/off pair is a measurement, not a rounding error.

    ``light.a`` was seen alone once, for 40 W.  One pair is one independent
    corroboration and the transition is its own evidence, so it is placed at
    40 W.  If this fixture fell below an existing corroboration floor the honest
    answer would still be "not placed, here is the reason" -- it must never be
    reported at the scene's 100 W, which is somebody else's load too.
    """
    _, report, plan = _discover(
        {"light.a": [SCENE_1, SCENE_2, SOLO_1], "light.b": [SCENE_1, SCENE_2]},
        SCENE_INTERVALS + [_solo_interval(SOLO_1, SOLO_A_W)],
    )

    placed = _placed(plan)
    assert "light.a" in placed, (
        "one unshared on/off pair moved the row by this fixture alone; the ranked "
        f"path must be able to use it; placed={placed!r} groups={_groups(plan)!r} "
        f"refused={dict(plan.refused)!r} "
        f"matches={[(m.entity_id, round(m.confidence, 3), m.typical_w) for m in report.matches]!r}"
    )
    assert SOLO_A_W * 0.8 <= placed["light.a"] <= SOLO_A_W * 1.2, (
        f"light.a must be placed at its own solo step ({SOLO_A_W} W); "
        f"got {placed['light.a']!r} -- the scene total is not this fixture's draw"
    )


# --------------------------------------------------------------------------
# (c)-(d) The guard: without individual evidence, the group answer is unchanged.
# --------------------------------------------------------------------------


def test_pure_scene_stays_one_group_at_measured_total() -> None:
    """Two scene events and nothing else: one group at the measured 100 W."""
    _, _, plan = _discover(
        {"light.a": [SCENE_1, SCENE_2], "light.b": [SCENE_1, SCENE_2]},
        SCENE_INTERVALS,
    )

    assert _placed(plan) == {}, (
        f"no member was ever measured alone, so none may be placed; got {_placed(plan)!r}"
    )
    (group,) = plan.groups
    assert group.member_entity_ids == ("light.a", "light.b"), group.member_entity_ids
    assert SCENE_W * 0.8 <= group.total_w <= SCENE_W * 1.2, (
        f"the group total is the measured step ({SCENE_W} W), not a sum of guesses; "
        f"got {group.total_w!r}"
    )


def test_coincidence_once_is_group_until_individual_evidence_appears() -> None:
    """Two independent devices that toggle once at the same instant.

    Timing alone cannot tell that from a scene, so it is the intermediate result:
    one group at the measured step, no individual placement.  Once either device
    has evidence of its own, (a) shows it is resolved individually.
    """
    _, _, plan = _discover(
        {"light.a": [SCENE_1], "light.b": [SCENE_1]},
        [SCENE_INTERVALS[0]],
    )

    assert _placed(plan) == {}, _placed(plan)
    (group,) = plan.groups
    assert group.member_entity_ids == ("light.a", "light.b")
    assert SCENE_W * 0.8 <= group.total_w <= SCENE_W * 1.2, group.total_w


# --------------------------------------------------------------------------
# (e) No double count: the group keeps only the residual.
# --------------------------------------------------------------------------


def test_scene_plus_solo_does_not_double_count() -> None:
    """``light.a`` at 40 W leaves the group 60 W -- never the scene's whole 100 W.

    The row moved 100 W when both fixtures fired.  ``light.a``'s own 40 W is now
    placed individually, so the group may only report what is left: 60 W for
    ``light.b``.  Reporting a 100 W group *and* a 40 W device from one 100 W step
    would claim 140 W, the double count the group exists to prevent.
    """
    _, _, plan = _discover(
        {
            "light.a": [SCENE_1, SCENE_2, SOLO_1, SOLO_2],
            "light.b": [SCENE_1, SCENE_2],
        },
        SCENE_INTERVALS
        + [
            _solo_interval(SOLO_1, SOLO_A_W),
            _solo_interval(SOLO_2, SOLO_A_W),
        ],
    )

    placed = _placed(plan)
    assert "light.a" in placed, placed
    assert _credited(plan) <= SCENE_W + 1e-6, (
        f"the row moved {SCENE_W} W in total, so the plan may not attribute more; "
        f"placed={placed!r} groups={_groups(plan)!r}"
    )
    group = plan.group_for_entity("light.b")
    assert group is not None, (
        "light.b never switched alone, so its own draw is still not measured; it "
        "must be reported as the residual group, not dropped and not placed at "
        f"the shared 100 W; groups={_groups(plan)!r} refused={dict(plan.refused)!r}"
    )
    assert "light.a" not in group.member_entity_ids, group.member_entity_ids
    residual = SCENE_W - placed["light.a"]
    assert residual * 0.8 <= group.total_w <= residual * 1.2, (
        f"the group total must be the residual ({residual} W = {SCENE_W} W shared "
        f"minus light.a's own {placed['light.a']:.1f} W); got {group.total_w!r}"
    )
    assert "light.b" in plan.refused, (
        "the residual group's member is not placed as an individual, so it is "
        f"refused with the group's reason; refused={dict(plan.refused)!r}"
    )
    joined = " ".join(group.evidence).lower()
    assert "40" in joined or "residual" in joined or "remaining" in joined, (
        f"a residual group must say how it was derived; evidence={group.evidence!r}"
    )


# --------------------------------------------------------------------------
# (f) Every member evidenced on its own: no group at all.
# --------------------------------------------------------------------------


def test_all_members_individually_evidenced_no_group() -> None:
    """Both fixtures were also measured alone, at 40 W and 60 W.

    Nothing about them is indistinguishable any more, so there is no intermediate
    result to report: two placements at their own measured watts.
    """
    _, _, plan = _discover(
        {
            "light.a": [SCENE_1, SCENE_2, SOLO_1, SOLO_2],
            "light.b": [SCENE_1, SCENE_2, SOLO_B_1, SOLO_B_2],
        },
        SCENE_INTERVALS
        + [
            _solo_interval(SOLO_1, SOLO_A_W),
            _solo_interval(SOLO_2, SOLO_A_W),
            _solo_interval(SOLO_B_1, SOLO_B_W),
            _solo_interval(SOLO_B_2, SOLO_B_W),
        ],
        minutes=200,
    )

    placed = _placed(plan)
    assert set(placed) == {"light.a", "light.b"}, (
        f"both fixtures were measured on their own; placed={placed!r} "
        f"groups={_groups(plan)!r} refused={dict(plan.refused)!r}"
    )
    assert SOLO_A_W * 0.8 <= placed["light.a"] <= SOLO_A_W * 1.2, placed
    assert SOLO_B_W * 0.8 <= placed["light.b"] <= SOLO_B_W * 1.2, placed
    assert _groups(plan) == [], (
        "with every member individually evidenced there is nothing left to group; "
        f"groups={_groups(plan)!r}"
    )
    assert _credited(plan) <= SCENE_W + 1e-6, (
        f"credited {_credited(plan)!r} W from a {SCENE_W} W shared step"
    )


# --------------------------------------------------------------------------
# (g) Timing alone is not evidence: the row has to have moved.
# --------------------------------------------------------------------------


def test_solo_transitions_without_measured_step_do_not_escape_group() -> None:
    """``light.a`` switches alone, but the row does not move: nothing is measured.

    A transition nobody measured is not a wattage.  ``light.a`` stays in the group
    with ``light.b`` at the scene's measured total -- placing it from a step that
    does not exist would be fabrication (HB §18, DEC-19).
    """
    _, report, plan = _discover(
        {
            "light.a": [SCENE_1, SCENE_2, SCENE_3, SOLO_1],
            "light.b": [SCENE_1, SCENE_2, SCENE_3],
        },
        [
            (SCENE_1[0], SCENE_1[1], SCENE_W),
            (SCENE_2[0], SCENE_2[1], SCENE_W),
            (SCENE_3[0], SCENE_3[1], SCENE_W),
        ],
    )

    placed = _placed(plan)
    assert "light.a" not in placed, (
        "light.a's solo transitions moved the row by nothing, so neither a "
        f"wattage nor a placement may come from them; placed={placed!r} "
        f"matches={[(m.entity_id, round(m.confidence, 3)) for m in report.matches]!r}"
    )
    group = plan.group_for_entity("light.a")
    assert group is not None or "light.a" in plan.refused, (
        "an unmeasured member is still reported -- as a group member or with a "
        f"reason; it is never silently dropped; groups={_groups(plan)!r} "
        f"refused={dict(plan.refused)!r}"
    )
    if group is not None:
        assert SCENE_W * 0.8 <= group.total_w <= SCENE_W * 1.2, (
            f"the group total is the scene's own measured step; got {group.total_w!r}"
        )
    assert _credited(plan) <= SCENE_W + 1e-6, (
        f"credited {_credited(plan)!r} W from a {SCENE_W} W step"
    )

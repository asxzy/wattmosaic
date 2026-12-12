"""RED: several devices on one CT are a *group*, and a group is one load.

The user's second case: "A group of devices on one CT should also have very clean
data and be detected in the same fashion like one CT one device.  Except the
output should be (device_1, device_2, ...) with watts X."

That phrasing is exactly right, and the distinction it encodes is the whole
design:

* devices that switch at **different instants** are individually separable -- the
  CT shows one step at a time and each step is somebody's wattage.  They are
  placed individually, at their *own* measured watts.  This already works;
* devices that switch **together** (one scene / one gang / one Zigbee group) are
  one physical event and the row moves once, by their **sum**.  Nothing in the
  history can split that sum, so the honest answer is one group
  ``(device_1, device_2, ...)`` at the measured total ``X``.

What the code does today on the second kind is neither.  ``correlate()`` scores
every member against the same row, each sees the whole scene step, and
``plan_placements`` places each one at that whole step::

    a + b fire together, one 100 W step on the row
        PLACED: [('light.a', 100.0), ('light.b', 100.0)]
        credited total 200.0 W   vs   100.0 W actually measured

That is the double count the repository forbids (CLAUDE.md invariants: "Nested
CTs are never double counted", HB §18, DEC-10, DEC-19).  The row rose 100 W; the
engine claims 200 W of load.  Six lights on one scene would claim six times the
row.

The gate path already knows this -- :func:`_withhold_co_toggling` drops members
that fire within ``CO_TOGGLE_S`` of each other -- but ``plan_placements`` reads
``report.matches`` (the ranked path, Task C), and the ranked path never got that
guard.  So the guard exists, is tested, and is bypassed by the only consumer
that writes devices.

What this contract pins
-----------------------
1. A co-toggling group is **one group**, members named, one measured total.
2. The total is the **measured step**, never the sum of per-member guesses.
3. **No member is placed as an individual** when the evidence cannot separate
   them: an individual placement is a claim about one device's watts.
4. **Sequential toggles still place individually** -- the group answer must not
   swallow the separable case, which is the user's *first* case one row over.
5. A **mixed row** (a scene plus a separable fixture) reports the group *and*
   the separable fixture, and the group total is the scene's own step, not the
   row's whole range.
6. **Absent is ``None``, never 0** (HB §18): a member of a multi-device group has
   no measured wattage, so its individual figure is ``None``.
7. One device alone on one CT is **not** a group -- it keeps the single
   placement the first contract pins.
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


def _stamp(at: datetime) -> str:
    return at.isoformat()


def _ct_payload(intervals: list[tuple[datetime, datetime, float]]) -> list[dict[str, object]]:
    """One CT row: ``BASE_W`` plus whichever ``(on, off, watts)`` intervals are live."""
    rows: list[dict[str, object]] = []
    at = T0
    while at <= T0 + timedelta(minutes=180):
        watts = BASE_W + sum(w for on, off, w in intervals if on <= at < off)
        rows.append({"s": f"{watts}", "lu": _stamp(at)})
        at += CADENCE
    return sorted(rows, key=lambda row: str(row["lu"]))


def _light_payload(on_at: datetime, off_at: datetime) -> list[dict[str, object]]:
    return [
        {"s": "off", "lu": _stamp(on_at - timedelta(minutes=10)), "a": {}},
        {"s": "on", "lu": _stamp(on_at), "a": {}},
        {"s": "off", "lu": _stamp(off_at), "a": {}},
    ]


def _discover(
    entities: dict[str, tuple[datetime, datetime]],
    intervals: list[tuple[datetime, datetime, float]],
):
    """Walk the real discovery path: payload -> observations -> correlate -> plan."""
    payload: dict[str, object] = {CT_ROW: _ct_payload(intervals)}
    for entity_id, (on_at, off_at) in entities.items():
        payload[entity_id] = _light_payload(on_at, off_at)
    states, readings, levels = parse_history_payload(payload)
    row_readings = {CT_ID: readings[CT_ROW]}
    observations = observations_from_history(
        entity_states={entity: states[entity] for entity in entities},
        row_readings=row_readings,
        entity_levels={entity: levels[entity] for entity in entities if levels.get(entity)},
    )
    noise = estimate_row_noise(row_readings)
    report = correlate(observations, now=T0 + timedelta(minutes=185), row_noise_w=noise)
    plan = plan_placements(
        report=report,
        readers=reader_roles([{"endpoint_id": CT_ID, "kind": "ct", "scope": "branch"}]),
        observations=observations,
    )
    return observations, report, plan


def _groups(plan) -> tuple:
    """``plan.groups`` if the plan carries them yet, else the empty tuple.

    Read through ``getattr`` on purpose: several tests below are *guards* that
    must already hold (separate toggles place individually; one device is not a
    group), and they should fail for a behavioural reason if they fail at all,
    not because the group API has not been added.  A missing ``groups`` attribute
    is reported by the group tests themselves, where it belongs.
    """
    return tuple(getattr(plan, "groups", ()) or ())


def _group_for(plan, entity_id: str):
    """``plan.group_for_entity`` if present, else ``None``."""
    getter = getattr(plan, "group_for_entity", None)
    return None if getter is None else getter(entity_id)


# --------------------------------------------------------------------------
# 1-3: a co-toggling group is ONE group at the MEASURED total, and no member
#      is also placed as an individual.
# --------------------------------------------------------------------------


def test_a_co_toggling_pair_is_one_group_at_the_measured_total() -> None:
    """Two devices fire together: one 100 W step, one group, total 100 W.

    The row rose by 100 W.  Reporting ``a`` at 100 W and ``b`` at 100 W would
    claim 200 W of load from a 100 W measurement -- the double count this
    repository forbids.  The honest answer is one group naming both devices and
    the one total the CT actually saw.
    """
    at = T0 + MINUTE * 20
    end = at + MINUTE * 10

    _, report, plan = _discover(
        {"light.a": (at, end), "light.b": (at, end)},
        [(at, end, 100.0)],
    )

    group = _group_for(plan, "light.a")
    assert group is not None, (
        "two devices that switch together are one physical event and one group; "
        f"groups={_groups(plan)!r} placed={[(p.entity_id, p.on_w) for p in plan.accepted]!r}"
    )
    assert set(group.member_entity_ids) == {"light.a", "light.b"}, group.member_entity_ids
    assert group.total_w == 100.0, (
        f"the group total must be the measured step (100 W), not the sum of "
        f"per-member guesses; got {group.total_w!r}"
    )
    assert group.reader_id == CT_ID


def test_no_member_of_a_co_toggling_group_is_placed_as_an_individual() -> None:
    """The same 100 W must not also be credited to a single device."""
    at = T0 + MINUTE * 20
    end = at + MINUTE * 10

    _, _, plan = _discover(
        {"light.a": (at, end), "light.b": (at, end)},
        [(at, end, 100.0)],
    )

    assert plan.accepted == (), (
        "one scene step was measured once, so no member may claim it alone; "
        f"placed {[(p.entity_id, p.on_w) for p in plan.accepted]!r}"
    )


def test_the_credited_total_never_exceeds_the_measured_step() -> None:
    """The invariant behind the whole case, stated as a number.

    Whatever the report says, the watts attributed to a row can never exceed the
    watts that row actually moved by.  This is the assertion six lights on a
    scene would fail hardest today (6 x 125 W from a 125 W step).
    """
    at = T0 + MINUTE * 20
    end = at + MINUTE * 10

    _, _, plan = _discover(
        {
            "light.a": (at, end),
            "light.b": (at, end),
            "light.c": (at, end),
        },
        [(at, end, 125.0)],
    )

    credited = sum(p.on_w for p in plan.accepted) + sum(g.total_w for g in _groups(plan))
    assert credited <= 125.0 + 1e-6, (
        f"credited {credited!r} W against a single measured step of 125 W; "
        f"placed={[(p.entity_id, p.on_w) for p in plan.accepted]!r} "
        f"groups={[(g.member_entity_ids, g.total_w) for g in _groups(plan)]!r}"
    )


def test_a_group_member_has_no_individual_wattage() -> None:
    """Absent is ``None``, never 0: the sum was measured, the parts were not."""
    at = T0 + MINUTE * 20
    end = at + MINUTE * 10

    _, _, plan = _discover(
        {"light.a": (at, end), "light.b": (at, end)},
        [(at, end, 100.0)],
    )

    group = _group_for(plan, "light.a")
    assert group is not None
    for member in group.members:
        assert member.estimated_w is None, (
            "a member of a multi-device group has no measured wattage; "
            f"{member.entity_id} reported {member.estimated_w!r}"
        )
    assert {m.entity_id for m in group.members} == {"light.a", "light.b"}


# --------------------------------------------------------------------------
# 4-5: the group answer must NOT swallow the separable cases.
# --------------------------------------------------------------------------


def test_separately_switching_devices_still_place_individually() -> None:
    """The user's first case, one row over: separate toggles are separable.

    Two fixtures that switch at unrelated instants produce two distinct steps on
    the row.  Nothing is ambiguous, so each is placed at its **own** measured
    watts -- no group.
    """
    first = T0 + MINUTE * 20
    second = T0 + MINUTE * 60

    _, report, plan = _discover(
        {
            "light.a": (first, first + MINUTE * 10),
            "light.b": (second, second + MINUTE * 10),
        },
        [
            (first, first + MINUTE * 10, 60.0),
            (second, second + MINUTE * 10, 40.0),
        ],
    )

    assert _groups(plan) == (), (
        "devices that switch separately are individually measurable, so a group "
        f"would discard real evidence; groups={[(g.member_entity_ids, g.total_w) for g in _groups(plan)]!r}"
    )
    placed = {p.entity_id: p.on_w for p in plan.accepted}
    assert set(placed) == {"light.a", "light.b"}, (
        f"both fixtures must place; got {placed!r} refused={dict(plan.refused)!r} "
        f"matches={[(m.entity_id, m.ct_id, round(m.confidence, 3)) for m in report.matches]!r}"
    )
    assert 60.0 * 0.8 <= placed["light.a"] <= 60.0 * 1.2, placed
    assert 40.0 * 0.8 <= placed["light.b"] <= 40.0 * 1.2, placed


def test_a_scene_plus_a_separable_fixture_is_both_group_and_placement() -> None:
    """The mixed row: a scene of two, then one fixture on its own.

    ``a`` and ``b`` fire together by 100 W; ``c`` fires alone by 25 W.  The group
    total must be the scene's own 100 W -- not the row's whole range -- and ``c``
    must place at its own 25 W, because that step really was separable.
    """
    scene = T0 + MINUTE * 20
    solo = T0 + MINUTE * 60

    _, report, plan = _discover(
        {
            "light.a": (scene, scene + MINUTE * 10),
            "light.b": (scene, scene + MINUTE * 10),
            "light.c": (solo, solo + MINUTE * 10),
        },
        [
            (scene, scene + MINUTE * 10, 100.0),
            (solo, solo + MINUTE * 10, 25.0),
        ],
    )

    group = _group_for(plan, "light.a")
    assert group is not None, (
        f"the scene must be one group; groups={_groups(plan)!r} "
        f"placed={[(p.entity_id, p.on_w) for p in plan.accepted]!r}"
    )
    assert set(group.member_entity_ids) == {"light.a", "light.b"}, group.member_entity_ids
    assert 100.0 * 0.8 <= group.total_w <= 100.0 * 1.2, (
        f"group total must be the scene's own step (100 W), not the row's range; "
        f"got {group.total_w!r}"
    )
    placed = {p.entity_id: p.on_w for p in plan.accepted}
    assert "light.c" in placed, (
        f"the separable fixture must still place; got {placed!r} "
        f"refused={dict(plan.refused)!r} matches="
        f"{[(m.entity_id, round(m.typical_w, 1)) for m in report.matches]!r}"
    )
    assert 25.0 * 0.8 <= placed["light.c"] <= 25.0 * 1.2, placed
    assert "light.a" not in placed and "light.b" not in placed, (
        f"a scene member must not also be placed alone; got {placed!r}"
    )


def test_one_device_alone_on_one_ct_is_not_a_group() -> None:
    """A group of one is not a group: the single-device case is unchanged.

    This is the first contract, restated here because a grouping implementation
    that keys on "several matches share a row" must not fire when there is only
    one device on the row.
    """
    at = T0 + MINUTE * 20
    end = at + MINUTE * 10

    _, _, plan = _discover({"light.solo": (at, end)}, [(at, end, 60.0)])

    assert _groups(plan) == (), (
        f"a single device is placed, never grouped; groups={_groups(plan)!r}"
    )
    assert [p.entity_id for p in plan.accepted] == ["light.solo"], (
        f"placed {[(p.entity_id, p.on_w) for p in plan.accepted]!r} "
        f"refused={dict(plan.refused)!r}"
    )
    assert 60.0 * 0.8 <= plan.accepted[0].on_w <= 60.0 * 1.2, plan.accepted[0].on_w


# --------------------------------------------------------------------------
# 6-7: the shape of the answer.
# --------------------------------------------------------------------------


def test_a_group_names_every_member_even_though_none_is_identifiable() -> None:
    """The output the user asked for: (device_1, device_2, ...) with watts X.

    Every member appears, in a stable order, so the panel can render the group
    as one row: names on the left, the measured total in the watts column.
    """
    at = T0 + MINUTE * 20
    end = at + MINUTE * 10

    _, _, plan = _discover(
        {
            "light.chandelier": (at, end),
            "light.sconce_left": (at, end),
            "light.sconce_right": (at, end),
        },
        [(at, end, 150.0)],
    )

    group = _group_for(plan, "light.chandelier")
    assert group is not None, f"groups={_groups(plan)!r}"
    assert group.member_entity_ids == (
        "light.chandelier",
        "light.sconce_left",
        "light.sconce_right",
    ), (
        "members are reported in a stable (sorted) order so the output is "
        f"reproducible; got {group.member_entity_ids!r}"
    )
    assert group.total_w == 150.0, group.total_w


def test_the_group_carries_its_evidence_so_the_panel_can_explain_it() -> None:
    """A group is a claim, so it says what it is based on -- never a bare number."""
    at = T0 + MINUTE * 20
    end = at + MINUTE * 10

    _, _, plan = _discover(
        {"light.a": (at, end), "light.b": (at, end)},
        [(at, end, 100.0)],
    )

    group = _group_for(plan, "light.a")
    assert group is not None
    assert group.evidence, "a group must explain itself, like every placement does"
    joined = " ".join(group.evidence).lower()
    assert "100" in joined or "total" in joined or "together" in joined, group.evidence


def test_an_entity_in_no_group_has_no_group() -> None:
    """``group_for_entity`` answers ``None`` for a fixture that was not grouped."""
    at = T0 + MINUTE * 20
    end = at + MINUTE * 10

    _, _, plan = _discover({"light.solo": (at, end)}, [(at, end, 60.0)])

    assert _group_for(plan, "light.solo") is None
    assert _group_for(plan, "light.absent") is None

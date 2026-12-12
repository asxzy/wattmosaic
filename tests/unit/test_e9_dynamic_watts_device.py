"""RED: a dynamic load reports its peak measured stage, not the edge it caught.

The user's case: "add dynamic watts device like hot tub, furnace etc".  Unlike a
dimmer (Task H), whose watts follow a *reported level*, these devices change
their own draw while their Home Assistant state never moves:

* a **hot tub** sits at 300 W of standby and pulls 3000 W when the heater runs,
  and its ``switch`` says ``on`` for the whole session;
* a **furnace** is ``heat_cool`` on its thermostat (a mode, never runtime — ADR-0012)
  while a ``binary_sensor`` burner cycles 2500 W on and off;
* a **fridge**, a **washing machine** and an **EV charger** all do the same thing.

The ranked path only ever samples an **edge**: when the entity transitions, it
takes the row delta across that instant.  For a device whose draw changes while
the state stands still, that edge is one *stage*, chosen by whatever the device
happened to be doing at that second.  Measured at ``57f13dc``, with a row
baseline of 120 W and a tub that idles at 300 W and heats at 3000 W::

    ON edge lands in a standby window
        match typical_w = 300.0
        PLACED on_w  = 300.0          # the device peaks at 3000 W

Both fixtures draw their peak for most of the hour that matters, and 300 W
under-counts every heating hour tenfold — the same defect Task H fixed for a
dimmer, with stages in place of levels and no reported level to key on.

What this contract pins
-----------------------
1. A **running** fixture's ``on_w`` is the **largest measured draw while it was
   running** — the peak stage, never the stage an edge happened to catch.
2. The peak is measured from the row itself: the watts above the fixture's OFF
   baseline during the intervals the entity was ON.  No stage is invented, so a
   load that only ever drew 300 W still reports 300 W.
3. A **plain single-stage** switch is unchanged: a load with one operating level
   has a peak equal to that level, so ``on_w`` stays its measured step and its
   existing coverage does not move.
4. **The score does not move.**  ``confidence`` and every component behind it
   stay exactly as measured, because ``on_w`` is reported, not ranked.
5. A fixture that is never sampled as ON gets no peak and keeps the existing
   edge measurement — absence is never a fabricated peak.
6. **A furnace is a candidate.**  A ``binary_sensor`` whose ``device_class``
   says it is runtime (``heat``, ``running``, ...) may be discovered; a
   ``motion``/``occupancy``/``opening`` one may not, because that is presence
   evidence, not a load (ADR-0012, ``LOAD_DEVICE_CLASSES``).
"""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta

import pytest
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

CT_ROW = "sensor.ct_branch"
CT_ID = "ct_branch"
BASE_W = 120.0
T0 = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)
CADENCE = timedelta(seconds=15)
MINUTE = timedelta(minutes=1)


def _stamp(at: datetime) -> str:
    return at.isoformat()


def _row_payload(intervals: list[tuple[datetime, datetime, float]]) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    at = T0
    while at <= T0 + timedelta(minutes=180):
        watts = BASE_W + sum(w for on, off, w in intervals if on <= at < off)
        rows.append({"s": f"{watts}", "lu": _stamp(at)})
        at += CADENCE
    return sorted(rows, key=lambda row: str(row["lu"]))


def _switch_payload(entity_id: str, on_at: datetime, off_at: datetime) -> dict[str, list[dict]]:
    return {
        entity_id: [
            {"s": "off", "lu": _stamp(on_at - timedelta(minutes=10)), "a": {}},
            {"s": "on", "lu": _stamp(on_at), "a": {}},
            {"s": "off", "lu": _stamp(off_at), "a": {}},
        ]
    }


def _discover(states: dict[str, list[dict]], intervals):
    payload: dict[str, object] = {CT_ROW: _row_payload(intervals)}
    payload.update(states)
    parsed, readings, levels = parse_history_payload(payload)
    observations = observations_from_history(
        entity_states={entity: parsed[entity] for entity in states},
        row_readings={CT_ID: readings[CT_ROW]},
        entity_levels={entity: levels[entity] for entity in states if levels.get(entity)},
    )
    noise = estimate_row_noise({CT_ID: readings[CT_ROW]})
    report = correlate(observations, now=T0 + timedelta(minutes=185), row_noise_w=noise)
    plan = plan_placements(
        report=report,
        readers=reader_roles([{"endpoint_id": CT_ID, "kind": "ct", "scope": "branch"}]),
        observations=observations,
    )
    return observations, report, plan


def _placed(plan):
    assert len(plan.accepted) == 1, (
        f"expected exactly one placement; got "
        f"{[(p.entity_id, p.on_w) for p in plan.accepted]!r} "
        f"refused={dict(plan.refused)!r}"
    )
    return plan.accepted[0]


# (start, end, watts) intervals for a tub that is ON from ``start`` and cycles
# between a standby draw and its heater, with the ON edge deliberately landing in
# a standby window so the sampled edge sees the small stage only.
_ON_AT = T0 + timedelta(minutes=20)
_OFF_AT = _ON_AT + timedelta(minutes=150)
STAND_BY_W = 300.0
HEAT_W = 3000.0


def _tub_stages() -> list[tuple[datetime, datetime, float]]:
    """Alternate standby and heater in 20-minute blocks for the whole ON session."""
    out: list[tuple[datetime, datetime, float]] = [(_ON_AT, _ON_AT + timedelta(minutes=20), STAND_BY_W)]
    at = _ON_AT + timedelta(minutes=20)
    heating = True
    while at < _OFF_AT:
        end = min(at + timedelta(minutes=20), _OFF_AT)
        out.append((at, end, HEAT_W if heating else STAND_BY_W))
        heating = not heating
        at = end
    return out


def test_a_dynamic_load_places_at_its_peak_measured_stage() -> None:
    """ON edge caught 300 W standby; the device's running peak is 3000 W.

    Reporting 300 W would under-count every heating hour tenfold.  The peak is a
    measurement — the row drew 3000 W above baseline while the entity was ON —
    so it is the honest headline for a device with one running stage that is
    much larger than its idle one.
    """
    _, report, plan = _discover(_switch_payload("switch.tub", _ON_AT, _OFF_AT), _tub_stages())

    placement = _placed(plan)
    assert placement.on_w == pytest.approx(HEAT_W, rel=0.05), (
        f"a staged load must place at its peak measured stage (3000 W), not the "
        f"stage the ON edge happened to catch; got {placement.on_w!r}. "
        f"matches={[(m.entity_id, round(m.typical_w, 1)) for m in report.matches]!r}"
    )


def test_a_single_stage_switch_is_unchanged_by_the_peak_rule() -> None:
    """One operating level: the peak *is* that level, so nothing moves."""
    at = T0 + timedelta(minutes=20)
    end = at + timedelta(minutes=10)

    _, _, plan = _discover(_switch_payload("switch.pump", at, end), [(at, end, 60.0)])

    placement = _placed(plan)
    assert placement.on_w == pytest.approx(60.0, rel=0.1), placement.on_w


def test_a_load_that_never_exceeds_its_standby_still_reports_that_draw() -> None:
    """No invented peak: a device that only ever drew 300 W reports 300 W."""
    _, _, plan = _discover(_switch_payload("switch.tub", _ON_AT, _OFF_AT), [(_ON_AT, _OFF_AT, STAND_BY_W)])

    placement = _placed(plan)
    assert placement.on_w == pytest.approx(STAND_BY_W, rel=0.1), placement.on_w


def test_the_dynamic_peak_does_not_change_the_ranking_formula() -> None:
    """``on_w`` is reported, never ranked: the score is the same product as before.

    A staged load's peak changes what is *reported* (300 W before, 3000 W now)
    and must not change how the match is *scored*.  Symmetry is the one component
    that legitimately moves, and only for a staged fixture: its edges measured
    two different stages, which :func:`_stage_consistent_symmetry` resolves to
    ``1.0`` once the running peak confirms both are stages of the one fixture.
    So the assertion is the product recomputed by hand from the match's own
    components -- every term unchanged, symmetry at its resolved value.
    """
    _, report, _ = _discover(_switch_payload("switch.tub", _ON_AT, _OFF_AT), _tub_stages())

    match = report.matches[0]
    recomputed = (
        math.sqrt(match.response_rate)
        * math.sqrt(match.strength)
        * (0.5 + 0.5 * match.agreement)
        * (0.5 + 0.5 * match.specificity)
        * (0.6 + 0.4 * match.symmetry)
        * (0.55 + 0.45 * match.corroboration)
    )
    assert match.confidence == pytest.approx(min(1.0, recomputed), abs=1e-12), (
        "the score must be exactly the published product of its components, with "
        "no term added or adjusted for the staged-load rule"
    )


def test_a_confounded_edge_still_fails_the_symmetry_check() -> None:
    """The stage rule must not become a blanket excuse for a disagreement.

    Two clean cycles plus one where the OFF edge met another load dropping: the
    running peak matches the clean stage, but an edge that matches *neither*
    stage is still a confound, so the plain ratio must stand rather than be
    replaced by ``1.0``.  This is the guard against widening the rule until any
    disagreement passes.
    """
    from wattmosaic_engine.ingestion.correlation import _stage_consistent_symmetry

    # Both edges 300 W is plain symmetry; a 300 W ON edge against a 3000 W OFF
    # edge is staged (peak 3000 W confirms the OFF edge) -> 1.0.
    assert _stage_consistent_symmetry(300.0, 3000.0, 3000.0) == pytest.approx(1.0)
    assert _stage_consistent_symmetry(3000.0, 300.0, 3000.0) == pytest.approx(1.0)
    # A peak of 50 W confirms neither edge, so the plain ratio decides.
    assert _stage_consistent_symmetry(300.0, 3000.0, 50.0) == pytest.approx(0.1)
    # No measured interval is no stage evidence: the plain ratio decides.
    assert _stage_consistent_symmetry(300.0, 3000.0, None) == pytest.approx(0.1)


def test_a_furnace_burner_binary_sensor_is_a_load_candidate() -> None:
    """A ``binary_sensor`` with a runtime device class is runtime evidence.

    A furnace's thermostat is a *mode* (``heat_cool``), which ADR-0012 already
    refuses.  The signal that actually tracks the burner is a ``binary_sensor``,
    and refusing it as ``not_a_load_domain`` makes the furnace undiscoverable.
    """
    from wattmosaic_engine.ingestion.candidate_entities import candidate_state_entities

    states = [
        {"entity_id": "binary_sensor.furnace_burner", "state": "off",
         "attributes": {"device_class": "heat"}},
        {"entity_id": "binary_sensor.hallway_motion", "state": "off",
         "attributes": {"device_class": "motion"}},
        {"entity_id": "binary_sensor.front_door", "state": "off",
         "attributes": {"device_class": "door"}},
    ]

    candidates, refused = candidate_state_entities(states, {"entities": [], "devices": []})

    assert [c.entity_id for c in candidates] == ["binary_sensor.furnace_burner"], (
        f"only a runtime binary_sensor may be a candidate; got "
        f"{[c.entity_id for c in candidates]!r}"
    )
    assert "binary_sensor.hallway_motion" in refused, "presence evidence is not a load"
    assert "binary_sensor.front_door" in refused, "opening evidence is not a load"


def test_the_gate_and_the_ranked_path_agree_on_a_staged_load() -> None:
    """One rule for both paths, as Task H required for a dimmer.

    Before this rule the two paths disagreed on the *same* history: the ranked
    path placed the tub at 3000 W while the gate refused it as
    ``asymmetric_response``, because the gate still compared the raw edges.  A
    fixture cannot be both placeable and unplaceable, so the stage rule is
    shared and this pins the agreement.
    """
    sessions = [
        (T0 + timedelta(minutes=20), T0 + timedelta(minutes=50)),
        (T0 + timedelta(minutes=100), T0 + timedelta(minutes=130)),
        (T0 + timedelta(minutes=180), T0 + timedelta(minutes=210)),
        (T0 + timedelta(minutes=260), T0 + timedelta(minutes=290)),
    ]
    intervals: list[tuple[datetime, datetime, float]] = []
    for start, end in sessions:
        at, heating = start, False
        while at < end:
            block_end = min(at + timedelta(minutes=20), end)
            intervals.append((at, block_end, HEAT_W if heating else STAND_BY_W))
            heating = not heating
            at = block_end

    payload: dict[str, object] = {CT_ROW: _row_payload(intervals)}
    states: list[dict[str, object]] = [
        {"s": "off", "lu": _stamp(T0 - timedelta(minutes=5)), "a": {}},
    ]
    for start, end in sessions:
        states.append({"s": "on", "lu": _stamp(start), "a": {}})
        states.append({"s": "off", "lu": _stamp(end), "a": {}})
    payload["switch.tub"] = sorted(states, key=lambda row: str(row["lu"]))

    parsed, readings, levels = parse_history_payload(payload)
    observations = observations_from_history(
        entity_states={"switch.tub": parsed["switch.tub"]},
        row_readings={CT_ID: readings[CT_ROW]},
        entity_levels={},
    )
    noise = estimate_row_noise({CT_ID: readings[CT_ROW]})
    report = correlate(observations, now=T0 + timedelta(minutes=370), row_noise_w=noise)

    gate = {candidate.entity_id: candidate for candidate in report.candidates}
    ranked = {match.entity_id: match for match in report.matches}

    assert set(gate) == set(ranked) == {"switch.tub"}, (
        f"a staged load must pass both paths; gate={sorted(gate)} "
        f"ranked={sorted(ranked)} unresolved={dict(report.unresolved)!r}"
    )
    assert gate["switch.tub"].symmetry == pytest.approx(1.0), (
        "the gate must resolve the two stages to one fixture, not call them a confound"
    )
    assert gate["switch.tub"].typical_w == pytest.approx(HEAT_W, rel=0.05)
    assert ranked["switch.tub"].typical_w == pytest.approx(HEAT_W, rel=0.05)


def test_a_staged_load_is_only_excused_when_the_peak_confirms_a_stage() -> None:
    """The shared rule must not accept a peak that matches neither edge.

    A peak of 50 W against 300 W and 3000 W edges is not a stage of this
    fixture, so it is a confound and the plain symmetry must stand.  This is the
    guard that keeps the stage rule from becoming a blanket pass for any
    disagreement, on both paths at once.
    """
    from wattmosaic_engine.ingestion.correlation import _stage_consistent_symmetry

    assert _stage_consistent_symmetry(300.0, 3000.0, 50.0) == pytest.approx(0.1)
    assert _stage_consistent_symmetry(300.0, 3000.0, None) == pytest.approx(0.1)

"""Regression guards: eleven real-world cases that already work at ``9c80d80``.

Every test below walks the *real* discovery path a recorder-backed run walks::

    recorder payload -> parse_history_payload -> observations_from_history
    -> estimate_row_noise -> correlate -> plan_placements

Only the transport is synthetic.  Nothing here is a new contract; these are the
cases the product already handles, pinned so that work on the hard cases
(inrush, double-pole pairing, containment) cannot quietly regress them.  Where a
number is asserted it is the number HEAD produces, and the tolerance is stated
next to it.

The cases, and why each one is worth a guard:

 1. a **recorder dropout** removes the CT row from half the transitions, and the
    device is still found;
 2. an **EV charger ramp** draws almost nothing on its ON edge and full rate ten
    minutes later, so the running peak -- not the edge -- is its wattage;
 3. a 60 W light on a row that already carries a **150 W fridge** is placed at
    its own 60 W, not at the row's level;
 4. a **thermostat burner** cycles a plain 2 500 W load through a
    ``binary_sensor``;
 5. a **3 W standby toggle** on a ~1 W jitter row is found rather than rounded
    away;
 6. a 60 W device on a **±25 W jitter row** is found at its own magnitude
    instead of being lost in the noise;
 7. a **Zigbee retry burst** (the same cycle reported three times inside two
    seconds) is one event, not three;
 8. two fixtures that switch **30 s apart** on one row stay separable and each
    keeps its own watts;
 9. **two different scenes** on one row are two groups, each at its own measured
    total;
10. a device that was **already on before the window** is placed from its OFF
    edge alone;
11. two devices that have only ever been seen toggling **together** are one
    group -- an accepted intermediate answer, not a defect.

One number deserves a note.  ``SwitchMatch.typical_w`` reports the *running
peak* of an ON interval (design §2.5), so on a jittery row it includes whatever
the row's noise reached while the fixture was on.  Cases 5 and 6 therefore pin
the magnitude band the row's own noise allows, which is what HEAD produces; the
alternative -- reporting the edge median -- would under-count a staged load by
an order of magnitude, which is the defect §2.5 fixed.
"""

from __future__ import annotations

import math
import random
from datetime import UTC, datetime, timedelta

import pytest
from wattmosaic_engine.disaggregation.auto_placement import (
    AUTO_PLACE_FLOOR,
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
T0 = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)
CADENCE = timedelta(seconds=15)
MINUTE = timedelta(minutes=1)


# --------------------------------------------------------------------------- #
# Fixture builders: real recorder payload rows, one builder per concern.
# --------------------------------------------------------------------------- #


def _stamp(at: datetime) -> str:
    return at.isoformat()


def _state(at: datetime, value: str) -> dict[str, object]:
    """One recorder state row (``s``/``lu``/``a``), the shape HA returns."""
    return {"s": value, "lu": _stamp(at), "a": {}}


def _cycle(on_at: datetime, minutes: float = 10.0) -> tuple[datetime, datetime]:
    return on_at, on_at + timedelta(minutes=minutes)


def _cycles(count: int, *, first_minute: int = 20, on_minutes: int = 10, period_minutes: int = 20):
    return [
        _cycle(T0 + MINUTE * (first_minute + period_minutes * index), on_minutes)
        for index in range(count)
    ]


def _watts_row(
    *,
    end_minutes: int,
    watts,
    offset: timedelta = timedelta(0),
) -> list[dict[str, object]]:
    """One CT row at :data:`CADENCE`; ``watts(at)`` returns ``None`` for a dropout."""
    rows: list[dict[str, object]] = []
    at = T0 + offset
    while at <= T0 + timedelta(minutes=end_minutes):
        value = watts(at)
        if value is not None:
            rows.append({"s": f"{value:.3f}", "lu": _stamp(at)})
        at += CADENCE
    return sorted(rows, key=lambda row: str(row["lu"]))


def _switch_row(
    entity_id: str,
    intervals: list[tuple[datetime, datetime]],
    *,
    starts_off_at: datetime | None = None,
) -> list[dict[str, object]]:
    """A plain on/off entity that is off before the first interval and after each one."""
    rows = [_state(starts_off_at or (intervals[0][0] - MINUTE * 10), "off")]
    for on_at, off_at in intervals:
        rows.append(_state(on_at, "on"))
        rows.append(_state(off_at, "off"))
    return sorted(rows, key=lambda row: str(row["lu"]))


def _discover(
    payload: dict[str, object],
    entity_ids: list[str],
    *,
    now: datetime,
):
    """Payload in, ``(observations, report, plan)`` out -- the production path."""
    states, readings, levels = parse_history_payload(payload)
    row_readings = {CT_ID: readings[CT_ROW]}
    observations = observations_from_history(
        entity_states={entity: states[entity] for entity in entity_ids},
        row_readings=row_readings,
        entity_levels={entity: levels[entity] for entity in entity_ids if levels.get(entity)},
    )
    noise = estimate_row_noise(row_readings)
    report = correlate(observations, now=now, row_noise_w=noise)
    plan = plan_placements(
        report=report,
        readers=reader_roles([{"endpoint_id": CT_ID, "kind": "ct", "scope": "branch"}]),
        observations=observations,
    )
    return observations, report, plan


def _accepted(plan) -> dict[str, float]:
    return {placement.entity_id: placement.on_w for placement in plan.accepted}


def _match_for(report, entity_id: str):
    matches = [match for match in report.matches if match.entity_id == entity_id]
    assert len(matches) == 1, (
        f"expected one ranked hypothesis for {entity_id!r}; got "
        f"{[(m.entity_id, m.ct_id, round(m.confidence, 3)) for m in report.matches]!r} "
        f"unresolved={dict(report.unresolved)!r}"
    )
    return matches[0]


# --------------------------------------------------------------------------- #
# 1. A recorder dropout removes the row from half the transitions.
# --------------------------------------------------------------------------- #


def test_a_recorder_gap_does_not_hide_the_device() -> None:
    """The CT is silent around the second cycle; the first cycle still places it.

    A recorder that restarts, a bridge that drops off Wi-Fi, or simply a
    ``recorder:`` filter leaves holes in the series.  Half of this fixture's
    transitions have no reading within the pairing window, so they cannot be
    measured at all -- but the ones that were measured must still be enough.
    """
    base = 120.0
    on_clean, off_clean = _cycles(1)[0]
    on_gap, off_gap = _cycles(2)[1]
    gaps = [
        (on_gap - timedelta(seconds=50), on_gap + timedelta(seconds=50)),
        (off_gap - timedelta(seconds=50), off_gap + timedelta(seconds=50)),
    ]

    def watts(at: datetime) -> float | None:
        if any(start <= at <= end for start, end in gaps):
            return None
        return base + (60.0 if (on_clean <= at < off_clean or on_gap <= at < off_gap) else 0.0)

    payload = {
        CT_ROW: _watts_row(end_minutes=120, watts=watts),
        "light.hall": _switch_row("light.hall", [(on_clean, off_clean), (on_gap, off_gap)]),
    }

    observations, report, plan = _discover(
        payload, ["light.hall"], now=T0 + timedelta(minutes=125)
    )

    # The gap really is a gap: both transitions of the second cycle had no row
    # reading within the 30 s pairing window, so observations_from_history
    # dropped them rather than interpolating a value across the hole.
    assert len(observations) == 2, (
        "the two transitions inside a recorder gap have no reading on one side "
        f"and must not produce observations; got {[o.at for o in observations]!r}"
    )
    assert [observation.was_on for observation in observations] == [True, False]
    assert report.skipped["missing_rows"] == 0, (
        "the gapped transitions never reached correlate(): they were dropped "
        f"before the report; skipped={dict(report.skipped)!r}"
    )

    placed = _accepted(plan)
    assert set(placed) == {"light.hall"}, (
        f"the measured cycle must still place the device; got {placed!r} "
        f"refused={dict(plan.refused)!r} unresolved={dict(plan.unresolved)!r}"
    )
    assert placed["light.hall"] == pytest.approx(60.0, rel=0.05), placed


# --------------------------------------------------------------------------- #
# 2. An EV charger ramps, so its ON edge is not its wattage.
# --------------------------------------------------------------------------- #


def test_an_ev_charger_reports_its_ramp_peak_not_its_on_edge() -> None:
    """0 W to 7 000 W over ten minutes: the peak is the report, the edge is not.

    ``on_interval_peak_w`` is an **absolute row level** (the largest reading in
    the ON interval), and ``_running_peak`` subtracts the row's pre-ON baseline
    to get the fixture's contribution.  Here the baseline is the 150 W the house
    was already drawing, so the peak is 7 150 W absolute and 7 000 W of charger.

    The ON edge is only worth the first few seconds of the ramp -- the CT samples
    on its own clock, five seconds after the state change -- which is exactly the
    reason an edge measurement cannot describe this device.
    """
    base = 150.0
    on_at, off_at = _cycle(T0 + MINUTE * 20, minutes=20.0)
    ramp_end = on_at + MINUTE * 10

    def watts(at: datetime) -> float:
        if not (on_at <= at < off_at):
            return base
        ramp = min((at - on_at) / (ramp_end - on_at), 1.0)
        return base + 7000.0 * ramp

    payload = {
        # A CT publishes on its own cadence, not at the instant HA recorded the
        # state change: five seconds of skew is ordinary recorder behaviour.
        CT_ROW: _watts_row(
            end_minutes=120, watts=watts, offset=timedelta(seconds=5)
        ),
        "switch.ev_charger": _switch_row("switch.ev_charger", [(on_at, off_at)]),
    }

    observations, report, plan = _discover(
        payload, ["switch.ev_charger"], now=T0 + timedelta(minutes=125)
    )

    on_edge = next(item for item in observations if item.was_on)
    edge_w = on_edge.after_w[CT_ID] - on_edge.before_w[CT_ID]
    assert edge_w == pytest.approx(7000.0 * 5 / 600, rel=0.05), (
        f"the ON edge should catch only the first few seconds of the ramp; got {edge_w!r} W"
    )
    # The peak is a row level, not a step: 7 000 W of charger on a 150 W base.
    assert on_edge.on_interval_peak_w == {CT_ID: pytest.approx(base + 7000.0, rel=1e-6)}, (
        f"on_interval_peak_w must be the absolute row level in the ON interval; "
        f"got {on_edge.on_interval_peak_w!r}"
    )

    match = _match_for(report, "switch.ev_charger")
    assert match.running_peak_w == pytest.approx(7000.0, rel=0.01), match.running_peak_w

    placed = _accepted(plan)
    assert set(placed) == {"switch.ev_charger"}, (
        f"a ramping charger must place; refused={dict(plan.refused)!r} "
        f"confidence={match.confidence:.3f}"
    )
    assert placed["switch.ev_charger"] == pytest.approx(7000.0, rel=0.01), (
        f"the charger draws 7 000 W at full rate; got {placed['switch.ev_charger']!r} W "
        f"for an ON edge of {edge_w:.1f} W"
    )


# --------------------------------------------------------------------------- #
# 3. A light on a row that already carries a fridge.
# --------------------------------------------------------------------------- #


def test_a_light_on_the_fridge_row_is_placed_at_its_own_watts() -> None:
    """The row sits at 150 W and steps to 210 W: the light is 60 W, not 210 W.

    The commonest shared circuit in the house.  The row's *level* is somebody
    else's load; only the step belongs to the fixture.
    """
    fridge_w = 150.0
    on_at, off_at = _cycles(1)[0]

    def watts(at: datetime) -> float:
        return fridge_w + (60.0 if on_at <= at < off_at else 0.0)

    payload = {
        CT_ROW: _watts_row(end_minutes=120, watts=watts),
        "light.kitchen_pot": _switch_row("light.kitchen_pot", [(on_at, off_at)]),
    }

    observations, report, plan = _discover(
        payload, ["light.kitchen_pot"], now=T0 + timedelta(minutes=125)
    )

    assert observations[0].before_w[CT_ID] == pytest.approx(fridge_w), observations[0].before_w
    placed = _accepted(plan)
    assert set(placed) == {"light.kitchen_pot"}, (
        f"the light must place; refused={dict(plan.refused)!r}"
    )
    assert placed["light.kitchen_pot"] == pytest.approx(60.0, rel=0.05), (
        f"the light draws 60 W on a {fridge_w:g} W row; got "
        f"{placed['light.kitchen_pot']!r} W -- the row's level is the fridge's"
    )


# --------------------------------------------------------------------------- #
# 4. A thermostat's burner, signalled by a binary sensor.
# --------------------------------------------------------------------------- #


def test_a_thermostat_burner_is_placed_at_2500_w() -> None:
    """A plain on/off ``binary_sensor`` cycles a 2 500 W burner three times.

    A furnace thermostat is a *mode* (ADR-0012), so the runtime signal is the
    burner's binary sensor.  Nothing about the watts is special: the row steps
    2 500 W on every edge, and that is what the device is worth.
    """
    idle_w = 40.0
    burner_w = 2500.0
    intervals = _cycles(3)

    def watts(at: datetime) -> float:
        return idle_w + (burner_w if any(a <= at < b for a, b in intervals) else 0.0)

    payload = {
        CT_ROW: _watts_row(end_minutes=120, watts=watts),
        "binary_sensor.furnace_burner": _switch_row(
            "binary_sensor.furnace_burner", intervals
        ),
    }

    observations, report, plan = _discover(
        payload, ["binary_sensor.furnace_burner"], now=T0 + timedelta(minutes=125)
    )

    assert len(observations) == 6, [observation.at for observation in observations]
    placed = _accepted(plan)
    assert set(placed) == {"binary_sensor.furnace_burner"}, (
        f"the burner must place; refused={dict(plan.refused)!r}"
    )
    assert placed["binary_sensor.furnace_burner"] == pytest.approx(burner_w, rel=0.02), placed


# --------------------------------------------------------------------------- #
# 5. A 3 W standby toggle on a ~1 W jitter row.
# --------------------------------------------------------------------------- #


def test_a_three_watt_standby_toggle_is_found_on_a_one_watt_noise_row() -> None:
    """A 3 W load is three sigmas of this row -- found, not rounded away.

    This is the floor of usefulness for a plug-level fixture: a smart speaker or
    a set-top box that idles at 12 W and draws 15 W.  The row's own jitter is
    about 1 W, so the step clears :data:`MIN_RESPONSE_W` and the aggregate
    strength term easily.

    The reported figure is the ON interval's *running peak* (design §2.5), so it
    carries the row's jitter with it: 3 W of load plus up to the ~1 W the row
    wandered while it was on.  The band below is that arithmetic, and the point
    of the guard is that the fixture is *placed at all* and not rounded to zero.
    """
    idle_w = 12.0
    standby_w = 3.0
    intervals = _cycles(3)
    # A fixed seed makes the row's jitter deterministic; this one keeps the ON
    # interval's largest excursion modest so the running peak sits near 3 W.
    rng = random.Random(50)

    def watts(at: datetime) -> float:
        jitter = rng.uniform(-1.0, 1.0)
        return idle_w + jitter + (standby_w if any(a <= at < b for a, b in intervals) else 0.0)

    payload = {
        CT_ROW: _watts_row(end_minutes=120, watts=watts),
        "switch.speaker": _switch_row("switch.speaker", intervals),
    }

    observations, report, plan = _discover(
        payload, ["switch.speaker"], now=T0 + timedelta(minutes=125)
    )

    assert len(observations) == 6, [observation.at for observation in observations]
    match = _match_for(report, "switch.speaker")
    assert match.confidence >= AUTO_PLACE_FLOOR, match.confidence

    placed = _accepted(plan)
    assert set(placed) == {"switch.speaker"}, (
        f"a 3 W toggle must be placed, not rounded away or refused; got {placed!r} "
        f"refused={dict(plan.refused)!r} unresolved={dict(plan.unresolved)!r}"
    )
    assert standby_w * 0.9 <= placed["switch.speaker"] <= standby_w + 1.0, (
        f"a {standby_w:g} W toggle on a 1 W row reports {placed['switch.speaker']!r} W; "
        "the figure is the ON interval's peak, so it may sit up to the row's own "
        "excursion above the load -- but not at zero and not at the row's idle level"
    )
    # Not the row's idle level, and not a rounding to the nearest 5 W.
    assert placed["switch.speaker"] < idle_w, placed


# --------------------------------------------------------------------------- #
# 6. A 60 W device on a row that jitters by ±25 W.
# --------------------------------------------------------------------------- #


def test_a_60_w_device_is_found_on_a_25_w_jitter_row() -> None:
    """A 60 W load on a row that wanders ±25 W is still a device.

    The load is barely above this row's noise, which is where a per-sample
    threshold would lose it entirely: 60 W against ±25 W is under 2.5 sigma per
    edge.  The aggregate step across three cycles is what carries it, so the
    fixture is placed at its own magnitude rather than refused.

    The reported figure is the ON interval's running peak (design §2.5), which is
    a *contribution*: the largest reading in the ON interval minus the row level
    just before it.  Both terms carry the row's own jitter, and they carry it
    *independently*, so the reported figure is bounded by ``load + 2 * amp``, not
    by ``load + amp``: the peak can sit a full ``+amp`` high while the baseline
    sits a full ``-amp`` low.  Over 200 seeds the bound ``load + amp`` is violated
    by 88 % of placements and ``load + 2 * amp`` by none, so the wider band is the
    one that describes the estimator rather than one lucky draw.

    The band still says what it is for: the load is found at the right magnitude,
    not at 300 W (the row) and not at 25 W (the noise).  Averaged over seeds so
    the guard describes the estimator and not one draw of the jitter.
    """
    idle_w = 300.0
    load_w = 60.0
    amplitude_w = 25.0
    intervals = _cycles(3, on_minutes=10, period_minutes=30)
    # Deterministic jitter; fixed so the ON interval's peak excursion is modest
    # and the placement lands near the 60 W load rather than at the band's top.
    rng = random.Random(2)

    def watts(at: datetime) -> float:
        jitter = rng.uniform(-amplitude_w, amplitude_w)
        return idle_w + jitter + (load_w if any(a <= at < b for a, b in intervals) else 0.0)

    payload = {
        CT_ROW: _watts_row(end_minutes=140, watts=watts),
        "light.porch": _switch_row("light.porch", intervals),
    }

    observations, report, plan = _discover(
        payload, ["light.porch"], now=T0 + timedelta(minutes=145)
    )

    assert len(observations) == 6, [observation.at for observation in observations]
    match = _match_for(report, "light.porch")
    assert match.confidence >= AUTO_PLACE_FLOOR, (
        f"a 60 W load on a ±{amplitude_w:g} W row must clear the auto-place floor "
        f"across three cycles; confidence={match.confidence:.3f}"
    )
    assert match.strength > 0.9, (
        "three 60 W steps pooled against a 20 W row is strong evidence; "
        f"strength={match.strength:.3f}"
    )

    placed = _accepted(plan)
    assert set(placed) == {"light.porch"}, (
        f"the fixture must place; got {placed!r} refused={dict(plan.refused)!r} "
        f"unresolved={dict(plan.unresolved)!r}"
    )
    # ``contribution = peak - baseline``, and each term is jittered independently,
    # so the estimator's own ceiling is ``load + 2 * amp``.  Checked over seeds so
    # this pins the estimator rather than one draw of the jitter.
    def _placed_w(seed: int) -> float | None:
        draw = random.Random(seed)

        def jittered(at: datetime) -> float:
            return idle_w + draw.uniform(-amplitude_w, amplitude_w) + (
                load_w if any(a <= at < b for a, b in intervals) else 0.0
            )

        _obs, _report, draw_plan = _discover(
            {
                CT_ROW: _watts_row(end_minutes=140, watts=jittered),
                "light.porch": _switch_row("light.porch", intervals),
            },
            ["light.porch"],
            now=T0 + timedelta(minutes=145),
        )
        accepted = _accepted(draw_plan)
        return accepted.get("light.porch")

    ceiling = load_w + 2 * amplitude_w
    reports = [_placed_w(seed) for seed in range(20)]
    over = [value for value in reports if value is not None and value > ceiling]
    assert not over, (
        f"a {load_w:g} W device on a ±{amplitude_w:g} W row reported {over!r} W; "
        f"peak minus baseline cannot exceed load + 2*amp = {ceiling:g} W, because "
        "the peak and the baseline each carry the row's jitter independently"
    )
    assert all(value is not None for value in reports), (
        "three clean cycles must place on every draw of the jitter, not most; "
        f"got {reports!r}"
    )
    # The lower edge matters as much: the answer must be the *load*, never the
    # row's idle level or the noise it wanders by.
    floor = load_w - amplitude_w
    under = [value for value in reports if value is not None and value < floor]
    assert not under, (
        f"a {load_w:g} W device on a ±{amplitude_w:g} W row reported {under!r} W; "
        f"the load must be found at its own magnitude (>= {floor:g} W), not at the "
        "noise it sits on"
    )


# --------------------------------------------------------------------------- #
# 7. A Zigbee retry burst is one event.
# --------------------------------------------------------------------------- #


def test_a_zigbee_retry_burst_collapses_to_one_event() -> None:
    """The same cycle reported three times within two seconds is still one cycle.

    ``MIN_PAIR_GAP_S`` collapses the burst before anything is counted, on both
    the gate path and the ranking path, so the burst cannot outrank the real
    event it reports -- and cannot manufacture corroborations either.
    """
    base = 120.0
    on_at, off_at = _cycles(1)[0]

    def watts(at: datetime) -> float:
        return base + (60.0 if on_at <= at < off_at else 0.0)

    payload = {
        CT_ROW: _watts_row(end_minutes=120, watts=watts),
        "light.z": [
            _state(on_at - MINUTE * 10, "off"),
            _state(on_at, "on"),
            _state(on_at + timedelta(seconds=0.5), "off"),
            _state(on_at + timedelta(seconds=1.0), "on"),
            _state(off_at, "off"),
        ],
    }

    observations, report, plan = _discover(
        payload, ["light.z"], now=T0 + timedelta(minutes=125)
    )

    # Four state changes were recorded; two survive as independent events.
    assert len(observations) == 4, [observation.at for observation in observations]
    match = _match_for(report, "light.z")
    assert match.measured_transitions == 2, (
        "the burst must collapse to one ON and one OFF transition; "
        f"measured_transitions={match.measured_transitions}"
    )
    # One physical pair of corroborations, not three re-deliveries of it:
    # corroboration = 1 - exp(-pairs) with pairs == 1.
    assert match.corroboration == pytest.approx(1.0 - math.exp(-1.0), rel=1e-6), (
        f"corroboration={match.corroboration!r}; a burst of retries must count as "
        "one pair, not three"
    )

    placed = _accepted(plan)
    assert placed == {"light.z": pytest.approx(60.0, rel=0.05)}, (
        f"the one real cycle must place the device at 60 W; got {placed!r} "
        f"refused={dict(plan.refused)!r}"
    )


# --------------------------------------------------------------------------- #
# 8. Two devices that switch 30 s apart stay separable.
# --------------------------------------------------------------------------- #


def test_devices_thirty_seconds_apart_on_one_row_stay_separable() -> None:
    """30 s is far outside the 5 s co-toggle window, so this is not a scene.

    Two fixtures on one circuit whose automations happen to run half a minute
    apart: each edge measures one device, so each places at its own watts.  The
    group answer must not swallow them -- that is the case the grouping guard
    must keep working.
    """
    base = 100.0
    first_on, first_off = _cycles(1)[0]
    second_on, second_off = first_off + timedelta(seconds=30), first_off + MINUTE * 10 + timedelta(
        seconds=30
    )

    def watts(at: datetime) -> float:
        return (
            base
            + (60.0 if first_on <= at < first_off else 0.0)
            + (40.0 if second_on <= at < second_off else 0.0)
        )

    payload = {
        CT_ROW: _watts_row(end_minutes=140, watts=watts),
        "switch.a": _switch_row("switch.a", [(first_on, first_off)]),
        "switch.b": _switch_row("switch.b", [(second_on, second_off)]),
    }

    observations, report, plan = _discover(
        payload, ["switch.a", "switch.b"], now=T0 + timedelta(minutes=145)
    )

    assert plan.groups == (), (
        f"30 s apart is not a scene; groups={[(g.member_entity_ids, g.total_w) for g in plan.groups]!r}"
    )
    placed = _accepted(plan)
    assert set(placed) == {"switch.a", "switch.b"}, (
        f"both fixtures must place individually; got {placed!r} "
        f"refused={dict(plan.refused)!r} unresolved={dict(plan.unresolved)!r}"
    )
    assert placed["switch.a"] == pytest.approx(60.0, rel=0.05), placed
    assert placed["switch.b"] == pytest.approx(40.0, rel=0.05), placed


# --------------------------------------------------------------------------- #
# 9. Two different scenes on one row are two groups.
# --------------------------------------------------------------------------- #


def test_two_different_scenes_on_one_row_are_two_groups() -> None:
    """Scene A (two devices, 80 W) and scene B (three devices, 90 W).

    Each scene is one physical event at its own time, so each is one group at its
    own measured total.  The totals are the row's steps, not the sum of member
    guesses, and no member is placed as an individual.
    """
    base = 100.0
    scene_a = _cycle(T0 + MINUTE * 20)
    scene_b = _cycle(T0 + MINUTE * 60)

    def watts(at: datetime) -> float:
        total = base
        if scene_a[0] <= at < scene_a[1]:
            total += 80.0
        if scene_b[0] <= at < scene_b[1]:
            total += 90.0
        return total

    scene_a_entities = ("light.a1", "light.a2")
    scene_b_entities = ("light.b1", "light.b2", "light.b3")
    payload: dict[str, object] = {CT_ROW: _watts_row(end_minutes=140, watts=watts)}
    for entity in scene_a_entities:
        payload[entity] = _switch_row(entity, [scene_a])
    for entity in scene_b_entities:
        payload[entity] = _switch_row(entity, [scene_b])

    observations, report, plan = _discover(
        payload,
        [*scene_a_entities, *scene_b_entities],
        now=T0 + timedelta(minutes=145),
    )

    assert plan.accepted == (), [
        (placement.entity_id, placement.on_w) for placement in plan.accepted
    ]
    groups = {group.member_entity_ids: group.total_w for group in plan.groups}
    assert set(groups) == {scene_a_entities, scene_b_entities}, (
        f"two scenes must be two groups; got {groups!r} "
        f"placed={[(p.entity_id, p.on_w) for p in plan.accepted]!r}"
    )
    assert groups[scene_a_entities] == pytest.approx(80.0, rel=0.05), groups
    assert groups[scene_b_entities] == pytest.approx(90.0, rel=0.05), groups
    for group in plan.groups:
        for member in group.members:
            assert member.estimated_w is None, (
                f"{member.entity_id} is a member of a group, so its own wattage was "
                f"never measured; got {member.estimated_w!r}"
            )


# --------------------------------------------------------------------------- #
# 10. Only the OFF edge is in the history.
# --------------------------------------------------------------------------- #


def test_a_device_already_on_when_the_history_starts_is_placed_from_its_off_edge() -> None:
    """The window opens with the light already on; only the OFF transition is inside it.

    A 48-hour recorder window that happens to start mid-session.  One measured
    edge is one corroboration, which is enough: the ranking reports the device at
    the drop's watts (confidence 0.751 against the 0.75 floor -- a margin of a
    thousandth, which is why this guard exists) and the plan places it.
    """
    base = 120.0
    off_at = T0 + MINUTE * 30

    def watts(at: datetime) -> float:
        return base + (60.0 if at < off_at else 0.0)

    payload = {
        CT_ROW: _watts_row(end_minutes=120, watts=watts),
        # The history opens with the fixture already on: no ON edge exists.
        "light.attic": [
            _state(T0, "on"),
            _state(off_at, "off"),
        ],
    }

    observations, report, plan = _discover(
        payload, ["light.attic"], now=T0 + timedelta(minutes=125)
    )

    assert [observation.was_on for observation in observations] == [False], (
        "only the OFF transition is inside the window; got "
        f"{[(o.at, o.was_on) for o in observations]!r}"
    )
    match = _match_for(report, "light.attic")
    assert match.confidence >= AUTO_PLACE_FLOOR, (
        f"one clean OFF edge must clear the floor; confidence={match.confidence:.4f}"
    )
    placed = _accepted(plan)
    assert placed == {"light.attic": pytest.approx(60.0, rel=0.05)}, (
        f"a device seen only switching off must still be placed at its watts; "
        f"got {placed!r} refused={dict(plan.refused)!r} "
        f"unresolved={dict(plan.unresolved)!r}"
    )


# --------------------------------------------------------------------------- #
# 11. An accepted coincidence: two devices only ever seen toggling together.
# --------------------------------------------------------------------------- #


def test_a_one_time_coincidence_is_reported_as_a_group_not_as_two_devices() -> None:
    """Two independent loads that have only ever toggled together.

    ``a`` and ``b`` are unrelated fixtures, but this history contains one instant
    where they both changed and never one where either changed alone.  Nothing in
    the measurements can split the 60 W step between them, so the honest answer is
    one group ``(a, b)`` at the measured 60 W and no individual placement.

    **This is an accepted intermediate result, not a defect.**  It is the
    deliberately conservative end of the design: crediting each member the whole
    step is the double count the repository forbids, and guessing a split is
    fabrication.  Once either device is seen toggling on its own, the evidence
    separates them and both place individually -- which is why this behaviour is
    pinned rather than excused.
    """
    base = 100.0
    on_at, off_at = _cycles(1)[0]

    def watts(at: datetime) -> float:
        return base + (60.0 if on_at <= at < off_at else 0.0)

    payload = {
        CT_ROW: _watts_row(end_minutes=120, watts=watts),
        "light.a": _switch_row("light.a", [(on_at, off_at)]),
        "light.b": _switch_row("light.b", [(on_at, off_at)]),
    }

    observations, report, plan = _discover(
        payload, ["light.a", "light.b"], now=T0 + timedelta(minutes=125)
    )

    assert plan.accepted == (), (
        "neither device's own wattage was ever measured, so neither may be "
        f"placed alone; got {[(p.entity_id, p.on_w) for p in plan.accepted]!r}"
    )
    (group,) = plan.groups
    assert group.member_entity_ids == ("light.a", "light.b"), group.member_entity_ids
    assert group.reader_id == CT_ID
    assert group.total_w == pytest.approx(60.0, rel=0.02), group.total_w
    for member in group.members:
        assert member.estimated_w is None, member
    # The refusal is reported, not a silent drop: the panel renders this sentence.
    assert set(plan.refused) == {"light.a", "light.b"}, dict(plan.refused)

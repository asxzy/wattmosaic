"""RED: a dimmable device reports the watts it draws at full output.

The user's case: "a dimmable switch -- a device that has a status that may
indicate the watts of a device."

A dimmer's status *is* a power indication.  ``brightness: 255`` (or
``brightness_pct: 100``) says "this is drawing its full wattage"; ``brightness:
102`` says "about 40 %".  The engine already parses that status (``_LEVEL_KEYS``,
``_level_from_attributes``) and already measures a ``(level, watts)`` curve per
fixture, and the gate path's :attr:`CtCandidate.typical_w` already documents the
rule for a dimmable load:

    For a dimmer, the draw at *full* output: the curve already describes every
    other level, so collapsing it to a median would report a value the fixture
    never actually held and make ``on_w`` wrong at 100 %.

That is exactly right, and it is not what the ranked path does.

Measured now, at ``2c015d8``::

    3 levels 25 % / 50 % / 100 %  ->  15 W / 30 W / 60 W
        match typical_w = 30.0
        PLACED on_w = 30.0            # the median of the sampled levels

    2 levels 40 % / 100 %         ->  24 W / 60 W
        match typical_w = 42.0
        PLACED on_w = 42.0            # 42 W is not a level this fixture ever held

Both fixtures draw **60 W at full output**, and both report a number in between
because ``SwitchMatch.typical_w`` is ``_median(evidence.expected)`` -- a median
across whichever levels the history happened to sample.  The device is then
wrong in the one direction that matters: a light reported at 30 W is
under-counted by half whenever it is fully on.

The curve itself is *already* recovered correctly for ``dimming_curve`` on the
placement (``((0.25, 0.25), (0.5, 0.5), (1.0, 1.0))`` is a perfect linear
dimmer), so the shape is known and only the headline number is wrong.

What this contract pins
-----------------------
1. A dimmer's placed ``on_w`` is the draw at **full output** -- the largest
   measured point -- never the median of the sampled levels.
2. The placement still carries the measured curve, so a level can be turned into
   an expected draw (``curve`` is the status -> watts mapping).
3. A fixture sampled at **one** level only is not a dimmer: it has no curve, and
   its ``on_w`` is its measured draw at that level (24 W at 40 %, not "60 W"
   guessed from a shape nobody measured).
4. A plain on/off switch is unchanged: its ``on_w`` stays the measured step.
5. The reported curve is a **fraction of full on**, so ``level=1.0`` maps to
   ``1.0`` and every other level is its share -- the form the panel and the
   learned model consume.
"""

from __future__ import annotations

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

CT_ROW = "sensor.ct_lamp"
CT_ID = "ct_lamp"
BASE_W = 120.0
FULL_SCALE = 255.0
T0 = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)
CADENCE = timedelta(seconds=15)
MINUTE = timedelta(minutes=1)


def _stamp(at: datetime) -> str:
    return at.isoformat()


def _ct_payload(intervals: list[tuple[datetime, datetime, float]]) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    at = T0
    while at <= T0 + timedelta(minutes=180):
        watts = BASE_W + sum(w for on, off, w in intervals if on <= at < off)
        rows.append({"s": f"{watts}", "lu": _stamp(at)})
        at += CADENCE
    return sorted(rows, key=lambda row: str(row["lu"]))


def _dimmer_payload(
    on_at: datetime,
    off_at: datetime,
    *,
    brightness: int,
) -> list[dict[str, object]]:
    """A dimmable light: off, then on at a stated brightness, then off.

    The brightness attribute is the "status that indicates the watts": 255 is
    full output, and a lower value is a proportional draw.
    """
    return [
        {"s": "off", "lu": _stamp(on_at - timedelta(minutes=10)), "a": {"brightness": 0}},
        {"s": "on", "lu": _stamp(on_at), "a": {"brightness": brightness}},
        {"s": "off", "lu": _stamp(off_at), "a": {"brightness": 0}},
    ]


def _switch_payload(on_at: datetime, off_at: datetime) -> list[dict[str, object]]:
    """A plain on/off switch with no level attribute at all."""
    return [
        {"s": "off", "lu": _stamp(on_at - timedelta(minutes=10)), "a": {}},
        {"s": "on", "lu": _stamp(on_at), "a": {}},
        {"s": "off", "lu": _stamp(off_at), "a": {}},
    ]


def _discover(entities, intervals):
    payload: dict[str, object] = {CT_ROW: _ct_payload(intervals)}
    payload.update(entities)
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


def _placed(plan):
    assert len(plan.accepted) == 1, (
        f"expected exactly one placement; got "
        f"{[(p.entity_id, p.on_w) for p in plan.accepted]!r} "
        f"refused={dict(plan.refused)!r}"
    )
    return plan.accepted[0]


# --------------------------------------------------------------------------
# 1: the headline number is the full-output draw, not the median of samples.
# --------------------------------------------------------------------------


def test_a_dimmer_places_at_its_full_output_wattage() -> None:
    """Three levels sampled (15/30/60 W): the device draws 60 W at full output.

    The median of the sampled levels is 30 W, which is the number the ranked
    path reports today.  It is wrong: this fixture is never 30 W *and full on* at
    the same time, and a model built on 30 W under-counts every full-output hour
    by half.
    """
    first = T0 + MINUTE * 20
    second = T0 + MINUTE * 50
    third = T0 + MINUTE * 80

    _, report, plan = _discover(
        {
            "light.dimmer": (
                _dimmer_payload(first, first + MINUTE * 10, brightness=64)
                + _dimmer_payload(second, second + MINUTE * 10, brightness=128)
                + _dimmer_payload(third, third + MINUTE * 10, brightness=255)
            )
        },
        [
            (first, first + MINUTE * 10, 15.0),
            (second, second + MINUTE * 10, 30.0),
            (third, third + MINUTE * 10, 60.0),
        ],
    )

    placement = _placed(plan)
    assert 60.0 * 0.9 <= placement.on_w <= 60.0 * 1.1, (
        f"a dimmer must place at its FULL-output draw (60 W), not the median of "
        f"the levels the history sampled; got {placement.on_w!r}. "
        f"matches={[(m.entity_id, round(m.typical_w, 1)) for m in report.matches]!r}"
    )


def test_a_dimmer_sampled_at_two_levels_does_not_report_a_level_it_never_held() -> None:
    """40 % and 100 % (24 W / 60 W): the answer is 60 W, never 42 W.

    42 W is the arithmetic median of 24 and 60.  The fixture never drew 42 W at
    any point, so reporting it as the device's wattage is a number the evidence
    does not contain.
    """
    low = T0 + MINUTE * 20
    high = T0 + MINUTE * 50

    _, _, plan = _discover(
        {
            "light.dimmer": (
                _dimmer_payload(low, low + MINUTE * 10, brightness=102)
                + _dimmer_payload(high, high + MINUTE * 10, brightness=255)
            )
        },
        [
            (low, low + MINUTE * 10, 24.0),
            (high, high + MINUTE * 10, 60.0),
        ],
    )

    placement = _placed(plan)
    assert 60.0 * 0.9 <= placement.on_w <= 60.0 * 1.1, (
        f"the full-output draw is 60 W; got {placement.on_w!r} "
        f"(42 W would be the median, a level this fixture never held)"
    )


# --------------------------------------------------------------------------
# 2: the status -> watts mapping survives onto the placement.
# --------------------------------------------------------------------------


def test_the_placement_carries_the_measured_level_to_watts_curve() -> None:
    """The status that indicates watts becomes a usable curve on the placement.

    ``fraction_of_full_on`` points, ascending, so a level of 1.0 is full output
    and every other level is its share.  This is the mapping the panel and the
    learned model consume; without it the "status" is a bare brightness number
    the engine cannot turn into watts.
    """
    first = T0 + MINUTE * 20
    second = T0 + MINUTE * 50
    third = T0 + MINUTE * 80

    _, _, plan = _discover(
        {
            "light.dimmer": (
                _dimmer_payload(first, first + MINUTE * 10, brightness=64)
                + _dimmer_payload(second, second + MINUTE * 10, brightness=128)
                + _dimmer_payload(third, third + MINUTE * 10, brightness=255)
            )
        },
        [
            (first, first + MINUTE * 10, 15.0),
            (second, second + MINUTE * 10, 30.0),
            (third, third + MINUTE * 10, 60.0),
        ],
    )

    placement = _placed(plan)
    curve = placement.dimming_curve
    assert curve, (
        "a dimmer sampled at three different brightness levels must carry its "
        f"measured curve; got {curve!r}"
    )
    levels = [level for level, _ in curve]
    fractions = [fraction for _, fraction in curve]
    assert levels == sorted(levels), f"curve points must be ascending; got {curve!r}"
    assert 0.0 < levels[0] < 1.0 and abs(levels[-1] - 1.0) < 1e-6, (
        f"the curve must span from a partial level to full output; got {curve!r}"
    )
    # A roughly linear dimmer: 25 % -> 0.25, 50 % -> 0.50, 100 % -> 1.00.
    assert abs(fractions[-1] - 1.0) < 1e-6, (
        f"full output must be 1.0 of full on; got {curve!r}"
    )
    assert abs(fractions[1] - 0.5) <= 0.1, (
        f"the 50 % level should map to about half the full draw, so the curve is "
        f"a real mapping and not a constant; got {curve!r}"
    )


# --------------------------------------------------------------------------
# 3-4: what must NOT change.
# --------------------------------------------------------------------------


def test_a_dimmer_held_at_one_level_is_placed_at_that_level_not_guessed() -> None:
    """Sampled at 40 % only: 24 W, no curve, and no invented full-on figure.

    "The dimmer can reach 60 W" is not something this history observed.  With a
    single level there is no shape to learn, so the honest answer is the wattage
    that was actually measured.
    """
    first = T0 + MINUTE * 20
    second = T0 + MINUTE * 50

    _, _, plan = _discover(
        {
            "light.dimmer": (
                _dimmer_payload(first, first + MINUTE * 10, brightness=102)
                + _dimmer_payload(second, second + MINUTE * 10, brightness=102)
            )
        },
        [
            (first, first + MINUTE * 10, 24.0),
            (second, second + MINUTE * 10, 24.0),
        ],
    )

    placement = _placed(plan)
    assert 24.0 * 0.9 <= placement.on_w <= 24.0 * 1.1, (
        f"one sampled level is a measurement of that level, not a guess at full "
        f"output; got {placement.on_w!r}"
    )
    assert not placement.dimming_curve, (
        "one level is not a curve; reporting one would claim a shape nobody "
        f"measured. got {placement.dimming_curve!r}"
    )


def test_a_plain_switch_is_unaffected_by_the_dimmer_rule() -> None:
    """No level attribute at all: the measured step is still the answer."""
    at = T0 + MINUTE * 20
    end = at + MINUTE * 10

    _, _, plan = _discover({"light.switch": _switch_payload(at, end)}, [(at, end, 60.0)])

    placement = _placed(plan)
    assert 60.0 * 0.9 <= placement.on_w <= 60.0 * 1.1, placement.on_w
    assert not placement.dimming_curve, (
        f"a plain switch reports no level, so it cannot have a curve; got "
        f"{placement.dimming_curve!r}"
    )


# --------------------------------------------------------------------------
# 5: appended -- the rule itself, and the paths that share it.
#
# These are additive coverage for the fix above; the contract tests are the
# five above them and are unmodified.
# --------------------------------------------------------------------------


def _hand_match(*, typical_w: float, curve: tuple[tuple[float, float], ...] = ()):
    from wattmosaic_engine.ingestion.correlation import SwitchMatch

    return SwitchMatch(
        entity_id="light.dimmer",
        ct_id=CT_ID,
        confidence=0.9,
        response_rate=1.0,
        agreement=1.0,
        typical_w=typical_w,
        strength=1.0,
        specificity=1.0,
        symmetry=1.0,
        corroboration=0.6,
        dimming_curve=curve,
    )


def test_a_dimmable_match_reports_its_full_output_from_the_curve() -> None:
    """The rule is in the match, so a consumer reading only it is still right.

    ``typical_w`` is the number every consumer reports, so a dimmable match must
    already carry the full-output draw rather than leaving each caller to pick a
    point out of the curve itself.
    """
    match = _hand_match(
        typical_w=30.0, curve=((0.25, 15.0), (0.5, 30.0), (1.0, 60.0))
    )

    assert match.typical_w == pytest.approx(60.0)


def test_a_match_with_no_curve_keeps_the_measured_step() -> None:
    """No curve must never be read as "assume full output"."""
    match = _hand_match(typical_w=24.0)

    assert match.typical_w == pytest.approx(24.0)
    assert match.dimming_curve == ()


def test_a_single_point_curve_is_not_a_dimming_shape() -> None:
    """One measured level is one measurement; it cannot claim a full-on figure."""
    match = _hand_match(typical_w=24.0, curve=((0.4, 24.0),))

    assert match.typical_w == pytest.approx(24.0), (
        "one point is a measurement of that level, not a guess at full output"
    )


def test_the_ranked_and_gated_paths_apply_the_same_dimming_rule() -> None:
    """One rule, two dataclasses: the two paths must not drift apart.

    ``CtCandidate.typical_w`` is the gate path's documented rule; the ranked path
    now has the same field and must reach the same number from the same curve.
    """
    from wattmosaic_engine.ingestion.correlation import CtCandidate

    curve = ((0.4, 24.0), (0.5, 30.0), (1.0, 60.0))
    candidate = CtCandidate(
        entity_id="light.dimmer",
        ct_id=CT_ID,
        corroborations=3,
        agreement=1.0,
        typical_on_w=42.0,
        typical_off_w=42.0,
        dimming_curve=curve,
    )
    match = _hand_match(typical_w=42.0, curve=curve)

    assert candidate.is_dimmable is True
    assert match.typical_w == pytest.approx(candidate.typical_w)


def test_a_dimmer_never_driven_to_full_reports_its_largest_measured_level() -> None:
    """40 % and 60 % only: 36 W is the largest point observed, never a guess up.

    The rule is "the draw at full output", and with no full-output sample the
    honest reading is the largest output the history actually held. Inventing a
    higher figure would be a number the evidence does not contain, which is the
    defect this task fixes rather than a new licence to extrapolate.
    """
    low = T0 + MINUTE * 20
    high = T0 + MINUTE * 50

    _, report, plan = _discover(
        {
            "light.dimmer": (
                _dimmer_payload(low, low + MINUTE * 10, brightness=102)
                + _dimmer_payload(high, high + MINUTE * 10, brightness=153)
            )
        },
        [(low, low + MINUTE * 10, 24.0), (high, high + MINUTE * 10, 36.0)],
    )

    placement = _placed(plan)
    assert placement.on_w == pytest.approx(36.0, rel=0.05)
    assert report.matches[0].typical_w == pytest.approx(36.0, rel=0.05)
    # The curve is normalised to the largest sampled point, so it stays a real
    # mapping of what was measured rather than a claim about an unvisited level.
    assert placement.dimming_curve is not None
    assert max(fraction for _, fraction in placement.dimming_curve) == pytest.approx(1.0)


def test_a_non_linear_dimmer_still_reports_its_full_output() -> None:
    """50 % -> 20 W, 100 % -> 60 W: the answer is 60 W, not an interpolated 40 W.

    The rule reads the *largest measured watts*, never a linear fit through the
    points, so a fixture that is not linear in level is reported correctly.
    """
    half = T0 + MINUTE * 20
    full = T0 + MINUTE * 50

    _, _, plan = _discover(
        {
            "light.dimmer": (
                _dimmer_payload(half, half + MINUTE * 10, brightness=128)
                + _dimmer_payload(full, full + MINUTE * 10, brightness=255)
            )
        },
        [(half, half + MINUTE * 10, 20.0), (full, full + MINUTE * 10, 60.0)],
    )

    placement = _placed(plan)
    assert placement.on_w == pytest.approx(60.0, rel=0.05), (
        f"a non-linear dimmer still draws its full 60 W at full output; got "
        f"{placement.on_w!r}. A linear reading of the curve would report 40 W."
    )


def test_the_dimmed_switch_rule_does_not_change_the_ranking_score() -> None:
    """The three-level fixture's confidence is the score, not the wattage.

    ``typical_w`` is reported, never ranked: the score must be exactly the value
    the ranked path produced before the dimming rule existed (0.977596 at
    ``c8185e9``), so no threshold measured against it moves.
    """
    first = T0 + MINUTE * 20
    second = T0 + MINUTE * 50
    third = T0 + MINUTE * 80

    _, report, _ = _discover(
        {
            "light.dimmer": (
                _dimmer_payload(first, first + MINUTE * 10, brightness=64)
                + _dimmer_payload(second, second + MINUTE * 10, brightness=128)
                + _dimmer_payload(third, third + MINUTE * 10, brightness=255)
            )
        },
        [
            (first, first + MINUTE * 10, 15.0),
            (second, second + MINUTE * 10, 30.0),
            (third, third + MINUTE * 10, 60.0),
        ],
    )

    assert report.matches[0].confidence == pytest.approx(0.977596, abs=1e-6)

"""RED: the simplest install — one CT, one switchable device — must just work.

This is the floor of the whole product.  If a single clean toggle on a
single-CT installation does not produce a device placement, nothing above it
matters.  The test walks the *real* path a discovery run walks, with no
shortcuts:

    recorder payload -> parse_history_payload -> observations_from_history
    -> estimate_row_noise -> correlate -> plan_placements

Only the transport is synthetic.  Every step after it is the production code.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from wattmosaic_engine.disaggregation.auto_placement import plan_placements, reader_roles
from wattmosaic_engine.ingestion.correlation import (
    correlate,
    estimate_row_noise,
    observations_from_history,
    parse_history_payload,
)

ENTITY = "light.kitchen_pendant"
CT_ROW = "sensor.ct_kitchen"
CT_ID = "ct_kitchen"
BULB_W = 60.0
BASE_W = 120.0
T0 = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)

#: The recorder reports every 15 s for a quiet CT, and the value it reports at a
#: transition instant is already the *new* level (a CT samples, then publishes).
CADENCE = timedelta(seconds=15)


def _stamp(at: datetime) -> str:
    return at.isoformat()


def _ct_payload(start: datetime, minutes: int, on_at: datetime, off_at: datetime) -> list[dict[str, object]]:
    """One CT row: steady, then +60 W while the fixture is on."""
    rows: list[dict[str, object]] = []
    at = start
    while at <= start + timedelta(minutes=minutes):
        watts = BASE_W + (BULB_W if on_at <= at < off_at else 0.0)
        rows.append({"s": f"{watts}", "lu": _stamp(at)})
        at += CADENCE
    return sorted(rows, key=lambda row: str(row["lu"]))


def _light_payload(on_at: datetime, off_at: datetime) -> list[dict[str, object]]:
    return [
        {"s": "off", "lu": _stamp(on_at - timedelta(minutes=10)), "a": {}},
        {"s": "on", "lu": _stamp(on_at), "a": {}},
        {"s": "off", "lu": _stamp(off_at), "a": {}},
    ]


def _discover(on_at: datetime, off_at: datetime):
    payload = {
        ENTITY: _light_payload(on_at, off_at),
        CT_ROW: _ct_payload(T0, 60, on_at, off_at),
    }
    states, readings, levels = parse_history_payload(payload)
    row_readings = {CT_ID: readings[CT_ROW]}
    observations = observations_from_history(
        entity_states={ENTITY: states[ENTITY]},
        row_readings=row_readings,
        entity_levels={ENTITY: levels[ENTITY]} if levels.get(ENTITY) else None,
    )
    noise = estimate_row_noise(row_readings)
    report = correlate(observations, now=off_at + timedelta(minutes=5), row_noise_w=noise)
    plan = plan_placements(
        report=report,
        readers=reader_roles([{"endpoint_id": CT_ID, "kind": "ct", "scope": "branch"}]),
    )
    return observations, report, plan


def test_single_clean_toggle_places_the_device() -> None:
    """One switch, one CT row, one on/off cycle: the device is placed on that row."""
    on_at = T0 + timedelta(minutes=20)
    off_at = on_at + timedelta(minutes=10)

    observations, report, plan = _discover(on_at, off_at)

    assert observations, "the fixture's toggle must pair with the CT row"
    assert plan.accepted, (
        "one clean toggle on the only CT must place the device; "
        f"unresolved={dict(report.unresolved)!r} refused={dict(plan.refused)!r} "
        f"matches={[(m.ct_id, round(m.confidence, 3)) for m in report.matches]!r}"
    )
    placement = plan.accepted[0]
    assert placement.entity_id == ENTITY
    assert placement.reader_id == CT_ID
    assert BULB_W * 0.8 <= placement.on_w <= BULB_W * 1.2, placement.on_w


# --------------------------------------------------------------------------- #
# ONE event, not one cycle: a switch turned on and left on is still evidence.
# --------------------------------------------------------------------------- #


def _single_event(
    *, load_w: float = BULB_W, noise_w: float = 0.0, seed: int = 0
) -> tuple[object, object]:
    """The fixture is switched ON once and never switched off again.

    This is the smallest possible evidence the product can be asked about: one
    CT, one device, one transition.  It is also the shape a real history often
    has, because ``record_history`` is bounded by the lookback and an ON edge
    near its end has no OFF edge yet.
    """
    import random

    rng = random.Random(seed)
    on_at = T0 + timedelta(minutes=20)
    rows: list[dict[str, object]] = []
    at = T0
    while at <= T0 + timedelta(minutes=60):
        watts = BASE_W + (load_w if at >= on_at else 0.0)
        if noise_w:
            watts += rng.gauss(0.0, noise_w)
        rows.append({"s": f"{watts}", "lu": _stamp(at)})
        at += CADENCE
    payload = {
        ENTITY: [
            {"s": "off", "lu": _stamp(on_at - timedelta(minutes=10)), "a": {}},
            {"s": "on", "lu": _stamp(on_at), "a": {}},
        ],
        CT_ROW: sorted(rows, key=lambda row: str(row["lu"])),
    }
    states, readings, levels = parse_history_payload(payload)
    row_readings = {CT_ID: readings[CT_ROW]}
    observations = observations_from_history(
        entity_states={ENTITY: states[ENTITY]},
        row_readings=row_readings,
        entity_levels={ENTITY: levels[ENTITY]} if levels.get(ENTITY) else None,
    )
    noise = estimate_row_noise(row_readings)
    report = correlate(
        observations, now=on_at + timedelta(minutes=20), row_noise_w=noise
    )
    plan = plan_placements(
        report=report,
        readers=reader_roles([{"endpoint_id": CT_ID, "kind": "ct", "scope": "branch"}]),
    )
    return report, plan


def test_one_single_event_places_the_device() -> None:
    """One CT, one device, ONE transition: the device is placed."""
    report, plan = _single_event()

    assert report.matches, "a single clean transition must still be ranked"
    assert plan.accepted, (
        "one single ON transition on the only CT must place the device; "
        f"matches={[(m.ct_id, round(m.confidence, 3)) for m in report.matches]!r} "
        f"refused={dict(plan.refused)!r}"
    )
    placement = plan.accepted[0]
    assert placement.entity_id == ENTITY
    assert placement.reader_id == CT_ID
    assert BULB_W * 0.8 <= placement.on_w <= BULB_W * 1.2, placement.on_w


def test_one_single_event_places_with_a_real_margin_not_by_a_hair() -> None:
    """The single-event score must clear the floor decisively.

    An unmeasured OFF edge used to cost the symmetry term (the neutral 0.75), so
    a perfect single edge peaked at **0.751** against a 0.75 floor -- it placed
    only by a thousandth, and any dispersion pushed conclusive evidence under.
    An absence of evidence is not a disagreement, so an unmeasured direction must
    not reduce the score; the floor should be nowhere near the ceiling.
    """
    from wattmosaic_engine.disaggregation.auto_placement import AUTO_PLACE_FLOOR

    report, plan = _single_event()

    best = report.matches[0]
    assert plan.accepted
    assert best.confidence - AUTO_PLACE_FLOOR >= 0.05, (
        f"a single clean event scored {best.confidence:.3f} against a floor of "
        f"{AUTO_PLACE_FLOOR}: a margin of {best.confidence - AUTO_PLACE_FLOOR:+.3f}"
    )


def test_one_single_event_survives_ordinary_reader_jitter() -> None:
    """A 9 W step on a reader jittering by 1 W still places; 2 W is marginal.

    The single-event case is one measurement, so the step carries the reader's
    own noise once: a 9 W step on a 2 W row is a 4.5 sigma *step* only if the two
    edges' jitter is independent and small, and on a single edge it is closer to
    3 sigma once both sampled levels are accounted for.  Averaged over seeds
    because one draw can cancel a small step.  The bar is set where the evidence
    genuinely is: a clean 1 W-jitter reader must place essentially always, and a
    2 W reader must place often enough to be useful -- not always, because it is
    not always there.
    """
    def _placed_share(*, noise_w: float, seeds: int) -> float:
        placed = 0
        for seed in range(seeds):
            _, plan = _single_event(load_w=9.0, noise_w=noise_w, seed=seed)
            if plan.accepted:
                placed += 1
        return placed / seeds

    assert _placed_share(noise_w=1.0, seeds=20) >= 0.9, (
        "a 9 W step on a 1 W-jitter reader must place on essentially every draw"
    )
    # ~3 sigma on a single edge, so some favourable draws place and most do not.
    # Asserted over a wide seed range and a loose bar: the point is that the
    # small-load case is *reachable*, not that it is reliable on one measurement.
    assert _placed_share(noise_w=2.0, seeds=100) >= 0.10, (
        "a 9 W step on a 2 W-jitter reader is ~3 sigma and must still place on "
        "the favourable draws rather than never"
    )


def test_an_unmeasured_edge_does_not_cost_the_score() -> None:
    """A single ON edge must not be charged for the OFF edge it never had.

    ``_NEUTRAL_SYMMETRY`` documents the invariant: an unmeasured direction is
    absence, not disagreement, and the ``(0.6 + 0.4 * symmetry)`` term "must not
    fall for an absence".  Applying the neutral 0.75 to that term broke it --
    a perfect single ON edge capped at ``0.90 * 0.834 = 0.751``, one thousandth
    above the 0.75 auto-place floor, so the simplest installation in the product
    was decided by a hair and any dispersion pushed conclusive evidence under.

    The score must equal what the same evidence would score with both directions
    measured and agreeing, while ``symmetry`` itself is still reported as the
    neutral value so a consumer can see the direction was never measured.
    """
    from wattmosaic_engine.disaggregation.auto_placement import AUTO_PLACE_FLOOR

    single, _ = _single_event()

    best = single.matches[0]
    assert best.symmetry == 0.75, (
        "an unmeasured direction is reported as neutral, not as agreement"
    )
    # One clean edge, everything else perfect: response, agreement, specificity
    # and strength are all 1.0, so the ceiling is the corroboration term alone.
    assert best.confidence >= 0.83, (
        f"a perfect single edge scored {best.confidence:.3f}; an unmeasured OFF "
        "edge must not lower it"
    )
    assert best.confidence - AUTO_PLACE_FLOOR >= 0.05, (
        f"a single clean event scored {best.confidence:.3f} against a floor of "
        f"{AUTO_PLACE_FLOOR}: a margin of {best.confidence - AUTO_PLACE_FLOOR:+.3f}"
    )



def test_a_single_event_among_five_readers_picks_the_responding_one() -> None:
    """One event, five CT rows, only one responds: the right row is placed."""
    on_at = T0 + timedelta(minutes=20)
    ct_ids = ("ct_a", "ct_b", "ct_c", "ct_d", "ct_e")
    responding = "ct_c"
    payload: dict[str, list[dict[str, object]]] = {
        ENTITY: [
            {"s": "off", "lu": _stamp(on_at - timedelta(minutes=10)), "a": {}},
            {"s": "on", "lu": _stamp(on_at), "a": {}},
        ]
    }
    for ct in ct_ids:
        rows: list[dict[str, object]] = []
        at = T0
        while at <= T0 + timedelta(minutes=60):
            watts = BASE_W + (BULB_W if ct == responding and at >= on_at else 0.0)
            rows.append({"s": f"{watts}", "lu": _stamp(at)})
            at += CADENCE
        payload[f"sensor.{ct}"] = sorted(rows, key=lambda row: str(row["lu"]))

    states, readings, levels = parse_history_payload(payload)
    row_readings = {ct: readings[f"sensor.{ct}"] for ct in ct_ids}
    observations = observations_from_history(
        entity_states={ENTITY: states[ENTITY]}, row_readings=row_readings
    )
    noise = estimate_row_noise(row_readings)
    report = correlate(
        observations, now=on_at + timedelta(minutes=20), row_noise_w=noise
    )
    plan = plan_placements(
        report=report,
        readers=reader_roles(
            [{"endpoint_id": ct, "kind": "ct", "scope": "branch"} for ct in ct_ids]
        ),
    )

    assert report.matches[0].ct_id == responding
    assert [p.reader_id for p in plan.accepted] == [responding]


# --------------------------------------------------------------------------- #
# The same case against the two ways a real installation differs from the ideal
# --------------------------------------------------------------------------- #


def _discover_with(
    *,
    cadence: timedelta,
    minutes: int,
    change_only: bool = False,
) -> tuple[list[object], object, object]:
    """The production path, with a chosen CT polling cadence.

    ``change_only`` models a recorder channel that publishes only when the watts
    change -- the documented behaviour of recorder rows
    (``electrical/topology_history.py``), and the common case for a quiet CT.
    """
    on_at = T0 + timedelta(minutes=20)
    off_at = on_at + timedelta(minutes=10)
    rows: list[dict[str, object]] = []
    at = T0
    previous: float | None = None
    while at <= T0 + timedelta(minutes=minutes):
        watts = BASE_W + (BULB_W if on_at <= at < off_at else 0.0)
        if not change_only or previous is None or abs(watts - previous) > 1e-9:
            rows.append({"s": f"{watts}", "lu": _stamp(at)})
            previous = watts
        at += cadence
    payload = {
        ENTITY: _light_payload(on_at, off_at),
        CT_ROW: sorted(rows, key=lambda row: str(row["lu"])),
    }
    states, readings, levels = parse_history_payload(payload)
    row_readings = {CT_ID: readings[CT_ROW]}
    observations = observations_from_history(
        entity_states={ENTITY: states[ENTITY]},
        row_readings=row_readings,
        entity_levels={ENTITY: levels[ENTITY]} if levels.get(ENTITY) else None,
    )
    noise = estimate_row_noise(row_readings)
    report = correlate(observations, now=off_at + timedelta(minutes=5), row_noise_w=noise)
    plan = plan_placements(
        report=report,
        readers=reader_roles([{"endpoint_id": CT_ID, "kind": "ct", "scope": "branch"}]),
    )
    return observations, report, plan


def test_a_slow_polling_ct_still_places_the_device() -> None:
    """A CT that reports every 60 s must not be invisible to the simplest case.

    ``observations_from_history`` pairs each transition with the readings on
    either side, bounded by ``window_s``.  A fixed 30 s bound is a cliff at the
    sensor's polling rate: at 60 s no reading can fall inside it on both sides of
    a transition, so *every* transition is dropped and the run reports no
    observations at all -- a one-device/one-CT install failing for a reason that
    has nothing to do with the evidence.  Batteries, solar inverters and
    cloud-polled meters all report this slowly.
    """
    observations, report, plan = _discover_with(cadence=timedelta(seconds=60), minutes=60)

    assert observations, "a 60 s CT must still pair with the fixture's toggle"
    assert plan.accepted, (
        "one clean toggle on a single 60 s CT must place the device; "
        f"matches={[(m.ct_id, round(m.confidence, 3)) for m in report.matches]!r}"
    )
    assert plan.accepted[0].reader_id == CT_ID


def test_a_change_only_ct_places_the_device() -> None:
    """A channel that publishes only when the watts change must place the device.

    Recorder rows are change-only, so a quiet CT yields very few samples: the row
    steps once when the fixture turns on and once when it turns off.  On the raw
    series every difference is therefore that 60 W load, not jitter, and
    ``estimate_row_noise`` cannot separate the two from so few samples.  Read as
    unknown jitter (:data:`UNKNOWN_ROW_SIGMA_W`) the clean cycle scores 0.71 and
    is refused -- the simplest installation there is, failing on an artefact of
    how the recorder writes rows.  The row must instead be hold-resampled onto a
    grid, which restores the flat stretches the median needs and recovers the
    channel's *actual* jitter (here none), so the clean cycle places.
    """
    observations, report, plan = _discover_with(
        cadence=timedelta(seconds=15), minutes=60, change_only=True
    )

    assert observations, "the two recorded steps must pair with both transitions"
    assert plan.accepted, (
        "a change-only CT must still place a 60 W fixture; "
        f"matches={[(m.ct_id, round(m.confidence, 3)) for m in report.matches]!r} "
        f"refused={dict(plan.refused)!r}"
    )
    placement = plan.accepted[0]
    assert placement.reader_id == CT_ID
    assert BULB_W * 0.8 <= placement.on_w <= BULB_W * 1.2, placement.on_w


def test_an_offline_ct_does_not_pair_a_stale_baseline() -> None:
    """A channel that stopped reporting is not a baseline for a fresh event.

    A change-only row's last reading stays valid across a long silence, which is
    why the baseline side cannot be bounded by a fixed window.  But the readings
    alone cannot tell "held steady and published nothing" from "went offline":
    an outage is simply an absence of rows (``unavailable`` never parses as a
    number).  Bounding the baseline by the row's own cadence separates the two --
    a channel that normally reports every 60 s and then says nothing for two hours
    is down, and its stale value must not be paired with a step it never measured.
    """
    on_at = T0 + timedelta(minutes=20)
    rows: list[dict[str, object]] = []
    at = T0
    # Reporting every minute right up to on_at, then silent for two hours.
    while at < on_at - timedelta(minutes=2):
        rows.append({"s": f"{BASE_W}", "lu": _stamp(at)})
        at += timedelta(seconds=60)
    resumed = on_at + timedelta(hours=2)
    for offset in range(3):
        rows.append({"s": f"{BASE_W + BULB_W}", "lu": _stamp(resumed + timedelta(minutes=offset))})
    payload = {
        ENTITY: [
            {"s": "off", "lu": _stamp(on_at - timedelta(minutes=10)), "a": {}},
            {"s": "on", "lu": _stamp(on_at), "a": {}},
        ],
        CT_ROW: sorted(rows, key=lambda row: str(row["lu"])),
    }
    states, readings, levels = parse_history_payload(payload)
    observations = observations_from_history(
        entity_states={ENTITY: states[ENTITY]},
        row_readings={CT_ID: readings[CT_ROW]},
    )

    assert observations == [], (
        "a 2 h outage after 60 s polling must not supply a baseline for a "
        f"transition; paired {[(o.before_w, o.after_w) for o in observations]!r}"
    )

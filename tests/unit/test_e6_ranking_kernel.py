"""RED: the confidence-ranking kernel scored every §8a defect against real code.

Each test below reproduces a measured defect from
``docs/specs/switch-event-correlation/design.md`` §8a on the *landed*
``_rank_matches``.  They are behaviour tests: they pin what the score must
mean, not how it is computed.

The headline requirement is the user's own: **one CT, one device, one single
toggle must place the device.** Everything here serves that.

These tests fail today. They are the contract the kernel work must satisfy.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta

import pytest

from wattmosaic_engine.ingestion.correlation import EntityObservation, SwitchMatch, correlate

ENTITY = "light.fixture"
CT = "ct_a"
T0 = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)
NOW = datetime(2026, 12, 2, 12, 0, 0, tzinfo=UTC)
STEP = timedelta(minutes=10)


def edge(at: datetime, was_on: bool, base_w: float, step_w: float, *, ct: str = CT) -> EntityObservation:
    """One transition on one reader: ON raises by ``step_w``, OFF lowers by it."""
    if was_on:
        before, after = {ct: base_w}, {ct: base_w + step_w}
    else:
        before, after = {ct: base_w + step_w}, {ct: base_w}
    return EntityObservation(entity_id=ENTITY, at=at, was_on=was_on, before_w=before, after_w=after)


def cycle(index: int, base_w: float, step_w: float, *, ct: str = CT) -> list[EntityObservation]:
    """One full ON+OFF cycle starting at ``T0 + index * STEP``."""
    at = T0 + index * STEP
    return [
        edge(at, True, base_w, step_w, ct=ct),
        edge(at + STEP / 2, False, base_w, step_w, ct=ct),
    ]


def matches(observations, noise=None) -> tuple[SwitchMatch, ...]:
    return correlate(observations, now=NOW, row_noise_w=noise or {}).matches


def top(matches: tuple[SwitchMatch, ...], ct: str = CT) -> SwitchMatch | None:
    for match in matches:
        if match.ct_id == ct:
            return match
    return None


# --------------------------------------------------------------------------
# R-1  The per-sample floor measured the sensor, not the load.
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("load_w", "sigma_w"),
    [(25.0, 10.0), (20.0, 10.0), (9.0, 4.0), (9.0, 2.0), (15.0, 5.0)],
)
def test_a_load_below_the_old_2_5_sigma_floor_still_matches(load_w: float, sigma_w: float) -> None:
    """A real load smaller than 2.5σ on a jittery row must still be a match.

    Today ``abs(v) <= 2.5 * sigma`` silently discards it: 25 W on a 10 W row is
    exactly 2.5σ and above the floor, so the sample is dropped and the device is
    never seen.  A modern main row jitters 5-15 W, so this is the whole of
    lighting and standby load.
    """
    match = top(matches([edge(T0, True, 100.0, load_w)], {CT: sigma_w}))

    assert match is not None, (
        f"a clean {load_w} W ON step on a {sigma_w} W row produced no match at all; "
        "the ranking must not threshold a single sample"
    )
    assert match.confidence > 0.0


@pytest.mark.parametrize(("load_w", "sigma_w"), [(25.0, 10.0), (30.0, 10.0), (40.0, 10.0)])
def test_the_measured_wattage_is_not_censored_by_the_floor(load_w: float, sigma_w: float) -> None:
    """``typical_w`` must be the load, not the load plus the samples noise pushed over a floor.

    Today the surviving samples are a censored set -- only the ones noise pushed
    upward clear ``2.5σ`` -- so a 25 W load on a 10 W row is reported as 34 W
    (+36 %).  An overstated wattage is a wrong number, which is worse than a
    weak one.
    """
    match = top(
        matches(
            [edge(T0 + i * STEP, True, 100.0, load_w) for i in range(8)],
            {CT: sigma_w},
        )
    )

    assert match is not None
    assert match.typical_w == pytest.approx(load_w, rel=0.2), (
        f"typical_w={match.typical_w:.1f} W for a {load_w} W load on a {sigma_w} W row"
    )


def test_more_events_raise_confidence_on_a_noisy_row() -> None:
    """Aggregate significance: a small load on a noisy row gets surer as cycles repeat.

    This is the replacement for the per-sample floor: evidence accumulates
    instead of each sample having to clear a threshold on its own.
    """
    confidences = []
    for n_pairs in (1, 3, 8):
        observations = [item for index in range(n_pairs) for item in cycle(index, 100.0, 25.0)]
        match = top(matches(observations, {CT: 10.0}))
        assert match is not None, f"no match with {n_pairs} pair(s)"
        confidences.append(match.confidence)

    one, three, eight = confidences
    assert one <= three <= eight, confidences
    assert eight > one, f"repeating one event must raise confidence, got {confidences}"


# --------------------------------------------------------------------------
# R-2  A retry burst or a flicker outranked one genuine cycle.
# --------------------------------------------------------------------------


def test_one_genuine_cycle_is_not_outranked_by_its_own_retries() -> None:
    """A HAP/Zigbee retry burst is one physical event, not four.

    Today the ranking path has no ``MIN_PAIR_GAP_S`` independence filter, so the
    same ON edge delivered four times in three seconds scores *higher* than the
    one real cycle (0.845 vs 0.834 measured).
    """
    genuine = cycle(0, 100.0, 35.0)
    burst = [
        edge(T0, True, 100.0, 35.0),
        edge(T0 + timedelta(seconds=1), True, 135.0, 0.0),
        edge(T0 + timedelta(seconds=2), True, 135.0, 0.0),
        edge(T0 + timedelta(seconds=3), True, 135.0, 0.0),
        edge(T0 + STEP, False, 100.0, 35.0),
    ]

    real = top(matches(genuine, {CT: 2.0}))
    noisy = top(matches(burst, {CT: 2.0}))

    assert real is not None
    assert noisy is not None
    assert noisy.confidence <= real.confidence + 1e-9, (
        f"a retry burst ({noisy.confidence:.3f}) outranks one genuine cycle "
        f"({real.confidence:.3f}); transitions within MIN_PAIR_GAP_S are one event"
    )


def test_a_flicker_is_not_three_independent_events() -> None:
    """on/off/on within 2 s is one event split by report jitter, not three corroborations.

    Today it scores 0.900 -- higher than a real cycle -- because edges are
    counted, not independent physical pairs.
    """
    flicker = [
        edge(T0, True, 100.0, 35.0),
        edge(T0 + timedelta(seconds=1), False, 100.0, 35.0),
        edge(T0 + timedelta(seconds=2), True, 100.0, 35.0),
    ]
    steady = [*cycle(0, 100.0, 35.0), *cycle(1, 100.0, 35.0)]

    jittery = top(matches(flicker, {CT: 2.0}))
    solid = top(matches(steady, {CT: 2.0}))

    assert solid is not None
    assert jittery is None or jittery.confidence <= solid.confidence, (
        f"a 3 s flicker ({getattr(jittery, 'confidence', 0.0):.3f}) outranks two real cycles "
        f"({solid.confidence:.3f})"
    )


def test_corroboration_counts_pairs_not_edges() -> None:
    """One physical cycle is one corroboration, so it must not saturate the count.

    Today one cycle contributes ``corroboration = 0.632`` as if it were two
    independent measurements.
    """
    single = top(matches(cycle(0, 100.0, 35.0), {CT: 2.0}))
    triple = top(matches([item for i in range(3) for item in cycle(i, 100.0, 35.0)], {CT: 2.0}))

    assert single is not None and triple is not None
    assert single.corroboration < triple.corroboration


# --------------------------------------------------------------------------
# S-1  The response denominator punished a quiet channel for its cadence.
# --------------------------------------------------------------------------


def test_response_rate_counts_only_transitions_that_were_measured() -> None:
    """A row measured on half the transitions and correct every time responded every time.

    Today ``response_rate`` divides by *all* transitions (0.50 here), a 2.4x
    confidence penalty for reporting cadence alone.  A change-only CT is normal
    on a real installation, so this is a live path.
    """
    observations = [
        *cycle(0, 100.0, 35.0),
        # These two transitions: the CT row is absent, so it never saw them.
        EntityObservation(entity_id=ENTITY, at=T0 + 2 * STEP, was_on=True,
                          before_w={"ct_other": 0.0}, after_w={"ct_other": 90.0}),
        EntityObservation(entity_id=ENTITY, at=T0 + 2 * STEP + STEP / 2, was_on=False,
                          before_w={"ct_other": 90.0}, after_w={"ct_other": 0.0}),
    ]

    match = top(matches(observations, {CT: 2.0}))

    assert match is not None
    assert match.response_rate == pytest.approx(1.0), (
        f"response_rate={match.response_rate:.2f}: the row was correct on every "
        "transition it measured, and must not be charged for the ones it never saw"
    )


# --------------------------------------------------------------------------
# S-3  Unknown noise was treated as "very quiet", which is backwards.
# --------------------------------------------------------------------------


def test_an_unknown_noise_row_is_never_trusted_more_than_a_known_noisy_one() -> None:
    """Unknown sigma must be conservative (large), never the 0.5 W floor.

    Today a 20 W-jitter row that never responds scores 0.210 when its noise is
    unknown, and produces no match when the noise is correctly estimated at
    12 W.  Absence of a noise estimate must never be read as absence of noise.
    """
    never_responds = [
        edge(T0, True, 100.0, 20.0),
        edge(T0 + STEP, False, 100.0, -10.0),
    ]

    unknown = top(matches(never_responds, {}))
    known_noisy = top(matches(never_responds, {CT: 12.0}))

    assert unknown is not None
    if known_noisy is not None:
        assert unknown.confidence <= known_noisy.confidence + 1e-9, (
            f"unknown sigma ({unknown.confidence:.3f}) outranks a known-noisy row "
            f"({known_noisy.confidence:.3f})"
        )
    assert unknown.confidence < 0.5, (
        f"a row that never answered a clean direction scored {unknown.confidence:.3f} "
        "with unknown noise"
    )


def test_pure_jitter_with_unknown_noise_stays_below_the_placement_floor() -> None:
    """Random movement of an unknown-noise row must not become a device.

    This is the whole point of S-3: an unestimated row is the *common* case
    (fewer than three successive differences in the window), so the naive
    reading -- sigma = floor = "noiseless" -- would manufacture placements from
    jitter.
    """
    jitter = []
    for index in range(6):
        # Alternating small movements that never agree with the switch direction.
        sign = 1.0 if index % 2 else -1.0
        jitter.append(edge(T0 + index * STEP, True, 100.0, sign * 6.0))

    match = top(matches(jitter, {}))

    assert match is None or match.confidence < 0.5, (
        f"jitter on an unestimated row scored {getattr(match, 'confidence', 0.0):.3f}"
    )


# --------------------------------------------------------------------------
# The headline case, at the kernel level.
# --------------------------------------------------------------------------


def test_one_single_on_event_on_one_reader_is_a_match() -> None:
    """The simplest possible install: one CT, one switch, one ON edge, no OFF.

    A 48 h window legitimately holds only a rising edge, and a user turning a
    light on and leaving it on is the most ordinary event in a house.
    """
    match = top(matches([edge(T0, True, 100.0, 60.0)], {}))

    assert match is not None, "one clean ON event on the only CT produced no match"
    assert match.entity_id == ENTITY
    assert math.isfinite(match.confidence)
    assert match.confidence > 0.0
    assert match.typical_w == pytest.approx(60.0)


def test_a_reader_that_never_moved_is_not_a_match() -> None:
    """No response, no hypothesis: a zero-load device must stay silent."""
    observations = [
        EntityObservation(entity_id=ENTITY, at=T0 + i * STEP, was_on=bool(i % 2),
                          before_w={CT: 100.0}, after_w={CT: 100.0})
        for i in range(4)
    ]

    assert matches(observations, {CT: 1.0}) == ()

"""RED: input hygiene in the confidence-ranking kernel (design §8a S-4, S-5).

The ranking path is fed by a recorder payload and by an estimator, so its inputs
are only as trustworthy as the transports that produced them.  These tests pin
what the kernel does with garbage *before* it can be mistaken for evidence:

* S-4 -- a non-finite noise estimate is rejected loudly, a negative one is read
  as "unknown" (not as a quiet channel), and a non-finite CT reading is treated
  as a missing reading rather than as a number;
* S-5 -- a timezone-naive ``at`` is skipped, not a ``TypeError``.

Every value here is exact; there is no database, no Home Assistant and no clock.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta

import pytest
from wattmosaic_engine.ingestion.correlation import (
    EntityObservation,
    SwitchMatch,
    correlate,
    estimate_row_noise,
)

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


def matches(observations, noise) -> tuple[SwitchMatch, ...]:
    return correlate(observations, now=NOW, row_noise_w=noise).matches


def top(observations, noise) -> SwitchMatch | None:
    for match in matches(observations, noise):
        if match.ct_id == CT:
            return match
    return None


def jitter_row() -> list[EntityObservation]:
    """Six ON transitions whose row drifts up by the same small amount each time.

    At 6 W these are indistinguishable from a noisy row's wander on any single
    sample; only the pooled evidence against the row's own sigma can tell them
    apart, which is exactly the quantity this fixture exercises.
    """
    return [edge(T0 + index * STEP, True, 100.0, 6.0) for index in range(6)]


# --------------------------------------------------------------------------
# S-4  Garbage in is rejected, never absorbed by a ``max()``.
# --------------------------------------------------------------------------


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_non_finite_row_noise_is_rejected(bad: float) -> None:
    """A NaN or infinite sigma is a caller bug: raise, do not score ``nan``.

    Today ``max(nan, 0.5)`` is ``nan``, so every sample comparison is false and
    the row silently scores 0.0 while ``+inf`` silently deletes the row.
    """
    with pytest.raises(ValueError):
        correlate([edge(T0, True, 100.0, 35.0)], now=NOW, row_noise_w={CT: bad})


def test_negative_row_noise_is_unknown_not_a_quiet_channel() -> None:
    """A negative sigma is not a measurement: it scores exactly as *unknown*.

    Today ``max(-5.0, 0.5)`` collapses to the 0.5 W divisor floor, which is the
    same reading a genuinely noiseless channel gets -- the opposite of
    conservative.
    """
    unknown = top(jitter_row(), {})
    negative = top(jitter_row(), {CT: -5.0})
    noiseless = top(jitter_row(), {CT: 0.0})

    assert unknown is not None and negative is not None and noiseless is not None
    assert negative.confidence == pytest.approx(unknown.confidence), (
        "a negative sigma must land on the same score as an absent estimate"
    )
    assert negative.confidence < noiseless.confidence, (
        "a negative sigma must never be read as a noiseless channel: "
        f"negative={negative.confidence:.3f} noiseless={noiseless.confidence:.3f}"
    )


def test_absent_noise_mapping_is_unknown_not_noiseless() -> None:
    """``row_noise_w=None`` is absent data (HB §18), never "0 W of noise"."""
    observation = [edge(T0, True, 100.0, 35.0)]

    absent = top(observation, {})
    none_mapping = top(observation, None)
    noiseless = top(observation, {CT: 0.0})

    assert absent is not None and none_mapping is not None and noiseless is not None
    assert none_mapping.confidence == pytest.approx(absent.confidence)
    assert none_mapping.confidence < noiseless.confidence


def test_a_none_noise_value_does_not_crash_the_report() -> None:
    """``estimate_row_noise`` legitimately returns ``None``; ``correlate`` must accept it.

    Today a ``None`` value reaches ``min_response_sigmas * noise`` in the gate
    path and raises ``TypeError``, so one thin row breaks the whole discovery.
    """
    noise = estimate_row_noise({CT: [(T0, 100.0), (T0 + timedelta(seconds=1), 100.0)]})
    assert noise[CT] is None

    report = correlate([edge(T0, True, 100.0, 35.0)], now=NOW, row_noise_w=noise)

    assert [match.ct_id for match in report.matches] == [CT]
    assert report.matches[0].typical_w == pytest.approx(35.0)


def test_a_non_finite_reading_is_a_missing_reading() -> None:
    """``nan``/``inf`` watts contribute nothing: not a step, not a zero, not a response."""
    nan_observation = EntityObservation(
        entity_id=ENTITY,
        at=T0 + 2 * STEP,
        was_on=True,
        before_w={CT: 100.0},
        after_w={CT: float("nan")},
    )
    inf_observation = EntityObservation(
        entity_id=ENTITY,
        at=T0 + 3 * STEP,
        was_on=True,
        before_w={CT: float("inf")},
        after_w={CT: 135.0},
    )
    observations = [
        edge(T0, True, 100.0, 35.0),
        edge(T0 + STEP, True, 100.0, 35.0),
        nan_observation,
        inf_observation,
    ]

    report = correlate(observations, now=NOW, row_noise_w={CT: 1.0})

    assert report.matches, "the two usable transitions must still be ranked"
    match = report.matches[0]
    assert math.isfinite(match.confidence)
    assert math.isfinite(match.typical_w)
    assert match.typical_w == pytest.approx(35.0)
    assert match.measured_transitions == 2, (
        "a non-finite reading was never taken, so it is not in the denominator"
    )
    assert match.response_rate == pytest.approx(1.0)


def test_a_non_finite_reading_never_manufactures_a_candidate() -> None:
    """Three ``nan`` readings are three missing measurements, not three responses.

    Today the gate path passes a ``nan`` step straight through -- every
    comparison against ``nan`` is false, so the direction test is "satisfied" --
    and emits a candidate whose ``typical_on_w`` and ``specificity_z`` are
    ``nan``.  That is a placement derived from a reading nobody took.
    """
    observations = [
        EntityObservation(
            entity_id=ENTITY,
            at=T0 + index * STEP,
            was_on=True,
            before_w={CT: 100.0},
            after_w={CT: float("nan")},
        )
        for index in range(3)
    ]

    report = correlate(observations, now=NOW, row_noise_w={CT: 1.0})

    assert report.candidates == ()
    for match in report.matches:
        assert math.isfinite(match.confidence)
        assert math.isfinite(match.typical_w)


def test_estimate_row_noise_ignores_non_finite_readings() -> None:
    """A bridge can publish ``nan``; the jitter estimate must stay a number or None."""
    readings = [
        (T0 + timedelta(seconds=30 * index), 100.0 + (10.0 if index % 2 else 0.0))
        for index in range(10)
    ]
    readings[4] = (readings[4][0], float("nan"))
    readings[5] = (readings[5][0], float("inf"))

    noise = estimate_row_noise({CT: readings})

    assert noise[CT] is not None
    assert math.isfinite(noise[CT])
    assert noise[CT] >= 0.0


def test_estimate_row_noise_recovers_the_channel_sigma_not_one_sqrt_two_higher() -> None:
    """The jitter estimate must be in the same units as the load it is divided by.

    ``1.4826 * median(|successive difference|)`` is the normal-consistent scale
    of the *difference* of two samples, whose variance is ``2 * sigma^2``, so it
    reads ``sqrt(2)`` times the channel's actual per-sample sigma.  Measured on a
    2 W Gaussian row it returns 2.8 W, and a clean 9 W single step is then scored
    against a noise floor 41 % larger than the one observed -- enough to push a
    real 4.5 sigma step under the auto-place floor.  The same quantity is divided
    by ``sqrt(2)`` in ``electrical.topology_history``; both estimate one sigma
    for one reader and must agree.
    """
    import random

    rng = random.Random(11)
    readings = [
        (T0 + timedelta(seconds=15 * index), 100.0 + rng.gauss(0.0, 2.0))
        for index in range(400)
    ]

    sigma = estimate_row_noise({CT: readings})[CT]

    assert sigma is not None
    assert 1.7 <= sigma <= 2.3, (
        f"a 2 W Gaussian row estimated {sigma:.2f} W; a difference-based MAD "
        "needs the sqrt(2) factor to describe one sample, not a difference"
    )


# --------------------------------------------------------------------------
# S-5  A naive timestamp is skipped, not a TypeError.
# --------------------------------------------------------------------------


def test_a_naive_transition_is_skipped_not_a_crash() -> None:
    """An unzoned ``at`` cannot be aged against an aware ``now``, so it is skipped.

    Today it raises ``TypeError: can't subtract offset-naive and offset-aware
    datetimes`` and the whole discovery request fails.
    """
    naive = EntityObservation(
        entity_id=ENTITY,
        at=T0.replace(tzinfo=None),
        was_on=True,
        before_w={CT: 100.0},
        after_w={CT: 60.0},
    )

    report = correlate([naive, edge(T0 + STEP, True, 100.0, 35.0)], now=NOW, row_noise_w={CT: 2.0})

    assert report.skipped.get("naive_timestamp") == 1
    assert [match.ct_id for match in report.matches] == [CT]
    assert report.matches[0].typical_w == pytest.approx(35.0), (
        "only the aware transition is evidence"
    )


def test_a_naive_now_is_read_as_utc() -> None:
    """``now`` is a clock reading, not evidence: an unzoned one means UTC."""
    observations = [edge(T0, True, 100.0, 35.0)]

    aware_now = matches(observations, {CT: 2.0})
    naive_now = correlate(observations, now=NOW.replace(tzinfo=None), row_noise_w={CT: 2.0}).matches

    assert [m.confidence for m in naive_now] == [m.confidence for m in aware_now]

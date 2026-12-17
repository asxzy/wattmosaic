"""The bounded per-reader step journal and the cadence-aware matching window.

A CT sample arrives every ~10-15 s, P3 confirms a step only after ``confirm_s``
plus confirm samples, and a monitor may stamp its sample with a skewed clock.
The fixed ``deque(maxlen=64)`` of 4-tuples kept "the last 64 steps" with no time
bound (≈16 minutes at the real cadence) and lost them on restart.  The journal
is bounded by both age and count, carries the quality flags and the skew of the
reading that produced the step, and answers "which steps intersect this
window?" with a measured lag and a monotonic distance rank -- never a
confidence number.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from wattmosaic_engine.contracts import QualityFlag
from wattmosaic_engine.realtime.step_journal import (
    DEFAULT_STEP_JOURNAL_MAX_AGE_S,
    DEFAULT_STEP_JOURNAL_MAX_COUNT,
    LagWindowConfig,
    StepCandidate,
    StepEntry,
    StepJournal,
    cadence_aware_window,
    reading_skew_s,
)
from wattmosaic_engine.synchronization.aligner import (
    CADENCE_SOURCE_DEFAULT,
    CADENCE_SOURCE_OBSERVED,
    ResolvedCadence,
)

T0 = datetime(2026, 12, 16, 9, 0, 0, tzinfo=UTC)


def _entry(
    reader: str = "ct_a",
    at: datetime = T0,
    delta: float = 220.0,
    *,
    evidence: str | None = "evd-1",
    flags: tuple[QualityFlag, ...] = (),
    skew: float = 0.0,
    received: datetime | None = None,
    width_s: float = 5.0,
) -> StepEntry:
    return StepEntry(
        reader_id=reader,
        onset_lo=at,
        onset_hi=at + timedelta(seconds=width_s),
        delta_w=delta,
        sigma_w=2.0,
        evidence_id=evidence,
        quality_flags=flags,
        received_at=received if received is not None else at,
        skew_s=skew,
    )


def _window(at: datetime, *, half_s: float = 40.0, confirm_s: float = 20.0, confirm_samples: int = 2):
    return cadence_aware_window(
        at,
        cadence=ResolvedCadence(15.7, CADENCE_SOURCE_OBSERVED, 5),
        confirm_s=confirm_s,
        confirm_samples=confirm_samples,
        config=LagWindowConfig(floor_s=half_s, cadence_factor=0.0, skew_budget_s=0.0),
    )


# --------------------------------------------------------------------------- #
# Bounds
# --------------------------------------------------------------------------- #


def test_entries_expire_by_max_age() -> None:
    now = [T0]
    journal = StepJournal(max_age_s=150.0, max_count=100, clock=lambda: now[0])
    journal.append(_entry(evidence="evd-old", at=T0, received=T0))
    journal.append(_entry(evidence="evd-mid", at=T0 + timedelta(seconds=100), received=T0 + timedelta(seconds=100)))
    assert [e.evidence_id for e in journal.entries("ct_a")] == ["evd-old", "evd-mid"]

    now[0] = T0 + timedelta(seconds=200)
    journal.append(
        _entry(evidence="evd-new", at=T0 + timedelta(seconds=200), received=T0 + timedelta(seconds=200))
    )
    # 200 s after evd-old and 100 s after evd-mid: only the first is out of age.
    assert [e.evidence_id for e in journal.entries("ct_a")] == ["evd-mid", "evd-new"]
    assert len(journal) == 2


def test_entries_expire_by_max_count_per_reader() -> None:
    journal = StepJournal(max_age_s=3600.0, max_count=3)
    for index in range(6):
        journal.append(
            _entry(
                at=T0 + timedelta(seconds=10 * index),
                received=T0 + timedelta(seconds=10 * index),
                evidence=f"evd-{index}",
            )
        )
    kept = journal.entries("ct_a")
    assert [e.evidence_id for e in kept] == ["evd-3", "evd-4", "evd-5"]
    # Another reader keeps its own budget.
    journal.append(_entry(reader="ct_b", evidence="evd-b"))
    assert [e.evidence_id for e in journal.entries("ct_b")] == ["evd-b"]
    assert len(journal.entries("ct_a")) == 3


def test_default_bounds_are_a_time_bound_not_a_64_entry_deque() -> None:
    assert DEFAULT_STEP_JOURNAL_MAX_AGE_S >= 300.0
    assert DEFAULT_STEP_JOURNAL_MAX_COUNT >= 32


# --------------------------------------------------------------------------- #
# Lookup: intersection, measured lag, monotonic distance rank
# --------------------------------------------------------------------------- #


def test_candidates_intersect_the_query_window_only() -> None:
    journal = StepJournal()
    journal.append(_entry(evidence="evd-near", at=T0))
    journal.append(_entry(evidence="evd-far", at=T0 + timedelta(seconds=600), received=T0))
    found = journal.candidates_for("ct_a", T0 + timedelta(seconds=2), _window(T0 + timedelta(seconds=2)))
    assert [c.entry.evidence_id for c in found] == ["evd-near"]
    # The near step is [T0, T0+5]: a 1 s window at T0+20 does not reach it.
    away = T0 + timedelta(seconds=20)
    tight = _window(away, half_s=1.0, confirm_s=0.0, confirm_samples=0)
    assert journal.candidates_for("ct_a", away, tight) == ()


def test_lag_is_measured_and_rank_is_a_monotonic_distance_not_a_confidence() -> None:
    journal = StepJournal()
    journal.append(_entry(evidence="evd-late", at=T0 + timedelta(seconds=30), received=T0))
    journal.append(_entry(evidence="evd-early", at=T0 - timedelta(seconds=20), received=T0))
    journal.append(_entry(evidence="evd-exact", at=T0, received=T0))

    found = journal.candidates_for("ct_a", T0, _window(T0, half_s=60.0))
    assert [c.entry.evidence_id for c in found] == ["evd-exact", "evd-early", "evd-late"]
    assert [c.rank for c in found] == [0, 1, 2]
    assert [c.lag_s for c in found] == [0.0, -20.0, 30.0]
    assert [c.distance_s for c in found] == [0.0, 20.0, 30.0]
    # A rank is an ordering, not a probability: nothing here is a confidence.
    assert not hasattr(found[0], "confidence")
    assert not hasattr(found[0].entry, "confidence")
    assert isinstance(found[0].rank, int)


def test_quality_flags_travel_with_the_entry() -> None:
    flags = (QualityFlag.CLOCK_SKEW_FUTURE, QualityFlag.STALE_ON_ARRIVAL)
    journal = StepJournal()
    journal.append(_entry(flags=flags))
    (entry,) = journal.entries("ct_a")
    assert entry.quality_flags == flags
    assert entry.quality_flag_values == ("clock_skew_future", "stale_on_arrival")


def test_an_entry_skew_aligns_its_onset_into_the_query_clock() -> None:
    """A step stamped 12 s ahead is matched where it physically happened."""
    journal = StepJournal()
    # Stamped onset [T0, T0+5], but the monitor's clock is 12 s ahead.
    journal.append(_entry(evidence="evd-skewed", at=T0, skew=12.0))
    aligned_at = T0 - timedelta(seconds=10)
    window = _window(aligned_at, half_s=2.0, confirm_s=0.0, confirm_samples=0)
    # Without alignment the stamped interval [T0, T0+5] is outside [-12, -8].
    assert window.to_interval()[1] < T0
    found = journal.candidates_for("ct_a", aligned_at, window)
    assert [c.entry.evidence_id for c in found] == ["evd-skewed"]
    # The measured lag is taken on the aligned onset, not the stamped one.
    assert found[0].lag_s == pytest.approx(-2.0)


def test_legacy_view_keeps_the_old_tuple_shape() -> None:
    journal = StepJournal()
    journal.append(_entry(evidence="evd-1", at=T0, delta=500.0))
    journal.append(_entry(evidence=None, at=T0 + timedelta(seconds=30), delta=-40.0, received=T0))
    view = journal.legacy_view()
    assert set(view) == {"ct_a"}
    evidence_id, lo, hi, delta = view["ct_a"][-1]
    assert (evidence_id, lo, hi, delta) == (None, T0 + timedelta(seconds=30), T0 + timedelta(seconds=35), -40.0)


# --------------------------------------------------------------------------- #
# Cadence-aware window
# --------------------------------------------------------------------------- #


def _observed(seconds: float) -> ResolvedCadence:
    return ResolvedCadence(seconds, CADENCE_SOURCE_OBSERVED, 8)


def test_longer_observed_cadence_widens_the_window() -> None:
    fast = cadence_aware_window(T0, cadence=_observed(10.0), confirm_s=20.0, confirm_samples=2)
    slow = cadence_aware_window(T0, cadence=_observed(45.0), confirm_s=20.0, confirm_samples=2)
    assert slow.pre_s > fast.pre_s
    assert slow.post_s > fast.post_s
    assert slow.cadence_s == pytest.approx(45.0)
    assert slow.cadence_source == CADENCE_SOURCE_OBSERVED


def test_confirm_time_and_confirm_samples_are_included() -> None:
    short = cadence_aware_window(T0, cadence=_observed(15.0), confirm_s=20.0, confirm_samples=2)
    long = cadence_aware_window(T0, cadence=_observed(15.0), confirm_s=90.0, confirm_samples=2)
    assert long.pre_s > short.pre_s
    # Two samples at a slow cadence dominate a short confirm_s.
    sampled = cadence_aware_window(T0, cadence=_observed(60.0), confirm_s=5.0, confirm_samples=2)
    assert sampled.pre_s > cadence_aware_window(
        T0, cadence=_observed(60.0), confirm_s=5.0, confirm_samples=0
    ).pre_s


def test_response_delay_extends_only_the_late_side() -> None:
    plain = cadence_aware_window(T0, cadence=_observed(15.0), confirm_s=20.0, confirm_samples=2)
    delayed = cadence_aware_window(
        T0, cadence=_observed(15.0), confirm_s=20.0, confirm_samples=2, response_delay_s=60.0
    )
    assert delayed.pre_s == pytest.approx(plain.pre_s)
    assert delayed.post_s == pytest.approx(plain.post_s + 60.0)
    assert delayed.response_delay_s == pytest.approx(60.0)


def test_skew_widens_and_aligns_the_window() -> None:
    plain = cadence_aware_window(T0, cadence=_observed(15.0), confirm_s=20.0, confirm_samples=2)
    skewed = cadence_aware_window(
        T0, cadence=_observed(15.0), confirm_s=20.0, confirm_samples=2, skew_s=20.0
    )
    assert skewed.pre_s == pytest.approx(plain.pre_s + 20.0)
    assert skewed.post_s == pytest.approx(plain.post_s + 20.0)
    # Alignment: the window's centre moves with the skew.
    assert skewed.centre == T0 + timedelta(seconds=20)
    assert skewed.to_interval() != plain.to_interval()
    # A backward skew moves the other way and still widens.
    behind = cadence_aware_window(
        T0, cadence=_observed(15.0), confirm_s=20.0, confirm_samples=2, skew_s=-20.0
    )
    assert behind.centre == T0 - timedelta(seconds=20)
    assert behind.pre_s == pytest.approx(plain.pre_s + 20.0)


def test_default_cadence_fallback_before_any_cadence_is_observed() -> None:
    config = LagWindowConfig(default_cadence_s=15.7)
    from_none = cadence_aware_window(T0, cadence=None, confirm_s=20.0, config=config)
    from_default = cadence_aware_window(
        T0,
        cadence=ResolvedCadence(15.7, CADENCE_SOURCE_DEFAULT, 0),
        confirm_s=20.0,
        config=config,
    )
    assert from_none.cadence_s == pytest.approx(15.7)
    assert from_none.cadence_source == CADENCE_SOURCE_DEFAULT
    assert (from_none.pre_s, from_none.post_s) == (from_default.pre_s, from_default.post_s)


def test_the_window_is_clamped_to_a_configured_maximum() -> None:
    config = LagWindowConfig(max_half_window_s=120.0)
    window = cadence_aware_window(
        T0, cadence=_observed(120.0), confirm_s=600.0, confirm_samples=4, config=config
    )
    assert window.pre_s <= 120.0
    assert window.post_s <= 120.0


@pytest.mark.parametrize(
    "kwargs",
    [
        {"floor_s": -1.0},
        {"cadence_factor": -0.5},
        {"skew_budget_s": float("nan")},
        {"max_half_window_s": 0.0},
        {"default_cadence_s": 0.0},
        {"response_delay_s": -3.0},
        {"floor_s": 400.0, "max_half_window_s": 100.0},
    ],
)
def test_window_config_rejects_nonsense(kwargs: dict[str, float]) -> None:
    with pytest.raises(ValueError):
        LagWindowConfig(**kwargs)


def test_a_negative_response_delay_override_is_rejected() -> None:
    with pytest.raises(ValueError):
        cadence_aware_window(T0, cadence=_observed(15.0), response_delay_s=-1.0)


# --------------------------------------------------------------------------- #
# Skew from quality metadata
# --------------------------------------------------------------------------- #


def test_reading_skew_is_zero_for_a_healthy_reading() -> None:
    assert reading_skew_s(observed_at=T0, received_at=T0 + timedelta(seconds=0.4)) == 0.0


def test_reading_skew_uses_the_quality_flags() -> None:
    ahead = reading_skew_s(
        observed_at=T0 + timedelta(seconds=40),
        received_at=T0,
        flags=(QualityFlag.CLOCK_SKEW_FUTURE,),
    )
    assert ahead == pytest.approx(40.0)
    late = reading_skew_s(
        observed_at=T0 - timedelta(seconds=120),
        received_at=T0,
        flags=(QualityFlag.OUT_OF_ORDER,),
    )
    assert late == pytest.approx(-120.0)


def test_a_large_unflagged_gap_is_still_a_skew_budget_breach() -> None:
    # No flag, but a 45 s offset is far outside the transport-latency budget.
    assert reading_skew_s(
        observed_at=T0 + timedelta(seconds=45), received_at=T0, flags=(), budget_s=5.0
    ) == pytest.approx(45.0)


def test_a_late_backfill_is_delivery_latency_not_clock_skew() -> None:
    """An unflagged reading delivered late was still stamped at its true time.

    A backfill's receipt is *later* than its observation; that is transport
    latency, not a monitor whose clock runs behind.  Aligning it forward would
    move the step onto an unrelated later event.
    """
    assert (
        reading_skew_s(
            observed_at=T0,
            received_at=T0 + timedelta(seconds=130),
            flags=(),
            budget_s=5.0,
        )
        == 0.0
    )


def test_step_candidate_exposes_no_confidence_field() -> None:
    fields = set(StepCandidate.__dataclass_fields__)
    assert "confidence" not in fields
    assert fields == {"entry", "lag_s", "distance_s", "rank"}


# --------------------------------------------------------------------------- #
# Reading the journal must never mutate the mapping it iterates
# --------------------------------------------------------------------------- #


def test_a_lookup_after_every_ring_expired_does_not_raise() -> None:
    """``by_evidence_id`` walks every reader; an expired ring must not crash it.

    ``entries`` pruned a reader's ring and deleted the reader from the mapping
    while ``by_evidence_id``/``find_entry``/``legacy_view`` were iterating it,
    so the first lookup after any reader's ring emptied raised
    ``RuntimeError: dictionary changed size during iteration``.  The runtime
    calls it on every P3 step, so this was a live crash path.
    """
    now = [T0]
    journal = StepJournal(max_age_s=60.0, max_count=16, clock=lambda: now[0])
    journal.append(_entry(reader="ct_a", evidence="evd-a", at=T0, received=T0))
    journal.append(_entry(reader="ct_b", evidence="evd-b", at=T0, received=T0))

    # Both rings are now past the age bound; nothing is retained.
    now[0] = T0 + timedelta(seconds=600)
    assert journal.by_evidence_id("evd-a") is None
    assert journal.legacy_view() == {}
    assert journal.readers() == ()


def test_a_reader_that_went_quiet_does_not_break_another_readers_lookup() -> None:
    """One expired reader must not abort the scan for a still-live one."""
    now = [T0]
    journal = StepJournal(max_age_s=60.0, max_count=16, clock=lambda: now[0])
    journal.append(_entry(reader="ct_quiet", evidence="evd-quiet", at=T0, received=T0))
    now[0] = T0 + timedelta(seconds=120)
    journal.append(_entry(reader="ct_live", evidence="evd-live", at=now[0], received=now[0]))

    found = journal.by_evidence_id("evd-live")
    assert found is not None and found.evidence_id == "evd-live"
    assert journal.by_evidence_id("evd-quiet") is None
    assert "ct_live" in journal.legacy_view()


def test_reading_the_journal_is_not_a_mutation() -> None:
    """``entries`` is a read: it must not drop the reader from the mapping."""
    now = [T0]
    journal = StepJournal(max_age_s=60.0, max_count=16, clock=lambda: now[0])
    journal.append(_entry(reader="ct_a", evidence="evd-a", at=T0, received=T0))
    assert journal.entries("ct_a")
    assert journal.readers() == ("ct_a",)

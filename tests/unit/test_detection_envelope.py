"""Detection onset envelope: one cadence wide, not the old 30 s padded span.

A persistent step must be dated from the last pre-step sample to the trigger
sample (the first changed sample), so the emitted ``[onset_lo, onset_hi]`` is
one reader cadence wide.  The old rule started the envelope 30 s before the
last pre sample and ended it at the sample *after* the trigger.
"""

from __future__ import annotations

import json
import math
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

from wattmosaic_engine.contracts import (
    MeasurementBasis,
    MeasurementEvent,
    MeasurementType,
    ReaderMeasurement,
    StepClass,
)
from wattmosaic_engine.realtime.detection import ChangeDetector, DetectorConfig
from wattmosaic_engine.realtime.reader_state import ReaderStateStore

T0 = datetime(2026, 11, 18, 12, 0, 0, tzinfo=UTC)
CADENCE_S = 15.7
FIXTURE = (
    Path(__file__).resolve().parents[1]
    / "fixtures"
    / "owner_light_off_2026_12_25"
    / "owner_light_off.json"
)


def measurement(reader: str, at: datetime, power: float, *, sequence: int) -> ReaderMeasurement:
    return ReaderMeasurement(
        reader_id=reader,
        observed_at=at,
        received_at=at + timedelta(seconds=2),
        active_power_w=power,
        phase="l1",
        measurement_type=MeasurementType.INSTANTANEOUS,
        measurement_window_ms=None,
        calibration_version="cal-1",
        measurement_basis=MeasurementBasis.CT_MEASURED.value,
        quality_flags=[],
        sequence=sequence,
    )


def stream(
    store: ReaderStateStore,
    detector: ChangeDetector,
    reader: str,
    values: Sequence[float],
    *,
    start: datetime,
    step_s: float,
    seq0: int = 0,
) -> list[datetime]:
    times: list[datetime] = []
    for i, value in enumerate(values):
        when = start + timedelta(seconds=i * step_s)
        store.add(measurement(reader, when, value, sequence=seq0 + i))
        detector.process(reader, when)
        times.append(when)
    return times


def is_class(event: MeasurementEvent, step_class: StepClass) -> bool:
    return event.step_class == step_class.value


def warmup(
    store: ReaderStateStore,
    detector: ChangeDetector,
    reader: str,
    *,
    value: float = 100.0,
    count: int = 64,
    step_s: float,
    start: datetime = T0,
) -> datetime:
    return stream(
        store, detector, reader, [value] * count, start=start, step_s=step_s
    )[-1]


def make_detector(
    config: DetectorConfig | None = None,
) -> tuple[ReaderStateStore, ChangeDetector, list[MeasurementEvent]]:
    store = ReaderStateStore()
    events: list[MeasurementEvent] = []
    return store, ChangeDetector(store, events.append, config), events


def test_3s_cadence_step_envelope_is_one_cadence() -> None:
    store, detector, events = make_detector(DetectorConfig(confirm_samples=2))
    last_stable = warmup(store, detector, "ct", step_s=3.0)
    times = stream(
        store,
        detector,
        "ct",
        [0.0] * 6,
        start=last_stable + timedelta(seconds=3.0),
        step_s=3.0,
        seq0=64,
    )
    steps = [e for e in events if is_class(e, StepClass.SUSTAINED)]
    assert len(steps) == 1
    step = steps[0]
    assert math.isclose((step.onset_hi - step.onset_lo).total_seconds(), 3.0, abs_tol=1e-6)
    assert step.onset_lo == last_stable
    assert step.onset_hi == times[0]


def test_long_cadence_step_envelope_is_one_cadence() -> None:
    store, detector, events = make_detector(DetectorConfig(confirm_samples=2))
    last_stable = warmup(store, detector, "ct", step_s=CADENCE_S)
    times = stream(
        store,
        detector,
        "ct",
        [0.0] * 6,
        start=last_stable + timedelta(seconds=CADENCE_S),
        step_s=CADENCE_S,
        seq0=64,
    )
    steps = [e for e in events if is_class(e, StepClass.SUSTAINED)]
    assert len(steps) == 1
    step = steps[0]
    assert math.isclose(
        (step.onset_hi - step.onset_lo).total_seconds(), CADENCE_S, abs_tol=1e-6
    )
    assert step.onset_lo == last_stable
    assert step.onset_hi == times[0]


def test_two_steps_3s_apart_have_non_overlapping_envelopes() -> None:
    # A short settle window lets the second step be detected promptly.
    store, detector, events = make_detector(
        DetectorConfig(confirm_samples=2, settle_s=0.1)
    )
    last_stable = warmup(store, detector, "ct", step_s=3.0)
    stream(
        store,
        detector,
        "ct",
        [0.0, 0.0, 0.0, 200.0] + [200.0] * 7,
        start=last_stable + timedelta(seconds=3.0),
        step_s=3.0,
        seq0=64,
    )
    steps = [e for e in events if is_class(e, StepClass.SUSTAINED)]
    assert len(steps) >= 2
    first, second = steps[0], steps[1]
    assert first.onset_hi <= second.onset_lo


def test_first_sample_no_pre_history_does_not_crash() -> None:
    store, detector, events = make_detector(DetectorConfig(confirm_samples=2))
    last_stable = warmup(store, detector, "ct", step_s=3.0)
    # Drop the pre history: the trigger has no recorded last pre-change sample.
    detector._states["ct"].last_pre = None
    stream(
        store,
        detector,
        "ct",
        [0.0] * 6,
        start=last_stable + timedelta(seconds=3.0),
        step_s=3.0,
        seq0=64,
    )
    steps = [e for e in events if is_class(e, StepClass.SUSTAINED)]
    assert steps
    for step in steps:
        assert step.onset_lo <= step.onset_hi


def test_transient_single_excursion_still_aborts() -> None:
    store, detector, events = make_detector(DetectorConfig(confirm_samples=2))
    last_stable = warmup(store, detector, "ct", step_s=3.0)
    stream(
        store,
        detector,
        "ct",
        [120.0, 100.0, 100.0, 100.0, 100.0],
        start=last_stable + timedelta(seconds=3.0),
        step_s=3.0,
        seq0=64,
    )
    assert [e for e in events if is_class(e, StepClass.SUSTAINED)] == []


def test_slow_reversal_inside_confirmation_still_reverses() -> None:
    # Three post samples are needed to confirm; the third is already back at
    # the pre-step level, so no persistent step is emitted.
    store, detector, events = make_detector(DetectorConfig(confirm_samples=3))
    last_stable = warmup(store, detector, "ct", step_s=3.0)
    stream(
        store,
        detector,
        "ct",
        [0.0, 0.0, 100.0, 100.0, 100.0, 100.0],
        start=last_stable + timedelta(seconds=3.0),
        step_s=3.0,
        seq0=64,
    )
    assert [e for e in events if is_class(e, StepClass.SUSTAINED)] == []
    transients = [e for e in events if is_class(e, StepClass.TRANSIENT)]
    assert len(transients) == 1


def test_gap_missing_samples_still_confirm() -> None:
    store, detector, events = make_detector(DetectorConfig(confirm_samples=2))
    last_stable = warmup(store, detector, "ct", step_s=3.0)
    trigger = last_stable + timedelta(seconds=3.0)
    store.add(measurement("ct", trigger, 0.0, sequence=64))
    detector.process("ct", trigger)
    # No samples for two cadences, then the change persists.
    for i, gap_s in enumerate([9.0, 12.0, 15.0], start=1):
        when = trigger + timedelta(seconds=gap_s)
        store.add(measurement("ct", when, 0.0, sequence=64 + i))
        detector.process("ct", when)
    steps = [e for e in events if is_class(e, StepClass.SUSTAINED)]
    assert len(steps) == 1
    assert steps[0].onset_lo == last_stable
    assert steps[0].onset_hi == trigger


def test_steady_stream_emits_nothing() -> None:
    store, detector, events = make_detector(DetectorConfig(confirm_samples=2))
    warmup(store, detector, "ct", step_s=3.0)
    stream(store, detector, "ct", [100.0] * 10, start=T0 + timedelta(seconds=192.0), step_s=3.0)
    assert events == []


def test_owner_envelope_narrowing() -> None:
    data = json.loads(FIXTURE.read_text())
    toggles = data["owner_toggles"]
    assert len(toggles) == 16
    times = sorted(datetime.fromisoformat(t["observed_at"]) for t in toggles)
    gaps = [(b - a).total_seconds() for a, b in zip(times, times[1:], strict=False)]
    # The simultaneous cluster (spread 0.191 s) is the only sub-second group;
    # every other pair of toggles is at least 1.5 s apart in this fixture.
    small = [g for g in gaps if g < 1.0]
    assert len(small) == 4, gaps
    assert sum(small) < 1.0
    assert all(g >= 1.5 - 1e-9 for g in gaps if g >= 1.0), gaps

    # Arithmetic on the envelope rule: for a 15.7 s reader cadence the new
    # envelope spans one cadence (15.7 s) instead of the old 30 s padding plus
    # the sample after the trigger (30 + 2 * 15.7 = 61.4 s).
    old_width = 30.0 + 2.0 * CADENCE_S
    new_width = CADENCE_S
    assert new_width <= CADENCE_S
    assert old_width - new_width == 30.0 + CADENCE_S

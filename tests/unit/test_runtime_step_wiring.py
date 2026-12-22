"""P6 wiring: the runtime's own journal and cadence-aware matcher.

P5's grouping engine can match an HA change to the reader step it caused only
when it is handed a :class:`~wattmosaic_engine.realtime.step_journal.StepJournal`
(a bounded, per-reader record of P3's steps, with the reading's quality flags
and clock skew) and a
:class:`~wattmosaic_engine.realtime.step_matching.StepMatcher` (the window and
the claims).  Both are constructed from the *effective* configuration: the
window terms from ``EngineConfig``, P3's confirmation terms from the live
detector, and the reader's own observed cadence -- never a hard-coded 5 s
overlap.

These tests pin the wiring itself, not the matching rules (those live in
``test_step_matching.py`` and ``test_step_journal.py``):

* a journal and a matcher exist by default, and the matcher is the one P5 holds;
* every window term comes from the effective config and the live detector;
* ``lag_matching_enabled=False`` leaves P5 on its legacy temporal rule;
* a P3 step is recorded with its evidence id, quality flags, skew and
  ``received_at``, and the legacy ``_t5_steps`` view still answers;
* a late reading routes its step through the late-data path, and a step with
  no closed group to revise still reaches grouping (never dropped);
* the deterministic harness wires the same journal/matcher and keeps P5's
  ready/revised callbacks.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from wattmosaic_engine.config.settings import EngineConfig
from wattmosaic_engine.contracts import (
    MeasurementBasis,
    MeasurementEvent,
    MeasurementType,
    QualityFlag,
    ReaderMeasurement,
    StepClass,
)
from wattmosaic_engine.main import EngineCore
from wattmosaic_engine.storage.database import Database
from wattmosaic_engine.synchronization.aligner import CADENCE_SOURCE_DEFAULT

T0 = datetime(2026, 12, 16, 9, 0, 0, tzinfo=UTC)
READER = "branch_ckt"


def _reading(
    reader: str,
    at: datetime,
    watts: float,
    seq: int,
    *,
    received: datetime | None = None,
    flags: tuple[QualityFlag, ...] = (),
) -> ReaderMeasurement:
    return ReaderMeasurement(
        reader_id=reader,
        observed_at=at,
        received_at=received or at,
        active_power_w=watts,
        sequence=seq,
        phase="unknown",
        measurement_type=MeasurementType.INSTANTANEOUS,
        calibration_version="discovery",
        measurement_basis=MeasurementBasis.CT_MEASURED,
        quality_flags=flags,
    )


def _core(
    tmp_path: Path,
    now: list[datetime],
    config: EngineConfig | None = None,
) -> EngineCore:
    db = Database(tmp_path / "wiring.db")
    core = EngineCore(
        config or EngineConfig(database_path=str(tmp_path / "wiring.db"), ha_token="x"),
        db,
        clock=lambda: now[0],
    )
    core._wire_v3_services()  # noqa: SLF001 - the production start path
    return core


def _step(at: datetime, delta_w: float = 500.0, *, event_id: str = "mev-wire") -> MeasurementEvent:
    return MeasurementEvent(
        event_id=event_id,
        reader_id=READER,
        delta_w=delta_w,
        sigma_w=2.0,
        z_score=9.0,
        step_class=StepClass.SUSTAINED,
        onset_lo=at - timedelta(seconds=18),
        onset_hi=at,
        pre_level_w=40.0,
        post_level_w=40.0 + delta_w,
        quality_score=0.9,
        detected_at=at + timedelta(seconds=20),
    )


# --------------------------------------------------------------------------- #
# Construction: journal + matcher from the effective config
# --------------------------------------------------------------------------- #


def test_the_runtime_wires_a_journal_and_the_matcher_p5_holds(tmp_path: Path) -> None:
    core = _core(tmp_path, [T0])

    assert core.step_journal is not None
    matcher = core.grouping_engine.step_matcher
    assert matcher is not None, "P5 must be handed the cadence-aware matcher"
    # One journal, not two: the matcher looks up the steps the runtime records.
    assert matcher.journal is core.step_journal
    assert core.step_matcher is matcher


def test_every_window_term_comes_from_the_effective_config(tmp_path: Path) -> None:
    config = EngineConfig(
        database_path=str(tmp_path / "wiring.db"),
        ha_token="x",
        lag_window_floor_s=7.0,
        lag_window_cadence_factor=2.0,
        lag_window_skew_budget_s=4.0,
        lag_window_max_s=300.0,
        response_delay_s=30.0,
        default_sample_interval_s=12.0,
    )
    core = _core(tmp_path, [T0], config)
    matcher = core.grouping_engine.step_matcher
    assert matcher is not None

    assert matcher.config.floor_s == pytest.approx(7.0)
    assert matcher.config.cadence_factor == pytest.approx(2.0)
    assert matcher.config.skew_budget_s == pytest.approx(4.0)
    assert matcher.config.max_half_window_s == pytest.approx(300.0)
    assert matcher.config.default_cadence_s == pytest.approx(12.0)
    assert matcher.response_delay_s == pytest.approx(30.0)
    # P3's confirmation terms are the live detector's, not a second copy.
    detector = core.change_detector.config
    assert matcher.confirm_s == pytest.approx(detector.confirm_s)
    assert matcher.confirm_samples == detector.confirm_samples

    window = matcher.window_for(READER, T0)
    assert window.cadence_source == CADENCE_SOURCE_DEFAULT
    assert window.cadence_s == pytest.approx(12.0)
    expected = (
        7.0
        + 2.0 * 12.0
        + detector.confirm_s
        + detector.confirm_samples * 12.0
        + 4.0
    )
    assert window.pre_s == pytest.approx(expected)
    # A declared response delay extends only the late side.
    assert window.post_s == pytest.approx(expected + 30.0)


def test_the_journal_bounds_are_the_configured_ones(tmp_path: Path) -> None:
    config = EngineConfig(
        database_path=str(tmp_path / "wiring.db"),
        ha_token="x",
        step_journal_max_age_s=120.0,
        step_journal_max_count=8,
    )
    core = _core(tmp_path, [T0], config)

    assert core.step_journal.max_age_s == pytest.approx(120.0)
    assert core.step_journal.max_count == 8


def test_lag_matching_can_be_turned_off(tmp_path: Path) -> None:
    config = EngineConfig(
        database_path=str(tmp_path / "wiring.db"),
        ha_token="x",
        lag_matching_enabled=False,
    )
    core = _core(tmp_path, [T0], config)

    assert core.grouping_engine.step_matcher is None
    # The journal still records (T5's step anchor reads it); only the
    # cadence-aware matching rule is off.
    assert core.step_journal is not None


# --------------------------------------------------------------------------- #
# Intake: a P3 step reaches the journal with its reading's metadata
# --------------------------------------------------------------------------- #


def test_a_detected_step_is_journaled_with_its_reading_metadata(tmp_path: Path) -> None:
    now = [T0]
    core = _core(tmp_path, now)
    at = T0 + timedelta(seconds=100)
    # The monitor's clock is 12 s ahead of the engine's: it stamped a future
    # instant and flagged it.  The journal keeps both the stamp and the skew.
    core.reader_state.add(
        _reading(
            READER,
            at,
            540.0,
            5,
            received=at - timedelta(seconds=12),
            flags=(QualityFlag.CLOCK_SKEW_FUTURE,),
        )
    )
    event = _step(at)

    core._on_reading_event(event)  # noqa: SLF001 - the P3 callback

    (entry,) = core.step_journal.entries(READER)
    assert entry.event is event
    assert entry.delta_w == pytest.approx(500.0)
    assert entry.quality_flags == (QualityFlag.CLOCK_SKEW_FUTURE,)
    assert entry.skew_s == pytest.approx(12.0)
    assert entry.received_at == at - timedelta(seconds=12)
    assert entry.evidence_id is not None
    # Alignment is a shift, not a rewrite: the recorded bounds are untouched.
    aligned_lo, aligned_hi = entry.aligned_onset()
    assert aligned_lo == entry.onset_lo - timedelta(seconds=12)
    assert aligned_hi == entry.onset_hi - timedelta(seconds=12)


def test_the_legacy_step_view_still_answers_for_t5(tmp_path: Path) -> None:
    now = [T0]
    core = _core(tmp_path, now)
    at = T0 + timedelta(seconds=100)
    core.reader_state.add(_reading(READER, at, 540.0, 5))
    event = _step(at)

    core._on_reading_event(event)  # noqa: SLF001

    steps = core._t5_steps[READER]  # noqa: SLF001 - the pre-journal surface
    evidence_id, lo, hi, delta = steps[-1]
    assert (lo, hi) == (event.onset_lo, event.onset_hi)
    assert delta == pytest.approx(500.0)
    # Both views name the same P4 evidence row.
    assert evidence_id == core.step_journal.entries(READER)[-1].evidence_id


def test_member_step_resolves_an_evidence_id_from_the_journal(tmp_path: Path) -> None:
    """T5's step anchor reads the journal, not only the 64-entry deque."""
    core = _core(tmp_path, [T0])
    at = T0 + timedelta(seconds=100)
    core.step_journal.record(
        reader_id=READER,
        onset_lo=at,
        onset_hi=at + timedelta(seconds=5),
        delta_w=500.0,
        evidence_id="evd-journal",
        received_at=at,
    )
    group = SimpleNamespace(opened_at=at)
    delta = SimpleNamespace(
        reader_id=READER,
        delta_w=500.0,
        evidence_ref=SimpleNamespace(id="evd-journal"),
    )

    assert core._member_step(group, delta) == (at, at + timedelta(seconds=5))  # noqa: SLF001


def test_member_step_falls_back_to_the_nearest_same_sign_journal_step(
    tmp_path: Path,
) -> None:
    """A revised evidence id is not in the journal; the step still resolves."""
    core = _core(tmp_path, [T0])
    at = T0 + timedelta(seconds=100)
    core.step_journal.record(
        reader_id=READER,
        onset_lo=at,
        onset_hi=at + timedelta(seconds=5),
        delta_w=500.0,
        evidence_id="evd-original",
        received_at=at,
    )
    group = SimpleNamespace(opened_at=at + timedelta(seconds=10))
    delta = SimpleNamespace(
        reader_id=READER,
        delta_w=500.0,
        evidence_ref=SimpleNamespace(id="evd-revised"),
    )

    assert core._member_step(group, delta) == (at, at + timedelta(seconds=5))  # noqa: SLF001

    # An opposite-sign step is never the anchor for this delta.
    opposite = SimpleNamespace(
        reader_id=READER,
        delta_w=-500.0,
        evidence_ref=SimpleNamespace(id="evd-revised"),
    )
    assert core._member_step(group, opposite) is None  # noqa: SLF001


# --------------------------------------------------------------------------- #
# Late data: the late path is used, and a step is never dropped
# --------------------------------------------------------------------------- #


def test_a_late_reading_routes_its_step_to_the_late_data_path(tmp_path: Path) -> None:
    core = _core(tmp_path, [T0])
    engine = core.grouping_engine
    calls: list[tuple[str, str]] = []
    revised = SimpleNamespace(group_id="grp-closed", revision=2)

    def _late(step: MeasurementEvent, *, now: datetime, evidence_id: str | None = None) -> Any:
        calls.append(("late", step.event_id))
        return revised

    def _ordinary(step: MeasurementEvent, *, now: datetime, evidence_id: str | None = None) -> Any:
        calls.append(("ordinary", step.event_id))
        return None

    engine.on_late_reader_step = _late  # type: ignore[method-assign]
    engine.on_reader_step = _ordinary  # type: ignore[method-assign]

    at = T0 + timedelta(seconds=100)
    core.reader_state.add(_reading(READER, at, 540.0, 5))
    core._step_reading_late = True  # noqa: SLF001 - what ``on_reading`` sets
    core._on_reading_event(_step(at))  # noqa: SLF001

    assert calls == [("late", "mev-wire")], "a late step must use the revision path"


def test_a_late_step_with_no_closed_group_still_reaches_grouping(tmp_path: Path) -> None:
    """``on_late_reader_step`` returns ``None`` when nothing may be revised."""
    core = _core(tmp_path, [T0])
    engine = core.grouping_engine
    calls: list[str] = []

    engine.on_late_reader_step = (  # type: ignore[method-assign]
        lambda step, *, now, evidence_id=None: calls.append("late")
    )
    engine.on_reader_step = (  # type: ignore[method-assign]
        lambda step, *, now, evidence_id=None: calls.append("ordinary")
    )

    at = T0 + timedelta(seconds=100)
    core.reader_state.add(_reading(READER, at, 540.0, 5))
    core._step_reading_late = True  # noqa: SLF001
    core._on_reading_event(_step(at))  # noqa: SLF001

    assert calls == ["late", "ordinary"], "a late step must never be dropped"


def test_an_ordinary_reading_never_uses_the_late_data_path(tmp_path: Path) -> None:
    core = _core(tmp_path, [T0])
    engine = core.grouping_engine
    calls: list[str] = []

    engine.on_late_reader_step = (  # type: ignore[method-assign]
        lambda step, *, now, evidence_id=None: calls.append("late")
    )
    engine.on_reader_step = (  # type: ignore[method-assign]
        lambda step, *, now, evidence_id=None: calls.append("ordinary")
    )

    at = T0 + timedelta(seconds=100)
    core.reader_state.add(_reading(READER, at, 540.0, 5))
    core._step_reading_late = False  # noqa: SLF001
    core._on_reading_event(_step(at))  # noqa: SLF001

    assert calls == ["ordinary"]


def test_on_reading_marks_a_backfilled_reading_as_late(tmp_path: Path) -> None:
    """The real fast loop decides lateness; the P3 callback only reads it."""
    import asyncio

    core = _core(tmp_path, [T0])
    seen: list[bool] = []
    original = core.change_detector.process

    def _process(reader: str, at: datetime) -> None:
        seen.append(bool(core._step_reading_late))  # noqa: SLF001
        original(reader, at)

    core.change_detector.process = _process  # type: ignore[method-assign]

    asyncio.run(core.on_reading(_reading(READER, T0 + timedelta(seconds=100), 40.0, 1)))
    # Behind the newest sample the reader already delivered.
    asyncio.run(core.on_reading(_reading(READER, T0 + timedelta(seconds=60), 41.0, 2)))

    assert seen == [False, True]
    # The flag never leaks out of the detector call.
    assert core._step_reading_late is False  # noqa: SLF001
    assert core._step_reading is None  # noqa: SLF001


# --------------------------------------------------------------------------- #
# The deterministic harness wires the same thing
# --------------------------------------------------------------------------- #


def test_the_harness_wires_the_journal_and_keeps_the_group_callbacks() -> None:
    from wattmosaic_engine.realtime import EngineHarness

    harness = EngineHarness.start([], start_time=T0)
    try:
        core = harness.core
        matcher = core.grouping_engine.step_matcher
        assert matcher is not None
        assert matcher.journal is core.step_journal
        # P5's ready/revised callbacks still reach the runtime's event loop.
        assert core.grouping_engine.on_ready == core.on_group_ready
        assert core.grouping_engine.on_revised == core.on_group_ready
        assert core.grouping_engine.on_ha_group == core.on_ha_group
    finally:
        harness.close()


def test_the_harness_honours_a_configure_override_of_the_lag_settings() -> None:
    from wattmosaic_engine.realtime import EngineHarness

    def configure(core: Any) -> None:
        core.config.lag_matching_enabled = False
        core.config.step_journal_max_count = 4

    harness = EngineHarness.start([], start_time=T0, configure=configure)
    try:
        core = harness.core
        assert core.grouping_engine.step_matcher is None
        assert core.step_journal.max_count == 4
    finally:
        harness.close()


# --------------------------------------------------------------------------- #
# End to end through the runtime: skew is alignment, not just a penalty
# --------------------------------------------------------------------------- #


def test_a_skewed_step_is_matched_where_it_happened(tmp_path: Path) -> None:
    """``QualityFlag.CLOCK_SKEW_FUTURE`` moves the match; it is not a penalty."""
    import asyncio

    core = _core(tmp_path, [T0])
    true_at = T0 + timedelta(seconds=200)
    stamped = true_at + timedelta(seconds=30)
    core.reader_state.add(
        _reading(
            READER,
            stamped,
            540.0,
            5,
            received=true_at,
            flags=(QualityFlag.CLOCK_SKEW_FUTURE,),
        )
    )
    step = MeasurementEvent(
        event_id="mev-skewed",
        reader_id=READER,
        delta_w=500.0,
        sigma_w=2.0,
        z_score=9.0,
        step_class=StepClass.SUSTAINED,
        onset_lo=stamped - timedelta(seconds=5),
        onset_hi=stamped,
        pre_level_w=40.0,
        post_level_w=540.0,
        quality_score=0.9,
        detected_at=stamped + timedelta(seconds=20),
    )
    core._on_reading_event(step)  # noqa: SLF001

    (entry,) = core.step_journal.entries(READER)
    assert entry.skew_s == pytest.approx(30.0)

    # The HA change happened at ``true_at``, 30 s before the monitor's stamp.
    from wattmosaic_engine.contracts import HAEvent

    event = HAEvent.make(
        entity_id="switch.heater",
        observed_at=true_at,
        received_at=true_at,
        from_state="off",
        to_state="on",
        linked=True,
    )
    asyncio.run(core.on_ha_event(event))

    (group,) = core.grouping_engine.groups()
    assert [d.reader_id for d in group.reader_deltas] == [READER]
    assert group.reader_deltas[0].delta_w == pytest.approx(500.0)

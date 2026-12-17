"""Bounded per-reader step journal and the cadence-aware matching window (P5).

A reader sample arrives every ~10-15 s, P3 confirms a step only after
``confirm_s`` plus ``confirm_samples`` samples, a monitor may stamp that sample
with a skewed clock, and a declared device may respond ``response_delay_s``
after its control change.  Matching an HA change to the reader step it caused
therefore needs a window derived from *that reader's observed cadence*, not a
fixed constant.

Two pieces live here, both pure (no database, no wall clock):

* :class:`StepJournal` -- the recent P3 steps per reader, bounded by **both** a
  maximum age and a maximum count, carrying the quality flags and skew of the
  reading that produced the step.  Its lookup returns every step that
  intersects a query window with a measured lag and a **monotonic distance
  rank**.  The rank is an ordering, not a probability: nothing here is a
  confidence, and no consumer may present it as one (ADR-0007, DEC-24).
* :func:`cadence_aware_window` -- the ±N s window around a query instant, with
  ``N`` derived from the observed cadence plus P3's confirm time.  A declared
  response delay extends only the *late* (post-event) side, and timestamp skew
  both widens the window and shifts its centre onto the reader's clock.
"""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from ..contracts import MeasurementEvent, QualityFlag
from ..electrical.window import DEFAULT_CADENCE_S, clamp_cadence
from ..synchronization.aligner import CADENCE_SOURCE_DEFAULT, ResolvedCadence

__all__ = [
    "DEFAULT_STEP_JOURNAL_MAX_AGE_S",
    "DEFAULT_STEP_JOURNAL_MAX_COUNT",
    "DEFAULT_SKEW_BUDGET_S",
    "LagWindow",
    "LagWindowConfig",
    "StepCandidate",
    "StepEntry",
    "StepJournal",
    "cadence_aware_window",
    "reading_skew_s",
]

#: How long a P3 step stays matchable.  A step is confirmed ``confirm_s`` plus
#: a couple of samples after its onset and a group can stay open for
#: ``GroupConfig.max_span_s``; 15 minutes covers a slow reader (45 s cadence,
#: several confirm samples, a late step) with room to spare, while the previous
#: ``deque(maxlen=64)`` covered ~16 minutes *only* at the real cadence and hours
#: on a slow one.  Age is the bound; the count is a second, independent one.
DEFAULT_STEP_JOURNAL_MAX_AGE_S = 900.0

#: Hard cap on retained steps per reader.  At the real ~16 s cadence 15 minutes
#: holds ~56 steps, so this leaves headroom for a burst without unbounded
#: growth on a fast channel (a 1 s reader would otherwise hold 900).
DEFAULT_STEP_JOURNAL_MAX_COUNT = 256

#: Transport latency (queueing, HA round trip) that is *not* clock skew.  An
#: offset larger than this, even without a quality flag, is treated as skew.
DEFAULT_SKEW_BUDGET_S = 5.0

_NON_ALIGNING_FLAGS = frozenset(
    {
        QualityFlag.CLOCK_SKEW_FUTURE.value,
        QualityFlag.OUT_OF_ORDER.value,
    }
)


def _aware(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _finite(value: float, name: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} must be finite")
    return number


def _non_negative(value: float, name: str) -> float:
    number = _finite(value, name)
    if number < 0.0:
        raise ValueError(f"{name} must not be negative")
    return number


def _positive(value: float, name: str) -> float:
    number = _finite(value, name)
    if number <= 0.0:
        raise ValueError(f"{name} must be positive")
    return number


def _flag_value(flag: QualityFlag | str) -> str:
    return str(getattr(flag, "value", flag))


def reading_skew_s(
    *,
    observed_at: datetime,
    received_at: datetime,
    flags: Iterable[QualityFlag | str] = (),
    budget_s: float = DEFAULT_SKEW_BUDGET_S,
) -> float:
    """The monitor's clock offset implied by one reading, in seconds.

    Positive means the reading's own clock is *ahead* of the engine's (it
    stamped a future instant).  The offset is reported when the reading carries
    a skew/out-of-order quality flag, or when it is ahead by more than
    ``budget_s`` -- the transport latency a healthy sample legitimately has.

    An *unflagged* reading stamped earlier than it arrived is ordinary delivery
    latency (or a backfill), not a monitor whose clock runs behind: shifting it
    forward by the delivery delay would move a step onto a later unrelated
    event.  Only a flag distinguishes a backward clock offset.  Otherwise the
    skew is ``0.0``: the sample is aligned, not penalised.
    """
    offset = (_aware(observed_at) - _aware(received_at)).total_seconds()
    flagged = any(_flag_value(flag) in _NON_ALIGNING_FLAGS for flag in flags)
    if flagged:
        return offset
    budget = _non_negative(budget_s, "budget_s")
    return offset if offset > budget else 0.0


@dataclass(frozen=True, slots=True)
class StepEntry:
    """One P3 step as the journal retains it.

    ``onset_lo``/``onset_hi`` are the detector's own bounds (the timestamp
    uncertainty of the step); ``skew_s`` is the monitor clock offset of the
    reading that produced it, so a consumer can align the interval onto the
    engine's clock without losing the recorded values.
    """

    reader_id: str
    onset_lo: datetime
    onset_hi: datetime
    delta_w: float | None
    sigma_w: float | None = None
    evidence_id: str | None = None
    event_id: str | None = None
    quality_flags: tuple[QualityFlag, ...] = ()
    received_at: datetime | None = None
    skew_s: float = 0.0
    #: The P3 event that produced this step, when the caller still holds it.
    #: Used to bind a matched journal entry to an existing group's step.
    event: MeasurementEvent | None = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if _aware(self.onset_hi) < _aware(self.onset_lo):
            raise ValueError("onset_hi must not precede onset_lo")
        _finite(self.skew_s, "skew_s")

    @property
    def quality_flag_values(self) -> tuple[str, ...]:
        """The quality flags as their contract values (JSON-safe)."""
        return tuple(_flag_value(flag) for flag in self.quality_flags)

    @property
    def onset(self) -> tuple[datetime, datetime]:
        return _aware(self.onset_lo), _aware(self.onset_hi)

    def aligned_onset(self) -> tuple[datetime, datetime]:
        """The onset interval on the engine's clock (the skew removed)."""
        shift = timedelta(seconds=float(self.skew_s))
        lo, hi = self.onset
        return lo - shift, hi - shift

    def as_legacy_tuple(self) -> tuple[str | None, datetime, datetime, float | None]:
        return self.evidence_id, self.onset_lo, self.onset_hi, self.delta_w


@dataclass(frozen=True, slots=True)
class StepCandidate:
    """One journal entry that intersects a query window.

    ``lag_s`` is the measured offset of the step's onset from the query instant
    (negative = the step started before it).  ``rank`` orders candidates by
    ``distance_s`` ascending and is **not** a confidence: it says "closest in
    time", nothing about probability, and it must never be published as one.
    """

    entry: StepEntry
    lag_s: float
    distance_s: float
    rank: int


@dataclass(frozen=True, slots=True)
class LagWindowConfig:
    """Tunables of the cadence-aware matching window.

    ``floor_s`` is the minimum half-window (a reader with no observed cadence
    still needs a usable window).  ``cadence_factor`` scales the reader's
    cadence, ``skew_budget_s`` adds a fixed allowance for timestamp skew that is
    not measurable, and ``max_half_window_s`` bounds the result so a pathological
    cadence or confirm time cannot produce a minutes-long window.
    """

    floor_s: float = 5.0
    cadence_factor: float = 1.0
    skew_budget_s: float = 0.0
    max_half_window_s: float = 900.0
    default_cadence_s: float = DEFAULT_CADENCE_S
    response_delay_s: float = 0.0

    def __post_init__(self) -> None:
        floor = _non_negative(self.floor_s, "floor_s")
        object.__setattr__(self, "floor_s", floor)
        object.__setattr__(
            self, "cadence_factor", _non_negative(self.cadence_factor, "cadence_factor")
        )
        object.__setattr__(
            self, "skew_budget_s", _non_negative(self.skew_budget_s, "skew_budget_s")
        )
        maximum = _positive(self.max_half_window_s, "max_half_window_s")
        object.__setattr__(self, "max_half_window_s", maximum)
        object.__setattr__(
            self, "default_cadence_s", _positive(self.default_cadence_s, "default_cadence_s")
        )
        object.__setattr__(
            self,
            "response_delay_s",
            _non_negative(self.response_delay_s, "response_delay_s"),
        )
        if floor > maximum:
            raise ValueError("floor_s must not exceed max_half_window_s")


@dataclass(frozen=True, slots=True)
class LagWindow:
    """A query window on the engine's clock, plus the terms that produced it."""

    at: datetime
    pre_s: float
    post_s: float
    cadence_s: float
    cadence_source: str
    confirm_s: float
    confirm_samples: int
    skew_s: float = 0.0
    response_delay_s: float = 0.0
    centre_at: datetime | None = None

    @property
    def centre(self) -> datetime:
        return self.centre_at if self.centre_at is not None else _aware(self.at)

    def to_interval(self) -> tuple[datetime, datetime]:
        return (
            self.centre - timedelta(seconds=self.pre_s),
            self.centre + timedelta(seconds=self.post_s),
        )

    def contains(self, lo: datetime, hi: datetime) -> bool:
        """Whether the closed interval ``[lo, hi]`` intersects this window."""
        start, end = self.to_interval()
        return _aware(lo) <= end and _aware(hi) >= start


def cadence_aware_window(
    at: datetime,
    *,
    cadence: ResolvedCadence | None,
    confirm_s: float = 20.0,
    confirm_samples: int = 2,
    response_delay_s: float | None = None,
    skew_s: float = 0.0,
    config: LagWindowConfig | None = None,
) -> LagWindow:
    """The ±N s matching window around ``at`` for one reader.

    ``N`` is ``floor_s + cadence_factor x cadence + confirm_s +
    confirm_samples x cadence + skew_budget_s``, i.e. the reader needs at least
    one cadence to *report* the change and P3 needs ``confirm_s`` plus
    ``confirm_samples`` further samples to *confirm* it.  A declared
    ``response_delay_s`` extends only the post-event side (the load reacts after
    the control change), and a measured ``skew_s`` widens both sides and moves
    the window's centre onto the reader's clock.

    ``cadence=None`` (nothing observed yet) falls back to the configured
    default and is labelled ``configured_default`` -- never presented as a
    measurement.
    """
    cfg = config or LagWindowConfig()
    resolved = cadence or ResolvedCadence(
        seconds=cfg.default_cadence_s, source=CADENCE_SOURCE_DEFAULT, intervals=0
    )
    cadence_seconds = clamp_cadence(float(resolved.seconds))
    confirm = _non_negative(confirm_s, "confirm_s")
    samples = int(confirm_samples)
    if samples < 0:
        raise ValueError("confirm_samples must not be negative")
    delay = cfg.response_delay_s if response_delay_s is None else _non_negative(
        response_delay_s, "response_delay_s"
    )
    skew = _finite(skew_s, "skew_s")

    base = (
        cfg.floor_s
        + cfg.cadence_factor * cadence_seconds
        + confirm
        + samples * cadence_seconds
        + cfg.skew_budget_s
        + abs(skew)
    )
    pre = min(base, cfg.max_half_window_s)
    post = min(base + delay, cfg.max_half_window_s)
    return LagWindow(
        at=_aware(at),
        pre_s=pre,
        post_s=post,
        cadence_s=cadence_seconds,
        cadence_source=str(resolved.source),
        confirm_s=confirm,
        confirm_samples=samples,
        skew_s=skew,
        response_delay_s=delay,
        centre_at=_aware(at) + timedelta(seconds=skew),
    )


@dataclass(slots=True)
class _ReaderSteps:
    """One reader's ring of steps plus its age/count bounds."""

    entries: deque[StepEntry] = field(default_factory=deque)


class StepJournal:
    """Bounded, per-reader journal of recent P3 steps.

    ``append`` is O(1) (a deque append plus a bounded pop from the left); a
    lookup is a scan of the reader's retained ring, which is bounded by
    ``max_count`` and therefore constant for a given configuration.  "Now" is
    the injected clock when one is supplied, else the newest ``received_at`` the
    journal holds -- both deterministic, never the wall clock.
    """

    def __init__(
        self,
        *,
        max_age_s: float = DEFAULT_STEP_JOURNAL_MAX_AGE_S,
        max_count: int = DEFAULT_STEP_JOURNAL_MAX_COUNT,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.max_age_s = _positive(max_age_s, "max_age_s")
        count = int(max_count)
        if count < 1:
            raise ValueError("max_count must be >= 1")
        self.max_count = count
        self._clock = clock
        self._readers: dict[str, _ReaderSteps] = {}
        self._latest_received: datetime | None = None

    # -- bounds ------------------------------------------------------------ #
    def _now(self) -> datetime | None:
        if self._clock is not None:
            return _aware(self._clock())
        return self._latest_received

    def _prune(self, ring: _ReaderSteps, now: datetime | None) -> None:
        while len(ring.entries) > self.max_count:
            ring.entries.popleft()
        if now is None:
            return
        horizon = now - timedelta(seconds=self.max_age_s)
        while ring.entries:
            newest = ring.entries[0].received_at
            if newest is None or _aware(newest) >= horizon:
                break
            ring.entries.popleft()

    def prune(self) -> None:
        """Drop every entry outside the age or count bound."""
        now = self._now()
        for reader in list(self._readers):
            ring = self._readers[reader]
            self._prune(ring, now)
            if not ring.entries:
                del self._readers[reader]

    # -- intake ------------------------------------------------------------ #
    def append(self, entry: StepEntry) -> StepEntry:
        """Record one step (O(1)); older entries fall off the bounds."""
        ring = self._readers.get(entry.reader_id)
        if ring is None:
            ring = self._readers[entry.reader_id] = _ReaderSteps()
        ring.entries.append(entry)
        received = entry.received_at
        if received is not None and (
            self._latest_received is None or _aware(received) > self._latest_received
        ):
            self._latest_received = _aware(received)
        self._prune(ring, self._now())
        return entry

    def record(
        self,
        *,
        reader_id: str,
        onset_lo: datetime,
        onset_hi: datetime,
        delta_w: float | None,
        sigma_w: float | None = None,
        evidence_id: str | None = None,
        quality_flags: Iterable[QualityFlag | str] = (),
        received_at: datetime | None = None,
        skew_s: float = 0.0,
        event: MeasurementEvent | None = None,
    ) -> StepEntry:
        """Build and append one entry from P3's fields (the runtime's path).

        ``event`` is accepted for callers that already hold the P3
        :class:`~wattmosaic_engine.contracts.MeasurementEvent`; the detector
        event itself carries no quality metadata, so skew and flags are still
        passed explicitly by the caller that saw the reading.
        """
        event_id = None
        if event is not None:
            event_id = getattr(event, "event_id", None)
            if evidence_id is None and event_id is not None:
                evidence_id = f"evd-{event_id}"
        flags: list[QualityFlag] = []
        for flag in quality_flags:
            try:
                flags.append(flag if isinstance(flag, QualityFlag) else QualityFlag(flag))
            except ValueError:
                continue
        return self.append(
            StepEntry(
                reader_id=reader_id,
                onset_lo=onset_lo,
                onset_hi=onset_hi,
                delta_w=delta_w,
                sigma_w=sigma_w,
                evidence_id=evidence_id,
                event_id=event_id,
                quality_flags=tuple(flags),
                received_at=received_at if received_at is not None else onset_lo,
                skew_s=skew_s,
                event=event,
            )
        )

    # -- reads ------------------------------------------------------------- #
    def readers(self) -> tuple[str, ...]:
        return tuple(reader for reader in tuple(self._readers) if self.entries(reader))

    def entries(self, reader_id: str) -> list[StepEntry]:
        """The retained steps of ``reader_id``, oldest first.

        Reading is never a mutation of the reader mapping: the ring is pruned
        in place, and an empty ring is left for :meth:`prune` to collect.  A
        scan over several readers (``by_evidence_id``, ``find_entry``,
        ``legacy_view``) must not see the mapping shrink under it.
        """
        ring = self._readers.get(reader_id)
        if ring is None:
            return []
        self._prune(ring, self._now())
        return list(ring.entries)

    def by_evidence_id(self, evidence_id: str) -> StepEntry | None:
        """The newest entry citing ``evidence_id`` (evidence ids are unique)."""
        for reader in tuple(self._readers):
            for entry in reversed(self.entries(reader)):
                if entry.evidence_id == evidence_id:
                    return entry
        return None

    def find_entry(
        self,
        *,
        event: MeasurementEvent | None = None,
        evidence_id: str | None = None,
        event_id: str | None = None,
    ) -> StepEntry | None:
        """The entry for one P3 event / evidence id / event id, if retained.

        Matching is by identity first, then by the event's natural key so an
        engine that was handed a copy of the same :class:`MeasurementEvent`
        binds to the journal entry the runtime recorded.
        """
        if evidence_id is not None:
            found = self.by_evidence_id(evidence_id)
            if found is not None:
                return found
        if event is not None:
            for entry in self.entries(event.reader_id):
                if entry.event is event:
                    return entry
            event_id = event_id or event.event_id
        target_event_id = event_id
        for reader in self._readers:
            for entry in self.entries(reader):
                if target_event_id is not None and entry.event_id == target_event_id:
                    return entry
                if (
                    event is not None
                    and entry.event is not None
                    and entry.reader_id == event.reader_id
                    and entry.onset_lo == event.onset_lo
                    and entry.onset_hi == event.onset_hi
                    and entry.delta_w == event.delta_w
                ):
                    return entry
        return None

    def candidates_for(
        self,
        reader_id: str,
        at: datetime,
        window: LagWindow,
    ) -> tuple[StepCandidate, ...]:
        """Every retained step of ``reader_id`` intersecting ``window``.

        The onset interval is first aligned onto the engine's clock by the
        entry's own skew.  Each candidate carries its measured lag and a
        distance rank (closest first); ties keep onset order.  When more than
        one candidate intersects, the caller must treat the assignment as
        ambiguous -- this method never picks the nearest.
        """
        query = _aware(at)
        start, end = window.to_interval()
        found: list[tuple[float, datetime, StepEntry]] = []
        for entry in self.entries(reader_id):
            lo, hi = entry.aligned_onset()
            if lo <= end and hi >= start:
                lag = (lo - query).total_seconds()
                found.append((abs(lag), lo, entry))
        found.sort(key=lambda item: (item[0], item[1]))
        return tuple(
            StepCandidate(
                entry=entry,
                lag_s=(lo - query).total_seconds(),
                distance_s=distance,
                rank=index,
            )
            for index, (distance, lo, entry) in enumerate(found)
        )

    def legacy_view(self) -> dict[str, list[tuple[str | None, datetime, datetime, float | None]]]:
        """The pre-journal ``(evidence_id, lo, hi, delta_w)`` tuples per reader.

        A compatibility read for callers (and tests) written against the old
        ``dict[str, deque[tuple]]``; new code uses :meth:`entries` /
        :meth:`candidates_for`.
        """
        return {
            reader: [entry.as_legacy_tuple() for entry in self.entries(reader)]
            for reader in tuple(self._readers)
            if self.entries(reader)
        }

    def clear(self) -> None:
        self._readers.clear()
        self._latest_received = None

    def __len__(self) -> int:
        self.prune()
        return sum(len(ring.entries) for ring in self._readers.values())

    def __contains__(self, reader_id: object) -> bool:
        return bool(self.entries(str(reader_id)))

"""Running-level learning by regression on runtime state (single-reader homes).

Event learning credits each step to the device whose runtime entity changed.
On a whole-home reader that is fragile: a step is contaminated whenever any
unmetered load (a kettle, a fridge compressor) changes in the same window, and
a cloud-polled meter that reports one averaged value a minute makes that the
common case rather than the exception.

This learner uses every sample instead.  Readings are folded into fixed bins.
Per bin it keeps:

* ``y`` -- the mean of the top-level (incoming) readers, minus the mean of the
  single-subject endpoints nested under them (smart plugs measure their own
  subject, so their load is removed from the unexplained signal), and
* ``x_d`` -- the fraction of the bin each runtime-linked device was ON,
  integrated from its declared runtime entity.

A least-squares fit ``y = base + sum_d w_d * x_d`` over a rolling window gives
each device's running level ``w_d``.  Unmetered loads are uncorrelated with a
device's runtime and average out into ``base`` and the residual.  One robust
pass drops bins whose residual exceeds ``trim_mad`` MADs and refits.

A device is only fitted once it has been seen both ON and OFF for at least
``min_state_bins`` mostly-on / mostly-off bins; its level is published only
when positive.  Devices whose runtime columns correlate above ``max_corr``
always switch together and cannot be told apart, so none of them is fitted.
The learner is pure (no clock, no I/O): the caller feeds readings, state
changes and the current time.
"""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import numpy as np

__all__ = ["LearnedLevel", "RuntimeLevelRegression"]


@dataclass(frozen=True, slots=True)
class LearnedLevel:
    """A device's fitted running level."""

    watts: float
    stderr_w: float | None
    on_bins: int
    bins: int


@dataclass(slots=True)
class _Bin:
    start: datetime
    main: dict[str, list[float]] = field(default_factory=dict)
    measured: dict[str, list[float]] = field(default_factory=dict)


class RuntimeLevelRegression:
    """Rolling regression of whole-home power on device runtime fractions."""

    def __init__(
        self,
        *,
        bin_s: float = 300.0,
        window_bins: int = 14 * 24 * 12,
        min_state_bins: int = 6,
        refit_every_bins: int = 12,
        trim_mad: float = 4.0,
        max_corr: float = 0.95,
    ) -> None:
        if bin_s <= 0 or window_bins < 2 or min_state_bins < 1 or refit_every_bins < 1:
            raise ValueError("invalid runtime regression settings")
        self.bin_s = float(bin_s)
        self.min_state_bins = int(min_state_bins)
        self.refit_every_bins = int(refit_every_bins)
        self.trim_mad = float(trim_mad)
        self.max_corr = float(max_corr)
        self._rows: deque[tuple[float, dict[str, float]]] = deque(maxlen=int(window_bins))
        self._open: _Bin | None = None
        # subject -> transitions not yet folded into a closed bin; ``_state``
        # is the state in force at the start of the open bin.
        self._changes: dict[str, list[tuple[datetime, bool]]] = {}
        self._state: dict[str, bool] = {}
        self._since_fit = 0
        self._levels: dict[str, LearnedLevel] = {}

    # -- inputs ------------------------------------------------------------ #
    def add_reading(self, reader_id: str, at: datetime, watts: float | None, *, measured: bool) -> None:
        """Fold one reading.  ``measured`` marks a nested single-subject endpoint."""
        if watts is None or not math.isfinite(float(watts)):
            return
        self.advance(at)
        if self._open is None:
            self._open = _Bin(start=self._bin_start(at))
        target = self._open.measured if measured else self._open.main
        target.setdefault(str(reader_id), []).append(float(watts))

    def set_state(self, subject_id: str, at: datetime, on: bool) -> None:
        """Record a runtime transition of ``subject_id`` at ``at``."""
        self.advance(at)
        self._changes.setdefault(str(subject_id), []).append((at, bool(on)))

    def advance(self, at: datetime) -> None:
        """Close every bin that ends at or before ``at``."""
        while self._open is not None and at >= self._open.start + timedelta(seconds=self.bin_s):
            self._close(self._open)
            next_start = self._open.start + timedelta(seconds=self.bin_s)
            self._open = _Bin(start=next_start) if at < next_start + timedelta(seconds=self.bin_s) else None
        if self._open is None:
            self._open = _Bin(start=self._bin_start(at))

    # -- outputs ----------------------------------------------------------- #
    def levels(self) -> dict[str, LearnedLevel]:
        return dict(self._levels)

    def level(self, subject_id: str) -> LearnedLevel | None:
        return self._levels.get(str(subject_id))

    @property
    def bins(self) -> int:
        return len(self._rows)

    # -- internals --------------------------------------------------------- #
    def _bin_start(self, at: datetime) -> datetime:
        epoch = at.timestamp()
        return datetime.fromtimestamp(epoch - (epoch % self.bin_s), tz=at.tzinfo)

    def _close(self, b: _Bin) -> None:
        end = b.start + timedelta(seconds=self.bin_s)
        fractions = {subject: self._on_fraction(subject, b.start, end) for subject in self._subjects()}
        if b.main:
            main = sum(sum(v) / len(v) for v in b.main.values())
            measured = sum(sum(v) / len(v) for v in b.measured.values())
            self._rows.append((main - measured, fractions))
            self._since_fit += 1
            if self._since_fit >= self.refit_every_bins:
                self._fit()
                self._since_fit = 0

    def _subjects(self) -> Iterable[str]:
        return set(self._changes) | set(self._state)

    def _on_fraction(self, subject: str, start: datetime, end: datetime) -> float:
        """ON share of ``[start, end)``; consumes transitions before ``end``."""
        state = self._state.get(subject, False)
        changes = self._changes.get(subject, [])
        on_s = 0.0
        cursor = start
        keep: list[tuple[datetime, bool]] = []
        for at, on in sorted(changes):
            if at >= end:
                keep.append((at, on))
                continue
            at = max(at, start)
            if state:
                on_s += (at - cursor).total_seconds()
            cursor, state = at, on
        if state:
            on_s += (end - cursor).total_seconds()
        self._changes[subject] = keep
        self._state[subject] = state
        return max(0.0, min(1.0, on_s / self.bin_s))

    def _fit(self) -> None:
        rows = list(self._rows)
        subjects = sorted({s for _, x in rows for s in x})
        usable = [
            s
            for s in subjects
            if sum(1 for _, x in rows if x.get(s, 0.0) >= 0.5) >= self.min_state_bins
            and sum(1 for _, x in rows if x.get(s, 0.0) < 0.5) >= self.min_state_bins
        ]
        # Devices that always switch together cannot be told apart: a fit
        # would split their sum arbitrarily.  Drop every member of a pair whose
        # runtime columns correlate above ``max_corr``.
        if len(usable) >= 2:
            cols = np.array([[x.get(s, 0.0) for _, x in rows] for s in usable], dtype=float)
            with np.errstate(invalid="ignore", divide="ignore"):
                corr = np.corrcoef(cols)
            coupled: set[str] = set()
            for i in range(len(usable)):
                for j in range(i + 1, len(usable)):
                    if np.isfinite(corr[i, j]) and abs(corr[i, j]) > self.max_corr:
                        coupled.update((usable[i], usable[j]))
            usable = [s for s in usable if s not in coupled]
        if not usable:
            self._levels = {}
            return
        y = np.array([r[0] for r in rows], dtype=float)
        X = np.column_stack([np.ones(len(rows))] + [[x.get(s, 0.0) for _, x in rows] for s in usable])
        keep = np.ones(len(rows), dtype=bool)
        coef = None
        for _ in range(2):
            if keep.sum() <= X.shape[1]:
                break
            coef, *_rest = np.linalg.lstsq(X[keep], y[keep], rcond=None)
            resid = y - X @ coef
            mad = float(np.median(np.abs(resid[keep] - np.median(resid[keep])))) * 1.4826
            if mad <= 0:
                break
            keep = np.abs(resid) <= self.trim_mad * mad
        if coef is None:
            return
        resid = (y - X @ coef)[keep]
        dof = max(1, int(keep.sum()) - X.shape[1])
        sigma2 = float(resid @ resid) / dof
        try:
            cov = sigma2 * np.linalg.inv(X[keep].T @ X[keep])
            se = np.sqrt(np.clip(np.diag(cov), 0.0, None))
        except np.linalg.LinAlgError:
            se = np.full(X.shape[1], np.nan)
        levels: dict[str, LearnedLevel] = {}
        for i, subject in enumerate(usable, start=1):
            watts = float(coef[i])
            if watts <= 0.0 or not math.isfinite(watts):
                continue
            levels[subject] = LearnedLevel(
                watts=watts,
                stderr_w=float(se[i]) if math.isfinite(float(se[i])) else None,
                on_bins=sum(1 for _, x in rows if x.get(subject, 0.0) >= 0.5),
                bins=len(rows),
            )
        self._levels = levels

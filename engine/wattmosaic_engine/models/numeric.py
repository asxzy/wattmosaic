"""Dependency-free numeric helpers for the v3 power models.

Used by the v3 learners (:mod:`wattmosaic_engine.learning.incremental`), the
concrete spec fitters (:mod:`.fixed`, :mod:`.adjustable`) and the declared
device profile (:mod:`.device_profile`).  Nothing here builds a power value from
a raw parameter bag, and ``ON``/``OFF`` never means ``0 W`` (HB §11.5).
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Iterable, Sequence
from typing import Any

from .protocols import normalise_series

# --------------------------------------------------------------------------- #
# Numeric helpers
# --------------------------------------------------------------------------- #

ON_STATES_DEFAULT = frozenset({"on", "open", "running", "active", "heating", "cooling", "true", "1"})
# HB §11.5: OFF, idle and standby are *distinct* levels and none of them means
# 0 W.  Idle/standby are removed from the legacy "off" classification so a
# device that is merely idle is never routed to an OFF/0 W fallback.
OFF_STATES_DEFAULT = frozenset({"off", "closed", "false", "0"})


def finite(value: Any) -> float | None:
    """Return ``float(value)`` only when it is a finite real number."""
    if value is None or isinstance(value, bool):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if out == out and out not in (float("inf"), float("-inf")) else None


def is_legacy_synthetic_zero_delta(observation: Any) -> bool:
    """Whether an observation is a legacy fabricated ``delta = 0.0`` row.

    Before the missing-reader-evidence guard, an untouched subject whose only
    reader delta was missing could publish ``0.0 W`` and become a confirmed
    ``transition="delta"`` observation with ``delta_w=0.0``.  New observations
    built from a complete reader delta carry ``attributes["reader_delta_complete"]``
    (including a genuinely measured ``0.0 W``), so only rows without that
    provenance marker are legacy synthetic zeros.  Fitters and the worker skip
    them (HB §18: a missing delta is never a zero measurement).
    """
    transition = str(getattr(observation, "transition", "") or "").strip().lower()
    if transition != "delta":
        return False
    delta = finite(getattr(observation, "delta_w", None))
    if delta is None or delta != 0.0:
        return False
    attrs = getattr(observation, "attributes", None) or {}
    return not bool(attrs.get("reader_delta_complete"))


def is_usable_transition_prior(stat: Any) -> bool:
    """Whether a transition-delta statistic may act as a consistency prior.

    A prior constrains inference and learning (the gate rejects steps beyond
    its tolerance as ``model_inconsistent``), so it needs both a finite signed
    centre and width and at least two observations: a single observation has
    no observed repeatability and must not become a hard constraint.  The
    legacy synthetic ``delta = 0.0, mad = 0.0`` statistic carries no
    information and stays neutralised for every sample count.  A real learned
    zero-width prior (``mad == 0.0`` with a nonzero mean and enough samples)
    remains usable; the gate's width floor supplies its jitter tolerance.
    """
    if stat is None:
        return False
    centre = finite(getattr(stat, "median_w", None))
    width = finite(getattr(stat, "mad_w", None))
    if centre is None or width is None or width < 0.0:
        return False
    count = getattr(stat, "n", 0)
    if isinstance(count, bool) or not isinstance(count, (int, float)):
        return False
    if not math.isfinite(float(count)) or count < 2:
        return False
    return not (centre == 0.0 and width == 0.0)


def median(values: Iterable[float], default: float | None = None) -> float | None:
    """The sample median, or ``default`` for an empty iterable."""
    data = [float(v) for v in values]
    return statistics.median(data) if data else default


def quantile(
    values: Iterable[float], q: float, default: float | None = None
) -> float | None:
    """A linearly-interpolated quantile of ``values`` (``q`` in ``[0, 1]``)."""
    data = sorted(float(v) for v in values)
    if not data:
        return default
    if len(data) == 1:
        return data[0]
    pos = (len(data) - 1) * min(max(float(q), 0.0), 1.0)
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return data[lo]
    return data[lo] + (data[hi] - data[lo]) * (pos - lo)


def mean(values: Iterable[float], default: float | None = None) -> float | None:
    data = [float(v) for v in values]
    return statistics.fmean(data) if data else default


def stdev(values: Iterable[float], default: float = 0.0) -> float:
    data = [float(v) for v in values]
    return statistics.stdev(data) if len(data) > 1 else default


def robust_sigma(values: Iterable[float], default: float | None = None) -> float | None:
    """1.4826 × MAD — a robust standard-deviation estimate."""
    data = [float(v) for v in values]
    if not data:
        return default
    med = statistics.median(data)
    mad = statistics.median([abs(v - med) for v in data])
    return 1.4826 * mad


def _linear_interp(x: float, curve: Sequence[tuple[float, float]]) -> float | None:
    """Interpolate a monotone ``(x, y)`` curve, clamping outside its range."""
    if not curve:
        return None
    points = sorted((float(a), float(b)) for a, b in curve)
    if len(points) == 1:
        return points[0][1]
    if x <= points[0][0]:
        return points[0][1]
    if x >= points[-1][0]:
        return points[-1][1]
    for (x0, y0), (x1, y1) in zip(points, points[1:], strict=False):
        if x0 <= x <= x1:
            if x1 == x0:
                return y1
            return y0 + (y1 - y0) * (x - x0) / (x1 - x0)
    return None


def enforce_monotonic(curve: Sequence[tuple[float, float]]) -> list[tuple[float, float]]:
    """Pool-adjacent-violators isotonic regression on ``(x, y)`` pairs."""
    blocks: list[tuple[float, float, int]] = [
        (float(x), float(y), 1) for x, y in sorted((float(a), float(b)) for a, b in curve)
    ]
    i = 0
    while i < len(blocks) - 1:
        if blocks[i][1] > blocks[i + 1][1]:
            x0, y0, n0 = blocks[i]
            x1, y1, n1 = blocks[i + 1]
            merged = (x0, (y0 * n0 + y1 * n1) / (n0 + n1), n0 + n1)
            blocks[i : i + 2] = [merged]
            i = max(0, i - 1)
        else:
            i += 1
    return [(x, y) for x, y, _ in blocks]


def error_metrics(actual: Sequence[float], predicted: Sequence[float]) -> dict[str, float]:
    """MAE / RMSE / R² / MAPE / max-error with honest empty-input behaviour."""
    n = min(len(actual), len(predicted))
    if n == 0:
        return {"n": 0.0, "mae": 0.0, "rmse": 0.0, "r2": 0.0, "mape": 0.0, "max_error": 0.0}
    errors = [float(a) - float(p) for a, p in zip(actual[:n], predicted[:n], strict=False)]
    abs_errors = [abs(e) for e in errors]
    mae = statistics.fmean(abs_errors)
    rmse = math.sqrt(statistics.fmean([e * e for e in errors]))
    mean_actual = statistics.fmean(float(a) for a in actual[:n])
    ss_tot = sum((float(a) - mean_actual) ** 2 for a in actual[:n])
    ss_res = sum(e * e for e in errors)
    r2 = 1.0 - ss_res / ss_tot if ss_tot > 0 else 0.0
    nz = [abs(float(a)) for a in actual[:n] if float(a) != 0]
    mape = (
        statistics.fmean([abs(e) / a for e, a in zip(errors, nz, strict=False)]) if len(nz) == n and nz else 0.0
    )
    return {
        "n": float(n),
        "mae": float(mae),
        "rmse": float(rmse),
        "r2": float(r2),
        "mape": float(mape),
        "max_error": float(max(abs_errors)),
    }


__all__ = [
    "ON_STATES_DEFAULT",
    "OFF_STATES_DEFAULT",
    "enforce_monotonic",
    "error_metrics",
    "finite",
    "is_legacy_synthetic_zero_delta",
    "is_usable_transition_prior",
    "mean",
    "median",
    "normalise_series",
    "quantile",
    "robust_sigma",
    "stdev",
]

"""Running-level regression for runtime-linked devices on one whole-home reader."""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta

from wattmosaic_engine.learning.runtime_regression import RuntimeLevelRegression

T0 = datetime(2026, 7, 1, tzinfo=UTC)


def _cycles(first: float, on: float, off: float, hours: float) -> list[tuple[float, float]]:
    out, t = [], first
    while t < hours * 3600:
        out.append((t, t + on))
        t += on + off
    return out


def _run(
    schedules: dict[str, list[tuple[float, float]]],
    watts: dict[str, float],
    hours: float,
    seed: int = 3,
) -> RuntimeLevelRegression:
    rng = random.Random(seed)
    learner = RuntimeLevelRegression(refit_every_bins=1)
    events = sorted(
        [(a, d, True) for d, runs in schedules.items() for a, _ in runs]
        + [(b, d, False) for d, runs in schedules.items() for _, b in runs]
    )
    ei = 0
    t = 0.0
    while t < hours * 3600:
        while ei < len(events) and events[ei][0] <= t:
            at, device, on = events[ei]
            learner.set_state(device, T0 + timedelta(seconds=at), on)
            ei += 1
        load = 1200.0 + rng.choice([0.0, 0.0, 0.0, 900.0, 1500.0]) + rng.gauss(0.0, 20.0)
        load += sum(w for d, w in watts.items() if any(a <= t < b for a, b in schedules[d]))
        load += 100.0  # a plug-metered load inside the whole-home reading
        learner.add_reading("main", T0 + timedelta(seconds=t), load, measured=False)
        learner.add_reading("plug", T0 + timedelta(seconds=t), 100.0, measured=True)
        t += 60.0
    return learner


def test_learns_each_running_level_within_five_percent() -> None:
    schedules = {"east": _cycles(600, 1200, 1500, 12), "west": _cycles(1500, 1700, 900, 12)}
    learner = _run(schedules, {"east": 3600.0, "west": 3700.0}, hours=12)
    east, west = learner.level("east"), learner.level("west")
    assert east is not None and abs(east.watts - 3600.0) < 180.0
    assert west is not None and abs(west.watts - 3700.0) < 185.0


def test_devices_that_always_switch_together_get_no_level() -> None:
    together = _cycles(600, 1200, 1500, 12)
    learner = _run({"a": together, "b": list(together)}, {"a": 500.0, "b": 300.0}, hours=12)
    assert learner.level("a") is None
    assert learner.level("b") is None


def test_no_level_before_device_seen_both_on_and_off() -> None:
    learner = _run({"x": [(0.0, 12 * 3600.0)]}, {"x": 1000.0}, hours=3)
    assert learner.level("x") is None

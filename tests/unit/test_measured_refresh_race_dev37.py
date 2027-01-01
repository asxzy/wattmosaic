"""Dev.37: the item 189 background direct-reading refresh must not race the prelude.

A model-set/mapping/topology promotion used to queue
``_refresh_measured_for_active_triple`` unconditionally.  During the HB §17
harness start, seeding activates the model set before any reading exists; if
the single background worker ran late, it read the harness's shared injected
clock after it had advanced into the prelude, published the held plug reading
from ``wm-background_0`` (setting ``_last_direct_w``), and the main-thread
steady pass then deduped it.  ``EngineHarness`` never recorded a result, so
``test_step1_measurement_state_is_established_without_fabrication`` failed
``walk.prelude_results`` on a loaded CI runner.

A refresh exists only to re-stamp an already-published direct reading, so the
submit is a no-op while nothing has been published, and the job only publishes
readers that are already in ``_last_direct_w``.
"""

from __future__ import annotations

import time
from typing import Any

from wattmosaic_engine.main import EngineCore

from tests.end_to_end import test_hb17_walkthrough as walkthrough
from tests.support.hb17_seed import start_hb17_harness
from tools.simulator import build_hb17


def _empty_direct_core() -> Any:
    """A fresh harness core: seeding activated topology/mapping, no reading."""
    harness = start_hb17_harness(
        {"house": None, "observation": []},
        run=False,
    )
    return harness


def test_submit_measured_refresh_is_noop_without_published_direct_reading() -> None:
    harness = _empty_direct_core()
    core = harness.core
    try:
        core.drain_background()
        executor = core.background_executor
        assert core._last_direct_w == {}
        before = executor.submitted
        core._submit_measured_refresh()
        core.drain_background()
        assert executor.submitted == before
        assert executor.completed == before

        # With a published direct reading, the same call still queues one job.
        core._last_direct_w["ct_plug"] = 3.0
        core._submit_measured_refresh()
        core.drain_background()
        assert executor.submitted == before + 1
        assert executor.completed == before + 1
    finally:
        harness.close()


def test_refresh_job_only_publishes_readers_already_direct_published() -> None:
    from tests.unit.test_direct_measured_plug_item189 import _harness

    harness, observation = _harness(plug_value=3.0)
    core = harness.core
    try:
        harness.run(observation)
        core._steady_solve(harness.now)
        core.drain_background()
        assert "ct_plug" in core._last_direct_w

        # A held direct reader that was never published by the steady loop is
        # not the refresh job's to publish.
        calls = core.infer_steady_calls
        del core._last_direct_w["ct_plug"]
        assert core._refresh_measured_for_active_triple() == 0
        assert "ct_plug" not in core._last_direct_w
        assert core.infer_steady_calls == calls
    finally:
        harness.close()


def test_slow_refresh_job_cannot_steal_the_hb17_prelude_publish(monkeypatch: Any) -> None:
    original = EngineCore._refresh_measured_for_active_triple

    def slow_refresh(self: Any) -> int:
        time.sleep(0.3)
        return original(self)

    monkeypatch.setattr(EngineCore, "_refresh_measured_for_active_triple", slow_refresh)

    house = build_hb17(
        walkthrough.SEED,
        minutes=12,
        variant="co_switched",
        lead_in_minutes=walkthrough.LEAD_IN_MIN,
    )
    observation = house.observation_view()
    harness = walkthrough.EngineHarness.start(
        observation,
        start_time=house.start_time,
        seed=walkthrough.hb17_seed(observation, devices=walkthrough.DEVICES),
        configure=walkthrough._configure(house.start_time),
    )
    try:
        prelude_end = house.step_at(3).at_s
        prelude = [r for r in observation if 0.0 <= float(r["t_s"]) < prelude_end]
        harness.run(prelude)
        prelude_results = list(harness.results)
        assert prelude_results, "the plug reading was never published"
        # dev.67 E1: an exclusive measured reader re-publishes every changed
        # level, so the noisy HB §17 plug publishes per moved sample instead
        # of once per prelude.  The race pin is that the first prelude publish
        # is the steady plug reading itself, never a background refresh.
        result = prelude_results[0]
        assert getattr(result, "event_group_id", None) is None
        assert [e.subject_id for e in result.device_estimates] == ["tv"]
        tv = result.device_estimates[0]
        assert str(tv.status) == "measured"
        assert tv.point_w is not None and tv.point_w > 0.0
        assert harness.core._last_direct_w.get("ct_plug") is not None
        snapshot = harness.snapshot
        assert snapshot is not None, "the steady result reached the snapshot"
    finally:
        harness.close()

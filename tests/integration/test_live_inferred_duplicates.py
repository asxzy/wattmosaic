"""E6 §4/§6: the inferred SAME_CONDUCTOR detector is wired into the live runtime.

E6a only called :func:`detect_inferred_duplicates` from the legacy
``infer_topology`` path, which no live caller uses.  The runtime now runs it at
aligned rebuilds, adds the edge to the T5 ledger with declared_by=inference,
and treats an inferred STRUCTURAL alias like a declared one for suppression.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import numpy as np
from wattmosaic_engine.config.settings import EngineConfig
from wattmosaic_engine.contracts import RelationType, TopologyEdgeState
from wattmosaic_engine.main import EngineCore
from wattmosaic_engine.storage.database import Database

T0 = datetime(2026, 11, 21, tzinfo=UTC)


def _core(now: list[datetime] | None = None) -> EngineCore:
    db = Database(":memory:")
    clock_now = now if now is not None else [T0]
    core = EngineCore(
        EngineConfig(database_path=":memory:", ha_token="x", api_token="x", learning_enabled=False),
        db,
        clock=lambda: clock_now[0],
    )
    core._wire_v3_services()  # noqa: SLF001
    return core


def test_inferred_duplicate_is_added_to_the_live_ledger() -> None:
    now = [T0 + timedelta(days=7)]
    core = _core(now)
    try:
        rng = np.random.default_rng(11)
        n = 2000
        base = 300.0 + 100.0 * np.sin(np.arange(n) / 30.0) + rng.normal(0, 2, n)
        copy = 0.95 * base + 100.0
        from wattmosaic_engine.electrical.sync_evidence import SampleStampRing

        stamps = [T0 + timedelta(seconds=120 * i) for i in range(n)]
        for index, (reader, values) in enumerate((("main", base), ("copy", copy))):
            ring = SampleStampRing(capacity=n + 1)
            core._sample_stamps[reader] = ring  # noqa: SLF001
            offset = timedelta(seconds=index * 37)  # different monitors, not co-sampled
            for stamp, value in zip(stamps, values, strict=True):
                at = stamp + offset
                core._t5_record(reader, at, float(value))  # noqa: SLF001
                ring.record(at.timestamp(), float(value))
        # Force an aligned rebuild and cache the detector output.
        aligned = core._t5_aligned_series()  # noqa: SLF001
        assert aligned is not None
        core._maybe_cache_inferred_duplicates(aligned)  # noqa: SLF001
        cached = core._t5_inferred_duplicates  # noqa: SLF001
        assert len(cached) == 1
        edge = cached[0]
        assert edge.relation == RelationType.SAME_CONDUCTOR
        assert edge.declared_by == "inference"
        assert edge.lifecycle == TopologyEdgeState.CANDIDATE

        view = core._merge_inferred_duplicate_edges(core.topology_inference)  # noqa: SLF001
        live = next(e for e in view.edges if e.relation == RelationType.SAME_CONDUCTOR)
        assert live.edge_id == edge.edge_id
    finally:
        if core.background_executor is not None:
            core.background_executor.shutdown(wait=False)
        core.db.close()


def test_live_detector_uses_the_whole_30s_grid_not_a_short_stamp_ring() -> None:
    """The live aligned series is a 30 s grid over days; sample rings are short.

    Regression: ``_maybe_cache_inferred_duplicates`` converted each aligned
    row to a plain list, losing the grid metadata, and passed the bounded
    ``SampleStampRing`` stamps as per-reader timestamps.  The detector then
    paired the first (oldest) aligned values with the last (newest) stamps and
    saw only the ring's few recent buckets instead of the full day of
    2-minute means, so a real affine copy across >24 h was never inferred.
    """
    from wattmosaic_engine.electrical.sync_evidence import SampleStampRing

    now = [T0 + timedelta(days=7)]
    core = _core(now)
    try:
        rng = np.random.default_rng(11)
        n = 2000
        base = 300.0 + 100.0 * np.sin(np.arange(n) / 30.0) + rng.normal(0, 2, n)
        copy = 0.95 * base + 100.0
        stamps = [T0 + timedelta(seconds=120 * i) for i in range(n)]
        for index, (reader, values) in enumerate((("main", base), ("copy", copy))):
            ring = SampleStampRing(capacity=64)
            core._sample_stamps[reader] = ring  # noqa: SLF001
            offset = timedelta(seconds=index * 37)  # different monitors, not co-sampled
            for stamp, value in zip(stamps, values, strict=True):
                at = stamp + offset
                core._t5_record(reader, at, float(value))  # noqa: SLF001
                ring.record(at.timestamp(), float(value))
        aligned = core._t5_aligned_series()  # noqa: SLF001
        assert aligned is not None
        assert len(next(iter(aligned.values()))) > 64
        core._maybe_cache_inferred_duplicates(aligned)  # noqa: SLF001
        cached = core._t5_inferred_duplicates  # noqa: SLF001
        assert len(cached) == 1
        assert cached[0].relation == RelationType.SAME_CONDUCTOR
        assert {cached[0].source_endpoint_id, cached[0].target_endpoint_id} == {"main", "copy"}
    finally:
        if core.background_executor is not None:
            core.background_executor.shutdown(wait=False)
        core.db.close()


def test_live_detector_excludes_cosampled_balanced_pair() -> None:
    """E6 §4/§6: co-sampled readers are the legs of a balanced 240 V pair.

    Regression: ``_maybe_cache_inferred_duplicates`` passed ``timestamps=None``
    to keep the aligned grid, which made ``inferred_duplicate_analysis`` skip
    its ``if ts and co_sampled(...)`` check.  Two co-sampled legs whose series
    are an affine copy were therefore emitted as a duplicate.
    """
    from wattmosaic_engine.electrical.sync_evidence import SampleStampRing

    now = [T0 + timedelta(days=7)]
    core = _core(now)
    try:
        rng = np.random.default_rng(11)
        n = 2000
        leg_a = 300.0 + 100.0 * np.sin(np.arange(n) / 30.0) + rng.normal(0, 2, n)
        leg_b = leg_a + 0.5
        stamps = [T0 + timedelta(seconds=120 * i) for i in range(n)]
        for reader, values in (("leg_a", leg_a), ("leg_b", leg_b)):
            ring = SampleStampRing(capacity=n + 1)
            core._sample_stamps[reader] = ring  # noqa: SLF001
            for stamp, value in zip(stamps, values, strict=True):
                # One monitor publishes both legs in the same batch.
                core._t5_record(reader, stamp, float(value))  # noqa: SLF001
                ring.record(stamp.timestamp(), float(value))
        aligned = core._t5_aligned_series()  # noqa: SLF001
        assert aligned is not None
        core._maybe_cache_inferred_duplicates(aligned)  # noqa: SLF001
        assert core._t5_inferred_duplicates == ()  # noqa: SLF001
        assert core._t5_inferred_duplicate_details == {}  # noqa: SLF001
    finally:
        if core.background_executor is not None:
            core.background_executor.shutdown(wait=False)
        core.db.close()


def test_inferred_structural_alias_is_suppressed_like_a_declared_one() -> None:
    from wattmosaic_engine.contracts import EdgeEvidence, TopologyEdgeV3

    core = _core()
    try:
        inferred = TopologyEdgeV3(
            edge_id="te-inf-same::canonical_r::alias_r",
            relation=RelationType.SAME_CONDUCTOR,
            source_endpoint_id="canonical_r",
            target_endpoint_id="alias_r",
            lifecycle=TopologyEdgeState.STRUCTURAL,
            declared_by="inference",
            evidence=EdgeEvidence(),
            valid_from=T0,
            pinned=False,
        )
        from dataclasses import replace as _replace

        view = _replace(core.topology_inference, edges=(inferred,))
        pairs, aliases = core._inferred_alias_constraints(view)  # noqa: SLF001
        assert frozenset(("canonical_r", "alias_r")) in pairs
        assert aliases == {"alias_r": "canonical_r"}
    finally:
        if core.background_executor is not None:
            core.background_executor.shutdown(wait=False)
        core.db.close()


async def test_live_fold_persists_the_inferred_same_conductor_edge(tmp_path: object) -> None:
    """E6 §4: the edge merged into the live ledger must also reach the store.

    Regression: ``_fold_group_ledger`` took its "already existed" id set after
    the inferred-duplicate merge appended the fresh edge, so the new edge was
    never written and vanished on the next restart.
    """

    from wattmosaic_engine.contracts import (
        EventGroup,
        EventGroupStatus,
        ReaderDelta,
        VersionTriple,
    )
    from wattmosaic_engine.electrical.sync_evidence import SampleStampRing

    path = tmp_path / "live_dups.db"  # type: ignore[operator]
    now = [T0 + timedelta(days=7)]
    db = Database(path)
    core = EngineCore(
        EngineConfig(database_path=str(path), ha_token="x", api_token="x", learning_enabled=False),
        db,
        clock=lambda: now[0],
    )
    try:
        core._wire_v3_services()  # noqa: SLF001
        rng = np.random.default_rng(11)
        n = 2000
        base = 300.0 + 100.0 * np.sin(np.arange(n) / 30.0) + rng.normal(0, 2, n)
        copy = 0.95 * base + 100.0
        stamps = [T0 + timedelta(seconds=120 * i) for i in range(n)]
        for index, (reader, values) in enumerate((("main", base), ("copy", copy))):
            ring = SampleStampRing(capacity=n + 1)
            core._sample_stamps[reader] = ring  # noqa: SLF001
            offset = timedelta(seconds=index * 37)
            for stamp, value in zip(stamps, values, strict=True):
                at = stamp + offset
                core._t5_record(reader, at, float(value))  # noqa: SLF001
                ring.record(at.timestamp(), float(value))
        now[0] = T0 + timedelta(days=7)
        group = EventGroup(
            group_id="grp-dups",
            revision=1,
            status=EventGroupStatus.CONFIRMED,
            opened_at=stamps[-1],
            closed_at=stamps[-1] + timedelta(seconds=30),
            reader_deltas=[
                ReaderDelta(
                    reader_id="copy",
                    delta_w=50.0,
                    sigma_w=1.0,
                    completeness="complete",
                )
            ],
            versions=VersionTriple(
                topology_version_id="topo-0", mapping_version_id="map-0", model_set_id="mset-0"
            ),
        )
        changed = core._fold_group_ledger(group)  # noqa: SLF001
        assert changed >= 1
        stored = {
            row["edge_id"]: row for row in db.repos.topology_v3.edges()
        }
        matching = [
            row
            for row in stored.values()
            if str(row.get("relation")) == "same_conductor"
        ]
        assert len(matching) == 1
        assert matching[0]["declared_by"] == "inference"
        assert matching[0]["source_endpoint_id"] == "copy"
        assert matching[0]["target_endpoint_id"] == "main"
    finally:
        if core.background_executor is not None:
            core.background_executor.shutdown(wait=False)
        core.db.close()



def test_detector_failure_does_not_start_the_hourly_window(monkeypatch: Any) -> None:
    from wattmosaic_engine.electrical import topology_inference as ti

    core = _core([T0])
    try:
        calls = {"n": 0}
        real = ti.inferred_duplicate_analysis

        def flaky(series, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("boom")
            return real({"main": [1.0] * 10, "copy": [1.0] * 10}, **kwargs)

        monkeypatch.setattr(ti, "inferred_duplicate_analysis", flaky)
        aligned = {"main": [1.0] * 10, "copy": [1.0] * 10}
        core._maybe_cache_inferred_duplicates(aligned)  # noqa: SLF001
        assert calls["n"] == 1
        core._maybe_cache_inferred_duplicates(aligned)  # noqa: SLF001
        assert calls["n"] == 2
    finally:
        if core.background_executor is not None:
            core.background_executor.shutdown(wait=False)
        core.db.close()


def test_rejected_inferred_duplicate_is_not_reemitted_by_the_merge() -> None:
    from wattmosaic_engine.contracts import EdgeEvidence, TopologyEdgeV3

    core = _core()
    try:
        edge = TopologyEdgeV3(
            edge_id="te-inf-same::copy::main",
            relation=RelationType.SAME_CONDUCTOR,
            source_endpoint_id="copy",
            target_endpoint_id="main",
            lifecycle=TopologyEdgeState.REJECTED,
            declared_by="inference",
            evidence=EdgeEvidence(),
            valid_from=T0,
            valid_until=T0 + timedelta(hours=1),
            pinned=False,
        )
        core.db.repos.topology_v3.upsert_edge(edge)
        cached = edge.model_copy(
            update={"lifecycle": TopologyEdgeState.CANDIDATE, "valid_until": None}
        )
        core._t5_inferred_duplicates = (cached,)  # noqa: SLF001
        merged = core._merge_inferred_duplicate_edges(core.topology_inference)  # noqa: SLF001
        assert not any(
            str(getattr(e.relation, "value", e.relation)) == "same_conductor"
            for e in merged.edges
        )
    finally:
        if core.background_executor is not None:
            core.background_executor.shutdown(wait=False)
        core.db.close()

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


def _seed_duplicate_copies(core: Any, n: int = 2000) -> list[datetime]:
    from wattmosaic_engine.electrical.sync_evidence import SampleStampRing

    rng = np.random.default_rng(11)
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
    return stamps


def _fold_once(core: Any, stamps: list[datetime], *, group_id: str, at: datetime) -> int:
    from wattmosaic_engine.contracts import (
        EventGroup,
        EventGroupStatus,
        ReaderDelta,
        VersionTriple,
    )

    group = EventGroup(
        group_id=group_id,
        revision=1,
        status=EventGroupStatus.CONFIRMED,
        opened_at=stamps[-1],
        closed_at=stamps[-1] + timedelta(seconds=30),
        reader_deltas=[
            ReaderDelta(reader_id="copy", delta_w=50.0, sigma_w=1.0, completeness="complete")
        ],
        versions=VersionTriple(
            topology_version_id="topo-0", mapping_version_id="map-0", model_set_id="mset-0"
        ),
    )
    return core._fold_group_ledger(group)  # noqa: SLF001


def _inferred_duplicate_edge(core: Any) -> Any:
    from wattmosaic_engine.contracts import RelationType

    return [e for e in core.topology_inference.edges if e.relation == RelationType.SAME_CONDUCTOR]


def test_hourly_confirmations_promote_inferred_duplicate_to_structural(tmp_path: object) -> None:
    """Regression: the live detector emitted one CANDIDATE and the ledger never
    folded later detector runs into it, so it could never reach STRUCTURAL or
    enter a topology version."""
    path = tmp_path / "promote_dups.db"  # type: ignore[operator]
    now = [T0 + timedelta(days=7)]
    db = Database(path)
    core = EngineCore(
        EngineConfig(database_path=str(path), ha_token="x", api_token="x", learning_enabled=False),
        db,
        clock=lambda: now[0],
    )
    try:
        core._wire_v3_services()  # noqa: SLF001
        stamps = _seed_duplicate_copies(core)
        for hour in range(4):
            now[0] = T0 + timedelta(days=7, hours=hour)
            _fold_once(core, stamps, group_id=f"grp-dup-{hour}", at=now[0])
        edges = _inferred_duplicate_edge(core)
        assert len(edges) == 1
        edge = edges[0]
        assert edge.lifecycle == TopologyEdgeState.STRUCTURAL
        assert edge.evidence.support == 4
        active = core.version_service.current().topology_version_id
        view = core.version_service.topology_view(active)
        assert any(e.edge_id == edge.edge_id for e in view.edges())
        # The structural inferred alias now behaves like a declared one.
        pairs, aliases = core._inferred_alias_constraints(core.topology_inference)  # noqa: SLF001
        assert frozenset(("copy", "main")) in pairs
        assert aliases
    finally:
        if core.background_executor is not None:
            core.background_executor.shutdown(wait=False)
        core.db.close()


def test_unobserved_short_overlap_does_not_rescore_duplicate_verdict(tmp_path: object) -> None:
    path = tmp_path / "short_dups.db"  # type: ignore[operator]
    now = [T0 + timedelta(days=7)]
    db = Database(path)
    core = EngineCore(
        EngineConfig(database_path=str(path), ha_token="x", api_token="x", learning_enabled=False),
        db,
        clock=lambda: now[0],
    )
    try:
        core._wire_v3_services()  # noqa: SLF001
        stamps = _seed_duplicate_copies(core)
        _fold_once(core, stamps, group_id="grp-short-0", at=now[0])
        first = _inferred_duplicate_edge(core)[0]
        assert first.lifecycle == TopologyEdgeState.CANDIDATE
        assert first.evidence.support == 1
        # The next fold inside the hourly window replays no verdict: support
        # cannot be inflated by folding the same analysis many times.
        now[0] = T0 + timedelta(days=7, minutes=10)
        _fold_once(core, stamps, group_id="grp-short-1", at=now[0])
        again = _inferred_duplicate_edge(core)[0]
        assert again.evidence.support == 1
        assert again.lifecycle == TopologyEdgeState.CANDIDATE
    finally:
        if core.background_executor is not None:
            core.background_executor.shutdown(wait=False)
        core.db.close()


def test_user_declaration_retires_inferred_duplicate_in_live_ledger(tmp_path: object) -> None:
    path = tmp_path / "declared_wins.db"  # type: ignore[operator]
    now = [T0 + timedelta(days=7)]
    db = Database(path)
    core = EngineCore(
        EngineConfig(database_path=str(path), ha_token="x", api_token="x", learning_enabled=False),
        db,
        clock=lambda: now[0],
    )
    try:
        core._wire_v3_services()  # noqa: SLF001
        stamps = _seed_duplicate_copies(core)
        _fold_once(core, stamps, group_id="grp-decl-0", at=now[0])
        assert _inferred_duplicate_edge(core)[0].lifecycle == TopologyEdgeState.CANDIDATE
        core.declare_topology_edge(relation="same_conductor", source="main", target="copy")
        edges = _inferred_duplicate_edge(core)
        assert all(e.lifecycle in (TopologyEdgeState.RETIRED, TopologyEdgeState.REJECTED) for e in edges)
        # The next fold does not resurrect it and the declaration stays in force.
        now[0] = T0 + timedelta(days=7, hours=2)
        _fold_once(core, stamps, group_id="grp-decl-1", at=now[0])
        live = [e for e in _inferred_duplicate_edge(core) if e.declared_by == "inference"]
        assert all(e.lifecycle in (TopologyEdgeState.RETIRED, TopologyEdgeState.REJECTED) for e in live)
        pairs, aliases = core._declared_topology_constraints()  # noqa: SLF001
        assert frozenset(("main", "copy")) in pairs
        # SAME_CONDUCTOR is stored canonical -> alias (source = main).
        assert aliases == {"copy": "main"}
    finally:
        if core.background_executor is not None:
            core.background_executor.shutdown(wait=False)
        core.db.close()


def test_pin_syncs_the_live_ledger_row(tmp_path: object) -> None:
    """Regression: pinning rewrote the stored row but left the ledger's
    in-memory CANDIDATE copy unpinned, so later folds could demote it."""
    path = tmp_path / "pin_sync.db"  # type: ignore[operator]
    now = [T0 + timedelta(days=7)]
    db = Database(path)
    core = EngineCore(
        EngineConfig(database_path=str(path), ha_token="x", api_token="x", learning_enabled=False),
        db,
        clock=lambda: now[0],
    )
    try:
        core._wire_v3_services()  # noqa: SLF001
        stamps = _seed_duplicate_copies(core)
        _fold_once(core, stamps, group_id="grp-pin-0", at=now[0])
        edge = _inferred_duplicate_edge(core)[0]
        core.pin_topology_edge(edge.edge_id)
        live = next(e for e in core.topology_inference.edges if e.edge_id == edge.edge_id)
        assert live.pinned is True
        assert live.lifecycle == TopologyEdgeState.STRUCTURAL
    finally:
        if core.background_executor is not None:
            core.background_executor.shutdown(wait=False)
        core.db.close()

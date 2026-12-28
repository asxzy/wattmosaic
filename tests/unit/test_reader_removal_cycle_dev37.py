"""Item 188 (dev.37): reader-removal self-heal is idempotent and burst-coalesced.

Live dev.35 evidence: a burst of 13 silent readers produced consecutive
topo/map version pairs, and the same reader-removal event re-confirmed after
every workflow rebuild because the detector reported every stale entry in
``_reader_last_seen`` regardless of prior confirmation or active graph, and each
reader promoted its own version pair.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from wattmosaic_engine.config.settings import EngineConfig
from wattmosaic_engine.contracts import (
    ChangeDetection,
    ChangeStatus,
    ConfigurationChangeKind,
    ConfigurationEvent,
    EdgeEvidence,
    EdgeLifecycleV3,
    MappingEdge,
    Observability,
    RelationType,
    TopologyEdgeState,
    TopologyEdgeV3,
)
from wattmosaic_engine.core.runtime import _filter_new_removals
from wattmosaic_engine.electrical.topology_change import (
    InferredChange,
    detect_reader_removals,
)
from wattmosaic_engine.main import EngineCore
from wattmosaic_engine.storage.database import Database

T0 = datetime(2026, 12, 28, 12, 0, 0, tzinfo=UTC)
STALE_AT = T0 - timedelta(hours=2)


def _topo_edge(parent: str, child: str) -> TopologyEdgeV3:
    return TopologyEdgeV3(
        edge_id=f"te-{parent}-{child}",
        relation=RelationType.CONTAINS,
        source_endpoint_id=parent,
        target_endpoint_id=child,
        lifecycle=TopologyEdgeState.STRUCTURAL,
        declared_by="user",
        beta=1.0,
        beta_basis="unity",
        evidence=EdgeEvidence(support=4, independent_causes=2),
        valid_from=T0 - timedelta(days=1),
        pinned=True,
    )


def _map_edge(subject: str, reader: str) -> MappingEdge:
    return MappingEdge(
        mapping_edge_id=f"me-{subject}-{reader}",
        subject_kind="device",
        subject_id=subject,
        endpoint_id=reader,
        observability=Observability.DIRECT,
        lifecycle=EdgeLifecycleV3.CONFIRMED,
        declared_by="user",
        evidence=EdgeEvidence(support=4, independent_causes=2),
        valid_from=T0 - timedelta(days=1),
    )


def _core(tmp_path: Path, readers: tuple[str, ...]) -> tuple[EngineCore, Database, list[datetime]]:
    now = [T0]
    db = Database(tmp_path / "removal.db")
    core = EngineCore(
        EngineConfig(database_path=str(tmp_path / "removal.db"), ha_token="x", learning_enabled=False),
        db,
        clock=lambda: now[0],
    )
    core._wire_v3_services()  # noqa: SLF001 - production composition seam
    # No background jobs: each assertion is about one explicit synchronous cycle.
    if core.background_executor is not None:
        core.background_executor.shutdown(wait=False)
        core.background_executor = None
    svc = core.version_service
    assert svc is not None
    if readers:
        topo = [_topo_edge("main", r) for r in readers]
        vid = svc.propose_topology(topo, None)
        svc.promote_topology(vid, "test seed")
        mapping = [_map_edge(f"dev_{r}", r) for r in readers]
        mvid = svc.propose_mapping(mapping, None)
        svc.promote_mapping(mvid, "test seed")
    workflow = core.configuration_workflow
    assert workflow is not None
    workflow.confirmed_events = 1
    return core, db, now


def _counts(db: Database) -> tuple[int, int, int]:
    return (
        len(db.repos.topology_v3.versions()),
        len(db.repos.mapping.mapping_versions()),
        len(db.repos.topology_v3.events()),
    )


def _close(core: EngineCore, db: Database) -> None:
    if core.inference_executor is not None:
        core.inference_executor.shutdown(wait=False)
    db.close()


def test_burst_of_silent_readers_publishes_at_most_one_version_pair_and_never_repeats(
    tmp_path: Path,
) -> None:
    readers = ("silent_a", "silent_b", "silent_c")
    core, db, _ = _core(tmp_path, readers)
    try:
        core._reader_last_seen.update({r: STALE_AT for r in readers})  # noqa: SLF001
        topo0, map0, events0 = _counts(db)

        first = core._self_heal_cycle()

        topo1, map1, events1 = _counts(db)
        assert len(first) == 3, "each silent active reader is recorded"
        assert topo1 - topo0 <= 1, "a burst produces at most one topology bump"
        assert map1 - map0 <= 1, "a burst produces at most one mapping bump"
        confirmed_ids = {
            ev["event_id"]
            for ev in db.repos.topology_v3.events("confirmed")
        }
        for reader in readers:
            assert f"evt-inferred-reader_removal-{reader}:confirmed" in confirmed_ids

        second = core._self_heal_cycle()

        assert second == ()
        assert _counts(db) == (topo1, map1, events1), "second cycle adds no versions or events"
    finally:
        _close(core, db)


def test_already_confirmed_removal_is_not_proposed_again(tmp_path: Path) -> None:
    core, db, _ = _core(tmp_path, ("silent_a",))
    try:
        db.repos.topology_v3.append_configuration_event(
            ConfigurationEvent(
                event_id="evt-inferred-reader_removal-silent_a:confirmed",
                kind=ConfigurationChangeKind.READER_REMOVAL,
                detection=ChangeDetection.INFERRED,
                status=ChangeStatus.CONFIRMED,
                affected_endpoint_ids=["silent_a"],
                created_at=T0,
                resolved_at=T0,
            )
        )
        core._reader_last_seen["silent_a"] = STALE_AT  # noqa: SLF001
        before = _counts(db)

        out = core._self_heal_cycle()

        assert out == ()
        assert _counts(db) == before
    finally:
        _close(core, db)


def test_silent_reader_still_active_is_raised_but_not_after_leaving_the_graph(
    tmp_path: Path,
) -> None:
    core, db, _ = _core(tmp_path, ("silent_a",))
    try:
        core._reader_last_seen["silent_a"] = STALE_AT  # noqa: SLF001
        topo0, map0, _ = _counts(db)

        out = core._self_heal_cycle()

        assert len(out) == 1
        assert _counts(db)[0] - topo0 == 1
        assert _counts(db)[1] - map0 == 1

        # The active graph no longer references silent_a: even without a
        # confirmed ledger row, the cycle must not re-propose it.
        svc = core.version_service
        assert svc is not None
        vid = svc.propose_topology([_topo_edge("main", "other")], None)
        svc.promote_topology(vid, "test: remove silent_a from topology")
        mvid = svc.propose_mapping([_map_edge("dev_other", "other")], None)
        svc.promote_mapping(mvid, "test: remove silent_a from mapping")
        workflow = core.configuration_workflow
        assert workflow is not None
        workflow._records.clear()  # noqa: SLF001 - simulate an in-memory rebuild
        db._conn.execute(  # noqa: SLF001 - drop the persisted confirmation
            "DELETE FROM configuration_events WHERE event_id LIKE ?",
            ("evt-inferred-reader_removal-silent_a%",),
        )
        before = _counts(db)

        assert core._self_heal_cycle() == ()
        assert _counts(db) == before
    finally:
        _close(core, db)


def test_reader_back_with_fresh_sample_is_not_removed(tmp_path: Path) -> None:
    core, db, _ = _core(tmp_path, ("fresh_a",))
    try:
        core._reader_last_seen["fresh_a"] = T0 - timedelta(seconds=10)  # noqa: SLF001
        before = _counts(db)

        assert core._self_heal_cycle() == ()
        assert _counts(db) == before
    finally:
        _close(core, db)


def test_filter_new_removals_keeps_unconfirmed_active_removals_only() -> None:
    def removal(reader: str) -> InferredChange:
        return InferredChange(ConfigurationChangeKind.READER_REMOVAL, reader)

    other = InferredChange(ConfigurationChangeKind.CALIBRATION_CHANGE, "silent_a")
    changes = (removal("silent_a"), removal("silent_b"), other)

    kept = _filter_new_removals(
        changes,
        active_refs={"silent_a", "silent_b"},
        confirmed_ids={"evt-inferred-reader_removal-silent_b"},
    )

    assert kept == (changes[0], other)
    assert _filter_new_removals(changes, active_refs={"silent_a"}, confirmed_ids=set()) == (
        changes[0],
        other,
    )


def test_detector_still_reports_silent_reader_recent_reader_excluded() -> None:
    changes = detect_reader_removals(
        reader_last_seen={"stale": STALE_AT, "fresh": T0},
        now=T0,
        missing_after_s=600.0,
    )
    assert [c.subject for c in changes] == ["stale"]

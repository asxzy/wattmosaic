"""P5 regressions from the live install: reader-step groups must reach disk
with their deltas and must reach CONFIRMED (design §4, HB §12.3).

* A reader step that joins a group whose revision is already stored (an
  HA-only group persisted at creation) changes the group's content.  Stored
  revisions are immutable, so the grown group is a new ``revision + 1`` row;
  before, only the lifecycle column moved and every stored group kept its lone
  HA sub-event with ``reader_deltas == []``.
* P4's first post-sample makes a reader group PROVISIONAL.  A quiet
  PROVISIONAL group *with* reader deltas is CONFIRMED (FINAL), never
  UNRESOLVED; only a group without watts is UNRESOLVED.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from wattmosaic_engine.contracts import (
    EventGroupStatus,
    HAEvent,
    MeasurementEvent,
    StepClass,
    VersionTriple,
)
from wattmosaic_engine.realtime.grouping import (
    DEFAULT_QUIET_S,
    GroupConfig,
    GroupingEngine,
    build_ha_sub_event,
)
from wattmosaic_engine.storage.database import Database
from wattmosaic_engine.storage.repositories.evidence import EvidenceRepository

T0 = datetime(2026, 11, 18, 12, 0, 0, tzinfo=UTC)
VERSIONS = VersionTriple(topology_version_id="topo-1", mapping_version_id="map-1", model_set_id="mset-x")


def _ha(entity: str, at: datetime) -> HAEvent:
    return HAEvent.make(
        entity_id=entity,
        observed_at=at,
        received_at=at,
        from_state="off",
        to_state="on",
        linked=False,
    )


def _step(reader: str, at: datetime, delta_w: float = 220.0) -> MeasurementEvent:
    return MeasurementEvent(
        event_id=f"mev-{reader}-{at.strftime('%H%M%S')}",
        reader_id=reader,
        delta_w=delta_w,
        sigma_w=2.0,
        z_score=9.0,
        step_class=StepClass.SUSTAINED,
        onset_lo=at,
        onset_hi=at + timedelta(seconds=10),
        pre_level_w=100.0,
        post_level_w=100.0 + delta_w,
        quality_score=0.9,
        detected_at=at + timedelta(seconds=20),
    )


@pytest.fixture()
def repo(tmp_path: Any) -> EvidenceRepository:
    return EvidenceRepository(Database(tmp_path / "groups.db"))


def test_step_joining_a_stored_ha_group_is_persisted_as_a_new_revision(repo: EvidenceRepository) -> None:
    ready: list[Any] = []
    engine = GroupingEngine(versions=VERSIONS, repository=repo, on_ready=ready.append)
    engine.on_ha_event(_ha("switch.hot_tub", T0), now=T0)
    first = engine.groups()[0]
    stored_v1 = repo.latest_group(first.group_id)
    assert stored_v1 is not None and stored_v1.reader_deltas == []

    at = T0 + timedelta(seconds=2)
    engine.on_reader_step(_step("ct_hot_tub", at), now=at, evidence_id="evd-hot-tub-1")
    engine.on_reader_step(_step("ct_main", at), now=at, evidence_id="evd-main-1")

    stored = repo.latest_group(first.group_id)
    assert stored is not None
    assert stored.revision > stored_v1.revision
    assert [d.reader_id for d in stored.reader_deltas] == ["ct_hot_tub"]
    assert stored.reader_deltas[0].evidence_ref.id == "evd-hot-tub-1"
    assert "reader_step" in {str(getattr(s.kind, "value", s.kind)) for s in stored.sub_events}
    # Revision 1 on disk is untouched (append-only).
    assert repo.group_revision(first.group_id, stored_v1.revision).model_dump_json() == stored_v1.model_dump_json()
    assert ready and ready[0].reader_deltas

    # The group goes quiet: the CONFIRMED revision on disk carries both steps.
    quiet = at + timedelta(seconds=DEFAULT_QUIET_S + 1)
    engine.tick(quiet)
    final = repo.latest_group(first.group_id)
    assert final is not None
    assert final.status == EventGroupStatus.CONFIRMED
    assert sorted(d.reader_id for d in final.reader_deltas) == ["ct_hot_tub", "ct_main"]


def test_provisional_reader_group_is_confirmed_not_unresolved(repo: EvidenceRepository) -> None:
    engine = GroupingEngine(versions=VERSIONS, repository=repo)
    engine.on_reader_step(_step("ct_a", T0), now=T0, evidence_id="evd-a")
    group = engine.on_provisional(SimpleNamespace(evidence_id="evd-a"))  # type: ignore[arg-type]
    assert group is not None and group.status == EventGroupStatus.PROVISIONAL

    changed = engine.tick(T0 + timedelta(seconds=DEFAULT_QUIET_S + 30))
    assert [g.status for g in changed] == [EventGroupStatus.CONFIRMED]
    stored = repo.latest_group(group.group_id)
    assert stored is not None and stored.status == EventGroupStatus.CONFIRMED
    assert stored.reader_deltas and stored.reader_deltas[0].reader_id == "ct_a"


def test_quiet_ha_only_group_is_still_unresolved(repo: EvidenceRepository) -> None:
    engine = GroupingEngine(versions=VERSIONS, repository=repo)
    engine.on_ha_event(_ha("switch.lamp", T0), now=T0)
    changed = engine.tick(T0 + timedelta(seconds=DEFAULT_QUIET_S + 1))
    assert [g.status for g in changed] == [EventGroupStatus.UNRESOLVED]


def test_a_flapping_entity_does_not_chain_one_endless_group(repo: EvidenceRepository) -> None:
    """Pairwise overlap must not chain an automation firing every 3 s into one
    group that never goes quiet (the live install's groups never confirmed)."""
    engine = GroupingEngine(versions=VERSIONS, repository=repo)
    for i in range(200):  # 10 minutes of changes 3 s apart
        at = T0 + timedelta(seconds=3 * i)
        engine.on_ha_event(_ha(f"automation.sync_{i % 2}", at), now=at)
    spans = [
        max(s.observed_at for s in g.sub_events) - g.opened_at for g in engine.groups()
    ]
    assert len(spans) >= 3
    assert max(spans) <= timedelta(seconds=engine.config.max_span_s)
    # Every group but the newest one goes quiet and closes.
    end = T0 + timedelta(seconds=600 + DEFAULT_QUIET_S + 1)
    engine.tick(end)
    assert all(g.status == EventGroupStatus.UNRESOLVED for g in engine.groups())


# --------------------------------------------------------------------------- #
# Coalesced re-persist: prompt, bounded, and never quadratic on a burst.
# --------------------------------------------------------------------------- #


def _rev(engine: GroupingEngine, group_id: str) -> int:
    return engine.current(group_id).revision  # type: ignore[union-attr]


def test_a_burst_of_joins_is_written_once_at_the_first_due_time(
    repo: EvidenceRepository,
) -> None:
    """The first dirty write is due after ``persist_coalesce_s``; joins inside
    the window coalesce into it and never push the deadline out."""
    engine = GroupingEngine(versions=VERSIONS, repository=repo)
    engine.on_ha_event(_ha("switch.lamp", T0), now=T0)
    group = engine.groups()[0]
    assert repo.latest_group(group.group_id).revision == 1  # type: ignore[union-attr]
    for i in range(1, 4):
        at = T0 + timedelta(seconds=0.5 * i)
        engine.on_ha_event(_ha("switch.lamp", at), now=at)
    # Due at the first join + coalescing delay; later joins never push it out.
    assert engine._dirty[group.group_id][0] == T0 + timedelta(seconds=2.5)  # noqa: SLF001
    engine.flush_dirty(T0 + timedelta(seconds=2.4))
    assert repo.latest_group(group.group_id).revision == 1  # type: ignore[union-attr]
    engine.flush_dirty(T0 + timedelta(seconds=2.5))
    stored = repo.latest_group(group.group_id)
    assert stored is not None
    assert stored.revision == 2
    assert len(stored.sub_events) == 4
    # The burst produced one new revision, not three.
    assert len(repo.group_revisions(group.group_id)) == 2


def test_persist_interval_doubles_up_to_the_cap_and_resets_after_quiet(
    repo: EvidenceRepository,
) -> None:
    def ctx_ha(at: datetime) -> HAEvent:
        return HAEvent.make(
            entity_id="switch.lamp",
            observed_at=at,
            received_at=at,
            from_state="off",
            to_state="on",
            context_id="ctx-reset",
            linked=False,
        )

    engine = GroupingEngine(
        versions=VERSIONS,
        repository=repo,
        config=GroupConfig(persist_coalesce_s=2.0, persist_max_interval_s=8.0),
    )
    engine.on_ha_event(ctx_ha(T0), now=T0)
    gid = engine.groups()[0].group_id
    at = T0
    expected = [2.0, 4.0, 8.0, 8.0]
    for want in expected:
        at += timedelta(seconds=1.0)
        engine.on_ha_event(ctx_ha(at), now=at)
        assert gid in engine._dirty  # noqa: SLF001 - the coalescing schedule
        due, interval = engine._dirty[gid]  # noqa: SLF001
        assert interval == want
        assert due == at + timedelta(seconds=want)
        before = _rev(engine, gid)
        engine.flush_dirty(at + timedelta(seconds=want - 0.1))
        assert _rev(engine, gid) == before
        engine.flush_dirty(at + timedelta(seconds=want))
        assert _rev(engine, gid) == before + 1
        at += timedelta(seconds=want)
    # Quiet long enough (>= cap) resets the next interval to the base delay.
    quiet = at + timedelta(seconds=9.0)
    engine.on_ha_event(ctx_ha(quiet), now=quiet)
    assert engine._dirty[gid][1] == 2.0  # noqa: SLF001


def test_zero_coalescing_persists_on_every_join(repo: EvidenceRepository) -> None:
    engine = GroupingEngine(
        versions=VERSIONS,
        repository=repo,
        config=GroupConfig(persist_coalesce_s=0.0),
    )
    engine.on_ha_event(_ha("switch.lamp", T0), now=T0)
    group = engine.groups()[0]
    for i in range(1, 4):
        at = T0 + timedelta(seconds=0.2 * i)
        engine.on_ha_event(_ha("switch.lamp", at), now=at)
    stored = repo.latest_group(group.group_id)
    assert stored is not None and stored.revision == 4
    assert len(stored.sub_events) == 4
    assert not engine._dirty  # noqa: SLF001


def test_a_close_force_flushes_pending_growth_before_finalising(
    repo: EvidenceRepository,
) -> None:
    """A quiet close must not drop a growth whose coalescing delay has not elapsed."""
    engine = GroupingEngine(
        versions=VERSIONS,
        repository=repo,
        config=GroupConfig(quiet_s=0.0, persist_coalesce_s=60.0),
    )
    engine.on_ha_event(_ha("switch.lamp", T0), now=T0)
    group = engine.groups()[0]
    engine.on_ha_event(_ha("switch.lamp", T0 + timedelta(seconds=1)), now=T0 + timedelta(seconds=1))
    assert repo.latest_group(group.group_id).revision == 1  # type: ignore[union-attr]

    changed = engine.tick(T0 + timedelta(seconds=1.1))
    assert [g.status for g in changed] == [EventGroupStatus.UNRESOLVED]
    stored = repo.latest_group(group.group_id)
    assert stored is not None
    assert stored.revision == 2
    assert stored.status == EventGroupStatus.UNRESOLVED
    assert len(stored.sub_events) == 2
    assert not engine._dirty  # noqa: SLF001


def test_evicting_a_closed_group_flushes_its_pending_growth(
    repo: EvidenceRepository,
) -> None:
    engine = GroupingEngine(
        versions=VERSIONS,
        repository=repo,
        config=GroupConfig(
            quiet_s=0.0, persist_coalesce_s=60.0, retain_closed_s=10.0
        ),
    )
    engine.on_ha_event(_ha("switch.lamp", T0), now=T0)
    group = engine.groups()[0]
    engine.on_ha_event(_ha("switch.lamp", T0 + timedelta(seconds=1)), now=T0 + timedelta(seconds=1))
    engine.tick(T0 + timedelta(seconds=1.1))  # closes and force-flushes
    # Grow the closed entry directly with a pending (not yet due) write, as a
    # safety net would see it, then evict past ``retain_closed_s``.
    entry = engine._entries[group.group_id]  # noqa: SLF001
    entry.group = entry.group.model_copy(
        update={
            "sub_events": [
                *entry.group.sub_events,
                build_ha_sub_event(_ha("switch.lamp", T0 + timedelta(seconds=2))),
            ]
        }
    )
    engine._mark_dirty(entry.group, T0 + timedelta(seconds=2))  # noqa: SLF001
    assert repo.latest_group(group.group_id).revision == 2  # type: ignore[union-attr]
    engine.tick(T0 + timedelta(seconds=20))
    assert group.group_id not in {g.group_id for g in engine.groups()}
    assert group.group_id not in engine._dirty  # noqa: SLF001
    stored = repo.latest_group(group.group_id)
    assert stored is not None and stored.status == EventGroupStatus.UNRESOLVED
    assert stored.revision == 3
    assert len(stored.sub_events) == 3


# --------------------------------------------------------------------------- #
# HA-only groups: one callback at formation and close, one honest record.
# --------------------------------------------------------------------------- #


def test_ha_only_group_callback_fires_once_at_formation_and_once_at_close(
    repo: EvidenceRepository,
) -> None:
    calls: list[Any] = []
    engine = GroupingEngine(
        versions=VERSIONS, repository=repo, on_ha_group=calls.append
    )
    for i in range(50):
        at = T0 + timedelta(milliseconds=10 * i)
        engine.on_ha_event(_ha("light.hall", at), now=at)
    assert [c.status for c in calls] == [EventGroupStatus.DETECTED]
    engine.tick(T0 + timedelta(seconds=DEFAULT_QUIET_S + 1))
    assert [c.status for c in calls] == [
        EventGroupStatus.DETECTED,
        EventGroupStatus.UNRESOLVED,
    ]


def test_unresolved_ha_only_group_is_reopened_by_a_late_reader_step(
    repo: EvidenceRepository,
) -> None:
    ready: list[Any] = []
    engine = GroupingEngine(
        versions=VERSIONS,
        repository=repo,
        on_ready=ready.append,
        config=GroupConfig(quiet_s=0.0),
    )
    engine.on_ha_event(_ha("light.hall", T0), now=T0)
    group = engine.groups()[0]
    engine.tick(T0 + timedelta(seconds=1))
    closed = repo.latest_group(group.group_id)
    assert closed is not None and closed.status == EventGroupStatus.UNRESOLVED

    at = T0 + timedelta(seconds=1.5)
    engine.on_reader_step(_step("ct_a", at), now=T0 + timedelta(seconds=2), evidence_id="evd-a")
    live = engine.current(group.group_id)
    assert live is not None
    assert live.status == EventGroupStatus.MATCHING
    assert live.closed_at is None
    stored = repo.latest_group(group.group_id)
    assert stored is not None
    assert stored.status == EventGroupStatus.MATCHING
    assert stored.revision == closed.revision + 1
    assert [d.reader_id for d in stored.reader_deltas] == ["ct_a"]
    # The closed revision is immutable.
    assert repo.group_revision(group.group_id, closed.revision).status == EventGroupStatus.UNRESOLVED  # type: ignore[union-attr]
    assert ready and ready[-1].group_id == group.group_id

"""Wave 2 regression: HA events are written promptly, once, and in one batch.

The runtime persists every emitted HA event eagerly in ``on_ha_event`` (linked
or not), so an HA-only group that closes UNRESOLVED still has durable evidence
in ``ha_events_v3`` and the event is visible immediately rather than at a
publish that may never happen.  ``_persist_group_evidence`` and P5 re-offer the
events as an idempotent batched safety net.

The measured peak run made that re-offer the single largest cost: 160 977
``INSERT OR IGNORE`` calls / 3.675 s over 300 simulated seconds, almost all of
them re-inserting rows already stored, each in its own implicit transaction
(the database runs ``isolation_level=None``, so every statement commits).

The batching half must hold:

* a repeated offer of the same event ids writes nothing (and no commit);
* the first offer of new events writes them in **one** transaction rather
  than one per event.

Semantics that must not move: every referenced event is still stored with its
full provenance, ``INSERT OR IGNORE`` still arbitrates on the primary key, a
failed batch is retried rather than silently remembered, and a database reset
invalidates the memo so nothing is suppressed that the schema would accept.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

from wattmosaic_engine.config.settings import EngineConfig
from wattmosaic_engine.contracts import EventGroupStatus, HAEvent
from wattmosaic_engine.main import EngineCore
from wattmosaic_engine.storage.database import Database

T0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)


def _core(tmp_path: Any) -> EngineCore:
    db = Database(tmp_path / "ha-events.db")
    return EngineCore(EngineConfig(database_path=str(tmp_path / "ha-events.db"), ha_token="x"), db, clock=lambda: T0)


def _event(index: int) -> HAEvent:
    at = T0 + timedelta(seconds=index)
    return HAEvent.make(
        entity_id=f"light.dev_{index % 3}",
        observed_at=at,
        received_at=at,
        from_state="off",
        to_state="on",
        context_id=f"ctx-{index}",
        context_parent_id=None,
        linked=False,
    )


def _stored(db: Database) -> set[str]:
    with db._reader() as conn:
        rows = conn.execute("SELECT event_id FROM ha_events_v3").fetchall()
    return {str(row["event_id"]) for row in rows}


def _commits(db: Database) -> int:
    """How many write transactions the connection has started and committed."""
    return db._txn_commits if hasattr(db, "_txn_commits") else 0


class CommitCounter:
    """Count ``COMMIT`` statements issued through ``db._conn``."""

    def __init__(self, conn: Any) -> None:
        self._conn = conn
        self.commits = 0

    def execute(self, sql: str, *args: Any, **kwargs: Any) -> Any:
        if sql.strip().upper().startswith("COMMIT"):
            self.commits += 1
        return self._conn.execute(sql, *args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._conn, name)


# --------------------------------------------------------------------------- #
# Every event is stored, with its provenance.
# --------------------------------------------------------------------------- #


def test_every_offered_event_is_stored(tmp_path: Any) -> None:
    core = _core(tmp_path)
    events = [_event(index) for index in range(50)]
    core._persist_ha_events(events)
    assert _stored(core.db) == {event.event_id for event in events}

    # Provenance is complete, not just the id (HB §18: the evidence a result
    # cites must stay resolvable after raw samples expire).
    with core.db._reader() as conn:
        row = conn.execute(
            "SELECT entity_id, observed_at, from_state, to_state, context_id, linked "
            "FROM ha_events_v3 WHERE event_id = ?",
            (events[7].event_id,),
        ).fetchone()
    assert row["entity_id"] == events[7].entity_id
    assert row["observed_at"] == events[7].observed_at.isoformat()
    assert row["from_state"] == "off"
    assert row["to_state"] == "on"
    assert row["context_id"] == events[7].context_id
    assert row["linked"] == 0


def test_the_single_event_sink_still_works(tmp_path: Any) -> None:
    """P5's per-event callback (ring persistence) remains supported."""
    core = _core(tmp_path)
    event = _event(1)
    core._persist_ha_event(event)
    assert _stored(core.db) == {event.event_id}


# --------------------------------------------------------------------------- #
# A repeat publish writes nothing; the first one is a single transaction.
# --------------------------------------------------------------------------- #


def test_a_repeat_publish_of_the_same_events_writes_nothing(tmp_path: Any) -> None:
    """The second offer must not even open a transaction."""
    core = _core(tmp_path)
    events = [_event(index) for index in range(200)]
    core._persist_ha_events(events)
    stored = _stored(core.db)
    assert len(stored) == 200

    counter = CommitCounter(core.db._conn)
    core.db._conn = counter  # type: ignore[assignment]
    core._persist_ha_events(events)
    assert counter.commits == 0, "a repeat publish must not write"
    assert _stored(core.db) == stored


def test_the_first_publish_is_one_transaction_not_one_per_event(tmp_path: Any) -> None:
    """200 new events must cost one commit, not 200."""
    core = _core(tmp_path)
    counter = CommitCounter(core.db._conn)
    core.db._conn = counter  # type: ignore[assignment]
    core._persist_ha_events([_event(index) for index in range(200)])
    assert counter.commits == 1, f"expected 1 commit, saw {counter.commits}"
    assert len(_stored(core.db)) == 200


def test_an_incremental_publish_only_writes_the_new_events(tmp_path: Any) -> None:
    """Later publishes carry the group's old events too; only the new ones write."""
    core = _core(tmp_path)
    first = [_event(index) for index in range(10)]
    core._persist_ha_events(first)
    assert len(_stored(core.db)) == 10

    counter = CommitCounter(core.db._conn)
    core.db._conn = counter  # type: ignore[assignment]
    core._persist_ha_events([*first, _event(10), _event(11)])
    assert counter.commits == 1
    assert len(_stored(core.db)) == 12


# --------------------------------------------------------------------------- #
# Failure and reset behaviour.
# --------------------------------------------------------------------------- #


def test_a_failed_batch_is_retried_not_remembered(tmp_path: Any) -> None:
    """Only a committed batch may be memoised, or a failure loses evidence."""
    core = _core(tmp_path)
    events = [_event(index) for index in range(5)]

    class Boom(Exception):
        pass

    original_execute = core.db._conn.execute
    calls = {"n": 0}

    conn = core.db._conn

    class Failing:
        """Fails the batch insert (``executemany``) the sink actually uses."""

        def executemany(self, sql: str, *args: Any, **kwargs: Any) -> Any:
            if "INSERT OR IGNORE INTO ha_events_v3" in sql:
                calls["n"] += 1
                raise Boom("disk full")
            return conn.executemany(sql, *args, **kwargs)

        def execute(self, sql: str, *args: Any, **kwargs: Any) -> Any:
            return original_execute(sql, *args, **kwargs)

        def __getattr__(self, name: str) -> Any:
            return getattr(conn, name)

    core.db._conn = Failing()  # type: ignore[assignment]
    core._persist_ha_events(events)  # must not raise into ingestion
    assert calls["n"] == 1, "the batch insert was attempted once"
    core.db._conn = conn  # type: ignore[assignment]
    assert _stored(core.db) == set(), "the failed batch wrote nothing"

    # The sink must not remember the failed ids: a retry has to write them.
    core.db._conn = conn  # type: ignore[assignment]
    core._persist_ha_events(events)
    assert _stored(core.db) == {event.event_id for event in events}


def test_a_reset_drops_the_remembered_ids(tmp_path: Any) -> None:
    """After ``Database.reset()`` the rows are gone, so the memo must be too."""
    core = _core(tmp_path)
    events = [_event(index) for index in range(5)]
    core._persist_ha_events(events)
    assert len(_stored(core.db)) == 5

    core.db.reset()
    assert _stored(core.db) == set(), "the reset emptied the table"

    core._persist_ha_events(events)
    assert _stored(core.db) == {event.event_id for event in events}, (
        "a reset install must re-write the events, not skip them from the memo"
    )


def test_insert_or_ignore_still_arbitrates_on_the_primary_key(tmp_path: Any) -> None:
    """An event already stored by P1 is not duplicated or rewritten."""
    core = _core(tmp_path)
    event = _event(3)
    # An event already stored by an earlier sink; a later offer must not
    # duplicate or rewrite it.
    with core.db._lock:  # noqa: SLF001 - storage seam
        core.db._conn.execute(  # noqa: SLF001 - storage seam
            """INSERT INTO ha_events_v3(
                event_id, entity_id, observed_at, received_at, from_state, to_state,
                attributes_delta_json, context_id, context_parent_id, context_user_id, linked)
            VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (
                event.event_id,
                "light.p1_won",
                event.observed_at.isoformat(),
                event.received_at.isoformat(),
                "off",
                "on",
                "{}",
                None,
                None,
                None,
                1,
            ),
        )

    core._persist_ha_events([event])
    with core.db._reader() as conn:
        rows = conn.execute(
            "SELECT entity_id, linked FROM ha_events_v3 WHERE event_id = ?",
            (event.event_id,),
        ).fetchall()
    assert len(rows) == 1, "the primary key still de-duplicates"
    assert rows[0]["entity_id"] == "light.p1_won", "the existing row is not overwritten"


def test_a_large_group_is_written_in_bounded_time(tmp_path: Any) -> None:
    """A dense group's events are one statement batch, not N transactions.

    2 000 events through the per-event path was ~0.039 ms each in *commit*
    overhead alone (measured 160 977 calls / 3.675 s); the batched path is a
    single commit.  The ceiling is generous so a slow CI box passes.
    """
    import time

    core = _core(tmp_path)
    events = [_event(index) for index in range(2_000)]
    started = time.perf_counter()
    core._persist_ha_events(events)
    elapsed = time.perf_counter() - started
    assert len(_stored(core.db)) == 2_000
    assert elapsed < 2.0, f"2000 events took {elapsed:.2f}s"


def test_on_ha_event_persists_every_emitted_event_eagerly(tmp_path: Any) -> None:
    """An emitted event is durable before grouping, even unlinked and HA-only."""
    core = _core(tmp_path)
    core._wire_v3_services()
    event = _event(0)  # linked=False on an unlinked entity
    asyncio.run(core.on_ha_event(event))
    assert _stored(core.db) == {event.event_id}

    changed = core.tick_groups(T0 + timedelta(minutes=10))
    assert [group.status for group in changed] == [EventGroupStatus.UNRESOLVED]
    assert _stored(core.db) == {event.event_id}


# --------------------------------------------------------------------------- #
# An HA-only group that never reaches inference still persists its evidence.
# --------------------------------------------------------------------------- #


def _linked_core(tmp_path: Any) -> EngineCore:
    core = _core(tmp_path)
    core._wire_v3_services()
    core.db.repos.entities.add_entity_link(
        {
            "entity_id": "light.hall",
            "target_kind": "device",
            "target_id": "hall",
            "role": "load_state",
            "valid_from": T0 - timedelta(days=1),
            "declared_by": "user",
        }
    )
    return core


def _linked_event(at: datetime) -> HAEvent:
    return HAEvent.make(
        entity_id="light.hall",
        observed_at=at,
        received_at=at,
        from_state="off",
        to_state="on",
        context_id=f"ctx-{at.isoformat()}",
        linked=True,
    )


def _group_rows(db: Database) -> list[dict[str, Any]]:
    with db._reader() as conn:
        return [
            dict(row)
            for row in conn.execute(
                "SELECT group_id, revision, status, closed_at FROM event_groups ORDER BY opened_at"
            ).fetchall()
        ]


def test_a_linked_event_is_persisted_when_it_is_emitted(tmp_path: Any) -> None:
    """A linked event is durable evidence as soon as the fast loop receives it.

    The live light toggle produced Event Groups with reader_deltas=[] whose HA
    events were missing from ``ha_events_v3``: persistence waited for a publish
    that an HA-only group (closing UNRESOLVED) never performs.  Eager persistence
    removes that dependency entirely.
    """
    core = _linked_core(tmp_path)
    event = _linked_event(T0)
    asyncio.run(core.on_ha_event(event))
    assert _stored(core.db) == {event.event_id}


def test_linked_ha_events_survive_an_unresolved_close(tmp_path: Any) -> None:
    """HA-only groups close UNRESOLVED and still keep their persisted evidence."""
    core = _linked_core(tmp_path)
    first = _linked_event(T0)
    second = _linked_event(T0 + timedelta(seconds=5))
    asyncio.run(core.on_ha_event(first))
    asyncio.run(core.on_ha_event(second))
    assert _stored(core.db) == {first.event_id, second.event_id}

    changed = core.tick_groups(T0 + timedelta(minutes=10))
    assert [group.status for group in changed] == [EventGroupStatus.UNRESOLVED]
    assert _stored(core.db) == {first.event_id, second.event_id}
    assert _group_rows(core.db)[-1]["status"] == EventGroupStatus.UNRESOLVED.value


def test_linked_event_persisting_is_idempotent_and_batched(tmp_path: Any) -> None:
    """Re-offering a linked event writes nothing; distinct ones cost one commit."""
    core = _linked_core(tmp_path)
    first = _linked_event(T0)
    asyncio.run(core.on_ha_event(first))
    assert _stored(core.db) == {first.event_id}

    counter = CommitCounter(core.db._conn)
    core.db._conn = counter  # type: ignore[assignment]
    core._persist_ha_event(first)
    assert counter.commits == 0, "a duplicate link offer must not write"

    second = _linked_event(T0 + timedelta(seconds=5))
    asyncio.run(core.on_ha_event(second))
    assert counter.commits == 1, "the new event writes in one transaction"
    assert _stored(core.db) == {first.event_id, second.event_id}


def test_a_failed_link_persist_does_not_break_on_ha_event(tmp_path: Any) -> None:
    """A storage failure is swallowed by the fast loop; the group still forms."""
    core = _linked_core(tmp_path)
    original = core._persist_ha_event

    def boom(event: HAEvent) -> None:
        raise RuntimeError("disk full")

    core._persist_ha_event = boom  # type: ignore[method-assign]
    event = _linked_event(T0)
    try:
        asyncio.run(core.on_ha_event(event))
    finally:
        core._persist_ha_event = original  # type: ignore[method-assign]
    assert core.grouping_engine.groups(), "the event still formed a group"
    assert _stored(core.db) == set()

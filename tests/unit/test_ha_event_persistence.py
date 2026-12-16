"""Wave 2 regression: group HA events are written once, and in one batch.

DEC-17 requires that an HA event which *becomes* evidence is persisted, even if
P1 never stored it (an unlinked entity's change is not ingested on its own; the
``CandidateRing`` holds it until a group makes it evidence).  ``_persist_group_evidence``
therefore offers every event a group holds, on every publish.

The measured peak run made that the single largest cost: 160 977
``INSERT OR IGNORE`` calls / 3.675 s over 300 simulated seconds, almost all of
them re-inserting rows already stored, each in its own implicit transaction
(the database runs ``isolation_level=None``, so every statement commits).

The fix is twofold and both halves must hold:

* a repeated publish of the same event ids writes nothing (and no commit);
* the first publish of a group writes its events in **one** transaction rather
  than one per event.

Semantics that must not move: every referenced event is still stored with its
full provenance, ``INSERT OR IGNORE`` still arbitrates on the primary key, a
failed batch is retried rather than silently remembered, and a database reset
invalidates the memo so nothing is suppressed that the schema would accept.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from wattmosaic_engine.config.settings import EngineConfig
from wattmosaic_engine.contracts import HAEvent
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
    # P1 writes a linked event first; the group publish then offers it again.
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

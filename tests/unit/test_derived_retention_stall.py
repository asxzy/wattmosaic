"""Regression tests for the periodic derived-retention stall (#35, item 35).

On a live install the 60 s ``_prune_derived`` job held ``Database._lock`` for
21-33 s while collecting provenance sets and scanning unindexed candidate
columns, so ``GET /api/v1/health`` (``Database.ping``) blocked behind it and the
HA websocket heartbeat timed out.  These tests pin the four properties the fix
must keep:

* the protection-set scans use the v034 indexes (no full table / blob scan);
* with nothing aged out, the pass does no protection-set work at all;
* each table's delete runs in its own short lock-guarded transaction;
* ``Database.ping()`` stays responsive while ``_prune_derived`` runs.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from datetime import UTC, datetime, timedelta

from wattmosaic_engine.config.settings import EngineConfig
from wattmosaic_engine.main import EngineCore
from wattmosaic_engine.storage.database import Database
from wattmosaic_engine.storage.tiers import (
    _active_record_ids,
    _live_group_keys,
    apply_derived_retention,
)

NOW = datetime(2026, 11, 19, 12, 0, 0, tzinfo=UTC)


def _iso(at: datetime) -> str:
    return at.isoformat()


def _insert_group(
    conn: sqlite3.Connection,
    group_id: str,
    revision: int,
    *,
    status: str,
    opened_at: datetime,
    closed_at: datetime | None,
) -> None:
    conn.execute(
        "INSERT INTO event_groups(group_id, revision, status, opened_at, closed_at, versions_json) "
        "VALUES(?,?,?,?,?,?)",
        (
            group_id,
            revision,
            status,
            _iso(opened_at),
            _iso(closed_at) if closed_at is not None else None,
            "{}",
        ),
    )


def _insert_ha_event(conn: sqlite3.Connection, event_id: str, at: datetime) -> None:
    conn.execute(
        "INSERT INTO ha_events_v3(event_id, entity_id, observed_at, received_at) "
        "VALUES(?,?,?,?)",
        (event_id, "switch.lamp", _iso(at), _iso(at)),
    )


def _insert_snapshot(
    conn: sqlite3.Connection,
    snapshot_id: str,
    at: datetime,
    *,
    payload: dict | None = None,
) -> None:
    import json

    conn.execute(
        "INSERT INTO inference_snapshots(snapshot_id, observed_at, computed_at, "
        "topology_version_id, mapping_version_id, model_set_id, content_hash, "
        "payload_json, created_at) VALUES(?,?,?,?,?,?,?,?,?)",
        (
            snapshot_id,
            _iso(at),
            _iso(at),
            "topo-1",
            "map-1",
            "models-1",
            f"hash-{snapshot_id}",
            json.dumps(payload or {}),
            _iso(at),
        ),
    )


def _insert_record(
    conn: sqlite3.Connection,
    record_id: str,
    at: datetime,
    previous: str | None = None,
) -> None:
    conn.execute(
        "INSERT INTO event_inference_records(record_id, event_group_id, "
        "interpretation_revision, previous_record_id, result_json, reason, created_at) "
        "VALUES(?,?,?,?,?,?,?)",
        (record_id, f"grp-{record_id}", 1, previous, "{}", "test", _iso(at)),
    )


def _insert_residual(conn: sqlite3.Connection, reader_id: str, at: datetime) -> None:
    conn.execute(
        "INSERT INTO reader_residual_series(reader_id, at, residual_w, "
        "topology_version_id, basis) VALUES(?,?,?,?,?)",
        (reader_id, _iso(at), 5.0, "topo-1", "DELTA"),
    )


def _select_plans(conn: sqlite3.Connection, statements: list[str]) -> list[str]:
    """EXPLAIN every SELECT executed, returning its plan details."""
    details: list[str] = []
    for sql in statements:
        text = sql.strip()
        if not text.upper().startswith("SELECT"):
            continue
        rows = conn.execute("EXPLAIN QUERY PLAN " + text).fetchall()
        details.append(" | ".join(str(row[-1]) for row in rows))
    return details


# --------------------------------------------------------------------------- #
# Indexed protection reads
# --------------------------------------------------------------------------- #


def test_live_group_keys_uses_partial_index_without_blob_scan(tmp_path) -> None:
    """The live-group query must walk the partial index, never the blob table."""
    db = Database(tmp_path / "live_groups.db")
    try:
        old = NOW - timedelta(days=200)
        _insert_group(db._conn, "grp-live", 1, status="detected", opened_at=old, closed_at=None)
        _insert_group(db._conn, "grp-upper", 1, status="PROVISIONAL", opened_at=old, closed_at=None)
        _insert_group(db._conn, "grp-empty", 1, status="matching", opened_at=old, closed_at=None)
        _insert_group(
            db._conn, "grp-done", 1, status="confirmed", opened_at=old,
            closed_at=old + timedelta(seconds=5),
        )

        statements: list[str] = []
        db._conn.set_trace_callback(statements.append)
        try:
            keys = _live_group_keys(db._conn)
        finally:
            db._conn.set_trace_callback(None)

        assert keys == frozenset({"grp-live", "grp-upper", "grp-empty"})
        plans = _select_plans(db._conn, statements)
        assert plans, "expected a SELECT against event_groups"
        for plan in plans:
            assert "USING INDEX idx_event_groups_live" in plan, plan
            assert "SCAN event_groups" not in plan.replace(
                "SCAN event_groups USING INDEX idx_event_groups_live", ""
            )
    finally:
        db.close()


def test_active_record_query_uses_partial_covering_index(tmp_path) -> None:
    """The revision-chain protection query must use the partial index."""
    db = Database(tmp_path / "active_records.db")
    try:
        old = NOW - timedelta(days=200)
        _insert_record(db._conn, "rec-1", old)
        _insert_record(db._conn, "rec-2", NOW, previous="rec-1")

        statements: list[str] = []
        db._conn.set_trace_callback(statements.append)
        try:
            protected = _active_record_ids(db._conn)
        finally:
            db._conn.set_trace_callback(None)

        assert protected == frozenset({"rec-1"})
        plans = _select_plans(db._conn, statements)
        assert any("USING COVERING INDEX idx_event_records_previous" in p for p in plans), plans
        assert not any(p.strip() == "SCAN event_inference_records" for p in plans), plans
    finally:
        db.close()


def test_candidate_queries_use_indexes_and_no_temp_sort(tmp_path) -> None:
    """Every candidate SELECT is an index range scan already in age order."""
    db = Database(tmp_path / "candidates.db")
    try:
        recent = NOW - timedelta(days=1)
        _insert_snapshot(db._conn, "snap-recent", recent)
        _insert_record(db._conn, "rec-recent", recent)
        _insert_ha_event(db._conn, "evt-recent", recent)
        _insert_group(
            db._conn, "grp-recent", 1, status="confirmed", opened_at=recent,
            closed_at=recent + timedelta(seconds=1),
        )
        _insert_residual(db._conn, "Main", recent)

        statements: list[str] = []
        db._conn.set_trace_callback(statements.append)
        try:
            counts = apply_derived_retention(db._conn, now=NOW)
        finally:
            db._conn.set_trace_callback(None)
        assert all(v == 0 for v in counts.values())

        plans = _select_plans(db._conn, statements)
        candidate_plans = [
            p for p in plans if "TEMP B-TREE" in p or "inference_snapshots" in p
            or "ha_events_v3" in p or "reader_residual_series" in p
        ]
        assert candidate_plans
        for plan in plans:
            assert "USE TEMP B-TREE FOR ORDER BY" not in plan, plan
        for table, index in (
            ("inference_snapshots", "idx_inference_snapshots_created"),
            ("ha_events_v3", "idx_ha_events_v3_observed"),
            ("reader_residual_series", "idx_reader_residual_series_at"),
            ("event_inference_records", "idx_event_records_created"),
            # The age probe may use the plain opened index; the candidate seek
            # only runs once something aged out (covered by the aged test).
            ("event_groups", "idx_event_groups_opened"),
        ):
            matching = [p for p in plans if table in p]
            assert matching, f"no candidate query touched {table}: {plans}"
            assert all(index in p for p in matching), (table, matching)
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# No protection work when nothing is aged out
# --------------------------------------------------------------------------- #


def test_protected_old_prefix_does_not_starve_candidates(tmp_path) -> None:
    """A chunk of old but protected rows must not hide the prunable ones.

    The candidate query orders by age and takes ``LIMIT chunk_size``.  If
    protection is applied in Python after that LIMIT, a protected prefix
    (live groups, revision-chain records, snapshot-cited HA events, published
    residual readers) fills the chunk forever and the table is never pruned.
    Protection must be excluded inside SQL before the bound.
    """
    db = Database(tmp_path / "starvation.db")
    try:
        old = NOW - timedelta(days=200)
        # 600 old live groups precede 2 old finalized groups.
        for i in range(600):
            _insert_group(
                db._conn, f"grp-live-{i:04d}", 1, status="detected",
                opened_at=old - timedelta(seconds=1000 - i), closed_at=None,
            )
        for i in range(2):
            _insert_group(
                db._conn, f"grp-old-{i}", 1, status="confirmed",
                opened_at=old + timedelta(seconds=i), closed_at=old + timedelta(seconds=5),
            )
        # 600 old records are cited by newer records; 2 old records are free.
        for i in range(600):
            _insert_record(db._conn, f"rec-active-{i:04d}", old - timedelta(seconds=1000 - i))
            _insert_record(
                db._conn, f"rec-newer-{i:04d}", NOW - timedelta(days=1),
                previous=f"rec-active-{i:04d}",
            )
        for i in range(2):
            _insert_record(db._conn, f"rec-free-{i}", old + timedelta(seconds=i))
        # 600 old HA events are cited by the current snapshot; 2 are free.
        cited = [f"evt-cited-{i:04d}" for i in range(600)]
        _insert_snapshot(
            db._conn,
            "snap-current",
            NOW,
            payload={
                "unresolved_events": cited,
                "group_estimates": [],
                "residual_estimates": [{"reader_id": "Main"}],
            },
        )
        for i, event_id in enumerate(cited):
            _insert_ha_event(db._conn, event_id, old - timedelta(seconds=1000 - i))
        for i in range(2):
            _insert_ha_event(db._conn, f"evt-free-{i}", old + timedelta(seconds=i))
        # 600 old residual rows belong to a reader the snapshot publishes;
        # 2 belong to another reader.
        for i in range(600):
            _insert_residual(db._conn, "Main", old - timedelta(seconds=1000 - i))
        # ``reader_id`` is the key the DELETE uses, so one protected reader and
        # one prunable reader are enough: deleting Branch removes its series.
        _insert_residual(db._conn, "Branch", old + timedelta(seconds=1))

        counts = apply_derived_retention(db._conn, now=NOW, chunk_size=500)

        assert counts["event_groups"] == 2
        assert counts["event_inference_records"] == 2
        assert counts["ha_events_v3"] == 2
        assert counts["reader_residual_series"] == 1
        assert db._conn.execute(
            "SELECT COUNT(*) FROM reader_residual_series WHERE reader_id = 'Main'"
        ).fetchone()[0] == 600
    finally:
        db.close()


def test_nothing_aged_out_skips_protection_scans(tmp_path) -> None:
    """A pass with recent rows must not scan provenance sets or snapshot blobs."""
    db = Database(tmp_path / "recent_only.db")
    try:
        recent = NOW - timedelta(days=1)
        _insert_snapshot(db._conn, "snap-recent", recent)
        _insert_record(db._conn, "rec-recent", recent)
        _insert_ha_event(db._conn, "evt-recent", recent)
        _insert_group(
            db._conn, "grp-recent", 1, status="confirmed", opened_at=recent,
            closed_at=recent + timedelta(seconds=1),
        )
        _insert_residual(db._conn, "Main", recent)

        statements: list[str] = []
        db._conn.set_trace_callback(statements.append)
        try:
            counts = apply_derived_retention(db._conn, now=NOW)
        finally:
            db._conn.set_trace_callback(None)
        assert all(v == 0 for v in counts.values())

        lowered = " ".join(statements).lower()
        assert "distinct previous_record_id" not in lowered, statements
        assert "payload_json" not in lowered, statements
        assert "lower(status)" not in lowered, statements
        # No write transaction is opened when there is nothing to delete.
        assert "begin immediate" not in lowered, statements
    finally:
        db.close()


def test_each_table_prunes_in_its_own_transaction(tmp_path) -> None:
    """Two aged tables produce two short lock-guarded transactions, not one."""
    db = Database(tmp_path / "own_tx.db")
    try:
        old = NOW - timedelta(days=200)
        _insert_snapshot(db._conn, "snap-old", old)
        _insert_snapshot(db._conn, "snap-current", NOW)
        _insert_ha_event(db._conn, "evt-old", old)

        statements: list[str] = []
        db._conn.set_trace_callback(statements.append)
        try:
            counts = apply_derived_retention(db._conn, now=NOW)
        finally:
            db._conn.set_trace_callback(None)

        assert counts["inference_snapshots"] == 1
        assert counts["ha_events_v3"] == 1
        lowered = [s.strip().lower() for s in statements]
        assert lowered.count("begin immediate") == 2, statements
        assert lowered.count("commit") == 2, statements
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# Health probe stays responsive while the job runs
# --------------------------------------------------------------------------- #


def test_prune_derived_does_not_block_ping(tmp_path) -> None:
    """``Database.ping()`` must not wait seconds behind ``_prune_derived``.

    Before the fix, ``_prune_derived`` held the writer lock across the
    quadratic ``_live_group_keys`` loop, so a concurrent ping waited for the
    whole pass.  With 2 000 live groups x 8 revisions the old loop alone takes
    seconds; the fixed pass holds the lock only for short transactions.
    """
    db = Database(tmp_path / "prune_stall.db")
    try:
        old = NOW - timedelta(days=200)
        rows = [
            (
                f"grp-{g}",
                rev,
                "detected",
                _iso(old),
                None,
                "{}",
            )
            for g in range(2000)
            for rev in range(1, 9)
        ]
        with db._lock:
            db._conn.executemany(
                "INSERT INTO event_groups(group_id, revision, status, opened_at, "
                "closed_at, versions_json) VALUES(?,?,?,?,?,?)",
                rows,
            )

        core = object.__new__(EngineCore)
        core.config = EngineConfig(database_path=str(db.path), ha_token="x")
        core.db = db
        core._clock = lambda: NOW

        done = threading.Event()
        errors: list[BaseException] = []

        def run() -> None:
            try:
                core._prune_derived()
            except BaseException as exc:  # noqa: BLE001 - asserted below
                errors.append(exc)
            finally:
                done.set()

        worker = threading.Thread(target=run)
        worker.start()
        worst = 0.0
        while not done.is_set():
            started = time.perf_counter()
            db.ping()
            worst = max(worst, time.perf_counter() - started)
            time.sleep(0.005)
        worker.join(timeout=30.0)

        assert not errors, errors
        assert worst < 0.25, f"ping blocked {worst:.2f}s behind _prune_derived"
    finally:
        db.close()

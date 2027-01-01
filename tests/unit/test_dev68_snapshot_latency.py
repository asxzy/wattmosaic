"""dev.68: /snapshot cold read-layer scan must not walk the whole subject chain.

Failing-first pins for the dev.68 live `/snapshot` latency spikes:

* Every steady publish writes an inference record (``put_record``), bumping the
  estimate-read generation, so the next ``/snapshot`` re-runs
  ``_estimate_read_state`` for every placed subject.  On a live-shaped chain
  the v036 subject index was joined and ordered on ``r.created_at`` (forcing a
  full temp B-tree over the chain) and ``subject_entries_newest_first``
  fetched up to 2000 full rows via ``fetchall()`` even when the newest row was
  already a concrete blocker or a confirmed numeric estimate.
* Ordering on ``s.created_at`` (identical to ``r.created_at`` by
  ``put_record`` and the v036 backfill) avoids the full sort, and the read
  layer streams rows only until the newest entry settles the answer:
  a newest concrete blocker or newest confirmed numeric estimate needs no
  older scan; a generic newest entry streams to the newest confirmed numeric
  row without decoding the rows behind it.
* The read-view JSON stays byte-identical and older databases without the
  v036 subject table keep the JSON1 fallback.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from wattmosaic_engine.api.server import _jsonable
from wattmosaic_engine.contracts import DeviceEstimate
from wattmosaic_engine.storage.database import Database
from wattmosaic_engine.storage.repositories import evidence as evidence_module

from tests.unit.test_estimate_visibility_dev45 import (
    SHARED_REASON,
    T0,
    VT,
    _confirmed_estimate,
    _core,
    _unknown,
)

BURIED = "dev_dev68_buried_numeric"
CONCRETE = "dev_dev68_concrete_newest"
NEWEST_NUMERIC = "dev_dev68_newest_numeric"
MAX_CLOCK = T0 + timedelta(days=1)


def _iso(at: datetime) -> str:
    return at.isoformat().replace("+00:00", "Z")


def _record_json(subject: str, estimate: DeviceEstimate, at: datetime, group: str) -> str:
    return json.dumps(
        {
            "event_group_id": group,
            "event_group_revision": 1,
            "status": "confirmed",
            "device_estimates": [estimate.model_dump(mode="json")],
            "group_estimates": [],
            "unknown_estimates": [],
            "candidates": [],
            "matches": {},
            "residual_w_by_reader": {},
            "versions": VT.model_dump(mode="json"),
            "computed_at": _iso(at),
            "result_id": f"r-{group}",
        }
    )


def _bulk_chain(
    db: Database,
    subject: str,
    *,
    newest: DeviceEstimate,
    newest_at: datetime,
    older_generic: int,
    oldest: DeviceEstimate | None,
    prefix: str,
) -> None:
    """Insert ``older_generic`` rows then newest (and optional oldest) for one subject."""
    records: list[tuple[Any, ...]] = []
    links: list[tuple[str, str, str]] = []

    def add(record_id: str, estimate: DeviceEstimate, at: datetime, group: str) -> None:
        stamp = _iso(at)
        records.append(
            (
                record_id,
                group,
                1,
                None,
                _record_json(subject, estimate, at, group),
                "window_closed",
                stamp,
            )
        )
        links.append((record_id, subject, stamp))

    if oldest is not None:
        add(
            f"rec-{prefix}-oldest",
            oldest,
            T0 - timedelta(hours=1),
            f"grp-{prefix}-oldest",
        )
    generic = _unknown(subject, reason=None)
    for index in range(older_generic):
        at = newest_at - timedelta(seconds=2 * (index + 1))
        add(
            f"rec-{prefix}-g{index:04d}",
            generic,
            at,
            f"grp-{prefix}-g{index:04d}",
        )
    add(f"rec-{prefix}-newest", newest, newest_at, f"grp-{prefix}-newest")
    with db._lock:
        db._conn.executemany(
            "INSERT INTO event_inference_records(record_id, event_group_id, "
            "interpretation_revision, previous_record_id, result_json, reason, created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            records,
        )
        db._conn.executemany(
            "INSERT OR IGNORE INTO event_inference_record_subjects"
            "(record_id, subject_id, created_at) VALUES(?,?,?)",
            links,
        )
    db.invalidate_latest_results()


def _latency_core(tmp_path: Path) -> tuple[Any, Database]:
    core, db = _core(tmp_path, subjects={BURIED: "Buried", CONCRETE: "Concrete", NEWEST_NUMERIC: "Newest"})
    _bulk_chain(
        db,
        BURIED,
        newest=_unknown(BURIED, reason=None),
        newest_at=MAX_CLOCK - timedelta(seconds=3),
        older_generic=300,
        oldest=_confirmed_estimate(BURIED, 21.644),
        prefix="buried",
    )
    _bulk_chain(
        db,
        CONCRETE,
        newest=_unknown(CONCRETE, reason=SHARED_REASON),
        newest_at=MAX_CLOCK - timedelta(seconds=2),
        older_generic=700,
        oldest=_confirmed_estimate(CONCRETE, 80.93),
        prefix="concrete",
    )
    _bulk_chain(
        db,
        NEWEST_NUMERIC,
        newest=_confirmed_estimate(NEWEST_NUMERIC, 12.5),
        newest_at=MAX_CLOCK - timedelta(seconds=1),
        older_generic=600,
        oldest=None,
        prefix="newest",
    )
    return core, db


def _trace(db: Database) -> tuple[list[str], Any]:
    statements: list[str] = []
    original = db._reader

    import contextlib

    @contextlib.contextmanager
    def tracing_reader() -> Any:
        with original() as conn:
            conn.set_trace_callback(statements.append)
            try:
                yield conn
            finally:
                conn.set_trace_callback(None)

    return statements, original, tracing_reader


def test_subject_stream_orders_on_subject_index_created_at(
    tmp_path: Path,
) -> None:
    """Fast path must order on ``s.created_at`` (no full temp sort on r)."""
    core, db = _latency_core(tmp_path)
    try:
        statements, original, tracing_reader = _trace(db)
        db._reader = tracing_reader  # type: ignore[method-assign]
        try:
            db._estimate_read_cache = None
            db._estimate_read_generation = None
            state = core._estimate_read_state()  # noqa: SLF001
        finally:
            db._reader = original  # type: ignore[method-assign]
        joins = [
            sql
            for sql in statements
            if "event_inference_record_subjects" in sql and sql.lstrip().startswith("SELECT r.*")
        ]
        assert joins, "expected subject-index queries"
        assert all("ORDER BY s.created_at DESC" in sql for sql in joins), joins
        assert not any("ORDER BY r.created_at DESC" in sql for sql in joins), joins
        assert state["estimates"][BURIED].point_w == pytest.approx(21.644)
        assert CONCRETE not in state["estimates"]
        assert state["estimates"][NEWEST_NUMERIC].point_w == pytest.approx(12.5)
    finally:
        db.close()


def test_snapshot_skips_older_scan_when_newest_settles_the_read_layer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Concrete or confirmed-numeric newest entries never walk older rows."""
    core, db = _latency_core(tmp_path)
    try:
        scanned: list[str] = []
        original = evidence_module._row_is_confirmed_numeric

        def counting(row: sqlite3.Row, subject: str) -> bool:
            scanned.append(subject)
            return original(row, subject)

        monkeypatch.setattr(evidence_module, "_row_is_confirmed_numeric", counting)
        state = core._estimate_read_state()  # noqa: SLF001
        # Only the generic newest subject walks back to its buried confirmed row.
        assert scanned.count(CONCRETE) == 0
        assert scanned.count(NEWEST_NUMERIC) == 0
        assert 300 <= scanned.count(BURIED) <= 305
        assert state["reasons"][CONCRETE] == SHARED_REASON
        assert state["newest_concrete"][CONCRETE] == SHARED_REASON
        assert state["estimates"][BURIED].point_w == pytest.approx(21.644)
        assert state["estimates"][NEWEST_NUMERIC].point_w == pytest.approx(12.5)
    finally:
        db.close()


def test_snapshot_after_publish_is_equivalent_and_bounded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A write invalidates the read cache; the next read stays bounded and exact."""
    core, db = _latency_core(tmp_path)
    try:
        before = json.dumps(_jsonable(core.snapshot_v3()))
        # Simulate a steady publish bump without changing the fixture rows:
        # the generation changes, forcing a cold estimate-read pass.
        db.invalidate_latest_results()
        scanned: list[str] = []
        original = evidence_module._row_is_confirmed_numeric

        def counting(row: sqlite3.Row, subject: str) -> bool:
            scanned.append(subject)
            return original(row, subject)

        monkeypatch.setattr(evidence_module, "_row_is_confirmed_numeric", counting)
        after = json.dumps(_jsonable(core.snapshot_v3()))
        assert after == before
        assert scanned.count(CONCRETE) == 0
        assert scanned.count(NEWEST_NUMERIC) == 0
        assert 300 <= scanned.count(BURIED) <= 305
    finally:
        db.close()


def test_subject_stream_falls_back_without_subject_table(tmp_path: Path) -> None:
    """Pre-v036 databases keep the JSON1 fallback and the same read view."""
    core, db = _latency_core(tmp_path)
    try:
        expected = json.dumps(_jsonable(core.snapshot_v3()))
        with db._lock:
            db._conn.execute("DROP TABLE event_inference_record_subjects")
        db.invalidate_latest_results()
        state = core._estimate_read_state()  # noqa: SLF001
        assert state["reasons"][CONCRETE] == SHARED_REASON
        assert state["estimates"][BURIED].point_w == pytest.approx(21.644)
        assert state["estimates"][NEWEST_NUMERIC].point_w == pytest.approx(12.5)
        db.invalidate_latest_results()
        assert json.dumps(_jsonable(core.snapshot_v3())) == expected
    finally:
        db.close()


def test_subject_entries_without_need_confirmed_keeps_two_entry_contract(
    tmp_path: Path,
) -> None:
    """Direct callers still get ``[confirmed, newest]`` oldest-first."""
    core, db = _latency_core(tmp_path)
    try:
        entries = db.repos.evidence.subject_entries_newest_first(CONCRETE)
        assert len(entries) == 2
        assert entries[0]["point_w"] == pytest.approx(80.93)
        assert entries[-1]["unavailable_reason"] == SHARED_REASON
    finally:
        db.close()

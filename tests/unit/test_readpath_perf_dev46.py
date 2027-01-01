"""dev.46: bounded read paths (diagnostics, device detail, matrix cell drill).

Failing-first pins for three live 0.3.0-dev.45 read-path stalls:

1. ``GET /diagnostics`` ran synchronously on the asyncio loop and re-ran the
   whole-file ``PRAGMA integrity_check`` (15.3 s on a 2.95 GB database),
   blocking ``/health``.  Diagnostics must run off the event loop, reuse the
   startup integrity verdict instead of rescanning, and keep its payload shape
   (including the full storage-health table registry).
2. ``GET /devices/{toilet}`` (7.2 s) built a full read entry for every stored
   row of every placed subject (JSON decode + scene scan + reinterpretation +
   confidence dump), although the read layer only needs the newest row's
   reason and the newest confirmed numeric row; and it ran per-device HA
   toggle queries for every known-unplaced device even though the estimate
   shape does not carry toggle counts.
3. ``GET /matrix/cells/{dock-mop}/{reader}`` (3.7 s, 8k history rows) re-read
   and re-decoded the whole append-only history on every request and rebuilt
   the matrix service/trees/placement set each time.  Repeats must hit a cache
   invalidated by cell writes, a mapping-version change and a database reset.
"""

from __future__ import annotations

import asyncio
import json
import time
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from wattmosaic_engine.api.server import API_PREFIX, FACADE_KEY
from wattmosaic_engine.config.settings import EngineConfig
from wattmosaic_engine.contracts import (
    ConfidenceVectorV3,
    DeviceEstimate,
    EdgeEvidence,
    EdgeLifecycleV3,
    EndpointConfigRevision,
    EstimateStatus,
    HaEntityLink,
    IdentifiabilityStatus,
    InferenceMethod,
    MappingEdge,
    MeasurementEndpoint,
    Observability,
    PhysicalDevice,
    VersionTriple,
)
from wattmosaic_engine.diagnostics.report import collect_diagnostics
from wattmosaic_engine.main import EngineCore
from wattmosaic_engine.storage.database import Database
from wattmosaic_engine.storage.repositories import evidence as evidence_module

from tests.unit.test_estimate_visibility_dev45 import (
    SHOWER,
    T0,
    _confirmed_estimate,
    _core,
    _snapshot,
)

VT = VersionTriple(
    topology_version_id="topo-46", mapping_version_id="map-46", model_set_id="mset-46"
)
DOCK = "dev_000"
DOCK_READER = "main"


def _request(app: web.Application, method: str, path: str) -> web.Request:
    return make_mocked_request(method, f"{API_PREFIX}{path}", app=app)


# --------------------------------------------------------------------------- #
# 1. Diagnostics: off the event loop, cached integrity, bounded storage scan.
# --------------------------------------------------------------------------- #


def test_diagnostics_routes_run_facade_off_event_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    core, db = _core(tmp_path, subjects={SHOWER: "Shower"})
    try:
        seen: list[Any] = []

        async def fake_to_thread(fn: Any, *args: Any, **kwargs: Any) -> Any:
            seen.append(fn)
            return fn(*args, **kwargs)

        monkeypatch.setattr(
            "wattmosaic_engine.api.routes.diagnostics.asyncio.to_thread", fake_to_thread
        )
        app = web.Application()
        app[FACADE_KEY] = core
        from wattmosaic_engine.api.routes import diagnostics as routes

        quality = asyncio.run(routes.quality(_request(app, "GET", "/quality")))
        assert quality.status == 200
        report = asyncio.run(routes.diagnostics(_request(app, "GET", "/diagnostics")))
        assert report.status == 200
        assert seen == [core.quality, core.diagnostics]
    finally:
        db.close()


def test_health_responds_while_diagnostics_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A slow /diagnostics must not block /health on the event loop."""
    core, db = _core(tmp_path, subjects={SHOWER: "Shower"})
    try:
        original = core.diagnostics

        def slow_diagnostics() -> dict[str, Any]:
            time.sleep(0.3)
            return original()

        monkeypatch.setattr(core, "diagnostics", slow_diagnostics)
        app = web.Application()
        app[FACADE_KEY] = core
        from wattmosaic_engine.api.routes import diagnostics as diag_routes
        from wattmosaic_engine.api.routes import health as health_routes

        async def scenario() -> None:
            diag_request = _request(app, "GET", "/diagnostics")
            health_request = _request(app, "GET", "/health")
            diag_task = asyncio.create_task(diag_routes.diagnostics(diag_request))
            await asyncio.sleep(0.05)
            started = time.perf_counter()
            health = await asyncio.wait_for(
                health_routes.health(health_request), timeout=0.25
            )
            elapsed = time.perf_counter() - started
            assert health.status == 200
            assert elapsed < 0.2, f"/health waited {elapsed:.3f}s on /diagnostics"
            assert not diag_task.done(), "/diagnostics blocked the event loop"
            response = await diag_task
            assert response.status == 200

        asyncio.run(scenario())
    finally:
        db.close()


def test_diagnostics_reuses_startup_integrity_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The whole-file pragma runs once at startup, not on every /diagnostics."""
    core, db = _core(tmp_path, subjects={SHOWER: "Shower"})
    try:
        calls: list[int] = []
        original = db.integrity_check

        def counting() -> dict[str, Any]:
            calls.append(1)
            return original()

        monkeypatch.setattr(db, "integrity_check", counting)
        verdict = core.verify_integrity()
        assert calls == [1]
        report = core.diagnostics()
        assert calls == [1], "diagnostics must reuse the startup integrity verdict"
        assert report["database"]["integrity"] == verdict
        assert report["database"]["healthy"] is True
        assert report["database"]["schema_current"] is True
        # The public payload shape is unchanged.
        assert set(report["database"]) == {
            "available",
            "healthy",
            "integrity",
            "stats",
            "schema_current",
        }
    finally:
        db.close()


def test_diagnostics_without_core_still_reports_integrity(
    tmp_path: Path,
) -> None:
    """Direct report callers (no core) keep the full database section."""
    db = Database(tmp_path / "direct.db")
    try:
        report = collect_diagnostics(config=None, database=db, core=None, now=T0)
        integrity = report["database"]["integrity"]
        assert integrity["integrity"] == "ok"
        assert integrity["schema_version"] == integrity["latest_schema_version"]
        assert report["database"]["healthy"] is True
        from wattmosaic_engine.storage.tiers import table_tiers

        assert set(report["storage_health"]) == {name for name, _tier in table_tiers()}
    finally:
        db.close()


def test_storage_health_reads_through_reader_connection(tmp_path: Path) -> None:
    """Storage health must not hold the writer lock across every table scan."""
    db = Database(tmp_path / "storage_reader.db")
    try:
        # If the writer connection is busy, a reader-connection health scan
        # still completes (SQLite WAL readers do not block on the writer).
        holder_ready = asyncio.Event()

        def hold_lock() -> None:
            with db._lock:
                time.sleep(0.35)

        async def scenario() -> None:
            task = asyncio.to_thread(hold_lock)
            await asyncio.sleep(0.05)
            holder_ready.set()
            started = time.perf_counter()
            report = await asyncio.to_thread(
                collect_diagnostics, config=None, database=db, core=None, now=T0
            )
            elapsed = time.perf_counter() - started
            await task
            assert elapsed < 0.25, f"storage health waited on writer lock {elapsed:.3f}s"
            assert "storage_health" in report

        asyncio.run(scenario())
    finally:
        db.close()


def test_diagnostics_on_large_synthetic_db_avoids_whole_file_rescan(
    tmp_path: Path,
) -> None:
    """Synthetic 40k-record / 200-subject DB: no pragma rescan, < 2 s."""
    core, db = _diagnostics_fixture(tmp_path)
    try:
        core.verify_integrity()
        statements: list[str] = []
        db._conn.set_trace_callback(statements.append)
        try:
            started = time.perf_counter()
            report = core.diagnostics()
            elapsed = time.perf_counter() - started
        finally:
            db._conn.set_trace_callback(None)
        joined = " ".join(statements).lower()
        assert "integrity_check" not in joined and "quick_check" not in joined
        assert elapsed < 2.0, f"diagnostics took {elapsed:.3f}s"
        # Payload keys stay identical.
        for key in (
            "engine_health",
            "home_assistant",
            "channels",
            "aligner",
            "models",
            "inference_quality",
            "database",
            "storage_health",
            "errors",
            "configuration",
            "runtime",
            "learning",
            "inference_backend",
            "ok",
            "error_limit",
        ):
            assert key in report, key
        assert report["database"]["healthy"] is True
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# 2. Device detail: newest reason + newest confirmed numeric only.
# --------------------------------------------------------------------------- #


def _diagnostics_fixture(tmp_path: Path) -> tuple[EngineCore, Database]:
    """A 200-subject / 40k-record engine shaped like the live install."""
    path = tmp_path / "large.db"
    db = Database(path)
    core = EngineCore(
        EngineConfig(database_path=str(path), ha_token="x", learning_enabled=False),
        db,
        clock=lambda: T0,
    )
    core._wire_v3_services()  # noqa: SLF001
    for endpoint_id, scope in (("main", "panel_feed"), ("lights", "circuit")):
        db.repos.entities.upsert_endpoint(
            MeasurementEndpoint(
                endpoint_id=endpoint_id,
                kind="ct",
                entity_id=f"sensor.{endpoint_id}",
                display_name=endpoint_id,
                scope=scope,
                scope_status="confirmed",
                enabled=True,
                created_at=T0,
            ).model_dump(mode="json")
        )
        db.repos.entities.append_endpoint_revision(
            EndpointConfigRevision(
                endpoint_id=endpoint_id,
                revision=1,
                valid_from=T0,
                phase="unknown",
                polarity="normal",
                multiplier=1.0,
                calibration_version="d",
                measurement_type="instantaneous",
                declared_by="discovery",
            )
        )
    subjects = [f"dev_{i:03d}" for i in range(200)]
    for subject in subjects:
        db.repos.entities.upsert_device(
            PhysicalDevice(device_id=subject, name=subject, origin="ha_device", created_at=T0)
        )
    for i in range(160):
        subject = subjects[i]
        db.repos.entities.add_entity_link(
            HaEntityLink(
                entity_id=f"switch.{subject}",
                target_kind="device",
                target_id=subject,
                role="load_state",
                valid_from=T0,
                declared_by="discovery",
            )
        )
    edges = [
        MappingEdge(
            mapping_edge_id=f"m::{s}->lights",
            subject_kind="device",
            subject_id=s,
            endpoint_id="lights",
            observability=Observability.INFERRED,
            lifecycle=EdgeLifecycleV3.CANDIDATE,
            declared_by="user",
            evidence=EdgeEvidence(support=2),
            valid_from=T0 - timedelta(days=1),
        )
        for s in subjects[:40]
    ]
    versions = core._v3_topology_service().versions  # noqa: SLF001
    mvid = versions.propose_mapping(edges, None)
    versions.promote_mapping(mvid, "seed")
    core.snapshot_assembler.restore(_snapshot([]))
    base = T0 - timedelta(days=30)

    def payload(subject: str, point: float | None, *, unknown: bool) -> str:
        if point is not None:
            estimate = _confirmed_estimate(subject, point)
        else:
            estimate = DeviceEstimate(
                subject_kind="device",
                subject_id=subject,
                point_w=None,
                bounds={"lower_w": 0.0, "upper_w": None, "basis": "non_negativity"},
                status=EstimateStatus.UNKNOWN,
                identifiability=IdentifiabilityStatus.INSUFFICIENT_EVIDENCE,
                method=InferenceMethod.NONE,
                confidence=ConfidenceVectorV3(),
                source_reader_ids=["lights"],
                evidence_refs=[],
                versions=VT,
                updated_at=T0,
                unavailable_reason="shared_ct_mapping_unconfirmed" if unknown else None,
            )
        return json.dumps(
            {
                "event_group_id": f"g-{subject}",
                "event_group_revision": 1,
                "status": "confirmed",
                "device_estimates": [estimate.model_dump(mode="json")],
                "group_estimates": [],
                "unknown_estimates": [],
                "candidates": [],
                "matches": {},
                "residual_w_by_reader": {},
                "versions": VT.model_dump(mode="json"),
                "computed_at": T0.isoformat(),
                "result_id": f"r-{subject}",
            }
        )

    records: list[tuple[Any, ...]] = []
    subject_rows: list[tuple[str, str, str]] = []
    for index in range(40000):
        if index < 300:
            subject, point, unknown = DOCK, None, True
        else:
            subject = subjects[index % 200]
            point = 20.0 if index % 50 == 0 and subject != DOCK else None
            unknown = point is None
        created = (base + timedelta(seconds=index)).isoformat()
        record_id = f"rec-{index:06d}"
        records.append(
            (
                record_id,
                f"grp-{index:06d}",
                1,
                None,
                payload(subject, point, unknown=unknown),
                "window_closed",
                created,
            )
        )
        subject_rows.append((record_id, subject, created))
    confirmed_at = (base - timedelta(days=2)).isoformat()
    records.append(
        (
            "rec-confirmed-0",
            "grp-conf-0",
            1,
            None,
            payload(DOCK, 6.8875, unknown=False),
            "window_closed",
            confirmed_at,
        )
    )
    subject_rows.append(("rec-confirmed-0", DOCK, confirmed_at))
    with db._lock:
        db._conn.execute("BEGIN")
        db._conn.executemany(
            "INSERT INTO event_inference_records(record_id, event_group_id, "
            "interpretation_revision, previous_record_id, result_json, reason, created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            records,
        )
        db._conn.executemany(
            "INSERT OR IGNORE INTO event_inference_record_subjects(record_id, subject_id, created_at) "
            "VALUES(?,?,?)",
            subject_rows,
        )
        db._conn.execute("COMMIT")
    db._write_generation += 1
    return core, db


def test_toilet_shaped_device_detail_is_fast_and_decodes_bounded_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Dev.65 Rule A: the 300 newer concrete shared-CT rows block the older number.

    The row shape pinned here is a concrete placeholder
    (``shared_ct_mapping_unconfirmed``), so the read view is now an honest
    placeholder instead of the older 6.8875 W; the bounded-decode performance
    contract is unchanged and the numeric value is asserted on a fixture with
    generic newer rows in the sibling test below.
    """
    core, db = _diagnostics_fixture(tmp_path)
    try:
        entries: list[str] = []
        original = evidence_module.EvidenceRepository._device_record_entry

        def counting(*args: Any, **kwargs: Any) -> Any:
            entries.append("x")
            return original(*args, **kwargs)

        monkeypatch.setattr(
            evidence_module.EvidenceRepository, "_device_record_entry", staticmethod(counting)
        )
        started = time.perf_counter()
        toilet = core.device_v3(DOCK)
        elapsed = time.perf_counter() - started
        assert toilet.point_w is None
        assert toilet.unavailable_reason == "shared_ct_mapping_unconfirmed"
        assert elapsed < 1.0, f"device_v3 took {elapsed:.3f}s"
        # One newest entry per placed subject (40), plus one confirmed entry for
        # the dock subject; never one entry per scanned row (~8k).
        assert len(entries) <= 60, f"built {len(entries)} full stored entries"
        # The scan stops at the newest confirmed numeric row: the 300 newer
        # non-numeric rows for the dock subject are never decoded.
        assert len(entries) == len(core._placed_subjects()) + 1
    finally:
        db.close()


def test_unplaced_devices_skip_toggle_queries_on_estimate_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``/devices`` must not run one HA-event query per unplaced device."""
    core, db = _diagnostics_fixture(tmp_path)
    try:
        toggle_queries: list[int] = []
        original = db.repos.evidence.ha_events_for_entities

        def counting(entity_ids: Any, *, limit: int = 20) -> Any:
            toggle_queries.append(len(list(entity_ids)))
            return original(entity_ids, limit=limit)

        monkeypatch.setattr(db.repos.evidence, "ha_events_for_entities", counting)
        rows = core.devices_v3()
        assert len(rows) >= 160
        assert toggle_queries == [], (
            f"estimate paths ran {len(toggle_queries)} per-device toggle queries"
        )
        # The explicit unplaced-device listing still carries toggle counts.
        unplaced = core._unplaced_devices()  # noqa: SLF001
        assert unplaced and all("recent_toggles" in row for row in unplaced)
        assert len(toggle_queries) == len(unplaced)
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# 3. Matrix cell drill: cached decoded history with explicit invalidation.
# --------------------------------------------------------------------------- #


def _matrix_core(tmp_path: Path) -> tuple[EngineCore, Database]:
    path = tmp_path / "matrix_drill.db"
    db = Database(path)
    core = EngineCore(
        EngineConfig(database_path=str(path), ha_token="x", learning_enabled=False),
        db,
        clock=lambda: T0,
    )
    with db._lock:
        db._conn.execute(
            "INSERT OR IGNORE INTO mapping_versions(version_id, number, status, "
            "mapping_edge_ids_json, created_at, digest) VALUES (?, ?, 'active', '[]', ?, ?)",
            ("map-1", 1, T0.isoformat(), "digest"),
        )
    return core, db


def _seed_dock_history(db: Database, rows: int = 8000) -> None:
    from wattmosaic_engine.storage.repositories.mapping import (
        _CELL_COLUMNS,
        _cell_fields,
    )

    from tests.integration.test_matrix_api import _make_cell

    columns = (*_CELL_COLUMNS, "mapping_version_id", "valid_from", "valid_until")
    with db._lock:
        db._conn.execute("BEGIN")
        for index in range(rows):
            at = T0 + timedelta(seconds=index)
            cell = _make_cell(DOCK, DOCK_READER, power_w=float(index), at=at)
            fields = _cell_fields(cell, at.isoformat(), "map-1")
            db._conn.execute(
                f"INSERT INTO matrix_cell_versions({', '.join(columns)}) "
                f"VALUES({', '.join('?' for _ in columns)})",
                tuple(fields[name] for name in _CELL_COLUMNS)
                + ("map-1", fields["valid_from"], None),
            )
        db._conn.execute("COMMIT")
    # Also seed the current cell so a single row is live.
    from tests.integration.test_matrix_api import _make_cell

    db.repos.mapping.upsert_cells(
        [_make_cell(DOCK, DOCK_READER, power_w=7999.0, at=T0 + timedelta(seconds=rows))],
        mapping_version_id="map-1",
        at=T0 + timedelta(seconds=rows),
    )


def _count_reads(db: Database, fn: Any) -> tuple[Any, list[str]]:
    statements: list[str] = []
    original_reader = db._reader
    import contextlib

    @contextlib.contextmanager
    def tracing_reader() -> Any:
        with original_reader() as conn:
            conn.set_trace_callback(statements.append)
            try:
                yield conn
            finally:
                conn.set_trace_callback(None)

    db._reader = tracing_reader  # type: ignore[method-assign]
    try:
        return fn(), [s for s in statements if "matrix_cell" in s.lower()]
    finally:
        db._reader = original_reader  # type: ignore[method-assign]


def test_dock_mop_cell_detail_is_fast_and_cached(tmp_path: Path) -> None:
    core, db = _matrix_core(tmp_path)
    try:
        _seed_dock_history(db)
        started = time.perf_counter()
        first, first_reads = _count_reads(
            db, lambda: core.matrix_cell_detail(DOCK, DOCK_READER)
        )
        first_elapsed = time.perf_counter() - started
        # dev.48: the serialized drill is bounded to the newest 50 history rows
        # and reports the full stored history count additively.
        assert len(first.mapping_history) == 50
        assert first.mapping_history_total == 8001
        assert len(first.mapping_history[-1].row_id) > 0
        assert len(first.model_dump_json().encode("utf-8")) < 1_000_000
        assert first.cell.power.estimated_power_w == pytest.approx(7999.0)
        assert first_elapsed < 1.0, f"first cell detail took {first_elapsed:.3f}s"
        assert len(first_reads) <= 4, f"history read fanned out: {len(first_reads)}"

        started = time.perf_counter()
        second, second_reads = _count_reads(
            db, lambda: core.matrix_cell_detail(DOCK, DOCK_READER)
        )
        repeat_elapsed = time.perf_counter() - started
        assert second.cell == first.cell
        assert len(second.mapping_history) == len(first.mapping_history)
        assert repeat_elapsed < 0.15, f"repeat cell detail took {repeat_elapsed:.3f}s"
        hist_reads = [s for s in second_reads if "matrix_cell_versions" in s.lower()]
        assert hist_reads == [], f"repeat re-read cell history: {hist_reads}"
    finally:
        db.close()


def test_cell_detail_cache_invalidates_on_cell_write_and_remove(tmp_path: Path) -> None:
    from tests.integration.test_matrix_api import _make_cell

    core, db = _matrix_core(tmp_path)
    try:
        db.repos.mapping.upsert_cells(
            [_make_cell(DOCK, DOCK_READER, power_w=10.0, at=T0)], mapping_version_id="map-1"
        )
        first = core.matrix_cell_detail(DOCK, DOCK_READER)
        assert first.cell.power.estimated_power_w == pytest.approx(10.0)
        assert len(first.mapping_history) == 1

        db.repos.mapping.upsert_cells(
            [_make_cell(DOCK, DOCK_READER, power_w=25.0, at=T0 + timedelta(minutes=1))],
            mapping_version_id="map-1",
        )
        second = core.matrix_cell_detail(DOCK, DOCK_READER)
        assert second.cell.power.estimated_power_w == pytest.approx(25.0)
        assert len(second.mapping_history) == 2

        # Removal clears the current cell; history stays authoritative.
        db.repos.mapping.remove_cells([("device", DOCK, DOCK_READER)])
        removed = core.matrix_cell_detail(DOCK, DOCK_READER)
        assert removed.cell.power.estimated_power_w == pytest.approx(25.0)
        assert len(removed.mapping_history) == 2

        # A database reset drops the cache along with the rows.
        db.reset()
        fresh = core.matrix_cell_detail(DOCK, DOCK_READER)
        assert fresh.cell.power.estimated_power_w is None
        assert fresh.mapping_history == []
    finally:
        db.close()

def test_cell_detail_cache_invalidates_on_mapping_version_change(tmp_path: Path) -> None:
    """A new active mapping version must not reuse the old built service."""
    from tests.integration.test_matrix_api import _make_cell

    core, db = _matrix_core(tmp_path)
    try:
        db.repos.mapping.upsert_cells(
            [_make_cell(DOCK, DOCK_READER, power_w=10.0, at=T0)], mapping_version_id="map-1"
        )
        first = core.matrix_cell_detail(DOCK, DOCK_READER)
        assert first.cell.power.estimated_power_w == pytest.approx(10.0)
        first_service = core._matrix_service()
        assert first_service._mapping_version_id == "map-1"

        with db._lock:
            db._conn.execute(
                "UPDATE mapping_versions SET status='superseded' WHERE version_id='map-1'"
            )
            db._conn.execute(
                "INSERT INTO mapping_versions(version_id, number, status, "
                "mapping_edge_ids_json, created_at, digest) VALUES (?, ?, 'active', '[]', ?, ?)",
                ("map-2", 2, (T0 + timedelta(minutes=1)).isoformat(), "digest-2"),
            )
        changed = core.matrix_cell_detail(DOCK, DOCK_READER)
        changed_service = core._matrix_service()
        assert changed_service._mapping_version_id == "map-2"
        assert changed_service is not first_service
        assert changed.cell.provenance.mapping_version_id == "map-1"
        assert len(changed.mapping_history) == 1

        db.repos.mapping.upsert_cells(
            [_make_cell(DOCK, DOCK_READER, power_w=25.0, at=T0 + timedelta(minutes=2))],
            mapping_version_id="map-2",
        )
        fresh = core.matrix_cell_detail(DOCK, DOCK_READER)
        assert fresh.cell.power.estimated_power_w == pytest.approx(25.0)
        assert len(fresh.mapping_history) == 2
        assert core._matrix_service()._mapping_version_id == "map-2"
    finally:
        db.close()


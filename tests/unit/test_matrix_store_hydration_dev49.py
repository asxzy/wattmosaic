"""dev.49 item 2: ``MatrixStore`` hydrates its current cells from storage.

A restarted engine builds a fresh ``MatrixStore`` over the still-populated
mapping repository.  Before dev.49 its ``_cells`` started empty, so the first
write after boot saw ``previous=None`` and stamped a brand-new
``mapping.valid_from`` even though the mapping block never changed.  The store
now loads only the persisted *current* cells (never the append-only history)
read-only, without writing anything or bumping a version/generation.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from wattmosaic_engine.contracts import (
    CellEvents,
    CellMapping,
    CellPower,
    CellProvenance,
    CellTimestamps,
    CellVisual,
    ConfidenceVectorV3,
    EdgeLifecycleV3,
    EstimateStatus,
    IdentifiabilityStatus,
    MappingCell,
    MappingStatus,
    Observability,
    VersionTriple,
)
from wattmosaic_engine.mapping import CellEventsV3, MatrixStore, MatrixUpdater
from wattmosaic_engine.storage.database import Database

from tests.unit.test_mapping_projection_lifecycle import (
    T0,
    _edge,
    _estimate,
    _operator,
    _result,
)

T1 = T0 + timedelta(hours=1)
T2 = T0 + timedelta(hours=2)
KEY = ("device", "lamp-a", "lights_ct1")
VT = VersionTriple(
    topology_version_id="topo-1", mapping_version_id="map-1", model_set_id="mset-1"
)


def _db(tmp_path: Path) -> Database:
    db = Database(tmp_path / "hydration.db")
    with db._lock:  # noqa: SLF001 - seed the active mapping version
        db._conn.execute(  # noqa: SLF001
            "INSERT OR IGNORE INTO mapping_versions(version_id, number, status, "
            "mapping_edge_ids_json, created_at, digest) VALUES (?, ?, 'active', '[]', ?, ?)",
            ("map-1", 1, T0.isoformat(), "digest"),
        )
    return db


def _cell(
    at: datetime,
    *,
    point: float = 10.0,
    status: MappingStatus = MappingStatus.CONFIRMED,
    observability: Observability = Observability.DIRECT,
    relation: str | None = "direct_endpoint",
    group_id: str | None = None,
    valid_from: datetime | None = None,
    valid_until: datetime | None = None,
) -> MappingCell:
    start = valid_from or at
    return MappingCell(
        row_kind="device",
        row_id="lamp-a",
        reader_id="lights_ct1",
        mapping=CellMapping(
            observability=observability,
            relation_type=relation,
            mapping_status=status,
            valid_from=start,
            valid_until=valid_until,
        ),
        power=CellPower(
            measurement_status=EstimateStatus.ESTIMATED, estimated_power_w=point
        ),
        identifiability=IdentifiabilityStatus.IDENTIFIABLE,
        group_id=group_id,
        event_association=CellEventsV3(
            matched_event_count=2,
            confirmed_match_count=1,
            last_matched_at=start,
            independent_event_count=1,
            matched_event_ids=("evt-1",),
        ),
        confidence=ConfidenceVectorV3(measurement_quality=0.9, event_association=0.2),
        provenance=CellProvenance(
            topology_version_id="topo-1",
            mapping_version_id="map-1",
            model_version_id="mset-1",
        ),
        timestamps=CellTimestamps(
            first_observed_at=start, last_observed_at=start, updated_at=start
        ),
        visual=CellVisual.CONFIRMED_INFERRED,
    )


def _store1_writes(
    db: Database, at: datetime = T0, **kwargs: Any
) -> MatrixStore:
    store = MatrixStore(repo=db.repos.mapping, clock=lambda: at)
    store.apply_cells([_cell(at, **kwargs)], at=at)
    return store


def test_restart_keeps_valid_from_when_mapping_block_is_unchanged(tmp_path: Path) -> None:
    db = _db(tmp_path)
    try:
        _store1_writes(db, T0, valid_from=T0, valid_until=T2)

        # Restart: a brand-new store over the same still-populated repository.
        restarted = MatrixStore(repo=db.repos.mapping, clock=lambda: T2)
        assert KEY in restarted._cells
        hydrated = restarted.cell(KEY)
        assert hydrated.mapping.valid_from == T0
        assert hydrated.mapping.valid_until == T2
        assert hydrated.power.estimated_power_w == 10.0
        # v3 event association survives hydration.
        assert hydrated.event_association.independent_event_count == 1

        restarted.apply_cells(
            [_cell(T2, point=25.0, valid_from=T2)], at=T2
        )
        current = restarted.cell(KEY)
        assert current.mapping.valid_from == T0
        assert current.mapping.valid_until == T2
        assert current.power.estimated_power_w == 25.0
        assert current.timestamps.updated_at == T2
    finally:
        db.close()


def test_changed_mapping_block_after_restart_takes_the_new_stamp(tmp_path: Path) -> None:
    cases = {
        "status": {"status": MappingStatus.PROVISIONAL},
        "observability": {"observability": Observability.INFERRED},
        "relation": {"relation": "contains"},
        "group": {"group_id": "grp-1"},
    }
    for name, changes in cases.items():
        db = _db(tmp_path / name)
        try:
            _store1_writes(db, T0, valid_from=T0)
            restarted = MatrixStore(repo=db.repos.mapping, clock=lambda: T2)
            restarted.apply_cells(
                [_cell(T2, point=25.0, valid_from=T2, **changes)], at=T2
            )
            current = restarted.cell(KEY)
            assert current.mapping.valid_from == T2, name
            assert current.power.estimated_power_w == 25.0, name
        finally:
            db.close()


def test_apply_samples_after_restart_keeps_valid_from(tmp_path: Path) -> None:
    db = _db(tmp_path)
    try:
        _store1_writes(db, T0, valid_from=T0)
        restarted = MatrixStore(repo=db.repos.mapping, clock=lambda: T2)
        restarted.apply_samples(KEY, n=3, power_w=42.0, at=T2)
        current = restarted.cell(KEY)
        assert current.mapping.valid_from == T0
        assert current.power.estimated_power_w == 42.0
        # The hydrated sample/event counts seed the new observation.
        assert current.event_association.independent_event_count == 1
    finally:
        db.close()


def test_empty_repo_hydration_is_a_noop(tmp_path: Path) -> None:
    db = _db(tmp_path)
    try:
        before = int(getattr(db, "_matrix_cell_generation", 0))
        store = MatrixStore(repo=db.repos.mapping, clock=lambda: T0)
        assert store._cells == {}
        assert store.cells() == []
        assert int(getattr(db, "_matrix_cell_generation", 0)) == before
    finally:
        db.close()


def test_hydration_reads_only_current_cells_and_never_writes(tmp_path: Path) -> None:
    db = _db(tmp_path)
    try:
        _store1_writes(db, T0, valid_from=T0)
        # Append more history rows for the same current cell.
        writer = MatrixStore(repo=db.repos.mapping, clock=lambda: T1)
        writer.apply_cells([_cell(T1, point=11.0, valid_from=T0)], at=T1)
        generation = int(getattr(db, "_matrix_cell_generation", 0))

        statements: list[str] = []
        original_reader = db._reader  # noqa: SLF001
        import contextlib

        @contextlib.contextmanager
        def tracing_reader() -> Any:
            with original_reader() as conn:
                conn.set_trace_callback(statements.append)
                try:
                    yield conn
                finally:
                    conn.set_trace_callback(None)

        db._reader = tracing_reader  # type: ignore[method-assign]  # noqa: SLF001
        try:
            restarted = MatrixStore(repo=db.repos.mapping, clock=lambda: T2)
        finally:
            db._reader = original_reader  # type: ignore[method-assign]  # noqa: SLF001

        matrix_reads = [s for s in statements if "matrix_cell" in s.lower()]
        # Current cells only: one SELECT over matrix_cells, never the full
        # append-only history table.
        assert matrix_reads, "hydration did not read persisted current cells"
        assert all("matrix_cell_versions" not in s.lower() for s in matrix_reads), matrix_reads
        assert any("matrix_cells" in s.lower() for s in matrix_reads)
        # It loaded the current row (point 11), not every history row.
        assert restarted.cell(KEY).power.estimated_power_w == 11.0
        # No writes and no generation bump on construction.
        dml = ("INSERT ", "UPDATE ", "DELETE ", "REPLACE ", "BEGIN IMMEDIATE")
        assert not any(
            s.strip().upper().startswith(word) for s in statements for word in dml
        ), statements
        assert int(getattr(db, "_matrix_cell_generation", 0)) == generation
    finally:
        db.close()


def test_updater_stable_mapping_window_sees_hydrated_cell(tmp_path: Path) -> None:
    db = _db(tmp_path)
    try:
        edges = [_edge("lamp-a", "lights_ct1", EdgeLifecycleV3.CONFIRMED)]
        operator = _operator(edges)
        first = MatrixStore(repo=db.repos.mapping, clock=lambda: T0)
        MatrixUpdater(first, clock=lambda: T0).apply(
            _result([_estimate("lamp-a", 45.0)]).model_copy(
                update={"computed_at": T0}
            ),
            operator,
        )
        assert first.cell(KEY).mapping.valid_from == T0

        # Restart: new store + updater over the same repository.
        restarted = MatrixStore(repo=db.repos.mapping, clock=lambda: T2)
        MatrixUpdater(restarted, clock=lambda: T2).apply(
            _result([_estimate("lamp-a", 60.0)]).model_copy(
                update={"computed_at": T2}
            ),
            operator,
        )
        current = restarted.cell(KEY)
        assert current.mapping.valid_from == T0
        assert current.power.estimated_power_w == 60.0
        assert current.timestamps.updated_at == T2
    finally:
        db.close()

"""dev.49 item 3: ``cell_detail`` is bounded in SQL, not only in payload.

Live dev.48 still read and decoded the *entire* append-only history of one
cell on every ``GET /matrix/cells/{row}/{reader}`` (dock_mop: 8k+ rows, 1.8k
status contradictions) before slicing the newest 50 / 200, taking ~2.3 s.  The
SQLite source now reads only the bounded newest rows, counts/limits the
contradictions via the cell's index, and reports the same totals; payload
shape and values are identical to the full-history computation.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from wattmosaic_engine.contracts import (
    CellDetail,
    CellEvents,
    CellMapping,
    CellPower,
    CellProvenance,
    CellTimestamps,
    CellVisual,
    ConfidenceVectorV3,
    EstimateStatus,
    IdentifiabilityStatus,
    MappingCell,
    MappingStatus,
    Observability,
    VersionTriple,
)
from wattmosaic_engine.mapping.service import (
    CONTRADICTIONS_LIMIT,
    MAPPING_HISTORY_LIMIT,
    MatrixService,
    SqliteCellSource,
)
from wattmosaic_engine.storage.database import Database
from wattmosaic_engine.storage.repositories.mapping import _CELL_COLUMNS, _cell_fields

T0 = datetime(2026, 12, 29, 18, 0, tzinfo=UTC)
VT = VersionTriple(
    topology_version_id="topo-1", mapping_version_id="map-1", model_set_id="mset-1"
)
ROW = "dev_dock"
READER = "main"
HISTORY_ROWS = 8200
CONTRADICTING_HEAD = 1800


def _cell(
    index: int,
    *,
    status: MappingStatus,
    at: datetime | None = None,
) -> MappingCell:
    stamp = at or (T0 + timedelta(seconds=index))
    return MappingCell(
        row_kind="device",
        row_id=ROW,
        reader_id=READER,
        mapping=CellMapping(
            observability=Observability.DIRECT,
            relation_type=None,
            mapping_status=status,
            valid_from=T0,
        ),
        power=CellPower(
            measurement_status=EstimateStatus.ESTIMATED,
            estimated_power_w=float(index),
        ),
        identifiability=IdentifiabilityStatus.IDENTIFIABLE,
        event_association=CellEvents(matched_event_count=1, confirmed_match_count=1),
        confidence=ConfidenceVectorV3(measurement_quality=0.9),
        provenance=CellProvenance(
            topology_version_id="topo-1",
            mapping_version_id="map-1",
            model_version_id="mset-1",
        ),
        timestamps=CellTimestamps(
            first_observed_at=stamp, last_observed_at=stamp, updated_at=stamp
        ),
        visual=CellVisual.CONFIRMED_INFERRED,
    )


def _seed_heavy(db: Database) -> None:
    """8200 history rows: 1800 CONFIRMED head, 6400 PROVISIONAL tail.

    The final row is PROVISIONAL, so the contradiction scan compares every
    earlier row against the latest cell's ``mapping_status``: the 1800
    CONFIRMED rows are contradictions and the 6400 PROVISIONAL rows are not.
    """
    with db._lock:  # noqa: SLF001 - seed active mapping version
        db._conn.execute(  # noqa: SLF001
            "INSERT OR IGNORE INTO mapping_versions(version_id, number, status, "
            "mapping_edge_ids_json, created_at, digest) VALUES (?, ?, 'active', '[]', ?, ?)",
            ("map-1", 1, T0.isoformat(), "digest"),
        )
    columns = (*_CELL_COLUMNS, "mapping_version_id", "valid_from", "valid_until")
    placeholders = ", ".join("?" for _ in columns)
    with db._lock:  # noqa: SLF001
        db._conn.execute("BEGIN")  # noqa: SLF001
        for index in range(HISTORY_ROWS):
            status = (
                MappingStatus.CONFIRMED
                if index < CONTRADICTING_HEAD
                else MappingStatus.PROVISIONAL
            )
            at = T0 + timedelta(seconds=index)
            cell = _cell(index, status=status, at=at)
            fields = _cell_fields(cell, at.isoformat(), "map-1")
            db._conn.execute(  # noqa: SLF001
                f"INSERT INTO matrix_cell_versions({', '.join(columns)}) "
                f"VALUES({placeholders})",
                tuple(fields[name] for name in _CELL_COLUMNS)
                + ("map-1", fields["valid_from"], None),
            )
        db._conn.execute("COMMIT")  # noqa: SLF001


def _expected_payload() -> tuple[list[float], int, list[dict[str, Any]], int]:
    """The reference payload computed from the full history (dev.48 shape)."""
    cells = [
        _cell(
            index,
            status=(
                MappingStatus.CONFIRMED
                if index < CONTRADICTING_HEAD
                else MappingStatus.PROVISIONAL
            ),
        )
        for index in range(HISTORY_ROWS)
    ]
    latest = cells[-1]
    contradictions = [
        {
            "at": previous.timestamps.updated_at.isoformat(),
            "from": str(previous.mapping.mapping_status),
            "to": str(latest.mapping.mapping_status),
        }
        for previous in cells[:-1]
        if str(previous.mapping.mapping_status)
        != str(latest.mapping.mapping_status)
    ]
    return (
        [c.power.estimated_power_w for c in cells[-MAPPING_HISTORY_LIMIT:]],
        len(cells),
        contradictions[-CONTRADICTIONS_LIMIT:],
        len(contradictions),
    )


def _service(db: Database) -> MatrixService:
    return MatrixService(SqliteCellSource(db), versions=VT)


def test_heavy_cell_detail_matches_full_history_payload(tmp_path: Path) -> None:
    db = Database(tmp_path / "heavy.db")
    try:
        _seed_heavy(db)
        expected_history, expected_total, expected_contradictions, expected_c_total = (
            _expected_payload()
        )
        detail = _service(db).cell_detail(ROW, READER)
        assert isinstance(detail, CellDetail)
        assert [c.power.estimated_power_w for c in detail.mapping_history] == expected_history
        assert detail.mapping_history_total == expected_total == HISTORY_ROWS
        assert detail.cell.power.estimated_power_w == float(HISTORY_ROWS - 1)
        assert detail.cell.mapping.mapping_status == MappingStatus.PROVISIONAL
        assert detail.contradictions == expected_contradictions
        assert len(detail.contradictions) == CONTRADICTIONS_LIMIT
        assert detail.contradictions_total == expected_c_total == CONTRADICTING_HEAD
    finally:
        db.close()


def test_heavy_cell_detail_fetches_only_bounded_rows(tmp_path: Path) -> None:
    """The SQL path never reads/decodes the full history to build the payload."""
    db = Database(tmp_path / "heavy_sql.db")
    try:
        _seed_heavy(db)
        source = SqliteCellSource(db)
        decoded: list[Any] = []
        original_decode = __import__(
            "wattmosaic_engine.mapping.service", fromlist=["decode_cell"]
        ).decode_cell

        import wattmosaic_engine.mapping.service as service_module

        def counting_decode(row: Any) -> MappingCell:
            decoded.append(row)
            return original_decode(row)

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

        original = service_module.decode_cell
        service_module.decode_cell = counting_decode
        db._reader = tracing_reader  # type: ignore[method-assign]  # noqa: SLF001
        try:
            detail = MatrixService(source, versions=VT).cell_detail(ROW, READER)
        finally:
            service_module.decode_cell = original
            db._reader = original_reader  # type: ignore[method-assign]  # noqa: SLF001

        # Payload stays identical/bounded.
        assert len(detail.mapping_history) == MAPPING_HISTORY_LIMIT == 50
        assert detail.mapping_history_total == HISTORY_ROWS
        assert len(detail.contradictions) == CONTRADICTIONS_LIMIT == 200
        assert detail.contradictions_total == CONTRADICTING_HEAD
        # Full cell decoding is bounded to the current slice (50), never the
        # whole 8200-row history.  The contradiction scan reads only narrow
        # columns, not decoded MappingCell rows.
        assert len(decoded) <= MAPPING_HISTORY_LIMIT + 2, (
            f"decoded {len(decoded)} cells for one drill"
        )
        # Every SQL statement is bounded (LIMIT) or an aggregate COUNT.
        cell_reads = [
            s for s in statements if "matrix_cell_versions" in s.lower()
        ]
        assert cell_reads, "heavy cell_detail issued no history read"
        joined = " || ".join(cell_reads).upper()
        assert "LIMIT" in joined, cell_reads
        assert "COUNT(" in joined, cell_reads
        # No unbounded full-row history SELECT (ORDER BY valid_from with no LIMIT).
        assert not any(
            "select * from matrix_cell_versions" in s.lower() and "limit" not in s.lower()
            for s in cell_reads
        ), cell_reads
    finally:
        db.close()


def test_small_sqlite_cell_detail_is_unchanged(tmp_path: Path) -> None:
    db = Database(tmp_path / "small.db")
    try:
        with db._lock:  # noqa: SLF001
            db._conn.execute(  # noqa: SLF001
                "INSERT OR IGNORE INTO mapping_versions(version_id, number, status, "
                "mapping_edge_ids_json, created_at, digest) VALUES (?, ?, 'active', '[]', ?, ?)",
                ("map-1", 1, T0.isoformat(), "digest"),
            )
        db.repos.mapping.upsert_cells(
            [_cell(0, status=MappingStatus.CONFIRMED, at=T0)],
            mapping_version_id="map-1",
            at=T0,
        )
        db.repos.mapping.upsert_cells(
            [
                _cell(
                    1,
                    status=MappingStatus.PROVISIONAL,
                    at=T0 + timedelta(minutes=5),
                )
            ],
            mapping_version_id="map-1",
            at=T0 + timedelta(minutes=5),
        )
        detail = _service(db).cell_detail(ROW, READER)
        assert [c.power.estimated_power_w for c in detail.mapping_history] == [0.0, 1.0]
        assert detail.mapping_history_total == 2
        assert detail.contradictions == [
            {
                "at": T0.isoformat(),
                "from": "confirmed",
                "to": "provisional",
            }
        ]
        assert detail.contradictions_total == 1
    finally:
        db.close()


def test_sqlite_cell_detail_falls_back_to_current_cell_without_history(tmp_path: Path) -> None:
    db = Database(tmp_path / "page_only.db")
    try:
        with db._lock:  # noqa: SLF001
            db._conn.execute(  # noqa: SLF001
                "INSERT OR IGNORE INTO mapping_versions(version_id, number, status, "
                "mapping_edge_ids_json, created_at, digest) VALUES (?, ?, 'active', '[]', ?, ?)",
                ("map-1", 1, T0.isoformat(), "digest"),
            )
        # Current row only (history table deliberately empty).
        cell = _cell(7, status=MappingStatus.CONFIRMED, at=T0)
        fields = _cell_fields(cell, T0.isoformat(), "map-1")
        with db._lock:  # noqa: SLF001
            db._conn.execute(  # noqa: SLF001
                f"INSERT INTO matrix_cells({', '.join(_CELL_COLUMNS)}) "
                f"VALUES({', '.join('?' for _ in _CELL_COLUMNS)})",
                tuple(fields[name] for name in _CELL_COLUMNS),
            )
        detail = _service(db).cell_detail(ROW, READER)
        assert detail.cell.power.estimated_power_w == 7.0
        assert detail.mapping_history == []
        assert detail.mapping_history_total == 0
        assert detail.contradictions == []
        assert detail.contradictions_total == 0
    finally:
        db.close()


def test_store_source_detail_window_matches_full_history() -> None:
    """The in-memory StoreCellSource offers the same bounded window."""
    from wattmosaic_engine.mapping.service import StoreCellSource
    from wattmosaic_engine.mapping.store import MatrixStore

    class _Repo:
        def __init__(self) -> None:
            self.rows: dict[Any, Any] = {}

        def bulk_cells(self) -> list[Any]:
            return []

        def upsert_cells(self, cells: Any, *, mapping_version_id: str = "map-1", at: Any = None) -> int:
            return 0

        def remove_cells(self, keys: Any) -> int:
            return 0

    store = MatrixStore(repo=_Repo())
    cells = [
        _cell(i, status=MappingStatus.CONFIRMED if i < 60 else MappingStatus.PROVISIONAL)
        for i in range(120)
    ]
    for cell in cells:
        store.apply_cells([cell], at=cell.timestamps.updated_at)
    assert len(store.history((str(ROW) and "device", ROW, READER))) == 120
    service = MatrixService(StoreCellSource(store), versions=VT)
    detail = service.cell_detail(ROW, READER)
    assert len(detail.mapping_history) == MAPPING_HISTORY_LIMIT
    assert detail.mapping_history_total == 120
    assert [c.power.estimated_power_w for c in detail.mapping_history] == [
        float(i) for i in range(70, 120)
    ]
    assert detail.cell.mapping.mapping_status == MappingStatus.PROVISIONAL
    assert detail.contradictions_total == 60
    assert len(detail.contradictions) == 60
    assert detail.contradictions[0]["at"] == cells[0].timestamps.updated_at.isoformat()
    assert detail.contradictions[-1]["at"] == cells[59].timestamps.updated_at.isoformat()

"""dev.54 F2: cell-drill contradictions describe only the current mapping generation.

Live dev.53 evidence: 36 of 45 cell drills printed historical mapping churn as
current contradictions — ``retired -> *`` for vanity (18) and the air handler
(51), non-retired older history such as laundry (1,801 ``confirmed ->
provisional``) and the Master Bedroom L1/L3 pair (10 ``retired -> provisional``),
and old-mapping-version cells (office L2, 1,523 ``confirmed -> unknown`` under
map-78 while the active version is map-366).  A contradiction is only an entry
from the *current* mapping generation (the rendered cell's mapping version and
validity window) that is not a retired row and whose status differs from the
rendered cell.  Raw ``mapping_history`` / ``mapping_history_total`` and the
raw SQLite history rows stay unchanged.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from wattmosaic_engine.contracts import (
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
    ReconciliationV3,
    VersionTriple,
)
from wattmosaic_engine.mapping.service import (
    MAPPING_HISTORY_LIMIT,
    MatrixService,
    SqliteCellSource,
    StoreCellSource,
)
from wattmosaic_engine.mapping.store import MatrixStore
from wattmosaic_engine.storage.database import Database
from wattmosaic_engine.storage.repositories.mapping import _CELL_COLUMNS, _cell_fields

from tests.unit.test_matrix_cell_detail_stale_honesty_dev53 import (
    HUMIDIFIER,
    HUMIDIFIER_READER,
    OTHER_DEVICE,
    OTHER_READER,
    HUMIDIFIER_W,
    OTHER_W,
    _HistorySource,
    _estimate,
    _history_rows,
    _snapshot_with,
)
from tests.unit.test_matrix_numeric_dev46 import (
    ACTIVE,
    NOW,
    OLD,
    _cell,
)

VALID_FROM = NOW - timedelta(hours=1)
RENDERED_AT = NOW - timedelta(minutes=10)


def _tcell(
    row_id: str,
    reader_id: str,
    *,
    status: MappingStatus,
    version: str = ACTIVE.mapping_version_id,
    updated_at: datetime,
    valid_from: datetime = VALID_FROM,
    power_w: float | None = 10.0,
) -> MappingCell:
    cell = _cell(
        row_id,
        reader_id,
        power_w=power_w,
        mapping_status=status,
        observability=Observability.INFERRED,
        visual=CellVisual.PROVISIONAL,
        versions=VersionTriple(
            topology_version_id=ACTIVE.topology_version_id,
            mapping_version_id=version,
            model_set_id=ACTIVE.model_set_id,
        ),
    )
    return cell.model_copy(
        update={
            "mapping": cell.mapping.model_copy(update={"valid_from": valid_from}),
            "timestamps": CellTimestamps(
                first_observed_at=updated_at,
                last_observed_at=updated_at,
                updated_at=updated_at,
            ),
        }
    )


def _snapshot_with_cells(
    cells: list[MappingCell],
    estimates: list[Any],
    *,
    readings: dict[str, float] | None = None,
) -> Any:
    snap = _snapshot_with(estimates, readings=readings or {HUMIDIFIER_READER: 4.297})
    snap.versions = ACTIVE
    return snap


def test_non_retired_history_churn_is_not_a_current_contradiction() -> None:
    """Laundry/master-bedroom shape: thousands of older non-retired rows."""
    current = _tcell(
        "dev_laundry",
        "refoss_sub_panel_main_floor_plug",
        status=MappingStatus.PROVISIONAL,
        updated_at=RENDERED_AT,
    )
    history = [
        _tcell(
            "dev_laundry",
            "refoss_sub_panel_main_floor_plug",
            status=MappingStatus.CONFIRMED,
            updated_at=VALID_FROM + timedelta(microseconds=i),
        )
        for i in range(5)
    ] + [current]
    live = _tcell(
        "dev_master_lights",
        "refoss_main_panel_lights_ct3",
        status=MappingStatus.PROVISIONAL,
        updated_at=RENDERED_AT,
    )
    history += [
        _tcell(
            "dev_master_lights",
            "refoss_main_panel_lights_ct3",
            status=MappingStatus.RETIRED,
            updated_at=VALID_FROM + timedelta(seconds=i + 1),
        )
        for i in range(5)
    ] + [live]
    snapshot = _snapshot_with_cells([], [], readings={HUMIDIFIER_READER: 4.297})
    service = MatrixService(_HistorySource([], history), versions=ACTIVE, clock=lambda: NOW)
    detail = service.cell_detail(
        "dev_laundry",
        "refoss_sub_panel_main_floor_plug",
        snapshot=snapshot,
    )
    # Raw history and totals stay unchanged.
    assert detail.mapping_history_total == 6
    assert [str(c.mapping.mapping_status) for c in detail.mapping_history] == [
        "confirmed",
        "confirmed",
        "confirmed",
        "confirmed",
        "confirmed",
        "provisional",
    ]
    assert detail.cell.mapping.mapping_status == MappingStatus.PROVISIONAL
    assert detail.contradictions == []
    assert detail.contradictions_total == 0

    master = service.cell_detail(
        "dev_master_lights",
        "refoss_main_panel_lights_ct3",
        snapshot=snapshot,
    )
    assert master.mapping_history_total == 6
    assert [str(c.mapping.mapping_status) for c in master.mapping_history] == [
        "retired",
        "retired",
        "retired",
        "retired",
        "retired",
        "provisional",
    ]
    assert master.contradictions == []
    assert master.contradictions_total == 0


def test_retired_ending_history_is_not_a_current_contradiction_without_snapshot() -> None:
    current = [_cell(OTHER_DEVICE, OTHER_READER, power_w=OTHER_W, versions=ACTIVE)]
    history = _history_rows()
    service = MatrixService(
        _HistorySource(current, history), versions=ACTIVE, clock=lambda: NOW
    )
    detail = service.cell_detail(HUMIDIFIER, HUMIDIFIER_READER)
    assert detail.mapping_history_total == 50
    assert detail.mapping_history[-1].mapping.mapping_status == MappingStatus.RETIRED
    assert detail.contradictions == []
    assert detail.contradictions_total == 0


def test_synthesized_humidifier_current_cell_reports_no_contradictions() -> None:
    current = [_cell(OTHER_DEVICE, OTHER_READER, power_w=OTHER_W, versions=ACTIVE)]
    history = _history_rows()
    snapshot = _snapshot_with_cells(
        [],
        [
            _estimate(
                HUMIDIFIER,
                HUMIDIFIER_W,
                reader=HUMIDIFIER_READER,
                versions=ACTIVE,
            )
        ],
        readings={HUMIDIFIER_READER: 4.297, OTHER_READER: 59.155},
    )
    service = MatrixService(
        _HistorySource(current, history), versions=ACTIVE, clock=lambda: NOW
    )
    detail = service.cell_detail(HUMIDIFIER, HUMIDIFIER_READER, snapshot=snapshot)
    assert detail.mapping_history_total == 50
    assert detail.cell.mapping.mapping_status == MappingStatus.PROVISIONAL
    assert detail.contradictions == []
    assert detail.contradictions_total == 0


def test_old_mapping_version_cell_reports_no_contradictions() -> None:
    """Office L2 shape: current row provenance is map-78 while active is map-366."""
    old_cell = _cell(
        "dev_office_l2",
        "refoss_main_panel_l2",
        power_w=12.0,
        mapping_status=MappingStatus.UNKNOWN,
        observability=Observability.UNKNOWN,
        visual=CellVisual.UNKNOWN,
        versions=OLD,
    )
    history = [
        old_cell.model_copy(
            update={
                "timestamps": CellTimestamps(
                    first_observed_at=NOW - timedelta(minutes=5) + timedelta(microseconds=i),
                    last_observed_at=NOW - timedelta(minutes=5) + timedelta(microseconds=i),
                    updated_at=NOW - timedelta(minutes=5) + timedelta(microseconds=i),
                )
            }
        )
        for i in range(4)
    ] + [old_cell]
    snapshot = _snapshot_with_cells([], [])
    service = MatrixService(
        _HistorySource([old_cell], history), versions=ACTIVE, clock=lambda: NOW
    )
    detail = service.cell_detail("dev_office_l2", "refoss_main_panel_l2", snapshot=snapshot)
    # The old-provenance cell is neutralised for the read view but keeps its
    # stored provenance (dev.36 audit rule) and raw history.
    assert detail.cell.provenance.mapping_version_id == OLD.mapping_version_id
    assert detail.cell.power.estimated_power_w is None
    assert detail.mapping_history_total == 5
    assert len(detail.mapping_history) == 5
    assert detail.contradictions == []
    assert detail.contradictions_total == 0


def test_genuine_same_version_same_window_contradiction_is_still_counted() -> None:
    row_id = "dev_genuine"
    reader = "refoss_main_panel_lights_ct1"
    older = _tcell(
        row_id,
        reader,
        status=MappingStatus.CONFIRMED,
        updated_at=VALID_FROM + timedelta(seconds=1),
    )
    newest = _tcell(
        row_id,
        reader,
        status=MappingStatus.PROVISIONAL,
        updated_at=RENDERED_AT,
    )
    snapshot = _snapshot_with_cells([], [])
    service = MatrixService(
        _HistorySource([newest], [older, newest]),
        versions=ACTIVE,
        clock=lambda: NOW,
    )
    detail = service.cell_detail(row_id, reader, snapshot=snapshot)
    assert detail.cell.mapping.mapping_status == MappingStatus.PROVISIONAL
    assert detail.contradictions == [
        {
            "at": older.timestamps.updated_at.isoformat(),
            "from": "confirmed",
            "to": "provisional",
        }
    ]
    assert detail.contradictions_total == 1


def _seed_sql(db: Database, cells: list[MappingCell], *, active: str = ACTIVE.mapping_version_id) -> None:
    with db._lock:  # noqa: SLF001 - seed active mapping version
        db._conn.execute(  # noqa: SLF001
            "INSERT OR IGNORE INTO mapping_versions(version_id, number, status, "
            "mapping_edge_ids_json, created_at, digest) VALUES (?, ?, 'active', '[]', ?, ?)",
            (active, 1, VALID_FROM.isoformat(), "digest"),
        )
    columns = (*_CELL_COLUMNS, "mapping_version_id", "valid_from", "valid_until")
    placeholders = ", ".join("?" for _ in columns)
    with db._lock:  # noqa: SLF001
        db._conn.execute("BEGIN")  # noqa: SLF001
        for cell in cells:
            stamp = cell.timestamps.updated_at
            fields = _cell_fields(cell, stamp.isoformat(), cell.provenance.mapping_version_id)
            db._conn.execute(  # noqa: SLF001
                f"INSERT INTO matrix_cell_versions({', '.join(columns)}) "
                f"VALUES({placeholders})",
                tuple(fields[name] for name in _CELL_COLUMNS)
                + (
                    cell.provenance.mapping_version_id,
                    cell.mapping.valid_from.isoformat(),
                    None,
                ),
            )
        db._conn.execute("COMMIT")  # noqa: SLF001


def test_sqlite_detail_window_counts_only_current_generation(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "current_gen.db")
    try:
        row_id = "dev_laundry"
        reader = "refoss_sub_panel_main_floor_plug"
        rows = [
            # Historical churn before the rendered mapping window.
            _tcell(
                row_id,
                reader,
                status=MappingStatus.CONFIRMED,
                updated_at=VALID_FROM - timedelta(hours=2) + timedelta(seconds=i),
            )
            for i in range(3)
        ]
        # Old-version rows inside the time window are still not current.
        rows += [
            _tcell(
                row_id,
                reader,
                status=MappingStatus.CONFIRMED,
                version=OLD.mapping_version_id,
                updated_at=VALID_FROM + timedelta(seconds=i + 1),
                power_w=None,
            )
            for i in range(2)
        ]
        # A retired row inside the current window is not a contradiction.
        rows.append(
            _tcell(
                row_id,
                reader,
                status=MappingStatus.RETIRED,
                updated_at=VALID_FROM + timedelta(seconds=10),
            )
        )
        # One genuine current-generation contradiction (confirmed -> provisional).
        rows.append(
            _tcell(
                row_id,
                reader,
                status=MappingStatus.CONFIRMED,
                updated_at=VALID_FROM + timedelta(seconds=20),
            )
        )
        latest = _tcell(
            row_id,
            reader,
            status=MappingStatus.PROVISIONAL,
            updated_at=RENDERED_AT,
        )
        rows.append(latest)
        _seed_sql(db, rows)
        detail = MatrixService(
            SqliteCellSource(db), versions=ACTIVE, clock=lambda: NOW
        ).cell_detail(row_id, reader)
        assert detail.mapping_history_total == len(rows) == 7
        assert len(detail.mapping_history) == len(rows)
        assert detail.contradictions_total == 1
        assert detail.contradictions == [
            {
                "at": rows[-2].timestamps.updated_at.isoformat(),
                "from": "confirmed",
                "to": "provisional",
            }
        ]
        # Raw SQLite history rows are untouched.
        with db._reader() as conn:  # noqa: SLF001
            count = conn.execute(
                "SELECT COUNT(*) FROM matrix_cell_versions WHERE row_id = ? AND reader_id = ?",
                (row_id, reader),
            ).fetchone()[0]
        assert count == len(rows)
    finally:
        db.close()


def test_store_source_window_counts_only_current_generation() -> None:
    row_id = "dev_dock"
    reader = "main"
    older = _tcell(
        row_id,
        reader,
        status=MappingStatus.CONFIRMED,
        updated_at=VALID_FROM + timedelta(seconds=1),
    )
    newest = _tcell(
        row_id,
        reader,
        status=MappingStatus.PROVISIONAL,
        updated_at=RENDERED_AT,
    )
    old_history = [
        _tcell(
            row_id,
            reader,
            status=MappingStatus.CONFIRMED,
            updated_at=VALID_FROM - timedelta(hours=1) + timedelta(seconds=i),
        )
        for i in range(3)
    ]

    class _Repo:
        def bulk_cells(self) -> list[Any]:
            return []

        def upsert_cells(
            self, cells: Any, *, mapping_version_id: str = "map-1", at: Any = None
        ) -> int:
            return 0

        def remove_cells(self, keys: Any) -> int:
            return 0

    store = MatrixStore(repo=_Repo())
    for cell in [*old_history, older]:
        store.apply_cells([cell], at=cell.timestamps.updated_at)
    # The store keeps the previous mapping window for an unchanged mapping
    # block; start a fresh window for the final PROVISIONAL mapping.
    final = newest.model_copy(
        update={"mapping": newest.mapping.model_copy(update={"valid_from": VALID_FROM})}
    )
    store.apply_cells([final], at=final.timestamps.updated_at)
    cells = store.cells()
    assert [str(c.mapping.mapping_status) for c in cells] == ["provisional"]
    detail = MatrixService(
        StoreCellSource(store), versions=ACTIVE, clock=lambda: NOW
    ).cell_detail(row_id, reader)
    assert detail.mapping_history_total == 5
    assert len(detail.mapping_history) == 5
    # Only the CONFIRMED row inside the current PROVISIONAL window counts.
    assert detail.contradictions_total == 1
    assert detail.contradictions[0]["from"] == "confirmed"
    assert detail.contradictions[0]["to"] == "provisional"

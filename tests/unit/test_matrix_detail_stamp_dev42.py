"""dev.42 (item 239): reader/row drill-downs carry snapshot version/time stamps.

Live shape: ``/matrix`` carries ``generated_at`` and ``versions``; the
``/matrix/readers/{id}`` and ``/matrix/rows/{id}`` payloads carried neither,
so a slow capture could not tell whether a drill-down matched the matrix
snapshot it was compared against.  The drill-downs now carry the same
``generated_at`` and ``versions`` as the snapshot they fold, and every
reader's totals agree with ``/matrix`` ``reader_totals``.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import aiohttp
import pytest
from wattmosaic_engine.contracts import EstimateStatus, ReaderDetail, RowDetail, VersionTriple
from wattmosaic_engine.storage.database import Database

from tests.integration.test_matrix_api import (
    _ORIGIN,
    HEADERS,
    MatrixFacade,
    _make_cell,
    _seed,
    _seed_hb17_topology,
    _set_active_map,
    _with_server,
)


@pytest.fixture()
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "matrix_detail_stamp.db"


NOW = datetime(2026, 12, 29, 13, 2, 9, tzinfo=UTC)
VERSIONS = VersionTriple(
    topology_version_id="topo-1876",
    mapping_version_id="map-362",
    model_set_id="mset-e9154fe84743",
)


def _seed_matrix(db: Database) -> None:
    _set_active_map(db, version_id="map-362", number=362)
    _seed_hb17_topology(db)
    _seed(
        db,
        [
            _make_cell("dev_tv", "Circuit A", power_w=80.0, at=_ORIGIN),
            _make_cell("dev_tv", "Main", power_w=80.0, at=_ORIGIN),
            _make_cell(
                "dev_lamp",
                "Circuit C",
                power_w=12.0,
                at=_ORIGIN,
                status=EstimateStatus.MEASURED,
                measured=True,
            ),
        ],
    )


def _snapshot() -> Any:
    def reading(reader: str, watts: float) -> Any:
        return SimpleNamespace(reader_id=reader, active_power_w=watts)

    def residual(reader: str, watts: float | None) -> Any:
        return SimpleNamespace(reader_id=reader, residual_w=watts)

    return SimpleNamespace(
        versions=VERSIONS,
        reader_measurements=[
            reading("Main", 1200.0),
            reading("Circuit A", 80.0),
            reading("Circuit B", 40.0),
        ],
        residual_estimates=[
            residual("Main", 1120.0),
            residual("Circuit A", 0.0),
            residual("Circuit B", 40.0),
        ],
        device_estimates=[
            SimpleNamespace(
                subject_id="dev_tv",
                point_w=80.0,
                status="estimated",
                identifiability="identifiable",
            )
        ],
        group_estimates=[],
        stale_sources=["Circuit B: silent past missing_after_s"],
    )


def test_reader_and_row_details_carry_snapshot_stamps_and_agree_with_matrix(
    db_path: Path,
) -> None:
    db = Database(db_path)
    _seed_matrix(db)
    snapshot = _snapshot()
    facade = MatrixFacade(db_path, clock=lambda: NOW)
    facade._v3_snapshot = lambda: snapshot  # type: ignore[attr-defined]
    facade._root_readers = lambda versions: ("Main",)  # type: ignore[attr-defined]

    async def fn(session: aiohttp.ClientSession, base: str) -> None:
        async with session.get(f"{base}/matrix", headers=HEADERS) as resp:
            assert resp.status == 200
            matrix = await resp.json()
        assert matrix["generated_at"] == NOW.isoformat().replace("+00:00", "Z")
        assert matrix["versions"]["mapping_version_id"] == "map-362"
        expected_versions = VersionTriple.model_validate(matrix["versions"])
        for reader_id, expected in matrix["reader_totals"].items():
            async with session.get(
                f"{base}/matrix/readers/{reader_id}", headers=HEADERS
            ) as resp:
                assert resp.status == 200
                body = await resp.json()
            detail = ReaderDetail.model_validate(body)
            assert detail.reader_id == reader_id
            assert detail.generated_at == NOW
            assert detail.versions == expected_versions
            assert detail.measured_w == expected["measured_w"]
            assert detail.known_contrib_w == expected["known_contrib_w"]
            assert detail.residual_w == expected["residual_w"]
            assert detail.unknown_w == expected["unknown_w"]
        async with session.get(f"{base}/matrix/rows/dev_tv", headers=HEADERS) as resp:
            assert resp.status == 200
            row = RowDetail.model_validate(await resp.json())
        assert row.generated_at == NOW
        assert row.versions == expected_versions

    asyncio.run(_with_server(facade, fn))


def test_reader_detail_without_snapshot_still_returns_versions_and_origin_clock(
    db_path: Path,
) -> None:
    db = Database(db_path)
    _set_active_map(db)
    _seed(db, [_make_cell("dev_a", "reader_1", power_w=120.0, at=_ORIGIN)])
    facade = MatrixFacade(db_path)

    async def fn(session: aiohttp.ClientSession, base: str) -> None:
        async with session.get(f"{base}/matrix/readers/reader_1", headers=HEADERS) as resp:
            assert resp.status == 200
            reader = ReaderDetail.model_validate(await resp.json())
        assert reader.generated_at == _ORIGIN
        assert reader.versions is not None
        assert reader.versions.mapping_version_id == "map-1"
        async with session.get(f"{base}/matrix/rows/dev_a", headers=HEADERS) as resp:
            assert resp.status == 200
            row = RowDetail.model_validate(await resp.json())
        assert row.generated_at == _ORIGIN
        assert row.versions is not None

    asyncio.run(_with_server(facade, fn))

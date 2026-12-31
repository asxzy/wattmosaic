"""dev.58 HTTP boundary: snapshot_id query forwarding and bounded view cache.

Exercises the real aiohttp matrix routes against the same real
``MappingApiMixin`` + ``Database`` composition as the matrix API integration
tests, proving the query parameter reaches the drill facades and that a bounded
view cache replays an older frozen snapshot without a 500.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from wattmosaic_engine.contracts import (
    ConfidenceVectorV3,
    DataQualityReport,
    EstimateStatus,
    InferenceSnapshot,
    MeasurementType,
    ReaderMeasurement,
    ReconciliationV3,
    VersionTriple,
)

from tests.integration.test_matrix_api import (
    HEADERS,
    MatrixFacade,
    _make_cell,
    _seed,
    _set_active_map,
    _with_server,
)
from tests.unit.test_engine_grid_drill_dev58 import S1_COMPUTED, S1_ID, S2_ID

_ORIGIN = datetime(2026, 1, 1, tzinfo=UTC)
_VERSIONS = VersionTriple(
    topology_version_id="topo-1",
    mapping_version_id="map-1",
    model_set_id="mset-1",
)


def _snapshot(snapshot_id: str, power_w: float) -> InferenceSnapshot:
    return InferenceSnapshot(
        snapshot_id=snapshot_id,
        observed_at=S1_COMPUTED,
        computed_at=S1_COMPUTED,
        versions=_VERSIONS,
        reader_measurements=[
            ReaderMeasurement(
                reader_id="reader_1",
                observed_at=S1_COMPUTED,
                received_at=S1_COMPUTED,
                active_power_w=power_w,
                phase="unknown",
                measurement_type=MeasurementType.INSTANTANEOUS,
                calibration_version="cal-1",
                measurement_basis="net",
                sequence=1,
            )
        ],
        device_estimates=[],
        group_estimates=[],
        residual_estimates=[],
        reconciliation=ReconciliationV3(),
        system_quality=DataQualityReport(),
        stale_sources=[],
        unresolved_events=[],
        unknown_estimates=[],
    )


class _SnapshotFacade(MatrixFacade):
    """MatrixFacade with the production ``_v3_snapshot`` lookup wired."""

    def _v3_snapshot(self) -> InferenceSnapshot | None:
        row = self.db.repos.inference.latest_snapshot()
        if row is None:
            return None
        return InferenceSnapshot.model_validate(row["payload"])


def test_http_routes_forward_snapshot_id_and_bounded_cache_replays_it(tmp_path: Path) -> None:
    path = tmp_path / "dev58.db"
    facade = _SnapshotFacade(path, clock=lambda: S1_COMPUTED)
    db = facade.db
    _set_active_map(db)
    _seed(
        db,
        [
            _make_cell(
                "dev_a",
                "reader_1",
                power_w=10.0,
                at=_ORIGIN,
                status=EstimateStatus.MEASURED,
                measured=True,
            )
        ],
    )
    s1 = _snapshot(S1_ID, 100.0)
    s2 = _snapshot(S2_ID, 200.0)
    assert db.repos.inference.put_snapshot(s1) is True
    assert db.repos.inference.put_snapshot(s2) is True

    async def fn(session: aiohttp.ClientSession, base: str) -> dict[str, Any]:
        async with session.get(f"{base}/matrix", headers=HEADERS) as resp:
            assert resp.status == 200
            grid = await resp.json()
        # The grid captured S2; drilling back to S1 must replay S1's frozen
        # view (bounded cache), not silently serve the current S2 view.
        async with session.get(
            f"{base}/matrix/readers/reader_1?snapshot_id={S1_ID}", headers=HEADERS
        ) as resp:
            assert resp.status == 200
            s1_reader = await resp.json()
        async with session.get(
            f"{base}/matrix/readers/reader_1?snapshot_id={S2_ID}", headers=HEADERS
        ) as resp:
            assert resp.status == 200
            s2_reader = await resp.json()
        async with session.get(f"{base}/matrix/rows/dev_a?snapshot_id=snap-bogus", headers=HEADERS) as resp:
            assert resp.status == 200
            bogus_row = await resp.json()
        async with session.get(
            f"{base}/matrix/cells/dev_a/reader_1?snapshot_id={S1_ID}", headers=HEADERS
        ) as resp:
            assert resp.status == 200
            cell = await resp.json()
        return {
            "grid": grid,
            "s1_reader": s1_reader,
            "s2_reader": s2_reader,
            "bogus_row": bogus_row,
            "cell": cell,
        }

    out = asyncio.run(_with_server(facade, fn))
    assert out["grid"]["snapshot_id"] == S2_ID
    # Bounded 1-2 captured views; the older one is retained for replay.
    assert len(db._matrix_view_entries) == 2  # noqa: SLF001
    assert out["s1_reader"]["generated_at"] == out["grid"]["generated_at"]
    assert out["s2_reader"]["generated_at"] == out["grid"]["generated_at"]
    assert out["bogus_row"]["generated_at"] == out["grid"]["generated_at"]
    assert out["s1_reader"]["measured_w"] == pytest.approx(100.0)
    assert out["s2_reader"]["measured_w"] == pytest.approx(200.0)
    assert out["cell"]["cell"]["row_id"] == "dev_a"
    assert ConfidenceVectorV3.model_validate(out["cell"]["cell"]["confidence"])

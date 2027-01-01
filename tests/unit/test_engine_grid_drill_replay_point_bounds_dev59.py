"""dev.59: persisted snapshot replay must decode point-width Bounds.

Live dev.58 finding: a drill with ``?snapshot_id=<old>`` replayed the captured
grid only while its view was still in the bounded in-memory cache
(``db._matrix_view_entries``, 1-2 entries).  After a newer snapshot was
published or the cache was evicted, ``_matrix_current_view`` decoded the
persisted ``inference_snapshots.payload_json`` row with a bare
``InferenceSnapshot.model_validate(payload)``.  Persisted MEASURED/IDENTIFIABLE
estimates carry zero-width point ``Bounds`` whose trusted ``_point`` flag is
lost in JSON, so validation raised and the broad fallback silently served the
*current* view instead (44/45 readers, 49 numeric mismatches live).

These regressions drive the real ``InferenceRepository.snapshot_by_id`` decode
(and the real HTTP routes), never a fake pre-built ``InferenceSnapshot``.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from wattmosaic_engine.contracts import (
    Bounds,
    ConfidenceVectorV3,
    DataQualityReport,
    DeviceEstimate,
    DeviceGroupEstimate,
    EstimateStatus,
    EvidenceRef,
    IdentifiabilityStatus,
    InferenceMethod,
    InferenceSnapshot,
    MeasurementType,
    ReaderMeasurement,
    ReconciliationV3,
    VersionTriple,
)
from wattmosaic_engine.core.snapshot import SnapshotAssembler

from tests.integration.test_matrix_api import (
    HEADERS,
    MatrixFacade,
    _seed,
    _set_active_map,
    _with_server,
)
from tests.unit.test_matrix_numeric_dev46 import _cell

# Live dev.58 instants (UTC): S1 is the grid the panel captured, S2 is newer.
S1_COMPUTED = datetime(2026, 12, 31, 16, 46, 56, 948151, tzinfo=UTC)
S2_COMPUTED = S1_COMPUTED + timedelta(seconds=30)
S1_ID = "snap-bb5ac688bb71e5e3"
S2_ID = "snap-11711374917a9942"

LIGHTS_READER = "refoss_main_panel_lights_ct1"
PLUG_READER = "plug_2b1a8126a74b6d8e4baab1d4ac93c8bf"
MAIN_READER = "refoss_main_panel_l1"
AIR_HANDLER = "dev_auto_air_handler"
PLUG_ROW = "pd_from_ha_2b1a8126a74b6d8e4baab1d4ac93c8bf"
GROUP_ID = "grp-dev59"

_VERSIONS = VersionTriple(
    topology_version_id="topo-1",
    mapping_version_id="map-1",
    model_set_id="mset-1",
)


def _measurement(reader_id: str, power_w: float) -> ReaderMeasurement:
    return ReaderMeasurement(
        reader_id=reader_id,
        observed_at=S1_COMPUTED,
        received_at=S1_COMPUTED,
        active_power_w=power_w,
        phase="unknown",
        measurement_type=MeasurementType.INSTANTANEOUS,
        calibration_version="cal-1",
        measurement_basis="net",
        sequence=1,
    )


def _point_device_estimate(
    subject_id: str,
    point_w: float,
    reader_id: str,
    *,
    status: EstimateStatus = EstimateStatus.ESTIMATED,
    updated_at: datetime,
    freshness: float,
) -> DeviceEstimate:
    """A real persisted-estimate shape: zero-width point bounds (posterior)."""
    base = DeviceEstimate(
        subject_kind="device",
        subject_id=subject_id,
        point_w=point_w,
        bounds=Bounds(lower_w=0.0, upper_w=max(200.0, point_w + 1.0), basis="posterior"),
        status=status,
        identifiability=IdentifiabilityStatus.IDENTIFIABLE,
        method=(
            InferenceMethod.DIRECT_READING
            if status is EstimateStatus.MEASURED
            else InferenceMethod.JOINT_DELTA
        ),
        confidence=ConfidenceVectorV3(freshness=freshness),
        source_reader_ids=[reader_id],
        evidence_refs=[EvidenceRef(kind="observation", id=reader_id)],
        versions=_VERSIONS,
        updated_at=updated_at,
    )
    return base.model_copy(update={"bounds": Bounds._point(point_w, "posterior")})


def _point_group_estimate(
    group_id: str, point_w: float, *, updated_at: datetime
) -> DeviceGroupEstimate:
    base = DeviceGroupEstimate(
        group_id=group_id,
        member_ids=[AIR_HANDLER],
        point_w=point_w,
        bounds=Bounds(lower_w=0.0, upper_w=max(200.0, point_w + 1.0), basis="posterior"),
        identifiability=IdentifiabilityStatus.GROUP_IDENTIFIABLE,
        source_reader_ids=[LIGHTS_READER],
        evidence_refs=[],
        versions=_VERSIONS,
        updated_at=updated_at,
    )
    return base.model_copy(update={"bounds": Bounds._point(point_w, "posterior")})


def _snapshot(
    snapshot_id: str,
    *,
    computed_at: datetime,
    readings: dict[str, float],
    estimates: list[DeviceEstimate],
    groups: list[DeviceGroupEstimate] | None = None,
) -> InferenceSnapshot:
    return InferenceSnapshot(
        snapshot_id=snapshot_id,
        observed_at=computed_at,
        computed_at=computed_at,
        versions=_VERSIONS,
        reader_measurements=[
            _measurement(reader, watts) for reader, watts in readings.items()
        ],
        device_estimates=list(estimates),
        group_estimates=list(groups or ()),
        residual_estimates=[],
        reconciliation=ReconciliationV3(),
        system_quality=DataQualityReport(),
        stale_sources=[],
        unresolved_events=[],
        unknown_estimates=[],
    )


def _s1_estimate() -> DeviceEstimate:
    return _point_device_estimate(
        AIR_HANDLER,
        137.141,
        LIGHTS_READER,
        updated_at=S1_COMPUTED - timedelta(seconds=100),
        freshness=0.9,
    )


def _s2_estimate() -> DeviceEstimate:
    return _point_device_estimate(
        AIR_HANDLER,
        39.035,
        LIGHTS_READER,
        updated_at=S2_COMPUTED - timedelta(seconds=10),
        freshness=0.2,
    )


def _measured_plug(computed_at: datetime) -> DeviceEstimate:
    return _point_device_estimate(
        PLUG_ROW,
        0.1,
        PLUG_READER,
        status=EstimateStatus.MEASURED,
        updated_at=computed_at - timedelta(seconds=5),
        freshness=0.99,
    )


def _snapshot_pair() -> tuple[InferenceSnapshot, InferenceSnapshot]:
    s1 = _snapshot(
        S1_ID,
        computed_at=S1_COMPUTED,
        readings={LIGHTS_READER: 748.609, MAIN_READER: 748.609, PLUG_READER: 0.0},
        estimates=[_s1_estimate(), _measured_plug(S1_COMPUTED)],
        groups=[_point_group_estimate(GROUP_ID, 137.141, updated_at=S1_COMPUTED)],
    )
    s2 = _snapshot(
        S2_ID,
        computed_at=S2_COMPUTED,
        readings={LIGHTS_READER: 749.423, MAIN_READER: 749.423, PLUG_READER: 0.1},
        estimates=[_s2_estimate(), _measured_plug(S2_COMPUTED)],
        groups=[_point_group_estimate(GROUP_ID, 39.035, updated_at=S2_COMPUTED)],
    )
    return s1, s2


def _stored_cells() -> list[Any]:
    # A non-numeric stored row the confirmed numeric estimate overlays.
    return [
        _cell(
            AIR_HANDLER,
            LIGHTS_READER,
            power_w=None,
            mapping_status="provisional",
            observability="unknown",
            visual="provisional",
            status=EstimateStatus.UNKNOWN,
            ident=IdentifiabilityStatus.INSUFFICIENT_EVIDENCE,
            versions=_VERSIONS,
        )
    ]


class _RowDecodeFacade(MatrixFacade):
    """MappingApiMixin over a real Database, decoding like production.

    ``_snapshot_by_id`` is intentionally NOT overridden: it resolves through
    ``MappingApiMixin._snapshot_by_id`` -> ``InferenceRepository.snapshot_by_id``
    and returns the decoded persisted payload dict (the dev.58 failure point).
    ``_v3_snapshot`` mirrors ``SnapshotAssembler._decode``.
    """

    def _v3_snapshot(self) -> InferenceSnapshot | None:
        row = self.db.repos.inference.latest_snapshot()
        if row is None:
            return None
        return SnapshotAssembler._decode(row)

    def _matrix_versions(self) -> dict[str, Any]:
        return {
            "topology_version_id": _VERSIONS.topology_version_id,
            "mapping_version_id": _VERSIONS.mapping_version_id,
            "model_set_id": _VERSIONS.model_set_id,
        }


def _new_facade(tmp_path: Path, name: str) -> _RowDecodeFacade:
    facade = _RowDecodeFacade(tmp_path / name, clock=lambda: S1_COMPUTED)
    db = facade.db
    _set_active_map(db, version_id=_VERSIONS.mapping_version_id)
    _seed(db, _stored_cells())
    return facade


def _evict_view_cache(db: Any) -> None:
    """Simulate cache eviction (or a process restart) for the replay path."""
    db._matrix_view_entries = []  # noqa: SLF001
    db._matrix_view_cache = None  # noqa: SLF001


# --------------------------------------------------------------------------- #
# Failing-first: the persisted payload carries point Bounds and loses the flag.
# --------------------------------------------------------------------------- #


def test_persisted_snapshot_row_loses_point_flag_and_bare_validate_fails(
    tmp_path: Path,
) -> None:
    """Pin the root cause: the stored JSON row no longer validates bare."""
    facade = _new_facade(tmp_path, "dev59_root.db")
    db = facade.db
    s1, s2 = _snapshot_pair()
    assert db.repos.inference.put_snapshot(s1) is True
    assert db.repos.inference.put_snapshot(s2) is True

    row = db.repos.inference.snapshot_by_id(S1_ID)
    assert row is not None
    payload = row["payload"]
    points = [
        e["bounds"]
        for e in payload["device_estimates"]
        if e["bounds"]["lower_w"] == e["bounds"]["upper_w"]
    ]
    assert len(points) == 2, "stored estimates must carry zero-width point bounds"
    group_bounds = payload["group_estimates"][0]["bounds"]
    assert group_bounds["lower_w"] == group_bounds["upper_w"]

    # A bare validation (what dev.58 did) raises on the first point bound; the
    # shared repair path decodes it with the same values.
    with pytest.raises(Exception, match="zero-width"):
        InferenceSnapshot.model_validate(dict(payload))
    decoded = SnapshotAssembler._decode_validated(dict(payload))
    assert decoded.snapshot_id == S1_ID
    assert decoded.device_estimates[0].point_w == pytest.approx(137.141)
    assert decoded.group_estimates[0].group_id == GROUP_ID


def test_evicted_cache_pinned_reader_row_and_cell_drills_replay_old_snapshot(
    tmp_path: Path,
) -> None:
    facade = _new_facade(tmp_path, "dev59_replay.db")
    db = facade.db
    s1, s2 = _snapshot_pair()
    assert db.repos.inference.put_snapshot(s1) is True

    # The grid captures S1.
    grid = facade.matrix_payload()
    assert grid.snapshot_id == S1_ID
    assert grid.generated_at == S1_COMPUTED
    grid_lights = grid.reader_totals[LIGHTS_READER]
    assert grid_lights.measured_w == pytest.approx(748.609)
    assert grid_lights.known_contrib_w == pytest.approx(137.141)
    grid_plug = grid.reader_totals[PLUG_READER]
    assert grid_plug.measured_w == pytest.approx(0.0)
    # dev.67 E1: measured-only known contributions are capped at the reader's
    # live reading (stored measured cell 0.1 vs reading 0.0 -> known 0.0).
    assert grid_plug.known_contrib_w == pytest.approx(0.0)
    assert grid_plug.residual_w == pytest.approx(0.0)
    grid_cell = next(
        c
        for c in grid.cells
        if c.row_id == AIR_HANDLER and c.reader_id == LIGHTS_READER
    )
    assert grid_cell.power.estimated_power_w == pytest.approx(137.141)

    # A newer snapshot is published and the bounded cache is evicted.
    assert db.repos.inference.put_snapshot(s2) is True
    current = facade.matrix_payload()
    assert current.snapshot_id == S2_ID
    assert current.generated_at == S2_COMPUTED
    assert current.reader_totals[LIGHTS_READER].known_contrib_w == pytest.approx(39.035)
    _evict_view_cache(db)

    # Reader drill: pinned S1 replays the S1 grid totals and freshness.
    reader = facade.matrix_reader_detail(PLUG_READER, snapshot_id=S1_ID)
    assert reader.generated_at == s1.computed_at
    assert reader.measured_w == pytest.approx(grid_plug.measured_w)
    assert reader.known_contrib_w == pytest.approx(grid_plug.known_contrib_w)
    assert reader.residual_w == grid_plug.residual_w
    assert reader.unknown_w == grid_plug.unknown_w
    assert reader.known_contributions == grid_plug.known_contributions

    lights = facade.matrix_reader_detail(LIGHTS_READER, snapshot_id=S1_ID)
    assert lights.generated_at == s1.computed_at
    assert lights.measured_w == pytest.approx(grid_lights.measured_w)
    assert lights.known_contrib_w == pytest.approx(grid_lights.known_contrib_w)
    assert lights.residual_w == pytest.approx(grid_lights.residual_w)
    assert lights.unknown_w == grid_lights.unknown_w
    assert lights.known_contributions == grid_lights.known_contributions
    # Not the current S2 view.
    current_lights = facade.matrix_reader_detail(LIGHTS_READER)
    assert current_lights.generated_at == S2_COMPUTED
    assert current_lights.known_contrib_w == pytest.approx(39.035)

    # Row drill and cell drill carry the S1 overlay cell and freshness.
    row = facade.matrix_row_detail(AIR_HANDLER, snapshot_id=S1_ID)
    assert row.generated_at == s1.computed_at
    drill_cell = next(
        c for c in row.cells if c.row_id == AIR_HANDLER and c.reader_id == LIGHTS_READER
    )
    assert drill_cell.power.estimated_power_w == pytest.approx(137.141)
    assert drill_cell.confidence.freshness == pytest.approx(
        grid_cell.confidence.freshness, rel=1e-9
    )

    cell = facade.matrix_cell_detail(AIR_HANDLER, LIGHTS_READER, snapshot_id=S1_ID)
    assert cell.cell.power.estimated_power_w == pytest.approx(137.141)
    assert cell.cell.confidence.freshness == pytest.approx(
        grid_cell.confidence.freshness, rel=1e-9
    )
    current_cell = facade.matrix_cell_detail(AIR_HANDLER, LIGHTS_READER)
    assert current_cell.cell.power.estimated_power_w == pytest.approx(39.035)
    assert current_cell.cell.confidence.freshness == pytest.approx(0.2, rel=1e-9)
    assert cell.cell.confidence.freshness > current_cell.cell.confidence.freshness


def test_group_estimates_with_point_bounds_replay_old_snapshot(tmp_path: Path) -> None:
    facade = _new_facade(tmp_path, "dev59_groups.db")
    db = facade.db
    s1, s2 = _snapshot_pair()
    assert db.repos.inference.put_snapshot(s1) is True
    assert db.repos.inference.put_snapshot(s2) is True
    persisted = db.repos.inference.snapshot_by_id(S1_ID)
    assert persisted is not None
    bounds = persisted["payload"]["group_estimates"][0]["bounds"]
    assert bounds["lower_w"] == pytest.approx(bounds["upper_w"])
    _evict_view_cache(db)

    reader = facade.matrix_reader_detail(LIGHTS_READER, snapshot_id=S1_ID)
    assert reader.generated_at == s1.computed_at
    assert reader.measured_w == pytest.approx(748.609)
    assert reader.known_contrib_w == pytest.approx(137.141)


def test_stored_snapshot_without_point_bounds_still_replays(tmp_path: Path) -> None:
    facade = _new_facade(tmp_path, "dev59_nopoints.db")
    db = facade.db
    s1 = _snapshot(
        "snap-nopoint-old",
        computed_at=S1_COMPUTED,
        readings={LIGHTS_READER: 500.0, MAIN_READER: 500.0},
        estimates=[],
    )
    s2 = _snapshot(
        "snap-nopoint-new",
        computed_at=S2_COMPUTED,
        readings={LIGHTS_READER: 600.0, MAIN_READER: 600.0},
        estimates=[],
    )
    assert db.repos.inference.put_snapshot(s1) is True
    assert db.repos.inference.put_snapshot(s2) is True
    current = facade.matrix_payload()
    assert current.snapshot_id == "snap-nopoint-new"
    _evict_view_cache(db)

    reader = facade.matrix_reader_detail(LIGHTS_READER, snapshot_id="snap-nopoint-old")
    assert reader.generated_at == S1_COMPUTED
    assert reader.measured_w == pytest.approx(500.0)
    row = facade.matrix_row_detail(AIR_HANDLER, snapshot_id="snap-nopoint-old")
    assert row.generated_at == S1_COMPUTED
    cell = facade.matrix_cell_detail(AIR_HANDLER, LIGHTS_READER, snapshot_id="snap-nopoint-old")
    assert cell.cell.row_id == AIR_HANDLER


def test_unknown_or_malformed_snapshot_id_falls_back_to_current_never_500(
    tmp_path: Path,
) -> None:
    facade = _new_facade(tmp_path, "dev59_bad.db")
    db = facade.db
    s1, s2 = _snapshot_pair()
    with db._lock:  # noqa: SLF001 - a malformed persisted row (older than S2)
        db._conn.execute(  # noqa: SLF001
            "INSERT INTO inference_snapshots(snapshot_id, observed_at, computed_at, "
            "topology_version_id, mapping_version_id, model_set_id, content_hash, "
            "payload_json, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (
                "snap-corrupt",
                S1_COMPUTED.isoformat(),
                S1_COMPUTED.isoformat(),
                "topo-1",
                "map-1",
                "mset-1",
                "bad-hash",
                json.dumps({"snapshot_id": "snap-corrupt"}),
                S1_COMPUTED.isoformat(),
            ),
        )
    assert db.repos.inference.put_snapshot(s1) is True
    assert db.repos.inference.put_snapshot(s2) is True
    current = facade.matrix_payload()
    assert current.snapshot_id == S2_ID
    _evict_view_cache(db)
    for bad in ("snap-unknown", "snap-corrupt", None):
        reader = facade.matrix_reader_detail(LIGHTS_READER, snapshot_id=bad)
        assert reader.generated_at == current.generated_at
        assert reader.measured_w == pytest.approx(749.423)
        row = facade.matrix_row_detail(AIR_HANDLER, snapshot_id=bad)
        assert row.generated_at == current.generated_at
        cell = facade.matrix_cell_detail(AIR_HANDLER, LIGHTS_READER, snapshot_id=bad)
        assert cell.cell.power.estimated_power_w == pytest.approx(39.035)


# --------------------------------------------------------------------------- #
# HTTP route path with the real repository decode (snapshot_by_id).
# --------------------------------------------------------------------------- #


def test_http_pinned_drills_replay_persisted_point_bounds_after_eviction(
    tmp_path: Path,
) -> None:
    facade = _new_facade(tmp_path, "dev59_http.db")
    db = facade.db
    s1, s2 = _snapshot_pair()
    assert db.repos.inference.put_snapshot(s1) is True

    async def capture_s1(session: aiohttp.ClientSession, base: str) -> dict[str, Any]:
        async with session.get(f"{base}/matrix", headers=HEADERS) as resp:
            assert resp.status == 200
            grid1 = await resp.json()
        async with session.get(
            f"{base}/matrix/readers/{LIGHTS_READER}", headers=HEADERS
        ) as resp:
            assert resp.status == 200
            reader1 = await resp.json()
        async with session.get(
            f"{base}/matrix/rows/{AIR_HANDLER}", headers=HEADERS
        ) as resp:
            assert resp.status == 200
            row1 = await resp.json()
        async with session.get(
            f"{base}/matrix/cells/{AIR_HANDLER}/{LIGHTS_READER}", headers=HEADERS
        ) as resp:
            assert resp.status == 200
            cell1 = await resp.json()
        return {"grid1": grid1, "reader1": reader1, "row1": row1, "cell1": cell1}

    pinned = asyncio.run(_with_server(facade, capture_s1))
    grid1 = pinned["grid1"]
    assert grid1["snapshot_id"] == S1_ID
    assert grid1["generated_at"].startswith("2026-12-31T16:46:56")
    grid1_lights = grid1["reader_totals"][LIGHTS_READER]
    assert grid1_lights["measured_w"] == pytest.approx(748.609)
    assert grid1_lights["known_contrib_w"] == pytest.approx(137.141)
    assert pinned["reader1"]["generated_at"] == grid1["generated_at"]
    grid1_cell = next(
        c
        for c in grid1["cells"]
        if c["row_id"] == AIR_HANDLER and c["reader_id"] == LIGHTS_READER
    )
    grid1_freshness = grid1_cell["confidence"]["freshness"]

    # Publish a newer snapshot (point bounds too) and evict the bounded cache.
    assert db.repos.inference.put_snapshot(s2) is True
    _evict_view_cache(db)

    async def fn(session: aiohttp.ClientSession, base: str) -> dict[str, Any]:
        async with session.get(f"{base}/matrix", headers=HEADERS) as resp:
            assert resp.status == 200
            current = await resp.json()
        async with session.get(
            f"{base}/matrix/readers/{LIGHTS_READER}?snapshot_id={S1_ID}", headers=HEADERS
        ) as resp:
            assert resp.status == 200
            s1_reader = await resp.json()
        async with session.get(
            f"{base}/matrix/rows/{AIR_HANDLER}?snapshot_id={S1_ID}", headers=HEADERS
        ) as resp:
            assert resp.status == 200
            s1_row = await resp.json()
        async with session.get(
            f"{base}/matrix/cells/{AIR_HANDLER}/{LIGHTS_READER}?snapshot_id={S1_ID}",
            headers=HEADERS,
        ) as resp:
            assert resp.status == 200
            s1_cell = await resp.json()
        async with session.get(
            f"{base}/matrix/readers/{LIGHTS_READER}?snapshot_id=snap-bogus",
            headers=HEADERS,
        ) as resp:
            assert resp.status == 200
            bogus = await resp.json()
        return {
            "current": current,
            "s1_reader": s1_reader,
            "s1_row": s1_row,
            "s1_cell": s1_cell,
            "bogus": bogus,
        }

    out = asyncio.run(_with_server(facade, fn))
    assert out["current"]["snapshot_id"] == S2_ID
    assert out["current"]["generated_at"] != grid1["generated_at"]
    assert out["current"]["reader_totals"][LIGHTS_READER]["known_contrib_w"] == pytest.approx(
        39.035
    )

    # The pinned reader drill replays the S1 grid, not the current S2 view.
    s1_reader = out["s1_reader"]
    assert s1_reader["generated_at"] == grid1["generated_at"]
    assert s1_reader["measured_w"] == pytest.approx(grid1_lights["measured_w"])
    assert s1_reader["known_contrib_w"] == pytest.approx(grid1_lights["known_contrib_w"])
    assert s1_reader["residual_w"] == grid1_lights["residual_w"]
    assert s1_reader["unknown_w"] == grid1_lights["unknown_w"]
    assert s1_reader["known_contributions"] == grid1_lights["known_contributions"]

    s1_row = out["s1_row"]
    assert s1_row["generated_at"] == grid1["generated_at"]
    s1_row_cell = next(
        c
        for c in s1_row["cells"]
        if c["row_id"] == AIR_HANDLER and c["reader_id"] == LIGHTS_READER
    )
    assert s1_row_cell["power"]["estimated_power_w"] == pytest.approx(137.141)
    assert s1_row_cell["confidence"]["freshness"] == pytest.approx(
        grid1_freshness, rel=1e-9
    )

    s1_cell = out["s1_cell"]
    assert s1_cell["cell"]["power"]["estimated_power_w"] == pytest.approx(137.141)
    assert s1_cell["cell"]["confidence"]["freshness"] == pytest.approx(
        grid1_freshness, rel=1e-9
    )

    # Unknown id still falls back to the current view with 200, never a 500.
    assert out["bogus"]["generated_at"] == out["current"]["generated_at"]
    assert out["bogus"]["measured_w"] == pytest.approx(749.423)

"""dev.60: bounded ``GET /residuals?reader_id=&limit=`` (device-page residual card).

Live dev.59 probe: the per-reader residual branch returned every stored
``reader_residual_series`` row for one reader (33,346 points / 7.54 MB for
``refoss_main_panel_lights_ct1``, 35,090 points / 7.96 MB for a plug), so the
device page's scoped "Residual decomposition" card had to download 7.5-8 MB on
a resource-limited Home Assistant box.

Contract pinned here:

* without ``limit``: unchanged (all points oldest first), plus additive
  ``points_total == len(points)`` and ``limit`` null;
* with ``limit=<n>``: ``n`` integers parse softly — invalid/non-numeric falls
  back to no limit (never 400/500 on the reader branch), out-of-range clamps
  to 1..500; ``points`` is the newest ``n`` points, still oldest-first; additive
  ``points_total`` (true stored count) and ``limit`` (applied integer limit);
* ``unknown_prior`` and ``diagnostics`` stay computed over the FULL series;
* nulls and sign stay preserved (never clamp, HB §18); unknown reader is a 200
  empty series, not 404;
* the real runtime/repository path reads only the bounded tail + SQL aggregates
  (no full-series load), and stub facades exposing only
  ``reader_residual_points(self, reader_id)`` keep working;
* the no-``reader_id`` component-history branch is unchanged.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from wattmosaic_engine.contracts import MeasurementBasis, ReaderResidualPoint
from wattmosaic_engine.residual import assignment_diagnostics

T0 = datetime(2026, 12, 31, tzinfo=UTC)
READER = "refoss_main_panel_lights_ct1"


def _point(
    reader: str,
    index: int,
    *,
    residual: float | None,
    baseline: float | None,
    dynamic: float | None,
) -> ReaderResidualPoint:
    return ReaderResidualPoint(
        reader_id=reader,
        at=T0 + timedelta(minutes=index),
        residual_w=residual,
        baseline_w=baseline,
        dynamic_w=dynamic,
        noise_sigma_w=None,
        topology_version_id="topo-1",
        basis=MeasurementBasis.CT_MEASURED,
    )


def _series(count: int = 40, reader: str = READER) -> list[ReaderResidualPoint]:
    out: list[ReaderResidualPoint] = []
    for i in range(count):
        residual = float((i % 7) - 3) * 10.0
        dynamic = float(i % 3) * 5.0
        out.append(
            _point(
                reader,
                i,
                residual=residual,
                baseline=residual - dynamic,
                dynamic=dynamic,
            )
        )
    return out



def _instant(value: str) -> datetime:
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def _expected_diagnostics(points: list[ReaderResidualPoint]) -> list[dict[str, Any]]:
    return [
        {
            "scope_reader_id": d.scope_reader_id,
            "day": d.day.isoformat(),
            "unexplained_share": d.unexplained_share,
            "subject_share": d.subject_share,
            "residual_share": d.residual_share,
        }
        for d in assignment_diagnostics(points)
    ]


def _decode_diagnostics(body: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "scope_reader_id": d["scope_reader_id"],
            "day": datetime.fromisoformat(d["day"]).isoformat(),
            "unexplained_share": d["unexplained_share"],
            "subject_share": d["subject_share"],
            "residual_share": d["residual_share"],
        }
        for d in body["diagnostics"]
    ]


def _assert_diagnostics_match(actual: list[dict[str, Any]], expected: list[dict[str, Any]]) -> None:
    assert len(actual) == len(expected)
    for got, want in zip(actual, expected, strict=True):
        assert got["scope_reader_id"] == want["scope_reader_id"]
        assert got["day"] == want["day"]
        for key in ("unexplained_share", "subject_share", "residual_share"):
            if want[key] is None:
                assert got[key] is None
            else:
                assert got[key] == pytest.approx(want[key], abs=1e-12)


async def _get(facade: Any, path: str) -> tuple[int, dict[str, Any]]:
    from aiohttp.test_utils import TestClient, TestServer
    from wattmosaic_engine.api.server import create_app

    app = create_app(facade)
    async with TestClient(TestServer(app)) as client:
        resp = await client.get(path)
        return resp.status, await resp.json()


def _stub_facade(points: list[ReaderResidualPoint], reader: str = READER) -> Any:
    """A facade with ONLY the original one-argument hook (no limit, no stats)."""
    from wattmosaic_engine.api.facade import StubFacade

    class StubResidualFacade(StubFacade):
        def reader_residual_points(self, reader_id: str):
            return list(points) if reader_id == reader else []

    return StubResidualFacade()


# --------------------------------------------------------------------------- #
# HTTP route over a plain stub facade (slice fallback)
# --------------------------------------------------------------------------- #


def test_reader_residual_limit_returns_newest_points_oldest_first_and_full_diagnostics() -> None:
    points = _series(40)
    facade = _stub_facade(points)
    expected = _expected_diagnostics(points)

    async def scenario() -> None:
        status_full, full = await _get(facade, f"/api/v1/residuals?reader_id={READER}")
        assert status_full == 200
        status, body = await _get(facade, f"/api/v1/residuals?reader_id={READER}&limit=5")
        assert status == 200

        # Newest 5, still oldest-first: t35..t39.
        assert [_instant(p["at"]) for p in body["points"]] == [p.at for p in points[35:]]
        assert body["points_total"] == 40
        assert body["limit"] == 5
        assert body["unknown_prior"]["scope_reader_id"] == READER
        # Diagnostics are computed over ALL 40 points, identical to the no-limit response.
        _assert_diagnostics_match(_decode_diagnostics(body), expected)
        _assert_diagnostics_match(_decode_diagnostics(full), expected)
        _assert_diagnostics_match(_decode_diagnostics(body), _decode_diagnostics(full))

    asyncio.run(scenario())


def test_reader_residual_without_limit_is_unchanged_plus_points_total() -> None:
    points = _series(40)
    facade = _stub_facade(points)

    async def scenario() -> None:
        status, body = await _get(facade, f"/api/v1/residuals?reader_id={READER}")
        assert status == 200
        assert [_instant(p["at"]) for p in body["points"]] == [p.at for p in points]
        assert [p["residual_w"] for p in body["points"]] == [p.residual_w for p in points]
        assert body["points_total"] == 40
        assert body.get("limit") is None
        assert body["unknown_prior"]["scope_reader_id"] == READER
        _assert_diagnostics_match(_decode_diagnostics(body), _expected_diagnostics(points))

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("query_limit", "expected_len", "expected_applied"),
    [
        ("1", 1, 1),
        ("500", 40, 500),
        ("0", 1, 1),
        ("-7", 1, 1),
        ("99999", 40, 500),
        ("abc", 40, None),
        ("2.5", 40, None),
        ("", 40, None),
    ],
)
def test_reader_residual_limit_boundaries_and_invalid_values(
    query_limit: str, expected_len: int, expected_applied: int | None
) -> None:
    points = _series(40)
    facade = _stub_facade(points)
    expected = _expected_diagnostics(points)

    async def scenario() -> None:
        status, body = await _get(
            facade, f"/api/v1/residuals?reader_id={READER}&limit={query_limit}"
        )
        assert status == 200
        assert len(body["points"]) == expected_len
        assert body["points_total"] == 40
        assert body.get("limit") == expected_applied
        if expected_len == 1:
            assert [_instant(p["at"]) for p in body["points"]] == [points[-1].at]
        else:
            assert [_instant(p["at"]) for p in body["points"]] == [p.at for p in points]
        # Diagnostics stay over the full 40-point series regardless of the slice.
        _assert_diagnostics_match(_decode_diagnostics(body), expected)

    asyncio.run(scenario())


def test_reader_residual_empty_and_unknown_reader_are_200_empty_series() -> None:
    facade = _stub_facade(_series(40))

    async def scenario() -> None:
        status, body = await _get(
            facade, "/api/v1/residuals?reader_id=unknown_reader&limit=5"
        )
        assert status == 200
        assert body["points"] == []
        assert body["points_total"] == 0
        assert body["limit"] == 5
        assert body["unknown_prior"]["scope_reader_id"] == "unknown_reader"
        assert body["diagnostics"] == []
        # Unknown reader without limit: additive total 0, limit null, not 404.
        status, body = await _get(facade, "/api/v1/residuals?reader_id=unknown_reader")
        assert status == 200
        assert body["points"] == []
        assert body["points_total"] == 0
        assert body.get("limit") is None

    asyncio.run(scenario())


def test_reader_residual_limit_preserves_nulls_and_signed_values() -> None:
    points = [
        _point(READER, 0, residual=None, baseline=None, dynamic=None),
        _point(READER, 1, residual=-125.0, baseline=None, dynamic=0.0),
        _point(READER, 2, residual=42.0, baseline=42.0, dynamic=0.0),
    ]
    facade = _stub_facade(points)

    async def scenario() -> None:
        status, body = await _get(
            facade, f"/api/v1/residuals?reader_id={READER}&limit=3"
        )
        assert status == 200
        by_at = {p["at"]: p for p in body["points"]}
        assert len(by_at) == 3
        # Null stays null, never 0; negative never clamped.
        assert [p["residual_w"] for p in body["points"]] == [None, -125.0, 42.0]
        assert body["points"][0]["baseline_w"] is None
        assert body["points"][0]["dynamic_w"] is None
        assert body["points"][1]["baseline_w"] is None
        assert body["points_total"] == 3
        assert body["limit"] == 3

    asyncio.run(scenario())


# --------------------------------------------------------------------------- #
# Bounded facade/runtime path: no unbounded read when the facade supports it
# --------------------------------------------------------------------------- #


def test_route_uses_bounded_facade_hook_and_series_info_without_unbounded_read() -> None:
    from wattmosaic_engine.api.facade import StubFacade

    points = _series(40)
    calls: list[tuple[str, Any]] = []

    class BoundedResidualFacade(StubFacade):
        def reader_residual_points(self, reader_id: str, *, limit: int | None = None):
            calls.append(("points", limit))
            if reader_id != READER:
                return []
            if limit is None:
                raise AssertionError("route asked for the unbounded series")
            return points[-limit:]

        def reader_residual_series_info(self, reader_id: str) -> dict[str, Any]:
            calls.append(("info", reader_id))
            if reader_id != READER:
                return {"points_total": 0, "diagnostics": []}
            return {
                "points_total": len(points),
                "diagnostics": list(assignment_diagnostics(points)),
            }

    async def scenario() -> None:
        status, body = await _get(
            BoundedResidualFacade(), f"/api/v1/residuals?reader_id={READER}&limit=5"
        )
        assert status == 200
        assert [_instant(p["at"]) for p in body["points"]] == [p.at for p in points[35:]]
        assert body["points_total"] == 40
        assert body["limit"] == 5
        _assert_diagnostics_match(_decode_diagnostics(body), _expected_diagnostics(points))
        # Only the aggregate info read and the bounded points read happened.
        assert calls == [("info", READER), ("points", 5)]

    asyncio.run(scenario())


def test_route_falls_back_when_info_hook_is_absent() -> None:
    """A facade with a bounded kwarg but no aggregate info still answers honestly."""
    from wattmosaic_engine.api.facade import StubFacade

    points = _series(40)
    calls: list[int | None] = []

    class BoundedOnlyFacade(StubFacade):
        def reader_residual_points(self, reader_id: str, *, limit: int | None = None):
            calls.append(limit)
            if reader_id != READER:
                return []
            return list(points) if limit is None else points[-limit:]

    async def scenario() -> None:
        status, body = await _get(
            BoundedOnlyFacade(), f"/api/v1/residuals?reader_id={READER}&limit=5"
        )
        assert status == 200
        assert [_instant(p["at"]) for p in body["points"]] == [p.at for p in points[35:]]
        assert body["points_total"] == 40
        assert body["limit"] == 5
        _assert_diagnostics_match(_decode_diagnostics(body), _expected_diagnostics(points))
        # Without an aggregate-info hook the full series is read once so the
        # total and diagnostics stay honest over all 40 points.
        assert calls == [None]

    asyncio.run(scenario())


def test_route_falls_back_when_info_hook_returns_no_total() -> None:
    """An unusable info hook never causes a bounded-only read with short diagnostics."""
    from wattmosaic_engine.api.facade import StubFacade

    points = _series(40)
    calls: list[int | None] = []

    class UnusableInfoFacade(StubFacade):
        def reader_residual_points(self, reader_id: str, *, limit: int | None = None):
            calls.append(limit)
            if reader_id != READER:
                return []
            return list(points) if limit is None else points[-limit:]

        def reader_residual_series_info(self, reader_id: str) -> dict[str, Any]:
            return {}  # no points_total: unusable

    async def scenario() -> None:
        status, body = await _get(
            UnusableInfoFacade(), f"/api/v1/residuals?reader_id={READER}&limit=5"
        )
        assert status == 200
        assert [_instant(p["at"]) for p in body["points"]] == [p.at for p in points[35:]]
        assert body["points_total"] == 40
        assert body["limit"] == 5
        _assert_diagnostics_match(_decode_diagnostics(body), _expected_diagnostics(points))
        assert calls == [None]

    asyncio.run(scenario())


# --------------------------------------------------------------------------- #
# Repository and runtime bounded readers
# --------------------------------------------------------------------------- #


def test_repository_series_tail_and_stats_are_bounded_and_exact(tmp_path: Path) -> None:
    from wattmosaic_engine.storage.database import Database

    db = Database(tmp_path / "residual-limit.db")
    try:
        points = _series(40)
        # Add a null-residual row and another reader to prove isolation.
        points.append(_point(READER, 40, residual=None, baseline=None, dynamic=None))
        other = [
            _point("other_reader", i, residual=float(i), baseline=float(i), dynamic=0.0)
            for i in range(3)
        ]
        assert db.repos.residual.put_points(points + other) == len(points) + len(other)

        tail = db.repos.residual.series_tail(READER, 5)
        assert [row["at"] for row in tail] == [
            (T0 + timedelta(minutes=i)).astimezone(UTC).isoformat() for i in range(36, 41)
        ]
        assert [row["residual_w"] for row in tail] == [p.residual_w for p in points[36:41]]
        assert tail[-1]["residual_w"] is None
        assert all(row["reader_id"] == READER for row in tail)

        # Bounded read larger than the series returns everything oldest-first.
        everything = db.repos.residual.series_tail(READER, 500)
        assert len(everything) == 41
        assert everything[-1]["residual_w"] is None
        assert db.repos.residual.series_tail("missing", 5) == []

        stats = db.repos.residual.series_stats(READER)
        observed = [p for p in points if p.residual_w is not None]
        assert stats["total"] == 41
        assert stats["observed"] == 40
        assert stats["total_abs_w"] == pytest.approx(
            sum(abs(float(p.residual_w)) for p in observed)
        )
        assert stats["unexplained_abs_w"] == pytest.approx(
            sum(
                abs(float(p.dynamic_w))
                for p in observed
                if p.dynamic_w is not None
            )
        )
        assert stats["steady_abs_w"] == pytest.approx(
            sum(
                abs(float(p.residual_w) - float(p.dynamic_w))
                for p in observed
                if p.dynamic_w is not None
            )
        )
        # The newest observed point is the last non-null row (index 39), not the null row.
        assert stats["last_observed_at"] == T0 + timedelta(minutes=39)

        empty = db.repos.residual.series_stats("missing")
        assert empty == {
            "total": 0,
            "observed": 0,
            "total_abs_w": 0.0,
            "unexplained_abs_w": 0.0,
            "steady_abs_w": 0.0,
            "last_observed_at": None,
        }
    finally:
        db.close()


def test_runtime_bounded_reader_and_series_info_avoid_unbounded_series(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from wattmosaic_engine.config.settings import EngineConfig
    from wattmosaic_engine.main import EngineCore
    from wattmosaic_engine.storage.database import Database

    path = tmp_path / "runtime-limit.db"
    db = Database(path)
    try:
        core = EngineCore(
            EngineConfig(database_path=str(path), ha_token="x", learning_enabled=False),
            db,
            clock=lambda: T0,
        )
        points = _series(40)
        points.append(_point(READER, 40, residual=None, baseline=None, dynamic=None))
        db.repos.residual.put_points(points)

        all_points = core.reader_residual_points(READER)
        assert len(all_points) == 41
        assert [p.at for p in all_points[:3]] == [p.at for p in points[:3]]
        assert all_points[-1].residual_w is None

        # The bounded read must not touch the unbounded repository series().
        def _unbounded_forbidden(*_args: Any, **_kwargs: Any) -> Any:
            raise AssertionError("unbounded series() called for a bounded read")

        monkeypatch.setattr(db.repos.residual, "series", _unbounded_forbidden)
        tail = core.reader_residual_points(READER, limit=5)
        assert [p.at for p in tail] == [p.at for p in points[36:41]]
        assert [p.residual_w for p in tail] == [p.residual_w for p in points[36:41]]
        assert tail[-1].residual_w is None

        info = core.reader_residual_series_info(READER)
        assert info["points_total"] == 41
        expected = assignment_diagnostics(points)
        assert len(info["diagnostics"]) == len(expected) == 1
        got = info["diagnostics"][0]
        want = expected[0]
        assert got.scope_reader_id == want.scope_reader_id
        assert got.day == want.day
        for key in ("unexplained_share", "subject_share", "residual_share"):
            assert getattr(got, key) == pytest.approx(getattr(want, key), abs=1e-12)

        missing = core.reader_residual_series_info("missing")
        assert missing == {"points_total": 0, "diagnostics": []}
        assert core.reader_residual_points("missing", limit=5) == []
    finally:
        db.close()


def test_http_route_over_real_engine_core_is_bounded(tmp_path: Path) -> None:
    from wattmosaic_engine.config.settings import EngineConfig
    from wattmosaic_engine.main import EngineCore
    from wattmosaic_engine.storage.database import Database

    path = tmp_path / "core-route-limit.db"
    db = Database(path)
    try:
        core = EngineCore(
            EngineConfig(database_path=str(path), ha_token="x", learning_enabled=False),
            db,
            clock=lambda: T0,
        )
        points = _series(40)
        db.repos.residual.put_points(points)

        async def scenario() -> None:
            status, body = await _get(core, f"/api/v1/residuals?reader_id={READER}&limit=5")
            assert status == 200
            assert [_instant(p["at"]) for p in body["points"]] == [p.at for p in points[35:]]
            assert body["points_total"] == 40
            assert body["limit"] == 5
            _assert_diagnostics_match(_decode_diagnostics(body), _expected_diagnostics(points))

            status, full = await _get(core, f"/api/v1/residuals?reader_id={READER}")
            assert status == 200
            assert len(full["points"]) == 40
            assert full["points_total"] == 40
            assert full.get("limit") is None
            _assert_diagnostics_match(
                _decode_diagnostics(full), _decode_diagnostics(body)
            )

        asyncio.run(scenario())
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# No-reader_id component history branch unchanged
# --------------------------------------------------------------------------- #


def test_component_history_branch_without_reader_id_is_unchanged() -> None:
    from wattmosaic_engine.api.facade import StubFacade

    async def scenario() -> None:
        # No reader_id: the global component payload, not the points shape.
        status, body = await _get(StubFacade(), "/api/v1/residuals")
        assert status == 200
        assert "components" in body
        assert "points" not in body
        assert "points_total" not in body
        assert body["window_hours"] == 24.0

        # Its parameter convention is untouched: non-numeric/zero limit -> 400.
        for bad in ("abc", "0", "99999"):
            status, _ = await _get(StubFacade(), f"/api/v1/residuals?limit={bad}")
            assert status == 400

        status, body = await _get(StubFacade(), "/api/v1/residuals?hours=6&limit=100")
        assert status == 200
        assert body["window_hours"] == 6.0
        assert "components" in body

    asyncio.run(scenario())

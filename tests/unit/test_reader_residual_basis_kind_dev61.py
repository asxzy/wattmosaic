"""dev.61: additive ``basis_kind: "signed_residual"`` on the reader residual payload.

Round 15 Chloe F1 (MINOR): on dev.60 every device page with a source reader
renders its residual decomposition card from
``GET /api/v1/residuals?reader_id=<id>&limit=25``, but all 350/350 rows printed
``Basis: unknown — no residual model yet`` while Overview (global
``/residuals`` components) printed ``Basis: signed residual — unexplained load
(basis_kind signed_residual)`` for the same kind of value.  The reader-points
payload had no top-level ``basis_kind`` at all.

Contract pinned here:

* every response of the ``?reader_id=`` branch carries the additive top-level
  ``basis_kind == "signed_residual"``: with ``limit=``, without ``limit=``, and
  for an unknown/empty reader;
* ``points`` are untouched ``ReaderResidualPoint`` objects (each point's
  ``basis`` is its stored measurement basis, e.g. ``ct_measured`` /
  ``unknown``, never rewritten to ``signed_residual``);
* ``points_total``, ``limit`` (only when asked), ``unknown_prior`` and
  ``diagnostics`` are unchanged;
* stub facades exposing only ``reader_residual_points(self, reader_id)`` still
  work and receive ``basis_kind``;
* the no-``reader_id`` global component-history branch is unchanged;
* nulls stay null and negative residuals stay signed (no clamping, HB §18).
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from wattmosaic_engine.contracts import MeasurementBasis, ReaderResidualPoint
from wattmosaic_engine.residual import assignment_diagnostics

T0 = datetime(2026, 12, 31, tzinfo=UTC)
READER = "refoss_main_panel_lights_ct1"

POINT_KEYS = {
    "reader_id",
    "at",
    "residual_w",
    "baseline_w",
    "dynamic_w",
    "noise_sigma_w",
    "topology_version_id",
    "basis",
}


def _point(
    reader: str,
    index: int,
    *,
    residual: float | None,
    baseline: float | None,
    dynamic: float | None,
    basis: MeasurementBasis = MeasurementBasis.CT_MEASURED,
) -> ReaderResidualPoint:
    return ReaderResidualPoint(
        reader_id=reader,
        at=T0 + timedelta(minutes=index),
        residual_w=residual,
        baseline_w=baseline,
        dynamic_w=dynamic,
        noise_sigma_w=None,
        topology_version_id="topo-1",
        basis=basis,
    )


def _series(count: int = 40, reader: str = READER) -> list[ReaderResidualPoint]:
    out: list[ReaderResidualPoint] = []
    for i in range(count):
        residual = float((i % 7) - 3) * 10.0
        dynamic = float(i % 3) * 5.0
        basis = MeasurementBasis.UNKNOWN if i % 2 else MeasurementBasis.CT_MEASURED
        out.append(
            _point(
                reader,
                i,
                residual=residual,
                baseline=residual - dynamic,
                dynamic=dynamic,
                basis=basis,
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


def test_reader_residual_limit_payload_carries_signed_residual_basis_kind() -> None:
    points = _series(40)
    facade = _stub_facade(points)
    expected = _expected_diagnostics(points)

    async def scenario() -> None:
        status, body = await _get(facade, f"/api/v1/residuals?reader_id={READER}&limit=5")
        assert status == 200
        assert body["basis_kind"] == "signed_residual"
        # Points are still the newest 5, oldest-first.
        assert [_instant(p["at"]) for p in body["points"]] == [p.at for p in points[35:]]
        assert body["points_total"] == 40
        assert body["limit"] == 5
        assert body["unknown_prior"]["scope_reader_id"] == READER
        _assert_diagnostics_match(_decode_diagnostics(body), expected)
        # Each point's keys are unchanged; ``basis`` stays its own stored
        # measurement basis (never rewritten to signed_residual).
        for got, want in zip(body["points"], points[35:], strict=True):
            assert set(got) == POINT_KEYS
            assert got["basis"] == want.basis.value
        assert {p["basis"] for p in body["points"]} == {"ct_measured", "unknown"}
        assert all(p["basis"] != "signed_residual" for p in body["points"])

    asyncio.run(scenario())


def test_reader_residual_full_series_payload_carries_signed_residual_basis_kind() -> None:
    points = _series(40)
    facade = _stub_facade(points)

    async def scenario() -> None:
        status, body = await _get(facade, f"/api/v1/residuals?reader_id={READER}")
        assert status == 200
        assert body["basis_kind"] == "signed_residual"
        assert [_instant(p["at"]) for p in body["points"]] == [p.at for p in points]
        assert [p["residual_w"] for p in body["points"]] == [p.residual_w for p in points]
        assert body["points_total"] == 40
        assert "limit" not in body
        assert body["unknown_prior"]["scope_reader_id"] == READER
        _assert_diagnostics_match(_decode_diagnostics(body), _expected_diagnostics(points))
        for got, want in zip(body["points"], points, strict=True):
            assert set(got) == POINT_KEYS
            assert got["basis"] == want.basis.value
        assert all(p["basis"] != "signed_residual" for p in body["points"])

    asyncio.run(scenario())


def test_reader_residual_unknown_reader_payload_carries_signed_residual_basis_kind() -> None:
    facade = _stub_facade(_series(40))

    async def scenario() -> None:
        status, body = await _get(
            facade, "/api/v1/residuals?reader_id=unknown_reader&limit=5"
        )
        assert status == 200
        assert body["points"] == []
        assert body["points_total"] == 0
        assert body["limit"] == 5
        assert body["basis_kind"] == "signed_residual"
        assert body["unknown_prior"]["scope_reader_id"] == "unknown_reader"
        assert body["diagnostics"] == []

        status, body = await _get(facade, "/api/v1/residuals?reader_id=unknown_reader")
        assert status == 200
        assert body["points"] == []
        assert body["points_total"] == 0
        assert "limit" not in body
        assert body["basis_kind"] == "signed_residual"
        assert body["unknown_prior"]["scope_reader_id"] == "unknown_reader"
        assert body["diagnostics"] == []

    asyncio.run(scenario())


def test_reader_residual_one_arg_stub_facade_still_works_and_gets_basis_kind() -> None:
    from wattmosaic_engine.api.facade import StubFacade

    points = _series(3)
    calls: list[str] = []

    class OneArgFacade(StubFacade):
        def reader_residual_points(self, reader_id: str):
            calls.append(reader_id)
            return list(points) if reader_id == READER else []

    async def scenario() -> None:
        status, body = await _get(
            OneArgFacade(), f"/api/v1/residuals?reader_id={READER}&limit=2"
        )
        assert status == 200
        assert "basis_kind" in body
        assert body["basis_kind"] == "signed_residual"
        assert body["points_total"] == 3
        assert [_instant(p["at"]) for p in body["points"]] == [p.at for p in points[-2:]]
        assert calls == [READER]

    asyncio.run(scenario())


def test_global_residual_components_branch_without_reader_id_is_unchanged() -> None:
    from wattmosaic_engine.api.facade import StubFacade

    class GlobalFacade(StubFacade):
        def residual_components(self, *, hours: float = 24.0, limit: int = 500):
            return {
                "window_hours": float(hours),
                "count": 1,
                "components": [
                    {
                        "reader_id": READER,
                        "residual_w": -125.0,
                        "basis_kind": "signed_residual",
                    }
                ],
                "basis_kind": "signed_residual",
                "definition": "Residual, not measured power: R_r = ...",
                "aggregation": "newest_rows_in_window",
                "note": "A residual is signed: ...",
            }

    async def scenario() -> None:
        status, body = await _get(GlobalFacade(), "/api/v1/residuals")
        assert status == 200
        assert body == {
            "window_hours": 24.0,
            "count": 1,
            "components": [
                {
                    "reader_id": READER,
                    "residual_w": -125.0,
                    "basis_kind": "signed_residual",
                }
            ],
            "basis_kind": "signed_residual",
            "definition": "Residual, not measured power: R_r = ...",
            "aggregation": "newest_rows_in_window",
            "note": "A residual is signed: ...",
        }
        assert "points" not in body
        assert "points_total" not in body
        assert "limit" not in body

    asyncio.run(scenario())


def test_reader_residual_basis_kind_keeps_nulls_and_negative_values() -> None:
    points = [
        _point(READER, 0, residual=None, baseline=None, dynamic=None),
        _point(READER, 1, residual=-125.0, baseline=None, dynamic=0.0),
        _point(READER, 2, residual=42.0, baseline=42.0, dynamic=0.0),
    ]
    facade = _stub_facade(points)

    async def scenario() -> None:
        status, body = await _get(facade, f"/api/v1/residuals?reader_id={READER}&limit=3")
        assert status == 200
        assert body["basis_kind"] == "signed_residual"
        assert [p["residual_w"] for p in body["points"]] == [None, -125.0, 42.0]
        assert body["points"][0]["baseline_w"] is None
        assert body["points"][0]["dynamic_w"] is None
        assert body["points"][1]["baseline_w"] is None
        assert body["points_total"] == 3
        assert body["limit"] == 3

    asyncio.run(scenario())

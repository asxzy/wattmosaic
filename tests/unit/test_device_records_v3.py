"""Item 182: ``GET /api/v1/devices/{id}/records`` reads the v3 interpretation chain.

The legacy ``GET /devices/{id}/records`` route served rows from the contract-2
``inference_records`` table (empty since the 3.0 cutover) instead of the v3
``event_inference_records`` chain written by the runtime, so every device
answered ``[]``.  These tests pin the v3 read surface end to end:

* storage: newest ``limit`` records whose ``result_json.device_estimates`` has a
  matching ``subject_id``, returned oldest first; a numeric ``subject_id`` 5
  never matches string ``"5"``; component entries with the same ``subject_id``
  match like device entries;
* the exposed entry keeps the record fields, the matched estimate fields and
  the cheap legacy aliases, and keeps the estimate status distinct from the
  record status;
* malformed ``result_json`` rows are skipped rather than raised;
* unknown devices and direct-measured plugs with no v3 records answer ``[]``;
* the ``EngineCore`` facade method, the ``NullFacade`` 503 and the real HTTP
  route (limit validation and the to_thread call shape);
* the unregistered ``events.device_records`` handler agrees with the same
  limit/fallback rules.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from wattmosaic_engine.api.routes import events as event_routes
from wattmosaic_engine.api.server import API_PREFIX, FACADE_KEY, APIServer, NullFacade
from wattmosaic_engine.config.settings import EngineConfig
from wattmosaic_engine.contracts import (
    Bounds,
    ConfidenceVectorV3,
    DeviceEstimate,
    EstimateStatus,
    EventGroupStatus,
    EventInferenceRecord,
    EvidenceRef,
    IdentifiabilityStatus,
    InferenceMethod,
    JointInferenceResult,
    VersionTriple,
)
from wattmosaic_engine.main import EngineCore
from wattmosaic_engine.storage.database import Database

H0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
VT = VersionTriple(
    topology_version_id="topo-1", mapping_version_id="map-1", model_set_id="mset-1"
)
TOILET = "dev_auto_basement_bathroom_basement_bathroom_toilet_pot_lights"
OTHER = "dev_auto_kitchen_kitchen_fridge"
PLUG = "pd_from_ha_2b1a8126a74b6d8e4baab1d4ac93c8bf"
TOKEN = "records-test-token"
HEADERS = {"X-API-Token": TOKEN}


def _core(tmp_path: Path) -> tuple[EngineCore, Database]:
    db = Database(tmp_path / "records.db")
    config = EngineConfig(
        database_path=str(tmp_path / "records.db"),
        ha_token="not-used",
    )
    return EngineCore(config, db, clock=lambda: H0), db


def _estimate(
    subject_id: str = TOILET,
    *,
    point_w: float | None = 42.0,
    subject_kind: str = "device",
    status: EstimateStatus = EstimateStatus.ESTIMATED,
    identifiability: IdentifiabilityStatus = IdentifiabilityStatus.IDENTIFIABLE,
    group_id: str | None = None,
    method: InferenceMethod = InferenceMethod.JOINT_DELTA,
    unavailable_reason: str | None = None,
    updated_at: datetime | None = None,
) -> DeviceEstimate:
    if point_w is None:
        status = EstimateStatus.UNKNOWN
        method = InferenceMethod.NONE
    return DeviceEstimate(
        subject_kind=subject_kind,  # type: ignore[arg-type]
        subject_id=subject_id,
        point_w=point_w,
        bounds=Bounds(lower_w=0.0, upper_w=100.0, basis="non_negativity")
        if point_w is not None
        else Bounds(lower_w=None, upper_w=100.0, basis="non_negativity"),
        status=status,
        identifiability=identifiability,
        group_id=group_id,
        method=method,
        confidence=ConfidenceVectorV3(measurement_quality=0.9),
        source_reader_ids=["ct_a"],
        evidence_refs=[EvidenceRef(kind="event_evidence", id="evd-1")],
        versions=VT,
        updated_at=updated_at or H0,
        unavailable_reason=unavailable_reason,
    )


def _record(
    revision: int,
    *,
    group_id: str = "grp-1",
    previous: str | None = None,
    estimates: list[DeviceEstimate] | None = None,
    status: EventGroupStatus = EventGroupStatus.PROVISIONAL,
    reason: str = "initial",
    created_at: datetime | None = None,
) -> EventInferenceRecord:
    at = created_at or (H0 + timedelta(minutes=revision))
    result = JointInferenceResult(
        event_group_id=group_id,
        event_group_revision=revision,
        status=status,
        device_estimates=estimates if estimates is not None else [_estimate()],
        group_estimates=[],
        unknown_estimates=[],
        candidates=[],
        matches={},
        residual_w_by_reader={"ct_a": 0.0},
        versions=VT,
        computed_at=at,
    )
    return EventInferenceRecord(
        record_id=f"rec-{group_id}-{revision}",
        event_group_id=group_id,
        interpretation_revision=revision,
        previous_record_id=previous,
        result=result,
        reason=reason,
        created_at=at,
    )


def _seed(repo: Any, records: list[EventInferenceRecord]) -> None:
    for record in records:
        repo.put_record(record)


# --------------------------------------------------------------------------- #
# Storage repository
# --------------------------------------------------------------------------- #


def test_repository_returns_chain_oldest_first_and_filters_by_subject(tmp_path: Path) -> None:
    db = Database(tmp_path / "chain.db")
    try:
        repo = db.repos.evidence
        first = _record(1, reason="initial", status=EventGroupStatus.PROVISIONAL)
        second = _record(
            2,
            previous=first.record_id,
            reason="late_data",
            status=EventGroupStatus.REVISED,
            estimates=[
                _estimate(point_w=55.0, status=EstimateStatus.ESTIMATED),
                _estimate("other-subject", point_w=10.0),
            ],
        )
        third = _record(
            1,
            group_id="grp-2",
            reason="window_closed",
            status=EventGroupStatus.CONFIRMED,
            created_at=H0 + timedelta(minutes=30),
            estimates=[_estimate(point_w=None, identifiability=IdentifiabilityStatus.NON_IDENTIFIABLE)],
        )
        other = _record(
            1,
            group_id="grp-other",
            created_at=H0 + timedelta(minutes=40),
            estimates=[_estimate(OTHER, point_w=120.0)],
        )
        _seed(repo, [first, second, third, other])

        rows = repo.device_records_from_v3(TOILET)
        assert [r["record_id"] for r in rows] == [
            first.record_id,
            second.record_id,
            third.record_id,
        ]
        assert all(r["device_id"] == TOILET for r in rows)
        # Newest limit keeps the newest rows, still returned oldest-first.
        limited = repo.device_records_from_v3(TOILET, limit=2)
        assert [r["record_id"] for r in limited] == [second.record_id, third.record_id]
        assert repo.device_records_from_v3(TOILET, limit=1)[0]["record_id"] == third.record_id
        # A subject that is not in any estimate is empty, never fabricated.
        assert repo.device_records_from_v3("unknown-device") == []
        assert repo.device_records_from_v3("") == []
    finally:
        db.close()


def test_repository_matches_component_entries_with_the_same_subject_id(tmp_path: Path) -> None:
    db = Database(tmp_path / "component.db")
    try:
        repo = db.repos.evidence
        record = _record(
            1,
            estimates=[
                _estimate(TOILET, subject_kind="component", point_w=12.0),
            ],
        )
        repo.put_record(record)
        rows = repo.device_records_from_v3(TOILET)
        assert [r["record_id"] for r in rows] == [record.record_id]
        assert rows[0]["point_w"] == 12.0
    finally:
        db.close()


def test_repository_numeric_subject_id_never_matches_string_id(tmp_path: Path) -> None:
    """JSON ``5`` is not the string ``"5"``; a device id ``"d"`` never matches."""
    db = Database(tmp_path / "numeric.db")
    try:
        repo = db.repos.evidence
        numeric = _record(1, group_id="grp-num", estimates=[])
        key = "num-1"
        # Build a raw result_json with a numeric subject_id (the contract model
        # requires str, so a malformed/foreign row is inserted directly).
        payload = json.loads(numeric.model_dump_json())["result"]
        payload["device_estimates"] = [
            {
                "subject_kind": "device",
                "subject_id": 5,
                "point_w": 3.0,
                "bounds": {"lower_w": 0.0, "upper_w": 10.0, "basis": "non_negativity"},
                "status": "estimated",
                "identifiability": "identifiable",
                "method": "joint_delta",
                "confidence": {"measurement_quality": 0.9},
                "source_reader_ids": ["ct_a"],
                "evidence_refs": [],
                "versions": VT.model_dump(mode="json"),
                "updated_at": H0.isoformat(),
            }
        ]
        raw = db._conn
        with db._lock:
            raw.execute(
                "INSERT INTO event_inference_records(record_id, event_group_id, "
                "interpretation_revision, previous_record_id, result_json, reason, created_at) "
                "VALUES(?,?,?,?,?,?,?)",
                (key, "grp-num", 1, None, json.dumps(payload), "initial", H0.isoformat()),
            )
        # Neither the string spelling nor a different device matches JSON 5.
        assert repo.device_records_from_v3("5") == []
        assert repo.device_records_from_v3("d") == []
        # Sanity: the SQL predicate itself treats 5 as non-text (whereas
        # JSON ``"5"`` is text and would match).
        matched = raw.execute(
            "SELECT record_id FROM event_inference_records r WHERE EXISTS ("
            "SELECT 1 FROM json_each(r.result_json, '$.device_estimates') de "
            "WHERE de.type='object' AND json_type(de.value, '$.subject_id')='text' "
            "AND json_extract(de.value, '$.subject_id')=?)",
            ("5",),
        ).fetchall()
        assert matched == []
    finally:
        db.close()


def test_repository_skips_malformed_result_rows_without_raising(tmp_path: Path) -> None:
    db = Database(tmp_path / "malformed.db")
    try:
        repo = db.repos.evidence
        good = _record(1, group_id="grp-good")
        repo.put_record(good)
        with db._lock:
            for key, payload in (
                ("bad-json", "{not json"),
                ("null-json", "null"),
                ("list-json", "[]"),
                ("bad-arr", json.dumps({"device_estimates": [{"subject_id": TOILET}, "x", None, 4]})),
                ("null-arr", json.dumps({"device_estimates": None})),
                ("text-arr", json.dumps({"device_estimates": "oops"})),
            ):
                db._conn.execute(
                    "INSERT INTO event_inference_records(record_id, event_group_id, "
                    "interpretation_revision, previous_record_id, result_json, reason, created_at) "
                    "VALUES(?,?,?,?,?,?,?)",
                    (key, f"grp-{key}", 1, None, payload, "initial", H0.isoformat()),
                )
        rows = repo.device_records_from_v3(TOILET)
        # The one structurally valid matching element is surfaced (partial rows
        # render rather than crash); malformed payloads are skipped.
        assert any(r["record_id"] == good.record_id for r in rows)
        for r in rows:
            json.dumps(r, default=str)
    finally:
        db.close()


def test_repository_selects_newest_limit_before_returning_ascending(tmp_path: Path) -> None:
    db = Database(tmp_path / "limit.db")
    try:
        repo = db.repos.evidence
        chain: list[EventInferenceRecord] = []
        for i in range(1, 8):
            chain.append(
                _record(
                    i,
                    previous=None if i == 1 else chain[-1].record_id,
                    created_at=H0 + timedelta(seconds=i),
                    reason="initial" if i == 1 else "late_data",
                )
            )
        _seed(repo, chain)
        rows = repo.device_records_from_v3(TOILET, limit=3)
        assert [r["interpretation_revision"] for r in rows] == [5, 6, 7]
        # The default is 200; an oversized limit is clamped to 5000.
        assert len(repo.device_records_from_v3(TOILET, limit=5000)) == 7
        assert len(repo.device_records_from_v3(TOILET, limit=200)) == 7
        assert len(repo.device_records_from_v3(TOILET, limit=0)) == 1
    finally:
        db.close()


def test_repository_entry_shape_and_legacy_aliases(tmp_path: Path) -> None:
    db = Database(tmp_path / "shape.db")
    try:
        repo = db.repos.evidence
        first = _record(1, reason="initial", status=EventGroupStatus.PROVISIONAL)
        updated = H0 + timedelta(minutes=5)
        second = _record(
            2,
            previous=first.record_id,
            reason="late_data",
            status=EventGroupStatus.REVISED,
            created_at=H0 + timedelta(minutes=10),
            estimates=[
                _estimate(
                    point_w=77.5,
                    status=EstimateStatus.ESTIMATED,
                    identifiability=IdentifiabilityStatus.IDENTIFIABLE,
                    group_id="grp-shared",
                    unavailable_reason=None,
                    updated_at=updated,
                )
            ],
        )
        last = _record(
            3,
            previous=second.record_id,
            reason="window_closed",
            status=EventGroupStatus.CONFIRMED,
            created_at=H0 + timedelta(minutes=20),
            estimates=[
                _estimate(
                    point_w=None,
                    identifiability=IdentifiabilityStatus.NON_IDENTIFIABLE,
                    group_id="grp-shared",
                    unavailable_reason="shared_ct_mapping_unconfirmed",
                )
            ],
        )
        _seed(repo, [first, second, last])
        rows = repo.device_records_from_v3(TOILET)
        assert len(rows) == 3
        row = rows[1]
        # Record fields.
        assert row["record_id"] == second.record_id
        assert row["event_group_id"] == "grp-1"
        assert row["interpretation_revision"] == 2
        assert row["previous_record_id"] == first.record_id
        assert row["reason"] == "late_data"
        assert row["created_at"] == second.created_at.isoformat()
        # Record status from result_json stays distinct from the estimate status.
        assert row["status"] == "revised"
        assert row["record_status"] == "revised"
        assert row["result_status"] == "revised"
        assert row["estimate_status"] == "estimated"
        assert row["status"] != row["estimate_status"]
        # Estimate fields on the entry.
        assert row["point_w"] == 77.5
        assert row["identifiability"] == "identifiable"
        assert row["method"] == "joint_delta"
        assert row["bounds"] == {"lower_w": 0.0, "upper_w": 100.0, "basis": "non_negativity"}
        assert row["confidence"]["measurement_quality"] == 0.9
        assert row["unavailable_reason"] is None
        assert row["versions"] == VT.model_dump(mode="json")
        assert datetime.fromisoformat(row["updated_at"].replace("Z", "+00:00")) == updated
        assert row["estimate"]["subject_id"] == TOILET
        assert row["estimate"]["status"] == "estimated"
        assert row["device_estimates"] == [row["estimate"]]
        assert row["event_group_revision"] == 2
        assert row["result_id"] == second.result.result_id
        # Legacy aliases stay cheap.
        assert row["device_id"] == TOILET
        assert row["timestamp"] == second.created_at.isoformat()
        assert row["revision"] == 2
        assert row["power_w"] == 77.5
        assert row["previous_power_w"] == 42.0
        assert isinstance(row["confidence_json"], str)
        assert json.loads(row["confidence_json"])["measurement_quality"] == 0.9
        # Absent remains None, never 0 (HB §18).
        last_row = rows[2]
        assert last_row["point_w"] is None
        assert last_row["estimate_status"] == "unknown"
        assert last_row["status"] == "confirmed"
        assert last_row["unavailable_reason"] == "shared_ct_mapping_unconfirmed"
        assert last_row["previous_power_w"] == 77.5
        assert rows[0]["previous_power_w"] is None
        # Every value is JSON-safe.
        json.dumps(rows)
    finally:
        db.close()


def test_repository_checks_query_plan_uses_created_index_not_table_scan(tmp_path: Path) -> None:
    db = Database(tmp_path / "plan.db")
    try:
        repo = db.repos.evidence
        _seed(repo, [_record(1)])
        plan = db._conn.execute(
            "EXPLAIN QUERY PLAN SELECT * FROM event_inference_records r WHERE "
            + repo._DEVICE_RECORD_WHERE
            + " ORDER BY r.created_at DESC, r.event_group_id DESC, "
            "r.interpretation_revision DESC, r.record_id DESC LIMIT ?",
            (TOILET, 200),
        ).fetchall()
        details = [str(row[3]) for row in plan]
        assert not any(d.strip() == "SCAN event_inference_records" for d in details), details
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# EngineCore facade, NullFacade and HTTP route
# --------------------------------------------------------------------------- #


def test_core_inference_records_serves_the_v3_chain(tmp_path: Path) -> None:
    core, db = _core(tmp_path)
    try:
        repo = db.repos.evidence
        first = _record(1, reason="initial", status=EventGroupStatus.PROVISIONAL)
        second = _record(2, previous=first.record_id, reason="window_closed",
                         status=EventGroupStatus.CONFIRMED,
                         created_at=H0 + timedelta(minutes=10))
        _seed(repo, [first, second])
        # The legacy table stays empty, proving the route no longer reads it.
        assert db.inference_records_for_device(TOILET) == []
        rows = core.inference_records(TOILET)
        assert [r["record_id"] for r in rows] == [first.record_id, second.record_id]
        assert rows[-1]["point_w"] == 42.0
        assert core.inference_records(TOILET, limit=1)[0]["record_id"] == second.record_id
        # Unknown device, empty id and a direct-measured plug with no records.
        assert core.inference_records("unknown-device") == []
        assert core.inference_records("") == []
        assert core.inference_records(PLUG) == []
    finally:
        db.close()


def test_core_inference_records_survives_a_missing_evidence_repository() -> None:
    from types import SimpleNamespace

    core = SimpleNamespace(inference_records=EngineCore.inference_records.__get__(
        SimpleNamespace(db=SimpleNamespace(repos=None))
    ))
    assert core.inference_records(TOILET) == []


async def _with_server(core: EngineCore, fn: Any) -> Any:
    server = APIServer(core, host="127.0.0.1", port=0, api_token=TOKEN)
    await server.start()
    try:
        async with aiohttp.ClientSession(headers=HEADERS) as session:
            return await fn(session, f"http://127.0.0.1:{server.port}{API_PREFIX}")
    finally:
        await server.stop()


async def _get(session: aiohttp.ClientSession, url: str) -> tuple[int, Any]:
    async with session.get(url) as resp:
        return resp.status, await resp.json(content_type=None)


def test_http_device_records_route_serves_the_v3_chain_and_validates_limit(
    tmp_path: Path,
) -> None:
    core, db = _core(tmp_path)
    try:
        repo = db.repos.evidence
        first = _record(1, reason="initial", status=EventGroupStatus.PROVISIONAL)
        second = _record(2, previous=first.record_id, reason="late_data",
                         status=EventGroupStatus.REVISED,
                         created_at=H0 + timedelta(minutes=5))
        _seed(repo, [first, second])

        async def fn(session: aiohttp.ClientSession, base: str) -> None:
            status, body = await _get(session, f"{base}/devices/{TOILET}/records")
            assert status == 200
            assert [r["record_id"] for r in body] == [first.record_id, second.record_id]
            assert body[0]["device_id"] == TOILET
            assert body[0]["point_w"] == 42.0
            assert body[0]["status"] == "provisional"
            assert body[0]["estimate_status"] == "estimated"

            status, body = await _get(session, f"{base}/devices/{TOILET}/records?limit=1")
            assert status == 200
            assert [r["record_id"] for r in body] == [second.record_id]

            status, body = await _get(session, f"{base}/devices/{PLUG}/records")
            assert status == 200 and body == []

            for bad in ("abc", "0", "5001", "-2", "nan", "inf"):
                status, body = await _get(
                    session, f"{base}/devices/{TOILET}/records?limit={bad}"
                )
                assert status == 400, (bad, body)

        asyncio.run(_with_server(core, fn))
    finally:
        db.close()


def test_http_device_records_route_answers_503_without_a_backend() -> None:
    app = web.Application()
    app[FACADE_KEY] = NullFacade()
    request = make_mocked_request(
        "GET",
        f"{API_PREFIX}/devices/{TOILET}/records",
        app=app,
        match_info={"device_id": TOILET},
    )
    from wattmosaic_engine.api.facade import FacadeUnavailable
    from wattmosaic_engine.api.routes import devices as device_routes

    with pytest.raises(FacadeUnavailable):
        asyncio.run(device_routes.inference_records(request))


def test_http_device_records_route_runs_the_facade_off_the_event_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    core, db = _core(tmp_path)
    try:
        _seed(db.repos.evidence, [_record(1)])
        seen: dict[str, Any] = {}

        async def fake_to_thread(fn: Any, *args: Any, **kwargs: Any) -> Any:
            seen["fn"] = fn
            seen["args"] = args
            seen["kwargs"] = kwargs
            return fn(*args, **kwargs)

        monkeypatch.setattr("wattmosaic_engine.api.routes.devices.asyncio.to_thread", fake_to_thread)
        app = web.Application()
        app[FACADE_KEY] = core
        request = make_mocked_request(
            "GET",
            f"{API_PREFIX}/devices/{TOILET}/records?limit=5",
            app=app,
            match_info={"device_id": TOILET},
        )
        from wattmosaic_engine.api.routes import devices as device_routes

        response = asyncio.run(device_routes.inference_records(request))
        assert response.status == 200
        assert seen["fn"] == core.inference_records
        assert seen["args"] == (TOILET,)
        assert seen["kwargs"] == {"limit": 5}
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# Unregistered events.device_records handler alignment
# --------------------------------------------------------------------------- #


def test_events_device_records_handler_uses_bounded_limit_and_keyword_call() -> None:
    from wattmosaic_engine.api.facade import StubFacade

    class RecordingFacade(StubFacade):
        def __init__(self) -> None:
            self.calls: list[tuple[str, int]] = []

        def v3_device_records(self, device_id: str, *, limit: int = 200) -> list[dict[str, Any]]:
            self.calls.append((device_id, limit))
            return [{"record_id": "rec-1"}]

    facade = RecordingFacade()
    app = web.Application()
    app[FACADE_KEY] = facade
    request = make_mocked_request(
        "GET",
        f"{API_PREFIX}/devices/{TOILET}/records?limit=3",
        app=app,
        match_info={"device_id": TOILET},
    )
    response = asyncio.run(event_routes.device_records(request))
    assert response.status == 200
    assert json.loads(response.text) == [{"record_id": "rec-1"}]
    assert facade.calls == [(TOILET, 3)]

    for bad in ("abc", "0", "5001", "nan"):
        request = make_mocked_request(
            "GET",
            f"{API_PREFIX}/devices/{TOILET}/records?limit={bad}",
            app=app,
            match_info={"device_id": TOILET},
        )
        with pytest.raises(Exception) as excinfo:
            asyncio.run(event_routes.device_records(request))
        # InvalidRequest (400) is the transport error for bad bounds.
        from wattmosaic_engine.api.facade import InvalidRequest

        assert isinstance(excinfo.value, InvalidRequest), (bad, excinfo.value)


def test_events_device_records_fallback_returns_newest_limit_oldest_first() -> None:
    from wattmosaic_engine.inference import records as record_mod

    store = record_mod.EventRecordStore()

    def record_at(at: datetime, subject: str = TOILET) -> None:
        store.open_provisional(["ct_a"], at=at, group_id=f"grp-{at.second}")
        head = store.latest(f"grp-{at.second}")
        assert head is not None
        result = head.result.model_copy(
            update={
                "device_estimates": [
                    DeviceEstimate(
                        subject_kind="device",
                        subject_id=subject,
                        point_w=10.0,
                        bounds=Bounds(lower_w=0.0, upper_w=20.0, basis="non_negativity"),
                        status=EstimateStatus.ESTIMATED,
                        identifiability=IdentifiabilityStatus.IDENTIFIABLE,
                        method=InferenceMethod.JOINT_DELTA,
                        confidence=ConfidenceVectorV3(),
                        source_reader_ids=["ct_a"],
                        evidence_refs=[],
                        versions=VT,
                        updated_at=at,
                    )
                ]
            }
        )
        store.append_result(f"grp-{at.second}", result, "initial", at=at)

    for i in range(1, 5):
        record_at(H0 + timedelta(seconds=i))

    class NoRecordsFacade:
        """No v3 hook, so the handler falls back to the injected store."""

    app = web.Application()
    app[FACADE_KEY] = NoRecordsFacade()
    app[event_routes.EVENT_RECORD_STORE_KEY] = store
    request = make_mocked_request(
        "GET",
        f"{API_PREFIX}/devices/{TOILET}/records?limit=2",
        app=app,
        match_info={"device_id": TOILET},
    )
    response = asyncio.run(event_routes.device_records(request))
    assert response.status == 200
    body = json.loads(response.text)
    # Newest two, returned oldest-first.
    assert [r["created_at"] for r in body] == sorted(r["created_at"] for r in body)
    assert len(body) == 2
    newest = datetime.fromisoformat(body[-1]["created_at"].replace("Z", "+00:00"))
    assert newest == H0 + timedelta(seconds=4)


def test_events_device_records_answers_503_without_backend_or_store() -> None:
    app = web.Application()
    app[FACADE_KEY] = NullFacade()
    request = make_mocked_request(
        "GET",
        f"{API_PREFIX}/devices/{TOILET}/records",
        app=app,
        match_info={"device_id": TOILET},
    )
    with pytest.raises(Exception) as excinfo:
        asyncio.run(event_routes.device_records(request))
    # FacadeUnavailable maps to 503 in the transport; here the handler raises
    # the facade error directly.
    from wattmosaic_engine.api.facade import FacadeUnavailable

    assert isinstance(excinfo.value, FacadeUnavailable)


def test_sqlite_json_predicate_treats_null_and_malformed_as_non_match(tmp_path: Path) -> None:
    """The SQL subject predicate is total over every malformed shape."""
    conn = sqlite3.connect(":memory:")
    try:
        conn.execute("CREATE TABLE r (result_json TEXT)")
        cases = [
            None,
            "",
            "{not json",
            "null",
            "[]",
            "5",
            '{"device_estimates": null}',
            '{"device_estimates": "oops"}',
            '{"device_estimates": {"subject_id": "d"}}',
            '{"device_estimates": [null, 5, "x", [], {}]}',
            '{"device_estimates": [{"subject_id": "d"}]}',
            '{"device_estimates": [{"subject_id": 5}]}',
        ]
        conn.executemany("INSERT INTO r VALUES (?)", [(c,) for c in cases])
        sql = (
            "SELECT CASE WHEN json_valid(result_json) "
            "AND json_type(result_json)='object' "
            "AND json_type(result_json,'$.device_estimates')='array' "
            "THEN EXISTS (SELECT 1 FROM json_each(result_json,'$.device_estimates') de "
            "WHERE de.type='object' AND json_type(de.value,'$.subject_id')='text' "
            "AND json_extract(de.value,'$.subject_id')=?) ELSE 0 END"
        )
        def matches(device_id: str) -> list[int]:
            return [row[0] for row in conn.execute(f"SELECT rowid FROM r WHERE ({sql})", (device_id,))]

        assert matches("d") == [11]
        assert matches("5") == []
        assert matches("x") == []
    finally:
        conn.close()

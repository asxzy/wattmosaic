"""The three declarative write surfaces, end to end over HTTP.

``POST /physical-devices``, ``POST /entity-links`` and ``POST /mapping-edges``
are the only routes that answer 422: the body parsed, but it is not a
declaration.  Everything else keeps the long-standing 400 contract, which is
why these tests pin the exact status of each failure class:

* 401 without ``X-API-Token`` when a token is configured;
* 400 for a missing, malformed or non-object body (the transport never reaches
  the contract);
* 422 for a parsed object that violates the contract (unknown key, invalid
  enum, forbidden ``subject_kind``/``observability`` pair, caller-supplied id);
* 404 for an unknown endpoint/device/component/profile target -- the engine
  never links or maps something nobody declared;
* 409 for a *different* declaration under an existing id (never overwrite);
* 201 for a create **and** for an idempotent replay.

Both facades are exercised: the real :class:`EngineCore` over a seeded database
(append-only supersession, mapping versions) and the deterministic
:class:`StubFacade` the transport tests and demos use.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from wattmosaic_engine.api.facade import StubFacade
from wattmosaic_engine.api.server import API_PREFIX, APIServer
from wattmosaic_engine.config.settings import EngineConfig
from wattmosaic_engine.contracts import (
    EndpointConfigRevision,
    LoadComponent,
    MeasurementEndpoint,
    PhysicalDevice,
    UnknownLoadProfileV3,
)
from wattmosaic_engine.main import EngineCore
from wattmosaic_engine.storage.database import Database

T0 = datetime(2026, 1, 1, tzinfo=UTC)
TOKEN = "test-token"
HEADERS = {"X-API-Token": TOKEN}

DEVICES = f"{API_PREFIX}/physical-devices"
LINKS = f"{API_PREFIX}/entity-links"
EDGES = f"{API_PREFIX}/mapping-edges"

#: A valid declaration per route, used as the base for the 422/404/409 cases.
VALID_DEVICE: dict[str, Any] = {"device_id": "pd_toaster", "name": "Toaster"}
VALID_LINK: dict[str, Any] = {
    "entity_id": "switch.kettle",
    "target_kind": "device",
    "target_id": "pd_kettle",
}
VALID_EDGE: dict[str, Any] = {
    "subject_kind": "device",
    "subject_id": "pd_kettle",
    "endpoint_id": "ct_kettle",
    "observability": "direct",
}


def _seed(db: Database) -> None:
    """One endpoint, one device, one component and one unknown-load profile."""
    endpoint = MeasurementEndpoint(
        endpoint_id="ct_kettle",
        kind="ct",
        entity_id="sensor.kettle_power",
        display_name="Kettle circuit",
        scope="circuit",
        scope_status="candidate",
        enabled=True,
        created_at=T0,
    )
    row = endpoint.model_dump(mode="json")
    # Discovery stores the storage-only metadata column; the contract forbids it.
    row["metadata"] = {"source": "ha_discovery"}
    db.repos.entities.upsert_endpoint(row)
    db.repos.entities.append_endpoint_revision(
        EndpointConfigRevision(
            endpoint_id="ct_kettle",
            revision=1,
            valid_from=T0,
            phase="unknown",
            polarity="normal",
            multiplier=1.0,
            calibration_version="discovery",
            measurement_type="instantaneous",
            declared_by="discovery",
        )
    )
    db.repos.entities.insert_device(
        PhysicalDevice(device_id="pd_kettle", name="Kettle", origin="user", created_at=T0)
    )
    db.repos.entities.upsert_component(
        LoadComponent(component_id="lc_element", device_id="pd_kettle", name="Element")
    )
    db.repos.residual.put_profile(
        UnknownLoadProfileV3(
            profile_id="up_cycle",
            scope_endpoint_id="ct_kettle",
            lifecycle="candidate",
            first_seen=T0,
            last_seen=T0,
        )
    )


def _shutdown(core: EngineCore) -> None:
    """Stop the lazily-wired executors so no thread outlives the test."""
    worker = getattr(core, "learning_worker", None)
    if worker is not None:
        worker.pause_and_drain()
    background = getattr(core, "background_executor", None)
    if background is not None:
        background.shutdown(wait=True)
    inference = getattr(core, "inference_executor", None)
    if inference is not None:
        inference.shutdown(wait=True)


@pytest.fixture()
def engine(tmp_path: Path) -> Any:
    db = Database(tmp_path / "writes.db")
    _seed(db)
    config = EngineConfig(database_path=str(tmp_path / "writes.db"), ha_token="not-used")
    core = EngineCore(config, db, clock=lambda: T0)
    try:
        yield core, db
    finally:
        _shutdown(core)
        db.close()


async def _with_server(
    facade: Any, fn: Callable[[aiohttp.ClientSession, str], Awaitable[Any]]
) -> Any:
    server = APIServer(facade, host="127.0.0.1", port=0, api_token=TOKEN)
    await server.start()
    try:
        async with aiohttp.ClientSession() as session:
            return await fn(session, f"http://127.0.0.1:{server.port}{API_PREFIX}")
    finally:
        await server.stop()


def _run(coro: Awaitable[Any]) -> Any:
    return asyncio.run(coro)


async def _post(
    session: aiohttp.ClientSession,
    url: str,
    body: Any = None,
    *,
    raw: bytes | None = None,
    headers: dict[str, str] | None = HEADERS,
) -> tuple[int, Any]:
    """POST one body and return ``(status, parsed body)``."""
    send = dict(headers or {})
    if raw is not None:
        send["Content-Type"] = "application/json"
        async with session.post(url, data=raw, headers=send) as resp:
            return resp.status, await resp.json(content_type=None)
    async with session.post(url, json=body, headers=send) as resp:
        return resp.status, await resp.json(content_type=None)


def _device_rows(db: Database) -> list[dict[str, Any]]:
    return db.repos.entities.devices()


def _link_rows(db: Database) -> list[dict[str, Any]]:
    return db.repos.entities.links()


# --------------------------------------------------------------------------- #
# Transport: auth, body parsing
# --------------------------------------------------------------------------- #


def test_declaration_routes_require_the_token(engine: Any) -> None:
    core, db = engine

    async def fn(session: aiohttp.ClientSession, base: str) -> list[tuple[int, Any]]:
        anonymous = [
            await _post(session, f"{base}{path}", body, headers=None)
            for path, body in (
                ("/physical-devices", VALID_DEVICE),
                ("/entity-links", VALID_LINK),
                ("/mapping-edges", VALID_EDGE),
            )
        ]
        # A wrong token is rejected exactly like a missing one.
        wrong = await _post(
            session,
            f"{base}/physical-devices",
            VALID_DEVICE,
            headers={"X-API-Token": "nope"},
        )
        return [*anonymous, wrong]

    result = _run(_with_server(core, fn))
    assert [status for status, _ in result] == [401, 401, 401, 401], result
    assert all(body["error"] == "unauthorized" for _, body in result)
    # A rejected request writes nothing.
    assert [row["device_id"] for row in _device_rows(db)] == ["pd_kettle"]
    assert _link_rows(db) == []


def test_missing_and_malformed_bodies_are_400(engine: Any) -> None:
    core, _db = engine

    async def fn(session: aiohttp.ClientSession, base: str) -> list[tuple[int, str]]:
        out: list[tuple[int, str]] = []
        for path in ("/physical-devices", "/entity-links", "/mapping-edges"):
            status, body = await _post(session, f"{base}{path}", raw=b"")
            out.append((status, body["error"]))
            status, body = await _post(session, f"{base}{path}", raw=b"{not json")
            out.append((status, body["error"]))
        return out

    result = _run(_with_server(core, fn))
    assert all(status == 400 for status, _ in result), result
    assert all(error == "bad_request" for _, error in result), result


def test_non_object_bodies_are_400(engine: Any) -> None:
    """``[]``/``3``/``null`` parse as JSON but are not declarations."""
    core, _db = engine

    async def fn(session: aiohttp.ClientSession, base: str) -> list[tuple[int, Any]]:
        out = []
        for payload in ([], 3, None, "text"):
            status, body = await _post(session, f"{base}/physical-devices", payload)
            out.append((status, body))
        return out

    result = _run(_with_server(core, fn))
    assert [status for status, _ in result] == [400, 400, 400, 400], result
    assert all(body["error"] == "bad_request" for _, body in result)
    assert "must be a JSON object" in result[0][1]["detail"]


# --------------------------------------------------------------------------- #
# Contract violations: 422
# --------------------------------------------------------------------------- #

INVALID_BODIES: list[tuple[str, dict[str, Any]]] = [
    # Unknown key: the contract forbids extras.
    ("/physical-devices", {"name": "X", "not_a_field": 1}),
    # Missing required field.
    ("/physical-devices", {"device_id": "pd_x"}),
    # Invalid enum value.
    ("/physical-devices", {"name": "X", "origin": "robot"}),
    # Retired role spelling and an unknown role are contract errors.
    (
        "/entity-links",
        {"entity_id": "switch.x", "target_kind": "device", "target_id": "pd_kettle", "role": "state"},
    ),
    ("/entity-links", {"entity_id": "switch.x", "target_kind": "device"}),
    ("/entity-links", {"entity_id": "switch.x", "target_kind": "group", "target_id": "g"}),
    # observability has no honest default.
    (
        "/mapping-edges",
        {"subject_kind": "device", "subject_id": "pd_kettle", "endpoint_id": "ct_kettle"},
    ),
    # The id is allocated by the append-only store.
    (
        "/mapping-edges",
        {**VALID_EDGE, "mapping_edge_id": "me::device::pd_kettle->ct_kettle"},
    ),
    ("/mapping-edges", {**VALID_EDGE, "promote": "yes"}),
    ("/mapping-edges", {**VALID_EDGE, "evidence": []}),
    (
        "/mapping-edges",
        {**VALID_EDGE, "valid_from": T0.isoformat(), "valid_until": T0.isoformat()},
    ),
    # An unknown profile can only be observed indirectly.
    (
        "/mapping-edges",
        {
            "subject_kind": "unknown_profile",
            "subject_id": "up_cycle",
            "endpoint_id": "ct_kettle",
            "observability": "direct",
        },
    ),
    ("/mapping-edges", {**VALID_EDGE, "observability": "bogus"}),
]


def test_invalid_declarations_are_422(engine: Any) -> None:
    core, db = engine

    async def fn(session: aiohttp.ClientSession, base: str) -> list[tuple[int, str]]:
        return [
            await _post(session, f"{base}{path}", body) for path, body in INVALID_BODIES
        ]

    result = _run(_with_server(core, fn))
    for (path, body), (status, payload) in zip(INVALID_BODIES, result, strict=True):
        assert status == 422, (path, body, status, payload)
        assert payload["error"] == "unprocessable_entity", (path, payload)
    # A refused declaration writes nothing.
    assert [row["device_id"] for row in _device_rows(db)] == ["pd_kettle"]
    assert _link_rows(db) == []
    assert db.repos.mapping.mapping_edges_all() == []


def test_a_parsed_object_is_never_400(engine: Any) -> None:
    """The 422/400 split is by failure class, not by route convenience."""
    core, _db = engine

    async def fn(session: aiohttp.ClientSession, base: str) -> list[int]:
        statuses = []
        for body in (
            {"name": "X", "not_a_field": 1},  # contract violation -> 422
            {"name": "Only a name"},  # valid -> 201
        ):
            status, _ = await _post(session, f"{base}/physical-devices", body)
            statuses.append(status)
        return statuses

    assert _run(_with_server(core, fn)) == [422, 201]


# --------------------------------------------------------------------------- #
# Unknown targets: 404
# --------------------------------------------------------------------------- #

UNKNOWN_TARGETS: list[tuple[str, dict[str, Any]]] = [
    (
        "/entity-links",
        {"entity_id": "switch.x", "target_kind": "device", "target_id": "pd_missing"},
    ),
    (
        "/entity-links",
        {"entity_id": "switch.x", "target_kind": "component", "target_id": "lc_missing"},
    ),
    ("/mapping-edges", {**VALID_EDGE, "endpoint_id": "ct_missing"}),
    ("/mapping-edges", {**VALID_EDGE, "subject_id": "pd_missing"}),
    (
        "/mapping-edges",
        {**VALID_EDGE, "subject_kind": "component", "subject_id": "lc_missing"},
    ),
    (
        "/mapping-edges",
        {
            "subject_kind": "unknown_profile",
            "subject_id": "up_missing",
            "endpoint_id": "ct_kettle",
            "observability": "inferred",
        },
    ),
]


def test_unknown_targets_are_404(engine: Any) -> None:
    core, db = engine

    async def fn(session: aiohttp.ClientSession, base: str) -> list[tuple[int, Any]]:
        return [await _post(session, f"{base}{path}", body) for path, body in UNKNOWN_TARGETS]

    result = _run(_with_server(core, fn))
    for (path, body), (status, payload) in zip(UNKNOWN_TARGETS, result, strict=True):
        assert status == 404, (path, body, status, payload)
        assert payload["error"] == "not_found", (path, payload)
    assert _link_rows(db) == []
    assert db.repos.mapping.mapping_edges_all() == []


# --------------------------------------------------------------------------- #
# Physical devices
# --------------------------------------------------------------------------- #


def test_device_create_replay_and_conflict(engine: Any) -> None:
    core, db = engine

    async def fn(session: aiohttp.ClientSession, base: str) -> list[tuple[int, Any]]:
        created = await _post(session, f"{base}/physical-devices", VALID_DEVICE)
        replay = await _post(session, f"{base}/physical-devices", VALID_DEVICE)
        # A replay with the server-owned bookkeeping omitted is still a replay.
        replay_again = await _post(
            session, f"{base}/physical-devices", {"device_id": "pd_toaster", "name": "Toaster"}
        )
        conflict = await _post(
            session, f"{base}/physical-devices", {"device_id": "pd_toaster", "name": "Other"}
        )
        return [created, replay, replay_again, conflict]

    created, replay, replay_again, conflict = _run(_with_server(core, fn))
    assert created[0] == replay[0] == replay_again[0] == 201
    assert created[1]["created"] is True
    assert replay[1]["created"] is False
    assert replay_again[1]["created"] is False
    assert created[1]["device"] == replay[1]["device"]
    assert created[1]["device"]["origin"] == "user"
    assert created[1]["device"]["created_at"].startswith("2026-01-01T00:00:00")
    assert conflict[0] == 409
    assert conflict[1]["error"] == "conflict"
    assert [row["device_id"] for row in _device_rows(db)].count("pd_toaster") == 1


def test_device_auto_id_is_a_pd_ulid_and_never_collides(engine: Any) -> None:
    core, db = engine

    async def fn(session: aiohttp.ClientSession, base: str) -> list[dict[str, Any]]:
        return [
            (await _post(session, f"{base}/physical-devices", {"name": "Lamp"}))[1]
            for _ in range(2)
        ]

    first, second = _run(_with_server(core, fn))
    first_id = first["device"]["device_id"]
    second_id = second["device"]["device_id"]
    assert first["created"] is True and second["created"] is True
    assert first_id.startswith("pd_") and len(first_id) == len("pd_") + 26
    assert second_id.startswith("pd_")
    assert first_id != second_id, "an omitted id must never replay another device"
    assert {row["device_id"] for row in _device_rows(db)} >= {first_id, second_id}


# --------------------------------------------------------------------------- #
# HA entity links
# --------------------------------------------------------------------------- #


def test_entity_link_replay_and_role_supersession(engine: Any) -> None:
    core, db = engine

    async def fn(session: aiohttp.ClientSession, base: str) -> list[tuple[int, Any]]:
        created = await _post(session, f"{base}/entity-links", VALID_LINK)
        replay = await _post(session, f"{base}/entity-links", VALID_LINK)
        role_change = await _post(
            session,
            f"{base}/entity-links",
            {**VALID_LINK, "role": "power_measurement"},
        )
        return [created, replay, role_change]

    created, replay, role_change = _run(_with_server(core, fn))
    assert created[0] == replay[0] == role_change[0] == 201
    assert created[1]["created"] is True
    assert created[1]["link"]["role"] == "load_state"
    assert created[1]["link"]["declared_by"] == "user"
    assert replay[1]["created"] is False
    assert replay[1]["superseded"] == []

    assert role_change[1]["created"] is True
    assert role_change[1]["link"]["role"] == "power_measurement"
    superseded = role_change[1]["superseded"]
    assert len(superseded) == 1
    assert superseded[0]["role"] == "load_state"
    assert superseded[0]["valid_until"] is not None
    # Contiguous, disjoint, append-only: the replacement starts where the old
    # row ends and both rows survive.
    def _at(value: str) -> datetime:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))

    assert _at(role_change[1]["link"]["valid_from"]) == _at(superseded[0]["valid_until"])
    rows = _link_rows(db)
    assert len(rows) == 2
    assert {row["role"] for row in rows} == {"load_state", "power_measurement"}
    open_rows = db.repos.entities.open_entity_links("switch.kettle")
    assert [row["role"] for row in open_rows] == ["power_measurement"]


def test_entity_link_many_to_many_leaves_other_subjects_alone(engine: Any) -> None:
    """DEC-08: one entity may link to several subjects; only the same one moves."""
    core, db = engine

    async def fn(session: aiohttp.ClientSession, base: str) -> list[tuple[int, Any]]:
        component = await _post(
            session,
            f"{base}/entity-links",
            {**VALID_LINK, "target_kind": "component", "target_id": "lc_element"},
        )
        device = await _post(session, f"{base}/entity-links", VALID_LINK)
        return [component, device]

    component, device = _run(_with_server(core, fn))
    assert component[0] == device[0] == 201
    assert component[1]["link"]["target_kind"] == "component"
    rows = _link_rows(db)
    assert {(row["target_kind"], row["target_id"]) for row in rows} == {
        ("component", "lc_element"),
        ("device", "pd_kettle"),
    }
    assert all(row["valid_until"] is None for row in rows)


# --------------------------------------------------------------------------- #
# Mapping edges
# --------------------------------------------------------------------------- #


def test_mapping_create_replay_and_promotion(engine: Any) -> None:
    core, db = engine
    active_before = db.repos.mapping.active_mapping_version_id()

    async def fn(session: aiohttp.ClientSession, base: str) -> tuple[list[Any], str]:
        candidate = await _post(session, f"{base}/mapping-edges", VALID_EDGE)
        replay = await _post(session, f"{base}/mapping-edges", VALID_EDGE)
        # After a plain declaration (and its replay) nothing is promoted yet.
        after_declare = db.repos.mapping.active_mapping_version_id()
        promoted = await _post(
            session, f"{base}/mapping-edges", {**VALID_EDGE, "promote": True}
        )
        return [candidate, replay, promoted], after_declare

    (candidate, replay, promoted), after_declare = _run(_with_server(core, fn))
    assert candidate[0] == replay[0] == promoted[0] == 201

    created = candidate[1]
    assert created["created"] is True
    assert created["promoted"] is False
    assert created["edge"]["mapping_edge_id"] == "me::device::pd_kettle->ct_kettle"
    assert created["edge"]["lifecycle"] == "candidate"
    assert created["edge"]["declared_by"] == "user"
    # A declaration is a candidate version; nothing becomes current by itself.
    assert after_declare == active_before
    version = next(
        row
        for row in db.repos.mapping.mapping_versions()
        if row["version_id"] == created["mapping_version_id"]
    )
    assert version["status"] == "active", "the later promote request promoted it"
    assert created["mapping_version_id"] not in ("", active_before)

    # The same declaration repeats as a replay; the body may add ``promote``
    # because the client never stated a lifecycle of its own.
    assert replay[1]["created"] is False
    assert replay[1]["promoted"] is False
    assert replay[1]["mapping_version_id"] == created["mapping_version_id"]

    assert promoted[1]["created"] is False
    assert promoted[1]["promoted"] is True
    assert promoted[1]["mapping_version_id"] == created["mapping_version_id"]
    assert db.repos.mapping.active_mapping_version_id() == created["mapping_version_id"]
    # No duplicate edge row and no duplicate version from the replays.
    assert [row["mapping_edge_id"] for row in db.repos.mapping.mapping_edges_all()] == [
        "me::device::pd_kettle->ct_kettle"
    ]
    assert len(db.repos.mapping.mapping_versions()) == 2


def test_mapping_conflict_and_closed_history_new_edge(engine: Any) -> None:
    core, db = engine

    async def fn(session: aiohttp.ClientSession, base: str) -> list[tuple[int, Any]]:
        created = await _post(session, f"{base}/mapping-edges", VALID_EDGE)
        conflict = await _post(
            session, f"{base}/mapping-edges", {**VALID_EDGE, "observability": "expected"}
        )
        return [created, conflict]

    created, conflict = _run(_with_server(core, fn))
    assert created[0] == 201
    assert conflict[0] == 409
    assert conflict[1]["error"] == "conflict"

    # Retire the stored edge (the append-only close path) and declare the pair
    # again with different fields: that is new evidence, never a rewrite.
    old_id = created[1]["edge"]["mapping_edge_id"]
    until = (T0 + timedelta(hours=1)).isoformat()
    with db.repos.mapping._lock:  # noqa: SLF001 - the store has no close helper
        db.repos.mapping._conn.execute(  # noqa: SLF001
            "UPDATE mapping_edges SET valid_until=? WHERE mapping_edge_id=?", (until, old_id)
        )

    async def redeclare(session: aiohttp.ClientSession, base: str) -> tuple[int, Any]:
        return await _post(
            session,
            f"{base}/mapping-edges",
            {**VALID_EDGE, "observability": "expected", "promote": True},
        )

    status, payload = _run(_with_server(core, redeclare))
    assert status == 201
    assert payload["created"] is True
    assert payload["promoted"] is True
    new_id = payload["edge"]["mapping_edge_id"]
    assert new_id == f"{old_id}#2", "a retired declaration's id must never be reused"
    rows = {row["mapping_edge_id"]: row for row in db.repos.mapping.mapping_edges_all()}
    assert set(rows) == {old_id, new_id}
    assert rows[old_id]["valid_until"] == until
    assert rows[old_id]["observability"] == "direct"
    assert rows[new_id]["observability"] == "expected"
    assert db.repos.mapping.active_mapping_version_id() == payload["mapping_version_id"]


def test_mapping_to_component_and_unknown_profile(engine: Any) -> None:
    core, _db = engine

    async def fn(session: aiohttp.ClientSession, base: str) -> list[tuple[int, Any]]:
        component = await _post(
            session,
            f"{base}/mapping-edges",
            {
                "subject_kind": "component",
                "subject_id": "lc_element",
                "endpoint_id": "ct_kettle",
                "observability": "partial",
            },
        )
        profile = await _post(
            session,
            f"{base}/mapping-edges",
            {
                "subject_kind": "unknown_profile",
                "subject_id": "up_cycle",
                "endpoint_id": "ct_kettle",
                "observability": "inferred",
            },
        )
        return [component, profile]

    component, profile = _run(_with_server(core, fn))
    assert component[0] == profile[0] == 201
    assert component[1]["edge"]["mapping_edge_id"] == "me::component::lc_element->ct_kettle"
    assert component[1]["edge"]["lifecycle"] == "candidate"
    assert profile[1]["edge"]["mapping_edge_id"] == "me::unknown_profile::up_cycle->ct_kettle"
    assert profile[1]["edge"]["observability"] == "inferred"


# --------------------------------------------------------------------------- #
# The deterministic stub facade
# --------------------------------------------------------------------------- #


def _stub() -> StubFacade:
    return StubFacade()


def test_stub_declarations_are_deterministic_and_idempotent() -> None:
    facade = _stub()

    async def fn(session: aiohttp.ClientSession, base: str) -> list[tuple[int, Any]]:
        device = {"device_id": "pd_stub", "name": "Stub toaster"}
        created = await _post(session, f"{base}/physical-devices", device)
        replay = await _post(session, f"{base}/physical-devices", device)
        link = {
            "entity_id": "switch.stub",
            "target_kind": "device",
            "target_id": "pd_stub",
        }
        link_created = await _post(session, f"{base}/entity-links", link)
        link_replay = await _post(session, f"{base}/entity-links", link)
        edge = {
            "subject_kind": "device",
            "subject_id": "pd_stub",
            "endpoint_id": "ct_stub",
            "observability": "direct",
        }
        edge_created = await _post(session, f"{base}/mapping-edges", edge)
        edge_replay = await _post(session, f"{base}/mapping-edges", edge)
        return [
            created,
            replay,
            link_created,
            link_replay,
            edge_created,
            edge_replay,
        ]

    created, replay, link_created, link_replay, edge_created, edge_replay = _run(
        _with_server(facade, fn)
    )
    assert created[0] == replay[0] == 201
    assert created[1]["created"] is True
    assert replay[1]["created"] is False
    assert created[1]["device"] == replay[1]["device"]
    # The stub's clock is fixed, so an auto-id submission is reproducible.
    assert created[1]["device"]["created_at"].startswith("2026-01-01T00:00:00")

    assert link_created[0] == link_replay[0] == 201
    assert link_created[1]["created"] is True
    assert link_replay[1]["created"] is False
    assert link_replay[1]["superseded"] == []

    assert edge_created[0] == edge_replay[0] == 201
    assert edge_created[1]["created"] is True
    assert edge_created[1]["promoted"] is False
    assert edge_replay[1]["created"] is False
    assert edge_replay[1]["mapping_version_id"] == edge_created[1]["mapping_version_id"]


def test_stub_rejects_invalid_conflicting_and_unknown_declarations() -> None:
    facade = _stub()

    async def fn(session: aiohttp.ClientSession, base: str) -> dict[str, Any]:
        await _post(session, f"{base}/physical-devices", {"device_id": "pd_stub", "name": "A"})
        await _post(
            session,
            f"{base}/mapping-edges",
            {
                "subject_kind": "device",
                "subject_id": "pd_stub",
                "endpoint_id": "ct_stub",
                "observability": "direct",
            },
        )
        out = {
            "device_conflict": await _post(
                session, f"{base}/physical-devices", {"device_id": "pd_stub", "name": "B"}
            ),
            "link_unknown": await _post(
                session,
                f"{base}/entity-links",
                {
                    "entity_id": "switch.x",
                    "target_kind": "device",
                    "target_id": "pd_missing",
                },
            ),
            "edge_conflict": await _post(
                session,
                f"{base}/mapping-edges",
                {
                    "subject_kind": "device",
                    "subject_id": "pd_stub",
                    "endpoint_id": "ct_stub",
                    "observability": "expected",
                },
            ),
            "edge_unknown": await _post(
                session,
                f"{base}/mapping-edges",
                {
                    "subject_kind": "device",
                    "subject_id": "pd_missing",
                    "endpoint_id": "ct_stub",
                    "observability": "direct",
                },
            ),
            "invalid_role": await _post(
                session,
                f"{base}/entity-links",
                {
                    "entity_id": "switch.x",
                    "target_kind": "device",
                    "target_id": "pd_stub",
                    "role": "state",
                },
            ),
            "non_object": await _post(session, f"{base}/physical-devices", []),
        }
        return out

    out = _run(_with_server(facade, fn))
    assert out["device_conflict"][0] == 409
    assert out["edge_conflict"][0] == 409
    assert out["link_unknown"][0] == 404
    assert out["edge_unknown"][0] == 404
    assert out["invalid_role"][0] == 422
    assert out["non_object"][0] == 400

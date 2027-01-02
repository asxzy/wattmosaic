"""Device, per-device inference-record and declarative write routes.

``GET /devices`` and ``GET /devices/{id}`` serve v3 ``DeviceEstimate`` payloads.
The v2 shapes and the ``?v=3`` dispatch were removed at the 3.0 cutover; there is
no legacy fallback.  :mod:`.snapshot_v3` re-exports the handler names for
callers that imported them there before Z1c.

``POST /physical-devices``, ``POST /entity-links`` and ``POST /mapping-edges``
are the declarative write surfaces: a JSON object body is handed to the facade
unchanged (the pure builders in ``devices/declarations.py`` validate it), and a
create answers 201.  A replay is also 201 -- the declaration is idempotent and
returns the stored row -- while a contradicting declaration is 409 and an
unparseable body 400/422, all through the transport's central error mapping.
"""

from __future__ import annotations

import asyncio
from typing import Any

from aiohttp import web

from ..facade import FacadeUnavailable, InvalidRequest
from ..server import _bounded_float, _facade, _ok, _read_json, maybe_await


def _method(request: web.Request, name: str) -> Any:
    method = getattr(_facade(request), name, None)
    if method is None:
        raise FacadeUnavailable(f"{name} is not supported by this backend")
    return method


async def _object_body(request: web.Request, what: str) -> Any:
    """The request body, which a declaration surface requires to be an object.

    Malformed or missing JSON is :class:`InvalidRequest` (400) from
    ``_read_json``; a syntactically valid non-object (``[]``, ``3``) is a body
    the declaration builders refuse, and they say so with ``ValueError``, which
    the core maps to 422.  This helper therefore only rejects what cannot be a
    declaration at all.
    """
    payload = await _read_json(request)
    if not isinstance(payload, dict):
        raise InvalidRequest(f"{what} declaration must be a JSON object")
    return payload


async def devices(request: web.Request) -> web.Response:
    """``GET /devices`` -> v3 ``DeviceEstimate[]``.

    Dev.45: the facade read is synchronous and, with many placed loads, does
    evidence work; run it in a worker thread so ``/health`` on the event loop
    is never blocked behind it.
    """
    method = _method(request, "devices_v3")
    return _ok(await maybe_await(await asyncio.to_thread(method)))


async def device(request: web.Request) -> web.Response:
    """``GET /devices/{device_id}[?snapshot_id=<id>]`` -> one v3 ``DeviceEstimate``.

    Dev.71 item 470: with ``snapshot_id`` the row is resolved from that
    persisted snapshot (never from newer live stored records); an unknown id
    falls back to the live row (the pinned matrix drill convention).  The
    one-argument call is kept when no id is supplied so older facades work.
    """
    identifier = request.match_info.get("device_id") or request.match_info.get("id")
    snapshot_id = request.query.get("snapshot_id") or None
    method = _method(request, "device_v3")
    if snapshot_id:
        try:
            return _ok(
                await maybe_await(
                    await asyncio.to_thread(method, identifier, snapshot_id=snapshot_id)
                )
            )
        except TypeError:
            # Facade without the keyword: keep the live behaviour unchanged.
            pass
    return _ok(await maybe_await(await asyncio.to_thread(method, identifier)))


async def device_recent_events(request: web.Request) -> web.Response:
    """Recent HA events of the entities linked to one device (item 221)."""
    device_id = request.match_info["device_id"]
    limit_raw = _bounded_float(request, "limit", default=20.0, minimum=1.0, maximum=200.0)
    method = _method(request, "device_recent_events")
    payload = await asyncio.to_thread(method, device_id, limit=int(limit_raw))
    return _ok(await maybe_await(payload))


async def inference_records(request: web.Request) -> web.Response:
    """The append-only revision chain for one device, oldest revision first.

    Dev.71 item 470: ``?snapshot_id=<id>`` clamps the chain to rows at/before
    that persisted snapshot's ``computed_at``; without it (or for an unknown
    id) the raw live chain is returned unchanged.
    """
    device_id = request.match_info["device_id"]
    limit_raw = _bounded_float(request, "limit", default=200.0, minimum=1.0, maximum=5000.0)
    snapshot_id = request.query.get("snapshot_id") or None
    method = getattr(_facade(request), "inference_records", None)
    if method is None:
        raise FacadeUnavailable("inference records are not supported by this backend")
    if snapshot_id:
        try:
            payload = await asyncio.to_thread(
                method, device_id, limit=int(limit_raw), snapshot_id=snapshot_id
            )
        except TypeError:
            payload = await asyncio.to_thread(method, device_id, limit=int(limit_raw))
    else:
        payload = await asyncio.to_thread(method, device_id, limit=int(limit_raw))
    return _ok(await maybe_await(payload))


async def declare_physical_device(request: web.Request) -> web.Response:
    """``POST /physical-devices`` -> the stored device (201, replay included)."""
    payload = await _object_body(request, "physical device")
    return _ok(
        await maybe_await(_method(request, "declare_device")(payload)), status=201
    )


async def declare_entity_link(request: web.Request) -> web.Response:
    """``POST /entity-links`` -> the stored link and what it superseded (201)."""
    payload = await _object_body(request, "entity link")
    return _ok(
        await maybe_await(_method(request, "declare_entity_link")(payload)), status=201
    )


async def declare_mapping_edge(request: web.Request) -> web.Response:
    """``POST /mapping-edges`` -> the appended mapping version and edge (201)."""
    payload = await _object_body(request, "mapping edge")
    return _ok(
        await maybe_await(_method(request, "declare_mapping_edge")(payload)), status=201
    )


def register(router: web.UrlDispatcher, base: str, deps: object) -> None:
    router.add_get(f"{base}/devices", devices)
    router.add_get(f"{base}/devices/{{device_id}}", device)
    router.add_get(f"{base}/devices/{{device_id}}/records", inference_records)
    router.add_get(f"{base}/devices/{{device_id}}/recent-events", device_recent_events)
    router.add_post(f"{base}/physical-devices", declare_physical_device)
    router.add_post(f"{base}/entity-links", declare_entity_link)
    router.add_post(f"{base}/mapping-edges", declare_mapping_edge)


__all__ = [
    "declare_entity_link",
    "declare_mapping_edge",
    "declare_physical_device",
    "device",
    "device_recent_events",
    "devices",
    "inference_records",
    "register",
]

"""Raw reader samples read route (Debug trace view, ADR-0042).

``GET /samples?reader_id=&since=&until=&limit=`` returns stored
``ReaderMeasurement`` rows oldest-first inside an optional observed-at window.
Raw CT capture is off by default, so the normal fresh-install answer is an
empty list with ``raw_capture`` reporting the setting; the route never fails a
fresh core and an unknown reader is simply empty.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

from aiohttp import web

from ..server import _facade, _ok, maybe_await


def _parse_time(raw: str | None, name: str) -> datetime | None:
    if raw is None or not raw.strip():
        return None
    try:
        value = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise web.HTTPBadRequest(reason=f"invalid {name} timestamp: {raw}") from exc
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value


def _parse_limit(raw: str | None) -> int:
    if raw is None or not raw.strip():
        return 200
    try:
        value = int(raw)
    except ValueError as exc:
        raise web.HTTPBadRequest(reason="limit must be an integer") from exc
    return max(1, min(value, 500))


async def samples(request: web.Request) -> web.Response:
    """List raw reader samples in an optional window, oldest-first."""
    reader_id = request.query.get("reader_id")
    reader = (reader_id or "").strip() or None
    since = _parse_time(request.query.get("since"), "since")
    until = _parse_time(request.query.get("until"), "until")
    if since is not None and until is not None and since > until:
        raise web.HTTPBadRequest(reason="since must not be after until")
    limit = _parse_limit(request.query.get("limit"))

    method = getattr(_facade(request), "v3_samples", None)
    if method is None:
        return _ok(
            {
                "samples": [],
                "count": 0,
                "reader_id": reader,
                "since": None if since is None else since.isoformat(),
                "until": None if until is None else until.isoformat(),
                "limit": limit,
                "raw_capture": None,
            }
        )
    payload: Any = await maybe_await(
        await asyncio.to_thread(method, reader, since, until, limit)
    )
    if payload is None:
        return _ok(
            {
                "samples": [],
                "count": 0,
                "reader_id": reader,
                "since": None if since is None else since.isoformat(),
                "until": None if until is None else until.isoformat(),
                "limit": limit,
                "raw_capture": None,
            }
        )
    return _ok(payload)


def register(router: web.UrlDispatcher, base: str, deps: object) -> None:
    """Mount ``GET /samples`` unconditionally."""
    router.add_get(f"{base}/samples", samples)


__all__ = ["register", "samples"]

"""Quality and diagnostics routes."""

from __future__ import annotations

import asyncio

from aiohttp import web

from ..server import _facade, _ok, maybe_await


def _method(request: web.Request, name: str) -> object:
    method = getattr(_facade(request), name, None)
    if method is None:
        from ..facade import FacadeUnavailable

        raise FacadeUnavailable(f"{name} is not supported by this backend")
    return method


async def quality(request: web.Request) -> web.Response:
    method = _method(request, "quality")
    return _ok(await maybe_await(await asyncio.to_thread(method)))


async def diagnostics(request: web.Request) -> web.Response:
    method = _method(request, "diagnostics")
    return _ok(await maybe_await(await asyncio.to_thread(method)))


def register(router: web.UrlDispatcher, base: str, deps: object) -> None:
    router.add_get(f"{base}/quality", quality)
    router.add_get(f"{base}/diagnostics", diagnostics)


__all__ = ["diagnostics", "quality", "register"]

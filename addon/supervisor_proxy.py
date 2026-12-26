#!/usr/bin/env python3
"""WattMosaic Engine — root-run bridge to the Supervisor Unix socket.

Home Assistant 2026.12 deprecates the Supervisor token over TCP (HA Repair
``deprecated_tcp_api_request``, removal 2027.6.0) and the App opts out with
``supervisor_api_tcp: false``, so the Supervisor no longer injects
``SUPERVISOR_TOKEN``/``HASSIO_TOKEN``.  Supervisor and Core access moves to the
mounted Unix socket ``/run/supervisor/api/supervisor.sock`` (raw HTTP + the
Core WebSocket at ``/core/websocket``).

Why a bridge
------------
The Supervisor mounts that socket **0600 root:root** on a read-only tmpfs.  The
App's processes (gateway, engine, discovery) run as uid 10001 after
``addon/run.sh`` drops privileges with ``setpriv`` and get ``EACCES`` opening
it.  ``run.sh`` stays root until its final ``exec setpriv``, so it starts this
tiny asyncio relay before the drop: it listens on a socket uid 10001 can open
(``/run/wm/supervisor.sock``, 0600, owned by the service user) and copies bytes
verbatim in both directions to the Supervisor socket.  It understands no HTTP
and no WebSocket: an upgrade is just bytes, and multiple clients are served
concurrently.

Security notes:
* No payload, header, token or path is ever logged.  Only lifecycle lines
  (listening, upstream unavailable, connection error class) are printed.
* The listen socket is created fresh at startup (a stale socket from a previous
  container run is removed) and is never world-writable.
* If the Supervisor socket is absent (plain Docker, macOS/Windows host, older
  Supervisor) the bridge refuses to start without leaving a socket behind, and
  ``run.sh`` falls back to the legacy TCP path.

Usage:
    python3 supervisor_proxy.py [--upstream PATH] [--listen PATH]
                                [--uid N] [--gid N]
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import stat
import sys
import time

DEFAULT_UPSTREAM = "/run/supervisor/api/supervisor.sock"
DEFAULT_LISTEN = "/run/wm/supervisor.sock"
DEFAULT_UID = 10001
DEFAULT_GID = 10001
_CHUNK = 65536


def log(message: str, level: str = "info", **fields: object) -> None:
    record: dict[str, object] = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "level": level,
        "component": "supervisor_proxy",
        "msg": message,
    }
    record.update(fields)
    print(json.dumps(record), flush=True)


async def _pipe(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> None:
    try:
        while True:
            data = await reader.read(_CHUNK)
            if not data:
                break
            writer.write(data)
            await writer.drain()
    except (ConnectionError, OSError, asyncio.CancelledError):
        pass
    finally:
        with contextlib.suppress(Exception):
            writer.close()


async def _handle(
    client_reader: asyncio.StreamReader,
    client_writer: asyncio.StreamWriter,
    upstream_path: str,
) -> None:
    try:
        up_reader, up_writer = await asyncio.open_unix_connection(upstream_path)
    except (OSError, ConnectionError) as exc:
        # Never log the client's bytes: a failure to reach the Supervisor is
        # reported by class only, and the client sees an orderly EOF.
        log(
            "supervisor socket unavailable",
            "warning",
            error=type(exc).__name__,
        )
        with contextlib.suppress(Exception):
            client_writer.close()
            await client_writer.wait_closed()
        return
    try:
        await asyncio.gather(
            _pipe(client_reader, up_writer),
            _pipe(up_reader, client_writer),
            return_exceptions=True,
        )
    finally:
        for writer in (up_writer, client_writer):
            with contextlib.suppress(Exception):
                writer.close()


async def start_server(
    upstream_path: str,
    listen_path: str,
    *,
    uid: int | None = DEFAULT_UID,
    gid: int | None = DEFAULT_GID,
) -> asyncio.AbstractServer:
    """Start the relay.  Raises if the upstream socket is absent or unusable.

    The listen socket is created with mode 0600 and, when ``uid`` is given, is
    chowned to it (a failure there is logged, not fatal: a test or a
    ``WM_DROP_PRIVILEGES=false`` run may already own it).  The upstream socket
    is opened once up front so a missing Supervisor path fails here, before a
    listen socket is published.
    """
    # Probe upstream first: a missing path must never leave a stale listen file.
    probe_reader, probe_writer = await asyncio.open_unix_connection(upstream_path)
    with contextlib.suppress(Exception):
        probe_writer.close()
        await probe_writer.wait_closed()

    parent = os.path.dirname(listen_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with contextlib.suppress(FileNotFoundError):
        os.unlink(listen_path)

    async def handler(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        await _handle(reader, writer, upstream_path)

    server = await asyncio.start_unix_server(handler, path=listen_path)
    os.chmod(listen_path, 0o600)
    if uid is not None and gid is not None:
        try:
            os.chown(listen_path, uid, gid)
        except OSError as exc:
            log(
                "could not chown listen socket",
                "warning",
                error=type(exc).__name__,
            )
    log("listening", upstream=upstream_path, listen=listen_path)
    return server


async def _serve(args: argparse.Namespace) -> int:
    try:
        server = await start_server(
            args.upstream,
            args.listen,
            uid=args.uid,
            gid=args.gid,
        )
    except OSError as exc:
        log(
            "cannot start Supervisor socket bridge",
            "error",
            error=type(exc).__name__,
            upstream=args.upstream,
        )
        return 1
    try:
        async with server:
            await server.serve_forever()
    except asyncio.CancelledError:
        pass
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(args.listen)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="supervisor_proxy.py",
        description="Relay a uid-10001-accessible Unix socket to the Supervisor socket",
    )
    parser.add_argument("--upstream", default=os.environ.get("WM_PROXY_UPSTREAM", DEFAULT_UPSTREAM))
    parser.add_argument("--listen", default=os.environ.get("WM_PROXY_LISTEN", DEFAULT_LISTEN))
    parser.add_argument("--uid", type=int, default=DEFAULT_UID)
    parser.add_argument("--gid", type=int, default=DEFAULT_GID)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return asyncio.run(_serve(args))
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())

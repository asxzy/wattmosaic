"""The root-run Unix-socket bridge that exposes Supervisor's socket to uid 10001.

Home Assistant mounts ``/run/supervisor/api/supervisor.sock`` mode 0600
root:root, and the App's processes run as uid 10001.  ``addon/run.sh`` (root
PID 1 until its final exec) starts ``addon/supervisor_proxy.py``, which listens
on a uid-10001 socket and relays raw bytes to the Supervisor socket.

These tests run the real relay over temporary Unix sockets: transparent byte
relay, concurrent connections, a real WebSocket upgrade through the bridge,
stale socket cleanup, 0600 permissions, owner wiring, upstream-missing failure
without leaving a socket behind, and no payload/header logging.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import os
import shutil
import stat
import sys
import tempfile
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
PROXY_PATH = REPO_ROOT / "addon" / "supervisor_proxy.py"


def _load_proxy():
    spec = importlib.util.spec_from_file_location("wm_supervisor_proxy_under_test", PROXY_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def proxy():
    assert PROXY_PATH.exists(), "addon/supervisor_proxy.py is missing"
    return _load_proxy()


@pytest.fixture()
def sock_dir():
    """A short directory: macOS caps AF_UNIX paths at ~104 bytes."""
    path = Path(tempfile.mkdtemp(prefix="wmp", dir="/tmp"))
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


async def _echo_upstream(path: Path) -> asyncio.AbstractServer:
    async def echo(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                data = await reader.read(65536)
                if not data:
                    break
                writer.write(data)
                await writer.drain()
        finally:
            writer.close()

    return await asyncio.start_unix_server(echo, path=str(path))


async def _roundtrip(sock_path: Path, payload: bytes) -> bytes:
    reader, writer = await asyncio.open_unix_connection(str(sock_path))
    try:
        writer.write(payload)
        await writer.drain()
        return await reader.readexactly(len(payload))
    finally:
        writer.close()
        await writer.wait_closed()


class TestProxyRelay:
    async def test_relays_raw_bytes_both_directions(self, proxy, sock_dir: Path) -> None:
        upstream = sock_dir / "u.sock"
        listen = sock_dir / "b.sock"
        upstream_server = await _echo_upstream(upstream)
        server = await proxy.start_server(
            str(upstream), str(listen), uid=None, gid=None
        )
        try:
            assert await _roundtrip(listen, b"hello supervisor\n") == b"hello supervisor\n"
            # Large payload echoes completely (relay must not truncate).
            big = b"x" * (512 * 1024)
            assert await _roundtrip(listen, big) == big
        finally:
            server.close()
            await server.wait_closed()
            upstream_server.close()
            await upstream_server.wait_closed()

    async def test_multiple_concurrent_connections(self, proxy, sock_dir: Path) -> None:
        upstream = sock_dir / "u.sock"
        listen = sock_dir / "b.sock"
        upstream_server = await _echo_upstream(upstream)
        server = await proxy.start_server(str(upstream), str(listen))
        try:
            payloads = [bytes([65 + i]) * (100_000 + i) for i in range(6)]
            results = await asyncio.gather(*(_roundtrip(listen, p) for p in payloads))
            assert results == payloads
        finally:
            server.close()
            await server.wait_closed()
            upstream_server.close()
            await upstream_server.wait_closed()

    async def test_websocket_upgrade_through_the_bridge(
        self, proxy, sock_dir: Path
    ) -> None:
        """The engine connects with websockets over Unix socket; upgrade works."""
        import websockets
        from websockets.asyncio.server import unix_serve

        upstream = sock_dir / "u.sock"
        listen = sock_dir / "b.sock"
        seen_paths: list[str] = []

        async def handler(ws) -> None:
            seen_paths.append(ws.request.path)
            async for message in ws:
                await ws.send("echo:" + message)

        upstream_server = await unix_serve(handler, path=str(upstream))
        server = await proxy.start_server(str(upstream), str(listen))
        try:
            async with websockets.unix_connect(
                path=str(listen), uri="ws://localhost/core/websocket"
            ) as ws:
                await ws.send("ping")
                assert await ws.recv() == "echo:ping"
            assert seen_paths == ["/core/websocket"]
        finally:
            server.close()
            await server.wait_closed()
            upstream_server.close()
            await upstream_server.wait_closed()

    async def test_listen_socket_is_0600_and_owned_when_requested(
        self, proxy, sock_dir: Path
    ) -> None:
        upstream = sock_dir / "u.sock"
        listen = sock_dir / "b.sock"
        upstream_server = await _echo_upstream(upstream)
        calls: list[tuple] = []

        def fake_chown(path, uid, gid):
            calls.append((str(path), uid, gid))

        original_chown = proxy.os.chown
        proxy.os.chown = fake_chown  # type: ignore[attr-defined]
        try:
            server = await proxy.start_server(
                str(upstream), str(listen), uid=10001, gid=10001
            )
            try:
                assert stat.S_IMODE(os.stat(listen).st_mode) == 0o600
                assert calls == [(str(listen), 10001, 10001)]
            finally:
                server.close()
                await server.wait_closed()
        finally:
            proxy.os.chown = original_chown  # type: ignore[attr-defined]
            upstream_server.close()
            await upstream_server.wait_closed()

    async def test_chown_failure_is_not_fatal(
        self, proxy, sock_dir: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        upstream = sock_dir / "u.sock"
        listen = sock_dir / "b.sock"
        upstream_server = await _echo_upstream(upstream)

        def deny(path, uid, gid):
            raise PermissionError("not root")

        original_chown = proxy.os.chown
        proxy.os.chown = deny  # type: ignore[attr-defined]
        try:
            server = await proxy.start_server(
                str(upstream), str(listen), uid=10001, gid=10001
            )
            try:
                assert await _roundtrip(listen, b"ok") == b"ok"
            finally:
                server.close()
                await server.wait_closed()
        finally:
            proxy.os.chown = original_chown  # type: ignore[attr-defined]
            upstream_server.close()
            await upstream_server.wait_closed()

    async def test_removes_stale_socket_file_at_startup(
        self, proxy, sock_dir: Path
    ) -> None:
        upstream = sock_dir / "u.sock"
        listen = sock_dir / "b.sock"
        listen.write_text("stale")
        upstream_server = await _echo_upstream(upstream)
        server = await proxy.start_server(str(upstream), str(listen))
        try:
            assert await _roundtrip(listen, b"fresh") == b"fresh"
        finally:
            server.close()
            await server.wait_closed()
            upstream_server.close()
            await upstream_server.wait_closed()

    async def test_missing_upstream_fails_without_creating_listen_socket(
        self, proxy, sock_dir: Path
    ) -> None:
        upstream = sock_dir / "missing.sock"
        listen = sock_dir / "b.sock"
        with pytest.raises(FileNotFoundError):
            await proxy.start_server(str(upstream), str(listen))
        assert not listen.exists()

    async def test_upstream_going_away_does_not_kill_the_bridge(
        self, proxy, sock_dir: Path
    ) -> None:
        upstream = sock_dir / "u.sock"
        listen = sock_dir / "b.sock"
        upstream_server = await _echo_upstream(upstream)
        server = await proxy.start_server(str(upstream), str(listen))
        try:
            upstream_server.close()
            await upstream_server.wait_closed()
            # A connection with no upstream closes cleanly, without traceback.
            reader, writer = await asyncio.open_unix_connection(str(listen))
            writer.write(b"x")
            await writer.drain()
            # Linux may reset the Unix stream if the relay closes it with the
            # probe byte still unread; either way the client gets no data and
            # the bridge keeps serving.
            with contextlib.suppress(ConnectionResetError):
                assert await reader.read(10) == b""
            writer.close()
            with contextlib.suppress(ConnectionResetError):
                await writer.wait_closed()
            # The bridge is still serving; re-create upstream and connect again.
            upstream_server = await _echo_upstream(upstream)
            try:
                assert await _roundtrip(listen, b"back") == b"back"
            finally:
                upstream_server.close()
                await upstream_server.wait_closed()
        finally:
            server.close()
            await server.wait_closed()

    async def test_payload_and_headers_are_not_logged(
        self, proxy, sock_dir: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        upstream = sock_dir / "u.sock"
        listen = sock_dir / "b.sock"
        upstream_server = await _echo_upstream(upstream)
        server = await proxy.start_server(str(upstream), str(listen))
        try:
            marker = b"redaction-test-payload-token"
            request = (
                b"GET /addons/self/info HTTP/1.1\r\n"
                b"Host: localhost\r\n"
                b"Authorization: Bearer " + marker + b"\r\n\r\n"
            )
            assert await _roundtrip(listen, request) == request
            captured = capsys.readouterr()
            assert "redaction-test-payload-token" not in captured.out
            assert "redaction-test-payload-token" not in captured.err
        finally:
            server.close()
            await server.wait_closed()
            upstream_server.close()
            await upstream_server.wait_closed()


class TestProxyMain:
    def test_missing_upstream_exits_nonzero_with_clear_log(
        self, sock_dir: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        proxy = _load_proxy()
        listen = sock_dir / "b.sock"
        rc = proxy.main(
            [
                "--upstream",
                str(sock_dir / "missing.sock"),
                "--listen",
                str(listen),
            ]
        )
        assert rc != 0
        out = capsys.readouterr()
        combined = (out.out + out.err).lower()
        assert "upstream" in combined or "missing" in combined
        assert "traceback" not in combined
        assert not listen.exists()

    def test_help_exits_zero(self, capsys: pytest.CaptureFixture[str]) -> None:
        proxy = _load_proxy()
        with pytest.raises(SystemExit) as exc:
            proxy.main(["--help"])
        assert exc.value.code == 0

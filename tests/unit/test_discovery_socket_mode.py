"""Discovery publisher over the Supervisor Unix socket (item 73).

With ``supervisor_api_tcp: false`` the Supervisor no longer injects
``SUPERVISOR_TOKEN``.  ``addon/run.sh`` exports ``WM_SUPERVISOR_SOCKET`` (the
root-run bridge at ``/run/wm/supervisor.sock``); ``addon/discovery.py`` then
performs ``GET /addons/self/info`` and ``POST /discovery`` as raw HTTP over that
Unix socket with no credential (the socket mount is the authentication).  The
legacy TCP ``SUPERVISOR_TOKEN`` path and the standalone no-op path are kept.

These tests use a real HTTP server on a temporary Unix socket for the socket
path, and a stubbed ``urlopen`` for the TCP fallback.
"""

from __future__ import annotations

import importlib.util
import json
import shutil
import socketserver
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
DISCOVERY_PATH = REPO_ROOT / "addon" / "discovery.py"


@pytest.fixture()
def sock_dir():
    path = Path(tempfile.mkdtemp(prefix="wmd", dir="/tmp"))
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def _load(monkeypatch: pytest.MonkeyPatch, env: dict[str, str | None]):
    for key, value in env.items():
        if value is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, value)
    name = "wm_discovery_sock_" + str(abs(hash(tuple(sorted(env.items())))))
    spec = importlib.util.spec_from_file_location(name, DISCOVERY_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class _UnixHTTPServer(socketserver.UnixStreamServer):
    allow_reuse_address = True


def _serve_unix(path: Path, handler_cls: type[BaseHTTPRequestHandler]):
    server = _UnixHTTPServer(str(path), handler_cls)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


class _Recorder:
    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []


def _handler_for(recorder: _Recorder, *, discovery_status: int = 200):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):  # pragma: no cover - quiet server
            return

        def _record(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length else b""
            recorder.requests.append(
                {
                    "method": self.command,
                    "path": self.path,
                    "headers": dict(self.headers.items()),
                    "body": body,
                }
            )

        def do_GET(self):
            self._record()
            if self.path == "/addons/self/info":
                payload = json.dumps({"data": {"hostname": "sock-app-host"}}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            else:
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()

        def do_POST(self):
            self._record()
            body = b'{"result": "ok"}'
            self.send_response(discovery_status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    return Handler


class TestSocketTransport:
    def test_self_info_over_socket_without_token(
        self, monkeypatch: pytest.MonkeyPatch, sock_dir: Path
    ) -> None:
        sock = sock_dir / "s.sock"
        recorder = _Recorder()
        server, _ = _serve_unix(sock, _handler_for(recorder))
        try:
            module = _load(
                monkeypatch,
                {
                    "SUPERVISOR_TOKEN": None,
                    "WM_SUPERVISOR_SOCKET": str(sock),
                    "WM_DISCOVERY_HOST": None,
                },
            )
            assert module._supervisor_self_info() == {"hostname": "sock-app-host"}
            assert len(recorder.requests) == 1
            req = recorder.requests[0]
            assert req["method"] == "GET"
            assert req["path"] == "/addons/self/info"
            assert "Authorization" not in req["headers"]
        finally:
            server.shutdown()
            server.server_close()

    def test_self_info_carries_bearer_when_legacy_token_present(
        self, monkeypatch: pytest.MonkeyPatch, sock_dir: Path
    ) -> None:
        sock = sock_dir / "s.sock"
        recorder = _Recorder()
        server, _ = _serve_unix(sock, _handler_for(recorder))
        try:
            module = _load(
                monkeypatch,
                {
                    "SUPERVISOR_TOKEN": "redaction-test-supervisor-token",
                    "WM_SUPERVISOR_SOCKET": str(sock),
                },
            )
            assert module._supervisor_self_info() == {"hostname": "sock-app-host"}
            req = recorder.requests[0]
            assert req["headers"].get("Authorization") == (
                "Bearer redaction-test-supervisor-token"
            )
        finally:
            server.shutdown()
            server.server_close()

    def test_publish_over_socket_posts_json(
        self, monkeypatch: pytest.MonkeyPatch, sock_dir: Path
    ) -> None:
        sock = sock_dir / "s.sock"
        recorder = _Recorder()
        server, _ = _serve_unix(sock, _handler_for(recorder))
        try:
            module = _load(
                monkeypatch,
                {"SUPERVISOR_TOKEN": None, "WM_SUPERVISOR_SOCKET": str(sock)},
            )
            message = {"service": "wattmosaic", "config": {"host": "h", "port": "8787"}}
            assert module.publish(message) is True
            req = recorder.requests[0]
            assert req["method"] == "POST"
            assert req["path"] == "/discovery"
            assert json.loads(req["body"]) == message
            assert req["headers"].get("Content-Type") == "application/json"
            assert "Authorization" not in req["headers"]
        finally:
            server.shutdown()
            server.server_close()

    def test_publish_http_error_over_socket_returns_false(
        self, monkeypatch: pytest.MonkeyPatch, sock_dir: Path, capsys
    ) -> None:
        sock = sock_dir / "s.sock"
        recorder = _Recorder()
        server, _ = _serve_unix(sock, _handler_for(recorder, discovery_status=403))
        try:
            module = _load(
                monkeypatch,
                {"SUPERVISOR_TOKEN": None, "WM_SUPERVISOR_SOCKET": str(sock)},
            )
            assert module.publish(
                {"service": "wattmosaic", "config": {"host": "h", "port": "8787"}}
            ) is False
            out = capsys.readouterr().out
            assert "403" in out
            assert "redaction-test" not in out
        finally:
            server.shutdown()
            server.server_close()

    def test_missing_bridge_falls_back_to_tcp_token(
        self, monkeypatch: pytest.MonkeyPatch, sock_dir: Path, capsys
    ) -> None:
        missing = sock_dir / "missing.sock"
        module = _load(
            monkeypatch,
            {
                "SUPERVISOR_TOKEN": "redaction-test-supervisor-token",
                "WM_SUPERVISOR_SOCKET": str(missing),
                "WM_SUPERVISOR_URL": "http://supervisor",
            },
        )
        seen: dict[str, Any] = {}

        class Response:
            status = 200

            def read(self):
                return b'{"data": {"hostname": "tcp-host"}}'

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        def capture(request, **_kwargs):
            seen["url"] = request.full_url
            seen["auth"] = request.get_header("Authorization")
            return Response()

        monkeypatch.setattr(module.urllib.request, "urlopen", capture)
        assert module._supervisor_self_info() == {"hostname": "tcp-host"}
        assert seen["url"] == "http://supervisor/addons/self/info"
        assert seen["auth"] == "Bearer redaction-test-supervisor-token"

    def test_missing_bridge_without_token_is_not_fatal(
        self, monkeypatch: pytest.MonkeyPatch, sock_dir: Path
    ) -> None:
        module = _load(
            monkeypatch,
            {
                "SUPERVISOR_TOKEN": None,
                "WM_SUPERVISOR_SOCKET": str(sock_dir / "missing.sock"),
                "WM_DISCOVERY_HOST": "engine",
                "WM_DISCOVERY_WAIT_S": "0",
            },
        )
        monkeypatch.setattr(module, "_gateway_ready", lambda: True)
        called: list[Any] = []
        module.log = lambda message, level="info": called.append(message)
        # main() tolerates an unavailable socket: it logs once and exits 0.
        assert module.main([]) == 0
        assert called


class TestSocketMain:
    def test_main_publishes_over_socket_without_token(
        self, monkeypatch: pytest.MonkeyPatch, sock_dir: Path
    ) -> None:
        sock = sock_dir / "s.sock"
        recorder = _Recorder()
        server, _ = _serve_unix(sock, _handler_for(recorder))
        try:
            module = _load(
                monkeypatch,
                {
                    "SUPERVISOR_TOKEN": None,
                    "WM_SUPERVISOR_SOCKET": str(sock),
                    "WM_DISCOVERY_HOST": None,
                    "WM_DISCOVERY_WAIT_S": "0",
                    "WM_DISCOVERY_ENABLED": "true",
                },
            )
            monkeypatch.setattr(module, "_gateway_ready", lambda: True)
            assert module.main([]) == 0
            paths = [(r["method"], r["path"]) for r in recorder.requests]
            assert ("GET", "/addons/self/info") in paths
            assert ("POST", "/discovery") in paths
            post = [r for r in recorder.requests if r["method"] == "POST"][-1]
            body = json.loads(post["body"])
            assert body["service"] == "wattmosaic"
            assert body["config"]["port"] == "8787"
        finally:
            server.shutdown()
            server.server_close()

    def test_dry_run_skips_when_only_socket_configured_but_missing(
        self, monkeypatch: pytest.MonkeyPatch, sock_dir: Path, capsys
    ) -> None:
        """Dry-run still prints the message when the socket path is configured."""
        module = _load(
            monkeypatch,
            {
                "SUPERVISOR_TOKEN": None,
                "WM_SUPERVISOR_SOCKET": str(sock_dir / "missing.sock"),
                "WM_DISCOVERY_HOST": "local-wattmosaic-engine",
            },
        )
        assert module.main(["--dry-run"]) == 0
        printed = json.loads(capsys.readouterr().out)
        assert printed["config"]["host"] == "local-wattmosaic-engine"

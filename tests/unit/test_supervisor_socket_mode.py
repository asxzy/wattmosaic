"""Supervisor Unix-socket transport (item 73) — engine/config side.

Home Assistant's Supervisor token over TCP is deprecated (removal 2027.6.0).
The App declares ``supervisor_api_tcp: false`` so no ``SUPERVISOR_TOKEN`` is
injected, and reaches Supervisor/Core through the mounted Unix socket
(``/run/supervisor/api/supervisor.sock``), bridged by
``addon/supervisor_proxy.py`` for the uid-10001 processes.

These tests pin the engine half: socket config without a token, validation that
still refuses a standalone config with neither token nor socket, the websocket
URL/connect selection (64 MiB frame cap preserved), the empty-token handshake
the Supervisor socket accepts, and token/path redaction.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from wattmosaic_engine.config.settings import EngineConfig
from wattmosaic_engine.ingestion.ha_source import (
    MAX_FRAME_BYTES,
    HASource,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
SOCKET = "/run/wm/supervisor.sock"


class _FakeWebSocket:
    """Minimal websocket double for the auth handshake."""

    def __init__(self, incoming: list[dict]) -> None:
        self._incoming = list(incoming)
        self.sent: list[dict] = []

    async def recv(self) -> str:
        return json.dumps(self._incoming.pop(0))

    async def send(self, message: str) -> None:
        self.sent.append(json.loads(message))


# --------------------------------------------------------------------------- #
# App manifest
# --------------------------------------------------------------------------- #


class TestAddonManifest:
    def test_supervisor_tcp_token_is_disabled(self) -> None:
        cfg = yaml.safe_load((REPO_ROOT / "addon" / "config.yaml").read_text())
        assert cfg["supervisor_api_tcp"] is False
        # Core REST/WebSocket access still goes through the Supervisor proxy.
        assert cfg["homeassistant_api"] is True
        assert cfg["discovery"] == ["wattmosaic"]

    def test_manifest_does_not_advertise_supervisor_token_fallback(self) -> None:
        text = (REPO_ROOT / "addon" / "config.yaml").read_text()
        head = "\n".join(line for line in text.splitlines() if line.lstrip().startswith("#"))
        # The old comment described SUPERVISOR_TOKEN as the normal path; it may
        # still be named as a legacy fallback, never as the primary mechanism.
        assert "supervisor_api_tcp: false" in text
        assert "Grants SUPERVISOR_TOKEN access" not in head


# --------------------------------------------------------------------------- #
# EngineConfig
# --------------------------------------------------------------------------- #


class TestConfigSocketMode:
    def test_socket_mode_does_not_require_a_token(self) -> None:
        cfg = EngineConfig.from_env(
            {
                "WM_HA_URL": "http://homeassistant:8123",
                "WM_HA_TOKEN": "",
                "WM_HA_WS_SOCKET": SOCKET,
            },
            dotenv_path="/nonexistent.env",
        )
        assert cfg.ha_ws_socket == SOCKET
        assert cfg.ha_token == ""
        assert cfg.validate() == []

    def test_standalone_still_requires_a_token(self) -> None:
        cfg = EngineConfig.from_env(
            {
                "WM_HA_URL": "http://homeassistant:8123",
                "WM_HA_TOKEN": "",
                "WM_HA_WS_SOCKET": "",
            },
            dotenv_path="/nonexistent.env",
        )
        problems = cfg.validate()
        assert any("token" in p.lower() for p in problems), problems

    def test_redacted_shows_socket_path_but_never_the_token(self) -> None:
        cfg = EngineConfig.from_env(
            {
                "WM_HA_URL": "http://homeassistant:8123",
                "WM_HA_TOKEN": "redaction-test-engine-token",
                "WM_HA_WS_SOCKET": SOCKET,
            },
            dotenv_path="/nonexistent.env",
        )
        redacted = cfg.redacted()
        assert redacted["ha_ws_socket"] == SOCKET
        assert redacted["ha_token"] == "***"
        assert "redaction-test-engine-token" not in json.dumps(redacted)

    def test_redacted_socket_mode_with_no_token(self) -> None:
        cfg = EngineConfig.from_env(
            {
                "WM_HA_URL": "http://homeassistant:8123",
                "WM_HA_TOKEN": "",
                "WM_HA_WS_SOCKET": SOCKET,
            },
            dotenv_path="/nonexistent.env",
        )
        redacted = cfg.redacted()
        assert redacted["ha_ws_socket"] == SOCKET
        assert redacted["ha_token"] == ""


# --------------------------------------------------------------------------- #
# HASource socket selection
# --------------------------------------------------------------------------- #


class TestHASourceSocketSelection:
    def test_socket_mode_allows_empty_token(self) -> None:
        source = HASource(
            "http://homeassistant:8123",
            "",
            socket_path=SOCKET,
        )
        assert source._socket_path == SOCKET
        assert source._token == ""

    def test_no_token_and_no_socket_still_raises(self) -> None:
        with pytest.raises(ValueError, match="token"):
            HASource("http://homeassistant:8123", "")

    def test_socket_websocket_url_targets_core_websocket(self) -> None:
        source = HASource("http://homeassistant:8123", "", socket_path=SOCKET)
        assert source._ws_url() == "ws://localhost/core/websocket"

    def test_tcp_websocket_url_is_unchanged(self) -> None:
        source = HASource("http://supervisor/core", "redaction-test-token")
        assert source._ws_url() == "ws://supervisor/core/api/websocket"

    def test_connect_uses_unix_connect_with_full_uri_and_frame_cap(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import websockets

        calls: dict[str, object] = {}

        def fake_unix_connect(*args, **kwargs):
            calls["args"] = args
            calls["kwargs"] = kwargs
            return object()

        def fail_connect(*args, **kwargs):  # pragma: no cover - must not run
            raise AssertionError("TCP websockets.connect called in socket mode")

        monkeypatch.setattr(websockets, "unix_connect", fake_unix_connect)
        monkeypatch.setattr(websockets, "connect", fail_connect)

        source = HASource("http://homeassistant:8123", "", socket_path=SOCKET)
        source._connect()

        assert calls["kwargs"]["path"] == SOCKET
        assert calls["kwargs"]["uri"] == "ws://localhost/core/websocket"
        assert calls["kwargs"]["max_size"] == MAX_FRAME_BYTES
        assert MAX_FRAME_BYTES >= 64 * 1024 * 1024

    def test_tcp_connect_keeps_frame_cap_and_connected_url(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import websockets

        calls: dict[str, object] = {}

        def fake_connect(uri, **kwargs):
            calls["uri"] = uri
            calls["kwargs"] = kwargs
            return object()

        monkeypatch.setattr(websockets, "connect", fake_connect)

        source = HASource("http://supervisor/core", "redaction-test-token")
        source._connect()

        assert calls["uri"] == "ws://supervisor/core/api/websocket"
        assert calls["kwargs"]["max_size"] == MAX_FRAME_BYTES

    def test_injected_connect_factory_still_receives_url(self) -> None:
        seen: list[str] = []

        def factory(url: str):
            seen.append(url)
            return object()

        source = HASource(
            "http://homeassistant:8123",
            "",
            socket_path=SOCKET,
            connect_factory=factory,
        )
        source._connect()
        assert seen == ["ws://localhost/core/websocket"]

    def test_from_config_passes_the_socket_path(self) -> None:
        cfg = EngineConfig(
            ha_url="http://homeassistant:8123",
            ha_token="",
            ha_ws_socket=SOCKET,
        )
        source = HASource.from_config(cfg)
        assert source._socket_path == SOCKET
        assert source._token == ""

    async def test_empty_token_auth_handshake_over_socket(self) -> None:
        """The Supervisor socket authenticates by mount; Core accepts empty."""
        source = HASource("http://homeassistant:8123", "", socket_path=SOCKET)
        ws = _FakeWebSocket([{"type": "auth_required"}, {"type": "auth_ok"}])
        await source._authenticate(ws)
        assert ws.sent == [{"type": "auth", "access_token": ""}]

    async def test_auth_ok_without_challenge_is_accepted(self) -> None:
        source = HASource("http://homeassistant:8123", "", socket_path=SOCKET)
        ws = _FakeWebSocket([{"type": "auth_ok"}])
        await source._authenticate(ws)
        assert ws.sent == []

    async def test_rejected_empty_token_is_reported(self) -> None:
        source = HASource("http://homeassistant:8123", "", socket_path=SOCKET)
        ws = _FakeWebSocket([{"type": "auth_required"}, {"type": "auth_invalid"}])
        with pytest.raises(PermissionError):
            await source._authenticate(ws)

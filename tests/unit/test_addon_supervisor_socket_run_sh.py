"""run.sh Supervisor-socket connection resolution (item 73).

``addon/run.sh`` decides, before dropping privileges, whether the App reaches
Home Assistant through the Supervisor Unix socket (via the root-run bridge
``addon/supervisor_proxy.py``), the legacy ``SUPERVISOR_TOKEN`` over TCP, or an
explicit ``ha_token`` / ``ha_url``.  These tests execute the real script with
``--print-config`` (no process is started) and a fake ``id`` reporting root so
the container branch is exercised; a real AF_UNIX socket stands in for the
Supervisor's mounted socket.
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import tempfile
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
RUN_SH = REPO_ROOT / "addon" / "run.sh"
SOCKET_TOKEN = "redaction-test-supervisor-token"


@pytest.fixture()
def short_dir():
    path = Path(tempfile.mkdtemp(prefix="wmr", dir="/tmp"))
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


@pytest.fixture()
def fake_root(tmp_path: Path) -> Path:
    """A PATH dir whose ``id`` reports root (so run.sh takes the App branch)."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    real_id = shutil.which("id") or "/usr/bin/id"
    fake = bin_dir / "id"
    fake.write_text(
        "#!/usr/bin/env bash\n"
        'if [[ "${1:-}" == "-u" ]]; then echo 0; exit 0; fi\n'
        f'exec "{real_id}" "$@"\n'
    )
    fake.chmod(0o755)
    return bin_dir


def _make_socket(path: Path) -> socket.socket:
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(path))
    server.listen(1)
    return server


def _env(options: dict | None, extra: dict[str, str]) -> dict[str, str]:
    env = {
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": os.environ.get("HOME", "/tmp"),
        "TMPDIR": "/tmp",
    }
    for name in list(os.environ):
        if name.startswith(("HA_", "WM_", "SUPERVISOR_")):
            env.pop(name, None)
    if options is not None:
        fd, path = tempfile.mkstemp(prefix="wmo", suffix=".json", dir="/tmp")
        os.close(fd)
        Path(path).write_text(__import__("json").dumps(options))
        env["WM_OPTIONS_FILE"] = path
    env.update(extra)
    return env


def _run(env: dict[str, str], tmp_path: Path, fake_root: Path | None = None):
    if fake_root is not None:
        env = {**env, "PATH": f"{fake_root}:{env['PATH']}"}
    return subprocess.run(
        ["bash", str(RUN_SH), "--print-config"],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )


def _value(out: str, name: str) -> str:
    for line in out.splitlines():
        if line.startswith(name + " "):
            return line.split("=", 1)[1].strip()
    raise AssertionError(f"{name} not found in:\n{out}")


DEFAULT_OPTIONS = {"ha_url": "http://homeassistant:8123", "ha_token": "", "api_token": ""}


class TestSocketResolution:
    def test_socket_mode_needs_no_token_and_exports_bridge_path(
        self, short_dir: Path, tmp_path: Path, fake_root: Path
    ) -> None:
        sup_sock = short_dir / "supervisor.sock"
        _make_socket(sup_sock).close()
        bridge = "/run/wm/supervisor.sock"
        env = _env(
            DEFAULT_OPTIONS,
            {
                "SUPERVISOR_SOCKET": str(sup_sock),
                "WM_SUPERVISOR_BRIDGE_SOCKET": bridge,
            },
        )
        result = _run(env, tmp_path, fake_root)
        assert result.returncode == 0, result.stdout + result.stderr
        out = result.stdout
        assert _value(out, "WM_HA_TOKEN") == "(empty)"
        assert _value(out, "WM_HA_WS_SOCKET") == bridge
        assert _value(out, "WM_SUPERVISOR_SOCKET") == bridge
        # The original root-only Supervisor path is not handed to uid 10001.
        assert _value(out, "WM_HA_WS_SOCKET") != str(sup_sock)
        assert _value(out, "WM_HA_URL") == "http://homeassistant:8123"

    def test_socket_mode_keeps_the_original_socket_out_of_engine_env(
        self, short_dir: Path, tmp_path: Path, fake_root: Path
    ) -> None:
        sup_sock = short_dir / "supervisor.sock"
        _make_socket(sup_sock).close()
        env = _env(
            DEFAULT_OPTIONS,
            {
                "SUPERVISOR_SOCKET": str(sup_sock),
                "WM_SUPERVISOR_BRIDGE_SOCKET": "/run/wm/supervisor.sock",
            },
        )
        result = _run(env, tmp_path, fake_root)
        assert result.returncode == 0, result.stdout + result.stderr
        assert str(sup_sock) not in result.stdout

    def test_explicit_ha_token_is_unchanged_even_with_socket(
        self, short_dir: Path, tmp_path: Path, fake_root: Path
    ) -> None:
        sup_sock = short_dir / "supervisor.sock"
        _make_socket(sup_sock).close()
        options = {
            "ha_url": "http://homeassistant:8123",
            "ha_token": "redaction-test-user-token",
            "api_token": "",
        }
        env = _env(DEFAULT_OPTIONS | options, {"SUPERVISOR_SOCKET": str(sup_sock)})
        result = _run(env, tmp_path, fake_root)
        assert result.returncode == 0, result.stdout + result.stderr
        out = result.stdout
        assert _value(out, "WM_HA_TOKEN") == "***set(25 chars)"
        assert _value(out, "WM_HA_URL") == "http://homeassistant:8123"
        assert _value(out, "WM_HA_WS_SOCKET") == "<unset>"
        assert "redaction-test-user-token" not in out

    def test_custom_ha_url_never_switches_to_socket_even_with_supervisor_token(
        self, short_dir: Path, tmp_path: Path, fake_root: Path
    ) -> None:
        sup_sock = short_dir / "supervisor.sock"
        _make_socket(sup_sock).close()
        options = {
            "ha_url": "http://192.0.2.10:8123",
            "ha_token": "",
            "api_token": "",
        }
        env = _env(
            options,
            {
                "SUPERVISOR_SOCKET": str(sup_sock),
                "SUPERVISOR_TOKEN": SOCKET_TOKEN,
            },
        )
        result = _run(env, tmp_path, fake_root)
        assert result.returncode == 0, result.stdout + result.stderr
        out = result.stdout
        assert _value(out, "WM_HA_URL") == "http://192.0.2.10:8123"
        assert _value(out, "WM_HA_WS_SOCKET") == "<unset>"
        assert _value(out, "WM_HA_TOKEN") == "***set(31 chars)"
        assert SOCKET_TOKEN not in out

    def test_socket_preferred_over_legacy_supervisor_token(
        self, short_dir: Path, tmp_path: Path, fake_root: Path
    ) -> None:
        sup_sock = short_dir / "supervisor.sock"
        _make_socket(sup_sock).close()
        env = _env(
            DEFAULT_OPTIONS,
            {
                "SUPERVISOR_SOCKET": str(sup_sock),
                "WM_SUPERVISOR_BRIDGE_SOCKET": "/run/wm/supervisor.sock",
                "SUPERVISOR_TOKEN": SOCKET_TOKEN,
            },
        )
        result = _run(env, tmp_path, fake_root)
        assert result.returncode == 0, result.stdout + result.stderr
        out = result.stdout
        assert _value(out, "WM_HA_WS_SOCKET") == "/run/wm/supervisor.sock"
        assert _value(out, "WM_HA_TOKEN") == "(empty)"
        assert _value(out, "WM_HA_URL") == "http://homeassistant:8123"
        assert SOCKET_TOKEN not in out

    def test_absent_socket_falls_back_to_legacy_token(self, tmp_path: Path, fake_root: Path) -> None:
        env = _env(
            DEFAULT_OPTIONS,
            {
                "SUPERVISOR_SOCKET": "/tmp/does-not-exist-wm-supervisor.sock",
                "SUPERVISOR_TOKEN": SOCKET_TOKEN,
            },
        )
        result = _run(env, tmp_path, fake_root)
        assert result.returncode == 0, result.stdout + result.stderr
        out = result.stdout
        assert _value(out, "WM_HA_URL") == "http://supervisor/core"
        assert _value(out, "WM_HA_TOKEN") == "***set(31 chars)"
        assert _value(out, "WM_HA_WS_SOCKET") == "<unset>"
        assert SOCKET_TOKEN not in out

    def test_absent_socket_without_token_fails_with_clear_error(
        self, tmp_path: Path, fake_root: Path
    ) -> None:
        env = _env(
            DEFAULT_OPTIONS,
            {"SUPERVISOR_SOCKET": "/tmp/does-not-exist-wm-supervisor.sock"},
        )
        result = _run(env, tmp_path, fake_root)
        assert result.returncode != 0
        combined = result.stdout + result.stderr
        assert "no Home Assistant token" in combined
        assert "Supervisor socket" in combined

    def test_explicit_wm_ha_ws_socket_works_without_root_or_supervisor_env(
        self, short_dir: Path, tmp_path: Path
    ) -> None:
        """Developers/tests can point the engine at a bridge socket directly."""
        bridge = short_dir / "bridge.sock"
        env = _env(DEFAULT_OPTIONS, {"WM_HA_WS_SOCKET": str(bridge)})
        result = _run(env, tmp_path)
        assert result.returncode == 0, result.stdout + result.stderr
        out = result.stdout
        assert _value(out, "WM_HA_WS_SOCKET") == str(bridge)
        assert _value(out, "WM_SUPERVISOR_SOCKET") == str(bridge)
        assert _value(out, "WM_HA_TOKEN") == "(empty)"


class TestSocketDeployment:
    def test_both_dockerfiles_copy_the_bridge(self) -> None:
        for name in ("Dockerfile", "addon/Dockerfile"):
            text = (REPO_ROOT / name).read_text()
            assert "supervisor_proxy.py" in text, name

    def test_validate_and_packaging_know_the_bridge(self) -> None:
        validate = (REPO_ROOT / "scripts" / "validate_addon.sh").read_text()
        assert "supervisor_proxy.py" in validate
        package = (REPO_ROOT / "scripts" / "package_addon.sh").read_text()
        assert "supervisor_proxy.py" in package

    def test_config_declares_supervisor_api_tcp_false_and_schema_valid(self) -> None:
        cfg = yaml.safe_load((REPO_ROOT / "addon" / "config.yaml").read_text())
        assert cfg.get("supervisor_api_tcp") is False
        assert cfg.get("homeassistant_api") is True
        # No new options were added: supervisor_api_tcp is a capability flag.
        assert "supervisor_api_tcp" not in cfg.get("options", {})
        assert "supervisor_api_tcp" not in cfg.get("schema", {})

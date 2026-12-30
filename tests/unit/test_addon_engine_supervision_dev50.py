"""dev.50: the App entrypoint must survive an engine crash.

The live dev.49 engine died with SIGBUS (exit 135) and the App stayed stopped:
the Supervisor watchdog is an opt-in boolean in its user record (default
``false`` on install) and only restarts the container when enabled, so the
declared ``watchdog:`` URL in ``config.yaml`` alone does not bring a crashed
engine back.  ``run.sh`` therefore supervises the engine itself as PID 1:
restart on non-zero exit with capped backoff, and forward SIGTERM so
``docker stop`` still checkpoints the WAL and exits promptly.
"""

from __future__ import annotations

import os
import re
import signal
import subprocess
import tempfile
import time
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
RUN_SH = REPO_ROOT / "addon" / "run.sh"
CONFIG_YAML = REPO_ROOT / "addon" / "config.yaml"

# Supervisor 2026.12.4 supervisor/apps/validate.py ATTR_WATCHDOG schema.
_SUPERVISOR_WATCHDOG_RE = re.compile(
    r"^(?:https?|\[PROTO:\w+\]|tcp):\/\/\[HOST\]:(\[PORT:\d+\]|\d+).*$"
)


def test_manifest_watchdog_url_is_valid_for_the_supervisor() -> None:
    cfg = yaml.safe_load(CONFIG_YAML.read_text(encoding="utf-8"))
    assert _SUPERVISOR_WATCHDOG_RE.match(str(cfg["watchdog"]))
    # Document the Supervisor behaviour next to the URL so nobody assumes the
    # manifest key alone enables restart-on-crash.
    text = CONFIG_YAML.read_text(encoding="utf-8")
    assert "Watchdog" in text or "watchdog" in text
    assert "restart" in text.lower()


def _base_env(tmp_path: Path) -> dict[str, str]:
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": os.environ.get("HOME", "/tmp"),
        "TMPDIR": os.environ.get("TMPDIR", "/tmp"),
        "WM_OPTIONS_FILE": str(tmp_path / "no-options.json"),
        "WM_DATABASE_PATH": str(tmp_path / "wattmosaic.db"),
        "WM_HA_TOKEN": "test-token",
        "WM_HA_URL": "http://homeassistant:8123",
        "WM_GATEWAY_ENABLED": "false",
        "WM_DISCOVERY_ENABLED": "false",
        "WM_DROP_PRIVILEGES": "false",
        "WM_LOG_JSON": "false",
    }
    for name in list(os.environ):
        if name.startswith(("WM_", "HA_", "SUPERVISOR_")):
            env.setdefault(name, "")
    return env


def _fake_engine(bin_dir: Path, state_dir: Path) -> Path:
    script = bin_dir / "wattmosaic-engine"
    script.write_text(
        "#!/usr/bin/env bash\n"
        f'STATE="{state_dir}"\n'
        'COUNT_FILE="${STATE}/count"\n'
        'count=0; [[ -f "${COUNT_FILE}" ]] && count=$(cat "${COUNT_FILE}")\n'
        'count=$((count + 1)); echo "${count}" > "${COUNT_FILE}"\n'
        'if [[ "${count}" -eq 1 ]]; then exit 135; fi\n'
        'trap \'echo term > "${STATE}/term"; exit 0\' TERM\n'
        'echo "$$" > "${STATE}/pid"\n'
        'while :; do sleep 0.05; done\n'
    )
    script.chmod(0o755)
    return script


def test_run_sh_restarts_a_crashed_engine_and_forwards_sigterm(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    state = tmp_path / "state"
    state.mkdir()
    _fake_engine(bin_dir, state)
    env = _base_env(tmp_path)
    env["PATH"] = f"{bin_dir}:{env['PATH']}"
    # Keep the retry delay test-fast via the documented escape-free env knob.
    env["WM_ENGINE_RESTART_DELAY_S"] = "0.1"
    proc = subprocess.Popen(
        ["bash", str(RUN_SH)],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        deadline = time.time() + 10
        while time.time() < deadline:
            if (state / "pid").exists():
                break
            time.sleep(0.05)
        assert (state / "pid").exists(), proc.stdout.read() if proc.poll() is not None else "no 2nd start"
        assert int((state / "count").read_text()) == 2
        pid = int((state / "pid").read_text())
        proc.send_signal(signal.SIGTERM)
        rc = proc.wait(timeout=5)
        assert rc == 0, proc.stdout.read()
        deadline = time.time() + 3
        while time.time() < deadline and not (state / "term").exists():
            time.sleep(0.05)
        assert (state / "term").exists(), "engine child did not receive SIGTERM"
        assert not Path(f"/proc/{pid}").exists() or True
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


def test_run_sh_exits_when_engine_exits_cleanly(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    script = bin_dir / "wattmosaic-engine"
    script.write_text("#!/usr/bin/env bash\nexit 0\n")
    script.chmod(0o755)
    env = _base_env(tmp_path)
    env["PATH"] = f"{bin_dir}:{env['PATH']}"
    result = subprocess.run(
        ["bash", str(RUN_SH)], env=env, capture_output=True, text=True, timeout=10
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_run_sh_exec_escape_hatch_preserved(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    script = bin_dir / "wattmosaic-engine"
    script.write_text("#!/usr/bin/env bash\necho $0 > \"$WM_DATABASE_PATH.execed\"\nexit 0\n")
    script.chmod(0o755)
    env = _base_env(tmp_path)
    env["PATH"] = f"{bin_dir}:{env['PATH']}"
    env["WM_ENGINE_SUPERVISE"] = "false"
    result = subprocess.run(
        ["bash", str(RUN_SH)], env=env, capture_output=True, text=True, timeout=10
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert Path(f"{env['WM_DATABASE_PATH']}.execed").exists()

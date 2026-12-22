"""App<->engine<->storage parity for the derived-table and evidence retention options.

``addon/config.yaml`` exposes the five derived-table horizons
(``retention_days_snapshots`` / ``_records`` / ``_ha_events`` / ``_groups`` /
``_residual_series``) and the two evidence horizons the prune job reads
(``evidence_retention_days`` / ``evidence_raw_retention_days``); ``addon/run.sh``
maps each to the ``WM_*`` name ``settings.py`` reads.  These tests mirror
``test_raw_capture_parity.py`` so the four places cannot drift:

* bounds: the App schema declaration must equal the engine validator range;
* defaults: the App option default must equal ``EngineConfig()``'s default and
  the ``run.sh`` OPTION_TABLE default (an upgrade changes nothing implicitly);
* wiring: ``EngineConfig.from_env`` honours each mapped env var and reports it
  in ``redacted()``;
* validation: out-of-range values are refused on both sides.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest
import yaml
from wattmosaic_engine.config.settings import (
    EVIDENCE_RETENTION_DAYS_RANGE,
    RETENTION_DAYS_DERIVED_RANGE,
    EngineConfig,
)
from wattmosaic_engine.storage import tiers

REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG_YAML = REPO_ROOT / "addon" / "config.yaml"
RUN_SH = REPO_ROOT / "addon" / "run.sh"

#: option name -> EngineConfig field name
DERIVED_OPTIONS: dict[str, str] = {
    "retention_days_snapshots": "retention_days_snapshots",
    "retention_days_records": "retention_days_records",
    "retention_days_ha_events": "retention_days_ha_events",
    "retention_days_groups": "retention_days_groups",
    "retention_days_residual_series": "retention_days_residual_series",
}
EVIDENCE_OPTIONS: dict[str, str] = {
    "evidence_retention_days": "evidence_retention_days",
    "evidence_raw_retention_days": "evidence_raw_retention_days",
}
ALL_OPTIONS = {**DERIVED_OPTIONS, **EVIDENCE_OPTIONS}
#: The opt-in L2/L4 horizons. Unlike the other options these default to *unset*
#: (disabled), so their shipped App default is an omitted key, not a value.
OPTIONAL_HORIZON_OPTIONS: dict[str, str] = {
    "retention_days_evidence": "retention_days_evidence",
    "retention_days_versions": "retention_days_versions",
}

#: The defaults pinned by this task: an upgrade must not change behaviour.
SHIPPED_DEFAULTS: dict[str, int] = {
    "retention_days_snapshots": 90,
    "retention_days_records": 90,
    "retention_days_ha_events": 90,
    "retention_days_groups": 90,
    "retention_days_residual_series": 30,
    "evidence_retention_days": 400,
    "evidence_raw_retention_days": 30,
}


def _config() -> dict:
    return yaml.safe_load(CONFIG_YAML.read_text(encoding="utf-8"))


def _option_table() -> dict[str, tuple[str, str]]:
    """Parse ``run.sh``'s ``OPTION_TABLE`` like ``validate_addon.sh`` does."""
    text = RUN_SH.read_text(encoding="utf-8")
    block = re.search(r'readonly OPTION_TABLE="\n(.*?)"\n', text, re.S)
    assert block is not None, "OPTION_TABLE not found in addon/run.sh"
    table: dict[str, tuple[str, str]] = {}
    for line in block.group(1).splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split("|")
        assert len(parts) == 3, f"malformed OPTION_TABLE line: {line}"
        table[parts[0]] = (parts[1], parts[2])
    return table


def _engine() -> EngineConfig:
    return EngineConfig.from_env(
        {"WM_HA_URL": "http://homeassistant:8123", "WM_HA_TOKEN": "t"},
        dotenv_path="/nonexistent.env",
    )


# --------------------------------------------------------------------------- #
# Supervisor contract for the shipped options/schema pair
#
# Mirrors ``supervisor/apps/options.py`` (AppOptions): every key in ``options``
# is validated against its schema entry *even when it is optional*, and a
# ``None`` value is rejected outright ("Missing required option"). An optional
# key (schema ending in ``?``) is only allowed to be absent, and every present
# ``int(a,b)`` value must be an int within the declared inclusive range.
# --------------------------------------------------------------------------- #

_SCHEMA_ELEMENT_RE = re.compile(
    r"^(?P<base>[a-z]+)(?:\((?P<args>[^)]*)\))?(?P<optional>\?)?$"
)


def _supervisor_validate(options: dict, schema: dict) -> list[str]:
    """Return the Supervisor's validation errors for an options/schema pair.

    Only the schema types ``addon/config.yaml`` uses are modelled (the
    ``int(a,b)``, ``float(a,b)``, ``str``/``password``/``url`` and
    ``list(a|b)`` forms).  An unknown declaration raises, so a new schema type
    cannot silently slip past this check.
    """
    errors: list[str] = []
    for key, decl in schema.items():
        declaration = str(decl)
        match = _SCHEMA_ELEMENT_RE.match(declaration)
        assert match is not None, f"unexpected schema declaration: {declaration!r}"
        if not match.group("optional") and key not in options:
            errors.append(f"Missing required option '{key}'")
    for key, value in options.items():
        if key not in schema:
            # The Supervisor ignores unknown option keys (with a warning).
            continue
        declaration = str(schema[key])
        match = _SCHEMA_ELEMENT_RE.match(declaration)
        assert match is not None, f"unexpected schema declaration: {declaration!r}"
        if value is None:
            errors.append(
                f"option '{key}' is null; omit an optional key instead of setting null"
            )
            continue
        base = match.group("base")
        args = match.group("args")
        if base == "int":
            if not isinstance(value, int) or isinstance(value, bool):
                errors.append(f"option '{key}' should be int, got {value!r}")
                continue
            low, high = (int(a) for a in args.split(",")) if args else (None, None)
            if (low is not None and value < low) or (
                high is not None and value > high
            ):
                errors.append(f"option '{key}'={value} is out of range {declaration}")
        elif base == "float":
            if not isinstance(value, (int, float)) or isinstance(value, bool):
                errors.append(f"option '{key}' should be float, got {value!r}")
                continue
            bounds = args.split(",") if args else ["", ""]
            low = float(bounds[0]) if bounds[0] else None
            high = float(bounds[1]) if len(bounds) > 1 and bounds[1] else None
            if (low is not None and value < low) or (high is not None and value > high):
                errors.append(f"option '{key}'={value} is out of range {declaration}")
        elif base == "bool":
            if not isinstance(value, bool):
                errors.append(f"option '{key}' should be bool, got {value!r}")
        elif base in ("str", "password"):
            if not isinstance(value, str):
                errors.append(f"option '{key}' should be str, got {value!r}")
        elif base == "url":
            if not isinstance(value, str) or not value.startswith(("http://", "https://")):
                errors.append(f"option '{key}' should be a url, got {value!r}")
        elif base == "list":
            allowed = (args or "").split("|")
            if str(value) not in allowed:
                errors.append(f"option '{key}'={value!r} not in {allowed}")
        else:
            raise AssertionError(f"unmodelled schema type for {key}: {declaration!r}")
    return errors


# --------------------------------------------------------------------------- #
# L2/L4 horizons: opt-in (unset = disabled), shipped validly to the Supervisor
# --------------------------------------------------------------------------- #


def test_shipped_options_satisfy_the_supervisor_contract() -> None:
    """A fresh install must start with the shipped defaults unmodified."""
    cfg = _config()
    assert _supervisor_validate(cfg["options"], cfg["schema"]) == []


@pytest.mark.parametrize("option", sorted(OPTIONAL_HORIZON_OPTIONS))
def test_l2_l4_option_is_optional_in_schema_and_omitted_from_shipped_options(
    option: str,
) -> None:
    cfg = _config()
    assert str(cfg["schema"][option]) == "int(1,3650)?"
    assert option not in cfg["options"], (
        "the Supervisor rejects null for an optional int(1,3650)?; the key "
        "must be omitted from options: so the horizon starts disabled"
    )


@pytest.mark.parametrize("option", sorted(OPTIONAL_HORIZON_OPTIONS))
def test_supervisor_helper_rejects_null_and_bad_values_for_optional_int(
    option: str,
) -> None:
    """Prove the contract check bites: null and invalid values are refused."""
    schema = {option: _config()["schema"][option]}
    assert _supervisor_validate({option: None}, schema), "null must be rejected"
    for bad in (0, 3651, "not-a-day", [30], {"days": 30}):
        assert _supervisor_validate({option: bad}, schema), bad


@pytest.mark.parametrize("option", sorted(OPTIONAL_HORIZON_OPTIONS))
def test_supervisor_helper_accepts_an_in_range_int_for_optional_int(
    option: str,
) -> None:
    schema = {option: _config()["schema"][option]}
    assert _supervisor_validate({}, schema) == []
    for good in (1, 30, 3650):
        assert _supervisor_validate({option: good}, schema) == [], good


@pytest.mark.parametrize("option", sorted(OPTIONAL_HORIZON_OPTIONS))
def test_l2_l4_engine_and_run_sh_default_to_disabled(option: str) -> None:
    table = _option_table()
    assert table[option][1] == "", "run.sh default must be empty (disabled)"
    assert getattr(EngineConfig(), OPTIONAL_HORIZON_OPTIONS[option]) is None
    assert getattr(_engine(), OPTIONAL_HORIZON_OPTIONS[option]) is None


@pytest.mark.parametrize("option", sorted(OPTIONAL_HORIZON_OPTIONS))
def test_shipped_options_resolve_l2_l4_to_none_in_the_engine(
    option: str, tmp_path: Path
) -> None:
    """run.sh -> env -> EngineConfig: the shipped App install starts disabled."""
    cfg = _config()
    printed = _print_config(tmp_path, {**cfg["options"], "ha_token": "x"})
    env_name, _default = _option_table()[option]
    assert printed[env_name] == ""
    engine_env = {**printed, "WM_HA_URL": "http://homeassistant:8123", "WM_HA_TOKEN": "t"}
    engine = EngineConfig.from_env(engine_env, dotenv_path="/nonexistent.env")
    assert getattr(engine, OPTIONAL_HORIZON_OPTIONS[option]) is None
    assert not [p for p in engine.validate() if option in p]


@pytest.mark.parametrize("option", sorted(OPTIONAL_HORIZON_OPTIONS))
def test_user_set_l2_l4_option_reaches_the_engine(option: str, tmp_path: Path) -> None:
    printed = _print_config(
        tmp_path,
        {"ha_url": "http://homeassistant:8123", "ha_token": "x", option: 30},
    )
    env_name, _default = _option_table()[option]
    assert printed[env_name] == "30"
    engine = EngineConfig.from_env(
        {**printed, "WM_HA_URL": "http://homeassistant:8123", "WM_HA_TOKEN": "t"},
        dotenv_path="/nonexistent.env",
    )
    assert getattr(engine, OPTIONAL_HORIZON_OPTIONS[option]) == 30
    assert not [p for p in engine.validate() if option in p]


@pytest.mark.parametrize("option", sorted(OPTIONAL_HORIZON_OPTIONS))
def test_run_sh_rejects_a_non_numeric_l2_l4_option(
    option: str, tmp_path: Path
) -> None:
    options_file = tmp_path / "options.json"
    options_file.write_text(
        json.dumps(
            {"ha_url": "http://homeassistant:8123", "ha_token": "x", option: "abc"}
        ),
        encoding="utf-8",
    )
    proc = subprocess.run(
        ["bash", str(RUN_SH), "--print-config"],
        cwd=REPO_ROOT,
        env={
            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
            "HOME": str(tmp_path),
            "WM_OPTIONS_FILE": str(options_file),
        },
        capture_output=True,
        text=True,
    )
    assert proc.returncode != 0, proc.stdout
    assert "must be numeric" in proc.stdout


@pytest.mark.parametrize("option", sorted(OPTIONAL_HORIZON_OPTIONS))
def test_schema_accepts_below_raw_horizon_but_engine_refuses_it(option: str) -> None:
    """The schema cannot express 'at least retention_days_raw'; the engine does."""
    schema = {option: _config()["schema"][option]}
    assert _supervisor_validate({option: 3}, schema) == []
    engine = _engine()
    engine_env = {
        "WM_HA_URL": "http://homeassistant:8123",
        "WM_HA_TOKEN": "t",
        _option_table()[option][0]: "3",
    }
    below = EngineConfig.from_env(engine_env, dotenv_path="/nonexistent.env")
    assert any(option in p for p in below.validate())
    assert not [p for p in engine.validate() if option in p]


# --------------------------------------------------------------------------- #
# Bounds: App schema == engine validator range
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("option", sorted(ALL_OPTIONS))
def test_addon_and_engine_bounds_match(option: str) -> None:
    cfg = _config()
    declaration = str(cfg["schema"][option])
    match = re.search(r"int\((\d+),\s*(\d+)\)", declaration)
    assert match is not None, f"unexpected schema declaration: {declaration!r}"
    addon_low, addon_high = int(match.group(1)), int(match.group(2))
    if option in DERIVED_OPTIONS:
        engine_low, engine_high = RETENTION_DAYS_DERIVED_RANGE
    else:
        engine_low, engine_high = EVIDENCE_RETENTION_DAYS_RANGE
    assert (addon_low, addon_high) == (engine_low, engine_high)


# --------------------------------------------------------------------------- #
# Defaults: shipped, engine and run.sh agree; an upgrade changes nothing
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("option", sorted(ALL_OPTIONS))
def test_addon_default_matches_engine_and_run_sh(option: str) -> None:
    cfg = _config()
    table = _option_table()
    default = SHIPPED_DEFAULTS[option]
    assert cfg["options"][option] == default
    assert getattr(EngineConfig(), ALL_OPTIONS[option]) == default
    assert table[option][1] == str(default), "run.sh default must match config.yaml"


def test_derived_defaults_equal_todays_values() -> None:
    """The five derived horizons keep their Z11 defaults (no implicit change)."""
    cfg = _engine()
    assert cfg.retention_days_snapshots == 90
    assert cfg.retention_days_records == 90
    assert cfg.retention_days_ha_events == 90
    assert cfg.retention_days_groups == 90
    assert cfg.retention_days_residual_series == 30
    assert cfg.evidence_retention_days == 400
    assert cfg.evidence_raw_retention_days == 30


def test_storage_defaults_match_engine() -> None:
    """The pure storage decision layer's fallbacks agree with the engine config."""
    assert tiers.DEFAULT_DERIVED_RETENTION_DAYS == {
        "inference_snapshots": 90,
        "event_inference_records": 90,
        "ha_events_v3": 90,
        "event_groups": 90,
        "event_group_members": 90,
        "reader_residual_series": 30,
    }
    assert tiers.DEFAULT_EVIDENCE_RETENTION_DAYS == 400
    assert tiers.DEFAULT_SAMPLES_RETENTION_DAYS == 30


# --------------------------------------------------------------------------- #
# Wiring: every App option maps to the WM_* name settings.py reads
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("option", sorted(ALL_OPTIONS))
def test_run_sh_maps_option_to_the_env_var_settings_reads(option: str) -> None:
    table = _option_table()
    env_name, _default = table[option]
    settings = (REPO_ROOT / "engine" / "wattmosaic_engine" / "config" /
                "settings.py").read_text(encoding="utf-8")
    assert f'"{env_name}"' in settings, f"{env_name} is not read by settings.py"


@pytest.mark.parametrize("option", sorted(ALL_OPTIONS))
def test_engine_honours_option_env_and_reports_it_redacted(option: str) -> None:
    table = _option_table()
    env_name, _default = table[option]
    field = ALL_OPTIONS[option]
    cfg = EngineConfig.from_env(
        {
            "WM_HA_URL": "http://homeassistant:8123",
            "WM_HA_TOKEN": "t",
            env_name: "123",
        },
        dotenv_path="/nonexistent.env",
    )
    assert getattr(cfg, field) == 123
    assert cfg.redacted()[field] == 123
    assert not [p for p in cfg.validate() if field in p]


# --------------------------------------------------------------------------- #
# Validation: out-of-range values are refused on both sides
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("option", sorted(ALL_OPTIONS))
def test_engine_refuses_out_of_range_values(option: str) -> None:
    env_name, _default = _option_table()[option]
    field = ALL_OPTIONS[option]
    low, high = (
        RETENTION_DAYS_DERIVED_RANGE
        if option in DERIVED_OPTIONS
        else EVIDENCE_RETENTION_DAYS_RANGE
    )
    for bad in (low - 1, high + 1):
        cfg = EngineConfig.from_env(
            {
                "WM_HA_URL": "http://homeassistant:8123",
                "WM_HA_TOKEN": "t",
                env_name: str(bad),
            },
            dotenv_path="/nonexistent.env",
        )
        assert any(field in p for p in cfg.validate()), (option, bad)
    accepted = EngineConfig.from_env(
        {
            "WM_HA_URL": "http://homeassistant:8123",
            "WM_HA_TOKEN": "t",
            env_name: str(high),
        },
        dotenv_path="/nonexistent.env",
    )
    assert not [p for p in accepted.validate() if field in p]


# --------------------------------------------------------------------------- #
# End to end: run.sh exports the mapped variables with defaults and with
# options.json overrides (same mechanism the App uses)
# --------------------------------------------------------------------------- #


def _print_config(tmp_path: Path, options: dict[str, object] | None) -> dict[str, str]:
    env = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": str(tmp_path)}
    if options is not None:
        options_file = tmp_path / "options.json"
        options_file.write_text(json.dumps(options), encoding="utf-8")
        env["WM_OPTIONS_FILE"] = str(options_file)
    proc = subprocess.run(
        ["bash", str(RUN_SH), "--print-config"],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    out: dict[str, str] = {}
    for line in proc.stdout.splitlines():
        if "=" not in line:
            continue
        name, _, value = line.partition("=")
        out[name.strip()] = value.strip()
    return out


def test_run_sh_exports_shipped_retention_defaults(tmp_path: Path) -> None:
    printed = _print_config(
        tmp_path,
        {"ha_url": "http://homeassistant:8123", "ha_token": "x"},
    )
    for option, field in ALL_OPTIONS.items():
        env_name, _default = _option_table()[option]
        assert printed[env_name] == str(SHIPPED_DEFAULTS[option]), (option, field)


def test_run_sh_applies_options_json_retention_overrides(tmp_path: Path) -> None:
    overrides = {
        "retention_days_snapshots": 45,
        "retention_days_records": 60,
        "retention_days_ha_events": 45,
        "retention_days_groups": 120,
        "retention_days_residual_series": 14,
        "evidence_retention_days": 180,
        "evidence_raw_retention_days": 10,
    }
    printed = _print_config(
        tmp_path,
        {"ha_url": "http://homeassistant:8123", "ha_token": "x", **overrides},
    )
    for option, expected in overrides.items():
        env_name, _default = _option_table()[option]
        assert printed[env_name] == str(expected), option

"""Engine settings for timestamp-lag handling.

The matching window must not be a hard-coded 5 s overlap or a 64-entry deque:
it is derived from the reader's observed cadence, P3's confirm time, a skew
budget and any declared response delay.  These settings make each term
operator-tunable and validated at startup.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from wattmosaic_engine.config.settings import EngineConfig
from wattmosaic_engine.realtime.step_journal import (
    DEFAULT_SKEW_BUDGET_S,
    DEFAULT_STEP_JOURNAL_MAX_AGE_S,
    DEFAULT_STEP_JOURNAL_MAX_COUNT,
    LagWindowConfig,
)


def _config(env: dict[str, str] | None = None, tmp_path: Path | None = None) -> EngineConfig:
    return EngineConfig.from_env(env or {}, dotenv_path=(tmp_path or Path("/nonexistent")) / "absent.env")


def test_defaults_are_documented_and_cadence_aware() -> None:
    cfg = EngineConfig()
    assert cfg.lag_window_floor_s > 0
    assert cfg.lag_window_cadence_factor > 0
    assert cfg.lag_window_skew_budget_s == pytest.approx(DEFAULT_SKEW_BUDGET_S)
    assert cfg.step_journal_max_age_s == pytest.approx(DEFAULT_STEP_JOURNAL_MAX_AGE_S)
    assert cfg.step_journal_max_count == DEFAULT_STEP_JOURNAL_MAX_COUNT
    assert cfg.lag_matching_enabled is True
    assert cfg.validate() == [] or all("token" in p for p in cfg.validate())


def test_lag_window_config_is_the_effective_config() -> None:
    cfg = EngineConfig(
        lag_window_floor_s=7.5,
        lag_window_cadence_factor=1.5,
        lag_window_skew_budget_s=3.0,
        lag_window_max_s=300.0,
        response_delay_s=45.0,
    )
    lag = cfg.lag_window_config()
    assert isinstance(lag, LagWindowConfig)
    assert lag.floor_s == pytest.approx(7.5)
    assert lag.cadence_factor == pytest.approx(1.5)
    assert lag.skew_budget_s == pytest.approx(3.0)
    assert lag.max_half_window_s == pytest.approx(300.0)
    assert lag.response_delay_s == pytest.approx(45.0)


def test_env_overrides_every_lag_term(tmp_path: Path) -> None:
    cfg = _config(
        {
            "WM_LAG_WINDOW_FLOOR_S": "9",
            "WM_LAG_WINDOW_CADENCE_FACTOR": "2.5",
            "WM_LAG_WINDOW_SKEW_BUDGET_S": "12",
            "WM_LAG_WINDOW_MAX_S": "240",
            "WM_RESPONSE_DELAY_S": "30",
            "WM_STEP_JOURNAL_MAX_AGE_S": "600",
            "WM_STEP_JOURNAL_MAX_COUNT": "128",
            "WM_LAG_MATCHING_ENABLED": "false",
        },
        tmp_path,
    )
    assert cfg.lag_window_floor_s == pytest.approx(9.0)
    assert cfg.lag_window_cadence_factor == pytest.approx(2.5)
    assert cfg.lag_window_skew_budget_s == pytest.approx(12.0)
    assert cfg.lag_window_max_s == pytest.approx(240.0)
    assert cfg.response_delay_s == pytest.approx(30.0)
    assert cfg.step_journal_max_age_s == pytest.approx(600.0)
    assert cfg.step_journal_max_count == 128
    assert cfg.lag_matching_enabled is False
    assert cfg.lag_window_config().response_delay_s == pytest.approx(30.0)


def test_an_explicit_zero_response_delay_survives_parsing(tmp_path: Path) -> None:
    cfg = _config({"WM_RESPONSE_DELAY_S": "0"}, tmp_path)
    assert cfg.response_delay_s == 0.0


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("lag_window_floor_s", -1.0),
        ("lag_window_cadence_factor", -0.5),
        ("lag_window_skew_budget_s", -3.0),
        ("lag_window_max_s", 0.0),
        ("response_delay_s", -2.0),
        ("step_journal_max_age_s", 0.0),
        ("step_journal_max_age_s", -60.0),
        ("step_journal_max_count", 0),
        ("lag_window_floor_s", float("inf")),
        ("lag_window_floor_s", float("nan")),
    ],
)
def test_validate_rejects_nonsense_lag_values(field: str, value: float) -> None:
    cfg = EngineConfig(ha_token="x", **{field: value})
    problems = cfg.validate()
    assert any(field in problem for problem in problems), problems


def test_validate_rejects_a_floor_above_the_maximum() -> None:
    cfg = EngineConfig(ha_token="x", lag_window_floor_s=500.0, lag_window_max_s=100.0)
    problems = cfg.validate()
    assert any("lag_window_floor_s" in problem for problem in problems), problems


def test_redacted_reports_the_lag_settings() -> None:
    redacted = EngineConfig(ha_token="x").redacted()
    for key in (
        "lag_window_floor_s",
        "lag_window_cadence_factor",
        "lag_window_skew_budget_s",
        "lag_window_max_s",
        "response_delay_s",
        "step_journal_max_age_s",
        "step_journal_max_count",
        "lag_matching_enabled",
    ):
        assert key in redacted, key


def test_configuration_docs_name_every_lag_setting() -> None:
    root = Path(__file__).resolve().parents[2]
    text = (root / "docs" / "configuration.md").read_text()
    for key in (
        "WM_LAG_WINDOW_FLOOR_S",
        "WM_LAG_WINDOW_CADENCE_FACTOR",
        "WM_LAG_WINDOW_SKEW_BUDGET_S",
        "WM_LAG_WINDOW_MAX_S",
        "WM_RESPONSE_DELAY_S",
        "WM_STEP_JOURNAL_MAX_AGE_S",
        "WM_STEP_JOURNAL_MAX_COUNT",
        "WM_LAG_MATCHING_ENABLED",
    ):
        assert key in text, key

"""dev.52 item 3: quality channel freshness must follow its reported status.

Live shape: ``refoss_main_panel_ensuite_in_floor_heating`` was reported with
``score=0.78``, ``status="degraded"``, ``fresh=true``, ``value_w=0.0`` and
``issues=["age_high", "phase_unknown"]``.  A degraded/stale channel is not
fresh evidence, so ``fresh`` is derived from the final status:
``fresh is True`` only when the existing channel freshness holds AND the
computed status is ``good``.  The status, score, issues and held ``value_w``
are preserved; a healthy channel (including a genuine 0.0 W reading) stays
fresh.  The same rule holds for the energy domain.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from wattmosaic_engine.contracts import QualityStatus
from wattmosaic_engine.quality import DataQualityEngine
from wattmosaic_engine.quality.engine import ChannelConfig
from wattmosaic_engine.synchronization import SampleAligner

T0 = datetime(2026, 12, 30, 9, 28, 5, tzinfo=UTC)
FLOOR_HEATING = "refoss_main_panel_ensuite_in_floor_heating"
HEALTHY = "healthy_branch"


class _Sample:
    def __init__(
        self,
        ct_id: str,
        value: float,
        *,
        at: datetime,
        unit: str = "W",
        quality: str = "good",
        repeated: bool = False,
        sequence: int = 0,
    ) -> None:
        self.entity_id = f"sensor.{ct_id}"
        self.ct_id = ct_id
        self.value = value
        self.unit = unit
        self.value_w = value if unit in ("W", "kW") else None
        self.state_timestamp = at
        self.received_at = at
        self.repeated = repeated
        self.quality = quality
        self.sequence = sequence

    def effective_power_w(self) -> float:
        if self.value_w is not None:
            return self.value_w
        return self.value * (1000.0 if self.unit == "kW" else 1.0)


def _power_report(at: datetime):
    aligner = SampleAligner(max_age_s=10_000, stale_after_s=120)
    # 41 samples at ~15.8 s cadence ending 110.5 s before `at`: the age is
    # below stale_after_s, but above max(60, 2 * 15.8) -> age_high (-0.20).
    end = at - timedelta(seconds=110.5)
    start = end - timedelta(seconds=15.8 * 40)
    for index in range(41):
        stamp = start + timedelta(seconds=15.8 * index)
        aligner.add(
            _Sample(
                FLOOR_HEATING,
                1074.0 + index * 0.1,
                at=stamp,
                sequence=index,
            )
        )
    # Healthy branch: recent sample above 0.8 and a genuine 0.0 W branch.
    aligner.add(_Sample(HEALTHY, 100.0 + 0.2, at=at - timedelta(seconds=3), sequence=1))
    aligner.add(_Sample("zero_branch", 0.0, at=at - timedelta(seconds=3), sequence=1))
    engine = DataQualityEngine(stale_after_s=120)
    window = aligner.window(at=at, channels=[FLOOR_HEATING, HEALTHY, "zero_branch"], max_age_s=120)
    health = aligner.channel_health(now=at)
    configs = {
        FLOOR_HEATING: ChannelConfig(
            entity_id=f"sensor.{FLOOR_HEATING}",
            phase="unknown",
            polarity="normal",
            role="branch",
        ),
        HEALTHY: ChannelConfig(
            entity_id=f"sensor.{HEALTHY}",
            phase="l1",
            polarity="normal",
            role="branch",
        ),
        "zero_branch": ChannelConfig(
            entity_id="sensor.zero_branch",
            phase="l1",
            polarity="normal",
            role="branch",
        ),
    }
    return engine.evaluate(window, health, channels=configs)


def _energy_report(at: datetime):
    aligner = SampleAligner(max_age_s=10_000, stale_after_s=120)
    aligner.add(_Sample("meter_reset", 100.0, at=T0 - timedelta(seconds=30), unit="kWh", sequence=1))
    aligner.add(_Sample("meter_reset", 101.0, at=T0 - timedelta(seconds=15), unit="kWh", sequence=2))
    # Counter reset: -0.30 -> score 0.70 -> degraded (status, not quality).
    aligner.add(_Sample("meter_reset", 0.5, at=T0, unit="kWh", sequence=3))
    aligner.add(_Sample("meter_good", 10.0, at=T0, unit="kWh", sequence=1))
    engine = DataQualityEngine(stale_after_s=120)
    energy_window = aligner.energy_window(at=at, max_age_s=120)
    energy_health = aligner.energy_health(now=at)
    return engine.evaluate(
        aligner.window(at=at, channels=[], max_age_s=120),
        aligner.channel_health(now=at),
        energy_window=energy_window,
        energy_health=energy_health,
    )


def test_degraded_floor_heating_channel_is_not_fresh() -> None:
    report = _power_report(T0 + timedelta(seconds=700))
    entry = report.channels[FLOOR_HEATING]
    assert entry["score"] == pytest.approx(0.78)
    assert entry["status"] == QualityStatus.DEGRADED.value
    assert entry["fresh"] is False
    # The held reading and its defect details are preserved, not hidden.
    assert entry["value_w"] is not None
    assert entry["value_w"] > 0.0
    assert any("age_high" in issue for issue in entry["issues"])
    assert any("phase_unknown" in issue for issue in entry["issues"])


def test_healthy_channels_stay_fresh_including_a_real_zero_reading() -> None:
    report = _power_report(T0 + timedelta(seconds=700))
    healthy = report.channels[HEALTHY]
    assert healthy["status"] == QualityStatus.GOOD.value
    assert healthy["fresh"] is True
    zero = report.channels["zero_branch"]
    assert zero["value_w"] == pytest.approx(0.0)
    assert zero["status"] == QualityStatus.GOOD.value
    assert zero["fresh"] is True


def test_degraded_energy_channel_is_not_fresh() -> None:
    report = _energy_report(T0 + timedelta(seconds=30))
    reset = report.channels["meter_reset"]
    assert reset["score"] == pytest.approx(0.70)
    assert reset["status"] == QualityStatus.DEGRADED.value
    assert reset["fresh"] is False
    assert reset["value_kwh"] == pytest.approx(0.5)
    good = report.channels["meter_good"]
    assert good["status"] == QualityStatus.GOOD.value
    assert good["fresh"] is True

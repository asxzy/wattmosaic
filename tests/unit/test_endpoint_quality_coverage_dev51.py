"""dev.51: every enabled endpoint with no current sample is reported honestly.

An enabled measurement endpoint that never produced a current sample was
silently absent from the quality report, the snapshot ``stale_sources`` and the
diagnostics coverage counts.  These failing-first pins cover the dev.51 cases:

(a) fresh sample -> no issue
(b) reading present but missed the window -> ``missing_sample``
(c) HA state ``unavailable`` -> ``sensor_unavailable`` + stale source
(d) HA state ``unknown`` -> ``sensor_unknown`` + stale source
(e) absent from HA states/registry -> ``sensor_missing`` + stale source + channel
(f) disabled endpoint is never listed
(g) ``overall_score`` drops when an enabled endpoint is unread
(h) ``/quality`` additive endpoint counts
(i) ``/diagnostics`` endpoint coverage counts/list
(j) no duplicate stale entries; recovery drops the stale entry
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from wattmosaic_engine.config.settings import EngineConfig
from wattmosaic_engine.contracts import (
    EndpointConfigRevision,
    MeasurementEndpoint,
    MeasurementType,
    QualityFlag,
    ReaderMeasurement,
)
from wattmosaic_engine.core.runtime import stale_sources_from_quality
from wattmosaic_engine.ingestion.ha_source import HASource
from wattmosaic_engine.main import EngineCore
from wattmosaic_engine.storage.database import Database

T0 = datetime(2026, 12, 30, 12, 0, 0, tzinfo=UTC)


class _Ha:
    """Duck-typed HA source exposing per-entity state kinds."""

    def __init__(self, kinds: dict[str, str]) -> None:
        self.kinds = kinds
        self.connected = True

    @property
    def unavailable_entities(self) -> frozenset[str]:
        return frozenset(e for e, k in self.kinds.items() if k == "unavailable")

    @property
    def unknown_entities(self) -> frozenset[str]:
        return frozenset(e for e, k in self.kinds.items() if k == "unknown")

    def entity_state_kind(self, entity_id: str) -> str | None:
        return self.kinds.get(entity_id, "missing")


def _reading(reader_id: str, value_w: float, at: datetime) -> ReaderMeasurement:
    return ReaderMeasurement(
        reader_id=reader_id,
        observed_at=at,
        received_at=at,
        active_power_w=value_w,
        phase="l1",
        measurement_type=MeasurementType.INSTANTANEOUS,
        measurement_basis="monitor_reported",
        calibration_version="test",
        quality_flags=[QualityFlag.PRIMED],
        sequence=1,
    )


def _seed(db: Database, endpoints: dict[str, tuple[str | None, bool]]) -> None:
    for endpoint_id, (entity_id, enabled) in endpoints.items():
        db.repos.entities.upsert_endpoint(
            MeasurementEndpoint(
                endpoint_id=endpoint_id,
                kind="ct",
                entity_id=entity_id,
                display_name=endpoint_id.replace("_", " ").title(),
                scope="circuit",
                scope_status="confirmed",
                enabled=enabled,
                created_at=T0 - timedelta(days=2),
            ).model_dump(mode="json")
        )
        db.repos.entities.append_endpoint_revision(
            EndpointConfigRevision(
                endpoint_id=endpoint_id,
                revision=1,
                valid_from=T0 - timedelta(days=2),
                phase="l1",
                polarity="normal",
                multiplier=1.0,
                calibration_version="test",
                measurement_type="instantaneous",
                declared_by="discovery",
            )
        )


def _core(
    tmp_path: Path, kinds: dict[str, str]
) -> tuple[EngineCore, Database, _Ha]:
    path = tmp_path / "dev51.db"
    db = Database(path)
    config = EngineConfig(database_path=str(path), ha_token="x", learning_enabled=False)
    core = EngineCore(config, db, clock=lambda: T0)
    core._wire_v3_services()  # noqa: SLF001
    ha = _Ha(kinds)
    core.hasource = ha  # type: ignore[assignment]
    return core, db, ha


def _all_five(tmp_path: Path) -> tuple[EngineCore, Database, _Ha]:
    core, db, ha = _core(
        tmp_path,
        {
            "sensor.fresh": "present",
            "sensor.missed": "present",
            "sensor.unavail": "unavailable",
            "sensor.unknown": "unknown",
        },
    )
    _seed(
        db,
        {
            "fresh": ("sensor.fresh", True),
            "missed": ("sensor.missed", True),
            "unavail": ("sensor.unavail", True),
            "unknown": ("sensor.unknown", True),
            "absent": ("sensor.absent", True),
            "off": ("sensor.off", True),
        },
    )
    # Disable the last endpoint after seeding.
    db.repos.entities.upsert_endpoint(
        {**db.repos.entities.get_endpoint("off"), "enabled": 0}
    )
    core.reader_state.add(_reading("fresh", 42.0, T0))
    core.reader_state.add(_reading("missed", 42.0, T0 - timedelta(seconds=700)))
    return core, db, ha


# --------------------------------------------------------------------------- #
# (a)–(f) per-endpoint classification
# --------------------------------------------------------------------------- #


def test_fresh_reading_has_no_issue(tmp_path: Path) -> None:
    core, db, _ = _all_five(tmp_path)
    try:
        report = core._evaluate_quality()  # noqa: SLF001
        fresh = report.channels["fresh"]
        assert fresh["status"] == "good"
        assert fresh["issues"] == []
        assert "fresh" not in report.issues[0] if report.issues else True
    finally:
        db.close()


def test_reading_present_but_missed_window_is_missing_sample(tmp_path: Path) -> None:
    core, db, _ = _all_five(tmp_path)
    try:
        report = core._evaluate_quality()  # noqa: SLF001
        missed = report.channels["missed"]
        assert missed["status"] == "missing"
        assert any("missing_sample" in i for i in missed["issues"])
        assert not any("missed: sensor_missing" in i for i in report.issues)
    finally:
        db.close()


def test_unavailable_endpoint_reported_sensor_unavailable_and_stale_source(tmp_path: Path) -> None:
    core, db, _ = _all_five(tmp_path)
    try:
        report = core._evaluate_quality()  # noqa: SLF001
        entry = report.channels["unavail"]
        assert entry["status"] == "missing"
        assert entry["score"] == 0.0
        assert any("sensor_unavailable" in i for i in entry["issues"])
        stale = stale_sources_from_quality(report)
        assert any(s.startswith("unavail: sensor_unavailable") for s in stale), stale
    finally:
        db.close()


def test_unknown_endpoint_reported_sensor_unknown(tmp_path: Path) -> None:
    core, db, _ = _all_five(tmp_path)
    try:
        report = core._evaluate_quality()  # noqa: SLF001
        entry = report.channels["unknown"]
        assert entry["status"] == "missing"
        assert any("sensor_unknown" in i for i in entry["issues"])
        assert any(
            s.startswith("unknown: sensor_unknown")
            for s in stale_sources_from_quality(report)
        )
    finally:
        db.close()


def test_absent_endpoint_reported_sensor_missing(tmp_path: Path) -> None:
    core, db, _ = _all_five(tmp_path)
    try:
        report = core._evaluate_quality()  # noqa: SLF001
        entry = report.channels["absent"]
        assert entry["status"] == "missing"
        assert entry["value_w"] is None
        assert "absent: sensor_missing (entity absent in Home Assistant)" in entry["issues"]
        assert "absent: sensor_missing (entity absent in Home Assistant)" in report.issues
        stale = stale_sources_from_quality(report)
        assert "absent: sensor_missing (entity absent in Home Assistant)" in stale
    finally:
        db.close()


def test_disabled_endpoint_is_never_listed(tmp_path: Path) -> None:
    core, db, _ = _all_five(tmp_path)
    try:
        report = core._evaluate_quality()  # noqa: SLF001
        assert "off" not in report.channels
        assert not any(s.startswith("off:") for s in stale_sources_from_quality(report))
        diag = core.diagnostics()
        assert "off" not in {m["endpoint_id"] for m in diag["endpoints"]["missing"]}
        assert diag["endpoints"]["enabled"] == 5
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# (g)–(j) score, payloads, duplicates/recovery
# --------------------------------------------------------------------------- #


def test_overall_score_drops_when_enabled_endpoint_is_unread(tmp_path: Path) -> None:
    core, db, ha = _core(tmp_path, {"sensor.only": "present", "sensor.extra": "present"})
    try:
        _seed(db, {"only": ("sensor.only", True)})
        core.reader_state.add(_reading("only", 42.0, T0))
        with_reading = core._evaluate_quality()  # noqa: SLF001
        # Add an enabled endpoint that never produced a reading.
        _seed(db, {"extra": ("sensor.extra", True)})
        core.db.repos.entities.update_endpoint_entity_id("extra", "sensor.other")
        # Entity "extra" is absent: simulate a fresh absent endpoint instead.
        ha.kinds["sensor.other"] = "missing"
        with_unread = core._evaluate_quality()  # noqa: SLF001
        assert with_unread.overall_score < with_reading.overall_score
        assert with_unread.channels["extra"]["status"] == "missing"
    finally:
        db.close()


def test_quality_payload_adds_endpoint_counts(tmp_path: Path) -> None:
    core, db, _ = _all_five(tmp_path)
    try:
        core._evaluate_quality()  # noqa: SLF001
        payload = core.quality()
        assert isinstance(payload, dict)
        assert payload["endpoints_enabled"] == 5
        assert payload["endpoints_with_sample"] == 1  # only ``fresh`` is current
        assert payload["channels"]["absent"]["status"] == "missing"
        # The model API stays a contract model.
        assert core.quality_report().overall_score == payload["overall_score"]
    finally:
        db.close()


def test_diagnostics_endpoint_coverage_counts_and_missing_list(tmp_path: Path) -> None:
    core, db, _ = _all_five(tmp_path)
    try:
        core._evaluate_quality()  # noqa: SLF001
        diag = core.diagnostics()
        coverage = diag["endpoints"]
        assert coverage["enabled"] == 5
        assert coverage["with_current_reading"] == 1
        assert coverage["stale_or_missing"] == 4
        by_id = {m["endpoint_id"]: m for m in coverage["missing"]}
        assert by_id["absent"]["display_name"] == "Absent"
        assert by_id["absent"]["reason"] == "sensor_missing"
        assert by_id["unavail"]["reason"] == "sensor_unavailable"
        assert by_id["unknown"]["reason"] == "sensor_unknown"
        assert by_id["missed"]["reason"] == "missing_sample"
        assert "fresh" not in by_id
        assert "off" not in by_id
    finally:
        db.close()


def test_no_duplicate_stale_entries_and_recovery_drops_stale(tmp_path: Path) -> None:
    core, db, _ = _all_five(tmp_path)
    try:
        report = core._evaluate_quality()  # noqa: SLF001
        stale = stale_sources_from_quality(report)
        assert len(stale) == len(set(stale))
        assert sum(1 for s in stale if s.startswith("absent:")) == 1

        # Recovery: the absent entity now reports a fresh reading.
        core.reader_state.add(_reading("absent", 15.0, T0))
        recovered = core._evaluate_quality()  # noqa: SLF001
        stale_after = stale_sources_from_quality(recovered)
        assert not any(s.startswith("absent:") for s in stale_after)
        assert recovered.channels["absent"]["status"] == "good"
        diag = core.diagnostics()
        assert "absent" not in {m["endpoint_id"] for m in diag["endpoints"]["missing"]}
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# HASource state classification
# --------------------------------------------------------------------------- #


def _state(entity_id: str, state: str) -> dict[str, Any]:
    return {
        "entity_id": entity_id,
        "state": state,
        "last_updated": T0.isoformat(),
        "last_changed": T0.isoformat(),
        "attributes": {"unit_of_measurement": "W", "device_class": "power"},
    }


def test_ha_source_classifies_present_unavailable_unknown_and_removed() -> None:
    source = HASource("http://ha.local:8123", "token", clock=lambda: T0)

    async def scenario() -> None:
        assert source.entity_state_kind("sensor.a") is None  # not primed yet
        await source._handle_state(_state("sensor.a", "12.5"))
        await source._handle_state(_state("sensor.b", "unavailable"))
        await source._handle_state(_state("sensor.c", "unknown"))
        assert source.entity_state_kind("sensor.a") == "present"
        assert source.entity_state_kind("sensor.b") == "unavailable"
        assert source.entity_state_kind("sensor.c") == "unknown"
        assert "sensor.b" in source.unavailable_entities
        assert "sensor.c" in source.unknown_entities
        # A state_changed removal (new_state None) makes the entity absent.
        await source._handle_event_data(
            {"entity_id": "sensor.a", "new_state": None, "old_state": _state("sensor.a", "12.5")},
            T0.isoformat(),
        )
        assert source.entity_state_kind("sensor.a") == "missing"
        # Recovery clears the unavailable/unknown classification.
        await source._handle_state(_state("sensor.b", "7.0"))
        assert source.entity_state_kind("sensor.b") == "present"
        assert "sensor.b" not in source.unavailable_entities

    asyncio.run(scenario())

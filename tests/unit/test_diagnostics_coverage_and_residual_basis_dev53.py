"""dev.53 (D): E6 diagnostics endpoint coverage vs /quality + E7 residual basis.

E6 (chloe F5, dev F3): ``/diagnostics`` ``endpoints.with_current_reading`` counted
a stale-quality channel (a held ``value_w`` with status ``stale``, ``fresh:
false``) as a current reading, because ``_endpoint_coverage`` only excluded
``missing``.  ``stale_or_missing`` was ``enabled - with_current_reading`` and so
excluded the stale channel too.  The counts must agree with the quality
channel statuses: ``with_current_reading`` is good/fresh endpoints only, and
stale and missing are exposed separately (additive ``stale``, ``missing_count``
and ``stale_or_missing`` = stale + missing; ``missing`` stays the list).

E7 (amara F4): ``GET /residuals`` returned raw per-reader residual points whose
``residual_w`` is ``Y_r - Σ_c β·Y_c - Σ_i H_ri·P̂_i`` (the signed residual, not
the reader's measured power) with no ``basis`` describing what the value is.
The Overview read the point as the reader's power and compared it with the
snapshot's ``reader_measurements`` (1126.52 W vs 1117.257 W for main L2 — the
9.263 W difference is the child reader lights_ct2, correctly subtracted).  Each
component gains additive ``basis_kind`` = ``"signed_residual"`` and
``definition`` so the API labels the value honestly; the arithmetic is not
changed.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from wattmosaic_engine.config.settings import EngineConfig
from wattmosaic_engine.contracts import (
    EndpointConfigRevision,
    MeasurementBasis,
    MeasurementEndpoint,
    MeasurementType,
    QualityFlag,
    ReaderMeasurement,
)
from wattmosaic_engine.main import EngineCore
from wattmosaic_engine.storage.database import Database

T0 = datetime(2026, 12, 30, 12, 0, 0, tzinfo=UTC)


class _Ha:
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


def _core(tmp_path: Path) -> tuple[EngineCore, Database]:
    path = tmp_path / "dev53.db"
    db = Database(path)
    config = EngineConfig(database_path=str(path), ha_token="x", learning_enabled=False)
    core = EngineCore(config, db, clock=lambda: T0)
    core._wire_v3_services()  # noqa: SLF001
    core.hasource = _Ha(  # type: ignore[assignment]
        {
            "sensor.good": "present",
            "sensor.stale": "present",
            "sensor.missing": "present",
        }
    )
    _seed(
        db,
        {
            "good": ("sensor.good", True),
            "stale": ("sensor.stale", True),
            "missing": ("sensor.missing", True),
        },
    )
    core.reader_state.add(_reading("good", 42.0, T0))
    # A stale channel: held value is still published for audit (dev.52:
    # fresh false, status stale), age > stale_after_s (120 s) but
    # <= missing_after_s (600 s).
    core.reader_state.add(_reading("stale", 0.0, T0 - timedelta(seconds=385)))
    return core, db


# --------------------------------------------------------------------------- #
# E6: coverage counts agree with /quality channel statuses
# --------------------------------------------------------------------------- #


def test_coverage_counts_good_stale_missing_separately(tmp_path: Path) -> None:
    core, db = _core(tmp_path)
    try:
        report = core._evaluate_quality()  # noqa: SLF001
        assert report.channels["good"]["status"] == "good"
        assert report.channels["good"]["fresh"] is True
        assert report.channels["stale"]["status"] == "stale"
        assert report.channels["stale"]["fresh"] is False
        assert report.channels["missing"]["status"] == "missing"

        diag = core.diagnostics()
        coverage = diag["endpoints"]
        # One good endpoint is current; the stale channel is NOT hidden inside
        # with_current_reading.
        assert coverage["enabled"] == 3
        assert coverage["with_current_reading"] == 1
        assert coverage["stale"] == 1
        assert coverage["missing_count"] == 1
        assert coverage["stale_or_missing"] == 2
        # The missing list keeps its dev.51 entries for missing endpoints only.
        by_id = {m["endpoint_id"]: m for m in coverage["missing"]}
        assert set(by_id) == {"missing"}
        assert by_id["missing"]["reason"] == "missing_sample"
        assert "stale" not in by_id
        assert "good" not in by_id
    finally:
        db.close()


def test_quality_payload_counts_exclude_stale_from_with_sample(tmp_path: Path) -> None:
    core, db = _core(tmp_path)
    try:
        core._evaluate_quality()  # noqa: SLF001
        payload = core.quality()
        # Additive /quality counts agree with the diagnostics coverage block.
        assert payload["endpoints_enabled"] == 3
        assert payload["endpoints_with_sample"] == 1
        assert payload["endpoints_stale"] == 1
        assert payload["endpoints_missing"] == 1
    finally:
        db.close()


def test_coverage_zero_counts_when_all_good(tmp_path: Path) -> None:
    path = tmp_path / "allgood.db"
    db = Database(path)
    core = EngineCore(
        EngineConfig(database_path=str(path), ha_token="x", learning_enabled=False),
        db,
        clock=lambda: T0,
    )
    try:
        core._wire_v3_services()  # noqa: SLF001
        core.hasource = _Ha({"sensor.a": "present"})  # type: ignore[assignment]
        _seed(db, {"a": ("sensor.a", True)})
        core.reader_state.add(_reading("a", 12.0, T0))
        core._evaluate_quality()  # noqa: SLF001
        coverage = core.diagnostics()["endpoints"]
        assert coverage["with_current_reading"] == 1
        assert coverage["stale"] == 0
        assert coverage["missing_count"] == 0
        assert coverage["stale_or_missing"] == 0
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# E7: residual component basis is labelled honestly, arithmetic unchanged
# --------------------------------------------------------------------------- #


def test_residual_components_carry_signed_residual_basis(tmp_path: Path) -> None:
    path = tmp_path / "resid.db"
    db = Database(path)
    core = EngineCore(
        EngineConfig(database_path=str(path), ha_token="x", learning_enabled=False),
        db,
        clock=lambda: T0,
    )
    try:
        pt = T0 - timedelta(seconds=5)
        from wattmosaic_engine.contracts import ReaderResidualPoint

        point = ReaderResidualPoint(
            reader_id="refoss_main_panel_l2",
            at=pt,
            residual_w=1117.257,
            baseline_w=1117.257,
            dynamic_w=0.0,
            noise_sigma_w=1.0,
            topology_version_id="topo-1",
            basis=MeasurementBasis.UNKNOWN,
        )
        assert db.repos.residual.put_points([point]) == 1
        payload = core.residual_components(hours=24.0, limit=10)
        assert payload["count"] == 1
        comp = payload["components"][0]
        # Signed residual is not the reader's measured power: the basis names
        # what the value is, so a reader can be compared with the snapshot
        # reading honestly (1126.52 - child 9.263 = 1117.257 for main L2).
        assert comp["residual_w"] == 1117.257
        assert comp["basis_kind"] == "signed_residual"
        assert "measured" in comp["definition"].lower()
        assert "residual" in comp["definition"].lower()
        assert payload["basis_kind"] == "signed_residual"
        # The window semantics are stated too.
        assert payload["window_hours"] == 24.0
        assert payload["aggregation"] == "newest_rows_in_window"
    finally:
        db.close()


def test_residual_components_empty_payload_keeps_basis(tmp_path: Path) -> None:
    path = tmp_path / "resid_empty.db"
    db = Database(path)
    core = EngineCore(
        EngineConfig(database_path=str(path), ha_token="x", learning_enabled=False),
        db,
        clock=lambda: T0,
    )
    try:
        payload = core.residual_components(hours=24.0, limit=10)
        assert payload["count"] == 0
        assert payload["components"] == []
        assert payload["basis_kind"] == "signed_residual"
        assert payload["aggregation"] == "newest_rows_in_window"
    finally:
        db.close()

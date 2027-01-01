"""Contract 4.2.0: additive ``DeviceEstimate.display_name`` and read-time enrichment.

The engine serves the human device label beside each v3 estimate (single
source: ``physical_devices.name``).  It is presentation metadata: never
persisted in the snapshot, never part of a content fingerprint, optional for
older peers.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from wattmosaic_engine.contracts import (
    Bounds,
    ConfidenceVectorV3,
    DataQualityReport,
    DeviceEstimate,
    EstimateStatus,
    EvidenceRef,
    IdentifiabilityStatus,
    InferenceMethod,
    InferenceSnapshot,
    ReconciliationV3,
    VersionTriple,
)
from wattmosaic_engine.core.snapshot import SnapshotMixin

T0 = datetime(2026, 12, 22, tzinfo=UTC)
VT = VersionTriple(
    topology_version_id="topo-1", mapping_version_id="map-1", model_set_id="mset-1"
)


def _estimate(subject_id: str = "pd_from_ha_2b1a", **extra: Any) -> DeviceEstimate:
    fields: dict[str, Any] = {
        "subject_kind": "device",
        "subject_id": subject_id,
        "point_w": 60.0,
        "bounds": Bounds(lower_w=0.0, upper_w=100.0, basis="non_negativity"),
        "status": EstimateStatus.ESTIMATED,
        "identifiability": IdentifiabilityStatus.IDENTIFIABLE,
        "method": InferenceMethod.JOINT_DELTA,
        "confidence": ConfidenceVectorV3(measurement_quality=0.8),
        "source_reader_ids": ["ct_a"],
        "evidence_refs": [EvidenceRef(kind="observation", id="ct_a")],
        "versions": VT,
        "updated_at": T0,
    }
    fields.update(extra)
    return DeviceEstimate(**fields)


def _snapshot(estimates: list[DeviceEstimate]) -> InferenceSnapshot:
    return InferenceSnapshot(
        snapshot_id="snap-1",
        observed_at=T0,
        computed_at=T0,
        versions=VT,
        reader_measurements=[],
        device_estimates=estimates,
        group_estimates=[],
        residual_estimates=[],
        reconciliation=ReconciliationV3(main_w=100.0),
        system_quality=DataQualityReport(timestamp=T0, overall_score=0.9, channels={}, issues=[]),
        stale_sources=[],
        unresolved_events=[],
    )


class _Entities:
    def __init__(self, rows: list[dict[str, Any]] | Exception) -> None:
        self._rows = rows

    def devices(self) -> list[dict[str, Any]]:
        if isinstance(self._rows, Exception):
            raise self._rows
        return self._rows


class _Core(SnapshotMixin):
    """Minimal SnapshotMixin host with a stub DB and a fixed snapshot."""

    def __init__(self, snapshot: InferenceSnapshot | None, rows: Any) -> None:
        self._snapshot = snapshot
        self.db = (
            None
            if rows is None
            else type("_Db", (), {"repos": type("_Repos", (), {"entities": _Entities(rows)})()})()
        )

    def _v3_snapshot(self) -> InferenceSnapshot | None:
        return self._snapshot


def test_display_name_defaults_to_none() -> None:
    estimate = _estimate()
    assert estimate.display_name is None


def test_display_name_accepts_a_string() -> None:
    estimate = _estimate(display_name="Master Ensuite Bathroom Toilet Pot Lights")
    assert estimate.display_name == "Master Ensuite Bathroom Toilet Pot Lights"


def test_display_name_does_not_break_the_identifiability_validator() -> None:
    with pytest.raises(ValueError):
        _estimate(
            point_w=None,
            status=EstimateStatus.ESTIMATED,
            identifiability=IdentifiabilityStatus.NON_IDENTIFIABLE,
            display_name="X",
        )


def test_devices_v3_enriches_display_name_from_physical_devices() -> None:
    stored = _estimate()
    snap = _snapshot([stored])
    core = _Core(
        snap,
        [{"device_id": "pd_from_ha_2b1a", "name": "  Toilet Pot Lights  "}],
    )
    devices = core.devices_v3()
    assert devices[0].display_name == "Toilet Pot Lights"
    # The stored snapshot object itself is untouched (content digests
    # unchanged) and still serves its raw unnamed row.
    assert stored.display_name is None
    assert core._v3_snapshot() is snap  # noqa: SLF001
    assert core._v3_snapshot().device_estimates[0].display_name is None  # noqa: SLF001
    # Dev.66 E3: the /snapshot read view (snapshot_v3) now enriches the same
    # device label as /devices without mutating the stored snapshot.
    view = core.snapshot_v3()
    assert view is not snap
    assert view.device_estimates[0].display_name == "Toilet Pot Lights"
    assert stored.display_name is None


def test_device_v3_returns_the_enriched_copy() -> None:
    core = _Core(
        _snapshot([_estimate(subject_id="pd_a")]),
        [{"device_id": "pd_a", "name": "Living Room Lamp"}],
    )
    assert core.device_v3("pd_a").display_name == "Living Room Lamp"


def test_blank_missing_and_retired_names_are_not_used() -> None:
    core = _Core(
        _snapshot([_estimate(subject_id="pd_a"), _estimate(subject_id="pd_b")]),
        [
            {"device_id": "pd_a", "name": "   "},
            {"device_id": "pd_b", "name": None},
            {"device_id": "nonexistent", "name": "Other"},
        ],
    )
    assert [d.display_name for d in core.devices_v3()] == [None, None]


def test_enrichment_degrades_when_storage_fails_or_is_absent() -> None:
    stored = _estimate()
    failing = _Core(_snapshot([stored]), RuntimeError("db gone"))
    assert failing.devices_v3()[0].display_name is None
    no_db = _Core(_snapshot([stored]), None)
    assert no_db.devices_v3()[0].display_name is None
    assert no_db.device_v3(stored.subject_id).subject_id == stored.subject_id


def test_current_physical_device_name_wins_over_stored_copy() -> None:
    core = _Core(
        _snapshot([_estimate(display_name="Old Label")]),
        [{"device_id": "pd_from_ha_2b1a", "name": "Renamed Load"}],
    )
    assert core.devices_v3()[0].display_name == "Renamed Load"


def test_no_snapshot_means_no_devices() -> None:
    core = _Core(None, [{"device_id": "pd_a", "name": "A"}])
    assert core.devices_v3() == []

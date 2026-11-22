"""Confirming a smart plug's scope maps its subject on the plug (DEC-05).

Regression: on a live install, confirming a discovered smart plug as
``single_subject`` changed only the endpoint row.  MEASURED also requires the
subject to be *mapped* on that endpoint (``RuntimeMixin._single_subject_of``),
and nothing created that mapping edge, so a confirmed plug never published a
device estimate.  Confirm must now append a user-declared DIRECT edge in a
promoted mapping version the live runtime sees; reject must drop it again.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from wattmosaic_engine.config.settings import EngineConfig
from wattmosaic_engine.contracts import (
    EdgeLifecycleV3,
    EndpointKind,
    EndpointScope,
    MeasurementEndpoint,
    Observability,
    ScopeStatus,
)
from wattmosaic_engine.devices.service import DeviceService
from wattmosaic_engine.main import EngineCore
from wattmosaic_engine.storage.database import Database

T0 = datetime(2026, 1, 1, tzinfo=UTC)
PLUG = "plug_washer"
SUBJECT = "pd_washer"


def _clock() -> datetime:
    return T0


@pytest.fixture
def engine(tmp_path: Path) -> Any:
    db = Database(tmp_path / "scope.db")
    DeviceService(db).upsert_endpoint(
        MeasurementEndpoint(
            endpoint_id=PLUG,
            kind=EndpointKind.SMART_PLUG,
            entity_id="sensor.washer_power",
            display_name="Washer plug",
            scope=EndpointScope.SINGLE_SUBJECT,
            scope_status=ScopeStatus.CANDIDATE,
            scope_subject_id=SUBJECT,
            enabled=False,
            created_at=T0,
        )
    )
    config = EngineConfig(database_path=str(tmp_path / "scope.db"), ha_token="not-used")
    core = EngineCore(config, db, clock=_clock)
    core._wire_v3_services()  # as on start: the live VersionService exists
    try:
        yield core
    finally:
        db.close()


def _plug_edges(core: Any) -> list[Any]:
    versions = core.version_service
    view = versions.mapping_view(versions.mapping_version_id())
    return [e for e in view.edges() if e.endpoint_id == PLUG]


def test_confirm_maps_subject_on_plug_so_runtime_treats_it_as_single_subject(engine):
    assert engine.version_service is not None
    assert _plug_edges(engine) == []

    engine.set_endpoint_scope(PLUG, "confirm")

    edges = _plug_edges(engine)
    assert len(edges) == 1
    edge = edges[0]
    assert (edge.subject_kind, edge.subject_id) == ("device", SUBJECT)
    assert edge.observability == Observability.DIRECT
    assert edge.lifecycle == EdgeLifecycleV3.CONFIRMED
    assert edge.declared_by == "user"
    # The runtime's own MEASURED gate (declared scope + subject mapped on the
    # reader) now accepts the plug.
    map_view = engine.version_service.mapping_view(engine.version_service.mapping_version_id())
    assert engine._single_subject_of(PLUG, map_view, set()) == (("device", SUBJECT),)


def test_confirm_is_idempotent(engine):
    engine.set_endpoint_scope(PLUG, "confirm")
    version = engine.version_service.mapping_version_id()
    engine.set_endpoint_scope(PLUG, "confirm")
    assert engine.version_service.mapping_version_id() == version
    assert len(_plug_edges(engine)) == 1


def test_reject_drops_the_declared_edge(engine):
    engine.set_endpoint_scope(PLUG, "confirm")
    engine.set_endpoint_scope(PLUG, "reject")
    assert _plug_edges(engine) == []


def test_confirm_before_runtime_wiring_persists_the_edge(tmp_path: Path):
    """A confirm on a core whose runtime is not wired yet still maps the plug."""
    db = Database(tmp_path / "early.db")
    DeviceService(db).upsert_endpoint(
        MeasurementEndpoint(
            endpoint_id=PLUG,
            kind=EndpointKind.SMART_PLUG,
            entity_id="sensor.washer_power",
            display_name="Washer plug",
            scope=EndpointScope.SINGLE_SUBJECT,
            scope_status=ScopeStatus.CANDIDATE,
            scope_subject_id=SUBJECT,
            enabled=False,
            created_at=T0,
        )
    )
    config = EngineConfig(database_path=str(tmp_path / "early.db"), ha_token="not-used")
    core = EngineCore(config, db, clock=_clock)
    try:
        assert core.version_service is None
        core.set_endpoint_scope(PLUG, "confirm")
        assert core.version_service is None  # wiring is not pre-empted
        core._wire_v3_services()
        assert [(e.subject_id, e.endpoint_id) for e in _plug_edges(core)] == [(SUBJECT, PLUG)]
    finally:
        db.close()

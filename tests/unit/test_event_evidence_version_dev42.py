"""dev.42 (item 239): event evidence carries the active topology version.

Live dev.42 payload had every ``event_evidence`` row stamped
``topology_version_id="topo-0"`` while the group's triple said ``topo-1876``:
the runtime built ``WindowCollector(..., topology_version_id="topo-0")`` and
``on_detected`` was called without the active version.  New evidence rows now
carry the active topology version at detection; the pure collector default
stays ``"topo-0"`` for callers without a version service.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from pathlib import Path

from wattmosaic_engine.config.settings import EngineConfig
from wattmosaic_engine.contracts import (
    EdgeEvidence,
    RelationType,
    TopologyEdgeState,
    TopologyEdgeV3,
)
from wattmosaic_engine.main import EngineCore
from wattmosaic_engine.realtime.windows import WindowCollector
from wattmosaic_engine.storage.database import Database

from tests.unit.test_runtime_step_wiring import READER, T0, _core, _reading, _step


def _endpoint(db: Database, endpoint_id: str) -> None:
    from wattmosaic_engine.contracts import MeasurementEndpoint

    db.repos.entities.upsert_endpoint(
        MeasurementEndpoint(
            endpoint_id=endpoint_id,
            kind="ct",
            entity_id=f"sensor.{endpoint_id}_power",
            display_name=endpoint_id,
            scope="circuit",
            scope_status="confirmed",
            enabled=True,
            created_at=T0,
        ).model_dump(mode="json")
    )


def test_detected_step_evidence_carries_active_topology_version(tmp_path: Path) -> None:
    core = _core(tmp_path, [T0])
    try:
        _endpoint(core.db, READER)
        _endpoint(core.db, "panel_main")
        versions = core.version_service
        vid = versions.propose_topology(
            [
                TopologyEdgeV3(
                    edge_id=f"panel_main->{READER}",
                    relation=RelationType.CONTAINS,
                    source_endpoint_id="panel_main",
                    target_endpoint_id=READER,
                    lifecycle=TopologyEdgeState.STRUCTURAL,
                    declared_by="user",
                    evidence=EdgeEvidence(),
                    valid_from=T0,
                    pinned=False,
                )
            ],
            None,
        )
        versions.promote_topology(vid, "seed")
        active = versions.current().topology_version_id
        assert active != "topo-0"

        at = T0 + timedelta(seconds=100)
        core.reader_state.add(_reading(READER, at, 540.0, 5))
        event = _step(at, event_id="mev-version")
        core._on_reading_event(event)  # noqa: SLF001

        evidence = core.window_collector.on_sample(READER, at + timedelta(seconds=1), 540.0)
        assert evidence is not None
        assert evidence.topology_version_id == active
        stored = core.db.repos.evidence.evidence(evidence.evidence_id)
        assert stored is not None
        assert stored.topology_version_id == active
    finally:
        core.db.close()


def test_step_without_version_service_keeps_collector_default(tmp_path: Path) -> None:
    path = tmp_path / "noversion.db"
    db = Database(path)
    now = [T0]
    core = EngineCore(
        EngineConfig(database_path=str(path), ha_token="x"), db, clock=lambda: now[0]
    )
    try:
        assert core.version_service is None
        at = T0 + timedelta(seconds=100)
        core.reader_state.add(_reading(READER, at, 540.0, 5))
        core._on_reading_event(_step(at, event_id="mev-nover"))  # noqa: SLF001
        window = core.window_collector.windows.get(READER)
        assert window is not None
        assert window.evidence.topology_version_id == core.window_collector.topology_version_id
        assert WindowCollector(core.reader_state).topology_version_id == "topo-0"
    finally:
        db.close()


def test_ordinary_reading_with_active_version_stamps_evidence(tmp_path: Path) -> None:
    """The whole fast path: on_reading -> detector -> open -> on_sample."""
    now = [T0]
    core = _core(tmp_path, now)
    try:
        _endpoint(core.db, READER)
        _endpoint(core.db, "panel_main")
        versions = core.version_service
        vid = versions.propose_topology(
            [
                TopologyEdgeV3(
                    edge_id=f"panel_main->{READER}",
                    relation=RelationType.CONTAINS,
                    source_endpoint_id="panel_main",
                    target_endpoint_id=READER,
                    lifecycle=TopologyEdgeState.STRUCTURAL,
                    declared_by="user",
                    evidence=EdgeEvidence(),
                    valid_from=T0,
                    pinned=False,
                )
            ],
            None,
        )
        versions.promote_topology(vid, "seed")
        active = versions.current().topology_version_id

        captured: list[str] = []
        original = core.window_collector.on_sample

        def spy(reader_id: str, at: object, value_w: object) -> object:
            result = original(reader_id, at, value_w)  # type: ignore[arg-type]
            if result is not None:
                captured.append(result.topology_version_id)
            return result

        core.window_collector.on_sample = spy  # type: ignore[method-assign]

        async def feed() -> None:
            for tick in range(1, 110):
                stamp = T0 + timedelta(seconds=15 * tick)
                now[0] = stamp
                await core.on_reading(
                    _reading(READER, stamp, 100.0 if tick < 60 else 600.0, tick)
                )

        asyncio.run(feed())
        assert captured, "no evidence row was produced"
        assert set(captured) == {active}
    finally:
        core.db.close()

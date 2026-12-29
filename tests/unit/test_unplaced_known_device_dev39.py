"""dev.39 item 221: known-unplaced linked devices are honest, never 404.

A linked Home Assistant load with no in-force mapping edge is reported in the
topology tree (``stats.unplaced_devices`` and ``group:Unplaced devices:1``),
resolves in ``/devices`` and ``/devices/{id}`` as a known-unplaced
``DeviceEstimate`` (name, no watts, explicit reason), and exposes its recent
HA toggles.  Mapped devices, retired devices, closed links and devices without
a snapshot stay unchanged.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from wattmosaic_engine.api.server import APIServer
from wattmosaic_engine.config.settings import EngineConfig
from wattmosaic_engine.contracts import (
    Bounds,
    ConfidenceVectorV3,
    DataQualityReport,
    DeviceEstimate,
    EdgeEvidence,
    EdgeLifecycleV3,
    EndpointConfigRevision,
    EstimateStatus,
    IdentifiabilityStatus,
    InferenceMethod,
    InferenceSnapshot,
    MappingEdge,
    MeasurementEndpoint,
    Observability,
    PhysicalDevice,
    ReconciliationV3,
    VersionTriple,
)
from wattmosaic_engine.main import EngineCore
from wattmosaic_engine.storage.database import Database

T0 = datetime(2026, 12, 29, 6, 12, 29, tzinfo=UTC)
VT = VersionTriple(
    topology_version_id="topo-1", mapping_version_id="map-1", model_set_id="mset-1"
)
MAIN = "refoss_main_panel_l1"
LIGHTS = "refoss_main_panel_lights_ct2"
GALLERY = "dev_auto_gallery_pot_lights"
MAPPED = "dev_mapped_oven"
RETIRED_EDGE = "dev_retired_edge"
CLOSED_LINK = "dev_closed_link"
RETIRED_DEVICE = "dev_retired"
UNKNOWN_ID = "does_not_exist_xyz"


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


def _mapped_estimate() -> DeviceEstimate:
    return DeviceEstimate(
        subject_kind="device",
        subject_id=MAPPED,
        point_w=50.0,
        bounds=Bounds(lower_w=0.0, upper_w=100.0, basis="non_negativity"),
        status=EstimateStatus.ESTIMATED,
        identifiability=IdentifiabilityStatus.IDENTIFIABLE,
        method=InferenceMethod.JOINT_DELTA,
        confidence=ConfidenceVectorV3(measurement_quality=0.8),
        source_reader_ids=[LIGHTS],
        evidence_refs=[],
        versions=VT,
        updated_at=T0,
    )


def _core(tmp_path: Path, *, with_snapshot: bool = True) -> tuple[EngineCore, Database]:
    path = tmp_path / "unplaced.db"
    db = Database(path)
    core = EngineCore(
        EngineConfig(database_path=str(path), ha_token="x", learning_enabled=False),
        db,
        clock=lambda: T0,
    )
    core._wire_v3_services()  # noqa: SLF001 - production start path
    entities = db.repos.entities
    for endpoint_id, scope in ((MAIN, "panel_feed"), (LIGHTS, "circuit")):
        endpoint = MeasurementEndpoint(
            endpoint_id=endpoint_id,
            kind="ct",
            entity_id=f"sensor.{endpoint_id}_power",
            display_name=endpoint_id,
            scope=scope,
            scope_status="candidate",
            enabled=True,
            created_at=T0,
        )
        entities.upsert_endpoint(endpoint.model_dump(mode="json"))
        entities.append_endpoint_revision(
            EndpointConfigRevision(
                endpoint_id=endpoint_id,
                revision=1,
                valid_from=T0,
                phase="unknown",
                polarity="normal",
                multiplier=1.0,
                calibration_version="discovery",
                measurement_type="instantaneous",
                declared_by="discovery",
            )
        )
    devices = [
        PhysicalDevice(device_id=GALLERY, name="Gallery Pot Lights", origin="ha_device", created_at=T0),
        PhysicalDevice(device_id=MAPPED, name="Kitchen Oven", origin="user", created_at=T0),
        PhysicalDevice(device_id=RETIRED_EDGE, name="Old Kettle", origin="user", created_at=T0),
        PhysicalDevice(device_id=CLOSED_LINK, name="Closed Link Light", origin="user", created_at=T0),
        PhysicalDevice(
            device_id=RETIRED_DEVICE,
            name="Gone Light",
            origin="user",
            created_at=T0,
            retired_at=T0 + timedelta(hours=1),
        ),
    ]
    for device in devices:
        entities.upsert_device(device)
    links = [
        (f"light.{GALLERY}", GALLERY, T0),
        (f"switch.{MAPPED}", MAPPED, T0),
        ("light.old_kettle", RETIRED_EDGE, T0),
        ("light.gone", RETIRED_DEVICE, T0),
    ]
    for entity_id, target, valid_from in links:
        assert entities.add_entity_link(
            {
                "entity_id": entity_id,
                "target_kind": "device",
                "target_id": target,
                "role": "load_state",
                "valid_from": valid_from,
                "declared_by": "user",
            }
        )
    # A closed link must not make a device known-unplaced.
    assert entities.add_entity_link(
        {
            "entity_id": "light.closed",
            "target_kind": "device",
            "target_id": CLOSED_LINK,
            "role": "load_state",
            "valid_from": T0 - timedelta(days=2),
            "valid_until": T0 - timedelta(days=1),
            "declared_by": "user",
        }
    )
    versions = core._v3_topology_service().versions  # noqa: SLF001
    mapping_edges = [
        MappingEdge(
            mapping_edge_id="m-mapped",
            subject_kind="device",
            subject_id=MAPPED,
            endpoint_id=LIGHTS,
            observability=Observability.DIRECT,
            lifecycle=EdgeLifecycleV3.CONFIRMED,
            declared_by="user",
            evidence=EdgeEvidence(),
            valid_from=T0,
        ),
        MappingEdge(
            mapping_edge_id="m-retired",
            subject_kind="device",
            subject_id=RETIRED_EDGE,
            endpoint_id=LIGHTS,
            observability=Observability.DIRECT,
            lifecycle=EdgeLifecycleV3.RETIRED,
            declared_by="user",
            evidence=EdgeEvidence(),
            valid_from=T0,
        ),
    ]
    mvid = versions.propose_mapping(mapping_edges, None)
    versions.promote_mapping(mvid, "seed")
    # Recent HA toggles for the great-room-style gallery load, newest last.
    with db._conn:
        for index, state in enumerate(("off", "on", "off", "on")):
            at = T0 + timedelta(minutes=index)
            db._conn.execute(
                "INSERT INTO ha_events_v3(event_id, entity_id, observed_at, received_at, "
                "from_state, to_state, context_id, linked) VALUES(?,?,?,?,?,?,?,?)",
                (
                    f"evt-{index}",
                    f"light.{GALLERY}",
                    at.isoformat(),
                    at.isoformat(),
                    "on" if state == "off" else "off",
                    state,
                    f"ctx-{index}",
                    1,
                ),
            )
        # A non-toggle attribute event is stored too and must not be counted.
        db._conn.execute(
            "INSERT INTO ha_events_v3(event_id, entity_id, observed_at, received_at, "
            "from_state, to_state, context_id, linked) VALUES(?,?,?,?,?,?,?,?)",
            (
                "evt-attr",
                "light.old_kettle",
                T0.isoformat(),
                T0.isoformat(),
                "on",
                "on",
                "ctx-attr",
                1,
            ),
        )
    if with_snapshot:
        core.snapshot_assembler.restore(_snapshot([_mapped_estimate()]))
    return core, db


def _walk(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    stack = list(nodes)
    while stack:
        node = stack.pop()
        out.append(node)
        stack.extend(node.get("children") or [])
    return out


def test_linked_unmapped_device_is_counted_and_shown_unplaced(tmp_path: Path) -> None:
    core, db = _core(tmp_path)
    try:
        tree = core.panel_tree()
        # Gallery and Old Kettle (only a RETIRED mapping edge) are unplaced;
        # retired physical devices and closed links are excluded.
        assert tree["stats"]["unplaced_devices"] == 2, tree["stats"]
        group = next(n for n in tree["roots"] if n.get("id") == "group:Unplaced devices:1")
        assert [c["device_id"] for c in group["children"]] == [GALLERY, RETIRED_EDGE]
        device = group["children"][0]
        assert device["kind"] == "device"
        assert device["label"] == "Gallery Pot Lights"
        assert device["unavailable_reason"] == "unplaced_no_mapping_edge"
        assert device["recent_toggles"] == 4
        # Mapped and retired physical devices are never listed.
        ids = {n.get("device_id") for n in _walk(tree["roots"]) if n.get("kind") == "device"}
        assert MAPPED in ids
        assert CLOSED_LINK not in ids and RETIRED_DEVICE not in ids
    finally:
        db.close()


def test_devices_v3_and_device_v3_resolve_known_unplaced_without_watts(tmp_path: Path) -> None:
    core, db = _core(tmp_path)
    try:
        devices = core.devices_v3()
        by_id = {d.subject_id: d for d in devices}
        # The published mapped estimate comes first and is unchanged.
        assert devices[0].subject_id == MAPPED and devices[0].point_w == 50.0
        gallery = by_id[GALLERY]
        assert gallery.subject_kind == "device"
        assert gallery.display_name == "Gallery Pot Lights"
        assert gallery.point_w is None
        assert gallery.status == EstimateStatus.UNKNOWN
        assert gallery.identifiability == IdentifiabilityStatus.INSUFFICIENT_EVIDENCE
        assert gallery.method == InferenceMethod.NONE
        assert gallery.bounds.lower_w == 0.0 and gallery.bounds.upper_w is None
        assert gallery.bounds.basis == "non_negativity"
        assert gallery.source_reader_ids == []
        assert gallery.unavailable_reason == "unplaced_no_mapping_edge"
        assert gallery.versions.mapping_version_id == core._matrix_version_id()
        assert gallery.versions.topology_version_id == "topo-1"
        assert core.device_v3(GALLERY) == gallery
        # The persisted snapshot was never modified.
        assert [e.subject_id for e in core.snapshot_v3().device_estimates] == [MAPPED]
        assert RETIRED_EDGE in by_id and by_id[RETIRED_EDGE].point_w is None
        assert CLOSED_LINK not in by_id
        assert RETIRED_DEVICE not in by_id
    finally:
        db.close()


def test_recent_events_and_toggles_for_known_unplaced_device(tmp_path: Path) -> None:
    core, db = _core(tmp_path)
    try:
        events = core.device_recent_events(GALLERY, limit=3)
        assert [e["event_id"] for e in events] == ["evt-3", "evt-2", "evt-1"]
        assert events[0]["entity_id"] == f"light.{GALLERY}"
        assert events[0]["from_state"] == "off" and events[0]["to_state"] == "on"
        assert events[0]["context_id"] == "ctx-3"
        assert events[0]["linked"] is True
        assert core.device_recent_events(UNKNOWN_ID) == []
        assert core.device_recent_events("") == []
        assert core._unplaced_devices()[0]["recent_toggles"] == 4  # noqa: SLF001
    finally:
        db.close()


def test_no_snapshot_means_no_known_unplaced_devices(tmp_path: Path) -> None:
    core, db = _core(tmp_path, with_snapshot=False)
    try:
        assert core.devices_v3() == []
        tree = core.panel_tree()
        assert tree["stats"]["unplaced_devices"] == 0
    finally:
        db.close()


def test_recent_events_route_serves_linked_events_and_rejects_bad_limit(tmp_path: Path) -> None:
    import asyncio

    import aiohttp

    core, db = _core(tmp_path)

    async def scenario() -> None:
        server = APIServer(core, host="127.0.0.1", port=0, api_token="")
        await server.start()
        try:
            async with aiohttp.ClientSession() as session:
                base = f"http://127.0.0.1:{server.port}/api/v1"
                async with session.get(f"{base}/devices/{GALLERY}/recent-events") as resp:
                    assert resp.status == 200
                    body = await resp.json()
                    assert [row["event_id"] for row in body] == [
                        "evt-3", "evt-2", "evt-1", "evt-0"
                    ]
                async with session.get(
                    f"{base}/devices/{GALLERY}/recent-events?limit=2"
                ) as resp:
                    assert resp.status == 200
                    assert [row["event_id"] for row in await resp.json()] == ["evt-3", "evt-2"]
                async with session.get(f"{base}/devices/{UNKNOWN_ID}/recent-events") as resp:
                    assert resp.status == 200 and await resp.json() == []
                async with session.get(
                    f"{base}/devices/{GALLERY}/recent-events?limit=0"
                ) as resp:
                    assert resp.status == 400
        finally:
            await server.stop()

    try:
        asyncio.run(scenario())
    finally:
        db.close()


def test_placement_roots_still_accepts_the_five_positional_arguments() -> None:
    from types import SimpleNamespace

    from wattmosaic_engine.core.snapshot import SnapshotMixin

    graph = SimpleNamespace(
        endpoints=[SimpleNamespace(endpoint_id="ct_feed", display_name="Feed")]
    )
    roots = SnapshotMixin._placement_roots(None, graph, SimpleNamespace(by_child={}), [], {})
    assert [n.get("id") for n in roots] == ["group:Unplaced measurements:1"]


def test_known_unplaced_device_v3_route_is_served(tmp_path: Path) -> None:
    import asyncio

    import aiohttp

    core, db = _core(tmp_path)

    async def scenario() -> None:
        server = APIServer(core, host="127.0.0.1", port=0, api_token="")
        await server.start()
        try:
            async with aiohttp.ClientSession() as session:
                base = f"http://127.0.0.1:{server.port}/api/v1"
                async with session.get(f"{base}/devices/{GALLERY}") as resp:
                    assert resp.status == 200
                    body = await resp.json()
                    assert body["subject_id"] == GALLERY
                    assert body["point_w"] is None
                    assert body["unavailable_reason"] == "unplaced_no_mapping_edge"
                    assert body["display_name"] == "Gallery Pot Lights"
                async with session.get(f"{base}/devices/{UNKNOWN_ID}") as resp:
                    assert resp.status == 404
        finally:
            await server.stop()

    try:
        asyncio.run(scenario())
    finally:
        db.close()

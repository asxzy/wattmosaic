"""dev.41 item 229: ``/devices`` is the full inventory of every known load.

A placed non-retired physical device or load component with an active mapping
edge and no published ``DeviceEstimate`` is served as an honest
not-yet-estimated row (no watts, explicit additive reason
``not_yet_estimated``), after the published estimates and the known-unplaced
rows.  ``/devices/{id}`` answers 200 for every row of ``/devices`` and 404 only
for unknown ids.  The published snapshot itself is never polluted: placeholder
rows exist only in the ``/devices`` read layer, and the 221A known-unplaced
rows keep their exact shape.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from wattmosaic_engine.api.facade import NotFound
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
    LoadComponent,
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
PLACED_TOILET = "dev_auto_basement_toilet_pot_lights"
PLACED_STRIP = "dev_auto_upstairs_hallway_strip_light"
PLACED_BLANK = "dev_placed_without_name"
COMPONENT_DEVICE = "dev_hvac"
COMPONENT = "lc_hvac_fan"
RETIRED_EDGE = "dev_retired_edge"
CLOSED_LINK = "dev_closed_link"
RETIRED_DEVICE = "dev_retired"
RETIRED_EDGE_DEVICE = "dev_edge_on_retired_device"
RETIRED_COMPONENT_DEVICE = "dev_hvac_retired"
RETIRED_COMPONENT = "lc_hvac_retired_fan"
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
        display_name="Kitchen Oven",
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


def _mapping_edge(edge_id: str, kind: str, subject: str, lifecycle: EdgeLifecycleV3) -> MappingEdge:
    return MappingEdge(
        mapping_edge_id=edge_id,
        subject_kind=kind,
        subject_id=subject,
        endpoint_id=LIGHTS,
        observability=Observability.DIRECT,
        lifecycle=lifecycle,
        declared_by="user",
        evidence=EdgeEvidence(),
        valid_from=T0,
    )


def _core(tmp_path: Path, *, with_snapshot: bool = True) -> tuple[EngineCore, Database]:
    path = tmp_path / "inventory.db"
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
        PhysicalDevice(
            device_id=PLACED_TOILET,
            name="Basement Bathroom Toilet Pot Lights",
            origin="ha_device",
            created_at=T0,
        ),
        PhysicalDevice(
            device_id=PLACED_STRIP,
            name="Upstairs Hallway Strip Light",
            origin="ha_device",
            created_at=T0,
        ),
        PhysicalDevice(device_id=PLACED_BLANK, name="   ", origin="user", created_at=T0),
        PhysicalDevice(device_id=COMPONENT_DEVICE, name="HVAC Unit", origin="user", created_at=T0),
        PhysicalDevice(device_id=RETIRED_EDGE, name="Old Kettle", origin="user", created_at=T0),
        PhysicalDevice(device_id=CLOSED_LINK, name="Closed Link Light", origin="user", created_at=T0),
        PhysicalDevice(
            device_id=RETIRED_DEVICE,
            name="Gone Light",
            origin="user",
            created_at=T0,
            retired_at=T0 + timedelta(hours=1),
        ),
        PhysicalDevice(
            device_id=RETIRED_EDGE_DEVICE,
            name="Retired With Edge",
            origin="user",
            created_at=T0,
            retired_at=T0 + timedelta(hours=1),
        ),
        PhysicalDevice(
            device_id=RETIRED_COMPONENT_DEVICE,
            name="Retired HVAC",
            origin="user",
            created_at=T0,
            retired_at=T0 + timedelta(hours=1),
        ),
    ]
    for device in devices:
        entities.upsert_device(device)
    entities.upsert_component(
        LoadComponent(component_id=COMPONENT, device_id=COMPONENT_DEVICE, name="HVAC Fan")
    )
    entities.upsert_component(
        LoadComponent(
            component_id=RETIRED_COMPONENT,
            device_id=RETIRED_COMPONENT_DEVICE,
            name="Retired HVAC Fan",
        )
    )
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
        _mapping_edge("m-mapped", "device", MAPPED, EdgeLifecycleV3.CONFIRMED),
        _mapping_edge("m-toilet", "device", PLACED_TOILET, EdgeLifecycleV3.CONFIRMED),
        _mapping_edge("m-strip", "device", PLACED_STRIP, EdgeLifecycleV3.PROVISIONAL),
        _mapping_edge("m-blank", "device", PLACED_BLANK, EdgeLifecycleV3.CANDIDATE),
        _mapping_edge("m-fan", "component", COMPONENT, EdgeLifecycleV3.CONFIRMED),
        _mapping_edge("m-retired", "device", RETIRED_EDGE, EdgeLifecycleV3.RETIRED),
        _mapping_edge("m-retired-device", "device", RETIRED_EDGE_DEVICE, EdgeLifecycleV3.CONFIRMED),
        _mapping_edge(
            "m-retired-component", "component", RETIRED_COMPONENT, EdgeLifecycleV3.CONFIRMED
        ),
    ]
    mvid = versions.propose_mapping(mapping_edges, None)
    versions.promote_mapping(mvid, "seed")
    if with_snapshot:
        core.snapshot_assembler.restore(_snapshot([_mapped_estimate()]))
    return core, db


def test_placed_unestimated_loads_are_served_with_honest_shape(tmp_path: Path) -> None:
    core, db = _core(tmp_path)
    try:
        devices = core.devices_v3()
        ids = [d.subject_id for d in devices]
        # No duplicate subject id, and the published estimate stays first.
        assert len(ids) == len(set(ids)), ids
        assert devices[0].subject_id == MAPPED
        assert devices[0].point_w == 50.0
        by_id = {d.subject_id: d for d in devices}

        # Known-unplaced rows stay exactly as item 221 defined them.
        assert ids[1:3] == [GALLERY, RETIRED_EDGE], ids
        gallery = by_id[GALLERY]
        assert gallery.unavailable_reason == "unplaced_no_mapping_edge"
        assert gallery.display_name == "Gallery Pot Lights"
        assert gallery.point_w is None
        assert gallery.bounds.lower_w == 0.0 and gallery.bounds.upper_w is None
        assert gallery.versions.mapping_version_id == core._matrix_version_id()

        # The placed loads without an estimate follow, honest and unmeasured.
        assert ids[3:] == [
            PLACED_TOILET,
            PLACED_STRIP,
            PLACED_BLANK,
            COMPONENT,
        ], ids
        for subject_id, display_name in (
            (PLACED_TOILET, "Basement Bathroom Toilet Pot Lights"),
            (PLACED_STRIP, "Upstairs Hallway Strip Light"),
            (PLACED_BLANK, None),
        ):
            row = by_id[subject_id]
            assert row.subject_kind == "device"
            assert row.display_name == display_name
            assert row.point_w is None
            assert row.bounds.lower_w == 0.0 and row.bounds.upper_w is None
            assert row.bounds.basis == "non_negativity"
            assert row.status == EstimateStatus.UNKNOWN
            assert row.identifiability == IdentifiabilityStatus.INSUFFICIENT_EVIDENCE
            assert row.method == InferenceMethod.NONE
            assert row.confidence == ConfidenceVectorV3()
            assert row.source_reader_ids == []
            assert row.evidence_refs == []
            assert row.versions.model_dump() == core._matrix_versions()
            assert row.updated_at == T0
            assert row.unavailable_reason == "not_yet_estimated"

        fan = by_id[COMPONENT]
        assert fan.subject_kind == "component"
        assert fan.display_name == "HVAC Fan"
        assert fan.point_w is None
        assert fan.status == EstimateStatus.UNKNOWN
        assert fan.identifiability == IdentifiabilityStatus.INSUFFICIENT_EVIDENCE
        assert fan.unavailable_reason == "not_yet_estimated"

        # Retired devices, retired components, retired edges and unlinked rows
        # never appear as placed loads.
        assert RETIRED_EDGE_DEVICE not in by_id
        assert RETIRED_DEVICE not in by_id
        assert RETIRED_COMPONENT not in by_id
        assert CLOSED_LINK not in by_id

        # The published snapshot is untouched: placeholders live in /devices.
        assert [e.subject_id for e in core.snapshot_v3().device_estimates] == [MAPPED]

        # /topology/tree is unchanged by placeholder rows.
        tree = core.panel_tree()
        group = next(n for n in tree["roots"] if n.get("id") == "group:Unplaced devices:1")
        assert [c["device_id"] for c in group["children"]] == [GALLERY, RETIRED_EDGE]
    finally:
        db.close()


def test_device_v3_resolves_every_devices_row_and_unknown_still_not_found(
    tmp_path: Path,
) -> None:
    core, db = _core(tmp_path)
    try:
        rows = core.devices_v3()
        for row in rows:
            assert core.device_v3(row.subject_id) == row
        assert core.device_v3(PLACED_TOILET).unavailable_reason == "not_yet_estimated"
        assert core.device_v3(COMPONENT).subject_kind == "component"
        with pytest.raises(NotFound):
            core.device_v3(UNKNOWN_ID)
        with pytest.raises(NotFound):
            core.device_v3(RETIRED_DEVICE)
    finally:
        db.close()


def test_inventory_http_routes_and_detail_helpers(tmp_path: Path) -> None:
    import asyncio

    import aiohttp

    core, db = _core(tmp_path)

    async def scenario() -> None:
        server = APIServer(core, host="127.0.0.1", port=0, api_token="")
        await server.start()
        try:
            async with aiohttp.ClientSession() as session:
                base = f"http://127.0.0.1:{server.port}/api/v1"
                async with session.get(f"{base}/devices") as resp:
                    assert resp.status == 200
                    listed = await resp.json()
                listed_ids = [row["subject_id"] for row in listed]
                assert listed_ids[0] == MAPPED
                assert PLACED_TOILET in listed_ids and COMPONENT in listed_ids
                assert listed_ids.index(GALLERY) < listed_ids.index(PLACED_TOILET)
                # Every row of /devices resolves to 200 on /devices/{id}.
                for row in listed:
                    async with session.get(f"{base}/devices/{row['subject_id']}") as resp:
                        assert resp.status == 200, row["subject_id"]
                        body = await resp.json()
                        assert body == row
                async with session.get(f"{base}/devices/{PLACED_TOILET}") as resp:
                    body = await resp.json()
                    assert body["unavailable_reason"] == "not_yet_estimated"
                    assert body["display_name"] == "Basement Bathroom Toilet Pot Lights"
                    assert body["point_w"] is None
                async with session.get(f"{base}/devices/{UNKNOWN_ID}") as resp:
                    assert resp.status == 404
                # Neighbouring read routes keep answering.
                async with session.get(
                    f"{base}/devices/{PLACED_TOILET}/records"
                ) as resp:
                    assert resp.status == 200
                async with session.get(f"{base}/export/{PLACED_TOILET}") as resp:
                    assert resp.status == 200
        finally:
            await server.stop()

    try:
        asyncio.run(scenario())
    finally:
        db.close()


def test_no_snapshot_means_no_placeholder_rows(tmp_path: Path) -> None:
    core, db = _core(tmp_path, with_snapshot=False)
    try:
        assert core.devices_v3() == []
        with pytest.raises(NotFound):
            core.device_v3(PLACED_TOILET)
    finally:
        db.close()


def test_minimal_host_without_mapping_support_degrades_to_published_rows() -> None:
    from wattmosaic_engine.core.snapshot import SnapshotMixin

    class _Entities:
        def devices(self) -> list[dict[str, Any]]:
            return [{"device_id": PLACED_TOILET, "name": "Toilet"}]

        def links(self) -> list[dict[str, Any]]:
            return []

    class _Core(SnapshotMixin):
        def __init__(self) -> None:
            self._snapshot = _snapshot([_mapped_estimate()])
            self.db = type(
                "_Db", (), {"repos": type("_Repos", (), {"entities": _Entities()})()}
            )()

        def _v3_snapshot(self) -> InferenceSnapshot | None:
            return self._snapshot

    core = _Core()
    assert [d.subject_id for d in core.devices_v3()] == [MAPPED]


def test_dev43_placeholder_keeps_not_yet_estimated_without_concrete_record(
    tmp_path: Path,
) -> None:
    """Existing inventory fixtures have no stored records: generic reason stays."""
    core, db = _core(tmp_path)
    try:
        rows = {d.subject_id: d for d in core.devices_v3()}
        for subject in (PLACED_TOILET, PLACED_STRIP, PLACED_BLANK, COMPONENT):
            assert rows[subject].unavailable_reason == "not_yet_estimated", subject
    finally:
        db.close()

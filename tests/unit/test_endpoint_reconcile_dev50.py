"""dev.50: reconcile stored endpoint entity ids after Home Assistant renames.

A re-upload of the Refoss integration renamed its power entities, moving the
room prefix to the front (``sensor.refoss_sub_panel_boiler_power`` became
``sensor.server_room_boiler_power``).  Stored ``measurement_endpoints`` rows
kept the old ``entity_id``, so the endpoint resolver never matched a live
entity, and the CT readers produced no readings.

The reconciliation is a pure, conservative pass over the stored endpoints and
the HA state snapshot + entity registry; it only rebound the 30 rows whose
panel device and local stem matched exactly one live power entity (the 4
``vec_*`` rows have no hardware device in this fixture and stay untouched, as
do the 5 confirmed plugs).
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from wattmosaic_engine.config.settings import EngineConfig
from wattmosaic_engine.contracts import HaEntityLink
from wattmosaic_engine.ingestion.endpoint_reconcile import reconcile_endpoint_entities
from wattmosaic_engine.ingestion.ha_source import HASource
from wattmosaic_engine.main import EngineCore
from wattmosaic_engine.storage.database import Database

T0 = datetime(2026, 12, 30, 12, 0, 0, tzinfo=UTC)
FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "dev50" / "live_endpoints_registry.json"

EXPECTED_REBOUND: dict[str, str] = {
    "refoss_main_panel_ensuite_in_floor_heating": "sensor.master_ensuite_ensuite_in_floor_heating_power",
    "refoss_main_panel_ev_charger": "sensor.main_garage_ev_charger_power",
    "refoss_main_panel_kitchen_plug_ct1": "sensor.kitchen_kitchen_plug_ct1_power",
    "refoss_main_panel_kitchen_plug_ct2": "sensor.kitchen_kitchen_plug_ct2_power",
    "refoss_main_panel_lights_ct1": "sensor.media_room_lights_ct1_power",
    "refoss_main_panel_lights_ct2": "sensor.great_room_lights_ct2_power",
    "refoss_main_panel_lights_ct3": "sensor.master_bedroom_lights_ct3_power",
    "refoss_main_panel_main_floor_ac": "sensor.server_room_main_floor_ac_power",
    "refoss_main_panel_main_floor_furnace": "sensor.server_room_main_floor_furnace_power",
    "refoss_main_panel_sauna": "sensor.gym_sauna_power",
    "refoss_main_panel_upper_floor_ac": "sensor.server_room_upper_floor_ac_power",
    "refoss_main_panel_upper_floor_furance": "sensor.server_room_upper_floor_furance_power",
    "refoss_sub_panel_bar_fridge_1": "sensor.rec_room_bar_fridge_1_power",
    "refoss_sub_panel_bar_fridge_2": "sensor.rec_room_bar_fridge_2_power",
    "refoss_sub_panel_boiler": "sensor.server_room_boiler_power",
    "refoss_sub_panel_ensuite_bidet": "sensor.master_ensuite_ensuite_bidet_power",
    "refoss_sub_panel_garage_plug": "sensor.main_garage_garage_plug_power",
    "refoss_sub_panel_l1": "sensor.server_room_refoss_sub_panel_ct1_power",
    "refoss_sub_panel_l2": "sensor.server_room_refoss_sub_panel_ct2_power",
    "refoss_sub_panel_main_floor_bidet": "sensor.hallway_main_floor_bidet_power",
    "refoss_sub_panel_main_floor_humidifier": "sensor.hallway_main_floor_humidifier_power",
    "refoss_sub_panel_main_floor_plug": "sensor.great_room_main_floor_plug_power",
    "refoss_sub_panel_outdoor_plug": "sensor.exterior_outdoor_plug_power",
    "refoss_sub_panel_phantom_screen": "sensor.media_room_phantom_screen_power",
    "refoss_sub_panel_server_rack": "sensor.server_room_server_rack_power",
    "refoss_sub_panel_soffit_plug": "sensor.exterior_soffit_plug_power",
    "refoss_sub_panel_upper_floor_hrv": "sensor.server_room_upper_floor_hrv_power",
    "refoss_sub_panel_upper_floor_humidifier": "sensor.upstairs_hallway_upper_floor_humidifier_power",
    "refoss_sub_panel_upper_floor_plug_ct1": "sensor.upstairs_hallway_upper_floor_plug_ct1_power",
    "refoss_sub_panel_upper_floor_plug_ct2": "sensor.upper_office_upper_floor_plug_ct2_power",
}

UNRESOLVED_VEC = {
    "vec_1_l1": "sensor.server_room_vec_1_ct1_power",
    "vec_1_l2": "sensor.server_room_vec_1_ct2_power",
    "vec_2_l1": "sensor.server_room_vec_2_ct1_power",
    "vec_2_l2": "sensor.server_room_vec_2_ct2_power",
}


def _fixture() -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    data = json.loads(FIXTURE.read_text())
    endpoints = data["endpoints"]
    registry = data["registry"]
    # The live capture omits non-Refoss entities; the plugs and vec meters are
    # present in HA in the real installation.  Keep plugs present via states and
    # leave vec absent so the fixture reproduces the exact live mismatch.
    states = [
        {
            "entity_id": row["entity_id"],
            "state": "5.0",
            "attributes": {"unit_of_measurement": "W", "device_class": "power"},
        }
        for row in endpoints
        if row["kind"] == "smart_plug"
    ]
    return endpoints, states, registry


def _rebound_map(result: Any) -> dict[str, str]:
    return {item["endpoint_id"]: item["new_entity_id"] for item in result.rebound}


# --------------------------------------------------------------------------- #
# Pure reconciliation
# --------------------------------------------------------------------------- #


def test_live_rename_rebinds_exactly_the_thirty_missing_ct_endpoints() -> None:
    endpoints, states, registry = _fixture()
    result = reconcile_endpoint_entities(endpoints, states, registry, now=T0)

    assert _rebound_map(result) == EXPECTED_REBOUND
    assert len(result.rebound) == 30
    assert {item["endpoint_id"]: item["entity_id"] for item in result.unresolved} == UNRESOLVED_VEC
    # The pure pass never mutates the stored rows; it proposes changes only.
    for row in endpoints:
        if row["endpoint_id"] in EXPECTED_REBOUND:
            assert row["entity_id"] != EXPECTED_REBOUND[row["endpoint_id"]]


def test_present_endpoints_and_confirmed_plugs_are_never_rebound() -> None:
    endpoints, states, registry = _fixture()
    result = reconcile_endpoint_entities(endpoints, states, registry, now=T0)
    touched = set(_rebound_map(result))
    present = {
        row["endpoint_id"]
        for row in endpoints
        if row["entity_id"] in {e["entity_id"] for e in registry["entities"]}
    }
    plugs = {row["endpoint_id"] for row in endpoints if row["kind"] == "smart_plug"}
    assert len(present) == 6
    assert touched.isdisjoint(present)
    assert touched.isdisjoint(plugs)

    # Even when a confirmed plug's entity is missing from HA, no panel_id means
    # the conservative pass leaves it alone and does not fabricate a target.
    assert result.unresolved
    assert all(not item["endpoint_id"].startswith("plug_") for item in result.unresolved)


def test_ambiguous_candidate_is_left_unresolved() -> None:
    endpoints = [
        {
            "endpoint_id": "panel_a_lights",
            "kind": "ct",
            "entity_id": "sensor.old_lights_power",
            "panel_id": "panel_a",
            "scope": "circuit",
            "scope_status": "candidate",
            "enabled": True,
        }
    ]
    registry = {
        "entities": [
            {"entity_id": "sensor.kitchen_lights_power", "device_id": "p1"},
            {"entity_id": "sensor.hall_lights_power", "device_id": "p1"},
        ],
        "devices": [{"id": "p1", "name": "Panel A"}],
    }
    result = reconcile_endpoint_entities(endpoints, [], registry, now=T0)
    assert result.rebound == ()
    assert [(i["endpoint_id"], i["reason"]) for i in result.unresolved] == [
        ("panel_a_lights", "ambiguous_candidate")
    ]


def test_no_candidate_is_unresolved_while_a_unique_suffix_matches() -> None:
    endpoints = [
        {
            "endpoint_id": "panel_a_alpha",
            "kind": "ct",
            "entity_id": "sensor.old_alpha_power",
            "panel_id": "panel_a",
            "scope": "circuit",
            "scope_status": "candidate",
            "enabled": True,
        },
        {
            "endpoint_id": "panel_a_alpha_dup",
            "kind": "ct",
            "entity_id": "sensor.old_alpha_dup_power",
            "panel_id": "panel_a",
            "scope": "circuit",
            "scope_status": "candidate",
            "enabled": True,
        },
        {
            "endpoint_id": "panel_a_missing",
            "kind": "ct",
            "entity_id": "sensor.old_missing_power",
            "panel_id": "panel_a",
            "scope": "circuit",
            "scope_status": "candidate",
            "enabled": True,
        },
    ]
    registry = {
        "entities": [{"entity_id": "sensor.kitchen_alpha_power", "device_id": "p1"}],
        "devices": [{"id": "p1", "name": "Panel A"}],
    }
    result = reconcile_endpoint_entities(endpoints, [], registry, now=T0)
    assert _rebound_map(result) == {
        "panel_a_alpha": "sensor.kitchen_alpha_power",
    }
    assert {i["endpoint_id"]: i["reason"] for i in result.unresolved} == {
        "panel_a_alpha_dup": "no_candidate",
        "panel_a_missing": "no_candidate",
    }


def test_duplicate_target_between_two_missing_endpoints_is_refused() -> None:
    # Both endpoint stems match the same single live entity: one via exact
    # object-id match, the other via a token suffix (``alpha`` matches
    # ``panel_a_alpha`` only; make two endpoint ids both suffix-match).
    endpoints = [
        {
            "endpoint_id": "panel_a_alpha",
            "kind": "ct",
            "entity_id": "sensor.old_one_power",
            "panel_id": "panel_a",
            "scope": "circuit",
            "scope_status": "candidate",
            "enabled": True,
        },
        {
            "endpoint_id": "panel_a_beta_alpha",
            "kind": "ct",
            "entity_id": "sensor.old_two_power",
            "panel_id": "panel_a",
            "scope": "circuit",
            "scope_status": "candidate",
            "enabled": True,
        },
    ]
    registry = {
        "entities": [{"entity_id": "sensor.beta_alpha_power", "device_id": "p1"}],
        "devices": [{"id": "p1", "name": "Panel A"}],
    }
    result = reconcile_endpoint_entities(endpoints, [], registry, now=T0)
    assert result.rebound == ()
    reasons = {i["endpoint_id"]: i["reason"] for i in result.unresolved}
    assert reasons == {
        "panel_a_alpha": "duplicate_target",
        "panel_a_beta_alpha": "duplicate_target",
    }


def test_own_aggregate_and_non_power_entities_are_not_candidates() -> None:
    endpoints = [
        {
            "endpoint_id": "panel_a_boiler",
            "kind": "ct",
            "entity_id": "sensor.old_boiler_power",
            "panel_id": "panel_a",
            "scope": "circuit",
            "scope_status": "candidate",
            "enabled": True,
        }
    ]
    registry = {
        "entities": [
            {
                "entity_id": "sensor.boiler_power",
                "device_id": "p1",
                "platform": "wattmosaic",
            },
            {"entity_id": "sensor.boiler_total_power", "device_id": "p1", "platform": "refoss"},
            {"entity_id": "sensor.boiler_energy", "device_id": "p1", "platform": "refoss"},
        ],
        "devices": [{"id": "p1", "name": "Panel A"}],
    }
    states = [
        {
            "entity_id": "sensor.boiler_energy",
            "state": "1.2",
            "attributes": {"unit_of_measurement": "kWh", "device_class": "energy"},
        }
    ]
    result = reconcile_endpoint_entities(endpoints, states, registry, now=T0)
    assert result.rebound == ()
    assert result.unresolved[0]["reason"] == "no_candidate"


def test_reconcile_is_idempotent_after_applying_the_rebound() -> None:
    endpoints, states, registry = _fixture()
    first = reconcile_endpoint_entities(endpoints, states, registry, now=T0)
    update = {i["endpoint_id"]: i["new_entity_id"] for i in first.rebound}
    stored = [
        {**row, "entity_id": update.get(row["endpoint_id"], row["entity_id"])}
        for row in endpoints
    ]
    second = reconcile_endpoint_entities(stored, states, registry, now=T0)
    assert second.rebound == ()
    assert {i["endpoint_id"] for i in second.unresolved} == set(UNRESOLVED_VEC)


def test_empty_or_unavailable_snapshot_is_a_noop() -> None:
    endpoints, _, _ = _fixture()
    for states, registry in (([], {}), ([], {"entities": [], "devices": []})):
        result = reconcile_endpoint_entities(endpoints, states, registry, now=T0)
        assert result.rebound == ()
        # With no registry and no states there is nothing to reconcile against.
        assert result.unresolved == ()


# --------------------------------------------------------------------------- #
# Persistence and runtime hook
# --------------------------------------------------------------------------- #


class _Source:
    def __init__(self, states: list[dict[str, Any]], registry: dict[str, Any]) -> None:
        self._states = states
        self._registries = registry
        self.waited: list[float] = []
        self.snapshot_calls = 0
        self.registry_calls = 0
        # Production HASource keeps these caches; the runtime uses them for the
        # cheap no-op check.
        self._states_cache = states
        self._registries_cache = registry

    async def state_snapshot(self) -> list[dict[str, Any]]:
        self.snapshot_calls += 1
        return list(self._states)

    async def registries(self) -> dict[str, Any]:
        self.registry_calls += 1
        return dict(self._registries)

    async def start(self, **_kwargs: Any) -> None:
        return None

    async def wait_connected(self, timeout: float = 30.0) -> bool:
        self.waited.append(timeout)
        return True


class _CachelessSource(_Source):
    """A test double without the production cache attributes."""

    def __init__(self, states: list[dict[str, Any]], registry: dict[str, Any]) -> None:
        super().__init__(states, registry)
        del self._states_cache
        del self._registries_cache


def _seed(db: Database, fixture_endpoints: list[dict[str, Any]]) -> None:
    entities = db.repos.entities
    for row in fixture_endpoints:
        entities.upsert_endpoint(
            {
                "endpoint_id": row["endpoint_id"],
                "kind": row["kind"],
                "entity_id": row["entity_id"],
                "display_name": row["endpoint_id"],
                "scope": row["scope"],
                "scope_status": row["scope_status"],
                "scope_subject_id": row["scope_subject_id"],
                "panel_id": row["panel_id"],
                "enabled": row["enabled"],
                "created_at": T0 - timedelta(days=2),
            }
        )
        entities.append_endpoint_revision(
            {
                "endpoint_id": row["endpoint_id"],
                "revision": 1,
                "valid_from": T0 - timedelta(days=2),
                "multiplier": 1.0,
                "calibration_version": "discovery",
                "declared_by": "discovery",
            }
        )


def _core(tmp_path: Path) -> tuple[EngineCore, Database]:
    path = tmp_path / "wm.db"
    config = EngineConfig(database_path=str(path), ha_token="not-used")
    db = Database(path)
    return EngineCore(config, db, clock=lambda: T0), db


def test_repository_update_changes_only_entity_id_and_repoints_discovery_links(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "wm.db")
    try:
        entities = db.repos.entities
        entities.upsert_endpoint(
            {
                "endpoint_id": "panel_a_boiler",
                "kind": "ct",
                "entity_id": "sensor.old_boiler_power",
                "display_name": "Boiler",
                "scope": "circuit",
                "scope_status": "confirmed",
                "panel_id": "panel_a",
                "enabled": True,
                "created_at": T0 - timedelta(days=3),
            }
        )
        entities.append_endpoint_revision(
            {
                "endpoint_id": "panel_a_boiler",
                "revision": 2,
                "valid_from": T0 - timedelta(days=1),
                "multiplier": 1.25,
                "polarity": "inverted",
                "calibration_version": "cal-user",
                "declared_by": "user",
            }
        )
        before = entities.get_endpoint("panel_a_boiler")
        revisions_before = entities.revisions("panel_a_boiler")

        entities.add_entity_link(
            HaEntityLink(
                entity_id="sensor.old_boiler_power",
                target_kind="device",
                target_id="pd_from_ha_p1",
                role="power_measurement",
                valid_from=T0 - timedelta(days=2),
                declared_by="discovery",
            )
        )
        entities.add_entity_link(
            HaEntityLink(
                entity_id="sensor.old_boiler_power",
                target_kind="device",
                target_id="pd_user",
                role="load_state",
                valid_from=T0 - timedelta(days=2),
                declared_by="user",
            )
        )
        entities.add_entity_link(
            HaEntityLink(
                entity_id="sensor.other_plug_power",
                target_kind="device",
                target_id="pd_other",
                role="power_measurement",
                valid_from=T0 - timedelta(days=2),
                declared_by="discovery",
            )
        )

        assert entities.update_endpoint_entity_id("panel_a_boiler", "sensor.new_boiler_power") is True
        after = entities.get_endpoint("panel_a_boiler")
        assert after["entity_id"] == "sensor.new_boiler_power"
        assert {k: v for k, v in after.items() if k != "entity_id"} == {
            k: v for k, v in before.items() if k != "entity_id"
        }
        assert entities.revisions("panel_a_boiler") == revisions_before

        moved = entities.repoint_discovery_power_links(
            "sensor.old_boiler_power", "sensor.new_boiler_power"
        )
        assert moved == 1
        new_links = entities.links_for_entity("sensor.new_boiler_power", at=T0)
        assert [(link["target_id"], link["role"], link["declared_by"]) for link in new_links] == [
            ("pd_from_ha_p1", "power_measurement", "discovery")
        ]
        # The user's link stays on the old entity id and other entities are untouched.
        old_links = entities.links_for_entity("sensor.old_boiler_power", at=T0)
        assert [(link["target_id"], link["role"], link["declared_by"]) for link in old_links] == [
            ("pd_user", "load_state", "user")
        ]
        assert [link["target_id"] for link in entities.links_for_entity("sensor.other_plug_power")] == [
            "pd_other"
        ]
        # Idempotent: a second call finds nothing left to repoint.
        assert entities.repoint_discovery_power_links(
            "sensor.old_boiler_power", "sensor.new_boiler_power"
        ) == 0
    finally:
        db.close()


def test_startup_reconciles_live_fixture_and_logs_system_event(tmp_path: Path) -> None:
    endpoints, states, registry = _fixture()
    core, db = _core(tmp_path)
    try:
        _seed(db, endpoints)
        source = _Source(states, registry)
        core.hasource = source  # type: ignore[assignment]
        asyncio.run(core.start(start_loops=False))

        stored = {row["endpoint_id"]: row for row in db.repos.entities.endpoints()}
        for endpoint_id, new_entity in EXPECTED_REBOUND.items():
            assert stored[endpoint_id]["entity_id"] == new_entity
            # Scope, panel and candidates status are preserved verbatim.
            original = next(row for row in endpoints if row["endpoint_id"] == endpoint_id)
            assert stored[endpoint_id]["scope"] == original["scope"]
            assert stored[endpoint_id]["panel_id"] == original["panel_id"]
            assert stored[endpoint_id]["scope_status"] == original["scope_status"]
            assert stored[endpoint_id]["enabled"] == int(bool(original["enabled"]))
        for endpoint_id, old_entity in UNRESOLVED_VEC.items():
            assert stored[endpoint_id]["entity_id"] == old_entity
        for row in endpoints:
            if row["kind"] == "smart_plug":
                assert stored[row["endpoint_id"]]["entity_id"] == row["entity_id"]

        events = db._conn.execute(  # noqa: SLF001 - storage inspection
            "SELECT level, category, message, details_json FROM system_events "
            "WHERE category = 'discovery' ORDER BY id DESC"
        ).fetchall()
        assert events, "startup reconciliation did not log a system event"
        details = json.loads(events[0][3])
        assert events[0][2] == "endpoint entity ids reconciled after HA rename"
        assert details["rebound"] == 30
        assert {item["endpoint_id"] for item in details["unresolved"]} == set(UNRESOLVED_VEC)

        # A second attempt is idempotent and makes no further changes.
        core._last_endpoint_reconcile_attempt = -1e12  # bypass rate limit
        result = asyncio.run(core._reconcile_endpoint_entities())  # noqa: SLF001
        assert result["rebound"] == 0
    finally:
        db.close()


def test_maintenance_reconciliation_is_rate_limited_and_cheap_when_present(tmp_path: Path) -> None:
    endpoints, states, registry = _fixture()
    core, db = _core(tmp_path)
    try:
        _seed(db, endpoints)
        source = _Source(states, registry)
        core.hasource = source  # type: ignore[assignment]
        core._last_endpoint_reconcile_attempt = -1e12  # noqa: SLF001

        first = asyncio.run(core.maybe_reconcile_endpoint_entities())
        assert first is not None and first["rebound"] == 30
        calls_after_first = source.snapshot_calls
        core._last_endpoint_reconcile_attempt = 0.0  # force rate-limit check fresh
        core._last_endpoint_reconcile_attempt = 1e12  # far future: must skip
        assert asyncio.run(core.maybe_reconcile_endpoint_entities()) is None
        assert source.snapshot_calls == calls_after_first

        # Once all endpoints are present, the pass returns before any RPC.
        core._last_endpoint_reconcile_attempt = -1e12  # noqa: SLF001
        source._states_cache = []  # type: ignore[attr-defined]
        source._registries_cache = {  # type: ignore[attr-defined]
            "entities": [
                {"entity_id": row["entity_id"]}
                for row in db.repos.entities.endpoints()
            ],
            "devices": registry["devices"],
        }
        before = source.snapshot_calls
        result = asyncio.run(core._reconcile_endpoint_entities())  # noqa: SLF001
        assert result["rebound"] == 0
        assert source.snapshot_calls == before, "an all-present pass hit HA for states"
        assert source.registry_calls == 1  # only the first run fetched registries
    finally:
        db.close()


def test_runtime_without_repository_or_cache_is_a_safe_noop() -> None:
    core = object.__new__(EngineCore)
    core._stopping = False
    core.db = type("_DB", (), {})()  # no repos attribute at all
    assert asyncio.run(core.maybe_reconcile_endpoint_entities()) is None
    result = asyncio.run(core._reconcile_endpoint_entities())  # noqa: SLF001
    assert result["rebound"] == 0


def test_cacheless_test_source_still_reconciles(tmp_path: Path) -> None:
    endpoints, states, registry = _fixture()
    core, db = _core(tmp_path)
    try:
        _seed(db, endpoints)
        core.hasource = _CachelessSource(states, registry)  # type: ignore[assignment]
        result = asyncio.run(
            core.reconcile_endpoint_entities(wait_connected_s=TOPOLOGY_WAIT)
        )
        assert result["rebound"] == 30
    finally:
        db.close()


TOPOLOGY_WAIT = 30.0


async def test_reading_endpoint_after_rebound_uses_new_entity_id(tmp_path: Path) -> None:
    """After the rename and reconcile, a power state change yields a reading."""
    endpoints, states, registry = _fixture()
    path = tmp_path / "wm.db"
    config = EngineConfig(database_path=str(path), ha_token="x")
    db = Database(path)
    try:
        now = [T0]
        core = EngineCore(config, db, clock=lambda: now[0])
        _seed(db, endpoints)
        source = HASource.from_config(config)
        source._clock = lambda: now[0]  # noqa: SLF001
        core.hasource = source

        async def _snapshot() -> list[dict[str, Any]]:
            return list(states)

        async def _registries() -> dict[str, Any]:
            return dict(registry)

        source.state_snapshot = _snapshot  # type: ignore[method-assign]
        source.registries = _registries  # type: ignore[method-assign]
        core._wire_v3_services()  # noqa: SLF001
        result = await core._reconcile_endpoint_entities()  # noqa: SLF001
        assert result["rebound"] == 30

        readings: list[Any] = []

        async def on_reading(reading: Any) -> None:
            readings.append(reading)

        source._on_reading = on_reading  # noqa: SLF001
        source._on_ha_event = lambda _e: None  # noqa: SLF001
        # Advance past the endpoint resolver's 30 s TTL so it reloads the
        # rebound endpoint mapping, as it would in a running engine.
        now[0] = T0 + timedelta(seconds=60)
        await source._handle_state(  # noqa: SLF001
            {
                "entity_id": "sensor.server_room_boiler_power",
                "state": "12.5",
                "attributes": {"unit_of_measurement": "W", "device_class": "power"},
                "last_updated": now[0].isoformat(),
                "context": {"id": "ctx"},
            }
        )
        assert [r.reader_id for r in readings] == ["refoss_sub_panel_boiler"]
    finally:
        db.close()

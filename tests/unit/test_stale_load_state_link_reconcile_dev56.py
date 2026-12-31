"""dev.56: reconcile renamed HA state-entity (``load_state``) links.

Live dev.55: HA renamed the toilet light's entity id on 2026-12-30; the stored
``load_state`` link kept the old id, so every live toggle arrived
``linked: false``, ``_ha_subjects`` resolved nothing, the toilet candidate had
no ``ha_state`` source and the clean single-candidate path returned ``None``.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from wattmosaic_engine.config.settings import EngineConfig
from wattmosaic_engine.contracts import HaEntityLink
from wattmosaic_engine.ingestion.link_reconcile import reconcile_load_state_links
from wattmosaic_engine.main import EngineCore
from wattmosaic_engine.storage.database import Database

T0 = datetime(2026, 12, 31, 5, 20, 0, tzinfo=UTC)
TOILET_DEVICE = "dev_auto_basement_bathroom_basement_bathroom_toilet_pot_lights"
TOILET_OLD = "light.basement_bathroom_basement_bathroom_toilet_pot_lights"
TOILET_NEW = "light.basement_bathroom_master_ensuite_bathroom_toilet_pot_lights"


def _link_row(
    entity_id: str,
    target_id: str,
    *,
    role: str = "load_state",
    declared_by: str = "discovery",
    valid_from: datetime = T0 - timedelta(days=9),
    target_kind: str = "device",
) -> dict[str, Any]:
    return {
        "entity_id": entity_id,
        "target_kind": target_kind,
        "target_id": target_id,
        "role": role,
        "valid_from": valid_from.isoformat(),
        "valid_until": None,
        "declared_by": declared_by,
    }


def _registry(
    entities: list[dict[str, Any]],
    devices: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {"entities": entities, "devices": devices or []}


def test_exact_toilet_rename_resolves_via_registry_identity() -> None:
    rows = [_link_row(TOILET_OLD, TOILET_DEVICE)]
    registry = _registry(
        [
            {
                "entity_id": TOILET_NEW,
                "unique_id": "100673398",
                "platform": "lutron_caseta",
                "device_id": "5ad78d7485a23af7f4cce424cce8c5b3",
            },
            {
                "entity_id": "light.basement_bathroom_upper_jack_and_jill_toilet_pot_lights",
                "unique_id": "100673402",
                "platform": "lutron_caseta",
                "device_id": "c57d02c48114cecf103e113fdd818fba",
            },
        ],
        [
            {"id": "5ad78d7485a23af7f4cce424cce8c5b3", "name": "Master Ensuite Bathroom Toilet Pot Lights"},
            {"id": "c57d02c48114cecf103e113fdd818fba", "name": "Upper Jack and Jill Toilet Pot Lights"},
        ],
    )
    states = [{"entity_id": TOILET_NEW, "state": "on"}]
    result = reconcile_load_state_links(
        rows,
        states,
        registry,
        linked_entity_ids={TOILET_OLD},
        unlinked_event_entities={TOILET_NEW},
        now=T0,
    )
    assert len(result.rebindings) == 1
    item = result.rebindings[0]
    assert (item.old_entity_id, item.new_entity_id, item.target_id) == (
        TOILET_OLD,
        TOILET_NEW,
        TOILET_DEVICE,
    )
    assert item.declared_by == "discovery"
    assert item.ha_device_id == "5ad78d7485a23af7f4cce424cce8c5b3"


def test_two_plausible_candidates_stay_unresolved() -> None:
    rows = [_link_row("light.kitchen_pot_lights", "dev_auto_kitchen_pot_lights")]
    registry = _registry(
        [
            {
                "entity_id": "light.kitchen_kitchen_pot_lights_a",
                "device_id": "d1",
            },
            {
                "entity_id": "light.kitchen_kitchen_pot_lights_b",
                "device_id": "d2",
            },
        ],
        [
            {"id": "d1", "name": "Kitchen Pot Lights"},
            {"id": "d2", "name": "Kitchen Pot Lights"},
        ],
    )
    result = reconcile_load_state_links(
        rows,
        [{"entity_id": "light.kitchen_kitchen_pot_lights_a"},
         {"entity_id": "light.kitchen_kitchen_pot_lights_b"}],
        registry,
        unlinked_event_entities={"light.kitchen_kitchen_pot_lights_a",
                                  "light.kitchen_kitchen_pot_lights_b"},
        now=T0,
    )
    assert result.rebindings == ()
    assert [(u.entity_id, u.reason) for u in result.unresolved] == [
        ("light.kitchen_pot_lights", "ambiguous_candidate")
    ]


def test_live_rename_prefers_observed_entity_over_lookalike_duplicate_sibling() -> None:
    """Live fixture: a distinct ``_2`` sibling shares the old entity's name tokens.

    ``light.basement_bathroom_basement_bathroom_toilet_pot_lights_2`` is a
    different Lutron device (Basement Bathroom Toilet Pot Lights) that scores
    higher on pure token overlap than the renamed entity; the unlinked HA
    events identify which one actually renamed.
    """
    rows = [_link_row(TOILET_OLD, TOILET_DEVICE)]
    registry = _registry(
        [
            {
                "entity_id": TOILET_NEW,
                "unique_id": "100673398",
                "platform": "lutron_caseta",
                "device_id": "5ad78d7485a23af7f4cce424cce8c5b3",
            },
            {
                "entity_id": "light.basement_bathroom_basement_bathroom_toilet_pot_lights_2",
                "unique_id": "157305359",
                "platform": "lutron_caseta",
                "device_id": "88edf76c0c4a83a26da0b20c85b489f5",
            },
        ],
        [
            {"id": "5ad78d7485a23af7f4cce424cce8c5b3", "name": "Master Ensuite Bathroom Toilet Pot Lights"},
            {"id": "88edf76c0c4a83a26da0b20c85b489f5", "name": "Basement Bathroom Toilet Pot Lights"},
        ],
    )
    states = [
        {"entity_id": TOILET_NEW, "state": "on"},
        {
            "entity_id": "light.basement_bathroom_basement_bathroom_toilet_pot_lights_2",
            "state": "off",
        },
    ]
    result = reconcile_load_state_links(
        rows,
        states,
        registry,
        unlinked_event_entities={TOILET_NEW},
        now=T0,
    )
    assert [(r.new_entity_id, r.target_id) for r in result.rebindings] == [
        (TOILET_NEW, TOILET_DEVICE)
    ]
    assert result.unresolved == ()


def test_without_observed_event_a_lookalike_sibling_is_never_guessed() -> None:
    """No unlinked event observed: moderate registry similarity is not enough."""
    rows = [_link_row(TOILET_OLD, TOILET_DEVICE)]
    registry = _registry(
        [
            {
                "entity_id": TOILET_NEW,
                "device_id": "5ad78d7485a23af7f4cce424cce8c5b3",
            },
            {
                "entity_id": "light.basement_bathroom_basement_bathroom_toilet_pot_lights_2",
                "device_id": "88edf76c0c4a83a26da0b20c85b489f5",
            },
        ],
        [
            {"id": "5ad78d7485a23af7f4cce424cce8c5b3", "name": "Master Ensuite Bathroom Toilet Pot Lights"},
            {"id": "88edf76c0c4a83a26da0b20c85b489f5", "name": "Basement Bathroom Toilet Pot Lights"},
        ],
    )
    states = [
        {"entity_id": TOILET_NEW, "state": "on"},
        {
            "entity_id": "light.basement_bathroom_basement_bathroom_toilet_pot_lights_2",
            "state": "off",
        },
    ]
    result = reconcile_load_state_links(rows, states, registry, now=T0)
    assert result.rebindings == ()
    assert [(u.entity_id, u.reason) for u in result.unresolved] == [
        (TOILET_OLD, "no_candidate")
    ]


def test_missing_entity_with_no_successor_stays_unresolved() -> None:
    rows = [_link_row("binary_sensor.boiler_burner_flame", "dev_auto_boiler_burner_flame")]
    registry = _registry(
        [{"entity_id": "light.hallway_hallway_lights", "device_id": "d9"}],
        [{"id": "d9", "name": "Hallway Lights"}],
    )
    result = reconcile_load_state_links(
        rows,
        [{"entity_id": "light.hallway_hallway_lights"}],
        registry,
        now=T0,
    )
    assert result.rebindings == ()
    assert [(u.entity_id, u.reason) for u in result.unresolved] == [
        ("binary_sensor.boiler_burner_flame", "no_candidate")
    ]


def test_already_live_link_is_untouched_with_no_rpc_shape() -> None:
    rows = [_link_row(TOILET_NEW, TOILET_DEVICE)]
    registry = _registry(
        [{"entity_id": TOILET_NEW, "device_id": "d1"}],
        [{"id": "d1", "name": "Master Ensuite Bathroom Toilet Pot Lights"}],
    )
    result = reconcile_load_state_links(
        rows,
        [{"entity_id": TOILET_NEW, "state": "on"}],
        registry,
        unlinked_event_entities={TOILET_NEW},
        now=T0,
    )
    assert result.rebindings == ()
    assert result.unresolved == ()


def test_linked_candidate_is_never_stolen() -> None:
    rows = [_link_row(TOILET_OLD, TOILET_DEVICE)]
    registry = _registry(
        [{"entity_id": TOILET_NEW, "device_id": "d1"}],
        [{"id": "d1", "name": "Master Ensuite Bathroom Toilet Pot Lights"}],
    )
    result = reconcile_load_state_links(
        rows,
        [{"entity_id": TOILET_NEW, "state": "on"}],
        registry,
        linked_entity_ids={TOILET_OLD, TOILET_NEW},
        unlinked_event_entities={TOILET_NEW},
        now=T0,
    )
    assert result.rebindings == ()
    assert result.unresolved[0].reason == "no_candidate"


def test_non_load_state_and_component_links_are_not_candidates() -> None:
    rows = [
        _link_row("sensor.old_power", "dev_x", role="power_measurement"),
        _link_row(TOILET_OLD, "comp_x", target_kind="component"),
    ]
    registry = _registry(
        [{"entity_id": TOILET_NEW, "device_id": "d1"}],
        [{"id": "d1", "name": "Master Ensuite Bathroom Toilet Pot Lights"}],
    )
    result = reconcile_load_state_links(
        rows, [{"entity_id": TOILET_NEW}], registry, now=T0
    )
    assert result.rebindings == ()
    assert result.unresolved == ()


def test_empty_snapshot_and_registry_is_noop() -> None:
    rows = [_link_row(TOILET_OLD, TOILET_DEVICE)]
    for states, registry in (([], {}), ([], {"entities": [], "devices": []})):
        result = reconcile_load_state_links(rows, states, registry, now=T0)
        assert result.rebindings == ()
        assert result.unresolved == ()


def test_idempotent_second_pass_after_applying_rebinding() -> None:
    rows = [_link_row(TOILET_OLD, TOILET_DEVICE)]
    registry = _registry(
        [{"entity_id": TOILET_NEW, "device_id": "d1"}],
        [{"id": "d1", "name": "Master Ensuite Bathroom Toilet Pot Lights"}],
    )
    states = [{"entity_id": TOILET_NEW}]
    first = reconcile_load_state_links(
        rows, states, registry, unlinked_event_entities={TOILET_NEW}, now=T0
    )
    assert len(first.rebindings) == 1
    new_rows = [_link_row(TOILET_NEW, TOILET_DEVICE)]
    second = reconcile_load_state_links(
        new_rows, states, registry, unlinked_event_entities={TOILET_NEW}, now=T0
    )
    assert second.rebindings == ()
    assert second.unresolved == ()


def test_declared_by_preserved_for_user_link() -> None:
    rows = [_link_row(TOILET_OLD, TOILET_DEVICE, declared_by="user")]
    registry = _registry(
        [{"entity_id": TOILET_NEW, "device_id": "d1"}],
        [{"id": "d1", "name": "Master Ensuite Bathroom Toilet Pot Lights"}],
    )
    result = reconcile_load_state_links(
        rows,
        [{"entity_id": TOILET_NEW}],
        registry,
        linked_entity_ids={TOILET_OLD},
        unlinked_event_entities={TOILET_NEW},
        now=T0,
    )
    assert [(r.new_entity_id, r.declared_by) for r in result.rebindings] == [
        (TOILET_NEW, "user")
    ]


# --------------------------------------------------------------------------- #
# Persistence: append-only, clamped interval, ha_entities row, idempotency.
# --------------------------------------------------------------------------- #


def test_repository_repoints_append_only_and_creates_ha_entity(tmp_path: Path) -> None:
    db = Database(tmp_path / "wm.db")
    try:
        entities = db.repos.entities
        start = T0 - timedelta(days=9)
        entities.add_entity_link(
            HaEntityLink(
                entity_id=TOILET_OLD,
                target_kind="device",
                target_id=TOILET_DEVICE,
                role="load_state",
                valid_from=start,
                declared_by="discovery",
            )
        )
        assert entities.repoint_open_entity_link(
            TOILET_OLD,
            TOILET_NEW,
            target_kind="device",
            target_id=TOILET_DEVICE,
            role="load_state",
            declared_by="discovery",
            at=T0,
            ha_device_id="5ad78d7485a23af7f4cce424cce8c5b3",
        ) is True
        old_links = entities.links_for_entity(TOILET_OLD)
        assert len(old_links) == 1
        assert old_links[0]["valid_until"] == T0.isoformat()
        new_open = entities.open_entity_links(TOILET_NEW)
        assert [(row["target_id"], row["role"], row["declared_by"]) for row in new_open] == [
            (TOILET_DEVICE, "load_state", "discovery")
        ]
        assert new_open[0]["valid_from"] == T0.isoformat()
        ha_entity = entities.get_ha_entity(TOILET_NEW)
        assert ha_entity is not None and ha_entity["domain"] == "light"
        assert ha_entity["ha_device_id"] == "5ad78d7485a23af7f4cce424cce8c5b3"
        # Idempotent replay: nothing new written, no duplicate open link.
        assert entities.repoint_open_entity_link(
            TOILET_OLD,
            TOILET_NEW,
            target_kind="device",
            target_id=TOILET_DEVICE,
            role="load_state",
            declared_by="discovery",
            at=T0,
        ) is False
        assert len(entities.open_entity_links(TOILET_NEW)) == 1
    finally:
        db.close()


def test_repository_clamps_minimum_one_microsecond_interval(tmp_path: Path) -> None:
    db = Database(tmp_path / "wm.db")
    try:
        entities = db.repos.entities
        # The old link began at exactly ``now``: valid_until must exceed it.
        entities.add_entity_link(
            HaEntityLink(
                entity_id=TOILET_OLD,
                target_kind="device",
                target_id=TOILET_DEVICE,
                role="load_state",
                valid_from=T0,
                declared_by="discovery",
            )
        )
        assert entities.repoint_open_entity_link(
            TOILET_OLD,
            TOILET_NEW,
            target_kind="device",
            target_id=TOILET_DEVICE,
            role="load_state",
            declared_by="discovery",
            at=T0,
        ) is True
        closed = entities.links_for_entity(TOILET_OLD)[0]
        assert closed["valid_until"] == (T0 + timedelta(microseconds=1)).isoformat()
        # The new link may start at the same instant as the closed one, and the
        # half-open interval means the old one is no longer valid at T0+2us.
        assert entities.open_entity_links(TOILET_NEW)[0]["valid_from"] == T0.isoformat()
        assert entities.links_for_entity(TOILET_OLD, at=T0 + timedelta(microseconds=2)) == []
    finally:
        db.close()


def test_repository_user_and_existing_ha_entity_are_preserved(tmp_path: Path) -> None:
    db = Database(tmp_path / "wm.db")
    try:
        entities = db.repos.entities
        from wattmosaic_engine.contracts import HaEntity

        existing = HaEntity(
            entity_id=TOILET_NEW,
            domain="light",
            ha_device_id="existing-device",
            first_seen=T0 - timedelta(days=1),
            last_seen=T0 - timedelta(days=1),
        )
        entities.upsert_ha_entity(existing)
        entities.add_entity_link(
            HaEntityLink(
                entity_id=TOILET_OLD,
                target_kind="device",
                target_id=TOILET_DEVICE,
                role="load_state",
                valid_from=T0 - timedelta(days=2),
                declared_by="user",
            )
        )
        assert entities.repoint_open_entity_link(
            TOILET_OLD,
            TOILET_NEW,
            target_kind="device",
            target_id=TOILET_DEVICE,
            role="load_state",
            declared_by="user",
            at=T0,
            ha_device_id="other-device",
        ) is True
        assert entities.open_entity_links(TOILET_NEW)[0]["declared_by"] == "user"
        row = entities.get_ha_entity(TOILET_NEW)
        assert row is not None
        assert row["ha_device_id"] == "existing-device"
        assert row["first_seen"] == (T0 - timedelta(days=1)).isoformat()
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# Runtime wiring: startup, system event, maintenance rate-limit/no-op.
# --------------------------------------------------------------------------- #


class _Source:
    def __init__(self, states: list[dict[str, Any]], registry: dict[str, Any]) -> None:
        self._states = states
        self._registries = registry
        self.snapshot_calls = 0
        self.registry_calls = 0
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
        return True


def _seed(db: Database, *, old_entity: str = TOILET_OLD, target: str = TOILET_DEVICE,
          declared_by: str = "discovery") -> None:
    entities = db.repos.entities
    entities.add_entity_link(
        HaEntityLink(
            entity_id=old_entity,
            target_kind="device",
            target_id=target,
            role="load_state",
            valid_from=T0 - timedelta(days=9),
            declared_by=declared_by,
        )
    )
    # The live symptom: the renamed entity's HA events arrive unlinked and are
    # eagerly persisted (ADR-0047).  That observation is what identifies which
    # live entity is the rename successor.
    db._conn.execute(  # noqa: SLF001
        "INSERT OR IGNORE INTO ha_events_v3(event_id, entity_id, observed_at, "
        "received_at, from_state, to_state, attributes_delta_json, linked, "
        "context_id, context_parent_id, context_user_id) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (
            f"hae-unlinked-{old_entity}",
            TOILET_NEW,
            "2026-12-31T04:56:10.760106Z",
            "2026-12-31T04:56:10.763426Z",
            "off",
            "on",
            json.dumps({"brightness": 255}),
            0,
            "ctx",
            None,
            None,
        ),
    )
    db._conn.commit()  # noqa: SLF001
    entities.upsert_endpoint(
        {
            "endpoint_id": "refoss_main_panel_lights_ct1",
            "kind": "ct",
            "entity_id": "sensor.media_room_lights_ct1_power",
            "display_name": "CT1",
            "scope": "circuit",
            "scope_status": "confirmed",
            "panel_id": "refoss_main_panel",
            "enabled": True,
            "created_at": T0 - timedelta(days=9),
        }
    )


def _core(tmp_path: Path) -> tuple[EngineCore, Database]:
    path = tmp_path / "wm.db"
    config = EngineConfig(database_path=str(path), ha_token="not-used")
    db = Database(path)
    return EngineCore(config, db, clock=lambda: T0), db


def _toilet_registry() -> dict[str, Any]:
    return _registry(
        [
            {"entity_id": TOILET_NEW, "unique_id": "100673398", "device_id": "5ad78d7485a23af7f4cce424cce8c5b3"},
            {"entity_id": "light.basement_bathroom_upper_jack_and_jill_toilet_pot_lights", "device_id": "c57"},
        ],
        [
            {"id": "5ad78d7485a23af7f4cce424cce8c5b3", "name": "Master Ensuite Bathroom Toilet Pot Lights"},
            {"id": "c57", "name": "Upper Jack and Jill Toilet Pot Lights"},
        ],
    )


def test_startup_reconciles_stale_load_state_link_and_logs_system_event(
    tmp_path: Path,
) -> None:
    core, db = _core(tmp_path)
    try:
        _seed(db)
        source = _Source(
            [
                {"entity_id": "sensor.media_room_lights_ct1_power"},
                {"entity_id": TOILET_NEW, "state": "on"},
            ],
            _toilet_registry(),
        )
        core.hasource = source  # type: ignore[assignment]
        asyncio.run(core.start(start_loops=False))
        entities = db.repos.entities
        assert entities.open_entity_links(TOILET_OLD) == []
        assert [(row["target_id"], row["role"], row["declared_by"]) for row in entities.open_entity_links(TOILET_NEW)] == [
            (TOILET_DEVICE, "load_state", "discovery")
        ]
        assert entities.get_ha_entity(TOILET_NEW) is not None
        events = db._conn.execute(  # noqa: SLF001
            "SELECT category, message, details_json FROM system_events "
            "WHERE category = 'discovery' ORDER BY id DESC"
        ).fetchall()
        assert events
        assert events[0][1] == "load_state entity links reconciled after HA rename"
        details = json.loads(events[0][2])
        assert details["reconciled"] == 1
    finally:
        db.close()


def test_maintenance_is_rate_limited_and_zero_rpc_when_all_present(
    tmp_path: Path,
) -> None:
    core, db = _core(tmp_path)
    try:
        _seed(db)
        source = _Source(
            [{"entity_id": "sensor.media_room_lights_ct1_power"}, {"entity_id": TOILET_NEW}],
            _toilet_registry(),
        )
        core.hasource = source  # type: ignore[assignment]
        core._last_link_reconcile_attempt = -1e12  # noqa: SLF001
        first = asyncio.run(core.maybe_reconcile_load_state_links())
        assert first is not None and first["reconciled"] == 1
        calls_after_first = source.snapshot_calls

        # Every open link is now present in the cache: zero RPC, cheap no-op.
        source._states_cache = [  # type: ignore[attr-defined]
            {"entity_id": link["entity_id"]} for link in db.repos.entities.links()
            if link["valid_until"] is None
        ]
        reg_before = source.registry_calls
        core._last_link_reconcile_attempt = -1e12  # noqa: SLF001
        result = asyncio.run(core._reconcile_load_state_links())  # noqa: SLF001
        assert result["reconciled"] == 0
        assert source.snapshot_calls == calls_after_first
        assert source.registry_calls == reg_before

        # A stale cache entry is rate-limited after a recent attempt.
        source._states_cache = [{"entity_id": "sensor.media_room_lights_ct1_power"}]  # type: ignore[attr-defined]
        source._registries_cache = {}  # type: ignore[attr-defined]
        core._last_link_reconcile_attempt = 1e12  # noqa: SLF001
        assert asyncio.run(core.maybe_reconcile_load_state_links()) is None
        assert source.snapshot_calls == calls_after_first
    finally:
        db.close()


def test_runtime_without_repository_is_a_safe_noop() -> None:
    core = object.__new__(EngineCore)
    core._stopping = False
    core.db = type("_DB", (), {})()  # no repos attribute at all
    assert asyncio.run(core.maybe_reconcile_load_state_links()) is None
    result = asyncio.run(core._reconcile_load_state_links())  # noqa: SLF001
    assert result["reconciled"] == 0


def test_eleven_stale_links_fixture_reconciles_only_determinable(
    tmp_path: Path,
) -> None:
    """Only the determinable renamed links reconcile; ambiguous/no-successor stay."""
    core, db = _core(tmp_path)
    try:
        entities = db.repos.entities
        stale = {
            TOILET_OLD: TOILET_DEVICE,
            "light.master_bedroom_closet_master_bedroom_closet_main_lights": "dev_auto_master_bedroom_closet_main_lights",
            "light.upstairs_hallway_upstairs_hallway_strip_light": "dev_auto_upstairs_hallway_strip_light",
            "binary_sensor.boiler_burner_flame": "dev_auto_boiler_burner_flame",
            "switch.fan_socket_1": "dev_auto_fan_socket_1",
        }
        for old, target in stale.items():
            entities.add_entity_link(
                HaEntityLink(
                    entity_id=old,
                    target_kind="device",
                    target_id=target,
                    role="load_state",
                    valid_from=T0 - timedelta(days=9),
                    declared_by="discovery",
                )
            )
        registry = _toilet_registry()
        live_entities = {
            TOILET_NEW,
            # A truly renamed closet entity matches via device-name tokens.
            "light.master_bedroom_closet_master_bedroom_closet_light",
            # The upstairs hallway strip was renamed light -> lights.
            "light.upstairs_hallway_upstairs_hallway_strip_lights",
        }
        devices = [
            {"id": "d-closet", "name": "Master Bedroom Closet Light"},
            {"id": "d-strip", "name": "Upstairs Hallway Strip Lights"},
        ]
        for entity_id in live_entities:
            reg = {"entity_id": entity_id, "device_id": "d-x"}
            if entity_id == "light.master_bedroom_closet_master_bedroom_closet_light":
                reg["device_id"] = "d-closet"
            if entity_id.startswith("light.upstairs_hallway"):
                reg["device_id"] = "d-strip"
            registry["entities"].append(reg)
        registry["devices"].extend(devices)
        states = [{"entity_id": e} for e in live_entities]
        result = reconcile_load_state_links(
            [_link_row(old, t) for old, t in stale.items()],
            states,
            registry,
            linked_entity_ids=set(stale),
            unlinked_event_entities={
                TOILET_NEW,
                "light.master_bedroom_closet_master_bedroom_closet_light",
                "light.upstairs_hallway_upstairs_hallway_strip_lights",
            },
            now=T0,
        )
        rebound = {r.old_entity_id: r.new_entity_id for r in result.rebindings}
        assert rebound == {
            TOILET_OLD: TOILET_NEW,
            "light.master_bedroom_closet_master_bedroom_closet_main_lights":
                "light.master_bedroom_closet_master_bedroom_closet_light",
            "light.upstairs_hallway_upstairs_hallway_strip_light":
                "light.upstairs_hallway_upstairs_hallway_strip_lights",
        }
        unresolved = {u.entity_id: u.reason for u in result.unresolved}
        assert unresolved == {
            "binary_sensor.boiler_burner_flame": "no_candidate",
            "switch.fan_socket_1": "no_candidate",
        }
    finally:
        db.close()


def test_end_to_end_unlinked_ha_event_becomes_linked_and_resolves_subject(
    tmp_path: Path,
) -> None:
    """After startup reconciliation, a live HA event resolves via ``_ha_subjects``."""
    core, db = _core(tmp_path)
    try:
        _seed(db)
        source = _Source(
            [{"entity_id": "sensor.media_room_lights_ct1_power"}, {"entity_id": TOILET_NEW}],
            _toilet_registry(),
        )
        core.hasource = source  # type: ignore[assignment]
        asyncio.run(core.start(start_loops=False))
        now = datetime(2026, 12, 31, 5, 30, 0, tzinfo=UTC)
        links = db.repos.entities.links_for_entity(TOILET_NEW, now)
        assert [(row["target_kind"], row["target_id"], row["role"]) for row in links] == [
            ("device", TOILET_DEVICE, "load_state")
        ]
        assert db.repos.entities.links_for_entity(TOILET_OLD, now) == []

        # _ha_subjects resolves the live renamed entity to the toilet device.
        from wattmosaic_engine.contracts import (
            EventGroup,
            EventGroupStatus,
            HAEvent,
            SubEvent,
            SubEventKind,
            VersionTriple,
        )

        event = HAEvent.make(
            entity_id=TOILET_NEW,
            observed_at=now,
            received_at=now,
            from_state="off",
            to_state="on",
            linked=False,
        )
        group = EventGroup(
            group_id="grp-e2e-dev56",
            revision=1,
            status=EventGroupStatus.CONFIRMED,
            opened_at=now,
            closed_at=now,
            sub_events=[
                SubEvent(
                    sub_event_id="sub-e2e-dev56",
                    kind=SubEventKind.HA_STATE,
                    ref={"kind": "ha_event", "id": event.event_id},
                    observed_at=now,
                    timestamp_uncertainty_s=0.0,
                )
            ],
            reader_deltas=[],
            versions=VersionTriple(
                topology_version_id="t",
                mapping_version_id="m",
                model_set_id="s",
            ),
        )
        bundle = {
            event.event_id: event,
        }
        core._bundle_ha_events = lambda _group: bundle  # type: ignore[method-assign]
        subjects = core._ha_subjects(group)  # noqa: SLF001
        assert subjects[event.event_id] == (("device", TOILET_DEVICE),)
    finally:
        db.close()

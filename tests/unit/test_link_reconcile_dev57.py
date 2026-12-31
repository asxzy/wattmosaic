"""dev.57: safer rename matcher + repair of mis-linked live ``load_state`` links.

Live dev.56 regression: a mass unlinked state burst marked nearly every light
"observed", so containment/token overlap let 4 links land on the wrong room
(device stored name vs live registry device name).  The matcher now treats the
device's own stored name as decisive evidence, requires observed evidence to
also be a name match (no containment path), ignores burst-sized observed sets,
and a repair pass repoints already-live links whose live entity name disagrees
with the device name when exactly one exact-name live entity exists.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from wattmosaic_engine.config.settings import EngineConfig
from wattmosaic_engine.contracts import HaEntityLink, PhysicalDevice
from wattmosaic_engine.ingestion.link_reconcile import (
    reconcile_load_state_links,
    repair_mismatched_load_state_links,
)
from wattmosaic_engine.main import EngineCore
from wattmosaic_engine.storage.database import Database

T0 = datetime(2026, 12, 31, 6, 5, 0, tzinfo=UTC)

TOILET_DEVICE = "dev_auto_basement_bathroom_basement_bathroom_toilet_pot_lights"
TOILET_OLD = "light.basement_bathroom_basement_bathroom_toilet_pot_lights"
TOILET_NEW = "light.basement_bathroom_master_ensuite_bathroom_toilet_pot_lights"

# The four dev.56 live mis-links (device_id -> stored device name, wrong live
# entity, correct live entity).
LIVE_REGRESSIONS = {
    "dev_auto_downstairs_hallway_basement_hallway_pot_lights": (
        "Downstairs Hallway Lights",
        "light.downstairs_hallway_basement_hallway_pot_lights",
        "light.gym_upstairs_hallway_east_pot_lights",
        "light.downstairs_hallway_downstairs_hallway_lights",
    ),
    "dev_auto_gym_gym_pot_lights": (
        "Upstairs Hallway East Pot Lights",
        "light.gym_gym_pot_lights",
        "light.nook_nook_pot_lights",
        "light.gym_upstairs_hallway_east_pot_lights",
    ),
    "dev_auto_master_ensuite_bathroom_master_ensuite_bathroom_main_lights": (
        "Master Ensuite Bathroom Pot Lights",
        "light.master_ensuite_bathroom_master_ensuite_bathroom_main_lights",
        "light.master_ensuite_master_ensuite_bathroom_vanity_lights",
        "light.master_ensuite_master_ensuite_bathroom_pot_lights",
    ),
    "dev_auto_master_ensuite_bathroom_master_ensuite_bathroom_strip_lights": (
        "Master Ensuite Bathroom Strip Lights",
        "light.master_ensuite_bathroom_master_ensuite_bathroom_strip_lights",
        "light.hallway_hallway_bathroom_strip_light",
        "light.master_ensuite_master_ensuite_bathroom_strip_lights",
    ),
}

# Live registry lights (entity_id -> live registry device name).
LIVE_ENTITIES: dict[str, str] = {
    "light.downstairs_hallway_downstairs_hallway_lights": "Downstairs Hallway Lights",
    "light.downstairs_hallway_downstairs_hallway_bedroom_pot_lights": "Downstairs Hallway Bedroom Pot Lights",
    "light.gym_upstairs_hallway_east_pot_lights": "Upstairs Hallway East Pot Lights",
    "light.gym_gym_pot_lights_2": "Gym Pot Lights",
    "light.nook_nook_pot_lights": "Nook Pot Lights",
    "light.master_ensuite_master_ensuite_bathroom_vanity_lights": "Master Ensuite Bathroom Vanity Lights",
    "light.master_ensuite_master_ensuite_bathroom_pot_lights": "Master Ensuite Bathroom Pot Lights",
    "light.master_ensuite_master_ensuite_bathroom_strip_lights": "Master Ensuite Bathroom Strip Lights",
    "light.master_ensuite_master_ensuite_bathroom_strip_light": "Master Ensuite Bathroom Strip light",
    "light.master_ensuite_master_ensuite_bathroom_shower_pot_lights": "Master Ensuite Bathroom Shower Pot Lights",
    "light.master_ensuite_master_ensuite_bathroom_tub_pot_lights": "Master Ensuite Bathroom Tub Pot Lights",
    "light.hallway_hallway_bathroom_strip_light": "Hallway Bathroom Strip Light",
    "light.basement_bathroom_master_ensuite_bathroom_toilet_pot_lights": "Master Ensuite Bathroom Toilet Pot Lights",
    "light.basement_bathroom_upper_jack_and_jill_toilet_pot_lights": "Upper Jack and Jill Toilet Pot Lights",
}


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


def _live_fixture() -> tuple[list[dict[str, Any]], dict[str, Any]]:
    entities = []
    devices = []
    states = []
    for index, (entity_id, device_name) in enumerate(sorted(LIVE_ENTITIES.items())):
        device_id = f"hadev-{index}"
        entities.append(
            {
                "entity_id": entity_id,
                "unique_id": f"u-{index}",
                "platform": "lutron_caseta",
                "device_id": device_id,
                "name": None,
                "original_name": "",
            }
        )
        devices.append({"id": device_id, "name": device_name})
        states.append(
            {
                "entity_id": entity_id,
                "state": "on",
                "attributes": {"friendly_name": device_name},
            }
        )
    return states, {"entities": entities, "devices": devices}


def _device_names() -> dict[str, str]:
    names = {device: spec[0] for device, spec in LIVE_REGRESSIONS.items()}
    names[TOILET_DEVICE] = "Master Ensuite Bathroom Toilet Pot Lights"
    names["dev_auto_basement_laundry_basement_dock_mop_drying"] = (
        "Basement Laundry Dock Mop Drying"
    )
    return names


# --------------------------------------------------------------------------- #
# Pure matcher: exact device name is decisive.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("device_id", sorted(LIVE_REGRESSIONS))
def test_exact_device_name_wins_over_observed_token_overlap(device_id: str) -> None:
    device_name, old_entity, wrong, correct = LIVE_REGRESSIONS[device_id]
    states, registry = _live_fixture()
    observed = {
        wrong,
        "light.nook_nook_pot_lights",
        "light.hallway_hallway_bathroom_strip_light",
        "light.master_ensuite_master_ensuite_bathroom_vanity_lights",
        "light.gym_upstairs_hallway_east_pot_lights",
    }
    result = reconcile_load_state_links(
        [_link_row(old_entity, device_id)],
        states,
        registry,
        linked_entity_ids={old_entity},
        unlinked_event_entities=observed,
        device_names=_device_names(),
        now=T0,
    )
    assert [(r.new_entity_id, r.target_id) for r in result.rebindings] == [
        (correct, device_id)
    ]
    assert result.rebindings[0].new_entity_id != wrong
    assert result.unresolved == ()


def test_strip_plural_exact_device_name_beats_singular_lookalike() -> None:
    device_id = "dev_auto_master_ensuite_bathroom_master_ensuite_bathroom_strip_lights"
    _name, old_entity, wrong, correct = LIVE_REGRESSIONS[device_id]
    states, registry = _live_fixture()
    result = reconcile_load_state_links(
        [_link_row(old_entity, device_id)],
        states,
        registry,
        linked_entity_ids={old_entity},
        unlinked_event_entities={correct, wrong},
        device_names=_device_names(),
        now=T0,
    )
    assert [r.new_entity_id for r in result.rebindings] == [correct]


def test_observed_burst_over_twenty_does_not_mark_observed() -> None:
    rows = [_link_row(TOILET_OLD, TOILET_DEVICE)]
    states, registry = _live_fixture()
    # 25 unlinked entities in the watcher window: burst/relogin noise.
    observed = set(LIVE_ENTITIES) | {f"light.burst_{i}" for i in range(25)}
    result = reconcile_load_state_links(
        rows,
        states,
        registry,
        linked_entity_ids={TOILET_OLD},
        unlinked_event_entities=observed,
        now=T0,
    )
    assert result.rebindings == ()
    assert [(u.entity_id, u.reason) for u in result.unresolved] == [
        (TOILET_OLD, "no_candidate")
    ]


def test_toggle_observed_evidence_accepted_with_name_jaccard_at_least_0_6() -> None:
    rows = [_link_row(TOILET_OLD, TOILET_DEVICE)]
    states, registry = _live_fixture()
    result = reconcile_load_state_links(
        rows,
        states,
        registry,
        linked_entity_ids={TOILET_OLD},
        unlinked_event_entities={TOILET_NEW},
        now=T0,
    )
    assert [r.new_entity_id for r in result.rebindings] == [TOILET_NEW]


def test_containment_only_observation_is_rejected() -> None:
    """Containment 1.0, Jaccard 0.5 (< 0.6): observed alone is not enough."""
    rows = [_link_row("light.kitchen_pot_lights", "dev_auto_kitchen_pot_lights")]
    candidate = "light.kitchen_kitchen_pot_lights_zone_north_lamp"
    registry = {
        "entities": [{"entity_id": candidate, "device_id": "d1"}],
        "devices": [{"id": "d1", "name": "Kitchen Pot Lights Zone North Lamp"}],
    }
    states = [
        {
            "entity_id": candidate,
            "attributes": {"friendly_name": "Kitchen Pot Lights Zone North Lamp"},
        }
    ]
    result = reconcile_load_state_links(
        rows,
        states,
        registry,
        linked_entity_ids={"light.kitchen_pot_lights"},
        unlinked_event_entities={candidate},
        now=T0,
    )
    assert result.rebindings == ()
    assert [(u.entity_id, u.reason) for u in result.unresolved] == [
        ("light.kitchen_pot_lights", "no_candidate")
    ]


def test_ambiguous_exact_device_name_tie_stays_untouched() -> None:
    rows = [_link_row("light.kitchen_pot_lights", "dev_auto_kitchen_pot_lights")]
    registry = {
        "entities": [
            {"entity_id": "light.kitchen_kitchen_pot_lights_a", "device_id": "d1"},
            {"entity_id": "light.kitchen_kitchen_pot_lights_b", "device_id": "d2"},
        ],
        "devices": [
            {"id": "d1", "name": "Kitchen Pot Lights"},
            {"id": "d2", "name": "Kitchen Pot Lights"},
        ],
    }
    states = [
        {"entity_id": "light.kitchen_kitchen_pot_lights_a",
         "attributes": {"friendly_name": "Kitchen Pot Lights"}},
        {"entity_id": "light.kitchen_kitchen_pot_lights_b",
         "attributes": {"friendly_name": "Kitchen Pot Lights"}},
    ]
    result = reconcile_load_state_links(
        rows,
        states,
        registry,
        unlinked_event_entities={
            "light.kitchen_kitchen_pot_lights_a",
            "light.kitchen_kitchen_pot_lights_b",
        },
        device_names={"dev_auto_kitchen_pot_lights": "Kitchen Pot Lights"},
        now=T0,
    )
    assert result.rebindings == ()
    assert [(u.entity_id, u.reason) for u in result.unresolved] == [
        ("light.kitchen_pot_lights", "ambiguous_candidate")
    ]


def test_no_exact_name_and_no_observation_stays_untouched() -> None:
    rows = [_link_row(TOILET_OLD, TOILET_DEVICE)]
    states, registry = _live_fixture()
    result = reconcile_load_state_links(
        rows,
        states,
        registry,
        linked_entity_ids={TOILET_OLD},
        device_names={TOILET_DEVICE: "Master Ensuite Bathroom Sauna Pot Lights"},
        now=T0,
    )
    assert result.rebindings == ()
    assert [(u.entity_id, u.reason) for u in result.unresolved] == [
        (TOILET_OLD, "no_candidate")
    ]


def test_toilet_rename_still_reconciles_with_device_name() -> None:
    rows = [_link_row(TOILET_OLD, TOILET_DEVICE)]
    states, registry = _live_fixture()
    result = reconcile_load_state_links(
        rows,
        states,
        registry,
        linked_entity_ids={TOILET_OLD},
        unlinked_event_entities={TOILET_NEW},
        device_names={TOILET_DEVICE: "Master Ensuite Bathroom Toilet Pot Lights"},
        now=T0,
    )
    assert [r.new_entity_id for r in result.rebindings] == [TOILET_NEW]


# --------------------------------------------------------------------------- #
# Evidence: unlinked event entities require a real on<->off toggle.
# --------------------------------------------------------------------------- #


def test_unlinked_event_entities_excludes_non_toggle_burst(tmp_path: Path) -> None:
    db = Database(tmp_path / "wm.db")
    try:
        rows = []
        for index in range(25):
            rows.append(
                (f"burst-{index}", f"light.burst_{index}", "on", "on")
            )
            rows.append(
                (f"unavail-{index}", f"light.burst_{index}", "unavailable", "on")
            )
        rows.append(("toggle-on", "light.real_toggle", "off", "on"))
        rows.append(("toggle-off", "light.other_toggle", "on", "off"))
        rows.append(("off-off", "light.not_toggle", "off", "off"))
        for event_id, entity_id, before, after in rows:
            db._conn.execute(  # noqa: SLF001
                "INSERT OR IGNORE INTO ha_events_v3(event_id, entity_id, observed_at, "
                "received_at, from_state, to_state, attributes_delta_json, linked, "
                "context_id, context_parent_id, context_user_id) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (
                    event_id,
                    entity_id,
                    "2026-12-31T05:11:26.000000Z",
                    "2026-12-31T05:11:26.000000Z",
                    before,
                    after,
                    "{}",
                    0,
                    "ctx",
                    None,
                    None,
                ),
            )
        db._conn.commit()  # noqa: SLF001
        found = set(db.repos.evidence.unlinked_ha_event_entities())
        assert found == {"light.real_toggle", "light.other_toggle"}
        assert "light.not_toggle" not in found
        assert "light.burst_0" not in found
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# Repair pass: pure helper.
# --------------------------------------------------------------------------- #


def _wrong_live_rows() -> list[dict[str, Any]]:
    rows = []
    for device_id, (_name, _old, wrong, _correct) in LIVE_REGRESSIONS.items():
        rows.append(_link_row(wrong, device_id))
    return rows


def test_repair_repoints_four_live_wrong_links() -> None:
    states, registry = _live_fixture()
    rows = _wrong_live_rows()
    linked = {row["entity_id"] for row in rows}
    result = repair_mismatched_load_state_links(
        rows,
        states,
        registry,
        device_names=_device_names(),
        linked_entity_ids=linked,
        now=T0,
    )
    got = {(r.old_entity_id, r.new_entity_id, r.target_id) for r in result.rebindings}
    expected = {
        (wrong, correct, device_id)
        for device_id, (_n, _o, wrong, correct) in LIVE_REGRESSIONS.items()
    }
    assert got == expected
    assert result.unresolved == ()


def test_repair_leaves_correct_links_and_toilet_untouched() -> None:
    states, registry = _live_fixture()
    states.append(
        {
            "entity_id": "binary_sensor.basement_laundry_basement_dock_mop_drying",
            "state": "off",
            "attributes": {"friendly_name": "Basement Laundry Dock Mop Drying"},
        }
    )
    registry["entities"].append(
        {
            "entity_id": "binary_sensor.basement_laundry_basement_dock_mop_drying",
            "device_id": "hadev-laundry",
        }
    )
    registry["devices"].append(
        {"id": "hadev-laundry", "name": "Basement Laundry Dock Mop Drying"}
    )
    rows = [
        _link_row(TOILET_NEW, TOILET_DEVICE),
        _link_row(
            "binary_sensor.basement_laundry_basement_dock_mop_drying",
            "dev_auto_basement_laundry_basement_dock_mop_drying",
        ),
    ]
    result = repair_mismatched_load_state_links(
        rows,
        states,
        registry,
        device_names=_device_names(),
        linked_entity_ids={r["entity_id"] for r in rows},
        now=T0,
    )
    assert result.rebindings == ()
    assert result.unresolved == ()


def test_repair_ambiguous_and_missing_exact_match_unresolved() -> None:
    device_id = "dev_auto_kitchen_pot_lights"
    registry = {
        "entities": [
            {"entity_id": "light.kitchen_kitchen_pot_lights_a", "device_id": "d1"},
            {"entity_id": "light.kitchen_kitchen_pot_lights_b", "device_id": "d2"},
            {"entity_id": "light.kitchen_kitchen_pendant", "device_id": "d3"},
            {"entity_id": "light.kitchen_kitchen_wall_light", "device_id": "d4"},
        ],
        "devices": [
            {"id": "d1", "name": "Kitchen Pot Lights"},
            {"id": "d2", "name": "Kitchen Pot Lights"},
            {"id": "d3", "name": "Kitchen Pendant"},
            {"id": "d4", "name": "Kitchen Wall Light"},
        ],
    }
    states = [
        {"entity_id": e["entity_id"], "attributes": {}}
        for e in registry["entities"]
    ]
    # Two exact candidates for one device -> ambiguous.
    amb = repair_mismatched_load_state_links(
        [_link_row("light.kitchen_kitchen_pendant", device_id)],
        states,
        registry,
        device_names={device_id: "Kitchen Pot Lights"},
        linked_entity_ids={"light.kitchen_kitchen_pendant"},
        now=T0,
    )
    assert amb.rebindings == ()
    assert [(u.entity_id, u.reason) for u in amb.unresolved] == [
        ("light.kitchen_kitchen_pendant", "ambiguous_candidate")
    ]
    # No live exact-name candidate -> unresolved, untouched.
    missing = repair_mismatched_load_state_links(
        [_link_row("light.kitchen_kitchen_wall_light", device_id)],
        states,
        registry,
        device_names={device_id: "Kitchen Sauna Lights"},
        linked_entity_ids={"light.kitchen_kitchen_wall_light"},
        now=T0,
    )
    assert missing.rebindings == ()
    assert [(u.entity_id, u.reason) for u in missing.unresolved] == [
        ("light.kitchen_kitchen_wall_light", "name_mismatch_no_successor")
    ]


def test_repair_does_not_steal_correctly_linked_candidate() -> None:
    states, registry = _live_fixture()
    device_id = "dev_auto_downstairs_hallway_basement_hallway_pot_lights"
    _n, _o, wrong, correct = LIVE_REGRESSIONS[device_id]
    rows = [
        _link_row(wrong, device_id),
        _link_row(correct, "dev_auto_some_other_correct_device"),
    ]
    states.append(
        {
            "entity_id": correct,
            "attributes": {"friendly_name": "Downstairs Hallway Lights"},
        }
    )
    result = repair_mismatched_load_state_links(
        rows,
        states,
        registry,
        device_names={device_id: "Downstairs Hallway Lights"},
        linked_entity_ids={wrong, correct},
        now=T0,
    )
    assert result.rebindings == ()
    assert [(u.entity_id, u.reason) for u in result.unresolved] == [
        (wrong, "name_mismatch_no_successor")
    ]


# --------------------------------------------------------------------------- #
# Runtime wiring: repair, append-only persistence, system event, idempotency.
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


def _seed_live_db(db: Database, *, seed_toilet_live: bool = True) -> None:
    entities = db.repos.entities
    names = _device_names()
    for device_id in LIVE_REGRESSIONS:
        entities.upsert_device(
            PhysicalDevice(
                device_id=device_id,
                name=names[device_id],
                origin="ha_device",
                created_at=T0 - timedelta(days=9),
            )
        )
    entities.upsert_device(
        PhysicalDevice(
            device_id=TOILET_DEVICE,
            name="Master Ensuite Bathroom Toilet Pot Lights",
            origin="ha_device",
            created_at=T0 - timedelta(days=9),
        )
    )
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
    for index, row in enumerate(_wrong_live_rows()):
        entities.add_entity_link(
            HaEntityLink(
                entity_id=row["entity_id"],
                target_kind="device",
                target_id=row["target_id"],
                role="load_state",
                valid_from=T0 - timedelta(days=9),
                declared_by="user" if index == 0 else "discovery",
            )
        )
    if seed_toilet_live:
        entities.add_entity_link(
            HaEntityLink(
                entity_id=TOILET_NEW,
                target_kind="device",
                target_id=TOILET_DEVICE,
                role="load_state",
                valid_from=T0 - timedelta(days=9),
                declared_by="discovery",
            )
        )


def _core(tmp_path: Path) -> tuple[EngineCore, Database]:
    path = tmp_path / "wm.db"
    config = EngineConfig(database_path=str(path), ha_token="not-used")
    db = Database(path)
    return EngineCore(config, db, clock=lambda: T0), db


def test_startup_repairs_live_wrong_links_append_only_and_logs_event(
    tmp_path: Path,
) -> None:
    core, db = _core(tmp_path)
    try:
        _seed_live_db(db)
        states, registry = _live_fixture()
        states.append({"entity_id": "sensor.media_room_lights_ct1_power"})
        core.hasource = _Source(states, registry)  # type: ignore[assignment]
        asyncio.run(core.start(start_loops=False))
        entities = db.repos.entities
        for index, (device_id, (_name, _old, wrong, correct)) in enumerate(
            LIVE_REGRESSIONS.items()
        ):
            old_rows = [
                row for row in entities.links_for_entity(wrong)
                if row["target_id"] == device_id
            ]
            assert len(old_rows) == 1
            assert old_rows[0]["valid_until"] == T0.isoformat()
            new_open = [
                r for r in entities.open_entity_links(correct)
                if r["target_id"] == device_id
            ]
            assert [(r["target_id"], r["role"]) for r in new_open] == [
                (device_id, "load_state")
            ]
            expected_declared = "user" if index == 0 else "discovery"
            assert new_open[0]["declared_by"] == expected_declared
            assert entities.get_ha_entity(correct) is not None
        # Toilet stayed where it was; no new link rows for it.
        assert [r["target_id"] for r in entities.open_entity_links(TOILET_NEW)] == [
            TOILET_DEVICE
        ]
        assert len(entities.links_for_entity(TOILET_NEW)) == 1
        events = db._conn.execute(  # noqa: SLF001
            "SELECT category, message, details_json FROM system_events "
            "WHERE category = 'discovery' ORDER BY id DESC"
        ).fetchall()
        assert events
        assert events[0][1] == "load_state entity links reconciled after HA rename"
        details = json.loads(events[0][2])
        assert details["reconciled"] == 4

        # Idempotent second pass: nothing written, no new system event.
        count_events = db._conn.execute(  # noqa: SLF001
            "SELECT COUNT(*) FROM system_events WHERE category = 'discovery'"
        ).fetchone()[0]
        link_count = db._conn.execute(  # noqa: SLF001
            "SELECT COUNT(*) FROM ha_entity_links"
        ).fetchone()[0]
        core._last_link_reconcile_attempt = -1e12  # noqa: SLF001
        second = asyncio.run(core._reconcile_load_state_links())  # noqa: SLF001
        assert second["reconciled"] == 0
        assert (
            db._conn.execute(  # noqa: SLF001
                "SELECT COUNT(*) FROM system_events WHERE category = 'discovery'"
            ).fetchone()[0]
            == count_events
        )
        assert (
            db._conn.execute(  # noqa: SLF001
                "SELECT COUNT(*) FROM ha_entity_links"
            ).fetchone()[0]
            == link_count
        )
    finally:
        db.close()


def test_startup_quick_path_detects_name_mismatch_then_noop_zero_rpc(
    tmp_path: Path,
) -> None:
    core, db = _core(tmp_path)
    try:
        _seed_live_db(db)
        states, registry = _live_fixture()
        states.append({"entity_id": "sensor.media_room_lights_ct1_power"})
        source = _Source(states, registry)
        core.hasource = source  # type: ignore[assignment]
        # All entities are present in cache, but names mismatch -> must not
        # take the cheap no-op path.
        assert core._all_load_state_links_present_in_cache(  # noqa: SLF001
            core._load_state_link_rows()  # noqa: SLF001
        ) is False
        core._last_link_reconcile_attempt = -1e12  # noqa: SLF001
        result = asyncio.run(core.maybe_reconcile_load_state_links())
        assert result is not None and result["reconciled"] == 4
        calls = source.snapshot_calls
        # Now cache (rebuilt from live states) names match: zero-RPC no-op.
        source._states_cache = list(states)  # type: ignore[attr-defined]
        source._registries_cache = registry  # type: ignore[attr-defined]
        core._last_link_reconcile_attempt = -1e12  # noqa: SLF001
        again = asyncio.run(core._reconcile_load_state_links())  # noqa: SLF001
        assert again["reconciled"] == 0
        assert source.snapshot_calls == calls
    finally:
        db.close()


# The 11 stale mapped devices from the dev.56 live audit (old entity -> device).
STALE_ELEVEN = {
    TOILET_OLD: TOILET_DEVICE,
    "light.master_bedroom_closet_master_bedroom_closet_main_lights":
        "dev_auto_master_bedroom_closet_master_bedroom_closet_main_lights",
    "light.upstairs_hallway_upstairs_hallway_strip_light":
        "dev_auto_upstairs_hallway_upstairs_hallway_strip_light",
    "light.master_bedroom_master_bedroom_main_lights":
        "dev_auto_master_bedroom_master_bedroom_main_lights",
    "light.master_ensuite_bathroom_master_ensuite_bathroom_vanity_lights":
        "dev_auto_master_ensuite_bathroom_master_ensuite_bathroom_vanity_lights",
    "light.north_west_bedroom_north_west_bedroom_main_lights":
        "dev_auto_north_west_bedroom_north_west_bedroom_main_lights",
    "binary_sensor.boiler_burner_flame": "dev_auto_boiler_burner_flame",
    "switch.fan_socket_1": "dev_auto_fan_socket_1",
    "switch.hrv_upper_socket_1": "dev_auto_hrv_upper_socket_1",
    "switch.hrv_lower_socket_1": "dev_auto_hrv_lower_socket_1",
    "light.unknown_model_40a6a7": "dev_auto_unknown_model_40a6a7",
}


def test_eleven_device_stale_fixture_keeps_toilet_after_repair(tmp_path: Path) -> None:
    """The stale-pass toilet reconciliation survives the repair pass."""
    core, db = _core(tmp_path)
    try:
        _seed_live_db(db, seed_toilet_live=False)
        entities = db.repos.entities
        # The stale-pass, pre-dev.56 state: 11 stale links, never the toilet
        # live link (the toilet still points at the old renamed entity id).
        for old, target in STALE_ELEVEN.items():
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
        # A live rename with an unlinked toggle is the stale-pass case.
        entities.upsert_device(
            PhysicalDevice(
                device_id="dev_auto_upstairs_hallway_upstairs_hallway_strip_light",
                name="Upstairs Hallway Strip Lights",
                origin="ha_device",
                created_at=T0 - timedelta(days=9),
            )
        )
        # Seed a toggle for the toilet rename old entity -> new entity.
        db._conn.execute(  # noqa: SLF001
            "INSERT OR IGNORE INTO ha_events_v3(event_id, entity_id, observed_at, "
            "received_at, from_state, to_state, attributes_delta_json, linked, "
            "context_id, context_parent_id, context_user_id) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (
                "hae-toilet-toggle",
                TOILET_NEW,
                "2026-12-31T04:56:10.760106Z",
                "2026-12-31T04:56:10.763426Z",
                "off",
                "on",
                "{}",
                0,
                "ctx",
                None,
                None,
            ),
        )
        db._conn.commit()  # noqa: SLF001
        states, registry = _live_fixture()
        states.append({"entity_id": "sensor.media_room_lights_ct1_power"})
        core.hasource = _Source(states, registry)  # type: ignore[assignment]
        asyncio.run(core.start(start_loops=False))
        # Toilet is linked to the reconciled live entity and untouched by repair.
        assert [
            r["target_id"] for r in entities.open_entity_links(TOILET_NEW)
        ] == [TOILET_DEVICE]
        assert entities.open_entity_links(TOILET_OLD) == []
        # The 4 live wrong links were repaired.
        for device_id, (_n, _o, _wrong, correct) in LIVE_REGRESSIONS.items():
            assert [r["target_id"] for r in entities.open_entity_links(correct)] == [
                device_id
            ]
    finally:
        db.close()

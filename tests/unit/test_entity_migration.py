"""Entity-id migration must preserve long-term statistics.

Renaming a translated entity name silently changes the ``entity_id`` Home
Assistant derives, and an existing install keeps the old registry entry.  The
recorder migrates statistics only on an explicit ``async_update_entity`` rename;
deleting and re-creating leaves the old series behind.

These tests pin the *decision* (which entities to rename and which to leave
alone), which is the part that can silently orphan a year of energy history.
"""

from __future__ import annotations

import enum
import importlib
import importlib.util
import logging
import sys
import types
from pathlib import Path
from typing import Any

import pytest

PACKAGE_DIR = Path(__file__).resolve().parents[2] / "custom_components" / "wattmosaic"
PACKAGE_NAME = "wm_entity_migration_under_test"


def _load_package() -> types.ModuleType:
    if PACKAGE_NAME in sys.modules:
        return sys.modules[PACKAGE_NAME]
    spec = importlib.util.spec_from_file_location(
        PACKAGE_NAME,
        PACKAGE_DIR / "__init__.py",
        submodule_search_locations=[str(PACKAGE_DIR)],
    )
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    # Do not exec the spec: that would import homeassistant.
    module.__path__ = [str(PACKAGE_DIR)]  # type: ignore[attr-defined]
    sys.modules[PACKAGE_NAME] = module
    return module


_load_package()
migration = importlib.import_module(f"{PACKAGE_NAME}.entity_migration")
migrated_object_id = migration.migrated_object_id
planned_renames = migration.planned_renames


def _entry(entity_id: str, *, name: str | None = None, unique_id: str = "u") -> dict:
    return {"entity_id": entity_id, "name": name, "unique_id": unique_id}


def test_estimated_energy_is_renamed():
    assert migrated_object_id("water_heater_estimated_energy") == "water_heater_energy"


def test_estimated_power_is_renamed():
    assert migrated_object_id("ev_charger_estimated_power") == "ev_charger_power"


def test_model_estimated_power_uses_the_longer_rule_first():
    """``_estimated_power`` must not match inside ``_model_estimated_power``."""
    assert migrated_object_id("total_model_estimated_power") == "total_model_power"


def test_a_name_that_merely_contains_the_word_is_untouched():
    """The rewrite is suffix-only; an interior occurrence is a device name."""
    assert migrated_object_id("estimated_energy_shed_energy") is None


def test_the_engine_devices_own_entities_are_left_alone():
    assert migrated_object_id("wattmosaic_engine_status") is None


def test_only_our_unrenamed_sensor_entities_are_candidates():
    entities = [
        _entry("sensor.a_estimated_energy"),
        _entry("sensor.b_estimated_energy", name="My own name"),
        _entry("binary_sensor.c_estimated_energy"),
        _entry("sensor.d_other"),
    ]
    renames = planned_renames(entities)
    assert renames == [("sensor.a_estimated_energy", "sensor.a_energy")]


def test_a_target_that_is_already_taken_is_skipped():
    """Renaming onto an occupied id would fail or steal another entity."""
    entities = [_entry("sensor.a_estimated_energy")]
    renames = planned_renames(
        entities, existing_entity_ids=["sensor.a_energy"]
    )
    assert renames == []


def test_an_already_migrated_entity_is_not_renamed_again():
    entities = [_entry("sensor.a_energy")]
    assert planned_renames(entities) == []


def test_an_empty_entity_id_never_matches_the_domain_prefix():
    assert planned_renames([_entry("")]) == []


def test_two_stale_entities_cannot_be_renamed_onto_one_target():
    entities = [
        _entry("sensor.a_estimated_energy", unique_id="u1"),
        _entry("sensor.a_estimated_energy_2", unique_id="u2"),
    ]
    renames = planned_renames(entities)
    assert len({new for _, new in renames}) == len(renames) or renames == []


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("sensor.lights_estimated_energy", "sensor.lights_energy"),
        ("sensor.lights_estimated_energy_2", "sensor.lights_energy_2"),
        ("sensor.lights_model_estimated_power", "sensor.lights_model_power"),
    ],
)
def test_real_world_ids(old, new):
    assert planned_renames([_entry(old)]) == [(old, new)]


# --------------------------------------------------------------------------- #
# P1-3: existing registry entries get the diagnostic category filled in
# --------------------------------------------------------------------------- #


ENTRY = "0123456789ABCDEFGHIJKLMNOPQRSTUV"


def _registry_row(
    entity_id: str,
    unique_id: str,
    category: Any = None,
) -> dict[str, Any]:
    return {
        "entity_id": entity_id,
        "unique_id": unique_id,
        "entity_category": category,
    }


class TestPlannedCategoryUpdates:
    def test_planned_category_updates_is_pure(self) -> None:
        migration = importlib.import_module(f"{PACKAGE_NAME}.entity_migration")
        assert migration.planned_category_updates(
            [_registry_row("sensor.x_confidence", f"{ENTRY}_dev_auto_9c1f00aa_confidence")],
            entry_id=ENTRY,
        ) == [("sensor.x_confidence", "diagnostic")]

    def test_fills_unset_diagnostic_device_sensors(self) -> None:
        migration = importlib.import_module(f"{PACKAGE_NAME}.entity_migration")
        rows = [
            _registry_row(
                "sensor.office_lights_measurement_source",
                f"{ENTRY}_dev_auto_office_office_main_lights_source",
            ),
            _registry_row(
                "sensor.office_lights_confidence",
                f"{ENTRY}_dev_auto_office_office_main_lights_confidence",
            ),
            _registry_row(
                "sensor.office_lights_identifiability",
                f"{ENTRY}_dev_auto_office_office_main_lights_identifiability",
            ),
        ]
        updates = migration.planned_category_updates(rows, entry_id=ENTRY)
        assert [entity for entity, _ in updates] == [
            "sensor.office_lights_measurement_source",
            "sensor.office_lights_confidence",
            "sensor.office_lights_identifiability",
        ]
        assert all(category == "diagnostic" for _, category in updates)

    def test_never_touches_primary_entities(self) -> None:
        migration = importlib.import_module(f"{PACKAGE_NAME}.entity_migration")
        rows = [
            _registry_row("sensor.power", f"{ENTRY}_dev_auto_9c1f00aa_power"),
            _registry_row("sensor.energy", f"{ENTRY}_dev_auto_9c1f00aa_energy"),
            _registry_row("binary_sensor.running", f"{ENTRY}_dev_auto_9c1f00aa_running"),
            _registry_row("sensor.total_power", f"{ENTRY}_global_total_power"),
            _registry_row("binary_sensor.reachable", f"{ENTRY}_global_engine_reachable"),
            _registry_row("sensor.group_power", f"{ENTRY}_group_group-1_power"),
        ]
        assert migration.planned_category_updates(rows, entry_id=ENTRY) == []

    def test_already_diagnostic_entries_are_not_rewritten(self) -> None:
        migration = importlib.import_module(f"{PACKAGE_NAME}.entity_migration")
        rows = [
            _registry_row(
                "sensor.power_confidence",
                f"{ENTRY}_pd_from_ha_2b1a_confidence",
                category="diagnostic",
            )
        ]
        assert migration.planned_category_updates(rows, entry_id=ENTRY) == []

    def test_user_chosen_categories_are_respected(self) -> None:
        migration = importlib.import_module(f"{PACKAGE_NAME}.entity_migration")
        rows = [
            _registry_row(
                "sensor.power_confidence",
                f"{ENTRY}_pd_from_ha_2b1a_confidence",
                category="config",
            )
        ]
        assert migration.planned_category_updates(rows, entry_id=ENTRY) == []

    def test_other_config_entries_and_other_integrations_are_ignored(self) -> None:
        migration = importlib.import_module(f"{PACKAGE_NAME}.entity_migration")
        other = "01HXSYNTHETICENTRYID0000000"
        rows = [
            _registry_row("sensor.other", f"{other}_dev_auto_9c1f00aa_confidence"),
            _registry_row("sensor.foreign", "some_other_integration_unique_id_confidence"),
            _registry_row("sensor.wattmosaic_engine_version", "hassio_version"),
        ]
        assert migration.planned_category_updates(rows, entry_id=ENTRY) == []

    def test_malformed_rows_never_raise(self) -> None:
        migration = importlib.import_module(f"{PACKAGE_NAME}.entity_migration")
        rows: list[Any] = [
            None,
            "x",
            {},
            {"entity_id": "sensor.a", "unique_id": None},
            {"entity_id": None, "unique_id": f"{ENTRY}_x_confidence"},
            {"entity_id": "", "unique_id": f"{ENTRY}_x_confidence"},
        ]
        assert migration.planned_category_updates(rows, entry_id=ENTRY) == []

    def test_setup_reconciles_categories_before_forwarding_platforms(self) -> None:
        source = (PACKAGE_DIR / "__init__.py").read_text(encoding="utf-8")
        reconcile_at = source.index("await async_reconcile_entity_categories(hass, entry)")
        forward_at = source.index("async_forward_entry_setups(entry, PLATFORMS)")
        assert reconcile_at < forward_at

    def test_reconcile_writes_only_entity_category(self) -> None:
        source = (PACKAGE_DIR / "entity_migration.py").read_text(encoding="utf-8")
        start = source.index("async def async_reconcile_entity_categories")
        end = source.index("async def async_migrate_entity_ids", start)
        body = source[start:end]
        assert "async_update_entity(" in body
        assert "entity_category=EntityCategory(category)" in body
        assert "new_entity_id" not in body
        assert "unique_id=" not in body


# --------------------------------------------------------------------------- #
# Visible logging: repair failures must be explained, never silently skipped
# --------------------------------------------------------------------------- #


class _FakeCategory(str, enum.Enum):
    DIAGNOSTIC = "diagnostic"


class _FakeEntity:
    def __init__(
        self,
        entity_id: str,
        unique_id: str,
        *,
        entity_category: Any = None,
        platform: str = "wattmosaic",
        disabled_by: Any = None,
        name: Any = None,
    ) -> None:
        self.entity_id = entity_id
        self.unique_id = unique_id
        self.entity_category = entity_category
        self.platform = platform
        self.disabled_by = disabled_by
        self.name = name


class _FakeRegistry:
    def __init__(
        self,
        entries: list[_FakeEntity],
        *,
        fail_on: set[str] | None = None,
    ) -> None:
        self.entries = list(entries)
        self.entities = {entry.entity_id: entry for entry in entries}
        self.fail_on = set(fail_on or ())
        self.updates: list[tuple[str, dict[str, Any]]] = []

    def async_get_entity_id(self, platform: str, domain: str, unique_id: str) -> str | None:
        return None

    def async_get(self, entity_id: str) -> Any:
        return self.entities.get(entity_id)

    def async_update_entity(self, entity_id: str, **kwargs: Any) -> None:
        if entity_id in self.fail_on:
            raise RuntimeError(f"registry refused {entity_id}")
        self.updates.append((entity_id, dict(kwargs)))


def _install_entity_registry_stub(
    monkeypatch: pytest.MonkeyPatch,
    entries: list[_FakeEntity],
    *,
    registry: _FakeRegistry | None = None,
    read_error: Exception | None = None,
) -> _FakeRegistry:
    registry = registry or _FakeRegistry(entries)
    er = types.ModuleType("homeassistant.helpers.entity_registry")

    def _async_get(_hass: Any) -> Any:
        if read_error is not None:
            raise read_error
        return registry

    er.async_get = _async_get  # type: ignore[attr-defined]
    er.async_entries_for_config_entry = (  # type: ignore[attr-defined]
        lambda _registry, _entry_id: list(entries)
    )
    const = types.ModuleType("homeassistant.const")
    const.EntityCategory = _FakeCategory  # type: ignore[attr-defined]
    helpers = types.ModuleType("homeassistant.helpers")
    helpers.__path__ = []  # type: ignore[attr-defined]
    helpers.entity_registry = er  # type: ignore[attr-defined]
    homeassistant = types.ModuleType("homeassistant")
    homeassistant.__path__ = []  # type: ignore[attr-defined]
    homeassistant.const = const  # type: ignore[attr-defined]
    homeassistant.helpers = helpers  # type: ignore[attr-defined]
    for name, module in {
        "homeassistant": homeassistant,
        "homeassistant.const": const,
        "homeassistant.helpers": helpers,
        "homeassistant.helpers.entity_registry": er,
    }.items():
        monkeypatch.setitem(sys.modules, name, module)
    return registry


class _Entry:
    entry_id = ENTRY


async def test_reconcile_logs_counts_and_continues_after_update_failure(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    migration = importlib.import_module(f"{PACKAGE_NAME}.entity_migration")
    entries = [
        _FakeEntity("sensor.a_confidence", f"{ENTRY}_dev_auto_9c1f00aa_confidence"),
        _FakeEntity("sensor.a_source", f"{ENTRY}_dev_auto_9c1f00aa_source"),
    ]
    registry = _install_entity_registry_stub(
        monkeypatch, entries, registry=_FakeRegistry(entries, fail_on={"sensor.a_confidence"})
    )
    with caplog.at_level(logging.INFO):
        applied = await migration.async_reconcile_entity_categories(object(), _Entry())

    assert applied == [("sensor.a_source", "diagnostic")]
    assert registry.updates == [
        ("sensor.a_source", {"entity_category": _FakeCategory.DIAGNOSTIC})
    ]
    messages = [record.getMessage() for record in caplog.records]
    assert any("sensor.a_confidence" in message for message in messages), messages
    assert any(
        "planned=2" in message and "applied=1" in message and "failed=1" in message
        for message in messages
    ), messages


async def test_reconcile_registry_read_failure_is_logged_and_non_blocking(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    migration = importlib.import_module(f"{PACKAGE_NAME}.entity_migration")
    _install_entity_registry_stub(
        monkeypatch, [], read_error=RuntimeError("category registry unavailable")
    )
    with caplog.at_level(logging.INFO):
        applied = await migration.async_reconcile_entity_categories(object(), _Entry())

    assert applied == []
    messages = [record.getMessage() for record in caplog.records]
    assert any(
        "category reconcile" in message and "category registry unavailable" in message
        for message in messages
    ), messages


async def test_migrate_registry_read_failure_is_logged_and_non_blocking(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    migration = importlib.import_module(f"{PACKAGE_NAME}.entity_migration")
    _install_entity_registry_stub(
        monkeypatch, [], read_error=RuntimeError("migration registry unavailable")
    )
    with caplog.at_level(logging.INFO):
        applied = await migration.async_migrate_entity_ids(
            object(), _Entry(), domain="sensor"
        )

    assert applied == []
    messages = [record.getMessage() for record in caplog.records]
    assert any(
        "entity-id migration" in message and "migration registry unavailable" in message
        for message in messages
    ), messages


async def test_migrate_logs_failed_rename_and_counts(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    migration = importlib.import_module(f"{PACKAGE_NAME}.entity_migration")
    entries = [
        _FakeEntity("sensor.a_estimated_energy", "u1", name=None),
        _FakeEntity("sensor.b_estimated_energy", "u2", name=None),
    ]
    registry = _install_entity_registry_stub(
        monkeypatch,
        entries,
        registry=_FakeRegistry(entries, fail_on={"sensor.a_estimated_energy"}),
    )
    with caplog.at_level(logging.INFO):
        applied = await migration.async_migrate_entity_ids(
            object(), _Entry(), domain="sensor"
        )

    assert applied == [("sensor.b_estimated_energy", "sensor.b_energy")]
    assert registry.updates == [
        ("sensor.b_estimated_energy", {"new_entity_id": "sensor.b_energy"})
    ]
    messages = [record.getMessage() for record in caplog.records]
    assert any("sensor.a_estimated_energy" in message for message in messages), messages
    assert any(
        "planned=2" in message and "applied=1" in message and "failed=1" in message
        for message in messages
    ), messages


# --------------------------------------------------------------------------- #
# Restored registry entries must be refreshed even when absent from results
# --------------------------------------------------------------------------- #


class TestRegisteredEntityTargets:
    def test_reads_device_and_group_targets_per_platform(self) -> None:
        migration = importlib.import_module(f"{PACKAGE_NAME}.entity_migration")
        rows = [
            _registry_row(
                "sensor.dev_auto_9c1f00aa_power",
                f"{ENTRY}_dev_auto_9c1f00aa_power",
            ),
            _registry_row(
                "sensor.dev_auto_9c1f00aa_source",
                f"{ENTRY}_dev_auto_9c1f00aa_source",
            ),
            _registry_row(
                "binary_sensor.dev_auto_9c1f00aa_running",
                f"{ENTRY}_dev_auto_9c1f00aa_running",
            ),
            _registry_row(
                "sensor.group_power",
                f"{ENTRY}_group_group_with_underscores_power",
            ),
            _registry_row("sensor.global", f"{ENTRY}_global_total_power"),
        ]
        sensor_targets = migration.registered_entity_targets(
            rows, entry_id=ENTRY, platform="sensor"
        )
        binary_targets = migration.registered_entity_targets(
            rows, entry_id=ENTRY, platform="binary_sensor"
        )
        assert set(sensor_targets) == {
            ("device", "dev_auto_9c1f00aa", "power"),
            ("device", "dev_auto_9c1f00aa", "source"),
            ("group", "group_with_underscores", "power"),
        }
        assert binary_targets == [("device", "dev_auto_9c1f00aa", "running")]

    def test_skips_disabled_foreign_and_malformed_rows(self) -> None:
        migration = importlib.import_module(f"{PACKAGE_NAME}.entity_migration")
        other = "01HXSYNTHETICENTRYID0000000"
        rows: list[Any] = [
            None,
            "not a mapping",
            {},
            {"entity_id": "sensor.no_unique", "unique_id": None},
            {"entity_id": None, "unique_id": f"{ENTRY}_dev_auto_a_power"},
            {"entity_id": "sensor.empty_dev", "unique_id": f"{ENTRY}__power"},
            {
                "entity_id": "sensor.disabled_power",
                "unique_id": f"{ENTRY}_dev_auto_disabled_power",
                "disabled_by": "user",
            },
            {
                "entity_id": "sensor.filtered_power",
                "unique_id": f"{ENTRY}_dev_auto_filtered_power",
                "disabled": True,
            },
            {
                "entity_id": "sensor.other_entry",
                "unique_id": f"{other}_dev_auto_other_power",
            },
            {
                "entity_id": "sensor.foreign",
                "unique_id": f"{ENTRY}_dev_auto_foreign_power",
                "platform": "other_integration",
            },
            {
                "entity_id": "sensor.unknown_key",
                "unique_id": f"{ENTRY}_dev_auto_x_not_a_key",
            },
        ]
        assert (
            migration.registered_entity_targets(
                rows, entry_id=ENTRY, platform="sensor"
            )
            == []
        )

    def test_platforms_refresh_registered_entities_missing_from_results(self) -> None:
        for name in ("sensor.py", "binary_sensor.py"):
            source = (PACKAGE_DIR / name).read_text(encoding="utf-8")
            assert "registered_entity_targets(" in source, name
            assert "async_entries_for_config_entry(" in source, name


# --------------------------------------------------------------------------- #
# P1-2: unavailable_reason on every unavailable state, including restored
# --------------------------------------------------------------------------- #


def _load_platform_module(monkeypatch: pytest.MonkeyPatch, name: str):
    """Import sensor/binary_sensor with the minimum HA surface stubbed."""
    import importlib

    homeassistant = types.ModuleType("homeassistant")
    homeassistant.__path__ = []  # type: ignore[attr-defined]
    const = types.ModuleType("homeassistant.const")
    const.PERCENTAGE = "%"
    const.EntityCategory = _FakeCategory  # type: ignore[attr-defined]

    class UnitOfEnergy:
        KILO_WATT_HOUR = "kWh"

    class UnitOfPower:
        WATT = "W"

    const.UnitOfEnergy = UnitOfEnergy  # type: ignore[attr-defined]
    const.UnitOfPower = UnitOfPower  # type: ignore[attr-defined]
    components = types.ModuleType("homeassistant.components")
    components.__path__ = []  # type: ignore[attr-defined]
    sensor_component = types.ModuleType("homeassistant.components.sensor")
    binary_component = types.ModuleType("homeassistant.components.binary_sensor")
    class SensorDeviceClass:
        POWER = "power"
        ENERGY = "energy"
        ENUM = "enum"
        TIMESTAMP = "timestamp"

    class SensorStateClass:
        MEASUREMENT = "measurement"
        TOTAL_INCREASING = "total_increasing"
        TOTAL = "total"

    class BinarySensorDeviceClass:
        RUNNING = "running"
        CONNECTIVITY = "connectivity"

    sensor_component.SensorDeviceClass = SensorDeviceClass  # type: ignore[attr-defined]
    sensor_component.SensorStateClass = SensorStateClass  # type: ignore[attr-defined]
    sensor_component.SensorEntity = type("SensorEntity", (), {})  # type: ignore[attr-defined]
    binary_component.BinarySensorDeviceClass = BinarySensorDeviceClass  # type: ignore[attr-defined]
    binary_component.BinarySensorEntity = type("BinarySensorEntity", (), {})  # type: ignore[attr-defined]
    cfg = types.ModuleType("homeassistant.config_entries")
    cfg.ConfigEntry = object  # type: ignore[attr-defined]
    core = types.ModuleType("homeassistant.core")
    core.HomeAssistant = object  # type: ignore[attr-defined]
    core.callback = lambda fn: fn  # type: ignore[attr-defined]

    device_registry = types.ModuleType("homeassistant.helpers.device_registry")
    device_registry.DeviceInfo = dict  # type: ignore[attr-defined]

    class _DeviceRegistry:
        def async_get_or_create(self, **kwargs):
            raise AssertionError("not used")

    device_registry.DeviceRegistry = _DeviceRegistry  # type: ignore[attr-defined]
    device_registry.async_get = lambda _hass: None  # type: ignore[attr-defined]
    entity_platform = types.ModuleType("homeassistant.helpers.entity_platform")
    entity_platform.AddEntitiesCallback = object  # type: ignore[attr-defined]
    restore_state = types.ModuleType("homeassistant.helpers.restore_state")
    restore_state.RestoreEntity = type("RestoreEntity", (), {})  # type: ignore[attr-defined]
    update_coordinator = types.ModuleType(
        "homeassistant.helpers.update_coordinator"
    )

    class CoordinatorEntity:
        def __class_getitem__(cls, item):
            return cls

        def __init__(self, coordinator):
            self.coordinator = coordinator
            self.hass = getattr(coordinator, "hass", None)

        @property
        def available(self):
            return True

        @property
        def capability_attributes(self):
            return None

    update_coordinator.CoordinatorEntity = CoordinatorEntity  # type: ignore[attr-defined]
    update_coordinator.DataUpdateCoordinator = type(  # type: ignore[attr-defined]
        "DataUpdateCoordinator", (), {"__class_getitem__": classmethod(lambda cls, item: cls)}
    )
    update_coordinator.UpdateFailed = type("UpdateFailed", (Exception,), {})  # type: ignore[attr-defined]
    helpers = types.ModuleType("homeassistant.helpers")
    helpers.__path__ = []  # type: ignore[attr-defined]
    helpers.device_registry = device_registry  # type: ignore[attr-defined]
    helpers.entity_platform = entity_platform  # type: ignore[attr-defined]
    helpers.restore_state = restore_state  # type: ignore[attr-defined]
    helpers.update_coordinator = update_coordinator  # type: ignore[attr-defined]
    helpers.entity_registry = sys.modules.get(  # type: ignore[attr-defined]
        "homeassistant.helpers.entity_registry"
    )
    for mod_name, module in {
        "homeassistant": homeassistant,
        "homeassistant.const": const,
        "homeassistant.components": components,
        "homeassistant.components.sensor": sensor_component,
        "homeassistant.components.binary_sensor": binary_component,
        "homeassistant.config_entries": cfg,
        "homeassistant.core": core,
        "homeassistant.helpers": helpers,
        "homeassistant.helpers.device_registry": device_registry,
        "homeassistant.helpers.entity_platform": entity_platform,
        "homeassistant.helpers.restore_state": restore_state,
        "homeassistant.helpers.update_coordinator": update_coordinator,
    }.items():
        monkeypatch.setitem(sys.modules, mod_name, module)
    # Stub the coordinator module: only the entity classes under test matter.
    coordinator_mod = types.ModuleType(f"{PACKAGE_NAME}.coordinator")
    coordinator_mod.WattMosaicCoordinator = object  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, f"{PACKAGE_NAME}.coordinator", coordinator_mod)
    module_name = f"{PACKAGE_NAME}.{name}"
    sys.modules.pop(module_name, None)
    return importlib.import_module(module_name)


class TestUnavailableReasonCapabilities:
    """Every unavailable entity exposes an honest reason while unavailable."""

    def _sensor_module(self, monkeypatch: pytest.MonkeyPatch):
        _install_entity_registry_stub(monkeypatch, [])
        return _load_platform_module(monkeypatch, "sensor")

    def test_device_sensor_reason_present_only_when_unavailable(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        sensor = self._sensor_module(monkeypatch)
        coordinator = types.SimpleNamespace(
            hass=types.SimpleNamespace(data={}),
            data=types.SimpleNamespace(health={}),
            client=types.SimpleNamespace(base_url="http://engine.invalid"),
            stale_after=120,
            engine_available=False,
            device_names={},
            device_areas={},
            device_result=lambda _id: None,
            device_configuration=lambda _id: None,
            explicit_device_link=lambda _id: None,
            device_id_for_identifier=lambda _id: None,
            visible_groups=lambda: {},
        )
        entry = types.SimpleNamespace(entry_id=ENTRY)
        entity = sensor.WattMosaicDeviceSensor(coordinator, entry, "dev_auto_9c1f00aa", "power")
        assert entity.available is False
        assert entity.capability_attributes["unavailable_reason"] == "engine unreachable"
        # available entities must not carry the reason capability
        coordinator.engine_available = True
        coordinator.device_result = lambda _id: {
            "timestamp": __import__("datetime").datetime.now(
                __import__("datetime").timezone.utc
            ),
            "quality_status": "good",
            "source": "direct_measured",
            "estimate_status": "measured",
            "identifiability": "identifiable",
            "power_w": 12.0,
            "confidence_tier": "tier_3_high",
            "model_validity": "valid",
        }
        assert entity.available is True
        assert "unavailable_reason" not in (entity.capability_attributes or {})

    def test_group_sensor_reason_present_only_when_unavailable(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        sensor = self._sensor_module(monkeypatch)
        coordinator = types.SimpleNamespace(
            hass=types.SimpleNamespace(data={}),
            data=types.SimpleNamespace(health={}),
            client=types.SimpleNamespace(base_url="http://engine.invalid"),
            stale_after=120,
            engine_available=False,
            device_names={},
            device_areas={},
            visible_groups=lambda: {
                "g1": {"group_id": "g1", "available": False, "point_w": None}
            },
            device_configuration=lambda _id: None,
            explicit_device_link=lambda _id: None,
            device_id_for_identifier=lambda _id: None,
        )
        entry = types.SimpleNamespace(entry_id=ENTRY)
        entity = sensor.WattMosaicGroupSensor(coordinator, entry, "g1", "power")
        assert entity.available is False
        assert entity.capability_attributes["unavailable_reason"] == "engine unreachable"

    def test_binary_sensor_reason_present_only_when_unavailable(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _install_entity_registry_stub(monkeypatch, [])
        binary = _load_platform_module(monkeypatch, "binary_sensor")
        coordinator = types.SimpleNamespace(
            hass=types.SimpleNamespace(data={}),
            data=types.SimpleNamespace(health={}),
            client=types.SimpleNamespace(base_url="http://engine.invalid"),
            stale_after=120,
            engine_available=False,
            device_names={},
            device_areas={},
            device_result=lambda _id: None,
            device_configuration=lambda _id: None,
            explicit_device_link=lambda _id: None,
            device_id_for_identifier=lambda _id: None,
            visible_groups=lambda: {},
        )
        entry = types.SimpleNamespace(entry_id=ENTRY)
        entity = binary.WattMosaicDeviceBinarySensor(
            coordinator, entry, "dev_auto_9c1f00aa", "running"
        )
        assert entity.available is False
        assert entity.capability_attributes["unavailable_reason"] == "engine unreachable"

    def test_platforms_refresh_registered_entities_for_capability_publish(self) -> None:
        # The restored placeholder path: the platform asks the registry for
        # entry-owned targets and re-adds them so HA recalculates capabilities.
        for name in ("sensor.py", "binary_sensor.py"):
            source = (PACKAGE_DIR / name).read_text(encoding="utf-8")
            assert "getattr(item, \"platform\", None)" in source, name
            assert "getattr(item, \"disabled_by\", None)" in source, name

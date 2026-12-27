"""Binary sensors for WattMosaic (running status, engine reachability, learning).

Decision logic lives in ``entity_values.py`` (pure Python, tested).
"""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, HUB_DEVICE_NAME, MANUFACTURER, VERSION
from .coordinator import WattMosaicCoordinator
from .entity_defs import DEVICE_BINARY_SENSORS, GLOBAL_BINARY_SENSORS
from .entity_migration import registered_entity_targets
from .entity_values import device_values, global_values
from .flow_logic import readable_device_name
from .hub_device import via_device_for_entry
from .util import utcnow

_LOGGER = logging.getLogger(__name__)

_DEVICE_CLASS_MAP = {
    "running": BinarySensorDeviceClass.RUNNING,
    "connectivity": BinarySensorDeviceClass.CONNECTIVITY,
}

#: Plain-data entity category -> Home Assistant registry category.
_ENTITY_CATEGORY_MAP = {
    "diagnostic": EntityCategory.DIAGNOSTIC,
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: WattMosaicCoordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]

    entities: list[BinarySensorEntity] = [
        WattMosaicGlobalBinarySensor(coordinator, entry, key) for key in GLOBAL_BINARY_SENSORS
    ]
    known: set[str] = set()
    known_entities: set[tuple[str, str]] = set()

    def _registered_targets() -> list[tuple[str, str, str]]:
        from homeassistant.helpers import entity_registry as er

        try:
            registry = er.async_get(hass)
            entries = er.async_entries_for_config_entry(registry, entry.entry_id)
        except Exception as err:  # noqa: BLE001 - registry hiccup must not block setup
            _LOGGER.info(
                "WattMosaic binary_sensor refresh skipped; registry read failed: %s",
                err,
            )
            return []
        rows = [
            {
                "entity_id": item.entity_id,
                "unique_id": item.unique_id,
                "platform": getattr(item, "platform", None),
                "disabled_by": getattr(item, "disabled_by", None),
            }
            for item in entries
        ]
        return registered_entity_targets(
            rows, entry_id=entry.entry_id, platform="binary_sensor"
        )

    @callback
    def _add_new_devices() -> None:
        if coordinator.data is None:
            return
        new_entities: list[BinarySensorEntity] = []
        for device_id in coordinator.data.results:
            if device_id in known:
                continue
            known.add(device_id)
            for key in DEVICE_BINARY_SENSORS:
                if (device_id, key) in known_entities:
                    continue
                known_entities.add((device_id, key))
                new_entities.append(
                    WattMosaicDeviceBinarySensor(coordinator, entry, device_id, key)
                )
        # Restored placeholders never execute entity code; re-add registered
        # entities absent from the current results so they publish fresh state
        # and capabilities (including unavailable_reason while unavailable).
        for kind, device_id, key in _registered_targets():
            if kind != "device" or (device_id, key) in known_entities:
                continue
            known_entities.add((device_id, key))
            new_entities.append(
                WattMosaicDeviceBinarySensor(coordinator, entry, device_id, key)
            )
        if new_entities:
            async_add_entities(new_entities)

    _add_new_devices()
    async_add_entities(entities)
    entry.async_on_unload(coordinator.async_add_listener(_add_new_devices))


class _Base(CoordinatorEntity[WattMosaicCoordinator], BinarySensorEntity):
    """Shared wiring for every WattMosaic binary sensor.

    ``BinarySensorEntity`` is required: a plain ``Entity`` never consults
    ``is_on`` and reports ``unknown`` permanently.
    """

    _attr_has_entity_name = True

    def __init__(self, coordinator: WattMosaicCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator)
        self._entry = entry
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"engine_{entry.entry_id}")},
            name=HUB_DEVICE_NAME,
            manufacturer=MANUFACTURER,
            model="Local inference engine",
            sw_version=coordinator.data.health.get("engine_version", VERSION)
            if coordinator.data and coordinator.data.health
            else VERSION,
            configuration_url=coordinator.client.base_url,
        )

    def _unavailable_reason(self) -> str | None:
        """Short reason this entity is unavailable; overridden per entity kind."""
        return None

    @property
    def capability_attributes(self) -> dict[str, Any] | None:
        """Attributes Home Assistant keeps while the entity is unavailable.

        ``Entity.__async_calculate_state`` drops ``extra_state_attributes`` for
        an unavailable entity but always merges ``capability_attributes`` (and
        stores them in the registry for restored states).  The reason must
        therefore live here too, merged with ``super().capability_attributes``.
        """
        capabilities = dict(super().capability_attributes or {})
        if not self.available:
            reason = self._unavailable_reason()
            if reason:
                capabilities["unavailable_reason"] = reason
        return capabilities or None


class WattMosaicGlobalBinarySensor(_Base):
    def __init__(
        self,
        coordinator: WattMosaicCoordinator,
        entry: ConfigEntry,
        key: str,
    ) -> None:
        super().__init__(coordinator, entry)
        definition = GLOBAL_BINARY_SENSORS[key]
        self._key = key
        self._attr_translation_key = key
        self._attr_unique_id = f"{entry.entry_id}_global_{key}"
        self._attr_device_class = _DEVICE_CLASS_MAP.get(definition.get("device_class") or "")
        self._attr_icon = definition.get("icon")

    def _values(self) -> dict[str, Any]:
        return global_values(
            self.coordinator.data.snapshot if self.coordinator.data else None,
            self.coordinator.data.health if self.coordinator.data else None,
            engine_available=self.coordinator.engine_available,
            now=utcnow(),
            stale_after=self.coordinator.stale_after,
        )

    @property
    def available(self) -> bool:
        # These convey health, so they are always meaningful.
        return True

    @property
    def is_on(self) -> bool:
        values = self._values()
        if self._key == "engine_reachable":
            return bool(self.coordinator.engine_available)
        # ``learning_active`` means "samples are being accepted", not "a loop
        # exists".  A dynamic topology follows recent evidence; the attributes
        # say why learning is off (ADR-0043).
        return bool(values.get("learning_active"))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        if self._key == "engine_reachable":
            data = self.coordinator.data
            last_success = data.last_success if data else self.coordinator.last_success
            last_error = data.last_error if data else self.coordinator.last_error
            return {
                "engine_url": self.coordinator.client.base_url,
                "last_success": last_success.isoformat() if last_success else None,
                "last_error": last_error,
            }
        # ``learning_active``: expose the accounting so a dashboard can explain
        # itself instead of showing a bare "off" with no cause or remedy.
        values = self._values()
        attributes: dict[str, Any] = {
            "effective_state": values.get("effective_state"),
            "mostly_rejected": values.get("mostly_rejected"),
            "active_model_count": values.get("active_model_count"),
            "dominant_rejection_reason": values.get("dominant_rejection_reason"),
            "samples_seen": values.get("samples_seen"),
            "samples_accepted": values.get("samples_accepted"),
            "samples_rejected": values.get("samples_rejected"),
            "acceptance_rate": values.get("acceptance_rate"),
            "topology_quality": values.get("topology_quality"),
            "learning_summary": values.get("learning_summary"),
            "accounting_available": values.get("accounting_available"),
        }
        note = values.get("learning_topology_note")
        if note:
            attributes["learning_topology_note"] = note
        remedy = values.get("learning_remedy")
        if remedy:
            attributes["learning_remedy"] = remedy
        return attributes


class WattMosaicDeviceBinarySensor(_Base):
    def __init__(
        self,
        coordinator: WattMosaicCoordinator,
        entry: ConfigEntry,
        device_id: str,
        key: str,
    ) -> None:
        super().__init__(coordinator, entry)
        definition = DEVICE_BINARY_SENSORS[key]
        self._device_id = device_id
        self._key = key
        self._attr_translation_key = key
        self._attr_unique_id = f"{entry.entry_id}_{device_id}_{key}"
        self._attr_device_class = _DEVICE_CLASS_MAP.get(definition.get("device_class") or "")
        self._attr_entity_category = _ENTITY_CATEGORY_MAP.get(definition.get("entity_category") or "")
        self._attr_icon = definition.get("icon")
        name = coordinator.device_names.get(device_id) or readable_device_name(device_id)
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{entry.entry_id}_{device_id}")},
            name=name,
            manufacturer=MANUFACTURER,
            model="Inferred load",
            **via_device_for_entry(coordinator.hass, entry),
        )

    def _values(self) -> dict[str, Any]:
        return device_values(
            self.coordinator.device_result(self._device_id),
            engine_available=self.coordinator.engine_available,
            now=utcnow(),
            stale_after=self.coordinator.stale_after,
        )

    @property
    def available(self) -> bool:
        return bool(self._values().get("running_available"))

    def _unavailable_reason(self) -> str | None:
        values = self._values()
        return values.get("unavailable_reason") or "reason not reported"

    @property
    def is_on(self) -> bool | None:
        if not self.available:
            return None
        return bool(self._values().get("running"))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        result = self.coordinator.device_result(self._device_id) or {}
        attributes: dict[str, Any] = {
            "engine_device_id": self._device_id,
            "power_w": result.get("power_w"),
            "source": result.get("source"),
            "quality_status": result.get("quality_status"),
        }
        if not self.available:
            values = self._values()
            attributes["unavailable_reason"] = values.get("unavailable_reason") or "reason not reported"
        return attributes

"""Display-name changes that must not orphan long-term statistics.

Home Assistant derives a ``has_entity_name`` entity's ``entity_id`` from the
device name plus the translated entity name.  When a translated name changes, a
*new* install simply gets the new id -- but an existing install keeps the old
registry entry, so the entity is now named differently from its id and, worse,
the published name no longer matches anything the user can find.

The dangerous direction is creating a second entity: if the integration stops
producing the old name, HA never re-derives it, it just sits there stale.  If it
starts producing the new one, the registry may allocate a *different* id unless
the old entry is renamed first.  Either way the recorder's statistics stay keyed
by the old id.

The only correct move is an explicit registry rename.  The recorder listens for
``EVENT_ENTITY_REGISTRY_UPDATED`` with ``action="update"`` and a ``entity_id``
change, and migrates ``statistics`` / ``statistics_short_term`` rows to the new
``statistic_id``.  Deleting and re-creating would not: removal leaves the
statistics behind and the new entity starts a separate series.

This module is deliberately split so the *decision* is pure and testable without
Home Assistant: :func:`planned_renames` takes ``(entity_id, unique_id)`` pairs and
returns the renames to apply.  :func:`async_migrate_entity_ids` applies them.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Mapping
from typing import Any

_LOGGER = logging.getLogger(__name__)

#: Ordered ``(old_fragment, new_fragment)`` pairs.  Longest first, so
#: ``_model_estimated_power`` is rewritten before the shorter ``_estimated_power``
#: rule could match inside it.
NAME_FRAGMENT_RENAMES: tuple[tuple[str, str], ...] = (
    ("_model_estimated_power", "_model_power"),
    ("_estimated_energy", "_energy"),
    ("_estimated_power", "_power"),
)


def migrated_object_id(object_id: str) -> str | None:
    """The new object id for a stale one, or ``None`` when nothing changes.

    Only a *suffix* is rewritten: an entity the user renamed by hand keeps its
    name, and a device whose own name contains the word is untouched.

    Home Assistant disambiguates a duplicate entity id by appending ``_2``,
    ``_3`` and so on.  That suffix is *not* part of the name, so it is detached
    before the rule runs and restored afterwards; otherwise the collided entity
    is the one that silently keeps its old id.
    """
    base = object_id
    collision = ""
    match = re.search(r"_(?P<n>[0-9]+)$", object_id)
    if match is not None:
        candidate = object_id[: match.start()]
        # Only treat it as a collision suffix when the remainder still matches a
        # rename rule; otherwise it is a legitimate word or number in the name.
        for old, _new in NAME_FRAGMENT_RENAMES:
            if candidate.endswith(old):
                base = candidate
                collision = match.group(0)
                break
    for old, new in NAME_FRAGMENT_RENAMES:
        if base.endswith(old):
            return base[: -len(old)] + new + collision
    return None


def planned_renames(
    entities: Iterable[Mapping[str, Any]],
    *,
    existing_entity_ids: Iterable[str] = (),
    domain: str = "sensor",
) -> list[tuple[str, str]]:
    """Return ``[(old_entity_id, new_entity_id)]`` renames to perform.

    ``entities`` are registry entries for *this integration only*; the caller is
    responsible for that filter, because renaming an entity the integration does
    not own would corrupt someone else's history.

    A rename is skipped when the target id is already taken.  That means a
    previous run already renamed it, or the user created an entity with the
    target name -- in both cases forcing the rename would either fail or steal
    someone else's id.
    """
    taken = {str(eid) for eid in existing_entity_ids}
    renames: list[tuple[str, str]] = []
    for entry in entities:
        entity_id = entry.get("entity_id")
        if not isinstance(entity_id, str) or not entity_id:
            continue
        if not entity_id.startswith(f"{domain}."):
            continue
        # A user-chosen name must be respected: only entities that still carry
        # our own translated name are candidates.
        if entry.get("name") not in (None, ""):
            continue
        object_id = entity_id.split(".", 1)[1]
        new_object_id = migrated_object_id(object_id)
        if new_object_id is None or new_object_id == object_id:
            continue
        target = f"{domain}.{new_object_id}"
        if target in taken:
            continue
        taken.add(target)
        renames.append((entity_id, target))
    return renames


def planned_category_updates(
    registry_entries: Iterable[Mapping[str, Any]],
    *,
    entry_id: str,
) -> list[tuple[str, str]]:
    """Return ``[(entity_id, category)]`` for entries whose category drifted.

    ``entity_category`` is applied when an entity is first registered, and an
    existing registry entry keeps its old value unless the entity is created
    again with a different one.  A live capture showed 11 of 18 device bases
    never re-added (their devices have no estimate yet), so their provenance
    sensors stayed top-level instead of diagnostic.

    The desired category is derived from the exact ``unique_id`` patterns the
    platforms produce (see ``sensor.py``/``binary_sensor.py`` and
    ``test_golden_unique_ids_are_unchanged``):

    * ``{entry_id}_global_{key}``
    * ``{entry_id}_{device_id}_{key}``
    * ``{entry_id}_group_{group_id}_power``

    Only entries of this config entry are considered; the caller passes
    registry rows that belong to this integration.  An entry that already has
    the desired category is omitted, and a non-empty category the user chose is
    never overwritten (only an unset category is filled in).  Device ids can
    contain underscores, so per-device entries are matched on the trailing
    ``_{key}`` segment, not on a fixed split.
    """
    from .entity_defs import (
        DEVICE_BINARY_SENSORS,
        DEVICE_SENSORS,
        GLOBAL_BINARY_SENSORS,
        GLOBAL_SENSORS,
        GROUP_SENSORS,
    )

    global_diagnostic = {
        key
        for table in (GLOBAL_SENSORS, GLOBAL_BINARY_SENSORS)
        for key, definition in table.items()
        if definition.get("entity_category") == "diagnostic"
    }
    device_diagnostic = {
        key
        for table in (DEVICE_SENSORS, DEVICE_BINARY_SENSORS)
        for key, definition in table.items()
        if definition.get("entity_category") == "diagnostic"
    }
    group_diagnostic = {
        key
        for key, definition in GROUP_SENSORS.items()
        if definition.get("entity_category") == "diagnostic"
    }

    prefix = f"{entry_id}_"
    updates: list[tuple[str, str]] = []
    for entry in registry_entries:
        if not isinstance(entry, Mapping):
            continue
        unique_id = entry.get("unique_id")
        entity_id = entry.get("entity_id")
        if not isinstance(unique_id, str) or not unique_id.startswith(prefix):
            continue
        if not isinstance(entity_id, str) or not entity_id:
            continue
        current = entry.get("entity_category")
        if current == "diagnostic":
            continue
        if current not in (None, ""):
            # A category the user chose is respected; only unset is filled in.
            continue
        rest = unique_id[len(prefix) :]
        if rest.startswith("global_") and rest[len("global_") :] in global_diagnostic:
            updates.append((entity_id, "diagnostic"))
            continue
        if rest.startswith("group_") and rest.endswith("_power"):
            group_key = rest[len("group_") : -len("_power")]
            # ``group_key`` is ``{group_id}_{key}``; match a diagnostic group
            # sensor by its trailing key.
            if any(group_key.endswith(f"_{key}") for key in group_diagnostic):
                updates.append((entity_id, "diagnostic"))
            continue
        if any(rest.endswith(f"_{key}") for key in device_diagnostic):
            updates.append((entity_id, "diagnostic"))
    return updates


def registered_entity_targets(
    registry_entries: Iterable[Mapping[str, Any]],
    *,
    entry_id: str,
    platform: str,
) -> list[tuple[str, str, str]]:
    """Return registry-backed entities this platform should (re-)add.

    Home Assistant restores an entity as a state-machine placeholder from the
    previous run, but a restored placeholder never executes the entity class.
    If the engine no longer reports a device or group in the current snapshot,
    the platform only iterates current ``results`` / ``visible_groups`` and
    never re-adds it, so its restored state keeps old capabilities (notably
    without ``unavailable_reason``).  These targets let a platform re-add the
    registered entity so it runs normal entity code and publishes fresh
    capabilities while still unavailable.

    ``registry_entries`` are plain rows (the platforms convert HA registry
    entries to mappings before calling this).  Only the requested entity domain
    (``platform``) is returned; globals are excluded because the platform always
    creates them.  Malformed rows, entries belonging to another config entry,
    another integration, or disabled entries are skipped.  Returns tuples
    ``("device", device_id, key)`` and ``("group", group_id, "power")``.
    """
    from .entity_defs import (
        DEVICE_BINARY_SENSORS,
        DEVICE_SENSORS,
        GROUP_SENSORS,
    )

    if platform == "sensor":
        device_keys = tuple(DEVICE_SENSORS)
    elif platform == "binary_sensor":
        device_keys = tuple(DEVICE_BINARY_SENSORS)
    else:
        return []
    ordered_keys = sorted(device_keys, key=len, reverse=True)
    group_keys = tuple(GROUP_SENSORS) if platform == "sensor" else ()

    prefix = f"{entry_id}_"
    domain_prefix = f"{platform}."
    targets: list[tuple[str, str, str]] = []
    seen: set[tuple[str, str, str]] = set()
    for entry in registry_entries:
        if not isinstance(entry, Mapping):
            continue
        entity_id = entry.get("entity_id")
        unique_id = entry.get("unique_id")
        if not isinstance(entity_id, str) or not entity_id.startswith(domain_prefix):
            continue
        if not isinstance(unique_id, str) or not unique_id.startswith(prefix):
            continue
        row_platform = entry.get("platform")
        if row_platform not in (None, "", "wattmosaic", platform):
            continue
        if entry.get("disabled_by") or entry.get("disabled") is True:
            continue
        rest = unique_id[len(prefix) :]
        if rest.startswith("global_"):
            continue
        target: tuple[str, str, str] | None = None
        if rest.startswith("group_"):
            for key in sorted(group_keys, key=len, reverse=True):
                suffix = f"_{key}"
                if rest.endswith(suffix):
                    group_id = rest[len("group_") : -len(suffix)]
                    if group_id:
                        target = ("group", group_id, key)
                    break
        else:
            for key in ordered_keys:
                suffix = f"_{key}"
                if rest.endswith(suffix):
                    device_id = rest[: -len(suffix)]
                    if device_id:
                        target = ("device", device_id, key)
                    break
        if target is not None and target not in seen:
            seen.add(target)
            targets.append(target)
    return targets


async def async_reconcile_entity_categories(
    hass: Any, entry: Any
) -> list[tuple[str, str]]:
    """Apply :func:`planned_category_updates` to existing registry entries.

    Called once after setup, before platforms are forwarded, so entities that
    will never be re-added (a device with no estimate yet) still move their
    provenance sensors under Home Assistant's Diagnostic category.  Only
    ``entity_category`` is written -- never ``entity_id``, ``unique_id`` or
    ``device_id`` -- and a registry failure is logged and skipped so it can
    never block startup.  Returns the updates performed.
    """
    from homeassistant.const import EntityCategory
    from homeassistant.helpers import entity_registry as er

    try:
        registry = er.async_get(hass)
        entries = list(er.async_entries_for_config_entry(registry, entry.entry_id))
    except Exception as err:  # noqa: BLE001 - registry hiccup must not block setup
        _LOGGER.info(
            "WattMosaic category reconcile skipped; registry read failed: %s", err
        )
        return []
    rows = [
        {
            "entity_id": item.entity_id,
            "unique_id": item.unique_id,
            "entity_category": item.entity_category,
        }
        for item in entries
    ]
    planned = planned_category_updates(rows, entry_id=entry.entry_id)
    applied: list[tuple[str, str]] = []
    failed = 0
    for entity_id, category in planned:
        try:
            registry.async_update_entity(
                entity_id, entity_category=EntityCategory(category)
            )
        except Exception as err:  # noqa: BLE001 - one bad entry must not block startup
            failed += 1
            _LOGGER.info(
                "WattMosaic category reconcile failed for %s: %s", entity_id, err
            )
            continue
        applied.append((entity_id, category))
    _LOGGER.info(
        "WattMosaic category reconcile: planned=%d applied=%d failed=%d",
        len(planned),
        len(applied),
        failed,
    )
    return applied


async def async_migrate_entity_ids(hass: Any, entry: Any, *, domain: str) -> list[tuple[str, str]]:
    """Apply :func:`planned_renames` through the entity registry.

    Returns the renames that were performed.  A failure on one entity is logged
    and skipped: a stale id must never stop the integration from starting.
    """
    from homeassistant.helpers import entity_registry as er

    try:
        registry = er.async_get(hass)
        entries = [
            {
                "entity_id": item.entity_id,
                "name": item.name,
                "unique_id": item.unique_id,
            }
            for item in er.async_entries_for_config_entry(registry, entry.entry_id)
        ]
        taken = {item.entity_id for item in registry.entities.values()}
    except Exception as err:  # noqa: BLE001 - registry hiccup must not block setup
        _LOGGER.info(
            "WattMosaic entity-id migration skipped; registry read failed: %s", err
        )
        return []
    renames = planned_renames(entries, existing_entity_ids=taken, domain=domain)
    applied: list[tuple[str, str]] = []
    failed = 0
    for old, new in renames:
        try:
            registry.async_update_entity(old, new_entity_id=new)
        except Exception as err:  # noqa: BLE001 - one bad rename must not block startup
            failed += 1
            _LOGGER.info(
                "WattMosaic entity-id migration failed for %s -> %s: %s",
                old,
                new,
                err,
            )
            continue
        applied.append((old, new))
    _LOGGER.info(
        "WattMosaic entity-id migration: planned=%d applied=%d failed=%d",
        len(renames),
        len(applied),
        failed,
    )
    return applied

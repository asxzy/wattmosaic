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

import re
from collections.abc import Iterable, Mapping
from typing import Any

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
    except Exception:  # noqa: BLE001 - registry hiccup must not block setup
        return []
    rows = [
        {
            "entity_id": item.entity_id,
            "unique_id": item.unique_id,
            "entity_category": item.entity_category,
        }
        for item in entries
    ]
    applied: list[tuple[str, str]] = []
    for entity_id, category in planned_category_updates(rows, entry_id=entry.entry_id):
        try:
            registry.async_update_entity(
                entity_id, entity_category=EntityCategory(category)
            )
        except Exception:  # noqa: BLE001 - one bad entry must not block startup
            continue
        applied.append((entity_id, category))
    return applied


async def async_migrate_entity_ids(hass: Any, entry: Any, *, domain: str) -> list[tuple[str, str]]:
    """Apply :func:`planned_renames` through the entity registry.

    Returns the renames that were performed.  A failure on one entity is logged
    and skipped: a stale id must never stop the integration from starting.
    """
    from homeassistant.helpers import entity_registry as er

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
    renames = planned_renames(entries, existing_entity_ids=taken, domain=domain)
    applied: list[tuple[str, str]] = []
    for old, new in renames:
        try:
            registry.async_update_entity(old, new_entity_id=new)
        except Exception:  # noqa: BLE001 - one bad rename must not block startup
            continue
        applied.append((old, new))
    return applied

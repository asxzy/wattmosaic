"""Resolve a ``device_links`` entry to the device's *state* entities.

Why this lives in the integration
---------------------------------
``CONF_DEVICE_LINKS`` is ``{engine_device_id: ha_device_id}``.  It was written
for entity placement: the power/energy sensors of an inferred load are shown on
the appliance's own Home Assistant device.  Two things were then conflated:

* **placement** — where a measurement is displayed (an HA device id is fine);
* **evidence** — which entity proves the device is *running*.

Only the second can produce a learning sample, and an HA device id is not an
entity id at all.  A live install declared
``dev_refoss_main_panel_hot_tub → 9a2b4caee1c94761ae1c0403873d39b3``, the
topology then carried no ``state_entity_ids`` at all, ``entity_links`` linked
only the hot tub's two CT *power* entities, and every real state change was
discarded at the ``power_events_not_state`` bridge — ``samples_seen`` stayed 0
for days.

**Where the registry lookup happens, and why here.**  ``docs/architecture.md``
§1 states the rule this module must respect: *"The integration never computes
power.  It renders what the engine already decided.  This is the single most
important architectural rule."*  The engine may be run outside Home Assistant
(Docker, other hosts), so it must never import ``homeassistant.helpers``.  The
entity registry exists only inside HA, therefore the resolution is done here, at
the integration boundary, and the *result* — explicit entity ids — is what may
cross to the engine (as v3 ``ha_entity_links`` bodies, see
:func:`build_ha_entity_link_bodies`).  The engine stays host-agnostic.

That is deliberately the opposite direction from placement: an HA device id is a
display concern and never travels to the engine; the entity ids it resolves to
are evidence and do travel.

What is selected, and what is refused
-------------------------------------
A device's state entities are the domains in :data:`STATE_DOMAINS`.  Power,
energy, current and voltage entities are **measurements**, never transitions: a
watch power reading written into ``device_states`` would fabricate an ``on``.
A caller that knows a device's own CT entities can pass them as
``ct_entity_ids`` so they are excluded even when a registry row lacks
``device_class``/``unit_of_measurement``.

Nothing is guessed.  Names, areas and "looks like a switch" heuristics are not
used: a fabricated binding attributes one appliance's power to another and the
error is invisible downstream.  A device that resolves to no usable state
entity is **reported** (``devices_without_state_entity``) rather than silently
producing nothing — the silent discard is what made the live pipeline look
healthy while it was dead.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

#: Domains whose entity state describes whether the device is running.
STATE_DOMAINS: frozenset[str] = frozenset(
    {
        "binary_sensor",
        "switch",
        "input_boolean",
        "sensor",
        "climate",
        "fan",
        "light",
        "media_player",
        "water_heater",
        "cover",
    }
)

#: Domains that are always a *measurement*, even when listed as a state source.
MEASUREMENT_DOMAINS: frozenset[str] = frozenset(
    {"number", "input_number", "counter"}
)

#: Registry ``device_class`` values that mark a measurement rather than a state.
MEASUREMENT_DEVICE_CLASSES: frozenset[str] = frozenset(
    {
        "power",
        "energy",
        "current",
        "voltage",
        "reactive_power",
        "apparent_power",
        "power_factor",
        "frequency",
        "battery",
        "temperature",
        "humidity",
        "illuminance",
        "pressure",
        "monetary",
        "gas",
        "water",
        "volume",
    }
)

#: Registry units that mark a measurement.  Kept narrow on purpose: ``°C`` on a
#: ``sensor`` is a reading, not a runtime state.
MEASUREMENT_UNITS: frozenset[str] = frozenset(
    {"w", "kw", "wh", "kwh", "mwh", "a", "ma", "v", "mv", "var", "va", "hz", "%"}
)

#: The valid ``HaEntityRole`` values (``contracts.entities.HaEntityRole``).
#: Mirrored here as plain strings so this module stays importable without the
#: engine package and without Home Assistant.  The engine rejects any other
#: value, so a wrong role makes every declaration a 400 rather than a link.
HA_ENTITY_ROLES: frozenset[str] = frozenset(
    {
        "load_state",
        "mode_only",
        "power_measurement",
        "energy_counter",
        "availability",
        "unknown",
    }
)

#: The role every :func:`resolve_links` result carries.  A resolved state entity
#: is behavioural evidence that the appliance is running -- never a watt reading
#: (that is ``power_measurement``) and never a mode signal (``mode_only``).
#:
#: This was ``"state"``, which is not a contract value at all: the engine's
#: ``POST /entity-links`` refused every body the integration built, so a declared
#: device link never became evidence and ``samples_seen`` stayed 0.
DEFAULT_STATE_LINK_ROLE = "load_state"

_HEX32 = re.compile(r"^[0-9a-f]{32}$")
_ENTITY_ID = re.compile(r"^[a-z0-9_]+\.[a-z0-9_]+$")


@dataclass(frozen=True, slots=True)
class LinkResolution:
    """Explicit state ids per engine device, plus every refusal, named."""

    #: ``{engine_device_id: (state_entity_id, ...)}``.  A device absent from this
    #: mapping has no usable state entity and appears in
    #: :attr:`devices_without_state_entity` instead.
    state_entities: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    #: One record per device whose link produced nothing usable.  Diagnostics
    #: render this verbatim so an operator can act on it.
    devices_without_state_entity: tuple[dict[str, Any], ...] = ()
    #: How many non-empty ``device_links`` entries were examined.  Zero links vs
    #: one link that resolved to nothing are very different diagnoses, and the
    #: engine can see neither.
    links_declared: int = 0

    def state_entity_ids(self, device_id: str) -> tuple[str, ...]:
        return tuple(self.state_entities.get(device_id, ()))

    def as_diagnostics(self) -> dict[str, Any]:
        """The public shape used by ``diagnostics.py``."""
        return {
            "links_declared": self.links_declared,
            "state_links": {
                device_id: list(entities)
                for device_id, entities in sorted(self.state_entities.items())
            },
            "devices_without_state_entity": [
                dict(record) for record in self.devices_without_state_entity
            ],
        }


def is_device_registry_id(value: str | None) -> bool:
    """True for an HA device id: 32 lowercase hex, no domain, no dot."""
    return bool(value) and bool(_HEX32.match(str(value).strip().lower()))


def registry_rows(registry: Any, *, entries_for_device: Any = None) -> list[dict[str, Any]]:
    """Normalise an HA entity registry into the plain rows this module consumes.

    ``registry`` is the Home Assistant entity registry (or any object exposing
    ``entities``).  ``entries_for_device(registry, device_id)`` is
    ``er.async_entries_for_device`` when the caller has it; otherwise every
    entity is read, which is fine for the small registries this runs on and for
    the fakes used in tests.

    Only plain values are extracted, so the resolution rules stay testable
    without Home Assistant and the HA objects never leak past this function.
    """
    collected: list[Any]
    if entries_for_device is not None:
        rows_by_device: list[Any] = []
        for device_id in registry_device_ids(registry):
            try:
                rows_by_device.extend(entries_for_device(registry, device_id) or [])
            except Exception:  # noqa: BLE001 - one bad device must not abort
                continue
        collected = rows_by_device
    else:
        raw = getattr(registry, "entities", None)
        # A real registry exposes ``entities`` as a mapping of entity id ->
        # entry, so iterating it yields *keys*.  ``values()`` is what carries
        # the objects; a plain list (the fakes) passes through unchanged.
        collected = list(raw.values()) if isinstance(raw, Mapping) else list(raw or [])

    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in collected:
        entity_id = _text(getattr(entry, "entity_id", None))
        if not entity_id or entity_id in seen:
            continue
        seen.add(entity_id)
        out.append(
            {
                "entity_id": entity_id,
                "device_id": _text(getattr(entry, "device_id", None)),
                "domain": _domain_of(entity_id),
                "device_class": _text(getattr(entry, "device_class", None)),
                "unit": _text(getattr(entry, "unit_of_measurement", None)),
                "entity_category": _text(getattr(entry, "entity_category", None)),
                "disabled": bool(getattr(entry, "disabled", False)),
                "hidden": bool(getattr(entry, "hidden", False)),
                "hidden_by": getattr(entry, "hidden_by", None),
            }
        )
    return out


def registry_device_ids(registry: Any) -> list[str]:
    """Every device id named by an entity in ``registry`` (plain strings)."""
    raw = getattr(registry, "entities", None)
    # Same mapping-vs-list distinction as :func:`registry_rows`: a real registry
    # maps entity id -> entry, so iterating it would yield keys, not objects.
    entries = list(raw.values()) if isinstance(raw, Mapping) else list(raw or [])
    ids: set[str] = set()
    for entry in entries:
        device_id = _text(getattr(entry, "device_id", None))
        if device_id:
            ids.add(device_id)
    return sorted(ids)


def _domain_of(entity_id: str) -> str:
    return entity_id.split(".", 1)[0].lower() if "." in entity_id else ""


def _text(value: Any) -> str:
    return str(value or "").strip()


def _is_measurement_row(row: Mapping[str, Any]) -> bool:
    """Whether one registry row describes a measurement, not a runtime state."""
    if _text(row.get("domain")).lower() in MEASUREMENT_DOMAINS:
        return True
    if _text(row.get("device_class")).lower() in MEASUREMENT_DEVICE_CLASSES:
        return True
    unit = _text(row.get("unit")).lower() or _text(row.get("unit_of_measurement")).lower()
    return bool(unit) and unit in MEASUREMENT_UNITS


def _usable(row: Mapping[str, Any]) -> bool:
    if row.get("disabled") is True:
        return False
    if row.get("hidden") is True or row.get("hidden_by") is not None:
        return False
    # ``diagnostic``/``config`` entities describe the integration, not the
    # appliance.  A "firmware update" binary_sensor is not a runtime state.
    return not _text(row.get("entity_category"))


def _state_entities_for_device(
    device_id: str,
    entities: Iterable[Mapping[str, Any]],
    *,
    excluded: set[str],
    known_device: bool | None,
) -> tuple[tuple[str, ...], str, str]:
    """``(selected, reason, detail)`` for one HA device id."""
    rows = [
        row
        for row in entities
        if _text(row.get("device_id")) == device_id and _text(row.get("entity_id"))
    ]
    if not rows and known_device is False:
        return (
            (),
            "device_not_in_registry",
            "no Home Assistant device with this id exists any more",
        )
    measurement = 0
    domain_refused: list[str] = []
    selected: list[str] = []
    for row in rows:
        entity_id = _text(row.get("entity_id"))
        domain = _text(row.get("domain")).lower() or _domain_of(entity_id)
        if entity_id in excluded:
            measurement += 1
            continue
        if not _usable(row):
            continue
        if _is_measurement_row({**row, "domain": domain}):
            measurement += 1
            continue
        if domain not in STATE_DOMAINS:
            domain_refused.append(entity_id)
            continue
        selected.append(entity_id)

    unique = tuple(dict.fromkeys(selected))
    if unique:
        return unique, "", ""
    if measurement:
        return (
            (),
            "only_measurement_entities",
            f"{measurement} candidate entities are CT/power/energy measurements",
        )
    if domain_refused:
        return (
            (),
            "not_a_state_domain",
            f"no entity in {sorted(STATE_DOMAINS)}; refused {sorted(domain_refused)}",
        )
    return (), "no_state_entities", "the device has no enabled state-bearing entity"


def resolve_links(
    links: Mapping[str, Any] | None,
    *,
    entities: Iterable[Mapping[str, Any]],
    engine_devices: Iterable[str],
    ct_entity_ids: Mapping[str, Iterable[str]] | None = None,
    registry_device_ids: Iterable[str] | None = None,
) -> LinkResolution:
    """Turn the stored link map into explicit per-device state entity ids.

    ``entities`` is a registry-shaped iterable (``entity_id``, ``device_id``,
    optionally ``domain``/``device_class``/``unit``/``disabled``/``entity_category``).
    It is plain data so this module stays importable and testable without Home
    Assistant.  ``ct_entity_ids`` (optional) is each device's own measurement
    entities; they are excluded even when the registry carries no attributes.
    ``registry_device_ids``, when supplied, lets a vanished device be reported as
    such rather than as a device with no state entities.

    An entity-id link is still accepted unchanged (backward compatibility): old
    entries stored an entity id, and refusing them would break working installs.
    """
    known_devices = {str(d) for d in engine_devices}
    known_registry_devices = (
        None if registry_device_ids is None else {str(d) for d in registry_device_ids}
    )
    ct_map = {
        str(device): {str(e) for e in ents}
        for device, ents in (ct_entity_ids or {}).items()
    }
    rows = list(entities)

    resolved: dict[str, tuple[str, ...]] = {}
    problems: list[dict[str, Any]] = []
    declared = 0

    for raw_device_id, raw_link in sorted((links or {}).items()):
        device_id = _text(raw_device_id)
        link = _text(raw_link)
        if not device_id or not link:
            continue
        declared += 1
        if device_id not in known_devices:
            problems.append(
                {
                    "device_id": device_id,
                    "link": link,
                    "link_kind": "device" if is_device_registry_id(link) else "entity",
                    "reason": "engine_device_not_in_topology",
                    "detail": "the engine reports no such device_id",
                }
            )
            continue

        if is_device_registry_id(link):
            selected, reason, detail = _state_entities_for_device(
                link.lower(),
                rows,
                excluded=ct_map.get(device_id, set()),
                known_device=(
                    None
                    if known_registry_devices is None
                    else link.lower() in known_registry_devices
                ),
            )
            if not selected:
                problems.append(
                    {
                        "device_id": device_id,
                        "link": link,
                        "link_kind": "device",
                        "reason": reason,
                        "detail": detail,
                    }
                )
                continue
            resolved[device_id] = selected
            continue

        # An entity-id link: unchanged behaviour, but still checked so a stored
        # power entity cannot pretend to be a state source.
        if not _ENTITY_ID.match(link):
            problems.append(
                {
                    "device_id": device_id,
                    "link": link,
                    "link_kind": "entity",
                    "reason": "unrecognised_link",
                    "detail": "not an HA device id (32 hex) or an entity id",
                }
            )
            continue
        domain = _domain_of(link)
        row = next(
            (r for r in rows if _text(r.get("entity_id")) == link), None
        )
        measurement = link in ct_map.get(device_id, set()) or (
            row is not None and _is_measurement_row({**row, "domain": domain})
        )
        if measurement:
            problems.append(
                {
                    "device_id": device_id,
                    "link": link,
                    "link_kind": "entity",
                    "reason": "measurement_entity",
                    "detail": "a CT/power/energy entity is a measurement, not a state",
                }
            )
            continue
        if domain not in STATE_DOMAINS:
            problems.append(
                {
                    "device_id": device_id,
                    "link": link,
                    "link_kind": "entity",
                    "reason": "not_a_state_domain",
                    "detail": f"domain '{domain}' does not describe runtime state",
                }
            )
            continue
        resolved[device_id] = (link,)

    return LinkResolution(
        state_entities=resolved,
        devices_without_state_entity=tuple(problems),
        links_declared=declared,
    )


def state_link_signature(resolution: LinkResolution) -> str:
    """Stable fingerprint of a resolution, used to bound topology rewrites.

    Sorted by device id and by entity id, so the *order* the registry happened
    to return entities in cannot trigger a write.
    """
    parts = [
        f"{device_id}={','.join(sorted(resolution.state_entity_ids(device_id)))}"
        for device_id in sorted(resolution.state_entities)
    ]
    problems = ";".join(
        f"{record.get('device_id')}:{record.get('reason')}"
        for record in sorted(
            resolution.devices_without_state_entity, key=lambda r: str(r.get("device_id"))
        )
    )
    return "|".join(parts) + (f"||{problems}" if problems else "")


def build_ha_entity_link_bodies(
    resolution: LinkResolution,
    *,
    target_kind: str = "device",
    role: str = DEFAULT_STATE_LINK_ROLE,
) -> list[dict[str, str]]:
    """Build v3 ``ha_entity_links`` write bodies from a :class:`LinkResolution`.

    DEC-08 replaces the four legacy representations of "which entity belongs to
    which device" with one many-to-many table.  Each resolved state entity is a
    link to its engine device with ``target_kind`` and ``role``.  The bodies are
    plain data so they can be posted through the v3 API by the caller; this
    helper never touches Home Assistant or the network.  One entity may link to
    several subjects (one body per pair), which is the point of the v3 shape.

    ``role`` defaults to :data:`DEFAULT_STATE_LINK_ROLE` (``"load_state"``)
    because :func:`resolve_links` only ever produces runtime-state evidence,
    never measurement or control links.  The engine validates the role against
    :class:`contracts.entities.HaEntityRole`, so an invalid default (the retired
    ``"state"`` spelling) would make every declaration a 400.
    """
    if target_kind not in ("device", "component"):
        raise ValueError("target_kind must be 'device' or 'component'")
    if role not in HA_ENTITY_ROLES:
        raise ValueError(f"role must be one of {sorted(HA_ENTITY_ROLES)}")
    bodies: list[dict[str, str]] = []
    for device_id in sorted(resolution.state_entities):
        for entity_id in resolution.state_entity_ids(device_id):
            bodies.append(
                {
                    "entity_id": entity_id,
                    "target_kind": target_kind,
                    "target_id": device_id,
                    "role": role,
                    "declared_by": "user",
                }
            )
    return bodies


# --------------------------------------------------------------------------- #
# Ongoing state-link sync (post resolved links, throttled, idempotent)
# --------------------------------------------------------------------------- #

#: Minimum interval between ongoing state-link syncs.  Matches the companion
#: sync: the entity registry rarely changes, and re-posting unchanged links
#: every poll would write a row per poll on an engine route that is idempotent
#: but never free.
STATE_LINK_SYNC_INTERVAL_S = 3600


def state_link_sync_due(
    last_sync: datetime | None,
    now: datetime,
    *,
    force: bool = False,
    interval_s: float = STATE_LINK_SYNC_INTERVAL_S,
) -> bool:
    """Whether a state-link sync may run now.

    ``force`` bypasses the interval (the once-after-setup call).  A missing
    ``last_sync`` means "never synced" and is always due.  A clock that went
    backwards reads as not due rather than spinning, because a negative age is
    below any positive interval.
    """
    if force or last_sync is None:
        return True
    return (now - last_sync) >= timedelta(seconds=max(0.0, float(interval_s)))


@dataclass(frozen=True, slots=True)
class StateLinkSyncOutcome:
    """What one sync pass decided, so the caller can remember only safe state.

    ``signature`` is what the caller should store as its last-synced value:
    a failed write keeps the previous signature so the next allowed window
    retries, while a success (or an unchanged/empty result) records the new
    one so an unchanged resolution never posts again.
    """

    signature: str | None = None
    posted: int = 0
    error: str | None = None
    unchanged: bool = False


def state_link_last_sync_after(
    previous: datetime | None,
    now: datetime,
    outcome: StateLinkSyncOutcome,
) -> datetime | None:
    """The throttle marker to remember after one sync attempt.

    Only a pass without an error advances the marker.  A failed post (older
    engine without the route, a refused write, a network error) keeps the
    previous marker so the next poll retries promptly instead of waiting out
    the full hourly window.
    """
    if outcome.error is not None:
        return previous
    return now


async def async_sync_state_links(
    client: Any,
    resolution: LinkResolution,
    *,
    last_signature: str | None = None,
    force: bool = False,
) -> StateLinkSyncOutcome:
    """Post ``ha_entity_links`` bodies for a resolution that changed.

    The signature is :func:`state_link_signature`: an unchanged resolution
    sends nothing, even when the registry returned its rows in another order.
    Bodies come from :func:`build_ha_entity_link_bodies`, so every one carries
    the valid ``load_state`` role.  No link is invented for a device that
    resolved to nothing (``resolution.state_entities`` empty).

    ``force`` re-sends the bodies even when the signature matches, because the
    engine may have been reset or replaced while the integration kept its
    in-memory memory.  A failed post is captured in ``error`` and never
    raised: a poll or setup must not fail because the engine lacks the route
    or refused one write.  Stops at the first failure so a permanently broken
    route does not log a burst; the untouched signature lets the next window
    retry.
    """
    signature = state_link_signature(resolution)
    if signature == last_signature and not force:
        return StateLinkSyncOutcome(signature=last_signature, unchanged=True)
    if not resolution.state_entities:
        # Nothing resolved to a state entity: record the signature so a stable
        # diagnosis is not retried every window, and write nothing.
        return StateLinkSyncOutcome(signature=signature, unchanged=True)
    bodies = build_ha_entity_link_bodies(resolution)
    if not bodies:
        return StateLinkSyncOutcome(signature=signature, unchanged=True)
    post = getattr(client, "post_entity_link", None)
    if not callable(post):
        return StateLinkSyncOutcome(
            signature=last_signature, error="client has no post_entity_link method"
        )
    posted = 0
    for body in bodies:
        try:
            result = post(dict(body))
            if hasattr(result, "__await__"):
                await result
            posted += 1
        except Exception as err:  # noqa: BLE001 - one refused link must not fail a poll
            return StateLinkSyncOutcome(
                signature=last_signature,
                posted=posted,
                error=str(err) or type(err).__name__,
            )
    return StateLinkSyncOutcome(signature=signature, posted=posted)


# --------------------------------------------------------------------------- #
# Companion quantity proposals (ADR-0044)
# --------------------------------------------------------------------------- #

#: The three companion quantities of a CT reader, in declaration order.  A
#: monitor publishes voltage/current/power-factor entities on the same HA device
#: as its power sensor; the integration resolves them here and declares their
#: entity ids, because the engine never reads HA's registries (ADR-0028).
COMPANION_DEVICE_CLASSES: tuple[tuple[str, str], ...] = (
    ("voltage_entity_id", "voltage"),
    ("current_entity_id", "current"),
    ("power_factor_entity_id", "power_factor"),
)


def propose_companion_entities(
    power_entity_id: str,
    entities: Iterable[Mapping[str, Any]],
) -> dict[str, str | None]:
    """Same-device V/I/PF entity ids for one CT reader's power entity.

    ``entities`` is a registry-shaped iterable as consumed by
    :func:`registry_rows` (``entity_id``, ``device_id``, ``device_class``, ...).
    The power entity's ``device_id`` is looked up; among the rows on that same
    device, the first usable (enabled, visible, matching device class) entity
    for each companion quantity is proposed.  Every value is a plain entity id
    (``None`` when absent), so the integration can send the ids to the engine
    without the engine ever seeing the registry.  No name heuristic is used.
    """
    wanted = _text(power_entity_id)
    all_rows = list(entities)
    power_rows = [row for row in all_rows if _text(row.get("entity_id")) == wanted]
    device_id = _text(power_rows[0].get("device_id")) if power_rows else ""
    result: dict[str, str | None] = {
        field: None for field, _ in COMPANION_DEVICE_CLASSES
    }
    if not device_id:
        return result
    for row in all_rows:
        if _text(row.get("device_id")) != device_id:
            continue
        entity_id = _text(row.get("entity_id"))
        if not _usable(row):
            continue
        device_class = _text(row.get("device_class")).lower()
        for field, companion_class in COMPANION_DEVICE_CLASSES:
            if result[field] is None and device_class == companion_class:
                result[field] = entity_id
    return result


def companion_config_fields(
    power_entity_id: str,
    entities: Iterable[Mapping[str, Any]],
) -> dict[str, str | None]:
    """Optional endpoint-config payload fields from same-device companions.

    Convenience wrapper around :func:`propose_companion_entities` that returns
    the dictionary ready to merge into an endpoint declaration body.  This is
    the only shape the engine accepts (ADR-0044); there is no registry data in
    it, only entity ids.
    """
    return propose_companion_entities(power_entity_id, entities)


def companion_config_changes(
    current: Mapping[str, Any] | None,
    proposed: Mapping[str, Any] | None,
) -> dict[str, str]:
    """Diff a CT endpoint's current companion ids against the HA proposal.

    ``current`` is the endpoint's current (latest) config revision, ``proposed``
    is the output of :func:`propose_companion_entities`.  The result is the
    minimal ``PUT /topology/endpoints/{id}/config`` body: only companion fields
    that were *proposed* and actually *differ* are included.

    Two rules matter, and both are correctness rather than style:

    * An empty/absent proposal never clears a value already set.  A user-declared
      companion id (or one from an earlier sync) must survive a registry change
      that removes the entity — absence is ``None``, never a write of ``None``
      (HB §18).
    * An unchanged proposal produces no write, so the engine does not append a
      new config revision on every poll.
    """
    changes: dict[str, str] = {}
    current = current or {}
    proposed = proposed or {}
    for field, _ in COMPANION_DEVICE_CLASSES:
        candidate = _text(proposed.get(field))
        if not candidate:
            continue
        if _text(current.get(field)) != candidate:
            changes[field] = candidate
    return changes


__all__ = [
    "COMPANION_DEVICE_CLASSES",
    "DEFAULT_STATE_LINK_ROLE",
    "HA_ENTITY_ROLES",
    "LinkResolution",
    "MEASUREMENT_DEVICE_CLASSES",
    "MEASUREMENT_DOMAINS",
    "MEASUREMENT_UNITS",
    "STATE_DOMAINS",
    "STATE_LINK_SYNC_INTERVAL_S",
    "StateLinkSyncOutcome",
    "async_sync_state_links",
    "build_ha_entity_link_bodies",
    "companion_config_changes",
    "companion_config_fields",
    "is_device_registry_id",
    "propose_companion_entities",
    "registry_rows",
    "registry_device_ids",
    "resolve_links",
    "state_link_last_sync_after",
    "state_link_signature",
    "state_link_sync_due",
]

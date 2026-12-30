"""Conservative endpoint rename reconciliation (dev.50).

Home Assistant lets users rename an integration's entities (changing the
``entity_id``); the engine stores a :class:`MeasurementEndpoint`'s ``entity_id``
once at discovery, so after a rename the stored row points at an entity id HA
no longer publishes.  The endpoint resolver then never matches a live power
entity and the CT readers go silent.

Why this is a separate, conservative pass
-----------------------------------------
Re-running discovery would create a duplicate set of endpoints with new names,
lose scope confirmations and config revisions, and silently change the
endpoint ids other subsystems reference.  Instead, this module reconciles an
*existing* endpoint row against what Home Assistant currently publishes: it
only ever rewrites ``entity_id``, and only when the evidence is unambiguous.

The rules
---------
* An endpoint whose stored ``entity_id`` is present in the HA state snapshot or
  entity registry is **present** and is left alone.
* Only **missing CT endpoints with a ``panel_id``** are candidates.  A confirmed
  smart plug (``panel_id is None``) is never rebound here: its candidate
  endpoint was user-confirmed and is not tied to a multi-channel panel.
* The candidate pool is the power entities belonging to the panel's hardware
  device(s) whose ``name_by_user or name`` maps through
  :func:`~.discovery._panel_prefix` to that panel id.  Own-output entities,
  aggregate totals, and non-power units are excluded, as is any entity id
  already referenced by another endpoint.
* The endpoint's stem is its ``endpoint_id`` without the ``panel_id + "_"``
  prefix.  A candidate matches when its object id (minus ``_power``) is the
  stem or ends with ``_<stem>`` (token boundary).  A panel-feed leg ``l<N>``
  (the endpoint id ends in ``_l<N>``) also matches the panel's own
  ``...ct<N>_power`` feed entity (the monitor's ``ct1``/``ct2`` pair).
* The match must be **unique**: zero candidates gives ``no_candidate``, two or
  more gives ``ambiguous_candidate``.  If two missing endpoints resolve to the
  same candidate entity, both are refused with ``duplicate_target``.
* The function is pure and deterministic: inputs are the stored endpoint rows
  (dicts with ``endpoint_id``, ``entity_id``, ``kind``, ``panel_id``),
  the HA state snapshot and the HA registries (``entities`` and ``devices``).
  It returns proposed changes and unresolved rows; it never touches storage.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from .discovery import _AGGREGATE_SUFFIXES, _CT_LEG, _object_id, _panel_prefix
from .normalize import canonical_unit, is_own_entity

__all__ = [
    "EndpointRebinding",
    "EndpointReconcileResult",
    "UnresolvedEndpoint",
    "reconcile_endpoint_entities",
]

#: Normalised power units accepted for candidate entities (same as discovery).
_POWER_UNITS = ("W", "kW")


@dataclass(frozen=True, slots=True)
class EndpointRebinding:
    """One proposed ``entity_id`` rewrite for a stored endpoint."""

    endpoint_id: str
    old_entity_id: str
    new_entity_id: str

    def as_dict(self) -> dict[str, str]:
        return {
            "endpoint_id": self.endpoint_id,
            "old_entity_id": self.old_entity_id,
            "new_entity_id": self.new_entity_id,
        }

    def __getitem__(self, key: str) -> str:
        return getattr(self, key)


@dataclass(frozen=True, slots=True)
class UnresolvedEndpoint:
    """A missing endpoint left untouched, with the reason it was not rebound."""

    endpoint_id: str
    entity_id: str
    reason: str

    def as_dict(self) -> dict[str, str]:
        return {
            "endpoint_id": self.endpoint_id,
            "entity_id": self.entity_id,
            "reason": self.reason,
        }

    def __getitem__(self, key: str) -> str:
        return getattr(self, key)


@dataclass(frozen=True, slots=True)
class EndpointReconcileResult:
    """Outcome of one pure reconciliation pass."""

    rebound: tuple[EndpointRebinding, ...] = field(default_factory=tuple)
    unresolved: tuple[UnresolvedEndpoint, ...] = field(default_factory=tuple)


def _registries(registries: Mapping[str, Any] | None) -> tuple[dict[str, dict[str, Any]],
                                                              dict[str, dict[str, Any]]]:
    """Return ``(entities_by_id, devices_by_id)`` from the HA registries."""
    entities: dict[str, dict[str, Any]] = {}
    devices: dict[str, dict[str, Any]] = {}
    if not isinstance(registries, Mapping):
        return entities, devices
    raw_entities = registries.get("entities")
    if isinstance(raw_entities, Iterable) and not isinstance(raw_entities, (str, bytes, Mapping)):
        for entry in raw_entities:
            if isinstance(entry, Mapping) and entry.get("entity_id"):
                entities[str(entry["entity_id"])] = dict(entry)
    raw_devices = registries.get("devices")
    if isinstance(raw_devices, Iterable) and not isinstance(raw_devices, (str, bytes, Mapping)):
        for entry in raw_devices:
            if isinstance(entry, Mapping) and entry.get("id"):
                devices[str(entry["id"])] = dict(entry)
    return entities, devices


def _state_entities(states: Iterable[Mapping[str, Any]] | None) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for state in states or ():
        if isinstance(state, Mapping) and isinstance(state.get("entity_id"), str):
            out[state["entity_id"]] = dict(state)
    return out


def _is_power_entity(
    entity_id: str,
    state: Mapping[str, Any] | None,
    entry: Mapping[str, Any],
) -> bool:
    """Whether an HA entity reads power (never own output, totals or energy)."""
    if is_own_entity(entity_id, entry.get("platform")):
        return False
    if _object_id(entity_id).endswith(_AGGREGATE_SUFFIXES):
        return False
    attributes = (state or {}).get("attributes")
    attributes = attributes if isinstance(attributes, Mapping) else {}
    unit = canonical_unit(attributes.get("unit_of_measurement"))
    # The registry entry carries no unit; a discovered power entity may not be
    # in the state snapshot (unavailable).  Only a unit-bearing state can be
    # classified, and an unknown/absent unit is conservative: not a candidate.
    if unit is not None and unit not in _POWER_UNITS:
        return False
    if unit is None:
        # State absent or unit-less: fall back to the entity name shape the
        # registry exposes, never a bare guess at the unit.
        return _object_id(entity_id).endswith("_power")
    return True


def _matches_candidate(object_id: str, stem: str, panel_id: str) -> bool:
    """Exact or token-boundary suffix match, plus the panel-feed ``l<N>`` rule."""
    base = object_id[:-6] if object_id.endswith("_power") else object_id
    if base == stem or base.endswith("_" + stem):
        return True
    if stem.startswith("l") and stem[1:].isdigit():
        leg = int(stem[1:])
        match = _CT_LEG.match(object_id)
        if match is not None and int(match.group("leg")) == leg:
            cand_stem = match.group("stem") or ""
            # The panel's own feed entities are ``<panel>_ctN_power`` or a
            # room-prefixed ``<room>_<panel>_ctN_power``; a load's ``_ctN``
            # (``kitchen_plug_ct1``) is a circuit leg, not the panel feed.
            return (
                cand_stem == ""
                or cand_stem == panel_id
                or cand_stem.endswith("_" + panel_id)
            )
    return False


def _stem_for(endpoint_id: str, panel_id: str) -> str:
    prefix = f"{panel_id}_"
    return endpoint_id[len(prefix):] if endpoint_id.startswith(prefix) else endpoint_id


def reconcile_endpoint_entities(
    stored_endpoints: Iterable[Mapping[str, Any]],
    states: Iterable[Mapping[str, Any]] | None,
    registries: Mapping[str, Any] | None,
    *,
    now: datetime | None = None,
) -> EndpointReconcileResult:
    """Propose conservative ``entity_id`` rebindings for renamed CT endpoints.

    ``now`` is accepted for a uniform injected-clock call shape (and future
    evidence stamps); the reconciliation itself is deterministic and
    time-independent.  The inputs are never mutated.
    """
    del now  # deterministic: no wall clock is read
    rows = [dict(row) for row in stored_endpoints if isinstance(row, Mapping)]
    if not rows:
        return EndpointReconcileResult()

    registry_entities, registry_devices = _registries(registries)
    state_entities = _state_entities(states)
    if not registry_entities and not state_entities:
        # Home Assistant has not answered yet: nothing to reconcile against.
        return EndpointReconcileResult()
    present = set(registry_entities) | set(state_entities)

    used_entity_ids = {
        str(row["entity_id"]) for row in rows if row.get("entity_id")
    }

    # Panel id -> hardware device ids whose name maps to that panel.
    devices_by_panel: dict[str, list[str]] = {}
    for device_id, device in sorted(registry_devices.items()):
        name = str(device.get("name_by_user") or device.get("name") or "")
        if not name:
            continue
        devices_by_panel.setdefault(_panel_prefix(name), []).append(device_id)

    # Hardware device id -> power entity ids on that device.
    power_by_device: dict[str, list[str]] = {}
    for entity_id, entry in sorted(registry_entities.items()):
        device_id = entry.get("device_id")
        if not isinstance(device_id, str) or not device_id:
            continue
        if not _is_power_entity(entity_id, state_entities.get(entity_id), entry):
            continue
        power_by_device.setdefault(device_id, []).append(entity_id)
    # States may carry a power entity absent from the registry snapshot; the
    # registry is still required to know its device, so only devices already
    # known through the registry contribute.

    proposals: list[EndpointRebinding] = []
    unresolved: list[UnresolvedEndpoint] = []
    for row in rows:
        endpoint_id = str(row.get("endpoint_id") or "")
        old_entity = str(row.get("entity_id") or "")
        if not endpoint_id:
            continue
        if not old_entity or old_entity in present:
            # Present in HA (state snapshot or entity registry): nothing to do.
            continue
        kind = str(getattr(row.get("kind"), "value", row.get("kind")) or "")
        panel_id = row.get("panel_id")
        if kind != "ct" or not panel_id or endpoint_id.startswith("plug_"):
            # A confirmed smart plug (no panel_id) is never rebound here, and
            # no other kind has a panel stem to match on.
            continue
        panel = str(panel_id)
        stem = _stem_for(endpoint_id, panel)
        pool: list[str] = []
        for device_id in devices_by_panel.get(panel, []):
            pool.extend(power_by_device.get(device_id, []))
        candidates = sorted({
            entity_id
            for entity_id in pool
            if entity_id not in used_entity_ids
            and _matches_candidate(_object_id(entity_id), stem, panel)
        })
        if not candidates:
            unresolved.append(UnresolvedEndpoint(endpoint_id, old_entity, "no_candidate"))
            continue
        if len(candidates) > 1:
            unresolved.append(UnresolvedEndpoint(endpoint_id, old_entity, "ambiguous_candidate"))
            continue
        proposals.append(EndpointRebinding(endpoint_id, old_entity, candidates[0]))

    # Two missing endpoints resolving to the same live entity is a conflict:
    # neither is safe to rebind.
    targets = Counter(item.new_entity_id for item in proposals)
    duplicate_targets = {target for target, count in targets.items() if count > 1}
    final_rebound: list[EndpointRebinding] = []
    for item in proposals:
        if item.new_entity_id in duplicate_targets:
            unresolved.append(UnresolvedEndpoint(item.endpoint_id, item.old_entity_id, "duplicate_target"))
        else:
            final_rebound.append(item)

    final_rebound.sort(key=lambda item: item.endpoint_id)
    unresolved.sort(key=lambda item: item.endpoint_id)
    return EndpointReconcileResult(tuple(final_rebound), tuple(unresolved))

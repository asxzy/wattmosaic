"""Conservative HA rename reconciliation for stale ``load_state`` links (dev.56).

Home Assistant lets a user rename an entity, which changes its ``entity_id``.
``reconcile_endpoint_entities`` (dev.50) only repairs ``power_measurement``
links.  A renamed light/switch/binary_sensor leaves the device's
``ha_entity_links`` row pointing at an entity id HA no longer publishes, so
every live state change of the renamed entity arrives unlinked and can never
reach the dev.55 clean single-candidate path.

This pass is deliberately conservative and append-only:

* Only open (``valid_until IS NULL``) ``load_state`` links with
  ``target_kind='device'`` whose entity id is absent from both the HA state
  snapshot and the entity registry are candidates.
* A link whose entity is present in HA is never touched.
* A live same-domain entity is a candidate only when its registry entry
  exists (with a ``device_id``), it is not linked to any subject, it is not
  already chosen by another repair, and the normalized token match against
  the stale entity/target is strong and *unique*.  Observational evidence (an
  unlinked HA event for the entity) allows a moderate normalized-token match
  (Jaccard >= 0.6) and outranks any candidate without one; without it the
  registry/device identity alone must be near-exact (Jaccard >= 0.9).  Two
  plausible candidates, or none, leave the link untouched and report
  ``unresolved`` (no guessing).
* The old link is closed at ``max(now, valid_from + 1us)`` and a new link with
  the same target and ``declared_by`` is appended; a user-declared link keeps
  ``declared_by='user'`` because the HA rename is a fact, not a re-declaration.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

__all__ = [
    "LinkRebinding",
    "LinkReconcileResult",
    "UnresolvedLink",
    "reconcile_load_state_links",
]

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_OBSERVED_MIN_SCORE = 0.6
#: Registry-only matches (no unlinked event observed) must be near-exact: a
#: look-alike sibling such as a ``_2`` duplicate must never be guessed.
_REGISTRY_MIN_SCORE = 0.9
_MARGIN = 0.05
#: Fraction of the old entity's tokens a rename must retain.  The toilet rename
#: (basement_bathroom_..._toilet_pot_lights -> master_ensuite_bathroom_...)
#: dropped 3 of 7 tokens (Jaccard 0.714, containment 0.571), so a pure Jaccard
#: floor is too blunt; the observed event is what makes it unambiguous.
_OBSERVED_CONTAINMENT = 0.5


@dataclass(frozen=True, slots=True)
class LinkRebinding:
    """One proposed ``load_state`` link repoint."""

    old_entity_id: str
    new_entity_id: str
    target_id: str
    declared_by: str
    ha_device_id: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "old_entity_id": self.old_entity_id,
            "new_entity_id": self.new_entity_id,
            "target_id": self.target_id,
            "declared_by": self.declared_by,
        }

    def __getitem__(self, key: str) -> Any:
        return getattr(self, key)


@dataclass(frozen=True, slots=True)
class UnresolvedLink:
    """A stale link left untouched, with the reason."""

    entity_id: str
    target_id: str
    reason: str

    def as_dict(self) -> dict[str, str]:
        return {
            "entity_id": self.entity_id,
            "target_id": self.target_id,
            "reason": self.reason,
        }

    def __getitem__(self, key: str) -> str:
        return getattr(self, key)


@dataclass(frozen=True, slots=True)
class LinkReconcileResult:
    rebindings: tuple[LinkRebinding, ...] = field(default_factory=tuple)
    unresolved: tuple[UnresolvedLink, ...] = field(default_factory=tuple)


def _stem(token: str) -> str:
    if len(token) > 3 and token.endswith("s"):
        return token[:-1]
    return token


def _tokens(text: str) -> frozenset[str]:
    return frozenset(_stem(token) for token in _TOKEN_RE.findall(str(text).lower()))


def _entity_tokens(entity_id: str) -> frozenset[str]:
    object_id = entity_id.split(".", 1)[1] if "." in entity_id else entity_id
    return _tokens(object_id)


def _target_tokens(target_id: str, old_entity_id: str) -> frozenset[str]:
    slug = str(target_id)
    if slug.startswith("dev_auto_"):
        slug = slug[len("dev_auto_"):]
    return _tokens(slug) | _entity_tokens(old_entity_id)


def _registries(
    registries: Mapping[str, Any] | None,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    entities: dict[str, dict[str, Any]] = {}
    devices: dict[str, dict[str, Any]] = {}
    if not isinstance(registries, Mapping):
        return entities, devices
    raw_entities = registries.get("entities")
    if isinstance(raw_entities, Iterable) and not isinstance(
        raw_entities, (str, bytes, Mapping)
    ):
        for entry in raw_entities:
            if isinstance(entry, Mapping) and entry.get("entity_id"):
                entities[str(entry["entity_id"])] = dict(entry)
    raw_devices = registries.get("devices")
    if isinstance(raw_devices, Iterable) and not isinstance(
        raw_devices, (str, bytes, Mapping)
    ):
        for entry in raw_devices:
            if isinstance(entry, Mapping) and entry.get("id"):
                devices[str(entry["id"])] = dict(entry)
    return entities, devices


def _states(states: Iterable[Mapping[str, Any]] | None) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for state in states or ():
        if isinstance(state, Mapping) and isinstance(state.get("entity_id"), str):
            out[state["entity_id"]] = dict(state)
    return out


def _state_friendly_name(state: Mapping[str, Any] | None) -> str:
    if not isinstance(state, Mapping):
        return ""
    attrs = state.get("attributes")
    if not isinstance(attrs, Mapping):
        return ""
    value = attrs.get("friendly_name")
    return str(value) if value else ""


def _similarity(left: frozenset[str], right: frozenset[str]) -> float:
    """Jaccard similarity of normalized stale and candidate token sets."""
    if not left or not right:
        return 0.0
    return len(left & right) / len(left | right)


def _containment(left: frozenset[str], right: frozenset[str]) -> float:
    """Share of the old entity's tokens retained by the candidate."""
    if not left or not right:
        return 0.0
    return len(left & right) / len(left)


def _candidate_tokens(
    entity_id: str,
    entry: Mapping[str, Any],
    state: Mapping[str, Any] | None,
    devices: Mapping[str, Mapping[str, Any]],
) -> frozenset[str]:
    tokens = set(_entity_tokens(entity_id))
    device = devices.get(str(entry.get("device_id") or "")) or {}
    for text in (
        device.get("name_by_user"),
        device.get("name"),
        _state_friendly_name(state),
    ):
        if text:
            tokens |= _tokens(str(text))
    return frozenset(tokens)


def _candidate_score(
    stale_tokens: frozenset[str],
    entity_id: str,
    entry: Mapping[str, Any],
    state: Mapping[str, Any] | None,
    devices: Mapping[str, Mapping[str, Any]],
) -> float:
    return _similarity(
        stale_tokens, _candidate_tokens(entity_id, entry, state, devices)
    )


def reconcile_load_state_links(
    open_links: Iterable[Mapping[str, Any]],
    states: Iterable[Mapping[str, Any]] | None,
    registries: Mapping[str, Any] | None,
    *,
    linked_entity_ids: Iterable[str] = (),
    unlinked_event_entities: Iterable[str] = (),
    now: datetime | None = None,
) -> LinkReconcileResult:
    """Propose conservative repoints of stale open ``load_state`` device links."""
    del now  # pure and deterministic; the caller stamps valid_from/until
    rows = [dict(row) for row in open_links if isinstance(row, Mapping)]
    if not rows:
        return LinkReconcileResult()

    registry_entities, registry_devices = _registries(registries)
    state_entities = _states(states)
    if not registry_entities and not state_entities:
        return LinkReconcileResult()
    present = set(registry_entities) | set(state_entities)
    linked = {str(entity) for entity in linked_entity_ids if entity}
    observed = {str(entity) for entity in unlinked_event_entities if entity}

    stale: list[dict[str, Any]] = []
    for row in rows:
        if str(row.get("role") or "") != "load_state":
            continue
        if str(row.get("target_kind") or "device") != "device":
            continue
        if row.get("valid_until") is not None:
            continue
        old = str(row.get("entity_id") or "")
        target = str(row.get("target_id") or "")
        if not old or not target:
            continue
        if old in present:
            continue
        stale.append(row)
    if not stale:
        return LinkReconcileResult()
    stale.sort(key=lambda row: (str(row["entity_id"]), str(row["target_id"])))

    # Candidate pool: a live, same-domain entity with a registry entry.  An
    # entity already linked to another subject is never stolen; ``linked``
    # therefore only excludes real foreign links, not the stale row itself
    # (which is in ``stale_entity_ids``).
    stale_entity_ids = {str(row["entity_id"]) for row in stale}
    pool_by_domain: dict[str, list[str]] = {}
    for entity_id, entry in sorted(registry_entities.items()):
        if entity_id in linked and entity_id not in stale_entity_ids:
            continue
        if not entry.get("device_id"):
            continue
        domain = entity_id.split(".", 1)[0]
        pool_by_domain.setdefault(domain, []).append(entity_id)

    proposals: list[tuple[LinkRebinding, dict[str, Any]]] = []
    unresolved: list[UnresolvedLink] = []
    claimed: set[str] = set()
    for row in stale:
        old = str(row["entity_id"])
        target = str(row["target_id"])
        domain = old.split(".", 1)[0]
        stale_tokens = _target_tokens(target, old)
        scored: list[tuple[float, str, bool]] = []
        for candidate in pool_by_domain.get(domain, ()):
            if candidate in claimed:
                continue
            entry = registry_entities[candidate]
            score = _candidate_score(
                stale_tokens,
                candidate,
                entry,
                state_entities.get(candidate),
                registry_devices,
            )
            is_observed = candidate in observed
            if is_observed:
                retained = _containment(stale_tokens, _candidate_tokens(candidate, entry, state_entities.get(candidate), registry_devices))
                accepted = score >= _OBSERVED_MIN_SCORE or retained >= _OBSERVED_CONTAINMENT
            else:
                accepted = score >= _REGISTRY_MIN_SCORE
            if accepted:
                scored.append((score, candidate, is_observed))
        # An observed unlinked event is direct evidence that this entity's
        # state changes currently fail to resolve; it outranks a look-alike
        # that merely resembles the old name.
        observed_scored = [item for item in scored if item[2]]
        if observed_scored:
            scored = observed_scored
        scored.sort(key=lambda item: (-item[0], item[1]))
        if not scored:
            unresolved.append(UnresolvedLink(old, target, "no_candidate"))
            continue
        if len(scored) > 1 and scored[0][0] - scored[1][0] < _MARGIN:
            unresolved.append(UnresolvedLink(old, target, "ambiguous_candidate"))
            continue
        # The same candidate must not be claimed by two stale links.
        best_score, best, _is_observed = scored[0]
        competitors = {c for s, c, _o in scored if s == best_score}
        if len(competitors) > 1:
            unresolved.append(UnresolvedLink(old, target, "ambiguous_candidate"))
            continue
        claimed.add(best)
        entry = registry_entities[best]
        proposals.append(
            (
                LinkRebinding(
                    old_entity_id=old,
                    new_entity_id=best,
                    target_id=target,
                    declared_by=str(row.get("declared_by") or "discovery"),
                    ha_device_id=str(entry.get("device_id") or "") or None,
                ),
                row,
            )
        )

    # Refuse duplicate targets if two stale links resolved to the same entity.
    counts: dict[str, int] = {}
    for item, _row in proposals:
        counts[item.new_entity_id] = counts.get(item.new_entity_id, 0) + 1
    final: list[LinkRebinding] = []
    for item, _row in proposals:
        if counts.get(item.new_entity_id, 0) > 1:
            unresolved.append(
                UnresolvedLink(item.old_entity_id, item.target_id, "duplicate_target")
            )
        else:
            final.append(item)
    # A stale entity with multiple open links to different targets: the first
    # deterministic target wins per old entity id only when fully safe.  If
    # the same old entity appears twice, refuse both (a split link is not a
    # rename we can resolve deterministically).
    old_counts: dict[str, int] = {}
    for row in stale:
        key = str(row["entity_id"])
        old_counts[key] = old_counts.get(key, 0) + 1
    if any(count > 1 for count in old_counts.values()):
        kept: list[LinkRebinding] = []
        for item in final:
            if old_counts.get(item.old_entity_id, 0) > 1:
                unresolved.append(
                    UnresolvedLink(item.old_entity_id, item.target_id, "ambiguous_candidate")
                )
            else:
                kept.append(item)
        final = kept

    final.sort(key=lambda item: (item.old_entity_id, item.target_id))
    unresolved.sort(key=lambda item: (item.entity_id, item.target_id))
    return LinkReconcileResult(tuple(final), tuple(unresolved))

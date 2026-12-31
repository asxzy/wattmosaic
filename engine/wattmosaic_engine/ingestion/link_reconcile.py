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
  snapshot and the entity registry are candidates (stale-link pass).
* A link whose entity is present in HA is never touched by the stale-link
  pass.  dev.57 adds a separate, equally conservative *repair* pass for an
  already-live link whose live entity name no longer matches the device's own
  stored name (``physical_devices.name``): when exactly one live, unlinked
  entity's name equals the device name, the link is repointed.
* Signal priority (dev.57): the device's stored name compared with the live
  entity's friendly/registry name is decisive.  An exact name match (string
  equality, then token-set equality after stemming) beats everything.  An
  observed unlinked event is only supporting evidence: it requires a name
  Jaccard >= 0.6 (containment alone is no longer accepted) and is ignored when
  the observed set looks like a bulk state burst.  It can never outrank an
  exact-name candidate.  Without an observation a registry-only match must be
  near-exact (Jaccard >= 0.9).
* Two plausible candidates, or none, leave the link untouched and report
  ``unresolved`` (no guessing).
* The old link is closed at ``max(now, valid_from + 1us)`` and a new link with
  the same target and ``declared_by`` is appended.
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
    "live_entity_name_matches",
    "reconcile_load_state_links",
    "repair_mismatched_load_state_links",
]

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_OBSERVED_MIN_SCORE = 0.6
#: Registry-only matches (no unlinked event observed) must be near-exact: a
#: look-alike sibling such as a ``_2`` duplicate must never be guessed.
_REGISTRY_MIN_SCORE = 0.9
_MARGIN = 0.05
#: If more than this many entities have recent unlinked non-toggle events, the
#: observation is a bulk reconnect/relogin burst and is not rename evidence.
_OBSERVED_BURST_LIMIT = 20

# Exact-name levels (higher is stronger).
_LEVEL_NONE = 0
_LEVEL_OBSERVED = 1
_LEVEL_TOKEN_EXACT = 2
_LEVEL_STRING_EXACT = 3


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


def _norm_name(text: str) -> str:
    """Lowercase, punctuation-collapsed name string for exact comparisons."""
    return " ".join(_TOKEN_RE.findall(str(text).lower()))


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


def _candidate_names(
    entity_id: str,
    entry: Mapping[str, Any],
    state: Mapping[str, Any] | None,
    devices: Mapping[str, Mapping[str, Any]],
) -> list[str]:
    """Non-empty live names for one candidate entity (registry + state)."""
    names: list[str] = []
    for text in (entry.get("name"), entry.get("original_name")):
        if text:
            names.append(str(text))
    device = devices.get(str(entry.get("device_id") or "")) or {}
    for text in (device.get("name_by_user"), device.get("name")):
        if text:
            names.append(str(text))
    friendly = _state_friendly_name(state)
    if friendly:
        names.append(friendly)
    return names


def _candidate_name_tokens(
    entity_id: str,
    entry: Mapping[str, Any],
    state: Mapping[str, Any] | None,
    devices: Mapping[str, Mapping[str, Any]],
) -> frozenset[str]:
    tokens: set[str] = set()
    for name in _candidate_names(entity_id, entry, state, devices):
        tokens |= _tokens(name)
    return frozenset(tokens)


def _candidate_tokens(
    entity_id: str,
    entry: Mapping[str, Any],
    state: Mapping[str, Any] | None,
    devices: Mapping[str, Mapping[str, Any]],
) -> frozenset[str]:
    tokens = set(_entity_tokens(entity_id))
    tokens |= _candidate_name_tokens(entity_id, entry, state, devices)
    return frozenset(tokens)


def _name_exact_level(device_name: str, names: Iterable[str]) -> int:
    """How exactly a candidate's live name matches the device stored name."""
    wanted = _norm_name(device_name)
    if not wanted:
        return _LEVEL_NONE
    wanted_tokens = _tokens(device_name)
    best = _LEVEL_NONE
    for name in names:
        if _norm_name(name) == wanted:
            return _LEVEL_STRING_EXACT
        if wanted_tokens and _tokens(name) == wanted_tokens:
            best = max(best, _LEVEL_TOKEN_EXACT)
    return best


def _devices_by_id(
    device_names: Mapping[str, str] | None,
) -> dict[str, str]:
    if not isinstance(device_names, Mapping):
        return {}
    return {
        str(key): str(value)
        for key, value in device_names.items()
        if key and value and str(value).strip()
    }


def live_entity_name_matches(
    entity_id: str,
    device_name: str,
    states: Iterable[Mapping[str, Any]] | None,
    registries: Mapping[str, Any] | None,
) -> bool | None:
    """Does a live entity's friendly/registry name equal ``device_name``?

    Returns ``None`` when the entity's live names are unknown (so callers do
    not mistake missing cache data for a mismatch), ``True`` on a normalized
    name equality (string or stemmed token set) and ``False`` otherwise.
    """
    if not device_name:
        return None
    registry_entities, registry_devices = _registries(registries)
    state_entities = _states(states)
    names = _candidate_names(
        entity_id,
        registry_entities.get(entity_id, {}),
        state_entities.get(entity_id),
        registry_devices,
    )
    if not names:
        return None
    return _name_exact_level(device_name, names) >= _LEVEL_TOKEN_EXACT


def reconcile_load_state_links(
    open_links: Iterable[Mapping[str, Any]],
    states: Iterable[Mapping[str, Any]] | None,
    registries: Mapping[str, Any] | None,
    *,
    linked_entity_ids: Iterable[str] = (),
    unlinked_event_entities: Iterable[str] = (),
    device_names: Mapping[str, str] | None = None,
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
    names_by_device = _devices_by_id(device_names)
    observed = {str(entity) for entity in unlinked_event_entities if entity}
    if len(observed) > _OBSERVED_BURST_LIMIT:
        # A bulk unlinked state burst means almost every entity looks
        # "observed"; it is not evidence of a rename.
        observed = set()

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
        device_name = names_by_device.get(target, "")
        device_tokens = _tokens(device_name) if device_name else stale_tokens
        scored: list[tuple[int, float, str]] = []
        for candidate in pool_by_domain.get(domain, ()):
            if candidate in claimed:
                continue
            entry = registry_entities[candidate]
            state = state_entities.get(candidate)
            names = _candidate_names(candidate, entry, state, registry_devices)
            name_tokens = frozenset().union(*(_tokens(n) for n in names)) if names else frozenset()
            combined = _similarity(
                stale_tokens, _candidate_tokens(candidate, entry, state, registry_devices)
            )
            device_name_jaccard = (
                _similarity(device_tokens, name_tokens) if name_tokens else 0.0
            )
            name_jaccard = device_name_jaccard
            exact_level = _name_exact_level(device_name, names) if device_name else 0
            is_observed = candidate in observed
            if exact_level:
                level = exact_level
                score = 1.0
            elif is_observed and (
                name_jaccard >= _OBSERVED_MIN_SCORE
                if device_name
                else combined >= _OBSERVED_MIN_SCORE
            ):
                level = _LEVEL_OBSERVED
                score = max(combined, name_jaccard)
            elif not is_observed and combined >= _REGISTRY_MIN_SCORE:
                # Registry-only: the combined entity-id + name similarity must
                # be near-exact.  A look-alike ``_2`` sibling shares the device
                # name but adds a token to its entity id, so a name-only match
                # would wrongly accept it.
                level = _LEVEL_NONE
                score = combined
            else:
                continue
            scored.append((level, score, candidate))
        if not scored:
            unresolved.append(UnresolvedLink(old, target, "no_candidate"))
            continue
        top_level = max(item[0] for item in scored)
        scored = [item for item in scored if item[0] == top_level]
        scored.sort(key=lambda item: (-item[1], item[2]))
        if len(scored) > 1 and scored[0][1] - scored[1][1] < _MARGIN:
            unresolved.append(UnresolvedLink(old, target, "ambiguous_candidate"))
            continue
        _level, best_score, best = scored[0]
        competitors = {c for _l, s, c in scored if s == best_score}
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


def repair_mismatched_load_state_links(
    open_links: Iterable[Mapping[str, Any]],
    states: Iterable[Mapping[str, Any]] | None,
    registries: Mapping[str, Any] | None,
    *,
    device_names: Mapping[str, str] | None = None,
    linked_entity_ids: Iterable[str] = (),
    now: datetime | None = None,
) -> LinkReconcileResult:
    """Repair already-live links whose entity name disagrees with the device.

    dev.57: an earlier reconciliation pass could point a live ``load_state``
    link at a token-overlapping but wrong room.  When the device has a stored
    name and the linked live entity's name does not match it, but exactly one
    live, currently-unlinked same-domain entity's name matches it exactly
    (string equality preferred, then stemmed token-set equality), propose a
    repoint.  Correct links, tiles with no exact successor and ambiguous ties
    are left untouched (the latter two reported as unresolved).
    """
    del now  # pure and deterministic; the caller stamps valid_from/until
    rows = [dict(row) for row in open_links if isinstance(row, Mapping)]
    if not rows:
        return LinkReconcileResult()
    names_by_device = _devices_by_id(device_names)
    if not names_by_device:
        return LinkReconcileResult()
    registry_entities, registry_devices = _registries(registries)
    state_entities = _states(states)
    if not registry_entities and not state_entities:
        return LinkReconcileResult()
    present = set(registry_entities) | set(state_entities)
    linked = {str(entity) for entity in linked_entity_ids if entity}

    live_rows: list[dict[str, Any]] = []
    for row in rows:
        if str(row.get("role") or "") != "load_state":
            continue
        if str(row.get("target_kind") or "device") != "device":
            continue
        if row.get("valid_until") is not None:
            continue
        entity = str(row.get("entity_id") or "")
        target = str(row.get("target_id") or "")
        if not entity or not target or entity not in present:
            continue
        if target not in names_by_device:
            continue
        live_rows.append(row)
    if not live_rows:
        return LinkReconcileResult()
    live_rows.sort(key=lambda row: (str(row["entity_id"]), str(row["target_id"])))

    # Rows whose live entity name disagrees with the device's stored name.
    # Their current entities are freed by this pass (the row is closed in the
    # same append-only write), so a successor that is currently mis-linked to
    # another device can still be repointed to its correct device in one pass.
    mismatched: dict[tuple[str, str], str] = {}
    for row in live_rows:
        entity = str(row["entity_id"])
        target = str(row["target_id"])
        device_name = names_by_device[target]
        current_names = _candidate_names(
            entity,
            registry_entities.get(entity, {}),
            state_entities.get(entity),
            registry_devices,
        )
        if not current_names:
            # Live names unknown: never judge a mismatch from missing data.
            continue
        if _name_exact_level(device_name, current_names) >= _LEVEL_TOKEN_EXACT:
            continue
        mismatched[(entity, target)] = device_name
    if not mismatched:
        return LinkReconcileResult()
    freed_entities = {entity for entity, _target in mismatched}

    claimed: set[str] = set()
    proposals: list[LinkRebinding] = []
    unresolved: list[UnresolvedLink] = []
    for row in live_rows:
        entity = str(row["entity_id"])
        target = str(row["target_id"])
        mismatch_name = mismatched.get((entity, target))
        if mismatch_name is None:
            continue
        domain = entity.split(".", 1)[0]
        exact: list[tuple[int, str]] = []
        for candidate in sorted(present):
            if candidate == entity or candidate in claimed:
                continue
            if candidate in linked and candidate not in freed_entities:
                continue
            if candidate.split(".", 1)[0] != domain:
                continue
            entry = registry_entities.get(candidate)
            state = state_entities.get(candidate)
            if entry is None and state is None:
                continue
            names = _candidate_names(candidate, entry or {}, state, registry_devices)
            level = _name_exact_level(mismatch_name, names)
            if level >= _LEVEL_TOKEN_EXACT:
                exact.append((level, candidate))
        if not exact:
            unresolved.append(UnresolvedLink(entity, target, "name_mismatch_no_successor"))
            continue
        top = max(level for level, _c in exact)
        top_candidates = [c for level, c in exact if level == top]
        if len(top_candidates) > 1:
            unresolved.append(UnresolvedLink(entity, target, "ambiguous_candidate"))
            continue
        best = top_candidates[0]
        claimed.add(best)
        entry = registry_entities.get(best) or {}
        proposals.append(
            LinkRebinding(
                old_entity_id=entity,
                new_entity_id=best,
                target_id=target,
                declared_by=str(row.get("declared_by") or "discovery"),
                ha_device_id=str(entry.get("device_id") or "") or None,
            )
        )

    proposals.sort(key=lambda item: (item.old_entity_id, item.target_id))
    unresolved.sort(key=lambda item: (item.entity_id, item.target_id))
    return LinkReconcileResult(tuple(proposals), tuple(unresolved))

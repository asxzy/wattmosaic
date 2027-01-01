"""Discovery facade: startup endpoint bootstrap and placement discovery.

Owned by D2 after X03 (endpoint discovery)."""

from __future__ import annotations

import asyncio
import bisect
import logging
import math
import statistics
import time
from collections.abc import Iterable, Mapping
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

from ..api.facade import InvalidRequest, maybe_await
from ..api.timeouts import history_timeout_s
from ..disaggregation.auto_placement import (
    PlacementPlan,
    confidence_vector_for_match,
    devices_for_plan,
    links_for_plan,
    mapping_edges_for_plan,
    reader_roles,
)
from ..electrical.topology_memory import MEMORY_STEP_S, MEMORY_WINDOW_S
from ..electrical.topology_resolve import AlignedSeries
from ..ingestion.discovery import (
    devices_for_candidate_endpoints,
    discover_candidate_endpoints,
    links_for_candidate_endpoints,
)
from ..ingestion.endpoint_reconcile import reconcile_endpoint_entities
from ..ingestion.link_reconcile import (
    live_entity_name_matches,
)
from ..ingestion.link_reconcile import (
    reconcile_load_state_links as _reconcile_load_state_links,
)
from ..ingestion.link_reconcile import (
    repair_mismatched_load_state_links as _repair_mismatched_load_state_links,
)

log = logging.getLogger("wattmosaic.main")

#: How long startup waits for the first Home Assistant subscription before
#: running topology discovery.  Bounded so a down Home Assistant cannot delay
#: the API and probes from coming up; 30 s matches ``HASource.wait_connected``.
TOPOLOGY_BOOTSTRAP_WAIT_S = 30.0
#: Minimum gap between discovery retries while none is configured.  Discovery is
#: a full state scan, so retrying every inference cycle (5 s) would be wasteful.
TOPOLOGY_RETRY_INTERVAL_S = 60.0
#: Minimum gap between endpoint rename-reconciliation attempts (dev.50).  An HA
#: rename is rare; a rename made after startup is picked up on a later pass.
ENDPOINT_RECONCILE_INTERVAL_S = 300.0
#: Minimum gap between stale ``load_state`` link reconciliation attempts
#: (dev.56).  Shares the endpoint reconcile cadence; cheap no-op when present.
LINK_RECONCILE_INTERVAL_S = 300.0
#: Grid and span of the aligned absolute series a history replay hands the
#: structural pass (W2 "History replay"): the live structural memory's 30 s
#: grid over the whole lookback, up to the memory's week (design §5 T5).  A
#: week of 46 readers is ~0.9 M samples; each reader is aligned in its own
#: step with a GIL yield in between (ADR-0033).  A 24 h cap once hid the hot
#: tub (on 3 % of the week) and halved the sub-panel feeds' regression.
HISTORY_ALIGNED_STEP_S = MEMORY_STEP_S
HISTORY_ALIGNED_MAX_S = MEMORY_WINDOW_S

#: Edge lifecycles this module treats as real topology.  ``STRUCTURAL`` replaced
#: the old ``CONFIRMED`` in contract 4.0, and a ledger written before the rename
#: still carries ``confirmed``, so both spellings are read as one value -- the
#: same pair :meth:`discover_topology_from_history` and its summary already reads.
REAL_TOPOLOGY_LIFECYCLES = ("structural", "confirmed")


def declared_child_of(edges: Iterable[object]) -> dict[str, str]:
    """``child ct_id -> parent ct_id`` from the topology's CONTAINS edges.

    This is the declared wiring, in the shape
    :func:`~wattmosaic_engine.disaggregation.auto_placement.plan_placements`
    takes as ``child_of``: a child names the reader that contains it.  Only
    CONTAINS edges whose lifecycle this module already treats as real qualify --
    a CANDIDATE or PROVISIONAL edge is a proposal, and letting one prune a tie
    would resolve the ambiguity R-3 protects with something nobody declared
    (design §8a R-3).

    A malformed edge (a self edge, or an empty endpoint id) is skipped rather
    than carried: it orders nothing, and the planner's ancestor walk must never
    see a cycle it would have to defend against.  When several edges name the same
    child, the first declared one wins -- the graph would have rejected the pair
    as conflicted, and this function only reproduces the declaration it is given.
    """
    out: dict[str, str] = {}
    for edge in edges:
        relation = _edge_text(edge, "relation")
        lifecycle = _edge_text(edge, "lifecycle")
        if relation != "contains" or lifecycle not in REAL_TOPOLOGY_LIFECYCLES:
            continue
        parent = str(getattr(edge, "source_endpoint_id", "") or "")
        child = str(getattr(edge, "target_endpoint_id", "") or "")
        if not parent or not child or parent == child:
            continue
        out.setdefault(child, parent)
    return out


def _edge_text(edge: object, field: str) -> str:
    """One edge attribute as its enum value, so a str-Enum and a str agree."""
    value = getattr(edge, field, None)
    return str(getattr(value, "value", value) or "")


class DiscoveryApiMixin:
    """Behaviour for one responsibility of :class:`EngineCore`."""

    def _has_endpoints(self) -> bool:
        try:
            return bool(self.db.repos.entities.endpoints())
        except Exception:  # noqa: BLE001 - a read failure means "unknown", retry later
            return False

    async def bootstrap_topology(self, *, wait_connected_s: float = 0.0) -> dict[str, Any]:
        """Discover candidate measurement endpoints when the database has none.

        A fresh install used to look healthy while doing nothing.  Discovery is
        therefore run once at startup when no :class:`MeasurementEndpoint` is
        stored, and the outcome is logged so the condition is never silent.

        ``hasource.start()`` only *schedules* the connection; the first states
        arrive later from ``_prime()``, which is why ``wait_connected_s`` bounds
        how long startup waits for the first successful subscription.  A zero
        wait is used by the retry path.

        This only ever creates *candidates* through the v3 repositories
        (:meth:`bootstrap_endpoints`): CT endpoints, candidate single-subject
        endpoints with ingestion disabled until confirmed, the Physical Devices
        they imply and their HA power links.  It never confirms a scope, never
        writes a topology edge and never invents device state links.  A failure
        is recorded and logged but must not stop the engine.
        """
        if not self.config.topology_bootstrap:
            return {"skipped": "topology bootstrap disabled by configuration"}
        if self._has_endpoints():
            return {"skipped": "measurement endpoints already configured"}

        if wait_connected_s > 0:
            waiter = getattr(self.hasource, "wait_connected", None)
            if waiter is not None:
                try:
                    await maybe_await(waiter(wait_connected_s))
                except Exception as exc:  # noqa: BLE001 - never block startup
                    log.debug("waiting for Home Assistant failed: %s", exc)

        try:
            states = await self.hasource.state_snapshot()
        except Exception as exc:  # noqa: BLE001 - never block startup
            self.topology_bootstrap_error = f"{type(exc).__name__}: {exc}"
            log.warning("endpoint discovery failed: %s", self.topology_bootstrap_error)
            return {"error": self.topology_bootstrap_error}
        if not states:
            # Not the same condition as "no monitor installed": Home Assistant
            # simply has not answered yet.
            message = (
                "Home Assistant returned no states; endpoint discovery will retry "
                "once the connection is up"
            )
            self.topology_bootstrap_error = message
            log.info("%s", message)
            return {"deferred": message}

        outcome = await self.bootstrap_endpoints()
        if "error" in outcome:
            self.topology_bootstrap_error = str(outcome["error"])
            return outcome
        if not outcome.get("discovered"):
            message = (
                "no energy monitor or metering plug found in Home Assistant; "
                "configure a CT monitor before inference can run"
            )
            self.topology_bootstrap_error = message
            log.warning("%s", message)
            return {"skipped": message, "endpoints": 0}

        self.topology_bootstrap_error = None
        self.db.log_system_event(
            "info",
            "topology",
            "candidate measurement endpoints discovered at startup",
            dict(outcome),
        )
        log.info(
            "discovered %d measurement endpoints (%d CT, %d candidates awaiting "
            "confirmation in the WattMosaic integration)",
            outcome.get("discovered", 0),
            outcome.get("ct", 0),
            outcome.get("candidates", 0),
        )
        return {**outcome, "status": "candidate"}

    async def bootstrap_endpoints(self, *, persist: bool = True) -> dict[str, Any]:
        """Discover Measurement Endpoints and persist them as candidates (D2).

        CT channels become CT endpoints; bare single-load power entities become
        candidate single-subject endpoints whose ingestion is disabled until the
        user confirms the scope (DEC-06).  Physical Devices implied by those
        candidates and their HA power links are created too.  This never mints a
        ``dev_<ct>`` device and never touches an existing endpoint's scope.
        """
        from ..devices.service import DeviceService

        try:
            states = await self.hasource.state_snapshot()
            registries = await self.hasource.registries()
            clock = getattr(self, "_clock", None)
            endpoints = discover_candidate_endpoints(
                states,
                registries,
                clock=clock,
                deny_entities=getattr(self.config, "disabled_sensors", ()) or (),
            )
            devices = devices_for_candidate_endpoints(
                endpoints, registries, clock=clock
            )
            links = links_for_candidate_endpoints(endpoints, clock=clock)
        except Exception as exc:  # noqa: BLE001 - discovery must not break startup
            log.warning("endpoint discovery failed: %s", exc)
            return {"error": f"{type(exc).__name__}: {exc}"}

        if persist:
            service = DeviceService(self.db, clock=getattr(self, "_clock", None))
            known = {e.endpoint_id for e in service.list_endpoints()}
            created = 0
            for endpoint in endpoints:
                if endpoint.endpoint_id not in known:
                    service.upsert_endpoint(endpoint)
                    created += 1
            for device in devices:
                if service.get(device.device_id) is None:
                    service.create_device(device)
            for link in links:
                self.db.repos.entities.add_entity_link(link)

        from ..contracts import EndpointKind

        return {
            "discovered": len(endpoints),
            "ct": sum(1 for e in endpoints if e.kind == EndpointKind.CT),
            "candidates": sum(1 for e in endpoints if not e.enabled),
        }

    def _endpoint_rows(self) -> list[dict[str, Any]]:
        try:
            return list(self.db.repos.entities.endpoints())
        except Exception:  # noqa: BLE001 - a read failure means "unknown", retry later
            return []

    def _all_endpoints_present_in_cache(self, rows: list[dict[str, Any]]) -> bool:
        """Cheap no-op check: every stored entity_id is in the source's cache.

        The HA source caches the last state snapshot and registries.  When every
        endpoint's entity id is visible there, no reconciliation is needed and
        the maintenance tick performs no RPC.  Absent/empty caches return False
        so a still-connecting source is not mistaken for "all present".
        """
        hasource = getattr(self, "hasource", None)
        if hasource is None:
            return False
        states = getattr(hasource, "_states_cache", None)
        registries = getattr(hasource, "_registries_cache", None)
        present: set[str] = set()
        if isinstance(states, (list, tuple)) and states:
            present.update(
                str(state.get("entity_id"))
                for state in states
                if isinstance(state, Mapping) and state.get("entity_id")
            )
        if isinstance(registries, Mapping):
            entries = registries.get("entities")
            if isinstance(entries, (list, tuple)) and entries:
                present.update(
                    str(entry.get("entity_id"))
                    for entry in entries
                    if isinstance(entry, Mapping) and entry.get("entity_id")
                )
        if not present:
            return False
        return all(
            row.get("entity_id") and str(row["entity_id"]) in present for row in rows
        )

    async def reconcile_endpoint_entities(
        self, *, wait_connected_s: float = 0.0
    ) -> dict[str, Any]:
        """Reconcile stored endpoint entity ids after Home Assistant renames.

        Discovery runs once; if HA later renames a panel's power entities, the
        stored ``entity_id`` goes stale and its readings stop resolving.  This
        pass proposes conservative rebindings (:mod:`.endpoint_reconcile`),
        updates only ``entity_id``, and moves discovery power links from the old
        entity id to the new one.  It is idempotent, skips when every endpoint
        is present, and never fails startup.
        """
        config = getattr(self, "config", None)
        if config is not None and not getattr(config, "topology_bootstrap", True):
            return {"skipped": "topology bootstrap disabled by configuration", "rebound": 0}
        self._last_endpoint_reconcile_attempt = time.monotonic()
        rows = self._endpoint_rows()
        if not rows:
            return {"skipped": "no measurement endpoints configured", "rebound": 0}
        if self._all_endpoints_present_in_cache(rows):
            return {"rebound": 0, "unresolved": []}
        if wait_connected_s > 0:
            waiter = getattr(getattr(self, "hasource", None), "wait_connected", None)
            if waiter is not None:
                try:
                    await maybe_await(waiter(wait_connected_s))
                except Exception as exc:  # noqa: BLE001 - never block startup
                    log.debug("waiting for Home Assistant failed: %s", exc)
        try:
            states = await self.hasource.state_snapshot()
            registries = await self.hasource.registries()
        except Exception as exc:  # noqa: BLE001 - never block startup
            log.debug("endpoint rename reconciliation skipped: %s", exc)
            return {"error": f"{type(exc).__name__}: {exc}", "rebound": 0}
        clock = getattr(self, "_clock", None)
        now = clock() if callable(clock) else None
        result = reconcile_endpoint_entities(rows, states, registries, now=now)
        entities = getattr(getattr(self.db, "repos", None), "entities", None)
        rebounded = 0
        for item in result.rebound:
            if entities is not None and entities.update_endpoint_entity_id(
                item.endpoint_id, item.new_entity_id
            ):
                entities.repoint_discovery_power_links(
                    item.old_entity_id, item.new_entity_id
                )
                rebounded += 1
        unresolved = [item.as_dict() for item in result.unresolved]
        if rebounded:
            details = {"rebound": rebounded, "unresolved": unresolved}
            self.db.log_system_event(
                "info",
                "discovery",
                "endpoint entity ids reconciled after HA rename",
                details,
            )
            log.info(
                "reconciled %d endpoint entity id(s) after HA rename (%d unresolved)",
                rebounded,
                len(unresolved),
            )
        return {"rebound": rebounded, "unresolved": unresolved}

    async def _reconcile_endpoint_entities(
        self, *, wait_connected_s: float = 0.0
    ) -> dict[str, Any]:
        """Internal hook name used by runtime tests and the maintenance path."""
        return await self.reconcile_endpoint_entities(wait_connected_s=wait_connected_s)

    async def maybe_reconcile_endpoint_entities(self) -> dict[str, Any] | None:
        """Maintenance-rate-limited endpoint rename reconciliation.

        A cheap no-op when no endpoints exist or every stored entity id is
        already present in the source cache; otherwise at most once per
        :data:`ENDPOINT_RECONCILE_INTERVAL_S`.
        """
        config = getattr(self, "config", None)
        if config is not None and not getattr(config, "topology_bootstrap", True):
            return None
        rows = self._endpoint_rows()
        if not rows:
            return None
        if self._all_endpoints_present_in_cache(rows):
            return {"rebound": 0, "unresolved": []}
        now = time.monotonic()
        last = float(getattr(self, "_last_endpoint_reconcile_attempt", 0.0) or 0.0)
        if now - last < ENDPOINT_RECONCILE_INTERVAL_S:
            return None
        self._last_endpoint_reconcile_attempt = now
        return await self.reconcile_endpoint_entities()

    def _load_state_link_rows(self) -> list[dict[str, Any]]:
        """Open ``load_state`` device links plus their entity presence (dev.56)."""
        entities = getattr(getattr(self.db, "repos", None), "entities", None)
        if entities is None:
            return []
        try:
            rows = list(entities.links())
        except Exception:  # noqa: BLE001 - a read failure means "unknown"
            return []
        return [
            row
            for row in rows
            if row.get("valid_until") is None
            and str(row.get("role") or "") == "load_state"
            and str(row.get("target_kind") or "device") == "device"
        ]

    def _all_load_state_links_present_in_cache(self, rows: list[dict[str, Any]]) -> bool:
        """Cheap no-op check for open load_state links (dev.56, extended dev.57).

        Every open link's entity must be in the cached HA snapshot/registry
        *and*, when the device has a stored name and the live entity's name is
        known, the live entity's name must match that device name (so a live
        mis-link is not hidden behind the presence shortcut).  No extra RPC.
        """
        hasource = getattr(self, "hasource", None)
        if hasource is None:
            return False
        states = getattr(hasource, "_states_cache", None)
        registries = getattr(hasource, "_registries_cache", None)
        present: set[str] = set()
        if isinstance(states, (list, tuple)) and states:
            present.update(
                str(state.get("entity_id"))
                for state in states
                if isinstance(state, Mapping) and state.get("entity_id")
            )
        if isinstance(registries, Mapping):
            entries = registries.get("entities")
            if isinstance(entries, (list, tuple)) and entries:
                present.update(
                    str(entry.get("entity_id"))
                    for entry in entries
                    if isinstance(entry, Mapping) and entry.get("entity_id")
                )
        if not present:
            return False
        if not all(str(row.get("entity_id") or "") in present for row in rows):
            return False
        device_names = self._load_state_device_names(rows)
        if not device_names:
            return True
        for row in rows:
            entity = str(row.get("entity_id") or "")
            name = device_names.get(str(row.get("target_id") or ""), "")
            if not name or entity not in present:
                continue
            if live_entity_name_matches(entity, name, states, registries) is False:
                return False
        return True

    def _load_state_device_names(
        self, rows: list[dict[str, Any]]
    ) -> dict[str, str]:
        """Stored ``physical_devices.name`` for targets of ``rows`` (dev.57)."""
        entities = getattr(getattr(self.db, "repos", None), "entities", None)
        lister = getattr(entities, "devices", None)
        if not callable(lister):
            return {}
        wanted = {str(row.get("target_id") or "") for row in rows}
        wanted.discard("")
        if not wanted:
            return {}
        try:
            devices = list(lister())
        except Exception:  # noqa: BLE001 - a missing name just skips the check
            return {}
        names: dict[str, str] = {}
        for device in devices:
            if not isinstance(device, Mapping):
                continue
            device_id = str(device.get("device_id") or "")
            name = device.get("name")
            if device_id in wanted and name:
                names[device_id] = str(name)
        return names

    async def reconcile_load_state_links(
        self, *, wait_connected_s: float = 0.0
    ) -> dict[str, Any]:
        """Repoint stale ``load_state`` links after Home Assistant renames.

        Mirrors :meth:`reconcile_endpoint_entities` (dev.50): conservative,
        append-only, idempotent, a cheap no-op when every link is present, and
        it never fails startup.
        """
        self._last_link_reconcile_attempt = time.monotonic()
        rows = self._load_state_link_rows()
        if not rows:
            return {"skipped": "no open load_state links", "reconciled": 0}
        if self._all_load_state_links_present_in_cache(rows):
            return {"reconciled": 0, "unresolved": []}
        if wait_connected_s > 0:
            waiter = getattr(getattr(self, "hasource", None), "wait_connected", None)
            if waiter is not None:
                try:
                    await maybe_await(waiter(wait_connected_s))
                except Exception as exc:  # noqa: BLE001 - never block startup
                    log.debug("waiting for Home Assistant failed: %s", exc)
        try:
            states = await self.hasource.state_snapshot()
            registries = await self.hasource.registries()
        except Exception as exc:  # noqa: BLE001 - never block startup
            log.debug("load_state link reconciliation skipped: %s", exc)
            return {"error": f"{type(exc).__name__}: {exc}", "reconciled": 0}
        entities = getattr(getattr(self.db, "repos", None), "entities", None)
        if entities is None:
            return {"reconciled": 0, "unresolved": []}
        unlinked_events: list[str] = []
        evidence = getattr(getattr(self.db, "repos", None), "evidence", None)
        reader = getattr(evidence, "unlinked_ha_event_entities", None)
        if callable(reader):
            try:
                unlinked_events = list(reader())
            except Exception:  # noqa: BLE001 - observation is optional evidence
                unlinked_events = []
        clock = getattr(self, "_clock", None)
        now = clock() if callable(clock) else None
        if now is None:
            from ..contracts import utcnow

            now = utcnow()
        # A candidate is already linked when an *open* non-load_state link (or
        # a load_state link other than the stale row itself) names it.
        candidate_links: dict[str, set[str]] = {}
        for link in entities.links():
            if link.get("valid_until") is not None:
                continue
            entity = str(link.get("entity_id") or "")
            target = str(link.get("target_id") or "")
            role = str(link.get("role") or "")
            for row in rows:
                if (
                    entity == str(row.get("entity_id") or "")
                    and role == "load_state"
                    and target == str(row.get("target_id") or "")
                ):
                    continue
                candidate_links.setdefault(entity, set()).add(target)
        linked_ids = set(candidate_links)
        device_names = self._load_state_device_names(rows)
        result = _reconcile_load_state_links(
            rows,
            states,
            registries,
            linked_entity_ids=linked_ids,
            unlinked_event_entities=unlinked_events,
            device_names=device_names,
            now=now,
        )
        # dev.57: repair a live link whose live entity name disagrees with the
        # device's stored name when exactly one exact-name live entity exists.
        open_link_entities = {
            str(link.get("entity_id") or "")
            for link in entities.links()
            if link.get("valid_until") is None and link.get("entity_id")
        }
        repair = _repair_mismatched_load_state_links(
            rows,
            states,
            registries,
            device_names=device_names,
            linked_entity_ids=linked_ids | open_link_entities,
            now=now,
        )
        reconciled = 0
        for item in (*result.rebindings, *repair.rebindings):
            if entities.repoint_open_entity_link(
                item.old_entity_id,
                item.new_entity_id,
                target_kind="device",
                target_id=item.target_id,
                role="load_state",
                declared_by=item.declared_by,
                at=now,
                ha_device_id=item.ha_device_id,
            ):
                reconciled += 1
        unresolved = [
            item.as_dict() for item in (*result.unresolved, *repair.unresolved)
        ]
        unresolved.sort(key=lambda item: (item["entity_id"], item["target_id"]))
        if reconciled:
            details = {"reconciled": reconciled, "unresolved": unresolved}
            self.db.log_system_event(
                "info",
                "discovery",
                "load_state entity links reconciled after HA rename",
                details,
            )
            log.info(
                "reconciled %d load_state entity link(s) after HA rename (%d unresolved)",
                reconciled,
                len(unresolved),
            )
        return {"reconciled": reconciled, "unresolved": unresolved}

    async def _reconcile_load_state_links(self) -> dict[str, Any]:
        """Internal hook name used by runtime tests and the maintenance path."""
        return await self.reconcile_load_state_links()

    async def maybe_reconcile_load_state_links(self) -> dict[str, Any] | None:
        """Maintenance-rate-limited stale ``load_state`` link reconciliation."""
        config = getattr(self, "config", None)
        if config is not None and not getattr(config, "topology_bootstrap", True):
            return None
        rows = self._load_state_link_rows()
        if not rows:
            return None
        if self._all_load_state_links_present_in_cache(rows):
            return {"reconciled": 0, "unresolved": []}
        now = time.monotonic()
        last = float(getattr(self, "_last_link_reconcile_attempt", 0.0) or 0.0)
        if now - last < LINK_RECONCILE_INTERVAL_S:
            return None
        self._last_link_reconcile_attempt = now
        return await self.reconcile_load_state_links()

    async def maybe_bootstrap_topology(self) -> dict[str, Any] | None:
        """Retry discovery while none is configured, at most once per interval.

        Startup cannot always win the race against the first Home Assistant
        connection (a slow App start, a Supervisor restart, a Core restart while
        the engine is already running).  Without a retry the engine would sit
        topology-less until the next process restart, which is the same silent
        no-op the defect was about.  This is cheap when a topology exists: it
        returns before doing any work.
        """
        if not self.config.topology_bootstrap:
            return None
        if self._has_endpoints():
            return None
        now = time.monotonic()
        if now - self._last_topology_attempt < TOPOLOGY_RETRY_INTERVAL_S:
            return None
        self._last_topology_attempt = now
        return await self.bootstrap_topology()

    @staticmethod
    def _candidate_state_entities(
        states: Iterable[Mapping[str, Any]],
        registries: Mapping[str, Any] | None,
        declared: Iterable[str] = (),
    ) -> tuple[list[Any], dict[str, str]]:
        """The entities this run may reason about, from states + registries.

        Candidate *population* is deliberately not derived from declarations
        (contract §2): doing that starved auto placement to one device's
        entities.  ``declared`` (entities a person already linked) is only
        subtracted.  Kept as a thin seam so the population rule can be exercised
        without a recorder or a database.
        """
        from ..ingestion.candidate_entities import candidate_state_entities

        return candidate_state_entities(states, registries, declared)

    def _user_linked_entities(self) -> set[str]:
        """HA entities a person (or HA's own device link) already declared.

        Links written by discovery -- including earlier auto placements -- are
        not a user's assertion and must not block a re-run from re-deriving them.
        """
        try:
            rows = self.db.repos.entities.links()
        except Exception:  # noqa: BLE001 - no links table -> nothing declared
            return set()
        return {
            str(row["entity_id"])
            for row in rows
            if str(row.get("declared_by") or "") not in ("discovery",)
            and row.get("valid_until") is None
        }

    async def discover_placements(
        self,
        *,
        lookback_hours: float = 24.0,
        apply: bool | None = None,
        include_groups: bool = True,
        max_candidates: int = 200,
    ) -> dict[str, Any]:
        """Discover devices *and* topology from the same recorded window.

        Device placement (:meth:`_discover_device_placements`) is unchanged.  An
        analysis run (``apply`` not true) then replays the window's recorded
        power history through the T5 ledger
        (:meth:`discover_topology_from_history`), so a fresh install does not
        wait hours of live events for its first edge.  The topology ledger is
        inference output that live T5 writes without a switch, so it is merged
        on the analysis run; the apply run only writes the reviewed placements.
        A topology failure never fails device discovery: it is reported in
        ``result["topology"]``.
        """
        result = await self._discover_device_placements(
            lookback_hours=lookback_hours,
            apply=apply,
            include_groups=include_groups,
            max_candidates=max_candidates,
        )
        if apply is not True:
            try:
                result["topology"] = await self.discover_topology_from_history(
                    lookback_hours=float(result.get("lookback_hours") or lookback_hours)
                )
            except Exception as exc:  # noqa: BLE001 - devices still reported
                log.exception("topology discovery from history failed")
                result["topology"] = {"ok": False, "detail": f"{type(exc).__name__}: {exc}"}
        return result

    async def discover_topology_from_history(self, *, lookback_hours: float = 24.0) -> dict[str, Any]:
        """Replay recorded power history through the T5 ledger and merge it.

        Read-only toward HA (recorder history only).  The replay starts from an
        empty ledger seeded with the user's pinned/declared/rejected pairs, uses
        the live rules (:mod:`electrical.topology_history`), and is merged with
        :meth:`TopologyInferenceView.merge_evidence` -- per pair the stronger
        record wins, never a sum, so re-running is idempotent.  A crossing into
        CONFIRMED proposes and promotes a topology version exactly as live does.
        """
        from ..electrical.topology_history import learn_topology_from_history
        from ..electrical.topology_inference import TopologyInferenceView
        from ..electrical.topology_regression import align
        from ..ingestion.correlation import parse_history_payload

        live = getattr(self, "topology_inference", None)
        if live is None:
            return {"ok": False, "detail": "the topology ledger is not running"}
        endpoints = [
            e for e in self._matrix_endpoints() if getattr(e, "enabled", True) and e.entity_id
        ]
        if not endpoints:
            return {"ok": False, "detail": "no measurement endpoints with a power entity"}
        reader_of = {str(e.entity_id): str(e.endpoint_id) for e in endpoints}
        end = self._clock()
        start = end - timedelta(hours=max(float(lookback_hours), 0.1))
        payload = await self.hasource.history(
            list(reader_of),
            start=start,
            end=end,
            include_attributes=False,
            timeout_s=history_timeout_s(lookback_hours),
        )
        if not payload:
            detail = getattr(self.hasource, "last_history_error", None)
            return {
                "ok": False,
                "detail": f"history query did not complete: {detail}" if detail else "no recorded history",
            }

        def _replay() -> tuple[Any, dict[str, Any], dict[str, float], dict[str, Any]]:
            _states, readings, _levels = parse_history_payload(payload)
            history = {
                reader_of[entity]: rows for entity, rows in readings.items() if entity in reader_of
            }
            with self._ledger_lock:
                authority = tuple(
                    e
                    for e in live.edges
                    if e.pinned or e.declared_by == "user" or str(getattr(e.lifecycle, "value", e.lifecycle)) in ("rejected", "retired")
                )
                # Explain-away needs the parents' already-structural children.
                known = tuple(
                    (e.source_endpoint_id, e.target_endpoint_id)
                    for e in live.edges
                    if _edge_text(e, "relation") == "contains"
                    and _edge_text(e, "lifecycle") in REAL_TOPOLOGY_LIFECYCLES
                )
            seed = TopologyInferenceView(
                edges=authority,
                clock=live.clock,
                sigma_floor_w=live.sigma_floor_w,
                require_direction=live.require_direction,
            )
            levels: dict[str, float] = {}
            for reader, rows in history.items():
                values = [abs(v) for _t, v in rows if v is not None]
                if len(values) >= 3:
                    levels[reader] = float(statistics.median(values))
            learned, stats = learn_topology_from_history(seed, history, known=known, levels=levels)
            return learned, stats.as_dict(), levels, _aligned(history)

        def _aligned(history: Mapping[str, Any]) -> AlignedSeries:
            """Aligned absolute series for the structural pass (W2, M4 ``align``).

            Recorder rows are change-only, so the hold is unlimited; the grid is
            :data:`HISTORY_ALIGNED_STEP_S` over the lookback (at most
            :data:`HISTORY_ALIGNED_MAX_S`), starting on a grid multiple so it
            can seed the live structural memory.  Each reader keeps its last row
            before the window: that held value is its level at the window's start.
            """
            step = HISTORY_ALIGNED_STEP_S
            window_start = max(start, end - timedelta(seconds=HISTORY_ALIGNED_MAX_S))
            start_ts = math.ceil(window_start.timestamp() / step) * step
            window_start = datetime.fromtimestamp(start_ts, tz=window_start.tzinfo)
            series = AlignedSeries(step_s=step, start_ts=start_ts)
            for reader, rows in sorted(history.items()):
                ordered = sorted(
                    ((t, v) for t, v in rows if v is not None), key=lambda row: row[0]
                )
                times = [t for t, _v in ordered]
                first = max(bisect.bisect_right(times, window_start) - 1, 0)
                if ordered:
                    series.update(
                        align(
                            {reader: ordered[first:]},
                            start=window_start,
                            end=end,
                            step_s=step,
                            max_hold_s=None,
                        )
                    )
                time.sleep(0)  # yield the GIL between readers (ADR-0033)
            return series

        learned, stats, levels, aligned = await asyncio.to_thread(_replay)

        def _merge() -> dict[str, Any]:
            with self._ledger_lock:
                before = {
                    e.edge_id: str(getattr(e.lifecycle, "value", e.lifecycle))
                    for e in self.topology_inference.edges
                }
                current = self.topology_inference
                # The structural pass in ``_settle`` (linking v2 W2a) reads the
                # view's ``aligned`` series -- not ``absolute``, which would also
                # switch on the per-edge containment >= 0.995 gate that
                # unsynchronised recorder samples can fail.
                # The replay's week seeds the live structural memory (live
                # samples win where both exist), and the structural pass runs
                # on the memory's series: the very object the next live fold
                # gets, so its analysis is computed once.
                structural = self._seeded_structure_series(aligned)
                staged = replace(current, aligned=structural)
                merged = staged.merge_evidence(learned, levels=levels)
                self.topology_inference = merged
                # ADR-0043: remembered structural decisions are a pure
                # tie-break cache, not a lifecycle source; nothing is persisted
                # and no edge is held STRUCTURAL by a past decision.
                repo = self.db.repos.topology_v3
                for edge in merged.edges:
                    try:
                        repo.upsert_edge(edge)
                    except Exception:  # noqa: BLE001 - one edge must not abort the rest
                        log.debug("topology edge write skipped", exc_info=True)
            counts: dict[str, int] = {}
            changed = 0
            for edge in merged.edges:
                if str(getattr(edge.relation, "value", edge.relation)) != "contains":
                    continue
                lifecycle = str(getattr(edge.lifecycle, "value", edge.lifecycle))
                counts[lifecycle] = counts.get(lifecycle, 0) + 1
                changed += int(before.get(edge.edge_id) != lifecycle)
            confirmed = sorted(
                (e.source_endpoint_id, e.target_endpoint_id)
                for e in merged.edges
                if _edge_text(e, "lifecycle") in REAL_TOPOLOGY_LIFECYCLES
                and _edge_text(e, "relation") == "contains"
            )
            return {"counts": counts, "changed": changed, "confirmed": confirmed}

        summary = await asyncio.to_thread(_merge)
        return {
            "ok": True,
            "lookback_hours": float(lookback_hours),
            "replay": stats,
            "lifecycles": summary["counts"],
            "changed_edges": summary["changed"],
            "confirmed": [
                {"parent": parent, "child": child} for parent, child in summary["confirmed"]
            ],
        }

    def _seeded_structure_series(self, aligned: AlignedSeries) -> Mapping[str, Any]:
        """Seed the runtime's structural memory with ``aligned``; its series.

        Without a runtime memory (a bare test double) ``aligned`` itself is
        the structural series.
        """
        memory = getattr(self, "_t5_memory", None)
        if memory is None or aligned.start_ts is None:
            return aligned
        try:
            memory.seed(aligned)
        except Exception:  # noqa: BLE001 - seeding is best effort
            log.debug("structure memory seed skipped", exc_info=True)
            return aligned
        self._t5_aligned = None
        self._t5_aligned_at = None
        series = self._t5_aligned_series()
        persist = getattr(self, "_persist_structure_memory", None)
        if callable(persist):
            persist()
        return series if series else aligned

    async def _discover_device_placements(
        self,
        *,
        lookback_hours: float = 24.0,
        apply: bool | None = None,
        include_groups: bool = True,
        max_candidates: int = 200,
    ) -> dict[str, Any]:
        """Learn which fixtures sit on which CT row from recorded history.

        This is the only facade entry point that creates devices from an
        inference, so every guard that makes that safe is visible here:

        * **opt-in** -- the stored ``config.auto_placement`` option *and* an
          explicit ``apply=True`` both gate the write.  Analysing without
          writing is always allowed, because it changes nothing;
        * **candidate population is structural** -- every ``light``/``switch``/
          ``fan``/``input_boolean`` state is considered, minus entities the user
          already declared and WattMosaic's own output.  Names, areas and
          manufacturers are never used to decide membership (contract §2);
        * **read-only history** -- the recorder is queried, no service is called;
        * **branch rows only** -- a main row refuses
          the placement with a reason instead of double counting the circuit;
        * **user declarations win** -- an entity a person configured is never
          rewritten;
        * **no fabrication** -- a transition that did not move measured power is
          not placed.  Fixtures whose individual wattage is not identifiable are
          reported as an advisory *group*, never as a device (tier B).

        Returns the plan, the refusals, the advisory groups and whether anything
        was applied, so a caller can show the user exactly what was learned and
        what it declined to believe.
        """
        # Group fitting lands in a separate workstream; guard the import so this
        # module stays importable (and testable) before it exists.
        try:
            from ..disaggregation.group_fit import fit_shared_rows
        except ImportError:  # group fitting lands separately
            fit_shared_rows = None

        # Validate here as well as in the transport: the facade is a public entry
        # point (the ``discover_placements`` service command reaches it directly),
        # and an infinite lookback would otherwise overflow when building the
        # window.
        if isinstance(lookback_hours, bool) or not isinstance(lookback_hours, (int, float)):
            raise InvalidRequest("lookback_hours must be a number")
        lookback_hours = float(lookback_hours)
        if not math.isfinite(lookback_hours) or lookback_hours <= 0 or lookback_hours > 2160:
            raise InvalidRequest("lookback_hours must be greater than 0 and at most 2160")
        if isinstance(max_candidates, bool) or not isinstance(max_candidates, int):
            raise InvalidRequest("max_candidates must be an integer")
        if max_candidates < 1:
            raise InvalidRequest("max_candidates must be at least 1")

        # Contract §3.1: a write needs **both** the request's consent and the
        # stored opt-in.  ``apply`` defaults to false, so ``None`` is read-only;
        # an explicit ``apply=True`` cannot override a disabled opt-in, because
        # that switch is the user's standing decision.  Computed before any
        # early return so an explicit apply still withdraws prior auto state
        # when analysis short-circuits (ADR-0049).
        allow_apply = apply is True and bool(self.config.auto_placement)
        endpoints = self._matrix_endpoints()
        topology_version = self._matrix_versions()["topology_version_id"]
        if not endpoints:
            if allow_apply:
                self._retire_auto_placement_state(at=self._clock())
            return {
                "ok": False,
                "detail": "no measurement endpoints to place devices on",
                "applied": False,
                "lookback_hours": lookback_hours,
                "topology_version": None,
                "stats": {
                    "candidate_entities": 0,
                    "refused_entities": 0,
                    "branch_rows": 0,
                    "observations": 0,
                    "accepted": 0,
                    "groups": 0,
                    "withheld": 0,
                },
                "accepted": [],
                "refused": {},
                "groups": [],
                "withheld": {},
                "skipped": {},
                "notes": ["no measurement endpoints to place devices on"],
            }

        from ..disaggregation.auto_placement import ROLE_BRANCH, ROLE_MAIN, plan_placements
        from ..ingestion.correlation import (
            correlate,
            estimate_row_noise,
            observations_from_history,
            parse_history_payload,
        )

        states_payload = await maybe_await(self.hasource.state_snapshot())
        registries = await maybe_await(self.hasource.registries())
        user_entities = self._user_linked_entities()
        candidates, candidate_refused = self._candidate_state_entities(
            states_payload or [], registries, user_entities
        )
        found = len(candidates)
        candidates = candidates[:max_candidates]
        entity_ids = [candidate.entity_id for candidate in candidates]

        roles = reader_roles(endpoints)
        by_id = {endpoint.endpoint_id: endpoint for endpoint in endpoints}
        row_channels = {
            endpoint_id: by_id[endpoint_id]
            for endpoint_id, role in roles.items()
            if role == ROLE_BRANCH and by_id[endpoint_id].enabled
        }
        # Contract §4: a group is never emitted for a main row.  A main aggregate
        # contains every downstream fixture, so fitting it would "identify"
        # wattages that were never separately measured -- exactly the fabrication
        # tier B must not do.
        excluded_ct_ids = frozenset(
            endpoint_id for endpoint_id, role in roles.items() if role == ROLE_MAIN
        )
        # A reader a confirmed single-subject declaration owns is that subject's
        # whole measurement; placing another fixture on it would count twice.
        owned_readers = {
            endpoint.endpoint_id: str(endpoint.scope_subject_id)
            for endpoint in endpoints
            if endpoint.scope_subject_id
            and str(getattr(endpoint.scope_status, "value", endpoint.scope_status)) == "confirmed"
        }
        notes: list[str] = []
        stats: dict[str, Any] = {
            "candidate_entities": len(candidates),
            "refused_entities": len(candidate_refused),
            "branch_rows": len(row_channels),
            "observations": 0,
            "accepted": 0,
            "groups": 0,
            "withheld": 0,
        }
        if found > len(candidates):
            # Say it out loud: a truncated run is not "the engine found nothing
            # else", and the omitted entities were never analysed.
            notes.append(
                f"analysed the first {len(candidates)} of {found} candidate entities "
                f"(max_candidates={max_candidates}); increase it to consider the rest"
            )

        from ..entity_evidence import MODE_ONLY_DOMAINS, domain_of
        from ..ingestion.correlation import CANDIDATE_DOMAINS

        def _named_refusals() -> dict[str, str]:
            """Candidate refusals worth naming individually.

            Only domains a user could plausibly have meant as a fixture are
            listed: a whole-house snapshot contains hundreds of sensors, and
            naming each one would bury the interesting refusals.  The count of
            *every* entity looked at and declined stays in
            ``stats.refused_entities`` and is restated in ``notes``, so a refusal
            is never rounded into silence.
            """
            listed = CANDIDATE_DOMAINS | MODE_ONLY_DOMAINS
            return {
                entity_id: reason
                for entity_id, reason in candidate_refused.items()
                if domain_of(entity_id) in listed
            }

        def _short_circuit(reason: str, skipped: dict[str, Any]) -> dict[str, Any]:
            """The frozen response shape with an honest "nothing was analysed"."""
            if allow_apply:
                # Nothing was analysed this run, so the honest placement is none:
                # withdraw the previous run's auto edges/links append-only rather
                # than leave stale placements standing (ADR-0049).
                self._retire_auto_placement_state(at=self._clock())
            return {
                "ok": True,
                "applied": False,
                "lookback_hours": lookback_hours,
                "topology_version": topology_version,
                "stats": stats,
                "accepted": [],
                "refused": _named_refusals(),
                "groups": [],
                "withheld": {},
                "skipped": skipped,
                "notes": [reason, *notes],
            }

        if not row_channels or not entity_ids:
            return _short_circuit(
                "no branch CT rows or no candidate state entities",
                {
                    "reason": "no branch CT rows or no candidate state entities",
                    "channels": len(row_channels),
                    "entities": len(entity_ids),
                },
            )

        end = self._clock()
        start = end - timedelta(hours=max(lookback_hours, 0.1))
        wanted = [*entity_ids, *(ch.entity_id for ch in row_channels.values())]
        # The history query is the only command whose cost grows with the window
        # *and* the candidate count, and ``history()`` cannot tell a timeout from
        # an empty recorder -- both come back as ``{}``.  Give it a budget derived
        # from the window it was asked for (a 7-day whole-house request takes 17 s
        # on the reference install against a 30 s default) and refuse rather than
        # report "no recorded history" when the answer is incomplete.
        #
        # That budget is the budget for the *whole* window: ``history()`` splits
        # a window longer than its slice threshold into bounded slices and divides
        # this total across them.  It has to, because one whole-window frame with
        # attributes is 79.6 MB at 48 h and 282.5 MB at 168 h against a 64 MiB
        # websocket frame cap -- the connection was dropped, not answered.  The
        # slicing is a property of the source (it knows the cap); discovery only
        # says how much time the window is worth.
        history_budget_s = history_timeout_s(lookback_hours)
        payload = await self.hasource.history(
            wanted,
            start=start,
            end=end,
            include_attributes=True,
            timeout_s=history_budget_s,
        )
        if not payload:
            if getattr(self.hasource, "last_history_error", None):
                return _short_circuit(
                    "history query did not complete",
                    {
                        "reason": "history query did not complete",
                        "lookback_hours": lookback_hours,
                        # Names the failed slice and the transport error, e.g.
                        # "slice 3 of 14 [..) failed: TimeoutError: ...".  A
                        # partial answer is never returned as if it were the whole
                        # window, so the only honest report is which part of the
                        # window could not be read.
                        "detail": str(self.hasource.last_history_error),
                    },
                )
            return _short_circuit(
                "no recorded history",
                {"reason": "no recorded history", "lookback_hours": lookback_hours},
            )

        # Everything from here to the result dict is pure computation over the
        # recorder payload: parsing it, pairing transitions with row readings,
        # correlating, planning placements and fitting groups.  It is all
        # synchronous, and at production volume it is expensive -- 72 h of
        # history is ~200k rows and took 25 s before the pairing index, 12 s
        # after it.  Running that on the event loop starved every other
        # request: measured during a 120 h discovery, ``GET /health`` degraded
        # from 0.03 s to 4.1 s and ``GET /healthz`` -- the Supervisor's watchdog
        # probe -- answered 503, which restarts the App mid-analysis.  The
        # gateway's 4 s liveness budget then surfaced as a 504 to the panel.
        # A worker thread keeps the loop free to answer health while it works.
        def _analyse() -> tuple[
            Any,
            Any,
            list[dict[str, Any]],
            dict[str, str],
            Any,
            list[dict[str, Any]],
            dict[str, Any],
        ]:
            """The CPU-bound half of discovery, run off the event loop."""
            state_history, readings, levels = parse_history_payload(payload)
            # Each phase below is long pure-Python work holding the GIL; yield it
            # between phases so the event loop (health probes, SQLite calls that
            # re-acquire the GIL per statement) is scheduled promptly (ADR-0033).
            time.sleep(0)
            # Readings are keyed by entity id in the payload; remap to ct_id so the
            # correlation (and the placement) speak the topology's vocabulary.
            by_entity = {
                str(endpoint.entity_id): endpoint.endpoint_id
                for endpoint in endpoints
                if endpoint.entity_id
            }
            row_readings = {
                by_entity[entity]: rows for entity, rows in readings.items() if entity in by_entity
            }
            row_noise = estimate_row_noise(row_readings)
            observations = observations_from_history(
                entity_states={e: rows for e, rows in state_history.items() if e in entity_ids},
                row_readings=row_readings,
                # Levels are deliberately *not* re-filtered here.  A level is only
                # ever read for an entity that ``entity_states`` yielded, so the
                # filter above already decides which entities can contribute one;
                # a second filter would be unprovable protection against a refactor
                # rather than a guard that any test can distinguish.
                entity_levels=levels,
            )
            stats["observations"] = len(observations)
            time.sleep(0)
            report = correlate(observations, now=end, row_noise_w=row_noise)
            time.sleep(0)

            labels = {candidate.entity_id: candidate.friendly_name for candidate in candidates}
            # The declared wiring: `child -> parent` from the CONTAINS edges the
            # topology ledger already holds, so a tie between two ordinary branch
            # clamps is pruned by what the user declared rather than by "pick the
            # smaller row" (design §8a R-3).  Read under the ledger lock, because a
            # concurrent history merge or group fold swaps the view; an engine with
            # no ledger yet simply has nothing declared.
            with self._ledger_lock:
                view = getattr(self, "topology_inference", None)
                wiring = declared_child_of(view.edges if view is not None else ())
            plan = plan_placements(
                report=report,
                readers=roles,
                user_entities=user_entities,
                owned_readers=owned_readers,
                labels=labels,
                # Declared endpoint metadata for the class guard: the row's
                # display label, absent when the endpoint has none.
                reader_labels={
                    endpoint.endpoint_id: endpoint.display_name
                    for endpoint in endpoints
                },
                # The same transitions the report was built from: the ranked
                # match carries the score, not the per-level dimming curve.
                observations=observations,
                child_of=wiring,
            )

            def _channel_label(ct_id: str) -> tuple[str, str | None]:
                endpoint = by_id.get(ct_id)
                if endpoint is None:
                    return ct_id, None
                return endpoint.display_name or ct_id, endpoint.panel_id

            groups: list[dict[str, Any]] = []
            withheld: dict[str, str] = {}
            # Entities tier A is about to place.  Computed before the group fit so the
            # advisory pass can exclude them: the same fixture must not appear with
            # both a measured wattage (Placed) and a fitted one (Group).
            placed_entity_ids = {placement.entity_id for placement in plan.accepted}
            # Fixtures the ranked path proved are one co-toggling group.  They are
            # a *measured* group already -- one row step, one total -- so they are
            # reported from the plan below and never placed, never given an
            # individual wattage, and never re-fitted as a tier-B group.
            co_toggle_members = {
                entity_id
                for group in plan.groups
                for entity_id in group.member_entity_ids
            }
            if include_groups and fit_shared_rows is not None:
                # Contract §4 forbids a group on a main row, and
                # keeps those rows out of the fit entirely: a main aggregate contains
                # every downstream fixture, so fitting it would "identify" wattages
                # that were never separately measured.  The exclusion is applied
                # here, to the *inputs*, so the call itself stays exactly the frozen
                # §4 signature (no extra keyword for the other workstream to honour).
                #
                # CT rows are filtered to *numeric* states first.  A recorder really
                # does return ``unavailable`` for a CT row (a Refoss bridge restart
                # during the 7-day window on the reference install does exactly
                # that), and a non-numeric state is not a measurement -- the same
                # rule ``parse_history_payload`` already applies when building
                # ``readings`` above, which is why correlation never saw this.  The
                # fit's numeric parser raises ``ValueError`` on such a row instead of
                # skipping it, and that only became reachable once 168 h started
                # returning at all: the old code dropped the connection first.  The
                # real fix belongs in ``group_fit``'s row parser; filtering here keeps
                # discovery from handing a wattage fit a row that has no wattage.
                #
                # The recorder rows are handed over as-is (``_fit_rows``): the
                # fit only reads them, and copying ~1 M rows into fresh dicts was
                # the hottest line of a 168 h Discover (ADR-0033).
                fitted = fit_shared_rows(
                    row_readings={
                        endpoint.endpoint_id: _fit_rows(
                            payload.get(endpoint.entity_id, ()), numeric_only=True
                        )
                        for endpoint in row_channels.values()
                        if endpoint.endpoint_id not in excluded_ct_ids and endpoint.entity_id
                    },
                    entity_states={
                        entity: _fit_rows(rows)
                        for entity, rows in payload.items()
                        if entity in entity_ids
                    },
                    entity_levels={
                        entity: {stamp: float(fraction) for stamp, fraction in rows}
                        for entity, rows in levels.items()
                        if entity in entity_ids
                    },
                    row_noise_w=row_noise,
                )
                time.sleep(0)
                for group in fitted:
                    ct_label, panel_name = _channel_label(group.ct_id)
                    # A fixture that tier A placed already owns a device with a
                    # measured wattage.  Leaving it in a group as well would report
                    # the same watts twice (once measured, once fitted) and would
                    # make the advisory card contradict the Placed card.  The
                    # aggregate fit is the weaker claim, so it yields.
                    #
                    # A fixture the ranked path already proved is one co-toggling
                    # group yields for the same reason in the other direction: its
                    # group is a *measured* total from one row step, which is
                    # strictly better evidence than a fitted coefficient.  Reporting
                    # it here too would put one fixture in two groups with two
                    # numbers.
                    members = [
                        {
                            "entity_id": member.entity_id,
                            "name": labels.get(member.entity_id, member.entity_id),
                            "estimated_w": member.estimated_w,
                        }
                        for member in group.members
                        if member.entity_id not in placed_entity_ids
                        and member.entity_id not in co_toggle_members
                    ]
                    if not members:
                        continue
                    kept = [
                        m
                        for m in group.members
                        if m.entity_id not in placed_entity_ids
                        and m.entity_id not in co_toggle_members
                    ]
                    for member in kept:
                        # A single-fixture group is *identified* by the aggregate
                        # fit, so "it co-toggles with another fixture" would be
                        # false.  The honest reason is that the aggregate fit found
                        # it while transition-pair correlation did not: that is a
                        # weaker claim, so it still does not become a device.
                        #
                        # The test is the *original* group size, not the surviving
                        # members: a two-fixture group whose other member was placed
                        # solo still co-toggles, and saying otherwise would invent a
                        # reason the evidence does not support.
                        withheld[member.entity_id] = (
                            f"identified_by_aggregate_fit_on_{group.ct_id}"
                            if len(group.members) == 1
                            else f"co_toggles_with_another_fixture_on_{group.ct_id}"
                        )
                    groups.append(
                        {
                            "ct_id": group.ct_id,
                            "ct_label": ct_label,
                            "panel_name": panel_name,
                            "total_w": group.total_w,
                            "r2": group.r2,
                            "r2_null_p95": group.r2_null_p95,
                            "r2_margin": group.r2_margin,
                            # Truthful, not a constant: ``GroupFit`` derives this from
                            # whether any member carries a coefficient the fit
                            # identified.  Measured on the production install at 72 h
                            # of history, 16 of 20 groups have a single member and 14
                            # of those 20 carry an identified coefficient, so they
                            # *do* have a measured wattage; reporting them all as "not
                            # individually identifiable" would understate evidence
                            # the engine actually holds, and would make the UI warn
                            # about numbers that are sound.
                            "individually_identifiable": group.individually_identifiable,
                            "members": members,
                            "evidence": list(group.evidence),
                            # Additive, and the same key the ranked path's
                            # co-toggle groups carry: which analysis established
                            # this group.  Two very different claims can appear in
                            # one list (a measured step at one event, or a
                            # coefficient separated by a long-window fit), and a
                            # caller must be able to tell them apart.
                            "source": "aggregate_fit",
                        }
                    )
            elif include_groups:
                notes.append(
                    "group fitting is not installed; fixtures that co-toggle cannot be "
                    "reported even as advisory groups"
                )

            # The ranked path's own co-toggling groups: several fixtures that fire
            # together on one row, reported as one measured load at the step the
            # CT actually saw.  Additive to the frozen shape and independent of
            # tier B -- a short, clean event proves these, while the aggregate fit
            # needs a long window and an R² margin over a rotated null.  It is
            # also always reported, even with ``include_groups`` false: the
            # grouping is what *decides* the members are not placed, so hiding the
            # group would leave their refusal without its measurement.
            for measured in plan.groups:
                ct_label, panel_name = _channel_label(measured.reader_id)
                groups.append(
                    {
                        "ct_id": measured.reader_id,
                        "ct_label": ct_label,
                        "panel_name": panel_name,
                        "total_w": measured.total_w,
                        # No aggregate fit produced this group, so its statistics
                        # are absent -- ``None``, never a fabricated number (HB §18).
                        "r2": None,
                        "r2_null_p95": None,
                        "r2_margin": None,
                        # The row measured the sum and never the parts, so no
                        # member's wattage is identifiable.  That is a measurement
                        # statement, not a constant: it is derivable from the
                        # members, every one of which carries ``estimated_w=None``.
                        "individually_identifiable": False,
                        "members": [
                            {
                                "entity_id": member.entity_id,
                                "name": labels.get(member.entity_id, member.entity_id),
                                "estimated_w": member.estimated_w,
                            }
                            for member in measured.members
                        ],
                        "evidence": list(measured.evidence),
                        # Additive: the shared step this total was taken from, for
                        # a **residual** group -- a scene whose other members were
                        # also measured switching on their own and are placed at
                        # their own watts.  ``None`` for an ordinary group, whose
                        # ``total_w`` *is* the measured step (HB §18: absent, not
                        # a copy of the number beside it).
                        "residual_of_w": measured.residual_of_w,
                        # Additive: how this group was established.  A caller that
                        # does not read it is unaffected; the panel can say the
                        # members toggle together rather than that a fit separated
                        # them.
                        "source": "co_toggle",
                    }
                )

            accepted: list[dict[str, Any]] = []
            for placement in plan.accepted:
                ct_id = placement.reader_id
                entity_id = placement.entity_id
                ct_label, panel_name = _channel_label(ct_id)
                match = placement.match
                components = placement.confidence
                accepted.append(
                    {
                        "device_id": placement.device_id,
                        "entity_id": entity_id,
                        "name": labels.get(entity_id, entity_id),
                        "ct_id": ct_id,
                        "ct_label": ct_label,
                        "panel_name": panel_name,
                        # The ranked step: a median of the expected-direction
                        # transitions, which is what ``on_w`` always meant here.
                        # ``SwitchMatch`` does not measure the two directions
                        # separately, so ``off_w`` is None rather than a copy of
                        # this number pretending to be a second measurement.
                        "on_w": placement.on_w,
                        "off_w": None,
                        "symmetry": None if match is None else match.symmetry,
                        "agreement": None if match is None else match.agreement,
                        # Gate-path vocabulary: ``corroborations`` was a count of
                        # independent on/off *pairs* and ``specificity_z`` the
                        # winning row's margin.  A ranked match carries neither,
                        # so they are None rather than a differently-meaning
                        # number under the same name (HB §18).
                        "corroborations": None,
                        "specificity_z": None,
                        # Additive to the frozen shape: the sort key that ranked
                        # this hypothesis (a display-layer value; no contract
                        # gains a blended scalar, ADR-0007/DEC-24) and its
                        # seven-component vector.
                        "confidence": None if match is None else match.confidence,
                        "confidence_components": (
                            None if components is None else components.model_dump()
                        ),
                        "dimmable": bool(placement.dimming_curve),
                        "evidence": list(placement.evidence),
                        "applied": False,
                    }
                )

            stats["accepted"] = len(accepted)
            stats["groups"] = len(groups)
            stats["withheld"] = len(withheld)

            # Candidate-level refusals ("this entity can never prove runtime") and
            # placement-level refusals ("this evidence may not become a device") are
            # both reported.
            refused: dict[str, Any] = dict(plan.refused)
            for entity_id, reason in _named_refusals().items():
                refused.setdefault(entity_id, reason)
            accepted_ids = {item["entity_id"] for item in accepted}
            withheld = {
                key: value
                for key, value in withheld.items()
                if key not in refused and key not in accepted_ids
            }
            stats["withheld"] = len(withheld)
            return (
                report,
                plan,
                groups,
                withheld,
                row_noise,
                accepted,
                refused,
            )

        (
            report,
            plan,
            groups,
            withheld,
            row_noise,
            accepted,
            refused,
        ) = await asyncio.to_thread(_analyse)
        stats["withheld"] = len(withheld)

        # Truthful ``unresolved``: an entity the ranking scored is no longer
        # "unresolved" because the gate path disliked it -- the plan decides.
        # So drop the gate path's reason for every ranked entity (a placed
        # fixture must never be reported as ``too_few_corroborations``), keep it
        # for the entities the ranking never scored (there, "no row responded"
        # is still the only honest statement), and add the plan's own verdicts.
        unresolved = {
            entity_id: reason
            for entity_id, reason in dict(report.unresolved).items()
            if entity_id not in plan.ranked
        }
        unresolved.update(dict(plan.unresolved))
        notes.extend(f"{entity_id}: {reason}" for entity_id, reason in unresolved.items())
        if stats["refused_entities"]:
            notes.append(
                f"{stats['refused_entities']} state entities are not candidates "
                "(a mode entity, or a domain whose state does not prove runtime)"
            )

        result: dict[str, Any] = {
            "ok": True,
            "applied": False,
            "lookback_hours": lookback_hours,
            "topology_version": topology_version,
            "stats": stats,
            "accepted": accepted,
            "refused": refused,
            "groups": groups,
            "withheld": withheld,
            "skipped": dict(report.skipped),
            # Additive to the frozen shape: kept from the pre-§3.3 payload so a
            # caller that already explained "why was this not placed?" keeps
            # working.  ``notes`` repeats them in human-readable form.
            "unresolved": unresolved,
            # Additive: every hypothesis the ranking scored, best first, so the
            # panel can say "best match 0.62, below your floor" instead of
            # "nothing" (design §4.1).  A placed fixture is present here too:
            # the rank is evidence about the fixture, not only about refusals.
            "ranked": _ranked_payload(plan),
            "row_noise_w": row_noise,
            "notes": notes,
        }
        if not plan.accepted:
            if allow_apply:
                version_id = self._retire_auto_placement_state(at=self._clock())
                if version_id is not None:
                    result["mapping_version_id"] = version_id
            return result
        if not allow_apply:
            if not self.config.auto_placement:
                result["detail"] = (
                    "auto placement is disabled: turn on the 'auto_placement' "
                    "App option (Add-on → Configuration) and send apply=true "
                    "to write these placements"
                )
            else:
                result["detail"] = (
                    "apply is false; pass apply=true to write these placements"
                )
            return result

        # Contract 3.0: an applied placement writes v3 rows only -- a Physical
        # Device per fixture and a discovered ``load_state`` link from its entity.
        now = self._clock()
        wrote = False
        for device in devices_for_plan(plan, created_at=now):
            if self.db.repos.entities.get_device(device.device_id) is None:
                self.db.repos.entities.upsert_device(device)
                wrote = True
        for link in links_for_plan(plan, valid_from=now):
            if self._apply_discovery_link(link, at=now):
                wrote = True
        # Every accepted fixture must stay linked; a dropped fixture's stale
        # open discovery load_state link is closed append-only so the link set
        # matches the accepted plan (non-discovery and power links are kept).
        accepted_entities = {placement.entity_id for placement in plan.accepted}
        for row in self.db.repos.entities.links():
            if (
                row.get("valid_until") is None
                and str(row["entity_id"]) not in accepted_entities
                and str(row["target_kind"]) == "device"
                and str(row["role"]) == "load_state"
                and str(row.get("declared_by") or "") == "discovery"
                and self.db.repos.entities.close_discovery_load_state_links(
                    str(row["entity_id"]), at=now
                )
            ):
                wrote = True
        # The placement's reader becomes a CANDIDATE mapping edge (S15).  The
        # version service owns the append-only write and the version bump.
        versions = getattr(self, "version_service", None)
        if versions is not None:
            version_id = self._apply_auto_placement_mapping(versions, plan, at=now)
            if version_id is not None:
                result["mapping_version_id"] = version_id
                wrote = True
        if wrote:
            self.db.log_system_event(
                "info",
                "configuration",
                f"auto placement created {len(plan.accepted)} device(s)",
            )
        # ``applied`` is per accepted item and only true once the write landed.
        for item in result["accepted"]:
            item["applied"] = True
        result["applied"] = True
        return result

    # -- idempotent auto-placement state ------------------------------------ #

    def _apply_discovery_link(self, link: Any, *, at: datetime) -> bool:
        """Store one plan's discovery ``load_state`` link idempotently.

        A matching open discovery ``load_state`` link (same entity and device)
        is reused with no new row.  Any other open discovery ``load_state`` link
        for the entity -- a stale target, or an older duplicate -- is closed
        append-only via the repository helper, and only then is a new link
        appended.  Non-discovery (user / HA) links and discovery
        ``power_measurement`` links are never touched.  When the exact
        ``(entity, target, role, valid_from)`` key is already occupied (a closed
        historical row at this frozen clock), ``valid_from`` advances past that
        row's ``valid_until`` so the new link is not silently ignored by
        ``INSERT OR IGNORE``.  Returns ``True`` when a row was inserted or at
        least one existing link was closed, and ``False`` on a pure reuse.
        """
        entities = self.db.repos.entities
        entity_id = str(getattr(link, "entity_id", ""))
        target_id = str(getattr(link, "target_id", ""))
        rows = entities.links()
        open_discovery = [
            row
            for row in rows
            if str(row["entity_id"]) == entity_id
            and str(row["target_kind"]) == "device"
            and str(row["role"]) == "load_state"
            and str(row.get("declared_by") or "") == "discovery"
            and row.get("valid_until") is None
        ]
        matching = [row for row in open_discovery if str(row["target_id"]) == target_id]
        if matching:
            # Reuse the newest open link to this device; close any older
            # duplicate of the same discovery link append-only.
            newest = max(matching, key=lambda row: str(row["valid_from"]))
            closed = entities.close_discovery_load_state_links(
                entity_id,
                at=at,
                keep_target_id=target_id,
                keep_valid_from=newest["valid_from"],
            )
            return bool(closed)
        closed = entities.close_discovery_load_state_links(entity_id, at=at)

        valid_from = at
        occupied = [
            row
            for row in rows
            if str(row["entity_id"]) == entity_id
            and str(row["target_kind"]) == "device"
            and str(row["target_id"]) == target_id
            and str(row["valid_from"]) == at.isoformat()
        ]
        if occupied:
            latest_until = max(
                (
                    datetime.fromisoformat(str(row["valid_until"]))
                    for row in occupied
                    if row.get("valid_until")
                ),
                default=None,
            )
            valid_from = (
                latest_until + timedelta(microseconds=1)
                if latest_until is not None
                else at + timedelta(microseconds=1)
            )
        if valid_from != at:
            from ..contracts import HaEntityLink

            link = HaEntityLink(
                entity_id=entity_id,
                target_kind="device",
                target_id=target_id,
                role=getattr(link, "role", "load_state"),
                valid_from=valid_from,
                declared_by="discovery",
            )
        inserted = entities.add_entity_link(link)
        return bool(inserted or closed)

    def retire_implausible_auto_placement_edges(self, *, at: datetime) -> str | None:
        """Retire in-force auto edges that violate the CT class rule (dev.63).

        A ``light.*`` fixture placed on a declared non-lighting CT is a class
        contradiction (see :mod:`wattmosaic_engine.electrical.ct_class`).
        Only contradicting ``auto_placement`` edges are retired append-only
        via :meth:`VersionService.retire_auto_placement_mapping_edges`; a new
        mapping version carrying every other active edge is proposed and
        promoted.  Non-auto (user/inference) edges and non-contradicting auto
        edges are preserved verbatim.  Returns the new mapping version id when
        one was appended, else ``None`` (no contradiction or no version
        service, so a repeated call is a true no-op with no version churn).
        """
        versions = getattr(self, "version_service", None)
        db = getattr(self, "db", None)
        if versions is None or db is None:
            return None
        active_id = versions.mapping_version_id()
        if not active_id:
            return None
        from .ct_guard import implausible_ct_map

        contradiction = implausible_ct_map(db, active_id)
        if not contradiction:
            return None
        active_rows = list(db.repos.mapping.mapping_edges(active_id))
        hidden = ("rejected", "retired")
        retire_ids: list[str] = []
        for row in active_rows:
            if str(row.get("declared_by") or "") != "auto_placement":
                continue
            if row.get("valid_until") is not None:
                continue
            if str(row.get("lifecycle") or "") in hidden:
                continue
            key = (
                str(row.get("subject_kind") or ""),
                str(row.get("subject_id") or ""),
                str(row.get("endpoint_id") or ""),
            )
            if key in contradiction:
                retire_ids.append(str(row["mapping_edge_id"]))
        if not retire_ids:
            return None
        retired = versions.retire_auto_placement_mapping_edges(
            at=at, ids=sorted(retire_ids)
        )
        if not retired:
            return None
        dropped = {str(edge_id) for edge_id in retired}
        carried = sorted(
            {
                str(row["mapping_edge_id"])
                for row in active_rows
                if str(row["mapping_edge_id"]) not in dropped
            }
        )
        version_id = versions.propose_mapping_ids(carried, None)
        versions.promote_mapping(version_id, "implausible ct repair")
        return version_id

    def _retire_auto_placement_state(self, *, at: datetime) -> str | None:
        """Withdraw discovery's own prior auto-placement state, append-only.

        Used by every apply path that places nothing this run (empty plan or a
        short-circuit).  Open discovery ``load_state`` links are closed; every
        in-force ``auto_placement`` mapping edge is retired and a new mapping
        version carrying only the kept non-auto edges is appended and promoted.
        Returns the new mapping version id when one was appended, else ``None``.
        """
        from ..versioning.service import _map_edge_contract

        entities = self.db.repos.entities
        for row in entities.links():
            if (
                row.get("valid_until") is None
                and str(row["target_kind"]) == "device"
                and str(row["role"]) == "load_state"
                and str(row.get("declared_by") or "") == "discovery"
            ):
                entities.close_discovery_load_state_links(
                    str(row["entity_id"]), at=at
                )
        versions = getattr(self, "version_service", None)
        if versions is None:
            return None
        active_id = versions.mapping_version_id()
        kept: list[Any] = []
        active_ids: set[str] = set()
        if active_id:
            active_rows = list(self.db.repos.mapping.mapping_edges(active_id))
            active_ids = {str(row["mapping_edge_id"]) for row in active_rows}
            kept = [
                edge
                for edge in (_map_edge_contract(row) for row in active_rows)
                if getattr(edge, "declared_by", None) != "auto_placement"
            ]
        retired = versions.retire_auto_placement_mapping_edges(at=at)
        carried = sorted({edge.mapping_edge_id for edge in kept})
        if not retired and active_ids == set(carried):
            return None
        version_id = versions.propose_mapping_ids(carried, None)
        versions.promote_mapping(version_id, "auto placement withdrawn")
        return version_id

    def _apply_auto_placement_mapping(
        self,
        versions: Any,
        plan: PlacementPlan,
        *,
        at: datetime,
        only_subject: tuple[str, str] | None = None,
    ) -> str | None:
        """Converge the active version onto this run's auto-placement edges.

        The active version's rows are compared with ``mapping_edges_for_plan``
        by subject: an unchanged auto edge is kept in place (same id, original
        ``valid_from`` and evidence -- no churn), an auto edge whose subject was
        dropped or moved is retired append-only, and a genuinely new or moved
        edge is declared with a collision-free ``-rN`` id via a plain INSERT,
        never ``INSERT OR REPLACE``.  A subject that already has an in-force
        non-auto edge is not given an auto edge: a user declaration wins.  When
        nothing changed, no version is proposed and no promotion is fired, so a
        repeated unchanged apply is a true no-op.  Returns the new version id,
        or ``None`` when nothing changed or no version service is wired.
        """
        from ..versioning.service import _map_edge_contract

        active_id = versions.mapping_version_id()
        active_rows = (
            list(self.db.repos.mapping.mapping_edges(active_id)) if active_id else []
        )
        active_edges = [_map_edge_contract(row) for row in active_rows]
        hidden = {"rejected", "retired"}

        def _in_force(edge: Any) -> bool:
            lifecycle = str(getattr(edge.lifecycle, "value", edge.lifecycle))
            return getattr(edge, "valid_until", None) is None and lifecycle not in hidden

        kept = [
            edge
            for edge in active_edges
            if getattr(edge, "declared_by", None) != "auto_placement"
        ]
        non_auto_subjects = {
            (str(edge.subject_kind), str(edge.subject_id))
            for edge in kept
            if _in_force(edge)
        }
        # The active version's in-force auto rows, keyed by subject.  Rows that
        # are already retired/rejected (or missing from the active snapshot) are
        # not current desired state and must not count as in-force.
        current_auto: dict[tuple[str, str], Any] = {}
        for edge in active_edges:
            if getattr(edge, "declared_by", None) != "auto_placement":
                continue
            if not _in_force(edge):
                continue
            key = (str(edge.subject_kind), str(edge.subject_id))
            current_auto.setdefault(key, edge)

        desired = {
            (str(edge.subject_kind), str(edge.subject_id)): edge
            for edge in mapping_edges_for_plan(plan, valid_from=at)
            if (str(edge.subject_kind), str(edge.subject_id)) not in non_auto_subjects
        }
        if only_subject is not None:
            # A runtime clean single-toggle placement converges only the named
            # subject's auto edge; every other subject's in-force auto edge is
            # retained unchanged (still append-only, never retired as a side
            # effect of one toggle).
            for key, edge in current_auto.items():
                if key != only_subject:
                    desired.setdefault(key, edge)
        removed = sorted(
            current_auto[key].mapping_edge_id
            for key in current_auto
            if key not in desired
        )
        changed = sorted(
            current_auto[key].mapping_edge_id
            for key, edge in desired.items()
            if key in current_auto
            and str(current_auto[key].endpoint_id) != str(edge.endpoint_id)
        )

        if not removed and not changed and not [
            key for key in desired if key not in current_auto
        ]:
            return None

        retired = versions.retire_auto_placement_mapping_edges(
            at=at, ids=[*removed, *changed]
        )
        taken = set(self.db.repos.mapping.mapping_edge_ids())
        fresh: list[Any] = []
        for key, edge in sorted(desired.items()):
            existing = current_auto.get(key)
            if existing is not None and str(existing.endpoint_id) == str(edge.endpoint_id):
                continue
            new_edge = self._collision_free_edge(edge, taken)
            versions.declare_mapping_edge_row(new_edge)
            taken.add(new_edge.mapping_edge_id)
            fresh.append(new_edge)

        kept_ids = sorted({edge.mapping_edge_id for edge in kept})
        retained_ids = sorted(
            edge.mapping_edge_id
            for key, edge in current_auto.items()
            if key in desired
            and str(edge.endpoint_id) == str(desired[key].endpoint_id)
            and edge.mapping_edge_id not in set(retired)
        )
        fresh_ids = sorted({edge.mapping_edge_id for edge in fresh})
        new_ids = sorted({*kept_ids, *retained_ids, *fresh_ids})
        if not retired and not fresh and new_ids == sorted(str(row["mapping_edge_id"]) for row in active_rows):
            return None
        version_id = versions.propose_mapping_ids(new_ids, None)
        versions.promote_mapping(version_id, "auto placement")
        return version_id

    @staticmethod
    def _collision_free_edge(edge: Any, taken: set[str]) -> Any:
        """Give ``edge`` an id that collides with nothing in ``taken``.

        The canonical id is ``me::<device>-><reader>``; when it is already held
        (for example by a retired row) the suffix follows the family already in
        the table (``-r2`` after the base, then ``-r3``), matching the repair
        tool's allocation so an id is never rewritten or reused.
        """
        canonical = str(edge.mapping_edge_id)
        if canonical not in taken:
            return edge
        base = canonical
        if "-r" in base and base.rsplit("-r", 1)[1].isdigit():
            base = base.rsplit("-r", 1)[0]
        revisions = [
            int(item.rsplit("-r", 1)[1])
            for item in taken
            if item.startswith(base + "-r") and item.rsplit("-r", 1)[1].isdigit()
        ]
        suffix = (max(revisions) + 1) if revisions else 2
        candidate = f"{base}-r{suffix}"
        while candidate in taken:
            suffix += 1
            candidate = f"{base}-r{suffix}"
        return edge.model_copy(update={"mapping_edge_id": candidate})


#: ``_fit_rows`` releases the GIL (``time.sleep(0)``) after this many rows, so a
#: Discover over ~1 M recorder rows on a worker thread lets the event loop run.
FIT_ROWS_YIELD_EVERY = 20_000


def _fit_rows(rows: Any, *, numeric_only: bool = False) -> list[Mapping[str, Any]]:
    """The recorder rows the group fit may read, without copying them.

    Keeps every :class:`Mapping` row (and, with ``numeric_only``, only rows whose
    state is a finite number -- see :func:`_is_numeric_state`) in recorder
    order.  The rows themselves are passed through by reference: the fit only
    reads them, and a per-row ``dict(row)`` over a 168 h window (~1 M rows) was
    the dominant GIL holder during Discover.  It runs on the analysis worker
    thread, and it yields the GIL periodically so the event loop is not starved
    (ADR-0033).
    """
    if not isinstance(rows, (list, tuple)):
        rows = list(rows) if isinstance(rows, Iterable) else []
    out: list[Mapping[str, Any]] = []
    append = out.append
    for start in range(0, len(rows), FIT_ROWS_YIELD_EVERY):
        if start:
            time.sleep(0)
        chunk = rows[start : start + FIT_ROWS_YIELD_EVERY]
        if numeric_only:
            for row in chunk:
                if isinstance(row, Mapping) and _is_numeric_state(row):
                    append(row)
        else:
            for row in chunk:
                if isinstance(row, Mapping):
                    append(row)
    return out


def _ranked_payload(plan: PlacementPlan) -> list[dict[str, Any]]:
    """Every hypothesis the ranking scored, best first, as a JSON-ready list.

    One entry per entity (its best hypothesis), each naming the reader, the sort
    key that ranked it and the seven-component vector -- never a blended scalar
    inside a contract (ADR-0007, DEC-24).  ``SwitchMatch`` lives in the discovery
    layer, so exposing its number here is a display value, not a stored field.

    The list is additive to the frozen response shape: a caller that does not
    read ``ranked`` is unaffected, and one that does can show "best match 0.62
    on ct_lighting, below your auto-place floor" instead of "nothing".
    """
    entries: list[dict[str, Any]] = []
    placed = {placement.entity_id: placement for placement in plan.accepted}
    for entity_id, match in plan.ranked.items():
        group = plan.group_for_entity(entity_id)
        placement = placed.get(entity_id)
        entries.append(
            {
                "entity_id": entity_id,
                "ct_id": match.ct_id,
                "confidence": match.confidence,
                "confidence_components": (
                    confidence_vector_for_match(match).model_dump()
                ),
                # A grouped fixture's own step was never measured: the row moved
                # by the group's sum, which every member's score sees whole.  So
                # the per-member number is absent -- ``None``, never the shared
                # step restated as if it were this fixture's (HB §18).  The step
                # itself is reported once, by the group.  A placed fixture reports
                # the wattage it was placed at, which is its own measured solo
                # step when individual evidence outranked a co-toggle group --
                # never the pooled number that also saw the scene's shared step.
                "typical_w": (
                    placement.on_w
                    if placement is not None
                    else None if group is not None else match.typical_w
                ),
                "response_rate": match.response_rate,
                "agreement": match.agreement,
                "symmetry": match.symmetry,
                "strength": match.strength,
                "specificity": match.specificity,
                "corroboration": match.corroboration,
                # Additive: whether the history identifies this reader at all.
                # A non-empty ``tied_with`` means other readers moved identically
                # on the same transitions (a nested parent/child pair), so the
                # best match is a *set* of candidates and the panel must show it
                # as one rather than as a confident row (design §8a R-3).
                "identifiable": match.identifiable,
                "tied_with": list(match.tied_with),
                # Additive: readers whose steps this one strictly contains on the
                # same transitions.  That is the measured signature of an ancestor
                # -- the row is a superset of a real circuit -- so ``specificity``
                # already discounts it.  Carrying the marker lets the panel say
                # *why* a row ranked where it did (design §8a R-5).
                "is_container": match.is_container,
                "contained_readers": list(match.contained_readers),
                # Additive: the same relation seen from the other end, and whether
                # watts alone can establish a hierarchy at all.  An *open* pair is
                # a hierarchy or a scene and the panel must present the rows as a
                # set the user declares, never as a confident pick (design §8a
                # R-6).
                "contained_by": list(match.contained_by),
                "containment_open": match.containment_open,
                "placed": entity_id in placed,
                # Additive: the group this fixture belongs to, if any.  A grouped
                # fixture is never ``placed``; the group carries its measured
                # total instead, so the panel shows one row rather than N rows
                # each claiming the whole step.
                "grouped_with": (
                    list(group.member_entity_ids) if group is not None else []
                ),
                "reason": plan.refused.get(entity_id),
            }
        )
    entries.sort(key=lambda entry: (-entry["confidence"], entry["entity_id"]))
    return entries


def _is_numeric_state(row: Mapping[str, Any]) -> bool:
    """True when a recorder row's state is a number, i.e. an actual measurement.

    A CT row legitimately reports ``unavailable`` while its bridge restarts
    (observed on the reference install inside a 7-day window).  That row carries
    no watts, and the group fit's row parser raises on it rather than skipping
    it.  ``parse_history_payload`` already drops such rows when building
    ``readings``, so this keeps the fit's input consistent with the evidence the
    correlation used instead of inventing a second interpretation.
    """
    raw = row.get("s", row.get("state"))
    if raw is None or isinstance(raw, bool):
        return False
    if isinstance(raw, (int, float)):
        return math.isfinite(raw)
    try:
        value = float(str(raw).strip())
    except (TypeError, ValueError):
        return False
    return math.isfinite(value)

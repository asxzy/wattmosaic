"""Repair the live dev data so real-time light-toggle attribution can work.

A freshly discovered install has measurement endpoints but almost no declared
attribution: smart-plug scopes stay ``candidate`` (so their readings are never
MEASURED), no ``load_state`` link ties a plug's ``switch.*`` entity to its
device, and the mapping version is empty (so a confirmed plug has no column in
the observation operator at all).  A ``light.*`` entity is worse: it has no
device and no reader, so a real toggle can never reach inference.

This tool repairs exactly those gaps, conservatively, and refuses to invent
anything:

* a smart plug is repaired only when its HA device publishes exactly one
  ``switch.*`` control entity; that switch gets a ``load_state`` link and the
  endpoint's single-subject scope is confirmed through the public
  ``POST /api/v1/endpoints/{id}/scope`` route (never by writing scope columns).
  A user mapping edge for the plug is planned only once its scope is confirmed;
* a light is repaired only when a discovery report already placed it on a
  *lighting* circuit CT at or above :data:`MIN_LIGHT_CONFIDENCE`; the light gets
  a physical device (if missing), a ``load_state`` link and one user mapping
  edge.  A missing or non-numeric confidence is refused with an explicit
  reason, never treated as 0 or silently accepted.  ``--max-lights`` bounds the
  number of new light paths (default: unlimited; ``0`` plans none; negative
  values clamp to 0) and a light skipped by the limit is reported with that
  reason.  Every other light is recorded as ambiguous or unassessed and left
  alone;
* topology edges are declared only for a ``panel_main`` endpoint whose
  ``panel_id`` matches CT circuit children, and only when no in-force edge
  already states that containment.  On an install without ``panel_main``
  endpoints nothing is invented.

All database writes are append-only (new ``valid_from`` rows, a new mapping
version) and never delete a row.  The default is a dry run: it prints the plan
and touches nothing.  ``--apply`` writes inside one transaction and validates
the result before committing; a second ``--apply`` is a no-op that exits 0.

The plan and the ``--report`` JSON also carry what discovery found but
refused, without writing any of it:

* ``ranked_candidates`` -- every ranked hypothesis (light and non-light) with
  its confidence, typical watts, ``identifiable`` / ``containment_open`` /
  ``contained_by`` / ``contained_readers`` / ``tied_with`` / ``grouped_with``
  fields, the exact discovery ``reason`` and the repair ``status``;
* ``groups`` -- tier-B ``aggregate_fit`` and proven ``co_toggle`` advisory
  groups with ``total_w``, r2 stats, omitted r2 as ``null``, and every
  member's ``estimated_w`` kept ``null`` when no individual wattage was
  measured (absent is null, never zero);
* ``ambiguous`` reasons -- the specific discovery sentence is preserved
  verbatim (truncated to 300 chars), including ``refused`` / ``unresolved``
  entries the ranked row omitted;
* ``manual_actions`` -- for every ranked light left unmapped, a
  ``requires_confirmation`` suggestion with complete ``POST
  /api/v1/physical-devices``, ``POST /api/v1/entity-links`` and ``POST
  /api/v1/mapping-edges`` bodies (no ``mapping_edge_id``) and one
  ``endpoint_options`` entry per candidate row, covering both the ranked row
  and any group that contains the fixture;
* ``topology_review`` -- open-containment / tie rows with the warning and a
  conditional ``POST /api/v1/topology/edges`` candidate (never written
  automatically) so a person verifies the wiring before declaring it.

These are suggestions only and never count as ``writes``; ``--apply`` does not
POST them.  The operator confirms the ones they trust through the public API.

Scope confirmation uses the live HTTP API and is a separate phase from the
offline database write, because the engine must be running for the API and
stopped for the offline transaction::

    # 1. dry run against a database copy (read-only, prints the plan)
    python tools/dev/repair_live_attribution.py --db /tmp/copy.db \\
        --ha-inventory /tmp/ha_inventory.json --discovery-report /tmp/discover.json

    # 2. confirm plug scopes through the running engine's public route
    python tools/dev/repair_live_attribution.py --confirm-scopes \\
        --db /tmp/copy.db --ha-inventory ... --discovery-report ... \\
        --api-url http://127.0.0.1:8790 --api-token "$WM_API_TOKEN"

    # 3. stop the engine, then write devices / links / mapping offline
    python tools/dev/repair_live_attribution.py --apply --db /data/wattmosaic.db \\
        --ha-inventory ... --discovery-report ...

``--confirm-scopes`` never writes the database; it only calls the API and
reports the confirmed endpoints.  The database path is never printed with a
token, and the optional report contains only ids already stored in the engine's
own database.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sqlite3
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

#: A Home Assistant device publishes exactly one of these domains when it is a
#: single controllable load.
CONTROL_DOMAINS = frozenset(
    {"light", "switch", "fan", "media_player", "cover", "valve", "climate"}
)

#: Valid ``HaEntityRole`` values (contracts/entities.py).  ``state`` is not one:
#: it was retired and would be dropped by the contract validator.
VALID_ROLES = frozenset(
    {
        "load_state",
        "mode_only",
        "power_measurement",
        "energy_counter",
        "availability",
        "unknown",
    }
)

VALID_LINK_DECLARERS = frozenset({"user", "ha_device_link", "discovery", "migration"})
VALID_LINK_TARGET_KINDS = frozenset({"device", "component"})
VALID_MAPPING_DECLARERS = frozenset({"user", "auto_placement", "inference", "migration"})
VALID_MAPPING_SUBJECT_KINDS = frozenset({"device", "component", "unknown_profile"})
VALID_MAPPING_LIFECYCLES = frozenset(
    {
        "candidate",
        "provisional",
        "confirmed",
        "conflicted",
        "suspected_change",
        "rejected",
        "retired",
    }
)
VALID_OBSERVABILITIES = frozenset(
    {"direct", "expected", "inferred", "partial", "unknown", "not_observable", "conflicted"}
)
VALID_TOPOLOGY_DECLARERS = frozenset({"user", "inference", "migration"})
VALID_TOPOLOGY_LIFECYCLES = frozenset(
    {
        "candidate",
        "provisional",
        "structural",
        "conflicted",
        "suspected_change",
        "rejected",
        "retired",
    }
)
VALID_TOPOLOGY_RELATIONS = frozenset(
    {"contains", "shared_load", "paired_leg", "correlated", "same_conductor"}
)

#: Only a light placed on a lighting circuit at this confidence is repaired.
#: It is well above the auto-placement floor (0.75) because a user-declared
#: mapping edge is authoritative, not a candidate suggestion.
MIN_LIGHT_CONFIDENCE = 0.90

#: ``--max-lights`` default: no cap, so a run with several eligible lights does
#: not silently stop planning after the first one.  Pass a non-negative count
#: to bound the number of new light paths; an existing complete path is not
#: counted against it, and a negative value is clamped to 0.
UNLIMITED_LIGHTS = -1

#: The engine's auto-place floor (``AUTO_PLACE_FLOOR``, docs/api.md §3.8).
#: Ranked candidates at or above it are surfaced with conditional
#: manual-confirmation action bodies; weaker ones are reported only.  This
#: never widens the automatic repair gate, which stays at
#: :data:`MIN_LIGHT_CONFIDENCE` and the lighting-circuit check.
AUTO_PLACE_FLOOR = 0.75

#: A reader whose name or id says "light" is a lighting circuit.  A light must
#: never be mapped to a bidet/furnace/EV circuit merely because the ranking
#: scored it highest there.
LIGHTING_READER_MARKERS = ("light", "lamp", "lighting")

DEFAULT_DB = "/data/wattmosaic.db"

_JSON = dict[str, Any]

_SLUG_RE = re.compile(r"[^a-z0-9]+")


# --------------------------------------------------------------------------- #
# Small helpers.
# --------------------------------------------------------------------------- #


def now_iso() -> str:
    """The engine's timestamp spelling (UTC, ``+00:00``, microseconds)."""
    return datetime.now(UTC).isoformat()


def digest(ids: list[str]) -> str:
    """The mapping/topology version digest: sha256 of the sorted JSON id list."""
    payload = json.dumps(sorted(ids), separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def auto_device_id(entity_id: str) -> str:
    """Stable device id for a fixture, identical to ``auto_placement.auto_device_id``.

    Kept in lockstep with the engine so a later auto placement recognises the
    device this repair already created instead of minting a second one.
    """
    stem = str(entity_id).strip()
    domain, _, object_id = stem.partition(".")
    basis = object_id if domain and object_id else stem
    slug = _SLUG_RE.sub("_", basis.lower()).strip("_")
    return f"dev_auto_{slug or 'fixture'}"


def evidence_json() -> str:
    """An empty ``EdgeEvidence`` blob, byte-identical to the engine's own dump."""
    return json.dumps(
        {
            "support": 0,
            "conflict": 0,
            "parent_only": 0,
            "independent_causes": 0,
            "last_support_at": None,
            "last_conflict_at": None,
            "support_w": 0.0,
            "conflict_w": 0.0,
        },
        separators=(",", ":"),
    )


def domain_of(entity_id: str) -> str:
    return entity_id.split(".", 1)[0] if "." in entity_id else entity_id


def connect(path: str, *, readonly: bool) -> sqlite3.Connection:
    """Open the database; a dry run must never be able to write."""
    if readonly:
        quoted = urllib.parse.quote(str(Path(path).resolve()), safe="/")
        conn = sqlite3.connect(
            f"file:{quoted}?mode=ro", uri=True, timeout=30.0, isolation_level=None
        )
    else:
        conn = sqlite3.connect(path, timeout=30.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=10000")
    return conn


# --------------------------------------------------------------------------- #
# Home Assistant inventory (read-only).
# --------------------------------------------------------------------------- #


def load_inventory(args: argparse.Namespace) -> dict[str, Any]:
    """The HA registry/states snapshot the plan is derived from.

    A saved dump (``--ha-inventory``) is preferred: it makes a repair
    reproducible after the fact.  Without one, the inventory is read live over
    the WebSocket registry API plus the REST states endpoint -- reads only.
    """
    if args.ha_inventory:
        raw = json.loads(Path(args.ha_inventory).read_text())
    elif args.ha_url and args.ha_token:
        raw = fetch_inventory(args.ha_url, args.ha_token)
    else:
        return {"entities": {}, "devices": {}, "areas": {}, "states": {}}
    if args.dump_ha_inventory:
        Path(args.dump_ha_inventory).write_text(json.dumps(raw, indent=1, sort_keys=True))
    entities_raw = raw.get("entities") or []
    devices_raw = raw.get("devices") or []
    areas_raw = raw.get("areas") or []
    states_raw = raw.get("states") or {}
    entities: dict[str, Any]
    if isinstance(entities_raw, dict):
        entities = {str(key): value for key, value in entities_raw.items()}
    else:
        entities = {
            str(item["entity_id"]): item
            for item in entities_raw
            if isinstance(item, dict) and item.get("entity_id")
        }
    devices: dict[str, Any]
    if isinstance(devices_raw, dict):
        devices = {str(key): value for key, value in devices_raw.items()}
    else:
        devices = {
            str(item["id"]): item
            for item in devices_raw
            if isinstance(item, dict) and item.get("id")
        }
    areas: dict[str, Any]
    if isinstance(areas_raw, dict):
        areas = {str(key): value for key, value in areas_raw.items()}
    else:
        areas = {
            str(item["area_id"]): item
            for item in areas_raw
            if isinstance(item, dict) and item.get("area_id")
        }
    states: dict[str, Any]
    if isinstance(states_raw, dict):
        states = {str(key): value for key, value in states_raw.items()}
    else:
        states = {
            str(item["entity_id"]): item
            for item in states_raw
            if isinstance(item, dict) and item.get("entity_id")
        }
    return {"entities": entities, "devices": devices, "areas": areas, "states": states}


def fetch_inventory(url: str, token: str) -> dict[str, Any]:
    """Read the HA registries and states.  Performs no service call."""
    base = url.strip().rstrip("/")
    if not base.startswith(("http://", "https://")):
        base = "http://" + base
    if base.endswith("/api"):
        base = base[: -len("/api")]
    states_raw = _http_json(f"{base}/api/states", token=token)
    states = {
        str(item["entity_id"]): item
        for item in states_raw
        if isinstance(item, dict) and item.get("entity_id")
    }
    requests = [
        {"type": "config/entity_registry/list"},
        {"type": "config/device_registry/list"},
        {"type": "config/area_registry/list"},
    ]
    ws_url = base.replace("https://", "wss://").replace("http://", "ws://") + "/api/websocket"
    replies = _ws_requests(ws_url, token, requests)
    return {
        "entities": replies[0] or [],
        "devices": replies[1] or [],
        "areas": replies[2] or [],
        "states": states,
    }


def _ws_requests(url: str, token: str, requests: list[dict[str, Any]]) -> list[Any]:
    """Run registry requests over the HA WebSocket API (lazy ``websockets`` import)."""
    from websockets.sync.client import connect  # noqa: PLC0415 - optional dependency

    results: list[Any] = [None] * len(requests)
    with connect(url, open_timeout=20, close_timeout=5, max_size=None) as ws:
        hello = json.loads(ws.recv(timeout=20))
        if hello.get("type") != "auth_required":
            raise RuntimeError(f"unexpected HA greeting: {hello.get('type')!r}")
        ws.send(json.dumps({"type": "auth", "access_token": token}))
        auth = json.loads(ws.recv(timeout=20))
        if auth.get("type") != "auth_ok":
            raise RuntimeError("Home Assistant rejected the token")
        pending = set(range(1, len(requests) + 1))
        for index, request in enumerate(requests, start=1):
            ws.send(json.dumps({"id": index, **request}))
        while pending:
            message = json.loads(ws.recv(timeout=60))
            message_id = message.get("id")
            if message_id in pending and "success" in message:
                if not message.get("success"):
                    raise RuntimeError(f"HA request {message_id} failed: {message.get('error')}")
                results[int(message_id) - 1] = message.get("result")
                pending.discard(message_id)
    return results


def _http_json(
    url: str,
    *,
    token: str | None = None,
    payload: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 30.0,
) -> Any:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(url, data=data, method="GET" if data is None else "POST")
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    request.add_header("Content-Type", "application/json")
    for key, value in (headers or {}).items():
        request.add_header(key, value)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - fixed URL
            body = response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:400]
        raise RuntimeError(f"HTTP {exc.code} from {url.split('?')[0]}: {detail}") from exc
    return json.loads(body) if body else None


# --------------------------------------------------------------------------- #
# Plan.
# --------------------------------------------------------------------------- #


class Plan:
    """Everything the repair intends to do, plus what it refused to guess."""

    def __init__(self) -> None:
        self.scopes: list[_JSON] = []
        self.devices: list[_JSON] = []
        self.device_backfills: list[_JSON] = []
        self.entity_backfills: list[_JSON] = []
        self.links: list[_JSON] = []
        self.retired_links: list[_JSON] = []
        self.mapping_edges: list[_JSON] = []
        self.retired_mapping_edges: list[_JSON] = []
        self.topology_edges: list[_JSON] = []
        self.lights: list[str] = []
        self.unresolved: dict[str, str] = {}
        self.ambiguous: dict[str, str] = {}
        self.unassessed_lights: list[str] = []
        self.ranked_candidates: list[_JSON] = []
        self.groups: list[_JSON] = []
        self.manual_actions: list[_JSON] = []
        self.topology_review: list[_JSON] = []
        self.notes: list[str] = []

    @property
    def writes(self) -> int:
        """Database writes performed by ``--apply`` (scope confirmations excluded)."""
        return (
            len(self.devices)
            + len(self.device_backfills)
            + len(self.entity_backfills)
            + len(self.links)
            + len(self.retired_links)
            + len(self.mapping_edges)
            + len(self.retired_mapping_edges)
            + len(self.topology_edges)
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "scopes": self.scopes,
            "devices": self.devices,
            "device_backfills": self.device_backfills,
            "entity_backfills": self.entity_backfills,
            "links": self.links,
            "retired_links": self.retired_links,
            "mapping_edges": self.mapping_edges,
            "retired_mapping_edges": self.retired_mapping_edges,
            "topology_edges": self.topology_edges,
            "repaired_lights": self.lights,
            "unresolved": self.unresolved,
            "ambiguous": self.ambiguous,
            "unassessed_lights": self.unassessed_lights,
            "ranked_candidates": self.ranked_candidates,
            "groups": self.groups,
            "manual_actions": self.manual_actions,
            "topology_review": self.topology_review,
            "notes": self.notes,
        }


def _rows(conn: sqlite3.Connection, sql: str, params: tuple[Any, ...] = ()) -> list[_JSON]:
    return [dict(row) for row in conn.execute(sql, params).fetchall()]


def _single_control_entities(inventory: dict[str, Any], ha_device_id: str) -> list[str]:
    """The controllable entities published by one HA device."""
    out = []
    for entity_id, entry in inventory["entities"].items():
        if entry.get("device_id") != ha_device_id:
            continue
        if domain_of(entity_id) in CONTROL_DOMAINS:
            out.append(entity_id)
    return sorted(out)


def _ha_device(inventory: dict[str, Any], ha_device_id: str | None) -> dict[str, Any]:
    if not ha_device_id:
        return {}
    return inventory["devices"].get(ha_device_id) or {}


def _ha_area_for_device(inventory: dict[str, Any], device: dict[str, Any]) -> str | None:
    area = device.get("area_id")
    if isinstance(area, str) and area.strip():
        return area.strip()
    return None


def _display_device_name(device: dict[str, Any], fallback: str) -> str:
    for key in ("name_by_user", "name"):
        value = device.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return fallback


def plan_plug_scopes(conn: sqlite3.Connection, inventory: dict[str, Any], plan: Plan) -> None:
    """Confirm every smart plug whose HA device publishes exactly one switch."""
    endpoints = _rows(
        conn,
        "SELECT endpoint_id, kind, entity_id, display_name, scope, scope_status, "
        "scope_subject_id, enabled FROM measurement_endpoints WHERE kind='smart_plug' "
        "ORDER BY endpoint_id",
    )
    if not endpoints:
        plan.notes.append("no smart_plug endpoints: nothing to confirm")
        return
    devices = {row["device_id"]: row for row in _rows(conn, "SELECT * FROM physical_devices")}
    for endpoint in endpoints:
        endpoint_id = str(endpoint["endpoint_id"])
        subject = endpoint.get("scope_subject_id")
        ha_device_id: str | None = None
        if subject and str(subject).startswith("pd_from_ha_"):
            ha_device_id = str(subject)[len("pd_from_ha_") :]
        else:
            entry = inventory["entities"].get(str(endpoint.get("entity_id") or "")) or {}
            candidate_ha = entry.get("device_id")
            if candidate_ha:
                candidate_subject = f"pd_from_ha_{candidate_ha}"
                if candidate_subject in devices or not subject:
                    subject = candidate_subject
                    ha_device_id = str(candidate_ha)
        if not subject or not ha_device_id:
            plan.unresolved[endpoint_id] = "no HA-device-derived scope subject to confirm"
            continue
        subject_id = str(subject)
        ha_device = _ha_device(inventory, ha_device_id)
        # Keep the power sensor's ha_entities row tied to its HA device when the
        # discovery bootstrap left that metadata column NULL.
        power_entity = str(endpoint.get("entity_id") or "")
        if power_entity:
            entry = inventory["entities"].get(power_entity) or {}
            entity_ha = entry.get("device_id")
            if entity_ha:
                plan_entity(conn, plan, power_entity, str(entity_ha))
        controls = _single_control_entities(inventory, ha_device_id)
        switches = [item for item in controls if item.startswith("switch.")]
        if not switches:
            plan.unresolved[endpoint_id] = (
                "its HA device publishes no switch.* entity, so the plug cannot be "
                "confirmed as one controllable load"
            )
            continue
        if len(switches) > 1:
            plan.unresolved[endpoint_id] = (
                "its HA device publishes several switch entities "
                f"({', '.join(switches)}); the load is not a single subject"
            )
            continue
        switch = switches[0]
        scope_confirmed = (
            endpoint.get("scope") == "single_subject"
            and endpoint.get("scope_status") == "confirmed"
        )
        if endpoint.get("scope_status") == "rejected":
            plan.unresolved[endpoint_id] = "its scope was rejected; not re-confirming a rejected scope"
            continue
        if not scope_confirmed:
            plan.scopes.append(
                {
                    "endpoint_id": endpoint_id,
                    "subject_id": subject_id,
                    "switch_entity_id": switch,
                    "from": {
                        "scope": endpoint.get("scope"),
                        "scope_status": endpoint.get("scope_status"),
                        "enabled": bool(endpoint.get("enabled")),
                    },
                }
            )
        device = devices.get(subject_id)
        if device is None:
            plan.devices.append(
                {
                    "device_id": subject_id,
                    "name": _display_device_name(ha_device, subject_id),
                    "ha_device_id": ha_device_id,
                    "area_id": _ha_area_for_device(inventory, ha_device),
                    "origin": "ha_device",
                }
            )
        elif not device.get("area_id"):
            area_id = _ha_area_for_device(inventory, ha_device)
            if area_id:
                plan.device_backfills.append({"device_id": subject_id, "area_id": area_id})
        plan_entity(conn, plan, switch, ha_device_id)
        plan_link(conn, plan, switch, subject_id, "load_state")
        if scope_confirmed:
            plan_mapping_edge(conn, plan, subject_id, endpoint_id)
        else:
            plan.notes.append(
                f"{endpoint_id}: scope is {endpoint.get('scope_status')!r}; the user mapping "
                "edge is planned after --confirm-scopes (it is only valid for a confirmed scope)"
            )


def plan_entity(
    conn: sqlite3.Connection,
    plan: Plan,
    entity_id: str,
    ha_device_id: str | None,
) -> None:
    """Ensure an ``ha_entities`` row exists and carries its HA device id."""
    row = conn.execute("SELECT * FROM ha_entities WHERE entity_id=?", (entity_id,)).fetchone()
    if row is None:
        item = {
            "entity_id": entity_id,
            "domain": domain_of(entity_id),
            "ha_device_id": ha_device_id,
        }
        if not any(existing["entity_id"] == entity_id for existing in plan.entity_backfills):
            plan.entity_backfills.append(item)
    elif not row["ha_device_id"] and ha_device_id:
        existing_item = next(
            (existing for existing in plan.entity_backfills if existing["entity_id"] == entity_id),
            None,
        )
        if existing_item is not None:
            existing_item["ha_device_id"] = ha_device_id
        else:
            plan.entity_backfills.append(
                {
                    "entity_id": entity_id,
                    "domain": row["domain"],
                    "ha_device_id": ha_device_id,
                }
            )


def plan_link(
    conn: sqlite3.Connection,
    plan: Plan,
    entity_id: str,
    target_id: str,
    role: str,
    *,
    declared_by: str = "user",
) -> None:
    """Ensure one in-force link; close a same-target link with a wrong role."""
    assert role in VALID_ROLES, role
    rows = _rows(
        conn,
        "SELECT * FROM ha_entity_links WHERE entity_id=? AND target_kind='device' "
        "AND target_id=? ORDER BY valid_from",
        (entity_id, target_id),
    )
    in_force = [row for row in rows if row.get("valid_until") is None]
    for row in in_force:
        if row["role"] == role:
            return
    for row in in_force:
        plan.retired_links.append(
            {
                "entity_id": entity_id,
                "target_kind": "device",
                "target_id": target_id,
                "valid_from": row["valid_from"],
                "role": row["role"],
            }
        )
    plan.links.append(
        {
            "entity_id": entity_id,
            "target_kind": "device",
            "target_id": target_id,
            "role": role,
            "declared_by": declared_by,
        }
    )


def plan_mapping_edge(
    conn: sqlite3.Connection,
    plan: Plan,
    device_id: str,
    endpoint_id: str,
    *,
    declared_by: str = "user",
) -> None:
    """Ensure one in-force user mapping edge from a device to its reader."""
    base = f"me::{device_id}->{endpoint_id}"
    rows = _rows(
        conn,
        "SELECT * FROM mapping_edges WHERE mapping_edge_id=? OR mapping_edge_id LIKE ? "
        "ORDER BY valid_from",
        (base, base + "-r%"),
    )
    for row in rows:
        if (
            row.get("valid_until") is None
            and row["subject_kind"] == "device"
            and row["subject_id"] == device_id
            and row["endpoint_id"] == endpoint_id
            and row["declared_by"] == declared_by
            and row["observability"] == "direct"
            and row["lifecycle"] == "confirmed"
        ):
            return
    # A subject has one most-specific mapped reader: retire any other in-force
    # edge for this subject so the new version never carries two.
    for row in _rows(
        conn,
        "SELECT * FROM mapping_edges WHERE subject_kind='device' AND subject_id=? "
        "AND valid_until IS NULL AND lifecycle NOT IN ('rejected','retired') "
        "ORDER BY valid_from",
        (device_id,),
    ):
        existing = next(
            (
                item
                for item in plan.retired_mapping_edges
                if item["mapping_edge_id"] == row["mapping_edge_id"]
            ),
            None,
        )
        if existing is None:
            plan.retired_mapping_edges.append(
                {
                    "mapping_edge_id": row["mapping_edge_id"],
                    "subject_id": row["subject_id"],
                    "endpoint_id": row["endpoint_id"],
                    "declared_by": row["declared_by"],
                    "lifecycle": row["lifecycle"],
                }
            )
    family = [row["mapping_edge_id"] for row in rows]
    edge_id = base
    if base in family:
        revisions = [
            int(item.rsplit("-r", 1)[1])
            for item in family
            if item.startswith(base + "-r") and item.rsplit("-r", 1)[1].isdigit()
        ]
        edge_id = f"{base}-r{(max(revisions) + 1) if revisions else 2}"
    existing_new = next(
        (
            item
            for item in plan.mapping_edges
            if item["subject_kind"] == "device"
            and item["subject_id"] == device_id
            and item["endpoint_id"] == endpoint_id
        ),
        None,
    )
    if existing_new is not None:
        return
    plan.mapping_edges.append(
        {
            "mapping_edge_id": edge_id,
            "subject_kind": "device",
            "subject_id": device_id,
            "endpoint_id": endpoint_id,
            "observability": "direct",
            "lifecycle": "confirmed",
            "declared_by": declared_by,
        }
    )


def _confidence_value(raw: Any) -> float | None:
    """Parse a confidence score, keeping absent/None/non-numeric distinct."""
    if raw is None or isinstance(raw, bool):
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def _light_path_state(
    conn: sqlite3.Connection,
    entity_id: str,
    device_id: str,
    reader: str,
) -> tuple[bool, str | None]:
    """Whether the light path already exists, and any conflicting user edge."""
    device = conn.execute(
        "SELECT 1 FROM physical_devices WHERE device_id=?", (device_id,)
    ).fetchone()
    link = conn.execute(
        "SELECT 1 FROM ha_entity_links WHERE entity_id=? AND target_kind='device' "
        "AND target_id=? AND role='load_state' AND valid_until IS NULL",
        (entity_id, device_id),
    ).fetchone()
    edges = _rows(
        conn,
        "SELECT * FROM mapping_edges WHERE subject_kind='device' AND subject_id=? "
        "AND valid_until IS NULL AND lifecycle NOT IN ('rejected','retired')",
        (device_id,),
    )
    matching = [
        row
        for row in edges
        if row["endpoint_id"] == reader
        and row["declared_by"] == "user"
        and row["observability"] == "direct"
        and row["lifecycle"] == "confirmed"
    ]
    other = [row for row in edges if row["endpoint_id"] != reader]
    if other:
        return False, f"already mapped to {other[0]['endpoint_id']!r}; not overriding that mapping"
    return bool(device and link and matching), None


def plan_light(
    conn: sqlite3.Connection,
    inventory: dict[str, Any],
    plan: Plan,
    placement: dict[str, Any],
    endpoints: dict[str, _JSON],
    *,
    max_lights: int | None = None,
) -> bool:
    """Repair one light placement, or record why it was refused.

    ``max_lights`` bounds the number of *new* light paths; ``None`` means no
    cap and a negative value is clamped to 0.  An existing complete path does
    not spend the budget.  A placement with no recorded confidence is refused
    explicitly rather than being read as 0.00.
    """
    entity_id = str(placement.get("entity_id") or "")
    reader = str(placement.get("ct_id") or "")
    confidence = _confidence_value(placement.get("confidence"))
    if not entity_id.startswith("light."):
        return False
    if confidence is None:
        plan.ambiguous[entity_id] = (
            "best placement has no confidence recorded, below the "
            f"{MIN_LIGHT_CONFIDENCE:.2f} confidence a user-declared mapping needs"
        )
        return False
    if confidence < MIN_LIGHT_CONFIDENCE:
        plan.ambiguous[entity_id] = (
            f"best placement is {confidence:.2f}, below the {MIN_LIGHT_CONFIDENCE:.2f} "
            "confidence a user-declared mapping needs"
        )
        return False
    endpoint = endpoints.get(reader)
    if endpoint is None or endpoint.get("kind") != "ct":
        plan.ambiguous[entity_id] = f"reader {reader!r} is not a circuit CT endpoint"
        return False
    label = f"{endpoint.get('display_name') or ''} {reader}".lower()
    if not any(marker in label for marker in LIGHTING_READER_MARKERS):
        plan.ambiguous[entity_id] = (
            f"reader {reader!r} ({endpoint.get('display_name')!r}) is not a lighting circuit"
        )
        return False
    entry = inventory["entities"].get(entity_id) or {}
    ha_device_id = entry.get("device_id")
    device = _ha_device(inventory, ha_device_id)
    if not ha_device_id or not device:
        plan.ambiguous[entity_id] = "its HA entity has no HA device to link to"
        return False
    controls = _single_control_entities(inventory, str(ha_device_id))
    if controls != [entity_id]:
        plan.ambiguous[entity_id] = (
            "its HA device publishes more than one control entity "
            f"({', '.join(controls) or 'none'}); one mapping edge would claim them all"
        )
        return False
    device_id = auto_device_id(entity_id)
    already, conflict = _light_path_state(conn, entity_id, device_id, reader)
    if conflict:
        plan.ambiguous[entity_id] = conflict
        return False
    if max_lights is None:
        limit = UNLIMITED_LIGHTS
    elif max_lights < 0:
        limit = 0
    else:
        limit = max_lights
    if not already and limit != UNLIMITED_LIGHTS and len(plan.lights) >= limit:
        plan.ambiguous[entity_id] = (
            f"--max-lights limit reached ({limit}); raise --max-lights to plan this light"
        )
        return False
    existing = conn.execute(
        "SELECT * FROM physical_devices WHERE device_id=?", (device_id,)
    ).fetchone()
    if existing is None:
        plan.devices.append(
            {
                "device_id": device_id,
                "name": _display_device_name(device, entity_id),
                "ha_device_id": str(ha_device_id),
                "area_id": _ha_area_for_device(inventory, device),
                "origin": "user",
            }
        )
    elif not existing["area_id"] and device.get("area_id"):
        plan.device_backfills.append({"device_id": device_id, "area_id": device["area_id"]})
    plan_entity(conn, plan, entity_id, str(ha_device_id))
    plan_link(conn, plan, entity_id, device_id, "load_state")
    plan_mapping_edge(conn, plan, device_id, reader)
    if entity_id not in plan.lights:
        plan.lights.append(entity_id)
    watts = placement.get("on_w")
    if watts is None:
        watts = placement.get("typical_w")
    watts_text = f"{float(watts):.1f} W measured" if watts is not None else "no wattage recorded"
    plan.notes.append(
        f"{entity_id} -> {reader} (confidence {confidence:.2f}, {watts_text})"
    )
    return True


def _entry_reasons(raw: Any) -> dict[str, str]:
    """Normalise discovery's entity->reason map (dict or list) to a dict."""
    if isinstance(raw, dict):
        return {
            str(key): str(value)
            for key, value in raw.items()
            if value is not None and str(value).strip()
        }
    if isinstance(raw, list):
        out: dict[str, str] = {}
        for item in raw:
            if not isinstance(item, dict):
                continue
            entity_id = item.get("entity_id")
            reason = item.get("reason")
            if entity_id and reason:
                out[str(entity_id)] = str(reason)
        return out
    return {}


def _normalise_groups(discovery: dict[str, Any]) -> list[_JSON]:
    """Carry discovery groups verbatim enough to audit, preserving absent values.

    Tier-B aggregate-fit groups and proven co-toggle groups are advisory evidence
    (they never become devices).  ``estimated_w`` stays ``None`` when discovery
    did not measure the member's own draw (absent is null, never zero).
    """
    out: list[_JSON] = []
    for raw in discovery.get("groups") or []:
        if not isinstance(raw, dict):
            continue
        members = [
            {
                "entity_id": str(member.get("entity_id") or ""),
                "name": member.get("name"),
                "estimated_w": member.get("estimated_w"),
            }
            for member in (raw.get("members") or [])
            if isinstance(member, dict)
        ]
        out.append(
            {
                "ct_id": raw.get("ct_id"),
                "ct_label": raw.get("ct_label"),
                "panel_name": raw.get("panel_name"),
                "total_w": raw.get("total_w"),
                "r2": raw.get("r2"),
                "r2_null_p95": raw.get("r2_null_p95"),
                "r2_margin": raw.get("r2_margin"),
                "individually_identifiable": raw.get("individually_identifiable"),
                "members": members,
                "evidence": list(raw.get("evidence") or []),
                "source": raw.get("source"),
                "residual_of_w": raw.get("residual_of_w"),
            }
        )
    return out


def _manual_steps(
    entity_id: str,
    endpoint_id: str,
    inventory: dict[str, Any],
) -> list[_JSON]:
    """The three documented API calls a person runs to confirm one placement.

    These are suggestions only.  They are never applied by ``--apply`` because
    the engine's own declarative routes own the append-only ids and versions.
    """
    entry = inventory["entities"].get(entity_id) or {}
    ha_device_id = entry.get("device_id")
    device = _ha_device(inventory, str(ha_device_id) if ha_device_id else None)
    device_id = auto_device_id(entity_id)
    device_body: _JSON = {
        "device_id": device_id,
        "name": _display_device_name(device, entity_id),
    }
    if ha_device_id:
        device_body["ha_device_id"] = str(ha_device_id)
    area_id = _ha_area_for_device(inventory, device)
    if area_id:
        device_body["area_id"] = area_id
    return [
        {
            "method": "POST",
            "path": "/api/v1/physical-devices",
            "body": device_body,
        },
        {
            "method": "POST",
            "path": "/api/v1/entity-links",
            "body": {
                "entity_id": entity_id,
                "target_kind": "device",
                "target_id": device_id,
                "role": "load_state",
            },
        },
        {
            "method": "POST",
            "path": "/api/v1/mapping-edges",
            "body": {
                "subject_kind": "device",
                "subject_id": device_id,
                "endpoint_id": endpoint_id,
                "observability": "direct",
                "promote": True,
            },
        },
    ]


def _manual_action(
    item: dict[str, Any],
    reason: str | None,
    groups: list[_JSON],
    inventory: dict[str, Any],
) -> _JSON:
    """One operator-confirmation suggestion with complete API request bodies."""
    entity_id = str(item.get("entity_id") or "")
    ct_id = str(item.get("ct_id") or "")
    confidence = _confidence_value(item.get("confidence"))
    options: dict[str, _JSON] = {}
    if ct_id:
        options[ct_id] = {
            "endpoint_id": ct_id,
            "basis": ["ranked"],
            "confidence": confidence,
            "typical_w": item.get("typical_w"),
            "steps": _manual_steps(entity_id, ct_id, inventory),
        }
    co_toggle_group: _JSON | None = None
    for group in groups:
        endpoint_id = str(group.get("ct_id") or "")
        if not endpoint_id:
            continue
        member = next(
            (
                row
                for row in group.get("members") or []
                if str(row.get("entity_id") or "") == entity_id
            ),
            None,
        )
        if member is None:
            continue
        source = str(group.get("source") or "")
        basis_key = "co_toggle_group" if source == "co_toggle" else "aggregate_fit"
        if source == "co_toggle":
            co_toggle_group = group
        option = options.get(endpoint_id)
        if option is None:
            option = {
                "endpoint_id": endpoint_id,
                "basis": [basis_key],
                "steps": _manual_steps(entity_id, endpoint_id, inventory),
            }
            options[endpoint_id] = option
        elif basis_key not in option["basis"]:
            option["basis"].append(basis_key)
        option.update(
            {
                "group_source": source,
                "group_total_w": group.get("total_w"),
                "estimated_w": member.get("estimated_w"),
                "individually_identifiable": group.get("individually_identifiable"),
                "r2": group.get("r2"),
                "r2_null_p95": group.get("r2_null_p95"),
                "r2_margin": group.get("r2_margin"),
                "residual_of_w": group.get("residual_of_w"),
                "group_members": [
                    str(row.get("entity_id") or "")
                    for row in group.get("members") or []
                ],
            }
        )
    blockers: list[str] = []
    if item.get("identifiable") is False:
        blockers.append("not_identifiable")
    if item.get("containment_open"):
        blockers.append("open_containment")
    if item.get("tied_with"):
        blockers.append("tied_with_other_rows")
    if co_toggle_group is not None:
        blockers.append("co_toggle_group")
        blockers.append("individual_wattage_not_identifiable")
    below_floor = confidence is None or (
        confidence < AUTO_PLACE_FLOOR
        or (reason is not None and "below the auto-place floor" in reason)
    )
    if below_floor:
        blockers.append("below_auto_place_floor")
    notes: list[str] = []
    if co_toggle_group is not None:
        total = co_toggle_group.get("total_w")
        total_text = f"{float(total):.1f} W" if isinstance(total, (int, float)) else "an unknown total"
        notes.append(
            f"Co-toggle group on {str(co_toggle_group.get('ct_id'))!r}: fixtures measured "
            f"together at {total_text}; individual shares are not claimed (absent is null, "
            "not zero)."
        )
    if item.get("containment_open") or item.get("contained_by"):
        notes.append(
            "Open containment: verify the actual wiring before confirming. A declared "
            "CONTAINS edge is only honest when one circuit is truly fed through the other, "
            "not when sibling circuits are switched together by one automation."
        )
    if below_floor:
        shown = (
            "Ranked match has no recorded confidence"
            if confidence is None
            else f"Ranked match {confidence:.2f}"
        )
        notes.append(
            f"{shown}, below the auto-place floor "
            f"{AUTO_PLACE_FLOOR:.2f}; map it only if you have verified the circuit by hand."
        )
    entry = inventory["entities"].get(entity_id) or {}
    ha_device_id = entry.get("device_id")
    controls = _single_control_entities(inventory, str(ha_device_id)) if ha_device_id else []
    if len(controls) > 1:
        blockers.append("multiple_control_entities")
        notes.append(
            "Its HA device publishes more than one control entity "
            f"({', '.join(controls)}); map the device only if you accept that it covers "
            "the listed fixture, not the other controls."
        )
    if reason:
        notes.append(f"Discovery: {reason}")
    return {
        "entity_id": entity_id,
        "action": "confirm_light_placement",
        "requires_confirmation": True,
        "device_id": auto_device_id(entity_id),
        "blockers": blockers,
        "endpoint_options": list(options.values()),
        "notes": notes,
    }


def _topology_review_entry(item: dict[str, Any]) -> _JSON | None:
    """Open containment or a tie that only a person can settle by declaring wiring."""
    entity_id = str(item.get("entity_id") or "")
    contained_by = [str(value) for value in item.get("contained_by") or []]
    contained_readers = [str(value) for value in item.get("contained_readers") or []]
    tied_with = [str(value) for value in item.get("tied_with") or []]
    containment_open = bool(item.get("containment_open"))
    # Containment only blocks placement when discovery marks it open or the
    # match non-identifiable; a grouped fixture can list contained readers and
    # still be refused for a different reason (the co-toggle group), which is
    # not a topology question.
    if not (
        containment_open
        or tied_with
        or item.get("identifiable") is False
    ):
        return None
    ct_id = str(item.get("ct_id") or "")
    candidate_edges: list[_JSON] = []
    if ct_id:
        for parent in contained_by:
            candidate_edges.append(
                {
                    "method": "POST",
                    "path": "/api/v1/topology/edges",
                    "requires_confirmation": True,
                    "body": {
                        "relation": "contains",
                        "source": parent,
                        "target": ct_id,
                        "declared_by": "user",
                    },
                }
            )
    if contained_by:
        warning = (
            "Only declare the CONTAINS edge if the child circuit is truly fed through the "
            "parent circuit. Independent circuits switched by one automation are not "
            "containment even when their steps correlate."
        )
    elif contained_readers:
        warning = (
            "This row lists contained readers but has no contained_by parent: declaring its "
            "children cannot anchor it (open containment is anchored only by a main role, a "
            "contained_by parent, or declared ancestry). Verify the smart-socket wiring or "
            "circuit role by hand."
        )
    elif tied_with:
        warning = (
            "Several rows moved identically (tie): declare the physical wiring or shared "
            "load/paired-leg relation by hand rather than guessing one row."
        )
    else:
        warning = (
            "The match is not identifiable from watts alone; verify the wiring by hand."
        )
    return {
        "entity_id": entity_id,
        "ct_id": item.get("ct_id"),
        "contained_by": contained_by,
        "contained_readers": contained_readers,
        "tied_with": tied_with,
        "containment_open": containment_open,
        "identifiable": item.get("identifiable"),
        "route": "POST /api/v1/topology/edges",
        "requires_confirmation": True,
        "candidate_edges": candidate_edges,
        "warning": warning,
    }


def plan_lights(
    conn: sqlite3.Connection,
    inventory: dict[str, Any],
    plan: Plan,
    discovery: dict[str, Any] | None,
    endpoints: dict[str, _JSON],
    *,
    max_lights: int | None = None,
) -> None:
    """Repair the best defensible light path(s); report every other light.

    Placements are deduped by entity id (accepted rows win; a higher-confidence
    duplicate replaces an earlier one, with endpoint id breaking ties) and
    ordered by descending confidence, then entity id, so the choice and the
    limit cut are deterministic.
    """
    if not discovery:
        plan.notes.append("no discovery report given: no light placement considered")
        return
    accepted = [item for item in (discovery.get("accepted") or []) if isinstance(item, dict)]
    ranked = [item for item in (discovery.get("ranked") or []) if isinstance(item, dict)]
    refused_reasons = _entry_reasons(discovery.get("refused"))
    unresolved_reasons = _entry_reasons(discovery.get("unresolved"))
    groups = _normalise_groups(discovery)
    plan.groups = groups
    ranked_lights = [
        item for item in ranked if str(item.get("entity_id") or "").startswith("light.")
    ]
    # Consider accepted placements plus any ranked placement the discovery tool
    # marked as placed; accepted rows win when an entity appears in both.
    placements: dict[str, dict[str, Any]] = {}

    def _conf(item: dict[str, Any]) -> float:
        value = _confidence_value(item.get("confidence"))
        return value if value is not None else -1.0

    accepted_ids: set[str] = set()

    def _consider(item: dict[str, Any]) -> None:
        entity_id = str(item.get("entity_id") or "")
        if not entity_id.startswith("light."):
            return
        current = placements.get(entity_id)
        if current is None:
            placements[entity_id] = item
            return
        candidate_conf = _conf(item)
        current_conf = _conf(current)
        higher_conf = candidate_conf > current_conf
        same_conf_earlier_endpoint = candidate_conf == current_conf and str(
            item.get("ct_id") or ""
        ) < str(current.get("ct_id") or "")
        if higher_conf or same_conf_earlier_endpoint:
            placements[entity_id] = item

    for item in accepted:
        entity_id = str(item.get("entity_id") or "")
        if entity_id.startswith("light."):
            accepted_ids.add(entity_id)
        _consider(item)
    for item in ranked_lights:
        entity_id = str(item.get("entity_id") or "")
        if item.get("placed") and entity_id not in accepted_ids:
            _consider(item)
    ordered = sorted(
        placements.values(),
        key=lambda item: (
            -_conf(item),
            str(item.get("entity_id") or ""),
        ),
    )
    for placement in ordered:
        plan_light(conn, inventory, plan, placement, endpoints, max_lights=max_lights)
    for item in ranked_lights:
        entity_id = str(item.get("entity_id") or "")
        if entity_id in plan.lights or entity_id in plan.ambiguous:
            continue
        specific = (
            item.get("reason")
            or refused_reasons.get(entity_id)
            or unresolved_reasons.get(entity_id)
        )
        if specific:
            plan.ambiguous[entity_id] = str(specific)[:300]
        elif item.get("placed"):
            shown = _confidence_value(item.get("confidence"))
            conf_text = f"{shown:.2f}" if shown is not None else "no confidence recorded"
            plan.ambiguous[entity_id] = (
                f"placement was not selected for repair "
                f"({conf_text} on {item.get('ct_id')!r})"
            )
        else:
            shown = _confidence_value(item.get("confidence"))
            conf_text = f"{shown:.2f}" if shown is not None else "no confidence recorded"
            plan.ambiguous[entity_id] = (
                f"best ranked placement {conf_text} on "
                f"{item.get('ct_id')!r} was not accepted by discovery; left unmapped"
            )
    for entity_id, reason in sorted(unresolved_reasons.items()):
        if (
            entity_id.startswith("light.")
            and entity_id not in plan.lights
            and entity_id not in plan.ambiguous
        ):
            plan.ambiguous[entity_id] = reason[:300]
    for entity_id, reason in sorted(refused_reasons.items()):
        if (
            entity_id.startswith("light.")
            and entity_id not in plan.lights
            and entity_id not in plan.ambiguous
        ):
            plan.ambiguous[entity_id] = reason[:300]
    # Every ranked candidate (light and non-light) is listed with its exact
    # discovery state; the ranked lights that were not repaired get a concrete
    # manual-confirmation action with full API request bodies.
    seen_ranked: set[str] = set()
    for item in ranked:
        entity_id = str(item.get("entity_id") or "")
        if not entity_id or entity_id in seen_ranked:
            continue
        seen_ranked.add(entity_id)
        reason = (
            item.get("reason")
            or refused_reasons.get(entity_id)
            or unresolved_reasons.get(entity_id)
            or plan.ambiguous.get(entity_id)
        )
        is_light = entity_id.startswith("light.")
        status = (
            "repaired"
            if entity_id in plan.lights
            else ("ambiguous" if is_light or not item.get("placed") else "placed")
        )
        plan.ranked_candidates.append(
            {
                "entity_id": entity_id,
                "is_light": is_light,
                "ct_id": item.get("ct_id"),
                "confidence": item.get("confidence"),
                "typical_w": item.get("typical_w"),
                "identifiable": item.get("identifiable"),
                "placed": item.get("placed"),
                "grouped_with": list(item.get("grouped_with") or []),
                "contained_by": list(item.get("contained_by") or []),
                "contained_readers": list(item.get("contained_readers") or []),
                "is_container": item.get("is_container"),
                "containment_open": item.get("containment_open"),
                "tied_with": list(item.get("tied_with") or []),
                "reason": reason,
                "status": status,
            }
        )
        if is_light and status != "repaired":
            plan.manual_actions.append(
                _manual_action(item, reason, groups, inventory)
            )
        review = _topology_review_entry(item)
        if review is not None:
            plan.topology_review.append(review)
    known = set(plan.lights) | set(plan.ambiguous)
    light_entities = sorted(
        entity for entity in inventory["entities"] if entity.startswith("light.")
    )
    plan.unassessed_lights = [entity for entity in light_entities if entity not in known]
    if plan.unassessed_lights:
        plan.notes.append(
            f"{len(plan.unassessed_lights)} of {len(light_entities)} light.* entities were not "
            "ranked or refused by discovery (no fixture-level evidence) and were left unmapped"
        )
    if groups:
        plan.notes.append(
            f"{len(groups)} discovery group(s) reported as advisory measured loads "
            "(never written as devices): "
            + ", ".join(
                f"{group.get('source')}:{group.get('ct_id')} total={group.get('total_w')}"
                for group in groups
            )
        )
    if plan.manual_actions:
        plan.notes.append(
            f"{len(plan.manual_actions)} ranked light candidate(s) are surfaced as "
            "manual_actions with complete API bodies; confirm the wiring by hand before "
            "POSTing them (this tool never auto-writes them)"
        )
    plan.notes.append(
        f"lights: {len(plan.lights)} repaired, {len(plan.ambiguous)} recorded ambiguous, "
        f"{len(plan.unassessed_lights)} unassessed of {len(light_entities)} in the HA inventory"
    )


def plan_topology(
    conn: sqlite3.Connection, plan: Plan, endpoints: dict[str, _JSON]
) -> None:
    """Declare a user CONTAINS edge only where the endpoint config proves it.

    A ``panel_main`` endpoint's ``panel_id`` names the panel its CT circuit
    children belong to.  That is the only parent relation the live config states
    without inference, so it is the only one this tool may declare.  An install
    with no ``panel_main`` endpoint (every endpoint here is a CT or a plug) has
    no declared parent, and inventing one would fabricate topology.
    """
    mains = [row for row in endpoints.values() if row.get("kind") == "panel_main"]
    if not mains:
        plan.notes.append(
            "no panel_main endpoint: no user topology edge is unambiguous, topology left as "
            "inferred (the supported live write route is POST /api/v1/topology/edges)"
        )
        return
    mains_by_panel: dict[str, list[_JSON]] = {}
    for main in mains:
        panel_id = main.get("panel_id")
        if not panel_id:
            plan.notes.append(
                f"panel_main {main.get('endpoint_id')}: no panel_id; not declaring containment"
            )
            continue
        mains_by_panel.setdefault(str(panel_id), []).append(main)
    in_force = _rows(
        conn,
        "SELECT source_endpoint_id, target_endpoint_id FROM topology_edges "
        "WHERE relation='contains' AND valid_until IS NULL "
        "AND lifecycle NOT IN ('rejected','retired')",
    )
    existing = {(row["source_endpoint_id"], row["target_endpoint_id"]) for row in in_force}
    for panel_id, panel_mains in sorted(mains_by_panel.items()):
        if len(panel_mains) > 1:
            plan.unresolved[f"panel:{panel_id}"] = (
                f"{len(panel_mains)} panel_main endpoints claim this panel; "
                "the parent is not unambiguous"
            )
            continue
        main_id = str(panel_mains[0]["endpoint_id"])
        for endpoint in sorted(endpoints.values(), key=lambda row: str(row["endpoint_id"])):
            if endpoint.get("kind") != "ct" or endpoint.get("scope") != "circuit":
                continue
            if endpoint.get("panel_id") != panel_id:
                continue
            target_id = str(endpoint["endpoint_id"])
            if target_id == main_id:
                continue
            pair = (main_id, target_id)
            if pair in existing:
                continue
            plan.topology_edges.append(
                {
                    "relation": "contains",
                    "source": pair[0],
                    "target": pair[1],
                    "declared_by": "user",
                }
            )


def build_plan(
    conn: sqlite3.Connection,
    inventory: dict[str, Any],
    discovery: dict[str, Any] | None,
    *,
    max_lights: int | None = None,
) -> Plan:
    plan = Plan()
    endpoints = {
        str(row["endpoint_id"]): row
        for row in _rows(conn, "SELECT * FROM measurement_endpoints ORDER BY endpoint_id")
    }
    if not endpoints:
        plan.notes.append("no measurement endpoints: nothing to repair")
        return plan
    plan_plug_scopes(conn, inventory, plan)
    plan_lights(conn, inventory, plan, discovery, endpoints, max_lights=max_lights)
    plan_topology(conn, plan, endpoints)
    return plan


# --------------------------------------------------------------------------- #
# Apply.
# --------------------------------------------------------------------------- #


def confirm_scopes(plan: Plan, *, api_url: str, api_token: str | None, timeout: float) -> list[_JSON]:
    """Confirm scopes through the public endpoint route; returns the responses.

    The plan is built from a database snapshot that may lag a running engine (or
    be read at a different moment).  Before POSTing, ask the live API which
    endpoints are already confirmed/enabled for the intended subject; an endpoint
    that is already confirmed is left alone, so repeated runs against a fresh
    snapshot are a true no-op instead of appending duplicate confirmation
    revisions.
    """
    results: list[_JSON] = []
    headers = {"X-API-Token": api_token} if api_token else {}
    listing = _http_json(
        f"{api_url.rstrip('/')}/api/v1/endpoints", headers=headers, timeout=timeout
    ) or {}
    live = {
        str(entry.get("endpoint_id")): entry
        for entry in (listing.get("endpoints") or [])
        if isinstance(entry, dict)
    }
    for item in plan.scopes:
        endpoint_id = str(item["endpoint_id"])
        subject_id = str(item["subject_id"])
        current = live.get(endpoint_id)
        if (
            current is not None
            and current.get("scope") == "single_subject"
            and current.get("scope_status") == "confirmed"
            and str(current.get("scope_subject_id") or "") == subject_id
            and bool(current.get("enabled"))
        ):
            results.append(
                {
                    "endpoint_id": endpoint_id,
                    "scope": current.get("scope"),
                    "scope_status": current.get("scope_status"),
                    "scope_subject_id": current.get("scope_subject_id"),
                    "enabled": current.get("enabled"),
                    "configuration_event_ids": [],
                    "skipped": "already confirmed/enabled on the live API",
                }
            )
            continue
        url = f"{api_url.rstrip('/')}/api/v1/endpoints/{endpoint_id}/scope"
        body = {"action": "confirm", "subject_id": subject_id}
        response = _http_json(url, payload=body, headers=headers, timeout=timeout)
        endpoint = (response or {}).get("endpoint") or {}
        events = (response or {}).get("configuration_events") or []
        results.append(
            {
                "endpoint_id": endpoint_id,
                "scope": endpoint.get("scope"),
                "scope_status": endpoint.get("scope_status"),
                "scope_subject_id": endpoint.get("scope_subject_id"),
                "enabled": endpoint.get("enabled"),
                "configuration_event_ids": [
                    event.get("event_id") for event in events if isinstance(event, dict)
                ],
            }
        )
    return results


def declare_topology_via_api(
    plan: Plan, *, api_url: str, api_token: str | None, timeout: float
) -> list[_JSON]:
    """Declare planned user topology edges through ``POST /api/v1/topology/edges``.

    The route is the supported live write path for a user edge: it validates
    via T1, records a DECLARED configuration event and promotes a version.
    """
    results: list[_JSON] = []
    headers = {"X-API-Token": api_token} if api_token else {}
    for item in plan.topology_edges:
        url = f"{api_url.rstrip('/')}/api/v1/topology/edges"
        body = {
            "relation": item["relation"],
            "source": item["source"],
            "target": item["target"],
            "declared_by": item.get("declared_by") or "user",
        }
        response = _http_json(url, payload=body, headers=headers, timeout=timeout) or {}
        results.append(
            {
                "relation": item["relation"],
                "source": item["source"],
                "target": item["target"],
                "edge_id": response.get("edge_id"),
                "event_id": response.get("event_id"),
                "version_id": response.get("version_id"),
            }
        )
    return results


def _insert_entity(conn: sqlite3.Connection, item: _JSON, at: str) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO ha_entities(entity_id, domain, ha_device_id, first_seen, last_seen) "
        "VALUES(?,?,?,?,?)",
        (item["entity_id"], item["domain"], item.get("ha_device_id"), at, at),
    )
    if item.get("ha_device_id"):
        conn.execute(
            "UPDATE ha_entities SET ha_device_id=? WHERE entity_id=? AND ha_device_id IS NULL",
            (item["ha_device_id"], item["entity_id"]),
        )


def _insert_device(conn: sqlite3.Connection, item: _JSON, at: str) -> None:
    conn.execute(
        "INSERT INTO physical_devices(device_id, name, device_type, load_shape, sign_class, "
        "ha_device_id, area_id, origin, created_at, retired_at, metadata_json) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(device_id) DO NOTHING",
        (
            item["device_id"],
            item["name"],
            None,
            None,
            "consumer",
            item.get("ha_device_id"),
            item.get("area_id"),
            item.get("origin") or "user",
            at,
            None,
            "{}",
        ),
    )


def _insert_link(conn: sqlite3.Connection, item: _JSON, at: str) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO ha_entity_links(entity_id, target_kind, target_id, role, "
        "valid_from, valid_until, declared_by) VALUES(?,?,?,?,?,?,?)",
        (
            item["entity_id"],
            item["target_kind"],
            item["target_id"],
            item["role"],
            at,
            None,
            item.get("declared_by") or "user",
        ),
    )


def _retire_link(conn: sqlite3.Connection, item: _JSON, at: str) -> None:
    conn.execute(
        "UPDATE ha_entity_links SET valid_until=? WHERE entity_id=? AND target_kind=? "
        "AND target_id=? AND valid_from=? AND valid_until IS NULL",
        (at, item["entity_id"], item["target_kind"], item["target_id"], item["valid_from"]),
    )


def _insert_mapping_edge(conn: sqlite3.Connection, item: _JSON, at: str) -> None:
    conn.execute(
        "INSERT INTO mapping_edges(mapping_edge_id, subject_kind, subject_id, endpoint_id, "
        "observability, lifecycle, declared_by, evidence_json, valid_from, valid_until) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        (
            item["mapping_edge_id"],
            item["subject_kind"],
            item["subject_id"],
            item["endpoint_id"],
            item["observability"],
            item["lifecycle"],
            item["declared_by"],
            evidence_json(),
            at,
            None,
        ),
    )


def _retire_mapping_edge(conn: sqlite3.Connection, item: _JSON, at: str) -> None:
    conn.execute(
        "UPDATE mapping_edges SET lifecycle='retired', valid_until=? "
        "WHERE mapping_edge_id=? AND valid_until IS NULL",
        (at, item["mapping_edge_id"]),
    )


def append_mapping_version(
    conn: sqlite3.Connection, edge_ids: list[str], *, change_event_id: str | None, at: str
) -> str:
    """Allocate ``map-<n>`` and activate it, exactly as ``VersionService`` does.

    The caller owns the surrounding transaction: the next number, the parent
    (the stored active version) and the INSERT happen under the writer lock,
    then activation supersedes the previous active row and sets the new one
    active.  Historical rows are never rewritten.
    """
    number = int(
        conn.execute("SELECT COALESCE(MAX(number), 0) + 1 FROM mapping_versions").fetchone()[0]
    )
    version_id = f"map-{number}"
    parent = conn.execute(
        "SELECT version_id FROM mapping_versions WHERE status='active' "
        "ORDER BY number DESC LIMIT 1"
    ).fetchone()
    parent_id = str(parent[0]) if parent is not None else None
    stored_ids = list(edge_ids)
    conn.execute(
        "INSERT INTO mapping_versions(version_id, number, parent_version_id, "
        "mapping_edge_ids_json, status, change_event_id, created_at, digest) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (
            version_id,
            number,
            parent_id,
            json.dumps(stored_ids, separators=(",", ":")),
            "candidate",
            change_event_id,
            at,
            digest(stored_ids),
        ),
    )
    conn.execute("UPDATE mapping_versions SET status='superseded' WHERE status='active'")
    if parent_id is not None and parent_id != version_id:
        conn.execute(
            "UPDATE mapping_versions SET parent_version_id=? "
            "WHERE version_id=? AND parent_version_id IS NULL",
            (parent_id, version_id),
        )
    conn.execute(
        "UPDATE mapping_versions SET status='active' WHERE version_id=?", (version_id,)
    )
    return version_id


def active_mapping_edge_ids(conn: sqlite3.Connection) -> list[str]:
    row = conn.execute(
        "SELECT mapping_edge_ids_json FROM mapping_versions WHERE status='active' "
        "ORDER BY number DESC LIMIT 1"
    ).fetchone()
    return list(json.loads(row[0])) if row is not None else []


def apply_plan(conn: sqlite3.Connection, plan: Plan) -> dict[str, Any]:
    """Write the plan in one transaction, validate it, then commit."""
    at = now_iso()
    before = table_counts(conn)
    version_id: str | None = None
    conn.execute("BEGIN IMMEDIATE")
    try:
        for item in plan.entity_backfills:
            _insert_entity(conn, item, at)
        for item in plan.devices:
            _insert_device(conn, item, at)
        for item in plan.device_backfills:
            conn.execute(
                "UPDATE physical_devices SET area_id=? WHERE device_id=? AND area_id IS NULL",
                (item["area_id"], item["device_id"]),
            )
        for item in plan.retired_links:
            _retire_link(conn, item, at)
        for item in plan.links:
            _insert_link(conn, item, at)
        for item in plan.retired_mapping_edges:
            _retire_mapping_edge(conn, item, at)
        for item in plan.mapping_edges:
            _insert_mapping_edge(conn, item, at)
        for item in plan.topology_edges:
            declare_topology_edge(conn, item, at)
        new_edges = [item["mapping_edge_id"] for item in plan.mapping_edges]
        if new_edges or plan.retired_mapping_edges:
            retired_ids = {
                item["mapping_edge_id"] for item in plan.retired_mapping_edges
            }
            kept = [
                edge_id
                for edge_id in active_mapping_edge_ids(conn)
                if edge_id not in retired_ids
            ]
            edge_ids = sorted(set([*kept, *new_edges]))
            version_id = append_mapping_version(conn, edge_ids, change_event_id=None, at=at)
        after = table_counts(conn)
        problems = validate(conn, before=before, after=after)
        if problems:
            raise RuntimeError("validation failed: " + "; ".join(problems))
        conn.execute("COMMIT")
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    return {"mapping_version_id": version_id, "applied_at": at}


def _validate_topology_proposal(
    conn: sqlite3.Connection,
    active_edge_ids: list[str],
    new_edge: _JSON,
    *,
    prior_edge_id: str | None,
) -> None:
    """Reject a declaration T1 would reject: unknown endpoints or a CONTAINS cycle."""
    endpoint_ids = {
        str(row[0]) for row in conn.execute("SELECT endpoint_id FROM measurement_endpoints")
    }
    for endpoint_id in (new_edge["source"], new_edge["target"]):
        if endpoint_id not in endpoint_ids:
            raise RuntimeError(f"topology edge names unknown endpoint {endpoint_id!r}")
    if new_edge["source"] == new_edge["target"]:
        raise RuntimeError("a topology edge cannot connect an endpoint to itself")
    if new_edge["relation"] != "contains":
        return
    rows = {
        str(row["edge_id"]): row
        for row in _rows(conn, "SELECT * FROM topology_edges")
    }
    contains: list[tuple[str, str]] = []
    for edge_id in active_edge_ids:
        if edge_id == prior_edge_id:
            continue
        row = rows.get(edge_id)
        if row is not None and row["relation"] == "contains":
            contains.append((str(row["source_endpoint_id"]), str(row["target_endpoint_id"])))
    contains.append((str(new_edge["source"]), str(new_edge["target"])))
    children: dict[str, list[str]] = {}
    for source, target in contains:
        children.setdefault(source, []).append(target)
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(node: str) -> bool:
        if node in visiting:
            return True
        if node in visited:
            return False
        visiting.add(node)
        for child in children.get(node, []):
            if visit(child):
                return True
        visiting.remove(node)
        visited.add(node)
        return False

    if any(visit(node) for node in list(children)):
        raise RuntimeError("topology declaration would create a CONTAINS cycle")


def declare_topology_edge(conn: sqlite3.Connection, item: _JSON, at: str) -> str:
    """Append one user CONTAINS edge and a topology version that carries it.

    Mirrors ``core.topology_api.declare_edge`` and ``VersionService``: close a
    still-valid row for the same logical edge with ``valid_until`` (never
    delete it), give the fresh declaration a fresh revision id, record the
    DECLARED configuration event, and append + activate a topology version
    whose edge set replaces the closed row with the new one.
    """
    relation = str(item["relation"])
    source = str(item["source"])
    target = str(item["target"])
    declared_by = str(item.get("declared_by") or "user")
    if relation not in VALID_TOPOLOGY_RELATIONS:
        raise ValueError(f"unknown topology relation {relation!r}")
    if declared_by not in VALID_TOPOLOGY_DECLARERS:
        raise ValueError(f"invalid topology declarer {declared_by!r}")
    if source == target:
        raise ValueError("a topology edge cannot connect an endpoint to itself")
    raw = f"{relation}|{source}|{target}"
    base_id = "te-" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]
    all_rows = _rows(conn, "SELECT * FROM topology_edges")
    prior = next(
        (
            row
            for row in all_rows
            if row["relation"] == relation
            and row["source_endpoint_id"] == source
            and row["target_endpoint_id"] == target
            and row.get("valid_until") is None
            and row.get("lifecycle") not in ("rejected", "retired")
        ),
        None,
    )
    active = conn.execute(
        "SELECT version_id, edge_ids_json FROM topology_versions_v3 WHERE status='active' "
        "ORDER BY number DESC LIMIT 1"
    ).fetchone()
    active_ids = list(json.loads(active["edge_ids_json"])) if active is not None else []
    prior_id = str(prior["edge_id"]) if prior is not None else None
    _validate_topology_proposal(
        conn,
        active_ids,
        {"relation": relation, "source": source, "target": target},
        prior_edge_id=prior_id,
    )
    if prior is not None:
        # Closing marks the existing row invalid from ``at``; it is retained.
        conn.execute(
            "UPDATE topology_edges SET valid_until=? WHERE edge_id=? AND valid_until IS NULL",
            (at, prior["edge_id"]),
        )
    family = [
        row
        for row in all_rows
        if row["edge_id"] == base_id or str(row["edge_id"]).startswith(base_id + "-r")
    ]
    edge_id = base_id if not family else f"{base_id}-r{len(family) + 1}"
    conn.execute(
        "INSERT INTO topology_edges(edge_id, relation, source_endpoint_id, target_endpoint_id, "
        "lifecycle, declared_by, beta, beta_basis, evidence_json, valid_from, valid_until, pinned) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            edge_id,
            relation,
            source,
            target,
            "structural",
            declared_by,
            1.0 if relation == "contains" else None,
            "unity" if relation == "contains" else None,
            evidence_json(),
            at,
            None,
            0,
        ),
    )
    event_id = f"evt-declare-{edge_id}"
    conn.execute(
        "INSERT OR IGNORE INTO configuration_events(event_id, kind, detection, status, "
        "affected_endpoint_ids_json, affected_edge_ids_json, affected_mapping_edge_ids_json, "
        "candidate_topology_version_id, candidate_mapping_version_id, evidence_refs_json, "
        "created_at, resolved_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            event_id,
            "circuit_reconfiguration",
            "declared",
            "confirmed",
            json.dumps([source, target], separators=(",", ":")),
            json.dumps([edge_id], separators=(",", ":")),
            "[]",
            None,
            None,
            "[]",
            at,
            None,
        ),
    )
    proposed_ids = [item_id for item_id in active_ids if item_id != prior_id]
    if edge_id not in proposed_ids:
        proposed_ids.append(edge_id)
    stored_ids = sorted(set(proposed_ids))
    number = int(
        conn.execute("SELECT COALESCE(MAX(number), 0) + 1 FROM topology_versions_v3").fetchone()[0]
    )
    version_id = f"topo-{number}"
    conn.execute(
        "INSERT INTO topology_versions_v3(version_id, number, parent_version_id, edge_ids_json, "
        "status, change_event_id, created_at, digest, metadata_json) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        (
            version_id,
            number,
            str(active["version_id"]) if active is not None else None,
            json.dumps(stored_ids, separators=(",", ":")),
            "candidate",
            event_id,
            at,
            digest(stored_ids),
            "{}",
        ),
    )
    conn.execute("UPDATE topology_versions_v3 SET status='superseded' WHERE status='active'")
    conn.execute(
        "UPDATE topology_versions_v3 SET status='active' WHERE version_id=?", (version_id,)
    )
    return version_id


# --------------------------------------------------------------------------- #
# Validation.
# --------------------------------------------------------------------------- #

_COUNTED_TABLES = (
    "measurement_endpoints",
    "endpoint_config_revisions",
    "physical_devices",
    "ha_entities",
    "ha_entity_links",
    "mapping_edges",
    "mapping_versions",
    "topology_edges",
    "topology_versions_v3",
    "configuration_events",
)


def table_counts(conn: sqlite3.Connection) -> dict[str, int]:
    counts: dict[str, int] = {}
    for table in _COUNTED_TABLES:
        try:
            counts[table] = int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
        except sqlite3.Error:
            counts[table] = 0
    return counts


def validate(
    conn: sqlite3.Connection,
    *,
    before: dict[str, int] | None = None,
    after: dict[str, int] | None = None,
) -> list[str]:
    """Structural checks the repaired database must satisfy.  Returns problems."""
    problems: list[str] = []

    # -- mapping versions ------------------------------------------------- #
    versions = _rows(conn, "SELECT * FROM mapping_versions ORDER BY number")
    active_versions = [row for row in versions if row["status"] == "active"]
    if len(active_versions) != 1:
        problems.append(f"expected exactly one active mapping version, found {len(active_versions)}")
    numbers = [int(row["number"]) for row in versions]
    if len(numbers) != len(set(numbers)):
        problems.append("mapping_versions has duplicate numbers")
    version_ids = {str(row["version_id"]) for row in versions}
    for row in versions:
        ids = json.loads(row["mapping_edge_ids_json"] or "[]")
        if digest(ids) != row["digest"]:
            problems.append(f"{row['version_id']}: digest does not match its edge ids")
        if not ids:
            continue
        placeholders = ",".join("?" for _ in ids)
        found = {
            str(item[0])
            for item in conn.execute(
                f"SELECT mapping_edge_id FROM mapping_edges WHERE mapping_edge_id IN ({placeholders})",
                tuple(ids),
            )
        }
        missing = sorted(set(ids) - found)
        if missing:
            problems.append(f"{row['version_id']}: unknown mapping edge ids {missing[:5]}")
    for row in versions:
        parent = row.get("parent_version_id")
        if parent is not None:
            if str(parent) not in version_ids:
                problems.append(f"{row['version_id']}: parent {parent!r} does not exist")
            elif str(parent) == str(row["version_id"]):
                problems.append(f"{row['version_id']}: parent points at itself")
    if len(versions) > 1:
        for row in versions[1:]:
            if not row["parent_version_id"]:
                problems.append(f"{row['version_id']}: non-root version has no parent")

    # -- mapping edges ----------------------------------------------------- #
    endpoint_ids = {
        str(item[0]) for item in conn.execute("SELECT endpoint_id FROM measurement_endpoints")
    }
    device_ids = {str(item[0]) for item in conn.execute("SELECT device_id FROM physical_devices")}
    for row in _rows(conn, "SELECT * FROM mapping_edges"):
        if row["endpoint_id"] not in endpoint_ids:
            problems.append(f"{row['mapping_edge_id']}: unknown endpoint {row['endpoint_id']!r}")
        if row["subject_kind"] not in VALID_MAPPING_SUBJECT_KINDS:
            problems.append(f"{row['mapping_edge_id']}: invalid subject_kind {row['subject_kind']!r}")
        if row["subject_kind"] == "device" and row["subject_id"] not in device_ids:
            problems.append(f"{row['mapping_edge_id']}: unknown device {row['subject_id']!r}")
        if row["observability"] not in VALID_OBSERVABILITIES:
            problems.append(f"{row['mapping_edge_id']}: invalid observability")
        if row["lifecycle"] not in VALID_MAPPING_LIFECYCLES:
            problems.append(f"{row['mapping_edge_id']}: invalid mapping lifecycle")
        if row["declared_by"] not in VALID_MAPPING_DECLARERS:
            problems.append(f"{row['mapping_edge_id']}: invalid declared_by {row['declared_by']!r}")
        if row["valid_until"] is not None and str(row["valid_until"]) <= str(row["valid_from"]):
            problems.append(f"{row['mapping_edge_id']}: valid_until is not after valid_from")
    for row in _rows(
        conn,
        "SELECT subject_kind, subject_id, COUNT(*) AS n FROM mapping_edges "
        "WHERE valid_until IS NULL AND lifecycle NOT IN ('rejected','retired') "
        "GROUP BY subject_kind, subject_id HAVING n > 1",
    ):
        problems.append(
            f"subject {row['subject_id']!r} has {row['n']} in-force mapping edges "
            "(a subject has one most specific reader)"
        )
    if len(active_versions) == 1:
        active_ids = set(json.loads(active_versions[0]["mapping_edge_ids_json"] or "[]"))
        in_force_edges = {
            str(row["mapping_edge_id"])
            for row in _rows(
                conn,
                "SELECT mapping_edge_id FROM mapping_edges "
                "WHERE valid_until IS NULL AND lifecycle NOT IN ('rejected','retired')",
            )
        }
        for edge_id in sorted(in_force_edges - active_ids):
            problems.append(f"in-force mapping edge {edge_id} is not in the active mapping version")

    # -- entity links ------------------------------------------------------ #
    for row in _rows(conn, "SELECT * FROM ha_entity_links"):
        # A retired historical row may carry a role that was valid when it was
        # written (e.g. the retired ``state`` role); only the in-force surface
        # must be contract-clean, and a retired row is evidence, never deleted.
        if row.get("valid_until") is None and row["role"] not in VALID_ROLES:
            problems.append(f"{row['entity_id']}: invalid link role {row['role']!r}")
        if row["target_kind"] not in VALID_LINK_TARGET_KINDS:
            problems.append(f"{row['entity_id']}: invalid link target_kind {row['target_kind']!r}")
        if row["declared_by"] not in VALID_LINK_DECLARERS:
            problems.append(f"{row['entity_id']}: invalid link declared_by {row['declared_by']!r}")
        if row["target_kind"] == "device" and row["target_id"] not in device_ids:
            problems.append(f"{row['entity_id']}: link to unknown device {row['target_id']!r}")
        if row["valid_until"] is not None and str(row["valid_until"]) <= str(row["valid_from"]):
            problems.append(f"{row['entity_id']}: link valid_until is not after valid_from")
    for row in _rows(
        conn,
        "SELECT entity_id, target_kind, target_id, role, COUNT(*) AS n FROM ha_entity_links "
        "WHERE valid_until IS NULL GROUP BY 1,2,3,4 HAVING n > 1",
    ):
        problems.append(f"{row['entity_id']}: duplicate in-force link ({row['role']})")
    for row in _rows(
        conn,
        "SELECT l.entity_id FROM ha_entity_links l LEFT JOIN ha_entities e USING(entity_id) "
        "WHERE e.entity_id IS NULL",
    ):
        problems.append(f"{row['entity_id']}: link without an ha_entities row")
    for row in _rows(conn, "SELECT * FROM ha_entities"):
        if row["domain"] != domain_of(str(row["entity_id"])):
            problems.append(f"{row['entity_id']}: ha_entities domain {row['domain']!r} disagrees")

    # -- topology edges and versions --------------------------------------- #
    topology_versions = _rows(conn, "SELECT * FROM topology_versions_v3 ORDER BY number")
    if topology_versions:
        active_topo = [row for row in topology_versions if row["status"] == "active"]
        if len(active_topo) != 1:
            problems.append(
                f"expected exactly one active topology version, found {len(active_topo)}"
            )
        topo_ids = {str(row["version_id"]) for row in topology_versions}
        edge_ids = {
            str(item[0]) for item in conn.execute("SELECT edge_id FROM topology_edges")
        }
        for row in topology_versions:
            ids = json.loads(row["edge_ids_json"] or "[]")
            if digest(ids) != row["digest"]:
                problems.append(f"{row['version_id']}: digest does not match its edge ids")
            missing = sorted(set(ids) - edge_ids)
            if missing:
                problems.append(f"{row['version_id']}: unknown topology edge ids {missing[:5]}")
            parent = row.get("parent_version_id")
            if parent is not None:
                if str(parent) not in topo_ids:
                    problems.append(f"{row['version_id']}: parent {parent!r} does not exist")
                elif str(parent) == str(row["version_id"]):
                    problems.append(f"{row['version_id']}: parent points at itself")
        for row in topology_versions[1:]:
            if not row["parent_version_id"]:
                problems.append(f"{row['version_id']}: non-root version has no parent")
    for row in _rows(conn, "SELECT * FROM topology_edges"):
        if row["declared_by"] not in VALID_TOPOLOGY_DECLARERS:
            problems.append(f"{row['edge_id']}: invalid topology declared_by")
        if row["lifecycle"] not in VALID_TOPOLOGY_LIFECYCLES:
            problems.append(f"{row['edge_id']}: invalid topology lifecycle {row['lifecycle']!r}")
        if row["relation"] not in VALID_TOPOLOGY_RELATIONS:
            problems.append(f"{row['edge_id']}: invalid topology relation")
        if row["source_endpoint_id"] not in endpoint_ids or row["target_endpoint_id"] not in endpoint_ids:
            problems.append(f"{row['edge_id']}: topology edge names an unknown endpoint")
        if row["source_endpoint_id"] == row["target_endpoint_id"]:
            problems.append(f"{row['edge_id']}: topology self edge")
        if (row["beta"] is None) != (row["beta_basis"] is None):
            problems.append(f"{row['edge_id']}: beta and beta_basis disagree")
    # T1 validates the structural hierarchy of the *active version's* edges;
    # older inferred rows can stay valid_until NULL in the table while no longer
    # belonging to any version, so restrict to the active version's edge ids.
    active_topo_ids: set[str] = set()
    if topology_versions:
        for row in topology_versions:
            if row["status"] == "active":
                active_topo_ids = set(json.loads(row["edge_ids_json"] or "[]"))
                break
    contains_children: dict[str, list[str]] = {}
    if active_topo_ids:
        active_placeholders = ",".join("?" for _ in active_topo_ids)
        for row in _rows(
            conn,
            f"SELECT source_endpoint_id, target_endpoint_id FROM topology_edges "
            f"WHERE edge_id IN ({active_placeholders}) AND relation='contains' "
            "AND lifecycle IN ('structural','provisional','confirmed')",
            tuple(sorted(active_topo_ids)),
        ):
            contains_children.setdefault(str(row["source_endpoint_id"]), []).append(
                str(row["target_endpoint_id"])
            )
    visiting: set[str] = set()
    visited: set[str] = set()

    def _has_cycle(node: str) -> bool:
        if node in visiting:
            return True
        if node in visited:
            return False
        visiting.add(node)
        for child in contains_children.get(node, []):
            if _has_cycle(child):
                return True
        visiting.remove(node)
        visited.add(node)
        return False

    if any(_has_cycle(node) for node in list(contains_children)):
        problems.append("in-force CONTAINS topology edges form a cycle")

    # -- physical devices -------------------------------------------------- #
    valid_device_origins = {"user", "ha_device", "unknown_profile_promotion", "migration"}
    for row in _rows(conn, "SELECT device_id, origin FROM physical_devices"):
        if row["origin"] not in valid_device_origins:
            problems.append(f"{row['device_id']}: invalid device origin {row['origin']!r}")

    # -- scopes ------------------------------------------------------------ #
    for row in _rows(
        conn,
        "SELECT endpoint_id, scope, scope_status, scope_subject_id FROM measurement_endpoints "
        "WHERE scope='single_subject' AND scope_status='confirmed'",
    ):
        subject = row["scope_subject_id"]
        if not subject:
            problems.append(f"{row['endpoint_id']}: confirmed scope without a subject")
        elif str(subject).startswith("pd_from_ha_") and str(subject) not in device_ids:
            problems.append(f"{row['endpoint_id']}: confirmed scope names unknown device")

    # -- append-only ------------------------------------------------------- #
    if before is not None and after is not None:
        for table, count in before.items():
            if after.get(table, 0) < count:
                problems.append(f"{table}: rows were removed ({count} -> {after.get(table)})")
    return problems


# --------------------------------------------------------------------------- #
# CLI.
# --------------------------------------------------------------------------- #


def _load_discovery(path: str | None) -> dict[str, Any] | None:
    if not path:
        return None
    raw = json.loads(Path(path).read_text())
    if isinstance(raw, dict) and "result" in raw:
        return raw["result"]
    return raw


def print_plan(plan: Plan, *, mode: str) -> None:
    print(
        f"plan ({mode}): {plan.writes} db write(s), {len(plan.scopes)} scope confirmation(s)"
    )
    for item in plan.scopes:
        print(f"  scope   confirm {item['endpoint_id']} -> {item['subject_id']}")
    for item in plan.devices:
        print(f"  device  create {item['device_id']} ({item['name']})")
    for item in plan.device_backfills:
        print(f"  device  backfill area_id={item['area_id']} for {item['device_id']}")
    for item in plan.entity_backfills:
        print(f"  entity  ensure {item['entity_id']}")
    for item in plan.retired_links:
        print(f"  link    retire role={item['role']} {item['entity_id']} -> {item['target_id']}")
    for item in plan.links:
        print(f"  link    add {item['role']} {item['entity_id']} -> {item['target_id']}")
    for item in plan.retired_mapping_edges:
        print(f"  mapping retire {item['mapping_edge_id']}")
    for item in plan.mapping_edges:
        print(
            f"  mapping add {item['mapping_edge_id']} "
            f"({item['observability']}/{item['lifecycle']}/{item['declared_by']})"
        )
    for item in plan.topology_edges:
        print(f"  topo    declare {item['relation']} {item['source']} -> {item['target']}")
    for item in plan.groups:
        members = ", ".join(
            str(member.get("entity_id")) for member in item.get("members") or []
        )
        print(
            f"  group   {item.get('source')} {item.get('ct_id')} total_w={item.get('total_w')} "
            f"individually_identifiable={item.get('individually_identifiable')} "
            f"r2={item.get('r2')} members=[{members}]"
        )
    for item in plan.ranked_candidates:
        if item.get("status") == "repaired":
            continue
        print(
            f"  ranked  {item['entity_id']} ({item.get('status')}) "
            f"{item.get('confidence')} on {item.get('ct_id')!r} "
            f"identifiable={item.get('identifiable')} "
            f"containment_open={item.get('containment_open')}"
        )
        if item.get("reason"):
            print(f"          reason: {item['reason']}")
    for item in plan.manual_actions:
        print(
            f"  manual  confirm {item['entity_id']} (device {item['device_id']}) "
            f"blockers={','.join(item.get('blockers') or []) or 'none'}"
        )
        for option in item.get("endpoint_options") or []:
            steps = " -> ".join(
                f"{step['method']} {step['path']}" for step in option.get("steps") or []
            )
            print(
                f"          option {option['endpoint_id']} basis={','.join(option.get('basis') or [])} "
                f"group_total_w={option.get('group_total_w')} steps=[{steps}]"
            )
    for item in plan.topology_review:
        print(
            f"  review  wiring {item['entity_id']} on {item.get('ct_id')!r}: "
            f"{item.get('warning')}"
        )
    for key, reason in sorted(plan.unresolved.items()):
        print(f"  unresolved {key}: {reason}")
    for key, reason in sorted(plan.ambiguous.items()):
        print(f"  ambiguous  {key}: {reason}")
    if plan.unassessed_lights:
        print(
            f"  unassessed {len(plan.unassessed_lights)} light.* entities "
            "(no fixture-level evidence; left unmapped)"
        )
    for note in plan.notes:
        print(f"  note    {note}")
    if plan.writes == 0 and not plan.scopes:
        print("nothing to change: the database already satisfies the repair")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Repair live WattMosaic attribution data (dry run by default).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--db", default=os.environ.get("WM_DB_PATH", DEFAULT_DB))
    parser.add_argument("--apply", action="store_true", help="write the plan (default: dry run)")
    parser.add_argument("--dry-run", action="store_true", help="explicitly do not write (default)")
    parser.add_argument(
        "--confirm-scopes",
        action="store_true",
        help="confirm smart-plug scopes through the running engine's public API "
        "(API-only phase; never writes the database)",
    )
    parser.add_argument(
        "--declare-topology",
        action="store_true",
        help="declare planned user topology edges through POST /api/v1/topology/edges "
        "(API-only phase; never writes the database)",
    )
    parser.add_argument("--api-url", default=os.environ.get("WM_API_URL", ""))
    parser.add_argument("--api-token", default=os.environ.get("WM_API_TOKEN", ""))
    parser.add_argument("--api-timeout", type=float, default=30.0)
    parser.add_argument("--ha-inventory", default="")
    parser.add_argument("--dump-ha-inventory", default="")
    parser.add_argument("--ha-url", default=os.environ.get("HA_URL", ""))
    parser.add_argument("--ha-token", default=os.environ.get("HA_TOKEN", ""))
    parser.add_argument("--discovery-report", default="")
    parser.add_argument(
        "--max-lights",
        type=int,
        default=None,
        help=(
            "maximum number of new light paths to repair (default: unlimited; "
            "0 plans no new lights, negative values are clamped to 0)"
        ),
    )
    parser.add_argument("--report", default="", help="write the plan/result as JSON here")
    args = parser.parse_args(argv)

    api_phase = args.confirm_scopes or args.declare_topology
    if args.dry_run and args.apply:
        parser.error("--dry-run and --apply are mutually exclusive")
    if api_phase and not args.api_url:
        parser.error("--confirm-scopes/--declare-topology need --api-url (or WM_API_URL)")
    if api_phase and args.apply:
        parser.error(
            "--confirm-scopes/--declare-topology are API-only phases and cannot be combined "
            "with --apply; run them against the running engine, then stop it and run --apply"
        )
    if api_phase and args.dry_run:
        parser.error("--confirm-scopes/--declare-topology perform live API calls; drop --dry-run")

    inventory = load_inventory(args)
    if not inventory["entities"]:
        print(
            "warning: no Home Assistant inventory; plugs and lights cannot be matched",
            file=sys.stderr,
        )
    discovery = _load_discovery(args.discovery_report)

    readonly = api_phase or not args.apply
    conn = connect(args.db, readonly=readonly)
    try:
        if args.max_lights is None:
            max_lights: int | None = None
        else:
            max_lights = max(0, args.max_lights)
        plan = build_plan(conn, inventory, discovery, max_lights=max_lights)
        if api_phase:
            mode = "api" if args.confirm_scopes and args.declare_topology else (
                "confirm-scopes" if args.confirm_scopes else "declare-topology"
            )
            print_plan(plan, mode=f"{mode} (API-only; no database writes)")
            confirmed: list[_JSON] = []
            declared: list[_JSON] = []
            if args.confirm_scopes:
                confirmed = confirm_scopes(
                    plan,
                    api_url=args.api_url,
                    api_token=args.api_token or None,
                    timeout=args.api_timeout,
                )
                for item in confirmed:
                    if item.get("skipped"):
                        print(
                            f"already confirmed {item['endpoint_id']}: "
                            f"scope={item['scope']} status={item['scope_status']} "
                            f"enabled={item['enabled']} ({item['skipped']})"
                        )
                    else:
                        print(
                            f"confirmed {item['endpoint_id']}: scope={item['scope']} "
                            f"status={item['scope_status']} enabled={item['enabled']}"
                        )
                if not confirmed:
                    print("no smart-plug scope needs confirmation (idempotent)")
            if args.declare_topology:
                declared = declare_topology_via_api(
                    plan,
                    api_url=args.api_url,
                    api_token=args.api_token or None,
                    timeout=args.api_timeout,
                )
                for item in declared:
                    print(
                        f"declared topology {item['relation']} {item['source']} -> "
                        f"{item['target']} (edge {item['edge_id']}, version {item['version_id']})"
                    )
                if not declared:
                    print("no user topology edge needs declaration (idempotent)")
            problems = validate(conn)
            result: dict[str, Any] = {
                "ok": not problems,
                "mode": mode,
                "applied": False,
                "confirmed": confirmed,
                "topology_declared": declared,
                "plan": plan.as_dict(),
                "validation": {"ok": not problems, "problems": problems},
                "note": (
                    "API-only phase: the database was opened read-only. Re-run with --apply "
                    "against the stopped engine to write devices, links and mapping edges."
                ),
            }
            for problem in problems:
                print(f"  validation: {problem}", file=sys.stderr)
            if args.report:
                Path(args.report).write_text(json.dumps(result, indent=1, sort_keys=True))
            return 0 if result["ok"] else 1
        mode = "apply" if args.apply else "dry-run"
        print_plan(plan, mode=mode)
        result = {"ok": True, "mode": mode, "applied": False, "plan": plan.as_dict()}
        if args.apply and plan.writes:
            try:
                outcome = apply_plan(conn, plan)
            except RuntimeError as exc:
                print(f"apply failed: {exc}", file=sys.stderr)
                result.update({"ok": False, "validation": {"ok": False, "problems": [str(exc)]}})
                if args.report:
                    Path(args.report).write_text(json.dumps(result, indent=1, sort_keys=True))
                return 1
            result.update({"applied": True, **outcome})
            print(f"applied: mapping version {outcome['mapping_version_id'] or 'unchanged'}")
        elif args.apply:
            print("applied: no changes (idempotent)")
        if plan.scopes and args.apply:
            result["pending_scope_confirmations"] = plan.scopes
            print(
                f"warning: {len(plan.scopes)} scope(s) still need --confirm-scopes via the live API",
                file=sys.stderr,
            )
        problems = validate(conn)
        result["validation"] = {"ok": not problems, "problems": problems}
        if problems:
            result["ok"] = False
            for problem in problems:
                print(f"  validation: {problem}", file=sys.stderr)
        if args.report:
            Path(args.report).write_text(json.dumps(result, indent=1, sort_keys=True))
        return 0 if result["ok"] else 1
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())

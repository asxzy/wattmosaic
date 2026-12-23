"""Validate real-time light-toggle ingestion and attribution against the live stack.

The operator (never the engine) toggles one mapped ``light.*`` entity through
the Home Assistant REST API, waits a bounded window, restores the light to its
original state and brightness, and reports what the engine actually observed.

The tool never toggles locks, covers, switches, fans or any non-light domain.
A light is only eligible when it is linked as a ``load_state`` entity of a
device that the active mapping version maps onto a lighting circuit CT, or
onto a smart plug whose single-subject scope is confirmed.  The mapping edge
itself must also be ``confirmed``: candidate/inferred/auto-placement edges are
reported as blockers, never treated as a validated attribution path.  That
guard keeps an unattributed or appliance light out of the test.

An explicit ``--entity-id`` still runs the toggle and restore for a light that
is not eligible, but the report records the eligibility blockers and warnings
and reports ``point_w: null`` / ``confidence: null`` with an explicit reason
instead of presenting ingestion as attribution.  A numeric event estimate is
reported with ``point_w`` (watts) and its named confidence vector when one is
present; a non-identifiable estimate stays null with its bounds/group reason
(HB §18).

Evidence is collected from both the public API (``/health``, ``/diagnostics``,
``/endpoints``, ``/matrix``, ``/snapshot``, ``/devices``, ``/groups``,
``/events``) and, when a database path is available, read-only SQLite queries
(``ha_events_v3``, ``event_groups``, ``event_group_members``,
``event_inference_records``).  A direct numeric attribution is not required:
an explicit ``None`` with bounds or a group is the expected HB §18 outcome when
identifiability is limited, and is reported as such rather than as a failure.
``ok`` / ``ingestion_ok`` only judge whether the toggle reached durable engine
evidence; the attribution block separately reports ``point_w``, ``confidence``,
``reason`` and ``validates_attribution`` so ingestion is never presented as
numeric attribution.

Example (tokens come from the environment, never the command line)::

    python tools/dev/validate_light_toggle.py \\
        --api-url http://127.0.0.1:8790 --db /data/wattmosaic.db \\
        --ha-url http://homeassistant.local:8123 \\
        --entity-id light.<mapped-light> --wait-seconds 25 \\
        --report /tmp/light-toggle-report.json
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

_JSON = dict[str, Any]

#: How far before the toggle a group may have opened and still be searched.
#: A group's ``opened_at`` is the instant of its *first* sub-event and never
#: moves when a later revision joins it, so a group opened a few minutes before
#: the toggle can hold the toggle as revision 2.  The report window is only
#: 15-30 s, so the search window is deliberately wider than the wait; it is a
#: read bound, not a claim that the engine was slow.
DEFAULT_GROUP_LOOKBACK_S = 1800.0

#: How long to keep reading after the light is restored, so a group that is only
#: persisted when it closes is still observed.  An *unlinked* HA event is
#: ring-held and written when its group first becomes evidence (DEC-17), and a
#: group closes ``quiet_s`` (60 s) after its last sub-event -- far outside the
#: 15-30 s toggle window.  The phase is a bounded re-read, never a second toggle,
#: and it is reported separately so a finding made after the window is never
#: presented as if it arrived inside it.
DEFAULT_SETTLE_SECONDS = 90.0
MAX_SETTLE_SECONDS = 180.0


def now_utc() -> datetime:
    return datetime.now(UTC)


def iso(value: datetime) -> str:
    return value.isoformat()


def _canonical_ts(value: Any) -> str:
    """Normalize HA/API/SQLite timestamp spellings (``Z`` vs ``+00:00``) for matching."""
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return text
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC).isoformat()


def _ts_after(value: Any, since: Any) -> bool:
    """Whether ``value`` is at or after ``since`` when both parse as timestamps."""
    left, right = _canonical_ts(value), _canonical_ts(since)
    if not left or not right:
        return False
    try:
        return datetime.fromisoformat(left) >= datetime.fromisoformat(right)
    except ValueError:
        return left >= right


def _ts_before(value: Any, since: Any) -> bool:
    """Whether ``value`` is strictly before ``since`` when both parse."""
    left, right = _canonical_ts(value), _canonical_ts(since)
    if not left or not right:
        return False
    try:
        return datetime.fromisoformat(left) < datetime.fromisoformat(right)
    except ValueError:
        return left < right


def _ts_equal(left: Any, right: Any) -> bool:
    a, b = _canonical_ts(left), _canonical_ts(right)
    return bool(a and b and a == b)


def _http_json(
    url: str,
    *,
    method: str = "GET",
    token: str | None = None,
    token_header: str = "Authorization",
    token_prefix: str = "Bearer ",
    payload: dict[str, Any] | None = None,
    timeout: float = 30.0,
) -> Any:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=data,
        method=method if data is None else "POST",
    )
    if token:
        request.add_header(token_header, f"{token_prefix}{token}")
    request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
            body = response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:400]
        raise RuntimeError(f"HTTP {exc.code} from {url.split('?')[0]}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"request failed for {url.split('?')[0]}: {exc.reason}") from exc
    return json.loads(body) if body else None


class EngineClient:
    def __init__(self, api_url: str, token: str, timeout: float = 20.0) -> None:
        base = api_url.strip().rstrip("/")
        if not base.startswith(("http://", "https://")):
            base = "http://" + base
        self.base = base
        self.token = token
        self.timeout = timeout

    def get(self, path: str) -> Any:
        return _http_json(
            f"{self.base}/api/v1{path}",
            token=self.token or None,
            token_header="X-API-Token",
            token_prefix="",
            timeout=self.timeout,
        )


class HaClient:
    def __init__(self, ha_url: str, token: str, timeout: float = 20.0) -> None:
        base = ha_url.strip().rstrip("/")
        if not base.startswith(("http://", "https://")):
            # A bare IPv6 literal needs brackets before parsing.
            if ":" in base and base.count(":") > 1 and not base.startswith("["):
                base = f"[{base}]"
            base = "http://" + base
        if base.endswith("/api"):
            base = base[: -len("/api")]
        # ``HA_HOST`` is a bare host name in the live env; the REST API listens
        # on 8123 (443 for https) unless an explicit port/scheme was given.
        parsed = urllib.parse.urlsplit(base)
        if parsed.port is None:
            host = parsed.hostname or ""
            if ":" in host and not host.startswith("["):
                host = f"[{host}]"
            port = 443 if parsed.scheme == "https" else 8123
            base = f"{parsed.scheme}://{host}:{port}{parsed.path}"
        self.base = base
        self.token = token
        self.timeout = timeout

    def get_state(self, entity_id: str) -> _JSON:
        return _http_json(
            f"{self.base}/api/states/{urllib.parse.quote(entity_id)}",
            token=self.token,
            timeout=self.timeout,
        )

    def call_service(self, domain: str, service: str, payload: dict[str, Any]) -> Any:
        return _http_json(
            f"{self.base}/api/services/{domain}/{service}",
            token=self.token,
            payload=payload,
            timeout=self.timeout,
        )


def _db_connect(path: str) -> sqlite3.Connection:
    quoted = urllib.parse.quote(str(Path(path).resolve()), safe="/")
    conn = sqlite3.connect(
        f"file:{quoted}?mode=ro", uri=True, timeout=15.0, isolation_level=None
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=10000")
    return conn


def _rows(conn: sqlite3.Connection, sql: str, params: tuple[Any, ...] = ()) -> list[_JSON]:
    return [dict(row) for row in conn.execute(sql, params).fetchall()]


def _active_mapping_edges(conn: sqlite3.Connection) -> list[_JSON]:
    """The active mapping version's in-force edges (all lifecycles included)."""
    active = conn.execute(
        "SELECT mapping_edge_ids_json FROM mapping_versions WHERE status='active' "
        "ORDER BY number DESC LIMIT 1"
    ).fetchone()
    if active is None:
        return []
    try:
        edge_ids = list(json.loads(active[0] or "[]"))
    except json.JSONDecodeError:
        return []
    if not edge_ids:
        return []
    placeholders = ",".join("?" for _ in edge_ids)
    return _rows(
        conn,
        f"SELECT * FROM mapping_edges WHERE mapping_edge_id IN ({placeholders}) "
        "AND valid_until IS NULL",
        tuple(edge_ids),
    )


def _lighting_marker(endpoint: _JSON) -> bool:
    label = (
        f"{endpoint.get('display_name') or ''} {endpoint.get('endpoint_id') or ''}"
    ).lower()
    return any(marker in label for marker in ("light", "lamp", "lighting"))


def _assess_mapping_edge(
    edge: _JSON,
    endpoint: _JSON,
    device_id: str,
) -> list[str]:
    """Blockers that keep one mapping edge from validating light attribution."""
    blockers: list[str] = []
    if str(edge.get("lifecycle") or "") != "confirmed":
        blockers.append("mapping_edge_not_confirmed")
    if not endpoint:
        blockers.append("no_measurement_endpoint")
        return blockers
    kind = str(endpoint.get("kind") or "")
    if kind == "ct":
        if not _lighting_marker(endpoint):
            blockers.append("reader_not_lighting")
    elif kind == "smart_plug":
        if str(endpoint.get("scope") or "") != "single_subject":
            blockers.append("smart_plug_scope_not_single_subject")
        if str(endpoint.get("scope_status") or "") != "confirmed":
            blockers.append("smart_plug_scope_not_confirmed")
        subject = endpoint.get("scope_subject_id")
        if subject is None or str(subject) != device_id:
            blockers.append("smart_plug_scope_subject_mismatch")
    else:
        blockers.append("reader_kind_not_eligible")
    return blockers


def assess_light_eligibility(
    conn: sqlite3.Connection, entity_id: str
) -> _JSON:
    """Assess whether a ``light.*`` entity has a confirmed attribution path.

    The active mapping version must contain an in-force ``confirmed`` edge
    from the light's ``load_state`` device to a lighting circuit CT or to a
    smart plug with a confirmed single-subject scope.  Non-confirmed edges and
    ineligible readers are returned as named blockers for the report.
    """
    result: _JSON = {
        "entity_id": entity_id,
        "eligible": False,
        "blockers": [],
        "device_id": None,
        "endpoint_id": None,
        "mapping_edge_id": None,
        "lifecycle": None,
        "declared_by": None,
        "observability": None,
        "reader_kind": None,
        "reader_scope": None,
        "reader_scope_status": None,
    }
    links = _rows(
        conn,
        "SELECT target_id FROM ha_entity_links WHERE entity_id=? AND target_kind='device' "
        "AND role='load_state' AND valid_until IS NULL ORDER BY target_id",
        (entity_id,),
    )
    if not links:
        result["blockers"] = ["no_load_state_link"]
        return result
    edges = _active_mapping_edges(conn)
    endpoints = {
        str(row["endpoint_id"]): row
        for row in _rows(conn, "SELECT * FROM measurement_endpoints")
    }
    options: list[_JSON] = []
    for link in links:
        device_id = str(link["target_id"])
        device_edges = [
            edge
            for edge in edges
            if edge.get("subject_kind") == "device"
            and str(edge.get("subject_id")) == device_id
        ]
        if not device_edges:
            options.append(
                {
                    **result,
                    "device_id": device_id,
                    "blockers": ["no_mapping_edge"],
                }
            )
            continue
        for edge in device_edges:
            endpoint = endpoints.get(str(edge.get("endpoint_id") or "")) or {}
            blockers = _assess_mapping_edge(edge, endpoint, device_id)
            options.append(
                {
                    "entity_id": entity_id,
                    "eligible": not blockers,
                    "blockers": blockers,
                    "device_id": device_id,
                    "endpoint_id": str(edge.get("endpoint_id") or "") or None,
                    "mapping_edge_id": str(edge.get("mapping_edge_id") or "") or None,
                    "lifecycle": edge.get("lifecycle"),
                    "declared_by": edge.get("declared_by"),
                    "observability": edge.get("observability"),
                    "reader_kind": endpoint.get("kind"),
                    "reader_scope": endpoint.get("scope"),
                    "reader_scope_status": endpoint.get("scope_status"),
                }
            )
    if not options:
        result["blockers"] = ["no_mapping_edge"]
        return result
    # Eligible edges win; otherwise the most specific deterministic blocker
    # record (fewest blockers, then endpoint/edge id) is reported.
    options.sort(
        key=lambda item: (
            len(item.get("blockers") or []),
            str(item.get("endpoint_id") or ""),
            str(item.get("mapping_edge_id") or ""),
            str(item.get("device_id") or ""),
        )
    )
    return options[0]


def discover_safe_lights(conn: sqlite3.Connection) -> list[_JSON]:
    """Eligible load-state-linked lights with a confirmed lighting path."""
    links = _rows(
        conn,
        "SELECT DISTINCT entity_id FROM ha_entity_links "
        "WHERE target_kind='device' AND role='load_state' AND valid_until IS NULL "
        "AND entity_id LIKE 'light.%' ORDER BY entity_id",
    )
    found: list[_JSON] = []
    for link in links:
        assessment = assess_light_eligibility(conn, str(link["entity_id"]))
        if assessment.get("eligible") is True:
            found.append(assessment)
    return sorted(found, key=lambda item: str(item["entity_id"]))


def assert_safe_light(entity_id: str) -> None:
    """Only a plain ``light.*`` entity may ever be toggled by this tool."""
    if not entity_id.startswith("light.") or len(entity_id) <= len("light."):
        raise RuntimeError(
            f"refusing to toggle {entity_id!r}: only light.* entities are safe for this validation"
        )


def _summarize_health(payload: Any) -> _JSON:
    if not isinstance(payload, dict):
        return {}
    details = payload.get("details") if isinstance(payload.get("details"), dict) else {}
    topology = details.get("topology") if isinstance(details.get("topology"), dict) else {}
    return {
        "status": payload.get("status"),
        "engine_version": payload.get("engine_version"),
        "contract_version": payload.get("contract_version"),
        "database": payload.get("database"),
        "ha_connected": payload.get("ha_connected"),
        "learning_active": payload.get("learning_active"),
        "topology_version": topology.get("version"),
        "topology_state": topology.get("state"),
    }


def _summarize_diagnostics(payload: Any) -> _JSON:
    if not isinstance(payload, dict):
        return {}
    quality = payload.get("inference_quality")
    report = quality.get("report") if isinstance(quality, dict) else None
    channels = (report or {}).get("channels") if isinstance(report, dict) else {}
    return {
        "ok": payload.get("ok"),
        "generated_at": payload.get("generated_at"),
        "health": _summarize_health(payload.get("engine_health") or {}),
        "home_assistant": {
            key: (payload.get("home_assistant") or {}).get(key)
            for key in ("connected", "state", "last_event_at", "last_error")
        },
        "inference_quality_available": bool(quality.get("available")) if isinstance(quality, dict) else None,
        "channel_count": len(channels) if isinstance(channels, dict) else 0,
        "error_count": len((payload.get("errors") or {}).get("recent_system_events") or [])
        if isinstance(payload.get("errors"), dict)
        else None,
    }


def _target_endpoint_view(endpoints_payload: Any, reader_id: str | None) -> _JSON:
    endpoints = endpoints_payload.get("endpoints") if isinstance(endpoints_payload, dict) else []
    for endpoint in endpoints or []:
        if isinstance(endpoint, dict) and endpoint.get("endpoint_id") == reader_id:
            return {
                "endpoint_id": endpoint.get("endpoint_id"),
                "kind": endpoint.get("kind"),
                "display_name": endpoint.get("display_name"),
                "scope": endpoint.get("scope"),
                "scope_status": endpoint.get("scope_status"),
                "enabled": endpoint.get("enabled"),
                "panel_id": endpoint.get("panel_id"),
            }
    return {"endpoint_id": reader_id, "found": False}


def _matrix_view(matrix_payload: Any, endpoint_id: str | None) -> _JSON:
    if not isinstance(matrix_payload, dict):
        return {}
    cells = []
    for cell in matrix_payload.get("cells") or []:
        if not isinstance(cell, dict):
            continue
        if endpoint_id and cell.get("reader_id") == endpoint_id:
            cells.append(
                {
                    "row_kind": cell.get("row_kind"),
                    "row_id": cell.get("row_id"),
                    "reader_id": cell.get("reader_id"),
                    "mapping": cell.get("mapping"),
                    "power": cell.get("power"),
                }
            )
    return {
        "mapping_version_id": matrix_payload.get("mapping_version_id"),
        "topology_version_id": (matrix_payload.get("versions") or {}).get("topology_version_id"),
        "column_count": len(matrix_payload.get("columns") or []),
        "row_count": len(matrix_payload.get("rows") or []),
        "cell_count": len(matrix_payload.get("cells") or []),
        "target_cells": cells,
    }


def _snapshot_target(snapshot_payload: Any, device_id: str) -> _JSON:
    if not isinstance(snapshot_payload, dict):
        return {}
    estimates = snapshot_payload.get("device_estimates") or []
    target = [
        estimate
        for estimate in estimates
        if isinstance(estimate, dict) and estimate.get("subject_id") == device_id
    ]
    return {
        "observed_at": snapshot_payload.get("observed_at"),
        "versions": snapshot_payload.get("versions"),
        "device_estimate_count": len(estimates),
        "group_estimate_count": len(snapshot_payload.get("group_estimates") or []),
        "target_device_estimates": target,
    }


def _db_baseline(conn: sqlite3.Connection) -> _JSON:
    def scalar(sql: str, params: tuple[Any, ...] = ()) -> Any:
        row = conn.execute(sql, params).fetchone()
        return row[0] if row is not None else None

    return {
        "ha_events_v3": scalar("SELECT COUNT(*) FROM ha_events_v3"),
        "event_groups": scalar("SELECT COUNT(*) FROM event_groups"),
        "event_group_members": scalar("SELECT COUNT(*) FROM event_group_members"),
        "event_inference_records": scalar("SELECT COUNT(*) FROM event_inference_records"),
        "latest_group_opened_at": scalar("SELECT MAX(opened_at) FROM event_groups"),
    }


def _db_ha_events(
    conn: sqlite3.Connection,
    entity_id: str,
    since_iso: str,
    *,
    observed_times: list[str] | None = None,
) -> list[_JSON]:
    """The entity's HA events around this toggle.

    An HA event is matched by when the engine *received* it as well as its
    observed timestamp: a reconnect can deliver an event whose HA
    ``last_updated`` predates the toggle, and an event received during the
    window is still this toggle's evidence.  The explicit observed timestamps
    the operator saw on HA are matched too.
    """
    rows = _rows(
        conn,
        "SELECT event_id, entity_id, observed_at, received_at, from_state, to_state, "
        "linked FROM ha_events_v3 WHERE entity_id=? "
        "ORDER BY COALESCE(received_at, observed_at)",
        (entity_id,),
    )
    wanted_observed = {item for item in observed_times or [] if item}
    return [
        row
        for row in rows
        if _ts_after(row.get("observed_at"), since_iso)
        or _ts_after(row.get("received_at"), since_iso)
        or any(_ts_equal(row.get("observed_at"), value) for value in wanted_observed)
    ]


def _db_event_evidence(
    conn: sqlite3.Connection,
    entity_id: str,
    event_ids: list[str],
    since_iso: str,
    *,
    observed_times: list[str] | None = None,
    entity_event_times: list[str] | None = None,
    lookback_s: float = DEFAULT_GROUP_LOOKBACK_S,
) -> _JSON:
    """Find groups referencing any of the entity's events, plus their inference records.

    A group is matched by any of: one of its sub-event refs is one of the
    entity's events, one of its sub-event observed timestamps equals the HA
    event's timestamp the operator saw, or one of its sub-event refs is an
    ``ha_events_v3`` row of this entity (so an event-window or status change
    after the group opened still counts).  Groups opened before the toggle are
    included when they cite a matching member: a group that was already open
    and then grew with this toggle is still this toggle's group.

    Linked HA events can reach ``event_groups`` without a persisted
    ``ha_events_v3`` row when an HA-only group never reaches inference (no
    reader delta), so the group's sub-event references and observed timestamps
    are checked as well as the event ids.

    The search must not be bounded by ``opened_at >= since_iso`` alone.  A
    group's ``opened_at`` is the instant of its **first** sub-event and never
    moves, while the toggle joins it as a *later* revision: on the reference
    install the toggle landed in a group that had opened 9 s earlier and only
    closed 105 s later, so the report's 25 s window found nothing and the run
    read as a false negative.  Rows are therefore scanned from
    ``since_iso - lookback_s`` (or while still open), and a match is only
    reported when a sub-event reference or observed time actually matches.
    """
    floor_iso = (
        datetime.fromisoformat(since_iso) - timedelta(seconds=max(0.0, lookback_s))
    ).isoformat()
    groups: list[_JSON] = []
    rows = _rows(
        conn,
        "SELECT group_id, revision, status, opened_at, closed_at, sub_events_json, "
        "reader_deltas_json, grouping_reasons_json, versions_json FROM event_groups "
        "WHERE opened_at >= ? OR closed_at IS NULL OR closed_at >= ? "
        "ORDER BY opened_at DESC, revision DESC",
        (floor_iso, since_iso),
    )
    wanted = set(event_ids)
    wanted_times = {
        canonical
        for value in (observed_times or [])
        if (canonical := _canonical_ts(value))
    }
    # Every persisted event of this entity near the window is a valid ref match;
    # this catches a group built from an event whose row arrived after the
    # group's own opened_at timestamp.
    entity_rows = _rows(
        conn,
        "SELECT event_id, observed_at, received_at FROM ha_events_v3 WHERE entity_id=?",
        (entity_id,),
    )
    near_times = [
        str(value) for value in (entity_event_times or observed_times or []) if value
    ]
    for row in entity_rows:
        if (
            _ts_after(row.get("observed_at"), since_iso)
            or _ts_after(row.get("received_at"), since_iso)
            or any(_ts_equal(row.get("observed_at"), value) for value in near_times)
        ):
            wanted.add(str(row["event_id"]))
    seen_group_ids: set[str] = set()
    for row in rows:
        group_id = str(row["group_id"])
        if group_id in seen_group_ids:
            continue
        try:
            subs = json.loads(row["sub_events_json"] or "[]")
        except json.JSONDecodeError:
            continue
        refs = {
            str((sub.get("ref") or {}).get("id"))
            for sub in subs
            if isinstance(sub, dict) and isinstance(sub.get("ref"), dict)
        }
        times = {
            str(sub.get("observed_at"))
            for sub in subs
            if isinstance(sub, dict) and sub.get("observed_at")
        }
        canonical_times = {_canonical_ts(value) for value in times if value}
        time_matches = [
            value for value in sorted(times) if _canonical_ts(value) in wanted_times
        ]
        ref_matches = sorted(refs & wanted)
        if ref_matches or (canonical_times & wanted_times):
            seen_group_ids.add(group_id)
            row.pop("sub_events_json", None)
            row["matching_sub_event_refs"] = ref_matches
            row["matching_sub_event_times"] = time_matches
            row["sub_event_count"] = len(subs)
            # A group that opened before the toggle is not a failure of the
            # engine: its first sub-event predates the change under test and
            # the toggle joined it later.  Say so instead of implying the
            # window was empty.
            row["opened_before_toggle"] = _ts_before(row.get("opened_at"), since_iso)
            row["matched_by"] = sorted(
                {
                    label
                    for label, matched in (
                        ("ref", ref_matches),
                        ("observed_at", time_matches),
                    )
                    if matched
                }
            )
            groups.append(row)
    group_ids = sorted({str(group["group_id"]) for group in groups})
    records: list[_JSON] = []
    members: list[_JSON] = []
    for group_id in group_ids:
        for record in _rows(
            conn,
            "SELECT record_id, event_group_id, interpretation_revision, reason, result_json, "
            "created_at FROM event_inference_records WHERE event_group_id=? "
            "ORDER BY interpretation_revision",
            (group_id,),
        ):
            try:
                result = json.loads(record.pop("result_json") or "{}")
            except json.JSONDecodeError:
                result = {}
            record["status"] = result.get("status")
            record["versions"] = result.get("versions")
            record["device_estimates"] = result.get("device_estimates") or []
            record["group_estimates"] = result.get("group_estimates") or []
            record["unknown_estimate_count"] = len(result.get("unknown_estimates") or [])
            record["candidate_count"] = len(result.get("candidates") or [])
            records.append(record)
        members.extend(
            _rows(
                conn,
                "SELECT group_id, revision, subject_kind, subject_id, delta_w, sigma_w, reader_id "
                "FROM event_group_members WHERE group_id=? ORDER BY revision DESC, subject_kind, subject_id",
                (group_id,),
            )
        )
    # A group can reference a sub-event by HA event id; also surface records whose
    # result mentions the target entity's mapped reader, freshly created.
    return {"groups": groups, "members": members, "records": records}


def collect_evidence(
    conn: sqlite3.Connection,
    entity_id: str,
    since_iso: str,
    observed_times: list[str] | None = None,
) -> tuple[list[_JSON], _JSON]:
    """The entity's persisted HA events plus the groups/records that cite them."""
    events = _db_ha_events(conn, entity_id, since_iso, observed_times=observed_times)
    ids = [str(item["event_id"]) for item in events]
    evidence = _db_event_evidence(
        conn,
        entity_id,
        ids,
        since_iso,
        observed_times=observed_times,
        entity_event_times=[str(item["observed_at"]) for item in events],
    )
    return events, evidence


_INGESTION_WARNING_PREFIXES = (
    "HA light state did not change within the bounded wait",
    "no HA event change was observed in ha_events_v3 or event_groups",
    "HA change reached event_groups as a sub-event, but no ha_events_v3",
    "HA event row was persisted, but no event_group",
    "HA event reached event_groups, but no event_inference_record",
)


def _is_ingestion_warning(text: str) -> bool:
    return text.startswith(_INGESTION_WARNING_PREFIXES)


def _numeric_attribution(attribution: _JSON) -> bool:
    return bool(
        attribution.get("outcome") == "numeric_estimate"
        and attribution.get("point_w") is not None
        and attribution.get("validates_attribution") is not False
    )


def _set_ingestion_verdict(
    report: _JSON, evidence_events: list[_JSON], evidence: _JSON
) -> None:
    """Record whether the toggle produced durable engine evidence.

    ``ok`` means the toggle changed HA *and* the engine persisted the event,
    a group referencing it, and an interpretation record for that group.  Each
    missing step is a distinct warning so the report says which stage failed.
    The verdict is recomputed from the evidence currently in ``report`` so the
    post-restore re-check uses the same rules.
    """
    observed = report.get("observed") or {}
    ha_changed = bool((report.get("toggle") or {}).get("ha_changed"))
    groups = evidence.get("groups") or []
    records = evidence.get("records") or []
    warnings: list[str] = []
    if not ha_changed:
        warnings.append("HA light state did not change within the bounded wait")
    if not evidence_events and not groups:
        warnings.append(
            "no HA event change was observed in ha_events_v3 or event_groups "
            "within the window"
        )
    elif not evidence_events:
        warnings.append(
            "HA change reached event_groups as a sub-event, but no ha_events_v3 "
            "row was persisted within the window"
        )
    elif not groups:
        warnings.append(
            "HA event row was persisted, but no event_group referenced it within "
            "the window"
        )
    elif not records:
        warnings.append(
            "HA event reached event_groups, but no event_inference_record was "
            "created within the window"
        )
    # Keep warnings that came from selection (an ineligible explicit light)
    # while replacing only the ingestion warnings this function owns.  The
    # post-restore re-check must not erase a selection blocker and must clear a
    # stale ingestion warning once the final evidence is complete.
    existing = report.get("warnings")
    if existing is None and report.get("warning"):
        existing = [report["warning"]]
    preserved = [
        text
        for text in (existing or [])
        if isinstance(text, str) and not _is_ingestion_warning(text)
    ]
    combined: list[str] = []
    for text in [*preserved, *warnings]:
        if text not in combined:
            combined.append(text)
    if combined:
        report["warnings"] = combined
        report["warning"] = "; ".join(combined)
    else:
        report.pop("warnings", None)
        report.pop("warning", None)
    # A toggle that changed HA but produced no engine evidence did not
    # validate ingestion: ok requires both the change and durable evidence.
    ingestion_ok = bool(ha_changed and evidence_events and groups and records)
    report["ok"] = ingestion_ok
    report["ingestion_ok"] = ingestion_ok
    report["ingested_ok"] = {
        "ha_event_row": bool(evidence_events),
        "event_group": bool(groups),
        "event_inference_record": bool(records),
    }
    if observed:
        observed["ingested"] = {
            "ha_event": bool(evidence_events),
            "event_group": bool(groups),
            "event_inference_record": bool(records),
            "ha_change_observed": bool(evidence_events or groups),
            "target_in_snapshot": bool(
                (observed.get("snapshot") or {}).get("target_device_estimates")
            ),
            "numeric_attribution": _numeric_attribution(
                observed.get("attribution") or {}
            ),
        }
def _evidence_verdict(
    *,
    ha_changed: bool,
    evidence_events: list[_JSON],
    groups: list[_JSON],
    records: list[_JSON],
    settle_seconds: float = 0.0,
    settle_events: list[_JSON] | None = None,
    settle_groups: list[_JSON] | None = None,
    settle_records: list[_JSON] | None = None,
) -> _JSON:
    """What the run actually observed, in words that do not overclaim.

    The report used to answer one question -- "was anything in the 25 s window?" --
    and phrase a miss as "no HA event change was observed".  On the reference
    install the toggle *was* ingested: it joined a group that had opened 9 s
    earlier and both the unlinked event and the group's revision were written
    when that group closed, 105 s after the toggle.  The window was honest and the
    sentence was not.

    So the verdict separates three facts that were being collapsed:

    * **in_window** -- evidence read while the toggle window was open;
    * **deferred** -- evidence that only appeared in the bounded settle re-read,
      which is the expected shape for an unlinked event (DEC-17 defers it to the
      group that becomes evidence) and never a fault;
    * **group_opened_before_toggle** -- the toggle joined an event that had
      already begun, so its ``opened_at`` legitimately predates the window and a
      query bounded by ``opened_at`` would have missed it.
    """
    settle_events = settle_events or []
    settle_groups = settle_groups or []
    settle_records = settle_records or []
    deferred = bool(
        (not evidence_events and settle_events)
        or (not groups and settle_groups)
        or (not records and settle_records)
    )
    events = evidence_events or settle_events
    all_groups = groups or settle_groups
    all_records = records or settle_records
    joined_earlier = [
        str(group.get("group_id"))
        for group in all_groups
        if group.get("opened_before_toggle")
    ]
    warnings: list[str] = []
    notes: list[str] = []
    if not ha_changed:
        warnings.append("HA light state did not change within the bounded wait")
    if not events and not all_groups:
        warnings.append(
            "no HA event change was observed in ha_events_v3 or event_groups within the "
            f"toggle window or the {settle_seconds:.0f} s settle re-read"
        )
    elif not events and all_groups:
        warnings.append(
            "HA change reached event_groups as a sub-event, but no ha_events_v3 row was "
            "persisted; an unlinked event is written when its group becomes evidence "
            "(DEC-17), so a run that ended before the group closed cannot see the row"
        )
    if deferred:
        notes.append(
            "evidence appeared only after the toggle window closed: an unlinked HA event "
            "is deferred to its group and persisted when that group becomes evidence, so "
            "a short window reads as a miss without the engine having dropped anything"
        )
    if joined_earlier:
        notes.append(
            "the toggle joined a group that had already opened ("
            + ", ".join(sorted(joined_earlier))
            + "); a group's opened_at is its first sub-event and never moves, so a "
            "query bounded by opened_at alone misses a later revision of it"
        )
    if not all_records and all_groups:
        notes.append(
            "the group exists without an inference record: an HA-only group closes "
            "UNRESOLVED and is never inferred, which is the expected HB §18 shape when "
            "no reader delta was attached to the change"
        )
    return {
        "in_window": {
            "ha_event": bool(evidence_events),
            "event_group": bool(groups),
            "inference_record": bool(records),
        },
        "deferred_to_settle": deferred,
        "group_opened_before_toggle": sorted(joined_earlier),
        "observed_after_settle": bool(all_groups or events or all_records),
        "warnings": warnings,
        "notes": notes,
    }


def _confidence_record(raw: Any) -> Any:
    """Return the named confidence components as JSON, without inventing a scalar."""
    if raw is None:
        return None
    if hasattr(raw, "model_dump"):
        raw = raw.model_dump()
    if isinstance(raw, dict):
        return dict(raw)
    return None


def _attribution_estimate(
    estimates: list[_JSON], *, source: str, snapshot: bool = False
) -> tuple[_JSON, Any, Any, str | None, str | None]:
    """Choose a comparable estimate row and whether it carries a numeric point."""
    candidates = estimates if snapshot else [
        item.get("estimate") for item in estimates if isinstance(item.get("estimate"), dict)
    ]
    numeric = [
        estimate
        for estimate in candidates
        if isinstance(estimate, dict) and estimate.get("point_w") is not None
    ]
    if numeric:
        estimate = numeric[0]
        return (
            {"estimate": estimate, "source": source},
            estimate["point_w"],
            _confidence_record(estimate.get("confidence")),
            None,
            source,
        )
    bounded = [
        estimate
        for estimate in candidates
        if isinstance(estimate, dict)
        and estimate.get("point_w") is None
        and (estimate.get("bounds") or estimate.get("group_id"))
    ]
    if bounded:
        return (
            {"estimate": bounded[0], "source": source},
            None,
            None,
            "point_w is null; the estimate has justified bounds or a group_id (HB §18)",
            source,
        )
    if candidates:
        return (
            {"estimate": candidates[0], "source": source},
            None,
            None,
            "point_w is null and no bounds or group_id were recorded",
            source,
        )
    return {}, None, None, None, None


def _target_attribution(
    records: list[_JSON], snapshot: _JSON, device_id: str, groups: list[_JSON] | None = None
) -> _JSON:
    """Classify the honest attribution outcome for the target device.

    A numeric estimate reports its ``point_w`` and named confidence components;
    a non-identifiable estimate keeps ``point_w``/``confidence`` null with the
    bounds/group reason (HB §18).  Missing evidence is an explicit null plus a
    reason, never a silently omitted outcome.
    """
    groups = groups or []
    event_estimates: list[_JSON] = []
    for record in records:
        for estimate in record.get("device_estimates") or []:
            if isinstance(estimate, dict) and estimate.get("subject_id") == device_id:
                event_estimates.append(
                    {
                        "record_id": record.get("record_id"),
                        "group_id": record.get("event_group_id"),
                        "status": record.get("status"),
                        "estimate": estimate,
                    }
                )
    snapshot_estimates = snapshot.get("target_device_estimates") or []
    point_w: Any = None
    confidence: Any = None
    reason: str | None = None
    estimate_source: str | None = None
    chosen: _JSON = {}
    for estimates, source, is_snapshot in (
        (event_estimates, "event", False),
        (snapshot_estimates, "snapshot", True),
    ):
        chosen, point_w, confidence, reason, estimate_source = _attribution_estimate(
            estimates, source=source, snapshot=is_snapshot
        )
        if point_w is not None:
            break
        if chosen and source == "event":
            # A bounded event estimate is the better explanation than a
            # snapshot; only fall through to the snapshot when there is none.
            break
    if point_w is not None:
        outcome = "numeric_estimate"
    elif chosen and estimate_source == "event" and any(
        isinstance(item.get("estimate"), dict)
        and item["estimate"].get("point_w") is None
        and (item["estimate"].get("bounds") or item["estimate"].get("group_id"))
        for item in event_estimates
    ):
        outcome = "absent_with_bounds_or_group"
    elif chosen:
        outcome = "estimate_present"
        if reason is None:
            reason = "the estimate has a null point_w"
    elif records:
        outcome = "event_inferred_without_target_estimate"
        reason = f"event inference records exist without a device estimate for {device_id}"
    elif groups:
        outcome = "event_group_without_inference_record"
        reason = f"event group exists without an inference record for {device_id}"
    else:
        outcome = "no_event_inference_record_for_target"
        reason = f"no event inference record for target device {device_id}"
    return {
        "outcome": outcome,
        "point_w": point_w,
        "confidence": confidence if point_w is not None else None,
        "reason": reason,
        "estimate_source": estimate_source if chosen else None,
        "event_estimates": event_estimates,
        "snapshot_estimates": snapshot_estimates,
        "eligible": None,
        "validates_attribution": bool(
            outcome == "numeric_estimate" and point_w is not None
        ),
        "blockers": [],
        "expected_hb18_note": (
            "A null point_w with justified bounds or a group is the expected HB §18 "
            "outcome when a load is not identifiable; it is not a validation failure."
        ),
    }


def _eligibility_warning(entity_id: str, assessment: _JSON) -> str:
    blockers = ", ".join(str(item) for item in assessment.get("blockers") or []) or "unknown"
    lifecycle = assessment.get("lifecycle")
    detail = f" (lifecycle={lifecycle!r})" if lifecycle else ""
    return (
        f"selected light {entity_id!r} is not eligible for attribution validation: "
        f"{blockers}{detail}"
    )


def _resolve_entity(
    args: argparse.Namespace,
    conn: sqlite3.Connection | None,
) -> tuple[str, _JSON]:
    if args.entity_id:
        assert_safe_light(args.entity_id)
        details: _JSON = {
            "entity_id": args.entity_id,
            "selection": "explicit --entity-id",
            "device_id": None,
            "endpoint_id": None,
            "eligible": None,
            "blockers": [],
        }
        if conn is not None:
            assessment = assess_light_eligibility(conn, args.entity_id)
            details.update(assessment)
            details["entity_id"] = args.entity_id
            if assessment.get("eligible") is True:
                details["selection"] = "explicit --entity-id (mapped safe light)"
            else:
                details["selection"] = (
                    "explicit --entity-id (not eligible for attribution validation)"
                )
                details["selection_warnings"] = [
                    _eligibility_warning(args.entity_id, assessment)
                ]
        return args.entity_id, details
    if conn is None:
        raise RuntimeError(
            "no --entity-id and no readable --db to discover a mapped light; "
            "pass --entity-id for a light you know is mapped"
        )
    candidates = discover_safe_lights(conn)
    if not candidates:
        raise RuntimeError(
            "no mapped light.* load_state entity was found in the active mapping; "
            "compile a light-attribution path first or pass --entity-id"
        )
    if len(candidates) > 1:
        listed = ", ".join(candidate["entity_id"] for candidate in candidates)
        raise RuntimeError(
            "several mapped lights qualify; pass --entity-id explicitly: " + listed
        )
    chosen = candidates[0]
    assert_safe_light(chosen["entity_id"])
    chosen["selection"] = "auto-discovered mapped safe light"
    return str(chosen["entity_id"]), chosen


def toggle_service_for(state: str) -> tuple[str, dict[str, Any]]:
    """The opposite of the light's current state, as a safe light service call."""
    if state == "on":
        return "turn_off", {}
    return "turn_on", {}


def restore_service_for(state: str, brightness: Any) -> tuple[str, dict[str, Any]]:
    """The service call that returns the light to its captured original state."""
    if state == "on":
        body: dict[str, Any] = {}
        if isinstance(brightness, (int, float)):
            body["brightness"] = int(brightness)
        return "turn_on", body
    return "turn_off", {}


def restore_light(
    ha: HaClient,
    entity_id: str,
    original_state: str,
    original_brightness: Any,
) -> _JSON:
    """Return ``entity_id`` to its captured state and report what happened.

    Called once in the normal path (before the settle re-read, so the evidence a
    restore itself produces is inside the observation period) and again from the
    failure path, where it is the safety net.  It never raises: a restore that
    fails is reported, not masked over the original outcome.
    """
    restore: _JSON = {}
    try:
        service, body = restore_service_for(original_state, original_brightness)
        payload: dict[str, Any] = {"entity_id": entity_id, **body}
        ha.call_service("light", service, payload)
        restore["service"] = f"light.{service}"
        restore["payload"] = payload
        restore["attempted_at"] = iso(now_utc())
        wait_until = time.monotonic() + 10.0
        final_state: _JSON = {}
        while True:
            try:
                final_state = ha.get_state(entity_id)
                if str(final_state.get("state")) == original_state:
                    break
            except RuntimeError as exc:
                final_state = {"error": str(exc)}
            if time.monotonic() >= wait_until:
                break
            time.sleep(1.0)
        restore["restored_state"] = final_state.get("state")
        restore["restored_brightness"] = (final_state.get("attributes") or {}).get("brightness")
        restore["restored"] = str(final_state.get("state")) == original_state and (
            original_state != "on"
            or original_brightness is None
            or (final_state.get("attributes") or {}).get("brightness") == original_brightness
        )
    except Exception as exc:  # noqa: BLE001 - never mask the original outcome
        restore["error"] = f"{type(exc).__name__}: {exc}"
        restore["restored"] = False
    return restore


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Toggle one mapped light through HA REST and report WattMosaic evidence.",
    )
    parser.add_argument("--api-url", default=os.environ.get("WM_API_URL", "http://127.0.0.1:8790"))
    parser.add_argument("--api-token", default=os.environ.get("WM_API_TOKEN", ""))
    parser.add_argument("--api-timeout", type=float, default=20.0)
    parser.add_argument("--ha-url", default=os.environ.get("HA_URL", os.environ.get("HA_HOST", "")))
    parser.add_argument("--ha-token", default=os.environ.get("HA_TOKEN", ""))
    parser.add_argument("--ha-timeout", type=float, default=20.0)
    parser.add_argument("--db", default=os.environ.get("WM_DB_PATH", ""))
    parser.add_argument(
        "--entity-id",
        default="",
        help=(
            "safe light.* entity to toggle; default auto-discovers the one light "
            "with a confirmed lighting mapping path (an explicit ineligible light is "
            "reported with blockers and null attribution)"
        ),
    )
    parser.add_argument("--wait-seconds", type=float, default=25.0, help="bounded 15-30 s")
    parser.add_argument(
        "--settle-seconds",
        type=float,
        default=DEFAULT_SETTLE_SECONDS,
        help=(
            "bounded re-read after the light is restored, so evidence an unlinked "
            f"event only produces when its group closes is still observed (0-{MAX_SETTLE_SECONDS:g} s)"
        ),
    )
    parser.add_argument("--poll-interval", type=float, default=2.0)
    parser.add_argument("--report", default="", help="write the local JSON report here")
    args = parser.parse_args(argv)

    if not args.ha_url or not args.ha_token:
        parser.error("HA URL/token are required (--ha-url/--ha-token or HA_HOST/HA_TOKEN)")
    if not 15.0 <= args.wait_seconds <= 30.0:
        parser.error("--wait-seconds must be bounded to 15-30 seconds")
    if not 0.0 <= args.settle_seconds <= MAX_SETTLE_SECONDS:
        parser.error(f"--settle-seconds must be between 0 and {MAX_SETTLE_SECONDS:g}")
    if not args.api_token:
        print("warning: no WM_API_TOKEN; API calls may be rejected if a token is configured", file=sys.stderr)

    conn: sqlite3.Connection | None = None
    if args.db and Path(args.db).exists():
        try:
            conn = _db_connect(args.db)
        except sqlite3.Error as exc:
            print(f"warning: cannot read database {args.db!r}: {exc}", file=sys.stderr)
            conn = None
    elif args.db:
        print(f"warning: database {args.db!r} is not available; API/HA evidence only", file=sys.stderr)

    api = EngineClient(args.api_url, args.api_token, timeout=args.api_timeout)
    ha = HaClient(args.ha_url, args.ha_token, timeout=args.ha_timeout)
    report: _JSON = {
        "ok": False,
        "started_at": iso(now_utc()),
        "wait_seconds": args.wait_seconds,
        "backup_note": "local-only report; entity ids are live household identifiers",
    }
    exit_code = 0
    try:
        entity_id, selection = _resolve_entity(args, conn)
        selection_warnings = list(selection.pop("selection_warnings", []))
        report["entity"] = selection
        if selection_warnings:
            report["warnings"] = selection_warnings
            report["warning"] = "; ".join(selection_warnings)

        # -- baseline -------------------------------------------------------- #
        baseline_health = api.get("/health")
        baseline_diagnostics = api.get("/diagnostics")
        baseline_endpoints = api.get("/endpoints")
        baseline_matrix = api.get("/matrix")
        baseline_snapshot = api.get("/snapshot")
        baseline_devices = api.get("/devices")
        baseline_groups = api.get("/groups")
        baseline_events = api.get("/events")
        baseline_cfg = api.get("/configuration-events")
        baseline_ha_state = ha.get_state(entity_id)
        baseline_state = str(baseline_ha_state.get("state"))
        attributes = baseline_ha_state.get("attributes") or {}
        baseline_brightness = attributes.get("brightness")
        if baseline_state in {"unavailable", "unknown"}:
            raise RuntimeError(
                f"{entity_id!r} is {baseline_state!r}; refusing to toggle an unavailable light"
            )
        report["baseline"] = {
            "captured_at": iso(now_utc()),
            "health": _summarize_health(baseline_health),
            "diagnostics": _summarize_diagnostics(baseline_diagnostics),
            "matrix": _matrix_view(baseline_matrix, selection.get("endpoint_id")),
            "target_endpoint": _target_endpoint_view(
                baseline_endpoints, selection.get("endpoint_id")
            ),
            "snapshot": _snapshot_target(baseline_snapshot, str(selection.get("device_id") or "")),
            "devices_api_count": len(baseline_devices) if isinstance(baseline_devices, list) else None,
            "groups_api_count": len(baseline_groups) if isinstance(baseline_groups, list) else None,
            "events_api_count": len(baseline_events) if isinstance(baseline_events, list) else None,
            "configuration_events_count": len(baseline_cfg) if isinstance(baseline_cfg, list) else None,
            "ha_state": baseline_state,
            "ha_brightness": baseline_brightness,
            "ha_last_changed": baseline_ha_state.get("last_changed"),
        }
        if conn is not None:
            report["baseline"]["db"] = _db_baseline(conn)

        # -- toggle away from the original state ----------------------------- #
        service, body = toggle_service_for(baseline_state)
        toggle_payload = {"entity_id": entity_id, **body}
        toggle_started = now_utc()
        report["toggle"] = {
            "started_at": iso(toggle_started),
            "service": f"light.{service}",
            "payload": toggle_payload,
            "expected_state_after": "off" if baseline_state == "on" else "on",
        }
        ha.call_service("light", service, toggle_payload)

        observed_ha_state: _JSON = {}
        ha_changed = False
        deadline = time.monotonic() + args.wait_seconds
        while True:
            try:
                current = ha.get_state(entity_id)
                observed_ha_state = {
                    "state": current.get("state"),
                    "brightness": (current.get("attributes") or {}).get("brightness"),
                    "last_changed": current.get("last_changed"),
                    "last_updated": current.get("last_updated"),
                    "observed_at": iso(now_utc()),
                }
                if current.get("state") != baseline_state:
                    ha_changed = True
            except RuntimeError as exc:
                observed_ha_state = {"error": str(exc), "observed_at": iso(now_utc())}
            if ha_changed or time.monotonic() >= deadline:
                break
            time.sleep(min(args.poll_interval, max(0.0, deadline - time.monotonic())))
        report["toggle"]["ha_observed"] = observed_ha_state
        report["toggle"]["ha_changed"] = ha_changed

        # -- poll engine evidence until the bounded window closes ------------- #
        since_iso = iso(toggle_started.replace(microsecond=0))
        evidence_events: list[_JSON] = []
        evidence = {"groups": [], "members": [], "records": []}
        observed_times = [
            str(value)
            for value in (
                observed_ha_state.get("last_changed"),
                observed_ha_state.get("last_updated"),
            )
            if value
        ]

        while True:
            if conn is not None:
                evidence_events, evidence = collect_evidence(
                    conn, entity_id, since_iso, observed_times
                )
                if evidence["records"] and time.monotonic() >= deadline:
                    break
            if time.monotonic() >= deadline:
                break
            time.sleep(min(args.poll_interval, max(0.0, deadline - time.monotonic())))
        # Final finite evidence snapshot at the end of the window.
        if conn is not None:
            evidence_events, evidence = collect_evidence(
                conn, entity_id, since_iso, observed_times
            )
        window_evidence = {
            "events": list(evidence_events),
            "groups": list(evidence["groups"]),
            "records": list(evidence["records"]),
        }

        # -- restore the light before the settle re-read ---------------------- #
        # Restoring first means the off-transition (and anything it explains) is
        # observed by the same bounded re-read instead of after it.  The finally
        # block still restores on a failure path.
        report["restore"] = restore_light(
            ha,
            entity_id,
            str(report["baseline"].get("ha_state") or "off"),
            report["baseline"].get("ha_brightness"),
        )
        if not report["restore"].get("restored", False):
            exit_code = 1

        # -- bounded settle re-read ------------------------------------------- #
        # An unlinked HA event is ring-held and written only when its group first
        # becomes evidence, and a group closes ``quiet_s`` (60 s) after its last
        # sub-event, so a 25 s window cannot see it.  Re-read for a bounded
        # period and report it separately: evidence found here is *late*, not
        # absent, and must never be presented as if it had arrived in the window.
        settle = {"seconds": max(0.0, args.settle_seconds), "poll_interval": args.poll_interval}
        settle_evidence = {"events": [], "groups": [], "records": []}
        if conn is not None and settle["seconds"] > 0:
            settle_deadline = time.monotonic() + settle["seconds"]
            settle_started_at = iso(now_utc())
            while True:
                settle_events = _db_ha_events(conn, entity_id, since_iso)
                settle_ids = [str(item["event_id"]) for item in settle_events]
                settle_snapshot = _db_event_evidence(
                    conn,
                    entity_id,
                    settle_ids,
                    since_iso,
                    observed_times=observed_times,
                )
                settle_evidence = {
                    "events": settle_events,
                    "groups": settle_snapshot["groups"],
                    "records": settle_snapshot["records"],
                }
                if time.monotonic() >= settle_deadline:
                    break
                if settle_events and settle_snapshot["groups"]:
                    # A row and its group are the whole point of the re-read;
                    # stop early instead of always sleeping the full period.
                    break
                time.sleep(
                    min(args.poll_interval, max(0.0, settle_deadline - time.monotonic()))
                )
            settle["started_at"] = settle_started_at
            settle["finished_at"] = iso(now_utc())
        settle["ha_event"] = bool(settle_evidence["events"])
        settle["event_group"] = bool(settle_evidence["groups"])
        settle["inference_record"] = bool(settle_evidence["records"])
        report["settle"] = settle

        after_health = api.get("/health")
        after_diagnostics = api.get("/diagnostics")
        after_matrix = api.get("/matrix")
        after_snapshot = api.get("/snapshot")
        after_devices = api.get("/devices")
        after_groups = api.get("/groups")
        after_events = api.get("/events")

        snapshot_summary = _snapshot_target(after_snapshot, str(selection.get("device_id") or ""))
        # The report's evidence is the union of the window and the settle
        # re-read: a finding after the window is still a finding, and
        # ``evidence_verdict`` says which phase produced it.
        evidence_events = settle_evidence["events"] or window_evidence["events"]
        merged_groups = {
            str(group.get("group_id")): group
            for group in [*window_evidence["groups"], *settle_evidence["groups"]]
        }
        merged_records = {
            str(record.get("record_id")): record
            for record in [*window_evidence["records"], *settle_evidence["records"]]
        }
        evidence = {
            "groups": [merged_groups[key] for key in sorted(merged_groups)],
            "members": evidence["members"],
            "records": [merged_records[key] for key in sorted(merged_records)],
        }
        attribution = _target_attribution(
            evidence["records"],
            snapshot_summary,
            str(selection.get("device_id") or ""),
            evidence["groups"],
        )
        eligible = selection.get("eligible")
        attribution["eligible"] = eligible
        if eligible is False:
            blockers = [str(item) for item in selection.get("blockers") or []]
            blocker_text = ", ".join(blockers) or "unknown eligibility blocker"
            attribution.update(
                {
                    "outcome": "ineligible_light",
                    "validates_attribution": False,
                    "blockers": blockers,
                    "point_w": None,
                    "confidence": None,
                    "reason": (
                        "selected light is not eligible for attribution validation: "
                        f"{blocker_text}"
                    ),
                }
            )
        else:
            attribution["validates_attribution"] = bool(
                eligible is True
                and attribution.get("outcome") == "numeric_estimate"
                and attribution.get("point_w") is not None
            )
        verdict = _evidence_verdict(
            ha_changed=ha_changed,
            evidence_events=window_evidence["events"],
            groups=window_evidence["groups"],
            records=window_evidence["records"],
            settle_seconds=settle["seconds"],
            settle_events=settle_evidence["events"],
            settle_groups=settle_evidence["groups"],
            settle_records=settle_evidence["records"],
        )
        report["observed"] = {
            "captured_at": iso(now_utc()),
            "health": _summarize_health(after_health),
            "diagnostics": _summarize_diagnostics(after_diagnostics),
            "matrix": _matrix_view(after_matrix, selection.get("endpoint_id")),
            "snapshot": snapshot_summary,
            "devices_api": after_devices if isinstance(after_devices, list) else None,
            "groups_api_count": len(after_groups) if isinstance(after_groups, list) else None,
            "events_api_count": len(after_events) if isinstance(after_events, list) else None,
            "ha_events": evidence_events,
            "entity_events": {
                "count": len(evidence_events),
                "linked_count": sum(1 for item in evidence_events if item.get("linked")),
                "transitions": [
                    {
                        "event_id": item.get("event_id"),
                        "observed_at": item.get("observed_at"),
                        "from_state": item.get("from_state"),
                        "to_state": item.get("to_state"),
                    }
                    for item in evidence_events
                ],
            },
            "event_groups": evidence["groups"],
            "event_group_count": len(evidence["groups"]),
            "event_group_members": evidence["members"],
            "event_inference_records": evidence["records"],
            "attribution": attribution,
            "verdict": verdict,
            "ingested": {
                "ha_event": bool(evidence_events),
                "event_group": bool(evidence["groups"]),
                "event_inference_record": bool(evidence["records"]),
                "ha_change_observed": bool(evidence_events or evidence["groups"]),
                "target_in_snapshot": bool(snapshot_summary.get("target_device_estimates")),
                "numeric_attribution": _numeric_attribution(attribution),
            },
        }
        if conn is not None:
            report["observed"]["db"] = _db_baseline(conn)
        _set_ingestion_verdict(report, evidence_events, evidence)
        if verdict["warnings"] or verdict["notes"]:
            combined = list(report.get("warnings") or [])
            for text in verdict["warnings"]:
                if text not in combined:
                    combined.append(text)
            if combined:
                report["warnings"] = combined
                report["warning"] = "; ".join(combined)
            if verdict["notes"]:
                report["notes"] = verdict["notes"]
    except Exception as exc:  # noqa: BLE001 - report the failure honestly, still restore
        report["error"] = f"{type(exc).__name__}: {exc}"
        exit_code = 1
    finally:
        # -- restore the original state even after a partial failure --------- #
        # The normal path already restored before the settle re-read; this is the
        # safety net for a run that failed before reaching it.
        if "restore" not in report and "baseline" in report and "entity" in report:
            entity_id = str(report["entity"]["entity_id"])
            baseline = report["baseline"]
            report["restore"] = restore_light(
                ha,
                entity_id,
                str(baseline.get("ha_state") or "off"),
                baseline.get("ha_brightness"),
            )
            if not report["restore"].get("restored", False) and exit_code == 0:
                exit_code = 1
        # The restore toggle is a second emitted event; re-read the database
        # once after it so the report reflects the final persisted evidence and
        # does not report ingestion missing when the group/member/record landed
        # while the restore was in flight.
        if conn is not None and "observed" in report and "toggle" in report:
            try:
                window = locals().get("window_evidence") or {}
                again_events, again = collect_evidence(
                    conn, entity_id, since_iso, observed_times
                )
                if (
                    len(again_events) != len(window.get("events", evidence_events))
                    or len(again.get("groups") or [])
                    != len(window.get("groups", evidence.get("groups") or []))
                    or len(again.get("records") or [])
                    != len(window.get("records", evidence.get("records") or []))
                ):
                    report["observed"]["post_restore_db"] = {
                        "ha_events": len(again_events),
                        "event_groups": len(again.get("groups") or []),
                        "event_inference_records": len(again.get("records") or []),
                    }
                    # The final evidence is what the report should judge: the
                    # restore toggle is a second emitted event and a group or
                    # record may have landed while it was in flight.
                    if "error" not in report:
                        report["observed"]["ha_events"] = again_events
                        report["observed"]["event_groups"] = again.get("groups") or []
                        report["observed"]["event_group_count"] = len(
                            again.get("groups") or []
                        )
                        report["observed"]["event_inference_records"] = (
                            again.get("records") or []
                        )
                        _set_ingestion_verdict(report, again_events, again)
            except Exception:  # noqa: BLE001 - post-restore evidence is best effort
                pass
        report["finished_at"] = iso(now_utc())
        if conn is not None:
            conn.close()

    if args.report:
        path = Path(args.report)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(report, indent=1, sort_keys=True))
        print(f"report written to {path}")

    if "error" in report:
        print(f"error: {report['error']}", file=sys.stderr)
    if "toggle" in report:
        print(
            "toggle: entity={entity} service={svc} ha_changed={changed} state={state} "
            "brightness={brightness}".format(
                entity=report.get("entity", {}).get("entity_id"),
                svc=report["toggle"].get("service"),
                changed=report["toggle"].get("ha_changed"),
                state=(report["toggle"].get("ha_observed") or {}).get("state"),
                brightness=(report["toggle"].get("ha_observed") or {}).get("brightness"),
            )
        )
    if "observed" in report:
        observed = report["observed"]
        print(
            "ingested: ha_event_row={ha} event_groups={groups} inference_records={records} "
            "observed={seen} attribution={outcome} late={late}".format(
                ha=observed["ingested"]["ha_event"],
                groups=len(observed["event_groups"]),
                records=len(observed["event_inference_records"]),
                seen=observed["ingested"]["ha_change_observed"],
                outcome=observed["attribution"]["outcome"],
                late=bool((observed.get("verdict") or {}).get("deferred_to_settle")),
            )
        )
        for note in (observed.get("verdict") or {}).get("notes") or []:
            print(f"note: {note}", file=sys.stderr)
        warnings_out = report.get("warnings") or (
            [report.get("warning")] if report.get("warning") else []
        )
        for warning in warnings_out:
            print(f"warning: {warning}", file=sys.stderr)
    if "restore" in report:
        print(
            "restore: state={state} brightness={brightness} restored={restored}".format(
                state=report["restore"].get("restored_state"),
                brightness=report["restore"].get("restored_brightness"),
                restored=report["restore"].get("restored"),
            )
        )
    if exit_code:
        return exit_code
    if not report.get("ok"):
        return 1
    if not report.get("restore", {}).get("restored", False):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

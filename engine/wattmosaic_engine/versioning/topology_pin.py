"""Per-version topology snapshot pinned in ``topology_versions_v3.metadata_json``.

dev.69 item 460: a stored topology version must own the edge facts and the
placement report it was created with.  ``GET /topology/v3``, ``GET /topology/tree``
and ``/health`` used to recompute placements from the live inference ledger and
re-read mutable ``topology_edges`` rows, so the same version id served different
answers across a warm/cold restart and after a live fold rewrote evidence in
place.  The snapshot is written once, at version creation, under the existing
``metadata_json`` column (no schema change) and read back verbatim.

The module is pure (contracts and JSON only, no I/O and no clock).
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from typing import Any

from wattmosaic_engine.contracts import TopologyEdgeV3

SNAPSHOT_KEY = "snapshot"


def snapshot_from_metadata(metadata: Any) -> dict[str, Any] | None:
    """The pinned snapshot in a decoded metadata value, or ``None``.

    Legacy rows carry ``[]`` (or ``{}``); those are unpinned and read live.
    A malformed snapshot is ignored rather than breaking the read.
    """
    if isinstance(metadata, str):
        try:
            metadata = json.loads(metadata or "{}")
        except (TypeError, ValueError):
            return None
    if not isinstance(metadata, Mapping):
        return None
    snapshot = metadata.get(SNAPSHOT_KEY)
    if not isinstance(snapshot, Mapping):
        return None
    if not isinstance(snapshot.get("edges"), list):
        return None
    return dict(snapshot)


def snapshot_from_version_row(row: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(row, Mapping):
        return None
    metadata = row.get("metadata")
    if isinstance(metadata, str) and metadata.strip():
        try:
            metadata = json.loads(metadata)
        except (TypeError, ValueError):
            return None
    return snapshot_from_metadata(metadata)


def snapshot_from_repo(repo: Any, version_id: str | None) -> dict[str, Any] | None:
    """Look up one version row in a topology repository and decode its pin."""
    if repo is None or not version_id:
        return None
    try:
        versions = getattr(repo, "versions", None)
        rows = versions() if callable(versions) else []
    except Exception:  # noqa: BLE001 - a degraded read degrades to live diagnostics
        return None
    for row in rows or ():
        if isinstance(row, Mapping) and str(row.get("version_id") or "") == str(version_id):
            return snapshot_from_version_row(row)
    return None


def active_snapshot_from_repo(repo: Any) -> dict[str, Any] | None:
    try:
        active = repo.active_version() if repo is not None else None
    except Exception:  # noqa: BLE001
        return None
    return snapshot_from_version_row(active) if isinstance(active, Mapping) else None


def edges_from_snapshot(snapshot: Mapping[str, Any]) -> list[TopologyEdgeV3]:
    """Contract edges stored in a snapshot, deterministic order by edge id."""
    out: list[TopologyEdgeV3] = []
    for raw in snapshot.get("edges") or ():
        if not isinstance(raw, Mapping):
            continue
        try:
            out.append(TopologyEdgeV3.model_validate(dict(raw)))
        except Exception:  # noqa: BLE001 - skip a malformed pinned row
            continue
    out.sort(key=lambda edge: edge.edge_id)
    return out


def snapshot_edges_payload(edges: Any) -> list[dict[str, Any]]:
    out = []
    for edge in edges:
        if isinstance(edge, TopologyEdgeV3):
            out.append(edge.model_dump(mode="json"))
        elif isinstance(edge, Mapping):
            out.append(dict(edge))
    out.sort(key=lambda item: str(item.get("edge_id") or ""))
    return out


def build_snapshot(
    edges: Any,
    *,
    placements: Mapping[str, Any],
    leg_unidentified: Any = (),
    health_json: str | None = None,
    evidence_details: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "schema": 1,
        "edges": snapshot_edges_payload(edges),
        "placements": dict(placements),
        "leg_unidentified": sorted(str(item) for item in leg_unidentified or ()),
        "health": health_json,
        "evidence_details": {
            str(key): (dict(value) if isinstance(value, Mapping) else value)
            for key, value in (evidence_details or {}).items()
        },
    }


def bind_snapshot_provider(
    service: Any,
    provider: Callable[[Any], dict[str, Any] | None] | None,
) -> None:
    """Attach a snapshot provider to a real VersionService (composition only)."""
    bind = getattr(service, "bind_topology_snapshot", None)
    if callable(bind):
        bind(provider)

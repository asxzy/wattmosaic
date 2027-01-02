"""Topology facade: read/replace/confirm, nesting candidates, typed relations.

Owned by T4 after X03 (topology service)."""

from __future__ import annotations

import hashlib
import json
import logging
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol, runtime_checkable

from ..api.facade import InvalidRequest, NotFound
from ..contracts import (
    ConfigurationEvent,
    EdgeEvidence,
    EndpointConfigRevision,
    RelationType,
    TopologyEdgeState,
    TopologyEdgeV3,
)
from ..devices.service import endpoints_from_repo
from ..electrical.topology_graph import DisplayNode, TopologyGraph
from ..electrical.topology_health import HealthBook
from ..electrical.topology_placement import (
    Placement,
    PlacementReport,
    apply_user_placements,
    exclude_readers,
)
from ..versioning.service import edge_evidence_payload, edge_valid_until
from ..versioning.topology_pin import (
    active_snapshot_from_repo,
    build_snapshot,
    edges_from_snapshot,
    snapshot_from_repo,
    snapshot_from_version_row,
)

log = logging.getLogger("wattmosaic.main")

# --------------------------------------------------------------------------- #
# T4 — event-sourced v3 topology service.
#
# These free functions are the pure core of the v3 topology API.  They depend
# only on the injected VersionService Protocol, the S13/S14 repositories and
# the K03 contracts; they never read a wall clock (time comes from the service's
# injected clock) and never import ``runtime.fakes``.  The stateful facade
# methods below delegate to them so the same logic is usable without an engine.
# --------------------------------------------------------------------------- #


def _value(item: Any) -> Any:
    return getattr(item, "value", item) if item is not None else None


def _now(service: Any) -> datetime:
    """The service's injected clock — never the wall clock."""
    return service._clock()


def _edge_id(relation: str, source: str, target: str) -> str:
    """Deterministic edge id, so redeclaring one edge does not fork its history."""
    raw = f"{relation}|{source}|{target}"
    return "te-" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


@runtime_checkable
class TopologyRepo(Protocol):
    """The S14 surface the v3 service needs (satisfied by db.repos.topology_v3)."""

    def edges(
        self, version_id: str | None = None, lifecycles: Any = None
    ) -> list[dict[str, Any]]: ...

    def edge_history(self, edge_id: str) -> list[dict[str, Any]]: ...

    def upsert_edge(self, edge: Any) -> None: ...

    def active_version(self) -> dict[str, Any] | None: ...

    def versions(self) -> list[dict[str, Any]]: ...

    def append_configuration_event(self, event: Any) -> None: ...


@runtime_checkable
class EndpointsRepo(Protocol):
    """The S13 endpoint/revision surface the v3 service needs."""

    def endpoints(self, *, enabled_only: bool = False) -> list[dict[str, Any]]: ...

    def revisions(self, endpoint_id: str) -> list[dict[str, Any]]: ...

    def append_endpoint_revision(self, revision: Any) -> None: ...


@runtime_checkable
class VersionServiceLike(Protocol):
    """The D1 VersionService surface (production) used by the v3 service."""

    def current(self) -> Any: ...

    def topology_view(self, version_id: str) -> Any: ...

    def mapping_view(self, version_id: str) -> Any: ...

    def record_configuration_event(self, ev: ConfigurationEvent) -> str: ...

    def propose_topology(self, edges: Sequence[TopologyEdgeV3], change_event_id: str | None) -> str: ...

    def promote_topology(self, version_id: str, reason: str) -> None: ...


@dataclass
class TopologyService:
    """The v3 topology service: event-sourced, per-edge, versioned operations.

    Dependencies are injected Protocols/fakes: ``versions`` is the D1
    VersionService (or the K08 fake), ``topology_repo`` is the S14 repository,
    ``endpoints_repo`` is S13's entity repository, and ``clock`` supplies time.
    Production code never imports ``runtime.fakes`` and this service reads no
    wall clock of its own.
    """

    versions: VersionServiceLike
    topology_repo: TopologyRepo
    endpoints_repo: EndpointsRepo
    clock: Callable[[], datetime]

    # -- reads ------------------------------------------------------------- #
    def topology(
        self,
        *,
        lifecycles: Sequence[str] | None = None,
        leg_unidentified: frozenset[str] = frozenset(),
    ) -> dict[str, Any]:
        return self._call(
            topology_v3, lifecycles=lifecycles, leg_unidentified=leg_unidentified
        )

    def versions_history(self, version_id: str | None = None) -> Any:
        return self._call(topology_versions, version_id)

    def declared_edge(
        self, *, relation: str, source: str, target: str, declared_by: str = "user"
    ) -> dict[str, Any]:
        return self._call(
            declare_edge, relation=relation, source=source, target=target, declared_by=declared_by
        )

    def pin(self, edge_id: str) -> dict[str, Any]:
        return self._call(pin_edge, edge_id)

    def reject(self, edge_id: str) -> dict[str, Any]:
        return self._call(reject_edge, edge_id)

    def move(self, child: str, parent: str | None) -> dict[str, Any]:
        return self._call(move_circuit, child, parent)

    def edit_config(self, endpoint_id: str, changes: Mapping[str, Any]) -> dict[str, Any]:
        return self._call(edit_endpoint_config, endpoint_id, changes)

    # -- internals --------------------------------------------------------- #
    def _adapter(self) -> _ServiceAdapter:
        return _ServiceAdapter(self.versions, self.topology_repo, self.endpoints_repo, self.clock)

    def _call(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        return fn(self._adapter(), *args, **kwargs)


@dataclass
class _ServiceAdapter:
    """Uniform seam the free functions above read their dependencies through."""

    versions: VersionServiceLike
    topology_repo: TopologyRepo
    endpoints_repo: EndpointsRepo
    clock: Callable[[], datetime]

    @property
    def _topo(self) -> TopologyRepo:
        return self.topology_repo

    @property
    def _endpoints(self) -> EndpointsRepo:
        return self.endpoints_repo

    @property
    def _clock(self) -> Callable[[], datetime]:
        return self.clock

    def current(self) -> Any:
        return self.versions.current()

    def topology_view(self, version_id: str) -> Any:
        return self.versions.topology_view(version_id)

    def mapping_view(self, version_id: str) -> Any:
        return self.versions.mapping_view(version_id)

    def record_configuration_event(self, ev: ConfigurationEvent) -> str:
        return self.versions.record_configuration_event(ev)

    def propose_topology(
        self, edges: Sequence[TopologyEdgeV3], change_event_id: str | None
    ) -> str:
        return self.versions.propose_topology(edges, change_event_id)

    def promote_topology(self, version_id: str, reason: str) -> None:
        self.versions.promote_topology(version_id, reason)


def _placement_from_dict(raw: Mapping[str, Any]) -> Placement:
    """Rebuild a pinned :class:`Placement` from its API payload dict."""
    alternatives = []
    for item in raw.get("alternatives") or ():
        if isinstance(item, Mapping):
            try:
                alternatives.append((str(item.get("parent")), float(item.get("score") or 0.0)))
            except (TypeError, ValueError):
                continue
    return Placement(
        child="",
        parent=raw.get("parent"),
        band=str(raw.get("band") or "unplaced"),
        score=float(raw.get("score") or 0.0),
        reason=raw.get("reason"),
        alternatives=tuple(alternatives),
        both_legs=tuple(str(leg) for leg in (raw.get("both_legs") or ())),
    )


def _pinned_placement_report(snapshot: Mapping[str, Any]) -> PlacementReport | None:
    """The pinned placement report from a version snapshot, or ``None``.

    ``Placement.as_dict`` rounds scores to 4 decimals, so the rebuilt report
    serialises back to the exact dict that was pinned.  A version captured
    without a placement report (an engine with no live ledger at creation)
    carries ``{}`` and is not placement-pinned: readers fall back to the live
    ledger report as before.
    """
    raw = snapshot.get("placements")
    if not isinstance(raw, Mapping) or not raw:
        return None
    report = PlacementReport()
    for child, value in raw.items():
        if not isinstance(value, Mapping):
            continue
        placement = _placement_from_dict(value)
        report.by_child[str(child)] = Placement(
            child=str(child),
            parent=placement.parent,
            band=placement.band,
            score=placement.score,
            reason=placement.reason,
            alternatives=placement.alternatives,
            both_legs=placement.both_legs,
        )
    return report


def placement_report_for(core: Any) -> PlacementReport | None:
    """One placement report shared by ``/topology/v3``, the panel tree and roots.

    A running engine (``topology_inference`` present) whose active version has
    a pinned placement report serves that pinned report; otherwise it uses the
    live ledger's report.  An engine with no ledger at all has no placement
    report (the legacy tree path).
    """
    ledger = getattr(core, "topology_inference", None)
    if ledger is None:
        return None
    repo = getattr(getattr(getattr(core, "db", None), "repos", None), "topology_v3", None)
    pinned = active_snapshot_from_repo(repo)
    if pinned is not None:
        report = _pinned_placement_report(pinned)
        if report is not None:
            return report
    return getattr(ledger, "placements", None)


def _pinned_health_book(snapshot: Mapping[str, Any]) -> HealthBook:
    raw = snapshot.get("health")
    if isinstance(raw, Mapping):
        import json as _json

        raw = _json.dumps(raw)
    return HealthBook.from_json(raw if isinstance(raw, str) else None)


def _pinned_leg_unidentified(snapshot: Mapping[str, Any]) -> frozenset[str]:
    return frozenset(str(item) for item in (snapshot.get("leg_unidentified") or ()))


def _pinned_evidence_details(snapshot: Mapping[str, Any]) -> dict[tuple[str, str], dict[str, Any]]:
    """Pair-keyed diagnostics pinned for a version's edges.

    Keys are stored as ``"source\\x00target"`` because JSON object keys must be
    strings; the value is the API ``evidence_detail`` dict (or ``None``).
    """
    out: dict[tuple[str, str], dict[str, Any]] = {}
    raw = snapshot.get("evidence_details")
    if not isinstance(raw, Mapping):
        return out
    for key, value in raw.items():
        if not isinstance(value, Mapping) or "\x00" not in str(key):
            continue
        source, target = str(key).split("\x00", 1)
        out[(source, target)] = dict(value)
    return out


def _snapshot_payload(
    edges: Sequence[TopologyEdgeV3],
    *,
    ledger: Any,
    duplicates: Mapping[tuple[str, str], Mapping[str, Any]] | None,
) -> dict[str, Any] | None:
    """Capture one version's facts from the live ledger at creation (item 460).

    Called by :meth:`VersionService.propose_topology` through the provider the
    runtime injects, so the pin is written with the version row and never
    lazily on a read.  A ledger without a placement report (a direct-service
    engine, a headless workflow) pins the edge facts only and keeps the legacy
    placement behaviour; a ledger-backed engine pins placements, edge health,
    leg index and pair diagnostics too.
    """
    leg_unidentified = frozenset(
        getattr(ledger, "leg_unidentified", frozenset()) if ledger is not None else frozenset()
    )
    report = getattr(ledger, "placements", None) if ledger is not None else None
    placements: Mapping[str, Any] = report.as_dict() if report is not None else {}
    book = getattr(ledger, "health", None) if ledger is not None else None
    ledger_json = book.to_json() if isinstance(book, HealthBook) else None
    fits = duplicates or {}
    detail_pairs: list[tuple[str, str]] = [
        (str(edge.source_endpoint_id), str(edge.target_endpoint_id))
        for edge in edges
        if _value(edge.relation) == RelationType.CONTAINS.value
    ]
    contains_details: dict[tuple[str, str], dict[str, Any]] = {}
    pairs = getattr(ledger, "pairs", None) if ledger is not None else None
    if pairs is not None and hasattr(pairs, "edge_details") and detail_pairs:
        try:
            contains_details = pairs.edge_details(detail_pairs)
            pairs.with_kcl_details(contains_details)
        except Exception:  # noqa: BLE001 - diagnostics are optional
            contains_details = {}
    details: dict[str, Any] = {}
    for edge in edges:
        relation = _value(edge.relation)
        source, target = str(edge.source_endpoint_id), str(edge.target_endpoint_id)
        if relation == RelationType.SAME_CONDUCTOR.value:
            fit = fits.get((source, target)) or fits.get((target, source))
            if fit is not None:
                details[f"{source}\x00{target}"] = dict(fit)
        elif relation == RelationType.CONTAINS.value:
            detail = contains_details.get((source, target))
            if detail is not None:
                details[f"{source}\x00{target}"] = dict(detail)
    return build_snapshot(
        edges,
        placements=placements,
        leg_unidentified=leg_unidentified,
        health_json=ledger_json,
        evidence_details=details,
    )


def with_pinned_edges(
    result: dict[str, Any],
    snapshot: Mapping[str, Any],
) -> dict[str, Any]:
    """Overlay a version's pinned edge facts (health, leg index, pair detail).

    Applied only to ``in_version`` rows; out-of-version suggestions stay live.
    """
    details = _pinned_evidence_details(snapshot)
    leg_unidentified = _pinned_leg_unidentified(snapshot)
    book = _pinned_health_book(snapshot)
    entries = getattr(book, "entries", None) or {}
    from ..electrical.topology_health import EdgeHealth

    for row in result.get("edges", ()):
        if not row.get("in_version"):
            continue
        source = str(row.get("source_endpoint_id"))
        target = str(row.get("target_endpoint_id"))
        detail = details.get((source, target))
        # The SAME_CONDUCTOR affine fit is a detector diagnostic recomputed by
        # the hourly duplicate analysis, not stored edge evidence; a live fit
        # overlays the pinned fallback (an absent fit stays None, never 0).
        if detail is not None and not (
            _value(row.get("relation")) == RelationType.SAME_CONDUCTOR.value
            and row.get("evidence_detail") is not None
        ):
            row["evidence_detail"] = dict(detail)
        row["leg_unidentified"] = target in leg_unidentified
        if _value(row.get("relation")) != RelationType.CONTAINS.value:
            continue
        entry = entries.get((source, target))
        if entry is None:
            if row.get("lifecycle") not in (TopologyEdgeState.STRUCTURAL.value, "confirmed"):
                continue
            entry = EdgeHealth(parent=source, child=target)
        health = entry.as_dict()
        health.pop("parent", None)
        health.pop("child", None)
        row["health"] = health
    return result


def with_pinned_placements(
    result: dict[str, Any],
    snapshot: Mapping[str, Any],
    db: Any = None,
    disabled: frozenset[str] = frozenset(),
    ledger: Any = None,
) -> dict[str, Any]:
    """Serve a version's pinned placements with the live read-time overlays.

    User declarations (disabled sensors, persisted user moves/rejects) are
    dynamic configuration, not version facts, so they still overlay live, and
    the panel tree applies the identical overlay.  A snapshot captured without
    placements (an engine with no live ledger at creation) falls back to the
    live ledger report, exactly as before pinning.
    """
    report = _pinned_placement_report(snapshot)
    if report is None:
        if ledger is None:
            return result
        return with_placements(result, ledger, db, disabled)
    try:
        report = apply_user_placements(
            report, [TopologyEdgeV3(**_edge_row(row)) for row in _contains_rows(db)]
        )
    except Exception:  # noqa: BLE001 - degraded read, never a 500
        log.debug("user placement overlay unavailable for /topology/v3", exc_info=True)
    report = exclude_readers(report, disabled)
    result["placements"] = report.as_dict()
    return result


def _edge_strength_ratio(evidence: Any) -> tuple[float, float]:
    """Recent support weight and conflict share for one edge's evidence.

    Shared by ``/topology/v3`` and ``/health`` so the two reads never disagree:
    the decaying ``support_w``/``conflict_w`` weights first, and the lifetime
    integer counters only when no weights exist (unmigrated rows).  Absent or
    corrupt evidence is ``0.0`` / ``0.0``; absent is never invented as a count.
    """
    from ..contracts import EdgeEvidence

    if isinstance(evidence, EdgeEvidence):
        payload: Mapping[str, Any] = evidence.model_dump(mode="python")
    elif isinstance(evidence, Mapping):
        payload = evidence
    else:
        payload = {}
    sw = float(payload.get("support_w") or 0.0)
    cw = float(payload.get("conflict_w") or 0.0)
    decisive = sw + cw
    if decisive > 0:
        return sw, cw / decisive
    support = int(payload.get("support") or 0)
    conflict = int(payload.get("conflict") or 0)
    decisive = support + conflict
    return float(support), (conflict / decisive if decisive else 0.0)


def _edge_dict(
    edge: TopologyEdgeV3,
    *,
    in_version: bool = True,
    leg_unidentified: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    strength, conflict_ratio = _edge_strength_ratio(edge.evidence)
    return {
        "edge_id": edge.edge_id,
        "relation": _value(edge.relation),
        "source_endpoint_id": edge.source_endpoint_id,
        "target_endpoint_id": edge.target_endpoint_id,
        "lifecycle": _value(edge.lifecycle),
        "declared_by": edge.declared_by,
        "beta": edge.beta,
        "beta_basis": edge.beta_basis,
        "evidence": edge.evidence.model_dump(mode="json"),
        # ADR-0043: the panel's edge cards read these top-level fields; they
        # must equal the /health edge_states values for the same row.
        "strength": strength,
        "conflict_ratio": conflict_ratio,
        "valid_from": edge.valid_from.isoformat(),
        "valid_until": edge.valid_until.isoformat() if edge.valid_until else None,
        "pinned": edge.pinned,
        # True for an edge referenced by the active version's edge_ids_json;
        # False for a stored inference suggestion surfaced alongside the
        # version.  A suggestion is never promoted by this read (T4/HB §4.3).
        "in_version": in_version,
        # E3 §2: a child with indistinguishable candidate parents has no
        # identifiable crossing; never present one parent as its fact.
        "leg_unidentified": edge.target_endpoint_id in leg_unidentified,
        # E4 §2: per-edge pair statistics (lift/match/mirror/containment/KCL)
        # for diagnostics.  Filled by the mixin from the cached pair analysis;
        # lives in API payload dicts, never in a contract model.
        "evidence_detail": None,
    }


def _topology_graph(service: Any, version_id: str | None = None) -> TopologyGraph:
    """Build T1's validated graph over a version's edges and the S13 endpoints.

    Building the graph is pure: edges and endpoints come from the injected
    repositories, and ``at`` comes from the service's injected clock.  A version
    id of ``None`` means the active version.
    """
    vid = version_id or service.current().topology_version_id
    repo = service._topo
    pinned = snapshot_from_repo(repo, vid)
    if pinned is not None:
        edges = edges_from_snapshot(pinned)
    else:
        edges = [TopologyEdgeV3(**_edge_row(row)) for row in repo.edges(vid)]
    # Raw S13 rows carry the storage-only ``metadata_json`` column, which the
    # contract forbids; the shared builder drops it and loads the revisions.
    endpoints = endpoints_from_repo(service._endpoints)
    return TopologyGraph.from_edges(edges, endpoints, at=_now(service))


def _edge_row(row: dict[str, Any]) -> dict[str, Any]:
    """Normalise a raw repository row for the :class:`TopologyEdgeV3` contract.

    ``evidence`` is sanitised through :func:`edge_evidence_payload`, so a stored
    row still carrying a legacy key (``{"source": ...}`` from migration 14/29)
    loads instead of raising and taking the engine down.  The sanitising is the
    same one ``VersionService`` uses, so every stored-row read agrees.
    """
    data = dict(row)
    evidence = data.get("evidence", data.get("evidence_json", {}))
    if isinstance(evidence, str):
        try:
            evidence = json.loads(evidence or "{}")
        except (TypeError, ValueError):
            evidence = {}
    data["evidence"] = edge_evidence_payload(evidence)
    data.pop("evidence_json", None)
    for field in ("valid_from", "valid_until"):
        val = data.get(field)
        if isinstance(val, str):
            data[field] = datetime.fromisoformat(val.replace("Z", "+00:00"))
    # A RETIRED row stored without valid_until is still readable: close it from
    # its own evidence (migration v035 backfills the stored row; older writers
    # left seven live rows open and every rebuild of them answered 400).
    data["valid_until"] = edge_valid_until(data, data.get("evidence"))
    return data


def _active_edges(service: Any) -> list[TopologyEdgeV3]:
    """Every edge referenced by the active version, as contract models."""
    vid = service.current().topology_version_id
    return [TopologyEdgeV3(**_edge_row(row)) for row in service._topo.edges(vid)]


def _contains_rows(db: Any) -> list[dict[str, Any]]:
    """Every persisted CONTAINS row (all lifecycles, closed/rejected included).

    Shared by ``with_placements`` and the panel tree so user authority reads the
    same event-sourced history.  A broken read degrades to an empty list — a
    read overlay never turns into a 500 (ADR-0046).
    """
    try:
        rows = db.repos.topology_v3.edges()
    except Exception:  # noqa: BLE001 - degraded read, never a 500
        log.debug("contains rows unavailable for placement overlay", exc_info=True)
        return []
    return [
        row for row in rows
        if _value(row.get("relation")) == RelationType.CONTAINS.value
    ]


def _propose_and_promote(
    service: Any, edges: Sequence[TopologyEdgeV3], event: ConfigurationEvent, reason: str
) -> str:
    """Append a candidate version from ``edges`` and promote it immediately.

    A user-declared edge is authoritative (DEC-10): after recording the
    DECLARED configuration event the candidate is proposed against the current
    active version and promoted in the same call, so the parent link in the new
    version chains through ``parent_version_id``.
    """
    event_id = service.record_configuration_event(event)
    version = service.propose_topology(edges, event_id)
    service.promote_topology(version, reason)
    return version


def _in_force_row(
    rows: Sequence[dict[str, Any]], *, relation: str, source: str, target: str
) -> dict[str, Any] | None:
    """The still-valid row for one logical (relation, parent, child) triple."""
    for row in rows:
        if (
            _value(row["relation"]) == relation
            and row["source_endpoint_id"] == source
            and row["target_endpoint_id"] == target
            and row.get("valid_until") is None
            and _value(row["lifecycle"]) not in ("rejected", "retired")
        ):
            return row
    return None


def declare_edge(
    service: Any,
    *,
    relation: str,
    source: str,
    target: str,
    declared_by: str = "user",
) -> dict[str, Any]:
    """Declare a user edge: validate via T1, record an event, promote a version.

    The event-sourced write never deletes rows.  If the same logical edge is
    re-declared, its still-valid row is closed with ``valid_until`` and a *new*
    edge row (a new ``edge_id``) carries the declaration.  The old row remains in
    ``topology_edges`` and in the previous version's byte-identical edge set.

    A SAME_CONDUCTOR edge is stored canonical -> alias (source = canonical
    conductor, target = alias); legacy ``alias_of_ct_id`` rows are normalised
    at read time.  Callers pass the canonical conductor as ``source``.
    """
    if not source or not target:
        raise InvalidRequest("source and target endpoint ids are required")
    if source == target:
        raise InvalidRequest("an edge cannot connect an endpoint to itself")
    if declared_by != "user":
        raise InvalidRequest("T4 only declares user edges")
    try:
        relation_type = RelationType(relation)
    except ValueError as exc:
        raise InvalidRequest(f"unknown relation {relation!r}") from exc

    at = _now(service)
    repo = service._topo
    all_rows = repo.edges()
    base_id = _edge_id(relation_type.value, source, target)

    # Close any still-valid row for the same logical edge instead of deleting it.
    prior = _in_force_row(all_rows, relation=relation_type.value, source=source, target=target)
    if prior is not None:
        closed = _edge_row(prior)
        closed["valid_until"] = at
        repo.upsert_edge(TopologyEdgeV3(**closed))

    # A fresh declaration gets a fresh row id: the base id for the first one,
    # a revision-suffixed id thereafter.  This keeps the old row as history.
    family = [
        r
        for r in all_rows
        if r["edge_id"] == base_id or r["edge_id"].startswith(base_id + "-r")
    ]
    edge_id = base_id if not family else f"{base_id}-r{len(family) + 1}"

    new_edge = TopologyEdgeV3(
        edge_id=edge_id,
        relation=relation_type,
        source_endpoint_id=source,
        target_endpoint_id=target,
        lifecycle=TopologyEdgeState.STRUCTURAL,
        declared_by="user",
        evidence=EdgeEvidence(),
        valid_from=at,
        pinned=False,
        beta=1.0 if relation_type == RelationType.CONTAINS else None,
        beta_basis="unity" if relation_type == RelationType.CONTAINS else None,
    )
    # T1 validation: a self edge or a cycle is rejected before any write.  The
    # closed prior row has valid_until <= at, so T1's validity filter ignores it
    # and only the new declaration is structural.
    proposed = [e for e in _active_edges(service) if e.edge_id != (prior or {}).get("edge_id")]
    proposed.append(new_edge)
    graph = TopologyGraph.from_edges(proposed, at=at)
    if not graph.is_consistent():
        raise InvalidRequest("; ".join(graph.validate()))

    event = ConfigurationEvent(
        event_id=f"evt-declare-{edge_id}",
        kind="circuit_reconfiguration",
        detection="declared",
        status="confirmed",
        affected_endpoint_ids=[source, target],
        affected_edge_ids=[edge_id],
        created_at=at,
    )
    version = _propose_and_promote(service, proposed, event, "user declaration")
    return {"version_id": version, "event_id": event.event_id, "edge_id": edge_id}


def _set_edge_authority(service: Any, edge_id: str, *, pin: bool) -> dict[str, Any]:
    """Take user authority over an inferred edge (pin) or reject it.

    Both operations record a DECLARED configuration event and promote a version
    carrying the resulting edge set.  A rejection closes the edge with
    ``valid_until`` and moves it to REJECTED; a pin flips ``pinned`` and keeps it
    STRUCTURAL.  T1's override rule makes a pinned/rejected user edge survive a
    later inference re-run (DEC-10).
    """
    at = _now(service)
    repo = service._topo
    history = repo.edge_history(edge_id)
    if not history:
        raise NotFound(f"no edge {edge_id!r}")
    current = _edge_row(history[-1])
    edge = TopologyEdgeV3(**current)

    if pin:
        updated = edge.model_copy(update={"pinned": True, "lifecycle": TopologyEdgeState.STRUCTURAL})
    else:
        # Reject moves the edge to REJECTED and closes its validity interval.
        if current.get("valid_until") is None:
            current["valid_until"] = at
        updated = edge.model_copy(
            update={"valid_until": at, "lifecycle": TopologyEdgeState.REJECTED}
        )
        repo.upsert_edge(updated)

    if pin:
        repo.upsert_edge(updated)

    event = ConfigurationEvent(
        event_id=f"evt-{'pin' if pin else 'reject'}-{edge_id}",
        kind="circuit_reconfiguration",
        detection="declared",
        status="confirmed",
        affected_endpoint_ids=[edge.source_endpoint_id, edge.target_endpoint_id],
        affected_edge_ids=[edge_id],
        created_at=at,
    )
    edges = [e for e in _active_edges(service) if e.edge_id != edge_id] + [updated]
    version = _propose_and_promote(
        service, edges, event, "user pin" if pin else "user reject"
    )
    return {"version_id": version, "event_id": event.event_id, "edge_id": edge_id}


def pin_edge(service: Any, edge_id: str) -> dict[str, Any]:
    return _set_edge_authority(service, edge_id, pin=True)


def reject_edge(service: Any, edge_id: str) -> dict[str, Any]:
    return _set_edge_authority(service, edge_id, pin=False)


def _effective_parents(rows: Sequence[dict[str, Any]]) -> dict[str, tuple[str, dict[str, Any]]]:
    """One effective parent per child: user authority first, then STRUCTURAL.

    Only in-force CONTAINS rows participate.  A user/pinned row outranks an
    inferred one for the same child; ties break on the latest ``valid_from``
    then the edge id.  Used for the cycle guard in :func:`move_circuit`.
    """
    by_child: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        if _value(row.get("relation")) != RelationType.CONTAINS.value:
            continue
        if row.get("valid_until") is not None:
            continue
        if _value(row.get("lifecycle")) in ("rejected", "retired"):
            continue
        child = str(row["target_endpoint_id"])
        by_child.setdefault(child, []).append(row)

    def rank(row: dict[str, Any]) -> tuple[int, str, str]:
        user = 0 if row.get("declared_by") == "user" or row.get("pinned") else 1
        valid_from = str(row.get("valid_from") or "")
        return (user, valid_from, str(row["edge_id"]))

    return {
        child: (str(best["source_endpoint_id"]), best)
        for child, options in by_child.items()
        for best in [max(options, key=rank)]
    }


def move_circuit(service: Any, child: str, parent: str | None) -> dict[str, Any]:
    """Move a circuit under ``parent`` (or to the top level when ``None``).

    A user declaration is authoritative (DEC-10, ADR-0046): other in-force
    parent edges are closed (user) or rejected (inferred) so inference cannot
    re-promote them, and a pinned user CONTAINS edge is declared for the new
    parent.  One ``ConfigurationEvent`` is recorded and one version promoted.
    Nothing touches power models or mapping edges, and the live inference ledger
    is never mutated — the display overlay reads the persisted rows.
    """
    endpoints = {str(e["endpoint_id"]) for e in service._endpoints.endpoints()}
    if child not in endpoints:
        raise NotFound(f"no endpoint {child!r}")
    if parent is not None:
        if parent not in endpoints:
            raise NotFound(f"no endpoint {parent!r}")
        if parent == child:
            raise InvalidRequest("a circuit cannot be its own parent")

    at = _now(service)
    repo = service._topo
    all_rows = repo.edges()

    # Cycle guard first: walk the would-be parent chain of ``parent`` over the
    # effective structure.  Refuse before any write when it reaches ``child``.
    if parent is not None:
        effective = _effective_parents(all_rows)
        # The new edge replaces child's own parent; exclude it from the chain.
        effective.pop(child, None)
        effective[child] = (parent, {})
        seen: set[str] = set()
        cursor: str | None = parent
        while cursor is not None and cursor not in seen:
            if cursor == child:
                raise InvalidRequest(f"moving {child} under {parent} would create a cycle")
            seen.add(cursor)
            cursor = effective.get(cursor, (None, {}))[0]

    # Close or reject every other in-force CONTAINS edge targeting the child.
    closed_edge_ids: list[str] = []
    to_write: list[TopologyEdgeV3] = []
    for row in all_rows:
        if _value(row.get("relation")) != RelationType.CONTAINS.value:
            continue
        if str(row.get("target_endpoint_id")) != child:
            continue
        if row.get("valid_until") is not None:
            continue
        if _value(row.get("lifecycle")) in ("rejected", "retired"):
            continue
        if str(row.get("source_endpoint_id")) == parent:
            continue
        updated = _edge_row(row)
        if row.get("declared_by") == "user":
            updated["valid_until"] = at
        else:
            updated["valid_until"] = at
            updated["lifecycle"] = TopologyEdgeState.REJECTED.value
        to_write.append(TopologyEdgeV3(**updated))
        closed_edge_ids.append(str(row["edge_id"]))

    # Declare a pinned user edge for a new parent unless one is already in force.
    edge_id: str | None = None
    new_edge: TopologyEdgeV3 | None = None
    if parent is not None:
        existing = _in_force_row(
            all_rows, relation=RelationType.CONTAINS.value, source=parent, target=child
        )
        if existing is not None and existing.get("declared_by") == "user":
            edge_id = str(existing["edge_id"])
        else:
            base_id = _edge_id(RelationType.CONTAINS.value, parent, child)
            family = [
                r for r in all_rows
                if str(r["edge_id"]) == base_id or str(r["edge_id"]).startswith(base_id + "-r")
            ]
            edge_id = base_id if not family else f"{base_id}-r{len(family) + 1}"
            new_edge = TopologyEdgeV3(
                edge_id=edge_id,
                relation=RelationType.CONTAINS,
                source_endpoint_id=parent,
                target_endpoint_id=child,
                lifecycle=TopologyEdgeState.STRUCTURAL,
                declared_by="user",
                evidence=EdgeEvidence(),
                valid_from=at,
                pinned=True,
                beta=1.0,
                beta_basis="unity",
            )
            to_write.append(new_edge)

    # No-op: the child already has exactly the requested user parent and there
    # is nothing else to close or reject.  Return 200 without a new version.
    if not to_write:
        return {
            "version_id": str(service.current().topology_version_id),
            "event_id": None,
            "child": child,
            "parent": parent,
            "edge_id": edge_id,
            "closed_edge_ids": [],
        }

    # T1 validation before the event-sourced writes.  Cycle problems are already
    # rejected explicitly above; any other inconsistency is a 400 too.
    active = [e for e in _active_edges(service) if e.edge_id not in closed_edge_ids]
    if new_edge is not None:
        active.append(new_edge)
    graph = TopologyGraph.from_edges(active, at=at)
    if not graph.is_consistent():
        raise InvalidRequest("; ".join(graph.validate()))

    for edge in to_write:
        repo.upsert_edge(edge)

    version = service.current().topology_version_id
    event = ConfigurationEvent(
        event_id=f"evt-move-{child}-{int(at.timestamp())}",
        kind="circuit_reconfiguration",
        detection="declared",
        status="confirmed",
        affected_endpoint_ids=[child] + ([parent] if parent else []) + [
            str(r.get("source_endpoint_id")) for r in all_rows
            if str(r.get("edge_id")) in closed_edge_ids
        ],
        affected_edge_ids=closed_edge_ids + ([edge_id] if edge_id else []),
        created_at=at,
    )
    proposed = [e for e in _active_edges(service) if e.edge_id not in closed_edge_ids]
    if new_edge is not None:
        proposed.append(new_edge)
    version = _propose_and_promote(service, proposed, event, "user move")
    return {
        "version_id": version,
        "event_id": event.event_id,
        "child": child,
        "parent": parent,
        "edge_id": edge_id,
        "closed_edge_ids": closed_edge_ids,
    }


def _display_node_dict(node: DisplayNode) -> dict[str, Any]:
    return {
        "label": node.label,
        "level": node.level,
        "kind": node.kind,
        "reader_id": node.reader_id,
        "children": [_display_node_dict(child) for child in node.children],
    }


def with_placements(
    result: dict[str, Any],
    ledger: Any,
    db: Any = None,
    disabled: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """E6 §1: add each reader's placement to the v3 payload.

    Placement is display/diagnostic only; the active version's edges and the
    primary display tree are unchanged.  A caller can build the panel hierarchy
    from ``placements`` while still seeing which links are structural (the
    version edges' ``in_version`` / ``lifecycle`` fields).  Persisted user
    declarations are overlaid so ``/topology/v3`` agrees with ``/topology/tree``
    (ADR-0046).
    """
    report = getattr(ledger, "placements", None) if ledger is not None else None
    if report is None:
        return result
    try:
        report = apply_user_placements(
            report, [TopologyEdgeV3(**_edge_row(row)) for row in _contains_rows(db)]
        )
    except Exception:  # noqa: BLE001 - degraded read, never a 500
        log.debug("user placement overlay unavailable for /topology/v3", exc_info=True)
    report = exclude_readers(report, disabled)
    result["placements"] = report.as_dict()
    return result


# Lifecycles that are surfaced as inference suggestions when they are stored
# but not yet part of the active version.  CANDIDATE is deliberately excluded:
# one event never promotes an edge past CANDIDATE (HB §4.2/§4.3, DEC-10), so a
# single-support pair is raw ledger noise until the caller opts in with
# ``?lifecycles=candidate``.
_SUGGESTION_LIFECYCLES = frozenset(
    {
        TopologyEdgeState.PROVISIONAL.value,
        TopologyEdgeState.STRUCTURAL.value,
        TopologyEdgeState.CONFLICTED.value,
    }
)
_SUMMARY_LIFECYCLES = (
    TopologyEdgeState.CANDIDATE.value,
    TopologyEdgeState.PROVISIONAL.value,
    TopologyEdgeState.STRUCTURAL.value,
    TopologyEdgeState.CONFLICTED.value,
)


def _evidence_counts(edge: TopologyEdgeV3) -> dict[str, int]:
    """support/conflict/independent-cause counts from a stored edge's evidence.

    ``upsert_edge`` serialises :class:`EdgeEvidence` into the row's
    ``evidence_json``; ``_edge_row`` decodes it back onto the contract model, so
    reading it here is pure and needs no extra storage query.
    """
    evidence = edge.evidence
    return {
        "support": int(evidence.support),
        "conflict": int(evidence.conflict),
        "independent_causes": int(evidence.independent_causes),
    }


def _discovery_summary(stored_inferred: Sequence[TopologyEdgeV3]) -> dict[str, Any]:
    """Counts by lifecycle and the top candidate/provisional pairs by support.

    The thresholds are reported from the engine's own normative constants so a
    caller can see what is still needed to move a pair to PROVISIONAL or
    STRUCTURAL.  Nothing here writes or promotes an edge.
    """
    from ..electrical.topology_inference import (
        MIN_INDEPENDENT_CAUSES,
        MIN_SUPPORT_PROVISIONAL,
        MIN_SUPPORT_STRUCTURAL,
    )

    by_lifecycle = {name: 0 for name in _SUMMARY_LIFECYCLES}
    pairs: list[dict[str, Any]] = []
    for edge in stored_inferred:
        lifecycle = _value(edge.lifecycle)
        if lifecycle in by_lifecycle:
            by_lifecycle[lifecycle] += 1
        if lifecycle not in (
            TopologyEdgeState.CANDIDATE.value,
            TopologyEdgeState.PROVISIONAL.value,
        ):
            continue
        counts = _evidence_counts(edge)
        support = counts["support"]
        independent = counts["independent_causes"]
        pairs.append(
            {
                "edge_id": edge.edge_id,
                "source_endpoint_id": edge.source_endpoint_id,
                "target_endpoint_id": edge.target_endpoint_id,
                "lifecycle": lifecycle,
                "declared_by": edge.declared_by,
                **counts,
                "needed": {
                    "provisional": {
                        "support": max(0, MIN_SUPPORT_PROVISIONAL - support),
                        "independent_causes": max(0, MIN_INDEPENDENT_CAUSES - independent),
                    },
                    "structural": {
                        "support": max(0, MIN_SUPPORT_STRUCTURAL - support),
                        "independent_causes": max(0, MIN_INDEPENDENT_CAUSES - independent),
                    },
                },
            }
        )
    pairs.sort(key=lambda pair: (-pair["support"], pair["edge_id"]))
    return {
        "counts": by_lifecycle,
        "top_pairs": pairs[:5],
        "thresholds": {
            "MIN_SUPPORT_PROVISIONAL": MIN_SUPPORT_PROVISIONAL,
            "MIN_INDEPENDENT_CAUSES": MIN_INDEPENDENT_CAUSES,
            "MIN_SUPPORT_STRUCTURAL": MIN_SUPPORT_STRUCTURAL,
        },
    }


def topology_v3(
    service: Any,
    *,
    lifecycles: Sequence[str] | None = None,
    leg_unidentified: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """The active version, its edges, inference suggestions and a discovery summary.

    The active version's edges are returned unchanged (each with
    ``in_version: true``).  Stored inferred edges that are *not* referenced by
    the active version and whose lifecycle is PROVISIONAL, STRUCTURAL or
    CONFLICTED are appended as soft suggestions with ``in_version: false`` —
    this read never promotes them into a version.  A single-event CANDIDATE pair
    is hidden unless the caller passes ``lifecycles`` containing ``candidate``
    (HB §4.3, DEC-10).  ``discovery`` summarises all stored inferred pairs so
    the panel can show that discovery is working before any suggestion exists.
    """
    vid = service.current().topology_version_id
    repo = service._topo
    active = repo.active_version() or {}
    # dev.69 item 460: a pinned version owns its edges; the live table is only
    # a fallback for versions created before pinning (or without a capture).
    pinned = snapshot_from_version_row(active) if isinstance(active, Mapping) else None
    if pinned is None:
        pinned = snapshot_from_repo(repo, vid)
    if pinned is not None:
        version_edges = edges_from_snapshot(pinned)
    else:
        version_edges = [TopologyEdgeV3(**_edge_row(row)) for row in repo.edges(vid)]
    version_ids = {e.edge_id for e in version_edges}
    wanted = {_value(item) for item in lifecycles} if lifecycles else None

    # Version edges keep their existing lifecycle filter semantics.
    shown_version = version_edges
    if wanted is not None:
        shown_version = [e for e in shown_version if _value(e.lifecycle) in wanted]
    output_edges = [
        _edge_dict(e, in_version=True, leg_unidentified=leg_unidentified)
        for e in shown_version
    ]

    # Stored inferred edges outside the active version.  All of the repo read;
    # only PROVISIONAL+ pairs are suggestions by default, CANDIDATE only on
    # explicit opt-in.  A lifecycle filter, when given, is applied to them too.
    stored_inferred = [
        TopologyEdgeV3(**_edge_row(row))
        for row in repo.edges()
        if row.get("declared_by") == "inference" and row.get("edge_id") not in version_ids
    ]
    # The discovery summary covers every stored inferred pair, including those
    # already promoted into the active version: a structural edge inferred by
    # T5 is the strongest discovery result, not something outside discovery.
    # Version membership is by edge id, so each row is counted at most once.
    inferred_for_summary = [
        TopologyEdgeV3(**_edge_row(row))
        for row in repo.edges()
        if row.get("declared_by") == "inference"
    ]
    eligible = set(_SUGGESTION_LIFECYCLES)
    if wanted is not None and "candidate" in wanted:
        eligible = eligible | {TopologyEdgeState.CANDIDATE.value}
    for edge in stored_inferred:
        lifecycle = _value(edge.lifecycle)
        if lifecycle not in eligible:
            continue
        if wanted is not None and lifecycle not in wanted:
            continue
        output_edges.append(
            _edge_dict(edge, in_version=False, leg_unidentified=leg_unidentified)
        )

    if pinned is not None:
        graph = TopologyGraph.from_edges(
            version_edges, endpoints_from_repo(service._endpoints), at=_now(service)
        )
    else:
        graph = _topology_graph(service, vid)
    payload: dict[str, Any] = {
        "version_id": vid,
        "version": active.get("number"),
        "status": active.get("status"),
        "edges": output_edges,
        "primary_display_tree": [_display_node_dict(n) for n in graph.primary_display_tree()],
        "discovery": _discovery_summary(inferred_for_summary),
    }
    if pinned is None:
        # HB §18 / dev.69 item 460: an unpinned (legacy) version is served from
        # the live rows and is labelled so the panel/caller knows it can move.
        payload["live_diagnostics"] = True
    return payload


def with_evidence_detail(
    result: dict[str, Any],
    ledger: Any,
    duplicates: Mapping[tuple[str, str], Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """E4 §2 / E6 §4: attach cached pair statistics to each edge row.

    ``evidence_detail`` is a diagnostics-only dict in the API payload: lift,
    match, mirror, containment violations and set-KCL for a CONTAINS edge, and
    the fitted slope/offset/correlation for an inferred SAME_CONDUCTOR edge
    (E6 §4 requires the affine fit on the edge).  The values come from the pair
    and duplicate analyses computed once per aligned rebuild, so this read is a
    cache lookup, never a fresh series computation.
    """
    fits = duplicates or {}
    for row in result.get("edges", ()):
        if row.get("relation") != RelationType.SAME_CONDUCTOR.value:
            continue
        source, target = row.get("source_endpoint_id"), row.get("target_endpoint_id")
        fit = fits.get((source, target)) or fits.get((target, source))
        if fit is not None:
            row["evidence_detail"] = dict(fit)
    pairs = getattr(ledger, "pairs", None)
    if pairs is None or not hasattr(pairs, "edge_details"):
        return result
    pairs_on = [
        (row.get("source_endpoint_id"), row.get("target_endpoint_id"))
        for row in result.get("edges", ())
        if row.get("relation") == RelationType.CONTAINS.value
    ]
    details: dict[tuple[str, str], dict[str, Any]] = pairs.edge_details(pairs_on)
    pairs.with_kcl_details(details)
    for row in result.get("edges", ()):
        if row.get("relation") != RelationType.CONTAINS.value:
            continue
        detail = details.get((row.get("source_endpoint_id"), row.get("target_endpoint_id")))
        if detail is not None:
            row["evidence_detail"] = detail
    return result


def with_edge_health(result: dict[str, Any], book: Any) -> dict[str, Any]:
    """Add ``health`` (M3 ``as_dict`` minus parent/child) to CONTAINS edge rows.

    Every STRUCTURAL CONTAINS row carries ``health``: an edge with no decisive
    verdict yet (its child has not stepped since it was confirmed -- live, a
    hot tub is off 97 % of the time, and a busy main often reads a child's step
    as neutral) shows an empty window with status ``unknown`` instead of no
    field at all.  Other lifecycles carry it only when the book has an entry.
    """
    from ..electrical.topology_health import EdgeHealth

    entries = getattr(book, "entries", None) or {}
    for row in result.get("edges", ()):
        if row.get("relation") != RelationType.CONTAINS.value:
            continue
        parent, child = row.get("source_endpoint_id"), row.get("target_endpoint_id")
        entry = entries.get((parent, child))
        if entry is None:
            if row.get("lifecycle") not in (TopologyEdgeState.STRUCTURAL.value, "confirmed") or not parent or not child:
                continue
            entry = EdgeHealth(parent=str(parent), child=str(child))
        health = entry.as_dict()
        health.pop("parent", None)
        health.pop("child", None)
        row["health"] = health
    return result


def topology_versions(service: Any, version_id: str | None = None) -> Any:
    """The version history, or one version when ``version_id`` is given.

    dev.71 item 469: each row carries ``live_diagnostics`` — true when the row
    has no pinned snapshot (legacy/unpinned), consistent with ``/topology/v3``
    and ``/topology/tree``.
    """
    from ..versioning.topology_pin import snapshot_from_version_row

    def _with_flag(row: Mapping[str, Any]) -> dict[str, Any]:
        out = dict(row)
        out["live_diagnostics"] = snapshot_from_version_row(row) is None
        return out

    rows = service._topo.versions()
    if version_id is not None:
        for row in rows:
            if row["version_id"] == version_id:
                return _with_flag(row)
        raise NotFound(f"no topology version {version_id!r}")
    return [_with_flag(row) for row in rows]


def edit_endpoint_config(
    service: Any,
    endpoint_id: str,
    changes: Mapping[str, Any],
) -> dict[str, Any]:
    """Append an EndpointConfigRevision and record a DECLARED configuration event.

    Phase, polarity, multiplier and the optional companion entity ids
    (ADR-0044) may be edited here.  The old revision's
    ``valid_until`` is closed at the injected clock, a new revision with the next
    number is appended, and a DECLARED ``calibration_change`` event is recorded.
    Nothing rewrites an existing revision or an old sample: the revision stores
    its own ``calibration_version`` and time range, so historical readings keep
    resolving with the factor that was true when they were taken (DEF-06).
    """
    allowed = {
        "phase", "polarity", "multiplier",
        "voltage_entity_id", "current_entity_id", "power_factor_entity_id",
    }
    unknown = set(changes) - allowed
    if unknown:
        raise InvalidRequest(f"unsupported endpoint config fields: {sorted(unknown)}")
    if not changes:
        raise InvalidRequest("at least one endpoint config field is required")

    at = _now(service)
    repo = service._endpoints
    revisions = repo.revisions(endpoint_id)
    if not revisions:
        raise NotFound(f"no endpoint {endpoint_id!r}")
    previous = max(revisions, key=lambda r: int(r["revision"]))
    number = int(previous["revision"]) + 1

    if "multiplier" in changes:
        try:
            multiplier = float(changes["multiplier"])
        except (TypeError, ValueError) as exc:
            raise InvalidRequest("multiplier must be a number") from exc
        if not math.isfinite(multiplier) or multiplier == 0:
            raise InvalidRequest("multiplier must be finite and non-zero")
    else:
        multiplier = float(previous["multiplier"])

    phase = changes.get("phase", previous.get("phase") or "unknown")
    polarity = changes.get("polarity", previous.get("polarity") or "normal")
    if phase not in {"l1", "l2", "both", "unknown"}:
        raise InvalidRequest(f"unknown phase {phase!r}")
    if polarity not in {"normal", "inverted"}:
        raise InvalidRequest(f"unknown polarity {polarity!r}")

    # Revisions are append-only: never rewrite the previous row.  Its
    # ``valid_until`` (if any) was fixed when it was created; the new revision
    # begins now and is selected by ``endpoint_revision_at`` for later samples.
    revision = EndpointConfigRevision(
        endpoint_id=endpoint_id,
        revision=number,
        valid_from=at,
        phase=phase,
        leg=previous.get("leg"),
        voltage_reference_v=previous.get("voltage_reference_v"),
        polarity=polarity,
        multiplier=multiplier,
        calibration_version=f"{endpoint_id}-rev{number}",
        measurement_type=previous.get("measurement_type") or "instantaneous",
        measurement_window_ms=previous.get("measurement_window_ms"),
        expected_interval_s=previous.get("expected_interval_s"),
        resolution_w=previous.get("resolution_w"),
        voltage_entity_id=changes.get("voltage_entity_id", previous.get("voltage_entity_id")),
        current_entity_id=changes.get("current_entity_id", previous.get("current_entity_id")),
        power_factor_entity_id=changes.get(
            "power_factor_entity_id", previous.get("power_factor_entity_id")
        ),
        declared_by="user",
    )
    repo.append_endpoint_revision(revision)
    service.record_configuration_event(
        ConfigurationEvent(
            event_id=f"evt-calibration-{endpoint_id}-rev{number}",
            kind="calibration_change",
            detection="declared",
            status="confirmed",
            affected_endpoint_ids=[endpoint_id],
            created_at=at,
        )
    )
    return {
        "endpoint_id": endpoint_id,
        "revision": number,
        "revision_row": revision.model_dump(mode="json"),
    }


class TopologyApiMixin:
    """Behaviour for one responsibility of :class:`EngineCore`."""

    # -- v3 event-sourced topology service --------------------------------- #

    def _v3_topology_service(self) -> TopologyService:
        """Build the v3 service from the engine's injected dependencies.

        Cached on the core so repeated calls share the VersionService's frozen
        views and activation timestamps.  Production code composes real D1/S13/
        S14 dependencies; ``runtime.fakes`` is never referenced here.
        """
        cached = getattr(self, "_topology_v3_service", None)
        if cached is not None:
            return cached
        from ..versioning import VersionService

        versions = getattr(self, "version_service", None)
        if versions is None:
            from ..contracts import model_set_id

            registry = getattr(self, "model_registry", None)
            model_set = "mset-engine"
            active = getattr(registry, "active_version_ids", None)
            if callable(active):
                model_set = model_set_id(active())
            versions = VersionService(
                topology_repo=self.db.repos.topology_v3,
                mapping_repo=self.db.repos.mapping,
                clock=self._clock,
                model_set_id=model_set,
            )
            self.version_service = versions
        from ..versioning.topology_pin import bind_snapshot_provider

        bind_snapshot_provider(versions, self._topology_snapshot_provider)
        service = TopologyService(
            versions=versions,
            topology_repo=self.db.repos.topology_v3,
            endpoints_repo=self.db.repos.entities,
            clock=self._clock,
        )
        self._topology_v3_service = service
        return service

    def _topology_snapshot_provider(
        self, edges: Sequence[TopologyEdgeV3]
    ) -> dict[str, Any] | None:
        """Capture one version's facts from the live ledger at creation (item 460)."""
        return _snapshot_payload(
            edges,
            ledger=getattr(self, "topology_inference", None),
            duplicates=getattr(self, "_t5_inferred_duplicate_details", None),
        )

    def _active_topology_snapshot(self) -> dict[str, Any] | None:
        """The active topology version's pinned snapshot, or ``None`` (live)."""
        repo = getattr(getattr(self, "db", None), "repos", None)
        repo = getattr(repo, "topology_v3", None)
        return active_snapshot_from_repo(repo)

    def _topology_health_rows(self) -> list[dict[str, Any]]:
        """The persisted rows of the active topology version.

        A pinned version owns its rows (item 460); an unpinned/legacy version
        falls back to the mutable table.
        """
        repos = self.db.repos
        pinned = active_snapshot_from_repo(repos.topology_v3)
        if pinned is not None:
            return [
                {
                    "edge_id": edge.edge_id,
                    "relation": _value(edge.relation),
                    "source_endpoint_id": edge.source_endpoint_id,
                    "target_endpoint_id": edge.target_endpoint_id,
                    "lifecycle": _value(edge.lifecycle),
                    "pinned": edge.pinned,
                    # The evidence model already holds the sanitised values.
                    "evidence_json": edge.evidence.model_dump(mode="json"),
                }
                for edge in edges_from_snapshot(pinned)
            ]
        active = repos.topology_v3.active_version()
        version_id = str(active.get("version_id") or "") if active is not None else ""
        return repos.topology_v3.edges(version_id) if version_id else []

    def topology_v3(self, *, lifecycles: Sequence[str] | None = None) -> dict[str, Any]:
        """The active version, its edges (all lifecycles) and the primary tree.

        CONTAINS rows with an edge-health record (topology linking v2, M3) gain
        ``health``: the rolling verdict window, its timestamps and status.
        Inferred SAME_CONDUCTOR rows carry the detector's fitted slope/offset/
        correlation in ``evidence_detail`` (E6 §4).

        dev.69 item 460: a version created with a pinned snapshot owns its edge
        facts and placements, so two reads under one version agree across a
        warm/cold ledger and live fold rewrites.  Only out-of-version
        suggestions, the disabled-sensor filter and persisted user placements
        stay live.  Legacy unpinned versions read live and are labelled
        ``live_diagnostics: true``.
        """
        pinned = self._active_topology_snapshot()
        if pinned is None:
            result = self._v3_topology_service().topology(
                lifecycles=lifecycles,
                leg_unidentified=getattr(self.topology_inference, "leg_unidentified", frozenset())
                if getattr(self, "topology_inference", None) is not None
                else frozenset(),
            )
            ledger = getattr(self, "topology_inference", None)
            book = getattr(ledger, "health", None)
            duplicates = getattr(self, "_t5_inferred_duplicate_details", None)
            return with_placements(
                with_edge_health(with_evidence_detail(result, ledger, duplicates), book),
                ledger,
                self.db,
                getattr(getattr(self, "disabled_sensors", None), "endpoint_ids", frozenset()),
            )
        ledger = getattr(self, "topology_inference", None)
        # Out-of-version suggestions stay live, so they see the live leg index;
        # with_pinned_edges replaces it on the version's own rows.
        result = self._v3_topology_service().topology(
            lifecycles=lifecycles,
            leg_unidentified=getattr(ledger, "leg_unidentified", frozenset())
            if ledger is not None
            else frozenset(),
        )
        duplicates = getattr(self, "_t5_inferred_duplicate_details", None)
        with_evidence_detail(result, ledger, duplicates)
        with_pinned_edges(result, pinned)
        return with_pinned_placements(
            result,
            pinned,
            self.db,
            getattr(getattr(self, "disabled_sensors", None), "endpoint_ids", frozenset()),
            ledger=ledger,
        )

    def topology_versions(self, version_id: str | None = None) -> Any:
        return self._v3_topology_service().versions_history(version_id)

    def declare_topology_edge(
        self, *, relation: str, source: str, target: str, declared_by: str = "user"
    ) -> dict[str, Any]:
        """Declare a user edge.  A SAME_CONDUCTOR edge is stored canonical ->
        alias (source = canonical conductor, target = alias); legacy
        ``alias_of_ct_id`` rows are normalised at read time."""
        result = self._v3_topology_service().declared_edge(
            relation=relation, source=source, target=target, declared_by=declared_by
        )
        # A declaration carries user authority over the live ledger too: an
        # inferred SAME_CONDUCTOR row for the same pair must be retired in
        # memory as well as in the store, and the declared alias constraints
        # must be visible at the next fold.  The cached constraint snapshot is
        # keyed on the active version id, so the promotion refreshes it.
        self._sync_declared_ledger_authority(result, relation=relation, source=source, target=target)
        return result

    def _sync_declared_ledger_authority(
        self,
        result: Mapping[str, Any],
        *,
        relation: str,
        source: str,
        target: str,
    ) -> None:
        """Adopt a user declaration in the live ledger (ADR-0046, E6 §4).

        "A declaration always wins": an inferred SAME_CONDUCTOR edge for the
        declared pair is redundant once the installer declared it.  If the
        ledger already holds that edge, retire it with ``valid_until=at`` so
        the next fold cannot keep scoring it as a competing duplicate.  The
        declared version's aliases take effect immediately, so the cached
        constraint snapshot is dropped as well.
        """
        try:
            declared = str(result.get("edge_id") or "")
            at = self._clock()
            self._sync_ledger_authority([declared] if declared else [])
            ledger = getattr(self, "topology_inference", None)
            if ledger is None:
                return
            updates = []
            pair = frozenset((source, target))
            if relation in ("same_conductor", "paired_leg"):
                for edge in getattr(ledger, "edges", ()):
                    rel = str(getattr(edge.relation, "value", edge.relation))
                    state = str(getattr(edge.lifecycle, "value", edge.lifecycle))
                    if (
                        rel == "same_conductor"
                        and str(getattr(edge, "declared_by", "")) == "inference"
                        and not edge.pinned
                        and state not in ("retired", "rejected")
                        and frozenset((edge.source_endpoint_id, edge.target_endpoint_id)) == pair
                    ):
                        updates.append(
                            edge.model_copy(
                                update={
                                    "lifecycle": TopologyEdgeState.RETIRED,
                                    "valid_until": at,
                                }
                            )
                        )
            if updates:
                self.topology_inference = ledger.with_user_authority(updates)
            self._declared_constraints_cache = None
        except Exception:  # noqa: BLE001 - degraded, never a crash
            log.warning("live topology ledger not updated after declaration", exc_info=True)

    def pin_topology_edge(self, edge_id: str) -> dict[str, Any]:
        result = self._v3_topology_service().pin(edge_id)
        self._sync_ledger_authority([edge_id])
        return result

    def reject_topology_edge(self, edge_id: str) -> dict[str, Any]:
        result = self._v3_topology_service().reject(edge_id)
        self._sync_ledger_authority([edge_id])
        return result

    def move_circuit(self, reader_id: str, parent: str | None) -> dict[str, Any]:
        """Move a circuit under a new parent (or to the top level)."""
        result = self._v3_topology_service().move(reader_id, parent)
        self._sync_ledger_authority(result.get("closed_edge_ids") or ())
        return result

    def _sync_ledger_authority(self, edge_ids: Sequence[str]) -> None:
        """Push user-rejected/closed rows into the live ledger (ADR-0046).

        Without this the ledger's in-memory copy of a rejected inferred edge is
        re-persisted by the next fold and the user's correction reverts.  Best
        effort: a failure leaves the persisted decision in place and is logged.
        """
        ledger = getattr(self, "topology_inference", None)
        if ledger is None or not edge_ids:
            return
        try:
            repo = self.db.repos.topology_v3
            updates = []
            for edge_id in edge_ids:
                history = repo.edge_history(edge_id)
                if history:
                    updates.append(TopologyEdgeV3(**_edge_row(history[-1])))
            self.topology_inference = ledger.with_user_authority(updates)
        except Exception:  # noqa: BLE001 - degraded, never a crash
            log.warning("live topology ledger not updated after user decision", exc_info=True)

    def edit_endpoint_config(self, endpoint_id: str, changes: Mapping[str, Any]) -> dict[str, Any]:
        return self._v3_topology_service().edit_config(endpoint_id, changes)

    def _topology_health(self) -> dict[str, Any]:
        """Topology presence for ``/health``; no measurement endpoint is not healthy.

        ``configured`` means at least one v3 :class:`MeasurementEndpoint` exists:
        a fresh install with none answers every probe and infers nothing, so it
        must not report ``ok``.  ADR-0043 removes topology confirmation: the
        payload reports ``state`` (``structural`` / ``candidate``), the count of
        ``structural_edges`` and each edge's ``state``, ``strength`` and
        ``conflict_ratio`` so a pinned edge's disagreement stays visible.
        """
        repos = self.db.repos
        try:
            endpoints = repos.entities.endpoints()
        except Exception:  # noqa: BLE001 - health must never fail
            endpoints = []
        if not endpoints:
            return {
                "configured": False,
                "reason": self.topology_bootstrap_error or "no measurement endpoints configured",
            }
        version_id: str | None = None
        rows: list[dict[str, Any]] = []
        pinned = active_snapshot_from_repo(repos.topology_v3)
        try:
            active = repos.topology_v3.active_version()
            if active is not None:
                version_id = str(active.get("version_id") or "") or None
                if pinned is not None:
                    rows = self._topology_health_rows()
                else:
                    rows = repos.topology_v3.edges(version_id) if version_id else []
        except Exception:  # noqa: BLE001 - health must never fail
            rows = []
        edges: list[dict[str, Any]] = []
        structural_edges = 0
        ledger = getattr(self, "topology_inference", None)
        if pinned is not None:
            leg_unidentified = _pinned_leg_unidentified(pinned)
            pinned_details = _pinned_evidence_details(pinned)
        else:
            leg_unidentified = (
                getattr(ledger, "leg_unidentified", frozenset()) if ledger else frozenset()
            )
            pinned_details = {}
        duplicates = getattr(self, "_t5_inferred_duplicate_details", None) or {}
        pairs = getattr(ledger, "pairs", None)
        details: dict[tuple[str, str], dict[str, Any]] = {}
        if pairs is not None and hasattr(pairs, "edge_details"):
            pairs_on = [
                (row.get("source_endpoint_id"), row.get("target_endpoint_id"))
                for row in rows
                if str(row.get("relation")) == RelationType.CONTAINS.value
            ]
            details = pairs.edge_details(pairs_on)
            pairs.with_kcl_details(details)
        for edge in rows:
            lifecycle = str(_value(edge.get("lifecycle")))
            # Raw repository rows key the blob as ``evidence_json``; normalise
            # it through the same sanitising decoder every other stored-row
            # read uses (legacy keys and corrupt JSON degrade to no evidence).
            evidence = edge_evidence_payload(edge.get("evidence", edge.get("evidence_json", {})))
            sw, ratio = _edge_strength_ratio(evidence)
            is_structural = (
                lifecycle == TopologyEdgeState.STRUCTURAL.value or bool(edge.get("pinned"))
            )
            structural_edges += int(is_structural)
            relation = str(edge.get("relation"))
            source = edge.get("source_endpoint_id")
            target = edge.get("target_endpoint_id")
            if pinned is not None:
                detail = pinned_details.get((str(source), str(target)))
                if relation == RelationType.SAME_CONDUCTOR.value:
                    # The affine fit is a detector diagnostic recomputed
                    # hourly, not stored edge evidence: use the live fit when
                    # present, else the fit pinned with the version.
                    detail = (
                        duplicates.get((source, target))
                        or duplicates.get((target, source))
                        or detail
                    )
            elif relation == RelationType.SAME_CONDUCTOR.value:
                # E6 §4: the affine fit of an inferred duplicate (diagnostics
                # only; the pair may be stored in either direction).
                detail = duplicates.get((source, target)) or duplicates.get((target, source))
            else:
                detail = details.get((source, target))
            edges.append(
                {
                    "edge_id": edge.get("edge_id"),
                    "source_endpoint_id": source,
                    "target_endpoint_id": target,
                    "state": lifecycle,
                    "strength": sw,
                    "conflict_ratio": ratio,
                    "pinned": bool(edge.get("pinned")),
                    "leg_unidentified": str(target) in leg_unidentified,
                    # E4 §2 diagnostics; absent is None, never an invented 0.
                    "evidence_detail": detail,
                }
            )
        try:
            devices = len(repos.entities.devices())
        except Exception:  # noqa: BLE001
            devices = 0
        return {
            "configured": True,
            "state": "structural" if structural_edges else "candidate",
            "structural_edges": structural_edges,
            "version": version_id,
            "endpoints": len(endpoints),
            "edges": len(edges),
            "devices": devices,
            "edge_states": edges,
            # E5 §4: per-reader leg index, step count and branch-current tag.
            "legs": self._reader_leg_payload(),
        }

    def _reader_leg_payload(self) -> dict[str, Any]:
        """E5 §4 + E6 §3: leg, branch tag and current rating class per reader."""
        ledger = getattr(self, "topology_inference", None)
        report = getattr(ledger, "leg_report", None) if ledger is not None else None
        current_report = getattr(ledger, "current_report", None) if ledger is not None else None
        out: dict[str, Any] = {}
        if report is not None:
            as_dict = getattr(report, "as_reader_dict", None)
            readers = sorted(set(getattr(report, "leg", {})) | set(getattr(report, "branch_tag", {})))
            if as_dict is not None:
                out = {reader: as_dict(reader) for reader in readers}
        if current_report is not None:
            as_current = getattr(current_report, "as_reader_dict", None)
            if as_current is not None:
                for reader in sorted(getattr(current_report, "rating_class", {})):
                    out.setdefault(reader, {}).update(as_current(reader))
        return out

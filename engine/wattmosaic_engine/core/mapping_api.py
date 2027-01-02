"""Mapping-matrix facade: the v2 matrix read path, its drill-downs and the
declarative mapping-edge write.

Owned by M3 after X03 (matrix API).  The ``matrix_*`` methods serve ``/matrix``
and the HB §19.4 drill-downs from the materialised sparse view on a reader
connection (``mapping/service.py``).  ``mapping_summary()`` serves the small
read-only ``GET /mapping`` summary (active version, edge counts, recent
versions); the legacy bulk projection is gone.

``POST /mapping-edges`` is the declarative write.  It is append-only: the
declaration is validated by the pure builder, the endpoint and subject must
already exist, an identical replay returns the stored edge, and a contradicting
declaration is a 409.  A new edge is added under a never-used id and becomes a
new *candidate* mapping version; the body may ask for that version to be
promoted, which is the only way a declaration becomes current.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from contextlib import suppress
from typing import Any

from ..api.facade import Conflict, NotFound, UnprocessableRequest, maybe_await
from ..contracts import MappingEdge
from ..devices.declarations import (
    MappingEdgeDeclaration,
    mapping_edge_from_payload,
    mapping_edge_id_for,
    same_mapping_declaration,
)
from ..mapping.service import (
    MatrixFilters,
    MatrixService,
    SqliteCellSource,
)
from ..versioning.service import VersionConflictError, _map_edge_contract


class MappingApiMixin:
    """Behaviour for one responsibility of :class:`EngineCore`."""

    async def ha_device_registry(self) -> dict[str, Any]:
        """HA device registry (cached), for the matrix device axis."""
        try:
            registries = await maybe_await(self.hasource.registries())
        except Exception:  # noqa: BLE001 - registry is optional
            return {"devices": []}
        if not isinstance(registries, Mapping):
            return {"devices": []}
        devices = registries.get("devices", [])
        return {"devices": [d for d in devices if isinstance(d, Mapping)]}

    # -- /matrix v2 path (M3) ------------------------------------------------ #

    def _matrix_implausible_ct(self, versions: Mapping[str, Any] | None = None) -> dict[tuple[str, str, str], str]:
        """Declared CT class contradictions for the active mapping (dev.63).

        Dev.64 item 410: the published (raw) snapshot's own device estimates
        also classify through their ``source_reader_ids``, so a stored cell or
        carried estimate whose contradicting mapping edge was retired by the
        startup repair is still neutralised in the current view.
        """
        try:
            resolved = versions if versions is not None else self._matrix_versions()
            version_id = str(resolved.get("mapping_version_id") or "")
            from .ct_guard import implausible_ct_map

            estimates: list[Any] = []
            raw_getter = getattr(self, "_v3_snapshot", None)
            if callable(raw_getter):
                try:
                    raw = raw_getter()
                except Exception:  # noqa: BLE001 - optional snapshot context
                    raw = None
                if raw is not None:
                    estimates = list(getattr(raw, "device_estimates", ()) or ())
            return implausible_ct_map(
                getattr(self, "db", None),
                version_id,
                estimates=estimates or None,
            )
        except Exception:  # noqa: BLE001 - metadata failure never classifies
            return {}

    @staticmethod
    def _implausible_ct_digest(implausible: Mapping[tuple[str, str, str], str]) -> str:
        from ..electrical.ct_class import contradiction_digest

        return contradiction_digest(implausible)

    def _matrix_demoted_subjects(self, snapshot: Any = None) -> frozenset[tuple[str, str]]:
        """Read-view subjects demoted to a concrete placeholder (dev.65 Rule A).

        Derived from the ``/snapshot`` read view (a device/component row with
        no numeric point, UNKNOWN status and a concrete reason) and, for placed
        subjects the snapshot omits entirely, from the same newest-record read
        state ``/devices`` serves (dev.68 item 449).  A placed subject whose
        newest stored interpretation record is a concrete blocker states that
        record is truth, so any older stored numeric matrix cell for it is
        neutralised in the current view (never in the historical ``at=`` view
        or stored rows); an unplaced subject is never demoted merely by its
        absence from the snapshot.
        """
        try:
            if snapshot is None:
                getter = getattr(self, "_current_snapshot_or_none", None)
                snapshot = getter() if callable(getter) else None
            if snapshot is None:
                return frozenset()
            from .snapshot import SnapshotMixin

            concrete = SnapshotMixin.CONCRETE_RECORD_REASONS
            out: set[tuple[str, str]] = set()
            rows = getattr(snapshot, "device_estimates", ()) or ()
            present: set[tuple[str, str]] = set()
            for estimate in rows:
                kind = str(getattr(estimate, "subject_kind", "") or "device")
                subject = str(getattr(estimate, "subject_id", "") or "")
                if kind in ("device", "component") and subject:
                    present.add((kind, subject))
                if getattr(estimate, "point_w", None) is not None:
                    continue
                status = getattr(estimate, "status", None)
                status_text = str(getattr(status, "value", status) or "")
                if status_text != "unknown":
                    continue
                if getattr(estimate, "unavailable_reason", None) not in concrete:
                    continue
                if subject and kind in ("device", "component"):
                    out.add((kind, subject))
            # Dev.68 item 449: the snapshot read view surfaces a placed subject
            # whose newest stored record is concrete, but a test double or a
            # partial read view may still omit it; derive placement and the
            # concrete newest-record reason from the same read state /devices
            # uses so a placed concrete-blocked subject is never missed.
            placed_fn = getattr(self, "_placed_subjects", None)
            if callable(placed_fn):
                try:
                    placed = placed_fn()
                except Exception:  # noqa: BLE001 - optional mapping source
                    placed = []
                for kind, subject_id, _display_name in placed:
                    key = (str(kind), str(subject_id))
                    if key in present or key in out:
                        continue
                    reason_fn = getattr(self, "_concrete_record_reason", None)
                    try:
                        reason = reason_fn(str(subject_id)) if callable(reason_fn) else None
                    except Exception:  # noqa: BLE001 - optional evidence
                        reason = None
                    if reason in concrete:
                        out.add(key)
            return frozenset(out)
        except Exception:  # noqa: BLE001 - metadata failure never classifies
            return frozenset()

    def _matrix_read_layer_snapshot(self, snapshot: Any) -> Any:
        """Apply the ``/snapshot`` read-layer chain to a pinned snapshot copy (dev.66 E1).

        A drill carrying ``?snapshot_id=<old>`` replays a persisted snapshot
        through the same read-layer rules as :meth:`snapshot_v3`: numeric rows
        older than the subject's newest concrete stored record are demoted,
        placeholder reasons are normalised, stale/implausible rows withheld and
        presentation freshness decayed.  The stored snapshot and its rows are
        never mutated; ``at=`` historical views never come through here.  A
        test double without the read-layer helpers, or a failing evidence
        repository, degrades to the raw snapshot (old behaviour).
        """
        if snapshot is None:
            return snapshot
        demote = getattr(self, "_demote_numeric_over_newest_concrete", None)
        state_fn = getattr(self, "_estimate_read_state", None)
        if not callable(demote) or not callable(state_fn):
            return snapshot
        try:
            estimates = list(getattr(snapshot, "device_estimates", ()) or ())
            merged = list(demote(estimates))
            reconcile = getattr(self, "_reconcile_placeholder_reasons", None)
            if callable(reconcile):
                merged = list(reconcile(merged))
            stale_fn = getattr(self, "_neutralise_stale_estimates", None)
            if callable(stale_fn):
                merged = list(stale_fn(merged, snapshot))
            implausible_fn = getattr(self, "_implausible_ct_map", None)
            withhold_fn = getattr(self, "_withhold_implausible_estimates", None)
            if callable(implausible_fn) and callable(withhold_fn):
                implausible = implausible_fn(merged)
                if implausible:
                    merged = list(withhold_fn(merged, implausible))
            decay_fn = getattr(self, "_decay_read_freshness", None)
            if callable(decay_fn):
                merged = list(decay_fn(merged, snapshot))
            from .snapshot import _clear_unknown_confidence

            merged = _clear_unknown_confidence(merged)
            unchanged = len(merged) == len(estimates) and all(
                new is old for new, old in zip(merged, estimates, strict=False)
            )
            if unchanged:
                return snapshot
            return snapshot.model_copy(update={"device_estimates": merged})
        except Exception:  # noqa: BLE001 - read-layer failure degrades to raw replay
            return snapshot

    @staticmethod
    def _demoted_digest(demoted: frozenset[tuple[str, str]]) -> str:
        if not demoted:
            return ""
        import hashlib

        blob = json.dumps(
            sorted(f"{kind}|{subject}" for kind, subject in demoted),
            separators=(",", ":"),
        )
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]

    def _matrix_service(self, *, columns: Any = None, rows: Any = None) -> MatrixService:
        """Build the read-only matrix service over the materialised view.

        The L0–L4 column and DEC-27 row trees are rebuilt lazily from the
        canonical repositories on every distinct ``(topology, mapping)`` version
        pair and cached for the life of the facade.  Callers may still pass
        already-built trees (used by pure tests/fakes); when they do, those win.
        The cell source reads from ``self.db`` through its reader connection
        only, so no matrix read takes the writer lock.
        """
        source = SqliteCellSource(self.db)
        versions = self._matrix_versions()
        if columns is None or rows is None:
            built_columns, built_rows = self._matrix_trees(versions)
        else:
            built_columns, built_rows = (), ()
        columns_arg = columns if columns is not None else built_columns
        rows_arg = rows if rows is not None else built_rows
        mapping_version_id = self._matrix_version_id()
        db = getattr(self, "db", None)
        implausible = self._matrix_implausible_ct(versions)
        implausible_digest = self._implausible_ct_digest(implausible)
        demoted = self._matrix_demoted_subjects()
        demoted_digest = self._demoted_digest(demoted)
        cache_key: tuple[Any, ...] | None = None
        if db is not None and columns is None and rows is None:
            try:
                cache_key = (
                    str(versions.get("topology_version_id") or ""),
                    str(versions.get("mapping_version_id") or ""),
                    str(versions.get("model_set_id") or ""),
                    id(columns_arg),
                    id(rows_arg),
                    mapping_version_id,
                    id(getattr(self, "topology_view", None)),
                    id(self._clock),
                    int(getattr(db, "_matrix_cell_generation", 0)),
                    int(getattr(db, "_reset_generation", 0)),
                    implausible_digest,
                    demoted_digest,
                )
            except Exception:  # noqa: BLE001 - caching is best-effort
                cache_key = None
        if cache_key is not None and db is not None:
            cached = db._matrix_service_cache
            if (
                isinstance(cached, dict)
                and cached.get("key") == cache_key
                and isinstance(cached.get("service"), MatrixService)
            ):
                return cached["service"]
        placed = self._matrix_placed_device_ids(versions)
        service = MatrixService(
            source,
            columns=columns_arg,
            rows=rows_arg,
            topology_view=getattr(self, "topology_view", None),
            mapping_version_id=mapping_version_id,
            versions=versions,
            clock=self._clock,
            placed_device_ids=placed,
            implausible_ct=implausible,
            demoted_subjects=demoted,
        )
        if cache_key is not None and db is not None:
            db._matrix_service_cache = {"key": cache_key, "service": service}
        return service

    def _matrix_placed_device_ids(self, versions: Mapping[str, Any] | None = None) -> frozenset[str]:
        """Device ids the active panel tree places (item 190).

        The same derivation as :meth:`SnapshotMixin.panel_tree`: the active
        topology graph, the active mapping edges, the user placement overlay
        and disabled-reader exclusion, then the placement roots walked for
        ``kind == "device"`` nodes.  When no placement report exists the
        classic display-tree roots are used.  Any missing source or broken
        read degrades to an empty set (no neutralisation), never a 500.
        """
        try:
            endpoints = self._matrix_endpoints()
            versions = versions or self._matrix_versions()
            if not endpoints:
                return frozenset()
            mapping_version = str(versions.get("mapping_version_id") or "")
            rows: list[Any] = []
            mapping_repo = getattr(getattr(self, "db", None), "repos", None)
            mapping_repo = getattr(mapping_repo, "mapping", None)
            if mapping_repo is not None:
                try:
                    rows = list(mapping_repo.mapping_edges(mapping_version))
                except Exception:  # noqa: BLE001 - no mapping yet
                    rows = []
            # Reader -> mapped subjects (only membership matters here; labels
            # are cosmetic and need no per-device query).
            devices_by_reader: dict[str, list[dict[str, Any]]] = {}
            seen: set[tuple[str, str]] = set()
            for row in rows:
                kind = str(row.get("subject_kind") or "")
                lifecycle = str(row.get("lifecycle") or "")
                if kind not in ("device", "component") or lifecycle in ("rejected", "retired"):
                    continue
                if row.get("valid_until"):
                    continue
                subject = str(row.get("subject_id") or "")
                reader = str(row.get("endpoint_id") or "")
                if not subject or not reader or (subject, reader) in seen:
                    continue
                seen.add((subject, reader))
                devices_by_reader.setdefault(reader, []).append(
                    {
                        "device_id": subject,
                        "label": subject,
                        "lifecycle": lifecycle or None,
                        "declared_by": row.get("declared_by"),
                    }
                )
            if not seen:
                return frozenset()
            graph = self._matrix_topology_graph(endpoints, str(versions.get("topology_version_id") or ""))
            from .snapshot import SnapshotMixin
            from .topology_api import placement_report_for

            report = placement_report_for(self)
            if report is not None:
                from ..contracts import TopologyEdgeV3
                from ..electrical.topology_placement import apply_user_placements, exclude_readers
                from .topology_api import _contains_rows, _edge_row

                try:
                    report = apply_user_placements(
                        report,
                        [TopologyEdgeV3(**_edge_row(row)) for row in _contains_rows(self.db)],
                    )
                except Exception:  # noqa: BLE001 - degraded tree, never a 500
                    report = placement_report_for(self)
                disabled = getattr(getattr(self, "disabled_sensors", None), "endpoint_ids", frozenset())
                report = exclude_readers(report, disabled)
                active = [
                    (str(e.source_endpoint_id), str(e.target_endpoint_id))
                    for e in graph.edges_all
                    if str(getattr(e.relation, "value", e.relation)) == "contains"
                    and str(getattr(e.lifecycle, "value", e.lifecycle)) == "structural"
                ]
                if callable(getattr(self, "_placement_roots", None)):
                    roots = self._placement_roots(graph, report, active, devices_by_reader)
                else:
                    roots = SnapshotMixin._placement_roots(
                        self, graph, report, active, devices_by_reader
                    )
            else:
                from ..mapping.display_tree import build_display_tree_v3

                tree = build_display_tree_v3(
                    graph,
                    generated_at=(
                        self._clock().isoformat().replace("+00:00", "Z")
                        if callable(getattr(self, "_clock", None))
                        else None
                    ),
                    devices_by_reader=devices_by_reader,
                )
                roots = list(tree.get("roots") or ())
            out: set[str] = set()
            stack = list(roots)
            while stack:
                node = stack.pop()
                if not isinstance(node, Mapping):
                    continue
                if str(node.get("kind") or "") == "device":
                    ident = str(node.get("device_id") or node.get("row_id") or "")
                    if ident:
                        out.add(ident)
                stack.extend(node.get("children") or ())
            return frozenset(out)
        except Exception:  # noqa: BLE001 - no tree context -> leave cells unchanged
            return frozenset()

    # -- tree building (M3b) ------------------------------------------------- #

    def _matrix_trees(self, versions: Mapping[str, Any]) -> tuple[list[Any], list[Any]]:
        """Build (columns, rows) for the current version pair, cached per pair.

        Columns come from T1's ``primary_display_tree()`` built over the active
        topology version's edges (S14) and the measurement endpoints (S13), fed
        through M1's pure ``build_columns``.  Rows come from M1's ``build_rows``
        over physical devices, load components, current group ids, unknown-load
        profiles and readers — every source read through a repository that
        exists, and a missing source contributes nothing (never an invented row).
        Building is pure; the injected clock supplies the graph's validity time.
        """
        # Rows: only sources that actually exist; missing ones contribute nothing.
        devices = self._matrix_devices()
        components = self._matrix_components()
        groups = self._matrix_groups()
        profiles = self._matrix_profiles()
        # The version pair alone is not enough: a device created, a group
        # formed or an unknown profile learned does not bump either version,
        # and a pair-only key served the first-built rows until restart.  The
        # key therefore also digests the row and column sources themselves.
        key = (
            str(versions.get("topology_version_id") or ""),
            str(versions.get("mapping_version_id") or ""),
            self._matrix_source_digest(devices, components, groups, profiles),
        )
        cache = getattr(self, "_matrix_tree_cache", None)
        if cache is None:
            cache = {}
            self._matrix_tree_cache = cache
        cached = cache.get(key)
        if cached is not None:
            return cached

        from ..mapping.columns import build_columns
        from ..mapping.rows import build_rows

        endpoints = self._matrix_endpoints()

        # Columns: active topology version's edges + endpoints -> T1 graph.
        topology_view = self._matrix_topology_graph(endpoints, key[0])
        columns = build_columns(topology_view, endpoints)

        readers = self._matrix_readers(endpoints)
        rows = build_rows(
            devices=devices,
            components=components,
            groups=groups,
            profiles=profiles,
            readers=readers,
        )

        trees = (columns, rows)
        # Only the latest key is useful; older source states never come back.
        cache.clear()
        cache[key] = trees
        return trees

    def _matrix_source_digest(self, *sources: Any) -> str:
        """A stable digest of the row sources plus the raw endpoint rows."""
        import hashlib
        import json

        try:
            endpoints = [dict(row) for row in self.db.repos.entities.endpoints()]
        except Exception:  # noqa: BLE001 - no S13 source -> no endpoints
            endpoints = []
        blob = json.dumps([*sources, endpoints], sort_keys=True, default=str)
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]

    def _matrix_endpoints(self) -> list[Any]:
        """Canonical S13 measurement endpoints as contract models."""
        from ..devices.service import endpoints_from_repo

        # The shared builder drops the storage-only ``metadata_json`` column,
        # loads each endpoint's revisions and skips a row that does not validate.
        try:
            endpoints = list(endpoints_from_repo(self.db.repos.entities))
        except Exception:  # noqa: BLE001 - no S13 source -> no endpoints
            return []
        # WM_DISABLED_SENSORS: a configured-off sensor is not a column and not a
        # node in the panel tree (it measures nothing the engine should use).
        gone = getattr(getattr(self, "disabled_sensors", None), "endpoint_ids", frozenset())
        return [e for e in endpoints if str(e.endpoint_id) not in gone] if gone else endpoints

    def _matrix_topology_graph(self, endpoints: Sequence[Any], version_id: str) -> Any:
        """T1 graph over the active topology version's edges and the endpoints."""
        from ..contracts import TopologyEdgeV3
        from ..electrical.topology_graph import TopologyGraph

        repo = getattr(self.db.repos, "topology_v3", None)
        if repo is None:
            return TopologyGraph.from_edges((), endpoints, at=None)
        from ..versioning.topology_pin import edges_from_snapshot, snapshot_from_repo

        # dev.69 item 460: a pinned version owns its edges; the mutable table
        # is only a fallback for legacy/unpinned rows.
        pinned = snapshot_from_repo(repo, version_id or None)
        edges: list[Any] = []
        if pinned is not None:
            edges = list(edges_from_snapshot(pinned))
        else:
            try:
                raw = repo.edges(version_id or None)
            except Exception:  # noqa: BLE001 - no S14 source -> an empty graph
                raw = []
            for row in raw:
                try:
                    edges.append(TopologyEdgeV3(**self._matrix_edge_row(row)))
                except Exception:  # noqa: BLE001 - skip malformed edges, never invent
                    continue
        at = self._clock() if callable(getattr(self, "_clock", None)) else None
        return TopologyGraph.from_edges(edges, endpoints, at=at)

    @staticmethod
    def _matrix_edge_row(row: Mapping[str, Any]) -> dict[str, Any]:
        """Normalise a raw S14 edge row for :class:`TopologyEdgeV3`."""
        import contextlib
        import json
        from datetime import datetime

        from ..versioning.service import edge_evidence_payload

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
            value = data.get(field)
            if isinstance(value, str):
                with contextlib.suppress(ValueError):
                    data[field] = datetime.fromisoformat(value.replace("Z", "+00:00"))
        from ..versioning.service import edge_valid_until

        data["valid_until"] = edge_valid_until(data, data.get("evidence"))
        return data

    def _matrix_devices(self) -> list[Any]:
        try:
            return [dict(row) for row in self.db.repos.entities.devices()]
        except Exception:  # noqa: BLE001
            return []

    def _matrix_components(self) -> list[Any]:
        repo = getattr(self.db.repos, "entities", None)
        if repo is None or not callable(getattr(repo, "components", None)):
            return []
        try:
            return [dict(row) for row in repo.components()]
        except Exception:  # noqa: BLE001
            return []

    def _matrix_groups(self) -> list[Any]:
        """Current device group ids, from the group estimates repository.

        No source means no group rows — a group id is never invented.
        """
        repo = getattr(self.db.repos, "inference", None)
        if repo is None:
            return []
        try:
            with self.db._reader() as conn:
                rows = conn.execute(
                    "SELECT DISTINCT group_id FROM device_group_estimates "
                    "WHERE group_id IS NOT NULL ORDER BY group_id"
                ).fetchall()
            return [{"group_id": str(row[0])} for row in rows if row[0]]
        except Exception:  # noqa: BLE001 - table/repo absent -> no group rows
            return []

    def _matrix_profiles(self) -> list[Any]:
        repo = getattr(self.db.repos, "residual", None)
        if repo is None or not callable(getattr(repo, "profiles", None)):
            return []
        try:
            return [dict(row) for row in repo.profiles()]
        except Exception:  # noqa: BLE001
            return []

    @staticmethod
    def _matrix_readers(endpoints: Sequence[Any]) -> list[str]:
        """Reader ids for residual rows, derived from the real endpoints."""
        out: list[str] = []
        for endpoint in endpoints:
            reader_id = getattr(endpoint, "endpoint_id", None)
            if isinstance(reader_id, str) and reader_id:
                out.append(reader_id)
        return out

    def _matrix_version_id(self) -> str:
        try:
            return str(self.db.repos.mapping.active_mapping_version_id())
        except Exception:  # noqa: BLE001 - no mapping version recorded yet
            return "map-1"

    def _matrix_versions(self) -> dict[str, Any]:
        mapping = self._matrix_version_id()
        topo = "topo-1"
        try:
            active = self.db.repos.topology_v3.active_version()
            if isinstance(active, Mapping):
                candidate = str(active.get("version_id") or "").strip()
                if candidate:
                    topo = candidate
        except Exception:  # noqa: BLE001
            pass
        model = "mset-unknown"
        versions = getattr(self, "version_service", None)
        if versions is not None:
            try:
                current = versions.current()
                candidate = str(getattr(current, "model_set_id", "") or "").strip()
                if candidate:
                    model = candidate
            except Exception:  # noqa: BLE001
                pass
        if model == "mset-unknown":
            registry = getattr(self, "model_registry_v3", None)
            if registry is None:
                registry = getattr(self, "_model_registry_v3", None)
            if registry is not None:
                try:
                    value = getattr(registry, "model_set_id", None)
                    candidate = str(value() if callable(value) else value or "").strip()
                    if candidate:
                        model = candidate
                except Exception:  # noqa: BLE001
                    pass
        return {
            "topology_version_id": topo,
            "mapping_version_id": mapping,
            "model_set_id": model,
        }

    def matrix_fingerprint(self) -> str:
        """A cheap digest of the current view, for ETag / 304 polling."""
        return self._matrix_service().fingerprint()

    def matrix_etag(self) -> str:
        """The full ETag ``<mapping_version_id>-<cells_hash>`` for ``/matrix``."""
        from ..mapping.service import etag_for

        return etag_for(self._matrix_version_id(), self.matrix_fingerprint())

    def _matrix_view_entry(
        self,
        snapshot: Any,
        versions: Mapping[str, Any],
        *,
        cell_generation: int,
        write_generation: int,
        reset_generation: int,
    ) -> dict[str, Any]:
        """Capture one frozen grid/drill view from a published snapshot."""
        import copy
        from datetime import datetime

        service = self._matrix_service()
        cache_key = (
            str(getattr(snapshot, "snapshot_id", "") or ""),
            str(getattr(snapshot, "computed_at", "") or ""),
            str(versions.get("topology_version_id") or ""),
            str(versions.get("mapping_version_id") or ""),
            str(versions.get("model_set_id") or ""),
            cell_generation,
            write_generation,
            reset_generation,
            self._implausible_ct_digest(self._matrix_implausible_ct(versions)),
            self._demoted_digest(self._matrix_demoted_subjects()),
        )
        try:
            captured = copy.deepcopy(snapshot)
        except Exception:  # noqa: BLE001 - uncopyable double: capture reference
            captured = snapshot
        # Dev.66 E1: pinned/current captures run the same read-layer chain as
        # ``snapshot_v3`` so a demoted numeric row never survives in a drill.
        captured = self._matrix_read_layer_snapshot(captured)
        # Dev.51: the frozen service clock is the captured snapshot's
        # ``computed_at`` when it carries one, so a stable snapshot keeps the
        # same generated_at across publishes/requests; only a snapshot without
        # a stamp falls back to the request clock.
        snapshot_stamp = getattr(captured, "computed_at", None)
        if isinstance(snapshot_stamp, datetime):
            now = snapshot_stamp
        else:
            service_clock = getattr(service, "_clock", None)
            if callable(service_clock):
                now = service_clock()
            else:
                clock = getattr(self, "_clock", None)
                now = clock() if callable(clock) else None
        frozen = copy.copy(service)
        frozen._clock = lambda: now  # type: ignore[attr-defined]
        frozen._demoted_subjects = self._matrix_demoted_subjects(captured)  # type: ignore[attr-defined]
        roots: tuple[str, ...] = ()
        root_readers = getattr(self, "_root_readers", None)
        if callable(root_readers):
            try:
                roots = tuple(root_readers(getattr(captured, "versions", None)))
            except Exception:  # noqa: BLE001 - unknown topology: no root residual
                roots = ()
        return {"key": cache_key, "service": frozen, "snapshot": captured, "roots": roots}

    def _matrix_current_view(self, *, snapshot_id: str | None = None) -> tuple[Any, Any, tuple[str, ...]]:
        """One captured current view shared by the grid and all drill-downs.

        Keyed on the published snapshot identity, the active version triple and
        the cell/write/reset generations (worker B's counters), so a cell write,
        a new stored inference record (which can hydrate the ``/snapshot`` read
        view), a reset or a new snapshot publish invalidates it.  Dev.48: the
        snapshotted view is the same read view ``/snapshot`` serves
        (:meth:`snapshot_v3`), so matrix ``physical_total`` and
        ``/snapshot.reconciliation`` agree.  The captured snapshot
        is a deep copy and the service clock is frozen to one instant: held or
        mutated readings under the same snapshot can never change a drill
        rendered from the same view, and grid and drill carry the same
        ``generated_at`` (dev.46 A2).

        Dev.58: ``db._matrix_view_entries`` keeps a bounded 1–2 entry cache of
        captured views keyed on snapshot id (plus view generations).  The most
        recent ``/matrix`` view is retained when a newer snapshot is published
        so a drill carrying ``?snapshot_id=`` renders that exact frozen view;
        an unknown/unresolvable id falls back to the current view (never 500).
        """
        versions = self._matrix_versions()
        db = getattr(self, "db", None)
        holder: Any = db if db is not None else self
        cell_generation = int(getattr(db, "_matrix_cell_generation", 0)) if db is not None else 0
        write_generation = int(getattr(db, "_write_generation", 0)) if db is not None else 0
        reset_generation = int(getattr(db, "_reset_generation", 0)) if db is not None else 0
        cached = getattr(holder, "_matrix_view_entries", None)
        entries: list[dict[str, Any]] = list(cached) if isinstance(cached, (list, tuple)) else []

        implausible_digest = self._implausible_ct_digest(
            self._matrix_implausible_ct(versions)
        )
        demoted_digest = self._demoted_digest(self._matrix_demoted_subjects())

        def _view_key(snap: Any) -> tuple[Any, ...]:
            return (
                str(getattr(snap, "snapshot_id", "") or ""),
                str(getattr(snap, "computed_at", "") or ""),
                str(versions.get("topology_version_id") or ""),
                str(versions.get("mapping_version_id") or ""),
                str(versions.get("model_set_id") or ""),
                cell_generation,
                write_generation,
                reset_generation,
                implausible_digest,
                demoted_digest,
            )

        if snapshot_id:
            stored = getattr(self, "_snapshot_by_id", None)
            if callable(stored):
                try:
                    row = stored(snapshot_id)
                except Exception:  # noqa: BLE001 - unresolvable id: current view
                    row = None
                if isinstance(row, Mapping) and isinstance(row.get("payload"), Mapping):
                    try:
                        # Dev.59: persisted snapshots carry zero-width point
                        # Bounds whose private ``_point`` flag is lost in JSON.
                        # Decode through the same shared repair gate as
                        # SnapshotAssembler._decode / the S16 reader, or the
                        # validation raises and the drill falls back to the
                        # current view instead of replaying the captured one.
                        from .snapshot import SnapshotAssembler

                        requested = SnapshotAssembler._decode_validated(dict(row["payload"]))
                    except Exception:  # noqa: BLE001 - bad stored row: current view
                        requested = None
                    if requested is not None:
                        key = _view_key(requested)
                        for entry in entries:
                            if entry.get("key") == key:
                                return entry["service"], entry["snapshot"], entry["roots"]
                        entry = self._matrix_view_entry(
                            requested,
                            versions,
                            cell_generation=cell_generation,
                            write_generation=write_generation,
                            reset_generation=reset_generation,
                        )
                        self._store_matrix_view_entry(holder, entries, entry)
                        return entry["service"], entry["snapshot"], entry["roots"]
            # Also accept an exact cached entry (e.g. test doubles without DB
            # storage), but only under the same live view generations.
            for entry in entries:
                if entry.get("key", (None,))[0] == snapshot_id and entry.get("key") == _view_key(
                    entry["snapshot"]
                ):
                    return entry["service"], entry["snapshot"], entry["roots"]

        try:
            snapshot = self._current_snapshot_or_none()
        except Exception:  # noqa: BLE001 - no snapshot yet: cell-only totals
            snapshot = None
        if snapshot is None:
            return self._matrix_service(), None, ()
        key = _view_key(snapshot)
        for entry in entries:
            if entry.get("key") == key:
                return entry["service"], entry["snapshot"], entry["roots"]
        entry = self._matrix_view_entry(
            snapshot,
            versions,
            cell_generation=cell_generation,
            write_generation=write_generation,
            reset_generation=reset_generation,
        )
        self._store_matrix_view_entry(holder, entries, entry)
        return entry["service"], entry["snapshot"], entry["roots"]

    @staticmethod
    def _store_matrix_view_entry(holder: Any, entries: list[dict[str, Any]], entry: dict[str, Any]) -> None:
        """Keep at most 2 distinct captured views, newest last."""
        same_key = entry.get("key")
        kept = [old for old in entries if old.get("key") != same_key]
        kept.append(entry)
        with suppress(Exception):  # read view still works uncached
            holder._matrix_view_entries = kept[-2:]  # type: ignore[attr-defined]
            holder._matrix_view_cache = entries[-1:] if entries else None  # type: ignore[attr-defined]

    def matrix_payload(self, query: Mapping[str, str] | None = None) -> Any:
        """The full typed matrix payload, filtered and paged from query params.

        The current view folds in the published snapshot, so each reader column
        carries its measured power and residual and the physical total its
        estimates, groups and root residual (HB §19.4).  A historical ``at=``
        view has no snapshot for that instant and keeps the cell-only totals.
        """
        filters = MatrixFilters.from_query(dict(query or {}))
        if filters.at is not None:
            return self._matrix_service().payload(filters)
        service, snapshot, roots = self._matrix_current_view()
        payload = service.payload(filters, snapshot=snapshot, root_reader_ids=roots)
        # The current view carries the published snapshot's stale readers, so a
        # null column total always comes with its reason (HB §18, AT-17).
        stale = list(getattr(snapshot, "stale_sources", None) or [])
        snapshot_id = str(getattr(snapshot, "snapshot_id", "") or "") or None
        updates: dict[str, Any] = {}
        if stale:
            updates["stale_sources"] = stale
        if snapshot_id is not None:
            updates["snapshot_id"] = snapshot_id
        return payload.model_copy(update=updates) if updates else payload

    def mapping_summary(self) -> dict[str, Any]:
        """Read-only summary of the active mapping (item 191).

        Small by design: the active mapping version, the active edges' counts
        by lifecycle and observability, and a bounded newest-first history of
        recent mapping versions.  One mapping read and one versions read on the
        repository; no matrix materialisation, no N+1.
        """
        from ..contracts import EdgeLifecycleV3, Observability

        active_id = self._matrix_version_id()
        edges = self._active_mapping_edges(active_id)
        lifecycle_counts = {str(state.value): 0 for state in EdgeLifecycleV3}
        observability_counts = {str(state.value): 0 for state in Observability}
        for edge in edges:
            lifecycle = str(getattr(edge.lifecycle, "value", edge.lifecycle))
            lifecycle_counts[lifecycle] = lifecycle_counts.get(lifecycle, 0) + 1
            observability = str(getattr(edge.observability, "value", edge.observability))
            observability_counts[observability] = (
                observability_counts.get(observability, 0) + 1
            )
        recent_versions: list[dict[str, Any]] = []
        try:
            rows = self.db.repos.mapping.mapping_versions()
        except Exception:  # noqa: BLE001 - no mapping history yet
            rows = []
        for row in sorted(
            rows, key=lambda item: int(item.get("number") or 0), reverse=True
        )[:5]:
            try:
                ids = json.loads(row.get("mapping_edge_ids_json") or "[]")
            except (TypeError, ValueError):
                ids = []
            recent_versions.append(
                {
                    "version_id": str(row.get("version_id") or ""),
                    "number": int(row.get("number") or 0),
                    "status": str(row.get("status") or ""),
                    "created_at": row.get("created_at"),
                    "digest": row.get("digest"),
                    "edge_count": len(ids),
                }
            )
        return {
            "active_version_id": active_id,
            "edge_count": len(edges),
            "lifecycle_counts": lifecycle_counts,
            "observability_counts": observability_counts,
            "recent_versions": recent_versions,
        }

    def matrix_cells_as_of(self, at: Any) -> Any:
        """Historical cells (HB §9.9), used by the ``at=`` query."""
        if hasattr(at, "year"):
            stamp = at
        else:
            from datetime import datetime

            stamp = datetime.fromisoformat(str(at).replace("Z", "+00:00"))
        return self._matrix_service().source.cells_as_of(stamp)

    def _snapshot_by_id(self, snapshot_id: str) -> Any:
        """The persisted inference snapshot with ``snapshot_id``, when available."""
        db = getattr(self, "db", None)
        repo = getattr(getattr(db, "repos", None), "inference", None)
        getter = getattr(repo, "snapshot_by_id", None)
        if not callable(getter):
            return None
        try:
            return getter(snapshot_id)
        except Exception:  # noqa: BLE001 - unresolvable id: fall back to current
            return None

    def _current_snapshot_or_none(self) -> Any:
        """The ``/snapshot`` read view when available, else the persisted one.

        Dev.48: the matrix current view must fold the same read view that
        ``GET /snapshot`` serves (``snapshot_v3``), including its read-view
        reconciliation (unknown_w null, residual closed against mains).  A
        test double or partial composition that only provides the persisted
        lookup (``_v3_snapshot``) keeps working through the fallback.
        """
        read_view = getattr(self, "snapshot_v3", None)
        if callable(read_view):
            try:
                snapshot = read_view()
            except Exception:  # noqa: BLE001 - fall back to persisted lookup
                snapshot = None
            if snapshot is not None:
                return snapshot
        getter = getattr(self, "_v3_snapshot", None)
        if not callable(getter):
            return None
        try:
            return getter()
        except Exception:  # noqa: BLE001 - no published snapshot yet
            return None

    def matrix_cell_detail(
        self,
        row_id: str,
        reader_id: str,
        *,
        row_kind: str | None = None,
        snapshot_id: str | None = None,
    ) -> Any:
        service, snapshot, _roots = self._matrix_current_view(snapshot_id=snapshot_id)
        return service.cell_detail(
            row_id, reader_id, row_kind=row_kind, snapshot=snapshot
        )

    def matrix_reader_detail(self, reader_id: str, *, snapshot_id: str | None = None) -> Any:
        """Reader drill-down rendered from the shared current view.

        The same captured snapshot and frozen clock as :meth:`matrix_payload`,
        so every reader total agrees with the grid and carries the same
        ``generated_at``/versions (HB §19.4, dev.42).  A ``snapshot_id`` from
        ``/matrix`` replays that exact frozen view (dev.58); an unknown id or
        no snapshot yet falls back to the current view / cell-only totals.
        """
        service, snapshot, roots = self._matrix_current_view(snapshot_id=snapshot_id)
        return service.reader_detail(
            reader_id, snapshot=snapshot, root_reader_ids=roots
        )

    def matrix_row_detail(self, row_id: str, *, snapshot_id: str | None = None) -> Any:
        service, snapshot, _roots = self._matrix_current_view(snapshot_id=snapshot_id)
        return service.row_detail(row_id, snapshot=snapshot)

    # -- declarative writes (POST /mapping-edges) --------------------------- #

    def declare_mapping_edge(self, payload: Any) -> dict[str, Any]:
        """Declare one subject↔reader mapping edge (append-only, 201).

        The declaration is validated by :func:`mapping_edge_from_payload`; the
        endpoint and the subject must already exist (404 otherwise), because a
        mapping edge to something nobody declared would be invented evidence.

        Semantics, all append-only:

        * an identical declaration already stored for that subject and endpoint
          is an idempotent replay -- the stored edge is returned and no version
          is appended.  Every version is searched, not only the active one: a
          client that repeats a declaration before (or after) it was promoted
          must not append a duplicate edge row;
        * a *different* declaration for the same subject and endpoint is a 409:
          a second writer must not silently replace a mapping;
        * otherwise the edge is stored under a never-used id and becomes a new
          *candidate* mapping version that carries every untouched active edge
          forward.  It is promoted only when the body asked for it (``promote``).
        """
        declaration = self._mapping_declaration(payload)
        versions = self._mapping_version_service()
        active_id = versions.mapping_version_id()
        active_edges = self._active_mapping_edges(active_id)

        replay = self._mapping_replay(declaration, active_id)
        if replay is not None:
            stored, version_id, active = replay
            if declaration.promote and not active:
                # The declaration is already stored but its version is not
                # current, and the caller asked for it to be.  Promote that very
                # version (no new edge row, no duplicate version); a stale parent
                # is an honest 409 rather than a silent supersede.
                try:
                    versions.promote_mapping(version_id, "declared mapping edge")
                except VersionConflictError as exc:
                    raise Conflict(str(exc)) from exc
                active = True
            return {
                "edge": stored.model_dump(mode="json"),
                "mapping_version_id": version_id,
                "created": False,
                "promoted": active,
            }

        self._require_mapping_targets(declaration)
        edge = declaration.edge(self._new_mapping_edge_id(declaration))

        carried_ids = [
            str(stored.mapping_edge_id)
            for stored in active_edges
            if not (
                str(stored.subject_kind) == edge.subject_kind
                and str(stored.subject_id) == edge.subject_id
                and str(stored.endpoint_id) == edge.endpoint_id
            )
        ]
        try:
            versions.declare_mapping_edge_row(edge)
            version_id = versions.propose_mapping_ids([*carried_ids, edge.mapping_edge_id], None)
        except ValueError as exc:  # pragma: no cover - contract already validated
            raise UnprocessableRequest(str(exc)) from exc
        promoted = False
        if declaration.promote:
            try:
                versions.promote_mapping(version_id, "declared mapping edge")
            except VersionConflictError as exc:
                raise Conflict(str(exc)) from exc
            promoted = True
        return {
            "edge": edge.model_dump(mode="json"),
            "mapping_version_id": version_id,
            "created": True,
            "promoted": promoted,
        }

    def _mapping_declaration(self, payload: Any) -> MappingEdgeDeclaration:
        clock = getattr(self, "_clock", None)
        if callable(clock):
            now = clock()
        else:
            from ..contracts import utcnow

            now = utcnow()
        try:
            return mapping_edge_from_payload(payload, now=now)
        except ValueError as exc:  # pydantic's ValidationError subclasses ValueError
            raise UnprocessableRequest(str(exc)) from exc

    def _mapping_version_service(self) -> Any:
        """The engine's D1 service, wired lazily when the runtime has not run.

        Production wiring builds it in ``_wire_v3_services``; a facade driven
        directly (tests, tooling) gets the same composition here, so the write
        path never depends on the three-loop runtime having started.
        """
        versions = getattr(self, "version_service", None)
        if versions is not None:
            return versions
        self._wire_v3_services()
        versions = getattr(self, "version_service", None)
        if versions is None:  # pragma: no cover - _wire_v3_services always builds one
            raise Conflict("the mapping version service is unavailable")
        return versions

    @staticmethod
    def _mapping_edge_id(edge: MappingEdge) -> str:
        """The store-assigned id a validated declaration edge carries."""
        return str(edge.mapping_edge_id)

    def _active_mapping_edges(self, version_id: str) -> list[Any]:
        """The active mapping version's edges as contracts (never invented)."""
        try:
            rows = self.db.repos.mapping.mapping_edges(version_id)
        except Exception:  # noqa: BLE001 - a missing S15 source has no edges
            return []
        edges: list[Any] = []
        for row in rows:
            try:
                edges.append(_map_edge_contract(dict(row)))
            except Exception:  # noqa: BLE001 - a malformed row is not evidence
                continue
        return edges

    def _mapping_replay(
        self, declaration: MappingEdgeDeclaration, active_id: str
    ) -> tuple[Any, str, bool] | None:
        """The stored edge an identical declaration replays, or ``None``.

        Every stored version is searched, not only the active one: a client that
        repeats a declaration before it was promoted (the HA state-link sync
        re-posts on every restart) must not append a second edge row for the same
        subject and endpoint.  A matching edge is returned with the version that
        holds it and whether that version is the active one.

        A declaration that *contradicts* a stored edge for the same subject and
        endpoint raises :class:`Conflict`; a declaration for a different pair is
        new.  The id is assigned by the service, so the comparison ignores it.
        """
        fields = declaration.fields
        candidate = declaration.edge("pending")
        stored = self._stored_mapping_edges()
        matches = [
            edge
            for edge in stored
            if str(edge.subject_kind) == candidate.subject_kind
            and str(edge.subject_id) == candidate.subject_id
            and str(edge.endpoint_id) == candidate.endpoint_id
        ]
        for edge in sorted(matches, key=lambda item: item.valid_from, reverse=True):
            if same_mapping_declaration(
                edge, candidate, compare_lifecycle=declaration.lifecycle_explicit
            ):
                version_id = self._version_holding(edge.mapping_edge_id)
                return edge, version_id, version_id == active_id
        # Only a *still-valid* stored edge contradicts the declaration.  A closed
        # edge (``valid_until`` set) is history: re-declaring the pair with new
        # fields appends new evidence instead of rewriting or being refused.
        if any(edge.valid_until is None for edge in matches):
            raise Conflict(
                f"{fields['subject_kind']} {fields['subject_id']!r} is already mapped to "
                f"{fields['endpoint_id']!r} with different fields"
            )
        return None

    def _stored_mapping_edges(self) -> list[Any]:
        """Every stored mapping edge row as a contract (all versions)."""
        try:
            rows = self.db.repos.mapping.mapping_edges_all()
        except Exception:  # noqa: BLE001 - a missing S15 source has no edges
            return []
        edges: list[Any] = []
        for row in rows:
            try:
                edges.append(_map_edge_contract(dict(row)))
            except Exception:  # noqa: BLE001 - a malformed row is not evidence
                continue
        return edges

    def _version_holding(self, mapping_edge_id: str) -> str:
        """The newest version that references ``mapping_edge_id``."""
        try:
            versions = self.db.repos.mapping.mapping_versions()
        except Exception:  # noqa: BLE001 - no S15 source: nothing holds it
            return ""
        holder = ""
        for row in versions:
            try:
                ids = json.loads(row.get("mapping_edge_ids_json") or "[]")
            except (TypeError, ValueError):
                continue
            if str(mapping_edge_id) in {str(edge_id) for edge_id in ids}:
                holder = str(row.get("version_id") or holder)
        return holder

    def _require_mapping_targets(self, declaration: MappingEdgeDeclaration) -> None:
        """404 when the endpoint or the declared subject does not exist."""
        fields = declaration.fields
        endpoint_id = str(fields["endpoint_id"])
        subject_kind = str(fields["subject_kind"])
        subject_id = str(fields["subject_id"])
        if self.db.repos.entities.get_endpoint(endpoint_id) is None:
            raise NotFound(f"no endpoint {endpoint_id!r} to map {subject_id!r} to")
        if subject_kind == "device":
            exists = self.db.repos.entities.get_device(subject_id) is not None
        elif subject_kind == "component":
            exists = any(
                str(row["component_id"]) == subject_id
                for row in self.db.repos.entities.components()
            )
        else:  # unknown_profile
            exists = any(
                str(row["profile_id"]) == subject_id
                for row in self.db.repos.residual.profiles()
            )
        if not exists:
            raise NotFound(f"no {subject_kind} {subject_id!r} to map")

    def _new_mapping_edge_id(self, declaration: MappingEdgeDeclaration) -> str:
        """A deterministic id that no stored mapping edge already uses."""
        fields = declaration.fields
        try:
            taken = self.db.repos.mapping.mapping_edge_ids()
        except Exception:  # noqa: BLE001 - no S15 source: nothing is taken
            taken = set()
        return mapping_edge_id_for(
            str(fields["subject_kind"]),
            str(fields["subject_id"]),
            str(fields["endpoint_id"]),
            taken=taken,
        )


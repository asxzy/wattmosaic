"""Implementation of the :class:`~wattmosaic_engine.runtime.interfaces.VersionService`
Protocol over the S14 (topology) and S15 (mapping) repositories (D1).

Invariants (rule 20, HB §14):

* topology, mapping and model versions are independent — promoting one never
  changes the others, and the model-set id is injected from L1's registry;
* every version is append-only — ``propose_*`` inserts a ``candidate`` whose
  parent is the currently active version; ``promote_*`` marks it active and the
  previous active version superseded in one transaction; ``rollback`` creates a
  *new* version copying the target's edge set with a ``rollback_of`` marker and
  never reactivates rows in place;
* ``as_of(t)`` derives from version activation timestamps — the triple that was
  current at ``t`` — so old evidence keeps resolving with its old versions;
* topology and mapping views are cached per version id and are immutable
  snapshots of the edge set frozen at proposal time;
* ``mark_suspected`` moves affected edges to SUSPECTED_CHANGE and appends an
  append-only history ledger row (a SUSPECTED ``ConfigurationEvent`` carrying
  the affected edge ids) — the current edge row is never deleted.

Production dependencies are only the K00/K03 contracts, the K08 runtime
interfaces and the S14/S15 repositories.  No wall clock is read here (a
``Clock`` callable is injected), no DB connection is opened here and
``runtime.fakes`` is never imported.  Mapping-version/edge writes use the
injected S15 repository's ``_conn``/``_lock`` seams; S14 already exposes full
CRUD methods.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from types import MappingProxyType
from typing import Any, Protocol, runtime_checkable

from wattmosaic_engine.contracts import (
    ConfigurationEvent,
    EdgeEvidence,
    EdgeLifecycleV3,
    MappingEdge,
    TopologyEdgeState,
    TopologyEdgeV3,
    VersionTriple,
)
from wattmosaic_engine.runtime.interfaces import Clock, MappingView, TopologyView

_LOGGER = logging.getLogger(__name__)

# --------------------------------------------------------------------------- #
# Injected repository seams (satisfied by db.repos.topology_v3 / .mapping).
# --------------------------------------------------------------------------- #


@runtime_checkable
class _TopologyRepo(Protocol):
    def active_version(self) -> dict[str, Any] | None: ...

    def versions(self) -> list[dict[str, Any]]: ...

    def insert_version(self, version: Any) -> None: ...

    def set_active(self, version_id: str) -> None: ...

    def edges(
        self, version_id: str | None = None, lifecycles: Any = None
    ) -> list[dict[str, Any]]: ...

    def upsert_edge(self, edge: Any) -> None: ...

    def edge_history(self, edge_id: str) -> list[dict[str, Any]]: ...

    def append_configuration_event(self, event: Any) -> None: ...


@runtime_checkable
class _MappingRepo(Protocol):
    def active_mapping_version_id(self) -> str: ...

    def mapping_edges(
        self, version_id: str, subject_id: str | None = None, endpoint_id: str | None = None
    ) -> list[dict[str, Any]]: ...


class VersionConflictError(RuntimeError):
    """Raised when a promote loses the optimistic parent check.

    Two proposals can be in flight against the same active parent.  The first
    promote wins; the second sees that the parent has changed and fails clearly
    instead of silently overwriting the winner.
    """

    def __init__(
        self,
        kind: str,
        version_id: str,
        expected_parent: str | None,
        actual_parent: str | None,
    ) -> None:
        self.kind = kind
        self.version_id = version_id
        self.expected_parent = expected_parent
        self.actual_parent = actual_parent
        super().__init__(
            f"{kind} version {version_id!r} promoted on stale parent "
            f"{expected_parent!r} (now {actual_parent!r})"
        )


# --------------------------------------------------------------------------- #
# Immutable views.
# --------------------------------------------------------------------------- #


def _value(item: Any) -> Any:
    return getattr(item, "value", item) if item is not None else None


class _FrozenTopologyView:
    """An immutable :class:`TopologyView` over a frozen edge snapshot.

    Edges are stored in a tuple of :class:`TopologyEdgeV3` contracts, so a
    caller can neither mutate the returned collection nor replace the view's
    edge set.  The view deliberately does not expose a mutable ``edges_all``.
    """

    __slots__ = ("_edges",)

    def __init__(self, edges: Sequence[TopologyEdgeV3]) -> None:
        object.__setattr__(self, "_edges", tuple(edges))

    def edges(self, lifecycles: Any = None) -> tuple[TopologyEdgeV3, ...]:
        if lifecycles is None:
            return self._edges
        wanted = frozenset(_value(item) for item in lifecycles)
        return tuple(edge for edge in self._edges if _value(edge.lifecycle) in wanted)

    def _contains(self, lifecycles: Any) -> tuple[TopologyEdgeV3, ...]:
        wanted = frozenset(_value(item) for item in lifecycles)
        return tuple(
            edge
            for edge in self._edges
            if _value(edge.relation) == "contains" and _value(edge.lifecycle) in wanted
        )

    def parent(self, reader_id: str, lifecycles: Any = ("structural", "confirmed")) -> str | None:
        for edge in self._contains(lifecycles):
            if edge.target_endpoint_id == reader_id:
                return edge.source_endpoint_id
        return None

    def ancestors(self, reader_id: str, lifecycles: Any = ("structural", "confirmed")) -> tuple[str, ...]:
        result: list[str] = []
        seen = {reader_id}
        current = self.parent(reader_id, lifecycles)
        while current is not None and current not in seen:
            result.append(current)
            seen.add(current)
            current = self.parent(current, lifecycles)
        return tuple(result)

    def children(self, reader_id: str, lifecycles: Any = ("structural", "confirmed")) -> tuple[str, ...]:
        wanted = frozenset(_value(item) for item in lifecycles)
        return tuple(
            edge.target_endpoint_id
            for edge in self._edges
            if edge.source_endpoint_id == reader_id
            and _value(edge.relation) == "contains"
            and _value(edge.lifecycle) in wanted
        )

    def soft_alternatives(self) -> tuple[TopologyEdgeV3, ...]:
        return self.edges((TopologyEdgeState.PROVISIONAL,))


#: Mapping lifecycles that are not observable pairs at all (HB §4.3).
_HIDDEN_MAPPING_LIFECYCLES = frozenset({"retired", "rejected"})


class _FrozenMappingView:
    """An immutable :class:`MappingView` over a frozen mapping-edge snapshot.

    Retired and rejected edges remain in ``edges()`` (the configuration
    workflow reads the full edge listing) but are absent from the observable
    pairs (``subjects_on`` / ``most_specific_reader``), so they never wire a
    row in the observation operator or a cell in the matrix (item 30).
    """

    __slots__ = ("_edges", "_pairs", "_lifecycles")

    def __init__(self, edges: Sequence[MappingEdge]) -> None:
        ordered = tuple(edges)
        visible = [
            edge
            for edge in ordered
            if _value(edge.lifecycle) not in _HIDDEN_MAPPING_LIFECYCLES
        ]
        object.__setattr__(self, "_edges", ordered)
        object.__setattr__(
            self,
            "_pairs",
            MappingProxyType(
                {(edge.subject_kind, edge.subject_id): edge.endpoint_id
                 for edge in visible}
            ),
        )
        lifecycles: dict[tuple[str, str], Any] = {}
        for edge in visible:
            key = (edge.subject_kind, edge.subject_id)
            # A CONFIRMED edge wins over a candidate/provisional duplicate for
            # the same subject; otherwise the first visible edge is reported.
            if key not in lifecycles or _value(edge.lifecycle) == "confirmed":
                lifecycles[key] = edge.lifecycle
        object.__setattr__(
            self, "_lifecycles", MappingProxyType(lifecycles)
        )

    def edges(self) -> tuple[MappingEdge, ...]:
        """Every mapping edge of this version (including retired/rejected).

        T7's default candidate mapping is "the current mapping view's edges";
        without this read it proposed an *empty* mapping version, so promoting
        any confirmed relocation dropped every mapping edge of the install.
        """
        return self._edges

    def subjects_on(self, reader_id: str) -> tuple[tuple[str, str], ...]:
        return tuple(sorted(subject for subject, reader in self._pairs.items() if reader == reader_id))

    def most_specific_reader(self, subject: tuple[str, str]) -> str | None:
        return self._pairs.get((subject[0], subject[1]))

    def edge_lifecycle(self, subject: tuple[str, str]) -> EdgeLifecycleV3 | None:
        """The observable mapping edge lifecycle for ``subject``, if any."""
        value = self._lifecycles.get((subject[0], subject[1]))
        if value is None:
            return None
        try:
            return EdgeLifecycleV3(_value(value))
        except ValueError:
            return None


# --------------------------------------------------------------------------- #
# Row <-> contract helpers.
# --------------------------------------------------------------------------- #


#: Field names of the one evidence model both edge contracts carry.  Read from
#: the model itself (never a hand-maintained list) so a new evidence field is
#: accepted at the deserialisation boundary the moment it is declared.
_EVIDENCE_FIELDS = frozenset(EdgeEvidence.model_fields)


def edge_evidence_payload(value: Any) -> dict[str, Any]:
    """Decode a stored evidence blob, dropping keys that are not evidence fields.

    Stored rows can carry keys no contract version ever accepted: migration 14
    backfilled edges with ``{"source": "ct_channels.parent_ct_id"}`` (and the
    paired/alias/``topology_relations`` variants), migration 15 did the same for
    mapping edges, and migration 29 copied the whole dict forward when it seeded
    the decay weights.  ``Model`` forbids extra keys, so splatting such a row
    into a contract made the engine die at startup -- one legacy row was enough
    to take the whole install down (production outage, 16 paired CT channels).

    Legacy data is therefore sanitised *on read*: only keys that are fields of
    the target evidence model survive, with their values untouched.  The
    ``extra="forbid"`` policy itself is untouched, so a genuine contract
    violation anywhere else still raises.  Cheap by construction: one set
    membership test per key, and a clean dict (the common case) is returned after
    the single shallow copy with no rebuild.

    Every stored-row read path that rebuilds an edge goes through this
    (``_edge_contract``, ``_map_edge_contract`` and the core read helpers), so
    migration 31 is a repair, never a boot prerequisite.
    """
    evidence: dict[str, Any]
    if isinstance(value, str):
        try:
            decoded = json.loads(value or "{}")
        except (TypeError, ValueError):
            return {}
        evidence = dict(decoded) if isinstance(decoded, dict) else {}
    elif isinstance(value, dict):
        evidence = dict(value)
    elif isinstance(value, EdgeEvidence):
        # A caller may already hold the contract object; its own fields are the
        # allowed set by definition, so nothing is lost.  Only the fields the
        # caller actually set are carried over, so no defaults are materialised
        # that the stored blob did not have.
        evidence = value.model_dump(mode="python", exclude_unset=True)
    else:
        return {}
    if all(key in _EVIDENCE_FIELDS for key in evidence):
        return evidence
    return {key: item for key, item in evidence.items() if key in _EVIDENCE_FIELDS}


#: Smallest interval between ``valid_from`` and a derived closing bound.
_CLOSING_INTERVAL = timedelta(microseconds=1)


def _parse_edge_stamp(value: Any) -> datetime | None:
    """Parse a stored edge timestamp (ISO string or datetime) as UTC-aware."""
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    return parsed.astimezone(UTC) if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def edge_valid_until(row: Mapping[str, Any], evidence: Any = None) -> Any:
    """The edge's stored ``valid_until``, tolerantly closed when a RETIRED row lacks it.

    ``TopologyEdgeV3`` refuses a RETIRED edge without ``valid_until``.  An older
    writer (the T5 ``_settle`` declared-pair/alias stage) moved rows to RETIRED
    with only ``lifecycle`` updated, so seven live rows had ``valid_until IS
    NULL`` and every read that rebuilt their contract answered HTTP 400.  The
    write path and migration v035 close those rows; this read-side fallback
    means a row that slipped through (or is read before its migration) still
    loads.  The closing bound is derived only from the row's own record -- the
    latest evidence timestamp strictly after ``valid_from``, else
    ``valid_from + 1 us`` -- so RETIRED stays RETIRED and stays out of every
    in-force edge set.  Non-RETIRED rows and already-closed rows are untouched.
    """
    until = row.get("valid_until")
    if until is not None:
        return until
    lifecycle = row.get("lifecycle")
    lifecycle = getattr(lifecycle, "value", lifecycle)
    if str(lifecycle).lower() != "retired":
        return None
    start = _parse_edge_stamp(row.get("valid_from"))
    if start is None:
        return None
    payload = evidence
    if payload is None:
        payload = row.get("evidence", row.get("evidence_json", {}))
    if isinstance(payload, EdgeEvidence):
        payload = payload.model_dump(mode="python")
    elif isinstance(payload, str):
        try:
            payload = json.loads(payload or "{}")
        except (TypeError, ValueError):
            payload = {}
    stamps: list[datetime] = []
    if isinstance(payload, dict):
        for key in ("last_support_at", "last_conflict_at"):
            stamp = _parse_edge_stamp(payload.get(key))
            if stamp is not None and stamp > start:
                stamps.append(stamp)
    return max(stamps) if stamps else start + _CLOSING_INTERVAL


def _edge_contract(row: dict[str, Any]) -> TopologyEdgeV3:
    """Rebuild a :class:`TopologyEdgeV3` from an S14 repository row."""
    evidence = edge_evidence_payload(row.get("evidence", row.get("evidence_json", {})))
    return TopologyEdgeV3(
        edge_id=str(row["edge_id"]),
        relation=row["relation"],
        source_endpoint_id=row["source_endpoint_id"],
        target_endpoint_id=row["target_endpoint_id"],
        lifecycle=row["lifecycle"],
        declared_by=row["declared_by"],
        beta=row.get("beta"),
        beta_basis=row.get("beta_basis"),
        evidence=EdgeEvidence(**evidence),
        valid_from=row["valid_from"],
        valid_until=edge_valid_until(row, evidence),
        pinned=bool(row.get("pinned", False)),
    )


def _map_edge_contract(row: dict[str, Any]) -> MappingEdge:
    """Rebuild a :class:`MappingEdge`; ``evidence`` is sanitised like a topology edge.

    Mapping edges carry the same :class:`EdgeEvidence` model and were backfilled
    with the same legacy ``{"source": ...}`` blob by migration 15, so they had
    exactly the same crash exposure.
    """
    return MappingEdge(
        mapping_edge_id=str(row["mapping_edge_id"]),
        subject_kind=row["subject_kind"],
        subject_id=row["subject_id"],
        endpoint_id=row["endpoint_id"],
        observability=row["observability"],
        lifecycle=row["lifecycle"],
        declared_by=row["declared_by"],
        evidence=EdgeEvidence(**edge_evidence_payload(row.get("evidence", row.get("evidence_json", {})))),
        valid_from=row["valid_from"],
        valid_until=row.get("valid_until"),
    )


def _decode_ids(row: dict[str, Any]) -> list[str]:
    """Edge ids from a version row, whether decoded or still JSON-encoded."""
    if "edge_ids" in row:
        return list(row["edge_ids"])
    raw = row.get("edge_ids_json", "[]")
    if isinstance(raw, str):
        return list(json.loads(raw or "[]"))
    return list(raw or [])


def _digest(ids: list[str]) -> str:
    payload = json.dumps(sorted(ids), separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _iso(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.isoformat()


def _as_utc(value: str | datetime) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


# --------------------------------------------------------------------------- #
# The service.
# --------------------------------------------------------------------------- #


class VersionService:
    """The single owner of the topology and mapping version lifecycles.

    ``topology_repo`` and ``mapping_repo`` are the S14/S15 repositories
    (``db.repos.topology_v3`` / ``db.repos.mapping``).  ``clock`` is an injected
    callable returning the current UTC ``datetime`` — production code never
    reads the wall clock.  ``model_set_id`` is the L1 registry's model-set id
    for the current model versions; it is injected here and copied verbatim into
    every assembled triple (the model lifecycle is not owned by this service).
    :meth:`bind_model_set` replaces the injected constant with a live source
    (the registry), so a model activation is reported by :meth:`current`, and
    optionally a history lookup so :meth:`as_of` reports the set active at ``t``.

    :meth:`add_listener` registers a callback fired after *every* topology or
    mapping activation this service performs (promotion, rollback, and the
    declared configuration events that promote through it), so consumers that
    stamp the triple (P5 grouping) refresh from one place.
    """

    def __init__(
        self,
        topology_repo: _TopologyRepo,
        mapping_repo: _MappingRepo,
        *,
        clock: Clock,
        model_set_id: str,
        matrix_store: Any | None = None,
    ) -> None:
        self._topo = topology_repo
        self._map = mapping_repo
        self._clock = clock
        self._model_set_id = model_set_id
        self._model_set_source: Callable[[], str] | None = None
        self._model_set_history: Callable[[datetime], str] | None = None
        self._listeners: list[Callable[[str, str], None]] = []
        self._matrix_store = matrix_store
        self._topo_views: dict[str, _FrozenTopologyView] = {}
        self._map_views: dict[str, _FrozenMappingView] = {}
        self._events: dict[str, ConfigurationEvent] = {}
        # dev.69 item 460: captures the per-version snapshot (edges, placements,
        # edge facts) at creation so reads never recompute from the live ledger.
        # Composition injects it; a service without one pins nothing and reads
        # stay live (labelled ``live_diagnostics``).
        self._topology_snapshot_provider: Callable[[Sequence[TopologyEdgeV3]], dict[str, Any] | None] | None = None
        # Activation timestamps: when a version became active.  Pre-existing
        # (backfilled) versions are seeded from their created_at; promotions and
        # rollbacks record the injected clock, so as_of(t) reflects activation
        # rather than proposal time.
        self._topo_activated: dict[str, datetime] = {
            str(row["version_id"]): _as_utc(row["created_at"])
            for row in self._topo.versions()
            if row.get("created_at") is not None
        }
        self._map_activated: dict[str, datetime] = {
            str(row["version_id"]): _as_utc(row["created_at"])
            for row in self._mapping_versions()
            if row.get("created_at") is not None
        }
        active = self._topo.active_version()
        if active is not None:
            self._topo_activated[str(active["version_id"])] = _as_utc(active["created_at"])
        active_map = self._map.active_mapping_version_id()
        self._map_activated[active_map] = min(
            self._map_activated.get(active_map, datetime.max.replace(tzinfo=UTC)),
            self._clock(),
        )

    @property
    def matrix_store(self) -> Any | None:
        """The M2 matrix store whose cells a configuration event marks, if any."""
        return self._matrix_store

    def bind_topology_snapshot(
        self,
        provider: Callable[[Sequence[TopologyEdgeV3]], dict[str, Any] | None] | None,
    ) -> None:
        """Inject the per-version snapshot capture (composition only, item 460).

        ``provider(edges)`` is called once in :meth:`propose_topology` and its
        returned dict is stored in the version's ``metadata_json``.  ``None``
        unbinds and leaves new versions unpinned.
        """
        self._topology_snapshot_provider = provider

    # -- triple assembly ---------------------------------------------------- #

    def bind_model_set(
        self,
        source: Callable[[], str] | None,
        history: Callable[[datetime], str] | None = None,
    ) -> None:
        """Read the model-set id from ``source`` (L1's registry) from now on.

        The model lifecycle stays L1's: this service only *reports* the id the
        registry derives from its persisted active set (content-derived, so it
        is deterministic and identical after a restart).  ``history(t)`` is the
        id of the set that was active at ``t`` (derived from the timestamped
        model event log) and backs :meth:`as_of`.  ``None`` unbinds and falls
        back to the injected constant.
        """
        self._model_set_source = source
        self._model_set_history = history if source is not None else None
        if source is not None:
            self._model_set_id = str(source())

    def _model_set_at(self, at: datetime) -> str:
        history = self._model_set_history
        if history is not None:
            return str(history(at))
        return self._current_model_set_id()

    # -- change notification ------------------------------------------------ #

    def add_listener(self, callback: Callable[[str, str], None]) -> None:
        """Call ``callback(kind, version_id)`` after a topology/mapping activation.

        ``kind`` is ``"topology"`` or ``"mapping"``.  Registering the same
        callable twice is a no-op.  A failing listener is logged, never raised
        into the promotion that has already committed.
        """
        if callback not in self._listeners:
            self._listeners.append(callback)

    def remove_listener(self, callback: Callable[[str, str], None]) -> None:
        if callback in self._listeners:
            self._listeners.remove(callback)

    def _notify(self, kind: str, version_id: str) -> None:
        for callback in tuple(self._listeners):
            try:
                callback(kind, version_id)
            except Exception:  # noqa: BLE001 - the activation already committed
                _LOGGER.exception("version listener failed for %s %s", kind, version_id)

    def _current_model_set_id(self) -> str:
        source = self._model_set_source
        if source is not None:
            self._model_set_id = str(source())
        return self._model_set_id

    def current(self) -> VersionTriple:
        topo = self._topo.active_version()
        topology_id = str(topo["version_id"]) if topo is not None else "topo-1"
        mapping_id = str(self._map.active_mapping_version_id())
        return VersionTriple(
            topology_version_id=topology_id,
            mapping_version_id=mapping_id,
            model_set_id=self._current_model_set_id(),
        )

    def as_of(self, at: datetime | str) -> VersionTriple:
        """The triple that was current at ``at``, derived from activation times.

        ``at`` may also be a *topology version id* (HB §14 "the prior version is
        readable"): in that case the triple assembled from that version and its
        sibling mapping/model ids at activation time is returned.

        For each lifecycle we pick the version that was active at ``at``: the
        latest version whose activation timestamp is at or before ``at``.  A
        version's activation is recorded by this service at promote/rollback
        time (using the injected clock); pre-existing (backfilled) versions are
        seeded from their ``created_at``.  Ties break on the monotone version
        number, so the answer is deterministic.  The model-set id comes from the
        bound registry history (the set active at ``at``, from the timestamped
        model event log); without a bound history the current (bound or
        injected) value is used.
        """
        if isinstance(at, str):
            # A version-id lookup: honour the prior version explicitly rather
            # than parsing it as a timestamp (HB §14 step 10).
            rows = self._topo.versions()
            target = next((row for row in rows if str(row["version_id"]) == at), None)
            stamp = self._topo_activated.get(at)
            if target is None or stamp is None:
                return self.current()
            return VersionTriple(
                topology_version_id=at,
                mapping_version_id=self._as_of_version(
                    self._mapping_versions(), self._map_activated, stamp, "map-1"
                ),
                model_set_id=self._model_set_at(stamp),
            )
        topo_id = self._as_of_version(self._topo.versions(), self._topo_activated, at, "topo-1")
        map_id = self._as_of_version(self._mapping_versions(), self._map_activated, at, "map-1")
        return VersionTriple(
            topology_version_id=topo_id,
            mapping_version_id=map_id,
            model_set_id=self._model_set_at(_as_utc(at)),
        )

    @staticmethod
    def _as_of_version(
        rows: list[dict[str, Any]],
        activated: dict[str, datetime],
        at: datetime,
        fallback: str,
    ) -> str:
        candidates: list[tuple[datetime, int, str]] = []
        for row in rows:
            version_id = str(row["version_id"])
            stamp = activated.get(version_id)
            if stamp is None or stamp > at:
                continue
            candidates.append((stamp, int(row.get("number", 0)), version_id))
        if not candidates:
            return fallback
        return max(candidates, key=lambda item: (item[0], item[1]))[2]

    def topology_version_id(self) -> str:
        return self.current().topology_version_id

    def mapping_version_id(self) -> str:
        return self.current().mapping_version_id

    def model_version_id(self, subject_id: str | None = None) -> str:
        """The injected model-set id (models are L1's lifecycle, not D1's).

        ``subject_id`` is accepted for callers that ask for a specific device's
        model version; the id is a set id from L1's registry, so the same value
        is returned for every subject.  No power-model write API is touched.
        """
        return self._current_model_set_id()

    # -- views ------------------------------------------------------------- #

    def topology_view(self, version_id: str) -> TopologyView:
        cached = self._topo_views.get(version_id)
        if cached is not None:
            return cached
        # dev.69 item 460: a pinned version owns the edges it was created with;
        # the mutable table is only a fallback for legacy/unpinned rows.
        from .topology_pin import edges_from_snapshot, snapshot_from_repo

        pinned = snapshot_from_repo(self._topo, version_id)
        if pinned is not None:
            edges = edges_from_snapshot(pinned)
        else:
            edges = [_edge_contract(row) for row in self._topo.edges(version_id)]
        view = _FrozenTopologyView(edges)
        self._topo_views[version_id] = view
        return view

    def mapping_view(self, version_id: str) -> MappingView:
        cached = self._map_views.get(version_id)
        if cached is not None:
            return cached
        edges = [_map_edge_contract(row) for row in self._map.mapping_edges(version_id)]
        view = _FrozenMappingView(edges)
        self._map_views[version_id] = view
        return view

    # -- configuration events ---------------------------------------------- #

    def record_configuration_event(self, ev: ConfigurationEvent) -> str:
        """Record an event once; re-detecting the same event is a no-op.

        Self-healing detectors derive event ids from what they detected (e.g.
        ``evt-inferred-reader_removal-<reader>``), so a later detector cycle,
        or one after a restart, re-detects the same event.  Events are
        immutable: the stored one stands and no second row is inserted.
        """
        has = getattr(self._topo, "has_configuration_event", None)
        if ev.event_id in self._events or (has is not None and has(ev.event_id)):
            self._events.setdefault(ev.event_id, ev)
            return ev.event_id
        self._topo.append_configuration_event(ev)
        self._events[ev.event_id] = ev
        return ev.event_id

    def mark_suspected(
        self,
        change_event_id: str,
        edge_ids: Sequence[str],
        mapping_edge_ids: Sequence[str],
    ) -> None:
        """Move affected lifecycles to SUSPECTED_CHANGE and append history.

        The topology/mapping edge tables carry one current row per edge id; the
        append-only history of *when* an edge became suspect is the
        ``configuration_events`` ledger.  We append a SUSPECTED
        :class:`ConfigurationEvent` listing the affected edge ids (a new row,
        never an edit of the original event), and flip each current edge row's
        lifecycle to SUSPECTED_CHANGE in place — the edge row is retained, not
        deleted, and old versions still reference it.
        """
        at = self._clock()
        source = self._events.get(change_event_id)
        history_event = ConfigurationEvent(
            event_id=f"{change_event_id}:suspected",
            kind=source.kind if source is not None else "measurement_scope_change",
            detection=source.detection if source is not None else "inferred",
            status="suspected",
            affected_edge_ids=list(edge_ids),
            affected_mapping_edge_ids=list(mapping_edge_ids),
            created_at=at,
        )
        # A re-detected change re-marks the same event: the history row is
        # immutable and written once (it raised IntegrityError live).
        has = getattr(self._topo, "has_configuration_event", None)
        if has is None or not has(history_event.event_id):
            self._topo.append_configuration_event(history_event)

        for edge_id in edge_ids:
            rows = self._topo.edge_history(edge_id)
            if not rows:
                continue
            current = rows[-1]
            suspected = dict(current)
            suspected["lifecycle"] = TopologyEdgeState.SUSPECTED_CHANGE.value
            self._topo.upsert_edge(suspected)

        for mapping_edge_id in mapping_edge_ids:
            rows = self._mapping_edge_rows(mapping_edge_id)
            if not rows:
                continue
            current = rows[-1]
            self._conn_execute(
                "UPDATE mapping_edges SET lifecycle=? WHERE mapping_edge_id=?",
                (EdgeLifecycleV3.SUSPECTED_CHANGE.value, mapping_edge_id),
                self._map,
            )

        self._topo_views.clear()
        self._map_views.clear()

    # -- propose / promote / rollback --------------------------------------- #

    def propose_topology(
        self, edges: Sequence[TopologyEdgeV3], change_event_id: str | None
    ) -> str:
        edge_ids = self._store_topology_edges(edges)
        metadata: dict[str, Any] = {}
        provider = self._topology_snapshot_provider
        if provider is not None:
            try:
                snapshot = provider(list(edges))
            except Exception:  # noqa: BLE001 - a failed capture must not block a proposal
                _LOGGER.exception("topology snapshot capture failed; version stays unpinned")
                snapshot = None
            if isinstance(snapshot, Mapping):
                metadata["snapshot"] = dict(snapshot)
        return self._append_topology_version(
            edge_ids, change_event_id=change_event_id, digest=_digest(edge_ids), metadata=metadata
        )

    def promote_topology(self, version_id: str, reason: str) -> None:
        self._promote_topology(version_id)

    def propose_mapping(
        self, edges: Sequence[MappingEdge], change_event_id: str | None
    ) -> str:
        edge_ids = self._store_mapping_edges(edges)
        return self._append_mapping_version(edge_ids, "candidate", change_event_id)

    def propose_mapping_ids(
        self, edge_ids: Sequence[str], change_event_id: str | None
    ) -> str:
        """Append a candidate mapping version over *already stored* edge ids.

        ``propose_mapping`` writes its edges with ``INSERT OR REPLACE``, which is
        what a relocation or an auto placement wants (it updates an existing
        edge's lifecycle).  A declarative write must never rewrite a row another
        writer stored, so it stores exactly one new row itself and appends the
        version here: this method touches no edge row at all, it only records
        which ids the new version references.  The version is a candidate until
        :meth:`promote_mapping` makes it current.
        """
        ids = sorted({str(edge_id) for edge_id in edge_ids})
        return self._append_mapping_version(ids, "candidate", change_event_id)

    def promote_mapping(self, version_id: str, reason: str) -> None:
        self._promote_mapping(version_id)

    def rollback(self, kind: str, to_version_id: str) -> str:
        """Append a new version copying ``to_version_id``'s edge set.

        The new version carries a ``rollback_of`` marker and becomes active; the
        target's row and every other row are left untouched (no in-place
        reactivation).  The marker lives in ``metadata_json`` for topology and
        in the nullable ``change_event_id`` column for mapping (the S15 schema
        has no metadata column).
        """
        if kind == "topology":
            rows = self._topo.versions()
            target = next((row for row in rows if row["version_id"] == to_version_id), None)
            if target is None:
                raise ValueError(f"unknown topology version: {to_version_id!r}")
            edge_ids = _decode_ids(target)
            digest = str(target.get("digest") or _digest(edge_ids))
            # A rollback restores the target version's own facts: honour its
            # pinned snapshot instead of inventing a new one from the live
            # ledger.  An unpinned target stays unpinned (live).
            metadata: dict[str, Any] = {"rollback_of": to_version_id}
            target_metadata = target.get("metadata")
            if isinstance(target_metadata, Mapping) and isinstance(
                target_metadata.get("snapshot"), Mapping
            ):
                metadata["snapshot"] = dict(target_metadata["snapshot"])
            # Allocate + activate as one critical section so no concurrent
            # promote can slip in between and be silently superseded.
            with _lock_of(self._topo):
                new_id = self._append_topology_version(
                    edge_ids,
                    change_event_id=None,
                    digest=digest,
                    metadata=metadata,
                )
                self._topo.set_active(new_id)
                self._topo_activated[new_id] = self._clock()
            self._notify("topology", new_id)
            return new_id
        if kind == "mapping":
            rows = self._mapping_versions()
            target = next((row for row in rows if row["version_id"] == to_version_id), None)
            if target is None:
                raise ValueError(f"unknown mapping version: {to_version_id!r}")
            edge_ids = list(json.loads(target.get("mapping_edge_ids_json") or "[]"))
            digest = str(target.get("digest") or _digest(edge_ids))
            with _lock_of(self._map):
                new_id = self._append_mapping_version(
                    edge_ids, "candidate", f"rollback:{to_version_id}", digest=digest
                )
                self._activate_mapping_locked(new_id)
                self._map_activated[new_id] = self._clock()
            self._notify("mapping", new_id)
            return new_id
        raise ValueError(f"unknown version kind: {kind!r}")

    # -- internals ---------------------------------------------------------- #

    def _promote_topology(self, version_id: str) -> None:
        # The parent check and the activation are one critical section under the
        # repository's (re-entrant) writer lock, which ``set_active`` re-takes: a
        # concurrent promote landing between them would otherwise be silently
        # superseded instead of raising VersionConflictError.  Listeners are
        # notified after the lock is released.
        with _lock_of(self._topo):
            rows = {row["version_id"]: row for row in self._topo.versions()}
            target = rows.get(version_id)
            if target is None:
                raise ValueError(f"unknown topology version: {version_id!r}")
            expected = target.get("parent_version_id")
            active = self._topo.active_version()
            actual = str(active["version_id"]) if active is not None else None
            if actual != expected:
                raise VersionConflictError("topology", version_id, expected, actual)
            if target.get("status") == "active":
                return
            self._topo.set_active(version_id)
            self._topo_activated[version_id] = self._clock()
        self._notify("topology", version_id)

    def _promote_mapping(self, version_id: str) -> None:
        conn = self._conn(self._map)
        if conn is None:
            raise RuntimeError("mapping repository has no connection")
        # Check-then-activate in one critical section (see ``_promote_topology``).
        with _lock_of(self._map):
            row = conn.execute(
                "SELECT parent_version_id, status FROM mapping_versions WHERE version_id=?",
                (version_id,),
            ).fetchone()
            if row is None:
                raise ValueError(f"unknown mapping version: {version_id!r}")
            expected = row[0]
            actual = self._active_mapping_row_id(conn)
            if actual != expected:
                raise VersionConflictError("mapping", version_id, expected, actual)
            if row[1] == "active":
                return
            self._activate_mapping_locked(version_id)
            self._map_activated[version_id] = self._clock()
        self._notify("mapping", version_id)

    @staticmethod
    def _conn(repo: Any) -> Any:
        return getattr(repo, "_conn", None)

    @staticmethod
    def _conn_execute(sql: str, params: tuple[Any, ...], repo: Any) -> None:
        conn = VersionService._conn(repo)
        if conn is None:
            return
        with _lock_of(repo):
            conn.execute(sql, params)

    @staticmethod
    def _conn_fetchall(sql: str, params: tuple[Any, ...], repo: Any) -> list[dict[str, Any]]:
        """Run a read on the repository's shared connection under its lock.

        The shared ``sqlite3`` connection is used from the loop thread and the
        background executor alike.  An unlocked read races every other statement
        on that connection: the same SQL text run from two threads at once shares
        one cached prepared statement, and one reader's result set is reset under
        it -- it comes back *empty* (Z12: the Z9 matrix reconciler's
        ``_mapping_versions`` read made a concurrent ``propose_mapping`` compute
        ``map-1`` again).  Every read of the shared connection takes the lock.
        """
        conn = VersionService._conn(repo)
        if conn is None:
            return []
        with _lock_of(repo):
            rows = conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def _mapping_versions(self) -> list[dict[str, Any]]:
        return self._conn_fetchall(
            "SELECT version_id, number, parent_version_id, mapping_edge_ids_json, status, "
            "change_event_id, created_at, digest FROM mapping_versions ORDER BY number",
            (),
            self._map,
        )

    def _mapping_edge_rows(self, edge_id: str) -> list[dict[str, Any]]:
        return self._conn_fetchall(
            "SELECT * FROM mapping_edges WHERE mapping_edge_id=? ORDER BY valid_from",
            (edge_id,),
            self._map,
        )

    @staticmethod
    def _active_mapping_row_id(conn: Any) -> str | None:
        """The stored active mapping version id, or ``None`` (caller holds the lock).

        Unlike the repository's ``active_mapping_version_id`` this never falls
        back to an invented ``"map-1"``: a version's parent must be a real row,
        or a proposal on an empty table would name itself as its own parent.
        """
        row = conn.execute(
            "SELECT version_id FROM mapping_versions WHERE status='active' "
            "ORDER BY number DESC LIMIT 1"
        ).fetchone()
        return str(row[0]) if row is not None else None

    def _append_mapping_version(
        self,
        edge_ids: list[str],
        status: str,
        change_event_id: str | None,
        *,
        digest: str | None = None,
    ) -> str:
        """Allocate ``map-<n>`` and insert it in one ``BEGIN IMMEDIATE`` transaction.

        The next number (``MAX(number) + 1``), the parent (the active version)
        and the INSERT happen under the writer lock in one transaction, so
        concurrent proposers (loop thread, background executor, another process)
        always get distinct numbers and a parent that exists.
        """
        conn = self._conn(self._map)
        if conn is None:
            raise RuntimeError("mapping repository has no connection")
        with _lock_of(self._map):
            conn.execute("BEGIN IMMEDIATE")
            try:
                number = int(
                    conn.execute(
                        "SELECT COALESCE(MAX(number), 0) + 1 FROM mapping_versions"
                    ).fetchone()[0]
                )
                version_id = f"map-{number}"
                conn.execute(
                    "INSERT INTO mapping_versions(version_id, number, parent_version_id, "
                    "mapping_edge_ids_json, status, change_event_id, created_at, digest) "
                    "VALUES(?,?,?,?,?,?,?,?)",
                    (
                        version_id,
                        number,
                        self._active_mapping_row_id(conn),
                        json.dumps(edge_ids, separators=(",", ":")),
                        status,
                        change_event_id,
                        _iso(self._clock()),
                        digest if digest is not None else _digest(edge_ids),
                    ),
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
        return version_id

    def _append_topology_version(
        self,
        edge_ids: list[str],
        *,
        change_event_id: str | None,
        digest: str,
        metadata: dict[str, Any],
    ) -> str:
        """Allocate ``topo-<n>`` and insert it atomically (``insert_next_version``)."""

        def build(number: int, active_id: str | None) -> dict[str, Any]:
            return {
                "version_id": f"topo-{number}",
                "number": number,
                "parent_version_id": active_id,
                "edge_ids": edge_ids,
                "status": "candidate",
                "change_event_id": change_event_id,
                "created_at": _iso(self._clock()),
                "digest": digest,
                "metadata": metadata,
            }

        allocate = getattr(self._topo, "insert_next_version", None)
        if callable(allocate):
            return str(allocate(build)["version_id"])
        # A repository without the atomic seam (a test double): allocate under
        # its lock so in-process callers still cannot collide.
        with _lock_of(self._topo):
            active = self._topo.active_version()
            version = build(
                self._next_number(self._topo.versions()),
                str(active["version_id"]) if active is not None else None,
            )
            self._topo.insert_version(version)
        return str(version["version_id"])

    def _set_active_mapping(self, version_id: str) -> None:
        """Promote one mapping version to active, superseding the prior, atomically."""
        with _lock_of(self._map):
            self._activate_mapping_locked(version_id)
        self._notify("mapping", version_id)

    def _activate_mapping_locked(self, version_id: str) -> None:
        """The activation transaction; the caller holds the mapping lock."""
        conn = self._conn(self._map)
        if conn is None:
            return
        with _lock_of(self._map):
            conn.execute("BEGIN IMMEDIATE")
            try:
                previous = conn.execute(
                    "SELECT version_id FROM mapping_versions WHERE status='active' "
                    "ORDER BY number DESC LIMIT 1"
                ).fetchone()
                conn.execute(
                    "UPDATE mapping_versions SET status='superseded' WHERE status='active'"
                )
                if previous is not None and previous[0] != version_id:
                    conn.execute(
                        "UPDATE mapping_versions SET parent_version_id=? "
                        "WHERE version_id=? AND parent_version_id IS NULL",
                        (previous[0], version_id),
                    )
                conn.execute(
                    "UPDATE mapping_versions SET status='active' WHERE version_id=?",
                    (version_id,),
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            self._map_views.clear()

    @staticmethod
    def _next_number(rows: list[dict[str, Any]]) -> int:
        return max((int(row.get("number", 0)) for row in rows), default=0) + 1

    def _store_topology_edges(self, edges: Sequence[TopologyEdgeV3]) -> list[str]:
        ids: list[str] = []
        for edge in edges:
            self._topo.upsert_edge(edge)
            ids.append(edge.edge_id)
        return sorted(set(ids))

    def declare_mapping_edge_row(self, edge: MappingEdge) -> None:
        """Append one *new* mapping edge row, never replacing an existing one.

        ``propose_mapping`` writes its edges with ``INSERT OR REPLACE`` (a
        relocation or auto placement updates an existing edge's lifecycle).
        A declarative write must never rewrite another writer's evidence row, so
        it stores its one new edge here: a plain INSERT that fails on a colliding
        id instead of overwriting it.
        """
        conn = self._conn(self._map)
        if conn is None:
            raise RuntimeError("mapping repository has no connection")
        evidence = edge.evidence.model_dump(mode="json")
        self._conn_execute(
            "INSERT INTO mapping_edges(mapping_edge_id, subject_kind, subject_id, "
            "endpoint_id, observability, lifecycle, declared_by, evidence_json, "
            "valid_from, valid_until) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                edge.mapping_edge_id,
                edge.subject_kind,
                edge.subject_id,
                edge.endpoint_id,
                edge.observability.value
                if hasattr(edge.observability, "value")
                else edge.observability,
                edge.lifecycle.value if hasattr(edge.lifecycle, "value") else edge.lifecycle,
                edge.declared_by,
                json.dumps(evidence, separators=(",", ":")),
                _iso(edge.valid_from),
                _iso(edge.valid_until) if edge.valid_until is not None else None,
            ),
            self._map,
        )

    def _store_mapping_edges(self, edges: Sequence[MappingEdge]) -> list[str]:
        ids: list[str] = []
        for edge in edges:
            conn = self._conn(self._map)
            if conn is None:
                continue
            evidence = edge.evidence.model_dump(mode="json")
            self._conn_execute(
                "INSERT OR REPLACE INTO mapping_edges(mapping_edge_id, subject_kind, "
                "subject_id, endpoint_id, observability, lifecycle, declared_by, "
                "evidence_json, valid_from, valid_until) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    edge.mapping_edge_id,
                    edge.subject_kind,
                    edge.subject_id,
                    edge.endpoint_id,
                    edge.observability.value
                    if hasattr(edge.observability, "value")
                    else edge.observability,
                    edge.lifecycle.value if hasattr(edge.lifecycle, "value") else edge.lifecycle,
                    edge.declared_by,
                    json.dumps(evidence, separators=(",", ":")),
                    _iso(edge.valid_from),
                    _iso(edge.valid_until) if edge.valid_until is not None else None,
                ),
                self._map,
            )
            ids.append(edge.mapping_edge_id)
        return sorted(set(ids))


    # -- mapping edge contract reads ---------------------------------------- #
    def mapping_edge(self, subject: str, endpoint: str | None = None) -> MappingEdge | None:
        """The current :class:`MappingEdge` for ``subject`` (and endpoint)."""
        version = self.current().mapping_version_id
        for row in self._map.mapping_edges(version, subject_id=subject):
            if endpoint is None or row["endpoint_id"] == endpoint:
                return _map_edge_contract(row)
        # A retired edge may no longer be referenced by the active version's
        # edge-id list; fall back to a full table scan for history-aware reads.
        query = "SELECT * FROM mapping_edges WHERE subject_id=?"
        params: tuple[Any, ...] = (subject,)
        if endpoint is not None:
            query += " AND endpoint_id=?"
            params = (subject, endpoint)
        query += " ORDER BY valid_from DESC LIMIT 1"
        rows = self._conn_fetchall(query, params, self._map)
        if rows:
            return _map_edge_contract(rows[0])
        return None

    def _all_mapping_edge_rows(self, subject: str) -> list[dict[str, Any]]:
        return self._conn_fetchall(
            "SELECT * FROM mapping_edges WHERE subject_id=? ORDER BY valid_from",
            (subject,),
            self._map,
        )

    def _retire_mapping_edge(self, subject: str, endpoint: str, *, at: datetime) -> None:
        """Retire one mapping edge, giving it a ``valid_until`` (never delete it)."""
        self._conn_execute(
            "UPDATE mapping_edges SET lifecycle=?, valid_until=? "
            "WHERE subject_id=? AND endpoint_id=? AND valid_until IS NULL",
            (
                EdgeLifecycleV3.RETIRED.value,
                _iso(at),
                subject,
                endpoint,
            ),
            self._map,
        )

    def retire_auto_placement_mapping_edges(
        self, *, at: datetime | None = None, ids: Sequence[str] | None = None
    ) -> list[str]:
        """Retire in-force ``auto_placement`` edges, append-only.

        Auto placement is a standing inference; when its plan changes only the
        auto edges that were removed or moved are withdrawn (``lifecycle='retired'``
        and a ``valid_until``) rather than deleted or left in force.  A non-auto
        (user/inference) edge is never touched.  By default every in-force auto
        edge is retired (the wholesale withdrawal used when nothing was placed);
        pass ``ids`` to restrict retirement to those exact auto edges -- an empty
        ``ids`` retires nothing, and non-auto, unknown or already-closed ids are
        ignored.  ``valid_until`` is clamped strictly past ``valid_from`` so a row
        that started at (or after) the supplied instant still carries a valid
        half-open interval; the active mapping version is not changed here (the
        caller appends one referencing the kept edges).  Returns the retired
        ``mapping_edge_id`` values in deterministic order.
        """
        instant = at if at is not None else self._clock()
        rows = self._conn_fetchall(
            "SELECT mapping_edge_id, valid_from FROM mapping_edges "
            "WHERE declared_by='auto_placement' AND valid_until IS NULL "
            "AND lifecycle NOT IN ('rejected', 'retired') ORDER BY mapping_edge_id",
            (),
            self._map,
        )
        if ids is not None:
            wanted = {str(edge_id) for edge_id in ids}
            rows = [row for row in rows if str(row["mapping_edge_id"]) in wanted]
        retired: list[str] = []
        for row in rows:
            start = _as_utc(row["valid_from"])
            stamp = max(instant, start + timedelta(microseconds=1))
            self._conn_execute(
                "UPDATE mapping_edges SET lifecycle=?, valid_until=? "
                "WHERE mapping_edge_id=? AND valid_until IS NULL",
                (
                    EdgeLifecycleV3.RETIRED.value,
                    _iso(stamp),
                    str(row["mapping_edge_id"]),
                ),
                self._map,
            )
            retired.append(str(row["mapping_edge_id"]))
        if retired:
            self._map_views.clear()
        return retired

    # -- declared/inferred change events (T7) ------------------------------- #
    def _emit_configuration_event(self, event: ConfigurationEvent) -> ConfigurationEvent:
        self.record_configuration_event(event)
        return event

    def _change_event(
        self,
        kind: Any,
        *,
        detection: str = "declared",
        affected_endpoint_ids: Sequence[str] = (),
        affected_edge_ids: Sequence[str] = (),
        affected_mapping_edge_ids: Sequence[str] = (),
    ) -> ConfigurationEvent:
        from wattmosaic_engine.contracts import ChangeDetection, ChangeStatus

        event = ConfigurationEvent(
            event_id=f"evt-{kind}-{self._clock().isoformat()}-{len(self._events)}",
            kind=kind,
            detection=ChangeDetection(detection),
            status=ChangeStatus.SUSPECTED,
            affected_endpoint_ids=list(affected_endpoint_ids),
            affected_edge_ids=list(affected_edge_ids),
            affected_mapping_edge_ids=list(affected_mapping_edge_ids),
            created_at=self._clock(),
        )
        return self._emit_configuration_event(event)

    def declare_ct_direction_change(
        self, reader_id: str, *, polarity: str = "inverted"
    ) -> ConfigurationEvent:
        """Record a CT polarity flip as a SUSPECTED event and mark its cells."""
        edges = [
            str(row["edge_id"])
            for row in self._topo.edges()
            if reader_id in (row["source_endpoint_id"], row["target_endpoint_id"])
        ]
        map_edges = [
            row["mapping_edge_id"]
            for row in self._all_mapping_edge_rows_for_endpoint(reader_id)
        ]
        event = self._change_event(
            "ct_direction_change",
            affected_endpoint_ids=[reader_id],
            affected_edge_ids=edges,
            affected_mapping_edge_ids=map_edges,
        )
        self.mark_suspected(event.event_id, edges, map_edges)
        if self._matrix_store is not None:
            self._mark_cells_suspected(reader_id)
        return event

    def _all_mapping_edge_rows_for_endpoint(self, endpoint: str) -> list[dict[str, Any]]:
        return self._conn_fetchall(
            "SELECT * FROM mapping_edges WHERE endpoint_id=? ORDER BY valid_from",
            (endpoint,),
            self._map,
        )

    def _mark_cells_suspected(self, reader_id: str) -> None:
        """Flip all cells on ``reader_id`` to SUSPECTED_CHANGE via M2."""
        from wattmosaic_engine.contracts import MappingStatus

        store = self._matrix_store
        for cell in list(store.cells()):
            if cell.reader_id == reader_id:
                store.set_status(
                    cell,
                    MappingStatus.SUSPECTED_CHANGE.value,
                    at=self._clock(),
                    reason="configuration event: suspected change",
                )

    def declare_calibration_change(
        self, reader_id: str, *, multiplier: float | None = None
    ) -> ConfigurationEvent:
        """Record a calibration change; it is never retroactive."""
        event = self._change_event(
            "calibration_change",
            affected_endpoint_ids=[reader_id],
        )
        self.mark_suspected(event.event_id, [], [])
        return event

    def affected_cells(self, event_id: str) -> list[Any]:
        """The matrix cells whose mapping is SUSPECTED_CHANGE for one event."""
        if self._matrix_store is None:
            return []
        from wattmosaic_engine.contracts import MappingStatus

        event = self._events.get(event_id)
        endpoints = list(event.affected_endpoint_ids) if event is not None else []
        return [
            cell
            for cell in self._matrix_store.cells()
            if cell.reader_id in endpoints
            and cell.mapping.mapping_status == MappingStatus.SUSPECTED_CHANGE
        ]

    def observe_confirming_event(self, event_id: str) -> Any:
        """Add one corroborating event; promote after N independent events."""
        from .workflow import ConfigurationWorkflow

        workflow = getattr(self, "_t7_workflow", None)
        if workflow is None:
            workflow = ConfigurationWorkflow(self, clock=self._clock)
            workflow.register(self._events[event_id])
            record = workflow.record_for(event_id)
            assert record is not None
            # Recreate the suspicion's marking done by declare_ct_direction_change.
            event = self._events[event_id]
            record.affected_endpoints = tuple(event.affected_endpoint_ids)
            record.edge_ids = tuple(event.affected_edge_ids)
            record.mapping_edge_ids = tuple(event.affected_mapping_edge_ids)
            self._t7_workflow = workflow
        else:
            record = workflow.record_for(event_id)
            if record is None:
                record = workflow.record(self._events[event_id])
        # Build candidate versions once, from the current edges.
        topo_candidate = [topo_edge_contract(row) for row in self._topo.edges()]
        map_candidate = [
            _map_edge_contract(row)
            for row in self._map.mapping_edges(self.current().mapping_version_id)
        ]
        return workflow.observe_confirming_event(
            event_id,
            source=f"confirm-{record.corroborations + 1}",
            candidate_topology_edges=topo_candidate,
            candidate_mapping_edges=map_candidate,
        )

    def apply_configuration_event(
        self,
        *,
        kind: str,
        subject: str,
        moved_to: str,
    ) -> ConfigurationEvent:
        """Apply a declared relocation (AT-15: plug moved to another reader).

        The old mapping edge is RETIRED with ``valid_until``; a new PROVISIONAL
        edge is proposed and promoted to CONFIRMED under a new mapping version.
        Topology and model versions are untouched.
        """
        old = self.mapping_edge(subject)
        event = self._change_event(
            kind,
            affected_endpoint_ids=[moved_to],
            affected_mapping_edge_ids=[old.mapping_edge_id] if old is not None else [],
        )
        old_endpoint = old.endpoint_id if old is not None else None
        if old is not None and old_endpoint is not None:
            self._retire_mapping_edge(subject, old_endpoint, at=self._clock())
        # Propose and promote a mapping version containing the new edge.
        new_edges = [
            _map_edge_contract(row)
            for row in self._map.mapping_edges(self.current().mapping_version_id)
            if not (row["subject_id"] == subject and (
                old_endpoint is None or row["endpoint_id"] == old_endpoint
            ))
        ]
        from wattmosaic_engine.contracts import EdgeEvidence, Observability

        new_edges.append(
            MappingEdge(
                mapping_edge_id=f"me::{subject}->{moved_to}",
                subject_kind="device",
                subject_id=subject,
                endpoint_id=moved_to,
                observability=Observability.DIRECT,
                lifecycle=EdgeLifecycleV3.PROVISIONAL,
                declared_by="user",
                evidence=EdgeEvidence(),
                valid_from=self._clock(),
            )
        )
        version_id = self.propose_mapping(new_edges, event.event_id)
        # A new mapping edge starts PROVISIONAL; corroboration confirms it.  For
        # a declared user relocation the edge becomes CONFIRMED before the
        # version activates, so promotion listeners (grouping cache, matrix
        # refresh) observe the confirmed edge rather than a provisional one.
        self._confirm_mapping_edge(subject, moved_to)
        self.promote_mapping(version_id, f"{kind}: {subject} -> {moved_to}")
        return event

    def _confirm_mapping_edge(self, subject: str, endpoint: str) -> None:
        self._conn_execute(
            "UPDATE mapping_edges SET lifecycle=? WHERE subject_id=? AND endpoint_id=?",
            (EdgeLifecycleV3.CONFIRMED.value, subject, endpoint),
            self._map,
        )
        self._map_views.clear()


def topo_edge_contract(row: dict[str, Any]) -> TopologyEdgeV3:
    """Public alias for :func:`_edge_contract` used by the T7 workflow."""
    return _edge_contract(row)


class _NullLock:
    """A no-op context manager for seams without a writer lock."""

    def __enter__(self) -> None:
        return None

    def __exit__(self, *args: Any) -> None:
        return None


def _lock_of(repo: Any) -> Any:
    """The repository's writer lock (the shared ``Database`` RLock), or a no-op."""
    lock = getattr(repo, "_lock", None)
    return lock if lock is not None else _NullLock()


__all__ = ["VersionConflictError", "VersionService"]

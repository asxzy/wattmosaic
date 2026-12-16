r"""Event group formation and late-arrival revision (P5).

Stage 6 of the real-time pipeline.  This module assembles
:class:`~wattmosaic_engine.contracts.EventGroup` objects from three kinds of
sub-event:

* reader steps (:class:`~wattmosaic_engine.contracts.MeasurementEvent`, via their
  immutable P4 :class:`~wattmosaic_engine.contracts.EventEvidence`);
* HA events (:class:`~wattmosaic_engine.contracts.HAEvent`), including ring-held
  unlinked events (DEC-17 — persisted only once their group becomes evidence);
* smart-plug steps (a reader step carrying ``PLUG_STEP`` provenance).

Each sub-event keeps its **own** timestamp; two transitions of one entity are
two sub-events (the ``_collect_transitions`` collapse is gone, C5/C6).

Grouping is union-find (design §4).  Two sub-events join a group when any of
these holds:

1. they share a ``context_id`` or one's ``context_parent_id`` equals the
   other's ``context_id``, **and** their onsets are within
   ``context_max_spread_s`` (context is not proof of simultaneity, HB §6.6);
2. their onset intervals overlap after widening by ``tolerance_s``;
3. two reader steps have the same sign, their amplitudes fit a parent against
   children on a CONFIRMED or PROVISIONAL CONTAINS edge (co-movement).

Lifecycle and timers are driven by the injected clock (no wall clock, no DB
inside the pure helpers).  ``on_ready(group)`` fires at MATCHING and
``on_revised(group)`` fires when a late sub-event creates a revision after
PROVISIONAL/CONFIRMED.  Every revision (including the first) is persisted
through S16 ``put_group_revision``; when a group first becomes evidence the
ring-held unlinked HA events it references are persisted too (DEC-17).

Production code never imports :mod:`wattmosaic_engine.runtime.fakes`.  The
:class:`TopologyView` used for co-movement is the only topology dependency;
tests supply the K08 fake, production supplies T1's ``TopologyGraph``.
"""

from __future__ import annotations

import hashlib
import math
from bisect import bisect_left, bisect_right, insort_right
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from ..contracts import (
    EventEvidence,
    EventGroup,
    EventGroupStatus,
    EvidenceRef,
    HAEvent,
    MeasurementEvent,
    ReaderDelta,
    SubEvent,
    SubEventKind,
    TopologyEdgeState,
    VersionTriple,
)
from ..runtime.interfaces import TopologyView
from .candidate_ring import CandidateRing

__all__ = [
    "STRUCTURAL_LIFECYCLES",
    "DEFAULT_CONTEXT_MAX_SPREAD_S",
    "DEFAULT_QUIET_S",
    "DEFAULT_TOLERANCE_S",
    "GroupConfig",
    "GroupPersistence",
    "GroupSink",
    "GroupingEngine",
    "build_ha_sub_event",
    "build_reader_sub_event",
    "co_movement_reason",
    "context_reason",
    "form_groups",
    "make_group_id",
    "temporal_reason",
]

# Only these edge lifecycles may supply topology evidence for co-movement
# (design §4: CONFIRMED structure, PROVISIONAL soft alternatives).
STRUCTURAL_LIFECYCLES = (TopologyEdgeState.STRUCTURAL, TopologyEdgeState.PROVISIONAL)

DEFAULT_CONTEXT_MAX_SPREAD_S = 60.0
DEFAULT_TOLERANCE_S = 5.0
DEFAULT_QUIET_S = 60.0
#: How long a closed (CONFIRMED/UNRESOLVED/terminal) group stays in memory.
#: Long enough for a late reader step to re-open an HA-only group and for the
#: event loop to read a just-published group; after it the group lives on disk
#: only.  Without eviction every intake scanned every group ever formed.
DEFAULT_RETAIN_CLOSED_S = 3600.0
#: Longest span of one group from its first sub-event (seconds).  Covers the
#: default 120 s post-window plus the reader cadence; see ``_within_span``.
DEFAULT_MAX_SPAN_S = 180.0

GroupSink = Callable[[EventGroup], None]
GroupPersistence = Callable[[EventGroup], None]
HAPersistence = Callable[[HAEvent], None]


def _aware(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _seconds(value: float, name: str) -> float:
    seconds = float(value)
    if not math.isfinite(seconds) or seconds < 0:
        raise ValueError(f"{name} must be a finite, non-negative number of seconds")
    return seconds


# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, slots=True)
class GroupConfig:
    """All tunables of group formation and lifecycle (design §4).

    ``context_max_spread_s`` is DEC-15/HB §6.6's 60 s bound: sharing a context
    beyond it is *not* enough to group.  ``tolerance_s`` widens onset intervals
    (cadence-aware; P6 may raise it for slow readers).  ``quiet_s`` is the quiet
    period that lets a fully-explained group reach CONFIRMED.
    """

    context_max_spread_s: float = DEFAULT_CONTEXT_MAX_SPREAD_S
    tolerance_s: float = DEFAULT_TOLERANCE_S
    quiet_s: float = DEFAULT_QUIET_S
    retain_closed_s: float = DEFAULT_RETAIN_CLOSED_S
    max_span_s: float = DEFAULT_MAX_SPAN_S

    def __post_init__(self) -> None:
        object.__setattr__(self, "context_max_spread_s", _seconds(self.context_max_spread_s, "context_max_spread_s"))
        object.__setattr__(self, "tolerance_s", _seconds(self.tolerance_s, "tolerance_s"))
        object.__setattr__(self, "quiet_s", _seconds(self.quiet_s, "quiet_s"))
        object.__setattr__(self, "retain_closed_s", _seconds(self.retain_closed_s, "retain_closed_s"))
        object.__setattr__(self, "max_span_s", _seconds(self.max_span_s, "max_span_s"))


# --------------------------------------------------------------------------- #
# Pure helpers
# --------------------------------------------------------------------------- #


def make_group_id(sub_event_ids: Iterable[str]) -> str:
    """Stable group id: hash of the sorted member sub-event ids (design §4)."""
    canonical = "\0".join(sorted(str(item) for item in sub_event_ids))
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return f"grp-{digest[:16]}"


def build_ha_sub_event(event: HAEvent) -> SubEvent:
    """One HA change -> one sub-event at the event's own ``observed_at``."""
    kind = SubEventKind.HA_ATTRIBUTE if event.attributes_delta else SubEventKind.HA_STATE
    return SubEvent(
        sub_event_id=f"sub-ha-{event.event_id}",
        kind=kind,
        ref=EvidenceRef(kind="ha_event", id=event.event_id),
        observed_at=_aware(event.observed_at),
        timestamp_uncertainty_s=0.0,
    )


def build_reader_sub_event(step: MeasurementEvent, evidence_id: str) -> SubEvent:
    """One reader step -> one sub-event referencing its immutable P4 evidence."""
    uncertainty = max(
        0.0,
        (_aware(step.onset_hi) - _aware(step.onset_lo)).total_seconds(),
    )
    return SubEvent(
        sub_event_id=f"sub-evd-{evidence_id}",
        kind=SubEventKind.READER_STEP,
        ref=EvidenceRef(kind="event_evidence", id=evidence_id),
        observed_at=_aware(step.onset_lo),
        timestamp_uncertainty_s=uncertainty,
    )


def context_reason(a: HAEvent, b: HAEvent, max_spread_s: float = DEFAULT_CONTEXT_MAX_SPREAD_S) -> str | None:
    """``"context_id"``/``"context_parent"`` when two HA events share lineage
    *and* are close enough in time; ``None`` otherwise (HB §6.6)."""
    if a.context_id is not None and a.context_id == b.context_id:
        relation = "context_id"
    elif (
        a.context_parent_id is not None
        and a.context_parent_id == b.context_id
        or b.context_parent_id is not None
        and b.context_parent_id == a.context_id
    ):
        relation = "context_parent"
    else:
        return None
    spread = abs((_aware(a.observed_at) - _aware(b.observed_at)).total_seconds())
    # Strict bound: two changes exactly ``max_spread_s`` apart are *not*
    # grouped on context alone (the decoy in the task's acceptance bullets).
    return relation if spread < _seconds(max_spread_s, "max_spread_s") else None


def temporal_reason(
    a: MeasurementEvent,
    b: MeasurementEvent,
    tolerance_s: float = DEFAULT_TOLERANCE_S,
) -> str | None:
    """``"temporal_overlap"`` when two widened onset intervals overlap."""
    tol = timedelta(seconds=_seconds(tolerance_s, "tolerance_s"))
    a_lo, a_hi = _aware(a.onset_lo) - tol, _aware(a.onset_hi) + tol
    b_lo, b_hi = _aware(b.onset_lo) - tol, _aware(b.onset_hi) + tol
    return "temporal_overlap" if a_lo <= b_hi and b_lo <= a_hi else None


def ha_temporal_reason(
    event: HAEvent,
    other: HAEvent | MeasurementEvent,
    tolerance_s: float = DEFAULT_TOLERANCE_S,
) -> str | None:
    """``"temporal_overlap"`` when an HA change and another sub-event overlap.

    Design §4 rule 2 applies to *any* two sub-events, not only to two reader
    steps: an HA change is a point interval at its ``observed_at`` and a reader
    step is its ``[onset_lo, onset_hi]``; both are widened by ``tolerance_s``.
    This is what puts the HA command and the reader steps that confirm it in
    one event group (HB §6.6), so candidate generation sees both (HB §17 step 4).
    """
    tol = timedelta(seconds=_seconds(tolerance_s, "tolerance_s"))
    at = _aware(event.observed_at)
    a_lo, a_hi = at - tol, at + tol
    if isinstance(other, HAEvent):
        b_at = _aware(other.observed_at)
        b_lo, b_hi = b_at - tol, b_at + tol
    else:
        b_lo, b_hi = _aware(other.onset_lo) - tol, _aware(other.onset_hi) + tol
    return "temporal_overlap" if a_lo <= b_hi and b_lo <= a_hi else None


def _related(reader_a: str, reader_b: str, topology: TopologyView) -> bool:
    """True when two readers are joined by a STRUCTURAL/PROVISIONAL CONTAINS edge.

    A reader is related to any node on its containment ancestry (e.g. ``Main``
    contains ``Subpanel`` which contains ``Circuit A``), so an ancestor observing
    a child's step is topology evidence even across intermediate parents.
    """
    contains = {
        (edge.source_endpoint_id, edge.target_endpoint_id)
        for edge in topology.edges(STRUCTURAL_LIFECYCLES)
        if getattr(edge.relation, "value", edge.relation) == "contains"
    }
    if (reader_a, reader_b) in contains or (reader_b, reader_a) in contains:
        return True
    # Ancestor via a chain of CONTAINS edges (either direction).
    for ancestor, descendant in (reader_a, reader_b), (reader_b, reader_a):
        seen = {ancestor}
        frontier = [ancestor]
        while frontier:
            current = frontier.pop()
            for parent, child in contains:
                if child == current and parent not in seen:
                    if parent == descendant:
                        return True
                    seen.add(parent)
                    frontier.append(parent)
    return False


def co_movement_reason(
    parent: MeasurementEvent,
    children: Sequence[MeasurementEvent],
    topology: TopologyView,
) -> str | None:
    """``"reader_comovement"`` when a parent step is explained by same-sign
    child steps on related readers (design §4, rule 3)."""
    if not children:
        return None
    parent_delta = parent.delta_w
    if parent_delta is None:
        return None
    child_sum = sum(child.delta_w or 0.0 for child in children)
    if parent_delta == 0.0 and child_sum == 0.0:
        return None
    if parent_delta * child_sum <= 0:  # different signs
        return None
    related = [child for child in children if _related(parent.reader_id, child.reader_id, topology)]
    if not related:
        return None
    # Equal amplitude OR parent ≈ sum of children (co-movement budget).
    if math.isclose(parent_delta, child_sum, rel_tol=0.2, abs_tol=1e-9):
        return "reader_comovement"
    if any(math.isclose(parent_delta, child.delta_w or 0.0, rel_tol=0.2, abs_tol=1e-9) for child in related):
        return "reader_comovement"
    return None


class _UnionFind:
    """Tiny union-find over sub-event indices with collected reasons."""

    def __init__(self, size: int) -> None:
        self.parent = list(range(size))
        self.reasons: dict[int, set[str]] = {i: set() for i in range(size)}

    def find(self, i: int) -> int:
        while self.parent[i] != i:
            self.parent[i] = self.parent[self.parent[i]]
            i = self.parent[i]
        return i

    def union(self, i: int, j: int, reason: str) -> None:
        ri, rj = self.find(i), self.find(j)
        if ri == rj:
            self.reasons[ri].add(reason)
            return
        if ri > rj:
            ri, rj = rj, ri
        self.parent[rj] = ri
        self.reasons[ri] |= self.reasons.pop(rj, set())
        self.reasons[ri].add(reason)


@dataclass(frozen=True, slots=True)
class _Step:
    """A reader step paired with the immutable evidence id P4 assigned it."""

    event: MeasurementEvent
    evidence_id: str

    @property
    def reader_id(self) -> str:
        return self.event.reader_id


def _node_onsets(sub: SubEvent | _Step) -> tuple[datetime, datetime]:
    if isinstance(sub, _Step):
        return _aware(sub.event.onset_lo), _aware(sub.event.onset_hi)
    return sub.observed_at, sub.observed_at + timedelta(seconds=sub.timestamp_uncertainty_s)


def form_groups(
    *,
    ha_events: Sequence[HAEvent] = (),
    reader_steps: Sequence[_Step | MeasurementEvent] = (),
    topology: TopologyView | None = None,
    config: GroupConfig | None = None,
    versions: VersionTriple,
) -> list[EventGroup]:
    """Pure union-find grouping over a set of sub-events.

    Returns one :class:`EventGroup` per connected component with at least one
    sub-event.  The caller may pass :class:`_Step` values (to bind P4 evidence
    ids) or bare :class:`MeasurementEvent` values (evidence id derived from the
    event id).  Every sub-event keeps its own timestamp.
    """
    config = config or GroupConfig()
    steps = [
        step if isinstance(step, _Step) else _Step(step, f"evd-{step.event_id}")
        for step in reader_steps
    ]
    # A single reader step is a legitimate group (fridge-only, AT bullet 5).
    nodes: list[tuple[str, SubEvent, HAEvent | None, _Step | None]] = []
    for event in ha_events:
        nodes.append(("ha", build_ha_sub_event(event), event, None))
    for step in steps:
        nodes.append(("reader", build_reader_sub_event(step.event, step.evidence_id), None, step))

    if not nodes:
        return []

    uf = _UnionFind(len(nodes))
    # HA <-> HA: context lineage (and temporal proximity).
    for i in range(len(nodes)):
        for j in range(i + 1, len(nodes)):
            a_kind, _, a_ev, a_step = nodes[i]
            b_kind, _, b_ev, b_step = nodes[j]
            reason: str | None = None
            if a_kind == "ha" and b_kind == "ha" and a_ev is not None and b_ev is not None:
                reason = context_reason(a_ev, b_ev, config.context_max_spread_s)
                if reason is None:
                    reason = ha_temporal_reason(a_ev, b_ev, config.tolerance_s)
            elif a_kind == "reader" and b_kind == "reader" and a_step and b_step:
                reason = temporal_reason(a_step.event, b_step.event, config.tolerance_s)
            elif a_ev is not None and b_step is not None:
                reason = ha_temporal_reason(a_ev, b_step.event, config.tolerance_s)
            elif b_ev is not None and a_step is not None:
                reason = ha_temporal_reason(b_ev, a_step.event, config.tolerance_s)
            if reason is not None:
                uf.union(i, j, reason)

    # Reader co-movement: a parent step against the children it explains.
    if topology is not None:
        reader_indices = [i for i, n in enumerate(nodes) if n[3] is not None]
        for i in reader_indices:
            parent = nodes[i][3]  # type: ignore[index]
            for j in reader_indices:
                if i == j:
                    continue
                child = nodes[j][3]  # type: ignore[index]
                if parent is None or child is None:
                    continue
                reason = co_movement_reason(parent.event, [child.event], topology)
                if reason is not None:
                    uf.union(i, j, reason)
        # Also group a parent with a *set* of its children whose sum explains it.
        reader_steps_only = [nodes[i][3] for i in reader_indices]
        for i in reader_indices:
            parent = nodes[i][3]  # type: ignore[index]
            if parent is None:
                continue
            others = [s for s in reader_steps_only if s is not parent]
            if co_movement_reason(parent.event, [s.event for s in others], topology) is not None:
                for child in others:
                    uf.union(
                        i,
                        reader_indices[reader_steps_only.index(child)],
                        "reader_comovement",
                    )

    components: dict[int, list[int]] = {}
    for i in range(len(nodes)):
        components.setdefault(uf.find(i), []).append(i)

    groups: list[EventGroup] = []
    for indices in components.values():
        if not indices:
            continue
        root = uf.find(indices[0])
        sub_events = [nodes[i][1] for i in indices]
        sub_events.sort(key=lambda s: (s.observed_at, s.sub_event_id))
        group_id = make_group_id(sub.sub_event_id for sub in sub_events)
        opened = min(sub.observed_at for sub in sub_events)
        reasons = sorted(uf.reasons.get(root, set()))
        deltas: list[ReaderDelta] = []
        for i in indices:
            step = nodes[i][3]
            if step is None:
                continue
            delta = step.event.delta_w
            # A missing measurement stays None, never 0.0 (HB §18).
            completeness = "complete" if delta is not None else "missing"
            deltas.append(
                ReaderDelta(
                    reader_id=step.reader_id,
                    delta_w=delta,
                    sigma_w=step.event.sigma_w,
                    completeness=completeness,  # type: ignore[arg-type]
                    evidence_ref=EvidenceRef(kind="event_evidence", id=step.evidence_id),
                )
            )
        groups.append(
            EventGroup(
                group_id=group_id,
                revision=1,
                status=EventGroupStatus.DETECTED,
                opened_at=opened,
                sub_events=sub_events,
                reader_deltas=deltas,
                grouping_reasons=reasons,
                versions=versions,
            )
        )
    groups.sort(key=lambda g: (g.opened_at, g.group_id))
    return groups


# --------------------------------------------------------------------------- #
# Stateful engine (clock injected by the caller; storage injected too)
# --------------------------------------------------------------------------- #


@dataclass(slots=True)
class _Entry:
    """One live or recently-closed group plus the inputs that formed it.

    ``ha_times``, ``context_by_id``, ``context_by_parent``, ``step_los`` and
    ``step_hi_prefix`` are indices over ``ha_events`` / ``steps`` so a join
    query on a dense group (thousands of sub-events) is logarithmic instead of
    scanning every earlier event.  They are maintained only through
    :meth:`GroupingEngine._append_ha` / ``_append_step``.
    """

    group: EventGroup
    ha_events: list[HAEvent]
    steps: list[_Step]
    last_activity: datetime
    terminal: bool = False
    ha_times: list[datetime] = field(default_factory=list)
    context_by_id: dict[str, _TimeIndex] = field(default_factory=dict)
    context_by_parent: dict[str, _TimeIndex] = field(default_factory=dict)
    # Reader-step intervals sorted by onset_lo, with a parallel prefix maximum
    # of onset_hi so an overlap query is one bisect + one comparison.
    step_los: list[datetime] = field(default_factory=list)
    step_indices: list[int] = field(default_factory=list)
    step_hi_prefix: list[datetime] = field(default_factory=list)
    sub_event_ids: set[str] = field(default_factory=set)
    max_sub_end: datetime | None = None


_MAX_INDEX = 1 << 60
_BUCKET_BLOCK = 32


class _TimeIndex:
    """``(time, insertion_index)`` pairs with a window min-index query.

    Insertions are almost always at the end (times advance), so the block-min
    table only recomputes the affected suffix block; a late insertion costs
    O(n / block_size).  The query is O(block_size + n / block_size), not O(n):
    a dense group sharing one ``context_id`` must not make every join linear.
    """

    __slots__ = ("items", "block_mins")

    def __init__(self) -> None:
        self.items: list[tuple[datetime, int]] = []
        self.block_mins: list[int] = []

    def insert(self, at: datetime, index: int) -> None:
        item = (at, index)
        if not self.items or item >= self.items[-1]:
            self.items.append(item)
            block = (len(self.items) - 1) // _BUCKET_BLOCK
            if block >= len(self.block_mins):
                self.block_mins.append(index)
            elif index < self.block_mins[block]:
                self.block_mins[block] = index
            return
        pos = bisect_right(self.items, item)
        self.items.insert(pos, item)
        self._rebuild_from(pos // _BUCKET_BLOCK)

    def _rebuild_from(self, block: int) -> None:
        count = (len(self.items) + _BUCKET_BLOCK - 1) // _BUCKET_BLOCK
        self.block_mins = self.block_mins[:block]
        items = self.items
        for number in range(block, count):
            start = number * _BUCKET_BLOCK
            stop = min(start + _BUCKET_BLOCK, len(items))
            self.block_mins.append(min(items[i][1] for i in range(start, stop)))

    def min_index(self, low: datetime, high: datetime) -> int | None:
        """Smallest insertion index in the strict time window ``(low, high)``."""
        items = self.items
        if not items:
            return None
        start = bisect_right(items, (low, _MAX_INDEX))
        end = bisect_left(items, (high, -1))
        if start >= end:
            return None
        first_block = start // _BUCKET_BLOCK
        last_block = (end - 1) // _BUCKET_BLOCK
        if first_block == last_block:
            return min(items[i][1] for i in range(start, end))
        best = min(items[i][1] for i in range(start, (first_block + 1) * _BUCKET_BLOCK))
        for block in range(first_block + 1, last_block):
            if self.block_mins[block] < best:
                best = self.block_mins[block]
        tail = min(items[i][1] for i in range(last_block * _BUCKET_BLOCK, end))
        return tail if tail < best else best


def _bucket_insert(
    buckets: dict[str, _TimeIndex],
    key: str,
    at: datetime,
    index: int,
) -> None:
    bucket = buckets.get(key)
    if bucket is None:
        buckets[key] = bucket = _TimeIndex()
    bucket.insert(at, index)


def _bucket_min_index(
    buckets: dict[str, _TimeIndex],
    key: str | None,
    low: datetime,
    high: datetime,
) -> int | None:
    """Smallest insertion index in ``key``'s strict time window ``(low, high)``."""
    if key is None:
        return None
    bucket = buckets.get(key)
    if bucket is None:
        return None
    return bucket.min_index(low, high)


class GroupingEngine:
    """Drive the HB §12.3 lifecycle from injected events and clock.

    Parameters
    ----------
    versions:
        The ``VersionTriple`` stamped on every revision.
    repository:
        Anything exposing S16 ``put_group_revision`` (the real
        ``EvidenceRepository`` or a test double).  Every revision — including
        the first — is written here, append-only.
    topology:
        A :class:`TopologyView` for co-movement (K08 fake in tests, T1 in
        production).
    ring:
        Optional P1 candidate ring.  Ring-held *unlinked* HA events that join a
        group are persisted when that group first becomes evidence (DEC-17).
    persist_ha_event:
        Optional sink for those unlinked events (e.g. S16 ``put_ha_event``).
    on_ready / on_revised:
        Callbacks; ``on_ready`` fires once at MATCHING, ``on_revised`` fires with
        each REVISED group after PROVISIONAL/CONFIRMED.
    config:
        Grouping tunables (spread / tolerance / quiet period).
    """

    def __init__(
        self,
        *,
        versions: VersionTriple,
        repository: Any,
        topology: TopologyView | None = None,
        ring: CandidateRing | None = None,
        persist_ha_event: HAPersistence | None = None,
        on_ready: GroupSink | None = None,
        on_revised: GroupSink | None = None,
        config: GroupConfig | None = None,
        put_group_revision: GroupPersistence | None = None,
    ) -> None:
        self.versions = versions
        self.repository = repository
        self._put_group = put_group_revision or repository.put_group_revision
        self.topology = topology
        self.ring = ring
        self.persist_ha_event = persist_ha_event
        self.on_ready = on_ready
        self.on_revised = on_revised
        self.config = config or GroupConfig()
        self._entries: dict[str, _Entry] = {}
        self._closed: dict[str, _Entry] = {}
        # Append-only: a group revision is written to S16 exactly once.  Status
        # transitions mutate the in-memory group in place (same revision), so
        # they never re-insert a row (which would violate the PK).  A REVISED
        # group has revision+1 and is therefore persisted as a new row.
        self._persisted: set[tuple[str, int]] = set()
        self._lifecycle: dict[tuple[str, int], tuple[str, datetime | None]] = {}
        #: Content each stored revision froze; a change means a new revision.
        self._content: dict[tuple[str, int], tuple[Any, ...]] = {}
        self._latest_revision: dict[str, int] = {}
        self._update_lifecycle = getattr(repository, "update_group_lifecycle", None)
        # ``_persisted`` starts empty on every process start, but group ids are
        # content-derived: a restart that replays HA states or backfills history
        # re-derives groups already on disk.  Ask the store before appending.
        self._has_revision = getattr(repository, "has_group_revision", None)

    # -- introspection ----------------------------------------------------- #
    def groups(self, status: EventGroupStatus | None = None) -> list[EventGroup]:
        """All known live groups (and re-opened revisions), newest last."""
        result = [entry.group for entry in self._entries.values()]
        if status is not None:
            result = [group for group in result if group.status == status]
        return sorted(result, key=lambda g: (g.opened_at, g.group_id))

    def current(self, group_id: str) -> EventGroup | None:
        entry = self._entries.get(group_id)
        return None if entry is None else entry.group

    def ha_events(self, group_id: str) -> tuple[HAEvent, ...]:
        """The HA events behind a live group's HA sub-events (read-only).

        A sub-event only references its HA event by id; the event loop needs the
        entity id and instant to resolve ``ha_entity_links`` (DEC-08).
        """
        entry = self._entries.get(group_id)
        return () if entry is None else tuple(entry.ha_events)

    @staticmethod
    def _content_key(group: EventGroup) -> tuple[Any, ...]:
        """What a stored revision freezes: its sub-events and reader deltas."""
        return (
            tuple(sub.sub_event_id for sub in group.sub_events),
            tuple(
                (d.reader_id, d.delta_w, d.sigma_w, d.evidence_ref.id if d.evidence_ref else None)
                for d in group.reader_deltas
            ),
        )

    def _persist(self, group: EventGroup) -> EventGroup:
        """Write ``group`` append-only and return the revision that now stands.

        A revision is immutable once stored.  A lifecycle move of the same
        content (MATCHING -> PROVISIONAL -> CONFIRMED) updates only the
        lifecycle columns of that row.  A *content* change -- a reader step or
        HA change that joined the group after its revision was written -- is a
        new ``revision + 1`` row: otherwise the stored group never gains the
        reader steps and deltas it was handed to inference with (the live
        install persisted only the HA sub-event of every group a step joined).
        """
        key = (group.group_id, group.revision)
        content = self._content_key(group)
        if key in self._persisted and self._content.get(key, content) != content:
            group = group.model_copy(update={"revision": self._next_revision(group.group_id)})
            key = (group.group_id, group.revision)
        lifecycle = (str(getattr(group.status, "value", group.status)), group.closed_at)
        if key in self._persisted:
            # Same revision, new lifecycle state (MATCHING -> PROVISIONAL ->
            # CONFIRMED with closed_at): record the transition, never re-insert.
            if self._lifecycle.get(key) != lifecycle and self._update_lifecycle is not None:
                self._update_lifecycle(group)
                self._lifecycle[key] = lifecycle
            return group
        if self._has_revision is not None and self._has_revision(*key):
            # Re-derived after a restart: the stored revision stays the audit
            # record (revisions are immutable); only a lifecycle move is written.
            self._persisted.add(key)
            self._content[key] = content
            self._latest_revision[group.group_id] = max(
                self._latest_revision.get(group.group_id, 0), group.revision
            )
            if self._update_lifecycle is not None:
                self._update_lifecycle(group)
            self._lifecycle[key] = lifecycle
            return group
        self._put_group(group)
        self._persisted.add(key)
        self._content[key] = content
        self._latest_revision[group.group_id] = max(
            self._latest_revision.get(group.group_id, 0), group.revision
        )
        self._lifecycle[key] = lifecycle
        # DEC-17: when a group first becomes evidence, persist the ring-held
        # unlinked HA events it references (linked events are persisted by P1).
        if self.ring is not None and self.persist_ha_event is not None:
            referenced = {sub.ref.id for sub in group.sub_events if sub.ref.kind == "ha_event"}
            if referenced:
                for event in self.ring:
                    if not event.linked and event.event_id in referenced:
                        self.persist_ha_event(event)
        return group

    def _next_revision(self, group_id: str) -> int:
        """The next unused revision number of ``group_id`` (append-only)."""
        latest = self._latest_revision.get(group_id, 0)
        candidate = latest + 1
        while (group_id, candidate) in self._persisted or (
            self._has_revision is not None and self._has_revision(group_id, candidate)
        ):
            candidate += 1
        return candidate

    def _merge(self, group: EventGroup, *, now: datetime) -> _Entry:
        """Insert or merge a freshly-formed group into the live set."""
        now = _aware(now)
        existing = self._entries.get(group.group_id)
        if existing is None:
            entry = _Entry(
                group=group,
                ha_events=[],
                steps=[],
                last_activity=now,
            )
            self._sync_group_meta(entry)
            self._entries[group.group_id] = entry
            existing = entry
        else:
            prior = existing.group
            seen = {sub.sub_event_id for sub in prior.sub_events}
            merged_sub_events = [*prior.sub_events]
            for sub in group.sub_events:
                if sub.sub_event_id not in seen:
                    merged_sub_events.append(sub)
                    seen.add(sub.sub_event_id)
            merged_sub_events.sort(key=lambda s: (s.observed_at, s.sub_event_id))
            existing.group = prior.model_copy(update={"sub_events": merged_sub_events})
            self._sync_group_meta(existing)
        self._update_deltas(existing)
        return existing

    @staticmethod
    def _sync_group_meta(entry: _Entry) -> None:
        """Rebuild the sub-event-id set and latest sub-event end of ``entry``."""
        entry.sub_event_ids = {sub.sub_event_id for sub in entry.group.sub_events}
        latest: datetime | None = None
        for sub in entry.group.sub_events:
            end = sub.observed_at + timedelta(seconds=sub.timestamp_uncertainty_s)
            if latest is None or end > latest:
                latest = end
        entry.max_sub_end = latest

    def _append_ha(self, entry: _Entry, event: HAEvent) -> None:
        """Append one HA event and update the entry's time/context indices."""
        index = len(entry.ha_events)
        entry.ha_events.append(event)
        at = _aware(event.observed_at)
        if not entry.ha_times or at >= entry.ha_times[-1]:
            entry.ha_times.append(at)
        else:
            insort_right(entry.ha_times, at)
        if event.context_id is not None:
            _bucket_insert(entry.context_by_id, event.context_id, at, index)
        if event.context_parent_id is not None:
            _bucket_insert(entry.context_by_parent, event.context_parent_id, at, index)

    def _append_step(self, entry: _Entry, wrapped: _Step) -> None:
        """Append one reader step and update the entry's interval index."""
        index = len(entry.steps)
        entry.steps.append(wrapped)
        lo = _aware(wrapped.event.onset_lo)
        hi = _aware(wrapped.event.onset_hi)
        pos = bisect_right(entry.step_los, lo)
        prior = entry.step_hi_prefix[pos - 1] if pos > 0 else None
        entry.step_los.insert(pos, lo)
        entry.step_indices.insert(pos, index)
        running = hi if prior is None or hi > prior else prior
        entry.step_hi_prefix.insert(pos, running)
        for cursor in range(pos + 1, len(entry.step_hi_prefix)):
            if entry.step_hi_prefix[cursor] >= running:
                break
            entry.step_hi_prefix[cursor] = running

    def _append_sub(self, entry: _Entry, sub: SubEvent) -> None:
        """Append one sub-event to the live group revision, keeping metadata."""
        if sub.sub_event_id in entry.sub_event_ids:
            return
        entry.sub_event_ids.add(sub.sub_event_id)
        entry.group = entry.group.model_copy(
            update={"sub_events": [*entry.group.sub_events, sub]}
        )
        self._extend_end(entry, sub)

    def _note_sub_event(self, entry: _Entry, sub: SubEvent) -> None:
        """Record a sub-event already placed in ``entry.group.sub_events``."""
        entry.sub_event_ids.add(sub.sub_event_id)
        self._extend_end(entry, sub)

    @staticmethod
    def _extend_end(entry: _Entry, sub: SubEvent) -> None:
        end = sub.observed_at + timedelta(seconds=sub.timestamp_uncertainty_s)
        if entry.max_sub_end is None or end > entry.max_sub_end:
            entry.max_sub_end = end

    def _context_target(self, event: HAEvent) -> tuple[_Entry | None, str | None]:
        """The first entry whose HA context matches ``event``.

        Preserves :func:`context_reason` exactly: direct ``context_id`` beats
        a parent link on the *same* other event, and the earliest matching HA
        event in insertion order decides the reported reason.  The per-entry
        context buckets make this O(log n) even in a group with thousands of
        HA sub-events.
        """
        spread = self.config.context_max_spread_s
        window = timedelta(seconds=spread)
        at = _aware(event.observed_at)
        low, high = at - window, at + window
        for entry in self._entries.values():
            if entry.terminal or not self._within_span(entry, event.observed_at):
                continue
            best: int | None = None
            if event.context_id is not None:
                best = _bucket_min_index(entry.context_by_id, event.context_id, low, high)
            if event.context_parent_id is not None:
                candidate = _bucket_min_index(
                    entry.context_by_id, event.context_parent_id, low, high
                )
                if candidate is not None and (best is None or candidate < best):
                    best = candidate
            if event.context_id is not None:
                candidate = _bucket_min_index(
                    entry.context_by_parent, event.context_id, low, high
                )
                if candidate is not None and (best is None or candidate < best):
                    best = candidate
            if best is None:
                continue
            reason = context_reason(event, entry.ha_events[best], spread)
            if reason is not None:
                return entry, reason
        return None, None

    def _entry_has_temporal_match(self, entry: _Entry, event: HAEvent) -> bool:
        """Whether any HA event or reader step of ``entry`` overlaps ``event``.

        Exactly :func:`ha_temporal_reason`: an HA event is a point interval and
        a reader step is ``[onset_lo, onset_hi]``, widened by ``tolerance_s``.
        """
        tol = timedelta(seconds=self.config.tolerance_s)
        tol2 = tol + tol
        at = _aware(event.observed_at)
        low, high = at - tol2, at + tol2
        times = entry.ha_times
        if times:
            pos = bisect_left(times, low)
            if pos < len(times) and times[pos] <= high:
                return True
        if entry.step_los:
            pos = bisect_right(entry.step_los, high) - 1
            if pos >= 0 and entry.step_hi_prefix[pos] >= low:
                return True
        return False

    def _entry_overlaps_step(
        self,
        entry: _Entry,
        step_lo: datetime,
        step_hi: datetime,
        pad: timedelta,
    ) -> bool:
        """Whether a reader step of ``entry`` overlaps ``[step_lo, step_hi]``.

        Exactly :func:`temporal_reason` with both intervals widened by
        ``tolerance_s``; ``pad`` is ``2 * tolerance_s``.
        """
        if not entry.step_los:
            return False
        low, high = step_lo - pad, step_hi + pad
        pos = bisect_right(entry.step_los, high) - 1
        return pos >= 0 and entry.step_hi_prefix[pos] >= low

    def _entry_has_ha_in_window(
        self,
        entry: _Entry,
        low: datetime,
        high: datetime,
    ) -> bool:
        """Whether an HA event time of ``entry`` lies in ``[low, high]``."""
        times = entry.ha_times
        if not times:
            return False
        pos = bisect_left(times, low)
        return pos < len(times) and times[pos] <= high

    def _update_deltas(self, entry: _Entry) -> None:
        deltas: list[ReaderDelta] = []
        for step in entry.steps:
            deltas.append(self._delta_for(step))
        entry.group = entry.group.model_copy(update={"reader_deltas": deltas})

    @staticmethod
    def _delta_for(step: _Step) -> ReaderDelta:
        delta = step.event.delta_w
        return ReaderDelta(
            reader_id=step.reader_id,
            delta_w=delta,
            sigma_w=step.event.sigma_w,
            completeness="complete" if delta is not None else "missing",  # type: ignore[arg-type]
            evidence_ref=EvidenceRef(kind="event_evidence", id=step.evidence_id),
        )

    def _append_delta(self, entry: _Entry, step: _Step) -> None:
        """Append the delta of a just-appended step (incremental, not O(N))."""
        entry.group = entry.group.model_copy(
            update={"reader_deltas": [*entry.group.reader_deltas, self._delta_for(step)]}
        )

    # -- intake ------------------------------------------------------------ #
    def on_ha_event(
        self,
        event: HAEvent,
        *,
        now: datetime,
        context_parent_id: str | None = None,
    ) -> EventGroup:
        """Add one HA event, grouping by context / overlap with live groups."""
        now = _aware(now)
        if context_parent_id is not None and event.context_parent_id is None:
            event = event.model_copy(update={"context_parent_id": context_parent_id})
        sub = build_ha_sub_event(event)

        # Attach to an existing live group by context (or an open, close group).
        target, reason = self._context_target(event)
        if target is None:
            # Design §4 rule 2: an HA change whose instant overlaps a live
            # group's sub-event (another HA change or a reader step that was
            # delivered first) joins that group on temporal overlap.
            target, reason = self._temporal_target(event)
        if target is not None:
            self._append_ha(target, event)
            self._append_sub(target, sub)
            if reason is not None and reason not in target.group.grouping_reasons:
                target.group = target.group.model_copy(
                    update={"grouping_reasons": sorted(set(target.group.grouping_reasons) | {reason})}
                )
            target.last_activity = now
            self._refresh_ready(target)
            return target.group

        group = form_groups(
            ha_events=[event],
            reader_steps=[],
            topology=self.topology,
            config=self.config,
            versions=self.versions,
        )[0]
        entry = self._merge(group, now=now)
        for existing_sub in entry.group.sub_events:
            self._note_sub_event(entry, existing_sub)
        self._append_ha(entry, event)
        entry.group = self._persist(entry.group)
        return entry.group

    def on_reader_step(
        self,
        step: MeasurementEvent,
        *,
        now: datetime,
        evidence_id: str | None = None,
        context_parent_id: str | None = None,
    ) -> EventGroup:
        """Add one reader step, joining an open group by overlap / co-movement."""
        now = _aware(now)
        wrapped = _Step(step, evidence_id or f"evd-{step.event_id}")

        # Prefer a live group whose onset overlaps, or whose reader is
        # topology-related *and* co-temporal (a related reader's step an hour
        # later is a different physical event, not the same one seen twice);
        # then a group whose HA change overlaps this step (design §4 rule 2);
        # otherwise make a fresh (reader-only) group.
        target: _Entry | None = None
        ha_reason: str | None = None
        related_window = timedelta(seconds=self.config.context_max_spread_s)
        tol = timedelta(seconds=self.config.tolerance_s)
        overlap_pad = tol + tol
        step_lo = _aware(step.onset_lo)
        step_hi = _aware(step.onset_hi)
        for entry in self._entries.values():
            if not self._joinable(entry) or not self._within_span(entry, step.onset_lo):
                continue
            if self._entry_overlaps_step(entry, step_lo, step_hi, overlap_pad):
                target = entry
                break
            if self.topology is not None and entry.step_los:
                start = bisect_left(entry.step_los, step_lo - related_window)
                stop = bisect_right(entry.step_los, step_lo + related_window)
                for pos in range(start, stop):
                    other = entry.steps[entry.step_indices[pos]]
                    if _related(step.reader_id, other.reader_id, self.topology):
                        target = entry
                        break
            if target is not None:
                break
        if target is None:
            for entry in self._entries.values():
                # An HA-only group closed UNRESOLVED (no watts yet) is re-opened
                # by the reader step that confirms it: P3 confirms a step only
                # after ``confirm_s`` plus a few samples, which can exceed the
                # HA group's ``quiet_s`` (design §4 late data).
                reopenable = (
                    entry.group.status == EventGroupStatus.UNRESOLVED
                    and not entry.steps
                    and not entry.terminal
                )
                if not (self._joinable(entry) or reopenable) or not self._within_span(entry, step.onset_lo):
                    continue
                if self._entry_has_ha_in_window(entry, step_lo - overlap_pad, step_hi + overlap_pad):
                    target = entry
                    ha_reason = "temporal_overlap"
                    break
        if target is None:
            group = form_groups(
                reader_steps=[wrapped],
                topology=self.topology,
                config=self.config,
                versions=self.versions,
            )[0]
            entry = self._merge(group, now=now)
            for existing_sub in entry.group.sub_events:
                self._note_sub_event(entry, existing_sub)
            self._append_step(entry, wrapped)
            self._update_deltas(entry)
        else:
            entry = target
            if entry.group.status == EventGroupStatus.UNRESOLVED:
                entry.group = entry.group.model_copy(
                    update={"status": EventGroupStatus.DETECTED, "closed_at": None}
                )
            new_sub = build_reader_sub_event(step, wrapped.evidence_id)
            self._append_sub(entry, new_sub)
            reasons = set(entry.group.grouping_reasons)
            if ha_reason is not None:
                reasons.add(ha_reason)
            if self.topology is not None:
                for other in entry.steps:
                    reason = co_movement_reason(step, [other.event], self.topology)
                    if reason is not None:
                        reasons.add(reason)
            entry.group = entry.group.model_copy(update={"grouping_reasons": sorted(reasons)})
            entry.last_activity = now
            self._append_step(entry, wrapped)
            self._append_delta(entry, wrapped)

        # Transition DETECTED -> MATCHING when the group has reader evidence.
        if entry.group.status == EventGroupStatus.DETECTED and entry.group.reader_deltas:
            entry.group = self._persist(
                entry.group.model_copy(update={"status": EventGroupStatus.MATCHING})
            )
            if self.on_ready is not None:
                self.on_ready(entry.group)
        elif target is not None:
            self._refresh_ready(entry)

        # A fully-explained group with all windows closed and quiet becomes
        # CONFIRMED (DEC-14/§12.3).  HA-only groups stay DETECTED.
        if (
            entry.group.status in (EventGroupStatus.MATCHING, EventGroupStatus.PROVISIONAL)
            and self._all_closed(entry, now)
            and (now - entry.last_activity) >= timedelta(seconds=self.config.quiet_s)
        ):
            entry.group = self._persist(
                entry.group.model_copy(
                    update={"status": EventGroupStatus.CONFIRMED, "closed_at": now}
                )
            )
        return entry.group

    def _all_closed(self, entry: _Entry, now: datetime) -> bool:
        """True when no sub-event's uncertainty interval is still open."""
        return entry.max_sub_end is None or entry.max_sub_end <= now

    @staticmethod
    def _joinable(entry: _Entry) -> bool:
        """A fresh sub-event may join only a group that is still open.

        CONFIRMED/UNRESOLVED groups are closed: a late sample reaches them only
        through :meth:`on_late_reader_step` (a new revision, AT-18), never by
        silently growing the closed revision in place.
        """
        return not entry.terminal and entry.group.status in (
            EventGroupStatus.DETECTED,
            EventGroupStatus.MATCHING,
            EventGroupStatus.PROVISIONAL,
            EventGroupStatus.REVISED,
        )

    def _within_span(self, entry: _Entry, at: datetime) -> bool:
        """Whether a sub-event at ``at`` may still join ``entry`` (bounded span).

        Pairwise overlap chains: an automation firing every few seconds, or a
        binary sensor flapping, links each change to the previous one, so one
        group grew for as long as the house was active, never went quiet and
        never reached CONFIRMED.  A group spans at most ``max_span_s`` from its
        first sub-event; a later change starts a new group (design §4: a group
        is one physical event, not a session).
        """
        return abs((_aware(at) - entry.group.opened_at).total_seconds()) <= self.config.max_span_s

    def _temporal_target(self, event: HAEvent) -> tuple[_Entry | None, str | None]:
        """The first open group with a sub-event overlapping ``event`` in time."""
        for entry in self._entries.values():
            if not self._joinable(entry) or not self._within_span(entry, event.observed_at):
                continue
            if self._entry_has_temporal_match(entry, event):
                return entry, "temporal_overlap"
        return None, None

    def _refresh_ready(self, entry: _Entry) -> None:
        """Re-deliver a group already handed to inference after it grew.

        ``on_ready`` hands the event loop the group as it was at its first
        reader step.  Nested readers (Circuit A, Subpanel, Main — HB §17 step
        3) and the HA change confirming them arrive one by one; each one that
        joins a MATCHING/PROVISIONAL group must reach inference too, or the
        published result keeps only the first reader's delta (HB §7.6:
        matching is not a one-time assignment).  Same revision: nothing
        immutable is edited.
        """
        if self.on_ready is None:
            return
        if entry.group.status in (EventGroupStatus.MATCHING, EventGroupStatus.PROVISIONAL):
            self.on_ready(entry.group)

    def on_provisional(self, evidence: EventEvidence) -> EventGroup | None:
        """P4 hook: a reader's first post-sample makes its group PROVISIONAL."""
        for entry in self._entries.values():
            if any(step.evidence_id == evidence.evidence_id for step in entry.steps):
                if entry.group.status in (
                    EventGroupStatus.DETECTED,
                    EventGroupStatus.MATCHING,
                ):
                    entry.group = self._persist(
                        entry.group.model_copy(update={"status": EventGroupStatus.PROVISIONAL})
                    )
                return entry.group
        return None

    # -- late data / revision ---------------------------------------------- #
    def on_late_reader_step(
        self,
        step: MeasurementEvent,
        *,
        now: datetime,
        target_group_id: str | None = None,
        evidence_id: str | None = None,
    ) -> EventGroup | None:
        """A late reader sample attaches to one (closed) group as a revision.

        Only the target group is touched (AT-18): unrelated concurrent groups
        keep their identity, revision and on-disk bytes.  A prior revision is
        never edited — a new ``revision+1`` row is appended via S16.
        """
        now = _aware(now)
        entry = self._entries.get(target_group_id) if target_group_id else None
        if entry is None:
            # Find the nearest open window whose onset bounds contain this step.
            onset = _aware(step.onset_lo)
            candidates = [
                e
                for e in self._entries.values()
                if e.group.status
                in (EventGroupStatus.PROVISIONAL, EventGroupStatus.CONFIRMED, EventGroupStatus.MATCHING)
                and any(
                    _aware(s.event.onset_lo) <= onset + self.config.tolerance_s * 2
                    for s in e.steps
                )
            ]
            if not candidates:
                return None
            entry = sorted(
                candidates,
                key=lambda e: min(
                    (abs((_aware(s.event.onset_lo) - onset).total_seconds()) for s in e.steps),
                    default=float("inf"),
                ),
            )[0]

        return self._revise(entry, step, now=now, evidence_id=evidence_id)

    def _revise(
        self,
        entry: _Entry,
        step: MeasurementEvent,
        *,
        now: datetime,
        evidence_id: str | None = None,
    ) -> EventGroup:
        prior = entry.group
        if prior.status not in (
            EventGroupStatus.MATCHING,
            EventGroupStatus.PROVISIONAL,
            EventGroupStatus.CONFIRMED,
            EventGroupStatus.REVISED,
        ):
            # A DETECTED/UNRESOLVED group has no interpretation to revise; the
            # late sub-event simply joins it as a new sub-event.
            wrapped = _Step(step, evidence_id or f"evd-{step.event_id}")
            new_sub = build_reader_sub_event(step, wrapped.evidence_id)
            self._append_step(entry, wrapped)
            entry.group = prior.model_copy(
                update={
                    "sub_events": [*prior.sub_events, new_sub],
                    "reader_deltas": [*prior.reader_deltas, self._delta_for(wrapped)],
                }
            )
            self._note_sub_event(entry, new_sub)
            entry.group = self._persist(entry.group)
            return entry.group

        wrapped = _Step(step, evidence_id or f"evd-{step.event_id}")
        new_sub = build_reader_sub_event(step, wrapped.evidence_id)
        revised = prior.model_copy(
            update={
                "revision": prior.revision + 1,
                "status": EventGroupStatus.REVISED,
                "sub_events": [*prior.sub_events, new_sub],
                "closed_at": None,
                "grouping_reasons": sorted(set(prior.grouping_reasons) | {"late_data"}),
            }
        )
        self._append_step(entry, wrapped)
        self._note_sub_event(entry, new_sub)
        entry.group = revised.model_copy(
            update={"reader_deltas": [*revised.reader_deltas, self._delta_for(wrapped)]}
        )
        revised = entry.group = self._persist(entry.group)
        if self.on_revised is not None:
            self.on_revised(revised)
        return revised

    # -- version change ------------------------------------------------------ #
    def rebind(
        self,
        versions: VersionTriple,
        topology: TopologyView | None,
        *,
        now: datetime,
    ) -> list[EventGroup]:
        """Adopt a newly promoted triple; close every group formed under another.

        A group is interpreted under the triple it was formed with (its operator,
        mapping and model set).  Letting a sub-event that arrives after a
        topology/mapping/model promotion join such a group would re-infer the new
        physics under the superseded operator -- e.g. a relocated device's step
        credited to the circuit it left.  So on a promotion every still-open
        group stamped with a different triple is finalized under its *own*
        triple -- with the status :meth:`tick` gives a quiet group: a
        MATCHING/REVISED group with reader evidence becomes CONFIRMED, any other
        becomes UNRESOLVED -- and becomes terminal; steps from now on
        form new groups under ``versions``.  Closing is a lifecycle transition
        of the same revision, so nothing immutable is rewritten.  Returns the
        groups closed.
        """
        now = _aware(now)
        self.versions = versions
        self.topology = topology
        closed: list[EventGroup] = []
        for entry in self._entries.values():
            if not self._joinable(entry) or entry.group.versions == versions:
                continue
            status = (
                EventGroupStatus.CONFIRMED
                if entry.group.reader_deltas
                and entry.group.status in (EventGroupStatus.MATCHING, EventGroupStatus.REVISED)
                else EventGroupStatus.UNRESOLVED
            )
            entry.group = self._persist(
                entry.group.model_copy(update={"status": status, "closed_at": now})
            )
            entry.terminal = True
            closed.append(entry.group)
        return closed

    # -- clock-driven lifecycle -------------------------------------------- #
    def tick(self, now: datetime) -> list[EventGroup]:
        """Advance the injected clock: close quiet windows, resolve unknowns."""
        now = _aware(now)
        changed: list[EventGroup] = []
        for entry in list(self._entries.values()):
            group = entry.group
            quiet_enough = (now - entry.last_activity) >= timedelta(seconds=self.config.quiet_s)
            has_watts = bool(group.reader_deltas)
            if (
                group.status in (EventGroupStatus.MATCHING, EventGroupStatus.PROVISIONAL)
                and has_watts
                and self._all_closed(entry, now)
                and quiet_enough
            ):
                # Reader evidence with every window closed and a quiet period:
                # CONFIRMED (design §4).  P4's first post-sample moves a reader
                # group to PROVISIONAL; that is the normal path to CONFIRMED,
                # never to UNRESOLVED (which would starve T5 and L4 of every
                # reader-step group).
                entry.group = self._persist(
                    group.model_copy(update={"status": EventGroupStatus.CONFIRMED, "closed_at": now})
                )
                changed.append(entry.group)
            elif (
                group.status in (EventGroupStatus.DETECTED, EventGroupStatus.PROVISIONAL)
                and not has_watts
                and quiet_enough
            ):
                # No reader evidence ever arrived: there are no watts to
                # publish, so the group is UNRESOLVED.
                entry.group = self._persist(
                    group.model_copy(update={"status": EventGroupStatus.UNRESOLVED, "closed_at": now})
                )
                changed.append(entry.group)
        self._evict_closed(now)
        return changed

    def _evict_closed(self, now: datetime) -> None:
        """Drop closed groups older than ``retain_closed_s`` from memory.

        Their revisions are on disk; only the in-memory working set is bounded,
        so intake stays proportional to the *open* groups, not to every group
        ever formed.
        """
        horizon = timedelta(seconds=self.config.retain_closed_s)
        closed = (EventGroupStatus.CONFIRMED, EventGroupStatus.UNRESOLVED)
        stale = [
            group_id
            for group_id, entry in self._entries.items()
            if (entry.terminal or entry.group.status in closed)
            and now - _aware(entry.group.closed_at or entry.last_activity) >= horizon
        ]
        for group_id in stale:
            del self._entries[group_id]
            self._latest_revision.pop(group_id, None)
        if stale:
            gone = set(stale)
            for key in [k for k in self._persisted if k[0] in gone]:
                self._persisted.discard(key)
                self._content.pop(key, None)
                self._lifecycle.pop(key, None)

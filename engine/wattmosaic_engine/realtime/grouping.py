r"""Event group formation and late-arrival revision (P5).

Stage 6 of the real-time pipeline.  This module assembles
:class:`~wattmosaic_engine.contracts.EventGroup` objects from three kinds of
sub-event:

* reader steps (:class:`~wattmosaic_engine.contracts.MeasurementEvent`, via their
  immutable P4 :class:`~wattmosaic_engine.contracts.EventEvidence`);
* HA events (:class:`~wattmosaic_engine.contracts.HAEvent`), linked or
  unlinked (the runtime persists every emitted HA event eagerly; the candidate
  ring still holds unlinked events for grouping and candidate generation);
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
PROVISIONAL/CONFIRMED.  ``on_ha_group(group)`` fires once when a group holds HA
changes but no reader delta (and once more when it closes UNRESOLVED), so an
HA-only event still gets an explicit interpretation record (HB §18).

Every revision (including the first) is persisted through S16
``put_group_revision``.  A revision is immutable, so when a group's membership
grows the new content is appended as ``revision + 1``.  To keep a dense group's
cost bounded those appends are coalesced: a dirty group is re-persisted after
``persist_coalesce_s``, doubling per flush up to ``persist_max_interval_s``, and
always on close.  The ring-held unlinked HA events a published revision
references are offered again on write (idempotent and batched).

Production code never imports :mod:`wattmosaic_engine.runtime.fakes`.  The
:class:`TopologyView` used for co-movement is the only topology dependency;
tests supply the K08 fake, production supplies T1's ``TopologyGraph``.
"""

from __future__ import annotations

import contextlib
import hashlib
import math
from bisect import bisect_left, bisect_right, insort_right
from collections.abc import Callable, Iterable, Mapping, Sequence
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
    StepClass,
    SubEvent,
    SubEventKind,
    TopologyEdgeState,
    VersionTriple,
)
from ..ingestion.normalize import is_behavioural_state_change
from ..runtime.interfaces import TopologyView
from .candidate_ring import CandidateRing
from .step_journal import StepEntry
from .step_matching import (
    AMBIGUOUS_REASON,
    CADENCE_LAG_REASON,
    StepMatcher,
    sub_event_for,
)

__all__ = [
    "STRUCTURAL_LIFECYCLES",
    "DEFAULT_CONTEXT_MAX_SPREAD_S",
    "DEFAULT_PERSIST_COALESCE_S",
    "DEFAULT_PERSIST_MAX_INTERVAL_S",
    "DEFAULT_QUIET_S",
    "DEFAULT_TOLERANCE_S",
    "DEFAULT_SIMULTANEITY_S",
    "DEFAULT_STEP_COINCIDENCE_S",
    "AMBIGUOUS_REASON",
    "CADENCE_LAG_REASON",
    "NO_BEHAVIOURAL_CHANGE_REASON",
    "PRIMED_ONLY_REASON",
    "EVIDENCE_NOT_FINALIZED_REASON",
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
#: Physical simultaneity bound (seconds) for grouping two HA changes while the
#: cadence-aware matcher is active.  Observed 2026-12-25 owner light-off: one
#: coordinated five-light cluster fired within 0.19 s, while the fastest
#: sequential manual toggle pair was 1.51 s apart.  1.0 s sits between them and
#: well below the ~15.7 s CT cadence, so sequential switches are never merged by
#: a fixed interval -- they merge only when the CT cannot resolve them.
DEFAULT_SIMULTANEITY_S = 1.0
#: HA <-> reader-step coincidence bound (seconds) while the matcher is active:
#: a confirmed step's physical onset is associated with the change it coincides
#: with (within a couple of CT/HA reporting jitter) before the broader
#: cadence-aware window is consulted.
DEFAULT_STEP_COINCIDENCE_S = 2.0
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
#: A group whose membership grew is re-persisted after at most this delay, so a
#: member that joined an open group reaches ``event_groups`` in seconds rather
#: than at the next close (the live install's group revision trailed its ON
#: event by ~1 m 45 s).  The delay doubles per re-persist up to
#: ``persist_max_interval_s``, which keeps a dense group's re-serialisation
#: logarithmic in time instead of quadratic in members.
DEFAULT_PERSIST_COALESCE_S = 2.0
DEFAULT_PERSIST_MAX_INTERVAL_S = 60.0
#: Plain grouping reason recorded when a group holds HA sub-events but none is
#: a behavioural load state change (attribute-only / availability-only churn).
NO_BEHAVIOURAL_CHANGE_REASON = "no_behavioural_state_change"
#: Plain grouping reason recorded when a reader-only group's steps are all
#: primed (post-restart seed) readings: a primed sample seeds P2 and is not a
#: measured switch, so the group closes UNRESOLVED (dev.51 F5).
PRIMED_ONLY_REASON = "primed_only_evidence"
#: Plain grouping reason recorded when a quiet group with numeric deltas has
#: not yet been corroborated by finalized evidence: it stays PROVISIONAL (not
#: CONFIRMED) until every cited evidence row is finalized (dev.52).
EVIDENCE_NOT_FINALIZED_REASON = "evidence_not_finalized"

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
    simultaneity_s: float = DEFAULT_SIMULTANEITY_S
    step_coincidence_s: float = DEFAULT_STEP_COINCIDENCE_S
    tolerance_s: float = DEFAULT_TOLERANCE_S
    quiet_s: float = DEFAULT_QUIET_S
    retain_closed_s: float = DEFAULT_RETAIN_CLOSED_S
    max_span_s: float = DEFAULT_MAX_SPAN_S
    #: Delay before a grown group's new revision is written (see
    #: ``DEFAULT_PERSIST_COALESCE_S``), doubling up to
    #: ``persist_max_interval_s``.  ``0`` persists on every join.
    persist_coalesce_s: float = DEFAULT_PERSIST_COALESCE_S
    persist_max_interval_s: float = DEFAULT_PERSIST_MAX_INTERVAL_S

    def __post_init__(self) -> None:
        object.__setattr__(self, "context_max_spread_s", _seconds(self.context_max_spread_s, "context_max_spread_s"))
        object.__setattr__(
            self, "simultaneity_s", _seconds(self.simultaneity_s, "simultaneity_s")
        )
        object.__setattr__(
            self,
            "step_coincidence_s",
            _seconds(self.step_coincidence_s, "step_coincidence_s"),
        )
        object.__setattr__(self, "tolerance_s", _seconds(self.tolerance_s, "tolerance_s"))
        object.__setattr__(self, "quiet_s", _seconds(self.quiet_s, "quiet_s"))
        object.__setattr__(self, "retain_closed_s", _seconds(self.retain_closed_s, "retain_closed_s"))
        object.__setattr__(self, "max_span_s", _seconds(self.max_span_s, "max_span_s"))
        object.__setattr__(
            self, "persist_coalesce_s", _seconds(self.persist_coalesce_s, "persist_coalesce_s")
        )
        object.__setattr__(
            self,
            "persist_max_interval_s",
            _seconds(self.persist_max_interval_s, "persist_max_interval_s"),
        )


# --------------------------------------------------------------------------- #
# Pure helpers
# --------------------------------------------------------------------------- #


def make_group_id(sub_event_ids: Iterable[str]) -> str:
    """Stable group id: hash of the sorted member sub-event ids (design §4)."""
    canonical = "\0".join(sorted(str(item) for item in sub_event_ids))
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return f"grp-{digest[:16]}"


def build_ha_sub_event(event: HAEvent) -> SubEvent:
    """One HA change -> one sub-event at the event's own ``observed_at``.

    A change of state is a state sub-event even when the same HA update also
    changed attributes: ``HASource``/replay report ``attributes_delta`` as the
    attribute diff, which is non-empty whenever a light's brightness or a
    switch's last-triggered stamp rides along with the toggle.  Only a change
    that leaves the state as it was is an attribute sub-event.
    """
    state_changed = (
        event.to_state is not None and event.from_state != event.to_state
    ) or (
        event.to_state is None and event.from_state is not None
    )
    kind = (
        SubEventKind.HA_STATE
        if state_changed or not event.attributes_delta
        else SubEventKind.HA_ATTRIBUTE
    )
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
    #: The id the bounded step journal recorded for this step, when matched
    #: from the journal rather than delivered directly by P3.
    journal_evidence_id: str | None = None

    @property
    def reader_id(self) -> str:
        return self.event.reader_id


def _missing_reader_delta(reader: str) -> ReaderDelta:
    """The one justified absence a reader contributes when ambiguous."""
    return ReaderDelta(
        reader_id=reader,
        delta_w=None,
        sigma_w=None,
        completeness="missing",
        evidence_ref=None,
    )


def _dedupe_steps(steps: Sequence[_Step]) -> list[_Step]:
    """Drop an identical re-delivery of the same step of one reader.

    Two *distinct* steps of a reader stay distinct so the caller can collapse
    them to one justified absence.  Re-delivering the same evidence/event
    object must never create a second delta.
    """
    seen: set[tuple[Any, ...]] = set()
    unique: list[_Step] = []
    for step in steps:
        key = (
            step.reader_id,
            step.evidence_id,
            step.journal_evidence_id,
            step.event.event_id,
        )
        if key in seen:
            continue
        seen.add(key)
        unique.append(step)
    return unique


def _node_onsets(sub: SubEvent | _Step) -> tuple[datetime, datetime]:
    if isinstance(sub, _Step):
        return _aware(sub.event.onset_lo), _aware(sub.event.onset_hi)
    return sub.observed_at, sub.observed_at + timedelta(seconds=sub.timestamp_uncertainty_s)


def _step_aligned_onset(
    step: _Step, matcher: Any | None
) -> tuple[datetime, datetime]:
    """A group step's onset interval on the engine clock (skew removed)."""
    if matcher is not None:
        journal = matcher.journal.find_entry(
            event=step.event,
            evidence_id=step.journal_evidence_id or step.evidence_id,
        )
        if journal is not None:
            return journal.aligned_onset()
    return _aware(step.event.onset_lo), _aware(step.event.onset_hi)


def _step_brackets(
    onset: tuple[datetime, datetime], at: datetime, co: timedelta
) -> bool:
    """Whether the HA instant ``at`` lies in a P3 onset envelope ± ``co``.

    A P3 step's physical onset interval is ``[onset_lo, onset_hi]`` (last pre
    sample .. trigger sample; the switch lies inside it).  "This step is near
    / coincides with the HA change at ``at``" is therefore the widened envelope
    ``onset_lo - co <= at < onset_hi + co``, NOT ``|onset_lo - at| <= co``:
    ``onset_lo`` is up to one cadence before the trigger and the HA instant,
    so onset-only distance misses a step whose envelope clearly brackets the
    change (dev.38 single-light sequential toggle).  The upper edge is
    half-open so an HA instant exactly ``co`` after the trigger belongs to the
    next sequential switch (3 s cadence regression); the live dev.38 instants
    sit strictly inside the envelope.
    """
    lo, hi = onset
    return lo - co <= _aware(at) < hi + co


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
        reasons = set(uf.reasons.get(root, set()))
        deltas: list[ReaderDelta] = []
        steps_by_reader: dict[str, list[_Step]] = {}
        for i in indices:
            step = nodes[i][3]
            if step is None:
                continue
            steps_by_reader.setdefault(step.reader_id, []).append(step)
        for reader in sorted(steps_by_reader):
            reader_steps = _dedupe_steps(steps_by_reader[reader])
            if len(reader_steps) > 1:
                # One reader contributes at most one delta per group.  Two
                # distinct steps cannot be attributed to one / the other, so
                # the reader keeps one justified absence (HB §18), never two
                # numeric deltas and never the nearest pick.
                reasons.add(AMBIGUOUS_REASON)
                deltas.append(_missing_reader_delta(reader))
                continue
            step = reader_steps[0]
            delta = step.event.delta_w
            # A missing measurement stays None, never 0.0 (HB §18).
            completeness = "complete" if delta is not None else "missing"
            deltas.append(
                ReaderDelta(
                    reader_id=reader,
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
                grouping_reasons=sorted(reasons),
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
    #: Readers whose step assignment is ambiguous: their group carries one
    #: ``None``/``missing`` delta and no complete step is ever attributed.
    ambiguous_readers: set[str] = field(default_factory=set)
    #: The justified-absence delta for each ambiguous reader, rebuilt into
    #: ``group.reader_deltas`` by :meth:`GroupingEngine._update_deltas`.
    ambiguous_deltas: dict[str, ReaderDelta] = field(default_factory=dict)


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
        Optional P1 candidate ring.  The runtime persists every emitted HA
        event eagerly; the ring keeps recent unlinked events available for
        grouping and candidate generation.
    persist_ha_event:
        Optional sink for the ring-held events a persisted revision references
        (an idempotent batched safety net; e.g. S16 ``put_ha_events``).
    on_ready / on_revised:
        Callbacks; ``on_ready`` fires once at MATCHING, ``on_revised`` fires with
        each REVISED group after PROVISIONAL/CONFIRMED.
    on_ha_group:
        Callback for a group that holds HA changes but no reader delta.  Such a
        group is never "ready" for a numeric solve (``on_ready`` would claim
        watts it does not have), yet it still needs an interpretation record:
        HB §18's honest outcome is an explicit null/group, not silence.  Fired
        once when the group forms and once when it closes.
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
        on_ha_group: GroupSink | None = None,
        config: GroupConfig | None = None,
        put_group_revision: GroupPersistence | None = None,
        step_matcher: StepMatcher | None = None,
        mapping: Any | None = None,
        link_resolver: Any | None = None,
        finalize_evidence: Callable[[EventGroup, datetime], None] | None = None,
    ) -> None:
        self.versions = versions
        self.repository = repository
        self._put_group = put_group_revision or repository.put_group_revision
        #: Optional hook that closes/finalizes the evidence windows cited by a
        #: group just before the engine confirms it (dev.52 F2).  Without a
        #: hook only already-finalized evidence permits CONFIRMED.
        self._finalize_evidence = finalize_evidence
        self.topology = topology
        #: Narrow relevance view for cadence-aware candidate matching.  When
        #: ``mapping``/``link_resolver`` are supplied, a journal step is only a
        #: candidate for a group whose HA changes resolve (entity link ->
        #: mapping subject -> own reader + structural ancestors) to that
        #: reader.  Without them the old all-readers behaviour stands.
        self.mapping = mapping
        self.link_resolver = link_resolver
        self.ring = ring
        self.persist_ha_event = persist_ha_event
        self.on_ready = on_ready
        self.on_revised = on_revised
        self.on_ha_group = on_ha_group
        self.config = config or GroupConfig()
        self.step_matcher = step_matcher
        self._entries: dict[str, _Entry] = {}
        self._closed: dict[str, _Entry] = {}
        # Append-only: a group revision is written to S16 exactly once.  Status
        # transitions mutate the in-memory group in place (same revision), so
        # they never re-insert a row (which would violate the PK).  A REVISED
        # group has revision+1 and is therefore persisted as a new row.
        self._persisted: set[tuple[str, int]] = set()
        self._lifecycle: dict[tuple[str, int], tuple[str, datetime | None, tuple[str, ...]]] = {}
        #: Content each stored revision froze; a change means a new revision.
        self._content: dict[tuple[str, int], tuple[Any, ...]] = {}
        self._latest_revision: dict[str, int] = {}
        #: Groups whose content grew after its current revision was stored and
        #: whose next revision is not written yet: ``group_id -> (due_at,
        #: interval_s)``.  A dense group's re-serialisation is O(members), so
        #: persisting on every join made the cost quadratic; joins coalesce
        #: into the pending write (never moving its deadline out), the interval
        #: doubles per write up to ``persist_max_interval_s`` and a close always
        #: flushes.
        self._dirty: dict[str, tuple[datetime, float]] = {}
        #: Backoff state of a previously dirty group: ``group_id ->
        #: (next_interval_s, last_write_at)``.  A quiet group resets to the base
        #: coalescing delay, so an isolated later change is still prompt.
        self._persist_backoff: dict[str, tuple[float, datetime]] = {}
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

    def is_evidence_open(self, evidence_id: str) -> bool:
        """Whether an open (non-terminal) group still cites ``evidence_id``."""
        if not evidence_id:
            return False
        for entry in self._entries.values():
            if entry.terminal or not self._joinable(entry):
                continue
            for step in entry.steps:
                if step.evidence_id == evidence_id:
                    return True
                if step.journal_evidence_id == evidence_id:
                    return True
            for delta in entry.group.reader_deltas:
                ref = delta.evidence_ref
                if ref is not None and ref.id == evidence_id:
                    return True
        return False

    def ha_events(self, group_id: str) -> tuple[HAEvent, ...]:
        """The HA events behind a live group's HA sub-events (read-only).

        A sub-event only references its HA event by id; the event loop needs the
        entity id and instant to resolve ``ha_entity_links`` (DEC-08).
        """
        entry = self._entries.get(group_id)
        return () if entry is None else tuple(entry.ha_events)

    def open_ha_groups(self) -> list[tuple[EventGroup, tuple[HAEvent, ...]]]:
        """Open groups holding at least one HA change, with their events.

        Read-only intake view used by the runtime's clean single-toggle
        placement hook before a reader step is offered normally.
        """
        out: list[tuple[EventGroup, tuple[HAEvent, ...]]] = []
        for entry in self._entries.values():
            if not self._joinable(entry) or not entry.ha_events:
                continue
            out.append((entry.group, tuple(entry.ha_events)))
        return out

    @staticmethod
    def _content_key(group: EventGroup) -> tuple[Any, ...]:
        """What a stored revision freezes: its sub-events and reader deltas.

        Order-independent: the same membership reconstructed in a different
        arrival order is not new content and must not bump a revision.
        """
        return (
            tuple(sorted(sub.sub_event_id for sub in group.sub_events)),
            tuple(
                sorted(
                    (
                        d.reader_id,
                        d.delta_w,
                        d.sigma_w,
                        d.evidence_ref.id if d.evidence_ref else None,
                        d.completeness,
                    )
                    for d in group.reader_deltas
                )
            ),
        )

    def _coalesce_interval(self, group_id: str, now: datetime) -> float:
        """Coalescing delay for the next growth of ``group_id``."""
        base = self.config.persist_coalesce_s
        if base <= 0.0:
            return 0.0
        cap = max(base, self.config.persist_max_interval_s)
        state = self._persist_backoff.get(group_id)
        if state is None:
            return base
        interval, last_write = state
        if now - last_write >= timedelta(seconds=cap):
            # The group has been quiet long enough: an isolated new change
            # must be persisted promptly again, not at the old burst backoff.
            self._persist_backoff.pop(group_id, None)
            return base
        return min(max(interval, base), cap)

    def _mark_dirty(self, group: EventGroup, now: datetime) -> None:
        """Note ``group`` needs its grown content written soon (coalesced)."""
        now = _aware(now)
        group_id = group.group_id
        if group_id in self._dirty:
            # Already scheduled: more joins coalesce into that pending write.
            # Never push its deadline out -- a burst of joins must not delay
            # the first flushed revision towards ``persist_max_interval_s``.
            return
        interval = self._coalesce_interval(group_id, now)
        self._dirty[group_id] = (now + timedelta(seconds=interval), interval)

    def _flush_entry(self, entry: _Entry, now: datetime, *, force: bool = False) -> EventGroup | None:
        """Write a dirty group's grown content once its coalescing delay elapsed."""
        now = _aware(now)
        group_id = entry.group.group_id
        marker = self._dirty.get(group_id)
        if marker is None:
            return None
        due, interval = marker
        if not force and now < due:
            return None
        if self._content_key(entry.group) == self._content.get(
            (group_id, entry.group.revision)
        ):
            # The stored revision already freezes this content (e.g. only the
            # lifecycle moved): the lifecycle path writes it; nothing to flush.
            self._dirty.pop(group_id, None)
            self._persist_backoff.pop(group_id, None)
            return None
        self._dirty.pop(group_id, None)
        before = entry.group.revision
        entry.group = self._persist(entry.group)
        base = self.config.persist_coalesce_s
        if base > 0.0 and entry.group.revision != before:
            cap = max(base, self.config.persist_max_interval_s)
            self._persist_backoff[group_id] = (
                min(max(interval, base) * 2.0, cap),
                now,
            )
        if entry.group.revision != before:
            # The revision number itself is part of the published content, so
            # the event loop must hear about the new revision too.
            if entry.group.status == EventGroupStatus.REVISED:
                if self.on_revised is not None:
                    self.on_revised(entry.group)
            else:
                self._refresh_ready(entry)
        return entry.group

    def _flush_dirty(self, now: datetime) -> None:
        """Flush every grown group whose coalescing delay elapsed."""
        for group_id in list(self._dirty):
            entry = self._entries.get(group_id)
            if entry is None:
                self._dirty.pop(group_id, None)
                continue
            self._flush_entry(entry, now)

    def _note_growth(self, entry: _Entry, now: datetime) -> None:
        """Mark a stored group whose content grew for a coalesced re-persist.

        Never compares the content here: the content key is O(members), and this
        runs on every join (a dense group made that quadratic).  ``_flush_entry``
        compares once when the coalescing delay is due.
        """
        if (entry.group.group_id, entry.group.revision) not in self._persisted:
            return
        self._mark_dirty(entry.group, now)

    def flush_dirty(self, now: datetime, *, force: bool = False) -> None:
        """Write grown groups whose coalescing delay elapsed (or all if forced)."""
        if force:
            for entry in list(self._entries.values()):
                self._flush_entry(entry, now, force=True)
            return
        self._flush_dirty(now)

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
        # Grouping reasons belong to the lifecycle close (e.g. a churn-only
        # UNRESOLVED close records ``no_behavioural_state_change``), so a
        # reasons-only change must still reach ``update_group_lifecycle``.
        lifecycle = (
            str(getattr(group.status, "value", group.status)),
            group.closed_at,
            tuple(group.grouping_reasons),
        )
        if key in self._persisted:
            # Same revision, new lifecycle state (MATCHING -> PROVISIONAL ->
            # CONFIRMED with closed_at): record the transition, never re-insert.
            if self._lifecycle.get(key) != lifecycle and self._update_lifecycle is not None:
                self._update_lifecycle(group)
                self._lifecycle[key] = lifecycle
            # Any dirty marker on this key is already frozen by the stored row
            # (the content branch above would have bumped the revision).
            self._dirty.pop(group.group_id, None)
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
            self._dirty.pop(group.group_id, None)
            return group
        self._put_group(group)
        self._persisted.add(key)
        self._content[key] = content
        self._latest_revision[group.group_id] = max(
            self._latest_revision.get(group.group_id, 0), group.revision
        )
        self._lifecycle[key] = lifecycle
        self._dirty.pop(group.group_id, None)
        # Every emitted HA event is persisted eagerly by the runtime; this
        # re-offer is an idempotent batched safety net for ring-held events.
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
        if self.step_matcher is not None:
            spread = min(spread, self.config.simultaneity_s)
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
        if self.step_matcher is not None:
            # With cadence-aware matching active, direct temporal overlap is
            # physical simultaneity only: a reader step's confirmation-length
            # evidence window ([onset_lo, onset_hi] can span minutes) must never
            # chain sequential manual toggles into one ambiguous group.
            at = _aware(event.observed_at)
            sim = timedelta(seconds=self.config.simultaneity_s)
            times = entry.ha_times
            if times:
                pos = bisect_left(times, at - sim)
                if pos < len(times) and times[pos] <= at + sim:
                    return True
                # Two rapid transitions of the *same* entity (rocker bounce, a
                # script turning one light off then on) keep the pre-existing
                # widened-overlap grouping; distinct entities 3+ s apart are
                # separate physical switches (owner light-off 2026-12-25).
                tol2 = timedelta(seconds=2.0 * self.config.tolerance_s)
                for known in entry.ha_events:
                    if (
                        known.entity_id == event.entity_id
                        and abs(_aware(known.observed_at) - at) <= tol2
                    ):
                        return True
            if entry.steps:
                # A reader step's physical onset is its P3 envelope
                # [onset_lo, onset_hi]; the switch that caused it lies inside
                # it.  Require the HA instant to be inside that envelope widened
                # by ``step_coincidence_s`` (the same bracket used everywhere
                # else), which is narrower than chaining sequential toggles
                # through the full confirmation envelope (owner light-off
                # 2026-12-25) yet accepts a step whose onset_lo precedes the HA
                # change by up to one cadence (dev.38).
                step_pad = timedelta(seconds=self.config.step_coincidence_s)
                # Fast rejection on the sorted onset_lo index: could any step
                # lie within the widened envelope of ``at``?
                pos = bisect_right(entry.step_los, at + step_pad) - 1
                if pos < 0 or entry.step_hi_prefix[pos] <= at - step_pad:
                    return False
                for step in entry.steps:
                    onset = _step_aligned_onset(step, self.step_matcher)
                    if not _step_brackets(onset, at, step_pad):
                        continue
                    # One step whose envelope brackets two distinct HA changes
                    # cannot explain either uniquely: never chain the second
                    # change into the first group here.  Let it open its own
                    # group; the shared step then contends and both groups go
                    # ambiguous (HB §18 / dev.38 honesty test).
                    return not any(
                        abs(t - at) > sim and _step_brackets(onset, t, step_pad)
                        for t in times
                    )
            return False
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
        if self.step_matcher is not None:
            # With cadence-aware matching active, a step joins an entry that
            # already holds steps only when it is physically coincident with
            # one of them (nested CTs of one switch, HB §17); the broad
            # confirmation envelope must not chain sequential switches.
            co = timedelta(seconds=self.config.step_coincidence_s)
            low, high = step_lo - co, step_lo + co
            pos = bisect_left(entry.step_los, low)
            return pos < len(entry.step_los) and entry.step_los[pos] <= high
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

    @staticmethod
    def _has_watts(group: EventGroup) -> bool:
        """Whether a group holds at least one numeric (non-missing) delta.

        An ambiguity-only group carries ``delta_w=None``/``missing`` deltas for
        its readers: that is a justified absence (HB §18), not watts, and it
        must never drive a CONFIRMED lifecycle or a numeric solve.
        """
        return any(d.delta_w is not None for d in group.reader_deltas)

    @staticmethod
    def _has_behavioural_state_change(entry: _Entry) -> bool:
        """Whether ``entry`` holds at least one genuine behavioural HA change.

        Attribute-only updates, availability churn (a missing/unavailable
        ``to_state`` or a transition out of ``unknown``/``unavailable``),
        same-state events, telemetry domains and WattMosaic's own output entities
        are not load switching.  A reader-only group (no HA sub-event at all) is
        not blocked by this (dev.36).
        """
        return any(
            is_behavioural_state_change(
                event.entity_id,
                event.from_state,
                event.to_state,
            )
            for event in entry.ha_events
        )

    def _all_steps_primed(self, entry: _Entry) -> bool:
        """Whether every reader step of ``entry`` is a primed seed.

        Applies to a reader-only group or one with HA sub-events: a primed
        seed beside an HA change is still not a measured switch (dev.54 F4),
        unless a later real non-primed step also joined the group.
        """
        return bool(entry.steps) and all(
            self._step_primed(step) for step in entry.steps
        )

    def _primed_only(self, entry: _Entry) -> bool:
        """Whether every reader step of a reader-only group is a primed seed."""
        if entry.ha_events or not entry.steps:
            return False
        return self._all_steps_primed(entry)

    def _evidence_row(self, evidence_id: str | None) -> Any | None:
        """Stored evidence row for ``evidence_id`` when the repo supports it."""
        if not evidence_id:
            return None
        getter = getattr(self.repository, "evidence", None)
        if not callable(getter):
            return None
        try:
            return getter(str(evidence_id))
        except Exception:  # noqa: BLE001 - an optional lookup never breaks close
            return None

    def _evidence_finalized(self, group: EventGroup) -> bool:
        """Whether every numeric reader delta cites finalized evidence.

        A group whose repository exposes no per-row ``evidence`` lookup (an
        engine-only harness) or whose cited rows do not exist yet cannot be
        held back: only an *existing* unfinalized row blocks confirmation.
        """
        deltas = [d for d in group.reader_deltas if d.delta_w is not None]
        if not deltas:
            return True
        for delta in deltas:
            eid = delta.evidence_ref.id if delta.evidence_ref is not None else None
            row = self._evidence_row(eid)
            if row is not None and not bool(getattr(row, "finalized", False)):
                return False
        return True

    @staticmethod
    def _mark_evidence_not_finalized(entry: _Entry) -> EventGroup:
        """Record the plain reason a quiet numeric group did not confirm yet."""
        reasons = set(entry.group.grouping_reasons)
        if EVIDENCE_NOT_FINALIZED_REASON not in reasons:
            reasons.add(EVIDENCE_NOT_FINALIZED_REASON)
            entry.group = entry.group.model_copy(
                update={"grouping_reasons": sorted(reasons)}
            )
        return entry.group

    def _confirms(self, entry: _Entry) -> bool:
        """Whether ``entry`` may close CONFIRMED (numeric delta + real trigger).

        A numeric reader delta confirms only when the same group also carries a
        genuine behavioural load state change, or carries no HA sub-event at all
        (a reader-only step group such as a fridge compressor).  A group whose
        only HA sub-events are attribute-only / availability-only churn stays
        UNRESOLVED even if a delta arrived: the delta came from an unrelated
        load and has no candidate (dev.36).  A reader-only group built solely
        from primed (post-restart seed) steps is not confirmed either (dev.51
        F5): a primed reading seeds P2, it is not a measured switch.
        """
        group = entry.group
        if not self._has_watts(group):
            return False
        if self._all_steps_primed(entry):
            return False
        if not entry.ha_events:
            return True
        return self._has_behavioural_state_change(entry)

    @staticmethod
    def _mark_no_behavioural_change(entry: _Entry) -> EventGroup:
        """Record the plain reason a churn-only group did not confirm."""
        reasons = set(entry.group.grouping_reasons)
        if NO_BEHAVIOURAL_CHANGE_REASON not in reasons:
            reasons.add(NO_BEHAVIOURAL_CHANGE_REASON)
            entry.group = entry.group.model_copy(
                update={"grouping_reasons": sorted(reasons)}
            )
        return entry.group

    def _update_deltas(self, entry: _Entry) -> None:
        deltas: list[ReaderDelta] = []
        steps_by_reader: dict[str, list[_Step]] = {}
        for step in entry.steps:
            steps_by_reader.setdefault(step.reader_id, []).append(step)
        for reader in sorted(steps_by_reader):
            if reader in entry.ambiguous_readers:
                continue
            reader_steps = _dedupe_steps(steps_by_reader[reader])
            if len(reader_steps) > 1:
                # A later primed/final step of one reader supersedes the
                # earlier primed step instead of collapsing the reader to an
                # absence; one numeric delta (the later step) is published.
                if self._primed_supersession(reader_steps):
                    latest = max(reader_steps, key=lambda s: _aware(s.event.onset_lo))
                    deltas.append(self._delta_for(latest))
                    continue
                # Defensive invariant: a reader never publishes two numeric
                # deltas in one group.  Paths that did not run the cadence
                # ambiguity guard (no matcher / no HA time) still collapse to
                # one justified absence, and the reader is treated as
                # ambiguous for later arrivals too.
                entry.ambiguous_readers.add(reader)
                entry.ambiguous_deltas.setdefault(
                    reader, _missing_reader_delta(reader)
                )
                continue
            deltas.append(self._delta_for(reader_steps[0]))
        ambiguous_ref = entry.ambiguous_deltas
        for reader in sorted(entry.ambiguous_readers):
            # An ambiguous reader contributes exactly one justified absence; if
            # every step of that reader is in the group and the ambiguity is
            # only one window over an earlier clean step, keep None (never a
            # pick, never 0).
            deltas.append(ambiguous_ref[reader])
        deltas.sort(key=lambda d: (d.reader_id, d.evidence_ref.id if d.evidence_ref else ""))
        entry.group = entry.group.model_copy(update={"reader_deltas": deltas})

    def _step_primed(self, step: _Step) -> bool:
        matcher = self.step_matcher
        journal = None
        if matcher is not None:
            journal = matcher.journal.find_entry(
                event=step.event,
                evidence_id=step.journal_evidence_id or step.evidence_id,
            )
        if journal is not None and "primed" in journal.quality_flag_values:
            return True
        # The journal can disagree with the persisted evidence row: the window
        # propagates ``primed`` from a pre-window sample, while P3's journal
        # reads only the sample at ``onset_hi`` (dev.54 F4).  A primed flag on
        # the cited evidence row is authoritative even when a journal entry
        # exists without it, and covers the journal-less restart shape (dev.52
        # F1).
        row = self._evidence_row(step.evidence_id)
        if row is None:
            return False
        flags = {str(getattr(f, "value", f)) for f in (row.quality_flags or ())}
        return "primed" in flags

    def _primed_supersession(self, steps: Sequence[_Step]) -> bool:
        """Whether a later step supersedes an earlier primed/unfinalized one."""
        if len(steps) < 2:
            return False
        ordered = sorted(steps, key=lambda s: _aware(s.event.onset_lo))
        return all(self._step_primed(s) for s in ordered[:-1]) and len(
            {_aware(s.event.onset_lo) for s in ordered}
        ) == len(ordered)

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
        if step.reader_id in entry.ambiguous_readers:
            return
        existing = [
            d for d in entry.group.reader_deltas if d.reader_id == step.reader_id
        ]
        if not existing:
            entry.group = entry.group.model_copy(
                update={
                    "reader_deltas": [
                        *entry.group.reader_deltas,
                        self._delta_for(step),
                    ]
                }
            )
            return
        # Idempotent re-delivery of the same step keeps the single entry; a
        # second distinct step of this reader collapses to one justified
        # absence rather than appending a duplicate numeric delta.
        current = existing[0]
        if (
            len(existing) == 1
            and current.delta_w == step.event.delta_w
            and current.sigma_w == step.event.sigma_w
            and current.evidence_ref is not None
            and current.evidence_ref.id
            == (step.journal_evidence_id or step.evidence_id)
        ):
            return
        entry.ambiguous_readers.add(step.reader_id)
        entry.ambiguous_deltas[step.reader_id] = _missing_reader_delta(step.reader_id)
        self._update_deltas(entry)

    def _deliver_ambiguity(
        self,
        entry: _Entry,
        prior_revision: int,
        prior_content: tuple[Any, ...],
    ) -> None:
        """Persist an ambiguity correction and make sure inference hears it.

        Correcting a group that was already handed to inference (its numeric
        attribution becomes ``None``/``missing``) changes its *content*, not
        just a label: ``_persist`` therefore writes a new immutable revision.
        A new revision must be re-delivered, or the published result keeps the
        first-come number the ambiguity rule forbids.  A new revision goes out
        via ``on_revised``; an open MATCHING/PROVISIONAL group whose content
        changed on the same revision is re-offered via ``_refresh_ready``.
        """
        if self._content_key(entry.group) == prior_content:
            entry.group = self._persist(entry.group)
            return
        entry.group = self._persist(entry.group)
        if entry.group.revision != prior_revision:
            if self.on_revised is not None:
                self.on_revised(entry.group)
        else:
            self._refresh_ready(entry)

    def _reader_step_ambiguous(self, entry: _Entry, reader: str) -> bool:
        """Whether ``entry`` holds more than one step of ``reader`` in one window.

        A second step of the same reader that also intersects the group's HA
        change is an ambiguity: the reader must contribute one justified
        absence (HB §18), never two numeric deltas and never the nearest pick.
        """
        matcher = self.step_matcher
        if matcher is None or not entry.ha_times:
            return False
        steps = [s for s in entry.steps if s.reader_id == reader]
        if len(steps) < 2:
            return False
        for at in entry.ha_times:
            window = matcher.window_for(reader, at)
            hits = 0
            for known in steps:
                journal = matcher.journal.find_entry(
                    event=known.event,
                    evidence_id=known.journal_evidence_id or known.evidence_id,
                )
                if journal is not None:
                    lo, hi = journal.aligned_onset()
                else:
                    lo, hi = _aware(known.event.onset_lo), _aware(known.event.onset_hi)
                if window.contains(lo, hi):
                    hits += 1
            if hits > 1:
                return True
        return False

    def _mark_reader_ambiguous(self, entry: _Entry, reader: str, evidence_ids: Iterable[str]) -> None:
        """Make ``reader``'s contribution a justified absence in ``entry``.

        Every candidate step is kept as a sub-event (so the envelope is
        visible), but the reader contributes exactly one ``delta_w=None`` /
        ``completeness="missing"`` delta: no candidate is silently chosen
        (HB §18, never ``0``), and the step is poisoned for later groups.  The
        correction is persisted and re-delivered when it changes content.
        """
        prior_revision = entry.group.revision
        prior_content = self._content_key(entry.group)
        ids = [str(eid) for eid in evidence_ids if eid]
        if self.step_matcher is not None:
            # Scope the ambiguity to this group so evicting/retiring it cannot
            # leave an unrelated step poisoned forever.
            self.step_matcher.mark_ambiguous(ids, entry.group.group_id)
        if not reader:
            return
        entry.ambiguous_readers.add(reader)
        entry.ambiguous_deltas[reader] = ReaderDelta(
            reader_id=reader,
            delta_w=None,
            sigma_w=None,
            completeness="missing",
            evidence_ref=None,
        )
        reasons = set(entry.group.grouping_reasons)
        reasons.add(AMBIGUOUS_REASON)
        entry.group = entry.group.model_copy(update={"grouping_reasons": sorted(reasons)})
        self._update_deltas(entry)
        self._deliver_ambiguity(entry, prior_revision, prior_content)

    # -- cadence-aware step matching ---------------------------------------- #
    def _event_for_entry(self, entry: StepEntry) -> MeasurementEvent:
        """The P3 event of a journal entry (the stored one, else rebuilt).

        The runtime records the event it saw, so matching normally reuses it.
        A journal populated without one (a backfill) is still matchable: the
        rebuilt event carries the entry's own onset bounds and measurement.
        """
        if entry.event is not None:
            return entry.event
        gap = entry.delta_w is None
        return MeasurementEvent(
            event_id=entry.event_id
            or f"mev-{entry.reader_id}-{entry.onset_lo.isoformat()}",
            reader_id=entry.reader_id,
            delta_w=entry.delta_w,
            sigma_w=entry.sigma_w,
            z_score=None if gap else 0.0,
            step_class=StepClass.DATA_GAP if gap else StepClass.SUSTAINED,
            onset_lo=entry.onset_lo,
            onset_hi=entry.onset_hi,
            pre_level_w=None,
            post_level_w=None,
            quality_score=0.0,
            detected_at=entry.onset_hi,
        )

    def _step_from_journal(self, entry: StepEntry) -> _Step:
        """Bind one journal entry to the sub-event/delta the group will carry."""
        event = self._event_for_entry(entry)
        return _Step(
            event,
            entry.evidence_id or f"evd-{event.event_id}",
            journal_evidence_id=entry.evidence_id,
        )

    def _entry_has_journal_step(self, entry: _Entry, step: StepEntry) -> bool:
        for known in entry.steps:
            if step.evidence_id is not None and known.journal_evidence_id == step.evidence_id:
                return True
            if step.event is not None and known.event is step.event:
                return True
            if (
                known.reader_id == step.reader_id
                and known.event.onset_lo == step.onset_lo
                and known.event.onset_hi == step.onset_hi
                and known.event.delta_w == step.delta_w
            ):
                return True
        return False

    def _claim_journal(self, entry: _Entry, step: StepEntry, evidence_id: str | None = None) -> None:
        """Claim a journal step for ``entry`` and alias any runtime evidence id."""
        if self.step_matcher is None or step.evidence_id is None:
            return
        group_id = entry.group.group_id
        self.step_matcher.claim(step.evidence_id, group_id)
        if evidence_id is not None:
            self.step_matcher.alias(evidence_id, step.evidence_id)

    def _attach_journal_step(
        self,
        entry: _Entry,
        step: StepEntry,
        *,
        evidence_id: str | None = None,
    ) -> _Step:
        """Add one matched journal step as an ordinary sub-event and delta."""
        wrapped = self._step_from_journal(step)
        self._append_sub(entry, sub_event_for(step))
        self._append_step(entry, wrapped)
        self._append_delta(entry, wrapped)
        self._claim_journal(entry, step, evidence_id)
        reasons = set(entry.group.grouping_reasons)
        reasons.add(CADENCE_LAG_REASON)
        entry.group = entry.group.model_copy(update={"grouping_reasons": sorted(reasons)})
        return wrapped

    def _claimed_by_coincident_group(self, candidate: Any, at: datetime) -> bool:
        """Whether ``candidate`` was already claimed by a group near its step."""
        matcher = self.step_matcher
        if matcher is None or candidate.entry.evidence_id is None:
            return False
        owner = matcher.owner(candidate.entry.evidence_id)
        if owner is None:
            return False
        other = self._entries.get(owner)
        if other is None:
            return False
        if not other.ha_times:
            # A reader-only group already owns this step (its HA change, if
            # any, joins via ``_reader_only_targets``); an unrelated sequential
            # change must not contend for it.
            return True
        co = timedelta(seconds=self.config.step_coincidence_s)
        onset = candidate.entry.aligned_onset()
        if _step_brackets(onset, at, co):
            # The step also brackets this group's HA change: genuine
            # contention between two coincident groups, never "already
            # claimed" by one of them.
            return False
        return any(_step_brackets(onset, t, co) for t in other.ha_times)

    # -- relevance filter (Item 23) ---------------------------------------- #
    @staticmethod
    def _mapping_lifecycle(mapping: Any, subject: tuple[str, str]) -> str | None:
        """The observable mapping edge lifecycle for ``subject`` (None if absent)."""
        getter = getattr(mapping, "edge_lifecycle", None)
        if callable(getter):
            try:
                value = getter(subject)
            except Exception:  # noqa: BLE001 - a view read must not break intake
                value = None
            if value is not None:
                return str(getattr(value, "value", value))
        for edge in getattr(mapping, "edges", lambda: ())() or ():
            if (
                getattr(edge, "subject_kind", None) == subject[0]
                and getattr(edge, "subject_id", None) == subject[1]
            ):
                return str(getattr(getattr(edge, "lifecycle", None), "value", getattr(edge, "lifecycle", None)))
        return None

    def _relevant_readers(self, entry: _Entry, at: datetime) -> set[str] | None:
        """Readers relevant to ``entry``'s HA changes, or ``None`` to keep all.

        A linked subject resolves through the mapping view to its most-specific
        reader; that reader and its STRUCTURAL CONTAINS ancestors are the scope
        a step may legitimately explain (the same reachability
        :mod:`electrical.operator` uses).  Hidden (retired/rejected) mapping
        edges are never an observable scope.  When no relevance view is wired,
        or no HA change resolves to an active subject, ``None`` preserves the
        old all-readers candidate set (an unlinked HA event still groups,
        persists and evidences, DEC-17/ADR-0038/ADR-0047).
        """
        mapping = self.mapping
        resolver = self.link_resolver
        if mapping is None or resolver is None or not entry.ha_events:
            return None
        # A mapping version with no declared edges carries no scope information
        # (fresh install / tests): keep the old all-readers candidate set.
        edges_fn = getattr(mapping, "edges", None)
        if callable(edges_fn):
            try:
                has_mapping_edges = bool(tuple(edges_fn()))
            except Exception:  # noqa: BLE001 - a view read must not break intake
                has_mapping_edges = False
            if not has_mapping_edges:
                return None
        subjects: list[tuple[str, str]] = []
        for event in entry.ha_events:
            try:
                links = resolver(event.entity_id, _aware(event.observed_at))
            except Exception:  # noqa: BLE001 - a link read must not break intake
                links = ()
            for link in links or ():
                if isinstance(link, Mapping):
                    kind = str(link.get("target_kind") or link.get("kind") or "device")
                    target = link.get("target_id") or link.get("id")
                else:
                    kind, target = str(link[0]), link[1] if len(link) > 1 else None
                if target:
                    subjects.append((kind, str(target)))
        if not subjects:
            # A mapping version with edges but an unlinked HA change has no
            # readable scope: it still forms/persists its group, but must not
            # claim or poison unrelated reader steps (Item 23).
            return set()
        readers: set[str] = set()
        for subject in dict.fromkeys(subjects):
            own = mapping.most_specific_reader(subject)
            if own is None:
                continue
            lifecycle = self._mapping_lifecycle(mapping, subject)
            if lifecycle in {"retired", "rejected"}:
                continue
            readers.add(str(own))
            if self.topology is not None:
                with contextlib.suppress(Exception):
                    readers.update(
                        str(a) for a in self.topology.ancestors(str(own), STRUCTURAL_LIFECYCLES)
                    )
        # A linked subject with no active mapping edge (absent or retired-only)
        # has no readable scope: an empty set, never an invented one.
        return readers

    def _entry_accepts_reader(self, entry: _Entry, reader: str, at: datetime) -> bool:
        """Whether ``reader`` is in ``entry``'s relevance scope (Item 23).

        ``_relevant_readers`` returns ``None`` when no scope view is wired or no
        mapping edges exist (legacy all-readers behaviour).  An empty set means
        the HA change is unlinked (or linked only to retired/rejected edges).
        """
        relevant = self._relevant_readers(entry, at)
        return relevant is None or reader in relevant

    def _churn_blocks_step_claim(self, entry: _Entry, reader: str, at: datetime) -> bool:
        """Whether ``entry`` must not claim a step of ``reader`` (item 193).

        An open group whose HA changes are all attribute-only / availability
        churn (no behavioural state change) and whose entities do not resolve
        to ``reader`` through the wired relevance scope is not a load event
        that could have caused the step (it can never confirm, dev.36).  It
        must leave the step claimable so the later behavioural group that
        really explains it can still receive it.  Without a relevance view
        (legacy all-readers tests) churn groups keep their existing behaviour.
        """
        if not entry.ha_events or self._has_behavioural_state_change(entry):
            return False
        if self.mapping is None or self.link_resolver is None:
            return False
        return not self._entry_accepts_reader(entry, reader, at)

    def _prefer_relevant(
        self, entries: Sequence[_Entry], reader: str, at: datetime
    ) -> list[_Entry]:
        """``entries`` narrowed to the reader-relevant ones when any exist.

        Item 97 (live dev.26): a linked toggle's mapped ct1 step landed in an
        unrelated unlinked HA group whose change happened to fall inside the
        P3 onset envelope (garage-unavailable fan-out; climate/HRV attribute
        events), leaving the toggle group with no ct1 delta and a null
        transition.  A relevant open group wins over an unrelated one; when no
        candidate is relevant (e.g. only unlinked HA groups exist, Item 83's
        two-non-coincident-groups proof) the old candidate set and its
        ambiguity rules stand unchanged.
        """
        if self.mapping is None or self.link_resolver is None:
            return list(entries)
        relevant = [
            entry for entry in entries if self._entry_accepts_reader(entry, reader, at)
        ]
        return relevant if relevant else list(entries)

    def _attach_candidates(self, entry: _Entry, at: datetime) -> None:
        """Attach every journal step whose cadence-aware window reaches ``at``.

        One clean candidate per reader is a normal delta.  Several candidates
        for one reader, or a step already consumed by another group, is
        **ambiguous**: every candidate stays visible as a sub-event, the reader
        contributes one ``None``/``missing`` delta, and no group attributes the
        watts (HB §18; never the nearest pick).  Only readers relevant to this
        group's HA changes are considered when a relevance view is wired.
        """
        matcher = self.step_matcher
        if matcher is None:
            return
        relevant = self._relevant_readers(entry, at)
        found = matcher.candidates_by_reader(at, relevant)
        if not found:
            return
        group_id = entry.group.group_id
        for reader, candidates in found.items():
            pending = [c for c in candidates if not self._entry_has_journal_step(entry, c.entry)]
            if not pending:
                continue
            co = timedelta(seconds=self.config.step_coincidence_s)
            # A step already owned by a resolved group (its HA change
            # coincides with the step) or by a reader-only group belongs
            # there; a sequential change must not contend for it.
            pending = [c for c in pending if not self._claimed_by_coincident_group(c, at)]
            if not pending:
                continue
            near = [
                c
                for c in pending
                if _step_brackets(c.entry.aligned_onset(), at, co)
            ]
            if near:
                pending = near
            owned_elsewhere: dict[str, _Entry | None] = {}
            conflicts: list[_Entry] = []
            contended = False
            for candidate in pending:
                eid = candidate.entry.evidence_id
                if eid is None:
                    continue
                other_id = matcher.conflicting_owner(eid, group_id)
                if other_id is None or other_id == group_id:
                    continue
                contended = True
                other = self._entries.get(other_id)
                owned_elsewhere[eid] = other
                if other is not None and other is not entry and self._joinable(other):
                    conflicts.append(other)
            attachable = [
                c
                for c in pending
                if c.entry.evidence_id not in owned_elsewhere
            ]
            evidence_ids = [
                c.entry.evidence_id for c in attachable if c.entry.evidence_id
            ]
            # Ambiguity is group-scoped (Item 23): only a mark for *this* group
            # (or a wildcard mark) poisons it.
            poisoned = any(
                matcher.is_ambiguous(c.entry.evidence_id or "", group_id)
                for c in attachable
            )
            if contended or poisoned or len(attachable) > 1:
                # Keep only candidates this group may hold visible as
                # sub-events; a step owned by another live group is never
                # copied into this group (disjoint evidence, item 231).
                for candidate in attachable:
                    if not self._entry_has_journal_step(entry, candidate.entry):
                        self._append_sub(entry, sub_event_for(candidate.entry))
                self._mark_reader_ambiguous(entry, reader, evidence_ids)
                for other in conflicts:
                    if other is entry or not self._joinable(other):
                        continue  # a closed group's revision is immutable
                    # Genuine contention for the same step with its evidence
                    # actually present: both groups become ambiguous (never
                    # first-come).  Relevance already kept unrelated readers
                    # out of ``pending``, so this cannot wipe an unrelated
                    # group's delta (Item 23).
                    other_ids = [
                        eid for eid, owner in owned_elsewhere.items() if owner is other
                    ]
                    if not other_ids:
                        continue
                    self._mark_reader_ambiguous(other, reader, other_ids)
                continue
            self._attach_journal_step(entry, attachable[0].entry)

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
        if target is None:
            # Beyond the fixed tolerance: a reader step that was delivered
            # first opened a reader-only group, and this change is inside that
            # reader's cadence-aware window.  Distinct readers' separate steps
            # are not contention for one step (Item 23): only when the
            # candidates share a reader (or the same evidence) is the
            # assignment ambiguous; otherwise prefer the relevant, closest one.
            candidates = self._reader_only_targets(_aware(event.observed_at))
            if len(candidates) > 1:
                journal_ids: dict[str, set[str]] = {}
                for entry in candidates:
                    for s in entry.steps:
                        if s.journal_evidence_id:
                            journal_ids.setdefault(s.journal_evidence_id, set()).add(
                                entry.group.group_id
                            )
                shared_evidence = any(len(owners) > 1 for owners in journal_ids.values())
                shared_reader = len(
                    {entry.steps[0].reader_id for entry in candidates if entry.steps}
                ) < len(candidates)
                if shared_evidence or shared_reader:
                    for entry in candidates:
                        self._mark_reader_ambiguous(
                            entry,
                            entry.steps[0].reader_id if entry.steps else "",
                            [s.journal_evidence_id or s.evidence_id for s in entry.steps],
                        )
                target = self._pick_reader_only_target(candidates, event, _aware(event.observed_at))
                reason = CADENCE_LAG_REASON
            elif candidates:
                target = candidates[0]
                reason = CADENCE_LAG_REASON
        if target is not None:
            self._append_ha(target, event)
            self._append_sub(target, sub)
            if reason is not None and reason not in target.group.grouping_reasons:
                target.group = target.group.model_copy(
                    update={"grouping_reasons": sorted(set(target.group.grouping_reasons) | {reason})}
                )
            self._attach_candidates(target, _aware(event.observed_at))
            target.last_activity = now
            # Order matters: a due coalesced flush publishes its own new
            # revision (once, after the write), so refresh only when no flush
            # happened to avoid queueing the same group twice.
            before = target.group.revision
            self._note_growth(target, now)
            flushed = self._flush_entry(target, now)
            if flushed is None or flushed.revision == before:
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
        self._attach_candidates(entry, _aware(event.observed_at))
        entry.group = self._persist(entry.group)
        if self._has_watts(entry.group):
            entry.group = self._persist(
                entry.group.model_copy(update={"status": EventGroupStatus.MATCHING})
            )
            if self.on_ready is not None:
                self.on_ready(entry.group)
        elif self.on_ha_group is not None:
            # An HA-only group has no numeric solve to wait for, but HB §18
            # requires an explicit outcome; deliver it once at formation (and
            # once at close) rather than once per joining member.
            self.on_ha_group(entry.group)
        return entry.group

    def adopt_preformed(
        self,
        *,
        ha_events: Sequence[HAEvent],
        steps: Sequence[tuple[MeasurementEvent, str | None]],
        now: datetime,
    ) -> EventGroup:
        """Adopt a group formed outside intake under the current versions.

        Used when a runtime auto-placement promotion closes an in-flight group
        (Z7 rebind): the closed revision stays immutable, and the same HA
        changes are re-grouped with the promoting step under the new triple so
        the clean single-toggle inference path sees them together.
        """
        now = _aware(now)
        adopted_steps: list[tuple[MeasurementEvent, str | None]] = []
        ha_ids = {event.event_id for event in ha_events}
        for step_event, evidence_id in steps:
            eid = evidence_id or f"evd-{step_event.event_id}"
            if self.step_matcher is not None:
                owner_id = self.step_matcher.conflicting_owner(eid, "")
                owner = self._entries.get(owner_id) if owner_id is not None else None
                if owner is not None:
                    same_event = any(
                        event.event_id in ha_ids for event in owner.ha_events
                    )
                    if same_event:
                        # Auto-placement promotion supersedes this pre-promotion
                        # group: release its claims and drop it so the fresh
                        # adopted group is the sole owner (item 231).
                        for known in owner.steps:
                            self.step_matcher.release_evidence(
                                known.journal_evidence_id or known.evidence_id,
                                owner.group.group_id,
                            )
                        self.step_matcher.release(owner.group.group_id)
                        self._entries.pop(owner.group.group_id, None)
                        self._latest_revision.pop(owner.group.group_id, None)
                        self._dirty.pop(owner.group.group_id, None)
                        self._persist_backoff.pop(owner.group.group_id, None)
                    else:
                        # Owned by another live group: never copy or steal it.
                        continue
            adopted_steps.append((step_event, evidence_id))
        steps = adopted_steps
        wrapped_steps = [
            _Step(step_event, evidence_id or f"evd-{step_event.event_id}")
            for step_event, evidence_id in steps
        ]
        formed = form_groups(
            ha_events=ha_events,
            reader_steps=wrapped_steps,
            topology=self.topology,
            config=self.config,
            versions=self.versions,
        )
        if not formed:
            raise ValueError("adopt_preformed needs at least one HA change or reader step")
        if len(formed) == 1:
            group = formed[0]
        else:
            subs = sorted(
                (sub for item in formed for sub in item.sub_events),
                key=lambda sub: (sub.observed_at, sub.sub_event_id),
            )
            deltas = sorted(
                (delta for item in formed for delta in item.reader_deltas),
                key=lambda delta: (
                    delta.reader_id,
                    delta.evidence_ref.id if delta.evidence_ref else "",
                ),
            )
            reasons = sorted({reason for item in formed for reason in item.grouping_reasons})
            group = EventGroup(
                group_id=make_group_id(sub.sub_event_id for sub in subs),
                revision=1,
                status=EventGroupStatus.DETECTED,
                opened_at=min(sub.observed_at for sub in subs),
                sub_events=subs,
                reader_deltas=deltas,
                grouping_reasons=reasons,
                versions=self.versions,
            )
        entry = self._merge(group, now=now)
        entry.terminal = False
        entry.last_activity = now
        known_ha = {event.event_id for event in entry.ha_events}
        for event in ha_events:
            if event.event_id not in known_ha:
                self._append_ha(entry, event)
                known_ha.add(event.event_id)
        for step_event, evidence_id in steps:
            eid = evidence_id or f"evd-{step_event.event_id}"
            if any(
                known.event is step_event or known.evidence_id == eid
                for known in entry.steps
            ):
                continue
            journal = self._journal_entry_for(step_event, evidence_id)
            wrapped = _Step(
                step_event,
                eid,
                journal_evidence_id=None if journal is None else journal.evidence_id,
            )
            self._append_step(entry, wrapped)
            if journal is not None:
                self._claim_journal(entry, journal, evidence_id)
        self._update_deltas(entry)
        entry.group = self._persist(entry.group)
        if self._has_watts(entry.group):
            entry.group = self._persist(
                entry.group.model_copy(update={"status": EventGroupStatus.MATCHING})
            )
            if self.on_ready is not None:
                self.on_ready(entry.group)
        return entry.group

    def _journal_entry_for(
        self, step: MeasurementEvent, evidence_id: str | None
    ) -> StepEntry | None:
        """The journal entry behind a delivered P3 step, when one was recorded."""
        if self.step_matcher is None:
            return None
        return self.step_matcher.journal.find_entry(event=step, evidence_id=evidence_id)

    def _entry_with_journal_step(self, journal: StepEntry) -> _Entry | None:
        """The live group that already holds ``journal`` (idempotent re-offer)."""
        for entry in self._entries.values():
            if self._entry_has_journal_step(entry, journal):
                return entry
        return None

    def _open_step_targets(
        self, step_lo: datetime, step_hi: datetime, reader: str
    ) -> list[_Entry]:
        """Open groups whose HA change is inside ``reader``'s window for this step."""
        matcher = self.step_matcher
        if matcher is None:
            return []
        targets: list[_Entry] = []
        for entry in self._entries.values():
            if not self._joinable(entry) or not self._within_span(entry, step_lo):
                continue
            if not entry.ha_times:
                continue
            if self._churn_blocks_step_claim(entry, reader, step_lo):
                continue
            for at in entry.ha_times:
                if matcher.window_for(reader, at).contains(step_lo, step_hi):
                    targets.append(entry)
                    break
        if len(targets) > 1:
            # Several open groups' cadence windows reach this step, e.g. a
            # sequential HA change 60 s after the switch.  A group whose HA
            # change falls inside the step's own physical onset window is the
            # coincident one; when none does, every candidate stays ambiguous
            # (never the nearest pick, HB §18 / competing-HA test).
            co = timedelta(seconds=self.config.step_coincidence_s)
            near = [
                entry
                for entry in targets
                if self._entry_has_ha_in_window(entry, step_lo - co, step_hi + co)
            ]
            if near:
                # One or more groups have an HA change genuinely inside this
                # step's onset envelope ± co.  Keep every such group: the
                # caller marks them ambiguous (never the nearest pick, HB §18).
                targets = near
            narrow = (step_hi - step_lo).total_seconds() <= 2.0 * matcher.cadence_for(
                reader
            ).seconds
            if len(targets) > 1 and narrow and len(targets) > 2:
                # A narrow-envelope step (P3's physical onset interval) can
                # still span several sequential HA changes faster than the CT
                # cadence.  Assign it deterministically to the HA change
                # nearest the trigger (onset_hi) only for a run of three or
                # more rapid toggles; with exactly two candidates the step
                # brackets or falls between them and both stay ambiguous (HB
                # §18; never the nearest pick / dev.38).  Several candidate
                # steps of one reader for the same change also stay ambiguous
                # when the step attaches.
                def _distance(entry: _Entry) -> tuple[float, str]:
                    nearest = min(
                        (abs((at - step_hi).total_seconds()) for at in entry.ha_times),
                        default=float("inf"),
                    )
                    return nearest, entry.group.group_id

                targets = [min(targets, key=_distance)]
        return targets

    def _pick_reader_only_target(
        self, candidates: list[_Entry], event: HAEvent, at: datetime
    ) -> _Entry:
        """Choose among distinct readers' reader-only groups for one HA change.

        Preference: a candidate whose reader is relevant to the HA change (the
        same mapping/topology relevance used for steps), then the closest
        aligned step onset; deterministic tie-break by group id.  Never picks
        the nearest when two candidates are genuinely the same reader's step
        (the caller marks those ambiguous first).
        """
        relevant = self._relevant_readers_for_ha(event, at)
        matcher = self.step_matcher
        co = timedelta(seconds=self.config.step_coincidence_s)
        if relevant is None:
            return candidates[0]
        scored: list[tuple[int, float, str, _Entry]] = []
        for entry in candidates:
            reader = entry.steps[0].reader_id if entry.steps else ""
            distance = co.total_seconds()
            if matcher is not None and entry.steps:
                known = entry.steps[0]
                journal = matcher.journal.find_entry(
                    event=known.event,
                    evidence_id=known.journal_evidence_id or known.evidence_id,
                )
                onset = (
                    journal.aligned_onset()[0]
                    if journal is not None
                    else _aware(known.event.onset_lo)
                )
                distance = abs((onset - at).total_seconds())
            scored.append(
                (0 if reader in relevant else 1, distance, entry.group.group_id, entry)
            )
        scored.sort(key=lambda item: (item[0], item[1], item[2]))
        return scored[0][3]

    def _relevant_readers_for_ha(self, event: HAEvent, at: datetime) -> set[str] | None:
        """Relevance of one HA event, without requiring a live group entry."""
        mapping = self.mapping
        resolver = self.link_resolver
        if mapping is None or resolver is None:
            return None
        edges_fn = getattr(mapping, "edges", None)
        if callable(edges_fn):
            try:
                if not tuple(edges_fn()):
                    return None
            except Exception:  # noqa: BLE001
                return None
        try:
            links = resolver(event.entity_id, _aware(event.observed_at))
        except Exception:  # noqa: BLE001
            return set()
        subjects: list[tuple[str, str]] = []
        for link in links or ():
            if isinstance(link, Mapping):
                kind = str(link.get("target_kind") or link.get("kind") or "device")
                target = link.get("target_id") or link.get("id")
            else:
                kind, target = str(link[0]), link[1] if len(link) > 1 else None
            if target:
                subjects.append((kind, str(target)))
        if not subjects:
            return set()
        readers: set[str] = set()
        for subject in dict.fromkeys(subjects):
            own = mapping.most_specific_reader(subject)
            if own is None or self._mapping_lifecycle(mapping, subject) in {
                "retired",
                "rejected",
            }:
                continue
            readers.add(str(own))
            if self.topology is not None:
                with contextlib.suppress(Exception):
                    readers.update(
                        str(a)
                        for a in self.topology.ancestors(str(own), STRUCTURAL_LIFECYCLES)
                    )
        return readers

    def _reader_only_targets(self, at: datetime) -> list[_Entry]:
        """Open reader-only groups whose step is inside the window around ``at``.

        A reader step delivered before its HA change forms a reader-only group;
        the HA change that explains it must join *that* group instead of
        starting a second group for one physical event.  A group that already
        holds an HA change is not a candidate: whether two HA changes belong
        together is decided by context/tolerance, and a step seen by two
        unrelated changes is ambiguous (never first-come).
        """
        matcher = self.step_matcher
        if matcher is None:
            return []
        targets: list[_Entry] = []
        near_targets: list[_Entry] = []
        co = timedelta(seconds=self.config.step_coincidence_s)
        for entry in self._entries.values():
            if not self._joinable(entry) or not self._within_span(entry, at):
                continue
            if entry.ha_times or not entry.steps:
                continue
            for known in entry.steps:
                journal = matcher.journal.find_entry(
                    event=known.event,
                    evidence_id=known.journal_evidence_id or known.evidence_id,
                )
                if journal is None:
                    continue
                lo, hi = journal.aligned_onset()
                if _step_brackets((lo, hi), at, co):
                    near_targets.append(entry)
                    break
                if matcher.window_for(journal.reader_id, at).contains(lo, hi):
                    targets.append(entry)
                    break
        if near_targets:
            return near_targets
        # A single cadence-window match joins (the step was delivered first);
        # several unrelated reader-only groups in one broad window are not a
        # unique match, so the new HA change forms its own group and the true
        # coincident step joins it by proximity later.
        return targets if len(targets) == 1 else []

    def _closed_cadence_targets(
        self, step: MeasurementEvent, journal: StepEntry | None
    ) -> list[_Entry]:
        """Closed groups whose HA change is inside ``step``'s cadence window."""
        matcher = self.step_matcher
        if matcher is None:
            return []
        lo, hi = journal.aligned_onset() if journal is not None else (
            _aware(step.onset_lo),
            _aware(step.onset_hi),
        )
        reader = journal.reader_id if journal is not None else step.reader_id
        targets: list[_Entry] = []
        for entry in self._entries.values():
            if entry.terminal or entry.group.status not in (
                EventGroupStatus.CONFIRMED,
                EventGroupStatus.UNRESOLVED,
            ):
                continue
            if not self._within_span(entry, step.onset_lo) or not entry.ha_times:
                continue
            if self._churn_blocks_step_claim(entry, reader, step.onset_lo):
                continue
            for at in entry.ha_times:
                if matcher.window_for(reader, at).contains(lo, hi):
                    targets.append(entry)
                    break
        if targets:
            targets = self._prefer_relevant(targets, reader, lo)
        return targets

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
        journal = self._journal_entry_for(step, evidence_id)
        wrapped = _Step(
            step,
            evidence_id or f"evd-{step.event_id}",
            journal_evidence_id=None if journal is None else journal.evidence_id,
        )
        if journal is not None:
            already = self._entry_with_journal_step(journal)
            if already is not None:
                # The same journal step offered again: the assignment stands.
                return already.group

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
        match_lo, match_hi = (journal.aligned_onset() if journal is not None else (step_lo, step_hi))
        if self.step_matcher is not None:
            # A P3 onset envelope brackets the physical switch.  When exactly
            # one open group holds an HA change inside that envelope, that
            # change is the coincidence this step was produced by -- it must
            # win over an older group that only relates through the broad
            # cadence window or a topology co-movement reader step tens of
            # seconds earlier (live 2026-12-26: an OFF->ON light toggle at
            # 20:12:48.281 inside the +91.859 W envelope
            # 20:12:34.914..20:12:50.857 was swallowed by the open HRV group
            # opened at 20:12:00, because the HRV group held a related
            # refoss_main_panel_l1 reader step within context_max_spread_s).
            # With two or more bracketing groups the step is genuinely
            # contestable: leave it to the existing sequential/rapid-toggle
            # resolution below (HB §18; never the nearest pick).
            co = timedelta(seconds=self.config.step_coincidence_s)
            coincident: list[_Entry] = []
            for entry in self._entries.values():
                reopenable = (
                    entry.group.status == EventGroupStatus.UNRESOLVED
                    and not entry.steps
                    and not entry.terminal
                )
                if not (self._joinable(entry) or reopenable):
                    continue
                if not self._within_span(entry, match_lo):
                    continue
                if self._entry_has_ha_in_window(entry, match_lo - co, match_hi + co):
                    coincident.append(entry)
            if self.mapping is not None and self.link_resolver is not None:
                # Item 97: an unrelated unlinked group whose HA change merely
                # falls inside the envelope must not capture a reader step that
                # belongs to a linked group's change.  A linked group is kept
                # only when the reader is in its relevance scope; when no
                # bracketing group is relevant, a relevant open group whose
                # cadence-aware window contains the step is the coincidence
                # (the P3 envelope can start after the physical switch).
                coincident = [
                    entry
                    for entry in coincident
                    if self._entry_accepts_reader(entry, step.reader_id, match_lo)
                ]
                if not coincident:
                    for entry in self._entries.values():
                        reopenable = (
                            entry.group.status == EventGroupStatus.UNRESOLVED
                            and not entry.steps
                            and not entry.terminal
                        )
                        if not (self._joinable(entry) or reopenable):
                            continue
                        if not self._within_span(entry, match_lo):
                            continue
                        if not self._entry_accepts_reader(entry, step.reader_id, match_lo):
                            continue
                        if any(
                            self.step_matcher.window_for(step.reader_id, at).contains(
                                match_lo, match_hi
                            )
                            for at in entry.ha_times
                        ):
                            coincident.append(entry)
            if len(coincident) > 1:
                coincident = self._prefer_relevant(coincident, step.reader_id, match_lo)
            if len(coincident) == 1:
                target = coincident[0]
                ha_reason = "temporal_overlap"
        if target is None:
            # Physical overlap / topology co-movement.  When a relevance view
            # is wired, a group whose HA changes resolve to this reader wins
            # over an unrelated group that merely overlaps (Item 97); the
            # first matching entry in insertion order is kept otherwise.
            overlap_targets: list[_Entry] = []
            for entry in self._entries.values():
                if not self._joinable(entry) or not self._within_span(entry, step.onset_lo):
                    continue
                if self._churn_blocks_step_claim(entry, step.reader_id, step_lo):
                    continue
                matched = self._entry_overlaps_step(entry, step_lo, step_hi, overlap_pad)
                if not matched and self.topology is not None and entry.step_los:
                    start = bisect_left(entry.step_los, step_lo - related_window)
                    stop = bisect_right(entry.step_los, step_lo + related_window)
                    for pos in range(start, stop):
                        other = entry.steps[entry.step_indices[pos]]
                        if _related(step.reader_id, other.reader_id, self.topology):
                            matched = True
                            break
                if matched:
                    overlap_targets.append(entry)
            if overlap_targets:
                overlap_targets = self._prefer_relevant(
                    overlap_targets, step.reader_id, step_lo
                )
                target = overlap_targets[0]
        if target is None:
            # An HA-only group closed UNRESOLVED (no watts yet) is re-opened
            # by the reader step that confirms it: P3 confirms a step only
            # after ``confirm_s`` plus a few samples, which can exceed the
            # HA group's ``quiet_s`` (design §4 late data).
            reopen_targets: list[_Entry] = []
            for entry in self._entries.values():
                reopenable = (
                    entry.group.status == EventGroupStatus.UNRESOLVED
                    and not entry.steps
                    and not entry.terminal
                )
                if not (self._joinable(entry) or reopenable) or not self._within_span(entry, step.onset_lo):
                    continue
                if self._churn_blocks_step_claim(entry, step.reader_id, step_lo):
                    continue
                if self.step_matcher is not None:
                    co = timedelta(seconds=self.config.step_coincidence_s)
                    ha_match = self._entry_has_ha_in_window(
                        entry, match_lo - co, match_hi + co
                    )
                else:
                    ha_match = self._entry_has_ha_in_window(
                        entry, step_lo - overlap_pad, step_hi + overlap_pad
                    )
                if ha_match:
                    reopen_targets.append(entry)
            if reopen_targets:
                reopen_targets = self._prefer_relevant(
                    reopen_targets, step.reader_id, step_lo
                )
                target = reopen_targets[0]
                ha_reason = "temporal_overlap"
        if target is None:
            # Beyond the fixed tolerance: the reader's *own* cadence-aware
            # window decides whether its step explains an open group's change.
            cadence_targets = self._open_step_targets(match_lo, match_hi, step.reader_id)
            if len(cadence_targets) > 1:
                cadence_targets = self._prefer_relevant(
                    cadence_targets, step.reader_id, match_lo
                )
            if len(cadence_targets) > 1:
                # Two open groups both inside the window: the step is ambiguous
                # and can be owned by at most one of them (disjoint evidence,
                # item 231).  It stays visible only in the owning group.
                primed = bool(journal is not None and "primed" in journal.quality_flag_values)
                owner = cadence_targets[0]
                handover = None
                if primed:
                    holder = next(
                        (
                            e
                            for e in cadence_targets
                            if any(
                                s.reader_id == step.reader_id and self._step_primed(s)
                                for s in e.steps
                            )
                        ),
                        None,
                    )
                    if holder is not None:
                        handover = next(
                            (
                                e
                                for e in cadence_targets
                                if e is not holder
                                and not any(s.reader_id == step.reader_id for s in e.steps)
                            ),
                            None,
                        )
                if handover is not None:
                    entry = handover
                    self._append_sub(entry, build_reader_sub_event(step, wrapped.evidence_id))
                    entry.ambiguous_readers.discard(step.reader_id)
                    entry.ambiguous_deltas.pop(step.reader_id, None)
                    self._append_step(entry, wrapped)
                    if journal is not None:
                        self._claim_journal(entry, journal, wrapped.evidence_id)
                    self._update_deltas(entry)
                    if not entry.ambiguous_readers:
                        reasons = set(entry.group.grouping_reasons)
                        reasons.discard(AMBIGUOUS_REASON)
                        entry.group = entry.group.model_copy(
                            update={"grouping_reasons": sorted(reasons)}
                        )
                    return entry.group
                for entry in cadence_targets:
                    ids = [
                        s.journal_evidence_id or s.evidence_id
                        for s in entry.steps
                        if s.reader_id == step.reader_id
                    ]
                    if entry is owner:
                        self._append_sub(
                            entry, build_reader_sub_event(step, wrapped.evidence_id)
                        )
                        self._append_step(entry, wrapped)
                        if journal is not None:
                            self._claim_journal(entry, journal, wrapped.evidence_id)
                        if wrapped.evidence_id not in ids:
                            ids.append(wrapped.evidence_id)
                    self._mark_reader_ambiguous(entry, step.reader_id, ids)
                return owner.group
            if cadence_targets:
                target = cadence_targets[0]
                ha_reason = CADENCE_LAG_REASON
        if target is None:
            # A closed group is never grown in place: a late step is a new
            # immutable revision (AT-18).
            closed_targets = self._closed_cadence_targets(step, journal)
            if len(closed_targets) == 1:
                revised = self._revise(
                    closed_targets[0], step, now=now, evidence_id=wrapped.evidence_id
                )
                if journal is not None:
                    self._claim_journal(closed_targets[0], journal, wrapped.evidence_id)
                return revised
            if len(closed_targets) > 1:
                # One late step intersecting several closed groups cannot be
                # attributed to any of them; their stored revisions stay
                # immutable (never rewritten by later contention).
                return closed_targets[0].group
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
            if journal is not None:
                self._claim_journal(entry, journal, wrapped.evidence_id)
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
            if journal is not None:
                self._claim_journal(entry, journal, wrapped.evidence_id)
            # Two steps of one reader inside its own cadence-aware window are an
            # ambiguous assignment, whether they were both visible when the HA
            # change arrived or the second one lands later.  The reader keeps
            # one justified absence (None/missing) and both steps stay visible
            # as sub-events -- never two numeric deltas, never the nearest one.
            same_reader_steps = [
                s for s in entry.steps if s.reader_id == step.reader_id
            ]
            superseding = self._primed_supersession(same_reader_steps)
            if (
                self.step_matcher is not None
                and not superseding
                and self._reader_step_ambiguous(entry, step.reader_id)
            ):
                self._mark_reader_ambiguous(
                    entry,
                    step.reader_id,
                    [
                        s.journal_evidence_id or s.evidence_id
                        for s in entry.steps
                        if s.reader_id == step.reader_id
                    ],
                )
            elif superseding:
                entry.ambiguous_readers.discard(step.reader_id)
                entry.ambiguous_deltas.pop(step.reader_id, None)
                reasons = set(entry.group.grouping_reasons)
                reasons.discard(AMBIGUOUS_REASON)
                entry.group = entry.group.model_copy(
                    update={"grouping_reasons": sorted(reasons)}
                )
                self._update_deltas(entry)
            else:
                # A reader that was already marked ambiguous (two candidates
                # contended when the HA change arrived) stays a justified
                # absence; a later step must not silently add a numeric pick
                # back (HB §18).
                if step.reader_id not in entry.ambiguous_readers:
                    self._append_delta(entry, wrapped)

        # Transition DETECTED -> MATCHING when the group has numeric evidence.
        if entry.group.status == EventGroupStatus.DETECTED and self._has_watts(entry.group):
            entry.group = self._persist(
                entry.group.model_copy(update={"status": EventGroupStatus.MATCHING})
            )
            if self.on_ready is not None:
                self.on_ready(entry.group)
        elif target is not None:
            before = entry.group.revision
            self._note_growth(entry, now)
            flushed = self._flush_entry(entry, now)
            if flushed is None or flushed.revision == before:
                self._refresh_ready(entry)

        # A fully-explained group with all windows closed and quiet becomes
        # CONFIRMED (DEC-14/§12.3).  HA-only groups stay DETECTED.  A group
        # holding an HA sub-event but no genuine behavioural state change
        # (attribute/availability churn) never confirms: the delta is kept as
        # evidence but has no candidate (dev.36).
        if (
            entry.group.status in (EventGroupStatus.MATCHING, EventGroupStatus.PROVISIONAL)
            and self._has_watts(entry.group)
            and self._all_closed(entry, now)
            and (now - entry.last_activity) >= timedelta(seconds=self.config.quiet_s)
        ):
            if (
                self._confirms(entry)
                and not self._evidence_finalized(entry.group)
                and self._finalize_evidence is not None
            ):
                with contextlib.suppress(Exception):
                    self._finalize_evidence(entry.group, now)
            if self._confirms(entry) and self._evidence_finalized(entry.group):
                entry.group = self._persist(
                    entry.group.model_copy(
                        update={"status": EventGroupStatus.CONFIRMED, "closed_at": now}
                    )
                )
            elif self._confirms(entry):
                # Quiet and numeric, but the cited evidence is not finalized
                # yet: stay PROVISIONAL with a plain reason until it is
                # (dev.52 F2); a later tick promotes it once finalized.
                entry.group = self._persist(self._mark_evidence_not_finalized(entry))
            elif entry.ha_events or self._primed_only(entry):
                if self._all_steps_primed(entry):
                    # Primed-only group (reader-only or beside HA): close
                    # UNRESOLVED with its plain reason instead of confirming a
                    # restart seed (dev.51 F5, dev.54 F4).
                    entry.group = entry.group.model_copy(
                        update={
                            "grouping_reasons": sorted(
                                set(entry.group.grouping_reasons) | {PRIMED_ONLY_REASON}
                            )
                        }
                    )
                else:
                    self._mark_no_behavioural_change(entry)
                entry.group = self._persist(
                    entry.group.model_copy(
                        update={"status": EventGroupStatus.UNRESOLVED, "closed_at": now}
                    )
                )
                if self.on_ha_group is not None:
                    # Deliver the closed revision so its interpretation record
                    # carries the unresolved close instead of lagging at the
                    # earlier provisional/matching status.
                    self.on_ha_group(entry.group)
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
        journal = self._journal_entry_for(step, evidence_id)
        if entry is None and journal is not None:
            already = self._entry_with_journal_step(journal)
            if already is not None:
                return already.group
        if entry is None:
            # No explicit target: only a cadence-aware window may claim it.  A
            # step that intersects two closed groups is ambiguous, never the
            # nearest one (HB §18: no silent pick, absent is None).
            closed = self._closed_cadence_targets(step, journal)
            if not closed:
                return None
            if len(closed) > 1:
                # Ambiguous across several closed groups: never rewrite a closed
                # revision and never pick the nearest group.
                return None
            entry = closed[0]

        revised = self._revise(
            entry, step, now=now, evidence_id=evidence_id, journal=journal
        )
        if journal is not None:
            self._claim_journal(entry, journal, evidence_id)
        return revised

    def _revise(
        self,
        entry: _Entry,
        step: MeasurementEvent,
        *,
        now: datetime,
        evidence_id: str | None = None,
        journal: StepEntry | None = None,
    ) -> EventGroup:
        prior = entry.group
        if self.step_matcher is not None:
            owner = self.step_matcher.conflicting_owner(
                evidence_id or f"evd-{step.event_id}", prior.group_id
            )
            if owner is not None and owner != prior.group_id:
                # The step belongs to another live group: never copy its id into
                # this revision; the reader's contribution is a justified
                # absence instead (disjoint evidence, item 231).
                self._mark_reader_ambiguous(entry, step.reader_id, [])
                return entry.group
        wrapped = _Step(
            step,
            evidence_id or f"evd-{step.event_id}",
            journal_evidence_id=None if journal is None else journal.evidence_id,
        )
        is_new = prior.status == EventGroupStatus.DETECTED and not prior.closed_at
        new_sub = build_reader_sub_event(step, wrapped.evidence_id)
        self._append_step(entry, wrapped)
        if is_new:
            # A group still gathering its first sub-events has no interpretation
            # to revise; the late step simply joins it.
            entry.group = prior.model_copy(
                update={"sub_events": [*prior.sub_events, new_sub]}
            )
            self._note_sub_event(entry, new_sub)
        else:
            revised = prior.model_copy(
                update={
                    "revision": prior.revision + 1,
                    "status": EventGroupStatus.REVISED,
                    "sub_events": [*prior.sub_events, new_sub],
                    "closed_at": None,
                    "grouping_reasons": sorted(set(prior.grouping_reasons) | {"late_data"}),
                }
            )
            self._note_sub_event(entry, new_sub)
            entry.group = revised
        # A late step is subject to the same one-reader-one-assignment rule: a
        # second step of the same reader inside its window makes the reader
        # ambiguous (one justified None), never two numeric deltas.
        if self._reader_step_ambiguous(entry, step.reader_id):
            entry.ambiguous_readers.add(step.reader_id)
            entry.ambiguous_deltas[step.reader_id] = ReaderDelta(
                reader_id=step.reader_id,
                delta_w=None,
                sigma_w=None,
                completeness="missing",
                evidence_ref=None,
            )
            reasons = set(entry.group.grouping_reasons)
            reasons.add(AMBIGUOUS_REASON)
            entry.group = entry.group.model_copy(
                update={"grouping_reasons": sorted(reasons)}
            )
            ids = [
                s.journal_evidence_id or s.evidence_id
                for s in entry.steps
                if s.reader_id == step.reader_id
            ]
            if self.step_matcher is not None:
                self.step_matcher.mark_ambiguous(ids, entry.group.group_id)
            self._update_deltas(entry)
        else:
            self._update_deltas(entry)
        revised = entry.group = self._persist(entry.group)
        entry.last_activity = now
        if not is_new and self.on_revised is not None:
            self.on_revised(revised)
        return revised

    # -- version change ------------------------------------------------------ #
    def rebind(
        self,
        versions: VersionTriple,
        topology: TopologyView | None,
        *,
        now: datetime,
        mapping: Any | None = None,
        link_resolver: Any | None = None,
    ) -> list[EventGroup]:
        """Adopt a newly promoted triple; close every group formed under another.

        A group is interpreted under the triple it was formed with (its operator,
        mapping and model set).  Letting a sub-event that arrives after a
        topology/mapping/model promotion join such a group would re-infer the new
        physics under the superseded operator -- e.g. a relocated device's step
        credited to the circuit it left.  So on a promotion every still-open
        group stamped with a different triple is finalized under its *own*
        triple -- with the status :meth:`tick` gives a quiet group: a
        MATCHING/PROVISIONAL/REVISED group with reader evidence becomes
        CONFIRMED, any other becomes UNRESOLVED -- and becomes terminal; steps
        from now on
        form new groups under ``versions``.  Closing is a lifecycle transition
        of the same revision, so nothing immutable is rewritten.  Returns the
        groups closed.
        """
        now = _aware(now)
        self.versions = versions
        self.topology = topology
        if mapping is not None:
            self.mapping = mapping
        if link_resolver is not None:
            self.link_resolver = link_resolver
        closed: list[EventGroup] = []
        for entry in self._entries.values():
            if not self._joinable(entry) or entry.group.versions == versions:
                continue
            # Write any coalesced growth first: the close is a lifecycle move of
            # the stored revision, so the content it finalizes must be on disk.
            self._flush_entry(entry, now, force=True)
            status = (
                EventGroupStatus.CONFIRMED
                if self._has_watts(entry.group)
                and entry.group.status
                in (
                    EventGroupStatus.MATCHING,
                    EventGroupStatus.PROVISIONAL,
                    EventGroupStatus.REVISED,
                )
                and self._confirms(entry)
                and self._evidence_finalized(entry.group)
                else EventGroupStatus.UNRESOLVED
            )
            if (
                status == EventGroupStatus.UNRESOLVED
                and self._has_watts(entry.group)
                and self._all_steps_primed(entry)
            ):
                entry.group = entry.group.model_copy(
                    update={
                        "grouping_reasons": sorted(
                            set(entry.group.grouping_reasons) | {PRIMED_ONLY_REASON}
                        )
                    }
                )
            elif (
                status == EventGroupStatus.UNRESOLVED
                and self._has_watts(entry.group)
                and entry.ha_events
                and not self._has_behavioural_state_change(entry)
            ):
                self._mark_no_behavioural_change(entry)
            elif (
                status == EventGroupStatus.UNRESOLVED
                and self._has_watts(entry.group)
                and not self._evidence_finalized(entry.group)
            ):
                self._mark_evidence_not_finalized(entry)
            entry.group = self._persist(
                entry.group.model_copy(update={"status": status, "closed_at": now})
            )
            entry.terminal = True
            closed.append(entry.group)
            if status == EventGroupStatus.UNRESOLVED and self.on_ha_group is not None:
                # Deliver every UNRESOLVED close (HA-only or has-watts churn
                # group) so its newest interpretation record matches the closed
                # revision rather than lagging at provisional/matching.
                self.on_ha_group(entry.group)
        return closed

    # -- clock-driven lifecycle -------------------------------------------- #
    def tick(self, now: datetime) -> list[EventGroup]:
        """Advance the injected clock: flush grown groups, close quiet ones."""
        now = _aware(now)
        self._flush_dirty(now)
        changed: list[EventGroup] = []
        for entry in list(self._entries.values()):
            group = entry.group
            quiet_enough = (now - entry.last_activity) >= timedelta(seconds=self.config.quiet_s)
            has_watts = self._has_watts(group)
            confirms = self._confirms(entry)
            finalized = self._evidence_finalized(group)
            if (
                group.status in (EventGroupStatus.MATCHING, EventGroupStatus.PROVISIONAL)
                and has_watts
                and confirms
                and not finalized
                and self._all_closed(entry, now)
                and quiet_enough
                and self._finalize_evidence is not None
            ):
                # An optional hook never breaks tick; a failure simply leaves
                # the group unfinalized (not confirmed).
                with contextlib.suppress(Exception):
                    self._finalize_evidence(group, now)
                finalized = self._evidence_finalized(group)
            if (
                group.status in (EventGroupStatus.MATCHING, EventGroupStatus.PROVISIONAL)
                and has_watts
                and confirms
                and finalized
                and self._all_closed(entry, now)
                and quiet_enough
            ):
                # Reader evidence with every window closed and a quiet period:
                # CONFIRMED (design §4).  P4's first post-sample moves a reader
                # group to PROVISIONAL; that is the normal path to CONFIRMED,
                # never to UNRESOLVED (which would starve T5 and L4 of every
                # reader-step group).  A churn-only group (HA sub-events but no
                # behavioural state change) never confirms (dev.36).
                entry.group = self._persist(
                    group.model_copy(update={"status": EventGroupStatus.CONFIRMED, "closed_at": now})
                )
                changed.append(entry.group)
            elif (
                group.status
                in (
                    EventGroupStatus.DETECTED,
                    EventGroupStatus.PROVISIONAL,
                    EventGroupStatus.MATCHING,
                )
                and not has_watts
                and quiet_enough
            ):
                # No reader evidence ever arrived: there are no watts to
                # publish, so the group is UNRESOLVED.
                entry.group = self._persist(
                    group.model_copy(update={"status": EventGroupStatus.UNRESOLVED, "closed_at": now})
                )
                changed.append(entry.group)
                if self.on_ha_group is not None:
                    # The honest HA-only outcome (a null/group, never silence)
                    # must be (re)delivered when the group closes so its record
                    # carries the closed status.
                    self.on_ha_group(entry.group)
            elif (
                group.status in (EventGroupStatus.MATCHING, EventGroupStatus.PROVISIONAL)
                and has_watts
                and confirms
                and not finalized
                and self._all_closed(entry, now)
                and quiet_enough
            ):
                # Quiet numeric group whose cited evidence is not finalized
                # yet: keep it PROVISIONAL with the plain reason; the next
                # tick after the evidence finalizes promotes it (dev.52 F2).
                entry.group = self._persist(self._mark_evidence_not_finalized(entry))
            elif (
                group.status
                in (
                    EventGroupStatus.DETECTED,
                    EventGroupStatus.PROVISIONAL,
                    EventGroupStatus.MATCHING,
                )
                and has_watts
                and not confirms
                and quiet_enough
            ):
                # Numeric delta arrived but the only HA sub-events are
                # attribute-only / availability-only churn: no behavioural load
                # state change, so the delta has no candidate.  Keep the delta
                # visible as evidence and close UNRESOLVED with the plain
                # reason (dev.36).  A group whose steps are all primed closes
                # UNRESOLVED for its own plain reason (dev.51, dev.54 F4).
                if self._all_steps_primed(entry):
                    entry.group = entry.group.model_copy(
                        update={
                            "grouping_reasons": sorted(
                                set(entry.group.grouping_reasons) | {PRIMED_ONLY_REASON}
                            )
                        }
                    )
                else:
                    self._mark_no_behavioural_change(entry)
                entry.group = self._persist(
                    entry.group.model_copy(
                        update={"status": EventGroupStatus.UNRESOLVED, "closed_at": now}
                    )
                )
                changed.append(entry.group)
                if self.on_ha_group is not None:
                    self.on_ha_group(entry.group)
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
            # A pending coalesced write must land before its working set goes.
            entry = self._entries.get(group_id)
            if entry is not None and group_id in self._dirty:
                self._flush_entry(entry, now, force=True)
            del self._entries[group_id]
            self._latest_revision.pop(group_id, None)
            self._dirty.pop(group_id, None)
            self._persist_backoff.pop(group_id, None)
            if self.step_matcher is not None:
                self.step_matcher.release(group_id)
        if stale:
            gone = set(stale)
            for key in [k for k in self._persisted if k[0] in gone]:
                self._persisted.discard(key)
                self._content.pop(key, None)
                self._lifecycle.pop(key, None)

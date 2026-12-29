"""Cadence-aware step matching: journal lookups, claims and ambiguity (P5).

The grouping engine forms a group from sub-events whose onsets overlap within
``GroupConfig.tolerance_s``.  That fixed overlap cannot express what actually
happens between an HA change and the reader step it caused: the reader reports
every ~10-15 s, P3 confirms the step only after ``confirm_s`` plus confirm
samples, the monitor's clock may be skewed, and a declared device may respond
``response_delay_s`` after the control change.  A slow reader's confirmed step
therefore lands *outside* the tolerance and the engine silently started a second
group for one physical event.

:class:`StepMatcher` is the bridge.  It answers, for one reader and one instant,
"which journal steps intersect the cadence-aware window?" and keeps the
**claims** -- which group consumed which step.  It makes no inference decision:
a matched step is handed to the group as an ordinary
:class:`~wattmosaic_engine.contracts.ReaderDelta`, so I1–I3 consume it exactly as
they consume a step P3 delivered directly.

Two rules are structural, not heuristics:

* a step is consumed by **at most one** group.  A second group asking for an
  already-claimed step makes the assignment ambiguous for *both* -- never
  first-come, never "the nearest one wins";
* when several steps of one reader intersect the window, the assignment is
  ambiguous too: the group records every candidate sub-event and one
  ``delta_w=None``/``completeness="missing"`` delta.  Absent stays ``None``,
  never ``0`` (HB §18), and no ranking is ever published as a confidence.

Nothing here promotes a topology edge: matching is a temporal association, and
containment is I3's and the ledger's judgment.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from datetime import datetime

from ..contracts import EvidenceRef, SubEvent, SubEventKind
from ..synchronization.aligner import CADENCE_SOURCE_DEFAULT, ResolvedCadence
from .step_journal import (
    LagWindow,
    LagWindowConfig,
    StepCandidate,
    StepEntry,
    StepJournal,
    cadence_aware_window,
)

__all__ = [
    "AMBIGUOUS_REASON",
    "CADENCE_LAG_REASON",
    "CadenceResolver",
    "StepMatcher",
    "sub_event_for",
]

#: Grouping reason recorded when a step was matched across the cadence-aware
#: window (as opposed to plain interval overlap).
CADENCE_LAG_REASON = "cadence_lag"
#: Grouping reason recorded when an assignment could not be made unambiguously.
AMBIGUOUS_REASON = "ambiguous_step"

CadenceResolver = Callable[[str], ResolvedCadence | None]


def sub_event_for(entry: StepEntry, evidence_id: str | None = None) -> SubEvent:
    """The P5 sub-event of one journal entry (its own onset bounds)."""
    eid = evidence_id or entry.evidence_id or ""
    uncertainty = max(0.0, (entry.onset_hi - entry.onset_lo).total_seconds())
    return SubEvent(
        sub_event_id=f"sub-evd-{eid}",
        kind=SubEventKind.READER_STEP,
        ref=EvidenceRef(kind="event_evidence", id=eid),
        observed_at=entry.onset_lo,
        timestamp_uncertainty_s=uncertainty,
    )


class StepMatcher:
    """Cadence-aware window lookups over one :class:`StepJournal`, plus claims.

    Parameters
    ----------
    journal:
        The bounded P3 step journal (shared with the runtime's T5 step lookup).
    cadence:
        ``reader -> ResolvedCadence | None``, normally
        :meth:`ReaderStateStore.cadence`.  ``None``/``None``-returning means "no
        cadence observed yet", which falls back to ``default_cadence_s`` and is
        labelled ``configured_default`` -- never presented as a measurement.
    config:
        The window tunables (floor, cadence factor, skew budget, max).
    confirm_s, confirm_samples:
        P3's confirmation terms (``DetectorConfig.confirm_s`` /
        ``DetectorConfig.confirm_samples``): the reader needs that long, and
        that many samples, before the step is even emitted.
    response_delay_s:
        A declared device response delay: the load reacts this long *after* the
        control change, so only the post-event side grows.
    """

    def __init__(
        self,
        journal: StepJournal,
        *,
        cadence: CadenceResolver | None = None,
        config: LagWindowConfig | None = None,
        confirm_s: float = 20.0,
        confirm_samples: int = 2,
        response_delay_s: float = 0.0,
        default_cadence_s: float | None = None,
    ) -> None:
        self.journal = journal
        self._cadence = cadence
        base = config or LagWindowConfig()
        if default_cadence_s is not None:
            base = LagWindowConfig(
                floor_s=base.floor_s,
                cadence_factor=base.cadence_factor,
                skew_budget_s=base.skew_budget_s,
                max_half_window_s=base.max_half_window_s,
                default_cadence_s=float(default_cadence_s),
                response_delay_s=base.response_delay_s,
            )
        self.config = base
        self.confirm_s = float(confirm_s)
        self.confirm_samples = int(confirm_samples)
        self.response_delay_s = float(response_delay_s)
        self._claims: dict[str, str] = {}
        self._aliases: dict[str, str] = {}
        self._journal_keys: set[str] = set()
        #: evidence id -> group ids that marked it ambiguous.  Ambiguity is
        #: scoped to the groups that actually contended for the step, so a
        #: group that is evicted releases its own ambiguity instead of
        #: poisoning unrelated future groups forever.
        self._ambiguous: dict[str, set[str]] = {}

    # -- window ------------------------------------------------------------ #
    def cadence_for(self, reader: str) -> ResolvedCadence:
        """``reader``'s observed cadence, or the labelled configured default."""
        resolved = None if self._cadence is None else self._cadence(reader)
        if resolved is None:
            return ResolvedCadence(
                seconds=self.config.default_cadence_s,
                source=CADENCE_SOURCE_DEFAULT,
                intervals=0,
            )
        return resolved

    def window_for(self, reader: str, at: datetime) -> LagWindow:
        """The cadence-aware matching window around ``at`` for ``reader``."""
        return cadence_aware_window(
            at,
            cadence=self.cadence_for(reader),
            confirm_s=self.confirm_s,
            confirm_samples=self.confirm_samples,
            response_delay_s=self.response_delay_s,
            config=self.config,
        )

    # -- lookups ----------------------------------------------------------- #
    def candidates_for(self, reader: str, at: datetime) -> tuple[StepCandidate, ...]:
        """Every journal step of ``reader`` intersecting its window around ``at``."""
        return self.journal.candidates_for(reader, at, self.window_for(reader, at))

    def candidates_by_reader(
        self, at: datetime, readers: Iterable[str] | None = None
    ) -> dict[str, tuple[StepCandidate, ...]]:
        """Candidate steps per reader with at least one, in journal order."""
        names = self.journal.readers() if readers is None else tuple(readers)
        found: dict[str, tuple[StepCandidate, ...]] = {}
        for reader in names:
            candidates = self.candidates_for(reader, at)
            if candidates:
                found[reader] = candidates
        return found

    # -- claims ------------------------------------------------------------ #
    def _canonical(self, evidence_id: str) -> str:
        """Resolve an alias evidence id to the step's own journal id (or self)."""
        if evidence_id in self._claims or evidence_id in self._journal_keys:
            return evidence_id
        alias = self._aliases.get(evidence_id)
        if alias is not None:
            return alias
        entry = self.journal.by_evidence_id(evidence_id)
        if entry is not None and entry.evidence_id is not None:
            return entry.evidence_id
        return evidence_id

    def owner(self, evidence_id: str) -> str | None:
        """The group id that consumed ``evidence_id``, or ``None``.

        A claim whose step has fallen out of the journal is forgotten, so the
        bookkeeping is bounded by the journal's own bounds.
        """
        key = self._canonical(evidence_id)
        group_id = self._claims.get(key)
        if group_id is None:
            return None
        # An entry recorded by the runtime with its own P4 evidence id is
        # pinned by ``_journal_keys``; a key that was never in the journal is
        # accepted until the caller releases it.
        if key in self._journal_keys:
            entry = self.journal.by_evidence_id(key)
            if entry is None:
                self._claims.pop(key, None)
                self._journal_keys.discard(key)
                return None
        return group_id

    def claim(self, evidence_id: str, group_id: str) -> str | None:
        """Claim one step for ``group_id``; returns the previous owner, if any.

        The previous owner is *not* overwritten: a second claimant makes the
        assignment ambiguous and the caller must mark both groups (see
        :meth:`mark_ambiguous`).  Returns the previous owner (which may be
        ``group_id`` itself) when the step is already claimed, so a repeated
        offer is idempotent.
        """
        key = self._canonical(evidence_id)
        previous = self.owner(key)
        if previous is not None:
            if key != evidence_id:
                self._aliases.setdefault(evidence_id, key)
            return previous
        if self.journal.by_evidence_id(key) is not None:
            self._journal_keys.add(key)
        self._claims[key] = group_id
        if key != evidence_id:
            self._aliases[evidence_id] = key
        return None

    def alias(self, evidence_id: str | None, canonical_id: str) -> None:
        """Make ``evidence_id`` name the same step as ``canonical_id``."""
        if evidence_id is not None and canonical_id and evidence_id != canonical_id:
            self._aliases[evidence_id] = canonical_id

    def conflicting_owner(self, evidence_id: str, group_id: str) -> str | None:
        """The *other* group that already consumed ``evidence_id``, if any."""
        previous = self.owner(evidence_id)
        return None if previous in (None, group_id) else previous

    def is_ambiguous(self, evidence_id: str, group_id: str | None = None) -> bool:
        """Whether ``evidence_id`` was marked ambiguous (for ``group_id``).

        Ambiguity is group-scoped: a group that contended for a step marks it
        only for itself (and wildcard marks apply to every group).  With no
        ``group_id`` the legacy question "did any group mark it?" is answered.
        """
        owners = self._ambiguous.get(self._canonical(evidence_id))
        if not owners:
            return False
        if group_id is None:
            return True
        return "*" in owners or str(group_id) in owners

    def mark_ambiguous(
        self, evidence_ids: Iterable[str], group_id: str | None = None
    ) -> None:
        """Mark these steps ambiguous for ``group_id`` (or globally if omitted).

        A step contended by one group is ambiguous for that group and for any
        later group that offers it while it is still marked; once every owner
        releases it (eviction), the step is no longer poisoned.
        """
        owner = "*" if group_id is None else str(group_id)
        for evidence_id in evidence_ids:
            key = self._canonical(str(evidence_id))
            self._ambiguous.setdefault(key, set()).add(owner)

    def release_evidence(
        self, evidence_id: str, group_id: str | None = None
    ) -> None:
        """Release one claim (only when owned by ``group_id``, if given)."""
        key = self._canonical(str(evidence_id))
        owner = self._claims.get(key)
        if owner is None or (group_id is not None and owner != group_id):
            return
        del self._claims[key]
        self._journal_keys.discard(key)
        for alias, canonical in list(self._aliases.items()):
            if canonical == key or canonical not in self._claims:
                del self._aliases[alias]

    def release(self, group_id: str) -> None:
        """Forget every claim and ambiguity of ``group_id`` (group went away)."""
        for evidence_id, owner in list(self._claims.items()):
            if owner == group_id:
                del self._claims[evidence_id]
                self._journal_keys.discard(evidence_id)
        for alias, canonical in list(self._aliases.items()):
            if canonical not in self._claims:
                del self._aliases[alias]
        for evidence_id, owners in list(self._ambiguous.items()):
            owners.discard(str(group_id))
            if not owners:
                del self._ambiguous[evidence_id]

    def claims(self) -> Mapping[str, str]:
        """A read-only view of ``evidence_id -> group_id`` (diagnostics/tests)."""
        return dict(self._claims)

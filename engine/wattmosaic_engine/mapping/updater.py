"""Event-driven incremental matrix updater (M2, design §8 / HB §10).

:class:`MatrixUpdater` implements the K08 ``MatrixUpdater`` Protocol: on each
:class:`~wattmosaic_engine.contracts.JointInferenceResult` it recomputes **only
the affected cells** with M1's pure projection and funnels them through
:class:`~wattmosaic_engine.mapping.store.MatrixStore`, which upserts through S15
in one transaction.  The affected set is exactly the design §8 set: every
(subject, reader) pair where the subject appears in the result (as an estimate,
a group or a candidate) and the reader is a row the subject enters in the
operator, plus the group cells.  Cells outside that set are untouched.

A mapping edge changes only when a CONFIRMED match introduces a new
(subject, reader) association; in that case a mapping version is proposed and
promoted through the injected :class:`VersionService`.  Contribution changes
alone never bump the version (rule 20).  Independent events are deduplicated by
``event_group_id`` — repeated samples of one event count once (HB §10.3).

Production code depends only on K00/K03/K04/K05 contracts, the K08 runtime
Protocols and the M1 projection.  ``runtime.fakes`` is never imported.
"""

from __future__ import annotations

from collections.abc import Mapping as MappingABC
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from wattmosaic_engine.contracts import (
    Bounds,
    CellEvents,
    CellMapping,
    CellPower,
    CellProvenance,
    CellTimestamps,
    CellVisual,
    EdgeEvidence,
    EdgeLifecycleV3,
    EstimateStatus,
    IdentifiabilityStatus,
    JointInferenceResult,
    MappingCell,
    MappingEdge,
    MappingStatus,
    MatchState,
    Observability,
    VersionTriple,
)
from wattmosaic_engine.contracts.foundation import ConfidenceVectorV3
from wattmosaic_engine.runtime.interfaces import (
    Clock,
    MatrixDelta,
    ObservationOperator,
    VersionService,
)

from .projection import materialise_cells
from .store import CellKey, MatrixStore, stable_mapping_window

__all__: list[str] = ["MatrixUpdater"]


def _value(item: Any) -> str:
    return str(item.value) if hasattr(item, "value") else str(item)


def _resolve(obj: Any, *names: str) -> Any:
    if isinstance(obj, MappingABC):
        for name in names:
            if name in obj:
                return obj[name]
        return None
    for name in names:
        if hasattr(obj, name):
            return getattr(obj, name)
    return None


class MatrixUpdater:
    """Recompute only affected cells per result; bump mapping versions on edges."""

    def __init__(
        self,
        store: MatrixStore | None = None,
        versions: VersionService | None = None,
        *,
        clock: Clock | None = None,
        history: Any | None = None,
    ) -> None:
        self.store = store or MatrixStore(clock=clock)
        self.versions = versions
        # No wall clock in production: an injected clock is required to produce
        # replay-identical matrices (AT-19).  The fallback is a fixed origin,
        # never ``datetime.now()``.
        self.clock: Clock = clock or (lambda: datetime(2026, 1, 1, tzinfo=UTC))
        self.history = history

    # -- MatrixUpdater ----------------------------------------------------- #

    def apply(
        self, result: JointInferenceResult, operator: ObservationOperator
    ) -> MatrixDelta:
        """Recompute the affected cells of one inference result."""
        at = _resolve(result, "computed_at") or self.clock()
        versions: VersionTriple = _resolve(result, "versions") or VersionTriple(
            topology_version_id=operator.topology_version_id,
            mapping_version_id=operator.mapping_version_id,
            model_set_id="mset-unknown",
        )
        map_view = self._mapping_view(versions)
        matches = _resolve(result, "matches") or {}

        cells, _, _ = materialise_cells(
            operator, result, map_view, matches, self.history
        )

        affected = self._affected_keys(result, operator)
        # M1's projection marks members GROUP_ONLY but does not emit a GROUP row
        # cell; M2 synthesises those cells here (HB §17 step 6 "the relevant
        # group-level cell").
        cells.extend(self._group_cells(result, operator, versions, at))
        changed = [cell for cell in cells if self.store.key(cell) in affected]
        # Dev.48: an update that does not change the mapping block keeps the
        # existing mapping window (valid_from/valid_until); a mapping status/
        # observability/relation/group change or a new cell takes ``at``.
        changed = [
            stable_mapping_window(
                cell,
                (
                    previous.base
                    if (previous := self.store._cells.get(self.store.key(cell)))
                    is not None
                    else None
                ),
            )
            for cell in changed
        ]

        new_edges = self._new_confirmed_edges(result, operator, map_view, matches)
        mapping_changed = bool(new_edges)
        if mapping_changed and self.versions is not None:
            self._promote_new_edges(new_edges, result)

        event_group_id = _resolve(result, "event_group_id")
        targets = (
            self._event_member_keys(result, operator)
            if event_group_id is not None
            else None
        )
        written = self.store.apply_cells(
            changed,
            at=at,
            reason="apply",
            event_group_id=event_group_id,
            event_targets=targets,
        )
        # A mapping lifecycle change (confirmed -> retired/rejected, or a
        # relocation) removes the projection entry for an existing cell, so
        # the stale CONFIRMED cell must be retired/cleared through the store
        # (item 30).  Dev.49: only cells on readers covered by this update's
        # operator are in scope; a group-scoped update on one reader must not
        # retire a stored cell on a reader the operator never observed.
        retired = self._retire_stale_cells(result, set(written), at, operator)
        return MatrixDelta(
            upserted=written, retired=tuple(retired), reason="apply"
        )

    def _retire_stale_cells(
        self,
        result: JointInferenceResult,
        written: set[CellKey],
        at: datetime,
        operator: ObservationOperator | None = None,
    ) -> list[CellKey]:
        """Retire covered device/component cells no longer produced.

        A cell is retired only when it is genuinely in this update's affected
        scope: its reader is a row of ``operator`` (the group-scoped operator
        of this update), its subject appears in ``result``, and the current
        projection produced no replacement cell for it.  Cells on readers that
        are not operator rows are untouched (dev.49: an unrelated event on
        another reader must not drop the humidifier cell).
        """
        subjects = self._subjects_in_result(result)
        covered_readers = (
            {str(row.reader_id) for row in operator.rows}
            if operator is not None
            else {str(row[2]) for row in written}
        )
        stale: list[CellKey] = []
        for key in sorted(list(self.store._cells)):
            row_kind, row_id, reader = key
            if row_kind not in ("device", "component"):
                continue
            if str(reader) not in covered_readers:
                continue
            if (str(row_kind), str(row_id)) not in subjects:
                continue
            if key in written:
                continue
            self.store.set_status(
                key,
                MappingStatus.RETIRED.value,
                at=at,
                reason="apply",
                clear_power=True,
            )
            self.store.retire(key, reason="apply")
            stale.append(key)
        return stale

    def reconcile(self, reason: str) -> MatrixDelta:
        """Deterministic, audited reconciliation (delegate to the reconciler)."""
        from .reconcile import Reconciler

        return Reconciler(self.store, self.versions, clock=self.clock).reconcile(reason)

    # -- internals ---------------------------------------------------------- #

    def _mapping_view(self, versions: VersionTriple) -> Any:
        if self.versions is None:
            return None
        try:
            return self.versions.mapping_view(versions.mapping_version_id)
        except (KeyError, ValueError):
            return None

    @staticmethod
    def _subjects_in_result(result: JointInferenceResult) -> set[tuple[str, str]]:
        subjects: set[tuple[str, str]] = set()
        for estimate in _resolve(result, "device_estimates") or ():
            subjects.add(
                (_value(_resolve(estimate, "subject_kind", "kind") or "device"),
                 str(_resolve(estimate, "subject_id")))
            )
        for group in _resolve(result, "group_estimates") or ():
            for member in _resolve(group, "member_ids") or ():
                subjects.add(("device", str(member)))
        for candidate in _resolve(result, "candidates") or ():
            kind = _value(_resolve(candidate, "subject_kind") or "device")
            if kind in ("device", "component", "unknown_profile"):
                subjects.add((kind, str(_resolve(candidate, "subject_id"))))
        return subjects

    def _affected_keys(
        self, result: JointInferenceResult, operator: ObservationOperator
    ) -> set[CellKey]:
        subjects = self._subjects_in_result(result)
        affected: set[CellKey] = set()
        for (row_index, subject_index), _entry in operator.entries.items():
            if row_index >= len(operator.rows) or subject_index >= len(operator.subjects):
                continue
            kind, subject_id = operator.subjects[subject_index]
            if (str(kind), str(subject_id)) not in subjects:
                continue
            reader = operator.rows[row_index].reader_id
            row_kind = "component" if str(kind) == "component" else "device"
            affected.add((row_kind, str(subject_id), reader))
        # Group cells: one per group in the result (HB §17 step 6 "the relevant
        # group-level cell"), on the most-specific reader its members enter.
        for group in _resolve(result, "group_estimates") or ():
            reader = self._group_reader(group, operator)
            if reader is not None:
                affected.add(("group", str(_resolve(group, "group_id")), reader))
        return affected

    #: Candidate sources that say the event actually concerns the subject.
    #: Prior-mapping / topology-visible / unknown-scope only describe what is
    #: visible on the affected readers, never membership of the event
    #: (dev.36 item 169; mirrors inference's event-evidence gate).
    _EVENT_EVIDENCE_SOURCES = frozenset(
        {
            "ha_state",
            "ha_attribute",
            "learned_profile",
            "plug",
            "unknown_profile",
            "delayed_response",
            "device_group",
        }
    )

    @classmethod
    def _event_member_keys(
        cls, result: JointInferenceResult, operator: ObservationOperator
    ) -> set[CellKey]:
        """Cells whose subject/device is a member of this event on its reader.

        A cell is credited with the event only when the result actually
        attributes the event to that subject on that reader: an estimate's
        contributing ``source_reader_ids``, a candidate with genuine event
        evidence (not mere mapping/topology visibility), or a group estimate's
        own cell plus its member cells on the group's readers.  A reader-only
        or unknown-member result names no device cell at all.
        """
        targets: set[CellKey] = set()
        entries_by_subject: dict[tuple[str, str], set[str]] = {}
        for (row_index, subject_index), _entry in operator.entries.items():
            if row_index >= len(operator.rows) or subject_index >= len(operator.subjects):
                continue
            kind, subject_id = operator.subjects[subject_index]
            entries_by_subject.setdefault((str(kind), str(subject_id)), set()).add(
                operator.rows[row_index].reader_id
            )

        def row_kind(kind: Any) -> str:
            return "component" if str(kind) == "component" else "device"

        for estimate in _resolve(result, "device_estimates") or ():
            kind = _value(_resolve(estimate, "subject_kind", "kind") or "device")
            subject_id = str(_resolve(estimate, "subject_id"))
            readers = [
                str(reader)
                for reader in (_resolve(estimate, "source_reader_ids") or ())
            ]
            entry_readers = entries_by_subject.get((kind, subject_id))
            for reader in readers:
                if entry_readers is None or reader in entry_readers:
                    targets.add((row_kind(kind), subject_id, reader))

        for candidate in _resolve(result, "candidates") or ():
            if bool(_resolve(candidate, "filtered")):
                continue
            kind = _value(_resolve(candidate, "subject_kind") or "device")
            if kind not in ("device", "component"):
                continue
            sources = {
                _value(source) for source in (_resolve(candidate, "sources") or ())
            }
            if not sources.intersection(cls._EVENT_EVIDENCE_SOURCES):
                continue
            subject_id = str(_resolve(candidate, "subject_id"))
            for reader in entries_by_subject.get((kind, subject_id), set()):
                targets.add((row_kind(kind), subject_id, reader))

        for group in _resolve(result, "group_estimates") or ():
            group_id = str(_resolve(group, "group_id"))
            group_reader = cls._group_reader(group, operator)
            group_readers = {
                str(reader) for reader in (_resolve(group, "source_reader_ids") or ())
            }
            members = [str(member) for member in (_resolve(group, "member_ids") or ())]
            if not group_readers:
                for member in members:
                    group_readers.update(
                        entries_by_subject.get(("device", member), set())
                    )
            if group_reader is not None:
                targets.add(("group", group_id, group_reader))
            for member in members:
                member_readers = entries_by_subject.get(("device", member), set())
                for reader in member_readers.intersection(group_readers):
                    targets.add(("device", member, reader))
        return targets

    @staticmethod
    def _group_reader(group: Any, operator: ObservationOperator) -> str | None:
        """The most-specific reader in the operator that a group's members enter."""
        members = {str(m) for m in (_resolve(group, "member_ids") or ())}
        for (row_index, subject_index), entry in sorted(operator.entries.items()):
            if row_index >= len(operator.rows) or subject_index >= len(operator.subjects):
                continue
            _, sid = operator.subjects[subject_index]
            if str(sid) not in members:
                continue
            # DIRECT entries are the most-specific reader; EXPECTED entries are
            # ancestors.  Prefer the DIRECT one so the group cell sits on the
            # leaf, not a parent.
            if _value(getattr(entry, "observability", "")) == Observability.DIRECT.value:
                return operator.rows[row_index].reader_id
        for (row_index, subject_index), _entry in sorted(operator.entries.items()):
            if row_index < len(operator.rows) and subject_index < len(operator.subjects):
                _, sid = operator.subjects[subject_index]
                if str(sid) in members:
                    return operator.rows[row_index].reader_id
        return None

    @staticmethod
    def _group_cells(
        result: JointInferenceResult,
        operator: ObservationOperator,
        versions: VersionTriple,
        at: datetime,
    ) -> list[MappingCell]:
        """Synthesise one GROUP cell per group (HB §17 step 6)."""
        cells: list[MappingCell] = []
        for group in _resolve(result, "group_estimates") or ():
            reader = MatrixUpdater._group_reader(group, operator)
            if reader is None:
                continue
            group_id = str(_resolve(group, "group_id"))
            point = _resolve(group, "point_w")
            ident = _resolve(group, "identifiability") or IdentifiabilityStatus.GROUP_IDENTIFIABLE
            bounds = _resolve(group, "bounds")
            if bounds is None:
                bounds = Bounds(lower_w=None if point is None else 0.0, upper_w=None)
            cells.append(
                MappingCell(
                    row_kind="group",
                    row_id=group_id,
                    reader_id=reader,
                    mapping=CellMapping(
                        observability=Observability.INFERRED,
                        relation_type=None,
                        mapping_status=MappingStatus.CONFIRMED,
                        valid_from=at,
                    ),
                    power=CellPower(
                        measurement_status=(
                            EstimateStatus.ESTIMATED
                            if point is not None
                            else EstimateStatus.UNKNOWN
                        ),
                        estimated_power_w=point,
                        bounds=bounds,
                    ),
                    identifiability=ident,
                    group_id=group_id,
                    event_association=CellEvents(),
                    confidence=ConfidenceVectorV3(),
                    provenance=CellProvenance(
                        topology_version_id=versions.topology_version_id,
                        mapping_version_id=versions.mapping_version_id,
                        model_version_id=versions.model_set_id,
                    ),
                    timestamps=CellTimestamps(
                        first_observed_at=at, last_observed_at=at, updated_at=at
                    ),
                    visual=CellVisual.CONFIRMED_INFERRED,
                )
            )
        return cells

    def _new_confirmed_edges(
        self,
        result: JointInferenceResult,
        operator: ObservationOperator,
        map_view: Any,
        matches: MappingABC[str, Any],
    ) -> list[MappingEdge]:
        """CONFIRMED matches that introduce a new (subject, reader) association."""
        confirmed_subjects: set[str] = set()
        for candidate in _resolve(result, "candidates") or ():
            cid = str(_resolve(candidate, "candidate_id"))
            if _value(matches.get(cid)) == _value(MatchState.CONFIRMED):
                confirmed_subjects.add(str(_resolve(candidate, "subject_id")))

        new_edges: list[MappingEdge] = []
        for estimate in _resolve(result, "device_estimates") or ():
            subject_id = str(_resolve(estimate, "subject_id"))
            if subject_id not in confirmed_subjects:
                continue
            kind = str(_resolve(estimate, "subject_kind", "kind") or "device")
            readers = list(_resolve(estimate, "source_reader_ids") or ())
            reader = readers[0] if readers else None
            if reader is None:
                continue
            if map_view is not None and hasattr(map_view, "most_specific_reader"):
                existing = map_view.most_specific_reader((kind, subject_id))
                if existing == reader:
                    continue
            new_edges.append(
                MappingEdge(
                    mapping_edge_id=f"m::{kind}::{subject_id}->{reader}",
                    subject_kind=kind,  # type: ignore[arg-type]
                    subject_id=subject_id,
                    endpoint_id=reader,
                    observability=Observability.DIRECT,
                    lifecycle=EdgeLifecycleV3.CONFIRMED,
                    declared_by="inference",
                    evidence=EdgeEvidence(),
                    valid_from=_resolve(result, "computed_at") or self.clock(),
                )
            )
        return new_edges

    def _promote_new_edges(
        self, new_edges: Sequence[MappingEdge], result: JointInferenceResult
    ) -> None:
        assert self.versions is not None
        current = self.versions.current().mapping_version_id
        edges: list[MappingEdge] = []
        map_view = self.versions.mapping_view(current)
        getter = getattr(map_view, "edges", None)
        if callable(getter):
            try:
                edges = list(getter())
            except TypeError:
                edges = []
        known = {e.mapping_edge_id for e in edges}
        for edge in new_edges:
            if edge.mapping_edge_id not in known:
                edges.append(edge)
        version_id = self.versions.propose_mapping(
            edges, _resolve(result, "event_group_id")
        )
        self.versions.promote_mapping(version_id, "confirmed mapping edge")

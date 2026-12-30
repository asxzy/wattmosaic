"""Debug trace reads: event groups, their evidence chain and raw samples.

The panel's ``#/debug`` view follows one live event from Home Assistant state
changes through reader evidence windows and inference record revisions to the
device/group estimates those records produced.  Every piece already exists in
storage (``event_groups``, ``event_evidence``, ``ha_events_v3``,
``event_inference_records``, ``ct_samples``); this mixin assembles the reads
without new tables, without fabricating missing rows (HB §18: absent is
``None``, never ``0``) and without computing power in the read path.

``GET /events`` and ``GET /events/{group_id}`` already route here through the
facade hooks ``v3_events``/``v3_event``; ``GET /samples`` routes to
``v3_samples``.  Raw CT capture is off by default (ADR-0042), so an empty
sample list is a normal, honest answer rather than an error.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any

from ..contracts import (
    EventEvidence,
    EventGroup,
    EventGroupStatus,
    EventInferenceRecord,
    EvidenceRef,
    HAEvent,
    ReaderDelta,
)
from ..ingestion.normalize import is_behavioural_state_change
from ..negative_records import reinterpret_record_dict
from ..realtime.grouping import NO_BEHAVIOURAL_CHANGE_REASON, PRIMED_ONLY_REASON


def _plain(value: Any) -> Any:
    """Render an enum to its value without importing a storage helper."""
    return getattr(value, "value", value)


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat()


def _reinterpret_legacy_churn(
    group: EventGroup,
    lookup: Callable[[str], HAEvent | None] | None,
) -> EventGroup:
    """Present a legacy stored CONFIRMED churn-only group honestly at read time.

    A stored group is re-presented as UNRESOLVED with
    ``no_behavioural_state_change`` added to its grouping reasons only when
    every referenced HA event can be resolved and none is a genuine
    behavioural state change (dev.36).  Reader-only groups (no HA sub-event)
    and groups with any behavioural state change stay CONFIRMED.  A missing HA
    row means churn cannot be proven, so the stored status stands.  This is an
    in-memory view only: the stored rows are never rewritten.
    """
    if group.status != EventGroupStatus.CONFIRMED or lookup is None:
        return group
    ha_ids = [sub.ref.id for sub in group.sub_events if sub.ref.kind == "ha_event"]
    if not ha_ids:
        return group
    for event_id in ha_ids:
        event = lookup(event_id)
        if event is None:
            return group
        if is_behavioural_state_change(event.entity_id, event.from_state, event.to_state):
            return group
    reasons = set(group.grouping_reasons)
    reasons.add(NO_BEHAVIOURAL_CHANGE_REASON)
    return group.model_copy(
        update={
            "status": EventGroupStatus.UNRESOLVED,
            "grouping_reasons": sorted(reasons),
        }
    )


def _evidence_flags(row: EventEvidence) -> set[str]:
    return {str(getattr(f, "value", f)) for f in (row.quality_flags or ())}


def _is_primed_only(
    group: EventGroup, lookup: Callable[[str], EventEvidence | None] | None
) -> EventGroup:
    """Present a legacy stored CONFIRMED primed-only group honestly.

    A reader-only group (no HA sub-event) whose referenced ``event_evidence``
    rows are all unfinalized and carry the ``primed`` flag is not a measured
    load change: ``primed`` seeds P2 after a restart (dev.51 F5).  In memory
    only, the row reads UNRESOLVED with ``primed_only_evidence``; an
    unresolvable evidence row means primed cannot be proven and the stored
    status stands.

    Dev.53 (E3): a legacy HA group is not cleanly confirmed either when every
    numeric reader delta cites a ``primed`` evidence row -- HA churn beside a
    primed seed does not turn that seed into a measured switch.  A group with
    no numeric delta (HA-only), a non-primed numeric delta, or an unresolvable
    reference keeps its stored status.
    """
    if group.status != EventGroupStatus.CONFIRMED or lookup is None:
        return group
    if any(sub.ref.kind == "ha_event" for sub in group.sub_events):
        numeric = [
            delta
            for delta in group.reader_deltas
            if isinstance(delta.delta_w, (int, float)) and not isinstance(delta.delta_w, bool)
        ]
        if not numeric:
            return group
        for delta in numeric:
            ref = delta.evidence_ref
            if ref is None or ref.kind != "event_evidence":
                return group
            row = lookup(ref.id)
            if row is None or "primed" not in _evidence_flags(row):
                return group
        reasons = set(group.grouping_reasons)
        reasons.add(PRIMED_ONLY_REASON)
        return group.model_copy(
            update={"status": EventGroupStatus.UNRESOLVED, "grouping_reasons": sorted(reasons)}
        )
    evidence_ids = [sub.ref.id for sub in group.sub_events if sub.ref.kind == "event_evidence"]
    if not evidence_ids:
        return group
    for evidence_id in evidence_ids:
        row = lookup(evidence_id)
        if row is None:
            return group
        # A primed seed is not a measured switch whether or not the row later
        # finalized (dev.52: stored confirmed rows with finalized primed rows).
        if "primed" not in _evidence_flags(row):
            return group
    reasons = set(group.grouping_reasons)
    reasons.add(PRIMED_ONLY_REASON)
    return group.model_copy(
        update={"status": EventGroupStatus.UNRESOLVED, "grouping_reasons": sorted(reasons)}
    )


def _reconcile_finalized_deltas(
    group: EventGroup,
    lookup: Callable[[str], EventEvidence | None] | None,
) -> EventGroup:
    """Make ``reader_deltas`` agree with the group's finalized numeric evidence.

    A reader whose published delta is ``None``/missing (ambiguity collapse, a
    superseded primed row) but whose evidence row for this group is
    ``finalized`` and numeric must show that finalized delta (``delta_w``,
    ``sigma_w``, completeness ``complete``, evidence ref) -- latest finalized
    row per reader when duplicates exist (dev.51 F2).  Already-complete deltas
    are never changed, and a reader with no finalized numeric row stays None.
    In memory only; stored revisions are untouched.
    """
    if lookup is None:
        return group
    cited = [sub.ref.id for sub in group.sub_events if sub.ref.kind == "event_evidence"]
    finalized: dict[str, EventEvidence] = {}
    for evidence_id in cited:
        row = lookup(evidence_id)
        if row is None or not row.finalized or row.delta_w is None:
            continue
        current = finalized.get(row.reader_id)
        key = (row.window_start, row.window_end, row.evidence_id)
        if current is None or key > (current.window_start, current.window_end, current.evidence_id):
            finalized[row.reader_id] = row
    if not finalized:
        return group
    deltas: list[ReaderDelta] = []
    seen: set[str] = set()
    changed = False
    for delta in group.reader_deltas:
        seen.add(delta.reader_id)
        row = finalized.get(delta.reader_id)
        if delta.delta_w is None and row is not None:
            deltas.append(
                ReaderDelta(
                    reader_id=delta.reader_id,
                    delta_w=float(row.delta_w),
                    sigma_w=row.sigma_w,
                    completeness="complete",
                    evidence_ref=EvidenceRef(kind="event_evidence", id=row.evidence_id),
                )
            )
            changed = True
        else:
            deltas.append(delta)
    for reader, row in sorted(finalized.items()):
        if reader in seen:
            continue
        deltas.append(
            ReaderDelta(
                reader_id=reader,
                delta_w=float(row.delta_w),
                sigma_w=row.sigma_w,
                completeness="complete",
                evidence_ref=EvidenceRef(kind="event_evidence", id=row.evidence_id),
            )
        )
        changed = True
    if not changed:
        return group
    deltas.sort(key=lambda d: (d.reader_id, d.evidence_ref.id if d.evidence_ref else ""))
    return group.model_copy(update={"reader_deltas": deltas})


def _evidence_lookup(evidence: Any) -> Callable[[str], EventEvidence | None]:
    cache: dict[str, EventEvidence | None] = {}

    def lookup(evidence_id: str) -> EventEvidence | None:
        if evidence_id not in cache:
            cache[evidence_id] = evidence.evidence(evidence_id)
        return cache[evidence_id]

    return lookup


def _confirmed_basis(
    group: EventGroup,
    evidence_lookup: Callable[[str], EventEvidence | None],
    result: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """What a CONFIRMED group is confirmed on, and why it has no estimate.

    Read-only summary for the detail payload: the stepped readers with the
    finalized delta each carries, candidate devices/subjects actually
    considered, and the reason no numeric estimate was produced when there is
    none (never invented watts).  ``None`` for a non-CONFIRMED group.
    """
    if group.status != EventGroupStatus.CONFIRMED:
        return None
    readers: list[dict[str, Any]] = []
    for delta in group.reader_deltas:
        evidence_id = delta.evidence_ref.id if delta.evidence_ref is not None else None
        row = evidence_lookup(evidence_id) if evidence_id else None
        readers.append(
            {
                "reader_id": delta.reader_id,
                "delta_w": delta.delta_w,
                "sigma_w": delta.sigma_w,
                "completeness": str(getattr(delta.completeness, "value", delta.completeness)),
                "finalized": bool(row.finalized) if row is not None else False,
                "evidence_ref": (
                    {"kind": delta.evidence_ref.kind, "id": delta.evidence_ref.id}
                    if delta.evidence_ref is not None
                    else None
                ),
            }
        )
    numeric_steps = [d["delta_w"] for d in readers if isinstance(d["delta_w"], (int, float))]
    result = result or {}
    device_estimates = result.get("device_estimates") or []
    group_estimates = result.get("group_estimates") or []
    numeric_estimate = any(
        isinstance(estimate, dict) and isinstance(estimate.get("point_w"), (int, float))
        for estimate in [*device_estimates, *group_estimates]
    )
    # Dev.53 (E4): without a stored result the candidate set and the reason no
    # numeric estimate exists are unknown.  Omit both rather than asserting
    # ``no_mapped_candidate`` on every CONFIRMED group.
    has_result = isinstance(result, dict) and bool(result)
    candidate_devices: list[dict[str, Any]] = []
    if has_result:
        for candidate in result.get("candidates") or []:
            if not isinstance(candidate, dict):
                continue
            kind = str(candidate.get("subject_kind") or "")
            if kind == "unknown_scope":
                continue
            candidate_devices.append(
                {
                    "subject_kind": kind,
                    "subject_id": str(candidate.get("subject_id") or ""),
                    "sources": list(candidate.get("sources") or ()),
                    "filtered": bool(candidate.get("filtered", False)),
                    "filter_reason": candidate.get("filter_reason"),
                    "match": (result.get("matches") or {}).get(candidate.get("candidate_id")),
                }
            )
    reason: str | None = None
    if has_result and not numeric_estimate:
        if not candidate_devices:
            reason = "no_mapped_candidate"
        elif any(c.get("match") == "ambiguous" for c in candidate_devices):
            reason = "ambiguous_candidate"
        else:
            reason = "no_numeric_estimate"
    numeric_readers = [r for r in readers if isinstance(r["delta_w"], (int, float))]
    basis: dict[str, Any] = {
        "readers": readers,
        "step_w": sum(float(v) for v in numeric_steps) if numeric_steps else None,
        # Additive (dev.52): whether every numeric basis reader's evidence row
        # is finalized.  False marks a stored CONFIRMED group whose basis is
        # not yet finalized (read may be honest about it).
        "finalized": bool(numeric_readers) and all(
            r["finalized"] for r in numeric_readers
        ),
    }
    if has_result:
        basis["candidate_devices"] = candidate_devices
        basis["reason"] = reason
    return basis


def _confirmation_state(group: EventGroup, basis: dict[str, Any] | None) -> str | None:
    """Additive read-layer state for a CONFIRMED group (dev.52).

    ``"confirmed_unfinalized"`` when a stored CONFIRMED group's numeric basis
    is not finalized, ``"confirmed"`` when it is, and ``None`` for any other
    status (including legacy rows the read layer has already re-presented as
    UNRESOLVED).
    """
    if group.status != EventGroupStatus.CONFIRMED:
        return None
    if basis is None:
        return "confirmed"
    return "confirmed" if basis.get("finalized") else "confirmed_unfinalized"


def _clamp_window_rows(
    latest: EventGroup, rows: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], bool]:
    """Clamp serialized evidence ``window_end`` to the latest group's closed_at.

    Stored rows written before the dev.52 write-path clamp may still carry a
    window past their group's ``closed_at``.  The read view never displays a
    window after the close, and flags the additive ``window_end_clamped`` so
    the panel can say so.
    """
    closed = latest.closed_at
    if closed is None:
        for row in rows:
            row["window_end_clamped"] = False
        return rows, False
    closed_raw = _iso(closed)
    any_clamped = False
    for row in rows:
        raw = row.get("window_end")
        clamped = False
        if isinstance(raw, str) and raw:
            try:
                end = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            except ValueError:
                end = None
            if end is not None and end > closed:
                row["window_end"] = closed_raw
                clamped = True
        row["window_end_clamped"] = clamped
        any_clamped = any_clamped or clamped
    return rows, any_clamped


def _reconcile_views(
    group: EventGroup,
    evidence_lookup: Callable[[str], EventEvidence | None],
) -> EventGroup:
    # Reconcile missing deltas from finalized rows first so the primed-only
    # check sees every numeric reader delta the view will publish.
    return _is_primed_only(
        _reconcile_finalized_deltas(group, evidence_lookup), evidence_lookup
    )


def _latest_stored_result(
    evidence: Any,
    group: EventGroup,
    ha_lookup: Callable[[str], HAEvent | None] | None,
) -> dict[str, Any] | None:
    """The newest stored record's result for ``group``, reinterpreted (dev.53 E4).

    ``/events`` rows and ``/events/{id}`` share one basis; the list path reads
    only the newest record (not the whole revision chain) and applies the same
    read-only negative-estimate reinterpretation as the detail path.
    """
    reader = getattr(evidence, "latest_record", None)
    if not callable(reader):
        return None
    record = reader(group.group_id)
    if record is None:
        return None
    ha_event_ids = [
        sub.ref.id for sub in group.sub_events if sub.ref.kind == "ha_event"
    ]
    for estimate in record.result.device_estimates:
        ha_event_ids.extend(
            ref.id for ref in estimate.evidence_refs if ref.kind == "ha_event"
        )
    ha_states: dict[str, tuple[Any, Any]] = {}
    if ha_lookup is not None:
        for event_id in dict.fromkeys(ha_event_ids):
            row = ha_lookup(event_id)
            if row is not None:
                ha_states[str(row.event_id)] = (row.from_state, row.to_state)
    known_levels: dict[str, float] = {}
    known_level = getattr(evidence, "known_on_level_w", None)
    if callable(known_level):
        for estimate in record.result.device_estimates:
            subject = estimate.subject_id
            if subject in known_levels:
                continue
            try:
                value = known_level(subject)
            except Exception:  # noqa: BLE001 - optional noise context
                value = None
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                known_levels[subject] = float(value)
    member_sigmas: dict[str, float] = {}
    group_sigmas = getattr(evidence, "group_member_sigmas", None)
    if callable(group_sigmas):
        try:
            sigmas = group_sigmas(group.group_id)
        except Exception:  # noqa: BLE001 - optional noise context
            sigmas = {}
        if isinstance(sigmas, dict):
            member_sigmas = {
                str(key): float(value)
                for key, value in sigmas.items()
                if isinstance(value, (int, float)) and not isinstance(value, bool)
            }
    payload = reinterpret_record_dict(
        record.model_dump(mode="json"),
        ha_states=ha_states,
        known_levels_w=known_levels,
        step_sigmas_w=member_sigmas,
    )
    result = payload.get("result") if isinstance(payload, dict) else None
    return result if isinstance(result, dict) else None


class DebugApiMixin:
    """Event-trace and raw-sample reads for the Debug panel view."""

    def v3_events(
        self, status: EventGroupStatus | str | None = None, since: datetime | None = None
    ) -> list[dict[str, Any]]:
        """Latest revision of every event group, newest first.

        Only the newest stored revision of a group is returned (revisions are
        immutable history; the live state is the latest one), and ``since``
        filters on the opening time over one row per group
        (:meth:`EvidenceRepository.latest_groups`), so the 200-group bound
        counts groups -- not rows.

        A legacy stored CONFIRMED churn-only group is re-presented as
        UNRESOLVED with ``no_behavioural_state_change`` (in memory only, see
        :func:`_reinterpret_legacy_churn`).  ``status`` therefore filters on
        the presented status, not only the stored one: a status filter may
        scan past the 200 newest groups so an older matching group is still
        returned, while either status a CONFIRMED row can be presented as
        (CONFIRMED or UNRESOLVED) scans the stored CONFIRMED rows too.
        """
        repos = getattr(self.db, "repos", None)
        evidence = getattr(repos, "evidence", None) if repos is not None else None
        if evidence is None:
            return []
        if isinstance(since, str):
            try:
                from datetime import UTC

                parsed = datetime.fromisoformat(since.replace("Z", "+00:00"))
                since = parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
            except ValueError:
                since = None

        wanted: EventGroupStatus | str | None = None
        if isinstance(status, EventGroupStatus):
            wanted = status
        elif isinstance(status, str) and status.strip():
            wanted = status.strip().lower()

        reader = getattr(evidence, "latest_groups", None)
        # The stored status alone is not the presented status: a legacy
        # CONFIRMED churn-only group reads as UNRESOLVED (read-time
        # reinterpretation).  Without a status filter the newest 200 groups are
        # enough; a CONFIRMED/UNRESOLVED filter must account for the possible
        # re-presentation before applying the 200-group bound so it still
        # reaches older groups.
        stored_wanted = _plain(wanted) if wanted is not None else None
        if callable(reader):
            if stored_wanted == "confirmed":
                # Only a stored CONFIRMED row can present as CONFIRMED.
                groups = reader(
                    since=since, status=EventGroupStatus.CONFIRMED, limit=None
                )
            elif stored_wanted == "unresolved":
                # A stored UNRESOLVED row presents as itself; a legacy stored
                # CONFIRMED churn-only row presents as UNRESOLVED.  Merge both
                # reads newest-first before filtering and bounding.
                unresolved = reader(
                    since=since, status=EventGroupStatus.UNRESOLVED, limit=None
                )
                confirmed = reader(
                    since=since, status=EventGroupStatus.CONFIRMED, limit=None
                )
                groups = sorted(
                    [*unresolved, *confirmed],
                    key=lambda group: (group.opened_at, group.group_id),
                    reverse=True,
                )
            else:
                # No status filter, or a status no stored CONFIRMED row can
                # masquerade as: SQL filtering is exact and can stay bounded.
                groups = reader(since=since, status=wanted, limit=200)
        else:  # pragma: no cover - a facade without the per-group read
            groups = evidence.groups(since=since, limit=1000)
        lookup = self._ha_event_lookup()
        evidence_lookup = _evidence_lookup(evidence)
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        for group in groups:
            if group.group_id in seen:
                continue
            seen.add(group.group_id)
            group = _reconcile_views(_reinterpret_legacy_churn(group, lookup), evidence_lookup)
            if wanted is not None and _plain(group.status) != stored_wanted:
                continue
            row = group.model_dump(mode="json")
            basis = _confirmed_basis(
                group,
                evidence_lookup,
                _latest_stored_result(evidence, group, lookup),
            )
            state = _confirmation_state(group, basis)
            if state is not None:
                row["confirmation_state"] = state
            if basis is not None:
                row["confirmed_basis"] = basis
            out.append(row)
            if len(out) >= 200:
                break
        return out

    def _ha_event_lookup(self) -> Callable[[str], HAEvent | None] | None:
        """A cached HA-event resolver for one read (``None`` without a store)."""
        getter = getattr(self, "ha_event_record", None)
        if not callable(getter):
            return None
        cache: dict[str, HAEvent | None] = {}

        def lookup(event_id: str) -> HAEvent | None:
            if event_id not in cache:
                cache[event_id] = getter(event_id)
            return cache[event_id]

        return lookup

    def v3_event(self, group_id: str) -> dict[str, Any] | None:
        """One event group's full trace chain, or ``None`` when unknown.

        The payload joins every stored row a reader needs to follow:
        ``latest_group`` (sub-events and reader deltas), all ``revisions``,
        the resolved ``event_evidence`` windows and ``ha_events`` the group
        references, the append-only ``records`` (oldest revision first, full
        ``JointInferenceResult``) and the persisted group ``members``.
        """
        if not str(group_id or "").strip():
            return None
        repos = getattr(self.db, "repos", None)
        evidence = getattr(repos, "evidence", None) if repos is not None else None
        if evidence is None:
            return None
        latest = evidence.latest_group(group_id)
        if latest is None:
            return None

        lookup = self._ha_event_lookup()
        evidence_lookup = _evidence_lookup(evidence)
        latest = _reconcile_views(_reinterpret_legacy_churn(latest, lookup), evidence_lookup)
        revisions = [
            _reconcile_views(_reinterpret_legacy_churn(revision, lookup), evidence_lookup)
            if revision.revision == latest.revision
            else revision
            for revision in evidence.group_revisions(group_id)
        ]
        records: list[EventInferenceRecord] = evidence.records_for_group(group_id)
        members = evidence.members_for_group(group_id, latest.revision)

        evidence_ids: list[str] = []
        ha_event_ids: list[str] = []
        #: Only the two kinds this mixin can resolve to a stored row are
        #: tracked.  A sub-event, a reader delta and an estimate can reference
        #: any ``EvidenceKind`` (``sample``, ``edge``, ``model_version``, ...);
        #: those are left to ``GET /provenance/{kind}/{id}`` rather than being
        #: collected here and silently dropped.
        resolved_kinds = ("event_evidence", "ha_event")
        seen_refs: set[tuple[str, str]] = set()

        def collect(kind: str, identifier: str) -> None:
            key = (kind, str(identifier))
            if kind not in resolved_kinds or not identifier or key in seen_refs:
                return
            seen_refs.add(key)
            if kind == "event_evidence":
                evidence_ids.append(str(identifier))
            else:
                ha_event_ids.append(str(identifier))

        for revision in revisions:
            for sub in revision.sub_events:
                collect(sub.ref.kind, sub.ref.id)
            for delta in revision.reader_deltas:
                if delta.evidence_ref is not None:
                    collect(delta.evidence_ref.kind, delta.evidence_ref.id)
        for record in records:
            result = record.result
            for estimate in result.device_estimates:
                for ref in estimate.evidence_refs:
                    collect(ref.kind, ref.id)
            for group_estimate in result.group_estimates:
                for ref in group_estimate.evidence_refs:
                    collect(ref.kind, ref.id)

        evidence_rows: list[dict[str, Any]] = []
        for evidence_id in evidence_ids:
            row = evidence.evidence(evidence_id)
            if row is not None:
                evidence_rows.append(row.model_dump(mode="json"))

        ha_rows: list[dict[str, Any]] = []
        ha_states: dict[str, tuple[Any, Any]] = {}
        for event_id in ha_event_ids:
            if lookup is None:
                break
            row = lookup(event_id)
            if row is not None:
                ha_rows.append(row.model_dump(mode="json"))
                ha_states[str(row.event_id)] = (row.from_state, row.to_state)

        # Dev.44 item 254: feed the same learned-level / step-sigma noise floor
        # the per-device records read uses, so /events/{id} and
        # /devices/{id}/records tell one story for the same stored row.
        member_sigmas: dict[str, float] = {}
        group_sigmas = getattr(evidence, "group_member_sigmas", None)
        if callable(group_sigmas):
            try:
                latest_sigmas = group_sigmas(latest.group_id)
                if isinstance(latest_sigmas, dict):
                    member_sigmas = {
                        str(key): float(value)
                        for key, value in latest_sigmas.items()
                        if isinstance(value, (int, float)) and not isinstance(value, bool)
                    }
            except Exception:  # noqa: BLE001 - optional noise context
                member_sigmas = {}
        known_level = getattr(evidence, "known_on_level_w", None)

        def _known_levels(record: EventInferenceRecord) -> dict[str, float]:
            if not callable(known_level):
                return {}
            levels: dict[str, float] = {}
            for estimate in record.result.device_estimates:
                subject = estimate.subject_id
                if subject in levels:
                    continue
                try:
                    value = known_level(subject)
                except Exception:  # noqa: BLE001 - optional noise context
                    value = None
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    levels[subject] = float(value)
            return levels

        record_dicts = [
            reinterpret_record_dict(
                record.model_dump(mode="json"),
                ha_states=ha_states,
                known_levels_w=_known_levels(record),
                step_sigmas_w=member_sigmas,
            )
            for record in records
        ]
        latest_result = record_dicts[-1].get("result") if record_dicts else None
        basis = _confirmed_basis(latest, evidence_lookup, latest_result)
        # Dev.53 (E5): the basis is what the newest confirmed revision
        # concluded; never stamp it on earlier detected/provisional records
        # (they keep their own revision's result untouched).
        if (
            basis is not None
            and isinstance(latest_result, dict)
            and str(latest_result.get("status") or "").strip().lower() == "confirmed"
        ):
            latest_result["confirmed_basis"] = basis
        evidence_rows, window_end_clamped = _clamp_window_rows(latest, evidence_rows)
        state = _confirmation_state(latest, basis)
        return {
            "group_id": latest.group_id,
            "group_revision": latest.revision,
            "status": _plain(latest.status),
            "confirmation_state": state,
            "window_end_clamped": window_end_clamped,
            "versions": latest.versions.model_dump(mode="json"),
            "latest_group": latest.model_dump(mode="json"),
            "revisions": [group.model_dump(mode="json") for group in revisions],
            # Item 204/213/223: a stored negative device point is shown
            # honestly in the read-only trace, matching /devices/{id}/records:
            # the level is unknown/non-negative, an identified measured OFF
            # step keeps its transition fields and ``off_transition_identified``
            # only when the result is a single behavioural subject (a
            # multi-light scene stays ``negative_estimate``, never identified
            # OFF, and a resolved HA ON direction is a sign conflict); the
            # stored record and its signed residual stay untouched.
            "records": record_dicts,
            "confirmed_basis": basis,
            "event_evidence": evidence_rows,
            "ha_events": ha_rows,
            "members": members,
        }

    def v3_samples(
        self,
        reader_id: str | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
        limit: int = 200,
    ) -> dict[str, Any]:
        """Raw reader samples in an optional window, oldest first.

        A missing reader asks across all readers; an unknown reader yields an
        empty list rather than an error.  ``raw_capture`` mirrors the health
        detail so the caller can explain an empty result honestly.
        """
        repos = getattr(self.db, "repos", None)
        samples_repo = getattr(repos, "samples", None) if repos is not None else None
        reader = str(reader_id).strip() if reader_id not in (None, "") else None
        bounded = max(1, min(int(limit), 500))
        rows = (
            samples_repo.readings_window(reader, since, until, bounded)
            if samples_repo is not None
            else []
        )
        raw_days = int(getattr(self.config, "raw_capture_days", 0) or 0)
        return {
            "samples": [row.model_dump(mode="json") for row in rows],
            "count": len(rows),
            "reader_id": reader,
            "since": _iso(since),
            "until": _iso(until),
            "limit": bounded,
            "raw_capture": {"days": raw_days, "enabled": raw_days > 0},
        }


__all__ = ["DebugApiMixin"]

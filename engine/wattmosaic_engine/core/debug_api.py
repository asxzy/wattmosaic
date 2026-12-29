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

from ..contracts import EventGroup, EventGroupStatus, EventInferenceRecord, HAEvent
from ..ingestion.normalize import is_behavioural_state_change
from ..negative_records import reinterpret_record_dict
from ..realtime.grouping import NO_BEHAVIOURAL_CHANGE_REASON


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
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        for group in groups:
            if group.group_id in seen:
                continue
            seen.add(group.group_id)
            group = _reinterpret_legacy_churn(group, lookup)
            if wanted is not None and _plain(group.status) != stored_wanted:
                continue
            out.append(group.model_dump(mode="json"))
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
        latest = _reinterpret_legacy_churn(latest, lookup)
        revisions = [
            _reinterpret_legacy_churn(revision, lookup)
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

        return {
            "group_id": latest.group_id,
            "group_revision": latest.revision,
            "status": _plain(latest.status),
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
            "records": [
                reinterpret_record_dict(
                    record.model_dump(mode="json"),
                    ha_states=ha_states,
                    known_levels_w=_known_levels(record),
                    step_sigmas_w=member_sigmas,
                )
                for record in records
            ],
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

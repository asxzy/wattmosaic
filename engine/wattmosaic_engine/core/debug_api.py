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

from datetime import datetime
from typing import Any

from ..contracts import EventGroupStatus, EventInferenceRecord


def _plain(value: Any) -> Any:
    """Render an enum to its value without importing a storage helper."""
    return getattr(value, "value", value)


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat()


class DebugApiMixin:
    """Event-trace and raw-sample reads for the Debug panel view."""

    def v3_events(
        self, status: EventGroupStatus | str | None = None, since: datetime | None = None
    ) -> list[dict[str, Any]]:
        """Latest revision of every event group, newest first.

        Only the newest stored revision of a group is returned (revisions are
        immutable history; the live state is the latest one), and ``status``
        filters on that latest revision's status rather than on a superseded
        revision.  Both filters are applied by SQL over one row per group
        (:meth:`EvidenceRepository.latest_groups`), so the 200-group bound
        counts groups -- not rows -- and a ``status`` filter still reaches
        older groups behind newer revisions of other groups.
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
        if callable(reader):
            groups = reader(since=since, status=wanted, limit=200)
        else:  # pragma: no cover - a facade without the per-group read
            groups = evidence.groups(since=since, limit=1000)
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        for group in groups:
            if group.group_id in seen:
                continue
            seen.add(group.group_id)
            if wanted is not None and _plain(group.status) != _plain(wanted):
                continue
            out.append(group.model_dump(mode="json"))
            if len(out) >= 200:
                break
        return out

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

        revisions = evidence.group_revisions(group_id)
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
        getter = getattr(self, "ha_event_record", None)
        for event_id in ha_event_ids:
            if not callable(getter):
                break
            row = getter(event_id)
            if row is not None:
                ha_rows.append(row.model_dump(mode="json"))

        return {
            "group_id": latest.group_id,
            "group_revision": latest.revision,
            "status": _plain(latest.status),
            "versions": latest.versions.model_dump(mode="json"),
            "latest_group": latest.model_dump(mode="json"),
            "revisions": [group.model_dump(mode="json") for group in revisions],
            "records": [record.model_dump(mode="json") for record in records],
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

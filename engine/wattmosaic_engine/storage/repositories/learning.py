"""Learning samples and deterministic v3 learning observations.

The legacy ``learning_samples`` table keeps the collector's behaviour.  Migration
18 (S18) adds ``learning_observations`` (L4): device-attributed observations with
content-derived ids, written idempotently by :meth:`put_observation`.  A subject
is *dirty* when it has a confirmed observation newer than its active version's
evidence (the moment that version was fitted), which is how the background
learner (L6) re-derives its work queue without hidden in-memory state.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from ...contracts import LearningObservation
from ..repositories import Repository, enum_value, iso


class LearningRepository(Repository):
    # -- v3 learning observations (S18) ---------------------------------- #
    def put_observation(self, observation: LearningObservation) -> bool:
        """Insert an observation idempotently by its deterministic id.

        Returns ``True`` when a row was written and ``False`` when the id was
        already present (a replay of the same event is a true no-op).  A plain
        ``INSERT`` -- never ``INSERT OR REPLACE`` -- keeps an existing row and
        its status intact.
        """
        ref = observation.event_group_ref
        with self._lock:
            cursor = self._conn.execute(
                """INSERT OR IGNORE INTO learning_observations(
                    observation_id, subject_kind, subject_id, endpoint_id,
                    event_group_ref_json, transition, attributes_json, delta_w,
                    level_w, status, rejection_reason, identifiability, basis, created_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    observation.observation_id,
                    observation.subject_kind,
                    observation.subject_id,
                    observation.endpoint_id,
                    json.dumps(ref.model_dump(mode="json"), sort_keys=True),
                    observation.transition,
                    json.dumps(observation.attributes, sort_keys=True, default=str),
                    observation.delta_w,
                    observation.level_w,
                    observation.status,
                    observation.rejection_reason,
                    enum_value(observation.identifiability),
                    enum_value(observation.basis),
                    iso(observation.created_at),
                ),
            )
            return cursor.rowcount > 0

    def observation_by_id(self, observation_id: str) -> dict[str, Any] | None:
        """One observation row by its deterministic id, or ``None``.

        This is the fast-path lookup the learning worker's ``submit`` uses to
        map a confirmed observation id onto its subject without scanning the
        table.  The two ``*_json`` columns are decoded exactly as
        :meth:`observations` decodes them, so both readers hand the worker the
        same shape and the worker's contract coercion has one case to handle.
        """
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM learning_observations WHERE observation_id=?",
                (str(observation_id),),
            ).fetchone()
        if row is None:
            return None
        out = dict(row)
        out["event_group_ref"] = json.loads(out["event_group_ref_json"])
        out["attributes"] = json.loads(out["attributes_json"])
        return out

    def observations(
        self,
        subject_id: str,
        status: str | None = None,
        since: datetime | None = None,
    ) -> list[dict[str, Any]]:
        """A subject's observations, oldest first, optionally status/time filtered."""
        q = "SELECT * FROM learning_observations WHERE subject_id=?"
        params: list[Any] = [subject_id]
        if status is not None:
            q += " AND status=?"
            params.append(status)
        if since is not None:
            q += " AND created_at>=?"
            params.append(iso(since))
        q += " ORDER BY created_at ASC, observation_id ASC"
        with self._lock:
            rows = self._conn.execute(q, params).fetchall()
        out = [dict(row) for row in rows]
        for row in out:
            row["event_group_ref"] = json.loads(row["event_group_ref_json"])
            row["attributes"] = json.loads(row["attributes_json"])
        return out

    def persisted_summary(self) -> dict[str, Any] | None:
        """Aggregate the persisted learning observations for honest status.

        Returns ``None`` when the table cannot be read (a missing table, a
        closed database or any SQL error).  ``None`` means *unavailable* — a
        caller must report it as such and never fabricate zero.  An empty table
        is available with every total zero and ``newest_observation_at=None``.

        ``total``/``confirmed``/``rejected``/``provisional`` count persisted
        rows by outcome.  ``group_only`` counts confirmed rows kept only as
        group evidence (never trainable), so ``trainable_confirmed`` is the
        confirmed device-observation count the learner can train on.  Rejection
        reasons tally only ``rejected`` rows; a missing reason is labelled
        ``rejected_no_reason`` so the tally still sums.
        """
        try:
            with self._lock:
                rows = self._conn.execute(
                    """SELECT status, rejection_reason, attributes_json, created_at
                       FROM learning_observations"""
                ).fetchall()
        except Exception:  # noqa: BLE001 - unavailable is None, never zero
            return None

        total = confirmed = rejected = provisional = group_only = 0
        newest: str | None = None
        reasons: dict[str, int] = {}
        for row in rows:
            total += 1
            status = str(row["status"] or "").strip().lower()
            if status == "confirmed":
                confirmed += 1
            elif status == "rejected":
                rejected += 1
            elif status == "provisional":
                provisional += 1
            if status == "rejected":
                raw = row["rejection_reason"]
                label = str(raw).strip().lower() if raw is not None else ""
                label = label or "rejected_no_reason"
                reasons[label] = reasons.get(label, 0) + 1
            is_group = False
            try:
                attrs = json.loads(row["attributes_json"] or "{}")
                is_group = bool(attrs.get("group_only")) if isinstance(attrs, dict) else False
            except (TypeError, ValueError):
                is_group = False
            if status == "confirmed" and is_group:
                group_only += 1
            stamp = row["created_at"]
            if stamp is not None:
                text = str(stamp)
                if newest is None or text > newest:
                    newest = text

        ordered = dict(sorted(reasons.items(), key=lambda item: (-item[1], item[0])))
        dominant: str | None = None
        dominant_count = 0
        if ordered:
            dominant, dominant_count = next(iter(ordered.items()))
        return {
            "available": True,
            "reason": None,
            "total": total,
            "confirmed": confirmed,
            "trainable_confirmed": max(0, confirmed - group_only),
            "rejected": rejected,
            "provisional": provisional,
            "group_only": group_only,
            "rejection_reasons": ordered,
            "dominant_rejection_reason": dominant,
            "dominant_rejection_count": dominant_count,
            "newest_observation_at": newest,
        }

    def promotion_readiness(self, *, required_events: int) -> dict[str, Any] | None:
        """Per-subject confirmed independent-event readiness for promotion.

        DEC-32 requires ``required_events`` independent confirmed events (counted
        by event-group id, never by sample) before a candidate model version may
        be promoted.  This read-only aggregate lets status/diagnostics explain
        why a subject with confirmed observations still has no model version.
        Returns ``None`` when the table cannot be read (unavailable, never a
        fabricated zero).
        """
        required = max(1, int(required_events))
        try:
            with self._lock:
                rows = self._conn.execute(
                    """SELECT subject_kind, subject_id, event_group_ref_json,
                              attributes_json
                       FROM learning_observations
                       WHERE status='confirmed'"""
                ).fetchall()
                events = self._conn.execute(
                    """SELECT v.subject_id, v.version_id, e.event, e.at, e.id
                       FROM power_model_events e
                       JOIN power_model_versions_v3 v ON v.version_id=e.version_id
                       ORDER BY e.at ASC, e.id ASC"""
                ).fetchall()
        except Exception:  # noqa: BLE001 - unavailable is None, never zero
            return None

        last_event: dict[str, Any] = {}
        for event in events:
            last_event[event["version_id"]] = event
        active_subjects: set[str] = set()
        for event in events:
            if last_event[event["version_id"]]["event"] == "activated":
                active_subjects.add(str(event["subject_id"]))

        grouped: dict[tuple[str, str], dict[str, Any]] = {}
        for row in rows:
            try:
                attrs = json.loads(row["attributes_json"] or "{}")
            except (TypeError, ValueError):
                attrs = {}
            if isinstance(attrs, dict) and bool(attrs.get("group_only")):
                continue
            key = (str(row["subject_kind"]), str(row["subject_id"]))
            entry = grouped.setdefault(
                key,
                {"confirmed_observations": 0, "groups": set()},
            )
            entry["confirmed_observations"] += 1
            try:
                ref = json.loads(row["event_group_ref_json"] or "{}")
            except (TypeError, ValueError):
                ref = {}
            group_id = str(ref.get("id") or "") if isinstance(ref, dict) else ""
            if group_id:
                entry["groups"].add(group_id)

        subjects: list[dict[str, Any]] = []
        for (kind, subject_id), entry in grouped.items():
            independent = len(entry["groups"])
            remaining = max(0, required - independent)
            ready = independent >= required
            has_model = subject_id in active_subjects
            reason = (
                "ready"
                if ready
                else f"insufficient_independent_events:{independent}<{required}"
            )
            subjects.append(
                {
                    "subject_kind": kind,
                    "subject_id": subject_id,
                    "confirmed_observations": entry["confirmed_observations"],
                    "independent_events": independent,
                    "required_events": required,
                    "remaining_events": remaining,
                    "ready": ready,
                    "has_active_model": has_model,
                    "reason": reason,
                }
            )
        subjects.sort(
            key=lambda s: (
                -min(int(s["independent_events"]), required),
                str(s["subject_id"]),
            )
        )
        awaiting = sum(
            1 for s in subjects if not s["has_active_model"] and not s["ready"]
        )
        ready_count = sum(1 for s in subjects if s["ready"])
        return {
            "available": True,
            "reason": None,
            "required_events": required,
            "subjects": subjects,
            "awaiting_count": awaiting,
            "ready_count": ready_count,
        }

    def dirty_subjects(self) -> list[tuple[str, str]]:
        """Subjects with a confirmed observation newer than their active version.

        "Newer" means later than the ``created_at`` of the subject's active
        version (the evidence cutoff).  A subject with no active version is dirty
        when it has any confirmed observation.  The active version is derived
        from the event log exactly as :meth:`.models.ModelsRepository.active_version`
        does -- last event ``activated``, with ``superseded``/``rolled_back``
        removing eligibility -- so the two never disagree.  The result is ordered
        and deduplicated so the learner's queue is deterministic.
        """
        with self._lock:
            # Latest confirmed observation per subject.
            obs = self._conn.execute(
                """SELECT subject_kind, subject_id, MAX(created_at) AS latest
                   FROM learning_observations
                   WHERE status='confirmed'
                     AND COALESCE(
                         CASE WHEN json_valid(attributes_json)
                              THEN json_extract(attributes_json, '$.group_only')
                         END, 0) <> 1
                   GROUP BY subject_kind, subject_id"""
            ).fetchall()
            if not obs:
                return []
            # Every event joined to its version, in log order.  Derive, per
            # subject, the creation instant of the single active version.
            events = self._conn.execute(
                """SELECT v.subject_id, v.version_id, v.created_at AS version_created,
                          e.event, e.at, e.id
                   FROM power_model_events e
                   JOIN power_model_versions_v3 v ON v.version_id=e.version_id
                   ORDER BY e.at ASC, e.id ASC"""
            ).fetchall()

        # version_id -> last event, and subject -> active (at, created_at).
        last_event: dict[str, Any] = {}
        for event in events:
            last_event[event["version_id"]] = event
        active: dict[str, tuple[str, str]] = {}
        for event in events:
            if last_event[event["version_id"]]["event"] != "activated":
                continue
            key = str(event["subject_id"])
            candidate = (str(event["at"]), str(event["version_created"]))
            if key not in active or candidate[0] > active[key][0]:
                active[key] = candidate

        dirty: set[tuple[str, str]] = set()
        for row in obs:
            subject = (str(row["subject_kind"]), str(row["subject_id"]))
            active_info = active.get(str(row["subject_id"]))
            if active_info is None or str(row["latest"]) > active_info[1]:
                dirty.add(subject)
        return sorted(dirty)


__all__ = ["LearningRepository"]

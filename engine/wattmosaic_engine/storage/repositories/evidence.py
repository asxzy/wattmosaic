"""Immutable event evidence, event-group revisions and inference records.

The storage half of HB §6/§12 (migration 16).  Three invariants shape this DAO:

* **Evidence is immutable.**  :meth:`put_evidence` is a plain ``INSERT``; a
  second insert with the same ``evidence_id`` raises ``sqlite3.IntegrityError``
  rather than updating the row.  A revision is a *new* record with a new id.
* **Groups are immutable per revision.**  ``event_groups`` is keyed by
  ``(group_id, revision)``; :meth:`put_group_revision` refuses to overwrite an
  existing revision, and :meth:`latest_group` reads the highest one.
* **Interpretations are versioned.**  :meth:`put_record` appends an
  ``EventInferenceRecord``; every read path rebuilds the contract model, so the
  revision-chain validator (``revision == 1`` iff ``previous_record_id is None``)
  holds on read as well as on construction.

:meth:`history_rows_for_identifiability` is the query I4 consumes: one row per
independent FINAL event group, with the historical reader deltas for the
requested subjects already projected onto a stable column order.
"""

from __future__ import annotations

import json
import math
import sqlite3
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import datetime
from typing import Any

from ...contracts import (
    EventEvidence,
    EventGroup,
    EventGroupStatus,
    EventInferenceRecord,
    JointInferenceResult,
    QualityFlag,
    ReaderDelta,
    SubEvent,
    VersionTriple,
)
from ...negative_records import is_scene_estimates, reinterpret_estimate_dict
from ..payload import decode_payload, encode_if_worthwhile
from ..repositories import Repository, as_utc, enum_value, iso
from .inference import repair_point_bounds


def _device_estimates_of(result_json: Any) -> list[Any]:
    """Raw ``device_estimates`` entries without materialising the full result."""
    try:
        payload = json.loads(result_json)
    except (TypeError, ValueError):
        return []
    if not isinstance(payload, dict):
        return []
    estimates = payload.get("device_estimates")
    return estimates if isinstance(estimates, list) else []


def _positive(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    out = float(value)
    if out != out or out in (float("inf"), float("-inf")) or out <= 0.0:
        return None
    return out


def spec_on_level_w(spec: Any) -> float | None:
    """The learned/known ON wattage of a decoded power-model spec, or ``None``.

    Dev.44 item 254 noise floor: reads the active version's spec only (never a
    candidate/rejected version, DEC-31).  ``None`` means unknown, never 0.
    """
    if spec is None:
        return None
    kind = str(getattr(spec, "kind", "") or "").lower()
    if kind == "fixed":
        levels = getattr(spec, "levels", None) or {}
        for key, stat in levels.items():
            name = str(getattr(key, "value", key) or "").lower()
            if name == "active":
                level = _positive(getattr(stat, "median_w", None))
                if level is not None:
                    return level
        fixed_levels = [
            value
            for stat in levels.values()
            if (value := _positive(getattr(stat, "median_w", None))) is not None
        ]
        return max(fixed_levels) if fixed_levels else None
    if kind == "dynamic":
        dynamic_levels = [
            value
            for stat in (getattr(spec, "states", None) or {}).values()
            if (value := _positive(getattr(stat, "median_w", None))) is not None
        ]
        return max(dynamic_levels) if dynamic_levels else None
    if kind == "adjustable":
        knots = [
            value
            for raw in (getattr(spec, "knots_w", None) or [])
            if (value := _positive(raw)) is not None
        ]
        return max(knots) if knots else None
    if kind == "response_kernel":
        amplitudes: list[float] = []
        for phases in (getattr(spec, "by_transition", None) or {}).values():
            for phase in phases or ():
                amplitude = getattr(phase, "amplitude_w", None)
                value = _positive(getattr(amplitude, "median_w", None))
                if value is not None:
                    amplitudes.append(value)
        return max(amplitudes) if amplitudes else None
    return None


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    try:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
    except sqlite3.Error:
        return False
    return row is not None


def _row_is_confirmed_numeric(row: sqlite3.Row, subject: str) -> bool:
    """Whether a stored record row holds a confirmed non-negative numeric point.

    Mirrors the read layer's confirmed-estimate rules (confirmed record, finite
    point >= 0, estimated/measured, identifiable, no unavailable reason,
    direct_reading for measured, not provisional) without building the full
    read entry.
    """
    try:
        payload = json.loads(row["result_json"])
    except (TypeError, ValueError):
        return False
    if not isinstance(payload, dict):
        return False
    if str(payload.get("status") or "").lower() != "confirmed":
        return False
    estimates = payload.get("device_estimates")
    if not isinstance(estimates, list):
        return False
    for estimate in estimates:
        if not isinstance(estimate, dict) or estimate.get("subject_id") != subject:
            continue
        if estimate.get("provisional"):
            return False
        status = str(estimate.get("status") or "").lower()
        if status not in ("estimated", "measured"):
            continue
        point = estimate.get("point_w")
        if isinstance(point, bool) or not isinstance(point, (int, float)):
            continue
        if not math.isfinite(float(point)) or float(point) < 0.0:
            continue
        if str(estimate.get("identifiability") or "").lower() != "identifiable":
            continue
        reason = estimate.get("unavailable_reason")
        if isinstance(reason, str) and reason:
            continue
        if status == "measured" and str(estimate.get("method") or "").lower() != "direct_reading":
            continue
        return True
    return False


def _record_subjects(result: Any) -> list[str]:
    """Distinct non-empty text ``subject_id`` values in a result's estimates."""
    subjects: list[str] = []
    seen: set[str] = set()
    for estimate in getattr(result, "device_estimates", ()) or ():
        subject = getattr(estimate, "subject_id", None)
        if not isinstance(subject, str) or not subject:
            continue
        if subject not in seen:
            seen.add(subject)
            subjects.append(subject)
    return subjects


def _matching_rows(
    cursor: sqlite3.Cursor, subject: str, limit: int
) -> Iterator[sqlite3.Row]:
    """Yield up to ``limit`` rows whose result names ``subject`` (no JSON1)."""
    matched = 0
    for row in cursor:
        if any(
            isinstance(est, dict) and est.get("subject_id") == subject
            for est in _device_estimates_of(row["result_json"])
        ):
            yield row
            matched += 1
            if matched >= limit:
                break


class EvidenceRepository(Repository):
    # -- event evidence --------------------------------------------------- #
    def put_evidence(
        self, evidence: EventEvidence, *, supersedes_evidence_id: str | None = None
    ) -> None:
        """Append one immutable evidence record.  A colliding id raises.

        There is deliberately no ``ON CONFLICT`` clause: silently replacing an
        evidence row would break replay after raw samples expire (DEC-30).

        ``supersedes_evidence_id`` persists the link P4 carries only in the
        in-memory ``EvidenceBatch.metadata`` (migration 21).  A consumer hands it
        in from ``batch.supersedes``; the immutable contract record itself is
        never given a metadata field.  An absent link is stored as ``NULL``.
        """
        samples = [[iso(at), None if value is None else float(value)] for at, value in evidence.samples]
        flags = [enum_value(flag) for flag in evidence.quality_flags]
        encoded_samples, _ = encode_if_worthwhile(json.dumps(samples, default=str))
        with self._lock:
            self._conn.execute(
                """INSERT INTO event_evidence(evidence_id, reader_id, measurement_event_id,
                window_start, window_end, samples_json, baseline_w, sigma_w, delta_w,
                quality_flags_json, topology_version_id, finalized, supersedes_evidence_id)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    evidence.evidence_id,
                    evidence.reader_id,
                    evidence.measurement_event_id,
                    iso(evidence.window_start),
                    iso(evidence.window_end),
                    encoded_samples,
                    evidence.baseline_w,
                    evidence.sigma_w,
                    float(evidence.delta_w),
                    json.dumps(flags),
                    evidence.topology_version_id,
                    int(bool(evidence.finalized)),
                    None if supersedes_evidence_id is None else str(supersedes_evidence_id),
                ),
            )

    def _evidence_columns(self) -> set[str]:
        """Column names of ``event_evidence`` (a pre-v026 DB has no ``revision``).

        Read once per schema generation: ``PRAGMA table_info`` walks the table's
        definition and this runs on every window write (Z8 revises one row per
        post-sample).  A reset re-migrates to the current schema, so the memo is
        keyed on the reset generation as well.
        """
        key = (int(getattr(self.db, "schema_version", 0) or 0), self._reset_generation())
        cached = getattr(self, "_columns_memo", None)
        if cached is not None and cached[0] == key:
            return cached[1]
        columns = {
            str(row[1])
            for row in self._conn.execute("PRAGMA table_info(event_evidence)").fetchall()
        }
        self._columns_memo = (key, columns)
        return columns

    def _reset_generation(self) -> int:
        return int(getattr(self.db, "_reset_generation", 0))

    @staticmethod
    def _evidence_values(evidence: EventEvidence) -> tuple[Any, ...]:
        # DEC-30/REQ-103: compress the at-rest samples payload when it pays;
        # ``decode_payload`` reads both this form and a legacy plain-JSON row.
        samples_json, _ = encode_if_worthwhile(
            json.dumps(
                [[iso(at), None if value is None else float(value)] for at, value in evidence.samples],
                default=str,
            )
        )
        return (
            evidence.evidence_id,
            evidence.reader_id,
            evidence.measurement_event_id,
            iso(evidence.window_start),
            iso(evidence.window_end),
            samples_json,
            evidence.baseline_w,
            evidence.sigma_w,
            float(evidence.delta_w),
            json.dumps([enum_value(flag) for flag in evidence.quality_flags]),
            evidence.topology_version_id,
            int(bool(evidence.finalized)),
        )

    #: The columns written by :meth:`put_evidence` / :meth:`upsert_evidence`.
    _EVIDENCE_BASE_COLUMNS: tuple[str, ...] = (
        "evidence_id",
        "reader_id",
        "measurement_event_id",
        "window_start",
        "window_end",
        "samples_json",
        "baseline_w",
        "sigma_w",
        "delta_w",
        "quality_flags_json",
        "topology_version_id",
        "finalized",
    )

    def upsert_evidence(self, evidence: EventEvidence) -> bool:
        """Revise the one live evidence row for this event/reader in place.

        Z8: a growing window must not append a new row per post-sample (that was
        the ~98-rows/event growth defect).  The row is keyed by its deterministic
        ``evidence_id`` -- one per ``(measurement_event_id, reader_id)`` -- so a
        repeat write updates the *same* row (samples_json replaced, not appended
        to) and bumps ``revision``.  Returns ``True`` when a row was inserted,
        ``False`` when an existing row was revised.  ``supersedes_evidence_id``
        is never touched here: it belongs only to late-data revisions.
        """
        with self._lock:
            # Every row written for a closed group is clamped to that group's
            # closed_at -- finalized or not.  A late unfinalized revise used to
            # push an onset-derived window_end past closed_at (dev.52 F3).
            cap = self._closed_group_cap(evidence.evidence_id)
            if cap is not None and evidence.window_end > cap:
                evidence = evidence.model_copy(update={"window_end": cap})
            columns = self._evidence_columns()
            names: list[str] = list(self._EVIDENCE_BASE_COLUMNS)
            values = list(self._evidence_values(evidence))
            if "supersedes_evidence_id" in columns:
                names.append("supersedes_evidence_id")
                values.append(None)
            has_revision = "revision" in columns
            if has_revision:
                names.append("revision")
                values.append(0)
            placeholders = ", ".join("?" for _ in names)
            updates = ", ".join(f"{name}=excluded.{name}" for name in names if name != "evidence_id")
            if "finalized" in names:
                # A finalized row is never demoted back to provisional by a
                # late in-place revise, and its clamped window_end (<= group
                # closed_at) is not pushed back out by a stale open-window
                # copy (dev.51 F3).
                updates = updates.replace(
                    "finalized=excluded.finalized",
                    "finalized=CASE WHEN finalized=1 OR excluded.finalized=1 THEN 1 ELSE 0 END",
                ).replace(
                    "window_end=excluded.window_end",
                    "window_end=CASE WHEN finalized=1 THEN window_end ELSE excluded.window_end END",
                )
            else:
                # Pre-finalized schema: still never extend a clamped window_end.
                updates = updates.replace(
                    "window_end=excluded.window_end",
                    "window_end=CASE WHEN window_end < excluded.window_end "
                    "THEN window_end ELSE excluded.window_end END",
                )
            if has_revision:
                updates += ", revision=revision+1"
            # ``RETURNING revision`` makes insert-vs-revise a single statement
            # instead of an INSERT plus a follow-up SELECT on the same row.
            if has_revision:
                row = self._conn.execute(
                    f"INSERT INTO event_evidence({', '.join(names)}) VALUES({placeholders}) "
                    f"ON CONFLICT(evidence_id) DO UPDATE SET {updates} RETURNING revision",
                    tuple(values),
                ).fetchone()
                return row is not None and int(row[0]) == 0
            self._conn.execute(
                f"INSERT INTO event_evidence({', '.join(names)}) VALUES({placeholders}) "
                f"ON CONFLICT(evidence_id) DO UPDATE SET {updates}",
                tuple(values),
            )
            # No counter on a pre-v026 schema: ``changes()`` is 1 for both
            # paths, so a row this call did not create is indistinguishable
            # from one it did.  Report "revised" for an existing row.
            return False

    def _closed_group_cap(self, evidence_id: str) -> datetime | None:
        """Earliest ``closed_at`` of any closed group citing ``evidence_id``.

        The reader-delta evidence ref is recorded as an ``event_evidence``
        member row, so the lookup is a keyed join; a pre-existing row with no
        member entry returns ``None`` (nothing to clamp against).
        """
        try:
            row = self._conn.execute(
                "SELECT MIN(g.closed_at) FROM event_groups g "
                "JOIN event_group_members m ON m.group_id = g.group_id "
                "AND m.revision = g.revision "
                "WHERE m.subject_id=? AND g.closed_at IS NOT NULL",
                (str(evidence_id),),
            ).fetchone()
        except Exception:  # noqa: BLE001 - an old schema without members
            return None
        if row is None or row[0] is None:
            return None
        try:
            return as_utc(row[0])
        except Exception:  # noqa: BLE001 - malformed row is not a cap
            return None

    def clear_evidence_samples(self, evidence_id: str) -> int:
        """Reduce a superseded row's ``samples_json`` to a bounded summary.

        DEC-30 keeps the immutable summary (Δ, baseline, σ, quality) but not a
        duplicate of the raw window samples.  When a late-data revision is
        written, the predecessor keeps its audit row and its provenance link
        while its samples are thinned to the first and last points.  Returns the
        number of points dropped.  Idempotent (thinning an already-thin payload
        drops nothing).
        """
        from ..tiers import _thin_samples  # local import: avoids a module cycle

        with self._lock:
            row = self._conn.execute(
                "SELECT samples_json FROM event_evidence WHERE evidence_id=?", (str(evidence_id),)
            ).fetchone()
            if row is None:
                return 0
            kept, dropped = _thin_samples(row[0])
            if dropped:
                stored, _ = encode_if_worthwhile(json.dumps(kept, default=str))
                self._conn.execute(
                    "UPDATE event_evidence SET samples_json=? WHERE evidence_id=?",
                    (stored, str(evidence_id)),
                )
            return int(dropped)

    def finalize_evidence(self, evidence: EventEvidence) -> EventEvidence:
        """Mark the one live evidence row FINAL (in place, no new row).

        The window closes as CONFIRMED/UNRESOLVED; the single live row is updated
        to ``finalized=1`` so retention can treat it as durable evidence.  If no
        post-sample ever arrived (so the row was never inserted), the same
        deterministic id is inserted as FINAL.  Either way exactly one row exists
        for the event/reader after close.
        """
        # Update the stored row in place so its accumulated samples and revision
        # are preserved; the in-memory copy in ``evidence`` may be stale.  If no
        # post-sample ever arrived the row does not exist yet -- insert FINAL.
        with self._lock:
            # Persist the (possibly clamped) window_end together with the FINAL
            # flag: the open window wrote onset+post_s, which can lie past the
            # group's closed_at (dev.51 F3).
            cur = self._conn.execute(
                "UPDATE event_evidence SET finalized=1, "
                "window_end=CASE WHEN window_end < ? THEN window_end ELSE ? END "
                "WHERE evidence_id=?",
                (iso(evidence.window_end), iso(evidence.window_end), evidence.evidence_id),
            )
            inserted = cur.rowcount == 0
        if inserted:
            self.upsert_evidence(evidence.model_copy(update={"finalized": True}))
        return self.evidence(evidence.evidence_id)

    @staticmethod
    def evidence_from_row(row: sqlite3.Row | dict[str, Any]) -> EventEvidence:
        data = dict(row)
        # ``supersedes_evidence_id`` is provenance, not a contract field: the K02
        # model forbids extra fields, so it is read through ``supersedes_evidence_id``
        # below rather than passed to the model constructor.
        data.pop("supersedes_evidence_id", None)
        # ``revision`` is the Z8 in-place revision counter, not a contract field.
        data.pop("revision", None)
        samples = [
            (as_utc(at), None if value is None else float(value))
            for at, value in (decode_payload(data.pop("samples_json")) or [])
        ]
        data["samples"] = samples
        data["quality_flags"] = [QualityFlag(f) for f in json.loads(data.pop("quality_flags_json") or "[]")]
        data["finalized"] = bool(data["finalized"])
        return EventEvidence(**data)

    def evidence(self, evidence_id: str) -> EventEvidence | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM event_evidence WHERE evidence_id=?", (str(evidence_id),)
            ).fetchone()
        return None if row is None else self.evidence_from_row(row)

    def evidence_for_event(self, measurement_event_id: str) -> list[EventEvidence]:
        """All evidence revisions for one detected reader change, oldest window first."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM event_evidence WHERE measurement_event_id=? "
                "ORDER BY window_start, evidence_id",
                (measurement_event_id,),
            ).fetchall()
        return [self.evidence_from_row(row) for row in rows]

    # -- supersession provenance (migration 21) ---------------------------- #
    def supersedes_evidence_id(self, evidence_id: str) -> str | None:
        """The immutable revision this record supersedes, or ``None``."""
        with self._lock:
            row = self._conn.execute(
                "SELECT supersedes_evidence_id FROM event_evidence WHERE evidence_id=?",
                (str(evidence_id),),
            ).fetchone()
        return None if row is None or row[0] is None else str(row[0])

    def referencing_evidence_ids(self, evidence_id: str) -> tuple[str, ...]:
        """Ids of records that still reference ``evidence_id`` as superseded."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT evidence_id FROM event_evidence WHERE supersedes_evidence_id=? "
                "ORDER BY evidence_id",
                (str(evidence_id),),
            ).fetchall()
        return tuple(str(row[0]) for row in rows)

    # -- event groups ----------------------------------------------------- #
    @staticmethod
    def _group_row(group: EventGroup) -> tuple[Any, ...]:
        return (
            group.group_id,
            group.revision,
            enum_value(group.status),
            iso(group.opened_at),
            iso(group.closed_at),
            json.dumps([s.model_dump(mode="json") for s in group.sub_events], default=str),
            json.dumps([d.model_dump(mode="json") for d in group.reader_deltas], default=str),
            json.dumps(list(group.grouping_reasons)),
            json.dumps(group.versions.model_dump(mode="json"), default=str),
        )

    @staticmethod
    def group_from_row(row: sqlite3.Row | dict[str, Any]) -> EventGroup:
        data = dict(row)
        data["status"] = EventGroupStatus(data["status"])
        data["opened_at"] = as_utc(data["opened_at"])
        data["closed_at"] = as_utc(data["closed_at"]) if data["closed_at"] else None
        data["sub_events"] = [SubEvent(**s) for s in json.loads(data.pop("sub_events_json") or "[]")]
        data["reader_deltas"] = [
            ReaderDelta(**d) for d in json.loads(data.pop("reader_deltas_json") or "[]")
        ]
        data["grouping_reasons"] = json.loads(data.pop("grouping_reasons_json") or "[]")
        data["versions"] = VersionTriple(**json.loads(data.pop("versions_json") or "{}"))
        return EventGroup(**data)

    def put_group_revision(self, group: EventGroup) -> None:
        """Append one group revision.  A duplicate ``(group_id, revision)`` raises."""
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                self._conn.execute(
                    """INSERT INTO event_groups(group_id, revision, status, opened_at, closed_at,
                    sub_events_json, reader_deltas_json, grouping_reasons_json, versions_json)
                    VALUES(?,?,?,?,?,?,?,?,?)""",
                    self._group_row(group),
                )
                for delta in group.reader_deltas:
                    if delta.evidence_ref is not None and delta.evidence_ref.kind == "event_evidence":
                        subject = delta.evidence_ref.id
                    else:
                        subject = delta.reader_id
                    self._conn.execute(
                        """INSERT OR IGNORE INTO event_group_members(group_id, revision,
                        subject_kind, subject_id, delta_w, sigma_w, reader_id)
                        VALUES(?,?,?,?,?,?,?)""",
                        (
                            group.group_id,
                            group.revision,
                            "reader",
                            subject,
                            delta.delta_w,
                            delta.sigma_w,
                            delta.reader_id,
                        ),
                    )
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    def has_group_revision(self, group_id: str, revision: int) -> bool:
        """Whether ``(group_id, revision)`` is already stored.

        Group ids are content-derived (a hash of the member sub-event ids), so a
        restarted engine that replays HA states or backfills history re-derives
        groups it stored before.  P5 asks this before appending a revision so a
        replay adopts the stored row instead of violating the primary key.
        """
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM event_groups WHERE group_id=? AND revision=? LIMIT 1",
                (str(group_id), int(revision)),
            ).fetchone()
        return row is not None

    def update_group_lifecycle(self, group: EventGroup) -> None:
        """Record a lifecycle transition of an already-stored revision.

        The lifecycle columns (``status``, ``closed_at``, ``grouping_reasons``)
        move together: the close reason (e.g. ``no_behavioural_state_change``
        on an UNRESOLVED churn close) is decided when the lifecycle settles,
        not when the revision is first written.  A revision's sub-events,
        reader deltas and versions are immutable and a *content* change is
        always a new revision (``put_group_revision``).  Without this, a group
        written at DETECTED/MATCHING stayed so on disk forever, ``closed_at``
        was never set, the close reason was lost, and I4's history query
        (CONFIRMED/REVISED with ``closed_at``) could never see it.
        """
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                self._conn.execute(
                    "UPDATE event_groups SET status=?, closed_at=?, grouping_reasons_json=? "
                    "WHERE group_id=? AND revision=?",
                    (
                        enum_value(group.status),
                        iso(group.closed_at) if group.closed_at is not None else None,
                        json.dumps(list(group.grouping_reasons)),
                        str(group.group_id),
                        int(group.revision),
                    ),
                )
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    def put_group_subjects(
        self,
        group_id: str,
        revision: int,
        members: list[tuple[str, str, float | None, float | None, str | None]],
    ) -> int:
        """Record the subjects that took part in a stored group revision.

        ``members`` are ``(subject_kind, subject_id, delta_w, sigma_w,
        reader_id)``.  The reader evidence rows written by
        :meth:`put_group_revision` stay; these rows are what lets
        :meth:`history_rows_for_identifiability` answer "which subjects did this
        independent event touch" for I4.  Idempotent (``INSERT OR IGNORE``).
        """
        written = 0
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                for kind, subject_id, delta_w, sigma_w, reader_id in members:
                    cur = self._conn.execute(
                        """INSERT OR IGNORE INTO event_group_members(group_id, revision,
                        subject_kind, subject_id, delta_w, sigma_w, reader_id)
                        VALUES(?,?,?,?,?,?,?)""",
                        (str(group_id), int(revision), str(kind), str(subject_id),
                         delta_w, sigma_w, reader_id),
                    )
                    written += cur.rowcount
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise
        return written

    def latest_group(self, group_id: str) -> EventGroup | None:
        """The highest stored revision of ``group_id``, or ``None``."""
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM event_groups WHERE group_id=? ORDER BY revision DESC LIMIT 1",
                (str(group_id),),
            ).fetchone()
        return None if row is None else self.group_from_row(row)

    def group_revision(self, group_id: str, revision: int) -> EventGroup | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM event_groups WHERE group_id=? AND revision=?",
                (str(group_id), int(revision)),
            ).fetchone()
        return None if row is None else self.group_from_row(row)

    def group_revisions(self, group_id: str) -> list[EventGroup]:
        """Every stored revision of one group, oldest revision first."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM event_groups WHERE group_id=? ORDER BY revision",
                (str(group_id),),
            ).fetchall()
        return [self.group_from_row(row) for row in rows]

    def members_for_group(self, group_id: str, revision: int) -> list[dict[str, Any]]:
        """The recorded member rows of one stored group revision.

        Reader rows are written by :meth:`put_group_revision` and subject rows
        by :meth:`put_group_subjects`; both are returned with their
        ``subject_kind`` so a reader can tell them apart without guessing.
        """
        with self._lock:
            rows = self._conn.execute(
                "SELECT subject_kind, subject_id, delta_w, sigma_w, reader_id "
                "FROM event_group_members WHERE group_id=? AND revision=? "
                "ORDER BY subject_kind, subject_id, reader_id",
                (str(group_id), int(revision)),
            ).fetchall()
        return [
            {
                "subject_kind": str(row["subject_kind"]),
                "subject_id": str(row["subject_id"]),
                "delta_w": row["delta_w"],
                "sigma_w": row["sigma_w"],
                "reader_id": row["reader_id"],
            }
            for row in rows
        ]

    def latest_groups(
        self,
        since: datetime | None = None,
        status: EventGroupStatus | str | None = None,
        *,
        limit: int | None = 200,
    ) -> list[EventGroup]:
        """The newest stored revision of each group, newest group first.

        :meth:`groups` returns every stored *row*, so a group with two revisions
        occupies two slots.  A row-based ``LIMIT`` therefore silently drops
        groups (600 groups x 2 revisions returned 500 groups for
        ``limit=1000``), and a status filter applied to that truncated row set
        loses older groups behind newer revisions of other groups.

        Here the ``NOT EXISTS`` anti-join keeps exactly one row per group -- the
        highest revision, sought through the ``(group_id, revision)`` primary
        key -- and ``since``/``status`` are applied in SQL *before* the limit,
        so ``limit`` counts groups rather than rows.  A filtered read therefore
        reaches older groups instead of only the newest revisions.

        Read-only; it decodes at most ``limit`` groups.
        """
        query = (
            "SELECT * FROM event_groups g WHERE NOT EXISTS ("
            "SELECT 1 FROM event_groups newer WHERE newer.group_id = g.group_id "
            "AND newer.revision > g.revision)"
        )
        params: list[Any] = []
        if since is not None:
            query += " AND g.opened_at >= ?"
            params.append(iso(since))
        if status is not None:
            query += " AND g.status = ?"
            params.append(enum_value(status))
        query += " ORDER BY g.opened_at DESC, g.group_id DESC"
        if limit is not None:
            query += " LIMIT ?"
            params.append(int(limit))
        with self._lock:
            rows = self._conn.execute(query, params).fetchall()
        return [self.group_from_row(row) for row in rows]

    def groups(
        self,
        since: datetime | None = None,
        status: EventGroupStatus | str | None = None,
        *,
        limit: int | None = None,
    ) -> list[EventGroup]:
        """Groups, newest first, optionally filtered by opening time and status.

        Every stored revision is a row, so one group can appear several times;
        :meth:`latest_groups` is the per-group read the Debug view uses.
        """
        query = "SELECT * FROM event_groups WHERE 1=1"
        params: list[Any] = []
        if since is not None:
            query += " AND opened_at >= ?"
            params.append(iso(since))
        if status is not None:
            query += " AND status = ?"
            params.append(enum_value(status))
        query += " ORDER BY opened_at DESC, group_id DESC, revision DESC"
        if limit is not None:
            query += " LIMIT ?"
            params.append(int(limit))
        with self._lock:
            rows = self._conn.execute(query, params).fetchall()
        return [self.group_from_row(row) for row in rows]

    # -- inference records ------------------------------------------------ #
    @staticmethod
    def _record_row(record: EventInferenceRecord) -> tuple[Any, ...]:
        result = record.result
        return (
            record.record_id,
            record.event_group_id,
            record.interpretation_revision,
            record.previous_record_id,
            json.dumps(result.model_dump(mode="json"), default=str),
            str(record.reason),
            iso(record.created_at),
        )

    @staticmethod
    def record_from_row(row: sqlite3.Row | dict[str, Any]) -> EventInferenceRecord:
        data = dict(row)
        result_payload = json.loads(data.pop("result_json") or "{}")
        # A MEASURED/IDENTIFIABLE estimate's zero-width bounds lose their trusted
        # flag when dumped to JSON.  Open the shared repair gate while rebuilding
        # the contract object, exactly as the S17 snapshot reader does.
        with repair_point_bounds(result_payload):
            data["result"] = JointInferenceResult(**result_payload)
        data["created_at"] = as_utc(data["created_at"])
        # Rebuilding the model runs its revision-chain validator on read.
        return EventInferenceRecord(**data)

    def put_record(self, record: EventInferenceRecord) -> None:
        """Append one versioned interpretation.  An existing id/revision raises.

        The narrow subject index rows (v036) are written in the same transaction
        so the indexed read path and the record are never out of step, and the
        write generation is bumped after commit so the read-layer confirmed
        estimate/reason caches drop immediately.
        """
        row = self._record_row(record)
        subjects = _record_subjects(record.result)
        # dev.54 gate fix: the BEGIN IMMEDIATE ... COMMIT below runs on the
        # shared connection, so it must hold the same lock as every other
        # repository transaction; otherwise a concurrent user of the
        # connection yields "cannot start a transaction within a transaction"
        # (or sqlite3.DatabaseError: no more rows available).
        with self._lock:
            has_subjects = bool(_table_exists(self._conn, "event_inference_record_subjects"))
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                self._conn.execute(
                    """INSERT INTO event_inference_records(record_id, event_group_id,
                    interpretation_revision, previous_record_id, result_json, reason, created_at)
                    VALUES(?,?,?,?,?,?,?)""",
                    row,
                )
                if has_subjects:
                    self._conn.executemany(
                        "INSERT OR IGNORE INTO event_inference_record_subjects"
                        "(record_id, subject_id, created_at) VALUES(?,?,?)",
                        [
                            (record.record_id, subject, row[6])
                            for subject in subjects
                        ],
                    )
                self._conn.execute("COMMIT")
            except Exception:
                if self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")
                raise
        invalidate = getattr(self.db, "invalidate_latest_results", None)
        if callable(invalidate):
            invalidate()

    def record_head(self, group_id: str) -> tuple[str, int] | None:
        """``(record_id, interpretation_revision)`` of a group's latest record.

        A cheap read (no payload decode) for continuing a chain after restart.
        """
        with self._lock:
            row = self._conn.execute(
                "SELECT record_id, interpretation_revision FROM event_inference_records "
                "WHERE event_group_id=? ORDER BY interpretation_revision DESC LIMIT 1",
                (str(group_id),),
            ).fetchone()
        return None if row is None else (str(row[0]), int(row[1]))

    def latest_record(self, group_id: str) -> EventInferenceRecord | None:
        """The newest stored interpretation of one group, or ``None`` (dev.53).

        Cheap single-row read used by the ``/events`` list so its
        ``confirmed_basis`` agrees with ``/events/{id}`` without decoding the
        whole revision chain.  Ordered like the tail of
        :meth:`records_for_group` (highest interpretation revision).
        """
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM event_inference_records WHERE event_group_id=? "
                "ORDER BY interpretation_revision DESC, created_at DESC LIMIT 1",
                (str(group_id),),
            ).fetchone()
        return None if row is None else self.record_from_row(row)

    def records_for_group(self, group_id: str) -> list[EventInferenceRecord]:
        """All interpretations of one group, oldest revision first."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM event_inference_records WHERE event_group_id=? "
                "ORDER BY interpretation_revision, created_at",
                (str(group_id),),
            ).fetchall()
        return [self.record_from_row(row) for row in rows]

    def records_for_subject(
        self, subject_id: str, since: datetime | None = None
    ) -> list[EventInferenceRecord]:
        """Interpretations whose group contains ``subject_id`` as a member."""
        query = (
            "SELECT DISTINCT r.* FROM event_inference_records r "
            "JOIN event_group_members m ON m.group_id = r.event_group_id "
            "WHERE m.subject_id = ?"
        )
        params: list[Any] = [str(subject_id)]
        if since is not None:
            query += " AND r.created_at >= ?"
            params.append(iso(since))
        query += " ORDER BY r.created_at, r.event_group_id, r.interpretation_revision"
        with self._lock:
            rows = self._conn.execute(query, params).fetchall()
        return [self.record_from_row(row) for row in rows]

    #: SQLite JSON1 predicate matching one ``device_estimates`` element with a
    #: text ``subject_id`` equal to the bound parameter.  Gated on ``json_valid``
    #: first because ``json_type(malformed)`` raises, and ``json_type(...)= 'text'``
    #: so a numeric subject id (``5``) never matches the string ``"5"``.
    _DEVICE_RECORD_WHERE = (
        "CASE WHEN json_valid(result_json) AND json_type(result_json)='object' "
        "AND json_type(result_json,'$.device_estimates')='array' "
        "THEN EXISTS (SELECT 1 FROM json_each(result_json,'$.device_estimates') de "
        "WHERE de.type='object' AND json_type(de.value,'$.subject_id')='text' "
        "AND json_extract(de.value,'$.subject_id')=?) ELSE 0 END"
    )

    def device_records_from_v3(
        self, device_id: str, *, limit: int = 200, include_confirmed: bool = False
    ) -> list[dict[str, Any]]:
        """The v3 interpretation chain for one device, oldest first.

        A device's chain is every ``event_inference_records`` row whose
        ``result_json.device_estimates`` holds an entry with
        ``subject_id == device_id`` (component entries with the same subject id
        match too; a numeric JSON ``subject_id`` never matches a string id).
        The newest ``limit`` matching rows are selected -- in SQLite through the
        JSON1 predicate when the bundled library has it, otherwise by bounded
        streaming over the created-time index -- and returned oldest first.

        Each entry flattens the record fields, the matched estimate fields and
        cheap legacy aliases (``device_id``, ``timestamp``, ``revision``,
        ``power_w``, ``previous_power_w``, ``confidence_json``).  The record
        ``status`` (from ``result_json``) stays distinct from the estimate
        ``estimate_status``; a malformed or partial row is skipped or rendered
        with nulls, never raised (HB §18: absent is ``None``, never 0).
        """
        subject = str(device_id or "")
        if not subject:
            return []
        try:
            wanted = max(1, min(int(limit), 5000))
        except (TypeError, ValueError):
            wanted = 200
        order = (
            " ORDER BY r.created_at DESC, r.event_group_id DESC, "
            "r.interpretation_revision DESC, r.record_id DESC LIMIT ?"
        )
        rows = self._select_device_records(subject, wanted, order)
        confirmed_rows: list[sqlite3.Row] = []
        if include_confirmed:
            # Dev.45: the newest *confirmed numeric* record for a subject may
            # sit behind an unbounded number of newer non-numeric rows (live:
            # 138 newer rows for the shower).  Walk the subject index newest
            # first until one qualifies (or rows run out) instead of a fixed
            # small window, and keep only that row beside the newest one.
            seen_ids = {str(row["record_id"]) for row in rows}
            try:
                confirmed_limit = max(1, min(int(limit), 5000))
            except (TypeError, ValueError):
                confirmed_limit = 200
            if confirmed_limit < 2000:
                confirmed_limit = 2000
            for candidate in self._select_device_records(subject, confirmed_limit, order):
                candidate_id = str(candidate["record_id"])
                if candidate_id in seen_ids:
                    continue
                if _row_is_confirmed_numeric(candidate, subject):
                    confirmed_rows.append(candidate)
                    seen_ids.add(candidate_id)
                    break
        # Item 213: resolve the referenced HA events up front so a negative
        # stored point can be identified as a measured OFF transition unless
        # a resolved HA direction contradicts it (sign conflict).
        ha_states = self._ha_event_states(rows)
        # Dev.44 item 254: the learned/known ON level for the noise floor.
        known_level_w = self.known_on_level_w(subject)
        sigmas_by_group: dict[str, dict[str, float]] = {}
        entries: list[dict[str, Any]] = []
        for row in rows:
            group_id = str(row["event_group_id"])
            if group_id not in sigmas_by_group:
                sigmas_by_group[group_id] = self.group_member_sigmas(group_id)
            entry = self._device_record_entry(
                row,
                subject,
                ha_states=ha_states,
                known_level_w=known_level_w,
                step_sigma_w=sigmas_by_group[group_id].get(subject),
            )
            if entry is not None:
                entries.append(entry)
        entries.reverse()
        if confirmed_rows:
            # The confirmed row is older than every selected newest row, so it
            # goes first (oldest-first contract); the newest row stays last.
            for row in confirmed_rows:
                entry = self._device_record_entry(
                    row,
                    subject,
                    ha_states=ha_states,
                    known_level_w=known_level_w,
                )
                if entry is not None:
                    entries.insert(0, entry)
        previous_power: float | None = None
        for entry in entries:
            entry["previous_power_w"] = previous_power
            point = entry.get("point_w")
            previous_power = point if isinstance(point, (int, float)) else None
        return entries

    _SUBJECT_JOIN = (
        "SELECT r.* FROM event_inference_record_subjects s "
        "JOIN event_inference_records r ON r.record_id = s.record_id "
        "WHERE s.subject_id = ?"
    )

    def _select_device_records(
        self, subject: str, limit: int, order: str
    ) -> list[sqlite3.Row]:
        """Newest ``limit`` matching rows via the v036 subject index.

        The indexed subject table answers one subject's chain without touching
        every record; a database created before v036 (or with no JSON1) falls
        back to the previous bounded scan.
        """
        join_query = self._SUBJECT_JOIN + order
        query = (
            "SELECT r.* FROM event_inference_records r INDEXED BY idx_event_records_created "
            "WHERE (" + self._DEVICE_RECORD_WHERE + ")"
            + order
        )
        read_sql = (
            "SELECT r.* FROM event_inference_records r INDEXED BY idx_event_records_created "
            "ORDER BY r.created_at DESC, r.event_group_id DESC, "
            "r.interpretation_revision DESC, r.record_id DESC"
        )
        subject_query = join_query
        if "ORDER BY r.created_at DESC" in join_query:
            # Dev.68: ``s.created_at`` is the record's ``created_at`` (put_record
            # + v036 backfill), so ordering through the subject index is
            # identical and avoids a temp B-tree over the whole chain.
            subject_query = join_query.replace(
                "ORDER BY r.created_at DESC", "ORDER BY s.created_at DESC", 1
            )
        try:
            with self._reader() as conn:
                if _table_exists(conn, "event_inference_record_subjects"):
                    return conn.execute(subject_query, (subject, limit)).fetchall()
                if self._sqlite_has_json(conn):
                    return conn.execute(query, (subject, limit)).fetchall()
                # No JSON1: bounded streaming over the created-time index so a
                # 73k-row table stops after ``limit`` matches.
                matched: list[sqlite3.Row] = []
                cursor = conn.execute(read_sql)
                for row in cursor:
                    if any(
                        isinstance(est, dict) and est.get("subject_id") == subject
                        for est in _device_estimates_of(row["result_json"])
                    ):
                        matched.append(row)
                        if len(matched) >= limit:
                            break
                    if len(matched) >= limit:
                        break
                cursor.close()
                return matched
        except sqlite3.OperationalError:
            with self._lock:
                return self._conn.execute(query, (subject, limit)).fetchall()

    @contextmanager
    def _stream_device_records(
        self,
        subject: str,
        limit: int,
        order: str,
        *,
        subject_order: str | None = None,
    ) -> Iterator[Any]:
        """Yield up to ``limit`` matching rows newest-first without ``fetchall``.

        The v036 subject table is ordered through its
        ``(subject_id, created_at DESC)`` index: ``s.created_at`` is written
        from the record's ``created_at`` in ``put_record`` (and backfilled from
        it by v036), so ordering on it is identical to ordering on
        ``r.created_at`` while avoiding a temp B-tree over the whole chain
        (dev.68).  Older databases without the subject table keep the JSON1 or
        bounded created-time streaming fallbacks.  The cursor stays open while
        the caller streams, so an early stop never decodes the rows behind the
        answer.
        """
        join_query = self._SUBJECT_JOIN + (subject_order or order)
        query = (
            "SELECT r.* FROM event_inference_records r INDEXED BY idx_event_records_created "
            "WHERE (" + self._DEVICE_RECORD_WHERE + ")"
            + order
        )
        read_sql = (
            "SELECT r.* FROM event_inference_records r INDEXED BY idx_event_records_created "
            "ORDER BY r.created_at DESC, r.event_group_id DESC, "
            "r.interpretation_revision DESC, r.record_id DESC"
        )
        with self._reader() as conn:
            if _table_exists(conn, "event_inference_record_subjects"):
                try:
                    cursor = conn.execute(join_query, (subject, limit))
                except sqlite3.OperationalError:
                    with self._lock:
                        rows = self._conn.execute(query, (subject, limit)).fetchall()
                    yield iter(rows)
                    return
                try:
                    yield cursor
                finally:
                    cursor.close()
                return
            if self._sqlite_has_json(conn):
                try:
                    cursor = conn.execute(query, (subject, limit))
                except sqlite3.OperationalError:
                    with self._lock:
                        rows = self._conn.execute(query, (subject, limit)).fetchall()
                    yield iter(rows)
                    return
                try:
                    yield cursor
                finally:
                    cursor.close()
                return
            cursor = conn.execute(read_sql)
            try:
                yield _matching_rows(cursor, subject, limit)
            finally:
                cursor.close()

    def subject_entries_newest_first(
        self,
        subject: str,
        *,
        max_rows: int = 2000,
        need_confirmed: Callable[[dict[str, Any] | None], bool] | None = None,
    ) -> list[dict[str, Any]]:
        """Newest-first read-layer entries for one subject (dev.45/dev.46/dev.68).

        The bulk read layer (``/devices``, ``/devices/{id}``) only needs two
        things per subject: the newest row's reason and the newest confirmed
        numeric row anywhere behind it.  This walks the v036 subject index
        newest-first without decoding every row in between:

        * the newest row always gets one full entry (with HA-direction /
          learned-level / sigma enrichment for its reason);
        * older rows are streamed and tested with the light
          ``_row_is_confirmed_numeric`` predicate; only the first qualifying
          row is decoded into a full entry, and the stream stops there --
          never the thousands of non-numeric rows behind it;
        * when the caller supplies ``need_confirmed`` and it answers ``False``
          for the newest entry (a concrete blocker or an already-confirmed
          numeric newest row is all its read layer consumes), the older scan is
          skipped entirely.  Without it the historical two-entry shape is
          unchanged.

        Returns at most two entries, oldest-first (``[confirmed, newest]``) so
        the existing ``entries[-1]`` newest-reason lookup is unchanged.
        """
        subject = str(subject or "")
        if not subject:
            return []
        try:
            wanted = max(1, int(max_rows))
        except (TypeError, ValueError):
            wanted = 2000
        order = (
            " ORDER BY r.created_at DESC, r.event_group_id DESC, "
            "r.interpretation_revision DESC, r.record_id DESC LIMIT ?"
        )
        subject_order = (
            " ORDER BY s.created_at DESC, r.event_group_id DESC, "
            "r.interpretation_revision DESC, r.record_id DESC LIMIT ?"
        )
        with self._stream_device_records(
            subject, 1, order, subject_order=subject_order
        ) as newest_rows:
            newest = next(iter(newest_rows), None)
        if newest is None:
            return []
        ha_states = self._ha_event_states([newest])
        known_level_w = self.known_on_level_w(subject)
        group_id = str(newest["event_group_id"])
        newest_entry = self._device_record_entry(
            newest,
            subject,
            ha_states=ha_states,
            known_level_w=known_level_w,
            step_sigma_w=self.group_member_sigmas(group_id).get(subject),
        )
        entries: list[dict[str, Any]] = []
        if newest_entry is not None:
            entries.append(newest_entry)
        if need_confirmed is not None:
            try:
                wants_older = bool(need_confirmed(newest_entry))
            except Exception:  # noqa: BLE001 - optional optimisation never fails a read
                wants_older = True
            if not wants_older:
                return entries
        newest_id = str(newest["record_id"])
        with self._stream_device_records(
            subject, wanted, order, subject_order=subject_order
        ) as rows:
            for row in rows:
                if str(row["record_id"]) == newest_id:
                    continue
                if not _row_is_confirmed_numeric(row, subject):
                    continue
                entry = self._device_record_entry(
                    row,
                    subject,
                    ha_states=ha_states,
                    known_level_w=known_level_w,
                )
                if entry is not None:
                    entries.append(entry)
                break
        # Oldest-first, matching device_records_from_v3's contract.
        entries.reverse()
        return entries

    @staticmethod
    def _sqlite_has_json(conn: sqlite3.Connection) -> bool:
        try:
            conn.execute("SELECT json_valid('{}')").fetchone()
            return True
        except sqlite3.OperationalError:
            return False

    def ha_events_for_entities(
        self, entity_ids: Sequence[str], *, limit: int = 20
    ) -> list[dict[str, Any]]:
        """Recent ``ha_events_v3`` rows for a set of entities (item 221).

        Newest first, bounded by ``limit``.  A missing table or an empty id
        set answers ``[]`` rather than raising: a device page must render even
        on an older database without the S16 event table.
        """
        wanted = sorted({str(entity) for entity in entity_ids if entity})
        if not wanted:
            return []
        try:
            bounded = max(1, min(int(limit), 5000))
        except (TypeError, ValueError):
            bounded = 20
        placeholders = ",".join("?" for _ in wanted)
        try:
            with self._reader() as conn:
                rows = conn.execute(
                    "SELECT event_id, entity_id, observed_at, from_state, to_state, "
                    "context_id, linked FROM ha_events_v3 "
                    f"WHERE entity_id IN ({placeholders}) "
                    "ORDER BY observed_at DESC, event_id DESC LIMIT ?",
                    [*wanted, bounded],
                ).fetchall()
        except sqlite3.OperationalError:
            return []
        return [dict(row) for row in rows]

    def unlinked_ha_event_entities(self, *, limit: int = 500) -> list[str]:
        """Distinct entities with a recent unlinked *toggle* event (dev.57).

        Used as observational evidence for renamed-entity reconciliation: a
        renamed light's events arrive ``linked=0`` because the link still
        names the old entity id.  Only a real behaviour-changing toggle
        (``on`` -> ``off`` or ``off`` -> ``on``) counts: a mass relogin burst
        of ``on`` -> ``on`` or ``unavailable`` -> ``on`` rows is not evidence
        of a rename (dev.56 live regression).  One bounded query; a missing
        table answers ``[]``.
        """
        try:
            bounded = max(1, min(int(limit), 5000))
        except (TypeError, ValueError):
            bounded = 500
        try:
            with self._reader() as conn:
                rows = conn.execute(
                    "SELECT entity_id, MAX(observed_at) AS latest "
                    "FROM ha_events_v3 "
                    "WHERE linked = 0 AND ("
                    "  (from_state = 'on' AND to_state = 'off') OR "
                    "  (from_state = 'off' AND to_state = 'on')"
                    ") GROUP BY entity_id ORDER BY latest DESC LIMIT ?",
                    (bounded,),
                ).fetchall()
        except sqlite3.OperationalError:
            return []
        return [str(row["entity_id"]) for row in rows if row["entity_id"]]

    def _ha_event_states(
        self, rows: Sequence[sqlite3.Row]
    ) -> dict[str, tuple[Any, Any]]:
        """Resolve referenced HA event ``(from_state, to_state)`` pairs (item 213).

        Only ids cited by an ``ha_event`` evidence ref in one of the selected
        records are looked up.  A missing table or row is simply absent, so
        the read never fails or invents a direction.
        """
        ids: set[str] = set()
        for row in rows:
            for est in _device_estimates_of(row["result_json"]):
                if not isinstance(est, dict):
                    continue
                refs = est.get("evidence_refs")
                if not isinstance(refs, list):
                    continue
                for ref in refs:
                    if (
                        isinstance(ref, dict)
                        and ref.get("kind") == "ha_event"
                        and ref.get("id")
                    ):
                        ids.add(str(ref["id"]))
        if not ids:
            return {}
        ordered = sorted(ids)
        placeholders = ",".join("?" * len(ordered))
        try:
            with self._lock:
                found = self._conn.execute(
                    "SELECT event_id, from_state, to_state FROM ha_events_v3 "
                    f"WHERE event_id IN ({placeholders})",
                    ordered,
                ).fetchall()
        except sqlite3.OperationalError:
            return {}
        return {
            str(row["event_id"]): (row["from_state"], row["to_state"])
            for row in found
        }

    def known_on_level_w(self, subject_id: str) -> float | None:
        """The subject's active model ON level in watts, or ``None`` (dev.44)."""
        try:
            repos = getattr(self.db, "repos", None)
            models = getattr(repos, "models", None) if repos is not None else None
            if models is None:
                return None
            active = models.active_version(str(subject_id))
        except Exception:  # noqa: BLE001 - optional model read, never fails a read
            return None
        if not isinstance(active, Mapping):
            return None
        return spec_on_level_w(active.get("spec"))

    def group_member_sigmas(self, group_id: str) -> dict[str, float]:
        """Per-subject step sigma recorded for a group's latest revision."""
        try:
            with self._lock:
                rows = self._conn.execute(
                    "SELECT subject_id, sigma_w FROM event_group_members "
                    "WHERE group_id=? AND revision=("
                    "SELECT MAX(revision) FROM event_group_members WHERE group_id=?)",
                    (str(group_id), str(group_id)),
                ).fetchall()
        except sqlite3.OperationalError:
            return {}
        out: dict[str, float] = {}
        for row in rows:
            sigma = _positive(row["sigma_w"])
            if sigma is not None:
                out[str(row["subject_id"])] = sigma
        return out

    @staticmethod
    def _device_record_entry(
        row: sqlite3.Row,
        subject: str,
        *,
        ha_states: dict[str, tuple[Any, Any]] | None = None,
        known_level_w: float | None = None,
        step_sigma_w: float | None = None,
    ) -> dict[str, Any] | None:
        try:
            payload = json.loads(row["result_json"])
        except (TypeError, ValueError):
            return None
        if not isinstance(payload, dict):
            return None
        estimates = payload.get("device_estimates")
        if not isinstance(estimates, list):
            return None
        matched = [
            est
            for est in estimates
            if isinstance(est, dict) and est.get("subject_id") == subject
        ]
        if not matched:
            return None
        # Item 204/213/223: a stored negative consumer point (pre-dev.37 rows
        # or signed event deltas) is presented honestly at read time; the
        # stored row is never rewritten (raw ``result_json`` stays signed for
        # runtime and learning).  A measured identified decrease from a single
        # behavioural subject keeps the transition (slug + magnitude) while the
        # level stays unknown/non-negative; a multi-behavioural scene result
        # (item 223, e.g. the live 7-light scene) stays ``negative_estimate``
        # with no transition fields.  Positive/zero/absent points pass through
        # unchanged.
        scene = is_scene_estimates(estimates)
        matched = [
            reinterpret_estimate_dict(
                entry,
                ha_states=ha_states,
                scene=scene,
                known_level_w=known_level_w,
                step_sigma_w=step_sigma_w,
            )
            for entry in matched
        ]
        estimate = matched[0]
        record_status = payload.get("status")
        estimate_status = estimate.get("status")
        created_at = row["created_at"]
        confidence = estimate.get("confidence")
        point = estimate.get("point_w")
        bounds = estimate.get("bounds")
        try:
            confidence_json = json.dumps(confidence)
        except (TypeError, ValueError):
            confidence_json = "null"
        entry_out: dict[str, Any] = {
            "record_id": row["record_id"],
            "event_group_id": row["event_group_id"],
            "interpretation_revision": row["interpretation_revision"],
            "previous_record_id": row["previous_record_id"],
            "reason": row["reason"],
            "created_at": created_at,
            "status": record_status,
            "record_status": record_status,
            "result_status": record_status,
            # Estimate fields on the entry (point_w None stays None, never 0).
            "point_w": point if isinstance(point, (int, float)) else None,
            "estimate_status": estimate_status,
            "identifiability": estimate.get("identifiability"),
            "method": estimate.get("method"),
            "bounds": bounds if isinstance(bounds, dict) else None,
            "confidence": confidence if isinstance(confidence, dict) else {},
            "unavailable_reason": estimate.get("unavailable_reason"),
            "provisional": bool(estimate.get("provisional", False)),
            "versions": estimate.get("versions") or payload.get("versions"),
            "updated_at": estimate.get("updated_at"),
            "estimate": estimate,
            "device_estimates": matched,
            "event_group_revision": payload.get("event_group_revision"),
            "result_id": payload.get("result_id"),
            # Cheap legacy aliases.
            "device_id": subject,
            "timestamp": created_at,
            "revision": row["interpretation_revision"],
            "power_w": point if isinstance(point, (int, float)) else None,
            "previous_power_w": None,
            "confidence_json": confidence_json,
        }
        # Item 213: additive transition view for an identified OFF row (or an
        # explicit null view when the estimate is not an identified OFF), so
        # read consumers can agree without a negative point ever appearing as
        # a power level.
        # ``transition_delta_w`` (signed) stays inside ``estimate`` /
        # ``device_estimates`` only, so the flat entry carries no negative
        # number outside the bounds/estimate aliases (dev.38 honesty rule);
        # the flat magnitude is the positive ``decrease_w``.
        transition_keys = (
            "transition",
            "transition_identifiable",
            "decrease_w",
            "transition_method",
            "transition_confidence",
        )
        if any(key in estimate for key in transition_keys):
            for key in transition_keys:
                entry_out[key] = estimate.get(key)
        # Dev.41: additive flat scene flag so the panel can label a multi-light
        # scene step as a scene rather than a stored negative reading.  Dev.43:
        # on a scene result every member row whose level stays unknown carries
        # the flat flag (the negative strip row AND its
        # ``shared_ct_mapping_unconfirmed`` siblings), so the panel can name the
        # scene on the siblings too.  The nested ``estimate`` dicts are not
        # rewritten.  Single-behaviour rows (identified OFF, positive, plain
        # non-scene negative) keep their previous shape; a positive row with a
        # published numeric point never gets the flag even inside a scene.
        reason_value = estimate.get("unavailable_reason")
        if reason_value == "negative_estimate":
            entry_out["is_scene_estimate"] = bool(scene)
        elif scene and point is None:
            entry_out["is_scene_estimate"] = True
        return entry_out

    # -- identifiability history ------------------------------------------ #
    def history_rows_for_identifiability(
        self,
        subject_ids: list[str] | tuple[str, ...],
        since: datetime | None,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        """Independent FINAL event groups as experiment-matrix rows for I4.

        One row per closed CONFIRMED/REVISED group revision, newest first,
        carrying a ``pattern`` that maps each requested subject id to its
        signed historical ``delta_w`` (``None`` when that subject did not take
        part in the event -- **absent is None, never 0**, HB §18).  I4 stacks
        these rows with the current group's operator rows to build its
        experiment matrix; co-toggle deduplication is I4's job, not the query's.

        The returned dicts also expose ``group_id``, ``revision``, ``status``,
        ``opened_at``, ``closed_at``, ``versions`` and ``reader_deltas`` so a
        consumer can build evidence refs without a second round-trip.
        """
        subjects = tuple(dict.fromkeys(str(s) for s in subject_ids))
        if not subjects:
            return []
        query = (
            "SELECT * FROM event_groups WHERE status IN ('confirmed', 'revised') "
            "AND closed_at IS NOT NULL"
        )
        params: list[Any] = []
        if since is not None:
            query += " AND closed_at >= ?"
            params.append(iso(since))
        query += " ORDER BY closed_at DESC, group_id DESC, revision DESC LIMIT ?"
        params.append(int(limit))
        with self._lock:
            rows = self._conn.execute(query, params).fetchall()

        placeholders = ",".join("?" * len(subjects))
        out: list[dict[str, Any]] = []
        for row in rows:
            group = self.group_from_row(row)
            with self._lock:
                members = self._conn.execute(
                    f"SELECT subject_id, delta_w, sigma_w, reader_id FROM event_group_members "
                    f"WHERE group_id=? AND revision=? AND subject_id IN ({placeholders})",
                    (group.group_id, group.revision, *subjects),
                ).fetchall()
            by_subject = {str(m["subject_id"]): m for m in members}
            pattern = {sid: (None if sid not in by_subject else by_subject[sid]["delta_w"]) for sid in subjects}
            out.append(
                {
                    "group_id": group.group_id,
                    "revision": group.revision,
                    "status": enum_value(group.status),
                    "opened_at": group.opened_at,
                    "closed_at": group.closed_at,
                    "versions": group.versions,
                    "pattern": pattern,
                    "reader_deltas": group.reader_deltas,
                    "members": [
                        {
                            "subject_id": str(m["subject_id"]),
                            "delta_w": m["delta_w"],
                            "sigma_w": m["sigma_w"],
                            "reader_id": m["reader_id"],
                        }
                        for m in members
                    ],
                }
            )
        return out


__all__ = ["EvidenceRepository"]

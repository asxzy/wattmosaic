"""Snapshot and read-time device views.

Owned by D4 after X03 (snapshot assembly and provenance).  The legacy
``SnapshotMixin`` read path is unchanged; this module additionally provides
:class:`SnapshotAssembler`, the D4 composition seam that turns live inference
results into an HB §12.1 :class:`InferenceSnapshot`, persists it through S17's
hash-deduplicated ``put_snapshot``, and publishes a copy-on-write reference.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol, runtime_checkable

from ..api.facade import InvalidRequest, NotFound
from ..contracts import (
    Bounds,
    ConfidenceVectorV3,
    DataQualityReport,
    DeviceEstimate,
    DeviceGroupEstimate,
    EstimateStatus,
    IdentifiabilityStatus,
    InferenceMethod,
    InferenceSnapshot,
    JointInferenceResult,
    MeasurementBasis,
    MeasurementType,
    ReaderMeasurement,
    ReaderResidualPoint,
    ReconciliationV3,
    SnapshotId,
    TopologyEdgeV3,
    VersionTriple,
)
from ..electrical.topology_placement import apply_user_placements, exclude_readers
from ..mapping.display_tree import (
    build_display_tree_v3,
    device_node,
    placement_tree_stats,
)

log = logging.getLogger("wattmosaic.main")


def _iso_value(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat().replace("+00:00", "Z")
    return value


def _parse_iso_instant(value: Any) -> datetime | None:
    """Parse an ISO-8601 instant (or keep a datetime) as an aware UTC instant."""
    from datetime import UTC

    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _is_toggle(event: Mapping[str, Any]) -> bool:
    before = str(event.get("from_state") or "").lower()
    after = str(event.get("to_state") or "").lower()
    return before in ("on", "off") and after in ("on", "off") and before != after


def _is_replaceable_placeholder(estimate: DeviceEstimate) -> bool:
    """True for an honest generic placeholder a stored numeric estimate may replace.

    A placeholder has ``point_w is None``, ``status == UNKNOWN`` and the
    generic ``not_yet_estimated`` reason.  An UNKNOWN row with no placeholder
    reason (or a stale/missing-reader blocker) is a real absent reading (AT-17,
    HB §18); a CONCRETE placeholder reason (e.g.
    ``shared_ct_mapping_unconfirmed``, ``negative_estimate``,
    ``multi_light_scene``) states that the newest stored interpretation record
    is a concrete blocker (dev.65 Rule A).  Neither may be replaced by an older
    stored numeric record.
    """
    return (
        estimate.point_w is None
        and estimate.status == EstimateStatus.UNKNOWN
        and estimate.unavailable_reason
        not in SnapshotMixin.CONCRETE_RECORD_REASONS
        and estimate.unavailable_reason
        in SnapshotMixin.PLACEHOLDER_REASONS
    )


# --------------------------------------------------------------------------- #
# D4: snapshot assembly (HB §12.1) and copy-on-write publication.
# --------------------------------------------------------------------------- #


@runtime_checkable
class SnapshotStore(Protocol):
    """The S17 seam :class:`SnapshotAssembler` depends on (no DB import here)."""

    def put_snapshot(self, snapshot: InferenceSnapshot) -> bool: ...

    def latest_snapshot(self) -> dict[str, Any] | None: ...


@dataclass(frozen=True, slots=True)
class AssembleInputs:
    """Injected inputs to one :meth:`SnapshotAssembler.on_result` call.

    ``clock`` is the only source of ``computed_at``; no wall clock is read in
    this module.  ``snapshot_id`` may be supplied by a replay driver for a
    deterministic id; otherwise it is derived from the assembled content.
    """

    result: JointInferenceResult
    held_readings: Mapping[str, Any] = field(default_factory=dict)
    quality: DataQualityReport | None = None
    residual_points: Sequence[ReaderResidualPoint] = ()
    observed_at: datetime | None = None
    snapshot_id: SnapshotId | None = None
    stale_sources: Sequence[str] = ()
    unresolved_events: Sequence[str] = ()
    #: The active topology's root reader(s) (``topology_root_readers``): the
    #: main reading is their sum and the root residual their residual.  Empty
    #: means the topology has no root, so ``main_w``/``residual_w`` are ``None``.
    root_reader_ids: Sequence[str] = ()


def _sum_all(values: Sequence[float | None]) -> float | None:
    """Sum of every term, or ``None`` when there is none or one is absent.

    A partial sum over the root readers would publish a fabricated main
    reading (HB §18): one missing leg makes the whole total unknown.
    """
    if not values or any(value is None for value in values):
        return None
    return float(sum(values))  # type: ignore[arg-type]


def _reading_value(reading: Any) -> float | None:
    """Extract a measurement from a P2 ``HeldReading`` or a plain mapping.

    Absent measurements stay ``None`` (HB §18); a stale or missing held reading
    is reported as ``None`` rather than falling back to the last known value as a
    fake measurement.
    """
    if reading is None:
        return None
    if isinstance(reading, Mapping):
        if str(reading.get("state", "held")) in ("stale", "missing"):
            return None
        raw = reading.get("value", reading.get("value_w", reading.get("active_power_w")))
    else:
        state = getattr(reading, "state", "held")
        if str(getattr(state, "value", state)) in ("stale", "missing"):
            return None
        raw = getattr(reading, "value", None)
        if raw is None:
            raw = getattr(reading, "active_power_w", None)
    if raw is None or isinstance(raw, bool):
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def _measurement(
    reader_id: str,
    reading: Any,
    *,
    at: datetime,
    versions: VersionTriple,
) -> ReaderMeasurement:
    """Build one §2.1 normalized reading; unsupported fields stay ``None``."""
    observed = at
    received = at
    sequence = 0
    quality_flags: list[Any] = []
    if isinstance(reading, Mapping):
        parsed = reading.get("observed_at")
        if isinstance(parsed, datetime):
            observed = parsed
        parsed = reading.get("received_at")
        if isinstance(parsed, datetime):
            received = parsed
        if reading.get("sequence") is not None:
            try:
                sequence = int(reading["sequence"])
            except (TypeError, ValueError):
                sequence = 0
        flags = reading.get("quality_flags")
        if isinstance(flags, (list, tuple)):
            quality_flags = list(flags)
    else:
        parsed = getattr(reading, "observed_at", None)
        if isinstance(parsed, datetime):
            observed = parsed
        parsed = getattr(reading, "received_at", None)
        if isinstance(parsed, datetime):
            received = parsed
        if getattr(reading, "sequence", None) is not None:
            try:
                sequence = int(reading.sequence)
            except (TypeError, ValueError):
                sequence = 0
    return ReaderMeasurement(
        reader_id=reader_id,
        observed_at=observed,
        received_at=received,
        active_power_w=_reading_value(reading),
        phase="unknown",
        measurement_type=MeasurementType.INSTANTANEOUS,
        calibration_version="d4",
        measurement_basis=MeasurementBasis.MONITOR_REPORTED.value,
        quality_flags=quality_flags,
        sequence=sequence,
    )


def _stale_reader_ids(inputs: AssembleInputs) -> set[str]:
    """Reader ids whose measurement is currently stale/missing (dev.46)."""
    out: set[str] = set()
    for entry in [*inputs.stale_sources, *_stale_sources_from_quality(inputs.quality)]:
        reader = str(entry).split(":", 1)[0].strip()
        if reader:
            out.add(reader)
    for reader_id, reading in inputs.held_readings.items():
        state = reading.get("state") if isinstance(reading, Mapping) else getattr(reading, "state", None)
        if str(getattr(state, "value", state)) in ("stale", "missing"):
            out.add(str(reader_id))
    return out


def _stale_sources_from_quality(quality: DataQualityReport | None) -> list[str]:
    """Reader names the quality report marks as having no live evidence."""
    if quality is None:
        return []
    out: list[str] = []
    channels = quality.channels if isinstance(quality.channels, Mapping) else {}
    for reader, entry in channels.items():
        status = entry.get("status") if isinstance(entry, Mapping) else getattr(entry, "status", None)
        if str(status or "").lower() in ("bad", "degraded", "stale", "missing"):
            out.append(str(reader))
    return out


def _neutralise_stale_measured(
    estimate: DeviceEstimate, stale_readers: set[str]
) -> DeviceEstimate:
    """Turn a reader-bound MEASURED estimate from a stale reader into honest UNKNOWN.

    ``MEASURED`` is a direct reading of one reader; when that reader is in
    ``stale_sources`` / has no live quality the old reading is not current
    evidence (HB §18 "absent is None", AT-17).  The row stays in place so the
    subject keeps its identity, but with ``point_w=None``, UNKNOWN status,
    insufficient evidence and the additive ``stale_reader_measurement`` reason.
    Non-measured estimates are model/delta estimates and are left untouched.
    """
    if str(getattr(estimate.status, "value", estimate.status)) != EstimateStatus.MEASURED.value:
        return estimate
    readers = [str(r) for r in (estimate.source_reader_ids or ())]
    if not readers or not any(reader in stale_readers for reader in readers):
        return estimate
    return estimate.model_copy(
        update={
            "point_w": None,
            "bounds": Bounds(lower_w=0.0, upper_w=None, basis="non_negativity"),
            "status": EstimateStatus.UNKNOWN,
            "identifiability": IdentifiabilityStatus.INSUFFICIENT_EVIDENCE,
            "method": InferenceMethod.NONE,
            "confidence": ConfidenceVectorV3(),
            "provisional": False,
            "unavailable_reason": SnapshotMixin.STALE_MEASURED_REASON,
        }
    )


def _neutralise_stale_read_row(
    estimate: DeviceEstimate, stale_readers: set[str]
) -> DeviceEstimate:
    """Read-layer stale-reader honesty for a non-numeric UNKNOWN row (dev.69).

    A runtime retraction or a stored unknown row whose source reader is stale
    has no live evidence; it must say why instead of publishing a silent
    ``unavailable_reason: null`` beside the em-dash.  The MEASURED path is the
    dev.46 neutralisation above; this only adds the additive
    ``stale_reader_measurement`` reason to a point-less UNKNOWN row whose
    reason is absent or a weak/generic blocker.  A stronger explicit stored
    reason (e.g. ``negative_estimate``, ``multi_light_scene``) is kept, and
    every other field (bounds, status, confidence, readers) stays verbatim.
    """
    updated = _neutralise_stale_measured(estimate, stale_readers)
    if updated is not estimate:
        return updated
    if str(getattr(estimate.status, "value", estimate.status)) != EstimateStatus.UNKNOWN.value:
        return estimate
    if getattr(estimate, "point_w", None) is not None:
        return estimate
    readers = [str(r) for r in (estimate.source_reader_ids or ())]
    if not readers or not any(reader in stale_readers for reader in readers):
        return estimate
    if estimate.unavailable_reason not in (
        None,
        SnapshotMixin.NOT_YET_ESTIMATED_REASON,
        "reader_stale",
        "reader_missing",
        "missing_reader",
    ):
        return estimate
    return estimate.model_copy(
        update={"unavailable_reason": SnapshotMixin.STALE_MEASURED_REASON}
    )


def _clear_unknown_confidence(
    estimates: Sequence[DeviceEstimate],
) -> list[DeviceEstimate]:
    """Publish ``ConfidenceVectorV3()`` on non-numeric UNKNOWN rows (dev.58 F-A).

    A ``DeviceEstimate`` with ``status == UNKNOWN`` and ``point_w is None`` is
    not reporting a watt value, so carrying numeric ``confidence`` components
    (``measurement_quality``, ``identifiability`` and a decaying ``freshness``
    from an earlier provisional record) claims confidence in a number the
    engine is not publishing (HB §18 "absent is None", DEC-19).  Every other
    field is left verbatim — including ``unavailable_reason`` (``None`` stays
    ``None``), ``status``, ``point_w``, ``bounds``, categorical
    ``identifiability`` and ``method`` — and numeric ``ESTIMATED`` / ``MEASURED``
    rows are never touched.

    Estimate objects are copied only when their confidence vector is not
    already empty, so an already-honest read view preserves identity
    (``view is snap``) and repeated reads are deterministic.  Persisted rows
    and the base snapshot are never mutated.
    """
    empty = ConfidenceVectorV3()
    out: list[DeviceEstimate] = []
    for estimate in estimates:
        if (
            estimate.point_w is None
            and estimate.status == EstimateStatus.UNKNOWN
            and estimate.confidence != empty
        ):
            out.append(
                estimate.model_copy(update={"confidence": ConfidenceVectorV3()})
            )
        else:
            out.append(estimate)
    return out


def _reconcile_published(
    reconciliation: ReconciliationV3,
    devices: Sequence[DeviceEstimate],
    groups: Sequence[DeviceGroupEstimate],
    residual_points: Sequence[ReaderResidualPoint],
    root_reader_ids: Sequence[str],
    *,
    close_residual: bool = False,
) -> ReconciliationV3:
    """Recompute the balance from the final published device/group sets.

    ``identified_w`` always counts every published non-stale ESTIMATED/MEASURED
    point once (AT-14).  ``group_w`` sums published group points.  The residual
    is recomputed from the root residual points only when requested; otherwise
    the root residual published by the assembler is kept (pinned balance
    tests expect ``residual_w`` to be the root residual, not a plug figure).
    With ``close_residual`` the residual closes against mains:
    ``main - identified - group - unknown``, where ``unknown_w`` stays ``null``
    when the published snapshot had no constrained unknown estimate (dev.51:
    never a fabricated 0.0) and contributes 0 to this close only; the
    unmodelled gap lives in the residual.
    """
    seen: set[tuple[str, str]] = set()
    identified_parts: list[float] = []
    for estimate in devices:
        key = (estimate.subject_kind, estimate.subject_id)
        if key in seen or estimate.point_w is None:
            continue
        if estimate.status not in (EstimateStatus.ESTIMATED, EstimateStatus.MEASURED):
            continue
        seen.add(key)
        identified_parts.append(float(estimate.point_w))
    group_parts = [float(g.point_w) for g in groups if g.point_w is not None]
    identified_value = (
        float(sum(identified_parts))
        if identified_parts or reconciliation.identified_w is not None
        else None
    )
    group_value = (
        float(sum(group_parts))
        if group_parts or reconciliation.group_w is not None
        else None
    )
    updates: dict[str, Any] = {
        "identified_w": identified_value,
        "group_w": group_value,
    }
    if close_residual:
        # Dev.48/51: keep ``unknown_w`` exactly as published -- null when the
        # assembler had no constrained unknown estimate -- never a fabricated
        # 0.0.  The residual still closes against mains; an absent unknown term
        # contributes 0 to the close only, so the unmodelled gap stays in the
        # residual.  The read view also honours the assembler's rule that an
        # unknown load is non-negative: a negative estimate is never published
        # as a negative unknown load (None), and the whole estimate then stays
        # in the residual.
        unknown_w = reconciliation.unknown_w
        if unknown_w is not None and unknown_w < 0.0:
            unknown_w = 0.0 if unknown_w > -1e-9 else None
        updates["unknown_w"] = unknown_w
        main_w = reconciliation.main_w
        if (
            main_w is not None
            and identified_value is not None
            and group_value is not None
        ):
            updates["residual_w"] = float(
                main_w - identified_value - group_value - (unknown_w or 0.0)
            )
    elif root_reader_ids and residual_points:
        roots = tuple(str(r) for r in root_reader_ids)
        residual_by_reader = {p.reader_id: p.residual_w for p in residual_points}
        parts = [residual_by_reader.get(root) for root in roots]
        if all(part is not None for part in parts):
            updates["residual_w"] = float(sum(part for part in parts if part is not None))
    return reconciliation.model_copy(update=updates)


def _stale_and_unresolved(
    inputs: AssembleInputs,
) -> tuple[list[str], list[str]]:
    """Derive stale readers and unresolved event groups from the result.

    Each stale reader is emitted once in the single readable form
    ``reader: reason`` (item 191): repeated ``reader:`` prefixes are stripped
    and a bare ``reader`` never sits beside its own reasoned entry.
    """
    stale: list[str] = []
    index_by_reader: dict[str, int] = {}

    def offer(reader: str, text: str) -> None:
        existing = index_by_reader.get(reader)
        if existing is None:
            index_by_reader[reader] = len(stale)
            stale.append(text)
        elif stale[existing] == reader and text != reader:
            # Prefer the reasoned form even if a bare id arrived first.
            stale[existing] = text

    for name in inputs.stale_sources:
        raw = str(name).strip()
        if ":" in raw:
            reader, reason = raw.split(":", 1)
            reader, reason = reader.strip(), reason.strip()
            prefix = f"{reader}:"
            while reason.startswith(prefix):
                reason = reason[len(prefix):].strip()
            offer(reader, f"{reader}: {reason}" if reason else reader)
        else:
            offer(raw, raw)
    for reader_id, reading in inputs.held_readings.items():
        state = reading.get("state") if isinstance(reading, Mapping) else getattr(reading, "state", None)
        state = str(getattr(state, "value", state))
        if state in ("stale", "missing"):
            offer(str(reader_id), str(reader_id))
    unresolved = [str(name) for name in inputs.unresolved_events]
    status = str(getattr(inputs.result.status, "value", inputs.result.status))
    group_id = getattr(inputs.result, "event_group_id", None)
    if status in ("unresolved", "conflicted") and group_id and str(group_id) not in unresolved:
        unresolved.append(str(group_id))
    return stale, unresolved


class SnapshotAssembler:
    """Build, persist and publish HB §12.1 snapshots from live results.

    ``store`` is the S17 repository seam (``put_snapshot`` / ``latest_snapshot``)
    and ``clock`` is injected, so the assembler is pure apart from the explicit
    persistence call.  ``on_result`` merges per subject — the latest result in
    ``prior`` wins, and the incoming ``result`` overwrites subjects it names —
    so multiple per-subject solve results coalesce into one snapshot.

    Publication is copy-on-write: :meth:`current` hands out an immutable value
    (a Pydantic model) and the internal reference is replaced wholesale, never
    mutated in place.  A concurrent reader therefore sees either the previous
    snapshot or the new one, never a half-updated object.
    """

    __slots__ = (
        "_store",
        "_clock",
        "_current",
        "_current_digest",
        "_stored_estimates",
    )

    def __init__(
        self,
        store: SnapshotStore,
        clock: Any,
        *,
        stored_estimates: Any | None = None,
    ) -> None:
        self._store = store
        self._clock = clock
        self._current: InferenceSnapshot | None = None
        self._current_digest: str | None = None
        # Optional provider of confirmed stored DeviceEstimate rows (dev.44 E2).
        # When wired, the first publish after a restart carries a confirmed
        # pre-restart estimate forward from S16 even if no persisted snapshot
        # row existed; unwired assemblers behave exactly as before.
        self._stored_estimates = stored_estimates

    # -- publication -------------------------------------------------------- #
    @property
    def current(self) -> InferenceSnapshot | None:
        """The last published snapshot, or ``None`` before the first result."""
        return self._current

    def restore(self, snapshot: InferenceSnapshot | None) -> None:
        """Adopt an already-built snapshot (e.g. ``latest_snapshot`` on start)."""
        self._current = snapshot

    def load_latest(self) -> InferenceSnapshot | None:
        """Load the last persisted snapshot on restart (HB §15: no hidden state)."""
        row = self._store.latest_snapshot()
        if row is None:
            self._current = None
            return None
        snapshot = self._decode(row)
        self._current = snapshot
        return snapshot

    @staticmethod
    def _decode(row: Mapping[str, Any]) -> InferenceSnapshot:
        """Decode an S17 ``latest_snapshot`` row into a contract object."""
        from ..storage.payload import decode_payload  # noqa: PLC0415 - keep storage out of module load

        payload = row.get("payload")
        if isinstance(payload, InferenceSnapshot):
            return payload
        if isinstance(payload, Mapping):
            data = dict(payload)
        elif isinstance(payload, str):
            decoded = decode_payload(payload)
            data = decoded if isinstance(decoded, dict) else {}
        else:
            raw = row.get("payload_json")
            if isinstance(raw, str):
                decoded = decode_payload(raw)
                data = decoded if isinstance(decoded, dict) else {}
            else:
                data = dict(raw or {})
        # The stored payload may contain point-width Bounds that the public
        # validator only admits through the private constructor (I5's MEASURED
        # estimates).  Open the shared repair gate while validating.
        return SnapshotAssembler._decode_validated(data)

    @staticmethod
    def _decode_validated(data: dict[str, Any]) -> InferenceSnapshot:
        # The S17 snapshot reader and the S16 event-record reader share one
        # repair implementation; keep this thin wrapper as the stable call site.
        from ..storage.repositories.inference import repair_point_bounds

        with repair_point_bounds(data):
            return InferenceSnapshot.model_validate(data)

    # -- assembly ----------------------------------------------------------- #
    def on_result(
        self,
        result: JointInferenceResult,
        held_readings: Mapping[str, Any] | None = None,
        quality: DataQualityReport | None = None,
        residual_points: Sequence[ReaderResidualPoint] = (),
        *,
        inputs: AssembleInputs | None = None,
    ) -> InferenceSnapshot:
        """Assemble, persist and publish one snapshot for ``result``.

        Parameters may be supplied either positionally or through ``inputs``;
        the latter carries optional deterministic overrides (``at``,
        ``snapshot_id``, stale/unresolved lists) used by replay and tests.
        """
        if inputs is None:
            inputs = AssembleInputs(
                result=result,
                held_readings=held_readings or {},
                quality=quality,
                residual_points=residual_points or (),
            )
        clock_now = self._clock()
        at = inputs.observed_at or getattr(inputs.result, "computed_at", None) or clock_now
        versions: VersionTriple = inputs.result.versions

        stale, unresolved = _stale_and_unresolved(inputs)
        stale_readers = _stale_reader_ids(inputs)

        # Merge per subject: prior published estimates first, then the incoming
        # result's estimates overwrite the subjects they name.  The same rule
        # applies to groups, so the latest per-group value always wins.
        base = self._current
        devices = {e.subject_id: e for e in (base.device_estimates if base else ())}
        incoming_ids = {estimate.subject_id for estimate in inputs.result.device_estimates}
        for estimate in inputs.result.device_estimates:
            devices[estimate.subject_id] = estimate
        if callable(self._stored_estimates):
            try:
                carried = self._stored_estimates() or ()
            except Exception:  # noqa: BLE001 - stored evidence is best-effort
                carried = ()
            for estimate in carried:
                # Never overwrite a newly computed or already-published
                # estimate with a point; carry subjects this publish would
                # otherwise omit, and replace a placeholder row (dev.45: the
                # snapshot carried ``shared_ct_mapping_unconfirmed`` where the
                # stored record has a real confirmed point).
                existing = devices.get(estimate.subject_id)
                if estimate.subject_id in incoming_ids:
                    continue
                if existing is None or _is_replaceable_placeholder(existing):
                    devices[estimate.subject_id] = estimate
        # Dev.46: a MEASURED direct reading whose reader is stale/missing is
        # not current evidence; keep the row but neutralise it for every
        # consumer (snapshot, /devices, identified_w, residual).
        devices = {
            subject_id: _neutralise_stale_measured(estimate, stale_readers)
            for subject_id, estimate in devices.items()
        }
        groups = {g.group_id: g for g in (base.group_estimates if base else ())}
        for group in inputs.result.group_estimates:
            groups[group.group_id] = group

        measurements = [
            _measurement(reader_id, reading, at=at, versions=versions)
            for reader_id, reading in sorted(inputs.held_readings.items())
        ]
        residuals = list(inputs.residual_points)
        residual_by_reader = {
            r.reader_id: r.residual_w for r in residuals
        }
        # The main reading is the topology roots' reading (parallel mains and
        # verified legs summed); the residual is the roots' residual.  Neither
        # is chosen by reader name, and neither is the other (HB §12.1).
        roots = tuple(str(r) for r in inputs.root_reader_ids)
        held_by_reader = {str(k): v for k, v in inputs.held_readings.items()}
        main_w = _sum_all([_reading_value(held_by_reader.get(r)) for r in roots])
        residual_w = _sum_all([residual_by_reader.get(r) for r in roots])
        # HB §18: absent is None, but a sum over a *known, empty* set is a real
        # 0 W.  The published device/group sets are always known here, so their
        # totals are 0.0 when nothing qualifies.  Only ESTIMATED/MEASURED points
        # are identified power and only groups with a point are group power; a
        # device or group without a point is not part of these terms (its load
        # stays in the reader residual), exactly as before.
        identified = float(
            sum(
                float(e.point_w)
                for e in devices.values()
                if e.point_w is not None
                and e.status in (EstimateStatus.ESTIMATED, EstimateStatus.MEASURED)
            )
        )
        group_w = float(sum(float(g.point_w) for g in groups.values() if g.point_w is not None))
        # Dev.51 decision B: ``unknown_w`` is the sum of the *constrained*
        # unknown-scope estimates of the newest inference result, or ``None``
        # when any estimate is unconstrained or the set is empty (HB §18:
        # absent is None, never a fabricated 0.0).  The solvers emit
        # ``delta_w=None`` for a scope no solved row constrains, and the
        # orchestrator publishes those constrained values as the unknown
        # alternative (HB §7.5; HB §17 step 7 fridge ≈ 150 W even without a
        # learned profile).  A known-constrained 0.0 stays 0.0, and a tiny
        # negative sum is floating-point noise around a real zero, kept as
        # 0.0 so the HB §17 unknown-energy trapezoid keeps the zero interval.
        unknowns = tuple(getattr(inputs.result, "unknown_estimates", ()) or ())
        # Dev.52 item 1: an UNRESOLVED result is not settled evidence, so its
        # unknown-scope split must never become numeric ``unknown_w`` or
        # provenance (the live primed-only group was publishing 231.41 W).
        result_status = getattr(inputs.result, "status", None)
        if str(getattr(result_status, "value", result_status)) == "unresolved":
            unknowns = ()
        unknown_parts: list[float] = []
        unknown_absent = not unknowns
        for u in unknowns:
            value = u.point_w if u.point_w is not None else u.delta_w
            if value is None:
                unknown_absent = True
                break
            unknown_parts.append(float(value))
        unknown_w: float | None = None if unknown_absent else float(sum(unknown_parts))
        if unknown_w is not None and unknown_w < 0:
            unknown_w = 0.0 if unknown_w > -1e-9 else None
        # Bounded provenance: only a numeric unknown_w names where it came
        # from (the newest group's constrained scopes, with the exact numeric
        # value used in the sum).  ``None`` when unknown_w is ``None`` -- a
        # null total never carries a fabricated entry, and an unchanged
        # publish without unknown scopes does not keep a stale provenance.
        unknown_provenance: list[Any] | None = None
        if unknown_w is not None:
            group_id = getattr(inputs.result, "event_group_id", None)
            unknown_provenance = [
                u.model_copy(
                    update={
                        "delta_w": unknown_parts[index],
                        "event_group_id": group_id,
                        "versions": versions,
                    }
                )
                for index, u in enumerate(unknowns)
            ]
        reconciliation = _reconcile_published(
            ReconciliationV3(
                main_w=main_w,
                identified_w=identified,
                group_w=group_w,
                unknown_w=unknown_w,
                residual_w=residual_w,
            ),
            list(devices.values()),
            list(groups.values()),
            residuals,
            roots,
        )

        # The snapshot id is derived from the *content*, so a changed state gets
        # a distinct id (S17's table has a UNIQUE constraint on snapshot_id) and
        # an unchanged state gets the same id — which ``put_snapshot`` then
        # deduplicates by content hash.
        # The version triple and the residual points are content too: a new model
        # set (or residual) with otherwise identical estimates is a changed
        # snapshot, and S17 hashes both, so reusing the old id would collide.
        payload = {
            "versions": versions.model_dump(mode="json"),
            "residuals": [r.model_dump(mode="json") for r in residuals],
            "devices": [
                devices[key].model_dump(mode="json") for key in sorted(devices)
            ],
            "groups": [
                groups[key].model_dump(mode="json") for key in sorted(groups)
            ],
            "measurements": [m.model_dump(mode="json") for m in measurements],
            "reconciliation": reconciliation.model_dump(mode="json"),
            "unknown_estimates": [
                u.model_dump(mode="json") for u in (unknown_provenance or ())
            ],
            "stale_sources": stale,
            "unresolved_events": unresolved,
        }
        content_digest = hashlib.sha256(
            json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
        ).hexdigest()
        if inputs.snapshot_id:
            snapshot_id = inputs.snapshot_id
        elif base is not None and self._current_digest == content_digest:
            # Unchanged state: the same snapshot, the same id (S17 dedups it).
            snapshot_id = base.snapshot_id
        elif base is not None:
            # A changed state.  Chain the id to its predecessor: content that
            # returns to an *earlier* state (A -> B -> A) would otherwise reuse
            # A's id, violate S17's UNIQUE(snapshot_id) and silently keep B
            # published (the snapshot never swapped).
            snapshot_id = "snap-" + hashlib.sha256(
                (content_digest + base.snapshot_id).encode("utf-8")
            ).hexdigest()[:16]
        else:
            snapshot_id = "snap-" + content_digest[:16]

        snapshot = InferenceSnapshot(
            snapshot_id=snapshot_id,
            observed_at=at,
            computed_at=clock_now,
            versions=versions,
            reader_measurements=measurements,
            device_estimates=[devices[key] for key in sorted(devices)],
            group_estimates=[groups[key] for key in sorted(groups)],
            residual_estimates=residuals,
            reconciliation=reconciliation,
            # Use the observed instant, never a fresh wall-clock timestamp: a
            # re-publish of identical content must keep an identical content
            # hash so S17's hash deduplication actually suppresses the write.
            system_quality=inputs.quality or DataQualityReport(timestamp=at),
            stale_sources=stale,
            unresolved_events=unresolved,
            unknown_estimates=unknown_provenance,
        )
        self._store.put_snapshot(snapshot)
        # Copy-on-write: replace the reference, never mutate the published model.
        self._current = snapshot
        self._current_digest = content_digest
        return snapshot


# --------------------------------------------------------------------------- #
# Static description of the assembler contract (for introspection/tests).
# --------------------------------------------------------------------------- #

ASSEMBLER_SEQUENCE: tuple[str, ...] = (
    "merge per subject (latest result wins)",
    "stale_sources and unresolved_events",
    "persist via S17 put_snapshot (hash-deduplicated)",
    "publish copy-on-write",
)


class SnapshotMixin:
    """Behaviour for one responsibility of :class:`EngineCore`."""

    #: Freshness decay constant (seconds) for the read-layer presentation
    #: views.  Matches the inference confidence vector and matrix synthesis.
    _READ_FRESH_TAU_S = 300.0

    @staticmethod
    def _read_as_utc(value: datetime) -> datetime:
        from datetime import UTC

        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)

    def _read_freshness_instant(self, snapshot: InferenceSnapshot | None) -> datetime | None:
        """The instant stale estimate freshness is measured against.

        The snapshot's own ``computed_at`` is the reference for a published
        snapshot; only when absent does the core clock stand in.
        """
        stamp = getattr(snapshot, "computed_at", None) if snapshot is not None else None
        if isinstance(stamp, datetime):
            return stamp
        clock = getattr(self, "_clock", None)
        if callable(clock):
            try:
                now = clock()
            except Exception:  # noqa: BLE001 - presentation fallback only
                now = None
            if isinstance(now, datetime):
                return now
        return None

    def _fresh_direct_readers(self, snapshot: InferenceSnapshot | None) -> set[str]:
        """Readers with a finite live reading the snapshot does not mark stale."""
        if snapshot is None:
            return set()
        stale = self._stale_readers_in(snapshot)
        quality = snapshot.system_quality
        channels = getattr(quality, "channels", None) or {}
        out: set[str] = set()
        for measurement in snapshot.reader_measurements or ():
            reader = str(getattr(measurement, "reader_id", "") or "")
            if not reader or reader in stale:
                continue
            value = getattr(measurement, "active_power_w", None)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                continue
            if not math.isfinite(float(value)):
                continue
            channel = channels.get(reader) if isinstance(channels, Mapping) else None
            if isinstance(channel, Mapping) and channel.get("fresh") is False:
                continue
            out.add(reader)
        return out

    def _is_fresh_direct_measured(
        self, estimate: DeviceEstimate, snapshot: InferenceSnapshot | None
    ) -> bool:
        """A genuinely fresh MEASURED direct reading is not aged like a model estimate.

        Dev.55 item 2: a plug's direct reading is a live measurement of one
        reader, so its freshness follows that reader's current reading, not
        the age of the estimate row.  A stale/missing reader still decays and
        is neutralised elsewhere; stored model estimates always decay.
        """
        status = str(getattr(estimate.status, "value", estimate.status))
        if status != EstimateStatus.MEASURED.value:
            return False
        method = str(getattr(estimate.method, "value", estimate.method))
        if method != InferenceMethod.DIRECT_READING.value:
            return False
        fresh = self._fresh_direct_readers(snapshot)
        readers = [str(r) for r in (estimate.source_reader_ids or ())]
        return bool(readers) and all(reader in fresh for reader in readers)

    def _decay_read_freshness(
        self,
        estimates: Sequence[DeviceEstimate],
        snapshot: InferenceSnapshot | None,
    ) -> list[DeviceEstimate]:
        """Decay stale estimate freshness in the read view (dev.54 F1).

        A stored estimate keeps the freshness it had when it was computed; the
        presentation views (``/snapshot``, ``/devices``, ``/devices/{id}``)
        must not serve that stale value as current.  Freshness decays by the
        estimate's real age against the snapshot instant using
        ``exp(-age_s / 300.0)``, capped by the stored value (never increased),
        and never changes any other field.  Persisted rows and the stored
        estimate cache stay raw.
        """
        instant = self._read_freshness_instant(snapshot)
        if not isinstance(instant, datetime):
            return list(estimates)
        anchor = self._read_as_utc(instant)
        out: list[DeviceEstimate] = []
        for estimate in estimates:
            updated = getattr(estimate, "updated_at", None)
            confidence = getattr(estimate, "confidence", None)
            stored = getattr(confidence, "freshness", None) if confidence is not None else None
            if (
                isinstance(updated, datetime)
                and isinstance(stored, (int, float))
                and not isinstance(stored, bool)
                # Non-numeric UNKNOWN rows publish an empty confidence vector
                # below (dev.58 F-A); skip decaying freshness nobody will see.
                and not (
                    estimate.point_w is None
                    and estimate.status == EstimateStatus.UNKNOWN
                )
                and not self._is_fresh_direct_measured(estimate, snapshot)
            ):
                age_s = max(0.0, (anchor - self._read_as_utc(updated)).total_seconds())
                decayed = math.exp(-age_s / self._READ_FRESH_TAU_S)
                if decayed < stored:
                    out.append(
                        estimate.model_copy(
                            update={
                                "confidence": confidence.model_copy(
                                    update={"freshness": decayed}
                                )
                            }
                        )
                    )
                    continue
            out.append(estimate)
        return out

    def _v3_snapshot(self) -> InferenceSnapshot | None:
        """The latest published v3 snapshot, with no hidden in-memory state.

        P6 installs a :class:`SnapshotAssembler` as ``snapshot_assembler``
        (``_snapshot_assembler_v3`` is accepted for older composition roots);
        until it has published, the S17 persisted snapshot is the single source
        of truth (HB §15).  This method never fabricates an empty snapshot — a
        missing row means "not yet computed" and callers turn that into a 404.
        """
        assembler = getattr(self, "snapshot_assembler", None) or getattr(
            self, "_snapshot_assembler_v3", None
        )
        if assembler is not None and assembler.current is not None:
            return assembler.current
        repos = getattr(self.db, "repos", None)
        if repos is None:
            return None
        try:
            row = repos.inference.latest_snapshot()
        except Exception:  # noqa: BLE001 - optional S17 storage
            return None
        if row is None:
            return None
        return SnapshotAssembler._decode(row)

    def snapshot_v3(self) -> InferenceSnapshot:
        """Serve the v3 ``InferenceSnapshot`` (used by ``/snapshot?v=3``).

        Dev.44 E2: a confirmed numeric stored record for a placed subject is
        merged into the read view when a persisted/assembled snapshot does not
        yet carry that subject (the restart/first-publish case).  The stored
        snapshot row itself is never mutated; the merged view is a validated
        copy.  Subjects the snapshot already carries—including honest
        ``shared_ct_mapping_unconfirmed`` placeholders—are left untouched.
        """
        snapshot = self._v3_snapshot()
        if snapshot is None:
            raise NotFound("no v3 inference snapshot has been published")
        confirmed = self._neutralise_stale_estimates(
            self._with_display_names(self._confirmed_stored_estimates()), snapshot
        )
        base = list(snapshot.device_estimates)
        merged = self._override_placeholder(base, confirmed)
        # Dev.65 Rule A / F4: a published numeric row older than the subject's
        # newest concrete stored record is demoted in the read view (never
        # mutated in the stored snapshot), so no stale watt survives a newer
        # concrete blocker.
        merged = self._demote_numeric_over_newest_concrete(merged)
        # Dev.66 E2: /snapshot placeholder rows agree with /devices on the
        # normalised newest-record reason (scene + shared -> multi_light_scene;
        # scene + negative stays; plain shared stays; implausible stays).
        merged = self._reconcile_placeholder_reasons(merged)
        # Dev.68 item 449: a placed load whose newest stored interpretation
        # record is a concrete blocker is surfaced as an honest UNKNOWN
        # placeholder even when the published snapshot omitted it entirely
        # (the live closet row: 23 placed vs 22 snapshot rows), exactly as
        # /devices already serves it.  Never mutates the persisted snapshot.
        merged = self._with_placed_concrete_placeholders(merged, snapshot)
        stale = self._stale_readers_in(snapshot)
        if stale:
            merged = [_neutralise_stale_read_row(e, stale) for e in merged]
        # Dev.63 item 406: a subject whose active mapping places a light fixture
        # on a declared non-lighting CT never publishes numeric watts.  Runs
        # before reconciliation so the withheld point is not counted.  Dev.64
        # item 410: the row's own source readers classify it too, so a carried
        # stored estimate survives a retired mapping edge as withheld.
        implausible = self._implausible_ct_map(merged)
        if implausible:
            merged = self._withhold_implausible_estimates(merged, implausible)
        # Dev.46 A1 follow-up: the read view always closes the balance against
        # mains, even when the persisted snapshot already carries every
        # estimate and therefore needed no hydration merge above.  The root
        # residual alone misses nested child residuals, so a live multi-level
        # snapshot returned with balance_error > 0 (main 2670.587, identified
        # 373.175, root residual 2073.523).  ``residual_estimates`` stay raw.
        reconciliation = _reconcile_published(
            snapshot.reconciliation,
            merged,
            snapshot.group_estimates,
            snapshot.residual_estimates,
            (),
            close_residual=True,
        )
        # Dev.54 F1: presentation freshness decays by real age against the
        # snapshot instant; the stored snapshot row and estimate cache stay raw.
        merged = self._decay_read_freshness(merged, snapshot)
        # Dev.58 F-A: non-numeric UNKNOWN rows carry no per-estimate confidence.
        merged = _clear_unknown_confidence(merged)
        # Dev.66 E3: /snapshot rows carry the same display names as /devices;
        # absent names leave rows untouched.  A read view whose rows already
        # match the persisted snapshot returns the original object, keeping the
        # dev.54/dev.46 identity pins; rows still missing their label are
        # copied (the stored snapshot is never mutated).
        # Dev.66 E3: /snapshot rows carry the same display names as /devices;
        # absent names leave rows untouched (object identity preserved when
        # names/reasons are unchanged).
        merged = self._with_display_names(merged)
        merged_unchanged = len(merged) == len(base) and all(
            new is old for new, old in zip(merged, base, strict=False)
        )
        if merged_unchanged and reconciliation == snapshot.reconciliation:
            return snapshot
        updates: dict[str, Any] = {"reconciliation": reconciliation}
        if not merged_unchanged:
            updates["device_estimates"] = merged
        return snapshot.model_copy(update=updates)

    def _device_display_names(self) -> dict[str, str]:
        """Human device names from ``physical_devices``, for read-time enrichment.

        ``DeviceEstimate.display_name`` is presentation metadata (contract
        4.2.0, additive) and is not persisted in the snapshot, so it is filled
        here from the active entity table on read.  Only non-empty trimmed names
        qualify; any storage failure degrades to no enrichment rather than
        failing the read, and the snapshot content itself is never modified.
        """
        db = getattr(self, "db", None)
        repos = getattr(db, "repos", None)
        entities = getattr(repos, "entities", None)
        if entities is None:
            return {}
        try:
            rows = entities.devices()
        except Exception:  # noqa: BLE001 - display metadata only
            return {}
        names: dict[str, str] = {}
        for row in rows or ():
            if not isinstance(row, Mapping):
                continue
            device_id = row.get("device_id")
            name = row.get("name")
            if isinstance(device_id, str) and isinstance(name, str):
                label = name.strip()
                if label:
                    names[device_id] = label
        return names

    def _with_display_names(self, estimates: Sequence[DeviceEstimate]) -> list[DeviceEstimate]:
        names = self._device_display_names()
        if not names:
            return list(estimates)
        enriched: list[DeviceEstimate] = []
        for estimate in estimates:
            label = names.get(estimate.subject_id)
            if label and estimate.display_name != label:
                enriched.append(estimate.model_copy(update={"display_name": label}))
            else:
                enriched.append(estimate)
        return enriched

    #: Reason carried by a known linked device with no active mapping edge.
    UNPLACED_REASON = "unplaced_no_mapping_edge"
    #: Reason carried by a multi-behavioural scene member placeholder (dev.62).
    SCENE_REASON = "multi_light_scene"
    #: Reason carried by a placed load with no published estimate yet (dev.41).
    #: Additive string value of the existing optional ``unavailable_reason``
    #: field; no contract version bump.
    NOT_YET_ESTIMATED_REASON = "not_yet_estimated"
    #: Reason carried by a measured direct reading whose reader is stale or
    #: missing (dev.46).  Additive string value of the existing optional
    #: ``unavailable_reason`` field; no contract version bump.
    STALE_MEASURED_REASON = "stale_reader_measurement"

    @staticmethod
    def _stale_readers_in(snapshot: InferenceSnapshot | None) -> set[str]:
        """Reader ids a published snapshot marks stale/missing right now."""
        out: set[str] = set()
        if snapshot is None:
            return out
        for entry in snapshot.stale_sources or ():
            reader = str(entry).split(":", 1)[0].strip()
            if reader:
                out.add(reader)
        quality = snapshot.system_quality
        channels = getattr(quality, "channels", None) or {}
        if isinstance(channels, Mapping):
            for reader, entry in channels.items():
                status = (
                    entry.get("status")
                    if isinstance(entry, Mapping)
                    else getattr(entry, "status", None)
                )
                if str(status or "").lower() in ("bad", "degraded", "stale", "missing"):
                    out.add(str(reader))
        return out

    def _implausible_ct_map(
        self, estimates: Sequence[DeviceEstimate] | None = None
    ) -> dict[tuple[str, str, str], str]:
        """Cells in a declared CT class contradiction (dev.63 item 406).

        Reads the active mapping edges, endpoint labels and open HA links and
        returns ``{(row_kind, subject_id, reader_id): declared_label}``.  Any
        missing source or broken read degrades to an empty map (old behaviour);
        this pure read never raises and is never cached, so an edge or link
        write is observed immediately.

        Dev.64 item 410: supplied ``estimates`` also contribute the readers
        cited by their own ``source_reader_ids``, so a carried/persisted row
        whose contradicting mapping edge was retired by the startup repair
        stays classified.
        """
        try:
            version_getter = getattr(self, "_matrix_version_id", None)
            version_id = version_getter() if callable(version_getter) else ""
            from .ct_guard import implausible_ct_map

            return implausible_ct_map(
                getattr(self, "db", None), version_id, estimates=estimates
            )
        except Exception:  # noqa: BLE001 - metadata failure never classifies
            return {}

    @staticmethod
    def _withheld_ct_estimate(estimate: DeviceEstimate) -> DeviceEstimate:
        """Withhold a numeric estimate on a declared CT class contradiction."""
        from ..electrical.ct_class import IMPLAUSIBLE_CT_REASON

        return estimate.model_copy(
            update={
                "point_w": None,
                "bounds": Bounds(lower_w=0.0, upper_w=None, basis="non_negativity"),
                "status": EstimateStatus.UNKNOWN,
                "identifiability": IdentifiabilityStatus.INSUFFICIENT_EVIDENCE,
                "method": InferenceMethod.NONE,
                "confidence": ConfidenceVectorV3(),
                "source_reader_ids": [],
                "provisional": False,
                "unavailable_reason": IMPLAUSIBLE_CT_REASON,
            }
        )

    def _withhold_implausible_estimates(
        self,
        estimates: Sequence[DeviceEstimate],
        implausible: Mapping[tuple[str, str, str], str],
    ) -> list[DeviceEstimate]:
        """Apply the class-contradiction read-layer withholding to rows.

        A contradicted row keeps its identity/display metadata and every other
        field; only the watt claim, status/confidence and reason are withheld.
        Classification is per (row_kind, subject) from the active mapping, so a
        subject placed on a declared non-lighting reader cannot publish a
        number from any stored snapshot/record.  Non-contradicted rows keep
        object identity.
        """
        if not implausible:
            return list(estimates)
        flagged: set[tuple[str, str]] = {
            (str(kind), str(subject_id)) for (kind, subject_id, _reader) in implausible
        }
        out: list[DeviceEstimate] = []
        for estimate in estimates:
            kind = str(getattr(estimate, "subject_kind", "") or "device")
            if (kind, str(estimate.subject_id)) in flagged:
                out.append(self._withheld_ct_estimate(estimate))
            else:
                out.append(estimate)
        return out

    def _neutralise_stale_estimates(
        self, estimates: Sequence[DeviceEstimate], snapshot: InferenceSnapshot | None
    ) -> list[DeviceEstimate]:
        stale = self._stale_readers_in(snapshot)
        if not stale:
            return list(estimates)
        return [_neutralise_stale_read_row(estimate, stale) for estimate in estimates]
    #: Concrete reasons a placeholder row may reuse verbatim from the subject's
    #: newest stored interpretation record (dev.43, item 242/243).  Additive
    #: values of the existing open ``unavailable_reason`` string; no field or
    #: contract bump.  Any other stored reason (e.g. a positive row, ``None``,
    #: or an internal runtime reason) leaves the generic placeholder string.
    CONCRETE_RECORD_REASONS = frozenset(
        {
            "off_transition_identified",
            "shared_ct_mapping_unconfirmed",
            "negative_estimate",
            "multi_light_scene",
            # Dev.44 item 256/257 (E4): the live negative-transition publication
            # reason was omitted, so /devices still said ``not_yet_estimated``
            # while /devices/{id} detail showed it.  Additive string value of
            # the existing open ``unavailable_reason`` field; no contract bump.
            "negative_transition_published_as_unknown",
        }
    )
    #: Placeholder reasons a stored confirmed numeric estimate may replace.
    #: AT-17: an UNKNOWN row with no reason (or an unknown stale/missing
    #: blocker) is an absent reading, never a replaceable placeholder.
    PLACEHOLDER_REASONS = CONCRETE_RECORD_REASONS | frozenset(
        {NOT_YET_ESTIMATED_REASON}
    )

    def _unplaced_devices(
        self, *, include_toggles: bool = True, snapshot: Any = None
    ) -> list[dict[str, Any]]:
        """Linked physical devices with no active mapping edge (item 221).

        These are loads the engine already knows and links to Home Assistant
        entities, but which no in-force mapping edge places on a reader.  They
        are reported as known-unplaced (name, linked entities, recent toggle
        count) instead of vanishing from the tree and the device detail.
        Degrades to an empty list without a snapshot/DB.

        Dev.46: ``include_toggles=False`` skips the per-device recent-HA-event
        query.  The estimate rows on ``/devices`` (and ``/devices/{id}``) never
        carry a toggle count, and running one query per unplaced device made
        that read an N+1 (7 s live).  ``panel_tree`` and ``_unplaced_devices()``
        keep the count by default.

        Dev.51: ``snapshot`` is the one captured by :meth:`devices_v3`; without
        it this reads the current snapshot as before.
        """
        if snapshot is None:
            snapshot = self._v3_snapshot()
        if snapshot is None:
            return []
        db = getattr(self, "db", None)
        repos = getattr(db, "repos", None)
        entities = getattr(repos, "entities", None)
        if entities is None:
            return []
        try:
            device_rows = entities.devices()
            link_rows = entities.links()
        except Exception:  # noqa: BLE001 - optional storage
            return []
        try:
            mapping_repo = repos.mapping
            edges = mapping_repo.mapping_edges(self._matrix_version_id())
        except Exception:  # noqa: BLE001 - no mapping version yet
            edges = []
        mapped: set[str] = set()
        for row in edges or ():
            if not isinstance(row, Mapping):
                continue
            kind = str(row.get("subject_kind") or "")
            lifecycle = str(row.get("lifecycle") or "")
            if kind not in ("device", "component") or lifecycle in ("rejected", "retired"):
                continue
            if row.get("valid_until"):
                continue
            subject = row.get("subject_id")
            if subject:
                mapped.add(str(subject))
        linked: dict[str, list[str]] = {}
        for row in link_rows or ():
            if not isinstance(row, Mapping):
                continue
            if str(row.get("target_kind") or "") != "device" or row.get("valid_until"):
                continue
            target = str(row.get("target_id") or "")
            entity_id = str(row.get("entity_id") or "")
            if not target or not entity_id:
                continue
            bucket = linked.setdefault(target, [])
            if entity_id not in bucket:
                bucket.append(entity_id)
        # Dev.65 Rule B: an unplaced load whose carried estimate is classified as
        # an implausible CT class contradiction keeps that reason instead of
        # pretending it merely lacks a mapping edge.  Classification needs the
        # raw/read-view estimate rows (the withheld read row has empty
        # ``source_reader_ids`` and its mapping edge is retired).
        implausible_subjects = self._unplaced_implausible_subjects(snapshot)
        out: list[dict[str, Any]] = []
        for row in sorted(device_rows or (), key=lambda r: str(r.get("device_id") or "")):
            if not isinstance(row, Mapping) or row.get("retired_at"):
                continue
            device_id = str(row.get("device_id") or "")
            if not device_id or device_id in mapped or device_id not in linked:
                continue
            label = str(row.get("name") or "").strip() or device_id
            entities_for_device = sorted(linked[device_id])
            from ..electrical.ct_class import IMPLAUSIBLE_CT_REASON

            reason = (
                IMPLAUSIBLE_CT_REASON
                if device_id in implausible_subjects
                else self.UNPLACED_REASON
            )
            out.append(
                {
                    "device_id": device_id,
                    "label": label,
                    "entities": entities_for_device,
                    "recent_toggles": (
                        self._recent_toggle_count(entities_for_device)
                        if include_toggles
                        else 0
                    ),
                    "reason": reason,
                }
            )
        return out

    def _unplaced_implausible_subjects(self, snapshot: Any = None) -> set[str]:
        """Device ids whose carried estimate is a CT class contradiction (Rule B)."""
        estimates: list[Any] = []
        seen_ids: set[int] = set()
        for source in (
            snapshot,
            self._raw_snapshot_or_none(),
        ):
            if source is None:
                continue
            for estimate in getattr(source, "device_estimates", ()) or ():
                if id(estimate) in seen_ids:
                    continue
                seen_ids.add(id(estimate))
                estimates.append(estimate)
        if not estimates:
            return set()
        implausible = self._implausible_ct_map(estimates)
        subjects: set[str] = set()
        for kind, subject, _reader in implausible:
            if str(kind) in ("device", "component"):
                subjects.add(str(subject))
        return subjects

    def _raw_snapshot_or_none(self) -> Any:
        getter = getattr(self, "_v3_snapshot", None)
        if not callable(getter):
            return None
        try:
            return getter()
        except Exception:  # noqa: BLE001 - no published snapshot yet
            return None

    def _recent_toggle_count(self, entity_ids: Sequence[str]) -> int:
        """Count recent on/off state changes of the device's linked entities."""
        events = self._recent_events_for_entities(entity_ids, limit=200)
        return sum(1 for event in events if _is_toggle(event))

    def _recent_events_for_entities(
        self, entity_ids: Sequence[str], *, limit: int = 20
    ) -> list[dict[str, Any]]:
        if not entity_ids:
            return []
        db = getattr(self, "db", None)
        repos = getattr(db, "repos", None)
        evidence = getattr(repos, "evidence", None) if repos is not None else None
        reader = getattr(evidence, "ha_events_for_entities", None)
        if not callable(reader):
            return []
        try:
            rows = reader(list(entity_ids), limit=max(1, int(limit)))
        except Exception:  # noqa: BLE001 - never fail a read on optional evidence
            return []
        out: list[dict[str, Any]] = []
        for row in rows or ():
            if not isinstance(row, Mapping):
                continue
            out.append(
                {
                    "event_id": str(row.get("event_id") or ""),
                    "entity_id": str(row.get("entity_id") or ""),
                    "observed_at": _iso_value(row.get("observed_at")),
                    "from_state": row.get("from_state"),
                    "to_state": row.get("to_state"),
                    "context_id": row.get("context_id"),
                    "linked": bool(row.get("linked")),
                }
            )
        return out

    def device_recent_events(self, device_id: str, *, limit: int = 20) -> list[dict[str, Any]]:
        """Recent HA events of the entities linked to one device (item 221)."""
        db = getattr(self, "db", None)
        repos = getattr(db, "repos", None)
        entities = getattr(repos, "entities", None)
        if entities is None or not device_id:
            return []
        try:
            links = entities.links()
        except Exception:  # noqa: BLE001
            return []
        wanted = sorted(
            {
                str(row.get("entity_id"))
                for row in links or ()
                if isinstance(row, Mapping)
                and str(row.get("target_kind") or "") == "device"
                and str(row.get("target_id") or "") == str(device_id)
                and not row.get("valid_until")
                and row.get("entity_id")
            }
        )
        return self._recent_events_for_entities(wanted, limit=limit)

    def _placeholder_updated_at(self, snapshot: Any = None) -> datetime:
        """Deterministic ``updated_at`` for read-layer placeholder rows (dev.48).

        Placeholders are derived from the published snapshot, so they take its
        ``computed_at``: ``/devices``, ``/devices/{id}`` and repeated reads
        stay identical for one snapshot.  Only when no snapshot timestamp is
        available does it fall back to the clock (never wall time in tests).

        Dev.51: pass the snapshot captured once by :meth:`devices_v3` so a
        publish mid-request cannot stamp one read's placeholders with two
        different instants; without an argument it reads the current snapshot.
        """
        if snapshot is None:
            getter = getattr(self, "_v3_snapshot", None)
            if callable(getter):
                try:
                    snapshot = getter()
                except Exception:  # noqa: BLE001 - fallback is the clock
                    snapshot = None
        stamp = getattr(snapshot, "computed_at", None)
        if isinstance(stamp, datetime):
            return stamp
        now = self._clock() if callable(getattr(self, "_clock", None)) else None
        if now is None:
            from ..contracts import utcnow

            now = utcnow()
        return now

    def _known_unplaced_estimates(self, snapshot: Any = None) -> list[DeviceEstimate]:
        rows = self._unplaced_devices(include_toggles=False, snapshot=snapshot)
        if not rows:
            return []
        try:
            versions_raw = self._matrix_versions()
            versions = VersionTriple(**versions_raw)
        except Exception:  # noqa: BLE001
            versions = VersionTriple(
                topology_version_id="topo-1",
                mapping_version_id="map-1",
                model_set_id="mset-unknown",
            )
        now = self._placeholder_updated_at(snapshot)
        out: list[DeviceEstimate] = []
        for row in rows:
            try:
                out.append(
                    DeviceEstimate(
                        subject_kind="device",
                        subject_id=str(row["device_id"]),
                        display_name=str(row["label"]),
                        point_w=None,
                        bounds=Bounds(lower_w=0.0, upper_w=None, basis="non_negativity"),
                        status=EstimateStatus.UNKNOWN,
                        identifiability=IdentifiabilityStatus.INSUFFICIENT_EVIDENCE,
                        method=InferenceMethod.NONE,
                        confidence=ConfidenceVectorV3(),
                        source_reader_ids=[],
                        evidence_refs=[],
                        versions=versions,
                        updated_at=now,
                        unavailable_reason=str(
                            row.get("reason") or self.UNPLACED_REASON
                        ),
                    )
                )
            except Exception:  # noqa: BLE001 - honest absence, never a 500
                continue
        return out

    @staticmethod
    def _subject_text(value: Any) -> str:
        if isinstance(value, bytes):
            try:
                return value.decode("utf-8").strip()
            except Exception:  # noqa: BLE001 - malformed text is not an id
                return ""
        return str(value or "").strip()

    def _placed_subjects(self) -> list[tuple[str, str, str | None]]:
        """Non-retired physical devices/components with an active mapping edge.

        Returns ``(subject_kind, subject_id, display_name)`` sorted by subject
        id.  Degrades to an empty list when storage or mapping is unavailable.
        """
        db = getattr(self, "db", None)
        repos = getattr(db, "repos", None)
        entities = getattr(repos, "entities", None)
        mapping_repo = getattr(repos, "mapping", None)
        if entities is None or mapping_repo is None:
            return []
        version_getter = getattr(self, "_matrix_version_id", None)
        try:
            version_id = version_getter() if callable(version_getter) else "map-1"
            edges = mapping_repo.mapping_edges(version_id)
        except Exception:  # noqa: BLE001 - no mapping version yet
            return []
        placed: set[tuple[str, str]] = set()
        for row in edges or ():
            if not isinstance(row, Mapping):
                continue
            kind = str(row.get("subject_kind") or "")
            lifecycle = str(row.get("lifecycle") or "")
            if kind not in ("device", "component") or lifecycle in ("rejected", "retired"):
                continue
            if row.get("valid_until"):
                continue
            subject = self._subject_text(row.get("subject_id"))
            if subject:
                placed.add((kind, subject))
        if not placed:
            return []
        try:
            device_rows = entities.devices()
        except Exception:  # noqa: BLE001 - optional storage
            return []
        names: dict[str, str | None] = {}
        retired_devices: set[str] = set()
        for row in device_rows or ():
            if not isinstance(row, Mapping):
                continue
            device_id = self._subject_text(row.get("device_id"))
            if not device_id:
                continue
            if row.get("retired_at"):
                retired_devices.add(device_id)
                continue
            label = row.get("name")
            names[device_id] = (
                label.strip() if isinstance(label, str) and label.strip() else None
            )
        component_names: dict[str, tuple[str, str | None]] = {}
        get_components = getattr(entities, "components", None)
        if callable(get_components):
            try:
                component_rows = get_components()
            except Exception:  # noqa: BLE001 - components are optional
                component_rows = []
            for row in component_rows or ():
                if not isinstance(row, Mapping):
                    continue
                component_id = self._subject_text(row.get("component_id"))
                if not component_id:
                    continue
                parent = self._subject_text(row.get("device_id"))
                if parent in retired_devices:
                    continue
                label = row.get("name")
                component_names[component_id] = (
                    parent,
                    label.strip() if isinstance(label, str) and label.strip() else None,
                )
        out: list[tuple[str, str, str | None]] = []
        seen: set[tuple[str, str]] = set()
        for kind, subject in sorted(placed, key=lambda item: (item[1], item[0])):
            if (kind, subject) in seen:
                continue
            if kind == "device":
                if subject not in names:
                    continue
                display_name = names[subject]
            else:
                component = component_names.get(subject)
                if component is None:
                    continue
                display_name = component[1]
            seen.add((kind, subject))
            out.append((kind, subject, display_name))
        out.sort(key=lambda item: (item[1], item[0]))
        return out

    def _reconcile_placeholder_reasons(
        self, estimates: list[DeviceEstimate]
    ) -> list[DeviceEstimate]:
        """Align a placeholder snapshot row's reason with the newest record.

        Dev.45: the runtime publishes a negative-transition placeholder with
        ``negative_transition_published_as_unknown``, while the read layer of
        the newest stored record can identify the transition
        (``off_transition_identified``) or a scene negative
        (``negative_estimate``).  ``/devices`` and ``/devices/{id}`` follow the
        newest stored record when the snapshot row carries no point, so the
        list, the detail and the flattened newest ``/devices/{id}/records``
        entry agree.  The published snapshot itself is never mutated.
        """
        reasons = self._estimate_read_maps()[1]
        if not reasons:
            return estimates
        out: list[DeviceEstimate] = []
        for estimate in estimates:
            if (
                estimate.point_w is None
                and estimate.status == EstimateStatus.UNKNOWN
                and estimate.unavailable_reason in (
                    "negative_transition_published_as_unknown",
                    "shared_ct_mapping_unconfirmed",
                    "negative_estimate",
                    "off_transition_identified",
                    "multi_light_scene",
                )
            ):
                concrete = reasons.get(str(estimate.subject_id))
                if concrete and concrete != estimate.unavailable_reason:
                    estimate = estimate.model_copy(
                        update={"unavailable_reason": concrete}
                    )
            out.append(estimate)
        return out

    def _override_placeholder(
        self,
        estimates: list[DeviceEstimate],
        confirmed: Sequence[DeviceEstimate],
    ) -> list[DeviceEstimate]:
        """Replace placeholder rows with confirmed numeric stored estimates.

        Dev.45: the latest snapshot may hold an honest placeholder (e.g.
        ``shared_ct_mapping_unconfirmed``) for a subject whose stored record
        has a real confirmed numeric point.  The confirmed estimate replaces it
        in place (never beside it, and never hiding a published point).
        """
        if not confirmed:
            return estimates
        by_subject = {estimate.subject_id: estimate for estimate in confirmed}
        if not by_subject:
            return estimates
        out: list[DeviceEstimate] = []
        replaced: set[str] = set()
        for estimate in estimates:
            replacement = by_subject.get(estimate.subject_id)
            if replacement is not None and _is_replaceable_placeholder(estimate):
                out.append(replacement)
                replaced.add(estimate.subject_id)
                continue
            out.append(estimate)
        present = {estimate.subject_id for estimate in out}
        for subject_id, replacement in by_subject.items():
            if subject_id not in present and subject_id not in replaced:
                out.append(replacement)
        return out

    @classmethod
    def _normalized_record_reason(
        cls, reason: Any, is_scene: bool
    ) -> str | None:
        """Read-layer reason for a subject's newest stored record (dev.65 Rule C).

        * a generic/absent reason stays ``None`` (``not_yet_estimated`` is the
          placeholder string, never a concrete record reason);
        * a multi-light scene member carrying ``shared_ct_mapping_unconfirmed``
          or no reason reads ``multi_light_scene`` (the scene blocker wins);
        * a scene ``negative_estimate`` keeps ``negative_estimate`` (the strip
          row of a scene);
        * any other concrete reason stays as stored; a non-scene shared reason
          keeps ``shared_ct_mapping_unconfirmed``.
        """
        text = reason if isinstance(reason, str) and reason else None
        if text == cls.NOT_YET_ESTIMATED_REASON:
            text = None
        if is_scene and (
            text is None
            or text == "shared_ct_mapping_unconfirmed"
            or text == cls.SCENE_REASON
        ):
            return cls.SCENE_REASON
        return text

    @classmethod
    def _record_entry_is_newest_concrete(
        cls, entry: Mapping[str, Any], reason: str | None, is_scene: bool
    ) -> bool:
        """True when the newest record states a concrete blocker (Rule A)."""
        if reason in cls.CONCRETE_RECORD_REASONS:
            return True
        return is_scene is True

    def _demote_numeric_over_newest_concrete(
        self, estimates: Sequence[DeviceEstimate]
    ) -> list[DeviceEstimate]:
        """Read-view demotion of a numeric row older than a concrete record (F4).

        The newest stored interpretation record is truth.  When a published /
        carried numeric row is strictly older than the subject's newest concrete
        stored record, the read view publishes the honest placeholder instead
        (never a stale watt, never a mutation of the stored snapshot).  Rows
        whose own ``updated_at`` is equal to or newer than the newest record
        are kept.
        """
        try:
            state = self._estimate_read_state()
        except Exception:  # noqa: BLE001 - optional evidence never fails a read
            return list(estimates)
        concrete = state.get("newest_concrete") or {}
        if not concrete:
            return list(estimates)
        stamps = state.get("newest_at") or {}
        out: list[DeviceEstimate] = []
        for estimate in estimates:
            subject = str(getattr(estimate, "subject_id", "") or "")
            if subject not in concrete:
                out.append(estimate)
                continue
            record_stamp = _parse_iso_instant(stamps.get(subject))
            row_stamp = _parse_iso_instant(getattr(estimate, "updated_at", None))
            if row_stamp is None or record_stamp is None:
                out.append(estimate)
                continue
            if row_stamp >= record_stamp:
                out.append(estimate)
                continue
            if estimate.point_w is None:
                out.append(estimate)
                continue
            raw_reason = concrete[subject]
            reasons = state.get("reasons") or {}
            normalized = reasons.get(subject)
            if not isinstance(normalized, str) or not normalized:
                normalized = self._normalized_record_reason(
                    raw_reason if isinstance(raw_reason, str) else None,
                    bool((state.get("scenes") or {}).get(subject)),
                )
            reason = (
                normalized
                if isinstance(normalized, str) and normalized
                else self.SCENE_REASON
            )
            out.append(
                estimate.model_copy(
                    update={
                        "point_w": None,
                        "bounds": Bounds(
                            lower_w=0.0, upper_w=None, basis="non_negativity"
                        ),
                        "status": EstimateStatus.UNKNOWN,
                        "identifiability": IdentifiabilityStatus.INSUFFICIENT_EVIDENCE,
                        "method": InferenceMethod.NONE,
                        "confidence": ConfidenceVectorV3(),
                        "source_reader_ids": [],
                        "evidence_refs": [],
                        "provisional": False,
                        "unavailable_reason": reason,
                        "updated_at": record_stamp,
                    }
                )
            )
        return out

    def _concrete_record_reason(self, subject_id: str) -> str | None:
        """Concrete ``unavailable_reason`` on a subject's newest stored record.

        Dev.43: a placeholder row reuses the honest reason the newest stored
        interpretation record already carries (e.g.
        ``shared_ct_mapping_unconfirmed``, ``off_transition_identified``,
        ``negative_estimate``, ``multi_light_scene``) instead of always saying
        ``not_yet_estimated``.  Read-only through the evidence repository; a
        missing repo, a missing method, a read error or an entry without a
        recognised string degrades to ``None`` (the generic placeholder string
        stays).  Never returns the generic string itself and never invents one.
        """
        reason = self._record_entry_reason(subject_id)
        if reason in self.CONCRETE_RECORD_REASONS:
            return reason
        if self._record_entry_is_scene(subject_id):
            # Dev.62/dev.65: a placeheld member of a multi-behavioural scene
            # whose newest stored record carries the flat ``is_scene_estimate``
            # flag (with or without a shared reason) is a scene step, not
            # "not yet estimated".
            return self.SCENE_REASON
        return None

    def _stored_confirmed_estimate(
        self, subject_id: str
    ) -> DeviceEstimate | None:
        """Newest confirmed numeric estimate for a placed subject (dev.44 E2).

        A positive/zero confirmed stored interpretation record (``estimated``
        with identifiability ``identifiable`` or a ``measured`` direct reading)
        is real evidence and must not be hidden behind a generic
        ``not_yet_estimated`` placeholder.  The newest confirmed record wins;
        if a subject's absolute newest record is a provisional/unknown row
        (the live dev.44 plug shape: an initial provisional row followed by a
        confirmed measured row), the newest confirmed measured/estimated row
        is used so a zero-watt measured plug is not labelled "not yet
        estimated".  Missing repositories, errors, absent records and records
        without a numeric point still return ``None``.

        Dev.45: the subject's newest entries are read through the evidence
        repository (which walks the indexed subject chain past any number of
        newer non-numeric rows) and cached per write generation, so a
        ``/devices`` poll does not rescan every subject.
        """
        return self._confirmed_estimate_map().get(str(subject_id))

    @staticmethod
    def _record_entry_is_confirmed_numeric(entry: Mapping[str, Any]) -> bool:
        status = entry.get("record_status", entry.get("status"))
        if str(status or "").lower() != "confirmed":
            return False
        point = entry.get("point_w")
        if isinstance(point, bool) or not isinstance(point, (int, float)):
            return False
        if not math.isfinite(float(point)) or float(point) < 0.0:
            return False
        estimate_status = str(entry.get("estimate_status") or "").lower()
        if estimate_status not in ("estimated", "measured"):
            return False
        ident = str(entry.get("identifiability") or "").lower()
        if ident != IdentifiabilityStatus.IDENTIFIABLE.value:
            return False
        reason = entry.get("unavailable_reason")
        if isinstance(reason, str) and reason:
            return False
        if entry.get("provisional"):
            return False
        if estimate_status == "measured":
            method = str(entry.get("method") or "").lower()
            if method != InferenceMethod.DIRECT_READING.value:
                return False
        return True

    def _estimate_from_stored_record(
        self, entry: Mapping[str, Any]
    ) -> DeviceEstimate | None:
        """Rebuild a validated ``DeviceEstimate`` from a stored record entry."""
        nested = entry.get("estimate")
        source: dict[str, Any] = (
            dict(nested) if isinstance(nested, Mapping) else {}
        )
        if not source:
            # Fall back to the flat entry fields when the nested estimate is
            # absent (partial/legacy entries).
            source = {
                "subject_kind": "device",
                "subject_id": entry.get("device_id", entry.get("subject_id")),
                "display_name": entry.get("display_name"),
                "point_w": entry.get("point_w"),
                "bounds": entry.get("bounds"),
                "status": entry.get("estimate_status"),
                "identifiability": entry.get("identifiability"),
                "group_id": entry.get("group_id"),
                "level": entry.get("level"),
                "method": entry.get("method"),
                "allocation_rule": entry.get("allocation_rule"),
                "confidence": entry.get("confidence") or {},
                "source_reader_ids": list(entry.get("source_reader_ids") or []),
                "evidence_refs": list(entry.get("evidence_refs") or []),
                "versions": entry.get("versions"),
                "model_version_id": entry.get("model_version_id"),
                "updated_at": entry.get("updated_at"),
                "provisional": bool(entry.get("provisional", False)),
                "unavailable_reason": entry.get("unavailable_reason"),
            }
        if not source.get("subject_id"):
            return None
        # A measured row without its single source reader can still be rebuilt
        # from the reader id when the stored payload names exactly one reader
        # (some legacy rows flattened source_reader_ids away).
        try:
            from ..storage.repositories.inference import repair_point_bounds

            payload = {
                "device_estimates": [source],
                "group_estimates": [],
            }
            with repair_point_bounds(payload):
                estimate = DeviceEstimate.model_validate(payload["device_estimates"][0])
            return estimate
        except Exception:  # noqa: BLE001 - malformed stored row is skipped
            return None

    def _confirmed_stored_estimates(self) -> list[DeviceEstimate]:
        """Confirmed numeric estimates for every placed subject (dev.44 E2)."""
        confirmed = self._confirmed_estimate_map()
        out: list[DeviceEstimate] = []
        for _kind, subject_id, display_name in self._placed_subjects():
            try:
                estimate = confirmed.get(str(subject_id))
            except Exception:  # noqa: BLE001 - optional evidence
                estimate = None
            if estimate is None:
                continue
            if display_name and estimate.display_name is None:
                estimate = estimate.model_copy(update={"display_name": display_name})
            out.append(estimate)
        return out

    def _estimate_read_maps(
        self,
    ) -> tuple[dict[str, DeviceEstimate], dict[str, str | None]]:
        """Per-subject confirmed numeric estimates and newest record reasons.

        Dev.45: one pass over the placed subjects builds both maps and caches
        them for the database write/reset generation, like
        ``latest_inference_results``.  The reader is the legacy
        ``device_records_from_v3`` when a test monkeypatches/removes it (so the
        dev.43/dev.44 failure-degradation pins stay exact), otherwise the
        subject-index-backed repository read.  Dev.62 adds the newest record's
        flat ``is_scene_estimate`` flag to the same cached pass.
        """
        state = self._estimate_read_state()
        return state["estimates"], state["reasons"]

    def _estimate_entry_needs_confirmed(
        self, newest: Mapping[str, Any] | None
    ) -> bool:
        """Whether ``_estimate_read_state`` needs an older confirmed entry (dev.68).

        A newest concrete blocker already wins (Rule A) and a newest entry that
        is itself confirmed numeric is the estimate the scan would pick first,
        so in both cases the older subject chain is never consumed.
        """
        if not isinstance(newest, Mapping):
            return True
        raw_reason = newest.get("unavailable_reason")
        is_scene = newest.get("is_scene_estimate") is True
        reason = self._normalized_record_reason(raw_reason, is_scene)
        if self._record_entry_is_newest_concrete(newest, reason, is_scene):
            return False
        if not self._record_entry_is_confirmed_numeric(newest):
            return True
        try:
            return self._estimate_from_stored_record(newest) is None
        except Exception:  # noqa: BLE001 - optional optimisation never fails a read
            return True

    def _estimate_read_state(self) -> dict[str, Any]:
        db = getattr(self, "db", None)
        repos = getattr(db, "repos", None)
        evidence = getattr(repos, "evidence", None) if repos is not None else None
        reader = getattr(evidence, "device_records_from_v3", None)
        if not callable(reader):
            return {
                "estimates": {},
                "reasons": {},
                "scenes": {},
                "newest_at": {},
                "newest_concrete": {},
            }
        cache_generation = self._estimate_read_generation()
        if cache_generation is not None and db is not None:
            cached = getattr(db, "_estimate_read_cache", None)
            if (
                isinstance(cached, dict)
                and getattr(db, "_estimate_read_generation", None) == cache_generation
            ):
                return {
                    "estimates": cached.get("estimates", {}),
                    "reasons": cached.get("reasons", {}),
                    "scenes": cached.get("scenes", {}),
                    "newest_at": cached.get("newest_at", {}),
                    "newest_concrete": cached.get("newest_concrete", {}),
                }

        estimates: dict[str, DeviceEstimate] = {}
        reasons: dict[str, str | None] = {}
        scenes: dict[str, bool] = {}
        newest_at: dict[str, Any] = {}
        newest_concrete: dict[str, str | bool] = {}
        bulk = getattr(evidence, "subject_entries_newest_first", None)
        # Honour a test/injected replacement of ``device_records_from_v3``:
        # the class method is the default reader that may use the bulk helper.
        original = getattr(type(evidence), "device_records_from_v3", None)
        if getattr(reader, "__func__", None) is not original:
            bulk = None
        bulk_original = getattr(type(evidence), "subject_entries_newest_first", None)
        bulk_supports_need = getattr(bulk, "__func__", None) is bulk_original
        for _kind, subject_id, _display_name in self._placed_subjects():
            subject = str(subject_id)
            try:
                if not callable(bulk):
                    entries = reader(subject, limit=2000)
                elif bulk_supports_need:
                    entries = bulk(
                        subject,
                        max_rows=2000,
                        need_confirmed=self._estimate_entry_needs_confirmed,
                    )
                else:
                    entries = bulk(subject, max_rows=2000)
            except Exception:  # noqa: BLE001 - optional evidence never fails a read
                entries = None
            if (
                not isinstance(entries, Sequence)
                or isinstance(entries, (str, bytes))
                or not entries
            ):
                reasons[subject] = None
                scenes[subject] = False
                continue
            newest = entries[-1]
            if isinstance(newest, Mapping):
                raw_reason = newest.get("unavailable_reason")
                is_scene = newest.get("is_scene_estimate") is True
                scenes[subject] = is_scene
                reason = self._normalized_record_reason(raw_reason, is_scene)
                reasons[subject] = reason
                stamp = newest.get("created_at") or newest.get("updated_at")
                if stamp is not None:
                    newest_at[subject] = stamp
                if self._record_entry_is_newest_concrete(newest, reason, is_scene):
                    # Dev.65 Rule A: the newest stored interpretation record is
                    # a concrete blocker; an older confirmed numeric record
                    # must never surface over it.
                    newest_concrete[subject] = reason or True
            else:
                reasons[subject] = None
                scenes[subject] = False
            if subject in newest_concrete:
                continue
            # ``entries`` is oldest-first; scan newest-first for the newest
            # confirmed numeric record.
            for entry in reversed(entries):
                if not isinstance(entry, Mapping):
                    continue
                if not self._record_entry_is_confirmed_numeric(entry):
                    continue
                estimate = self._estimate_from_stored_record(entry)
                if estimate is not None:
                    estimates[subject] = estimate
                    break
        if cache_generation is not None and db is not None:
            db._estimate_read_cache = {
                "estimates": estimates,
                "reasons": reasons,
                "scenes": scenes,
                "newest_at": newest_at,
                "newest_concrete": newest_concrete,
            }
            db._estimate_read_generation = cache_generation
        return {
            "estimates": estimates,
            "reasons": reasons,
            "scenes": scenes,
            "newest_at": newest_at,
            "newest_concrete": newest_concrete,
        }

    def _estimate_read_generation(self) -> tuple[int, int] | None:
        db = getattr(self, "db", None)
        if db is None:
            return None
        try:
            return (
                int(getattr(db, "_write_generation", 0)),
                int(getattr(db, "_reset_generation", 0)),
            )
        except Exception:  # noqa: BLE001
            return None

    def _confirmed_estimate_map(self) -> dict[str, DeviceEstimate]:
        return self._estimate_read_maps()[0]

    def _record_entry_reason(self, subject_id: str) -> str | None:
        return self._estimate_read_state()["reasons"].get(str(subject_id))

    def _record_entry_is_scene(self, subject_id: str) -> bool:
        """Flat ``is_scene_estimate`` on the subject's newest stored record."""
        return self._estimate_read_state()["scenes"].get(str(subject_id)) is True

    def _with_placed_concrete_placeholders(
        self,
        estimates: Sequence[DeviceEstimate],
        snapshot: Any = None,
    ) -> list[DeviceEstimate]:
        """Add read-view UNKNOWN placeholders for placed concrete-blocked rows.

        Dev.68 item 449: the published snapshot omitted a placed load whose
        newest stored interpretation record is a concrete blocker (the live
        closet row: ``multi_light_scene``).  ``/devices`` already serves it
        from :meth:`_not_yet_estimated_estimates`; ``/snapshot`` must tell the
        same story (one row per placed subject) without mutating the stored
        snapshot.  Only concrete-reason placed subjects absent from
        ``estimates`` are added; a subject with no concrete record or an
        unplaced subject keeps the previous behaviour, and when there is
        nothing to add the input list is returned untouched (object identity).
        """
        try:
            present = {
                (str(getattr(e, "subject_kind", "") or "device"), str(getattr(e, "subject_id", "") or ""))
                for e in estimates
            }
            present_ids = {str(getattr(e, "subject_id", "") or "") for e in estimates}
            missing = [
                row
                for row in self._placed_subjects()
                if row[1] not in present_ids and (str(row[0]), str(row[1])) not in present
            ]
            if not missing:
                return list(estimates)
            wanted: list[tuple[str, str, str | None]] = []
            for kind, subject_id, display_name in missing:
                try:
                    reason = self._concrete_record_reason(subject_id)
                except Exception:  # noqa: BLE001 - optional evidence
                    reason = None
                if reason in self.CONCRETE_RECORD_REASONS:
                    wanted.append((kind, subject_id, display_name))
            if not wanted:
                return list(estimates)
            # Reuse the exact /devices placeholder builder with only the
            # wanted concrete-blocked subjects included, excluding everything
            # already present and every other placed row.
            wanted_keys = {(str(kind), str(subject)) for kind, subject, _name in wanted}
            exclude = set(present_ids)
            for kind, subject_id, _display_name in self._placed_subjects():
                if (str(kind), str(subject_id)) not in wanted_keys:
                    exclude.add(str(subject_id))
            added = self._not_yet_estimated_estimates(exclude, snapshot)
            if not added:
                return list(estimates)
            return list(estimates) + list(added)
        except Exception:  # noqa: BLE001 - optional metadata never fails a read
            return list(estimates)

    def _not_yet_estimated_estimates(
        self, exclude_ids: set[str] | None = None, snapshot: Any = None
    ) -> list[DeviceEstimate]:
        """Honest read-layer rows for placed loads with no published estimate.

        These rows exist only in ``/devices`` (and ``/devices/{id}``); the
        published snapshot's ``device_estimates`` never carries placeholders.
        Dev.43: the row's ``unavailable_reason`` is the subject's newest stored
        concrete record reason when it has one, else ``not_yet_estimated``.
        Dev.51: ``snapshot`` is the one captured by :meth:`devices_v3`, used
        for the placeholder stamp and the stale-reader check.
        """
        rows = [
            row for row in self._placed_subjects()
            if row[1] not in (exclude_ids or set())
        ]
        if not rows:
            return []
        if snapshot is None:
            snapshot = self._v3_snapshot()
        try:
            versions_raw = self._matrix_versions()
            versions = VersionTriple(**versions_raw)
        except Exception:  # noqa: BLE001
            versions = VersionTriple(
                topology_version_id="topo-1",
                mapping_version_id="map-1",
                model_set_id="mset-unknown",
            )
        now = self._placeholder_updated_at(snapshot)
        captured_stale = self._stale_readers_in(snapshot)
        out: list[DeviceEstimate] = []
        for kind, subject_id, display_name in rows:
            try:
                # Dev.44 E2: a confirmed numeric stored record (estimated or
                # measured, positive or zero-watt) is surfaced as the real
                # numeric estimate rather than hidden behind
                # ``not_yet_estimated``.
                stored = self._stored_confirmed_estimate(subject_id)
                if stored is not None:
                    if display_name and stored.display_name is None:
                        stored = stored.model_copy(
                            update={"display_name": display_name}
                        )
                    out.append(_neutralise_stale_measured(stored, captured_stale))
                    continue
                reason = (
                    self._concrete_record_reason(subject_id)
                    or self.NOT_YET_ESTIMATED_REASON
                )
                out.append(
                    DeviceEstimate(
                        subject_kind=kind,
                        subject_id=subject_id,
                        display_name=display_name,
                        point_w=None,
                        bounds=Bounds(lower_w=0.0, upper_w=None, basis="non_negativity"),
                        status=EstimateStatus.UNKNOWN,
                        identifiability=IdentifiabilityStatus.INSUFFICIENT_EVIDENCE,
                        method=InferenceMethod.NONE,
                        confidence=ConfidenceVectorV3(),
                        source_reader_ids=[],
                        evidence_refs=[],
                        versions=versions,
                        updated_at=now,
                        unavailable_reason=reason,
                    )
                )
            except Exception:  # noqa: BLE001 - honest absence, never a 500
                continue
        return out

    def devices_v3(self) -> list[DeviceEstimate]:
        """Device estimates from the latest v3 snapshot, with display names.

        Linked devices with no active mapping edge follow the published
        estimates as known-unplaced rows, then placed loads that have no
        published estimate yet as honest not-yet-estimated rows (never a
        fabricated watt value).  Placeholder rows live in this read layer
        only; the published snapshot is untouched.
        """
        snapshot = self._v3_snapshot()
        if not snapshot:
            return []
        estimates = self._reconcile_placeholder_reasons(
            self._with_display_names(snapshot.device_estimates)
        )
        # Dev.44 E2 / dev.45: a confirmed numeric stored record for a placed
        # subject is published evidence, not a placeholder.  It replaces an
        # existing placeholder row (never sits beside it) and is surfaced even
        # before the next snapshot publish re-derives it.  Dev.46: a measured
        # reading from a stale/missing reader is not current evidence.
        confirmed = self._neutralise_stale_estimates(
            self._with_display_names(self._confirmed_stored_estimates()), snapshot
        )
        estimates = self._override_placeholder(estimates, confirmed)
        # Dev.65 Rule A / F4: agree with snapshot_v3; a numeric row older than
        # the newest concrete stored record is demoted on every surface.
        estimates = self._demote_numeric_over_newest_concrete(estimates)
        estimates = self._neutralise_stale_estimates(estimates, snapshot)
        present = {estimate.subject_id for estimate in estimates}
        seen = {(estimate.subject_kind, estimate.subject_id) for estimate in estimates}
        for estimate in self._known_unplaced_estimates(snapshot):
            key = (estimate.subject_kind, estimate.subject_id)
            if estimate.subject_id not in present and key not in seen:
                estimates.append(estimate)
                present.add(estimate.subject_id)
                seen.add(key)
        for estimate in self._not_yet_estimated_estimates(present, snapshot):
            key = (estimate.subject_kind, estimate.subject_id)
            if estimate.subject_id not in present and key not in seen:
                estimates.append(estimate)
                present.add(estimate.subject_id)
                seen.add(key)
        # Dev.63 item 406: withhold numeric rows whose active mapping is a
        # declared CT class contradiction (snapshot, stored record or
        # placeholder alike), with the class reason winning over any other.
        # Dev.64 item 410: the rows' own source readers classify carried
        # estimates whose contradicting edge was already retired.
        implausible = self._implausible_ct_map(estimates)
        if implausible:
            estimates = self._withhold_implausible_estimates(estimates, implausible)
        # Dev.54 F1: /devices and /devices/{id} agree with /snapshot on the
        # decayed presentation freshness; the published snapshot is untouched.
        decayed = self._decay_read_freshness(estimates, snapshot)
        # Dev.58 F-A: non-numeric UNKNOWN rows carry no per-estimate confidence.
        return _clear_unknown_confidence(decayed)

    def _pinned_snapshot_by_id(self, snapshot_id: str) -> InferenceSnapshot | None:
        """Decode one persisted snapshot by id (validated), or ``None``.

        Dev.71 item 470: the same stored-snapshot lookup and validated decode
        the pinned matrix drills use (``MappingApiMixin._snapshot_by_id`` /
        :meth:`SnapshotAssembler._decode`), so a pinned device read replays the
        exact persisted snapshot without inventing rows.
        """
        if not snapshot_id:
            return None
        getter = getattr(self, "_snapshot_by_id", None)
        if not callable(getter):
            db = getattr(self, "db", None)
            repo = getattr(getattr(db, "repos", None), "inference", None)
            getter = getattr(repo, "snapshot_by_id", None)
        if not callable(getter):
            return None
        try:
            row = getter(snapshot_id)
        except Exception:  # noqa: BLE001 - unresolvable id falls back to live
            return None
        if row is None:
            return None
        if isinstance(row, InferenceSnapshot):
            return row
        if not isinstance(row, Mapping):
            return None
        try:
            return SnapshotAssembler._decode(row)
        except Exception:  # noqa: BLE001 - bad stored row falls back to live
            return None

    def _pinned_device_row(
        self, device_id: str, snapshot: InferenceSnapshot
    ) -> DeviceEstimate:
        """Apply the snapshot-scoped read-layer honesty to one pinned row.

        Only rules that depend on the pinned snapshot itself run here (display
        name, stale-reader neutralisation, freshness decay against the pin,
        unknown-confidence clearing).  Live stored records newer than the pin
        never contribute: a pinned detail is the snapshot at that instant.
        """
        row = next(
            (e for e in snapshot.device_estimates if e.subject_id == device_id),
            None,
        )
        if row is None:
            raise NotFound(
                f"device {device_id!r} not found in snapshot {snapshot.snapshot_id!r}"
            )
        row = self._with_display_names([row])[0]
        row = _neutralise_stale_read_row(row, self._stale_readers_in(snapshot))
        row = self._decay_read_freshness([row], snapshot)[0]
        row = _clear_unknown_confidence([row])[0]
        # Never publish a row stamp newer than the pinned snapshot instant.
        stamp = _parse_iso_instant(getattr(snapshot, "computed_at", None))
        updated = _parse_iso_instant(getattr(row, "updated_at", None))
        if stamp is not None and (updated is None or updated > stamp):
            row = row.model_copy(update={"updated_at": stamp})
        return row

    def device_v3(self, device_id: str, *, snapshot_id: str | None = None) -> DeviceEstimate:
        """One device estimate, or 404 when the snapshot has no such subject.

        Dev.71 item 470: with ``snapshot_id`` the row comes from that persisted
        snapshot (``updated_at <= snapshot.computed_at``), never from newer live
        stored records.  Without it (or when the id is unknown/unresolvable) the
        live read applies unchanged, the same fallback convention as the pinned
        matrix drills.
        """
        if snapshot_id:
            pinned = self._pinned_snapshot_by_id(snapshot_id)
            if pinned is not None:
                return self._pinned_device_row(device_id, pinned)
        for estimate in self.devices_v3():
            if estimate.subject_id == device_id:
                return estimate
        raise NotFound(f"device {device_id!r} not found in the v3 snapshot")

    def groups_v3(self) -> list[DeviceGroupEstimate]:
        """Group estimates from the latest v3 snapshot."""
        snapshot = self._v3_snapshot()
        return list(snapshot.group_estimates) if snapshot else []

    def group_v3(self, group_id: str) -> DeviceGroupEstimate:
        """One group estimate, or 404 when the snapshot has no such group."""
        for group in self.groups_v3():
            if group.group_id == group_id:
                return group
        raise NotFound(f"group {group_id!r} not found in the v3 snapshot")

    def _provenance_lookup(self, snapshot: InferenceSnapshot) -> Any:
        """Snapshot lookup plus the persisted HA events the snapshot cites.

        An estimate names the HA changes of its event group as ``ha_event``
        refs; the snapshot itself holds no HA events, so they are resolved from
        the S16 ``ha_events_v3`` rows the runtime persists for every published
        group (HB §18 "which event associations contributed?").
        """
        from ..provenance.resolver import SnapshotEvidenceLookup

        extra: dict[str, Any] = {}
        getter = getattr(self, "ha_event_record", None)
        if callable(getter):
            for estimate in (*snapshot.device_estimates, *snapshot.group_estimates):
                for ref in getattr(estimate, "evidence_refs", ()) or ():
                    if getattr(ref, "kind", None) != "ha_event":
                        continue
                    key = f"ha_event:{ref.id}"
                    if key in extra:
                        continue
                    record = getter(ref.id)
                    if record is not None:
                        extra[key] = record
        return SnapshotEvidenceLookup(snapshot, extra=extra)

    def provenance(self, kind: str, identifier: str) -> Any:
        """Answer the HB §18 provenance questions for an estimate or evidence ref.

        ``kind`` is ``device``/``component``/``group`` for an estimate answer, or
        one of the :class:`~wattmosaic_engine.contracts.EvidenceKind` values for
        a raw evidence resolution.
        """
        from ..provenance import ProvenanceResolver

        snapshot = self._v3_snapshot()
        if snapshot is None:
            raise NotFound("no v3 inference snapshot has been published")
        resolver = ProvenanceResolver(snapshot, lookup=self._provenance_lookup(snapshot))
        if kind in ("device", "component"):
            return resolver.for_device(self.device_v3(identifier))
        if kind == "group":
            return resolver.for_group(self.group_v3(identifier))
        # An evidence kind: resolve the typed ref directly.
        from ..contracts import EvidenceRef

        try:
            ref = EvidenceRef(kind=kind, id=identifier)  # type: ignore[arg-type]
        except Exception as exc:  # noqa: BLE001 - invalid kind is a 400
            raise InvalidRequest(f"unknown evidence kind {kind!r}") from exc
        value = resolver.lookup.resolve(ref)
        if value is None:
            raise NotFound(f"evidence {kind}:{identifier} does not resolve")
        return value

    def panel_tree(self, *, include_nesting: bool = False) -> dict[str, Any]:
        """Read-time panel hierarchy built from the active v3 topology (T1).

        The tree is T1's ``primary_display_tree()`` over the active version's
        confirmed CONTAINS edges, with every :class:`MeasurementEndpoint` as a
        reader leaf (:func:`build_display_tree_v3`).  ``include_nesting`` is
        accepted for wire compatibility; nesting proposals are now PROVISIONAL
        edges of the T5 evidence ledger, served by ``/topology/v3``.
        """
        endpoints = self._matrix_endpoints()
        versions = self._matrix_versions()
        graph = self._matrix_topology_graph(endpoints, versions["topology_version_id"])
        devices_by_reader = self._mapped_devices_by_reader(versions["mapping_version_id"])
        tree = build_display_tree_v3(
            graph,
            generated_at=self._clock().isoformat().replace("+00:00", "Z"),
            devices_by_reader=devices_by_reader,
        )
        tree["topology_version"] = versions["topology_version_id"]
        tree["mapping_version"] = versions["mapping_version_id"]
        unplaced_devices = self._unplaced_devices()
        # E6 §1: the panel hierarchy is built from one placement per child at
        # any confidence, not only from STRUCTURAL edges.  The engine owns the
        # derivation; ``structural_links`` tells the panel which links are
        # authoritative H edges (the legacy builder's roots are kept for
        # compatibility and as the fallback).
        ledger = getattr(self, "topology_inference", None)
        report = getattr(ledger, "placements", None) if ledger is not None else None
        if report is not None:
            # dev.69 item 460: a pinned active version owns its placement report;
            # the tree and /topology/v3 read the same source.
            from .topology_api import placement_report_for

            pinned_report = placement_report_for(self)
            if pinned_report is not None:
                report = pinned_report
            # User declarations are authoritative (DEC-10).  The live ledger is
            # seeded from the active version only at startup, so overlay the
            # persisted CONTAINS history at read time; a broken read degrades to
            # the unmodified report, never a 500.
            try:
                from .topology_api import _contains_rows, _edge_row

                report = apply_user_placements(
                    report,
                    [TopologyEdgeV3(**_edge_row(row)) for row in _contains_rows(self.db)],
                )
            except Exception:  # noqa: BLE001 - degraded tree, never a 500
                log.debug("user placement override unavailable for the panel tree", exc_info=True)
            disabled = getattr(getattr(self, "disabled_sensors", None), "endpoint_ids", frozenset())
            report = exclude_readers(report, disabled)
            tree["placements"] = report.as_dict()
            active = [
                (str(e.source_endpoint_id), str(e.target_endpoint_id))
                for e in graph.edges_all
                if str(getattr(e.relation, "value", e.relation)) == "contains"
                and str(getattr(e.lifecycle, "value", e.lifecycle)) == "structural"
            ]
            tree["structural_links"] = active
            tree["roots"] = self._placement_roots(
                graph,
                report,
                active,
                devices_by_reader,
                unplaced_devices=unplaced_devices,
            )
            # The legacy builder counted the legacy projection (panel roots and
            # STRUCTURAL only).  Once ``roots`` is the placement tree, every
            # stat must describe what the panel is actually sent; otherwise the
            # summary cards show e.g. ``panels: 0, unplaced_circuits: 0`` on a
            # live install whose tree has three panels and an unplaced group.
            tree["stats"] = placement_tree_stats(
                tree["roots"],
                endpoints=endpoints,
                same_conductor=[
                    (str(edge.source_endpoint_id), str(edge.target_endpoint_id))
                    for edge in graph.active_edges
                    if str(getattr(edge.relation, "value", edge.relation)) == "same_conductor"
                ],
            )
        disabled = sorted(
            getattr(getattr(self, "disabled_sensors", None), "endpoint_ids", frozenset())
        )
        if disabled:
            tree.setdefault("notes", []).append(
                f"{len(disabled)} sensor{'s' if len(disabled) != 1 else ''} disabled in "
                f"configuration (WM_DISABLED_SENSORS) and hidden: {', '.join(disabled)}"
            )
        tree["disabled_sensors"] = disabled
        # dev.71 item 469: a legacy/unpinned topology version (no pinned snapshot
        # in its metadata) is served live, so placements and edge evidence are
        # recomputed from current evidence.  Label the tree read the same way
        # ``/topology/v3`` labels it so the panel can show the caveat.
        from ..versioning.topology_pin import active_snapshot_from_repo

        repos = getattr(getattr(self, "db", None), "repos", None)
        tree["live_diagnostics"] = (
            active_snapshot_from_repo(getattr(repos, "topology_v3", None)) is None
        )
        return tree

    def _placement_roots(
        self,
        graph: Any,
        report: Any,
        structural_links: Sequence[tuple[str, str]],
        devices_by_reader: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
        *,
        unplaced_devices: Sequence[Mapping[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        """Build the panel hierarchy from placements (E6 §1, ADR-0046).

        Every confidently placed child appears under its single parent
        (:func:`placement_nests`: structural, high/medium band at or above
        ``SCORE_MEDIUM``, or ``both_legs``); a low / ``low_confidence``
        placement (item 222) stays at the top level so the panel agrees with
        the engine's root readers.  A ``both_legs`` child (a 240 V load whose
        leg is not identifiable) is still drawn once, under one deterministic
        primary candidate leg — the candidate not itself nested under another
        candidate when there is one, else the lexicographically first — and
        carries a chip naming every candidate leg; it is never drawn twice
        (dev.41 F2).  Unplaced readers are listed separately under an
        "Unplaced measurements" group.  Devices the active mapping places on a
        reader are appended under that reader (after its sub-circuit children)
        wherever it sits in the tree.  A ``user_root`` placement is drawn at
        the top level; a ``user`` placement carries a chip and is marked
        structural.  This method uses no engine state, so it can be exercised
        unbound with simple stubs.
        """
        labels = {str(e.endpoint_id): str(e.display_name or e.endpoint_id) for e in graph.endpoints}
        # Several monitors name their feed legs "l1"/"l2": a shared name alone
        # cannot tell the user which meter a row is, so it gets the id too.
        name_counts: dict[str, int] = {}
        for name in labels.values():
            name_counts[name.lower()] = name_counts.get(name.lower(), 0) + 1

        def _subtitle(reader: str) -> str | None:
            name = labels.get(reader, reader)
            return reader if name != reader and name_counts.get(name.lower(), 0) > 1 else None

        devices = devices_by_reader or {}
        structural = set(structural_links)
        by_child = getattr(report, "by_child", {}) or {}
        from ..electrical.topology_placement import placement_nests

        children: dict[str, list[str]] = {}
        roots: list[str] = []
        unplaced: list[str] = []
        for reader in sorted(labels):
            placement = by_child.get(reader)
            reason = getattr(placement, "reason", None) if placement is not None else None
            both = tuple(getattr(placement, "both_legs", ()) or ()) if placement is not None else ()
            parent = getattr(placement, "parent", None) if placement is not None else None
            nested = placement_nests(placement)
            if both and parent is None:
                if not nested:
                    # item 222: a low-confidence placement never nests a reader.
                    roots.append(reader)
                    if reason != "user_root":
                        unplaced.append(reader)
                    continue
                # A 240 V child whose leg is not identifiable is drawn ONCE
                # under one deterministic candidate leg, never under both
                # (dev.41 F2); the chip names every candidate.  Prefer a
                # candidate that is not itself nested under another candidate
                # (live shape: L2 and its high-band child sub L1 -> L2), else
                # the sorted first valid candidate.
                candidates = sorted({str(p) for p in both if str(p) in labels and str(p) != reader})
                if not candidates:
                    roots.append(reader)
                    unplaced.append(reader)
                    continue
                primary = candidates[0]
                for candidate in candidates:
                    current = candidate
                    seen_anc: set[str] = set()
                    while current not in seen_anc:
                        seen_anc.add(current)
                        anc_placement = by_child.get(current)
                        anc_parent = (
                            getattr(anc_placement, "parent", None)
                            if anc_placement is not None
                            else None
                        )
                        if anc_parent is None or not placement_nests(anc_placement):
                            break
                        current = str(anc_parent)
                        if current in candidates:
                            break
                    if current not in candidates:
                        primary = candidate
                        break
                children.setdefault(primary, []).append(reader)
                continue
            if not nested:
                roots.append(reader)
                if reason != "user_root":
                    unplaced.append(reader)
                continue
            children.setdefault(str(parent), []).append(reader)

        def _devices(reader: str, depth: int) -> list[dict[str, Any]]:
            return [
                device_node(subject, reader, depth)
                for subject in devices.get(reader, ())
            ]

        def _leg_label(reader: str) -> str:
            # Human display form for a candidate leg id, matching the panel's
            # own ``_labelFromId`` so no raw endpoint id leaks into the chip.
            words = [w for w in reader.replace("-", "_").split("_") if w]
            if not words:
                return reader
            parts: list[str] = []
            for index, word in enumerate(words):
                if index == 0:
                    parts.append(word[:1].upper() + word[1:])
                elif any(ch.isdigit() for ch in word) or len(word) <= 2:
                    parts.append(word.upper())
                else:
                    parts.append(word)
            return " ".join(parts)

        def _both_legs_chip(placement: Any) -> str:
            legs = sorted({_leg_label(str(p)) for p in (getattr(placement, "both_legs", ()) or ())})
            if not legs:
                return "240 V, leg not identifiable"
            if len(legs) == 1:
                return f"240 V, leg not identifiable — {legs[0]}"
            return (
                "240 V, leg not identifiable — either "
                + ", ".join(legs[:-1])
                + " or "
                + legs[-1]
            )

        def _chips(placement: Any) -> list[dict[str, str]]:
            chips: list[dict[str, str]] = []
            if placement is None:
                return chips
            if getattr(placement, "both_legs", ()):
                chips.append({"text": _both_legs_chip(placement), "tone": "warn"})
            if getattr(placement, "band", None) == "low":
                chips.append({"text": "low confidence", "tone": "warn"})
            if getattr(placement, "reason", None) == "user":
                chips.append({"text": "set by you", "tone": "info"})
            return chips

        def node(reader: str, depth: int) -> dict[str, Any]:
            kids = sorted(children.get(reader, ()))
            placement = by_child.get(reader)
            reason = getattr(placement, "reason", None) if placement is not None else None
            return {
                "id": f"reader:{reader}",
                "kind": "circuit",
                "label": labels.get(reader, reader),
                "subtitle": _subtitle(reader),
                "reader_id": reader,
                "depth_hint": depth,
                "band": getattr(placement, "band", None) if placement is not None else None,
                # A root normally has no parent link; an explicit user move to
                # the top level is still a user declaration (ADR-0046).
                "structural": reason == "user",
                "placement_reason": reason,
                "chips": _chips(placement),
                "children": [_child(c, depth + 1, reader, frozenset({reader})) for c in kids]
                + _devices(reader, depth + 1),
            }

        def _child(
            reader: str, depth: int, under: str, path: frozenset[str]
        ) -> dict[str, Any]:
            placement = by_child.get(reader)
            reason = getattr(placement, "reason", None) if placement is not None else None
            parent = getattr(placement, "parent", None) if placement is not None else None
            is_structural = reason == "user" or bool(parent and (str(parent), reader) in structural)
            # Never recurse into a reader already on this branch (defensive:
            # a placement chain could otherwise loop).
            kids = [c for c in sorted(children.get(reader, ())) if c not in path]
            return {
                # A leg-ambiguous child is drawn once under its primary parent,
                # so the plain reader id is a unique node key.
                "id": f"reader:{reader}",
                "kind": "circuit",
                "label": labels.get(reader, reader),
                "subtitle": _subtitle(reader),
                "reader_id": reader,
                "depth_hint": depth,
                "band": getattr(placement, "band", None) if placement is not None else None,
                "structural": is_structural,
                "placement_reason": reason,
                "chips": _chips(placement),
                "children": [_child(c, depth + 1, reader, path | {reader}) for c in kids]
                + _devices(reader, depth + 1),
            }

        out: list[dict[str, Any]] = []
        for reader in roots:
            if reader in unplaced and not children.get(reader):
                continue  # listed under "Unplaced measurements" instead
            out.append(node(reader, 1))
        # Only readers not already drawn as a top-level parent: a root with
        # children is in the tree above and must not appear twice.
        unplaced = [r for r in unplaced if not children.get(r)]
        if unplaced:
            out.append(
                {
                    "id": "group:Unplaced measurements:1",
                    "kind": "group",
                    "label": "Unplaced measurements",
                    "depth_hint": 1,
                    "children": [
                        {
                            "id": f"reader:{r}",
                            "kind": "circuit",
                            "label": labels.get(r, r),
                            "subtitle": _subtitle(r),
                            "reader_id": r,
                            "depth_hint": 2,
                            "placement_reason": getattr(by_child.get(r), "reason", None),
                            "children": _devices(r, 3),
                        }
                        for r in sorted(unplaced)
                    ],
                }
            )
        # Devices mapped onto a reader the topology does not know are never
        # dropped silently: they get their own final group (ADR-0046).
        stray = [reader for reader in sorted(devices) if reader not in labels]
        stray_nodes = [device for reader in stray for device in _devices(reader, 2)]
        seen_devices = {str(node.get("device_id") or "") for node in stray_nodes}
        for row in unplaced_devices or ():
            if not isinstance(row, Mapping):
                continue
            device_id = str(row.get("device_id") or "")
            if not device_id or device_id in seen_devices:
                continue
            seen_devices.add(device_id)
            node = device_node(
                {
                    "device_id": device_id,
                    "label": row.get("label") or device_id,
                    "lifecycle": None,
                    "declared_by": None,
                },
                "unplaced",
                2,
            )
            node["mapping_lifecycle"] = None
            node["subtitle"] = "not placed on the active topology yet"
            node["unavailable_reason"] = str(row.get("reason") or "unplaced_no_mapping_edge")
            node["recent_toggles"] = int(row.get("recent_toggles") or 0)
            node["declared_by"] = None
            stray_nodes.append(node)
        if stray_nodes:
            out.append(
                {
                    "id": "group:Unplaced devices:1",
                    "kind": "group",
                    "label": "Unplaced devices",
                    "depth_hint": 1,
                    "children": stray_nodes,
                }
            )
        return out

    def _mapped_devices_by_reader(self, mapping_version_id: str) -> dict[str, list[dict[str, Any]]]:
        """reader -> the devices/components the active mapping places on it.

        Independent of topology: a mapping edge names the most specific reader,
        so a device assigned to a channel is shown with that channel wherever
        the channel currently sits in the hierarchy.
        """
        try:
            rows = self.db.repos.mapping.mapping_edges(mapping_version_id)
        except Exception:  # noqa: BLE001 - no mapping yet is an empty mapping
            log.debug("mapping edges unavailable for the panel tree", exc_info=True)
            return {}
        names: dict[str, str] = {}
        out: dict[str, list[dict[str, Any]]] = {}
        seen: set[tuple[str, str]] = set()
        for row in rows:
            kind = str(row.get("subject_kind") or "")
            lifecycle = str(row.get("lifecycle") or "")
            if kind not in ("device", "component") or lifecycle in ("rejected", "retired"):
                continue
            if row.get("valid_until"):
                continue
            subject, reader = str(row.get("subject_id") or ""), str(row.get("endpoint_id") or "")
            if not subject or not reader or (subject, reader) in seen:
                continue
            seen.add((subject, reader))
            if subject not in names:
                device = None
                try:
                    device = self.db.repos.entities.get_device(subject)
                except Exception:  # noqa: BLE001 - a label is cosmetic
                    device = None
                names[subject] = str((device or {}).get("name") or subject)
            out.setdefault(reader, []).append(
                {
                    "device_id": subject,
                    "label": names[subject],
                    "lifecycle": lifecycle or None,
                    "declared_by": row.get("declared_by"),
                }
            )
        return out

    def export(self, device_id: str) -> dict[str, Any]:
        try:
            data = self.db.export_device_data(device_id)
        except Exception as exc:  # noqa: BLE001
            raise InvalidRequest(f"export failed: {exc}") from exc
        has_data = any(value for key, value in data.items() if key != "device_id")
        if not has_data and self.db.repos.entities.get_device(device_id) is None:
            raise NotFound(f"device {device_id!r} not found")
        return data


def _safe_history_row(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "timestamp": row.get("timestamp"),
        "power_w": row.get("power_w"),
        "source": row.get("source"),
        "confidence": row.get("confidence"),
        "quality_status": row.get("quality_status"),
        "operating_stage": row.get("operating_stage"),
    }

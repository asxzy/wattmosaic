"""Read-side matrix service (M3, interfaces §9 / HB §19.4).

This module assembles the typed v3 matrix payload and the three drill-downs
from the *materialised* sparse view written by M2.  It is the read-only half of
the matrix: every query goes through a short-lived ``Database._reader()``
connection, so a large matrix read never takes the writer lock and never
blocks ``/healthz`` (``analysis/E-…`` T6).

Design constraints kept here:

* **One bulk query per endpoint, no N+1.**  :meth:`SqliteCellSource.page` reads
  a single paged ``SELECT`` and :meth:`SqliteCellSource.fingerprint` reads one
  compact ``SELECT`` for the ETag.  Filters are pushed into SQL over indexed
  columns; unknown filter keys are ignored so a caller cannot inject SQL.
* **Absent is ``None``, never ``0.0``** (HB §18).  Cells are decoded through the
  K05 contracts, whose null policy is enforced by their validators.
* **No wall clock.**  ``generated_at`` comes from an injected clock; the
  default is a fixed origin, never ``datetime.now()`` in production code.
* **Production depends only on Protocols.**  Nothing here imports
  ``runtime.fakes``; tests inject deterministic doubles.

The :class:`MatrixService` itself is transport-agnostic: the HTTP layer calls
it through the :class:`~wattmosaic_engine.api.protocols.MappingProvider`
Protocol, so no concrete engine type is required.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections import deque
from collections.abc import Mapping as MappingABC
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol, runtime_checkable

from wattmosaic_engine.contracts import (
    Bounds,
    CellDetail,
    CellEvents,
    CellMapping,
    CellPower,
    CellProvenance,
    CellTimestamps,
    ColumnNode,
    ConfidenceVectorV3,
    EstimateStatus,
    IdentifiabilityStatus,
    MappingCell,
    MappingStatus,
    MatrixPayload,
    Observability,
    ReaderColumnSummary,
    ReaderDetail,
    RowDetail,
    RowKind,
    RowNode,
    VersionTriple,
)

from .cells import stable_json, visual_category
from .projection import (
    _cell_power,
    _estimate_bounds,
    _estimate_confidence,
    _estimate_is_confirmed_numeric,
    _estimate_source_reader,
    _estimate_status,
    physical_total_from_cells,
    reader_totals_from_cells,
    totals_from_snapshot,
)

__all__: list[str] = [
    "CellSource",
    "SqliteCellSource",
    "StoreCellSource",
    "MatrixFilters",
    "MatrixService",
    "cells_hash",
    "etag_for",
    "decode_cell",
]

_FIXED_ORIGIN = datetime(2026, 1, 1, tzinfo=UTC)

#: dev.48: a cell drill serializes only the newest bounded slices of the
#: append-only history and of the derived status-change contradictions; the
#: additive ``mapping_history_total`` / ``contradictions_total`` fields report
#: the full counts (contract 4.5.0).
MAPPING_HISTORY_LIMIT = 50
CONTRADICTIONS_LIMIT = 200

#: Reader quality statuses that mean the reader is not a live evidence source
#: right now (kept local so ``mapping`` never imports the quality engine).
_NO_EVIDENCE_READER_STATUSES = frozenset({"bad", "degraded", "stale", "missing"})
_MODEL_SET_PLACEHOLDER = "mset-unknown"


def _fresh_reader_measurements(snapshot: Any) -> set[str]:
    """Readers with a finite live measurement and no stale quality right now."""
    if snapshot is None:
        return set()
    stale = _active_stale_readers(snapshot)
    quality = getattr(snapshot, "system_quality", None)
    channels = (
        quality.get("channels")
        if isinstance(quality, MappingABC)
        else getattr(quality, "channels", None)
    ) or {}
    out: set[str] = set()
    for measurement in getattr(snapshot, "reader_measurements", None) or ():
        reader = str(getattr(measurement, "reader_id", "") or "")
        if not reader or reader in stale:
            continue
        value = getattr(measurement, "active_power_w", None)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        if not math.isfinite(float(value)):
            continue
        channel = channels.get(reader) if isinstance(channels, MappingABC) else None
        if isinstance(channel, MappingABC) and channel.get("fresh") is False:
            continue
        out.add(reader)
    return out


def _is_fresh_direct_measured_cell(cell: Any, snapshot: Any) -> bool:
    """A MEASURED direct cell whose reader is live in the published snapshot."""
    if snapshot is None:
        return False
    power = getattr(cell, "power", None)
    status = str(getattr(power, "measurement_status", "") or "")
    if status != "measured":
        return False
    mapping = getattr(cell, "mapping", None)
    observability = str(getattr(mapping, "observability", "") or "")
    if observability != "direct":
        return False
    reader = str(getattr(cell, "reader_id", "") or "")
    return bool(reader) and reader in _fresh_reader_measurements(snapshot)


def _decay_cell_freshness(
    cell: Any, stamp: datetime, *, snapshot: Any = None
) -> Any:
    """Decay a stored cell's freshness in the read view (dev.55 item 1).

    Older-version / stale stored cells kept the freshness they had when they
    were written; the current matrix view must not serve that value as live.
    Freshness decays by the cell's real age against the matrix ``generated_at``
    instant using ``exp(-age_s / 300.0)``, capped by the stored value (never
    increased), and never changes another field or the stored row.  Historical
    ``at=`` views and history slices are not passed through here.  A cell with
    no usable timestamp or no numeric stored freshness is returned unchanged.
    A genuinely fresh direct measured cell keeps its own live reading.
    """
    if cell is None:
        return cell
    timestamps = getattr(cell, "timestamps", None)
    if timestamps is None:
        return cell
    updated = None
    for name in ("updated_at", "last_observed_at", "first_observed_at"):
        value = getattr(timestamps, name, None)
        if isinstance(value, datetime):
            updated = _as_utc(value)
            break
        if isinstance(value, str) and value.strip():
            parsed = _as_utc_or_none(value)
            if parsed is not None:
                updated = parsed
                break
    if updated is None:
        return cell
    confidence = getattr(cell, "confidence", None)
    if confidence is None:
        return cell
    stored = getattr(confidence, "freshness", None)
    if isinstance(stored, bool) or not isinstance(stored, (int, float)):
        return cell
    if _is_fresh_direct_measured_cell(cell, snapshot):
        return cell
    # Dev.58 F4a: an overlaid estimated cell's freshness was already decayed
    # from the estimate's own ``updated_at``; the cell's older stored timestamp
    # must not decay it a second time.
    estimates = _confirmed_numeric_by_subject(snapshot)
    est = estimates.get(str(cell.row_id))
    if (
        est is not None
        and est[1] == str(cell.reader_id)
        and str(getattr(getattr(cell, "power", None), "measurement_status", ""))
        == str(getattr(est[0], "status", ""))
    ):
        return cell
    anchor = _as_utc(stamp) if isinstance(stamp, datetime) else _FIXED_ORIGIN
    age_s = max(0.0, (anchor - updated).total_seconds())
    decayed = math.exp(-age_s / _SYNTH_FRESH_TAU_S)
    if decayed >= float(stored):
        return cell
    return cell.model_copy(
        update={"confidence": confidence.model_copy(update={"freshness": decayed})}
    )


def _active_stale_readers(snapshot: Any) -> set[str]:
    """Reader ids the published snapshot says are stale/missing right now."""
    out: set[str] = set()
    if snapshot is None:
        return out
    for entry in getattr(snapshot, "stale_sources", None) or ():
        reader = str(entry).split(":", 1)[0].strip()
        if reader:
            out.add(reader)
    quality = getattr(snapshot, "system_quality", None)
    if quality is None:
        return out
    channels = (
        quality.get("channels")
        if isinstance(quality, MappingABC)
        else getattr(quality, "channels", None)
    )
    if isinstance(channels, MappingABC):
        for reader, entry in channels.items():
            status = (
                entry.get("status")
                if isinstance(entry, MappingABC)
                else getattr(entry, "status", None)
            )
            if str(status or "").lower() in _NO_EVIDENCE_READER_STATUSES:
                out.add(str(reader))
    return out


def _neutralised_cell(cell: MappingCell) -> MappingCell:
    """A current-view cell with no stale watts/bounds; provenance preserved.

    The stored row is never mutated: the returned cell is a validated copy with
    ``measurement_status=unknown``, no estimate/bounds and
    ``identifiability=insufficient_evidence``.  Mapping status, observability,
    visual category, lifecycle (``derived``), events, confidence, timestamps and
    provenance all stay intact so the panel can still audit the skew.
    """
    data = cell.model_dump()
    power = dict(data.get("power") or {})
    power["measurement_status"] = "unknown"
    power["estimated_power_w"] = None
    power["bounds"] = None
    data["power"] = power
    data["identifiability"] = "insufficient_evidence"
    return MappingCell.model_validate(data)


def _nonpoint_claim_cell(cell: MappingCell) -> MappingCell:
    """A current-view cell whose absent point must not carry point-only claims.

    Dev.44 E3: a device/component cell with no ``estimated_power_w`` (e.g. an
    unconfirmed/provisional mapping cell whose point was suppressed) must not
    simultaneously publish point-only bounds or an ``identifiable`` grade.
    Rows that legitimately carry bounds without a point (group members with
    ``group_id``, group summaries, readers/unknown profiles) are left alone.
    """
    if str(cell.row_kind) not in ("device", "component"):
        return cell
    if cell.group_id is not None:
        return cell
    if cell.power.estimated_power_w is not None:
        return cell
    if (
        cell.power.bounds is None
        and str(cell.identifiability) == "insufficient_evidence"
        and str(cell.power.measurement_status) == "unknown"
    ):
        return cell
    data = cell.model_dump()
    power = dict(data.get("power") or {})
    power["measurement_status"] = "unknown"
    power["estimated_power_w"] = None
    power["bounds"] = None
    data["power"] = power
    data["identifiability"] = "insufficient_evidence"
    return MappingCell.model_validate(data)


def _clear_unknown_cell_confidence(cell: MappingCell) -> MappingCell:
    """Publish ``ConfidenceVectorV3()`` on non-numeric UNKNOWN cells (dev.60 F1).

    A cell with no point estimate and ``measurement_status == "unknown"`` is
    not reporting a watt value, so carrying numeric ``confidence`` components
    (a stale ``measurement_quality``, an ``event_association`` count from an
    earlier provisional record or a decaying ``freshness``) claims confidence
    in a number the engine is not publishing (HB §18 "absent is None",
    DEC-19).  The guard matches the dev.58 snapshot rule exactly:
    ``power.estimated_power_w is None`` and
    ``str(power.measurement_status) == "unknown"``.  Every other field is left
    verbatim — status, bounds, ``unavailable_reason``, categorical
    identifiability, events, timestamps and provenance — and numeric
    ``ESTIMATED`` / ``MEASURED`` rows are never touched.

    Already-honest cells keep object identity, and the stored row is never
    mutated.  Historical ``at=`` views and ``mapping_history`` slices are not
    passed through here.
    """
    if cell is None:
        return cell
    power = getattr(cell, "power", None)
    if power is None:
        return cell
    if (
        power.estimated_power_w is not None
        or str(power.measurement_status) != "unknown"
    ):
        return cell
    empty = ConfidenceVectorV3()
    if cell.confidence == empty:
        return cell
    return cell.model_copy(update={"confidence": empty})


def _off_tree_cell(cell: MappingCell) -> MappingCell:
    """A current-view cell for a row outside the active topology tree.

    Item 190: a device/component row that is not placed on the active topology
    must not be presented as ``confirmed`` / ``confirmed_inferred``.  Read-time
    only: stored rows and history are untouched.  The copy is neutralised on
    mapping, observability, visual, lifecycle and power; provenance, event
    association, confidence and timestamps stay for audit.
    """
    data = cell.model_dump()
    mapping = dict(data.get("mapping") or {})
    mapping["mapping_status"] = "unknown"
    mapping["observability"] = "unknown"
    data["mapping"] = mapping
    data["visual"] = "unknown"
    data["identifiability"] = "insufficient_evidence"
    power = dict(data.get("power") or {})
    power["measurement_status"] = "unknown"
    power["estimated_power_w"] = None
    power["bounds"] = None
    data["power"] = power
    return MappingCell.model_validate(data)


def _implausible_ct_cell(cell: MappingCell) -> MappingCell:
    """A current-view cell whose mapping is a declared CT class contradiction.

    Dev.63 item 406: a light fixture mapped to a reader declared non-lighting
    never publishes numeric watts or a confirmed mapping.  Read-time only:
    stored rows and history are untouched (the ``at=`` view stays raw).  The
    withheld cell keeps provenance, timestamps and event association for audit;
    power, bounds, measurement status, identifiability, mapping status,
    observability, visual and confidence are neutralised.
    """
    data = cell.model_dump()
    mapping = dict(data.get("mapping") or {})
    mapping["mapping_status"] = "unknown"
    mapping["observability"] = "unknown"
    mapping["relation_type"] = None
    mapping["mapping_confidence"] = None
    data["mapping"] = mapping
    data["visual"] = "unknown"
    data["identifiability"] = "insufficient_evidence"
    power = dict(data.get("power") or {})
    power["measurement_status"] = "unknown"
    power["estimated_power_w"] = None
    power["bounds"] = None
    data["power"] = power
    data["confidence"] = {}
    return MappingCell.model_validate(data)


def _demoted_cell(cell: MappingCell) -> MappingCell:
    """A current-view cell whose device estimate was demoted (dev.65 Rule A).

    The subject's newest stored interpretation record is a concrete placeholder
    newer than this stored numeric cell.  Read-time only: stored rows and
    history stay raw (``at=`` historical view untouched).  Power, bounds,
    measurement status, identifiability, confidence and the mapping block are
    neutralised (dev.67 E2): a demoted cell must not render ``Mapping status
    Confirmed`` beside an em-dash estimate.  ``mapping_history`` and the
    ``at=`` historical view keep the raw stored mapping; a non-demoted
    provisional cell is untouched.
    """
    data = cell.model_dump()
    mapping = dict(data.get("mapping") or {})
    mapping["mapping_status"] = "unknown"
    mapping["observability"] = "unknown"
    mapping["relation_type"] = None
    mapping["mapping_confidence"] = None
    data["mapping"] = mapping
    data["visual"] = "unknown"
    power = dict(data.get("power") or {})
    power["measurement_status"] = "unknown"
    power["estimated_power_w"] = None
    power["bounds"] = None
    data["power"] = power
    data["identifiability"] = "insufficient_evidence"
    data["confidence"] = {}
    return MappingCell.model_validate(data)


#: Columns that may be used as SQL equality filters on ``matrix_cells``.  These
#: mirror the S15 table's indexed scalar columns; a key outside this set is
#: dropped before it reaches SQL.
_FILTER_COLUMNS: frozenset[str] = frozenset(
    {
        "reader_id",
        "row_id",
        "row_kind",
        "load_component_id",
        "mapping_status",
        "observability",
        "identifiability",
        "visual",
        "group_id",
        "derived",
    }
)


# --------------------------------------------------------------------------- #
# Cell source: the only place that touches SQLite.
# --------------------------------------------------------------------------- #



def _decode_power(data: dict[str, Any]) -> CellPower:
    """Rebuild a persisted ``CellPower``, restoring an I5 point interval.

    M2 persists a MEASURED/IDENTIFIABLE cell's zero-width bounds as plain JSON;
    the public ``Bounds`` validator only admits a point through the private
    ``Bounds._point`` path, so decoding the stored row raised and broke every
    ``/matrix`` read once such a cell existed (cf. ``SnapshotAssembler``'s
    ``_repair_point_bounds`` for the same S17 case).
    """
    fields = dict(data)
    raw = fields.pop("bounds", None)
    bounds: Bounds | None = None
    if isinstance(raw, Bounds):
        bounds = raw
    elif isinstance(raw, MappingABC):
        low, high, basis = raw.get("lower_w"), raw.get("upper_w"), raw.get("basis")
        if low is not None and high is not None and low == high and basis is not None:
            bounds = Bounds._point(float(low), basis)
        else:
            bounds = Bounds(**{k: raw[k] for k in ("lower_w", "upper_w", "basis") if k in raw})
    if bounds is None or bounds.lower_w != bounds.upper_w:
        return CellPower(bounds=bounds, **fields)
    return _cell_power(bounds=bounds, **fields)

@runtime_checkable
class CellSource(Protocol):
    """The read seam the service needs from the materialised view."""

    def fingerprint(self) -> str: ...
    def page(
        self,
        filters: MappingABC[str, Any],
        *,
        page: int,
        page_size: int,
    ) -> list[MappingCell]: ...
    def history(self, row_id: str, reader_id: str, row_kind: str | None = None) -> list[MappingCell]: ...


@dataclass(frozen=True)
class CellDetailWindow:
    """The bounded slices ``cell_detail`` needs from one cell's history (dev.49).

    ``mapping_history`` is the newest ``MAPPING_HISTORY_LIMIT`` rows in
    chronological order; ``contradictions`` is the newest
    ``CONTRADICTIONS_LIMIT`` entries from the *current mapping generation*
    (dev.54 F2: the rendered mapping version, the rendered validity window and
    non-retired rows only) whose stored status differs from ``latest_status``;
    the totals are full counts over the history.  The raw history slices and
    their totals are never filtered.
    """

    history: list[MappingCell]
    history_total: int
    contradictions: list[dict[str, Any]]
    contradictions_total: int
    latest: MappingCell | None
    latest_status: str


def _as_utc_or_none(value: Any) -> datetime | None:
    """Parse/normalise an ISO-ish timestamp to UTC, or ``None`` if absent."""
    if isinstance(value, datetime):
        return _as_utc(value)
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return _as_utc(parsed)


#: Field names of the nested matrix cell blocks.  Cached once at import: the
#: strict contract models forbid extra keys, so each stored block is filtered
#: to its model's fields; iterating a fresh ``model_fields`` mapping per block
#: per cell was a measurable share of a 1000-cell matrix page.
_CELL_BLOCK_FIELDS: dict[type[Any], tuple[str, ...]] = {
    model: tuple(model.model_fields)
    for model in (CellMapping, CellPower, CellEvents, ConfidenceVectorV3, CellProvenance, CellTimestamps)
}


def decode_cell(row: Any) -> MappingCell:
    """Decode one S15 ``matrix_cells`` / ``matrix_cell_versions`` row.

    The repository stores each nested block as ``model_dump(mode="json")`` text
    and exposes it as a dict after ``json.loads``.  We rebuild the K05 contract,
    dropping keys that belong to a subclass (e.g. ``CellEventsV3``'s
    ``independent_event_count``) so the strict base model accepts them.  Absent
    nested blocks become empty dicts, never zero-valued measurements.
    """

    source: Any = row
    if not isinstance(source, MappingABC) and hasattr(source, "keys") and callable(source.keys):
        # ``sqlite3.Row`` has no ``get`` and its ``keys()`` check per field is
        # costly across 1000 cells; one materialised dict makes every lookup a
        # plain mapping access.
        source = dict(source)

    def get(name: str, default: Any = None) -> Any:
        if isinstance(source, MappingABC):
            return source.get(name, default)
        return getattr(source, name, default)

    def block(name: str, *, alias: str) -> dict[str, Any]:
        value = get(name)
        if not value:
            value = get(alias)
        if not value:
            return {}
        if isinstance(value, str):
            try:
                value = json.loads(value or "{}")
            except (TypeError, ValueError):
                return {}
        return dict(value) if isinstance(value, MappingABC) else {}

    def known(model: type[Any], data: dict[str, Any]) -> dict[str, Any]:
        return {key: data[key] for key in _CELL_BLOCK_FIELDS[model] if key in data}

    mapping = block("mapping_json", alias="mapping")
    power = block("power_json", alias="power")
    events = block("event_association_json", alias="event_association")
    confidence = block("confidence_json", alias="confidence")
    provenance = block("provenance_json", alias="provenance")
    timestamps = block("timestamps_json", alias="timestamps")

    # One model-level validation of the assembled payload is faster than
    # constructing six nested models individually and validates the same
    # contract rules (including the bounds-bracket and observability gates).
    cell = MappingCell.model_validate(
        {
            "row_kind": str(get("row_kind", RowKind.DEVICE.value)),
            "row_id": str(get("row_id", "")),
            "reader_id": str(get("reader_id", "")),
            "load_component_id": get("load_component_id"),
            "mapping": known(CellMapping, mapping),
            "power": _decode_power(known(CellPower, power)),
            "identifiability": get("identifiability") or "insufficient_evidence",
            "group_id": get("group_id"),
            "event_association": known(CellEvents, events),
            "confidence": known(ConfidenceVectorV3, confidence),
            "provenance": known(CellProvenance, provenance),
            "timestamps": known(CellTimestamps, timestamps),
            "visual": str(get("visual", "unknown")),
            "derived": bool(get("derived", False)),
        }
    )
    # The store persists the v3 subclass fields (``independent_event_count``,
    # ``matched_event_ids``) in ``event_association_json``; the strict base
    # contract drops them.  Re-attach them so the payload and the cell detail
    # carry the same per-cell event association (item 169).
    if any(
        key in events for key in ("independent_event_count", "matched_event_ids")
    ):
        from .store import CellEventsV3

        v3_events = CellEventsV3(
            **cell.event_association.model_dump(),
            **{
                key: events[key]
                for key in ("independent_event_count", "matched_event_ids")
                if key in events
            },
        )
        cell = cell.model_copy(update={"event_association": v3_events})
    return cell


def _row_kind_for_subject(est: Any) -> str:
    """The mapping row family of an estimate's subject (device or component)."""
    kind = str(getattr(est, "subject_kind", "") or "device")
    return "component" if kind == "component" else "device"


def _confirmed_numeric_by_subject(snapshot: Any) -> dict[str, tuple[Any, str]]:
    """Confirmed numeric estimates keyed by subject id, with their source reader."""
    estimates: dict[str, tuple[Any, str]] = {}
    if snapshot is None:
        return estimates
    for est in getattr(snapshot, "device_estimates", None) or ():
        if not _estimate_is_confirmed_numeric(est):
            continue
        subject = str(getattr(est, "subject_id", "") or "")
        reader = _estimate_source_reader(est)
        if subject and reader:
            estimates[subject] = (est, reader)
    return estimates


#: Freshness decay constant (seconds) for synthesized cells.  Kept local to
#: ``mapping`` so the package keeps its dependency direction; the value matches
#: ``inference.confidence_v3.DEFAULT_FRESH_TAU_S``.
_SYNTH_FRESH_TAU_S = 300.0


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _estimate_instant(est: Any, fallback: datetime) -> datetime:
    """The estimate's own observation instant, or ``fallback`` when absent."""
    raw = getattr(est, "updated_at", None)
    if isinstance(raw, datetime):
        return _as_utc(raw)
    return _as_utc(fallback)


def _synthesize_cell(
    est: Any,
    reader_id: str,
    versions: VersionTriple,
    stamp: datetime,
) -> MappingCell:
    """Build the read-time cell for a confirmed numeric estimate with no row.

    Dev.52 item 2: a confirmed numeric point that the snapshot publishes and
    counts in ``reconciliation.identified_w`` must be visible in the matrix even
    when the materialised view never wrote a row for that mapping pair.  The
    mapping stays honest: a synthesized cell is PROVISIONAL / INFERRED (never
    CONFIRMED / DIRECT), with the estimate's own bounds and confidence, the
    active version triple as provenance, and no stored event association.

    Dev.53 item E2: the cell's timestamps are the estimate's own ``updated_at``
    (not the snapshot instant) and its freshness decays with the real age
    against the snapshot instant, so a 36 h-old estimate is never presented as
    fresh.  Other confidence components are copied unchanged.
    """
    subject = str(est.subject_id)
    point = float(est.point_w)
    status = _estimate_status(est)
    status_value = str(status.value)
    bounds = _estimate_bounds(est)
    confidence = _estimate_confidence(est)
    observed_at = _estimate_instant(est, stamp)
    age_s = max(0.0, (_as_utc(stamp) - observed_at).total_seconds())
    if isinstance(getattr(est, "updated_at", None), datetime):
        confidence = confidence.model_copy(
            update={"freshness": math.exp(-age_s / _SYNTH_FRESH_TAU_S)}
        )
    row_kind = _row_kind_for_subject(est)
    cell = MappingCell(
        row_kind=row_kind,  # type: ignore[arg-type]
        row_id=subject,
        load_component_id=subject if row_kind == "component" else None,
        reader_id=str(reader_id),
        mapping=CellMapping(
            observability=Observability.INFERRED,
            relation_type=None,
            mapping_status=MappingStatus.PROVISIONAL,
            valid_from=observed_at,
        ),
        power=_cell_power(
            measurement_status=status,
            estimated_power_w=point,
            bounds=bounds,
        ),
        identifiability=IdentifiabilityStatus.IDENTIFIABLE,
        event_association=CellEvents(),
        confidence=confidence,
        provenance=CellProvenance(
            topology_version_id=versions.topology_version_id,
            mapping_version_id=versions.mapping_version_id,
            model_version_id=versions.model_set_id,
        ),
        timestamps=CellTimestamps(
            first_observed_at=observed_at,
            last_observed_at=observed_at,
            updated_at=observed_at,
        ),
        visual=visual_category(
            measurement_status=status_value,
            mapping_status=MappingStatus.PROVISIONAL.value,
            observability=Observability.INFERRED.value,
            group_id=None,
            identifiability=IdentifiabilityStatus.IDENTIFIABLE.value,
        ),
    )
    return cell


def _overlay_confirmed_numeric(
    cells: Sequence[MappingCell],
    snapshot: Any,
    versions: VersionTriple,
    *,
    placed_device_ids: frozenset[str] = frozenset(),
    synthesize: bool = False,
    stamp: datetime | None = None,
    withheld_keys: frozenset[tuple[str, str, str]] = frozenset(),
    demoted_subjects: frozenset[tuple[str, str]] = frozenset(),
) -> list[MappingCell]:
    """Overlay current confirmed numeric estimates onto non-numeric cells.

    Read-time only (dev.46 A2): stored rows and history are untouched.  Only a
    confirmed numeric ``DeviceEstimate`` (see ``_estimate_is_confirmed_numeric``)
    fills its source-reader cell; a stale/missing reader is never resurrected
    and placeholder/group cells stay null.  Mapping stays honest: an unconfirmed
    mapping is never DIRECT, and visual follows the deterministic category.

    With ``synthesize=True`` (dev.52 item 2) a confirmed numeric estimate whose
    ``(row_kind, subject, source reader)`` has no stored cell at all gets a
    read-time cell appended, so a point counted by ``identified_w`` is visible
    in the grid and every drill-down.  ``stamp`` is the snapshot instant.
    """
    if snapshot is None:
        return list(cells)
    stale = _active_stale_readers(snapshot)
    estimates = _confirmed_numeric_by_subject(snapshot)
    if not estimates:
        return list(cells)
    present: set[tuple[str, str, str]] = set()
    out: list[MappingCell] = []
    for cell in cells:
        key = (str(cell.row_kind), str(cell.row_id), str(cell.reader_id))
        present.add(key)
        hit = estimates.get(str(cell.row_id))
        if (
            hit is None
            or key in withheld_keys
            or (str(cell.row_kind), str(cell.row_id)) in demoted_subjects
            or str(cell.row_kind) not in ("device", "component")
            or cell.power.estimated_power_w is not None
            or str(cell.reader_id) in stale
            or hit[1] != str(cell.reader_id)
            or (placed_device_ids and str(cell.row_id) not in placed_device_ids)
        ):
            out.append(cell)
            continue
        est = hit[0]
        point = float(est.point_w)  # type: ignore[attr-defined]
        status = str(getattr(est, "status", "estimated") or "estimated")
        data = cell.model_dump()
        mapping = dict(data.get("mapping") or {})
        mapping_status = str(mapping.get("mapping_status") or "unknown")
        observability = str(mapping.get("observability") or "unknown")
        if mapping_status != "confirmed":
            if observability in ("unknown", "not_observable", "direct"):
                observability = "inferred"
            mapping["observability"] = observability
            mapping["relation_type"] = None
        data["mapping"] = mapping
        bounds = _estimate_bounds(est)
        power_fields = dict(data.get("power") or {})
        power_fields["measurement_status"] = status
        power_fields["estimated_power_w"] = point
        power_fields["bounds"] = None
        data["power"] = power_fields
        data["identifiability"] = "identifiable"
        data["visual"] = visual_category(
            measurement_status=status,
            mapping_status=mapping_status,
            observability=observability,
            group_id=cell.group_id,
            identifiability="identifiable",
        ).value
        data["provenance"] = {
            **(data.get("provenance") or {}),
            "topology_version_id": versions.topology_version_id,
            "mapping_version_id": versions.mapping_version_id,
            "model_version_id": versions.model_set_id,
        }
        rebuilt = MappingCell.model_validate(data)
        # Dev.58 F4a: an overlaid numeric estimated cell carries the estimate's
        # own freshness, decayed by its real age against the snapshot instant
        # (never increased by the overlay).  Synthesized cells already carry
        # decayed freshness from ``_synthesize_cell`` and are not overlaid here;
        # direct measured fresh cells are unaffected.
        est_confidence = getattr(est, "confidence", None)
        est_freshness = getattr(est_confidence, "freshness", None)
        if isinstance(est_freshness, bool) or not isinstance(est_freshness, (int, float)):
            est_freshness = None
        est_updated = getattr(est, "updated_at", None)
        if est_freshness is not None and isinstance(est_updated, datetime):
            age_s = max(0.0, (_as_utc(stamp) - _as_utc(est_updated)).total_seconds())
            decayed = math.exp(-age_s / _SYNTH_FRESH_TAU_S)
            target = min(float(est_freshness), decayed)
            stored_freshness = getattr(rebuilt.confidence, "freshness", None)
            raise_freshness = not (
                isinstance(stored_freshness, (int, float))
                and not isinstance(stored_freshness, bool)
                and target < float(stored_freshness)
            )
        else:
            raise_freshness = False
        new_power = _cell_power(
            measurement_status=status,
            estimated_power_w=point,
            bounds=bounds,
            standby_power_w=rebuilt.power.standby_power_w,
            operating_state=rebuilt.power.operating_state,
            expected_profile_ref=rebuilt.power.expected_profile_ref,
            uncertainty_w=rebuilt.power.uncertainty_w,
        )
        rebuilt = rebuilt.model_copy(update={"power": new_power})
        if raise_freshness and not _is_fresh_direct_measured_cell(rebuilt, snapshot):
            rebuilt = rebuilt.model_copy(
                update={"confidence": rebuilt.confidence.model_copy(update={"freshness": target})}
            )
        out.append(rebuilt)
    if not synthesize:
        return out
    at = stamp if isinstance(stamp, datetime) else _FIXED_ORIGIN
    for subject, (est, reader) in sorted(estimates.items()):
        if reader in stale:
            continue
        if placed_device_ids and subject not in placed_device_ids:
            continue
        kind = _row_kind_for_subject(est)
        if (kind, subject, reader) in present:
            continue
        if (kind, subject, reader) in withheld_keys:
            continue
        if (str(kind), subject) in demoted_subjects:
            continue
        try:
            cell = _synthesize_cell(est, reader, versions, at)
        except Exception:  # noqa: BLE001 - a malformed duck estimate is skipped
            continue
        present.add((kind, subject, reader))
        out.append(cell)
    return out


class SqliteCellSource:
    """Bulk cell reader over a ``Database`` using only its reader connection.

    Every query runs inside ``db._reader()`` (WAL, ``query_only``) so no writer
    lock is taken.  A fresh short-lived connection is opened per call rather
    than shared, which is what keeps concurrent matrix polls off the hot path.
    """

    def __init__(self, db: Any) -> None:
        self.db = db

    @staticmethod
    def _clauses(filters: MappingABC[str, Any]) -> tuple[str, list[Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        for key, value in filters.items():
            if key not in _FILTER_COLUMNS or value is None:
                continue
            if key == "derived":
                clauses.append("derived = ?")
                params.append(int(bool(value)))
            else:
                clauses.append(f"{key} = ?")
                params.append(str(value))
        return (" WHERE " + " AND ".join(clauses) if clauses else ""), params

    def fingerprint(self) -> str:
        """One compact read: a stable digest of every current cell's identity.

        Reading only short indexed columns keeps this cheap even for a 500×100
        matrix, and the digest changes whenever a cell is upserted (its
        ``updated_at`` / mapping status change), so a contribution update that
        does not bump the mapping version still invalidates the client's ETag.
        Note ``matrix_cells`` has no ``mapping_version_id`` column — that lives
        only on the append-only history table.
        """
        with self.db._reader() as conn:
            # Let SQLite build each compact line: fetching six short columns as
            # full Row objects and joining them in Python was the single largest
            # share of the read budget at 500x100.  COALESCE keeps the digest
            # byte-identical to ``str(value or "")`` for the text columns.
            previous_factory = conn.row_factory
            conn.row_factory = None
            try:
                rows = conn.execute(
                    "SELECT COALESCE(row_kind, '') || '|' || COALESCE(row_id, '') || '|' || "
                    "COALESCE(reader_id, '') || '|' || COALESCE(mapping_status, '') || '|' || "
                    "COALESCE(visual, '') || '|' || COALESCE(updated_at, '') "
                    "FROM matrix_cells ORDER BY row_kind, row_id, reader_id"
                ).fetchall()
            finally:
                conn.row_factory = previous_factory
        digest = hashlib.sha256()
        for (line,) in rows:
            digest.update(line.encode("utf-8"))
            digest.update(b"\n")
        return digest.hexdigest()[:16]

    def page(
        self,
        filters: MappingABC[str, Any],
        *,
        page: int,
        page_size: int,
    ) -> list[MappingCell]:
        where, params = self._clauses(filters)
        offset = (max(1, int(page)) - 1) * max(1, int(page_size))
        query = (
            "SELECT * FROM matrix_cells"
            + where
            + " ORDER BY row_kind, row_id, reader_id LIMIT ? OFFSET ?"
        )
        with self.db._reader() as conn:
            rows = conn.execute(query, (*params, int(page_size), offset)).fetchall()
        return [decode_cell(row) for row in rows]

    def cells_as_of(self, at: datetime) -> list[MappingCell]:
        """Every cell live at ``at`` (HB §9.9) from the append-only history."""
        stamp = at.isoformat()
        with self.db._reader() as conn:
            rows = conn.execute(
                "SELECT * FROM matrix_cell_versions AS v "
                "WHERE v.valid_from <= ? AND (v.valid_until IS NULL OR v.valid_until > ?) "
                "AND v.cell_version_id = ("
                "  SELECT MAX(w.cell_version_id) FROM matrix_cell_versions AS w "
                "  WHERE w.row_kind=v.row_kind AND w.row_id=v.row_id AND w.reader_id=v.reader_id "
                "    AND w.valid_from <= ? AND (w.valid_until IS NULL OR w.valid_until > ?)"
                ") ORDER BY v.row_kind, v.row_id, v.reader_id",
                (stamp, stamp, stamp, stamp),
            ).fetchall()
        return [decode_cell(row) for row in rows]

    def _matrix_cache_key(self, kind: str, *parts: Any) -> tuple[Any, ...] | None:
        db = self.db
        if db is None:
            return None
        try:
            return (
                kind,
                *parts,
                int(getattr(db, "_matrix_cell_generation", 0)),
                int(getattr(db, "_reset_generation", 0)),
            )
        except Exception:  # noqa: BLE001 - a cache key is best-effort
            return None

    def _cache_history_get(self, key: tuple[Any, ...] | None) -> Any:
        if key is None:
            return None
        cache = getattr(self.db, "_matrix_history_cache", None)
        if isinstance(cache, dict):
            return cache.get(key)
        return None

    def _cache_history_put(self, key: tuple[Any, ...] | None, value: Any) -> None:
        if key is None:
            return
        try:
            bucket = getattr(self.db, "_matrix_history_cache", None)
            if not isinstance(bucket, dict):
                bucket = {}
                self.db._matrix_history_cache = bucket
            # Bound memory: keep the most recent cell reads only.
            if len(bucket) > 64:
                bucket.clear()
            bucket[key] = value
        except Exception:  # noqa: BLE001
            pass

    def history(
        self, row_id: str, reader_id: str, row_kind: str | None = None
    ) -> list[MappingCell]:
        key = self._matrix_cache_key(
            "history", str(row_id), str(reader_id), row_kind
        )
        cached = self._cache_history_get(key)
        if cached is not None:
            return list(cached)
        query = "SELECT * FROM matrix_cell_versions WHERE row_id = ? AND reader_id = ?"
        params: list[Any] = [str(row_id), str(reader_id)]
        if row_kind is not None:
            query += " AND row_kind = ?"
            params.append(str(row_kind))
        query += " ORDER BY valid_from ASC, cell_version_id ASC"
        with self.db._reader() as conn:
            rows = conn.execute(query, params).fetchall()
        cells = [decode_cell(row) for row in rows]
        self._cache_history_put(key, cells)
        return list(cells)

    def detail_window(
        self,
        row_id: str,
        reader_id: str,
        row_kind: str | None = None,
        *,
        target_status: str | None = None,
        mapping_version_id: str | None = None,
        valid_from: datetime | None = None,
    ) -> CellDetailWindow:
        """Bounded drill-down read (dev.49): never fetch the whole history.

        The newest ``MAPPING_HISTORY_LIMIT`` rows are fetched in append order,
        the full history and contradiction counts are ``COUNT(*)`` aggregates
        on the cell's index, and only the newest ``CONTRADICTIONS_LIMIT``
        contradiction rows (narrow ``timestamps_json``/``mapping_status``)
        are read and parsed.  ``target_status`` lets the service evaluate the
        contradictions against the *rendered* latest status when a read-time
        overlay/neutralisation changed it.

        Dev.54 F2: a contradiction describes the *current mapping generation*
        only.  When ``mapping_version_id``/``valid_from`` are supplied, the
        contradiction scan is restricted to rows of that mapping version whose
        own ``timestamps.updated_at`` is at or after the rendered cell's
        ``valid_from`` and whose status is not ``retired``; history, totals and
        the raw rows are untouched.
        """
        key = self._matrix_cache_key(
            "detail",
            str(row_id),
            str(reader_id),
            row_kind,
            target_status,
            mapping_version_id,
            valid_from.isoformat() if isinstance(valid_from, datetime) else valid_from,
        )
        cached = self._cache_history_get(key)
        if isinstance(cached, CellDetailWindow):
            return cached
        where = "row_id = ? AND reader_id = ?"
        params: list[Any] = [str(row_id), str(reader_id)]
        if row_kind is not None:
            where += " AND row_kind = ?"
            params.append(str(row_kind))
        with self.db._reader() as conn:
            tail_rows = conn.execute(
                "SELECT * FROM matrix_cell_versions WHERE "
                + where
                + " ORDER BY valid_from DESC, cell_version_id DESC LIMIT ?",
                (*params, MAPPING_HISTORY_LIMIT),
            ).fetchall()
            if not tail_rows:
                window = CellDetailWindow(
                    history=[],
                    history_total=0,
                    contradictions=[],
                    contradictions_total=0,
                    latest=None,
                    latest_status="unknown",
                )
                self._cache_history_put(key, window)
                return window
            tail = [decode_cell(row) for row in tail_rows]
            latest = tail[0]
            latest_status = str(latest.mapping.mapping_status)
            status = latest_status if target_status is None else target_status
            latest_id = int(tail_rows[0]["cell_version_id"])
            total = int(
                conn.execute(
                    "SELECT COUNT(*) FROM matrix_cell_versions WHERE " + where,
                    params,
                ).fetchone()[0]
            )
            contradiction_where = (
                " AND cell_version_id != ? AND mapping_status != ?"
            )
            contradiction_params: list[Any] = [*params, latest_id, status]
            if status == MappingStatus.RETIRED.value:
                # A retired current cell has no current-generation
                # contradictions to report.
                contradictions_total = 0
                contradiction_rows = []
            else:
                # Default to the stored newest row's own mapping generation;
                # the service passes the rendered generation explicitly when
                # a read-time overlay/neutralisation changed it.
                generation_version = (
                    mapping_version_id
                    if mapping_version_id is not None
                    else str(latest.provenance.mapping_version_id or "")
                )
                generation_start = (
                    _as_utc(valid_from)
                    if isinstance(valid_from, datetime)
                    else _as_utc(latest.mapping.valid_from)
                )
                if generation_version:
                    contradiction_where += " AND mapping_version_id = ?"
                    contradiction_params.append(str(generation_version))
                contradiction_where += " AND mapping_status != ?"
                contradiction_params.append(MappingStatus.RETIRED.value)
                # Compare chronologically through julianday so Z and +00:00
                # stored forms both compare against the rendered window start.
                contradiction_where += (
                    " AND julianday(json_extract(timestamps_json, '$.updated_at'))"
                    " >= julianday(?)"
                )
                contradiction_params.append(generation_start.isoformat())
                contradictions_total = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM matrix_cell_versions WHERE "
                        + where
                        + contradiction_where,
                        tuple(contradiction_params),
                    ).fetchone()[0]
                )
                contradiction_rows = conn.execute(
                    "SELECT timestamps_json, mapping_status FROM matrix_cell_versions WHERE "
                    + where
                    + contradiction_where
                    + " ORDER BY valid_from DESC, cell_version_id DESC LIMIT ?",
                    (*contradiction_params, CONTRADICTIONS_LIMIT),
                ).fetchall()
        contradictions: list[dict[str, Any]] = []
        for row in reversed(contradiction_rows):
            stamps = CellTimestamps.model_validate(
                json.loads(row["timestamps_json"] or "{}")
            )
            contradictions.append(
                {
                    "at": stamps.updated_at.isoformat(),
                    "from": str(row["mapping_status"]),
                    "to": status,
                }
            )
        window = CellDetailWindow(
            history=list(reversed(tail)),
            history_total=total,
            contradictions=contradictions,
            contradictions_total=contradictions_total,
            latest=latest,
            latest_status=latest_status,
        )
        self._cache_history_put(key, window)
        return window


class StoreCellSource:
    """In-memory reader over M2's :class:`MatrixStore` (no database at all).

    Useful for pure tests and for a deployment that keeps the sparse view in
    memory.  It implements the same :class:`CellSource` seam as the SQL reader.
    """

    def __init__(self, store: Any) -> None:
        self.store = store

    def fingerprint(self) -> str:
        digest = hashlib.sha256()
        for cell in sorted(
            self.store.cells(),
            key=lambda c: (str(c.row_kind), c.row_id, c.reader_id),
        ):
            digest.update(stable_json(cell).encode("utf-8"))
            digest.update(b"\n")
        return digest.hexdigest()[:16]

    def _current(self) -> list[MappingCell]:
        return list(self.store.cells())

    def page(
        self,
        filters: MappingABC[str, Any],
        *,
        page: int,
        page_size: int,
    ) -> list[MappingCell]:
        cells = self._current()
        for key, value in filters.items():
            if value is None:
                continue
            cells = [cell for cell in cells if _cell_matches(cell, key, value)]
        size = max(1, int(page_size))
        start = (max(1, int(page)) - 1) * size
        return cells[start : start + size]

    def cells_as_of(self, at: datetime) -> list[MappingCell]:
        return list(self.store.cells_as_of(at))

    def history(
        self, row_id: str, reader_id: str, row_kind: str | None = None
    ) -> list[MappingCell]:
        kind = row_kind or "device"
        return list(self.store.history((kind, str(row_id), str(reader_id))))

    def detail_window(
        self,
        row_id: str,
        reader_id: str,
        row_kind: str | None = None,
        *,
        target_status: str | None = None,
        mapping_version_id: str | None = None,
        valid_from: datetime | None = None,
    ) -> CellDetailWindow:
        history = self.history(row_id, reader_id, row_kind)
        if not history:
            return CellDetailWindow(
                history=[],
                history_total=0,
                contradictions=[],
                contradictions_total=0,
                latest=None,
                latest_status="unknown",
            )
        latest = history[-1]
        latest_status = str(latest.mapping.mapping_status)
        status = latest_status if target_status is None else target_status
        recent: deque[dict[str, Any]] = deque(maxlen=CONTRADICTIONS_LIMIT)
        total = 0
        generation_version = (
            mapping_version_id
            if mapping_version_id is not None
            else str(latest.provenance.mapping_version_id or "")
        )
        window_start = (
            _as_utc(valid_from)
            if isinstance(valid_from, datetime)
            else _as_utc(latest.mapping.valid_from)
        )
        if status != MappingStatus.RETIRED.value:
            for previous in history[:-1]:
                if str(previous.mapping.mapping_status) == status:
                    continue
                if str(previous.mapping.mapping_status) == MappingStatus.RETIRED.value:
                    continue
                if (
                    generation_version
                    and str(previous.provenance.mapping_version_id) != str(generation_version)
                ):
                    continue
                if _as_utc(previous.timestamps.updated_at) < window_start:
                    continue
                recent.append(
                    {
                        "at": previous.timestamps.updated_at.isoformat(),
                        "from": str(previous.mapping.mapping_status),
                        "to": status,
                    }
                )
                total += 1
        return CellDetailWindow(
            history=list(history[-MAPPING_HISTORY_LIMIT:]),
            history_total=len(history),
            contradictions=list(recent),
            contradictions_total=total,
            latest=latest,
            latest_status=latest_status,
        )


def _cell_matches(cell: MappingCell, key: str, value: Any) -> bool:
    """Filter predicate mirroring :class:`SqliteCellSource`'s SQL clauses."""
    if key == "reader_id":
        return cell.reader_id == str(value)
    if key == "row_id":
        return cell.row_id == str(value)
    if key == "row_kind":
        return str(cell.row_kind) == str(value)
    if key == "load_component_id":
        return str(cell.load_component_id) == str(value)
    if key == "mapping_status":
        return str(cell.mapping.mapping_status) == str(value)
    if key == "observability":
        return str(cell.mapping.observability) == str(value)
    if key == "identifiability":
        return str(cell.identifiability) == str(value)
    if key == "visual":
        return str(cell.visual) == str(value)
    if key == "group_id":
        return str(cell.group_id) == str(value)
    if key == "derived":
        return bool(cell.derived) == bool(value)
    return True


# --------------------------------------------------------------------------- #
# Query parameters.
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class MatrixFilters:
    """Validated query parameters for ``GET /matrix`` (interfaces §9)."""

    at: datetime | None = None
    panel: str | None = None
    reader: str | None = None
    room: str | None = None
    row_kind: str | None = None
    mapping_status: str | None = None
    identifiability: str | None = None
    visual: str | None = None
    min_confidence: float | None = None
    active_state: str | None = None
    page: int = 1
    page_size: int = 200

    #: Maximum page size; protects the transport from an unbounded read.
    MAX_PAGE_SIZE = 1000

    @classmethod
    def from_query(cls, query: MappingABC[str, str]) -> MatrixFilters:
        def text(name: str) -> str | None:
            value = query.get(name)
            return value if value else None

        def number(name: str) -> float | None:
            value = query.get(name)
            if value is None or value == "":
                return None
            try:
                out = float(value)
            except ValueError:
                return None
            return out if math.isfinite(out) else None

        def integer(name: str, default: int) -> int:
            value = query.get(name)
            if value is None or value == "":
                return default
            try:
                return max(1, int(float(value)))
            except ValueError:
                return default

        return cls(
            at=_parse_at(text("at")),
            panel=text("panel"),
            reader=text("reader"),
            room=text("room"),
            row_kind=text("row_kind"),
            mapping_status=text("mapping_status"),
            identifiability=text("identifiability"),
            visual=text("visual"),
            min_confidence=number("min_confidence"),
            active_state=text("active_state"),
            page=integer("page", 1),
            page_size=min(integer("page_size", 200), cls.MAX_PAGE_SIZE),
        )

    def sql_filters(self) -> dict[str, Any]:
        """The subset of filters that map directly to ``matrix_cells`` columns."""
        out: dict[str, Any] = {
            "reader_id": self.reader,
            "row_kind": self.row_kind,
            "mapping_status": self.mapping_status,
            "identifiability": self.identifiability,
            "visual": self.visual,
        }
        return {key: value for key, value in out.items() if value is not None}


def _parse_at(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


# --------------------------------------------------------------------------- #
# ETag helpers.
# --------------------------------------------------------------------------- #


def cells_hash(cells: Sequence[MappingCell]) -> str:
    """Canonical digest of a cell set (stable across processes)."""
    payload = [cell.model_dump(mode="json") for cell in cells]
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def etag_for(mapping_version_id: str, fingerprint: str) -> str:
    """``<mapping_version_id>-<cells_hash>`` as required by interfaces §9."""
    return f"{mapping_version_id}-{fingerprint}"


# --------------------------------------------------------------------------- #
# Tree helpers.
# --------------------------------------------------------------------------- #


def _tree_leaves(nodes: Sequence[Any], kind: str) -> list[Any]:
    """Walk a contract tree, returning nodes of ``kind`` in stable order."""
    out: list[Any] = []
    stack = list(reversed(nodes))
    while stack:
        node = stack.pop()
        if str(getattr(node, "kind", "")) == kind:
            out.append(node)
        stack.extend(reversed(list(getattr(node, "children", ()) or ())))
    return out


def _matching_leaf_ids(nodes: Sequence[Any], match: str, kind: str) -> set[str]:
    """Ids under the first tree node whose label or node_id matches ``match``."""
    stack = list(nodes)
    while stack:
        node = stack.pop()
        label = str(getattr(node, "label", ""))
        node_id = str(getattr(node, "node_id", ""))
        if match in (label, node_id):
            return {
                str(getattr(leaf, "reader_id" if kind == "reader" else "row_id"))
                for leaf in _tree_leaves([node], kind)
                if getattr(leaf, "reader_id" if kind == "reader" else "row_id")
            }
        stack.extend(list(getattr(node, "children", ()) or ()))
    return set()


def _path_labels(nodes: Sequence[Any], target: str, *, reader: bool) -> list[str]:
    """Labels from the root down to the reader/row leaf named ``target``."""
    key = "reader_id" if reader else "row_id"

    def walk(node: Any, path: list[str]) -> list[str] | None:
        current = [*path, str(getattr(node, "label", ""))]
        if str(getattr(node, key, "")) == target and getattr(node, "kind", "") in (
            "reader",
            *(k.value for k in RowKind),
        ):
            return current
        for child in getattr(node, "children", ()) or ():
            found = walk(child, current)
            if found is not None:
                return found
        return None

    for node in nodes:
        found = walk(node, [])
        if found is not None:
            return found
    return []


def _confidence_value(cell: MappingCell) -> float | None:
    """The greatest assessed confidence component, or ``None``."""
    values = [
        value
        for value in cell.confidence.model_dump(mode="json").values()
        if isinstance(value, (int, float)) and not isinstance(value, bool)
    ]
    return max(values) if values else None


# --------------------------------------------------------------------------- #
# Service.
# --------------------------------------------------------------------------- #


class MatrixService:
    """Assemble the matrix payload and drill-downs from a :class:`CellSource`.

    Parameters
    ----------
    source:
        A bulk cell reader (SQL-backed or in-memory).  It is the only object
        that touches storage.
    columns, rows:
        Pre-built K05 trees.  The transport layer builds these once from the
        topology/device registry and injects them.
    topology_view:
        Optional duck-typed topology view used to annotate the reader
        drill-down with its relations.  Only the ``edges()`` method is used.
    mapping_version_id, versions:
        Explicit version metadata.  When omitted, values are derived from the
        cells' provenance (or honest placeholders when there are no cells).
    clock:
        Injected source of ``generated_at``.  Defaults to a fixed origin — no
        wall clock is read by production code.
    """

    def __init__(
        self,
        source: CellSource,
        *,
        columns: Sequence[ColumnNode] = (),
        rows: Sequence[RowNode] = (),
        topology_view: Any | None = None,
        mapping_version_id: str | None = None,
        versions: VersionTriple | MappingABC[str, Any] | None = None,
        clock: Any | None = None,
        placed_device_ids: Sequence[str] | frozenset[str] | None = None,
        implausible_ct: MappingABC[tuple[str, str, str], str] | None = None,
        demoted_subjects: Sequence[Any] | frozenset[Any] | None = None,
    ) -> None:
        self.source = source
        self.columns = list(columns)
        self.rows = list(rows)
        self.topology_view = topology_view
        self._mapping_version_id = mapping_version_id
        self._versions = versions
        self._clock = clock or (lambda: _FIXED_ORIGIN)
        #: Current tree placement set (item 190).  ``None`` or empty means the
        #: caller has no tree: cells are left exactly as stored.
        self._placed_device_ids: frozenset[str] = frozenset(
            str(d) for d in (placed_device_ids or ()) if d
        )
        #: Declared CT class contradictions (dev.63 item 406): a mapping from
        #: ``(row_kind, row_id, reader_id)`` to the declared non-lighting label.
        #: Empty means no contradiction metadata is known and every cell is
        #: left exactly as before.
        self._implausible_ct: dict[tuple[str, str, str], str] = {
            (str(kind), str(subject), str(reader)): str(label)
            for (kind, subject, reader), label in (implausible_ct or {}).items()
            if str(kind) in ("device", "component") and str(label)
        }
        #: Dev.65 Rule A: subjects whose stored numeric cells are demoted in the
        #: current view because their newest stored record is a concrete
        #: placeholder.  Accepts subject ids or ``(kind, subject_id)`` pairs.
        self._demoted_subjects: frozenset[tuple[str, str]] = frozenset(
            (str(item[0]), str(item[1]))
            if isinstance(item, (tuple, list)) and len(item) >= 2
            else ("device", str(item))
            for item in (demoted_subjects or ())
            if item
        )
        self._column_reader_ids: tuple[str, ...] = tuple(
            str(getattr(leaf, "reader_id", ""))
            for leaf in _tree_leaves(self.columns, "reader")
            if getattr(leaf, "reader_id", "")
        )
        #: Stable digest of the contradiction metadata, for cache/view keys.
        from ..electrical.ct_class import contradiction_digest

        self._implausible_ct_digest = contradiction_digest(self._implausible_ct)

    def _is_implausible_ct(self, cell: MappingCell) -> bool:
        return (
            str(cell.row_kind),
            str(cell.row_id),
            str(cell.reader_id),
        ) in self._implausible_ct

    def _neutralise_implausible_ct(
        self, cells: Sequence[MappingCell]
    ) -> list[MappingCell]:
        if not self._implausible_ct:
            return list(cells)
        return [
            _implausible_ct_cell(cell) if self._is_implausible_ct(cell) else cell
            for cell in cells
        ]

    def _is_demoted(self, cell: MappingCell) -> bool:
        if not self._demoted_subjects:
            return False
        if str(cell.row_kind) not in ("device", "component"):
            return False
        return (str(cell.row_kind), str(cell.row_id)) in self._demoted_subjects

    def _neutralise_demoted(
        self, cells: Sequence[MappingCell]
    ) -> list[MappingCell]:
        if not self._demoted_subjects:
            return list(cells)
        return [
            _demoted_cell(cell) if self._is_demoted(cell) else cell
            for cell in cells
        ]

    def _withheld_reader_ids(self, cells: Sequence[MappingCell]) -> frozenset[str]:
        """Readers whose local contradiction/demoted cell withheld watts."""
        out: set[str] = set()
        if self._implausible_ct:
            out.update(
                str(cell.reader_id) for cell in cells if self._is_implausible_ct(cell)
            )
        if self._demoted_subjects:
            out.update(
                str(cell.reader_id) for cell in cells if self._is_demoted(cell)
            )
        return frozenset(out)

    def _is_off_tree(self, cell: MappingCell) -> bool:
        """True for a device/component cell whose row is not in the active tree."""
        if not self._placed_device_ids:
            return False
        if str(cell.row_kind) not in ("device", "component"):
            return False
        return str(cell.row_id) not in self._placed_device_ids

    def _neutralise_off_tree(self, cells: Sequence[MappingCell]) -> list[MappingCell]:
        if not self._placed_device_ids:
            return list(cells)
        return [_off_tree_cell(c) if self._is_off_tree(c) else c for c in cells]

    def _neutralise_nonpoint_claims(
        self, cells: Sequence[MappingCell]
    ) -> list[MappingCell]:
        """Clear point-only bounds/identifiability on cells with no point (E3)."""
        return [_nonpoint_claim_cell(c) for c in cells]

    def _apply_snapshot_estimates(
        self,
        cells: Sequence[MappingCell],
        versions: VersionTriple,
        snapshot: Any,
        *,
        synthesize: bool = False,
    ) -> list[MappingCell]:
        """Overlay current confirmed numeric points on non-numeric cells (A2).

        With ``synthesize=True`` (dev.52 item 2) a confirmed numeric estimate
        with no stored cell gets a read-time PROVISIONAL/INFERRED cell stamped
        at the snapshot instant.
        """
        return _overlay_confirmed_numeric(
            cells,
            snapshot,
            versions,
            placed_device_ids=self._placed_device_ids,
            synthesize=synthesize,
            stamp=self._generated_at(snapshot),
            withheld_keys=frozenset(self._implausible_ct),
            demoted_subjects=self._demoted_subjects,
        )

    # -- version metadata ---------------------------------------------------- #

    def _version_info(
        self, cells: Sequence[MappingCell], snapshot: Any = None
    ) -> tuple[str, VersionTriple]:
        topo = "topo-1"
        mapping = self._mapping_version_id or "map-1"
        model: str | None = _MODEL_SET_PLACEHOLDER
        if self._versions is not None:
            if isinstance(self._versions, MappingABC):
                topo = str(self._versions.get("topology_version_id") or topo)
                mapping = str(self._versions.get("mapping_version_id") or mapping)
                model = str(self._versions.get("model_set_id") or model)
            else:
                topo = str(getattr(self._versions, "topology_version_id", topo) or topo)
                mapping = str(getattr(self._versions, "mapping_version_id", mapping) or mapping)
                model = str(getattr(self._versions, "model_set_id", model) or model)
        # The published snapshot's active triple is authoritative for the
        # current view.  A partial snapshot (e.g. topology only) leaves the
        # other fields to the service/cell provenance below.
        snap_versions = getattr(snapshot, "versions", None) if snapshot is not None else None
        # The service's own triple (the active versions) wins when present; the
        # snapshot only fills fields the service did not supply (e.g. a test
        # service built without explicit versions).  A snapshot published
        # before the latest promotion must not pull the header backwards.
        if snap_versions is not None and self._versions is None:
            def _sv(name: str) -> str | None:
                if isinstance(snap_versions, MappingABC):
                    value = snap_versions.get(name)
                else:
                    value = getattr(snap_versions, name, None)
                text = str(value or "").strip()
                return text or None

            topo = _sv("topology_version_id") or topo
            mapping = _sv("mapping_version_id") or mapping
            snap_model = _sv("model_set_id")
            if snap_model and snap_model != _MODEL_SET_PLACEHOLDER:
                model = snap_model
        if (not model or model == _MODEL_SET_PLACEHOLDER) and cells:
            model = str(cells[0].provenance.model_version_id or model)
        if model == _MODEL_SET_PLACEHOLDER and cells:
            prov = cells[0].provenance
            topo = str(prov.topology_version_id or topo)
            mapping = str(prov.mapping_version_id or mapping)
            model = str(prov.model_version_id or model)
        return mapping, VersionTriple(
            topology_version_id=topo,
            mapping_version_id=mapping,
            model_set_id=model or _MODEL_SET_PLACEHOLDER,
        )

    # -- payload ------------------------------------------------------------- #

    def _generated_at(self, snapshot: Any = None) -> datetime:
        """The snapshot instant when one is published, else the injected clock.

        Dev.51: ``/matrix`` and the reader/row drills render one snapshot; the
        stamp is that snapshot's ``computed_at`` so grid and drill readings can
        be matched to the snapshot they folded.  Only a snapshot without a
        usable ``computed_at`` (or no snapshot) falls back to the service clock.
        """
        stamp = getattr(snapshot, "computed_at", None) if snapshot is not None else None
        if isinstance(stamp, datetime):
            return stamp
        generated = self._clock()
        return generated if isinstance(generated, datetime) else _FIXED_ORIGIN

    def _snapshot_instant(self, snapshot: Any = None) -> datetime | None:
        """The pinned instant of a published snapshot, or ``None`` when absent."""
        if snapshot is None:
            return None
        parsed = _as_utc_or_none(getattr(snapshot, "computed_at", None))
        return _as_utc(parsed) if parsed is not None else None

    @staticmethod
    def _cell_stamp(cell: MappingCell) -> datetime:
        parsed = _as_utc_or_none(getattr(cell.timestamps, "updated_at", None))
        return _as_utc(parsed) if parsed is not None else _FIXED_ORIGIN

    def _cell_is_after(self, cell: MappingCell, instant: datetime) -> bool:
        return self._cell_stamp(cell) > instant

    def _clamp_cell_stamp(self, cell: MappingCell, instant: datetime) -> MappingCell:
        """Copy ``cell`` with every timestamp capped at the pinned instant.

        Stored rows are never mutated; this only adjusts the read-time copy so
        a pinned drill or grid never publishes a stamp newer than the snapshot
        it replays (dev.69 item 459).
        """
        stamps = cell.timestamps
        updated = _as_utc_or_none(stamps.updated_at)
        if updated is not None and updated <= instant:
            return cell
        updates: dict[str, Any] = {"updated_at": instant}
        for name in ("last_observed_at", "first_observed_at"):
            value = _as_utc_or_none(getattr(stamps, name, None))
            if value is not None and value > instant:
                updates[name] = instant
        return cell.model_copy(
            update={"timestamps": stamps.model_copy(update=updates)}
        )

    def _history_at_instant(
        self, history: Sequence[MappingCell], instant: datetime | None
    ) -> list[MappingCell]:
        """Rows at/before the pinned instant; clamp when none predate it.

        ``mapping_history`` must never carry a stamp newer than the pinned
        snapshot (dev.69 item 459).  When every stored row postdates the pin
        (a pin older than all data, or a synthetic fixture), the rows are kept
        with their timestamps clamped to the pin rather than dropping history.
        """
        if instant is None:
            return list(history)
        kept = [cell for cell in history if not self._cell_is_after(cell, instant)]
        if kept:
            return kept
        return [self._clamp_cell_stamp(cell, instant) for cell in history]

    def _cell_at_instant(
        self, cell: MappingCell, instant: datetime
    ) -> MappingCell:
        """The cell as it stood at ``instant`` (dev.69 item 459).

        A stored current row newer than the pinned snapshot instant is replaced
        by the newest append-only history row at or before that instant; when
        no earlier history row exists the cell's timestamps are clamped to the
        pinned instant so no drill or grid publishes a future stamp.  The
        stored row is never mutated; older rows are returned unchanged.
        """
        if not self._cell_is_after(cell, instant):
            return cell
        getter = getattr(self.source, "history", None)
        if callable(getter):
            try:
                rows = list(
                    getter(str(cell.row_id), str(cell.reader_id), str(cell.row_kind))
                )
            except Exception:  # noqa: BLE001 - history unavailable: clamp stamp
                rows = []
            earlier = [
                row for row in rows if not self._cell_is_after(row, instant)
            ]
            if earlier:
                return earlier[-1]
        return self._clamp_cell_stamp(cell, instant)

    def _cells_at_instant(
        self, cells: Sequence[MappingCell], instant: datetime | None
    ) -> list[MappingCell]:
        if instant is None:
            return list(cells)
        return [self._cell_at_instant(cell, instant) for cell in cells]

    def fingerprint(self) -> str:
        return self.source.fingerprint()

    def etag(self) -> str:
        mapping, _ = self._version_info([])
        return etag_for(mapping, self.source.fingerprint())

    def payload(
        self,
        filters: MatrixFilters | None = None,
        *,
        fingerprint: str | None = None,
        snapshot: Any = None,
        root_reader_ids: Sequence[str] = (),
    ) -> MatrixPayload:
        """The full matrix view with filters and paging applied to its cells.

        With the published ``snapshot`` (current view only), the per-reader
        and physical totals carry the readers' measured power and residuals
        (HB §19.4); without it they are the cell-only sums.  Totals are always
        computed over every current cell, never just the filtered page.
        """
        filters = filters or MatrixFilters()
        if filters.at is not None:
            all_cells = self.source.cells_as_of(filters.at)
        else:
            all_cells = self.source.page({}, page=1, page_size=MatrixFilters.MAX_PAGE_SIZE)

        mapping, versions = self._version_info(all_cells, snapshot)
        # The active mapping version stays authoritative: a snapshot triple is
        # authoritative when present, but older stored cells must not pull the
        # header back to their provenance (HB §14, AT-15).
        if (snapshot is None or getattr(snapshot, "versions", None) is None) and mapping != (
            self._mapping_version_id or "map-1"
        ):
            self._mapping_version_id = mapping

        stale: list[str] = []
        if snapshot is not None and filters.at is None:
            # Dev.69 item 459: the grid and every drill replay the matrix as it
            # stood at the snapshot's computed_at instant, never a newer row.
            all_cells = self._cells_at_instant(
                all_cells, self._snapshot_instant(snapshot)
            )
            stale = list(getattr(snapshot, "stale_sources", None) or [])
            # Current-view only: stale cells from an older version or a
            # stale/missing reader keep their evidence shape but publish no
            # watts or bounds.  Stored history is never rewritten.
            all_cells = self._neutralise_current_cells(all_cells, versions, snapshot)

        # Item 190: in the current view a cell whose device/component row is
        # not on the active topology tree is not confirmed evidence.  The
        # historical ``at=`` view stays raw stored evidence.
        if filters.at is None:
            all_cells = self._neutralise_off_tree(all_cells)
            # Dev.65 Rule A: a stored numeric cell newer than nothing is demoted
            # when the subject's newest stored record is a concrete placeholder.
            all_cells = self._neutralise_demoted(all_cells)
            # Dev.63 item 406: a declared CT class contradiction never shows
            # numeric watts or a confirmed mapping in the current view.
            all_cells = self._neutralise_implausible_ct(all_cells)
            if snapshot is not None:
                all_cells = self._apply_snapshot_estimates(
                    all_cells, versions, snapshot, synthesize=True
                )
            all_cells = self._neutralise_nonpoint_claims(all_cells)
            # Dev.55 item 1: the current view never serves an unaged stored
            # freshness; old cells decay against the matrix generated_at.
            stamp = self._generated_at(snapshot)
            all_cells = [
                _decay_cell_freshness(cell, stamp, snapshot=snapshot)
                for cell in all_cells
            ]
            # Dev.60 F1: a non-numeric UNKNOWN cell publishes no confidence.
            all_cells = [_clear_unknown_cell_confidence(cell) for cell in all_cells]

        cells = self._filter_cells(all_cells, filters)
        if snapshot is not None and filters.at is None:
            reader_totals, total = totals_from_snapshot(
                all_cells,
                snapshot,
                root_reader_ids=root_reader_ids,
                column_reader_ids=self._column_reader_ids,
                withheld_readers=self._withheld_reader_ids(all_cells),
            )
        else:
            reader_totals = reader_totals_from_cells(
                all_cells, None, column_reader_ids=self._column_reader_ids
            )
            total = physical_total_from_cells(all_cells)
        return MatrixPayload(
            mapping_version_id=mapping,
            versions=versions,
            generated_at=self._generated_at(snapshot),
            columns=self.columns,
            rows=self.rows,
            cells=cells,
            reader_totals=reader_totals,
            physical_total=total,
            stale_sources=stale,
        )

    def _neutralise_current_cells(
        self,
        cells: Sequence[MappingCell],
        versions: VersionTriple,
        snapshot: Any,
    ) -> list[MappingCell]:
        stale_readers = _active_stale_readers(snapshot)
        known_model = str(versions.model_set_id or "")
        model_known = bool(known_model) and known_model != _MODEL_SET_PLACEHOLDER
        out: list[MappingCell] = []
        for cell in cells:
            prov = cell.provenance
            older = (
                (bool(prov.topology_version_id) and prov.topology_version_id != versions.topology_version_id)
                or (bool(prov.mapping_version_id) and prov.mapping_version_id != versions.mapping_version_id)
                or (
                    model_known
                    and bool(prov.model_version_id)
                    and prov.model_version_id != known_model
                )
            )
            if cell.reader_id in stale_readers:
                # Dev.69 item 463: a stale-reader cell must not keep a
                # confirmed/direct mapping beside an em-dash estimate, even
                # when it is also an older-version cell (live dev.69 stale
                # plugs were topo-1883 vs active topo-1891).  Stale wins: it
                # is neutralised like a demoted cell (mapping, visual, power
                # and confidence unknown/null); only stored history stays raw.
                out.append(_demoted_cell(cell))
            elif older:
                out.append(_neutralised_cell(cell))
            else:
                out.append(cell)
        return out

    def _filter_cells(self, cells: Sequence[MappingCell], filters: MatrixFilters) -> list[MappingCell]:
        out = list(cells)
        panel_readers = (
            _matching_leaf_ids(self.columns, filters.panel, "reader") if filters.panel else set()
        )
        room_rows = _matching_leaf_ids(self.rows, filters.room, "row") if filters.room else set()
        results: list[MappingCell] = []
        for cell in out:
            if filters.reader and cell.reader_id != filters.reader:
                continue
            if filters.row_kind and str(cell.row_kind) != filters.row_kind:
                continue
            if filters.mapping_status and str(cell.mapping.mapping_status) != filters.mapping_status:
                continue
            if filters.identifiability and str(cell.identifiability) != filters.identifiability:
                continue
            if filters.visual and str(cell.visual) != filters.visual:
                continue
            if filters.active_state and str(cell.power.operating_state) != filters.active_state:
                continue
            if filters.min_confidence is not None:
                confidence = _confidence_value(cell)
                if confidence is None or confidence < filters.min_confidence:
                    continue
            if filters.panel and cell.reader_id not in panel_readers:
                continue
            if filters.room and cell.row_id not in room_rows:
                continue
            results.append(cell)
        if filters.reader and not any(cell.reader_id == filters.reader for cell in results):
            # A historical reader that had no live cell at ``at`` is an honest
            # empty result — never a fabricated zero-valued cell.
            return []
        size = max(1, int(filters.page_size))
        start = (max(1, int(filters.page)) - 1) * size
        return results[start : start + size]

    # -- drill-downs (HB §19.4) ---------------------------------------------- #

    def cell_detail(
        self,
        row_id: str,
        reader_id: str,
        *,
        row_kind: str | None = None,
        snapshot: Any = None,
    ) -> CellDetail:
        kind = row_kind or "device"
        pin = self._snapshot_instant(snapshot)
        detail_window = getattr(self.source, "detail_window", None)
        window: CellDetailWindow | None = None
        if callable(detail_window):
            window = detail_window(str(row_id), str(reader_id), kind)
            history = list(window.history)
            # Dev.69 item 459: a bounded window whose newest row postdates the
            # pinned instant cannot show the pinned history; fall back to the
            # full history (clamped below) like a raw source.
            if (
                pin is not None
                and window.latest is not None
                and self._cell_is_after(window.latest, pin)
            ):
                full_getter = getattr(self.source, "history", None)
                if callable(full_getter):
                    try:
                        history = list(
                            full_getter(str(row_id), str(reader_id), kind)
                        )
                    except Exception:  # noqa: BLE001 - keep the window slice
                        history = list(window.history)
        else:
            history = self.source.history(str(row_id), str(reader_id), kind)
        history = self._history_at_instant(history, pin)
        cells = history
        if not cells:
            page = self.source.page(
                {"row_id": str(row_id), "reader_id": str(reader_id), "row_kind": kind},
                page=1,
                page_size=2,
            )
            cells = self._cells_at_instant(page, pin)
        cell = cells[-1] if cells else None
        synthesized_current = False
        snapshot_versions: VersionTriple | None = None
        if snapshot is not None:
            # Dev.53 item E1: a RETIRED stored history row is not a current
            # cell.  The current view derives the cell from the grid pipeline
            # (neutralisation, off-tree, snapshot overlay/synthesis), so a
            # retired history row never shadows the synthesized current cell.
            retired_history = (
                cell is not None
                and str(cell.mapping.mapping_status) == MappingStatus.RETIRED.value
            )
            current_cell = None if retired_history else cell
            # Dev.52 item 2: when no stored cell exists for this pair, a
            # confirmed numeric snapshot estimate still yields the same
            # synthesized current-view cell the grid publishes.
            version_cells = [current_cell] if current_cell is not None else []
            _, snapshot_versions = self._version_info(version_cells, snapshot)
            versions = snapshot_versions
            if current_cell is not None:
                cell = self._neutralise_current_cells([current_cell], versions, snapshot)[0]
                if self._is_off_tree(cell):
                    cell = _off_tree_cell(cell)
                cell = self._neutralise_demoted([cell])[0]
                cell = self._neutralise_implausible_ct([cell])[0]
                cell = self._apply_snapshot_estimates(
                    [cell], versions, snapshot, synthesize=True
                )[0]
            else:
                synthesized = [
                    candidate
                    for candidate in self._apply_snapshot_estimates(
                        [], versions, snapshot, synthesize=True
                    )
                    if candidate.row_id == str(row_id)
                    and candidate.reader_id == str(reader_id)
                    and str(candidate.row_kind) == kind
                ]
                cell = synthesized[0] if synthesized else None
                synthesized_current = cell is not None
        elif cell is not None and self._is_off_tree(cell):
            cell = _off_tree_cell(cell)
        if cell is not None:
            cell = self._neutralise_demoted([cell])[0]
            cell = self._neutralise_implausible_ct([cell])[0]
        # Dev.53 item E1: when the current view synthesizes the cell or the
        # stored history ends in a RETIRED row, those historical transitions
        # are history, not current contradictions.  The raw history slices and
        # their totals are still returned unchanged.
        skip_history_contradictions = snapshot is not None and (
            synthesized_current
            or (
                bool(cells)
                and str(cells[-1].mapping.mapping_status) == MappingStatus.RETIRED.value
            )
        )
        if cell is not None:
            cell = _nonpoint_claim_cell(cell)
            cell = _decay_cell_freshness(
                cell, self._generated_at(snapshot), snapshot=snapshot
            )
            cell = _clear_unknown_cell_confidence(cell)
            if pin is not None:
                cell = self._clamp_cell_stamp(cell, pin)
        if cell is None:
            # Honest empty detail: no fabricated cell, no zero-valued estimate.
            now = self._clock()
            stamp = pin or (now if isinstance(now, datetime) else _FIXED_ORIGIN)
            cell = MappingCell(
                row_kind=kind,  # type: ignore[arg-type]
                row_id=str(row_id),
                reader_id=str(reader_id),
                mapping=CellMapping(
                    observability=Observability.NOT_OBSERVABLE,
                    relation_type=None,
                    mapping_status=MappingStatus.UNKNOWN,
                    valid_from=stamp,
                ),
                power=CellPower(measurement_status=EstimateStatus.UNKNOWN),
                identifiability=IdentifiabilityStatus.INSUFFICIENT_EVIDENCE,
                event_association=CellEvents(),
                confidence=ConfidenceVectorV3(),
                provenance=CellProvenance(
                    topology_version_id="", mapping_version_id=self._mapping_version_id or "map-1"
                ),
                timestamps=CellTimestamps(first_observed_at=stamp, last_observed_at=stamp, updated_at=stamp),
                visual="not_observable",
            )
        events_block = cell.event_association
        event_groups: list[dict[str, Any]] = []
        for event_id in list(getattr(events_block, "matched_event_ids", ()) or ()):
            event_groups.append({"event_group_id": event_id})
        if not event_groups and events_block.matched_event_count:
            event_groups.append(
                {
                    "event_group_id": None,
                    "matched": events_block.matched_event_count,
                    "confirmed": events_block.confirmed_match_count,
                    "provisional": events_block.provisional_match_count,
                }
            )
        uncertainty: list[str] = []
        if str(cell.mapping.mapping_status) in ("unknown", "learning", "provisional"):
            uncertainty.append(f"mapping status is {cell.mapping.mapping_status}")
        if str(cell.identifiability) in ("insufficient_evidence", "non_identifiable"):
            uncertainty.append(f"identifiability is {cell.identifiability}")
        if cell.power.estimated_power_w is None:
            uncertainty.append("no point estimate (absent, not zero)")
        if cell.power.bounds is None:
            uncertainty.append("no justified bounds")
        # Dev.63 item 406: a withheld class contradiction names the declared
        # non-lighting circuit in plain English.
        ct_label = self._implausible_ct.get(
            (str(cell.row_kind), str(cell.row_id), str(cell.reader_id))
        )
        if ct_label:
            from ..electrical.ct_class import uncertainty_reason

            uncertainty.append(uncertainty_reason(ct_label))
        if window is not None:
            contradictions = list(window.contradictions)
            contradictions_total = window.contradictions_total
            if window.latest is not None:
                status_now = str(cell.mapping.mapping_status)
                # Dev.54 F2: only the current mapping generation can
                # contradict the rendered cell.  A rendered cell whose
                # provenance mapping version differs from the active mapping
                # version (an old-version cell neutralised for the read view)
                # is history, and its stored rows are not current evidence.
                rendered_mapping_version = str(cell.provenance.mapping_version_id or "")
                active_mapping = str(
                    snapshot_versions.mapping_version_id
                    if snapshot_versions is not None
                    else self._version_info([cell], snapshot)[1].mapping_version_id
                )
                version_current = (
                    bool(active_mapping)
                    and rendered_mapping_version == active_mapping
                )
                generation_changed = (
                    status_now != window.latest_status
                    or not version_current
                )
                if generation_changed:
                    # A read-time neutralisation/overlay changes the rendered
                    # status or mapping generation: contradictions are
                    # reported against the rendered cell (same as the
                    # full-history loop over ``cells``).  The bounded read
                    # recomputes the window for that status/generation.
                    if not version_current:
                        contradictions = []
                        contradictions_total = 0
                    else:
                        # The source window was built for the stored cell's
                        # generation; recompute it for the rendered status and
                        # mapping generation (still bounded in the source).
                        window = self.source.detail_window(  # type: ignore[attr-defined]
                            str(row_id),
                            str(reader_id),
                            kind,
                            target_status=status_now,
                            mapping_version_id=rendered_mapping_version or None,
                            valid_from=cell.mapping.valid_from,
                        )
                        contradictions = list(window.contradictions)
                        contradictions_total = window.contradictions_total
                elif not version_current or status_now == MappingStatus.RETIRED.value:
                    contradictions = []
                    contradictions_total = 0
            if skip_history_contradictions:
                contradictions = []
                contradictions_total = 0
            return CellDetail(
                cell=cell,
                mapping_history=history[-MAPPING_HISTORY_LIMIT:],
                mapping_history_total=window.history_total,
                event_groups=event_groups,
                evidence_refs=list(cell.provenance.evidence_refs),
                confidence_components=cell.confidence,
                uncertainty_reasons=uncertainty,
                contradictions=contradictions,
                contradictions_total=contradictions_total,
            )
        contradictions_total = 0
        recent_contradictions: deque[dict[str, Any]] = deque(maxlen=CONTRADICTIONS_LIMIT)
        rendered_mapping_version = str(cell.provenance.mapping_version_id or "")
        active_mapping = str(
            snapshot_versions.mapping_version_id
            if snapshot_versions is not None
            else self._version_info([cell], snapshot)[1].mapping_version_id
        )
        version_current = bool(active_mapping) and rendered_mapping_version == active_mapping
        current_status = str(cell.mapping.mapping_status)
        if version_current and current_status != MappingStatus.RETIRED.value:
            window_start = _as_utc(cell.mapping.valid_from)
            for previous in cells[:-1]:
                if str(previous.mapping.mapping_status) == current_status:
                    continue
                if str(previous.mapping.mapping_status) == MappingStatus.RETIRED.value:
                    continue
                if str(previous.provenance.mapping_version_id) != rendered_mapping_version:
                    continue
                if _as_utc(previous.timestamps.updated_at) < window_start:
                    continue
                recent_contradictions.append(
                    {
                        "at": previous.timestamps.updated_at.isoformat(),
                        "from": str(previous.mapping.mapping_status),
                        "to": current_status,
                    }
                )
                contradictions_total += 1
        contradictions = list(recent_contradictions)
        if skip_history_contradictions:
            contradictions = []
            contradictions_total = 0
        return CellDetail(
            cell=cell,
            mapping_history=list(history[-MAPPING_HISTORY_LIMIT:]),
            mapping_history_total=len(history),
            event_groups=event_groups,
            evidence_refs=list(cell.provenance.evidence_refs),
            confidence_components=cell.confidence,
            uncertainty_reasons=uncertainty,
            contradictions=contradictions,
            contradictions_total=contradictions_total,
        )

    def reader_detail(
        self,
        reader_id: str,
        *,
        snapshot: Any = None,
        root_reader_ids: Sequence[str] = (),
    ) -> ReaderDetail:
        pin = self._snapshot_instant(snapshot)
        cells = self.source.page({"reader_id": str(reader_id)}, page=1, page_size=MatrixFilters.MAX_PAGE_SIZE)
        if pin is not None:
            cells = self._cells_at_instant(cells, pin)
        # Resolve the view triple exactly like ``/matrix`` payload(): when this
        # reader has no cell of its own, a placeholder model id must still be
        # filled from the view's cells (never a reader-specific placeholder).
        version_cells = cells or self.source.page({}, page=1, page_size=1)
        _, versions = self._version_info(version_cells, snapshot)
        if snapshot is not None and cells:
            cells = self._neutralise_current_cells(cells, versions, snapshot)
        cells = self._neutralise_off_tree(cells)
        cells = self._neutralise_demoted(cells)
        cells = self._neutralise_implausible_ct(cells)
        if snapshot is not None:
            # Synthesize even when the reader has no stored cell yet (dev.52):
            # an explicit reader filter keeps only this reader's cells.
            cells = self._apply_snapshot_estimates(
                cells, versions, snapshot, synthesize=True
            )
            cells = [
                cell
                for cell in cells
                if str(cell.reader_id) == str(reader_id)
            ]
        cells = self._neutralise_nonpoint_claims(cells)
        cells = [
            _decay_cell_freshness(cell, self._generated_at(snapshot), snapshot=snapshot)
            for cell in cells
        ]
        cells = [_clear_unknown_cell_confidence(cell) for cell in cells]
        if snapshot is not None:
            totals: ReaderColumnSummary = totals_from_snapshot(
                cells,
                snapshot,
                root_reader_ids=root_reader_ids,
                column_reader_ids=self._column_reader_ids,
                withheld_readers=self._withheld_reader_ids(cells),
            )[0].get(str(reader_id), ReaderColumnSummary())
        else:
            totals = reader_totals_from_cells(
                cells, None, column_reader_ids=self._column_reader_ids
            ).get(str(reader_id), ReaderColumnSummary())
        relations: list[dict[str, Any]] = []
        getter = getattr(self.topology_view, "edges", None) if self.topology_view is not None else None
        if callable(getter):
            for edge in getter():
                source = str(getattr(edge, "source_endpoint_id", "") or "")
                target = str(getattr(edge, "target_endpoint_id", "") or "")
                if source != str(reader_id) and target != str(reader_id):
                    continue
                relations.append(
                    {
                        "edge_id": str(getattr(edge, "edge_id", "")),
                        "relation": str(getattr(getattr(edge, "relation", None), "value", getattr(edge, "relation", ""))),
                        "source_endpoint_id": source,
                        "target_endpoint_id": target,
                        "lifecycle": str(getattr(getattr(edge, "lifecycle", None), "value", getattr(edge, "lifecycle", ""))),
                    }
                )
        # Dev.67 E1: carry the totals' capped contributions so the drill
        # agrees with the grid's ``known_contrib_w`` for a measured-only
        # reader (the stored measured cell may be stale vs the reading).
        known = list(totals.known_contributions)
        # HB §19.4 (dev.48): the reader residual rule lives in one function,
        # ``reader_residual_from_components`` (mapping/projection.py), already
        # applied by ``totals_from_snapshot`` / ``reader_totals_from_cells``:
        # measured − known − unknown when the reader has a measured reading
        # and local contributions (negative -> None), else the residual
        # engine's point.  The drill-down never derives a second time.
        residual = totals.residual_w
        scope = " / ".join(label for label in _path_labels(self.columns, str(reader_id), reader=True) if label)
        return ReaderDetail(
            reader_id=str(reader_id),
            scope=scope or None,
            topology_relations=relations,
            measured_w=totals.measured_w,
            known_contrib_w=totals.known_contrib_w,
            known_contributions=known,
            residual_w=residual,
            unknown_w=totals.unknown_w,
            generated_at=self._generated_at(snapshot),
            versions=versions,
        )

    def row_detail(self, row_id: str, *, snapshot: Any = None) -> RowDetail:
        pin = self._snapshot_instant(snapshot)
        raw_cells = self.source.page({"row_id": str(row_id)}, page=1, page_size=MatrixFilters.MAX_PAGE_SIZE)
        if pin is not None:
            raw_cells = self._cells_at_instant(raw_cells, pin)
        cells = raw_cells
        version_cells = cells or self.source.page({}, page=1, page_size=1)
        _, versions = self._version_info(version_cells, snapshot)
        if snapshot is not None and cells:
            cells = self._neutralise_current_cells(cells, versions, snapshot)
        cells = self._neutralise_off_tree(cells)
        cells = self._neutralise_demoted(cells)
        cells = self._neutralise_implausible_ct(cells)
        if snapshot is not None:
            # Synthesize even when the row has no stored cell yet (dev.52);
            # the explicit row filter keeps only this row's cells.
            cells = self._apply_snapshot_estimates(
                cells, versions, snapshot, synthesize=True
            )
            cells = [cell for cell in cells if str(cell.row_id) == str(row_id)]
        cells = self._neutralise_nonpoint_claims(cells)
        cells = [
            _decay_cell_freshness(cell, self._generated_at(snapshot), snapshot=snapshot)
            for cell in cells
        ]
        cells = [_clear_unknown_cell_confidence(cell) for cell in cells]
        readers = sorted({cell.reader_id for cell in cells})
        operating_state = next(
            (cell.power.operating_state for cell in cells if cell.power.operating_state is not None),
            None,
        )
        profile_ref = next(
            (cell.power.expected_profile_ref for cell in cells if cell.power.expected_profile_ref is not None),
            None,
        )
        kind = str(cells[0].row_kind) if cells else RowKind.DEVICE.value
        # Dev.66 E1d: the row drill's mapping history never advertises watts
        # for a subject demoted to a concrete placeholder or outside the active
        # tree (mapping status and timestamp stay); measured plugs and
        # ``cell_detail.mapping_history`` keep their stored point.
        history = [
            {
                "reader_id": cell.reader_id,
                "mapping_status": str(cell.mapping.mapping_status),
                "updated_at": cell.timestamps.updated_at.isoformat(),
                "estimated_power_w": (
                    None
                    if self._is_demoted(cell) or self._is_off_tree(cell)
                    else cell.power.estimated_power_w
                ),
            }
            for cell in raw_cells
        ]
        label = next(
            (
                str(getattr(node, "label", ""))
                for node in _tree_leaves(self.rows, "device")
                if str(getattr(node, "row_id", "")) == str(row_id)
            ),
            str(row_id),
        )
        return RowDetail(
            row_id=str(row_id),
            kind=kind,  # type: ignore[arg-type]
            label=label,
            operating_state=operating_state,
            power_profile_ref=profile_ref,
            observed_readers=readers,
            mapping_history=history,
            cells=cells,
            generated_at=self._generated_at(snapshot),
            versions=versions,
        )


__all__ = [  # noqa: F811 - final authoritative export list
    "CellSource",
    "SqliteCellSource",
    "StoreCellSource",
    "MatrixFilters",
    "MatrixService",
    "cells_hash",
    "etag_for",
    "decode_cell",
]

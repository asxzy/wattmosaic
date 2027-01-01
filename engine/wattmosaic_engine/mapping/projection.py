"""Pure v3 matrix projection (M1, design §8 / HB §9–10).

``materialise_cells`` turns an operator + estimates + mapping + history +
snapshot into the sparse set of :class:`MappingCell` objects, together with the
per-reader and physical totals.  It is a pure function of injected inputs: no
database and no wall clock (the time comes from the snapshot / operator ``at``).

Key rules (design §8, DEC-19, DEC-27):

* a cell exists only when the mapping edge, an EXPECTED ancestor, a match
  history, or a conflicted/retired history justifies it;
* identifiability is its own field, never part of the mapping status;
* contributions come from *current* estimates, never a model's total as a
  stand-in (``mapping.py:430-436`` today);
* ``physical_total`` counts each subject once (from estimates and group sums)
  plus the main residual; reader totals are per column and never summed;
* absent values are ``None``, never ``0.0`` (HB §18).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from collections.abc import Mapping as MappingABC
from datetime import UTC, datetime
from typing import Any

from wattmosaic_engine.contracts import (
    Bounds,
    CellEvents,
    CellMapping,
    CellPower,
    CellProvenance,
    CellTimestamps,
    ConfidenceVectorV3,
    EstimateStatus,
    IdentifiabilityStatus,
    MappingCell,
    MappingStatus,
    Observability,
    PhysicalTotal,
    ReaderColumnSummary,
    RelationType,
)
from wattmosaic_engine.contracts.foundation import _BOUNDS_ALLOW_POINT
from wattmosaic_engine.runtime.interfaces import EntryMeta, ObservationOperator

from .cells import finite_or_none, validate_bounds_bracket, visual_category

__all__: list[str] = [
    "materialise_cells",
    "materialise_matrix",
    "operator_root_readers",
    "physical_total_from_cells",
    "reader_totals_from_cells",
    "totals_from_snapshot",
]

_SUBJECT_DELIMITER = "|"


def operator_root_readers(operator: ObservationOperator) -> tuple[str, ...]:
    """The topology root reader(s) encoded in ``operator`` (never by name).

    H(T, M, t) carries the CONFIRMED CONTAINS ancestry of the topology it was
    built from, in two places:

    * every unknown scope ``S`` lists ``S``'s own row plus its ancestors' rows,
      so each other reader in a scope is an ancestor of ``S``;
    * a subject column's entries walk its CONTAINS path upwards: the most
      specific reader has an empty edge path and the depth-``d`` ancestor a
      path of ``d`` edges.  A column with two entries at the same depth (a
      SHARED_LOAD partner beside a parent) is ambiguous and is skipped.

    A root is a reader that is an ancestor of some reader and has no ancestor
    itself.  No ancestry at all yields ``()``: the root is unknown, so the
    root residual is ``None`` (HB §18), not some reader's residual.
    """
    rows = operator.rows
    ancestors: dict[str, set[str]] = {}
    for scope, indices in operator.unknown_scopes:
        for index in indices:
            if index < len(rows) and rows[index].reader_id != scope:
                ancestors.setdefault(str(scope), set()).add(rows[index].reader_id)
    by_column: dict[int, list[tuple[int, str]]] = {}
    for (row, column), entry in operator.entries.items():
        if row < len(rows):
            depth = len(getattr(entry, "edge_ids", ()) or ())
            by_column.setdefault(column, []).append((depth, rows[row].reader_id))
    for chain in by_column.values():
        depths = [depth for depth, _reader in chain]
        if len(set(depths)) != len(depths) or 0 not in depths:
            continue
        chain.sort()
        for position, (_depth, reader) in enumerate(chain):
            for _higher_depth, higher in chain[position + 1:]:
                ancestors.setdefault(reader, set()).add(higher)
    parents = {parent for found in ancestors.values() for parent in found}
    return tuple(sorted(parents - {r for r, found in ancestors.items() if found}))

_NON_POINT_IDENTIFIABILITY = frozenset(
    {
        IdentifiabilityStatus.NON_IDENTIFIABLE,
        IdentifiabilityStatus.INSUFFICIENT_EVIDENCE,
    }
)


def _subject_key(kind: str, subject_id: str) -> str:
    return f"{kind}{_SUBJECT_DELIMITER}{subject_id}"


def _value(item: Any) -> str:
    return str(item.value) if hasattr(item, "value") else str(item)


# --------------------------------------------------------------------------- #
# Input normalisation: result_or_snapshot and history can be objects or dicts.
# --------------------------------------------------------------------------- #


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


def _device_estimates(result_or_snapshot: Any) -> list[Any]:
    return list(_resolve(result_or_snapshot, "device_estimates") or ())


def _group_estimates(result_or_snapshot: Any) -> list[Any]:
    return list(_resolve(result_or_snapshot, "group_estimates") or ())


def _unknown_estimates(result_or_snapshot: Any) -> list[Any]:
    return list(_resolve(result_or_snapshot, "unknown_estimates") or ())


def _residual_by_reader(result_or_snapshot: Any) -> MappingABC[str, Any]:
    value = _resolve(result_or_snapshot, "residual_w_by_reader", "reader_residuals")
    return value if isinstance(value, MappingABC) else {}


def _versions(result_or_snapshot: Any, operator: ObservationOperator) -> tuple[str, str, str | None]:
    versions = _resolve(result_or_snapshot, "versions")
    topo = _resolve(versions, "topology_version_id") if versions is not None else None
    mapping = _resolve(versions, "mapping_version_id") if versions is not None else None
    model = _resolve(versions, "model_set_id") if versions is not None else None
    # Fall back to the operator for version ids when the snapshot has none.
    topo = topo or operator.topology_version_id
    mapping = mapping or operator.mapping_version_id
    if model is None:
        model = _resolve(result_or_snapshot, "model_version_id")
    return str(topo), str(mapping), str(model) if model is not None else None


def _at(result_or_snapshot: Any, operator: ObservationOperator) -> datetime:
    for name in ("computed_at", "observed_at", "at"):
        value = _resolve(result_or_snapshot, name)
        if isinstance(value, datetime):
            return value
    return operator.at


# --------------------------------------------------------------------------- #
# History lookup (match history + conflicted/retired history).
# --------------------------------------------------------------------------- #


def _row_members_subject_on_reader(row: Any, subject_id: str, reader_id: str) -> bool:
    """True when ``row`` names ``subject_id`` as a member on ``reader_id``.

    History rows from I4 (``HistoryRow`` / ``EvidenceRepository`` rows) can
    carry a per-subject ``members`` mapping with each member's reader.  When
    the row has that detail, the reader must match the member's reader; only
    legacy rows without it fall back to the row-level ``reader_ids`` set.
    """
    members = _resolve(row, "members")
    if members:
        matched = False
        for member in members:
            member_subject = _resolve(member, "subject_id")
            if str(member_subject) != str(subject_id):
                continue
            member_reader = _resolve(member, "reader_id")
            if member_reader is not None and str(member_reader) != str(reader_id):
                continue
            matched = True
        if not matched:
            return False
    elif isinstance(row, MappingABC):
        if subject_id not in (row.get("subject_ids") or ()):
            return False
    else:
        subject_ids = _resolve(row, "subject_ids")
        if subject_ids is not None and subject_id not in [str(s) for s in subject_ids]:
            return False
    if reader_id == "*":
        return True
    reader_ids = _resolve(row, "reader_ids")
    if reader_ids:
        return str(reader_id) in {str(r) for r in reader_ids}
    return True


def _history_entries(history: Any, subject_id: str, reader_id: str) -> list[Any]:
    """Find history rows relevant to a (subject, reader) cell.

    A row counts only when it names this subject as a member on this reader;
    the old implementation returned every event touching the subject across
    any reader, which leaked one reader's counts onto every cell of the
    subject (item 169).
    """
    if history is None:
        return []
    getter = getattr(history, "events_touching", None)
    rows: list[Any] = []
    if callable(getter):
        try:
            rows = list(getter((subject_id,), datetime.min))  # type: ignore[arg-type]
        except TypeError:
            rows = []
    elif isinstance(history, MappingABC):
        rows = list(history.get("rows", history.get("events", ())))
    else:
        return []
    out: list[Any] = []
    for row in rows:
        subject_ids = _resolve(row, "subject_ids")
        if subject_ids is not None and subject_id not in [str(s) for s in subject_ids]:
            continue
        if reader_id != "*" and not _row_members_subject_on_reader(row, subject_id, reader_id):
            continue
        out.append(row)
    return out


def _history_counts(entries: Sequence[Any]) -> tuple[int, int]:
    """(independent match count, conflicted/retired count) from history rows."""
    matched = 0
    terminal = 0
    for entry in entries:
        status = _resolve(entry, "status", "match_state", "lifecycle")
        status_text = _value(status) if status is not None else ""
        if status_text in ("confirmed", "provisional", "matched", "final"):
            matched += 1
        if status_text in ("conflicted", "retired", "rejected", "suspected_change"):
            terminal += 1
    return matched, terminal


# --------------------------------------------------------------------------- #
# Estimate and observability helpers.
# --------------------------------------------------------------------------- #


def _estimate_point(est: Any) -> float | None:
    """The current point estimate, never a model total stand-in (HB §18)."""
    point = finite_or_none(_resolve(est, "point_w", "estimated_power_w", "value_w"))
    if point is None:
        return None
    # DEC-19: a non-identifiable member never gets a number.
    ident = _resolve(est, "identifiability")
    if ident is not None and _value(ident) in {_value(x) for x in _NON_POINT_IDENTIFIABILITY}:
        return None
    return point


def _estimate_is_confirmed_numeric(est: Any) -> bool:
    """A confirmed numeric estimate a matrix cell may publish (dev.46 A2).

    Point present and finite, status ESTIMATED/MEASURED, identifiability
    IDENTIFIABLE, no unavailable reason, not provisional, and not a group
    member (a group row carries the sum).  Mapping status is independent:
    an unconfirmed mapping keeps its honest PROVISIONAL/UNKNOWN status.
    """
    if est is None:
        return False
    point = finite_or_none(_resolve(est, "point_w", "estimated_power_w", "value_w"))
    if point is None:
        return False
    status = _estimate_status(est)
    if status not in (EstimateStatus.ESTIMATED, EstimateStatus.MEASURED):
        return False
    if status is EstimateStatus.MEASURED:
        method = _value(_resolve(est, "method")) if _resolve(est, "method") is not None else ""
        if method != "direct_reading":
            return False
    if _estimate_identifiability(est) is not IdentifiabilityStatus.IDENTIFIABLE:
        return False
    if bool(_resolve(est, "provisional")):
        return False
    reason = _resolve(est, "unavailable_reason")
    if isinstance(reason, str) and reason:
        return False
    return not _resolve(est, "group_id")


def _estimate_source_reader(est: Any) -> str | None:
    readers = [str(r) for r in (_resolve(est, "source_reader_ids") or ()) if r]
    return readers[0] if len(readers) == 1 else None


def _estimate_status(est: Any) -> EstimateStatus:
    status = _resolve(est, "status")
    if status is None:
        return EstimateStatus.UNKNOWN
    try:
        return EstimateStatus(_value(status))
    except ValueError:
        return EstimateStatus.UNKNOWN


def _estimate_identifiability(est: Any) -> IdentifiabilityStatus:
    ident = _resolve(est, "identifiability")
    if ident is None:
        return IdentifiabilityStatus.INSUFFICIENT_EVIDENCE
    try:
        return IdentifiabilityStatus(_value(ident))
    except ValueError:
        return IdentifiabilityStatus.INSUFFICIENT_EVIDENCE


def _cell_power(*, bounds: Bounds | None, **fields: Any) -> CellPower:
    """Build a :class:`CellPower`, carrying an I5 point interval through.

    A MEASURED / IDENTIFIABLE estimate's zero-width :class:`Bounds` can only be
    made by the private ``Bounds._point`` path.  ``CellPower.bounds`` is
    ``Bounds | None``, and pydantic re-runs the interval validator on a union
    member, so the already-validated point used to raise and abort the whole
    matrix update.  Only an existing ``Bounds`` instance is let through.
    """
    point = (
        isinstance(bounds, Bounds)
        and bounds.lower_w is not None
        and bounds.lower_w == bounds.upper_w
    )
    token = _BOUNDS_ALLOW_POINT.set(True) if point else None
    try:
        return CellPower(bounds=bounds, **fields)
    finally:
        if token is not None:
            _BOUNDS_ALLOW_POINT.reset(token)


def _build_estimate_bounds(
    lower: float | None, upper: float | None, basis: Any
) -> Bounds | None:
    """Build ``Bounds`` from loose estimate data, preserving point intervals.

    A duck-typed estimate can carry a zero-width (point) interval as plain
    values; the public ``Bounds`` constructor rejects that, so route it through
    the trusted ``_point`` path exactly like an already-validated instance.
    """
    if lower is None and upper is None and basis is None:
        return None
    if lower is not None and upper is not None and lower == upper:
        return Bounds._point(
            float(lower), str(basis) if basis is not None else None
        )
    return Bounds(
        lower_w=lower,
        upper_w=upper,
        basis=str(basis) if basis is not None else None,
    )


def _estimate_bounds(est: Any) -> Bounds | None:
    bounds = _resolve(est, "bounds")
    if bounds is None:
        return None
    if isinstance(bounds, Bounds):
        resolved = bounds
    elif isinstance(bounds, MappingABC):
        resolved = _build_estimate_bounds(
            finite_or_none(bounds.get("lower_w")),
            finite_or_none(bounds.get("upper_w")),
            bounds.get("basis"),
        )
    else:
        lower = finite_or_none(_resolve(bounds, "lower_w"))
        upper = finite_or_none(_resolve(bounds, "upper_w"))
        resolved = _build_estimate_bounds(lower, upper, _resolve(bounds, "basis"))
    if resolved is None:
        return None
    # Dev.68 read-layer repair: an estimate's point is the truth its cell
    # renders, so an interval that does not bracket the point (a stored
    # zero-width point left behind when a test/old engine moved the point, or
    # a stale fixed ceiling below a larger estimate) must never make
    # ``MappingCell`` reject the whole matrix read.  Measured points carry the
    # exact point interval (I5); estimated intervals are widened to bracket
    # their point, preserving the justified basis.
    point = finite_or_none(_resolve(est, "point_w"))
    if point is None:
        return resolved
    lower = resolved.lower_w
    upper = resolved.upper_w
    if (lower is None or float(lower) <= point) and (
        upper is None or float(upper) >= point
    ):
        return resolved
    basis: Any = resolved.basis
    if hasattr(basis, "value"):
        basis = basis.value
    if _estimate_status(est) is EstimateStatus.MEASURED:
        return Bounds._point(point, basis or "posterior")
    new_lower = lower if lower is None else min(float(lower), point)
    new_upper = upper if upper is None else max(float(upper), point)
    return _build_estimate_bounds(new_lower, new_upper, basis)


def _estimate_confidence(est: Any) -> ConfidenceVectorV3:
    confidence = _resolve(est, "confidence")
    if isinstance(confidence, ConfidenceVectorV3):
        return confidence
    if isinstance(confidence, MappingABC):
        fields = ConfidenceVectorV3.model_fields
        data = {key: confidence.get(key) for key in fields if key in confidence}
        return ConfidenceVectorV3(**data)
    return ConfidenceVectorV3()


# --------------------------------------------------------------------------- #
# Observability / mapping status derivation.
# --------------------------------------------------------------------------- #


_CONFIRMED_MAPPING_LIFECYCLES = frozenset({"confirmed", "structural"})


def _lifecycle_value(lifecycle: Any | None) -> str | None:
    if lifecycle is None:
        return None
    return _value(lifecycle)


def _mapping_view_lifecycle(mapping_view: Any, subject: tuple[str, str]) -> Any | None:
    """Best-effort lifecycle of a subject's mapping edge (duck-typed)."""
    if mapping_view is None:
        return None
    fn = getattr(mapping_view, "edge_lifecycle", None)
    if callable(fn):
        try:
            value = fn(subject)
        except Exception:  # pragma: no cover - defensive for odd test doubles
            value = None
        if value is not None:
            return value
    edges_fn = getattr(mapping_view, "edges", None)
    if callable(edges_fn):
        try:
            edges = tuple(edges_fn())
        except TypeError:  # pragma: no cover - defensive for odd test doubles
            edges = ()
        for edge in edges:
            if (str(edge.subject_kind), str(edge.subject_id)) == (
                str(subject[0]),
                str(subject[1]),
            ):
                return edge.lifecycle
    return None


def _observability_and_status(
    entry_meta: EntryMeta,
    *,
    mapping_lifecycle: Any | None = None,
) -> tuple[Observability, MappingStatus, RelationType | None]:
    """Derive (observability, mapping_status, relation_type) for an H entry.

    ``EntryMeta.observability`` (DIRECT / EXPECTED / …) from the operator is the
    authority, but only a CONFIRMED mapping edge may yield DIRECT/CONFIRMED
    (item 30): a candidate/provisional mapping is never DIRECT/CONFIRMED even
    when stale metadata claims DIRECT.  The mapping status is *independent* of
    identifiability: CONFIRMED for DIRECT/CONFIRMED-edge entries, PROVISIONAL
    for soft edges and otherwise UNKNOWN.
    """
    observability = entry_meta.observability
    lifecycle = entry_meta.edge_lifecycle
    if lifecycle is None and mapping_lifecycle is not None:
        lifecycle = mapping_lifecycle
    if isinstance(observability, str):
        try:
            observability = Observability(observability)
        except ValueError:
            observability = Observability.UNKNOWN
    lifecycle_value = _lifecycle_value(lifecycle)

    relation_type: RelationType | str | None = None
    if lifecycle_value == "provisional":
        status = MappingStatus.PROVISIONAL
    elif lifecycle_value == "conflicted":
        status = MappingStatus.CONFLICTED
    elif lifecycle_value == "retired":
        status = MappingStatus.RETIRED
    elif lifecycle_value == "suspected_change":
        status = MappingStatus.SUSPECTED_CHANGE
    elif lifecycle_value in _CONFIRMED_MAPPING_LIFECYCLES or lifecycle_value is None:
        # A STRUCTURAL (legacy "confirmed") CONTAINS path makes the EXPECTED
        # ancestor mapping CONFIRMED too (design §8).
        status = (
            MappingStatus.CONFIRMED
            if observability is Observability.DIRECT
            else MappingStatus.UNKNOWN
        )
        if observability is Observability.DIRECT:
            relation_type = None
        elif lifecycle_value in _CONFIRMED_MAPPING_LIFECYCLES:
            status = MappingStatus.CONFIRMED
        else:
            status = MappingStatus.UNKNOWN
    else:
        # candidate (and any unknown non-confirmed state) is PROVISIONAL only.
        status = MappingStatus.PROVISIONAL
        if observability is Observability.DIRECT:
            observability = Observability.UNKNOWN
    return observability, status, relation_type


# --------------------------------------------------------------------------- #
# Main materialiser.
# --------------------------------------------------------------------------- #


def materialise_cells(
    operator: ObservationOperator,
    result_or_snapshot: Any,
    mapping_view: Any,
    match_view: Any,
    history: Any,
    *,
    root_reader_ids: Sequence[str] | None = None,
) -> tuple[list[MappingCell], dict[str, ReaderColumnSummary], PhysicalTotal]:
    """Materialise the sparse cells, reader totals and physical total.

    Pure and deterministic: for identical inputs the returned cells serialise
    byte-identically via :func:`wattmosaic_engine.mapping.cells.stable_json`.

    ``root_reader_ids`` names the active topology's root reader(s) whose
    residual enters the physical total; when omitted they are read from the
    operator's own ancestry (:func:`operator_root_readers`).

    Parameters
    ----------
    operator:
        The time-scoped ``ObservationOperator`` (T2/K08).  Its ``entries`` map
        ``(row_index, subject_index)`` to ``EntryMeta``; only non-zero entries
        produce cells, which is what makes the result sparse.
    result_or_snapshot:
        A ``JointInferenceResult`` / ``InferenceSnapshot`` (or a mapping) with
        ``device_estimates``, ``group_estimates``, ``unknown_estimates`` and
        ``residual_w_by_reader``.
    mapping_view:
        A ``MappingView`` (or duck type).  Used to decide DIRECT_ENDPOINT vs
        CONTAINS relation types.
    match_view:
        A mapping of ``subject_id -> MatchState`` (or a MatchStore snapshot).
    history:
        An ``IdentifiabilityHistory`` (or mapping) used for the match and
        conflicted/retired history that independently justifies a cell.
    """
    topo_version, map_version, model_version = _versions(result_or_snapshot, operator)
    at = _at(result_or_snapshot, operator)

    estimates = _device_estimates(result_or_snapshot)
    groups = _group_estimates(result_or_snapshot)
    unknowns = _unknown_estimates(result_or_snapshot)
    residual_by_reader = _residual_by_reader(result_or_snapshot)

    estimates_by_key = {
        _subject_key(_value(_resolve(e, "subject_kind", "kind") or "device"),
                     str(_resolve(e, "subject_id"))): e
        for e in estimates
    }

    matches: MappingABC[str, Any] = {}
    if isinstance(match_view, MappingABC):
        matches = match_view
    elif match_view is not None and callable(getattr(match_view, "snapshot", None)):
        matches = match_view.snapshot()

    cells: list[MappingCell] = []
    seen: set[tuple[str, str, str]] = set()  # (row_kind, row_id, reader_id)

    # 1. Device/component cells from the operator's non-zero H entries.  This
    #    propagates EXPECTED observability to ancestor readers because the fake
    #    and real operators both include those entries (design §8).
    for (row_index, subject_index), entry in sorted(operator.entries.items()):
        if row_index >= len(operator.rows) or subject_index >= len(operator.subjects):
            continue
        row_meta = operator.rows[row_index]
        reader_id = row_meta.reader_id
        kind, subject_id = operator.subjects[subject_index]
        kind_text = _value(kind)
        key = _subject_key(kind_text, subject_id)

        est = estimates_by_key.get(key)
        estimate_status = _estimate_status(est) if est is not None else EstimateStatus.UNKNOWN
        ident = _estimate_identifiability(est) if est is not None else IdentifiabilityStatus.INSUFFICIENT_EVIDENCE
        point = _estimate_point(est) if est is not None else None
        bounds = _estimate_bounds(est) if est is not None else None
        confidence = _estimate_confidence(est) if est is not None else ConfidenceVectorV3()
        group_id = str(_resolve(est, "group_id")) if est is not None and _resolve(est, "group_id") else None
        evidence_refs = list(_resolve(est, "evidence_refs") or ()) if est is not None else []

        history_entries = _history_entries(history, subject_id, reader_id)
        matched_count, terminal_count = _history_counts(history_entries)
        match_state = matches.get(subject_id) or matches.get(key)
        match_state_text = _value(match_state) if match_state is not None else None

        view_lifecycle = _mapping_view_lifecycle(
            mapping_view, (kind_text, subject_id)
        )
        obs, mapping_status, relation_type = _observability_and_status(
            entry, mapping_lifecycle=view_lifecycle
        )
        if obs is Observability.DIRECT and mapping_status is not MappingStatus.CONFIRMED:
            # Only a CONFIRMED mapping edge may be DIRECT (item 30).
            obs = Observability.UNKNOWN

        # A MEASURED estimate is DIRECT; otherwise DIRECT_ENDPOINT only when the
        # subject's most-specific reader is this reader (a single-subject endpoint).
        most_specific = None
        if mapping_view is not None and callable(getattr(mapping_view, "most_specific_reader", None)):
            most_specific = mapping_view.most_specific_reader((kind_text, subject_id))
        if obs is Observability.DIRECT:
            relation_type = (
                "direct_endpoint"  # Literal allowed by CellMapping.relation_type (DEC-05)
                if str(most_specific) == reader_id
                else RelationType.CONTAINS
            )

        # Group members are GROUP_ONLY and never carry a number (DEC-19).
        is_group_member = group_id is not None and ident in (
            IdentifiabilityStatus.NON_IDENTIFIABLE,
            IdentifiabilityStatus.GROUP_IDENTIFIABLE,
        )
        row_kind = "component" if kind_text == "component" else "device"
        visual = visual_category(
            measurement_status=estimate_status,
            mapping_status=mapping_status,
            observability=obs,
            group_id=group_id,
            identifiability=ident,
        )
        # An unconfirmed mapping never fabricates CONFIRMED/DIRECT (item 30),
        # but a confirmed numeric estimate is still the current watts for its
        # source reader cell (dev.46 A2).  Mapping block stays honest: status
        # unchanged (provisional stays provisional), observability non-direct
        # (INFERRED) and visual non-unknown.  Ancestor propagation stays only
        # for the existing CONFIRMED mapping rule.
        unconfirmed = mapping_status is not MappingStatus.CONFIRMED
        confirmed_numeric = _estimate_is_confirmed_numeric(est) and group_id is None
        source_reader = _estimate_source_reader(est) or most_specific
        if unconfirmed:
            allow_unconfirmed = confirmed_numeric and (
                str(source_reader) == reader_id if source_reader else False
            )
        else:
            allow_unconfirmed = False
        suppress = (
            is_group_member
            or group_id is not None
            or (unconfirmed and not allow_unconfirmed)
        )
        emitted_point = None if suppress else point
        emitted_status = EstimateStatus.UNKNOWN if suppress else estimate_status
        # Dev.44 E3: suppressing the point on an unconfirmed mapping must also
        # suppress the point-only bounds and identifiability claim.  Leaving
        # ``bounds=[21.644, 21.644]`` and ``identifiability=identifiable`` on
        # an UNKNOWN/null cell was a stale contradiction in /matrix.
        emitted_bounds = None if suppress else bounds
        emitted_ident = IdentifiabilityStatus.INSUFFICIENT_EVIDENCE if suppress else ident
        cell_obs = obs
        if unconfirmed and not suppress:
            # MappingCell forbids a point under UNKNOWN/NOT_OBSERVABLE, and an
            # unconfirmed mapping is never DIRECT: publish it as INFERRED.
            if cell_obs in (Observability.UNKNOWN, Observability.NOT_OBSERVABLE):
                cell_obs = Observability.INFERRED
            relation_type = None
        if unconfirmed and not suppress:
            visual = visual_category(
                measurement_status=emitted_status,
                mapping_status=mapping_status,
                observability=cell_obs,
                group_id=group_id,
                identifiability=emitted_ident,
            )

        power = _cell_power(
            measurement_status=emitted_status,
            estimated_power_w=emitted_point,
            bounds=emitted_bounds,
            operating_state=_resolve(est, "level") if est is not None else None,
            uncertainty_w=finite_or_none(_resolve(est, "uncertainty_w")) if est is not None else None,
        )
        cell = MappingCell(
            row_kind=row_kind,  # type: ignore[arg-type]
            row_id=subject_id,
            load_component_id=subject_id if kind_text == "component" else None,
            reader_id=reader_id,
            mapping=CellMapping(
                observability=cell_obs,
                relation_type=relation_type,
                mapping_status=mapping_status,
                mapping_confidence=None,
                valid_from=at,
            ),
            power=power,
            identifiability=emitted_ident,
            group_id=group_id,
            event_association=CellEvents(
                matched_event_count=matched_count,
                confirmed_match_count=matched_count,
                provisional_match_count=0,
                last_matched_at=(
                    _resolve(history_entries[-1], "at") if history_entries else None
                ),
            ),
            confidence=confidence,
            provenance=CellProvenance(
                sources_used=[],
                evidence_refs=evidence_refs,
                topology_version_id=topo_version,
                model_version_id=model_version,
                mapping_version_id=map_version,
            ),
            timestamps=CellTimestamps(
                first_observed_at=at,
                last_observed_at=at,
                updated_at=at,
            ),
            visual=visual,
        )
        # The contract forbids a GROUP_ONLY cell with a point value; the
        # validator check is defensive but cheap.
        if not validate_bounds_bracket(emitted_point, bounds):
            raise ValueError(f"bounds do not bracket estimate for {key} on {reader_id}")
        identity = (row_kind, subject_id, reader_id)
        if identity not in seen:
            seen.add(identity)
            cells.append(cell)

    # 2. A match-history-only cell: a subject with an entry on a reader not in
    #    the operator still gets a cell if history justifies it (match or a
    #    conflicted/retired history).  Observability is INFERRED there.
    for subject_id, match_state in matches.items():
        match_state_text = _value(match_state)
        if match_state_text not in ("provisional", "confirmed", "conflicted", "expired", "rejected"):
            continue
        est = estimates_by_key.get(_subject_key("device", subject_id))
        if est is None:
            continue
        # Find readers for this subject from history; if none, skip (we cannot
        # invent a reader column).
        for entry in _history_entries(history, subject_id, "*"):
            reader_id = str(_resolve(entry, "reader_id") or "")
            if not reader_id:
                continue
            identity = ("device", subject_id, reader_id)
            if identity in seen:
                continue
            seen.add(identity)
            point = _estimate_point(est)
            ident = _estimate_identifiability(est)
            est_status = _estimate_status(est)
            status = (
                MappingStatus.CONFLICTED if match_state_text in ("conflicted", "rejected")
                else MappingStatus.PROVISIONAL if match_state_text == "provisional"
                else MappingStatus.CONFIRMED
            )
            cells.append(
                MappingCell(
                    row_kind="device",
                    row_id=subject_id,
                    reader_id=reader_id,
                    mapping=CellMapping(
                        observability=Observability.INFERRED,
                        relation_type=None,
                        mapping_status=status,
                        valid_from=at,
                    ),
                    power=CellPower(
                        measurement_status=est_status,
                        estimated_power_w=point,
                        bounds=_estimate_bounds(est),
                    ),
                    identifiability=ident,
                    group_id=str(_resolve(est, "group_id")) if _resolve(est, "group_id") else None,
                    event_association=CellEvents(),
                    confidence=_estimate_confidence(est),
                    provenance=CellProvenance(
                        topology_version_id=topo_version,
                        mapping_version_id=map_version,
                        model_version_id=model_version,
                    ),
                    timestamps=CellTimestamps(first_observed_at=at, last_observed_at=at, updated_at=at),
                    visual=visual_category(
                        measurement_status=est_status,
                        mapping_status=status,
                        observability=Observability.INFERRED,
                        group_id=str(_resolve(est, "group_id")) if _resolve(est, "group_id") else None,
                        identifiability=ident,
                    ),
                )
            )

    # 3. Reader-residual and unknown-profile cells (special rows).
    for reader_id, residual in residual_by_reader.items():
        residual_w = finite_or_none(residual)
        if residual is not None and not isinstance(residual, (int, float)):
            residual_w = finite_or_none(_resolve(residual, "residual_w", "point_w"))
        identity = ("reader_residual", str(reader_id), str(reader_id))
        if identity in seen:
            continue
        seen.add(identity)
        cells.append(
            MappingCell(
                row_kind="reader_residual",
                row_id=str(reader_id),
                reader_id=str(reader_id),
                mapping=CellMapping(
                    observability=Observability.EXPECTED,
                    relation_type=None,
                    mapping_status=MappingStatus.CONFIRMED,
                    valid_from=at,
                ),
                power=CellPower(
                    measurement_status=EstimateStatus.ESTIMATED,
                    estimated_power_w=residual_w,
                ),
                identifiability=IdentifiabilityStatus.IDENTIFIABLE,
                group_id=None,
                event_association=CellEvents(),
                confidence=ConfidenceVectorV3(),
                provenance=CellProvenance(
                    topology_version_id=topo_version,
                    mapping_version_id=map_version,
                    model_version_id=model_version,
                ),
                timestamps=CellTimestamps(first_observed_at=at, last_observed_at=at, updated_at=at),
                visual=visual_category(
                    measurement_status=EstimateStatus.ESTIMATED,
                    mapping_status=MappingStatus.CONFIRMED,
                    observability=Observability.EXPECTED,
                ),
            )
        )

    for unknown in unknowns:
        scope = str(_resolve(unknown, "scope_reader_id", "reader_id") or "")
        if not scope:
            continue
        profile_id = str(_resolve(unknown, "profile_id") or scope)
        identity = ("unknown_profile", profile_id, scope)
        if identity in seen:
            continue
        seen.add(identity)
        point = finite_or_none(_resolve(unknown, "point_w", "delta_w"))
        cells.append(
            MappingCell(
                row_kind="unknown_profile",
                row_id=profile_id,
                reader_id=scope,
                mapping=CellMapping(
                    observability=Observability.INFERRED,
                    relation_type=None,
                    mapping_status=MappingStatus.PROVISIONAL,
                    valid_from=at,
                ),
                power=CellPower(
                    measurement_status=EstimateStatus.ESTIMATED if point is not None else EstimateStatus.UNKNOWN,
                    estimated_power_w=point,
                ),
                identifiability=IdentifiabilityStatus.INSUFFICIENT_EVIDENCE,
                group_id=None,
                event_association=CellEvents(),
                confidence=ConfidenceVectorV3(),
                provenance=CellProvenance(
                    topology_version_id=topo_version,
                    mapping_version_id=map_version,
                    model_version_id=model_version,
                ),
                timestamps=CellTimestamps(first_observed_at=at, last_observed_at=at, updated_at=at),
                visual=visual_category(
                    measurement_status=EstimateStatus.ESTIMATED if point is not None else EstimateStatus.UNKNOWN,
                    mapping_status=MappingStatus.PROVISIONAL,
                    observability=Observability.INFERRED,
                ),
            )
        )

    reader_totals = reader_totals_from_cells(cells, result_or_snapshot)
    roots = operator_root_readers(operator) if root_reader_ids is None else tuple(root_reader_ids)
    total = physical_total_from_cells(
        cells, estimates, groups, residual_by_reader, root_reader_ids=roots
    )
    return cells, reader_totals, total


# --------------------------------------------------------------------------- #
# Aggregation (design §8: reader totals never summed; physical total once).
# --------------------------------------------------------------------------- #


def reader_residual_from_components(
    measured_w: float | None,
    known_contrib_w: float | None,
    unknown_w: float | None,
    snapshot_residual_w: float | None,
) -> float | None:
    """The one displayed reader residual rule (dev.48, HB §19.4).

    When the reader has a measured value and at least one local known/unknown
    contribution, its displayed residual is arithmetic:
    ``measured_w - known_contrib_w - unknown_w``, with an absent known or
    unknown term counting as 0 for this derivation only.  A negative result is
    never published as a negative load: return ``None`` (honest absence; the
    known watts stay visible).  With no measured value, or with neither a
    known nor an unknown contribution (a pass-through parent like a main
    panel's L2 column, a stale column, or no cells at all), keep the residual
    point published by the residual engine.  Grid, reader drill and cell drill
    all go through this function.
    """
    if measured_w is not None and (
        known_contrib_w is not None or unknown_w is not None
    ):
        derived = (
            float(measured_w)
            - float(known_contrib_w or 0.0)
            - float(unknown_w or 0.0)
        )
        return derived if derived >= 0.0 else None
    return snapshot_residual_w


def reader_totals_from_cells(
    cells: Sequence[MappingCell],
    result_or_snapshot: Any = None,
    *,
    column_reader_ids: Sequence[str] = (),
) -> dict[str, ReaderColumnSummary]:
    """Per-reader totals.  Each reader is independent; nothing is summed across.

    Every column leaf reader is present in the result even when it has no cell,
    so the matrix columns and the reader drill-downs agree on the reader set
    (item 190: four null ``vec_*`` readers had no total).  The displayed
    residual follows :func:`reader_residual_from_components` (dev.48).
    """
    totals: dict[str, ReaderColumnSummary] = {}
    residual_by_reader = _residual_by_reader(result_or_snapshot) if result_or_snapshot is not None else {}
    readers = {cell.reader_id for cell in cells}
    readers.update(str(r) for r in residual_by_reader)
    readers.update(str(r) for r in column_reader_ids if r)
    for reader_id in sorted(readers):
        measured: float | None = None
        known: float | None = None
        unknown: float | None = None
        residual: float | None = None
        measured_parts: list[float] = []
        known_parts: list[float] = []
        unknown_parts: list[float] = []
        contributions: list[dict[str, Any]] = []
        for cell in cells:
            if cell.reader_id != reader_id:
                continue
            point = cell.power.estimated_power_w
            if cell.row_kind == "reader_residual":
                if point is not None:
                    residual = point
                continue
            if cell.row_kind == "unknown_profile":
                if point is not None:
                    unknown_parts.append(point)
                continue
            if point is None:
                continue
            is_measured = cell.power.measurement_status == EstimateStatus.MEASURED
            if is_measured:
                measured_parts.append(point)
            elif cell.row_kind in ("device", "component"):
                known_parts.append(point)
            if cell.row_kind in ("device", "component"):
                contributions.append(_known_contribution(cell, point))
        if measured_parts:
            measured = sum(measured_parts)
        if known_parts:
            known = sum(known_parts)
        if unknown_parts:
            unknown = sum(unknown_parts)
        raw_residual = residual
        res_raw = residual_by_reader.get(reader_id)
        if raw_residual is None and res_raw is not None:
            raw_residual = finite_or_none(res_raw)
            if raw_residual is None and not isinstance(res_raw, (int, float)):
                raw_residual = finite_or_none(_resolve(res_raw, "residual_w", "point_w"))
        totals[reader_id] = ReaderColumnSummary(
            measured_w=measured,
            known_contrib_w=known,
            residual_w=reader_residual_from_components(
                measured, known, unknown, raw_residual
            ),
            unknown_w=unknown,
            known_contributions=contributions,
            known_contributions_estimated=_contributions_estimated(contributions),
        )
    return totals


def _known_contribution(cell: MappingCell, point: float) -> dict[str, Any]:
    """One additive ``known_contributions`` entry (dev.54 F3).

    Shape pinned by the panel dev.54 F4 consumer and the engine pins:
    ``{row_kind, row_id, estimated_power_w, measurement_status, updated_at}``
    with ``updated_at`` as the cell's own UTC Z-form ISO stamp.
    """
    stamp = getattr(cell.timestamps, "updated_at", None)
    if isinstance(stamp, datetime):
        stamp_text = _stamp_text(stamp)
    elif isinstance(stamp, str):
        stamp_text = stamp
    else:
        stamp_text = None
    return {
        "row_kind": str(cell.row_kind),
        "row_id": str(cell.row_id),
        "estimated_power_w": point,
        "measurement_status": str(cell.power.measurement_status),
        "updated_at": stamp_text,
    }


def _stamp_text(value: datetime) -> str:
    """UTC Z-form ISO stamp; a zero microsecond is omitted (``...T22:03:06Z``)."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    value = value.astimezone(UTC)
    if value.microsecond == 0:
        return value.strftime("%Y-%m-%dT%H:%M:%SZ")
    return value.isoformat().replace("+00:00", "Z")


def _contributions_estimated(
    contributions: Sequence[MappingABC[str, Any]],
) -> bool | None:
    if not contributions:
        return None
    return all(entry.get("measurement_status") == "estimated" for entry in contributions)


def physical_total_from_cells(
    cells: Sequence[MappingCell],
    estimates: Sequence[Any] = (),
    groups: Sequence[Any] = (),
    residual_by_reader: MappingABC[str, Any] | None = None,
    root_reader_ids: Sequence[str] | None = None,
) -> PhysicalTotal:
    """The household physical total, counting each subject exactly once.

    Identified device estimates are summed once each (from the current
    estimates, never from a model total).  Group sums add once per group.  The
    root residual -- the residual of the topology's ``root_reader_ids`` -- is
    added once.  A missing term is ``None``, never ``0.0`` (HB §18).
    """
    measured_parts: list[float] = []
    identified_parts: list[float] = []
    group_parts: list[float] = []
    unknown_parts: list[float] = []

    seen_subjects: set[str] = set()
    for est in estimates:
        subject_id = str(_resolve(est, "subject_id") or "")
        if subject_id in seen_subjects:
            continue
        seen_subjects.add(subject_id)
        point = _estimate_point(est)
        if point is None:
            continue
        status = _estimate_status(est)
        if status is EstimateStatus.MEASURED:
            measured_parts.append(point)
        elif status is EstimateStatus.ESTIMATED:
            identified_parts.append(point)

    for group in groups:
        point = finite_or_none(_resolve(group, "point_w"))
        if point is not None:
            group_parts.append(point)
        else:
            bounds = _estimate_bounds(group)
            if bounds is not None and bounds.lower_w is not None and bounds.upper_w is not None:
                # A justified interval with no point: no fabricated number.
                pass

    for cell in cells:
        if cell.row_kind == "unknown_profile" and cell.power.estimated_power_w is not None:
            unknown_parts.append(cell.power.estimated_power_w)

    # The root residual: the residual of the topology's root reader(s), summed
    # over parallel roots / verified legs.  No root, or a root without a
    # residual, leaves the term None -- never another reader's residual.
    residual_w: float | None = None
    roots = tuple(str(r) for r in (root_reader_ids or ()))
    if residual_by_reader and roots:
        parts: list[float | None] = []
        for root in roots:
            raw = residual_by_reader.get(root)
            value = finite_or_none(raw)
            if value is None and raw is not None and not isinstance(raw, (int, float)):
                value = finite_or_none(_resolve(raw, "residual_w", "point_w"))
            parts.append(value)
        if all(part is not None for part in parts):
            residual_w = sum(part for part in parts if part is not None)

    def total_of(parts: list[float]) -> float | None:
        return sum(parts) if parts else None

    measured = total_of(measured_parts)
    identified = total_of(identified_parts)
    group = total_of(group_parts)
    unknown = total_of(unknown_parts)

    terms = [measured, identified, group, unknown, residual_w]
    total = sum(t for t in terms if t is not None) if any(t is not None for t in terms) else None

    return PhysicalTotal(
        measured_w=measured,
        identified_w=identified,
        group_w=group,
        unknown_w=unknown,
        residual_w=residual_w,
        total_w=total,
    )


def _stale_readers(snapshot: Any) -> set[str]:
    """Reader ids the snapshot lists as stale (``reader`` or ``reader: reason``)."""
    out: set[str] = set()
    for entry in _resolve(snapshot, "stale_sources") or ():
        reader = str(entry).split(":", 1)[0].strip()
        if reader:
            out.add(reader)
    return out


def totals_from_snapshot(
    cells: Sequence[MappingCell],
    snapshot: Any,
    *,
    root_reader_ids: Sequence[str] = (),
    column_reader_ids: Sequence[str] = (),
    withheld_readers: Iterable[str] = (),
) -> tuple[dict[str, ReaderColumnSummary], PhysicalTotal]:
    """Per-reader and physical totals for the *current* matrix view.

    The cell-only aggregation knows the contributions but not what each reader
    measured or what it left unexplained, so a served matrix built from cells
    alone had null measured/residual columns and a null physical total.  This
    folds in the published snapshot (HB §12.1, HB §19.4):

    * ``measured_w`` is the reader's own normalised reading;
    * ``known_contrib_w`` sums the estimated and directly measured device
      cells; ``unknown_w`` stays the unknown-profile cell sum;
    * ``residual_w`` follows :func:`reader_residual_from_components`: when the
      reader has a measured reading and at least one known/unknown
      contribution it is ``measured_w - known_contrib_w - unknown_w``
      (negative results publish ``None``, never a negative load); otherwise
      the residual point from the snapshot (a residual cell wins) is kept;
    * the physical total counts each estimate once, each group sum once and
      the residual of the topology's root reader(s) once (design §8).  With a
      published ``reconciliation`` the physical total is the authoritative
      balance: ``total_w = measured_w + identified_w + group_w + unknown_w +
      residual_w`` over the non-null terms, split so ``measured_w +
      identified_w == reconciliation.identified_w`` (measured is the sum of
      published MEASURED estimates, identified the remaining ESTIMATED part)
      and ``unknown_w`` stays ``None`` when the reconciliation has no
      unknown-load estimate (never a fabricated 0.0, dev.48).

    A stale reader keeps null measured and residual totals -- its reason lives
    in ``stale_sources`` -- never a held or fabricated 0 W (HB §18, AT-17).

    ``withheld_readers`` (dev.63) names readers whose only local device cell
    was withheld as an implausible CT class contradiction: its known watts are
    absent (``known_contrib_w`` stays ``None``, no contribution entry), yet a
    live measured reading still has its arithmetic residual derived as
    ``measured - 0 - unknown`` -- the withheld watts are not identified, so
    they remain unexplained on that circuit.
    """
    stale = _stale_readers(snapshot)
    withheld = {str(r) for r in withheld_readers if r}
    readings: dict[str, float | None] = {}
    for measurement in _resolve(snapshot, "reader_measurements") or ():
        reader = _resolve(measurement, "reader_id")
        if reader is not None:
            readings[str(reader)] = finite_or_none(_resolve(measurement, "active_power_w"))
    residuals: dict[str, float | None] = {}
    for point in _resolve(snapshot, "residual_estimates") or ():
        reader = _resolve(point, "reader_id")
        if reader is not None:
            residuals[str(reader)] = finite_or_none(_resolve(point, "residual_w"))
    for reader in stale:
        readings[reader] = None
        residuals[reader] = None

    base = reader_totals_from_cells(cells, None)
    # The raw residual point per reader: an explicit residual cell wins over
    # the snapshot's point.  Kept separate from the cell-only derived residual
    # in ``base`` so the snapshot path never treats measured device cells as a
    # reader reading for the residual derivation.
    residual_cells: dict[str, float] = {}
    for cell in cells:
        if cell.row_kind == "reader_residual" and cell.power.estimated_power_w is not None:
            residual_cells[cell.reader_id] = float(cell.power.estimated_power_w)
    # Single truth for a measured-only reader (dev.68): the snapshot's own
    # confirmed numeric device points are the published values the matrix cells
    # render (read layer overlay), and the reader's live reading is its column
    # measured value.  A stored cell carrying an older engine's value is never
    # scaled into a partial watt: the contribution renders either the snapshot
    # device point or, when the snapshot carries no matching device estimate,
    # the reader's own reading.  Mixed measured+estimated and estimated-only
    # readers keep their existing arithmetic.
    published_points: dict[tuple[str, str, str], float] = {}
    if snapshot is not None:
        for est in _resolve(snapshot, "device_estimates") or ():
            if not _estimate_is_confirmed_numeric(est):
                continue
            point = finite_or_none(_resolve(est, "point_w", "estimated_power_w", "value_w"))
            source_reader = _estimate_source_reader(est)
            subject = str(_resolve(est, "subject_id") or "")
            kind = str(_resolve(est, "subject_kind") or "device")
            if point is None or source_reader is None or not subject:
                continue
            published_points[(kind, subject, source_reader)] = point
            if kind == "component":
                published_points[("component", subject, source_reader)] = point
    totals: dict[str, ReaderColumnSummary] = {}
    column_readers = {str(r) for r in column_reader_ids if r}
    for reader in sorted(set(base) | set(readings) | set(residuals) | column_readers):
        cell_totals = base.get(reader) or ReaderColumnSummary()
        # The cell-only ``measured_w`` is the sum of directly measured device
        # cells: with the reader's own reading in its place, those are known
        # contributions too (a plug's device is known, not residual).
        known_parts = [
            v for v in (cell_totals.known_contrib_w, cell_totals.measured_w) if v is not None
        ]
        known = sum(known_parts) if known_parts else None
        measured = readings.get(reader)
        known_contributions = cell_totals.known_contributions
        if (
            measured is not None
            and cell_totals.known_contrib_w is None
            and cell_totals.measured_w is not None
            and known_contributions
        ):
            rendered: list[dict[str, Any]] = []
            matched = 0
            for entry in known_contributions:
                key = (
                    str(entry.get("row_kind") or "device"),
                    str(entry.get("row_id") or ""),
                    str(reader),
                )
                point = published_points.get(key)
                if point is not None:
                    matched += 1
                    rendered.append({**entry, "estimated_power_w": float(point)})
                else:
                    rendered.append(dict(entry))
            reading_value = max(float(measured), 0.0)
            if matched == 0:
                # No published device estimate in this snapshot (old-engine
                # mismatch): the reader's own reading is the single truth for
                # its directly measured load.  One contribution renders the
                # reading itself; several split proportionally to the stored
                # cells, never producing a partial-watt column/cell split.
                stored_total = float(cell_totals.measured_w or 0.0)
                if len(rendered) == 1:
                    rendered = [{**rendered[0], "estimated_power_w": reading_value}]
                elif stored_total > 0:
                    scale = reading_value / stored_total
                    rendered = [
                        {
                            **entry,
                            "estimated_power_w": float(entry["estimated_power_w"]) * scale,
                        }
                        for entry in rendered
                    ]
                else:
                    share = reading_value / len(rendered)
                    rendered = [
                        {**entry, "estimated_power_w": share} for entry in rendered
                    ]
            rendered_total = float(
                sum(float(entry.get("estimated_power_w") or 0.0) for entry in rendered)
            )
            if rendered_total > reading_value + 1e-9:
                # A published point newer/above the reader's own reading must
                # still never make known exceed measured: fall back to the
                # reading as the measured load's truth.
                stored_total = float(cell_totals.measured_w or 0.0)
                if len(rendered) == 1:
                    rendered = [{**rendered[0], "estimated_power_w": reading_value}]
                elif stored_total > 0:
                    scale = reading_value / stored_total
                    rendered = [
                        {
                            **entry,
                            "estimated_power_w": float(entry["estimated_power_w"]) * scale,
                        }
                        for entry in rendered
                    ]
                else:
                    share = reading_value / len(rendered)
                    rendered = [
                        {**entry, "estimated_power_w": share} for entry in rendered
                    ]
                rendered_total = reading_value
            known = rendered_total
            known_contributions = rendered
        # The raw residual point: a residual cell wins, else the snapshot
        # residual point; a stale reader has none.
        raw_residual = None if reader in stale else (
            residual_cells.get(reader)
            if residual_cells.get(reader) is not None
            else residuals.get(reader)
        )
        if reader in withheld and known is None and measured is not None:
            # A withheld contradiction cell publishes no known contribution,
            # but the live measured reading keeps its arithmetic residual.
            residual_value = reader_residual_from_components(
                measured, 0.0, cell_totals.unknown_w, raw_residual
            )
        else:
            residual_value = reader_residual_from_components(
                measured, known, cell_totals.unknown_w, raw_residual
            )
        totals[reader] = ReaderColumnSummary(
            measured_w=measured,
            known_contrib_w=known,
            residual_w=residual_value,
            unknown_w=cell_totals.unknown_w,
            known_contributions=known_contributions,
            known_contributions_estimated=cell_totals.known_contributions_estimated,
        )

    total = physical_total_from_cells(
        cells,
        _device_estimates(snapshot),
        list(_resolve(snapshot, "group_estimates") or ()),
        residuals,
        root_reader_ids=root_reader_ids,
    )
    # Item 191: the published reconciliation is the authoritative physical
    # balance.  When the snapshot carries it, the known device/group sets are
    # 0.0 (HB §18), unknown stays None when unconstrained, and the root
    # residual is the reconciled one.  ``reconciliation.identified_w`` covers
    # MEASURED + ESTIMATED devices, so split it into matrix measured/identified
    # without double counting.
    recon = _resolve(snapshot, "reconciliation")
    if recon is not None:
        identified_recon = finite_or_none(_resolve(recon, "identified_w"))
        group = finite_or_none(_resolve(recon, "group_w"))
        unknown = finite_or_none(_resolve(recon, "unknown_w"))
        residual = finite_or_none(_resolve(recon, "residual_w"))
        measured = total.measured_w if total.measured_w is not None else (
            0.0 if identified_recon is not None else None
        )
        if identified_recon is not None:
            identified = max(identified_recon - (measured or 0.0), 0.0)
        else:
            identified = total.identified_w
        terms = [measured, identified, group, unknown, residual]
        total = PhysicalTotal(
            measured_w=measured,
            identified_w=identified,
            group_w=group,
            unknown_w=unknown,
            residual_w=residual,
            total_w=(
                sum(t for t in terms if t is not None)
                if any(t is not None for t in terms)
                else None
            ),
        )
    return totals, total


def materialise_matrix(
    operator: ObservationOperator,
    result_or_snapshot: Any,
    mapping_view: Any,
    match_view: Any,
    history: Any,
    *,
    mapping_version_id: str | None = None,
    generated_at: datetime | None = None,
    columns: Sequence[Any] | None = None,
    rows: Sequence[Any] | None = None,
) -> Any:
    """Convenience: build a full ``MatrixPayload`` (K05) from the inputs.

    ``columns``/``rows`` are already-built trees; callers normally use
    :func:`build_columns` and :func:`build_rows` first.  This helper keeps the
    pure projection and the tree building separate so each can be tested alone.
    """
    from wattmosaic_engine.contracts import MatrixPayload, VersionTriple

    cells, reader_totals, total = materialise_cells(
        operator, result_or_snapshot, mapping_view, match_view, history
    )
    topo, mapping, model = _versions(result_or_snapshot, operator)
    versions = VersionTriple(
        topology_version_id=topo,
        mapping_version_id=mapping,
        model_set_id=model or "mset-unknown",
    )
    return MatrixPayload(
        mapping_version_id=mapping_version_id or mapping,
        versions=versions,
        generated_at=generated_at or _at(result_or_snapshot, operator),
        columns=list(columns or ()),
        rows=list(rows or ()),
        cells=cells,
        reader_totals=reader_totals,
        physical_total=total,
    )

"""Pure orchestration of the v3 inference pipeline (I7, design §7, DEC-22).

This module is the single composition root for the two entry points P6 calls
and L7 replays:

* :func:`infer_group` runs I1 → I2 → I3 → I4 → I5 → I6 over one event group;
* :func:`infer_steady` runs the same objective in absolute mode, constrained by
  the groups and identities established by earlier CONFIRMED event inferences
  (DEC-22).

Both are **pure**: no database, no wall clock (the only time source is the
injected ``clock``), no globals that change between calls.  Every cross-area
value is either a K04 contract or a K08 runtime ``Protocol``; production code
here never imports ``runtime.fakes`` and never imports ``realtime``, ``mapping``
or ``storage`` (architecture §4).

Null policy (HB §18): an absent reading, delta, sigma or residual stays
``None``.  Nothing here coerces a missing measurement into ``0.0``.

No-fabricated-zero rule: a device with no genuine evidence for the event (no
event-bearing candidate source and no model support) is never given a numeric
estimate, **not even ``0.0 W``**.  An untouched mapping-only device publishes no
point (or an honest UNKNOWN with ``None``), never a filler zero; a genuine zero
estimate is only allowed when it is actually measured or estimated from
evidence.
"""

from __future__ import annotations

import math
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from types import MappingProxyType
from typing import Any

import numpy as np
from pydantic import Field

from wattmosaic_engine.contracts import (
    Bounds,
    CandidateSource,
    ConfidenceVectorV3,
    DeltaPrior,
    DeviceEstimate,
    EstimateStatus,
    EventGroup,
    EventGroupStatus,
    HAEvent,
    IdentifiabilityStatus,
    InferenceMethod,
    JointInferenceResult,
    MatchState,
    PowerLevelV3,
    UnknownEstimate,
    VersionTriple,
)
from wattmosaic_engine.ingestion.normalize import is_own_output_entity_id
from wattmosaic_engine.runtime.interfaces import (
    Clock,
    EstablishedStructure,
    HeldReading,
    IdentifiabilityHistory,
    MatchStore,
    ModelSetView,
    ObservationOperator,
    PredictionContext,
    ResidualModelView,
)

from .candidates import (
    _ordered_sub_events,
    _sub_event_subjects,
    generate_candidates,
)
from .estimates import (
    DirectReading,
    EstimateInputs,
    assemble_status_estimates,
    contributing_readers,
)
from .evidence import EvidenceInputs, score_and_record
from .identifiability import (
    GroupIdentifiability,
    IdentifiabilityAnalyzer,
    IdentifiabilityReport,
)
from .joint import solve_joint_detailed
from .matching import classify_match

__all__: list[str] = [
    "CONFLICT_N_SIGMA",
    "IDENTITY_CONSTRAINT_SIGMA_W",
    "SteadyInferenceResult",
    "infer_group",
    "infer_steady",
]


#: DEC-22: a disagreement beyond three standard deviations is a conflict.
CONFLICT_N_SIGMA = 3.0

#: Sigma of the *soft* point constraint an established identity contributes to
#: the absolute solve.  It is a penalty scale, never a measurement, and it is
#: deliberately finite so that a genuinely contradictory current reading can
#: move the solution enough to be detected as a conflict.
IDENTITY_CONSTRAINT_SIGMA_W = 2.0

#: An established group contributes one sum-constraint row with this sigma.
GROUP_CONSTRAINT_SIGMA_W = 5.0

_NONZERO_TOL = 1e-9
_SIGN_POS = "pos"

#: Mapping lifecycles that are not a confirmed mapping edge (item 30).  Only a
#: CONFIRMED mapping may be attributed watts; an unconfirmed one stays an
#: honest UNKNOWN with ``point_w = None``.
_UNCONFIRMED_MAPPING_LIFECYCLES = frozenset(
    {"candidate", "provisional", "conflicted"}
)
#: The reason a subject with an unconfirmed mapping has no angle estimate.
UNCONFIRMED_MAPPING_REASON = "shared_ct_mapping_unconfirmed"
#: The reason a toggled device in a multi-device / multi-light scene has no
#: numeric point: several behavioural loads changed together and their measured
#: readers are not unambiguously distinct, so the step cannot be assigned to one
#: toggled device from its mapping edge alone (dev.39 item 212).
MULTI_LIGHT_SCENE_REASON = "multi_light_scene"

#: Candidate sources that carry evidence this event is about the subject
#: (HB §7.1 sources 1, 2, 3, 5, 6, 8, 9).  Mapping-only and topology-only
#: sources merely say the subject is visible on an affected reader; they never
#: prove the subject caused this delta, so an untouched device with only those
#: sources must not be solved or published (Item 63).
_EVENT_EVIDENCE_SOURCES = frozenset(
    {
        CandidateSource.HA_STATE.value,
        CandidateSource.HA_ATTRIBUTE.value,
        CandidateSource.LEARNED_PROFILE.value,
        CandidateSource.PLUG.value,
        CandidateSource.UNKNOWN_PROFILE.value,
        CandidateSource.DELAYED_RESPONSE.value,
        CandidateSource.DEVICE_GROUP.value,
    }
)


def _has_model_support(
    models: ModelSetView,
    subject_id: str,
    at: Any,
    cache: dict[str, bool],
) -> bool:
    """Whether the relevant model set has a known power prediction for a subject.

    Only ``predict`` is called (never ``transition_prior``: a candidate with no
    genuine HA transition has no transition to look up and must not get a
    fabricated one).  The probe tries the context at ``at`` first and then each
    classifiable steady level, because a real :class:`FixedSpec` needs a known
    level to return a prediction while a prior-backed fake answers any context.
    Results are cached per call so repeated candidates stay deterministic and
    avoid extra registry reads.
    """
    if subject_id in cache:
        return cache[subject_id]
    supported = False
    try:
        prediction = models.predict(subject_id, PredictionContext(at=at))
        supported = _finite(getattr(prediction, "mean_w", None)) is not None
    except Exception:  # noqa: BLE001 - a broken model gives no support
        supported = False
    if not supported:
        for level in _CLASSIFIABLE_LEVELS:
            try:
                prediction = models.predict(
                    subject_id, PredictionContext(at=at, level=level)
                )
            except Exception:  # noqa: BLE001 - a broken model gives no support
                continue
            if _finite(getattr(prediction, "mean_w", None)) is not None:
                supported = True
                break
    cache[subject_id] = supported
    return supported


def _has_event_evidence(candidate: Any) -> bool:
    """True when a candidate source says this event concerns the subject.

    ``HA_STATE`` / ``HA_ATTRIBUTE`` / ``PLUG`` / learned or unknown profile /
    delayed response / device group are event evidence.  ``PRIOR_MAPPING`` and
    ``TOPOLOGY_VISIBLE`` only describe visibility, never responsibility.
    """
    return any(
        _name(source) in _EVENT_EVIDENCE_SOURCES for source in candidate.sources
    )


def _group_has_event_evidence(
    group: EventGroup, candidates: Sequence[Any]
) -> bool:
    """True when the group's evidence concerns some subject or an HA event.

    A group that carries an ``ha_state``/``ha_attribute``/``plug_step``
    sub-event, or a device candidate with genuine event evidence, is about
    that subject (or, if the event is unlinked, about an unidentified one).
    An untouched modeled device must not enter the solve on model support
    alone in that case: the step may belong to the subject the event names
    (dev.28 shared-CT mis-attribution).  A reader-step-only group or a
    group-level CONFIRMED replay bundle has no such event evidence, which is
    where model support legitimately admits a learned device.
    """
    if any(
        _name(sub.kind) in ("ha_state", "ha_attribute", "plug_step")
        for sub in group.sub_events
    ):
        return True
    return any(
        _name(candidate.subject_kind) in ("device", "component")
        and _has_event_evidence(candidate)
        for candidate in candidates
    )


def _unconfirmed_mapping_subjects(operator: ObservationOperator) -> set[str]:
    """Subjects whose operator entries came from an unconfirmed mapping edge.

    T2 records a mapping edge's own lifecycle on its entries; a confirmed
    mapping (or legacy metadata with no mapping lifecycle) carries no such
    value.  Any entry naming an unconfirmed lifecycle marks the subject so
    inference never attributes it watts (HB §18, item 30).
    """
    unconfirmed: set[str] = set()
    subjects = operator.subjects
    for (_row, column), entry in operator.entries.items():
        if column >= len(subjects):
            continue
        lifecycle = getattr(entry, "edge_lifecycle", None)
        if lifecycle is None:
            continue
        value = str(getattr(lifecycle, "value", lifecycle))
        if value in _UNCONFIRMED_MAPPING_LIFECYCLES:
            unconfirmed.add(subjects[column][1])
    return unconfirmed


#: Behavioural HA domains whose state change can be a load switching event.
#: Telemetry and bookkeeping domains (``sensor``, ``update``, ``automation``)
#: are not genuine load behaviour (dev.35).
_CLEAN_BEHAVIOURAL_DOMAINS = frozenset(
    {
        "light",
        "switch",
        "fan",
        "climate",
        "cover",
        "lock",
        "media_player",
        "vacuum",
        "humidifier",
        "water_heater",
        "input_boolean",
        "binary_sensor",
    }
)
_CLEAN_POSITIVE_STATES = frozenset(
    {
        "on",
        "open",
        "opened",
        "opening",
        "up",
        "start",
        "started",
        "starting",
        "enable",
        "enabled",
        "activate",
        "active",
        "playing",
        "cleaning",
    }
)
_CLEAN_NEGATIVE_STATES = frozenset(
    {
        "off",
        "close",
        "closed",
        "closing",
        "down",
        "stop",
        "stopped",
        "stopping",
        "disable",
        "disabled",
        "deactivate",
        "inactive",
        "idle",
    }
)


@dataclass(frozen=True, slots=True)
class _CleanCandidate:
    """The strictly gated single behavioural candidate solved on a measured CT step."""

    subject_kind: str
    subject_id: str
    candidate: Any
    reader_id: str
    delta_w: float
    sigma_w: float
    operator: ObservationOperator


def _ha_state_is_present(value: Any) -> bool:
    if value is None:
        return True
    text = str(value).strip().lower()
    return text not in {"", "none", "unavailable", "unknown"}


def _is_own_ha_entity(entity_id: str) -> bool:
    # Shared with ingestion's is_own_entity so the two lists cannot drift
    # (dev.43: slug-named per-load diagnostics like
    # ``binary_sensor.<slug>_running_running`` leaked as load behaviour).
    return is_own_output_entity_id(entity_id)


def _clean_transition_direction(event: HAEvent) -> int | None:
    """Signed direction of a genuine behavioural HA transition (+1/-1/None)."""
    from_state = getattr(event, "from_state", None)
    to_state = getattr(event, "to_state", None)
    if not _ha_state_is_present(from_state) or not _ha_state_is_present(to_state):
        return None
    if str(from_state).strip().lower() == str(to_state).strip().lower():
        return None
    target = str(to_state).strip().lower()
    if target in _CLEAN_POSITIVE_STATES:
        return 1
    if target in _CLEAN_NEGATIVE_STATES:
        return -1
    return None


def _is_behavioural_ha_change(event: HAEvent | None) -> bool:
    """True for an HA state sub-event that really switches a behavioural load."""
    if event is None:
        return False
    entity_id = str(getattr(event, "entity_id", "") or "").strip().lower()
    if not entity_id or "." not in entity_id or _is_own_ha_entity(entity_id):
        return False
    domain = entity_id.split(".", 1)[0]
    if domain not in _CLEAN_BEHAVIOURAL_DOMAINS:
        return False
    return _clean_transition_direction(event) is not None


def _clean_direct_mapping_entry(
    operator: ObservationOperator, subject_id: str
) -> tuple[int, int, Any] | None:
    """The subject's DIRECT (most specific) entry when its edge is unconfirmed.

    The operator's ancestor entries carry ``edge_ids`` (the topology path); the
    mapped reader's own entry has an empty path.  An unconfirmed mapping edge
    carries its lifecycle on that entry and is UNKNOWN observability (item 30).
    """
    column = _op_column(operator, subject_id)
    if column is None:
        return None
    for (row, col), entry in operator.entries.items():
        if col != column or row >= len(operator.rows):
            continue
        edge_ids = getattr(entry, "edge_ids", ()) or ()
        if edge_ids:
            continue
        lifecycle = getattr(entry, "edge_lifecycle", None)
        value = str(getattr(lifecycle, "value", lifecycle))
        if value not in _UNCONFIRMED_MAPPING_LIFECYCLES:
            continue
        return row, col, entry
    return None


def _clean_restricted_operator(
    operator: ObservationOperator,
    *,
    row: int,
    column: int,
    entry: Any,
) -> ObservationOperator:
    """A one-row one-subject operator preserving the original entry metadata."""
    return ObservationOperator(
        H=np.asarray([[1.0]], dtype=float),
        rows=(operator.rows[row],),
        subjects=(operator.subjects[column],),
        entries=MappingProxyType({(0, 0): entry}),
        unknown_scopes=(),
        soft_alternatives=(),
        topology_version_id=operator.topology_version_id,
        mapping_version_id=operator.mapping_version_id,
        at=operator.at,
    )


def _clean_single_behavioural_candidate(
    group: EventGroup,
    operator: ObservationOperator,
    scored: Sequence[Any],
    unconfirmed_subjects: Collection[str],
    *,
    ha_events: Mapping[str, HAEvent] | None,
    ha_subjects: Mapping[str, Sequence[tuple[str, str]]] | None,
) -> _CleanCandidate | None:
    """The clean single-candidate path, or ``None`` when not strictly clean.

    Clean means exactly one genuine behavioural HA state change in the whole
    group (linked, known transition sign, not an own entity) of a load
    behavioural domain (light, humidifier, switch, ...; never a ``binary_sensor``
    running-state sensor), naming exactly one device subject
    whose DIRECT mapping edge is unconfirmed and which has a measured,
    sign-consistent, non-zero delta on that mapped reader.  Anything ambiguous
    (multi-device scene, concurrent behavioural change, plug step, unlinked
    event, sign clash, zero/zero-width/missing delta) keeps item 30's honest
    UNKNOWN.
    """
    if ha_events is None or ha_subjects is None:
        return None
    # Unsettled evidence must never enter the numeric clean path: a primed-only
    # group or a group whose basis evidence is not finalized stays unresolved /
    # UNKNOWN (dev.51 F5, dev.52, dev.54 F4).
    grouping_reasons = set(group.grouping_reasons)
    if "primed_only_evidence" in grouping_reasons:
        return None
    if "evidence_not_finalized" in grouping_reasons:
        return None
    behavioural: list[tuple[Any, HAEvent]] = []
    for sub, event in _ordered_sub_events(group, ha_events):
        kind = _name(sub.kind)
        if kind == "plug_step":
            # A concurrent plug step is independent behavioural evidence.
            return None
        if kind != "ha_state":
            continue
        if event is None:
            # An HA state sub-event without its immutable event cannot be
            # verified as non-behavioural; stay conservative.
            return None
        if _is_behavioural_ha_change(event):
            behavioural.append((sub, event))
    if len(behavioural) != 1:
        return None
    sub, event = behavioural[0]
    # A ``binary_sensor`` is a device running-state / presence sensor, not a
    # switching load: a lone binary_sensor state change must never enter the
    # clean single-candidate numeric path on an unconfirmed mapping edge
    # (dev.42 item 239; live air-handler shape).  It stays honest UNKNOWN with
    # ``shared_ct_mapping_unconfirmed``.  The check runs only after the single
    # behavioural event is identified, so a concurrent binary_sensor change
    # still blocks a clean light toggle by the behavioural-count rule above.
    if str(getattr(event, "entity_id", "") or "").strip().lower().split(".", 1)[0] == "binary_sensor":
        return None
    if not bool(getattr(event, "linked", False)):
        return None
    direction = _clean_transition_direction(event)
    if direction is None:
        return None
    subjects = _sub_event_subjects(sub, ha_subjects)
    if len(subjects) != 1:
        return None
    subject_kind, subject_id = subjects[0]
    if str(subject_kind) not in ("device", "component"):
        return None
    if subject_id not in unconfirmed_subjects:
        return None
    candidate = next(
        (
            c
            for c in scored
            if c.subject_id == subject_id
            and _name(c.subject_kind) in ("device", "component")
            and any(
                _name(source) == CandidateSource.HA_STATE.value
                for source in c.sources
            )
        ),
        None,
    )
    if candidate is None:
        return None
    direct = _clean_direct_mapping_entry(operator, subject_id)
    if direct is None:
        return None
    row, column, entry = direct
    reader_id = operator.rows[row].reader_id
    rd = next(
        (item for item in group.reader_deltas if item.reader_id == reader_id),
        None,
    )
    if rd is None or rd.delta_w is None:
        return None
    completeness = str(getattr(rd.completeness, "value", rd.completeness))
    if completeness != "complete":
        # A partial/missing window (pre_missing, post_pending, missing) is not a
        # clean finalized measurement; keep the honest UNKNOWN (dev.55).
        return None
    delta = _finite(rd.delta_w)
    sigma = _finite(rd.sigma_w)
    if delta is None or abs(delta) <= _NONZERO_TOL:
        return None
    if sigma is None or sigma <= 0.0:
        return None
    if direction > 0 and delta <= 0.0:
        return None
    if direction < 0 and delta >= 0.0:
        return None
    restricted = _clean_restricted_operator(
        operator, row=row, column=column, entry=entry
    )
    return _CleanCandidate(
        subject_kind=str(subject_kind),
        subject_id=subject_id,
        candidate=candidate,
        reader_id=reader_id,
        delta_w=delta,
        sigma_w=sigma,
        operator=restricted,
    )


def _multi_behavioural_scene(
    group: EventGroup,
    operator: ObservationOperator,
    *,
    ha_events: Mapping[str, HAEvent] | None,
    ha_subjects: Mapping[str, Sequence[tuple[str, str]]] | None,
) -> tuple[set[str], bool]:
    """Subjects toggled in a multi-behavioural HA scene that cannot be split.

    Dev.39 item 212: when a group carries at least two distinct behavioural HA
    state changes (a multi-light / multi-device scene, e.g. seven lights
    toggled together), no single toggled device derives a numeric point from
    its mapping edge alone for a shared-CT step.  The step may belong to any
    toggled device (or several), so each one is honest UNKNOWN.

    The second tuple item is ``True`` when the scene is unambiguously
    separable — every toggled behavioural device resolves to its own distinct
    measured reader and no reader is shared by two toggled devices — so the
    normal per-reader solve may keep each device's separate number.  Anything
    else (shared reader, unmapped toggled device, multiple toggled devices on
    one reader) keeps the scene on the honest UNKNOWN path.
    """
    if not ha_events or ha_subjects is None:
        return set(), False
    toggled: set[str] = set()
    for sub, event in _ordered_sub_events(group, ha_events):
        if _name(sub.kind) != "ha_state":
            continue
        if event is None or not _is_behavioural_ha_change(event):
            continue
        for kind, subject_id in _sub_event_subjects(sub, ha_subjects):
            if str(kind) in ("device", "component"):
                toggled.add(str(subject_id))
    if len(toggled) < 2:
        return set(), False
    direct_readers: dict[str, str] = {}
    reader_counts: dict[str, int] = {}
    separable = True
    for subject_id in toggled:
        reader = _clean_direct_reader(operator, subject_id)
        if reader is None:
            separable = False
            continue
        direct_readers[subject_id] = reader
        reader_counts[reader] = reader_counts.get(reader, 0) + 1
    if len(direct_readers) != len(toggled) or any(
        count > 1 for count in reader_counts.values()
    ):
        separable = False
    return toggled, separable


def _clean_direct_reader(
    operator: ObservationOperator, subject_id: str
) -> str | None:
    """The reader named by a subject's most-specific operator entry, if any.

    A DIRECT entry has an empty topology ``edge_ids`` path (the mapped reader
    itself); its observability may be DIRECT for a confirmed edge or UNKNOWN
    for an unconfirmed one, but either way it names the subject's reader.
    """
    column = _op_column(operator, subject_id)
    if column is None:
        return None
    for (row, col), entry in operator.entries.items():
        if col != column or row >= len(operator.rows):
            continue
        if getattr(entry, "edge_ids", ()):
            continue
        if abs(float(entry.coefficient)) <= _NONZERO_TOL:
            continue
        return operator.rows[row].reader_id
    return None


def _scene_unknown_estimates(
    operator: ObservationOperator,
    subject_ids: Collection[str],
    *,
    report: IdentifiabilityReport,
    existing: Mapping[str, DeviceEstimate],
    versions: VersionTriple,
    at: datetime,
) -> list[DeviceEstimate]:
    """UNKNOWN, null-power estimates for blocked scene subjects.

    Dev.39 items 212/220: a scene subject never keeps a numeric point.  The
    solve and identifiability analysis still run first (item 220) so a
    history-backed co-switching scene can publish its GROUP_IDENTIFIABLE sum and
    unknown-load accounting keeps its scope solution.  Here each blocked
    subject is turned into an honest UNKNOWN that *keeps* its provenance:
    a published group member keeps the analyzer's ``group_id`` and
    ``non_identifiable`` state; every other scene subject gets
    ``multi_light_scene`` and the contributing readers from the operator.
    """
    if not subject_ids:
        return []
    estimates: list[DeviceEstimate] = []
    seen: set[str] = set()
    for kind, subject_id in operator.subjects:
        if kind not in ("device", "component") or subject_id in seen:
            continue
        if subject_id not in subject_ids:
            continue
        seen.add(subject_id)
        member = existing.get(subject_id)
        group = report.group_of(subject_id)
        grouped = (
            group is not None
            and group.identifiability is IdentifiabilityStatus.GROUP_IDENTIFIABLE
            and group.sum_w is not None
            and subject_id in group.member_ids
        )
        if grouped and member is not None:
            # A history-backed group member: I5 already produced the honest
            # non-identifiable UNKNOWN carrying the group_id and provenance.
            estimates.append(member)
            continue
        readers = (
            list(member.source_reader_ids)
            if member is not None and member.source_reader_ids
            else list(contributing_readers(operator, subject_id))
        )
        refs = list(member.evidence_refs) if member is not None else []
        estimates.append(
            DeviceEstimate(
                subject_kind=kind,  # type: ignore[arg-type]
                subject_id=subject_id,
                display_name=member.display_name if member is not None else None,
                point_w=None,
                bounds=Bounds(lower_w=0.0, basis="non_negativity"),
                status=EstimateStatus.UNKNOWN,
                identifiability=IdentifiabilityStatus.INSUFFICIENT_EVIDENCE,
                method=InferenceMethod.NONE,
                confidence=ConfidenceVectorV3(),
                source_reader_ids=readers,
                evidence_refs=refs,
                versions=versions,
                updated_at=at,
                provisional=bool(getattr(member, "provisional", False)),
                unavailable_reason=MULTI_LIGHT_SCENE_REASON,
            )
        )
    return estimates


# --------------------------------------------------------------------------- #
# Small adapters derived from the operator (no new public seam).
# --------------------------------------------------------------------------- #


class _OperatorMapping:
    """A read-only ``MappingView`` reconstructed from an operator's DIRECT entries.

    ``infer_group``'s normative signature has no ``MappingView`` argument: T2
    has already folded topology and mapping into ``operator``.  The DIRECT
    entries are the most-specific reader for a subject, which is exactly what
    I1's candidate generation needs.  No ``wattmosaic_engine.mapping`` import.
    """

    def __init__(self, operator: ObservationOperator) -> None:
        pairs: dict[tuple[str, str], str] = {}
        for (row, column), entry in operator.entries.items():
            if column >= len(operator.subjects) or row >= len(operator.rows):
                continue
            if _name(entry.observability) != "direct" or abs(entry.coefficient) <= _NONZERO_TOL:
                continue
            pairs.setdefault(operator.subjects[column], operator.rows[row].reader_id)
        # Fall back to the strongest non-zero row for a subject with no DIRECT
        # entry (e.g. a subject seen only through an EXPECTED ancestor).
        H = np.asarray(operator.H, dtype=float)
        for column, subject in enumerate(operator.subjects):
            if subject in pairs or column >= H.shape[1]:
                continue
            support = np.flatnonzero(np.abs(H[:, column]) > _NONZERO_TOL)
            if support.size and int(support[0]) < len(operator.rows):
                pairs[subject] = operator.rows[int(support[0])].reader_id
        self._pairs = MappingProxyType(pairs)

    def most_specific_reader(self, subject: tuple[str, str]) -> str | None:
        return self._pairs.get((str(subject[0]), str(subject[1])))

    def subjects_on(self, reader_id: str) -> tuple[tuple[str, str], ...]:
        return tuple(sorted(s for s, reader in self._pairs.items() if reader == reader_id))


class _NoHistory:
    """An empty ``IdentifiabilityHistory`` for the steady-state pass.

    ``infer_steady`` has no history argument in the normative signature; its
    identifiability comes from ``EstablishedStructure`` (CONFIRMED event
    inferences) rather than from a fresh history query.
    """

    def events_touching(self, subject_ids: Any, since: Any) -> list[Any]:
        return []


def _name(value: Any) -> str:
    return str(getattr(value, "value", value))


def _finite(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def _op_column(operator: ObservationOperator, subject_id: str) -> int | None:
    for index, (_kind, sid) in enumerate(operator.subjects):
        if sid == subject_id:
            return index
    return None


def _row_index(operator: ObservationOperator, reader_id: str) -> int | None:
    for index, meta in enumerate(operator.rows):
        if meta.reader_id == reader_id:
            return index
    return None


def _direct_subjects(
    operator: ObservationOperator,
    declared_single_subject: Collection[tuple[str, str]] = (),
) -> dict[str, tuple[str, int]]:
    """MEASURED candidates: ``subject_id -> (reader_id, row)``.

    HB §8.5 / DEC-05: a one-subject DIRECT *row* is not enough.  An endpoint
    must have a **declared, confirmed SINGLE_SUBJECT scope naming that subject**
    (its current EndpointConfigRevision, not rejected) for its reading to be
    MEASURED.  A branch CT that happens to have one mapped subject — with
    unknown loads — is never silently promoted.  ``declared_single_subject`` is
    the set of ``(reader_id, subject_id)`` pairs the runtime resolved from S13
    endpoints; it is injected so this module stays pure (no storage import).
    """
    declared = {
        (str(reader_id), str(subject_id))
        for reader_id, subject_id in declared_single_subject
    }
    result: dict[str, tuple[str, int]] = {}
    H = np.asarray(operator.H, dtype=float)
    for (row, column), entry in operator.entries.items():
        if _name(entry.observability) != "direct":
            continue
        if column >= len(operator.subjects) or row >= len(operator.rows):
            continue
        support = np.flatnonzero(np.abs(H[row]) > _NONZERO_TOL) if H.ndim == 2 else np.zeros(0, int)
        if support.size != 1:
            continue
        reader_id = operator.rows[row].reader_id
        subject_id = operator.subjects[column][1]
        if (reader_id, subject_id) not in declared:
            continue
        result.setdefault(subject_id, (reader_id, row))
    return result


def _unknown_priors(
    residual: ResidualModelView, scopes: Sequence[str], at: Any
) -> dict[str, Any]:
    priors: dict[str, Any] = {}
    for scope in dict.fromkeys(scopes):
        prior = residual.unknown_prior(scope, at)
        if prior is not None:
            priors[scope] = prior
    return priors


def _model_priors_delta(
    models: ModelSetView,
    candidates: Sequence[Any],
    attrs_by_subject: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, DeltaPrior]:
    priors: dict[str, DeltaPrior] = {}
    for candidate in candidates:
        if _name(candidate.subject_kind) not in ("device", "component"):
            continue
        if not candidate.transition:
            # No genuine HA state change: the candidate has no transition to
            # look a prior up with; never fabricate an ``on`` step.
            continue
        attrs = (
            attrs_by_subject.get(candidate.subject_id, {})
            if attrs_by_subject is not None
            else {}
        )
        prior = models.transition_prior(
            candidate.subject_id, candidate.transition, attrs
        )
        if prior is not None:
            priors[candidate.subject_id] = prior
    return priors


#: Steady operating levels a published value can be classified at (HB §11.5);
#: TRANSIENT is a transition shape and UNKNOWN is not a level.
_CLASSIFIABLE_LEVELS = (
    PowerLevelV3.OFF,
    PowerLevelV3.STANDBY,
    PowerLevelV3.IDLE,
    PowerLevelV3.ACTIVE,
)


def _model_levels(
    models: ModelSetView, subject_ids: Sequence[str], at: Any
) -> dict[str, dict[PowerLevelV3, tuple[float, float | None]]]:
    """``{subject: {level: (mean_w, sigma_w)}}`` from each subject's active model.

    Only KNOWN level predictions are kept; a subject without a model (or whose
    model knows no steady level) is absent, so its published level is None.
    """
    out: dict[str, dict[PowerLevelV3, tuple[float, float | None]]] = {}
    for subject_id in subject_ids:
        levels: dict[PowerLevelV3, tuple[float, float | None]] = {}
        for level in _CLASSIFIABLE_LEVELS:
            try:
                prediction = models.predict(subject_id, PredictionContext(at=at, level=level))
            except Exception:  # noqa: BLE001 - a broken model gives no level
                continue
            mean = _finite(getattr(prediction, "mean_w", None))
            if mean is not None:
                levels[level] = (mean, _finite(getattr(prediction, "sigma_w", None)))
        if levels:
            out[subject_id] = levels
    return out


def _model_priors_level(models: ModelSetView, operator: ObservationOperator, at: Any) -> dict[str, DeltaPrior]:
    priors: dict[str, DeltaPrior] = {}
    for _kind, subject_id in operator.subjects:
        prediction = models.predict(subject_id, PredictionContext(at=at))
        mean = _finite(prediction.mean_w)
        sigma = _finite(prediction.sigma_w)
        if mean is None or sigma is None or sigma <= 0.0:
            continue
        priors[subject_id] = DeltaPrior(
            mean_w=mean,
            sigma_w=sigma,
            sign=_SIGN_POS,
            model_version_id=prediction.model_version_id,
        )
    return priors


def _model_version_for_subject(models: ModelSetView, subject_id: str, at: Any) -> str | None:
    """The active model version consulted for ``subject_id`` at ``at``, if any."""
    try:
        prediction = models.predict(subject_id, PredictionContext(at=at))
    except Exception:  # noqa: BLE001 - a broken model gives no attribution
        return None
    version_id = getattr(prediction, "model_version_id", None)
    return str(version_id) if version_id else None


def _align_solution(
    operator: ObservationOperator, subject_ids: Sequence[str], solution: Any
) -> tuple[np.ndarray, np.ndarray | None]:
    """Scatter a partial solution onto ``operator.subjects`` columns.

    I4 indexes ``JointSolution.x`` by operator column, so a subset solve must
    be expanded before it is handed over.  Missing entries stay absent (NaN in
    the numeric array, never a fabricated measurement value).
    """
    n = len(operator.subjects)
    x_full = np.full(n, np.nan, dtype=float)
    for index, sid in enumerate(subject_ids):
        column = _op_column(operator, sid)
        if column is not None and index < np.asarray(solution.x).size:
            x_full[column] = float(solution.x[index])
    cov_full: np.ndarray | None = None
    cov = solution.cov
    if cov is not None:
        cov_full = np.full((n, n), np.nan, dtype=float)
        op_columns = [
            _op_column(operator, sid)
            for sid in subject_ids
        ]
        for i, row in enumerate(op_columns):
            if row is None:
                continue
            for j, col in enumerate(op_columns):
                if col is None:
                    continue
                cov_full[row, col] = float(np.asarray(cov)[i, j])
    return x_full, cov_full


def _partial_solution(solution: Any, x_full: np.ndarray, cov_full: np.ndarray | None) -> Any:
    """A ``JointSolution`` with aligned x/cov (same dataclass, new values)."""
    from dataclasses import replace

    return replace(solution, x=x_full, cov=cov_full)


def _plain_match_key(key: str) -> str:
    """Normalise a composite ``match_key`` to a plain candidate id."""
    return key.rsplit("\x00", 1)[-1]


def _result_matches(
    matches: MatchStore, delta: Mapping[str, MatchState]
) -> dict[str, MatchState]:
    """Merge a match delta into the injected immutable snapshot (pure)."""
    updated = matches.apply(dict(delta))
    states: dict[str, MatchState] = {}
    for key, state in updated.snapshot().items():
        states[_plain_match_key(str(key))] = MatchState(state)
    for candidate_id, state in delta.items():
        states[_plain_match_key(str(candidate_id))] = MatchState(state)
    return dict(sorted(states.items()))


# --------------------------------------------------------------------------- #
# infer_group — event-delta path.
# --------------------------------------------------------------------------- #


def infer_group(
    group: EventGroup,
    operator: ObservationOperator,
    models: ModelSetView,
    residual: ResidualModelView,
    history: IdentifiabilityHistory,
    matches: MatchStore,
    versions: VersionTriple,
    clock: Clock,
    *,
    ha_subjects: Mapping[str, Sequence[tuple[str, str]]] | None = None,
    declared_single_subject: Collection[tuple[str, str]] = (),
    ha_events: Mapping[str, HAEvent] | None = None,
    samples_by_reader: Mapping[str, Sequence[tuple[datetime, float | None]]] | None = None,
    attrs: Mapping[str, Any] | None = None,
    attrs_by_subject: Mapping[str, Mapping[str, Any]] | None = None,
    profiles: Mapping[str, Any] | None = None,
    reader_quality: Mapping[str, float | None] | None = None,
) -> JointInferenceResult:
    """Compose I1→I2→I3→I4→I5→I6 for one event group (pure).

    ``versions`` and ``clock`` are injected: the same inputs (including the
    same clock value) always produce a byte-identical result and ``result_id``.

    ``ha_subjects`` (optional, keyword-only) maps each HA sub-event's event id
    to the subjects its entity is linked to at the event instant (DEC-08).  P6
    resolves it from ``ha_entity_links``; it is a pure value, so the call stays
    deterministic.  Omitted, I1 parses subjects from the references themselves.

    ``declared_single_subject`` (optional, keyword-only) is the collection of
    ``(reader_id, subject_id)`` pairs whose endpoints declare a confirmed
    SINGLE_SUBJECT scope naming that subject (DEC-05).  Without it, no reading
    is treated as a DIRECT one — a one-subject circuit CT is ESTIMATED or a
    group/unknown, never MEASURED (HB §8.5).

    ``ha_events`` maps each HA sub-event's event id to the immutable
    :class:`HAEvent` itself: the state transition and attribute delta live on
    the event, never on the opaque sub-event reference.  ``samples_by_reader``
    is P4's event-window evidence (pre and post samples) per reader, which I2
    scores the temporal response against.  ``attrs_by_subject`` /
    ``profiles`` / ``reader_quality`` are optional per-subject/reader
    declarations; when ``attrs_by_subject`` is omitted it is derived from the
    HA events linked to each subject.  All are pure values, so the call stays
    deterministic and replayable.

    No-fabricated-zero rule: a device with only mapping/topology visibility and
    no event evidence or model support is excluded from the solve and gets no
    numeric estimate, not even ``0.0 W`` (absent/UNKNOWN is ``None``).  A zero
    point is only published when genuinely measured or estimated from evidence.
    """
    at = clock()

    resolved_attrs = _attrs_by_subject(
        group, ha_subjects, ha_events, attrs_by_subject
    )

    # -- I1: candidate generation (mapping reconstructed from the operator) -- #
    candidate_set = generate_candidates(
        group,
        operator,
        models,
        _OperatorMapping(operator),
        ha_subjects=ha_subjects,
        ha_events=ha_events,
    )
    candidates = [
        candidate
        for candidate in candidate_set.candidates
        if not bool(getattr(candidate, "filtered", False))
    ]

    # -- I2: evidence terms A-H + temporal fit as a solve penalty ------------ #
    evidence_inputs = EvidenceInputs(
        group=group,
        operator=operator,
        models=models,
        samples_by_reader=samples_by_reader,
        attrs=attrs,
        profiles=profiles,
        ha_events=ha_events,
        attrs_by_subject=resolved_attrs,
    )
    scored, evidence = score_and_record(list(candidates), evidence_inputs)
    scored = [
        candidate.model_copy(
            update={
                "evidence_terms": {
                    **candidate.evidence_terms,
                    "temporal_fit": float(evidence[candidate.candidate_id].temporal_fit),
                }
            }
        )
        if candidate.candidate_id in evidence
        else candidate
        for candidate in scored
        if not evidence[candidate.candidate_id].rejected
    ]

    # -- I3: one joint delta solve ------------------------------------------- #
    # Missing deltas stay ``None`` (HB §18) and a hard-rejected candidate is
    # excluded from the solve: a confirmed consumer with a clear ON/sign clash
    # must never be attributed a number (I2 step 4).
    rejected_ids = {result.candidate_id for result in evidence.values() if result.rejected}
    scored = [candidate for candidate in scored if candidate.candidate_id not in rejected_ids]
    unconfirmed_subjects = _unconfirmed_mapping_subjects(operator)
    # Dev.39 item 212: a multi-behavioural HA scene (two or more distinct
    # toggled lights/devices) must not attribute a shared-CT step to one
    # toggled device from its mapping edge alone.  Only a fully unambiguous
    # separation (each toggled device on its own distinct measured reader) may
    # keep per-device numbers; everything else stays honest UNKNOWN.
    scene_toggled, scene_separable = _multi_behavioural_scene(
        group,
        operator,
        ha_events=ha_events,
        ha_subjects=ha_subjects,
    )
    scene_blocked = scene_toggled if not scene_separable else set()
    # Mapping-only / topology-visible candidates describe what is *visible* on
    # the affected readers, not what changed.  An untouched device must not be
    # solved or published just because its mapping edge exists: it enters the
    # solve only with event evidence (HA state/attribute, plug, profile,
    # delayed response, device group), model support, or a group-level
    # CONFIRMED evidence bundle.  A CONFIRMED group with no sub-events is the
    # L7 replay/reconciliation shape: it is immutable group-level evidence
    # (the delta is confirmed), not an open runtime group that still needs a
    # sub-event to prove which subject moved.  A runtime group (which always
    # carries its sub-events, even after CONFIRMED) stays gated, and a
    # PROVISIONAL/DETECTED/UNRESOLVED group with no sub-events stays gated
    # too.  Candidates remain in ``result.candidates`` (HB §7.1).
    group_level_evidence = (
        not group.sub_events
        and _name(group.status) == EventGroupStatus.CONFIRMED.value
    )
    group_event_evidence = _group_has_event_evidence(group, scored)
    model_support_cache: dict[str, bool] = {}
    solve_candidates = []
    for candidate in scored:
        is_device = _name(candidate.subject_kind) in ("device", "component")
        if is_device and candidate.subject_id in unconfirmed_subjects:
            # An unconfirmed mapping edge is never solved/attributed watts
            # (item 30): it is emitted UNKNOWN with an honest reason below.
            continue
        # Dev.39 items 212/220: a toggled device in an inseparable
        # multi-behavioural scene still enters the solve and I4 analysis so a
        # history-backed co-switching group can be published and unknown-load
        # scopes keep their solution; its numeric point is stripped afterwards.
        # An untouched device (no event evidence of its own) is admitted by
        # model support only when the group carries no event evidence for
        # anyone (reader-only step / level report).  When the group already
        # has event evidence about another subject, model support alone must
        # not let the untouched device absorb the step (dev.28 shared-CT
        # theater/toilet shape).
        if (
            is_device
            and not group_level_evidence
            and not _has_event_evidence(candidate)
            and (
                group_event_evidence
                or not _has_model_support(
                    models, candidate.subject_id, at, model_support_cache
                )
            )
        ):
            continue
        solve_candidates.append(candidate)
    solved_candidate_ids = {
        candidate.subject_id
        for candidate in solve_candidates
        if _name(candidate.subject_kind) in ("device", "component")
    }
    device_candidates = [
        candidate
        for candidate in scored
        if _name(candidate.subject_kind) in ("device", "component")
    ]
    # An event-driven group with only unknown-scope candidates (e.g. a fridge
    # step with no HA and no mapped device) is still an unknown load: solve
    # its scopes.  A group with no sub-event evidence and no mapped subject
    # has nothing to explain, and candidate-mapped devices without a confirmed
    # mapping must never resolve an unknown split (item 30).
    solve_unknown_only = not device_candidates and bool(group.sub_events)
    delta_y = {rd.reader_id: rd.delta_w for rd in group.reader_deltas}
    sigma = {rd.reader_id: rd.sigma_w for rd in group.reader_deltas}
    # Without at least one observed delta with a usable sigma the solve has no
    # measurement row: its zero vector is not a reading and must never be
    # published as a 0 W estimate (HB §18; absent is None).
    has_measured_rows = any(
        rd.delta_w is not None
        and rd.sigma_w is not None
        and float(rd.sigma_w) > 0.0
        for rd in group.reader_deltas
    )
    has_confirmed_solve = (
        bool(solved_candidate_ids) or solve_unknown_only
    ) and has_measured_rows
    scopes = [scope for scope, _rows in operator.unknown_scopes]
    scopes.extend(
        candidate.subject_id
        for candidate in solve_candidates
        if _name(candidate.subject_kind) == "unknown_scope"
    )
    delta_priors = (
        _model_priors_delta(models, solve_candidates, resolved_attrs)
        if has_confirmed_solve
        else {}
    )
    if has_confirmed_solve:
        solve_report = solve_joint_detailed(
            operator,
            delta_y,
            sigma,
            solve_candidates,
            delta_priors,
            _unknown_priors(residual, scopes, at),
            mode="delta",
        )
        solution = solve_report.solution
        solved_ids = list(solve_report.subject_ids)
        x_full, cov_full = _align_solution(operator, solved_ids, solution)
        aligned = _partial_solution(solution, x_full, cov_full)
    else:
        # Nothing confirmed entered the solve: never ask the solver to fill
        # columns (an empty candidate list would select every operator
        # column) and never publish its arbitrary unknown split.
        solution = _empty_solution(operator, len(scopes), delta_y)
        solve_report = _EmptySolveReport(
            solution=solution,
            subject_ids=(),
            unknown_scopes=tuple(scopes),
            constrained_unknown_scopes=frozenset(),
            lambda_u_by_scope={},
            unknown_share_by_reader={},
        )
        solved_ids = []
        x_full = np.full(len(operator.subjects), np.nan, dtype=float)
        aligned = solution

    # -- I4: identifiability from H + injected history ----------------------- #
    # I1 may contribute operator-visible subjects that are not hypotheses for
    # this particular event (e.g. a fridge that did not step).  Feeding those
    # to I4 as if they were candidates would let unrelated columns dilute the
    # experiment matrix and hide a genuine co-toggle group (DEF-04).  Restrict
    # the analysis to the actual (unfiltered) hypotheses that entered the solve.
    solved_subjects = {
        sid
        for sid in solved_ids
        if any(
            candidate.subject_id == sid
            and _name(candidate.subject_kind) != "unknown_scope"
            for candidate in solve_candidates
        )
    }
    analysis_ids = [
        sid for _kind, sid in operator.subjects if sid in solved_subjects
    ]
    if len(analysis_ids) >= 2:
        report = IdentifiabilityAnalyzer().analyze(operator, aligned, analysis_ids, history)
    elif analysis_ids:
        # A single candidate has no co-toggle structure to analyse: it is
        # identifiable when the solve produced a finite value (and a plug
        # anchor is MEASURED in I5).  Do not feed it to an analyzer that needs
        # at least one candidate with usable rows beyond itself.
        report = _single_subject_report(operator, analysis_ids[0], aligned)
    else:
        report = _empty_report(operator, subject_ids=())

    # -- I5: status table, bounds, provenance -------------------------------- #
    points: dict[str, float | None] = {}
    for sid in report.subject_ids:
        column = _op_column(operator, sid)
        if column is not None and column < x_full.size:
            value = _finite(x_full[column])
            points[sid] = value
    model_points = {
        sid: value
        for sid, value in (
            (sid, _finite(getattr(models.predict(sid, PredictionContext(at=at)), "mean_w", None)))
            for sid in report.subject_ids
        )
        if value is not None
    }
    direct = _group_direct_readings(group, operator, declared_single_subject)
    ages_by_reader = _sample_ages(samples_by_reader, at)
    model_levels = _model_levels(models, report.subject_ids, at)
    # A subject's model is consulted on the event path only when its
    # transition prior entered the solve.  An unconsulted subject (no
    # transition, no model, or an attribute-only update) stays null rather
    # than borrowing an attribution for a prior that never contributed.
    model_versions = {
        sid: getattr(delta_priors.get(sid), "model_version_id", None)
        for sid in report.subject_ids
        if sid in delta_priors
    }
    if report.subject_ids:
        devices, group_estimates = assemble_status_estimates(
            EstimateInputs(
                report=report,
                operator=operator,
                versions=versions,
                at=at,
                points=points,
                models=model_points,
                method=InferenceMethod.JOINT_DELTA,
                direct=direct,
                model_levels=model_levels,
                model_versions=model_versions,
                reader_quality=_subject_reader_quality(
                    report.subject_ids, operator, direct, reader_quality
                ),
                ages_s=_subject_ages(
                    report.subject_ids, operator, direct, ages_by_reader
                ),
                events=[
                    sub.ref for sub in group.sub_events if _name(sub.kind) == "ha_state"
                ],
            )
        )
    else:
        devices, group_estimates = [], []

    # -- clean single-candidate path (HB §18, item 30; dev.36 item 170) ----- #
    # A single genuine behavioural HA change with a clean, sign-consistent
    # measured step on its own candidate-mapped reader is admitted exactly
    # like a confirmed direct mapping for load domains (light, switch,
    # humidifier, ...), never for a ``binary_sensor`` running-state sensor.
    # Every ambiguous shape stays on the item-30 honest UNKNOWN path below.
    clean = _clean_single_behavioural_candidate(
        group,
        operator,
        scored,
        unconfirmed_subjects,
        ha_events=ha_events,
        ha_subjects=ha_subjects,
    )
    if clean is not None and clean.subject_id in scene_blocked:
        clean = None
    clean_devices: list[DeviceEstimate] = []
    clean_solution: Any | None = None
    clean_points: dict[str, float | None] = {}
    if clean is not None:
        clean_solve = solve_joint_detailed(
            clean.operator,
            {clean.reader_id: clean.delta_w},
            {clean.reader_id: clean.sigma_w},
            [clean.candidate],
            {},
            {},
            mode="delta",
        )
        clean_solution = clean_solve.solution
        clean_ids = list(clean_solve.subject_ids)
        clean_x, clean_cov = _align_solution(clean.operator, clean_ids, clean_solution)
        clean_aligned = _partial_solution(clean_solution, clean_x, clean_cov)
        clean_report = _single_subject_report(
            clean.operator, clean.subject_id, clean_aligned
        )
        clean_column = _op_column(clean.operator, clean.subject_id)
        if clean_column is not None and clean_column < clean_x.size:
            clean_points[clean.subject_id] = _finite(clean_x[clean_column])
        clean_direct = _group_direct_readings(
            group, clean.operator, declared_single_subject
        )
        clean_ages = _sample_ages(samples_by_reader, at)
        clean_devices, _clean_groups = assemble_status_estimates(
            EstimateInputs(
                report=clean_report,
                operator=clean.operator,
                versions=versions,
                at=at,
                points=clean_points,
                models={},
                method=InferenceMethod.JOINT_DELTA,
                direct=clean_direct,
                model_levels=_model_levels(models, clean_report.subject_ids, at),
                model_versions={},
                reader_quality=_subject_reader_quality(
                    clean_report.subject_ids,
                    clean.operator,
                    clean_direct,
                    reader_quality,
                ),
                ages_s=_subject_ages(
                    clean_report.subject_ids,
                    clean.operator,
                    clean_direct,
                    clean_ages,
                ),
                events=[
                    sub.ref for sub in group.sub_events if _name(sub.kind) == "ha_state"
                ],
            )
        )
        clean_sid = clean.subject_id
        devices = [e for e in devices if e.subject_id != clean_sid]
        devices.extend(clean_devices)

    # Every subject whose mapping is unconfirmed has a visible mapping but no
    # attributable watts: an honest UNKNOWN estimate with an explicit reason,
    # never a number, no matter what the group delta or solver says (item 30).
    # The clean single-candidate subject already has its solved estimate, and
    # a blocked multi-behavioural scene subject gets the scene reason below.
    clean_subject = clean.subject_id if clean is not None else None
    devices.extend(
        _unconfirmed_mapping_estimates(
            operator,
            unconfirmed_subjects - ({clean_subject} if clean_subject is not None else set()),
            versions=versions,
            at=at,
        )
    )
    scene_only = scene_blocked - unconfirmed_subjects
    existing_by_subject = {e.subject_id: e for e in devices}
    scene_estimates = _scene_unknown_estimates(
        operator,
        scene_only,
        report=report,
        existing=existing_by_subject,
        versions=versions,
        at=at,
    )
    if scene_estimates:
        devices = [e for e in devices if e.subject_id not in scene_only]
        devices.extend(scene_estimates)

    # -- I6: match lifecycle; result.matches is the new snapshot ------------- #
    match_delta: dict[str, MatchState] = {}
    match_points = dict(points)
    match_points.update(clean_points)
    match_identifiable = {
        sid
        for sid, status in report.subjects.items()
        if status is IdentifiabilityStatus.IDENTIFIABLE
    }
    match_identifiable.update(
        e.subject_id
        for e in clean_devices
        if _name(e.identifiability) == IdentifiabilityStatus.IDENTIFIABLE.value
    )
    total = sum(abs(value) for value in match_points.values() if value is not None)
    for candidate in scored:
        sid = candidate.subject_id
        point = match_points.get(sid)
        share = (abs(point) / total) if total > 0.0 and point is not None else None
        identifiable = sid in match_identifiable
        match_delta[candidate.candidate_id] = classify_match(
            share=share, identifiable=identifiable
        )

    if clean is not None and clean_solution is not None:
        residual_by_reader = _residual_map(operator, group, solution, published=False)
        clean_residual = _residual_map(
            clean.operator, group, clean_solution, published=True
        )
        if clean.reader_id in clean_residual:
            residual_by_reader[clean.reader_id] = clean_residual[clean.reader_id]
    else:
        residual_by_reader = _residual_map(
            operator, group, solution, published=has_confirmed_solve
        )

    # Dev.52 item 1: a numeric unknown-scope estimate needs settled group
    # evidence.  An UNRESOLVED group, or a group whose grouping reasons mark
    # its evidence as primed-only / unfinalized, has not resolved the unknown
    # load; publishing the solver's split would turn unsettled evidence into
    # ``unknown_w`` provenance.  The scope list is still emitted (each scope
    # with ``delta_w=None``) so absence stays visible without a fabricated
    # number; a confirmed group keeps its numeric and constrained-zero values.
    unknown_publishable = _name(group.status) == EventGroupStatus.CONFIRMED.value and (
        "primed_only_evidence" not in set(group.grouping_reasons)
    )
    return JointInferenceResult(
        event_group_id=group.group_id,
        event_group_revision=group.revision,
        status=group.status,
        device_estimates=devices,
        group_estimates=group_estimates,
        unknown_estimates=_unknown_estimates(
            operator,
            scored,
            solve_report.unknown_scopes,
            solution.u,
            (
                getattr(solve_report, "constrained_unknown_scopes", ())
                if has_confirmed_solve and unknown_publishable
                else ()
            ),
            measured_scopes={
                rd.reader_id
                for rd in group.reader_deltas
                if _finite(rd.delta_w) is not None
            },
            declared_scopes={rd.reader_id for rd in group.reader_deltas},
            own_deltas={
                rd.reader_id: _finite(rd.delta_w) for rd in group.reader_deltas
            },
        ),
        candidates=scored,
        matches=_result_matches(matches, match_delta),
        residual_w_by_reader=residual_by_reader,
        versions=versions,
        computed_at=at,
    )


class _EmptySolveReport:
    """Minimal solve-report surface when no confirmed subject was solved."""

    def __init__(
        self,
        *,
        solution: Any,
        subject_ids: tuple[str, ...],
        unknown_scopes: tuple[str, ...],
        constrained_unknown_scopes: frozenset[str],
        lambda_u_by_scope: Mapping[str, float],
        unknown_share_by_reader: Mapping[str, float | None],
    ) -> None:
        self.solution = solution
        self.subject_ids = subject_ids
        self.unknown_scopes = unknown_scopes
        self.constrained_unknown_scopes = constrained_unknown_scopes
        self.lambda_u_by_scope = lambda_u_by_scope
        self.unknown_share_by_reader = unknown_share_by_reader
        self.warnings: tuple[str, ...] = ("no_confirmed_candidate",)


def _empty_solution(
    operator: ObservationOperator,
    n_unknown: int,
    delta_y: Mapping[str, float | None],
) -> Any:
    """A no-claim solution: no subject value, no unknown value (HB §18)."""
    from wattmosaic_engine.runtime.interfaces import JointSolution

    return JointSolution(
        x=np.zeros(0, dtype=float),
        cov=None,
        u=np.full(n_unknown, np.nan, dtype=float),
        active_rows=(),
        row_residual_w=np.full(len(operator.rows), np.nan, dtype=float),
        objective=0.0,
        converged=False,
        mode="delta",
    )


def _unconfirmed_mapping_estimates(
    operator: ObservationOperator,
    unconfirmed_subjects: Collection[str],
    *,
    versions: VersionTriple,
    at: datetime,
) -> list[DeviceEstimate]:
    """UNKNOWN, null-power estimates for unconfirmed-mapping subjects."""
    if not unconfirmed_subjects:
        return []
    estimates: list[DeviceEstimate] = []
    seen: set[str] = set()
    for kind, subject_id in operator.subjects:
        if kind not in ("device", "component") or subject_id in seen:
            continue
        if subject_id not in unconfirmed_subjects:
            continue
        seen.add(subject_id)
        estimates.append(
            DeviceEstimate(
                subject_kind=kind,  # type: ignore[arg-type]
                subject_id=subject_id,
                point_w=None,
                bounds=Bounds(lower_w=0.0, basis="non_negativity"),
                status=EstimateStatus.UNKNOWN,
                identifiability=IdentifiabilityStatus.INSUFFICIENT_EVIDENCE,
                method=InferenceMethod.NONE,
                confidence=ConfidenceVectorV3(),
                source_reader_ids=[],
                evidence_refs=[],
                versions=versions,
                updated_at=at,
                unavailable_reason=UNCONFIRMED_MAPPING_REASON,
            )
        )
    return estimates


def _attrs_by_subject(
    group: EventGroup,
    ha_subjects: Mapping[str, Sequence[tuple[str, str]]] | None,
    ha_events: Mapping[str, HAEvent] | None,
    supplied: Mapping[str, Mapping[str, Any]] | None,
) -> dict[str, dict[str, Any]]:
    """Resolve the HA attribute delta of each subject named by this group.

    A caller may supply the mapping explicitly; otherwise each HA sub-event's
    event supplies its ``attributes_delta`` to the subjects its entity is
    linked to (DEC-08).  Events are ordered chronologically and their deltas
    merged, so a later value overwrites an earlier one while untouched keys
    remain, matching runtime ``_ha_observation_context``.  Pure callers that
    omit ``ha_subjects`` resolve no subject at all (an event id is never a
    subject, DEC-08).
    """
    if supplied is not None:
        return {str(k): dict(v) for k, v in supplied.items()}
    resolved: dict[str, dict[str, Any]] = {}
    if not ha_events or ha_subjects is None:
        # Without links there is no subject to attach the event's delta to; an
        # event id is never a subject (DEC-08), same as candidate generation.
        return resolved
    for sub, event in _ordered_sub_events(group, ha_events):
        if event is None:
            continue
        if _name(sub.kind) not in {"ha_state", "ha_attribute"}:
            continue
        attrs = dict(event.attributes_delta or {})
        for _kind, subject_id in _sub_event_subjects(sub, ha_subjects):
            sid = str(subject_id)
            bucket = resolved.setdefault(sid, {})
            if attrs:
                bucket.update(attrs)
    return resolved


def _sample_ages(
    samples_by_reader: Mapping[str, Sequence[tuple[datetime, float | None]]] | None,
    at: datetime,
) -> dict[str, float]:
    """Age in seconds of each reader's newest event-window sample at ``at``."""
    ages: dict[str, float] = {}
    if not samples_by_reader:
        return ages
    for reader, samples in samples_by_reader.items():
        newest: datetime | None = None
        for sample in samples:
            if not sample:
                continue
            stamp = sample[0]
            if newest is None or stamp > newest:
                newest = stamp
        if newest is None:
            continue
        try:
            ages[str(reader)] = max(0.0, (at - newest).total_seconds())
        except TypeError:
            continue
    return ages


def _subject_reader_quality(
    subject_ids: Sequence[str],
    operator: ObservationOperator,
    direct: Mapping[str, DirectReading],
    reader_quality: Mapping[str, float | None] | None,
) -> dict[str, dict[str, float | None]]:
    """Per-subject ``{reader_id: quality}`` for the readers that carry it."""
    if not reader_quality:
        return {}
    out: dict[str, dict[str, float | None]] = {}
    for subject_id in subject_ids:
        direct_reading = direct.get(subject_id)
        readers = (
            (direct_reading.reader_id,)
            if direct_reading is not None
            else contributing_readers(operator, subject_id)
        )
        scores = {
            reader: reader_quality.get(reader)
            for reader in readers
            if reader_quality.get(reader) is not None
        }
        if scores:
            out[subject_id] = scores
    return out


def _subject_ages(
    subject_ids: Sequence[str],
    operator: ObservationOperator,
    direct: Mapping[str, DirectReading],
    ages_by_reader: Mapping[str, float],
) -> dict[str, float]:
    """Per-subject age of its newest contributing reading (seconds)."""
    if not ages_by_reader:
        return {}
    out: dict[str, float] = {}
    for subject_id in subject_ids:
        direct_reading = direct.get(subject_id)
        readers = (
            (direct_reading.reader_id,)
            if direct_reading is not None
            else contributing_readers(operator, subject_id)
        )
        ages = [ages_by_reader[reader] for reader in readers if reader in ages_by_reader]
        if ages:
            out[subject_id] = min(ages)
    return out


def _group_direct_readings(
    group: EventGroup,
    operator: ObservationOperator,
    declared_single_subject: Collection[tuple[str, str]] = (),
) -> dict[str, DirectReading]:
    """Fresh *declared* single-subject endpoint values from a group's deltas.

    A confirmed DIRECT endpoint is its subject's measurement; when the event
    is a level report (e.g. HB §17 step 8's 3 W plug standby) the delta carries
    that level and the device is MEASURED rather than inferred.  A one-subject
    circuit CT has no declared scope and is never a DIRECT reading (DEC-05).
    """
    direct: dict[str, DirectReading] = {}
    for sid, (reader_id, _row) in _direct_subjects(operator, declared_single_subject).items():
        delta = next((rd for rd in group.reader_deltas if rd.reader_id == reader_id), None)
        if delta is None or delta.delta_w is None:
            continue
        direct[sid] = DirectReading(
            subject_id=sid,
            reader_id=reader_id,
            power_w=float(delta.delta_w),
            observed_at=group.opened_at,
        )
    return direct


#: Dev.63: how close (in W) a published unknown delta must be to the scope's
#: own measured reader step to call it an ``own_step`` rather than a
#: ``solver_split``.
_UNKNOWN_OWN_STEP_TOL_W = 1e-6


def _unknown_estimate_basis(
    delta_w: float | None, own_reader_delta_w: float | None
) -> str | None:
    """Dev.63 disclosure basis for one published unknown row.

    ``None`` when there is no numeric published delta or no numeric own reader
    delta (unresolved/placeholder rows and scopes without their own step);
    ``"own_step"`` when the solver's unknown equals the reader's measured step;
    ``"solver_split"`` when it differs (the ΔU ridge split, the part of the
    step not explained by modelled loads).
    """
    if delta_w is None or own_reader_delta_w is None:
        return None
    if abs(delta_w - own_reader_delta_w) <= _UNKNOWN_OWN_STEP_TOL_W:
        return "own_step"
    return "solver_split"


def _unknown_estimates(
    operator: ObservationOperator,
    candidates: Sequence[Any],
    solved_scopes: Sequence[str],
    u: np.ndarray,
    constrained_scopes: frozenset[str] | Collection[str] = (),
    *,
    measured_scopes: Collection[str] | None = None,
    declared_scopes: Collection[str] | None = None,
    own_deltas: Mapping[str, float | None] | None = None,
) -> list[UnknownEstimate]:
    """Publish one :class:`UnknownEstimate` per scope on the operator.

    HB §18: a scope that no solved row constrains carries ``delta_w=None``.  The
    solver emits a numeric ``u`` for every declared column even when the row
    that would constrain it had no sigma and was excluded, so that number is not
    a measurement and must never be published (especially not as 0.0).  Only a
    scope in ``constrained_scopes`` — those whose own row with a non-zero ΔU
    column is active — gets the solver's value.  When ``measured_scopes`` is
    given, a scope must also have its own reader row among the group's measured
    deltas: a scope that only shares ancestor rows with a stepped reader stays
    absent (dev.36 item 162).

    A *synthetic* missing-child scope (no row of its own, never declared in the
    group's ``reader_deltas``) is not published at all: it only mirrors an
    ancestor row that belongs to another scope, and publishing it as ``None``
    would make the whole unknown total uncomputable for an unrelated reader.

    Dev.63: ``own_deltas`` maps each reader scope to its own numeric reader
    delta for this group/revision (or ``None``).  It is disclosed on the row as
    ``own_reader_delta_w`` (never fabricated) and ``basis`` records whether the
    published ``delta_w`` is the reader's own step or the solver's split of it.
    ``delta_w`` itself is never changed by this disclosure.
    """
    scopes: list[str] = list(dict.fromkeys(solved_scopes))
    for candidate in candidates:
        if _name(candidate.subject_kind) == "unknown_scope":
            scopes.append(candidate.subject_id)
    for scope, _rows in operator.unknown_scopes:
        scopes.append(scope)
    constrained = set(constrained_scopes)
    if measured_scopes is not None:
        constrained &= set(measured_scopes)
    row_readers = {str(meta.reader_id) for meta in operator.rows}
    declared = None if declared_scopes is None else set(declared_scopes)
    solved_index = {scope: i for i, scope in enumerate(solved_scopes)}
    result: list[UnknownEstimate] = []
    for scope in dict.fromkeys(scopes):
        if (
            declared is not None
            and scope not in row_readers
            and scope not in declared
        ):
            # A synthetic missing-child scope: not part of this group's rows.
            continue
        own = _finite(own_deltas.get(scope)) if own_deltas is not None else None
        if scope not in constrained:
            # No solved row constrains this scope: absent, never a measured 0.
            result.append(
                UnknownEstimate(
                    scope_reader_id=scope,
                    delta_w=None,
                    own_reader_delta_w=own,
                    basis=None,
                )
            )
            continue
        index = solved_index.get(scope, -1)
        delta = _finite(u[index]) if 0 <= index < np.asarray(u).size else None
        result.append(
            UnknownEstimate(
                scope_reader_id=scope,
                delta_w=delta,
                own_reader_delta_w=own,
                basis=_unknown_estimate_basis(delta, own),
            )
        )
    return result


def _residual_map(
    operator: ObservationOperator,
    group: EventGroup,
    solution: Any,
    *,
    published: bool = True,
) -> dict[str, float | None]:
    residuals: dict[str, float | None] = {}
    for index, meta in enumerate(operator.rows):
        if not published:
            residuals[meta.reader_id] = None
            continue
        values = getattr(solution, "row_residual_w", ())
        residuals[meta.reader_id] = (
            _finite(values[index]) if index < len(values) else None
        )
    for rd in group.reader_deltas:
        residuals.setdefault(rd.reader_id, None)
    return dict(sorted(residuals.items()))


def _single_subject_report(
    operator: ObservationOperator, subject_id: str, solution: Any
) -> IdentifiabilityReport:
    """I4 report for a single candidate (no co-toggle structure to analyse).

    A finite joint-solve value for the only candidate is a point estimate; a
    missing value stays unknown.  This avoids manufacturing a co-toggle group
    from a one-column experiment matrix.
    """
    column = _op_column(operator, subject_id)
    x = np.asarray(solution.x, dtype=float)
    # A finite solver value is only evidence when at least one *active*
    # measurement row actually constrains this subject's column.  The solver
    # fills an unconstrained column to its lower-bound (``0.0`` for a positive
    # prior); publishing that filler would manufacture a measured zero from a
    # missing reader delta (HB §18).
    matrix = np.asarray(operator.H, dtype=float)
    active_rows = tuple(
        dict.fromkeys(
            int(row)
            for row in solution.active_rows
            if 0 <= int(row) < matrix.shape[0]
        )
    )
    contributing = (
        column is not None
        and column < matrix.shape[1]
        and any(abs(float(matrix[row, column])) > _NONZERO_TOL for row in active_rows)
    )
    point = (
        _finite(x[column])
        if column is not None and column < x.size and contributing
        else None
    )
    status = (
        IdentifiabilityStatus.IDENTIFIABLE
        if point is not None
        else IdentifiabilityStatus.INSUFFICIENT_EVIDENCE
    )
    return IdentifiabilityReport(
        subject_ids=(subject_id,),
        subjects={subject_id: status},
        groups=(),
        rank=1 if point is not None else 0,
        n_experiments=len(solution.active_rows),
        n_history_events=0,
        condition_number=None,
        singular_values=(),
        null_space_share={subject_id: 0.0 if point is not None else 1.0},
        column_correlation={},
        usable_rows=tuple(solution.active_rows),
        experiment_matrix=np.asarray(operator.H, dtype=float),
    )


def _empty_report(
    operator: ObservationOperator,
    *,
    subject_ids: Sequence[str] | None = None,
) -> IdentifiabilityReport:
    return IdentifiabilityReport(
        subject_ids=(
            tuple(subject_ids)
            if subject_ids is not None
            else tuple(sid for _kind, sid in operator.subjects)
        ),
        subjects={},
        groups=(),
        rank=0,
        n_experiments=0,
        n_history_events=0,
        condition_number=None,
        singular_values=(),
        null_space_share={},
        column_correlation={},
        usable_rows=tuple(range(len(operator.rows))),
        experiment_matrix=np.asarray(operator.H, dtype=float),
    )


# --------------------------------------------------------------------------- #
# infer_steady — absolute pass constrained by established structure (DEC-22).
# --------------------------------------------------------------------------- #


class SteadyInferenceResult(JointInferenceResult):
    """A steady result carrying DEC-22's conflict surface.

    The normative :class:`JointInferenceResult` has no ``unresolved_events``
    field (that lives on ``InferenceSnapshot``), so this subtype adds it — plus
    the ids marked CONFLICTED — while remaining a ``JointInferenceResult`` for
    every downstream consumer (M2/L4/D4/P6).  Its extra fields participate in
    construction and ``result_id`` derivation, so replay stays deterministic.
    """

    unresolved_events: list[str] = Field(default_factory=list)
    conflicted_subject_ids: list[str] = Field(default_factory=list)


def infer_steady(
    readings: Mapping[str, HeldReading],
    operator: ObservationOperator,
    models: ModelSetView,
    residual: ResidualModelView,
    established: EstablishedStructure,
    versions: VersionTriple,
    clock: Clock,
    *,
    declared_single_subject: Collection[tuple[str, str]] = (),
) -> SteadyInferenceResult:
    """Steady-state absolute solve constrained by established structure.

    Identities contribute soft point constraints and groups contribute one sum
    constraint each; no new attribution is invented.  A current reading that
    disagrees with an established identity by more than
    :data:`CONFLICT_N_SIGMA` standard deviations is flagged CONFLICTED and its
    id is added to ``unresolved_events`` (DEC-22).

    ``declared_single_subject`` (optional, keyword-only) is the collection of
    ``(reader_id, subject_id)`` pairs whose endpoints declare a confirmed
    SINGLE_SUBJECT scope naming that subject (DEC-05).  Without it a
    one-subject circuit CT is never MEASURED (HB §8.5).
    """
    at = clock()
    levels: dict[str, float | None] = {}
    sigmas: dict[str, float | None] = {}
    for meta in operator.rows:
        held = readings.get(meta.reader_id)
        value = held.value if held is not None else None
        usable = held is not None and held.state == "held" and value is not None
        levels[meta.reader_id] = _finite(value) if usable else None
        # Prefer the reader's declared noise sigma.  When absent, a reading of
        # N watts is *not* its own sigma: deriving a positive sigma from the
        # level would fabricate a measurement precision (HB §18).  The solver
        # excludes rows without a usable sigma rather than treating them as
        # certain; the 3σ conflict check below likewise has no sigma to use.
        sigmas[meta.reader_id] = meta.sigma_w if meta.sigma_w is not None else None

    # Established identities/groups -> soft constraint rows on the same columns.
    op_constrained, observed, sigma_map, constraint_rows = _with_established_constraints(
        operator, established, levels, sigmas
    )
    scopes = [scope for scope, _rows in operator.unknown_scopes]
    solve_report = solve_joint_detailed(
        op_constrained,
        observed,
        sigma_map,
        None,
        _model_priors_level(models, operator, at),
        _unknown_priors(residual, scopes, at),
        mode="absolute",
    )
    solution = solve_report.solution
    solved_ids = list(solve_report.subject_ids)
    x_full, cov_full = _align_solution(op_constrained, solved_ids, solution)
    aligned = _partial_solution(solution, x_full, cov_full)

    report = _steady_report(operator, aligned, established, declared_single_subject)
    points: dict[str, float | None] = {
        sid: _finite(x_full[_op_column(operator, sid)])
        for sid in report.subject_ids
        if _op_column(operator, sid) is not None
    }
    # An established identity pins its subject's published point; it is the
    # CONFIRMED group/identity fact, not the arbitrary steady-state split.  A
    # group member's published point stays None (DEC-19).
    for pair, level in established.identities().items():
        sid = str(pair[1])
        if sid in points:
            points[sid] = _finite(level)

    conflicted = _conflicts(
        operator, readings, levels, sigmas, established, declared_single_subject
    )
    direct = _steady_direct_readings(operator, readings, declared_single_subject)
    # ``EstimateInputs`` keys both maps by *subject*, not reader.  Keying them
    # by reader id left every steady estimate's measurement_quality and
    # freshness absent, even though the reading was present.  A reader with a
    # finite held level has a usable quality score (the same "usable row"
    # condition the absolute solver applies; a declared-noise floor is not
    # invented here).
    steady_quality: dict[str, float | None] = {
        meta.reader_id: (None if levels.get(meta.reader_id) is None else 1.0)
        for meta in operator.rows
    }
    steady_ages: dict[str, float] = {
        meta.reader_id: max(
            0.0,
            (at - readings[meta.reader_id].last_confirmed_at).total_seconds(),
        )
        for meta in operator.rows
        if meta.reader_id in readings
    }

    steady_levels = _model_levels(models, report.subject_ids, at)
    steady_versions = {
        sid: version_id
        for sid in report.subject_ids
        if sid in steady_levels
        and (version_id := _model_version_for_subject(models, sid, at)) is not None
    }
    devices, groups = assemble_status_estimates(
        EstimateInputs(
            report=report,
            operator=operator,
            versions=versions,
            at=at,
            points=points,
            models={},
            method=InferenceMethod.JOINT_ABSOLUTE,
            direct=direct,
            model_levels=steady_levels,
            model_versions=steady_versions,
            reader_quality=_subject_reader_quality(
                report.subject_ids, operator, direct, steady_quality
            ),
            ages_s=_subject_ages(
                report.subject_ids, operator, direct, steady_ages
            ),
        )
    )

    matches: dict[str, MatchState] = {
        sid: MatchState.CONFLICTED for sid in conflicted
    }
    # ``unresolved_events`` is event-group ids on InferenceSnapshot; the steady
    # pass has no event group, so it reports the conflicting subject ids there
    # (its DEC-22 consumer surface), also mirrored as CONFLICTED in ``matches``.
    # The subtype remains a JointInferenceResult for every downstream consumer.
    return SteadyInferenceResult(
        event_group_id=None,
        event_group_revision=None,
        status=(
            EventGroupStatus.UNRESOLVED if conflicted else EventGroupStatus.CONFIRMED
        ),
        device_estimates=devices,
        group_estimates=groups,
        unknown_estimates=_unknown_estimates(
            operator,
            (),
            solve_report.unknown_scopes,
            solution.u,
            getattr(solve_report, "constrained_unknown_scopes", ()),
        ),
        candidates=[],
        matches=dict(sorted(matches.items())),
        residual_w_by_reader=_steady_residual_map(operator, solution, constraint_rows),
        versions=versions,
        computed_at=at,
        unresolved_events=list(conflicted),
        conflicted_subject_ids=list(conflicted),
    )


def _with_established_constraints(
    operator: ObservationOperator,
    established: EstablishedStructure,
    levels: Mapping[str, float | None],
    sigmas: Mapping[str, float | None],
) -> tuple[ObservationOperator, dict[str, float | None], dict[str, float | None], frozenset[int]]:
    """Append soft point/sum rows to the operator, leaving columns unchanged."""
    from wattmosaic_engine.runtime.interfaces import RowMeta

    n_cols = len(operator.subjects)
    extra_H: list[np.ndarray] = []
    extra_values: dict[str, float] = {}
    extra_sigmas: dict[str, float] = {}
    identities = {
        (str(pair[0]), str(pair[1])): value
        for pair, value in established.identities().items()
    }
    for (kind, sid), level in sorted(identities.items(), key=lambda item: item[0][1]):
        column = _op_column(operator, sid) if kind in ("device", "component") else None
        if column is None or level is None:
            continue
        row = np.zeros(n_cols, dtype=float)
        row[column] = 1.0
        reader_id = f"identity::{sid}"
        extra_H.append(row)
        extra_values[reader_id] = float(level)
        extra_sigmas[reader_id] = IDENTITY_CONSTRAINT_SIGMA_W

    memberships = established.groups()
    group_sums = established.group_sums() if hasattr(established, "group_sums") else {}
    for group_id in sorted(memberships):
        member_columns = [
            _op_column(operator, sid) for sid in memberships[group_id]
        ]
        member_columns = [column for column in member_columns if column is not None]
        if len(member_columns) < 2:
            continue
        known = [
            _finite(identities.get(("device", sid)))
            for sid in memberships[group_id]
        ]
        # A group's sum is established only when all its members have identities
        # or the structure supplies the group sum explicitly.  A partial sum
        # would pin an unidentifiable member to a fabricated point (DEC-19).
        group_sum = _finite(group_sums.get(group_id)) if group_id in group_sums else None
        if group_sum is None:
            if any(value is None for value in known):
                continue
            group_sum = float(sum(value for value in known if value is not None))
        row = np.zeros(n_cols, dtype=float)
        for column in member_columns:
            row[column] = 1.0
        reader_id = f"group::{group_id}"
        extra_H.append(row)
        extra_values[reader_id] = float(group_sum)
        extra_sigmas[reader_id] = GROUP_CONSTRAINT_SIGMA_W

    if not extra_H:
        return operator, dict(levels), dict(sigmas), frozenset()

    H = np.vstack([np.asarray(operator.H, dtype=float), *extra_H])
    rows = list(operator.rows) + [
        RowMeta(
            reader_id=reader_id,
            kind="residualised_parent",
            sigma_w=extra_sigmas[reader_id],
            sigma_inflation=1.0,
            excluded_reason=None,
        )
        for reader_id in extra_values
    ]
    entries = dict(operator.entries)
    expanded = ObservationOperator(
        H=H,
        rows=tuple(rows),
        subjects=operator.subjects,
        entries=MappingProxyType(entries),
        unknown_scopes=operator.unknown_scopes,
        soft_alternatives=operator.soft_alternatives,
        topology_version_id=operator.topology_version_id,
        mapping_version_id=operator.mapping_version_id,
        at=operator.at,
    )
    observed = dict(levels)
    observed.update(extra_values)
    sigma_map = dict(sigmas)
    sigma_map.update(extra_sigmas)
    constraint_rows = frozenset(range(len(operator.rows), len(rows)))
    return expanded, observed, sigma_map, constraint_rows


def _steady_report(
    operator: ObservationOperator,
    solution: Any,
    established: EstablishedStructure,
    declared_single_subject: Collection[tuple[str, str]] = (),
) -> IdentifiabilityReport:
    """Report whose evidence is the established (CONFIRMED) structure."""
    identities = {
        str(pair[1]): _finite(value)
        for pair, value in established.identities().items()
    }
    membership: dict[str, str] = {}
    groups: list[GroupIdentifiability] = []
    subjects: dict[str, IdentifiabilityStatus] = {}
    shares: dict[str, float] = {}
    direct_subjects = set(_direct_subjects(operator, declared_single_subject))
    for _column, (_kind, sid) in enumerate(operator.subjects):
        members = tuple(
            sorted(
                sid2
                for group_id, ids in established.groups().items()
                if sid in (str(i) for i in ids)
                for sid2 in (str(i) for i in ids)
            )
        )
        shares[sid] = (
            0.0
            if sid in identities or sid in membership or sid in direct_subjects
            else 1.0
        )
        if sid in identities:
            subjects[sid] = IdentifiabilityStatus.IDENTIFIABLE
        elif members:
            membership[sid] = _group_id_for(established.groups(), sid)
            subjects[sid] = IdentifiabilityStatus.NON_IDENTIFIABLE
        elif sid in direct_subjects:
            # Only a *declared* single-subject endpoint is an IDENTIFIABLE
            # direct reading (DEC-05); a lone circuit CT is not.
            subjects[sid] = IdentifiabilityStatus.IDENTIFIABLE
        else:
            subjects[sid] = IdentifiabilityStatus.PARTIALLY_IDENTIFIABLE

    for group_id, ids in sorted(established.groups().items()):
        members = tuple(sorted(str(member) for member in ids))
        member_columns = [column for column in (_op_column(operator, m) for m in members) if column is not None]
        if len(member_columns) < 2:
            continue
        # The established sum is the group's *identity*, not the sum of the
        # current solve's arbitrary split: a non-identifiable member's solve
        # value is meaningless, so reusing it would fabricate a group point.
        group_sum = established.group_sums().get(group_id) if hasattr(established, "group_sums") else None
        known_members = [_finite(identities.get(member)) for member in members]
        if group_sum is None and not all(value is not None for value in known_members):
            # A partial sum (e.g. one known member of a two-member group) is not
            # the group's established sum.  Publishing it would pin the other
            # member to a fabricated point (DEC-19).
            continue
        sum_w = _finite(group_sum) if group_sum is not None else None
        if sum_w is None:
            sum_w = float(sum(value for value in known_members if value is not None))
        groups.append(
            GroupIdentifiability(
                group_id=group_id,
                member_ids=members,
                identifiability=IdentifiabilityStatus.GROUP_IDENTIFIABLE,
                sum_w=sum_w,
                sigma_w=None,
                source_reader_ids=tuple(
                    meta.reader_id
                    for index, meta in enumerate(operator.rows)
                    if any(
                        index < np.asarray(operator.H).shape[0]
                        and abs(float(np.asarray(operator.H)[index, column])) > _NONZERO_TOL
                        for column in member_columns
                    )
                ),
                evidence_refs=(),
                covers_all_candidates=False,
            )
        )

    return IdentifiabilityReport(
        subject_ids=tuple(sid for _kind, sid in operator.subjects),
        subjects=subjects,
        groups=tuple(groups),
        rank=int(np.linalg.matrix_rank(np.asarray(operator.H, dtype=float))),
        n_experiments=int(np.asarray(operator.H).shape[0]),
        n_history_events=0,
        condition_number=None,
        singular_values=(),
        null_space_share=shares,
        column_correlation={},
        usable_rows=tuple(range(len(operator.rows))),
        experiment_matrix=np.asarray(operator.H, dtype=float),
    )


def _group_id_for(groups: Mapping[str, Any], sid: str) -> str:
    for group_id, members in groups.items():
        if sid in (str(member) for member in members):
            return str(group_id)
    return ""


def _conflicts(
    operator: ObservationOperator,
    readings: Mapping[str, HeldReading],
    levels: Mapping[str, float | None],
    sigmas: Mapping[str, float | None],
    established: EstablishedStructure,
    declared_single_subject: Collection[tuple[str, str]] = (),
) -> list[str]:
    """Subjects whose current reading disagrees with an identity by > 3σ."""
    direct = _direct_subjects(operator, declared_single_subject)
    conflicts: list[str] = []
    for pair, level in established.identities().items():
        sid = str(pair[1])
        expected = _finite(level)
        endpoint = direct.get(sid)
        if endpoint is None or expected is None:
            continue
        reader_id, row = endpoint
        observed = levels.get(reader_id)
        sigma = sigmas.get(reader_id)
        if sigma is None and row < len(operator.rows):
            sigma = operator.rows[row].sigma_w
        sigma = _finite(sigma)
        if observed is None or sigma is None or sigma <= 0.0:
            continue
        if abs(observed - expected) > CONFLICT_N_SIGMA * sigma:
            conflicts.append(sid)
    return sorted(set(conflicts))


def _steady_direct_readings(
    operator: ObservationOperator,
    readings: Mapping[str, HeldReading],
    declared_single_subject: Collection[tuple[str, str]] = (),
) -> dict[str, DirectReading]:
    direct: dict[str, DirectReading] = {}
    for sid, (reader_id, _row) in _direct_subjects(operator, declared_single_subject).items():
        held = readings.get(reader_id)
        if held is None or held.value is None or held.state != "held":
            continue
        direct[sid] = DirectReading(
            subject_id=sid,
            reader_id=reader_id,
            power_w=float(held.value),
            observed_at=held.last_confirmed_at,
        )
    return direct


def _steady_residual_map(
    operator: ObservationOperator, solution: Any, constraint_rows: frozenset[int]
) -> dict[str, float | None]:
    residuals: dict[str, float | None] = {}
    for index, meta in enumerate(operator.rows):
        if index in constraint_rows:
            continue
        residuals[meta.reader_id] = _finite(solution.row_residual_w[index])
    return dict(sorted(residuals.items()))

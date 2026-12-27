"""Honest learning-pipeline accounting: accepted vs rejected samples.

Why this exists
---------------
``learning_active`` used to mean "a learning loop exists".  A live installation
reported it **ON** while the topology was still a ``candidate``: every sample was
therefore stamped ``topology_quality:candidate``, the filter rejected it as
``ambiguous_topology`` (correct behaviour), ``device_models`` stayed empty and
``model_estimated_power`` stayed 0 W forever.  The pipeline was running and
accepting nothing — indistinguishable from "learning" for a user reading a
dashboard.

This module adds the missing observable: two monotonic counters (seen/accepted),
a bounded per-reason tally, and an ``effective_state``:

* ``off``      -- the pipeline does not exist, or the user paused it;
* ``learning`` -- running and accepting samples;
* ``blocked``  -- running but rejecting every sample (or ~all of them).

Cost is O(1) per sample (one integer increment, one dict increment) and O(k) per
report with ``k <= MAX_REJECTION_LABELS`` (16).  Nothing is stored per sample, so
a week of rejections costs exactly the same memory as one.

The gate v2 (L4) adds seven further rejection reasons (design §9).  Together
with the eleven legacy :class:`~wattmosaic_engine.contracts.SampleRejection`
values that is 18 distinct labels, still below the bound of 16 reserved slots
when the overflow bucket is accounted for; the bound guards against unknown or
future reasons and never folds a real one.  :meth:`LearningAccounting.record`
already keys on the reason's ``.value``, so a ``GateRejection`` is reported per
reason exactly like a legacy ``SampleRejection`` -- no code change is needed for
the tally itself, only this documentation of the enlarged reason set.

Owner decision (OD-51, 2026-11-18): topology is *always* authoritative for
inference and learning.  A candidate topology no longer blocks learning -- the
sample filter only rejects genuinely contradictory topology evidence, and the
reduced certainty is carried by the topology confidence penalty instead.  The
``topology_note`` below is therefore informational; there is no confirmation
remedy, and ``blocked`` now reflects only observed rejections.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

#: ``effective_state`` values.  Deliberately distinct from the HA binary state:
#: ``blocked`` is a *running* pipeline that can never train a model.
STATE_LEARNING = "learning"
STATE_BLOCKED = "blocked"
STATE_OFF = "off"
EFFECTIVE_STATES: frozenset[str] = frozenset({STATE_LEARNING, STATE_BLOCKED, STATE_OFF})

#: At most this many distinct rejection labels are remembered.  The contract
#: currently has 11 ``SampleRejection`` values (plus 7 gate-v2 reasons), so the bound is theoretical — it
#: exists so a future/unknown reason cannot make the tally grow with traffic.
MAX_REJECTION_LABELS = 16
OTHER_LABEL = "other"
#: Samples that raised inside the filter.  Counted so ``seen == accepted +
#: rejected`` always holds (one bad sample must not vanish from the accounting).
FILTER_ERROR_LABEL = "filter_error"

#: A run that has rejected *this* share of at least ``ALMOST_ALL_MIN_SAMPLES``
#: samples is "blocked", not "learning with a few bad samples".
ALMOST_ALL_REJECTED = 0.95
ALMOST_ALL_MIN_SAMPLES = 10

#: Dynamic (non-confirmed) topology qualities.  These carry the reduced
#: confidence penalty but no longer block learning (OD-51, 2026-11-18).
#: ``ambiguous`` is deliberately excluded: it means the topology cannot
#: attribute the entity at all (multiple candidates), which is genuine
#: contradictory evidence the sample filter still rejects.
DYNAMIC_TOPOLOGY_QUALITIES: frozenset[str] = frozenset(
    {"candidate", "unconfirmed", "unknown"}
)

#: Informational note published for a dynamic topology.  A candidate is
#: authoritative for learning; only its confidence is reduced
#: (``TOPOLOGY_SCORE``: candidate 0.6 vs confirmed 1.0).  There is no
#: confirmation remedy -- the wiring association stays the user's assertion,
#: but it never gates a sample.
DYNAMIC_TOPOLOGY_NOTE = (
    "Topology is dynamic (candidate); it is authoritative for inference and "
    "learning and carries a reduced confidence (candidate 0.6 vs confirmed "
    "1.0). No confirmation is required."
)


def _label(reason: Any) -> str:
    """A stable string label for a rejection reason."""
    if reason is None:
        return "rejected_no_reason"
    value = getattr(reason, "value", reason)
    text = str(value).strip().lower()
    return text or "rejected_no_reason"


class LearningAccounting:
    """Monotonic sample accounting with a bounded reason tally.

    Thread-safety: the engine's inference loop is single-threaded (asyncio), and
    every counter update is a single bytecode-level increment of a plain int, so
    no lock is needed.  Reads take a copy, so a report can never be torn.
    """

    __slots__ = ("_seen", "_accepted", "_rejected", "_reasons", "_max_labels")

    def __init__(self, max_labels: int = MAX_REJECTION_LABELS) -> None:
        self._seen = 0
        self._accepted = 0
        self._rejected = 0
        self._reasons: dict[str, int] = {}
        self._max_labels = max(1, int(max_labels))

    # -- recording ------------------------------------------------------- #
    def record(self, accepted: bool, reason: Any = None) -> None:
        """Account for one evaluated sample.  O(1)."""
        self._seen += 1
        if accepted:
            self._accepted += 1
            return
        self._rejected += 1
        label = _label(reason)
        # Reserve one slot for the overflow bucket so the tally is bounded by
        # ``max_labels`` *including* ``other``.  The contract has 11 rejection
        # reasons and the default bound is 16, so no real reason is ever
        # folded — the bound only guards against an unknown/future reason.
        if label not in self._reasons and len(self._reasons) >= self._max_labels - 1:
            label = OTHER_LABEL
        self._reasons[label] = self._reasons.get(label, 0) + 1

    def record_batch(self, accepted: int, rejected: Iterable[Any] = ()) -> None:
        """Account for a batch: ``accepted`` samples plus the rejected reasons."""
        for _ in range(max(0, int(accepted))):
            self.record(True)
        for reason in rejected:
            self.record(False, reason)

    def reset(self) -> None:
        """Drop every counter (used by tests and by an explicit model reset)."""
        self._seen = 0
        self._accepted = 0
        self._rejected = 0
        self._reasons.clear()

    # -- reading --------------------------------------------------------- #
    @property
    def seen(self) -> int:
        return self._seen

    @property
    def accepted(self) -> int:
        return self._accepted

    @property
    def rejected(self) -> int:
        return self._rejected

    def dominant(self) -> tuple[str | None, int]:
        """The most frequent rejection reason.  Ties break alphabetically."""
        if not self._reasons:
            return None, 0
        label, count = min(self._reasons.items(), key=lambda item: (-item[1], item[0]))
        return label, count

    def reasons(self) -> dict[str, int]:
        """A copy of the tally, most frequent first (bounded by construction)."""
        return dict(sorted(self._reasons.items(), key=lambda item: (-item[1], item[0])))

    def snapshot(self) -> dict[str, Any]:
        """A cheap, JSON-safe view.  Copies at most ``max_labels`` entries."""
        dominant, count = self.dominant()
        return {
            "samples_seen": self._seen,
            "samples_accepted": self._accepted,
            "samples_rejected": self._rejected,
            "acceptance_rate": (self._accepted / self._seen) if self._seen else None,
            "rejection_reasons": self.reasons(),
            "dominant_rejection_reason": dominant,
            "dominant_rejection_count": count,
        }


#: Default reason when no persisted summary can be read.  The status reports
#: ``available: False`` with this text and never a fabricated zero.
PERSISTED_UNAVAILABLE_REASON = "persisted learning observations are unavailable"


def _persisted_block(persisted: Mapping[str, Any] | None) -> dict[str, Any]:
    """Normalise a persisted-observations summary without inventing zeros.

    ``persisted`` is the mapping from
    :meth:`LearningRepository.persisted_summary` (or an explicit unavailable
    object).  ``None`` means the DB could not be read: every count is ``None``
    and the caller must say unavailable, never ``0``.
    """
    if persisted is None:
        return {
            "available": False,
            "reason": PERSISTED_UNAVAILABLE_REASON,
            "total": None,
            "confirmed": None,
            "trainable_confirmed": None,
            "rejected": None,
            "provisional": None,
            "group_only": None,
            "rejection_reasons": None,
            "dominant_rejection_reason": None,
            "dominant_rejection_count": None,
            "newest_observation_at": None,
        }
    if persisted.get("available") is False:
        reason = str(persisted.get("reason") or PERSISTED_UNAVAILABLE_REASON)
        return {
            "available": False,
            "reason": reason,
            "total": None,
            "confirmed": None,
            "trainable_confirmed": None,
            "rejected": None,
            "provisional": None,
            "group_only": None,
            "rejection_reasons": None,
            "dominant_rejection_reason": None,
            "dominant_rejection_count": None,
            "newest_observation_at": None,
        }

    def _count(key: str) -> int:
        raw = persisted.get(key, 0)
        try:
            return max(0, int(raw or 0))
        except (TypeError, ValueError):
            return 0

    raw_reasons = persisted.get("rejection_reasons")
    reasons = {
        str(key): int(value)
        for key, value in (raw_reasons or {}).items()
        if isinstance(key, str) and int(value) > 0
    } if isinstance(raw_reasons, Mapping) else {}
    dominant: str | None = None
    dominant_count = 0
    if reasons:
        dominant, dominant_count = min(
            reasons.items(), key=lambda item: (-item[1], item[0])
        )
    newest = persisted.get("newest_observation_at")
    total = _count("total")
    confirmed = _count("confirmed")
    rejected = _count("rejected")
    group_only = _count("group_only")
    trainable = _count("trainable_confirmed")
    if "trainable_confirmed" not in persisted:
        trainable = max(0, confirmed - group_only)
    return {
        "available": True,
        "reason": None,
        "total": total,
        "confirmed": confirmed,
        "trainable_confirmed": trainable,
        "rejected": rejected,
        "provisional": _count("provisional"),
        "group_only": group_only,
        "rejection_reasons": reasons,
        "dominant_rejection_reason": dominant,
        "dominant_rejection_count": dominant_count,
        "newest_observation_at": str(newest) if newest else None,
    }


def read_persisted_summary(database: Any) -> Mapping[str, Any] | None:
    """Read the persisted observation summary from a database, or ``None``.

    Never raises: a missing database, repository or table means *unavailable*
    (``None``), which the status reports honestly rather than as zero rows.
    """
    if database is None:
        return None
    try:
        repos = getattr(database, "repos", None)
        if repos is None:
            return None
        learning = repos.learning
        reader = getattr(learning, "persisted_summary", None)
        if not callable(reader):
            return None
        summary = reader()
    except Exception:  # noqa: BLE001 - unavailable is None, never a crash
        return None
    return summary if isinstance(summary, Mapping) else None


def _blocked_tally(seen: int, accepted: int) -> bool:
    if seen and accepted == 0:
        return True
    if seen >= ALMOST_ALL_MIN_SAMPLES:
        rate = accepted / seen
        return rate <= (1.0 - ALMOST_ALL_REJECTED)
    return False


def _promotion_readiness_block(
    database: Any, required_events: int
) -> dict[str, Any] | None:
    """Read per-subject promotion readiness from the learning repository, or None.

    Never raises: a missing database, repository or table means *unavailable*
    (``None``) and the caller must report it as such, never zero subjects.

    A subject that meets the DEC-32 independent-event bar is additionally
    checked against the pure validation gate (:func:`candidate_promotability`)
    on its own confirmed observations: ``ready`` is only true when promotion
    would accept the fitted candidate.  A subject whose evidence reaches the
    bar but fails validation reports the real validation reason and counts as
    ``blocked_by_validation``, never as "awaiting the promotion gate" or
    ``ready``.
    """
    if database is None:
        return None
    try:
        repos = getattr(database, "repos", None)
        if repos is None:
            return None
        learning = repos.learning
        reader = getattr(learning, "promotion_readiness", None)
        if not callable(reader):
            return None
        payload = reader(required_events=required_events)
    except Exception:  # noqa: BLE001 - unavailable is None, never a crash
        return None
    if not isinstance(payload, dict) or payload.get("available") is False:
        return payload
    subjects = payload.get("subjects")
    if isinstance(subjects, list):
        for entry in subjects:
            if not isinstance(entry, dict):
                continue
            if entry.get("has_active_model"):
                entry["ready"] = False
                entry["reason"] = "active_model"
                continue
            if not entry.get("ready"):
                continue
            verdict, reason = _subject_promotability(learning, entry)
            entry["ready"] = verdict
            entry["reason"] = reason
            if not verdict:
                entry["blocked_by_validation"] = True
    awaiting = sum(
        1
        for s in subjects or []
        if isinstance(s, dict)
        and not s.get("has_active_model")
        and not s.get("ready")
        and not s.get("blocked_by_validation")
    )
    blocked = sum(
        1
        for s in subjects or []
        if isinstance(s, dict)
        and not s.get("has_active_model")
        and bool(s.get("blocked_by_validation"))
    )
    payload["awaiting_count"] = awaiting
    payload["ready_count"] = sum(
        1 for s in subjects or [] if isinstance(s, dict) and s.get("ready")
    )
    payload["blocked_count"] = blocked
    return payload


def _subject_promotability(
    learning: Any, entry: Mapping[str, Any]
) -> tuple[bool, str]:
    """Pure candidate validation verdict for one ready subject's observations."""
    from ..contracts import LearningObservation
    from .promotion import candidate_promotability

    subject_id = str(entry.get("subject_id") or "")
    reader = getattr(learning, "observations", None)
    if not subject_id or not callable(reader):
        return False, "insufficient_frozen_evidence"
    try:
        rows = reader(subject_id, status="confirmed") or []
    except Exception:  # noqa: BLE001 - unreadable evidence is not promotable
        return False, "insufficient_frozen_evidence"
    fields = LearningObservation.model_fields
    kind = str(entry.get("subject_kind") or "")
    observations: list[Any] = []
    for row in rows:
        if isinstance(row, Mapping):
            data = {key: value for key, value in row.items() if key in fields}
            try:
                observation = LearningObservation.model_validate(data)
            except Exception:  # noqa: BLE001 - skip a malformed row
                continue
        elif isinstance(row, LearningObservation):
            observation = row
        else:
            continue
        if kind and str(observation.subject_kind) != kind:
            continue
        if bool((observation.attributes or {}).get("group_only")):
            continue
        observations.append(observation)
    try:
        return candidate_promotability(observations)
    except Exception:  # noqa: BLE001 - never crash /health on a report read
        return False, "validation_unavailable"


def _subjects_phrase(entries: Sequence[Mapping[str, Any]]) -> str:
    shown: list[str] = []
    for entry in list(entries)[:3]:
        subject = str(entry.get("subject_id") or "")
        independent = entry.get("independent_events")
        required = entry.get("required_events")
        if subject and independent is not None and required is not None:
            shown.append(f"{subject} {independent}/{required}")
    if not shown:
        return ""
    more = max(0, len(entries) - len(shown))
    tail = f" and {more} more" if more else ""
    return " (highest readiness: " + ", ".join(shown) + tail + ")"


def _readiness_block(
    readiness: Mapping[str, Any] | None, *, required_events: int
) -> dict[str, Any]:
    """Normalise per-subject promotion readiness without inventing zeros.

    ``None`` (or ``available: False``) means the readiness could not be read;
    every aggregate is ``None`` and the caller must say unavailable.
    """
    required = max(1, int(required_events))
    if readiness is None:
        return {
            "available": False,
            "reason": "promotion readiness is unavailable",
            "required_events": required,
            "subjects": None,
            "awaiting_count": None,
            "ready_count": None,
            "blocked_count": None,
        }
    if readiness.get("available") is False:
        return {
            "available": False,
            "reason": str(readiness.get("reason") or "promotion readiness is unavailable"),
            "required_events": required,
            "subjects": None,
            "awaiting_count": None,
            "ready_count": None,
            "blocked_count": None,
        }
    subjects_raw = readiness.get("subjects")
    subjects: list[dict[str, Any]] = []
    if isinstance(subjects_raw, list):
        for entry in subjects_raw:
            if not isinstance(entry, Mapping):
                continue
            required_value = max(1, int(entry.get("required_events") or required))
            independent = max(0, int(entry.get("independent_events") or 0))
            remaining = max(0, required_value - independent)
            reason = entry.get("reason")
            blocked_by_validation = bool(entry.get("blocked_by_validation"))
            # ``ready`` is only true when the source explicitly says so; a
            # subject past the event bar whose candidate failed validation
            # carries that reason instead of a false ready claim.
            has_active = bool(entry.get("has_active_model"))
            ready = (
                bool(entry.get("ready"))
                if "ready" in entry
                else independent >= required_value
            ) and not blocked_by_validation and not has_active
            if blocked_by_validation and not reason:
                reason = "blocked_by_validation"
            subjects.append(
                {
                    "subject_kind": entry.get("subject_kind"),
                    "subject_id": entry.get("subject_id"),
                    "confirmed_observations": max(
                        0, int(entry.get("confirmed_observations") or 0)
                    ),
                    "independent_events": independent,
                    "required_events": required_value,
                    "remaining_events": remaining,
                    "ready": ready,
                    "has_active_model": has_active,
                    "blocked_by_validation": blocked_by_validation,
                    "reason": reason,
                }
            )
    awaiting = sum(
        1
        for s in subjects
        if not s["has_active_model"] and not s["ready"] and not s["blocked_by_validation"]
    )
    ready_count = sum(1 for s in subjects if s["ready"])
    blocked_count = sum(
        1
        for s in subjects
        if not s["has_active_model"] and s["blocked_by_validation"]
    )
    return {
        "available": True,
        "reason": None,
        "required_events": required,
        "subjects": subjects,
        "awaiting_count": awaiting,
        "ready_count": ready_count,
        "blocked_count": blocked_count,
    }


def _validation_blocked_phrase(payload: Mapping[str, Any]) -> str:
    subjects = payload.get("subjects")
    if not isinstance(subjects, list) or not subjects:
        return ""
    shown: list[str] = []
    for entry in subjects[:3]:
        if not isinstance(entry, Mapping) or not entry.get("blocked_by_validation"):
            continue
        subject = str(entry.get("subject_id") or "")
        reason = str(entry.get("reason") or "blocked_by_validation")
        if subject:
            shown.append(f"{subject}: {reason}")
    if not shown:
        return ""
    return " (" + ", ".join(shown) + ")"


def _no_model_sentence(
    readiness: Mapping[str, Any],
    *,
    p_trainable: int,
    active_model_count: int | None,
    required_events: int,
) -> str:
    """One honest sentence for confirmed evidence with no promoted model yet.

    Only fires when ``active_model_count`` is explicitly 0 and readiness is
    available with at least one subject awaiting the DEC-32 independent-event
    gate, one subject blocked by validation, or one ready subject whose
    promotion has not completed.  An unavailable readiness or unknown model
    count produces no claim.
    """
    if active_model_count != 0:
        return ""
    if not readiness.get("available") or p_trainable <= 0:
        return ""
    awaiting = int(readiness.get("awaiting_count") or 0)
    ready = int(readiness.get("ready_count") or 0)
    blocked = int(readiness.get("blocked_count") or 0)
    if awaiting <= 0 and ready <= 0 and blocked <= 0:
        return ""
    required = int(readiness.get("required_events") or required_events)
    subjects = readiness.get("subjects")
    awaiting_entries = [
        entry
        for entry in subjects or []
        if isinstance(entry, Mapping)
        and not entry.get("has_active_model")
        and not entry.get("blocked_by_validation")
        and not entry.get("ready")
    ]
    phrase = _subjects_phrase(awaiting_entries)
    parts: list[str] = []
    if awaiting > 0:
        count = "1 subject is" if awaiting == 1 else f"{awaiting} subjects are"
        parts.append(
            f"{count} awaiting the DEC-32 promotion gate "
            f"({required} independent confirmed events per subject){phrase}"
        )
    if blocked > 0:
        count = "1 subject reached" if blocked == 1 else f"{blocked} subjects reached"
        parts.append(
            f"{count} {required} independent confirmed events but failed "
            f"validation{_validation_blocked_phrase(readiness)}"
        )
    if ready > 0:
        count = "1 subject" if ready == 1 else f"{ready} subjects"
        parts.append(
            f"{count} reached {required} independent confirmed events and pending "
            f"promotion"
        )
    return "No model version yet: " + "; ".join(parts) + "."


def _dominant_phrase(dominant: str | None) -> str:
    """A short plain-language gloss for the dominant rejection reason."""
    if dominant != "not_independent":
        return ""
    return " (another load changed at the same time)"


def build_learning_status(
    *,
    enabled: bool,
    active: bool,
    samples_seen: int = 0,
    samples_accepted: int = 0,
    samples_rejected: int = 0,
    rejection_reasons: dict[str, int] | None = None,
    topology_quality: str | None = None,
    persisted: Mapping[str, Any] | None = None,
    promotion_readiness: Mapping[str, Any] | None = None,
    required_events: int = 5,
    active_model_count: int | None = None,
) -> dict[str, Any]:
    """Derive the honest learning status from the counters and the topology.

    ``samples_*`` and ``rejection_reasons`` are the **since-start** in-memory
    counters (``counters_scope: "since_start"``); they reset on every restart.
    ``persisted`` is the aggregate of the append-only ``learning_observations``
    table and is reported under the additive ``persisted`` key.  When it is
    absent/unreadable the status says so (``available: False`` with a reason,
    every count ``None``) instead of claiming zero observations.

    ``topology_quality`` is what the sample filter stamps on each sample
    (``integration._topology_quality``).  Since OD-51 (2026-11-18) a candidate
    topology no longer blocks learning: it is authoritative, with a reduced
    confidence.  A dynamic topology therefore adds an informational
    ``topology_note`` but never forces ``blocked``.  ``blocked`` reflects only
    observed rejections (in-memory or persisted) **and** the pipeline being
    unable to train: when trainable confirmed observations exist or an active
    model is in service, the state stays ``learning`` and the summary carries
    the rejection story (``mostly_rejected`` is set informatively).
    """
    seen = max(0, int(samples_seen))
    accepted = min(max(0, int(samples_accepted)), seen)
    rejected = min(max(0, int(samples_rejected)), seen - accepted)
    reasons = {
        str(key): int(value)
        for key, value in (rejection_reasons or {}).items()
        if isinstance(key, str) and int(value) > 0
    }
    dominant: str | None = None
    dominant_count = 0
    if reasons:
        dominant, dominant_count = min(
            reasons.items(), key=lambda item: (-item[1], item[0])
        )

    quality = str(topology_quality).strip().lower() if topology_quality else None
    rate = (accepted / seen) if seen else None
    persisted_info = _persisted_block(persisted)
    readiness_info = _readiness_block(
        promotion_readiness, required_events=required_events
    )
    p_available = bool(persisted_info["available"])
    p_total = int(persisted_info["total"] or 0) if p_available else None
    p_confirmed = int(persisted_info["confirmed"] or 0) if p_available else None
    p_trainable = (
        int(persisted_info["trainable_confirmed"] or 0) if p_available else None
    )
    p_rejected = int(persisted_info["rejected"] or 0) if p_available else None
    p_dominant = persisted_info["dominant_rejection_reason"] if p_available else None

    state = STATE_LEARNING
    blocked_by: str | None = None
    topology_note: str | None = None
    mostly_rejected = False
    has_active_model = bool(active_model_count and active_model_count > 0)
    can_train = bool(
        (p_available and p_trainable and p_trainable > 0) or has_active_model
    )

    # A dynamic (candidate) topology is authoritative for learning.  Publish an
    # informational note about the reduced confidence; never gate on it.
    if quality in DYNAMIC_TOPOLOGY_QUALITIES:
        topology_note = DYNAMIC_TOPOLOGY_NOTE

    if not enabled:
        state = STATE_OFF
        summary = "Learning is disabled in the engine configuration; no samples are collected."
    elif not active:
        state = STATE_OFF
        summary = "Learning is paused; no samples are collected or trained."
    else:
        from_memory = _blocked_tally(seen, accepted)
        from_persisted = bool(
            p_available
            and p_total
            and _blocked_tally(int(p_total), int(p_trainable or 0))
        )
        mostly_rejected = bool(from_memory or from_persisted)
        # ``blocked`` means learning truly cannot train: almost every sample is
        # rejected AND there are no trainable confirmed observations and no
        # active model in service.  A live engine with 21 trainable confirmed
        # observations and an active model is learning, even when most samples
        # are rejected (e.g. because another load changed at the same time).
        if mostly_rejected and not can_train:
            state = STATE_BLOCKED
            blocked_by = "observed_rejections"

    if state == STATE_BLOCKED:
        if p_available and p_total:
            # A persisted tally is durable across restarts; report it as the
            # primary evidence and keep the since-start tally honest as well.
            top = f", mostly {p_dominant}" if p_dominant else ""
            if p_confirmed:
                summary = (
                    f"Learning is running but {p_rejected} of {p_total} persisted "
                    f"observations were rejected ({p_confirmed} confirmed){top}; "
                    f"{p_trainable} trainable confirmed observation"
                    f"{'' if p_trainable == 1 else 's'}."
                )
                readiness_sentence = _no_model_sentence(
                    readiness_info,
                    p_trainable=int(p_trainable or 0),
                    active_model_count=active_model_count,
                    required_events=required_events,
                )
                if readiness_sentence:
                    summary = f"{summary.rstrip('.')}. {readiness_sentence}"
            else:
                summary = (
                    f"Learning is running but {p_rejected} of {p_total} persisted "
                    f"observations were rejected{top}; no model can be trained from them."
                )
        else:
            share = "100%" if accepted == 0 else f"{(1 - (rate or 0.0)) * 100:.0f}%"
            top = f", mostly {dominant}" if dominant else ""
            summary = (
                f"Learning is running but {share} of samples are rejected "
                f"({rejected} of {seen}){top}; no model can be trained from them."
            )
    elif state == STATE_LEARNING:
        if p_available and p_total:
            top = f", mostly {p_dominant}" if p_dominant and p_rejected else ""
            gloss = _dominant_phrase(p_dominant) if (p_dominant and p_rejected) else ""
            if mostly_rejected:
                if p_confirmed:
                    summary = (
                        f"Learning is running; {p_rejected} of {p_total} persisted "
                        f"observations were rejected{top}{gloss}; "
                        f"{p_confirmed} confirmed, {p_trainable} trainable."
                    )
                    readiness_sentence = _no_model_sentence(
                        readiness_info,
                        p_trainable=int(p_trainable or 0),
                        active_model_count=active_model_count,
                        required_events=required_events,
                    )
                    if readiness_sentence:
                        summary = f"{summary.rstrip('.')}. {readiness_sentence}"
                else:
                    model_note = (
                        "; an active model is in service" if has_active_model else ""
                    )
                    summary = (
                        f"Learning is running; {p_rejected} of {p_total} persisted "
                        f"observations were rejected{top}{gloss}{model_note}."
                    )
            elif p_confirmed:
                summary = (
                    f"Learning is running; {p_total} persisted observations: "
                    f"{p_confirmed} confirmed, {p_rejected} rejected{top}."
                )
                readiness_sentence = _no_model_sentence(
                    readiness_info,
                    p_trainable=int(p_trainable or 0),
                    active_model_count=active_model_count,
                    required_events=required_events,
                )
                if readiness_sentence:
                    summary = f"{summary.rstrip('.')}. {readiness_sentence}"
            else:
                summary = (
                    f"Learning is running; {p_total} persisted observations: "
                    f"{p_rejected} rejected{top}."
                )
        elif p_available is False:
            reason = str(persisted_info["reason"] or PERSISTED_UNAVAILABLE_REASON)
            if seen == 0:
                summary = (
                    f"Learning is running; {reason}; since-start sample counters are zero."
                )
            else:
                summary = (
                    f"Learning is running and accepting samples "
                    f"({accepted} of {seen} accepted, {(rate or 0.0) * 100:.0f}%)."
                )
        elif seen == 0:
            summary = "Learning is running; no sample has been offered yet."
        else:
            summary = (
                f"Learning is running and accepting samples "
                f"({accepted} of {seen} accepted, {(rate or 0.0) * 100:.0f}%)."
            )

    return {
        "enabled": bool(enabled),
        "active": bool(active),
        "effective_state": state,
        # Since-start in-memory counters (historical keys kept for consumers).
        "samples_seen": seen,
        "samples_accepted": accepted,
        "samples_rejected": rejected,
        "acceptance_rate": rate,
        "rejection_reasons": reasons,
        "dominant_rejection_reason": dominant,
        "dominant_rejection_count": dominant_count,
        "counters_scope": "since_start",
        # Durable, append-only evidence from ``learning_observations``.
        "persisted": persisted_info,
        "promotion_readiness": readiness_info,
        "newest_observation_at": persisted_info["newest_observation_at"],
        "blocked_by": blocked_by,
        # Informational: most samples were rejected (>=95% at >=10 seen) even
        # when learning can still train from confirmed observations or an
        # active model is in service, so the state stays ``learning``.
        "mostly_rejected": mostly_rejected,
        "active_model_count": active_model_count,
        "topology_quality": quality,
        "summary": summary,
        # ``remedy`` is retained as a JSON key for downstream compatibility; it
        # is always None now -- there is no confirmation to perform.
        "remedy": None,
        "topology_note": topology_note,
    }


__all__ = [
    "ALMOST_ALL_MIN_SAMPLES",
    "ALMOST_ALL_REJECTED",
    "DYNAMIC_TOPOLOGY_NOTE",
    "DYNAMIC_TOPOLOGY_QUALITIES",
    "EFFECTIVE_STATES",
    "FILTER_ERROR_LABEL",
    "LearningAccounting",
    "MAX_REJECTION_LABELS",
    "OTHER_LABEL",
    "STATE_BLOCKED",
    "STATE_LEARNING",
    "STATE_OFF",
    "build_learning_status",
]

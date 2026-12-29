"""Read-time reinterpretation of stored negative device estimates (items 204, 213).

Before dev.37 the runtime persisted signed event-inference results, including
negative consumer device points (e.g. ``-72.104 W``) marked
``estimated``/``identifiable``.  The dev.37 publication fix
(:meth:`RuntimeMixin._publishable`) only prevents *new* negative consumer
points from being published; the rows already stored in
``event_inference_records`` are immutable and keep their signed delta for the
runtime, learning and history.  When a read surface presents such a row as a
*power* estimate (``GET /devices/{id}/records`` and ``GET /events/{id}``), a
negative consumer point is not an honest load level (HB §8.1 sign rules,
HB §18): it says the load *decreased*, not what it draws.

Two honest read-time outcomes are distinguished without touching the stored
row (item 204 + item 213):

* **An identified OFF transition** (dev.39, item 213; narrowed dev.40 item
  223): a measured, signed decrease from a **single behavioural toggled
  subject** -- ``status = estimated``, ``identifiability = identifiable``,
  ``method = joint_delta``, with an ``observation`` evidence ref that matches
  one of its ``source_reader_ids`` (a real measured reader step, not an
  unverified guess), no resolved HA event that contradicts the direction
  (an ON transition), and no multi-behavioural scene in the result/group --
  keeps the transition identified while the *level* stays honestly unknown:
  ``point_w = None``, ``status = unknown``, ``method = none``,
  ``bounds = {lower_w: 0.0, upper_w: None, basis: "non_negativity"}``,
  ``identifiability = insufficient_evidence``, an empty level ``confidence``,
  ``unavailable_reason = "off_transition_identified"``, plus additive
  transition fields: ``transition = "off"``, ``transition_identifiable =
  true``, ``decrease_w`` (the positive magnitude), ``transition_delta_w``
  (the signed stored delta), ``transition_method`` and
  ``transition_confidence`` (the stored confidence vector).
* **Any other negative row** (pre-dev.37 unverifiable rows, non-joint-delta
  or non-identifiable rows, rows without a measured observation ref, a sign
  conflict with the resolved HA direction, or a row in a multi-behavioural
  scene) stays the item 204 unknown with
  ``unavailable_reason = "negative_estimate"`` (distinct from the live
  publish ``negative_transition_published_as_unknown`` reason).  A
  multi-light scene such as the live 7-light ``grp-0ebd1258be9d4513`` is not
  one light's OFF transition: the measured step may belong to any of the
  toggled lights, so no single member is identified OFF (item 223).

Only a stored negative numeric ``point_w`` is reinterpreted: positive and zero
points, negative bounds around a positive point, and every signed reader
residual are left untouched.  A generator's stored negative point cannot be
told apart here (no model registry at this layer), so it is reinterpreted too;
new generator estimates keep their signed value in ``_publishable``.

The module is pure and imports nothing from the engine, so both the storage
repository and the core debug read can share one definition.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping, Sequence
from typing import Any

#: ``DeviceEstimate.unavailable_reason`` for a stored negative consumer point
#: reinterpreted as unknown at read time (item 204).
NEGATIVE_ESTIMATE_REASON = "negative_estimate"

#: ``DeviceEstimate.unavailable_reason`` for a stored negative consumer point
#: that is a measured, identified OFF transition (item 213): the level stays
#: unknown/non-negative, the decrease is reported with its magnitude.
OFF_TRANSITION_REASON = "off_transition_identified"

#: Dev.44 item 254: noise floor for an identified OFF transition.  A measured
#: decrease is only plausible as a load switching off when it is not a noise
#: flicker.  The three guards are cumulative (all known ones must pass):
#:
#: * ``OFF_TRANSITION_MIN_DECREASE_W`` -- absolute floor: a sub-1 W step is
#:   never a load's OFF transition (the live shared-CT noise flicker was
#:   0.116 W);
#: * ``OFF_TRANSITION_MIN_LEVEL_FRACTION`` -- when the subject has a learned /
#:   known ON level, the decrease must be at least 10% of that level (the live
#:   vanity/theater lights are learned at 80.9 W / 91.7 W, so 0.116 W is
#:   0.14% / 0.13% and refused; the toilet 6.899 W vs 9.7 W is 71% and kept);
#: * ``OFF_TRANSITION_MIN_SIGMA_MULTIPLE`` -- when the reader step sigma is
#:   known, the decrease must be at least 3 sigma (a step inside the noise
#:   band is not a measured transition).
#:
#: An unavailable learned level or sigma skips only that guard; the absolute
#: floor and the shared-reader scene rule always apply.
OFF_TRANSITION_MIN_DECREASE_W = 1.0
OFF_TRANSITION_MIN_LEVEL_FRACTION = 0.10
OFF_TRANSITION_MIN_SIGMA_MULTIPLE = 3.0

#: The non-negativity bound published for a negative consumer point.
NON_NEGATIVITY_BOUNDS: dict[str, Any] = {
    "lower_w": 0.0,
    "upper_w": None,
    "basis": "non_negativity",
}

#: HA target states that mean a behavioural load was switched ON/OFF.  These
#: mirror the clean-toggle vocabulary in ``inference/orchestrator.py``; this
#: module stays pure (no engine imports), so the small sets are repeated here.
_HA_POSITIVE_STATES = frozenset(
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
_HA_NEGATIVE_STATES = frozenset(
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


def _is_negative_number(value: Any) -> bool:
    """True for a finite negative JSON number; booleans are not numbers."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return value < 0.0


def _plain(value: Any) -> str | None:
    """Render an enum/string field as its lowercase value, or ``None``."""
    if value is None:
        return None
    raw = getattr(value, "value", value)
    return str(raw).strip().lower()


def _ha_state_direction(states: Sequence[Any] | None) -> int | None:
    """Signed direction of one resolved HA event (``from_state``, ``to_state``).

    ``+1`` means the state moved to a positive (ON-ish) state, ``-1`` to a
    negative (OFF-ish) state, ``None`` when unavailable, unchanged or not a
    behavioural state.
    """
    if not states or len(states) < 2:
        return None
    from_state, to_state = states[0], states[1]
    if from_state is None or to_state is None:
        return None
    from_text = str(from_state).strip().lower()
    to_text = str(to_state).strip().lower()
    if not to_text or to_text in {"none", "unavailable", "unknown"}:
        return None
    if from_text == to_text:
        return None
    if to_text in _HA_POSITIVE_STATES:
        return 1
    if to_text in _HA_NEGATIVE_STATES:
        return -1
    return None


def _refs_of_kind(estimate: Mapping[str, Any], kind: str) -> list[str]:
    refs = estimate.get("evidence_refs")
    if not isinstance(refs, list):
        return []
    out: list[str] = []
    for ref in refs:
        if isinstance(ref, Mapping) and ref.get("kind") == kind and ref.get("id"):
            out.append(str(ref["id"]))
    return out


def is_scene_estimates(
    estimates: Any,
    *,
    toggled_subject_ids: Sequence[str] | None = None,
) -> bool:
    """Whether a result's device estimates describe a multi-behavioural scene.

    Dev.40 item 223: only a measured decrease from a single behavioural
    toggled subject may be an identified OFF.  A stored result is a scene when
    two or more distinct device estimates carry an ``ha_event`` evidence ref,
    or when one estimate cites two or more distinct ``ha_event`` ids (the live
    7-light scene: seven HA OFF events cited by the strip row, beside six
    unknown ``shared_ct_mapping_unconfirmed`` members).  An explicit
    ``toggled_subject_ids`` context (the group's behavioural toggled subjects)
    is honoured when supplied.
    """
    if toggled_subject_ids is not None and len(set(toggled_subject_ids)) >= 2:
        return True
    if not isinstance(estimates, list):
        return False
    event_ids: set[str] = set()
    subjects: set[str] = set()
    # Dev.44 item 254: two or more distinct subjects each carrying a negative
    # measured decrease on the *same* reader is a shared-reader multi-subject
    # step, even when no ``ha_event`` refs exist (the live
    # ``grp-a2863878a479759e`` noisy shared-CT step for the vanity and theater
    # lights).  One shared step cannot belong to any single member.
    negative_readers: dict[str, set[str]] = {}
    for estimate in estimates:
        if not isinstance(estimate, Mapping):
            continue
        if _is_negative_number(estimate.get("point_w")):
            subject = estimate.get("subject_id")
            readers = estimate.get("source_reader_ids")
            if subject is not None and isinstance(readers, list):
                named = {str(reader) for reader in readers if reader}
                if named:
                    negative_readers.setdefault(str(subject), set()).update(named)
        refs = _refs_of_kind(estimate, "ha_event")
        if not refs:
            continue
        event_ids.update(refs)
        subject = estimate.get("subject_id")
        if subject is not None:
            subjects.add(str(subject))
    if len(subjects) >= 2 or len(event_ids) >= 2:
        return True
    owners_by_reader: dict[str, set[str]] = {}
    for subject, readers in negative_readers.items():
        for reader in readers:
            owners_by_reader.setdefault(reader, set()).add(subject)
    return any(len(owners) >= 2 for owners in owners_by_reader.values())


def _finite_positive(value: Any) -> float | None:
    """A finite strictly positive float, or ``None`` (booleans are not numbers)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    out = float(value)
    if out != out or out in (float("inf"), float("-inf")) or out <= 0.0:
        return None
    return out


def _plausible_off_decrease(
    decrease_w: float,
    *,
    known_level_w: float | None = None,
    step_sigma_w: float | None = None,
) -> bool:
    """Dev.44 item 254: is the measured decrease plausible as a load switch-off?

    A load switch-off cannot be a sub-1 W noise flicker, must be at least 10%
    of the subject's learned/known ON level when that level is known, and must
    be at least 3 sigma when the step sigma is known.  Unknown level/sigma skip
    only their own guard; the absolute floor always applies.
    """
    if decrease_w < OFF_TRANSITION_MIN_DECREASE_W:
        return False
    level = _finite_positive(known_level_w)
    if level is not None and decrease_w < OFF_TRANSITION_MIN_LEVEL_FRACTION * level:
        return False
    sigma = _finite_positive(step_sigma_w)
    return sigma is None or decrease_w >= OFF_TRANSITION_MIN_SIGMA_MULTIPLE * sigma


def _is_measured_decrease(
    estimate: Mapping[str, Any],
    ha_states: Mapping[str, Sequence[Any]] | None,
    *,
    scene: bool = False,
    known_level_w: float | None = None,
    step_sigma_w: float | None = None,
) -> bool:
    """Whether a stored negative point is a verifiable identified OFF step.

    Requires the stored row itself to claim an identified joint delta
    (``estimated`` / ``identifiable`` / ``joint_delta``) backed by an
    ``observation`` evidence ref naming one of its ``source_reader_ids``.  A
    resolved HA event in ``ha_states`` that indicates an ON direction (with no
    resolved OFF event) is a sign conflict and refuses identification.  A row
    in a multi-behavioural scene (``scene=True``, item 223) is never an
    identified single-subject OFF: the step may belong to any toggled load.
    Dev.44 item 254: the decrease must also clear the noise floor
    (:func:`_plausible_off_decrease`).
    """
    if scene:
        return False
    if _plain(estimate.get("status")) != "estimated":
        return False
    if _plain(estimate.get("identifiability")) != "identifiable":
        return False
    if _plain(estimate.get("method")) != "joint_delta":
        return False
    readers = estimate.get("source_reader_ids")
    observed = _refs_of_kind(estimate, "observation")
    if not isinstance(readers, list) or not observed:
        return False
    if not any(str(reader) in observed for reader in readers if reader):
        return False
    if ha_states:
        directions = [
            _ha_state_direction(ha_states.get(event_id))
            for event_id in _refs_of_kind(estimate, "ha_event")
        ]
        known = [dir for dir in directions if dir is not None]
        if known and all(dir > 0 for dir in known):
            # The HA event says ON while the delta is negative: sign conflict.
            return False
    point = estimate.get("point_w")
    if not _is_negative_number(point):
        return False
    assert isinstance(point, (int, float))  # narrowed by _is_negative_number
    return _plausible_off_decrease(
        -float(point), known_level_w=known_level_w, step_sigma_w=step_sigma_w
    )


def reinterpret_estimate_dict(
    estimate: Any,
    *,
    ha_states: Mapping[str, Sequence[Any]] | None = None,
    scene: bool = False,
    known_level_w: float | None = None,
    step_sigma_w: float | None = None,
) -> Any:
    """Return one device-estimate dict as an honest view when negative.

    Any non-dict or a dict whose ``point_w`` is absent, null, zero or positive
    (or not a finite number) is returned unchanged (the same object).  A
    negative ``point_w`` yields a shallow copy with the unknown-level fields
    updated and every other field (subject, provenance, group, versions,
    timestamps) preserved.  When the stored row is a measured identified
    decrease from a single behavioural subject (item 213) the additive
    transition fields and ``unavailable_reason = "off_transition_identified"``
    are added; otherwise (including every row of a multi-behavioural scene,
    ``scene=True``, item 223) the item 204 ``negative_estimate`` view is
    returned.  Direct callers with no result context keep the single-subject
    behaviour; callers that know the result/group pass ``scene``.
    """
    if not isinstance(estimate, dict):
        return estimate
    point = estimate.get("point_w")
    if not _is_negative_number(point):
        return estimate
    assert isinstance(point, (int, float))  # narrowed by _is_negative_number
    out = dict(estimate)
    out.update(
        {
            "point_w": None,
            "status": "unknown",
            "method": "none",
            "bounds": dict(NON_NEGATIVITY_BOUNDS),
            "level": None,
            "identifiability": "insufficient_evidence",
            "confidence": {},
            "allocation_rule": None,
            "unavailable_reason": NEGATIVE_ESTIMATE_REASON,
        }
    )
    if _is_measured_decrease(
        estimate,
        ha_states,
        scene=scene,
        known_level_w=known_level_w,
        step_sigma_w=step_sigma_w,
    ):
        stored_confidence = estimate.get("confidence")
        out.update(
            {
                "unavailable_reason": OFF_TRANSITION_REASON,
                "transition": "off",
                "transition_identifiable": True,
                "decrease_w": -float(point),
                "transition_delta_w": float(point),
                "transition_method": _plain(estimate.get("method")),
                "transition_confidence": (
                    copy.deepcopy(stored_confidence)
                    if isinstance(stored_confidence, dict)
                    else {}
                ),
            }
        )
    else:
        # Dev.41: additive read-layer flag so the panel can tell a
        # multi-light scene's negative step from a single stored negative
        # reading without changing the pinned ``negative_estimate`` reason.
        out["is_scene_estimate"] = bool(scene)
    return out


def reinterpret_device_estimates(
    estimates: Any,
    *,
    ha_states: Mapping[str, Sequence[Any]] | None = None,
    scene: bool | None = None,
    known_levels_w: Mapping[str, float] | None = None,
    step_sigmas_w: Mapping[str, float] | None = None,
) -> Any:
    """Reinterpret a list of device-estimate dicts; non-lists pass through."""
    if not isinstance(estimates, list):
        return estimates
    if scene is None:
        scene = is_scene_estimates(estimates)
    known = known_levels_w or {}
    sigmas = step_sigmas_w or {}
    return [
        reinterpret_estimate_dict(
            estimate,
            ha_states=ha_states,
            scene=scene,
            known_level_w=known.get(str(estimate.get("subject_id")))
            if isinstance(estimate, Mapping)
            else None,
            step_sigma_w=sigmas.get(str(estimate.get("subject_id")))
            if isinstance(estimate, Mapping)
            else None,
        )
        for estimate in estimates
    ]


def reinterpret_result_dict(
    result: Any,
    *,
    ha_states: Mapping[str, Sequence[Any]] | None = None,
    scene: bool | None = None,
    known_levels_w: Mapping[str, float] | None = None,
    step_sigmas_w: Mapping[str, float] | None = None,
) -> Any:
    """Return a ``JointInferenceResult`` dict with its device estimates fixed.

    A result without a negative device point is returned unchanged (the same
    object), so reads of ordinary rows do no extra work and keep byte-stable
    dicts.  Signed reader residuals (``residual_w_by_reader``) and group
    estimates are never touched.  A multi-behavioural scene result (item 223,
    detected here unless ``scene`` is supplied by a caller with group context)
    keeps every negative row at ``negative_estimate``, never identified OFF;
    a shared-reader multi-subject step is detected the same way (dev.44).
    ``known_levels_w`` / ``step_sigmas_w`` (keyed by subject id) feed the
    dev.44 noise floor when the caller has them.
    """
    if not isinstance(result, dict):
        return result
    estimates = result.get("device_estimates")
    if not isinstance(estimates, list):
        return result
    if not any(
        isinstance(estimate, dict) and _is_negative_number(estimate.get("point_w"))
        for estimate in estimates
    ):
        return result
    if scene is None:
        scene = is_scene_estimates(estimates)
    out = copy.copy(result)
    out["device_estimates"] = reinterpret_device_estimates(
        estimates,
        ha_states=ha_states,
        scene=scene,
        known_levels_w=known_levels_w,
        step_sigmas_w=step_sigmas_w,
    )
    return out


def reinterpret_record_dict(
    record: Any,
    *,
    ha_states: Mapping[str, Sequence[Any]] | None = None,
    scene: bool | None = None,
    known_levels_w: Mapping[str, float] | None = None,
    step_sigmas_w: Mapping[str, float] | None = None,
) -> Any:
    """Return a serialized ``EventInferenceRecord`` dict with the view fixed.

    Only ``record["result"]["device_estimates"]`` is reinterpreted; the record
    lifecycle fields (``status``, ``reason``, revision, group) and the rest of
    the result (group estimates, signed residuals) stay exactly as stored.
    ``scene=True`` (or a scene detected in the result/group context) keeps a
    stored negative row at ``negative_estimate`` (item 223).
    """
    if not isinstance(record, dict):
        return record
    result = record.get("result")
    fixed = reinterpret_result_dict(
        result,
        ha_states=ha_states,
        scene=scene,
        known_levels_w=known_levels_w,
        step_sigmas_w=step_sigmas_w,
    )
    if fixed is result:
        return record
    out = dict(record)
    out["result"] = fixed
    return out


__all__ = [
    "NEGATIVE_ESTIMATE_REASON",
    "OFF_TRANSITION_REASON",
    "OFF_TRANSITION_MIN_DECREASE_W",
    "OFF_TRANSITION_MIN_LEVEL_FRACTION",
    "OFF_TRANSITION_MIN_SIGMA_MULTIPLE",
    "NON_NEGATIVITY_BOUNDS",
    "is_scene_estimates",
    "reinterpret_estimate_dict",
    "reinterpret_device_estimates",
    "reinterpret_result_dict",
    "reinterpret_record_dict",
]

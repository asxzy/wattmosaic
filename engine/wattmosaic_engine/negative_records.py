"""Read-time reinterpretation of stored negative device estimates (item 204).

Before dev.37 the runtime persisted signed event-inference results, including
negative consumer device points (e.g. ``-72.104 W``) marked
``estimated``/``identifiable``.  The dev.37 publication fix
(:meth:`RuntimeMixin._publishable`) only prevents *new* negative consumer
points from being published; the rows already stored in
``event_inference_records`` are immutable and keep their signed delta for the
runtime, learning and history.  When a read surface presents such a row as a
*power* estimate (``GET /devices/{id}/records`` and ``GET /events/{id}``), a
negative consumer point is not an honest load level (HB §8.1 sign rules,
HB §18): it says the load *decreased*, not what it draws.  This module turns
that read-time view into an honest unknown without touching the stored row:

* ``point_w = None`` (never ``0`` and never a negative watt),
* ``status = unknown``, ``method = none``, ``level = None``,
  ``allocation_rule = None``,
* ``bounds = {lower_w: 0.0, upper_w: None, basis: "non_negativity"}``,
* ``identifiability = insufficient_evidence``,
* an empty confidence vector,
* ``unavailable_reason = "negative_estimate"`` (distinct from the live-publish
  ``negative_transition_published_as_unknown`` reason, which describes an OFF
  transition; this one names a stored negative reading).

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
from typing import Any

#: ``DeviceEstimate.unavailable_reason`` for a stored negative consumer point
#: reinterpreted as unknown at read time (item 204).
NEGATIVE_ESTIMATE_REASON = "negative_estimate"

#: The non-negativity bound published for a negative consumer point.
NON_NEGATIVITY_BOUNDS: dict[str, Any] = {
    "lower_w": 0.0,
    "upper_w": None,
    "basis": "non_negativity",
}


def _is_negative_number(value: Any) -> bool:
    """True for a finite negative JSON number; booleans are not numbers."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return value < 0.0


def reinterpret_estimate_dict(estimate: Any) -> Any:
    """Return one device-estimate dict as an honest unknown when negative.

    Any non-dict or a dict whose ``point_w`` is absent, null, zero or positive
    (or not a finite number) is returned unchanged (the same object).  A
    negative ``point_w`` yields a shallow copy with the unknown fields updated
    and every other field (subject, provenance, group, versions, timestamps)
    preserved.
    """
    if not isinstance(estimate, dict):
        return estimate
    if not _is_negative_number(estimate.get("point_w")):
        return estimate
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
    return out


def reinterpret_device_estimates(estimates: Any) -> Any:
    """Reinterpret a list of device-estimate dicts; non-lists pass through."""
    if not isinstance(estimates, list):
        return estimates
    return [reinterpret_estimate_dict(estimate) for estimate in estimates]


def reinterpret_result_dict(result: Any) -> Any:
    """Return a ``JointInferenceResult`` dict with its device estimates fixed.

    A result without a negative device point is returned unchanged (the same
    object), so reads of ordinary rows do no extra work and keep byte-stable
    dicts.  Signed reader residuals (``residual_w_by_reader``) and group
    estimates are never touched.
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
    out = copy.copy(result)
    out["device_estimates"] = [
        reinterpret_estimate_dict(estimate) for estimate in estimates
    ]
    return out


def reinterpret_record_dict(record: Any) -> Any:
    """Return a serialized ``EventInferenceRecord`` dict with the view fixed.

    Only ``record["result"]["device_estimates"]`` is reinterpreted; the record
    lifecycle fields (``status``, ``reason``, revision, group) and the rest of
    the result (group estimates, signed residuals) stay exactly as stored.
    """
    if not isinstance(record, dict):
        return record
    result = record.get("result")
    fixed = reinterpret_result_dict(result)
    if fixed is result:
        return record
    out = dict(record)
    out["result"] = fixed
    return out


__all__ = [
    "NEGATIVE_ESTIMATE_REASON",
    "NON_NEGATIVITY_BOUNDS",
    "reinterpret_estimate_dict",
    "reinterpret_device_estimates",
    "reinterpret_result_dict",
    "reinterpret_record_dict",
]

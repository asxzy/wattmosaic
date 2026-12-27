"""Learning half of the backend: the L6 fast-path hook and learning status.

Training, validation and promotion run in the background
:class:`~wattmosaic_engine.learning.worker.LearningWorker` (L6), never here.
This mixin only hands confirmed evidence to that worker and reports the
learning accounting honestly.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ..learning.reporting import build_learning_status, read_persisted_summary


def _active_model_count(worker: Any | None) -> int | None:
    """Count the worker's currently active model versions, or None if unknown.

    ``worker.status()['model_set_id'] is None`` means the active set is empty;
    that is an observed zero, not an unknown.  ``None`` is returned only when
    no worker with an inspectable model set is attached.
    """
    if worker is None:
        return None
    status_fn = getattr(worker, "status", None)
    if not callable(status_fn):
        return None
    try:
        payload = status_fn()
    except Exception:  # noqa: BLE001 - status must never fail
        return None
    if not isinstance(payload, Mapping):
        return None
    active = payload.get("active_models")
    if isinstance(active, int) and not isinstance(active, bool):
        return max(0, active)
    pairs = payload.get("active")
    if isinstance(pairs, list):
        return len(pairs)
    if "model_set_id" in payload:
        return 0 if payload.get("model_set_id") is None else None
    return None


class LearningMixin:
    """Behaviour for one responsibility of :class:`WattMosaicBackend`.

    Learning ownership
    ------------------
    The runtime (:class:`~wattmosaic_engine.core.runtime.RuntimeMixin`) creates
    and owns the single :class:`~wattmosaic_engine.learning.worker.LearningWorker`
    and attaches it to the backend with :meth:`attach_learning_worker`.  The
    backend holds no worker of its own and never starts a second one.  The
    *switch* (``learning_active``, seeded from config ``learning_enabled``) lives
    on the backend so the backend's status, the runtime's diagnostics and the
    ``ServiceCommand`` handlers all read one value.  Pausing/resuming flips both
    that switch and the worker's scheduling gate (see
    :meth:`set_learning_active`), so a paused worker really stops being
    scheduled and a resumed one schedules exactly one pending drain.

    The legacy sample pipeline is gone.  ``learning`` stays ``None`` for
    compatibility with the old ``backend.learning is not None`` check, but the
    truthful indicator is whether a worker is attached (``learning_worker``),
    not ``learning``.
    """

    #: The legacy sample pipeline is gone; ``None`` means "no in-backend
    #: learning pipeline".  A wired worker is still a real learning pipeline.
    learning: Any | None = None
    learning_active: bool = False
    learning_worker: Any | None = None
    learning_accounting: Any | None = None

    def attach_learning_worker(self, worker: Any | None) -> None:
        """Attach the runtime-owned worker (``None`` detaches it; never stops it).

        The worker stays owned by the runtime: this only makes it visible to the
        backend's status and fast-path hook.  No second worker is derived here.
        """
        self.learning_worker = worker

    @property
    def learning_available(self) -> bool:
        """True when a real worker is attached."""
        return getattr(self, "learning_worker", None) is not None

    def on_confirmed_evidence(self, observation_ids: Any) -> int:
        """Fast-path submit hook (L6/P6): enqueue evidence, never train inline.

        Only marks subjects dirty and schedules one drain on the background
        executor; training, validation, promotion and the registry swap run
        there, never on the asyncio loop (ADR-0033 / DEC-37).  Returns the number
        of newly dirtied subjects, or ``0`` when no worker is wired.

        This is the *backend* fast path for confirmed observation ids.  The
        runtime's confirmed-group path calls ``submit_observations`` with
        already-materialised observations and schedules once; both paths share
        the worker's dirty-set deduplication and single-flight ``schedule()``,
        so they cannot double-submit or run two drains concurrently.  While
        learning is paused the worker does not schedule (submissions still
        queue), so nothing is lost and nothing runs.
        """
        worker = getattr(self, "learning_worker", None)
        if worker is None:
            return 0
        added = worker.submit(observation_ids)
        # A cycle with no new work performs zero learning DB queries; schedule
        # freely and let the worker's own pending-cycle/paused guard deduplicate.
        # A paused worker returns False here (subjects stay queued).
        worker.schedule()
        return int(added)

    def learning_status(self) -> dict[str, Any]:
        """Honest learning status: counters + ``effective_state`` + remedy."""
        worker = getattr(self, "learning_worker", None)
        enabled = worker is not None
        active = bool(enabled and getattr(self, "learning_active", False))
        accounting = getattr(self, "learning_accounting", None)
        snapshot: dict[str, Any] = {}
        if accounting is not None:
            getter = getattr(accounting, "snapshot", None)
            if callable(getter):
                try:
                    raw = getter()
                except Exception:  # noqa: BLE001 - status must never fail
                    raw = {}
                if isinstance(raw, dict):
                    snapshot = raw
        persisted = read_persisted_summary(getattr(self, "database", None))
        from ..learning.promotion import MIN_INDEPENDENT_EVENTS
        from ..learning.reporting import _promotion_readiness_block

        readiness = _promotion_readiness_block(
            getattr(self, "database", None), MIN_INDEPENDENT_EVENTS
        )
        status = build_learning_status(
            enabled=enabled,
            active=active,
            samples_seen=int(snapshot.get("samples_seen", 0) or 0),
            samples_accepted=int(snapshot.get("samples_accepted", 0) or 0),
            samples_rejected=int(snapshot.get("samples_rejected", 0) or 0),
            rejection_reasons=snapshot.get("rejection_reasons") or {},
            persisted=persisted,
            promotion_readiness=readiness,
            required_events=MIN_INDEPENDENT_EVENTS,
            active_model_count=_active_model_count(worker),
        )
        if worker is not None:
            status["worker"] = (
                worker.status() if callable(getattr(worker, "status", None)) else None
            )
        return status

    def set_learning_active(self, active: bool) -> None:
        """Flip the learning switch and gate the attached worker's scheduling.

        Resuming calls the worker's idempotent ``resume()`` (which schedules
        exactly one drain if subjects are waiting); pausing calls ``pause()``
        and leaves dirty subjects queued.  With no worker attached the switch
        still tracks the request, but status stays ``enabled=False``/off.
        """
        self.learning_active = bool(active)
        worker = getattr(self, "learning_worker", None)
        if worker is None:
            return
        if active:
            resume = getattr(worker, "resume", None)
            if callable(resume):
                resume()
        else:
            pause = getattr(worker, "pause", None)
            if callable(pause):
                pause()


__all__ = ["LearningMixin"]

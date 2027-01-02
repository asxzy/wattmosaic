"""Runtime: EngineCore lifecycle, ingestion callbacks, loops, persist queue.

Owned by P6 after X03 (the three-loop runtime).  All state lives on
``EngineCore`` itself, so every attribute is shared through ``self`` and no call
site changes."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
import statistics
import threading
import time
from collections import deque
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

from ..backend.loader import InferenceBackendUnavailable, load_inference_backend
from ..contracts import (
    ChangeStatus,
    DataQualityReport,
    EventGroup,
    EventGroupStatus,
    HAEvent,
    JointInferenceResult,
    MeasurementEvent,
    QualityStatus,
    ReaderMeasurement,
    ReaderResidualPoint,
    VersionTriple,
)
from ..devices.disabled import DisabledSensors, reconcile_disabled_endpoints
from ..electrical.operator import build_observation_operator
from ..electrical.topology_change import ENDPOINT_SUBJECT_PREFIX
from ..inference.matching import MatchStore
from ..inference.orchestrator import infer_group, infer_steady
from ..inference.records import EventRecordStore, RecordWriter
from ..ingestion.normalize import is_behavioural_state_change
from ..ingestion.queue import BoundedQueue
from ..learning.reporting import LearningAccounting
from ..learning.thresholds import LearningThresholds
from ..mapping.updater import MatrixUpdater
from ..models.registry import DatabaseModelRepository, Registry
from ..quality.engine import (
    QUALITY_THRESHOLDS,
    channel_config_from_endpoints,
    excluded_readers,
    reader_state_quality_inputs,
)
from ..realtime.candidate_ring import CandidateRing
from ..realtime.detection import ChangeDetector
from ..realtime.grouping import GroupingEngine
from ..realtime.reader_state import ReaderStateStore
from ..realtime.step_journal import StepJournal, reading_skew_s
from ..realtime.step_matching import StepMatcher
from ..realtime.windows import WindowCollector
from ..residual.reader_residual import ReaderResidualEngine, UnknownPriorModel
from ..synchronization.aligner import AlignedChannel, ChannelHealth
from ..versioning.service import VersionService
from .discovery_api import TOPOLOGY_BOOTSTRAP_WAIT_S
from .executors import BackgroundExecutor
from .snapshot import AssembleInputs, SnapshotAssembler

log = logging.getLogger("wattmosaic.main")

#: Persist-queue drain chunk and the writer loop's flush cadence.
SAMPLE_BATCH_SIZE = 100
SAMPLE_FLUSH_INTERVAL_S = 2.0
#: How often housekeeping (retention, integrity cache) runs.
MAINTENANCE_INTERVAL_S = 60.0

#: ``DeviceEstimate.unavailable_reason`` for a negative consumer transition
#: (an OFF step) that has no honest current power level: the signed delta stays
#: in the record and learning evidence, while the published estimate is UNKNOWN
#: with the non-negativity bound (HB §8.1 sign rules, HB §18).  A steady reading
#: or a positive transition replaces it with an estimated level.
NEGATIVE_TRANSITION_REASON = "negative_transition_published_as_unknown"


def _filter_new_removals(
    changes: Sequence[Any], active_refs: set[str] | None, confirmed_ids: set[str]
) -> tuple[Any, ...]:
    """Drop reader-removal proposals that are already confirmed or off-graph.

    Item 188: a removed reader stays in ``_reader_last_seen`` with an old stamp,
    so the detector kept re-emitting it every cycle.  A removal is only new when
    its event is not already confirmed and the reader is still referenced by
    the active topology/mapping (``active_refs=None`` means the graph is
    unavailable and only the confirmation check applies).
    """
    out: list[Any] = []
    for change in changes:
        if str(getattr(change.kind, "value", change.kind)) != "reader_removal":
            out.append(change)
            continue
        event_id = f"evt-inferred-reader_removal-{change.subject}"
        if event_id in confirmed_ids or f"{event_id}:confirmed" in confirmed_ids:
            continue
        if active_refs is not None and change.subject not in active_refs:
            continue
        out.append(change)
    return tuple(out)


def filter_excluded_from_window(window: Any, excluded: Mapping[str, str]) -> tuple[Any, dict[str, str]]:
    """Drop excluded readers from a coerced window, returning (window, excluded).

    Pure: neither reads a clock nor mutates its inputs.  ``excluded`` maps a
    reader id to the reason it was excluded (from
    :func:`wattmosaic_engine.quality.engine.excluded_readers`).  Only readers
    actually present in the window are reported as dropped; the rest are stale
    topology entries and are ignored here.
    """
    # CoercedWindow exposes ``readings``; the aligner's AlignedWindow (used by
    # the legacy loop) exposes ``channels``.  Support both so the one-line hook
    # works in production and in the pure unit test.
    key = "readings" if hasattr(window, "readings") else "channels"
    readings = dict(getattr(window, key, {}) or {})
    dropped = {reader: reason for reader, reason in excluded.items() if reader in readings}
    if not dropped:
        return window, {}
    for reader in dropped:
        readings.pop(reader, None)
    return replace(window, **{key: readings}), dropped


def stale_sources_from_quality(report: DataQualityReport | None) -> list[str]:
    """Present excluded readers as ``reader: reason`` strings.

    These become the ``stale_sources`` entries an excluded reader is reported
    under (HB §6.1 / AT-17): a silent or bad reader appears with the concrete
    reason, never as a fabricated ``0 W`` estimate.
    """
    stale: list[str] = []
    seen: set[str] = set()
    for reader, reason in excluded_readers(report).items():
        if reader in seen:
            continue
        seen.add(reader)
        text = str(reason).strip()
        prefix = f"{reader}:"
        while text.startswith(prefix):
            text = text[len(prefix):].strip()
        stale.append(f"{reader}: {text}" if text else str(reader))
    return stale


class _RevisionLookup:
    """S13 ``endpoint_revision_at`` rows as attribute objects for P1's normalizer."""

    def __init__(self, entities: Any) -> None:
        self._entities = entities

    def endpoint_revision_at(self, endpoint_id: str, at: datetime) -> Any:
        row = self._entities.endpoint_revision_at(endpoint_id, at)
        return None if row is None else SimpleNamespace(**dict(row))


class _EndpointResolver:
    """entity_id -> endpoint_id of an enabled measurement endpoint.

    Cached and refreshed at most every ``ttl_s`` (discovery adds endpoints after
    the HA source starts), and immediately on a miss once the TTL has passed.
    """

    def __init__(self, entities: Any, *, clock: Any, ttl_s: float = 30.0) -> None:
        self._entities = entities
        self._clock = clock
        self._ttl_s = float(ttl_s)
        self._by_entity: dict[str, str] = {}
        self._loaded_at: datetime | None = None

    def _refresh(self, now: datetime) -> None:
        mapping: dict[str, str] = {}
        for row in self._entities.endpoints(enabled_only=True):
            entity = row.get("entity_id")
            if entity:
                mapping[str(entity)] = str(row["endpoint_id"])
        self._by_entity = mapping
        self._loaded_at = now

    def __call__(self, entity_id: str) -> str | None:
        now = self._clock()
        stale = self._loaded_at is None or (now - self._loaded_at).total_seconds() >= self._ttl_s
        if stale or (entity_id not in self._by_entity and self._loaded_at is None):
            self._refresh(now)
        return self._by_entity.get(entity_id)


def _aware_at(value: Any) -> datetime:
    """Comparable datetime for a factor interval bound (naive is UTC)."""
    moment = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment


def _scale_values(values: Any, scale: float) -> list[Any]:
    """Scale one aligned reader's values, preserving absent (None and NaN)."""
    try:
        import numpy as np

        if isinstance(values, np.ndarray):
            return (values.astype(np.float64, copy=False) * scale).tolist()
    except Exception:  # noqa: BLE001 - optional fast path only
        pass
    return [None if v is None else float(v) * scale for v in values]


class RuntimeMixin:
    """Behaviour for one responsibility of :class:`EngineCore`."""

    async def start(self, *, start_loops: bool = True) -> None:
        """Start ingestion (and optionally the internal loops).

        ``_run_engine`` passes ``start_loops=False`` because the supervisor owns
        those loops so it can restart them.  Tests and ``--once`` use the default.
        """
        backend = None
        try:
            backend = load_inference_backend(self.config, self.db)
            self.inference_backend = backend
            self.inference_error = None
            # The adapter builds the model registry; share it with the core so
            # /models and model commands use the database.
            registry = getattr(backend, "registry", None)
            if registry is not None:
                self.model_registry = registry
            log.info("inference backend loaded: %s", type(backend).__name__)
            self._sync_learning_state(backend)
        except InferenceBackendUnavailable as exc:
            self.inference_error = str(exc)
            self.learning_active = False
            log.warning("running in degraded mode: %s", exc)

        # The three-loop runtime is the default.  Wire its services once so the
        # fast-loop callbacks and the event loop have typed providers, even when
        # the supervisor (not ``start``) owns the loop tasks.
        self._wire_v3_services()
        # Attach after wiring as well: services may already have been wired by a
        # harness or a previous start, so the worker/backend pairing is enforced
        # on every start rather than only on the first one.
        self._attach_learning_worker()
        # Before warm start and the HA source: a configured-off sensor must
        # never be warm-started, ingested or remembered.
        self._apply_disabled_sensors()
        # A restart resumes P2/P3 from the persisted reader-state blob.  This is
        # the only restart evidence at the production default
        # ``raw_capture_days: 0`` (ADR-0042, ADR-0048); it runs after the
        # disabled-sensor reconcile so a configured-off reader is never restored,
        # and before the ct_samples warm start so a re-offered backfill is
        # recognised as duplicate rather than counted twice.
        self._restore_reader_state()
        self._load_inference_status()
        self._warm_start_readers()
        await self.hasource.start(
            on_reading=self.on_reading,
            on_ha_event=self.on_ha_event,
        )
        # The first state snapshot arrives asynchronously from ``_prime()``;
        # waiting a bounded time here is what makes discovery see real entities
        # instead of an empty cache on a genuine fresh install.
        had_endpoints = self._has_endpoints()
        await self.bootstrap_topology(wait_connected_s=TOPOLOGY_BOOTSTRAP_WAIT_S)
        # Discovery may have created endpoints the list also matches.
        self._apply_disabled_sensors()
        # dev.50: if HA renamed power entities since discovery, rebind the
        # stored endpoint entity ids.  When endpoints already existed bootstrap
        # skipped its wait, so wait for the first connection here (bounded).
        try:
            await self.reconcile_endpoint_entities(
                wait_connected_s=TOPOLOGY_BOOTSTRAP_WAIT_S if had_endpoints else 0.0
            )
        except Exception:  # noqa: BLE001 - reconciliation must not stop startup
            log.exception("endpoint entity reconciliation failed")
        # A rebound entity may change which endpoints the disabled list matches.
        self._apply_disabled_sensors()
        # dev.56: a renamed HA state entity leaves its device's load_state link
        # stale, so every live toggle arrives unlinked.  Reconcile conservatively
        # after endpoint reconciliation (the same first-connection wait applies).
        try:
            await self.reconcile_load_state_links(
                wait_connected_s=TOPOLOGY_BOOTSTRAP_WAIT_S if had_endpoints else 0.0
            )
        except Exception:  # noqa: BLE001 - reconciliation must not stop startup
            log.exception("load_state link reconciliation failed")
        # dev.63 item 406: an in-force auto_placement edge that maps a light
        # fixture to a declared non-lighting CT is a class contradiction; retire
        # it append-only and promote a mapping version without it.  No-op when
        # none contradict, so a healthy install never churns versions.
        try:
            self.retire_implausible_auto_placement_edges(at=self._clock())
        except Exception:  # noqa: BLE001 - repair must not stop startup
            log.exception("implausible CT auto-placement repair failed")
        if start_loops:
            self._tasks = [
                asyncio.create_task(self._writer_loop(), name="wm-writer"),
                asyncio.create_task(self._quality_loop(), name="wm-quality"),
                asyncio.create_task(self._event_loop(), name="wm-event"),
                asyncio.create_task(self._steady_loop(), name="wm-steady"),
                asyncio.create_task(self._maintenance_loop(), name="wm-maintenance"),
                asyncio.create_task(self._self_heal_loop(), name="wm-self-heal"),
            ]

    async def stop(self) -> None:
        self._stopping = True
        self._stop_event.set()
        log.info("stopping engine components")
        try:
            await self.hasource.stop()
        except Exception:  # noqa: BLE001 - shutdown must complete
            log.exception("error stopping HA source")
        self.persist_queue.close()
        # Stop workers first so nothing else enqueues, then drain what is left.
        for task in self._tasks:
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        try:
            await asyncio.wait_for(self._drain_persist_queue(), timeout=10.0)
        except TimeoutError:
            log.warning("persistence queue did not drain within 10s")
        except Exception:  # noqa: BLE001 - shutdown must still complete
            log.exception("failed to drain the persistence queue during shutdown")
        # Persist whatever energy buckets / runs are still open so a restart does
        # not lose the tail of the current bucket.
        # Pause and drain the runtime-owned worker before closing the backend
        # and checkpointing, so an in-flight cycle finishes at a subject
        # boundary and no new cycle is scheduled during shutdown.  Shutdown
        # never wires services: an engine that never started has no worker.
        worker = getattr(self, "learning_worker", None)
        if worker is not None:
            try:
                pause_drain = getattr(worker, "pause_and_drain", None)
                if callable(pause_drain):
                    pause_drain()
                else:
                    pause = getattr(worker, "pause", None)
                    if callable(pause):
                        pause()
                    flush = getattr(worker, "flush", None)
                    if callable(flush):
                        flush(timeout=10.0)
            except Exception:  # noqa: BLE001 - shutdown must complete
                log.exception("failed to drain the learning worker on shutdown")
        close_backend = getattr(self.inference_backend, "close", None)
        if callable(close_backend):
            try:
                close_backend()
            except Exception:  # noqa: BLE001
                log.exception("failed to flush the inference backend on shutdown")
        engine = getattr(self, "grouping_engine", None)
        if engine is not None:
            try:
                # Write any grown group whose coalescing delay has not elapsed
                # yet, so shutdown never loses a revision the event loop saw.
                engine.flush_dirty(self._clock(), force=True)
            except Exception:  # noqa: BLE001 - shutdown must complete
                log.exception("failed to flush dirty event groups on shutdown")
        if self._t5_memory.readers():
            # The structural memory is saved every 30 min; keep the tail too.
            self._persist_structure_memory()
        # Keep the tail of P2/P3 as well: every sample is already ingested by
        # now, so the snapshot a restart resumes from is the newest one.  It is a
        # few KB per reader and one short transaction; a failure must not stop
        # shutdown.
        try:
            self._persist_reader_state_on_shutdown()
        except Exception:  # noqa: BLE001 - shutdown must complete
            log.debug("reader-state persist on shutdown failed", exc_info=True)
        try:
            self.db.checkpoint()
        except Exception:  # noqa: BLE001
            log.exception("database checkpoint failed")
        try:
            self.db.log_system_event("info", "lifecycle", "engine shutdown complete")
        except Exception:  # noqa: BLE001
            log.debug("shutdown system-event write failed", exc_info=True)
        self.latest_quality = self.latest_quality  # keep last value for diagnostics
        log.info("engine stopped")

    async def _drain_persist_queue(self) -> None:
        """Persist everything left in the queue, on the event-loop thread.

        Drain in bounded chunks and yield to the loop between them so shutdown
        stays responsive.
        """
        while True:
            batch: list[tuple[str, Any]] = []
            while len(batch) < SAMPLE_BATCH_SIZE:
                item = self.persist_queue.get_nowait()
                if item is None:
                    break
                batch.append(item)
            if not batch:
                return
            self._persist_batch(batch)
            await asyncio.sleep(0)

    async def _writer_loop(self) -> None:
        while not self._stopping:
            try:
                item = await asyncio.wait_for(self.persist_queue.get(), SAMPLE_FLUSH_INTERVAL_S)
            except TimeoutError:
                continue
            batch: list[tuple[str, Any]] = [] if item is None else [item]
            deadline = time.monotonic() + SAMPLE_FLUSH_INTERVAL_S
            while len(batch) < SAMPLE_BATCH_SIZE:
                nxt = self.persist_queue.get_nowait()
                if nxt is None:
                    break
                batch.append(nxt)
                if time.monotonic() > deadline:
                    break
            if batch:
                try:
                    self._persist_batch(batch)
                except Exception:  # noqa: BLE001 - one failed batch is not fatal
                    self.persistence_errors += 1
                    log.exception("failed to persist a batch of %d records", len(batch))

    def _persist_batch(self, batch: list[tuple[str, Any]]) -> None:
        """Persist one drained batch of P1 canonical readings (v2 sample schema)."""
        v3_readings: list[ReaderMeasurement] = [
            payload for kind, payload in batch if kind == "reading"
        ]
        if v3_readings:
            self.samples_persisted += self.db.repos.samples.insert_readings(v3_readings)

    def _ha_state_kind(self, entity_id: str) -> str | None:
        """Classify one declared entity from the HA source, or ``None``.

        ``None`` means no positive evidence either way (the source is not
        primed yet, or a test double carries no state classification), so the
        endpoint keeps the dev.49 semantics rather than being called absent.
        """
        source = getattr(self, "hasource", None)
        if source is None:
            return None
        getter = getattr(source, "entity_state_kind", None)
        if not callable(getter):
            return None
        try:
            kind = getter(entity_id)
        except Exception:  # noqa: BLE001 - classification is best effort
            return None
        return str(kind) if kind else None

    def _evaluate_quality(self) -> DataQualityReport:
        """Score every reader in :class:`ReaderStateStore` against its declaration.

        Since the HA cutover the source emits only :class:`ReaderMeasurement`
        (P1) into the store, not into the aligner's power buffers, so evaluating
        the aligner's window scored nothing: ``excluded_readers`` (D3) and the
        snapshot's ``stale_sources`` were computed from an empty report.  Build
        the quality window from the store's held/stale/missing state, sigma,
        cadence and quality flags instead.

        dev.51: an enabled endpoint that never produced a sample was absent from
        the window entirely.  Every enabled endpoint is now a channel, with the
        HA state kind (present/unavailable/unknown/absent) deciding the reason.
        """
        now = self._clock()
        window, health = reader_state_quality_inputs(
            self.reader_state,
            now,
            stale_after_s=self.config.stale_after_s,
        )
        endpoint_states: dict[str, str] = {}
        try:
            endpoints = self.db.repos.entities.endpoints(enabled_only=True)
            revisions = {
                str(row["endpoint_id"]): self.db.repos.entities.revisions(row["endpoint_id"])
                for row in endpoints
            }
            configs = channel_config_from_endpoints(
                {**row, "revisions": revisions.get(str(row["endpoint_id"]), [])}
                for row in endpoints
            )
        except Exception:  # noqa: BLE001 - quality must run without declarations
            endpoints = []
            configs = {}
        channels = dict(window.channels)
        health_map = dict(health)
        for row in endpoints:
            endpoint_id = str(row.get("endpoint_id") or "")
            if not endpoint_id or endpoint_id in channels:
                continue
            entity_id = row.get("entity_id")
            kind = self._ha_state_kind(str(entity_id)) if entity_id else None
            if kind is not None:
                # No HA evidence (None) keeps the dev.49 missing_sample reason.
                endpoint_states[endpoint_id] = "missing" if kind == "missing" else kind
            channels[endpoint_id] = AlignedChannel(
                channel=endpoint_id,
                value_w=None,
                age_seconds=None,
                quality=QualityStatus.MISSING.value,
                repeated=False,
                state_timestamp=None,
                received_at=None,
                entity_id=entity_id or endpoint_id,
            )
            health_map[endpoint_id] = ChannelHealth(
                channel=endpoint_id,
                entity_id=entity_id or endpoint_id,
                missing=True,
                stale=True,
                quality=QualityStatus.MISSING.value,
            )
        coverage_window = replace(window, channels=channels)
        report = self.quality_engine.evaluate(
            coverage_window,
            health_map,
            channels=configs,
            reconciliation=self.latest_reconciliation,
            unavailable=self.hasource.unavailable_entities,
            energy_window=None,
            energy_health=None,
            endpoint_states=endpoint_states,
        )
        self._last_endpoint_coverage = self._endpoint_coverage(
            endpoints, report, channels
        )
        self.latest_quality = report
        return report

    def _endpoint_coverage(
        self,
        endpoints: Sequence[Any],
        report: DataQualityReport,
        channels: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Honest per-enabled-endpoint coverage summary for /quality and /diagnostics."""
        rows: dict[str, Mapping[str, Any]] = {}
        for row in endpoints:
            endpoint_id = str(row.get("endpoint_id") or "")
            if not endpoint_id:
                continue
            if "enabled" in row and not row.get("enabled"):
                continue
            rows[endpoint_id] = row
        with_sample = 0
        stale_count = 0
        missing_count = 0
        stale_entries: list[dict[str, Any]] = []
        missing_entries: list[dict[str, Any]] = []
        for endpoint_id in sorted(rows):
            entry = report.channels.get(endpoint_id) or {}
            value = entry.get("value_w") if isinstance(entry, Mapping) else None
            status = str(entry.get("status") or "missing") if isinstance(entry, Mapping) else "missing"
            fresh_raw = entry.get("fresh") if isinstance(entry, Mapping) else None
            # dev.53 E6: "current reading" means the channel is good AND fresh,
            # exactly what /quality reports.  A stale held value (fresh false)
            # is not a current reading; it is counted under stale, never hidden
            # inside with_current_reading.
            is_fresh = bool(fresh_raw) if fresh_raw is not None else status == "good"
            row = rows[endpoint_id]
            if value is not None and status == "good" and is_fresh:
                with_sample += 1
                continue
            issues = entry.get("issues") if isinstance(entry, Mapping) else None
            if value is not None and status != "missing":
                stale_count += 1
                stale_reason = "stale_sample"
                if isinstance(issues, (list, tuple)):
                    for line in issues:
                        text = str(line)
                        for code in ("stale_sample", "age_high", "repeated_sample", "timestamp_skew"):
                            if code in text:
                                stale_reason = code
                                break
                stale_entries.append(
                    {
                        "endpoint_id": endpoint_id,
                        "display_name": row.get("display_name") or endpoint_id,
                        "status": status,
                        "reason": stale_reason,
                        "age_seconds": (
                            entry.get("age_seconds") if isinstance(entry, Mapping) else None
                        ),
                    }
                )
                continue
            missing_count += 1
            reason = "missing_sample"
            if isinstance(issues, (list, tuple)):
                for line in issues:
                    text = str(line)
                    for code in ("sensor_missing", "sensor_unavailable", "sensor_unknown", "missing_sample"):
                        if code in text:
                            reason = code
                            break
            missing_entries.append(
                {
                    "endpoint_id": endpoint_id,
                    "display_name": row.get("display_name") or endpoint_id,
                    "reason": reason,
                }
            )
        return {
            "enabled": len(rows),
            "with_current_reading": with_sample,
            "stale": stale_count,
            "missing_count": missing_count,
            "stale_or_missing": stale_count + missing_count,
            "stale_endpoints": stale_entries,
            "missing": missing_entries,
        }

    async def _quality_loop(self) -> None:
        while not self._stopping:
            try:
                self._evaluate_quality()
                self.last_successful_processing_at = self._clock()
            except Exception:  # noqa: BLE001
                log.exception("data quality evaluation failed")
            try:
                # P5 coalesces re-persisting a growing group so a dense group is
                # not re-serialised on every join (quadratic).  That bounded
                # delay needs a clock-driven flush independent of the steady
                # loop's slower heartbeat, or a grown group can trail disk by up
                # to ``persist_max_interval_s``.
                engine = getattr(self, "grouping_engine", None)
                if engine is not None:
                    engine.flush_dirty(self._clock())
            except Exception:  # noqa: BLE001 - group flush must not stop quality
                log.exception("dirty event-group flush failed")
            try:
                await asyncio.wait_for(
                    self._stop_event.wait(), max(1.0, self.config.quality_interval_s)
                )
                return
            except TimeoutError:
                continue

    def _sync_learning_state(self, backend: Any) -> None:
        """Seed the backend/worker switch from the configured state.

        The runtime owns the worker; the backend owns the boolean *switch*
        (``learning_active``) and reads the attached runtime worker for its
        status.  With no backend the degraded engine reports learning off.  A
        missing backend switch falls back to the runtime's config-seeded value,
        and a worker is never created here -- that is ``_wire_v3_services``'s
        job, which then attaches it.
        """
        if backend is None:
            self.learning_active = False
            return
        active = bool(getattr(self, "learning_active", False))
        # Set the switch directly rather than routing through
        # ``set_learning_active``: startup sync must not itself schedule a drain
        # (only an explicit resume command does that).
        if hasattr(backend, "learning_active"):
            backend.learning_active = active

    def _attach_learning_worker(self) -> None:
        """Attach the runtime-owned worker to the loaded backend (idempotent).

        Also applies the configured/paused switch to the worker's scheduling
        gate and syncs the backend switch, so a backend loaded before or after
        ``_wire_v3_services`` observes the same single worker and state.
        """
        backend = self.inference_backend
        worker = getattr(self, "learning_worker", None)
        if backend is not None:
            attach = getattr(backend, "attach_learning_worker", None)
            if callable(attach) and worker is not None:
                attach(worker)
            elif worker is not None:
                with contextlib.suppress(Exception):
                    backend.learning_worker = worker
            if hasattr(backend, "learning_accounting"):
                with contextlib.suppress(Exception):
                    backend.learning_accounting = getattr(
                        self, "learning_accounting", None
                    )
        if worker is not None:
            active = bool(getattr(self, "learning_active", False))
            if not active:
                # A fresh worker's gate is already open; only closing it is
                # needed at wiring time.  Re-opening is an explicit resume
                # command, because resume may dispatch a pending drain.
                pause = getattr(worker, "pause", None)
                if callable(pause):
                    pause()
        if backend is not None and hasattr(backend, "learning_active"):
            backend.learning_active = bool(getattr(self, "learning_active", False))

    # ------------------------------------------------------------------ #
    # Three-loop runtime (P6, HB §5): the only runtime.
    # ------------------------------------------------------------------ #

    def init_three_loop_state(self) -> None:
        """Allocate the v3 runtime state once, on :class:`EngineCore`.

        Called from ``EngineCore.__init__`` so every mixin shares it.  No here
        reads a clock or a database; the version service, snapshot assembler
        and executors are created lazily in :meth:`_wire_v3_services` when the
        engine actually starts (so a transport-only core stays cheap).
        """
        cfg = self.config
        self.three_loop_enabled = True
        self.groups_ready: BoundedQueue[EventGroup] = BoundedQueue(cfg.event_queue_max)
        self.reader_state = ReaderStateStore(
            stale_after_s=cfg.stale_after_s,
            missing_after_s=max(cfg.stale_after_s * 5.0, 600.0),
            clock=self._clock,
        )
        self.candidate_ring = CandidateRing()
        # P3's steps, bounded by age *and* count per reader, with the quality
        # flags and clock skew of the reading that produced each one.  P5's
        # cadence-aware matching and T5's step anchor both read it; the legacy
        # ``_t5_steps`` deque below is a view kept for its existing callers.
        self.step_journal = StepJournal(
            max_age_s=cfg.step_journal_max_age_s,
            max_count=cfg.step_journal_max_count,
            clock=self._clock,
        )
        #: The claims/window seam P5 holds (``None`` when cadence-aware matching
        #: is configured off); built in ``_wire_v3_services``.
        self.step_matcher: StepMatcher | None = None
        #: Metadata of the reading the detector is currently processing, so the
        #: P3 callback can journal the step with that reading's own flags and
        #: skew (the detector's event carries neither).
        self._step_reading: ReaderMeasurement | None = None
        #: Whether the reading now being processed arrived late (observed behind
        #: the reader's newest sample): its step takes the late-data path.
        self._step_reading_late = False
        # Recent P3 step instants per reader, for T5's step-anchored parent
        # measurement (bounded: a few dozen steps per reader).
        self._t5_steps: dict[str, deque[tuple[str | None, datetime, datetime, float]]] = {}
        # P3: the monitor-applied factor registry is built once and rebuilt only
        # when the factor table's signature changes (an append).  Scaling a
        # child's step delta by 1/multiplier lets a x2 child match parents that
        # move r / 2.  Engine-applied factors are absent (P1 removed them).
        # The registry always covers every CT: see ``_factor_registry_for_fold``.
        self._factor_registry: Any | None = None
        self._factor_signature: tuple[int, int] | None = None
        # E3 §1: level-containment series cached alongside the aligned series.
        # Child buckets are divided by the monitor-applied factor in force at
        # that bucket's time; parents are used as-is.  Rebuilt only when the
        # aligned series object changes, so the per-view analysis stays cached.
        self._t5_containment: Mapping[str, Any] | None = None
        self._t5_containment_source: Mapping[str, Any] | None = None
        self._t5_containment_registry: Any | None = None
        self._t5_containment_children: frozenset[str] = frozenset()
        # E4 §1-2: chance-corrected pair analysis, computed once per aligned
        # rebuild and cached on the series object.  ``_t5_pairs_source`` is the
        # exact series object the analysis was built from, so a different series
        # (a new rebuild) triggers one fresh analysis; every fold between rebuilds
        # reuses the very same PairAnalysis object and its cached per-pair stats.
        self._t5_pairs: Any | None = None
        self._t5_pairs_source: Mapping[str, Any] | None = None
        self._t5_pairs_edges: tuple[tuple[str, str, str, str], ...] = ()
        # Last sample per 30 s bucket per reader over a week, the input of T5's
        # aligned absolute series (topology linking v2, design §5 T5).  The P2
        # ring only covers minutes; this is O(1) per sample, bounded, compact
        # and persisted (``_T5_MEMORY_KEY``), so structural evidence -- a 240 V
        # load that runs 3 % of the week, a busy feed's regression -- outlives
        # both the old 6 h window and a restart.
        from ..electrical.topology_memory import StructureMemory

        self._t5_memory = StructureMemory()
        # WM_DISABLED_SENSORS: reconciled at startup (_apply_disabled_sensors).
        self.disabled_sensors = DisabledSensors()
        # ADR-0044: declared companion quantities (V/I/PF) live in their own
        # bounded store, never in the power-reading path.  Bound to the HA
        # source in ``_bind_ha_ingestion``; filled by the replay tool directly.
        self.companion_store: Any | None = None
        self._t5_memory_saved_at: datetime | None = None
        self._t5_aligned: Mapping[str, Any] | None = None
        self._t5_aligned_at: datetime | None = None
        # E6 §6: co-sampling is tracked cheaply from sample timestamps in the
        # fast path (a bounded ring per reader) and refreshed only at aligned
        # rebuilds.  ``_t5_cosampled`` holds unordered reader pairs.
        from ..electrical.sync_evidence import PulseRing, SampleStampRing

        self._sample_stamps: dict[str, SampleStampRing] = {}
        self._pulse_rings: dict[str, PulseRing] = {}
        self._t5_cosampled: frozenset[frozenset[str]] = frozenset()
        # E6 §3: cached current report per aligned rebuild (no companion, no report).
        self._t5_current_aligned: Any | None = None
        self._t5_current_cached: Any | None = None
        # Edge-health writes are throttled (at most one per _T5_HEALTH_EVERY_S).
        self._t5_health_saved_at: datetime | None = None
        self._t5_health_dirty = False
        self.change_detector = ChangeDetector(self.reader_state, self._on_reading_event)
        self.window_collector = WindowCollector(
            self.reader_state,
            topology_version_id="topo-0",
            sink=self._persist_evidence_batch,
        )
        self.unknown_prior = UnknownPriorModel(penalty_scale=cfg.unknown_penalty_scale)
        self.match_store = MatchStore()
        self.record_store = EventRecordStore()
        # Facade providers / lazily built v3 services (T2/T3/D1/L1/M2/D4).
        self.version_service: VersionService | None = None
        self.model_registry_v3: Registry | None = None
        self.matrix_updater: MatrixUpdater | None = None
        self.matrix_reconciler: Any | None = None
        self.snapshot_assembler: SnapshotAssembler | None = None
        self.background_executor: BackgroundExecutor | None = None
        self.inference_executor: ThreadPoolExecutor | None = None
        self.learning_worker: Any | None = None
        #: L4 intake accounting: one counter per evaluated observation, keyed by
        #: the gate's rejection reason.  Owned by the runtime (the only place an
        #: observation is evaluated) and read by the backend's learning status.
        self.learning_accounting = LearningAccounting()
        self.grouping_engine: GroupingEngine | None = None
        # Topological self-healing (T5/T7) — built in _wire_v3_services.  The
        # inference view is the durable per-pair evidence ledger; the workflow
        # turns inferred configuration changes into promoted versions and
        # requests L7 reconciliation on promotion.  All writes run on the single
        # background executor, guarded by this lock (single-writer rule).
        self.topology_inference: Any | None = None
        self.configuration_workflow: Any | None = None
        self.reconciler: Any | None = None
        self._ledger_lock = threading.Lock()
        # Serializes steady/event publication with the active-triple refresh of
        # direct readings (item 189): background refresh jobs and the inference
        # executor share one snapshot/record/matrix chain.
        self._publish_lock = threading.RLock()
        self._association_history: dict[str, deque[str]] = {}
        self._recent_step_deltas: dict[str, tuple[datetime, float]] = {}
        self._reader_last_seen: dict[str, datetime] = {}
        self.late_evidence_count = 0
        self.last_promotion: dict[str, Any] | None = None
        self.v3_snapshot_published_at: datetime | None = None
        # Metrics (observable, never guessed).
        self.loop_lag_s: dict[str, float] = {"fast": 0.0, "event": 0.0, "background": 0.0}
        self.stage_latency_s: dict[str, float] = {}
        self.groups_dropped = 0
        #: Revisions superseded by a newer revision of the same group before
        #: inference (event-loop coalescing).  Observable, never guessed.
        self.groups_superseded = 0
        #: HA event ids this process has already written to ``ha_events_v3``.
        #: A published group re-offers every event it holds on every publish, so
        #: without this memo each successive publish re-inserted the whole group
        #: (160 977 ``INSERT OR IGNORE`` calls over a 300 s peak run).  Bounded,
        #: and cleared when ``Database.reset()`` replaces the rows it describes.
        self._persisted_ha_event_ids: set[str] = set()
        self._persisted_ha_event_generation = 0
        self.infer_group_calls = 0
        #: Ready deliveries skipped because the group's content and lifecycle
        #: were already inferred and published.
        self.groups_unchanged_skipped = 0
        self._inferred_fingerprint: dict[str, tuple[Any, ...]] = {}
        self.infer_steady_calls = 0
        self.heartbeats = 0
        self._last_steady_at: dict[str, datetime] = {}
        self._last_direct_w: dict[str, float] = {}
        #: Readers ever published as exclusive measured endpoints (dev.68).
        #: Bounded by the declared endpoint count; lets the short wake check
        #: skip non-exclusive circuit CTs (which keep the 3σ gate) and keeps a
        #: just-retracted reader eligible to republish its next reading.
        self._ever_exclusive_readers: set[str] = set()
        #: Groups I4 published as GROUP_IDENTIFIABLE (history-backed): group id
        #: -> member subject ids.  The steady pass measures an exclusive
        #: group's sum from its reader (DEC-22 established structure).
        self._established_groups: dict[str, tuple[str, ...]] = {}
        self._group_off_level: dict[str, float] = {}
        #: Latest T3 residual point per reader (steady and event publishes).
        self._latest_residuals: dict[str, ReaderResidualPoint] = {}
        self._persisted_residual_keys: dict[str, tuple[Any, ...]] = {}
        self.last_model_set_change: dict[str, Any] | None = None
        self._last_heartbeat_wall = time.monotonic()

    def _grouping_link_resolver(
        self, entity_id: str, at: datetime
    ) -> tuple[tuple[str, str], ...]:
        """P5 relevance view: the HA entity's linked subjects as of ``at``.

        Mirrors :meth:`_ha_subjects` (DEC-08): ``ha_entity_links`` is the only
        entity<->subject relation.  A read failure degrades to no links (the
        old all-readers candidate set), never to a dropped HA event.
        """
        entities = getattr(getattr(self.db, "repos", None), "entities", None)
        if entities is None:
            return ()
        try:
            links = entities.links_for_entity(entity_id, at)
        except Exception:  # noqa: BLE001 - a link read must not kill grouping
            log.debug("grouping entity link lookup failed", exc_info=True)
            return ()
        return tuple(
            dict.fromkeys(
                (str(link.get("target_kind") or "device"), str(link["target_id"]))
                for link in links
                if link.get("target_id")
            )
        )

    def _refresh_step_matching(self) -> None:
        """(Re)build the P3 step journal and the P5 cadence-aware matcher.

        Both are derived from the *effective* configuration, so a caller that
        adjusts ``EngineConfig`` after construction (the deterministic harness
        does) gets the values it asked for.  The journal is rebuilt, so this
        must only run before ingestion starts.  ``lag_matching_enabled=False``
        leaves P5 on its fixed temporal rule (``step_matcher=None``) while the
        journal still records steps for T5's step anchor.
        """
        cfg = self.config
        self.step_journal = StepJournal(
            max_age_s=cfg.step_journal_max_age_s,
            max_count=cfg.step_journal_max_count,
            clock=self._clock,
        )
        self.step_matcher = self._build_step_matcher()
        if self.grouping_engine is not None:
            self.grouping_engine.step_matcher = self.step_matcher

    def _build_step_matcher(self) -> StepMatcher | None:
        """The matcher P5 uses, or ``None`` when cadence-aware matching is off."""
        cfg = self.config
        if not getattr(cfg, "lag_matching_enabled", True):
            return None
        detector = self.change_detector.config
        return StepMatcher(
            self.step_journal,
            cadence=self.reader_state.cadence,
            config=cfg.lag_window_config(),
            confirm_s=detector.confirm_s,
            confirm_samples=detector.confirm_samples,
            response_delay_s=cfg.response_delay_s,
            default_cadence_s=cfg.default_sample_interval_s,
        )

    def _wire_v3_services(self) -> None:
        """Build the real v3 services from the injected DB/clock (idempotent)."""
        if self.version_service is not None:
            # Services already exist; still make sure the runtime-owned worker
            # is attached to whichever backend is loaded now.
            self._attach_learning_worker()
            return
        db = self.db
        self._bind_ha_ingestion()
        # One M2 store shared by D1 (a configuration event marks its cells
        # SUSPECTED_CHANGE) and the matrix updater (which publishes them).
        matrix_store = self._live_matrix_store()
        self.version_service = VersionService(
            topology_repo=db.repos.topology_v3,
            mapping_repo=db.repos.mapping,
            clock=self._clock,
            model_set_id="mset-live",
            matrix_store=matrix_store,
        )
        # dev.69 item 460: every topology version pins the facts (edges,
        # placements, health, leg index, pair detail) it was created with.
        from ..versioning.topology_pin import bind_snapshot_provider

        bind_snapshot_provider(
            self.version_service, self._topology_snapshot_provider
        )
        self.model_registry_v3 = Registry(
            DatabaseModelRepository(db), clock=self._clock
        )
        self.model_registry_v3.refresh()
        # The triple's model set is the registry's live, content-derived id
        # (persisted through the append-only model event log, so a restart on
        # the same DB reports the same id).  An activation, rollback or L6
        # promotion advances it for every later snapshot, record and matrix cell.
        registry = self.model_registry_v3
        self.version_service.bind_model_set(
            lambda: str(registry.model_set_id), registry.model_set_id_at
        )
        registry.add_listener(self._on_model_set_changed)
        # One D1 change-listener: every topology/mapping activation (declared
        # configuration events, T7 self-heal, user pin/reject/declare, rollback)
        # refreshes the triple new event groups are stamped with and reconciles
        # the matrix store the runtime publishes (HB §17 step 10).  Both run off
        # the asyncio loop via the single background executor.
        self.version_service.add_listener(self._on_versions_changed)
        from ..mapping.reconcile import Reconciler as MatrixReconciler

        self.matrix_reconciler = MatrixReconciler(
            matrix_store, self.version_service, clock=self._clock
        )
        self.matrix_updater = MatrixUpdater(
            store=matrix_store,
            versions=self.version_service,
            clock=self._clock,
        )
        self.snapshot_assembler = SnapshotAssembler(
            db.repos.inference,
            self._clock,
            stored_estimates=self._confirmed_stored_estimates,
        )
        # Dev.44 E2: on restart the assembler started with ``_current=None``,
        # so the first publish dropped every pre-restart estimate even though
        # S17 still held the snapshot and S16 held the confirmed record.  Load
        # the persisted snapshot on wire; a read failure degrades to an empty
        # base, never a crash loop.
        try:
            self.snapshot_assembler.load_latest()
        except Exception:  # noqa: BLE001 - optional snapshot restore
            log.exception("restoring the persisted v3 snapshot failed")
        self.background_executor = BackgroundExecutor(
            max_chunk_s=2.0, now=time.monotonic
        )
        self.inference_executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="wm-inference"
        )
        # L6 learner on the one background executor (DEC-37); re-derives its
        # dirty set from S18 on start so a restart loses no confirmed evidence.
        from ..learning.worker import LearningWorker

        self.learning_worker = LearningWorker(
            db.repos.learning,
            registry=self.model_registry_v3,
            executor=self.background_executor,
            clock=self._clock,
        )
        self.learning_worker.start()
        # Seed the worker's scheduling gate and attach it to the backend in one
        # place, so the configured state (``learning_enabled``) and any command
        # pause/resume agree across backend, runtime and diagnostics.
        self._attach_learning_worker()

        # Match/history/evidence sinks are the S16 repositories.
        evidence = db.repos.evidence
        self._refresh_step_matching()
        current = self.version_service.current()
        self.grouping_engine = GroupingEngine(
            versions=current,
            repository=evidence,
            topology=self.version_service.topology_view(current.topology_version_id),
            mapping=self.version_service.mapping_view(current.mapping_version_id),
            link_resolver=self._grouping_link_resolver,
            ring=self.candidate_ring,
            persist_ha_event=self._persist_ha_event,
            on_ready=self.on_group_ready,
            on_revised=self.on_group_ready,
            on_ha_group=self.on_ha_group,
            step_matcher=self.step_matcher,
            finalize_evidence=self._finalize_group_evidence,
        )
        self._wire_self_healing()
        # Composition only: every D1 topology/mapping promotion now fires the
        # T7 detectors + L7 reconciliation hook (except the in-ledger promotion,
        # which calls the hook directly to avoid a double fire).
        self.bind_promotion_hooks()

    def _stored_inferred_edges(
        self, skip: set[str]
    ) -> tuple[list[Any], dict[tuple[str, str, str], frozenset[str]]]:
        """Inferred T5 edges persisted outside the active version, to resume from.

        The ledger used to be seeded only from the active version, so every
        restart discarded all accumulated discovery evidence and suggestions
        took hours to rebuild.  Cause ids are not stored, only their count, so
        each edge gets that many placeholder causes: ``independent_causes``
        stays correct and new events still add to it.
        """
        from ..contracts import TopologyEdgeV3
        from .topology_api import _edge_row

        edges: list[Any] = []
        causes: dict[tuple[str, str, str], frozenset[str]] = {}
        try:
            rows = self.db.repos.topology_v3.edges()
        except Exception:  # noqa: BLE001 - resuming is best effort
            return edges, causes
        for row in rows:
            if str(row.get("declared_by")) != "inference":
                continue
            try:
                edge = TopologyEdgeV3(**_edge_row(row))
            except Exception:  # noqa: BLE001 - one bad row must not block startup
                continue
            lifecycle = str(getattr(edge.lifecycle, "value", edge.lifecycle))
            if lifecycle in ("rejected", "retired"):
                continue
            # Causes are restored for *every* inferred edge, including those the
            # active version already seeds: without them the first fold
            # recomputed a version edge's lifecycle with zero independent causes
            # and demoted every CONFIRMED/PROVISIONAL edge to CANDIDATE.
            relation = str(getattr(edge.relation, "value", edge.relation))
            key = (edge.source_endpoint_id, edge.target_endpoint_id, relation)
            count = int(getattr(edge.evidence, "independent_causes", 0) or 0)
            causes[key] = frozenset(f"restored::{edge.edge_id}::{i}" for i in range(count))
            if edge.edge_id not in skip:
                edges.append(edge)
        if edges:
            log.info("topology ledger resumed with %d stored inferred edges", len(edges))
        return edges, causes

    def _wire_self_healing(self) -> None:
        """Build T5's ledger view, T7's workflow and the L7 reconciler.

        All dependencies are the real components composed from the injected DB
        and clock; no ``runtime.fakes`` import.  Ledger consolidation runs as a
        background job (:meth:`_fold_group_ledger`), the workflow's ``reconcile``
        sink enqueues :meth:`_run_reconciliation` on the same executor, and the
        promotion hook (:meth:`_on_version_promoted`) fires the detectors again.
        """
        from ..electrical.topology_inference import TopologyInferenceView
        from ..learning.reconciliation import Reconciler
        from ..versioning.workflow import ConfigurationWorkflow

        versions = self.version_service
        if versions is None:  # pragma: no cover - wired before this point
            return
        # Seed the ledger with the currently active topology edges so inference
        # continues from the persisted evidence rather than from an empty view.
        triple = versions.current()
        topo_view = versions.topology_view(triple.topology_version_id)
        seed_edges = list(getattr(topo_view, "edges", lambda: ())())
        stored, causes = self._stored_inferred_edges({e.edge_id for e in seed_edges})
        self.topology_inference = TopologyInferenceView(
            edges=tuple(seed_edges + stored),
            clock=self._clock,
            versions=versions,
            require_direction=True,
            causes_by_edge=causes,
            health=self._load_edge_health(),
        )
        self._load_structure_memory()
        self.reconciler = Reconciler(
            operator=self._build_reconciliation_operator(),
            model_sets={versions.current().model_set_id: self.model_registry_v3},
            residual=self.unknown_prior,
            history=EvidenceHistory(self.db.repos.evidence),
            matches=self.match_store,
            clock=self._clock,
        )
        self.configuration_workflow = ConfigurationWorkflow(
            versions,
            clock=self._clock,
            reconcile=self._enqueue_reconciliation,
            audit=self._audit_configuration,
        )

    def rebind_version_service(self, versions: Any) -> None:
        """Re-point the v3 services at a different D1 service (composition only).

        A replay harness seeds HB §17 topology/mapping into its own in-memory D1
        service; rebinding is the honest way to give the *real* T5/T7/M2 runtime
        that seeded service.  This rebuilds every collaborator that captured the
        old service and re-seeds the topology ledger from its declared edges, so
        the background detector, ledger fold and reconciliation all operate on
        the same authoritative D1 view.  No topology/mapping decision is made
        here: the edges come from D1's declared seed.
        """
        previous = self.version_service
        if previous is not None and previous is not versions:
            remove = getattr(previous, "remove_listener", None)
            if callable(remove):
                remove(self._on_versions_changed)
        self.version_service = versions
        from ..versioning.topology_pin import bind_snapshot_provider

        bind_snapshot_provider(versions, self._topology_snapshot_provider)
        add = getattr(versions, "add_listener", None)
        if callable(add):
            add(self._on_versions_changed)
        self._wire_self_healing()
        if self.matrix_updater is not None:
            from ..mapping.reconcile import Reconciler as MatrixReconciler
            from ..mapping.updater import MatrixUpdater

            # One M2 store: when the D1 service marks cells on a configuration
            # event, it must mark the cells the runtime actually publishes.
            store = getattr(versions, "matrix_store", None)
            if store is None:
                store = self._live_matrix_store()
            self.matrix_updater = MatrixUpdater(
                store=store,
                versions=versions,
                clock=self._clock,
            )
            # The matrix reconciler must point at the rebound service and the
            # same shared store so promotions reconcile the cells /matrix reads.
            self.matrix_reconciler = MatrixReconciler(
                store, versions, clock=self._clock
            )
        # Rebind promotion hooks to the new service (the old wrapper flag lives
        # on the replaced object, so hooks are installed fresh).
        self.bind_promotion_hooks()
        self._refresh_grouping_versions()

    def _build_reconciliation_operator(self) -> Any:
        """A time-scoped H for the current triple, used by L7 reconciliation."""
        from ..electrical.operator import build_observation_operator

        versions = self.version_service
        assert versions is not None
        triple = versions.current()
        at = self._clock()
        topo_view = versions.topology_view(triple.topology_version_id)
        map_view = versions.mapping_view(triple.mapping_version_id)
        # Collect readers from the mapping view's subjects.  An empty view yields
        # an empty (but valid and honest) operator — never a fabricated row.
        reader_ids: set[str] = set()
        subjects: set[tuple[str, str]] = set()
        subjects_getter = getattr(map_view, "subjects", None)
        if callable(subjects_getter):
            for subject in subjects_getter():
                mapped = map_view.most_specific_reader(subject)
                if mapped is not None:
                    reader_ids.add(mapped)
                    subjects.add(subject)
        if not reader_ids:
            for reader in self.reader_state.readers():
                reader_ids.add(reader)
        return build_observation_operator(
            topo_view, map_view, None, tuple(sorted(reader_ids)), tuple(sorted(subjects)), at
        )

    def _live_matrix_store(self) -> Any:
        """MatrixStore bound to the S15 mapping repository for durable cells."""
        from ..mapping.store import MatrixStore

        try:
            return MatrixStore(repo=self.db.repos.mapping, clock=self._clock)
        except Exception:  # noqa: BLE001 - a stub DB has no mapping repository
            return MatrixStore(clock=self._clock)

    def _persist_evidence_batch(self, batch: Sequence[Any]) -> None:
        """P4 → S16 sink: persist event evidence through the DB seam.

        Z8: one live row per ``(measurement event, reader)``.  An open window
        revises that row in place (``upsert_evidence``), closing marks it FINAL
        (``finalize_evidence``), and only a late-data revision appends a new row
        with ``supersedes_evidence_id`` set and the predecessor's samples thinned
        so the window payload is never duplicated.  The contract record itself
        never gains a metadata field.
        """
        from ..realtime.windows import (  # noqa: PLC0415 - local to keep runtime import light
            OP_FINALIZE,
            OP_SUPERSEDE,
        )

        repository = self.db.repos.evidence
        for item in batch:
            evidence = getattr(item, "evidence", item)
            op = getattr(item, "op", "insert")
            try:
                if op == OP_FINALIZE:
                    repository.finalize_evidence(evidence)
                elif op == OP_SUPERSEDE:
                    supersedes = getattr(item, "supersedes", None)
                    repository.put_evidence(
                        evidence, supersedes_evidence_id=supersedes
                    )
                    clear_id = getattr(item, "metadata", {}).get("clear_samples_of")
                    if clear_id is not None:
                        repository.clear_evidence_samples(clear_id)
                else:  # open/revise (and any legacy bare record)
                    repository.upsert_evidence(evidence)
            except Exception:  # noqa: BLE001 - evidence bookkeeping must not stop ingestion
                log.debug("evidence write skipped", exc_info=True)

    def _persist_ha_event(self, event: HAEvent) -> None:
        """S16 sink for one emitted HA event (linked or not; DEC-17 amended).

        Writes directly to ``ha_events_v3`` through the single-writer DB seam.
        The fast loop calls this before grouping; P5 and the publish path
        re-offer events as an idempotent batched safety net, so a new event
        costs one short transaction (~0.04 ms) and a repeat costs nothing.
        """
        self._persist_ha_events((event,))

    def _persist_ha_events(self, events: Sequence[HAEvent]) -> None:
        """Persist several HA events in one transaction, skipping known ids.

        ``_persist_group_evidence`` publishes every HA event a group holds on
        every publish, and a dense group holds thousands -- almost all of them
        already stored.  One ``INSERT OR IGNORE`` per event in its own implicit
        transaction is what made that the single largest cost of a peak run
        (measured 0.039 ms per call, 160 977 calls over a 300 s run).

        Two changes keep the behaviour and drop the cost:

        * a bounded set of event ids this process has already written, so a
          repeat publish is free, and
        * one ``INSERT OR IGNORE`` per *unseen* event inside a single
          transaction, so the first publish of a dense group pays one commit
          instead of one per row.

        ``INSERT OR IGNORE`` still arbitrates on the primary key, so an id
        remembered from a database that has since been reset (or pruned) is
        re-inserted: the memo is dropped on ``Database.reset()`` and it never
        suppresses a write the schema would have accepted.
        """
        db = self.db
        reset_generation = int(getattr(db, "_reset_generation", 0))
        if reset_generation != self._persisted_ha_event_generation:
            # The rows this memo describes were deleted with the old database.
            # This check must come *before* the filtering below: when every
            # offered id is already memoised, filtering first would make
            # ``pending`` empty and return without noticing the reset, so a
            # reset install would never re-persist its evidence.
            self._persisted_ha_event_ids.clear()
            self._persisted_ha_event_generation = reset_generation
        pending = [
            event
            for event in events
            if event.event_id not in self._persisted_ha_event_ids
        ]
        if not pending:
            return
        try:
            with db._lock:  # noqa: SLF001 - storage seam, single writer
                conn = db._conn  # noqa: SLF001 - storage seam
                conn.execute("BEGIN IMMEDIATE")
                try:
                    conn.executemany(
                        """INSERT OR IGNORE INTO ha_events_v3(
                            event_id, entity_id, observed_at, received_at, from_state, to_state,
                            attributes_delta_json, context_id, context_parent_id, context_user_id,
                            linked)
                        VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                        [
                            (
                                event.event_id,
                                event.entity_id,
                                event.observed_at.isoformat(),
                                event.received_at.isoformat(),
                                event.from_state,
                                event.to_state,
                                json.dumps(event.attributes_delta, default=str),
                                event.context_id,
                                event.context_parent_id,
                                event.context_user_id,
                                int(event.linked),
                            )
                            for event in pending
                        ],
                    )
                    conn.execute("COMMIT")
                except BaseException:
                    conn.execute("ROLLBACK")
                    raise
        except Exception:  # noqa: BLE001 - an evidence write must not kill ingestion
            log.exception("failed to persist group-member HA events")
            return
        # Only a committed write is remembered, so a failed transaction is
        # retried by the next publish instead of being silently skipped.
        memo = self._persisted_ha_event_ids
        if len(memo) >= self._PERSISTED_HA_EVENTS_MAX:
            memo.clear()
        memo.update(event.event_id for event in pending)

    # -- fast loop --------------------------------------------------------- #

    def _journal_step(self, event: MeasurementEvent, evidence_id: str | None) -> None:
        """Record one P3 step in the bounded journal (never raises).

        The detector's event carries no quality metadata, so the sample P3
        actually decided on supplies its own flags and clock skew: the reader's
        sample at ``onset_hi`` (a settling reversal is dated from its fall, not
        from the emit instant), falling back to the reading the fast loop is
        processing.  A step journalled with neither is still recorded, just
        without them.
        """
        journal = getattr(self, "step_journal", None)
        if journal is None or event.delta_w is None:
            return
        flags: tuple[Any, ...] = ()
        received_at: datetime | None = None
        observed_at: datetime | None = None
        sample = None
        try:
            sample = self.reader_state.sample_at(event.reader_id, event.onset_hi)
        except Exception:  # noqa: BLE001 - metadata is best effort
            sample = None
        reading = getattr(self, "_step_reading", None)
        if sample is not None:
            flags = tuple(sample.quality_flags)
            received_at = sample.received_at
            observed_at = sample.observed_at
        elif reading is not None and reading.reader_id == event.reader_id:
            flags = tuple(reading.quality_flags)
            received_at = reading.received_at
            observed_at = reading.observed_at
        skew_s = 0.0
        if observed_at is not None and received_at is not None:
            skew_s = reading_skew_s(
                observed_at=observed_at,
                received_at=received_at,
                flags=flags,
                budget_s=self.config.lag_window_skew_budget_s,
            )
        try:
            journal.record(
                reader_id=event.reader_id,
                onset_lo=event.onset_lo,
                onset_hi=event.onset_hi,
                delta_w=event.delta_w,
                sigma_w=event.sigma_w,
                evidence_id=evidence_id,
                quality_flags=flags,
                received_at=received_at,
                skew_s=skew_s,
                event=event,
            )
        except Exception:  # noqa: BLE001 - journaling must not break ingestion
            log.exception("P3 step journaling failed")

    def _on_reading_event(self, event: MeasurementEvent) -> None:
        """P3 step callback (inline, O(1)): feed P4 windows and P5 groups."""
        at = self._clock()
        self._time_stage("detect", at)
        self._record_association_from_step(event)
        evidence_id: str | None = None
        topology_version_id: str | None = None
        if self.version_service is not None:
            try:
                topology_version_id = self.version_service.current().topology_version_id
            except Exception:  # noqa: BLE001 - degrade to collector default
                topology_version_id = None
        try:
            window = self.window_collector.on_detected(
                event, at=at, topology_version_id=topology_version_id
            )
            if window is not None:
                # P5's sub-event and reader delta must cite the evidence row P4
                # actually wrote; without it ``on_provisional`` never finds the
                # group and the delta's evidence ref resolves to nothing.
                evidence_id = window.evidence.evidence_id
        except Exception:  # noqa: BLE001 - never let bookkeeping break ingestion
            log.exception("event window open failed")
        self._journal_step(event, evidence_id)
        if event.delta_w is not None:
            steps = self._t5_steps.get(event.reader_id)
            if steps is None:
                steps = self._t5_steps[event.reader_id] = deque(maxlen=self._T5_STEPS_KEPT)
            steps.append((evidence_id, event.onset_lo, event.onset_hi, float(event.delta_w)))
        if self.grouping_engine is not None:
            try:
                self._offer_step_to_grouping(event, now=at, evidence_id=evidence_id)
            except Exception:  # noqa: BLE001
                log.exception("event group formation failed")

    def _offer_step_to_grouping(
        self,
        event: MeasurementEvent,
        *,
        now: datetime,
        evidence_id: str | None,
    ) -> Any:
        """Hand one P3 step to P5, taking the late-data path when it is late.

        A step from a reading that arrived behind the reader's newest sample is
        a late sub-event (AT-18): it may only attach to a *closed* group as a
        new immutable revision, never grow one in place.  When no closed group
        is inside its window the step is still offered normally, so it is never
        silently dropped.
        """
        engine = self.grouping_engine
        if engine is None:
            return None
        late = bool(getattr(self, "_step_reading_late", False))
        if late:
            revised = engine.on_late_reader_step(event, now=now, evidence_id=evidence_id)
            if revised is not None:
                return revised
        elif event.delta_w is not None:
            adopted = self._maybe_adopt_clean_single_toggle_placement(
                event, now=now, evidence_id=evidence_id
            )
            if adopted is not None:
                return adopted
        return engine.on_reader_step(event, now=now, evidence_id=evidence_id)

    def _maybe_adopt_clean_single_toggle_placement(
        self,
        event: MeasurementEvent,
        *,
        now: datetime,
        evidence_id: str | None,
    ) -> EventGroup | None:
        """Runtime auto-placement for one clean unmapped single-light toggle.

        A linked but unmapped device toggled alone (exactly one behavioural HA
        state change in its open group) whose step lands on a unique
        non-main, non-owned branch CT is placed as a CANDIDATE
        ``auto_placement`` mapping edge without waiting for the manual
        discover/apply switch.  The promotion closes the in-flight group under
        the old mapping triple (Z7), so a fresh group is formed from the same
        HA change and this step under the promoted triple and adopted by P5,
        letting the existing clean-single-candidate inference path publish a
        numeric estimate.

        Refuses everything ambiguous: non-branch readers, excluded/owned rows,
        multi-light scenes, concurrent behavioral changes, binary_sensor
        running-state toggles, existing non-auto edges, multiple branch readers
        stepping, sign clashes, and missing links.  Returns the adopted group
        when it placed and re-grouped;
        otherwise ``None`` so normal grouping runs unchanged.
        """
        engine = self.grouping_engine
        versions = self.version_service
        delta = event.delta_w
        sigma = event.sigma_w
        if not bool(getattr(getattr(self, "config", None), "auto_placement", False)):
            # auto_placement is opt-in (docs/configuration.md, dev.44 F2): a
            # stored false must prevent runtime candidate placement just like
            # the manual discover/apply path.
            return None
        if (
            engine is None
            or versions is None
            or delta is None
            or sigma is None
            or sigma <= 0.0
            or abs(delta) <= 1e-9
        ):
            return None
        from ..disaggregation.auto_placement import (  # noqa: PLC0415
            ROLE_BRANCH,
            Placement,
            PlacementPlan,
            reader_roles,
        )
        from ..inference.orchestrator import (  # noqa: PLC0415
            _clean_transition_direction,
            _is_behavioural_ha_change,
        )

        reader = str(event.reader_id)
        endpoints = self._matrix_endpoints()
        roles = reader_roles(endpoints)
        if roles.get(reader) != ROLE_BRANCH:
            return None
        if reader in self._excluded_readers():
            return None
        for endpoint in endpoints:
            if str(getattr(endpoint, "endpoint_id", "")) != reader:
                continue
            status = str(
                getattr(
                    getattr(endpoint, "scope_status", None),
                    "value",
                    getattr(endpoint, "scope_status", None),
                )
            )
            if getattr(endpoint, "scope_subject_id", None) and status == "confirmed":
                # A confirmed single-subject declaration owns this row.
                return None

        matcher = getattr(engine, "step_matcher", None)
        candidates: list[tuple[EventGroup, tuple[HAEvent, ...], HAEvent]] = []
        for group, ha_events in engine.open_ha_groups():
            if any(
                str(getattr(sub.kind, "value", sub.kind)) == "plug_step"
                for sub in group.sub_events
            ):
                continue
            if len(ha_events) != 1:
                # Dev.44 F2: a clean single toggle has exactly one HA event.
                # Companion attribute/automation events (the live map-364
                # trigger held two on->on automation attribute events) make
                # the group noisy and must never earn a placement.
                continue
            if any(
                str(getattr(sub.kind, "value", sub.kind)) not in ("ha_state", "reader_step")
                for sub in group.sub_events
            ):
                # Attribute-only companion sub-events (e.g. automation churn)
                # are ambiguity context, not a clean single toggle.
                continue
            behavioural = [
                ha
                for ha in ha_events
                if bool(getattr(ha, "linked", False)) and _is_behavioural_ha_change(ha)
            ]
            if len(behavioural) != 1:
                continue
            ha = behavioural[0]
            # A lone binary_sensor toggle is a running-state sensor, not a
            # switching load, and never earns an auto_placement candidate edge
            # (dev.42 item 239).  Concurrent binary_sensor changes still block
            # through the behavioural-count gate above.
            if str(getattr(ha, "entity_id", "") or "").strip().lower().split(".", 1)[0] == "binary_sensor":
                continue
            if matcher is not None:
                window = matcher.window_for(reader, ha.observed_at)
                if not window.contains(event.onset_lo, event.onset_hi):
                    continue
            else:
                spread = abs((event.onset_lo - ha.observed_at).total_seconds())
                if spread > float(engine.config.context_max_spread_s):
                    continue
            candidates.append((group, ha_events, ha))
        if len(candidates) != 1:
            return None
        _group, ha_events, ha = candidates[0]
        direction = _clean_transition_direction(ha)
        if direction is None:
            return None
        if direction > 0 and delta <= 0.0:
            return None
        if direction < 0 and delta >= 0.0:
            return None

        # The toggling light must be the only branch row that stepped in this
        # window; a shared step on two branch rows is ambiguous and unplaced.
        if matcher is not None:
            branch_readers = [
                endpoint_id
                for endpoint_id, role in roles.items()
                if role == ROLE_BRANCH and endpoint_id not in self._excluded_readers()
            ]
            stepped = matcher.candidates_by_reader(ha.observed_at, branch_readers)
            if list(stepped) != [reader]:
                return None
            # Dev.44 F2: per-reader cadence windows can hide a noisy burst of
            # co-temporal branch steps (the live map-364 trigger had six reader
            # deltas within a few seconds, several on branch rows).  A clean
            # single toggle has no other branch reader stepping near the same
            # onset, regardless of whether that step falls inside its own
            # cadence-aware lag window.
            own_onset = min(
                (
                    entry.onset_lo
                    for entry in matcher.journal.entries(reader)
                    if entry.event is event
                    or entry.event_id == event.event_id
                    or (evidence_id is not None and entry.evidence_id == evidence_id)
                ),
                default=event.onset_lo,
            )
            tolerance = float(getattr(engine.config, "tolerance_s", 5.0))
            for other in branch_readers:
                if other == reader:
                    continue
                for entry in matcher.journal.entries(other):
                    delta_s = abs((entry.onset_lo - own_onset).total_seconds())
                    if delta_s <= tolerance:
                        # A branch peer stepping co-temporally (within the
                        # physical simultaneity tolerance) makes it ambiguous.
                        return None
            own_found = matcher.candidates_for(reader, ha.observed_at)
            if not any(
                candidate.entry.event is event
                or candidate.entry.event_id == event.event_id
                or (evidence_id is not None and candidate.entry.evidence_id == evidence_id)
                for candidate in own_found
            ):
                return None

        entities = getattr(getattr(self.db, "repos", None), "entities", None)
        if entities is None:
            return None
        try:
            links = entities.links_for_entity(ha.entity_id, ha.observed_at)
        except Exception:  # noqa: BLE001 - a link read must not kill placement
            return None
        subjects = tuple(
            dict.fromkeys(
                (str(link.get("target_kind") or "device"), str(link["target_id"]))
                for link in links
                if link.get("target_id")
            )
        )
        if len(subjects) != 1:
            return None
        subject_kind, subject_id = subjects[0]
        if subject_kind != "device":
            return None
        try:
            device_row = entities.get_device(subject_id)
        except Exception:  # noqa: BLE001
            return None
        if not device_row or device_row.get("retired_at") is not None:
            return None

        # Dev.63 item 406: a ``light.*`` fixture is never auto-placed onto a
        # declared non-lighting CT row (the same class rule the manual planner
        # applies).  The guard runs before any edge/version write so a refusal
        # leaves no candidate edge and no mapping bump.  Absent/blank labels or
        # a broken metadata read leave the old placement behaviour unchanged.
        from ..electrical.ct_class import (  # noqa: PLC0415
            class_contradiction_for_mapping,
            is_light_fixture,
            subject_is_light_fixture,
        )

        try:
            reader_labels = {
                str(getattr(endpoint, "endpoint_id", "")): getattr(
                    endpoint, "display_name", None
                )
                for endpoint in endpoints
            }
            links_getter = getattr(entities, "links", None)
            entity_links = list(links_getter()) if callable(links_getter) else []
        except Exception:  # noqa: BLE001 - metadata failure preserves old behaviour
            reader_labels = {}
            entity_links = []
        is_light_subject = is_light_fixture(ha.entity_id) or subject_is_light_fixture(
            subject_kind, subject_id, entity_links
        )
        if (
            class_contradiction_for_mapping(
                subject_id=subject_id,
                reader_id=reader,
                is_light_subject=is_light_subject,
                reader_labels=reader_labels,
            )
            is not None
        ):
            return None

        current = versions.current()
        mapping = versions.mapping_view(current.mapping_version_id)
        hidden = {"retired", "rejected"}
        in_force = [
            edge
            for edge in mapping.edges()
            if str(getattr(edge, "subject_kind", "")) == subject_kind
            and str(getattr(edge, "subject_id", "")) == subject_id
            and getattr(edge, "valid_until", None) is None
            and str(getattr(getattr(edge, "lifecycle", None), "value", getattr(edge, "lifecycle", None)))
            not in hidden
        ]
        if any(
            str(getattr(edge, "declared_by", None)) != "auto_placement"
            for edge in in_force
        ):
            # A user/confirmed edge always wins; never overwrite or duplicate.
            return None
        if any(str(getattr(edge, "endpoint_id", "")) == reader for edge in in_force):
            # Already placed on this row: normal grouping suffices.
            return None

        placement = Placement(
            device_id=subject_id,
            entity_id=ha.entity_id,
            reader_id=reader,
            on_w=abs(float(delta)),
            evidence=(
                f"clean single toggle of {ha.entity_id} on branch reader {reader} "
                f"({float(delta):+.3f} W)",
            ),
            name=str(device_row.get("name") or subject_id),
        )
        plan = PlacementPlan(accepted=(placement,))
        version_id = self._apply_auto_placement_mapping(
            versions,
            plan,
            at=now,
            only_subject=(subject_kind, subject_id),
        )
        if version_id is None:
            return None
        return engine.adopt_preformed(
            ha_events=ha_events,
            steps=[(event, evidence_id)],
            now=now,
        )

    async def on_reading(self, reading: ReaderMeasurement) -> None:
        """Fast-loop entry for a canonical P1 reading (P1 → P2 → P3 → P4/P5).

        No DB reads here: the persist queue owns the write.  The whole path is
        O(1) per sample so ~30 HA events/s cannot starve ``/healthz``.
        """
        started = time.monotonic()
        self.samples_ingested += 1
        try:
            at = reading.observed_at
            # P4 late sample / D5 supersession: a reading whose observed time is
            # behind a closed FINAL window creates a new immutable revision with
            # ``supersedes`` set.  Detect this before the ring update so a
            # backfill is still recognised after the window has closed.
            last_seen = self._reader_last_seen.get(reading.reader_id)
            is_late = last_seen is not None and at < last_seen
            self._reader_last_seen[reading.reader_id] = (
                at if last_seen is None else max(last_seen, at)
            )
            self.reader_state.add(reading)
            self._t5_record(reading.reader_id, at, reading.active_power_w, reading.received_at)
            # E6 §6: O(1) fast-path bookkeeping for co-sampling and pulses.  Both
            # rings are bounded and never raise; the fold consumes them later.
            self._track_sync_sample(reading.reader_id, at, reading.active_power_w)
            # ADR-0044: keep power beside companions for the hourly factor job.
            # Only readers with declared companions are tracked (O(1) check), so
            # the fast path is unchanged for every other reader.
            store = getattr(self, "companion_store", None)
            if store is not None and reading.active_power_w is not None:
                with contextlib.suppress(Exception):  # bookkeeping never breaks ingestion
                    store.record_power(reading.reader_id, reading.active_power_w, at)
            # ADR-0042: persistence is a debug option.  With capture off (the
            # default) the HA recorder is the production history, so skip the
            # write entirely -- one cheap attribute read on the O(1) fast path.
            if self.config.raw_capture_days > 0:
                self.persist_queue.put_nowait(("reading", reading))
            if is_late:
                revised = self.window_collector.on_late_sample(
                    reading.reader_id, at, reading.active_power_w
                )
                if revised is not None:
                    # A late sub-event also attaches to its P5 group as a REVISED
                    # revision; P4's sink already persisted the supersession link.
                    self.late_evidence_count += 1
            # The detector's own event carries no quality metadata, so the
            # reading in flight is published to the P3 callback: the step is
            # journalled with this reading's flags, skew and receive time, and
            # a late reading's step takes the late-data path.
            self._step_reading = reading
            self._step_reading_late = is_late
            try:
                self.change_detector.process(reading.reader_id, at)
            finally:
                self._step_reading = None
                self._step_reading_late = False
            # The first post-sample makes an open window PROVISIONAL and a
            # matching group ready for inference.
            evidence = self.window_collector.on_sample(
                reading.reader_id, at, reading.active_power_w
            )
            if evidence is not None and self.grouping_engine is not None:
                self.grouping_engine.on_provisional(evidence)
        except Exception:  # noqa: BLE001 - fast loop must never propagate
            log.exception("fast-loop sample handling failed")
        finally:
            self._record_latency("fast", (time.monotonic() - started) * 1000.0)

    def on_group_ready(self, group: EventGroup) -> None:
        """P5 ready/revised callback: enqueue for the event loop (drop-oldest).

        Every ready/revised group (CONFIRMED or later) also schedules a T5 ledger
        fold on the background executor.  Keeping the fold off the event loop is
        what preserves the O(1) fast path while still folding each group's reader
        deltas into the durable per-pair evidence ledger.

        When several revisions of the same group are queued, the event loop
        coalesces them at drain time and infers only the newest (see
        :meth:`_coalesce_ready_groups`).  Superseded revisions are counted in
        ``groups_superseded``; the newest revision of any group is never dropped.
        """
        # One slot per group: a group re-delivered while it still waits (it
        # grew, or changed lifecycle) replaces its queued value in place.  The
        # event loop infers the live value anyway, so a second slot only
        # flooded the queue and pushed unrelated groups out (drop-oldest).
        accepted, replaced = self.groups_ready.put_or_replace(group, _group_key)
        if replaced:
            self.groups_superseded += 1
        elif not accepted:
            self.groups_dropped += 1
            log.warning("event group queue full; dropped the oldest group")
        if group.status == EventGroupStatus.CONFIRMED:
            # T5 folds FINAL groups only.  P5 first hands a group over at
            # MATCHING with only its first reader delta, and the ledger
            # deduplicates by group id, so folding that early delivery claimed
            # the id and discarded every later co-step: no pair ever gained
            # support and discovery never proposed an edge (design §5).
            self._schedule_topology_ledger(group)

    def _coalesce_ready_groups(self, seed: EventGroup | None = None) -> list[EventGroup]:
        """Drain the ready queue, returning one group per id: the newest revision.

        P5 re-delivers a group each time a co-temporal reader joins it, so a
        growing group can queue many revisions of the same ``group_id``.  Inferring
        every one is wasted work: only the newest revision covers every sub-event,
        and it is the one whose result is finally published.  This keeps the
        newest revision of *every* group (never drops a group entirely), preserves
        first-seen ordering between distinct groups, and counts the superseded
        revisions.  Ordering within a group is by revision, so the retained value
        is always the greatest revision seen.
        """
        queued = self.groups_ready.drain()
        newest: dict[str, EventGroup] = {}
        order: list[str] = []
        if seed is not None:
            newest[seed.group_id] = seed
            order.append(seed.group_id)
        for group in queued:
            if group is None:  # the shutdown sentinel
                continue
            group_id = group.group_id
            prior = newest.get(group_id)
            if prior is None:
                newest[group_id] = group
                order.append(group_id)
            elif group.revision >= prior.revision:
                # Newer (or equal, later-arriving) revision supersedes the old.
                newest[group_id] = group
                self.groups_superseded += 1
            else:
                # An older revision queued after a newer one is itself dropped.
                self.groups_superseded += 1
        return [newest[group_id] for group_id in order]

    def _record_association_from_step(self, event: MeasurementEvent) -> None:
        """Feed the T7 relocation detector from P3 reader-step events (a feed only).

        For a *declared* single-subject endpoint (DEC-05: an S13 endpoint whose
        confirmed scope is ``single_subject``, see
        :meth:`_declared_single_subject_pairs`) that contains no other reader,
        each step is one observation.  The coincident circuit reader whose step
        amplitude matches the endpoint's step is the reader the subject matched
        on this event.  Recording that per-event pairing is reader-level
        bookkeeping; the detector alone decides whether it constitutes a move.
        A reader's name never makes it an endpoint.
        """
        reader = str(event.reader_id)
        delta = event.delta_w
        if delta is None:
            return
        onset = event.onset_hi
        # Store every step: a coincident circuit step is the other half of the
        # endpoint's observation.  Only declared-endpoint steps add history.
        self._recent_step_deltas[reader] = (onset, delta)
        declared_endpoints = {pair[0] for pair in self._declared_single_subject_pairs()}
        if reader not in declared_endpoints or reader in self._parent_readers():
            return
        # One observation per ON transition (a toggle cycle): OFF transients
        # are the same event's return, not an independent match observation.
        if delta <= 1.0:
            return
        parents = self._parent_readers()
        # Pairing window: two readers' onsets for one physical step differ by
        # their reporting cadence plus any reader clock skew.  A reading older
        # than ``stale_after_s`` is no longer current evidence for any reader
        # (P2), so a step farther apart than that cannot be the same physical
        # event observed on both; amplitude agreement below still rules out
        # unrelated loads inside the window.  Configurable, not a scenario value.
        window_s = float(self.config.stale_after_s)
        candidates: list[tuple[float, str]] = []
        for other, (stamp, other_delta) in self._recent_step_deltas.items():
            if other == reader or other in parents:
                continue
            if abs((stamp - onset).total_seconds()) > window_s:
                continue
            if abs(other_delta) <= 1.0:
                continue
            candidates.append((abs(abs(other_delta) - abs(delta)), other))
        if candidates:
            matched = min(candidates)[1]
            # Keep a six-observation window ending at the most recent *reader
            # change*: when the matched reader differs from the last one, start
            # a fresh window ``[old, new]``.  This is how a "vanished on A,
            # appeared on B over >= 5 events" history is accumulated; the
            # detector still decides whether it is a relocation.
            key = f"{ENDPOINT_SUBJECT_PREFIX}{reader}"
            history = self._association_history.get(key)
            if history is None:
                history = deque(maxlen=6)
                self._association_history[key] = history
            if history and history[-1] != matched:
                old_reader = history[-1]
                history.clear()
                history.append(old_reader)  # the reader the subject left
            # Once the window holds one old reader followed by five identical
            # new-reader observations, the detector has all the evidence the
            # design §5 rule asks for; further identical observations add no
            # information and would only slide the transition out of the window.
            if len(history) == 6 and len(set(history)) == 2 and history[-1] == matched:
                return
            history.append(matched)

    def _root_readers(self, versions: Any) -> tuple[str, ...]:
        """The active topology's root reader(s) for ``versions`` (HB §12.1).

        One shared definition with the panel placement tree (item 219): start
        from the structural roots (:func:`topology_root_readers`) and drop a
        reader the active placement hierarchy draws as a child of another
        reader (``parent`` or ``both_legs``) or a disabled sensor.  The
        placement overlay matches ``SnapshotMixin.panel_tree`` exactly, so
        Overview, Matrix and the snapshot reconciliation agree on which meters
        make up the whole-home mains.  ``()`` when there is no version service
        or the topology has no root; the snapshot then publishes
        ``main_w``/``residual_w`` as ``None``.
        """
        from ..electrical.topology_placement import (
            apply_user_placements,
            exclude_readers,
            root_readers_with_placements,
        )

        service = self.version_service
        topology_version_id = getattr(versions, "topology_version_id", None)
        if service is None or topology_version_id is None:
            return ()
        try:
            view = service.topology_view(topology_version_id)
        except Exception:  # noqa: BLE001 - unknown version: no roots
            return ()
        # dev.69 item 460: a pinned version owns its structural edges; never
        # read the mutable edge table for a version that pinned them.
        try:
            from ..versioning.topology_pin import (
                edges_from_snapshot,
                snapshot_from_repo,
            )

            repo = getattr(getattr(getattr(self, "db", None), "repos", None), "topology_v3", None)
            pinned = snapshot_from_repo(repo, topology_version_id)
            if pinned is not None:
                view = SimpleNamespace(edges=lambda _p=pinned: tuple(edges_from_snapshot(_p)))
        except Exception:  # noqa: BLE001 - degraded: use the service's view
            pass
        disabled = frozenset(
            getattr(getattr(self, "disabled_sensors", None), "endpoint_ids", frozenset())
        )
        ledger = getattr(self, "topology_inference", None)
        report = getattr(ledger, "placements", None) if ledger is not None else None
        if report is not None:
            from .topology_api import placement_report_for

            pinned_report = placement_report_for(self)
            if pinned_report is not None:
                report = pinned_report
            try:
                from ..contracts import TopologyEdgeV3
                from .topology_api import _contains_rows, _edge_row

                db = getattr(self, "db", None)
                if db is not None:
                    report = apply_user_placements(
                        report,
                        [
                            TopologyEdgeV3(**_edge_row(row))
                            for row in _contains_rows(db)
                        ],
                    )
            except Exception:  # noqa: BLE001 - degraded read, keep the ledger report
                log.debug("user placement overlay unavailable for root readers", exc_info=True)
            report = exclude_readers(report, disabled)
        return root_readers_with_placements(
            view, report, disabled=disabled
        )

    def _reader_residual_points(
        self, result: JointInferenceResult, held: Mapping[str, Any], at: datetime
    ) -> list[ReaderResidualPoint]:
        """The latest per-reader residual points for the snapshot (T3, HB §12.1).

        ``R_r = Y_r − Σ_c β·Y_c − Σ_i H_ri·P̂_i`` for every reader of the
        result's topology (roots, parents and leaves alike), computed by the T3
        :class:`ReaderResidualEngine` over the full observation operator and
        the estimates the snapshot is about to publish (the published ones,
        overwritten by this result's).  Steady and event results both land
        here, so the points always reflect the latest publish.

        Only a ``held`` reading that passed the D3 quality gate is a value; a
        stale, missing or excluded reader has ``residual_w=None`` (HB §18), and
        so does any parent whose own reading is absent.
        """
        service = self.version_service
        versions = result.versions
        if service is None:
            return []
        try:
            topo_view = service.topology_view(versions.topology_version_id)
            map_view = service.mapping_view(versions.mapping_version_id)
        except Exception:  # noqa: BLE001 - unknown version: no residual claim
            return []
        readers: set[str] = {str(r) for r in held}
        for edge in topo_view.edges():
            readers.add(str(edge.source_endpoint_id))
            readers.add(str(edge.target_endpoint_id))
        reader_ids = tuple(sorted(readers))
        subjects: set[tuple[str, str]] = set()
        for reader in reader_ids:
            subjects.update((str(k), str(s)) for k, s in map_view.subjects_on(reader))
        operator = build_observation_operator(
            topo_view, map_view, None, reader_ids, tuple(sorted(subjects)), at
        )
        excluded = set(self._excluded_readers())
        usable = {
            str(reader): reading
            for reader, reading in held.items()
            if str(reader) not in excluded
            and str(getattr(reading, "state", "held")) == "held"
            and getattr(reading, "value", None) is not None
        }
        # The estimates the snapshot will publish: prior published ones, then
        # this result's overwrite the subjects/groups it names (D4's merge).
        base = self.snapshot_assembler.current if self.snapshot_assembler else None
        devices = {e.subject_id: e for e in (base.device_estimates if base else ())}
        devices.update({e.subject_id: e for e in result.device_estimates})
        groups = {g.group_id: g for g in (base.group_estimates if base else ())}
        groups.update({g.group_id: g for g in result.group_estimates})
        merged = result.model_copy(
            update={
                "device_estimates": [devices[k] for k in sorted(devices)],
                "group_estimates": [groups[k] for k in sorted(groups)],
            }
        )
        sigma = {reader: self.reader_state.sigma(reader) for reader in reader_ids}
        topology_version_id = str(versions.topology_version_id)
        # Dev.68: a directly measured exclusive reader's published surface never
        # carries a negative residual.  The signed residual engine stays signed
        # for non-exclusive/balance paths; only an exclusive reader (a plug or a
        # group whose sum it measures) clamps its stored/snapshot residual at
        # >= 0.0, and 0.0 when its published level is consistent.
        parents = {
            str(edge.source_endpoint_id)
            for edge in topo_view.edges()
            if str(getattr(edge.relation, "value", edge.relation)) == "contains"
        }
        exclusive_readers: set[str] = set()
        for reader in reader_ids:
            try:
                subjects_for_reader, _group_id = self._steady_target(
                    reader, map_view, parents
                )
            except Exception:  # noqa: BLE001 - classification failure: no clamp
                subjects_for_reader = ()
            if subjects_for_reader:
                exclusive_readers.add(reader)
        points = []
        for point in ReaderResidualEngine(noise_sigma_w=sigma).update(
            merged, usable, operator
        ):
            # Stamp the D1 topology version (the operator's id is a cache hash).
            updates: dict[str, Any] = {"topology_version_id": topology_version_id}
            if (
                point.reader_id in exclusive_readers
                and point.residual_w is not None
                and float(point.residual_w) < 0.0
            ):
                updates["residual_w"] = 0.0
            points.append(point.model_copy(update=updates))
        # Keep the latest point per reader under the current topology version;
        # a point computed under a superseded topology is no longer current.
        latest = {
            reader: point
            for reader, point in self._latest_residuals.items()
            if point.topology_version_id == topology_version_id
        }
        latest.update({point.reader_id: point for point in points})
        self._latest_residuals = latest
        self._persist_residual_points(points)
        return [latest[reader] for reader in sorted(latest)]

    def _persist_residual_points(self, points: Sequence[ReaderResidualPoint]) -> None:
        """Append live points to the S19 per-reader series (design §6).

        A reader's point is written only when its content changed since the
        last one written for that reader, so an unchanged re-publish adds no
        row (the same rule S17 applies to snapshots); the series is therefore
        a change-point series.  Two publishes at one instant upsert: the last
        interpretation of that instant wins (``ResidualRepository.upsert_points``).
        Retention follows the table's tier registration (``reader_residual_series``
        is L3 history and not age-pruned, like ``inference_snapshots``).
        """
        repo = getattr(getattr(self.db, "repos", None), "residual", None)
        upsert = getattr(repo, "upsert_points", None)
        if not callable(upsert):
            return
        changed: list[ReaderResidualPoint] = []
        keys: dict[str, tuple[Any, ...]] = {}
        for point in points:
            key = (
                point.residual_w, point.baseline_w, point.dynamic_w,
                point.noise_sigma_w, point.topology_version_id, str(point.basis),
            )
            if self._persisted_residual_keys.get(point.reader_id) != key:
                changed.append(point)
                keys[point.reader_id] = key
        if not changed:
            return
        try:
            upsert(changed)
        except Exception:  # noqa: BLE001 - persistence must not stop the publish
            log.exception("residual series write failed")
            return
        self._persisted_residual_keys.update(keys)

    def _on_model_set_changed(self, model_set_id: str) -> None:
        """L1 registry hook: an activation/rollback/promotion changed the set.

        The version service already reads the registry's id live; event groups
        formed from now on must carry the new triple too (they are stamped by
        the grouping engine), so records and matrix writes cite the new set.
        """
        self.last_model_set_change = {"model_set_id": model_set_id, "at": self._clock()}
        self._refresh_grouping_versions()
        # Design §L7: a model promotion triggers reconciliation, through the
        # same sink topology/mapping promotions use (_on_version_promoted).
        self._enqueue_reconciliation(
            {
                "reason": "model_promotion",
                "version_id": model_set_id,
                "at": self._clock().isoformat(),
            }
        )
        self._submit_measured_refresh()

    def _on_versions_changed(self, kind: str, version_id: str) -> None:
        """D1 hook: a topology or mapping version became active.

        Refresh the triple P5 stamps, then reconcile the matrix store the runtime
        publishes (HB §17 step 10).  Reconciliation diffs the stored versions and
        writes cell versions, so it is submitted to the single background
        executor, never run on the asyncio loop.  Also re-publish fresh direct
        readings under the active triple (item 189): a directly measured plug
        stays MEASURED and agrees across /devices, /matrix and the snapshot.
        """
        self._refresh_grouping_versions()
        if self.matrix_reconciler is not None:
            self.submit_background(
                self._run_matrix_reconcile, kind, version_id
            )
        self._submit_measured_refresh()

    def _submit_measured_refresh(self) -> None:
        """Submit a refresh of fresh direct readings under the active triple."""
        executor = self.background_executor
        if executor is None or getattr(executor, "_closed", False):
            return
        # A refresh only re-stamps an already-published direct reading with the
        # active triple.  With nothing published yet (e.g. the seeded
        # activation firing before the first steady pass) there is nothing to
        # refresh, and a queued job could otherwise observe a later clock and
        # publish a reading out from under the steady loop (item 189 race).
        if not self._last_direct_w:
            return
        try:
            executor.submit(self._refresh_measured_for_active_triple)
        except RuntimeError:
            # The executor closed between the check and submit (shutdown race).
            return

    def _refresh_measured_for_active_triple(self) -> int:
        """Re-publish fresh direct readings under the current version triple.

        A promotion changes topology/mapping/model-set provenance; a direct
        reading's value is still current, but its estimate, snapshot entry and
        matrix cell carry the old versions and neutralise.  Re-publish the held
        direct reading under the active triple so every read path agrees.
        """
        views = self._steady_views()
        if views is None:
            return 0
        now = self._clock()
        excluded = self._excluded_readers()
        refreshed = 0
        with self._publish_lock:
            # Only readers with a reading already published under an older
            # triple are refreshed; a reader never published by the steady loop
            # stays the steady loop's job (item 189 race).
            pending = [r for r in self._last_direct_w if r not in excluded]
            for reader in pending:
                reading = self.reader_state.held(reader, now)
                if reading.value is None or reading.state != "held" or reader in excluded:
                    continue
                subjects, group_id = self._steady_target(reader, views[2], views[3])
                if not subjects:
                    continue
                self._steady_publish(reader, reading, subjects, group_id, views, now)
                refreshed += 1
        return refreshed

    def _run_matrix_reconcile(self, kind: str, version_id: str) -> Any | None:
        """Background job: reconcile the live matrix after a version promotion."""
        reconciler = self.matrix_reconciler
        if reconciler is None:
            return None
        try:
            return reconciler.reconcile(f"{kind}_promotion")
        except Exception:  # noqa: BLE001 - best-effort background work
            log.exception("matrix reconciliation failed for %s %s", kind, version_id)
            return None

    def _refresh_grouping_versions(self) -> None:
        """Re-stamp P5 with the current triple (and topology view).

        Groups still open under an older triple are closed under that triple
        (Z7): a later step must not join them and be re-inferred with the
        superseded operator.  Groups formed from now on — and so their event
        records and matrix writes — carry the new triple.  A CONFIRMED close
        is re-delivered to the event loop through ``on_group_ready`` (the same
        path :meth:`tick_groups` uses) so its newest record carries the closed
        revision as confirmed/``window_closed`` and the learning gate sees it;
        without this the record stayed provisional/initial and the group could
        never train.  An UNRESOLVED close (e.g. a has-watts churn-only group)
        is re-delivered through P5's ``on_ha_group`` callback exactly once, so
        its newest record matches the closed revision, still under its own
        triple; every result published after the promotion cites the new one.
        """
        engine = self.grouping_engine
        service = self.version_service
        if engine is None or service is None:
            return
        try:
            triple = service.current()
            # A mapping-only promotion leaves the triple's topology/model ids
            # (or the whole triple) unchanged but replaces the relevance scope;
            # rebind must therefore also fire when the mapping view changed.
            mapping = service.mapping_view(triple.mapping_version_id)
            mapping_changed = mapping is not getattr(engine, "mapping", None)
            if triple == engine.versions and not mapping_changed:
                return
            closed = engine.rebind(
                triple,
                service.topology_view(triple.topology_version_id),
                now=self._clock(),
                mapping=mapping,
                link_resolver=self._grouping_link_resolver,
            )
            for group in closed:
                if group.status == EventGroupStatus.CONFIRMED:
                    # A rebind close is a CONFIRMED lifecycle transition like
                    # tick()'s; deliver it so inference appends the confirmed/
                    # window_closed record (and L6 learning can open).  An
                    # UNRESOLVED close is already delivered by rebind() through
                    # P5's on_ha_group; never deliver it a second time here.
                    self.on_group_ready(group)
        except Exception:  # noqa: BLE001 - a refresh must not undo a promotion
            log.exception("grouping version refresh failed")

    def _parent_readers(self) -> frozenset[str]:
        """Readers that are CONTAINS parents in the declared topology."""
        versions = self.version_service
        if versions is None:
            return frozenset()
        try:
            repo = getattr(versions, "_topo", None)
            rows = list(repo.edges()) if repo is not None else []
        except Exception:  # noqa: BLE001
            return frozenset()
        # Only STRUCTURAL structure makes a parent: T5 persists CANDIDATE and
        # PROVISIONAL suggestions to the same table, and a suggestion must not
        # silence a declared endpoint's association history.  Old stores used
        # "confirmed", which is the legacy spelling of "structural".
        return frozenset(
            str(row.get("source_endpoint_id", ""))
            for row in rows
            if isinstance(row, Mapping)
            and str(row.get("relation", "")) == "contains"
            and str(row.get("lifecycle", "structural")) in ("structural", "confirmed")
        )

    async def on_ha_event(self, event: HAEvent) -> None:
        """Fast-loop entry for a device-free HA event (P1 → P5).

        Every emitted event is persisted here, linked or not, before grouping
        gets a chance to defer it: the live light toggle's ON row was missing
        for >= 24 s and 58 of 1 775 emitted events never reached
        ``ha_events_v3`` at all, because persistence waited for a publish that
        an HA-only group (which closes UNRESOLVED) never performs.  The sink is
        idempotent and batched, so a re-offer costs nothing and a new event
        costs one short transaction (~0.04 ms measured); the candidate ring
        still holds the event for grouping and candidate generation.

        A storage failure is swallowed here and must not stop grouping: the
        group is formed and, if it becomes evidence, the publish path offers
        the events again.
        """
        self.events_ingested += 1
        try:
            self._persist_ha_event(event)
        except Exception:  # noqa: BLE001 - an evidence write must not kill ingestion
            log.exception("fast-loop HA event persistence failed")
        try:
            if self.grouping_engine is not None:
                self.grouping_engine.on_ha_event(event, now=event.observed_at)
        except Exception:  # noqa: BLE001 - fast loop must never propagate
            log.exception("fast-loop HA event handling failed")

    def on_ha_group(self, group: EventGroup) -> None:
        """P5 callback: an HA-only group needs an interpretation record.

        A group with no reader delta has nothing numeric to solve, but HB §18
        requires an explicit outcome (a null with justified bounds, or a group)
        rather than silence.  The live install's light toggle produced no
        ``event_inference_records`` row at all, so the toggle could never be
        attributed, reviewed or learned from.  The group is enqueued like any
        ready group; inference then publishes a record that carries no
        fabricated estimate.

        P5 fires this once at formation (and once more when an HA-only group
        closes UNRESOLVED, or closes on a version change), never per joining
        member, so a dense group cannot flood the ready queue.
        """
        self.on_group_ready(group)

    # -- event loop -------------------------------------------------------- #

    def _build_input_bundle(self, group: EventGroup) -> dict[str, Any] | None:
        """Assemble the immutable input bundle for one group, off the loop.

        Everything here is a read from the injected services; no wall clock and
        no async I/O.  The bundle is handed to ``infer_group`` in the single
        inference executor.
        """
        if self.version_service is None:
            return None
        # The queued group is the value P5 held when it was enqueued; nested
        # readers and the HA change may have joined since.  Infer the freshest
        # value of the *same* revision (or a newer one) so the result covers
        # every co-temporal reader delta, never only the first one.
        if self.grouping_engine is not None:
            live = self.grouping_engine.current(group.group_id)
            if live is not None and live.revision >= group.revision:
                group = live
        if self._inferred_fingerprint.get(group.group_id) == _inference_fingerprint(group):
            # Already inferred and published exactly this content and
            # lifecycle: re-inferring would only append a duplicate
            # interpretation.  Nothing new reaches the event loop.
            self.groups_unchanged_skipped += 1
            return None
        versions: VersionTriple = group.versions or self.version_service.current()
        at = group.opened_at
        topo_view = self.version_service.topology_view(versions.topology_version_id)
        map_view = self.version_service.mapping_view(versions.mapping_version_id)
        reader_ids = tuple(sorted({d.reader_id for d in group.reader_deltas}))
        # D3 quality gate: a bad/stale/missing reader never reaches inference.
        # The reason is already surfaced in ``stale_sources``; here the reader
        # is removed from the operator's rows so it contributes no estimate.
        excluded = self._excluded_readers()
        if excluded:
            reader_ids = tuple(r for r in reader_ids if r not in excluded)
        subject_set: set[tuple[str, str]] = set()
        for reader in reader_ids:
            subject_set.update(map_view.subjects_on(reader))
        subjects = tuple(sorted(subject_set))
        ha_events = self._bundle_ha_events(group)
        ha_subjects = self._ha_subjects(group)
        operator = build_observation_operator(
            topo_view, map_view, None, reader_ids, subjects, at
        )
        return {
            "group": group,
            "ha_subjects": ha_subjects,
            "ha_events": ha_events,
            "samples_by_reader": self._bundle_samples_by_reader(group),
            "reader_quality": self._bundle_reader_quality(),
            "declared_single_subject": self._declared_single_subject_pairs(),
            "operator": operator,
            "models": self.model_registry_v3,
            "residual": self.unknown_prior,
            "history": EvidenceHistory(self.db.repos.evidence),
            "matches": self.match_store,
            "versions": versions,
            "clock": self._clock,
        }

    def _bundle_ha_events(self, group: EventGroup) -> dict[str, HAEvent]:
        """The HA events behind a group's HA sub-events, keyed by event id.

        A sub-event references its HA event only by id; the transition and
        attribute delta live on the event itself.  Live entries in P5 carry
        them; for a group reconstructed from storage (or evicted from P5's
        bounded live set) the persisted ``ha_events_v3`` row is the fallback.
        """
        events: dict[str, HAEvent] = {}
        engine = self.grouping_engine
        if engine is not None:
            try:
                for event in engine.ha_events(group.group_id):
                    events[event.event_id] = event
            except Exception:  # noqa: BLE001 - a read failure must not kill inference
                log.debug("live HA event lookup failed", exc_info=True)
        for sub in group.sub_events:
            ref = getattr(sub, "ref", None)
            if getattr(ref, "kind", None) != "ha_event":
                continue
            event_id = str(ref.id)
            if event_id in events:
                continue
            try:
                event = self.ha_event_record(event_id)
            except Exception:  # noqa: BLE001 - provenance is best-effort
                event = None
            if event is not None:
                events[event_id] = event
        return events

    def _bundle_samples_by_reader(
        self, group: EventGroup
    ) -> dict[str, list[tuple[datetime, float | None]]]:
        """P4 event-window samples (pre and post) per reader of this group.

        The live :class:`WindowCollector` holds the pre-window ring samples and
        the post-onset samples; a window already finalized by a tick or by a
        previous publish keeps its post samples in the closed batch (and in
        S16), while the pre-window is recovered from P2's ring over the
        evidence window up to the group onset.  Samples are keyed by reader and
        deduplicated by timestamp, never fabricated.
        """
        samples_by_reader: dict[str, list[tuple[datetime, float | None]]] = {}
        refs: dict[str, str | None] = {}
        for delta in group.reader_deltas:
            ref = delta.evidence_ref
            refs[delta.reader_id] = (
                str(ref.id)
                if ref is not None and getattr(ref, "kind", None) == "event_evidence"
                else None
            )
        for reader, evidence_id in refs.items():
            samples = self._window_samples_for(reader, evidence_id, group)
            if samples:
                samples_by_reader[reader] = samples
        return samples_by_reader

    def _window_samples_for(
        self, reader: str, evidence_id: str | None, group: EventGroup
    ) -> list[tuple[datetime, float | None]]:
        collector = self.window_collector
        live = collector.windows.get(reader)
        if live is not None and (
            evidence_id is None or live.evidence.evidence_id == evidence_id
        ):
            return _merge_window_samples(live.pre_samples, live.evidence.samples)
        evidence = None
        batch = collector.closed.get(reader)
        if batch is not None and (
            evidence_id is None or batch.evidence.evidence_id == evidence_id
        ):
            evidence = batch.evidence
        if evidence is None and evidence_id is not None:
            try:
                evidence = self.db.repos.evidence.evidence(evidence_id)
            except Exception:  # noqa: BLE001 - missing evidence is an honest gap
                log.debug("event evidence lookup failed", exc_info=True)
                evidence = None
        if evidence is None:
            return []
        pre: list[tuple[datetime, float | None]] = []
        try:
            pre = [
                (sample.observed_at, sample.active_power_w)
                for sample in self.reader_state.window(
                    reader, evidence.window_start, group.opened_at
                )
                if sample.observed_at < group.opened_at
            ]
        except Exception:  # noqa: BLE001 - the ring is bounded; no pre is possible
            pre = []
        return _merge_window_samples(pre, evidence.samples)

    def _bundle_reader_quality(self) -> dict[str, float | None]:
        """Per-reader quality score from the latest D3 quality report.

        A reader absent from the report is omitted (absent stays ``None`` in
        the confidence vector, never a fabricated score).
        """
        report = self.latest_quality
        channels = getattr(report, "channels", None) or {}
        scores: dict[str, float | None] = {}
        if not isinstance(channels, Mapping):
            return scores
        for reader, info in channels.items():
            if not isinstance(info, Mapping):
                continue
            raw = info.get("score")
            if raw is None or isinstance(raw, bool):
                continue
            try:
                value = float(raw)
            except (TypeError, ValueError):
                continue
            if math.isfinite(value):
                scores[str(reader)] = min(1.0, max(0.0, value))
        return scores

    def _ha_subjects(self, group: EventGroup) -> dict[str, tuple[tuple[str, str], ...]]:
        """Resolve each HA sub-event to the subjects its entity is linked to.

        DEC-08: ``ha_entity_links`` is the only entity↔subject relation; it is
        read as of each event's ``observed_at``.  An unlinked entity resolves to
        no subject (it can never be a device candidate by itself).

        A dense group holds thousands of sub-events from a handful of entities,
        so the resolution is memoised per ``(entity_id, observed_at)``: two
        events of one entity at the same instant have the same links by
        definition, and the group's HA events are mostly repeats of a few
        subjects.  The memo is local to the call, so a link edit between bundles
        is still observed.
        """
        entities = getattr(getattr(self.db, "repos", None), "entities", None)
        if entities is None:
            return {}
        out: dict[str, tuple[tuple[str, str], ...]] = {}
        resolved: dict[tuple[str, Any], tuple[tuple[str, str], ...]] = {}
        for event in self._bundle_ha_events(group).values():
            key = (event.entity_id, event.observed_at)
            subjects = resolved.get(key)
            if subjects is None:
                try:
                    links = entities.links_for_entity(event.entity_id, event.observed_at)
                except Exception:  # noqa: BLE001 - a link read must not kill inference
                    log.debug("entity link lookup failed", exc_info=True)
                    links = []
                subjects = tuple(
                    dict.fromkeys(
                        (str(link.get("target_kind") or "device"), str(link["target_id"]))
                        for link in links
                        if link.get("target_id")
                    )
                )
                resolved[key] = subjects
            out[event.event_id] = subjects
        return out

    def _run_infer_group(self, bundle: dict[str, Any]) -> JointInferenceResult:
        """Run the pure I7 entry point on the inference executor thread."""
        self.infer_group_calls += 1
        result = infer_group(
            bundle["group"],
            bundle["operator"],
            bundle["models"],
            bundle["residual"],
            bundle["history"],
            bundle["matches"],
            bundle["versions"],
            bundle["clock"],
            ha_subjects=bundle.get("ha_subjects"),
            declared_single_subject=bundle.get("declared_single_subject", ()),
            ha_events=bundle.get("ha_events"),
            samples_by_reader=bundle.get("samples_by_reader"),
            attrs=bundle.get("attrs"),
            attrs_by_subject=bundle.get("attrs_by_subject"),
            profiles=bundle.get("profiles"),
            reader_quality=bundle.get("reader_quality"),
        )
        self._note_inference_run(getattr(result, "computed_at", None))
        return result

    async def _event_loop(self) -> None:
        """Drain ready groups: infer → persist → matrix → snapshot → learning.

        Ready groups are coalesced per cycle: when several revisions of one
        group are queued, only the newest is inferred (the rest are counted as
        superseded).  Inference and publish stay on the single-worker inference
        executor (off the asyncio loop) exactly as before.  Batching the ready
        set per cycle also lets the loop avoid one executor round-trip per
        superseded revision, which is what keeps ready→published latency bounded
        at high event rates.
        """
        while not self._stopping:
            first = await self.groups_ready.get()
            if first is None:
                return
            # ``first`` was already dequeued; fold it into the coalescing pass
            # with the rest so the freshest revision per group wins (including
            # the case where a newer revision was queued straight behind it).
            batch = self._coalesce_ready_groups(seed=first)
            for group in batch:
                started = time.monotonic()
                try:
                    bundle = await self._run_inference_job(self._build_input_bundle, group)
                    if bundle is None:
                        continue
                    result = await self._run_inference_job(self._run_infer_group, bundle)
                    await self._run_inference_job(
                        self._publish_group_result, bundle["group"], result, bundle
                    )
                except Exception:  # noqa: BLE001 - one bad group must not kill the loop
                    log.exception("event-loop inference failed for group %s", group.group_id)
                finally:
                    self._record_latency("event", (time.monotonic() - started) * 1000.0)

    async def _run_inference_job(self, fn: Any, *args: Any) -> Any:
        """Run ``fn`` on the single inference worker (never on the asyncio loop).

        One worker serializes event inference, publishing and steady solves, so
        the snapshot and record chain are written by one thread at a time.
        """
        executor = self.inference_executor
        if executor is None:
            return await asyncio.to_thread(fn, *args)
        return await asyncio.get_running_loop().run_in_executor(executor, fn, *args)

    def _publishable(self, result: JointInferenceResult) -> JointInferenceResult:
        """The result as published *power*: no negative level for a consumer.

        Event inference solves signed deltas (HB §2.3): an OFF transition is a
        legitimate ``ΔP < 0`` and the record keeps it.  The matrix and the
        snapshot, though, publish a subject's power, and a negative power is
        impossible for a non-generating subject (HB §8.1 sign rules).  A
        negative delta says the subject *decreased*; it does not identify the
        level it decreased to, so the subject is published UNKNOWN with the
        non-negativity bound (absent is None, never a fabricated level).  It is
        also marked ``insufficient_evidence`` with
        ``unavailable_reason = NEGATIVE_TRANSITION_REASON`` and an empty
        confidence vector: an OFF transition says nothing about the remaining
        level, so neither an "identifiable" grade nor a 100% identifiability
        score is honest (DEC-19, HB §18).  A subject an exclusive reader
        measures is re-published from that reader right after
        (:meth:`_refresh_measured_readers`).  A subject whose power model
        predicts negative power (a generator) keeps its value.
        """
        if result.event_group_id is None:
            return result
        from ..contracts import (
            Bounds,
            ConfidenceVectorV3,
            EstimateStatus,
            IdentifiabilityStatus,
            InferenceMethod,
        )

        changed = False
        estimates = []
        for estimate in result.device_estimates:
            point = estimate.point_w
            if point is not None and point < 0.0 and not self._may_generate(
                estimate.subject_id, result.computed_at
            ):
                estimate = estimate.model_copy(
                    update={
                        "point_w": None,
                        "status": EstimateStatus.UNKNOWN,
                        "method": InferenceMethod.NONE,
                        "bounds": Bounds(lower_w=0.0, upper_w=None, basis="non_negativity"),
                        "level": None,
                        "identifiability": IdentifiabilityStatus.INSUFFICIENT_EVIDENCE,
                        "confidence": ConfidenceVectorV3(),
                        "unavailable_reason": NEGATIVE_TRANSITION_REASON,
                    }
                )
                changed = True
            estimates.append(estimate)
        if not changed:
            return result
        return result.model_copy(update={"device_estimates": estimates})

    def _may_generate(self, subject_id: str, at: datetime) -> bool:
        """True when the subject's active power model predicts negative power."""
        registry = self.model_registry_v3
        if registry is None:
            return False
        from ..runtime.interfaces import PredictionContext

        try:
            prediction = registry.predict(subject_id, PredictionContext(at=at))
        except Exception:  # noqa: BLE001 - no model: an ordinary consumer
            return False
        mean = getattr(prediction, "mean_w", None)
        return mean is not None and float(mean) < 0.0

    def _publish_group_result(
        self,
        group: EventGroup,
        result: JointInferenceResult,
        bundle: dict[str, Any],
    ) -> None:
        """Serialize every publish (event, steady, active-triple refresh)."""
        with self._publish_lock:
            self._publish_group_result_unlocked(group, result, bundle)

    def _publish_group_result_unlocked(
        self,
        group: EventGroup,
        result: JointInferenceResult,
        bundle: dict[str, Any],
    ) -> None:
        """Persist → apply matrix → swap snapshot → enqueue learning (in order)."""
        at = result.computed_at
        evidence = self.db.repos.evidence
        # The record and the learner keep the signed event deltas; the matrix,
        # the snapshot and the residual publish *power* (HB sign rules).
        published = self._publishable(result)
        # 1. Persist the versioned record (I6/S16).
        try:
            self._adopt_record_head(group.group_id)
            head_id = self.record_store.heads.get(group.group_id)
            head = self.record_store.records.get(head_id) if head_id is not None else None
            head_result = getattr(head, "result", None)
            if (
                head_result is not None
                and head_result.result_id == result.result_id
                and str(getattr(head_result.status, "value", head_result.status))
                == str(getattr(result.status, "value", result.status))
            ):
                # The same interpretation *and* lifecycle again (a steady
                # heartbeat re-solving an unchanged state): the stored head
                # already says this.  ``result_id`` alone is not enough -- it
                # hashes estimates, not the group's lifecycle, so a CONFIRMED
                # group whose estimates are unchanged still needs its
                # window-closure revision (HB §12.2 final event status).
                raise _UnchangedInterpretation
            # Append the inferred result itself: the record's ``status`` mirrors
            # ``result.status`` by construction.  Opening a PROVISIONAL
            # placeholder and overwriting its ``result`` left the stored record
            # claiming ``provisional``/``initial`` for a CONFIRMED group.
            record = self.record_store.append_result(
                group.group_id,
                result,
                _record_reason(result),
                at=at,
                readers=tuple(d.reader_id for d in group.reader_deltas),
                deltas={d.reader_id: d.delta_w for d in group.reader_deltas},
            )
            evidence.put_record(record)
        except _UnchangedInterpretation:
            pass
        except Exception:  # noqa: BLE001
            log.exception("failed to persist an inference record")
        self._remember_inferred(group)
        # An HA-only group (a light toggle with no reader step) has no subject,
        # device estimate, group estimate or unknown scope: its honest outcome
        # is the interpretation record persisted above, not a numeric claim.
        # Publishing it would push an empty result through the matrix and
        # replace the prior snapshot's reconciliation with a *fabricated*
        # ``unknown_w=0.0`` (HB §18: absent is None, and a known empty set is
        # only 0 W when the set really is the whole story).  The live light
        # toggle published exactly such an empty result and the HB §17 unknown
        # energy fell from 0.00833 to 0.00687 kWh.
        has_claim = bool(
            getattr(result, "device_estimates", ())
            or getattr(result, "group_estimates", ())
            or getattr(result, "unknown_estimates", ())
        )
        # 2. Matrix update (M2).
        if has_claim and self.matrix_updater is not None:
            try:
                self.matrix_updater.apply(published, bundle["operator"])
            except Exception:  # noqa: BLE001
                log.exception("matrix update failed")
        # 3. Snapshot assembly and copy-on-write publish (D4).
        if has_claim and self.snapshot_assembler is not None:
            try:
                held = self._canonical_held(at)
                try:
                    residual_points = self._reader_residual_points(published, held, at)
                except Exception:  # noqa: BLE001 - no residual claim, never a fake one
                    log.exception("reader residual computation failed")
                    residual_points = []
                self.snapshot_assembler.on_result(
                    published,
                    held,
                    self.latest_quality,
                    inputs=AssembleInputs(
                        result=published,
                        held_readings=held,
                        quality=self.latest_quality,
                        residual_points=residual_points,
                        stale_sources=stale_sources_from_quality(self.latest_quality),
                        root_reader_ids=self._root_readers(result.versions),
                    ),
                )
                self._publish_v3_snapshot()
            except Exception:  # noqa: BLE001
                log.exception("snapshot publish failed")
        # 3b. Evidence the result cites must stay resolvable (HB §18): every HA
        # event of the group is persisted, and a CONFIRMED group records the
        # subjects it touched so I4 history can count it as an independent event.
        self._persist_group_evidence(group, bundle)
        # 3c. An event result's group identified by I4 (history-backed) becomes
        # established structure; what exclusive readers measure is then
        # re-published as current levels, replacing the event's deltas.
        if getattr(result, "event_group_id", None) is not None:
            for estimate in result.group_estimates:
                ident = str(getattr(estimate.identifiability, "value", estimate.identifiability))
                if estimate.point_w is not None and ident == "group_identifiable":
                    self._established_groups[str(estimate.group_id)] = tuple(
                        sorted(str(m) for m in estimate.member_ids)
                    )
            try:
                self._note_group_off_levels(group)
                self._refresh_measured_readers([d.reader_id for d in group.reader_deltas])
            except Exception:  # noqa: BLE001 - a refresh must not stop the publish
                log.exception("measured-reader refresh failed")
        # 4. Learning job only for CONFIRMED groups (L4/L6 gate), and only while
        # learning is active: a paused worker queues nothing and schedules
        # nothing (a resume drains the already-dirty subjects).
        if (
            str(getattr(result.status, "value", result.status)) == "confirmed"
            and self.learning_worker is not None
            and bool(getattr(self, "learning_active", False))
        ):
            try:
                observations = self._learning_observations(result, group, bundle)
                accepted = self._record_learning_observations(
                    observations, group=group, result=result, bundle=bundle
                )
                # Group-only evidence (AT-07 learning side) is retained for
                # reconciliation and never submitted to the per-device worker.
                for observation in self._group_learning_observations(
                    group=group, result=result
                ):
                    self.db.repos.learning.put_observation(observation)
                # S18 is authoritative: the worker's dirty set is only a cache
                # and ``_train_subject`` re-reads the confirmed rows through
                # ``source.observations``.  Persisting first (idempotently by
                # deterministic id) is what lets a confirmed event ever train.
                self.learning_worker.submit_observations(accepted)
                if getattr(self.learning_worker, "is_enabled", True):
                    self.learning_worker.schedule()
            except Exception:  # noqa: BLE001
                log.exception("learning submit failed")

    def _remember_inferred(self, group: EventGroup) -> None:
        """Note the content/lifecycle just published for ``group`` (bounded)."""
        fingerprints = self._inferred_fingerprint
        fingerprints.pop(group.group_id, None)
        fingerprints[group.group_id] = _inference_fingerprint(group)
        while len(fingerprints) > _INFERRED_FINGERPRINTS_MAX:
            fingerprints.pop(next(iter(fingerprints)))

    def _adopt_record_head(self, group_id: str) -> None:
        """Continue a group's stored interpretation chain, never restart it.

        The in-memory record store starts empty on every process start, but
        group ids are content-derived: a restart that re-derives a group (HA
        prime, history backfill) used to open interpretation revision 1 again
        and hit ``UNIQUE(event_group_id, interpretation_revision)``.  The
        stored head is adopted as ``previous`` so the next record is
        ``head + 1`` (append-only, same principle as group revisions).
        """
        store = self.record_store
        if group_id in store.heads:
            return
        reader = getattr(self.db.repos.evidence, "record_head", None)
        if reader is None:
            return
        try:
            stored = reader(group_id)
        except Exception:  # noqa: BLE001 - no stored chain: start at revision 1
            log.debug("record head lookup failed for %s", group_id, exc_info=True)
            return
        if stored is None:
            return
        record_id, revision = stored
        loader = getattr(self.db.repos.evidence, "records_for_group", None)
        if callable(loader):
            try:
                rows = loader(group_id)
            except Exception:  # noqa: BLE001 - fall back to the chain link only
                log.debug("record chain lookup failed for %s", group_id, exc_info=True)
                rows = []
            adopted: list[Any] = []
            writer = RecordWriter(group_id=group_id)
            previous: Any = None
            try:
                for row in rows:
                    # ``record_from_row`` already rebuilt the trusted result
                    # (including point bounds) from persisted, immutable JSON.
                    # Rebuild the versioned wrapper from the same real objects
                    # so a point-bound result is never re-validated from its
                    # untrusted dict dump.
                    rebuilt = writer.write(
                        row.result,
                        row.reason,
                        previous=previous,
                        at=row.created_at,
                        record_id=row.record_id,
                        status=row.result.status,
                    )
                    # Preserve the stored link verbatim (it is what the chain
                    # validation checked on read).
                    if rebuilt.previous_record_id != row.previous_record_id:
                        rebuilt = rebuilt.model_copy(
                            update={"previous_record_id": row.previous_record_id}
                        )
                    adopted.append(rebuilt)
                    previous = rebuilt
            except Exception:  # noqa: BLE001 - one unreadable row must not block
                log.debug("record chain decode failed for %s", group_id, exc_info=True)
                adopted = []
            if adopted and adopted[-1].record_id == record_id:
                for record in adopted:
                    store.records[record.record_id] = record
                store.heads[group_id] = record_id
                return
        # A repository exposing only the chain link has no payload to decode:
        # keep the link (and the fields the store traverses) intact so the next
        # append continues at ``revision + 1`` without rewriting the chain.
        store.records[record_id] = SimpleNamespace(  # type: ignore[assignment]
            record_id=record_id,
            interpretation_revision=revision,
            previous_record_id=None,
            result=None,
            reason=None,
            created_at=None,
            status=None,
        )
        store.heads[group_id] = record_id

    def _finalize_group_evidence(self, group: EventGroup, at: datetime) -> None:
        """Finalize the windows a group cites just before it closes (dev.52).

        Preserves the dev.51 F3 clamp: a window never claims evidence past
        ``closed_at``.  Best-effort bookkeeping; a failure leaves the group
        PROVISIONAL rather than confirming unfinalized evidence.
        """
        reader_ids = [
            str(getattr(d.reader_id, "value", d.reader_id))
            for d in group.reader_deltas
            if d.delta_w is not None
        ]
        for reader_id in dict.fromkeys(reader_ids):
            try:
                self.window_collector.close(reader_id, close_at=at)
            except Exception:  # noqa: BLE001 - bookkeeping must not stop close
                log.debug("evidence finalize on group close failed", exc_info=True)

    def _persist_group_evidence(self, group: EventGroup, bundle: Mapping[str, Any]) -> None:
        """Persist a published group's HA events; record a CONFIRMED group's subjects.

        I4's history (:class:`EvidenceHistory`) reads closed CONFIRMED/REVISED
        groups and the subjects stored for them.  The subjects of an event are
        the ones its HA changes are linked to (``ha_entity_links``, resolved in
        the bundle) — direct evidence that those subjects transitioned in this
        independent event.  Each is stored with the step seen on its most
        specific reader (absent stays ``None`` and then is not counted).
        """
        engine = self.grouping_engine
        if engine is None or engine.current(group.group_id) is None:
            return
        # Z8: a CONFIRMED/UNRESOLVED group closes its readers' evidence windows.
        # Finalize their single live rows (no new row) so retention sees durable
        # evidence even when the group closes before the 120 s post-window ends.
        status = str(getattr(group.status, "value", group.status))
        if status in (EventGroupStatus.CONFIRMED.value, EventGroupStatus.UNRESOLVED.value):
            for delta in group.reader_deltas:
                try:
                    # ``close`` enqueues an OP_FINALIZE to the P4 sink, which
                    # marks the single live row FINAL in place.
                    self.window_collector.close(
                        delta.reader_id, close_at=group.closed_at
                    )
                except Exception:  # noqa: BLE001 - bookkeeping must not stop publish
                    log.debug("evidence finalize on group close failed", exc_info=True)
        self._persist_ha_events(engine.ha_events(group.group_id))
        if str(getattr(group.status, "value", group.status)) != EventGroupStatus.CONFIRMED.value:
            return
        ha_subjects = bundle.get("ha_subjects") or {}
        subjects = sorted({s for linked in ha_subjects.values() for s in linked})
        if not subjects or self.version_service is None:
            return
        versions = group.versions or self.version_service.current()
        try:
            map_view = self.version_service.mapping_view(versions.mapping_version_id)
        except Exception:  # noqa: BLE001 - a missing view records nothing
            return
        deltas = {d.reader_id: d for d in group.reader_deltas}
        members: list[tuple[str, str, float | None, float | None, str | None]] = []
        for kind, subject_id in subjects:
            reader = map_view.most_specific_reader((kind, subject_id))
            delta = deltas.get(reader) if reader is not None else None
            if delta is None or delta.delta_w is None:
                continue
            members.append((kind, subject_id, delta.delta_w, delta.sigma_w, reader))
        if not members:
            return
        try:
            self.db.repos.evidence.put_group_subjects(group.group_id, group.revision, members)
        except Exception:  # noqa: BLE001 - evidence bookkeeping must not stop publish
            log.exception("failed to record group subjects")

    def ha_event_record(self, event_id: str) -> HAEvent | None:
        """A persisted HA event by id (``ha_events_v3``), for provenance."""
        try:
            with self.db._lock:  # noqa: SLF001 - storage seam
                row = self.db._conn.execute(  # noqa: SLF001
                    "SELECT * FROM ha_events_v3 WHERE event_id=?", (str(event_id),)
                ).fetchone()
        except Exception:  # noqa: BLE001
            return None
        if row is None:
            return None
        data = dict(row)
        return HAEvent(
            event_id=str(data["event_id"]),
            entity_id=str(data["entity_id"]),
            observed_at=datetime.fromisoformat(str(data["observed_at"])),
            received_at=datetime.fromisoformat(str(data["received_at"])),
            from_state=data.get("from_state"),
            to_state=data.get("to_state"),
            attributes_delta=json.loads(data.get("attributes_delta_json") or "{}"),
            context_id=data.get("context_id"),
            context_parent_id=data.get("context_parent_id"),
            context_user_id=data.get("context_user_id"),
            linked=bool(data.get("linked")),
        )

    def _learning_observations(
        self,
        result: JointInferenceResult,
        group: EventGroup | None = None,
        bundle: Mapping[str, Any] | None = None,
    ) -> list[Any]:
        """Derive valid L4 observations from a CONFIRMED event result.

        One observation per ``(subject, endpoint)`` carrying a delta, built by
        the pure L4 builder so the deterministic id, identifiability filter and
        ABSOLUTE_ANCHOR rule (``level_w`` only for a declared single-subject
        endpoint measured directly) are the contract's, not a second copy.  A
        device with no point or a non-identifiable member contributes no
        observation (DEC-19, HB §18): a fabricated 0 W would poison learning.

        The HA event behind the group supplies the transition the device
        actually made (``to_state``) and its attribute delta.  Hardcoding
        ``"on"`` and ``{}`` folded an OFF step into the ACTIVE level and lost
        the ``off`` transition the fixed fitter learns.  A steady result has no
        event group and no event evidence, so it yields nothing here.
        """
        from ..learning.observations import build_observations

        if getattr(result, "event_group_id", None) is None:
            return []
        versions = getattr(result, "versions", None) or getattr(group, "versions", None)
        if versions is None:
            return []
        declared = (bundle or {}).get("declared_single_subject")
        if declared is None:
            declared = self._declared_single_subject_pairs()
        anchors: dict[str, str] = {}
        for reader_id, subject_id in sorted({(str(r), str(s)) for r, s in declared}):
            anchors.setdefault(reader_id, subject_id)
        observations = build_observations(
            result,
            group,  # type: ignore[arg-type] - EventGroup for every event publish
            versions,
            clock=lambda: result.computed_at,
            single_subject_endpoints=anchors,
        )
        # A churn-only group (HA sub-events present but none is a genuine
        # behavioural load state change) must never create a learning
        # observation, confirmed or rejected (dev.36).  Grouping refuses to
        # close such a group CONFIRMED; this is the runtime-side backstop for
        # groups built or persisted before that rule.
        if group is not None and getattr(group, "sub_events", None):
            ha_events = (bundle or {}).get("ha_events") or {}
            ha_subjects = (bundle or {}).get("ha_subjects") or {}
            has_ha = False
            has_genuine = False
            for sub in group.sub_events:
                ref = getattr(sub, "ref", None)
                if getattr(ref, "kind", None) != "ha_event":
                    continue
                has_ha = True
                event = ha_events.get(str(ref.id)) if isinstance(ha_events, Mapping) else None
                if event is None:
                    continue
                links = (
                    ha_subjects.get(str(event.event_id), ())
                    if isinstance(ha_subjects, Mapping)
                    else ()
                )
                if is_behavioural_state_change(
                    getattr(event, "entity_id", ""),
                    getattr(event, "from_state", None),
                    getattr(event, "to_state", None),
                    allow_own=any(
                        str(kind) in {"device", "component"}
                        for kind, _sid in links
                    ),
                ):
                    has_genuine = True
                    break
            if has_ha and not has_genuine:
                return []
        transitions, attrs_by_subject = self._ha_observation_context(group, bundle)
        if not transitions and not attrs_by_subject:
            return observations
        enriched: list[Any] = []
        for observation in observations:
            subject = str(observation.subject_id)
            transition = transitions.get(subject)
            attrs = attrs_by_subject.get(subject) or {}
            if transition is None and not attrs:
                enriched.append(observation)
                continue
            update: dict[str, Any] = {}
            if transition:
                update["transition"] = transition
            if attrs:
                # Provenance keys win over an HA attribute of the same name.
                update["attributes"] = {**attrs, **observation.attributes}
            enriched.append(observation.model_copy(update=update))
        return enriched

    # ------------------------------------------------------------------ #
    # L4 learning gate (design §9): evaluate every device observation,
    # keep every rejection with its reason, and hand only accepted rows to
    # the background learner.
    # ------------------------------------------------------------------ #
    def _record_learning_observations(
        self,
        observations: Sequence[Any],
        *,
        group: EventGroup | None,
        result: JointInferenceResult,
        bundle: Mapping[str, Any] | None,
        quality_by_reader: Mapping[str, bool] | None = None,
        suspected_by_subject: Mapping[str, bool] | None = None,
        independent_by_subject: Mapping[str, bool] | None = None,
        unknown_share_by_subject: Mapping[str, float | None] | None = None,
    ) -> list[Any]:
        """Gate, stamp, account and persist L4 observations.

        Returns only the observations the gate accepted (status ``confirmed``,
        not group-only) for the worker's dirty set.  Every other row is still
        persisted in S18 with its ``rejection_reason`` and ``gate_note`` so a
        rejection is visible and reconcilable (design §9: "Rejections are kept
        with a reason").  Group-only evidence is never a device update.

        The gate inputs are derived once per publish from the same operator,
        lifecycle and reader-quality evidence the inference used, so a factor
        cannot disagree between two estimates of one result:
        ``measurement_quality_ok`` from the reader's known quality score;
        ``unknown_share`` from the solved unknown column(s) over the rows of
        the reader whose scope column covers it (never a fabricated zero);
        ``relationship_suspected`` from a ``SUSPECTED_CHANGE`` mapping or
        topology edge on the subject's own reader (ADR-0043: a fresh candidate
        edge is not suspected); ``independent_event`` from concurrent
        unexplained HA sub-events in this group; ``model_consistency`` from the
        active transition prior when the subject has one.
        """
        if not observations:
            return []
        from ..learning.sample_filter import GateInputs, evaluate_gate

        thresholds = LearningThresholds()
        transitions, attrs_by_subject = self._ha_observation_context(group, bundle)
        if quality_by_reader is None:
            quality_by_reader = self._quality_ok_by_reader(bundle)
        if suspected_by_subject is None:
            suspected_by_subject = self._suspected_subjects(result, bundle)
        if independent_by_subject is None:
            independent_by_subject = self._independent_subjects(
                group, result, bundle, observations
            )
        operator = (bundle or {}).get("operator")
        if unknown_share_by_subject is None:
            unknown_share_by_subject = self._unknown_share_for_subject(
                result, group, operator, observations
            )
        # A legacy synthetic observation can carry a fabricated ``delta_w=0.0``
        # for an endpoint whose reader delta is missing in the immutable group.
        # The missing evidence dominates quality: reject it as
        # ``measurement_quality`` rather than ever confirming it (HB §18).
        complete_reader_deltas: set[str] = set()
        if group is not None:
            complete_reader_deltas = {
                str(rd.reader_id)
                for rd in group.reader_deltas
                if rd.delta_w is not None
                and isinstance(rd.delta_w, (int, float))
                and not isinstance(rd.delta_w, bool)
                and math.isfinite(float(rd.delta_w))
                and _lifecycle_text(getattr(rd, "completeness", "")) != "missing"
            }
        accepted: list[Any] = []
        for observation in observations:
            subject_id = str(observation.subject_id)
            attrs = attrs_by_subject.get(subject_id) or {}
            transition = transitions.get(subject_id)
            error_w, sigma_w = self._model_consistency_inputs(
                subject_id=subject_id,
                observation=observation,
                transition=transition,
                attrs=attrs,
            )
            reader_delta_present = (
                group is None
                or str(observation.endpoint_id) in complete_reader_deltas
            )
            inputs = GateInputs(
                group_status=result.status,
                measurement_quality_ok=(
                    bool(quality_by_reader.get(str(observation.endpoint_id), True))
                    and reader_delta_present
                ),
                unknown_share=unknown_share_by_subject.get(subject_id),
                relationship_suspected=bool(suspected_by_subject.get(subject_id, False)),
                independent_event=bool(independent_by_subject.get(subject_id, True)),
                model_consistent=True,
                model_abs_error_w=error_w,
                model_sigma_w=sigma_w,
            )
            decision = evaluate_gate(
                observation,
                inputs,
                clock=lambda: result.computed_at,
                thresholds=thresholds,
            )
            stamped = decision.apply(observation)
            written = self.db.repos.learning.put_observation(stamped)
            if written:
                self.learning_accounting.record(
                    decision.accepted, decision.rejection_reason
                )
                if decision.accepted and not decision.group_only:
                    accepted.append(stamped)
                continue
            # A replay or a same-group/subject duplicate keeps the stored row
            # (item 214): it is already persisted and must not be queued again,
            # which would re-train and could promote another identical model
            # version from one physical toggle.
        return accepted

    # -- L4 gate inputs (design §9) ---------------------------------------- #
    def _quality_ok_by_reader(self, bundle: Mapping[str, Any] | None) -> dict[str, bool]:
        """Reader -> whether its known quality score is learnable.

        A reader absent from the quality report is omitted (absent is not a
        fabricated failure; the confidence vector keeps an absent score None).
        """
        quality = (bundle or {}).get("reader_quality")
        if not isinstance(quality, Mapping):
            return {}
        good_min = float(QUALITY_THRESHOLDS["good_min"])
        out: dict[str, bool] = {}
        for reader_id, raw in quality.items():
            if raw is None or isinstance(raw, bool):
                continue
            try:
                out[str(reader_id)] = float(raw) >= good_min
            except (TypeError, ValueError):
                continue
        return out

    def _suspected_subjects(
        self, result: JointInferenceResult, bundle: Mapping[str, Any] | None
    ) -> dict[str, bool]:
        """Subject -> whether one of its relationship edges is SUSPECTED_CHANGE.

        ADR-0043 removes the topology-confirmation hook: a fresh candidate edge
        is not suspected.  Only an explicit ``SUSPECTED_CHANGE`` on the
        subject's own mapping edge or on a topology edge touching its reader
        holds the sample provisional.  Derived once per publish from the same
        views the operator used.
        """
        versions = getattr(result, "versions", None) or (bundle or {}).get("versions")
        service = self.version_service
        if service is None or versions is None:
            return {}
        try:
            mapping = service.mapping_view(versions.mapping_version_id)
        except Exception:  # noqa: BLE001 - absent view means no suspicion
            return {}
        out: dict[str, bool] = {}
        mapping_edges: tuple[Any, ...] = ()
        edges_fn = getattr(mapping, "edges", None)
        if callable(edges_fn):
            try:
                mapping_edges = tuple(edges_fn())
            except Exception:  # noqa: BLE001
                mapping_edges = ()
        try:
            topology = service.topology_view(versions.topology_version_id)
            topology_edges = tuple(topology.edges())
        except Exception:  # noqa: BLE001
            topology_edges = ()
        suspected_topology = {
            str(edge.target_endpoint_id)
            for edge in topology_edges
            if _lifecycle_text(edge.lifecycle) == "suspected_change"
        } | {
            str(edge.source_endpoint_id)
            for edge in topology_edges
            if _lifecycle_text(edge.lifecycle) == "suspected_change"
        }
        for edge in mapping_edges:
            subject = str(edge.subject_id)
            if _lifecycle_text(edge.lifecycle) == "suspected_change" or str(edge.endpoint_id) in suspected_topology:
                out[subject] = True
        return out

    def _independent_subjects(
        self,
        group: EventGroup | None,
        result: JointInferenceResult,
        bundle: Mapping[str, Any] | None,
        observations: Sequence[Any],
    ) -> dict[str, bool]:
        """Subject -> no other unexplained behavioural HA change in this group.

        Every estate subject the result explains is mutually consistent: one
        automation that toggles a light and its plug is explained by the
        candidates the solver already attributed, so the two are not
        "unexplained siblings".  A genuine behavioural state change whose HA
        entity is not linked to an explained subject, or an HA state sub-event
        the result did not explain at all, is unexplained and makes every
        subject of this publish non-independent.  Defaults to independent when
        no HA sub-event exists.

        Not every HA sub-event is a load switching.  Only a genuine behavioural
        state change counts as an unexplained sibling; the rest is noise that
        used to reject almost every learning sample (dev.29 fix A):

        * ``HA_ATTRIBUTE`` sub-events (same state, only attributes changed) —
          ``build_ha_sub_event``/``candidates._state_changed`` already say such
          an update never proves a load switched;
        * availability transitions (either side ``unavailable``/``unknown``/``None``/
          empty) — a dropped connection is not a concurrent load change;
        * WattMosaic's own output entities (``sensor.dev_auto_*`` etc.),
          unless the entity is linked to a subject (a real linked measurement/
          load entity is never own output);
        * non-behavioural telemetry domains (numeric ``sensor``, ``select``,
          ``update``, ``automation``, ...): only domains that describe a load's
          control/behavioural state can qualify as a concurrent sibling.

        When a group carries only attribute/availability/telemetry churn and no
        genuine behavioural state change, that churn is not an unexplained
        sibling: the gate leaves the subjects independent (dev.36).  Grouping
        itself refuses to close such a churn-only group CONFIRMED, so a noise
        group never reaches this gate as a learning sample.
        """
        subjects = {str(o.subject_id) for o in observations}
        if not subjects:
            return {}
        explained: set[str] = set()
        for candidate in getattr(result, "candidates", None) or ():
            if _lifecycle_text(getattr(candidate, "subject_kind", "")) == "unknown_scope":
                continue
            explained.add(str(getattr(candidate, "subject_id", "")))
        for estimate in getattr(result, "group_estimates", None) or ():
            explained.update(str(member) for member in estimate.member_ids)
        ha_subjects = (bundle or {}).get("ha_subjects")
        if not isinstance(ha_subjects, Mapping):
            ha_subjects = {}
        bundle_events = (bundle or {}).get("ha_events")
        if not isinstance(bundle_events, Mapping):
            bundle_events = {}
        fallback_events: dict[str, HAEvent] | None = None
        fallback_subjects: dict[str, tuple[tuple[str, str], ...]] | None = None

        def _event_for(event_id: str) -> HAEvent | None:
            event = bundle_events.get(event_id)
            if event is not None:
                return event
            nonlocal fallback_events
            if fallback_events is None:
                fallback_events = {}
                loader = getattr(self, "_bundle_ha_events", None)
                if callable(loader) and group is not None:
                    try:
                        loaded = loader(group)
                    except Exception:  # noqa: BLE001 - provenance is best-effort
                        loaded = {}
                    if isinstance(loaded, Mapping):
                        fallback_events.update(
                            (str(key), value)
                            for key, value in loaded.items()
                            if isinstance(value, HAEvent)
                        )
            return fallback_events.get(event_id)

        def _links_for(event_id: str) -> tuple[tuple[str, str], ...]:
            raw = ha_subjects.get(event_id)
            if raw is not None:
                return tuple((str(kind), str(sid)) for kind, sid in raw)
            nonlocal fallback_subjects
            if fallback_subjects is None:
                fallback_subjects = {}
                resolver = getattr(self, "_ha_subjects", None)
                if callable(resolver) and group is not None:
                    try:
                        resolved = resolver(group)
                    except Exception:  # noqa: BLE001 - link read is best-effort
                        resolved = {}
                    if isinstance(resolved, Mapping):
                        fallback_subjects.update(
                            (str(key), tuple((str(k), str(s)) for k, s in value))
                            for key, value in resolved.items()
                        )
            return fallback_subjects.get(event_id, ())

        has_ha_sub_events = False
        has_genuine_state_change = False
        unexplained = False
        if group is not None:
            seen_events: set[str] = set()
            for sub in getattr(group, "sub_events", None) or ():
                ref = getattr(sub, "ref", None)
                if getattr(ref, "kind", None) != "ha_event":
                    continue
                has_ha_sub_events = True
                event_id = str(ref.id)
                if event_id in seen_events:
                    continue
                seen_events.add(event_id)
                kind = _lifecycle_text(getattr(sub, "kind", ""))
                if kind == "ha_attribute":
                    continue
                event = _event_for(event_id)
                if event is None:
                    # Sub-event kind may be an enum or a persisted string; a
                    # state sub-event without payload stays conservative (an
                    # unexplained sibling unless explained).
                    if kind not in {"", "ha_state"}:
                        continue
                    has_genuine_state_change = True
                else:
                    from_state = getattr(event, "from_state", None)
                    to_state = getattr(event, "to_state", None)
                    links = _links_for(event_id)
                    # A real HA device that carries an own-output prefix but is
                    # linked to a subject is not own output (dev.29).
                    allow_own = any(sid for _kind, sid in links)
                    if not is_behavioural_state_change(
                        event.entity_id,
                        from_state,
                        to_state,
                        allow_own=allow_own,
                    ):
                        # Attribute-only, availability churn, telemetry domain
                        # or unlinked own output: not a load switching, even
                        # when the sub-event kind was mislabelled.
                        continue
                    has_genuine_state_change = True
                links = _links_for(event_id)
                linked = [
                    (str(link_kind), str(sid))
                    for link_kind, sid in links
                    if str(link_kind) in {"device", "component", "unknown_profile"}
                ]
                if not linked or not any(sid in explained for _kind, sid in linked):
                    unexplained = True
                    break
        if has_ha_sub_events and not has_genuine_state_change:
            # Only noise (attribute/availability/own-output/telemetry) in the
            # group: churn is not an unexplained sibling (dev.36).  Grouping
            # keeps a churn-only group from confirming, and the runtime
            # backstop emits no learning rows for one, so churn never
            # becomes a learning sample.
            return {subject: True for subject in subjects}
        return {subject: not unexplained for subject in subjects}

    def _unknown_share_for_subject(
        self,
        result: JointInferenceResult,
        group: EventGroup | None,
        operator: Any,
        observations: Sequence[Any],
    ) -> dict[str, float | None]:
        """Subject -> its reader's unknown-alternative share (design §9 step 4).

        Mirrors :func:`~wattmosaic_engine.inference.joint.unknown_share` over
        the published ``unknown_estimates`` and the group's measured deltas: a
        scope's solved ΔU over every row that scope's ΔU column covers.  A
        subject whose endpoint is covered by no scope with a solved ΔU has no
        known share (``None``) -- absent evidence is never a fabricated zero.
        """
        if not observations:
            return {}
        deltas: dict[str, float] = {}
        for rd in getattr(group, "reader_deltas", None) or ():
            value = getattr(rd, "delta_w", None)
            if value is not None:
                deltas[str(rd.reader_id)] = float(value)
        by_scope = {
            str(est.scope_reader_id): est.delta_w
            for est in (getattr(result, "unknown_estimates", None) or ())
        }
        rows_meta = tuple(getattr(operator, "rows", ()) or ())
        scope_rows = tuple(getattr(operator, "unknown_scopes", ()) or ())
        row_reader = {
            index: str(meta.reader_id) for index, meta in enumerate(rows_meta)
        }
        share_by_scope: dict[str, float | None] = {}
        for scope, rows in scope_rows:
            scope_key = str(scope)
            solved = by_scope.get(scope_key)
            if solved is None:
                share_by_scope[scope_key] = None
                continue
            total = 0.0
            any_row = False
            for index in rows:
                reader = row_reader.get(index)
                if reader is None:
                    continue
                value = deltas.get(reader)
                if value is None:
                    continue
                any_row = True
                total += abs(value)
            share_by_scope[scope_key] = (
                abs(float(solved)) / total if any_row and total > 0.0 else None
            )
        # A reader's own scope is the scope named after it; its ancestors are
        # covered by the scope of the most-specific reader of the subject.
        scope_rows_by_reader: dict[str, tuple[str, ...]] = {}
        for scope, rows in scope_rows:
            readers = tuple(
                sorted({row_reader[i] for i in rows if i in row_reader})
            )
            if readers:
                scope_rows_by_reader[str(scope)] = readers
        out: dict[str, float | None] = {}
        for observation in observations:
            subject = str(observation.subject_id)
            endpoint = str(getattr(observation, "endpoint_id", "") or "")
            candidates = [endpoint] + [
                scope
                for scope, readers in scope_rows_by_reader.items()
                if endpoint in readers
            ]
            chosen: float | None = None
            found = False
            for key in candidates:
                if key in share_by_scope:
                    value = share_by_scope[key]
                    if value is None:
                        continue
                    if chosen is None or value > chosen:
                        chosen = value
                    found = True
            out[subject] = chosen if found else None
        return out

    def _group_learning_observations(
        self,
        *,
        group: EventGroup | None,
        result: JointInferenceResult,
    ) -> list[Any]:
        """Group-only evidence for a non-separable group (DEC-19 / AT-07)."""
        if getattr(result, "event_group_id", None) is None:
            return []
        versions = getattr(result, "versions", None) or getattr(group, "versions", None)
        if versions is None:
            return []
        from ..learning.observations import build_group_observations

        return build_group_observations(
            result, versions, clock=lambda: result.computed_at
        )

    #: engine_state key for the durable last inference run timestamp.
    _INFERENCE_STATUS_KEY = "inference_status"

    def _load_inference_status(self) -> None:
        """Restore the durable inference counters (best effort, absent is None/0)."""
        try:
            stored = self.db.get_state(self._INFERENCE_STATUS_KEY)
        except Exception:  # noqa: BLE001 - absent/corrupt status is not fatal
            return
        if not isinstance(stored, Mapping):
            return
        raw_at = stored.get("last_run_at")
        if isinstance(raw_at, str) and raw_at:
            try:
                parsed = datetime.fromisoformat(raw_at.replace("Z", "+00:00"))
            except ValueError:
                parsed = None
            if parsed is not None:
                self.inference_last_run_at = parsed
        raw_cycles = stored.get("cycles")
        if isinstance(raw_cycles, int) and not isinstance(raw_cycles, bool) and raw_cycles >= 0:
            self.cycles = raw_cycles

    def _note_inference_run(self, at: datetime | None = None) -> None:
        """Record one real inference run: advance ``inference_last_run_at``/``cycles``.

        Only called after ``infer_group``/``infer_steady`` actually ran; a
        degraded or no-op cycle never increments the counter.  The timestamp is
        the result's injected-clock ``computed_at`` (never wall-clock), and the
        pair is persisted so a restart reports honest values instead of null/0.
        """
        if isinstance(at, datetime):
            stamp = at
        else:
            clock = getattr(self, "_clock", None)
            stamp = clock() if callable(clock) else None
        if stamp is None:
            return
        self.cycles = int(getattr(self, "cycles", 0)) + 1
        self.inference_last_run_at = stamp
        try:
            self.db.set_state(
                self._INFERENCE_STATUS_KEY,
                {"last_run_at": stamp.isoformat(), "cycles": self.cycles},
            )
        except Exception:  # noqa: BLE001 - a status write failure must not fail inference
            log.debug("inference status persist skipped", exc_info=True)

    def _model_consistency_inputs(
        self,
        *,
        subject_id: str,
        observation: Any,
        transition: str | None,
        attrs: Mapping[str, Any],
    ) -> tuple[float | None, float | None]:
        """Absolute error and sigma against the active transition prior, if any."""
        registry = self.model_registry_v3
        if registry is None:
            return None, None
        prior_fn = getattr(registry, "transition_prior", None)
        if not callable(prior_fn):
            return None, None
        label = transition or str(getattr(observation, "transition", "") or "")
        if not label:
            return None, None
        try:
            prior = prior_fn(subject_id, label, dict(attrs))
        except Exception:  # noqa: BLE001 - no prior means no consistency claim
            return None, None
        if prior is None:
            return None, None
        mean = getattr(prior, "mean_w", None)
        sigma = getattr(prior, "sigma_w", None)
        delta = getattr(observation, "delta_w", None)
        if mean is None or sigma is None or delta is None:
            return None, None
        try:
            return abs(float(delta) - float(mean)), float(sigma)
        except (TypeError, ValueError):
            return None, None

    def _ha_observation_context(
        self,
        group: EventGroup | None,
        bundle: Mapping[str, Any] | None,
    ) -> tuple[dict[str, str], dict[str, dict[str, Any]]]:
        """Per-subject HA transition and attribute delta for a group's events.

        Only the HA sub-events of this group are consulted, resolved to
        subjects through the bundle's ``ha_subjects`` (DEC-08).  A state change
        names the transition (``to_state``); an attribute-only update leaves
        the inference transition in place and contributes its attributes.
        """
        if group is None or not bundle:
            return {}, {}
        ha_events = bundle.get("ha_events") or {}
        ha_subjects = bundle.get("ha_subjects") or {}
        if not isinstance(ha_events, Mapping) or not isinstance(ha_subjects, Mapping):
            return {}, {}
        ordered: list[tuple[datetime, str, Any]] = []
        for sub in getattr(group, "sub_events", ()) or ():
            ref = getattr(sub, "ref", None)
            if getattr(ref, "kind", None) != "ha_event":
                continue
            event_id = str(ref.id)
            event = ha_events.get(event_id)
            if event is None:
                continue
            stamp = getattr(event, "observed_at", None) or getattr(sub, "observed_at", None)
            ordered.append((stamp, event_id, event))
        ordered.sort(key=lambda item: (item[0], item[1]))
        transitions: dict[str, str] = {}
        attrs: dict[str, dict[str, Any]] = {}
        for _stamp, event_id, event in ordered:
            subjects = ha_subjects.get(event_id) or ()
            if not subjects:
                continue
            to_state = getattr(event, "to_state", None)
            from_state = getattr(event, "from_state", None)
            state_changed = (
                (to_state is not None and from_state != to_state)
                or (to_state is None and from_state is not None)
            )
            delta = getattr(event, "attributes_delta", None)
            for kind, subject_id in subjects:
                if str(kind) not in {"device", "component"}:
                    continue
                sid = str(subject_id)
                if state_changed and isinstance(to_state, str) and to_state:
                    transitions.setdefault(sid, to_state)
                if isinstance(delta, Mapping) and delta:
                    attrs.setdefault(sid, {}).update(delta)
        return transitions, attrs

    def _publish_v3_snapshot(self) -> None:
        """Expose the current D4 snapshot copy-on-write for facade readers.

        The assembler's ``current`` reference *is* the copy-on-write publish
        point; facade readers reach it through ``SnapshotMixin._v3_snapshot()``.
        Never bind an instance attribute named ``_v3_snapshot`` here: it shadows
        that method, so every snapshot/device/group/provenance read would raise
        ``TypeError`` after the first publish.
        """
        if self.snapshot_assembler is None:
            return
        snapshot = self.snapshot_assembler.current
        if snapshot is not None:
            self.v3_snapshot_published_at = snapshot.computed_at

    # -- steady loop / heartbeat ------------------------------------------ #

    async def _steady_loop(self) -> None:
        """Prompt exclusive-level wake + debounced >3σ steady reads + 60 s heartbeat.

        Dev.68: the loop wakes on the short bounded exclusive-reading debounce
        so a measured plug change republishes promptly; the full steady pass
        (group ticks + >3σ solve + staleness heartbeat) still runs only on
        ``steady_heartbeat_s`` so the global heartbeat cadence is unchanged.
        """
        heartbeat_s = max(1.0, float(self.config.steady_heartbeat_s))
        wake_s = max(0.05, min(float(self._steady_wake_debounce_s), heartbeat_s))
        last_pass = time.monotonic()
        while not self._stopping:
            try:
                await asyncio.wait_for(self._stop_event.wait(), wake_s)
                return
            except TimeoutError:
                pass
            started = time.monotonic()
            try:
                now = self._clock()
                if self._steady_wake_needed(now):
                    await self._run_inference_job(self._steady_wake, now)
                if time.monotonic() - last_pass >= heartbeat_s:
                    last_pass = time.monotonic()
                    # Group lifecycle ticks mutate P5 state the fast path also
                    # touches, so they stay on the loop (bounded, cheap); the
                    # solves run on the single inference worker, serialized with
                    # the event loop's infer/publish (ADR-0033, DEC-37).
                    self.tick_groups(now)
                    await self._run_inference_job(self._steady_solve, now)
            except Exception:  # noqa: BLE001
                log.exception("steady pass failed")
            finally:
                self._record_latency("background", (time.monotonic() - started) * 1000.0)

    #: How far back a restart may seed P2 from stored readings.  Older history
    #: would hand P3 a stale level and make the first live sample look like a
    #: step; after a longer outage the detector warms up normally instead.
    _WARM_START_WINDOW_S = 1800.0
    #: How old a persisted reader-state entry may be and still be restored.  The
    #: same horizon as :attr:`_WARM_START_WINDOW_S` and for the same reason: a
    #: level from an outage longer than this would make the first live sample
    #: look like a step, and a level that stale is not evidence about the house
    #: any more.  Three missed writes of P2's 10-minute interval also land here.
    _RESTORE_WINDOW_S = _WARM_START_WINDOW_S

    def _restore_reader_state(self) -> tuple[str, ...]:
        """Restore P2 (and prime P3) from the persisted reader-state blob.

        With ``raw_capture_days: 0`` -- the production default, ADR-0042 -- there
        is no ``ct_samples`` history, so this blob is the *only* restart evidence
        and the only thing that keeps P3 from re-learning σ for ~19 minutes
        (ADR-0048).  Restore is per reader and deliberately conservative:

        * only readers that are still configured and enabled are restored
          (this runs after :meth:`_apply_disabled_sensors`, like the warm start);
        * an entry whose newest observation is older than
          :attr:`_RESTORE_WINDOW_S` is ignored, so the reader warms up normally;
        * a missing, corrupt, truncated or wrong-version blob is ignored and the
          reader warms up normally -- never an error at startup.

        Returns the reader ids actually restored.  Runs once, before ingestion.
        """
        repo = getattr(getattr(self.db, "repos", None), "samples", None)
        getter = getattr(repo, "get_reader_state", None)
        entities = getattr(getattr(self.db, "repos", None), "entities", None)
        if getter is None or entities is None:
            return ()
        try:
            blob = getter()
        except Exception:  # noqa: BLE001 - a read failure means "no state"
            log.debug("reader-state read failed", exc_info=True)
            return ()
        if not blob:
            return ()
        try:
            allowed = self._restorable_readers(entities)
        except Exception:  # noqa: BLE001 - restore is best effort
            log.debug("reader-state endpoint read failed", exc_info=True)
            return ()
        if not allowed:
            return ()
        now = self._clock()
        try:
            restored = self.reader_state.restore_readers(
                blob, allowed, now=now, max_age_s=self._RESTORE_WINDOW_S
            )
        except Exception:  # noqa: BLE001 - a bad blob never stops startup
            log.debug("reader-state blob was not restored", exc_info=True)
            return ()
        rejected = len(allowed) - len(restored)
        for reader in restored:
            self.change_detector.prime(reader, self.reader_state.samples_seen(reader))
            state = self.reader_state.reader_state(reader)
            newest = None if state is None else (state.observed_at or state.last_confirmed_at)
            if newest is not None:
                last = self._reader_last_seen.get(reader)
                self._reader_last_seen[reader] = newest if last is None else max(last, newest)
        if restored:
            log.info(
                "reader state restored for %d readers (%d not restored)",
                len(restored),
                rejected,
            )
        return tuple(restored)

    def _restorable_readers(self, entities: Any) -> tuple[str, ...]:
        """Reader ids a restore may touch: configured, enabled, not disabled off."""
        disabled = getattr(self, "disabled_sensors", DisabledSensors())
        out: list[str] = []
        for row in entities.endpoints(enabled_only=True):
            reader = str(row["endpoint_id"])
            if reader in disabled.endpoint_ids:
                continue
            out.append(reader)
        return tuple(out)

    def _persist_reader_state(self, *, force: bool = False) -> bool:
        """Write P2's snapshot to ``engine_state`` (background job, throttled).

        Bounded and infrequent by construction: the blob is a few KB per reader
        (the ring is capped by age and count) and P2's own
        ``should_persist``/``mark_persisted`` 10-minute deadline gates the write,
        so a busy house costs one short transaction every 10 minutes.  Called
        from the maintenance loop and from :meth:`stop`, never from the O(1) fast
        path, and never on the asyncio loop (ADR-0033, DEC-37).  ``force`` skips
        the deadline for the shutdown write, which must keep the tail.

        Returns ``True`` when a write happened.  A failure is logged and
        swallowed: degraded, never a crash loop.
        """
        repo = getattr(getattr(self.db, "repos", None), "samples", None)
        putter = getattr(repo, "put_reader_state", None)
        store = getattr(self, "reader_state", None)
        if putter is None or store is None:
            return False
        now = self._clock()
        if not force and not store.should_persist(now):
            return False
        if not store.readers():
            # Nothing to say: do not overwrite a good blob with an empty one.
            return False
        try:
            blob = store.snapshot_state()
        except Exception:  # noqa: BLE001 - a snapshot failure must not abort a job
            log.warning("reader-state snapshot failed", exc_info=True)
            return False
        try:
            putter(blob)
        except Exception:  # noqa: BLE001 - degraded, never a crash loop
            log.warning("reader-state persist failed", exc_info=True)
            return False
        store.mark_persisted(now)
        return True

    def _persist_reader_state_on_shutdown(self) -> None:
        """Keep the tail of P2 at shutdown.

        Every sample is already ingested by now, so this snapshot is the newest
        one a restart can resume from, and skipping it would restore the very
        blind window this exists to remove.  It is forced past P2's 10-minute
        deadline, runs after the workers are stopped (nothing can be mid-ingest),
        and is one bounded write -- the same shape as
        :meth:`_persist_structure_memory` on the line above it in :meth:`stop`.
        """
        self._persist_reader_state(force=True)

    def _warm_start_readers(self) -> None:
        """Seed P2 from recently stored readings so P3 is not blind after a restart."""
        samples_repo = getattr(getattr(self.db, "repos", None), "samples", None)
        entities = getattr(getattr(self.db, "repos", None), "entities", None)
        recent = getattr(samples_repo, "recent_readings", None)
        if recent is None or entities is None:
            return
        since = self._clock() - timedelta(seconds=self._WARM_START_WINDOW_S)
        limit = int(self.change_detector.config.sigma_warmup_samples) + 16
        seeded = 0
        try:
            endpoints = entities.endpoints(enabled_only=True)
        except Exception:  # noqa: BLE001 - warm start is best effort
            return
        for row in endpoints:
            reader = str(row["endpoint_id"])
            try:
                readings = recent(reader, since=since, limit=limit)
            except Exception:  # noqa: BLE001
                continue
            for reading in readings:
                self.reader_state.add(reading)
                last = self._reader_last_seen.get(reader)
                at = reading.observed_at
                self._reader_last_seen[reader] = at if last is None else max(last, at)
            if readings:
                # Prime with what P2 actually holds, not with the number of rows
                # offered: after a restore those rows are already counted, and a
                # re-offered backfill must not inflate the σ warm-up gate.
                self.change_detector.prime(reader, self.reader_state.samples_seen(reader))
                seeded += 1
        if seeded:
            log.info("warm start: seeded %d readers from stored readings", seeded)

    def _bind_ha_ingestion(self) -> None:
        """Give the production HA source its P1 seam from the S13 repositories.

        ``HASource.from_config`` runs before the database services exist, so it
        had no revision lookup: the normalizer was never built and every reading
        was dropped.  It also derived reader ids from entity ids, while discovery
        names endpoints independently (``sensor.x_ct1_power`` -> ``vec_2_l1``).
        """
        bind = getattr(self.hasource, "bind_ingestion", None)
        entities = getattr(getattr(self.db, "repos", None), "entities", None)
        if bind is None or entities is None:
            return
        bind(
            revision_lookup=_RevisionLookup(entities),
            link_lookup=entities,
            candidate_ring=self.candidate_ring,
            reader_resolver=_EndpointResolver(entities, clock=self._clock),
        )
        # ADR-0044: bind the companion store and the declared V/I/PF entity ids
        # so the source routes companion state changes to their owning reader.
        from ..ingestion.companions import CompanionStore

        if getattr(self, "companion_store", None) is None:
            self.companion_store = CompanionStore()
        self.hasource.companion_store = self.companion_store
        self._factor_job_enabled = True
        self._refresh_companion_declarations()

    def _endpoint_companion_declarations(self) -> dict[str, dict[str, str | None]]:
        """Latest revision's companion entity ids per endpoint (ADR-0044)."""
        entities = getattr(getattr(self.db, "repos", None), "entities", None)
        if entities is None:
            return {}
        declarations: dict[str, dict[str, str | None]] = {}
        try:
            for endpoint in entities.endpoints(enabled_only=True):
                reader = str(endpoint["endpoint_id"])
                revisions = entities.revisions(reader)
                if not revisions:
                    continue
                latest = max(revisions, key=lambda r: int(r["revision"]))
                declaration = {
                    field: latest.get(field)
                    for field in ("voltage_entity_id", "current_entity_id", "power_factor_entity_id")
                    if latest.get(field)
                }
                if declaration:
                    declarations[reader] = declaration
        except Exception:  # noqa: BLE001 - declarations are best effort (never crash ingestion)
            log.debug("companion declaration read failed", exc_info=True)
        return declarations

    def _refresh_companion_declarations(self) -> None:
        """Re-publish declared companion routing to the HA source."""
        setter = getattr(self.hasource, "set_companion_declarations", None)
        if setter is None:
            return
        try:
            setter(self._endpoint_companion_declarations())
        except Exception:  # noqa: BLE001 - a rebind must never break ingestion
            log.debug("companion declaration bind failed", exc_info=True)

    def _declared_single_subject_pairs(self) -> frozenset[tuple[str, str]]:
        """``{(reader_id, subject_id)}`` for declared single-subject endpoints.

        DEC-05 / HB §8.5: MEASURED is only legal for an S13 endpoint whose
        current scope is ``single_subject``, is not rejected, and names that
        subject.  This is the same declaration check the steady refresh uses in
        :meth:`_single_subject_of`, factored out so the event path and the
        steady path pass the *same* evidence to I7.  A circuit CT never gains a
        pair here automatically; a user must declare and confirm its scope.
        """
        # One registry read per clock instant: the steady pass asks once per
        # reader, and each ask opened a fresh SQLite reader connection.
        clock = getattr(self, "_clock", None)
        if clock is None:
            return self._declared_single_subject_pairs_uncached()
        now = clock()
        cached = getattr(self, "_declared_pairs_cache", None)
        if cached is not None and cached[0] == now:
            return cached[1]
        result = self._declared_single_subject_pairs_uncached()
        self._declared_pairs_cache = (now, result)
        return result

    def _declared_single_subject_pairs_uncached(self) -> frozenset[tuple[str, str]]:
        entities = getattr(getattr(self.db, "repos", None), "entities", None)
        if entities is None:
            return frozenset()
        try:
            endpoints = entities.endpoints()
        except Exception:  # noqa: BLE001 - no declaration registry: nothing declared
            return frozenset()
        pairs: set[tuple[str, str]] = set()
        for endpoint in endpoints:
            if str(endpoint.get("scope")) != "single_subject":
                continue
            if str(endpoint.get("scope_status")) == "rejected":
                continue
            subject_id = endpoint.get("scope_subject_id")
            if not subject_id:
                continue
            pairs.add((str(endpoint["endpoint_id"]), str(subject_id)))
        return frozenset(pairs)

    def _single_subject_of(
        self, reader: str, map_view: Any, parents: set[str]
    ) -> tuple[tuple[str, str], ...]:
        """``(subject,)`` when ``reader`` is a declared single-subject endpoint.

        DEC-05: a single-subject scope is a property the *endpoint declares*
        (a smart plug, an appliance monitor) and a circuit CT never gets it
        automatically.  So the S13 endpoint must declare
        ``scope=single_subject`` (not rejected) naming the subject, that subject
        must be the one mapped on the reader, and the reader must contain no
        other reader.  Any other reader gets no subjects in the steady pass:
        its absolute level also carries loads no subject explains, so solving
        it in absolute mode would attribute them (DEC-14 / HB §8.5).
        """
        if reader in parents:
            return ()
        declared = self._declared_single_subject_pairs()
        subjects = tuple(map_view.subjects_on(reader))
        if len(subjects) != 1:
            return ()
        if (reader, subjects[0][1]) not in declared:
            return ()
        if map_view.most_specific_reader(subjects[0]) != reader:
            return ()
        return subjects

    def tick_groups(self, now: datetime | None = None) -> list[EventGroup]:
        """Advance P5's group lifecycle on the injected clock (HB §12.3).

        Quiet MATCHING groups become CONFIRMED and HA-only groups with no watts
        become UNRESOLVED.  A newly CONFIRMED group is re-delivered to the event
        loop so the published result carries the confirmed status (and the L6
        learning gate, which only accepts CONFIRMED results, can open).  The
        HA-only UNRESOLVED close re-delivery is P5's ``on_ha_group`` callback
        (wired to :meth:`on_group_ready`), not a second delivery here.
        """
        tick_at = now if now is not None else self._clock()
        # P4 window close (Z8): a window whose post-window expired is FINAL, so
        # its one live evidence row is marked finalized.  Without this tick the
        # evidence row stayed PROVISIONAL forever (finalized=0 on every row).
        try:
            engine = self.grouping_engine
            is_open = (
                engine.is_evidence_open
                if engine is not None and hasattr(engine, "is_evidence_open")
                else None
            )
            self.window_collector.tick(tick_at, is_open=is_open)
        except Exception:  # noqa: BLE001 - window bookkeeping must not stop groups
            log.debug("window close tick failed", exc_info=True)
        if self.grouping_engine is None:
            return []
        changed = self.grouping_engine.tick(tick_at)
        for group in changed:
            if group.status == EventGroupStatus.CONFIRMED:
                self.on_group_ready(group)
        return changed

    def _steady_views(self) -> tuple[Any, Any, Any, set[str]] | None:
        if self.version_service is None:
            return None
        versions = self.version_service.current()
        topo_view = self.version_service.topology_view(versions.topology_version_id)
        map_view = self.version_service.mapping_view(versions.mapping_version_id)
        parents = {
            str(e.source_endpoint_id)
            for e in topo_view.edges()
            if str(getattr(e.relation, "value", e.relation)) == "contains"
        }
        return versions, topo_view, map_view, parents

    def _steady_target(
        self, reader: str, map_view: Any, parents: set[str]
    ) -> tuple[tuple[tuple[str, str], ...], str | None]:
        """What an exclusive reader *measures*: ``(subjects, group_id)``.

        * a single-subject DIRECT endpoint (a smart plug) measures its subject;
        * a reader whose mapped subjects are exactly the members of one
          established group (and on no other reader) measures that group's sum
          — the HB §21.7 group estimate, live, for two loads on one CT.

        Any other reader returns ``((), None)``: its absolute level also carries
        loads no subject explains (DEC-14 / HB §8.5).
        """
        single = self._single_subject_of(reader, map_view, parents)
        if single:
            return single, None
        if reader in parents:
            return (), None
        subjects = tuple(map_view.subjects_on(reader))
        if len(subjects) < 2:
            return (), None
        ids = {sid for _kind, sid in subjects}
        for group_id, members in self._established_groups.items():
            if set(members) == ids and all(
                map_view.most_specific_reader(s) == reader for s in subjects
            ):
                return subjects, group_id
        return (), None

    def _steady_publish(
        self,
        reader: str,
        reading: Any,
        subjects: tuple[tuple[str, str], ...],
        group_id: str | None,
        views: tuple[Any, Any, Any, set[str]],
        now: datetime,
    ) -> None:
        versions, topo_view, map_view, _parents = views
        operator = build_observation_operator(topo_view, map_view, None, (reader,), subjects, now)
        if group_id is not None:
            # The group's current sum is the exclusive reader's level above the
            # level it had with the group off (other loads on the reader are
            # never attributed to the group).  Unknown off-level: no claim.
            off = self._group_off_level.get(group_id)
            if off is None:
                return
            members = self._established_groups[group_id]
            # Within the reader's noise of the off level the group is off: its
            # sum is floored at that noise σ (design §3, σ_min = 1 W) — never a
            # negative sum and never an exact 0 W, which would pin the
            # unidentified members to a zero-width [0, 0] interval.
            sigma = self.reader_state.sigma(reader) or 1.0
            current = max(float(reading.value) - off, float(sigma))
            established: Any = _LiveEstablished({group_id: members}, {group_id: current})
        else:
            established = _StaticEstablished()
        result = infer_steady(
            {reader: reading}, operator, self.model_registry_v3, self.unknown_prior,
            established, versions, self._clock,
            declared_single_subject=self._declared_single_subject_pairs(),
        )
        self.infer_steady_calls += 1
        self._note_inference_run(getattr(result, "computed_at", now))
        if subjects:
            self._last_direct_w[reader] = float(reading.value)
            self._exclusive_readers().add(reader)
        self._last_steady_at[reader] = now
        self._publish_group_result(_steady_group(result, now), result, {"operator": operator})

    def _steady_retract_measured(
        self, reader: str, views: tuple[Any, Any, Any, set[str]], now: datetime
    ) -> None:
        """A silent or excluded exclusive reader: its subjects become UNKNOWN.

        What an exclusive reader *measured* is only as current as the reader
        (HB §18 / AT-17): once it is missing, or D3 excludes it, the subjects it
        measured are re-published once as UNKNOWN with null power and null
        bounds -- never left at the last value and never a fabricated 0 W.
        The next usable reading re-publishes them (``_last_direct_w`` is
        cleared, so the >3σ gate does not hold the old value back).
        """
        if reader not in self._last_direct_w:
            return
        subjects, group_id = self._steady_target(reader, views[2], views[3])
        del self._last_direct_w[reader]
        if not subjects or group_id is not None:
            return
        from ..contracts import (
            Bounds,
            ConfidenceVectorV3,
            DeviceEstimate,
            EstimateStatus,
            IdentifiabilityStatus,
            InferenceMethod,
        )

        versions, topo_view, map_view, _parents = views
        estimates = [
            DeviceEstimate(
                subject_kind=kind,
                subject_id=subject_id,
                point_w=None,
                bounds=Bounds(lower_w=None, upper_w=None, basis="reader_ceiling"),
                status=EstimateStatus.UNKNOWN,
                identifiability=IdentifiabilityStatus.INSUFFICIENT_EVIDENCE,
                method=InferenceMethod.NONE,
                confidence=ConfidenceVectorV3(),
                source_reader_ids=[reader],
                evidence_refs=[],
                versions=versions,
                updated_at=now,
            )
            for kind, subject_id in subjects
            if kind == "device"
        ]
        if not estimates:
            return
        result = JointInferenceResult(
            status=EventGroupStatus.PROVISIONAL,
            device_estimates=estimates,
            group_estimates=[],
            unknown_estimates=[],
            candidates=[],
            matches={},
            residual_w_by_reader={},
            versions=versions,
            computed_at=now,
        )
        operator = build_observation_operator(topo_view, map_view, None, (reader,), subjects, now)
        self._last_steady_at[reader] = now
        self._publish_group_result(_steady_group(result, now), result, {"operator": operator})

    def _note_group_off_levels(self, group: EventGroup) -> None:
        """Record, per established group, its exclusive reader's group-off level.

        An event moves the reader by the group's step: after an ON step
        (``delta > 0``) the off level is the held level minus the step; after an
        OFF step it is the held level itself.
        """
        views = self._steady_views()
        if views is None:
            return
        now = self._clock()
        for delta in group.reader_deltas:
            if delta.delta_w is None:
                continue
            _subjects, group_id = self._steady_target(delta.reader_id, views[2], views[3])
            if group_id is None:
                continue
            held = self.reader_state.held(delta.reader_id, now).value
            if held is None:
                continue
            step = float(delta.delta_w)
            self._group_off_level[group_id] = float(held) - step if step > 0 else float(held)

    def _refresh_measured_readers(self, readers: Sequence[str]) -> None:
        """After an event result, re-publish what exclusive readers measure.

        Event inference publishes *deltas* (I3 delta mode); for a subject or
        group that an exclusive reader measures, the snapshot's current value is
        the reader's held level, so it is re-published from the steady solve
        right away instead of waiting for the next heartbeat.
        """
        views = self._steady_views()
        if views is None:
            return
        now = self._clock()
        with self._publish_lock:
            for reader in dict.fromkeys(readers):
                subjects, group_id = self._steady_target(reader, views[2], views[3])
                if not subjects:
                    continue
                reading = self.reader_state.held(reader, now)
                if reading.value is None:
                    continue
                self._steady_publish(reader, reading, subjects, group_id, views, now)

    #: Short bounded debounce for an exclusive measured reader's changed level
    #: (dev.68).  A measured plug moving 0.2 -> 0.1 W must publish promptly
    #: instead of waiting ``steady_heartbeat_s`` (60 s); the global heartbeat is
    #: untouched.  Coalesces rapid oscillation and ignores sub-1e-6 jitter.
    _steady_wake_debounce_s = 1.0

    def _exclusive_readers(self) -> set[str]:
        """The readers ever published as exclusive measured endpoints.

        Lazily created so a test-double core built with ``object.__new__``
        (skipping ``__init__``) still works on the steady publish/wake paths.
        """
        readers = getattr(self, "_ever_exclusive_readers", None)
        if readers is None:
            readers = set()
            self._ever_exclusive_readers = readers
        return readers

    def _canonical_held(self, at: datetime) -> dict[str, Any]:
        """Held readings with exclusive measured readers pinned to one truth.

        Dev.68: between a reading arriving and its steady wake publishing, an
        event-style publish must not overlay the newer held value onto the
        older published point/cells/residuals.  For an exclusive measured
        reader, the published level (``_last_direct_w``) is the canonical held
        value until the wake/steady pass republishes the new level; a retracted
        reader (no published level) has no numeric reading claim.  Every other
        reader keeps its raw held reading unchanged.
        """
        raw = self.reader_state.held_all(at)
        exclusive_readers = self._exclusive_readers()
        if not exclusive_readers:
            return raw
        held = dict(raw)
        for reader in exclusive_readers:
            reading = raw.get(reader)
            if reading is None:
                continue
            published_value = self._last_direct_w.get(reader)
            if published_value is None:
                # A retracted exclusive reader has no numeric claim until the
                # wake/steady pass republishes its next reading.
                held[reader] = replace(reading, value=None, state="missing")
            elif (
                reading.value is None
                or abs(float(reading.value) - float(published_value)) > 1e-6
            ):
                held[reader] = replace(reading, value=float(published_value))
        return held

    def _steady_wake_candidates(self, at: datetime) -> list[str]:
        """Exclusive readers whose held level changed past the debounce.

        Cheap pre-filter: only readers this runtime has published as exclusive
        measured endpoints are inspected, and an unchanged level (within 1e-6)
        is skipped before any topology/mapping lookup (dev.68).
        """
        excluded = self._excluded_readers()
        last_by_reader = dict(self._last_direct_w)
        candidates: list[str] = []
        for reader in list(self._exclusive_readers()):
            if reader in excluded:
                continue
            reading = self.reader_state.held(reader, at)
            if reading.value is None or reading.state != "held":
                continue
            last = last_by_reader.get(reader)
            if last is not None and abs(float(reading.value) - last) <= 1e-6:
                continue
            observed = reading.held_since
            if (
                observed is not None
                and (at - observed).total_seconds() < self._steady_wake_debounce_s
            ):
                continue
            candidates.append(reader)
        return sorted(candidates)

    def _steady_wake_needed(self, at: datetime) -> bool:
        candidates = self._steady_wake_candidates(at)
        if not candidates:
            return False
        views = self._steady_views()
        if views is None:
            return False
        for reader in candidates:
            try:
                subjects, _group_id = self._steady_target(reader, views[2], views[3])
            except Exception:  # noqa: BLE001 - never wake on a classification failure
                continue
            if subjects:
                return True
        return False

    def _steady_wake(self, at: datetime) -> int:
        """Promptly republish a changed exclusive measured reader's level.

        Dev.68: a reading change on an exclusive reader (declared single-subject
        smart plug, or a reader that measures one established group) wakes the
        steady publish path on ``_steady_wake_debounce_s`` rather than waiting
        for the 60 s staleness heartbeat.  Only an exclusive reader is claimed:
        non-exclusive circuit CTs keep their 3σ gate and heartbeat cadence.
        An unchanged level or sub-1e-6 float jitter publishes nothing; a
        retracted reader (no ``_last_direct_w``) republishes numeric again.
        Never increments the heartbeat counter, and ``_last_steady_at`` is
        updated only inside the steady publish itself.
        """
        candidates = self._steady_wake_candidates(at)
        if not candidates:
            return 0
        views = self._steady_views()
        if views is None:
            return 0
        published = 0
        with self._publish_lock:
            for reader in candidates:
                try:
                    subjects, group_id = self._steady_target(reader, views[2], views[3])
                except Exception:  # noqa: BLE001 - classification failure: no wake
                    continue
                if not subjects:
                    continue
                reading = self.reader_state.held(reader, at)
                if reading.value is None or reading.state != "held":
                    continue
                last = self._last_direct_w.get(reader)
                if last is not None and abs(float(reading.value) - last) <= 1e-6:
                    continue
                observed = reading.held_since
                if (
                    observed is not None
                    and (at - observed).total_seconds()
                    < self._steady_wake_debounce_s
                ):
                    continue
                self._steady_publish(reader, reading, subjects, group_id, views, at)
                published += 1
        return published

    def _steady_pass(self) -> None:
        """Run one steady pass: group lifecycle, measured readers, >3σ changes."""
        now = self._clock()
        self.tick_groups(now)
        self._steady_solve(now)
        self._schedule_factor_inference(now)

    #: Live factor inference (E5 §3) runs at most hourly on the background
    #: executor, off the steady/asyncio path.
    _FACTOR_INFERENCE_EVERY_S = 3600.0

    def _schedule_factor_inference(self, now: datetime | None = None) -> None:
        """Submit the hourly companion-based factor-inference job (E5 §3)."""
        if getattr(self, "companion_store", None) is None:
            return
        # Replay drives companions deterministically through its own factor
        # source (factors.json); the live job only runs for production wiring.
        if not getattr(self, "_factor_job_enabled", False):
            return
        now = now or self._clock()
        last = getattr(self, "_last_factor_inference_at", None)
        if last is not None and 0.0 <= (now - last).total_seconds() < self._FACTOR_INFERENCE_EVERY_S:
            return
        self._last_factor_inference_at = now
        self.submit_background(self._run_factor_inference, now)

    def _run_factor_inference(self, now: datetime, *, budget: Any = None) -> dict[str, Any]:
        """The real factor-inference job body (BackgroundExecutor, DEC-37)."""
        from ..electrical.factor_inference import infer_factors_job

        reader_rows = self._factor_inference_reader_rows()
        return infer_factors_job(
            self.companion_store,
            reader_rows,
            factors_repo=getattr(getattr(self.db, "repos", None), "factors", None),
            now=now,
            last_run=getattr(self, "_last_factor_inference_done", None),
            budget=budget,
        )

    def _factor_inference_reader_rows(self) -> list[dict[str, Any]]:
        """Endpoints with companions plus their held power samples for inference.

        The companion ring holds V/I/PF; the power series comes from the
        reader's recent held values (the structure memory's aligned series is
        the aligned source, but a plain sample list is enough for the hourly
        ratio).  No per-fold work is done here -- it is only called by the
        hourly background job.
        """
        entities = getattr(getattr(self.db, "repos", None), "entities", None)
        if entities is None:
            return []
        declarations = self._endpoint_companion_declarations()
        rows: list[dict[str, Any]] = []
        store = getattr(self, "companion_store", None)
        for endpoint in entities.endpoints(enabled_only=True):
            reader = str(endpoint["endpoint_id"])
            if reader not in declarations:
                continue
            power_rows: list[dict[str, Any]] = []
            if store is not None:
                for stamp, watts in store.power_ring(reader):
                    power_rows.append(
                        {"t": datetime.fromtimestamp(stamp, UTC).isoformat(), "v": watts}
                    )
            rows.append({"endpoint_id": reader, "power_rows": power_rows})
        return rows

    def _steady_solve(self, now: datetime | None = None) -> None:
        """The solving half of a steady pass (off the asyncio loop in production).

        Each published reader runs ``infer_steady`` plus a full publish (record,
        matrix, residuals, snapshot) -- far too much to run inline on the loop
        that also answers ``/health`` and reads the HA WebSocket.
        """
        now = now if now is not None else self._clock()
        views = self._steady_views()
        if views is None:
            return
        excluded = self._excluded_readers()
        with self._publish_lock:
            for reader in self.reader_state.readers():
                reading = self.reader_state.held(reader, now)
                sigma = self.reader_state.sigma(reader)
                baseline = self.reader_state.baseline(reader)
                if reading.value is None or reading.state != "held" or reader in excluded:
                    # Not a usable reading: what it measured is retracted, never
                    # re-solved from a stale/excluded value (HB §18).
                    self._steady_retract_measured(reader, views, now)
                    continue
                if sigma is None or baseline is None:
                    continue
                subjects, group_id = self._steady_target(reader, views[2], views[3])
                if subjects:
                    # An exclusive reader *measures* its subject (or group):
                    # publish every changed level — a measured smart plug
                    # moving 0.2 → 0.1 W is a real change, not noise to hold
                    # back with the 3σ non-exclusive gate (dev.67 E1). Only an
                    # unchanged level is skipped.
                    last_value = self._last_direct_w.get(reader)
                    if (
                        last_value is not None
                        and abs(reading.value - last_value) <= 1e-6
                    ):
                        continue
                    self._steady_publish(reader, reading, subjects, group_id, views, now)
                    continue
                if abs(reading.value - baseline) <= 3.0 * sigma:
                    continue
                last = self._last_steady_at.get(reader)
                if last is not None and (now - last).total_seconds() < self.config.steady_heartbeat_s:
                    continue
                self._steady_publish(reader, reading, (), None, views, now)

        # Heartbeat publishes staleness only (DEC-14); no full solve.
        self.heartbeats += 1
        self._stale_sources = stale_sources_from_quality(self.latest_quality)

    # -- background jobs --------------------------------------------------- #

    def submit_background(self, fn: Any, *args: Any, **kwargs: Any) -> Any:
        """Submit one chunked job to the single background executor."""
        if self.background_executor is None:
            return None
        return self.background_executor.submit(fn, *args, **kwargs)

    def drain_background(self, *, timeout: float | None = None) -> None:
        """Drive the runtime's own background executor synchronously.

        Used by a deterministic harness (no wall clock is read): it waits for
        every job submitted so far, so ledger folds, detector cycles and L7
        reconciliation settle before the caller inspects state.  Jobs are the
        runtime's real ones -- this method never computes a result itself.
        """
        executor = self.background_executor
        if executor is None:
            return
        # Snapshot the pending futures under the executor's lock, then wait for
        # each.  New jobs submitted by a running job are drained by a later call.
        with executor._lock:
            pending = list(executor._jobs)
        for future in pending:
            try:
                future.result(timeout=timeout)
            except Exception:  # noqa: BLE001 - a job error is already logged
                continue

    def run_self_heal_cycle(self) -> tuple[Any, ...]:
        """Run one real T7 detector+workflow cycle synchronously (harness seam).

        The production self-heal loop is timer driven; a deterministic harness
        calls this to drive the same job the loop would submit.  All detection
        still happens in :func:`detect_inferred_changes` on the executor path.
        """
        return self._self_heal_cycle()

    def fold_groups(self, groups: Sequence[EventGroup]) -> None:
        """Drive the real T5 ledger fold on P5's finalized groups (harness seam).

        The runtime folds each group when P5 confirms it; a replay that ends
        before its last groups went quiet feeds them through this method, which
        submits the runtime's own ``_fold_group_ledger`` job -- no result is
        computed here.
        """
        for group in groups:
            # The runtime folds a group once, when it is CONFIRMED (FINAL); the
            # ledger deduplicates by group id, so a group already folded there
            # is not counted twice and a still-open group is folded now.
            self._schedule_topology_ledger(group)

    # -- topological self-healing (T5 / T7 / L7) --------------------------- #

    def _schedule_topology_ledger(self, group: EventGroup) -> None:
        """P5 ready/revised hook: fold one FINAL group into the ledger off-loop.

        One background job per ready group keeps the fast/event loops O(1).  The
        job is pure (an injected clock) except for its S14 write, which goes
        through the repository's own short transaction (single-writer rule).
        """
        self.submit_background(self._fold_group_ledger, group)

    #: Pre/post windows around a group's onset used to measure a reader's level
    #: change for T5 (a step on a busy feed is often not flagged by P3).
    _T5_PRE_S = 120.0
    _T5_SETTLE_S = 5.0
    _T5_POST_S = 150.0
    #: Median windows either side of a child's *own* step (P3 onset_lo/onset_hi)
    #: for the step-anchored parent measurement: 2-3 samples at the ~15-20 s
    #: cadence of panel CT monitors, short enough that a busy feed's unrelated
    #: changes rarely fall inside.  30 s (2 samples at ~15.7 s): a 45 s window
    #: caught a busy feed's next change about twice as often (real-history
    #: replay: 17 % of true-pair verdicts were conflict at 45 s).
    _T5_ANCHOR_S = 30.0
    #: Without a sample in the pre window the parent's held value counts, if it
    #: was reported within this lookback (a quiet reader only reports changes).
    _T5_HOLD_LOOKBACK_S = 600.0
    #: A group member's step is matched to a recorded P3 step this close in time.
    _T5_STEP_MATCH_S = 900.0
    _T5_STEPS_KEPT = 64
    #: Bound on the ids of HA events already written by ``_persist_ha_events``.
    #: One entry is a UUID-sized string, so 50 000 is a few MB at worst and
    #: covers far more than the events a settled install republishes.
    _PERSISTED_HA_EVENTS_MAX = 50_000

    def _observed_readers(
        self, group: EventGroup | None = None
    ) -> dict[str, Any]:
        """Readers holding a usable reading now, with their noise sigma (T5).

        A reader that is stale, missing or excluded by the D3 quality gate is
        not "observed": its silence is never conflict evidence (HB §18).  With a
        ``group``, each value is ``(sigma, measured_delta)``: the reader's median
        level after the group's onset minus its median level before it, or
        ``None`` when either side has fewer than two samples.  T5 then counts a
        parent as "did not move" only when it was measured flat.
        """
        now = self._clock()
        excluded = set(self._excluded_readers())
        onset = getattr(group, "opened_at", None) if group is not None else None
        out: dict[str, Any] = {}
        for reader in self.reader_state.readers():
            if reader in excluded:
                continue
            held = self.reader_state.held(reader, now)
            if held.value is None or str(held.state) != "held":
                continue
            sigma = self.reader_state.sigma(reader)
            if onset is None:
                out[str(reader)] = sigma
                continue
            out[str(reader)] = (sigma, self._measured_level_change(str(reader), onset))
        return out

    def _factor_registry_for_fold(self, readers: Sequence[str]) -> Any | None:
        """The factor registry over the whole factor table, rebuilt when it changes (P3).

        ``None`` means no factor store: callers then use scale 1.0.  The
        registry's as-of lookups enforce the interval in force at each step;
        only ``applied_by == "monitor"`` factors are reported by the scale
        helper, because engine-applied multipliers are already gone in P1.

        The registry covers **every** CT, not just the ``readers`` of the group
        being folded.  It used to be built from those readers alone and cached
        under the table's row count, so the first fold of a group fixed the
        registry's contents: a factor row for any other reader was invisible for
        the life of the process (the count had not changed since), and a later
        fold of a different reader set could return a registry missing its own
        rows.  The table is append-only and small, so reading it whole is cheap
        and the cache key is the table's own signature.
        """
        factors = getattr(getattr(self.db, "repos", None), "factors", None)
        if factors is None:
            return None
        try:
            signature_fn = getattr(factors, "signature", None)
            signature = tuple(signature_fn()) if signature_fn is not None else None
        except Exception:  # noqa: BLE001 - no factor store: no scaling
            return None
        if (
            self._factor_registry is not None
            and signature is not None
            and signature == self._factor_signature
        ):
            return self._factor_registry
        from ..electrical.factors import FactorRegistry

        try:
            rows = list(factors.all_factors())
        except Exception:  # noqa: BLE001 - a broken store must not abort a fold
            return self._factor_registry
        try:
            registry = FactorRegistry(rows)
        except Exception:  # noqa: BLE001 - invalid intervals: no scaling
            return None
        self._factor_registry = registry
        self._factor_signature = signature
        return registry

    def _factor_scales(
        self, group: EventGroup, readers: Sequence[str]
    ) -> dict[str, float]:
        """child -> 1 / multiplier for a monitor factor at the child's step (P3)."""
        registry = self._factor_registry_for_fold(readers)
        if registry is None:
            return {}
        out: dict[str, float] = {}
        for delta in group.reader_deltas:
            child = str(delta.reader_id)
            interval = self._member_step(group, delta)
            if interval is None:
                continue
            at = interval[1]
            resolution = registry.resolve(child, at)
            if resolution.applied_by != "monitor" or resolution.factor is None:
                continue
            multiplier = float(resolution.factor.multiplier)
            if multiplier > 0 and multiplier != 1.0:
                out[child] = 1.0 / multiplier
        return out

    def _declared_topology_constraints(
        self,
    ) -> tuple[frozenset[frozenset[str]], dict[str, str]]:
        """In-force declared pairs and SAME_CONDUCTOR aliases, cached by version id (P4).

        Returns ``(pairs, alias_canonical)`` from the active topology version.
        A SAME_CONDUCTOR edge is stored canonical -> alias (source = canonical
        conductor, target = alias); legacy ``alias_of_ct_id`` rows are
        normalised at read time.  ``alias_canonical`` maps an alias reader to
        its canonical reader; the caller uses it to suppress the alias while
        the canonical reports a value.
        """
        triple = None
        version_id: str | None = None
        service = getattr(self, "version_service", None)
        if service is not None:
            try:
                triple = service.current()
                version_id = getattr(triple, "topology_version_id", None)
            except Exception:  # noqa: BLE001 - no version: no declared constraints
                pass
        cached = getattr(self, "_declared_constraints_cache", None)
        if cached is not None and cached[0] == version_id:
            return cached[1]
        pairs: set[frozenset[str]] = set()
        aliases: dict[str, str] = {}
        edges: Sequence[Any] = ()
        if service is not None and version_id is not None:
            try:
                edges = tuple(service.topology_view(version_id).edges())
            except Exception:  # noqa: BLE001 - no view: nothing declared
                edges = ()
        for edge in edges:
            relation = str(getattr(edge.relation, "value", edge.relation))
            lifecycle = str(getattr(edge.lifecycle, "value", edge.lifecycle))
            if lifecycle not in ("structural", "confirmed"):
                continue
            # Installer declarations and legacy pointer migration rows
            # constrain T5.  Inferred SAME_CONDUCTOR / PAIRED_LEG edges are
            # evidence the ledger may still revise: inferred aliases reach
            # this separately via ``_inferred_alias_constraints`` once
            # STRUCTURAL.
            if str(getattr(edge, "declared_by", "")) not in ("user", "migration"):
                continue
            source, target = str(edge.source_endpoint_id), str(edge.target_endpoint_id)
            if source == target:
                continue
            if relation in ("paired_leg", "same_conductor"):
                pairs.add(frozenset((source, target)))
            if relation == "same_conductor":
                # SAME_CONDUCTOR is stored canonical -> alias (source =
                # canonical conductor, target = alias); legacy
                # ``alias_of_ct_id`` rows are normalised at read time to the
                # same direction.  Never pick the canonical by id order:
                # suppressing the wrong member would hide a real panel CT as a
                # parent.
                aliases[target] = source
        result = (frozenset(pairs), aliases)
        self._declared_constraints_cache = (version_id, result)
        return result

    #: A declared alias stays out of CONTAINS while its canonical reader has a
    #: sample within ``max(MIN, FACTOR x the slower of the two cadences)``.
    _ALIAS_STALE_FACTOR = 3.0
    _ALIAS_STALE_MIN_S = 120.0

    def _fresh_canonicals(self, aliases: Mapping[str, str]) -> frozenset[str]:
        """Canonical readers of declared aliases that reported recently (P4).

        Freshness is time-based, not "stepped in this group": a slow alias
        (one sample per ~100 s) almost never steps in the same group as its
        fast canonical, so the per-group test let the alias collect CONTAINS
        evidence as a parent of the canonical's own children.
        """
        if not aliases:
            return frozenset()
        now = self._clock()
        fresh: set[str] = set()
        for alias, canonical in aliases.items():
            cadence = max(
                self._parent_sample_interval_uncapped(canonical),
                self._parent_sample_interval_uncapped(alias),
            )
            window = max(self._ALIAS_STALE_MIN_S, self._ALIAS_STALE_FACTOR * cadence)
            try:
                recent = self.reader_state.window(canonical, now - timedelta(seconds=window), now)
            except Exception:  # noqa: BLE001 - unknown reader: not fresh
                recent = ()
            if any(sample.active_power_w is not None for sample in recent):
                fresh.add(canonical)
        return frozenset(fresh)

    def _parent_sample_interval_uncapped(self, reader: str) -> float:
        cadence = getattr(self.reader_state, "cadence", None)
        info = None if cadence is None else cadence(reader)
        seconds = getattr(info, "seconds", None)
        return float(seconds) if isinstance(seconds, (int, float)) and seconds > 0 else 0.0

    def _typical_levels(self, window_s: float = 600.0) -> dict[str, float]:
        """Median absolute power per reader over the recent window (T5 tie-break).

        A direct parent carries no more power than the feed above it, so T5
        keeps the lowest-level confirmed parent of a child and demotes the
        transitive grandparent edges to soft alternatives.
        """
        now = self._clock()
        since = now - timedelta(seconds=window_s)
        levels: dict[str, float] = {}
        for reader in self.reader_state.readers():
            values = [
                abs(s.active_power_w)
                for s in self.reader_state.window(reader, since, now)
                if s.active_power_w is not None
            ]
            if len(values) >= 3:
                levels[str(reader)] = float(statistics.median(values))
        return levels

    def _measured_level_change(self, reader: str, onset: datetime) -> float | None:
        """Median level after ``onset`` minus median level before it, or None."""
        pre = [
            s.active_power_w
            for s in self.reader_state.window(
                reader, onset - timedelta(seconds=self._T5_PRE_S), onset
            )
            if s.active_power_w is not None
        ]
        post = [
            s.active_power_w
            for s in self.reader_state.window(
                reader,
                onset + timedelta(seconds=self._T5_SETTLE_S),
                onset + timedelta(seconds=self._T5_POST_S),
            )
            if s.active_power_w is not None
        ]
        if len(pre) < 2 or len(post) < 2:
            return None
        return float(statistics.median(post) - statistics.median(pre))

    def _member_step(self, group: EventGroup, delta: Any) -> tuple[datetime, datetime] | None:
        """The P3 step instant (onset_lo, onset_hi) behind one group member.

        The bounded journal is the source of truth (it keeps the reading's own
        onset bounds past the old 64-entry deque); the legacy ``_t5_steps``
        tuples remain a fallback so a core built without a journal still
        answers.  The recorded bounds are returned as P3 stamped them: T5
        measures the parent across the child's *own* samples, which carry the
        same clock, so no alignment is applied here.
        """
        if delta.delta_w is None:
            return None
        reader = str(delta.reader_id)
        journal = getattr(self, "step_journal", None)
        if journal is not None:
            entries = journal.entries(reader)
            if entries:
                ref = getattr(getattr(delta, "evidence_ref", None), "id", None)
                if ref is not None:
                    for entry in reversed(entries):
                        if entry.evidence_id == ref:
                            return entry.onset
                onset = group.opened_at
                best: tuple[float, datetime, datetime] | None = None
                for entry in entries:
                    if entry.delta_w is None:
                        continue
                    if (entry.delta_w > 0) != (float(delta.delta_w) > 0):
                        continue
                    distance = abs((entry.onset_lo - onset).total_seconds())
                    if distance <= self._T5_STEP_MATCH_S and (
                        best is None or distance < best[0]
                    ):
                        best = (distance, entry.onset_lo, entry.onset_hi)
                return None if best is None else (best[1], best[2])
        steps = self._t5_steps.get(reader)
        if not steps:
            return None
        ref = getattr(getattr(delta, "evidence_ref", None), "id", None)
        if ref is not None:
            for evidence_id, lo, hi, _step in reversed(steps):
                if evidence_id == ref:
                    return lo, hi
        # A revised evidence row has a new id: take the same-sign step nearest
        # the group's onset.
        onset = group.opened_at
        best: tuple[float, datetime, datetime] | None = None
        for _evidence_id, lo, hi, step in steps:
            if (step > 0) != (float(delta.delta_w) > 0):
                continue
            distance = abs((lo - onset).total_seconds())
            if distance <= self._T5_STEP_MATCH_S and (best is None or distance < best[0]):
                best = (distance, lo, hi)
        return None if best is None else (best[1], best[2])

    def _child_sample_pair(
        self, child: str, lo: datetime, hi: datetime, delta: float | None = None
    ) -> tuple[float, float] | None:
        """The child's own pre/post sample stamps around its P3 step (E6 §6).

        Identify the pair from the child's own sample ring: the adjacent sample
        values whose difference matches the step delta best.  That is the exact
        sample pair across which a co-sampled parent's change is measured (no
        window, no P6 spread veto).
        """
        import math

        ring = self._sample_stamps.get(child)
        if ring is None:
            return None
        stamps, values = ring.snapshot()
        if len(stamps) < 2:
            return None
        import bisect

        lo_t = lo.timestamp() - 60.0
        hi_t = hi.timestamp() + 60.0
        start = max(1, bisect.bisect_left(stamps, lo_t))
        stop = min(len(stamps), bisect.bisect_right(stamps, hi_t) + 1)
        best: tuple[float, int] | None = None
        for i in range(start, stop):
            if not (math.isfinite(values[i]) and math.isfinite(values[i - 1])):
                continue
            change = values[i] - values[i - 1]
            quality = abs(change - float(delta)) if delta is not None else abs(change)
            if best is None or quality < best[0]:
                best = (quality, i)
        if best is None:
            return stamps[-2], stamps[-1]
        index = best[1]
        return stamps[index - 1], stamps[index]

    def _synchronous_parent_change(
        self, parent: str, pre_t: float, post_t: float
    ) -> float | None:
        """The parent's change across exactly the child's sample pair (E6 §6)."""
        import bisect
        import math

        ring = self._sample_stamps.get(parent)
        if ring is None:
            return None
        stamps, values = ring.snapshot()
        if len(stamps) < 2:
            return None
        before = bisect.bisect_right(stamps, pre_t) - 1
        after = bisect.bisect_left(stamps, post_t)
        if before < 0 or after >= len(stamps) or before > after:
            return None
        if not (math.isfinite(values[before]) and math.isfinite(values[after])):
            return None
        return float(values[after] - values[before])

    def _sync_changes_for_group(
        self, group: EventGroup, cosampled: frozenset[frozenset[str]]
    ) -> dict[str, dict[str, float]]:
        """child -> {co-sampled parent: change across the child's sample pair}."""
        out: dict[str, dict[str, float]] = {}
        if not cosampled:
            return out
        for delta in group.reader_deltas:
            interval = self._member_step(group, delta)
            if interval is None:
                continue
            child = str(delta.reader_id)
            pair = self._child_sample_pair(child, interval[0], interval[1], delta.delta_w)
            if pair is None:
                continue
            pre_t, post_t = pair
            for other in self._sample_stamps:
                if other == child or frozenset((other, child)) not in cosampled:
                    continue
                change = self._synchronous_parent_change(other, pre_t, post_t)
                if change is not None:
                    out.setdefault(child, {})[other] = change
        return out

    def _pulse_evidence_for_group(
        self,
        group: EventGroup,
        cosampled: frozenset[frozenset[str]],
        view: Any | None = None,
    ) -> dict[str, dict[str, list[tuple[str, float, float]]]]:
        """child -> {co-sampled parent: [(verdict, parent_change, child_delta)]}.

        A confirmed single-sample pulse produces two synchronous verdicts (E6 §6).
        A pulse is drained only once it was actually consumed: with no co-sampled
        parent to judge it, it stays in the ring for a later fold (the previous
        code drained the whole tail, so a pulse recorded before its parent had
        enough samples was lost).  The drain is bounded by the fold's own window
        so a pulse stamped after it is left for the fold that covers it.
        """
        out: dict[str, dict[str, list[tuple[str, float, float]]]] = {}
        if not cosampled:
            return out
        from ..electrical.sync_evidence import pulse_verdicts

        readers = {str(delta.reader_id) for delta in group.reader_deltas}
        stamps = []
        for delta in group.reader_deltas:
            interval = self._member_step(group, delta)
            if interval is not None:
                stamps.append(interval[1].timestamp())
        if not stamps:
            stamps = [group.closed_at.timestamp()] if group.closed_at else []
        if not stamps:
            return out
        since = min(stamps) - 120.0
        until = max(stamps) + 120.0
        sigma_floor = float(getattr(view, "sigma_floor_w", 2.0) or 2.0)
        edges = tuple(getattr(view, "edges", ()) or ())
        for child in readers:
            pring = self._pulse_rings.get(child)
            if pring is None:
                continue
            pulses = [p for p in pring.peek(since=since) if p.post_t <= until]
            if not pulses:
                continue
            parents = [
                other
                for other in self._sample_stamps
                if other != child and frozenset((other, child)) in cosampled
            ]
            if not parents:
                # Nothing can judge this pulse yet: keep it for a later fold.
                continue
            for other in parents:
                pring_other = self._sample_stamps[other]
                pstamps, pvalues = pring_other.snapshot()
                sigma = self.reader_state.sigma(other)
                sigma_p = float(sigma) if sigma is not None and sigma > 0 else sigma_floor
                beta = 1.0
                for edge in edges:
                    if (
                        edge.source_endpoint_id == other
                        and edge.target_endpoint_id == child
                        and str(getattr(edge.relation, "value", edge.relation)) == "contains"
                        and edge.beta is not None
                    ):
                        beta = float(edge.beta)
                        break
                for pulse in pulses:
                    # The child's monitor factor is applied exactly once, inside
                    # ``sync_verdict``; the pulse delta is raw as reported.
                    for verdict, change, child_delta in pulse_verdicts(
                        pulse,
                        pstamps,
                        pvalues,
                        sigma_p=sigma_p,
                        beta=beta,
                        sync_scale=self._pulse_factor_scale(child, pulse),
                    ):
                        if verdict == "neutral":
                            continue
                        out.setdefault(child, {}).setdefault(other, []).append(
                            (verdict, change or 0.0, child_delta)
                        )
            pring.drain(since=since, until=until)
        return out

    def _pulse_factor_scale(self, child: str, pulse: Any) -> float:
        """``1 / multiplier`` of the monitor factor in force at the pulse (P3)."""
        registry = self._factor_registry_for_fold((child,))
        if registry is None:
            return 1.0
        try:
            at = datetime.fromtimestamp(float(pulse.post_t), tz=UTC)
            resolution = registry.resolve(child, at)
        except Exception:  # noqa: BLE001 - unknown factor: no scaling
            return 1.0
        if resolution.applied_by != "monitor" or resolution.factor is None:
            return 1.0
        multiplier = float(resolution.factor.multiplier)
        return 1.0 / multiplier if multiplier > 0 and multiplier != 1.0 else 1.0

    #: Cross-device lag: a parent on another physical device may report the step
    #: one sample later.  Start its post window one parent sample interval after
    #: the child's step ``hi`` (capped), so a late step is still measured (P6).
    _T5_PARENT_LAG_CAP_S = 30.0

    def _parent_sample_interval(self, reader: str) -> float:
        """The parent's median sample interval in seconds, capped (P6)."""
        cadence = getattr(self.reader_state, "cadence", None)
        info = None if cadence is None else cadence(reader)
        seconds = getattr(info, "seconds", None)
        if not isinstance(seconds, (int, float)) or seconds <= 0:
            return self._T5_PARENT_LAG_CAP_S
        return min(float(seconds), self._T5_PARENT_LAG_CAP_S)

    def _anchored_level_change(
        self, reader: str, lo: datetime, hi: datetime, *, lag_s: float = 0.0
    ) -> tuple[float, float, float] | None:
        """``reader``'s level change across a step plus its pre/post spread.

        Returns ``(median(post) - median(pre), max(spread_pre, spread_post),
        span_deviation)``.  ``span_deviation`` is the largest deviation from the
        pre-window median of *every* sample from the start of the pre window to
        the end of the post window, the unmeasured gap ``(lo, hi + lag)``
        included.  "The parent did not follow" (conflict) needs the parent flat
        over that whole span: a concurrent change inside the gap, a step the
        parent shows one sample early or late, or a child pulse shorter than
        the post window all leave a net-zero change with flat windows, and
        each read as conflict on true feeders (real-history replay, 2026-11-20).
        The pre window also starts ``lag_s`` earlier so a child that reports a
        sample after its parent is covered symmetrically.
        The spread is what makes "parent flat" mean *flat*, not net zero (spec
        P6): a concurrent opposite step inside the window can net to zero while
        the parent was not flat at all, which proves nothing about containment.

        Samples between ``lo`` and ``hi`` are ambiguous (the step happened
        somewhere in that interval) and are not used.  ``lag_s`` delays the
        start of the post window for a parent on another device (P6).  ``None``
        when there is no post-step sample yet or no level before the step.
        """
        span = timedelta(seconds=self._T5_ANCHOR_S)
        post_start = hi + timedelta(seconds=lag_s)
        post = [
            s.active_power_w
            for s in self.reader_state.window(reader, post_start, post_start + span)
            if s.active_power_w is not None
        ]
        if not post:
            return None
        pre_start = lo - span - timedelta(seconds=lag_s)
        pre = [
            s.active_power_w
            for s in self.reader_state.window(reader, pre_start, lo)
            if s.active_power_w is not None
        ]
        if not pre:
            held = [
                s.active_power_w
                for s in self.reader_state.window(
                    reader, lo - timedelta(seconds=self._T5_HOLD_LOOKBACK_S), lo
                )
                if s.active_power_w is not None
            ]
            if not held:
                return None
            pre = held[-1:]
        change = float(statistics.median(post) - statistics.median(pre))
        # A window is flat only when its samples sit close to the window's own
        # median.  Use the half-range of the middle samples: an ordinary noisy
        # window (a few sigma of Gaussian jitter) stays flat, while a
        # concurrent opposite step inside the window moves a whole cluster of
        # samples away from the median and is revealed (P6).  With only a couple
        # of samples either side, the median-centred extreme is the best
        # available estimate of "not flat".
        pre_med, post_med = statistics.median(pre), statistics.median(post)

        def _spread(values: list[float], median: float) -> float:
            deviations = sorted(abs(float(v) - float(median)) for v in values)
            # Ignore the single largest deviation (a lone noisy sample); a real
            # concurrent step leaves several samples far from the median.
            return float(deviations[-2] if len(deviations) >= 2 else deviations[-1])

        spread = max(_spread(pre, pre_med), _spread(post, post_med))
        every = [
            s.active_power_w
            for s in self.reader_state.window(reader, pre_start, post_start + span)
            if s.active_power_w is not None
        ]
        span_deviation = max((abs(float(v) - float(pre_med)) for v in every), default=0.0)
        return (change, spread, span_deviation)

    def _step_anchored_changes(
        self, group: EventGroup, observed: Mapping[str, Any]
    ) -> tuple[dict[str, dict[str, float]], dict[str, dict[str, tuple[float, float]]]]:
        """child -> {candidate parent: level change}, and child -> parent -> flatness.

        Flatness is ``(window spread, span deviation)`` measured around *that
        child's* step: a parent's flatness is a property of the anchor, so it
        is keyed per child (keyed per parent, the last member of a group
        overwrote every other member's measurement).

        A group's onset can sit a minute or more from a member's step (live:
        -61 s .. +103 s, 10th-90th percentile), so a parent measured around the
        onset mixes in a busy feed's unrelated changes and true parents read
        flat or off-size.  Anchoring on the child's own P3 step removes that.
        The parent's post window starts one of its own sample intervals after
        the child's step (P6) so a device reporting one tick late is still seen.
        """
        out: dict[str, dict[str, float]] = {}
        spreads: dict[str, dict[str, tuple[float, float]]] = {}
        for delta in group.reader_deltas:
            interval = self._member_step(group, delta)
            if interval is None:
                continue
            lo, hi = interval
            child = str(delta.reader_id)
            changes: dict[str, float] = {}
            for reader in observed:
                if reader == child:
                    continue
                result = self._anchored_level_change(
                    str(reader), lo, hi, lag_s=self._parent_sample_interval(str(reader))
                )
                if result is not None:
                    change, spread, span_deviation = result
                    changes[str(reader)] = change
                    spreads.setdefault(child, {})[str(reader)] = (spread, span_deviation)
            if changes:
                out[child] = changes
        return out, spreads

    def _local_step_sigmas(self, group: EventGroup) -> dict[str, float]:
        """child -> its own noise around its step (spread of its pre/post windows).

        The long-run sigma is a MAD over hours, so a load whose noise comes in
        bursts (a plug with a fluctuating appliance) reads ~1 W while it swings
        by 100+ W sample to sample around the step.  Its "step" is then
        "resolvable" and matches a busy feed by coincidence (real-history
        replay: cross-leg STRUCTURAL edges from such children).  The local
        spread is a floor on the child's sigma for this one step.
        """
        out: dict[str, float] = {}
        span = timedelta(seconds=self._T5_ANCHOR_S)
        for delta in group.reader_deltas:
            interval = self._member_step(group, delta)
            if interval is None:
                continue
            lo, hi = interval
            child = str(delta.reader_id)
            local = 0.0
            for since, until in ((lo - span, lo), (hi, hi + span)):
                values = [
                    float(s.active_power_w)
                    for s in self.reader_state.window(child, since, until)
                    if s.active_power_w is not None
                ]
                if len(values) < 2:
                    continue
                median = statistics.median(values)
                deviations = sorted(abs(v - median) for v in values)
                local = max(local, deviations[-2])
            if local > 0.0:
                out[child] = local
        return out

    def _group_level_changes(
        self, group: EventGroup, observed: Mapping[str, Any]
    ) -> dict[str, float] | None:
        """reader -> level change across the whole group (multi-child groups only).

        A parent explained by several children moved by their sum between the
        earliest member's step and the latest one's (topology linking v2, M1),
        so it is measured from before the first ``onset_lo`` to after the last
        ``onset_hi``.  ``None`` for a single-member group: its one-to-one rule
        uses the step-anchored change instead.
        """
        if len(group.reader_deltas) < 2:
            return None
        intervals = [
            interval
            for interval in (self._member_step(group, delta) for delta in group.reader_deltas)
            if interval is not None
        ]
        if not intervals:
            return None
        lo = min(interval[0] for interval in intervals)
        hi = max(interval[1] for interval in intervals)
        readers = {str(reader) for reader in observed}
        readers.update(str(delta.reader_id) for delta in group.reader_deltas)
        out: dict[str, float] = {}
        for reader in sorted(readers):
            result = self._anchored_level_change(reader, lo, hi)
            if result is not None:
                out[reader] = result[0]
        return out

    #: How often T5's aligned series are rebuilt from the structural memory
    #: (design §5 T5, topology linking v2 W2), and how often the memory is saved.
    _T5_ALIGN_EVERY_S = 300.0
    #: E6 §4/§6: inferred SAME_CONDUCTOR analysis at an aligned rebuild, at most
    #: hourly (off the fast path and off every fold).
    _DUP_INFER_EVERY_S = 3600.0
    _T5_HEALTH_KEY = "t5_edge_health"
    _T5_HEALTH_EVERY_S = 30.0
    _T5_MEMORY_KEY = "t5_structure_memory"
    _T5_MEMORY_EVERY_S = 1800.0

    def _t5_record(
        self,
        reader: str,
        at: datetime,
        value: float | None,
        received_at: datetime | None = None,
    ) -> None:
        """Keep the last sample per memory bucket (fast path: O(1), never raises).

        A sample stamped more than one bucket after it was received (a skewed
        device clock) is clamped to its receive time: kept as stamped, it would
        make every later on-time sample look late and freeze the reader's
        memory until the wall clock caught up.
        """
        try:
            memory = self._t5_memory
            if received_at is not None and received_at.timestamp() + memory.step_s < at.timestamp():
                at = received_at
            memory.record(reader, at.timestamp(), value)
        except Exception:  # noqa: BLE001 - bookkeeping must not break ingestion
            return

    def _track_sync_sample(self, reader: str, at: datetime, value: float | None) -> None:
        """E6 §6: record one sample stamp and test for a single-sample pulse (O(1)).

        Pulses are recorded from the raw power samples *before* P3 decides
        whether to emit an event: the detector keeps its own behaviour for
        everything else, but a confirmed pre -> peak -> pre pattern makes two
        synchronous verdicts available to a T5 fold for co-sampled pairs.
        """
        try:
            ring = self._sample_stamps.get(reader)
            if ring is None:
                from ..electrical.sync_evidence import PulseRing, SampleStampRing

                ring = self._sample_stamps[reader] = SampleStampRing()
                self._pulse_rings[reader] = PulseRing()
            stamp = at.timestamp()
            ring.record(stamp, value)
            sigma = self.reader_state.sigma(reader)
            self._pulse_rings[reader].record(
                stamp,
                value,
                sigma=sigma,
                tolerance_w=max(15.0, 3.0 * float(sigma) if sigma is not None else 15.0),
            )
        except Exception:  # noqa: BLE001 - bookkeeping must not break ingestion
            return

    def _maybe_cache_inferred_duplicates(self, aligned: Mapping[str, Any] | None) -> None:
        """E6 §4/§6: infer SAME_CONDUCTOR once per aligned rebuild (off the fold).

        E6a only wired :func:`detect_inferred_duplicates` into the legacy
        ``infer_topology`` path, which has no live caller.  The live runtime runs
        it here, at an aligned rebuild, and adds the resulting edges to the T5
        ledger through the normal lifecycle.  The same analysis is the verdict
        for every inferred duplicate the ledger already holds: a pair the
        detector still fits gets a support verdict (so an existing CANDIDATE
        accumulates evidence and can reach STRUCTURAL), a pair it can evaluate
        and no longer fits gets a conflict verdict, and a pair too short to
        evaluate is left unobserved.  A declaration always wins: pairs already
        declared by the installer are skipped, and an inferred row for a
        declared/rejected pair is retired.
        """
        if aligned is None or not aligned:
            return
        if getattr(self, "_t5_dups_source", None) is aligned:
            return
        # The affine-copy analysis is O(n_readers² × samples); run it at most
        # hourly (still at an aligned rebuild), not at every 300 s rebuild.
        now = self._clock()
        last = getattr(self, "_last_inferred_duplicates_at", None)
        if last is not None and 0.0 <= (now - last).total_seconds() < self._DUP_INFER_EVERY_S:
            return
        from ..electrical.topology_inference import (
            inferred_duplicate_analysis,
            inferred_duplicate_eligible_pairs,
        )

        try:
            # Keep the aligned grid (``step_s`` / ``start_ts``): the detector
            # buckets 2-minute means by grid time over the whole structural
            # memory.  Passing the bounded sample rings as per-reader
            # timestamps instead lost the grid and paired the oldest aligned
            # values with the newest ring stamps, so only the ring's few
            # recent buckets were ever compared.
            edges, details = inferred_duplicate_analysis(
                aligned, timestamps=None, at=self._clock()
            )
        except Exception:  # noqa: BLE001 - a detector failure must not abort the fold
            # Do not start the hourly window on a failure: the next aligned
            # rebuild should retry instead of waiting an hour.
            return
        # Only a successful run counts: a single detector failure used to skip
        # inference for the whole interval.
        self._last_inferred_duplicates_at = now
        declared = self._declared_topology_constraints()[0]
        # E6 §4: the aligned grid carries no per-reader timestamps, so the
        # detector could not apply its co-sampling check (``timestamps=None``).
        # Co-sampled readers are the legs of a balanced 240 V pair, never
        # duplicates; decide it here from the actual sample-stamp rings.
        from ..electrical.sync_evidence import co_sampled_pair

        def _cosampled(a: str, b: str) -> bool:
            ring_a = self._sample_stamps.get(a)
            ring_b = self._sample_stamps.get(b)
            if ring_a is None or ring_b is None:
                return False
            return co_sampled_pair(ring_a.stamps(), ring_b.stamps())

        kept = tuple(
            edge
            for edge in edges
            if frozenset((edge.source_endpoint_id, edge.target_endpoint_id)) not in declared
            and not _cosampled(edge.source_endpoint_id, edge.target_endpoint_id)
        )
        self._t5_inferred_duplicates = kept
        self._t5_inferred_duplicate_details = {
            (edge.source_endpoint_id, edge.target_endpoint_id): dict(details[key])
            for edge in kept
            if (key := (edge.source_endpoint_id, edge.target_endpoint_id)) in details
        }
        self._t5_dups_source = aligned
        # E6 §4: the same analysis is a verdict for every inferred duplicate
        # pair the ledger already holds (not only the pairs it emits now), so
        # an existing CANDIDATE accumulates support and can reach STRUCTURAL,
        # and a pair that stops passing collects conflict.  Pairs too short to
        # evaluate are absent here (unobserved, never a contradiction).
        blocked = self._blocked_duplicate_pairs()
        existing_pairs: set[frozenset[str]] = set()
        for edge in getattr(self.topology_inference, "edges", ()) or ():
            if str(getattr(edge.relation, "value", edge.relation)) != "same_conductor":
                continue
            if str(getattr(edge, "declared_by", "")) != "inference":
                continue
            existing_pairs.add(
                frozenset((edge.source_endpoint_id, edge.target_endpoint_id))
            )
        verdicts: dict[frozenset[str], tuple[str, dict[str, Any] | None]] = {}
        for edge in kept:
            pair = frozenset((edge.source_endpoint_id, edge.target_endpoint_id))
            if pair in declared or pair in blocked:
                continue
            key = (edge.source_endpoint_id, edge.target_endpoint_id)
            verdicts[pair] = (
                "support",
                {
                    **details.get(key, details.get((key[1], key[0]), {})),
                    "at": now.isoformat(),
                },
            )
        # Existing inferred pairs the detector did not emit get their real
        # verdict from the same aligned series: an evaluable pair that is not
        # a mutual copy is in conflict; a pair too short to evaluate is
        # unobserved (absent evidence is never a contradiction).
        analysis_at = now.isoformat()
        unresolved = [pair for pair in existing_pairs if pair not in verdicts]
        if unresolved:
            eligible = inferred_duplicate_eligible_pairs(
                aligned, unresolved, timestamps=None
            )
            for pair in eligible:
                if pair not in blocked and pair not in declared:
                    # The analysis time is still carried: a conflict verdict
                    # for an existing edge must also be consumed once.
                    verdicts[pair] = ("conflict", {"at": analysis_at})
        for pair in existing_pairs:
            if pair in declared or pair in blocked:
                # A user declaration/rejection for the pair: the declaration
                # wins, so the ledger retires its inferred copy.  The conflict
                # carries the analysis time so it is folded once, not per fold
                # while the declaration stays in force.
                verdicts.setdefault(pair, ("conflict", {"at": analysis_at}))
        # A fresh edge merged at the end of this fold has no ledger row yet:
        # its first support comes from `kept` above and lands on the merged
        # object through `with_inferred_duplicate_verdicts` (one support keeps
        # it CANDIDATE, so a single hour never makes it structural).
        self._t5_inferred_duplicate_verdicts = verdicts

    def _merge_inferred_duplicate_edges(self, view: Any) -> Any:
        """Add cached inferred SAME_CONDUCTOR edges to the ledger if absent.

        SAME_CONDUCTOR is symmetric: an existing row stored in the opposite
        direction is still the same edge.  A direction-specific dedup would
        treat a reversed row as absent and add a second CANDIDATE for the same
        pair (then both rows would accumulate evidence separately).
        """
        cached = getattr(self, "_t5_inferred_duplicates", ()) or ()
        if not cached:
            return view
        existing_pairs = {
            frozenset((edge.source_endpoint_id, edge.target_endpoint_id))
            for edge in view.edges
            if str(getattr(edge.relation, "value", edge.relation)) == "same_conductor"
        }
        fresh = [
            edge
            for edge in cached
            if frozenset((edge.source_endpoint_id, edge.target_endpoint_id))
            not in existing_pairs
        ]
        if not fresh:
            return view
        blocked = self._blocked_duplicate_pairs()
        if blocked:
            fresh = [
                edge
                for edge in fresh
                if frozenset((edge.source_endpoint_id, edge.target_endpoint_id)) not in blocked
            ]
        if not fresh:
            return view
        from dataclasses import replace as _replace

        return _replace(view, edges=(*view.edges, *fresh))

    def _blocked_duplicate_pairs(self) -> frozenset[frozenset[str]]:
        """SAME_CONDUCTOR pairs a stored row already says are not wanted.

        A user declaration, a pin, a rejection or a closed row is user authority
        (DEC-10): the detector re-emits the pair from the same two series, so
        without this the merge below would re-add a rejected duplicate and the
        fold's write would overwrite the REJECTED row with a fresh CANDIDATE.
        """
        blocked: set[frozenset[str]] = set()
        try:
            rows = self.db.repos.topology_v3.edges()
        except Exception:  # noqa: BLE001 - unreadable store: no suppression known
            return frozenset()
        for row in rows:
            if str(row.get("relation")) != "same_conductor":
                continue
            if (
                str(row.get("declared_by")) == "inference"
                and not row.get("pinned")
                and row.get("valid_until") is None
                and str(row.get("lifecycle")) not in ("rejected", "retired")
            ):
                continue
            blocked.add(
                frozenset(
                    (str(row.get("source_endpoint_id")), str(row.get("target_endpoint_id")))
                )
            )
        return frozenset(blocked)

    def _inferred_alias_constraints(
        self, view: Any
    ) -> tuple[frozenset[frozenset[str]], dict[str, str]]:
        """E6b: inferred STRUCTURAL SAME_CONDUCTOR aliases behave like declared ones.

        Returns ``(pairs, alias_canonical)`` for inferred aliases whose edge has
        reached STRUCTURAL through the normal lifecycle.  Both inferred and
        declared SAME_CONDUCTOR edges are stored canonical -> alias
        (source = canonical conductor, target = alias), so the alias is the
        *target* and the canonical the *source*.
        """
        pairs: set[frozenset[str]] = set()
        aliases: dict[str, str] = {}
        for edge in getattr(view, "edges", ()):
            if str(getattr(edge.relation, "value", edge.relation)) != "same_conductor":
                continue
            if str(getattr(edge, "declared_by", "")) != "inference":
                continue
            if str(getattr(edge.lifecycle, "value", edge.lifecycle)) != "structural":
                continue
            canonical = str(edge.source_endpoint_id)
            alias = str(edge.target_endpoint_id)
            if canonical == alias:
                continue
            pairs.add(frozenset((canonical, alias)))
            aliases[alias] = canonical
        return frozenset(pairs), aliases

    def _refresh_cosampled(self) -> frozenset[frozenset[str]]:
        """E6 §6: recompute the co-sampled reader pairs from recent sample stamps.

        Called only at aligned rebuilds (off the fast path).  Cached on the
        aligned series object so every fold between rebuilds reuses the set.
        """
        marker = getattr(self, "_t5_aligned_at", None)
        if marker is not None and getattr(self, "_t5_cosampled_marker", None) == marker:
            return self._t5_cosampled
        from ..electrical.sync_evidence import co_sampled_readers

        stamps = {reader: ring.stamps() for reader, ring in self._sample_stamps.items()}
        pairs = co_sampled_readers(stamps)
        self._t5_cosampled = pairs
        self._t5_cosampled_marker = marker
        return pairs

    def _excluded_readers(self) -> dict[str, str]:
        """D3 quality exclusions plus sensors disabled by configuration."""
        excluded = dict(excluded_readers(self.latest_quality))
        for reader in getattr(self, "disabled_sensors", DisabledSensors()).endpoint_ids:
            excluded.setdefault(reader, "disabled_by_config")
        return excluded

    def _apply_disabled_sensors(self) -> DisabledSensors:
        """Reconcile WM_DISABLED_SENSORS with the stored endpoints (idempotent).

        Disables matches, re-enables endpoints the list no longer names, purges
        the matches from the T5 structure memory, and extends the HA source's
        deny list with their entity ids so their readings are dropped at the
        door instead of being quarantined.  A failure degrades to "nothing
        disabled" and is logged; it never stops startup.
        """
        from ..devices.service import DeviceService

        patterns = tuple(getattr(self.config, "disabled_sensors", ()) or ())
        current = getattr(self, "disabled_sensors", DisabledSensors())
        # Runs even with an empty list: that re-enables endpoints a previous
        # configuration disabled.
        try:
            service = DeviceService(self.db, clock=self._clock)

            def record(endpoint_id: str, action: str) -> None:
                endpoint = service.get_endpoint(endpoint_id)
                if endpoint is not None:
                    service._record_event(endpoint, action=action)

            result = reconcile_disabled_endpoints(
                self.db.repos.entities, patterns, record_event=record
            )
        except Exception:  # noqa: BLE001 - degraded, never a crash
            log.warning("could not apply WM_DISABLED_SENSORS", exc_info=True)
            return current
        self.disabled_sensors = result
        if result.endpoint_ids and self._t5_memory.forget(result.endpoint_ids):
            self._t5_aligned = None
        hasource = getattr(self, "hasource", None)
        if hasource is not None and hasattr(hasource, "deny_entities"):
            hasource.deny_entities = tuple(
                dict.fromkeys((*patterns, *sorted(result.entity_ids)))
            )
        cache = getattr(self, "_matrix_tree_cache", None)
        if isinstance(cache, dict):
            cache.clear()
        return result

    def _t5_aligned_series(self) -> Mapping[str, Any] | None:
        """The aligned absolute series (30 s grid, up to a week), rebuilt every 300 s.

        The same object is returned between rebuilds so the ledger's structural
        analysis stays cached.  Building it is a memcpy per reader under the
        memory's lock (ADR-0033: no long GIL holds).  Recorder semantics: a
        reader reports on change, so a value is held until the next one; a
        restart gap is absent.
        """
        now = self._clock()
        if (
            self._t5_aligned is not None
            and self._t5_aligned_at is not None
            and 0.0 <= (now - self._t5_aligned_at).total_seconds() < self._T5_ALIGN_EVERY_S
        ):
            return self._t5_aligned
        aligned = self._t5_memory.series(now.timestamp())
        if not aligned:
            return self._t5_aligned
        self._t5_aligned = aligned
        self._t5_aligned_at = now
        # E6 §6: co-sampling is a property of sample timestamps, refreshed at
        # aligned rebuilds only (never per group, never on the fast path).
        self._refresh_cosampled()
        self._persist_structure_memory_throttled()
        return aligned

    def _t5_leg_report(self, aligned: Mapping[str, Any] | None) -> Any | None:
        """E5 §4: leg classification + branch tags at an aligned rebuild.

        Pure numpy work on the aligned 30 s companion series, cached on the
        aligned series object so it is computed once per rebuild, never per
        group fold.  Companions absent means no report.
        """
        if aligned is None or not aligned or getattr(self, "companion_store", None) is None:
            return None
        cached = getattr(self, "_t5_leg_aligned", None)
        if cached is aligned:
            return getattr(self, "_t5_leg_cached", None)
        from ..electrical.leg_classifier import analyse_legs

        power: dict[str, Any] = {}
        voltage: dict[str, Any] = {}
        current: dict[str, Any] = {}
        for reader, values in aligned.items():
            power[reader] = values
            ring = self.companion_store.ring(reader)
            if not ring:
                continue
            # The companion ring holds (ts, V, I, PF) on the same 30 s grid.
            # Re-index the tail onto the aligned length (absent stays NaN).
            length = len(values)
            v_series: list[float] = [float("nan")] * length
            i_series: list[float] = [float("nan")] * length
            offset = length - len(ring)
            for position, (_ts, v, i, _pf) in enumerate(ring):
                idx = offset + position
                if 0 <= idx < length:
                    if v is not None:
                        v_series[idx] = float(v)
                    if i is not None:
                        i_series[idx] = float(i)
            if any(v == v for v in v_series):
                voltage[reader] = v_series
            if any(i == i for i in i_series):
                current[reader] = i_series
        report = analyse_legs(power=power, voltage=voltage, current=current) if voltage else None
        self._t5_leg_aligned = aligned
        self._t5_leg_cached = report
        return report

    def _t5_current_report(self, aligned: Mapping[str, Any] | None) -> Any | None:
        """E6 §3: raw-current vetoes, set-KCL and rating classes at a rebuild.

        Only readers with a declared current companion are analysed; the ring's
        I values are factor-free and polarity-free.  Cached on the aligned series
        object, so no per-fold cost and no series recomputation.  Absent current
        returns ``None`` and every current rule is skipped silently.
        """
        if aligned is None or not aligned or getattr(self, "companion_store", None) is None:
            return None
        cached = getattr(self, "_t5_current_aligned", None)
        if cached is aligned:
            return getattr(self, "_t5_current_cached", None)
        from ..electrical.current_rules import analyse_current

        current: dict[str, list[float]] = {}
        for reader in aligned:
            ring = self.companion_store.ring(reader)
            if not ring:
                continue
            values: list[float] = [float("nan")] * len(aligned[reader])
            offset = len(values) - len(ring)
            for position, (_ts, _v, amps, _pf) in enumerate(ring):
                idx = offset + position
                if 0 <= idx < len(values) and amps is not None:
                    values[idx] = float(amps)
            if any(v == v for v in values):
                current[reader] = values
        report = analyse_current(current) if current else None
        self._t5_current_aligned = aligned
        self._t5_current_cached = report
        return report

    def _t5_containment_series(
        self, aligned: Mapping[str, Any] | None, readers: Sequence[str]
    ) -> Mapping[str, Any] | None:
        """``aligned`` with each CONTAINS child divided by its monitor factor (E3 §1).

        The live level-containment gate compares absolute series, so a x2 child
        reports ``r`` while its parents move ``r / 2``; without scaling it looks
        twice its parent and every true edge fails containment.  Only readers
        that are the *child* of a live CONTAINS edge are scaled, by the
        ``multiplier`` of the monitor-applied factor in force at each bucket's
        time (P3's registry, as-of lookup); a parent's series is used as-is (a
        monitor factor on a parent must not rewrite the reference it is
        compared against).  A reader with one factor interval covering the
        whole window is scaled by a scalar.  The result is cached on the
        aligned series object and the current child set, so the ledger's
        structural analysis keeps its cache and the fold stays cheap; the grid
        metadata of the aligned series is preserved.
        """
        if aligned is None or not aligned:
            return None
        from ..electrical.topology_resolve import AlignedSeries

        view = getattr(self, "topology_inference", None)
        children: set[str] = set()
        for edge in getattr(view, "edges", ()) or ():
            if str(getattr(edge.relation, "value", edge.relation)) != "contains":
                continue
            if str(getattr(edge.lifecycle, "value", edge.lifecycle)) in ("rejected", "retired"):
                continue
            children.add(str(edge.target_endpoint_id))
        child_set = frozenset(children)
        cached = self._t5_containment_source
        cached_registry = getattr(self, "_t5_containment_registry", None)
        cached_children = getattr(self, "_t5_containment_children", frozenset())
        registry = self._factor_registry_for_fold(readers)
        if (
            cached is aligned
            and cached_registry is registry
            and cached_children == child_set
            and self._t5_containment is not None
        ):
            return self._t5_containment
        if registry is None or not child_set:
            self._t5_containment_source = aligned
            self._t5_containment_registry = registry
            self._t5_containment_children = child_set
            self._t5_containment = aligned
            return aligned
        step_s = float(getattr(aligned, "step_s", 30.0))
        start_ts = getattr(aligned, "start_ts", None)
        if start_ts is None:
            # Without bucket times no as-of factor lookup is possible; the
            # aligned series are the only honest level series.
            self._t5_containment_source = aligned
            self._t5_containment_registry = registry
            self._t5_containment_children = child_set
            self._t5_containment = aligned
            return aligned
        start = float(start_ts)
        out: dict[str, Any] = dict(aligned)
        scaled_any = False
        for reader in sorted(child_set):
            values = aligned.get(reader)
            if values is None or len(values) == 0 or not registry.has_history(reader):
                continue
            end = start + (len(values) - 1) * step_s
            first_at = datetime.fromtimestamp(start, tz=UTC)
            last_at = datetime.fromtimestamp(end, tz=UTC)
            first_resolution = registry.resolve(reader, first_at)
            last_resolution = registry.resolve(reader, last_at)
            first_factor = first_resolution.factor
            same_factor = (
                first_factor is not None
                and last_resolution.factor is first_factor
                and _aware_at(first_factor.effective_from) <= first_at
                and (
                    first_factor.effective_to is None
                    or last_at < _aware_at(first_factor.effective_to)
                )
            )
            if same_factor:
                if (
                    first_resolution.applied_by == "monitor"
                    and float(first_factor.multiplier) != 1.0
                ):
                    scalar = 1.0 / float(first_factor.multiplier)
                    out[reader] = _scale_values(values, scalar)
                    scaled_any = True
                continue
            scales: list[float] = []
            changed = False
            for index in range(len(values)):
                at = datetime.fromtimestamp(start + index * step_s, tz=UTC)
                resolution = registry.resolve(reader, at)
                if (
                    resolution.applied_by == "monitor"
                    and resolution.factor is not None
                    and float(resolution.factor.multiplier) > 0
                ):
                    scale = 1.0 / float(resolution.factor.multiplier)
                else:
                    scale = 1.0
                scales.append(scale)
                if scale != 1.0:
                    changed = True
            if changed:
                out[reader] = [
                    None if v is None else float(v) * scales[i]
                    for i, v in enumerate(values)
                ]
                scaled_any = True
        if not scaled_any:
            result: Mapping[str, Any] = aligned
        elif isinstance(aligned, AlignedSeries):
            result = AlignedSeries(out, step_s=aligned.step_s, start_ts=aligned.start_ts)
        else:
            result = out
        self._t5_containment_source = aligned
        self._t5_containment_registry = registry
        self._t5_containment_children = child_set
        self._t5_containment = result
        return result

    def _t5_pair_analysis(
        self,
        absolute: Mapping[str, Any] | None,
        readers: Sequence[str],
        *,
        view: Any | None = None,
    ) -> Any | None:
        """E4 §1: pair analysis for one aligned rebuild, cached on the series.

        The analysis (per-reader step masks and per-pair lift/mirror/containment)
        is a pure function of ``absolute`` and the current ledger edges.  The
        ledger changes during a fold -- the inferred-duplicate merge adds edges
        and the settle updates lifecycles -- so the cache key includes the live
        CONTAINS edge set and lifecycles, and ``view`` is the fold's merged
        view rather than the possibly stale attribute read before the merge.
        Per-pair stats are computed lazily on first lookup and cached on the
        shared analysis, so only pairs with a ledger edge are ever evaluated,
        never all ``n²`` pairs and never more than once per edge state.
        """
        if absolute is None or not absolute:
            return None
        ledger = view if view is not None else getattr(self, "topology_inference", None)
        edges = tuple(getattr(ledger, "edges", ()) or ())
        contains = [
            (
                str(getattr(edge, "edge_id", "")),
                str(edge.source_endpoint_id),
                str(edge.target_endpoint_id),
                str(getattr(edge.lifecycle, "value", edge.lifecycle)),
            )
            for edge in edges
            if str(getattr(edge.relation, "value", edge.relation)) == "contains"
        ]
        contains.sort()
        signature = tuple(contains)
        cached = self._t5_pairs
        if (
            cached is not None
            and self._t5_pairs_source is absolute
            and getattr(self, "_t5_pairs_edges", None) == signature
        ):
            return cached
        from ..electrical.topology_pairs import analyse_pairs

        children_by_parent: dict[str, frozenset[str]] = {}
        non_leaf: set[str] = set()
        for _edge_id, parent, child, lifecycle in signature:
            # A leaf so far (zero-floor veto) has no structural OR provisional
            # child (E4 §2).  Any CONTAINS edge with a live lifecycle disqualifies
            # its parent; the mirror still only uses structural children.
            if lifecycle not in ("rejected", "retired", "conflicted"):
                non_leaf.add(parent)
            if lifecycle == "structural":
                children_by_parent.setdefault(parent, set()).add(child)
        # ``absolute`` is already factor-scaled (E3 §1); the child deltas in the
        # analysis are read from it, so no extra per-child scale is needed here.
        scale: dict[str, float] = {}
        analysis = analyse_pairs(
            absolute,
            scale,
            {parent: frozenset(kids) for parent, kids in children_by_parent.items()},
            non_leaf=frozenset(non_leaf),
        )
        self._t5_pairs = analysis
        self._t5_pairs_source = absolute
        self._t5_pairs_edges = signature
        return analysis

    def _load_structure_memory(self) -> None:
        """Restore the persisted structural memory (empty when absent or unreadable)."""
        from ..electrical.topology_memory import StructureMemory

        try:
            text = self.db.get_state(self._T5_MEMORY_KEY)
            restored = StructureMemory.from_json(text if isinstance(text, str) else None)
        except Exception:  # noqa: BLE001 - resuming is best effort
            return
        if not restored.readers() or self._t5_memory.readers():
            # Nothing persisted, or samples already arrived (a re-wire): the
            # live memory is newer than anything persisted; keep it.
            return
        self._t5_memory = restored
        self._t5_aligned = None
        self._t5_aligned_at = None

    def _persist_structure_memory(self) -> None:
        try:
            self.db.set_state(self._T5_MEMORY_KEY, self._t5_memory.to_json())
            self._t5_memory_saved_at = self._clock()
        except Exception:  # noqa: BLE001 - a state write must not abort the fold
            log.debug("topology structure memory write skipped", exc_info=True)

    def _persist_structure_memory_throttled(self) -> None:
        now = self._clock()
        last = self._t5_memory_saved_at
        if last is None:
            # Not saved by this process yet: start the interval, do not write a
            # near-empty memory over a restored one on the first rebuild.
            self._t5_memory_saved_at = now
            return
        if 0.0 <= (now - last).total_seconds() < self._T5_MEMORY_EVERY_S:
            return
        self._persist_structure_memory()

    def _load_edge_health(self) -> Any:
        """The persisted T5 edge-health book (empty when absent or unreadable)."""
        from ..electrical.topology_health import HealthBook

        try:
            text = self.db.get_state(self._T5_HEALTH_KEY)
        except Exception:  # noqa: BLE001 - resuming is best effort
            return HealthBook()
        return HealthBook.from_json(text if isinstance(text, str) else None)

    def _persist_edge_health(self, book: Any) -> None:
        try:
            self.db.set_state(self._T5_HEALTH_KEY, book.to_json())
        except Exception:  # noqa: BLE001 - a state write must not abort the fold
            log.debug("topology edge health write skipped", exc_info=True)

    def _persist_edge_health_throttled(self, book: Any, *, changed: bool) -> None:
        """Write the health book when it changed, at most every ~30 s.

        A busy house folds several groups a second; the book is a rolling
        window, so a write per fold is wasted I/O.  A pending change is written
        by the next fold after the interval.
        """
        self._t5_health_dirty = self._t5_health_dirty or changed
        if not self._t5_health_dirty:
            return
        now = self._clock()
        last = self._t5_health_saved_at
        if last is not None and 0.0 <= (now - last).total_seconds() < self._T5_HEALTH_EVERY_S:
            return
        self._persist_edge_health(book)
        self._t5_health_saved_at = now
        self._t5_health_dirty = False

    def _fold_group_ledger(self, group: EventGroup) -> int:
        """Fold ``group``'s reader deltas into the T5 ledger and persist edges.

        Called on the single background executor.  A group id is deduplicated by
        :class:`TopologyInferenceView`, so a revised delivery is idempotent.  When
        an edge crosses into CONFIRMED/CONFLICTED the view proposes and promotes
        a topology version through the injected VersionService (D1); the
        promotion hook then schedules the self-healing detectors and L7
        reconciliation.  Returns the number of edges written this call.
        """
        with self._ledger_lock:
            # Read the view under the lock: a concurrent history merge
            # (discovery_api) swaps it, and a view read before the lock would
            # overwrite that merge with a stale ledger.
            view = self.topology_inference
            if view is None:
                return 0
            # Ids of the rows that already exist in the ledger *before* the
            # inferred-duplicate merge below.  That merge appends fresh edge
            # objects, so a set taken after it would treat them as pre-existing
            # and never write them (E6 §4: the inferred SAME_CONDUCTOR edge was
            # added to the in-memory ledger and silently never persisted).
            before = {id(edge) for edge in view.edges}
            from ..electrical.topology_inference import DeltaObservation

            obs = DeltaObservation.from_group(group)
            observed = self._observed_readers(group)
            # A reader whose level could not be measured across the window is
            # not evidence either way: leaving it "observed" without a
            # measurement would read as "did not move" (conflict).
            observed = {
                reader: entry
                for reader, entry in observed.items()
                if reader in obs.deltas or not isinstance(entry, tuple) or entry[1] is not None
            }
            anchored, parent_spreads = self._step_anchored_changes(group, observed)
            readers = [str(r) for r in observed]
            # E3 §1: the live absolute level gate needs the same aligned series
            # the structural pass uses, with monitor factors divided out of each
            # child.  Reuse the cached object between rebuilds (cheap).
            aligned = self._t5_aligned_series()
            # E6 §4/§6: infer SAME_CONDUCTOR at the aligned rebuild and add the
            # edges to the live ledger.  Cached per rebuild; never per group.
            self._maybe_cache_inferred_duplicates(aligned)
            view = self._merge_inferred_duplicate_edges(view)
            # E6 §4: fold the detector's verdict into any existing inferred
            # SAME_CONDUCTOR edge (declarations win).  Applying it before the
            # declared constraints are read lets an edge that reaches STRUCTURAL
            # here suppress the alias in this very fold.
            pairs, aliases = self._declared_topology_constraints()
            verdicts = getattr(self, "_t5_inferred_duplicate_verdicts", None) or {}
            if verdicts or pairs:
                view = view.with_inferred_duplicate_verdicts(
                    verdicts, declared_pairs=pairs, at=self._clock()
                )
            # E6 §6: co-sampled pairs get a synchronous verdict measured across
            # exactly the child's sample pair (no window, no P6 spread veto).
            # Non-co-sampled pairs keep the anchored-window verdict above.
            cosampled = self._refresh_cosampled()
            sync_changes = self._sync_changes_for_group(group, cosampled)
            pulse_evidence = self._pulse_evidence_for_group(group, cosampled, view)
            absolute = self._t5_containment_series(aligned, readers)
            # E4 §1-2: the full series analysis is built once per aligned rebuild
            # and reused (same object) by every fold until the rebuild; no pair
            # statistic is ever computed inside observe_group/settle.
            pair_analysis = self._t5_pair_analysis(absolute, readers, view=view)
            # E6b: inferred aliases that have reached STRUCTURAL behave like
            # declared ones for T5 suppression (P4 / alias freshness).
            inferred_pairs, inferred_aliases = self._inferred_alias_constraints(view)
            pairs = pairs | inferred_pairs
            aliases = {**inferred_aliases, **aliases}  # declarations win on conflict
            fresh = self._fresh_canonicals(aliases)
            updated = view.observe_group(
                obs,
                observed=observed,
                levels=self._typical_levels(),
                measured_by_child=anchored,
                group_moves=self._group_level_changes(group, observed),
                aligned=aligned,
                absolute=absolute,
                scales=self._factor_scales(group, readers),
                parent_spreads=parent_spreads,
                declared_pairs=pairs,
                alias_canonical=aliases,
                canonical_fresh=fresh,
                local_sigmas=self._local_step_sigmas(group),
                pairs=pair_analysis,
                leg_report=self._t5_leg_report(aligned),
                current_report=self._t5_current_report(aligned),
                cosampled=cosampled,
                sync_changes=sync_changes,
                pulse_evidence=pulse_evidence,
            )
            self.topology_inference = updated
            self._persist_edge_health_throttled(
                updated.health,
                changed=updated.health is not view.health and updated.health != view.health,
            )
            repo = self.db.repos.topology_v3
            changed = 0
            # observe_group keeps untouched edges as the very same objects:
            # only new or modified ledger rows need a write.
            for edge in updated.edges:
                if id(edge) in before:
                    continue
                try:
                    repo.upsert_edge(edge)
                    changed += 1
                except Exception:  # noqa: BLE001 - one edge must not abort the rest
                    log.debug("topology ledger edge write skipped", exc_info=True)
            # The wrapped D1 promote_topology already fires _on_version_promoted
            # (detectors + L7 reconciliation); no duplicate hook here.
            return changed

    def _on_version_promoted(self, kind: str, version_id: str) -> None:
        """Run after a topology/mapping promotion (T7 step 3 + L7 enqueue).

        Re-runs the inferred detectors immediately on the background executor so
        a freshly-promoted version is reconciled without waiting for the 15 min
        timer, enqueues L7 reconciliation for the promoted triple, and records
        the promotion for observability.
        """
        self.last_promotion = {"kind": kind, "version_id": version_id, "at": self._clock()}
        self._enqueue_reconciliation(
            {
                "reason": f"{kind}_promotion",
                "version_id": version_id,
                "at": self._clock().isoformat(),
            }
        )
        self._schedule_self_heal()

    def bind_promotion_hooks(self) -> None:
        """Wrap D1's promote methods so every promotion fires the T7 hook.

        This is composition only: it decorates the real VersionService rather
        than changing its producer module.  The wrapper preserves the original
        return value and delegates the hook off-loop via the background executor.
        """
        versions = self.version_service
        if versions is None or getattr(versions, "_wm_promotion_hooks", False):
            return
        promote_topology = versions.promote_topology
        promote_mapping = versions.promote_mapping

        def _topology(version_id: str, reason: str) -> None:
            from ..versioning.service import VersionConflictError

            try:
                promote_topology(version_id, reason)
            except VersionConflictError:
                # An already-active version is an idempotent re-promotion (the
                # promotion hook re-runs detectors); treat it as a no-op so a
                # repeated detector cycle cannot abort the T7 workflow.
                if self.version_service is not None and str(
                    self.version_service.current().topology_version_id
                ) != version_id:
                    raise
            self._on_version_promoted("topology", version_id)

        def _mapping(version_id: str, reason: str) -> None:
            from ..versioning.service import VersionConflictError

            try:
                promote_mapping(version_id, reason)
            except VersionConflictError:
                # Idempotent re-promotion from a detector cycle triggered by the
                # promotion hook: an already-active version is a no-op.
                if self.version_service is not None and str(
                    self.version_service.current().mapping_version_id
                ) != version_id:
                    raise
            self._on_version_promoted("mapping", version_id)

        versions.promote_topology = _topology  # type: ignore[method-assign]
        versions.promote_mapping = _mapping  # type: ignore[method-assign]
        versions._wm_promotion_hooks = True  # type: ignore[attr-defined]

    def _schedule_self_heal(self) -> None:
        """Submit one detector+workflow cycle to the background executor."""
        self.submit_background(self._self_heal_cycle)

    def _mark_detector_provenance(self, event_id: str, change: Any) -> None:
        """Append a SUSPECTED event carrying the producing detector's evidence ref.

        D1's configuration-event ledger is append-only, so provenance is added as
        a sibling row rather than editing the workflow's original event.  The
        evidence ref is a plain string token (``detector:<kind>``) that the
        integration can resolve to the pure detector that produced the change.
        """
        try:
            from ..contracts import (
                ChangeDetection,
                ChangeStatus,
                ConfigurationEvent,
                EvidenceRef,
            )

            evidence = " ".join(str(token) for token in getattr(change, "evidence", ()))
            # Persist to the runtime's own ledger (the surface v3_configuration_events
            # reads), independent of which D1 service a harness rebinds.
            self.db.repos.topology_v3.append_configuration_event(
                ConfigurationEvent(
                    event_id=f"{event_id}:detector-evidence",
                    kind=change.kind,
                    detection=ChangeDetection.INFERRED,
                    status=ChangeStatus.SUSPECTED,
                    affected_endpoint_ids=[change.subject],
                    evidence_refs=[
                        EvidenceRef(
                            kind="observation",
                            id=f"topology_change.detect_inferred_changes:{evidence}",
                        )
                    ],
                    created_at=self._clock(),
                )
            )
        except Exception:  # noqa: BLE001 - provenance is best-effort
            log.debug("detector provenance write skipped", exc_info=True)

    def _publish_confirmed_configuration(self, record: Any, change: Any) -> None:
        """Append the CONFIRMED `ConfigurationEvent` after T7 promotion.

        The workflow keeps its own append-only record ledger; D1's ledger only
        sees the persisted SUSPECTED rows.  On promotion the runtime publishes a
        CONFIRMED row through the same injected D1 service, so the persisted
        configuration-event surface reflects the established change.  The
        detection stays INFERRED and a detector evidence ref is attached.
        """
        try:
            from ..contracts import ChangeDetection, ChangeStatus, ConfigurationEvent, EvidenceRef

            evidence = " ".join(str(token) for token in getattr(change, "evidence", ()))
            # Persist to the runtime's own ledger (the surface v3_configuration_events
            # reads), independent of which D1 service a harness rebinds.
            self.db.repos.topology_v3.append_configuration_event(
                ConfigurationEvent(
                    event_id=f"{record.event_id}:confirmed",
                    kind=change.kind,
                    detection=ChangeDetection.INFERRED,
                    status=ChangeStatus.CONFIRMED,
                    affected_endpoint_ids=list(getattr(record, "affected_endpoints", ()))
                    or [change.subject],
                    evidence_refs=[
                        EvidenceRef(
                            kind="observation",
                            id=f"topology_change.detect_inferred_changes:{evidence}",
                        )
                    ],
                    created_at=self._clock(),
                    resolved_at=self._clock(),
                )
            )
        except Exception:  # noqa: BLE001 - ledger append must not kill the worker
            log.debug("confirmed configuration event write skipped", exc_info=True)

    def _active_reader_refs(self) -> set[str] | None:
        """Readers still referenced by the active topology/mapping, or ``None``.

        Item 188: a reader that has already left both active views has been
        removed; it must not be re-proposed by the silence detector even if its
        confirmation record is missing.  ``None`` when no version service or
        view is readable, so only the confirmation check applies.
        """
        versions = self.version_service
        if versions is None:
            return None
        try:
            triple = versions.current()
            topo = versions.topology_view(triple.topology_version_id)
            mapping = versions.mapping_view(triple.mapping_version_id)
        except Exception:  # noqa: BLE001 - missing view degrades to ledger-only
            return None
        refs: set[str] = set()
        for edge in getattr(topo, "edges", lambda: ())():
            refs.add(str(getattr(edge, "source_endpoint_id", "")))
            refs.add(str(getattr(edge, "target_endpoint_id", "")))
        for edge in getattr(mapping, "edges", lambda: ())():
            refs.add(str(getattr(edge, "endpoint_id", "")))
        refs.discard("")
        return refs

    def _confirmed_event_ids(self) -> set[str]:
        """Ids of configuration events already CONFIRMED in the persisted ledger."""
        try:
            rows = self.db.repos.topology_v3.events("confirmed")
        except Exception:  # noqa: BLE001 - ledger read is best effort
            return set()
        out: set[str] = set()
        for row in rows:
            event_id = row.get("event_id") if isinstance(row, Mapping) else None
            if event_id:
                out.add(str(event_id))
        return out

    def _self_heal_cycle(self) -> tuple[Any, ...]:
        """Detector → SUSPECTED event → workflow → promote → reconcile.

        Runs on the background executor.  Inferred detectors are pure
        (:func:`detect_inferred_changes`, :func:`detect_reader_removals`) over the
        association history and reader last-seen times the runtime maintains;
        each proposal is recorded through the T7 workflow, which promotes after
        its independent-evidence threshold and enqueues L7 reconciliation.
        """
        workflow = self.configuration_workflow
        if workflow is None:
            return ()
        from ..electrical.topology_change import (
            detect_inferred_changes,
            detect_reader_removals,
        )

        try:
            changes = list(
                detect_inferred_changes(
                    association_history=self._association_history,
                    now=self._clock(),
                )
            )
            removals = detect_reader_removals(
                reader_last_seen=self._reader_last_seen,
                now=self._clock(),
                missing_after_s=max(self.config.stale_after_s * 5.0, 600.0),
            )
            # Item 188: one confirmation per reader, and only while the reader is
            # still referenced by the active topology/mapping.  A removed reader
            # stays in ``_reader_last_seen`` with its old stamp, so without this
            # every cycle re-proposed every reader that had ever gone silent.
            changes.extend(
                _filter_new_removals(
                    removals,
                    active_refs=self._active_reader_refs(),
                    confirmed_ids=self._confirmed_event_ids(),
                )
            )
            out: list[Any] = []
            confirmed_removals: list[tuple[Any, Any]] = []
            for change in changes:
                # A repeated detector cycle re-registers the same SUSPECTED event
                # (append-only D1 must not see a duplicate id) and adds one more
                # *independent* corroboration, so suspicion can promote over time.
                event_id = f"evt-inferred-{getattr(change.kind, 'value', change.kind)}-{change.subject}"
                existing = workflow.record_for(event_id)
                if existing is None:
                    record = workflow.record_inferred(change)
                    # Stamp the SUSPECTED event's evidence ref with the detector
                    # that produced it — the integration asserts provenance.
                    self._mark_detector_provenance(record.event_id, change)
                    # HB §14 step 2: mark affected lifecycles exactly once.  A
                    # repeated detector cycle only adds corroboration; re-running
                    # begin() would append a duplicate append-only history row.
                    record = workflow.begin(record.event_id, affected_endpoints=[change.subject])
                else:
                    record = existing
                # A record already past SUSPECTED needs no further cycles: the
                # promotion hook re-schedules detectors on every version bump.
                if str(getattr(record.status, "value", record.status)) != "suspected":
                    continue
                is_removal = str(getattr(change.kind, "value", change.kind)) == "reader_removal"
                count = (record.corroborations + 1)
                confirmed = workflow.observe_confirming_event(
                    record.event_id,
                    # A distinct token per detector cycle is what lets the T7
                    # threshold count several independent observations (HB §14).
                    source=f"detector:{change.kind}:observation-{count}",
                    candidate_mapping_edges=self._relocation_candidate_mapping(change),
                    # Removals coalesce: the burst promotes ONE version pair below.
                    promote=not is_removal,
                )
                if str(getattr(confirmed.status, "value", confirmed.status)) == "confirmed":
                    if is_removal:
                        confirmed_removals.append((confirmed, change))
                    else:
                        self._publish_confirmed_configuration(confirmed, change)
                out.append(confirmed)
            if confirmed_removals:
                # Item 188: a burst of N silent readers publishes at most ONE
                # topology + ONE mapping version bump per cycle.
                if hasattr(workflow, "promote_confirmed_batch"):
                    workflow.promote_confirmed_batch(
                        [record for record, _ in confirmed_removals]
                    )
                for record, change in confirmed_removals:
                    self._publish_confirmed_configuration(record, change)
            return tuple(out)
        except Exception:  # noqa: BLE001 - a detector cycle must not kill the worker
            log.exception("self-healing detector cycle failed")
            return ()

    def _relocation_subjects(self, change: Any, map_view: Any) -> tuple[tuple[str, str], ...]:
        """The subjects a relocated endpoint measures, from evidence only.

        A relocation's detector subject is the declared single-subject endpoint
        (``ENDPOINT_SUBJECT_PREFIX + <reader>``, written only for DEC-05
        endpoints).  The subjects it measures are those mapped on the endpoint
        itself, or else the subjects the HA changes in the endpoint's own event
        groups are linked to (``ha_entity_links``) — restricted to subjects
        mapped on the reader the matches vanished from.
        """
        raw = str(getattr(change, "subject", ""))
        reader = (
            raw[len(ENDPOINT_SUBJECT_PREFIX):] if raw.startswith(ENDPOINT_SUBJECT_PREFIX) else raw
        )
        from_id = getattr(change, "from_id", None)
        on_old = set(map_view.subjects_on(from_id)) if from_id else set()
        direct = set(map_view.subjects_on(reader)) & on_old
        if direct:
            return tuple(sorted(direct))
        linked: set[tuple[str, str]] = set()
        engine = self.grouping_engine
        if engine is not None:
            for group in engine.groups():
                if any(d.reader_id == reader for d in group.reader_deltas):
                    for subjects in self._ha_subjects(group).values():
                        linked.update(subjects)
        return tuple(sorted(linked & on_old))

    def _relocation_candidate_mapping(self, change: Any) -> list[Any] | None:
        """T7's proposal for a relocation: move the measured subjects to ``to_id``.

        HB §17 step 9: the old mapping is retired from the candidate version and
        a new PROVISIONAL mapping candidate ``subject -> to_id`` is created.
        ``None`` (the workflow's default: current edges) when the change is not
        a relocation or no subject can be resolved from evidence.
        """
        from ..contracts import (
            ConfigurationChangeKind,
            EdgeEvidence,
            EdgeLifecycleV3,
            MappingEdge,
            Observability,
        )

        relocations = {
            ConfigurationChangeKind.SMART_PLUG_RELOCATION.value,
            ConfigurationChangeKind.CT_READER_RELOCATION.value,
        }
        kind = str(getattr(change.kind, "value", change.kind))
        from_id, to_id = getattr(change, "from_id", None), getattr(change, "to_id", None)
        versions = self.version_service
        if kind not in relocations or not from_id or not to_id or versions is None:
            return None
        map_view = versions.mapping_view(versions.current().mapping_version_id)
        edges = list(getattr(map_view, "edges", lambda: ())())
        moved = set(self._relocation_subjects(change, map_view))
        if not moved:
            return None
        candidate = [
            e for e in edges
            if not ((e.subject_kind, e.subject_id) in moved and e.endpoint_id == from_id)
        ]
        for subject_kind, subject_id in sorted(moved):
            candidate.append(
                MappingEdge(
                    mapping_edge_id=f"me::{subject_id}->{to_id}",
                    subject_kind=subject_kind,  # type: ignore[arg-type]
                    subject_id=subject_id,
                    endpoint_id=to_id,
                    observability=Observability.DIRECT,
                    lifecycle=EdgeLifecycleV3.PROVISIONAL,
                    declared_by="inference",
                    evidence=EdgeEvidence(),
                    valid_from=self._clock(),
                )
            )
        return candidate

    def _enqueue_reconciliation(self, payload: Any) -> None:
        """T7 promotion sink: enqueue L7 ``Reconciler`` off the event loop."""
        self.submit_background(self._run_reconciliation, payload)

    def _run_reconciliation(self, payload: Any) -> Any | None:
        """Run one L7 reconciliation for a promoted configuration change."""
        reconciler = self.reconciler
        versions = self.version_service
        if reconciler is None or versions is None:
            return None
        try:
            triple = versions.current()
            # The harness may rebind the version service (a different model-set
            # id) after composition; register the live registry under whatever
            # id the current triple carries before replaying.
            if self.model_registry_v3 is not None:
                reconciler._model_sets[triple.model_set_id] = self.model_registry_v3
            end = self._clock()
            start = end - timedelta(hours=1)
            reason = payload.get("reason") if isinstance(payload, Mapping) else None
            if reason not in _RECONCILIATION_REASONS:
                reason = "topology_promotion"
            return reconciler.run((start, end), triple, reason=reason)
        except Exception:  # noqa: BLE001 - reconciliation is best-effort background work
            log.exception("L7 reconciliation failed")
            return None

    def _audit_configuration(self, payload: Any) -> None:
        """Append-only audit sink for T7 promotion/rejection decisions."""
        log.info("configuration workflow: %s", payload)

    def _record_latency(self, stage: str, millis: float) -> None:
        self.stage_latency_s[stage] = round(millis / 1000.0, 6)

    def runtime_metrics(self) -> dict[str, Any]:
        """Loop lag, per-stage latency, queue depths and dropped groups."""
        return {
            "loop_lag_s": dict(self.loop_lag_s),
            "stage_latency_ms": {k: round(v * 1000.0, 3) for k, v in self.stage_latency_s.items()},
            "event_queue": self.groups_ready.stats(),
            "persist_queue": self.persist_queue.stats(),
            "groups_dropped": self.groups_dropped,
            "groups_superseded": self.groups_superseded,
            "infer_group_calls": self.infer_group_calls,
            "groups_unchanged_skipped": self.groups_unchanged_skipped,
            "infer_steady_calls": self.infer_steady_calls,
            "heartbeats": self.heartbeats,
            "background": (
                self.background_executor.stats() if self.background_executor is not None else {}
            ),
        }

    # -- facade providers (stubbed until P6) -------------------------------- #

    def now(self) -> datetime:
        """The injected clock, exposed for v3 route adapters (no wall clock)."""
        return self._clock()

    def v3_configuration_events(self, status: ChangeStatus | None = None) -> list[Any]:
        """T7: the configuration-event ledger, filtered by status when asked."""
        from ..contracts import ConfigurationEvent

        wanted = status.value if isinstance(status, ChangeStatus) else (
            str(status) if status is not None else None
        )
        rows = self.db.repos.topology_v3.events(wanted)
        events: list[Any] = []
        for row in rows:
            if isinstance(row, ConfigurationEvent):
                events.append(row)
            else:
                try:
                    events.append(ConfigurationEvent.model_validate(dict(row)))
                except Exception:  # noqa: BLE001 - one malformed row never fails the read
                    continue
        return events

    def reader_residual_points(
        self, reader_id: str, *, limit: int | None = None
    ) -> list[Any]:
        """T3: per-reader residual points from the S19 series (nulls preserved).

        dev.60: ``limit`` returns only the newest ``limit`` points, still
        oldest-first, via the bounded ``series_tail`` read.  The live dev.59
        series held 33,346-35,090 rows (7.5-8 MB serialized) for one reader,
        and the device page only renders the newest ~25.  Without ``limit``
        the full series is returned as before.
        """
        if limit is None:
            rows = self.db.repos.residual.series(reader_id)
        else:
            rows = self.db.repos.residual.series_tail(reader_id, int(limit))
        points: list[Any] = []
        for row in rows:
            from ..contracts import ReaderResidualPoint

            data = dict(row)
            data.pop("id", None)
            if data.get("residual_w") is not None:
                data["residual_w"] = float(data["residual_w"])
            points.append(ReaderResidualPoint(**data))
        return points

    def reader_residual_series_info(self, reader_id: str) -> dict[str, Any]:
        """Full-series count and diagnostic for one reader (dev.60).

        Computed from SQL aggregates (:meth:`ResidualRepository.series_stats`)
        so the bounded route can disclose the true total and keep diagnostics
        over the FULL series without loading 35k rows for a 25-point page.
        """
        from ..residual.reader_residual import assignment_diagnostics_from_totals

        stats = self.db.repos.residual.series_stats(reader_id)
        diagnostics: list[Any] = []
        last_at = stats.get("last_observed_at")
        if stats.get("observed", 0) > 0 and last_at is not None:
            parsed = (
                last_at
                if isinstance(last_at, datetime)
                else datetime.fromisoformat(str(last_at).replace("Z", "+00:00"))
            )
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=UTC)
            diagnostics.append(
                assignment_diagnostics_from_totals(
                    reader_id,
                    parsed,
                    float(stats["total_abs_w"]),
                    float(stats["unexplained_abs_w"]),
                    float(stats["steady_abs_w"]),
                )
            )
        return {"points_total": int(stats.get("total", 0)), "diagnostics": diagnostics}

    def residual_model(self) -> Any:
        """T3: the live ``ResidualModelView`` used by inference."""
        return self.unknown_prior

    def unknown_profiles(self, scope: str | None = None) -> list[Any]:
        """T6: persistent unknown-load profiles from the S19 repository."""
        return self.db.repos.residual.profiles(scope)

    def promote_unknown_profile(self, profile_id: str) -> dict[str, Any]:
        """T6: a user-driven promotion never auto-confirms a device.

        The device is created through D2's service (``origin`` recorded) and the
        PROVISIONAL mapping edge through D1's version service.  No power model is
        touched (AT-15: a mapping change never changes a model).
        """
        from ..contracts import UnknownLoadProfileV3
        from ..devices.service import DeviceService
        from ..residual.unknown_profiles import promote_profile

        rows = self.db.repos.residual.profiles()
        raw = next((p for p in rows if str(p.get("profile_id")) == profile_id), None)
        if raw is None:
            return {"ok": False, "reason": "profile not found", "profile_id": profile_id}
        profile = raw if isinstance(raw, UnknownLoadProfileV3) else UnknownLoadProfileV3(**raw)
        devices = DeviceService(self.db)
        try:
            promotion = promote_profile(
                profile,
                devices=devices,
                mapping_edges=self.version_service,
                profiles=self.db.repos.residual,
                clock=self._clock,
            )
        except Exception as exc:  # noqa: BLE001 - promotion is a user action
            return {"ok": False, "reason": f"{type(exc).__name__}: {exc}", "profile_id": profile_id}
        if promotion is None:
            return {"ok": False, "reason": "profile is not promotable", "profile_id": profile_id}
        return {
            "ok": True,
            "profile_id": profile_id,
            "device_id": promotion.device.device_id,
            "mapping_edge_id": promotion.mapping_edge.mapping_edge_id,
            "lifecycle": str(promotion.profile.lifecycle),
        }

    def _time_stage(self, _name: str, _at: datetime) -> None:
        """Hook kept for stage-boundary instrumentation (no-op by default)."""

    def _prune_retention(self) -> None:
        """Background job: bound the tiered tables (``db.prune``).

        Split out of :meth:`_maintenance_loop` so the deletes happen on the
        background executor instead of the asyncio loop.  The first pass after a
        long gap is the expensive one (measured 1.36 s inline), and a stalled
        loop also stalls ``/health`` and therefore the Supervisor watchdog.
        """
        try:
            self.db.prune(
                self.config.retention_days_raw,
                self.config.retention_days_aggregates,
                capture_days=self.config.raw_capture_days,
            )
        except Exception:  # noqa: BLE001 - degraded, never a crash loop
            log.warning("retention prune failed", exc_info=True)

    def _prune_evidence(self) -> None:
        """Background job: bound the L2 evidence tables (DEC-30, ADR-0042).

        Uses the shared :func:`apply_evidence_retention` decision layer so the
        two independent clocks are honoured: evidence rows (and their Δ/σ/
        baseline summary) live ``WM_EVIDENCE_RETENTION_DAYS``; the high-resolution
        points inside ``samples_json`` are thinned after
        ``WM_EVIDENCE_RAW_RETENTION_DAYS``.  Superseded rows still referenced by a
        newer revision are protected.  Raw ``ct_samples`` are **no longer**
        touched here: they have their own capture horizon and are drained only
        by :meth:`_purge_raw_capture`.  Runs on the single background executor,
        never the loop.
        """
        from ..storage.tiers import (  # noqa: PLC0415 - local to keep runtime import light
            apply_evidence_retention,
        )

        db = self.db
        cfg = self.config
        now = self._clock()
        evidence_days = cfg.evidence_retention_days
        raw_days = cfg.evidence_raw_retention_days
        if evidence_days is None and raw_days is None:
            return
        with db._lock:  # noqa: SLF001 - single-writer storage seam
            try:
                apply_evidence_retention(
                    db._conn,
                    now=now,
                    evidence_days=evidence_days or 400,
                    sample_days=raw_days or 30,
                )
            except Exception:  # noqa: BLE001 - table may not exist yet
                log.debug("evidence retention prune skipped", exc_info=True)

    def _purge_raw_capture(self, *, budget: Any | None = None) -> None:
        """Background job: drain ``ct_samples`` on the capture horizon (ADR-0042).

        This is the only runtime path that deletes raw CT readings.  With capture
        off (``raw_capture_days <= 0``) ``cutoff`` is ``None`` and every row is
        drained; with capture on only rows older than the horizon go.  The batched
        purge takes the DB lock per batch and each batch commits on its own, so a
        large legacy table never holds one giant WAL transaction or stalls the
        asyncio loop (DEC-37).  ``budget`` is the DEC-37 CPU cap; when it exposes
        a time allowance, that caps one pass and a later maintenance tick resumes.
        Exceptions are logged and swallowed -- degraded, never a crash loop.
        """
        from ..storage.capture import (  # noqa: PLC0415 - local to keep runtime import light
            purge_ct_samples,
        )

        days = self.config.raw_capture_days
        cutoff = None if days <= 0 else self._clock() - timedelta(days=days)
        kwargs: dict[str, Any] = {}
        remaining = getattr(budget, "remaining_s", None)
        if remaining is not None:
            # A budget that exposes remaining_s() always caps the pass.  Even a
            # spent (0.0) allowance still runs one batch: purge_ct_samples checks
            # the time budget only after a batch commits, so progress is made.
            try:
                allowance = float(remaining())
            except Exception:  # noqa: BLE001 - a broken budget is not fatal
                allowance = 0.0
            kwargs["time_budget_s"] = max(allowance, 0.0)
        # No budget (or one without remaining_s()) -> purge_ct_samples defaults.
        try:
            result = purge_ct_samples(self.db._conn, self.db._lock, cutoff=cutoff, **kwargs)
        except Exception:  # noqa: BLE001 - degraded, never a crash loop
            log.warning("raw capture purge failed", exc_info=True)
            return
        self.raw_capture_purged += result.deleted
        if result.deleted:
            log.info(
                "raw capture purge: deleted %d ct_samples rows (done=%s)",
                result.deleted,
                result.done,
            )

    def _prune_derived(self, *, budget: Any | None = None) -> None:
        """Background job: age-prune the derived tables (Z11, DEC-30/DEC-37).

        The five previously-unbounded tables (snapshots, inference records,
        HA events, groups + members, residual series) are pruned on independent
        horizons via the shared :func:`apply_derived_retention` decision layer,
        which protects rows still cited by the current snapshot, a non-finalized
        group, or an active version/record.  ``budget`` is the DEC-37 CPU cap
        injected by :class:`BackgroundExecutor`; the layer stops after a bounded
        chunk when it is spent, so this job never exceeds ~2 s of CPU and a
        later maintenance pass resumes.  Runs off the event loop, like
        :meth:`_prune_evidence`.
        """
        from ..storage.tiers import (  # noqa: PLC0415 - local to keep runtime import light
            apply_derived_retention,
        )

        cfg = self.config
        horizons = {
            "inference_snapshots": cfg.retention_days_snapshots,
            "event_inference_records": cfg.retention_days_records,
            "ha_events_v3": cfg.retention_days_ha_events,
            "event_groups": cfg.retention_days_groups,
            "event_group_members": cfg.retention_days_groups,
            "reader_residual_series": cfg.retention_days_residual_series,
        }
        # The decision layer takes the writer lock per table (never across the
        # whole pass), so a concurrent ``ping()`` on ``/health`` can interleave
        # between tables instead of waiting out a multi-second protection scan
        # (item 35).
        try:
            counts = apply_derived_retention(
                self.db._conn,
                now=self._clock(),
                horizons=horizons,
                budget=budget,
                lock=self.db._lock,
            )
            if any(counts.values()):
                self.db.invalidate_latest_results()
        except Exception:  # noqa: BLE001 - table may not exist yet
            log.debug("derived retention prune skipped", exc_info=True)

    async def _self_heal_loop(self) -> None:
        """T7 detectors on the background executor every 15 minutes."""
        interval = max(1.0, 15.0 * 60.0)
        while not self._stopping:
            try:
                self._schedule_self_heal()
            except Exception:  # noqa: BLE001
                log.exception("failed to schedule self-healing cycle")
            try:
                await asyncio.wait_for(self._stop_event.wait(), interval)
                return
            except TimeoutError:
                continue

    async def _maintenance_loop(self) -> None:
        while not self._stopping:
            try:
                self.aligner.prune()
                # Retention deletes run on the single background executor
                # (DEC-37, ADR-0033).  They were inline here, and the first pass
                # on a real database -- the one that has to delete the most --
                # was measured at 1.36 s of synchronous SQLite work on the
                # asyncio loop that also serves ``/health``.  ``prune`` takes the
                # DB lock per statement, so running it off the loop keeps the
                # writer serialised while the loop stays responsive.
                self.submit_background(self._prune_retention)
                # Evidence, derived and raw-capture retention all run off the
                # event loop (DEC-37).  The capture purge owns ct_samples.
                self.submit_background(self._prune_evidence)
                self.submit_background(self._prune_derived)
                # P2's snapshot: gated by its own 10-minute deadline inside the
                # job, so a 60 s tick costs one attribute read when it is not
                # due.  Off the loop and off the O(1) fast path (ADR-0048).
                self.submit_background(self._persist_reader_state)
                # A slow legacy drain can outlive a maintenance interval; never
                # stack another purge on top of a still-running one.
                if (
                    self._raw_capture_purge_future is None
                    or self._raw_capture_purge_future.done()
                ):
                    self._raw_capture_purge_future = self.submit_background(
                        self._purge_raw_capture
                    )
            except Exception:  # noqa: BLE001
                log.exception("maintenance cycle failed")
            try:
                # A fresh install whose startup discovery lost the race against
                # the first HA connection keeps retrying (rate-limited) until
                # measurement endpoints exist; a no-op afterwards.
                await self.maybe_bootstrap_topology()
            except Exception:  # noqa: BLE001
                log.exception("endpoint discovery retry failed")
            try:
                # dev.50: pick up an HA rename after startup (rate-limited; a
                # cheap no-op when every stored entity id is present).
                await self.maybe_reconcile_endpoint_entities()
            except Exception:  # noqa: BLE001
                log.exception("endpoint entity reconciliation failed")
            try:
                # dev.56: pick up an HA entity rename after startup (rate-limited;
                # a cheap no-op when every open load_state link is present).
                await self.maybe_reconcile_load_state_links()
            except Exception:  # noqa: BLE001
                log.exception("load_state link reconciliation failed")
            try:
                await asyncio.wait_for(self._stop_event.wait(), MAINTENANCE_INTERVAL_S)
                return
            except TimeoutError:
                continue


class EvidenceHistory:
    """I4's ``IdentifiabilityHistory`` over the S16 evidence repository.

    ``infer_group`` and L7 call ``history.events_touching(subjects, since)``;
    the repository only exposes ``history_rows_for_identifiability``.  Handing
    the bare repository to inference raised ``AttributeError`` as soon as a
    group had two or more candidates.  Each closed CONFIRMED/REVISED group row
    becomes one :class:`HistoryRow` whose ``subject_ids`` are the requested
    subjects that took part in it (``pattern`` value not ``None``; absent is
    never 0, HB §18).  A row in which none of them took part is skipped.
    """

    __slots__ = ("_repo",)

    def __init__(self, repo: Any) -> None:
        self._repo = repo

    def events_touching(self, subject_ids: Any, since: datetime) -> list[Any]:
        from ..runtime.interfaces import HistoryRow

        rows = self._repo.history_rows_for_identifiability(list(subject_ids), since)
        out: list[Any] = []
        for row in rows:
            touched = tuple(
                str(sid) for sid, delta in (row.get("pattern") or {}).items() if delta is not None
            )
            at = row.get("closed_at") or row.get("opened_at")
            if not touched or at is None:
                continue
            deltas = list(row.get("reader_deltas") or ())
            out.append(
                HistoryRow(
                    group_id=str(row["group_id"]),
                    at=at,
                    subject_ids=touched,
                    reader_ids=tuple(str(d.reader_id) for d in deltas),
                    delta_w_by_reader={str(d.reader_id): d.delta_w for d in deltas},
                    revision=int(row.get("revision") or 0),
                )
            )
        return out


class _LiveEstablished:
    """An ``EstablishedStructure`` for one steady solve of an exclusive reader."""

    def __init__(self, groups: Mapping[str, tuple[str, ...]], sums: Mapping[str, float]) -> None:
        self._groups = dict(groups)
        self._sums = dict(sums)

    def groups(self) -> Mapping[str, tuple[str, ...]]:
        return self._groups

    def group_sums(self) -> Mapping[str, float]:
        return self._sums

    def identities(self) -> Mapping[tuple[str, str], float]:
        return {}


class _StaticEstablished:
    """An empty ``EstablishedStructure`` for the first steady pass (DEC-22)."""

    def groups(self) -> Mapping[str, tuple[str, ...]]:
        return {}

    def identities(self) -> Mapping[tuple[str, str], float]:
        return {}


#: The reasons L7's ``Reconciler.run`` records (learning/reconciliation.py).
_RECONCILIATION_REASONS = frozenset(
    {
        "model_promotion",
        "topology_promotion",
        "mapping_promotion",
        "late_evidence",
        "manual",
        "replay",
    }
)


class _UnchangedInterpretation(Exception):
    """Control flow: the result equals the group's stored head; append nothing."""


def _record_reason(result: JointInferenceResult) -> Any:
    """The record ``reason`` for an inferred result (HB §12.3 lifecycle).

    ``window_closed`` when the group's lifecycle has finished, ``late_data``
    once a revision has superseded an earlier one, and ``initial`` for the first
    interpretation of a still-open group.  The reason describes *why* the
    interpretation changed; the status itself always comes from the result.
    """
    status = str(getattr(result.status, "value", result.status))
    if status in (EventGroupStatus.CONFIRMED.value, EventGroupStatus.UNRESOLVED.value):
        return "window_closed"
    if status == EventGroupStatus.REVISED.value:
        return "late_data"
    return "initial"


#: Bound on the per-group "already inferred" fingerprints (oldest evicted).
_INFERRED_FINGERPRINTS_MAX = 4096


def _group_key(group: EventGroup | None) -> str | None:
    return None if group is None else group.group_id


def _merge_window_samples(
    *groups: Sequence[tuple[datetime, float | None]],
) -> list[tuple[datetime, float | None]]:
    """Merge P4 window sample sequences, deduplicated by observed time."""
    merged: dict[datetime, float | None] = {}
    for samples in groups:
        for sample in samples:
            at, value = sample[0], sample[1]
            merged[at] = None if value is None else float(value)
    return sorted(merged.items(), key=lambda item: item[0])


def _lifecycle_text(value: Any) -> str:
    """A relationship edge's lifecycle as its lowercase string value."""
    return str(getattr(value, "value", value) or "").strip().lower()


def _inference_fingerprint(group: EventGroup) -> tuple[Any, ...]:
    """Everything of a group an inference result depends on."""
    return (
        group.revision,
        str(getattr(group.status, "value", group.status)),
        tuple(sub.sub_event_id for sub in group.sub_events),
        tuple((d.reader_id, d.delta_w, d.sigma_w) for d in group.reader_deltas),
        group.versions,
    )


def _steady_group(result: JointInferenceResult, at: datetime) -> EventGroup:
    """A lightweight synthetic group for a steady-pass result.

    ``versions`` is required by the K04 contract; omitting it made every steady
    publish raise ``ValidationError`` (swallowed by ``_steady_loop``), so no
    steady result was ever published.
    """
    return EventGroup(
        group_id=f"steady-{result.result_id}",
        revision=1,
        status=result.status,
        opened_at=at,
        versions=result.versions,
    )


def _event_time(event: Any) -> datetime | None:
    """``occurred_at`` of an HA device event, tolerant of mapping or object."""
    raw = (
        event.get("occurred_at")
        if isinstance(event, dict)
        else getattr(event, "occurred_at", None)
    )
    if isinstance(raw, datetime):
        return raw
    if isinstance(raw, str) and raw:
        try:
            return datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return None
    return None


@dataclass(slots=True)
class ComponentStatus:
    name: str
    running: bool = False
    restarts: int = 0
    last_error: str | None = None
    last_started_at: datetime | None = None

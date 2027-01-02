"""Diagnostics facade: health, status, quality, metrics and audit reads.

Owned by D5 after X03 (retention and storage health)."""

from __future__ import annotations

import contextlib
import logging
import time
from collections.abc import Mapping
from datetime import datetime, timedelta
from enum import Enum
from typing import Any

from ..api.facade import ENGINE_VERSION
from ..contracts import CONTRACT_VERSION, DataQualityReport, HealthResponse
from ..diagnostics.report import redact, run_diagnostics

log = logging.getLogger("wattmosaic.main")


class DiagnosticsApiMixin:
    """Behaviour for one responsibility of :class:`EngineCore`."""

    def verify_integrity(self) -> dict[str, Any]:
        """Run the expensive whole-file integrity check once and remember it.

        Called at startup (and by diagnostics).  The result is cached so the
        frequently-polled health endpoint can report it without re-scanning a
        multi-hundred-megabyte database on the event loop.
        """
        report: dict[str, Any] = {}
        try:
            report = self.db.integrity_check()
            self._integrity_ok = report.get("integrity") == "ok"
            self._integrity_error = None if self._integrity_ok else str(
                report.get("integrity", "error")
            )
        except Exception as exc:  # noqa: BLE001 - never fail startup on the probe
            self._integrity_ok = False
            self._integrity_error = f"{type(exc).__name__}: {exc}"
            report = {"integrity": self._integrity_error}
        self._integrity_report = report
        if self._integrity_ok is False:
            log.error("database integrity check failed: %s", self._integrity_error)
        else:
            log.info("database integrity check passed")
        return report

    def _cached_integrity_report(self) -> dict[str, Any] | None:
        """The full startup integrity report, without rescanning the file.

        ``verify_integrity`` runs once at startup; ``/diagnostics`` reuses that
        verdict (a second ``PRAGMA integrity_check`` on a multi-GB file took
        15 s on the live install).  When no scan has happened yet (a bare
        ``EngineCore`` in a test), run it once and cache it.
        """
        cached = getattr(self, "_integrity_report", None)
        if isinstance(cached, dict) and cached:
            return cached
        return self.verify_integrity()

    def health(self) -> HealthResponse:
        ha_connected = self.hasource.connected
        db_ok = True
        try:
            # Cheap liveness probe only. ``integrity_check`` is a whole-file
            # scan (seconds on a real database); running it here would block the
            # event loop on every health poll, and the App watchdog polls
            # ``/healthz`` -> this method every few seconds.  The full check runs
            # once at startup and on demand from diagnostics.
            self.db.ping()
        except Exception as exc:  # noqa: BLE001
            database = f"error: {type(exc).__name__}"
            db_ok = False
        else:
            if self._integrity_ok is False:
                # A startup integrity failure stays reported: the file is
                # readable enough to open, but it must not look healthy.
                database = str(self._integrity_error or "error")
                db_ok = False
            else:
                database = "ok"

        status = "ok"
        topology = self._topology_health()
        if self.inference_backend is None or not ha_connected or not db_ok:
            status = "degraded"
        # A topology-less engine answers every probe, ingests every sample and
        # emits nothing.  It must not report "ok": that is exactly the state that
        # made a fresh install look healthy in the bug report.
        if not topology["configured"]:
            status = "degraded"
        if not db_ok:
            status = "error"
        queue_depth = len(self.persist_queue)
        if queue_depth > max(1, self.config.queue_max_size // 2):
            status = "degraded"
        learning_status = self._learning_status_payload()
        learning_active = bool(learning_status.get("active", False))
        self._reported_learning_active = learning_active

        return HealthResponse(
            status=status,  # type: ignore[arg-type]
            contract_version=CONTRACT_VERSION,
            engine_version=ENGINE_VERSION,
            database=database,
            ha_connected=ha_connected,
            ha_last_event_at=self.hasource.last_event_at,
            uptime_seconds=round(time.monotonic() - self.started_at, 3),
            queue_depth=queue_depth,
            inference_last_run_at=self.inference_last_run_at,
            learning_active=learning_active,
            details={
                "inference_backend": (
                    type(self.inference_backend).__name__
                    if self.inference_backend is not None
                    else None
                ),
                "inference_error": self.inference_error,
                "ha_state": self.hasource.state.value,
                "topology": topology,
                # The honest answer to "is learning actually learning?".  It is
                # in ``details`` (an additive, schema-free object) rather than a
                # new top-level field so an older HA integration keeps parsing
                # the response unchanged.
                "learning_status": learning_status,
                # Whether raw CT readings are kept locally (ADR-0042).  HA's
                # recorder is the production history; raw capture is a debug
                # option.  ``details`` is additive and schema-free, so an older
                # integration keeps parsing this response unchanged.
                "raw_capture": {
                    "days": int(self.config.raw_capture_days),
                    "enabled": self.config.raw_capture_days > 0,
                },
                "samples_ingested": self.samples_ingested,
                "events_ingested": self.events_ingested,
                "queue": self.persist_queue.stats(),
                "aligner": self.aligner.stats(),
                "components": {
                    name: {
                        "running": st.running,
                        "restarts": st.restarts,
                        "last_error": st.last_error,
                    }
                    for name, st in self.component_status.items()
                },
            },
        )

    def _runtime_learning_available(self) -> bool:
        """True when this runtime has a real learning worker attached."""
        if getattr(self, "learning_worker", None) is not None:
            return True
        backend = getattr(self, "inference_backend", None)
        return getattr(backend, "learning_worker", None) is not None

    def _learning_status_payload(self) -> dict[str, Any]:
        """The backend's learning counters + ``effective_state``, or a reason.

        Never raises: ``/health`` is polled every few seconds by the App
        watchdog, and a backend accounting bug must not turn that into a 500.

        Truthfulness: without a runtime-owned worker (or a worker attached to
        the backend) there is no learning pipeline, so a backend that only
        claims a legacy ``learning`` attribute must not report ``enabled``.
        A backend that reports its own status (e.g. a test double with genuine
        accounting) is trusted as-is apart from the informational topology note.
        """
        backend = self.inference_backend
        if backend is None:
            from ..learning.reporting import (
                _persisted_block,
                read_persisted_summary,
            )

            persisted = _persisted_block(
                read_persisted_summary(getattr(self, "db", None))
            )
            summary = "No inference backend is installed."
            if persisted.get("available") and persisted.get("total"):
                summary += (
                    f" {persisted['total']} persisted learning observations exist "
                    f"({persisted['confirmed']} confirmed, {persisted['rejected']} rejected)."
                )
            return {
                "enabled": False,
                "active": False,
                "effective_state": "off",
                "summary": summary,
                "counters_scope": "since_start",
                "persisted": persisted,
                "newest_observation_at": persisted.get("newest_observation_at"),
            }
        status_fn = getattr(backend, "learning_status", None)
        if not callable(status_fn):
            available = self._runtime_learning_available()
            return {
                "enabled": available,
                "active": bool(available and getattr(self, "learning_active", False)),
                "effective_state": "off",
                "summary": (
                    "Learning is running; this inference backend does not report "
                    "sample accounting counters."
                    if available
                    else "This inference backend does not report learning accounting."
                ),
            }
        try:
            payload = status_fn()
        except Exception as exc:  # noqa: BLE001 - health must never fail
            return {
                "enabled": False,
                "active": False,
                "effective_state": "off",
                "summary": f"learning accounting failed: {type(exc).__name__}",
            }
        data = dict(payload) if isinstance(payload, dict) else {}
        # Any backend-reported status (including a test double with genuine
        # rejection accounting and no runtime worker) is preserved verbatim.
        self._add_blocked_reason_detail(data)
        return data

    @staticmethod
    def _add_blocked_reason_detail(status: dict[str, Any]) -> None:
        """Publish an informational note for a dynamic topology, without gating.

        Owner decision (OD-51, 2026-11-18): topology is *always* authoritative
        for inference and learning.  A candidate topology no longer blocks
        learning, so this no longer names a confirmation "cause" or remedy.  It
        only adds an informational ``topology_note`` describing the reduced
        confidence.  The topology is **never** auto-confirmed here (contract §6),
        because the wiring association is the user's assertion to make -- the
        no-auto-confirm invariant is kept, just not used as a learning gate.
        """
        from ..learning.reporting import DYNAMIC_TOPOLOGY_NOTE, DYNAMIC_TOPOLOGY_QUALITIES

        quality = str(status.get("topology_quality") or "").strip().lower()
        if quality in DYNAMIC_TOPOLOGY_QUALITIES and not status.get("topology_note"):
            # Informational only: a candidate topology is authoritative for
            # learning, carrying a reduced confidence, never a block/remedy.
            status["topology_note"] = DYNAMIC_TOPOLOGY_NOTE

    def inference_backend_status(self) -> dict[str, Any] | None:
        """Backend self-description for ``/status`` and diagnostics.

        Only plain metadata is returned; the backend never sees credentials and
        any nested secrets are redacted before leaving the core.
        """
        backend = self.inference_backend
        if backend is None:
            return None
        status_fn = getattr(backend, "status", None)
        data: dict[str, Any] = {"backend": type(backend).__name__}
        if callable(status_fn):
            try:
                reported = status_fn()
                if hasattr(reported, "model_dump"):
                    reported = reported.model_dump(mode="json")
                if isinstance(reported, dict):
                    data.update(reported)
            except Exception as exc:  # noqa: BLE001 - status is informational
                data["status_error"] = f"{type(exc).__name__}: {exc}"
        redacted = redact(data)
        return redacted if isinstance(redacted, dict) else data

    def _learning_block(self) -> dict[str, Any]:
        """The top-level ``learning`` block shared by /status and /diagnostics."""
        learning_status = self._learning_status_payload()
        return {
            "enabled": bool(learning_status.get("enabled", False)),
            "active": bool(learning_status.get("active", False)),
            "effective_state": learning_status.get("effective_state"),
            "summary": learning_status.get("summary"),
            "counters_scope": learning_status.get("counters_scope", "since_start"),
            # Since-start in-memory counters (same values as the nested
            # ``inference.backend_status.learning_status``), additive so
            # health/panel readers get one consistent block at top level.
            "samples_seen": learning_status.get("samples_seen", 0),
            "samples_accepted": learning_status.get("samples_accepted", 0),
            "samples_rejected": learning_status.get("samples_rejected", 0),
            "acceptance_rate": learning_status.get("acceptance_rate"),
            "rejection_reasons": learning_status.get("rejection_reasons") or {},
            "dominant_rejection_reason": learning_status.get(
                "dominant_rejection_reason"
            ),
            "dominant_rejection_count": learning_status.get(
                "dominant_rejection_count", 0
            ),
            "blocked_by": learning_status.get("blocked_by"),
            "mostly_rejected": learning_status.get("mostly_rejected"),
            "active_model_count": learning_status.get("active_model_count"),
            "persisted": learning_status.get("persisted"),
            "promotion_readiness": learning_status.get("promotion_readiness"),
            "newest_observation_at": learning_status.get("newest_observation_at"),
            # Informational only (OD-51): a dynamic topology is authoritative
            # for learning with reduced confidence, never a block/remedy.
            "topology_note": learning_status.get("topology_note"),
            "remedy": learning_status.get("remedy"),
        }

    def status(self) -> dict[str, Any]:
        health = self.health()
        try:
            db_stats = self.db.stats()
        except Exception:  # noqa: BLE001
            db_stats = {"error": "unavailable"}
        quality = self.latest_quality
        learning_block = self._learning_block()
        return {
            "status": health.status,
            "contract_version": CONTRACT_VERSION,
            "engine_version": ENGINE_VERSION,
            "mapping_version_id": self._matrix_version_id(),
            "started_at": self.started_wall,
            "uptime_seconds": health.uptime_seconds,
            "ha_connected": health.ha_connected,
            "ha_last_event_at": health.ha_last_event_at,
            "queue_depth": health.queue_depth,
            "inference": {
                "backend": health.details.get("inference_backend"),
                "degraded": self.inference_backend is None,
                "error": self.inference_error,
                "last_run_at": self.inference_last_run_at,
                "cycles": self.cycles,
                "backend_status": self.inference_backend_status(),
            },
            "learning": learning_block,
            "database": db_stats,
            "quality": (
                {"overall_score": quality.overall_score, "issues": len(quality.issues)}
                if quality is not None
                else None
            ),
            "ingestion": {
                "samples_ingested": self.samples_ingested,
                "events_ingested": self.events_ingested,
                "samples_persisted": self.samples_persisted,
                "events_persisted": self.events_persisted,
                "persistence_errors": self.persistence_errors,
                "queue": self.persist_queue.stats(),
            },
        }

    def quality_report(self) -> DataQualityReport:
        report = self.latest_quality
        if report is None:
            report = self._evaluate_quality()
        elif not hasattr(self, "_last_endpoint_coverage"):
            self._refresh_endpoint_coverage(report)
        return report

    def _refresh_endpoint_coverage(self, report: DataQualityReport) -> None:
        try:
            endpoints = self.db.repos.entities.endpoints(enabled_only=True)
        except Exception:  # noqa: BLE001 - coverage is additive
            endpoints = []
        self._last_endpoint_coverage = self._endpoint_coverage(endpoints, report, {})

    def quality(self) -> dict[str, Any]:
        """Quality report plus additive endpoint coverage counts (dev.51)."""
        report = self.quality_report()
        payload = report.model_dump(mode="json")
        coverage = getattr(self, "_last_endpoint_coverage", None)
        if not isinstance(coverage, Mapping):
            self._refresh_endpoint_coverage(report)
            coverage = getattr(self, "_last_endpoint_coverage", None)
        if isinstance(coverage, Mapping):
            payload["endpoints_enabled"] = coverage.get("enabled")
            payload["endpoints_with_sample"] = coverage.get("with_current_reading")
            # dev.53 E6: additive stale/missing counts so /quality and
            # /diagnostics agree (stale held values are not "with sample").
            payload["endpoints_stale"] = coverage.get("stale")
            payload["endpoints_missing"] = coverage.get("missing_count")
        return payload

    @staticmethod
    def _jsonable(value: Any) -> Any:
        """JSON-safe copy of a stored row (enums/datetimes to plain values)."""
        if isinstance(value, dict):
            return {str(k): DiagnosticsApiMixin._jsonable(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [DiagnosticsApiMixin._jsonable(item) for item in value]
        if isinstance(value, datetime):
            return value.isoformat()
        if isinstance(value, Enum):
            return value.value
        return value

    def inference_records(
        self, device_id: str, *, limit: int = 200, snapshot_id: str | None = None
    ) -> list[dict[str, Any]]:
        """The v3 append-only interpretation chain for one device, oldest first.

        Reads ``event_inference_records`` through the evidence repository (the
        legacy contract-2 table is empty since the 3.0 cutover and is no longer
        consulted).  Unknown devices and direct-measured loads with no v3
        records answer ``[]``; a missing repository or a read failure degrades
        to ``[]`` rather than a crash loop.

        Dev.71 item 470: with ``snapshot_id`` the chain is clamped to rows
        created at/before that persisted snapshot's ``computed_at`` so a pinned
        records read never shows a row newer than the pin; an unknown id falls
        back to the raw live chain (the pinned-drill convention).  Stored rows
        are never mutated.
        """
        if not device_id:
            return []
        try:
            repos = getattr(self.db, "repos", None)
            evidence = getattr(repos, "evidence", None) if repos is not None else None
            reader = getattr(evidence, "device_records_from_v3", None)
            if not callable(reader):
                return []
            rows = reader(device_id, limit=max(1, int(limit)))
        except Exception:  # noqa: BLE001
            return []
        entries = [self._jsonable(row) for row in rows]
        if not snapshot_id:
            return entries
        pin = self._snapshot_computed_at(snapshot_id)
        if pin is None:
            return entries
        from .snapshot import _parse_iso_instant

        clamped: list[dict[str, Any]] = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            created = _parse_iso_instant(entry.get("created_at"))
            if created is not None and created > pin:
                continue
            clamped.append(entry)
        return clamped

    def _snapshot_computed_at(self, snapshot_id: str) -> datetime | None:
        """``computed_at`` of a persisted snapshot, or ``None`` when unknown."""
        from .snapshot import _parse_iso_instant

        getter = getattr(self, "_snapshot_by_id", None)
        if not callable(getter):
            return None
        try:
            row = getter(snapshot_id)
        except Exception:  # noqa: BLE001 - unresolvable id: live fallback
            return None
        if row is None:
            return None
        stamp = (
            row.get("computed_at")
            if isinstance(row, Mapping)
            else getattr(row, "computed_at", None)
        )
        return _parse_iso_instant(stamp)

    def v3_device_records(self, device_id: str, *, limit: int = 200) -> list[dict[str, Any]]:
        """Alias used by the unregistered ``events.device_records`` handler."""
        return self.inference_records(device_id, limit=limit)

    #: dev.53 E7: what a component's ``residual_w`` is, stated honestly.
    RESIDUAL_BASIS_KIND = "signed_residual"
    RESIDUAL_DEFINITION = (
        "Residual, not measured power: R_r = Y_r - sum(child beta * Y_c) "
        "- sum(H_ri * P_i), the reader's measured power minus its accounted "
        "child readers and directly observed subject estimates. A main "
        "reader's residual is therefore smaller than its snapshot "
        "reader_measurement by the accounted child/subject power."
    )
    RESIDUAL_AGGREGATION = "newest_rows_in_window"

    def residual_components(self, *, hours: float = 24.0, limit: int = 500) -> dict[str, Any]:
        """Recent residual observations, never re-signed or zeroed."""
        since = self._clock() - timedelta(hours=max(0.0, float(hours)))
        try:
            rows = self.db.residual_history(since=since, limit=max(1, int(limit)))
        except Exception:  # noqa: BLE001
            return {
                "window_hours": float(hours),
                "count": 0,
                "components": [],
                "basis_kind": self.RESIDUAL_BASIS_KIND,
                "definition": self.RESIDUAL_DEFINITION,
                "aggregation": self.RESIDUAL_AGGREGATION,
            }
        components = []
        for row in rows:
            item = self._jsonable(row)
            if isinstance(item, dict):
                # dev.53 E7: each component names what its value is so the
                # Overview never reads a residual as the reader's power.
                item.setdefault("basis_kind", self.RESIDUAL_BASIS_KIND)
                item.setdefault("definition", self.RESIDUAL_DEFINITION)
                item.setdefault("aggregation", self.RESIDUAL_AGGREGATION)
            components.append(item)
        return {
            "window_hours": float(hours),
            "count": len(rows),
            "components": components,
            "basis_kind": self.RESIDUAL_BASIS_KIND,
            "definition": self.RESIDUAL_DEFINITION,
            "aggregation": self.RESIDUAL_AGGREGATION,
            "note": (
                "A residual is signed: a positive value is unaccounted load, a "
                "negative value is measured load that no device explains. "
                "Neither is clamped to zero."
            ),
        }

    def diagnostics(self) -> dict[str, Any]:
        report = run_diagnostics(
            config=self.config,
            database=self.db,
            hasource=self.hasource,
            aligner=self.aligner,
            quality=self.quality_engine,
            core=self,
            integrity_report=self._cached_integrity_report(),
        )
        # Adapter self-description (never credentials).
        report["inference_backend"] = self.inference_backend_status()
        # Item 191: /diagnostics carries the same top-level ``learning`` block
        # as /status (chloe's review).
        report["learning"] = self._learning_block()
        coverage = getattr(self, "_last_endpoint_coverage", None)
        if not isinstance(coverage, Mapping):
            with contextlib.suppress(Exception):
                self.quality_report()
            coverage = getattr(self, "_last_endpoint_coverage", None)
        if isinstance(coverage, Mapping):
            report["endpoints"] = dict(coverage)
        return report

    def metrics(self) -> str:
        health = self.health()
        queue = self.persist_queue.stats()
        aligner_stats = self.aligner.stats()
        quality = self.latest_quality
        lines = [
            "# HELP wattmosaic_up Engine process is up",
            "# TYPE wattmosaic_up gauge",
            "wattmosaic_up 1",
            "# HELP wattmosaic_engine_status Engine status label",
            "# TYPE wattmosaic_engine_status gauge",
            f'wattmosaic_engine_status{{status="{_prom_label(health.status)}"}} 1',
            "# HELP wattmosaic_ha_connected Home Assistant WebSocket connected",
            "# TYPE wattmosaic_ha_connected gauge",
            f"wattmosaic_ha_connected {1 if health.ha_connected else 0}",
            "# HELP wattmosaic_inference_backend_present Inference backend attached",
            "# TYPE wattmosaic_inference_backend_present gauge",
            f"wattmosaic_inference_backend_present {1 if self.inference_backend is not None else 0}",
            "# HELP wattmosaic_uptime_seconds Process uptime",
            "# TYPE wattmosaic_uptime_seconds counter",
            f"wattmosaic_uptime_seconds {health.uptime_seconds:.3f}",
            "# HELP wattmosaic_queue_depth Persistence queue depth",
            "# TYPE wattmosaic_queue_depth gauge",
            f"wattmosaic_queue_depth {queue['depth']}",
            "# HELP wattmosaic_queue_dropped_total Samples dropped by backpressure",
            "# TYPE wattmosaic_queue_dropped_total counter",
            f"wattmosaic_queue_dropped_total {queue['dropped']}",
            "# HELP wattmosaic_samples_ingested_total Samples received from Home Assistant",
            "# TYPE wattmosaic_samples_ingested_total counter",
            f"wattmosaic_samples_ingested_total {self.samples_ingested}",
            "# HELP wattmosaic_events_ingested_total Home Assistant state-change events received",
            "# TYPE wattmosaic_events_ingested_total counter",
            f"wattmosaic_events_ingested_total {self.events_ingested}",
            "# HELP wattmosaic_samples_persisted_total Samples written to SQLite",
            "# TYPE wattmosaic_samples_persisted_total counter",
            f"wattmosaic_samples_persisted_total {self.samples_persisted}",
            "# HELP wattmosaic_persistence_errors_total Failed persistence batches",
            "# TYPE wattmosaic_persistence_errors_total counter",
            f"wattmosaic_persistence_errors_total {self.persistence_errors}",
            "# HELP wattmosaic_channels_tracked Channels in the aligner",
            "# TYPE wattmosaic_channels_tracked gauge",
            f"wattmosaic_channels_tracked {aligner_stats['channels']}",
            "# HELP wattmosaic_quality_score Overall data quality score",
            "# TYPE wattmosaic_quality_score gauge",
            f"wattmosaic_quality_score {quality.overall_score if quality else 0.0}",
            "# HELP wattmosaic_contract_info Contract and engine version",
            "# TYPE wattmosaic_contract_info gauge",
            f'wattmosaic_contract_info{{version="{CONTRACT_VERSION}",engine="{ENGINE_VERSION}"}} 1',
        ]
        return "\n".join(lines) + "\n"

    def runtime_stats(self) -> dict[str, Any]:
        return {
            "samples_ingested": self.samples_ingested,
            "events_ingested": self.events_ingested,
            "samples_persisted": self.samples_persisted,
            "events_persisted": self.events_persisted,
            "persistence_errors": self.persistence_errors,
            "cycles": self.cycles,
            "queue": self.persist_queue.stats(),
            "components": {
                name: {
                    "running": st.running,
                    "restarts": st.restarts,
                    "last_error": st.last_error,
                }
                for name, st in self.component_status.items()
            },
        }

    def last_successful_processing_at(self) -> datetime | None:
        return self.last_successful_processing_at


def _prom_label(value: str) -> str:
    return str(value).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")

"""The ``EngineFacade`` protocol and its fallbacks.

The protocol is intentionally narrow: it mirrors the HTTP surface one-to-one in
snake_case.  Every method may return either a value or a coroutine; the server
awaits the result, so synchronous backends work too.

The return types are the authoritative contract models wherever one exists
(``HealthResponse``, ``InferenceSnapshot``, ...).  Methods without a
contract model return plain JSON-safe dicts/lists.

``NullFacade`` answers every call with :class:`FacadeUnavailable`, which the
server turns into HTTP 503 + ``ErrorResponse``.  API tests use it to prove the
transport works standalone, and the real engine replaces it at startup.
"""

from __future__ import annotations

import inspect
from typing import Any, Protocol, runtime_checkable

from .. import __version__ as ENGINE_VERSION
from ..contracts import CONTRACT_VERSION, ServiceCommand, ServiceResult
from .protocols import (
    DiagnosticsProvider,
    DiscoveryProvider,
    EndpointsProvider,
    EventRecordsProvider,
    MappingProvider,
    ModelsProvider,
    SnapshotProvider,
    TopologyProvider,
)


class FacadeUnavailable(RuntimeError):
    """Raised when a facade method cannot be served (→ HTTP 503)."""


class NotFound(LookupError):
    """Raised when a requested resource does not exist (→ HTTP 404)."""


class InvalidRequest(ValueError):
    """Raised for a semantically invalid request (→ HTTP 400).

    The generic transport error.  ``POST /commands`` and the long-standing
    read routes keep answering 400 for it, which is the contract their callers
    (the HA integration, the panel) were built against.
    """


class Conflict(RuntimeError):
    """A declaration contradicts state another writer already stored (→ HTTP 409).

    Distinct from 422 (the body itself violates the contract) and from an
    idempotent replay (which succeeds and returns the stored row).  The
    declaration services raise their own error types
    (:class:`~wattmosaic_engine.devices.service.DeclarationConflict`,
    :class:`~wattmosaic_engine.versioning.service.VersionConflictError`) and the
    core translates them into this one, so the transport never has to import an
    engine service.
    """


class UnprocessableRequest(InvalidRequest):
    """A *declaration* the engine understood but refuses as invalid (→ HTTP 422).

    The declarative write surfaces (``POST /entity-links``,
    ``POST /physical-devices``, ``POST /mapping-edges``) take a contract-shaped
    body.  A body that parses as JSON but violates the contract -- an unknown
    ``role``, a ``subject_kind``/``observability`` pair the contract forbids, an
    unknown ``origin`` -- is a different failure from malformed JSON, so it gets
    its own status instead of being flattened into ``bad_request``.

    Subclassing :class:`InvalidRequest` keeps every existing ``except
    InvalidRequest`` working; the server maps this class first, so only these
    routes answer 422.
    """


async def maybe_await(value: Any) -> Any:
    """Await ``value`` when it is awaitable, otherwise return it unchanged."""
    if inspect.isawaitable(value):
        return await value
    return value


@runtime_checkable
class EngineFacade(
    SnapshotProvider,
    TopologyProvider,
    MappingProvider,
    ModelsProvider,
    DiscoveryProvider,
    EndpointsProvider,
    EventRecordsProvider,
    DiagnosticsProvider,
    Protocol,
):
    """Everything the HTTP layer needs from the engine.

    This is the composition of the seven per-area protocols in
    :mod:`api.protocols`.  It declares no methods of its own, so existing
    facades and test doubles that satisfy the old monolithic protocol keep
    working unchanged.
    """


class NullFacade:
    """A facade that is not wired to an engine.

    Used before startup finishes and in transport tests.  Every method raises
    :class:`FacadeUnavailable`; ``health`` reports a degraded engine rather than
    failing so health checks can distinguish "not ready" from "broken".
    """

    def __init__(self, reason: str = "inference backend not installed") -> None:
        self.reason = reason

    def health(self) -> dict[str, Any]:
        return {
            "status": "degraded",
            "contract_version": CONTRACT_VERSION,
            "engine_version": ENGINE_VERSION,
            "database": "unavailable",
            "ha_connected": False,
            "ha_last_event_at": None,
            "uptime_seconds": 0.0,
            "queue_depth": 0,
            "inference_last_run_at": None,
            "learning_active": False,
            "details": {"facade": "null", "reason": self.reason},
        }

    def _unavailable(self, *_: Any, **__: Any) -> Any:
        raise FacadeUnavailable(self.reason)

    def status(self) -> Any:
        return self._unavailable()

    def panel_tree(self, *, include_nesting: bool = False) -> Any:
        return self._unavailable()

    def quality(self) -> Any:
        return self._unavailable()

    def diagnostics(self) -> Any:
        return self._unavailable()

    def inference_records(
        self, device_id: str, *, limit: int = 200, snapshot_id: str | None = None
    ) -> Any:
        return self._unavailable()

    def v3_device_records(self, device_id: str, *, limit: int = 200) -> Any:
        return self._unavailable()

    def device_recent_events(self, device_id: str, *, limit: int = 20) -> Any:
        return self._unavailable()

    def residual_components(self, *, hours: float = 24.0, limit: int = 500) -> Any:
        return self._unavailable()

    def models(self, device_id: str) -> Any:
        return self._unavailable()

    def mapping_summary(self) -> Any:
        return self._unavailable()

    def command(self, command: ServiceCommand) -> Any:
        return self._unavailable()

    def discover_placements(
        self,
        *,
        lookback_hours: float = 24.0,
        apply: bool | None = None,
        include_groups: bool = True,
        max_candidates: int = 200,
    ) -> Any:
        """No engine, so nothing was analysed and nothing may be applied.

        Returning a shaped answer rather than raising keeps the transport usable
        before startup finishes: a caller can render "not available" without
        special-casing one endpoint.
        """
        return {
            "ok": False,
            "detail": "not available",
            "accepted": [],
            "refused": {},
            "groups": [],
        }

    def export(self, device_id: str) -> Any:
        return self._unavailable()

    def metrics(self) -> Any:
        return self._unavailable()

    def reset_database(self) -> Any:
        raise FacadeUnavailable(self.reason)


class StubFacade(NullFacade):
    """A deterministic in-memory facade for tests and demos.

    ``StubFacade`` implements every read endpoint with small, fixed data so the
    HTTP surface can be exercised end to end without an inference engine.  It is
    never used in production: ``main`` wires the real ``EngineCore``.
    """

    def __init__(self) -> None:
        super().__init__("stub facade")
        #: The v3 topology read: no active version and no edges yet.
        self._topology_v3: dict[str, Any] = {
            "active_version": None,
            "edges": [],
            "primary_display_tree": [],
            "discovery": {
                "counts": {"candidate": 0, "provisional": 0, "structural": 0, "conflicted": 0},
                "top_pairs": [],
                "thresholds": {
                    "MIN_SUPPORT_PROVISIONAL": 3,
                    "MIN_INDEPENDENT_CAUSES": 2,
                    "MIN_SUPPORT_STRUCTURAL": 8,
                },
            },
        }
        self.commands: list[ServiceCommand] = []
        #: Deterministic in-memory declarations (never shared with a real DB).
        self._declared_devices: dict[str, Any] = {}
        self._declared_links: list[Any] = []
        self._declared_mapping_edges: dict[str, Any] = {}
        self._declared_mapping_sequence = 0

    def health(self) -> dict[str, Any]:
        return {
            "status": "ok",
            "contract_version": CONTRACT_VERSION,
            "engine_version": ENGINE_VERSION,
            "database": "ok",
            "ha_connected": True,
            "ha_last_event_at": None,
            "uptime_seconds": 0.0,
            "queue_depth": 0,
            "inference_last_run_at": None,
            "learning_active": False,
            "details": {"facade": "stub"},
        }

    def status(self) -> dict[str, Any]:
        return {
            "status": "ok",
            "facade": "stub",
            "contract_version": CONTRACT_VERSION,
            "engine_version": ENGINE_VERSION,
            "uptime_seconds": 0.0,
            "learning_active": False,
        }

    def topology_v3(self, *, lifecycles: Any = None) -> dict[str, Any]:
        return dict(self._topology_v3)

    def panel_tree(self, *, include_nesting: bool = False) -> dict[str, Any]:
        """An empty v3 panel tree (the stub has no endpoints and no edges)."""
        return {
            "version": 2,
            "status": "confirmed",
            "generated_at": "2026-01-01T00:00:00Z",
            "topology_version": None,
            "stats": {
                "panels": 0,
                "circuits": 0,
                "devices": 0,
                "unplaced_devices": 0,
                "unplaced_circuits": 0,
                "max_depth": 0,
                "duplicate_feeds": 0,
                "channels": 0,
                "feed_circuits": 0,
            },
            "roots": [],
            "flat": {"panels": [], "circuits": [], "devices": []},
            "notes": [],
        }

    def quality(self) -> dict[str, Any]:
        return {
            "timestamp": "2026-01-01T00:00:00+00:00",
            "overall_score": 1.0,
            "channels": {},
            "issues": [],
        }

    def diagnostics(self) -> dict[str, Any]:
        return {"generated_at": "2026-01-01T00:00:00+00:00", "facade": "stub", "ok": True}

    def inference_records(
        self, device_id: str, *, limit: int = 200, snapshot_id: str | None = None
    ) -> list[dict[str, Any]]:
        return []

    def v3_device_records(self, device_id: str, *, limit: int = 200) -> list[dict[str, Any]]:
        return []

    def device_recent_events(self, device_id: str, *, limit: int = 20) -> list[dict[str, Any]]:
        return []

    def residual_components(self, *, hours: float = 24.0, limit: int = 500) -> dict[str, Any]:
        return {
            "window_hours": float(hours),
            "count": 0,
            "components": [],
            "basis_kind": "signed_residual",
            "aggregation": "newest_rows_in_window",
        }

    def models(self, device_id: str) -> dict[str, Any]:
        return {"device_id": device_id, "active": None, "versions": []}

    def mapping_summary(self) -> dict[str, Any]:
        """Deterministic summary over the stub's declared mapping edges."""
        from ..contracts import EdgeLifecycleV3, Observability

        lifecycle_counts = {str(state.value): 0 for state in EdgeLifecycleV3}
        observability_counts = {str(state.value): 0 for state in Observability}
        edges = list(self._declared_mapping_edges.values())
        for edge in edges:
            lifecycle = str(getattr(edge.lifecycle, "value", edge.lifecycle))
            lifecycle_counts[lifecycle] = lifecycle_counts.get(lifecycle, 0) + 1
            observability = str(getattr(edge.observability, "value", edge.observability))
            observability_counts[observability] = (
                observability_counts.get(observability, 0) + 1
            )
        active_id = f"map-{self._declared_mapping_sequence + 1}"
        recent_versions: list[dict[str, Any]] = []
        if edges:
            recent_versions.append(
                {
                    "version_id": active_id,
                    "number": self._declared_mapping_sequence + 1,
                    "status": "active",
                    "created_at": self._stub_now().isoformat(),
                    "digest": "stub",
                    "edge_count": len(edges),
                }
            )
        return {
            "active_version_id": active_id,
            "edge_count": len(edges),
            "lifecycle_counts": lifecycle_counts,
            "observability_counts": observability_counts,
            "recent_versions": recent_versions,
        }

    def command(self, command: ServiceCommand) -> ServiceResult:
        self.commands.append(command)
        return ServiceResult(ok=True, command=command.command, detail="stub")

    def export(self, device_id: str) -> dict[str, Any]:
        return {"device_id": device_id, "exported_at": "2026-01-01T00:00:00+00:00", "data": {}}

    def metrics(self) -> str:
        return "# HELP wattmosaic_up Engine process is up\n# TYPE wattmosaic_up gauge\nwattmosaic_up 1\n"

    # -- deterministic in-memory declarations ------------------------------ #
    def _stub_now(self) -> Any:
        from datetime import UTC, datetime

        return datetime(2026, 1, 1, tzinfo=UTC)

    def declare_device(self, payload: Any) -> dict[str, Any]:
        """Deterministic ``POST /physical-devices`` against a fixed clock."""
        from ..api.facade import Conflict as ConflictError
        from ..api.facade import UnprocessableRequest
        from ..devices.declarations import device_from_payload
        from ..devices.service import _same_device_declaration

        try:
            device = device_from_payload(payload, now=self._stub_now())
        except ValueError as exc:
            raise UnprocessableRequest(str(exc)) from exc
        stored = self._declared_devices.get(device.device_id)
        if stored is not None:
            if _same_device_declaration(stored, device):
                return {"device": stored.model_dump(mode="json"), "created": False}
            raise ConflictError(
                f"device {device.device_id!r} is already declared with different fields"
            )
        self._declared_devices[device.device_id] = device
        return {"device": device.model_dump(mode="json"), "created": True}

    def declare_entity_link(self, payload: Any) -> dict[str, Any]:
        """Deterministic ``POST /entity-links``; targets must be declared first."""
        from ..api.facade import NotFound as NotFoundError
        from ..api.facade import UnprocessableRequest
        from ..devices.declarations import entity_link_from_payload

        try:
            link = entity_link_from_payload(payload, now=self._stub_now())
        except ValueError as exc:
            raise UnprocessableRequest(str(exc)) from exc
        kind = str(getattr(link.target_kind, "value", link.target_kind))
        if kind != "device" or str(link.target_id) not in self._declared_devices:
            raise NotFoundError(
                f"no {kind} {link.target_id!r} to link {link.entity_id!r} to"
            )
        role = str(getattr(link.role, "value", link.role))
        superseded: list[dict[str, Any]] = []
        for stored in self._declared_links:
            if (
                stored.valid_until is None
                and stored.entity_id == link.entity_id
                and str(stored.target_kind) == kind
                and str(stored.target_id) == link.target_id
                and str(getattr(stored.role, "value", stored.role)) == role
            ):
                return {
                    "link": stored.model_dump(mode="json"),
                    "created": False,
                    "superseded": [],
                }
        kept: list[Any] = []
        from datetime import timedelta

        valid_from = link.valid_from
        for stored in self._declared_links:
            if (
                stored.entity_id == link.entity_id
                and str(stored.target_kind) == kind
                and str(stored.target_id) == link.target_id
                and stored.valid_until is None
            ):
                # Mirror the real store: the old row is closed strictly after
                # it started, and the replacement begins where it ends (the
                # primary key includes ``valid_from``, not the role).
                until = max(link.valid_from, stored.valid_from + timedelta(microseconds=1))
                closed = stored.model_copy(update={"valid_until": until})
                superseded.append(closed.model_dump(mode="json"))
                kept.append(closed)
                if until > valid_from:
                    valid_from = until
            else:
                kept.append(stored)
        if valid_from != link.valid_from:
            link = link.model_copy(update={"valid_from": valid_from})
        kept.append(link)
        self._declared_links[:] = kept
        return {
            "link": link.model_dump(mode="json"),
            "created": True,
            "superseded": superseded,
        }

    def declare_mapping_edge(self, payload: Any) -> dict[str, Any]:
        """Deterministic ``POST /mapping-edges`` over declared stub devices."""
        from ..api.facade import Conflict as ConflictError
        from ..api.facade import NotFound as NotFoundError
        from ..api.facade import UnprocessableRequest
        from ..devices.declarations import (
            mapping_edge_from_payload,
            mapping_edge_id_for,
            same_mapping_declaration,
        )

        try:
            declaration = mapping_edge_from_payload(payload, now=self._stub_now())
        except ValueError as exc:
            raise UnprocessableRequest(str(exc)) from exc
        fields = declaration.fields
        kind = str(fields["subject_kind"])
        subject = str(fields["subject_id"])
        endpoint = str(fields["endpoint_id"])
        if kind != "device" or subject not in self._declared_devices:
            raise NotFoundError(f"no {kind} {subject!r} to map")
        candidate = declaration.edge("pending")
        for stored in self._declared_mapping_edges.values():
            if (
                str(stored.subject_kind) == kind
                and str(stored.subject_id) == subject
                and str(stored.endpoint_id) == endpoint
            ):
                if same_mapping_declaration(stored, candidate):
                    return {
                        "edge": stored.model_dump(mode="json"),
                        "mapping_version_id": f"map-{self._declared_mapping_sequence + 1}",
                        "created": False,
                        "promoted": True,
                    }
                raise ConflictError(
                    f"{kind} {subject!r} is already mapped to {endpoint!r} with different fields"
                )
        edge_id = mapping_edge_id_for(kind, subject, endpoint, taken=set(self._declared_mapping_edges))
        edge = declaration.edge(edge_id)
        self._declared_mapping_edges[edge_id] = edge
        self._declared_mapping_sequence += 1
        return {
            "edge": edge.model_dump(mode="json"),
            "mapping_version_id": f"map-{self._declared_mapping_sequence + 1}",
            "created": True,
            "promoted": bool(declaration.promote),
        }



__all__ = [
    "ENGINE_VERSION",
    "Conflict",
    "EngineFacade",
    "FacadeUnavailable",
    "InvalidRequest",
    "NotFound",
    "NullFacade",
    "StubFacade",
    "UnprocessableRequest",
    "maybe_await",
]

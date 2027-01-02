"""Area protocols that compose into :class:`~wattmosaic_engine.api.facade.EngineFacade`.

The HTTP layer's dependency on the engine is expressed as a set of small,
per-area Protocols instead of one monolithic interface.  Each protocol mirrors
one group of route modules (``api/routes/<area>.py``), so a future task can
replace or extend a single area without redefining what every other area must
provide.  :class:`EngineFacade` simply composes them; it adds no methods of its
own, so existing facades and test doubles keep working unchanged.

Every method returns ``Any`` on purpose: a facade may return a contract model,
a plain JSON-safe dict, or a coroutine resolving to either.  The transport
awaits through ``maybe_await`` and serialises centrally, exactly as before.
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from ..contracts import ServiceCommand


@runtime_checkable
class SnapshotProvider(Protocol):
    """Latest-state reads: health, status and the current v3 device view."""

    def health(self) -> Any: ...

    def status(self) -> Any: ...

    def snapshot_v3(self) -> Any: ...

    def devices_v3(self) -> Any: ...

    def device_v3(self, device_id: str, *, snapshot_id: str | None = None) -> Any: ...

    def device_recent_events(self, device_id: str, *, limit: int = 20) -> Any: ...

    def groups_v3(self) -> Any: ...

    def group_v3(self, group_id: str) -> Any: ...

    def provenance(self, kind: str, identifier: str) -> Any: ...


@runtime_checkable
class TopologyProvider(Protocol):
    """Topology reads (writes now go through the per-edge v3 routes)."""


    def topology_v3(self, *, lifecycles: Any = None) -> Any: ...

    def panel_tree(self, *, include_nesting: bool = False) -> Any: ...




@runtime_checkable
class MappingProvider(Protocol):
    """The v3 matrix, its audit artifacts and the mapping-edge declaration.

    The ``matrix_*`` methods serve the ``/matrix`` route and its HB §19.4
    drill-downs from the materialised view (M3).  They are optional on older
    facades: the transport falls back to a 503 when one is absent.  The legacy
    ``GET /mapping`` serves only ``mapping_summary`` (active version, edge
    counts by lifecycle/observability, recent versions); the legacy
    ``mapping_matrix`` bulk projection was removed at Z1.

    ``declare_mapping_edge`` takes the raw JSON body of ``POST /mapping-edges``
    (the declaration builder validates it), appends a candidate mapping version
    and only promotes it when the body asks to.  A facade that does not declare
    it answers 503, exactly like the other optional areas.
    """

    def declare_mapping_edge(self, payload: Any) -> Any: ...

    def matrix_fingerprint(self) -> Any: ...

    def matrix_etag(self) -> Any: ...

    def matrix_payload(self, query: Any = None) -> Any: ...

    def matrix_cell_detail(
        self, row_id: str, reader_id: str, *, row_kind: str | None = None
    ) -> Any: ...

    def matrix_reader_detail(self, reader_id: str) -> Any: ...

    def matrix_row_detail(self, row_id: str) -> Any: ...

    def mapping_summary(self) -> Any: ...

    def inference_records(
        self, device_id: str, *, limit: int = 200, snapshot_id: str | None = None
    ) -> Any: ...

    def residual_components(self, *, hours: float = 24.0, limit: int = 500) -> Any: ...


@runtime_checkable
class EventRecordsProvider(Protocol):
    """The v3 per-device interpretation chain (``events.device_records``)."""

    def v3_device_records(self, device_id: str, *, limit: int = 200) -> Any: ...


@runtime_checkable
class EndpointsProvider(Protocol):
    """Measurement Endpoint reads, the D2 scope/update writes and declarations.

    ``declare_device`` and ``declare_entity_link`` take the raw JSON body of
    ``POST /physical-devices`` and ``POST /entity-links``; the pure builders in
    :mod:`wattmosaic_engine.devices.declarations` validate them, so the facade
    never sees an unvalidated shape.  Both are append-only and idempotent, and
    a facade without them answers 503.
    """

    def endpoints(self) -> Any: ...

    def endpoint(self, endpoint_id: str) -> Any: ...

    def declare_device(self, payload: Any) -> Any: ...

    def declare_entity_link(self, payload: Any) -> Any: ...

    def set_endpoint_scope(
        self, endpoint_id: str, action: str, subject_id: str | None = None
    ) -> Any: ...

    def update_endpoint(
        self, endpoint_id: str, *, display_name: str | None = None, enabled: bool | None = None
    ) -> Any: ...


@runtime_checkable
class ModelsProvider(Protocol):
    """Power-model reads for one device."""

    def models(self, device_id: str) -> Any: ...


@runtime_checkable
class DiscoveryProvider(Protocol):
    """Whole-house placement discovery (a bounded background job)."""

    def discover_placements(
        self,
        *,
        lookback_hours: float = 24.0,
        apply: bool | None = None,
        include_groups: bool = True,
        max_candidates: int = 200,
    ) -> Any: ...


@runtime_checkable
class DiagnosticsProvider(Protocol):
    """Quality, diagnostics, commands, export, metrics and reset."""

    def quality(self) -> Any: ...

    def diagnostics(self) -> Any: ...

    def command(self, command: ServiceCommand) -> Any: ...

    def export(self, device_id: str) -> Any: ...

    def metrics(self) -> Any: ...

    def reset_database(self) -> Any: ...


__all__ = [
    "DiagnosticsProvider",
    "DiscoveryProvider",
    "EndpointsProvider",
    "EventRecordsProvider",
    "MappingProvider",
    "ModelsProvider",
    "SnapshotProvider",
    "TopologyProvider",
]

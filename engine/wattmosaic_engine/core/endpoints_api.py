"""Measurement Endpoint facade (D2) and the declarative device/link writes.

``api/routes/endpoints.py`` calls ``endpoints()``, ``endpoint(id)``,
``set_endpoint_scope`` and ``update_endpoint`` on the facade.  The D2
``DeviceService`` owns that logic (its ``EndpointFacade`` adapter); this mixin
binds it to the engine's database and injected clock and maps a missing
endpoint or a bad action onto the transport's error types.

``POST /physical-devices`` and ``POST /entity-links`` are declarative and
append-only, so they bypass the ``EndpointFacade`` adapter and use
``DeviceService`` directly:

* the body is validated by the pure builders in
  :mod:`wattmosaic_engine.devices.declarations` (contract ``extra="forbid"``),
  and a contract violation is a 422 -- the body parsed but is not a declaration;
* an unknown link target is a 404, never a link to a subject that does not
  exist (the engine must not invent evidence for a device nobody declared);
* a second, different declaration under an existing id is a 409 from
  ``DeclarationConflict``; an identical replay returns the stored row with 201.
"""

from __future__ import annotations

from typing import Any

from ..api.facade import Conflict, InvalidRequest, NotFound, UnprocessableRequest
from ..contracts import HaEntityLink, PhysicalDevice, utcnow
from ..devices.declarations import device_from_payload, entity_link_from_payload
from ..devices.service import DeclarationConflict, DeviceService


class EndpointsApiMixin:
    """Behaviour for one responsibility of :class:`EngineCore`."""

    def _endpoint_facade(self) -> Any:
        from ..devices.service import DeviceService

        clock = getattr(self, "_clock", None)
        # The live VersionService, so a scope confirm/reject also maintains the
        # subject's mapping edge and the runtime sees it on promotion.  Before
        # the runtime is wired, a service over the same repositories persists
        # the edge; it is not cached, so later wiring still happens.
        versions = getattr(self, "version_service", None)
        if versions is None:
            from ..versioning import VersionService

            versions = VersionService(
                topology_repo=self.db.repos.topology_v3,
                mapping_repo=self.db.repos.mapping,
                clock=clock or utcnow,
                model_set_id="mset-engine",
            )
        return DeviceService(self.db, clock=clock, versions=versions).as_facade()

    def _device_service(self) -> DeviceService:
        """The D2 service bound to this engine's database and injected clock."""
        return DeviceService(self.db, clock=getattr(self, "_clock", None))

    def endpoints(self) -> dict[str, Any]:
        """Every valid S13 endpoint, contract-shaped (``{"endpoints": [...]}``)."""
        return self._endpoint_facade().endpoints()

    def endpoint(self, endpoint_id: str) -> dict[str, Any]:
        """One contract-shaped endpoint; :class:`NotFound` when it is unknown."""
        found = self._endpoint_facade().endpoint(endpoint_id)
        if found is None:
            raise NotFound(f"no endpoint {endpoint_id!r}")
        return found

    def set_endpoint_scope(
        self, endpoint_id: str, action: str, subject_id: str | None = None
    ) -> dict[str, Any]:
        try:
            return self._endpoint_facade().set_endpoint_scope(endpoint_id, action, subject_id)
        except KeyError as exc:
            raise NotFound(f"no endpoint {endpoint_id!r}") from exc
        except ValueError as exc:
            raise InvalidRequest(str(exc)) from exc

    def update_endpoint(
        self,
        endpoint_id: str,
        *,
        display_name: str | None = None,
        enabled: bool | None = None,
    ) -> dict[str, Any]:
        try:
            return self._endpoint_facade().update_endpoint(
                endpoint_id, display_name=display_name, enabled=enabled
            )
        except KeyError as exc:
            raise NotFound(f"no endpoint {endpoint_id!r}") from exc

    # -- declarative writes (POST /physical-devices, POST /entity-links) --- #

    def declare_device(self, payload: Any) -> dict[str, Any]:
        """Declare one Physical Device; idempotent, never overwrites (201).

        The id is generated (``pd_<ulid>``) unless the body supplies one, so a
        legacy id is preserved verbatim (DEC-04).  A replay of the same
        declaration returns the stored row; a different declaration under an
        existing id is a 409, because a second writer must not replace another
        writer's device.
        """
        device = self._declared_device(payload)
        try:
            stored, created = self._device_service().declare_device(device)
        except DeclarationConflict as exc:
            raise Conflict(str(exc)) from exc
        return {
            "device": stored.model_dump(mode="json"),
            "created": created,
        }

    def declare_entity_link(self, payload: Any) -> dict[str, Any]:
        """Declare what one HA entity means for one subject (201).

        The target must already exist (404 otherwise): a link to an unknown
        device or component would be evidence for something nobody declared.
        A replay is idempotent, and a different role for the same entity and
        subject supersedes the open link append-only -- the old row keeps its
        history and is reported in ``superseded``.
        """
        link = self._declared_entity_link(payload)
        service = self._device_service()
        if not service.target_exists(str(link.target_kind), str(link.target_id)):
            raise NotFound(
                f"no {link.target_kind} {link.target_id!r} to link {link.entity_id!r} to"
            )
        stored, created, superseded = service.declare_entity_link(link)
        return {
            "link": stored.model_dump(mode="json"),
            "created": created,
            "superseded": [row for row in superseded],
        }

    def _declared_device(self, payload: Any) -> PhysicalDevice:
        try:
            return device_from_payload(payload, now=self._declaration_clock())
        except ValueError as exc:  # pydantic's ValidationError subclasses ValueError
            raise UnprocessableRequest(str(exc)) from exc

    def _declared_entity_link(self, payload: Any) -> HaEntityLink:
        try:
            return entity_link_from_payload(payload, now=self._declaration_clock())
        except ValueError as exc:  # pydantic's ValidationError subclasses ValueError
            raise UnprocessableRequest(str(exc)) from exc

    def _declaration_clock(self) -> Any:
        """The engine's injected clock (never a wall clock read in this module)."""
        clock = getattr(self, "_clock", None)
        if callable(clock):
            return clock()
        from ..contracts import utcnow

        return utcnow()


__all__ = ["EndpointsApiMixin"]

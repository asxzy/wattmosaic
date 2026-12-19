"""Pure builders for the three declarative write surfaces.

``POST /physical-devices``, ``POST /entity-links`` and ``POST /mapping-edges``
take a contract-shaped JSON body.  Everything that turns that body into a
contract belongs here, so the real :class:`~wattmosaic_engine.main.EngineCore`
and the deterministic :class:`~wattmosaic_engine.api.facade.StubFacade` validate
exactly the same way and neither invents a second shape.

Design rules:

* **Server-owned defaults only.**  ``created_at`` (device) and ``valid_from``
  (link/edge) default to the injected clock; an omitted ``role`` defaults to
  ``load_state`` and an omitted ``declared_by`` to ``user``.  Nothing else is
  defaulted: ``observability`` has no honest default for a mapping edge, so a
  missing one is the caller's error rather than a guess.
* **The contract is the validator.**  Bodies are handed to the K01/K03 models
  (``extra="forbid"``), so an unknown key, an unknown enum value or a forbidden
  ``subject_kind``/``observability`` pair raises :class:`pydantic.ValidationError`
  and the transport answers 422.  The only errors raised here are that
  ``ValidationError`` and ``ValueError`` for a non-object payload.
* **No I/O, no clock read, no database.**  The clock and the id factory are
  injected, so a test can pin both.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from ..contracts import (
    EdgeEvidence,
    EdgeLifecycleV3,
    HaEntityLink,
    MappingEdge,
    PhysicalDevice,
)
from .service import new_device_id

#: What an HA entity means when the caller does not say.  A state entity that
#: proves an appliance is running is the common setup-flow case; every other
#: role has to be stated explicitly, because guessing one would fabricate
#: evidence (HB §18).
DEFAULT_ENTITY_LINK_ROLE = "load_state"

#: Who a declaration is attributed to when the caller does not say.
DEFAULT_DECLARED_BY = "user"

#: Default device origin for a user declaration (``user``, never ``migration``).
DEFAULT_DEVICE_ORIGIN = "user"

#: The lifecycle a mapping edge gets when the request does not promote its
#: version.  A proposal is a candidate until it is corroborated (HB §4.3).
DEFAULT_MAPPING_LIFECYCLE = EdgeLifecycleV3.CANDIDATE.value

#: The lifecycle a mapping edge gets when the same request also promotes the
#: mapping version: promoting *is* the assertion that this mapping is current,
#: so the edge is ``confirmed`` unless the body says otherwise.
PROMOTED_MAPPING_LIFECYCLE = EdgeLifecycleV3.CONFIRMED.value


def _require_object(payload: Any) -> dict[str, Any]:
    """A mutable copy of a JSON object body, or ``ValueError``."""
    if not isinstance(payload, Mapping):
        raise ValueError("request body must be a JSON object")
    return dict(payload)


def device_from_payload(
    payload: Any,
    *,
    now: datetime,
    device_id_factory: Callable[[datetime], str] = new_device_id,
) -> PhysicalDevice:
    """Build a :class:`PhysicalDevice` from a ``POST /physical-devices`` body.

    ``device_id`` is generated (``pd_<ulid>``) when omitted and used verbatim
    when supplied -- a legacy id is preserved (DEC-04).  ``origin`` defaults to
    ``user`` and ``created_at`` to the injected clock, both server-owned.
    """
    body = _require_object(payload)
    device_id = body.get("device_id")
    if device_id is None:
        device_id = device_id_factory(now)
    body["device_id"] = device_id
    body.setdefault("origin", DEFAULT_DEVICE_ORIGIN)
    body.setdefault("created_at", now)
    return PhysicalDevice(**body)


def entity_link_from_payload(payload: Any, *, now: datetime) -> HaEntityLink:
    """Build an :class:`HaEntityLink` from a ``POST /entity-links`` body.

    ``role`` defaults to ``load_state`` (the setup flow's behavioural-state
    link), ``declared_by`` to ``user`` and ``valid_from`` to the injected clock.
    An invalid role -- including the retired spelling ``"state"`` -- is a
    contract error, never silently coerced.
    """
    body = _require_object(payload)
    body.setdefault("role", DEFAULT_ENTITY_LINK_ROLE)
    body.setdefault("declared_by", DEFAULT_DECLARED_BY)
    body.setdefault("valid_from", now)
    return HaEntityLink(**body)


@dataclass(frozen=True)
class MappingEdgeDeclaration:
    """A validated mapping-edge declaration, before it becomes a version.

    ``promote`` is transport-level intent (does this declaration also become
    the active mapping version?), so it is kept beside the edge fields rather
    than smuggled into the :class:`MappingEdge` contract.
    """

    fields: dict[str, Any] = field(default_factory=dict)
    promote: bool = False
    lifecycle_explicit: bool = False

    def edge(self, mapping_edge_id: str) -> MappingEdge:
        """The contract for this declaration under the service-assigned id."""
        return MappingEdge(mapping_edge_id=mapping_edge_id, **self.fields)


def mapping_edge_from_payload(payload: Any, *, now: datetime) -> MappingEdgeDeclaration:
    """Validate a ``POST /mapping-edges`` body into edge fields + ``promote``.

    ``observability`` is required: it states *how* the subject is observed and
    there is no honest default.  ``lifecycle`` defaults to ``candidate`` (or
    ``confirmed`` when the request also promotes the version), ``declared_by``
    to ``user`` and ``valid_from`` to the injected clock.  ``mapping_edge_id`` is
    assigned by the service that allocates the append-only revision.
    """
    body = _require_object(payload)
    promote = body.pop("promote", False)
    if not isinstance(promote, bool):
        raise ValueError("promote must be a boolean")
    explicit_lifecycle = "lifecycle" in body
    body.setdefault(
        "lifecycle", PROMOTED_MAPPING_LIFECYCLE if promote else DEFAULT_MAPPING_LIFECYCLE
    )
    if "mapping_edge_id" in body:
        raise ValueError(
            "mapping_edge_id is assigned by the engine and must not be supplied"
        )
    body.setdefault("declared_by", DEFAULT_DECLARED_BY)
    body.setdefault("valid_from", now)
    evidence = body.get("evidence")
    if evidence is not None and not isinstance(evidence, Mapping):
        raise ValueError("evidence must be a JSON object")
    body["evidence"] = EdgeEvidence(**(dict(evidence) if evidence else {}))
    # The contract still requires an id, so a placeholder is used purely for
    # validation and then dropped: the allocating service supplies the real id.
    validated = MappingEdge(mapping_edge_id="pending", **body)
    if validated.valid_until is not None and validated.valid_until <= validated.valid_from:
        raise ValueError("valid_until must be strictly after valid_from")
    fields = validated.model_dump(mode="python")
    fields.pop("mapping_edge_id")
    return MappingEdgeDeclaration(
        fields=fields, promote=promote, lifecycle_explicit=explicit_lifecycle
    )


def observability_of(value: Any) -> str:
    """The plain value of an observability (already contract-validated)."""
    return str(getattr(value, "value", value))


#: Fields a mapping declaration never owns.  ``mapping_edge_id`` is allocated by
#: the append-only store and ``valid_from`` is server-assigned bookkeeping (a
#: caller that repeats a declaration gets a later clock, which must still be an
#: idempotent replay), so neither takes part in the replay comparison.
_MAPPING_BOOKKEEPING = frozenset({"mapping_edge_id", "valid_from"})


def _comparable(value: Any) -> Any:
    """A value two declarations can be compared on (enums and models flattened)."""
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    return getattr(value, "value", value)


def same_mapping_declaration(
    stored: MappingEdge, declared: MappingEdge, *, compare_lifecycle: bool = True
) -> bool:
    """Whether two mapping edges describe the same declaration (bookkeeping aside).

    Used by the declaration surface to tell an idempotent replay from a
    contradiction: the same subject, endpoint, observability, provenance,
    evidence and validity must be stated, while the store-assigned id and start
    instant are ignored.

    ``compare_lifecycle=False`` is for a body that never stated a lifecycle:
    then the lifecycle is the *server's* choice (``confirmed`` when the request
    also promotes the version, ``candidate`` otherwise), so a client repeating
    its declaration with ``promote`` added must still replay it rather than be
    refused for a field it never set.
    """
    fields = [
        name
        for name in MappingEdge.model_fields
        if name not in _MAPPING_BOOKKEEPING and not (name == "lifecycle" and not compare_lifecycle)
    ]
    return all(
        _comparable(getattr(stored, name)) == _comparable(getattr(declared, name))
        for name in fields
    )


def mapping_edge_id_for(
    subject_kind: str, subject_id: str, endpoint_id: str, *, taken: frozenset[str] | set[str]
) -> str:
    """A deterministic, append-only ``mapping_edge_id`` that collides with nothing.

    The versioning service stores an edge with ``INSERT OR REPLACE``, so reusing
    an existing id would rewrite another writer's evidence row.  The canonical
    id names the triple; when that id (or a previous, retired declaration of the
    same triple) already exists, the first free ``#n`` suffix is used instead.
    ``taken`` is the full id set of the table, which is what makes the result
    collision-free rather than merely likely.
    """
    base = f"me::{subject_kind}::{subject_id}->{endpoint_id}"
    candidate = base
    suffix = 1
    while candidate in taken:
        suffix += 1
        candidate = f"{base}#{suffix}"
    return candidate


__all__ = [
    "DEFAULT_DECLARED_BY",
    "DEFAULT_DEVICE_ORIGIN",
    "DEFAULT_ENTITY_LINK_ROLE",
    "DEFAULT_MAPPING_LIFECYCLE",
    "PROMOTED_MAPPING_LIFECYCLE",
    "MappingEdgeDeclaration",
    "device_from_payload",
    "entity_link_from_payload",
    "mapping_edge_from_payload",
    "mapping_edge_id_for",
    "observability_of",
    "same_mapping_declaration",
]

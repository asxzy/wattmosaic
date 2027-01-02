"""Shared "implausible CT" class rule (item 406, contract 3.0).

A ``light.*`` fixture is a lighting load.  When it is mapped (or placed) on a
CT row whose **declared** label names a non-lighting circuit -- the live
``refoss_sub_panel_bar_fridge_1`` row labelled ``"bar fridge 1"`` -- the
mapping is a class contradiction.  One predicate owns that judgement so the
placement planner, the runtime adoption path, the read layer and the repair
pass can never disagree.

The rule is deliberately conservative and is the same guard the placement
planner has always had:

* only the fixture's HA domain is consulted (``light.*``);
* only the reader's declared display label (with the endpoint id) is
  consulted, and it must be non-blank -- absent/blank metadata is never
  classified, so an install without declared labels keeps its old behaviour;
* a declared label containing ``light``, ``lamp`` or ``lighting``
  (case-insensitive substring on ``"<label> <reader_id>"``) is compatible.

Everything here is pure and degrades to "not classified" on missing or broken
metadata; callers never crash on a metadata read.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping

#: HA domain of a lighting fixture.
LIGHT_FIXTURE_DOMAIN = "light"

#: Case-insensitive substrings marking a declared lighting circuit.
LIGHTING_READER_MARKERS = ("light", "lamp", "lighting")

#: ``unavailable_reason`` published on a read-layer row withheld because its
#: mapping is a class contradiction (an additive value of the existing open
#: string field; no contract bump).
IMPLAUSIBLE_CT_REASON = "implausible_ct_mapping"

#: Human-readable text for the matrix cell/detail uncertainty list.
IMPLAUSIBLE_CT_UNCERTAINTY = "implausible_ct_mapping"

#: Endpoint scopes that are not load circuits and therefore cannot be the
#: subject of a "mapped to a non-lighting load circuit" contradiction (dev.72
#: item 478): a panel feed leg and a single-subject plug measure upstream /
#: one load rather than a circuit.  Only explicit values skip classification;
#: ``circuit``, ``unknown`` and absent/blank metadata classify as before.
NON_LOAD_READER_SCOPES = frozenset({"panel_feed", "single_subject"})


def reader_scope_can_classify(scope: object) -> bool:
    """True when an endpoint scope may feed the non-lighting circuit rule.

    Explicit ``panel_feed`` and ``single_subject`` scopes never classify a
    light subject; ``circuit``, ``unknown``, and absent/blank/legacy scope
    metadata keep the conservative dev.64 behaviour.
    """
    if scope is None:
        return True
    value = getattr(scope, "value", scope)
    text = str(value or "").strip().casefold()
    if not text:
        return True
    return text not in NON_LOAD_READER_SCOPES


def fixture_domain(entity_id: object) -> str:
    """The HA domain of an entity id, lower-cased (``""`` when absent)."""
    text = str(entity_id or "").strip().lower()
    if "." not in text:
        return ""
    return text.split(".", 1)[0]


def is_light_fixture(entity_id: object) -> bool:
    """True when ``entity_id`` is a ``light.*`` fixture."""
    return fixture_domain(entity_id) == LIGHT_FIXTURE_DOMAIN


def declared_reader_label(
    reader_id: object, reader_labels: Mapping[str, object] | None
) -> str:
    """The declared non-blank label for a reader, or ``""`` when absent."""
    if not reader_labels:
        return ""
    key = str(reader_id or "")
    raw = reader_labels.get(key)
    if raw is None:
        return ""
    return str(raw).strip()


def is_non_lighting_declared_label(label: object) -> bool:
    """True when a declared label is non-blank and names no lighting marker.

    The endpoint id is not available here; callers that have it (the placement
    planner and the shared contradiction predicate) test
    ``"<label> <reader_id>"`` for the markers.  A blank label is never
    classified.
    """
    text = str(label or "").strip()
    if not text:
        return False
    declared = text.casefold()
    return not any(marker in declared for marker in LIGHTING_READER_MARKERS)


def class_contradiction(
    entity_id: object,
    reader_id: object,
    reader_labels: Mapping[str, object] | None,
) -> str | None:
    """The declared label when ``entity_id`` contradicts ``reader_id``'s class.

    Returns the non-blank declared label when the fixture is a light and the
    row is declared non-lighting; ``None`` otherwise (non-light fixture,
    absent/blank label, lighting-compatible label, missing metadata).
    """
    if not is_light_fixture(entity_id):
        return None
    label = declared_reader_label(reader_id, reader_labels)
    if not label:
        return None
    declared = f"{label} {reader_id}".casefold()
    if any(marker in declared for marker in LIGHTING_READER_MARKERS):
        return None
    return label


def subject_is_light_fixture(
    subject_kind: object,
    subject_id: object,
    entities: Iterable[object] | None,
    entity_ids_for_subject: Mapping[str, Iterable[object]] | None = None,
) -> bool:
    """True when a subject has an open linked ``light.*`` HA entity.

    ``entity_ids_for_subject`` maps ``str(subject_id) -> entity ids``; when it
    is omitted, ``entities`` may be an iterable of link mappings (as returned
    by ``EntitiesRepository.links()``).  Only open links (no ``valid_until``)
    targeting the subject are considered.  Any malformed input is ignored.
    """
    subject = str(subject_id or "")
    kind = str(subject_kind or "device")
    if not subject:
        return False
    if entity_ids_for_subject is not None:
        return any(
            is_light_fixture(entity_id)
            for entity_id in (entity_ids_for_subject.get(subject, ()) or ())
        )
    for row in entities or ():
        if not isinstance(row, Mapping):
            continue
        if row.get("valid_until") is not None:
            continue
        if str(row.get("target_id") or "") != subject:
            continue
        if str(row.get("target_kind") or "device") != kind:
            continue
        role = str(row.get("role") or "unknown")
        if role not in ("load_state", "unknown"):
            continue
        if is_light_fixture(row.get("entity_id")):
            return True
    return False


def class_contradiction_for_mapping(
    *,
    subject_id: object,
    reader_id: object,
    is_light_subject: bool,
    reader_labels: Mapping[str, object] | None,
) -> str | None:
    """Contradiction check for a mapping pair given precomputed subject class."""
    if not is_light_subject:
        return None
    label = declared_reader_label(reader_id, reader_labels)
    if not label:
        return None
    declared = f"{label} {reader_id}".casefold()
    if any(marker in declared for marker in LIGHTING_READER_MARKERS):
        return None
    return label


def uncertainty_reason(label: str) -> str:
    """Matrix cell uncertainty text naming the declared non-lighting label."""
    return (
        f"mapped to declared non-lighting circuit {label!r} while the load is a "
        "light fixture — estimate withheld as implausible"
    )


def contradiction_digest(
    implausible: Mapping[tuple[str, str, str], str] | None,
) -> str:
    """Stable short digest of a contradiction map, for cache/view keys.

    Empty maps digest to ``""`` so the no-contradiction path keeps the exact
    pre-dev.63 cache behaviour.
    """
    if not implausible:
        return ""
    payload = {
        f"{kind}|{subject}|{reader}": str(label)
        for (kind, subject, reader), label in implausible.items()
    }
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def _edge_fields(edge: object) -> tuple[str, str, str, str, object]:
    """``(kind, lifecycle, subject_id, reader_id, valid_until)`` of one edge."""
    if isinstance(edge, Mapping):
        return (
            str(edge.get("subject_kind") or ""),
            str(edge.get("lifecycle") or ""),
            str(edge.get("subject_id") or ""),
            str(edge.get("endpoint_id") or ""),
            edge.get("valid_until"),
        )
    lifecycle = getattr(edge, "lifecycle", None)
    return (
        str(getattr(edge, "subject_kind", "") or ""),
        str(getattr(lifecycle, "value", lifecycle) or ""),
        str(getattr(edge, "subject_id", "") or ""),
        str(getattr(edge, "endpoint_id", "") or ""),
        getattr(edge, "valid_until", None),
    )


def light_mapped_subjects(
    entity_links: Iterable[object] | None,
) -> set[tuple[str, str]]:
    """``(target_kind, target_id)`` of subjects with an open ``light.*`` link."""
    out: set[tuple[str, str]] = set()
    for row in entity_links or ():
        if not isinstance(row, Mapping):
            continue
        if row.get("valid_until") is not None:
            continue
        if not is_light_fixture(row.get("entity_id")):
            continue
        role = str(row.get("role") or "unknown")
        if role not in ("load_state", "unknown"):
            continue
        kind = str(row.get("target_kind") or "device")
        if kind not in ("device", "component"):
            continue
        subject = str(row.get("target_id") or "")
        if subject:
            out.add((kind, subject))
    return out


def _estimate_field(estimate: object, name: str, default: object = None) -> object:
    if isinstance(estimate, Mapping):
        return estimate.get(name, default)
    return getattr(estimate, name, default)


def source_reader_contradiction_map(
    estimates: Iterable[object] | None,
    reader_labels: Mapping[str, object] | None,
    entity_links: Iterable[object] | None,
    *,
    reader_scopes: Mapping[str, object] | None = None,
) -> dict[tuple[str, str, str], str]:
    """Carried-estimate contradiction map from each row's own source readers.

    Dev.64 item 410: an estimate row persisted or carried from an earlier
    mapping version keeps citing the reader it was computed from
    (``source_reader_ids``).  When that subject has an open linked ``light.*``
    HA entity and a cited reader is declared non-lighting (non-blank label
    naming no lighting marker), the row is the same class contradiction even
    when its in-force mapping edge has been retired.  Returns
    ``{(subject_kind, subject_id, reader_id): declared_label}``; estimates may
    be contract models or plain mappings, and malformed input is ignored.

    Dev.72 item 478: ``reader_scopes`` maps reader id to its endpoint scope.
    A cited reader declared ``panel_feed`` or ``single_subject`` is not a load
    circuit and never classifies a light subject (e.g. a multi-light scene
    step citing a main-panel feed leg).  ``circuit``, ``unknown`` and absent
    scope metadata keep the dev.64 behaviour conservatively.
    """
    light_subjects = light_mapped_subjects(entity_links)
    if not light_subjects:
        return {}
    out: dict[tuple[str, str, str], str] = {}
    for estimate in estimates or ():
        kind = str(_estimate_field(estimate, "subject_kind", "device") or "device")
        subject = str(_estimate_field(estimate, "subject_id", "") or "")
        if kind not in ("device", "component") or not subject:
            continue
        if (kind, subject) not in light_subjects:
            continue
        readers = _estimate_field(estimate, "source_reader_ids", ()) or ()
        if isinstance(readers, (str, bytes)):
            readers = (readers,)
        for reader in readers:
            reader_id = str(reader or "")
            if not reader_id:
                continue
            if reader_scopes is not None and not reader_scope_can_classify(
                reader_scopes.get(reader_id)
            ):
                continue
            label = class_contradiction_for_mapping(
                subject_id=subject,
                reader_id=reader_id,
                is_light_subject=True,
                reader_labels=reader_labels,
            )
            if label is not None:
                out[(kind, subject, reader_id)] = label
    return out


def contradiction_map(
    edges: Iterable[object] | None,
    reader_labels: Mapping[str, object] | None,
    entity_links: Iterable[object] | None,
) -> dict[tuple[str, str, str], str]:
    """Build the read-layer contradiction map from raw storage rows.

    Edge rows may be mapping repository dicts or ``MappingEdge`` contracts.
    Only in-force device/component edges for a light-linked subject whose
    reader has a declared non-blank non-lighting label are included.
    """
    light_subjects = light_mapped_subjects(entity_links)
    if not light_subjects:
        return {}
    out: dict[tuple[str, str, str], str] = {}
    hidden = ("rejected", "retired")
    for edge in edges or ():
        kind, lifecycle, subject, reader, valid_until = _edge_fields(edge)
        if kind not in ("device", "component") or lifecycle in hidden or valid_until:
            continue
        if not subject or not reader or (kind, subject) not in light_subjects:
            continue
        label = class_contradiction_for_mapping(
            subject_id=subject,
            reader_id=reader,
            is_light_subject=True,
            reader_labels=reader_labels,
        )
        if label is not None:
            out[(kind, subject, reader)] = label
    return out


__all__ = [
    "IMPLAUSIBLE_CT_REASON",
    "IMPLAUSIBLE_CT_UNCERTAINTY",
    "LIGHTING_READER_MARKERS",
    "LIGHT_FIXTURE_DOMAIN",
    "NON_LOAD_READER_SCOPES",
    "class_contradiction",
    "class_contradiction_for_mapping",
    "contradiction_digest",
    "contradiction_map",
    "declared_reader_label",
    "fixture_domain",
    "is_light_fixture",
    "is_non_lighting_declared_label",
    "light_mapped_subjects",
    "reader_scope_can_classify",
    "source_reader_contradiction_map",
    "subject_is_light_fixture",
    "uncertainty_reason",
]

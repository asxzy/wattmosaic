"""Storage-backed helper for the dev.63 implausible CT contradiction map.

The classification itself is pure and lives in
:mod:`wattmosaic_engine.electrical.ct_class`.  This module is the one place
that reads the three inputs it needs (active mapping edges, endpoint labels and
open HA entity links) from storage.  Every read degrades to an empty map -- the
old behaviour -- so a missing table, broken row or absent metadata never
classifies a mapping and never fails a read or startup.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ..electrical.ct_class import contradiction_map


def implausible_ct_map(
    db: Any, mapping_version_id: str | None
) -> dict[tuple[str, str, str], str]:
    """Return ``{(row_kind, subject_id, reader_id): declared_label}``.

    Only in-force mapping edges (not retired/rejected, no ``valid_until``) for
    a subject with an open linked ``light.*`` HA entity, mapped to a reader
    whose declared non-blank label names no lighting marker.
    """
    repos = getattr(db, "repos", None)
    if repos is None:
        return {}
    mapping_repo = getattr(repos, "mapping", None)
    entities = getattr(repos, "entities", None)
    if mapping_repo is None or entities is None:
        return {}
    version = str(mapping_version_id or "")
    if not version:
        return {}
    try:
        rows = list(mapping_repo.mapping_edges(version))
    except Exception:  # noqa: BLE001 - no mapping source: nothing classified
        return {}
    if not rows:
        return {}
    try:
        endpoints = list(entities.endpoints())
    except Exception:  # noqa: BLE001 - no endpoint metadata: never classified
        return {}
    labels: dict[str, object] = {}
    for row in endpoints or ():
        if isinstance(row, Mapping):
            endpoint_id = str(row.get("endpoint_id") or "")
            if endpoint_id:
                labels[endpoint_id] = row.get("display_name")
    try:
        links = list(entities.links())
    except Exception:  # noqa: BLE001 - no link metadata: never classified
        return {}
    return contradiction_map(rows, labels, links)

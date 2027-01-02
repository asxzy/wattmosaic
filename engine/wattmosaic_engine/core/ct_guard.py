"""Storage-backed helper for the dev.63/dev.64 implausible CT contradiction map.

The classification itself is pure and lives in
:mod:`wattmosaic_engine.electrical.ct_class`.  This module is the one place
that reads the inputs it needs (active mapping edges, endpoint labels, open HA
entity links and -- dev.64 -- the estimate rows' own ``source_reader_ids``)
from storage.  Every read degrades to an empty map -- the old behaviour -- so a
missing table, broken row or absent metadata never classifies a mapping and
never fails a read or startup.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from ..electrical.ct_class import contradiction_map, source_reader_contradiction_map


def implausible_ct_map(
    db: Any,
    mapping_version_id: str | None,
    *,
    estimates: Iterable[object] | None = None,
) -> dict[tuple[str, str, str], str]:
    """Return ``{(row_kind, subject_id, reader_id): declared_label}``.

    Two sources are merged:

    * in-force mapping edges (not retired/rejected, no ``valid_until``) for a
      subject with an open linked ``light.*`` HA entity, mapped to a reader
      whose declared non-blank label names no lighting marker (dev.63);
    * each supplied estimate row's own ``source_reader_ids`` (dev.64 item 410):
      a carried/persisted row still citing a declared non-lighting reader for a
      light-linked subject stays classified even after its mapping edge was
      retired by the startup repair.
    """
    repos = getattr(db, "repos", None)
    if repos is None:
        return {}
    mapping_repo = getattr(repos, "mapping", None)
    entities = getattr(repos, "entities", None)
    if entities is None:
        return {}
    rows: list[object] = []
    version = str(mapping_version_id or "")
    if version and mapping_repo is not None:
        try:
            rows = list(mapping_repo.mapping_edges(version))
        except Exception:  # noqa: BLE001 - no mapping source: nothing classified
            rows = []
    estimate_list = list(estimates or ())
    if not rows and not estimate_list:
        return {}
    try:
        endpoints = list(entities.endpoints())
    except Exception:  # noqa: BLE001 - no endpoint metadata: never classified
        return {}
    labels: dict[str, object] = {}
    scopes: dict[str, object] = {}
    for row in endpoints or ():
        if isinstance(row, Mapping):
            endpoint_id = str(row.get("endpoint_id") or "")
            if endpoint_id:
                labels[endpoint_id] = row.get("display_name")
                scopes[endpoint_id] = row.get("scope")
    try:
        links = list(entities.links())
    except Exception:  # noqa: BLE001 - no link metadata: never classified
        return {}
    out = contradiction_map(rows, labels, links) if rows else {}
    if estimate_list:
        carried = source_reader_contradiction_map(
            estimate_list, labels, links, reader_scopes=scopes
        )
        for key, label in carried.items():
            out.setdefault(key, label)
    return out

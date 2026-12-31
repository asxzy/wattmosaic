"""Repository for the canonical entity tables created by migration 13.

Reached as ``db.repos.entities`` (the lazy gateway in
:mod:`storage.repositories` resolves a module's single ``Repository`` subclass).
All methods return plain dicts keyed by column name: callers instantiate the
:mod:`wattmosaic_engine.contracts` models themselves, which keeps this module
free of validation of legacy data (``extra="forbid"`` is a contract concern, not
a storage one).

Bulk reads use ``_reader()`` -- the short-lived, ``query_only`` connection -- so
a large entity scan never blocks ``/health``.  Writes take ``self._lock`` and
run in ``BEGIN IMMEDIATE``, matching the other repositories.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

from ..repositories import Repository, as_utc, iso

# Columns returned by each table's read methods.  Spelt out rather than
# ``SELECT *`` so the dict shape is stable if the migration adds a column later.
_ENDPOINT_COLUMNS = (
    "endpoint_id", "kind", "entity_id", "energy_entity_id", "display_name",
    "scope", "scope_status", "scope_subject_id", "panel_id", "enabled",
    "created_at", "metadata_json",
)
_REVISION_COLUMNS = (
    "endpoint_id", "revision", "valid_from", "valid_until", "phase", "leg",
    "voltage_reference_v", "polarity", "multiplier", "calibration_version",
    "measurement_type", "measurement_window_ms", "expected_interval_s",
    "resolution_w", "voltage_entity_id", "current_entity_id",
    "power_factor_entity_id", "declared_by",
)
_DEVICE_COLUMNS = (
    "device_id", "name", "device_type", "load_shape", "sign_class",
    "ha_device_id", "area_id", "origin", "created_at", "retired_at", "metadata_json",
)
_COMPONENT_COLUMNS = (
    "component_id", "device_id", "name", "load_shape", "sign_class",
)
_ENTITY_COLUMNS = (
    "entity_id", "domain", "ha_device_id", "first_seen", "last_seen",
)
_LINK_COLUMNS = (
    "entity_id", "target_kind", "target_id", "role", "valid_from", "valid_until",
    "declared_by",
)


def _row(row: Any) -> dict[str, Any]:
    return dict(row) if row is not None else {}


#: A closed link must end strictly after it starts.  A declaration that lands on
#: the very instant an older link began still supersedes it, so the old row is
#: closed one microsecond later rather than left open or dropped.
_MIN_LINK_INTERVAL = timedelta(microseconds=1)


class EntitiesRepository(Repository):
    """CRUD over the migration-13 entity tables.

    Two read paths are hot enough to memoise, and both are *append-only*:

    * :meth:`links_for_entity` is called once per HA sub-event while a group's
      input bundle is built, which on a dense group is thousands of identical
      ``(entity_id, instant)`` lookups;
    * :meth:`endpoint_revision_at` is called once per P1 reading (every sample
      of every reader).

    Both are plain reads of rows nothing rewrites: a link or a revision is
    inserted, never updated (``delete_entity_link`` is the one exception), and
    the processing instant only moves forward, so the answer for a
    ``(entity, instant)`` pair is stable.  The caches are keyed on the row data
    they were built from, never on a clock, and they are dropped by every write
    that can invalidate them plus by :meth:`Database.reset` (via
    ``Database._reset_generation``): this repository object lives in
    ``Repositories._cache`` and survives a reset.
    """

    #: Bound on the link/revision memos.  A reference install has a few hundred
    #: linked entities; the cap only matters for an adversarial stream of
    #: distinct entity ids, and crossing it clears rather than grows.
    _CACHE_MAX = 4096

    def _reset_generation(self) -> int:
        return int(getattr(self.db, "_reset_generation", 0))

    def _cache_state(self) -> dict[str, Any]:
        """The per-instance memo dict, recreated after a reset."""
        generation = self._reset_generation()
        state = getattr(self, "_memo", None)
        if state is None or state["generation"] != generation:
            state = {
                "generation": generation,
                "links_raw": {},
                "revisions": {},
            }
            self._memo = state
        return state

    def _invalidate_caches(self, *, links: bool = True, revisions: bool = True) -> None:
        state = getattr(self, "_memo", None)
        if state is None:
            return
        if links:
            state["links_raw"].clear()
        if revisions:
            state["revisions"].clear()

    # -- measurement endpoints -------------------------------------------- #

    def get_endpoint(self, endpoint_id: str) -> dict[str, Any] | None:
        with self._reader() as conn:
            row = conn.execute(
                f"SELECT {', '.join(_ENDPOINT_COLUMNS)} FROM measurement_endpoints "
                "WHERE endpoint_id = ?",
                (endpoint_id,),
            ).fetchone()
        return _row(row) if row is not None else None

    def endpoints(self, *, enabled_only: bool = False) -> list[dict[str, Any]]:
        query = f"SELECT {', '.join(_ENDPOINT_COLUMNS)} FROM measurement_endpoints"
        if enabled_only:
            query += " WHERE enabled = 1"
        query += " ORDER BY endpoint_id"
        with self._reader() as conn:
            return [_row(row) for row in conn.execute(query).fetchall()]

    def upsert_endpoint(self, endpoint: Any) -> None:
        """Insert or update one endpoint from a contract model or a plain dict.

        The full row is replaced (``INSERT OR REPLACE``) on an explicit write;
        append-only revisions are handled separately by
        :meth:`append_endpoint_revision` so a config edit never loses history.
        """
        data = _model_dict(endpoint)
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                self._conn.execute(
                    """INSERT OR REPLACE INTO measurement_endpoints(
                        endpoint_id, kind, entity_id, energy_entity_id, display_name, scope,
                        scope_status, scope_subject_id, panel_id, enabled, created_at, metadata_json)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        data["endpoint_id"], _enum(data.get("kind"), "ct"),
                        data.get("entity_id"), data.get("energy_entity_id"),
                        data.get("display_name"), _enum(data.get("scope"), "unknown"),
                        _enum(data.get("scope_status"), "candidate"),
                        data.get("scope_subject_id"), data.get("panel_id"),
                        int(bool(data.get("enabled", True))), iso(_coerce_time(data.get("created_at"))),
                        _json(data.get("metadata", data.get("metadata_json", {}))),
                    ),
                )
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    def delete_endpoint(self, endpoint_id: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM measurement_endpoints WHERE endpoint_id = ?", (endpoint_id,))

    def update_endpoint_entity_id(self, endpoint_id: str, entity_id: str | None) -> bool:
        """Change only ``measurement_endpoints.entity_id`` for one endpoint.

        Used by dev.50's post-rename reconciliation: Home Assistant renamed the
        power entity, so the stored row kept a stale id and no live reading
        resolved to it.  A rename does not change scope, panel, enabled state,
        metadata or config revisions; only the entity reference is rewritten.
        Returns ``True`` when a row changed (an unknown endpoint or an
        unchanged id is a no-op).
        """
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                cursor = self._conn.execute(
                    "UPDATE measurement_endpoints SET entity_id = ? "
                    "WHERE endpoint_id = ? AND COALESCE(entity_id, '') <> COALESCE(?, '')",
                    (entity_id, str(endpoint_id), entity_id),
                )
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise
            return cursor.rowcount > 0

    def repoint_discovery_power_links(self, old_entity_id: str, new_entity_id: str) -> int:
        """Move discovery ``power_measurement`` links from an old entity to a new one.

        When a panel renames its power entities, the discovery-declared
        ``power_measurement`` link still names the old entity id.  Moving it to
        the new entity keeps the candidate endpoint's link valid without
        touching user/HA links, other roles, target, validity or ``declared_by``.
        The old entity may not yet exist in ``ha_entities`` (an old name never
        observed by this process), so the new row is inserted first.  Returns
        the number of link rows moved; a missing old row is a no-op.
        """
        old = str(old_entity_id)
        new = str(new_entity_id)
        if not old or not new or old == new:
            return 0
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                rows = self._conn.execute(
                    f"SELECT {', '.join(_LINK_COLUMNS)} FROM ha_entity_links "
                    "WHERE entity_id = ? AND role = 'power_measurement' "
                    "AND declared_by = 'discovery'",
                    (old,),
                ).fetchall()
                moved = 0
                for row in rows:
                    current = dict(row)
                    self._conn.execute(
                        """INSERT OR IGNORE INTO ha_entities(
                            entity_id, domain, ha_device_id, first_seen, last_seen)
                        VALUES(?,?,?,?,?)""",
                        (
                            new,
                            new.split(".", 1)[0],
                            None,
                            current["valid_from"],
                            current["valid_from"],
                        ),
                    )
                    self._conn.execute(
                        """INSERT OR IGNORE INTO ha_entity_links(
                            entity_id, target_kind, target_id, role, valid_from, valid_until, declared_by)
                        VALUES(?,?,?,?,?,?,?)""",
                        (
                            new,
                            current["target_kind"],
                            current["target_id"],
                            current["role"],
                            current["valid_from"],
                            current["valid_until"],
                            current["declared_by"],
                        ),
                    )
                    deleted = self._conn.execute(
                        """DELETE FROM ha_entity_links
                        WHERE entity_id = ? AND target_kind = ? AND target_id = ?
                        AND role = ? AND valid_from = ? AND declared_by = 'discovery'""",
                        (
                            old,
                            current["target_kind"],
                            current["target_id"],
                            current["role"],
                            current["valid_from"],
                        ),
                    )
                    moved += max(0, deleted.rowcount)
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise
        if moved:
            self._invalidate_caches(links=True, revisions=False)
        return moved

    # -- endpoint configuration revisions (append-only) ------------------- #

    def revisions(self, endpoint_id: str) -> list[dict[str, Any]]:
        with self._reader() as conn:
            rows = conn.execute(
                f"SELECT {', '.join(_REVISION_COLUMNS)} FROM endpoint_config_revisions "
                "WHERE endpoint_id = ? ORDER BY revision",
                (endpoint_id,),
            ).fetchall()
        return [_row(row) for row in rows]

    def append_endpoint_revision(self, revision: Any) -> None:
        """Append one immutable revision; refuse a duplicate ``(id, revision)``."""
        data = _model_dict(revision)
        valid_from = iso(_coerce_time(data["valid_from"]))
        valid_until = data.get("valid_until")
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                self._conn.execute(
                    """INSERT INTO endpoint_config_revisions(
                        endpoint_id, revision, valid_from, valid_until, phase, leg,
                        voltage_reference_v, polarity, multiplier, calibration_version,
                        measurement_type, measurement_window_ms, expected_interval_s,
                        resolution_w, voltage_entity_id, current_entity_id,
                        power_factor_entity_id, declared_by)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        data["endpoint_id"], int(data["revision"]), valid_from,
                        iso(_coerce_time(valid_until)) if valid_until is not None else None,
                        _enum(data.get("phase"), "unknown"), data.get("leg"),
                        data.get("voltage_reference_v"),
                        _enum(data.get("polarity"), "normal"),
                        float(data["multiplier"]), data["calibration_version"],
                        _enum(data.get("measurement_type"), "instantaneous"),
                        data.get("measurement_window_ms"), data.get("expected_interval_s"),
                        data.get("resolution_w"), data.get("voltage_entity_id"),
                        data.get("current_entity_id"), data.get("power_factor_entity_id"),
                        _enum(data.get("declared_by"), "migration"),
                    ),
                )
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise
        self._invalidate_caches(links=False)

    def endpoint_revision_at(self, endpoint_id: str, at: datetime | str) -> dict[str, Any] | None:
        """The revision in force at instant ``at`` (the one with the greatest
        ``valid_from`` not after ``at`` that has not yet ended), or ``None`` when
        no revision covers that instant.

        The time-scoped multiplier history is why an old sample must not be
        re-normalised with today's calibration (DEF-06): callers pass the
        sample's ``observed_at`` and get the factor that was true then.

        Called once per P1 reading (every sample, every reader), so the
        endpoint's revision history is memoised and the "in force" interval is
        resolved in Python with the same ordering the query used
        (``valid_from DESC, revision DESC``).  Revisions are append-only, so a
        cached history only becomes stale when a new one is appended, and
        :meth:`append_endpoint_revision` drops it.
        """
        stamp = iso(_coerce_time(at))
        rows = self._revision_rows(endpoint_id)
        for row in rows:
            if str(row["valid_from"]) > stamp:
                continue
            until = row.get("valid_until")
            if until is not None and str(until) <= stamp:
                continue
            return dict(row)
        return None

    def _revision_rows(self, endpoint_id: str) -> list[dict[str, Any]]:
        """One endpoint's revisions, newest selection first (memoised).

        Ordered exactly as :meth:`endpoint_revision_at` needs to pick the
        winner, so resolving an instant is a scan of a handful of rows in memory
        instead of a query per sample.  The list is read-only to callers.
        """
        state = self._cache_state()
        cached = state["revisions"].get(endpoint_id)
        if cached is not None:
            return cached
        with self._reader() as conn:
            rows = conn.execute(
                f"SELECT {', '.join(_REVISION_COLUMNS)} FROM endpoint_config_revisions "
                "WHERE endpoint_id = ? "
                "ORDER BY valid_from DESC, revision DESC",
                (endpoint_id,),
            ).fetchall()
        history = [_row(row) for row in rows]
        if len(state["revisions"]) >= self._CACHE_MAX:
            state["revisions"].clear()
        state["revisions"][endpoint_id] = history
        return history

    # -- physical devices -------------------------------------------------- #

    def get_device(self, device_id: str) -> dict[str, Any] | None:
        with self._reader() as conn:
            row = conn.execute(
                f"SELECT {', '.join(_DEVICE_COLUMNS)} FROM physical_devices WHERE device_id = ?",
                (device_id,),
            ).fetchone()
        return _row(row) if row is not None else None

    def devices(self, *, origin: str | None = None) -> list[dict[str, Any]]:
        query = f"SELECT {', '.join(_DEVICE_COLUMNS)} FROM physical_devices"
        params: tuple[Any, ...] = ()
        if origin is not None:
            query += " WHERE origin = ?"
            params = (origin,)
        query += " ORDER BY device_id"
        with self._reader() as conn:
            return [_row(row) for row in conn.execute(query, params).fetchall()]

    def upsert_device(self, device: Any) -> None:
        data = _model_dict(device)
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                self._conn.execute(
                    """INSERT OR REPLACE INTO physical_devices(
                        device_id, name, device_type, load_shape, sign_class, ha_device_id,
                        area_id, origin, created_at, retired_at, metadata_json)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        data["device_id"], data["name"], data.get("device_type"),
                        _enum_or_none(data.get("load_shape")),
                        _enum(data.get("sign_class"), "consumer"),
                        data.get("ha_device_id"), data.get("area_id"),
                        _enum(data.get("origin"), "migration"),
                        iso(_coerce_time(data["created_at"])),
                        iso(_coerce_time(data.get("retired_at"))) if data.get("retired_at") else None,
                        _json(data.get("metadata", data.get("metadata_json", {}))),
                    ),
                )
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    def insert_device(self, device: Any) -> bool:
        """Insert one device without ever replacing an existing row.

        ``upsert_device`` is ``INSERT OR REPLACE``: right for a migration or a
        discovery refresh that owns the row, wrong for a *declaration*, where a
        second writer must not silently overwrite another's fields (or its
        ``metadata_json``).  This inserts only when the id is new and returns
        whether a row was written, so a caller can report an idempotent replay.
        """
        data = _model_dict(device)
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                cursor = self._conn.execute(
                    """INSERT OR IGNORE INTO physical_devices(
                        device_id, name, device_type, load_shape, sign_class, ha_device_id,
                        area_id, origin, created_at, retired_at, metadata_json)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        data["device_id"], data["name"], data.get("device_type"),
                        _enum_or_none(data.get("load_shape")),
                        _enum(data.get("sign_class"), "consumer"),
                        data.get("ha_device_id"), data.get("area_id"),
                        _enum(data.get("origin"), "user"),
                        iso(_coerce_time(data["created_at"])),
                        iso(_coerce_time(data.get("retired_at"))) if data.get("retired_at") else None,
                        _json(data.get("metadata", data.get("metadata_json", {}))),
                    ),
                )
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise
            return cursor.rowcount > 0

    def delete_device(self, device_id: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM physical_devices WHERE device_id = ?", (device_id,))

    def retire_device(self, device_id: str, at: datetime | str) -> None:
        """Mark a device retired without deleting it (D2's retirement workflow)."""
        with self._lock:
            self._conn.execute(
                "UPDATE physical_devices SET retired_at = ? WHERE device_id = ?",
                (iso(_coerce_time(at)), device_id),
            )

    # -- load components --------------------------------------------------- #

    def components(self, device_id: str | None = None) -> list[dict[str, Any]]:
        query = f"SELECT {', '.join(_COMPONENT_COLUMNS)} FROM load_components"
        params: tuple[Any, ...] = ()
        if device_id is not None:
            query += " WHERE device_id = ?"
            params = (device_id,)
        query += " ORDER BY component_id"
        with self._reader() as conn:
            return [_row(row) for row in conn.execute(query, params).fetchall()]

    def upsert_component(self, component: Any) -> None:
        data = _model_dict(component)
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                self._conn.execute(
                    """INSERT OR REPLACE INTO load_components(
                        component_id, device_id, name, load_shape, sign_class)
                    VALUES(?,?,?,?,?)""",
                    (
                        data["component_id"], data["device_id"], data["name"],
                        _enum_or_none(data.get("load_shape")),
                        _enum(data.get("sign_class"), "consumer"),
                    ),
                )
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    # -- HA entities and their links -------------------------------------- #

    def get_ha_entity(self, entity_id: str) -> dict[str, Any] | None:
        with self._reader() as conn:
            row = conn.execute(
                f"SELECT {', '.join(_ENTITY_COLUMNS)} FROM ha_entities WHERE entity_id = ?",
                (entity_id,),
            ).fetchone()
        return _row(row) if row is not None else None

    def ha_entities(self) -> list[dict[str, Any]]:
        with self._reader() as conn:
            rows = conn.execute(
                f"SELECT {', '.join(_ENTITY_COLUMNS)} FROM ha_entities ORDER BY entity_id"
            ).fetchall()
        return [_row(row) for row in rows]

    def upsert_ha_entity(self, entity: Any) -> None:
        data = _model_dict(entity)
        first = iso(_coerce_time(data["first_seen"]))
        last = iso(_coerce_time(data["last_seen"]))
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                self._conn.execute(
                    """INSERT OR REPLACE INTO ha_entities(
                        entity_id, domain, ha_device_id, first_seen, last_seen)
                    VALUES(?,?,?,?,?)""",
                    (data["entity_id"], data["domain"], data.get("ha_device_id"), first, last),
                )
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    def links_for_entity(
        self, entity_id: str, at: datetime | str | None = None
    ) -> list[dict[str, Any]]:
        """Every subject this HA entity is linked to, optionally as of ``at``.

        A many-to-many entity may link to several devices/components (DEC-08);
        the result is ordered by target so a caller can use it directly.  When
        ``at`` is given, links outside their validity interval are excluded.

        P6 calls this once per HA sub-event of a group (thousands of times for a
        dense group) and the HA source once per state change, so the entity's
        whole link set is memoised and each instant is filtered in memory.  The
        memo is dropped by :meth:`add_entity_link`/:meth:`delete_entity_link`
        and by a database reset.
        """
        stamp = None if at is None else iso(_coerce_time(at))
        rows = self._link_rows(entity_id)
        if stamp is None:
            matched = rows
        else:
            matched = [
                row
                for row in rows
                if str(row["valid_from"]) <= stamp
                and (row.get("valid_until") is None or str(row["valid_until"]) > stamp)
            ]
        # Ordered by target, then validity, exactly as the original query did.
        matched = sorted(
            matched,
            key=lambda row: (
                str(row["target_kind"]),
                str(row["target_id"]),
                str(row["valid_from"]),
            ),
        )
        return [dict(row) for row in matched]

    def _link_rows(self, entity_id: str) -> list[dict[str, Any]]:
        """One entity's links, every validity interval (memoised, read-only)."""
        state = self._cache_state()
        cached = state["links_raw"].get(entity_id)
        if cached is not None:
            return cached
        with self._reader() as conn:
            rows = conn.execute(
                f"SELECT {', '.join(_LINK_COLUMNS)} FROM ha_entity_links WHERE entity_id = ?",
                (entity_id,),
            ).fetchall()
        raw = [_row(row) for row in rows]
        if len(state["links_raw"]) >= self._CACHE_MAX:
            state["links_raw"].clear()
        state["links_raw"][entity_id] = raw
        return raw

    def links(self) -> list[dict[str, Any]]:
        """Every stored HA entity link, ordered by entity then target."""
        query = (
            f"SELECT {', '.join(_LINK_COLUMNS)} FROM ha_entity_links "
            "ORDER BY entity_id, target_kind, target_id, valid_from"
        )
        with self._reader() as conn:
            return [_row(row) for row in conn.execute(query).fetchall()]

    def subjects_for_ha_device(self, ha_device_id: str) -> list[dict[str, Any]]:
        """All ``(entity, target_kind, target_id, role)`` links whose HA entity
        belongs to a given Home Assistant device id.

        Used by device-link discovery to expand an HA device into the load
        subjects its entities describe, without consulting HA at query time.
        """
        query = (
            f"SELECT {', '.join(_LINK_COLUMNS)} "
            "FROM ha_entity_links AS l JOIN ha_entities AS e USING (entity_id) "
            "WHERE e.ha_device_id = ? "
            "ORDER BY l.entity_id, l.target_kind, l.target_id, l.valid_from"
        )
        with self._reader() as conn:
            return [_row(row) for row in conn.execute(query, (ha_device_id,)).fetchall()]

    def add_entity_link(self, link: Any) -> bool:
        """Add one HA entity link (idempotent by its primary key).

        The linked :class:`HaEntity` row is created first when it is not known
        yet (``ha_entity_links.entity_id`` references ``ha_entities``), seen at
        the link's ``valid_from``; an existing entity row is left unchanged.
        Returns ``True`` when a link row was written and ``False`` when the same
        declaration was already stored (a replay is a true no-op).
        """
        data = _model_dict(link)
        entity_id = str(data["entity_id"])
        seen = iso(_coerce_time(data["valid_from"]))
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                self._conn.execute(
                    """INSERT OR IGNORE INTO ha_entities(
                        entity_id, domain, ha_device_id, first_seen, last_seen)
                    VALUES(?,?,?,?,?)""",
                    (entity_id, entity_id.split(".", 1)[0], None, seen, seen),
                )
                cursor = self._conn.execute(
                    """INSERT OR IGNORE INTO ha_entity_links(
                        entity_id, target_kind, target_id, role, valid_from, valid_until, declared_by)
                    VALUES(?,?,?,?,?,?,?)""",
                    (
                        data["entity_id"], _enum(data.get("target_kind"), "device"),
                        data["target_id"], _enum(data.get("role"), "unknown"),
                        iso(_coerce_time(data["valid_from"])),
                        iso(_coerce_time(data["valid_until"])) if data.get("valid_until") else None,
                        _enum(data.get("declared_by"), "migration"),
                    ),
                )
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise
            inserted = cursor.rowcount > 0
        self._invalidate_caches(revisions=False)
        return inserted

    def close_entity_links(
        self,
        entity_id: str,
        *,
        target_kind: str,
        target_id: str,
        keep_role: str,
        at: datetime | str,
    ) -> list[dict[str, Any]]:
        """Close still-valid links a new declaration supersedes (append-only).

        A user declaration replaces the *meaning* of an entity, never its
        history: an open link to the same subject whose role differs (including
        the legacy ``unknown`` role) is closed with ``valid_until`` instead of
        being deleted or overwritten.  Returns the rows that were closed, so a
        caller can report exactly what the declaration superseded.

        The interval is half-open (``valid_from <= t < valid_until``), so a row
        starting exactly at ``at`` would be invisible if it were closed at
        ``at``; the new declaration therefore wins and the old row is closed at
        the *later* of the two instants.
        """
        instant = _coerce_time(at)
        closed: list[dict[str, Any]] = []
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                rows = self._conn.execute(
                    f"SELECT {', '.join(_LINK_COLUMNS)} FROM ha_entity_links "
                    "WHERE entity_id = ? AND target_kind = ? AND target_id = ? "
                    "AND valid_until IS NULL",
                    (str(entity_id), str(target_kind), str(target_id)),
                ).fetchall()
                for row in rows:
                    current = dict(row)
                    if str(current["role"]) == str(keep_role):
                        continue
                    # ``valid_until`` must stay strictly after ``valid_from``;
                    # a link that began at the same instant is closed one
                    # microsecond later so the new declaration still wins.
                    start = _coerce_time(current["valid_from"])
                    stamp = iso(max(instant, start + _MIN_LINK_INTERVAL))
                    self._conn.execute(
                        "UPDATE ha_entity_links SET valid_until = ? "
                        "WHERE entity_id = ? AND target_kind = ? AND target_id = ? "
                        "AND valid_from = ?",
                        (stamp, str(entity_id), str(target_kind), str(target_id),
                         current["valid_from"]),
                    )
                    current["valid_until"] = stamp
                    closed.append(current)
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise
        if closed:
            self._invalidate_caches(revisions=False)
        return closed

    def close_discovery_load_state_links(
        self,
        entity_id: str,
        *,
        at: datetime | str,
        keep_target_id: str | None = None,
        keep_valid_from: datetime | str | None = None,
    ) -> list[dict[str, Any]]:
        """Close open discovery ``load_state`` links for one entity (append-only).

        Discovery re-derives a fixture's ``load_state`` link on every apply run.
        A matching open discovery link is reused; every other open discovery
        ``load_state`` link for the entity -- a stale target, or an older
        duplicate -- is closed with a clamped ``valid_until`` rather than
        deleted.  Non-discovery (user/HA) links and discovery
        ``power_measurement`` links are never touched.  When closing a duplicate
        of the kept link the older row ends at the kept row's ``valid_from`` so
        the intervals stay disjoint; a stale target ends at ``at``.  Returns the
        rows that were closed.
        """
        instant = _coerce_time(at)
        keep_start = iso(_coerce_time(keep_valid_from)) if keep_valid_from is not None else None
        closed: list[dict[str, Any]] = []
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                rows = self._conn.execute(
                    f"SELECT {', '.join(_LINK_COLUMNS)} FROM ha_entity_links "
                    "WHERE entity_id = ? AND target_kind = 'device' "
                    "AND role = 'load_state' AND declared_by = 'discovery' "
                    "AND valid_until IS NULL ORDER BY valid_from",
                    (str(entity_id),),
                ).fetchall()
                for row in rows:
                    current = dict(row)
                    if (
                        keep_target_id is not None
                        and str(current["target_id"]) == str(keep_target_id)
                        and (keep_start is None or str(current["valid_from"]) == keep_start)
                    ):
                        continue
                    start = _coerce_time(current["valid_from"])
                    reference = instant
                    if (
                        keep_target_id is not None
                        and str(current["target_id"]) == str(keep_target_id)
                        and keep_start is not None
                    ):
                        reference = _coerce_time(keep_start)
                    stamp = iso(max(reference, start + _MIN_LINK_INTERVAL))
                    self._conn.execute(
                        "UPDATE ha_entity_links SET valid_until = ? "
                        "WHERE entity_id = ? AND target_kind = ? AND target_id = ? "
                        "AND valid_from = ?",
                        (
                            stamp,
                            str(entity_id),
                            str(current["target_kind"]),
                            str(current["target_id"]),
                            current["valid_from"],
                        ),
                    )
                    current["valid_until"] = stamp
                    closed.append(current)
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise
        if closed:
            self._invalidate_caches(revisions=False)
        return closed

    def repoint_open_entity_link(
        self,
        old_entity_id: str,
        new_entity_id: str,
        *,
        target_kind: str,
        target_id: str,
        role: str,
        declared_by: str,
        at: datetime | str,
        ha_device_id: str | None = None,
    ) -> bool:
        """Move one open link to a renamed entity id (append-only, dev.56).

        The old row is closed at ``max(at, valid_from + 1us)`` so the half-open
        interval stays non-empty; a fresh row for ``new_entity_id`` with the
        same target, role and ``declared_by`` is appended.  The new
        ``ha_entities`` row is inserted when absent and preserves an existing
        row.  Returns ``True`` when the new link was written and ``False`` when
        it already existed (an idempotent replay).
        """
        instant = _coerce_time(at)
        old = str(old_entity_id)
        new = str(new_entity_id)
        inserted = False
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                rows = self._conn.execute(
                    f"SELECT {', '.join(_LINK_COLUMNS)} FROM ha_entity_links "
                    "WHERE entity_id = ? AND target_kind = ? AND target_id = ? "
                    "AND role = ? AND valid_until IS NULL",
                    (old, str(target_kind), str(target_id), str(role)),
                ).fetchall()
                for row in rows:
                    start = _coerce_time(row["valid_from"])
                    stamp = iso(max(instant, start + _MIN_LINK_INTERVAL))
                    self._conn.execute(
                        "UPDATE ha_entity_links SET valid_until = ? "
                        "WHERE entity_id = ? AND target_kind = ? AND target_id = ? "
                        "AND role = ? AND valid_from = ?",
                        (
                            stamp,
                            old,
                            str(target_kind),
                            str(target_id),
                            str(role),
                            row["valid_from"],
                        ),
                    )
                start_new = iso(instant)
                self._conn.execute(
                    """INSERT OR IGNORE INTO ha_entities(
                        entity_id, domain, ha_device_id, first_seen, last_seen)
                    VALUES(?,?,?,?,?)""",
                    (
                        new,
                        new.split(".", 1)[0],
                        ha_device_id,
                        start_new,
                        start_new,
                    ),
                )
                if ha_device_id:
                    self._conn.execute(
                        "UPDATE ha_entities SET ha_device_id = ? "
                        "WHERE entity_id = ? AND ha_device_id IS NULL",
                        (ha_device_id, new),
                    )
                cursor = self._conn.execute(
                    """INSERT OR IGNORE INTO ha_entity_links(
                        entity_id, target_kind, target_id, role, valid_from, valid_until, declared_by)
                    VALUES(?,?,?,?,?,?,?)""",
                    (
                        new,
                        str(target_kind),
                        str(target_id),
                        str(role),
                        start_new,
                        None,
                        str(declared_by),
                    ),
                )
                inserted = cursor.rowcount > 0
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise
        if rows or inserted:
            self._invalidate_caches(revisions=False)
        return inserted

    def open_entity_links(self, entity_id: str) -> list[dict[str, Any]]:
        """Every still-valid link of one entity (no clock, no memo)."""
        with self._reader() as conn:
            rows = conn.execute(
                f"SELECT {', '.join(_LINK_COLUMNS)} FROM ha_entity_links "
                "WHERE entity_id = ? AND valid_until IS NULL "
                "ORDER BY target_kind, target_id, valid_from",
                (str(entity_id),),
            ).fetchall()
        return [_row(row) for row in rows]

    def delete_entity_link(
        self, entity_id: str, target_kind: str, target_id: str, valid_from: datetime | str
    ) -> None:
        with self._lock:
            self._conn.execute(
                """DELETE FROM ha_entity_links
                WHERE entity_id = ? AND target_kind = ? AND target_id = ? AND valid_from = ?""",
                (entity_id, target_kind, target_id, iso(_coerce_time(valid_from))),
            )
        self._invalidate_caches(revisions=False)


# --------------------------------------------------------------------------- #
# Model/dict coercion helpers
# --------------------------------------------------------------------------- #


def _model_dict(value: Any) -> dict[str, Any]:
    """A plain dict from a pydantic model or a mapping."""
    if isinstance(value, dict):
        return dict(value)
    if hasattr(value, "model_dump"):
        return dict(value.model_dump(mode="python"))
    return dict(vars(value))


def _enum(value: Any, default: str) -> str:
    return str(getattr(value, "value", value) if value is not None else default)


def _enum_or_none(value: Any) -> str | None:
    if value is None:
        return None
    return str(getattr(value, "value", value))


def _coerce_time(value: Any) -> datetime:
    """Accept a datetime, an ISO string, or fall back to the Unix epoch."""
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        return as_utc(value)
    return datetime.fromtimestamp(0, tz=UTC)  # pragma: no cover


def _json(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, default=str)


__all__ = ["EntitiesRepository"]

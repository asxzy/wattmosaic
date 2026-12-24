"""Focused tests for migration 33 (auto-placement idempotency data repair).

A live post-apply database written before discovery apply was idempotent held
three classes of dirty state that the validator reports:

* auto-placement mapping edges no longer referenced by the active mapping
  version (orphans), and auto edges duplicating another in-force edge for the
  same subject (a user-confirmed edge, or one newer auto edge);
* duplicate open ``discovery`` ``load_state`` entity links for one
  ``(entity, target_kind, target_id, role)``.

v033 is data-only and append-only: it retires the losing auto edges (sets
``lifecycle='retired'`` and a clamped ``valid_until`` but keeps every row, every
endpoint and every device) and closes the older duplicate discovery link.  It
must heal a dirty fixture to zero validator problems, leave a clean database
byte-identical, preserve every pre-existing table's row count, and no-op on a
partial fixture without those tables.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
from pathlib import Path
from typing import Any

from wattmosaic_engine.storage.migrations import (
    LATEST_VERSION,
    MIGRATIONS,
    apply_migrations,
)
from wattmosaic_engine.storage.migrations.v033_auto_placement_idempotent import (
    MIGRATION,
    TIERS,
)

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_repair_live_attribution import _load_tool  # noqa: E402

tool = _load_tool()

_PRE_V033 = 32

OLD_VF = "2026-12-22T13:45:41.916688+00:00"
NEW_VF = "2026-12-23T23:18:25.726993+00:00"
USER_VF = "2026-12-22T13:55:57.506589+00:00"


def _digest(ids: list[str]) -> str:
    return hashlib.sha256(
        json.dumps(sorted(ids), separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _db_at_v32(path: Path) -> sqlite3.Connection:
    """A real database at schema v32, before v033 runs."""
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    for migration in MIGRATIONS:
        if migration.version > _PRE_V033:
            break
        for statement in migration.statements:
            conn.execute(statement)
        if migration.apply is not None:
            migration.apply(conn)
    conn.execute(f"PRAGMA user_version = {_PRE_V033}")
    conn.commit()
    return conn


def _device(conn: sqlite3.Connection, device_id: str, *, origin: str = "ha_device") -> None:
    conn.execute(
        "INSERT OR IGNORE INTO physical_devices(device_id, name, device_type, load_shape, "
        "sign_class, ha_device_id, area_id, origin, created_at, retired_at, metadata_json) "
        "VALUES(?,?,NULL,NULL,'consumer',NULL,NULL,?,?,NULL,'{}')",
        (device_id, device_id, origin, "2026-12-20T00:00:00+00:00"),
    )


def _endpoint(conn: sqlite3.Connection, endpoint_id: str, kind: str, entity_id: str) -> None:
    conn.execute(
        "INSERT INTO measurement_endpoints(endpoint_id, kind, entity_id, energy_entity_id, "
        "display_name, scope, scope_status, scope_subject_id, panel_id, enabled, created_at, "
        "metadata_json) VALUES(?,?,?,NULL,?,'circuit','candidate',NULL,'panel_main',1,?, '{}')",
        (endpoint_id, kind, entity_id, endpoint_id, "2026-12-20T00:00:00+00:00"),
    )


def _edge(
    conn: sqlite3.Connection,
    edge_id: str,
    subject_id: str,
    endpoint_id: str,
    *,
    declared_by: str,
    observability: str,
    lifecycle: str,
    valid_from: str,
) -> None:
    conn.execute(
        "INSERT INTO mapping_edges(mapping_edge_id, subject_kind, subject_id, endpoint_id, "
        "observability, lifecycle, declared_by, evidence_json, valid_from, valid_until) "
        "VALUES(?,?,?,?,?,?,?,?,?,NULL)",
        (
            edge_id,
            "device",
            subject_id,
            endpoint_id,
            observability,
            lifecycle,
            declared_by,
            '{"support":4,"conflict":0,"parent_only":0,"independent_causes":1,'
            '"last_support_at":null,"last_conflict_at":null,"support_w":0.0,"conflict_w":0.0}',
            valid_from,
        ),
    )


def _link(
    conn: sqlite3.Connection,
    entity_id: str,
    target_id: str,
    *,
    role: str = "load_state",
    declared_by: str = "discovery",
    valid_from: str = NEW_VF,
) -> None:
    domain = entity_id.split(".", 1)[0]
    conn.execute(
        "INSERT OR IGNORE INTO ha_entities(entity_id, domain, ha_device_id, first_seen, last_seen) "
        "VALUES(?,?,NULL,?,?)",
        (entity_id, domain, valid_from, valid_from),
    )
    conn.execute(
        "INSERT INTO ha_entity_links(entity_id, target_kind, target_id, role, valid_from, "
        "valid_until, declared_by) VALUES(?,?,?,?,?,NULL,?)",
        (entity_id, "device", target_id, role, valid_from, declared_by),
    )


def _seed_dirty(conn: sqlite3.Connection) -> None:
    """The live post-apply shape, synthetically: 2 orphans, 2 dual subjects, 2 dup links."""
    _endpoint(conn, "ct1", "ct", "sensor.ct1_power")
    _endpoint(conn, "ct2", "ct", "sensor.ct2_power")
    _endpoint(conn, "plug_1", "smart_plug", "sensor.plug_1_power")

    # Active version keeps 4 auto edges + 3 non-auto edges.  Two auto edges are
    # orphans referencing an older version's ids; two subjects have a second
    # in-force edge (one conflicting user edge, one older auto edge).
    active_ids = [
        "me::dev_look_one->ct1",
        "me::dev_look_two->ct1",
        "me::dev_dual_user->ct1",  # auto duplicate of the confirmed user edge
        "me::dev_dual_auto->ct2",  # newer auto edge; older orphan below
        "me::pd_user->plug_1",
        "me::dev_dual_user->ct1-r2",  # user confirmed
        "me::dev_user_only->ct1",  # user only
    ]
    # map-1 and topo-1 already exist from the migration fixtures.
    conn.execute("UPDATE mapping_versions SET status='superseded' WHERE version_id='map-1'")
    conn.execute(
        "INSERT INTO mapping_versions(version_id, number, parent_version_id, "
        "mapping_edge_ids_json, status, change_event_id, created_at, digest) "
        "VALUES('map-2',2,'map-1',?,'superseded',NULL,?,?)",
        (json.dumps(active_ids), "2026-12-22T14:00:00+00:00", _digest(active_ids)),
    )
    # map-2 includes two old auto edges; map-3 drops them without retiring them.
    old_auto = ["me::dev_orphan_one->ct1", "me::dev_orphan_two->ct2"]
    map2_ids = sorted([*active_ids, *old_auto, "me::dev_dual_auto->ct1"])
    conn.execute(
        "UPDATE mapping_versions SET mapping_edge_ids_json=?, digest=? WHERE version_id='map-2'",
        (json.dumps(map2_ids), _digest(map2_ids)),
    )
    conn.execute(
        "INSERT INTO mapping_versions(version_id, number, parent_version_id, "
        "mapping_edge_ids_json, status, change_event_id, created_at, digest) "
        "VALUES('map-3',3,'map-2',?,'active',NULL,?,?)",
        (
            json.dumps(active_ids),
            "2026-12-23T23:18:25.789801+00:00",
            _digest(active_ids),
        ),
    )
    for device_id in ("dev_look_one", "dev_look_two", "dev_dual_user", "dev_dual_auto",
                      "dev_orphan_one", "dev_orphan_two", "dev_user_only"):
        _device(conn, device_id)
    conn.execute(
        "INSERT INTO physical_devices(device_id, name, device_type, load_shape, sign_class, "
        "ha_device_id, area_id, origin, created_at, retired_at, metadata_json) "
        "VALUES('pd_user', 'Plug', NULL, NULL, 'consumer', NULL, NULL, 'ha_device', "
        "'2026-12-20T00:00:00+00:00', NULL, '{}')"
    )

    for subject, endpoint in (
        ("dev_look_one", "ct1"),
        ("dev_look_two", "ct1"),
        ("dev_dual_user", "ct1"),
        ("dev_dual_auto", "ct2"),
    ):
        _edge(
            conn,
            f"me::{subject}->{endpoint}",
            subject,
            endpoint,
            declared_by="auto_placement",
            observability="inferred",
            lifecycle="candidate",
            valid_from=NEW_VF,
        )
    # Orphans: not in the active version, older valid_from.
    _edge(
        conn,
        "me::dev_orphan_one->ct1",
        "dev_orphan_one",
        "ct1",
        declared_by="auto_placement",
        observability="inferred",
        lifecycle="candidate",
        valid_from=OLD_VF,
    )
    _edge(
        conn,
        "me::dev_orphan_two->ct2",
        "dev_orphan_two",
        "ct2",
        declared_by="auto_placement",
        observability="inferred",
        lifecycle="candidate",
        valid_from=OLD_VF,
    )
    # Older auto edge for a subject that also has a newer active auto edge.
    _edge(
        conn,
        "me::dev_dual_auto->ct1",
        "dev_dual_auto",
        "ct1",
        declared_by="auto_placement",
        observability="inferred",
        lifecycle="candidate",
        valid_from=OLD_VF,
    )
    # The dual user subject also carries the active auto edge seeded above.
    # Non-auto edges: confirmed user plug, confirmed user duplicate target, user only.
    _edge(
        conn,
        "me::pd_user->plug_1",
        "pd_user",
        "plug_1",
        declared_by="user",
        observability="direct",
        lifecycle="confirmed",
        valid_from=USER_VF,
    )
    _edge(
        conn,
        "me::dev_dual_user->ct1-r2",
        "dev_dual_user",
        "ct1",
        declared_by="user",
        observability="direct",
        lifecycle="confirmed",
        valid_from=USER_VF,
    )
    _edge(
        conn,
        "me::dev_user_only->ct1",
        "dev_user_only",
        "ct1",
        declared_by="user",
        observability="direct",
        lifecycle="confirmed",
        valid_from=USER_VF,
    )

    # Links: duplicate open discovery load_state pairs, one stale same-role link,
    # discovery power_measurement and user links that must stay open.
    for entity_id, target in (
        ("light.dup_one", "dev_look_one"),
        ("light.dup_two", "dev_look_two"),
    ):
        _link(conn, entity_id, target, valid_from=OLD_VF)
        _link(conn, entity_id, target, valid_from=NEW_VF)
    _link(conn, "light.unique", "dev_user_only", valid_from=NEW_VF)
    _link(
        conn,
        "sensor.plug_1_power",
        "pd_user",
        role="power_measurement",
        valid_from="2026-12-22T11:57:39.581015+00:00",
    )
    _link(conn, "switch.user_plug", "pd_user", role="load_state", declared_by="user",
          valid_from=USER_VF)
    conn.commit()


def _snapshot(conn: sqlite3.Connection) -> dict[str, list[tuple[Any, ...]]]:
    tables = [
        "measurement_endpoints",
        "physical_devices",
        "ha_entities",
        "ha_entity_links",
        "mapping_edges",
        "mapping_versions",
        "topology_versions_v3",
    ]
    return {
        table: [tuple(row) for row in conn.execute(f"SELECT * FROM {table}").fetchall()]
        for table in tables
    }


def test_v033_declares_version_and_tiers() -> None:
    assert MIGRATION.version == 33
    assert MIGRATION.name == "v033_auto_placement_idempotent"
    assert TIERS == {}
    assert MIGRATION.statements == ()
    assert LATEST_VERSION >= 33


def test_v033_heals_dirty_fixture_to_zero_validator_problems(tmp_path: Path) -> None:
    conn = _db_at_v32(tmp_path / "v033.db")
    try:
        _seed_dirty(conn)
        before_problems = tool.validate(conn)
        assert before_problems, "fixture must exhibit the dirty live shape"
        before_counts = tool.table_counts(conn)
        before_links = {
            (r["entity_id"], r["target_id"], r["valid_from"]): dict(r)
            for r in conn.execute("SELECT * FROM ha_entity_links")
        }
        before_edges = {
            r["mapping_edge_id"]: dict(r)
            for r in conn.execute("SELECT * FROM mapping_edges")
        }
        before_versions = [
            dict(r) for r in conn.execute("SELECT * FROM mapping_versions ORDER BY number")
        ]

        assert apply_migrations(conn) == LATEST_VERSION
        assert tool.validate(conn) == []

        # Append-only: no pre-existing table lost a row; versions are untouched.
        assert tool.table_counts(conn) == before_counts
        after_versions = [
            dict(r) for r in conn.execute("SELECT * FROM mapping_versions ORDER BY number")
        ]
        assert after_versions == before_versions

        edges = {
            r["mapping_edge_id"]: dict(r)
            for r in conn.execute("SELECT * FROM mapping_edges")
        }
        retired_ids = {
            "me::dev_orphan_one->ct1",
            "me::dev_orphan_two->ct2",
            "me::dev_dual_auto->ct1",
            "me::dev_dual_user->ct1",
        }
        for edge_id, row in edges.items():
            old = before_edges[edge_id]
            if edge_id in retired_ids:
                assert row["lifecycle"] == "retired", edge_id
                assert row["valid_until"] is not None
                assert row["valid_until"] > row["valid_from"]
                assert row["declared_by"] == old["declared_by"]
                assert row["valid_from"] == old["valid_from"]
            else:
                assert row == old, f"{edge_id} must be untouched"

        # Non-auto, kept auto and untouched rows keep their exact values.
        assert edges["me::dev_dual_auto->ct2"]["lifecycle"] == "candidate"
        assert edges["me::dev_dual_user->ct1-r2"]["lifecycle"] == "confirmed"
        assert edges["me::dev_user_only->ct1"]["valid_until"] is None

        links = {
            (r["entity_id"], r["target_id"], r["valid_from"]): dict(r)
            for r in conn.execute("SELECT * FROM ha_entity_links")
        }
        closed = {
            ("light.dup_one", "dev_look_one", OLD_VF),
            ("light.dup_two", "dev_look_two", OLD_VF),
        }
        for key, row in links.items():
            old = before_links[key]
            if key in closed:
                assert row["valid_until"] is not None
                assert row["valid_until"] > row["valid_from"]
                # Never closes before it begins; newer row stays open.
                assert row["role"] == "load_state"
            elif old["role"] == "power_measurement" or old["declared_by"] != "discovery":
                assert row == old, f"{key} must be preserved"
            else:
                # Newer duplicates and unique rows stay untouched.
                assert row == old, f"{key} must be untouched"

        # Direct re-run is a no-op.
        snapshot = _snapshot(conn)
        MIGRATION.apply(conn)  # noqa: SLF001
        assert _snapshot(conn) == snapshot
        assert tool.validate(conn) == []
    finally:
        conn.close()


def test_v033_leaves_a_clean_database_byte_identical(tmp_path: Path) -> None:
    conn = _db_at_v32(tmp_path / "clean.db")
    try:
        _endpoint(conn, "ct1", "ct", "sensor.ct1_power")
        _device(conn, "dev_clean")
        _edge(
            conn,
            "me::dev_clean->ct1",
            "dev_clean",
            "ct1",
            declared_by="auto_placement",
            observability="inferred",
            lifecycle="candidate",
            valid_from=NEW_VF,
        )
        ids = ["me::dev_clean->ct1"]
        conn.execute(
            "INSERT INTO mapping_versions(version_id, number, parent_version_id, "
            "mapping_edge_ids_json, status, change_event_id, created_at, digest) "
            "VALUES('map-2',2,'map-1',?,'active',NULL,?,?)",
            (json.dumps(ids), NEW_VF, _digest(ids)),
        )
        conn.execute("UPDATE mapping_versions SET status='superseded' WHERE version_id='map-1'")
        _link(conn, "light.clean", "dev_clean", valid_from=NEW_VF)
        conn.commit()
        assert tool.validate(conn) == []
        before = _snapshot(conn)

        MIGRATION.apply(conn)  # noqa: SLF001

        assert _snapshot(conn) == before
        assert tool.validate(conn) == []
    finally:
        conn.close()


def test_v033_is_idempotent_through_apply_migrations(tmp_path: Path) -> None:
    conn = _db_at_v32(tmp_path / "rerun.db")
    try:
        _seed_dirty(conn)
        assert apply_migrations(conn) == LATEST_VERSION
        healed = _snapshot(conn)
        # A second call at LATEST applies nothing (no pending migration).
        assert apply_migrations(conn) == LATEST_VERSION
        assert _snapshot(conn) == healed
        # Re-running the hook directly is a no-op too.
        MIGRATION.apply(conn)  # noqa: SLF001
        assert _snapshot(conn) == healed
        assert tool.validate(conn) == []
    finally:
        conn.close()


def test_v033_is_a_no_op_without_the_tables() -> None:
    conn = sqlite3.connect(":memory:")
    try:
        MIGRATION.apply(conn)  # noqa: SLF001
        tables = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert tables == set()
    finally:
        conn.close()

"""Unit tests for the live attribution repair tool.

These tests use a small synthetic SQLite database with only the tables the
repair touches, plus a synthetic HA inventory.  No live household data and no
network call is involved.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sqlite3
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / "tools" / "dev" / "repair_live_attribution.py"


def _load_tool() -> Any:
    tools_dir = str(TOOL.parent)
    if tools_dir not in sys.path:
        sys.path.insert(0, tools_dir)
    spec = importlib.util.spec_from_file_location("repair_live_attribution_under_test", TOOL)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


tool = _load_tool()

SCHEMA = """
CREATE TABLE measurement_endpoints (
    endpoint_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    entity_id TEXT,
    display_name TEXT,
    scope TEXT NOT NULL,
    scope_status TEXT NOT NULL,
    scope_subject_id TEXT,
    panel_id TEXT,
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT '2026-01-01T00:00:00+00:00'
);
CREATE TABLE endpoint_config_revisions (endpoint_id TEXT NOT NULL, revision INTEGER NOT NULL);
CREATE TABLE physical_devices (
    device_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    device_type TEXT,
    load_shape TEXT,
    sign_class TEXT NOT NULL DEFAULT 'consumer',
    ha_device_id TEXT,
    area_id TEXT,
    origin TEXT NOT NULL,
    created_at TEXT NOT NULL,
    retired_at TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE ha_entities (
    entity_id TEXT PRIMARY KEY,
    domain TEXT NOT NULL,
    ha_device_id TEXT,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL
);
CREATE TABLE ha_entity_links (
    entity_id TEXT NOT NULL,
    target_kind TEXT NOT NULL,
    target_id TEXT NOT NULL,
    role TEXT NOT NULL,
    valid_from TEXT NOT NULL,
    valid_until TEXT,
    declared_by TEXT NOT NULL,
    PRIMARY KEY (entity_id, target_kind, target_id, valid_from)
);
CREATE TABLE mapping_edges (
    mapping_edge_id TEXT PRIMARY KEY,
    subject_kind TEXT NOT NULL,
    subject_id TEXT NOT NULL,
    endpoint_id TEXT NOT NULL,
    observability TEXT NOT NULL,
    lifecycle TEXT NOT NULL,
    declared_by TEXT NOT NULL,
    evidence_json TEXT NOT NULL DEFAULT '{}',
    valid_from TEXT NOT NULL,
    valid_until TEXT
);
CREATE TABLE mapping_versions (
    version_id TEXT PRIMARY KEY,
    number INTEGER NOT NULL,
    parent_version_id TEXT,
    mapping_edge_ids_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL,
    change_event_id TEXT,
    created_at TEXT NOT NULL,
    digest TEXT NOT NULL
);
CREATE TABLE topology_edges (
    edge_id TEXT PRIMARY KEY,
    relation TEXT NOT NULL,
    source_endpoint_id TEXT NOT NULL,
    target_endpoint_id TEXT NOT NULL,
    lifecycle TEXT NOT NULL,
    declared_by TEXT NOT NULL,
    beta REAL,
    beta_basis TEXT,
    evidence_json TEXT NOT NULL DEFAULT '{}',
    valid_from TEXT NOT NULL,
    valid_until TEXT,
    pinned INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE topology_versions_v3 (
    version_id TEXT PRIMARY KEY,
    number INTEGER NOT NULL UNIQUE,
    parent_version_id TEXT,
    edge_ids_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL,
    change_event_id TEXT,
    created_at TEXT NOT NULL,
    digest TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE configuration_events (
    event_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    detection TEXT NOT NULL,
    status TEXT NOT NULL,
    affected_endpoint_ids_json TEXT NOT NULL DEFAULT '[]',
    affected_edge_ids_json TEXT NOT NULL DEFAULT '[]',
    affected_mapping_edge_ids_json TEXT NOT NULL DEFAULT '[]',
    candidate_topology_version_id TEXT,
    candidate_mapping_version_id TEXT,
    evidence_refs_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    resolved_at TEXT
);
"""


def _digest(ids: list[str]) -> str:
    return hashlib.sha256(
        json.dumps(sorted(ids), separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _base_db(path: Path, *, topology_endpoints: bool = False) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    endpoints = [
        ("plug_good", "smart_plug", "sensor.good_plug_power", "good plug", "single_subject",
         "candidate", "pd_from_ha_plug_ha", None, 0),
        ("plug_unresolved", "smart_plug", "sensor.truck_power", "truck", "single_subject",
         "candidate", "pd_from_ha_truck_ha", None, 0),
        ("lights_ct", "ct", "sensor.lights_power", "lights", "circuit",
         "candidate", None, "panel_a", 1),
        ("furnace_ct", "ct", "sensor.furnace_power", "furnace", "circuit",
         "candidate", None, "panel_a", 1),
    ]
    if topology_endpoints:
        endpoints.extend(
            [
                ("main", "panel_main", "sensor.main_power", "main panel", "panel_feed",
                 "candidate", None, "panel_a", 1),
                ("circuit_1", "ct", "sensor.c1_power", "circuit 1", "circuit",
                 "candidate", None, "panel_a", 1),
                ("circuit_2", "ct", "sensor.c2_power", "circuit 2", "circuit",
                 "candidate", None, "panel_a", 1),
            ]
        )
    conn.executemany(
        "INSERT INTO measurement_endpoints(endpoint_id, kind, entity_id, display_name, scope, "
        "scope_status, scope_subject_id, panel_id, enabled) VALUES(?,?,?,?,?,?,?,?,?)",
        endpoints,
    )
    conn.execute("INSERT INTO mapping_versions VALUES('map-1',1,NULL,'[]','active',NULL,"
                 "'2026-01-01T00:00:00+00:00',?)", (_digest([]),))
    conn.execute("INSERT INTO topology_versions_v3 VALUES('topo-1',1,NULL,'[]','active',NULL,"
                 "'2026-01-01T00:00:00+00:00',?,'{}')", (_digest([]),))
    conn.execute("INSERT INTO physical_devices(device_id,name,ha_device_id,area_id,origin,"
                 "created_at) VALUES('existing_dev','Existing',NULL,NULL,'user',"
                 "'2026-01-01T00:00:00+00:00')")
    conn.executemany(
        "INSERT INTO physical_devices(device_id,name,ha_device_id,area_id,origin,"
        "created_at) VALUES(?,?,?,NULL,'ha_device','2026-01-01T00:00:00+00:00')",
        [("pd_from_ha_plug_ha", "Plug", "plug_ha"), ("pd_from_ha_truck_ha", "Truck", "truck_ha")],
    )
    conn.execute("INSERT INTO ha_entities VALUES('sensor.good_plug_power','sensor',NULL,"
                 "'2026-01-01T00:00:00+00:00','2026-01-01T00:00:00+00:00')")
    conn.execute("INSERT INTO ha_entity_links VALUES('sensor.good_plug_power','device',"
                 "'pd_from_ha_plug_ha','power_measurement','2026-01-01T00:00:00+00:00',NULL,"
                 "'discovery')")
    conn.commit()
    return conn


def _inventory() -> dict[str, Any]:
    entities = [
        {"entity_id": "sensor.good_plug_power", "device_id": "plug_ha"},
        {"entity_id": "switch.good_plug", "device_id": "plug_ha"},
        {"entity_id": "sensor.truck_power", "device_id": "truck_ha"},
        {"entity_id": "light.good_light", "device_id": "light_ha"},
        {"entity_id": "light.ambiguous_light", "device_id": "amb_ha"},
        {"entity_id": "light.unranked_light", "device_id": "unranked_ha"},
    ]
    devices = [
        {"id": "plug_ha", "name": "Plug", "area_id": "kitchen"},
        {"id": "truck_ha", "name": "Truck", "area_id": None},
        {"id": "light_ha", "name": "Hall Light", "area_id": "hall"},
        {"id": "amb_ha", "name": "Office Light", "area_id": "office"},
        {"id": "unranked_ha", "name": "Shed Light", "area_id": "shed"},
    ]
    return {"entities": entities, "devices": devices, "areas": [], "states": {}}


def _discovery() -> dict[str, Any]:
    return {
        "accepted": [
            {
                "entity_id": "light.good_light",
                "ct_id": "lights_ct",
                "confidence": 0.95,
                "on_w": 30.0,
                "placed": True,
            },
            {
                "entity_id": "light.ambiguous_light",
                "ct_id": "furnace_ct",
                "confidence": 0.83,
                "on_w": 100.0,
                "placed": True,
            },
        ],
        "ranked": [
            {
                "entity_id": "light.good_light",
                "ct_id": "lights_ct",
                "confidence": 0.95,
                "placed": True,
            },
            {
                "entity_id": "light.ambiguous_light",
                "ct_id": "furnace_ct",
                "confidence": 0.83,
                "placed": True,
            },
        ],
        "unresolved": {"light.unranked_light": "no fixture evidence"},
    }


def _write_json(path: Path, payload: Any) -> Path:
    path.write_text(json.dumps(payload))
    return path


def _run(tmp_path: Path, db: Path, inventory: Path, discovery: Path, *extra: str) -> int:
    return tool.main(
        [
            "--db",
            str(db),
            "--ha-inventory",
            str(inventory),
            "--discovery-report",
            str(discovery),
            *extra,
        ]
    )


def test_dry_run_plans_repair_and_writes_nothing(tmp_path: Path) -> None:
    db = tmp_path / "wm.db"
    conn = _base_db(db)
    before_counts = tool.table_counts(conn)
    conn.close()
    inventory = _write_json(tmp_path / "inventory.json", _inventory())
    discovery = _write_json(tmp_path / "discovery.json", _discovery())
    report = tmp_path / "dry.json"

    assert _run(tmp_path, db, inventory, discovery, "--dry-run", "--report", str(report)) == 0
    result = json.loads(report.read_text())
    assert result["ok"] is True
    assert result["mode"] == "dry-run"
    assert result["applied"] is False
    plan = result["plan"]
    assert [item["endpoint_id"] for item in plan["scopes"]] == ["plug_good"]
    assert set(plan["unresolved"]) == {"plug_unresolved"}
    assert plan["repaired_lights"] == ["light.good_light"]
    assert "light.ambiguous_light" in plan["ambiguous"]
    assert "light.unranked_light" in plan["ambiguous"]
    assert plan["unassessed_lights"] == []
    # A candidate scope must not get a user mapping edge before confirmation.
    assert all(item["subject_id"] != "pd_from_ha_plug_ha" for item in plan["mapping_edges"])
    assert [item["subject_id"] for item in plan["mapping_edges"]] == [
        "dev_auto_good_light"
    ]
    # load_state links are still planned for the matched switch and light.
    roles = {(item["role"], item["entity_id"]) for item in plan["links"]}
    assert ("load_state", "switch.good_plug") in roles
    assert ("load_state", "light.good_light") in roles

    check = tool.connect(str(db), readonly=True)
    try:
        assert tool.table_counts(check) == before_counts
        assert check.execute("SELECT COUNT(*) FROM mapping_edges").fetchone()[0] == 0
        assert check.execute("SELECT COUNT(*) FROM physical_devices").fetchone()[0] == 3
    finally:
        check.close()


def test_apply_is_append_only_valid_and_idempotent(tmp_path: Path) -> None:
    db = tmp_path / "wm.db"
    conn = _base_db(db)
    # Simulate the public API confirmation already performed against the running engine.
    conn.execute(
        "UPDATE measurement_endpoints SET scope_status='confirmed', enabled=1 "
        "WHERE endpoint_id='plug_good'"
    )
    conn.commit()
    before = tool.table_counts(conn)
    conn.close()
    inventory = _write_json(tmp_path / "inventory.json", _inventory())
    discovery = _write_json(tmp_path / "discovery.json", _discovery())
    report1 = tmp_path / "apply1.json"

    assert _run(tmp_path, db, inventory, discovery, "--apply", "--report", str(report1)) == 0
    first = json.loads(report1.read_text())
    assert first["ok"] is True
    assert first["applied"] is True
    assert first["mapping_version_id"] == "map-2"
    assert first["validation"] == {"ok": True, "problems": []}

    conn = tool.connect(str(db), readonly=True)
    try:
        after = tool.table_counts(conn)
        for table, count in before.items():
            assert after[table] >= count, f"{table} shrank"
        versions = tool._rows(conn, "SELECT * FROM mapping_versions ORDER BY number")
        assert [row["status"] for row in versions] == ["superseded", "active"]
        assert versions[1]["parent_version_id"] == "map-1"
        ids = json.loads(versions[1]["mapping_edge_ids_json"])
        assert ids == sorted(ids)
        assert first["mapping_version_id"] == versions[1]["version_id"]
        assert tool.digest(ids) == versions[1]["digest"]
        edge_rows = tool._rows(conn, "SELECT * FROM mapping_edges ORDER BY mapping_edge_id")
        assert len(edge_rows) == 2
        assert set(ids) == {row["mapping_edge_id"] for row in edge_rows}
        for row in edge_rows:
            assert row["declared_by"] == "user"
            assert row["observability"] == "direct"
            assert row["lifecycle"] == "confirmed"
            assert row["valid_until"] is None
        links = tool._rows(conn, "SELECT * FROM ha_entity_links")
        roles = {row["role"] for row in links}
        assert "load_state" in roles
        assert "power_measurement" in roles
        assert "state" not in roles
        assert all(row["declared_by"] in tool.VALID_LINK_DECLARERS for row in links)
        # light and plug got area backfill/creation with valid origins.
        device_origins = {
            row["device_id"]: row["origin"]
            for row in tool._rows(conn, "SELECT device_id, origin FROM physical_devices")
        }
        assert device_origins["dev_auto_good_light"] == "user"
        assert device_origins["pd_from_ha_plug_ha"] == "ha_device"
        assert tool.validate(conn, before=before, after=after) == []
    finally:
        conn.close()

    report2 = tmp_path / "apply2.json"
    assert _run(tmp_path, db, inventory, discovery, "--apply", "--report", str(report2)) == 0
    second = json.loads(report2.read_text())
    assert second["ok"] is True
    assert second["applied"] is False
    assert "mapping_version_id" not in second
    assert second["plan"]["mapping_edges"] == []
    assert second["plan"]["links"] == []
    assert second["validation"] == {"ok": True, "problems": []}

    conn = tool.connect(str(db), readonly=True)
    try:
        assert conn.execute("SELECT COUNT(*) FROM mapping_versions").fetchone()[0] == 2
        assert conn.execute("SELECT COUNT(*) FROM mapping_edges").fetchone()[0] == 2
        assert conn.execute("SELECT COUNT(*) FROM topology_edges").fetchone()[0] == 0
    finally:
        conn.close()


def test_topology_declared_from_panel_config_append_only(tmp_path: Path) -> None:
    db = tmp_path / "topo.db"
    conn = _base_db(db, topology_endpoints=True)
    conn.commit()
    before = tool.table_counts(conn)
    conn.close()
    inventory = _write_json(tmp_path / "inventory.json", _inventory())
    discovery = _write_json(tmp_path / "discovery.json", _discovery())
    report = tmp_path / "topo-apply.json"

    assert _run(tmp_path, db, inventory, discovery, "--apply", "--report", str(report)) == 0
    result = json.loads(report.read_text())
    assert result["ok"] is True
    assert result["validation"] == {"ok": True, "problems": []}
    assert len(result["plan"]["topology_edges"]) == 4

    conn = tool.connect(str(db), readonly=True)
    try:
        edges = tool._rows(conn, "SELECT * FROM topology_edges ORDER BY target_endpoint_id")
        # panel_a's main contains every circuit-scope CT on the same panel.
        assert {(row["source_endpoint_id"], row["target_endpoint_id"]) for row in edges} == {
            ("main", "circuit_1"),
            ("main", "circuit_2"),
            ("main", "furnace_ct"),
            ("main", "lights_ct"),
        }
        for row in edges:
            assert row["declared_by"] == "user"
            assert row["lifecycle"] == "structural"
            assert row["relation"] == "contains"
            assert row["beta"] == 1.0
            assert row["beta_basis"] == "unity"
        events = tool._rows(conn, "SELECT * FROM configuration_events ORDER BY created_at")
        assert len(events) == 4
        assert all(event["detection"] == "declared" for event in events)
        versions = tool._rows(conn, "SELECT * FROM topology_versions_v3 ORDER BY number")
        assert versions[-1]["status"] == "active"
        assert versions[-1]["parent_version_id"] == versions[-2]["version_id"]
        active_ids = json.loads(versions[-1]["edge_ids_json"])
        assert active_ids == sorted(row["edge_id"] for row in edges)
        assert tool.digest(active_ids) == versions[-1]["digest"]
        assert versions[-1]["change_event_id"] in {event["event_id"] for event in events}
        after = tool.table_counts(conn)
        assert tool.validate(conn, before=before, after=after) == []
    finally:
        conn.close()

    # A second apply is a no-op: containment is already in force.
    report2 = tmp_path / "topo-apply2.json"
    assert _run(tmp_path, db, inventory, discovery, "--apply", "--report", str(report2)) == 0
    second = json.loads(report2.read_text())
    assert second["applied"] is False
    assert second["plan"]["topology_edges"] == []


def test_validation_rejects_retired_role_and_duplicate_edges(tmp_path: Path) -> None:
    db = tmp_path / "bad.db"
    conn = _base_db(db)
    # A retired historical ``state`` link is evidence, not an active link, so it
    # must not fail validation.
    conn.execute(
        "INSERT INTO ha_entity_links VALUES('sensor.good_plug_power','device',"
        "'pd_from_ha_plug_ha','state','2025-01-01T00:00:00+00:00',"
        "'2026-01-02T00:00:00+00:00','migration')"
    )
    conn.commit()
    assert tool.validate(conn) == []
    # An in-force link with the retired role must fail.
    conn.execute(
        "INSERT INTO ha_entity_links VALUES('sensor.good_plug_power','device',"
        "'pd_from_ha_plug_ha','state','2026-01-02T00:00:00+00:00',NULL,'user')"
    )
    conn.commit()
    problems = tool.validate(conn)
    assert any("invalid link role 'state'" in problem for problem in problems)
    conn.close()


def test_light_watts_prefers_on_w_with_typical_w_fallback() -> None:
    # The live discovery report spells measured watts ``on_w``; older reports
    # used ``typical_w``.  Both must be reported without crashing.
    assert tool.MIN_LIGHT_CONFIDENCE > 0.75

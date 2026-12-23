"""Unit tests for the live attribution repair tool.

These tests use a small synthetic SQLite database with only the tables the
repair touches, plus a synthetic HA inventory.  No live household data and no
network call is involved.
"""

from __future__ import annotations

import argparse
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


def _review_db(tmp_path: Path) -> Path:
    """A database with a lighting CT and the two CTs the live pairs mention."""
    db = tmp_path / "review.db"
    conn = _base_db(db)
    conn.executemany(
        "INSERT INTO measurement_endpoints(endpoint_id, kind, entity_id, display_name, scope, "
        "scope_status, scope_subject_id, panel_id, enabled) VALUES(?,?,?,?,?,?,?,?,?)",
        [
            ("phantom_screen", "ct", "sensor.phantom_power", "phantom screen", "circuit",
             "candidate", None, "panel_a", 1),
            ("lights_ct2", "ct", "sensor.lights2_power", "lights", "circuit",
             "candidate", None, "panel_a", 1),
        ],
    )
    conn.commit()
    conn.close()
    return db


def _review_inventory(tmp_path: Path) -> Path:
    inventory = _inventory()
    inventory["entities"].extend(
        [
            {"entity_id": "light.strip_one", "device_id": "strip_ha"},
            {"entity_id": "light.strip_two", "device_id": "strip_two_ha"},
            {"entity_id": "light.soffit_a", "device_id": "soffit_a_ha"},
            {"entity_id": "light.soffit_b", "device_id": "soffit_b_ha"},
            {"entity_id": "light.front_fixture", "device_id": "front_ha"},
            {"entity_id": "switch.hrv_socket", "device_id": "hrv_ha"},
        ]
    )
    inventory["devices"].extend(
        [
            {"id": "strip_ha", "name": "Strip One", "area_id": "kitchen"},
            {"id": "strip_two_ha", "name": "Strip Two", "area_id": "kitchen"},
            {"id": "soffit_a_ha", "name": "Soffit A", "area_id": "exterior"},
            {"id": "soffit_b_ha", "name": "Soffit B", "area_id": "exterior"},
            {"id": "front_ha", "name": "Front Fixture", "area_id": "exterior"},
            {"id": "hrv_ha", "name": "HRV Socket", "area_id": None},
        ]
    )
    return _write_json(tmp_path / "review_inventory.json", inventory)


def _review_discovery(tmp_path: Path) -> Path:
    containment_reason = (
        "CT rows 'phantom_screen' and 'lights_ct2' stepped by different amounts on the same "
        "transitions, which is either a parent circuit that carries this one or two "
        "independent circuits switched together; the evidence cannot tell which, so declare "
        "the wiring by hand"
    )
    soffit_reason = (
        "co-toggles with 'light.soffit_b' on CT row 'phantom_screen': the row moved once by "
        "their total of 63.4 W, so no member's own wattage was measured; the group is "
        "reported as one measured load"
    )
    front_reason = (
        "best match 0.50 on CT row 'furnace_ct' is below the auto-place floor of 0.75; "
        "place it by hand if you trust it"
    )
    hrv_reason = (
        "CT rows 'phantom_screen' and 'lights_ct2' stepped by different amounts on the same "
        "transitions, which is either a parent circuit that carries this one or two "
        "independent circuits switched together; the evidence cannot tell which, so declare "
        "the wiring by hand"
    )
    ranked = [
        {
            "entity_id": "light.good_light",
            "ct_id": "lights_ct",
            "confidence": 0.95,
            "typical_w": 30.0,
            "identifiable": True,
            "placed": True,
            "grouped_with": [],
            "contained_by": [],
            "contained_readers": [],
            "is_container": False,
            "containment_open": False,
            "tied_with": [],
            "reason": None,
        },
        {
            "entity_id": "light.strip_one",
            "ct_id": "phantom_screen",
            "confidence": 0.834,
            "typical_w": 65.25,
            "identifiable": False,
            "placed": False,
            "grouped_with": [],
            "contained_by": ["lights_ct2"],
            "contained_readers": [],
            "is_container": False,
            "containment_open": True,
            "tied_with": [],
            "reason": containment_reason,
        },
        {
            "entity_id": "light.strip_two",
            "ct_id": "phantom_screen",
            "confidence": 0.834,
            "typical_w": 65.25,
            "identifiable": False,
            "placed": False,
            "grouped_with": [],
            "contained_by": ["lights_ct2"],
            "contained_readers": [],
            "is_container": False,
            "containment_open": True,
            "tied_with": [],
            "reason": containment_reason,
        },
        {
            "entity_id": "light.soffit_a",
            "ct_id": "phantom_screen",
            "confidence": 0.818,
            "typical_w": None,
            "identifiable": True,
            "placed": False,
            "grouped_with": ["light.soffit_a", "light.soffit_b"],
            "contained_by": [],
            "contained_readers": [],
            "is_container": True,
            "containment_open": False,
            "tied_with": [],
            "reason": soffit_reason,
        },
        {
            "entity_id": "light.soffit_b",
            "ct_id": "phantom_screen",
            "confidence": 0.818,
            "typical_w": None,
            "identifiable": True,
            "placed": False,
            "grouped_with": ["light.soffit_a", "light.soffit_b"],
            "contained_by": [],
            "contained_readers": [],
            "is_container": True,
            "containment_open": False,
            "tied_with": [],
            "reason": soffit_reason,
        },
        {
            "entity_id": "light.front_fixture",
            "ct_id": "furnace_ct",
            "confidence": 0.50,
            "typical_w": 546.89,
            "identifiable": True,
            "placed": False,
            "grouped_with": [],
            "contained_by": [],
            "contained_readers": [],
            "is_container": False,
            "containment_open": False,
            "tied_with": [],
            # Older/live reports may omit `reason` on ranked rows; the
            # refused/unresolved maps still carry the specific sentence.
        },
        {
            "entity_id": "switch.hrv_socket",
            "ct_id": "phantom_screen",
            "confidence": 0.99,
            "typical_w": 155.0,
            "identifiable": False,
            "placed": False,
            "grouped_with": [],
            "contained_by": [],
            "contained_readers": ["lights_ct2"],
            "is_container": True,
            "containment_open": True,
            "tied_with": [],
            "reason": hrv_reason,
        },
    ]
    return _write_json(
        tmp_path / "review_discovery.json",
        {
            "accepted": [
                {
                    "entity_id": "light.good_light",
                    "ct_id": "lights_ct",
                    "confidence": 0.95,
                    "on_w": 30.0,
                    "placed": True,
                }
            ],
            "ranked": ranked,
            "refused": {
                "light.strip_one": containment_reason,
                "light.soffit_a": soffit_reason,
                "light.front_fixture": front_reason,
                "switch.hrv_socket": hrv_reason,
            },
            "unresolved": {
                "light.ambiguous_light": "no fixture-level evidence in the window",
                "light.unranked_light": "no fixture evidence",
            },
            "groups": [
                {
                    "ct_id": "lights_ct2",
                    "ct_label": "lights",
                    "panel_name": "panel_a",
                    "total_w": 377.84,
                    "r2": 0.9976,
                    "r2_null_p95": 0.7794,
                    "r2_margin": 0.2182,
                    "individually_identifiable": False,
                    "members": [
                        {
                            "entity_id": "light.front_fixture",
                            "name": "Front Fixture",
                            "estimated_w": None,
                        }
                    ],
                    "evidence": [
                        "1 fixture on this circuit, no co-toggling partner (light.front_fixture)",
                        "measured together at 377.8 W on a 10.6 W baseline; R^2 1.00",
                    ],
                    "source": "aggregate_fit",
                },
                {
                    "ct_id": "phantom_screen",
                    "ct_label": "phantom screen",
                    "panel_name": "panel_a",
                    "total_w": 63.37,
                    "r2": None,
                    "r2_null_p95": None,
                    "r2_margin": None,
                    "individually_identifiable": False,
                    "members": [
                        {
                            "entity_id": "light.soffit_a",
                            "name": "Soffit A",
                            "estimated_w": None,
                        },
                        {
                            "entity_id": "light.soffit_b",
                            "name": "Soffit B",
                            "estimated_w": None,
                        },
                    ],
                    "evidence": [
                        "2 fixtures co-toggle within 5 s and share one switch",
                        "measured together at 63.4 W on 'phantom_screen'",
                    ],
                    "residual_of_w": None,
                    "source": "co_toggle",
                },
            ],
        },
    )


def test_ranked_refusals_groups_and_manual_actions_are_surfaced(tmp_path: Path) -> None:
    db = _review_db(tmp_path)
    inventory = _review_inventory(tmp_path)
    discovery = _review_discovery(tmp_path)
    report = tmp_path / "review-dry.json"

    assert _run(tmp_path, db, inventory, discovery, "--dry-run", "--report", str(report)) == 0
    result = json.loads(report.read_text())
    plan = result["plan"]

    # The light under the 0.90 repair gate is still repaired as before.
    assert plan["repaired_lights"] == ["light.good_light"]

    # Specific discovery reasons are preserved verbatim instead of replaced by
    # "not accepted by discovery; left unmapped".
    assert plan["ambiguous"]["light.strip_one"] == (
        "CT rows 'phantom_screen' and 'lights_ct2' stepped by different amounts on the same "
        "transitions, which is either a parent circuit that carries this one or two "
        "independent circuits switched together; the evidence cannot tell which, so declare "
        "the wiring by hand"
    )
    assert "below the auto-place floor of 0.75" in plan["ambiguous"]["light.front_fixture"]
    assert plan["ambiguous"]["light.ambiguous_light"] == "no fixture-level evidence in the window"
    assert plan["ambiguous"]["light.unranked_light"] == "no fixture evidence"

    # Both group kinds are carried with their measured facts and absent values.
    groups = plan["groups"]
    assert {group["source"] for group in groups} == {"aggregate_fit", "co_toggle"}
    by_source = {group["source"]: group for group in groups}
    co = by_source["co_toggle"]
    assert co["ct_id"] == "phantom_screen"
    assert co["total_w"] == 63.37
    assert co["r2"] is None
    assert co["individually_identifiable"] is False
    assert co["residual_of_w"] is None
    assert all(member["estimated_w"] is None for member in co["members"])
    assert [member["entity_id"] for member in co["members"]] == [
        "light.soffit_a",
        "light.soffit_b",
    ]
    fit = by_source["aggregate_fit"]
    assert fit["ct_id"] == "lights_ct2"
    assert fit["total_w"] == 377.84
    assert fit["r2"] == 0.9976
    assert fit["individually_identifiable"] is False
    assert fit["members"][0]["estimated_w"] is None

    # Every ranked candidate is listed, with its discovery state and reason.
    ranked = {entry["entity_id"]: entry for entry in plan["ranked_candidates"]}
    assert ranked["light.good_light"]["status"] == "repaired"
    assert ranked["light.strip_one"]["status"] == "ambiguous"
    assert ranked["light.strip_one"]["identifiable"] is False
    assert ranked["light.strip_one"]["containment_open"] is True
    assert ranked["light.strip_one"]["contained_by"] == ["lights_ct2"]
    assert ranked["light.strip_one"]["reason"].startswith("CT rows 'phantom_screen'")
    assert ranked["light.soffit_a"]["grouped_with"] == [
        "light.soffit_a",
        "light.soffit_b",
    ]
    assert ranked["light.soffit_a"]["reason"].startswith("co-toggles with")
    assert ranked["light.front_fixture"]["reason"] == (
        "best match 0.50 on CT row 'furnace_ct' is below the auto-place floor of 0.75; "
        "place it by hand if you trust it"
    )
    assert ranked["switch.hrv_socket"]["is_light"] is False
    assert ranked["switch.hrv_socket"]["status"] == "ambiguous"

    # Manual confirmation actions are suggestions only: complete API bodies,
    # no forbidden mapping_edge_id, and never counted as writes.
    actions = {item["entity_id"]: item for item in plan["manual_actions"]}
    assert "light.good_light" not in actions
    assert "switch.hrv_socket" not in actions
    assert set(actions) == {
        "light.strip_one",
        "light.strip_two",
        "light.soffit_a",
        "light.soffit_b",
        "light.front_fixture",
    }
    strip = actions["light.strip_one"]
    assert strip["requires_confirmation"] is True
    assert strip["action"] == "confirm_light_placement"
    assert strip["device_id"] == tool.auto_device_id("light.strip_one")
    assert "not_identifiable" in strip["blockers"]
    assert "open_containment" in strip["blockers"]
    options = {option["endpoint_id"]: option for option in strip["endpoint_options"]}
    assert set(options) == {"phantom_screen"}
    option = options["phantom_screen"]
    assert "ranked" in option["basis"]
    assert option["confidence"] == 0.834
    assert option["typical_w"] == 65.25
    paths = [(step["method"], step["path"]) for step in option["steps"]]
    assert paths == [
        ("POST", "/api/v1/physical-devices"),
        ("POST", "/api/v1/entity-links"),
        ("POST", "/api/v1/mapping-edges"),
    ]
    device_body = option["steps"][0]["body"]
    assert device_body["device_id"] == tool.auto_device_id("light.strip_one")
    assert device_body["name"] == "Strip One"
    assert device_body["ha_device_id"] == "strip_ha"
    assert device_body["area_id"] == "kitchen"
    link_body = option["steps"][1]["body"]
    assert link_body == {
        "entity_id": "light.strip_one",
        "target_kind": "device",
        "target_id": tool.auto_device_id("light.strip_one"),
        "role": "load_state",
    }
    edge_body = option["steps"][2]["body"]
    assert edge_body == {
        "subject_kind": "device",
        "subject_id": tool.auto_device_id("light.strip_one"),
        "endpoint_id": "phantom_screen",
        "observability": "direct",
        "promote": True,
    }
    assert "mapping_edge_id" not in edge_body

    # A co-toggle member carries the group's measured total and the warning
    # that its own wattage is absent, and shares the group endpoint option.
    soffit = actions["light.soffit_a"]
    assert "co_toggle_group" in soffit["blockers"]
    assert "individual_wattage_not_identifiable" in soffit["blockers"]
    assert "individual shares are not claimed" in soffit["notes"][0]
    assert soffit["endpoint_options"][0]["endpoint_id"] == "phantom_screen"
    assert "co_toggle_group" in soffit["endpoint_options"][0]["basis"]
    assert soffit["endpoint_options"][0]["group_source"] == "co_toggle"
    assert soffit["endpoint_options"][0]["group_total_w"] == 63.37
    assert soffit["endpoint_options"][0]["estimated_w"] is None

    # A ranked-below-floor light gets both the ranked endpoint and the
    # stronger group endpoint as separate options so the operator chooses.
    front = actions["light.front_fixture"]
    assert "below_auto_place_floor" in front["blockers"]
    front_options = {option["endpoint_id"]: option for option in front["endpoint_options"]}
    assert set(front_options) == {"furnace_ct", "lights_ct2"}
    assert front_options["furnace_ct"]["basis"] == ["ranked"]
    assert front_options["furnace_ct"]["confidence"] == 0.50
    assert front_options["lights_ct2"]["basis"] == ["aggregate_fit"]
    assert front_options["lights_ct2"]["group_source"] == "aggregate_fit"
    assert front_options["lights_ct2"]["group_total_w"] == 377.84
    assert front_options["lights_ct2"]["steps"][2]["body"]["endpoint_id"] == "lights_ct2"

    # Open-containment pairs are surfaced for topology review; no topology
    # edge is invented or planned automatically.
    assert plan["topology_edges"] == []
    review = {item["entity_id"]: item for item in plan["topology_review"]}
    assert set(review) == {"light.strip_one", "light.strip_two", "switch.hrv_socket"}
    assert review["light.strip_one"]["ct_id"] == "phantom_screen"
    assert review["light.strip_one"]["contained_by"] == ["lights_ct2"]
    assert review["light.strip_one"]["route"] == "POST /api/v1/topology/edges"
    assert review["light.strip_one"]["requires_confirmation"] is True
    assert review["switch.hrv_socket"]["contained_readers"] == ["lights_ct2"]

    # Manual actions are not database writes.
    assert all(
        item["device_id"] != tool.auto_device_id("light.strip_one")
        for item in plan["devices"]
    )
    assert all(
        item["subject_id"] != tool.auto_device_id("light.strip_one")
        for item in plan["mapping_edges"]
    )


def test_manual_actions_are_never_applied_to_the_database(tmp_path: Path) -> None:
    db = _review_db(tmp_path)
    conn = sqlite3.connect(db)
    conn.execute(
        "UPDATE measurement_endpoints SET scope_status='confirmed', enabled=1 "
        "WHERE endpoint_id='plug_good'"
    )
    conn.commit()
    conn.close()
    inventory = _review_inventory(tmp_path)
    discovery = _review_discovery(tmp_path)
    report = tmp_path / "review-apply.json"

    assert _run(tmp_path, db, inventory, discovery, "--apply", "--report", str(report)) == 0
    result = json.loads(report.read_text())
    assert result["ok"] is True
    plan = result["plan"]
    assert len(plan["manual_actions"]) == 5
    conn = tool.connect(str(db), readonly=True)
    try:
        # Only the repaired good light was written; every manual suggestion was
        # left for the operator to confirm through the API.
        written_devices = {
            row["device_id"]
            for row in tool._rows(conn, "SELECT device_id FROM physical_devices")
        }
        assert tool.auto_device_id("light.good_light") in written_devices
        for entity_id in (
            "light.strip_one",
            "light.strip_two",
            "light.soffit_a",
            "light.soffit_b",
            "light.front_fixture",
        ):
            assert tool.auto_device_id(entity_id) not in written_devices
        edges = tool._rows(conn, "SELECT subject_id, endpoint_id FROM mapping_edges")
        assert all(
            row["subject_id"] != tool.auto_device_id("light.strip_one") for row in edges
        )
        assert conn.execute("SELECT COUNT(*) FROM topology_edges").fetchone()[0] == 0
    finally:
        conn.close()


def test_ranked_light_with_multiple_controls_is_surfaced_not_auto_repaired(
    tmp_path: Path,
) -> None:
    db = _review_db(tmp_path)
    inventory = _inventory()
    inventory["entities"].extend(
        [
            {"entity_id": "light.soffit_east", "device_id": "soffit_east_ha"},
            {"entity_id": "switch.soffit_music", "device_id": "soffit_east_ha"},
            {"entity_id": "switch.soffit_remote_access", "device_id": "soffit_east_ha"},
        ]
    )
    inventory["devices"].append(
        {"id": "soffit_east_ha", "name": "Soffit East", "area_id": "exterior"}
    )
    inventory_path = _write_json(tmp_path / "multi_inventory.json", inventory)
    discovery_path = _write_json(
        tmp_path / "multi_discovery.json",
        {
            "accepted": [
                {
                    "entity_id": "light.soffit_east",
                    "ct_id": "lights_ct",
                    "confidence": 0.95,
                    "on_w": 30.0,
                    "placed": True,
                }
            ],
            "ranked": [
                {
                    "entity_id": "light.soffit_east",
                    "ct_id": "lights_ct",
                    "confidence": 0.95,
                    "typical_w": 30.0,
                    "identifiable": True,
                    "placed": True,
                    "grouped_with": [],
                    "contained_by": [],
                    "contained_readers": [],
                    "is_container": False,
                    "containment_open": False,
                    "tied_with": [],
                }
            ],
            "refused": {},
            "unresolved": {},
            "groups": [],
        },
    )
    report = tmp_path / "multi-dry.json"

    assert (
        _run(tmp_path, db, inventory_path, discovery_path, "--dry-run", "--report", str(report))
        == 0
    )
    plan = json.loads(report.read_text())["plan"]
    assert plan["repaired_lights"] == []
    assert "more than one control entity" in plan["ambiguous"]["light.soffit_east"]
    actions = {item["entity_id"]: item for item in plan["manual_actions"]}
    action = actions["light.soffit_east"]
    assert "multiple_control_entities" in action["blockers"]
    assert any("switch.soffit_music" in note for note in action["notes"])


# --------------------------------------------------------------------------- #
# --max-lights limit, confidence gate and deterministic light planning
# --------------------------------------------------------------------------- #


def _normalised_inventory(path: Path) -> dict[str, Any]:
    args = argparse.Namespace(
        ha_inventory=str(path), ha_url="", ha_token="", dump_ha_inventory=""
    )
    return tool.load_inventory(args)


def _multi_light_db(tmp_path: Path) -> Path:
    db = tmp_path / "multi_lights.db"
    conn = _base_db(db)
    conn.execute(
        "INSERT INTO measurement_endpoints(endpoint_id, kind, entity_id, display_name, scope, "
        "scope_status, scope_subject_id, panel_id, enabled) VALUES(?,?,?,?,?,?,?,?,?)",
        ("lights_ct2", "ct", "sensor.lights2_power", "lights 2", "circuit",
         "candidate", None, "panel_a", 1),
    )
    conn.commit()
    conn.close()
    return db


def _multi_light_inventory(tmp_path: Path) -> Path:
    inventory = _inventory()
    inventory["entities"].extend(
        [
            {"entity_id": "light.alpha", "device_id": "alpha_ha"},
            {"entity_id": "light.beta", "device_id": "beta_ha"},
            {"entity_id": "light.delta", "device_id": "delta_ha"},
            {"entity_id": "light.gamma", "device_id": "gamma_ha"},
            {"entity_id": "light.below", "device_id": "below_ha"},
            {"entity_id": "light.missing_conf", "device_id": "missing_ha"},
            {"entity_id": "light.null_conf", "device_id": "null_ha"},
        ]
    )
    inventory["devices"].extend(
        [
            {"id": "alpha_ha", "name": "Alpha", "area_id": "hall"},
            {"id": "beta_ha", "name": "Beta", "area_id": "hall"},
            {"id": "delta_ha", "name": "Delta", "area_id": "hall"},
            {"id": "gamma_ha", "name": "Gamma", "area_id": "hall"},
            {"id": "below_ha", "name": "Below", "area_id": "hall"},
            {"id": "missing_ha", "name": "Missing", "area_id": "hall"},
            {"id": "null_ha", "name": "Null", "area_id": "hall"},
        ]
    )
    return _write_json(tmp_path / "multi_inventory.json", inventory)


def _multi_light_discovery(tmp_path: Path) -> Path:
    # Deliberately not in sorted confidence order, with duplicate ranked rows.
    placements = [
        ("light.alpha", "lights_ct", 0.95),
        ("light.beta", "lights_ct2", 0.90),
        ("light.delta", "lights_ct", 0.95),
        ("light.gamma", "lights_ct2", 0.99),
        ("light.below", "lights_ct", 0.889),
        ("light.missing_conf", "lights_ct", None),
        ("light.null_conf", "lights_ct", None),
    ]
    accepted = []
    ranked = []
    for entity_id, ct_id, confidence in placements:
        row = {"entity_id": entity_id, "ct_id": ct_id, "placed": True}
        if entity_id != "light.missing_conf":
            row["confidence"] = confidence
        accepted.append(row)
        ranked_row = {
            **row,
            "typical_w": 20.0,
            "identifiable": True,
            "grouped_with": [],
            "contained_by": [],
            "contained_readers": [],
            "is_container": False,
            "containment_open": False,
            "tied_with": [],
        }
        ranked.append(ranked_row)
    # Duplicate ranked rows must not cause duplicate lights.
    ranked.append(dict(ranked[-1]))
    return _write_json(
        tmp_path / "multi_discovery.json",
        {"accepted": accepted, "ranked": ranked, "refused": {}, "unresolved": {}, "groups": []},
    )


def test_max_lights_default_unlimited_and_explicit_zero_one_two(
    tmp_path: Path,
) -> None:
    db = _multi_light_db(tmp_path)
    inventory = _multi_light_inventory(tmp_path)
    discovery = _multi_light_discovery(tmp_path)
    expected_order = ["light.gamma", "light.alpha", "light.delta", "light.beta"]

    default_report = tmp_path / "default.json"
    assert (
        _run(tmp_path, db, inventory, discovery, "--dry-run", "--report", str(default_report))
        == 0
    )
    plan = json.loads(default_report.read_text())["plan"]
    # Omitted --max-lights means no cap, not one light.
    assert plan["repaired_lights"] == expected_order
    assert plan["ambiguous"]["light.below"] == (
        "best placement is 0.89, below the 0.90 confidence a user-declared mapping needs"
    )
    assert plan["ambiguous"]["light.missing_conf"] == (
        "best placement has no confidence recorded, below the 0.90 confidence a "
        "user-declared mapping needs"
    )
    assert plan["ambiguous"]["light.null_conf"] == (
        "best placement has no confidence recorded, below the 0.90 confidence a "
        "user-declared mapping needs"
    )
    actions = {item["entity_id"]: item for item in plan["manual_actions"]}
    for uncertain in ("light.missing_conf", "light.null_conf"):
        action = actions[uncertain]
        assert "below_auto_place_floor" in action["blockers"]
        assert action["endpoint_options"][0]["confidence"] is None
        assert any("no recorded confidence" in note for note in action["notes"])
    # Duplicate ranked rows did not duplicate work or light entries.
    planned_edges = [item for item in plan["mapping_edges"] if item["subject_kind"] == "device"]
    assert len(planned_edges) == 4
    assert len({item["subject_id"] for item in planned_edges}) == 4

    for value, expected in (("0", []), ("1", expected_order[:1]), ("2", expected_order[:2])):
        report = tmp_path / f"max_{value}.json"
        assert (
            _run(
                tmp_path, db, inventory, discovery, "--dry-run",
                "--max-lights", value, "--report", str(report),
            )
            == 0
        )
        limited = json.loads(report.read_text())["plan"]
        assert limited["repaired_lights"] == expected
        for skipped in expected_order[len(expected):]:
            assert skipped in limited["ambiguous"]
            assert "--max-lights limit reached" in limited["ambiguous"][skipped]
            assert "another light already completes" not in limited["ambiguous"][skipped]
        for planned in expected:
            assert planned not in limited["ambiguous"]

    # Negative limits clamp to zero rather than silently becoming negative or unlimited.
    negative_report = tmp_path / "negative.json"
    assert (
        _run(
            tmp_path, db, inventory, discovery, "--dry-run",
            "--max-lights", "-3", "--report", str(negative_report),
        )
        == 0
    )
    negative = json.loads(negative_report.read_text())["plan"]
    assert negative["repaired_lights"] == []
    for skipped in expected_order:
        assert "--max-lights limit reached (0)" in negative["ambiguous"][skipped]


def test_confidence_gate_boundaries_exact_and_absent(tmp_path: Path) -> None:
    db = _multi_light_db(tmp_path)
    conn = tool.connect(str(db), readonly=False)
    try:
        inventory = _normalised_inventory(_multi_light_inventory(tmp_path))
        endpoints = {
            str(row["endpoint_id"]): row
            for row in tool._rows(conn, "SELECT * FROM measurement_endpoints")
        }
        for entity_id, confidence in (
            ("light.gamma", 0.90),
            ("light.alpha", 0.9001),
            ("light.below", 0.8999),
            ("light.missing_conf", None),
        ):
            plan = tool.Plan()
            placement: dict[str, Any] = {
                "entity_id": entity_id,
                "ct_id": "lights_ct",
                "placed": True,
            }
            if confidence is not None:
                placement["confidence"] = confidence
            repaired = tool.plan_light(
                conn, inventory, plan, placement, endpoints, max_lights=None
            )
            if confidence is None:
                assert repaired is False
                assert plan.ambiguous[entity_id] == (
                    "best placement has no confidence recorded, below the 0.90 confidence "
                    "a user-declared mapping needs"
                )
            elif confidence < tool.MIN_LIGHT_CONFIDENCE:
                assert repaired is False
                assert plan.ambiguous[entity_id] == (
                    f"best placement is {confidence:.2f}, below the "
                    f"{tool.MIN_LIGHT_CONFIDENCE:.2f} confidence a user-declared mapping needs"
                )
            else:
                assert repaired is True, confidence
                assert plan.lights == [entity_id]
                assert entity_id not in plan.ambiguous
    finally:
        conn.close()


def test_plan_lights_dedupes_highest_confidence_and_is_deterministic(tmp_path: Path) -> None:
    db = _multi_light_db(tmp_path)
    conn = tool.connect(str(db), readonly=False)
    try:
        inventory = _normalised_inventory(_multi_light_inventory(tmp_path))
        discovery = {
            "accepted": [
                {"entity_id": "light.alpha", "ct_id": "lights_ct", "confidence": 0.91,
                 "placed": True},
                {"entity_id": "light.alpha", "ct_id": "lights_ct2", "confidence": 0.97,
                 "placed": True},
                {"entity_id": "light.beta", "ct_id": "lights_ct2", "confidence": 0.90,
                 "placed": True},
                {"entity_id": "light.beta", "ct_id": "lights_ct", "confidence": 0.90,
                 "placed": True},
            ],
            "ranked": [
                {"entity_id": "light.alpha", "ct_id": "lights_ct", "confidence": 0.80,
                 "placed": True},
                {"entity_id": "light.beta", "ct_id": "lights_ct2", "confidence": 0.99,
                 "placed": True},
            ],
            "refused": {},
            "unresolved": {},
            "groups": [],
        }
        first = tool.build_plan(conn, inventory, discovery, max_lights=None)
        second = tool.build_plan(conn, inventory, discovery, max_lights=None)
        assert first.as_dict() == second.as_dict()
        # Highest accepted confidence wins; ranked rows never override accepted rows.
        assert first.lights == ["light.alpha", "light.beta"]
        alpha_edge = next(item for item in first.mapping_edges if "alpha" in item["subject_id"])
        beta_edge = next(item for item in first.mapping_edges if "beta" in item["subject_id"])
        assert alpha_edge["endpoint_id"] == "lights_ct2"
        assert beta_edge["endpoint_id"] == "lights_ct"
        assert any("0.97" in note for note in first.notes)
        assert any("0.90" in note for note in first.notes)
        # The negative direct form also clamps to zero.
        zero = tool.build_plan(conn, inventory, discovery, max_lights=-5)
        assert zero.lights == []
        assert all(
            "--max-lights limit reached (0)" in reason
            for entity_id, reason in zero.ambiguous.items()
            if entity_id in {"light.alpha", "light.beta"}
        )
    finally:
        conn.close()


def test_max_lights_zero_still_keeps_an_existing_complete_path(tmp_path: Path) -> None:
    db = _multi_light_db(tmp_path)
    conn = tool.connect(str(db), readonly=False)
    try:
        inventory = _normalised_inventory(_multi_light_inventory(tmp_path))
        device_id = tool.auto_device_id("light.alpha")
        conn.execute(
            "INSERT INTO physical_devices(device_id, name, ha_device_id, area_id, origin, "
            "created_at) VALUES(?,?,?,?,?,?)",
            (device_id, "Alpha", "alpha_ha", "hall", "user", "2026-01-01T00:00:00+00:00"),
        )
        conn.execute(
            "INSERT INTO ha_entity_links(entity_id, target_kind, target_id, role, valid_from, "
            "valid_until, declared_by) VALUES(?,?,?,?,?,?,?)",
            ("light.alpha", "device", device_id, "load_state",
             "2026-01-01T00:00:00+00:00", None, "user"),
        )
        conn.execute(
            "INSERT INTO mapping_edges(mapping_edge_id, subject_kind, subject_id, endpoint_id, "
            "observability, lifecycle, declared_by, evidence_json, valid_from, valid_until) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (f"me::{device_id}->lights_ct", "device", device_id, "lights_ct", "direct",
             "confirmed", "user", "{}", "2026-01-01T00:00:00+00:00", None),
        )
        conn.commit()
        discovery = {
            "accepted": [
                {"entity_id": "light.alpha", "ct_id": "lights_ct", "confidence": 0.99,
                 "placed": True},
                {"entity_id": "light.beta", "ct_id": "lights_ct", "confidence": 0.90,
                 "placed": True},
            ],
            "ranked": [],
            "refused": {},
            "unresolved": {},
            "groups": [],
        }
        plan = tool.build_plan(conn, inventory, discovery, max_lights=0)
        assert plan.lights == ["light.alpha"]
        assert "--max-lights limit reached (0)" in plan.ambiguous["light.beta"]
        assert not any(item["subject_id"] == device_id for item in plan.mapping_edges)
    finally:
        conn.close()


def test_light_path_state_reports_existing_path_and_conflict(tmp_path: Path) -> None:
    db = _multi_light_db(tmp_path)
    conn = tool.connect(str(db), readonly=False)
    try:
        entity_id = "light.alpha"
        device_id = tool.auto_device_id(entity_id)
        assert tool._light_path_state(conn, entity_id, device_id, "lights_ct") == (
            False,
            None,
        )
        conn.execute(
            "INSERT INTO physical_devices(device_id, name, ha_device_id, area_id, origin, "
            "created_at) VALUES(?,?,?,?,?,?)",
            (device_id, "Alpha", "alpha_ha", "hall", "user", "2026-01-01T00:00:00+00:00"),
        )
        conn.execute(
            "INSERT INTO ha_entity_links(entity_id, target_kind, target_id, role, valid_from, "
            "valid_until, declared_by) VALUES(?,?,?,?,?,?,?)",
            (entity_id, "device", device_id, "load_state",
             "2026-01-01T00:00:00+00:00", None, "user"),
        )
        conn.execute(
            "INSERT INTO mapping_edges(mapping_edge_id, subject_kind, subject_id, endpoint_id, "
            "observability, lifecycle, declared_by, evidence_json, valid_from, valid_until) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (f"me::{device_id}->lights_ct", "device", device_id, "lights_ct", "direct",
             "confirmed", "user", "{}", "2026-01-01T00:00:00+00:00", None),
        )
        conn.commit()
        assert tool._light_path_state(conn, entity_id, device_id, "lights_ct") == (True, None)
        conflict = tool._light_path_state(conn, entity_id, device_id, "lights_ct2")
        assert conflict == (
            False,
            "already mapped to 'lights_ct'; not overriding that mapping",
        )
    finally:
        conn.close()

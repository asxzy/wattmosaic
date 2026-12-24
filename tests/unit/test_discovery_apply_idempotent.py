"""Discovery apply is idempotent over its own prior auto-placement state.

A second ``apply=True`` used to leave the first run's auto-placement mapping
edges in force (they were merely dropped from the new version's id list while
remaining ``valid_until IS NULL``), rewrite canonical edge rows with
``INSERT OR REPLACE``, and append another open ``load_state`` link with a fresh
``valid_from`` every time.  On the live install that produced 13 orphan auto
edges, 3 subjects with two in-force edges, and 12 duplicate open discovery
links.  These tests pin the append-only replacement rule: prior auto state is
retired (never deleted), user/non-auto state is preserved, a conflicting
non-auto edge wins, and a re-run creates no duplicate open links or in-force
edges.
"""

from __future__ import annotations

import asyncio
import sqlite3
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from wattmosaic_engine.config.settings import EngineConfig
from wattmosaic_engine.contracts import (
    EdgeEvidence,
    EdgeLifecycleV3,
    HaEntity,
    HaEntityLink,
    HaEntityRole,
    MappingEdge,
    Observability,
)
from wattmosaic_engine.devices.service import DeviceService
from wattmosaic_engine.disaggregation.auto_placement import auto_device_id
from wattmosaic_engine.main import EngineCore
from wattmosaic_engine.storage.database import Database

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_discover_placements as helpers  # noqa: E402
from test_repair_live_attribution import _load_tool  # noqa: E402

tool = _load_tool()

NOW = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)


def _core(
    tmp_path: Path,
    *,
    auto_placement: bool = True,
    payload: dict[str, list[dict]] | None = None,
    endpoints: list[Any] | None = None,
    states: list[dict[str, Any]] | None = None,
    fail_history: bool = False,
    wire: bool = True,
    clock: datetime | None = None,
) -> tuple[EngineCore, Database, helpers._FakeSource]:
    now = clock or NOW
    db = Database(tmp_path / "wm.db")
    config = EngineConfig(
        database_path=str(tmp_path / "wm.db"),
        ha_token="not-used",
        auto_placement=auto_placement,
    )
    core = EngineCore(config, db, clock=lambda: now)
    source = helpers._FakeSource(
        payload if payload is not None else helpers._history(now - timedelta(hours=4)),
        states=states,
        fail_history=fail_history,
    )
    core.hasource = source  # type: ignore[assignment]
    service = DeviceService(db)
    for endpoint in endpoints if endpoints is not None else helpers._endpoints():
        service.upsert_endpoint(endpoint)
    if wire:
        core._wire_v3_services()
    return core, db, source


def _in_force_mapping_edges(db: Database) -> list[dict[str, Any]]:
    return [
        row
        for row in db.repos.mapping.mapping_edges_all()
        if row.get("valid_until") is None
        and row.get("lifecycle") not in ("rejected", "retired")
    ]


def _open_links(db: Database) -> list[dict[str, Any]]:
    return [row for row in db.repos.entities.links() if row.get("valid_until") is None]


def _open_discovery_load_links(db: Database) -> list[dict[str, Any]]:
    return [
        row
        for row in _open_links(db)
        if row["declared_by"] == "discovery" and row["role"] == "load_state"
    ]


def _validate(db: Database) -> list[str]:
    conn = sqlite3.connect(db.path)
    conn.row_factory = sqlite3.Row
    try:
        return tool.validate(conn)
    finally:
        conn.close()


def test_repeated_apply_retires_old_auto_edges_and_reuses_discovery_links(
    tmp_path: Path,
) -> None:
    core, db, _ = _core(tmp_path)
    first = asyncio.run(core.discover_placements(lookback_hours=24, apply=True))
    assert first["applied"] is True
    first_version = first["mapping_version_id"]
    first_ids = {
        row["mapping_edge_id"]
        for row in db.repos.mapping.mapping_edges(first_version)
    }
    first_link_rows = db.repos.entities.links()
    assert len(first_link_rows) == 2

    second = asyncio.run(core.discover_placements(lookback_hours=24, apply=True))

    assert second["applied"] is True
    assert second.get("mapping_version_id") not in (None, first_version)
    # No duplicate device or open discovery link on a re-run.
    assert len(db.repos.entities.devices()) == 2
    assert len(db.repos.entities.links()) == 2
    assert len(_open_discovery_load_links(db)) == 2

    in_force = _in_force_mapping_edges(db)
    assert len(in_force) == 2
    assert {row["declared_by"] for row in in_force} == {"auto_placement"}
    assert {row["subject_id"] for row in in_force} == {
        auto_device_id("light.first"),
        auto_device_id("light.second"),
    }
    assert all(row["lifecycle"] == "candidate" for row in in_force)
    assert all(row["endpoint_id"] == "ct1" for row in in_force)

    # The first run's rows survive as retired history, clamped past valid_from.
    retired = [
        row
        for row in db.repos.mapping.mapping_edges_all()
        if row["lifecycle"] == "retired"
    ]
    assert len(retired) == 2
    assert {row["mapping_edge_id"] for row in retired} == first_ids
    for row in retired:
        assert row["valid_until"] is not None
        assert row["valid_until"] > row["valid_from"]

    # The new active version carries the new auto edges and nothing retired.
    active_id = core.version_service.mapping_version_id()
    active_ids = {
        row["mapping_edge_id"]
        for row in db.repos.mapping.mapping_edges(active_id)
    }
    assert active_ids == {row["mapping_edge_id"] for row in in_force}
    assert first_ids.isdisjoint(active_ids)

    # Historical versions and their digests are untouched; all versions validate.
    versions = db.repos.mapping.mapping_versions()
    assert [row["version_id"] for row in versions][:1] == ["map-1"]
    assert "map-2" in {row["version_id"] for row in versions}
    assert _validate(db) == []


def test_collision_free_suffix_and_historical_rows_are_never_overwritten(
    tmp_path: Path,
) -> None:
    core, db, _ = _core(tmp_path)
    asyncio.run(core.discover_placements(lookback_hours=24, apply=True))
    canonical = {
        row["mapping_edge_id"]
        for row in db.repos.mapping.mapping_edges_all()
    }
    snapshot = {
        row["mapping_edge_id"]: (
            row["valid_from"],
            row["evidence"],
            row["declared_by"],
            row["observability"],
        )
        for row in db.repos.mapping.mapping_edges_all()
    }
    versions_before = [
        (
            row["version_id"],
            row["parent_version_id"],
            row["mapping_edge_ids_json"],
            row["digest"],
        )
        for row in db.repos.mapping.mapping_versions()
    ]

    second = asyncio.run(core.discover_placements(lookback_hours=24, apply=True))
    all_ids = {row["mapping_edge_id"] for row in db.repos.mapping.mapping_edges_all()}

    # Canonical ids were occupied by history, so the new rows use -r2, never
    # rewriting the earlier row's evidence or validity.
    new_ids = {
        row["mapping_edge_id"]
        for row in db.repos.mapping.mapping_edges(second["mapping_version_id"])
    }
    assert new_ids.isdisjoint(canonical)
    assert all(edge_id.endswith("-r2") for edge_id in new_ids)
    assert canonical <= all_ids
    for edge_id, before in snapshot.items():
        row = next(
            item for item in db.repos.mapping.mapping_edges_all()
            if item["mapping_edge_id"] == edge_id
        )
        assert (
            row["valid_from"],
            row["evidence"],
            row["declared_by"],
            row["observability"],
        ) == before
        assert row["lifecycle"] == "retired"

    versions_after = db.repos.mapping.mapping_versions()
    assert [
        (
            row["version_id"],
            row["parent_version_id"],
            row["mapping_edge_ids_json"],
            row["digest"],
        )
        for row in versions_after[: len(versions_before)]
    ] == versions_before
    assert _validate(db) == []

    # A third apply moves to -r3 rather than colliding with -r2.
    third = asyncio.run(core.discover_placements(lookback_hours=24, apply=True))
    third_ids = {
        row["mapping_edge_id"]
        for row in db.repos.mapping.mapping_edges(third["mapping_version_id"])
    }
    assert all(edge_id.endswith("-r3") for edge_id in third_ids)
    assert _validate(db) == []


def test_user_mapping_edge_wins_and_auto_edge_for_the_same_subject_is_retired(
    tmp_path: Path,
) -> None:
    core, db, _ = _core(tmp_path)
    asyncio.run(core.discover_placements(lookback_hours=24, apply=True))
    versions = core.version_service
    active_id = versions.mapping_version_id()
    active_rows = db.repos.mapping.mapping_edges(active_id)

    subject = auto_device_id("light.first")
    user_edge = MappingEdge(
        mapping_edge_id=f"me::{subject}->ct1-r2",
        subject_kind="device",
        subject_id=subject,
        endpoint_id="ct1",
        observability=Observability.DIRECT,
        lifecycle=EdgeLifecycleV3.CONFIRMED,
        declared_by="user",
        evidence=EdgeEvidence(),
        valid_from=NOW - timedelta(minutes=1),
    )
    versions.declare_mapping_edge_row(user_edge)
    candidate = versions.propose_mapping_ids(
        [*[row["mapping_edge_id"] for row in active_rows], user_edge.mapping_edge_id],
        None,
    )
    versions.promote_mapping(candidate, "test user declaration")
    user_before = next(
        row
        for row in db.repos.mapping.mapping_edges_all()
        if row["mapping_edge_id"] == user_edge.mapping_edge_id
    )

    second = asyncio.run(core.discover_placements(lookback_hours=24, apply=True))

    # The user edge is preserved verbatim and remains in the active version.
    user_after = next(
        row
        for row in db.repos.mapping.mapping_edges_all()
        if row["mapping_edge_id"] == user_edge.mapping_edge_id
    )
    assert user_after == user_before
    active_ids = {
        row["mapping_edge_id"]
        for row in db.repos.mapping.mapping_edges(second["mapping_version_id"])
    }
    assert user_edge.mapping_edge_id in active_ids

    in_force = _in_force_mapping_edges(db)
    for_subject = [row for row in in_force if row["subject_id"] == subject]
    assert len(for_subject) == 1
    assert for_subject[0]["mapping_edge_id"] == user_edge.mapping_edge_id
    assert for_subject[0]["declared_by"] == "user"
    assert all(
        not (
            row["subject_id"] == subject
            and row["declared_by"] == "auto_placement"
            and row["valid_until"] is None
        )
        for row in db.repos.mapping.mapping_edges_all()
    )
    assert _validate(db) == []


def test_discovery_link_to_a_different_target_is_closed_append_only(
    tmp_path: Path,
) -> None:
    core, db, _ = _core(tmp_path)
    repo = db.repos.entities
    # A stale discovery load_state link to another auto device, plus duplicates
    # of one target, a discovery power_measurement link and a user link.
    other = "dev_auto_old_fixture"
    repo.upsert_device(
        {
            "device_id": other,
            "name": "Old fixture",
            "origin": "ha_device",
            "created_at": NOW - timedelta(days=2),
            "device_type": None,
            "load_shape": None,
            "sign_class": "consumer",
            "ha_device_id": None,
            "area_id": None,
            "retired_at": None,
            "metadata": {},
        }
    )
    stale = HaEntityLink(
        entity_id="light.first",
        target_kind="device",
        target_id=other,
        role=HaEntityRole.LOAD_STATE,
        valid_from=NOW - timedelta(hours=2),
        declared_by="discovery",
    )
    repo.add_entity_link(stale)
    duplicate_old = HaEntityLink(
        entity_id="light.second",
        target_kind="device",
        target_id=auto_device_id("light.second"),
        role=HaEntityRole.LOAD_STATE,
        valid_from=NOW - timedelta(hours=2),
        declared_by="discovery",
    )
    repo.add_entity_link(duplicate_old)
    duplicate_new = HaEntityLink(
        entity_id="light.second",
        target_kind="device",
        target_id=auto_device_id("light.second"),
        role=HaEntityRole.LOAD_STATE,
        valid_from=NOW - timedelta(hours=1),
        declared_by="discovery",
    )
    repo.add_entity_link(duplicate_new)
    power_link = HaEntityLink(
        entity_id="sensor.power_plug",
        target_kind="device",
        target_id=other,
        role=HaEntityRole.POWER_MEASUREMENT,
        valid_from=NOW - timedelta(hours=3),
        declared_by="discovery",
    )
    repo.add_entity_link(power_link)
    user_link = HaEntityLink(
        entity_id="switch.user_plug",
        target_kind="device",
        target_id=other,
        role=HaEntityRole.LOAD_STATE,
        valid_from=NOW - timedelta(hours=3),
        declared_by="user",
    )
    repo.add_entity_link(user_link)

    asyncio.run(core.discover_placements(lookback_hours=24, apply=True))

    rows = repo.links()
    stale_row = next(
        row for row in rows
        if row["entity_id"] == "light.first" and row["target_id"] == other
    )
    assert stale_row["valid_until"] is not None
    assert stale_row["valid_until"] > stale_row["valid_from"]
    # The superseding link starts at NOW; the closed row covers up to it.
    assert stale_row["valid_until"] >= _iso(NOW)

    # One open discovery load_state link per placed fixture, none to the old target.
    for entity_id in ("light.first", "light.second"):
        open_load = [
            row
            for row in rows
            if row["entity_id"] == entity_id
            and row["declared_by"] == "discovery"
            and row["role"] == "load_state"
            and row["valid_until"] is None
        ]
        assert len(open_load) == 1
        assert open_load[0]["target_id"] == auto_device_id(entity_id)
    assert len(_open_discovery_load_links(db)) == 2

    # The matching newest discovery link was reused, the older duplicate was
    # closed, and the power_measurement and user links are untouched and open.
    newer_row = next(
        row for row in rows
        if row["entity_id"] == "light.second"
        and row["valid_from"] == _iso(NOW - timedelta(hours=1))
    )
    assert newer_row["valid_until"] is None
    dup_row = next(
        row for row in rows
        if row["entity_id"] == "light.second"
        and row["valid_from"] == _iso(NOW - timedelta(hours=2))
    )
    assert dup_row["valid_until"] is not None
    assert dup_row["valid_until"] > dup_row["valid_from"]
    assert dup_row["valid_until"] == newer_row["valid_from"]
    power_after = next(
        row for row in rows
        if row["entity_id"] == "sensor.power_plug"
    )
    assert power_after["valid_until"] is None
    assert power_after["valid_from"] == power_link.valid_from.isoformat()
    user_after = next(
        row for row in rows
        if row["entity_id"] == "switch.user_plug"
    )
    assert user_after["valid_until"] is None
    assert user_after["target_id"] == other
    assert _validate(db) == []


def test_same_clock_replay_does_not_lose_a_new_link(tmp_path: Path) -> None:
    core, db, _ = _core(tmp_path)
    repo = db.repos.entities
    # A historical closed row occupies the exact key + valid_from a new link
    # would use at this frozen clock; INSERT OR IGNORE would otherwise drop it.
    repo.upsert_ha_entity(
        HaEntity(
            entity_id="light.first",
            domain="light",
            first_seen=NOW - timedelta(days=2),
            last_seen=NOW - timedelta(days=2),
        )
    )
    closed = HaEntityLink(
        entity_id="light.first",
        target_kind="device",
        target_id=auto_device_id("light.first"),
        role=HaEntityRole.LOAD_STATE,
        valid_from=NOW,
        valid_until=NOW + timedelta(seconds=1),
        declared_by="discovery",
    )
    repo.add_entity_link(closed)

    asyncio.run(core.discover_placements(lookback_hours=24, apply=True))

    open_links = [
        row for row in repo.links()
        if row["entity_id"] == "light.first" and row["valid_until"] is None
    ]
    assert len(open_links) == 1
    assert open_links[0]["valid_from"] > _iso(NOW)
    assert open_links[0]["target_id"] == auto_device_id("light.first")
    assert _validate(db) == []


def test_early_return_with_apply_retires_prior_auto_state(tmp_path: Path) -> None:
    core, db, source = _core(tmp_path)
    asyncio.run(core.discover_placements(lookback_hours=24, apply=True))
    assert len(_in_force_mapping_edges(db)) == 2
    assert len(_open_discovery_load_links(db)) == 2

    # An empty recorder still honours apply=True by withdrawing old auto state.
    source.payload = {}
    result = asyncio.run(core.discover_placements(lookback_hours=24, apply=True))

    assert result["applied"] is False
    assert result["skipped"].get("reason") == "no recorded history"
    assert _in_force_mapping_edges(db) == []
    assert _open_discovery_load_links(db) == []
    retired = [
        row
        for row in db.repos.mapping.mapping_edges_all()
        if row["declared_by"] == "auto_placement"
    ]
    assert len(retired) == 2
    assert all(row["lifecycle"] == "retired" for row in retired)
    assert all(
        row["valid_until"] is not None and row["valid_until"] > row["valid_from"]
        for row in retired
    )
    # Non-discovery links (none here) are not invented; validation stays clean.
    assert _validate(db) == []


def test_failed_history_and_no_candidate_short_circuits_also_retire(tmp_path: Path) -> None:
    core, db, source = _core(tmp_path)
    asyncio.run(core.discover_placements(lookback_hours=24, apply=True))

    source.fail_history = True
    failed = asyncio.run(core.discover_placements(lookback_hours=24, apply=True))
    assert failed["skipped"].get("reason") == "history query did not complete"
    assert _in_force_mapping_edges(db) == []
    assert _open_discovery_load_links(db) == []
    assert _validate(db) == []

    # A fresh core whose state is later emptied by "no candidate entities".
    (tmp_path / "two").mkdir()
    core2, db2, source2 = _core(tmp_path / "two")
    asyncio.run(core2.discover_placements(lookback_hours=24, apply=True))
    source2._states = [
        {"entity_id": "climate.hallway", "state": "heat", "attributes": {}}
    ]
    empty = asyncio.run(core2.discover_placements(lookback_hours=24, apply=True))
    assert empty["skipped"].get("reason") == "no branch CT rows or no candidate state entities"
    assert _in_force_mapping_edges(db2) == []
    assert _open_discovery_load_links(db2) == []
    assert _validate(db2) == []


def test_empty_plan_with_apply_retires_prior_auto_state(tmp_path: Path) -> None:
    core, db, _ = _core(tmp_path)
    asyncio.run(core.discover_placements(lookback_hours=24, apply=True))
    # Re-declare the circuit as a non-lighting row: the class guard refuses both
    # lights, so the plan is empty while analysis still ran.
    service = DeviceService(db)
    ct1 = next(e for e in service.list_endpoints() if e.endpoint_id == "ct1")
    service.upsert_endpoint(ct1.model_copy(update={"display_name": "kitchen plug"}))

    result = asyncio.run(core.discover_placements(lookback_hours=24, apply=True))

    assert result["accepted"] == []
    assert result["applied"] is False
    assert _in_force_mapping_edges(db) == []
    assert _open_discovery_load_links(db) == []
    assert _validate(db) == []


def test_no_endpoints_with_apply_retires_mapping_edges(tmp_path: Path) -> None:
    core, db, _ = _core(tmp_path)
    asyncio.run(core.discover_placements(lookback_hours=24, apply=True))
    # Clear the endpoints only after seeding (child revisions and mapping-edge
    # references included); this pins that the no-endpoint early return still
    # withdraws old auto edges and links.
    conn = db._conn
    conn.execute("DELETE FROM mapping_edges")
    conn.execute("DELETE FROM matrix_cells")
    conn.execute("DELETE FROM endpoint_config_revisions")
    conn.execute("DELETE FROM measurement_endpoints")

    result = asyncio.run(core.discover_placements(lookback_hours=24, apply=True))

    assert result["ok"] is False
    assert result["detail"] == "no measurement endpoints to place devices on"
    assert _in_force_mapping_edges(db) == []
    assert _open_discovery_load_links(db) == []


def test_non_applying_or_disabled_runs_leave_existing_auto_state_alone(
    tmp_path: Path,
) -> None:
    core, db, source = _core(tmp_path)
    asyncio.run(core.discover_placements(lookback_hours=24, apply=True))
    edges_before = db.repos.mapping.mapping_edges_all()
    links_before = db.repos.entities.links()
    versions_before = db.repos.mapping.mapping_versions()
    devices_before = db.repos.entities.devices()

    # apply=False and apply=None write nothing even on a no-history return.
    source.payload = {}
    asyncio.run(core.discover_placements(lookback_hours=24, apply=False))
    asyncio.run(core.discover_placements(lookback_hours=24, apply=None))
    assert db.repos.mapping.mapping_edges_all() == edges_before
    assert db.repos.entities.links() == links_before
    assert db.repos.mapping.mapping_versions() == versions_before
    assert db.repos.entities.devices() == devices_before

    # apply=True with the stored opt-in off is refused and writes nothing.
    source.payload = helpers._history(NOW - timedelta(hours=4))
    core.config.auto_placement = False
    result = asyncio.run(core.discover_placements(lookback_hours=24, apply=True))
    assert result["applied"] is False
    assert "disabled" in result["detail"]
    assert db.repos.mapping.mapping_edges_all() == edges_before
    assert db.repos.entities.links() == links_before
    assert db.repos.mapping.mapping_versions() == versions_before
    assert db.repos.entities.devices() == devices_before
    assert _validate(db) == []


def test_absent_version_service_is_tolerated_without_mapping_writes(
    tmp_path: Path,
) -> None:
    core, db, _ = _core(tmp_path, wire=False)
    assert core.version_service is None

    first = asyncio.run(core.discover_placements(lookback_hours=24, apply=True))
    second = asyncio.run(core.discover_placements(lookback_hours=24, apply=True))

    assert first["applied"] is True and second["applied"] is True
    assert "mapping_version_id" not in first
    assert "mapping_version_id" not in second
    assert db.repos.mapping.mapping_edges_all() == []
    assert len(db.repos.entities.devices()) == 2
    assert len(_open_discovery_load_links(db)) == 2


def test_version_service_retires_only_auto_edges_and_clamps_valid_until(
    tmp_path: Path,
) -> None:
    core, db, _ = _core(tmp_path)
    versions = core.version_service
    future = NOW + timedelta(hours=5)
    auto_edge = MappingEdge(
        mapping_edge_id="me::dev_auto_clock->ct1",
        subject_kind="device",
        subject_id="dev_auto_clock",
        endpoint_id="ct1",
        observability=Observability.INFERRED,
        lifecycle=EdgeLifecycleV3.CANDIDATE,
        declared_by="auto_placement",
        evidence=EdgeEvidence(),
        valid_from=future,
    )
    user_edge = MappingEdge(
        mapping_edge_id="me::dev_user_clock->ct1",
        subject_kind="device",
        subject_id="dev_user_clock",
        endpoint_id="ct1",
        observability=Observability.DIRECT,
        lifecycle=EdgeLifecycleV3.CONFIRMED,
        declared_by="user",
        evidence=EdgeEvidence(),
        valid_from=future,
    )
    versions.declare_mapping_edge_row(auto_edge)
    versions.declare_mapping_edge_row(user_edge)

    retired = versions.retire_auto_placement_mapping_edges(at=NOW)

    assert retired == [auto_edge.mapping_edge_id]
    rows = {
        row["mapping_edge_id"]: row
        for row in db.repos.mapping.mapping_edges_all()
    }
    assert rows[auto_edge.mapping_edge_id]["lifecycle"] == "retired"
    assert rows[auto_edge.mapping_edge_id]["valid_until"] == _iso(
        future + timedelta(microseconds=1)
    )
    assert rows[user_edge.mapping_edge_id]["lifecycle"] == "confirmed"
    assert rows[user_edge.mapping_edge_id]["valid_until"] is None
    # Re-running finds nothing left to retire.
    assert versions.retire_auto_placement_mapping_edges(at=NOW) == []


def _iso(value: datetime) -> str:
    return value.isoformat()

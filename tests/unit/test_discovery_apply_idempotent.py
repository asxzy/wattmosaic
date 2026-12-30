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
import copy
import sqlite3
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from wattmosaic_engine.config.settings import EngineConfig
from wattmosaic_engine.contracts import (
    Bounds,
    CellVisual,
    ConfidenceVectorV3,
    DeviceEstimate,
    EdgeEvidence,
    EdgeLifecycleV3,
    EstimateStatus,
    EventGroupStatus,
    HaEntity,
    HaEntityLink,
    HaEntityRole,
    IdentifiabilityStatus,
    InferenceMethod,
    JointInferenceResult,
    MappingEdge,
    MappingStatus,
    Observability,
    VersionTriple,
)
from wattmosaic_engine.devices.service import DeviceService
from wattmosaic_engine.disaggregation.auto_placement import (
    Placement,
    PlacementPlan,
    auto_device_id,
)
from wattmosaic_engine.electrical.operator import build_observation_operator, clear_operator_cache
from wattmosaic_engine.main import EngineCore
from wattmosaic_engine.mapping import materialise_cells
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


def test_user_mapping_edge_survives_a_later_plan_change_and_is_never_retired(
    tmp_path: Path,
) -> None:
    core, db, _ = _core(tmp_path)
    versions = core.version_service
    subject = auto_device_id("light.first")
    other = auto_device_id("light.second")
    user_edge = MappingEdge(
        mapping_edge_id=f"me::{subject}->ct1-user",
        subject_kind="device",
        subject_id=subject,
        endpoint_id="ct1",
        observability=Observability.DIRECT,
        lifecycle=EdgeLifecycleV3.CONFIRMED,
        declared_by="user",
        evidence=EdgeEvidence(),
        valid_from=NOW - timedelta(hours=1),
    )
    versions.declare_mapping_edge_row(user_edge)
    plan = PlacementPlan(
        accepted=(
            Placement(
                device_id=subject,
                entity_id="light.first",
                reader_id="ct1",
                on_w=19.57,
            ),
            Placement(
                device_id=other,
                entity_id="light.second",
                reader_id="ct1",
                on_w=13.39,
            ),
        )
    )
    v1 = versions.propose_mapping_ids([user_edge.mapping_edge_id], None)
    versions.promote_mapping(v1, "test user declaration")
    active = core._apply_auto_placement_mapping(versions, plan, at=NOW)
    assert active is not None
    moved = PlacementPlan(
        accepted=(
            Placement(
                device_id=other,
                entity_id="light.second",
                reader_id="ct1",
                on_w=13.39,
            ),
        )
    )
    later = NOW + timedelta(hours=1)
    v3 = core._apply_auto_placement_mapping(versions, moved, at=later)
    assert v3 is None  # light.second is already in place; only non-auto state remains
    rows = {row["mapping_edge_id"]: row for row in db.repos.mapping.mapping_edges_all()}
    assert rows[user_edge.mapping_edge_id]["lifecycle"] == "confirmed"
    assert rows[user_edge.mapping_edge_id]["valid_until"] is None
    active_ids = {
        row["mapping_edge_id"]
        for row in db.repos.mapping.mapping_edges(versions.mapping_version_id())
    }
    assert user_edge.mapping_edge_id in active_ids
    assert all(
        not (
            row["subject_id"] == subject
            and row["declared_by"] == "auto_placement"
            and row["valid_until"] is None
        )
        for row in db.repos.mapping.mapping_edges_all()
    )


def test_applying_the_same_plan_twice_at_the_same_or_a_later_clock_is_a_noop(
    tmp_path: Path,
) -> None:
    core, db, _ = _core(tmp_path)
    plan = PlacementPlan(
        accepted=(
            Placement(
                device_id=auto_device_id("light.first"),
                entity_id="light.first",
                reader_id="ct1",
                on_w=19.57,
            ),
            Placement(
                device_id=auto_device_id("light.second"),
                entity_id="light.second",
                reader_id="ct1",
                on_w=13.39,
            ),
        )
    )
    versions = core.version_service
    first = core._apply_auto_placement_mapping(versions, plan, at=NOW)
    assert first is not None
    assert core._apply_auto_placement_mapping(versions, plan, at=NOW) is None
    assert core._apply_auto_placement_mapping(
        versions, plan, at=NOW + timedelta(hours=3)
    ) is None
    rows = db.repos.mapping.mapping_edges_all()
    assert all(row["valid_from"] == NOW.isoformat() for row in rows)
    assert len(db.repos.mapping.mapping_versions()) == 2  # map-1 + first apply


def _system_event_count(db: Database) -> int:
    row = db._conn.execute("SELECT COUNT(*) FROM system_events").fetchone()
    return int(row[0])


def test_repeated_apply_is_a_true_noop_and_reuses_discovery_links(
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
    first_links = db.repos.entities.links()
    assert len(first_links) == 2
    versions_before = db.repos.mapping.mapping_versions()
    edges_before = db.repos.mapping.mapping_edges_all()
    events_before = _system_event_count(db)
    promotion_before = copy.deepcopy(core.last_promotion)
    submitted_before = core.background_executor.submitted
    listeners_before = list(core.version_service._listeners)

    second = asyncio.run(core.discover_placements(lookback_hours=24, apply=True))

    assert second["applied"] is True
    assert "mapping_version_id" not in second
    # No duplicate device, link, version or mapping row on an unchanged re-run.
    assert len(db.repos.entities.devices()) == 2
    assert db.repos.entities.links() == first_links
    assert len(_open_discovery_load_links(db)) == 2
    assert db.repos.mapping.mapping_versions() == versions_before
    assert db.repos.mapping.mapping_edges_all() == edges_before
    assert _system_event_count(db) == events_before
    assert core.last_promotion == promotion_before
    assert core.background_executor.submitted == submitted_before
    assert core.version_service._listeners == listeners_before

    in_force = _in_force_mapping_edges(db)
    assert {row["mapping_edge_id"] for row in in_force} == first_ids
    assert {row["declared_by"] for row in in_force} == {"auto_placement"}
    assert {row["subject_id"] for row in in_force} == {
        auto_device_id("light.first"),
        auto_device_id("light.second"),
    }
    assert all(row["lifecycle"] == "candidate" for row in in_force)
    assert all(row["endpoint_id"] == "ct1" for row in in_force)
    assert [
        row for row in db.repos.mapping.mapping_edges_all() if row["lifecycle"] == "retired"
    ] == []
    active_id = core.version_service.mapping_version_id()
    assert active_id == first_version
    assert _validate(db) == []


def test_collision_free_suffix_and_historical_rows_are_never_overwritten(
    tmp_path: Path,
) -> None:
    core, db, source = _core(tmp_path)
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

    # Shrink the plan so light.first is dropped: only its auto row is retired.
    source._states = [
        {"entity_id": "light.second", "state": "off", "attributes": {}}
    ]
    shrunk = asyncio.run(core.discover_placements(lookback_hours=24, apply=True))
    assert shrunk["applied"] is True
    assert shrunk.get("mapping_version_id") not in (None, "map-2")
    dropped = [
        row
        for row in db.repos.mapping.mapping_edges_all()
        if row["subject_id"] == auto_device_id("light.first")
    ]
    assert len(dropped) == 1
    assert dropped[0]["lifecycle"] == "retired"
    assert dropped[0]["valid_until"] > dropped[0]["valid_from"]

    # Re-adding the same subject and reader must not rewrite the retired
    # canonical row; it allocates the next free suffix (-r2).
    source._states = None  # restore the default two-light snapshot
    source._states = [
        {"entity_id": "light.first", "state": "off", "attributes": {}},
        {"entity_id": "light.second", "state": "off", "attributes": {}},
    ]
    second = asyncio.run(core.discover_placements(lookback_hours=24, apply=True))
    assert second["applied"] is True
    active_ids = {
        row["mapping_edge_id"]
        for row in db.repos.mapping.mapping_edges(second["mapping_version_id"])
    }
    first_ids = {edge_id for edge_id in active_ids if auto_device_id("light.first") in edge_id}
    assert len(first_ids) == 1
    assert next(iter(first_ids)).endswith("-r2")
    canonical_first = f"me::{auto_device_id('light.first')}->ct1"
    canonical_second = f"me::{auto_device_id('light.second')}->ct1"
    assert canonical_first not in active_ids
    assert canonical_second in active_ids
    all_ids = {row["mapping_edge_id"] for row in db.repos.mapping.mapping_edges_all()}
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
        assert row["lifecycle"] == ("candidate" if edge_id == canonical_second else "retired")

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

    # Drop and re-add once more: the next free suffix is -r3, never a rewrite.
    source._states = [
        {"entity_id": "light.second", "state": "off", "attributes": {}}
    ]
    asyncio.run(core.discover_placements(lookback_hours=24, apply=True))
    source._states = [
        {"entity_id": "light.first", "state": "off", "attributes": {}},
        {"entity_id": "light.second", "state": "off", "attributes": {}},
    ]
    third = asyncio.run(core.discover_placements(lookback_hours=24, apply=True))
    third_first_ids = {
        row["mapping_edge_id"]
        for row in db.repos.mapping.mapping_edges(third["mapping_version_id"])
        if auto_device_id("light.first") in row["mapping_edge_id"]
    }
    assert len(third_first_ids) == 1
    assert next(iter(third_first_ids)).endswith("-r3")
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


def test_selective_retirement_honours_ids_and_ignores_non_auto_or_closed(
    tmp_path: Path,
) -> None:
    core, db, _ = _core(tmp_path)
    versions = core.version_service
    first = MappingEdge(
        mapping_edge_id="me::dev_a->ct1",
        subject_kind="device",
        subject_id="dev_a",
        endpoint_id="ct1",
        observability=Observability.INFERRED,
        lifecycle=EdgeLifecycleV3.CANDIDATE,
        declared_by="auto_placement",
        evidence=EdgeEvidence(),
        valid_from=NOW - timedelta(hours=1),
    )
    second = first.model_copy(
        update={"mapping_edge_id": "me::dev_b->ct1", "subject_id": "dev_b"}
    )
    user = first.model_copy(
        update={
            "mapping_edge_id": "me::dev_u->ct1",
            "subject_id": "dev_u",
            "declared_by": "user",
            "lifecycle": EdgeLifecycleV3.CONFIRMED,
        }
    )
    for edge in (first, second, user):
        versions.declare_mapping_edge_row(edge)

    assert versions.retire_auto_placement_mapping_edges(at=NOW, ids=[]) == []
    retired = versions.retire_auto_placement_mapping_edges(
        at=NOW,
        ids=[first.mapping_edge_id, "me::dev_unknown->ct1", user.mapping_edge_id],
    )
    assert retired == [first.mapping_edge_id]
    rows = {row["mapping_edge_id"]: row for row in db.repos.mapping.mapping_edges_all()}
    assert rows[first.mapping_edge_id]["lifecycle"] == "retired"
    assert rows[first.mapping_edge_id]["valid_until"] > rows[first.mapping_edge_id]["valid_from"]
    assert rows[second.mapping_edge_id]["lifecycle"] == "candidate"
    assert rows[user.mapping_edge_id]["lifecycle"] == "confirmed"
    assert rows[user.mapping_edge_id]["valid_until"] is None
    # Retiring an already-closed row or a non-auto row is ignored.
    assert versions.retire_auto_placement_mapping_edges(
        at=NOW, ids=[first.mapping_edge_id, user.mapping_edge_id]
    ) == []


def test_changed_ct_retires_only_that_auto_row_and_keeps_the_other_in_place(
    tmp_path: Path,
) -> None:
    core, db, _ = _core(tmp_path)
    # Add a second branch endpoint so the moved row is a valid target.
    service = DeviceService(db)
    base = next(e for e in service.list_endpoints() if e.endpoint_id == "ct1")
    service.upsert_endpoint(
        base.model_copy(update={"endpoint_id": "ct2", "entity_id": "sensor.ct2_power"})
    )
    versions = core.version_service
    first_plan = PlacementPlan(
        accepted=(
            Placement(
                device_id=auto_device_id("light.first"),
                entity_id="light.first",
                reader_id="ct1",
                on_w=19.57,
            ),
            Placement(
                device_id=auto_device_id("light.second"),
                entity_id="light.second",
                reader_id="ct1",
                on_w=13.39,
            ),
        )
    )
    v1 = core._apply_auto_placement_mapping(versions, first_plan, at=NOW)
    assert v1 is not None
    before = {
        row["mapping_edge_id"]: row
        for row in db.repos.mapping.mapping_edges_all()
        if row["declared_by"] == "auto_placement"
    }
    second_first = auto_device_id("light.first")
    first_id = next(k for k in before if second_first in k)
    second_id = next(k for k in before if auto_device_id("light.second") in k)

    moved_plan = PlacementPlan(
        accepted=(
            Placement(
                device_id=auto_device_id("light.first"),
                entity_id="light.first",
                reader_id="ct2",
                on_w=19.57,
            ),
            Placement(
                device_id=auto_device_id("light.second"),
                entity_id="light.second",
                reader_id="ct1",
                on_w=13.39,
            ),
        )
    )
    later = NOW + timedelta(hours=1)
    v2 = core._apply_auto_placement_mapping(versions, moved_plan, at=later)
    assert v2 is not None and v2 != v1
    rows = {row["mapping_edge_id"]: row for row in db.repos.mapping.mapping_edges_all()}
    assert rows[first_id]["lifecycle"] == "retired"
    assert rows[first_id]["valid_until"] == later.isoformat()
    assert rows[second_id] == before[second_id]
    active = {
        row["mapping_edge_id"]: row
        for row in db.repos.mapping.mapping_edges(v2)
    }
    assert len(active) == 2
    assert second_id in active
    moved = next(row for row in active.values() if row["subject_id"] == second_first)
    assert moved["endpoint_id"] == "ct2"
    assert moved["mapping_edge_id"] != first_id
    assert moved["valid_from"] == later.isoformat()
    assert moved["valid_until"] is None
    # Applying the moved plan again at the same or a later clock is a no-op.
    versions_before = db.repos.mapping.mapping_versions()
    edges_before = db.repos.mapping.mapping_edges_all()
    assert core._apply_auto_placement_mapping(versions, moved_plan, at=later) is None
    assert core._apply_auto_placement_mapping(
        versions, moved_plan, at=later + timedelta(hours=1)
    ) is None
    assert db.repos.mapping.mapping_versions() == versions_before
    assert db.repos.mapping.mapping_edges_all() == edges_before


def test_shrinking_plan_closes_dropped_discovery_link_only_and_keeps_power_and_user(
    tmp_path: Path,
) -> None:
    core, db, source = _core(tmp_path)
    asyncio.run(core.discover_placements(lookback_hours=24, apply=True))
    repo = db.repos.entities
    other = "dev_other_fixture"
    repo.upsert_device(
        {
            "device_id": other,
            "name": "Other",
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
    power_link = HaEntityLink(
        entity_id="light.first",
        target_kind="device",
        target_id=other,
        role=HaEntityRole.POWER_MEASUREMENT,
        valid_from=NOW - timedelta(hours=3),
        declared_by="discovery",
    )
    user_link = HaEntityLink(
        entity_id="switch.user_plug",
        target_kind="device",
        target_id=other,
        role=HaEntityRole.LOAD_STATE,
        valid_from=NOW - timedelta(hours=3),
        declared_by="user",
    )
    repo.add_entity_link(power_link)
    repo.add_entity_link(user_link)

    source._states = [
        {"entity_id": "light.second", "state": "off", "attributes": {}}
    ]
    later = NOW + timedelta(minutes=30)
    core._clock = lambda: later
    result = asyncio.run(core.discover_placements(lookback_hours=24, apply=True))
    assert result["applied"] is True
    assert result.get("mapping_version_id") is not None

    rows = repo.links()
    first_discovery = [
        row
        for row in rows
        if row["entity_id"] == "light.first"
        and row["declared_by"] == "discovery"
        and row["role"] == "load_state"
    ]
    assert len(first_discovery) == 1
    assert first_discovery[0]["valid_until"] is not None
    assert first_discovery[0]["valid_until"] > first_discovery[0]["valid_from"]
    # Non-discovery and discovery power_measurement links are untouched.
    user_after = next(
        row for row in rows if row["entity_id"] == "switch.user_plug" and row["declared_by"] == "user"
    )
    assert user_after["valid_until"] is None
    assert user_after["target_id"] == other
    power_after = next(
        row
        for row in rows
        if row["entity_id"] == "light.first" and row["role"] == "power_measurement"
    )
    assert power_after["valid_until"] is None
    # The surviving fixture keeps its one open discovery link and active edge.
    second_open = [
        row
        for row in rows
        if row["entity_id"] == "light.second"
        and row["declared_by"] == "discovery"
        and row["role"] == "load_state"
        and row["valid_until"] is None
    ]
    assert len(second_open) == 1
    in_force = _in_force_mapping_edges(db)
    assert {row["subject_id"] for row in in_force} == {auto_device_id("light.second")}
    assert _validate(db) == []


def test_applied_auto_edges_are_active_candidate_edges_with_provisional_cells(
    tmp_path: Path,
) -> None:
    core, db, _ = _core(tmp_path)
    asyncio.run(core.discover_placements(lookback_hours=24, apply=True))
    active_id = core.version_service.mapping_version_id()
    view = core.version_service.mapping_view(active_id)
    subject = auto_device_id("light.first")
    assert view.most_specific_reader(("device", subject)) == "ct1"
    assert view.edge_lifecycle(("device", subject)) == EdgeLifecycleV3.CANDIDATE
    edges = list(view.edges())
    assert {edge.subject_id for edge in edges} == {
        auto_device_id("light.first"),
        auto_device_id("light.second"),
    }
    assert all(edge.declared_by == "auto_placement" for edge in edges)
    assert all(edge.lifecycle == EdgeLifecycleV3.CANDIDATE for edge in edges)

    from tests.support.fakes import FakeTopology

    clear_operator_cache()
    topology = FakeTopology.from_tree({"main": {"ct1": {}}})
    operator = build_observation_operator(
        topology,
        view,
        None,
        ["main", "ct1"],
        [("device", subject)],
        NOW,
    )
    vt = VersionTriple(
        topology_version_id="topo-1", mapping_version_id=active_id, model_set_id="mset-live"
    )
    estimate = DeviceEstimate(
        subject_kind="device",
        subject_id=subject,
        point_w=45.0,
        bounds=Bounds(lower_w=0.0, upper_w=None),
        status=EstimateStatus.ESTIMATED,
        identifiability=IdentifiabilityStatus.IDENTIFIABLE,
        method=InferenceMethod.JOINT_DELTA,
        confidence=ConfidenceVectorV3(),
        source_reader_ids=["ct1"],
        evidence_refs=[],
        versions=vt,
        updated_at=NOW,
    )
    result = JointInferenceResult(
        result_id="test-result",
        status=EventGroupStatus.CONFIRMED,
        device_estimates=[estimate],
        group_estimates=[],
        unknown_estimates=[],
        candidates=[],
        matches={},
        residual_w_by_reader={},
        versions=vt,
        computed_at=NOW,
    )
    cells, _, _ = materialise_cells(operator, result, view, {}, None)
    cell = next(c for c in cells if c.row_id == subject and c.reader_id == "ct1")
    assert cell.mapping.mapping_status != MappingStatus.CONFIRMED
    assert cell.mapping.observability != Observability.DIRECT
    # dev.46: confirmed numeric estimates are published on their source-reader
    # cell even under a candidate mapping; the mapping block stays provisional.
    assert cell.power.estimated_power_w == 45.0
    assert cell.visual in (CellVisual.PROVISIONAL, CellVisual.UNKNOWN)


def _iso(value: datetime) -> str:
    return value.isoformat()

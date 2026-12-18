"""Storage semantics for declarative entity writes (Track 2).

The write routes rely on three repository guarantees that ``upsert_*`` alone did
not provide:

* ``insert_device`` never replaces an existing ``physical_devices`` row (a
  declaration replay must not clobber another writer's fields);
* ``add_entity_link`` reports whether it wrote a row, so replay detection is not
  left to SQLite's silent ``INSERT OR IGNORE``;
* ``close_entity_links`` supersedes a conflicting open link append-only (sets
  ``valid_until``; never deletes) and drops the ``links_for_entity`` memo.

``open_entity_links`` is the un-memoised read used by the declaration service.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from wattmosaic_engine.contracts import (
    HaEntityLink,
    HaEntityRole,
    PhysicalDevice,
)
from wattmosaic_engine.storage.database import Database

T0 = datetime(2026, 1, 2, 3, 4, tzinfo=UTC)


def _at(seconds: int) -> datetime:
    return T0 + timedelta(seconds=seconds)


def _device(device_id: str = "pd_test", **overrides: Any) -> PhysicalDevice:
    values: dict[str, Any] = {
        "device_id": device_id,
        "name": "Test appliance",
        "device_type": "washer",
        "load_shape": "fixed",
        "sign_class": "consumer",
        "origin": "user",
        "created_at": T0,
    }
    values.update(overrides)
    return PhysicalDevice(**values)


def _link(
    *,
    entity_id: str = "switch.washer",
    target_kind: str = "device",
    target_id: str = "pd_test",
    role: HaEntityRole | str = HaEntityRole.LOAD_STATE,
    valid_from: datetime = T0,
    valid_until: datetime | None = None,
    declared_by: str = "user",
) -> HaEntityLink:
    return HaEntityLink(
        entity_id=entity_id,
        target_kind=target_kind,
        target_id=target_id,
        role=role,
        valid_from=valid_from,
        valid_until=valid_until,
        declared_by=declared_by,
    )


# --------------------------------------------------------------------------- #
# physical devices
# --------------------------------------------------------------------------- #


def test_insert_device_writes_new_row_and_reports_it(tmp_path: Any) -> None:
    db = Database(tmp_path / "devices.db")
    entities = db.repos.entities
    assert entities.insert_device(_device()) is True
    row = entities.get_device("pd_test")
    assert row is not None
    assert row["name"] == "Test appliance"
    assert row["origin"] == "user"
    assert row["load_shape"] == "fixed"
    assert row["metadata_json"] == "{}"


def test_insert_device_is_non_destructive_on_replay(tmp_path: Any) -> None:
    db = Database(tmp_path / "devices.db")
    entities = db.repos.entities
    assert entities.insert_device(_device()) is True
    # A second declaration under the same id must not replace the stored row.
    assert entities.insert_device(_device(name="Overwritten", origin="migration")) is False
    row = entities.get_device("pd_test")
    assert row is not None
    assert row["name"] == "Test appliance"
    assert row["origin"] == "user"


def test_upsert_device_replacement_semantics_are_preserved(tmp_path: Any) -> None:
    db = Database(tmp_path / "devices.db")
    entities = db.repos.entities
    entities.insert_device(_device())
    entities.upsert_device(_device(name="Refreshed", origin="migration"))
    row = entities.get_device("pd_test")
    assert row is not None
    assert row["name"] == "Refreshed"
    assert row["origin"] == "migration"


# --------------------------------------------------------------------------- #
# entity links
# --------------------------------------------------------------------------- #


def test_add_entity_link_reports_insert_then_replay(tmp_path: Any) -> None:
    db = Database(tmp_path / "links.db")
    entities = db.repos.entities
    assert entities.add_entity_link(_link()) is True
    assert entities.add_entity_link(_link()) is False
    rows = entities.open_entity_links("switch.washer")
    assert len(rows) == 1
    assert rows[0]["role"] == "load_state"


def test_open_entity_links_excludes_closed_and_lists_all_open(tmp_path: Any) -> None:
    db = Database(tmp_path / "links.db")
    entities = db.repos.entities
    entities.add_entity_link(_link(target_id="pd_a", valid_from=_at(0), valid_until=_at(10)))
    entities.add_entity_link(_link(target_id="pd_b", valid_from=_at(0)))
    entities.add_entity_link(_link(target_id="pd_a", role=HaEntityRole.POWER_MEASUREMENT, valid_from=_at(20)))
    rows = entities.open_entity_links("switch.washer")
    assert {(row["target_id"], row["role"]) for row in rows} == {
        ("pd_b", "load_state"),
        ("pd_a", "power_measurement"),
    }


def test_close_entity_links_supersedes_differing_role_append_only(tmp_path: Any) -> None:
    db = Database(tmp_path / "links.db")
    entities = db.repos.entities
    entities.add_entity_link(_link(role=HaEntityRole.UNKNOWN, valid_from=_at(0)))
    closed = entities.close_entity_links(
        "switch.washer",
        target_kind="device",
        target_id="pd_test",
        keep_role="load_state",
        at=_at(30),
    )
    assert len(closed) == 1
    assert closed[0]["role"] == "unknown"
    assert closed[0]["valid_until"] == "2026-01-02T03:04:30+00:00"
    # History is retained: the old row still exists with valid_until set.
    all_rows = entities.links()
    assert len(all_rows) == 1
    assert all_rows[0]["valid_until"] == "2026-01-02T03:04:30+00:00"
    # And it is gone from the open set and from the time-filtered lookup.
    assert entities.open_entity_links("switch.washer") == []
    assert entities.links_for_entity("switch.washer", _at(30)) == []


def test_close_entity_links_keeps_same_role(tmp_path: Any) -> None:
    db = Database(tmp_path / "links.db")
    entities = db.repos.entities
    entities.add_entity_link(_link(role=HaEntityRole.LOAD_STATE, valid_from=_at(0)))
    closed = entities.close_entity_links(
        "switch.washer",
        target_kind="device",
        target_id="pd_test",
        keep_role="load_state",
        at=_at(30),
    )
    assert closed == []
    assert len(entities.open_entity_links("switch.washer")) == 1


def test_close_entity_links_same_instant_closes_one_microsecond_later(tmp_path: Any) -> None:
    db = Database(tmp_path / "links.db")
    entities = db.repos.entities
    entities.add_entity_link(_link(role=HaEntityRole.UNKNOWN, valid_from=_at(0)))
    entities.close_entity_links(
        "switch.washer",
        target_kind="device",
        target_id="pd_test",
        keep_role="load_state",
        at=_at(0),
    )
    rows = entities.links()
    assert rows[0]["valid_until"] == "2026-01-02T03:04:00.000001+00:00"


def test_close_entity_links_invalidates_links_memo(tmp_path: Any) -> None:
    db = Database(tmp_path / "links.db")
    entities = db.repos.entities
    entities.add_entity_link(_link(role=HaEntityRole.UNKNOWN, valid_from=_at(0)))
    assert [row["target_id"] for row in entities.links_for_entity("switch.washer", _at(10))] == [
        "pd_test"
    ]
    entities.close_entity_links(
        "switch.washer",
        target_kind="device",
        target_id="pd_test",
        keep_role="load_state",
        at=_at(20),
    )
    assert entities.links_for_entity("switch.washer", _at(30)) == [], (
        "closing a link must drop the links memo immediately"
    )

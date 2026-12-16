"""Wave 2 regression: entity and evidence read-path memos.

Three reads dominated the measured peak run, all of them plain lookups of rows
nothing rewrites:

* ``EntitiesRepository.links_for_entity`` 214 592 calls (2.06 s) -- once per HA
  sub-event of every group's input bundle, thousands of them identical;
* ``EntitiesRepository.endpoint_revision_at`` 6 000 calls (1.40 s) -- once per
  P1 reading, i.e. every sample of every reader;
* ``EvidenceRepository._evidence_columns`` -- ``PRAGMA table_info`` on every
  window upsert.

The memos added for them must be invisible apart from the reads they save, so
these tests assert both halves: the read stops hitting storage, *and* every
write that changes the answer is observed immediately.  The repositories live
in ``Repositories._cache`` and survive ``Database.reset()``, so a reset must
also drop them -- otherwise a reset install would serve links and revisions
from a database that no longer exists.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from wattmosaic_engine.contracts import (
    EndpointConfigRevision,
    HaEntity,
    HaEntityLink,
    HaEntityRole,
    MeasurementEndpoint,
)
from wattmosaic_engine.storage.database import Database

T0 = datetime(2026, 1, 1, tzinfo=UTC)


def _at(seconds: int) -> datetime:
    return T0 + timedelta(seconds=seconds)


class CountingCursor:
    """A cursor proxy that counts ``execute`` calls matching a fragment."""

    def __init__(self, cursor: Any, log: list[str]) -> None:
        self._cursor = cursor
        self._log = log

    def execute(self, sql: str, *args: Any, **kwargs: Any) -> Any:
        self._log.append(sql)
        return self._cursor.execute(sql, *args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._cursor, name)


class CountingConn:
    """A connection proxy so a test can assert "no query ran"."""

    def __init__(self, conn: Any, log: list[str]) -> None:
        self._conn = conn
        self._log = log

    def execute(self, sql: str, *args: Any, **kwargs: Any) -> Any:
        self._log.append(sql)
        return CountingCursor(self._conn.execute(sql, *args, **kwargs), self._log)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._conn, name)


def _count_reads(db: Database, *fragments: str) -> list[str]:
    """Replace the pool's connections with counting proxies; return the log.

    Every connection the pool hands out (or the shared one, for ``:memory:``)
    is wrapped, so any SQL the repository issues is recorded.
    """
    log: list[str] = []
    db._conn = CountingConn(db._conn, log)  # type: ignore[assignment]
    return log


def _hits(log: list[str], fragment: str) -> int:
    return sum(1 for sql in log if fragment in sql)


@pytest.fixture()
def db(tmp_path: Any) -> Database:
    database = Database(tmp_path / "entities.db")
    entities = database.repos.entities
    entities.upsert_ha_entity(HaEntity(entity_id="light.a", domain="light", first_seen=_at(0), last_seen=_at(0)))
    entities.add_entity_link(
        HaEntityLink(
            entity_id="light.a",
            target_kind="device",
            target_id="dev-1",
            role=HaEntityRole.LOAD_STATE,
            declared_by="user",
            valid_from=_at(0),
        )
    )
    return database


# --------------------------------------------------------------------------- #
# links_for_entity
# --------------------------------------------------------------------------- #


def test_links_for_entity_is_memoised(db: Database) -> None:
    """The second identical lookup must not touch storage."""
    entities = db.repos.entities
    assert [link["target_id"] for link in entities.links_for_entity("light.a", _at(10))] == ["dev-1"]

    log = _count_reads(db)
    for _ in range(100):
        assert [link["target_id"] for link in entities.links_for_entity("light.a", _at(10))] == ["dev-1"]
    assert _hits(log, "ha_entity_links") == 0, "a repeated link lookup must not query"


def test_links_for_entity_filters_each_instant_correctly(db: Database) -> None:
    """The memo caches the history, so a *different* instant must still filter."""
    entities = db.repos.entities
    # A second link that starts later, and one that has already ended.
    entities.add_entity_link(
        HaEntityLink(
            entity_id="light.a",
            target_kind="component",
            target_id="comp-1",
            role=HaEntityRole.LOAD_STATE,
            declared_by="user",
            valid_from=_at(100),
        )
    )
    entities.add_entity_link(
        HaEntityLink(
            entity_id="light.a",
            target_kind="device",
            target_id="dev-old",
            role=HaEntityRole.LOAD_STATE,
            declared_by="user",
            valid_from=_at(0),
            valid_until=_at(50),
        )
    )

    early = {link["target_id"] for link in entities.links_for_entity("light.a", _at(10))}
    assert early == {"dev-1", "dev-old"}
    middle = {link["target_id"] for link in entities.links_for_entity("light.a", _at(60))}
    assert middle == {"dev-1"}, "an ended link must not be served at a later instant"
    late = {link["target_id"] for link in entities.links_for_entity("light.a", _at(200))}
    assert late == {"dev-1", "comp-1"}

    # And the answers do not drift when repeated out of order.
    assert {link["target_id"] for link in entities.links_for_entity("light.a", _at(10))} == early
    assert {link["target_id"] for link in entities.links_for_entity("light.a", _at(60))} == middle


def test_links_for_entity_without_an_instant_returns_every_link(db: Database) -> None:
    """``at=None`` is the whole history, unfiltered."""
    entities = db.repos.entities
    entities.add_entity_link(
        HaEntityLink(
            entity_id="light.a",
            target_kind="device",
            target_id="dev-old",
            role=HaEntityRole.LOAD_STATE,
            declared_by="user",
            valid_from=_at(0),
            valid_until=_at(50),
        )
    )
    assert {link["target_id"] for link in entities.links_for_entity("light.a")} == {"dev-1", "dev-old"}


def test_a_new_link_is_visible_immediately(db: Database) -> None:
    """``add_entity_link`` must drop the memo it invalidates."""
    entities = db.repos.entities
    assert {link["target_id"] for link in entities.links_for_entity("light.a", _at(10))} == {"dev-1"}

    entities.add_entity_link(
        HaEntityLink(
            entity_id="light.a",
            target_kind="device",
            target_id="dev-2",
            role=HaEntityRole.LOAD_STATE,
            declared_by="user",
            valid_from=_at(0),
        )
    )
    assert {link["target_id"] for link in entities.links_for_entity("light.a", _at(10))} == {
        "dev-1",
        "dev-2",
    }, "a new link must be visible without a restart"


def test_a_deleted_link_is_visible_immediately(db: Database) -> None:
    """``delete_entity_link`` must drop the memo too."""
    entities = db.repos.entities
    assert {link["target_id"] for link in entities.links_for_entity("light.a", _at(10))} == {"dev-1"}

    entities.delete_entity_link("light.a", "device", "dev-1", _at(0))
    assert entities.links_for_entity("light.a", _at(10)) == [], (
        "a deleted link must not be served from the memo"
    )


def test_links_are_ordered_as_before(db: Database) -> None:
    """The memo must preserve ``target_kind, target_id, valid_from`` ordering."""
    entities = db.repos.entities
    for kind, target in (
        ("device", "dev-z"),
        ("component", "comp-a"),
        ("device", "dev-a"),
    ):
        entities.add_entity_link(
            HaEntityLink(
                entity_id="light.a",
                target_kind=kind,
                target_id=target,
                role=HaEntityRole.LOAD_STATE,
                declared_by="user",
                valid_from=_at(0),
            )
        )
    keys = [
        (link["target_kind"], link["target_id"])
        for link in entities.links_for_entity("light.a", _at(10))
    ]
    assert keys == sorted(keys)


# --------------------------------------------------------------------------- #
# endpoint_revision_at
# --------------------------------------------------------------------------- #


def _seed_revisions(db: Database) -> None:
    entities = db.repos.entities
    # ``endpoint_config_revisions.endpoint_id`` references the endpoint row.
    entities.upsert_endpoint(
        MeasurementEndpoint(
            endpoint_id="ct_a",
            kind="ct",
            entity_id=None,
            display_name="Circuit A",
            scope="circuit",
            scope_status="candidate",
            enabled=True,
            created_at=_at(0),
        )
    )
    for revision, multiplier, start, end in (
        (1, 1.0, _at(0), _at(100)),
        (2, 2.5, _at(100), _at(300)),
    ):
        entities.append_endpoint_revision(
            EndpointConfigRevision(
                endpoint_id="ct_a",
                revision=revision,
                valid_from=start,
                valid_until=end,
                phase="l1",
                polarity="normal",
                multiplier=multiplier,
                calibration_version=f"cal@{revision}",
                measurement_type="instantaneous",
                declared_by="user",
            )
        )


def test_endpoint_revision_at_is_memoised(db: Database) -> None:
    """Resolving the same (endpoint, instant) twice must not query again."""
    _seed_revisions(db)
    entities = db.repos.entities
    first = entities.endpoint_revision_at("ct_a", _at(50))
    assert first is not None and first["multiplier"] == 1.0

    log = _count_reads(db)
    for _ in range(100):
        row = entities.endpoint_revision_at("ct_a", _at(50))
        assert row is not None and row["multiplier"] == 1.0
    assert _hits(log, "endpoint_config_revisions") == 0, (
        "a repeated revision lookup must not query"
    )


def test_endpoint_revision_at_resolves_each_interval(db: Database) -> None:
    """The memo caches the history; it must still pick the right interval."""
    _seed_revisions(db)
    entities = db.repos.entities
    assert entities.endpoint_revision_at("ct_a", _at(50))["multiplier"] == 1.0  # type: ignore[index]
    assert entities.endpoint_revision_at("ct_a", _at(150))["multiplier"] == 2.5  # type: ignore[index]
    # Boundary: valid_until is exclusive, so the second revision wins at 100.
    assert entities.endpoint_revision_at("ct_a", _at(100))["revision"] == 2  # type: ignore[index]
    # Interleaved repeats stay correct.
    assert entities.endpoint_revision_at("ct_a", _at(50))["multiplier"] == 1.0  # type: ignore[index]


def test_endpoint_revision_at_is_none_before_the_first_revision(db: Database) -> None:
    _seed_revisions(db)
    entities = db.repos.entities
    assert entities.endpoint_revision_at("ct_a", _at(-10)) is None
    # And a known-absent answer is memoised without becoming a fabricated row.
    log = _count_reads(db)
    for _ in range(20):
        assert entities.endpoint_revision_at("ct_a", _at(-10)) is None
    assert _hits(log, "endpoint_config_revisions") == 0


def test_a_new_revision_is_visible_immediately(db: Database) -> None:
    """``append_endpoint_revision`` must drop the revision memo."""
    _seed_revisions(db)
    entities = db.repos.entities
    # With no revision covering this instant the answer is honestly None ...
    assert entities.endpoint_revision_at("ct_a", _at(500)) is None
    # ... and an appended open-ended revision must cover it right away.
    entities.append_endpoint_revision(
        EndpointConfigRevision(
            endpoint_id="ct_a",
            revision=3,
            valid_from=_at(400),
            valid_until=None,
            phase="l1",
            polarity="inverted",
            multiplier=3.0,
            calibration_version="cal@3",
            measurement_type="instantaneous",
            declared_by="user",
        )
    )
    row = entities.endpoint_revision_at("ct_a", _at(500))
    assert row is not None and row["multiplier"] == 3.0, (
        "an appended revision must not be hidden by the memo"
    )


def test_returned_revisions_are_copies(db: Database) -> None:
    """A caller mutating the returned row must not poison the memo."""
    _seed_revisions(db)
    entities = db.repos.entities
    first = entities.endpoint_revision_at("ct_a", _at(50))
    assert first is not None
    first["multiplier"] = 999.0
    again = entities.endpoint_revision_at("ct_a", _at(50))
    assert again is not None and again["multiplier"] == 1.0


def test_reset_drops_the_entity_memos(tmp_path: Any) -> None:
    """A reset replaces the database under this repository object.

    ``Repositories._cache`` keeps the repository instances across
    ``Database.reset()``, so a memo built from the old file would keep serving
    links and revisions for rows that no longer exist.
    """
    database = Database(tmp_path / "reset.db")
    entities = database.repos.entities
    entities.upsert_ha_entity(HaEntity(entity_id="light.a", domain="light", first_seen=_at(0), last_seen=_at(0)))
    entities.add_entity_link(
        HaEntityLink(
            entity_id="light.a",
            target_kind="device",
            target_id="dev-1",
            role=HaEntityRole.LOAD_STATE,
            declared_by="user",
            valid_from=_at(0),
        )
    )
    assert entities.links_for_entity("light.a", _at(10)) != []

    database.reset()
    # The same repository object now reads an empty database.
    assert database.repos.entities is entities, "repositories survive a reset"
    assert entities.links_for_entity("light.a", _at(10)) == [], (
        "a reset must drop the link memo"
    )


# --------------------------------------------------------------------------- #
# EvidenceRepository._evidence_columns
# --------------------------------------------------------------------------- #


def test_evidence_columns_are_read_once(tmp_path: Any) -> None:
    """``PRAGMA table_info`` must not run on every window write.

    ``upsert_evidence`` called it per row, and Z8 revises one row per
    post-sample, so a busy reader paid a schema walk on every window write.
    The result is a property of the schema, so it is read once per schema and
    reset generation.
    """
    database = Database(tmp_path / "evidence.db")
    repo = database.repos.evidence
    columns = repo._evidence_columns()
    assert "revision" in columns

    log = _count_reads(database)
    for _ in range(50):
        assert repo._evidence_columns() == columns
    assert _hits(log, "PRAGMA table_info") == 0, "the columns must be read once"


def test_evidence_columns_survive_a_reset(tmp_path: Any) -> None:
    """A reset re-migrates to the same schema, so the memo stays valid."""
    database = Database(tmp_path / "evidence-reset.db")
    repo = database.repos.evidence
    before = repo._evidence_columns()
    database.reset()
    after = repo._evidence_columns()
    assert after == before
    assert "revision" in after

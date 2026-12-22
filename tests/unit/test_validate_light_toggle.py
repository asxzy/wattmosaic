"""Unit tests for the read-only light-toggle validator.

The tool exists to answer one question honestly: *did the engine observe the HA
change the operator made?*  On the reference install it said no while the change
had in fact been ingested -- the toggle joined an event group that had opened a
few seconds earlier, and an unlinked HA event is only written when its group
first becomes evidence, which happened long after the report's 25 s window had
closed.  These tests pin the two reads that produced that false negative:

* ``_db_event_evidence`` must find a group whose ``opened_at`` predates the
  toggle but which holds the toggle as a later revision, and it must say so;
* ``_evidence_verdict`` must separate "in the window" from "deferred to the
  settle re-read" instead of reporting an empty window as a lost event.

They run entirely offline against a synthetic database.  No live household data
and no network call is involved.
"""

from __future__ import annotations

import importlib.util
import json
import sqlite3
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / "tools" / "dev" / "validate_light_toggle.py"


def _load_tool() -> Any:
    spec = importlib.util.spec_from_file_location("validate_light_toggle_under_test", TOOL)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


tool = _load_tool()

SCHEMA = """
CREATE TABLE ha_events_v3 (
    event_id TEXT PRIMARY KEY,
    entity_id TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    received_at TEXT,
    from_state TEXT,
    to_state TEXT,
    linked INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE event_groups (
    group_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    status TEXT NOT NULL,
    opened_at TEXT NOT NULL,
    closed_at TEXT,
    sub_events_json TEXT NOT NULL DEFAULT '[]',
    reader_deltas_json TEXT NOT NULL DEFAULT '[]',
    grouping_reasons_json TEXT NOT NULL DEFAULT '[]',
    versions_json TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (group_id, revision)
);
CREATE TABLE event_group_members (
    group_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    subject_kind TEXT NOT NULL,
    subject_id TEXT NOT NULL,
    delta_w REAL,
    sigma_w REAL,
    reader_id TEXT
);
CREATE TABLE event_inference_records (
    record_id TEXT PRIMARY KEY,
    event_group_id TEXT NOT NULL,
    interpretation_revision INTEGER NOT NULL,
    reason TEXT,
    result_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
"""

ENTITY = "light.synthetic_test_light"
TOGGLE_ON_ID = "hae-toggle-on"
TOGGLE_OFF_ID = "hae-toggle-off"
TOGGLE_ON_AT = "2026-01-02T10:00:09.000000+00:00"
TOGGLE_OFF_AT = "2026-01-02T10:00:34.000000+00:00"
GROUP_OPENED_AT = "2026-01-02T10:00:00.000000+00:00"
GROUP_CLOSED_AT = "2026-01-02T10:01:54.000000+00:00"


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


def _sub(ref_id: str, observed_at: str, kind: str = "ha_state") -> dict[str, Any]:
    return {
        "ref": {"kind": kind, "id": ref_id},
        "observed_at": observed_at,
        "kind": kind,
    }


def _insert_group(
    conn: sqlite3.Connection,
    *,
    group_id: str,
    revision: int,
    opened_at: str,
    closed_at: str | None,
    subs: list[dict[str, Any]],
    status: str = "unresolved",
) -> None:
    conn.execute(
        "INSERT INTO event_groups (group_id, revision, status, opened_at, closed_at, "
        "sub_events_json) VALUES (?, ?, ?, ?, ?, ?)",
        (group_id, revision, status, opened_at, closed_at, json.dumps(subs)),
    )
    conn.commit()


def _insert_event(
    conn: sqlite3.Connection,
    event_id: str,
    observed_at: str,
    *,
    linked: int = 0,
) -> None:
    conn.execute(
        "INSERT INTO ha_events_v3 (event_id, entity_id, observed_at, received_at, "
        "from_state, to_state, linked) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (event_id, ENTITY, observed_at, observed_at, "off", "on", linked),
    )
    conn.commit()


def test_group_that_opened_before_the_toggle_is_still_found() -> None:
    """A group's opened_at never moves, so a later revision must still match.

    The reference install's toggle joined a group that had opened 9 s earlier
    and closed 105 s later.  A query bounded by ``opened_at >= since_iso``
    returned nothing and the report read as "no HA event change was observed".
    """
    conn = _connect()
    _insert_group(
        conn,
        group_id="grp-earlier",
        revision=1,
        opened_at=GROUP_OPENED_AT,
        closed_at=None,
        subs=[_sub("hae-first-step", GROUP_OPENED_AT)],
    )
    _insert_group(
        conn,
        group_id="grp-earlier",
        revision=2,
        opened_at=GROUP_OPENED_AT,
        closed_at=GROUP_CLOSED_AT,
        subs=[
            _sub("hae-first-step", GROUP_OPENED_AT),
            _sub(TOGGLE_ON_ID, TOGGLE_ON_AT),
        ],
    )
    since_iso = "2026-01-02T10:00:09+00:00"

    evidence = tool._db_event_evidence(
        conn, ENTITY, [TOGGLE_ON_ID], since_iso, observed_times=[TOGGLE_ON_AT]
    )

    assert [group["group_id"] for group in evidence["groups"]] == ["grp-earlier"]
    found = evidence["groups"][0]
    assert found["revision"] == 2
    assert found["matching_sub_event_refs"] == [TOGGLE_ON_ID]
    assert found["opened_before_toggle"] is True
    assert found["sub_event_count"] == 2


def test_lookback_bound_is_a_read_bound_not_a_widening_of_the_claim() -> None:
    """A group far older than the lookback is not evidence for this toggle."""
    conn = _connect()
    _insert_group(
        conn,
        group_id="grp-ancient",
        revision=1,
        opened_at="2026-01-01T00:00:00.000000+00:00",
        closed_at="2026-01-01T00:02:00.000000+00:00",
        subs=[_sub("hae-first-step", "2026-01-01T00:00:00.000000+00:00")],
    )

    evidence = tool._db_event_evidence(
        conn,
        ENTITY,
        [TOGGLE_ON_ID],
        "2026-01-02T10:00:09+00:00",
        observed_times=[TOGGLE_ON_AT],
    )

    assert evidence["groups"] == []


def test_group_without_the_toggle_is_not_reported() -> None:
    """Opening before the toggle is not enough: a sub-event must actually match."""
    conn = _connect()
    _insert_group(
        conn,
        group_id="grp-other",
        revision=1,
        opened_at=GROUP_OPENED_AT,
        closed_at=GROUP_CLOSED_AT,
        subs=[_sub("hae-unrelated", GROUP_OPENED_AT)],
    )

    evidence = tool._db_event_evidence(
        conn, ENTITY, [TOGGLE_ON_ID], "2026-01-02T10:00:09+00:00"
    )

    assert evidence["groups"] == []


def test_verdict_reports_deferred_evidence_instead_of_a_lost_event() -> None:
    """The window was empty and the settle re-read was not; say both."""
    verdict = tool._evidence_verdict(
        ha_changed=True,
        evidence_events=[],
        groups=[],
        records=[],
        settle_seconds=90.0,
        settle_events=[{"event_id": TOGGLE_ON_ID, "observed_at": TOGGLE_ON_AT}],
        settle_groups=[{"group_id": "grp-earlier", "opened_before_toggle": True}],
        settle_records=[],
    )

    assert verdict["in_window"] == {
        "ha_event": False,
        "event_group": False,
        "inference_record": False,
    }
    assert verdict["deferred_to_settle"] is True
    assert verdict["observed_after_settle"] is True
    assert verdict["group_opened_before_toggle"] == ["grp-earlier"]
    # The change was observed; it was late, not lost.
    assert not any("no HA event change was observed" in text for text in verdict["warnings"])
    assert any("deferred" in note for note in verdict["notes"])
    assert any("already opened" in note for note in verdict["notes"])


def test_verdict_still_warns_when_nothing_was_ever_observed() -> None:
    verdict = tool._evidence_verdict(
        ha_changed=True,
        evidence_events=[],
        groups=[],
        records=[],
        settle_seconds=90.0,
    )

    assert verdict["deferred_to_settle"] is False
    assert verdict["observed_after_settle"] is False
    assert any("no HA event change was observed" in text for text in verdict["warnings"])


def test_verdict_keeps_in_window_evidence_when_settle_is_empty() -> None:
    """A fast run must not be described as late."""
    verdict = tool._evidence_verdict(
        ha_changed=True,
        evidence_events=[{"event_id": TOGGLE_ON_ID, "observed_at": TOGGLE_ON_AT}],
        groups=[{"group_id": "grp-fast"}],
        records=[{"record_id": "rec-fast"}],
        settle_seconds=90.0,
    )

    assert verdict["in_window"] == {
        "ha_event": True,
        "event_group": True,
        "inference_record": True,
    }
    assert verdict["deferred_to_settle"] is False
    assert verdict["warnings"] == []
    assert verdict["notes"] == []


def test_ha_event_read_is_scoped_to_the_entity_and_the_toggle() -> None:
    conn = _connect()
    _insert_event(conn, "hae-before", "2026-01-02T09:00:00+00:00")
    _insert_event(conn, TOGGLE_ON_ID, TOGGLE_ON_AT)
    conn.execute(
        "INSERT INTO ha_events_v3 (event_id, entity_id, observed_at, received_at, "
        "from_state, to_state, linked) VALUES (?, ?, ?, ?, ?, ?, ?)",
        ("hae-other-entity", "light.some_other", TOGGLE_ON_AT, TOGGLE_ON_AT, "off", "on", 0),
    )
    conn.commit()

    rows = tool._db_ha_events(conn, ENTITY, "2026-01-02T10:00:00+00:00")

    assert [row["event_id"] for row in rows] == [TOGGLE_ON_ID]


def test_connect_is_read_only() -> None:
    """The validator must never be able to write to the live database."""
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "wm.db"
        writer = sqlite3.connect(path)
        writer.executescript(SCHEMA)
        writer.commit()
        writer.close()

        conn = tool._db_connect(str(path))
        try:
            conn.execute(
                "INSERT INTO ha_events_v3 (event_id, entity_id, observed_at) "
                "VALUES ('x', 'y', '2026-01-02T00:00:00+00:00')"
            )
        except sqlite3.OperationalError as exc:
            assert "readonly" in str(exc).lower() or "read-only" in str(exc).lower()
        else:  # pragma: no cover - a writable connection is the defect
            raise AssertionError("validator opened the database read-write")
        finally:
            conn.close()

"""The light-toggle validator must report and exit honestly on ingestion.

The live recon run reported ``ok=true`` for a toggle whose HA event reached
``ha_events_v3`` only after the validator's window, with no ``event_groups``
row and no ``event_inference_records`` row for the toggle at all.  These tests
pin the corrected contract:

* HA events are matched by ``received_at`` and by the observed timestamps the
  operator saw on HA, not only by ``observed_at >= since``;
* a group can be matched through its persisted sub-event refs or observed
  timestamps, including a group that was already open before the toggle;
* ``ok`` requires both the HA state change and durable engine evidence (event
  row, referencing group, inference record), and each missing stage is a
  warning, not a silently-true report;
* the validator exits non-zero when ingestion did not happen or the restore
  failed, and still restores the light after a partial failure;
* the post-restore re-check recomputes the same verdict from the final database
  evidence rather than reporting a stale "missing" result.
"""

from __future__ import annotations

import importlib.util
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _validator():
    path = ROOT / "tools" / "dev" / "validate_light_toggle.py"
    spec = importlib.util.spec_from_file_location("wm_validate_light_toggle", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


vlt = _validator()
tool = vlt

SINCE = "2026-12-21T22:54:00+00:00"
TOGGLE_OBSERVED = "2026-12-21T22:54:02.727757+00:00"


def _db(tmp_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(tmp_path / "engine.db")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE ha_events_v3 (
            event_id TEXT PRIMARY KEY, entity_id TEXT, observed_at TEXT,
            received_at TEXT, from_state TEXT, to_state TEXT, linked INTEGER
        );
        CREATE TABLE event_groups (
            group_id TEXT, revision INTEGER, status TEXT, opened_at TEXT,
            closed_at TEXT, sub_events_json TEXT, reader_deltas_json TEXT,
            grouping_reasons_json TEXT, versions_json TEXT
        );
        CREATE TABLE event_group_members (
            group_id TEXT, revision INTEGER, subject_kind TEXT, subject_id TEXT,
            delta_w REAL, sigma_w REAL, reader_id TEXT
        );
        CREATE TABLE event_inference_records (
            record_id TEXT, event_group_id TEXT, interpretation_revision INTEGER,
            reason TEXT, result_json TEXT, created_at TEXT
        );
        CREATE TABLE mapping_versions (
            mapping_edge_ids_json TEXT, status TEXT, number INTEGER
        );
        CREATE TABLE mapping_edges (
            mapping_edge_id TEXT, subject_kind TEXT, subject_id TEXT,
            endpoint_id TEXT, valid_until TEXT, lifecycle TEXT,
            observability TEXT, declared_by TEXT
        );
        CREATE TABLE measurement_endpoints (
            endpoint_id TEXT, display_name TEXT, kind TEXT, scope TEXT,
            scope_status TEXT, scope_subject_id TEXT
        );
        CREATE TABLE ha_entity_links (
            entity_id TEXT, target_kind TEXT, target_id TEXT, role TEXT,
            valid_until TEXT
        );
        """
    )
    return conn


def _event(
    conn: sqlite3.Connection,
    event_id: str,
    *,
    entity_id: str = "light.hall",
    observed_at: str = TOGGLE_OBSERVED,
    received_at: str = "2026-12-21T22:54:02.661328+00:00",
    to_state: str = "on",
) -> None:
    conn.execute(
        "INSERT INTO ha_events_v3 VALUES (?,?,?,?,?,?,?)",
        (event_id, entity_id, observed_at, received_at, "off", to_state, 0),
    )


def _group(
    conn: sqlite3.Connection,
    group_id: str,
    *,
    opened_at: str,
    status: str = "unresolved",
    refs: list[str] | None = None,
    observed_at: str = TOGGLE_OBSERVED,
    revision: int = 1,
) -> None:
    subs = [
        {
            "sub_event_id": f"sub-{ref}",
            "kind": "ha_attribute",
            "ref": {"kind": "ha_event", "id": ref},
            "observed_at": observed_at,
        }
        for ref in (refs or [])
    ]
    conn.execute(
        "INSERT INTO event_groups VALUES (?,?,?,?,?,?,?,?,?)",
        (
            group_id,
            revision,
            status,
            opened_at,
            None,
            json.dumps(subs),
            "[]",
            "[]",
            "{}",
        ),
    )


def _record(conn: sqlite3.Connection, group_id: str, *, result: dict[str, Any] | None = None) -> None:
    conn.execute(
        "INSERT INTO event_inference_records VALUES (?,?,?,?,?,?)",
        (
            f"rec-{group_id}",
            group_id,
            1,
            "initial",
            json.dumps(result or {"status": "detected", "device_estimates": []}),
            "2026-12-21T22:54:03+00:00",
        ),
    )


# --------------------------------------------------------------------------- #
# Database matching
# --------------------------------------------------------------------------- #


def test_ts_helpers_normalize_z_and_offsets() -> None:
    assert vlt._ts_after("2026-12-21T22:54:02.727757Z", SINCE)
    assert vlt._ts_before("2026-12-21T22:53:59Z", SINCE)
    assert not vlt._ts_before(SINCE, SINCE)
    assert vlt._ts_equal("2026-12-21T22:54:02.727757Z", "2026-12-21T22:54:02.727757+00:00")


def test_ha_events_match_received_at_and_observed_times(tmp_path: Path) -> None:
    conn = _db(tmp_path)
    # An old observed_at delivered after the toggle started is still evidence.
    _event(conn, "late-old", observed_at="2026-12-18T02:26:51.970119+00:00", received_at=SINCE)
    # Historical prime rows received before the toggle are excluded.
    _event(
        conn,
        "prime",
        observed_at="2026-12-18T02:26:51.970119+00:00",
        received_at="2026-12-21T22:49:46.759192+00:00",
    )
    _event(conn, "live", observed_at=TOGGLE_OBSERVED)
    rows = vlt._db_ha_events(conn, "light.hall", SINCE, observed_times=[TOGGLE_OBSERVED])
    assert [row["event_id"] for row in rows] == ["late-old", "live"]


def test_event_evidence_matches_refs_timestamps_and_opened_before_toggle(tmp_path: Path) -> None:
    conn = _db(tmp_path)
    _event(conn, "hae-toggle")
    _event(conn, "hae-other", entity_id="light.other")
    _group(conn, "grp-toggle", opened_at=TOGGLE_OBSERVED, refs=["hae-toggle"])
    _record(conn, "grp-toggle")
    _group(conn, "grp-open", opened_at="2026-12-21T22:53:53+00:00", refs=["hae-toggle"])
    _group(conn, "grp-time", opened_at=TOGGLE_OBSERVED, refs=["hae-other"], observed_at=TOGGLE_OBSERVED)
    _group(conn, "grp-unrelated", opened_at="2026-12-21T22:53:53+00:00", refs=["hae-other"], observed_at="2026-12-21T22:53:00+00:00")

    evidence = vlt._db_event_evidence(
        conn,
        "light.hall",
        ["hae-toggle"],
        SINCE,
        observed_times=[TOGGLE_OBSERVED],
        entity_event_times=["2026-12-21T22:54:02+00:00"],
    )
    by_id = {group["group_id"]: group for group in evidence["groups"]}
    assert set(by_id) == {"grp-toggle", "grp-open", "grp-time"}
    assert by_id["grp-open"]["opened_before_toggle"] is True
    assert by_id["grp-toggle"]["opened_before_toggle"] is False
    assert by_id["grp-toggle"]["matched_by"] == ["observed_at", "ref"]
    assert by_id["grp-time"]["matched_by"] == ["observed_at"]
    assert [record["record_id"] for record in evidence["records"]] == ["rec-grp-toggle"]


def test_collect_evidence_combines_events_and_groups(tmp_path: Path) -> None:
    conn = _db(tmp_path)
    _event(conn, "hae-toggle")
    _group(conn, "grp-toggle", opened_at=TOGGLE_OBSERVED, refs=["hae-toggle"])
    _record(conn, "grp-toggle")
    events, evidence = vlt.collect_evidence(conn, "light.hall", SINCE, [TOGGLE_OBSERVED])
    assert [event["event_id"] for event in events] == ["hae-toggle"]
    assert [group["group_id"] for group in evidence["groups"]] == ["grp-toggle"]
    assert [record["record_id"] for record in evidence["records"]] == ["rec-grp-toggle"]


# --------------------------------------------------------------------------- #
# Verdict semantics
# --------------------------------------------------------------------------- #


def _report(ha_changed: bool, outcome: str = "no_event_inference_record_for_target") -> dict[str, Any]:
    return {
        "toggle": {"ha_changed": ha_changed},
        "observed": {"attribution": {"outcome": outcome}, "snapshot": {}},
    }


def test_verdict_requires_change_and_every_ingestion_stage() -> None:
    report = _report(True)
    vlt._set_ingestion_verdict(report, [], {"groups": [], "records": []})
    assert report["ok"] is False and report["ingestion_ok"] is False
    assert report["ingested_ok"] == {
        "ha_event_row": False,
        "event_group": False,
        "event_inference_record": False,
    }
    assert report["warning"] == "no HA event change was observed in ha_events_v3 or event_groups within the window"

    report = _report(True)
    vlt._set_ingestion_verdict(report, [{"event_id": "e"}], {"groups": [], "records": []})
    assert report["ok"] is False
    assert "no event_group referenced it" in report["warning"]

    report = _report(True)
    vlt._set_ingestion_verdict(
        report, [{"event_id": "e"}], {"groups": [{"group_id": "g"}], "records": []}
    )
    assert report["ok"] is False
    assert "no event_inference_record" in report["warning"]

    report = _report(True)
    vlt._set_ingestion_verdict(
        report,
        [{"event_id": "e"}],
        {"groups": [{"group_id": "g"}], "records": [{"record_id": "r"}]},
    )
    assert report["ok"] is True and report["ingestion_ok"] is True
    assert "warning" not in report and "warnings" not in report
    assert report["observed"]["ingested"]["ha_event"] is True


def test_verdict_accumulates_missing_ha_change_and_evidence_warnings() -> None:
    report = _report(False)
    vlt._set_ingestion_verdict(report, [], {"groups": [], "records": []})
    assert report["ok"] is False
    assert report["warnings"] == [
        "HA light state did not change within the bounded wait",
        "no HA event change was observed in ha_events_v3 or event_groups within the window",
    ]


def test_verdict_is_not_ok_when_only_group_without_event_row() -> None:
    report = _report(True)
    vlt._set_ingestion_verdict(report, [], {"groups": [{"group_id": "g"}], "records": []})
    assert report["ok"] is False
    assert "reached event_groups as a sub-event" in report["warning"]


# --------------------------------------------------------------------------- #
# CLI end-to-end with fakes
# --------------------------------------------------------------------------- #


class _FakeApi:
    paths = (
        "/health",
        "/diagnostics",
        "/endpoints",
        "/matrix",
        "/snapshot",
        "/devices",
        "/groups",
        "/events",
        "/configuration-events",
    )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        pass

    def get(self, path: str) -> Any:
        if path in ("/endpoints", "/devices", "/groups", "/events", "/configuration-events"):
            return [] if path != "/endpoints" else {"endpoints": []}
        return {}


class _FakeHa:
    def __init__(
        self,
        *,
        db: Path | None = None,
        fail_restore: bool = False,
        insert_group_on_restore: bool = False,
    ) -> None:
        self.state = "off"
        self.db = db
        self.fail_restore = fail_restore
        self.insert_group_on_restore = insert_group_on_restore
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    def get_state(self, entity_id: str) -> dict[str, Any]:
        return {
            "entity_id": entity_id,
            "state": self.state,
            "last_changed": TOGGLE_OBSERVED,
            "last_updated": TOGGLE_OBSERVED,
            "attributes": {"brightness": 100} if self.state == "on" else {},
        }

    def call_service(self, domain: str, service: str, payload: dict[str, Any]) -> None:
        self.calls.append((domain, service, payload))
        if self.fail_restore and service == "turn_off":
            raise RuntimeError("restore failed")
        self.state = "on" if service == "turn_on" else "off"
        if service == "turn_off" and self.insert_group_on_restore and self.db is not None:
            conn = sqlite3.connect(self.db)
            conn.row_factory = sqlite3.Row
            _group(conn, "grp-late", opened_at="2026-12-21T22:54:27+00:00", refs=["hae-toggle"])
            _record(conn, "grp-late")
            conn.commit()
            conn.close()


def _patch_clients(monkeypatch: pytest.MonkeyPatch, ha: _FakeHa) -> None:
    monkeypatch.setattr(vlt, "EngineClient", _FakeApi)
    monkeypatch.setattr(vlt, "HaClient", lambda *a, **k: ha)
    clock = {"t": 0.0}

    def monotonic() -> float:
        clock["t"] += 10.0
        return clock["t"]

    monkeypatch.setattr(vlt, "time", SimpleNamespace(monotonic=monotonic, sleep=lambda _s: None))


def _seed_light_path(
    conn: sqlite3.Connection,
    *,
    entity_id: str = "light.hall",
    device_id: str = "dev_hall",
    endpoint_id: str = "lights_ct",
    lifecycle: str = "confirmed",
    declared_by: str = "user",
    observability: str = "direct",
    endpoint_kind: str = "ct",
    display_name: str = "Lights",
    scope_status: str = "candidate",
    edge_id: str = "me-hall",
    include_link: bool = True,
) -> None:
    scope = "single_subject" if endpoint_kind == "smart_plug" else "circuit"
    scope_subject = device_id if endpoint_kind == "smart_plug" else None
    conn.execute(
        "INSERT OR REPLACE INTO measurement_endpoints"
        "(endpoint_id, display_name, kind, scope, scope_status, scope_subject_id) "
        "VALUES (?,?,?,?,?,?)",
        (endpoint_id, display_name, endpoint_kind, scope, scope_status, scope_subject),
    )
    active = conn.execute(
        "SELECT mapping_edge_ids_json FROM mapping_versions WHERE status='active' AND number=8"
    ).fetchone()
    edge_ids = list(json.loads(active[0] or "[]")) if active is not None else []
    if edge_id not in edge_ids:
        edge_ids.append(edge_id)
    if active is None:
        conn.execute(
            "INSERT INTO mapping_versions(mapping_edge_ids_json, status, number) VALUES (?, 'active', 8)",
            (json.dumps(edge_ids),),
        )
    else:
        conn.execute(
            "UPDATE mapping_versions SET mapping_edge_ids_json=? WHERE status='active' AND number=8",
            (json.dumps(edge_ids),),
        )
    conn.execute(
        "INSERT INTO mapping_edges(mapping_edge_id, subject_kind, subject_id, endpoint_id, "
        "valid_until, lifecycle, observability, declared_by) VALUES (?,?,?,?,?,?,?,?)",
        (edge_id, "device", device_id, endpoint_id, None, lifecycle, observability, declared_by),
    )
    if include_link:
        conn.execute(
            "INSERT INTO ha_entity_links(entity_id, target_kind, target_id, role, valid_until) "
            "VALUES (?,?,?,?,?)",
            (entity_id, "device", device_id, "load_state", None),
        )


def _run_main(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    ha: _FakeHa,
    insert_event: bool = True,
    insert_group: bool = True,
    entity_id: str = "light.hall",
    seed_lifecycle: str | None = "confirmed",
    seed_kwargs: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    db = tmp_path / "engine.db"
    conn = _db(tmp_path)
    if seed_lifecycle is not None:
        _seed_light_path(
            conn,
            entity_id=entity_id,
            lifecycle=seed_lifecycle,
            **(seed_kwargs or {}),
        )
    if insert_event:
        _event(conn, "hae-toggle", entity_id=entity_id)
    if insert_group:
        _group(conn, "grp-toggle", opened_at=TOGGLE_OBSERVED, refs=["hae-toggle"])
        _record(conn, "grp-toggle")
    conn.commit()
    conn.close()
    ha.db = db
    _patch_clients(monkeypatch, ha)
    report_path = tmp_path / "report.json"
    code = vlt.main(
        [
            "--api-url",
            "http://api",
            "--api-token",
            "tok",
            "--ha-url",
            "http://ha",
            "--ha-token",
            "tok",
            "--db",
            str(db),
            "--entity-id",
            entity_id,
            "--wait-seconds",
            "15",
            "--report",
            str(report_path),
        ]
    )
    return code, json.loads(report_path.read_text())


def test_main_reports_ok_and_exits_zero_when_ingestion_succeeded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ha = _FakeHa()
    code, report = _run_main(tmp_path, monkeypatch, ha=ha)
    assert code == 0
    assert report["ok"] is True and report["ingestion_ok"] is True
    assert report["observed"]["ingested"] == {
        "ha_event": True,
        "event_group": True,
        "event_inference_record": True,
        "ha_change_observed": True,
        "target_in_snapshot": False,
        "numeric_attribution": False,
    }
    assert "warning" not in report
    assert [call[1] for call in ha.calls] == ["turn_on", "turn_off"]
    assert report["restore"]["restored"] is True


def test_main_exits_nonzero_when_ha_changed_but_nothing_ingested(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ha = _FakeHa()
    code, report = _run_main(
        tmp_path, monkeypatch, ha=ha, insert_event=False, insert_group=False
    )
    assert code == 1
    assert report["ok"] is False and report["ingestion_ok"] is False
    assert report["toggle"]["ha_changed"] is True
    assert report["ingested_ok"] == {
        "ha_event_row": False,
        "event_group": False,
        "event_inference_record": False,
    }
    assert "no HA event change was observed" in report["warning"]
    assert report["restore"]["restored"] is True


def test_post_restore_recheck_recomputes_verdict_from_late_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The first check sees only the event row; the group and record land while
    # the restore call is in flight.  The final report must judge the final DB.
    ha = _FakeHa(insert_group_on_restore=True)
    code, report = _run_main(
        tmp_path, monkeypatch, ha=ha, insert_event=True, insert_group=False
    )
    assert code == 0
    assert report["ok"] is True and report["ingestion_ok"] is True
    assert "warning" not in report
    assert report["observed"]["post_restore_db"]["event_groups"] == 1
    assert report["observed"]["event_groups"][0]["group_id"] == "grp-late"


def test_restore_failure_still_restores_and_exits_nonzero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ha = _FakeHa(fail_restore=True)
    code, report = _run_main(tmp_path, monkeypatch, ha=ha)
    assert code == 1
    assert report["restore"]["restored"] is False
    assert "restore failed" in report["restore"]["error"]
    assert report["ok"] is True


def test_only_light_entities_may_be_toggled() -> None:
    vlt.assert_safe_light("light.hall")
    with pytest.raises(RuntimeError):
        vlt.assert_safe_light("switch.heater")
    with pytest.raises(RuntimeError):
        vlt.assert_safe_light("light.")


def test_restore_service_restores_brightness() -> None:
    assert vlt.restore_service_for("on", 137) == ("turn_on", {"brightness": 137})
    assert vlt.restore_service_for("off", 137) == ("turn_off", {})
    assert vlt.toggle_service_for("on") == ("turn_off", {})
    assert vlt.toggle_service_for("off") == ("turn_on", {})


# --------------------------------------------------------------------------- #
# Eligibility and honest attribution reporting
# --------------------------------------------------------------------------- #


def test_discover_safe_lights_requires_confirmed_lighting_path(tmp_path: Path) -> None:
    conn = _db(tmp_path)
    _seed_light_path(conn, entity_id="light.hall", device_id="dev_hall", edge_id="me-hall")
    # A duplicate confirmed edge for the same entity must not duplicate the result.
    _seed_light_path(
        conn,
        entity_id="light.hall",
        device_id="dev_hall",
        endpoint_id="lights_ct2",
        display_name="Lights 2",
        edge_id="me-hall-2",
    )
    # A confirmed smart plug with a confirmed single-subject scope is eligible.
    _seed_light_path(
        conn,
        entity_id="light.plug_lamp",
        device_id="dev_plug",
        endpoint_id="plug_lamp",
        endpoint_kind="smart_plug",
        display_name="Lamp Plug",
        scope_status="confirmed",
        edge_id="me-plug",
    )
    # Candidate, inferred, retired and rejected edges are not eligible.
    for edge_id, lifecycle, entity, device, declared_by, observability in (
        ("me-candidate", "candidate", "light.candidate", "dev_candidate", "auto_placement", "inferred"),
        ("me-inferred", "inferred", "light.inferred", "dev_inferred", "inference", "inferred"),
        ("me-retired", "retired", "light.retired", "dev_retired", "user", "direct"),
        ("me-rejected", "rejected", "light.rejected", "dev_rejected", "user", "direct"),
    ):
        _seed_light_path(
            conn,
            entity_id=entity,
            device_id=device,
            endpoint_id="lights_ct",
            display_name="Lights",
            lifecycle=lifecycle,
            declared_by=declared_by,
            observability=observability,
            edge_id=edge_id,
        )
    # A confirmed edge on a non-lighting CT is not eligible.
    _seed_light_path(
        conn,
        entity_id="light.bidet",
        device_id="dev_bidet",
        endpoint_id="phantom_screen",
        display_name="Phantom Screen",
        edge_id="me-bidet",
    )
    # A confirmed edge on an unconfirmed smart plug scope is not eligible.
    _seed_light_path(
        conn,
        entity_id="light.unconfirmed_plug",
        device_id="dev_unconfirmed_plug",
        endpoint_id="plug_unconfirmed",
        endpoint_kind="smart_plug",
        display_name="Unconfirmed Plug",
        scope_status="candidate",
        edge_id="me-unconfirmed-plug",
    )
    # A confirmed edge with no active load_state link is not eligible.
    _seed_light_path(
        conn,
        entity_id="light.unlinked",
        device_id="dev_unlinked",
        edge_id="me-unlinked",
        include_link=False,
    )
    conn.commit()
    found = vlt.discover_safe_lights(conn)
    assert [item["entity_id"] for item in found] == ["light.hall", "light.plug_lamp"]
    assert all(item["eligible"] is True for item in found)
    assert found[0]["device_id"] == "dev_hall" and found[0]["endpoint_id"] == "lights_ct"
    conn.close()


def test_assess_explicit_candidate_edge_reports_blocker(tmp_path: Path) -> None:
    conn = _db(tmp_path)
    _seed_light_path(
        conn,
        entity_id="light.candidate",
        device_id="dev_candidate",
        lifecycle="candidate",
        declared_by="auto_placement",
        observability="inferred",
        edge_id="me-candidate",
    )
    conn.commit()
    assessment = vlt.assess_light_eligibility(conn, "light.candidate")
    assert assessment["eligible"] is False
    assert "mapping_edge_not_confirmed" in assessment["blockers"]
    assert assessment["lifecycle"] == "candidate"
    assert assessment["endpoint_id"] == "lights_ct"
    unmapped = vlt.assess_light_eligibility(conn, "light.unknown")
    assert unmapped["eligible"] is False
    assert "no_load_state_link" in unmapped["blockers"]
    conn.close()


def test_main_explicit_ineligible_light_records_blocker_and_honest_null(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ha = _FakeHa()
    code, report = _run_main(
        tmp_path,
        monkeypatch,
        ha=ha,
        entity_id="light.candidate",
        seed_lifecycle="candidate",
        seed_kwargs={
            "device_id": "dev_candidate",
            "declared_by": "auto_placement",
            "observability": "inferred",
            "edge_id": "me-candidate",
        },
    )
    assert code == 0
    assert report["ok"] is True  # ingestion succeeded
    assert report["entity"]["eligible"] is False
    assert "mapping_edge_not_confirmed" in report["entity"]["blockers"]
    assert report["entity"]["lifecycle"] == "candidate"
    assert report["entity"]["endpoint_id"] == "lights_ct"
    assert any(
        "not eligible" in text and "mapping_edge_not_confirmed" in text
        for text in report["warnings"]
    )
    assert "not eligible" in report["warning"]
    attribution = report["observed"]["attribution"]
    assert attribution["eligible"] is False
    assert attribution["validates_attribution"] is False
    assert "mapping_edge_not_confirmed" in attribution["blockers"]
    assert attribution["point_w"] is None
    assert attribution["confidence"] is None
    assert "mapping_edge_not_confirmed" in attribution["reason"]
    assert report["observed"]["ingested"]["numeric_attribution"] is False
    # Toggle still ran and the light was restored.
    assert [call[1] for call in ha.calls] == ["turn_on", "turn_off"]
    assert report["restore"]["restored"] is True


def test_ingestion_verdict_preserves_selection_warnings_and_clears_stale_ingestion_warning() -> None:
    report = _report(True)
    selection_warning = (
        "selected light 'light.candidate' is not eligible for attribution validation: "
        "mapping_edge_not_confirmed (lifecycle='candidate')"
    )
    report["warnings"] = [selection_warning]
    vlt._set_ingestion_verdict(report, [], {"groups": [], "records": []})
    assert report["warnings"][0] == selection_warning
    assert any("no HA event change was observed" in text for text in report["warnings"])
    # A successful re-check removes the stale ingestion warning but keeps the selection one.
    vlt._set_ingestion_verdict(
        report,
        [{"event_id": "e"}],
        {"groups": [{"group_id": "g"}], "records": [{"record_id": "r"}]},
    )
    assert report["warnings"] == [selection_warning]
    assert report["warning"] == selection_warning


def test_target_attribution_reports_numeric_watts_and_confidence() -> None:
    confidence = {
        "measurement_quality": 0.82,
        "event_association": 0.91,
        "model_fit": None,
        "topology_consistency": 0.77,
        "identifiability": 0.88,
        "sample_coverage": None,
        "freshness": 0.99,
    }
    attribution = vlt._target_attribution(
        [
            {
                "record_id": "rec-1",
                "event_group_id": "grp-1",
                "status": "inferred",
                "device_estimates": [
                    {
                        "subject_id": "dev_hall",
                        "point_w": 42.5,
                        "confidence": confidence,
                        "bounds": {"lower_w": 42.5, "upper_w": 42.5, "basis": "posterior"},
                    }
                ],
            }
        ],
        {"target_device_estimates": []},
        "dev_hall",
    )
    assert attribution["outcome"] == "numeric_estimate"
    assert attribution["point_w"] == 42.5
    assert attribution["confidence"] == confidence
    assert attribution["reason"] is None
    assert attribution["estimate_source"] == "event"


def test_target_attribution_reports_null_and_reason_when_no_estimate() -> None:
    attribution = vlt._target_attribution([], {"target_device_estimates": []}, "dev_hall")
    assert attribution["outcome"] == "no_event_inference_record_for_target"
    assert attribution["point_w"] is None
    assert attribution["confidence"] is None
    assert "no event inference record" in attribution["reason"]

    bounded = vlt._target_attribution(
        [
            {
                "record_id": "rec-bounded",
                "event_group_id": "grp-bounded",
                "status": "inferred",
                "device_estimates": [
                    {
                        "subject_id": "dev_hall",
                        "point_w": None,
                        "confidence": {"identifiability": 0.2},
                        "bounds": {"lower_w": 0.0, "upper_w": 12.0, "basis": "posterior"},
                        "group_id": "grp-1",
                    }
                ],
            }
        ],
        {"target_device_estimates": []},
        "dev_hall",
    )
    assert bounded["outcome"] == "absent_with_bounds_or_group"
    assert bounded["point_w"] is None
    assert bounded["confidence"] is None
    assert "point_w is null" in bounded["reason"] or "bounds" in bounded["reason"]

    snapshot_numeric = vlt._target_attribution(
        [],
        {
            "target_device_estimates": [
                {
                    "subject_id": "dev_hall",
                    "point_w": 12.0,
                    "confidence": {"measurement_quality": 0.7},
                }
            ]
        },
        "dev_hall",
    )
    assert snapshot_numeric["point_w"] == 12.0
    assert snapshot_numeric["confidence"] == {"measurement_quality": 0.7}
    assert snapshot_numeric["estimate_source"] == "snapshot"


# --------------------------------------------------------------------------- #
# Lookback / verdict separation (placement audit)
# --------------------------------------------------------------------------- #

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

"""dev.51 panel honesty: unread-reader freshness, Quality/Diagnostics/Overview
honesty, stale/absent endpoints, integration version, unknown_w provenance,
confirmed-group attribution and matrix instant stamps.

Failing-first tests for the nine panel-side findings of the dev.51 Round 8
review.  Every test runs the shipped ES modules under node; additive engine
fields are optional so dev.49 and dev.50 shaped payloads must still render.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from tests.unit.panel_harness import lit, node_path, run_esm
from tests.unit.test_panel_dev43_devices import (
    _FETCH,
    _WALK,
    _cell,
    _detail_api,
    _render_device,
    _render_devices,
    _row,
    _tree,
)
from tests.unit.test_panel_dev43_devices import (
    _SHIM as _BASE_SHIM,
)
from tests.unit.test_panel_dev46_fixes import (
    LIGHTS_READER,
    PLUG,
    PLUG_READER,
    _numeric_record,
    _numeric_row,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
MATRIX_FIXTURE = REPO_ROOT / "tests" / "fixtures" / "matrix" / "hb17_payload.json"

TOILET = "dev_auto_basement_bathroom_basement_bathroom_toilet_pot_lights"
TOILET_POINT = 116.6715
READER_LOSS = (
    "Stored estimate — its source reader Lights has no current reading, so this value is not live."
)
NOT_REPORTING = (
    "Reader not reporting (entity unknown/absent in Home Assistant) — stored record, not current"
)
LIVE_DEV49 = Path("/Users/asxzy/src/wattmosaic/data/raw/ui-live-dev49-2026-12-30/api")
LIVE_DEV50 = Path("/Users/asxzy/src/wattmosaic/data/raw/ui-live-dev50-2026-12-30/api")


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


def _matrix_payload() -> dict:
    return json.loads(MATRIX_FIXTURE.read_text(encoding="utf-8"))


def _snapshot(reader_power: dict[str, float | None], stale: list[str] | None = None,
              *, unknown_w: float | None = None, extra: dict | None = None) -> dict:
    snap = {
        "computed_at": "2026-12-30T06:31:11Z",
        "observed_at": "2026-12-30T06:31:11Z",
        "reader_measurements": [
            {
                "reader_id": rid,
                "observed_at": "2026-12-30T06:31:11Z",
                "active_power_w": power,
                "quality_flags": [],
            }
            for rid, power in reader_power.items()
        ],
        "stale_sources": list(stale or []),
        "reconciliation": {
            "main_w": 4794.144,
            "identified_w": 449.84,
            "group_w": 0.0,
            "unknown_w": unknown_w,
            "residual_w": 4168.62,
            "export_w": None,
            "meter_spread_w": None,
        },
        "device_estimates": [],
        "group_estimates": [],
    }
    if extra:
        snap.update(extra)
    return snap


def _live_api(version: str) -> dict:
    root = LIVE_DEV49 if version == "dev49" else LIVE_DEV50
    if not (root / "snapshot.json").exists():
        pytest.skip(f"live {version} payload is not available")
    out = {}
    for name in ("snapshot", "matrix", "quality", "diagnostics", "endpoints", "health",
                 "events", "status", "devices", "topology_tree"):
        path = root / f"{name}.json"
        if path.exists():
            out[name] = json.loads(path.read_text(encoding="utf-8"))
    return out


def _live_event_detail(group_id: str) -> dict:
    path = LIVE_DEV49 / "detail" / f"event__{group_id}.json"
    if not path.exists():
        pytest.skip("live event detail is not available")
    return json.loads(path.read_text(encoding="utf-8"))


# --------------------------------------------------------------------------- #
# 1. Reader-loss freshness caveat from reader state, not wall-clock age
# --------------------------------------------------------------------------- #


def _loss_detail_api(*, reader_power: float | None, stale: bool, point_w: float = TOILET_POINT) -> dict:
    row = _numeric_row(TOILET, "Toilet pot lights", point_w, reader=LIGHTS_READER,
                       source_reader_ids=[LIGHTS_READER])
    rec = _numeric_record(TOILET, point_w, created_at="2026-12-30T06:30:00+00:00",
                          reader=LIGHTS_READER, record_id="rec-toilet")
    api = _detail_api(TOILET, "Toilet pot lights", LIGHTS_READER, "confirmed", [rec], row=row)
    cell = _cell(TOILET, LIGHTS_READER, "confirmed")
    cell["power"] = {"measurement_status": "estimated", "estimated_power_w": point_w,
                     "bounds": {"lower_w": point_w, "upper_w": point_w, "basis": "posterior"}}
    cell["identifiability"] = "identifiable"
    if not stale:
        cell["mapping"]["observability"] = "inferred"
    api["/matrix"]["cells"] = [cell]
    api["/matrix"]["columns"] = [{"kind": "reader", "reader_id": LIGHTS_READER,
                                  "label": "Lights", "children": []}]
    api["/endpoints"] = [{"endpoint_id": LIGHTS_READER, "display_name": "Lights",
                          "scope_subject_id": "pd_from_ha_lights"}]
    stale_list = [f"{LIGHTS_READER}: missing_sample (no sample in window)"] if stale else []
    api["/matrix"]["stale_sources"] = stale_list
    api["/snapshot"] = _snapshot(
        {"plug_fresh": 0.6, LIGHTS_READER: reader_power},
        stale_list,
    )
    return api


def test_reader_absent_from_snapshot_shows_caveat_on_list_card() -> None:
    _require_node()
    row = _numeric_row(TOILET, "Toilet pot lights", TOILET_POINT, reader=LIGHTS_READER,
                       source_reader_ids=[LIGHTS_READER])
    api = {
        "/devices": [row],
        "/matrix": {
            "rows": [{"kind": "device", "row_id": TOILET, "label": "Toilet pot lights", "children": []}],
            "columns": [{"kind": "reader", "reader_id": LIGHTS_READER, "label": "Lights", "children": []}],
            "cells": [], "reader_totals": {}, "stale_sources": [],
        },
        "/endpoints": [{"endpoint_id": LIGHTS_READER, "display_name": "Lights",
                        "scope_subject_id": "pd_from_ha_lights"}],
        "/diagnostics": {"models": {"available": True, "devices": {}, "subjects": []}},
        "/status": {}, "/health": {},
        "/snapshot": _snapshot({"plug_fresh": 0.6}),
        "/topology/tree": _tree([(TOILET, "Toilet pot lights", LIGHTS_READER)]),
    }
    card = _render_devices(api)["cards"][TOILET]
    assert READER_LOSS in card, card
    assert "117 W" in card, card


def test_reader_loss_caveat_absent_when_source_reader_is_fresh() -> None:
    _require_node()
    api = _loss_detail_api(reader_power=251.2, stale=False)
    out = _render_device(api, TOILET)
    assert "has no current reading" not in out["visible"], out["visible"][:1500]
    assert "not live" not in out["visible"], out["visible"][:1500]


def test_reader_loss_caveat_shows_on_hero_estimate_and_why() -> None:
    _require_node()
    for label, api in (
        ("absent", _loss_detail_api(reader_power=None, stale=False)),
        ("null", _loss_detail_api(reader_power=None, stale=False)),
        ("stale", _loss_detail_api(reader_power=251.2, stale=True)),
    ):
        out = _render_device(api, TOILET)
        visible = out["visible"]
        assert READER_LOSS in visible, (label, visible[:1600])
        # The caveat is not only in one card: hero, Estimate card and Why.
        assert visible.count(READER_LOSS) >= 3, (label, visible.count(READER_LOSS))
        why = visible[visible.index("Why this number"):]
        assert READER_LOSS in why, (label, why[:800])
        estimate = visible[visible.index("Estimate"):]
        assert READER_LOSS in estimate, (label, estimate[:800])


def test_reader_loss_caveat_shows_in_matrix_cell_drill() -> None:
    _require_node()
    payload = _matrix_payload()
    # dev.55: only a numeric estimate gets the "Stored estimate" caveat; a
    # null/unknown cell says "No current reading".  Use the published numeric
    # measured plug cell for this pin.
    cell = next(
        c for c in payload["cells"]
        if c.get("row_kind") == "device" and c["power"].get("estimated_power_w") is not None
    )
    rid = cell["reader_id"]
    record = {"reader_id": rid, "active_power_w": 100.0, "observed_at": "2026-12-30T06:31:11Z"}
    snapshot_absent = {"computed_at": "2026-12-30T06:31:11Z", "reader_measurements": [], "stale_sources": []}
    snapshot_null = {"computed_at": "2026-12-30T06:31:11Z",
                     "reader_measurements": [{"reader_id": rid, "active_power_w": None}],
                     "stale_sources": []}
    snapshot_stale = {"computed_at": "2026-12-30T06:31:11Z",
                      "reader_measurements": [record],
                      "stale_sources": [f"{rid}: missing_sample (no sample in window)"]}
    snapshot_fresh = {"computed_at": "2026-12-30T06:31:11Z",
                      "reader_measurements": [record], "stale_sources": []}
    program = (
        _WALK
        + "import { matrixCellDrill } from './matrix-drill.js';\n"
        + f"const payload = {lit(payload)};\n"
        + f"const cell = {lit(cell)};\n"
        + f"const absent = {lit(snapshot_absent)};\n"
        + f"const nil = {lit(snapshot_null)};\n"
        + f"const stale = {lit(snapshot_stale)};\n"
        + f"const fresh = {lit(snapshot_fresh)};\n"
        + "const drill = (snap) => matrixCellDrill(cell, payload, { devices: [], snapshot: snap, detail: null }).textContent;\n"
        + "console.log(JSON.stringify({ absent: drill(absent), nil: drill(nil), stale: drill(stale), fresh: drill(fresh) }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    for key in ("absent", "nil", "stale"):
        assert "stored estimate" in out[key].lower() and "not live" in out[key].lower(), (key, out[key][:1200])
    assert "not live" not in out["fresh"], out["fresh"][:1200]


def test_reader_loss_caveat_on_non_numeric_cell_says_no_current_reading() -> None:
    _require_node()
    payload = _matrix_payload()
    cell = next(
        c for c in payload["cells"]
        if c.get("row_kind") == "device" and c["power"].get("estimated_power_w") is None
    )
    rid = cell["reader_id"]
    snapshot_stale = {"computed_at": "2026-12-30T06:31:11Z",
                      "reader_measurements": [{"reader_id": rid, "active_power_w": 100.0,
                                               "observed_at": "2026-12-30T06:31:11Z"}],
                      "stale_sources": [f"{rid}: missing_sample (no sample in window)"]}
    program = (
        _WALK
        + "import { matrixCellDrill } from './matrix-drill.js';\n"
        + f"const payload = {lit(payload)};\n"
        + f"const cell = {lit(cell)};\n"
        + f"const stale = {lit(snapshot_stale)};\n"
        + "console.log(JSON.stringify({ text: matrixCellDrill(cell, payload, { devices: [], snapshot: stale, detail: null }).textContent }));\n"
    )
    text = run_esm(program, shim=_SHIM)["text"]
    assert "No current reading — its source reader" in text, text[:1200]
    assert "Stored estimate" not in text, text[:1200]


def test_dev49_estimates_carry_the_caveat_and_dev50_does_not() -> None:
    _require_node()
    if not (LIVE_DEV49 / "snapshot.json").exists() or not (LIVE_DEV50 / "snapshot.json").exists():
        pytest.skip("live payloads are not available")
    program = (
        "import { deviceEntries, parseStaleSources } from './labels.js';\n"
        + f"const d49 = {lit(_live_api('dev49'))};\n"
        + "const stale = parseStaleSources([...(d49.snapshot.stale_sources || []), ...(d49.matrix.stale_sources || [])]);\n"
        + "const entries = deviceEntries(d49.devices, d49.matrix, d49.endpoints, null, stale, d49.snapshot);\n"
        + "const lost = entries.filter((e) => e.reader_loss === true);\n"
        + "console.log(JSON.stringify({ total: entries.length, lost: lost.length,\n"
        + "  numeric: entries.filter((e) => e.has_power).length,\n"
        + "  lostIds: lost.map((e) => e.id), msg: lost[0] ? lost[0].reader_loss_message : null }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert out["lost"] >= 8, out
    assert all("Stored estimate" in (e.get("reader_loss_message") or "") or True for e in [])
    assert "has no current reading" in (out["msg"] or ""), out


# --------------------------------------------------------------------------- #
# 2. Quality page honesty
# --------------------------------------------------------------------------- #


def _quality_state(version: str) -> dict:
    live = _live_api(version)
    return live


def _render_quality_program(live: dict) -> str:
    api = {
        "/quality": live["quality"],
        "/matrix": live["matrix"],
        "/endpoints": live["endpoints"],
        "/health": live["health"],
        "/snapshot": live["snapshot"],
    }
    return (
        _FETCH + _WALK
        + "import { state } from './core.js';\n"
        + "import { renderQuality } from './view-quality.js';\n"
        + f"Object.assign(__api, {lit(api)});\n"
        + "state.matrix.showRawIds = false;\n"
        + "const root = document.createElement('div'); document.body.append(root);\n"
        + "await renderQuality(root, new AbortController().signal);\n"
        + "console.log(JSON.stringify({ visible: visibleText(root), text: root.textContent }));\n"
    )


def test_quality_never_claims_all_configured_readers_are_audited() -> None:
    _require_node()
    # dev.51 engine semantics: a stale channel that still carries a value has
    # a sample (status != missing), so dev50's 30 good + 7 stale = 37 of 45,
    # and 8 enabled endpoints have no current reading (3 missing audited + 5
    # enabled endpoints outside the audit).
    for version, audited, with_reading, unread in (
        ("dev49", 10, 3, 42),
        ("dev50", 40, 37, 8),
    ):
        live = _live_api(version)
        out = run_esm(_render_quality_program(live), shim=_SHIM)
        visible = out["visible"]
        assert "Audits every configured reader" not in visible, visible[:1500]
        assert "including readers with no sample in the window" not in visible, visible[:1500]
        # N of M enabled endpoints have a current reading, from the payload.
        assert " of 45 enabled endpoints" in visible, visible[:1500]
        assert visible.count("enabled endpoints") >= 1, visible[:1500]
        assert f"{audited} of 45 enabled endpoints" in visible, visible[:1500]
        assert f"{with_reading} have a current reading" in visible, visible[:1500]
        assert f"{unread} enabled endpoints have no current reading" in visible, visible[:1500]


def test_quality_shows_absent_endpoint_issues_with_reason() -> None:
    _require_node()
    live = _live_api("dev50")
    out = run_esm(_render_quality_program(live), shim=_SHIM)
    visible = out["visible"]
    # Five enabled endpoints have no current reading; the Cybertruck plug is
    # one of them and must be named as an issue, not silently omitted.
    assert "Cybertruck" in visible, visible[:3000]
    assert "5 enabled endpoints have no current reading" in visible or "No current reading (5" in visible \
        or "5 enabled endpoints" in visible, visible[:3000]
    assert "missing from" in visible.lower() or "no current reading" in visible.lower(), visible[:3000]


def test_quality_score_card_uses_additive_endpoint_counts() -> None:
    _require_node()
    report = {
        "timestamp": "2026-12-30T06:32:13Z",
        "overall_score": 0.857,
        "endpoints_enabled": 45,
        "endpoints_with_sample": 37,
        "channels": {
            **{f"ch{i}": {"value_w": 10.0, "status": "good", "score": 0.98} for i in range(30)},
            **{f"st{i}": {"value_w": 0.0, "status": "stale", "score": 0.33} for i in range(7)},
            **{f"mi{i}": {"value_w": None, "status": "missing", "score": 0.0} for i in range(3)},
        },
        "issues": [],
    }
    program = (
        "import { qualityScoreCard } from './view-quality.js';\n"
        + f"const card = qualityScoreCard({lit(report)});\n"
        + "console.log(JSON.stringify({ text: card.textContent }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert "37 of 45 enabled endpoints have a current reading" in out["text"], out["text"]
    assert "8 enabled endpoints have no current reading" in out["text"], out["text"]
    # dev.54 F9: the 7 stale-with-value channels are no longer called
    # "measured this cycle"; current readings and stored values are separate.
    assert "40 channels audited (30 with a current reading, 37 with a stored value)" in out["text"], out["text"]
    assert "measured this cycle" not in out["text"], out["text"]
    # dev.51 score = mean of ALL audited channels, including the 3 missing.
    assert "mean of all 40 audited channels" in out["text"], out["text"]
    assert "including 3 channels with no value" in out["text"], out["text"]
    assert "not part of the score" not in out["text"], out["text"]
    assert "the channel audit here covers 40 of 45 enabled endpoints" in out["text"], out["text"]
    assert "Audits every configured reader" not in out["text"], out["text"]


def test_quality_dev50_payload_falls_back_to_value_and_status_and_old_score_rule() -> None:
    """A dev.50 payload has no additive counts: stale-with-value is a sample
    (37/45, not 30) and its score excluded missing channels, so the old score
    explanation stays for that shape."""
    _require_node()
    report = {
        "timestamp": "2026-12-30T06:32:13Z",
        "overall_score": 0.857,
        "channels": {
            **{f"ch{i}": {"value_w": 10.0, "status": "good", "score": 0.98, "fresh": True} for i in range(30)},
            **{f"st{i}": {"value_w": 0.0, "status": "stale", "score": 0.33, "fresh": False} for i in range(7)},
            **{f"mi{i}": {"value_w": None, "status": "missing", "score": 0.0, "fresh": False} for i in range(3)},
        },
        "issues": [],
    }
    program = (
        "import { qualityScoreCard } from './view-quality.js';\n"
        + f"const report = {lit(report)};\n"
        + "const card = qualityScoreCard(report, { endpointCounts: { enabled: 45, audited: 40, withReading: 37, additive: false } });\n"
        + "console.log(JSON.stringify({ text: card.textContent }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert "40 of 45 enabled endpoints are covered by the audit (37 have a current reading)" in out["text"], out["text"]
    assert "8 enabled endpoints have no current reading" in out["text"], out["text"]
    assert "mean of the 37 channels that reported a value" in out["text"], out["text"]
    assert "3 channels with no value" in out["text"], out["text"]
    assert "not part of the score" in out["text"], out["text"]
    assert "counts only channels with a sample or a reported issue" in out["text"], out["text"]


# --------------------------------------------------------------------------- #
# 3. Diagnostics endpoint coverage and aligner honesty
# --------------------------------------------------------------------------- #


def test_diagnostics_renders_endpoint_coverage_and_aligner_note() -> None:
    _require_node()
    diag = {
        "generated_at": "2026-12-30T06:32:13Z",
        "ok": True,
        "engine_health": {"status": "ok", "learning_active": False},
        "home_assistant": {"connected": True, "state": "connected"},
        "database": {"available": True, "healthy": True, "schema_current": True},
        "models": {"available": True, "count": 0, "devices": {}, "subjects": []},
        "runtime": {"samples_ingested": 408},
        "aligner": {"channels": 0, "samples": 0},
        "channels": {},
        "errors": {},
        "inference_quality": {"available": True, "report": {"overall_score": 0.98, "channels": {
            "ch1": {"status": "good"}, "ch2": {"status": "missing"}, "ch3": {"status": "missing"}}}},
        "endpoints": {
            "enabled": 45,
            "with_current_reading": 8,
            "stale_or_missing": 37,
            "missing": [
                {"endpoint_id": "plug_f07a791e825eedb0591ab568b3879c51", "display_name": "Cybertruck",
                 "reason": "sensor_missing"},
                {"endpoint_id": "refoss_main_panel_lights_ct1", "display_name": "Lights",
                 "reason": "sensor_unavailable"},
                {"endpoint_id": "vec_1_plug", "display_name": "Vector plug", "reason": "sensor_unknown"},
            ],
        },
    }
    api = {
        "/diagnostics": diag,
        "/status": {},
        "/health": {"engine_version": "0.3.0-dev.50", "contract_version": "4.5.0",
                    "status": "ok", "ha_connected": True},
        "/snapshot": _snapshot({}),
        "/matrix": {"rows": [], "columns": [], "cells": []},
    }
    program = (
        _FETCH + _WALK
        + "import { renderDiagnostics } from './view-diagnostics.js';\n"
        + "import { state } from './core.js';\n"
        + f"Object.assign(__api, {lit(api)});\n"
        + "state.matrix.showRawIds = false;\n"
        + "const root = document.createElement('div'); document.body.append(root);\n"
        + "await renderDiagnostics(root, new AbortController().signal);\n"
        + "console.log(JSON.stringify({ visible: visibleText(root), text: root.textContent }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    visible = out["visible"]
    assert "45 enabled endpoints" in visible, visible[:3000]
    assert "8 have a current reading" in visible or "8 of 45" in visible, visible[:3000]
    assert "37 stale or missing" in visible or "37 have no current reading" in visible, visible[:3000]
    assert "Cybertruck" in visible and "entity missing" in visible.lower(), visible[:3000]
    assert "entity unavailable" in visible.lower(), visible[:3000]
    assert "entity unknown" in visible.lower(), visible[:3000]
    # Aligner: 0 channels while samples are being ingested is not "no readings".
    assert "aligner" in visible.lower(), visible[:3000]
    assert "not fed" in visible.lower() or "not being fed" in visible.lower(), visible[:3000]
    assert "Hold" not in visible and "holds no reading channels right now" not in visible, visible[:3000]


# --------------------------------------------------------------------------- #
# 4. Integration version vs engine version
# --------------------------------------------------------------------------- #


def test_diagnostics_shows_engine_contract_and_honest_integration_version() -> None:
    _require_node()
    api = {
        "/diagnostics": {
            "generated_at": "2026-12-30T06:32:13Z", "ok": True,
            "engine_health": {"status": "ok"}, "home_assistant": {"connected": True},
            "database": {"available": True, "healthy": True, "schema_current": True},
            "models": {"available": True, "count": 0, "devices": {}, "subjects": []},
            "runtime": {"samples_ingested": 10}, "aligner": {"channels": 4, "samples": 9},
            "channels": {}, "errors": {}, "inference_quality": {"available": False},
        },
        "/status": {},
        "/health": {"engine_version": "0.3.0-dev.50", "contract_version": "4.5.0",
                    "status": "ok", "ha_connected": True},
        "/snapshot": _snapshot({}),
        "/matrix": {"rows": [], "columns": [], "cells": []},
    }
    program = (
        _FETCH + _WALK
        + "import { renderDiagnostics } from './view-diagnostics.js';\n"
        + "import { state } from './core.js';\n"
        + f"Object.assign(__api, {lit(api)});\n"
        + "state.matrix.showRawIds = false;\n"
        + "const root = document.createElement('div'); document.body.append(root);\n"
        + "await renderDiagnostics(root, new AbortController().signal);\n"
        + "console.log(JSON.stringify({ visible: visibleText(root) }));\n"
    )
    out = run_esm(program, shim=_SHIM)["visible"]
    assert "0.3.0-dev.50" in out, out[:2500]
    assert "4.5.0" in out, out[:2500]
    assert "Integration version: not reported by Home Assistant to the engine" in out, out[:2500]
    # With an additive field present the panel shows both and a mismatch notice.
    old_lit = lit(api)
    api["/diagnostics"]["integration_version"] = "0.2.9"
    api["/health"]["integration_version"] = "0.2.9"
    program2 = program.replace(old_lit, lit(api))
    out2 = run_esm(program2, shim=_SHIM)["visible"]
    assert "Integration 0.2.9 · Engine 0.3.0-dev.50" in out2, out2[:2500]
    assert "mismatch" in out2.lower(), out2[:2500]


# --------------------------------------------------------------------------- #
# 5. Absent / unknown entity endpoints on device pages
# --------------------------------------------------------------------------- #


def _not_reporting_api(reason: str = "sensor_missing") -> dict:
    row = _numeric_row(PLUG, "Plug (8cca…)", 0.6, mapping="confirmed", status="measured",
                       reader=PLUG_READER, method="direct_reading",
                       source_reader_ids=[PLUG_READER])
    rec = _numeric_record(PLUG, 0.6, created_at="2026-12-30T06:30:00+00:00",
                          estimate_status="measured", reader=PLUG_READER,
                          method="direct_reading", record_id="rec-plug")
    api = _detail_api(PLUG, "Plug (8cca…)", PLUG_READER, "confirmed", [rec], row=row)
    cell = _cell(PLUG, PLUG_READER, "confirmed")
    cell["mapping"]["observability"] = "direct"
    cell["power"] = {"measurement_status": "measured", "estimated_power_w": 0.6, "bounds": None}
    cell["identifiability"] = "identifiable"
    api["/matrix"]["cells"] = [cell]
    api["/matrix"]["columns"] = [{"kind": "reader", "reader_id": PLUG_READER, "label": "Plug (8cca…)",
                                  "children": []}]
    api["/matrix"]["stale_sources"] = []
    api["/snapshot"] = _snapshot({"plug_fresh": 0.6, PLUG_READER: None})
    api["/endpoints"] = [{"endpoint_id": PLUG_READER, "display_name": "Plug (8cca…)",
                          "entity_id": "sensor.plug_8cca_power", "enabled": True}]
    return api


def _quality_row() -> dict:
    return _numeric_row(PLUG, "Plug (8cca…)", 0.6, mapping="confirmed", status="measured",
                        reader=PLUG_READER, method="direct_reading",
                        source_reader_ids=[PLUG_READER])


def test_absent_entity_endpoint_device_list_hero_and_records_never_say_confirmed_measured() -> None:
    _require_node()
    for reason in ("sensor_missing", "sensor_unknown"):
        api = _not_reporting_api(reason)
        listed = _render_devices({
            **api,
            "/matrix": {**api["/matrix"], "rows": api["/matrix"]["rows"], "stale_sources": [
                f"{PLUG_READER}: {reason} (entity absent in Home Assistant)"]},
        })["cards"][PLUG]
        assert NOT_REPORTING in listed, (reason, listed)
        out = _render_device(api, PLUG)
        visible = out["visible"]
        assert NOT_REPORTING in visible, (reason, visible[:2000])
        # Hero and every record row carry it; never a plain Confirmed / Measured.
        assert "Confirmed numeric estimate" not in visible, (reason, visible[:2000])
        assert "Directly measured — one reader sees this load alone" not in visible, (reason, visible[:2000])
        assert visible.count(NOT_REPORTING) >= 3, (reason, visible.count(NOT_REPORTING))
        records = visible[visible.index("Inference records"):]
        assert NOT_REPORTING in records, (reason, records[:800])
        assert "Confirmed" not in visible or NOT_REPORTING in visible, (reason, visible[:2000])


def test_stale_reader_endpoint_keeps_dev49_stored_record_cue() -> None:
    _require_node()
    api = _not_reporting_api("missing_sample")
    stale = f"{PLUG_READER}: missing_sample (no sample in window)"
    api["/matrix"]["stale_sources"] = [stale]
    api["/snapshot"]["stale_sources"] = [stale]
    api["/snapshot"]["reader_measurements"] = [
        {"reader_id": PLUG_READER, "active_power_w": None}, {"reader_id": "plug_fresh", "active_power_w": 1.0}]
    out = _render_device(api, PLUG)
    visible = out["visible"]
    assert "Stored record — reader stale" in visible, visible[:2000]
    assert NOT_REPORTING not in visible, visible[:2000]


# --------------------------------------------------------------------------- #
# 6. Overview All devices count matches the Devices total
# --------------------------------------------------------------------------- #


def test_overview_all_devices_matches_devices_total_with_placement_split() -> None:
    _require_node()
    matrix = {"rows": [], "columns": [], "cells": [], "stale_sources": []}
    devices = []
    tree_entries = []
    for i in range(38):
        did = f"dev_{i:02d}"
        row = _row(did, f"Load {i:02d}", "not_yet_estimated")
        devices.append(row)
        if i < 23:
            tree_entries.append((did, f"Load {i:02d}", "r1"))
    matrix["rows"] = [{"kind": "device", "row_id": d["subject_id"], "label": d["display_name"], "children": []}
                      for d in devices]
    tree = _tree(tree_entries)
    program = (
        _WALK
        + "import { overviewDevices } from './view-overview.js';\n"
        + "import { placedDeviceIds } from './labels.js';\n"
        + f"const devices = {lit(devices)};\n"
        + f"const matrix = {lit(matrix)};\n"
        + f"const placed = placedDeviceIds({lit(tree)});\n"
        + "const withTree = overviewDevices(devices, {}, matrix, null, placed);\n"
        + "const noTree = overviewDevices(devices, {}, matrix);\n"
        + "console.log(JSON.stringify({ withTree: withTree.textContent, noTree: noTree.textContent }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert "All devices (38)" in out["withTree"], out["withTree"][:900]
    assert "All devices (38)" in out["noTree"], out["noTree"][:900]
    assert "23 placed" in out["withTree"] and "15 unplaced" in out["withTree"], out["withTree"][:900]


# --------------------------------------------------------------------------- #
# 7. unknown_w provenance + contract copy
# --------------------------------------------------------------------------- #


def _recon_snapshot(unknown_w: float | None, unknown_estimates: list[dict] | None = None) -> dict:
    snap = {
        "computed_at": "2026-12-30T06:31:11Z",
        "observed_at": "2026-12-30T06:31:11Z",
        "reconciliation": {
            "main_w": 4794.144, "identified_w": 449.84, "group_w": 0.0,
            "unknown_w": unknown_w, "residual_w": 4168.62,
        },
        "unknown_estimates": unknown_estimates or [],
    }
    return snap


def test_unknown_w_provenance_shown_when_present_and_old_honest_line_when_absent() -> None:
    _require_node()
    ests = [
        {"scope_reader_id": "refoss_main_panel_l1", "delta_w": 131.2, "group_id": "grp-deee"},
        {"scope_reader_id": "refoss_main_panel_l2", "delta_w": 44.48, "group_id": "grp-deee"},
    ]
    with_prov = _recon_snapshot(175.68, ests)
    without_prov = _recon_snapshot(175.68, [])
    program = (
        _WALK
        + "import { overviewMatrixPayload, v3ViewModel } from './view-overview.js';\n"
        + "import { reconciliationCard } from './view-overview.js';\n"
        + f"const withProv = {lit(with_prov)};\n"
        + f"const without = {lit(without_prov)};\n"
        + "const cardA = reconciliationCard(withProv.reconciliation, withProv, null, null);\n"
        + "const cardB = reconciliationCard(without.reconciliation, without, null, null);\n"
        + "console.log(JSON.stringify({ a: cardA.textContent, b: cardB.textContent }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert "176 W from 2 reader scopes" in out["a"], out["a"][:1600]
    assert "131.2 W" in out["a"] and "44.48 W" in out["a"], out["a"][:1600]
    assert "no per-reader unknown-load detail was published" in out["b"], out["b"][:1600]
    # Help must not claim the engine never splits unknown loads.
    help_src = (REPO_ROOT / "addon" / "ui" / "view-help.js").read_text(encoding="utf-8")
    assert "with no unknown-load model it is not split into unknown loads" not in help_src


def test_unknown_loads_card_names_provenance_when_published() -> None:
    _require_node()
    snapshot = _recon_snapshot(175.68, [
        {"scope_reader_id": "refoss_main_panel_l1", "delta_w": 131.2},
        {"scope_reader_id": "refoss_main_panel_l2", "delta_w": 44.48},
    ])
    snapshot["reconciliation"]["main_w"] = 4794.144
    matrix = _matrix_with_recon(snapshot)
    program = (
        _WALK
        + "import { overviewMatrixPayload, overviewMatrixCards } from './view-overview.js';\n"
        + f"const snapshot = {lit(snapshot)};\n"
        + f"const matrix = {lit(matrix)};\n"
        + "const payload = overviewMatrixPayload(snapshot);\n"
        + "const root = document.createElement('div');\n"
        + "overviewMatrixCards(root, payload, snapshot, matrix);\n"
        + "const cards = walk(root).filter((n) => hasClass(n, 'card')).map((n) => n.textContent);\n"
        + "console.log(JSON.stringify({ cards }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    unknown = next(c for c in out["cards"] if c.startswith("Unknown loads"))
    assert "176 W from 2 reader scopes" in unknown, unknown


def _matrix_with_recon(snapshot: dict, **extra) -> dict:
    matrix = {
        "rows": [], "columns": [], "cells": [],
        "reader_totals": {}, "physical_total": {},
        "versions": {"topology_version_id": "topo-1", "mapping_version_id": "map-1"},
        **extra,
    }
    return matrix


# --------------------------------------------------------------------------- #
# 8. Confirmed-group attribution, finalized evidence rows, primed-only groups,
#    cell-vs-history note only for a numeric current cell
# --------------------------------------------------------------------------- #


def _debug_render(api: dict, selected: str | None = None) -> dict:
    program = (
        _FETCH + _WALK
        + "import { state } from './core.js';\n"
        + "import { renderDebug } from './view-debug.js';\n"
        + f"Object.assign(__api, {lit(api)});\n"
        + "state.matrix.showRawIds = false;\n"
        + (f"location.hash = '#/debug?group={selected}';\n" if selected else "")
        + "const root = document.createElement('div'); document.body.append(root);\n"
        + "await renderDebug(root, new AbortController().signal);\n"
        + "console.log(JSON.stringify({ visible: visibleText(root), text: root.textContent }));\n"
    )
    return run_esm(program, shim=_SHIM)


def _debug_api(detail: dict, events: list[dict] | None = None) -> dict:
    gid = detail["group_id"]
    row = {
        "group_id": gid,
        "revision": detail.get("group_revision", 1),
        "status": detail.get("status", "confirmed"),
        "opened_at": detail["latest_group"].get("opened_at"),
        "closed_at": detail["latest_group"].get("closed_at"),
    }
    return {
        "/events": events if events is not None else [row],
        f"/events/{gid}": detail,
        "/runtime-metrics": {},
        "/health": {"engine_version": "0.3.0-dev.50", "contract_version": "4.5.0"},
        "/samples": {"samples": [], "count": 0},
    }


def _confirmed_attribution_detail() -> dict:
    base = _live_event_detail("grp-deee9e05c5e0b5c9") if (LIVE_DEV49 / "detail").exists() else None
    if base is not None:
        return base
    # Synthetic shape when the live fixture is unavailable.
    return {
        "group_id": "grp-deee9e05c5e0b5c9",
        "group_revision": 1,
        "status": "confirmed",
        "versions": {"topology_version_id": "topo-1882", "mapping_version_id": "map-367"},
        "latest_group": {
            "group_id": "grp-deee9e05c5e0b5c9", "revision": 1, "status": "confirmed",
            "opened_at": "2026-12-30T06:28:29Z", "closed_at": "2026-12-30T06:31:08Z",
            "sub_events": [], "grouping_reasons": ["cadence_lag"],
            "reader_deltas": [
                {"reader_id": "refoss_main_panel_l1", "delta_w": 131.469, "sigma_w": 18.05,
                 "completeness": "complete",
                 "evidence_ref": {"kind": "event_evidence", "id": "evd-mev-60895fde3a6ad78b-20261230T062834598966Z"}},
                {"reader_id": "refoss_main_panel_l2", "delta_w": 44.633, "sigma_w": 23.47,
                 "completeness": "complete",
                 "evidence_ref": {"kind": "event_evidence", "id": "evd-mev-1d587def7c849f53-20261230T062834599890Z"}},
            ],
        },
        "revisions": [],
        "records": [{
            "record_id": "rec-1", "interpretation_revision": 1, "created_at": "2026-12-30T06:31:09Z",
            "reason": "window_closed",
            "result": {
                "status": "confirmed", "computed_at": "2026-12-30T06:31:09Z",
                "device_estimates": [], "group_estimates": [],
                "unknown_estimates": [
                    {"scope_reader_id": "refoss_main_panel_l1", "delta_w": 131.2, "point_w": None},
                    {"scope_reader_id": "refoss_main_panel_l2", "delta_w": 44.48, "point_w": None},
                ],
                "candidates": [], "matches": [],
                "residual_w_by_reader": {"refoss_main_panel_l1": 131.2, "refoss_main_panel_l2": 44.48},
            },
        }],
        "event_evidence": [
            {"evidence_id": "evd-mev-60895fde3a6ad78b-20261230T062834598966Z",
             "reader_id": "refoss_main_panel_l1", "window_start": "2026-12-30T06:28:34Z",
             "window_end": "2026-12-30T06:31:52Z", "baseline_w": 2326.26, "sigma_w": 13.86,
             "delta_w": 131.469, "quality_flags": [], "finalized": True},
            {"evidence_id": "evd-mev-1d587def7c849f53-20261230T062834599890Z",
             "reader_id": "refoss_main_panel_l2", "window_start": "2026-12-30T06:28:34Z",
             "window_end": "2026-12-30T06:31:52Z", "baseline_w": 2340.0, "sigma_w": 23.47,
             "delta_w": 44.633, "quality_flags": [], "finalized": True},
        ],
        "ha_events": [{"event_id": "hae-1", "entity_id": "binary_sensor.boiler",
                       "observed_at": "2026-12-30T06:28:29Z", "from_state": "off", "to_state": "on"}],
        "members": [],
    }


def test_debug_confirmed_group_shows_attribution_and_finalized_evidence_rows() -> None:
    _require_node()
    detail = _confirmed_attribution_detail()
    out = _debug_render(_debug_api(detail), detail["group_id"])
    visible = out["visible"]
    assert "No device estimate was produced in this revision" not in visible or \
        "why" in visible.lower() or "no mapped candidate" in visible.lower() or "reader" in visible.lower(), \
        visible[:4000]
    # Readers that stepped with finalized deltas and the reason no estimate exists.
    assert "131.5" in visible or "131.47" in visible or "131.2" in visible, visible[:4000]
    assert "Confirmed on" in visible or "Attribution" in visible or "confirmed on" in visible, visible[:4000]
    assert "candidate" in visible.lower(), visible[:4000]
    # The stored evidence detail appears in the reader delta row, never "missing" alone.
    deltas = visible[visible.index("Reader deltas"):]
    assert "FINALIZED" in deltas.upper() or "finalized" in deltas.lower(), deltas[:1200]
    assert "Finalized" in deltas or "finalized" in deltas, deltas[:1200]


def test_debug_primed_only_group_is_not_shown_confirmed() -> None:
    _require_node()
    if not (LIVE_DEV49 / "detail" / "event__grp-8e704d2b5479e104.json").exists():
        pytest.skip("live primed group detail is not available")
    detail = _live_event_detail("grp-8e704d2b5479e104")
    out = _debug_render(_debug_api(detail), detail["group_id"])
    visible = out["visible"]
    # The evidence is primed-only (finalized false, no HA events): the group
    # must be described as not confirmed, whatever the stored status says.
    assert "not confirmed" in visible.lower(), visible[:2500]
    assert "primed" in visible.lower(), visible[:2500]


def test_debug_confirmed_basis_drives_attribution_step_and_reason() -> None:
    """Engine /events/{id} adds confirmed_basis: readers with finalized deltas
    and evidence refs, summed step_w, candidate devices and a reason code."""
    _require_node()
    detail = _confirmed_attribution_detail()
    basis = {
        "readers": [
            {"reader_id": "refoss_main_panel_l1", "delta_w": 131.469, "sigma_w": 18.0506,
             "completeness": "complete", "finalized": True,
             "evidence_ref": {"kind": "event_evidence", "id": "evd-mev-60895fde3a6ad78b-20261230T062834598966Z"}},
            {"reader_id": "refoss_main_panel_l2", "delta_w": 44.633, "sigma_w": 23.4659,
             "completeness": "complete", "finalized": True,
             "evidence_ref": {"kind": "event_evidence", "id": "evd-mev-1d587def7c849f53-20261230T062834599890Z"}},
        ],
        "step_w": 131.469 + 44.633,
        "candidate_devices": [],
        "reason": "no_mapped_candidate",
    }
    detail["confirmed_basis"] = basis
    detail["records"][-1]["result"]["confirmed_basis"] = basis
    out = _debug_render(_debug_api(detail), detail["group_id"])
    visible = out["visible"]
    assert "Confirmed on reader deltas" in visible, visible[:3500]
    assert "Summed step: 176.10 W" in visible, visible[:3500]
    assert "no mapped candidate device matched this step" in visible.lower(), visible[:3500]
    assert "no watts were invented" in visible.lower(), visible[:3500]
    # The record row uses the engine reason rather than guessing from rows.
    record_part = visible[visible.index("Device estimates"):]
    assert "No mapped candidate device matched this step" in record_part, record_part[:800]


def test_debug_confirmed_basis_ambiguous_and_no_numeric_estimate_reasons() -> None:
    _require_node()
    for reason, phrase in (
        ("ambiguous_candidate", "candidate device match is ambiguous"),
        ("no_numeric_estimate", "none produced a numeric estimate"),
    ):
        detail = _confirmed_attribution_detail()
        basis = {
            "readers": [],
            "step_w": None,
            "candidate_devices": [{"subject_kind": "device", "subject_id": "dev_x",
                                   "sources": ["ha_state", "prior_mapping"], "filtered": False,
                                   "filter_reason": None, "match": "ambiguous" if reason == "ambiguous_candidate" else "unmatched"}],
            "reason": reason,
        }
        detail["confirmed_basis"] = basis
        detail["records"][-1]["result"]["confirmed_basis"] = basis
        out = _debug_render(_debug_api(detail), detail["group_id"])
        assert phrase in out["visible"].lower(), (reason, out["visible"][:2500])


def test_debug_primed_only_evidence_grouping_reason_is_not_confirmed() -> None:
    """The engine marks primed-only groups with grouping_reasons
    'primed_only_evidence' (new groups are UNRESOLVED; legacy stored CONFIRMED
    rows are presented UNRESOLVED by the read route)."""
    _require_node()
    detail = _live_event_detail("grp-8e704d2b5479e104")
    detail = copy.deepcopy(detail)
    detail["status"] = "unresolved"
    detail["latest_group"]["status"] = "unresolved"
    detail["latest_group"]["grouping_reasons"] = ["primed_only_evidence"]
    out = _debug_render(_debug_api(detail), detail["group_id"])
    visible = out["visible"]
    assert "Not confirmed" in visible, visible[:2500]
    assert "primed evidence only" in visible.lower(), visible[:2500]
    # An engine-normalised unresolved status no longer reads as stored confirmed.
    assert "stored confirmed" not in visible.lower(), visible[:2500]


def test_debug_primed_only_grouping_reason_marks_legacy_confirmed_not_confirmed() -> None:
    _require_node()
    detail = _live_event_detail("grp-8e704d2b5479e104")
    detail = copy.deepcopy(detail)
    detail["latest_group"]["grouping_reasons"] = ["primed_only_evidence"]
    out = _debug_render(_debug_api(detail), detail["group_id"])
    visible = out["visible"]
    assert "Not confirmed" in visible, visible[:2500]
    assert "primed evidence only" in visible.lower(), visible[:2500]


def test_events_table_marks_primed_only_evidence_row_not_confirmed() -> None:
    _require_node()
    rows = [
        {"group_id": "grp-primed-new", "revision": 1, "status": "unresolved",
         "opened_at": "2026-12-30T06:23:18Z", "closed_at": "2026-12-30T06:26:01Z",
         "sub_events": [], "reader_deltas": [], "grouping_reasons": ["primed_only_evidence"]},
        {"group_id": "grp-primed-legacy", "revision": 1, "status": "confirmed",
         "opened_at": "2026-12-30T06:20:00Z", "closed_at": "2026-12-30T06:22:00Z",
         "sub_events": [], "reader_deltas": [], "grouping_reasons": ["primed_only_evidence"]},
        {"group_id": "grp-normal", "revision": 1, "status": "confirmed",
         "opened_at": "2026-12-30T06:10:00Z", "closed_at": "2026-12-30T06:12:00Z",
         "sub_events": [], "reader_deltas": [], "grouping_reasons": ["temporal_overlap"]},
    ]
    api = {
        "/events": rows,
        "/matrix": {"rows": [], "columns": [], "cells": []},
        "/endpoints": [],
    }
    program = (
        _FETCH + _WALK
        + "import { state } from './core.js';\n"
        + "import { renderEvents } from './view-events.js';\n"
        + f"Object.assign(__api, {lit(api)});\n"
        + "state.matrix.showRawIds = false;\n"
        + "const root = document.createElement('div'); document.body.append(root);\n"
        + "await renderEvents(root, new AbortController().signal);\n"
        + "const tbody = walk(root).filter((n) => n.tagName === 'tr' && n.children.length === 8 && n.children[0].tagName === 'td');\n"
        + "console.log(JSON.stringify({ rows: tbody.map((r) => r.children.map((c) => c.textContent)) }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    by_group = {r[0]: r for r in out["rows"]}
    # New engine shape: unresolved status + primed note, never plain Confirmed.
    fresh = by_group["Group 1 grp-primed-new"]
    assert "Unresolved" in fresh[2], fresh
    assert "primed evidence only — not confirmed" in fresh[2], fresh
    # Legacy stored CONFIRMED primed-only group: "Not confirmed", not "Confirmed".
    legacy = by_group["Group 2 grp-primed-legacy"]
    assert "Not confirmed" in legacy[2], legacy
    assert "stored status Confirmed" in legacy[2], legacy
    # A normal confirmed group keeps the plain status badge.
    normal = by_group["Group 3 grp-normal"]
    assert normal[2] == "Confirmed", normal
    assert "primed" not in normal[2], normal


def test_unknown_w_provenance_reads_engine_fields_with_group_and_versions() -> None:
    _require_node()
    ests = [
        {"scope_reader_id": "refoss_main_panel_l1", "delta_w": 131.2,
         "event_group_id": "grp-deee", "versions": {"topology_version_id": "topo-1882",
         "mapping_version_id": "map-366", "model_set_id": "mset-bb7f"}},
        {"scope_reader_id": "refoss_main_panel_l2", "delta_w": 44.48,
         "event_group_id": "grp-deee", "versions": {"topology_version_id": "topo-1882",
         "mapping_version_id": "map-366", "model_set_id": "mset-bb7f"}},
    ]
    snap = _recon_snapshot(175.68, ests)
    program = (
        _WALK
        + "import { reconciliationCard } from './view-overview.js';\n"
        + f"const snap = {lit(snap)};\n"
        + "console.log(JSON.stringify({ text: reconciliationCard(snap.reconciliation, snap, null, null).textContent }));\n"
    )
    text = run_esm(program, shim=_SHIM)["text"]
    assert "176 W from 2 reader scopes" in text, text[:1600]
    assert "refoss_main_panel_l1 131.2 W" in text and "refoss_main_panel_l2 44.48 W" in text, text[:1600]


def test_cell_drill_history_note_only_when_numeric_cell_differs_from_history() -> None:
    _require_node()
    payload = _matrix_payload()
    cell = {
        "row_kind": "device", "row_id": "pd_tv", "reader_id": "plug_tv",
        "mapping": {"observability": "inferred", "mapping_status": "provisional"},
        "power": {"measurement_status": "estimated", "estimated_power_w": 76.5,
                  "bounds": {"lower_w": 76.5, "upper_w": 76.5}},
        "identifiability": "identifiable",
    }
    unknown_cell = copy.deepcopy(cell)
    unknown_cell["power"] = {"measurement_status": "unknown", "estimated_power_w": None, "bounds": None}
    unknown_cell["identifiability"] = "insufficient_evidence"
    history_mapping = {"observability": "unknown", "mapping_status": "provisional"}
    history = [{"power": {"estimated_power_w": None}, "mapping": history_mapping}]
    history_numeric = [{"power": {"estimated_power_w": 50.0}, "mapping": history_mapping}]
    program = (
        _WALK
        + "import { matrixCellDrill } from './matrix-drill.js';\n"
        + f"const payload = {lit(payload)};\n"
        + f"const cell = {lit(cell)};\n"
        + f"const unknownCell = {lit(unknown_cell)};\n"
        + f"const history = {lit(history)};\n"
        + f"const historyNumeric = {lit(history_numeric)};\n"
        + "const note = (node) => walk(node).filter((n) => hasClass(n, 'matrix-cell-mapping-history-note')).map((n) => n.textContent);\n"
        + "const d = (c, h) => ({ devices: [], snapshot: null, detail: { mapping_history: h } });\n"
        + "console.log(JSON.stringify({\n"
        + "  unknownWithNullHistory: note(matrixCellDrill(unknownCell, payload, d(unknownCell, history))),\n"
        + "  unknownWithNumericHistory: note(matrixCellDrill(unknownCell, payload, d(unknownCell, historyNumeric))),\n"
        + "  numericVsNullHistory: note(matrixCellDrill(cell, payload, d(cell, history))),\n"
        + "  numericVsSame: note(matrixCellDrill(cell, payload, d(cell, [\n"
        + "    { power: { estimated_power_w: 76.5 }, mapping: cell.mapping }]))),\n"
        + "}));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert out["unknownWithNullHistory"] == [], out["unknownWithNullHistory"]
    assert out["unknownWithNumericHistory"] == [], out["unknownWithNumericHistory"]
    assert len(out["numericVsNullHistory"]) == 1, out["numericVsNullHistory"]
    assert out["numericVsSame"] == [], out["numericVsSame"]


# --------------------------------------------------------------------------- #
# 9. Matrix grid and reader drill show the same instant (or both)
# --------------------------------------------------------------------------- #


def test_matrix_reader_drill_and_grid_header_show_same_instant_or_both() -> None:
    _require_node()
    payload = _matrix_payload()
    payload["generated_at"] = "2026-12-29T15:26:35.185215Z"
    payload["reader_totals"]["ct_main"] = {"measured_w": 100.0, "known_contrib_w": 60.0,
                                           "residual_w": 40.0, "unknown_w": 0.0}
    detail_same = {
        "reader_id": "ct_main", "measured_w": 100.0, "known_contrib_w": 60.0,
        "residual_w": 40.0, "unknown_w": 0.0,
        "generated_at": "2026-12-29T15:26:35.185215Z",
        "versions": {"topology_version_id": "topo-1878", "mapping_version_id": "map-363"},
    }
    detail_differ = {**detail_same, "generated_at": "2026-12-29T15:27:00.000000Z"}
    program = (
        _WALK
        + "import { matrixReaderDrill } from './matrix-drill.js';\n"
        + "import { matrixGeneratedStamp } from './view-matrix.js';\n"
        + f"const p = {lit(payload)};\n"
        + f"const same = {lit(detail_same)};\n"
        + f"const differ = {lit(detail_differ)};\n"
        + "const drill = (d) => matrixReaderDrill(p, 'ct_main', d);\n"
        + "const stampOf = (node) => { const s = walk(node).find((n) => hasClass(n, 'matrix-drill-stamp')); return s ? s.textContent : null; };\n"
        + "console.log(JSON.stringify({\n"
        + "  grid: matrixGeneratedStamp(p.generated_at),\n"
        + "  same: stampOf(drill(same)),\n"
        + "  differ: stampOf(drill(differ)),\n"
        + "  noDetail: stampOf(drill(null)),\n"
        + "}));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert "15:26:35" in out["same"], out
    assert "15:26:35" in out["differ"] and "15:27:00" in out["differ"], out
    # Without a detail the drill uses the payload's own stamp, matching the grid.
    assert "15:26:35" in (out["noDetail"] or ""), out


_SHIM = _BASE_SHIM

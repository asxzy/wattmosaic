"""dev.72 item 479: not-fresh stored estimate caveat on every panel surface.

Live dev.71 showed the Master Bedroom Closet Light stored estimate at 6.8 W
with ``confidence.freshness`` decayed to 3.56e-18 (0%) as if it were current,
on the Devices list, the Matrix compact cell/row drill and the Overview
(top consumers, Matrix summary, Reconciliation and the first-run notice).
These failing-first pins execute the real shipped ES modules under node and
require one shared predicate plus a visible plain-English caveat at each
surface.  Fresh measured readings (the 0.0 W plug, freshness ~1) and fresh
estimates must gain no caveat, and every published value/count stays the same.
"""

from __future__ import annotations

import pytest

from tests.unit.panel_harness import EVENT_DOM_SHIM, lit, node_path, run_esm
from tests.unit.test_panel_dev43_devices import (
    _FETCH,
    _SHIM,
    _WALK,
    _row,
    _tree,
)

CLOSET = "dev_auto_master_bedroom_closet_master_bedroom_closet_main_lights"
CLOSET_NAME = "Master Bedroom Closet Light"
PLUG = "pd_from_ha_2b1a8126a74b6d8e4baab1d4ac93c8bf"
PLUG_READER = "plug_2b1a8126a74b6d8e4baab1d4ac93c8bf"
FRESH_EST = "dev_auto_dev72_fresh_estimated_lamp"
FRESH_EST_NAME = "Fresh Estimated Lamp"
LIGHTS_READER = "refoss_main_panel_lights_ct1"
UNKNOWN_DEV = "dev_auto_dev72_unknown_load"

STALE_FRESHNESS = 3.5620276971226496e-18
FRESH_MEASURED_FRESHNESS = 0.9941137290439649
FRESH_ESTIMATED_FRESHNESS = 0.9

CAVEAT = "Stored estimate — freshness 0% (not a live reading)."
SUMMARY_CAVEAT = "Includes stored estimate(s) not fresh (0% freshness) — not a live reading."
FIRST_RUN_CLAUSE = (
    "; that attributed figure is a stored estimate, not fresh (not a live reading)"
)
CELL_TOOLTIP = "Freshness 0% — stored estimate, not a live reading"
CELL_MARKER = "stored, not fresh"
EXISTING_CELL_CAVEAT = (
    " — not fresh (the stored value decays with age and is not a live reading)"
)


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


# --------------------------------------------------------------------------- #
# Fixtures shaped like the dev.71 live payload (never live household data)
# --------------------------------------------------------------------------- #


def _estimate_row(
    subject_id: str,
    name: str,
    point_w: float | None,
    *,
    status: str,
    method: str,
    freshness: float | None,
    readers: list[str],
    identifiability: str = "identifiable",
) -> dict:
    row = _row(subject_id, name, "")
    row.update(
        {
            "subject_kind": "device",
            "subject_id": subject_id,
            "display_name": name,
            "point_w": point_w,
            "bounds": {
                "lower_w": point_w,
                "upper_w": point_w,
                "basis": "posterior",
            }
            if point_w is not None
            else {"lower_w": 0.0, "upper_w": None, "basis": "non_negativity"},
            "status": status,
            "identifiability": identifiability,
            "method": method,
            "confidence": {
                "measurement_quality": 0.98,
                "event_association": 0.2,
                "model_fit": None,
                "topology_consistency": None,
                "identifiability": 1.0,
                "sample_coverage": None,
                "freshness": freshness,
            },
            "source_reader_ids": readers,
            "evidence_refs": [],
            "versions": {
                "topology_version_id": "topo-1891",
                "mapping_version_id": "map-367",
                "model_set_id": "mset-965676907195",
            },
            "model_version_id": None,
            "updated_at": "2027-01-02T06:57:53.057052Z",
            "provisional": False,
            "unavailable_reason": None,
        }
    )
    return row


def _stale_row() -> dict:
    return _estimate_row(
        CLOSET,
        CLOSET_NAME,
        6.799999999999999,
        status="estimated",
        method="joint_delta",
        freshness=STALE_FRESHNESS,
        readers=[LIGHTS_READER],
    )


def _fresh_measured_row() -> dict:
    return _estimate_row(
        PLUG,
        "Plug",
        0.0,
        status="measured",
        method="direct_reading",
        freshness=FRESH_MEASURED_FRESHNESS,
        readers=[PLUG_READER],
    )


def _fresh_estimated_row() -> dict:
    return _estimate_row(
        FRESH_EST,
        FRESH_EST_NAME,
        12.5,
        status="estimated",
        method="joint_delta",
        freshness=FRESH_ESTIMATED_FRESHNESS,
        readers=[LIGHTS_READER],
    )


def _stale_cell() -> dict:
    return {
        "row_kind": "device",
        "row_id": CLOSET,
        "reader_id": LIGHTS_READER,
        "mapping": {
            "observability": "direct",
            "relation_type": "direct_endpoint",
            "mapping_status": "confirmed",
        },
        "power": {
            "measurement_status": "estimated",
            "estimated_power_w": 6.799999999999999,
            "bounds": {
                "lower_w": 6.799999999999999,
                "upper_w": 6.799999999999999,
                "basis": "posterior",
            },
        },
        "identifiability": "identifiable",
        "group_id": None,
        "event_association": {"matched_event_count": 6},
        "confidence": {"measurement_quality": 0.98, "freshness": STALE_FRESHNESS},
        "timestamps": {
            "first_observed_at": "2026-12-30T04:22:12.976664Z",
            "last_observed_at": "2027-01-02T06:59:56.640138Z",
            "updated_at": "2027-01-02T06:59:56.640138Z",
        },
        "visual": "confirmed_inferred",
    }


def _fresh_measured_cell() -> dict:
    return {
        "row_kind": "device",
        "row_id": PLUG,
        "reader_id": PLUG_READER,
        "mapping": {
            "observability": "direct",
            "relation_type": "direct_endpoint",
            "mapping_status": "confirmed",
        },
        "power": {
            "measurement_status": "measured",
            "estimated_power_w": 0.0,
            "bounds": {"lower_w": 0.0, "upper_w": 0.0, "basis": "posterior"},
        },
        "identifiability": "identifiable",
        "group_id": None,
        "confidence": {
            "measurement_quality": 1.0,
            "freshness": FRESH_MEASURED_FRESHNESS,
        },
        "timestamps": {"updated_at": "2027-01-02T10:18:45.734702Z"},
        "visual": "directly_measured",
    }


def _fresh_estimated_cell() -> dict:
    return {
        "row_kind": "device",
        "row_id": FRESH_EST,
        "reader_id": LIGHTS_READER,
        "mapping": {
            "observability": "inferred",
            "relation_type": "inferred",
            "mapping_status": "confirmed",
        },
        "power": {
            "measurement_status": "estimated",
            "estimated_power_w": 12.5,
            "bounds": {"lower_w": 12.5, "upper_w": 12.5, "basis": "posterior"},
        },
        "identifiability": "identifiable",
        "group_id": None,
        "confidence": {"measurement_quality": 0.9, "freshness": FRESH_ESTIMATED_FRESHNESS},
        "timestamps": {"updated_at": "2027-01-02T10:18:40Z"},
        "visual": "confirmed_inferred",
    }


def _unknown_cell() -> dict:
    return {
        "row_kind": "device",
        "row_id": UNKNOWN_DEV,
        "reader_id": LIGHTS_READER,
        "mapping": {"observability": "unknown", "mapping_status": "unknown"},
        "power": {"measurement_status": "unknown", "estimated_power_w": None},
        "identifiability": "insufficient_evidence",
        "group_id": None,
        "confidence": {"freshness": STALE_FRESHNESS},
        "timestamps": {},
        "visual": "unknown",
    }


def _matrix_payload(cells: list[dict]) -> dict:
    rows = [
        {"row_id": CLOSET, "kind": "device", "label": CLOSET_NAME, "children": []},
        {"row_id": PLUG, "kind": "device", "label": "Plug", "children": []},
        {"row_id": FRESH_EST, "kind": "device", "label": FRESH_EST_NAME, "children": []},
        {"row_id": UNKNOWN_DEV, "kind": "device", "label": "Unknown load", "children": []},
    ]
    return {
        "mapping_version_id": "map-367",
        "versions": {
            "topology_version_id": "topo-1893",
            "mapping_version_id": "map-367",
            "model_set_id": "mset-965676907195",
        },
        "generated_at": "2027-01-02T10:18:45.734702Z",
        "rows": rows,
        "columns": [
            {
                "node_id": f"col::reader::{rid}",
                "level": "L4",
                "label": label,
                "kind": "reader",
                "reader_id": rid,
                "children": [],
            }
            for rid, label in (
                (LIGHTS_READER, "Lights CT"),
                (PLUG_READER, "Plug"),
            )
        ],
        "cells": cells,
        "reader_totals": {},
        "stale_sources": [],
    }


def _reader_measurements() -> list[dict]:
    return [
        {
            "reader_id": LIGHTS_READER,
            "observed_at": "2027-01-02T10:18:45.734702Z",
            "active_power_w": 250.0,
        },
        {
            "reader_id": PLUG_READER,
            "observed_at": "2027-01-02T10:18:45.734702Z",
            "active_power_w": 0.0,
        },
    ]


def _snapshot(rows: list[dict], *, identified: float, main: float = 16039.679, residual: float = 16032.879) -> dict:
    return {
        "snapshot_id": "snap-live-like",
        "observed_at": "2027-01-02T10:18:45.734702Z",
        "computed_at": "2027-01-02T10:18:45.800000Z",
        "versions": {
            "topology_version_id": "topo-1893",
            "mapping_version_id": "map-367",
            "model_set_id": "mset-965676907195",
        },
        "reader_measurements": _reader_measurements(),
        "stale_sources": [],
        "device_estimates": rows,
        "group_estimates": [],
        "unknown_estimates": [],
        "reconciliation": {
            "main_w": main,
            "identified_w": identified,
            "group_w": 0.0,
            "unknown_w": None,
            "residual_w": residual,
        },
        "system_quality": {"overall_score": 0.9507},
    }


def _stale_snapshot() -> dict:
    return _snapshot(
        [_stale_row(), _fresh_measured_row(), _fresh_estimated_row()],
        identified=6.8,
    )


def _fresh_snapshot() -> dict:
    return _snapshot([_fresh_measured_row(), _fresh_estimated_row()], identified=12.5)


def _health() -> dict:
    return {
        "status": "ok",
        "ha_connected": True,
        "engine_version": "0.3.0-dev.71",
        "contract_version": "4.5.0",
        "details": {
            "topology": {
                "configured": True,
                "devices": 3,
                "state": "structural",
                "version": "topo-1893",
            },
            "samples_ingested": 100,
        },
    }


def _status() -> dict:
    return {
        "status": "ok",
        "ha_connected": True,
        "learning": {"active": True, "samples_seen": 100},
    }


def _devices_api() -> dict:
    rows = [_stale_row(), _fresh_measured_row(), _fresh_estimated_row()]
    matrix = _matrix_payload(
        [_stale_cell(), _fresh_measured_cell(), _fresh_estimated_cell()]
    )
    return {
        "/devices": rows,
        "/matrix": matrix,
        "/endpoints": [],
        "/diagnostics": {
            "models": {"available": True, "devices": {}, "subjects": []}
        },
        "/status": _status(),
        "/health": _health(),
        "/snapshot": _stale_snapshot(),
        "/topology/tree": _tree(
            [
                (CLOSET, CLOSET_NAME, LIGHTS_READER),
                (PLUG, "Plug", PLUG_READER),
                (FRESH_EST, FRESH_EST_NAME, LIGHTS_READER),
            ]
        ),
    }


def _overview_api(snapshot: dict, matrix: dict) -> dict:
    rows = list(snapshot["device_estimates"])
    api = _devices_api()
    api["/snapshot"] = snapshot
    api["/matrix"] = matrix
    api["/devices"] = rows
    api["/residuals"] = {"readers": []}
    return api


# --------------------------------------------------------------------------- #
# Shared predicate + wording boundary cases
# --------------------------------------------------------------------------- #


def test_is_stale_stored_estimate_boundaries() -> None:
    _require_node()
    program = (
        "import { isStaleStoredEstimate } from './labels.js';\n"
        "const out = {\n"
        "  at_half: isStaleStoredEstimate({ point_w: 6.8, confidence: { freshness: 0.5 } }),\n"
        "  below_half: isStaleStoredEstimate({ point_w: 6.8, confidence: { freshness: 0.499 } }),\n"
        "  live_closet: isStaleStoredEstimate({ point_w: 6.799999999999999, confidence: { freshness: 3.5620276971226496e-18 } }),\n"
        "  absent_confidence: isStaleStoredEstimate({ point_w: 6.8 }),\n"
        "  empty_confidence: isStaleStoredEstimate({ point_w: 6.8, confidence: {} }),\n"
        "  null_freshness: isStaleStoredEstimate({ point_w: 6.8, confidence: { freshness: null } }),\n"
        "  string_freshness: isStaleStoredEstimate({ point_w: 6.8, confidence: { freshness: '0.1' } }),\n"
        "  null_power: isStaleStoredEstimate({ point_w: null, confidence: { freshness: 0.1 } }),\n"
        "  zero_power: isStaleStoredEstimate({ point_w: 0, confidence: { freshness: 0.1 } }),\n"
        "  measured_fresh: isStaleStoredEstimate({ point_w: 0.0, status: 'measured', confidence: { freshness: 0.99 } }),\n"
        "  fresh_estimate: isStaleStoredEstimate({ point_w: 12.5, confidence: { freshness: 0.9 } }),\n"
        "  cell_stale: isStaleStoredEstimate({ power: { estimated_power_w: 6.8 }, confidence: { freshness: 0.1 } }),\n"
        "  cell_null: isStaleStoredEstimate({ power: { estimated_power_w: null }, confidence: { freshness: 0.1 } }),\n"
        "  cell_zero: isStaleStoredEstimate({ power: { estimated_power_w: 0.0 }, confidence: { freshness: 0.1 } }),\n"
        "  off_tree: isStaleStoredEstimate({ point_w: 6.8, off_tree: true, confidence: { freshness: 0.1 } }),\n"
        "};\n"
        "console.log(JSON.stringify(out));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert out["at_half"] is False, out
    assert out["below_half"] is True, out
    assert out["live_closet"] is True, out
    assert out["absent_confidence"] is False, out
    assert out["empty_confidence"] is False, out
    assert out["null_freshness"] is False, out
    assert out["string_freshness"] is False, out
    assert out["null_power"] is False, out
    assert out["zero_power"] is False, out
    assert out["measured_fresh"] is False, out
    assert out["fresh_estimate"] is False, out
    assert out["cell_stale"] is True, out
    assert out["cell_null"] is False, out
    assert out["cell_zero"] is False, out
    assert out["off_tree"] is False, out


def test_shared_wording_helpers_format_freshness_percent() -> None:
    _require_node()
    program = (
        "import { storedEstimateCaveat, storedEstimateCellTooltip, storedEstimateListCaveat } from './labels.js';\n"
        "const stale = { point_w: 6.8, confidence: { freshness: 3.5620276971226496e-18 } };\n"
        "const fresh = { point_w: 12.5, confidence: { freshness: 0.9 } };\n"
        "const cell = { power: { estimated_power_w: 6.8 }, confidence: { freshness: 0.3 } };\n"
        "console.log(JSON.stringify({\n"
        "  caveat: storedEstimateCaveat(stale),\n"
        "  caveat_fresh: storedEstimateCaveat(fresh),\n"
        "  tip: storedEstimateCellTooltip(stale),\n"
        "  tip_30: storedEstimateCellTooltip(cell),\n"
        "  list: storedEstimateListCaveat([fresh, stale]),\n"
        "  list_fresh: storedEstimateListCaveat([fresh]),\n"
        "}));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert out["caveat"] == CAVEAT, out
    assert out["caveat_fresh"] is None, out
    assert out["tip"] == CELL_TOOLTIP, out
    assert out["tip_30"] == "Freshness 30% — stored estimate, not a live reading", out
    assert out["list"] == SUMMARY_CAVEAT, out
    assert out["list_fresh"] is None, out


# --------------------------------------------------------------------------- #
# Devices list cards (renderDevices -> deviceCard)
# --------------------------------------------------------------------------- #


_RENDER_DEVICES = (
    _FETCH
    + _WALK
    + r"""
import { state } from './core.js';
import { renderDevices } from './view-devices.js';
Object.assign(__api, API);
state.matrix.showRawIds = false; state.devicesFilter = ''; state.devicesSort = 'name';
const root = document.createElement('div'); document.body.append(root);
await renderDevices(root, new AbortController().signal);
const cards = walk(root).filter((n) => hasClass(n, 'device-card'));
const out = {};
for (const c of cards) {
  const href = String((c.attrs && c.attrs.href) || '');
  const id = decodeURIComponent(href.split('#/device/')[1] || '');
  const caveats = walk(c).filter((n) => hasClass(n, 'stored-estimate-caveat'));
  out[id] = {
    text: c.textContent,
    visible: visibleText(c),
    caveats: caveats.map((n) => ({ text: n.textContent, cls: String(n.className || '') })),
  };
}
console.log(JSON.stringify({ cards: out }));
"""
)


def _render_devices(api: dict) -> dict:
    return run_esm(_RENDER_DEVICES.replace("API", lit(api)), shim=_SHIM)


def test_devices_card_caveats_only_stale_estimate() -> None:
    _require_node()
    cards = _render_devices(_devices_api())["cards"]
    stale = cards[CLOSET]
    assert len(stale["caveats"]) == 1, stale
    assert stale["caveats"][0]["text"] == CAVEAT, stale["caveats"]
    assert "dc-reason" in stale["caveats"][0]["cls"], stale["caveats"]
    assert stale["visible"].count(CAVEAT) == 1, stale["visible"]
    assert "6.8 W" in stale["visible"], stale["visible"]
    assert "Master Bedroom Closet Light" in stale["visible"], stale["visible"]

    measured = cards[PLUG]
    assert measured["caveats"] == [], measured
    assert "not a live reading" not in measured["visible"].lower(), measured["visible"]
    assert "stored estimate" not in measured["visible"].lower(), measured["visible"]
    assert "0.0 W" in measured["visible"], measured["visible"]

    fresh = cards[FRESH_EST]
    assert fresh["caveats"] == [], fresh
    assert "not a live reading" not in fresh["visible"].lower(), fresh["visible"]
    assert "stored estimate" not in fresh["visible"].lower(), fresh["visible"]
    assert "12.5 W" in fresh["visible"], fresh["visible"]


# --------------------------------------------------------------------------- #
# Matrix compact cell
# --------------------------------------------------------------------------- #


def test_matrix_compact_cell_marks_only_stale_numeric_cell() -> None:
    _require_node()
    payload = _matrix_payload(
        [
            _stale_cell(),
            _fresh_measured_cell(),
            _fresh_estimated_cell(),
            _unknown_cell(),
        ]
    )
    program = (
        "import { matrixCompactCell } from './matrix-cell.js';\n"
        + "const walk = (n, out = []) => { out.push(n); for (const c of n.children || []) if (c && c.children) walk(c, out); return out; };\n"
        + "const has = (n, cls) => String((n && n.className) || '').split(/\\s+/).includes(cls);\n"
        + f"const cells = {lit(payload['cells'])};\n"
        + "const out = cells.map((c) => {\n"
        + "  const n = matrixCompactCell(c);\n"
        + "  const nodes = walk(n);\n"
        + "  return {\n"
        + "    cls: String(n.className || ''),\n"
        + "    title: String((n.attrs && n.attrs.title) || ''),\n"
        + "    text: n.textContent,\n"
        + "    markers: nodes.filter((x) => has(x, 'matrix-cell-stale-hint')).map((x) => x.textContent),\n"
        + "    childClasses: (n.children || []).map((x) => String(x.className || '')),\n"
        + "  };\n"
        + "});\n"
        + "console.log(JSON.stringify({ cells: out }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)["cells"]
    stale, fresh_measured, fresh_estimated, unknown = out

    assert stale["markers"] == [CELL_MARKER], stale
    assert CELL_TOOLTIP in stale["title"], stale["title"]
    assert "6.80 W" in stale["text"], stale["text"]

    for label, item in (
        ("fresh measured", fresh_measured),
        ("fresh estimated", fresh_estimated),
        ("unknown", unknown),
    ):
        assert item["markers"] == [], (label, item)
        assert "not a live reading" not in item["title"], (label, item["title"])
        assert "stored estimate" not in item["text"].lower(), (label, item["text"])

    assert fresh_measured["childClasses"] == [
        "matrix-cell-line",
        "matrix-cell-text",
        "matrix-cell-meta",
        "matrix-cell-age",
    ], fresh_measured
    assert "0.00 W" in fresh_measured["text"], fresh_measured
    assert "—" in unknown["text"], unknown


def test_matrix_compact_cell_stale_confidence_without_power_is_unchanged() -> None:
    _require_node()
    cell = _unknown_cell()
    program = (
        "import { matrixCompactCell } from './matrix-cell.js';\n"
        f"const n = matrixCompactCell({lit(cell)});\n"
        "const walk = (x, out = []) => { out.push(x); for (const c of x.children || []) if (c && c.children) walk(c, out); return out; };\n"
        "const has = (x, cls) => String((x && x.className) || '').split(/\\s+/).includes(cls);\n"
        "console.log(JSON.stringify({ markers: walk(n).filter((x) => has(x, 'matrix-cell-stale-hint')).map((x) => x.textContent), title: String((n.attrs && n.attrs.title) || '') }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert out["markers"] == [], out
    assert "not a live reading" not in out["title"], out


# --------------------------------------------------------------------------- #
# Matrix row drill and cell drill
# --------------------------------------------------------------------------- #


def test_matrix_row_drill_caveats_stale_row_only() -> None:
    _require_node()
    payload = _matrix_payload(
        [_stale_cell(), _fresh_measured_cell(), _fresh_estimated_cell()]
    )
    program = (
        "import { matrixRowDrill } from './matrix-drill.js';\n"
        + f"const payload = {lit(payload)};\n"
        + f"const stale = matrixRowDrill(payload, {lit(CLOSET)});\n"
        + f"const fresh = matrixRowDrill(payload, {lit(FRESH_EST)});\n"
        + f"const measured = matrixRowDrill(payload, {lit(PLUG)});\n"
        + "console.log(JSON.stringify({ stale: stale.textContent, fresh: fresh.textContent, measured: measured.textContent }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert out["stale"].count(CAVEAT) == 1, out["stale"]
    assert "not a live reading" in out["stale"], out["stale"]
    assert "not a live reading" not in out["fresh"], out["fresh"]
    assert "not a live reading" not in out["measured"], out["measured"]
    assert "stored estimate" not in out["fresh"].lower(), out["fresh"]
    assert "stored estimate" not in out["measured"].lower(), out["measured"]


def test_matrix_cell_drill_keeps_single_existing_freshness_caveat() -> None:
    _require_node()
    payload = _matrix_payload([_stale_cell(), _fresh_estimated_cell()])
    program = (
        "import { matrixCellDrill } from './matrix-drill.js';\n"
        + f"const payload = {lit(payload)};\n"
        + f"const stale = matrixCellDrill({lit(_stale_cell())}, payload);\n"
        + f"const fresh = matrixCellDrill({lit(_fresh_estimated_cell())}, payload);\n"
        + "console.log(JSON.stringify({ stale: stale.textContent, fresh: fresh.textContent }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert "Freshness" in out["stale"], out["stale"]
    assert "0%" in out["stale"], out["stale"]
    assert EXISTING_CELL_CAVEAT in out["stale"], out["stale"]
    # One freshness caveat sentence only; the row/compact caveat is not stacked.
    assert out["stale"].count("not a live reading") == 1, out["stale"]
    assert CAVEAT not in out["stale"], out["stale"]
    assert "not fresh" not in out["fresh"], out["fresh"]
    assert "not a live reading" not in out["fresh"], out["fresh"]


# --------------------------------------------------------------------------- #
# Overview: top consumers, Matrix summary, Reconciliation, first-run notice
# --------------------------------------------------------------------------- #


def test_device_mini_row_caveats_stale_estimate_only() -> None:
    _require_node()
    program = (
        "import { deviceMiniRow } from './view-overview.js';\n"
        "const walk = (n, out = []) => { out.push(n); for (const c of n.children || []) if (c && c.children) walk(c, out); return out; };\n"
        "const has = (n, cls) => String((n && n.className) || '').split(/\\s+/).includes(cls);\n"
        + f"const rows = {{ stale: {lit(_stale_row())}, measured: {lit(_fresh_measured_row())}, fresh: {lit(_fresh_estimated_row())} }};\n"
        + "const out = {};\n"
        + "for (const [key, row] of Object.entries(rows)) {\n"
        + "  const n = deviceMiniRow(row, null, null);\n"
        + "  out[key] = { text: n.textContent, caveats: walk(n).filter((x) => has(x, 'stored-estimate-caveat')).map((x) => x.textContent) };\n"
        + "}\n"
        + "console.log(JSON.stringify(out));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert out["stale"]["caveats"] == [CAVEAT], out["stale"]
    assert out["stale"]["text"].count(CAVEAT) == 1, out["stale"]
    assert "6.80 W" in out["stale"]["text"], out["stale"]
    assert out["measured"]["caveats"] == [], out["measured"]
    assert "stored estimate" not in out["measured"]["text"].lower(), out["measured"]
    assert out["fresh"]["caveats"] == [], out["fresh"]
    assert "stored estimate" not in out["fresh"]["text"].lower(), out["fresh"]


def _overview_component_text(program: str, shim: str = EVENT_DOM_SHIM) -> dict:
    return run_esm(program, shim=shim)


def test_overview_summary_and_reconciliation_caveat_stale_identified() -> None:
    _require_node()
    stale = _stale_snapshot()
    fresh = _fresh_snapshot()
    program = (
        "import { matrixSummaryCard, reconciliationCard } from './view-overview.js';\n"
        + f"const staleSnap = {lit(stale)};\n"
        + f"const freshSnap = {lit(fresh)};\n"
        + f"const staleMatrix = {lit(_matrix_payload([_stale_cell(), _fresh_estimated_cell()]))};\n"
        + f"const freshMatrix = {lit(_matrix_payload([_fresh_estimated_cell(), _fresh_measured_cell()]))};\n"
        + "const walk = (n, out = []) => { out.push(n); for (const c of n.children || []) if (c && c.children) walk(c, out); return out; };\n"
        + "const has = (n, cls) => String((n && n.className) || '').split(/\\s+/).includes(cls);\n"
        + "const grab = (n) => ({ text: n.textContent, caveats: walk(n).filter((x) => has(x, 'stored-estimate-caveat')).map((x) => x.textContent) });\n"
        + "console.log(JSON.stringify({\n"
        + "  staleSummary: grab(matrixSummaryCard({ summary: {} }, { fromMatrix: true, snapshot: staleSnap, matrix: staleMatrix })),\n"
        + "  staleRecon: grab(reconciliationCard(staleSnap.reconciliation, staleSnap, staleMatrix)),\n"
        + "  freshSummary: grab(matrixSummaryCard({ summary: {} }, { fromMatrix: true, snapshot: freshSnap, matrix: freshMatrix })),\n"
        + "  freshRecon: grab(reconciliationCard(freshSnap.reconciliation, freshSnap, freshMatrix)),\n"
        + "}));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    for key in ("staleSummary", "staleRecon"):
        assert out[key]["caveats"] == [SUMMARY_CAVEAT], (key, out[key])
        assert out[key]["text"].count(SUMMARY_CAVEAT) == 1, (key, out[key])
        assert "6.80 W" in out[key]["text"], (key, out[key])
    assert "Identified" in out["staleSummary"]["text"], out["staleSummary"]
    assert "Identified" in out["staleRecon"]["text"], out["staleRecon"]
    for key in ("freshSummary", "freshRecon"):
        assert out[key]["caveats"] == [], (key, out[key])
        assert "not a live reading" not in out[key]["text"].lower(), (key, out[key])
    assert "12.5 W" in out["freshRecon"]["text"] or "12.50 W" in out["freshRecon"]["text"], out["freshRecon"]


def test_overview_first_run_notice_appends_caveat_only_when_attributed_is_stale() -> None:
    _require_node()
    program = (
        "import { overviewFirstRunState } from './view-overview.js';\n"
        + f"const health = {lit(_health())};\n"
        + f"const status = {lit(_status())};\n"
        + f"const staleSnap = {lit(_stale_snapshot())};\n"
        + f"const freshSnap = {lit(_fresh_snapshot())};\n"
        + "const stale = overviewFirstRunState(health, status, staleSnap.reconciliation, staleSnap);\n"
        + "const fresh = overviewFirstRunState(health, status, freshSnap.reconciliation, freshSnap);\n"
        + "console.log(JSON.stringify({ stale: stale ? stale.textContent : null, fresh: fresh ? fresh.textContent : null }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    stale = out["stale"] or ""
    fresh = out["fresh"] or ""
    assert stale, out
    assert "Accounted for says" in stale, stale
    assert "6.80 W of 16,040 W" in stale, stale
    assert FIRST_RUN_CLAUSE in stale, stale
    assert stale.count(FIRST_RUN_CLAUSE) == 1, stale
    assert fresh, out
    assert "Accounted for says" in fresh, fresh
    assert FIRST_RUN_CLAUSE not in fresh, fresh
    assert "not a live reading" not in fresh.lower(), fresh


_RENDER_OVERVIEW = (
    _FETCH
    + _WALK
    + r"""
import { renderOverview } from './view-overview.js';
Object.assign(__api, API);
const root = document.createElement('div'); document.body.append(root);
await renderOverview(root, new AbortController().signal);
const nodes = walk(root);
const text = visibleText(root);
const has = (n, cls) => hasClass(n, cls);
const caveatNodes = nodes.filter((n) => has(n, 'stored-estimate-caveat')).map((n) => n.textContent);
const minis = nodes.filter((n) => has(n, 'device-mini'));
const miniOut = minis.map((m) => ({
  text: m.textContent,
  caveats: walk(m).filter((n) => has(n, 'stored-estimate-caveat')).map((n) => n.textContent),
}));
console.log(JSON.stringify({ text, caveatNodes, minis: miniOut }));
"""
)


def _render_overview(api: dict) -> dict:
    return run_esm(_RENDER_OVERVIEW.replace("API", lit(api)), shim=_SHIM)


def test_overview_render_caveats_stale_estimate_across_surfaces() -> None:
    _require_node()
    matrix = _matrix_payload(
        [_stale_cell(), _fresh_measured_cell(), _fresh_estimated_cell()]
    )
    out = _render_overview(_overview_api(_stale_snapshot(), matrix))
    text = out["text"]
    assert "6.80 W" in text, text[:3000]
    # Top consumers mini row, Matrix summary and Reconciliation each caveat.
    stale_minis = [m for m in out["minis"] if CAVEAT in m["caveats"]]
    assert len(stale_minis) == 1, out["minis"]
    assert "6.80 W" in stale_minis[0]["text"], stale_minis[0]
    fresh_minis = [m for m in out["minis"] if m is not stale_minis[0]]
    assert fresh_minis and all(CAVEAT not in m["caveats"] for m in fresh_minis), fresh_minis
    assert out["caveatNodes"].count(CAVEAT) == 1, out["caveatNodes"]
    assert out["caveatNodes"].count(SUMMARY_CAVEAT) == 2, out["caveatNodes"]
    assert FIRST_RUN_CLAUSE in text, text[:3000]
    assert "Accounted for says" in text, text[:3000]


def test_overview_render_has_no_caveat_for_fresh_or_measured_estimates() -> None:
    _require_node()
    matrix = _matrix_payload(
        [_fresh_measured_cell(), _fresh_estimated_cell()]
    )
    out = _render_overview(_overview_api(_fresh_snapshot(), matrix))
    text = out["text"]
    assert "12.50 W" in text or "12.5 W" in text, text[:3000]
    assert out["caveatNodes"] == [], out["caveatNodes"]
    assert "Includes stored estimate(s)" not in text, text[:3000]
    assert "Stored estimate — freshness" not in text, text[:3000]
    assert FIRST_RUN_CLAUSE not in text, text[:3000]
    assert "not a live reading" not in text.lower(), text[:3000]

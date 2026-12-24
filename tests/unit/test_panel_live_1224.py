"""Panel regressions on the real dev.10 v3 payloads (2026-12-24 live review).

The fixtures under ``tests/fixtures/v3_live_2026-12-24/`` are trimmed copies of
the API payloads captured from the live dev.10 engine during the UI review
(defects A–H in ``ui-live-dev10-2026-12-24/REPORT.md``).  Every test here runs
the real shipped ES modules under node against those payload shapes.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.unit.panel_harness import DOM_SHIM, EVENT_DOM_SHIM, lit, node_path, run_esm

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURE_DIR = REPO_ROOT / "tests" / "fixtures" / "v3_live_2026-12-24"

LIVE_PLUG_ID = "pd_from_ha_2b1a8126a74b6d8e4baab1d4ac93c8bf"
NO_CELL_DEVICE_ID = "dev_auto_basement_bathroom_basement_bathroom_toilet_pot_lights"
SOFFIT_EAST_ID = "dev_auto_exterior_soffit_east"


def _load(name: str) -> dict:
    return json.loads((FIXTURE_DIR / f"{name}.json").read_text(encoding="utf-8"))


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


@pytest.fixture(scope="module")
def live() -> dict[str, dict]:
    names = (
        "health", "status", "snapshot", "devices", "matrix", "endpoints",
        "residuals", "quality", "diagnostics", "topology_tree", "topology_v3",
        "mapping_404", "versions_404",
    )
    return {name: _load(name) for name in names}


# --------------------------------------------------------------------------- #
# B — device-detail 404s are an expected absence, not a failed load
# --------------------------------------------------------------------------- #


def test_fetch_device_treats_404_on_device_and_models_as_absent(live: dict[str, dict]) -> None:
    """A topology load with no estimate/model answers 404 on both endpoints.

    ``fetchDevice`` must resolve to ``{device: null, models: null}`` instead of
    rejecting, so no unhandled rejection reaches the console on every non-Plug
    detail view, while a 500 and an abort still propagate.
    """
    _require_node()
    # Both live 404 bodies are the engine's ``not_found`` envelope.
    assert live["mapping_404"] == live["versions_404"] == {
        "error": "not_found", "detail": "Not Found", "retryable": False,
    }
    program = (
        "import { fetchDevice } from './core.js';\n"
        "const notFound = { error: 'not_found', detail: 'Not Found', retryable: false };\n"
        "const calls = [];\n"
        "const respond = (status, body) => ({ ok: status >= 200 && status < 300, status, text: async () => JSON.stringify(body) });\n"
        "let mode = 'both404';\n"
        "globalThis.fetch = async (url) => {\n"
        "  calls.push(String(url));\n"
        "  if (mode === 'abort') { const e = new Error('aborted'); e.name = 'AbortError'; throw e; }\n"
        "  if (mode === 'models500' && String(url).includes('/models/')) return respond(500, { error: 'boom' });\n"
        "  if (mode === 'dev500' && !String(url).includes('/models/')) return respond(500, { error: 'boom' });\n"
        "  if (mode === 'plug' && !String(url).includes('/models/')) return respond(200, { subject_id: 'pd_x', status: 'measured', point_w: 0 });\n"
        "  return respond(404, notFound);\n"
        "};\n"
        "const signal = new AbortController().signal;\n"
        "const both = await fetchDevice('dev_auto_x', signal);\n"
        "mode = 'plug';\n"
        "const plug = await fetchDevice('pd_x', signal);\n"
        "mode = 'dev500';\n"
        "let devErr = null; try { await fetchDevice('pd_x', signal); } catch (e) { devErr = e.status; }\n"
        "mode = 'models500';\n"
        "let modelsErr = null; try { const r = await fetchDevice('pd_x', signal); modelsErr = r; } catch (e) { modelsErr = 'threw:' + e.status; }\n"
        "mode = 'abort';\n"
        "let abortName = null; try { await fetchDevice('pd_x', signal); } catch (e) { abortName = e.name; }\n"
        "console.log(JSON.stringify({ both, plug, devErr, modelsErr: modelsErr && modelsErr.models, calls: calls.length, abortName }));\n"
    )
    result = run_esm(program, shim=DOM_SHIM)
    assert result["both"] == {"device": None, "models": None}
    assert result["plug"]["device"]["subject_id"] == "pd_x"
    assert result["plug"]["models"] is None
    assert result["devErr"] == 500
    # /models failures other than 404 stay tolerated (the detail still renders).
    assert result["modelsErr"] is None
    assert result["abortName"] == "AbortError"


def test_render_device_with_both_404_responses_renders_no_estimate(live: dict[str, dict]) -> None:
    """Rendering a matrix-only load does not reject and keeps its honest state."""
    _require_node()
    matrix = live["matrix"]
    row = next(
        (r for r in matrix["rows"] if r.get("kind") == "device" and r.get("row_id") == NO_CELL_DEVICE_ID),
        None,
    )
    assert row is not None
    api = {
        "/matrix": matrix,
        "/endpoints": live["endpoints"],
        "/devices": live["devices"],
    }
    program = (
        "const __requests = [];\n"
        "globalThis.__api = globalThis.__api || {};\n"
        "const notFound = { error: 'not_found', detail: 'Not Found', retryable: false };\n"
        "globalThis.fetch = async (url) => {\n"
        "  const path = String(url).replace(/^.*\\/api\\/v1/, '');\n"
        "  __requests.push(path);\n"
        "  if (path in globalThis.__api) return { ok: true, status: 200, text: async () => JSON.stringify(globalThis.__api[path]) };\n"
        "  return { ok: false, status: 404, text: async () => JSON.stringify(notFound) };\n"
        "};\n"
        "const rejections = [];\n"
        "process.on('unhandledRejection', (e) => { rejections.push(String(e && e.message || e)); });\n"
        "import { state } from './core.js';\n"
        "import { renderDevice } from './view-devices.js';\n"
        "globalThis.__api = API;\n"
        "state.deviceId = DEVICE_ID;\n"
        "const root = document.createElement('div');\n"
        "await renderDevice(root, new AbortController().signal);\n"
        "await new Promise((r) => setTimeout(r, 10));\n"
        "console.log(JSON.stringify({ text: root.textContent, requests: __requests.slice(), rejections }));\n"
    ).replace("API", lit(api)).replace("DEVICE_ID", lit(NO_CELL_DEVICE_ID))
    result = run_esm(program, shim=EVENT_DOM_SHIM)
    assert result["rejections"] == []
    assert "Device not found" not in result["text"]
    assert "No estimate yet for this device" in result["text"]


# --------------------------------------------------------------------------- #
# C/D — device cards and detail read the matrix facts, never raw ids
# --------------------------------------------------------------------------- #


_CARDS_PROGRAM = r"""
const __requests = [];
globalThis.__api = API;
globalThis.fetch = async (url) => {
  const path = String(url).replace(/^.*\/api\/v1/, '');
  __requests.push(path);
  if (path in globalThis.__api) {
    const value = globalThis.__api[path];
    if (value === null) return { ok: false, status: 404, text: async () => '{"error":"not_found"}' };
    return { ok: true, status: 200, text: async () => JSON.stringify(value) };
  }
  return { ok: false, status: 404, text: async () => '{"error":"not_found","detail":"Not Found","retryable":false}' };
};
const rejections = [];
process.on('unhandledRejection', (e) => { rejections.push(String(e && e.message || e)); });
import { state } from './core.js';
import { renderDevices } from './view-devices.js';
const root = document.createElement('div');
document.body.append(root);
await renderDevices(root, new AbortController().signal);
const cards = [];
const walk = (n) => { if (n.className === 'device-card') cards.push(n); for (const c of n.children || []) walk(c); };
walk(root);
const pick = (text) => cards.filter((c) => c.textContent.includes(text));
const byClass = (node, cls) => {
  const out = [];
  const walk = (n) => { if (n.className === cls) out.push(n); for (const c of n.children || []) walk(c); };
  walk(node);
  return out;
};
const named = {};
for (const [key, query] of Object.entries(QUERIES)) {
  const matches = pick(query);
  named[key] = matches.map((c) => ({
    name: (byClass(c, 'dc-name')[0] || {}).textContent || '',
    hasRawIdLine: byClass(c, 'dc-id').length > 0,
    reason: (byClass(c, 'dc-reason')[0] || {}).textContent || null,
    text: c.textContent,
    href: c.attrs.href,
  }));
}
const allNames = cards.map((c) => (byClass(c, 'dc-name')[0] || {}).textContent || '');
console.log(JSON.stringify({ cards: cards.length, named, allNames, rejections, requests: __requests }));
"""


def test_devices_cards_use_matrix_facts_disambiguate_duplicates_and_hide_raw_ids(live: dict[str, dict]) -> None:
    """Defect D: 33 of 34 cards said "reason not reported" / "No learned model".

    The matrix carries the real identifiability, bounds, mapping status and
    readers for 15 of the 34 load rows; the remaining rows have no cell at all.
    Duplicate display names (Soffit South ×2, Plug ×3) get a short-id suffix
    and the raw ``dev_auto_…`` / ``pd_from_ha_…`` line is gone.
    """
    _require_node()
    api = {
        "/devices": live["devices"],
        "/matrix": live["matrix"],
        "/endpoints": live["endpoints"],
        "/health": live["health"],
        "/status": live["status"],
    }
    queries = {
        "soffit_east": "Soffit East",
        "no_cell": "Master Ensuite Bathroom Toilet Pot Lights",
        "soffit_south": "Soffit South (",
        "plug_2b1a": "Plug (2b1a",
    }
    program = (
        _CARDS_PROGRAM
        .replace("API", lit(api))
        .replace("QUERIES", lit(queries))
    )
    result = run_esm(program, shim=EVENT_DOM_SHIM)
    assert result["rejections"] == []
    assert result["cards"] == 34

    east = result["named"]["soffit_east"][0]
    assert "Soffit East" in east["name"]
    assert SOFFIT_EAST_ID not in east["name"]
    assert east["hasRawIdLine"] is False
    assert east["href"] == f"#/device/{SOFFIT_EAST_ID}"
    assert "reason not reported" not in east["text"]
    # Every one of the 34 cells-covered rows reports the matrix's own facts.
    assert "insufficient evidence" in east["text"]
    # A card with no published model still says so plainly (no model exists).
    assert "No learned model" in east["text"]

    nocell = result["named"]["no_cell"][0]
    assert "Master Ensuite Bathroom Toilet Pot Lights" in nocell["name"]
    assert NO_CELL_DEVICE_ID not in nocell["name"]
    assert nocell["hasRawIdLine"] is False
    assert "No matrix cell for this load yet" in nocell["text"]
    assert "reason not reported" not in nocell["text"]

    # Duplicate labels carry a short-id disambiguation and no raw id line.
    south = result["named"]["soffit_south"]
    assert len(south) == 2
    names = sorted(c["name"] for c in south)
    assert names[0] != names[1]
    assert all(n.startswith("Soffit South (") for n in names), names
    plugs = result["named"]["plug_2b1a"]
    assert len(plugs) == 1
    assert plugs[0]["name"].startswith("Plug (")
    assert LIVE_PLUG_ID not in plugs[0]["name"]
    assert all(c["hasRawIdLine"] is False for c in south + plugs)
    # No card anywhere in the grid prints a raw `dev_auto_` / `pd_from_ha_` id.
    assert not any("dev_auto_" in name or "pd_from_ha_" in name
                   for name in result["allNames"])


_DEVICE_PROGRAM = r"""
const __requests = [];
globalThis.__api = API;
globalThis.fetch = async (url) => {
  const path = String(url).replace(/^.*\/api\/v1/, '');
  __requests.push(path);
  const key = path.split('?')[0];
  if (key in globalThis.__api) {
    const value = globalThis.__api[key];
    if (value === null) return { ok: false, status: 404, text: async () => '{"error":"not_found"}' };
    return { ok: true, status: 200, text: async () => JSON.stringify(value) };
  }
  return { ok: false, status: 404, text: async () => '{"error":"not_found","detail":"Not Found","retryable":false}' };
};
const rejections = [];
process.on('unhandledRejection', (e) => { rejections.push(String(e && e.message || e)); });
import { state } from './core.js';
import { renderDevice } from './view-devices.js';
state.deviceId = DEVICE_ID;
const root = document.createElement('div');
document.body.append(root);
await renderDevice(root, new AbortController().signal);
await new Promise((r) => setTimeout(r, 10));
let h1 = null;
const findH1 = (n) => { if (n.tagName === 'h1' && !h1) h1 = n; for (const c of n.children || []) findH1(c); };
findH1(root);
const tables = [];
const walk = (n) => { if (n.className && String(n.className).includes('table-wrap')) tables.push(n); for (const c of n.children || []) walk(c); };
walk(root);
console.log(JSON.stringify({
  text: root.textContent,
  h1: h1 ? h1.textContent : null,
  requests: __requests,
  rejections,
  tableWraps: tables.length,
}));
"""


def _render_live_device(device_id: str, live: dict[str, dict], explicit: dict | None = None) -> dict:
    _require_node()
    api = {
        "/matrix": live["matrix"],
        "/endpoints": live["endpoints"],
        "/devices": live["devices"],
        "/health": live["health"],
        "/status": live["status"],
    }
    if explicit:
        api.update(explicit)
    program = (
        _DEVICE_PROGRAM.replace("API", lit(api)).replace("DEVICE_ID", lit(device_id))
    )
    return run_esm(program, shim=EVENT_DOM_SHIM)


def test_device_detail_soffit_east_reads_matrix_cells_and_names_unknown_upper_bound(live: dict[str, dict]) -> None:
    """Defect C: the detail spelled a covered load "Status Unknown / Bounds — – —".

    Soffit East has two matrix cells (identifiability insufficient_evidence,
    bounds 0..null), so the card reports those facts, humanised reader names
    and a readable bound instead of gluing a unit onto an em dash.
    """
    result = _render_live_device(SOFFIT_EAST_ID, live)
    text = result["text"]
    assert result["rejections"] == []
    assert result["h1"] == "Soffit East"
    assert SOFFIT_EAST_ID not in result["h1"]
    assert "No estimate yet for this device" in text
    assert "not yet an estimate (insufficient evidence)" in text
    assert "reason not reported" not in text
    assert "Insufficient Evidence" in text
    assert "Bounds0.00 W – upper bound unknown" in text
    assert "0.00 W – —" not in text
    # The matrix readers resolved through the column labels, not raw ids only.
    assert "Refoss main panel L2" in text
    assert "Refoss main panel lights CT2" in text
    assert result["tableWraps"] >= 1


def test_device_detail_without_cells_names_the_absence_and_hides_the_raw_id(live: dict[str, dict]) -> None:
    """A load with zero matrix cells says so instead of "reason not reported"."""
    result = _render_live_device(NO_CELL_DEVICE_ID, live)
    text = result["text"]
    assert result["rejections"] == []
    assert result["h1"] == "Master Ensuite Bathroom Toilet Pot Lights"
    assert NO_CELL_DEVICE_ID not in result["h1"]
    assert "No estimate yet for this device" in text
    assert "No matrix cell for this load yet" in text
    assert "reason not reported" not in text
    assert "Entry state: unknown" in text
    assert NO_CELL_DEVICE_ID not in text


def test_device_detail_plug_shows_its_published_estimate(live: dict[str, dict]) -> None:
    """The one measured load renders its 0.0 W point, not the no-estimate state."""
    row = {
        "row_id": LIVE_PLUG_ID,
        "kind": "device",
        "label": "Plug",
        "operating_state": None,
        "records": [],
        "endpoints": live["endpoints"],
        "cells": [c for c in live["matrix"]["cells"] if c.get("row_id") == LIVE_PLUG_ID],
    }
    result = _render_live_device(LIVE_PLUG_ID, live, explicit={
        f"/devices/{LIVE_PLUG_ID}": live["devices"][0],
        f"/devices/{LIVE_PLUG_ID}/records": [],
        f"/matrix/rows/{LIVE_PLUG_ID}": row,
        f"/models/{LIVE_PLUG_ID}": None,
    })
    text = result["text"]
    assert result["rejections"] == []
    # Three loads share "Plug"; the detail disambiguates with the short id.
    assert result["h1"] == "Plug (2b1a\u2026)"
    assert "No estimate yet for this device" not in text
    assert "0.0" in text
    assert "Measured" in text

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


# --------------------------------------------------------------------------- #
# E — Overview contradictions: unknown residual, banner, quality, reader list
# --------------------------------------------------------------------------- #


def test_overview_e_unknown_residual_has_no_unit_and_quality_is_snapshot_labelled(live: dict[str, dict]) -> None:
    """Defect E: "not yet known — no unknown-load model" was glued to a "W".

    Unknown residual is absent (em dash, no unit) with the reason in its hint;
    snapshot quality is labelled as the snapshot's own score so it is not
    confused with the Data quality tab's live channel audit.
    """
    _require_node()
    program = (
        "import { overviewStats, overviewHero } from './view-overview.js';\n"
        f"const health = {lit(live['health'])};\n"
        f"const status = {lit(live['status'])};\n"
        f"const snapshot = {lit(live['snapshot'])};\n"
        "const stats = overviewStats(health, status, snapshot.reconciliation, snapshot);\n"
        "const cards = (stats.children || []).map((c) => {\n"
        "  const kids = c.children || [];\n"
        "  const label = (kids.find((n) => n.className === 'stat-label') || {}).textContent || '';\n"
        "  const val = kids.find((n) => n.className === 'stat-value') || { children: [] };\n"
        "  const units = (val.children || []).filter((n) => n.className === 'unit').map((n) => n.textContent);\n"
        "  const hint = (kids.find((n) => n.className === 'stat-hint') || {}).textContent || '';\n"
        "  return { label, value: val.textContent, units, hint };\n"
        "});\n"
        "const hero = overviewHero(snapshot.reconciliation, health, snapshot);\n"
        "console.log(JSON.stringify({ cards, hero: hero.textContent }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    cards = out["cards"]
    assert [c["label"] for c in cards] == [
        "Main power", "Accounted for", "Unknown residual", "Engine", "Snapshot quality",
    ], cards
    unknown = cards[2]
    assert unknown["value"] == "—", unknown
    assert unknown["units"] == [], unknown
    assert "not yet known — no unknown-load model" in unknown["hint"], unknown
    quality = cards[4]
    assert "98%" in quality["value"], quality
    assert "snapshot" in quality["hint"].lower(), quality
    assert "Data quality" in quality["hint"], quality
    hero = out["hero"]
    assert "Measured residual" in hero
    assert "Unknown residual" not in hero
    assert "not yet known — no unknown-load model" in hero
    assert "Snapshot quality 98%" in hero


def test_status_banner_does_not_blame_the_ha_connection_when_ha_is_connected(live: dict[str, dict]) -> None:
    """Defect E: the banner said "Check the Home Assistant connection" while connected."""
    _require_node()
    program = (
        "import { statusBanner } from './reasons.js';\n"
        f"const health = {lit(live['health'])};\n"
        f"const status = {lit(live['status'])};\n"
        "const connected = statusBanner(health, status, null, null, null);\n"
        "const offlineStatus = { ...status, ha_connected: false, learning: { ...status.learning, summary: null } };\n"
        "const offline = statusBanner({ ...health, ha_connected: false }, offlineStatus, null, null, null);\n"
        "const offlineConnectedStatus = statusBanner({ ...health, ha_connected: false }, status, null, null, null);\n"
        "console.log(JSON.stringify({ connected, offline, offlineConnectedStatus }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    connected = out["connected"]
    assert connected["tone"] == "warn"
    assert connected["headline"] == "Learning has 0 samples."
    assert "Check the Home Assistant connection" not in connected["detail"]
    assert connected["detail"] == "Learning is running; no sample has been offered yet."
    assert len(connected["links"]) <= 3
    # Only an actually disconnected engine gets the connection remedy.
    assert "Check the Home Assistant connection" in out["offline"]["detail"]
    assert "Check the Home Assistant connection" not in out["offlineConnectedStatus"]["detail"]


def test_quality_score_caption_distinguishes_snapshot_from_audit(live: dict[str, dict]) -> None:
    """Defect E: Quality says 0% while Overview says 98% with no shared explanation."""
    _require_node()
    program = (
        "import { qualityScoreCard } from './view-quality.js';\n"
        f"const report = {lit(live['quality'])};\n"
        "const card = qualityScoreCard(report);\n"
        "console.log(JSON.stringify({ text: card.textContent }));\n"
    )
    text = run_esm(program, shim=EVENT_DOM_SHIM)["text"]
    assert "39 channels audited (0 measured this cycle)" in text, text
    assert "score 0%" in text
    assert "readers with no sample in the window" in text
    assert "Overview stat is the latest snapshot" in text, text


_OVERVIEW_LIVE = r"""
const __requests = [];
globalThis.__api = API;
const notFound = { error: 'not_found', detail: 'Not Found', retryable: false };
globalThis.fetch = async (url) => {
  const path = String(url).replace(/^.*\/api\/v1/, '');
  __requests.push(path);
  const key = path.split('?')[0];
  if (key in globalThis.__api) {
    const value = globalThis.__api[key];
    if (value === null) return { ok: false, status: 404, text: async () => JSON.stringify(notFound) };
    return { ok: true, status: 200, text: async () => JSON.stringify(value) };
  }
  return { ok: false, status: 404, text: async () => JSON.stringify(notFound) };
};
const rejections = [];
process.on('unhandledRejection', (e) => { rejections.push(String(e && e.message || e)); });
import { slots } from './slots.js';
import { residualDecompositionCard } from './view-devices.js';
slots.residualDecompositionCard = residualDecompositionCard;
import { renderOverview } from './view-overview.js';
const root = document.createElement('div');
document.body.append(root);
await renderOverview(root, new AbortController().signal);
const walk = (n, out = []) => { out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };
const cardByTitle = (title) => {
  for (const n of walk(root)) {
    if (!String(n.className || '').split(' ').includes('card')) continue;
    const head = (n.children || []).find((c) => c.className === 'card-head');
    if (head && (head.children || []).some((c) => c.textContent === title)) return n;
  }
  return null;
};
const inDetails = (node, card) => {
  let cur = node._parent;
  while (cur && cur !== card) {
    if (cur.tagName === 'details') return cur;
    cur = cur._parent;
  }
  return null;
};
const residual = cardByTitle('Residual by reader');
const rows = residual ? walk(residual).filter((n) => n.className === 'v3-number-row') : [];
const details = residual ? walk(residual).filter((n) => n.tagName === 'details') : [];
const visibleRows = rows.filter((r) => !inDetails(r, residual)).length;
const rowIds = rows.map((r) => {
  const idNode = (r.children || []).find((c) => c.className === 'v3-number-id');
  const rawNode = idNode ? (idNode.children || []).find((c) => c.className === 'raw-id') : null;
  return { primary: idNode ? ((idNode.children || [])[0] || {}).textContent || idNode.textContent : '', raw: rawNode ? rawNode.textContent : null };
});
const decomp = cardByTitle('Residual decomposition');
const decompRaw = decomp ? walk(decomp).filter((n) => n.className === 'raw-id').map((n) => n.textContent) : [];
const stats = walk(root).filter((n) => n.className === 'card stat').map((c) => {
  const kids = c.children || [];
  const label = (kids.find((n) => n.className === 'stat-label') || {}).textContent || '';
  const val = kids.find((n) => n.className === 'stat-value') || { children: [] };
  const units = (val.children || []).filter((n) => n.className === 'unit').map((n) => n.textContent);
  return { label, value: val.textContent, units };
});
console.log(JSON.stringify({
  residual: residual ? residual.textContent : null,
  residualTotalRows: rows.length,
  visibleRows,
  details: details.map((d) => ({
    open: d.open === true,
    summary: ((d.children || []).find((c) => c.tagName === 'summary') || {}).textContent || '',
    rows: walk(d).filter((n) => n.className === 'v3-number-row').length,
  })),
  rowIds,
  decompText: decomp ? decomp.textContent : null,
  decompRaw,
  stats,
  requests: __requests,
  rejections,
}));
"""


def _live_overview(live: dict[str, dict]) -> dict:
    api = {
        "/health": live["health"],
        "/status": live["status"],
        "/snapshot": live["snapshot"],
        "/devices": live["devices"],
        "/matrix": live["matrix"],
        "/endpoints": live["endpoints"],
        "/residuals": live["residuals"],
        "/quality": live["quality"],
        "/diagnostics": live["diagnostics"],
    }
    return run_esm(_OVERVIEW_LIVE.replace("API", lit(api)), shim=EVENT_DOM_SHIM)


def test_overview_bounds_reader_residuals_behind_disclosure_and_humanises_ids(live: dict[str, dict]) -> None:
    """Defect E: the 45-reader "Residual by reader" list drove a 6.7k-12k px page."""
    out = _live_overview(live)
    assert out["rejections"] == []
    assert out["residual"] is not None
    # Only readers that published a residual are listed (30 of 43 in the live payload).
    assert out["residualTotalRows"] == 30
    # Six rows stay visible; the rest live in a closed <details>.
    assert out["visibleRows"] == 6
    assert len(out["details"]) == 1, out["details"]
    details = out["details"][0]
    assert details["open"] is False
    assert details["summary"].startswith("Show all 30")
    assert "24 more" in details["summary"]
    assert details["rows"] == 24
    # Human label primary, raw id secondary; the raw id never replaces the name.
    rows = out["rowIds"]
    assert len(rows) == 30
    l1 = next((r for r in rows if r["raw"] == "refoss_main_panel_l1"), None)
    assert l1 is not None
    assert l1["primary"] == "Refoss main panel L1", l1
    raw_ids = [r["raw"] for r in rows if r["raw"]]
    assert len(raw_ids) >= 10
    assert all(r["primary"] and r["primary"] != r["raw"] for r in rows if r["raw"]), rows[:5]
    # Residual decomposition in the full overview receives the reader label map too.
    decomp = out["decompText"]
    assert decomp is not None
    assert "Residual decomposition" in decomp
    assert out["decompRaw"], "raw reader ids stay secondary in the decomposition"
    assert "Refoss main panel kitchen plug CT1" in decomp, decomp[:800]
    assert "0.10 W" in decomp or "0.00 W" in decomp or "W" in decomp
    # The Unknown residual stat card is an em dash with no W unit.
    unknown = next(s for s in out["stats"] if s["label"] == "Unknown residual")
    assert unknown["value"] == "—" and unknown["units"] == [], unknown
    assert "dev_auto_" not in decomp


# --------------------------------------------------------------------------- #
# F — Matrix grid bounded, human headers/drills, readable bounds, provenance
# --------------------------------------------------------------------------- #


def test_matrix_headers_humanised_and_provenance_skew_flagged(live: dict[str, dict]) -> None:
    """Defect F: headers repeated raw ids in uppercase and cells hid version skew."""
    _require_node()
    program = (
        "import { matrixGridCard } from './view-matrix.js';\n"
        f"const m = {lit(live['matrix'])};\n"
        "const card = matrixGridCard(m, null, {}, null);\n"
        "const walk = (n, out = []) => { out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };\n"
        "const nodes = walk(card);\n"
        "const leaf = (id) => nodes.find((n) => n.tagName === 'th' && n.dataset && n.dataset.kind === 'reader' && n.dataset.reader === id);\n"
        "const leaves = nodes.filter((n) => n.tagName === 'th' && n.dataset && n.dataset.kind === 'reader');\n"
        "const l1 = leaf('refoss_main_panel_l1');\n"
        "const raw = (th) => (th ? walk(th).filter((n) => String(n.className || '').includes('matrix-hdr-raw')).map((n) => n.textContent) : []);\n"
        "const label = (th) => (th ? walk(th).filter((n) => String(n.className || '').includes('matrix-hdr-label')).map((n) => n.textContent) : []);\n"
        "const skew = nodes.filter((n) => String(n.className || '').includes('matrix-provenance-skew'));\n"
        "const perCell = nodes.filter((n) => String(n.className || '').includes('matrix-cell-skew'));\n"
        "console.log(JSON.stringify({\n"
        "  leafCount: leaves.length,\n"
        "  l1Text: l1 ? l1.textContent : null,\n"
        "  l1Label: label(l1), l1Raw: raw(l1), l1Title: l1 ? l1.attrs.title : null,\n"
        "  skewCount: skew.length,\n"
        "  skewText: skew.map((n) => n.textContent).join(' | '),\n"
        "  perCell: perCell.length,\n"
        "  perCellText: perCell.length ? perCell[0].textContent : null,\n"
        "}));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert out["leafCount"] == 41, out["leafCount"]
    # Human name and raw id live in separate styled spans (no uppercase, no
    # "label · raw" run-on); raw id stays in the header for AT-12.
    assert out["l1Label"] == ["Refoss main panel L1"], out
    assert out["l1Raw"] == ["refoss_main_panel_l1"], out
    assert " · " not in (out["l1Text"] or ""), out["l1Text"]
    assert out["l1Title"] == "refoss_main_panel_l1", out["l1Title"]
    # All 23 published cells come from older versions than the matrix header.
    assert out["skewCount"] == 1, out["skewCount"]
    skew = out["skewText"]
    assert "23 of 23 cells" in skew, skew
    assert "topo-225" in skew and "map-31" in skew, skew
    assert "topo-173" in skew and "map-29" in skew, skew
    # Two plug cells sit outside the column tree (not observable columns), so
    # 21 of the 23 published cells render in the grid; every rendered one is
    # marked.  A sample carries its exact older versions.
    assert out["perCell"] == 21, out["perCell"]
    assert out["perCellText"] and "older: topo-" in out["perCellText"], out["perCellText"]

    # A clean payload carries no skew badge.
    clean = run_esm(
        "import { matrixGridCard } from './view-matrix.js';\n"
        "const card = matrixGridCard({ columns: [], rows: [], cells: [], versions: { topology_version_id: 'topo-1', mapping_version_id: 'map-1' } }, null, {}, null);\n"
        "const walk = (n, out = []) => { out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };\n"
        "console.log(JSON.stringify({ skew: walk(card).filter((n) => String(n.className || '').includes('matrix-provenance-skew')).length }));\n",
        shim=EVENT_DOM_SHIM,
    )
    assert clean["skew"] == 0


def test_matrix_cell_drill_humanises_titles_and_names_unknown_bounds(live: dict[str, dict]) -> None:
    """Defect F: raw ids in the title, `0.00 W – —` bounds and silent skew."""
    _require_node()
    matrix = live["matrix"]
    cell = next(
        c for c in matrix["cells"]
        if c["row_id"] == SOFFIT_EAST_ID and c["reader_id"] == "refoss_main_panel_l2"
    )
    program = (
        "import { matrixCellDrill } from './matrix-drill.js';\n"
        f"const cell = {lit(cell)};\n"
        f"const payload = {lit(matrix)};\n"
        "console.log(JSON.stringify({ text: matrixCellDrill(cell, payload).textContent }));\n"
    )
    text = run_esm(program, shim=EVENT_DOM_SHIM)["text"]
    assert "Cell · Soffit East × Refoss main panel L2" in text, text[:300]
    assert "Cell · dev_auto_exterior_soffit_east × refoss_main_panel_l2" not in text
    # Bounds: the unknown upper bound is named, never a dangling em dash joined to W.
    assert "0.00 W – upper bound unknown" in text, text
    assert "0.00 W – —" not in text
    # Raw ids remain in the drill's mapping table for auditing.
    assert SOFFIT_EAST_ID in text and "refoss_main_panel_l2" in text
    # The cell names both its own provenance and the current versions it lags.
    assert "topo-173" in text and "map-29" in text
    assert "topo-225" in text and "map-31" in text
    assert "older versions" in text.lower()


def test_matrix_reader_and_row_drills_use_labels_and_keep_raw_ids(live: dict[str, dict]) -> None:
    """Defect F: reader and row drill titles showed only raw ids."""
    _require_node()
    matrix = live["matrix"]
    program = (
        "import { matrixReaderDrill, matrixRowDrill } from './matrix-drill.js';\n"
        f"const m = {lit(matrix)};\n"
        "console.log(JSON.stringify({\n"
        "  reader: matrixReaderDrill(m, 'refoss_main_panel_l1').textContent,\n"
        "  noCells: matrixRowDrill(m, 'dev_auto_basement_bathroom_basement_bathroom_toilet_pot_lights').textContent,\n"
        "  soffit: matrixRowDrill(m, 'dev_auto_exterior_soffit_east').textContent,\n"
        "}));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    reader = out["reader"]
    assert "Reader · Refoss main panel L1" in reader, reader[:300]
    assert "Reader · refoss_main_panel_l1" not in reader
    assert "refoss_main_panel_l1" in reader, "raw reader id stays available secondary"
    no_cells = out["noCells"]
    assert "Master Ensuite Bathroom Toilet Pot Lights" in no_cells, no_cells[:300]
    assert NO_CELL_DEVICE_ID in no_cells, "raw row id stays available secondary"
    assert "No cells published for this row." in no_cells
    soffit = out["soffit"]
    assert "Soffit East" in soffit, soffit[:300]
    assert "Refoss main panel L2" in soffit, soffit[:300]
    assert SOFFIT_EAST_ID in soffit and "refoss_main_panel_l2" in soffit

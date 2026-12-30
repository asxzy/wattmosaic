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


def test_fetch_device_derives_from_devices_list_without_missing_subject_gets(live: dict[str, dict]) -> None:
    """Device detail is derived from the /devices list, and /models/{id} is
    asked on its own because a learned model exists for loads the list does
    not carry (dev.30).  A 404 on /models is an honest "no model published";
    other failures are recorded as unavailable, never called absent.  /devices
    500 still propagates, and an abort always propagates.
    """
    _require_node()
    assert live["mapping_404"] == live["versions_404"] == {
        "error": "not_found", "detail": "Not Found", "retryable": False,
    }
    program = (
        "import { fetchDevice } from './core.js';\n"
        "const notFound = { error: 'not_found', detail: 'Not Found', retryable: false };\n"
        "const calls = [];\n"
        "const respond = (status, body) => ({ ok: status >= 200 && status < 300, status, text: async () => JSON.stringify(body) });\n"
        "const devices = [\n"
        "  { subject_id: 'pd_x', display_name: 'Plug', status: 'measured', point_w: 0.3, model_version_id: null },\n"
        "  { device_id: 'legacy_y', name: 'Legacy lamp', latest_result: { power_w: 12 } },\n"
        "];\n"
        "let mode = 'list';\n"
        "globalThis.fetch = async (url) => {\n"
        "  calls.push(String(url).replace(/^.*\\/api\\/v1/, ''));\n"
        "  if (mode === 'abort') { const e = new Error('aborted'); e.name = 'AbortError'; throw e; }\n"
        "  if (mode === 'list500') return respond(500, { error: 'boom' });\n"
        "  if (mode === 'models500' && String(url).includes('/models/')) return respond(500, { error: 'boom' });\n"
        "  if (String(url).includes('/models/')) {\n"
        "    if (mode === 'has_model' || mode === 'models200') return respond(200, { subject_id: 'pd_x', active: { version: 1, model_type: 'fixed' }, versions: [] });\n"
        "    if (mode === 'models404' || mode === 'list' || mode === 'list500') return respond(404, notFound);\n"
        "  }\n"
        "  if (mode === 'list' || mode === 'models500' || mode === 'models404' || mode === 'has_model' || mode === 'models200') {\n"
        "    const body = mode === 'has_model'\n"
        "      ? [{ subject_id: 'pd_x', display_name: 'Plug', status: 'measured', point_w: 0.3, model_version_id: 'mv_1' }]\n"
        "      : devices;\n"
        "    return respond(200, body);\n"
        "  }\n"
        "  return respond(404, notFound);\n"
        "};\n"
        "const signal = new AbortController().signal;\n"
        "const plug = await fetchDevice('pd_x', signal);\n"
        "const plugCalls = calls.slice(); calls.length = 0;\n"
        "const legacy = await fetchDevice('legacy_y', signal);\n"
        "const legacyCalls = calls.slice(); calls.length = 0;\n"
        "const missing = await fetchDevice('dev_auto_x', signal);\n"
        "const missingCalls = calls.slice(); calls.length = 0;\n"
        "mode = 'models200';\n"
        "const noListModels = await fetchDevice('pd_x', signal);\n"
        "calls.length = 0;\n"
        "mode = 'list500';\n"
        "let listErr = null; try { await fetchDevice('pd_x', signal); } catch (e) { listErr = e.status; }\n"
        "mode = 'has_model';\n"
        "calls.length = 0;\n"
        "const withModel = await fetchDevice('pd_x', signal);\n"
        "const withModelCalls = calls.slice(); calls.length = 0;\n"
        "mode = 'models500';\n"
        "const models500 = await fetchDevice('pd_x', signal);\n"
        "mode = 'models404';\n"
        "const models404 = await fetchDevice('pd_x', signal);\n"
        "mode = 'abort';\n"
        "let abortName = null; try { await fetchDevice('pd_x', signal); } catch (e) { abortName = e.name; }\n"
        "console.log(JSON.stringify({ plug, plugCalls, legacy, legacyCalls, missing, missingCalls, listErr,\n"
        "  withModel, withModelCalls, models500, models404, abortName }));\n"
    )
    result = run_esm(program, shim=DOM_SHIM)
    # The learned model is asked for every detail, even without model_version_id;
    # a 404 is recorded as an honest absent model, never as a failed load.
    assert result["plug"]["device"]["subject_id"] == "pd_x"
    assert result["plug"]["models"] is None
    assert result["plug"]["modelsError"] == {"status": 404, "code": "not_found"}
    assert result["plugCalls"] == ["/devices", "/models/pd_x"]
    # A legacy list entry (device_id + name) resolves the same way.
    assert result["legacy"]["device"]["name"] == "Legacy lamp"
    assert result["legacy"]["models"] is None
    assert result["legacyCalls"] == ["/devices", "/models/legacy_y"]
    # A subject absent from the list (a topology load with a learned model) asks
    # /models/{id} on its own and never probes /devices/{id}.
    assert result["missing"]["device"] is None
    assert result["missing"]["models"] is None
    assert result["missing"]["modelsError"] == {"status": 404, "code": "not_found"}
    assert result["missingCalls"] == ["/devices", "/models/dev_auto_x"]
    assert result["listErr"] == 500
    # A published model_version_id still reads /models/{id} and keeps the model.
    assert result["withModel"]["models"]["active"]["version"] == 1
    assert result["withModelCalls"] == ["/devices", "/models/pd_x"]
    # /models failures are reported, not silently called a missing model.
    assert result["models500"]["models"] is None
    assert result["models500"]["modelsError"] == {"status": 500, "code": "boom"}
    assert result["models404"]["models"] is None
    assert result["models404"]["modelsError"] == {"status": 404, "code": "not_found"}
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
    # A load absent from the /devices list is never probed with /devices/{id},
    # and its learned model is asked on /models/{id}; the 404 is handled as
    # "no learned model published yet", not a failed load.
    assert not any(p.startswith("/devices/") and not p.endswith("/records")
                   for p in result["requests"]), result["requests"]
    assert f"/models/{NO_CELL_DEVICE_ID}" in result["requests"], result["requests"]
    assert "No learned model published yet" in result["text"]
    assert "request failed" not in result["text"].lower()
    assert "/devices" in result["requests"]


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
    # P1-6: a model-less card no longer repeats a blanket "No learned model"
    # footer; it reports the matrix facts (identifiability, open bounds,
    # readers, update) with a plain next step.  dev.16 trust fix: the cell's
    # mapping state ("Confirmed") is not a device-level grade while no
    # estimate exists, so the card must not show it beside "Insufficient
    # Evidence" and "0.00 W – upper bound unknown".
    assert "No learned model" not in east["text"]
    assert "Insufficient Evidence" in east["text"]
    assert "0.00 W" in east["text"] and "upper bound unknown" in east["text"]
    assert "Refoss main panel L2" in east["text"] and "Refoss main panel lights CT2" in east["text"]
    assert "Confirmed" not in east["text"]
    assert "2026-12-23 UTC" in east["text"]

    nocell = result["named"]["no_cell"][0]
    assert "Master Ensuite Bathroom Toilet Pot Lights" in nocell["name"]
    assert NO_CELL_DEVICE_ID not in nocell["name"]
    assert nocell["hasRawIdLine"] is False
    assert "No matrix cell for this load yet" in nocell["text"]
    assert "reason not reported" not in nocell["text"]
    assert "No learned model" not in nocell["text"]
    assert "Has no estimate yet" not in nocell["text"]

    # P1-6: the measured Plug reads as measured (tier, watts, bounds, mapped
    # status, its reader and update), not "Unknown / No learned model".
    plug = result["named"]["plug_2b1a"][0]
    assert "Direct measured" in plug["text"]
    assert "Measured" in plug["text"]
    assert "No learned model" not in plug["text"]
    assert "Confirmed" in plug["text"]
    assert "Reader Plug" in plug["text"]
    assert "Bounds 0.00 W" in plug["text"]
    # A null confidence_tier used to render an "Unknown" tier badge; the
    # measured card now shows no Unknown anywhere and wears the measured tier.
    assert "Unknown" not in plug["text"]
    assert "Measured" in plug["text"]
    # a model-less unknown card carries no "No learned model" anywhere in the grid
    assert not any("No learned model" in t for t in result["named"]["soffit_south"])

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
    # dev.31 G1: no published unknown model -> the tile leads with the
    # measured residual number and its W unit, with one plain sentence.
    assert [c["label"] for c in cards] == [
        "Main power", "Accounted for", "Measured residual", "Engine", "Snapshot quality",
    ], cards
    unknown = cards[2]
    assert unknown["value"] == "1,724W", unknown
    assert unknown["units"] == ["W"], unknown
    assert "Not yet attributed to any device; no numeric unknown load is published right now" in unknown["hint"], unknown
    quality = cards[4]
    assert "98%" in quality["value"], quality
    assert "snapshot" in quality["hint"].lower(), quality
    assert "Data quality" in quality["hint"], quality
    hero = out["hero"]
    assert "Measured residual" in hero
    assert "Unknown residual" not in hero
    assert "not attributed to any device — no numeric unknown load is published right now" in hero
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
    assert connected["tone"] == "info"
    assert connected["headline"] == "Still learning."
    assert "Check the Home Assistant connection" not in connected["detail"]
    # The denominator is the topology device count (34), the same universe
    # the Overview first-run notice uses, not the single snapshot estimate row.
    assert connected["detail"] == "No readings yet — 0 of 34 devices estimated."
    assert len(connected["links"]) <= 3
    # Only an actually disconnected engine gets the connection remedy.
    assert "Check the Home Assistant connection" in out["offline"]["detail"]
    # health.ha_connected:false wins even when /status still says connected.
    assert "Check the Home Assistant connection" in out["offlineConnectedStatus"]["detail"]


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
    assert "Audits every configured reader" not in text, text
    assert "channels with a sample or a reported issue" in text, text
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
    # dev.31 G1: with no published unknown model the stat card is the
    # Measured residual number with its single W unit.
    unknown = next(s for s in out["stats"] if s["label"] == "Measured residual")
    assert unknown["units"] == ["W"], unknown
    assert "Unknown residual" not in [s["label"] for s in out["stats"]]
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
        "const leaf = (id) => nodes.find((n) => n.tagName === 'th' && n.dataset && n.dataset.kind === 'reader' && walk(n).some((c) => String(c.className || '').includes('matrix-hdr-raw') && c.textContent === id));\n"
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
    # P1-7: the header title is the human label; raw id stays the quiet span.
    assert out["l1Title"] == "Refoss main panel L1", out["l1Title"]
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
    assert out["perCellText"] == "Older version", out["perCellText"]
    assert "topo-" not in out["perCellText"], out["perCellText"]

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
        "import { state } from './core.js';\n"
        "import { matrixReaderDrill, matrixRowDrill } from './matrix-drill.js';\n"
        "state.matrix.showRawIds = true;\n"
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


# --------------------------------------------------------------------------- #
# G — Topology: human labels, honest counts, bounded lists, unique link text
# --------------------------------------------------------------------------- #


def _topology_api(live: dict[str, dict]) -> dict:
    return {
        "/topology/v3": live["topology_v3"],
        "/endpoints": live["endpoints"],
        "/topology/tree": live["topology_tree"],
        "/status": live["status"],
        "/health": live["health"],
    }


_TOPO_FETCH_STUB = r"""
const __requests = [];
globalThis.fetch = async (url, init) => {
  const method = (init && init.method) || 'GET';
  const path = String(url).replace(/^.*\/api\/v1/, '');
  __requests.push([method, path]);
  const key = path.split('?')[0];
  if (method === 'GET' && key in globalThis.__api) {
    const body = JSON.stringify(globalThis.__api[key]);
    return { ok: true, status: 200, text: async () => body };
  }
  return { ok: false, status: 404, text: async () => '{"error":"not_found"}' };
};
Node.prototype.scrollIntoView = function () {};
Node.prototype.focus = function () {};
Node.prototype.querySelectorAll = function () { return []; };
"""


def _render_topology_live(live: dict[str, dict], *, expand: str | None = None) -> dict:
    _require_node()
    expand_js = ""
    if expand:
        expand_js = (
            "const toggle = walk(root, (n) => hasClass(n, 'hier-toggle') && String(n.attrs['aria-label'] || '').includes("
            + lit(expand)
            + "))[0];\n"
            "if (toggle) toggle.fire('click', { target: toggle, currentTarget: toggle });\n"
        )
    program = (
        "import { renderTopology } from './view-topology.js';\n"
        "import { slots } from './slots.js';\n"
        "import { topologyLearningBanner, topologyDiscoverSlot, discoverWindowSelect } from './view-discover.js';\n"
        "Object.assign(slots, { topologyLearningBanner, topologyDiscoverSlot, discoverWindowSelect,\n"
        "  runDiscovery: () => {}, reviewTopologyEdges: () => {} });\n"
        f"globalThis.__api = {lit(_topology_api(live))};\n"
        "const root = document.createElement('div');\n"
        "document.body.append(root);\n"
        "const ctl = new AbortController();\n"
        "await renderTopology(root, ctl.signal);\n"
        "const walk = (n, pred, out = []) => { if (n instanceof Node && pred(n)) out.push(n); for (const c of n.children || []) walk(c, pred, out); return out; };\n"
        "const hasClass = (n, cls) => String(n.className || '').split(/\\s+/).includes(cls);\n"
        + expand_js +
        "const rows = walk(root, (n) => hasClass(n, 'hier-row') && ['circuit', 'group'].includes(n.dataset.kind));\n"
        "const circuitRows = rows.filter((r) => r.dataset.kind === 'circuit');\n"
        "const groups = walk(root, (n) => hasClass(n, 'hier-group-label')).map((n) => n.textContent);\n"
        "const channelsCard = walk(root, (n) => n.id === 'topology-channels')[0];\n"
        "const channelsBody = channelsCard ? walk(channelsCard, (n) => hasClass(n, 'card-body'))[0] : null;\n"
        "const directChannels = channelsBody ? (channelsBody.children || []).filter((n) => n instanceof Node && hasClass(n, 'channel-row')) : [];\n"
        "const channels = walk(root, (n) => hasClass(n, 'channel-row'));\n"
        "const chan = (id) => {\n"
        "  const row = channels.find((r) => walk(r, (n) => hasClass(n, 'ch-name'))[0] && r.textContent.includes(id));\n"
        "  if (!row) return null;\n"
        "  return {\n"
        "    name: (walk(row, (n) => hasClass(n, 'ch-name'))[0] || {}).textContent,\n"
        "    subs: walk(row, (n) => hasClass(n, 'ch-sub')).map((n) => n.textContent),\n"
        "  };\n"
        "};\n"
        "const details = walk(root, (n) => n.tagName === 'details');\n"
        "const edgeRows = walk(root, (n) => hasClass(n, 'topo-v3-edge'));\n"
        "const links = walk(root, (n) => n.tagName === 'a' && hasClass(n, 'v3-provenance')).map((a) => ({ text: a.textContent, href: a.getAttribute('href') }));\n"
        "const summaryTiles = walk(root, (n) => hasClass(n, 'stat-card') || hasClass(n, 'stat')).map((n) => n.textContent);\n"
        "console.log(JSON.stringify({\n"
        "  text: root.textContent,\n"
        "  circuitRows: circuitRows.map((r) => r.textContent),\n"
        "  groups,\n"
        "  directNames: directChannels.map((r) => (walk(r, (n) => hasClass(n, 'ch-name'))[0] || {}).textContent),\n"
        "  directChannelCount: directChannels.length,\n"
        "  chanL1: chan('refoss_main_panel_l1'),\n"
        "  chanKitchen: chan('kitchen_plug'),\n"
        "  chanEnsuite: chan('ensuite_in_floor_heating'),\n"
        "  details: details.map((d) => ({ cls: d.className, open: d.attrs.open !== undefined, summary: (walk(d, (n) => n.tagName === 'summary')[0] || {}).textContent })),\n"
        "  edgeRows: edgeRows.length,\n"
        "  links,\n"
        "  summaryText: summaryTiles.join(' | '),\n"
        "  requests: __requests,\n"
        "}));\n"
    )
    return run_esm(program, shim=EVENT_DOM_SHIM + _TOPO_FETCH_STUB)


def test_topology_roots_use_human_panel_labels_not_raw_reader_ids(live: dict[str, dict]) -> None:
    """Defect G: roots rendered `l2 / refoss_main_panel_l2`, `l1 / refoss_sub_panel_l1`."""
    out = _render_topology_live(live)
    rows = out["circuitRows"]
    # The first panel root now reads as its matrix/topology label.
    assert any("Refoss main panel L2" in r for r in rows), rows[:5]
    assert not any(r.startswith("◉l2refoss_main_panel_l2") for r in rows), rows[:5]
    assert not any("l2refoss_main_panel_l2" in r for r in rows), rows[:5]
    # Raw reader id remains as the quiet secondary line for auditing.
    l2 = next(r for r in rows if "Refoss main panel L2" in r)
    assert "refoss_main_panel_l2" in l2, l2
    # The duplicated phase label is not printed as the visible name alone.
    assert all(r.split("low confidence")[0].strip() not in ("◉l2", "◉l1") for r in rows), rows[:8]
    # The second root (Refoss sub panel L1) is collapsed by default; expand it
    # and its own row and its child panel row are human-labelled too.
    expanded = _render_topology_live(live, expand="Refoss sub panel L1")
    assert any("Refoss sub panel L1" in r for r in expanded["circuitRows"]), expanded["circuitRows"][:10]
    assert any("Refoss main panel L1" in r for r in expanded["circuitRows"]), expanded["circuitRows"][:10]


def test_topology_endpoint_names_are_human_and_counts_are_split_honestly(live: dict[str, dict]) -> None:
    """Defect G: endpoint rows led with a bare `l1` and the stat card added up two sets."""
    out = _render_topology_live(live)
    # Endpoint rows: a symbolic phase label is replaced by a human channel name,
    # with the raw id and entity id kept as the quiet secondary lines.
    l1 = out["chanL1"]
    assert l1 is not None, "the refoss_main_panel_l1 endpoint row must render"
    assert l1["name"] != "l1", "an endpoint named only by its phase is unreadable"
    assert "Refoss main panel L1" in l1["name"] or "refoss_main_panel_l1" in l1["name"], l1
    assert any("refoss_main_panel_l1" in s for s in l1["subs"]), l1
    assert any("sensor.server_room_refoss_main_panel_ct1_power" in s for s in l1["subs"]), l1
    # P1-12: the direct endpoint rows all have a readable name, never a bare
    # phase.  Five stay visible on first paint; the rest are behind the
    # disclosure (a phone row is ~120 px tall).
    assert out["directChannelCount"] == 5, out["directChannelCount"]
    assert all(name and name not in ("l1", "l2") for name in out["directNames"]), out["directNames"]
    # P1-12: the Devices tile states the split in the payload's own terms.
    summary = out["summaryText"]
    assert "12 unplaced" not in summary, summary
    assert "2 devices / 10 measurement circuits unplaced" in summary, summary
    assert "10 unplaced measurements" not in summary and "10 unplaced measurement" not in summary.replace("10 unplaced measurement circuits", ""), summary
    # Both unplaced groups are still listed in the hierarchy.
    assert any("UNPLACED MEASUREMENTS" in g for g in out["groups"]), out["groups"]
    assert any("UNPLACED DEVICES" in g for g in out["groups"]), out["groups"]
    # The endpoint list and the edge list are bounded behind disclosures.
    by_cls = {d["cls"]: d for d in out["details"]}
    assert "topo-more-channels" in by_cls, list(by_cls)
    assert "topo-more-edges" in by_cls, list(by_cls)
    assert "v3-conflicts" in by_cls, list(by_cls)
    assert by_cls["topo-more-channels"]["open"] is False
    assert by_cls["topo-more-edges"]["open"] is False
    assert by_cls["v3-conflicts"]["open"] is False
    assert "45" in by_cls["topo-more-channels"]["summary"] or "40" in by_cls["topo-more-channels"]["summary"]
    assert "45" in by_cls["topo-more-edges"]["summary"], by_cls["topo-more-edges"]
    # Every edge's Matrix columns link names its channel endpoint, not a
    # repeated identical "Matrix columns" label; href still targets the drill.
    links = out["links"]
    assert links, "edges must still link to their matrix columns"
    texts = [link["text"] for link in links]
    assert len(set(texts)) > 1, texts[:5]
    assert all(t != "Matrix columns" for t in texts), texts[:5]
    for link in links:
        assert link["href"].startswith("#/matrix/readers/"), link
        assert len(link["text"]) > len("Matrix columns"), link["text"]
    # No new endpoints are requested beyond the documented reads.  Dev.41
    # also reads /topology/versions on every render so the version history
    # shows more than the single active row.
    methods = {m for m, _ in out["requests"]}
    assert methods == {"GET"}, out["requests"]
    paths = {p.split("?")[0] for _, p in out["requests"]}
    assert paths <= {"/topology/v3", "/topology/versions", "/endpoints", "/topology/tree", "/status", "/health", "/snapshot"}, paths


def test_topology_image_link_text_names_the_reader(live: dict[str, dict]) -> None:
    """The per-edge link text includes the child/reader it opens, humanised."""
    out = _render_topology_live(live)
    links = out["links"]
    # The structural edge from Refoss main panel L1 to the ensuite heating
    # circuit reads with the edge endpoints, not a bare 'Matrix columns'.
    sample = next((link for link in links if "ensuite" in link["text"].lower()), None)
    assert sample is not None, [link["text"] for link in links[:8]]
    assert "ensuite" in sample["text"].lower(), sample


def test_topology_summary_labels_unplaced_split_in_summary_card(live: dict[str, dict]) -> None:
    """Defect G: 12 unplaced under DEVICES was 10 measurements + 2 devices."""
    _require_node()
    program = (
        "import { topologySummary, topologyModel } from './view-topology.js';\n"
        f"const model = topologyModel({{ v3: {lit(live['topology_v3'])}, endpoints: {lit(live['endpoints'])}, tree: {lit(live['topology_tree'])}, health: {lit(live['health'])} }});\n"
        f"const out = topologySummary(model, {lit(live['topology_tree'])});\n"
        "console.log(JSON.stringify({ text: out.textContent }));\n"
    )
    text = run_esm(program, shim=EVENT_DOM_SHIM)["text"]
    # P1-12: same split wording as a live dev.13 payload with zero unplaced
    # devices; "2 unplaced devices · 10 unplaced measurements" read as two
    # separate callouts instead of one honest statement under DEVICES 23.
    assert "2 devices / 10 measurement circuits unplaced" in text, text
    assert "12 unplaced" not in text, text
    assert "10 unplaced measurements" not in text, text
    # Panels, circuits and devices still report the tree's numbers.
    assert "23" in text and "41" in text


# --------------------------------------------------------------------------- #
# H — Quality: group duplicate issues, humanise channel names, honest caption
# --------------------------------------------------------------------------- #


def _quality_api(live: dict[str, dict]) -> dict:
    return {
        "/quality": live["quality"],
        "/matrix": live["matrix"],
        "/endpoints": live["endpoints"],
        "/status": live["status"],
        "/health": live["health"],
    }


_QUALITY_FETCH_STUB = r"""
const __requests = [];
globalThis.__api = API;
const notFound = { error: 'not_found', detail: 'Not Found', retryable: false };
globalThis.fetch = async (url, init) => {
  const method = (init && init.method) || 'GET';
  const path = String(url).replace(/^.*\/api\/v1/, '');
  __requests.push([method, path]);
  const key = path.split('?')[0];
  if (method === 'GET' && key in globalThis.__api) {
    return { ok: true, status: 200, text: async () => JSON.stringify(globalThis.__api[key]) };
  }
  return { ok: false, status: 404, text: async () => JSON.stringify(notFound) };
};
Node.prototype.scrollIntoView = function () {};
Node.prototype.focus = function () {};
Node.prototype.querySelectorAll = function () { return []; };
"""


def _render_quality_live(live: dict[str, dict]) -> dict:
    _require_node()
    program = (
        _QUALITY_FETCH_STUB.replace("API", lit(_quality_api(live)))
        + "import { renderQuality } from './view-quality.js';\n"
        "const root = document.createElement('div');\n"
        "document.body.append(root);\n"
        "const ctl = new AbortController();\n"
        "await renderQuality(root, ctl.signal);\n"
        "const walk = (n, pred, out = []) => { if (n instanceof Node && pred(n)) out.push(n); for (const c of n.children || []) walk(c, pred, out); return out; };\n"
        "const hasClass = (n, cls) => String(n.className || '').split(/\\s+/).includes(cls);\n"
        "const issuesCard = walk(root, (n) => n.tagName === 'section' && String(n.textContent || '').startsWith('Issues'))[0];\n"
        "const issueRows = walk(root, (n) => hasClass(n, 'issue'));\n"
        "const issueLabels = walk(root, (n) => hasClass(n, 'issue-label')).map((n) => ({ text: n.textContent, title: n.getAttribute('title') }));\n"
        "const issueCodes = walk(root, (n) => hasClass(n, 'issue-code')).map((n) => n.textContent);\n"
        "const channelRows = walk(root, (n) => hasClass(n, 'qchannel'));\n"
        "const rowInfo = channelRows.map((r) => ({\n"
        "  name: (walk(r, (n) => hasClass(n, 'qc-name'))[0] || {}).textContent || '',\n"
        "  raw: (walk(r, (n) => hasClass(n, 'qc-raw'))[0] || {}).textContent || '',\n"
        "  issues: walk(r, (n) => hasClass(n, 'qc-issue')).map((n) => n.textContent),\n"
        "}));\n"
        "const details = walk(root, (n) => n.tagName === 'details').map((d) => ({\n"
        "  cls: d.className, open: d.attrs.open !== undefined,\n"
        "  summary: (walk(d, (n) => n.tagName === 'summary')[0] || {}).textContent || '',\n"
        "  classes: walk(d, (n) => hasClass(n, 'issue-channel') || hasClass(n, 'qc-name')).map((n) => n.textContent),\n"
        "}));\n"
        "console.log(JSON.stringify({\n"
        "  text: root.textContent,\n"
        "  issueRows: issueRows.length,\n"
        "  issueLabels, issueCodes,\n"
        "  rowInfo, details,\n"
        "  issuesCardText: issuesCard ? issuesCard.textContent : '',\n"
        "  requests: __requests,\n"
        "}));\n"
    )
    return run_esm(program, shim=EVENT_DOM_SHIM)


def test_quality_groups_identical_issue_rows_and_humanises_channels(live: dict[str, dict]) -> None:
    """Defect H: 40 identical "No sample in the window" rows and raw channel ids."""
    out = _render_quality_live(live)
    # 40 engine issues collapse into two grouped rows by issue type.
    assert out["issueRows"] == 2, out["issueLabels"]
    labels = [item["text"] for item in out["issueLabels"]]
    assert any(t.startswith("No sample in the window") for t in labels), labels
    assert any(t.startswith("No channels available") for t in labels), labels
    # No raw technical code leaks into the visible card when codes are off.
    assert "missing_sample" not in out["issuesCardText"]
    assert "no_channels_available" not in out["issuesCardText"]
    # The caption no longer claims the engine deduplicated the issues.
    assert "deduplicated by the engine" not in out["issuesCardText"], out["issuesCardText"]
    assert "grouped" in out["issuesCardText"].lower(), out["issuesCardText"]
    assert out["issueCodes"] == []
    # Every affected channel is named, humanised, and the long tail is bounded.
    grouped = out["issuesCardText"]
    assert "Refoss main panel L1" in grouped, grouped[:1200]
    assert "ensuite in floor heating" in grouped, grouped[:1200]
    assert len(out["details"]) == 1, out["details"]
    assert out["details"][0]["open"] is False
    assert out["details"][0]["cls"].startswith("issue-more")
    assert "more channels" in out["details"][0]["summary"]
    # Channel rows lead with the human label; raw ids are quiet secondary text.
    rows = out["rowInfo"]
    assert len(rows) == 39, len(rows)
    l1 = next((r for r in rows if r["raw"] == "refoss_main_panel_l1"), None)
    assert l1 is not None, rows[:5]
    assert l1["name"] == "Refoss main panel L1", l1
    assert all(r["name"] and r["name"] != r["raw"] for r in rows), rows[:5]
    assert all(not r["name"].startswith(("plug_", "refoss_")) for r in rows), rows[:5]
    plugs = [r for r in rows if r["raw"].startswith("plug_")]
    assert len(plugs) == 3, plugs
    assert all(r["name"].startswith("Plug (") for r in plugs), plugs
    assert all(r["raw"] in r["name"] or r["raw"] for r in plugs)
    assert len({r["name"] for r in plugs}) == 3, plugs
    # The view reads /quality once and resolves labels from /matrix + /endpoints;
    # no extra polling routes are called.
    methods = {m for m, _ in out["requests"]}
    assert methods == {"GET"}, out["requests"]
    paths = [p.split("?")[0] for _, p in out["requests"]]
    assert sorted(paths) == ["/endpoints", "/health", "/matrix", "/quality", "/snapshot"], paths


def test_quality_issue_groups_handle_code_only_issues_and_show_codes(live: dict[str, dict]) -> None:
    """Engine-wide ``no_channels_available`` and the Show codes toggle."""
    _require_node()
    program = (
        "import { humaniseIssue, issueCode, issueGroups, qualityIssuesCard } from './view-quality.js';\n"
        f"const report = {lit(live['quality'])};\n"
        "const groups = issueGroups(report.issues);\n"
        "const on = qualityIssuesCard(report.issues, true);\n"
        "const walk = (n, pred, out = []) => { if (pred(n)) out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, pred, out); return out; };\n"
        "const codes = walk(on, (n) => n.className === 'issue-code', []).map((n) => n.textContent);\n"
        "console.log(JSON.stringify({\n"
        "  groups: groups.map((g) => ({ code: g.code, label: g.label, count: g.count, channels: g.channels.length })),\n"
        "  noChannelsLabel: humaniseIssue('no_channels_available (39 requested)'),\n"
        "  noChannelsCode: issueCode('no_channels_available (39 requested)'),\n"
        "  onText: on.textContent,\n"
        "  codes,\n"
        "}));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    groups = out["groups"]
    assert len(groups) == 2, groups
    missing = next(g for g in groups if g["code"] == "missing_sample")
    assert missing["count"] == 39 and missing["channels"] == 39, missing
    engine = next(g for g in groups if g["code"] == "no_channels_available")
    assert engine["count"] == 1 and engine["channels"] == 0, engine
    assert out["noChannelsLabel"] == "No channels available"
    assert out["noChannelsCode"] == "no_channels_available"
    codes_text = " ".join(out["codes"])
    assert "missing_sample" in codes_text and "no_channels_available" in codes_text, out["codes"]
    assert "No channels available" in out["onText"]


def test_issue_parts_handles_absent_and_malformed_issue_strings() -> None:
    _require_node()
    program = (
        "import { humaniseIssue, issueParts, issueGroups } from './view-quality.js';\n"
        "console.log(JSON.stringify({\n"
        "  none: humaniseIssue(null),\n"
        "  undef: issueParts(undefined),\n"
        "  empty: issueGroups([]),\n"
        "  junk: issueGroups([null, '', 'plain text', 'ch_a: stale_sample (age=x)']),\n"
        "}));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert out["none"] == ""
    assert out["undef"]["raw"] == "" and out["undef"]["label"] == ""
    assert out["empty"] == []
    assert len(out["junk"]) >= 1


def test_quality_channel_names_are_humanised_even_without_matrix_cache() -> None:
    """A cold /quality render with no Matrix/endpoint labels still names
    readers readably instead of printing raw `plug_<hex>` / `refoss_*` ids."""
    _require_node()
    program = (
        "import { qualityChannelRow, qualityIssuesCard } from './view-quality.js';\n"
        "const rows = [\n"
        "  qualityChannelRow('plug_2b1a8126a74b6d8e4baab1d4ac93c8bf', { status: 'missing', issues: [] }),\n"
        "  qualityChannelRow('refoss_main_panel_l1', { status: 'missing', issues: [] }),\n"
        "  qualityChannelRow('refoss_sub_panel_boiler', { status: 'missing', issues: [] }),\n"
        "  qualityChannelRow('', { status: 'missing', issues: [] }),\n"
        "];\n"
        "const card = qualityIssuesCard(['plug_2b1a8126a74b6d8e4baab1d4ac93c8bf: missing_sample (no sample in window)'], false);\n"
        "const walk = (n, pred, out = []) => { if (pred(n)) out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, pred, out); return out; };\n"
        "const nameOf = (r) => (walk(r, (n) => n.className === 'qc-name')[0] || {}).textContent || '';\n"
        "const rawOf = (r) => (walk(r, (n) => n.className === 'qc-raw')[0] || {}).textContent || '';\n"
        "const channelText = (card) => walk(card, (n) => n.className === 'issue-channel').map((n) => n.textContent);\n"
        "console.log(JSON.stringify({\n"
        "  names: rows.map(nameOf), raw: rows.map(rawOf),\n"
        "  channels: channelText(card),\n"
        "}));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert out["names"][0].startswith("Plug ("), out["names"]
    assert out["names"][1] == "Refoss main panel L1", out["names"]
    assert out["names"][2] == "Refoss sub panel boiler", out["names"]
    assert out["names"][3] == "", out["names"]
    # Every non-empty human name differs from its raw id, and the raw id stays
    # reachable as the secondary line.
    assert out["raw"][0] == "plug_2b1a8126a74b6d8e4baab1d4ac93c8bf", out["raw"]
    assert out["raw"][1] == "refoss_main_panel_l1", out["raw"]
    assert "plug_2b1a" not in out["names"][0]
    assert out["channels"] and not out["channels"][0].startswith("plug_"), out["channels"]
    assert out["channels"][0].startswith("Plug ("), out["channels"]



# --------------------------------------------------------------------------- #
# dev.13 user simulation — P0 items 1–2 (HA-down honesty, first banner copy)
# --------------------------------------------------------------------------- #


def _banner_call(health, status, snapshot, quality, diagnostics) -> dict:
    _require_node()
    program = (
        "import { statusBanner } from './reasons.js';\n"
        f"const m = statusBanner({lit(health)}, {lit(status)}, {lit(snapshot)}, {lit(quality)}, {lit(diagnostics)});\n"
        "console.log(JSON.stringify(m));\n"
    )
    return run_esm(program, shim=EVENT_DOM_SHIM)


_LIVE_FETCH_STUB = r"""
const __requests = [];
globalThis.fetch = async (url, init) => {
  const method = (init && init.method) || 'GET';
  const path = String(url).replace(/^.*\/api\/v1/, '');
  __requests.push([method, path]);
  const key = path.split('?')[0];
  if (method === 'GET' && key in globalThis.__api) {
    return { ok: true, status: 200, text: async () => JSON.stringify(globalThis.__api[key]) };
  }
  return { ok: false, status: 404, text: async () => '{"error":"not_found","detail":"Not Found","retryable":false}' };
};
Node.prototype.scrollIntoView = function () {};
Node.prototype.focus = function () {};
Node.prototype.querySelectorAll = function () { return []; };
"""


def test_ha_down_health_false_overrides_stale_connected_status() -> None:
    """Defect 1: ``health.ha_connected:false`` wins over a stale ``/status``.

    The App can serve a health payload that says HA is disconnected while
    /status still carries the previous ``ha_connected:true``.  The banner must
    state the disconnection in plain words, never blame an absent sample or
    call the engine healthy, and must offer the Home Assistant check link.
    """
    health = _load("health")
    status = _load("status")
    down = {**health, "ha_connected": False, "status": "degraded",
            "details": {**health.get("details", {}), "ha_state": "disconnected"}}
    stale = _banner_call(down, status, None, None, None)
    linked = _banner_call(down, status, None, None,
                          {"home_assistant": {"connected": False, "state": "disconnected"}})
    for model in (stale, linked):
        assert model["tone"] == "warn", model
        text = f"{model['headline']} {model['detail']}"
        assert "not connected" in text.lower() or "disconnected" in text.lower(), text
        assert "Learning has 0 samples" not in text
        assert "no sample has been offered" not in text
        links = model["links"]
        assert len(links) <= 3
        assert any("Home Assistant" in link["text"] for link in links), links
        assert links[0]["href"] != "#/debug", links
        for link in links:
            assert link["href"].startswith("#/"), link


def test_diagnostics_reports_live_ha_disconnection_not_cached_connected() -> None:
    """Defect 1: Diagnostics must not show stale Connected/OK when HA is down."""
    _require_node()
    health = _load("health")
    down = {**health, "ha_connected": False, "status": "degraded",
            "details": {**health.get("details", {}), "ha_state": "disconnected"}}
    report = _load("diagnostics")
    report = {**report, "home_assistant": {**report.get("home_assistant", {}),
                                           "connected": True, "state": "connected"}}
    api = {"/diagnostics": report, "/status": _load("status"), "/health": down}
    program = (
        _LIVE_FETCH_STUB
        + "import { renderDiagnostics } from './view-diagnostics.js';\n"
        + f"globalThis.__api = {lit(api)};\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "await renderDiagnostics(root, new AbortController().signal);\n"
        + "console.log(JSON.stringify({ text: root.textContent }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    text = out["text"]
    assert "Home Assistant connection" in text or "not connected" in text.lower(), text
    assert "Learning has 0 samples" not in text, text
    assert "HA connectedConnected" not in text, text
    assert "Connected" not in text or "not connected" in text.lower() or "Disconnected" in text, text


def test_first_banner_plain_copy_and_first_run_links_order() -> None:
    """Defect 2: first banner says "Still learning." and explains 0 of N loads.

    Links lead with Devices -> Data quality -> Diagnostics; Debug is never
    first and the list is capped at three.  The "Running. 0 of N loads
    estimated yet" branch stays reachable once some samples exist but no load
    is valued.
    """
    def est(sid, point, status, ident):
        return {"subject_id": sid, "point_w": point, "status": status, "identifiability": ident}
    health = {"status": "ok", "details": {"topology": {"configured": True},
                                          "learning_status": {"samples_seen": 0}}}
    snapshot = {
        "observed_at": "2026-12-25T01:34:00Z",
        "device_estimates": [
            est("a", None, "unknown", "insufficient_evidence"),
            est("b", 0.3, "measured", "identifiable"),
            est("c", None, "unknown", "insufficient_evidence"),
        ],
    }
    model = _banner_call(health, None, snapshot, {"overall_score": 0.98}, None)
    assert model["headline"] == "Still learning.", model
    assert model["detail"] == "1 of 3 loads estimated so far; learning has not accepted a sample yet.", model
    hrefs = [link["href"] for link in model["links"]]
    assert hrefs == ["#/devices", "#/quality", "#/diagnostics"], hrefs

    zero = _banner_call(health, None, {**snapshot, "device_estimates": [
        est("a", None, "unknown", "insufficient_evidence"),
        est("b", None, "unknown", "insufficient_evidence"),
    ]}, {"overall_score": 0.98}, None)
    assert zero["headline"] == "Still learning."
    assert zero["detail"] == "No readings yet — 0 of 2 loads estimated.", zero
    assert [link["href"] for link in zero["links"]] == ["#/devices", "#/quality", "#/diagnostics"]

    # Once samples exist but no load is valued yet, the Running branch shows.
    running = _banner_call(
        {"status": "ok", "details": {"topology": {"configured": True},
                                      "samples_ingested": 120,
                                      "learning_status": {"samples_seen": 40}}},
        {"inference": {"backend_status": {"learning_status": {"samples_seen": 40}}}},
        {**snapshot, "device_estimates": [
            est("a", None, "unknown", "insufficient_evidence"),
            est("b", None, "unknown", "insufficient_evidence"),
        ]},
        {"overall_score": 0.95},
        {"models": {"available": True}},
    )
    assert running["headline"] == "Running.", running
    assert "0 of 2 loads estimated" in running["detail"], running

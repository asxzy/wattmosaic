"""P0-1 / P0-2 / P0-5 (residual) / P0-6 — Overview, Devices and labels on real 4.x payloads.

These tests execute the real shipped ES modules under node through
``tests/unit/panel_harness.py``.  The API payloads are copied verbatim into
``tests/fixtures/v3_live_2026-12-22/`` from a live 4.1.0 engine, so the
assertions pin what the panel shows for the shapes the engine actually
publishes:

* Overview reads ``ReconciliationV3`` (``main_w``, ``identified_w``,
  ``group_w``, ``unknown_w``, ``residual_w``), ``snapshot.observed_at``,
  ``snapshot.system_quality`` and ``health.details.topology``;
* ``unknown_w === null`` renders "not yet known — no numeric unknown load is published right now";
* the Overview matrix summary uses ``/matrix``'s ``physical_total`` and
  ``reader_totals`` when fetched, and never claims "From GET /api/v1/matrix"
  when it did not;
* one adapter (``labels.js``) resolves human labels and device estimates for
  the Overview, the Devices list and the device detail;
* the residual decomposition reads v3 fields and says "Showing latest 25 of
  500" and "Basis: unknown — no residual model yet".
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from tests.unit.panel_harness import DOM_SHIM, EVENT_DOM_SHIM, lit, node_path, run_esm

REPO_ROOT = Path(__file__).resolve().parents[2]
UI_DIR = REPO_ROOT / "addon" / "ui"
FIXTURE_DIR = REPO_ROOT / "tests" / "fixtures" / "v3_live_2026-12-22"

LIVE_DEVICE_ID = "pd_from_ha_2b1a8126a74b6d8e4baab1d4ac93c8bf"
LIVE_PLUG_ID = "plug_2b1a8126a74b6d8e4baab1d4ac93c8bf"
NO_ESTIMATE_DEVICE_ID = "dev_auto_boiler_zone_1_heating"


def _load(name: str) -> dict:
    return json.loads((FIXTURE_DIR / f"{name}.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def live() -> dict[str, dict]:
    names = ("health", "status", "snapshot", "devices", "matrix", "endpoints", "residuals", "quality", "diagnostics")
    return {name: _load(name) for name in names}


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


# Shared scripted fetch: serves a JSON map at ``/api/v1/<path>`` and records
# every request so a test can prove which endpoints the view actually called.
_FETCH_STUB = r"""
const __requests = [];
globalThis.__api = globalThis.__api || {};
globalThis.fetch = async (url, init) => {
  const method = (init && init.method) || 'GET';
  const path = String(url).replace(/^.*\/api\/v1/, '');
  __requests.push([method, path]);
  const key = path.split('?')[0];
  if (method === 'GET' && key in globalThis.__api) {
    const value = globalThis.__api[key];
    if (value === null) return { ok: false, status: 404, text: async () => '{"error":"not_found"}' };
    const body = JSON.stringify(value);
    return { ok: true, status: 200, text: async () => body };
  }
  return { ok: false, status: 404, text: async () => '{"error":"not_found"}' };
};
"""

_WALK_JS = r"""
function __walk(node, out = []) {
  if (!node) return out;
  out.push(node);
  for (const c of (node.children || [])) if (c && c.children) __walk(c, out);
  return out;
}
"""


def _api(live: dict[str, dict], **overrides) -> dict:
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
    api.update(overrides)
    return api


# --------------------------------------------------------------------------- #
# P0-1 — Overview reads ReconciliationV3 / snapshot / health shapes
# --------------------------------------------------------------------------- #


def test_overview_reads_v3_reconciliation_snapshot_and_topology(live: dict[str, dict]) -> None:
    """Stats, hero, reconciliation and system cards use the real 4.x shapes."""
    _require_node()
    program = (
        _FETCH_STUB
        + _WALK_JS
        + "import { overviewStats, overviewHero, reconciliationCard, systemCard } from './view-overview.js';\n"
        + f"const health = {lit(live['health'])};\n"
        + f"const status = {lit(live['status'])};\n"
        + f"const snapshot = {lit(live['snapshot'])};\n"
        + "const recon = snapshot.reconciliation;\n"
        + "const stats = overviewStats(health, status, recon, snapshot);\n"
        + "const hero = overviewHero(recon, health, snapshot);\n"
        + "const recCard = reconciliationCard(recon, snapshot);\n"
        + "const sysCard = systemCard(health, status, snapshot);\n"
        + "console.log(JSON.stringify({\n"
        + "  stats: stats.textContent,\n"
        + "  hero: hero.textContent,\n"
        + "  recon: recCard.textContent,\n"
        + "  system: sysCard.textContent,\n"
        + "}));\n"
    )
    result = run_esm(program, shim=DOM_SHIM)

    reason = "not yet known — no numeric unknown load is published right now"
    stats = result["stats"]
    hero = result["hero"]
    recon = result["recon"]
    system = result["system"]

    # Main power 2105.221 W, accounted derived from (0 + 0) / 2105 = 0%.
    assert re.search(r"2,?105", stats), stats
    assert "0%" in stats
    assert "Engine" in stats and "OK" in stats
    # Quality comes from snapshot.system_quality (0.9597 -> 96%), with its own
    # time, never /status.quality (0.33 -> 33%).
    assert "96%" in stats, stats
    assert "33%" not in stats, stats
    # dev.31 G1: no published unknown model -> Measured residual tile (not an
    # Unknown residual card) with one plain sentence in its hint.
    assert "Measured residual" in stats and "Unknown residual" not in stats, stats
    assert "no numeric unknown load is published right now" in stats, stats

    # Hero: real main total, residual 2063.246 W, topology version/state,
    # Updated from observed_at (never a bare dash), snapshot quality.
    assert re.search(r"2,?105", hero), hero
    assert re.search(r"2,?063", hero), hero
    assert "topo-10" in hero, hero
    assert "structural" in hero.lower(), hero
    assert "Updated" in hero and "Updated —" not in hero, hero
    assert "Updated —" not in hero.replace(" ", " ")
    assert "96%" in hero, hero
    assert "Topology v—" not in hero and "vtopo" not in hero, hero
    # The old all-dash hero must not survive.
    assert not re.search(r"Total incoming power\s*—", hero), hero
    assert "not attributed to any device — no numeric unknown load is published right now" in hero, hero

    # Reconciliation card: main, identified 0.0 W, residual 2,063 W, share,
    # and the null-unknown explanation.
    assert re.search(r"2,?105 W", recon), recon
    assert re.search(r"2,?063 W", recon), recon
    assert re.search(r"0\.0+ W", recon), recon
    assert "Identified" in recon, recon
    assert reason in recon, recon

    # System card exposes the topology state (structural) and version topo-10.
    assert "topo-10" in system, system
    assert "structural" in system.lower(), system


def test_overview_keeps_legacy_reconciliation_fallback() -> None:
    """An old engine that still answers the legacy reconciliation shape works."""
    _require_node()
    legacy = {
        "main_power_w": 1500.0,
        "accounted_fraction": 0.6,
        "unknown_residual_w": 600.0,
        "direct_measured_w": 400.0,
        "inferred_w": 300.0,
        "model_estimated_w": 150.0,
        "configured_prior_w": 50.0,
        "reconciliation_error_w": 5.0,
        "l1_power_w": 800.0,
        "l2_power_w": 700.0,
        "explanation": ["legacy_engine"],
    }
    health = {"status": "ok", "contract_version": "3.9.0", "details": {"topology": {"status": "active"}}}
    program = (
        "import { overviewStats, overviewHero, reconciliationCard } from './view-overview.js';\n"
        f"const legacy = {lit(legacy)};\n"
        f"const health = {lit(health)};\n"
        "console.log(JSON.stringify({\n"
        "  stats: overviewStats(health, null, legacy).textContent,\n"
        "  hero: overviewHero(legacy, health, { timestamp: '2026-11-17T10:00:00+00:00' }).textContent,\n"
        "  recon: reconciliationCard(legacy).textContent,\n"
        "}));\n"
    )
    result = run_esm(program, shim=DOM_SHIM)
    assert "1,500" in result["stats"] or "1500" in result["stats"]
    assert "60%" in result["stats"]
    assert "legacy engine" in result["recon"].lower()


# --------------------------------------------------------------------------- #
# P0-1 / P0-6 — matrix summary uses /matrix or does not claim it
# --------------------------------------------------------------------------- #


def test_overview_matrix_payload_uses_fetched_matrix(live: dict[str, dict]) -> None:
    """fetchOverviewV3 fetches /matrix; the summary uses its real totals."""
    _require_node()
    program = (
        _FETCH_STUB
        + "import { fetchOverviewV3, overviewMatrixPayload, matrixSummaryCard, v3ViewModel } from './view-overview.js';\n"
        + f"globalThis.__api = {lit(_api(live))};\n"
        + "const data = await fetchOverviewV3();\n"
        + "const payload = overviewMatrixPayload(data.snapshot, data.devices, data.residuals, data.matrix);\n"
        + "const model = v3ViewModel(payload);\n"
        + "const card = matrixSummaryCard(model);\n"
        + "const fallback = overviewMatrixPayload(data.snapshot, data.devices, data.residuals, null);\n"
        + "const fallbackCard = matrixSummaryCard(v3ViewModel(fallback), { fromMatrix: false });\n"
        + "console.log(JSON.stringify({\n"
        + "  requests: __requests,\n"
        + "  reader_keys: Object.keys(payload.reader_totals || {}).length,\n"
        + "  physical_total: payload.physical_total,\n"
        + "  readers: model.readers.length,\n"
        + "  card: card.textContent,\n"
        + "  fallback_card: fallbackCard.textContent,\n"
        + "}));\n"
    )
    result = run_esm(program, shim=DOM_SHIM)
    paths = [path for _, path in result["requests"]]
    assert "/matrix" in paths
    assert "/mapping" not in paths
    assert result["reader_keys"] == len(live["matrix"]["reader_totals"])
    assert result["physical_total"]["residual_w"] == pytest.approx(2063.246)
    assert result["physical_total"]["measured_w"] == pytest.approx(0.0)
    assert result["readers"] == 33
    assert "Matrix summary" in result["card"]
    assert "From the matrix summary, reconciled with the snapshot." in result["card"]
    assert "From GET /api/v1/matrix" not in result["card"]
    assert re.search(r"2,?063", result["card"])
    # Without /matrix the summary must not pretend it came from /matrix.
    assert "From the matrix summary" not in result["fallback_card"]
    assert "GET /api/v1/matrix was not available" in result["fallback_card"]


# --------------------------------------------------------------------------- #
# P0-2 — labels.js maps and device estimate adapter
# --------------------------------------------------------------------------- #


def test_labels_maps_and_device_estimate_adapter(live: dict[str, dict]) -> None:
    _require_node()
    legacy = {
        "device_id": "legacy_lamp",
        "name": "Legacy lamp",
        "latest_result": {
            "power_w": 12.5,
            "source": "inferred",
            "confidence_tier": "high",
            "timestamp": "2026-12-22T13:45:39Z",
        },
    }
    placeholder = {
        "device_id": "legacy_group",
        "name": "Legacy group",
        "latest_result": {
            "power_w": 0.0,
            "min_w": 30.0,
            "max_w": 90.0,
            "group_members": ["a", "b"],
            "source": "inferred",
        },
    }
    program = (
        "import { deviceEstimate, deviceLabelMap, displayLabel, readerLabelMap } from './labels.js';\n"
        f"const matrix = {lit(live['matrix'])};\n"
        f"const endpoints = {lit(live['endpoints'])};\n"
        f"const estimate = {lit(live['devices'][0])};\n"
        f"const legacy = {lit(legacy)};\n"
        f"const placeholder = {lit(placeholder)};\n"
        "const dm = deviceLabelMap(matrix, endpoints);\n"
        "const rm = readerLabelMap(matrix, endpoints);\n"
        "const maps = { devices: dm, readers: rm };\n"
        "console.log(JSON.stringify({\n"
        "  dev_plug: displayLabel('device', 'pd_from_ha_2b1a8126a74b6d8e4baab1d4ac93c8bf', maps),\n"
        "  dev_boiler: displayLabel('device', 'dev_auto_boiler_zone_1_heating', maps),\n"
        "  dev_unknown: displayLabel('device', 'missing_id', maps),\n"
        "  reader_l1: displayLabel('reader', 'refoss_main_panel_l1', maps),\n"
        "  reader_plug: displayLabel('reader', 'plug_2b1a8126a74b6d8e4baab1d4ac93c8bf', maps),\n"
        "  reader_unknown: displayLabel('reader', 'nope', maps),\n"
        "  v3: deviceEstimate(estimate, maps),\n"
        "  v3_plain: deviceEstimate(estimate),\n"
        "  legacy: deviceEstimate(legacy),\n"
        "  placeholder: deviceEstimate(placeholder),\n"
        "}));\n"
    )
    result = run_esm(program, shim=DOM_SHIM)
    assert result["dev_plug"] == "Plug"
    assert result["dev_boiler"] == "Boiler Zone 1 heating"
    assert result["dev_unknown"] == "missing_id"
    assert result["reader_l1"] == "Refoss main panel L1"
    assert result["reader_plug"] == "Plug"
    assert result["reader_unknown"] == "nope"

    v3 = result["v3"]
    assert v3["id"] == LIVE_DEVICE_ID
    assert v3["name"] == "Plug"
    assert v3["point_w"] == pytest.approx(0.0)
    assert v3["has_power"] is True
    assert v3["status"] == "measured"
    assert v3["identifiability"] == "identifiable"
    assert v3["bounds"]["lower_w"] == pytest.approx(0.0)
    assert v3["bounds"]["upper_w"] == pytest.approx(0.0)
    assert v3["source_reader_ids"] == [LIVE_PLUG_ID]
    assert v3["updated_at"]
    assert v3["method"] == "direct_reading"
    assert v3["source"] == "direct_measured"

    # P1-6: a v3 estimate carries no confidence_tier; the adapter derives the
    # measured/inferred tier so the card never draws an "Unknown" tier badge.
    assert v3["confidence_tier"] == "tier_3_measured"
    assert result["v3_plain"]["confidence_tier"] == "tier_3_measured"

    # Without a label map, the id is the honest fallback (never "undefined").
    assert result["v3_plain"]["id"] == LIVE_DEVICE_ID
    assert result["v3_plain"]["name"] == LIVE_DEVICE_ID

    assert result["legacy"]["id"] == "legacy_lamp"
    assert result["legacy"]["name"] == "Legacy lamp"
    assert result["legacy"]["point_w"] == pytest.approx(12.5)
    assert result["legacy"]["has_power"] is True
    assert result["legacy"]["source"] == "inferred"
    assert result["legacy"]["confidence_tier"] == "high"

    # A group placeholder (0.0 power_w + group_members) is never a watt.
    assert result["placeholder"]["has_power"] is False
    assert result["placeholder"]["point_w"] is None
    assert result["placeholder"]["bounds"]["lower_w"] == pytest.approx(30.0)
    assert result["placeholder"]["bounds"]["upper_w"] == pytest.approx(90.0)


# --------------------------------------------------------------------------- #
# P0-2 — Devices list, summary, cards and Overview top consumers
# --------------------------------------------------------------------------- #


def test_devices_list_uses_v3_estimates_and_matrix_rows(live: dict[str, dict]) -> None:
    _require_node()
    program = (
        _FETCH_STUB
        + _WALK_JS
        + "import { deviceEntries } from './labels.js';\n"
        + "import { deviceCard, deviceSummary, renderDevices } from './view-devices.js';\n"
        + "import { overviewDevices } from './view-overview.js';\n"
        + f"globalThis.__api = {lit(_api(live))};\n"
        + "const entries = deviceEntries(globalThis.__api['/devices'], globalThis.__api['/matrix'], globalThis.__api['/endpoints']);\n"
        + "const summary = deviceSummary(entries);\n"
        + "const measured = entries.find((e) => e.id === 'pd_from_ha_2b1a8126a74b6d8e4baab1d4ac93c8bf');\n"
        + "const card = deviceCard(measured);\n"
        + "const root = document.createElement('div');\n"
        + "await renderDevices(root, new AbortController().signal);\n"
        + "const nodes = __walk(root);\n"
        + "const cards = nodes.filter((n) => String(n.className || '').includes('device-card'));\n"
        + "const top = overviewDevices(globalThis.__api['/devices'], globalThis.__api['/snapshot'], globalThis.__api['/matrix']);\n"
        + "console.log(JSON.stringify({\n"
        + "  entry_count: entries.length,\n"
        + "  summary_cards: summary.children.map((c) => c.textContent),\n"
        + "  card_href: card.attrs.href,\n"
        + "  card_label: card.attrs['aria-label'],\n"
        + "  card_text: card.textContent,\n"
        + "  card_count: cards.length,\n"
        + "  grid_hrefs: cards.map((c) => c.attrs.href),\n"
        + "  root_text: root.textContent,\n"
        + "  top_text: top.textContent,\n"
        + "  top_hrefs: __walk(top).map((n) => n.attrs && n.attrs.href).filter(Boolean),\n"
        + "  requests: __requests,\n"
        + "}));\n"
    )
    result = run_esm(program, shim=EVENT_DOM_SHIM)

    assert result["entry_count"] == 28
    cards = result["summary_cards"]
    assert cards[0].startswith("Devices") and "28" in cards[0], cards
    assert cards[1].startswith("Direct measured") and "1" in cards[1], cards
    # dev.30: "Unknown 27" beside Diagnostics' learned model read as if no
    # model existed; the count now says a learned model can precede a number.
    assert cards[4].startswith("Not yet estimated") and "27" in cards[4], cards
    assert "model can exist before a device has a number" in cards[4], cards

    expected_href = f"#/device/{LIVE_DEVICE_ID}"
    assert result["card_href"] == expected_href
    assert "undefined" not in result["card_href"]
    assert "undefined" not in result["card_label"]
    assert "Plug" in result["card_label"]
    assert re.search(r"0\.0+ W", result["card_label"])
    assert result["card_count"] == 28
    assert expected_href in result["grid_hrefs"]
    assert all("undefined" not in h for h in result["grid_hrefs"])
    assert "Plug" in result["root_text"]
    assert "Boiler Zone 1 heating" in result["root_text"]
    paths = [path for _, path in result["requests"]]
    assert "/devices" in paths and "/matrix" in paths

    # dev.30 F3: the only measured device is a 0.0 W plug while readers carry
    # a non-zero residual, so Top consumers lists the reader residual rows
    # (plain name + hidden raw id) instead of a lone 0.00 W plug.
    assert "Not yet attributed — reader residual" in result["top_text"]
    assert "All devices (28)" in result["top_text"]
    assert "No device values yet" not in result["top_text"]
    assert "Refoss main panel L1" in result["top_text"]
    assert "refoss_main_panel_l1" in result["top_text"]
    assert "#/matrix/readers/refoss_main_panel_l1" in result["top_hrefs"]
    assert "0.00 W" not in result["top_text"]


def test_render_device_v3_estimate_and_missing_estimate(live: dict[str, dict]) -> None:
    _require_node()
    estimate = live["devices"][0]
    matrix = live["matrix"]
    row_plug = {
        "row_id": LIVE_DEVICE_ID,
        "kind": "device",
        "label": "Plug",
        "operating_state": None,
        "observed_readers": [LIVE_PLUG_ID],
        "mapping_history": [],
        "cells": [c for c in matrix["cells"] if c.get("row_id") == LIVE_DEVICE_ID],
    }
    row_boiler = {
        "row_id": NO_ESTIMATE_DEVICE_ID,
        "kind": "device",
        "label": "Boiler Zone 1 heating",
        "operating_state": None,
        "observed_readers": [],
        "mapping_history": [],
        "cells": [],
    }
    api_estimate = _api(
        live,
        **{
            f"/devices/{LIVE_DEVICE_ID}": estimate,
            f"/devices/{LIVE_DEVICE_ID}/records": [],
            f"/matrix/rows/{LIVE_DEVICE_ID}": row_plug,
            f"/models/{LIVE_DEVICE_ID}": None,
        },
    )
    api_missing = _api(
        live,
        **{
            f"/devices/{NO_ESTIMATE_DEVICE_ID}": None,
            f"/devices/{NO_ESTIMATE_DEVICE_ID}/records": [],
            f"/matrix/rows/{NO_ESTIMATE_DEVICE_ID}": row_boiler,
            f"/models/{NO_ESTIMATE_DEVICE_ID}": None,
        },
    )
    program = (
        _FETCH_STUB
        + "import { state } from './core.js';\n"
        + "import { renderDevice } from './view-devices.js';\n"
        + "const run = async (id, api) => {\n"
        + "  __requests.length = 0;\n"
        + "  globalThis.__api = api;\n"
        + "  state.deviceId = id;\n"
        + "  const root = document.createElement('div');\n"
        + "  await renderDevice(root, new AbortController().signal);\n"
        + "  return { text: root.textContent, requests: __requests.slice() };\n"
        + "};\n"
        + f"const a = await run({lit(LIVE_DEVICE_ID)}, {lit(api_estimate)});\n"
        + f"const b = await run({lit(NO_ESTIMATE_DEVICE_ID)}, {lit(api_missing)});\n"
        + "console.log(JSON.stringify({ estimate: a, missing: b }));\n"
    )
    result = run_esm(program, shim=EVENT_DOM_SHIM)

    est = result["estimate"]
    assert "Plug" in est["text"]
    assert "Device not found" not in est["text"]
    assert "No estimate yet for this device" not in est["text"]
    est_paths = [path for _, path in est["requests"]]
    assert f"/devices/{LIVE_DEVICE_ID}/records" in est_paths
    assert f"/matrix/rows/{LIVE_DEVICE_ID}" in est_paths
    # The estimate is read from the /devices list, not /devices/{id}; the
    # learned model is asked on /models/{id} and a 404 is an honest absence.
    assert f"/devices/{LIVE_DEVICE_ID}" not in est_paths
    assert f"/models/{LIVE_DEVICE_ID}" in est_paths
    assert "/devices" in est_paths

    missing = result["missing"]
    assert "No estimate yet for this device" in missing["text"]
    assert "Boiler Zone 1 heating" in missing["text"]
    assert "Entry state" in missing["text"]
    assert "Device not found" not in missing["text"]
    missing_paths = [path for _, path in missing["requests"]]
    assert f"/matrix/rows/{NO_ESTIMATE_DEVICE_ID}" in missing_paths
    assert f"/devices/{NO_ESTIMATE_DEVICE_ID}" not in missing_paths
    assert f"/models/{NO_ESTIMATE_DEVICE_ID}" in missing_paths


# --------------------------------------------------------------------------- #
# P0-5 — residual decomposition on v3 payloads (legacy stays covered elsewhere)
# --------------------------------------------------------------------------- #


def test_residual_decomposition_v3_fields_and_count(live: dict[str, dict]) -> None:
    _require_node()
    residuals = live["residuals"]
    program = (
        "import { residualDecompositionCard } from './view-devices.js';\n"
        f"const payload = {lit(residuals)};\n"
        "const plain = residualDecompositionCard(payload);\n"
        "const labelled = residualDecompositionCard(payload, { readers: new Map([['plug_2b1a8126a74b6d8e4baab1d4ac93c8bf', 'Plug']]) });\n"
        "console.log(JSON.stringify({ plain: plain.textContent, labelled: labelled.textContent }));\n"
    )
    result = run_esm(program, shim=DOM_SHIM)
    text = result["plain"]
    assert "Residual decomposition" in text
    assert "Showing latest 25 of 500" in text
    assert "Reader" in text
    assert LIVE_PLUG_ID in text
    assert "Basis: unknown — no residual model yet" in text
    # v3 split fields: residual 0.1 W, baseline 0.1 W, dynamic 0.0 W, noise sigma 1.0 W.
    assert "0.10 W" in text
    assert "1.00 W" in text
    assert "Estimator" not in text
    assert "Unresolved" not in text
    # With a label map the reader column shows the human name.
    assert "Plug" in result["labelled"]


# --------------------------------------------------------------------------- #
# P0-1 — core.js live overview update reads v3 shapes
# --------------------------------------------------------------------------- #


def test_update_overview_live_reads_v3_recon(live: dict[str, dict]) -> None:
    _require_node()
    program = (
        "import { state, updateOverviewLive } from './core.js';\n"
        f"const health = {lit(live['health'])};\n"
        f"const status = {lit(live['status'])};\n"
        f"const snapshot = {lit(live['snapshot'])};\n"
        "const makeNode = (text, unit) => ({\n"
        "  textContent: text,\n"
        "  children: [],\n"
        "  unit: unit || null,\n"
        "  append(child) { this.children.push(child); },\n"
        "  querySelector(sel) { return sel === '.unit' ? this.unit : null; },\n"
        "});\n"
        "const fakeRoot = (withUnit) => {\n"
        "  const total = makeNode('—');\n"
        "  const units = withUnit ? [0, 1, 2, 3, 4].map(() => makeNode('')) : [];\n"
        "  const values = [0, 1, 2, 3, 4].map((i) => makeNode('—', withUnit ? units[i] : null));\n"
        "  const stats = [0, 1, 2, 3, 4].map(() => ({}));\n"
        "  return {\n"
        "    total, values,\n"
        "    querySelector(sel) { return sel === '.hero-total .watts' ? total : null; },\n"
        "    querySelectorAll(sel) { return sel === '.stat .stat-value' ? values : sel === '.stat' ? stats : []; },\n"
        "  };\n"
        "};\n"
        "const root = fakeRoot(true);\n"
        "const original = document.getElementById;\n"
        "document.getElementById = (id) => (id === 'view' ? root : original(id));\n"
        "state.view = 'overview';\n"
        "updateOverviewLive(health, status, snapshot, []);\n"
        "const v3 = { total: root.total.textContent, stats: root.values.map((v) => v.textContent) };\n"
        "const legacyRoot = fakeRoot(true);\n"
        "document.getElementById = (id) => (id === 'view' ? legacyRoot : original(id));\n"
        "updateOverviewLive(health, status, { reconciliation: {\n"
        "  main_power_w: 1500, accounted_fraction: 0.6, unknown_residual_w: 600,\n"
        "} }, []);\n"
        "const legacy = { total: legacyRoot.total.textContent, stats: legacyRoot.values.map((v) => v.textContent) };\n"
        "console.log(JSON.stringify({ v3, legacy }));\n"
    )
    result = run_esm(program, shim=DOM_SHIM)
    v3 = result["v3"]
    assert re.search(r"2,?105", v3["total"]), v3
    assert re.search(r"2,?105", v3["stats"][0]), v3
    assert v3["stats"][1] == "0%", v3
    assert v3["stats"][3] == "OK", v3
    assert v3["stats"][4] == "96%", v3

    legacy = result["legacy"]
    assert re.search(r"1,?500", legacy["total"]), legacy
    assert legacy["stats"][1] == "60%", legacy


# --------------------------------------------------------------------------- #
# P0-6 — topology footer no longer claims a contract version from tree.version
# --------------------------------------------------------------------------- #


def test_topology_footer_does_not_claim_contract_version_from_tree() -> None:
    source = (UI_DIR / "view-topology.js").read_text(encoding="utf-8")
    assert "contract v${tree.version}" not in source
    assert not re.search(r"contract v\s*\$\{\s*tree\.version", source)
    # The contract version lives in the panel footer from /health.
    assert "Contract version is shown in the panel footer." in source

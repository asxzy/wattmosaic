"""dev.30 panel fix F4 — raw ids off everywhere, Matrix drill navigation and
accessibility, honest Quality remedies, Topology counts and name ordering.

Failing-first tests for the five fixes in specs/iteration-1/fix-panel-dev30-rawids-a11y.md.
They execute the real shipped ES modules under node through panel_harness.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.unit.panel_harness import DOM_SHIM, EVENT_DOM_SHIM, lit, node_path, run_esm

REPO_ROOT = Path(__file__).resolve().parents[2]
UI_DIR = REPO_ROOT / "addon" / "ui"
DEV15_DIR = REPO_ROOT / "tests" / "fixtures" / "v3_live_dev15_2026-12-25"

PLUG_ID = "pd_from_ha_2b1a8126a74b6d8e4baab1d4ac93c8bf"
PLUG_READER_ID = "plug_2b1a8126a74b6d8e4baab1d4ac93c8bf"
SOFFIT_EAST_ID = "dev_auto_exterior_soffit_east"
STRIP_ID = "dev_auto_master_ensuite_bathroom_master_ensuite_bathroom_strip_lights"


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


def _load(name: str) -> dict:
    return json.loads((DEV15_DIR / f"{name}.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def dev15() -> dict[str, dict]:
    names = (
        "health", "status", "snapshot", "devices", "matrix", "endpoints",
        "residuals", "quality", "diagnostics", "topology_tree", "topology_v3",
    )
    return {name: _load(name) for name in names}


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
    return { ok: true, status: 200, text: async () => JSON.stringify(value) };
  }
  return { ok: false, status: 404, text: async () => '{"error":"not_found"}' };
};
document.querySelector = () => null;
document.querySelectorAll = () => [];
document.getElementById = () => null;
Node.prototype.scrollIntoView = function () {};
Node.prototype.focus = function () {};
Node.prototype.querySelectorAll = function () { return []; };
"""

_EXTRA_SHIM = r"""
if (!('hidden' in Node.prototype)) {
  Object.defineProperty(Node.prototype, 'hidden', {
    get() { return this._hidden === true; },
    set(v) { this._hidden = Boolean(v); },
    configurable: true,
  });
}
if (typeof Node.prototype.focus !== 'function') {
  Node.prototype.focus = function focus() { this._focused = true; };
}
"""

_SHIM = EVENT_DOM_SHIM + _EXTRA_SHIM

_WALK_JS = r"""
const walk = (n, out = []) => { out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };
const hasClass = (n, cls) => String((n && n.className) || '').split(/\s+/).includes(cls);
const hiddenOf = (n) => Boolean(n && (n.hidden === true || (n.attrs && n.attrs.hidden !== undefined)));
const visibleText = (root) => {
  const parts = [];
  const rec = (n) => {
    if (!n || hiddenOf(n)) return;
    if (n instanceof Node) {
      if (n.children && n.children.length) { for (const c of n.children) rec(c); }
      else if (n._text) parts.push(String(n._text));
    } else { parts.push(String(n)); }
  };
  rec(root);
  return parts.join(' ');
};
"""


# --------------------------------------------------------------------------- #
# Fix 1 — raw ids never default-visible with Raw IDs off
# --------------------------------------------------------------------------- #


def test_cell_drill_hides_versions_timestamps_group_and_has_no_empty_evidence_chips(dev15: dict) -> None:
    """Drill provenance keeps raw versions/ISO/groups in hidden spans, title only."""
    _require_node()
    cell = next(c for c in dev15["matrix"]["cells"] if c["row_id"] == SOFFIT_EAST_ID)
    cell = json.loads(json.dumps(cell))
    cell["group_id"] = "grp_living_lights"
    cell["provenance"]["evidence_refs"] = [
        {"kind": "observation", "id": "refoss_main_panel_l2"},
        {"kind": "ha_event", "id": ""},
    ]
    program = (
        _WALK_JS
        + "import { state } from './core.js';\n"
        + "import { matrixCellDrill } from './matrix-drill.js';\n"
        + f"const payload = {lit(dev15['matrix'])};\n"
        + f"const cell = {lit(cell)};\n"
        + "state.matrix.showRawIds = false;\n"
        + "const offNode = matrixCellDrill(cell, payload, { devices: [], snapshot: null });\n"
        + "const offText = visibleText(offNode);\n"
        + "const offAll = offNode.textContent;\n"
        + "const chips = walk(offNode).filter((n) => hasClass(n, 'chip')).length;\n"
        + "state.matrix.showRawIds = true;\n"
        + "const onNode = matrixCellDrill(cell, payload, { devices: [], snapshot: null });\n"
        + "const onText = visibleText(onNode);\n"
        + "console.log(JSON.stringify({ offText, offAll, chips, onText, onAll: onNode.textContent }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    off = out["offText"]
    assert "topo-" not in off and "map-" not in off and "mset-" not in off and "mdl-" not in off, off
    assert "2026-12-25T" not in off, off
    assert "grp_living_lights" not in off, off
    # The empty-id ha_event ref is dropped entirely.  dev.31 G3: a chip with no
    # plain label and Raw IDs off is dropped too (never a bare "observation:"),
    # so no evidence chip remains off; Raw IDs on restores the id chip.
    assert out["chips"] == 0, out["chips"]
    assert "ha_event" not in out["offAll"], out["offAll"][:400]
    assert "observation:" not in out["offAll"], out["offAll"][:400]
    # The human row/reader names and the Last matched row stay visible.
    assert "Soffit East" in off and "Refoss main panel L2" in off, off
    assert "Last matched" in off, off
    # The raw ids remain in the DOM for Raw IDs on.
    assert "topo-173" in out["offAll"] and "grp_living_lights" in out["offAll"], out["offAll"][:400]
    on = out["onText"]
    assert "topo-173" in on and "map-29" in on, on
    assert "grp_living_lights" in on, on
    assert "2026-12-23T" in on, on


def test_cell_drill_no_estimate_branch_also_hides_raw_versions_and_iso(dev15: dict) -> None:
    _require_node()
    cell = next(c for c in dev15["matrix"]["cells"] if c["row_id"] == SOFFIT_EAST_ID)
    program = (
        _WALK_JS
        + "import { state } from './core.js';\n"
        + "import { matrixCellDrill } from './matrix-drill.js';\n"
        + f"const payload = {lit(dev15['matrix'])};\n"
        + f"const cell = {lit(cell)};\n"
        + "state.matrix.showRawIds = false;\n"
        + "const off = visibleText(matrixCellDrill(cell, payload, { devices: [], snapshot: null }));\n"
        + "state.matrix.showRawIds = true;\n"
        + "const on = visibleText(matrixCellDrill(cell, payload, { devices: [], snapshot: null }));\n"
        + "console.log(JSON.stringify({ off, on }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert "2026-12-25T" not in out["off"], out["off"]
    assert "topo-" not in out["off"] and "map-" not in out["off"], out["off"]
    assert "topo-" in out["on"], out["on"]


def test_topology_hierarchy_subtitles_hidden_at_every_width_until_raw_on(dev15: dict) -> None:
    _require_node()
    tree = json.loads(json.dumps(dev15["topology_tree"]))
    roots = tree.get("roots") or tree.get("nodes") or []
    if roots:
        roots[0]["subtitle"] = "refoss_main_panel_l1"
    program = (
        _WALK_JS
        + "import { state } from './core.js';\n"
        + "import { hierarchyRow, topologyHierarchyCard, hierarchyNodes, nodeKey } from './view-topology.js';\n"
        + f"const tree = {lit(tree)};\n"
        + "state.matrix.showRawIds = false;\n"
        + "const root = topologyHierarchyCard({}, tree);\n"
        + "const rawSubs = walk(root).filter((n) => hasClass(n, 'hier-sub') && /^(refoss_|plug_|vec_)/.test(n.textContent));\n"
        + "const visibleRawSubs = rawSubs.filter((n) => !hiddenOf(n));\n"
        + "state.matrix.showRawIds = true;\n"
        + "const rootOn = topologyHierarchyCard({}, tree);\n"
        + "const rawSubsOn = walk(rootOn).filter((n) => hasClass(n, 'hier-sub') && /^(refoss_|plug_|vec_)/.test(n.textContent));\n"
        + "console.log(JSON.stringify({ raw: rawSubs.length, visibleRaw: visibleRawSubs.length, rawOnHidden: rawSubsOn.filter(hiddenOf).length, rawOn: rawSubsOn.length }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    # The fixture card renders raw hierarchy subtitles; every one is hidden off.
    assert out["raw"] > 0, out
    assert out["visibleRaw"] == 0, out
    assert out["rawOnHidden"] == 0, out


def test_topology_version_tile_hides_raw_fallback_id(dev15: dict) -> None:
    _require_node()
    v3 = json.loads(json.dumps(dev15["topology_v3"]))
    v3.pop("version", None)
    tree = json.loads(json.dumps(dev15["topology_tree"]))
    program = (
        _WALK_JS
        + "import { state } from './core.js';\n"
        + "import { topologySummary, topologyModel } from './view-topology.js';\n"
        + f"const model = topologyModel({{ v3: {lit(v3)}, endpoints: [], tree: {lit(tree)}, health: null }});\n"
        + "state.matrix.showRawIds = false;\n"
        + f"const out = topologySummary(model, {lit(tree)});\n"
        + "const off = visibleText(out);\n"
        + "state.matrix.showRawIds = true;\n"
        + f"const outOn = topologySummary(model, {lit(tree)});\n"
        + "const on = visibleText(outOn);\n"
        + "const raw = String(model.version_id || '');\n"
        + "console.log(JSON.stringify({ raw, off, on, all: out.textContent }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    raw = out["raw"]
    assert raw.startswith("topo-"), out
    assert raw not in out["off"], out["off"]
    assert raw in out["on"] or raw in out["all"], out


def test_short_id_strips_plug_prefix_and_keeps_readable_code(dev15: dict) -> None:
    _require_node()
    program = (
        "import { shortId, displayLabel, buildLabelMaps } from './labels.js';\n"
        f"const maps = buildLabelMaps({lit(dev15['matrix'])}, {lit(dev15['endpoints'])});\n"
        "console.log(JSON.stringify({\n"
        "  plug: shortId('plug_2b1a8126a74b6d8e4baab1d4ac93c8bf'),\n"
        "  device: shortId('pd_from_ha_2b1a8126a74b6d8e4baab1d4ac93c8bf'),\n"
        "  reader: displayLabel('reader', 'plug_2b1a8126a74b6d8e4baab1d4ac93c8bf', maps, { duplicates: maps.counts }),\n"
        "}));\n"
    )
    out = run_esm(program, shim=DOM_SHIM)
    assert "plug_" not in out["plug"], out
    assert out["plug"] == out["device"], out
    assert out["plug"].endswith("…"), out
    assert "plug_" not in out["reader"] and "2b1a" in out["reader"], out


def test_case_only_duplicate_helper_reports_pairs_without_renaming() -> None:
    _require_node()
    program = (
        "import { caseOnlyDuplicates } from './labels.js';\n"
        "const maps = { devices: new Map([\n"
        "  ['dev_a', 'cybertruck'],\n"
        "  ['dev_b', 'Cybertruck'],\n"
        "  ['dev_c', 'Plug'],\n"
        "]), readers: new Map([['plug_a', 'plug'], ['plug_b', 'PLUG']]) };\n"
        "const found = caseOnlyDuplicates(maps);\n"
        "console.log(JSON.stringify({ found }));\n"
    )
    out = run_esm(program, shim=DOM_SHIM)
    found = out["found"]
    assert isinstance(found, dict), found
    texts = json.dumps(found).lower()
    assert "cybertruck" in texts and "plug" in texts, found


# --------------------------------------------------------------------------- #
# Fix 2 — Matrix accessibility + hash/Escape/deep-link drill navigation
# --------------------------------------------------------------------------- #


def test_matrix_row_and_cell_are_named_accessibility_controls(dev15: dict) -> None:
    _require_node()
    payload = {
        "columns": [{
            "node_id": "r", "level": "L4", "label": "Refoss main panel L1", "kind": "reader",
            "reader_id": "refoss_main_panel_l1", "annotations": [], "children": [],
        }],
        "rows": [{
            "node_id": "d1", "kind": "device", "label": "Soffit South",
            "row_id": "dev_auto_soffit_south", "children": [],
        }],
        "cells": [dict(dev15["matrix"]["cells"][0], row_id="dev_auto_soffit_south", reader_id="refoss_main_panel_l1", row_kind="device")],
        "reader_totals": {}, "physical_total": {}, "stale_sources": [],
    }
    program = (
        _WALK_JS
        + "import { matrixGridCard } from './view-matrix.js';\n"
        + f"const payload = {lit(payload)};\n"
        + "const card = matrixGridCard(payload, () => {}, {}, () => {});\n"
        + "const rows = walk(card).filter((n) => n.tagName === 'th' && hasClass(n, 'matrix-row-clickable'));\n"
        + "const cells = walk(card).filter((n) => hasClass(n, 'matrix-cell-btn'));\n"
        + "console.log(JSON.stringify({\n"
        + "  row: rows.map((n) => ({ role: n.attrs.role, aria: n.attrs['aria-label'], tab: n.attrs.tabindex })),\n"
        + "  cell: cells.map((n) => ({ aria: n.attrs['aria-label'], title: n.attrs.title })),\n"
        + "}));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert out["row"], out
    for row in out["row"]:
        assert row["role"] == "button", row
        assert row["aria"] and row["aria"].startswith("Row: "), row
    assert any("Soffit South" in row["aria"] for row in out["row"]), out["row"]
    assert out["cell"], out
    for cell in out["cell"]:
        assert cell["aria"], cell
        assert "×" in cell["aria"], cell


_FETCH_API_JS = r"""
globalThis.fetch = async (url) => {
  const path = String(url).replace(/^.*\/api\/v1/, '');
  const key = path.split('?')[0];
  if (key in globalThis.__api) {
    return { ok: true, status: 200, text: async () => JSON.stringify(globalThis.__api[key]) };
  }
  return { ok: false, status: 404, text: async () => '{"error":"not_found"}' };
};
Node.prototype.scrollIntoView = function () {};
Node.prototype.focus = function () {};
Node.prototype.querySelectorAll = function () { return []; };
"""


def test_matrix_click_pushes_drill_hash_back_closes_and_deep_link_reopens(dev15: dict) -> None:
    _require_node()
    api = {f"/{k}": v for k, v in dev15.items()}
    api["/topology/tree"] = dev15["topology_tree"]
    api["/topology/v3"] = dev15["topology_v3"]
    cell = next(c for c in dev15["matrix"]["cells"] if c["row_id"] == SOFFIT_EAST_ID)
    program = (
        _WALK_JS
        + _EXTRA_SHIM
        + _FETCH_API_JS
        + "if (!document.querySelector) document.querySelector = () => null;\n"
        + "if (!Node.prototype.removeAttribute) Node.prototype.removeAttribute = function () {};\n"
        + "const _origGetById = document.getElementById;\n"
        + "document.getElementById = (id) => _origGetById(id) || document.createElement('span');\n"
        + "if (!document.addEventListener) { document._listeners = {}; document.addEventListener = (t, fn) => { (document._listeners[t] ||= []).push(fn); }; }\n"
        + "import { state, applyRoute, parseHash } from './core.js';\n"
        + "import { renderMatrix } from './view-matrix.js';\n"
        + "import { slots } from './slots.js';\n"
        + "slots.renderMatrix = renderMatrix;\n"
        + f"globalThis.__api = {lit(api)};\n"
        + f"const cellRow = {lit(cell['row_id'])};\n"
        + f"const cellReader = {lit(cell['reader_id'])};\n"
        + "const root = document.createElement('div');\n"
        + "root.id = 'view';\n"
        + "document.body.append(root);\n"
        + "state.view = 'matrix';\n"
        + "location.hash = '#/matrix';\n"
        + "await renderMatrix(root, new AbortController().signal);\n"
        + "const host = () => walk(document.body).find((n) => n.id === 'matrix-drill-host');\n"
        + "const cellBtn = walk(root).find((n) => hasClass(n, 'matrix-cell-btn') && n.attrs['aria-label'] && n.attrs['aria-label'].includes('Soffit East') && n.attrs['aria-label'].includes('Refoss main panel L2'));\n"
        + "cellBtn._listeners.click[0]();\n"
        + "const afterCell = { hash: location.hash, drillOpen: !host().hidden, title: (host().textContent || '').slice(0, 120) };\n"
        + "// Back: browser pops the hash to #/matrix without a click; the router applies it.\n"
        + "location.hash = '#/matrix';\n"
        + "applyRoute();\n"
        + "await new Promise((r) => setTimeout(r, 20));\n"
        + "const afterBack = { hash: location.hash, drillOpen: host() ? !host().hidden : false };\n"
        + "// Deep link: refresh on a drill hash reopens the drill.\n"
        + "location.hash = '#/matrix/cells/' + encodeURIComponent(cellRow) + '/' + encodeURIComponent(cellReader);\n"
        + "applyRoute();\n"
        + "await new Promise((r) => setTimeout(r, 200));\n"
        + "const afterDeep = { parsed: parseHash(), drillOpen: host() ? !host().hidden : false, title: host() ? host().textContent : '', rootText: (root.textContent || '').slice(0, 300), hash: location.hash };\n"
        + "// Escape closes the drill and returns to #/matrix.\n"
        + "if (typeof document.addEventListener === 'function') {\n"
        + "  for (const fn of (document._listeners && document._listeners.keydown) || []) fn({ key: 'Escape' });\n"
        + "} else {\n"
        + "  const close = walk(host()).find((n) => n.tagName === 'button' && String(n.textContent).trim() === 'Close');\n"
        + "  if (close) close._listeners.click[0]({ target: { closest: (sel) => (sel === '#matrix-drill-host' ? host() : null) } });\n"
        + "}\n"
        + "const afterEsc = { hash: location.hash, drillOpen: host() ? !host().hidden : false };\n"
        + "console.log(JSON.stringify({ afterCell, afterBack, afterDeep, afterEsc }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert out["afterCell"]["hash"].startswith("#/matrix/cells/"), out
    assert cell["row_id"].split("_")[0] in out["afterCell"]["hash"] or SOFFIT_EAST_ID in out["afterCell"]["hash"], out
    assert out["afterCell"]["drillOpen"] is True, out
    assert out["afterBack"]["drillOpen"] is False, out
    assert out["afterDeep"]["drillOpen"] is True, out
    assert "Mapping status" in out["afterDeep"]["title"], out
    assert out["afterEsc"]["drillOpen"] is False, out
    assert out["afterEsc"]["hash"] == "#/matrix", out


def test_drill_close_returns_hash_to_matrix() -> None:
    _require_node()
    program = (
        _WALK_JS
        + _EXTRA_SHIM
        + "import { matrixRowDrill } from './matrix-drill.js';\n"
        + "location.hash = '#/matrix/rows/dev_auto_soffit_south';\n"
        + "const host = document.createElement('section'); host.id = 'matrix-drill-host'; host.hidden = false;\n"
        + "const card = matrixRowDrill({}, 'dev_auto_soffit_south');\n"
        + "host.append(card); document.body.append(host);\n"
        + "const close = walk(card).find((n) => n.tagName === 'button' && String(n.textContent).trim() === 'Close');\n"
        + "close._listeners.click[0]({ target: { closest: (sel) => (sel === '#matrix-drill-host' ? host : null) } });\n"
        + "console.log(JSON.stringify({ hash: location.hash, hidden: host.hidden }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert out["hidden"] is True, out
    assert out["hash"] == "#/matrix", out


# --------------------------------------------------------------------------- #
# Fix 3 — Quality remedies actionable + HA-down score annotation
# --------------------------------------------------------------------------- #


def test_quality_remedies_are_truthful_and_link_to_topology() -> None:
    _require_node()
    program = (
        _WALK_JS
        + "import { qualityIssuesCard } from './view-quality.js';\n"
        + "const issues = [\n"
        + "  'refoss_main_panel_l1: age_high (age=218s expected~15s)',\n"
        + "  'plug_a: phase_unknown (topology phase unconfirmed)',\n"
        + "  'plug_b: missing_sample (no sample in window)',\n"
        + "  'plug_c: sensor_unavailable (no sample in window)',\n"
        + "  'plug_d: stale_sample (age=240s)',\n"
        + "];\n"
        + "const card = qualityIssuesCard(issues, false);\n"
        + "const rows = walk(card).filter((n) => hasClass(n, 'issue'));\n"
        + "const info = rows.map((row) => ({\n"
        + "  label: (walk(row).find((n) => hasClass(n, 'issue-label')) || {}).textContent || '',\n"
        + "  next: (walk(row).find((n) => hasClass(n, 'next-step')) || {}).textContent || '',\n"
        + "  links: walk(row).filter((n) => n.tagName === 'a').map((a) => ({ href: a.attrs.href, text: a.textContent })),\n"
        + "}));\n"
        + "const fbCard = qualityIssuesCard(['plug_z: some_new_code (detail)'], false);\n"
        + "const fbRow = walk(fbCard).find((n) => hasClass(n, 'issue'));\n"
        + "const fbText = (walk(fbRow).find((n) => hasClass(n, 'next-step')) || {}).textContent || '';\n"
        + "console.log(JSON.stringify({ info, fbText }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    by_label = {row["label"].lower(): row for row in out["info"]}
    age = next(row for label, row in by_label.items() if "age high" in label)
    assert "integration or cable" in age["next"].lower(), age
    assert "not reported recently" in age["next"].lower(), age
    assert any(link["href"] == "#/topology" for link in age["links"]), age
    phase = next(row for label, row in by_label.items() if "phase" in label)
    assert "electrical leg" in phase["next"].lower(), phase
    assert "no phase control in this panel yet" in phase["next"].lower(), phase
    assert "electrician" not in phase["next"].lower() and "update topology" not in phase["next"].lower(), phase
    assert phase["links"] == [], phase
    missing = next(row for label, row in by_label.items() if "no sample" in label)
    assert any(link["href"] == "#/topology" for link in missing["links"]), missing
    stale = next(row for label, row in by_label.items() if "stale" in label)
    assert any(link["href"] == "#/topology" for link in stale["links"]), stale
    sensor = next(row for label, row in by_label.items() if "sensor" in label)
    assert "powered" in sensor["next"].lower() or "connected" in sensor["next"].lower(), sensor
    assert any(link["href"] == "#/topology" for link in sensor["links"]), sensor
    # A raw unknown code never leaks a raw code; the fallback stays plain Help.
    assert "no automatic fix" in out["fbText"].lower(), out["fbText"]
    assert "some_new_code" not in out["fbText"], out["fbText"]


def test_quality_score_is_annotated_when_ha_is_down() -> None:
    _require_node()
    api = {
        "/quality": _load("quality"),
        "/matrix": _load("matrix"),
        "/endpoints": _load("endpoints"),
        "/health": {"status": "degraded", "ha_connected": False,
                    "details": {"ha_connected": False, "ha_state": "disconnected"}},
        "/snapshot": _load("snapshot"),
    }
    program = (
        _WALK_JS
        + _FETCH_API_JS
        + "import { renderQuality, qualityScoreCard } from './view-quality.js';\n"
        + f"globalThis.__api = {lit(api)};\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "await renderQuality(root, new AbortController().signal);\n"
        + "const report = globalThis.__api['/quality'];\n"
        + "const plain = qualityScoreCard(report).textContent;\n"
        + "console.log(JSON.stringify({ text: root.textContent, plain }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert "based on the last reading before Home Assistant disconnected" in out["text"], out["text"][:600]
    assert "based on the last reading before Home Assistant disconnected" not in out["plain"], out["plain"][:400]


# --------------------------------------------------------------------------- #
# Fix 4 — Topology DEVICES tile wording + Devices summary
# --------------------------------------------------------------------------- #


def test_topology_devices_tile_explains_two_universes(dev15: dict) -> None:
    _require_node()
    program = (
        "import { topologySummary, topologyModel } from './view-topology.js';\n"
        + f"const model = topologyModel({{ v3: {lit(dev15['topology_v3'])}, endpoints: {lit(dev15['endpoints'])}, "
        + f"tree: {lit(dev15['topology_tree'])}, health: {lit(dev15['health'])} }});\n"
        + f"const out = topologySummary(model, {lit(dev15['topology_tree'])});\n"
        + "console.log(JSON.stringify({ text: out.textContent }));\n"
    )
    text = run_esm(program, shim=EVENT_DOM_SHIM)["text"]
    assert "20 / 38 placed on circuits" in text, text
    assert "15 measurement circuits unplaced" in text, text
    assert "0 devices" not in text, text
    assert "0 unplaced devices" not in text, text
    assert "18 of the 38 Home Assistant devices are not placed on a circuit in this topology yet" in text, text
    # The tile now says the two counts are different universes.
    assert "tree" in text.lower() and ("different sets" in text.lower() or "different universes" in text.lower()
                                       or "not the same" in text.lower() or "separate" in text.lower()), text


def test_devices_summary_renames_unknown_and_hints_model(dev15: dict) -> None:
    _require_node()
    program = (
        _WALK_JS
        + "import { deviceEntries } from './labels.js';\n"
        + "import { deviceSummary } from './view-devices.js';\n"
        + f"const entries = deviceEntries({lit(dev15['devices'])}, {lit(dev15['matrix'])}, {lit(dev15['endpoints'])});\n"
        + "const summary = deviceSummary(entries);\n"
        + "const cards = walk(summary).filter((n) => hasClass(n, 'stat')).map((c) => ({\n"
        + "  label: (walk(c).find((n) => hasClass(n, 'stat-label')) || {}).textContent || '',\n"
        + "  value: (walk(c).find((n) => hasClass(n, 'stat-value')) || {}).textContent || '',\n"
        + "  hint: (walk(c).find((n) => hasClass(n, 'stat-hint')) || {}).textContent || '',\n"
        + "}));\n"
        + "console.log(JSON.stringify({ cards }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    labels = [c["label"] for c in out["cards"]]
    assert not any(lbl.strip().lower() == "unknown" for lbl in labels), labels
    last = out["cards"][-1]
    assert "not yet estimated" in last["label"].lower(), last
    assert "model can exist before a device has a number" in last["hint"].lower(), last


# --------------------------------------------------------------------------- #
# Fix 5 — deterministic Power tie-break, sort hint, consistent shape codes
# --------------------------------------------------------------------------- #


def test_power_sort_ties_are_name_ordered_and_deterministic(dev15: dict) -> None:
    _require_node()
    entries = [
        {"id": "dev_z", "name": "Zebra", "has_power": False, "point_w": None, "source": "unknown"},
        {"id": "dev_a", "name": "Alpha", "has_power": False, "point_w": None, "source": "unknown"},
        {"id": "dev_m", "name": "Middle", "has_power": False, "point_w": None, "source": "unknown"},
        {"id": "dev_p", "name": "Plugged", "has_power": True, "point_w": 12.0, "source": "direct_measured"},
    ]
    program = (
        _WALK_JS
        + _EXTRA_SHIM
        + "import { state } from './core.js';\n"
        + "import { paintDeviceGrid } from './view-devices.js';\n"
        + f"const entries = {lit(entries)};\n"
        + "state.devicesSort = 'power'; state.devicesFilter = '';\n"
        + "const run = () => {\n"
        + "  const c = document.createElement('div');\n"
        + "  paintDeviceGrid(c, entries);\n"
        + "  return walk(c).filter((n) => hasClass(n, 'device-card')).map((n) => (walk(n).find((x) => hasClass(x, 'dc-name')) || {}).textContent);\n"
        + "};\n"
        + "console.log(JSON.stringify({ first: run(), second: run() }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert out["first"] == ["Plugged", "Alpha", "Middle", "Zebra"], out
    assert out["first"] == out["second"], out
    src = (UI_DIR / "view-devices.js").read_text(encoding="utf-8")
    assert "Ties keep name order" in src


def test_duplicate_names_use_consistent_code_without_plug_prefix(dev15: dict) -> None:
    _require_node()
    program = (
        "import { deviceEntries } from './labels.js';\n"
        + f"const entries = deviceEntries({lit(dev15['devices'])}, {lit(dev15['matrix'])}, {lit(dev15['endpoints'])});\n"
        + "const names = entries.map((e) => e.name);\n"
        + "console.log(JSON.stringify({ plugs: names.filter((n) => n.startsWith('Plug (')),\n"
        + "  south: names.filter((n) => n.startsWith('Soffit South (')) }));\n"
    )
    out = run_esm(program, shim=DOM_SHIM)
    assert len(out["plugs"]) == 3 and all("plug_" not in n for n in out["plugs"]), out["plugs"]
    assert all(n.endswith("…)") for n in out["plugs"]), out["plugs"]
    assert len(set(out["plugs"])) == 3, out["plugs"]
    assert len(set(out["south"])) == 2, out["south"]


def test_devices_page_notes_case_only_duplicates_and_version_history_hides_raw_ids() -> None:
    """Case-only HA entries keep their names with one note; topo-352 stays behind Raw IDs."""
    _require_node()
    program = (
        _WALK_JS
        + "import { state } from './core.js';\n"
        + "import { versionHistoryCard } from './view-devices.js';\n"
        + "const versions = { versions: [{ version_id: 'topo-352', version_number: 352, status: 'active', edge_count: 414 }] };\n"
        + "state.matrix.showRawIds = false;\n"
        + "const off = versionHistoryCard(null, null, versions);\n"
        + "state.matrix.showRawIds = true;\n"
        + "const on = versionHistoryCard(null, null, versions);\n"
        + "console.log(JSON.stringify({\n"
        + "  offVisible: visibleText(off), offText: off.textContent,\n"
        + "  onVisible: visibleText(on), onText: on.textContent,\n"
        + "}));\n"
        + "import { CASE_ONLY_NOTE } from './labels.js';\n"
        + "console.log(CASE_ONLY_NOTE);\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert "topo-352" not in out["offVisible"], out["offVisible"]
    assert "v352" in out["offVisible"], out["offVisible"]
    assert "topo-352" in out["offText"], "raw id stays in DOM/title"
    assert "topo-352" in out["onVisible"], out["onVisible"]
    src = (UI_DIR / "view-devices.js").read_text(encoding="utf-8")
    assert "caseOnlyDuplicates" in src and "CASE_ONLY_NOTE" in src
    labels_src = (UI_DIR / "labels.js").read_text(encoding="utf-8")
    assert "Two Home Assistant entries differ only by letter case" in labels_src

"""dev.37 item 190 panel side: off-tree rows never look confirmed.

Pure helpers, the Matrix view, the Devices list/detail and the Overview are
executed through the real shipped ES modules under node.  The dev.15 fixture
is the live shape: 20 devices placed on the active topology tree, 38 matrix
device rows (18 off-tree, 25 off-tree cells, 4 stored ``confirmed_inferred``).
Placed rows and the raw no-tree behaviour stay unchanged; stored fixtures are
never mutated by the panel.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.unit.panel_harness import EVENT_DOM_SHIM, lit, node_path, run_esm

REPO_ROOT = Path(__file__).resolve().parents[2]
DEV15_DIR = REPO_ROOT / "tests" / "fixtures" / "v3_live_dev15_2026-12-25"
DEV30_DIR = REPO_ROOT / "tests" / "fixtures" / "v3_live_dev30_2026-12-27"

PLUG = "pd_from_ha_2b1a8126a74b6d8e4baab1d4ac93c8bf"
DOCK = "dev_auto_basement_laundry_basement_dock_mop_drying"
TOILET = "dev_auto_basement_bathroom_basement_bathroom_toilet_pot_lights"
SOFFIT_EAST = "dev_auto_exterior_soffit_east"
STRIP = "dev_auto_master_ensuite_bathroom_master_ensuite_bathroom_strip_lights"
SOFFIT_SOUTH_A = "dev_auto_soffit_south"
SOFFIT_SOUTH_B = "dev_auto_soffit_south_named"


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


def _load(directory: Path, name: str) -> dict:
    return json.loads((directory / f"{name}.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def dev15() -> dict:
    return {
        name: _load(DEV15_DIR, name)
        for name in ("devices", "matrix", "endpoints", "diagnostics", "status", "health", "topology_tree")
    }


_FETCH = r"""
const __requests = [];
const __api = {};
globalThis.fetch = async (url, init) => {
  const method = (init && init.method) || 'GET';
  const path = String(url).replace(/^.*\/api\/v1/, '');
  __requests.push(path);
  const key = path.split('?')[0];
  if (key in __api && __api[key] !== null) {
    return { ok: true, status: 200, text: async () => JSON.stringify(__api[key]) };
  }
  return { ok: false, status: 404, text: async () => '{"error":"not_found","detail":"Not Found","retryable":false}' };
};
if (!document.querySelector) document.querySelector = () => null;
if (!document.querySelectorAll) document.querySelectorAll = () => [];
if (!document.getElementById) document.getElementById = () => null;
const __origGet = document.getElementById.bind(document);
document.getElementById = (id) => __origGet(id) || null;
Node.prototype.scrollIntoView = function () {};
Node.prototype.focus = function () {};
Node.prototype.querySelectorAll = function () { return []; };
"""

_SHIM = EVENT_DOM_SHIM + r"""
if (!('hidden' in Node.prototype)) {
  Object.defineProperty(Node.prototype, 'hidden', {
    get() { return this._hidden === true; },
    set(v) { this._hidden = Boolean(v); },
    configurable: true,
  });
}
document.activeElement = null;
"""

_WALK = r"""
const walk = (n, out = []) => {
  if (!n || !(n instanceof Node)) return out;
  out.push(n);
  for (const c of n.children || []) if (c instanceof Node) walk(c, out);
  return out;
};
const hasClass = (n, cls) => String((n && n.className) || '').split(/\s+/).includes(cls);
const visibleText = (root) => {
  const parts = [];
  const rec = (n) => {
    if (!n) return;
    if (n instanceof Node) {
      if (n.hidden === true) return;
      for (const c of n.children || []) rec(c);
      if (!n.children.length && n._text) parts.push(String(n._text));
    } else parts.push(String(n));
  };
  rec(root);
  return parts.join(' ');
};
"""


# --------------------------------------------------------------------------- #
# 1. Pure helpers: neutralise only device/component rows not on the tree.
# --------------------------------------------------------------------------- #


def _cells(matrix: dict) -> list[dict]:
    return list(matrix["cells"])


def test_neutralise_off_tree_cell_keeps_placed_and_raw_input_untouched(dev15: dict) -> None:
    _require_node()
    matrix = dev15["matrix"]
    off = next(c for c in matrix["cells"] if c["row_id"] == STRIP)
    on = next(c for c in matrix["cells"] if c["row_id"] == PLUG)
    program = (
        "import { neutraliseOffTreeCell, cellView } from './matrix-model.js';\n"
        f"const tree = {lit(dev15['topology_tree'])};\n"
        "import { placedDeviceIds } from './labels.js';\n"
        "const placed = placedDeviceIds(tree);\n"
        f"const off = {lit(off)};\n"
        f"const on = {lit(on)};\n"
        "const offBefore = JSON.stringify(off);\n"
        "const nOff = neutraliseOffTreeCell(off, placed);\n"
        "const nOn = neutraliseOffTreeCell(on, placed);\n"
        "console.log(JSON.stringify({\n"
        "  placedCount: placed.size,\n"
        "  placedHasStrip: placed.has(off.row_id),\n"
        "  placedHasPlug: placed.has(on.row_id),\n"
        "  rawUntouched: JSON.stringify(off) === offBefore,\n"
        "  off: { mapping: nOff.mapping.mapping_status, obs: nOff.mapping.observability,\n"
        "    measurement: nOff.power.measurement_status, power: nOff.power.estimated_power_w,\n"
        "    visual: nOff.visual, ident: nOff.identifiability, offTree: nOff.off_tree,\n"
        "    provenance: nOff.provenance, confidence: nOff.confidence,\n"
        "    event: nOff.event_association, timestamps: nOff.timestamps,\n"
        "    view: cellView(nOff) },\n"
        "  onSame: nOn === on, onVisual: nOn.visual, onOffTree: nOn.off_tree === true,\n"
        "}));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert out["placedCount"] == 20, out
    assert out["placedHasStrip"] is False and out["placedHasPlug"] is True, out
    assert out["rawUntouched"] is True
    off_out = out["off"]
    assert off_out["mapping"] == "unknown", off_out
    assert off_out["obs"] == "unknown", off_out
    assert off_out["measurement"] == "unknown", off_out
    assert off_out["power"] is None, off_out
    assert off_out["visual"] == "unknown", off_out
    assert off_out["ident"] == "insufficient_evidence", off_out
    assert off_out["offTree"] is True, off_out
    # Provenance/comparison metadata is preserved for audit.
    assert off_out["provenance"] == off.get("provenance"), off_out
    assert off_out["confidence"] == off.get("confidence"), off_out
    assert off_out["event"] == off.get("event_association"), off_out
    assert off_out["timestamps"] == off.get("timestamps"), off_out
    view = off_out["view"]
    assert view["category"] == "unknown" and view["text"] == "Unknown", view
    assert view["value"] == "—", view
    # Placed cell is returned unchanged.
    assert out["onSame"] is True, out
    assert out["onVisual"] == on["visual"], out
    assert out["onOffTree"] is False, out


def test_neutralise_payload_dev15_counts_and_non_load_rows_untouched(dev15: dict) -> None:
    _require_node()
    matrix = dev15["matrix"]
    program = (
        "import { neutraliseOffTreeCells, cellView, applyFilters } from './matrix-model.js';\n"
        "import { placedDeviceIds } from './labels.js';\n"
        f"const matrix = {lit(matrix)};\n"
        f"const placed = placedDeviceIds({lit(dev15['topology_tree'])});\n"
        "const neutral = neutraliseOffTreeCells(matrix, placed);\n"
        "const before = matrix.cells.map((c) => ({ id: c.row_id, cat: cellView(c).category, mapping: c.mapping.mapping_status }));\n"
        "const after = neutral.cells.map((c) => ({ id: c.row_id, kind: c.row_kind, off: c.off_tree === true, cat: cellView(c).category, mapping: c.mapping.mapping_status, visual: c.visual, power: c.power.estimated_power_w }));\n"
        "const rowIds = new Set(matrix.rows.map((r) => r.row_id).filter(Boolean));\n"
        "const placedRows = matrix.rows.filter((r) => (r.kind === 'device' || r.kind === 'component') && placed.has(String(r.row_id))).map((r) => r.row_id);\n"
        "const offRows = matrix.rows.filter((r) => (r.kind === 'device' || r.kind === 'component') && !placed.has(String(r.row_id))).map((r) => r.row_id);\n"
        "const offCells = after.filter((c) => c.off);\n"
        "const confirmedOffBefore = before.filter((c, i) => after[i].off && (c.mapping === 'confirmed' || c.cat === 'confirmed_inferred' || c.cat === 'directly_measured')).length;\n"
        "const confirmedOffAfter = offCells.filter((c) => c.mapping === 'confirmed' || c.cat === 'confirmed_inferred' || c.cat === 'directly_measured').length;\n"
        "const stillCountedConfirmed = applyFilters(neutral, { status: 'confirmed' }).cells.filter((c) => c.off_tree === true).length;\n"
        "const stillInferred = applyFilters(neutral, { category: 'confirmed_inferred' }).cells.filter((c) => c.off_tree === true).length;\n"
        "const rawConfirmedOff = applyFilters(matrix, { status: 'confirmed' }).cells.filter((c) => c.row_id && !placed.has(String(c.row_id))).length;\n"
        "const nonDevice = before.map((c, i) => ({ cat: c.cat, afterCat: after[i].cat, afterOff: after[i].off, kind: after[i].kind })).filter((x) => x.kind !== 'device' && x.kind !== 'component');\n"
        "console.log(JSON.stringify({ total: matrix.cells.length, neutralTotal: neutral.cells.length, offCells: offCells.length,\n"
        "  offRows: offRows.length, placedRows: placedRows.length, confirmedOffBefore, confirmedOffAfter,\n"
        "  stillCountedConfirmed, stillInferred, rawConfirmedOff, nonDevice,\n"
        "  cellMutation: JSON.stringify(matrix.cells) !== JSON.stringify(neutral.cells) }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert out["total"] == out["neutralTotal"], out
    assert out["offCells"] == 25, out
    assert out["offRows"] == 18 and out["placedRows"] == 20, out
    # 4 stored confirmed_inferred cells + 18 confirmed-mapping off-tree cells
    # = 22 off-tree cells that looked confirmed before, 0 after.
    assert out["confirmedOffBefore"] == 22, out
    assert out["confirmedOffAfter"] == 0, out
    assert out["stillCountedConfirmed"] == 0, out
    assert out["stillInferred"] == 0, out
    assert out["rawConfirmedOff"] > 0, out
    # Off-tree cells really changed; stored fixture object is not mutated.
    assert out["cellMutation"] is True, out
    # Non-load rows are never neutralised.
    assert all(not n["afterOff"] and n["cat"] == n["afterCat"] for n in out["nonDevice"]), out["nonDevice"]


# --------------------------------------------------------------------------- #
# 2. Devices list, summary and card copy conditional on placement.
# --------------------------------------------------------------------------- #


def _devices_render(dev15: dict, *, tree: bool = True) -> dict:
    api: dict[str, Any] = {
        "/devices": dev15["devices"],
        "/matrix": dev15["matrix"],
        "/endpoints": dev15["endpoints"],
        "/diagnostics": {"models": {"available": True, "devices": {}, "subjects": []}},
        "/status": dev15["status"],
        "/health": dev15["health"],
        "/topology/tree": dev15["topology_tree"] if tree else None,
    }
    program = (
        _FETCH
        + f"Object.assign(__api, {lit(api)});\n"
        + _WALK
        + "import { state } from './core.js';\n"
        + "import { renderDevices } from './view-devices.js';\n"
        + "state.matrix.showRawIds = false; state.devicesFilter = ''; state.devicesSort = 'power';\n"
        + "const root = document.createElement('div'); document.body.append(root);\n"
        + "await renderDevices(root, new AbortController().signal);\n"
        + "const cards = walk(root).filter((n) => hasClass(n, 'device-card'));\n"
        + "const stats = walk(root).filter((n) => hasClass(n, 'stat')).map((c) => ({\n"
        + "  label: (walk(c).find((n) => hasClass(n, 'stat-label')) || {}).textContent || '',\n"
        + "  value: (walk(c).find((n) => hasClass(n, 'stat-value')) || {}).textContent || '',\n"
        + "  hint: (walk(c).find((n) => hasClass(n, 'stat-hint')) || {}).textContent || '',\n"
        + "}));\n"
        + "console.log(JSON.stringify({\n"
        + "  visible: visibleText(root), text: root.textContent, cards: cards.map((c) => ({\n"
        + "    href: (c.attrs && c.attrs.href) || '',\n"
        + "    name: (walk(c).find((n) => hasClass(n, 'dc-name')) || {}).textContent || '',\n"
        + "    text: c.textContent,\n"
        + "    offTree: hasClass(c, 'device-card-off-tree'),\n"
        + "  })), stats, requests: __requests.slice(),\n"
        + "}));\n"
    )
    return run_esm(program, shim=_SHIM)


def test_devices_page_neutralises_off_tree_cards_and_counts_placement(dev15: dict) -> None:
    _require_node()
    out = _devices_render(dev15)
    assert "/topology/tree" in out["requests"], out["requests"]
    assert len(out["cards"]) == 38, len(out["cards"])
    by_href = {c["href"].split("#/device/")[1]: c for c in out["cards"]}
    for off_id in (SOFFIT_EAST, STRIP):
        card = by_href[off_id]
        assert card["offTree"] is True, card
        assert "Not placed on the active topology yet" in card["text"], card
        assert "Confirmed" not in card["text"], card
        assert "Measured" not in card["text"], card
        assert "Not yet estimated" in card["text"], card
    # Placed devices keep their real state (Plug measured 0.0 W, Dock unknown).
    plug = by_href[PLUG]
    assert plug["offTree"] is False, plug
    assert "Measured" in plug["text"], plug
    dock = by_href[DOCK]
    assert dock["offTree"] is False, dock
    assert "Confirmed" not in dock["text"], dock
    toilet = by_href[TOILET]
    assert toilet["offTree"] is False, toilet
    stats = {s["label"]: s for s in out["stats"]}
    # dev.41: the Devices stat counts every listed load and splits placed vs
    # unplaced, reconciling with the 38-row API list.
    assert stats["Devices"]["value"] == "38", stats["Devices"]
    assert stats["Devices"]["hint"] == "38 loads · 20 placed · 18 unplaced", stats["Devices"]
    # Unplaced next step points at Topology, never a dead confirm control.
    east = by_href[SOFFIT_EAST]
    assert "#/topology" in east["text"] or "Topology" in east["text"], east


def test_devices_page_without_tree_keeps_raw_behaviour(dev15: dict) -> None:
    _require_node()
    out = _devices_render(dev15, tree=False)
    stats = {s["label"]: s for s in out["stats"]}
    assert stats["Devices"]["value"] == "38", stats["Devices"]
    assert stats["Devices"]["hint"] == "In the active topology", stats["Devices"]
    assert all(not c["offTree"] for c in out["cards"]), out["cards"][:2]
    # Raw three-arg deviceEntries callers are unchanged too.
    program = (
        "import { deviceEntries } from './labels.js';\n"
        f"const e = deviceEntries({lit(dev15['devices'])}, {lit(dev15['matrix'])}, {lit(dev15['endpoints'])});\n"
        "console.log(JSON.stringify({ n: e.length, off: e.filter((x) => x.off_tree).length }));\n"
    )
    raw = run_esm(program, shim=_SHIM)
    assert raw == {"n": 38, "off": 0}, raw


# --------------------------------------------------------------------------- #
# 3. Device detail page conditional copy.
# --------------------------------------------------------------------------- #


def _device_render(dev15: dict, device_id: str, *, tree: bool = True) -> dict:
    api: dict[str, Any] = {
        "/devices": dev15["devices"],
        "/matrix": dev15["matrix"],
        "/endpoints": dev15["endpoints"],
        "/diagnostics": {"models": {"available": True, "devices": {}, "subjects": []}},
        "/status": dev15["status"],
        "/health": dev15["health"],
        "/topology/tree": dev15["topology_tree"] if tree else None,
        f"/devices/{device_id}/records": [],
        f"/matrix/rows/{device_id}": [c for c in dev15["matrix"]["cells"] if c.get("row_id") == device_id],
    }
    program = (
        _FETCH
        + f"Object.assign(__api, {lit(api)});\n"
        + _WALK
        + "import { state } from './core.js';\n"
        + "import { renderDevice } from './view-devices.js';\n"
        + f"state.deviceId = {lit(device_id)};\n"
        + "state.matrix.showRawIds = false;\n"
        + "const root = document.createElement('div'); document.body.append(root);\n"
        + "await renderDevice(root, new AbortController().signal);\n"
        + "console.log(JSON.stringify({ visible: visibleText(root), text: root.textContent, requests: __requests.slice() }));\n"
    )
    return run_esm(program, shim=_SHIM)


def test_device_page_copy_is_conditional_on_placement(dev15: dict) -> None:
    _require_node()
    east = _device_render(dev15, SOFFIT_EAST)
    east_text = east["visible"]
    assert "not placed on the active topology" in east_text, east_text[:1200]
    assert "The load is in the active topology, but" not in east_text, east_text[:1200]
    # The off-tree page never presents its stored confirmed cells as current.
    assert "No estimate yet for this device" in east_text, east_text[:1200]
    assert "Confirmed" not in east_text, east_text[:2000]
    assert "What to do:" in east_text and "Topology" in east_text, east_text[:2000]

    dock = _device_render(dev15, DOCK)
    assert "is in the active topology" in dock["visible"], dock["visible"][:1200]
    assert "not placed on the active topology" not in dock["visible"], dock["visible"][:1200]

    # A tree-less engine keeps the raw legacy copy (and no placement line).
    legacy = _device_render(dev15, SOFFIT_EAST, tree=False)
    assert "The load is in the active topology, but" in legacy["visible"], legacy["visible"][:1200]
    assert "not placed on the active topology" not in legacy["visible"], legacy["visible"][:1200]


def test_device_page_unknown_id_keeps_exact_requests(dev15: dict) -> None:
    _require_node()
    out = _device_render(dev15, "does_not_exist_xyz")
    assert out["requests"] == ["/devices", "/matrix", "/endpoints", "/diagnostics", "/status"], out["requests"]
    assert "Device not found" in out["visible"]


# --------------------------------------------------------------------------- #
# 4. Matrix view and drills: off-tree cells say so and never look confirmed.
# --------------------------------------------------------------------------- #


def _matrix_render(dev15: dict, *, tree: bool = True) -> dict:
    api = {
        "/matrix": dev15["matrix"],
        "/devices": dev15["devices"],
        "/snapshot": None,
        "/status": dev15["status"],
        "/health": dev15["health"],
        "/topology/tree": dev15["topology_tree"] if tree else None,
    }
    program = (
        _FETCH
        + f"Object.assign(__api, {lit(api)});\n"
        + _WALK
        + "import { state } from './core.js';\n"
        + "import { renderMatrix } from './view-matrix.js';\n"
        + "state.matrix.debug = false; state.matrix.showRawIds = false; state.matrix.filter = ''; state.matrix.drill = null;\n"
        + "const root = document.createElement('div'); document.body.append(root);\n"
        + "await renderMatrix(root, new AbortController().signal);\n"
        + "const cells = walk(root).filter((n) => hasClass(n, 'matrix-cell-compact'));\n"
        + "console.log(JSON.stringify({ visible: visibleText(root), requests: __requests.slice(),\n"
        + "  cells: cells.map((c) => ({ text: c.textContent, off: hasClass(c, 'matrix-cell-off-tree'), cat: c.dataset && c.dataset.category, title: c.attrs && c.attrs.title })),\n"
        + "  legend: walk(root).filter((n) => hasClass(n, 'matrix-legend-item')).map((n) => n.textContent),\n"
        + "}));\n"
    )
    return run_esm(program, shim=_SHIM)


def test_matrix_view_neutralises_off_tree_cells_and_reports_caveat(dev15: dict) -> None:
    _require_node()
    out = _matrix_render(dev15)
    assert "/topology/tree" in out["requests"], out["requests"]
    off = [c for c in out["cells"] if c["off"]]
    assert len(off) == 25, len(off)
    assert all(c["cat"] == "unknown" for c in off), [c["cat"] for c in off][:5]
    assert all("Not in the active topology" in c["text"] for c in off), off[0]
    assert all("Confirmed inferred" not in c["text"] for c in off), off[0]
    assert all("Not in the active topology" in (c["title"] or "") for c in off), off[0]
    # Placed cells keep their real categories (Plug is measured).
    placed = [c for c in out["cells"] if not c["off"]]
    assert any(c["cat"] == "directly_measured" for c in placed), [c["cat"] for c in placed][:8]
    # Legend is the documented eight-category legend (raw helper unchanged).
    assert len(out["legend"]) == 8, out["legend"]


def test_matrix_view_without_tree_keeps_raw_behaviour(dev15: dict) -> None:
    _require_node()
    out = _matrix_render(dev15, tree=False)
    assert all(not c["off"] for c in out["cells"]), out["cells"][:2]
    assert any(c["cat"] == "confirmed_inferred" for c in out["cells"]), [c["cat"] for c in out["cells"]][:10]


def test_matrix_drills_show_off_tree_caveat(dev15: dict) -> None:
    _require_node()
    matrix = dev15["matrix"]
    strip_cell = next(c for c in matrix["cells"] if c["row_id"] == STRIP)
    program = (
        "import { neutraliseOffTreeCell, neutraliseOffTreeCells, cellView } from './matrix-model.js';\n"
        "import { placedDeviceIds } from './labels.js';\n"
        "import { matrixCellDrill, matrixRowDrill } from './matrix-drill.js';\n"
        f"const matrix = {lit(matrix)};\n"
        f"const placed = placedDeviceIds({lit(dev15['topology_tree'])});\n"
        f"const rawCell = {lit(strip_cell)};\n"
        "const neutral = neutraliseOffTreeCells(matrix, placed);\n"
        "const cell = neutral.cells.find((c) => c.row_id === rawCell.row_id && c.reader_id === rawCell.reader_id);\n"
        "const cellDrill = matrixCellDrill(cell, neutral, {});\n"
        "const rowDrill = matrixRowDrill(neutral, rawCell.row_id);\n"
        "const rawDrill = matrixCellDrill(rawCell, matrix, {});\n"
        "console.log(JSON.stringify({ cell: cellDrill.textContent, row: rowDrill.textContent, raw: rawDrill.textContent }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert "Not in the active topology" in out["cell"], out["cell"][:600]
    assert "Confirmed inferred" not in out["cell"], out["cell"][:600]
    assert "Not in the active topology" in out["row"], out["row"][:600]
    assert "Confirmed inferred" not in out["row"], out["row"][:600]
    # Raw caller (no neutralisation) is unchanged.
    assert "Not in the active topology" not in out["raw"], out["raw"][:600]


# --------------------------------------------------------------------------- #
# 5. Overview: counts and copy exclude off-tree rows; raw no-tree preserved.
# --------------------------------------------------------------------------- #


def test_overview_top_consumers_and_devices_are_placement_aware(dev15: dict) -> None:
    _require_node()
    program = (
        _WALK
        + "import { overviewDevices } from './view-overview.js';\n"
        + "import { neutraliseOffTreeCells } from './matrix-model.js';\n"
        + "import { placedDeviceIds } from './labels.js';\n"
        + f"const matrix = {lit(dev15['matrix'])};\n"
        + f"const devices = {lit(dev15['devices'])};\n"
        + "const snapshot = {};\n"
        + f"const tree = {lit(dev15['topology_tree'])};\n"
        + "const placed = placedDeviceIds(tree);\n"
        + "const neutral = neutraliseOffTreeCells(matrix, placed);\n"
        + "const withTree = overviewDevices(devices, snapshot, neutral, null, placed);\n"
        + "const noTree = overviewDevices(devices, snapshot, matrix);\n"
        + "console.log(JSON.stringify({ withTree: withTree.textContent, noTree: noTree.textContent,\n"
        + "  placedSize: placed.size }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert out["placedSize"] == 20, out
    assert "All devices (38)" in out["withTree"], out["withTree"][:800]
    assert "20 placed · 18 unplaced" in out["withTree"], out["withTree"][:800]
    assert "All devices (38)" in out["noTree"], out["noTree"][:800]
    # Off-tree rows never appear as a top consumer with a value.
    assert "Strip Lights 0.00 W" not in out["withTree"], out["withTree"][:800]


def test_overview_render_fetches_tree_and_neutralises(dev15: dict) -> None:
    _require_node()
    api = {
        "/health": dev15["health"],
        "/status": dev15["status"],
        "/snapshot": {},
        "/devices": dev15["devices"],
        "/residuals": None,
        "/matrix": dev15["matrix"],
        "/topology/tree": dev15["topology_tree"],
    }
    program = (
        _FETCH
        + f"Object.assign(__api, {lit(api)});\n"
        + _WALK
        + "import { state } from './core.js';\n"
        + "import { renderOverview } from './view-overview.js';\n"
        + "state.matrix.showRawIds = false;\n"
        + "const root = document.createElement('div'); document.body.append(root);\n"
        + "await renderOverview(root, new AbortController().signal);\n"
        + "console.log(JSON.stringify({ visible: visibleText(root), requests: __requests.slice() }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert "/topology/tree" in out["requests"], out["requests"]
    assert "/mapping" not in out["requests"], out["requests"]
    assert "All devices (38)" in out["visible"], out["visible"][:1500]
    assert "20 placed · 18 unplaced" in out["visible"], out["visible"][:1500]


# --------------------------------------------------------------------------- #
# 6. Reader totals vs reader leaves (item 190 rule 3, panel side).
# --------------------------------------------------------------------------- #


def test_matrix_reader_drill_keeps_null_vec_readers_consistent(dev15: dict) -> None:
    _require_node()
    # The engine fix (commit dcb63cc3) now includes every column leaf reader in
    # reader_totals, including the four null vec_* summaries the old capture
    # predates.  Augment the fixture the way the engine now serves it and run
    # the panel against it: the reader drill must not crash or lose a reader.
    matrix = json.loads(json.dumps(dev15["matrix"]))
    leaves = []

    def walk_cols(nodes):
        for node in nodes or []:
            if str(node.get("kind") or "") == "reader" and node.get("reader_id"):
                leaves.append(str(node["reader_id"]))
            walk_cols(node.get("children"))

    walk_cols(matrix.get("columns"))
    assert len(leaves) == 45, len(leaves)
    for rid in leaves:
        if rid not in matrix["reader_totals"]:
            matrix["reader_totals"][rid] = {
                "reader_id": rid, "measured_w": None, "residual_w": None, "unknown_w": None,
                "device_count": 0, "cell_count": 0,
            }
    program = (
        "import { leafReaders } from './matrix-model.js';\n"
        "import { matrixReaderDrill } from './matrix-drill.js';\n"
        f"const matrix = {lit(matrix)};\n"
        "const leaves = leafReaders(matrix.columns).map((l) => l.readerId).filter(Boolean);\n"
        "const totals = Object.keys(matrix.reader_totals || {}).sort();\n"
        "const drill = matrixReaderDrill(matrix, 'vec_1_l1');\n"
        "const all = matrixReaderDrill(matrix);\n"
        "console.log(JSON.stringify({ leaves, totals, drill: drill.textContent, all: all.textContent }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert sorted(set(out["leaves"])) == sorted(out["totals"]), out
    assert len(out["totals"]) == 45, len(out["totals"])
    assert "vec_1_l1" in out["leaves"], out["leaves"]
    assert "vec_1_l1" in out["totals"], out["totals"]
    # The panel drill renders the null-total vec reader honestly, not a crash.
    assert "vec_1_l1" in out["drill"], out["drill"][:500]
    assert "vec_1_l1" in out["all"], out["all"][:500]

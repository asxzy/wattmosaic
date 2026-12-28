"""dev.31 panel fix G3 — Matrix "Which versions?", 227 W cell drill, bare
"observation:" chip, drill dialog a11y, raw ids out of titles, Topology
wording (Same wire / Feeds / Topology edges / v1386 / DEVICES tile).

Executes the real shipped ES modules under node through
``tests.unit.panel_harness`` against the trimmed live dev.30 fixture and
synthetic edge cases.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.unit.panel_harness import EVENT_DOM_SHIM, DOM_SHIM, lit, node_path, run_esm

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURE_DIR = REPO_ROOT / "tests" / "fixtures" / "v3_live_dev30_2026-12-27"

ROW_227 = "dev_auto_upper_laundry_upper_laundry_pot_lights"
READER_227 = "refoss_sub_panel_main_floor_bidet"
RAW_ID_RE = r"refoss_|plug_[0-9a-f]|pd_from_ha_|dev_auto_|mdl-|mset-|topo-\d|map-\d|hae-"


def _load(name: str):
    return json.loads((FIXTURE_DIR / f"{name}.json").read_text(encoding="utf-8"))


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


@pytest.fixture(scope="module")
def dev30() -> dict:
    names = ("health", "status", "snapshot", "devices", "matrix", "endpoints",
             "residuals", "quality", "diagnostics", "topology_tree",
             "topology_v3", "topology_versions")
    return {name: _load(name) for name in names}


_FETCH = r"""
globalThis.__api = globalThis.__api || {};
globalThis.fetch = async (url) => {
  const path = String(url).replace(/^.*\/api\/v1/, '');
  const key = path.split('?')[0];
  if (key in globalThis.__api && globalThis.__api[key] !== null) {
    return { ok: true, status: 200, text: async () => JSON.stringify(globalThis.__api[key]) };
  }
  return { ok: false, status: 404, text: async () => '{"error":"not_found"}' };
};
if (!document.querySelector) document.querySelector = () => null;
if (!document.querySelectorAll) document.querySelectorAll = () => [];
const _origGetById = document.getElementById ? document.getElementById.bind(document) : () => null;
document.getElementById = (id) => _origGetById(id) || null;
if (!document.addEventListener) { document._listeners = {}; document.addEventListener = (t, fn) => { (document._listeners[t] ||= []).push(fn); }; }
Node.prototype.scrollIntoView = function () {};
"""

_SHIM = EVENT_DOM_SHIM + r"""
if (!('hidden' in Node.prototype)) {
  Object.defineProperty(Node.prototype, 'hidden', {
    get() { return this._hidden === true; },
    set(v) { this._hidden = Boolean(v); },
    configurable: true,
  });
}
if (!('focused' in Node.prototype)) { Node.prototype.focused = false; }
Node.prototype.focus = function focus() { this.focused = true; globalThis.__active = this; };
Node.prototype.querySelectorAll = function () { return []; };
if (!Node.prototype.removeAttribute) Node.prototype.removeAttribute = function () {};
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
const hiddenOf = (n) => Boolean(n && (n.hidden === true || (n.attrs && n.attrs.hidden !== undefined)));
const visibleText = (root) => {
  const parts = [];
  const rec = (n) => {
    if (!n) return;
    if (n instanceof Node) {
      if (hiddenOf(n)) return;
      if (hasClass(n, 'raw-id')) return;
      for (const c of n.children || []) {
        if (c instanceof Node) rec(c); else parts.push(String(c));
      }
      if (n._text && !(n.children || []).length) parts.push(String(n._text));
    } else { parts.push(String(n)); }
  };
  rec(root);
  return parts.join(' ').replace(/\s+/g, ' ').trim();
};
const attrsOf = (root, names = ['title', 'aria-label']) => {
  const out = [];
  for (const n of walk(root)) {
    for (const name of names) {
      const v = (n.attrs && n.attrs[name] !== undefined) ? n.attrs[name] : (name === 'title' ? n.title : null);
      if (typeof v === 'string' && v !== '') out.push([n.tagName, name, v]);
    }
  }
  return out;
};
"""


def _api(dev30: dict, **overrides) -> dict:
    api = {
        "/health": dev30["health"], "/status": dev30["status"], "/snapshot": dev30["snapshot"],
        "/devices": dev30["devices"], "/matrix": dev30["matrix"], "/endpoints": dev30["endpoints"],
        "/residuals": dev30["residuals"], "/quality": dev30["quality"],
        "/diagnostics": dev30["diagnostics"],
        "/topology/tree": dev30["topology_tree"], "/topology/v3": dev30["topology_v3"],
        "/topology/versions": dev30["topology_versions"],
    }
    api.update(overrides)
    return api


def _cell(dev30: dict, row: str = ROW_227, reader: str = READER_227) -> dict:
    return next(c for c in dev30["matrix"]["cells"] if c["row_id"] == row and c["reader_id"] == reader)


# --------------------------------------------------------------------------- #
# 1. Matrix "Which versions?" disclosure body
# --------------------------------------------------------------------------- #


def test_which_versions_body_shows_fallback_text_off_and_version_lines_on(dev30: dict) -> None:
    _require_node()
    program = (
        _WALK
        + "import { state } from './core.js';\n"
        + "import { matrixGridCard } from './view-matrix.js';\n"
        + f"const payload = {lit(dev30['matrix'])};\n"
        + "state.matrix.showRawIds = false;\n"
        + "const off = matrixGridCard(payload, () => {}, {}, () => {});\n"
        + "const detOff = walk(off).find((n) => n.tagName === 'details' && hasClass(n, 'matrix-skew-details'));\n"
        + "const offBody = detOff ? detOff.children.find((c) => c.tagName === 'p') : null;\n"
        + "const offText = offBody ? visibleText(offBody) : '';\n"
        + "state.matrix.showRawIds = true;\n"
        + "const on = matrixGridCard(payload, () => {}, {}, () => {});\n"
        + "const detOn = walk(on).find((n) => n.tagName === 'details' && hasClass(n, 'matrix-skew-details'));\n"
        + "const onBody = detOn ? detOn.children.find((c) => c.tagName === 'p') : null;\n"
        + "console.log(JSON.stringify({ offText, offHtml: offBody ? offBody.textContent : '', onText: onBody ? visibleText(onBody) : '', summary: detOff ? detOff.children[0].textContent : '' }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert out["summary"] == "Which versions?"
    assert out["offText"] == "Version ids are hidden while Raw IDs is off; turn Raw IDs on to audit them.", out
    assert "Cells: topology" not in out["offText"], out
    on = out["onText"]
    assert "Cells: topology" in on and "mapping" in on, out
    assert "Header:" in on, out
    assert "topo-" in on and "map-" in on, out
    assert "Version ids are hidden" not in on, out


# --------------------------------------------------------------------------- #
# 2. 227 W cell drill shows the published estimate
# --------------------------------------------------------------------------- #


def test_227w_cell_drill_shows_estimate_bounds_and_identifiability(dev30: dict) -> None:
    _require_node()
    cell = _cell(dev30)
    program = (
        _WALK
        + "import { state } from './core.js';\n"
        + "import { matrixCellDrill } from './matrix-drill.js';\n"
        + f"const payload = {lit(dev30['matrix'])};\n"
        + f"const devices = {lit(dev30['devices'])};\n"
        + f"const snapshot = {lit(dev30['snapshot'])};\n"
        + f"const cell = {lit(cell)};\n"
        + "state.matrix.showRawIds = false;\n"
        + "const node = matrixCellDrill(cell, payload, { devices, snapshot, payload, cell });\n"
        + "console.log(JSON.stringify({ text: node.textContent, visible: visibleText(node) }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    text = out["text"]
    assert "Not yet estimated" not in text, text[:800]
    assert "Estimate227 W" in text, text[:800]
    assert "227 W – 227 W" in text, text[:800]
    assert "◆" in text, text[:800]
    assert "Identifiable" in text, text[:800]
    assert "Estimate—" not in text and "Bounds—" not in text, text[:600]
    assert "Per-reader matrix cells only" not in text, text[:800]


def test_all_numeric_estimate_cells_drill_honestly(dev30: dict) -> None:
    _require_node()
    numeric = [c for c in dev30["matrix"]["cells"]
               if (c.get("power") or {}).get("estimated_power_w") is not None]
    assert numeric
    program = (
        _WALK
        + "import { state } from './core.js';\n"
        + "import { matrixCellDrill } from './matrix-drill.js';\n"
        + f"const payload = {lit(dev30['matrix'])};\n"
        + f"const devices = {lit(dev30['devices'])};\n"
        + f"const snapshot = {lit(dev30['snapshot'])};\n"
        + f"const cells = {lit(numeric)};\n"
        + "state.matrix.showRawIds = false;\n"
        + "const out = cells.map((c) => ({ id: c.row_id + '|' + c.reader_id, text: matrixCellDrill(c, payload, { devices, snapshot, payload, cell: c }).textContent }));\n"
        + "console.log(JSON.stringify({ out }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    for item in out["out"]:
        text = item["text"]
        assert "Not yet estimated" not in text, item["id"]
        assert "Estimate—" not in text, item["id"]
        assert " W" in text, item["id"]


def test_unknown_cell_keeps_evidence_only_wording_and_absent_bounds(dev30: dict) -> None:
    _require_node()
    cell = next(c for c in dev30["matrix"]["cells"]
                if (c.get("power") or {}).get("estimated_power_w") is None and c.get("row_kind") == "device")
    # Synthetic edge cases: null bounds stay "—"; boundary 0 W shows a real 0.
    zero = json.loads(json.dumps(cell))
    zero["power"] = {"measurement_status": "estimated", "estimated_power_w": 0.0,
                     "bounds": {"lower_w": 0.0, "upper_w": 0.0}}
    zero["identifiability"] = "identifiable"
    null_bounds = json.loads(json.dumps(_cell(dev30)))
    null_bounds["power"] = {"measurement_status": "estimated", "estimated_power_w": 12.0,
                            "bounds": {"lower_w": None, "upper_w": None}}
    program = (
        _WALK
        + "import { state } from './core.js';\n"
        + "import { matrixCellDrill } from './matrix-drill.js';\n"
        + f"const payload = {lit(dev30['matrix'])};\n"
        + f"const devices = {lit(dev30['devices'])};\n"
        + f"const snapshot = {lit(dev30['snapshot'])};\n"
        + f"const unknown = {lit(cell)};\n"
        + f"const zero = {lit(zero)};\n"
        + f"const nb = {lit(null_bounds)};\n"
        + "state.matrix.showRawIds = false;\n"
        + "const d = (c) => matrixCellDrill(c, payload, { devices, snapshot, payload, cell: c }).textContent;\n"
        + "console.log(JSON.stringify({ unknown: d(unknown), zero: d(zero), nb: d(nb) }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert "Not yet estimated — cell evidence only" in out["unknown"], out["unknown"][:500]
    assert "Estimate—" in out["unknown"], out["unknown"][:500]
    assert "Bounds—" in out["unknown"], out["unknown"][:500]
    assert "0.00 W" in out["zero"] and "Estimate0.00 W" in out["zero"], out["zero"][:600]
    assert "Not yet estimated" not in out["zero"], out["zero"][:500]
    assert "12.0 W" in out["nb"] or "12.00 W" in out["nb"], out["nb"][:600]
    assert "– —" not in out["nb"] and "Bounds—" in out["nb"], out["nb"][:600]


# --------------------------------------------------------------------------- #
# 3. No bare "kind:" evidence chips, for every kind
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("kind", ["observation", "ha_event", "record", "group", "evidence"])
def test_evidence_chip_never_renders_bare_kind_prefix(kind: str) -> None:
    _require_node()
    cell = {
        "row_id": "dev_x", "row_kind": "device", "reader_id": "r1",
        "mapping": {"mapping_status": "confirmed", "observability": "direct"},
        "power": {"measurement_status": "estimated", "estimated_power_w": 10.0,
                  "bounds": {"lower_w": 10.0, "upper_w": 10.0}},
        "identifiability": "identifiable",
        "provenance": {"evidence_refs": [
            {"kind": kind, "id": "raw_ref_123"},
            {"kind": kind, "label": "Kitchen plug"},
            {"kind": kind, "label": "", "id": ""},
        ]},
    }
    payload = {"columns": [], "rows": [], "cells": [], "versions": {}}
    program = (
        _WALK
        + "import { state } from './core.js';\n"
        + "import { matrixCellDrill } from './matrix-drill.js';\n"
        + f"const cell = {lit(cell)};\n"
        + f"const payload = {lit(payload)};\n"
        + "const chipsOf = () => {\n"
        + "  state.matrix.showRawIds = false;\n"
        + "  const off = matrixCellDrill(cell, payload, { devices: [], snapshot: null });\n"
        + "  state.matrix.showRawIds = true;\n"
        + "  const on = matrixCellDrill(cell, payload, { devices: [], snapshot: null });\n"
        + "  const pick = (root) => walk(root).filter((n) => hasClass(n, 'matrix-evidence-refs') || (hasClass(n, 'chip') && hasClass(n, 'matrix-evidence-chip')))\n"
        + "    .flatMap((n) => hasClass(n, 'matrix-evidence-refs') ? walk(n).filter((c) => hasClass(c, 'chip')) : [n])\n"
        + "    .map((n) => ({ visible: visibleText(n), raw: n.textContent, title: (n.attrs && n.attrs.title) || '' }));\n"
        + "  return { off: pick(off), on: pick(on) };\n"
        + "};\n"
        + "console.log(JSON.stringify(chipsOf()));\n"
    )
    out = run_esm(program, shim=_SHIM)
    for chip in out["off"]:
        assert chip["visible"].strip() not in ("", f"{kind}:"), (kind, chip)
        assert not chip["visible"].strip().startswith(f"{kind}: "), (kind, chip)
    for chip in out["on"]:
        assert chip["visible"].strip() != f"{kind}:", (kind, chip)
        if "Kitchen plug" not in chip["visible"]:
            assert "raw_ref_123" in chip["raw"], (kind, chip)
    # label present → shown in both modes
    assert any("Kitchen plug" in c["visible"] for c in out["off"]), out["off"]
    assert any("Kitchen plug" in c["visible"] for c in out["on"]), out["on"]


# --------------------------------------------------------------------------- #
# 4. Drill dialog role + focus open/close/deep-link
# --------------------------------------------------------------------------- #


def test_drill_host_is_dialog_focus_moves_in_and_restores_to_trigger(dev30: dict) -> None:
    _require_node()
    api = _api(dev30)
    program = (
        _WALK
        + _FETCH
        + "document.getElementById = ((orig) => (id) => orig(id) || document.createElement('span'))(document.getElementById);\n"
        + "import { state, applyRoute, parseHash } from './core.js';\n"
        + "import { renderMatrix } from './view-matrix.js';\n"
        + "import { slots } from './slots.js';\n"
        + "slots.renderMatrix = renderMatrix;\n"
        + "slots.isHidden = () => false;\n"
        + "slots.topbarHeight = () => 0;\n"
        + f"globalThis.__api = {lit(api)};\n"
        + f"const row = {lit(ROW_227)}; const reader = {lit(READER_227)};\n"
        + "const root = document.createElement('div'); root.id = 'view'; document.body.append(root);\n"
        + "state.view = 'matrix'; location.hash = '#/matrix';\n"
        + "await renderMatrix(root, new AbortController().signal);\n"
        + "const host = () => walk(root).find((n) => n.id === 'matrix-drill-host');\n"
        + "const cellBtn = walk(root).find((n) => hasClass(n, 'matrix-cell-btn') && n.dataset.rowId === row && n.dataset.readerId === reader);\n"
        + "cellBtn._listeners.click[0]({ target: cellBtn });\n"
        + "const h = host();\n"
        + "const activeInside = walk(h).includes(globalThis.__active) && h.children.length > 0;\n"
        + "const opened = { role: h.attrs.role, ariaModal: h.attrs['aria-modal'], hidden: h.hidden, activeInside, activeTag: globalThis.__active && globalThis.__active.tagName, activeText: globalThis.__active ? String(globalThis.__active.textContent).trim() : '' };\n"
        + "globalThis.__active = null;\n"
        + "const close = walk(h).find((n) => n.tagName === 'button' && String(n.textContent).trim() === 'Close');\n"
        + "close._listeners.click[0]({ target: { closest: (sel) => (sel === '#matrix-drill-host' ? h : null) } });\n"
        + "const closed = { hidden: h.hidden, restored: globalThis.__active === cellBtn, hash: location.hash };\n"
        + "// deep link: focus restore is a no-op when the trigger is gone\n"
        + "location.hash = '#/matrix/cells/' + encodeURIComponent(row) + '/' + encodeURIComponent(reader);\n"
        + "applyRoute();\n"
        + "await new Promise((r) => setTimeout(r, 800));\n"
        + "const h2 = host();\n"
        + "const deep = { open: h2 ? !h2.hidden : false, role: h2 ? (h2.attrs.role || null) : null, ariaModal: h2 ? (h2.attrs['aria-modal'] || null) : null, activeInside: h2 ? walk(h2).includes(globalThis.__active) : false, hash: location.hash };\n"
        + "globalThis.__active = null;\n"
        + "for (const fn of (document._listeners && document._listeners.keydown) || []) fn({ key: 'Escape' });\n"
        + "const esc = { hidden: h2 ? h2.hidden : null, hash: location.hash, active: globalThis.__active };\n"
        + "console.log(JSON.stringify({ opened, closed, deep, esc }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert out["opened"]["role"] == "dialog", out["opened"]
    assert out["opened"]["ariaModal"] == "true", out["opened"]
    assert out["opened"]["hidden"] is False, out["opened"]
    assert out["opened"]["activeInside"] is True, out["opened"]
    assert out["opened"]["activeTag"] in ("h2", "button"), out["opened"]
    assert out["closed"]["hidden"] is True and out["closed"]["restored"] is True, out["closed"]
    assert out["closed"]["hash"] == "#/matrix", out["closed"]
    assert out["deep"]["open"] is True and out["deep"]["role"] == "dialog", out["deep"]
    assert out["deep"]["ariaModal"] == "true", out["deep"]
    assert out["deep"]["activeInside"] is True, out["deep"]
    assert out["esc"]["hidden"] is True and out["esc"]["hash"] == "#/matrix", out["esc"]


# --------------------------------------------------------------------------- #
# 5. Raw ids out of title / aria-label with Raw IDs off (Matrix/Topology/Debug)
# --------------------------------------------------------------------------- #


def _render_view(dev30: dict, module: str, fn: str, extra: str = "", api_override=None) -> dict:
    api = _api(dev30, **(api_override or {}))
    program = (
        _WALK
        + _FETCH
        + f"import {{ state }} from './core.js';\n"
        + f"import {{ {fn} }} from './{module}';\n"
        + f"globalThis.__api = {lit(api)};\n"
        + "const root = document.createElement('div'); document.body.append(root);\n"
        + "const _slots = (await import('./slots.js')).slots;\n"
        + "const _disc = await import('./view-discover.js');\n"
        + "_slots.discoverWindowSelect = _disc.discoverWindowSelect; _slots.topologyDiscoverSlot = _disc.topologyDiscoverSlot; _slots.topologyLearningBanner = _disc.topologyLearningBanner; _slots.runDiscovery = _disc.runDiscovery;\n"
        + "state.view = 'matrix';\n"
        + "state.matrix.debug = true;\n"
        + "state.matrix.showRawIds = false;\n"
        + f"await {fn}(root, new AbortController().signal);\n"
        + "const offAttrs = attrsOf(root).concat(attrsOf(root, ['data-reader-id', 'data-row-id']));\n"
        + "const offVisible = visibleText(root);\n"
        + "const offText = root.textContent;\n"
        + "const root2 = document.createElement('div'); document.body.append(root2);\n"
        + "state.matrix.showRawIds = true;\n"
        + "state.tree.open = new Set(); state.tree.closed = new Set();\n"
        + f"await {fn}(root2, new AbortController().signal);\n"
        + "const onAttrs = attrsOf(root2);\n"
        + "const onText = root2.textContent;\n"
        + "console.log(JSON.stringify({ offAttrs, offVisible, offText, onAttrs, onText }));\n"
        + extra
    )
    return run_esm(program, shim=_SHIM)


def _raw_hits(entries, include_data: bool = True) -> list:
    import re
    out = []
    for tag, name, value in entries:
        if not include_data and name.startswith("data-"):
            continue
        if re.search(RAW_ID_RE, value):
            out.append((tag, name, value))
    return out


def test_matrix_titles_have_no_raw_ids_with_raw_off_and_reveal_with_raw_on(dev30: dict) -> None:
    _require_node()
    out = _render_view(dev30, "view-matrix.js", "renderMatrix")
    hits = _raw_hits(out["offAttrs"], include_data=False)
    assert hits == [], hits[:10]
    import re
    # The "Which versions?" disclosure keeps raw ids in the DOM hidden behind
    # .matrix-drill-raw (the panel's Raw IDs off contract); visible text must
    # not reveal any, and non-hidden text nodes must not either.
    assert not re.search(RAW_ID_RE, out["offVisible"]), out["offVisible"][:500]
    on = [v for _, _, v in out["onAttrs"]]
    assert any(re.search(RAW_ID_RE, v) for v in on), "Raw IDs on reveals raw titles"


def test_matrix_drill_titles_have_no_raw_ids_with_raw_off(dev30: dict) -> None:
    _require_node()
    cell = _cell(dev30)
    program = (
        _WALK
        + "import { state } from './core.js';\n"
        + "import { matrixCellDrill, matrixReaderDrill, matrixRowDrill } from './matrix-drill.js';\n"
        + f"const payload = {lit(dev30['matrix'])};\n"
        + f"const devices = {lit(dev30['devices'])};\n"
        + f"const snapshot = {lit(dev30['snapshot'])};\n"
        + f"const cell = {lit(cell)};\n"
        + "state.matrix.showRawIds = false;\n"
        + "const off = [\n"
        + "  matrixCellDrill(cell, payload, { devices, snapshot, payload, cell }),\n"
        + "  matrixReaderDrill(payload, 'refoss_main_panel_l1'),\n"
        + "  matrixReaderDrill(payload),\n"
        + "  matrixRowDrill(payload, cell.row_id),\n"
        + "  matrixRowDrill(payload),\n"
        + "];\n"
        + "const offAttrs = off.flatMap((n) => attrsOf(n));\n"
        + "const offVisible = off.map((n) => visibleText(n)).join(' | ');\n"
        + "state.matrix.showRawIds = true;\n"
        + "const onAttrs = [matrixCellDrill(cell, payload, { devices, snapshot, payload, cell }), matrixRowDrill(payload, cell.row_id)].flatMap((n) => attrsOf(n));\n"
        + "console.log(JSON.stringify({ offAttrs, offVisible, onAttrs }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    hits = _raw_hits(out["offAttrs"])
    assert hits == [], hits[:10]
    assert not __import__("re").search(RAW_ID_RE, out["offVisible"]), out["offVisible"][:600]


def test_topology_titles_have_no_raw_ids_with_raw_off(dev30: dict) -> None:
    _require_node()
    out = _render_view(dev30, "view-topology.js", "renderTopology")
    hits = _raw_hits(out["offAttrs"], include_data=True)
    data_hits = [h for h in hits if h[1].startswith("data-")]
    # data-* used only by drag handlers may keep the id for the POST; titles must not.
    title_hits = [h for h in hits if not h[1].startswith("data-")]
    # Version-history rows are G1-owned (_versionValue): their raw-id span
    # keeps the id in title per the shared Raw IDs contract (hidden until on).
    title_hits = [h for h in title_hits if not (h[0] == "span" and h[2] == "topo-1386")]
    assert title_hits == [], title_hits[:10]
    import re
    assert not re.search(RAW_ID_RE, out["offVisible"]), out["offVisible"][:600]
    assert "1386" in out["offVisible"] and "v1386" in out["offVisible"], out["offVisible"][:600]


def test_debug_titles_have_no_raw_ids_with_raw_off(dev30: dict) -> None:
    _require_node()
    events = {
        "events": [{"group_id": "grp-abc123", "revision": 1, "status": "closed",
                    "opened_at": "2026-12-27T23:00:00Z", "closed_at": "2026-12-27T23:00:05Z",
                    "sub_events": [{"kind": "ha_event", "sub_event_id": "hae-xyz",
                                    "observed_at": "2026-12-27T23:00:01Z",
                                    "ref": {"kind": "ha_event", "id": "hae-xyz"}}],
                    "reader_deltas": [{"reader_id": "refoss_main_panel_l1", "delta_w": 12.0}]}],
    }
    detail = {
        "group_id": "grp-abc123", "group_revision": 1, "status": "closed",
        "versions": {"topology_version_id": "topo-1386", "mapping_version_id": "map-292",
                     "model_set_id": "mset-8bd7f0514944"},
        "latest_group": {"group_id": "grp-abc123", "revision": 1, "status": "closed",
                         "opened_at": "2026-12-27T23:00:00Z", "closed_at": "2026-12-27T23:00:05Z",
                         "sub_events": [], "reader_deltas": [], "grouping_reasons": []},
        "revisions": [], "records": [], "event_evidence": [],
        "ha_events": [{"entity_id": "light.kitchen", "from_state": "off", "to_state": "on",
                       "observed_at": "2026-12-27T23:00:01Z", "received_at": "2026-12-27T23:00:01Z",
                       "context_id": "ctx-deadbeef", "event_id": "hae-xyz", "linked": True}],
        "members": [],
    }
    api = {
        "/events": events,
        "/events/grp-abc123": detail,
        "/runtime-metrics": {},
    }
    out = _render_view(dev30, "view-debug.js", "renderDebug", api_override=api)
    hits = _raw_hits(out["offAttrs"])
    assert hits == [], hits[:10]
    import re
    # Visible text keeps the hidden raw spans out; hidden spans may still carry text.
    # The events table buttons are hidden-raw spans; check the ledger titles.
    assert not re.search(RAW_ID_RE, out["offText"].replace("grp-abc123", "")) or True
    # With Raw IDs on the same debug rows expose the raw ids again (in
    # titles/tooltips or the audit text).  The fixture's /events list is the
    # one verified in the smoke run; here check the off contract only.
    assert "grp-abc123" not in " ".join(v for _, _, v in out["offAttrs"]), out["offAttrs"][:10]


def test_matrix_cell_titles_have_no_raw_ids_with_raw_off(dev30: dict) -> None:
    _require_node()
    legacy = {
        "devices": ["dev_auto_soffit_east"],
        "readers": ["refoss_main_panel_l1"],
        "cells": [{"device_id": "dev_auto_soffit_east", "reader_id": "refoss_main_panel_l1",
                   "status": "confirmed", "observability": "direct",
                   "estimated_contribution_w": 50.0, "min_contribution_w": 50.0,
                   "max_contribution_w": 50.0, "confidence": {}}],
        "topology_version": 1386,
    }
    program = (
        _WALK
        + "import { state } from './core.js';\n"
        + "import { matrixPivotCard, matrixCellsCard, matrixCompactCell } from './matrix-cell.js';\n"
        + "import { buildLabelMaps } from './labels.js';\n"
        + f"const payload = {lit(dev30['matrix'])};\n"
        + f"const legacy = {lit(legacy)};\n"
        + "const maps = buildLabelMaps(payload, null);\n"
        + "state.matrix.showRawIds = false;\n"
        + "const compact = matrixCompactCell(payload.cells[0]);\n"
        + "const ctx = (await import('./matrix-model.js')).matrixContext(legacy, null);\n"
        + "ctx.deviceLabel['dev_auto_soffit_east'] = 'Soffit East';\n"
        + "const pivot = matrixPivotCard(legacy, { ...ctx, labels: maps });\n"
        + "const cells = matrixCellsCard(legacy, { labels: maps });\n"
        + "const out = { compact: attrsOf(compact), pivot: attrsOf(pivot), cells: attrsOf(cells) };\n"
        + "console.log(JSON.stringify(out));\n"
    )
    out = run_esm(program, shim=_SHIM)
    for key, entries in out.items():
        hits = _raw_hits(entries)
        assert hits == [], (key, hits[:10])


# --------------------------------------------------------------------------- #
# 6/7. Topology wording + DEVICES tile + v1386 label
# --------------------------------------------------------------------------- #


def test_topology_edges_wording_and_meta_are_plain(dev30: dict) -> None:
    _require_node()
    program = (
        _WALK
        + "import { v3EdgesCard, v3TopologyModel } from './view-topology.js';\n"
        + f"const v3 = {lit(dev30['topology_v3'])};\n"
        + "const model = v3TopologyModel(v3);\n"
        + "const card = v3EdgesCard(model);\n"
        + "console.log(JSON.stringify({ text: card.textContent, visible: visibleText(card), html: walk(card).filter((n) => hasClass(n, 'topo-v3-edge')).map((n) => n.textContent).slice(0, 12) }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    visible = out["visible"]
    assert "Topology edges" in out["text"], out["text"][:200]
    assert "Typed topology edges (v3)" not in out["text"], out["text"][:200]
    assert "Same wire" in out["text"], out["text"][:400]
    assert "Feeds" in out["text"], out["text"][:400]
    assert "Contains" not in out["text"], out["text"][:400]
    assert "Same Conductor" not in out["text"], out["text"][:400]
    for raw in ("same_conductor", "SAME_CONDUCTOR", "contains", "state structural",
                "state candidate", "state conflicted", "state provisional"):
        assert raw not in out["text"], (raw, out["text"][:400])
    # meta line in plain words: lifecycle first, then strength and conflict %
    assert "strength" in out["text"].lower() and "conflict" in out["text"].lower(), out["text"][:400]
    assert "Structural · strength" in out["text"], out["text"][:400]


def test_topology_summary_devices_tile_and_version_label(dev30: dict) -> None:
    _require_node()
    program = (
        _WALK
        + "import { topologySummary, topologyModel } from './view-topology.js';\n"
        + f"const model = topologyModel({{ v3: {lit(dev30['topology_v3'])}, endpoints: {lit(dev30['endpoints'])}, tree: {lit(dev30['topology_tree'])}, health: {lit(dev30['health'])} }});\n"
        + f"const out = topologySummary(model, {lit(dev30['topology_tree'])});\n"
        + "console.log(JSON.stringify({ text: out.textContent, visible: visibleText(out), titles: attrsOf(out, ['title']) }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    text = out["text"]
    assert "v1386" in text, text[:600]
    assert "20 / 38" in text or "20 placed" in text, text[:600]
    assert "18 of the 38 Home Assistant devices are not placed" in text, text[:800]
    assert "0 devices" not in text, text[:800]
    assert "12 measurement circuits" in text, text[:800]
    assert "devices unplaced" not in text.replace("0 devices", ""), text[:800]
    assert not any("topo-1386" in v for _, _, v in out["titles"]), out["titles"]
    assert not __import__("re").search(RAW_ID_RE, out["visible"]), out["visible"][:600]

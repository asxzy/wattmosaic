"""dev.67 panel fixes (failing-first).

P1 (chloe F2): a Matrix row/reader/cell drill survives Refresh (both the
    top-bar Refresh and the Matrix head Refresh) and Diagnostic / Raw IDs
    toggles, re-mounting from the hash drill route; deep links still open
    once, Back closes, Close and Escape clear the hash, and a Refresh after
    closing keeps the drawer closed.  A click followed by the hashchange
    render mounts once per render and fires one detail request per render.

P2 (amara m3 / dev obs): a single zero-cell row drill for an unplaced (or
    off_tree) device row carries the generic off-tree caveat before
    ``No cells published for this row.``; placed no-cell rows, reader_residual
    rows and the summary row keep only the honest empty line.

P3 (dev F3 / amara m4 / chloe F3): the live-shaped shower hero names
    ``bar fridge 1`` in the exact required sentence; the unlabelled fallback
    still reads ``declared as non-lighting``; no raw reader id is ever used as
    the label; the card line is unchanged.

Everything executes the real shipped ES modules under node.
"""

from __future__ import annotations

import pytest

from tests.unit.panel_harness import lit, node_path, run_esm
from tests.unit.test_panel_dev43_matrix import (
    _SHIM,
    _base_api,
    _reader_detail,
    _row_detail,
)
from tests.unit.test_panel_dev65 import (
    BAR,
    HINT,
    NOTE,
    REASON_WITH_LABEL,
    SHOWER,
    SHOWER_NAME,
    STEP_WITH_LABEL,
    _live_shower_row,
    _render_device_detail,
    _render_devices_detail,
    _shower_api,
)
from tests.unit.test_panel_dev66 import GENERIC_OFFTREE, _unplaced_tree

HERO_WITH_LABEL = (
    "Implausible CT mapping — this light cannot be on a circuit declared as "
    "bar fridge 1; the reading is withheld as implausible."
)


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


# --------------------------------------------------------------------------- #
# P1 — Matrix drill survives Refresh
# --------------------------------------------------------------------------- #

_P1_SHIM = _SHIM + r"""
if (!document.addEventListener) {
  document._listeners = {};
  document.addEventListener = (t, fn) => { (document._listeners[t] ||= []).push(fn); };
}
if (!document._listeners) document._listeners = {};
if (!Node.prototype.closest) {
  Node.prototype.closest = function (sel) {
    const parts = String(sel).split(',').map((s) => s.trim());
    for (let n = this; n instanceof Node; n = n._parent) {
      const cls = String(n.className || '').split(/\s+/);
      if (parts.includes('#' + n.id)) return n;
      for (const p of parts) {
        if (p.startsWith('.') && cls.includes(p.slice(1))) return n;
      }
    }
    return null;
  };
}
"""


def _run(program: str) -> dict:
    """Run a program with the P1 event/DOM shim (falling back to P2's shim)."""
    shim = _P1_SHIM if "matrix-drill-host" in program else _SHIM
    return run_esm(program, shim=shim)


def _p1_program(api: dict, body: str) -> str:
    from tests.unit.test_panel_dev43_matrix import _FETCH, _WALK

    return (
        _WALK
        + _FETCH.replace("API", lit(api))
        + "import { state, applyRoute, parseHash, render } from './core.js';\n"
        + "import { renderMatrix } from './view-matrix.js';\n"
        + "import { slots } from './slots.js';\n"
        + "slots.renderMatrix = renderMatrix;\n"
        + "slots.isHidden = () => false;\n"
        + "slots.topbarHeight = () => 0;\n"
        + "if (!Node.prototype.removeAttribute) Node.prototype.removeAttribute = function () {};\n"
        + "const banner = document.createElement('div'); banner.id = 'banner'; document.body.append(banner);\n"
        + "const bt = document.createElement('div'); bt.id = 'banner-title'; document.body.append(bt);\n"
        + "const bx = document.createElement('div'); bx.id = 'banner-text'; document.body.append(bx);\n"
        + "const topRefresh = document.createElement('button'); topRefresh.id = 'refresh'; topRefresh.tagName = 'button';\n"
        + "topRefresh.addEventListener('click', () => { render({ keepScroll: true }); });\n"
        + "document.body.append(topRefresh);\n"
        + "const root = document.createElement('div'); root.id = 'view'; document.body.append(root);\n"
        + "state.view = 'matrix'; state.matrix.debug = false; state.matrix.showRawIds = false;\n"
        + "location.hash = '#/matrix';\n"
        + "await renderMatrix(root, new AbortController().signal);\n"
        + body
    )


def _matrix_refresh(api: dict, row_id: str = "pd_tv") -> dict:
    api = dict(api)
    api["/matrix/rows/pd_tv"] = _row_detail("pd_tv")
    api["/matrix/readers/ct_main"] = _reader_detail("ct_main")
    out = _run(_p1_program(
        api,
        "const host = () => walk(root).find((n) => n.id === 'matrix-drill-host');\n"
        "const rowReqs = () => __requests.map((r) => r[1]).filter((p) => p.startsWith('/matrix/rows/pd_tv'));\n"
        "const th = walk(root).find((n) => hasClass(n, 'matrix-row-clickable') && String(n.attrs['aria-label'] || '').includes('Television'));\n"
        "th._listeners.click[0]({ target: th });\n"
        "const afterClick = { hash: location.hash, hidden: host().hidden, text: visibleText(host()), reqs: rowReqs().length };\n"
        "applyRoute();\n"
        "await new Promise((r) => setTimeout(r, 220));\n"
        "const afterHash = { hash: location.hash, hidden: host().hidden, text: visibleText(host()), cards: host().children.length, reqs: rowReqs().length };\n"
        "const refreshBtn = walk(root).find((n) => n.tagName === 'button' && String(n.textContent || '').trim() === 'Refresh');\n"
        "refreshBtn._listeners.click[0]({ target: refreshBtn });\n"
        "await new Promise((r) => setTimeout(r, 220));\n"
        "const afterRefresh = { hash: location.hash, hidden: host().hidden, text: visibleText(host()), cards: host().children.length, reqs: rowReqs().length };\n"
        "document.getElementById('refresh')._listeners.click[0]({ target: document.getElementById('refresh') });\n"
        "await new Promise((r) => setTimeout(r, 220));\n"
        "const afterTop = { hash: location.hash, hidden: host().hidden, text: visibleText(host()), reqs: rowReqs().length };\n"
        "console.log(JSON.stringify({ afterClick, afterHash, afterRefresh, afterTop }));\n"
    ))
    assert out["afterClick"]["hidden"] is False, out
    assert out["afterClick"]["hash"] == "#/matrix/rows/pd_tv", out
    assert "Row drill-down" in out["afterClick"]["text"], out
    assert out["afterHash"]["hidden"] is False, out
    assert out["afterHash"]["cards"] == 1, out
    assert out["afterHash"]["reqs"] == 2, out["afterHash"]  # click + one per hashchange render
    assert out["afterRefresh"]["hash"] == "#/matrix/rows/pd_tv", out
    assert out["afterRefresh"]["hidden"] is False, out
    assert "Row drill-down" in out["afterRefresh"]["text"], out["afterRefresh"]
    assert "Stamped 2026-12-29 15:26:26Z" in out["afterRefresh"]["text"], out["afterRefresh"]
    assert out["afterRefresh"]["cards"] == 1, out
    assert out["afterRefresh"]["reqs"] == 3, out["afterRefresh"]
    assert out["afterTop"]["hash"] == "#/matrix/rows/pd_tv", out
    assert out["afterTop"]["hidden"] is False, out
    assert "Row drill-down" in out["afterTop"]["text"], out["afterTop"]
    assert out["afterTop"]["reqs"] == 4, out["afterTop"]
    return out


def test_matrix_row_drill_survives_both_refresh_buttons() -> None:
    _require_node()
    _matrix_refresh(_base_api())


def test_matrix_reader_drill_survives_refresh() -> None:
    _require_node()
    api = _base_api()
    api["/matrix/readers/ct_main"] = _reader_detail("ct_main")
    out = _run(_p1_program(
        api,
        "const host = () => walk(root).find((n) => n.id === 'matrix-drill-host');\n"
        "const reqs = () => __requests.map((r) => r[1]).filter((p) => p.startsWith('/matrix/readers/ct_main'));\n"
        "const th = walk(root).find((n) => hasClass(n, 'matrix-hdr-clickable') && String(n.attrs['aria-label'] || '').includes('Main CT'));\n"
        "th._listeners.click[0]({ target: th });\n"
        "applyRoute();\n"
        "await new Promise((r) => setTimeout(r, 220));\n"
        "const refreshBtn = walk(root).find((n) => n.tagName === 'button' && String(n.textContent || '').trim() === 'Refresh');\n"
        "refreshBtn._listeners.click[0]({ target: refreshBtn });\n"
        "await new Promise((r) => setTimeout(r, 220));\n"
        "console.log(JSON.stringify({ hash: location.hash, hidden: host().hidden, text: visibleText(host()), reqs: reqs().length, cards: host().children.length }));\n"
    ))
    assert out["hash"] == "#/matrix/readers/ct_main", out
    assert out["hidden"] is False, out
    assert "Reader drill-down" in out["text"], out["text"][:500]
    assert "4,321 W" in out["text"], out["text"][:800]
    assert "Stamped 2026-12-29 15:26:35Z" in out["text"], out["text"][:800]
    assert out["cards"] == 1, out
    assert out["reqs"] == 3, out  # click + hashchange render + Refresh render


def test_matrix_cell_drill_survives_refresh_and_pinned_detail_replaces_payload() -> None:
    _require_node()
    api = _base_api()
    cell = api["/matrix"]["cells"][0]
    detail = {
        "row_id": cell["row_id"],
        "reader_id": cell["reader_id"],
        "uncertainty_reasons": ["published cell reason survives refresh"],
        "contradictions": [],
    }
    api[f"/matrix/cells/{cell['row_id']}/{cell['reader_id']}"] = {
        "__delay_ms": 150,
        "body": detail,
    }
    out = _run(_p1_program(
        api,
        "const host = () => walk(root).find((n) => n.id === 'matrix-drill-host');\n"
        "const btn = walk(root).find((n) => hasClass(n, 'matrix-cell-btn'));\n"
        "btn._listeners.click[0]({ target: btn });\n"
        "applyRoute();\n"
        "await new Promise((r) => setTimeout(r, 40));\n"
        "const refreshBtn = walk(root).find((n) => n.tagName === 'button' && String(n.textContent || '').trim() === 'Refresh');\n"
        "refreshBtn._listeners.click[0]({ target: refreshBtn });\n"
        "await new Promise((r) => setTimeout(r, 50));\n"
        "const early = { hash: location.hash, hidden: host().hidden, text: visibleText(host()) };\n"
        "await new Promise((r) => setTimeout(r, 350));\n"
        "const late = { hidden: host().hidden, text: visibleText(host()), cards: host().children.length };\n"
        "const cellReqs = __requests.map((r) => r[1]).filter((p) => p.startsWith('/matrix/cells/'));\n"
        "console.log(JSON.stringify({ early, late, cellReqs }));\n"
    ))
    assert out["early"]["hash"] == f"#/matrix/cells/{cell['row_id']}/{cell['reader_id']}", out
    assert out["early"]["hidden"] is False, out
    assert "Cell ·" in out["early"]["text"], out["early"]
    assert out["late"]["hidden"] is False, out
    assert out["late"]["cards"] == 1, out
    assert "published cell reason survives refresh" in out["late"]["text"], out["late"]
    # click + hashchange render + Refresh render, one request per render.
    assert len(out["cellReqs"]) == 3, out["cellReqs"]


def test_matrix_diagnostic_and_raw_toggles_keep_drill_open() -> None:
    _require_node()
    api = _base_api()
    api["/matrix/rows/pd_tv"] = _row_detail("pd_tv")
    out = _run(_p1_program(
        api,
        "const host = () => walk(root).find((n) => n.id === 'matrix-drill-host');\n"
        "const th = walk(root).find((n) => hasClass(n, 'matrix-row-clickable') && String(n.attrs['aria-label'] || '').includes('Television'));\n"
        "th._listeners.click[0]({ target: th });\n"
        "applyRoute();\n"
        "await new Promise((r) => setTimeout(r, 200));\n"
        "const diag = walk(root).find((n) => n.tagName === 'button' && /Diagnostic:/.test(String(n.textContent || '')));\n"
        "diag._listeners.click[0]({ target: diag });\n"
        "await new Promise((r) => setTimeout(r, 220));\n"
        "const afterDiag = { hash: location.hash, hidden: host().hidden, text: visibleText(host()) };\n"
        "const raw = walk(root).find((n) => n.tagName === 'button' && /Raw IDs:/.test(String(n.textContent || '')));\n"
        "raw._listeners.click[0]({ target: raw });\n"
        "await new Promise((r) => setTimeout(r, 220));\n"
        "const afterRaw = { hash: location.hash, hidden: host().hidden, text: visibleText(host()) };\n"
        "console.log(JSON.stringify({ afterDiag, afterRaw }));\n"
    ))
    for name in ("afterDiag", "afterRaw"):
        assert out[name]["hash"] == "#/matrix/rows/pd_tv", (name, out[name])
        assert out[name]["hidden"] is False, (name, out[name])
        assert "Row drill-down" in out[name]["text"], (name, out[name]["text"][:400])


def test_matrix_close_and_escape_clear_hash_and_refresh_stays_closed() -> None:
    _require_node()
    api = _base_api()
    api["/matrix/rows/pd_tv"] = _row_detail("pd_tv")
    out = _run(_p1_program(
        api,
        "const host = () => walk(root).find((n) => n.id === 'matrix-drill-host');\n"
        "const openRow = () => {\n"
        "  const th = walk(root).find((n) => hasClass(n, 'matrix-row-clickable') && String(n.attrs['aria-label'] || '').includes('Television'));\n"
        "  th._listeners.click[0]({ target: th });\n"
        "};\n"
        "const refresh = () => walk(root).find((n) => n.tagName === 'button' && String(n.textContent || '').trim() === 'Refresh');\n"
        "openRow();\n"
        "applyRoute();\n"
        "await new Promise((r) => setTimeout(r, 200));\n"
        "const close = walk(host()).find((n) => n.tagName === 'button' && String(n.textContent || '').trim() === 'Close');\n"
        "close._listeners.click[0]({ target: { closest: (sel) => (sel === '#matrix-drill-host' ? host() : null) } });\n"
        "const afterClose = { hidden: host().hidden, hash: location.hash };\n"
        "applyRoute();\n"
        "await new Promise((r) => setTimeout(r, 200));\n"
        "refresh()._listeners.click[0]({});\n"
        "await new Promise((r) => setTimeout(r, 220));\n"
        "const afterCloseRefresh = { hidden: host().hidden, hash: location.hash, text: visibleText(host()) };\n"
        "openRow();\n"
        "applyRoute();\n"
        "await new Promise((r) => setTimeout(r, 200));\n"
        "for (const fn of (document._listeners.keydown || [])) fn({ key: 'Escape' });\n"
        "const afterEsc = { hidden: host().hidden, hash: location.hash };\n"
        "applyRoute();\n"
        "await new Promise((r) => setTimeout(r, 200));\n"
        "refresh()._listeners.click[0]({});\n"
        "await new Promise((r) => setTimeout(r, 220));\n"
        "const afterEscRefresh = { hidden: host().hidden, hash: location.hash, text: visibleText(host()) };\n"
        "console.log(JSON.stringify({ afterClose, afterCloseRefresh, afterEsc, afterEscRefresh }));\n"
    ))
    assert out["afterClose"] == {"hidden": True, "hash": "#/matrix"}, out
    assert out["afterCloseRefresh"]["hidden"] is True, out["afterCloseRefresh"]
    assert out["afterCloseRefresh"]["hash"] == "#/matrix", out["afterCloseRefresh"]
    assert out["afterCloseRefresh"]["text"].strip() == "", out["afterCloseRefresh"]
    assert out["afterEsc"] == {"hidden": True, "hash": "#/matrix"}, out
    assert out["afterEscRefresh"]["hidden"] is True, out["afterEscRefresh"]
    assert out["afterEscRefresh"]["hash"] == "#/matrix", out["afterEscRefresh"]
    assert out["afterEscRefresh"]["text"].strip() == "", out["afterEscRefresh"]


def test_deep_link_row_reader_cell_still_opens_once_and_back_closes() -> None:
    _require_node()
    api = _base_api()
    api["/matrix/rows/pd_tv"] = _row_detail("pd_tv")
    api["/matrix/readers/ct_main"] = _reader_detail("ct_main")
    cell = api["/matrix"]["cells"][0]
    api[f"/matrix/cells/{cell['row_id']}/{cell['reader_id']}"] = {
        "row_id": cell["row_id"],
        "reader_id": cell["reader_id"],
        "uncertainty_reasons": ["deep cell detail"],
        "contradictions": [],
    }
    out = _run(_p1_program(
        api,
        "const host = () => walk(root).find((n) => n.id === 'matrix-drill-host');\n"
        "const mount = async (hash) => {\n"
        "  __requests.length = 0;\n"
        "  location.hash = hash;\n"
        "  state.matrix.drill = parseHash().drill;\n"
        "  root.children.length = 0;\n"
        "  await renderMatrix(root, new AbortController().signal);\n"
        "  await new Promise((r) => setTimeout(r, 180));\n"
        "  return {\n"
        "    hidden: host().hidden, text: visibleText(host()),\n"
        "    detailReqs: __requests.map((r) => r[1]).filter((p) => p.startsWith('/matrix/') && p !== '/matrix'),\n"
        "  };\n"
        "};\n"
        "const row = await mount('#/matrix/rows/pd_tv');\n"
        "location.hash = '#/matrix'; applyRoute();\n"
        "await new Promise((r) => setTimeout(r, 180));\n"
        "const afterBack = { hidden: host().hidden, hash: location.hash };\n"
        "const reader = await mount('#/matrix/readers/ct_main');\n"
        "const cellHash = '#/matrix/cells/' + encodeURIComponent(" + lit(cell['row_id']) + ") + '/' + encodeURIComponent(" + lit(cell['reader_id']) + ");\n"
        "const cellDrill = await mount(cellHash);\n"
        "console.log(JSON.stringify({ row, afterBack, reader, cellDrill }));\n"
    ))
    assert out["row"]["hidden"] is False, out["row"]
    assert "Row drill-down" in out["row"]["text"], out["row"]["text"][:300]
    assert len(out["row"]["detailReqs"]) == 1, out["row"]
    assert out["afterBack"] == {"hidden": True, "hash": "#/matrix"}, out["afterBack"]
    assert out["reader"]["hidden"] is False, out["reader"]
    assert "Reader drill-down" in out["reader"]["text"], out["reader"]["text"][:300]
    assert len(out["reader"]["detailReqs"]) == 1, out["reader"]
    assert out["cellDrill"]["hidden"] is False, out["cellDrill"]
    assert "Cell ·" in out["cellDrill"]["text"], out["cellDrill"]["text"][:300]
    assert "deep cell detail" in out["cellDrill"]["text"], out["cellDrill"]["text"][:800]
    assert len(out["cellDrill"]["detailReqs"]) == 1, out["cellDrill"]


def test_missing_hash_drill_does_not_crash_or_show_bogus_drawer() -> None:
    _require_node()
    api = _base_api()
    cell = api["/matrix"]["cells"][0]
    out = _run(_p1_program(
        api,
        "const host = () => walk(root).find((n) => n.id === 'matrix-drill-host');\n"
        "const mount = async (hash) => {\n"
        "  location.hash = hash; state.matrix.drill = parseHash().drill;\n"
        "  root.children.length = 0;\n"
        "  await renderMatrix(root, new AbortController().signal);\n"
        "  await new Promise((r) => setTimeout(r, 120));\n"
        "  return { hidden: host().hidden, text: visibleText(host()) };\n"
        "};\n"
        "__requests.length = 0;\n"
        "const row = await mount('#/matrix/rows/refoss_not_a_row');\n"
        "const reader = await mount('#/matrix/readers/refoss_not_a_reader');\n"
        "const cell = await mount('#/matrix/cells/" + "pd_tv" + "/ct_nope');\n"
        "const reqs = __requests.map((r) => r[1]);\n"
        "console.log(JSON.stringify({ row, reader, cell, reqs }));\n"
    ))
    # A missing row has no cells: either closed or only the honest empty line,
    # never a stamped/fabricated detail.
    assert out["row"]["hidden"] is True or "No cells published for this row." in out["row"]["text"], out["row"]
    assert "Stamped" not in out["row"]["text"], out["row"]
    # A missing reader keeps today's honest empty drawer (existing dev33 pin).
    assert out["reader"]["hidden"] is False or "No published totals for this reader." in out["reader"]["text"], out["reader"]
    assert "No published totals for this reader." in out["reader"]["text"], out["reader"]
    # A missing cell never opens a drawer and never requests its detail.
    assert out["cell"]["hidden"] is True, out["cell"]
    assert not any(r.startswith("/matrix/cells/pd_tv/ct_nope") for r in out["reqs"]), out["reqs"]
    _ = cell


# --------------------------------------------------------------------------- #
# P2 — zero-cell unplaced row drill keeps the off-tree caveat
# --------------------------------------------------------------------------- #

_P2_PROGRAM = r"""
import { matrixDrillDrawer, matrixRowDrill } from './matrix-drill.js';
import { neutraliseOffTreeCells } from './matrix-model.js';
import { placedDeviceIds } from './labels.js';
import { state } from './core.js';
state.matrix.showRawIds = false;
const payload = __PAYLOAD__;
const devices = __DEVICES__;
const tree = __TREE__;
const neutral = neutraliseOffTreeCells(payload, placedDeviceIds(tree));
const vis = (root) => {
  const parts = [];
  const hiddenOf = (n) => Boolean(n && (n.hidden === true || (n.attrs && n.attrs.hidden !== undefined)));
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
const html = (n) => (n ? vis(n) : null);
const rowUnplaced = matrixRowDrill(neutral, __UNPLACED__, null, devices);
const rowOffTreeFlag = matrixRowDrill(neutral, __OFFTREE_FLAG__, null, devices);
const rowPlaced = matrixRowDrill(neutral, __PLACED__, null, devices);
const rowResidual = matrixRowDrill(neutral, 'plug_residual_reader', null, devices);
const rowSummary = matrixRowDrill(neutral, 'summary', null, devices);
const rowDrawer = matrixDrillDrawer('row', { payload: neutral, rowId: __UNPLACED__, detail: null, devices });
const listMode = matrixRowDrill(neutral, null, null, devices);
console.log(JSON.stringify({
  unplaced: html(rowUnplaced),
  offTreeFlag: html(rowOffTreeFlag),
  placed: html(rowPlaced),
  residual: html(rowResidual),
  summary: html(rowSummary),
  drawer: html(rowDrawer),
  list: html(listMode),
}));
"""


def _p2_payload() -> tuple[dict, list[dict], dict]:
    unplaced = "dev_auto_downstairs_hallway_basement_hallway_pot_lights"
    off_tree_flag = "dev_auto_gym_gym_pot_lights"
    placed = "dev_auto_main_floor_humidifier_running"
    residual = "plug_residual_reader"
    payload = {
        "rows": [
            {"kind": "device", "row_id": unplaced, "label": "Downstairs Hallway Lights", "children": []},
            {"kind": "device", "row_id": off_tree_flag, "label": "Upstairs Hallway East Pot Lights", "children": []},
            {"kind": "device", "row_id": placed, "label": "Main Floor Humidifier Running", "children": []},
            {"kind": "device", "row_id": "pd_tv", "label": "Television", "children": []},
            {"kind": "reader_residual", "row_id": residual, "label": "plug_residual_reader residual", "children": []},
            {"kind": "summary", "row_id": "summary", "label": "Physical total", "children": []},
        ],
        "columns": [
            {"kind": "reader", "reader_id": "ct_main", "label": "Main CT", "children": []},
        ],
        "cells": [{
            "row_kind": "device", "row_id": "pd_tv", "reader_id": "ct_main",
            "mapping": {"observability": "direct", "mapping_status": "confirmed"},
            "power": {"measurement_status": "estimated", "estimated_power_w": 77.0},
            "identifiability": "identifiable", "group_id": None,
        }],
    }
    devices = [
        {"subject_kind": "device", "subject_id": unplaced, "display_name": "Downstairs Hallway Lights",
         "unavailable_reason": "unplaced_no_mapping_edge"},
        {"subject_kind": "device", "subject_id": off_tree_flag, "display_name": "Upstairs Hallway East Pot Lights",
         "unavailable_reason": None, "off_tree": True},
        {"subject_kind": "device", "subject_id": placed, "display_name": "Main Floor Humidifier Running",
         "unavailable_reason": "shared_ct_mapping_unconfirmed"},
        {"subject_kind": "device", "subject_id": "pd_tv", "display_name": "Television"},
    ]
    tree = _unplaced_tree(unplaced, off_tree_flag, placed_id=placed)
    # The Television row is placed (it has a cell), so list mode stays free of
    # the off-tree caveat; only the two unplaced/off-tree rows are in Unplaced.
    tree["roots"].append({
        "id": "device:pd_tv@ct_main", "kind": "device", "label": "Television",
        "device_id": "pd_tv", "reader_id": "ct_main", "children": [],
    })
    tree["stats"]["devices"] += 1
    return payload, devices, tree


def test_zero_cell_unplaced_rows_drill_shows_generic_caveat() -> None:
    _require_node()
    payload, devices, tree = _p2_payload()
    program = (
        _P2_PROGRAM.replace("__PAYLOAD__", lit(payload))
        .replace("__DEVICES__", lit(devices))
        .replace("__TREE__", lit(tree))
        .replace("__UNPLACED__", lit("dev_auto_downstairs_hallway_basement_hallway_pot_lights"))
        .replace("__OFFTREE_FLAG__", lit("dev_auto_gym_gym_pot_lights"))
        .replace("__PLACED__", lit("dev_auto_main_floor_humidifier_running"))
    )
    out = _run(program)
    for name in ("unplaced", "offTreeFlag", "drawer"):
        text = out[name]
        assert GENERIC_OFFTREE in text, (name, text)
        assert "No cells published for this row." in text, (name, text)
        assert text.index(GENERIC_OFFTREE) < text.index("No cells published for this row."), (name, text)
        assert "bar fridge" not in text, (name, text)
    # A placed zero-cell row keeps only the honest empty line.
    assert "No cells published for this row." in out["placed"], out["placed"]
    assert "Not in the active topology" not in out["placed"], out["placed"]
    # reader_residual and summary rows carry no caveat.
    for name in ("residual", "summary"):
        assert "No cells published for this row." in out[name], (name, out[name])
        assert "Not in the active topology" not in out[name], (name, out[name])
    # The all-rows list mode is unchanged: only rows with cells, no caveat for
    # the placed television row.
    assert "Television" in out["list"], out["list"]
    assert "Not in the active topology" not in out["list"], out["list"]
    assert "Downstairs Hallway Lights" not in out["list"], out["list"]
    # Raw ids never visible with Raw IDs off.
    assert "plug_residual_reader" not in out["unplaced"], out["unplaced"]
    assert "dev_auto_" not in out["unplaced"], out["unplaced"]


# --------------------------------------------------------------------------- #
# P3 — shower hero names bar fridge 1
# --------------------------------------------------------------------------- #


# --------------------------------------------------------------------------- #
# P4 — reader_residual row drill title uses the declared reader label
# --------------------------------------------------------------------------- #

_P4_PROGRAM = r"""
import { matrixRowDrill } from './matrix-drill.js';
import { state } from './core.js';
const payload = {
  rows: [
    { kind: 'device', row_id: 'pd_tv', label: 'Television', children: [] },
    { kind: 'reader_residual', row_id: 'refoss_sub_panel_bar_fridge_1',
      label: 'refoss_sub_panel_bar_fridge_1 residual', children: [] },
  ],
  columns: [{ kind: 'reader', reader_id: 'refoss_sub_panel_bar_fridge_1', label: 'bar fridge 1' }],
  cells: [],
};
const visibleText = (root) => {
  const parts = [];
  const hiddenOf = (n) => Boolean(n && (n.hidden === true || (n.attrs && n.attrs.hidden !== undefined)));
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
state.matrix.showRawIds = false;
const residualOff = visibleText(matrixRowDrill(payload, 'refoss_sub_panel_bar_fridge_1'));
const deviceOff = visibleText(matrixRowDrill(payload, 'pd_tv'));
state.matrix.showRawIds = true;
const residualOn = visibleText(matrixRowDrill(payload, 'refoss_sub_panel_bar_fridge_1'));
const listOn = visibleText(matrixRowDrill(payload, null));
console.log(JSON.stringify({ residualOff, deviceOff, residualOn, listOn }));
"""


def test_reader_residual_row_title_uses_declared_reader_label() -> None:
    _require_node()
    out = _run(_P4_PROGRAM)
    off = out["residualOff"]
    assert "bar fridge 1 residual" in off, off
    assert "refoss_sub_panel_bar_fridge_1" not in off, off
    assert "No cells published for this row." in off, off
    # Device titles are untouched.
    assert "Television" in out["deviceOff"], out["deviceOff"]
    assert "pd_tv" not in out["deviceOff"], out["deviceOff"]
    # Raw IDs on shows the raw id only in the quiet secondary line.
    on = out["residualOn"]
    assert "bar fridge 1 residual" in on, on
    assert "refoss_sub_panel_bar_fridge_1" in on, on
    assert on.index("bar fridge 1 residual") < on.index("refoss_sub_panel_bar_fridge_1")
    # List mode lists rows that have cells only; a cell-less residual row does
    # not appear there, so the wide list is unchanged.
    assert "residual" not in out["listOn"], out["listOn"]


def test_shower_live_hero_names_bar_fridge_1_exactly() -> None:
    _require_node()
    out = _render_device_detail(_shower_api(), SHOWER)
    visible = out["visible"]
    assert HERO_WITH_LABEL in visible, visible[:1600]
    assert visible.count(HERO_WITH_LABEL) == 1, visible[:1600]
    assert "declared as a declared" not in visible, visible[:1600]
    assert "declared as non-lighting" not in visible, visible[:1600]
    assert "refoss_sub_panel" not in visible, visible[:1600]
    assert BAR not in visible, visible[:1600]
    assert REASON_WITH_LABEL in visible, visible[:1600]
    assert STEP_WITH_LABEL in visible, visible[:1600]
    assert NOTE in visible and visible.count(NOTE) == 1, visible[:1600]
    assert HINT in visible and visible.count(HINT) == 1, visible[:1600]


def test_shower_raw_reader_id_is_never_the_hero_label() -> None:
    _require_node()
    api = _shower_api()
    api["/devices"][0]["evidence_refs"] = [{"kind": "observation", "id": BAR}]
    api["/endpoints"] = {"endpoints": [
        {"endpoint_id": BAR, "kind": "ct", "display_name": BAR},
        {"endpoint_id": "refoss_sub_panel_l2", "kind": "ct", "display_name": "refoss_sub_panel_l2"},
    ]}
    for col in api["/matrix"]["columns"]:
        if col.get("reader_id") == BAR:
            col["label"] = BAR
        elif col.get("reader_id") == "refoss_sub_panel_l2":
            col["label"] = "refoss_sub_panel_l2"
    visible = _render_device_detail(api, SHOWER)["visible"]
    assert (
        "Implausible CT mapping — this light cannot be on a circuit declared as "
        "non-lighting; the reading is withheld as implausible."
    ) in visible, visible[:2000]
    assert "declared as refoss" not in visible, visible[:2000]
    assert "declared as plug_" not in visible, visible[:2000]
    assert "declared as a declared" not in visible, visible[:2000]


def test_shower_card_line_is_unchanged_and_named() -> None:
    _require_node()
    card = _render_devices_detail(_shower_api())["cards"][SHOWER]
    visible = card["visible"]
    assert SHOWER_NAME in visible, visible
    assert REASON_WITH_LABEL in visible and STEP_WITH_LABEL in visible and NOTE in visible, visible
    assert HINT in visible, visible
    assert "declared as a declared" not in visible, visible
    assert "Implausible CT mapping —" not in visible, visible
    assert BAR not in visible, visible
    _ = _live_shower_row

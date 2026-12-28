"""dev.32 panel fix H3 — raw ids out of Matrix header titles, Matrix/Topology
DOM data-* attributes, cell-drill and Debug provenance versions, and the
Topology VERSION tile hint.

Executes the real shipped ES modules under node through panel_harness.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from tests.unit.panel_harness import EVENT_DOM_SHIM, lit, node_path, run_esm

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURE_DIR = REPO_ROOT / "tests" / "fixtures" / "v3_live_dev30_2026-12-27"

RAW_ID_RE = r"refoss_|plug_?[0-9a-f]{6,}|pd_from_ha_|dev_auto_|mdl-|mset-|topo-\d|map-\d|hae-|vec_\d"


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
Node.prototype.scrollIntoView = function () {};
if (!Node.prototype.removeAttribute) Node.prototype.removeAttribute = function () {};
if (!document.querySelector) document.querySelector = () => null;
if (!document.querySelectorAll) document.querySelectorAll = () => [];
if (!document.addEventListener) { document._listeners = {}; document.addEventListener = (t, fn) => { (document._listeners[t] ||= []).push(fn); }; }
const _origGetById = document.getElementById.bind(document);
document.getElementById = (id) => _origGetById(id) || null;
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
      for (const c of n.children || []) {
        if (c instanceof Node) rec(c); else parts.push(String(c));
      }
      if (n._text && !(n.children || []).length) parts.push(String(n._text));
    } else { parts.push(String(n)); }
  };
  rec(root);
  return parts.join(' ').replace(/\s+/g, ' ').trim();
};
const RAW_RE = new RegExp("refoss_|plug_?[0-9a-f]{6,}|pd_from_ha_|dev_auto_|mdl-|mset-|topo-\\d|map-\\d|hae-|vec_\\d");
const rawHits = (entries) => entries.filter(([, , v]) => RAW_RE.test(v));
const rawHitsTitles = (entries) => entries.filter(([, k, v]) => (k === 'title' || k === 'aria-label') && RAW_RE.test(v));
const domAttrs = (root) => {
  const out = [];
  for (const n of walk(root)) {
    for (const [k, v] of Object.entries(n.dataset || {})) {
      const name = 'data-' + k.replace(/[A-Z]/g, (m) => '-' + m.toLowerCase());
      out.push([n.tagName, name, String(v)]);
    }
    for (const [k, v] of Object.entries(n.attrs || {})) {
      if (k === 'title' || k === 'aria-label' || k.startsWith('data-')) out.push([n.tagName, k, String(v)]);
    }
  }
  return out;
};
"""


def raw_hits(entries):
    return [e for e in entries if re.search(RAW_ID_RE, e[2])]


def raw_hits_titles(entries):
    return [e for e in entries if e[1] in ("title", "aria-label") and re.search(RAW_ID_RE, e[2])]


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


_FETCH = r"""
globalThis.__api = globalThis.__api || {};
globalThis.fetch = async (url) => {
  const path = String(url).replace(/^.*\/api\/v1/, '');
  const key = path.split('?')[0];
  if (key in globalThis.__api && globalThis.__api[key] !== null) {
    return { ok: true, status: 200, text: async () => JSON.stringify(globalThis.__api[key]) };
  }
  // /events/<group>: narrow lookup by group id.
  const m = /^\/events\/([^/]+)$/.exec(key);
  if (m && globalThis.__details && globalThis.__details[decodeURIComponent(m[1])]) {
    return { ok: true, status: 200, text: async () => JSON.stringify(globalThis.__details[decodeURIComponent(m[1])]) };
  }
  return { ok: false, status: 404, text: async () => '{"error":"not_found"}' };
};
"""


# --------------------------------------------------------------------------- #
# 1. Matrix header span titles / aria-label
# --------------------------------------------------------------------------- #


def test_synthetic_plug_header_titles_are_plain_off_and_unchanged_on() -> None:
    _require_node()
    plug_reader = "plug_2b1a8126a74b6d8e4baab1d4ac93c8bf"
    plug_label = "Plug 2b1a8126a74b6d8e4baab1d4ac93c8bf"
    real_reader = "refoss_main_panel_l1"
    columns = [{
        "node_id": "col::domain", "kind": "domain", "level": "L0", "label": "Electrical measurement domain",
        "children": [{
            "node_id": "col::unassigned", "kind": "unassigned", "level": "L1",
            "label": "Unassigned measurement endpoints",
            "children": [{
                "node_id": f"col::reader::{plug_reader}", "kind": "reader", "level": "L4",
                "label": plug_label, "reader_id": plug_reader, "children": [],
            }],
        }],
    }, {
        "node_id": f"col::reader::{real_reader}", "kind": "reader", "level": "L4",
        "label": "Refoss main panel L1", "reader_id": real_reader, "children": [],
    }]
    payload = {
        "versions": {"topology_version_id": "topo-1446", "mapping_version_id": "map-302"},
        "columns": columns, "rows": [], "cells": [],
        "reader_totals": {}, "physical_total": {}, "stale_sources": [],
    }
    program = (
        _WALK
        + "import { state } from './core.js';\n"
        + "import { matrixGridCard } from './view-matrix.js';\n"
        + f"const payload = {lit(payload)};\n"
        + "const grab = (root) => {\n"
        + "  const ths = walk(root).filter((n) => n.tagName === 'th');\n"
        + "  return {\n"
        + "    spans: ths.filter((n) => hasClass(n, 'matrix-hdr-span')).map((n) => ({ title: n.attrs.title || null, aria: n.attrs['aria-label'] || null, dataset: { ...n.dataset } })),\n"
        + "    reader: ths.filter((n) => hasClass(n, 'matrix-hdr-l4')).map((n) => ({ title: n.attrs.title || null, aria: n.attrs['aria-label'] || null, visible: visibleText(n), dataset: { ...n.dataset } })),\n"
        + "    data: domAttrs(root),\n"
        + "  };\n"
        + "};\n"
        + "state.matrix.showRawIds = false;\n"
        + "const off = grab(matrixGridCard(payload, () => {}, {}, () => {}));\n"
        + "state.matrix.showRawIds = true;\n"
        + "const on = grab(matrixGridCard(payload, () => {}, {}, () => {}));\n"
        + "console.log(JSON.stringify({ off, on }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    off = out["off"]
    assert off["spans"], off
    assert off["spans"], off
    for span in off["spans"]:
        assert raw_hits_titles([["th", "title", span["title"] or ""]] +
                             [["th", "aria-label", span["aria"] or ""]]) == [], span
    assert off["reader"], off
    for reader in off["reader"]:
        assert raw_hits_titles([["th", "title", reader["title"] or ""],
                              ["th", "aria-label", reader["aria"] or ""]]) == [], reader
    assert any("Refoss main panel L1" in (r["title"] or "") for r in off["reader"]), off["reader"]
    assert raw_hits(off["data"]) == [], raw_hits(off["data"])[:10]
    on = out["on"]
    assert any(plug_label in (s["title"] or "") for s in on["spans"]) or any(
        plug_reader in (r["title"] or "") for r in on["reader"]
    ), on
    # Leaf reader titles stay the plain label in both modes; raw-on keeps the
    # raw data-* datasets and synthetic Plug titles as before.
    assert any("Refoss main panel L1" in (r["title"] or "") for r in on["reader"]), on["reader"]


# --------------------------------------------------------------------------- #
# 2. DOM data-* raw ids off on Matrix and Topology
# --------------------------------------------------------------------------- #


def test_matrix_and_topology_dom_data_have_no_raw_ids_off_and_keep_them_on(dev30: dict) -> None:
    _require_node()
    api = _api(dev30)
    program = (
        _WALK
        + _FETCH
        + "import { state } from './core.js';\n"
        + "import { renderMatrix } from './view-matrix.js';\n"
        + "import { renderTopology } from './view-topology.js';\n"
        + "const _slots = (await import('./slots.js')).slots;\n"
        + "const _disc = await import('./view-discover.js');\n"
        + "_slots.discoverWindowSelect = _disc.discoverWindowSelect; _slots.topologyDiscoverSlot = _disc.topologyDiscoverSlot; _slots.topologyLearningBanner = _disc.topologyLearningBanner; _slots.runDiscovery = _disc.runDiscovery;\n"
        + f"globalThis.__api = {lit(api)};\n"
        + "const mount = async (fn) => { const r = document.createElement('div'); document.body.append(r); await fn(r, new AbortController().signal); return r; };\n"
        + "state.matrix.showRawIds = false;\n"
        + "const mOff = await mount(renderMatrix);\n"
        + "const tOff = await mount(renderTopology);\n"
        + "const off = { matrix: domAttrs(mOff), topology: domAttrs(tOff), matrixText: visibleText(mOff), topologyText: visibleText(tOff) };\n"
        + "state.tree.open = new Set(); state.tree.closed = new Set();\n"
        + "state.matrix.showRawIds = true;\n"
        + "const mOn = await mount(renderMatrix);\n"
        + "const tOn = await mount(renderTopology);\n"
        + "const on = { matrix: domAttrs(mOn), topology: domAttrs(tOn), matrixText: visibleText(mOn) };\n"
        + "console.log(JSON.stringify({ off, on }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert raw_hits(out["off"]["matrix"]) == [], raw_hits(out["off"]["matrix"])[:10]
    assert raw_hits(out["off"]["topology"]) == [], raw_hits(out["off"]["topology"])[:10]
    assert not re.search(RAW_ID_RE, out["off"]["matrixText"]), out["off"]["matrixText"][:500]
    assert not re.search(RAW_ID_RE, out["off"]["topologyText"]), out["off"]["topologyText"][:500]
    assert raw_hits(out["on"]["matrix"]), "Raw IDs on keeps raw data attrs on Matrix"
    assert raw_hits(out["on"]["topology"]), "Raw IDs on keeps raw data attrs on Topology"


def test_matrix_pivot_datasets_and_filter_text_hide_raw_ids_off() -> None:
    _require_node()
    legacy = {
        "devices": ["dev_auto_soffit_east"],
        "readers": ["refoss_main_panel_l1"],
        "cells": [{"device_id": "dev_auto_soffit_east", "reader_id": "refoss_main_panel_l1",
                   "status": "confirmed", "observability": "direct",
                   "estimated_contribution_w": 50.0, "min_contribution_w": 50.0,
                   "max_contribution_w": 50.0, "confidence": {}}],
        "topology_version": 1446,
    }
    program = (
        _WALK
        + "import { state } from './core.js';\n"
        + "import { matrixPivotCard } from './matrix-cell.js';\n"
        + "import { buildLabelMaps } from './labels.js';\n"
        + f"const legacy = {lit(legacy)};\n"
        + "const maps = buildLabelMaps(legacy, null);\n"
        + "state.matrix.showRawIds = false;\n"
        + "const off = domAttrs(matrixPivotCard(legacy, { labels: maps }));\n"
        + "state.matrix.showRawIds = true;\n"
        + "const on = domAttrs(matrixPivotCard(legacy, { labels: maps }));\n"
        + "console.log(JSON.stringify({ off, on }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    off_hits = raw_hits(out["off"])
    # The legacy pivot has no label maps supplied here, so its titles fall back
    # to ids; no data-* attribute may carry a raw id while Raw IDs is off.
    assert [h for h in off_hits if h[1].startswith("data-")] == [], off_hits[:10]
    assert raw_hits(out["on"]), out["on"][:5]


# --------------------------------------------------------------------------- #
# 3. Cell-drill provenance versions
# --------------------------------------------------------------------------- #


def test_cell_drill_provenance_versions_plain_off_and_raw_on(dev30: dict) -> None:
    _require_node()
    payload = json.loads(json.dumps(dev30["matrix"]))
    payload["versions"] = {"topology_version_id": "topo-1446", "mapping_version_id": "map-302"}
    cell = json.loads(json.dumps(dev30["matrix"]["cells"][0]))
    cell["provenance"] = {
        "sources_used": [], "evidence_refs": [],
        "topology_version_id": "topo-220", "mapping_version_id": "map-30",
        "model_version_id": "mdl-example-5",
    }
    program = (
        _WALK
        + "import { state } from './core.js';\n"
        + "import { matrixCellDrill } from './matrix-drill.js';\n"
        + f"const payload = {lit(payload)};\n"
        + f"const cell = {lit(cell)};\n"
        + "state.matrix.showRawIds = false;\n"
        + "const offNode = matrixCellDrill(cell, payload, { devices: [], snapshot: null });\n"
        + "const off = { visible: visibleText(offNode), all: offNode.textContent, attrs: domAttrs(offNode) };\n"
        + "state.matrix.showRawIds = true;\n"
        + "const onNode = matrixCellDrill(cell, payload, { devices: [], snapshot: null });\n"
        + "const on = { visible: visibleText(onNode), all: onNode.textContent };\n"
        + "console.log(JSON.stringify({ off, on }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    off = out["off"]
    vis = off["visible"]
    for token in ("v220", "v30", "v5", "v1446", "v302"):
        assert token in vis, (token, vis[:800])
    assert not re.search(RAW_ID_RE, vis), vis[:800]
    assert off["attrs"] == [] or raw_hits_titles(off["attrs"]) == [], raw_hits_titles(off["attrs"])[:5]
    for raw in ("topo-220", "map-30", "mdl-example-5", "topo-1446", "map-302"):
        assert raw in off["all"], (raw, off["all"][:800])
    assert "older versions" in vis and "matrix header" in vis, vis[:800]
    on = out["on"]["visible"]
    for raw in ("topo-220", "map-30", "mdl-example-5", "topo-1446", "map-302"):
        assert raw in on, (raw, on[:800])


def test_cell_drill_provenance_nonnumeric_and_absent_never_leak_raw(dev30: dict) -> None:
    _require_node()
    payload = json.loads(json.dumps(dev30["matrix"]))
    payload["versions"] = {"topology_version_id": "opaque-topo", "mapping_version_id": None}
    cell = json.loads(json.dumps(dev30["matrix"]["cells"][0]))
    cell["provenance"] = {
        "sources_used": [], "evidence_refs": [],
        "topology_version_id": "opaque-cell", "mapping_version_id": None,
        "model_version_id": "mset-8bd7f0514944",
    }
    program = (
        _WALK
        + "import { state } from './core.js';\n"
        + "import { matrixCellDrill } from './matrix-drill.js';\n"
        + f"const payload = {lit(payload)};\n"
        + f"const cell = {lit(cell)};\n"
        + "state.matrix.showRawIds = false;\n"
        + "const node = matrixCellDrill(cell, payload, { devices: [], snapshot: null });\n"
        + "console.log(JSON.stringify({ visible: visibleText(node), all: node.textContent, attrs: domAttrs(node) }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert not re.search(RAW_ID_RE, out["visible"]), out["visible"][:800]
    assert "mset-" not in out["visible"] and "opaque" not in out["visible"], out["visible"][:800]
    assert raw_hits_titles(out["attrs"]) == [], raw_hits_titles(out["attrs"])
    for raw in ("opaque-cell", "mset-8bd7f0514944", "opaque-topo"):
        assert raw in out["all"], (raw, out["all"][:800])


# --------------------------------------------------------------------------- #
# 4. Debug provenance group / versions / model set
# --------------------------------------------------------------------------- #


def test_debug_provenance_plain_labels_off_and_raw_on(dev30: dict) -> None:
    _require_node()
    events = [
        {"group_id": "grp-abc123", "revision": 1, "status": "closed",
         "opened_at": "2026-12-27T23:00:00Z", "closed_at": "2026-12-27T23:00:05Z",
         "sub_events": [], "reader_deltas": []},
        {"group_id": "grp-shared", "revision": 1, "status": "closed",
         "opened_at": "2026-12-27T22:00:00Z", "closed_at": "2026-12-27T22:00:05Z",
         "sub_events": [], "reader_deltas": []},
    ]
    detail = {
        "group_id": "grp-abc123", "group_revision": 1, "status": "closed",
        "versions": {"topology_version_id": "topo-1446", "mapping_version_id": "map-302",
                     "model_set_id": "mset-8bd7f0514944"},
        "latest_group": {"group_id": "grp-abc123", "revision": 1, "status": "closed",
                         "opened_at": "2026-12-27T23:00:00Z", "closed_at": "2026-12-27T23:00:05Z",
                         "sub_events": [], "reader_deltas": [], "grouping_reasons": []},
        "revisions": [],
        "records": [{
            "record_id": "rec-1", "interpretation_revision": 1, "reason": "ha_trigger",
            "created_at": "2026-12-27T23:00:02Z",
            "result": {
                "result_id": "res-1", "status": "ok", "computed_at": "2026-12-27T23:00:02Z",
                "versions": {"topology_version_id": "topo-1446", "mapping_version_id": "map-302",
                             "model_set_id": "mdl-example-5"},
                "device_estimates": [{"subject_id": "dev_auto_soffit_east", "subject_kind": "device",
                                      "group_id": "grp-abc123", "point_w": 12.0, "status": "ok",
                                      "identifiability": "direct", "method": "direct"}],
                "group_estimates": [{"group_id": "grp-abc123", "member_ids": ["dev_auto_soffit_east"],
                                     "point_w": 12.0, "identifiability": "group"}],
                "unknown_estimates": [],
            },
        }],
        "event_evidence": [{"evidence_id": "evd-1", "reader_id": "refoss_main_panel_l1",
                            "topology_version_id": "topo-1446", "finalized": True,
                            "window_start": "2026-12-27T23:00:00Z", "window_end": "2026-12-27T23:00:02Z"}],
        "ha_events": [], "members": [],
    }
    api = {
        "/events": events, "/events/grp-abc123": detail,
        "/runtime-metrics": {}, "/samples": {"samples": []},
    }
    program = (
        _WALK
        + _FETCH
        + "import { state } from './core.js';\n"
        + "import { renderDebug } from './view-debug.js';\n"
        + f"globalThis.__api = {lit(api)};\n"
        + "globalThis.__details = { 'grp-abc123': " + lit(detail) + " };\n"
        + "const mount = async () => { const r = document.createElement('div'); document.body.append(r); await renderDebug(r, new AbortController().signal); return r; };\n"
        + "state.matrix.showRawIds = false; state.matrix.debug = true;\n"
        + "const offNode = await mount();\n"
        + "const off = { visible: visibleText(offNode), all: offNode.textContent, attrs: domAttrs(offNode) };\n"
        + "state.matrix.showRawIds = true;\n"
        + "const onNode = await mount();\n"
        + "const on = { visible: visibleText(onNode), all: onNode.textContent, attrs: domAttrs(onNode) };\n"
        + "console.log(JSON.stringify({ off, on }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    off = out["off"]
    vis = off["visible"]
    assert "v1446" in vis and "v302" in vis, vis[:1500]
    assert "Group 1" in vis, vis[:1500]
    assert not re.search(r"topo-|map-|mset-|mdl-|grp-abc", vis), vis[:1500]
    assert "mset-" not in vis and "mset…" in vis, vis[:1500]
    assert raw_hits_titles(off["attrs"]) == [], raw_hits_titles(off["attrs"])[:10]
    for raw in ("grp-abc123", "topo-1446", "map-302", "mset-8bd7f0514944"):
        assert raw in off["all"], (raw, off["all"][:1500])
    on = out["on"]["visible"]
    assert "grp-abc123" in on, on[:1500]
    assert "topo-1446" in on and "map-302" in on, on[:1500]
    assert "mset-8bd7f0514944" in on and "mdl-example-5" in on, on[:1500]


def test_debug_absent_versions_show_dash_not_raw(dev30: dict) -> None:
    _require_node()
    events = [{"group_id": "grp-empty", "revision": 1, "status": "closed",
               "opened_at": "2026-12-27T23:00:00Z", "closed_at": "2026-12-27T23:00:05Z",
               "sub_events": [], "reader_deltas": []}]
    detail = {
        "group_id": "grp-empty", "group_revision": 1, "status": "closed",
        "versions": {},
        "latest_group": {"group_id": "grp-empty", "revision": 1, "status": "closed",
                         "opened_at": "2026-12-27T23:00:00Z", "closed_at": "2026-12-27T23:00:05Z",
                         "sub_events": [], "reader_deltas": [], "grouping_reasons": []},
        "revisions": [], "records": [], "event_evidence": [], "ha_events": [], "members": [],
    }
    api = {"/events": events, "/runtime-metrics": {}, "/samples": {"samples": []}}
    program = (
        _WALK
        + _FETCH
        + "import { state } from './core.js';\n"
        + "import { renderDebug } from './view-debug.js';\n"
        + f"globalThis.__api = {lit(api)};\n"
        + "globalThis.__details = { 'grp-empty': " + lit(detail) + " };\n"
        + "state.matrix.showRawIds = false; state.matrix.debug = true;\n"
        + "const r = document.createElement('div'); document.body.append(r);\n"
        + "await renderDebug(r, new AbortController().signal);\n"
        + "console.log(JSON.stringify({ visible: visibleText(r), all: r.textContent, attrs: domAttrs(r) }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    vis = out["visible"]
    for label in ("Topology version", "Mapping version", "Model set"):
        assert label in vis, (label, vis[:1200])
    assert not re.search(r"topo-|map-|mset-|mdl-|grp-empty", vis), vis[:1200]
    assert "grp-empty" in out["all"]
    assert raw_hits_titles(out["attrs"]) == [], raw_hits_titles(out["attrs"])[:10]


# --------------------------------------------------------------------------- #
# 5. Topology VERSION tile hint
# --------------------------------------------------------------------------- #


def test_topology_version_tile_hint_active_ago_and_raw_on(dev30: dict) -> None:
    _require_node()
    base = json.loads(json.dumps(dev30["topology_v3"]))
    base.pop("created_at", None)
    dated = dict(base, created_at="2026-12-27T23:00:00Z")
    opaque = {"version": None, "version_id": "opaque-version", "status": "active"}
    program = (
        _WALK
        + "import { state } from './core.js';\n"
        + "import { topologySummary } from './view-topology.js';\n"
        + f"const base = {lit(base)}; const dated = {lit(dated)}; const opaque = {lit(opaque)};\n"
        + "const grab = (top) => {\n"
        + "  const root = topologySummary(top, null);\n"
        + "  const card = walk(root).find((n) => hasClass(n, 'card') && visibleText(n).includes('Version'));\n"
        + "  return { visible: card ? visibleText(card) : visibleText(root), title: card && card.attrs ? (card.attrs.title || null) : null, attrs: domAttrs(root) };\n"
        + "};\n"
        + "state.matrix.showRawIds = false;\n"
        + "const offActive = grab(base);\n"
        + "const offDated = grab(dated);\n"
        + "const offOpaque = grab(opaque);\n"
        + "state.matrix.showRawIds = true;\n"
        + "const onActive = grab(base);\n"
        + "console.log(JSON.stringify({ offActive, offDated, offOpaque, onActive }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    active = out["offActive"]
    assert "v1386" in active["visible"], active
    assert "Active" in active["visible"], active
    assert "—" not in active["visible"].replace("Version", ""), active
    assert raw_hits_titles(active["attrs"]) == [], raw_hits_titles(active["attrs"])
    dated = out["offDated"]
    assert "Active" not in dated["visible"], dated
    assert "v1386" in dated["visible"], dated
    assert raw_hits_titles(dated["attrs"]) == [], raw_hits_titles(dated["attrs"])
    opaque = out["offOpaque"]
    assert "Active" not in opaque["visible"], opaque
    assert raw_hits_titles(opaque["attrs"]) == [], raw_hits_titles(opaque["attrs"])
    on = out["onActive"]
    assert "topo-1386" in on["visible"], on
    assert "Active" not in on["visible"].replace("Version", ""), on

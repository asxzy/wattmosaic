"""dev.32 combined fixes — H1+H2+H3+H4 intents hold together on the live payload.

Each dev.32 branch pinned its own slice of the panel.  This file runs the real
shipped ES modules under node (``tests.unit.panel_harness``) against the
trimmed live dev.30 fixture, the dev.15 fixture and the live dev.31
reconciliation values, and asserts the cross-branch behaviour that only holds
once all four are merged:

* H1 scroll reset / Help topic + H2 Overview tile / HA-down Paused together.
* H2's "Unknown loads" 6.06 W survives the live ``updateOverviewLive`` poll
  (it used to round to "6 W" on the first 8 s tick) and H3's raw-id hiding
  keeps every title/aria/data-* plain on the same Overview.
* H3 raw ids off on Matrix/Topology/drill/Debug + H4 Soffit twins, zero-404
  unknown id, Cybertruck reader-ceiling bounds, Channel health plain copy.
* Every route change at 390/1440 is covered by CSS and asset invariants that
  survive the merge (phone nav wrap + stacked decomposition coexist, no
  conflict markers).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from tests.unit.panel_harness import DOM_SHIM, EVENT_DOM_SHIM, lit, node_path, run_esm

REPO_ROOT = Path(__file__).resolve().parents[2]
UI_DIR = REPO_ROOT / "addon" / "ui"
DEV30_DIR = REPO_ROOT / "tests" / "fixtures" / "v3_live_dev30_2026-12-27"
DEV15_DIR = REPO_ROOT / "tests" / "fixtures" / "v3_live_dev15_2026-12-25"

RAW_ID_RE = r"(refoss_|plug_?[0-9a-f]{6,}|pd_from_ha_|dev_auto_|mdl-|mset-|topo-\d|map-\d|hae-|vec_\d)"
PLUG_ID = "pd_from_ha_2b1a8126a74b6d8e4baab1d4ac93c8bf"
CYBERTRUCK_ID = "pd_from_ha_f07a791e825eedb0591ab568b3879c51"
SOFFIT_A = "dev_auto_soffit_south"
SOFFIT_B = "dev_auto_unknown_model_40a6a7"
SOFFIT_EAST_ID = "dev_auto_exterior_soffit_east"
THEATER_ID = "dev_auto_media_room_basement_theater_pot_lights"

LIVE_RECON = {
    "main_w": 15040.198,
    "identified_w": 0.0,
    "group_w": 0.0,
    "unknown_w": 6.057962137736632,
    "residual_w": 14516.475,
    "export_w": None,
    "meter_spread_w": None,
}


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


def _load(dir_path: Path, names: tuple[str, ...]) -> dict:
    return {name: json.loads((dir_path / f"{name}.json").read_text(encoding="utf-8")) for name in names}


@pytest.fixture(scope="module")
def dev30() -> dict:
    return _load(DEV30_DIR, (
        "health", "status", "snapshot", "devices", "matrix", "endpoints",
        "residuals", "quality", "diagnostics", "topology_v3", "topology_tree",
        "topology_versions",
    ))


@pytest.fixture(scope="module")
def dev15() -> dict:
    return _load(DEV15_DIR, ("devices", "matrix", "endpoints", "diagnostics", "status", "health"))


_FETCH = r"""
const __requests = [];
globalThis.__api = globalThis.__api || {};
globalThis.fetch = async (url) => {
  const path = String(url).replace(/^.*\/api\/v1/, '');
  __requests.push(path);
  const key = path.split('?')[0];
  if (key in globalThis.__api && globalThis.__api[key] !== null) {
    return { ok: true, status: 200, text: async () => JSON.stringify(globalThis.__api[key]) };
  }
  return { ok: false, status: 404, text: async () => '{"error":"not_found"}' };
};
if (!document.querySelector) document.querySelector = () => null;
if (!document.querySelectorAll) document.querySelectorAll = () => [];
const _origGet = document.getElementById.bind(document);
document.getElementById = (id) => _origGet(id) || null;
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
if (!Node.prototype.removeAttribute) Node.prototype.removeAttribute = function () {};
Node.prototype.querySelectorAll = function () { return []; };
Node.prototype.querySelector = function () { return null; };
document.activeElement = null;
globalThis.__scrollCalls = [];
globalThis.scrollY = 0;
globalThis.window = globalThis;
globalThis.window.scrollTo = (x, y) => { globalThis.__scrollCalls.push([x, y]); globalThis.scrollY = y; };
globalThis.window.innerHeight = 800;
if (!document.querySelector) document.querySelector = () => null;
if (!document.querySelectorAll) document.querySelectorAll = () => [];
if (!document.getElementById) document.getElementById = () => null;
const __origGet = document.getElementById.bind(document);
document.getElementById = (id) => __origGet(id) || null;
const __root = document.createElement('div'); __root.id = 'view'; document.body.append(__root);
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
const titleHits = (root) => domAttrs(root).filter(([, k, v]) => (k === 'title' || k === 'aria-label') && RAW_RE.test(v));
const statsOf = (root) => walk(root).filter((n) => hasClass(n, 'stat')).map((c) => {
  const kids = c.children || [];
  const label = (kids.find((n) => hasClass(n, 'stat-label')) || {}).textContent || '';
  const val = kids.find((n) => hasClass(n, 'stat-value')) || { children: [] };
  const units = (val.children || []).filter((n) => hasClass(n, 'unit')).map((n) => n.textContent);
  const value = (val.children || []).filter((n) => typeof n === 'string' || !hasClass(n, 'unit'))
    .map((n) => (typeof n === 'string' ? n : n.textContent)).join('');
  const hint = (kids.find((n) => hasClass(n, 'stat-hint')) || {}).textContent || '';
  return { label, value, units, hint };
});
const kvOf = (root) => {
  const nodes = walk(root);
  const pairs = [];
  for (let i = 0; i < nodes.length; i += 1) {
    if (nodes[i].tagName !== 'dt') continue;
    const dd = nodes.slice(i + 1).find((n) => n.tagName === 'dd');
    if (dd) pairs.push({ key: nodes[i].textContent, value: dd.textContent });
  }
  return pairs;
};
const badgesOf = (root) => walk(root).filter((n) => n.tagName === 'span' && hasClass(n, 'badge'))
  .map((n) => ({ text: n.textContent.replace(/\s+/g, ' ').trim(), tone: (n.dataset && n.dataset.tone) || '' }));
"""


def _dev30_api(dev: dict, **overrides) -> dict:
    api = {
        "/health": dev["health"], "/status": dev["status"], "/snapshot": dev["snapshot"],
        "/devices": dev["devices"], "/matrix": dev["matrix"], "/endpoints": dev["endpoints"],
        "/residuals": dev["residuals"], "/quality": dev["quality"],
        "/diagnostics": dev["diagnostics"],
        "/topology/tree": dev["topology_tree"], "/topology/v3": dev["topology_v3"],
        "/topology/versions": dev["topology_versions"],
    }
    api.update(overrides)
    return api


# --------------------------------------------------------------------------- #
# 1. H1 router/Help + H2 tile/poll + H3 raw-off on the same live Overview
# --------------------------------------------------------------------------- #


def test_h1_router_resets_scroll_except_topical_help_and_parses_topic() -> None:
    _require_node()
    program = (
        "import { applyRoute, parseHash, state } from './core.js';\n"
        + "import { slots } from './slots.js';\n"
        + "slots.renderOverview = async () => {}; slots.renderHelp = async () => {}; slots.renderDevices = async () => {};\n"
        + "const go = async (hash) => {\n"
        + "  location.hash = hash; globalThis.scrollY = 2200; globalThis.__scrollCalls = [];\n"
        + "  applyRoute(); await new Promise((r) => setTimeout(r, 20));\n"
        + "  return { calls: globalThis.__scrollCalls.slice(), y: globalThis.scrollY, view: state.view };\n"
        + "};\n"
        + "const out = {};\n"
        + "out.devices = await go('#/devices');\n"
        + "out.overview = await go('#/overview');\n"
        + "out.helpPlain = await go('#/help');\n"
        + "out.helpTopic = await go('#/help?topic=excessive_noise');\n"
        + "out.unknown = await go('#/nope');\n"
        + "location.hash = '#/help?topic=excessive_noise'; out.topic = parseHash();\n"
        + "location.hash = '#/help?topic='; out.empty = parseHash();\n"
        + "location.hash = '#/matrix/cells/dev_auto_soffit_south/refoss_main_panel_l2'; out.cell = parseHash();\n"
        + "console.log(JSON.stringify(out));\n"
    )
    out = run_esm(program, shim=_SHIM)
    for key in ("devices", "overview", "helpPlain", "unknown"):
        assert out[key]["calls"] == [[0, 0]] and out[key]["y"] == 0, (key, out[key])
    assert out["helpTopic"]["calls"] == [], out["helpTopic"]
    assert out["topic"] == {"view": "help", "deviceId": None, "topic": "excessive_noise"}, out["topic"]
    assert out["empty"] == {"view": "help", "deviceId": None}, out["empty"]
    assert out["cell"]["view"] == "matrix" and out["cell"]["drill"]["kind"] == "cell", out["cell"]
    # H1-quality link still targets the topic and Help maps it to the entry.
    quality = (UI_DIR / "view-quality.js").read_text(encoding="utf-8")
    assert "helpHref: '#/help?topic=excessive_noise'" in quality
    program = (
        "import { helpTopicTerm } from './view-help.js';\n"
        + "console.log(JSON.stringify({ t: helpTopicTerm('excessive_noise'), u: helpTopicTerm('nope') }));\n"
    )
    terms = run_esm(program, shim=DOM_SHIM)
    assert terms["t"] == "Excessive noise" and terms["u"] is None, terms


def test_h2_overview_tile_shows_6_06_and_live_poll_does_not_round_it_away(dev30: dict) -> None:
    _require_node()
    snapshot = {"reconciliation": LIVE_RECON, "system_quality": {"overall_score": 0.965}}
    health = {"status": "ok", "engine_version": "0.3.0-dev.31",
              "details": {"topology": {"status": "structural"}}}
    api_with_snapshot = _dev30_api(dev30)
    api_with_snapshot["/snapshot"] = snapshot
    program = (
        _WALK
        + _FETCH
        + "import { overviewStats, renderOverview } from './view-overview.js';\n"
        + "import { state, updateOverviewLive } from './core.js';\n"
        + f"const snap = {lit(snapshot)}; const health = {lit(health)};\n"
        + f"const recon = {lit(LIVE_RECON)};\n"
        + "const stats = statsOf(overviewStats(health, null, recon, snap));\n"
        + f"globalThis.__api = {lit(api_with_snapshot)};\n"
        + "const root = document.createElement('div'); document.body.append(root);\n"
        + "state.matrix.showRawIds = false;\n"
        + "await renderOverview(root, new AbortController().signal);\n"
        + "const rendered = statsOf(root);\n"
        + "const titles = titleHits(root);\n"
        + "const visible = visibleText(root);\n"
        + "const pairs = kvOf(root);\n"
        + "// The live 8s poll rewrites the tile values; 6.058 W must stay 6.06 W.\n"
        + "const makeNode = (text, unit) => ({ textContent: text, children: [], unit: unit || null,\n"
        + "  append(child) { this.children.push(child); }, querySelector(sel) { return sel === '.unit' ? this.unit : null; } });\n"
        + "const fakeRoot = () => { const total = makeNode('—'); const units = [0,1,2,3,4].map(() => makeNode(''));\n"
        + "  const values = [0,1,2,3,4].map((i) => makeNode('—', units[i])); const sts = [0,1,2,3,4].map(() => ({}));\n"
        + "  return { total, values, querySelector(sel) { return sel === '.hero-total .watts' ? total : null; },\n"
        + "    querySelectorAll(sel) { return sel === '.stat .stat-value' ? values : sel === '.stat' ? sts : []; } }; };\n"
        + "const pollRoot = fakeRoot();\n"
        + "const origGet = document.getElementById;\n"
        + "document.getElementById = (id) => (id === 'view' ? pollRoot : origGet(id));\n"
        + "const origView = state.view; state.view = 'overview';\n"
        + "updateOverviewLive(health, null, snap, []);\n"
        + "state.view = origView;\n"
        + "document.getElementById = origGet;\n"
        + "console.log(JSON.stringify({ stats, rendered, titles, visible, pairs,\n"
        + "  polled: pollRoot.values.map((v) => v.textContent) }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    tile = {s["label"]: s for s in out["stats"]}["Unknown loads"]
    assert tile["value"] == "6.06" and tile["units"] == ["W"], tile
    assert "Measured residual" in tile["hint"] and "14,516" in tile["hint"] and "96.5%" in tile["hint"], tile
    rendered = {s["label"]: s for s in out["rendered"]}
    assert rendered["Unknown loads"]["value"] == "6.06", rendered
    assert rendered["Unknown loads"]["units"] == ["W"], rendered
    assert "14,516" in rendered["Unknown loads"]["hint"] and "96.5%" in rendered["Unknown loads"]["hint"]
    assert out["polled"][2] == "6.06", out["polled"]
    # Reconciliation rows: unknown 6.06 W, measured residual 14,516 W (96.5%).
    kv = {p["key"]: p["value"] for p in out["pairs"]}
    assert "Unknown loads" in kv and "6.06 W" in kv["Unknown loads"], kv
    assert "Measured residual" in kv and "14,516 W" in kv["Measured residual"], kv
    assert "residual share" in " ".join(kv).lower() and "96.5%" in " ".join(kv.values()), kv
    # H3 raw ids stay out of titles/aria/data-* on the same Overview while off.
    assert out["titles"] == [], out["titles"][:5]
    assert out["visible"].count("6.06") >= 1
    assert "Unknown residual" not in out["visible"]


RAW_ID_RE_RE = re.compile(RAW_ID_RE)


def test_h3_matrix_topology_and_drill_raw_ids_off_then_on(dev30: dict) -> None:
    _require_node()
    api = _dev30_api(dev30)
    program = (
        _WALK
        + _FETCH
        + "import { state } from './core.js';\n"
        + "import { renderMatrix } from './view-matrix.js';\n"
        + "import { renderTopology } from './view-topology.js';\n"
        + "import { matrixCellDrill } from './matrix-drill.js';\n"
        + "const _disc = await import('./view-discover.js');\n"
        + "const _slots = (await import('./slots.js')).slots;\n"
        + "_slots.discoverWindowSelect = _disc.discoverWindowSelect; _slots.topologyDiscoverSlot = _disc.topologyDiscoverSlot; _slots.topologyLearningBanner = _disc.topologyLearningBanner; _slots.runDiscovery = _disc.runDiscovery;\n"
        + f"globalThis.__api = {lit(api)};\n"
        + "const mount = async (fn) => { const r = document.createElement('div'); document.body.append(r); await fn(r, new AbortController().signal); return r; };\n"
        + "state.matrix.showRawIds = false;\n"
        + "const mOff = await mount(renderMatrix);\n"
        + "const tOff = await mount(renderTopology);\n"
        + "const headers = walk(mOff).filter((n) => n.tagName === 'th').map((th) => ({ inner: visibleText(th), attrs: domAttrs(th) }));\n"
        + "const mAttrs = domAttrs(mOff); const tAttrs = domAttrs(tOff);\n"
        + "const mText = visibleText(mOff); const tText = visibleText(tOff);\n"
        + "const stateTree = { ...state.tree };\n"
        + "state.tree.open = new Set(); state.tree.closed = new Set();\n"
        + "state.matrix.showRawIds = true;\n"
        + "const mOn = await mount(renderMatrix);\n"
        + "const tOn = await mount(renderTopology);\n"
        + "const on = { matrix: domAttrs(mOn), topology: domAttrs(tOn), matrixText: visibleText(mOn) };\n"
        + "state.tree = stateTree;\n"
        + "const rawData = (entries) => entries.filter(([, k, v]) => k.startsWith('data-') && RAW_RE.test(v));\n"
        + "const rawTitles = (entries) => entries.filter(([, k, v]) => (k === 'title' || k === 'aria-label') && RAW_RE.test(v));\n"
        + "// Drill: plain v-numbers + skew note, raw only in hidden spans; on reveals raw.\n"
        + "const payload = JSON.parse(JSON.stringify(" + lit(dev30["matrix"]) + "));\n"
        + "payload.versions = { topology_version_id: 'topo-1446', mapping_version_id: 'map-302' };\n"
        + "const cell = JSON.parse(JSON.stringify(payload.cells[0]));\n"
        + "cell.provenance = { sources_used: [], evidence_refs: [], topology_version_id: 'topo-220', mapping_version_id: 'map-30', model_version_id: 'mdl-example-5' };\n"
        + "state.matrix.showRawIds = false;\n"
        + "const drillOff = matrixCellDrill(cell, payload, { devices: [], snapshot: null });\n"
        + "state.matrix.showRawIds = true;\n"
        + "const drillOn = matrixCellDrill(cell, payload, { devices: [], snapshot: null });\n"
        + "console.log(JSON.stringify({ headers, mAttrs, tAttrs, mText, tText, on,\n"
        + "  drillOff: { visible: visibleText(drillOff), all: drillOff.textContent, titles: titleHits(drillOff) },\n"
        + "  drillOn: { visible: visibleText(drillOn) } }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    assert [h for h in out["headers"] if RAW_ID_RE_RE.search(h["inner"])] == []
    assert [h for h in out["headers"] if any(RAW_ID_RE_RE.search(v) for _, k, v in h["attrs"] if k in ("title", "aria-label"))] == []
    for entries in (out["mAttrs"], out["tAttrs"]):
        hits = [e for e in entries if RAW_ID_RE_RE.search(e[2])]
        assert hits == [], hits[:8]
    assert not RAW_ID_RE_RE.search(out["mText"]), out["mText"][:600]
    assert not RAW_ID_RE_RE.search(out["tText"]), out["tText"][:600]
    assert any(RAW_ID_RE_RE.search(v) for _, _, v in out["on"]["matrix"]), "raw-on keeps data-* on Matrix"
    assert any(RAW_ID_RE_RE.search(v) for _, _, v in out["on"]["topology"]), "raw-on keeps data-* on Topology"
    plain = out["drillOff"]["visible"]
    for token in ("v220", "v30", "v5", "v1446", "v302"):
        assert token in plain, (token, plain[:500])
    assert not RAW_ID_RE_RE.search(plain), plain[:500]
    assert "older versions" in plain and "matrix header" in plain, plain[:500]
    assert out["drillOff"]["titles"] == [], out["drillOff"]["titles"]
    for raw in ("topo-220", "map-30", "mdl-example-5", "topo-1446", "map-302"):
        assert raw in out["drillOff"]["all"], (raw, out["drillOff"]["all"][:400])
        assert raw in out["drillOn"]["visible"], (raw, out["drillOn"]["visible"][:400])


def test_h3_topology_version_hint_and_debug_provenance_plain(dev30: dict) -> None:
    _require_node()
    events = [{"group_id": "grp-abc123", "revision": 1, "status": "closed",
               "opened_at": "2026-12-27T23:00:00Z", "closed_at": "2026-12-27T23:00:05Z",
               "sub_events": [], "reader_deltas": []}]
    detail = {
        "group_id": "grp-abc123", "group_revision": 1, "status": "closed",
        "versions": {"topology_version_id": "topo-1446", "mapping_version_id": "map-302",
                     "model_set_id": "mset-8bd7f0514944"},
        "latest_group": {"group_id": "grp-abc123", "revision": 1, "status": "closed",
                         "opened_at": "2026-12-27T23:00:00Z", "closed_at": "2026-12-27T23:00:05Z",
                         "sub_events": [], "reader_deltas": [], "grouping_reasons": []},
        "revisions": [], "records": [], "event_evidence": [], "ha_events": [], "members": [],
    }
    program = (
        _WALK
        + _FETCH
        + "import { state } from './core.js';\n"
        + "import { renderDebug } from './view-debug.js';\n"
        + "import { topologySummary } from './view-topology.js';\n"
        + "const topo = " + lit(dev30["topology_v3"]) + ";\n"
        + "const api = { '/events': " + lit(events) + ", '/events/grp-abc123': " + lit(detail) + ", '/runtime-metrics': {}, '/samples': { samples: [] } };\n"
        + "globalThis.__api = api; globalThis.__details = { 'grp-abc123': " + lit(detail) + " };\n"
        + "const mount = async (fn) => { const r = document.createElement('div'); document.body.append(r); await fn(r, new AbortController().signal); return r; };\n"
        + "state.matrix.showRawIds = false; state.matrix.debug = true;\n"
        + "const dbgOff = await mount(renderDebug);\n"
        + "const dbgOffVisible = visibleText(dbgOff); const dbgOffTitles = titleHits(dbgOff); const dbgOffAll = dbgOff.textContent;\n"
        + "state.matrix.showRawIds = true;\n"
        + "const dbgOn = await mount(renderDebug);\n"
        + "const dbgOnVisible = visibleText(dbgOn);\n"
        + "state.matrix.showRawIds = false;\n"
        + "const summary = topologySummary(topo, null);\n"
        + "const summaryTitles = titleHits(summary); const summaryVisible = visibleText(summary);\n"
        + "state.matrix.showRawIds = true;\n"
        + "const summaryOn = visibleText(topologySummary(topo, null));\n"
        + "console.log(JSON.stringify({ dbgOffVisible, dbgOffTitles, dbgOffAll, dbgOnVisible, summaryTitles, summaryVisible, summaryOn }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    vis = out["dbgOffVisible"]
    assert "Group 1" in vis, vis[:1200]
    assert "v1446" in vis and "v302" in vis and "mset…" in vis, vis[:1200]
    assert not RAW_ID_RE_RE.search(vis), vis[:1200]
    assert out["dbgOffTitles"] == [], out["dbgOffTitles"][:5]
    for raw in ("grp-abc123", "topo-1446", "map-302", "mset-8bd7f0514944"):
        assert raw in out["dbgOffAll"], raw
        assert raw in out["dbgOnVisible"], raw
    assert "v1386" in out["summaryVisible"] and "Active" in out["summaryVisible"], out["summaryVisible"][:500]
    assert out["summaryTitles"] == [], out["summaryTitles"][:5]
    assert "topo-1386" in out["summaryOn"], out["summaryOn"][:500]


# --------------------------------------------------------------------------- #
# 2. H2 HA-down Paused on Overview Engine card AND Diagnostics
# --------------------------------------------------------------------------- #


def test_h2_ha_down_pauses_learning_on_overview_and_diagnostics(dev30: dict) -> None:
    _require_node()
    health = {**dev30["health"], "status": "degraded", "ha_connected": False,
              "details": {**dev30["health"].get("details", {}), "ha_state": "disconnected"}}
    status = {**dev30["status"], "status": "degraded", "ha_connected": False}
    api = _dev30_api(dev30, **{"/health": health, "/status": status})
    program = (
        _WALK
        + _FETCH
        + "import { renderOverview, systemCard } from './view-overview.js';\n"
        + "import { renderDiagnostics } from './view-diagnostics.js';\n"
        + "import { state } from './core.js';\n"
        + f"globalThis.__api = {lit(api)};\n"
        + "const mount = async (fn) => { const r = document.createElement('div'); document.body.append(r); await fn(r, new AbortController().signal); return r; };\n"
        + "state.matrix.showRawIds = false;\n"
        + "const sys = systemCard(" + lit(health) + ", " + lit(status) + ", null);\n"
        + "const ov = await mount(renderOverview);\n"
        + "const diag = await mount(renderDiagnostics);\n"
        + "const engineCard = walk(diag).find((n) => n.tagName === 'section' && hasClass(n, 'card') && walk(n).some((k) => k.tagName === 'h2' && k.textContent === 'Engine'));\n"
        + "console.log(JSON.stringify({\n"
        + "  sysKv: kvOf(sys), sysBadges: badgesOf(sys),\n"
        + "  ovBadges: badgesOf(ov), ovVisible: visibleText(ov),\n"
        + "  diagBadges: badgesOf(diag), diagEngineBadges: engineCard ? badgesOf(engineCard) : [],\n"
        + "  diagEngine: engineCard ? engineCard.textContent : '',\n"
        + "}));\n"
    )
    out = run_esm(program, shim=_SHIM)
    learning = next((p["value"] for p in out["sysKv"] if p["key"] == "Learning"), "")
    assert "Paused" in learning and "Active" not in learning, out["sysKv"]
    assert any(b["text"] == "Paused" and b["tone"] == "mute" for b in out["sysBadges"]), out["sysBadges"]
    assert "Disconnected" in out["ovVisible"], out["ovVisible"][:800]
    ov_badges = [b["text"] for b in out["ovBadges"]]
    assert "Paused" in ov_badges and "Active" not in ov_badges, ov_badges
    diag_engine = out["diagEngine"].replace(" ", "")
    assert "Degraded" in out["diagEngine"], out["diagEngine"][:600]
    assert "Paused" in out["diagEngine"] and "LearningActive" not in diag_engine, out["diagEngine"][:900]
    diag_badges = [b["text"] for b in out["diagEngineBadges"]]
    assert "Paused" in diag_badges and "Active" not in diag_badges, diag_badges


def test_h2_decomposition_labels_and_stacked_phone_css_survive_h1_nav_css() -> None:
    _require_node()
    components = [{
        "reader_id": f"refoss_reader_{i}", "at": f"2026-12-28T02:44:{i:02d}+00:00",
        "residual_w": 11641.071 + i, "baseline_w": 11641.071, "dynamic_w": 0.0,
        "noise_sigma_w": 1.0, "topology_version_id": "topo-1446", "basis": "unknown",
    } for i in range(12)]
    program = (
        _WALK
        + "import { overviewResidualDecomposition } from './view-overview.js';\n"
        + f"const payload = {lit({'count': 12, 'components': components})};\n"
        + "const node = overviewResidualDecomposition(payload, null);\n"
        + "const tables = walk(node).filter((n) => n.tagName === 'table');\n"
        + "console.log(JSON.stringify({ tables: tables.map((t) => ({\n"
        + "  cls: String(t.className || ''),\n"
        + "  headings: walk(t).filter((n) => n.tagName === 'th').map((n) => n.textContent),\n"
        + "  rows: walk(t).filter((n) => n.tagName === 'tbody').flatMap((b) => b.children.filter((r) => r.tagName === 'tr'))\n"
        + "    .map((r) => r.children.filter((c) => c.tagName === 'td').map((c) => ({\n"
        + "      label: (c.attrs && c.attrs['data-label']) || '', text: c.textContent }))),\n"
        + "})), details: walk(node).filter((n) => n.tagName === 'details').map((d) => Boolean(d.open || (d.attrs && d.attrs.open !== undefined))) }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert out["details"] == [False], out["details"]
    assert len(out["tables"]) == 2, out["tables"]
    headings = ["Time", "Reader", "Residual", "Baseline", "Dynamic", "Noise", "Basis"]
    for table in out["tables"]:
        assert "overview-decomp-table" in table["cls"].split(), table["cls"]
        assert table["headings"] == headings, table["headings"]
        assert table["rows"], table
        for row in table["rows"]:
            assert [c["label"] for c in row] == headings, row
            assert all(c["text"] for c in row), row
    # app.css: H2 stacked table and H1 wrapping nav coexist in the <=480 block.
    css = (UI_DIR / "app.css").read_text(encoding="utf-8")
    phone_blocks = re.findall(r"@media\s*\(max-width:\s*480px\)\s*\{(.*?)\n\}", css, re.DOTALL)
    assert phone_blocks
    phone = "\n".join(phone_blocks)
    nav = re.search(r"\.nav\s*\{([^}]*)\}", phone)
    assert nav and "flex-wrap: wrap" in nav.group(1) and "nowrap" not in nav.group(1), phone[:400]
    assert re.search(r"\.nav a\s*\{[^}]*min-height:\s*(4[4-9]|[5-9]\d)px", phone), phone[:600]
    assert "overview-decomp-table" in phone
    assert re.search(r"table\.data\.overview-decomp-table\s*\{[^}]*min-width:\s*0", phone, re.DOTALL)
    assert re.search(r"table\.data\.overview-decomp-table\s+thead\s*\{[^}]*display:\s*none", phone, re.DOTALL)
    assert re.search(r"table\.data\.overview-decomp-table\s+td::before\s*\{[^}]*attr\(data-label\)", phone, re.DOTALL)
    assert ".help-term.help-term-target" in css
    assert "details.decomp-more.overview-decomp .decomp-more-body .table-wrap { max-height: 220px; }" in css


# --------------------------------------------------------------------------- #
# 3. H4 Soffit twins, unknown id 0 404s, Cybertruck bounds, Channel health
# --------------------------------------------------------------------------- #


def _dev15_api(d: dict, **overrides) -> dict:
    import json as _json
    from pathlib import Path as _Path
    tree = _json.loads((_Path(__file__).resolve().parents[1] / "fixtures" / "v3_live_dev15_2026-12-25" / "topology_tree.json").read_text(encoding="utf-8"))
    api = {
        "/devices": d["devices"], "/matrix": d["matrix"], "/endpoints": d["endpoints"],
        "/health": d["health"], "/status": d["status"], "/snapshot": {},
        "/topology/tree": tree,
        "/diagnostics": {"models": {"available": True, "devices": {}, "subjects": []}},
    }
    api.update(overrides)
    return api


_DEV_RENDER = r"""
import { state } from './core.js';
import { renderDevice, renderDevices } from './view-devices.js';
state.matrix.showRawIds = false; state.devicesFilter = ''; state.devicesSort = 'power';
const mount = async (fn) => { const r = document.createElement('div'); document.body.append(r); await fn(r, new AbortController().signal); return r; };
const out = {};
{body}
console.log(JSON.stringify(out));
"""


def _render_devices(d: dict) -> dict:
    _require_node()
    program = (
        _FETCH + _WALK
        + "import { state } from './core.js';\n"
        + "import { renderDevices } from './view-devices.js';\n"
        + "state.matrix.showRawIds = false; state.devicesFilter = ''; state.devicesSort = 'power';\n"
        + f"globalThis.__api = {lit(_dev15_api(d))};\n"
        + "const root = document.createElement('div'); document.body.append(root);\n"
        + "await renderDevices(root, new AbortController().signal);\n"
        + "const cards = walk(root).filter((n) => hasClass(n, 'device-card'));\n"
        + "console.log(JSON.stringify({ cards: cards.map((c) => ({ name: (walk(c).find((n) => hasClass(n, 'dc-name')) || {}).textContent || '', text: c.textContent, href: (c.attrs && c.attrs.href) || '' })),\n"
        + "  visible: visibleText(root), titles: titleHits(root) }));\n"
    )
    return run_esm(program, shim=_SHIM)


def _render_device(device_id: str, api: dict) -> dict:
    _require_node()
    program = (
        _FETCH + _WALK
        + "import { state } from './core.js';\n"
        + "import { renderDevice } from './view-devices.js';\n"
        + f"state.deviceId = {lit(device_id)};\n"
        + "state.matrix.showRawIds = false;\n"
        + f"globalThis.__api = {lit(api)};\n"
        + "const root = document.createElement('div'); document.body.append(root);\n"
        + "await renderDevice(root, new AbortController().signal);\n"
        + "console.log(JSON.stringify({ h1: (walk(root).find((n) => n.tagName === 'h1') || {}).textContent || '',\n"
        + "  visible: visibleText(root), requests: __requests.slice(), titles: titleHits(root) }));\n"
    )
    return run_esm(program, shim=_SHIM)


def test_h4_soffit_twins_cards_and_detail_pages_plain(dev15: dict) -> None:
    _require_node()
    out = _render_devices(dev15)
    south = sorted([c for c in out["cards"] if c["name"].startswith("Soffit South")], key=lambda c: c["name"])
    assert len(south) == 2, [c["name"] for c in out["cards"]]
    names = [c["name"] for c in south]
    assert any("auto-added load" in n for n in names) and any("named load" in n for n in names), names
    assert all("40a6a7" not in c["text"] and "dev_auto_" not in c["text"] for c in south), south
    assert {c["href"] for c in south} == {f"#/device/{SOFFIT_A}", f"#/device/{SOFFIT_B}"}, south
    assert any(c["name"] == "Plug (2b1a…)" for c in out["cards"]), [c["name"] for c in out["cards"]][:8]
    assert out["titles"] == [], out["titles"]
    # Both twin detail pages open and say no estimate, with 0 failed routes.
    api = _dev15_api(dev15)
    for sid in (SOFFIT_A, SOFFIT_B):
        api[f"/devices/{sid}/records"] = []
        api[f"/matrix/rows/{sid}"] = [c for c in dev15["matrix"]["cells"] if c.get("row_id") == sid]
    for sid in (SOFFIT_A, SOFFIT_B):
        detail = _render_device(sid, api)
        assert "Device not found" not in detail["visible"], (sid, detail["visible"][:300])
        assert detail["h1"].startswith("Soffit South ("), detail["h1"]
        assert "No estimate yet for this device" in detail["visible"], (sid, detail["visible"][:600])
        assert [p for p in detail["requests"] if p.split("?")[0] not in set(api)] == [], (sid, detail["requests"])
        assert detail["titles"] == [], (sid, detail["titles"])


def test_h4_unknown_id_zero_404s_and_known_pages_clean(dev15: dict, dev30: dict) -> None:
    _require_node()
    unknown = "does_not_exist_xyz"
    api = _dev15_api(dev15)
    out = _render_device(unknown, api)
    assert out["h1"].strip() == "Device not found", out["h1"]
    assert "Device not found" in out["visible"]
    reqs = out["requests"]
    assert not any(p.startswith("/models/") for p in reqs), reqs
    assert not any(unknown in p for p in reqs if p != "/devices"), reqs
    assert reqs.count("/devices") == 1, reqs
    # Valid pages: Plug (no /models because unlisted), theater (its /models only).
    api15 = _dev15_api(dev15)
    api15[f"/matrix/rows/{PLUG_ID}"] = [c for c in dev15["matrix"]["cells"] if c.get("row_id") == PLUG_ID]
    api15[f"/devices/{PLUG_ID}/records"] = []
    plug = _render_device(PLUG_ID, api15)
    assert "Device not found" not in plug["visible"] and "Measured" in plug["visible"], plug["visible"][:500]
    assert not any(p.startswith("/models/") for p in plug["requests"]), plug["requests"]
    assert [p for p in plug["requests"] if p.split("?")[0] not in set(api15) and not p.startswith("/residuals?reader_id=")] == [], plug["requests"]

    api30 = _dev30_api(dev30)
    api30[f"/matrix/rows/{THEATER_ID}"] = [c for c in dev30["matrix"]["cells"] if c.get("row_id") == THEATER_ID]
    api30[f"/devices/{THEATER_ID}/records"] = []
    api30[f"/models/{THEATER_ID}"] = {"device_id": THEATER_ID, "active": None, "versions": []}
    theater = _render_device(THEATER_ID, api30)
    assert "Device not found" not in theater["visible"], theater["visible"][:500]
    model_reqs = [p for p in theater["requests"] if p.startswith("/models/")]
    assert model_reqs == [f"/models/{THEATER_ID}"], model_reqs
    assert [p for p in theater["requests"] if p.split("?")[0] not in set(api30)] == [], theater["requests"]
    assert theater["titles"] == [], theater["titles"]


def test_h4_cybertruck_reader_ceiling_bounds_and_next_step(dev15: dict) -> None:
    _require_node()
    matrix = {
        "rows": [{"kind": "device", "row_id": CYBERTRUCK_ID, "label": "Cybertruck", "children": []}],
        "columns": [{"kind": "reader", "reader_id": "plug_f07a", "label": "Cybertruck"}],
        "cells": [{
            "row_kind": "device", "row_id": CYBERTRUCK_ID, "reader_id": "plug_f07a",
            "mapping": {"observability": "direct", "relation_type": "direct_endpoint", "mapping_status": "confirmed"},
            "power": {"measurement_status": "unknown", "estimated_power_w": None,
                      "bounds": {"lower_w": None, "upper_w": None, "basis": "reader_ceiling"}},
            "identifiability": "insufficient_evidence", "group_id": None,
        }],
    }
    device = {
        "subject_kind": "device", "subject_id": CYBERTRUCK_ID, "display_name": "Cybertruck",
        "point_w": None, "bounds": {"lower_w": None, "upper_w": None, "basis": "reader_ceiling"},
        "status": "unknown", "identifiability": "insufficient_evidence", "method": "none",
        "unavailable_reason": None, "source_reader_ids": ["plug_f07a"],
    }
    api = {
        "/devices": [device], "/matrix": matrix, "/endpoints": {"endpoints": []},
        "/snapshot": {},
        "/diagnostics": {"models": {"available": True, "devices": {}, "subjects": []}},
        "/status": {"learning": {"promotion_readiness": {"subjects": []}}},
        "/health": {},
        "/topology/tree": None,
        f"/devices/{CYBERTRUCK_ID}/records": [], f"/matrix/rows/{CYBERTRUCK_ID}": matrix["cells"],
    }
    detail = _render_device(CYBERTRUCK_ID, api)
    vis = detail["visible"]
    quote = "Not yet bounded — only the reader’s own ceiling limits it"
    assert f"Bounds {quote}" in vis, vis[:2200]
    assert "reader’s own total" in vis and "confirmed on/off events" in vis, vis[:3000]
    assert "What to do:" in vis and "wait for learning" in vis, vis[:3000]
    assert "Bounds —" not in vis
    assert [p for p in detail["requests"] if p.split("?")[0] not in set(api) and not p.startswith("/residuals?reader_id=")] == [], detail["requests"]
    program = (
        _FETCH + _WALK
        + "import { deviceEntries } from './labels.js';\n"
        + "import { deviceCard } from './view-devices.js';\n"
        + f"globalThis.__api = {lit({'/devices': [device], '/matrix': matrix, '/endpoints': []})};\n"
        + "const entries = deviceEntries(globalThis.__api['/devices'], globalThis.__api['/matrix'], globalThis.__api['/endpoints']);\n"
        + "const e = entries.find((x) => x.id === " + lit(CYBERTRUCK_ID) + ");\n"
        + "console.log(JSON.stringify({ text: deviceCard(e).textContent }));\n"
    )
    card_text = run_esm(program, shim=EVENT_DOM_SHIM)["text"]
    assert f"Bounds {quote}" in card_text, card_text
    assert "Bounds —" not in card_text


def test_h4_channel_health_empty_quote_is_plain(dev15: dict, dev30: dict) -> None:
    _require_node()
    program = (
        _WALK
        + "import { channelHealthCard } from './view-diagnostics.js';\n"
        + f"const node = channelHealthCard({lit({})}, {lit({'channels': 0, 'samples': 0})});\n"
        + "const details = walk(node).filter((n) => n.tagName === 'details');\n"
        + "const visibleNoDetails = (() => { const skip = (n) => n.tagName === 'details';\n"
        + "  const parts = []; const rec = (n) => { if (!n || hiddenOf(n) || skip(n)) return;\n"
        + "    for (const c of n.children || []) { if (c instanceof Node) rec(c); else parts.push(String(c)); }\n"
        + "    if (n._text && !(n.children || []).length) parts.push(String(n._text)); };\n"
        + "  rec(node); return parts.join(' '); })();\n"
        + "console.log(JSON.stringify({ visible: visibleText(node), noDetails: visibleNoDetails,\n"
        + "  open: details.map((d) => Boolean(d.open || (d.attrs && d.attrs.open !== undefined))) }));\n"
    )
    out = run_esm(program, shim=_SHIM)
    quote = "No reading channels have been buffered yet. Channel readings and their quality are on the Data quality tab."
    assert quote in out["noDetails"], out["noDetails"]
    for bad in ("Event-aligner", "event-aligner", "tracked in the aligner"):
        assert bad not in out["noDetails"], (bad, out["noDetails"])
    assert all(o is False for o in out["open"]), out["open"]
    # The full Diagnostics render on the live fixture keeps the same plain copy
    # and hides raw ids in titles while off.
    program = (
        _WALK + _FETCH
        + "import { renderDiagnostics } from './view-diagnostics.js';\n"
        + "import { state } from './core.js';\n"
        + f"globalThis.__api = {lit(_dev30_api(dev30))};\n"
        + "state.matrix.showRawIds = false;\n"
        + "const root = document.createElement('div'); document.body.append(root);\n"
        + "await renderDiagnostics(root, new AbortController().signal);\n"
        + "console.log(JSON.stringify({ visible: visibleText(root), titles: titleHits(root), data: domAttrs(root).filter(([, k]) => k.startsWith('data-')) }));\n"
    )
    diag = run_esm(program, shim=_SHIM)
    # With samples flowing and an empty aligner buffer, the card says the
    # aligner stats are not being fed rather than claiming no channels exist.
    audited_quote = ("The event aligner stats are not being fed on this install path: "
                     "the aligner holds 0 channels while 1158 samples have been ingested.")
    assert audited_quote in diag["visible"], diag["visible"][:2500]
    assert "The event aligner holds no reading channels right now." not in diag["visible"], diag["visible"][:2500]
    assert diag["titles"] == [], diag["titles"][:8]
    assert [e for e in diag["data"] if e[1].startswith("data-") and RAW_ID_RE_RE.search(e[2])] == []


# --------------------------------------------------------------------------- #
# 4. Cross-fix: no conflict markers, combined test coupling
# --------------------------------------------------------------------------- #


def test_merge_has_no_conflict_markers_and_all_four_intents_are_present() -> None:
    for top in ("addon/ui", "tests/unit"):
        for path in sorted((REPO_ROOT / top).glob("*.js" if top == "addon/ui" else "test_panel*.py")):
            text = path.read_text(encoding="utf-8")
            assert not re.search(r"^<<<<<<<", text, re.MULTILINE), path.name
            assert not re.search(r"^>>>>>>>", text, re.MULTILINE), path.name
    core = (UI_DIR / "core.js").read_text(encoding="utf-8")
    assert "function resetScrollTop" in core and "resetScrollTop()" in core
    overview = (UI_DIR / "view-overview.js").read_text(encoding="utf-8")
    assert "Unknown loads" in overview and "Measured residual" in overview and "Paused" in overview
    assert "helpHref: '#/help?topic=excessive_noise'" in (UI_DIR / "view-quality.js").read_text(encoding="utf-8")
    assert "overview-decomp-table" in (UI_DIR / "app.css").read_text(encoding="utf-8")
    assert "Not yet bounded — only the reader’s own ceiling limits it" in (UI_DIR / "labels.js").read_text(encoding="utf-8")
    matrix = (UI_DIR / "view-matrix.js").read_text(encoding="utf-8")
    assert "host._wmReturnSelector = _drillReturnSelector" in matrix

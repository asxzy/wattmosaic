"""dev.18 service-simulation fixes (dev.17 confirmation leftovers).

Each test pins one panel polish finding from the fourth persona round:
raw ids only behind the Raw IDs toggle / in tooltips, one shared estimate
count builder, Topology unplaced wording and duplicate links, Matrix stale
and cell-vs-drill wording, the Plug identifiability wording, clickable
column-header buttons, and the remaining detail/drill jargon.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.unit.panel_harness import EVENT_DOM_SHIM, lit, node_path, run_esm

REPO_ROOT = Path(__file__).resolve().parents[2]
UI_DIR = REPO_ROOT / "addon" / "ui"
DEV15_DIR = REPO_ROOT / "tests" / "fixtures" / "v3_live_dev15_2026-12-25"

PLUG_ID = "pd_from_ha_2b1a8126a74b6d8e4baab1d4ac93c8bf"
PLUG_READER_ID = "plug_2b1a8126a74b6d8e4baab1d4ac93c8bf"
L1_READER_ID = "refoss_main_panel_l1"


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


def _api() -> dict:
    return {
        name: globals()["_load"](name)
        for name in (
            "health", "status", "snapshot", "devices", "matrix", "endpoints",
            "residuals", "quality", "diagnostics", "topology_tree", "topology_v3",
        )
    }


def _render_view(view: str) -> dict:
    api = {f"/{k}": v for k, v in _api().items()}
    api["/diagnostics"] = api["/diagnostics"]
    api["/topology/tree"] = api["/topology_tree"]
    api["/topology/v3"] = api["/topology_v3"]
    imports = {
        "overview": "import { renderOverview } from './view-overview.js';",
        "devices": "import { renderDevices } from './view-devices.js';",
        "topology": (
            "import { renderTopology } from './view-topology.js';\n"
            "import { slots } from './slots.js';\n"
            "import { topologyLearningBanner, topologyDiscoverSlot, discoverWindowSelect } from './view-discover.js';\n"
            "Object.assign(slots, { topologyLearningBanner, topologyDiscoverSlot, discoverWindowSelect, runDiscovery: () => {}, reviewTopologyEdges: () => {} });\n"
        ),
        "matrix": "import { renderMatrix } from './view-matrix.js';",
        "quality": "import { renderQuality } from './view-quality.js';",
    }
    fn = {
        "overview": "renderOverview",
        "devices": "renderDevices",
        "topology": "renderTopology",
        "matrix": "renderMatrix",
        "quality": "renderQuality",
    }[view]
    program = (
        _FETCH_STUB
        + _WALK_JS
        + f"globalThis.__api = {lit(api)};\n"
        + imports[view]
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + f"await {fn}(root, new AbortController().signal);\n"
        + "const banner = walk(root).find((n) => hasClass(n, 'status-banner'));\n"
        + "console.log(JSON.stringify({\n"
        + "  banner: banner ? banner.textContent : null,\n"
        + "  visible: visibleText(root),\n"
        + "  rawVisible: walk(root).filter((n) => hasClass(n, 'raw-id') && !hiddenOf(n)).length,\n"
        + "}));\n"
    )
    return run_esm(program, shim=EVENT_DOM_SHIM)


# --------------------------------------------------------------------------- #
# 1. Raw engine ids: hidden by default, revealed by the Raw IDs switch
# --------------------------------------------------------------------------- #


def test_matrix_drills_hide_raw_ids_until_raw_ids_toggle(dev15: dict) -> None:
    _require_node()
    cell = next(c for c in dev15["matrix"]["cells"] if c["row_id"] == PLUG_ID)
    program = (
        _WALK_JS
        + "import { state } from './core.js';\n"
        + "import { matrixCellDrill, matrixReaderDrill, matrixRowDrill } from './matrix-drill.js';\n"
        + f"const payload = {lit(dev15['matrix'])};\n"
        + f"const cell = {lit(cell)};\n"
        + "const grab = (node) => ({\n"
        + "  visible: visibleText(node),\n"
        + "  hiddenRaw: walk(node).filter((n) => (hasClass(n, 'matrix-drill-title-raw') || hasClass(n, 'matrix-drill-raw')) && hiddenOf(n)).length,\n"
        + "  rawSpans: walk(node).filter((n) => hasClass(n, 'matrix-drill-title-raw') || hasClass(n, 'matrix-drill-raw')).length,\n"
        + "  titles: walk(node).map((n) => (n.attrs && n.attrs.title) || '').join(' | '),\n"
        + "});\n"
        + "state.matrix.showRawIds = false;\n"
        + "const off = { cell: grab(matrixCellDrill(cell, payload)), reader: grab(matrixReaderDrill(payload, 'refoss_main_panel_l1')), row: grab(matrixRowDrill(payload, 'dev_auto_master_ensuite_bathroom_master_ensuite_bathroom_strip_lights')) };\n"
        + "state.matrix.showRawIds = true;\n"
        + "const on = { cell: grab(matrixCellDrill(cell, payload)), reader: grab(matrixReaderDrill(payload, 'refoss_main_panel_l1')), row: grab(matrixRowDrill(payload, 'dev_auto_master_ensuite_bathroom_master_ensuite_bathroom_strip_lights')) };\n"
        + "console.log(JSON.stringify({ off, on }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert out["off"]["cell"]["hiddenRaw"] >= 1, out["off"]["cell"]
    assert out["off"]["reader"]["hiddenRaw"] >= 1, out["off"]["reader"]
    assert out["off"]["row"]["hiddenRaw"] >= 1, out["off"]["row"]
    assert "plug_2b1a8126" not in out["off"]["cell"]["visible"], out["off"]["cell"]["visible"]
    assert "refoss_main_panel_l1" not in out["off"]["reader"]["visible"], out["off"]["reader"]["visible"]
    assert "dev_auto_master_ensuite_bathroom" not in out["off"]["row"]["visible"], out["off"]["row"]["visible"]
    # Human labels still lead by default.
    assert "Plug" in out["off"]["cell"]["visible"], out["off"]["cell"]["visible"]
    assert "Refoss main panel L1" in out["off"]["reader"]["visible"], out["off"]["reader"]["visible"]
    # Raw ids stay in the DOM (hidden) and appear when Raw IDs is on.
    assert out["on"]["cell"]["hiddenRaw"] == 0, out["on"]["cell"]
    assert out["on"]["reader"]["hiddenRaw"] == 0, out["on"]["reader"]
    assert out["on"]["row"]["hiddenRaw"] == 0, out["on"]["row"]
    assert "plug_2b1a8126a74b6d8e4baab1d4ac93c8bf" in out["on"]["cell"]["visible"], out["on"]["cell"]["visible"]
    assert "refoss_main_panel_l1" in out["on"]["reader"]["visible"], out["on"]["reader"]["visible"]
    assert "refoss_main_panel_l1" in out["on"]["row"]["visible"], out["on"]["row"]["visible"]
    assert "dev_auto_master_ensuite_bathroom" in out["on"]["row"]["visible"], out["on"]["row"]["visible"]
    # A cell drill for a real reader/row keeps raw ids available in the DOM.
    assert out["off"]["cell"]["rawSpans"] >= 1
    assert out["on"]["cell"]["rawSpans"] >= 1
    # dev.31 G3: a chip with no plain label is dropped while Raw IDs is off
    # (never a bare "observation:"); the label/kind returns with Raw IDs on.
    assert "observation:" not in out["off"]["cell"]["visible"], out["off"]["cell"]["visible"]
    assert "refoss_main_panel_l2" not in out["off"]["cell"]["visible"], out["off"]["cell"]["visible"]


def test_device_cards_hide_raw_reader_ids_until_toggle() -> None:
    _require_node()
    reader_id = "refoss_main_panel_l2"
    program = (
        _WALK_JS
        + "import { state } from './core.js';\n"
        + "import { observedByReadersCard, v3HistoryCard, residualDecompositionCard } from './view-devices.js';\n"
        + 'const raw = "refoss_main_panel_l2";\n' 
        + "const maps = { devices: new Map(), readers: new Map([[raw, 'Refoss main panel L2']]) };\n"
        + "const model = { observed_by: [{ reader_id: raw, status: 'confirmed', observability: 'direct', drill: '/matrix/cells/a/b' }], records: [], models: [] };\n"
        + "const residuals = { count: 1, components: [{ reader_id: raw, residual_w: 1.2, at: '2026-12-25T00:00:00Z', basis: 'unknown' }] };\n"
        + "const grab = (node) => ({\n"
        + "  visible: visibleText(node),\n"
        + "  hidden: walk(node).filter((n) => hasClass(n, 'raw-id')).every(hiddenOf),\n"
        + "  spans: walk(node).filter((n) => hasClass(n, 'raw-id')).length,\n"
        + "  titles: walk(node).map((n) => (n.attrs && n.attrs.title) || '').join(' | '),\n"
        + "});\n"
        + "state.matrix.showRawIds = false;\n"
        + "const off = { obs: grab(observedByReadersCard(model, maps)), hist: grab(v3HistoryCard(model, maps)), res: grab(residualDecompositionCard(residuals, maps)) };\n"
        + "state.matrix.showRawIds = true;\n"
        + "const on = { obs: grab(observedByReadersCard(model, maps)), hist: grab(v3HistoryCard(model, maps)), res: grab(residualDecompositionCard(residuals, maps)) };\n"
        + "console.log(JSON.stringify({ off, on }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    for key in ("obs", "hist", "res"):
        assert out["off"][key]["spans"] >= 1, (key, out["off"][key])
        assert out["off"][key]["hidden"] is True, (key, out["off"][key])
        assert reader_id not in out["off"][key]["visible"], (key, out["off"][key]["visible"])
        assert "Refoss main panel L2" in out["off"][key]["visible"], (key, out["off"][key]["visible"])
        assert out["on"][key]["hidden"] is False, (key, out["on"][key])
        assert reader_id in out["on"][key]["visible"], (key, out["on"][key]["visible"])


def test_topology_hides_raw_ids_and_disambiguates_duplicate_plug_links() -> None:
    _require_node()
    res = _render_view("topology")
    visible = res["visible"]
    for raw in ("refoss_main_panel_l1", "refoss_main_panel_l2", "refoss_sub_panel_l1", "sensor.refoss_sub_panel_ct1_power", "parent: refoss_main_panel_l2"):
        assert raw not in visible, (raw, visible[:600])
    program = (
        _WALK_JS
        + _FETCH_STUB
        + "import { state } from './core.js';\n"
        + "import { renderTopology, hierarchyNodes, nodeKey } from './view-topology.js';\n"
        + "import { slots } from './slots.js';\n"
        + "import { topologyLearningBanner, topologyDiscoverSlot, discoverWindowSelect } from './view-discover.js';\n"
        + "Object.assign(slots, { topologyLearningBanner, topologyDiscoverSlot, discoverWindowSelect, runDiscovery: () => {}, reviewTopologyEdges: () => {} });\n"
        + f"globalThis.__api = {lit({**{f'/{k}': v for k, v in _api().items()}, '/topology/tree': _api()['topology_tree'], '/topology/v3': _api()['topology_v3']})};\n"
        + "const root0 = document.createElement('div');\n"
        + "const keys = []; const addKeys = (list) => { for (const n of list || []) { if ((n.children || []).length) keys.push(nodeKey(n)); addKeys(n.children); } }; addKeys(hierarchyNodes({}, __api['/topology/tree'])); state.tree.open = new Set(keys);\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "await renderTopology(root, new AbortController().signal);\n"
        + "const links = walk(root).filter((n) => n.tagName === 'a' && hasClass(n, 'hier-link'));\n"
        + "const linkTexts = links.map((n) => n.textContent);\n"
        + "const devLinks = linkTexts.filter((t) => t.startsWith('Plug') || t.startsWith('Soffit South'));\n"
        + "const hiddenSubs = walk(root).filter((n) => hasClass(n, 'hier-sub') && hiddenOf(n)).length;\n"
        + "const hiddenCh = walk(root).filter((n) => hasClass(n, 'ch-sub') && hiddenOf(n)).length;\n"
        + "state.matrix.showRawIds = true;\n"
        + "const rootOn = document.createElement('div');\n"
        + "await renderTopology(rootOn, new AbortController().signal);\n"
        + "const visibleOn = visibleText(rootOn);\n"
        + "console.log(JSON.stringify({ linkTexts, devLinks, hiddenSubs, hiddenCh, visibleOn }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    plug_links = [t for t in out["linkTexts"] if t.startswith("Plug")]
    assert len(plug_links) == 3, out["linkTexts"]
    assert len(set(plug_links)) == 3, plug_links
    assert all("(" in t and "…" in t for t in plug_links), plug_links
    assert out["hiddenSubs"] >= 1, out
    assert out["hiddenCh"] >= 1, out
    # With the toggle on the raw ids reappear, still without raw titles (the
    # pinned audit rule keeps topology titles human).
    assert "refoss_main_panel_l1" in out["visibleOn"], out["visibleOn"][:600]


# --------------------------------------------------------------------------- #
# 2. One shared estimate count builder across all view banners
# --------------------------------------------------------------------------- #


def test_estimate_counts_shared_builder_and_banners_agree(dev15: dict) -> None:
    _require_node()
    program = (
        "import { estimateCounts, statusBanner } from './reasons.js';\n"
        + f"const health = {lit(dev15['health'])};\n"
        + f"const snapshot = {lit(dev15['snapshot'])};\n"
        + "const live = estimateCounts(snapshot, health);\n"
        + "const noSnap = estimateCounts(null, { details: { topology: { configured: true, devices: 34 } } });\n"
        + "const absent = estimateCounts(null, { details: { topology: { configured: true } } });\n"
        + "const zero = estimateCounts({ device_estimates: [{ subject_id: 'a', point_w: null, status: 'unknown', identifiability: 'insufficient_evidence' }] }, { details: { topology: { configured: true, devices: 2 } } });\n"
        + "const one = estimateCounts({ device_estimates: [{ subject_id: 'a', point_w: 0.3, status: 'measured', identifiability: 'identifiable' }] }, { details: { topology: { configured: true, devices: 2 } } });\n"
        + "const bad = estimateCounts('junk', 'junk');\n"
        + "console.log(JSON.stringify({ live, noSnap, absent, zero, one, bad }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert out["live"] == {"loads": 38, "estimated": 1, "noun": "devices"}, out["live"]
    assert out["noSnap"] == {"loads": 34, "estimated": 0, "noun": "devices"}, out["noSnap"]
    assert out["absent"] == {"loads": None, "estimated": None, "noun": "loads"}, out["absent"]
    assert out["zero"] == {"loads": 2, "estimated": 0, "noun": "devices"}, out["zero"]
    assert out["one"] == {"loads": 2, "estimated": 1, "noun": "devices"}, out["one"]
    assert out["bad"] == {"loads": None, "estimated": None, "noun": "loads"}, out["bad"]

    expected = "1 of 38 devices estimated so far; learning has not accepted a sample yet."
    for view in ("overview", "devices", "topology", "matrix", "quality"):
        banner = _render_view(view)["banner"] or ""
        assert expected in banner, (view, banner)
        assert "0 of 38 devices" not in banner, (view, banner)


# --------------------------------------------------------------------------- #
# 3. Topology DEVICES hint uses the measurement-circuit noun
# --------------------------------------------------------------------------- #


def test_topology_devices_hint_uses_measurement_circuit_noun(dev15: dict) -> None:
    _require_node()
    program = (
        "import { topologySummary, topologyModel } from './view-topology.js';\n"
        + f"const tree = {lit(dev15['topology_tree'])};\n"
        + f"const model = topologyModel({{ v3: {lit(dev15['topology_v3'])}, endpoints: {lit(dev15['endpoints'])}, tree, health: {lit(dev15['health'])} }});\n"
        + "const live = topologySummary(model, tree).textContent;\n"
        + "const two = { stats: { panels: 1, circuits: 10, devices: 5, unplaced_devices: 2, unplaced_circuits: 10 } };\n"
        + "const m2 = topologyModel({ v3: null, endpoints: [], tree: two, health: null });\n"
        + "const split = topologySummary(m2, two).textContent;\n"
        + "const none = { stats: { panels: 1, circuits: 5, devices: 3, unplaced_devices: 0, unplaced_circuits: 0 } };\n"
        + "const m3 = topologyModel({ v3: null, endpoints: [], tree: none, health: null });\n"
        + "const clean = topologySummary(m3, none).textContent;\n"
        + "const m4 = topologyModel({ v3: null, endpoints: [], tree: null, health: null });\n"
        + "const absent = topologySummary(m4, null).textContent;\n"
        + "console.log(JSON.stringify({ live, split, clean, absent }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert "0 devices / 15 measurements unplaced" not in out["live"], out["live"]
    assert "20 / 38 placed on circuits" in out["live"], out["live"]
    assert "15 measurement circuits unplaced" in out["live"], out["live"]
    assert "0 devices" not in out["live"], out["live"]
    assert "2 devices / 10 measurement circuits unplaced" in out["split"], out["split"]
    assert "unplaced" not in out["clean"] and "each placed once" in out["clean"], out["clean"]
    assert "each placed once" in out["absent"], out["absent"]


# --------------------------------------------------------------------------- #
# 4. Matrix stale one-liner and cell-vs-drill reconciliation
# --------------------------------------------------------------------------- #


def test_matrix_stale_one_liner_and_cell_vs_drill_sentence(dev15: dict) -> None:
    _require_node()
    cell = next(c for c in dev15["matrix"]["cells"] if c["row_id"] == PLUG_ID)
    no_est_cell = next(c for c in dev15["matrix"]["cells"] if c["row_id"] != PLUG_ID and c.get("row_kind") == "device")
    program = (
        _WALK_JS
        + _FETCH_STUB
        + "import { state } from './core.js';\n"
        + "import { matrixCellDrill } from './matrix-drill.js';\n"
        + "import { matrixCompactCell } from './matrix-cell.js';\n"
        + "import { renderMatrix } from './view-matrix.js';\n"
        + f"globalThis.__api = {lit({k: v for k, v in {f'/{n}': _load(n) for n in ('health','status','snapshot','devices','matrix','endpoints')}.items()})};\n"
        + "state.matrix.showRawIds = false;\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "await renderMatrix(root, new AbortController().signal);\n"
        + "const note = walk(root).find((n) => hasClass(n, 'matrix-stale-note'));\n"
        + "const links = note ? walk(note).filter((n) => n.tagName === 'a').map((a) => ({ href: a.attrs.href, text: a.textContent })) : [];\n"
        + f"const cell = {lit(cell)};\n"
        + f"const noEst = {lit(no_est_cell)};\n"
        + f"const payload = {lit(dev15['matrix'])};\n"
        + f"const snap = {lit(dev15['snapshot'])};\n"
        + "const noEstDrill = matrixCellDrill(noEst, payload, { devices: [], snapshot: null }).textContent;\n"
        + "const plugDrill = matrixCellDrill(cell, payload, { devices: [], snapshot: snap }).textContent;\n"
        + "const compactTip = (() => { const n = matrixCompactCell(cell); return (n.attrs && n.attrs.title) || ''; })();\n"
        + "console.log(JSON.stringify({ note: note ? note.textContent : null, links, noEstDrill, plugDrill, compactTip }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    note = out["note"] or ""
    assert note, out
    assert "Older version" in note and "stale" in note.lower(), note
    assert "reader" in note.lower() and ("out of date" in note.lower() or "not reported" in note.lower() or "older" in note.lower()), note
    assert any(link["href"] == "#/help" for link in out["links"]), out["links"]
    no_est_text = out["noEstDrill"]
    assert "reader-level" in no_est_text.lower() and "device-level" in no_est_text.lower(), no_est_text[:1200]
    assert "Not yet estimated — cell evidence only" in no_est_text
    plug_text = out["plugDrill"]
    assert "reader-level" in plug_text.lower() and "device-level" in plug_text.lower(), plug_text[:1200]
    assert "Not yet estimated — cell evidence only" not in plug_text, plug_text[:800]
    assert "reader" in out["compactTip"].lower(), out["compactTip"]


# --------------------------------------------------------------------------- #
# 5. Plug card: score component named apart from the grading
# --------------------------------------------------------------------------- #


def test_plug_detail_names_identifiability_score_distinct_from_grade(dev15: dict) -> None:
    _require_node()
    program = (
        _WALK_JS
        + "import { deviceSourceCard, v3DeviceEstimateCard } from './view-devices.js';\n"
        + "const model = { has_estimate: true, status: 'measured', identifiability: 'identifiable', point_w: 0.0, bounds: { lower_w: 0, upper_w: 0, basis: 'posterior' }, group_id: null, provisional: false };\n"
        + "const result = { v3: true, source: 'direct_measured', method: 'direct_reading', status: 'measured', identifiability: 'identifiable', confidence: { measurement_quality: 1.0, identifiability: 0.0, freshness: 0.99 } };\n"
        + "const source = deviceSourceCard(result, model);\n"
        + "const grade = v3DeviceEstimateCard(model);\n"
        + "const dts = (root) => walk(root).filter((n) => n.tagName === 'dt').map((n) => n.textContent);\n"
        + "console.log(JSON.stringify({ sourceLabels: dts(source), gradeLabels: dts(grade), sourceText: source.textContent, gradeText: grade.textContent }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert "Identifiability score" in out["sourceLabels"], out["sourceLabels"]
    assert "Identifiability" not in out["sourceLabels"], out["sourceLabels"]
    assert "Identifiability" in out["gradeLabels"], out["gradeLabels"]
    assert "Identifiable" in out["gradeText"], out["gradeText"]
    assert "Identifiability score" in out["sourceText"] and "0%" in out["sourceText"], out["sourceText"]
    assert "Identifiability" in out["sourceText"], out["sourceText"]
    assert "categorical identifiability grade" in out["sourceText"], out["sourceText"]


# --------------------------------------------------------------------------- #
# 6. Clickable column headers are named buttons
# --------------------------------------------------------------------------- #


def test_clickable_matrix_reader_headers_are_accessible_buttons() -> None:
    _require_node()
    columns = [{
        "node_id": "root", "level": "L0", "label": "Home", "kind": "domain",
        "reader_id": None, "annotations": [],
        "children": [{
            "node_id": "r1", "level": "L4", "label": "Refoss main panel L1", "kind": "reader",
            "reader_id": "refoss_main_panel_l1", "annotations": [], "children": [],
        }, {
            "node_id": "r2", "level": "L4", "label": "Plug 2b1a8126", "kind": "reader",
            "reader_id": "plug_2b1a8126a74b6d8e4baab1d4ac93c8bf", "annotations": [], "children": [],
        }],
    }]
    program = (
        _WALK_JS
        + "import { matrixHeaderRowEls } from './matrix-cell.js';\n"
        + f"const columns = {lit(columns)};\n"
        + "const rowsClick = matrixHeaderRowEls(columns, [], () => {}, false);\n"
        + "const rowsPlain = matrixHeaderRowEls(columns, []);\n"
        + "const ths = (rows) => rows.flatMap((tr) => (tr.children || []).filter((n) => n.tagName === 'th'));\n"
        + "const info = (rows) => ths(rows).map((th) => ({ role: th.attrs.role || null, aria: th.attrs['aria-label'] || null, tab: th.attrs.tabindex || null, cls: th.className, label: (th.children || []).find((c) => hasClass(c, 'matrix-hdr-label'))?.textContent || '' }));\n"
        + "console.log(JSON.stringify({ click: info(rowsClick), plain: info(rowsPlain) }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    readers = [h for h in out["click"] if h["cls"].find("matrix-hdr-clickable") >= 0]
    others = [h for h in out["click"] if "matrix-hdr-clickable" not in h["cls"]]
    assert len(readers) == 2, out["click"]
    for h in readers:
        assert h["role"] == "button", h
        assert h["aria"] and "Reader column" in h["aria"] and h["label"] in h["aria"], h
        assert h["tab"] == "0", h
    for h in others:
        assert h["role"] is None and h["aria"] is None, h
    for h in out["plain"]:
        assert h["role"] is None and h["aria"] is None, h
    assert any(h["aria"].startswith("Reader column: Plug") for h in readers), readers
    css = (UI_DIR / "matrix.css").read_text(encoding="utf-8")
    assert "th.matrix-hdr-clickable" in css and "height: 44px" in css, css[:200]


# --------------------------------------------------------------------------- #
# 7. Remaining detail/drill jargon removed
# --------------------------------------------------------------------------- #


def test_detail_and_drill_jargon_is_plain_words(dev15: dict) -> None:
    _require_node()
    cell = next(c for c in dev15["matrix"]["cells"] if c["row_id"] == PLUG_ID)
    program = (
        _FETCH_STUB
        + "import { deviceSourceCard, v3DeviceEstimateCard } from './view-devices.js';\n"
        + "import { matrixCellDrill, matrixSourceLedgerCard, matrixIdentifiabilityCard } from './matrix-drill.js';\n"
        + f"const payload = {lit(dev15['matrix'])};\n"
        + f"const cell = {lit(cell)};\n"
        + f"const devices = {lit(dev15['devices'])};\n"
        + f"const snapshot = {lit(dev15['snapshot'])};\n"
        + "const model = { has_estimate: true, status: 'measured', identifiability: 'identifiable', point_w: 0.0, bounds: { lower_w: 0, upper_w: 0 }, provisional: false };\n"
        + "const result = { v3: true, source: 'direct_measured', method: 'direct_reading', status: 'measured', identifiability: 'identifiable', confidence: { identifiability: 0.0 } };\n"
        + "const estimate = v3DeviceEstimateCard(model).textContent;\n"
        + "const source = deviceSourceCard(result, model).textContent;\n"
        + "const drill = matrixCellDrill(cell, payload, { devices: [], snapshot: null }).textContent;\n"
        + "const ledger = matrixSourceLedgerCard(devices, snapshot, payload).textContent;\n"
        + "const ident = matrixIdentifiabilityCard(devices, snapshot).textContent;\n"
        + "console.log(JSON.stringify({ estimate, source, drill, ledger, ident }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert "Estimate format v3" not in out["estimate"], out["estimate"]
    # dev.34 J5: plain footnote still names the engine as the source.
    assert "come from the engine’s latest reading for this load" in out["estimate"], out["estimate"]
    assert "latest estimate for this load" not in out["estimate"], out["estimate"]
    assert "Observability" not in out["source"], out["source"]
    assert "Observability" not in out["drill"], out["drill"][:800]
    assert "Internal process" not in out["ledger"] and "source ledger" in out["ledger"].lower(), out["ledger"][:300]
    assert "Internal process" not in out["ident"], out["ident"][:300]
    assert "identifiability" in out["ident"].lower(), out["ident"][:300]

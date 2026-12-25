"""Panel regressions on the real dev.13 v3 payloads (2026-12-25 live review).

The fixtures under ``tests/fixtures/v3_live_2026-12-25/`` are trimmed copies of
the API payloads captured from the live dev.13 engine during the second UI
review.  Every test runs the real shipped ES modules under node against those
payload shapes.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.unit.panel_harness import EVENT_DOM_SHIM, lit, node_path, run_esm

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURE_DIR = REPO_ROOT / "tests" / "fixtures" / "v3_live_2026-12-25"


def _load(name: str):
    return json.loads((FIXTURE_DIR / f"{name}.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def live13() -> dict:
    names = (
        "health", "status", "snapshot", "devices", "matrix", "endpoints",
        "residuals", "quality", "diagnostics", "topology_tree", "topology_v3",
        "topology_versions",
    )
    return {name: _load(name) for name in names}


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


_FETCH = r"""
const __requests = [];
globalThis.__api = globalThis.__api || {};
globalThis.fetch = async (url, init) => {
  const method = (init && init.method) || 'GET';
  const path = String(url).replace(/^.*\/api\/v1/, '');
  __requests.push([method, path]);
  const key = path.split('?')[0];
  if (method === 'GET' && key in globalThis.__api) {
    const code = (globalThis.__http_status || {})[key] || 200;
    return { ok: code < 400, status: code, text: async () => JSON.stringify(globalThis.__api[key]) };
  }
  return { ok: false, status: 404, text: async () => '{"error":"not_found","detail":"Not Found","retryable":false}' };
};
Node.prototype.scrollIntoView = function () {};
Node.prototype.focus = function () {};
Node.prototype.querySelectorAll = function () { return []; };
"""


def _overview_program() -> str:
    return (
        _FETCH
        + "import { slots } from './slots.js';\n"
        + "import { residualDecompositionCard } from './view-devices.js';\n"
        + "slots.residualDecompositionCard = residualDecompositionCard;\n"
        + "import { renderOverview } from './view-overview.js';\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "await renderOverview(root, new AbortController().signal);\n"
        + "const walk = (n, out = []) => { out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };\n"
        + "const cardByTitle = (title) => walk(root).find((n) => {\n"
        + "  if (!String(n.className || '').split(' ').includes('card')) return false;\n"
        + "  const head = (n.children || []).find((c) => c.className === 'card-head');\n"
        + "  return head && (head.children || []).some((c) => c.textContent === title);\n"
        + "});\n"
        + "const stats = walk(root).filter((n) => String(n.className || '').split(' ').includes('stat')).map((c) => {\n"
        + "  const kids = c.children || [];\n"
        + "  const label = (kids.find((n) => n.className === 'stat-label') || {}).textContent || '';\n"
        + "  const val = kids.find((n) => n.className === 'stat-value') || { children: [] };\n"
        + "  const hint = (kids.find((n) => n.className === 'stat-hint') || {}).textContent || '';\n"
        + "  return { label, value: val.textContent, hint };\n"
        + "});\n"
        + "console.log(JSON.stringify({\n"
        + "  text: root.textContent,\n"
        + "  stats,\n"
        + "  matrix: (cardByTitle('Matrix summary') || {}).textContent || '',\n"
        + "  reconcile: (cardByTitle('Reconciliation') || {}).textContent || '',\n"
        + "  requests: __requests,\n"
        + "}));\n"
    )


def test_overview_matrix_summary_matches_reconciliation_and_explains_zero_accounted(live13: dict) -> None:
    """dev.13: Matrix summary said Identified — while Reconciliation said 0.30 W."""
    _require_node()
    api = {
        "/health": live13["health"],
        "/status": live13["status"],
        "/snapshot": live13["snapshot"],
        "/devices": live13["devices"],
        "/matrix": live13["matrix"],
        "/endpoints": live13["endpoints"],
        "/residuals": live13["residuals"],
        "/quality": live13["quality"],
        "/diagnostics": live13["diagnostics"],
    }
    program = _overview_program().replace(
        "globalThis.__api = globalThis.__api || {};",
        f"globalThis.__api = {lit(api)};",
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    matrix = out["matrix"]
    reconcile = out["reconcile"]
    # Same figures and labels on both cards: Identified 0.30 W, residual 2,085 W.
    assert "Identified" in matrix and "0.30 W" in matrix, matrix
    assert "Identified —" not in matrix, matrix
    assert "Measured residual" in matrix and "2,085 W" in matrix, matrix
    assert "0.30 W" in reconcile and "Identified" in reconcile, reconcile
    assert "Unknown loads" in matrix and "not yet known — no unknown-load model" in matrix, matrix
    assert "not yet known — no unknown-load model" in reconcile, reconcile

    stats = {s["label"]: s for s in out["stats"]}
    assert stats["Accounted for"]["value"] != "0%", stats["Accounted for"]
    assert stats["Accounted for"]["value"] == "<1%", stats["Accounted for"]
    assert "main power" in stats["Accounted for"]["hint"].lower(), stats["Accounted for"]
    # Snapshot quality is reader freshness, not explained power.
    qhint = stats["Snapshot quality"]["hint"].lower()
    assert "freshness" in qhint or "reading quality" in qhint, stats["Snapshot quality"]
    assert "explained" in qhint or "attributed" in qhint, stats["Snapshot quality"]
    # The first-run banner states the honest whole-home state, not just "samples".
    text = out["text"]
    banner = text.split("Main power")[0]
    assert "Still learning" in banner, banner[-600:]
    assert "1 of 34 devices measured" in banner, banner[-600:]
    assert "14 more" not in banner
    # Accounted / quality explanation is right beside the stats.
    assert "reader freshness" in banner.lower() or "reading quality" in banner.lower() or "freshness" in qhint


def test_topology_dev13_plain_error_version_fallback_and_labels(live13: dict) -> None:
    """dev.13: Topology leaked the pydantic error and showed a placeholder version row."""
    _require_node()
    api = {
        "/topology/v3": live13["topology_v3"],
        "/topology/versions": live13["topology_versions"],
        "/endpoints": live13["endpoints"],
        "/topology/tree": live13["topology_tree"],
        "/status": live13["status"],
        "/health": live13["health"],
    }
    program = (
        _FETCH
        + "import { renderTopology } from './view-topology.js';\n"
        + "import { slots } from './slots.js';\n"
        + "import { topologyLearningBanner, topologyDiscoverSlot, discoverWindowSelect } from './view-discover.js';\n"
        + "Object.assign(slots, { topologyLearningBanner, topologyDiscoverSlot, discoverWindowSelect, runDiscovery: () => {}, reviewTopologyEdges: () => {} });\n"
        + f"globalThis.__api = {lit(api)};\n"
        + "globalThis.__http_status = { '/topology/v3': 400 };\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "await renderTopology(root, new AbortController().signal);\n"
        + "const walk = (n, out = []) => { out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };\n"
        + "const nodes = walk(root);\n"
        + "const hasClass = (n, cls) => String(n.className || '').split(/\\s+/).includes(cls);\n"
        + "const details = nodes.filter((n) => n.tagName === 'details' && hasClass(n, 'error-detail')).map((d) => ({\n"
        + "  open: d.attrs && d.attrs.open !== undefined,\n"
        + "  summary: ((d.children || []).find((c) => c.tagName === 'summary') || {}).textContent || '',\n"
        + "  body: ((d.children || []).filter((c) => c.tagName !== 'summary')[0] || {}).textContent || '',\n"
        + "}));\n"
        + "const chNames = nodes.filter((n) => hasClass(n, 'ch-name')).map((n) => n.textContent);\n"
        + "const versionCard = nodes.find((n) => hasClass(n, 'card') && String(n.textContent).startsWith('Version history'));\n"
        + "const stats = nodes.filter((n) => hasClass(n, 'stat')).map((c) => c.textContent);\n"
        + "console.log(JSON.stringify({\n"
        + "  text: root.textContent,\n"
        + "  details,\n"
        + "  chNames,\n"
        + "  version: versionCard ? versionCard.textContent : null,\n"
        + "  stats,\n"
        + "  requests: __requests,\n"
        + "}));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    text = out["text"]
    # Raw programmer error is gone from the visible page; one sanitised detail
    # line lives behind a closed disclosure without a URL.
    assert "https://" not in text and "errors.pydantic.dev" not in text, text[:4000]
    assert "getaddrinfo" not in text
    assert "1 validation error" not in text
    assert "RETIRED edge" not in text
    assert len(out["details"]) == 1, out["details"]
    detail = out["details"][0]
    assert detail["open"] is False, detail
    assert "Technical details" in detail["summary"], detail
    assert "http" not in detail["body"] and "pydantic" not in detail["body"].lower(), detail
    assert len(detail["body"]) <= 300, detail
    assert "must carry a valid_until" in detail["body"] or "TopologyEdgeV3" in detail["body"], detail
    # Plain words on the card itself.
    assert "Topology edges" in text
    assert "still usable" in text.lower(), text[-1500:]
    assert "bad_request" not in text.split("Technical details")[0]

    # Status matches Overview: structural, never Candidate or still-learning.
    stats = " | ".join(out["stats"])
    assert "Structural" in stats, out["stats"]
    assert "Candidate" not in stats, out["stats"]
    assert "topo-315" in stats, out["stats"]
    assert "topology is still being learned" not in text.lower()
    # Version history fetched /topology/versions only because v3 failed, and
    # renders the active record instead of a placeholder row.
    paths = [p for _, p in out["requests"]]
    assert paths.count("/topology/versions") == 1, paths
    assert all(m == "GET" for m, _ in out["requests"])
    assert out["version"] is not None
    version = out["version"]
    assert "topo-315" in version, version
    assert "Active" in version, version
    assert "15" in version, version
    assert "— —" not in version and "—\n—" not in version, version
    # Endpoint rows lead with human names synthesised from the endpoint ids
    # when /topology/v3 labels are unavailable; raw ids stay secondary.
    names = out["chNames"]
    assert "Refoss main panel L1" in names, names[:20]
    assert "Refoss sub panel L2" in names, names[:20]
    assert "kitchen plug" in names, names[:20]
    assert "Vec 2 L1" in names, names[:20]
    assert all(n not in ("l1", "l2") for n in names), names[:20]


def test_topology_version_history_is_bounded_with_active_first(live13: dict) -> None:
    """dev.13: 315 topology versions must not make Topology a 23,000-px page."""
    _require_node()
    program = (
        "import { versionHistoryCard } from './view-devices.js';\n"
        + f"const versions = {lit(live13['topology_versions'])};\n"
        + "const cardEl = versionHistoryCard(null, null, versions);\n"
        + "const walk = (n, out = []) => { out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };\n"
        + "const nodes = walk(cardEl);\n"
        + "const details = nodes.filter((n) => n.tagName === 'details');\n"
        + "const inDetails = new Set();\n"
        + "const mark = (n) => { for (const c of n.children || []) { inDetails.add(c); mark(c); } };\n"
        + "details.forEach(mark);\n"
        + "const directRows = nodes.filter((n) => n.tagName === 'tr' && !inDetails.has(n));\n"
        + "const closed = details.filter((d) => !(d.attrs && d.attrs.open));\n"
        + "console.log(JSON.stringify({\n"
        + "  headerRows: directRows.filter((r) => (r.children || []).some((c) => c.tagName === 'th')).length,\n"
        + "  directRows: directRows.length,\n"
        + "  text: cardEl.textContent.slice(0, 900),\n"
        + "  details: closed.length,\n"
        + "  detailsText: closed.map((d) => d.textContent.slice(0, 60)),\n"
        + "}));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    # Active version is first and visible without opening anything.
    assert "topo-315" in out["text"]
    assert "Active" in out["text"]
    # At most a bounded page of rows is rendered directly; the rest is closed.
    assert out["directRows"] <= 12, out
    assert out["details"] >= 1, out
    assert "older version" in " ".join(out["detailsText"]).lower(), out["detailsText"]


def test_device_detail_makes_no_404_requests_for_plug_or_soffit_east(live13: dict) -> None:
    """P1-5: device detail derives from /devices and never probes missing routes.

    On the live dev.13 engine /devices/{id} answers 404 for the Soffit East
    topology load and /models/{id} answers 404 for every load (80 of 80 in
    the capture).  The detail must read the estimate from /devices, the model
    hub only when the estimate publishes a model_version_id, and the real
    detail routes (/devices/{id}/records, /matrix/rows/{id}, /endpoints).
    """
    _require_node()
    api = {
        "/devices": live13["devices"],
        "/matrix": live13["matrix"],
        "/endpoints": live13["endpoints"],
        "/health": live13["health"],
        "/status": live13["status"],
    }
    # Every /devices/{id} without /records is a 404 on the live engine; so is
    # every /models/{id}.  Only the routes the fixture answers 200 are served.
    device_ids = [
        "pd_from_ha_2b1a8126a74b6d8e4baab1d4ac93c8bf",
        "dev_auto_exterior_soffit_east",
        "dev_auto_soffit_south",
    ]
    for d in device_ids:
        api[f"/devices/{d}/records"] = []
        row = next((r for r in live13["matrix"]["rows"] if r.get("row_id") == d), None)
        api[f"/matrix/rows/{d}"] = row if row is not None else []
    program = (
        _FETCH
        + "import { state } from './core.js';\n"
        + "import { renderDevice } from './view-devices.js';\n"
        + f"globalThis.__api = {lit(api)};\n"
        + "const run = async (id) => {\n"
        + "  __requests.length = 0;\n"
        + "  state.deviceId = id;\n"
        + "  const root = document.createElement('div');\n"
        + "  await renderDevice(root, new AbortController().signal);\n"
        + "  return { text: root.textContent, requests: __requests.map(([, p]) => p) };\n"
        + "};\n"
        + f"const plug = await run({lit(device_ids[0])});\n"
        + f"const east = await run({lit(device_ids[1])});\n"
        + f"const south = await run({lit(device_ids[2])});\n"
        + "console.log(JSON.stringify({ plug, east, south }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    plug = out["plug"]
    assert "0.3" in plug["text"], plug["text"][:600]
    assert "Measured" in plug["text"]
    assert "Plug" in plug["text"]
    for name, res in (("plug", plug), ("east", out["east"]), ("south", out["south"])):
        paths = res["requests"]
        assert any(p == "/devices" for p in paths), (name, paths)
        bad = [
            p for p in paths
            if (p.startswith("/devices/") and not p.endswith("/records"))
            or p.startswith("/models/")
        ]
        assert bad == [], (name, paths)
    # Soffit East still renders its honest no-estimate explanation.
    assert "No estimate yet for this device" in out["east"]["text"]
    assert "Soffit East" in out["east"]["text"]
    # The real detail endpoints still load.
    assert f"/devices/{device_ids[1]}/records" in out["east"]["requests"]
    assert f"/matrix/rows/{device_ids[1]}" in out["east"]["requests"]


def test_devices_cards_dev13_carry_matrix_facts_and_never_say_no_learned_model(live13: dict) -> None:
    """P1-6: device cards show the published facts instead of "No learned model".

    The live Plug is directly measured (0.30 W, identifiable, posterior bounds
    0.30-0.30, mapping confirmed, one reader) so its card must read as measured
    and carry a real evidence tier, never the "Unknown" tier a null
    confidence_tier produced.  A model-less unknown card reports its
    identifiability / bounds / mapping status / readers / update time; the
    blanket "No learned model" footer is gone everywhere.
    """
    _require_node()
    api = {
        "/devices": live13["devices"],
        "/matrix": live13["matrix"],
        "/endpoints": live13["endpoints"],
    }
    program = (
        _FETCH
        + "import { deviceEntries } from './labels.js';\n"
        + "import { deviceCard, renderDevices } from './view-devices.js';\n"
        + f"globalThis.__api = {lit(api)};\n"
        + "const entries = deviceEntries(globalThis.__api['/devices'], globalThis.__api['/matrix'], globalThis.__api['/endpoints']);\n"
        + "const plug = entries.find((e) => e.id === 'pd_from_ha_2b1a8126a74b6d8e4baab1d4ac93c8bf');\n"
        + "const east = entries.find((e) => e.id === 'dev_auto_exterior_soffit_east');\n"
        + "const nocell = entries.find((e) => e.id === 'dev_auto_basement_bathroom_basement_bathroom_toilet_pot_lights');\n"
        + "const walk = (n, out = []) => { out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };\n"
        + "const card = (e) => deviceCard(e);\n"
        + "const tiers = (node) => walk(node).filter((n) => String(n.className || '').split(' ').includes('tier')).map((n) => n.textContent);\n"
        + "console.log(JSON.stringify({\n"
        + "  plug: { text: card(plug).textContent, tiers: tiers(card(plug)), tier: plug.confidence_tier, bounds: plug.bounds, readers: plug.reader_labels, cell_status: plug.cell_status, mapping: plug.mapping_status },\n"
        + "  east: { text: card(east).textContent, tiers: tiers(card(east)), readers: east.reader_labels },\n"
        + "  nocell: { text: card(nocell).textContent, tiers: tiers(card(nocell)) },\n"
        + "}));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    plug = out["plug"]
    assert "0.3" in plug["text"], plug
    assert "Direct measured" in plug["text"], plug
    assert "Confirmed" in plug["text"], plug
    assert "Reader Plug" in plug["text"], plug
    assert "Bounds 0.30 W" in plug["text"], plug
    assert plug["tier"] == "tier_3_measured", plug
    assert any("Measured" in t for t in plug["tiers"]), plug["tiers"]
    assert "Unknown" not in plug["text"], plug
    assert "No learned model" not in plug["text"], plug

    east = out["east"]
    assert "Insufficient Evidence" in east["text"], east
    assert "0.00 W" in east["text"] and "upper bound unknown" in east["text"], east
    assert "Confirmed" in east["text"], east
    assert "Refoss main panel L2" in east["text"], east
    assert "No learned model" not in east["text"], east
    # An unknown card does not wear a bogus evidence tier.
    assert east["tiers"] == [], east["tiers"]

    nocell = out["nocell"]
    assert "No matrix cell for this load yet" in nocell["text"], nocell
    assert "No learned model" not in nocell["text"], nocell
    assert nocell["tiers"] == [], nocell["tiers"]

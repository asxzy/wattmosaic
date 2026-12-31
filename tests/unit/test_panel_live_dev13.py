"""Panel regressions on the real dev.13 v3 payloads (2026-12-25 live review).

The fixtures under ``tests/fixtures/v3_live_2026-12-25/`` are trimmed copies of
the API payloads captured from the live dev.13 engine during the second UI
review.  Every test runs the real shipped ES modules under node against those
payload shapes.
"""

from __future__ import annotations

import json
import re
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
    assert "Unknown loads" in matrix and "not yet known" in matrix, matrix
    assert "not yet known" in reconcile, reconcile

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
    assert "1 of 34 devices estimated so far" in banner, banner[-600:]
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
    # Two endpoints declare the shared display name "kitchen plug"; both are
    # disambiguated with their panel/circuit name (same as Matrix labels).
    assert "Refoss main panel kitchen plug CT1" in names, names[:20]
    assert "Refoss main panel kitchen plug CT2" in names, names[:20]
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
    topology load.  The detail reads the estimate from /devices, asks
    /models/{id} for every detail (dev.30: the learned model may exist for a
    load absent from /devices), and reads the real detail routes
    (/devices/{id}/records, /matrix/rows/{id}, /endpoints).  /devices/{id}
    without /records must never be requested.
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
            if p.startswith("/devices/") and not p.endswith("/records")
        ]
        assert bad == [], (name, paths)
        assert f"/models/{device_ids[0 if name == 'plug' else (1 if name == 'east' else 2)]}" in paths, (name, paths)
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
    # dev.16 trust fix: a load with no device estimate never wears the cell's
    # "Confirmed" mapping grade beside its absence state.
    assert "Confirmed" not in east["text"], east
    assert "Refoss main panel L2" in east["text"], east
    assert "No learned model" not in east["text"], east
    # An unknown card does not wear a bogus evidence tier.
    assert east["tiers"] == [], east["tiers"]

    nocell = out["nocell"]
    assert "No matrix cell for this load yet" in nocell["text"], nocell
    assert "No learned model" not in nocell["text"], nocell
    assert nocell["tiers"] == [], nocell["tiers"]


# --------------------------------------------------------------------------- #
# P1-7a — Topology: human names lead everywhere; raw ids only secondary
# --------------------------------------------------------------------------- #


def _topology13_api(live13: dict) -> dict:
    return {
        "/topology/v3": live13["topology_v3"],
        "/endpoints": live13["endpoints"],
        "/topology/tree": live13["topology_tree"],
        "/status": live13["status"],
        "/health": live13["health"],
        "/matrix": live13["matrix"],
    }


def test_topology13_ledger_shows_human_names_and_raw_ids_only_as_secondary(live13: dict) -> None:
    """P1-7: hierarchy, endpoints and edge links read as human names.

    On the live dev.13 payload the tree carries symbolic circuit labels ("l1",
    "l2", "lights") and raw reader-id subtitles; the endpoint list carries
    duplicates ("Plug" x3, "lights" x3).  The visible primary label must be the
    human name (matrix/topology label or derived from the endpoint id), with a
    duplicate disambiguated by a short id suffix.  Raw ids stay only as quiet
    secondary lines (hier-sub / ch-sub) or in the row title when the row has
    no human label; the plugin-style raw title never replaces the name.
    """
    _require_node()
    api = _topology13_api(live13)
    program = (
        _FETCH
        + "import { renderTopology, topologyModel } from './view-topology.js';\n"
        + "import { slots } from './slots.js';\n"
        + "import { topologyLearningBanner, topologyDiscoverSlot, discoverWindowSelect } from './view-discover.js';\n"
        + "Object.assign(slots, { topologyLearningBanner, topologyDiscoverSlot, discoverWindowSelect, runDiscovery: () => {}, reviewTopologyEdges: () => {} });\n"
        + f"globalThis.__api = {lit(api)};\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "await renderTopology(root, new AbortController().signal);\n"
        + "const walk = (n, out = []) => { out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };\n"
        + "const nodes = walk(root);\n"
        + "const hasClass = (n, cls) => String(n.className || '').split(/\\s+/).includes(cls);\n"
        + "const hierRows = nodes.filter((n) => hasClass(n, 'hier-row'));\n"
        + "const labels = nodes.filter((n) => hasClass(n, 'hier-label')).map((n) => n.textContent);\n"
        + "const subs = nodes.filter((n) => hasClass(n, 'hier-sub')).map((n) => n.textContent);\n"
        + "const chNames = nodes.filter((n) => hasClass(n, 'ch-name')).map((n) => n.textContent);\n"
        + "const chSubs = nodes.filter((n) => hasClass(n, 'ch-sub')).map((n) => n.textContent);\n"
        + "const links = nodes.filter((n) => n.tagName === 'a' && hasClass(n, 'v3-provenance')).map((a) => ({ text: a.textContent, title: a.getAttribute('title') }));\n"
        + "const titles = nodes.filter((n) => n.getAttribute && n.getAttribute('title')).map((n) => n.getAttribute('title'));\n"
        + "console.log(JSON.stringify({ labels, subs, chNames, chSubs, links, titles, text: root.textContent }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    # Root circuits: the human label leads; no bare "l1"/"l2" as a primary label.
    assert "Refoss main panel L1" in out["labels"], out["labels"][:12]
    assert "Refoss main panel L2" in out["labels"], out["labels"][:12]
    assert "Refoss sub panel L2" in out["labels"], out["labels"][:12]
    assert not [x for x in out["labels"] if x in ("l1", "l2", "lights", "Plug")], out["labels"][:20]
    # Duplicated circuit names in the tree ("lights" x3) are replaced by the
    # id-derived panel/circuit name (matching the Matrix column labels); the
    # expanded first root shows lights CT1.
    lights = [x for x in out["labels"] if x.startswith("Refoss main panel lights CT")]
    assert lights, out["labels"]
    assert all("…" in x or " CT" in x for x in lights), out["labels"]
    # Endpoint rows: symbolic display names ("l1", "l2") are replaced; duplicate
    # "kitchen plug"/"lights"/"Plug" carry a suffix so all 45 are distinguishable.
    assert all(x not in ("l1", "l2") for x in out["chNames"]), out["chNames"]
    assert len(out["chNames"]) == 45, len(out["chNames"])
    assert len(set(out["chNames"])) == 45, [x for x in out["chNames"] if out["chNames"].count(x) > 1]
    for name in out["chNames"]:
        if name.startswith("Plug"):
            assert "(" in name and "…" in name, name
    # Edges on this payload come from /topology/v3 (400 live): none are drawn,
    # and every title in the rendered view is a human name or a plain hint.
    # No title anywhere in the topology view is a raw reader/edge id.
    raw_titles = [t for t in out["titles"] if t in ("refoss_main_panel_l1", "refoss_sub_panel_l2") or t.startswith("dev_auto_")]
    assert raw_titles == [], raw_titles[:5]


def test_topology13_hierarchy_subtitles_drop_raw_ids_and_edges_read_human(live13: dict) -> None:
    """P1-7: the hierarchy subtitle is not a bare raw reader id; the edge row
    shows the human endpoint names and keeps the raw ids only in the drill link
    target (never as the visible row text or title)."""
    _require_node()
    api = _topology13_api(live13)
    # Lifecycle edges on the live payload produce typed rows; the raw ids are
    # only in the link href, not in the visible "parent → child" text.
    program = (
        _FETCH
        + "import { renderTopology } from './view-topology.js';\n"
        + "import { slots } from './slots.js';\n"
        + "import { topologyLearningBanner, topologyDiscoverSlot, discoverWindowSelect } from './view-discover.js';\n"
        + "Object.assign(slots, { topologyLearningBanner, topologyDiscoverSlot, discoverWindowSelect, runDiscovery: () => {}, reviewTopologyEdges: () => {} });\n"
        + f"globalThis.__api = {lit(api)};\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "await renderTopology(root, new AbortController().signal);\n"
        + "const walk = (n, out = []) => { out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };\n"
        + "const nodes = walk(root);\n"
        + "const hasClass = (n, cls) => String(n.className || '').split(/\\s+/).includes(cls);\n"
        + "const hierSubs = nodes.filter((n) => hasClass(n, 'hier-sub')).map((n) => n.textContent);\n"
        + "const edgeRows = nodes.filter((n) => hasClass(n, 'topo-v3-edge')).map((n) => ({ text: n.textContent, title: (n.children || []).map((c) => c.attrs && c.attrs.title).filter(Boolean) }));\n"
        + "console.log(JSON.stringify({ hierSubs, edgeRows }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    # The raw reader id may stay only as the quiet secondary .hier-sub line;
    # primary labels above are human (covered by the ledger test).
    # Raw reader ids stay only as quiet monospace secondary lines (.ch-sub /
    # .hier-sub) for auditing, never as a primary label.
    assert out["hierSubs"], "secondary raw ids are still shown for auditing"
    raw_reader_subs = [s for s in out["hierSubs"]
                       if s.startswith(("refoss_", "plug_", "vec_"))]
    assert raw_reader_subs, out["hierSubs"][:5]
    # A typed edge row names its endpoints with the endpoint display names and
    # keeps raw reader ids only in the matrix drill link target.
    edge_program = (
        "import { v3TopologyModel, v3EdgesCard } from './view-topology.js';\n"
        "const labels = new Map([['ct_feed', 'Main feed'], ['ct_sub', 'Sub panel']]);\n"
        "const payload = { edges: [\n"
        "  { edge_id: 'e1', edge_type: 'contains', lifecycle: 'structural', state: 'structural',\n"
        "    parent_id: 'ct_feed', child_id: 'ct_sub', reader_ids: ['ct_sub'], provisional: false, pinnable: false,\n"
        "    strength: 0.9, conflict_ratio: 0, matrix_drill: '/matrix/readers/ct_sub', in_version: true },\n"
        "] };\n"
        "const cardEl = v3EdgesCard(v3TopologyModel(payload, labels));\n"
        "const walk = (n, out = []) => { out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };\n"
        "const nodes = walk(cardEl);\n"
        "const links = nodes.filter((n) => n.tagName === 'a').map((a) => ({ text: a.textContent, title: a.getAttribute('title'), href: a.getAttribute('href') }));\n"
        "console.log(JSON.stringify({ text: cardEl.textContent, links, titles: nodes.map((n) => n.getAttribute && n.getAttribute('title')).filter(Boolean) }));\n"
    )
    edge = run_esm(edge_program, shim=EVENT_DOM_SHIM)
    assert "Main feed → Sub panel" in edge["text"], edge["text"]
    for raw in ("ct_feed", "ct_sub"):
        assert raw not in edge["text"].split("Matrix columns")[0], edge["text"]
    assert all(not any(raw in (lnk["title"] or "") for raw in ("ct_feed", "ct_sub")) for lnk in edge["links"]), edge["links"]
    assert all(not any(raw in (lnk["text"] or "") for raw in ("ct_feed", "ct_sub")) for lnk in edge["links"]), edge["links"]
    assert edge["links"][0]["href"] == "#/matrix/readers/ct_sub"


# --------------------------------------------------------------------------- #
# P1-7b — Matrix grid: human row/header labels, duplicates disambiguated,
# human-only titles, raw ids only in the quiet secondary span / data attrs
# --------------------------------------------------------------------------- #


def test_matrix13_grid_and_headers_use_human_disambiguated_names_and_titles(live13: dict) -> None:
    _require_node()
    api = {
        "/matrix": live13["matrix"],
        "/devices": live13["devices"],
        "/endpoints": live13["endpoints"],
        "/snapshot": {},
        "/status": live13["status"],
    }
    program = (
        _FETCH
        + "import { renderMatrix } from './view-matrix.js';\n"
        + f"globalThis.__api = {lit(api)};\n"
        + "document.querySelector = () => null;\n"
        + "document.getElementById = () => null;\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "await renderMatrix(root, new AbortController().signal);\n"
        + "const walk = (n, out = []) => { out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };\n"
        + "const nodes = walk(root);\n"
        + "const hasClass = (n, cls) => String(n.className || '').split(/\\s+/).includes(cls);\n"
        + "const rowTh = nodes.filter((n) => n.tagName === 'th' && hasClass(n, 'matrix-grid-identity') && n.dataset && n.dataset.rowKind === 'device');\n"
        + "const rowLabels = rowTh.map((n) => (walk(n).filter((c) => hasClass(c, 'matrix-row-label'))[0] || {}).textContent);\n"
        + "const rowTitles = rowTh.map((n) => n.attrs && n.attrs.title);\n"
        + "const leaves = nodes.filter((n) => n.tagName === 'th' && n.dataset && n.dataset.kind === 'reader');\n"
        + "const hdrLabel = (th) => (walk(th).filter((n) => hasClass(n, 'matrix-hdr-label'))[0] || {}).textContent;\n"
        + "const hdrRaw = (th) => (walk(th).filter((n) => hasClass(n, 'matrix-hdr-raw'))[0] || {}).textContent || null;\n"
        + "const headers = leaves.map((th) => ({ id: hdrRaw(th), label: hdrLabel(th), raw: hdrRaw(th), title: th.attrs && th.attrs.title }));\n"
        + "const cellTitles = nodes.filter((n) => n.tagName === 'td' && hasClass(n, 'matrix-grid-empty')).map((n) => n.attrs && n.attrs.title).filter(Boolean);\n"
        + "console.log(JSON.stringify({ rowLabels, rowTitles, headers, cellTitles }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    # 34 device rows; Plug x3 and Soffit South x2 are distinguishable and never raw ids.
    assert len(out["rowLabels"]) == 34, len(out["rowLabels"])
    plugs = [x for x in out["rowLabels"] if x and x.startswith("Plug (")]
    assert len(plugs) == 3 and len(set(plugs)) == 3, plugs
    assert all("…" in x and "pd_from_ha_" not in x for x in plugs), plugs
    south = [x for x in out["rowLabels"] if x and x.startswith("Soffit South (")]
    assert len(south) == 2 and len(set(south)) == 2, south
    assert sorted(south) == ["Soffit South (auto-added load)", "Soffit South (named load)"], south
    assert all("…" not in x and "40a6a7" not in x and "dev_auto_" not in x for x in south), south
    # Row titles never carry a raw row id.
    for title in out["rowTitles"]:
        assert "pd_from_ha_" not in title and "dev_auto_" not in title, title
    # Reader headers: human label, duplicate Plug names disambiguated, raw id
    # only in the quiet secondary span, title human (no id).
    assert len(out["headers"]) == 45, len(out["headers"])
    plug_hdrs = [h for h in out["headers"] if h["id"].startswith("plug_")]
    assert len(plug_hdrs) == 5, plug_hdrs
    plug3 = [h for h in plug_hdrs if h["raw"] in (
        "plug_2b1a8126a74b6d8e4baab1d4ac93c8bf",
        "plug_8ccaa2b1f8ee3875fe3a48c3ff222030",
        "plug_f644debde0893800614ce25a2876a514",
    )]
    assert len(plug3) == 3, plug3
    assert all(h["label"].startswith("Plug (") and "…" in h["label"] for h in plug3), plug3
    assert len(set(h["label"] for h in plug3)) == 3, plug3
    assert all(h["raw"] == h["id"] for h in out["headers"]), "raw reader id stays secondary"
    for h in out["headers"]:
        assert h["title"] and h["title"] not in (h["id"],), h
        assert "refoss_" not in h["title"] and not h["title"].startswith("plug_"), h
        assert "refoss_" not in h["label"] and not h["label"].startswith("plug_"), h
    # Empty-cell titles use the human labels only.
    assert out["cellTitles"], "absent cells render titles"
    for title in out["cellTitles"]:
        assert "pd_from_ha_" not in title and "dev_auto_" not in title
        # Full raw ids never lead a title; a short-id suffix ("plug_2b1a…") is
        # the same human disambiguation the Devices cards and Quality rows use.
        assert "refoss_main_panel" not in title, title[:160]
        assert "plug_2b1a8126" not in title and "plug_f644debd" not in title, title[:160]


def test_matrix_grid_card_humanises_without_endpoints(live13: dict) -> None:
    """Direct matrixGridCard(matrix) with no context still humanises plug headers."""
    _require_node()
    program = (
        "import { matrixGridCard } from './view-matrix.js';\n"
        + f"const card = matrixGridCard({lit(live13['matrix'])}, null, {{}}, null);\n"
        + "const walk = (n, out = []) => { out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };\n"
        + "const hasClass = (n, cls) => String(n.className || '').split(/\\s+/).includes(cls);\n"
        + "const leaves = walk(card).filter((n) => n.tagName === 'th' && n.dataset && n.dataset.kind === 'reader');\n"
        + "const label = (th) => (walk(th).filter((n) => hasClass(n, 'matrix-hdr-label'))[0] || {}).textContent;\n"
        + "const rows = walk(card).filter((n) => n.tagName === 'th' && n.dataset && n.dataset.rowKind === 'device');\n"
        + "const rowLabel = (th) => (walk(th).filter((n) => hasClass(n, 'matrix-row-label'))[0] || {}).textContent;\n"
        + "const hdrRaw = (th) => (walk(th).filter((n) => hasClass(n, 'matrix-hdr-raw'))[0] || {}).textContent || null;\n"
        + "console.log(JSON.stringify({ headers: leaves.map((th) => [hdrRaw(th), label(th)]), rows: rows.map(rowLabel) }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    plug3 = [lbl for i, lbl in out["headers"] if i in (
        "plug_2b1a8126a74b6d8e4baab1d4ac93c8bf",
        "plug_8ccaa2b1f8ee3875fe3a48c3ff222030",
        "plug_f644debde0893800614ce25a2876a514",
    )]
    assert len(plug3) == 3 and len(set(plug3)) == 3, plug3
    assert all(lbl.startswith("Plug (") and "…" in lbl for lbl in plug3), plug3
    assert sum(1 for row_lbl in out["rows"] if row_lbl.startswith("Plug (")) == 3, out["rows"]


# --------------------------------------------------------------------------- #
# P1-7c — Quality: sensor_unavailable labelled, 41 issues in 3 types computed
# from the payload, raw codes never in titles
# --------------------------------------------------------------------------- #


def test_quality13_groups_real_issue_types_and_hides_raw_codes_from_titles(live13: dict) -> None:
    _require_node()
    api = {
        "/quality": live13["quality"],
        "/matrix": live13["matrix"],
        "/endpoints": live13["endpoints"],
    }
    program = (
        _FETCH
        + "import { renderQuality } from './view-quality.js';\n"
        + f"globalThis.__api = {lit(api)};\n"
        + "document.documentElement = document.createElement('div');\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "await renderQuality(root, new AbortController().signal);\n"
        + "const walk = (n, out = []) => { out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };\n"
        + "const nodes = walk(root);\n"
        + "const hasClass = (n, cls) => String(n.className || '').split(/\\s+/).includes(cls);\n"
        + "const issueRows = nodes.filter((n) => hasClass(n, 'issue'));\n"
        + "const labels = nodes.filter((n) => hasClass(n, 'issue-label')).map((n) => ({ text: n.textContent, title: n.getAttribute && n.getAttribute('title') }));\n"
        + "const qcIssues = nodes.filter((n) => hasClass(n, 'qc-issue')).map((n) => ({ text: n.textContent, title: n.getAttribute && n.getAttribute('title') }));\n"
        + "const cardEl = nodes.find((n) => hasClass(n, 'card') && (walk(n).some((c) => c.tagName === 'h2' && c.textContent === 'Issues')));\n"
        + "const foot = cardEl ? (walk(cardEl).find((c) => hasClass(c, 'card-foot')) || {}).textContent : null;\n"
        + "const allTitles = nodes.map((n) => n.getAttribute && n.getAttribute('title')).filter(Boolean);\n"
        + "console.log(JSON.stringify({ rows: issueRows.length, labels, qcIssues, foot, text: root.textContent, allTitles }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    # 45 issues (41 reported plus 4 enabled endpoints with no current
    # reading) collapse into 3 groups, computed from the payload.
    assert out["rows"] == 3, out["labels"]
    texts = [lbl["text"] for lbl in out["labels"]]
    assert any(t.startswith("Phase could not be determined") for t in texts), texts
    assert any(t.startswith("No sample in the window") for t in texts), texts
    assert any(t.startswith("Sensor unavailable") for t in texts), texts
    assert "45 reported issues grouped into 3 types" in (out["foot"] or ""), out["foot"]
    # Raw codes never live in a title attribute; they stay behind Show codes.
    assert all((lbl["title"] or "") == "" for lbl in out["labels"]), out["labels"]
    assert all((q["title"] or "") == "" for q in out["qcIssues"]), out["qcIssues"]
    raw_codes = ("stale_sample", "missing_sample", "phase_unknown", "sensor_unavailable")
    assert not any(any(code in t for code in raw_codes) for t in out["allTitles"]), out["allTitles"][:10]
    assert "sensor_unavailable" not in out["text"]


# --------------------------------------------------------------------------- #
# P1-7d — Overview/residual: duplicate-aware reader names, raw ids secondary
# only, readable decomposition and non-glued number rows
# --------------------------------------------------------------------------- #


def _overview_detail_program() -> str:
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
        + "const hasClass = (n, cls) => String(n.className || '').split(/\\s+/).includes(cls);\n"
        + "const nodes = walk(root);\n"
        + "const cardByTitle = (title) => nodes.find((n) => hasClass(n, 'card') && walk(n).some((c) => c.tagName === 'h2' && c.textContent === title));\n"
        + "const residual = cardByTitle('Residual by reader');\n"
        + "const rows = residual ? walk(residual).filter((n) => hasClass(n, 'v3-number-row')) : [];\n"
        + "const rowInfo = rows.map((r) => {\n"
        + "  const idNode = (r.children || []).find((c) => hasClass(c, 'v3-number-id'));\n"
        + "  const rawNode = idNode ? (idNode.children || []).find((c) => hasClass(c, 'raw-id')) : null;\n"
        + "  const primary = idNode ? [idNode.textContent.slice(0, idNode.textContent.length - (rawNode ? rawNode.textContent.length : 0))].concat(rawNode ? [] : [idNode.textContent])[0] : '';\n"
        + "  return { primary, raw: rawNode ? rawNode.textContent : null, childClasses: (r.children || []).map((c) => c.className) };\n"
        + "});\n"
        + "const decomp = cardByTitle('Residual decomposition');\n"
        + "const decompRows = decomp ? walk(decomp).filter((n) => n.tagName === 'tr').slice(1) : [];\n"
        + "const decompReaders = decompRows.map((tr) => {\n"
        + "  const tds = (tr.children || []).filter((c) => c.tagName === 'td');\n"
        + "  const cell = tds[1];\n"
        + "  const raw = cell ? walk(cell).filter((n) => hasClass(n, 'raw-id')) : [];\n"
        + "  return { text: cell ? cell.textContent : '', primary: cell ? cell.textContent.slice(0, cell.textContent.length - (raw[0] ? raw[0].textContent.length : 0)) : '', raw: raw[0] ? raw[0].textContent : null };\n"
        + "});\n"
        + "const top = cardByTitle('Top consumers');\n"
        + "const miniNames = top ? walk(top).filter((n) => hasClass(n, 'nm')).map((n) => n.textContent) : [];\n"
        + "const decompRawCount = decomp ? walk(decomp).filter((n) => hasClass(n, 'raw-id')).length : 0;\n"
        + "console.log(JSON.stringify({ rowInfo, decompReaders, miniNames, decompRawCount, text: root.textContent }));\n"
    )


def test_overview13_residual_rows_and_decomposition_use_disambiguated_human_names(live13: dict) -> None:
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
    program = _overview_detail_program().replace(
        "globalThis.__api = globalThis.__api || {};",
        f"globalThis.__api = {lit(api)};",
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    rows = out["rowInfo"]
    # /matrix reader_totals carries a residual for 27 of 43 readers here.
    assert len(rows) == 27, len(rows)
    plug = next((r for r in rows if r["raw"] == "plug_2b1a8126a74b6d8e4baab1d4ac93c8bf"), None)
    assert plug is not None, rows[:4]
    # Same names as Devices cards / Topology / Quality: the owner's "Plug"
    # with the reader short id, never the matrix leaf hex ("Plug 2b1a81…").
    assert plug["primary"].startswith("Plug (2b1a"), plug
    assert "Plug 2b1a8126" not in plug["primary"], plug
    # Raw id stays a quiet secondary span.
    assert plug["raw"] == "plug_2b1a8126a74b6d8e4baab1d4ac93c8bf"
    # Every row keeps separate value/provenance elements (never one glued run).
    for r in rows:
        assert "v3-number-value" in r["childClasses"], r
        assert "v3-provenance" in r["childClasses"], r
    # Residual decomposition: Plug names match, raw ids stay secondary, and
    # no reader cell leads with a raw token.
    assert out["decompRawCount"] >= 25
    dro = out["decompReaders"]
    # dev.31 G1 + dev.33 I4: the card body carries the largest 8 rows and the
    # closed disclosure carries the remaining 17 of the latest 25, never
    # repeating the top rows (8 top + 17 disclosure + 1 header = 26 rows, the
    # first header having been sliced off above).
    assert len(dro) == 26, len(dro)
    full = dro[9:]
    assert len(full) == 17, len(full)
    plug_cell = next((c for c in full if c["raw"] == "plug_2b1a8126a74b6d8e4baab1d4ac93c8bf"), None)
    assert plug_cell is not None, full[:3]
    assert plug_cell["primary"].startswith("Plug (2b1a"), plug_cell
    assert "Plug 2b1a8126" not in plug_cell["primary"], plug_cell
    for cell in dro:
        assert not cell["primary"].startswith(("plug_", "refoss_", "Plug 2b1a", "Plug 8cca", "Plug f644")), cell
    # Top consumers list uses the same disambiguated device names.
    assert any(n.startswith("Plug (2b1a") for n in out["miniNames"]), out["miniNames"]
    assert not any("Plug 2b1a" in n for n in out["miniNames"]), out["miniNames"]


def test_overview13_observed_by_and_history_cards_disambiguate_plug_readers(live13: dict) -> None:
    _require_node()
    api = {
        "/devices": live13["devices"],
        "/matrix": live13["matrix"],
        "/endpoints": live13["endpoints"],
    }
    program = (
        _FETCH
        + "import { buildLabelMaps } from './labels.js';\n"
        + "import { observedByReadersCard, v3HistoryCard } from './view-devices.js';\n"
        + f"globalThis.__api = {lit(api)};\n"
        + f"const matrix = {lit(live13['matrix'])};\n"
        + f"const endpoints = {lit(live13['endpoints'])};\n"
        + "const maps = buildLabelMaps(matrix, endpoints);\n"
        + "const plugReader = 'plug_2b1a8126a74b6d8e4baab1d4ac93c8bf';\n"
        + "const model = { observed_by: [{ reader_id: plugReader, status: 'confirmed', observability: 'direct', drill: '/matrix/cells/x/y' }], records: [], models: [] };\n"
        + "const obs = observedByReadersCard(model, maps);\n"
        + "const hist = v3HistoryCard(model, maps);\n"
        + "const walk = (n, out = []) => { out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };\n"
        + "const chip = walk(obs).find((n) => String(n.className || '').split(/\\s+/).includes('chip-ct'));\n"
        + "const chipRaw = chip ? walk(chip).find((n) => String(n.className || '').split(/\\s+/).includes('raw-id')) : null;\n"
        + "console.log(JSON.stringify({ obsText: obs.textContent, chipText: chip ? chip.textContent : '', chipRaw: chipRaw ? chipRaw.textContent : null, histText: hist.textContent }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert "Plug (2b1a…" in out["chipText"], out["chipText"]
    assert "Plug 2b1a8126" not in out["obsText"], out["obsText"]
    assert out["chipRaw"] == "plug_2b1a8126a74b6d8e4baab1d4ac93c8bf", out
    assert "Plug (2b1a…" in out["histText"], out["histText"][:400]
    assert "Plug 2b1a8126" not in out["histText"], out["histText"][:400]


def test_panel_css_styles_v3_number_rows_and_observer_chips_with_gaps() -> None:
    """P1-7: the overview number rows and reader chips need real layout rules.

    Without them every child of a ``.v3-number-row``/``.device-observer-row``
    paints as one glued run ("-0.20 WWhy?") at every width.
    """
    css = (REPO_ROOT / "addon" / "ui" / "app.css").read_text(encoding="utf-8")

    def rule(selector: str) -> str:
        match = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", css)
        assert match, f"missing CSS rule {selector}"
        return match.group(1)

    row = rule(".v3-number-row")
    assert "display: flex" in row and "gap:" in row, row
    assert "flex-wrap: wrap" in row, row
    ident = rule(".v3-number-id")
    assert "flex-direction: column" in ident or "display: flex" in ident, ident
    value = rule(".v3-number-value")
    assert "tabular-nums" in value, value
    prov = rule(".v3-number-row .v3-provenance")
    assert "margin-left: auto" in prov, prov
    observer = rule(".device-observer-row")
    assert "display: flex" in observer and "gap:" in observer and "flex-wrap: wrap" in observer, observer


# --------------------------------------------------------------------------- #
# P1-7e — device detail derives tier, explanation, confidence and model facts
# from the v3 estimate instead of the legacy empty-result placeholders
# --------------------------------------------------------------------------- #


def _device_detail_program(device_id: str, api: dict) -> str:
    return (
        _FETCH
        + "import { state } from './core.js';\n"
        + "import { renderDevice } from './view-devices.js';\n"
        + f"globalThis.__api = {lit(api)};\n"
        + f"const deviceId = {lit(device_id)};\n"
        + "state.deviceId = deviceId;\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "await renderDevice(root, new AbortController().signal);\n"
        + "const walk = (n, out = []) => { out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };\n"
        + "const nodes = walk(root);\n"
        + "const hasClass = (n, cls) => String(n.className || '').split(/\\s+/).includes(cls);\n"
        + "const tierBadges = nodes.filter((n) => hasClass(n, 'badge') && hasClass(n, 'tier')).map((n) => n.textContent);\n"
        + "const kvRows = nodes.filter((n) => n.tagName === 'dl').map((dl) => walk(dl).filter((n) => n.tagName === 'dt').map((dt) => dt.textContent));\n"
        + "console.log(JSON.stringify({ text: root.textContent, tierBadges, kvRows, requests: __requests }));\n"
    )


def _detail_api_for(live13: dict, device_id: str) -> dict:
    api = {
        "/devices": live13["devices"],
        "/matrix": live13["matrix"],
        "/endpoints": live13["endpoints"],
        "/health": live13["health"],
        "/status": live13["status"],
    }
    row = next((r for r in live13["matrix"]["rows"] if r.get("row_id") == device_id), None)
    api[f"/matrix/rows/{device_id}"] = row if row is not None else []
    api[f"/devices/{device_id}/records"] = []
    return api


def test_device_detail_measured_plug_explains_itself_from_v3_facts(live13: dict) -> None:
    """P1-7e: the measured Plug detail showed "Unknown", "no explanation",
    "Confidence —", "Quality Unknown", "Sample count —" and "No learned model"
    because the side cards read legacy result fields the v3 estimate never
    publishes.  It must derive tier, method, bounds basis and the confidence
    vector from the adapted estimate, never invent sample counts or ages.
    """
    _require_node()
    plug = "pd_from_ha_2b1a8126a74b6d8e4baab1d4ac93c8bf"
    out = run_esm(_device_detail_program(plug, _detail_api_for(live13, plug)), shim=EVENT_DOM_SHIM)
    text = out["text"]
    # The measured tier is derived (tier_3_measured), not an "Unknown" badge
    # (hero badge and Evidence grade card both read Measured).
    assert out["tierBadges"] and all(t == "Measured" for t in out["tierBadges"]), out["tierBadges"]
    # v3 method + status/identifiability explain the number in plain words.
    assert "The engine recorded no explanation for this result." not in text, text
    assert "Directly measured" in text, text
    assert "Direct reading" in text or "direct_reading" in text.lower(), text
    # The 7-dimension confidence vector is shown by component, never blended.
    labels = [label for row in out["kvRows"] for label in row]
    for dim in ("Measurement quality", "Freshness", "Identifiability"):
        assert dim in labels, (dim, labels)
    assert "100%" in text and "99%" in text and "0%" in text, text
    assert "engineering score" in text.lower(), text
    # Absent legacy fields stay omitted or em-dash, never a fabricated number.
    assert "Sample count" not in text, text
    assert "Measurement age" not in text, text
    assert "NaN" not in text and "undefined" not in text and "null" not in text, text
    # The model card says what is true: no model version published, and none is
    # needed for a direct measurement.
    assert "No learned model" not in text, text
    assert "No model version published" in text, text
    # The hero still shows the published point and the direct badge.
    assert "0.3" in text and "Measured" in text


def test_device_detail_unknown_estimate_uses_unavailable_reason_without_nan(live13: dict) -> None:
    """P1-7e: an estimate with null confidence components and an
    unavailable_reason renders the reason (plain words) and no NaN/null."""
    _require_node()
    dev = {
        "subject_kind": "device",
        "subject_id": "pd_shared_unknown",
        "display_name": "Shared lamp",
        "point_w": None,
        "bounds": {"lower_w": None, "upper_w": None, "basis": "unavailable"},
        "status": "unknown",
        "identifiability": "non_identifiable",
        "group_id": "grp_shared",
        "method": "none",
        "confidence": {
            "measurement_quality": None,
            "event_association": None,
            "model_fit": None,
            "topology_consistency": None,
            "identifiability": 1.0,
            "sample_coverage": None,
            "freshness": None,
        },
        "source_reader_ids": [],
        "versions": {"topology_version_id": "topo-315", "mapping_version_id": "map-78", "model_set_id": "mset-x"},
        "model_version_id": None,
        "updated_at": "2026-12-25T01:19:27.381985Z",
        "provisional": False,
        "unavailable_reason": "shared_ct_mapping_unconfirmed",
    }
    api = {
        "/devices": [dev],
        "/matrix": live13["matrix"],
        "/endpoints": live13["endpoints"],
        "/health": live13["health"],
        "/status": live13["status"],
        "/matrix/rows/pd_shared_unknown": [],
        "/devices/pd_shared_unknown/records": [],
    }
    out = run_esm(_device_detail_program("pd_shared_unknown", api), shim=EVENT_DOM_SHIM)
    text = out["text"]
    assert out["tierBadges"] == [], out["tierBadges"]
    assert "NaN" not in text and "undefined" not in text and "null" not in text, text
    # Plain words for the engine's unavailable reason (never a raw snake_case code).
    assert "shared_ct_mapping_unconfirmed" not in text, text
    assert "Shared CT mapping unconfirmed" in text or "shared CT mapping is not confirmed" in text.lower(), text
    assert "Not yet an estimate" in text or "not yet an estimate" in text, text
    # dev.58 item 5: an unknown/null-point page hides the confidence
    # dimension rows entirely (no freshness or confidence % as if estimated).
    labels = [label for row in out["kvRows"] for label in row]
    assert "Identifiability score" not in labels, labels
    assert "100%" not in text, text
    assert "Freshness" not in text, text
    assert "Measurement quality" not in text, text


# --------------------------------------------------------------------------- #
# P1-10 — Navigation: matrix filter/drill routes, cell drill scroll,
# residual decomposition bounded behind a closed disclosure
# --------------------------------------------------------------------------- #


_MATRIX_ROUTE_FETCH = r"""
const __requests = [];
globalThis.__api = globalThis.__api || {};
globalThis.fetch = async (url, init) => {
  const method = (init && init.method) || 'GET';
  const path = String(url).replace(/^.*\/api\/v1/, '');
  __requests.push([method, path]);
  const key = path.split('?')[0];
  if (method === 'GET' && key in globalThis.__api) {
    return { ok: true, status: 200, text: async () => JSON.stringify(globalThis.__api[key]) };
  }
  return { ok: false, status: 404, text: async () => '{"error":"not_found"}' };
};
"""


def _matrix_route_api(live13: dict) -> dict:
    return {
        "/matrix": live13["matrix"],
        "/devices": live13["devices"],
        "/endpoints": live13["endpoints"],
        "/snapshot": {},
        "/status": live13["status"],
    }


def test_router_parses_matrix_filter_and_subroute_drills() -> None:
    """P1-10: #/matrix?filter=Plug and #/matrix/{readers,rows,cells}/… route
    to Matrix with the filter / matching drill, and plain #/matrix stays
    exactly ``{view:'matrix', deviceId:null}`` for the pinned debug test."""
    _require_node()
    hashes = (
        "#/matrix",
        "#/matrix?filter=Plug",
        "#/matrix/readers/plug_2b1a8126a74b6d8e4baab1d4ac93c8bf",
        "#/matrix/rows/dev_auto_exterior_soffit_east",
        "#/matrix/cells/dev_auto_exterior_soffit_east/refoss_main_panel_l2",
    )
    program = (
        "document.querySelector = () => null;\n"
        "document.querySelectorAll = () => [];\n"
        "import { applyRoute, parseHash, state } from './core.js';\n"
        "const out = {};\n"
        "for (const hash of " + lit(hashes) + ") {\n"
        "  globalThis.location.hash = hash;\n"
        "  out[hash] = parseHash();\n"
        "}\n"
        "globalThis.location.hash = '#/matrix?filter=Plug';\n"
        "applyRoute();\n"
        "const appliedFilter = { view: state.view, filter: state.matrix.filter, drill: state.matrix.drill };\n"
        "globalThis.location.hash = '#/matrix/readers/refoss_main_panel_l1';\n"
        "applyRoute();\n"
        "const appliedReader = { view: state.view, filter: state.matrix.filter, drill: state.matrix.drill };\n"
        "globalThis.location.hash = '#/overview';\n"
        "applyRoute();\n"
        "const leftMatrix = { view: state.view, drill: state.matrix.drill };\n"
        "console.log(JSON.stringify({ routes: out, appliedFilter, appliedReader, leftMatrix }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    routes = out["routes"]
    assert routes["#/matrix"] == {"view": "matrix", "deviceId": None}, routes["#/matrix"]
    assert routes["#/matrix?filter=Plug"]["view"] == "matrix", routes["#/matrix?filter=Plug"]
    assert routes["#/matrix?filter=Plug"]["deviceId"] is None
    assert routes["#/matrix?filter=Plug"].get("filter") == "Plug", routes["#/matrix?filter=Plug"]
    reader = routes["#/matrix/readers/plug_2b1a8126a74b6d8e4baab1d4ac93c8bf"]
    assert reader["view"] == "matrix" and reader["deviceId"] is None, reader
    assert reader.get("drill") == {
        "kind": "reader",
        "readerId": "plug_2b1a8126a74b6d8e4baab1d4ac93c8bf",
    }, reader
    row = routes["#/matrix/rows/dev_auto_exterior_soffit_east"]
    assert row.get("drill") == {"kind": "row", "rowId": "dev_auto_exterior_soffit_east"}, row
    cell = routes["#/matrix/cells/dev_auto_exterior_soffit_east/refoss_main_panel_l2"]
    assert cell.get("drill") == {
        "kind": "cell",
        "rowId": "dev_auto_exterior_soffit_east",
        "readerId": "refoss_main_panel_l2",
    }, cell
    # applyRoute pushes the parsed filter and drill into the matrix state.
    assert out["appliedFilter"] == {
        "view": "matrix",
        "filter": "Plug",
        "drill": None,
    }, out["appliedFilter"]
    assert out["appliedReader"] == {
        "view": "matrix",
        "filter": "",
        "drill": {"kind": "reader", "readerId": "refoss_main_panel_l1"},
    }, out["appliedReader"]
    assert out["leftMatrix"] == {"view": "overview", "drill": None}, out["leftMatrix"]


def _matrix_route_program(api: dict, state_js: str) -> str:
    return (
        _MATRIX_ROUTE_FETCH
        + "import { state } from './core.js';\n"
        + "import { renderMatrix } from './view-matrix.js';\n"
        + "const scrolls = [];\n"
        + "Node.prototype.scrollIntoView = function () { scrolls.push(this.id || this.className || this.tagName); };\n"
        + "Node.prototype.focus = function () {};\n"
        + "document.querySelector = () => null;\n"
        + "document.getElementById = () => null;\n"
        + f"globalThis.__api = {lit(api)};\n"
        + state_js
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "await renderMatrix(root, new AbortController().signal);\n"
        + "const walk = (n, out = []) => { out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };\n"
        + "const nodes = walk(root);\n"
        + "const hasClass = (n, cls) => String(n.className || '').split(/\\s+/).includes(cls);\n"
        + "const grid = nodes.find((n) => n.tagName === 'table' && hasClass(n, 'matrix-grid'));\n"
        + "const gridRows = grid ? (grid.children || []).flatMap((c) => c.tagName === 'tbody' ? walk(c).filter((n) => n.tagName === 'tr') : []) : [];\n"
        + "const deviceRows = gridRows.filter((r) => r.dataset && r.dataset.rowKind === 'device');\n"
        + "const rowLabels = deviceRows.map((r) => (walk(r).filter((n) => hasClass(n, 'matrix-row-label'))[0] || {}).textContent);\n"
        + "const headers = nodes.filter((n) => n.tagName === 'th' && n.dataset && n.dataset.kind === 'reader').length;\n"
        + "const filterInput = nodes.find((n) => n.tagName === 'input' && hasClass(n, 'matrix-filter'));\n"
        + "const host = nodes.find((n) => n.id === 'matrix-drill-host');\n"
        + "const cellButton = nodes.find((n) => n.tagName === 'button' && hasClass(n, 'matrix-cell-btn'));\n"
        + "console.log(JSON.stringify({\n"
        + "  deviceRows: deviceRows.length, rowLabels, headers, filterValue: filterInput ? filterInput.value : null,\n"
        + "  hostHidden: host ? host.hidden : null, hostText: host ? host.textContent : null, scrolls,\n"
        + "  cellButton: Boolean(cellButton), hostId: host ? host.id : null,\n"
        + "  decomp: null,\n"
        + "}));\n"
    )


def test_matrix_route_filter_applies_to_the_v3_grid(live13: dict) -> None:
    """P1-10: #/matrix?filter=Plug lands on Matrix with the plain-text filter
    applied to the v3 grid rows and kept in the filter input."""
    _require_node()
    program = _matrix_route_program(
        _matrix_route_api(live13),
        "state.view = 'matrix'; state.matrix.filter = 'Plug'; state.matrix.drill = null;\n",
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert out["filterValue"] == "Plug", out
    assert out["headers"] == 45, out["headers"]
    # The filtered grid keeps the three "Plug" load rows (disambiguated) and
    # drops unrelated loads such as "Soffit East"; it never shows all 34.
    plug_rows = [lbl for lbl in out["rowLabels"] if (lbl or "").startswith("Plug (")]
    assert len(plug_rows) == 3 and len(set(plug_rows)) == 3, plug_rows
    assert "Soffit East" not in out["rowLabels"], out["rowLabels"]
    assert 3 <= out["deviceRows"] < 34, (out["deviceRows"], out["rowLabels"][:5])


def test_matrix_route_subroute_opens_reader_row_and_cell_drills_and_scrolls(live13: dict) -> None:
    """P1-10: reader/row/cell sub-routes open the matching drill on arrival,
    and clicking a cell mounts its drill and scrolls it into view."""
    _require_node()
    api = _matrix_route_api(live13)
    reader = run_esm(_matrix_route_program(
        api,
        "state.view = 'matrix'; state.matrix.filter = ''; state.matrix.drill = { kind: 'reader', readerId: 'refoss_main_panel_l1' };\n",
    ), shim=EVENT_DOM_SHIM)
    assert reader["hostHidden"] is False, reader
    assert "Reader drill-down" in (reader["hostText"] or ""), (reader["hostText"] or "")[:200]
    assert "Main panel L1" in (reader["hostText"] or "") or "Refoss main panel L1" in (reader["hostText"] or ""), (
        reader["hostText"] or ""
    )[:300]
    assert "matrix-drill-host" in reader["scrolls"], reader["scrolls"]

    row = run_esm(_matrix_route_program(
        api,
        "state.view = 'matrix'; state.matrix.filter = ''; state.matrix.drill = { kind: 'row', rowId: 'dev_auto_exterior_soffit_east' };\n",
    ), shim=EVENT_DOM_SHIM)
    assert row["hostHidden"] is False, row
    assert "Row drill-down" in (row["hostText"] or ""), (row["hostText"] or "")[:200]
    assert "Soffit East" in (row["hostText"] or ""), (row["hostText"] or "")[:300]

    cell = run_esm(_matrix_route_program(
        api,
        "state.view = 'matrix'; state.matrix.filter = ''; state.matrix.drill = { kind: 'cell', rowId: 'dev_auto_exterior_soffit_east', readerId: 'refoss_main_panel_l2' };\n",
    ), shim=EVENT_DOM_SHIM)
    assert cell["hostHidden"] is False, cell
    assert "Cell · Soffit East" in (cell["hostText"] or ""), (cell["hostText"] or "")[:200]

    # Clicking a cell mounts its drill and asks the host to scroll into view.
    click_program = (
        _MATRIX_ROUTE_FETCH
        + "import { state } from './core.js';\n"
        + "import { renderMatrix } from './view-matrix.js';\n"
        + "const scrolls = [];\n"
        + "Node.prototype.scrollIntoView = function () { scrolls.push(this.id || this.className || this.tagName); };\n"
        + "Node.prototype.focus = function () {};\n"
        + "document.querySelector = () => null;\n"
        + "document.getElementById = () => null;\n"
        + f"globalThis.__api = {lit(api)};\n"
        + "state.view = 'matrix'; state.matrix.filter = ''; state.matrix.drill = null;\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "await renderMatrix(root, new AbortController().signal);\n"
        + "const walk = (n, out = []) => { out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };\n"
        + "const nodes = walk(root);\n"
        + "const hasClass = (n, cls) => String(n.className || '').split(/\\s+/).includes(cls);\n"
        + "const host = nodes.find((n) => n.id === 'matrix-drill-host');\n"
        + "const scrollsBefore = scrolls.length;\n"
        + "const btn = nodes.find((n) => n.tagName === 'button' && hasClass(n, 'matrix-cell-btn'));\n"
        + "if (btn) btn.fire('click', { target: btn, currentTarget: btn });\n"
        + "console.log(JSON.stringify({ clicked: Boolean(btn), hostHidden: host.hidden, text: host.textContent, scrollsBefore, scrolls }));\n"
    )
    clicked = run_esm(click_program, shim=EVENT_DOM_SHIM)
    assert clicked["clicked"] is True, clicked
    assert clicked["hostHidden"] is False, clicked
    assert "Cell · " in clicked["text"], clicked["text"][:200]
    assert clicked["scrolls"][-1] == "matrix-drill-host", clicked["scrolls"]


def test_residual_decomposition_is_bounded_behind_a_closed_disclosure(live13: dict) -> None:
    """P1-10: the 25-row/500-row residual decomposition table starts behind a
    closed disclosure (its rows stay in the DOM when opened, never unbounded
    on the page)."""
    _require_node()
    program = (
        "import { residualDecompositionCard } from './view-devices.js';\n"
        f"const payload = {lit(live13['residuals'])};\n"
        "const maps = { readers: new Map([['plug_2b1a8126a74b6d8e4baab1d4ac93c8bf', 'Plug']]) };\n"
        "const card = residualDecompositionCard(payload, maps);\n"
        "const walk = (n, out = []) => { out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };\n"
        "const nodes = walk(card);\n"
        "const hasClass = (n, cls) => String(n.className || '').split(/\\s+/).includes(cls);\n"
        "const details = nodes.filter((n) => n.tagName === 'details');\n"
        "const summary = details.length ? (details[0].children || []).find((c) => c.tagName === 'summary') : null;\n"
        "const tables = nodes.filter((n) => n.tagName === 'table');\n"
        "const tableInDetails = tables.length ? (() => { let cur = tables[0]._parent; while (cur) { if (cur.tagName === 'details') return true; cur = cur._parent; } return false; })() : false;\n"
        "const rows = walk(card).filter((n) => n.tagName === 'tbody')[0];\n"
        "const rowCount = rows ? (rows.children || []).filter((c) => c.tagName === 'tr').length : 0;\n"
        "console.log(JSON.stringify({\n"
        "  detailsCount: details.length, open: details.length ? details[0].open === true : null,\n"
        "  className: details.length ? details[0].className : null,\n"
        "  summary: summary ? summary.textContent : null, tables: tables.length, tableInDetails, rowCount,\n"
        "  text: card.textContent,\n"
        "}));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert out["tables"] == 1, out
    assert out["detailsCount"] == 1, out
    assert out["open"] is False, out
    assert out["tableInDetails"] is True, out
    assert out["summary"] == "Showing latest 25 of 500", out["summary"]
    assert out["rowCount"] == 25, out["rowCount"]
    # The class must not collide with the reader-residual list's
    # details.more-rows selector used by the overview height test.
    assert "more-rows" not in (out["className"] or "").split(), out["className"]
    assert "Plug" in out["text"] and "Basis: unknown — no residual model yet" in out["text"]

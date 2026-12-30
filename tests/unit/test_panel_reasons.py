"""P1-1 and P1-2: plain-language status banner and absent-value reasons.

The panel is shipped as flat ES modules; these tests execute the real
``addon/ui/reasons.js`` (and the shared views that place the banner under the
page head) under node via ``tests/unit/panel_harness.py``.

They pin:
* every banner state maps to one plain sentence + at most three in-panel links;
* raw engine text (``no model registry wired``) never reaches the banner;
* unknown / partial payloads yield the quiet tone, never a false "not configured";
* critical engine notices stay above the banner;
* the banner uses ``.status-banner`` (never the shell ``.banner``) and plain
  ``href`` anchors, with no inline handlers;
* ``absentReason`` turns engine facts into short reasons and falls back to
  ``reason not reported`` when the engine is silent.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from tests.unit.panel_harness import EVENT_DOM_SHIM, lit, node_path, run_esm

REPO_ROOT = Path(__file__).resolve().parents[2]
UI_DIR = REPO_ROOT / "addon" / "ui"
LIVE = REPO_ROOT / "tests" / "fixtures" / "v3_live_2026-12-22"

SHARED_VIEWS = (
    "view-overview.js",
    "view-devices.js",
    "view-matrix.js",
    "view-quality.js",
    "view-diagnostics.js",
    "view-topology.js",
)


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


def _live(name: str) -> dict:
    return json.loads((LIVE / f"{name}.json").read_text(encoding="utf-8"))


def _banner(health, status, snapshot, quality, diagnostics) -> dict:
    _require_node()
    program = (
        "import { statusBanner } from './reasons.js';\n"
        f"const m = statusBanner({lit(health)}, {lit(status)}, {lit(snapshot)}, {lit(quality)}, {lit(diagnostics)});\n"
        "console.log(JSON.stringify(m));\n"
    )
    return run_esm(program, shim=EVENT_DOM_SHIM)


# --------------------------------------------------------------------------- #
# Banner state fixtures (P1-1)
# --------------------------------------------------------------------------- #


def _assert_links(links: list[dict]) -> None:
    assert len(links) <= 3, links
    for link in links:
        assert set(link) == {"href", "text"}, link
        assert link["href"].startswith("#/"), link
        assert link["text"], link
    hrefs = [link["href"] for link in links]
    assert len(hrefs) == len(set(hrefs)), f"duplicate links: {hrefs}"


def test_not_configured_banner() -> None:
    model = _banner(
        {"status": "ok", "details": {"topology": {"configured": False}}},
        None,
        None,
        None,
        None,
    )
    assert model["tone"] == "warn"
    assert model["headline"] == "No circuits are declared yet."
    assert model["detail"] == "Open the integration options to connect your CTs."
    _assert_links(model["links"])


def test_declared_but_discovery_never_run_banner() -> None:
    health = {"status": "ok", "details": {"topology": {"configured": True}}}
    by_count = _banner(
        health,
        None,
        None,
        None,
        {"discovery": {"count": 0}},
    )
    assert by_count["tone"] == "info"
    assert by_count["headline"] == "Circuits are declared."
    assert "Discover devices & topology" in by_count["detail"]
    assert "Preview first" in by_count["detail"]
    assert any(link["href"] == "#/topology" for link in by_count["links"])
    _assert_links(by_count["links"])

    # Live /endpoints shape uses ``scope_status``; an all-candidate endpoint list
    # is the same "discovery never applied" fact.
    candidates = [
        {"endpoint_id": f"ct_{i}", "kind": "ct", "scope_status": "candidate"}
        for i in range(3)
    ]
    by_endpoints = _banner(
        health,
        None,
        None,
        None,
        {"endpoints": candidates},
    )
    assert by_endpoints["headline"] == "Circuits are declared."
    assert by_endpoints["detail"] == (
        "Run Discover devices & topology on Topology to place loads (Preview first)."
    )


def test_zero_samples_banner() -> None:
    model = _banner(
        {
            "status": "ok",
            "details": {
                "topology": {"configured": True},
                "learning_status": {"samples_seen": 0},
            },
        },
        None,
        None,
        None,
        None,
    )
    assert model["tone"] == "info"
    assert model["headline"] == "Still learning."
    assert model["detail"] == "No readings yet. Loads appear here once readers report a sample."
    assert [link["href"] for link in model["links"]] == ["#/devices", "#/quality", "#/diagnostics"]
    _assert_links(model["links"])

    # ``samples_ingested`` 0 is equally honest when learning_status is absent.
    by_ingested = _banner(
        {"status": "ok", "details": {"samples_ingested": 0}},
        None,
        None,
        None,
        None,
    )
    assert by_ingested["headline"] == "Still learning."


def test_models_unavailable_banner_never_leaks_raw_reason() -> None:
    model = _banner(
        None,
        None,
        None,
        None,
        {"models": {"available": False, "reason": "no model registry wired"}},
    )
    assert model["tone"] == "warn"
    assert model["headline"] == (
        "The inference backend is running without learned load models."
    )
    assert model["detail"] == "Loads cannot be estimated until learning completes."
    assert "no model registry wired" not in model["headline"]
    assert "no model registry wired" not in model["detail"]
    assert any(link["href"] == "#/diagnostics" for link in model["links"])
    _assert_links(model["links"])


def test_low_quality_banner() -> None:
    model = _banner(None, None, None, {"overall_score": 0.33}, None)
    assert model["tone"] == "warn"
    assert model["headline"] == "33% of reader channels are current."
    assert model["detail"] == "Check Data quality for the readers that are stale or missing."
    assert any(link["href"] == "#/quality" for link in model["links"])
    _assert_links(model["links"])

    # A zero score is a real low score, not a missing value.
    zero = _banner(None, None, None, {"overall_score": 0}, None)
    assert zero["headline"] == "0% of reader channels are current."

    # The score may also arrive on /status.quality (Matrix view).
    from_status = _banner(None, {"quality": {"overall_score": 0.33}}, None, None, None)
    assert from_status["headline"] == "33% of reader channels are current."


def test_healthy_with_estimates_banner() -> None:
    snapshot = {
        "observed_at": "2026-12-22T13:46:39.700889Z",
        "device_estimates": [
            {"subject_id": "lamp", "point_w": 45.0, "identifiability": "identifiable"},
            {
                "subject_id": "tv",
                "point_w": None,
                "identifiability": "non_identifiable",
            },
        ],
    }
    model = _banner(
        {"status": "ok", "details": {"topology": {"configured": True}}},
        None,
        snapshot,
        {"overall_score": 0.95},
        None,
    )
    assert model["tone"] == "ok"
    assert model["headline"] == "Running."
    assert model["detail"].startswith("1 of 2 loads estimated, last update ")
    _assert_links(model["links"])

    # A measured 0 W load is still a published estimate, not "missing".
    zero_measured = {
        "observed_at": "2026-12-22T13:46:39.700889Z",
        "device_estimates": [{"subject_id": "plug", "point_w": 0.0}],
    }
    measured = _banner(
        {"status": "ok", "details": {"topology": {"configured": True}}},
        None,
        zero_measured,
        {"overall_score": 0.95},
        None,
    )
    assert measured["tone"] == "ok"
    assert measured["detail"].startswith("1 of 1 loads estimated, last update ")


def test_partial_and_null_payloads_stay_quiet_and_never_throw() -> None:
    quiet = {"tone": "quiet", "headline": "", "detail": "", "links": []}
    assert _banner(None, None, None, None, None) == quiet
    assert _banner({}, {}, None, None, None) == quiet
    assert _banner({"details": {}}, None, None, None, None) == quiet
    assert _banner({"details": {"topology": {}}}, None, None, None, None) == quiet
    assert _banner(None, None, None, {}, None) == quiet
    # Partial garbage never throws.
    assert _banner("junk", 42, [1], "x", {"models": None})["tone"] == "quiet"


def test_render_banner_builds_csp_safe_dom() -> None:
    _require_node()
    program = (
        "import { statusBanner, renderStatusBanner } from './reasons.js';\n"
        "const quiet = renderStatusBanner(statusBanner(null, null, null, null, null));\n"
        "const model = { tone: 'warn', headline: 'Learning has 0 samples.',\n"
        "  detail: 'Check the Home Assistant connection and wait for readers to report.',\n"
        "  links: [\n"
        "    { href: '#/diagnostics', text: 'Diagnostics' },\n"
        "    { href: '#/debug', text: 'Debug trace' },\n"
        "    { href: 'https://example.invalid/x', text: 'External' },\n"
        "    { href: '#/devices', text: 'Devices' },\n"
        "    { href: '#/quality', text: 'Data quality' },\n"
        "  ] };\n"
        "const node = renderStatusBanner(model);\n"
        "const anchors = [];\n"
        "const walk = (n) => { for (const c of n.children || []) { if (c.tagName === 'a') anchors.push({ href: c.attrs.href, text: c.textContent, attrs: Object.keys(c.attrs) }); walk(c); } };\n"
        "walk(node);\n"
        "console.log(JSON.stringify({\n"
        "  quietIsNull: quiet === null,\n"
        "  nullInputIsNull: renderStatusBanner(null) === null,\n"
        "  className: node.className,\n"
        "  role: node.attrs.role,\n"
        "  tone: node.dataset.tone,\n"
        "  text: node.textContent,\n"
        "  anchors,\n"
        "}));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert out["quietIsNull"] is True
    assert out["nullInputIsNull"] is True
    assert out["className"] == "status-banner"
    assert out["role"] == "status"
    assert out["tone"] == "warn"
    assert out["text"].startswith("Learning has 0 samples.")
    assert len(out["anchors"]) == 3
    assert [a["href"] for a in out["anchors"]] == [
        "#/diagnostics",
        "#/debug",
        "#/devices",
    ]
    for anchor in out["anchors"]:
        assert not any(key.startswith("on") for key in anchor["attrs"]), anchor
    # Never the shell's unreachable .banner id.
    assert 'id="banner"' not in json.dumps(out)


def test_real_live_payload_states_and_link_caps() -> None:
    health = _live("health")
    status = _live("status")
    snapshot = _live("snapshot")
    quality = _live("quality")
    diagnostics = _live("diagnostics")

    overview = _banner(health, status, snapshot, None, None)
    assert overview["tone"] == "info"
    assert overview["headline"] == "Still learning."
    # The live dev.10 health publishes 28 topology devices, so the banner counts
    # devices (the topology universe), not the single snapshot estimate row.
    assert overview["detail"] == "1 of 28 devices estimated so far; learning has not accepted a sample yet."
    assert [link["href"] for link in overview["links"]] == ["#/devices", "#/quality", "#/diagnostics"]
    _assert_links(overview["links"])

    topology = _banner(health, status, None, None, None)
    assert topology["headline"] == "Still learning."
    _assert_links(topology["links"])

    matrix = _banner(None, status, snapshot, None, None)
    assert matrix["headline"] == "Still learning."
    _assert_links(matrix["links"])

    quality_view = _banner(None, None, None, quality, None)
    assert quality_view["headline"] == "33% of reader channels are current."
    _assert_links(quality_view["links"])

    diagnostics_view = _banner(None, status, None, None, diagnostics)
    assert diagnostics_view["headline"] == "Still learning."
    _assert_links(diagnostics_view["links"])

    # The live status quality block is the low-quality fact without health.
    status_low = {"quality": {"overall_score": 0.33}}
    from_status = _banner(None, status_low, None, None, None)
    assert from_status["headline"] == "33% of reader channels are current." 

    # The real payload has a configured topology, so no view may claim
    # "not configured" from a partial read.
    for result in (overview, topology, matrix, quality_view, diagnostics_view):
        assert result["headline"] != "No circuits are declared yet."
        blob = json.dumps(result)
        assert "no model registry wired" not in blob


# --------------------------------------------------------------------------- #
# Banner placement in the shared views (one import + one call each)
# --------------------------------------------------------------------------- #


def test_each_shared_view_wires_one_banner_call() -> None:
    for name in SHARED_VIEWS:
        source = (UI_DIR / name).read_text(encoding="utf-8")
        imports = re.findall(
            r"import\s*\{[^}]*\}\s*from\s*'\./reasons\.js';", source
        )
        assert len(imports) == 1, f"{name}: expected exactly one reasons.js import"
        assert "renderStatusBanner" in imports[0]
        assert "statusBanner" in imports[0]
        calls = re.findall(r"statusBanner\(", source)
        assert len(calls) == 1, f"{name}: expected exactly one statusBanner call"


_FETCH_STUB = r"""
const __requests = [];
globalThis.__api = {};
globalThis.fetch = async (url, init) => {
  const method = (init && init.method) || 'GET';
  const path = String(url).replace(/^.*\/api\/v1/, '');
  __requests.push([method, path]);
  const key = path.split('?')[0];
  if (method === 'GET' && key in globalThis.__api) {
    const body = JSON.stringify(globalThis.__api[key]);
    return { ok: true, status: 200, text: async () => body };
  }
  return { ok: false, status: 404, text: async () => '{"error":"not_found"}' };
};
document.querySelector = () => null;
document.querySelectorAll = () => [];
"""


def _find_status_banner(root) -> str | None:
    stack = [root]
    while stack:
        node = stack.pop()
        if "status-banner" in str(getattr(node, "className", "")).split():
            return node.textContent
        stack.extend(getattr(node, "children", []) or [])
    return None


def test_overview_places_banner_after_critical_notices() -> None:
    _require_node()
    health = _live("health")
    health["status"] = "error"
    health["database"] = "corrupt"
    health["details"]["learning_status"] = {"samples_seen": 12}
    health["details"]["samples_ingested"] = 12
    api = {
        "/health": health,
        "/status": _live("status"),
        "/snapshot": _live("snapshot"),
        "/devices": _live("devices"),
        "/residuals": _live("residuals"),
    }
    program = (
        "import { renderOverview } from './view-overview.js';\n"
        f"globalThis.__api = {lit(api)};\n"
        "const root = document.createElement('div');\n"
        "document.body.append(root);\n"
        "const ctl = new AbortController();\n"
        "await renderOverview(root, ctl.signal);\n"
        "const lines = root.children.map((c) => ({ cls: c.className || '', text: c.textContent.slice(0, 80) }));\n"
        "const banner = root.children.find((c) => String(c.className || '').split(' ').includes('status-banner'));\n"
        "const errIdx = root.children.findIndex((c) => c.textContent.includes('Engine reports an error'));\n"
        "const bannerIdx = root.children.indexOf(banner);\n"
        "console.log(JSON.stringify({ lines, errIdx, bannerIdx, bannerText: banner ? banner.textContent : null }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM + _FETCH_STUB)
    assert out["bannerText"] is not None, out["lines"]
    assert "Engine reports an error" not in out["bannerText"]
    assert out["errIdx"] >= 0 and out["errIdx"] < out["bannerIdx"]
    assert out["lines"][0]["text"].startswith("Home overview")


def test_matrix_places_banner_after_page_head_and_keeps_matrix_first() -> None:
    _require_node()
    matrix = _live("matrix")
    api = {
        "/matrix": matrix,
        "/devices": _live("devices"),
        "/snapshot": _live("snapshot"),
        "/status": _live("status"),
    }
    program = (
        "globalThis.setTimeout = () => 0;\n"
        "import { renderMatrix } from './view-matrix.js';\n"
        f"globalThis.__api = {lit(api)};\n"
        "const root = document.createElement('div');\n"
        "document.body.append(root);\n"
        "const ctl = new AbortController();\n"
        "await renderMatrix(root, ctl.signal);\n"
        "const first = root.children[0];\n"
        "const bannerIdx = root.children.findIndex((c) => String(c.className || '').split(' ').includes('status-banner'));\n"
        "console.log(JSON.stringify({ firstClass: first.className, firstText: first.textContent, bannerIdx, bannerText: bannerIdx >= 0 ? root.children[bannerIdx].textContent : null }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM + _FETCH_STUB)
    assert out["firstClass"] == "page-head"
    assert out["firstText"].startswith("Matrix")
    assert out["bannerIdx"] == 1
    assert out["bannerText"] is not None
    assert "Still learning." in out["bannerText"]


def test_quality_and_diagnostics_place_the_banner_under_the_page_head() -> None:
    _require_node()
    api = {
        "/quality": _live("quality"),
        "/diagnostics": _live("diagnostics"),
        "/status": _live("status"),
    }
    program = (
        "import { renderQuality } from './view-quality.js';\n"
        "import { renderDiagnostics } from './view-diagnostics.js';\n"
        f"globalThis.__api = {lit(api)};\n"
        "const out = {};\n"
        "for (const [name, fn] of [['quality', renderQuality], ['diagnostics', renderDiagnostics]]) {\n"
        "  const root = document.createElement('div');\n"
        "  document.body.append(root);\n"
        "  const ctl = new AbortController();\n"
        "  await fn(root, ctl.signal);\n"
        "  const idx = root.children.findIndex((c) => String(c.className || '').split(' ').includes('status-banner'));\n"
        "  out[name] = {\n"
        "    head: root.children[0].className,\n"
        "    headText: root.children[0].textContent,\n"
        "    bannerIdx: idx,\n"
        "    bannerText: idx >= 0 ? root.children[idx].textContent : null,\n"
        "  };\n"
        "}\n"
        "console.log(JSON.stringify(out));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM + _FETCH_STUB)
    assert out["quality"]["head"] == "page-head"
    assert out["quality"]["headText"].startswith("Data quality")
    assert out["quality"]["bannerIdx"] == 1
    assert "33% of reader channels are current." in out["quality"]["bannerText"]
    assert out["diagnostics"]["head"] == "page-head"
    assert out["diagnostics"]["headText"].startswith("Diagnostics")
    assert out["diagnostics"]["bannerIdx"] == 1
    assert out["diagnostics"]["bannerText"]


def test_topology_places_banner_under_page_head_with_live_status() -> None:
    _require_node()
    live_health = _live("health")
    live_status = _live("status")
    api = {
        "/topology/v3": {
            "version_id": "topo-10",
            "version": 10,
            "status": "active",
            "edges": [],
            "primary_display_tree": [],
        },
        "/endpoints": {"endpoints": []},
        "/topology/tree": {"version": 2, "roots": [], "flat": {}, "notes": []},
        "/status": live_status,
        "/health": live_health,
    }
    program = (
        "import { renderTopology } from './view-topology.js';\n"
        "import { slots } from './slots.js';\n"
        "import { topologyLearningBanner, topologyDiscoverSlot, discoverWindowSelect } from './view-discover.js';\n"
        "Object.assign(slots, { topologyLearningBanner, topologyDiscoverSlot, discoverWindowSelect,\n"
        "  runDiscovery: () => {}, reviewTopologyEdges: () => {} });\n"
        "Node.prototype.scrollIntoView = function () {};\n"
        "Node.prototype.focus = function () {};\n"
        "Node.prototype.querySelectorAll = function () { return []; };\n"
        f"globalThis.__api = {lit(api)};\n"
        "const root = document.createElement('div');\n"
        "document.body.append(root);\n"
        "const ctl = new AbortController();\n"
        "await renderTopology(root, ctl.signal);\n"
        "const idx = root.children.findIndex((c) => String(c.className || '').split(' ').includes('status-banner'));\n"
        "console.log(JSON.stringify({ head: root.children[0].className, headText: root.children[0].textContent, bannerIdx: idx, bannerText: idx >= 0 ? root.children[idx].textContent : null }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM + _FETCH_STUB)
    assert out["head"] == "page-head"
    assert out["headText"].startswith("Topology")
    assert out["bannerIdx"] >= 1
    assert out["bannerText"] is not None
    assert "Still learning." in out["bannerText"]


# --------------------------------------------------------------------------- #
# absentReason (P1-2 panel helper)
# --------------------------------------------------------------------------- #


def test_absent_reason_turns_engine_facts_into_short_reasons() -> None:
    _require_node()
    program = (
        "import { absentReason, ABSENT_FALLBACK } from './reasons.js';\n"
        "console.log(JSON.stringify({\n"
        "  fallbackConst: ABSENT_FALLBACK,\n"
        "  nonIdentifiable: absentReason('matrix', { identifiability: 'non_identifiable' }),\n"
        "  grouped: absentReason('matrix', { identifiability: 'non_identifiable', group_id: 'grp_1' }),\n"
        "  stale: absentReason('matrix', { stale: true, stale_reason: 'age=8m' }),\n"
        "  staleBare: absentReason('matrix', { stale: true }),\n"
        "  noModel: absentReason('matrix', { model_validity: 'no_unknown_model' }),\n"
        "  invalid: absentReason('card', { model_validity: 'invalid' }),\n"
        "  tier0: absentReason('card', { confidence_tier: 'tier_0_unknown' }),\n"
        "  evidenceTier0: absentReason('card', { evidence_tier: 'tier_0_unknown' }),\n"
        "  cycle: absentReason('cycle', {}),\n"
        "  silent: absentReason('matrix', {}),\n"
        "  silentNull: absentReason('card', null),\n"
        "  silentUndef: absentReason(undefined, undefined),\n"
        "}));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert out["fallbackConst"] == "reason not reported"
    assert out["nonIdentifiable"] == (
        "not yet an estimate (positions unidentifiable — shared circuit)"
    )
    assert "group" in out["grouped"] and "unidentifiable" in out["grouped"]
    assert out["stale"] == "reader stale (last sample 8m)"
    assert out["staleBare"] == "reader stale (no recent sample)"
    assert out["noModel"] == "no numeric unknown load published"
    assert out["invalid"] == "not learned yet"
    assert out["tier0"] == "not learned yet"
    assert out["evidenceTier0"] == "not learned yet"
    assert out["cycle"] == "no value in this cycle"
    for key in ("silent", "silentNull", "silentUndef"):
        assert out[key] == "reason not reported", (key, out[key])


# --------------------------------------------------------------------------- #
# P1-2: absent reason beside an absent value in the Matrix cell (P1-2 panel)
# --------------------------------------------------------------------------- #


def _compact(cell: dict) -> dict:
    _require_node()
    program = (
        "import { matrixCompactCell } from './matrix-cell.js';\n"
        f"const cell = {lit(cell)};\n"
        "const node = matrixCompactCell(cell);\n"
        "const kids = node.children.map((c) => ({ cls: c.className, text: c.textContent }));\n"
        "console.log(JSON.stringify({ cls: node.className, title: node.attrs.title, text: node.textContent, kids }));\n"
    )
    return run_esm(program, shim=EVENT_DOM_SHIM)


def test_matrix_compact_cell_explains_non_identifiable_estimate() -> None:
    out = _compact({
        "row_kind": "device",
        "row_id": "pd_tv",
        "reader_id": "ct_shared",
        "mapping": {"observability": "direct", "mapping_status": "confirmed"},
        "power": {
            "measurement_status": "unknown",
            "estimated_power_w": None,
            "bounds": {"lower_w": 0, "upper_w": 100},
        },
        "identifiability": "non_identifiable",
        "group_id": "grp_shared",
    })
    assert out["cls"] == "matrix-cell-compact matrix-cat-group_only"
    assert out["kids"][0]["cls"] == "matrix-cell-line"
    assert out["kids"][1]["cls"] == "matrix-cell-text"
    reason = next(k for k in out["kids"] if k["cls"] == "matrix-cell-reason")
    assert reason["text"] == (
        "not yet an estimate (positions unidentifiable — group)"
    )
    assert "not yet an estimate (positions unidentifiable" in out["text"]
    assert "reason not reported" not in out["text"]
    assert "not yet an estimate" in out["title"]


def test_matrix_compact_cell_absent_reason_falls_back_when_engine_is_silent() -> None:
    silent = _compact({
        "row_kind": "device",
        "row_id": "pd_x",
        "reader_id": "ct_x",
        "mapping": {"observability": "unknown", "mapping_status": "unknown"},
        "power": {"measurement_status": "unknown", "estimated_power_w": None},
    })
    assert silent["kids"][0]["cls"] == "matrix-cell-line"
    assert any(k["cls"] == "matrix-cell-text" for k in silent["kids"])
    assert "reason not reported" in silent["text"]

    conflicted = _compact({
        "row_kind": "device",
        "row_id": "pd_y",
        "reader_id": "ct_y",
        "mapping": {"observability": "unknown", "mapping_status": "conflicted"},
        "power": {"measurement_status": "unknown", "estimated_power_w": None},
    })
    assert any(
        k["cls"] == "matrix-cell-reason" and k["text"] == "mapping is conflicted"
        for k in conflicted["kids"]
    )
    assert "reason not reported" not in conflicted["text"]

    stale = _compact({
        "row_kind": "device",
        "row_id": "pd_z",
        "reader_id": "ct_z",
        "mapping": {"observability": "direct", "mapping_status": "confirmed"},
        "power": {"measurement_status": "unknown", "estimated_power_w": None},
        "stale": True,
        "stale_reason": "8m ago",
    })
    assert "reader stale" in stale["text"]
    assert "reason not reported" not in stale["text"]


def test_matrix_cells_card_reader_column_applies_the_absent_reason() -> None:
    """The legacy cell-detail card renders the reason beside a blank value."""
    _require_node()
    program = (
        "import { matrixCellsCard, matrixCompactCell } from './matrix-cell.js';\n"
        "const mapping = {\n"
        "  readers: ['ct_shared'],\n"
        "  cells: [\n"
        "    { device_id: 'pd_tv', reader_id: 'ct_shared', status: 'non_identifiable',\n"
        "      observability: 'shared', relation_type: 'shared',\n"
        "      sources_used: [], evidence_count: 0 },\n"
        "    { device_id: 'pd_lamp', reader_id: 'ct_shared', status: 'unknown',\n"
        "      observability: 'unknown', relation_type: 'unknown',\n"
        "      sources_used: [], evidence_count: 0 },\n"
        "  ],\n"
        "  coverage: { counts: { cell_count: 2, by_status: {}, by_cardinality: {} } },\n"
        "};\n"
        "const card = matrixCellsCard(mapping);\n"
        "const compact = matrixCompactCell({ mapping: { observability: 'direct', mapping_status: 'confirmed' }, power: { measurement_status: 'measured', estimated_power_w: 0.0 } });\n"
        "console.log(JSON.stringify({ card: card.textContent, compactHasReason: compact.children.some((c) => c.className === 'matrix-cell-reason') }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert "not yet an estimate (positions unidentifiable — shared circuit)" in out["card"]
    assert "reason not reported" in out["card"]
    assert out["compactHasReason"] is False


def test_matrix_compact_cell_keeps_a_measured_zero_clean() -> None:
    out = _compact({
        "row_kind": "device",
        "row_id": "pd_plug",
        "reader_id": "plug_2b1a",
        "mapping": {"observability": "direct", "mapping_status": "confirmed"},
        "power": {"measurement_status": "measured", "estimated_power_w": 0.0},
        "identifiability": "identifiable",
    })
    assert out["cls"] == "matrix-cell-compact matrix-cat-directly_measured"
    assert "0.00 W" in out["text"]
    assert not any(k["cls"] == "matrix-cell-reason" for k in out["kids"])

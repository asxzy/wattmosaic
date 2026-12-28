"""dev.17 user-simulation fixes (dev.16 persona confirmation leftovers).

Each test pins one confirmed dev.16 leftover, executed against the real
shipped ES modules (and, where noted, the real documents) through
``tests/unit/panel_harness.py``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.unit.panel_harness import DOM_SHIM, EVENT_DOM_SHIM, lit, node_path, run_esm

REPO_ROOT = Path(__file__).resolve().parents[2]
UI_DIR = REPO_ROOT / "addon" / "ui"
FIXTURE_ROOT = REPO_ROOT / "tests" / "fixtures"
LIVE22 = FIXTURE_ROOT / "v3_live_2026-12-22"
LIVE24 = FIXTURE_ROOT / "v3_live_2026-12-24"
LIVE25 = FIXTURE_ROOT / "v3_live_2026-12-25"
DEV15 = FIXTURE_ROOT / "v3_live_dev15_2026-12-25"

PLUG_ID = "pd_from_ha_2b1a8126a74b6d8e4baab1d4ac93c8bf"
SOFFIT_EAST_ID = "dev_auto_exterior_soffit_east"
STRIP_ID = "dev_auto_master_ensuite_bathroom_master_ensuite_bathroom_strip_lights"
NO_CELL_ID = "dev_auto_basement_bathroom_basement_bathroom_toilet_pot_lights"


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


def _load(directory: Path, *names: str) -> dict[str, dict]:
    return {
        name: json.loads((directory / f"{name}.json").read_text(encoding="utf-8"))
        for name in names
    }


@pytest.fixture(scope="module")
def live22() -> dict[str, dict]:
    return _load(LIVE22, "health", "status", "snapshot", "matrix")


@pytest.fixture(scope="module")
def live24() -> dict[str, dict]:
    return _load(
        LIVE24, "health", "status", "snapshot", "devices", "matrix", "endpoints",
        "quality", "diagnostics", "residuals",
    )


@pytest.fixture(scope="module")
def live25() -> dict[str, dict]:
    return _load(LIVE25, "health", "status", "snapshot", "devices", "matrix", "endpoints")


@pytest.fixture(scope="module")
def dev15() -> dict[str, dict]:
    return _load(
        DEV15, "health", "status", "snapshot", "devices", "matrix", "endpoints",
        "quality", "diagnostics", "residuals",
    )


def _down(fixture: dict[str, dict]) -> tuple[dict, dict]:
    health = {
        **fixture["health"], "status": "degraded", "ha_connected": False,
        "details": {**fixture["health"].get("details", {}), "ha_state": "disconnected"},
    }
    status = {**fixture["status"], "status": "degraded", "ha_connected": False}
    return health, status


# --------------------------------------------------------------------------- #
# 1. Zero-samples banner counts published estimates and says so honestly
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("fixture_name", "total"),
    [("live22", 28), ("live24", 34), ("live25", 34), ("dev15", 38)],
)
def test_zero_samples_banner_counts_the_published_measured_estimate(
    request: pytest.FixtureRequest, fixture_name: str, total: int
) -> None:
    """dev.16 P1/P2: "No readings yet — 0 of N devices estimated" was false."""
    _require_node()
    fixture = request.getfixturevalue(fixture_name)
    program = (
        "import { statusBanner } from './reasons.js';\n"
        f"const health = {lit(fixture['health'])};\n"
        f"const status = {lit(fixture['status'])};\n"
        f"const snapshot = {lit(fixture['snapshot'])};\n"
        "console.log(JSON.stringify({ banner: statusBanner(health, status, snapshot, null, null) }));\n"
    )
    banner = run_esm(program, shim=DOM_SHIM)["banner"]
    assert banner["headline"] == "Still learning.", banner
    assert banner["tone"] == "info", banner
    assert banner["detail"] == (
        f"1 of {total} devices estimated so far; learning has not accepted a sample yet."
    ), banner
    assert "No readings yet" not in banner["detail"], banner


def test_zero_samples_banner_wording_for_partial_zero_and_absent_loads() -> None:
    """The branch distinguishes some estimates, none, no loads, and topology-null."""
    _require_node()
    def est(sid, point, status, ident):
        return {"subject_id": sid, "point_w": point, "status": status,
                "identifiability": ident, "subject_kind": "device"}

    base_health = {
        "status": "ok", "ha_connected": True,
        "details": {"topology": {"configured": True},
                    "learning_status": {"samples_seen": 0}},
    }
    snap_some = {'device_estimates': [
        est('a', None, 'unknown', 'insufficient_evidence'),
        est('b', 0.3, 'measured', 'identifiable'),
        est('c', None, 'unknown', 'insufficient_evidence'),
    ]}
    snap_zero = {'device_estimates': [
        est('a', None, 'unknown', 'insufficient_evidence'),
        est('b', None, 'unknown', 'insufficient_evidence'),
    ]}
    program = (
        "import { statusBanner } from './reasons.js';\n"
        f"const health = {lit(base_health)};\n"
        f"const snapSome = {lit(snap_some)};\n"
        f"const snapZero = {lit(snap_zero)};\n"
        "const health28 = { ...health, details: { ...health.details,\n"
        "  topology: { configured: true, devices: 28 } } };\n"
        "console.log(JSON.stringify({\n"
        "  some: statusBanner(health, null, snapSome, null, null),\n"
        "  zero: statusBanner(health, null, snapZero, null, null),\n"
        "  topologyNull: statusBanner(health28, null, null, null, null),\n"
        "  noLoads: statusBanner({ ...health, details: { ...health.details, topology: { configured: true, devices: 0 } } }, null, { device_estimates: [] }, null, null),\n"
        "  absent: statusBanner(health, null, null, null, null),\n"
        "}));\n"
    )
    out = run_esm(program, shim=DOM_SHIM)
    assert out["some"]["detail"] == (
        "1 of 3 loads estimated so far; learning has not accepted a sample yet."
    ), out["some"]
    assert out["zero"]["detail"] == "No readings yet — 0 of 2 loads estimated.", out["zero"]
    assert out["topologyNull"]["detail"] == "No readings yet — 0 of 28 devices estimated.", out["topologyNull"]
    assert out["noLoads"]["detail"] == (
        "No readings yet. Loads appear here once readers report a sample."
    ), out["noLoads"]
    assert out["absent"]["detail"] == (
        "No readings yet. Loads appear here once readers report a sample."
    ), out["absent"]


# --------------------------------------------------------------------------- #
# 2. Overview merges the first-run detail into its one banner
# --------------------------------------------------------------------------- #


_OVERVIEW_BANNER_SCRIPT = r"""
const __requests = [];
globalThis.__api = API;
const notFound = { error: 'not_found', detail: 'Not Found', retryable: false };
globalThis.fetch = async (url) => {
  const path = String(url).replace(/^.*\/api\/v1/, '');
  __requests.push(path);
  const key = path.split('?')[0];
  if (key in globalThis.__api) {
    const value = globalThis.__api[key];
    if (value === null) return { ok: false, status: 404, text: async () => JSON.stringify(notFound) };
    return { ok: true, status: 200, text: async () => JSON.stringify(value) };
  }
  return { ok: false, status: 404, text: async () => JSON.stringify(notFound) };
};
document.querySelector = () => null;
document.querySelectorAll = () => [];
Node.prototype.scrollIntoView = function () {};
Node.prototype.focus = function () {};
Node.prototype.querySelectorAll = function () { return []; };
"""


def _overview(api: dict) -> dict:
    program = (
        _OVERVIEW_BANNER_SCRIPT.replace("API", lit(api))
        + "import { renderOverview } from './view-overview.js';\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "await renderOverview(root, new AbortController().signal);\n"
        + "const walk = (n, out = []) => { out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };\n"
        + "const __has = (n, cls) => String((n && n.className) || '').split(/\\s+/).includes(cls);\n"
        + "const nodes = walk(root);\n"
        + "const banners = nodes.filter((n) => __has(n, 'status-banner'));\n"
        + "const notices = nodes.filter((n) => n.tagName === 'div' && __has(n, 'notice'));\n"
        + "const first = notices.find((n) => String(n.textContent || '').startsWith('Still learning'));\n"
        + "console.log(JSON.stringify({\n"
        + "  bannerCount: banners.length,\n"
        + "  banners: banners.map((b) => ({ text: b.textContent, tone: b.dataset ? b.dataset.tone : null, merged: b.dataset ? b.dataset.merged : null })),\n"
        + "  notices: notices.map((n) => String(n.textContent || '').slice(0, 160)),\n"
        + "  duplicateNotice: Boolean(first),\n"
        + "  text: root.textContent,\n"
        + "  requests: __requests,\n"
        + "}));\n"
    )
    return run_esm(program, shim=EVENT_DOM_SHIM)


def _overview_api(fixture: dict[str, dict], **overrides) -> dict:
    api = {
        "/health": fixture["health"],
        "/status": fixture["status"],
        "/snapshot": fixture["snapshot"],
        "/devices": fixture["devices"],
        "/matrix": fixture["matrix"],
        "/endpoints": fixture["endpoints"],
        "/residuals": fixture.get("residuals"),
        "/quality": fixture.get("quality"),
        "/diagnostics": fixture.get("diagnostics"),
    }
    api.update(overrides)
    return api


def test_overview_has_one_merged_still_learning_banner_and_no_duplicate_notice(
    dev15: dict[str, dict],
) -> None:
    """dev.16 P2: two stacked "Still learning" boxes on the Overview."""
    _require_node()
    out = _overview(_overview_api(dev15))
    assert out["bannerCount"] == 1, out["banners"]
    assert out["duplicateNotice"] is False, out["notices"]
    banner = out["banners"][0]
    assert banner["tone"] == "info", banner
    assert banner["merged"] == "true", banner
    assert "Still learning." in banner["text"], banner["text"]
    assert "1 of 38 devices estimated so far; learning has not accepted a sample yet." in banner["text"], banner["text"]
    # dev.30: the merged banner no longer repeats the count as "measured yet".
    assert "measured yet" not in banner["text"], banner["text"]
    # First-run detail keeps both plain explanations, not a second callout.
    assert "Accounted for says 0%" in banner["text"], banner["text"]
    assert "Snapshot quality" in banner["text"], banner["text"]
    assert "results appear here as readers report" in banner["text"].lower(), banner["text"]


def test_overview_synthetic_first_run_merges_counts_and_keeps_healthy_banner(
    dev15: dict[str, dict],
) -> None:
    """The generic first-run notice folds in when no health banner replaced it."""
    _require_node()
    health = {**dev15["health"], "details": {**dev15["health"]["details"]}}
    health["details"].pop("topology", None)
    status = {**dev15["status"], "learning": None,
              "inference": {**dev15["status"].get("inference", {}),
                            "backend_status": {**dev15["status"].get("inference", {}).get("backend_status", {}),
                                               "learning_status": None}}}
    snapshot = {
        "observed_at": "2026-12-25T01:34:00Z",
        "reconciliation": {"main_w": 0.0, "identified_w": 0.0, "group_w": 0.0, "unknown_w": 0.0},
        "device_estimates": [
            {"subject_id": "a", "point_w": None, "status": "unknown", "identifiability": "insufficient_evidence"},
            {"subject_id": "b", "point_w": 0.3, "status": "measured", "identifiability": "identifiable"},
            {"subject_id": "c", "point_w": None, "status": "unknown", "identifiability": "insufficient_evidence"},
        ],
    }
    out = _overview(_overview_api(dev15, **{"/health": health, "/snapshot": snapshot, "/matrix": None,
                                            "/devices": [], "/residuals": None, "/status": status}))
    assert out["bannerCount"] == 1, out["banners"]
    assert out["duplicateNotice"] is False, out["notices"]
    assert out["banners"][0]["merged"] == "true", out["banners"][0]
    assert "1 of 3 loads estimated so far; learning has not accepted a sample yet." in out["banners"][0]["text"]


def test_overview_ha_down_keeps_the_single_disconnected_banner_without_first_run_notice(
    dev15: dict[str, dict],
) -> None:
    _require_node()
    health, status = _down(dev15)
    out = _overview(_overview_api(dev15, **{"/health": health, "/status": status}))
    assert out["bannerCount"] == 1, out["banners"]
    assert out["banners"][0]["tone"] == "warn", out["banners"][0]
    assert "Home Assistant is not connected." in out["banners"][0]["text"]
    assert out["banners"][0].get("merged") != "true", out["banners"][0]
    assert out["duplicateNotice"] is False, out["notices"]


def test_status_banner_without_extra_detail_is_unchanged() -> None:
    """A plain statusBanner model renders the same DOM shape as before."""
    _require_node()
    program = (
        "import { renderStatusBanner } from './reasons.js';\n"
        "const model = { tone: 'info', headline: 'H', detail: 'D', links: [{ href: '#/devices', text: 'Devices' }] };\n"
        "const node = renderStatusBanner(model);\n"
        "const body = node.children[0];\n"
        "console.log(JSON.stringify({\n"
        "  paragraphs: body.children.filter((c) => c.tagName === 'p').map((p) => p.textContent),\n"
        "  merged: node.dataset.merged,\n"
        "}));\n"
    )
    out = run_esm(program, shim=DOM_SHIM)
    assert out["paragraphs"] == ["D"], out
    assert out.get("merged") is None, out


# --------------------------------------------------------------------------- #
# 3. Matrix and Quality show the HA-down banner when /health says disconnected
# --------------------------------------------------------------------------- #


_MATRIX_RENDER_SCRIPT = r"""
const __requests = [];
globalThis.__api = API;
const notFound = { error: 'not_found', detail: 'Not Found', retryable: false };
globalThis.fetch = async (url) => {
  const path = String(url).replace(/^.*\/api\/v1/, '');
  __requests.push(path);
  const key = path.split('?')[0];
  if (key in globalThis.__api) {
    const value = globalThis.__api[key];
    if (value === null) return { ok: false, status: 404, text: async () => JSON.stringify(notFound) };
    return { ok: true, status: 200, text: async () => JSON.stringify(value) };
  }
  return { ok: false, status: 404, text: async () => JSON.stringify(notFound) };
};
globalThis.setTimeout = () => 0;
document.querySelector = () => null;
document.querySelectorAll = () => [];
Node.prototype.scrollIntoView = function () {};
Node.prototype.focus = function () {};
Node.prototype.querySelectorAll = function () { return []; };
import { renderMatrix } from './view-matrix.js';
const root = document.createElement('div');
document.body.append(root);
await renderMatrix(root, new AbortController().signal);
const walk = (n, out = []) => { out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };
const __has = (n, cls) => String((n && n.className) || '').split(/\s+/).includes(cls);
const banners = walk(root).filter((n) => __has(n, 'status-banner'));
const placeholder = walk(root).find((n) => n.tagName === 'input' && __has(n, 'matrix-filter'));
console.log(JSON.stringify({
  banners: banners.map((b) => ({ text: b.textContent, tone: b.dataset ? b.dataset.tone : null, merged: b.dataset ? b.dataset.merged : null })),
  placeholder: placeholder ? placeholder.attrs.placeholder || placeholder.placeholder : null,
  skewText: walk(root).filter((n) => __has(n, 'matrix-cell-skew')).map((n) => ({ text: n.textContent, title: n.attrs ? n.attrs.title : null })).slice(0, 1),
  requests: __requests,
}));
"""


def test_matrix_ha_down_banner_uses_live_health_and_distance_from_first_run(
    live24: dict[str, dict],
) -> None:
    """dev.16 P1: Matrix showed stale "0 of 2 loads" and no HA-down banner."""
    _require_node()
    health, status = _down(live24)
    api = {
        "/matrix": live24["matrix"],
        "/devices": live24["devices"],
        "/snapshot": live24["snapshot"],
        "/status": status,
        "/health": health,
    }
    out = run_esm(_MATRIX_RENDER_SCRIPT.replace("API", lit(api)), shim=EVENT_DOM_SHIM)
    assert len(out["banners"]) == 1, out["banners"]
    banner = out["banners"][0]
    assert banner["tone"] == "warn", banner
    assert "Home Assistant is not connected." in banner["text"], banner
    assert "Check the Home Assistant connection" in banner["text"], banner
    assert "No readings yet" not in banner["text"], banner
    assert "Still learning." not in banner["text"], banner
    assert banner.get("merged") != "true", banner
    assert "/health" in out["requests"], out["requests"]


def test_matrix_connected_zero_samples_banner_counts_measured_estimate(
    live24: dict[str, dict],
) -> None:
    _require_node()
    api = {
        "/matrix": live24["matrix"],
        "/devices": live24["devices"],
        "/snapshot": live24["snapshot"],
        "/status": live24["status"],
        "/health": live24["health"],
    }
    out = run_esm(_MATRIX_RENDER_SCRIPT.replace("API", lit(api)), shim=EVENT_DOM_SHIM)
    assert len(out["banners"]) == 1, out["banners"]
    banner = out["banners"][0]
    assert banner["tone"] == "info", banner
    assert banner["text"].startswith("Still learning."), banner["text"]
    assert "1 of 34 devices estimated so far; learning has not accepted a sample yet." in banner["text"], banner
    assert "0 of 2 loads" not in banner["text"], banner


_QUALITY_RENDER_SCRIPT = r"""
const __requests = [];
globalThis.__api = API;
const notFound = { error: 'not_found', detail: 'Not Found', retryable: false };
globalThis.fetch = async (url) => {
  const path = String(url).replace(/^.*\/api\/v1/, '');
  __requests.push(path);
  const key = path.split('?')[0];
  if (key in globalThis.__api) {
    const value = globalThis.__api[key];
    if (value === null) return { ok: false, status: 404, text: async () => JSON.stringify(notFound) };
    return { ok: true, status: 200, text: async () => JSON.stringify(value) };
  }
  return { ok: false, status: 404, text: async () => JSON.stringify(notFound) };
};
document.querySelector = () => null;
document.querySelectorAll = () => [];
Node.prototype.scrollIntoView = function () {};
Node.prototype.focus = function () {};
Node.prototype.querySelectorAll = function () { return []; };
import { renderQuality } from './view-quality.js';
const root = document.createElement('div');
document.body.append(root);
await renderQuality(root, new AbortController().signal);
const walk = (n, out = []) => { out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };
const __has = (n, cls) => String((n && n.className) || '').split(/\s+/).includes(cls);
console.log(JSON.stringify({
  banners: walk(root).filter((n) => __has(n, 'status-banner')).map((b) => ({ text: b.textContent, tone: b.dataset ? b.dataset.tone : null })),
  requests: __requests,
}));
"""


def test_quality_ha_down_banner_uses_live_health(live24: dict[str, dict]) -> None:
    """dev.16: Quality read /health=null and could not say HA was disconnected."""
    _require_node()
    health, status = _down(live24)
    api = {
        "/quality": live24["quality"],
        "/matrix": live24["matrix"],
        "/endpoints": live24["endpoints"],
        "/status": status,
        "/health": health,
    }
    out = run_esm(_QUALITY_RENDER_SCRIPT.replace("API", lit(api)), shim=EVENT_DOM_SHIM)
    assert "/health" in out["requests"], out["requests"]
    assert len(out["banners"]) == 1, out["banners"]
    banner = out["banners"][0]
    assert banner["tone"] == "warn", banner
    assert "Home Assistant is not connected." in banner["text"], banner
    assert "Check the Home Assistant connection" in banner["text"], banner


# --------------------------------------------------------------------------- #
# 4. Diagnostics says "Report generated", not "Report OK"
# --------------------------------------------------------------------------- #


def test_diagnostics_engine_card_says_report_generated(dev15: dict[str, dict]) -> None:
    """dev.16 P7: "Report OK Yes" beside a Degraded engine read as engine OK."""
    _require_node()
    health, status = _down(dev15)
    report = {
        **dev15["diagnostics"],
        "engine_health": {"status": "ok", "engine_version": "0.3.0-dev.16",
                          "learning_active": True, "uptime_seconds": 9999},
        "home_assistant": {**dev15["diagnostics"].get("home_assistant", {}),
                           "connected": True, "state": "connected"},
    }
    program = (
        "const __requests = [];\n"
        "globalThis.__api = API;\n"
        "globalThis.fetch = async (url) => {\n"
        "  const path = String(url).replace(/^.*\\/api\\/v1/, '');\n"
        "  __requests.push(path);\n"
        "  const key = path.split('?')[0];\n"
        "  if (key in globalThis.__api) return { ok: true, status: 200, text: async () => JSON.stringify(globalThis.__api[key]) };\n"
        "  return { ok: false, status: 404, text: async () => '{\"error\":\"not_found\"}' };\n"
        "};\n"
        "document.querySelector = () => null;\n"
        "document.querySelectorAll = () => [];\n"
        "Node.prototype.scrollIntoView = function () {};\n"
        "Node.prototype.focus = function () {};\n"
        "Node.prototype.querySelectorAll = function () { return []; };\n"
        "import { renderDiagnostics } from './view-diagnostics.js';\n"
        "const root = document.createElement('div');\n"
        "document.body.append(root);\n"
        "await renderDiagnostics(root, new AbortController().signal);\n"
        "const walk = (n, out = []) => { out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };\n"
        "const cards = walk(root).filter((n) => n.tagName === 'section' && String(n.className || '').includes('card'));\n"
        "const engine = cards.find((c) => walk(c).some((k) => k.tagName === 'h2' && k.textContent === 'Engine'));\n"
        "console.log(JSON.stringify({ engine: engine ? engine.textContent : null }));\n"
    ).replace("API", lit({"/diagnostics": report, "/status": status, "/health": health}))
    engine = run_esm(program, shim=EVENT_DOM_SHIM)["engine"]
    assert engine and "Report generated" in engine, engine
    assert "Yes" in engine, engine
    assert "Report OK" not in engine, engine


# --------------------------------------------------------------------------- #
# 5. Matrix cell drill: no device estimate -> per-reader cell evidence only
# --------------------------------------------------------------------------- #


_DRILL_SCRIPT = r"""
import { matrixCellDrill, matrixDrillDrawer } from './matrix-drill.js';
const cell = CELL;
const payload = PAYLOAD;
const context = CONTEXT === null ? null : CONTEXT;
const direct = matrixCellDrill(cell, payload);
const drawer = context === null ? null : matrixDrillDrawer('cell', { ...context, cell, payload });
console.log(JSON.stringify({
  direct: direct.textContent,
  drawer: drawer ? drawer.textContent : null,
}));
"""


def _run_cell_drill(cell: dict, payload: dict, context: dict | None = None) -> dict:
    program = (
        _DRILL_SCRIPT
        .replace("CELL", lit(cell))
        .replace("PAYLOAD", lit(payload))
        .replace("CONTEXT", lit(context))
    )
    return run_esm(program, shim=EVENT_DOM_SHIM)


def _cell(payload: dict, row_id: str, reader_id: str) -> dict:
    return next(
        c for c in payload["cells"]
        if c["row_id"] == row_id and c["reader_id"] == reader_id
    )


def test_matrix_cell_drill_no_estimate_override_is_per_reader_evidence_only(
    live24: dict[str, dict],
) -> None:
    """dev.16: a cell-only drill graded "Identifiable" with 0.00-0.00 bounds."""
    _require_node()
    cell = _cell(live24["matrix"], SOFFIT_EAST_ID, "refoss_main_panel_l2")
    context = {
        "devices": live24["devices"],
        "snapshot": live24["snapshot"],
        "payload": live24["matrix"],
        "cell": cell,
    }
    out = _run_cell_drill(cell, live24["matrix"], context)
    text = out["drawer"]
    assert text is not None
    assert "Not yet estimated — cell evidence only" in text, text[:800]
    assert "Estimate—" in text, text[:800]
    assert "Bounds—" in text, text[:800]
    assert "IdentifiabilityPer-reader matrix cells only" in text, text[:800]
    assert "No device-level estimate has been published for this load yet" in text, text
    assert "Mapping status" in text and "Confidence components" in text, text
    assert "Identifiable" not in text, text
    assert "0.00 W – 0.00 W" not in text, text
    assert "Per-reader cell bounds are evidence only: 0.00 W – upper bound unknown." in text, text
    # Direct two-argument call keeps its published-card behaviour for pinned tests.
    direct = out["direct"]
    assert "Estimate0.00 W" in direct or "0.00 W – upper bound unknown" in direct, direct[:800]


def test_matrix_cell_drill_measured_plug_keeps_its_real_grade(live24: dict[str, dict]) -> None:
    """A measured Plug with a published device estimate is not overridden."""
    _require_node()
    cell = next(
        c for c in live24["matrix"]["cells"]
        if c["row_id"] == PLUG_ID
    )
    context = {
        "devices": live24["devices"],
        "snapshot": live24["snapshot"],
        "payload": live24["matrix"],
        "cell": cell,
    }
    text = _run_cell_drill(cell, live24["matrix"], context)["drawer"]
    assert "Identifiable" in text, text[:800]
    assert "0.00 W – 0.00 W" in text, text[:800]
    assert "cell evidence only" not in text, text[:800]


def test_matrix_cell_drill_override_never_claims_device_identifiable() -> None:
    """Context override handles its three interval phrases, includes the cell's bounds only."""
    _require_node()
    base_cell = {
        "row_id": "dev_x", "row_kind": "device", "reader_id": "r1",
        "identifiability": "identifiable",
        "mapping": {"mapping_status": "confirmed", "observability": "direct"},
        "power": {"measurement_status": "measured", "estimated_power_w": 0.0,
                  "bounds": {"lower_w": 0.0, "upper_w": 0.0}},
        "confidence": {"identifiability": 0.5},
    }
    payload = {"columns": [], "rows": [], "cells": []}

    def run(bounds: dict) -> str:
        cell = {**base_cell, "power": {**base_cell["power"], "bounds": bounds}}
        return _run_cell_drill(cell, payload, {"devices": [], "snapshot": None})["drawer"]

    # dev.31 G3: this cell carries a published numeric estimate
    # (measurement_status measured, estimated_power_w 0.0, identifiable), so it
    # is a real 0 W estimate now, not the cell-evidence-only branch.  The
    # override still applies to a cell with no numeric estimate.
    no_estimate = {**base_cell,
                   "power": {"measurement_status": "unknown", "estimated_power_w": None,
                             "bounds": {"lower_w": None, "upper_w": None}},
                   "identifiability": "insufficient_evidence"}

    def run_no_estimate(bounds: dict) -> str:
        cell = {**no_estimate, "power": {**no_estimate["power"], "bounds": bounds}}
        return _run_cell_drill(cell, payload, {"devices": [], "snapshot": None})["drawer"]

    for text in (run({"lower_w": 0.0, "upper_w": None}),
                 run({"lower_w": None, "upper_w": 1.5}),
                 run({})):
        assert "Not yet estimated — cell evidence only" not in text, text[:600]
        assert "Estimate0.00 W" in text or "Estimate" in text, text[:600]
    low_only = run_no_estimate({"lower_w": 0.0, "upper_w": None})
    high_only = run_no_estimate({"lower_w": None, "upper_w": 1.5})
    none = run_no_estimate({})
    for text in (low_only, high_only, none):
        assert "Not yet estimated — cell evidence only" in text, text[:600]
        assert "Identifiable" not in text, text[:600]
        assert "Per-reader matrix cells only" in text, text[:600]
    assert "Per-reader cell bounds are evidence only: 0.00 W – upper bound unknown." in low_only, low_only
    assert "Per-reader cell bounds are evidence only: lower bound unknown – 1.50 W." in high_only, high_only
    assert "Per-reader cell bounds are evidence only and are not a device-level bound." in none, none


# --------------------------------------------------------------------------- #
# 6. Stale cell visible text, filter placeholder, overview endpoint sentence
# --------------------------------------------------------------------------- #


def test_matrix_stale_cell_shows_plain_visible_text_and_keeps_raw_ids_in_title(
    live24: dict[str, dict],
) -> None:
    """dev.16: the visible skew label printed raw version ids."""
    _require_node()
    out = run_esm(_MATRIX_RENDER_SCRIPT.replace("API", lit({
        "/matrix": live24["matrix"],
        "/devices": live24["devices"],
        "/snapshot": live24["snapshot"],
        "/status": live24["status"],
        "/health": live24["health"],
    })), shim=EVENT_DOM_SHIM)
    assert out["skewText"], out
    assert out["skewText"][0]["text"] == "Older version", out["skewText"][0]
    assert "topo-" not in out["skewText"][0]["text"], out["skewText"][0]
    # dev.31 G3: with Raw IDs off the tooltip uses plain version labels
    # (Topology v173 / Mapping v29), never raw topo-/map- ids.
    title = out["skewText"][0]["title"] or ""
    assert "topo-" not in title and "map-" not in title, title
    assert "Topology v" in title and "Mapping v" in title, title
    assert out["placeholder"] == "Filter the matrix…", out["placeholder"]


def test_overview_matrix_summary_does_not_claim_get_matrix_endpoint(
    live24: dict[str, dict],
) -> None:
    """dev.16: the Matrix summary footnote leaked the endpoint name."""
    _require_node()
    program = (
        "import { overviewMatrixPayload, matrixSummaryCard, v3ViewModel } from './view-overview.js';\n"
        f"const snapshot = {lit(live24['snapshot'])};\n"
        f"const devices = {lit(live24['devices'])};\n"
        f"const residuals = {lit(live24['residuals'])};\n"
        f"const matrix = {lit(live24['matrix'])};\n"
        "const payload = overviewMatrixPayload(snapshot, devices, residuals, matrix);\n"
        "const model = v3ViewModel(payload);\n"
        "const card = matrixSummaryCard(model, { fromMatrix: true, snapshot });\n"
        "const fallback = matrixSummaryCard(model, { fromMatrix: false, snapshot });\n"
        "console.log(JSON.stringify({ card: card.textContent, fallback: fallback.textContent }));\n"
    )
    out = run_esm(program, shim=DOM_SHIM)
    assert "From the matrix summary, reconciled with the snapshot. Columns are never summed across readers." in out["card"], out["card"]
    assert "GET /api/v1/matrix" not in out["card"], out["card"]
    assert "From GET /api/v1/matrix" not in out["card"], out["card"]
    assert "Derived from the snapshot; GET /api/v1/matrix was not available. Columns are never summed across readers." in out["fallback"], out["fallback"]


# --------------------------------------------------------------------------- #
# 7. Devices: lone-pairing grammar in the no-estimate explanation
# --------------------------------------------------------------------------- #


_FETCH_STUB = r"""
globalThis.__api = API;
globalThis.fetch = async (url) => {
  const path = String(url).replace(/^.*\/api\/v1/, '');
  const key = path.split('?')[0];
  if (key in globalThis.__api) {
    const value = globalThis.__api[key];
    if (value === null) return { ok: false, status: 404, text: async () => '{"error":"not_found"}' };
    return { ok: true, status: 200, text: async () => JSON.stringify(value) };
  }
  return { ok: false, status: 404, text: async () => '{"error":"not_found"}' };
};
document.querySelector = () => null;
document.querySelectorAll = () => [];
Node.prototype.scrollIntoView = function () {};
Node.prototype.focus = function () {};
Node.prototype.querySelectorAll = function () { return []; };
"""


def _render_device(device_id: str, api: dict) -> str:
    program = (
        _FETCH_STUB.replace("API", lit(api))
        + "import { state } from './core.js';\n"
        + "import { renderDevice } from './view-devices.js';\n"
        + f"state.deviceId = {lit(device_id)};\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "await renderDevice(root, new AbortController().signal);\n"
        + "console.log(JSON.stringify({ text: root.textContent }));\n"
    )
    return run_esm(program, shim=EVENT_DOM_SHIM)["text"]


def _device_api(fixture: dict[str, dict], device_id: str) -> dict:
    return {
        "/devices": fixture["devices"],
        "/matrix": fixture["matrix"],
        "/endpoints": fixture["endpoints"],
        "/health": fixture["health"],
        "/status": fixture["status"],
        f"/matrix/rows/{device_id}": [],
        f"/devices/{device_id}/records": [],
    }


def test_no_estimate_device_detail_pluralises_pairings_and_report(
    live24: dict[str, dict],
) -> None:
    """dev.16: "1 such pairing observe this load and report ..."."""
    _require_node()
    text = _render_device(NO_CELL_ID, _device_api(live24, NO_CELL_ID))
    assert "A matrix cell is one pairing of one load with one reader" in text, text[:1200]

    # A load with exactly one cell reads singular throughout.
    one_cell = _cell(live24["matrix"], SOFFIT_EAST_ID, "refoss_main_panel_l2")
    api = _device_api(live24, SOFFIT_EAST_ID)
    api[f"/matrix/rows/{SOFFIT_EAST_ID}"] = [one_cell]
    text_one = _render_device(SOFFIT_EAST_ID, api)
    assert "1 such pairing observes this load and reports" in text_one, text_one[:1400]
    assert "1 such pairing " not in text_one.replace("1 such pairing observes", ""), text_one[:1400]
    assert "pairings observe" not in text_one and "pairing observe" not in text_one.replace("pairing observes", "")

    one_cell_ident = {
        **one_cell,
        "identifiability": "identifiable",
        "mapping": {**(one_cell.get("mapping") or {}), "mapping_status": "confirmed"},
        "power": {**(one_cell.get("power") or {}),
                  "measurement_status": "estimated"},
    }
    api_ident = _device_api(live24, SOFFIT_EAST_ID)
    api_ident[f"/matrix/rows/{SOFFIT_EAST_ID}"] = [one_cell_ident]
    text_one_ident = _render_device(SOFFIT_EAST_ID, api_ident)
    assert "1 such pairing covers this load with per-reader estimates" in text_one_ident, text_one_ident[:1400]


# --------------------------------------------------------------------------- #
# 8. Device detail: measured 0.00 W is a real zero; confidence score explained
# --------------------------------------------------------------------------- #


def test_plug_detail_explains_real_zero_and_confidence_identifiability_score(
    live24: dict[str, dict],
) -> None:
    """dev.16 P5: "Identifiable" beside "Identifiability 0%" and 0.0 W vs 0.00 W."""
    _require_node()
    out = run_esm(
        _FETCH_STUB.replace("API", lit(_device_api(live24, PLUG_ID)))
        + "import { state } from './core.js';\n"
        + "import { renderDevice } from './view-devices.js';\n"
        + f"state.deviceId = {lit(PLUG_ID)};\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "await renderDevice(root, new AbortController().signal);\n"
        + "const walk = (n, out = []) => { out.push(n); for (const c of n.children || []) if (c instanceof Node) walk(c, out); return out; };\n"
        + "const cards = walk(root).filter((n) => n.tagName === 'section' && String(n.className || '').includes('card'));\n"
        + "const byTitle = (t) => walk(cards).find((c) => walk(c).some((h) => h.tagName === 'h2' && h.textContent === t));\n"
        + "console.log(JSON.stringify({\n"
        + "  text: root.textContent,\n"
        + "  estimate: (byTitle('Estimate') || {}).textContent || '',\n"
        + "  source: (walk(cards).filter((c) => walk(c).some((h) => h.tagName === 'h2' && h.textContent === 'Estimate')).length),\n"
        + "}));\n",
        shim=EVENT_DOM_SHIM,
    )
    text = out["text"]
    # Pinned facts stay: real 0.00 W point and categorical grade.
    assert "Identifiable" in text, text[:1600]
    assert "0.00 W" in text, text[:1600]
    # A measured zero is a real reading, not a missing value.
    explanation = (
        "A measured 0.00 W is a real zero reading (the load is idle or nothing is plugged in), not a missing value."
    )
    assert explanation in text, text[:2000]
    # The 0% identifiability confidence component is an engineering score,
    # separate from the categorical identifiability grade.
    assert "engineering confidence score" in text.lower(), text[:3000]
    assert "separate from the categorical identifiability grade" in text.lower(), text[:3000]
    # Existing measured-plug facts stay.
    assert "Direct measured" in text or "Direct reading" in text, text[:2000]
    assert "0.00 W – 0.00 W" in text, text[:2000]
    assert "No learned model" not in text, text[:2000]
    assert "Sample count" not in text, text[:2000]
    assert "NaN" not in text and "undefined" not in text and "null" not in text


def test_plug_detail_explanations_do_not_change_the_no_estimate_card(
    dev15: dict[str, dict],
) -> None:
    """Strip Lights has no published estimate and must stay cell-evidence only."""
    _require_node()
    text = _render_device(STRIP_ID, _device_api(dev15, STRIP_ID))
    assert "No estimate yet for this device" in text, text[:1200]
    assert "A measured 0.00 W is a real zero reading" not in text, text
    assert "Identifiable" not in text, text[:2000]
    assert "0.00 W – 0.00 W" not in text, text[:2000]


def test_positive_measured_plug_does_not_get_the_zero_explanation(
    live25: dict[str, dict],
) -> None:
    """A measured 0.3 W Plug is not zero and keeps the original explanation."""
    _require_node()
    text = _render_device(PLUG_ID, _device_api(live25, PLUG_ID))
    assert "A measured 0.00 W is a real zero reading" not in text, text[:2000]
    assert "0.3" in text, text[:1600]


def test_unknown_estimate_detail_does_not_get_the_plug_only_explanations() -> None:
    _require_node()
    dev = {
        "subject_kind": "device", "subject_id": "pd_shared_unknown", "display_name": "Shared lamp",
        "point_w": None, "bounds": {"lower_w": None, "upper_w": None, "basis": "unavailable"},
        "status": "unknown", "identifiability": "non_identifiable", "group_id": "grp_shared",
        "method": "none",
        "confidence": {"identifiability": 1.0, "freshness": None, "measurement_quality": None},
        "source_reader_ids": [], "updated_at": "2026-12-25T01:19:27.381985Z",
        "provisional": False, "unavailable_reason": "shared_ct_mapping_unconfirmed",
    }
    api = {
        "/devices": [dev], "/matrix": {}, "/endpoints": [], "/health": {},
        "/status": {}, "/matrix/rows/pd_shared_unknown": [],
        "/devices/pd_shared_unknown/records": [],
    }
    text = _render_device("pd_shared_unknown", api)
    assert "A measured 0.00 W is a real zero reading" not in text, text[:2000]
    assert "Freshness" not in text, text
    assert "Measurement quality" not in text, text


# --------------------------------------------------------------------------- #
# 9. CSS-level controls: show-more hidden works; 44 px tap targets
# --------------------------------------------------------------------------- #


def test_show_more_buttons_hide_once_expanded_and_44px_targets_exist() -> None:
    """dev.16 P3/P4: hidden buttons stayed visible; small inline controls."""
    css = (UI_DIR / "app.css").read_text(encoding="utf-8")
    assert ".device-more-btn[hidden]" in css and ".quality-more-btn[hidden]" in css, css
    assert "display: none !important" in css
    assert ".skip-link" in css and "min-height: 44px" in css and "min-width: 44px" in css
    assert ".help-link" in css
    assert ".footer a" in css
    assert ".hier .hier-link" in css

"""Reconciliation of the P0 and P1 panel work on merged main.

These tests pin the gaps P1 flagged in P0-owned files and the banner coverage
the merge promised:

* Overview cards have one distinct empty state each (the group copy is the
  P1 wording) instead of repeating "None published for this cycle.";
* empty version-history, suspected-change and event-evidence cards are hidden
  and their call sites never append a null node;
* absent values carry a short reason from ``absentReason`` and reader/load ids
  show the human label first with the raw id secondary;
* every view, including Devices and Debug, places the status banner under its
  page head.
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

PLUG_DEVICE_ID = "pd_from_ha_2b1a8126a74b6d8e4baab1d4ac93c8bf"
PLUG_READER_ID = "plug_2b1a8126a74b6d8e4baab1d4ac93c8bf"


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


def _live(name: str) -> dict:
    return json.loads((LIVE / f"{name}.json").read_text(encoding="utf-8"))


def _api() -> dict:
    return {
        "/health": _live("health"),
        "/status": _live("status"),
        "/snapshot": _live("snapshot"),
        "/devices": _live("devices"),
        "/matrix": _live("matrix"),
        "/endpoints": _live("endpoints"),
        "/residuals": _live("residuals"),
        "/quality": _live("quality"),
        "/diagnostics": _live("diagnostics"),
    }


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
    const body = JSON.stringify(value);
    return { ok: true, status: 200, text: async () => body };
  }
  return { ok: false, status: 404, text: async () => '{"error":"not_found"}' };
};
"""

_WALK_JS = r"""
function __walk(node, pred, out = []) {
  if (!node) return out;
  if (pred(node)) out.push(node);
  for (const c of (node.children || [])) __walk(c, pred, out);
  return out;
}
const __hasClass = (node, cls) => String(node && node.className || '').split(/\s+/).includes(cls);
function __cardByTitle(root, title) {
  const cards = __walk(root, (n) => n.tagName === 'section' && __hasClass(n, 'card'));
  for (const c of cards) {
    const h = __walk(c, (n) => n.tagName === 'h2')[0];
    if (h && h.textContent === title) return c;
  }
  return null;
}
"""


# --------------------------------------------------------------------------- #
# P1-5 — Overview empty states are distinct and single per card
# --------------------------------------------------------------------------- #


def test_overview_empty_cards_use_distinct_single_empty_states() -> None:
    _require_node()
    program = (
        _FETCH_STUB
        + _WALK_JS
        + "import { renderOverview } from './view-overview.js';\n"
        + f"globalThis.__api = {lit(_api())};\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "await renderOverview(root, new AbortController().signal);\n"
        + "const groups = __cardByTitle(root, 'Group estimates');\n"
        + "const unknown = __cardByTitle(root, 'Unknown loads');\n"
        + "const residual = __cardByTitle(root, 'Residual by reader');\n"
        + "const hints = (c) => c ? __walk(c, (n) => n.tagName === 'p' && __hasClass(n, 'stat-hint')).map((n) => n.textContent) : [];\n"
        + "console.log(JSON.stringify({\n"
        + "  rootText: root.textContent,\n"
        + "  groupText: groups ? groups.textContent : null,\n"
        + "  unknownText: unknown ? unknown.textContent : null,\n"
        + "  residualText: residual ? residual.textContent : null,\n"
        + "  groupHints: hints(groups),\n"
        + "  unknownHints: hints(unknown),\n"
        + "}));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert out["groupText"] is not None, out["rootText"][:500]
    assert out["unknownText"] is not None, out["rootText"][:500]
    assert out["residualText"] is not None
    assert "No groups yet — groups appear when loads share a circuit" in out["groupText"]
    assert "None published for this cycle." not in out["rootText"]
    assert "None published for this cycle." not in out["groupText"]
    assert "None published for this cycle." not in out["unknownText"]
    # One empty state per card, not a repeated sentence.
    assert len(out["groupHints"]) == 1, out["groupHints"]
    assert len(out["unknownHints"]) == 1, out["unknownHints"]
    assert out["groupHints"][0] != out["unknownHints"][0]
    # The residual card has live reader totals, so it renders rows, not a hint.
    assert "Refoss main panel L1" in out["residualText"]


# --------------------------------------------------------------------------- #
# P1-5 — empty version history / suspected changes / event evidence are hidden
# --------------------------------------------------------------------------- #


def test_empty_history_suspected_and_evidence_cards_return_null() -> None:
    _require_node()
    program = (
        "import { versionHistoryCard, suspectedChangesCard, eventEvidenceCard } from './view-devices.js';\n"
        "const emptyStatus = { learning: {}, audit: { last_pass: { configuration_changes: [] } } };\n"
        "const emptyDiag = { errors: { recent_system_events: [], recent_quality_events: [] } };\n"
        "const populatedStatus = { audit: { last_pass: { configuration_changes: [\n"
        "  { kind: 'reader_reassign', status: 'suspected', occurred_at: '2026-12-22T13:00:00Z' },\n"
        "] } } };\n"
        "const populatedDiag = { errors: { recent_system_events: [\n"
        "  { category: 'configuration_change', message: 'changed', timestamp: '2026-12-22T13:00:00Z' },\n"
        "] } };\n"
        "console.log(JSON.stringify({\n"
        "  versionNull: versionHistoryCard(null, null, null) === null,\n"
        "  versionEmpty: versionHistoryCard({}, null, null) === null,\n"
        "  versionLive: versionHistoryCard({ version: 3, status: 'active' }, null, null) !== null,\n"
        "  suspectedNull: suspectedChangesCard(emptyStatus, emptyDiag) === null,\n"
        "  suspectedLive: suspectedChangesCard(populatedStatus, emptyDiag) !== null,\n"
        "  evidenceNull: eventEvidenceCard(emptyDiag, null) === null,\n"
        "  evidenceLive: eventEvidenceCard(populatedDiag, null) !== null,\n"
        "}));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert out == {
        "versionNull": True,
        "versionEmpty": True,
        "versionLive": True,
        "suspectedNull": True,
        "suspectedLive": True,
        "evidenceNull": True,
        "evidenceLive": True,
    }


def test_diagnostics_hides_empty_cards_and_never_appends_null() -> None:
    _require_node()
    program = (
        _FETCH_STUB
        + _WALK_JS
        + "import { renderDiagnostics } from './view-diagnostics.js';\n"
        + f"globalThis.__api = {lit({'/diagnostics': _live('diagnostics'), '/status': _live('status')})};\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "await renderDiagnostics(root, new AbortController().signal);\n"
        + "const headings = __walk(root, (n) => n.tagName === 'h2').map((n) => n.textContent);\n"
        + "console.log(JSON.stringify({\n"
        + "  headings,\n"
        + "  hasNullChild: root.children.some((c) => c === null || c === undefined),\n"
        + "  firstClass: root.children[0] && root.children[0].className,\n"
        + "}));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert "Suspected configuration changes" not in out["headings"], out["headings"]
    assert "Event evidence" not in out["headings"], out["headings"]
    assert out["hasNullChild"] is False
    assert out["firstClass"] == "page-head"


def test_topology_and_device_detail_guard_hidden_cards() -> None:
    _require_node()
    program = (
        _FETCH_STUB
        + _WALK_JS
        + "import { renderTopology } from './view-topology.js';\n"
        + "import { slots } from './slots.js';\n"
        + "import { topologyLearningBanner, topologyDiscoverSlot, discoverWindowSelect } from './view-discover.js';\n"
        + "Object.assign(slots, { topologyLearningBanner, topologyDiscoverSlot, discoverWindowSelect,\n"
        + "  runDiscovery: () => {}, reviewTopologyEdges: () => {} });\n"
        + "Node.prototype.scrollIntoView = function () {};\n"
        + "Node.prototype.focus = function () {};\n"
        + "Node.prototype.querySelectorAll = function () { return []; };\n"
        + "const health = { status: 'ok', details: { topology: { configured: true, state: 'structural' } } };\n"
        + "globalThis.__api = {\n"
        + "  '/topology/v3': { version_id: null, version: null, status: null, edges: [], primary_display_tree: [],\n"
        + "    discovery: { counts: { candidate: 0, provisional: 0, structural: 0, conflicted: 0 } } },\n"
        + "  '/endpoints': { endpoints: [] },\n"
        + "  '/topology/tree': { version: 2, roots: [], flat: {}, notes: [], stats: {} },\n"
        + "  '/status': { learning: {}, audit: { last_pass: { configuration_changes: [] } } },\n"
        + "  '/health': health,\n"
        + "};\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "await renderTopology(root, new AbortController().signal);\n"
        + "const headings = __walk(root, (n) => n.tagName === 'h2').map((n) => n.textContent);\n"
        + "console.log(JSON.stringify({\n"
        + "  headings,\n"
        + "  hasNullChild: root.children.some((c) => c === null || c === undefined),\n"
        + "}));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert "Version history" not in out["headings"], out["headings"]
    assert "Suspected configuration changes" not in out["headings"], out["headings"]
    assert out["hasNullChild"] is False


# --------------------------------------------------------------------------- #
# P1-2 / P1-4 — absent reasons and human labels on Overview and Devices
# --------------------------------------------------------------------------- #


def test_device_cards_show_absent_reasons_and_human_labels() -> None:
    _require_node()
    non_ident = {
        "subject_kind": "device",
        "subject_id": "pd_tv",
        "display_name": "Living room TV",
        "point_w": None,
        "status": "unknown",
        "identifiability": "non_identifiable",
        "group_id": "grp_shared",
        "bounds": {"lower_w": 0.0, "upper_w": 100.0},
        "source_reader_ids": ["ct_shared"],
        "updated_at": "2026-12-22T13:45:39Z",
    }
    observed = [{
        "reader_id": PLUG_READER_ID,
        "status": "confirmed",
        "observability": "direct",
        "drill": "/matrix/cells/x/y",
    }]
    residuals = _live("residuals")
    program = (
        _FETCH_STUB
        + _WALK_JS
        + "import { deviceEstimate } from './labels.js';\n"
        + "import { absentReason } from './reasons.js';\n"
        + "import { deviceCard, deviceHero, v3DeviceEstimateCard, observedByReadersCard, v3HistoryCard, residualDecompositionCard, v3DeviceModel } from './view-devices.js';\n"
        + f"const nonIdent = {lit(non_ident)};\n"
        + f"const observed = {lit(observed)};\n"
        + f"const residuals = {lit(residuals)};\n"
        + "const maps = { devices: new Map([['pd_tv', 'Living room TV']]), readers: new Map([['plug_2b1a8126a74b6d8e4baab1d4ac93c8bf', 'Plug']]) };\n"
        + "const reason = absentReason('card', { identifiability: 'non_identifiable', group_id: 'grp_shared' });\n"
        + "const card = deviceCard(deviceEstimate(nonIdent, maps));\n"
        + "const hero = deviceHero({ device_id: 'pd_tv', estimate: nonIdent }, { power_w: null, identifiability: 'non_identifiable', status: 'unknown', power_w_is_placeholder: true });\n"
        + "const model = v3DeviceModel({ device_id: 'pd_tv', name: 'Living room TV', estimate: nonIdent }, [], [], null, []);\n"
        + "model.observed_by = observed;\n"
        + "const estimateCard = v3DeviceEstimateCard(model);\n"
        + "const observedPlain = observedByReadersCard(model);\n"
        + "const observedLabelled = observedByReadersCard(model, maps);\n"
        + "const historyLabelled = v3HistoryCard(model, maps);\n"
        + "const residualPlain = residualDecompositionCard(residuals);\n"
        + "const residualLabelled = residualDecompositionCard(residuals, maps);\n"
        + "console.log(JSON.stringify({\n"
        + "  reason,\n"
        + "  cardText: card.textContent,\n"
        + "  cardHref: card.attrs.href,\n"
        + "  cardHasReasonClass: __walk(card, (n) => __hasClass(n, 'dc-reason') || __hasClass(n, 'absent-reason')).length > 0,\n"
        + "  heroText: hero.textContent,\n"
        + "  estimateText: estimateCard.textContent,\n"
        + "  observedPlainText: observedPlain.textContent,\n"
        + "  observedLabelledText: observedLabelled.textContent,\n"
        + "  observedHasRawId: __walk(observedLabelled, (n) => __hasClass(n, 'raw-id')).length > 0,\n"
        + "  historyLabelledText: historyLabelled.textContent,\n"
        + "  residualPlainText: residualPlain.textContent,\n"
        + "  residualLabelledText: residualLabelled.textContent,\n"
        + "  residualHasRawId: __walk(residualLabelled, (n) => __hasClass(n, 'raw-id')).length > 0,\n"
        + "}));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    expected_reason = "not yet an estimate (positions unidentifiable — group)"
    assert out["reason"] == expected_reason
    assert expected_reason in out["cardText"]
    assert "Living room TV" in out["cardText"]
    # The raw id stays in the link target, never on the card face.
    assert "pd_tv" not in out["cardText"]
    assert out["cardHref"] == "#/device/pd_tv"
    assert out["cardHasReasonClass"] is True
    assert expected_reason in out["heroText"]
    assert expected_reason in out["estimateText"]
    # Plain callers without maps keep the raw id.
    assert PLUG_READER_ID in out["observedPlainText"]
    assert "Plug" not in out["observedPlainText"]
    # With maps the human label is primary and the raw id stays secondary.
    assert "Plug" in out["observedLabelledText"]
    assert PLUG_READER_ID in out["observedLabelledText"]
    assert out["observedHasRawId"] is True
    assert "Plug" in out["historyLabelledText"]
    assert PLUG_READER_ID in out["historyLabelledText"]
    assert PLUG_READER_ID in out["residualPlainText"]
    assert "Plug" in out["residualLabelledText"]
    assert PLUG_READER_ID in out["residualLabelledText"]
    assert out["residualHasRawId"] is True


def test_overview_hero_and_lists_show_reasons_and_labelled_ids() -> None:
    _require_node()
    program = (
        _FETCH_STUB
        + _WALK_JS
        + "import { renderOverview, overviewHero, overviewDevices } from './view-overview.js';\n"
        + f"globalThis.__api = {lit(_api())};\n"
        + "const snapshot = globalThis.__api['/snapshot'];\n"
        + "const health = globalThis.__api['/health'];\n"
        + "const hero = overviewHero(snapshot.reconciliation, health, snapshot);\n"
        + "const unknownLegend = __walk(hero, (n) => __hasClass(n, 'legend-note'))[0] || null;\n"
        + "const top = overviewDevices(globalThis.__api['/devices'], snapshot, globalThis.__api['/matrix']);\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "await renderOverview(root, new AbortController().signal);\n"
        + "const residual = __cardByTitle(root, 'Residual by reader');\n"
        + "const numberIds = __walk(residual, (n) => __hasClass(n, 'v3-number-id'));\n"
        + "console.log(JSON.stringify({\n"
        + "  heroText: hero.textContent,\n"
        + "  unknownLegendReason: unknownLegend ? ((unknownLegend.dataset && unknownLegend.dataset.reason) || (__walk(unknownLegend, (n) => n.dataset && n.dataset.reason)[0] || {}).dataset?.reason || null) : null,\n"
        + "  topText: top.textContent,\n"
        + "  topRawIds: __walk(top, (n) => __hasClass(n, 'raw-id')).length,\n"
        + "  residualText: residual ? residual.textContent : null,\n"
        + "  residualRawIds: __walk(residual, (n) => __hasClass(n, 'raw-id')).length,\n"
        + "  numberIds: numberIds.map((n) => n.textContent),\n"
        + "}));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert "no numeric unknown load is published right now" in out["heroText"]
    # dev.31 G1: the Breakdown's Measured residual legend item carries the
    # no-numeric-unknown-load reason (the separate Unknown legend item is gone).
    assert out["unknownLegendReason"] == "no numeric unknown load published"
    assert "Measured residual" in out["heroText"]
    assert "Unknown" not in out["heroText"]
    # Overview top consumers (dev.30 F3): no device has a real value on this
    # fixture, so reader residual rows lead with the plain reader name and
    # keep the raw reader id secondary (hidden span).
    assert "Not yet attributed — reader residual" in out["topText"]
    assert "Refoss main panel L1" in out["topText"]
    assert "refoss_main_panel_l1" in out["topText"]
    assert out["topRawIds"] >= 1
    # Residual by reader: human label and raw reader id secondary.
    assert "Refoss main panel L1" in out["residualText"]
    assert "refoss_main_panel_l1" in out["residualText"]
    assert out["residualRawIds"] >= 1
    assert any("Refoss main panel L1" in text and "refoss_main_panel_l1" in text for text in out["numberIds"]), out["numberIds"]


# --------------------------------------------------------------------------- #
# P1-1 — status banner on every view, including Devices and Debug
# --------------------------------------------------------------------------- #


def test_devices_and_debug_views_render_the_status_banner_under_the_page_head() -> None:
    _require_node()
    samples = {
        "samples": [],
        "count": 0,
        "reader_id": None,
        "since": None,
        "until": None,
        "limit": 200,
        "raw_capture": {"days": 0, "enabled": False},
    }
    api = {
        "/health": _live("health"),
        "/status": _live("status"),
        "/devices": _live("devices"),
        "/matrix": _live("matrix"),
        "/endpoints": _live("endpoints"),
        "/events": [],
        "/runtime-metrics": {"loop_lag_s": {}, "event_queue": {"depth": 0}},
        "/samples": samples,
    }
    program = (
        _FETCH_STUB
        + "import { renderDevices } from './view-devices.js';\n"
        + "import { renderDebug } from './view-debug.js';\n"
        + f"globalThis.__api = {lit(api)};\n"
        + "const out = {};\n"
        + "for (const [name, fn] of [['devices', renderDevices], ['debug', renderDebug]]) {\n"
        + "  __requests.length = 0;\n"
        + "  const root = document.createElement('div');\n"
        + "  document.body.append(root);\n"
        + "  await fn(root, new AbortController().signal);\n"
        + "  out[name] = {\n"
        + "    firstClass: root.children[0] && root.children[0].className,\n"
        + "    secondClass: root.children[1] && root.children[1].className,\n"
        + "    bannerText: root.children[1] ? root.children[1].textContent : null,\n"
        + "    paths: __requests.map(([, p]) => p.split('?')[0]),\n"
        + "  };\n"
        + "}\n"
        + "console.log(JSON.stringify(out));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    for name in ("devices", "debug"):
        assert out[name]["firstClass"] == "page-head", (name, out[name])
        assert out[name]["secondClass"] == "status-banner", (name, out[name])
        assert "Still learning." in out[name]["bannerText"], (name, out[name])
    assert "/health" in out["devices"]["paths"]
    assert "/status" in out["devices"]["paths"]
    # Debug reuses the /health it already fetches; no extra route is added.
    assert out["debug"]["paths"].count("/health") == 1
    assert "/status" not in out["debug"]["paths"]


def test_every_view_wires_one_reasons_import_and_banner_call() -> None:
    views = (
        "view-overview.js",
        "view-devices.js",
        "view-topology.js",
        "view-quality.js",
        "view-diagnostics.js",
        "view-matrix.js",
        "view-debug.js",
    )
    for name in views:
        source = (UI_DIR / name).read_text(encoding="utf-8")
        imports = re.findall(r"import\s*\{[^}]*\}\s*from\s*'\./reasons\.js';", source)
        assert len(imports) == 1, f"{name}: expected exactly one reasons.js import"
        assert "renderStatusBanner" in imports[0]
        assert "statusBanner" in imports[0]
        calls = re.findall(r"(?<!render)statusBanner\(", source)
        assert len(calls) == 1, f"{name}: expected exactly one statusBanner call"
        assert "renderStatusBanner(statusBanner(" in source, name

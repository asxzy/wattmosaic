"""dev.31 panel fix G1 — Overview trust/layout, version rows, show-all, phone topbar.

The fixtures under ``tests/fixtures/v3_live_dev30_2026-12-27/`` are trimmed
copies of the live dev.30 API payload (captured 2026-12-27): unknown_w is null
with a 2,512 W measured residual on a 2,522 W main, topology version topo-1386,
mapping version map-292, 500 residual components, and a nested Refoss sub panel
L2 reader at 1,005 W inside the main panel L1 root meter.  Every test executes
the real shipped ES modules under node.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from tests.unit.panel_harness import EVENT_DOM_SHIM, lit, node_path, run_esm

REPO_ROOT = Path(__file__).resolve().parents[2]
UI_DIR = REPO_ROOT / "addon" / "ui"
FIXTURE_DIR = REPO_ROOT / "tests" / "fixtures" / "v3_live_dev30_2026-12-27"


def _load(name: str):
    return json.loads((FIXTURE_DIR / f"{name}.json").read_text(encoding="utf-8"))


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


@pytest.fixture(scope="module")
def dev30() -> dict:
    names = ("health", "status", "snapshot", "devices", "matrix", "endpoints", "residuals", "quality", "diagnostics")
    return {name: _load(name) for name in names}


_FETCH = r"""
const __requests = [];
globalThis.__api = globalThis.__api || {};
globalThis.fetch = async (url) => {
  const path = String(url).replace(/^.*\/api\/v1/, '');
  __requests.push(path);
  const key = path.split('?')[0];
  if (key in globalThis.__api && globalThis.__api[key] !== null) {
    const value = globalThis.__api[key];
    const body = JSON.stringify(value);
    return { ok: true, status: 200, text: async () => body };
  }
  return { ok: false, status: 404, text: async () => '{"error":"not_found"}' };
};
"""

_WALK = r"""
const __walk = (n, out = []) => {
  if (!n) return out;
  out.push(n);
  for (const c of n.children || []) if (c instanceof Node) __walk(c, out);
  return out;
};
const __hasClass = (n, cls) => String((n && n.className) || '').split(/\s+/).includes(cls);
const __hidden = (n) => Boolean(n && ((n.attrs && n.attrs.hidden !== undefined) || n.hidden === true));
const __visibleText = (n) => {
  if (!n) return '';
  if (__hidden(n)) return '';
  let out = n._text || '';
  for (const c of n.children || []) {
    if (c instanceof Node) out = (out + ' ' + __visibleText(c)).trim();
    else out = String(out + ' ' + c).trim();
  }
  return out.replace(/\s+/g, ' ').trim();
};
const __card = (root, title) => __walk(root).find((n) => {
  if (!__hasClass(n, 'card')) return false;
  const head = (n.children || []).find((c) => __hasClass(c, 'card-head'));
  return head && __walk(head).some((c) => c.tagName === 'h2' && c.textContent === title);
});
const __stats = (root) => __walk(root).filter((n) => __hasClass(n, 'stat')).map((c) => {
  const kids = c.children || [];
  const label = (kids.find((n) => __hasClass(n, 'stat-label')) || {}).textContent || '';
  const val = kids.find((n) => __hasClass(n, 'stat-value')) || { children: [] };
  const units = (val.children || []).filter((n) => __hasClass(n, 'unit')).map((n) => n.textContent);
  const value = (val.children || []).filter((n) => typeof n === 'string' || !__hasClass(n, 'unit'))
    .map((n) => (typeof n === 'string' ? n : n.textContent)).join('');
  const hint = (kids.find((n) => __hasClass(n, 'stat-hint')) || {}).textContent || '';
  const tone = (c.dataset && c.dataset.tone) || '';
  return { label, value, units, hint, tone };
});
const __titles = (root) => __walk(root).map((n) => (n.attrs && n.attrs.title) || '').filter(Boolean);
"""


def _api(dev: dict, **overrides) -> dict:
    api = {
        "/health": dev["health"],
        "/status": dev["status"],
        "/snapshot": dev["snapshot"],
        "/devices": dev["devices"],
        "/matrix": dev["matrix"],
        "/endpoints": dev["endpoints"],
        "/residuals": dev["residuals"],
        "/quality": dev["quality"],
        "/diagnostics": dev["diagnostics"],
    }
    api.update(overrides)
    return api


def _render_overview(api: dict, *, now_iso: str | None = None) -> dict:
    # Pin Date.now() so relative hints (core.ago) are deterministic regardless
    # of when the suite runs relative to the captured fixture timestamps.
    freeze = "" if now_iso is None else f"Date.now = () => Date.parse({lit(now_iso)});\n"
    program = (
        _FETCH
        + _WALK
        + freeze
        + "import { renderOverview } from './view-overview.js';\n"
        + "import { state } from './core.js';\n"
        + f"globalThis.__api = {lit(api)};\n"
        + "state.matrix.showRawIds = false;\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "await renderOverview(root, new AbortController().signal);\n"
        + "const decomp = __card(root, 'Residual decomposition');\n"
        + "const topTable = decomp ? __walk(decomp).find((n) => __hasClass(n, 'residual-decomposition-top')) : null;\n"
        + "const details = decomp ? __walk(decomp).find((n) => n.tagName === 'details') : null;\n"
        + "const more = __card(root, 'Residual by reader') ? __walk(__card(root, 'Residual by reader')).find((n) => n.tagName === 'details') : null;\n"
        + "let toggle = null;\n"
        + "if (more) {\n"
        + "  const summary = __walk(more).find((n) => n.tagName === 'summary');\n"
        + "  const closed = summary ? summary.textContent : null;\n"
        + "  more.open = true;\n"
        + "  more.fire('toggle');\n"
        + "  toggle = { closed, open: summary ? summary.textContent : null };\n"
        + "}\n"
        + "const hero = __walk(root).find((n) => __hasClass(n, 'hero-main'));\n"
        + "console.log(JSON.stringify({\n"
        + "  stats: __stats(root),\n"
        + "  heroVisible: hero ? __visibleText(hero) : '',\n"
        + "  heroTitles: hero ? __titles(hero) : [],\n"
        + "  reconVisible: __visibleText(__card(root, 'Reconciliation')),\n"
        + "  matrixVisible: __visibleText(__card(root, 'Matrix summary')),\n"
        + "  systemVisible: __visibleText(__card(root, 'Engine')),\n"
        + "  titles: __titles(root),\n"
        + "  visible: __visibleText(root),\n"
        + "  decomp: decomp ? {\n"
        + "    topRows: topTable ? __walk(topTable).filter((n) => n.tagName === 'tbody')[0].children.filter((r) => r.tagName === 'tr').length : null,\n"
        + "    topText: topTable ? topTable.textContent : null,\n"
        + "    topFirstRows: topTable ? __walk(topTable).filter((n) => n.tagName === 'tbody')[0].children.slice(0, 3).map((r) => r.textContent) : [],\n"
        + "    detailsCount: __walk(decomp).filter((n) => n.tagName === 'details').length,\n"
        + "    closed: details ? !(details.open === true || (details.attrs && details.attrs.open !== undefined)) : null,\n"
        + "    summary: details ? (__walk(details).find((n) => n.tagName === 'summary') || {}).textContent : null,\n"
        + "    bodyRows: details ? __walk(details).filter((n) => n.tagName === 'tbody')[0].children.filter((r) => r.tagName === 'tr').length : null,\n"
        + "    bodyText: details ? __visibleText(details) : null,\n"
        + "    visibleText: __visibleText(decomp),\n"
        + "    rawHidden: __walk(decomp).filter((n) => __hasClass(n, 'raw-id')).every(__hidden),\n"
        + "    rawCount: __walk(decomp).filter((n) => __hasClass(n, 'raw-id')).length,\n"
        + "  } : null,\n"
        + "  toggle,\n"
        + "  readerRows: __card(root, 'Residual by reader') ? __walk(__card(root, 'Residual by reader')).filter((n) => __hasClass(n, 'v3-number-row')).length : 0,\n"
        + "}));\n"
    )
    return run_esm(program, shim=EVENT_DOM_SHIM)


# --------------------------------------------------------------------------- #
# 1. Measured residual tile + "Where the watts went"
# --------------------------------------------------------------------------- #


def test_measured_residual_tile_leads_with_the_residual(dev30: dict) -> None:
    _require_node()
    out = _render_overview(_api(dev30))
    stats = {s["label"]: s for s in out["stats"]}
    assert list(stats) == ["Main power", "Accounted for", "Measured residual", "Engine", "Snapshot quality"]
    tile = stats["Measured residual"]
    assert tile["value"] == "2,512", tile
    assert tile["units"] == ["W"], tile
    assert tile["tone"] == "warn", tile
    assert "Not yet attributed to any device" in tile["hint"], tile
    assert "no numeric unknown load is published right now" in tile["hint"], tile
    assert "not split into unknown loads" in tile["hint"], tile
    assert "99.6% of mains" in tile["hint"], tile
    assert "not yet known" not in tile["hint"], tile
    assert "Unknown residual" not in out["visible"]
    assert "Unknown residual" not in out["reconVisible"]
    for text in (tile["hint"],):
        assert "not yet known" not in text, text


def test_where_the_watts_went_replaces_unknown_legend_with_measured_residual() -> None:
    _require_node()
    program = (
        _WALK
        + "import { reconciliationBreakdown } from './view-overview.js';\n"
        + "const recon = { main_w: 2522.143, identified_w: 0.0, group_w: 0.0, unknown_w: null, residual_w: 2512.256, export_w: null, meter_spread_w: null };\n"
        + "const node = reconciliationBreakdown(recon, { reconciliation: recon });\n"
        + "const items = __walk(node).filter((n) => __hasClass(n, 'legend-item')).map((n) => n.textContent);\n"
        + "console.log(JSON.stringify({ items, text: node.textContent, visible: __visibleText(node) }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    items = out["items"]
    assert any(i.startswith("Measured residual") and "2,512 W" in i for i in items), items
    assert not any(i.lstrip().startswith("Unknown") for i in items), items
    visible = out["visible"]
    assert "not attributed to any device — no numeric unknown load is published right now" in visible, visible
    assert visible.count("no numeric unknown load") == 1, visible
    assert "not yet known" not in visible, visible


def test_unknown_published_both_null_and_legacy_shapes() -> None:
    _require_node()
    program = (
        _WALK
        + "import { overviewStats, reconciliationBreakdown } from './view-overview.js';\n"
        + "const health = { status: 'ok', engine_version: '0.3.0', details: { topology: { status: 'structural' } } };\n"
        + "const snapPub = { reconciliation: { main_w: 4094.727, identified_w: 0.0, group_w: 0.0, unknown_w: 102.197, residual_w: 4016.038 }, system_quality: { overall_score: 0.96 } };\n"
        + "const snapNull = { reconciliation: { main_w: 1500.0, identified_w: 0.0, group_w: 0.0, unknown_w: null, residual_w: null }, system_quality: { overall_score: 0.96 } };\n"
        + "const legacy = { main_power_w: 1500.0, accounted_fraction: 0.6, unknown_residual_w: 600.0, direct_measured_w: 400.0, inferred_w: 300.0, model_estimated_w: 150.0, configured_prior_w: 50.0, reconciliation_error_w: 5.0 };\n"
        + "const pub = overviewStats(health, null, snapPub.reconciliation, snapPub);\n"
        + "const nil = overviewStats(health, null, snapNull.reconciliation, snapNull);\n"
        + "const old = overviewStats(health, null, legacy);\n"
        + "const nilBreak = reconciliationBreakdown(snapNull.reconciliation, snapNull);\n"
        + "const oldBreak = reconciliationBreakdown(legacy, {});\n"
        + "console.log(JSON.stringify({\n"
        + "  pub: __stats(pub), nil: __stats(nil), old: __stats(old),\n"
        + "  nilBreak: __visibleText(nilBreak), oldBreak: __visibleText(oldBreak),\n"
        + "  nilItems: __walk(nilBreak).filter((n) => __hasClass(n, 'legend-item')).map((n) => n.textContent),\n"
        + "  oldItems: __walk(oldBreak).filter((n) => __hasClass(n, 'legend-item')).map((n) => n.textContent),\n"
        + "}));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    # dev.32 H2: a published unknown_w is the "Unknown loads" tile (matching
    # Reconciliation) and its hint names the measured residual plainly; the
    # legacy payload below keeps its own Unknown residual wording.
    pub = next(s for s in out["pub"] if s["label"] == "Unknown loads")
    assert pub["value"] == "102", pub
    assert pub["units"] == ["W"], pub
    assert "Measured residual 4,016 W (98.1% of mains)" in pub["hint"], pub
    assert pub["hint"] != "Never redistributed", pub
    assert not any(s["label"] == "Unknown residual" for s in out["pub"]), out["pub"]
    nil = next(s for s in out["nil"] if s["label"] == "Measured residual")
    assert nil["value"] == "—", nil
    assert nil["units"] == [], nil
    assert nil["hint"] == "Not yet attributed to any device; no numeric unknown load is published right now.", nil
    old = next(s for s in out["old"] if s["label"] == "Unknown residual")
    assert old["value"] == "600", old
    assert old["units"] == ["W"], old
    assert old["hint"] == "Never redistributed", old
    assert any("Measured residual" in i and "—" in i for i in out["nilItems"]), out["nilItems"]
    assert not any(i.startswith("Unknown") for i in out["nilItems"]), out["nilItems"]
    assert out["nilBreak"].count("no numeric unknown load") == 1, out["nilBreak"]
    assert any("Measured residual" in i and "600 W" in i for i in out["oldItems"]), out["oldItems"]


# --------------------------------------------------------------------------- #
# 2. Residual decomposition: default rows + closed 25-row disclosure
# --------------------------------------------------------------------------- #


def test_overview_residual_decomposition_defaults_and_closed_full_table(dev30: dict) -> None:
    _require_node()
    out = _render_overview(_api(dev30))
    decomp = out["decomp"]
    assert decomp is not None
    assert decomp["topRows"] == 8, decomp
    assert "Refoss main panel L1" in decomp["topFirstRows"][0], decomp["topFirstRows"][0]
    assert "1,703 W" in decomp["topFirstRows"][0]
    assert len(decomp["topFirstRows"]) == 3
    assert decomp["detailsCount"] == 1, decomp
    assert decomp["closed"] is True, decomp
    # dev.33 I4: the disclosure adds the 17 rows not already shown above.
    assert decomp["summary"] == "Show 17 more of the latest 25 rows — top 8 shown above", decomp["summary"]
    assert decomp["bodyRows"] == 17, decomp
    assert "Refoss main panel L1" not in decomp["bodyText"], decomp["bodyText"][:500]
    assert "1,703 W" not in decomp["bodyText"], decomp["bodyText"][:500]
    assert decomp["rawCount"] >= 25, decomp
    assert decomp["rawHidden"] is True, decomp


def test_app_css_uncaps_overview_decomposition_and_hides_rows_after_third_on_phone() -> None:
    css = (UI_DIR / "app.css").read_text(encoding="utf-8")
    assert "max-height: 58px" not in css
    phone_blocks = re.findall(r"@media\s*\(max-width:\s*480px\)\s*\{(.*?)\n\}", css, re.DOTALL)
    assert phone_blocks
    block = "\n".join(phone_blocks)
    assert ".residual-decomposition-top" in block and "nth-child(n+4)" in block, block
    top_rules = re.findall(r"[^{}]*residual-decomposition-top[^{}]*\{([^}]*)\}", css)
    assert top_rules, "default decomposition table must be styled"
    assert all("max-height" not in rule for rule in top_rules), top_rules


# --------------------------------------------------------------------------- #
# 3. Version values v1386 / v292 and raw-id titles off
# --------------------------------------------------------------------------- #


def test_overview_version_rows_show_numeric_versions_without_raw_ids_or_titles(dev30: dict) -> None:
    _require_node()
    out = _render_overview(_api(dev30))
    visible = out["visible"]
    assert "v1386" in visible, visible[:2500]
    assert "v292" in visible, visible[:2500]
    assert "Topology v1386" in out["heroVisible"], out["heroVisible"]
    assert "Topology version v1386" in out["systemVisible"], out["systemVisible"]
    assert "Mapping version v292" in out["matrixVisible"], out["matrixVisible"]
    for token in ("topo-", "map-", "mset-"):
        assert token not in visible, (token, visible[:2500])
        assert not any(token in t for t in out["titles"]), (token, out["titles"])
    assert out["heroTitles"] == [] or not any("topo-" in t for t in out["heroTitles"])


def test_overview_version_rows_with_raw_ids_on_reveal_raw_ids(dev30: dict) -> None:
    _require_node()
    program = (
        _FETCH
        + _WALK
        + "import { renderOverview } from './view-overview.js';\n"
        + "import { state } from './core.js';\n"
        + f"globalThis.__api = {lit(_api(dev30))};\n"
        + "state.matrix.showRawIds = true;\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "await renderOverview(root, new AbortController().signal);\n"
        + "const hero = __walk(root).find((n) => __hasClass(n, 'hero-main'));\n"
        + "console.log(JSON.stringify({ visible: __visibleText(root), hero: __visibleText(hero) }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert "topo-1386" in out["hero"], out["hero"]
    assert "map-292" in out["visible"], out["visible"][:2500]


def test_matrix_cell_version_rows_use_v_numbers_and_hide_non_numeric_raw_off() -> None:
    _require_node()
    mapping = {
        "reader_configuration_version": "cfg-2026-11-17",
        "topology_version": "v7",
        "versions": {"topology_version_id": "topo-1386", "mapping_version_id": "map-292"},
        "devices": ["light.kitchen"],
        "readers": ["ct_kitchen"],
        "cells": [{
            "device_id": "light.kitchen",
            "reader_id": "ct_kitchen",
            "status": "confirmed",
            "observability": "direct",
            "estimated_contribution_w": 45.0,
            "min_contribution_w": 40.0,
            "max_contribution_w": 50.0,
            "relation_type": "one_to_one",
            "is_unknown_load": False,
            "confidence": {"power": 0.9, "method": "blend_v1"},
            "evidence_count": 3,
            "sources_used": [{"source": "ct_measurement"}],
            "model_version": 3,
            "topology_version": "topo-1386",
        }],
        "coverage": {"counts": {"cell_count": 1, "by_status": {"confirmed": 1}, "by_cardinality": {"one_to_one": 1}, "unknown_load_count": 0}},
    }
    program = (
        _WALK
        + "import { state } from './core.js';\n"
        + "import { matrixTraceCard, matrixPivotCard, matrixCellsCard } from './matrix-cell.js';\n"
        + f"const mapping = {lit(mapping)};\n"
        + "state.matrix = { ...state.matrix, showRawIds: false, changeCount: 1, lastChangedAt: null };\n"
        + "const trace = matrixTraceCard([], mapping);\n"
        + "const pivot = matrixPivotCard(mapping);\n"
        + "const cells = matrixCellsCard(mapping);\n"
        + "const grab = (node) => ({ visible: __visibleText(node), text: node.textContent, titles: __walk(node).map((n) => (n.attrs && n.attrs.title) || '').join('|') });\n"
        + "const off = { trace: grab(trace), pivot: grab(pivot), cells: grab(cells) };\n"
        + "state.matrix.showRawIds = true;\n"
        + "const on = { trace: grab(matrixTraceCard([], mapping)), pivot: grab(matrixPivotCard(mapping)), cells: grab(matrixCellsCard(mapping)) };\n"
        + "console.log(JSON.stringify({ off, on }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    off = out["off"]
    assert "Topology version v7" in off["trace"]["visible"], off["trace"]["visible"]
    assert "v1386" in off["pivot"]["visible"], off["pivot"]["visible"]
    assert "v3" in off["pivot"]["visible"], off["pivot"]["visible"]
    assert "cfg-2026-11-17" not in off["pivot"]["visible"], off["pivot"]["visible"]
    assert "cfg-2026-11-17" in off["pivot"]["text"]
    assert "v1386" in off["cells"]["visible"], off["cells"]["visible"]
    assert "cfg-2026-11-17" not in off["cells"]["visible"], off["cells"]["visible"]
    assert "topo-1386" not in off["cells"]["visible"], off["cells"]["visible"]
    assert "cfg-2026-11-17" in off["cells"]["text"]
    onp = out["on"]
    assert "topo-1386" in onp["pivot"]["visible"] and "cfg-2026-11-17" in onp["pivot"]["visible"]
    assert "cfg-2026-11-17" in onp["cells"]["visible"]


# --------------------------------------------------------------------------- #
# 4. Show-all summary toggles + absolute snapshot UTC time
# --------------------------------------------------------------------------- #


def test_show_all_summary_updates_when_details_toggle(dev30: dict) -> None:
    _require_node()
    out = _render_overview(_api(dev30))
    toggle = out["toggle"]
    assert toggle is not None
    assert toggle["closed"].startswith("Show all ") and " more)" in toggle["closed"], toggle
    assert toggle["open"].startswith("Showing all "), toggle
    assert "collapse" in toggle["open"], toggle
    assert out["readerRows"] >= 1


def test_snapshot_quality_hint_includes_absolute_utc_time(dev30: dict) -> None:
    _require_node()
    # Fixture quality timestamp is 2026-12-27T23:09:55Z; pin "now" 5 minutes
    # later so the hint always renders the fresh relative form.
    out = _render_overview(_api(dev30), now_iso="2026-12-27T23:14:55.336471Z")
    stats = {s["label"]: s for s in out["stats"]}
    hint = stats["Snapshot quality"]["hint"]
    assert hint == (
        "Snapshot 23:09 UTC (5m ago) — reader freshness, not explained power; "
        "the channel audit is under Data quality"
    ), hint


def test_snapshot_quality_hint_uses_date_when_over_a_day_old(dev30: dict) -> None:
    _require_node()
    # Pin "now" 25 hours after the fixture snapshot: core.ago() falls back to a
    # UTC calendar date (never an "ago" duration) once the age passes 24 h.
    out = _render_overview(_api(dev30), now_iso="2026-12-29T00:10:00.000000Z")
    stats = {s["label"]: s for s in out["stats"]}
    hint = stats["Snapshot quality"]["hint"]
    match = re.match(
        r"^Snapshot 23:09 UTC \(([^)]+)\) — reader freshness, not explained power; "
        r"the channel audit is under Data quality$",
        hint,
    )
    assert match is not None, hint
    assert "ago" not in match.group(1), hint
    assert re.search(r"\d", match.group(1)), hint


# --------------------------------------------------------------------------- #
# 5. Nested non-zero reader sentence is derived and conditional
# --------------------------------------------------------------------------- #


def test_reconciliation_names_nested_nonzero_reader(dev30: dict) -> None:
    _require_node()
    out = _render_overview(_api(dev30))
    visible = out["reconVisible"]
    assert (
        "Nested readers (e.g. Refoss sub panel L2, 1,005 W) sit inside a listed root meter, "
        "are measured separately, and are therefore not added again to the mains total."
    ) in visible, visible


def test_reconciliation_omits_nested_sentence_when_no_nested_nonzero_reader() -> None:
    _require_node()
    program = (
        _WALK
        + "import { reconciliationCard } from './view-overview.js';\n"
        + "const recon = { main_w: 1000.0, identified_w: 0.0, group_w: 0.0, unknown_w: null, residual_w: 1000.0, export_w: null, meter_spread_w: null };\n"
        + "const flat = { columns: [{ label: 'Panel', kind: 'panel', level: 'L1', children: [{ label: 'Main', kind: 'reader', level: 'L4', reader_id: 'main_ct', children: [] }] }], reader_totals: { main_ct: { measured_w: 1000.0 } } };\n"
        + "const zeroNested = { columns: [{ label: 'Panel', kind: 'panel', level: 'L1', children: [{ label: 'Main', kind: 'reader', level: 'L4', reader_id: 'main_ct', children: [] }, { label: 'Sub', kind: 'subpanel', level: 'L2', children: [{ label: 'Sub', kind: 'reader', level: 'L4', reader_id: 'sub_ct', children: [] }] }] }], reader_totals: { main_ct: { measured_w: 1000.0 }, sub_ct: { measured_w: 0.0 } } };\n"
        + "const nested = { columns: [{ label: 'Panel', kind: 'panel', level: 'L1', children: [{ label: 'Main', kind: 'reader', level: 'L4', reader_id: 'main_ct', children: [] }, { label: 'Garage panel L2', kind: 'subpanel', level: 'L2', children: [{ label: 'Garage panel L2', kind: 'reader', level: 'L4', reader_id: 'garage_ct', children: [] }] }] }], reader_totals: { main_ct: { measured_w: 1000.0 }, garage_ct: { measured_w: 250.0 } } };\n"
        + "console.log(JSON.stringify({\n"
        + "  flat: __visibleText(reconciliationCard(recon, null, flat)),\n"
        + "  zero: __visibleText(reconciliationCard(recon, null, zeroNested)),\n"
        + "  nested: __visibleText(reconciliationCard(recon, null, nested)),\n"
        + "}));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert "Nested readers" not in out["flat"], out["flat"]
    assert "Nested readers" not in out["zero"], out["zero"]
    assert "Nested readers (e.g. Garage panel L2, 250 W) sit inside a listed root meter" in out["nested"], out["nested"]


# --------------------------------------------------------------------------- #
# 6. Phone topbar compact rule (browser-verified separately)
# --------------------------------------------------------------------------- #


def test_mobile_topbar_is_single_scrollable_row_at_480_and_desktop_unchanged() -> None:
    # dev.32 H1 supersedes the dev.31 single scrollable row: at <=480 px the
    # nav now wraps into two compact rows so every section (Help, Advanced)
    # is visible without sideways swiping.  The compact-phone intent (brand +
    # connection chip on one line, 44 px links, desktop rule untouched) stays.
    css = (UI_DIR / "app.css").read_text(encoding="utf-8")
    base = re.search(r"^\.topbar-inner\s*\{([^}]*)\}", css, re.MULTILINE)
    assert base is not None and "min-height: var(--topbar-h);" in base.group(1), base and base.group(1)
    phone_blocks = re.findall(r"@media\s*\(max-width:\s*480px\)\s*\{(.*?)\n\}", css, re.DOTALL)
    assert phone_blocks
    block = "\n".join(phone_blocks)
    nav = re.search(r"\.nav\s*\{([^}]*)\}", block)
    assert nav is not None, block
    assert "flex-wrap: wrap" in nav.group(1), nav.group(1)
    assert "nowrap" not in nav.group(1), nav.group(1)
    assert "overflow-x: auto" not in nav.group(1), nav.group(1)
    inner = re.search(r"\.topbar-inner\s*\{([^}]*)\}", block)
    assert inner is not None, block
    assert "padding" in inner.group(1) or "gap" in inner.group(1), inner.group(1)

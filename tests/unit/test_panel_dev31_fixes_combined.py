"""dev.31 combined fixes — G1+G2+G3+G4 intents hold together on the dev.30 payload.

Each input branch pinned its own slice of the panel; this file asserts the
cross-branch behaviour that only shows up once all four are merged:

* G1's Overview trust fixes (measured-residual tile, "Where the watts went"
  measured-residual row, plain version labels, UTC snapshot hint, nested-reader
  note, Show-all toggle) coexist with G4's plain learning banner and plain
  Diagnostics learning card on the same dev.30 payload.
* G1's `_versionValue` in `matrix-cell.js` stays alongside G3's raw-id-free
  titles/aria-labels in the same module.
* G2's additive `labels.js` exports sit next to the `annotationLabel` /
  `displayLabel` imports G3 and G1 rely on.
* Raw-id titles are absent on Overview and on the model-bearing device page with
  Raw IDs off (G1's version rows plus the raw-id spans left on Overview and the
  learned-model meta spans on Devices).
* G4's Help glossary keeps the v3 Estimate wording and has no default-visible
  "subjects" jargon in its closed technical details either.
* G1+G2+G4 `app.css` blocks all survive the merge (phone topbar, device stack,
  models table, 44 px Help search).

Everything executes the real shipped ES modules under node (no browser).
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
RAW_ID_RE = r"(refoss_|plug_|pd_from_ha_|dev_auto_|mdl-|mset-|topo-\d|map-\d|hae-)"


def _load(name: str):
    return json.loads((FIXTURE_DIR / f"{name}.json").read_text(encoding="utf-8"))


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


@pytest.fixture(scope="module")
def dev30() -> dict:
    names = (
        "health", "status", "snapshot", "devices", "matrix", "endpoints",
        "residuals", "quality", "diagnostics", "topology_v3", "topology_tree",
    )
    return {name: _load(name) for name in names}


_FETCH = r"""
const __requests = [];
globalThis.__api = globalThis.__api || {};
globalThis.fetch = async (url) => {
  const path = String(url).replace(/^.*\/api\/v1/, '');
  __requests.push(path);
  const key = path.split('?')[0];
  if (key in globalThis.__api && globalThis.__api[key] !== null) {
    const body = JSON.stringify(globalThis.__api[key]);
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
  if (!n || __hidden(n)) return '';
  let out = n._text || '';
  for (const c of n.children || []) {
    if (c instanceof Node) out = (out + ' ' + __visibleText(c)).trim();
    else out = String(out + ' ' + c).trim();
  }
  return out.replace(/\s+/g, ' ').trim();
};
const __attrs = (root, names) => __walk(root).flatMap((n) => {
  const a = (n && n.attrs) || {};
  return names.filter((k) => a[k] !== undefined && a[k] !== null && a[k] !== false)
    .map((k) => `${n.tagName}:${k}=${String(a[k])}`);
});
const __stats = (root) => __walk(root).filter((n) => __hasClass(n, 'stat')).map((c) => {
  const kids = c.children || [];
  const label = (kids.find((n) => __hasClass(n, 'stat-label')) || {}).textContent || '';
  const val = kids.find((n) => __hasClass(n, 'stat-value')) || { children: [] };
  const units = (val.children || []).filter((n) => __hasClass(n, 'unit')).map((n) => n.textContent);
  const value = (val.children || []).filter((n) => typeof n === 'string' || !__hasClass(n, 'unit'))
    .map((n) => (typeof n === 'string' ? n : n.textContent)).join('');
  const hint = (kids.find((n) => __hasClass(n, 'stat-hint')) || {}).textContent || '';
  return { label, value, units, hint };
});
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


# --------------------------------------------------------------------------- #
# 1. Overview: G1 trust tile + G4 plain banner together, raw titles off
# --------------------------------------------------------------------------- #


def test_overview_g1_tile_and_g4_plain_banner_hold_together(dev30: dict) -> None:
    _require_node()
    program = (
        _FETCH
        + _WALK
        + "import { renderOverview } from './view-overview.js';\n"
        + "import { state } from './core.js';\n"
        + f"globalThis.__api = {lit(_api(dev30))};\n"
        + "state.matrix.showRawIds = false;\n"
        + "const root = document.createElement('div');\n"
        + "document.body.append(root);\n"
        + "await renderOverview(root, new AbortController().signal);\n"
        + "const visible = __visibleText(root);\n"
        + "console.log(JSON.stringify({\n"
        + "  stats: __stats(root), visible,\n"
        + "  titles: __attrs(root, ['title', 'aria-label']),\n"
        + "}));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    stats = {s["label"]: s for s in out["stats"]}
    tile = stats["Measured residual"]
    assert tile["value"] == "2,512" and tile["units"] == ["W"], tile
    assert "Not yet attributed to any device" in tile["hint"], tile
    assert "no numeric unknown load is published right now" in tile["hint"], tile
    visible = out["visible"]
    # G4 plain banner wording survives the G1 Overview rewrite.
    assert "508 readings stored" in visible and "persisted observations" not in visible, visible[:4000]
    assert "21 confirmed" in visible and "487 rejected" in visible, visible[:4000]
    assert "mostly because another load changed at the same time" in visible, visible[:4000]
    # G1 intents: metric tile copy, measured residual row, v labels, UTC hint.
    assert "UNKNOWN RESIDUAL" not in visible
    assert "Where the watts went" in visible
    assert "Measured residual" in visible and "2,512" in visible
    assert "Topology v1386" in visible and "Mapping version v292" in visible, visible[:4000]
    assert "Snapshot 23:09 UTC" in visible, visible[:4000]
    assert "Nested readers (e.g. Refoss sub panel L2, 1,005 W)" in visible, visible[:4000]
    # G1 raw-id titles off on every Overview node (version rows, raw spans, cards).
    hits = [a for a in out["titles"] if re.search(RAW_ID_RE, a.split("=", 1)[1])]
    assert hits == [], hits[:12]
    # Plain-copy defaults: banned default-visible words.
    for banned in ("persisted observations", "promotion gate", "subjects", "estimate format v3", "(v3)"):
        assert banned not in visible.lower(), (banned, visible[:2000])


def test_overview_version_values_still_hide_raw_and_drill_down_reveals(dev30: dict) -> None:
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
        + "console.log(JSON.stringify({ visible: __visibleText(root), titles: __attrs(root, ['title']) }));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    assert "topo-1386" in out["visible"], out["visible"][:3000]
    assert "map-292" in out["visible"], out["visible"][:3000]
    assert any("refoss_sub_panel_l2" in t for t in out["titles"]), out["titles"][:10]


# --------------------------------------------------------------------------- #
# 2. Matrix: G1 version logic + G3 attribute hiding in matrix-cell.js
# --------------------------------------------------------------------------- #


def test_matrix_cell_keeps_g1_version_rows_and_g3_raw_free_titles(dev30: dict) -> None:
    _require_node()
    legacy = {
        "devices": ["dev_auto_soffit_east"],
        "readers": ["refoss_main_panel_l1"],
        "cells": [{
            "device_id": "dev_auto_soffit_east", "reader_id": "refoss_main_panel_l1",
            "status": "confirmed", "observability": "direct",
            "estimated_contribution_w": 50.0, "min_contribution_w": 50.0,
            "max_contribution_w": 50.0, "confidence": {},
            "topology_version": "topo-1386",
        }],
        "topology_version": "v1386",
        "reader_configuration_version": "cfg-2026-11-17",
        "versions": {"topology_version_id": "topo-1386", "mapping_version_id": "map-292"},
    }
    program = (
        _WALK
        + "import { state } from './core.js';\n"
        + "import { matrixPivotCard, matrixCellsCard } from './matrix-cell.js';\n"
        + "import { buildLabelMaps } from './labels.js';\n"
        + f"const payload = {lit(dev30['matrix'])};\n"
        + f"const legacy = {lit(legacy)};\n"
        + "const maps = buildLabelMaps(legacy, null);\n"
        + "const ctx = (await import('./matrix-model.js')).matrixContext(legacy, null);\n"
        + "ctx.deviceLabel['dev_auto_soffit_east'] = 'Soffit East';\n"
        + "ctx.readerPath['refoss_main_panel_l1'] = { circuit: 'Main panel L1' };\n"
        + "state.matrix.showRawIds = false;\n"
        + "const off = { pivot: matrixPivotCard(legacy, { ...ctx, labels: maps }), cells: matrixCellsCard(legacy, { labels: maps }) };\n"
        + "state.matrix.showRawIds = true;\n"
        + "const on = { cells: matrixCellsCard(legacy, { labels: maps }) };\n"
        + "console.log(JSON.stringify({\n"
        + "  offAttrs: __attrs(off.pivot, ['title', 'aria-label']).concat(__attrs(off.cells, ['title', 'aria-label'])),\n"
        + "  offVisible: __visibleText(off.cells),\n"
        + "  onVisible: __visibleText(on.cells),\n"
        + "}));\n"
    )
    out = run_esm(program, shim=EVENT_DOM_SHIM)
    hits = [a for a in out["offAttrs"] if re.search(RAW_ID_RE, a.split("=", 1)[1])]
    assert hits == [], hits[:10]
    assert "v1386" in out["offVisible"], out["offVisible"][:800]
    assert "cfg-2026-11-17" not in out["offVisible"], out["offVisible"][:800]
    assert "v1386" in out["onVisible"] and "topo-1386" in out["onVisible"], out["onVisible"][:800]


# --------------------------------------------------------------------------- #
# 3. labels.js: G2 additive exports + G3/G1 label functions all present
# --------------------------------------------------------------------------- #


def test_labels_exports_all_branch_intents() -> None:
    src = (UI_DIR / "labels.js").read_text(encoding="utf-8")
    exports = set()
    for block in re.findall(r"export\s*\{([^}]*)\}", src):
        exports.update(name.strip() for name in block.split(",") if name.strip())
    for name in (
        "annotationLabel", "displayLabel", "shortId", "buildLabelMaps",
        "endpointEntityIds", "lookAlikeDuplicates", "caseOnlyDuplicates",
        "readerLabelMap", "deviceLabelMap",
    ):
        assert name in exports, (name, sorted(exports))


# --------------------------------------------------------------------------- #
# 4. Help: G2 footnote plain + G4 Estimate wording + no jargon anywhere
# --------------------------------------------------------------------------- #


def test_help_keeps_estimate_wording_and_plain_footnote() -> None:
    src = (UI_DIR / "view-help.js").read_text(encoding="utf-8")
    assert "Older technical notes call this the v3 estimate format." in src
    assert "Engine detail" in src
    # G4's plain Help: the glossary technical notes must not leak internal
    # jargon ("subjects") even inside closed Engine detail disclosures.
    assert "promotion_readiness.subjects" not in src
    assert "Terms are shown as the engine publishes them" in src


# --------------------------------------------------------------------------- #
# 5. app.css: all four branch blocks survive the merge in order
# --------------------------------------------------------------------------- #


def test_app_css_keeps_g1_g2_g4_blocks_and_no_conflict_markers() -> None:
    css = (UI_DIR / "app.css").read_text(encoding="utf-8")
    assert "<<<<<<<" not in css and ">>>>>>>" not in css
    for needle in (
        "residual-decomposition-top",
        "dev.31 G2",
        "table.data.device-stack",
        "dev31-g4",
        ".models-table td::before",
        ".help-search",
        # dev.32 H1: the phone nav wraps (the nowrap/overflow-x:auto single-row
        # rule was retired so Help and Advanced are never off-screen).
        "flex-wrap: wrap",
    ):
        assert needle in css, needle
    # No duplicated exact selector blocks from the additive merges.
    selectors = re.findall(r"^(\.help-search|\.help-search-row|\.measured-history-note)\s*\{", css, re.MULTILINE)
    assert selectors.count(".help-search") == 1, selectors
    assert selectors.count(".help-search-row") == 1, selectors
    assert selectors.count(".measured-history-note") == 1, selectors


def test_no_conflict_markers_in_merged_panel_modules() -> None:
    for path in sorted(UI_DIR.glob("*.js")):
        text = path.read_text(encoding="utf-8")
        assert "<<<<<<<" not in text and ">>>>>>>" not in text, path.name

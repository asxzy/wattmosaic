"""dev.33 panel fixes I1–I5.

Executes the real shipped ES modules under node through ``panel_harness``:

* I1 — Overview residual tile keeps its value/unit/hint through the 8 s poll
  when ``unknown_w`` is null (and keeps 6.06 W when numeric, and the legacy
  shape unchanged); both null stays an em dash with no unit.
* I2 — Debug "Recorded group members" never shows a raw ``evd-`` id (or any
  raw token) while Raw IDs is off; Raw IDs on still reveals it.
* I3 — every in-page Refresh / Re-evaluate button repaints with
  ``render({ keepScroll: true })``; route changes still reset the scroll.
* I4 — the residual-decomposition disclosure never repeats the top rows.
* I5 — Matrix row and reader drills return focus to the invoking header on
  Close/Escape (and deep-link Escape focuses the matching header or the
  Matrix heading, never BODY).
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

LIVE_RECON = {
    "main_w": 20267.721,
    "identified_w": 0.0,
    "group_w": 0.0,
    "unknown_w": None,
    "residual_w": 20258.328,
    "export_w": None,
    "meter_spread_w": None,
}

NUMERIC_RECON = {
    "main_w": 15040.198,
    "identified_w": 0.0,
    "group_w": 0.0,
    "unknown_w": 6.057962137736632,
    "residual_w": 14516.475,
    "export_w": None,
    "meter_spread_w": None,
}

LEGACY_RECON = {
    "main_power_w": 1500.0,
    "accounted_fraction": 0.6,
    "unknown_residual_w": 600.0,
    "direct_measured_w": 400.0,
    "inferred_w": 300.0,
    "model_estimated_w": 150.0,
    "configured_prior_w": 50.0,
    "reconciliation_error_w": 5.0,
}

RAW_ID_RE = r"refoss_|plug_?[0-9a-f]{6,}|pd_from_ha_|dev_auto_|mdl-|mset-|topo-\d|map-\d|hae-|evd-|vec_\d"


def _require_node() -> None:
    if not node_path():
        pytest.skip("node is not installed; the panel does not need it at runtime")


def _load(name: str):
    return json.loads((DEV30_DIR / f"{name}.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def dev30() -> dict:
    names = ("health", "status", "snapshot", "devices", "matrix", "endpoints",
             "residuals", "quality", "diagnostics", "topology_tree",
             "topology_v3", "topology_versions")
    return {name: _load(name) for name in names}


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
const statsOf = (root) => walk(root).filter((n) => hasClass(n, 'stat')).map((c) => {
  const kids = c.children || [];
  const label = (kids.find((n) => hasClass(n, 'stat-label')) || {}).textContent || '';
  const val = kids.find((n) => hasClass(n, 'stat-value')) || { children: [] };
  const units = (val.children || []).filter((n) => hasClass(n, 'unit')).map((n) => n.textContent);
  const value = (val._text || '') + (val.children || []).filter((n) => typeof n === 'string' || !hasClass(n, 'unit'))
    .map((n) => (typeof n === 'string' ? n : n.textContent)).join('');
  const hint = (kids.find((n) => hasClass(n, 'stat-hint')) || {}).textContent || '';
  return { label, value, units, hint };
});
"""

_TILE_SHIM = EVENT_DOM_SHIM + r"""
if (!('hidden' in Node.prototype)) {
  Object.defineProperty(Node.prototype, 'hidden', {
    get() { return this._hidden === true; },
    set(v) { this._hidden = Boolean(v); },
    configurable: true,
  });
}
Node.prototype.removeAttribute = function () {};
Node.prototype.setAttribute = function (k, v) { this.attrs[k] = String(v); if (k === 'id') this.id = String(v); };
const _origGet = document.getElementById.bind(document);
document.getElementById = (id) => _origGet(id) || null;
if (!document.querySelector) document.querySelector = () => null;
if (!document.querySelectorAll) document.querySelectorAll = () => [];
const __matches = (n, part) => {
  if (!(n instanceof Node)) return false;
  const cls = part.startsWith('.') ? part.slice(1) : null;
  if (cls && !cls.includes('.')) return hasClass(n, cls);
  if (cls) return cls.split('.').every((c) => hasClass(n, c));
  return String(n.tagName || '').toLowerCase() === String(part).toLowerCase();
};
const __findAll = (node, parts, out) => {
  for (const c of node.children || []) {
    if (!(c instanceof Node)) continue;
    if (__matches(c, parts[0])) {
      if (parts.length === 1) out.push(c);
      else __findAll(c, parts.slice(1), out);
    } else {
      __findAll(c, parts, out);
    }
  }
  return out;
};
Node.prototype.querySelector = function (sel) {
  return __findAll(this, String(sel).trim().split(/\s+/), [])[0] || null;
};
Node.prototype.querySelectorAll = function (sel) {
  return __findAll(this, String(sel).trim().split(/\s+/), []);
};
"""


def _tile_walk(recon: dict, snapshot: dict | None = None) -> dict:
    """Render ``overviewStats`` then run the 8 s ``updateOverviewLive`` poll on it."""
    _require_node()
    health = {"status": "ok", "engine_version": "0.3.0-dev.33",
              "details": {"topology": {"status": "structural"}}}
    snap = snapshot if snapshot is not None else {
        "reconciliation": recon, "system_quality": {"overall_score": 0.96},
    }
    program = (
        _WALK
        + "import { overviewStats } from './view-overview.js';\n"
        + "import { state, updateOverviewLive } from './core.js';\n"
        + f"const health = {lit(health)};\n"
        + f"const snap = {lit(snap)};\n"
        + f"const recon = {lit(recon)};\n"
        + "const statsNode = overviewStats(health, null, recon, snap);\n"
        + "const before = statsOf(statsNode);\n"
        + "// Paint it into a #view root so the live poll updates the real nodes.\n"
        + "const root = document.createElement('div'); root.id = 'view'; document.body.append(root);\n"
        + "root.append(statsNode);\n"
        + "state.view = 'overview';\n"
        + "updateOverviewLive(health, null, snap, []);\n"
        + "const after = statsOf(root);\n"
        + "// A second tick with changed live values must keep the tile honest too.\n"
        + "const changed = { ...snap, reconciliation: { ...(snap.reconciliation || (snap.count ? {} : recon)), residual_w: 19000.5 } };\n"
        + "if (recon.main_power_w !== undefined) {\n"
        + "  changed.reconciliation = { ...recon, unknown_residual_w: 610 };\n"
        + "}\n"
        + "updateOverviewLive(health, null, changed, []);\n"
        + "const again = statsOf(root);\n"
        + "console.log(JSON.stringify({ before, after, again }));\n"
    )
    return run_esm(program, shim=_TILE_SHIM)


# --------------------------------------------------------------------------- #
# I1 — Overview residual tile survives the poll for every reconciliation shape
# --------------------------------------------------------------------------- #


def test_i1_null_unknown_w_tile_keeps_measured_residual_and_w_after_poll() -> None:
    out = _tile_walk(LIVE_RECON)
    for phase in ("before", "after"):
        tile = out[phase][2]
        assert tile["label"] == "Measured residual", (phase, tile)
        assert tile["value"] == "20,258", (phase, tile)
        assert tile["units"] == ["W"], (phase, tile)
        assert tile["hint"] == (
            "Not yet attributed to any device; no unknown-load model is configured, "
            "so it is not split into unknown loads (100.0% of mains)."
        ), (phase, tile)
        assert "Not yet known" not in tile["value"] + tile["hint"], (phase, tile)
    again = out["again"][2]
    assert again["value"] == "19,001" and again["units"] == ["W"], again
    assert "93.7% of mains" in again["hint"], again


def test_i1_numeric_unknown_w_tile_keeps_unknown_loads_value_unit_and_hint_after_poll() -> None:
    out = _tile_walk(NUMERIC_RECON)
    for phase in ("before", "after"):
        tile = out[phase][2]
        assert tile["label"] == "Unknown loads", (phase, tile)
        assert tile["value"] == "6.06", (phase, tile)
        assert tile["units"] == ["W"], (phase, tile)
        assert "Measured residual 14,516 W (96.5% of mains)" in tile["hint"], (phase, tile)
        assert "not yet attributed" in tile["hint"].lower(), (phase, tile)
    again = out["again"][2]
    assert again["label"] == "Unknown loads" and again["value"] == "6.06", again
    assert again["units"] == ["W"], again


def test_i1_both_null_tile_is_em_dash_no_unit_and_no_contradictory_hint() -> None:
    recon = {**LIVE_RECON, "residual_w": None}
    out = _tile_walk(recon)
    for phase in ("before", "after"):
        tile = out[phase][2]
        assert tile["label"] == "Measured residual", (phase, tile)
        assert tile["value"] == "—", (phase, tile)
        assert tile["units"] == [], (phase, tile)
        assert tile["hint"] == "Not yet attributed to any device; no unknown-load model is configured.", (phase, tile)
        assert "mains" not in tile["hint"], (phase, tile)


def test_i1_legacy_unknown_residual_keeps_its_wording_through_poll() -> None:
    out = _tile_walk(LEGACY_RECON, snapshot={"reconciliation": LEGACY_RECON})
    for phase in ("before", "after"):
        tile = out[phase][2]
        assert tile["label"] == "Unknown residual", (phase, tile)
        assert tile["value"] == "600", (phase, tile)
        assert tile["units"] == ["W"], (phase, tile)
        assert tile["hint"] == "Never redistributed", (phase, tile)
    assert out["again"][2]["value"] == "610", out["again"][2]
